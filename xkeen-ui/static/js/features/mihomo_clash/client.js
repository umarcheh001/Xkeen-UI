import { getMihomoCoreHttpApi } from '../mihomo_runtime.js';

const STATUS_ENDPOINT = '/api/mihomo/clash/status';
const DNS_QUERY_ENDPOINT = '/api/mihomo/clash/dns/query';
const DNS_ROUTE_CHECK_ENDPOINT = '/api/mihomo/clash/dns/route-check';
const DNS_FLUSH_ENDPOINT = '/api/mihomo/clash/dns/flush';
const FAKE_IP_FLUSH_ENDPOINT = '/api/mihomo/clash/fake-ip/flush';
const RUNTIME_MODE_ENDPOINT = '/api/mihomo/clash/runtime-mode';
const GROUPS_ENDPOINT = '/api/mihomo/clash/proxy-groups';
const SMART_WEIGHTS_ENDPOINT = '/api/mihomo/clash/smart/weights';
const SMART_FLUSH_ENDPOINT = '/api/mihomo/clash/smart/flush';
const EGRESS_INFO_ENDPOINT = '/api/mihomo/clash/egress-info';
const DELAY_ENDPOINT = '/api/mihomo/clash/delay';
const CONNECTIONS_ENDPOINT = '/api/mihomo/clash/connections';
const RULES_ENDPOINT = '/api/mihomo/clash/rules';
const PROVIDERS_ENDPOINT = '/api/mihomo/clash/providers';
const MIGRATION_PREVIEW_ENDPOINT = '/api/mihomo/security/migration-preview';
const MIGRATION_APPLY_ENDPOINT = '/api/mihomo/security/migration-apply';
const EGRESS_LISTENER_PREVIEW_ENDPOINT = '/api/mihomo/security/egress-listener-preview';
const EGRESS_LISTENER_APPLY_ENDPOINT = '/api/mihomo/security/egress-listener-apply';
const DIAGNOSTICS_TRACE_ENDPOINT = '/api/mihomo/clash/diagnostics/trace';
const DIAGNOSTICS_TRAFFIC_ENDPOINT = '/api/mihomo/clash/diagnostics/traffic';
const WS_TOKEN_ENDPOINT = '/api/ws-token';

function httpApi() {
  return getMihomoCoreHttpApi();
}

async function requestJSON(url, init = {}) {
  const http = httpApi();
  if (http && typeof http.fetchJSON === 'function') return http.fetchJSON(url, init);

  const fallbackInit = { credentials: 'same-origin', ...init };
  const method = String(fallbackInit.method || 'GET').toUpperCase();
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const token = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
    fallbackInit.headers = { ...(fallbackInit.headers || {}), 'X-CSRF-Token': token };
  }
  const response = await fetch(url, fallbackInit);
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(payload && payload.error ? String(payload.error) : 'Mihomo Clash request failed');
    error.status = response.status;
    error.data = payload;
    throw error;
  }
  return payload;
}

export async function fetchMihomoClashStatus(options = {}) {
  const init = {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 5000,
    retry: 0,
    signal: options && options.signal ? options.signal : undefined,
  };
  return requestJSON(STATUS_ENDPOINT, init);
}

export function traceMihomoClashDomain(domain, options = {}) {
  const params = new URLSearchParams({ domain: String(domain || '').trim() });
  return requestJSON(`${DIAGNOSTICS_TRACE_ENDPOINT}?${params.toString()}`, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 15000,
    retry: 0,
    signal: options.signal,
  });
}

export function fetchMihomoClashTrafficAnalytics(range = '24h', options = {}) {
  const params = new URLSearchParams({ range: String(range || '24h') });
  return requestJSON(`${DIAGNOSTICS_TRAFFIC_ENDPOINT}?${params.toString()}`, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 10000,
    retry: 0,
    signal: options.signal,
  });
}

export function clearMihomoClashTrafficHistory() {
  return requestJSON(DIAGNOSTICS_TRAFFIC_ENDPOINT, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirmed: true }),
    timeoutMs: 30000,
    retry: 0,
  });
}

export function queryMihomoClashDns(name, type = 'A', options = {}) {
  const params = new URLSearchParams({
    name: String(name || '').trim(),
    type: String(type || 'A').toUpperCase(),
  });
  return requestJSON(`${DNS_QUERY_ENDPOINT}?${params.toString()}`, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

export function probeMihomoClashDnsRoute(name, type = 'A', options = {}) {
  const params = new URLSearchParams({
    name: String(name || '').trim(),
    type: String(type || 'A').toUpperCase(),
  });
  return requestJSON(`${DNS_ROUTE_CHECK_ENDPOINT}?${params.toString()}`, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 5000,
    retry: 0,
    signal: options.signal,
  });
}

export function flushMihomoClashDnsCache(options = {}) {
  return requestJSON(DNS_FLUSH_ENDPOINT, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirmed: true }),
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

export function flushMihomoClashFakeIpCache(options = {}) {
  return requestJSON(FAKE_IP_FLUSH_ENDPOINT, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirmed: true }),
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

export function setMihomoClashRuntimeMode(mode, options = {}) {
  return requestJSON(RUNTIME_MODE_ENDPOINT, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: String(mode || '').toLowerCase() }),
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

export function fetchMihomoClashGroups(options = {}) {
  return requestJSON(GROUPS_ENDPOINT, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 12000,
    retry: 1,
    signal: options.signal,
  });
}

