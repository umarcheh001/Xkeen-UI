import { MOBILE_LAYOUT_QUERY } from 'xk-core/js/ui/responsive.js';
import { iconHtml } from 'xk-core/js/ui/operator_icons.js';
import { normalizedRuleType } from './state.js';
import { freshProviderTime, quotaEstimate, quotaHistory } from './quota.js';
import { confirmMihomoAction } from '../mihomo_runtime.js';
import {
  fetchMihomoClashProviders,
  fetchMihomoClashConnections,
  fetchMihomoRuleProviderContent,
  fetchMihomoClashRules,
  healthcheckMihomoClashProvider,
  updateMihomoClashProvider,
} from './client.js';
import { invalidateMihomoClashGroups } from './groups.js';
import { animateScreenEnter, cancelAnimation } from 'xk-core/js/pages/screen_motion.js';

const MAX_RULE_ROWS = 300;
const PROVIDER_PAGE_SIZE = 200;
const PROVIDER_UPDATE_CONCURRENCY = 2;

let root = null;
let active = false;
let generation = 0;
let rulesPayload = null;
let providersPayload = null;
const quotas = quotaHistory();
let capabilities = {};
let requests = new Set();
let query = '';
let focusedRuleKey = null;
let providerQuery = '';
let providerKind = 'all';
let pendingProviders = new Set();
let providerBatch = null;
let relativeTimeTimer = 0;
let inspectedProvider = '';
let inspectorPayload = null;
let inspectorQuery = '';
let inspectorOffset = 0;
let inspectorRequest = null;
let inspectorSearchTimer = 0;
let inspectorLoading = false;
let inspectorTrigger = null;
let expandedRule = null;
let usageSnapshot = null;
let usageRequest = null;
let usageError = false;

