import { iconHtml } from 'xk-core/js/ui/operator_icons.js';
import { normalizedRuleType } from './state.js';
import { confirmMihomoAction } from '../mihomo_runtime.js';
import {
  blockMihomoClashConnectionSmart,
  disconnectAllMihomoClashConnections,
  disconnectMatchedMihomoClashConnections,
  disconnectMihomoClashConnection,
  fetchMihomoClashConnections,
  fetchMihomoClashGroups,
  mihomoClashConnectionsWsUrl,
  requestMihomoClashWsToken,
} from './client.js';
import {
  connectMihomoTelemetry,
  subscribeMihomoTelemetry,
} from './telemetry.js';
import { mihomoCountryFlag, mihomoNodeCountryCode, mihomoNodeDisplayName } from './visuals.js';
import { animateScreenEnter } from 'xk-core/js/pages/screen_motion.js';
import { MOBILE_LAYOUT_QUERY } from 'xk-core/js/ui/responsive.js';

const HTTP_FALLBACK_INTERVAL_MS = 2000;
const STREAM_STALE_MS = 10000;
const MAX_RECONNECT_DELAY_MS = 15000;
const PAGE_SIZE = 100;
const MAX_CLOSED_CONNECTIONS = 300;

let root = null;
let active = false;
let capabilities = {};
let snapshot = null;
let actionableSnapshot = false;
let previousTotals = null;
let rates = { download: 0, upload: 0 };
let filterText = '';
let exactFilter = null;
let visibleLimit = PAGE_SIZE;
let matchedRun = null;
let networkFilter = 'all';
let sortMode = 'traffic';
let sortDirection = 'desc';
let connectionView = 'active';
let closedConnections = new Map();
let ws = null;
let request = null;
let visualRequest = null;
let timer = 0;
let generation = 0;
let reconnectAttempt = 0;
let selectedId = '';
let pendingId = '';
let pendingSmartBlockId = '';
let pendingAll = false;
let routeVisuals = new Map();
let routeVisualsAttempted = false;
let telemetryUnsubscribe = null;
let telemetryFallbackTriggered = false;
let scrollTimer = 0;
let mobileLayout;
let rowsPending = false;
const rowCache = new WeakMap();
const inspectorMarkup = new WeakMap();

// Keep copy buttons and the browser's scroll anchor intact during telemetry.
function updateInspectorMarkup(element, markup) {
  if (inspectorMarkup.get(element) === markup) return;
  element.innerHTML = markup;
  inspectorMarkup.set(element, markup);
}

function byId(id) { return document.getElementById(id); }

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatBytes(value, suffix = '') {
  const bytes = Math.max(0, Number(value) || 0);
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let size = bytes;
  let index = 0;
  while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1; }
  const digits = index === 0 || size >= 100 ? 0 : (size >= 10 ? 1 : 2);
  return `${size.toFixed(digits)} ${units[index]}${suffix}`;
}

function startTime(row) {
  const value = Date.parse(String(row?.start || ''));
  return Number.isFinite(value) ? value : 0;
}

function formatAge(row) {
  const started = startTime(row);
  if (!started) return '—';
  const closedAt = Date.parse(String(row?.closed_at || ''));
  const ended = Number.isFinite(closedAt) ? closedAt : Date.now();
  const seconds = Math.max(0, Math.floor((ended - started) / 1000));
  if (seconds < 60) return `${seconds} с`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} мин`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} ч ${Math.floor((seconds % 3600) / 60)} мин`;
  return `${Math.floor(seconds / 86400)} д`;
}

function uidDisplay(metadata) {
  const value = metadata?.uid;
  if (value === null || value === undefined || value === '') return '';
  // On router-forwarded traffic Mihomo commonly reports UID 0 because there
  // is no meaningful local process owner. Treat it as unavailable instead of
  // repeating a misleading "not detected" row for every connection.
  if (Number(value) === 0) return '';
  return String(value);
}