export function fetchMihomoClashSmartWeights(options = {}) {
  return requestJSON(SMART_WEIGHTS_ENDPOINT, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

export function flushMihomoClashSmartCache(options = {}) {
  return requestJSON(SMART_FLUSH_ENDPOINT, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
    credentials: 'same-origin',
    timeoutMs: 12000,
    retry: 0,
    signal: options.signal,
  });
}

export function fetchMihomoClashEgressInfo(options = {}) {
  const query = options.forceRefresh === true ? '?refresh=1' : '';
  return requestJSON(`${EGRESS_INFO_ENDPOINT}${query}`, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 20000,
    retry: 0,
    signal: options.signal,
  });
}

export function previewMihomoEgressListener(options = {}) {
  return requestJSON(EGRESS_LISTENER_PREVIEW_ENDPOINT, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: '{}', credentials: 'same-origin', timeoutMs: 12000, retry: 0,
    signal: options.signal,
  });
}

export function applyMihomoEgressListener(previewId, options = {}) {
  return requestJSON(EGRESS_LISTENER_APPLY_ENDPOINT, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ preview_id: String(previewId || ''), confirmed: true }),
    credentials: 'same-origin', timeoutMs: 60000, retry: 0,
    signal: options.signal,
  });
}

export function selectMihomoClashProxy(group, name, options = {}) {
  return requestJSON(`${GROUPS_ENDPOINT}/${encodeURIComponent(String(group || ''))}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name: String(name || ''),
      disconnect_affected: options.disconnectAffected === true,
      ...(options.expectedPath ? { expected_now: options.expectedNow, expected_path: options.expectedPath } : {}),
    }),
    credentials: 'same-origin',
    timeoutMs: 12000,
    retry: 0,
    signal: options.signal,
  });
}

export function unfixMihomoClashProxy(group, options = {}) {
  return requestJSON(`${GROUPS_ENDPOINT}/${encodeURIComponent(String(group || ''))}/fixed`, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ disconnect_affected: options.disconnectAffected === true }),
    credentials: 'same-origin',
    timeoutMs: 20000,
    retry: 0,
    signal: options.signal,
  });
}

export function testMihomoClashDelay(scope, name, options = {}) {
  return requestJSON(DELAY_ENDPOINT, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      scope: String(scope || ''),
      name: String(name || ''),
      preset: String(options.preset || 'auto'),
      ...(options.provider ? { provider: String(options.provider) } : {}),
      // How long the core itself waits for the probe. Omitted, it keeps the
      // preset default; a batch run asks for a shorter one.
      ...(Number.isFinite(Number(options.timeoutMs))
        ? { timeout_ms: Math.round(Number(options.timeoutMs)) }
        : {}),
    }),
    credentials: 'same-origin',
    // The backend may retry a transient Google probe failure once through the
    // allow-listed Cloudflare preset while holding the same guarded action.
    timeoutMs: 18000,
    retry: 0,
    signal: options.signal,
  });
}

export function fetchMihomoClashConnections(options = {}) {
  return requestJSON(CONNECTIONS_ENDPOINT, {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    timeoutMs: 15000,
    retry: 0,
    signal: options.signal,
  });
}

export function blockMihomoClashConnectionSmart(id, options = {}) {
  return requestJSON(`${CONNECTIONS_ENDPOINT}/smart/${encodeURIComponent(String(id || ''))}`, {
    method: 'DELETE',
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

export function fetchMihomoClashRules(options = {}) {
  return requestJSON(RULES_ENDPOINT, {
    method: 'GET', cache: 'no-store', credentials: 'same-origin',
    timeoutMs: 12000, retry: 0, signal: options.signal,
  });
}

export function fetchMihomoClashProviders(options = {}) {
  return requestJSON(PROVIDERS_ENDPOINT, {
    method: 'GET', cache: 'no-store', credentials: 'same-origin',
    timeoutMs: 20000, retry: 0, signal: options.signal,
  });
}

export function fetchMihomoRuleProviderContent(name, options = {}) {
  const params = new URLSearchParams();
  const query = String(options.query || '').trim();
  if (query) params.set('q', query);
  params.set('limit', String(Math.max(1, Math.min(500, Number(options.limit) || 200))));
  params.set('offset', String(Math.max(0, Number(options.offset) || 0)));
  return requestJSON(`${PROVIDERS_ENDPOINT}/rule/${encodeURIComponent(String(name || ''))}/content?${params}`, {
    method: 'GET', cache: 'no-store', credentials: 'same-origin',
    timeoutMs: 20000, retry: 0, signal: options.signal,
  });
}

export function updateMihomoClashProvider(kind, name, options = {}) {
  const providerKind = String(kind || '');
  return requestJSON(`${PROVIDERS_ENDPOINT}/${encodeURIComponent(providerKind)}/${encodeURIComponent(String(name || ''))}/update`, {
    method: 'POST', credentials: 'same-origin', timeoutMs: 25000, retry: 0, signal: options.signal,
  });
}

export function healthcheckMihomoClashProvider(name, options = {}) {
  return requestJSON(`${PROVIDERS_ENDPOINT}/proxy/${encodeURIComponent(String(name || ''))}/healthcheck`, {
    method: 'POST', credentials: 'same-origin', timeoutMs: 25000, retry: 0, signal: options.signal,
  });
}

export function disconnectMihomoClashConnection(id, options = {}) {
  return requestJSON(`${CONNECTIONS_ENDPOINT}/${encodeURIComponent(String(id || ''))}`, {
    method: 'DELETE',
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

export function disconnectAllMihomoClashConnections(count, options = {}) {
  return requestJSON(CONNECTIONS_ENDPOINT, {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm: true, count: Number(count) || 0 }),
    credentials: 'same-origin',
    timeoutMs: 8000,
    retry: 0,
    signal: options.signal,
  });
}

// A batch contains only IDs captured before confirmation. The caller owns
// progress and cancellation between batches.
export function disconnectMatchedMihomoClashConnections(ids, { signal } = {}) {
  return requestJSON(`${CONNECTIONS_ENDPOINT}/disconnect-matched`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm: true, ids }),
    credentials: 'same-origin',
    // Each upstream disconnect may take several seconds on a slow controller.
    timeoutMs: 150000,
    retry: 0,
    signal,
  });
}

export async function requestMihomoClashWsToken(options = {}) {
  const scope = String(options.scope || 'mihomo-clash');
  const payload = await requestJSON(WS_TOKEN_ENDPOINT, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ scope, ttl: 60 }),
    credentials: 'same-origin',
    timeoutMs: 5000,
    retry: 0,
    signal: options.signal,
  });
  return payload && typeof payload.token === 'string' ? payload.token : '';
}

export function mihomoClashConnectionsWsUrl(token) {
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = new URL('/ws/mihomo-clash/connections', `${scheme}//${window.location.host}`);
  url.searchParams.set('token', String(token || ''));
  return url.toString();
}

export function mihomoClashTelemetryWsUrl(token) {
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = new URL('/ws/mihomo-clash/telemetry', `${scheme}//${window.location.host}`);
  url.searchParams.set('token', String(token || ''));
  return url.toString();
}

export function mihomoClashLogsWsUrl(token, level = 'info') {
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const url = new URL('/ws/mihomo-clash/logs', `${scheme}//${window.location.host}`);
  url.searchParams.set('token', String(token || ''));
  const allowed = new Set(['debug', 'info', 'warning', 'error']);
  url.searchParams.set('level', allowed.has(String(level || '').toLowerCase())
    ? String(level).toLowerCase() : 'info');
  return url.toString();
}

export function previewMihomoClashMigration(transport, options = {}) {
  return requestJSON(MIGRATION_PREVIEW_ENDPOINT, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ transport: String(transport || 'tcp-loopback') }),
    credentials: 'same-origin', timeoutMs: 12000, retry: 0, signal: options.signal,
  });
}