function byId(id) { return document.getElementById(id); }
function escapeHtml(value) {
  return String(value ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function setNotice(copy, tone = 'neutral', quiet = false) {
  const notice = byId('mihomo-clash-rules-notice');
  if (!notice) return;
  notice.textContent = String(copy || '');
  notice.dataset.tone = tone;
  notice.dataset.quiet = String(quiet);
}

function searchingProviders() {
  return window.matchMedia(MOBILE_LAYOUT_QUERY).matches && root?.dataset.mobileView === 'providers';
}

function syncSearch() {
  const providers = searchingProviders();
  const input = byId('mihomo-clash-rules-filter');
  if (input) {
    const value = providers ? providerQuery : query;
    if (input.value !== value) input.value = value;
    input.placeholder = providers ? 'Название или тип провайдера' : 'Тип, условие или маршрут';
    input.setAttribute('aria-label', providers ? 'Поиск провайдеров' : 'Поиск правил');
  }
  const clear = byId('mihomo-clash-rules-clear');
  if (clear) clear.hidden = !input?.value;
}

function selectMobileView(view) {
  if (!root) return;
  const previous = root.dataset.mobileView;
  root.dataset.mobileView = view;
  root.querySelectorAll('[data-mihomo-rules-view]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.mihomoRulesView === view));
  });
  closeProviderInspector();
  syncSearch();
  renderProviders();
  if (previous !== view && window.matchMedia(MOBILE_LAYOUT_QUERY).matches) {
    cancelAnimation(byId(previous === 'providers' ? 'mihomo-clash-providers-section' : 'mihomo-clash-rules-section'));
    const section = byId(view === 'providers' ? 'mihomo-clash-providers-section' : 'mihomo-clash-rules-section');
    animateScreenEnter(section, view === 'providers' ? 1 : -1);
  }
}

function ruleSearchText(rule) {
  return [rule?.index, rule?.type, rule?.payload, rule?.target,
    rule?.hitCount, rule?.hitAt, rule?.missCount, rule?.missAt].join(' ').toLocaleLowerCase('ru');
}

function ruleCounterMarkup(rule) {
  const values = [];
  if (rule && rule.hitCount !== undefined) values.push(`hits: ${Math.max(0, Number(rule.hitCount) || 0)}`);
  if (rule && rule.missCount !== undefined) values.push(`misses: ${Math.max(0, Number(rule.missCount) || 0)}`);
  if (!values.length) return '';
  const times = [rule.hitAt, rule.missAt].filter((value) => value !== undefined && value !== null && value !== '')
    .map((value) => String(value)).join(' · ');
  return `<small class="xk-mihomo-rule-counters" title="Счётчики Mihomo${times ? ` · ${escapeHtml(times)}` : ''}">${escapeHtml(values.join(' · '))}</small>`;
}

function filteredRules() {
  const needle = query.trim().toLocaleLowerCase('ru');
  const source = Array.isArray(rulesPayload?.rules) ? rulesPayload.rules : [];
  return source.filter(rule => focusedRuleKey !== null
    ? usageKey(rule.type, rule.payload) === focusedRuleKey
    : !needle || ruleSearchText(rule).includes(needle)).slice(0, MAX_RULE_ROWS);
}

function ruleProviderLinks(rule) {
  const payload = String(rule.payload || '');
  const names = /^rule-?set$/i.test(rule.type)
    ? [payload]
    : [...payload.matchAll(/(?:^|[(,])\s*rule-?set\s*,\s*([^,()]+)/gi)].map(match => match[1].trim());
  const providers = (providersPayload?.providers || []).filter(provider => provider.kind === 'rule' && names.includes(provider.name));
  if (!providers.length) return '';
  return `<span class="xk-mihomo-rule-provider-links">${providers.map(provider => `<button type="button" class="btn-secondary" data-mihomo-rule-provider="${escapeHtml(provider.name)}" aria-label="Просмотреть содержимое rule-provider ${escapeHtml(provider.name)}">${iconHtml('preview')}${providers.length > 1 ? `<span>${escapeHtml(provider.name)}</span>` : ''}</button>`).join('')}</span>`;
}

function usageKey(type, payload) {
  return JSON.stringify([normalizedRuleType(type), String(payload ?? '')]);
}

// Aggregate only the received snapshot. Connection bytes belong to currently
// open connections and may predate opening this screen.
export function summarizeMihomoRuleUsage(connections) {
  const buckets = new Map();
  for (const row of Array.isArray(connections) ? connections : []) {
    if (!row?.rule) continue;
    const key = usageKey(row.rule, row.rule_payload);
    if (!buckets.has(key)) buckets.set(key, { count: 0, download: 0, upload: 0, hosts: new Map(), chains: new Map() });
    const bucket = buckets.get(key);
    const download = Math.max(0, Number(row.download) || 0);
    const upload = Math.max(0, Number(row.upload) || 0);
    bucket.count++; bucket.download += download; bucket.upload += upload;
    const host = [row.metadata?.host, row.metadata?.sniff_host]
      .map(value => String(value || '').trim().toLowerCase().replace(/\.$/, ''))
      .find(name => name && !name.includes(':') && !/^\d+(?:\.\d+){3}$/.test(name));
    if (host) {
      const current = bucket.hosts.get(host) || { name: host, count: 0, bytes: 0 };
      current.count++; current.bytes += download + upload; bucket.hosts.set(host, current);
    }
    const chain = Array.isArray(row.chains) ? row.chains.filter(Boolean) : [];
    if (chain.length) {
      const chainKey = JSON.stringify(chain);
      const current = bucket.chains.get(chainKey) || { names: chain, count: 0 };
      current.count++; bucket.chains.set(chainKey, current);
    }
  }
  return buckets;
}

async function loadRuleUsage() {
  if (!active || usageRequest) return;
  const controller = new AbortController();
  usageRequest = controller; usageError = false;
  renderRules();
  try {
    const snapshot = await fetchMihomoClashConnections({ signal: controller.signal });
    if (!active || controller.signal.aborted) return;
    if (!Array.isArray(snapshot?.connections)) throw new Error('Invalid connections snapshot');
    usageSnapshot = {
      buckets: summarizeMihomoRuleUsage(snapshot?.connections),
      received: snapshot.connections.length,
      total: Number.isFinite(Number(snapshot?.total_connections)) ? Number(snapshot.total_connections) : snapshot.connections.length,
      unassigned: snapshot.connections.filter(row => !row?.rule).length,
      truncated: snapshot?.truncated === true,
      measuredAt: new Date(),
    };
  } catch (error) {
    if (!controller.signal.aborted) usageError = true;
  } finally {
    if (usageRequest === controller) {
      usageRequest = null;
      if (active) renderRules();
    }
  }
}

function ruleUsageMarkup(rule) {
  const key = usageKey(rule.type, rule.payload);
  const duplicates = (rulesPayload?.rules || []).filter(item => usageKey(item.type, item.payload) === key).length;
  let content = '';
  if (usageRequest) content = '<p role="status">Загружаем снимок соединений…</p>';
  else if (usageError) content = '<p role="status">Не удалось загрузить соединения. Повторите проверку.</p>';
  else if (usageSnapshot) {
    const bucket = usageSnapshot.buckets.get(key);
    const hosts = [...(bucket?.hosts.values() || [])].sort((a, b) => b.bytes - a.bytes || b.count - a.count).slice(0, 5);
    const chains = [...(bucket?.chains.values() || [])].sort((a, b) => b.count - a.count).slice(0, 5);
    content = `<div class="xk-mihomo-rule-usage-stats">
      <span>Соединений <strong>${bucket?.count || 0}</strong></span>
      <span>Получено <strong>${formatSize(bucket?.download)}</strong></span>
      <span>Отправлено <strong>${formatSize(bucket?.upload)}</strong></span>
    </div>
    ${hosts.length ? `<div><b>Основные домены по объёму</b><ul>${hosts.map(host => `<li><span>${escapeHtml(host.name)}</span><small>${formatSize(host.bytes)} · ${host.count}</small></li>`).join('')}</ul></div>` : '<p>Домены в снимке отсутствуют.</p>'}
    ${chains.length ? `<div><b>Фактические цепочки</b><ul>${chains.map(chain => `<li><span>${escapeHtml(chain.names.join(' → '))}</span><small>${chain.count} соедин.</small></li>`).join('')}</ul></div>` : ''}
    <p>Снимок ${usageSnapshot.measuredAt.toLocaleTimeString('ru')} · получено ${usageSnapshot.received} из ${usageSnapshot.total} соединений. Объём относится к открытым соединениям.</p>
    ${usageSnapshot.truncated || usageSnapshot.received < usageSnapshot.total ? '<p class="xk-mihomo-rule-usage-warning">Снимок неполный. Показаны данные полученной части.</p>' : ''}
    ${usageSnapshot.unassigned ? `<p class="xk-mihomo-rule-usage-warning">Без данных о правиле: ${usageSnapshot.unassigned} соедин.</p>` : ''}
    ${duplicates > 1 ? '<p class="xk-mihomo-rule-usage-warning">Несколько правил имеют одинаковые тип и условие. Данные объединены.</p>' : ''}
    `;
  }
  return `<div class="xk-mihomo-rule-usage">${content}
    <div class="xk-mihomo-rule-usage-actions">
      <button type="button" class="btn-secondary" data-mihomo-rule-usage-refresh ${usageRequest ? 'disabled' : ''}>${iconHtml('refresh')}<span>Обновить</span></button>
      <button type="button" class="btn-secondary" data-mihomo-rule-connections="${Number(rule.index)}" ${!usageSnapshot || usageRequest || usageError ? 'disabled' : ''}>${iconHtml('forward')}<span>Открыть соединения</span></button>
    </div></div>`;
}

function renderRules() {
  const rows = byId('mihomo-clash-rules-rows');
  const empty = byId('mihomo-clash-rules-empty');
  const count = byId('mihomo-clash-rules-count');
  if (!rows || !empty) return;
  const focused = document.activeElement;
  const focusIndex = rows.contains(focused) ? focused?.closest('[data-rule-index]')?.dataset.ruleIndex : null;
  const focusToggle = focused?.hasAttribute('data-mihomo-rule-usage');
  const visible = filteredRules();
  rows.innerHTML = visible.map((rule) => `<tr data-rule-index="${Number(rule.index) || 0}" tabindex="0">
    <td data-label="#"><strong>${Number(rule.index) + 1}</strong></td>
    <td data-label="Тип"><strong>${escapeHtml(rule.type || '—')}</strong></td>
    <td data-label="Условие"><span class="xk-mihomo-rule-type">${escapeHtml(rule.type || '—')} · </span><strong>${escapeHtml(rule.payload || (String(rule.type).toLowerCase() === 'match' ? 'Все остальные' : '—'))}</strong>${rule.size > 0 ? ` <span class="xk-mihomo-rule-size">(${escapeHtml(rule.size)})</span>` : ''}${rule.disabled === true ? '<small>Временно отключено</small>' : ''}${ruleCounterMarkup(rule)}</td>
    <td data-label="Маршрут"><div class="xk-rule-route"><strong class="xk-mihomo-rule-target" data-target="${escapeHtml(rule.target || '')}">${iconHtml('forward')}<span>${escapeHtml(rule.target || '—')}</span></strong>${ruleProviderLinks(rule)}
      <button type="button" class="btn-secondary xk-mihomo-rule-usage-toggle" data-mihomo-rule-usage="${Number(rule.index)}" aria-expanded="${expandedRule === rule.index}">${iconHtml('statistics')}<span>Трафик</span></button></div></td>
  </tr>${expandedRule === rule.index ? `<tr class="xk-mihomo-rule-usage-row"><td colspan="4">${ruleUsageMarkup(rule)}</td></tr>` : ''}`).join('');
  empty.hidden = visible.length > 0;
  empty.textContent = rulesPayload && !visible.length ? 'Правила по текущему фильтру не найдены.' : 'Правила загружаются.';
  if (count) count.textContent = `${rulesPayload?.total_rules || 0} правил`;
  const mobileCount = byId('mihomo-clash-rules-mobile-count');
  if (mobileCount) mobileCount.textContent = query.trim() ? `${visible.length}/${rulesPayload?.total_rules || 0}` : String(rulesPayload?.total_rules || 0);
  if (focusIndex != null && focusToggle) {
    rows.querySelector(`[data-mihomo-rule-usage="${Number(focusIndex)}"]`)?.focus({ preventScroll: true });
  }
}

function providerKey(provider) { return `${provider.kind}:${provider.name}`; }
function subscriptionSource(provider) {
  return provider.kind === 'proxy' && (!!provider.subscription || /^(http|file)$/i.test(provider.vehicle_type));
}

function filteredProviders() {
  const source = Array.isArray(providersPayload?.providers) ? providersPayload.providers : [];
  const needle = searchingProviders() ? providerQuery.trim().toLocaleLowerCase('ru') : '';
  return source.filter((provider) => (providerKind === 'all' || provider.kind === providerKind
      || (providerKind === 'subscriptions' && subscriptionSource(provider)))
    && (!needle || [provider.name, provider.kind, provider.vehicle_type, provider.behavior, provider.format].join(' ').toLocaleLowerCase('ru').includes(needle)))
    .sort((a, b) => Number(subscriptionSource(b)) - Number(subscriptionSource(a)));
}

function providerActionEnabled(capability) {
  return capabilities?.[capability] === true;
}

function timestampMs(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return value >= 100_000_000_000 ? value : value * 1000;
  const parsed = Date.parse(String(value || ''));
  return Number.isFinite(parsed) ? parsed : 0;
}

function formatRelativeTime(value) {
  const timestamp = timestampMs(value);
  if (timestamp <= 0) return 'Время обновления неизвестно';
  const seconds = Math.round((timestamp - Date.now()) / 1000);
  const absolute = Math.abs(seconds);
  let divisor = 1;
  let unit = 'second';
  if (absolute >= 86400) { divisor = 86400; unit = 'day'; }
  else if (absolute >= 3600) { divisor = 3600; unit = 'hour'; }
  else if (absolute >= 60) { divisor = 60; unit = 'minute'; }
  try {
    return `Обновлено ${new Intl.RelativeTimeFormat('ru', { numeric: 'auto' }).format(Math.round(seconds / divisor), unit)}`;
  } catch (error) {
    return `Обновлено ${new Date(timestamp).toLocaleString('ru-RU')}`;
  }
}

function formatExpiry(value) {
  const timestamp = timestampMs(Number(value));
  if (!timestamp) return '';
  const date = new Date(timestamp).toLocaleDateString('ru-RU', { day: '2-digit', month: 'short', year: 'numeric' });
  return timestamp < Date.now() ? `Срок истёк ${date}` : `Действует до ${date}`;
}

function formatSize(value) {
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let amount = Math.max(0, Number(value) || 0);
  let unit = 0;
  while (amount >= 1024 && unit < units.length - 1) { amount /= 1024; unit += 1; }
  return `${amount.toFixed(unit === 0 || amount >= 10 ? 0 : 1)} ${units[unit]}`;
}

function quotaMarkup(provider, used, total) {
  const { expires_at: expiry, usage_known: known } = provider.subscription;
  if (!total || known === false) return '';
  const now = Date.now();
  const time = timestampMs(provider.subscription_updated_at ?? provider.updated_at);
  const estimate = quotaEstimate(quotas.get(provider.name), time, used, now);
  const percent = Math.min(100, 100 * used / total);
  let tone = 'neutral';
  let text = '';
  if (used >= total) {
    tone = 'danger';
    text = 'Лимит исчерпан';
  } else if (!expiry || expiry * 1000 > now) {
    if (!freshProviderTime(time, now)) {
      text = 'Нет свежих данных провайдера';
    } else if (!estimate) {
      text = 'Для прогноза нужны изменения расхода за 6 ч или больше';
    } else {
      const { perDay, end, risk } = estimate;
      tone = risk === false ? 'positive' : risk || end <= now ? 'warning' : 'neutral';
      const date = end < now + 365 * 86400000
        ? new Date(end).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }) : '';
      const outlook = risk === false ? 'хватит до конца подписки'
        : end <= now ? 'лимит мог закончиться, обновите данные'
        : date ? `лимит примерно до ${date}` : 'хватит более чем на год';
      text = `≈ ${formatSize(perDay)}/сутки · ${outlook}`;
    }
  }
  return `<div class="xk-mihomo-quota" data-tone="${tone}">
    <div><span>Осталось ${formatSize(Math.max(0, total - used))}</span><b>Расход ${Math.floor(percent)}%</b></div>
    <div class="xk-quota-track" role="meter" aria-label="Израсходовано" aria-valuenow="${Math.floor(percent)}" aria-valuemin="0" aria-valuemax="100"><i style="width:${percent}%"></i></div>
    ${text ? `<span>${escapeHtml(text)}</span>` : ''}
  </div>`;
}

