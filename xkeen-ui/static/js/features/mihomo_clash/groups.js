import { MOBILE_LAYOUT_QUERY } from 'xk-core/js/ui/responsive.js';
import { createDelayHistory, probeSamples, partialLabel, TARGETS, SERIES_SIZE, summarizeSeries } from './delay_history.js';
import { iconHtml } from 'xk-core/js/ui/operator_icons.js';
import { confirmMihomoAction } from '../mihomo_runtime.js';
import { openServerSets } from './server_sets_view.js';
import {
  animatePickerEnter, animatePickerLeave, animateDisclosureResize, animateDisclosureChange, animateMenuEnter,
} from 'xk-core/js/pages/screen_motion.js';
import { toastXkeen } from 'xk-core/js/features/xkeen_runtime.js';
import { mihomoCountryFlag, mihomoNodeCountryCode, mihomoNodeDisplayName } from './visuals.js';
import {
  fetchMihomoClashGroups,
  fetchMihomoClashSmartWeights,
  flushMihomoClashSmartCache,
  selectMihomoClashProxy,
  testMihomoClashDelay,
  unfixMihomoClashProxy,
} from './client.js';

const SELECTABLE_TYPES = new Set(['selector', 'select', 'urltest', 'fallback', 'smart', 'loadbalance', 'load-balance']);
// Keep the same bounded worker count as Zashboard. This avoids a needlessly
// long serial batch while the backend guard prevents an unbounded probe burst.
const MAX_DELAY_CONCURRENCY = 5;
const MAX_BUSY_RETRIES = 2;
const MAX_RATE_LIMIT_RETRIES = 10;
// A batch probe is a short, bounded burst of five in-flight requests, which is
// what Zashboard does and what the backend guard is sized for. The extra pause
// between items only stretched a large group over minutes, long enough for the
// freshness window to start expiring results while the run was still going.
const DELAY_BATCH_CADENCE_MS = 0;
// Mihomo is asked to give up early during a batch, the way Zashboard does: a
// node that needs more than two seconds is not one the user would pick anyway,
// and waiting the full five multiplies the wall time of a large group.
const BATCH_PROBE_TIMEOUT_MS = 2000;
const MAX_DELAY_HISTORY = 10;
const DELAY_HISTORY_HOVER_MS = 350;
// A latency number is a point-in-time observation, not a live status. Five
// minutes is the safe fallback; auto mode follows the bounded health-check
// interval returned by the backend for the owning provider/group.
const DEFAULT_DELAY_FRESHNESS_TTL_MS = 5 * 60 * 1000;
const MIN_DELAY_FRESHNESS_TTL_MS = 5 * 60 * 1000;
const MAX_DELAY_FRESHNESS_TTL_MS = 60 * 60 * 1000;
const AUTOMATIC_TYPES = new Set(['urltest', 'fallback', 'smart', 'loadbalance', 'load-balance']);
const SMART_RANK_LABELS = Object.freeze({
  MostUsed: 'часто',
  OccasionalUsed: 'иногда',
  RarelyUsed: 'редко',
});
const LOCKED_SELECTION_TYPES = new Set(['loadbalance', 'load-balance']);
const NO_DELAY_TYPES = new Set(['direct', 'reject', 'reject-drop', 'rejectdrop', 'dns', 'pass', 'relay']);
const NO_SORT_TYPES = new Set([
  ...NO_DELAY_TYPES,
  'compatible',
  'selector',
  'select',
  'fallback',
  'urltest',
  'smart',
  'loadbalance',
  'load-balance',
]);
const COLLAPSED_GROUPS_STORAGE_KEY = 'xkeen:mihomo-clash-collapsed-groups';
// A status refresh can finish while the previous group activation is still
// rendering. Do not abort a healthy request (or immediately refetch its
// result) when the same view is activated twice in quick succession.
const ACTIVATION_REFRESH_GUARD_MS = 5000;
const SMART_WEIGHTS_REFRESH_MS = 30000;
const SMART_WEIGHTS_MAX_RETRY_MS = 5 * 60 * 1000;
const SMART_DELAY_REFRESH_MS = 4 * 60 * 1000;
const SMART_DELAY_RETRY_MS = 60 * 1000;

let root = null;
let placeholders = [];
let active = false;
let payload = null;
let runtimeMode = '';
let filterText = '';
let showHidden = false;
let request = null;
let requestSequence = 0;
let loadError = '';
let selection = null;
let setsDialog = null;
let capabilities = {};
let sortMode = 'config';
let latencyPreset = 'auto';
let latencyFreshness = 'auto';
let latencyTestMode = 'safe';
let latencyLowMs = 400;
let latencyMediumMs = 800;
let showTimeoutHidden = false;
let hideUnavailable = false;
let consecutiveTimeouts = 3;
let settingsUnsubscribe = null;
let delayRun = null;
let payloadLoadedAt = 0;
let delayFreshnessTimer = 0;
let smartWeights = Object.create(null);
let smartWeightsAvailable = false;
let smartWeightsTimer = 0;
let smartWeightsRequest = null;
let smartWeightsSignature = '';
let smartWeightsUnsupported = false;
let smartWeightsRetryMs = SMART_WEIGHTS_REFRESH_MS;
let smartWeightsNextAttemptAt = 0;
let smartWeightsCoreVersion = '';
let smartDelayTimer = 0;
let smartDelayRequest = null;
const smartDelayAttempts = new Map();
const collapsedGroups = new Set();
const knownDisclosureGroups = new Set();
let pickerGroup = '';
const pickerQueries = new Map();
// A probe result belongs to the card in the group that initiated it. Keep
// terminal states here so a timeout/error is not replaced by the initial
// Mihomo healthcheck value after the queue has finished.
const groupDelays = new Map();
const latestDelays = new Map();
const historyStore = createDelayHistory();
let historyDialog = null;
let stabilityRun = null;
let delayHistoryPopover = null;
let delayHistoryOwner = null;
let delayHistoryTimer = 0;
let delaySummary = null;
let pendingGroupsRefresh = false;

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function readCollapsedGroupPreferences() {
  try {
    const value = JSON.parse(window.localStorage.getItem(COLLAPSED_GROUPS_STORAGE_KEY) || '{}');
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  } catch (error) {
    return {};
  }
}

function collapsedGroupSnapshot() {
  const value = Object.create(null);
  for (const group of allGroups()) value[group.name] = collapsedGroups.has(group.name);
  return value;
}

function persistMihomoViewSettings(patch = {}) {
  const settingsApi = window.XKeen?.ui?.settings;
  if (!settingsApi) return;
  const mihomoPatch = { ...patch };
  try {
    settingsApi.patchLocal?.({ mihomo: mihomoPatch });
    if (typeof settingsApi.patch === 'function') {
      void settingsApi.patch({ mihomo: mihomoPatch }).catch(() => {});
    }
  } catch (error) {}
}

function persistCollapsedGroups() {
  const value = collapsedGroupSnapshot();
  persistMihomoViewSettings({ collapsedGroups: value });
  // Keep one release of local fallback for deployments where /api/ui-settings
  // is temporarily unavailable. Server settings remain the primary source.
  try { window.localStorage.setItem(COLLAPSED_GROUPS_STORAGE_KEY, JSON.stringify(value)); } catch (error) {}
}

function seedCollapsedGroups(groupItems) {
  const settings = window.XKeen?.ui?.settings?.get?.();
  const serverPreferences = settings?.mihomo?.collapsedGroups;
  const preferences = serverPreferences
    && typeof serverPreferences === 'object'
    && Object.keys(serverPreferences).length
    ? serverPreferences
    : readCollapsedGroupPreferences();
  for (const group of groupItems || []) {
    const name = String(group?.name || '');
    if (!name || knownDisclosureGroups.has(name)) continue;
    knownDisclosureGroups.add(name);
    // A new group starts compact. An explicit saved `false` is the only state
    // that expands it on the next page load.
    if (preferences[name] !== false) collapsedGroups.add(name);
  }
}

function groups() {
  if (!payload || typeof payload !== 'object') return [];
  if (runtimeMode === 'global') {
    return payload.global_group && typeof payload.global_group === 'object'
      ? [payload.global_group]
      : [];
  }
  return Array.isArray(payload.groups) ? payload.groups : [];
}

function allGroups() {
  if (!payload || typeof payload !== 'object') return [];
  const items = Array.isArray(payload.groups) ? [...payload.groups] : [];
  if (payload.global_group && typeof payload.global_group === 'object') {
    items.push(payload.global_group);
  }
  return items;
}

function errorCode(error) {
  return error && error.data && error.data.code ? String(error.data.code) : '';
}

function wait(milliseconds) {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

function notify(message, kind = 'info') {
  try {
    if (window.XKeen?.ui && typeof window.XKeen.ui.toast === 'function') {
      window.XKeen.ui.toast(String(message || ''), kind);
      return;
    }
    if (typeof window.toast === 'function') window.toast(String(message || ''), kind);
  } catch (error) {}
}

function connectionResultCopy(result) {
  const connections = result && result.connections;
  if (!connections || connections.requested !== true) return '';
  const copy = ` Завершено соединений: ${connections.disconnected || 0}`
    + (connections.failed ? `, ошибок: ${connections.failed}` : '')
    + (connections.truncated ? '. Список был ограничен.' : '.');
  return copy;
}

function delayTone(delay) {
  if (!Number.isFinite(delay) || delay <= 0) return 'unknown';
  if (delay <= latencyLowMs) return 'good';
  if (delay <= latencyMediumMs) return 'warning';
  return 'bad';
}

function clampLatencyThreshold(value, minimum, maximum, fallback) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.max(minimum, Math.min(maximum, Math.round(parsed)));
}

function delayKey(groupName, name, provider = '') {
  return `${String(groupName || '')}\u0000${String(provider || '')}\u0000${String(name || '')}`;
}

function latestDelayKey(name, provider = '') {
  return `${String(provider || '')}\u0000${String(name || '')}`;
}

function clampConsecutiveTimeouts(value) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return 3;
  return Math.max(1, Math.min(10, Math.round(parsed)));
}

function applyMihomoUiSettings(settings) {
  const previousHideUnavailable = hideUnavailable;
  const previousConsecutiveTimeouts = consecutiveTimeouts;
  const previousSortMode = sortMode;
  const previousLatencyPreset = latencyPreset;
  const previousLatencyFreshness = latencyFreshness;
  const previousLatencyTestMode = latencyTestMode;
  const previousLatencyLowMs = latencyLowMs;
  const previousLatencyMediumMs = latencyMediumMs;
  let collapsedChanged = false;
  const mihomo = settings?.mihomo && typeof settings.mihomo === 'object'
    ? settings.mihomo
    : {};
  hideUnavailable = mihomo.hideUnavailable === true;
  consecutiveTimeouts = clampConsecutiveTimeouts(mihomo.consecutiveTimeouts);
  sortMode = ['config', 'name', 'delay', 'availability', 'smart'].includes(String(mihomo.proxySortOrder || ''))
    ? String(mihomo.proxySortOrder)
    : 'config';
  latencyPreset = ['auto', 'google', 'cloudflare', 'yandex', 'all'].includes(String(mihomo.latencyPreset || ''))
    ? String(mihomo.latencyPreset)
    : 'auto';
  latencyFreshness = ['auto', '5', '15', '30'].includes(String(mihomo.latencyFreshness || ''))
    ? String(mihomo.latencyFreshness)
    : 'auto';
  latencyTestMode = ['safe', 'core'].includes(String(mihomo.latencyTestMode || ''))
    ? String(mihomo.latencyTestMode)
    : 'safe';
  latencyLowMs = clampLatencyThreshold(mihomo.latencyLowMs, 50, 5000, 400);
  latencyMediumMs = clampLatencyThreshold(mihomo.latencyMediumMs, 100, 10000, 800);
  if (latencyMediumMs <= latencyLowMs) latencyMediumMs = Math.min(10000, latencyLowMs + 50);
  if (mihomo.collapsedGroups && typeof mihomo.collapsedGroups === 'object') {
    for (const [name, collapsed] of Object.entries(mihomo.collapsedGroups)) {
      const previous = collapsedGroups.has(name);
      if (collapsed === true) collapsedGroups.add(name);
      else if (collapsed === false) collapsedGroups.delete(name);
      if (previous !== collapsedGroups.has(name)) collapsedChanged = true;
      knownDisclosureGroups.add(name);
    }
  }
  if (root && (
    hideUnavailable !== previousHideUnavailable
    || consecutiveTimeouts !== previousConsecutiveTimeouts
    || sortMode !== previousSortMode
    || latencyPreset !== previousLatencyPreset
    || latencyFreshness !== previousLatencyFreshness
    || latencyTestMode !== previousLatencyTestMode
    || latencyLowMs !== previousLatencyLowMs
    || latencyMediumMs !== previousLatencyMediumMs
    || collapsedChanged
  )) {
    showTimeoutHidden = false;
    render();
  }
}

function bindMihomoUiSettings() {
  const settingsApi = window.XKeen?.ui?.settings;
  if (!settingsApi) return;
  try {
    if (typeof settingsApi.get === 'function') applyMihomoUiSettings(settingsApi.get());
    if (!settingsUnsubscribe && typeof settingsApi.subscribe === 'function') {
      settingsUnsubscribe = settingsApi.subscribe((settings) => applyMihomoUiSettings(settings));
    }
    if (typeof settingsApi.fetchOnce === 'function') {
      void settingsApi.fetchOnce().then(applyMihomoUiSettings).catch(() => {});
    }
  } catch (error) {}
}

function hasConsecutiveTimeouts(node, threshold = consecutiveTimeouts) {
  const history = Array.isArray(node?.delay_history) ? node.delay_history : [];
  const count = clampConsecutiveTimeouts(threshold);
  if (history.length < count) return false;
  return history.slice(-count).every((entry) => {
    if (!entry || typeof entry !== 'object' || typeof entry.delay_ms === 'boolean') return false;
    const delay = Number(entry.delay_ms);
    return Number.isFinite(delay) && delay === 0;
  });
}

function unavailableVisibilityState() {
  const hidden = new Set();
  const protectedIdentities = new Set();
  if (!hideUnavailable) return { hidden, protectedIdentities };

  for (const group of groups()) {
    for (const node of group.nodes || []) {
      if (node.name === group.now || node.name === group.fixed) {
        protectedIdentities.add(historyIdentity(node));
      }
    }
  }
  for (const group of groups()) {
    for (const node of group.nodes || []) {
      const identity = historyIdentity(node);
      // A successful explicit probe is an immediate recovery signal even if
      // the following /proxies refresh has not exposed the new history entry
      // yet.  Timeout state itself still comes exclusively from delay_history.
      if (freshDelayResult(latestDelays.get(identity))?.state === 'done') protectedIdentities.add(identity);
      if (!protectedIdentities.has(identity) && hasConsecutiveTimeouts(node)) hidden.add(identity);
    }
  }
  return { hidden, protectedIdentities };
}