export function applyMihomoClashMigration(transport, previewId, options = {}) {
  return requestJSON(MIGRATION_APPLY_ENDPOINT, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      transport: String(transport || 'tcp-loopback'),
      preview_id: String(previewId || ''),
      confirmed: true,
    }),
    credentials: 'same-origin', timeoutMs: 45000, retry: 0, signal: options.signal,
  });
}

export const mihomoClashClientApi = Object.freeze({
  fetchStatus: fetchMihomoClashStatus,
  queryDns: queryMihomoClashDns,
  flushDnsCache: flushMihomoClashDnsCache,
  flushFakeIpCache: flushMihomoClashFakeIpCache,
  setRuntimeMode: setMihomoClashRuntimeMode,
  fetchGroups: fetchMihomoClashGroups,
  fetchSmartWeights: fetchMihomoClashSmartWeights,
  flushSmartCache: flushMihomoClashSmartCache,
  selectProxy: selectMihomoClashProxy,
  unfixProxy: unfixMihomoClashProxy,
  testDelay: testMihomoClashDelay,
  fetchConnections: fetchMihomoClashConnections,
  fetchRules: fetchMihomoClashRules,
  fetchProviders: fetchMihomoClashProviders,
  fetchRuleProviderContent: fetchMihomoRuleProviderContent,
  updateProvider: updateMihomoClashProvider,
  healthcheckProvider: healthcheckMihomoClashProvider,
  disconnectConnection: disconnectMihomoClashConnection,
  blockSmartConnection: blockMihomoClashConnectionSmart,
  disconnectAllConnections: disconnectAllMihomoClashConnections,
  requestWsToken: requestMihomoClashWsToken,
  previewMigration: previewMihomoClashMigration,
  applyMigration: applyMihomoClashMigration,
});