function providerSubscriptionHtml(provider) {
  const subscription = provider?.kind === 'proxy' && provider?.subscription && typeof provider.subscription === 'object'
    ? provider.subscription : null;
  if (!subscription) return subscriptionSource(provider)
    ? '<div class="xk-mihomo-provider-subscription">Нет данных о расходе подписки</div>' : '';
  const used = Math.max(0, Number(subscription.used) || 0);
  const total = Math.max(0, Number(subscription.total) || 0);
  const expires = formatExpiry(subscription.expires_at);
  const quota = subscription.usage_known === false ? (total ? `Лимит <strong>${formatSize(total)}</strong>` : '') : total > 0
    ? `Трафик <strong>${escapeHtml(formatSize(used))} из ${escapeHtml(formatSize(total))}</strong>`
    : (used > 0 ? `Использовано <strong>${escapeHtml(formatSize(used))}</strong>` : '');
  if (!quota && !expires) return '<div class="xk-mihomo-provider-subscription">Нет данных о расходе подписки</div>';
  return `<div class="xk-mihomo-provider-subscription">${quota ? `<span>${quota}</span>` : ''}${expires ? `<span>${escapeHtml(expires)}</span>` : ''}</div>${quotaMarkup(provider, used, total)}`;
}

function httpProviders() {
  const source = Array.isArray(providersPayload?.providers) ? providersPayload.providers : [];
  return source.filter((provider) => String(provider.vehicle_type || '').trim().toLowerCase() === 'http');
}

