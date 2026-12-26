import { iconHtml } from 'xk-core/js/ui/operator_icons.js';
import { animateDisclosureChange } from 'xk-core/js/pages/screen_motion.js';

const $ = (id) => document.getElementById(id);

function responsiveLabel(control, full, compact, tooltip) {
  control.setAttribute('aria-label', full);
  control.dataset.tooltip = tooltip;
  for (const [className, label] of [['xk-provider-check-label-full', full], ['xk-provider-check-label-compact', compact]]) {
    const span = document.createElement('span');
    span.className = className;
    span.textContent = label;
    control.append(span);
  }
}

async function api(url, payload, signal) {
  const response = await fetch(url, {
    method: payload == null ? 'GET' : 'POST',
    credentials: 'same-origin',
    cache: 'no-store',
    headers: payload == null ? {} : {
      'Content-Type': 'application/json',
      'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || '',
    },
    body: payload == null ? undefined : JSON.stringify(payload),
    signal,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.ok === false) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

const LABELS = {
  reachable: 'TCP доступен', tls_error: 'TCP доступен · TLS ошибка', tls_timeout: 'TCP доступен · TLS таймаут', tls_cert_error: 'TLS: ошибка сертификата', timeout: 'TCP: таймаут',
  refused: 'TCP: отказ соединения', unreachable: 'TCP: нет соединения', dns_error: 'Ошибка DNS',
  udp_unknown: 'UDP не подтверждён', route_unverified: 'Прямой путь не проверен', busy: 'Занято', probe_error: 'Проверка не выполнена',
  reset: 'TCP: сброс соединения', tls_reset: 'TCP доступен · TLS сброшен',
};

const COMPARISON_LABELS = {
  tls_sni_filtering: ['Признаки фильтрации TLS/SNI', 'medium'],
  dns_failure: ['Сбой DNS', 'medium'],
  server_unresponsive: ['Сервер не отвечает', 'medium'],
  tcp_unresponsive: ['TCP не отвечает · причина не установлена', 'low'],
  tls_stalled: ['TCP доступен · TLS не отвечает', 'low'],
  tls_reachable: ['TLS доступен на проверенных IP', 'medium'],
  undetermined: ['Причина не установлена', 'low'],
};
const BLOCKING_PROBABILITY_LABELS = { high: 'высокая', medium: 'средняя', low: 'низкая', unknown: 'не определена' };
const NO_BLOCK_VERDICTS = new Set(['transfer_ok', 'tls_reachable', 'both_reachable', 'direct_only']);
const BLOCKING_SIGNAL_VERDICTS = new Set(['tls_sni_filtering', 'byte_limit_pattern', 'profile_sensitive', 'direct_block_page', 'proxy_only']);

function blockingProbability(verdict, confidence) {
  if (NO_BLOCK_VERDICTS.has(verdict)) return 'low';
  if (BLOCKING_SIGNAL_VERDICTS.has(verdict)) return BLOCKING_PROBABILITY_LABELS[confidence] ? confidence : 'medium';
  return 'unknown';
}

function blockingProbabilityBadge(verdict, confidence) {
  const level = blockingProbability(verdict, confidence);
  const badge = document.createElement('span');
  badge.className = `xk-provider-check-blocking-probability is-${level}`;
  badge.textContent = `Вероятность блокировки: ${BLOCKING_PROBABILITY_LABELS[level]}`;
  return badge;
}
const ATTEMPT_LABELS = {
  tls_ok: 'TLS прошёл', tls_error: 'TLS прерван', tls_timeout: 'таймаут TLS', tcp_timeout: 'таймаут TCP', timeout: 'таймаут',
  refused: 'отказ TCP', unreachable: 'нет маршрута', route_unverified: 'прямой путь не проверен',
};

function formatAttempts(attempts) {
  const labels = (Array.isArray(attempts) ? attempts : [])
    .map((item) => ATTEMPT_LABELS[item] || item)
    .filter(Boolean);
  if (!labels.length) return 'не выполнено';
  const counts = new Map();
  for (const label of labels) counts.set(label, (counts.get(label) || 0) + 1);
  return [...counts.entries()].map(([label, count]) => count > 1 ? `${label} ×${count}` : label).join(' · ');
}

function setButtonBusy(button, busy, label = '') {
  if (!button) return;
  button.classList.toggle('is-loading', busy);
  button.setAttribute('aria-busy', String(busy));
  button.disabled = busy;
  if (label) button.dataset.loadingLabel = label;
}

function comparisonResourceUrl(input) {
  const raw = input.value.trim();
  if (!raw) throw new Error('Укажите сайт для сравнения, например kino.watch.');
  const candidate = /^[a-z][a-z\d+.-]*:\/\//i.test(raw) ? raw : `https://${raw}`;
  let parsed;
  try { parsed = new URL(candidate); } catch { throw new Error('Укажите адрес сайта, например kino.watch или https://kino.watch/.'); }
  if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password) {
    throw new Error('Нужен публичный HTTP(S) адрес сайта без логина и пароля.');
  }
  input.value = parsed.href;
  return parsed;
}

function resultSection(output, title) {
  const section = document.createElement('details');
  section.className = 'xk-provider-check-section';
  section.hidden = true;
  const summary = document.createElement('summary');
  const label = document.createElement('strong');
  label.textContent = title;
  const preview = document.createElement('span');
  preview.className = 'xk-provider-check-section-preview';
  summary.append(label, preview);
  section.append(summary, output);
  output.dataset.resultSection = '1';
  return section;
}

function beginResult(output, message) {
  delete output.dataset.summary;
  output.textContent = message;
  const section = output.parentElement;
  if (!section?.classList.contains('xk-provider-check-section')) return;
  section.hidden = false;
  for (const sibling of section.parentElement.children) {
    if (sibling.matches('.xk-provider-check-section')) sibling.open = sibling === section;
  }
  section.open = true;
}

function appendFact(list, label, value) {
  const term = document.createElement('dt');
  term.textContent = label;
  const description = document.createElement('dd');
  description.textContent = value;
  list.append(term, description);
}

function paintPublicLists(output, result, host) {
  output.replaceChildren();
  const checkedHost = String(result?.host || host || '').trim();
  if (checkedHost) {
    const target = document.createElement('span');
    target.className = 'xk-provider-check-list-target';
    target.textContent = `Проверен сервер: ${checkedHost}`;
    output.append(target);
  }
  const row = output.closest('.xk-provider-check-row');
  if (row) {
    row.classList.remove('is-registry-blocked');
    row.querySelector('.xk-provider-check-registry-badge')?.remove();
  }
  if (result.status !== 'ok') {
    output.append(document.createTextNode(result.message || 'Проверка по спискам не выполнена.'));
    return;
  }
  const registryMatches = [result.registry_domain, ...(result.blocked_subnets || [])].filter(Boolean);
  const registryBlocked = result.listed === true && registryMatches.length > 0;
  if (row) row.classList.toggle('is-registry-blocked', registryBlocked);
  if (registryBlocked && row) {
    const badge = document.createElement('span');
    badge.className = 'xk-provider-check-registry-badge';
    badge.textContent = 'Сервер в реестре';
    row.querySelector('.xk-provider-check-meta')?.append(badge);
  }
  const verdict = document.createElement('strong');
  verdict.className = registryBlocked ? 'is-registry-blocked' : result.listed ? 'is-listed' : 'is-clear';
  verdict.textContent = registryBlocked ? 'В реестре заблокированных ресурсов' : result.listed ? 'Есть совпадение в списках' : 'Совпадений в списках не найдено';
  if (registryBlocked) {
    const notice = document.createElement('p');
    notice.className = 'xk-provider-check-registry-notice';
    notice.textContent = 'Cheburcheck нашёл домен или IP-сеть в реестре. Доступность TCP не отменяет эту запись.';
    output.append(verdict, notice);
  } else {
    output.append(verdict);
  }
  const facts = document.createElement('dl');
  if (registryBlocked) {
    const term = document.createElement('dt');
    term.textContent = 'Реестр сервера';
    const description = document.createElement('dd');
    description.className = 'xk-provider-check-registry-match';
    description.textContent = registryMatches.join(', ');
    facts.append(term, description);
  }
  appendFact(facts, 'CDN', (result.cdn_providers || []).map((provider) => `${provider.name}${provider.networks?.length ? ` · ${provider.networks.join(', ')}` : ''}`).join('; ') || 'Совпадений не найдено');
  if (result.ips?.length) appendFact(facts, 'IP', result.ips.join(', '));
  if (result.organization || result.asn) appendFact(facts, 'Сеть', [result.organization, result.asn, result.location].filter(Boolean).join(' · '));
  output.append(facts);
}

function paintTlsComparison(output, result) {
  output.replaceChildren();
  output.className = 'xk-provider-check-comparison';
  if (!result || result.status !== 'ok') {
    output.textContent = result?.message || 'Сравнительная проверка не выполнена.';
    return;
  }
  const [label, fallbackConfidence] = COMPARISON_LABELS[result.verdict] || COMPARISON_LABELS.undetermined;
  const confidence = result.confidence || fallbackConfidence;
  const heading = document.createElement('strong');
  heading.className = `is-verdict-${result.verdict}`;
  heading.textContent = `Сеть: ${label}`;
  const attemptsLine = document.createElement('span');
  attemptsLine.className = 'xk-provider-check-comparison-confidence';
  const addresses = result.address_results?.length ? result.address_results
    : result.target_ip ? [{ ip: result.target_ip, ...result.trials }] : [];
  const attemptsTotal = result.attempts_total ?? (1 + addresses.reduce((count, address) => count + (address.with_sni?.length || 0) + (address.without_sni?.length || 0), 0));
  attemptsLine.textContent = `Проверено: ${addresses.length} IP · TLS-попыток: ${attemptsTotal}`;
  output.append(heading, blockingProbabilityBadge(result.verdict, confidence), attemptsLine);
  const notes = {
    consistent_sni_pattern: 'Повторяемый признак на проверенных IP; причина всё ещё требует подтверждения.',
    different_ip_results: 'Адреса ответили по-разному, общий вывод о фильтрации не подтверждён.',
    control_failed: 'Контрольный TLS не прошёл, сравнение не позволяет установить причину.',
    local_dns_failed: 'Локальный DNS не разрешил имя, публичный DNS нашёл адрес.',
  };
  if (notes[result.reason]) {
    const note = document.createElement('span');
    note.className = 'xk-provider-check-comparison-note';
    note.textContent = notes[result.reason];
    output.append(note);
  }
  const ipRows = document.createElement('div');
  ipRows.className = 'xk-provider-check-comparison-ips';
  for (const address of addresses) {
    const row = document.createElement('div');
    row.className = 'xk-provider-check-comparison-ip';
    const ip = document.createElement('code');
    ip.textContent = address.ip;
    const withSni = document.createElement('span');
    withSni.textContent = `С SNI: ${formatAttempts(address.with_sni)}`;
    const withoutSni = document.createElement('span');
    withoutSni.textContent = `Без SNI: ${formatAttempts(address.without_sni)}`;
    row.append(ip, withSni, withoutSni);
    ipRows.append(row);
  }
  if (addresses.length) output.append(ipRows);
  const facts = document.createElement('dl');
  appendFact(facts, 'SNI', result.sni || 'Не настроен');
  if (!addresses.length) appendFact(facts, 'IP', 'Не разрешён');
  for (const control of result.controls || [result.control || {}]) {
    appendFact(facts, 'Контроль', `${control.ip || '1.1.1.1'} · ${control.sni || ''} · ${ATTEMPT_LABELS[control.result] || 'не выполнено'}`);
  }
  appendFact(facts, 'Метод', 'OpenSSL · TLS-профиль реального ядра может отличаться');
  if (result.dns_comparison?.public?.length) appendFact(facts, 'Публичный DNS', result.dns_comparison.public.join(', '));
  const registryTarget = String(result.registry?.target || result.sni || '').trim();
  if (registryTarget && result.registry?.status === 'ok') appendFact(facts, 'Реестр SNI', `${registryTarget}: ${result.registry.listed ? `запись найдена: ${result.registry.domain || result.registry.subnets?.join(', ') || 'совпадение'}` : 'совпадений нет'}`);
  else if (registryTarget && result.registry?.status && result.registry.status !== 'skipped') appendFact(facts, 'Реестр SNI', `${registryTarget}: ответ не получен`);
  output.append(facts);
}

function paintResourceComparison(output, result) {
  output.replaceChildren();
  if (!result || result.status !== 'ok') {
    output.textContent = result?.message || 'Сравнение ресурса не выполнено.';
    return;
  }
  const resource = document.createElement('span');
  resource.className = 'xk-provider-check-resource-name';
  resource.textContent = `Проверен сайт: ${result.resource_host}`;
  const networkLabels = {
    local_dns_failure: 'Сбой локального DNS; по публичному IP ресурс ответил',
    direct_block_page: 'Признаки страницы блокировки напрямую',
    proxy_only: 'Через прокси доступен, напрямую нет',
    both_reachable: 'Успешный ответ напрямую и через прокси',
    both_redirects: 'Оба пути вернули редирект; доступ к сайту не подтверждён',
    proxy_redirect_only: 'Через прокси получен редирект, напрямую HTTP-ответа нет',
    direct_unverified: 'Прямой путь не проверен: обход правил роутера недоступен',
    both_http_errors: 'Оба пути вернули ошибку HTTP',
    different_response: 'Ответы отличаются',
    direct_only: 'Напрямую доступен, через прокси нет',
    undetermined: 'Причина недоступности не установлена',
  };
  const statusLabels = {
    dns_error: 'Сбой DNS', tcp_error: 'Сбой TCP', tls_error: 'Сбой TLS', tls_timeout: 'Таймаут TLS', tls_cert_error: 'Сертификат не прошёл проверку',
    http_error: 'HTTP-ответ не получен', proxy_error: 'Прокси отклонил запрос',
    core_unavailable: 'Ядро не найдено', core_start_failed: 'Ядро не запустилось',
    skipped_dns: 'Пропущено из-за DNS',
    route_unverified: 'Прямой путь не проверен',
  };
  const heading = document.createElement('strong');
  heading.textContent = `Сеть: ${networkLabels[result.network?.verdict] || networkLabels.undetermined}`;
  heading.className = `is-network-${result.network?.verdict || 'undetermined'}`;
  const confidence = result.network?.confidence || 'low';
  const summary = document.createElement('span');
  summary.textContent = `Проверено: один IP ${result.direct?.connected_ip || 'не определён'}${result.direct?.dns_source === 'public_fallback' ? ' · публичный DNS' : ''}`;
  const registry = document.createElement('strong');
  registry.className = `is-registry-${result.registry?.listed ? 'listed' : 'other'}`;
  registry.textContent = result.registry?.status === 'ok'
    ? `Реестр сайта ${result.resource_host}: ${result.registry.listed ? `запись найдена${result.registry.match ? ` (${result.registry.match})` : ''}` : 'совпадений нет'}`
    : `Реестр сайта ${result.resource_host}: проверить не удалось`;
  const facts = document.createElement('dl');
  appendFact(facts, 'DNS', result.direct?.dns_source === 'public_fallback'
    ? `Локальный DNS не ответил · публичный: ${result.direct?.dns_ips?.join(', ') || 'нет адреса'}`
    : result.direct?.dns_ips?.join(', ') || 'Адрес не получен');
  for (const [label, path] of [['Напрямую', result.direct], ['Через прокси', result.proxy]]) {
    const stages = [statusLabels[path?.status] || (path?.http_status ? `HTTP ${path.http_status}` : 'Не выполнено')];
    if (path?.tcp_ms != null) stages.push(`TCP ${path.tcp_ms} мс`);
    if (path?.tls_ms != null) stages.push(`TLS ${path.tls_ms} мс`);
    if (path?.http_status && path?.status !== 'http_response') stages.push(`HTTP ${path.http_status}`);
    if (path?.block_page_hint) stages.push('признаки блок-страницы');
    if (path?.certificate_name) stages.push(`сертификат: ${path.certificate_name}`);
    if (path?.redirect_host) stages.push(`редирект: ${path.redirect_host}`);
    appendFact(facts, label, stages.join(' · '));
  }
  output.append(resource, heading, blockingProbabilityBadge(result.network?.verdict, confidence), summary, registry, facts);
}

const TRANSFER_LABELS = {
  transfer_ok: 'Передача завершена', transfer_timeout: 'Таймаут', transfer_reset: 'Сброс соединения',
  transfer_short: 'Ответ завершился раньше', transfer_error: 'Ошибка передачи',
  unexpected_response: 'Неожиданный HTTP-ответ', budget_exhausted: 'Лимит времени',
  tcp_error: 'Сбой TCP', tls_timeout: 'Таймаут TLS', tls_error: 'Сбой TLS', tls_cert_error: 'Ошибка сертификата',
  proxy_error: 'Туннель прокси не установлен', dns_error: 'Сбой DNS', route_unverified: 'Прямой путь не проверен',
  core_unavailable: 'Ядро не установлено', core_start_failed: 'Временное ядро не запустилось',
  inconsistent: 'Результат не повторился',
};
const STAGE_LABELS = { tcp: 'подключение', proxy_connect: 'туннель прокси', tls: 'TLS', http_headers: 'заголовки HTTP', body: 'тело ответа', complete: 'завершено' };

function transferDescription(item) {
  if (!item) return 'Не выполнено';
  const parts = [TRANSFER_LABELS[item.status] || 'Не выполнено'];
  if (item.bytes_received != null) parts.push(`${(item.bytes_received / 1024).toLocaleString('ru-RU', { maximumFractionDigits: 1 })} из ${(item.requested_bytes / 1024).toLocaleString('ru-RU')} КБ`);
  if (item.stage) parts.push(`этап: ${STAGE_LABELS[item.stage] || item.stage}`);
  if (item.http_status && item.http_status !== 200) parts.push(`HTTP ${item.http_status}`);
  if (item.first_byte_ms != null) parts.push(`первый байт: ${item.first_byte_ms} мс`);
  if (item.last_progress_ms != null) parts.push(`последние данные: ${item.last_progress_ms} мс`);
  if (item.total_ms != null) parts.push(`всего: ${item.total_ms} мс`);
  return parts.join(' · ');
}

function paintAdvancedComparison(output, result) {
  output.replaceChildren();
  if (!result) return;
  const firstDiagnosis = result.address_results?.[0]?.diagnosis;
  output.dataset.summary = result.status === 'ok'
    ? firstDiagnosis?.message || 'Проверка завершена'
    : result.message || 'Проверка не выполнена';
  const title = document.createElement('strong');
  title.textContent = 'Расширенная проверка';
  output.append(title);
  if (result.status !== 'ok') {
    const message = document.createElement('p');
    message.textContent = result.message || 'Проверка не выполнена.';
    output.append(message);
    return;
  }
  if (result.budget_exhausted) {
    const notice = document.createElement('p');
    notice.textContent = 'Достигнут лимит 90 секунд. Показаны завершённые попытки; остальные проверки не выполнены.';
    output.append(notice);
  }
  for (const address of result.address_results || []) {
    const section = document.createElement('section');
    section.className = 'xk-provider-check-advanced-address';
    const heading = document.createElement('strong');
    heading.textContent = `${address.family} · ${address.ip}`;
    const diagnosis = document.createElement('p');
    diagnosis.textContent = `${address.diagnosis?.message || 'Причина не установлена.'}${address.diagnosis?.approx_bytes ? ` Остановка около ${(address.diagnosis.approx_bytes / 1024).toLocaleString('ru-RU', { maximumFractionDigits: 1 })} КБ.` : ''}`;
    section.append(heading, diagnosis);
    if (address.diagnosis) section.append(blockingProbabilityBadge(address.diagnosis.verdict, address.diagnosis.confidence));
    const facts = document.createElement('dl');
    if (address.core_status && address.core_status !== 'ok') appendFact(facts, 'Ядро', TRANSFER_LABELS[address.core_status] || 'Проверка не выполнена');
    if (result.engine) appendFact(facts, 'Транспорт', `${result.engine === 'mihomo' ? 'Mihomo' : 'Xray'} · ${result.network?.toUpperCase()} · ${address.transport_verified ? 'передача через настроенный узел подтверждена' : 'передача не подтверждена'}`);
    for (const port of address.ports || []) appendFact(facts, `TCP :${port.port}`, `${LABELS[port.status] || port.status}${port.tcp_ms != null ? ` · ${port.tcp_ms} мс` : ''}`);
    section.append(facts);
    for (const test of address.tests || []) {
      const details = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = `${test.control} · ${test.destination_ip || 'IP не получен'}`;
      const attempts = document.createElement('dl');
      appendFact(attempts, 'Напрямую', transferDescription(test.direct));
      if (test.size_boundary?.last_complete_bytes) appendFact(attempts, 'Пройденный размер', `${test.size_boundary.last_complete_bytes / 1024} КБ`);
      if (test.size_boundary?.first_incomplete_bytes) appendFact(attempts, 'Первый обрыв', `${test.size_boundary.first_incomplete_bytes / 1024} КБ · ${test.size_boundary.repeatable ? 'повторился' : 'не подтверждён повтором'}`);
      (test.steps || []).forEach((item, index) => appendFact(attempts, `Через узел · ${(item.requested_bytes / 1024).toLocaleString('ru-RU')} КБ${index > 0 && item.requested_bytes === test.steps[index - 1]?.requested_bytes ? ' · повтор' : ''}`, transferDescription(item)));
      if (!(test.steps || []).length) {
        appendFact(attempts, 'Малый ответ', transferDescription(test.small));
        (test.attempts || []).forEach((item, index) => appendFact(attempts, `256 КБ · ${index + 1}`, transferDescription(item)));
      }
      if (test.paced_direct) appendFact(attempts, 'Медленно напрямую', transferDescription(test.paced_direct));
      if (test.paced) appendFact(attempts, 'Замедленно', transferDescription(test.paced));
      details.append(summary, attempts);
      section.append(details);
    }
    output.append(section);
  }
  const note = document.createElement('p');
  note.className = 'xk-provider-check-comparison-note';
  note.textContent = 'Каждая ступень — отдельный HTTP-запрос. Объём измерен по телу ответа, без накладных расходов TLS и прокси. Ядро может повторно использовать транспорт при включённом мультиплексировании. TCP через локальный порт ядра не измеряет подключение к удалённому узлу. Похожий обрыв может быть связан с сервером, маршрутом или ограничением сети.';
  output.append(note);
}

function paintTlsProfile(output, result) {
  output.replaceChildren();
  output.dataset.summary = result?.message || 'Профиль TLS не получен';
  const title = document.createElement('strong');
  title.textContent = 'TLS-профиль ядра';
  output.append(title);
  if (!result || result.status !== 'ok') {
    const message = document.createElement('p');
    message.textContent = result?.message || 'Профиль TLS не получен.';
    output.append(message);
    return;
  }
  const configured = result.configured || {};
  const facts = document.createElement('dl');
  appendFact(facts, 'Ядро', `${result.engine} · контрольный сервис ${result.control}`);
  if (result.server_ip) appendFact(facts, 'IP сервера', result.server_ip);
  appendFact(facts, 'Настроено', [configured.fingerprint && `fingerprint: ${configured.fingerprint}`, configured.server_name && `SNI: ${configured.server_name}`, configured.alpn && `ALPN: ${Array.isArray(configured.alpn) ? configured.alpn.join(', ') : configured.alpn}`].filter(Boolean).join(' · ') || 'профиль явно не задан');
  appendFact(facts, 'Вывод', result.message || result.verdict || 'Результат не определён');
  output.append(facts);
  if (result.verdict === 'profile_sensitive' || result.verdict === 'undetermined') output.append(blockingProbabilityBadge(result.verdict));
  for (const profile of result.profiles || []) {
    const name = profile.fingerprint === 'configured' ? 'Исходный профиль' : profile.fingerprint;
    const section = document.createElement('details');
    section.className = 'xk-provider-check-profile-attempts';
    const summary = document.createElement('summary');
    summary.textContent = `${name} · ${TRANSFER_LABELS[profile.status] || profile.status}`;
    const attempts = document.createElement('dl');
    (profile.attempts || []).forEach((attempt, i) => appendFact(attempts, `${name} · ${i + 1}`, transferDescription(attempt)));
    section.append(summary, attempts);
    output.append(section);
  }
  const note = document.createElement('p');
  note.textContent = 'Два раунда на одном IP сервера и одном IP контрольной площадки. Каждый вариант запускается отдельным временным ядром с теми же SNI, транспортом и ключами. TLS-время внутри ответа относится к контрольной площадке. Разница между fingerprint сама по себе не доказывает блокировку.';
  output.append(note);
}

export function initProviderDiagnostics() {
  const modal = $('provider-check-modal');
  if (!modal || modal.dataset.initialized === '1') return;
  modal.dataset.initialized = '1';
  let core = 'xray';
  let mode = 'current';
  let targets = [];
  let hasMoreTargets = false;
  let loadingMoreTargets = false;
  let results = new Map();
  let proxyResults = new Map();
  let targetsGeneration = 0;
  let sequence = 0;
  let running = false;
  let abortRun = null;
  let activeTrigger = null;
  let returnFocus = null;

  const resultObserver = new MutationObserver((records) => {
    const outputs = new Set(records.map((record) => {
      const element = record.target.nodeType === Node.ELEMENT_NODE ? record.target : record.target.parentElement;
      return element?.closest('[data-result-section]');
    }).filter(Boolean));
    for (const output of outputs) {
      const section = output.parentElement;
      const text = output.textContent.trim();
      section.hidden = !text;
      const preview = section.querySelector('.xk-provider-check-section-preview');
      const verdict = output.dataset.summary || output.querySelector('p, strong, dd')?.textContent || text;
      const line = verdict.replace(/\s+/g, ' ').trim();
      if (preview.textContent !== line) preview.textContent = line;
    }
  });
  resultObserver.observe(modal, { childList: true, characterData: true, subtree: true });

  function status(message, error = false) {
    const element = $('provider-check-status');
    element.textContent = message;
    element.classList.toggle('is-error', error);
  }

  function updateOverview() {
    const overview = $('provider-check-overview');
    overview.hidden = results.size === 0;
    const values = [...results.values()];
    $('provider-check-ok-count').textContent = String(values.filter((item) => item.status === 'reachable').length);
    $('provider-check-issue-count').textContent = String(values.filter((item) => ['timeout', 'refused', 'reset', 'unreachable', 'dns_error', 'tls_error', 'tls_timeout', 'tls_reset', 'tls_cert_error'].includes(item.status)).length);
    $('provider-check-unknown-count').textContent = String(values.filter((item) => ['udp_unknown', 'route_unverified', 'busy', 'probe_error'].includes(item.status)).length);
  }

  function paintResult(index) {
    const row = $('provider-check-list').children[index];
    const state = row?.querySelector('.xk-provider-check-row-state');
    if (!state) return;
    const result = results.get(index);
    const proxyResult = proxyResults.get(index);
    row.classList.remove('is-registry-blocked');
    row.querySelector('.xk-provider-check-registry-badge')?.remove();
    row.dataset.result = result?.status || 'pending';
    state.className = `xk-provider-check-row-state${result ? ` is-${result.status}` : ''}`;
    state.textContent = result ? (LABELS[result.status] || 'Ошибка') : 'Не проверен';
    if (result?.tcp_ms != null) {
      const latency = document.createElement('span');
      latency.className = 'xk-provider-check-latency';
      latency.textContent = `${result.tcp_ms} мс`;
      state.appendChild(latency);
    }
    if (result?.message) {
      const detail = document.createElement('small');
      detail.textContent = proxyResult
        ? result.message.replace('REALITY и работа прокси не проверялись.', 'REALITY не проверялась.').replace(' Работа прокси не проверялась.', '')
        : result.message;
      state.appendChild(detail);
    }
    if (proxyResult) {
      const proxyStatus = document.createElement('small');
      proxyStatus.className = `xk-provider-check-proxy-status is-${proxyResult.status}`;
      proxyStatus.textContent = `${proxyResult.status === 'ok' ? `Короткий запрос прошёл · ${proxyResult.delay_ms} мс` : proxyResult.status === 'failed' ? 'Прокси не подтвердился' : 'Прокси не проверен'}`;
      state.appendChild(proxyStatus);
    }
    const proxyOutput = row.querySelector('.xk-provider-check-proxy-result');
    if (proxyResult) proxyOutput.textContent = proxyResult.message || '';
    const details = row.querySelector('.xk-provider-check-details');
    details.hidden = !result;
    details.replaceChildren();
    if (!result) return;
    const summary = document.createElement('summary');
    summary.textContent = 'Этапы проверки';
    const facts = document.createElement('dl');
    if (['probe_error', 'busy'].includes(result.status)) {
      appendFact(facts, 'Запрос', result.message || 'Проверка не выполнена.');
    } else {
      appendFact(facts, 'DNS', result.status === 'dns_error' ? 'Имя не разрешено' : `${(result.addresses || []).join(', ') || 'Нет ответа'}${result.dns_ms != null ? ` · ${result.dns_ms} мс` : ''}`);
      if (result.connected_ip) appendFact(facts, 'Сокет', `${result.source_ip || 'Адрес панели не определён'} → ${result.connected_ip}`);
      appendFact(facts, result.network === 'udp' ? 'UDP' : 'TCP', result.network === 'udp' ? 'Протокольная проверка не выполнялась' : (result.tcp_ms != null ? `Подключено за ${result.tcp_ms} мс` : result.message || 'Подключение не установлено'));
      if (result.tls) appendFact(facts, 'TLS', `${result.tls_ms != null ? `Рукопожатие за ${result.tls_ms} мс` : result.status === 'tls_cert_error' ? 'Сертификат не прошёл проверку' : result.status === 'tls_timeout' ? 'Таймаут рукопожатия' : result.status === 'tls_error' ? 'Рукопожатие не прошло' : 'Не выполнено'} · ${result.sni_sent === false ? 'SNI не отправлен (IP-адрес)' : `SNI: ${result.sni || result.host}`}${result.verify_tls === false ? ' · сертификат не проверялся' : ''}`);
      else if (result.tls_mode === 'reality') appendFact(facts, 'REALITY', `SNI: ${result.sni || result.host} · протокольная проверка не выполнялась`);
    }
    details.append(summary, facts);
    for (const address of result.address_results || []) {
      appendFact(facts, `${address.family} · ${address.ip}`, `${LABELS[address.status] || address.status} · этап: ${STAGE_LABELS[address.stage] || address.stage}${address.tcp_ms != null ? ` · TCP ${address.tcp_ms} мс` : ''}${address.tls_ms != null ? ` · TLS ${address.tls_ms} мс` : ''}`);
    }
    const host = targets[index]?.host || '';
    const isPublicName = host.includes('.') && !host.includes(':') && !/^\d+(?:\.\d+){3}$/.test(host) && !/\.(?:local|lan|home|internal|test|invalid|example)$/i.test(host);
    const actions = document.createElement('div');
    actions.className = 'xk-provider-check-detail-actions';
    const retry = document.createElement('button');
    retry.type = 'button';
    responsiveLabel(retry, 'Повторить', 'Повтор', 'Повторить DNS, TCP и, где настроен, стандартный TLS для этого сервера');
    retry.addEventListener('click', () => void run(index, retry));
    actions.append(retry);
    const compareName = result.sni || result.host;
    if (result.tls && result.network === 'tcp' && (result.tls_mode === 'standard' || !result.tls_mode) && !compareName.includes(':') && !/^\d+(?:\.\d+){3}$/.test(compareName)) {
      const compareTls = document.createElement('button');
      compareTls.type = 'button';
      responsiveLabel(compareTls, 'Сравнить TLS/SNI', 'TLS/SNI', 'Сравнить TLS с SNI и без него; при неоднозначном результате повторить проверку и второй IP');
      const comparison = document.createElement('div');
      comparison.className = 'xk-provider-check-comparison';
      compareTls.addEventListener('click', async () => {
        setButtonBusy(compareTls, true, 'Сравниваем TLS/SNI…');
        beginResult(comparison, 'Сравниваем TLS/SNI…');
        try {
          const data = await api('/api/provider-diagnostics/compare-tls', result, AbortSignal.timeout(65000));
          paintTlsComparison(comparison, data.result);
        } catch (error) {
          comparison.textContent = error.message || 'Сравнительная проверка не выполнена.';
        } finally {
          setButtonBusy(compareTls, false);
        }
      });
      actions.append(compareTls);
      details.append(resultSection(comparison, 'Сравнение TLS/SNI'));
    }
    if (isPublicName) {
      const compare = document.createElement('button');
      compare.type = 'button';
      responsiveLabel(compare, 'Сравнить DNS', 'DNS', 'Сравнить ответ DNS роутера с публичным Google DNS; имя сервера будет передано внешнему сервису');
      const output = document.createElement('p');
      output.className = 'xk-provider-check-dns-compare';
      compare.addEventListener('click', async () => {
        setButtonBusy(compare, true, 'Запрос к публичному DNS…');
        beginResult(output, 'Запрос к публичному DNS…');
        try {
          const data = await api('/api/provider-diagnostics/dns-compare', { host }, AbortSignal.timeout(7000));
          const comparison = data.result;
          output.textContent = comparison.status === 'ok'
            ? `Роутер: ${comparison.local.join(', ') || 'нет ответа'} · Google DNS (A): ${comparison.public.join(', ') || 'нет ответа'}${comparison.local_error && comparison.public.length ? ' · локальный DNS не ответил, проверьте его настройки и маршрут' : ''}${comparison.different ? ' · адреса различаются, возможен CDN или разный маршрут' : ''}`
            : comparison.message || 'Сравнение не выполнено.';
        } catch (error) {
          output.textContent = error.message || 'Сравнение не выполнено.';
        } finally {
          setButtonBusy(compare, false);
        }
      });
      actions.append(compare);
      details.append(resultSection(output, 'Сравнение DNS'));
    }
    const isExternalTarget = host && !/\.(?:local|lan|home|internal|test|invalid|example)$/i.test(host)
      && !/^(?:127\.|10\.|192\.168\.|169\.254\.|172\.(?:1[6-9]|2\d|3[01])\.|0\.|255\.|::1$|fe80:|f[cd][0-9a-f]:)/i.test(host);
    if (isExternalTarget) {
      const listCheck = document.createElement('button');
      listCheck.type = 'button';
      responsiveLabel(listCheck, 'Проверить списки', 'Списки', 'Проверить реестр блокировок и CDN через Cheburcheck; имя или IP сервера будет передано внешнему сервису');
      const output = document.createElement('div');
      output.className = 'xk-provider-check-public-lists';
      listCheck.addEventListener('click', async () => {
        setButtonBusy(listCheck, true, 'Запрос к Cheburcheck…');
        beginResult(output, 'Запрос к Cheburcheck…');
        try {
          const data = await api('/api/provider-diagnostics/public-lists', { host }, AbortSignal.timeout(9000));
          paintPublicLists(output, data.result, host);
        } catch (error) {
          output.textContent = error.message || 'Проверка по спискам не выполнена.';
        } finally {
          setButtonBusy(listCheck, false);
          if (details.isConnected && details.open) actions.scrollIntoView({ block: 'nearest' });
        }
      });
      actions.append(listCheck);
      details.append(resultSection(output, 'Реестры и CDN'));
      const external = document.createElement('a');
      external.href = `https://cheburcheck.ru/check?target=${encodeURIComponent(host)}`;
      external.target = '_blank';
      external.rel = 'noopener noreferrer';
      external.setAttribute('aria-label', 'Открыть в Cheburcheck');
      external.dataset.tooltip = 'Открыть подробную проверку сервера на сайте Cheburcheck в новой вкладке';
      const externalLabel = document.createElement('span');
      externalLabel.className = 'xk-provider-check-label-full';
      externalLabel.textContent = 'Открыть в Cheburcheck';
      const externalIcon = document.createElement('span');
      externalIcon.className = 'xk-provider-check-external-icon';
      externalIcon.innerHTML = iconHtml('forward');
      external.append(externalLabel, externalIcon);
      actions.append(external);
    }
    details.insertBefore(actions, facts.nextSibling);
  }

  function render(start = 0) {
    const list = $('provider-check-list');
    if (start === 0) list.replaceChildren();
    $('provider-check-count').textContent = String(targets.length);
    const selectAll = $('provider-check-select-all');
    const newChecked = start === 0 || selectAll.checked;
    targets.slice(start).forEach((target, offset) => {
      const index = start + offset;
      const row = document.createElement('article');
      row.className = 'xk-provider-check-row is-collapsed';
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.checked = newChecked;
      check.dataset.providerCheckIndex = String(index);
      check.setAttribute('aria-label', `Выбрать ${target.name || target.host}`);
      check.dataset.tooltip = `Включить или исключить ${target.name || target.host} из общей проверки`;
      const main = document.createElement('div');
      main.className = 'xk-provider-check-row-main';
      const heading = document.createElement('div');
      heading.className = 'xk-provider-check-row-heading';
      const identity = document.createElement('div');
      identity.className = 'xk-provider-check-identity';
      const title = document.createElement('strong');
      title.textContent = target.name || target.host;
      const rowToggle = document.createElement('button');
      rowToggle.type = 'button';
      rowToggle.className = 'xk-provider-check-row-toggle';
      rowToggle.setAttribute('aria-expanded', 'false');
      rowToggle.setAttribute('aria-label', `Развернуть сведения о ${target.name || target.host}`);
      rowToggle.dataset.tooltip = 'Свернуть или развернуть сведения и результаты сервера';
      const chevron = document.createElement('span');
      chevron.className = 'xk-provider-check-chevron';
      chevron.innerHTML = iconHtml('chevron-down');
      chevron.setAttribute('aria-hidden', 'true');
      rowToggle.append(chevron);
      const endpoint = document.createElement('span');
      endpoint.className = 'xk-provider-check-endpoint';
      endpoint.textContent = `${target.host.includes(':') ? `[${target.host}]` : target.host}:${target.port}`;
      const meta = document.createElement('div');
      meta.className = 'xk-provider-check-meta';
      const network = document.createElement('span');
      network.textContent = target.network.toUpperCase();
      meta.append(network);
      if (target.protocol) {
        const protocol = document.createElement('span');
        protocol.textContent = target.protocol.toUpperCase();
        meta.append(protocol);
      }
      if (target.tls_mode && target.tls_mode !== 'none') {
        const security = document.createElement('span');
        security.textContent = target.tls_mode === 'reality' ? 'REALITY' : 'TLS';
        meta.append(security);
      }
      if (target.source) {
        const source = document.createElement('span');
        source.textContent = target.source;
        meta.append(source);
      }
      const checks = document.createElement('div');
      checks.className = 'xk-provider-check-buttons';
      meta.append(checks);
      const advancedButton = document.createElement('button');
      advancedButton.type = 'button';
      advancedButton.className = 'xk-provider-check-proxy-button';
      advancedButton.innerHTML = iconHtml('ping');
      responsiveLabel(advancedButton, 'Расширенная проверка', 'Расширенная', 'Проверить IP, указанные TCP-порты и передачу ступенчато от 8 до 256 КБ через узел к двум независимым площадкам; до 90 секунд');
      advancedButton.addEventListener('click', async () => {
        const ports = $('provider-check-ports').value.trim();
        if (ports && (!/^[\d,;\s]+$/.test(ports) || ports.split(/[,;\s]+/).length > 4 || ports.split(/[,;\s]+/).some((port) => !/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535))) {
          const settings = modal.querySelector('.xk-provider-check-advanced-settings');
          settings.open = true;
          $('provider-check-ports').focus();
          status('Укажите до четырёх TCP-портов от 1 до 65535, разделённых запятыми или пробелами.', true);
          return;
        }
        const generation = targetsGeneration;
        const output = row.querySelector('.xk-provider-check-advanced-result');
        setButtonBusy(advancedButton, true, 'Проверяем передачу…');
        beginResult(output, 'Проверяем порты и передачу данных через узел. Это может занять до 90 секунд…');
        output.setAttribute('aria-busy', 'true');
        output.scrollIntoView({ block: 'nearest' });
        try {
          const data = await api('/api/provider-diagnostics/advanced-probe', {
            ref: target.proxy_ref, index: target.proxy_index, target, ports,
          }, AbortSignal.timeout(105000));
          if (generation !== targetsGeneration) return;
          paintAdvancedComparison(output, data.result);
          status(data.result?.status === 'ok' ? 'Расширенная проверка завершена. Результаты показаны у выбранного сервера.' : data.result?.message || 'Проверка не выполнена.', data.result?.status !== 'ok');
        } catch (error) {
          if (generation !== targetsGeneration) return;
          const result = { status: 'unavailable', message: error.name === 'TimeoutError' ? 'Истекло время ожидания расширенной проверки.' : error.message || 'Проверка не выполнена.' };
          paintAdvancedComparison(output, result);
        } finally {
          output.removeAttribute('aria-busy');
          setButtonBusy(advancedButton, false);
        }
      });
      checks.append(advancedButton);
      let tlsProfileOutput;
      if (target.proxy_ref && Number.isInteger(target.proxy_index) && (target.tls_mode === 'standard' || target.tls_mode === 'reality')) {
        const tlsProfileButton = document.createElement('button');
        tlsProfileButton.type = 'button';
        tlsProfileButton.className = 'xk-provider-check-proxy-button';
        tlsProfileButton.innerHTML = iconHtml('ping');
        responsiveLabel(tlsProfileButton, 'TLS-профиль ядра', 'TLS-профиль', 'Сравнить передачу через временное Xray или Mihomo с настроенным fingerprint и контрольными Chrome/Firefox');
        tlsProfileOutput = document.createElement('div');
        tlsProfileOutput.className = 'xk-provider-check-comparison xk-provider-check-tls-profile';
        tlsProfileOutput.setAttribute('role', 'status');
        tlsProfileOutput.setAttribute('aria-live', 'polite');
        tlsProfileButton.addEventListener('click', async () => {
          setButtonBusy(tlsProfileButton, true, 'Снимаем TLS-профиль…');
          beginResult(tlsProfileOutput, 'Временное ядро подключается к контрольному TLS-сервису…');
          try {
            const data = await api('/api/provider-diagnostics/tls-profile', { ref: target.proxy_ref, index: target.proxy_index }, AbortSignal.timeout(105000));
            paintTlsProfile(tlsProfileOutput, data.result);
          } catch (error) {
            tlsProfileOutput.textContent = error.message || 'Проверка TLS-профиля не выполнена.';
          } finally {
            setButtonBusy(tlsProfileButton, false);
          }
        });
        checks.append(tlsProfileButton);
      }
      if (target.proxy_ref && Number.isInteger(target.proxy_index)) {
        const proxyButton = document.createElement('button');
        proxyButton.type = 'button';
        proxyButton.className = 'xk-provider-check-proxy-button';
        proxyButton.innerHTML = iconHtml('ping');
        responsiveLabel(proxyButton, 'Проверить прокси', 'Прокси', `Запустить временный ${target.proxy_engine === 'mihomo' ? 'Mihomo' : 'Xray'} и проверить HTTPS-запрос через этот прокси с маршрута панели`);
        proxyButton.addEventListener('click', async () => {
          setButtonBusy(proxyButton, true, 'Проверяем прокси…');
          beginResult(row.querySelector('.xk-provider-check-proxy-result'), 'Проверяем HTTPS-запрос через временное ядро…');
          try {
            const data = await api('/api/provider-diagnostics/proxy-probe', { ref: target.proxy_ref, index: target.proxy_index }, AbortSignal.timeout(30000));
            proxyResults.set(index, data.result);
          } catch (error) {
            proxyResults.set(index, { status: 'unavailable', message: error.name === 'TimeoutError' ? 'Время ожидания ответа истекло.' : error.message || 'Проверка не выполнена.' });
          } finally {
            setButtonBusy(proxyButton, false);
            paintResult(index);
          }
        });
        checks.append(proxyButton);
        const resourceButton = document.createElement('button');
        resourceButton.type = 'button';
        resourceButton.className = 'xk-provider-check-proxy-button';
        resourceButton.innerHTML = iconHtml('search');
        responsiveLabel(resourceButton, 'Сравнить доступ', 'Доступ', 'Сравнить введённый URL напрямую и через этот прокси к одному публичному IP; имя будет передано Cheburcheck');
        resourceButton.addEventListener('click', async () => {
          const input = $('provider-check-resource-url');
          const feedback = $('provider-check-resource-feedback');
          const output = row.querySelector('.xk-provider-check-resource-result');
          let resource;
          try {
            resource = comparisonResourceUrl(input);
          } catch (error) {
            feedback.textContent = error.message;
            input.setAttribute('aria-invalid', 'true');
            output.replaceChildren();
            input.focus();
            return;
          }
          feedback.textContent = '';
          input.removeAttribute('aria-invalid');
          setButtonBusy(resourceButton, true, 'Сравниваем доступ…');
          output.classList.add('is-loading');
          beginResult(output, `Проверяем ${resource.hostname} напрямую и через этот прокси…`);
          output.scrollIntoView({ block: 'nearest' });
          status(`Сравниваем доступ к ${resource.hostname} через выбранный сервер…`);
          try {
            const data = await api('/api/provider-diagnostics/resource-compare', { url: resource.href, ref: target.proxy_ref, index: target.proxy_index }, AbortSignal.timeout(45000));
            paintResourceComparison(output, data.result);
            status(data.result?.status === 'ok'
              ? `Сравнение ${resource.hostname} завершено. Результат показан у выбранного сервера.`
              : data.result?.message || 'Сравнение не выполнено.', data.result?.status !== 'ok');
          } catch (error) {
            output.textContent = error.name === 'TimeoutError' ? 'Время сравнения истекло.' : error.message || 'Сравнение не выполнено.';
            status(output.textContent, true);
          } finally {
            output.classList.remove('is-loading');
            setButtonBusy(resourceButton, false);
          }
        });
        checks.append(resourceButton);
      }
      identity.append(title, endpoint);
      const state = document.createElement('div');
      state.className = 'xk-provider-check-row-state';
      const details = document.createElement('details');
      details.className = 'xk-provider-check-details';
      details.hidden = true;
      const resourceOutput = document.createElement('div');
      resourceOutput.className = 'xk-provider-check-resource-result';
      resourceOutput.setAttribute('role', 'status');
      resourceOutput.setAttribute('aria-live', 'polite');
      const advancedOutput = document.createElement('div');
      advancedOutput.className = 'xk-provider-check-advanced-result';
      advancedOutput.setAttribute('role', 'status');
      advancedOutput.setAttribute('aria-live', 'polite');
      const body = document.createElement('div');
      body.className = 'xk-provider-check-row-body';
      body.hidden = true;
      body.id = `provider-check-body-${index}`;
      rowToggle.setAttribute('aria-controls', body.id);
      body.append(meta, resultSection(advancedOutput, 'Расширенная проверка'));
      if (tlsProfileOutput) body.append(resultSection(tlsProfileOutput, 'TLS-профиль ядра'));
      body.append(resultSection(resourceOutput, 'Сравнение доступа'), details);
      const proxyOutput = document.createElement('div');
      proxyOutput.className = 'xk-provider-check-proxy-result';
      body.append(proxyOutput);
      rowToggle.addEventListener('click', () => {
        animateDisclosureChange(body, () => {
          const collapsed = row.classList.toggle('is-collapsed');
          if (collapsed && body.contains(document.activeElement)) rowToggle.focus({ preventScroll: true });
          body.inert = collapsed;
          body.hidden = collapsed;
          rowToggle.setAttribute('aria-expanded', String(!collapsed));
          rowToggle.setAttribute('aria-label', `${collapsed ? 'Развернуть' : 'Свернуть'} сведения о ${target.name || target.host}`);
        });
      });
      heading.append(rowToggle, identity);
      main.replaceChildren(heading);
      row.append(check, main, state, body);
      list.appendChild(row);
      paintResult(index);
    });
    const inputs = [...list.querySelectorAll('[data-provider-check-index]')];
    const selected = inputs.filter((input) => input.checked).length;
    selectAll.checked = selected === inputs.length;
    selectAll.indeterminate = selected > 0 && selected < inputs.length;
    $('provider-check-run').disabled = running || selected === 0;
    $('provider-check-more-wrap').hidden = mode !== 'current' || core !== 'xray' || !hasMoreTargets;
    $('provider-check-more').disabled = running || loadingMoreTargets;
  }

  function setTargets(items, warnings = [], truncated = false, hasMore = false) {
    const savedXray = mode === 'current' && core === 'xray';
    const sourceItems = Array.isArray(items) ? items : [];
    targets = savedXray ? sourceItems : sourceItems.slice(0, 200);
    hasMoreTargets = hasMore;
    results = new Map();
    proxyResults = new Map();
    targetsGeneration += 1;
    render();
    updateOverview();
    const limited = !savedXray && (truncated || sourceItems.length > 200);
    const count = targets.length ? `${hasMore || limited ? 'Показано' : 'Найдено'} серверов: ${targets.length}.` : 'Серверы не найдены.';
    const notice = warnings.filter(Boolean).join(' ');
    status(`${count}${notice ? ` ${notice}` : ''}${limited ? ' Лимит ручного ввода: 200; остальные серверы не загружены.' : ''}${hasMore ? ' Есть ещё серверы.' : ''}`, targets.length === 0 && warnings.length > 0);
  }

  async function loadCurrent() {
    const token = ++sequence;
    status('Читаем сохранённую конфигурацию…');
    try {
      const data = await api(`/api/provider-diagnostics/targets?core=${core}`);
      if (token === sequence && mode === 'current') setTargets(data.targets, [], false, data.has_more === true);
    } catch (error) {
      if (token === sequence) status(error.message || 'Не удалось прочитать конфигурацию.', true);
    }
  }

  async function loadMoreCurrent() {
    if (loadingMoreTargets || running || !hasMoreTargets || mode !== 'current' || core !== 'xray') return;
    const token = sequence;
    const offset = targets.length;
    loadingMoreTargets = true;
    setButtonBusy($('provider-check-more'), true);
    try {
      const data = await api(`/api/provider-diagnostics/targets?core=xray&offset=${offset}`, null, AbortSignal.timeout(15000));
      if (token !== sequence || mode !== 'current') return;
      const next = Array.isArray(data.targets) ? data.targets : [];
      hasMoreTargets = data.has_more === true && next.length > 0;
      targets.push(...next);
      render(offset);
      status(`${hasMoreTargets ? 'Показано' : 'Найдено'} серверов: ${targets.length}.${hasMoreTargets ? ' Есть ещё серверы.' : ''}`);
    } catch (error) {
      if (token === sequence) status(error.message || 'Не удалось загрузить следующую часть серверов.', true);
    } finally {
      loadingMoreTargets = false;
      setButtonBusy($('provider-check-more'), false);
      $('provider-check-more').disabled = running;
    }
  }

  async function parseManual() {
    const source = $('provider-check-input').value.trim();
    if (!source) return status('Введите адрес, ссылку или подписку.', true);
    const token = ++sequence;
    $('provider-check-parse').disabled = true;
    status('Разбираем источник…');
    try {
      const data = await api('/api/provider-diagnostics/parse', { source, core }, AbortSignal.timeout(45000));
      if (token === sequence && mode === 'manual') setTargets(data.targets, data.warnings, data.truncated);
    } catch (error) {
      if (token === sequence) status(error.name === 'TimeoutError' || error.name === 'AbortError'
        ? 'Не удалось дождаться ответа подписки. Проверьте доступ к ней с устройства панели и повторите запрос.'
        : error.message || 'Не удалось разобрать источник.', true);
    } finally {
      $('provider-check-parse').disabled = false;
    }
  }

  function selectMode(next) {
    mode = next;
    sequence += 1;
    abortRun?.abort();
    running = false;
    setButtonBusy(activeTrigger, false);
    activeTrigger = null;
    setButtonBusy($('provider-check-run'), false);
    targets = [];
    hasMoreTargets = false;
    results = new Map();
    proxyResults = new Map();
    for (const value of ['current', 'manual']) {
      const active = value === mode;
      $(`provider-check-mode-${value}`).classList.toggle('is-active', active);
      $(`provider-check-mode-${value}`).setAttribute('aria-selected', String(active));
      $(`provider-check-${value}-panel`).hidden = !active;
    }
    render();
    updateOverview();
    if (mode === 'current') void loadCurrent();
    else status('');
  }

  function open(nextCore, source = '') {
    returnFocus = document.activeElement;
    core = nextCore === 'mihomo' ? 'mihomo' : 'xray';
    $('provider-check-title').textContent = `Диагностика серверов ${core === 'mihomo' ? 'Mihomo' : 'Xray'}`;
    $('provider-check-source-title').textContent = `Сохранённая конфигурация ${core === 'mihomo' ? 'Mihomo' : 'Xray'}`;
    if (source) $('provider-check-input').value = source;
    modal.classList.remove('hidden');
    document.body.classList.add('modal-open');
    selectMode(source ? 'manual' : 'current');
    (source ? $('provider-check-input') : $('provider-check-close')).focus();
  }

  function close() {
    sequence += 1;
    abortRun?.abort();
    running = false;
    setButtonBusy(activeTrigger, false);
    activeTrigger = null;
    setButtonBusy($('provider-check-run'), false);
    modal.classList.add('hidden');
    if (!document.querySelector('.modal:not(.hidden)')) document.body.classList.remove('modal-open');
    returnFocus?.focus?.();
  }

  async function run(onlyIndex = null, trigger = null) {
    if (running) return;
    const selected = onlyIndex == null
      ? [...modal.querySelectorAll('[data-provider-check-index]:checked')].map((input) => Number(input.dataset.providerCheckIndex))
      : [onlyIndex];
    if (!selected.length) return status('Выберите хотя бы один сервер.', true);
    running = true;
    const token = ++sequence;
    abortRun = new AbortController();
    activeTrigger = trigger;
    setButtonBusy($('provider-check-run'), true, 'Проверяем выбранные…');
    setButtonBusy(trigger, true, 'Повторяем…');
    $('provider-check-more').disabled = true;
    let cursor = 0;
    let completed = 0;
    status(`Проверено 0 из ${selected.length}…`);
    const worker = async () => {
      while (cursor < selected.length && token === sequence) {
        const index = selected[cursor++];
        try {
          const data = await api('/api/provider-diagnostics/probe', targets[index], AbortSignal.any([abortRun.signal, AbortSignal.timeout(25000)]));
          if (token === sequence) results.set(index, data.result);
        } catch (error) {
          if (token === sequence) results.set(index, { ...targets[index], status: 'probe_error', message: error.message || 'Запрос диагностики не завершился.' });
        }
        if (token !== sequence) return;
        completed += 1;
        paintResult(index);
        updateOverview();
        status(`Проверено ${completed} из ${selected.length}.`);
      }
    };
    await Promise.all([worker(), worker()]);
    if (token !== sequence) return;
    running = false;
    setButtonBusy(trigger, false);
    activeTrigger = null;
    setButtonBusy($('provider-check-run'), false);
    $('provider-check-run').disabled = !modal.querySelector('[data-provider-check-index]:checked');
    $('provider-check-more').disabled = loadingMoreTargets;
    const entries = selected.map((index) => results.get(index));
    status(`Готово: TCP доступен у ${entries.filter((item) => item.status === 'reachable').length}, таймаутов ${entries.filter((item) => item.status === 'timeout').length}, проверено ${completed}.`);
  }

  document.addEventListener('click', (event) => {
    const trigger = event.target.closest('[data-provider-check-core]');
    if (trigger) open(trigger.dataset.providerCheckCore);
  });
  document.addEventListener('xk-provider-check-open', (event) => open(event.detail?.core, event.detail?.source || ''));
  $('provider-check-close').addEventListener('click', close);
  $('provider-check-cancel').addEventListener('click', close);
  $('provider-check-mode-current').addEventListener('click', () => selectMode('current'));
  $('provider-check-mode-manual').addEventListener('click', () => selectMode('manual'));
  $('provider-check-refresh').addEventListener('click', async () => {
    setButtonBusy($('provider-check-refresh'), true, 'Читаем…');
    try { await loadCurrent(); } finally { setButtonBusy($('provider-check-refresh'), false); }
  });
  $('provider-check-parse').addEventListener('click', async () => {
    setButtonBusy($('provider-check-parse'), true, 'Разбираем…');
    try { await parseManual(); } finally { setButtonBusy($('provider-check-parse'), false); }
  });
  $('provider-check-run').addEventListener('click', () => void run());
  $('provider-check-resource-url').addEventListener('input', () => {
    $('provider-check-resource-feedback').textContent = '';
    $('provider-check-resource-url').removeAttribute('aria-invalid');
  });
  $('provider-check-more').addEventListener('click', () => void loadMoreCurrent());
  $('provider-check-select-all').addEventListener('change', (event) => {
    modal.querySelectorAll('[data-provider-check-index]').forEach((input) => { input.checked = event.target.checked; });
    $('provider-check-run').disabled = running || !event.target.checked;
  });
  $('provider-check-list').addEventListener('change', (event) => {
    if (!event.target.matches('[data-provider-check-index]')) return;
    const inputs = [...modal.querySelectorAll('[data-provider-check-index]')];
    const selected = inputs.filter((input) => input.checked).length;
    $('provider-check-select-all').checked = selected === inputs.length;
    $('provider-check-select-all').indeterminate = selected > 0 && selected < inputs.length;
    $('provider-check-run').disabled = running || selected === 0;
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !modal.classList.contains('hidden')) {
      event.stopPropagation();
      close();
    }
  }, true);
}