function measurementTimestamp(value, fallback = 0) {
  let timestamp = Number.NaN;
  if (Number.isFinite(value)) timestamp = Number(value);
  else if (value) timestamp = Date.parse(String(value));
  if (!Number.isFinite(timestamp) || timestamp <= 0) timestamp = Number(fallback);
  if (!Number.isFinite(timestamp) || timestamp <= 0) return 0;
  // A router clock slightly ahead of the browser must not keep a result fresh
  // beyond the TTL. The payload load time is a stable local fallback.
  if (timestamp > Date.now()) {
    const fallbackTimestamp = Number(fallback);
    return Number.isFinite(fallbackTimestamp) && fallbackTimestamp > 0
      ? fallbackTimestamp
      : Date.now();
  }
  return timestamp;
}

function configuredFreshnessTtlMs() {
  const minutes = Number(latencyFreshness);
  return Number.isFinite(minutes) && minutes > 0
    ? minutes * 60 * 1000
    : DEFAULT_DELAY_FRESHNESS_TTL_MS;
}

function measurementFreshnessTtlMs(node = null, group = null) {
  if (latencyFreshness !== 'auto') return configuredFreshnessTtlMs();
  const seconds = [node?.healthcheck_interval_seconds, group?.healthcheck_interval_seconds]
    .map(Number)
    .find((value) => Number.isFinite(value) && value > 0);
  if (!seconds) return DEFAULT_DELAY_FRESHNESS_TTL_MS;
  return Math.max(MIN_DELAY_FRESHNESS_TTL_MS, Math.min(MAX_DELAY_FRESHNESS_TTL_MS, seconds * 1000));
}

function isFreshMeasurement(value, fallback = 0, ttlMs = configuredFreshnessTtlMs()) {
  const timestamp = measurementTimestamp(value, fallback);
  return timestamp > 0 && Date.now() < timestamp + ttlMs;
}

function isPayloadFresh() {
  return isFreshMeasurement(payloadLoadedAt, 0, configuredFreshnessTtlMs());
}

function effectiveDelayNode(node, stopAtSmart = false) {
  let current = node;
  const visited = new Set();
  while (current?.name && !visited.has(current.name)) {
    visited.add(current.name);
    if (stopAtSmart && nodeType(current) === 'smart') break;
    const nestedGroup = allGroups().find((candidate) => candidate.name === current.name);
    const selectedName = String(nestedGroup?.now || '');
    if (!selectedName || selectedName === current.name) break;
    const selectedNode = (nestedGroup.nodes || []).find((candidate) => candidate.name === selectedName);
    if (!selectedNode) break;
    current = selectedNode;
  }
  return current || node;
}

function normalizedDelayHistory(history) {
  if (!Array.isArray(history)) return [];
  return history.reduce((items, entry) => {
    const delay = Number(entry?.delay_ms);
    if (!Number.isFinite(delay) || delay <= 0) return items;
    items.push({
      delay: Math.max(0, Math.round(delay)),
      measuredAt: String(entry?.measured_at || ''),
    });
    return items;
  }, []).slice(-MAX_DELAY_HISTORY);
}

function historyIdentity(node) {
  return latestDelayKey(node?.name, node?.provider || node?.provider_candidates?.[0]);
}

function coreHistory(node) {
  const entries = normalizedDelayHistory(node?.delay_history);
  if (!entries.length && Number.isFinite(node?.delay_ms) && node.delay_ms > 0) {
    entries.push({ delay: node.delay_ms, measuredAt: '' });
  }
  return entries;
}

function latestNodeMeasurement(node) {
  for (const candidate of new Set([node, effectiveDelayNode(node)])) {
    const manual = historyStore.latest(historyIdentity(candidate), latencyPreset);
    const latest = manual || coreHistory(candidate).at(-1);
    if (!latest) continue;
    if (!latest.delay) return null;
    return {
      delay: latest.delay,
      partial: partialLabel(latest.preset, latest.samples),
      measuredAt: latest.measuredAt,
      timestamp: measurementTimestamp(latest.measuredAt, payloadLoadedAt),
    };
  }
  return null;
}
function measurementAgeLabel(timestamp) {
  const elapsed = Math.max(0, Date.now() - Number(timestamp || 0));
  if (elapsed < 60 * 1000) return '<1м';
  if (elapsed < 60 * 60 * 1000) return `${Math.floor(elapsed / (60 * 1000))}м`;
  if (elapsed < 24 * 60 * 60 * 1000) return `${Math.floor(elapsed / (60 * 60 * 1000))}ч`;
  return `${Math.floor(elapsed / (24 * 60 * 60 * 1000))}д`;
}