function renderBatchAction() {
  const button = byId('mihomo-clash-providers-update-http');
  if (!button) return;
  const providers = httpProviders();
  const running = providerBatch?.running === true;
  const completed = Math.max(0, Number(providerBatch?.completed) || 0);
  const total = running ? Math.max(0, Number(providerBatch?.total) || 0) : providers.length;
  button.hidden = !running && (!providerActionEnabled('provider_update') || providers.length < 2);
  button.disabled = running || pendingProviders.size > 0 || providers.length < 2;
  button.setAttribute('aria-busy', running ? 'true' : 'false');
  button.innerHTML = `${iconHtml(running ? 'loading' : 'refresh')}<span class="xk-action-label">${running ? `Обновление ${completed}/${total}` : `Обновить HTTP (${providers.length})`}</span>`;
}

function renderProviders() {
  const list = byId('mihomo-clash-providers-list');
  const empty = byId('mihomo-clash-providers-empty');
  const count = byId('mihomo-clash-providers-count');
  if (!list || !empty) return;
  const providers = filteredProviders();
  list.innerHTML = providers.map((provider) => {
    const key = providerKey(provider);
    const pending = pendingProviders.has(key);
    const updateEnabled = providerActionEnabled('provider_update');
    const healthcheckEnabled = provider.healthcheck && providerActionEnabled('provider_healthcheck');
    const state = provider.kind === 'proxy'
      ? `${provider.alive ?? 0} доступны · ${provider.failed ?? 0} недоступны`
      : `${provider.count || 0} правил · ${provider.behavior || provider.format || 'rule set'}`;
    return `<article class="xk-mihomo-provider${provider.kind === 'rule' ? ' is-inspectable' : ''}" data-provider-key="${escapeHtml(key)}" ${provider.kind === 'rule' ? 'tabindex="0" role="button" aria-label="Открыть содержимое rule-provider"' : ''}>
      <div class="xk-mihomo-provider-copy"><strong>${escapeHtml(provider.name)}</strong><small>${provider.kind === 'proxy' ? 'Proxy provider' : 'Rule provider'} · ${escapeHtml(provider.vehicle_type || provider.type || '—')}</small></div>
      <div class="xk-mihomo-provider-state"><strong>${escapeHtml(state)}</strong><small>${escapeHtml(/^compatible$/i.test(provider.vehicle_type) && timestampMs(provider.updated_at) <= 0 ? 'Из конфигурации Mihomo' : formatRelativeTime(provider.updated_at))}</small></div>
      ${providerSubscriptionHtml(provider)}
      <div class="xk-mihomo-provider-actions">
        ${provider.kind === 'rule' ? `<button type="button" class="btn-secondary btn-icon" data-mihomo-provider-inspect title="Просмотреть содержимое" aria-label="Просмотреть содержимое rule-provider ${escapeHtml(provider.name)}">${iconHtml('preview')}</button>` : ''}
        ${provider.healthcheck ? `<button type="button" class="btn-secondary btn-icon" data-mihomo-provider-healthcheck aria-label="Проверить provider ${escapeHtml(provider.name)}" ${pending || !healthcheckEnabled ? 'disabled' : ''}>${iconHtml(pending ? 'loading' : 'ping')}</button>` : ''}
        <button type="button" class="btn-secondary btn-icon" data-mihomo-provider-update aria-label="Обновить provider ${escapeHtml(provider.name)}" ${pendingProviders.size || providerBatch?.running || !updateEnabled ? 'disabled' : ''}>${iconHtml(pending ? 'loading' : 'refresh')}</button>
      </div>
    </article>`;
  }).join('');
  empty.hidden = providers.length > 0;
  empty.textContent = providerQuery.trim() && searchingProviders() ? 'Провайдеры по текущему фильтру не найдены.' : 'Провайдеры не настроены или не подходят под выбранный тип.';
  if (count) count.textContent = providerKind === 'all' ? `${providersPayload?.total_providers || 0} providers` : `${providers.length} из ${providersPayload?.total_providers || 0}`;
  const mobileCount = byId('mihomo-clash-providers-mobile-count');
  if (mobileCount) mobileCount.textContent = String(providersPayload?.total_providers || 0);
  renderBatchAction();
}