function formatTimestamp(value) {
  const parsed = Date.parse(String(value || ''));
  if (!Number.isFinite(parsed)) return String(value || '—');
  return new Intl.DateTimeFormat('ru-RU', {
    day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).format(new Date(parsed)).replace(',', ' ·');
}

function destination(row) {
  const metadata = row?.metadata || {};
  const host = metadata.sniff_host || metadata.host || metadata.destination_ip || '—';
  return metadata.destination_port ? `${host}:${metadata.destination_port}` : host;
}

function destinationHost(row) {
  const metadata = row?.metadata || {};
  return metadata.sniff_host || metadata.host || metadata.destination_ip || '';
}

function distinctRemoteDestination(metadata) {
  const remote = String(metadata?.remote_destination || '').trim();
  if (!remote) return '';
  const ip = String(metadata?.destination_ip || '').trim();
  const port = String(metadata?.destination_port || '').trim();
  if (ip && (remote === ip || (port && remote === `${ip}:${port}`))) return '';
  return remote;
}

function source(row) {
  const metadata = row?.metadata || {};
  const address = metadata.source_port ? `${metadata.source_ip}:${metadata.source_port}` : metadata.source_ip;
  return { name: metadata.source_name || '', address: address || '—' };
}

function deviceNameMarkup(name, ip) {
  if (!name) return '';
  return `<span class="xk-mihomo-device-name" title="Имя устройства для ${escapeHtml(ip)}">${escapeHtml(name)}</span>`;
}

function routeText(row) {
  const chains = Array.isArray(row?.chains) ? row.chains : [];
  return chains.length ? chains.join(' → ') : '—';
}

function rebuildRouteVisuals(next) {
  routeVisuals = new Map();
  const groups = [
    ...(Array.isArray(next?.groups) ? next.groups : []),
    ...(next?.global_group && typeof next.global_group === 'object' ? [next.global_group] : []),
  ];
  for (const group of groups) {
    const name = String(group?.name || '');
    if (name) routeVisuals.set(name, { icon: String(group?.icon || ''), kind: 'group' });
    for (const node of Array.isArray(group?.nodes) ? group.nodes : []) {
      const nodeName = String(node?.name || '');
      if (nodeName && !routeVisuals.has(nodeName)) routeVisuals.set(nodeName, { icon: String(node?.icon || ''), kind: 'node' });
    }
  }
}

function ensureRouteVisuals(runGeneration) {
  if (!active || runGeneration !== generation || routeVisualsAttempted || visualRequest) return;
  const rows = Array.isArray(snapshot?.connections) ? snapshot.connections : [];
  if (!rows.length) return;
  routeVisualsAttempted = true;
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  visualRequest = controller;
  void fetchMihomoClashGroups({ signal: controller?.signal })
    .then((next) => {
      if (!active || runGeneration !== generation) return;
      rebuildRouteVisuals(next);
      renderLiveRows();
      renderInspector();
    })
    .catch(() => {})
    .finally(() => {
      if (visualRequest === controller) visualRequest = null;
    });
}

function routeHopMarkup(name) {
  const rawName = String(name || '');
  const visual = routeVisuals.get(rawName) || {};
  let marker = '';
  let displayName = rawName;
  if (visual.kind === 'group' && visual.icon) {
    marker = `<span class="xk-mihomo-connection-route-icon"><img src="${escapeHtml(visual.icon)}" alt="" loading="lazy" referrerpolicy="no-referrer"></span>`;
  } else if (visual.kind === 'group') {
    marker = `<span class="xk-mihomo-connection-route-icon is-default" aria-hidden="true">${iconHtml('dns')}</span>`;
  } else {
    const countryCode = mihomoNodeCountryCode(rawName);
    const flag = mihomoCountryFlag(countryCode);
    displayName = mihomoNodeDisplayName(rawName, countryCode);
    if (flag.svg) {
      marker = `<span class="xk-mihomo-connection-flag" data-country="${escapeHtml(flag.code)}" role="img" aria-label="${escapeHtml(flag.label)}" title="${escapeHtml(flag.label)}">${flag.svg}</span>`;
    } else if (visual.icon) {
      marker = `<span class="xk-mihomo-connection-route-icon"><img src="${escapeHtml(visual.icon)}" alt="" loading="lazy" referrerpolicy="no-referrer"></span>`;
    }
  }
  return `<span class="xk-mihomo-connection-route-hop">${marker}<span>${escapeHtml(displayName || rawName)}</span></span>`;
}

function routeMarkup(row) {
  const chains = Array.isArray(row?.chains) ? row.chains : [];
  if (!chains.length) return '—';
  return `<span class="xk-mihomo-connection-route">${chains.map((name, index) => `${index ? '<span class="xk-mihomo-connection-route-arrow" aria-hidden="true">→</span>' : ''}${routeHopMarkup(name)}`).join('')}</span>`;
}

function routeEvidenceBadge(explanation) {
  const evidence = explanation && typeof explanation === 'object' ? explanation : null;
  if (!evidence) return '';
  const confirmed = evidence.confirmed === true && evidence.complete === true;
  const label = confirmed ? 'Подтверждён' : 'Неполные данные';
  const tooltip = confirmed
    ? 'Mihomo подтвердил полную цепочку маршрута'
    : 'Mihomo не предоставил достаточно данных для подтверждения всей цепочки';
  return `<span class="xk-mihomo-route-evidence ${confirmed ? 'is-confirmed' : 'is-partial'}" aria-label="${escapeHtml(tooltip)}" title="${escapeHtml(tooltip)}">${escapeHtml(label)}</span>`;
}

function searchText(row) {
  const metadata = row?.metadata || {};
  return [
    row?.id, metadata.source_name, metadata.source_ip, metadata.host, metadata.sniff_host, metadata.network,
    metadata.destination_ip, metadata.remote_destination, metadata.dns_mode,
    metadata.source_ip_asn, metadata.destination_ip_asn,
    ...(Array.isArray(metadata.source_geoip) ? metadata.source_geoip : []),
    ...(Array.isArray(metadata.destination_geoip) ? metadata.destination_geoip : []),
    metadata.inbound_ip, metadata.inbound_name, metadata.process, metadata.process_path,
    row?.rule, row?.rule_payload, row?.closed_at,
    ...(row?.chains || []), ...(row?.provider_chains || []),
  ].join(' ').toLocaleLowerCase('ru');
}

function sortValue(row, mode) {
  if (mode === 'age') return startTime(row);
  if (mode === 'source') return `${source(row).name} ${source(row).address}`.trim();
  if (mode === 'destination') return destination(row);
  if (mode === 'route') return routeText(row);
  return (Number(row?.upload) || 0) + (Number(row?.download) || 0);
}

function matchesExactFilter(row, filter) {
  if (!filter) return true;
  const metadata = row?.metadata || {};
  const value = filter.value;
  switch (filter.kind) {
    case 'source': return metadata.source_ip === value;
    case 'host': return [metadata.host, metadata.sniff_host].some(item => item === value);
    case 'destination': return metadata.destination_ip === value;
    case 'route': return (row?.chains || []).includes(value);
    case 'rule': return normalizedRuleType(row?.rule) === normalizedRuleType(filter.type)
      && String(row?.rule_payload || '') === value;
    case 'network': return String(metadata.network || '').toLowerCase() === value.toLowerCase();
    default: return true;
  }
}

function filteredRows() {
  const sourceRows = connectionView === 'closed'
    ? Array.from(closedConnections.values())
    : (Array.isArray(snapshot?.connections) ? snapshot.connections : []);
  const query = filterText.trim().toLocaleLowerCase('ru');
  const filtered = sourceRows.filter((row) => {
    const network = String(row?.metadata?.network || '').toLowerCase();
    return matchesExactFilter(row, exactFilter)
      && (networkFilter === 'all' || network === networkFilter) && (!query || searchText(row).includes(query));
  });
  filtered.sort((a, b) => {
    const aValue = sortValue(a, sortMode);
    const bValue = sortValue(b, sortMode);
    const comparison = typeof aValue === 'number' && typeof bValue === 'number'
      ? aValue - bValue
      : String(aValue).localeCompare(String(bValue), 'ru', { numeric: true, sensitivity: 'base' });
    return sortDirection === 'asc' ? comparison : -comparison;
  });
  return filtered;
}

function hasFilter() { return !!(exactFilter || filterText.trim() || networkFilter !== 'all'); }

const FILTER_LABELS = {
  source: 'Устройство', host: 'Домен', destination: 'IP назначения', route: 'Маршрут',
  rule: 'Правило', network: 'Протокол',
};

function renderFilterActions(count) {
  const chip = byId('mihomo-clash-connection-exact-filter');
  if (chip) {
    chip.hidden = !exactFilter;
    const text = chip.querySelector('span');
    const label = exactFilter ? `${FILTER_LABELS[exactFilter.kind] || 'Фильтр'} · ${exactFilter.value || exactFilter.type}` : '';
    if (text && text.textContent !== label) text.textContent = label;
  }
  const countText = byId('mihomo-clash-connections-result-count');
  if (countText) {
    const received = connectionView === 'closed' ? closedConnections.size : (snapshot?.connections?.length || 0);
    const total = connectionView === 'closed' ? received : (snapshot?.total_connections ?? received);
    countText.hidden = !hasFilter() && count <= visibleLimit && total === received;
    const label = `Показано ${Math.min(visibleLimit, count)} · найдено ${count} · получено ${received} из ${total}`;
    if (countText.textContent !== label) countText.textContent = label;
    countText.dataset.tone = total > received ? 'warning' : 'neutral';
  }
  const more = byId('mihomo-clash-connections-more');
  if (more) more.hidden = count <= visibleLimit;
  const close = byId('mihomo-clash-disconnect-matched');
  if (close) {
    close.hidden = connectionView !== 'active' || !hasFilter();
    close.disabled = !count || !actionableSnapshot || !!matchedRun || capabilities.connection_disconnect === false
      || ['error', 'stale', 'paused'].includes(root?.dataset.streamState);
  }
}

function selectedRow() {
  return (snapshot?.connections || []).find((item) => item.id === selectedId)
    || closedConnections.get(selectedId)
    || null;
}

function setText(id, value) {
  const element = byId(id);
  if (element && element.textContent !== String(value)) element.textContent = String(value);
}

function setNotice(value, tone = 'neutral') {
  const notice = byId('mihomo-clash-connections-notice');
  if (!notice) return;
  notice.textContent = String(value || '');
  notice.dataset.tone = tone;
}

function setStreamState(state, copy) {
  if (['error', 'stale', 'paused', 'connecting', 'reconnecting'].includes(state)) actionableSnapshot = false;
  if (root) root.dataset.streamState = state;
  const close = byId('mihomo-clash-disconnect-matched');
  if (close && !actionableSnapshot) close.disabled = true;
  setText('mihomo-clash-stream-state', copy);
}

function setFallbackNotice() {
  const bounded = snapshot?.truncated
    ? ` Показаны первые ${snapshot.connections.length} соединений из ${snapshot.total_connections}.`
    : '';
  setNotice(`HTTP fallback активен: обновление каждые 2 секунды.${bounded}`, bounded ? 'warning' : 'neutral');
}

function updateRates(next, receivedAt = Date.now()) {
  const download = Math.max(0, Number(next?.download_total) || 0);
  const upload = Math.max(0, Number(next?.upload_total) || 0);
  if (previousTotals) {
    const seconds = Math.max(.1, (receivedAt - previousTotals.receivedAt) / 1000);
    rates.download = download >= previousTotals.download ? (download - previousTotals.download) / seconds : 0;
    rates.upload = upload >= previousTotals.upload ? (upload - previousTotals.upload) / seconds : 0;
  } else {
    rates = { download: 0, upload: 0 };
  }
  previousTotals = { download, upload, receivedAt };
}

function renderSummary() {
  setText('mihomo-clash-connection-count', snapshot?.total_connections || 0);
  setText('mihomo-clash-active-tab-count', snapshot?.total_connections || 0);
  setText('mihomo-clash-closed-count', closedConnections.size);
  setText('mihomo-clash-download-rate', formatBytes(rates.download, '/с'));
  setText('mihomo-clash-upload-rate', formatBytes(rates.upload, '/с'));
  setText('mihomo-clash-download-total', `всего ${formatBytes(snapshot?.download_total || 0)}`);
  setText('mihomo-clash-upload-total', `всего ${formatBytes(snapshot?.upload_total || 0)}`);
  setText('mihomo-clash-memory', snapshot?.memory == null ? '—' : formatBytes(snapshot.memory));
  const disconnectAll = byId('mihomo-clash-disconnect-all');
  if (disconnectAll) disconnectAll.disabled = pendingAll || !(snapshot?.total_connections > 0) || capabilities.connection_disconnect === false;
}

function filterButton(value, label, content, className = '', kind = '', ruleType = '') {
  if (!value && !(kind === 'rule' && ruleType)) return content || '—';
  return `<button type="button" class="xk-mihomo-connection-value ${className}${label === 'протоколу' ? ' xk-mihomo-connection-protocol' : ''}" data-mihomo-connection-filter="${escapeHtml(value)}" data-filter-kind="${escapeHtml(kind)}" data-filter-rule-type="${escapeHtml(ruleType)}" aria-label="Фильтровать по ${escapeHtml(label)}">${content || escapeHtml(value)}</button>`;
}

function copyButton(value, label) {
  if (!value) return '';
  return `<button type="button" class="xk-mihomo-connection-copy btn-secondary btn-icon" data-mihomo-connection-copy="${escapeHtml(value)}" aria-label="Копировать ${escapeHtml(label)}" title="Копировать ${escapeHtml(label)}">${iconHtml('duplicate')}</button>`;
}

function rowMarkup(row) {
  const origin = source(row);
  const metadata = row?.metadata || {};
  const network = String(metadata.network || '—').toUpperCase();
  const traffic = `<span class="xk-mihomo-connection-download">${iconHtml('download')}<span class="xk-visually-hidden">Получено: </span>${escapeHtml(formatBytes(row?.download || 0))}</span><span class="xk-mihomo-connection-upload">${iconHtml('upload')}<span class="xk-visually-hidden">Отправлено: </span>${escapeHtml(formatBytes(row?.upload || 0))}</span>`;
  const route = routeText(row);
  const rule = [row?.rule, row?.rule_payload].filter(Boolean).join(' · ') || 'Правило —';
  const sourceFilter = metadata.source_ip;
  const closed = connectionView === 'closed';
  const smartBlock = String(metadata.smart_block || '').toLowerCase() === 'normal';
  return `<tr data-connection-id="${escapeHtml(row.id)}" data-connection-state="${closed ? 'closed' : 'active'}" tabindex="0" aria-label="Открыть детали соединения ${escapeHtml(destination(row))}">
    <td data-label="Источник"><strong>${filterButton(sourceFilter, 'источнику', `<span class="xk-mihomo-connection-source-address">${escapeHtml(origin.address)}</span>${deviceNameMarkup(origin.name, metadata.source_ip)}`, '', 'source')}</strong><small>${filterButton(metadata.network, 'протоколу', escapeHtml(network), '', 'network')}</small></td>
    <td data-label="Назначение"><strong>${filterButton(destinationHost(row), 'назначению', escapeHtml(destination(row)), '', metadata.sniff_host || metadata.host ? 'host' : 'destination')}</strong><small>${filterButton(metadata.destination_ip, 'IP назначения', escapeHtml(metadata.destination_ip || ''), '', 'destination')}</small></td>
    <td data-label="Маршрут"><strong>${filterButton((row?.chains || [])[0], 'маршруту', routeMarkup(row), 'xk-mihomo-connection-route-filter', 'route')}</strong><small>${filterButton(row?.rule_payload || '', 'правилу', escapeHtml(rule), '', 'rule', row?.rule || '')}</small></td>
    <td data-label="Трафик"><strong class="xk-mihomo-connection-traffic">${traffic}</strong></td>
    <td data-label="Возраст"><strong class="xk-mihomo-connection-age">${escapeHtml(formatAge(row))}</strong></td>
    <td data-label="Действие">${closed ? '<span class="xk-mihomo-closed-mark">Закрыто</span>' : `<span class="xk-mihomo-connection-actions">${smartBlock ? `<button type="button" class="btn-secondary btn-icon xk-mihomo-connection-smart-block" data-mihomo-connection-smart-block="${escapeHtml(row.id)}" aria-label="Заблокировать узел Smart для этого хоста" title="Smart: заблокировать узел для этого хоста" ${pendingSmartBlockId ? 'disabled' : ''}>${pendingSmartBlockId === row.id ? iconHtml('loading') : iconHtml('alert')}</button>` : ''}<button type="button" class="btn-secondary btn-icon xk-mihomo-connection-close" data-mihomo-connection-close="${escapeHtml(row.id)}" aria-label="Завершить соединение" title="Завершить соединение" ${pendingId ? 'disabled' : ''}>${pendingId === row.id ? iconHtml('loading') : iconHtml('close')}</button></span>`}</td>
  </tr>`;
}

// A snapshot normally changes only the two counters and the session age.
// Keep the card, its icons and the button under the user's finger in place.
function syncRows(body, visibleRows) {
  const existing = new Map(Array.from(body.rows, el => [el.dataset.connectionId, el]));
  const ordered = [];
  const fresh = [];
  for (const row of visibleRows) {
    const id = String(row.id);
    const el = existing.get(id);
    const cached = rowCache.get(el);
    const key = JSON.stringify([connectionView, row.metadata, row.chains, row.rule, row.rule_payload, pendingId, pendingSmartBlockId]);
    if (cached && cached.key === key && cached.visuals === routeVisuals) {
      existing.delete(id);
      const { download, upload, age } = cached;
      const received = formatBytes(row.download);
      const sent = formatBytes(row.upload);
      const duration = formatAge(row);
      if (download.data !== received) download.data = received;
      if (upload.data !== sent) upload.data = sent;
      if (age.data !== duration) age.data = duration;
      ordered.push(el);
    } else {
      fresh.push({ index: ordered.length, key, row });
      ordered.push(null);
    }
  }
  for (const el of existing.values()) el.remove();
  if (fresh.length) {
    const staging = document.createElement('tbody');
    staging.innerHTML = fresh.map(({ row }) => rowMarkup(row)).join('');
    fresh.forEach(({ index, key }, i) => {
      const el = staging.rows[i];
      rowCache.set(el, {
        key, visuals: routeVisuals,
        download: el.querySelector('.xk-mihomo-connection-download').lastChild,
        upload: el.querySelector('.xk-mihomo-connection-upload').lastChild,
        age: el.querySelector('.xk-mihomo-connection-age').firstChild,
      });
      ordered[index] = el;
    });
  }
  let cursor = body.firstElementChild;
  for (const el of ordered) {
    if (el === cursor) cursor = cursor.nextElementSibling;
    else if (body.moveBefore && el.parentNode === body) body.moveBefore(el, cursor);
    else body.insertBefore(el, cursor);
  }
}

function renderRows() {
  rowsPending = false;
  const body = byId('mihomo-clash-connections-rows');
  const empty = byId('mihomo-clash-connections-empty');
  if (!body || !empty) return;
  const matches = filteredRows();
  const visibleRows = matches.slice(0, visibleLimit);
  renderFilterActions(matches.length);
  syncRows(body, visibleRows);
  empty.hidden = visibleRows.length > 0;
  if (!visibleRows.length) empty.textContent = hasFilter()
    ? 'Соединения по текущему фильтру не найдены.'
    : (connectionView === 'closed' ? 'Недавно закрытых соединений нет.' : 'Активных соединений нет.');
  const sortSelect = byId('mihomo-clash-connections-sort');
  if (sortSelect) sortSelect.value = sortMode;
  const sortDirectionButton = byId('mihomo-clash-connections-sort-direction');
  if (sortDirectionButton) sortDirectionButton.dataset.mihomoConnectionSort = sortMode;
  root?.querySelectorAll('[data-mihomo-connection-sort]').forEach((button) => {
    const activeSort = button.dataset.mihomoConnectionSort === sortMode;
    button.classList.toggle('is-active', activeSort);
    button.setAttribute('aria-sort', activeSort ? (sortDirection === 'asc' ? 'ascending' : 'descending') : 'none');
    const indicator = button.querySelector('span');
    if (indicator) indicator.innerHTML = iconHtml(activeSort ? (sortDirection === 'asc' ? 'move-up' : 'move-down') : 'sort');
  });
}

function renderViewTabs() {
  root?.querySelectorAll('[data-mihomo-connections-view]').forEach((button) => {
    const selected = button.dataset.mihomoConnectionsView === connectionView;
    button.classList.toggle('is-active', selected);
    button.setAttribute('aria-selected', selected ? 'true' : 'false');
  });
  const clear = byId('mihomo-clash-closed-clear');
  if (clear) clear.hidden = connectionView !== 'closed' || !closedConnections.size;
  const disconnectAllButton = byId('mihomo-clash-disconnect-all');
  if (disconnectAllButton) disconnectAllButton.hidden = connectionView === 'closed';
}

function renderInspector() {
  const inspector = byId('mihomo-clash-connection-inspector');
  const summary = byId('mihomo-clash-connection-inspector-summary');
  const details = byId('mihomo-clash-connection-inspector-details');
  if (!inspector || !summary || !details) return;
  const ruleLink = byId('mihomo-clash-connection-rule-link');
  const title = byId('mihomo-clash-connection-inspector-title');
  const sourceCopy = byId('mihomo-clash-connection-inspector-source');
  const disconnect = byId('mihomo-clash-connection-inspector-disconnect');
  const smartBlock = byId('mihomo-clash-connection-inspector-smart-block');
  const row = selectedRow();
  if (!row) {
    if (inspector.contains(document.activeElement)) {
      const trigger = [...root.querySelectorAll('[data-connection-id]')]
        .find(item => item.dataset.connectionId === inspector.dataset.inspectedConnection);
      if (trigger) trigger.focus({ preventScroll: true });
      else if (!window.matchMedia(MOBILE_LAYOUT_QUERY).matches) byId('mihomo-clash-connections-filter')?.focus({ preventScroll: true });
    }
    inspector.inert = true;
    inspector.hidden = true;
    return;
  }
  if (ruleLink) ruleLink.hidden = !row?.rule;
  const copyAll = byId('mihomo-clash-connection-copy');
  if (copyAll) copyAll.hidden = false;
  const metadata = row.metadata || {};
  const origin = source(row);
  const closed = closedConnections.has(row.id);
  const host = destination(row);
  const sourceText = [origin.name, origin.address].filter(Boolean).join(' · ');
  if (title && title.textContent !== host) title.textContent = host;
  if (sourceCopy && sourceCopy.textContent !== sourceText) sourceCopy.textContent = sourceText;
  const newConnection = inspector.hidden || inspector.dataset.inspectedConnection !== row.id;
  inspector.dataset.connectionState = closed ? 'closed' : 'active';
  if (disconnect) {
    disconnect.hidden = closed || capabilities.connection_disconnect === false;
    disconnect.disabled = Boolean(pendingId);
    disconnect.dataset.mihomoConnectionClose = row.id;
    updateInspectorMarkup(disconnect, `${pendingId === row.id ? iconHtml('loading') : iconHtml('close')}<span>${pendingId === row.id ? 'Завершение…' : 'Завершить соединение'}</span>`);
  }
  if (smartBlock) {
    smartBlock.hidden = closed || metadata.smart_block !== 'normal';
    smartBlock.disabled = Boolean(pendingSmartBlockId);
    smartBlock.dataset.mihomoConnectionSmartBlock = row.id;
    updateInspectorMarkup(smartBlock, `${pendingSmartBlockId === row.id ? iconHtml('loading') : iconHtml('alert')}<span>${pendingSmartBlockId === row.id ? 'Применение…' : 'Smart: заблокировать узел для хоста'}</span>`);
  }
  const rule = [row.rule, row.rule_payload].filter(Boolean).join(' · ') || '—';
  const traffic = `↓ ${formatBytes(row.download || 0)} · ↑ ${formatBytes(row.upload || 0)}`;
  const summaryFields = [
    ['Состояние', closed ? 'Недавно закрыто' : 'Активно', 'status'],
    ['Цепочка', `<span class="xk-mihomo-route-summary">${(row.chains || []).map((name, index) => `${index ? ' → ' : ''}${filterButton(name, 'маршруту', routeHopMarkup(name), '', 'route')}`).join('') || '—'}${routeEvidenceBadge(row.routing_explanation)}</span>`, 'route'],
    ['Правило', filterButton(row.rule_payload || '', 'правилу', escapeHtml(rule), '', 'rule', row.rule || ''), 'rule'],
    ['Трафик', '', 'traffic'],
  ];
  updateInspectorMarkup(summary, summaryFields.map(([label, value, kind]) => `<div data-summary-kind="${kind}"><dt>${escapeHtml(label)}</dt><dd>${value}</dd></div>`).join(''));
  const counter = summary.querySelector('[data-summary-kind="traffic"] dd');
  if (counter.textContent !== traffic) counter.textContent = traffic;
  const fields = [
    ['IP назначения', metadata.destination_ip, metadata.destination_ip],
    ['ASN назначения', metadata.destination_ip_asn, metadata.destination_ip_asn],
    ['Геолокация назначения', (Array.isArray(metadata.destination_geoip) ? metadata.destination_geoip : []).join(' · ')],
    ['Удалённый адрес', distinctRemoteDestination(metadata), distinctRemoteDestination(metadata)],
    ['Сеть', metadata.network, metadata.network], ['Тип', metadata.type],
    ['DNS режим', metadata.dns_mode],
    ['Inbound', metadata.inbound_name],
    ['Inbound адрес', [metadata.inbound_ip, metadata.inbound_port].filter(Boolean).join(':')],
    ['Inbound user', metadata.inbound_user],
    ['Процесс', metadata.process], ['Путь процесса', metadata.process_path], ['UID', uidDisplay(metadata)],
    ['ASN источника', metadata.source_ip_asn, metadata.source_ip_asn],
    ['Геолокация источника', (Array.isArray(metadata.source_geoip) ? metadata.source_geoip : []).join(' · ')],
    ['Provider chain', (row.provider_chains || []).join(' → ')],
    ['Начало', formatTimestamp(row.start), '', row.start],
    ...(closed
      ? [
        ['Закрыто', formatTimestamp(row.closed_at), '', row.closed_at],
      ]
      : []),
  ].filter(([, value]) => value !== null && value !== undefined && value !== '');
  const durationLabel = closed ? 'Длительность сеанса' : 'Длительность';
  const duration = formatAge(row);
  const fieldFilterKinds = { 'IP назначения': 'destination', 'Сеть': 'network' };
  const staticDetails = fields.map(([label, value, filterValue, copyValue]) => `<div><dt>${escapeHtml(label)}</dt><dd><span>${filterValue ? filterButton(filterValue, label, escapeHtml(value), '', fieldFilterKinds[label] || '') : escapeHtml(value)}</span>${copyButton(copyValue || value, label)}</dd></div>`).join('');
  updateInspectorMarkup(details, staticDetails + `<div><dt>${durationLabel}</dt><dd><span></span>${copyButton('—', durationLabel)}</dd></div>`);
  const age = details.lastElementChild.querySelector('dd span');
  if (age.textContent !== duration) {
    age.textContent = duration;
    details.lastElementChild.querySelector('button').dataset.mihomoConnectionCopy = duration;
  }
  inspector.dataset.inspectedConnection = row.id;
  inspector.inert = false;
  inspector.hidden = false;
  if (newConnection) inspector.querySelector('.xk-mihomo-connection-inspector-body').scrollTop = 0;
}

function renderLiveRows() {
  if (scrollTimer) rowsPending = true;
  else renderRows();
}

function render({ immediate = false } = {}) {
  renderSummary();
  renderViewTabs();
  if (immediate) renderRows();
  else renderLiveRows();
  renderInspector();
}

// Traffic sorting can move cards mid-swipe. Keep ingesting every snapshot
// (including closed sessions), then paint just the latest order after inertia.
function onListScroll(event) {
  if (!mobileLayout.matches) return;
  if (event.target !== document && !event.target.contains?.(byId('mihomo-clash-connections-rows'))) return;
  window.clearTimeout(scrollTimer);
  scrollTimer = window.setTimeout(() => {
    scrollTimer = 0;
    if (rowsPending) renderRows();
  }, 150);
}

function rememberClosedConnections(nextConnections, closedAt = Date.now(), authoritative = true) {
  const previous = Array.isArray(snapshot?.connections) ? snapshot.connections : [];
  const nextIds = new Set(nextConnections.map((row) => row.id));
  if (authoritative) {
    for (const row of previous) {
      if (!nextIds.has(row.id) && row?.id) {
        closedConnections.delete(row.id);
        closedConnections.set(row.id, { ...row, closed_at: new Date(closedAt).toISOString() });
      }
    }
  }
  for (const row of nextConnections) closedConnections.delete(row.id);
  while (closedConnections.size > MAX_CLOSED_CONNECTIONS) {
    closedConnections.delete(closedConnections.keys().next().value);
  }
}

export function reconcileMihomoClosedConnectionsForTest(previousRows, nextRows, options = {}) {
  const priorSnapshot = snapshot;
  const priorClosed = closedConnections;
  try {
    snapshot = { connections: Array.isArray(previousRows) ? previousRows : [] };
    closedConnections = new Map();
    rememberClosedConnections(Array.isArray(nextRows) ? nextRows : [], options.closedAt || 0, options.authoritative !== false);
    return Array.from(closedConnections.values());
  } finally {
    snapshot = priorSnapshot;
    closedConnections = priorClosed;
  }
}

function applySnapshot(next, receivedAt = Date.now(), actionable = true) {
  if (!next || Number(next.schema_version) !== 1) return false;
  updateRates(next, receivedAt);
  // A missing ID in a truncated snapshot is not proof that the connection
  // closed; it may simply have moved outside the bounded first page.
  rememberClosedConnections(Array.isArray(next.connections) ? next.connections : [], receivedAt, next.truncated !== true);
  snapshot = next;
  actionableSnapshot = actionable;
  render();
  ensureRouteVisuals(generation);
  return true;
}

function clearScheduled() { if (timer) window.clearTimeout(timer); timer = 0; }

function abortRequest() {
  if (request) { try { request.abort(); } catch (error) {} }
  request = null;
}

function abortVisualRequest() {
  if (visualRequest) { try { visualRequest.abort(); } catch (error) {} }
  visualRequest = null;
}

function closeSocket() {
  const socket = ws;
  ws = null;
  if (socket) { socket.onopen = null; socket.onmessage = null; socket.onerror = null; socket.onclose = null; try { socket.close(); } catch (error) {} }
}

function closeTelemetry() {
  if (telemetryUnsubscribe) {
    try { telemetryUnsubscribe(); } catch (error) {}
    telemetryUnsubscribe = null;
  }
}

function openTelemetry(runGeneration) {
  if (telemetryUnsubscribe) return true;
  telemetryUnsubscribe = subscribeMihomoTelemetry(({ state: nextState, frame, replay }) => {
    if (!active || runGeneration !== generation) return;
    // Keep the user-facing state on HTTP fallback while the shared telemetry
    // socket retries in the background. A failed external WebSocket proxy can
    // otherwise make a healthy HTTP snapshot look permanently stuck at
    // "Переподключение".
    const fallbackRetry = telemetryFallbackTriggered
      && (nextState === 'connecting' || nextState === 'reconnecting');
    const visibleState = fallbackRetry ? 'fallback' : nextState;
    const copy = {
      live: 'Live', connecting: 'Подключение', reconnecting: 'Переподключение',
      stale: 'Устаревшие данные', error: 'Ошибка', fallback: 'HTTP fallback',
    }[visibleState] || visibleState;
    setStreamState(visibleState, copy);
    const receivedConnections = frame?.payload?.connections;
    const freshConnections = !replay && Number(receivedConnections?.schema_version) === 1
      && frame?.payload?.sources?.connections?.state !== 'error'
      && frame?.payload?.sources?.connections?.state !== 'stale';
    if (nextState === 'live' && freshConnections) {
      telemetryFallbackTriggered = false;
      clearScheduled();
      abortRequest();
      scheduleFallback(runGeneration, STREAM_STALE_MS, true);
    }
    if ((nextState !== 'live' || !freshConnections) && !telemetryFallbackTriggered) {
      // The hub is an optimization, never a hard dependency. Keep the
      // existing bounded HTTP snapshot path warm while the socket retries.
      telemetryFallbackTriggered = true;
      void pollSnapshot(runGeneration, true);
    }
    if (frame?.payload?.connections && applySnapshot(frame.payload.connections, Number(frame.received_at_ms) || Date.now(), freshConnections && nextState === 'live')) {
      const trafficLive = frame.payload.sources?.traffic?.state === 'live'
        ? frame.payload.traffic
        : null;
      const upstreamRates = trafficLive || frame.payload.rates;
      if (upstreamRates) {
        rates = {
          download: Math.max(0, Number(upstreamRates.download ?? upstreamRates.download_bps) || 0),
          upload: Math.max(0, Number(upstreamRates.upload ?? upstreamRates.upload_bps) || 0),
        };
        renderSummary();
      }
      if (nextState === 'stale') setNotice('Telemetry Hub: показываем последний успешный кадр.', 'warning');
      else if (nextState === 'live') setNotice('Telemetry Hub активен.', 'positive');
    }
  });
  return connectMihomoTelemetry({ enabled: capabilities.telemetry_stream === true });
}

function scheduleFallback(runGeneration, delay = HTTP_FALLBACK_INTERVAL_MS, watchdog = false) {
  clearScheduled();
  if (capabilities.telemetry_stream === true && !telemetryFallbackTriggered && !watchdog) return;
  timer = window.setTimeout(() => {
    if (!active || runGeneration !== generation) return;
    telemetryFallbackTriggered = true;
    void pollSnapshot(runGeneration);
  }, delay);
}

async function pollSnapshot(runGeneration, immediate = false) {
  if (!active || runGeneration !== generation) return;
  abortRequest();
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  request = controller;
  setStreamState('fallback', 'HTTP fallback');
  if (immediate) root?.setAttribute('aria-busy', 'true');
  try {
    const payload = await fetchMihomoClashConnections({ signal: controller?.signal });
    if (!active || runGeneration !== generation) return;
    capabilities = payload?.capabilities || payload?.payload?.capabilities || capabilities;
    // New envelopes keep the full routing evidence in ``payload``. The
    // compact legacy top-level rows intentionally omit that optional object
    // to stay below the bounded HTTP response budget.
    const snapshotPayload = payload?.payload && typeof payload.payload === 'object'
      ? payload.payload : payload;
    applySnapshot(snapshotPayload, Number(payload?.received_at_ms) || Date.now());
    setFallbackNotice();
  } catch (error) {
    if (!controller?.signal.aborted && active && runGeneration === generation) {
      telemetryFallbackTriggered = true;
      setStreamState('error', 'Ошибка');
      setNotice('Не удалось получить соединения. Повторяем запрос.', 'danger');
    }
  } finally {
    if (request === controller) {
      request = null;
      root?.setAttribute('aria-busy', 'false');
      if (active && runGeneration === generation) scheduleFallback(runGeneration);
    }
  }
}

function reconnectDelay() {
  const base = Math.min(MAX_RECONNECT_DELAY_MS, 1000 * (2 ** Math.min(4, reconnectAttempt)));
  reconnectAttempt += 1;
  return Math.round(base * (.8 + Math.random() * .4));
}

async function openSocket(runGeneration) {
  if (!active || runGeneration !== generation || capabilities.connections_stream === false || typeof WebSocket !== 'function') {
    void pollSnapshot(runGeneration, true); return;
  }
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  request = controller;
  setStreamState(reconnectAttempt ? 'reconnecting' : 'connecting', reconnectAttempt ? 'Переподключение' : 'Подключение');
  try {
    const token = await requestMihomoClashWsToken({
      signal: controller?.signal,
      scope: 'mihomo-clash',
    });
    if (!active || runGeneration !== generation || !token) return;
    // A status refresh and a subview activation may finish their bootstrap at
    // nearly the same time. Replace the older socket before assigning the new
    // one so there is still exactly one live browser stream.
    closeSocket();
    const socket = new WebSocket(mihomoClashConnectionsWsUrl(token));
    ws = socket;
    socket.onopen = () => { if (ws === socket) { reconnectAttempt = 0; setStreamState('live', 'Live'); setNotice('Live stream активен.', 'positive'); } };
    socket.onmessage = (event) => {
      if (!active || ws !== socket) return;
      let message = null;
      try { message = JSON.parse(event.data); } catch (error) { return; }
      if (message?.type !== 'mihomo-clash-connections' || Number(message.schema_version) !== 1) return;
      if (message.state === 'live' && applySnapshot(message.payload, Number(message.received_at_ms) || Date.now())) return;
      if (message.state === 'error') {
        const code = String(message.error?.code || 'stream_failed');
        if (code === 'stream_busy') {
          setStreamState('reconnecting', 'Переподключение');
          setNotice('Предыдущий поток завершается. Подключаемся повторно…', 'neutral');
        } else {
          setNotice(`Live stream: ${code}.`, 'warning');
        }
      }
    };
    socket.onerror = () => {};
    socket.onclose = () => {
      if (ws === socket) ws = null;
      if (!active || runGeneration !== generation) return;
      if (reconnectAttempt >= 3) { void pollSnapshot(runGeneration, true); return; }
      setStreamState('reconnecting', 'Переподключение');
      clearScheduled();
      timer = window.setTimeout(() => void openSocket(runGeneration), reconnectDelay());
    };
  } catch (error) {
    if (!controller?.signal.aborted && active && runGeneration === generation) void pollSnapshot(runGeneration, true);
  } finally {
    if (request === controller) request = null;
  }
}

async function disconnectOne(id) {
  if (!active || pendingId || !id) return;
  const ok = await confirmMihomoAction({
    title: 'Завершить соединение?', message: 'Mihomo немедленно закроет выбранное соединение.',
    okText: 'Завершить', cancelText: 'Оставить', danger: true,
  }, 'Завершить выбранное соединение?');
  if (!ok || !active) return;
  pendingId = id; renderRows(); renderInspector();
  try {
    await disconnectMihomoClashConnection(id);
    setNotice('Команда отправлена. Строка исчезнет после подтверждённого snapshot.', 'positive');
    if (!ws) void pollSnapshot(generation, true);
  } catch (error) {
    setNotice('Не удалось завершить соединение; подтверждённая строка сохранена.', 'danger');
  } finally { pendingId = ''; renderRows(); renderInspector(); }
}

async function blockSmartOne(id) {
  if (!active || pendingSmartBlockId || !id) return;
  const row = (snapshot?.connections || []).find((item) => item.id === id);
  const host = (row && destinationHost(row)) || 'этого хоста';
  const ok = await confirmMihomoAction({
    title: 'Заблокировать узел Smart?',
    message: `Mihomo исключит текущий узел из выбора Smart для ${host} и закроет это соединение.`,
    okText: 'Заблокировать',
    cancelText: 'Оставить',
    danger: true,
  }, 'Заблокировать узел Smart?');
  if (!ok || !active) return;
  pendingSmartBlockId = id;
  renderRows();
  renderInspector();
  try {
    await blockMihomoClashConnectionSmart(id);
    setNotice('Smart-блокировка применена. Список обновится после следующего snapshot.', 'positive');
    if (!ws) void pollSnapshot(generation, true);
  } catch (error) {
    setNotice(error?.data?.code === 'smart_block_not_available'
      ? 'Smart-блокировка для этого соединения недоступна.'
      : 'Не удалось применить Smart-блокировку.', 'danger');
  } finally {
    pendingSmartBlockId = '';
    renderRows();
    renderInspector();
  }
}

async function disconnectAll() {
  const count = Number(snapshot?.total_connections) || 0;
  if (!active || pendingAll || !count) return;
  const ok = await confirmMihomoAction({
    title: `Завершить все соединения (${count})?`,
    message: `Mihomo немедленно закроет ${count} активных соединений. Новые соединения могут появиться сразу после действия.`,
    okText: `Завершить ${count}`, cancelText: 'Отменить', danger: true,
  }, `Завершить все соединения (${count})?`);
  if (!ok || !active) return;
  pendingAll = true; renderSummary();
  try {
    await disconnectAllMihomoClashConnections(count);
    setNotice('Команда отправлена. Список обновится только по следующему snapshot.', 'positive');
    if (!ws) void pollSnapshot(generation, true);
  } catch (error) {
    setNotice(error?.data?.code === 'connection_count_changed'
      ? 'Количество соединений изменилось. Обновите список и подтвердите снова.'
      : 'Не удалось завершить все соединения.', 'danger');
  } finally { pendingAll = false; renderSummary(); }
}

function renderMatchedProgress(message, tone = 'neutral') {
  const status = byId('mihomo-clash-matched-status');
  if (status) {
    status.hidden = !message;
    status.textContent = message || '';
    status.dataset.tone = tone;
  }
  const stop = byId('mihomo-clash-matched-stop');
  if (stop) {
    stop.hidden = !matchedRun?.running;
    stop.disabled = !!matchedRun?.stopping;
  }
}

async function disconnectMatched() {
  if (!active || !actionableSnapshot || matchedRun || !hasFilter() || connectionView !== 'active'
      || capabilities.connection_disconnect === false
      || ['error', 'stale', 'paused'].includes(root?.dataset.streamState)) return;
  // Capture the exact IDs before confirmation. Later stream frames must never
  // add new connections to the confirmed action.
  const ids = [...new Set(filteredRows().map(row => String(row.id || '')).filter(Boolean))];
  if (!ids.length) return;
  const run = { controller: new AbortController(), running: false, stopping: false, generation };
  matchedRun = run;
  renderFilterActions(ids.length);
  const truncated = !!snapshot?.truncated || snapshot?.total_connections > snapshot?.connections?.length;
  const ok = await confirmMihomoAction({
    title: `Завершить найденные соединения (${ids.length})?`,
    message: `Будут закрыты только эти соединения. Новые соединения не затрагиваются.${truncated ? ' Снимок неполный, действие ограничено полученными строками.' : ''}`,
    okText: `Завершить ${ids.length}`, cancelText: 'Отменить', danger: true,
  }, 'Завершить найденные соединения?');
  if (!ok || !active || !actionableSnapshot || generation !== run.generation || run.controller.signal.aborted
      || ['error', 'stale', 'paused'].includes(root?.dataset.streamState)) {
    if (matchedRun === run) matchedRun = null;
    renderMatchedProgress('');
    renderRows();
    return;
  }
  run.running = true;
  let processed = 0, disconnected = 0, failed = 0, missing = 0, uncertain = 0;
  const progress = () => `${processed} из ${ids.length} · закрыто ${disconnected} · уже закрыто ${missing} · ошибок ${failed}`;
  renderMatchedProgress(progress());
  try {
    for (let offset = 0; offset < ids.length && !run.controller.signal.aborted; offset += 24) {
      const batch = ids.slice(offset, offset + 24);
      try {
        const result = await disconnectMatchedMihomoClashConnections(batch, { signal: run.controller.signal });
        if (!result || result.ok === false) throw new Error('Invalid batch response');
        const closedCount = Number(result.disconnected);
        const failedCount = Number(result.failed);
        const missingCount = Number(result.missing);
        if (![closedCount, failedCount, missingCount].every(n => Number.isInteger(n) && n >= 0)
            || closedCount + failedCount + missingCount !== batch.length) throw new Error('Invalid batch counts');
        disconnected += closedCount;
        failed += failedCount;
        missing += missingCount;
        processed += batch.length;
      } catch (error) {
        // An interrupted response may have reached Mihomo. Do not retry
        // automatically or claim success for that batch.
        uncertain = batch.length;
        break;
      }
      renderMatchedProgress(progress());
    }
  } finally {
    if (matchedRun === run) matchedRun = null;
    const remaining = ids.length - processed - uncertain;
    const suffix = `${uncertain ? ` · результат неизвестен для ${uncertain}` : ''}${remaining ? ` · не отправлено ${remaining}` : ''}`;
    renderMatchedProgress(progress() + suffix, failed || uncertain ? 'warning' : 'positive');
    renderRows();
    if (active && !ws) void pollSnapshot(generation, true);
  }
}

async function copyText(value, label = 'Значение') {
  const text = String(value || '');
  if (!text) return false;
  try {
    await navigator.clipboard.writeText(text);
    setNotice(`${label} скопировано.`, 'positive');
    return true;
  } catch (error) {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    const copied = document.execCommand('copy');
    textarea.remove();
    setNotice(copied ? `${label} скопировано.` : 'Не удалось скопировать значение.', copied ? 'positive' : 'danger');
    return copied;
  }
}

function inspectorCopyText(row) {
  if (!row) return '';
  const metadata = row.metadata || {};
  return [
    `Состояние: ${closedConnections.has(row.id) ? 'недавно закрыто' : 'активно'}`,
    source(row).name ? `Устройство: ${source(row).name}` : '',
    `Источник: ${source(row).address}`,
    `Назначение: ${destination(row)}`,
    metadata.destination_ip ? `IP назначения: ${metadata.destination_ip}` : '',
    metadata.remote_destination ? `Удалённый адрес: ${metadata.remote_destination}` : '',
    metadata.destination_ip_asn ? `ASN назначения: ${metadata.destination_ip_asn}` : '',
    Array.isArray(metadata.destination_geoip) && metadata.destination_geoip.length ? `Геолокация назначения: ${metadata.destination_geoip.join(' · ')}` : '',
    metadata.network ? `Сеть: ${metadata.network}` : '',
    metadata.dns_mode ? `DNS режим: ${metadata.dns_mode}` : '',
    metadata.inbound_name ? `Inbound: ${metadata.inbound_name}` : '',
    metadata.process || metadata.process_path ? `Процесс: ${metadata.process || metadata.process_path}` : '',
    uidDisplay(metadata) ? `UID: ${uidDisplay(metadata)}` : '',
    metadata.source_ip_asn ? `ASN источника: ${metadata.source_ip_asn}` : '',
    row.rule ? `Правило: ${row.rule}${row.rule_payload ? ` · ${row.rule_payload}` : ''}` : '',
    `Цепочка: ${routeText(row)}`,
    `Трафик: ↓ ${formatBytes(row.download || 0)} · ↑ ${formatBytes(row.upload || 0)}`,
    row.start ? `Начало: ${row.start}` : '',
    row.closed_at ? `Закрыто: ${row.closed_at}` : '',
  ].filter(Boolean).join('\n');
}

function setQuickFilter(value, kind = '', type = '') {
  exactFilter = kind ? { kind, value: String(value || ''), type } : null;
  filterText = kind ? '' : String(value || '');
  visibleLimit = PAGE_SIZE;
  const input = byId('mihomo-clash-connections-filter');
  if (input) input.value = filterText;
  networkFilter = 'all';
  const network = byId('mihomo-clash-connections-network');
  if (network) network.value = 'all';
  renderRows();
}

// Rule names are case-insensitive, while payloads retain the exact core value.
export function setMihomoRuleFilter(type, payload = '') {
  if (!type) return false;
  connectionView = 'active';
  setQuickFilter(payload, 'rule', String(type));
  renderViewTabs();
  return true;
}

function switchConnectionView(nextView) {
  const view = nextView === 'closed' ? 'closed' : 'active';
  if (view === connectionView) return;
  connectionView = view;
  if (selectedId && !selectedRow()) selectedId = '';
  render({ immediate: true });
  animateScreenEnter(byId('mihomo-clash-connections-table-wrap'), view === 'closed' ? 1 : -1);
}

function bind() {
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';
  byId('mihomo-clash-connections-filter')?.addEventListener('input', (event) => { filterText = event.target.value || ''; visibleLimit = PAGE_SIZE; renderRows(); });
  byId('mihomo-clash-connections-network')?.addEventListener('change', (event) => { networkFilter = event.target.value || 'all'; visibleLimit = PAGE_SIZE; renderRows(); });
  byId('mihomo-clash-connection-exact-filter')?.addEventListener('click', () => { exactFilter = null; visibleLimit = PAGE_SIZE; renderRows(); });
  byId('mihomo-clash-connections-more')?.addEventListener('click', () => { visibleLimit += PAGE_SIZE; renderRows(); });
  byId('mihomo-clash-disconnect-matched')?.addEventListener('click', () => void disconnectMatched());
  byId('mihomo-clash-matched-stop')?.addEventListener('click', () => {
    if (!matchedRun?.running) return;
    matchedRun.stopping = true;
    matchedRun.controller.abort();
    renderMatchedProgress('Останавливаем оставшиеся запросы…', 'warning');
  });
  byId('mihomo-clash-connections-sort')?.addEventListener('change', (event) => {
    sortMode = event.target.value;
    sortDirection = ['source', 'destination', 'route'].includes(sortMode) ? 'asc' : 'desc';
    renderRows();
  });
  byId('mihomo-clash-connections-refresh')?.addEventListener('click', () => {
    if (active) activateMihomoClashConnections(capabilities);
  });
  byId('mihomo-clash-disconnect-all')?.addEventListener('click', () => void disconnectAll());
  byId('mihomo-clash-closed-clear')?.addEventListener('click', () => {
    closedConnections.clear(); selectedId = ''; render({ immediate: true });
    setNotice('История недавно закрытых соединений очищена.', 'positive');
  });
  root.addEventListener('click', (event) => {
    const view = event.target.closest?.('[data-mihomo-connections-view]');
    if (view) { switchConnectionView(view.dataset.mihomoConnectionsView); return; }
    const sort = event.target.closest?.('[data-mihomo-connection-sort]');
    if (sort) {
      const nextMode = sort.dataset.mihomoConnectionSort || 'traffic';
      if (sortMode === nextMode) sortDirection = sortDirection === 'asc' ? 'desc' : 'asc';
      else { sortMode = nextMode; sortDirection = nextMode === 'source' || nextMode === 'destination' || nextMode === 'route' ? 'asc' : 'desc'; }
      renderRows(); return;
    }
    const filter = event.target.closest?.('[data-mihomo-connection-filter]');
    if (filter) {
      event.stopPropagation();
      setQuickFilter(filter.dataset.mihomoConnectionFilter, filter.dataset.filterKind, filter.dataset.filterRuleType);
      return;
    }
    const copy = event.target.closest?.('[data-mihomo-connection-copy]');
    if (copy) { event.stopPropagation(); void copyText(copy.dataset.mihomoConnectionCopy, 'Значение'); return; }
    if (event.target.closest?.('[data-mihomo-connection-copy-all]')) {
      event.stopPropagation(); void copyText(inspectorCopyText(selectedRow()), 'Детали соединения'); return;
    }
    const close = event.target.closest?.('[data-mihomo-connection-close]');
    if (close) { event.stopPropagation(); void disconnectOne(close.dataset.mihomoConnectionClose); return; }
    const smartBlock = event.target.closest?.('[data-mihomo-connection-smart-block]');
    if (smartBlock) {
      event.stopPropagation();
      void blockSmartOne(smartBlock.dataset.mihomoConnectionSmartBlock);
      return;
    }
    if (event.target.closest?.('[data-mihomo-connection-inspector-close]')) { selectedId = ''; renderInspector(); return; }
    if (event.target.closest?.('[data-mihomo-connection-rule-link]')) {
      const selected = selectedRow();
      if (selected) root.dispatchEvent(new CustomEvent('xkeen:mihomo-clash-open-rule', {
        bubbles: true, detail: { rule: selected.rule, payload: selected.rule_payload },
      }));
      return;
    }
    const row = event.target.closest?.('[data-connection-id]');
    if (row) { selectedId = row.dataset.connectionId || ''; renderInspector(); }
  });
  root.addEventListener('keydown', (event) => {
    const row = event.target.closest?.('[data-connection-id]');
    if (row && event.target === row && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); selectedId = row.dataset.connectionId || ''; renderInspector(); }
    if (event.key === 'Escape' && selectedId) { selectedId = ''; renderInspector(); }
  });
}