function formatDelayHistoryTime(value) {
  if (!value) return 'время неизвестно';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = (number) => String(number).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
    + ` ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function ensureDelayHistoryPopover() {
  if (delayHistoryPopover?.isConnected) return delayHistoryPopover;
  delayHistoryPopover = document.createElement('div');
  delayHistoryPopover.id = 'mihomo-clash-delay-history-popover';
  delayHistoryPopover.className = 'xk-mihomo-delay-history-popover';
  delayHistoryPopover.setAttribute('role', 'tooltip');
  delayHistoryPopover.addEventListener('pointerenter', () => window.clearTimeout(delayHistoryTimer));
  delayHistoryPopover.addEventListener('pointerleave', deferHideDelayHistory);
  delayHistoryPopover.hidden = true;
  document.body.appendChild(delayHistoryPopover);
  return delayHistoryPopover;
}

function deferHideDelayHistory() {
  window.clearTimeout(delayHistoryTimer);
  if (!delayHistoryPopover || delayHistoryPopover.hidden) return hideDelayHistory();
  // Give the pointer time to cross the gap between the badge and the history.
  delayHistoryTimer = window.setTimeout(hideDelayHistory, 240);
}

function hideDelayHistory() {
  if (delayHistoryTimer) window.clearTimeout(delayHistoryTimer);
  delayHistoryTimer = 0;
  delayHistoryOwner?.removeAttribute?.('aria-describedby');
  delayHistoryOwner = null;
  if (delayHistoryPopover) delayHistoryPopover.hidden = true;
}

function positionDelayHistory(owner, popover) {
  const rect = owner.getBoundingClientRect();
  const box = popover.getBoundingClientRect();
  const margin = 10;
  const gap = 8;
  const viewportWidth = Math.max(1, window.innerWidth || document.documentElement.clientWidth || 1);
  const viewportHeight = Math.max(1, window.innerHeight || document.documentElement.clientHeight || 1);
  const above = rect.top - gap - margin;
  const below = viewportHeight - rect.bottom - gap - margin;
  const position = above >= box.height || above > below ? 'top' : 'bottom';
  const height = Math.min(box.height, Math.max(100, position === 'top' ? above : below));
  popover.style.maxHeight = `${height}px`;
  let left = rect.right - box.width;
  left = Math.max(margin, Math.min(left, viewportWidth - box.width - margin));
  let top = position === 'top' ? rect.top - height - gap : rect.bottom + gap;
  top = Math.max(margin, Math.min(top, viewportHeight - height - margin));
  popover.dataset.position = position;
  popover.style.left = `${Math.round(left)}px`;
  popover.style.top = `${Math.round(top)}px`;
}

function historyContext(owner) {
  const { group: name, node: nodeName, provider = '' } = owner.dataset || owner;
  const group = groups().find(candidate => candidate.name === name);
  const node = group?.nodes?.find(candidate => candidate.name === nodeName && (candidate.provider || '') === provider);
  if (!node) return null;
  const leaf = effectiveDelayNode(node);
  return { node, leaf, group };
}

function sampleMarkup(value) {
  const tone = value > 0 ? delayTone(value) : value === 'error' ? 'bad' : 'warning';
  const label = value > 0 ? `${value} мс` : value === 0 ? 'Без ответа' : value === 'missing' ? 'Нет данных' : 'Ошибка';
  return `<strong data-delay-tone="${tone}">${escapeHtml(label)}</strong>`;
}

function historyMarkup(node, target = '', compact = false) {
  const manual = historyStore.rows(historyIdentity(node), target);
  const core = target ? [] : coreHistory(node);
  const heading = label => `<div class="xk-delay-source">${label}</div>`;
  if (!manual.length && !core.length && !target) {
    const leaf = effectiveDelayNode(node);
    if (leaf !== node && !NO_SORT_TYPES.has(nodeType(leaf))) {
      return heading(`Конечный узел · ${escapeHtml(leaf.name)}`) + historyMarkup(leaf, target, compact);
    }
  }
  const row = (entry, label, value) => `<div class="xk-mihomo-delay-history-row">
    <time datetime="${escapeHtml(entry.measuredAt)}">${escapeHtml(formatDelayHistoryTime(entry.measuredAt))}</time>
    ${label ? `<span>${label}</span>` : ''}${sampleMarkup(value)}</div>`;
  const measured = manual.slice(compact ? -3 : -MAX_DELAY_HISTORY).reverse().map(entry => {
    const samples = Object.entries(entry.samples).filter(([key]) => !target || key === target);
    if (!samples.length) return row(entry, 'Замер', entry.delay);
    return samples.map(([key, value]) => row(entry, TARGETS[key], value)).join('');
  }).join('');
  const background = core.slice(compact ? -MAX_DELAY_HISTORY + Math.min(manual.length, 3) : 0)
    .reverse().map(entry => row(entry, '', entry.delay)).join('');
  const allTargets = !target && manual.some(entry => entry.preset === 'all');
  return (measured ? heading(allTargets ? 'Проверки панели · на карточке лучший ответ из трёх' : 'Проверки панели') + measured : '')
    + (background ? heading('Ядро · адрес не указан') + background : '')
    || '<div class="xk-mihomo-delay-history-empty">Для этого направления пока нет замеров.</div>';
}

function showDelayHistory(owner) {
  if (!owner?.isConnected || historyDialog?.open) return;
  const context = historyContext(owner);
  if (!context) return;
  const popover = ensureDelayHistoryPopover();
  popover.innerHTML = `
    <div class="xk-mihomo-delay-history-title">История задержки</div>
    ${owner.dataset.tooltip ? `<div class="xk-delay-source">${escapeHtml(owner.dataset.tooltip)}</div>` : ''}
    <div class="xk-mihomo-delay-history-list">${historyMarkup(context.node, '', true)}</div>
    <div class="xk-mihomo-delay-history-hint">Нажмите для замера. ПКМ или Shift + Enter — история и стабильность.</div>`;
  popover.style.maxHeight = '';
  popover.hidden = false;
  popover.scrollTop = 0;
  owner.setAttribute('aria-describedby', popover.id);
  positionDelayHistory(owner, popover);
}

function stopStability() {
  stabilityRun?.abort();
  stabilityRun = null;
  scheduleSmartDelay();
}

function openHistory(owner) {
  const context = historyContext(owner);
  if (!context || historyDialog?.open) return;
  // A second open can arrive while the previous dialog is still fading out.
  if (historyDialog) {
    if (stabilityRun) stopStability();
    historyDialog.remove();
  }
  hideDelayHistory();
  const { node, group, leaf } = context;
  const target = !NO_SORT_TYPES.has(nodeType(leaf)) && canProbeNode(leaf) && !allGroups().some(item => item.name === leaf.name)
    ? delayTarget(group.name, leaf) : null;
  const dialog = document.createElement('dialog');
  historyDialog = dialog;
  dialog.className = 'xk-mihomo-sheet xk-delay-details';
  dialog.setAttribute('aria-labelledby', 'xk-delay-title');
  const current = Object.hasOwn(TARGETS, latencyPreset) ? latencyPreset : 'google';
  dialog.innerHTML = `<header><div><h3 id="xk-delay-title">История задержки</h3><div>${escapeHtml(node.name)}</div></div>
    <button class="btn-secondary btn-icon" type="button" aria-label="Закрыть" data-close>${iconHtml('close')}</button></header>
    <div class="xk-delay-scroll">
      <div role="group" aria-label="Направление" class="xk-delay-targets">${Object.entries(TARGETS).map(([key, name]) =>
        `<button type="button" class="btn-secondary" data-target="${key}" aria-pressed="${key === current}">${name}</button>`).join('')}</div>
      ${target ? `<section class="xk-delay-series">
        <div class="xk-delay-series-head"><b>Стабильность</b><span data-progress>10 замеров</span></div>
        ${node !== leaf ? `<div class="xk-delay-leaf">Конечный узел · ${escapeHtml(leaf.name)}</div>` : ''}
        <div class="xk-delay-chart" role="list" aria-label="Результаты проверок"></div>
        <div data-stats role="status">10 последовательных HTTP-проверок без переключения сервера.</div>
        <button type="button" class="btn-secondary" data-series>Проверить стабильность</button>
      </section>` : '<p>Для серии проверок выберите конкретный сервер.</p>'}
      <label class="xk-delay-filter"><input type="checkbox" data-only> Только выбранное направление</label>
      <div class="xk-mihomo-delay-history-list"></div>
    </div>`;
  const list = dialog.querySelector('.xk-mihomo-delay-history-list');
  const only = dialog.querySelector('[data-only]');
  const choices = [...dialog.querySelectorAll('[data-target]')];
  const series = dialog.querySelector('[data-series]');
  const stats = dialog.querySelector('[data-stats]');
  const progress = dialog.querySelector('[data-progress]');
  let preset = current;
  let samples = [];
  const updateHistory = () => { list.innerHTML = historyMarkup(node, only.checked ? preset : ''); };
  const updateSeries = (cancelled = false) => {
    if (!series) return;
    const { replies, min, median, max } = summarizeSeries(samples);
    const running = !!stabilityRun;
    for (const choice of choices) choice.disabled = running;
    progress.textContent = `${cancelled ? 'Остановлено · ' : ''}${samples.length} / ${SERIES_SIZE}`;
    series.disabled = !!delayRun;
    series.textContent = running ? 'Остановить' : delayRun ? 'Идёт проверка группы' : 'Проверить стабильность';
    dialog.querySelector('.xk-delay-chart').innerHTML = Array.from({ length: SERIES_SIZE }, (_, index) => {
      const value = samples[index];
      const label = value === undefined ? '·' : value === 0 ? '—' : value === 'error' ? '!' : value;
      const title = value === undefined ? 'Ожидание' : value === 'error' ? 'Ошибка API' : value === 0 ? 'Без ответа' : `${value} мс`;
      const tone = value === undefined ? '' : value === 0 ? 'warning' : value === 'error' ? 'bad' : delayTone(value);
      const height = value > 0 ? Math.max(10, Math.round(100 * value / max)) : 6;
      return `<span role="listitem" data-delay-tone="${tone}" aria-label="${index+1}. ${title}" title="${title}">
        <i style="height:${height}%"></i><small>${label}</small></span>`;
    }).join('');
    const failures = samples.filter(value => value === 'error').length;
    const timeouts = samples.length - replies - failures;
    stats.textContent = samples.length ? [
      `Ответов ${replies} из ${samples.length}`,
      replies ? `Медиана ${String(median).replace('.', ',')} мс` : '',
      replies ? `${min}–${max} мс` : '',
      timeouts ? `Без ответа: ${timeouts}` : '',
      failures ? `Ошибок: ${failures}` : '',
    ].filter(Boolean).join(' · ') : `10 HTTP-проверок через один сервер · ${TARGETS[preset]}`;
  };
  dialog.addEventListener('probequeueend', () => { updateHistory(); updateSeries(); });
  only.onchange = updateHistory;
  for (const button of choices) button.onclick = () => {
    if (stabilityRun) return;
    preset = button.dataset.target;
    for (const choice of choices) choice.setAttribute('aria-pressed', String(choice === button));
    only.checked = true;
    samples = [];
    updateSeries();
    updateHistory();
  };
  if (series) series.onclick = async () => {
    if (stabilityRun) { stopStability(); updateSeries(true); return; }
    if (!active || delayRun || selection) return;
    stopSmartDelay();
    const controller = new AbortController();
    stabilityRun = controller;
    samples = [];
    updateSeries();
    while (samples.length < SERIES_SIZE && !controller.signal.aborted) {
      let value;
      try {
        const response = await testMihomoClashDelay(target.provider ? 'provider-proxy' : 'proxy', target.name,
          { provider: target.provider, preset, signal: controller.signal });
        const delay = response.results?.find(row => row.name === target.name)?.delay_ms;
        value = Number.isFinite(delay) && delay >= 0 ? delay : 'error';
      } catch (error) {
        if (controller.signal.aborted || !dialog.open) return;
        if (['action_rate_limited', 'action_busy', 'endpoint_not_supported', 'upstream_unreachable'].includes(errorCode(error))) {
          stopStability();
          updateSeries(true);
          const reason = error?.data?.error || error?.message || 'Проверка сейчас недоступна';
          stats.textContent = samples.length ? stats.textContent + ' · ' + reason : reason;
          return;
        }
        value = errorCode(error) === 'upstream_timeout' || error?.name === 'TimeoutError' ? 0 : 'error';
      }
      if (controller.signal.aborted || !dialog.open) return;
      samples.push(value);
      updateSeries();
    }
    if (stabilityRun === controller) { stopStability(); updateSeries(); }
  };
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
  dialog.addEventListener('close', async () => {
    if (dialog === historyDialog) {
      hideDelayHistory();
      stopStability();
    }
    // Native close restores focus and stops the probes immediately. Keep only
    // the outgoing surface until its CSS transitions finish or are cancelled.
    dialog.inert = true;
    if (!document.hidden) {
      await Promise.allSettled(dialog.getAnimations().map(animation => animation.finished));
    }
    if (dialog === historyDialog) historyDialog = null;
    dialog.remove();
  }, { once: true });
  document.body.appendChild(dialog);
  updateHistory();
  updateSeries();
  dialog.showModal();
}
function openPickerElement() {
  const picker = root?.querySelector('dialog.xk-mihomo-picker-popover');
  return picker?.open ? picker : null;
}

function showMobilePicker(picker) {
  picker.showModal();
  // Moving an open dialog or one of its parents removes it from the top
  // layer but leaves [open] set. Restore modality before the next paint.
  const observer = new MutationObserver(() => {
    if (!picker.isConnected || !picker.open || !pickerGroup) {
      observer.disconnect();
      return;
    }
    if (picker.matches(':modal') || !window.matchMedia(MOBILE_LAYOUT_QUERY).matches) return;
    observer.disconnect();
    picker.close();
    showMobilePicker(picker);
  });
  observer.observe(picker, { attributeFilter: ['open'] });
  // Only watch direct child changes along the mounting path. Probes and
  // search update the list inside the dialog and need no observation.
  for (let parent = picker.parentElement; parent; parent = parent.parentElement) {
    observer.observe(parent, { childList: true });
  }
}

function delaySummaryContent(summary) {
  if (!summary) return '';
  const details = summary.probe ? '<button type="button" class="btn-secondary" data-probe-details>История</button>' : '';
  return summary.items.map(({ tone, icon, label }) =>
    `<span data-result="${tone}">${iconHtml(icon)}${escapeHtml(label)}</span>`
  ).join(' ') + ` <span class="xk-mihomo-delay-duration">${escapeHtml(summary.duration)}</span>${details}`;
}

function delaySummaryMarkup() {
  if (!window.matchMedia(MOBILE_LAYOUT_QUERY).matches) return '';
  return `<div class="xk-mihomo-picker-delay-summary" role="status" aria-live="polite"
    data-delay-tone="${delaySummary?.tone || 'info'}"${delaySummary ? '' : ' hidden'}>${delaySummaryContent(delaySummary)}</div>`;
}

function revealPickerResult(summary, tile) {
  const list = tile?.parentElement;
  const bounds = list && summary.closest('dialog').contains(tile) ? list.getBoundingClientRect() : null;
  const row = bounds && tile.getBoundingClientRect();
  const animation = animateDisclosureChange(summary, () => { summary.hidden = false; });
  if (!row || row.bottom <= bounds.top || row.top >= bounds.bottom) return;

  // Follow the tested row as the result takes space from the grid.
  const inset = Math.min(12, Math.max(0, bounds.bottom - row.bottom));
  const keepVisible = () => {
    if (tile.parentElement !== list || !list.isConnected) return;
    const clipped = tile.getBoundingClientRect().bottom + inset - list.getBoundingClientRect().bottom;
    if (clipped > 0) list.scrollBy({ top: clipped, behavior: 'instant' });
  };
  if (!animation) {
    keepVisible();
    return;
  }
  const observer = new ResizeObserver(keepVisible);
  const stop = () => {
    observer.disconnect();
    list.removeEventListener('pointerdown', stop);
    list.removeEventListener('wheel', stop);
  };
  list.addEventListener('pointerdown', stop);
  list.addEventListener('wheel', stop);
  observer.observe(list);
  animation.finished.then(stop, stop);
}

function syncPickerDelaySummary(tile) {
  const summary = openPickerElement()?.querySelector('.xk-mihomo-picker-delay-summary');
  if (!summary) return;
  if (!delaySummary) {
    summary.hidden = true;
    summary.textContent = '';
    return;
  }
  summary.dataset.delayTone = delaySummary.tone;
  summary.innerHTML = delaySummaryContent(delaySummary);
  revealPickerResult(summary, tile);
}

function scheduleDelayHistory(owner, immediate = false) {
  // Native dialog closure restores focus before dispatching the close event.
  if (historyDialog) return;
  hideDelayHistory();
  delayHistoryOwner = owner;
  delayHistoryTimer = window.setTimeout(() => {
    delayHistoryTimer = 0;
    if (delayHistoryOwner === owner) showDelayHistory(owner);
  }, immediate ? 0 : DELAY_HISTORY_HOVER_MS);
}

function clearDelayFreshnessTimer() {
  if (delayFreshnessTimer) window.clearTimeout(delayFreshnessTimer);
  delayFreshnessTimer = 0;
}

function scheduleDelayFreshnessRender() {
  clearDelayFreshnessTimer();
  if (!active) return;
  const now = Date.now();
  let nextExpiry = Number.POSITIVE_INFINITY;
  const consider = (value, fallback = 0, ttlMs = configuredFreshnessTtlMs()) => {
    const timestamp = measurementTimestamp(value, fallback);
    const expiry = timestamp + ttlMs;
    if (timestamp > 0 && expiry > now && expiry < nextExpiry) nextExpiry = expiry;
  };
  for (const result of [...groupDelays.values(), ...latestDelays.values()]) {
    if (result?.state !== 'pending') consider(result?.measuredAt);
  }
  consider(payloadLoadedAt);
  for (const group of groups()) {
    for (const node of group.nodes || []) {
      const measurement = latestNodeMeasurement(node);
      if (measurement) consider(measurement.timestamp, 0, measurementFreshnessTtlMs(node, group));
    }
  }
  if (!Number.isFinite(nextExpiry)) return;
  delayFreshnessTimer = window.setTimeout(() => {
    delayFreshnessTimer = 0;
    if (active) render();
  }, Math.max(1, nextExpiry - now + 25));
}

function freshDelayResult(result) {
  if (!result) return null;
  if (result.state === 'pending') return result;
  return isFreshMeasurement(result.measuredAt) ? result : null;
}

function nodeDelayResult(group, node) {
  const key = delayKey(group.name, node.name, node.provider);
  const effectiveNode = effectiveDelayNode(node);
  const effectiveIdentity = historyIdentity(effectiveNode);
  const smart = effectiveNode === node ? null : effectiveDelayNode(node, true);
  const candidates = [
    delayRun && delayRun.results.get(key),
    groupDelays.get(key),
    latestDelays.get(effectiveIdentity),
    smart !== effectiveNode && nodeType(smart) === 'smart'
      ? latestDelays.get(historyIdentity(smart)) : null,
  ];
  const fresh = candidates.map(freshDelayResult).filter(result => result && (!result.preset || result.preset === latencyPreset));
  return fresh.find((result) => result.state === 'pending')
    || fresh.sort((left, right) => Number(right.measuredAt) - Number(left.measuredAt))[0]
    || null;
}

function nodeAvailability(group, node) {
  const result = nodeDelayResult(group, node);
  // A multi-service probe may succeed before the final service fails. Its
  // merged result takes precedence over the core's last per-service verdict.
  if (result?.state === 'done') return 'available';
  if (result?.state === 'timeout') return 'unavailable';
  if (!isPayloadFresh()) return 'unknown';
  const effectiveNode = effectiveDelayNode(node);
  if (effectiveNode.availability === 'available' || effectiveNode.alive === true) return 'available';
  if (effectiveNode.availability === 'unavailable' || effectiveNode.alive === false) return 'unavailable';
  return 'unknown';
}

function nodeProbeStatus(group, node) {
  const result = nodeDelayResult(group, node);
  const effectiveNode = effectiveDelayNode(node);
  const measurement = latestNodeMeasurement(node);
  const chainCopy = effectiveNode !== node && effectiveNode?.name
    ? ` Текущий узел цепочки: ${effectiveNode.name}.`
    : '';
  if (result?.state === 'pending') {
    return { state: 'pending', label: 'проверка', tooltip: 'Выполняется проверка задержки узла.' };
  }
  if (result?.state === 'timeout') {
    return {
      state: 'unavailable',
      label: 'нет ответа',
      tooltip: 'Узел не ответил на проверку. Нажмите, чтобы повторить.',
    };
  }
  if (result?.state === 'failed') {
    return {
      state: 'failed',
      label: 'ошибка',
      tooltip: 'Не удалось измерить задержку. Нажмите, чтобы повторить.',
    };
  }
  if (result?.state === 'unsupported') {
    return {
      state: 'failed',
      label: 'не поддерживается',
      tooltip: 'Этот Mihomo не поддерживает проверку. Обновите core или запустите тест группы.',
    };
  }
  if (result?.state === 'unreachable') {
    return {
      state: 'failed',
      label: 'API недоступен',
      tooltip: 'Mihomo API недоступен. Нажмите, чтобы повторить.',
    };
  }
  if (result?.state === 'invalid') {
    return {
      state: 'failed',
      label: 'нет результата',
      tooltip: 'Mihomo не вернул задержку этого узла. Нажмите, чтобы повторить.',
    };
  }
  if (result?.state === 'cancelled') {
    return { state: 'cancelled', label: 'отменено', tooltip: 'Проверка отменена. Нажмите, чтобы повторить.' };
  }
  if (result && Number.isFinite(result.delay)) {
    const delay = result.delay;
    return {
      state: result.partial ? 'warning' : delayTone(delay),
      partial: result.partial,
      label: `${delay} мс${result.partial ? ' · ' + result.partial : ''}`,
      tooltip: `Последняя измеренная задержка: ${delay} мс.${chainCopy} Нажмите, чтобы проверить снова.`,
    };
  }
  if (
    (effectiveNode.availability === 'unavailable' || effectiveNode.alive === false)
    && isPayloadFresh()
  ) {
    // This is the core's own health-check verdict, and it is the state a user
    // sees again once a manual measurement ages out. It says "the last check
    // got nothing", which is worth showing plainly but is not an error either.
    return {
      state: 'unavailable',
      label: 'не ответил на фоновой проверке',
      tooltip: `Фоновая проверка ядра не получила ответ от узла.${chainCopy} Нажмите, чтобы проверить сейчас.`,
    };
  }
  if (measurement && isFreshMeasurement(
    measurement.timestamp,
    0,
    measurementFreshnessTtlMs(effectiveNode, group),
  )) {
    return {
      state: measurement.partial ? 'warning' : delayTone(measurement.delay),
      partial: measurement.partial,
      label: `${measurement.delay} мс${measurement.partial ? ' · ' + measurement.partial : ''}`,
      tooltip: `Последняя измеренная задержка: ${measurement.delay} мс.${chainCopy} Нажмите, чтобы проверить снова.`,
    };
  }
  if (measurement) {
    return {
      state: 'stale',
      label: `${measurement.delay} мс`,
      tooltip: `Последняя задержка: ${measurement.delay} мс · ${measurementAgeLabel(measurement.timestamp)} назад (устарела).${chainCopy} Нажмите, чтобы проверить снова.`,
    };
  }
  return {
    state: 'unknown',
    label: 'нет данных',
    tooltip: 'Задержка ещё не измерена. Нажмите, чтобы проверить.',
  };
}

function nodeSearchText(node) {
  return [node.name, node.type, node.provider, ...(node.provider_candidates || [])]
    .join(' ')
    .toLocaleLowerCase('ru');
}

function nodeType(node) {
  return String(node?.type || '').trim().toLowerCase();
}

function canProbeNode(node) {
  return !!node && !NO_DELAY_TYPES.has(nodeType(node));
}

function isTimedOutNode(group, node) {
  const result = nodeDelayResult(group, node);
  if (result?.state === 'done') return false;
  if (result?.state === 'timeout') return true;
  const effectiveNode = effectiveDelayNode(node);
  const history = Array.isArray(effectiveNode?.delay_history) ? effectiveNode.delay_history : [];
  if (!history.length) return false;
  const delay = Number(history[history.length - 1]?.delay_ms);
  return Number.isFinite(delay) && delay === 0;
}

function groupLocksSelection(group) {
  return LOCKED_SELECTION_TYPES.has(String(group?.type || '').trim().toLowerCase());
}

function nodeSelectionDisabled(group, node) {
  if (groupLocksSelection(group)) return true;
  return AUTOMATIC_TYPES.has(String(group?.type || '').trim().toLowerCase()) && isTimedOutNode(group, node);
}

function filteredGroups() {
  const query = filterText.trim().toLocaleLowerCase('ru');
  const unavailable = unavailableVisibilityState().hidden;
  return groups().reduce((result, group) => {
    if (group.hidden && !showHidden) return result;
    const groupMatches = !query || [group.name, group.type, group.now].join(' ').toLocaleLowerCase('ru').includes(query);
    const nodes = Array.isArray(group.nodes)
      ? group.nodes.filter((node) => (
        (showTimeoutHidden || !unavailable.has(historyIdentity(node)))
        && (groupMatches || nodeSearchText(node).includes(query))
      ))
      : [];
    if (groupMatches || nodes.length) result.push({ ...group, nodes: sortNodes(group, nodes) });
    return result;
  }, []);
}

function nodeDelayValue(group, node) {
  const result = nodeDelayResult(group, node);
  const measurement = latestNodeMeasurement(node);
  return result && Number.isFinite(result.delay)
    ? result.delay
    : (measurement && isFreshMeasurement(
      measurement.timestamp,
      0,
      measurementFreshnessTtlMs(effectiveDelayNode(node), group),
    )
      ? measurement.delay
      : Number.POSITIVE_INFINITY);
}

function sortNodes(group, nodes) {
  if (sortMode === 'config') return [...nodes];
  // Weight order is opt-in: weights refresh every 30 s, so nodes move under
  // the pointer, and "config" must keep the order from the YAML.
  if (sortMode === 'smart') {
    if (String(group?.type || '').toLowerCase() !== 'smart' || !smartWeights[group?.name]) {
      return [...nodes];
    }
    const weights = smartWeights[group.name];
    return [...nodes].sort((left, right) => (
      (weights[left.name]?.order ?? Number.MAX_SAFE_INTEGER)
      - (weights[right.name]?.order ?? Number.MAX_SAFE_INTEGER)
    ));
  }
  const sortable = [];
  const fixedPositions = new Map();
  nodes.forEach((node, index) => {
    if (NO_SORT_TYPES.has(nodeType(node))) fixedPositions.set(index, node);
    else sortable.push({ node, index });
  });
  sortable.sort((left, right) => {
    const leftCurrent = left.node.name === group.now ? 1 : 0;
    const rightCurrent = right.node.name === group.now ? 1 : 0;
    if (leftCurrent !== rightCurrent) return rightCurrent - leftCurrent;
    let comparison = 0;
    if (sortMode === 'name') comparison = String(left.node.name).localeCompare(String(right.node.name), 'ru', { sensitivity: 'base' });
    if (sortMode === 'delay') comparison = nodeDelayValue(group, left.node) - nodeDelayValue(group, right.node);
    if (sortMode === 'availability') {
      comparison = Number(nodeAvailability(group, right.node) === 'available')
        - Number(nodeAvailability(group, left.node) === 'available');
    }
    return comparison || left.index - right.index;
  });
  const result = new Array(nodes.length);
  for (const [index, node] of fixedPositions) result[index] = node;
  let sortIndex = 0;
  for (let index = 0; index < result.length; index += 1) {
    if (!result[index]) result[index] = sortable[sortIndex++].node;
  }
  return result;
}

function providerCopy(node) {
  if (node.provider) return node.provider;
  const candidates = Array.isArray(node.provider_candidates) ? node.provider_candidates : [];
  if (node.provider_ambiguous && candidates.length) return `${candidates.length} providers`;
  return 'local';
}

function nodeDisplayName(node, countryCode) {
  return mihomoNodeDisplayName(node?.name, countryCode);
}

function nodeFlagHtml(countryCode) {
  if (!countryCode) return '';
  const flag = mihomoCountryFlag(countryCode);
  const label = flag.label || countryCode;
  const svg = flag.svg || '';
  const fallback = flag.region ? escapeHtml(flag.region) : escapeHtml(flag.code);
  return `<span class="xk-sub-node-country xk-mihomo-node-country" data-country="${countryCode}" role="img" aria-label="${escapeHtml(label)}" data-tooltip="${escapeHtml(label)}">${svg || fallback}</span>`;
}

function thematicGroupIcon(name) {
  const value = String(name || '').trim().toLowerCase();
  if (value === 'fallback') return 'https://cdn.jsdelivr.net/gh/Koolson/Qure@master/IconSet/Color/Available.png';
  if (value === 'fastest' || value.includes('fastest') || value.includes('быстр')) {
    return 'https://cdn.jsdelivr.net/gh/Koolson/Qure@master/IconSet/Color/Speedtest.png';
  }
  return '';
}

function nodeVisualIconHtml(node) {
  const nestedGroup = allGroups().find((group) => group.name === node?.name);
  if (nestedGroup && !node?.icon && !nestedGroup.icon && String(nestedGroup.type || '').trim().toLowerCase() === 'smart') {
    return `<span class="xk-mihomo-node-icon" aria-hidden="true">${iconHtml('smart')}</span>`;
  }
  const icon = String(node?.icon || nestedGroup?.icon || thematicGroupIcon(node?.name) || '').trim();
  if (!icon) return '';
  return `<span class="xk-mihomo-node-icon" aria-hidden="true"><img src="${escapeHtml(icon)}" alt="" loading="lazy" referrerpolicy="no-referrer"></span>`;
}


function renderNodeProbe(group, node) {
  if (!canProbeNode(node)) return '';
  const status = nodeProbeStatus(group, node);
  const probeLabel = `Проверить задержку узла ${node.name}`;
  const probeData = `data-mihomo-node-delay="1" data-group="${escapeHtml(group.name)}" data-node="${escapeHtml(node.name)}" data-provider="${escapeHtml(node.provider || '')}"`;
  const checking = status.state === 'pending';
  // Match the compact latency affordance used by Zashboard: an empty
  // measurement is a neutral action icon, not a repeated "нет данных" label.
  // Keep confirmed health-check failures and manual probe errors visually
  // distinct; their full state remains available to screen readers/tooltips.
  const statusIcon = {
    unavailable: 'server-off',
    failed: 'alert',
    unknown: 'bolt',
  }[status.state] || '';
  const content = statusIcon
    ? `<span class="xk-visually-hidden">${escapeHtml(status.label)}</span>${iconHtml(statusIcon)}`
    : status.partial
      ? `${escapeHtml(status.label.split(' · ')[0])}<span class="xk-visually-hidden"> · </span><span class="xk-probe-fraction">${escapeHtml(status.partial)}</span>`
      : escapeHtml(status.label);
  return checking
    ? `<button type="button" class="xk-mihomo-node-probe is-pending" ${probeData}
        aria-label="Проверяем задержку узла ${escapeHtml(node.name)}" aria-busy="true" data-tooltip-silent="1" disabled>${iconHtml('loading')}</button>`
    : `<button type="button" class="xk-mihomo-node-probe xk-mihomo-node-delay" ${probeData}
        data-delay-tone="${escapeHtml(status.state)}" aria-label="${escapeHtml(probeLabel)}: ${escapeHtml(status.label)}"
        data-mihomo-delay-history="1" data-tooltip-silent="1" aria-keyshortcuts="Shift+Enter"
        ${statusIcon ? `data-tooltip="${escapeHtml(status.tooltip)}"` : ''}
        ${status.partial ? 'data-partial="true"' : ''}
        aria-description="Удерживайте для истории и проверки стабильности">${content}</button>`;
}

function renderNode(group, node) {
  const selected = group.now === node.name;
  const fixed = group.fixed === node.name;
  const selectPending = selection && selection.group === group.name && selection.node === node.name;
  const checking = nodeDelayResult(group, node)?.state === 'pending';
  const selectable = !!group.selectable && SELECTABLE_TYPES.has(String(group.type || '').toLowerCase());
  const selectionDisabled = nodeSelectionDisabled(group, node);
  const alive = { available: 'доступен', unavailable: 'недоступен', unknown: 'нет данных' }[nodeAvailability(group, node)];
  const countryCode = mihomoNodeCountryCode(node.name);
  const displayName = nodeDisplayName(node, countryCode);
  const protocol = [node.type || 'unknown', node.network, node.security].filter(Boolean).join(' · ');
  const fullMeta = [protocol, providerCopy(node), node.udp === true ? 'UDP' : ''].filter(Boolean).join(' · ');
  // Provider count and UDP are useful diagnostics but make the compact tile
  // compete with its name and latency. Keep them available through the tile
  // tooltip while the visible line stays focused on connection type.
  const meta = protocol;
  const endpoint = [node.server, node.port].filter((value) => value !== '' && value != null).join(':');
  const smart = smartWeights[group.name]?.[node.name];
  const smartRank = smart && String(smart.rank || '').trim();
  const smartRankLabel = SMART_RANK_LABELS[smartRank] || smartRank;
  const smartWeight = smart && Number.isFinite(Number(smart.weight)) ? Number(smart.weight) : null;
  const smartCopy = smartRank
    ? `<span class="xk-mihomo-node-smart" data-smart-rank="${escapeHtml(smartRank)}" data-tooltip="Smart: ${escapeHtml(smartRankLabel)} · вес ${escapeHtml(smartWeight == null ? '—' : `${smartWeight.toFixed(1)}%`)}">${escapeHtml(smartRankLabel)}${smartWeight == null ? '' : ` ${escapeHtml(smartWeight.toFixed(1))}%`}</span>`
    : '';
  return `
    <li class="xk-mihomo-node-row${selected ? ' is-current' : ''}${fixed ? ' is-fixed' : ''}${checking ? ' is-checking' : ''}${selectionDisabled ? ' is-selection-disabled' : ''}" data-node-key="${escapeHtml(encodeURIComponent(delayKey(group.name, node.name, node.provider)))}" data-node-name="${escapeHtml(node.name)}" data-alive="${escapeHtml(alive)}">
      <button type="button" class="xk-mihomo-node-select" data-mihomo-group-select="1"
        data-group="${escapeHtml(group.name)}" data-node="${escapeHtml(node.name)}"
        aria-pressed="${selected ? 'true' : 'false'}" ${selectionDisabled ? 'aria-disabled="true" data-tooltip="Этот узел нельзя зафиксировать в автоматической группе."' : ''}
        ${!selectable || selected || selectPending || selection || selectionDisabled ? 'disabled' : ''}>
        <span class="xk-mihomo-node-main">
          <strong>${fixed ? iconHtml('lock') : ''}${nodeVisualIconHtml(node)}${nodeFlagHtml(countryCode)}<span>${escapeHtml(displayName)}</span></strong>
          <small data-tooltip="${escapeHtml(fullMeta)}">${escapeHtml(meta)}</small>
          ${endpoint ? `<small class="xk-mihomo-node-endpoint" data-tooltip="${escapeHtml(endpoint)}">${escapeHtml(endpoint)}</small>` : ''}
           ${smartCopy}
        </span>
      </button>
      ${renderNodeProbe(group, node)}
    </li>`;
}

function groupSummary(group) {
  const nodes = Array.isArray(group.nodes) ? group.nodes : [];
  const selectable = !!group.selectable && SELECTABLE_TYPES.has(String(group.type || '').toLowerCase());
  const automatic = AUTOMATIC_TYPES.has(String(group.type || '').toLowerCase());
  const mode = automatic ? (group.fixed ? 'зафиксирован' : 'автоматически') : (selectable ? 'ручной выбор' : 'автоматически');
  const availability = isPayloadFresh()
    ? `${nodes.filter((node) => nodeAvailability(group, node) === 'available').length}/${nodes.length} доступны`
    : `${nodes.length} узлов · нет актуальных данных`;
  const smartState = String(group.type || '').toLowerCase() === 'smart'
    ? (smartWeightsAvailable ? 'Smart-веса доступны' : 'Smart-веса недоступны')
    : '';
  return [group.type || 'Unknown', mode, availability, smartState].filter(Boolean).join(' · ');
}

function groupIconHtml(group) {
  const icon = String(group.icon || '').trim();
  // Older configs often omit icons for the built-in automatic groups. Keep
  // those cards visually identifiable even before the template is regenerated.
  const name = String(group.name || '').trim().toLowerCase();
  const type = String(group.type || '').trim().toLowerCase();
  if (!icon && type === 'smart') {
    return `<span class="xk-mihomo-group-icon xk-mihomo-group-icon--default" aria-hidden="true">${iconHtml('smart', 'xk-mihomo-group-default-icon')}</span>`;
  }
  const thematicIcon = thematicGroupIcon(name);
  const resolvedIcon = icon || thematicIcon;
  if (!resolvedIcon) {
    return `<span class="xk-mihomo-group-icon xk-mihomo-group-icon--default" aria-hidden="true">${iconHtml('dns', 'xk-mihomo-group-default-icon')}</span>`;
  }
  return `<span class="xk-mihomo-group-icon"><img src="${escapeHtml(resolvedIcon)}" alt="" loading="lazy" referrerpolicy="no-referrer"></span>`;
}

function groupFixedStatusHtml(group) {
  const automatic = AUTOMATIC_TYPES.has(String(group.type || '').toLowerCase());
  if (automatic && group.fixed) {
    return `<span class="xk-mihomo-group-fixed">${iconHtml('lock')}Зафиксирован: <strong>${escapeHtml(group.fixed)}</strong></span>`;
  }
  return '';
}

function pickerNodeIconHtml(node) {
  const nestedGroup = allGroups().find((group) => group.name === node?.name);
  if (nestedGroup && !nestedGroup.icon && String(nestedGroup.type || '').trim().toLowerCase() === 'smart') {
    return `<span class="xk-mihomo-picker-node-icon xk-mihomo-picker-node-icon--default" aria-hidden="true">${iconHtml('smart')}</span>`;
  }
  const groupIcon = String(nestedGroup?.icon || thematicGroupIcon(node?.name) || '').trim();
  if (groupIcon) {
    return `<span class="xk-mihomo-picker-node-icon xk-mihomo-picker-node-icon--group"><img src="${escapeHtml(groupIcon)}" alt="" loading="lazy" referrerpolicy="no-referrer"></span>`;
  }
  if (nestedGroup) {
    return `<span class="xk-mihomo-picker-node-icon xk-mihomo-picker-node-icon--default" aria-hidden="true">${iconHtml('dns')}</span>`;
  }
  const countryCode = mihomoNodeCountryCode(node?.name);
  if (countryCode) return nodeFlagHtml(countryCode);
  const icon = String(node?.icon || '').trim();
  if (icon) {
    return `<span class="xk-mihomo-picker-node-icon"><img src="${escapeHtml(icon)}" alt="" loading="lazy" referrerpolicy="no-referrer"></span>`;
  }
  return `<span class="xk-mihomo-picker-node-icon xk-mihomo-picker-node-icon--default" aria-hidden="true">${iconHtml('dns')}</span>`;
}

function pickerSelectedDelayHtml(group, node) {
  if (!node || !canProbeNode(node)) return '';
  const displayStatus = nodeProbeStatus(group, node);
  const statusIcon = {
    pending: 'loading',
    unavailable: 'server-off',
    failed: 'alert',
    unknown: 'bolt',
  }[displayStatus.state] || '';
  const content = statusIcon
    ? `<span class="xk-visually-hidden">${escapeHtml(displayStatus.label)}</span>${iconHtml(statusIcon)}`
    : escapeHtml(displayStatus.label);
  return `<span class="xk-mihomo-picker-delay" data-delay-tone="${escapeHtml(displayStatus.state)}"
    aria-label="Задержка выбранного узла: ${escapeHtml(displayStatus.label)}" data-tooltip="${escapeHtml(displayStatus.tooltip)}">${content}</span>`;
}

function pickerNodes(group) {
  const query = String(pickerQueries.get(group.name) || '').trim().toLocaleLowerCase('ru');
  const nodes = Array.isArray(group.nodes) ? group.nodes : [];
  const unavailable = unavailableVisibilityState().hidden;
  return sortNodes(group, nodes.filter((node) => (
    (showTimeoutHidden || !unavailable.has(historyIdentity(node)))
    && (!query || nodeSearchText(node).includes(query))
  )));
}

function renderPickerOption(group, node) {
  const selected = group.now === node.name;
  const selectPending = selection && selection.group === group.name && selection.node === node.name;
  const selectable = !!group.selectable && SELECTABLE_TYPES.has(String(group.type || '').toLowerCase());
  const selectionDisabled = nodeSelectionDisabled(group, node);
  const countryCode = mihomoNodeCountryCode(node.name);
  const displayName = nodeDisplayName(node, countryCode);
  return `
    <li class="xk-mihomo-picker-option${selected ? ' is-current' : ''}" role="none"
      data-node-key="${escapeHtml(encodeURIComponent(delayKey(group.name, node.name, node.provider)))}"
      data-node-name="${escapeHtml(node.name)}">
      <button type="button" class="xk-mihomo-picker-select" data-mihomo-group-select="1"
        data-group="${escapeHtml(group.name)}" data-node="${escapeHtml(node.name)}"
        role="option" aria-selected="${selected ? 'true' : 'false'}"
        ${selectionDisabled ? 'aria-disabled="true" data-tooltip="Этот узел нельзя зафиксировать в автоматической группе."' : ''}
        ${!selectable || selected || selectPending || selection || selectionDisabled ? 'disabled' : ''}>
        ${pickerNodeIconHtml(node)}
        <span class="xk-mihomo-picker-node-copy"><span>${escapeHtml(displayName)}</span><small>${escapeHtml(node.type || 'Unknown')}${node.udp ? ' / udp' : ''}</small></span>
        ${selected ? `<span class="xk-visually-hidden">Текущий выбор</span>${iconHtml('check')}` : ''}
      </button>
      ${renderNodeProbe(group, node)}
    </li>`;
}

function renderPickerOptions(group) {
  const nodes = pickerNodes(group);
  return nodes.length
    ? nodes.map((node) => renderPickerOption(group, node)).join('')
    : '<li class="xk-mihomo-picker-empty">Ничего не найдено.</li>';
}

function groupUtilityActionsHtml(group) {
  const automatic = AUTOMATIC_TYPES.has(String(group.type || '').toLowerCase());
  const smart = String(group.type || '').toLowerCase() === 'smart';
  return `${smart && smartWeightsAvailable ? `<button type="button" class="btn-secondary xk-mihomo-group-smart-flush" data-mihomo-smart-flush="1" data-group="${escapeHtml(group.name)}" aria-label="Сбросить Smart" data-tooltip="Сбросить историю и веса Smart для всех Smart-групп">${iconHtml('refresh')}<span class="xk-action-label">Сбросить Smart</span></button>` : ''}
    ${automatic && group.fixed && capabilities.proxy_unfix === true ? `<button type="button" class="btn-secondary xk-mihomo-group-unfix" data-mihomo-group-unfix="1" data-group="${escapeHtml(group.name)}" aria-label="Вернуть автоматический выбор">${iconHtml('lock')}<span>Вернуть автоматический выбор</span></button>` : ''}`;
}

function renderCollapsedPicker(group, panelId) {
  const mobile = window.matchMedia(MOBILE_LAYOUT_QUERY).matches;
  const selectedNode = (group.nodes || []).find((node) => node.name === group.now);
  const selectedCountryCode = mihomoNodeCountryCode(selectedNode?.name);
  const selectedName = selectedNode
    ? nodeDisplayName(selectedNode, selectedCountryCode)
    : (group.now || 'Выберите узел');
  const open = pickerGroup === group.name;
  const query = String(pickerQueries.get(group.name) || '');
  const pickerId = `${panelId}-picker`;
  const locked = groupLocksSelection(group);
  return `
    <div class="xk-mihomo-group-picker" data-mihomo-group-picker="${escapeHtml(group.name)}">
      <button type="button" class="xk-mihomo-picker-trigger" data-mihomo-picker-toggle="1"
        data-group="${escapeHtml(group.name)}" role="combobox" aria-haspopup="dialog"
        aria-expanded="${open ? 'true' : 'false'}" aria-controls="${pickerId}" ${locked ? 'aria-disabled="true" disabled data-tooltip="LoadBalance управляется автоматически."' : ''}>
        ${selectedNode ? pickerNodeIconHtml(selectedNode) : `<span class="xk-mihomo-picker-node-icon xk-mihomo-picker-node-icon--default" aria-hidden="true">${iconHtml('dns')}</span>`}
        <span class="xk-mihomo-picker-value">${escapeHtml(selectedName)}</span>
        ${pickerSelectedDelayHtml(group, selectedNode)}
        ${iconHtml('chevron-down', 'xk-mihomo-picker-chevron')}
      </button>
      ${open ? `<dialog id="${pickerId}" class="xk-mihomo-picker-popover" aria-label="Узлы группы ${escapeHtml(group.name)}" ${mobile ? '' : 'open'}>
        <div class="xk-mihomo-picker-heading">
          ${groupIconHtml(group)}<div><strong>${escapeHtml(group.name)}</strong><small>${escapeHtml(group.type)} · ${group.nodes?.length || 0} узлов</small></div>
          ${mobile ? groupUtilityActionsHtml(group) : ''}
          ${mobile && (group.nodes || []).some(canProbeNode) ? `<button type="button" class="btn-secondary btn-icon xk-mihomo-picker-test" data-mihomo-group-delay="1" data-group="${escapeHtml(group.name)}" aria-label="Проверить пинг всех серверов группы ${escapeHtml(group.name)}" data-tooltip="Проверить пинг всех серверов группы">${iconHtml('ping')}</button>` : ''}
          <button type="button" class="btn-secondary btn-icon" data-mihomo-picker-close aria-label="Закрыть выбор узла" ${mobile ? 'autofocus' : ''}>${iconHtml('close')}</button>
        </div>
        ${delaySummaryMarkup()}
        <div class="xk-mihomo-picker-current">${selectedNode ? pickerNodeIconHtml(selectedNode) : ''}<span>${escapeHtml(selectedName)}</span>${pickerSelectedDelayHtml(group, selectedNode)}</div>
        <label class="xk-mihomo-picker-search">
          ${iconHtml('search')}
          <span class="xk-visually-hidden">Поиск узла в группе ${escapeHtml(group.name)}</span>
          <input type="search" data-mihomo-picker-search="1" data-group="${escapeHtml(group.name)}"
            value="${escapeHtml(query)}" placeholder="Найти узел" autocomplete="off">
        </label>
        <ul class="xk-mihomo-picker-options" role="listbox" aria-label="Узлы группы ${escapeHtml(group.name)}">
          ${renderPickerOptions(group)}
        </ul>
      </dialog>` : ''}
    </div>`;
}

function renderGroup(group) {
  const nodes = Array.isArray(group.nodes) ? group.nodes : [];
  // A search result must never stay hidden inside a previously collapsed group.
  // Keep the persisted disclosure state and only expand matches for the duration
  // of the active filter.
  const mobile = window.matchMedia(MOBILE_LAYOUT_QUERY).matches;
  const collapsed = mobile || (collapsedGroups.has(group.name) && !filterText.trim());
  const panelId = `mihomo-group-${encodeURIComponent(group.name).replace(/%/g, '-').replace(/[^a-zA-Z0-9_-]/g, '-')}`;
  const canTestGroup = nodes.some(canProbeNode);
  return `
    <section class="xk-mihomo-group" data-group-name="${escapeHtml(group.name)}">
      <header class="xk-mihomo-group-head${collapsed ? ' is-collapsed' : ''}" data-group="${escapeHtml(group.name)}"
        role="button" tabindex="0" aria-expanded="${mobile ? String(pickerGroup === group.name) : String(!collapsed)}" aria-controls="${mobile ? `${panelId}-picker` : panelId}" ${mobile ? 'aria-haspopup="dialog"' : ''}>
        ${groupIconHtml(group)}
        <div class="xk-mihomo-group-title">
          <div><strong>${escapeHtml(group.name)}</strong>${group.hidden ? '<span class="xk-mihomo-group-flag">hidden</span>' : ''}</div>
          <small title="${escapeHtml(groupSummary(group))}"><span class="xk-mihomo-group-summary-full">${escapeHtml(groupSummary(group))}</span><span class="xk-mihomo-group-summary-compact">${escapeHtml(group.type)} · ${nodes.length}</span></small>
          ${groupFixedStatusHtml(group)}
        </div>
        <div class="xk-mihomo-group-actions">
          ${mobile ? '' : groupUtilityActionsHtml(group)}
          ${collapsed || !canTestGroup ? '' : `<button type="button" class="btn-secondary xk-mihomo-group-test" data-mihomo-group-delay="1"
            data-group="${escapeHtml(group.name)}">${iconHtml('ping')}<span class="xk-action-label">Тест группы</span></button>`}
        </div>
      </header>
      ${collapsed ? renderCollapsedPicker(group, panelId) : ''}
      <div id="${panelId}" class="xk-mihomo-group-body" ${collapsed ? 'hidden' : ''}>
        ${collapsed ? '' : `<ul class="xk-mihomo-node-list" aria-label="Узлы группы ${escapeHtml(group.name)}">
          ${nodes.length ? nodes.map((node) => renderNode(group, node)).join('') : '<li class="xk-mihomo-groups-empty">Нет узлов по текущему фильтру.</li>'}
        </ul>`}
      </div>
    </section>`;
}

function render() {
  if (!root) return;
  const mobile = window.matchMedia(MOBILE_LAYOUT_QUERY).matches;
  if (!mobile && pickerGroup && (!collapsedGroups.has(pickerGroup) || filterText.trim())) pickerGroup = '';
  const previousPicker = root.querySelector('.xk-mihomo-picker-popover');
  const searchFocused = !!previousPicker?.querySelector('[data-mihomo-picker-search]:focus');
  const pickerScroll = previousPicker?.querySelector('.xk-mihomo-picker-options')?.scrollTop || 0;
  hideDelayHistory();
  scheduleDelayFreshnessRender();
  scheduleSmartDelay();
  // Replacing the list would remove the dialog from the top layer and
  // replay its backdrop. Closing the picker renders the latest snapshot.
  if (mobile && pickerGroup && previousPicker?.open && !selection) {
    renderDelayNodes();
    return;
  }
  const list = document.getElementById('mihomo-clash-groups-list');
  const count = document.getElementById('mihomo-clash-groups-count');
  const hiddenToggle = document.getElementById('mihomo-clash-show-hidden');
  const sortSelect = document.getElementById('mihomo-clash-groups-sort');
  const latencyPresetSelect = document.getElementById('mihomo-clash-latency-preset');
  const collapseButton = document.getElementById('mihomo-clash-groups-collapse');
  const timeoutButton = document.getElementById('mihomo-clash-show-timeout-hidden');
  if (!list) return;
  const previousGroups = new Map([...list.querySelectorAll('.xk-mihomo-group')].map(group => [
    group.dataset.groupName,
    { rect: group.getBoundingClientRect(), expanded: group.querySelector('.xk-mihomo-group-head')?.getAttribute('aria-expanded') },
  ]));
  const visibleGroups = filteredGroups();
  const visibleNodes = visibleGroups.reduce((sum, group) => sum + (group.nodes || []).length, 0);
  const visibleExpandedNodes = visibleGroups.reduce(
    (sum, group) => sum + (!mobile && collapsedGroups.has(group.name) && !filterText.trim()
      ? 0
      : (group.nodes || []).filter(canProbeNode).length),
    0,
  );
  if (count) count.textContent = `${visibleGroups.length} групп · ${visibleNodes} узлов`;
  if (hiddenToggle) hiddenToggle.checked = showHidden;
  if (sortSelect) sortSelect.value = sortMode;
  if (latencyPresetSelect) latencyPresetSelect.value = latencyPreset;
  const hiddenTimeoutCount = unavailableVisibilityState().hidden.size;
  if (hiddenTimeoutCount === 0) showTimeoutHidden = false;
  if (timeoutButton) {
    timeoutButton.hidden = hiddenTimeoutCount === 0;
    timeoutButton.setAttribute('aria-pressed', showTimeoutHidden ? 'true' : 'false');
    const value = timeoutButton.querySelector('span');
    if (value) value.textContent = String(hiddenTimeoutCount);
  }
  if (collapseButton) {
    const allCollapsed = visibleGroups.length > 0 && visibleGroups.every((group) => collapsedGroups.has(group.name));
    collapseButton.dataset.mode = allCollapsed ? 'expand' : 'collapse';
    collapseButton.setAttribute('aria-label', allCollapsed ? 'Развернуть все группы' : 'Свернуть все группы');
    const label = collapseButton.querySelector('span:not(.xk-action-icon)');
    if (label) label.textContent = allCollapsed ? 'Развернуть' : 'Свернуть';
  }
  const pending = !payload && !loadError;
  const firstResults = !pending && !!payload && list.classList.contains('is-pending');
  list.classList.toggle('is-pending', pending);
  list.classList.toggle('is-arriving', firstResults);
  if (pending) {
    if (list.firstElementChild !== placeholders[0]) list.replaceChildren(...placeholders);
    syncDelayControls(0);
    return;
  }
  list.innerHTML = loadError && !payload
    ? `<div class="xk-mihomo-groups-empty" role="alert">
        <p>${escapeHtml(loadError)}</p>
        <button type="button" class="btn-secondary" data-mihomo-groups-retry>
          ${iconHtml('refresh')}<span class="xk-action-label">Повторить</span>
        </button>
      </div>`
    : visibleGroups.length
      ? visibleGroups.map(renderGroup).join('')
      : '<div class="xk-mihomo-groups-empty">Группы или узлы по текущему фильтру не найдены.</div>';
  if (!mobile) list.querySelectorAll('.xk-mihomo-group').forEach(group => {
    const previous = previousGroups.get(group.dataset.groupName);
    if (previous && previous.expanded !== group.querySelector('.xk-mihomo-group-head')?.getAttribute('aria-expanded')) {
      animateDisclosureResize(group, previous.rect.height);
    }
  });
  syncDelayControls(visibleExpandedNodes);
  const picker = root.querySelector('dialog.xk-mihomo-picker-popover');
  if (picker && mobile) showMobilePicker(picker);
  if (picker && picker.id !== previousPicker?.id) animatePickerEnter(picker, mobile ? previousGroups.get(pickerGroup)?.rect : null);
  if (picker) {
    picker.querySelector('.xk-mihomo-picker-options').scrollTop = pickerScroll;
    if (searchFocused) picker.querySelector('[data-mihomo-picker-search]')?.focus({ preventScroll: true });
  }
}

async function closePicker() {
  const name = pickerGroup;
  if (!name) return;
  const picker = root?.querySelector('.xk-mihomo-picker-popover');
  const refreshAfterClose = pendingGroupsRefresh;
  const origin = window.matchMedia(MOBILE_LAYOUT_QUERY).matches
    ? root?.querySelector(`[data-group-name="${CSS.escape(name)}"]`)?.getBoundingClientRect()
    : null;
  pickerGroup = '';
  pickerQueries.delete(name);
  delaySummary = null;
  pendingGroupsRefresh = false;
  if (picker) {
    picker.inert = true;
    await animatePickerLeave(picker, origin);
  }
  if (pickerGroup) return;
  render();
  root?.querySelector(`[data-mihomo-picker-toggle][data-group="${CSS.escape(name)}"]`)?.focus({ preventScroll: true });
  if (refreshAfterClose && active) void refreshMihomoClashGroups();
}

function togglePicker(name) {
  if (pickerGroup === name) { void closePicker(); return; }
  delaySummary = null;
  pickerGroup = name;
  render();
  if (pickerGroup && !window.matchMedia(MOBILE_LAYOUT_QUERY).matches) root.querySelector('[data-mihomo-picker-search]')?.focus();
}

function setDelayActionTesting(button, testing, progress = null) {
  if (!button) return;
  button.disabled = testing;
  button.setAttribute('aria-busy', testing ? 'true' : 'false');
  button.dataset.mihomoDelayTesting = testing ? 'true' : 'false';
  const label = button.querySelector('.xk-action-label');
  if (label) {
    if (!label.dataset.defaultLabel) label.dataset.defaultLabel = String(label.textContent || '').trim();
    label.textContent = testing && progress
      ? `Проверка ${Math.min(progress.completed, progress.total)}/${progress.total}`
      : label.dataset.defaultLabel;
  }
  const existing = button.querySelector('.xk-mihomo-delay-spinner');
  if (testing && !existing) {
    const spinner = document.createElement('span');
    spinner.className = 'xk-mihomo-delay-spinner';
    spinner.setAttribute('aria-hidden', 'true');
    button.prepend(spinner);
  } else if (!testing && existing) {
    existing.remove();
  }
}

function syncDelayControls(visibleExpandedNodes) {
  const runButton = document.getElementById('mihomo-clash-test-visible');
  const visibleCount = Number.isFinite(visibleExpandedNodes)
    ? visibleExpandedNodes
    : filteredGroups().reduce(
      (sum, group) => sum + (!window.matchMedia(MOBILE_LAYOUT_QUERY).matches && collapsedGroups.has(group.name) && !filterText.trim()
        ? 0
        : (group.nodes || []).filter(canProbeNode).length),
      0,
    );
  const busy = !!delayRun;
  const source = delayRun?.source || {};
  if (runButton) {
    const testing = busy && source.type === 'visible';
    setDelayActionTesting(runButton, testing, delayRun);
    runButton.disabled = testing || !visibleCount;
  }
  if (!root) return;
  // The backend queue rejects an overlapping request. Keep unrelated controls
  // unchanged, so the only altered button is the action actually in progress.
  root.querySelectorAll('[data-mihomo-group-delay]').forEach((button) => {
    const testing = busy
      && source.type === 'group'
      && source.group === String(button.dataset.group || '');
    setDelayActionTesting(button, testing, delayRun);
  });
}

function renderDelayNodes(keys) {
  if (!root) return;
  const keySet = keys && new Set(keys);
  if (keySet?.size === 0) return;
  const cards = new Map();
  root.querySelectorAll('[data-node-key]').forEach((card) => {
    const key = card.dataset.nodeKey;
    if (!key) return;
    const matches = cards.get(key) || [];
    matches.push(card);
    cards.set(key, matches);
  });
  for (const group of filteredGroups()) {
    for (const node of group.nodes || []) {
      const nodeKey = delayKey(group.name, node.name, node.provider);
      if (keySet && !keySet.has(nodeKey)) continue;
      // The mobile dialog stays mounted during a run. Update its current
      // selection as well as the option, even when search hides that option.
      if (group.now === node.name) {
        const picker = root.querySelector(`[data-mihomo-group-picker="${CSS.escape(group.name)}"]`);
        picker?.querySelectorAll('.xk-mihomo-picker-delay').forEach(badge => {
          const html = pickerSelectedDelayHtml(group, node);
          if (badge.outerHTML !== html) badge.outerHTML = html;
        });
      }
      const matchingCards = cards.get(encodeURIComponent(nodeKey)) || [];
      for (const card of matchingCards) {
        const probe = card.querySelector('.xk-mihomo-node-probe');
        if (!probe) continue;
        const html = renderNodeProbe(group, node);
        if (probe.outerHTML !== html) probe.outerHTML = html;
        card.classList.toggle('is-checking', nodeDelayResult(group, node)?.state === 'pending');
      }
    }
  }
}

function abortLoad() {
  requestSequence += 1;
  if (request) request.abort();
  request = null;
}

function clearSmartWeightsTimer() {
  if (smartWeightsTimer) window.clearTimeout(smartWeightsTimer);
  smartWeightsTimer = 0;
}

function selectedSmartDelayNodes() {
  const nodes = new Map();
  for (const group of groups()) {
    const selected = (group.nodes || []).find((node) => node.name === group.now);
    const smart = effectiveDelayNode(selected, true);
    if (nodeType(smart) === 'smart') nodes.set(smart.name, smart);
  }
  return nodes;
}

function stopSmartDelay() {
  window.clearTimeout(smartDelayTimer);
  smartDelayTimer = 0;
  smartDelayRequest?.abort();
  smartDelayRequest = null;
}

function scheduleSmartDelay() {
  window.clearTimeout(smartDelayTimer);
  smartDelayTimer = 0;
  const supportsDelay = payload?.capabilities?.proxy_delay ?? capabilities.proxy_delay;
  if (!active || !supportsDelay || selection || delayRun || stabilityRun || smartDelayRequest) return;
  const selected = selectedSmartDelayNodes();
  let nextAt = Infinity;
  let nextNode;
  for (const node of selected.values()) {
    const latest = latestDelays.get(historyIdentity(node));
    const lastAttempt = smartDelayAttempts.get(node.name) ?? -Infinity;
    const lastSuccess = latest?.state === 'done' ? latest.measuredAt : -Infinity;
    const dueAt = Math.max(lastAttempt + SMART_DELAY_RETRY_MS, lastSuccess + SMART_DELAY_REFRESH_MS);
    if (dueAt < nextAt) {
      nextAt = dueAt;
      nextNode = node;
    }
  }
  if (!nextNode) return;
  smartDelayTimer = window.setTimeout(() => { void refreshSmartDelay(nextNode); }, Math.max(0, nextAt - Date.now()));
}

async function refreshSmartDelay(node) {
  smartDelayTimer = 0;
  if (!active || selection || delayRun || !selectedSmartDelayNodes().has(node.name)) {
    scheduleSmartDelay();
    return;
  }
  const controller = new AbortController();
  smartDelayRequest = controller;
  smartDelayAttempts.set(node.name, Date.now());
  try {
    const response = await testMihomoClashDelay('proxy', node.name, { preset: 'auto', signal: controller.signal });
    if (controller.signal.aborted || !selectedSmartDelayNodes().has(node.name)) return;
    const delay = response.results?.find((item) => item.name === node.name)?.delay_ms;
    if (Number.isFinite(delay) && delay > 0) {
      const identity = historyIdentity(node);
      latestDelays.set(identity, { state: 'done', delay, measuredAt: Date.now() });
      historyStore.remember(identity, 'auto', delay, probeSamples(response, { name: node.name, delay_ms: delay }, 'auto'));
      render();
    }
  } catch {
    // Retain a successful measurement until its normal freshness window expires.
  } finally {
    if (smartDelayRequest === controller) {
      smartDelayRequest = null;
      scheduleSmartDelay();
    }
  }
}

function hasSmartGroups() {
  return allGroups().some((group) => String(group?.type || '').toLowerCase() === 'smart');
}

// Group and node names come from the user's config, so lookup tables must not
// inherit Object.prototype keys such as "constructor".
function nameTable(entries) {
  return Object.assign(Object.create(null), Object.fromEntries(entries));
}

// Returns whether the visible state changed, so the periodic refresh does not
// re-render (and close the delay history popover) on identical data.
function applySmartWeights(payloadValue) {
  const source = payloadValue?.weights && typeof payloadValue.weights === 'object'
    ? payloadValue.weights
    : {};
  const signature = JSON.stringify(source);
  const changed = !smartWeightsAvailable || signature !== smartWeightsSignature;
  smartWeights = nameTable(Object.entries(source).map(([group, items]) => [
    group,
    nameTable((Array.isArray(items) ? items : [])
      .filter((item) => item && typeof item.name === 'string')
      .map((item) => [item.name, item])),
  ]));
  smartWeightsSignature = signature;
  smartWeightsAvailable = true;
  return changed;
}

function resetSmartWeights() {
  const changed = smartWeightsAvailable || smartWeightsSignature !== '';
  smartWeights = Object.create(null);
  smartWeightsAvailable = false;
  smartWeightsSignature = '';
  return changed;
}

function abortSmartWeights() {
  if (smartWeightsRequest) smartWeightsRequest.abort();
  smartWeightsRequest = null;
}

function scheduleSmartWeightsRefresh() {
  clearSmartWeightsTimer();
  if (!active || !hasSmartGroups() || smartWeightsUnsupported || smartWeightsRequest) return;
  smartWeightsTimer = window.setTimeout(() => {
    smartWeightsTimer = 0;
    void refreshSmartWeights();
  }, Math.max(0, smartWeightsNextAttemptAt - Date.now()));
}

async function refreshSmartWeights() {
  clearSmartWeightsTimer();
  if (!active || !hasSmartGroups() || smartWeightsUnsupported) {
    abortSmartWeights();
    if (resetSmartWeights() && active) render();
    return;
  }
  if (smartWeightsRequest) return;
  // Group reloads and browser returns must respect the same retry deadline.
  if (Date.now() < smartWeightsNextAttemptAt) {
    scheduleSmartWeightsRefresh();
    return;
  }
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  smartWeightsRequest = controller;
  let changed = false;
  try {
    const next = await fetchMihomoClashSmartWeights({ signal: controller?.signal });
    if (!active || smartWeightsRequest !== controller) return;
    changed = applySmartWeights(next);
    smartWeightsRetryMs = SMART_WEIGHTS_REFRESH_MS;
  } catch (error) {
    if (!active || smartWeightsRequest !== controller) return;
    smartWeightsUnsupported = errorCode(error) === 'endpoint_not_supported' || error?.status === 404;
    smartWeightsRetryMs = Math.min(smartWeightsRetryMs * 2, SMART_WEIGHTS_MAX_RETRY_MS);
    changed = resetSmartWeights();
  }
  smartWeightsRequest = null;
  smartWeightsNextAttemptAt = Date.now() + smartWeightsRetryMs;
  if (changed) render();
  scheduleSmartWeightsRefresh();
}

export async function refreshMihomoClashGroups(initialGroups = null) {
  if (!active) return false;
  abortLoad();
  const sequence = ++requestSequence;
  const controller = initialGroups?.controller ?? (typeof AbortController === 'function' ? new AbortController() : null);
  request = controller;
  loadError = '';
  root?.setAttribute('aria-busy', 'true');
  if (!payload) render();
  try {
    const result = initialGroups
      ? await initialGroups.result
      : { data: await fetchMihomoClashGroups({ signal: controller?.signal }) };
    if (result.error) throw result.error;
    const next = result.data;
    if (!active || sequence !== requestSequence) return false;
    payloadLoadedAt = Date.now();
    payload = next && typeof next === 'object' ? next : { groups: [] };
    loadError = '';
    seedCollapsedGroups(allGroups());
    render();
    // Weights are fork-only extras: never delay the group list on them.
    void refreshSmartWeights();
    return true;
  } catch (error) {
    if (controller?.signal.aborted || sequence !== requestSequence) return false;
    loadError = error?.data?.error || error?.message || 'Не удалось загрузить группы Mihomo.';
    if (!payload) render();
    return false;
  } finally {
    if (sequence === requestSequence) {
      request = null;
      root?.setAttribute('aria-busy', 'false');
    }
  }
}

function replaceGroup(group) {
  if (!payload || !group || !group.name) return;
  if (group.name === 'GLOBAL') {
    payload.global_group = { ...(payload.global_group || {}), ...group };
    return;
  }
  if (!Array.isArray(payload.groups)) return;
  payload.groups = payload.groups.map((item) => item.name === group.name ? { ...item, ...group } : item);
}

function showServerSets() {
  if (!active || setsDialog?.open) return;
  if (selection || delayRun || stabilityRun) {
    notify('Дождитесь завершения текущей операции.', 'warning');
    return;
  }
  if (pickerGroup) closePicker();
  const run = {};
  const dialog = openServerSets({
    escapeHtml,
    async snapshot() {
      if (!await refreshMihomoClashGroups() || !dialog.open || !active) return null;
      return { groups: groups(), all: allGroups(), global: runtimeMode === 'global', truncated: payload.truncated };
    },
    async select(row) {
      if (!active || !dialog.open || (selection && selection !== run) || delayRun || capabilities.proxy_select === false) {
        throw new Error('Проверка прервана');
      }
      selection = run;
      stopSmartDelay();
      const result = await selectMihomoClashProxy(row.name, row.target, {
        expectedNow: row.from, expectedPath: row.path,
      });
      if (selection === run && result?.group) replaceGroup(result.group);
      return result;
    },
    finish() {
      if (selection !== run) return;
      selection = null;
      document.dispatchEvent(new CustomEvent('xkeen:mihomo-egress-invalidated', { detail: { reason: 'proxy-select' } }));
      render();
      void refreshMihomoClashGroups();
    },
  });
  setsDialog = dialog;
  dialog.addEventListener('close', () => { if (setsDialog === dialog) setsDialog = null; }, { once: true });
}

async function selectProxy(group, node) {
  if (!active || selection || delayRun) return;
  const previous = groups().find((item) => item.name === group);
  if (!previous || previous.now === node) return;
  const candidate = (previous.nodes || []).find((item) => item.name === node);
  if (groupLocksSelection(previous)) {
    notify('LoadBalance управляется автоматически; ручной выбор заблокирован.', 'warning');
    return;
  }
  if (AUTOMATIC_TYPES.has(String(previous.type || '').toLowerCase()) && isTimedOutNode(previous, candidate)) {
    notify('Нельзя зафиксировать таймаутный узел в автоматической группе.', 'warning');
    return;
  }
  const disconnectAffected = document.getElementById('mihomo-clash-disconnect-after-select')?.checked === true;
  // The shared confirmation must be above the mobile picker in the top layer.
  const modalPicker = root?.querySelector('.xk-mihomo-picker-popover:modal');
  const scrollTop = modalPicker?.querySelector('.xk-mihomo-picker-options')?.scrollTop;
  if (modalPicker) {
    pickerGroup = '';
    modalPicker.close();
  }
  const accepted = await confirmMihomoAction({
    title: `Переключить группу «${group}»?`,
    message: `Выбрать «${node}»?`,
    details: disconnectAffected
      ? 'После переключения закроются только соединения, которые используют эту группу.'
      : 'Текущие соединения продолжат работу.',
    okText: 'Переключить',
    cancelText: 'Отменить',
    danger: disconnectAffected,
  }, `Переключить ${group} на ${node}?${disconnectAffected ? ' Соединения этой группы будут завершены.' : ''}`);
  if (!accepted || !active) {
    if (modalPicker && active) {
      pickerGroup = group;
      render();
      // A background refresh can replace the closed picker while confirming.
      // Restore the tapped option without summoning the phone keyboard.
      const options = openPickerElement()?.querySelector('.xk-mihomo-picker-options');
      if (options) {
        options.scrollTo({ top: scrollTop ?? 0, behavior: 'instant' });
        options.querySelector(`[data-mihomo-group-select][data-node="${CSS.escape(node)}"]`)?.focus({ preventScroll: true });
      }
    }
    return;
  }
  pickerGroup = '';
  stopSmartDelay();
  selection = { group, node };
  render();
  try {
    const result = await selectMihomoClashProxy(group, node, { disconnectAffected });
    if (!active) return;
    if (result && result.group) replaceGroup(result.group);
    render();
    notify(`Группа «${group}» переключена на «${node}».${connectionResultCopy(result)}`, 'success');
    document.dispatchEvent(new CustomEvent('xkeen:mihomo-egress-invalidated', { detail: { reason: 'proxy-select' } }));
    if (!result || !result.reconciled) await refreshMihomoClashGroups();
  } catch (error) {
    const stale = error && error.data && error.data.code === 'proxy_selection_not_available';
    if (stale) await refreshMihomoClashGroups();
    notify(error?.message || 'Не удалось переключить группу Mihomo.', 'error');
  } finally {
    selection = null;
    render();
    if (modalPicker) root?.querySelector(`[data-mihomo-picker-toggle][data-group="${CSS.escape(group)}"]`)?.focus({ preventScroll: true });
  }
}

async function unfixProxy(groupName) {
  if (!active || selection || delayRun || capabilities.proxy_unfix !== true) return;
  const group = groups().find((item) => item.name === groupName);
  if (!group?.fixed || !AUTOMATIC_TYPES.has(String(group.type || '').toLowerCase())) return;
  const disconnectAffected = document.getElementById('mihomo-clash-disconnect-after-select')?.checked === true;
  const accepted = await confirmMihomoAction({
    title: 'Вернуть автоматический выбор?',
    message: disconnectAffected
      ? `Снять фиксацию «${group.fixed}» в группе «${group.name}» и завершить затронутые соединения после успешного изменения?`
      : `Снять фиксацию «${group.fixed}» в группе «${group.name}»? Mihomo снова будет выбирать узел автоматически.`,
    okText: 'Вернуть автоматический выбор',
    cancelText: 'Отменить',
    danger: disconnectAffected,
  }, `Снять фиксацию группы ${group.name}?`);
  if (!accepted || !active) return;
  selection = { group: group.name, node: group.fixed, unfix: true };
  render();
  try {
    const result = await unfixMihomoClashProxy(group.name, { disconnectAffected });
    if (!active) return;
    if (result?.group) replaceGroup(result.group);
    render();
    notify(`Для группы «${group.name}» возвращён автоматический выбор.${connectionResultCopy(result)}`, 'success');
    document.dispatchEvent(new CustomEvent('xkeen:mihomo-egress-invalidated', { detail: { reason: 'proxy-unfix' } }));
    if (!result?.reconciled) await refreshMihomoClashGroups();
  } catch (error) {
    if (errorCode(error) === 'proxy_unfix_not_available') await refreshMihomoClashGroups();
    notify(error?.message || 'Не удалось вернуть автоматический выбор.', 'error');
  } finally {
    selection = null;
    render();
  }
}

async function flushSmartWeights(groupName) {
  if (!active || selection || delayRun || !smartWeightsAvailable) return;
  const accepted = await confirmMihomoAction({
    title: 'Сбросить Smart-веса?',
    message: `Mihomo удалит накопленную историю и веса Smart-групп. Автовыбор начнёт обучение заново.${groupName ? ` Группа «${groupName}» отображается как точка входа, но сброс выполняется для всех Smart-групп ядра.` : ''}`,
    okText: 'Сбросить Smart',
    cancelText: 'Отменить',
    danger: true,
  }, 'Сбросить Smart-веса?');
  if (!accepted || !active) return;
  selection = { smartFlush: true };
  render();
  try {
    await flushMihomoClashSmartCache();
    abortSmartWeights();
    resetSmartWeights();
    smartWeightsNextAttemptAt = 0;
    notify('Smart-веса сброшены. История качества будет собираться заново.', 'success');
    await refreshMihomoClashGroups();
  } catch (error) {
    notify(error?.message || 'Не удалось сбросить Smart-веса.', 'error');
  } finally {
    selection = null;
    render();
  }
}

function delayTarget(groupName, node) {
  const providerCandidates = Array.isArray(node?.provider_candidates)
    ? node.provider_candidates
    : [];
  // Mihomo can omit provider-name when the same node is present in several
  // providers. Zashboard resolves that case to the first provider containing
  // the node and uses the provider-scoped healthcheck endpoint. Do the same
  // instead of falling back to /proxies/{name}/delay, where provider-only or
  // same-name nodes can incorrectly appear unavailable. Keep the node itself
  // as the probe target: if it is a nested group (Fallback/Fastest), probing
  // the selected child would silently drop that card from the run.
  const probeProvider = String(node?.provider || providerCandidates[0] || '');
  return {
    group: String(groupName || ''),
    name: String(node?.name || ''),
    provider: probeProvider,
    key: delayKey(groupName, node?.name, node?.provider),
    identity: historyIdentity(node),
  };
}

function uniqueTargets(targets) {
  const seen = new Set();
  return (targets || []).filter((target) => {
    if (!target?.key || seen.has(target.key)) return false;
    seen.add(target.key);
    return true;
  });
}

function nodeQueueFromGroups(groupItems) {
  const byIdentity = new Map();
  for (const group of groupItems || []) {
    for (const node of group.nodes || []) {
      if (!canProbeNode(node)) continue;
      const target = delayTarget(group.name, node);
      if (!target.name) continue;
      let item = byIdentity.get(target.identity);
      if (!item) {
        item = {
          scope: target.provider ? 'provider-proxy' : 'proxy',
          name: target.name,
          provider: target.provider,
          targets: [],
        };
        byIdentity.set(target.identity, item);
      }
      item.targets.push(target);
    }
  }
  return [...byIdentity.values()].map((item) => ({ ...item, targets: uniqueTargets(item.targets) }));
}

// ``/group/{name}/delay`` is meant for the groups the core tests on its own.
// On a selector-style group Mihomo re-picks ``now`` while answering it, so the
// batch both disturbs the user's choice and reports the group's verdict rather
// than each node's. Zashboard probes those group types node by node; so do we,
// whatever the configured mode says.
const CORE_BATCH_TYPES = new Set(['urltest', 'fallback']);

function coreBatchApplies(name) {
  const group = groups().find((item) => item.name === name);
  return CORE_BATCH_TYPES.has(String(group?.type || '').trim().toLowerCase());
}

function coreGroupQueue(name) {
  const group = groups().find((item) => item.name === name);
  if (!group) return [];
  const targets = uniqueTargets((group.nodes || [])
    .filter(canProbeNode)
    .map((node) => delayTarget(group.name, node))
    .filter((target) => target.name));
  return targets.length ? [{
    scope: 'group',
    name: group.name,
    provider: '',
    targets,
  }] : [];
}

function delayFailureState(error) {
  const code = errorCode(error) || String(error?.code || '');
  if (
    code === 'upstream_timeout'
    // A retryable upstream answer (503 while an outbound is still settling,
    // 5xx under load) tells us nothing was measured. That is the same outcome
    // as an empty probe, and the card says so in the node's terms rather than
    // showing the user an API error they cannot act on.
    || (code === 'upstream_http_error' && error?.data?.retryable === true)
    || error?.name === 'TimeoutError'
    || error?.isTimeout === true
  ) return 'timeout';
  if (code === 'endpoint_not_supported') return 'unsupported';
  if (code === 'upstream_unreachable') return 'unreachable';
  if (code === 'upstream_delay_invalid') return 'invalid';
  return 'failed';
}

function delayRetryAfterMs(error) {
  if (errorCode(error) !== 'action_rate_limited') return 0;
  const seconds = Number(error?.data?.retry_after_seconds);
  if (!Number.isFinite(seconds) || seconds <= 0) return 1000;
  // Add a small cushion so a request does not land on the rolling-window edge.
  return Math.min(61_000, Math.max(1000, Math.ceil(seconds * 1000) + 50));
}

function setTargetResult(target, result) {
  if (!delayRun || !target?.key) return;
  const measuredAt = result?.state === 'pending'
    ? 0
    : measurementTimestamp(result?.measuredAt, Date.now());
  const timedResult = { ...result, measuredAt, preset: delayRun.preset };
  delayRun.results.set(target.key, timedResult);
  groupDelays.set(target.key, timedResult);
  // Share both recovery and a later failed probe across groups containing the
  // same proxy, so an older group-local success cannot keep it available.
  if (timedResult.state === 'done' || timedResult.state === 'timeout') {
    latestDelays.set(target.identity, timedResult);
  }
}

function applyDelayResults(response, item) {
  if (!delayRun) return new Set();
  const { results } = response;
  const { preset } = delayRun;
  const completedIdentities = new Set();
  for (const result of Array.isArray(results) ? results : []) {
    if (!result?.name || !Number.isFinite(result.delay_ms)) continue;
    const matching = (item.targets || []).filter((target) => (
      target.name === result.name
      // The core group endpoint may report a nested group's effective node.
      || target.identity === latestDelayKey(result.name, target.provider)
    ));
    const delay = Number(result.delay_ms);
    const samples = probeSamples(response, result, preset);
    const partial = partialLabel(preset, samples);
    for (const target of matching) {
      if (delay <= 0) {
        setTargetResult(target, { state: Object.values(samples).includes('error') ? 'failed' : 'timeout' });
      } else {
        setTargetResult(target, { state: 'done', delay, partial });
      }
      if (!completedIdentities.has(target.identity)) {
        historyStore.remember(target.identity, preset, delay, samples);
      }
      completedIdentities.add(target.identity);
    }
  }
  return completedIdentities;
}

function syncDelayProgress() {
  if (!delayRun) return;
  let completed = 0;
  for (const targets of delayRun.identities.values()) {
    if (targets.every((target) => delayRun.results.get(target.key)?.state !== 'pending')) completed += 1;
  }
  delayRun.completed = completed;
}

async function requestDelay(item, run) {
  let busyRetries = 0;
  let rateLimitRetries = 0;
  while (delayRun === run && !run.cancelled) {
    try {
      return await testMihomoClashDelay(item.scope, item.name, {
        provider: item.provider,
        preset: delayRun.preset,
        // A single node the user clicked gets the full preset timeout; a batch
        // trades a little accuracy on slow nodes for finishing in seconds.
        timeoutMs: delayRun?.batch ? BATCH_PROBE_TIMEOUT_MS : undefined,
        signal: delayRun.controller?.signal,
      });
    } catch (error) {
      const code = errorCode(error);
      if (code === 'action_busy' && busyRetries < MAX_BUSY_RETRIES) {
        busyRetries += 1;
        await wait(150 + (busyRetries * 35));
        continue;
      }
      const retryAfterMs = delayRetryAfterMs(error);
      if (retryAfterMs > 0 && rateLimitRetries < MAX_RATE_LIMIT_RETRIES) {
        rateLimitRetries += 1;
        await wait(retryAfterMs);
        continue;
      }
      throw error;
    }
  }
  return null;
}

async function probeDelay(item) {
  const run = delayRun;
  if (!run || run.cancelled) return false;
  const keys = (item.targets || []).map((target) => target.key);
  try {
    const result = await requestDelay(item, run);
    if (delayRun !== run || run.cancelled || !result) return false;
    if (result.fallback_used === true) delayRun.fallbacks += 1;
    applyDelayResults(result, item);
    for (const target of item.targets || []) {
      if (delayRun.results.get(target.key)?.state === 'pending') {
        setTargetResult(target, { state: 'invalid' });
      }
    }
    return true;
  } catch (error) {
    if (delayRun !== run || run.cancelled) return false;
    const state = delayFailureState(error);
    const recorded = new Set();
    for (const target of item.targets || []) {
      setTargetResult(target, { state });
      if (error?.data?.probes && !recorded.has(target.identity)) {
        const samples = probeSamples(error.data, { name: target.name, delay_ms: 0 }, run.preset);
        historyStore.remember(target.identity, run.preset, 0, samples);
        recorded.add(target.identity);
      }
    }
    return false;
  } finally {
    if (delayRun === run) {
      syncDelayProgress();
      renderDelayNodes(keys);
      syncDelayControls();
    }
  }
}

function buildDelaySummary(finished) {
  const counts = { done: 0, partial: 0, timeout: 0, skipped: 0, failed: 0 };
  for (const targets of finished.identities.values()) {
    const state = finished.results.get(targets[0]?.key)?.state || 'failed';
    if (finished.results.get(targets[0]?.key)?.partial) counts.partial += 1;
    else if (state === 'done') counts.done += 1;
    else if (state === 'timeout') counts.timeout += 1;
    else if (state === 'cancelled') counts.skipped += 1;
    else counts.failed += 1;
  }
  const duration = `${Math.max(0, (performance.now() - finished.startedAt) / 1000).toFixed(1).replace('.', ',')}\u00a0с`;
  const items = [];
  if (counts.done) items.push({ tone: 'success', icon: 'check', label: `Успешно: ${counts.done}` });
  if (counts.partial) items.push({ tone: 'warning', icon: 'alert', label: `Частично: ${counts.partial}` });
  if (counts.timeout) items.push({ tone: 'warning', icon: 'server-off', label: `Без ответа: ${counts.timeout}` });
  if (counts.failed) items.push({ tone: 'danger', icon: 'alert', label: `Ошибок: ${counts.failed}` });
  if (counts.skipped) items.push({ tone: 'info', icon: 'info', label: `Пропущено: ${counts.skipped}` });
  if (finished.fallbacks) items.push({ tone: 'info', icon: 'info', label: `Резервная проверка: ${finished.fallbacks}` });
  let tone = 'info';
  if (counts.failed && !counts.done && !counts.partial) tone = 'danger';
  else if (counts.partial || counts.timeout || counts.failed || (counts.skipped && counts.done)) tone = 'warning';
  else if (counts.done) tone = 'success';
  return { items, duration, tone };
}

function showDelaySummary(summary, tile) {
  if (!summary.items.length) return;
  const picker = openPickerElement();
  if (picker && window.matchMedia(MOBILE_LAYOUT_QUERY).matches) {
    delaySummary = summary;
    syncPickerDelaySummary(tile);
    return;
  }
  const toast = toastXkeen({
    id: 'mihomo-clash-delay-result',
    message: [...summary.items.map(item => item.label), summary.duration].join(' · '),
    kind: summary.tone,
    durationMs: summary.tone === 'success' ? 4000 : 5200,
  });
  if (toast?.dataset) {
    toast.dataset.mihomoDelayResult = '';
    animateMenuEnter(toast.querySelector('.toast-body'));
  }
}

async function runDelayQueue(items, source = {}) {
  if (!active || delayRun || stabilityRun || !items.length) return;
  stopSmartDelay();
  delaySummary = null;
  syncPickerDelaySummary();
  const queueItems = [...items];
  const identities = new Map();
  const results = new Map();
  for (const item of queueItems) {
    for (const target of item.targets || []) {
      const targets = identities.get(target.identity) || [];
      targets.push(target);
      identities.set(target.identity, uniqueTargets(targets));
      results.set(target.key, { state: 'pending' });
    }
  }
  delayRun = {
    preset: latencyPreset,
    controller: typeof AbortController === 'function' ? new AbortController() : null,
    results,
    identities,
    source,
    // A run over more than one node is a batch: it probes with the shorter
    // timeout so a large group finishes while the user is still looking at it.
    batch: identities.size > 1,
    total: identities.size,
    completed: 0,
    fallbacks: 0,
    startedAt: performance.now(),
    cancelled: false,
  };
  renderDelayNodes([...results.keys()]);
  syncDelayControls();
  const run = delayRun;
  let cursor = 0;
  const worker = async () => {
    while (delayRun === run && !run.cancelled && cursor < queueItems.length) {
      const item = queueItems[cursor++];
      await probeDelay(item);
      if (delayRun === run && !run.cancelled && cursor < queueItems.length) {
        await wait(DELAY_BATCH_CADENCE_MS);
      }
    }
  };
  const workers = Array.from({ length: Math.min(MAX_DELAY_CONCURRENCY, queueItems.length) }, worker);
  for (const workerPromise of workers) await workerPromise;
  if (delayRun !== run) return;
  for (const targets of delayRun.identities.values()) {
    for (const target of targets) {
      if (delayRun.results.get(target.key)?.state === 'pending') setTargetResult(target, { state: 'invalid' });
    }
  }
  syncDelayProgress();
  const finished = delayRun;
  delayRun = null;
  historyStore.flush();
  historyDialog?.dispatchEvent(new Event('probequeueend'));
  const pickerOpen = window.matchMedia(MOBILE_LAYOUT_QUERY).matches && !!openPickerElement();
  const summary = buildDelaySummary(finished);
  if (finished.source.type === 'node') summary.probe = finished.source;
  if (pickerOpen) {
    // Keep the mobile dialog in the top layer. Rebuilding it replays the
    // backdrop animation and resets the user's scroll position.
    renderDelayNodes([...finished.results.keys()]);
    syncDelayControls();
    pendingGroupsRefresh = true;
    showDelaySummary(summary, finished.source.tile);
  } else {
    render();
    syncDelayControls();
    showDelaySummary(summary);
  }
  // Reconcile Mihomo's alive/history snapshot after all explicit probes. This
  // read has no group-delay side effects and must not replace terminal results.
  if (!pickerOpen) await refreshMihomoClashGroups();
}

function cancelDelayQueue() {
  if (!delayRun) return;
  delayRun.cancelled = true;
  delayRun.controller?.abort();
  for (const [name, result] of delayRun.results) {
    if (result.state === 'pending') delayRun.results.set(name, { state: 'cancelled' });
  }
}

function visibleNodeQueue() {
  const visibleGroups = filteredGroups().filter((group) => (
    window.matchMedia(MOBILE_LAYOUT_QUERY).matches || !collapsedGroups.has(group.name) || filterText.trim()
  ));
  return nodeQueueFromGroups(visibleGroups);
}

function groupNodeQueue(name) {
  const group = groups().find((item) => item.name === name);
  return group ? nodeQueueFromGroups([group]) : [];
}

function bind() {
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';
  // The operator header keeps the toolbar outside the hideable runtime panel.
  const eventRoot = root.closest('#view-mihomo') || root;
  window.addEventListener('pagehide', historyStore.flush);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      historyStore.flush();
      if (stabilityRun) historyDialog?.close();
    }
  });
  let holdTimer;
  let holdOrigin;
  const clearHold = () => { clearTimeout(holdTimer); holdOrigin = null; };
  root.addEventListener('pointerdown', event => {
    clearHold();
    const owner = event.target.closest('[data-mihomo-delay-history]');
    if (!owner || event.pointerType === 'mouse') return;
    holdOrigin = event;
    holdTimer = setTimeout(() => {
      clearHold();
      if (owner.isConnected) openHistory(owner);
    }, 500);
  });
  root.addEventListener('pointermove', event => {
    if (holdOrigin && Math.hypot(event.clientX - holdOrigin.clientX, event.clientY - holdOrigin.clientY) > 8) clearHold();
  });
  for (const type of ['pointerup', 'pointercancel', 'pointerleave']) root.addEventListener(type, clearHold);
  root.addEventListener('contextmenu', event => {
    const owner = event.target.closest('[data-mihomo-delay-history]');
    if (!owner) return;
    event.preventDefault();
    clearHold();
    openHistory(owner);
  });
  const bindControls = (type, handler) => eventRoot.addEventListener(type, (event) => {
    if (root.contains(event.target) || event.target?.closest?.('.xk-mihomo-groups-toolbar')) handler(event);
  });
  root.addEventListener('pointerover', (event) => {
    if (event.pointerType && event.pointerType !== 'mouse') return;
    const owner = event.target?.closest?.('[data-mihomo-delay-history]');
    if (!owner || !root.contains(owner)) return;
    if (owner === delayHistoryOwner) {
      if (delayHistoryPopover && !delayHistoryPopover.hidden) window.clearTimeout(delayHistoryTimer);
      return;
    }
    scheduleDelayHistory(owner);
  });
  root.addEventListener('pointerout', (event) => {
    const owner = event.target?.closest?.('[data-mihomo-delay-history]');
    if (!owner || owner !== delayHistoryOwner) return;
    if (event.relatedTarget && owner.contains(event.relatedTarget)) return;
    deferHideDelayHistory();
  });
  root.addEventListener('focusin', (event) => {
    const owner = event.target?.closest?.('[data-mihomo-delay-history]');
    if (owner && root.contains(owner)) scheduleDelayHistory(owner, true);
  });
  root.addEventListener('focusout', (event) => {
    if (event.target?.closest?.('[data-mihomo-delay-history]') && !delayHistoryPopover?.matches(':hover')) hideDelayHistory();
  });
  window.addEventListener('scroll', event => {
    if (delayHistoryOwner && event.target !== delayHistoryPopover) hideDelayHistory();
  }, true);
  window.addEventListener('resize', hideDelayHistory, true);
  window.matchMedia(MOBILE_LAYOUT_QUERY).addEventListener('change', () => {
    if (pickerGroup) closePicker();
    else if (active) render();
  });
  root.addEventListener('cancel', (event) => {
    if (!event.target.matches('.xk-mihomo-picker-popover')) return;
    event.preventDefault();
    closePicker();
  }, true);
  bindControls('input', (event) => {
    if (event.target?.id === 'mihomo-clash-groups-filter') {
      filterText = String(event.target.value || '');
      pickerGroup = '';
      render();
      return;
    }
    if (event.target?.hasAttribute?.('data-mihomo-picker-search')) {
      const groupName = String(event.target.dataset.group || '');
      pickerQueries.set(groupName, String(event.target.value || ''));
      const group = groups().find((item) => item.name === groupName);
      const options = event.target.closest('.xk-mihomo-picker-popover')?.querySelector('.xk-mihomo-picker-options');
      if (group && options) options.innerHTML = renderPickerOptions(group);
    }
  });
  bindControls('change', (event) => {
    if (event.target?.id === 'mihomo-clash-groups-sort') {
      sortMode = String(event.target.value || 'config');
      persistMihomoViewSettings({ proxySortOrder: sortMode });
      render();
      return;
    }
    if (event.target?.id === 'mihomo-clash-latency-preset') {
      latencyPreset = ['google', 'cloudflare', 'yandex', 'all'].includes(String(event.target.value || ''))
        ? String(event.target.value)
        : 'auto';
      persistMihomoViewSettings({ latencyPreset });
      render();
      return;
    }
    if (event.target?.id !== 'mihomo-clash-show-hidden') return;
    showHidden = !!event.target.checked;
    if (showHidden) {
      for (const group of groups()) {
        if (group.hidden) collapsedGroups.add(group.name);
      }
      persistCollapsedGroups();
    }
    render();
  });
  bindControls('click', (event) => {
    if (historyDialog?.open) return;
    if (event.target.closest('#mihomo-clash-server-sets')) {
      showServerSets();
      return;
    }
    if (event.target.closest('[data-probe-details]') && delaySummary?.probe) {
      openHistory(delaySummary.probe);
      return;
    }
    const picker = event.target?.closest?.('.xk-mihomo-picker-popover');
    if (event.target?.closest?.('[data-mihomo-picker-close]') || (picker === event.target && picker?.matches(':modal'))) {
      closePicker();
      return;
    }
    const target = event.target?.closest?.('[data-mihomo-groups-retry], [data-mihomo-groups-collapse], .xk-mihomo-group-head, [data-mihomo-picker-toggle], [data-mihomo-group-select], [data-mihomo-group-unfix], [data-mihomo-smart-flush], [data-mihomo-node-delay], [data-mihomo-group-delay], [data-mihomo-delay-visible], #mihomo-clash-show-timeout-hidden');
    if (!target) {
      if (pickerGroup && !event.target?.closest?.('[data-mihomo-group-picker]')) {
        pickerGroup = '';
        render();
      }
      return;
    }
    hideDelayHistory();
    if (target.hasAttribute('data-mihomo-groups-retry')) {
      void refreshMihomoClashGroups();
      return;
    }
    if (target.hasAttribute('data-mihomo-groups-collapse')) {
      const visibleGroups = filteredGroups();
      const shouldExpand = target.dataset.mode === 'expand';
      for (const group of visibleGroups) {
        if (shouldExpand) collapsedGroups.delete(group.name);
        else collapsedGroups.add(group.name);
      }
      pickerGroup = '';
      persistCollapsedGroups();
      render();
    }
    if (target.classList.contains('xk-mihomo-group-head')) {
      if (event.target?.closest?.('button, input, select, a')) return;
      const name = String(target.dataset.group || '');
      if (window.matchMedia(MOBILE_LAYOUT_QUERY).matches) {
        togglePicker(name);
        return;
      }
      if (collapsedGroups.has(name)) collapsedGroups.delete(name);
      else collapsedGroups.add(name);
      pickerGroup = '';
      persistCollapsedGroups();
      render();
    }
    if (target.hasAttribute('data-mihomo-picker-toggle')) {
      const name = String(target.dataset.group || '');
      togglePicker(name);
    }
    if (target.hasAttribute('data-mihomo-group-select')) void selectProxy(target.dataset.group, target.dataset.node);
    if (target.hasAttribute('data-mihomo-group-unfix')) void unfixProxy(target.dataset.group);
    if (target.hasAttribute('data-mihomo-smart-flush')) void flushSmartWeights(target.dataset.group);
    if (target.id === 'mihomo-clash-show-timeout-hidden') { showTimeoutHidden = !showTimeoutHidden; render(); }
    if (target.hasAttribute('data-mihomo-node-delay')) {
      const provider = String(target.dataset.provider || '');
      const node = groups()
        .find((group) => group.name === String(target.dataset.group || ''))
        ?.nodes?.find((candidate) => candidate.name === String(target.dataset.node || '')
          && String(candidate.provider || '') === provider);
      if (!node) return;
      const item = nodeQueueFromGroups([{ name: target.dataset.group, nodes: [node] }])[0];
      void runDelayQueue([item], {
        type: 'node',
        group: target.dataset.group,
        tile: target.closest('.xk-mihomo-picker-option'),
        node: String(target.dataset.node || ''),
        provider,
      });
    }
    if (target.hasAttribute('data-mihomo-group-delay')) {
      const groupName = String(target.dataset.group || '');
      const useCoreBatch = latencyTestMode === 'core' && coreBatchApplies(groupName);
      const items = useCoreBatch
        ? coreGroupQueue(groupName)
        : groupNodeQueue(groupName);
      void runDelayQueue(items, {
        type: 'group',
        group: groupName,
        mode: useCoreBatch ? 'core' : 'safe',
      });
    }
    if (target.hasAttribute('data-mihomo-delay-visible')) void runDelayQueue(visibleNodeQueue(), { type: 'visible' });
  });
  root.addEventListener('keydown', (event) => {
    if (event.shiftKey && event.key === 'Enter' && event.target.matches('[data-mihomo-delay-history]')) {
      event.preventDefault();
      openHistory(event.target);
      return;
    }
    if (event.key === 'Escape' && pickerGroup) {
      event.preventDefault();
      closePicker();
      return;
    }
    if (!['Enter', ' '].includes(event.key)) return;
    const header = event.target?.closest?.('.xk-mihomo-group-head');
    if (!header || event.target !== header || !root.contains(header)) return;
    event.preventDefault();
    const name = String(header.dataset.group || '');
    if (window.matchMedia(MOBILE_LAYOUT_QUERY).matches) {
      togglePicker(name);
      return;
    }
    if (collapsedGroups.has(name)) collapsedGroups.delete(name);
    else collapsedGroups.add(name);
    if (pickerGroup === name) pickerGroup = '';
    persistCollapsedGroups();
    render();
    document.querySelector(`[data-group-name="${CSS.escape(name)}"] .xk-mihomo-group-head`)?.focus();
  });
}

export function initMihomoClashGroups() {
  if (root) return true;
  root = document.getElementById('mihomo-clash-groups');
  if (!root) return false;
  placeholders = [...root.querySelectorAll('.xk-mihomo-group-placeholder')];
  bindMihomoUiSettings();
  bind();
  render();
  return true;
}

export function activateMihomoClashGroups(nextCapabilities = {}, nextRuntimeMode = '', nextCoreVersion = '', initialGroups = null) {
  if (!initMihomoClashGroups()) return false;
  const wasActive = active;
  active = true;
  capabilities = nextCapabilities || {};
  runtimeMode = String(nextRuntimeMode || '').toLowerCase();
  if (nextCoreVersion !== smartWeightsCoreVersion) {
    smartWeightsCoreVersion = nextCoreVersion;
    abortLoad();
    clearSmartWeightsTimer();
    abortSmartWeights();
    stopSmartDelay();
    smartDelayAttempts.clear();
    smartWeightsUnsupported = false;
    smartWeightsRetryMs = SMART_WEIGHTS_REFRESH_MS;
    smartWeightsNextAttemptAt = 0;
    resetSmartWeights();
    payloadLoadedAt = 0;
  }
  // A brief return to the browser can reuse the snapshot, but must restart
  // the timers that were stopped while the view was hidden.
  if ((wasActive && request) || (payload && Date.now() - payloadLoadedAt < ACTIVATION_REFRESH_GUARD_MS)) {
    render();
    if (!wasActive) scheduleSmartWeightsRefresh();
    return true;
  }
  void refreshMihomoClashGroups(initialGroups);
  return true;
}

export function setMihomoClashGroupsRuntimeMode(nextRuntimeMode = '') {
  runtimeMode = String(nextRuntimeMode || '').toLowerCase();
  render();
  return runtimeMode;
}

export function deactivateMihomoClashGroups() {
  active = false;
  abortLoad();
  root?.setAttribute('aria-busy', 'false');
  cancelDelayQueue();
  delayRun = null;
  setsDialog?.close();
  historyDialog?.close();
  stopStability();
  historyStore.flush();
  clearDelayFreshnessTimer();
  clearSmartWeightsTimer();
  abortSmartWeights();
  stopSmartDelay();
  hideDelayHistory();
  pickerGroup = '';
  delaySummary = null;
  pendingGroupsRefresh = false;
  selection = null;
  render();
}

export function invalidateMihomoClashGroups() {
  stopSmartDelay();
  smartDelayAttempts.clear();
  payload = null;
}

export const mihomoClashGroupsApi = Object.freeze({
  init: initMihomoClashGroups,
  activate: activateMihomoClashGroups,
  deactivate: deactivateMihomoClashGroups,
  invalidate: invalidateMihomoClashGroups,
  refresh: refreshMihomoClashGroups,
  setRuntimeMode: setMihomoClashGroupsRuntimeMode,
});