function providerByKey(key) {
  return (providersPayload?.providers || []).find((item) => providerKey(item) === key) || null;
}

function renderProviderInspector({ resetListScroll = false } = {}) {
  const inspector = byId('mihomo-clash-provider-inspector');
  const title = byId('mihomo-clash-provider-inspector-title');
  const meta = byId('mihomo-clash-provider-inspector-meta');
  const list = byId('mihomo-clash-provider-rules');
  const empty = byId('mihomo-clash-provider-rules-empty');
  const previous = byId('mihomo-clash-provider-previous');
  const next = byId('mihomo-clash-provider-next');
  if (!inspector || !list || !empty) return;
  inspector.inert = !inspectedProvider;
  inspector.hidden = !inspectedProvider;
  if (!inspectedProvider) return;
  inspector.setAttribute('aria-busy', inspectorLoading ? 'true' : 'false');
  const provider = inspectorPayload?.provider || {};
  if (title) title.textContent = provider.name || inspectedProvider;
  const source = inspectorPayload?.source || {};
  const cache = inspectorPayload?.cache || {};
  if (meta) meta.textContent = inspectorPayload?.error ? 'Содержимое недоступно' : inspectorPayload
    ? `${String(provider.format || '—').toUpperCase()} · ${provider.behavior || '—'} · ${inspectorPayload.total_rules || 0} правил · ${formatSize(source.size_bytes)}${cache.hit ? ' · кэш' : ''}${inspectorLoading ? ' · обновление…' : ''}`
    : 'Загрузка содержимого…';
  const rules = Array.isArray(inspectorPayload?.rules) ? inspectorPayload.rules : [];
  const renderedOffset = Math.max(0, Number(inspectorPayload?.offset) || 0);
  list.innerHTML = rules.map((rule, index) => `<li><span>${renderedOffset + index + 1}</span><code>${escapeHtml(rule)}</code></li>`).join('');
  if (resetListScroll) list.scrollTop = 0;
  empty.hidden = rules.length > 0 || !inspectorPayload;
  if (!rules.length && inspectorPayload) empty.textContent = inspectorPayload.error || (inspectorQuery
    ? 'Совпадений в пределах безопасного лимита нет.' : 'Rule-provider не содержит правил.');
  if (previous) previous.disabled = inspectorLoading || !inspectorPayload || inspectorOffset <= 0;
  if (next) next.disabled = inspectorLoading || !inspectorPayload || inspectorOffset + rules.length >= (inspectorPayload.matched_rules || 0);
}