async function startRuntime() {
  const runGeneration = generation;
  root?.setAttribute('aria-busy', 'true');
  if (capabilities.telemetry_stream === true) {
    root?.setAttribute('aria-busy', 'false');
    openTelemetry(runGeneration);
    return;
  }
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  request = controller;
  try {
    const bootstrap = await fetchMihomoClashConnections({ signal: controller?.signal });
    if (!active || runGeneration !== generation) return;
    capabilities = bootstrap?.capabilities || {};
    applySnapshot(bootstrap, Date.now());
    root?.setAttribute('aria-busy', 'false');
    if (capabilities.telemetry_stream === true) openTelemetry(runGeneration);
    else if (capabilities.connections_stream === true) void openSocket(runGeneration);
    else {
      setStreamState('fallback', 'HTTP fallback');
      setFallbackNotice();
      scheduleFallback(runGeneration);
    }
  } catch (error) {
    if (!controller?.signal.aborted && active) void pollSnapshot(runGeneration, true);
  } finally { if (request === controller) request = null; }
}

export function initMihomoClashConnections() {
  root = byId('mihomo-clash-connections');
  if (!root) return false;
  bind(); render(); return true;
}

export function activateMihomoClashConnections(nextCapabilities = {}) {
  if (!root && !initMihomoClashConnections()) return false;
  deactivateMihomoClashConnections();
  active = true;
  mobileLayout = window.matchMedia(MOBILE_LAYOUT_QUERY);
  document.addEventListener('scroll', onListScroll, { capture: true, passive: true });
  capabilities = nextCapabilities || {};
  generation += 1;
  reconnectAttempt = 0;
  telemetryFallbackTriggered = false;
  previousTotals = null;
  routeVisuals = new Map();
  routeVisualsAttempted = false;
  void startRuntime();
  return true;
}

export function deactivateMihomoClashConnections() {
  active = false;
  if (matchedRun) {
    matchedRun.stopping = true;
    matchedRun.controller.abort();
  }
  document.removeEventListener('scroll', onListScroll, true);
  window.clearTimeout(scrollTimer);
  scrollTimer = 0;
  rowsPending = false;
  generation += 1;
  clearScheduled(); abortRequest(); abortVisualRequest(); closeSocket(); closeTelemetry();
  setStreamState('paused', 'Пауза');
  root?.setAttribute('aria-busy', 'false');
  return true;
}

export const mihomoClashConnectionsApi = Object.freeze({
  init: initMihomoClashConnections,
  activate: activateMihomoClashConnections,
  deactivate: deactivateMihomoClashConnections,
});