async function loadProviderInspector({ reset = false } = {}) {
  if (!active || !inspectedProvider) return;
  if (reset) inspectorOffset = 0;
  if (inspectorRequest) { try { inspectorRequest.abort(); } catch (error) {} }
  const controller = new AbortController();
  inspectorRequest = controller;
  const requestedProvider = inspectedProvider;
  const requestedQuery = inspectorQuery;
  const requestedOffset = inspectorOffset;
  inspectorLoading = true;
  // Keep the confirmed page mounted while the next one is fetched. Clearing
  // the payload here collapses the inspector for one frame and makes the
  // entire Rules workspace visibly jump.
  renderProviderInspector();
  try {
    const payload = await fetchMihomoRuleProviderContent(requestedProvider, {
      query: requestedQuery, limit: PROVIDER_PAGE_SIZE, offset: requestedOffset, signal: controller.signal,
    });
    if (!active || controller.signal.aborted
      || inspectedProvider !== requestedProvider
      || inspectorQuery !== requestedQuery
      || inspectorOffset !== requestedOffset
      || requestedProvider !== payload?.provider?.name) return;
    inspectorPayload = payload;
    inspectorLoading = false;
    renderProviderInspector({ resetListScroll: true });
    setNotice(payload.truncated
      ? `Rule-provider показан частично: ${payload.matched_rules} совпадений, по ${payload.limit} на страницу.`
      : `Rule-provider ${payload.provider.name}: ${payload.matched_rules} правил.`, 'neutral');
  } catch (error) {
    if (!controller.signal.aborted && active) {
      if (!inspectorPayload) {
        inspectorPayload = { rules: [], matched_rules: 0, total_rules: 0, offset: requestedOffset, provider: { name: inspectedProvider }, error: error?.data?.error || 'Не удалось открыть содержимое rule-provider.' };
      }
      inspectorLoading = false;
      renderProviderInspector();
      setNotice(error?.data?.error || 'Не удалось открыть содержимое rule-provider.', 'danger');
    }
  } finally {
    if (inspectorRequest === controller) {
      inspectorRequest = null;
      if (inspectorLoading) {
        inspectorLoading = false;
        renderProviderInspector();
      }
    }
  }
}

function openProviderInspector(provider, trigger) {
  if (!provider || provider.kind !== 'rule') return;
  inspectorTrigger = trigger;
  inspectedProvider = provider.name;
  inspectorPayload = null; inspectorOffset = 0; inspectorQuery = ''; inspectorLoading = false;
  const input = byId('mihomo-clash-provider-filter');
  if (input) input.value = '';
  renderProviderInspector();
  if (window.matchMedia(MOBILE_LAYOUT_QUERY).matches) {
    root.querySelector('[data-mihomo-provider-inspector-close]')?.focus({ preventScroll: true });
  }
  void loadProviderInspector({ reset: true });
}

function closeProviderInspector() {
  if (active && byId('mihomo-clash-provider-inspector')?.contains(document.activeElement)) {
    const card = [...root.querySelectorAll('[data-provider-key]')].find(el => el.dataset.providerKey === `rule:${inspectedProvider}`);
    (inspectorTrigger?.isConnected ? inspectorTrigger : card)?.focus({ preventScroll: true });
  }
  window.clearTimeout(inspectorSearchTimer);
  if (inspectorRequest) { try { inspectorRequest.abort(); } catch (error) {} }
  inspectorRequest = null; inspectedProvider = ''; inspectorPayload = null; inspectorOffset = 0; inspectorLoading = false;
  renderProviderInspector();
  inspectorTrigger = null;
}

function abortRequests() {
  for (const controller of requests) { try { controller.abort(); } catch (error) {} }
  requests.clear();
  if (inspectorRequest) { try { inspectorRequest.abort(); } catch (error) {} }
  inspectorRequest = null;
  window.clearTimeout(inspectorSearchTimer);
  usageRequest?.abort();
  usageRequest = null;
}

async function loadRuntime(runGeneration, { preserveNotice = false } = {}) {
  root?.setAttribute('aria-busy', 'true');
  const rulesController = new AbortController();
  const providersController = new AbortController();
  requests.add(rulesController); requests.add(providersController);
  try {
    const [nextRules, nextProviders] = await Promise.all([
      fetchMihomoClashRules({ signal: rulesController.signal }),
      fetchMihomoClashProviders({ signal: providersController.signal }),
    ]);
    if (!active || generation !== runGeneration) return;
    rulesPayload = nextRules; providersPayload = nextProviders;
    quotas.update(nextProviders?.providers, timestampMs);
    renderRules(); renderProviders();
    if (!preserveNotice) {
      const counterState = nextRules?.rule_counters?.available
        ? 'Счётчики hits/misses получены от Mihomo.'
        : 'Счётчики hits/misses недоступны для этой версии Mihomo.';
      setNotice(`Правила read-only. ${counterState} Обновление providers выполняется только вручную.`, 'neutral', true);
    }
  } catch (error) {
    if (active && generation === runGeneration
      && !rulesController.signal.aborted && !providersController.signal.aborted) {
      setNotice('Не удалось загрузить rules/providers Mihomo.', 'danger');
    }
  } finally {
    requests.delete(rulesController); requests.delete(providersController);
    root?.setAttribute('aria-busy', 'false');
  }
}

async function providerAction(provider, action) {
  if (!active || pendingProviders.size || providerBatch?.running || !provider) return;
  const key = providerKey(provider);
  const healthcheck = action === 'healthcheck';
  const accepted = await confirmMihomoAction({
    title: healthcheck ? 'Запустить healthcheck provider?' : 'Обновить provider?',
    message: healthcheck
      ? 'Mihomo проверит узлы выбранного proxy provider. Persistent YAML не изменяется.'
      : 'Mihomo загрузит свежие данные выбранного provider. Persistent YAML не изменяется.',
    okText: healthcheck ? 'Проверить' : 'Обновить', cancelText: 'Отменить',
  }, healthcheck ? 'Запустить healthcheck provider?' : 'Обновить provider?');
  if (!accepted || !active) return;
  pendingProviders.add(key); renderProviders();
  try {
    if (healthcheck) await healthcheckMihomoClashProvider(provider.name);
    else await updateMihomoClashProvider(provider.kind, provider.name);
    invalidateMihomoClashGroups();
    if (!active) return;
    setNotice(healthcheck ? 'Healthcheck запущен.' : 'Provider обновлён.', 'positive');
    await loadRuntime(generation);
  } catch (error) {
    setNotice(healthcheck ? 'Не удалось запустить healthcheck.' : 'Не удалось обновить provider.', 'danger');
  } finally { pendingProviders.delete(key); renderProviders(); }
}

async function updateHttpProviders() {
  if (!active || providerBatch?.running || pendingProviders.size || !providerActionEnabled('provider_update')) return;
  const providers = httpProviders();
  if (providers.length < 2) return;
  const accepted = await confirmMihomoAction({
    title: `Обновить HTTP providers (${providers.length})?`,
    message: `Будут обновлены ${providers.length} HTTP providers. Запросы выполняются безопасной очередью по ${PROVIDER_UPDATE_CONCURRENCY} одновременно. Persistent YAML не изменяется.`,
    okText: `Обновить ${providers.length}`,
    cancelText: 'Отменить',
  }, `Обновить ${providers.length} HTTP providers?`);
  if (!accepted || !active) return;

  const runGeneration = generation;
  const batch = { running: true, completed: 0, total: providers.length, updated: 0, failed: 0 };
  providerBatch = batch;
  for (const provider of providers) pendingProviders.add(providerKey(provider));
  renderProviders();
  setNotice(`Обновление HTTP providers: 0/${providers.length}.`, 'neutral');

  let nextIndex = 0;
  async function worker() {
    while (active && generation === runGeneration) {
      const index = nextIndex;
      nextIndex += 1;
      if (index >= providers.length) return;
      const provider = providers[index];
      try {
        await updateMihomoClashProvider(provider.kind, provider.name);
        batch.updated += 1;
      } catch (error) {
        batch.failed += 1;
      } finally {
        pendingProviders.delete(providerKey(provider));
        batch.completed += 1;
        if (active && generation === runGeneration) {
          setNotice(`Обновление HTTP providers: ${batch.completed}/${batch.total}.`, batch.failed ? 'danger' : 'neutral');
          renderProviders();
        }
      }
    }
  }

  const workers = [];
  const workerCount = Math.min(PROVIDER_UPDATE_CONCURRENCY, providers.length);
  for (let index = 0; index < workerCount; index += 1) workers.push(worker());
  // Await the bounded workers rather than starting one Promise per provider.
  for (const workerPromise of workers) await workerPromise;
  if (!active || generation !== runGeneration) return;
  const result = batch;
  providerBatch = null;
  pendingProviders.clear();
  invalidateMihomoClashGroups();
  renderProviders();
  setNotice(`Массовое обновление завершено: обновлено ${result.updated}, с ошибкой ${result.failed}.`, result.failed ? 'danger' : 'positive');
  await loadRuntime(generation, { preserveNotice: true });
}

function bind() {
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';
  byId('mihomo-clash-rules-filter')?.addEventListener('input', (event) => {
    if (searchingProviders()) { providerQuery = event.target.value || ''; renderProviders(); }
    else { focusedRuleKey = null; query = event.target.value || ''; renderRules(); }
    syncSearch();
  });
  byId('mihomo-clash-rules-clear')?.addEventListener('click', () => {
    if (searchingProviders()) { providerQuery = ''; renderProviders(); }
    else { focusedRuleKey = null; query = ''; renderRules(); }
    syncSearch();
    byId('mihomo-clash-rules-filter')?.focus();
  });
  window.matchMedia(MOBILE_LAYOUT_QUERY).addEventListener('change', () => { syncSearch(); renderProviders(); });
  byId('mihomo-clash-provider-kind')?.addEventListener('change', (event) => { providerKind = event.target.value || 'all'; renderProviders(); });
  byId('mihomo-clash-providers-update-http')?.addEventListener('click', () => { void updateHttpProviders(); });
  byId('mihomo-clash-rules-refresh')?.addEventListener('click', () => { if (active) void loadRuntime(generation); });
  byId('mihomo-clash-provider-filter')?.addEventListener('input', (event) => {
    inspectorQuery = event.target.value || '';
    window.clearTimeout(inspectorSearchTimer);
    inspectorSearchTimer = window.setTimeout(() => void loadProviderInspector({ reset: true }), 250);
  });
  byId('mihomo-clash-provider-previous')?.addEventListener('click', () => { inspectorOffset = Math.max(0, inspectorOffset - PROVIDER_PAGE_SIZE); void loadProviderInspector(); });
  byId('mihomo-clash-provider-next')?.addEventListener('click', () => { inspectorOffset += PROVIDER_PAGE_SIZE; void loadProviderInspector(); });
  root.addEventListener('click', (event) => {
    const view = event.target.closest?.('[data-mihomo-rules-view]');
    if (view) { selectMobileView(view.dataset.mihomoRulesView); return; }
    const usage = event.target.closest?.('[data-mihomo-rule-usage]');
    if (usage) {
      const index = Number(usage.dataset.mihomoRuleUsage);
      expandedRule = expandedRule === index ? null : index;
      if (expandedRule !== null && !usageSnapshot && !usageRequest) void loadRuleUsage();
      else renderRules();
      byId('mihomo-clash-rules-rows')?.querySelector(`[data-mihomo-rule-usage="${index}"]`)?.focus({ preventScroll: true });
      return;
    }
    if (event.target.closest?.('[data-mihomo-rule-usage-refresh]')) {
      usageSnapshot = null;
      void loadRuleUsage();
      return;
    }
    const connections = event.target.closest?.('[data-mihomo-rule-connections]');
    if (connections) {
      const rule = rulesPayload?.rules?.find(item => Number(item.index) === Number(connections.dataset.mihomoRuleConnections));
      if (rule) root.dispatchEvent(new CustomEvent('xkeen:mihomo-clash-open-rule-connections', {
        bubbles: true, detail: { type: rule.type, payload: rule.payload || '' },
      }));
      return;
    }
    if (event.target.closest?.('[data-mihomo-provider-inspector-close]')) { closeProviderInspector(); return; }
    const preview = event.target.closest?.('[data-mihomo-rule-provider]');
    if (preview) { openProviderInspector(providerByKey(`rule:${preview.dataset.mihomoRuleProvider}`), preview); return; }
    const card = event.target.closest?.('[data-provider-key]');
    if (!card) return;
    const provider = providerByKey(card.dataset.providerKey);
    if (event.target.closest?.('[data-mihomo-provider-inspect]')) { openProviderInspector(provider, card); return; }
    if (event.target.closest?.('[data-mihomo-provider-update]')) void providerAction(provider, 'update');
    if (event.target.closest?.('[data-mihomo-provider-healthcheck]')) void providerAction(provider, 'healthcheck');
    if (provider?.kind === 'rule' && !event.target.closest?.('button, select, input, a')) openProviderInspector(provider, card);
  });
  root.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && inspectedProvider) { closeProviderInspector(); return; }
    if (!['Enter', ' '].includes(event.key)) return;
    const card = event.target.closest?.('[data-provider-key].is-inspectable');
    if (!card || event.target.closest?.('button, select, input, a')) return;
    const provider = providerByKey(card.dataset.providerKey);
    if (!provider) return;
    event.preventDefault();
    openProviderInspector(provider, card);
  });
}

export function initMihomoClashRules() {
  root = byId('mihomo-clash-rules');
  if (!root) return false;
  bind(); syncSearch(); renderRules(); renderProviders(); renderProviderInspector(); return true;
}

export function activateMihomoClashRules(nextCapabilities = {}) {
  if (!root && !initMihomoClashRules()) return false;
  deactivateMihomoClashRules();
  active = true; capabilities = nextCapabilities || {}; generation += 1;
  window.clearInterval(relativeTimeTimer);
  relativeTimeTimer = window.setInterval(() => { if (active) renderProviders(); }, 60000);
  void loadRuntime(generation); return true;
}

export function deactivateMihomoClashRules() {
  active = false; generation += 1; window.clearInterval(relativeTimeTimer); relativeTimeTimer = 0;
  providerBatch = null; pendingProviders.clear(); abortRequests(); closeProviderInspector();
  usageSnapshot = null; usageError = false; expandedRule = null;
  root?.setAttribute('aria-busy', 'false'); return true;
}

export function focusMihomoClashRule(rule, payload = '') {
  focusedRuleKey = rule ? usageKey(rule, payload) : null;
  query = [rule, payload].filter(Boolean).join(' ');
  selectMobileView('rules');
  renderRules();
}

export const mihomoClashRulesApi = Object.freeze({
  init: initMihomoClashRules,
  activate: activateMihomoClashRules,
  deactivate: deactivateMihomoClashRules,
  focusRule: focusMihomoClashRule,
});
