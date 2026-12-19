import { MOBILE_LAYOUT_QUERY } from 'xk-core/js/ui/responsive.js';
import { iconHtml } from 'xk-core/js/ui/operator_icons.js';
import { countryFlag, nodeCountryCode } from 'xk-core/js/ui/country_flags.js';
import { confirmMihomoAction } from '../mihomo_runtime.js';
import { animateScreenEnter } from 'xk-core/js/pages/screen_motion.js';
import {
  clearMihomoClashTrafficHistory,
  fetchMihomoClashTrafficAnalytics,
  traceMihomoClashDomain,
} from './client.js';
import { aggregateMihomoTraffic, mihomoTrafficChartSvg } from './visuals.js';

let root = null;
let workspaceRoot = null;
let active = false;
let busy = false;
let trafficBusy = false;
let trafficClearing = false;
let lastResult = null;
let trafficPayload = null;
let currentView = 'traffic';
let trafficTimer = 0;
let trafficRequest = null;
let trafficFilters = { device: '', route: '' };
const trafficVisibleSeries = new Set(['mihomo', 'outside', 'download', 'upload']);
const TRAFFIC_SERIES_STORAGE_KEY = 'xkeen.mihomo.traffic.visible-series.v1';
let mobileTrafficMetric = 'mihomo';
let mobileTrafficSelection = null;
const TRAFFIC_SOURCE_NAMES = new Map([
  ['mihomo-internal', 'Служебный трафик Mihomo'],
  ['unknown', 'Трафик без адреса источника'],
]);

function trafficDeviceName(device) {
  return TRAFFIC_SOURCE_NAMES.get(device.ip) || device.name || device.ip || 'Устройство';
}

function trafficDeviceIp(device) {
  return TRAFFIC_SOURCE_NAMES.has(device.ip) ? '' : device.ip || '';
}
const TRAFFIC_SERIES = Object.freeze({
  mihomo: { field: 'mihomo_bytes', label: 'Через Mihomo', tone: 'mihomo' },
  outside: { field: 'outside_bytes', label: 'Оценочный остаток', tone: 'outside' },
  unmatched: { field: 'unmatched_mihomo_bytes', label: 'Mihomo без пары', tone: 'unmatched' },
  download: { field: 'download_bytes', label: 'Загрузка', tone: 'download' },
  upload: { field: 'upload_bytes', label: 'Отдача', tone: 'upload' },
});

function byId(id) { return document.getElementById(id); }

function restoreTrafficSeries() {
  try {
    const saved = JSON.parse(window.localStorage.getItem(TRAFFIC_SERIES_STORAGE_KEY));
    if (!Array.isArray(saved)) return;
    const keys = saved.filter(key => typeof key === 'string' && Object.hasOwn(TRAFFIC_SERIES, key));
    if (!keys.length) return;
    trafficVisibleSeries.clear();
    keys.forEach(key => trafficVisibleSeries.add(key));
  } catch (error) {}
}

function saveTrafficSeries() {
  try {
    window.localStorage.setItem(TRAFFIC_SERIES_STORAGE_KEY, JSON.stringify([...trafficVisibleSeries]));
  } catch (error) {}
}

function escapeHtml(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatBytes(value) {
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let amount = Math.max(0, Number(value) || 0);
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) { amount /= 1024; index += 1; }
  const digits = index === 0 || amount >= 100 ? 0 : amount >= 10 ? 1 : 2;
  return `${amount.toFixed(digits)} ${units[index]}`;
}

function setNotice(message, tone = 'neutral') {
  const notice = byId('mihomo-clash-diagnostics-notice');
  if (!notice) return;
  notice.textContent = String(message || '');
  notice.dataset.tone = tone;
}

function setTrafficNotice(message, tone = 'neutral') {
  const notice = byId('mihomo-clash-traffic-notice');
  if (!notice) return;
  notice.textContent = String(message || '');
  notice.dataset.tone = tone;
}

function setBusy(value) {
  busy = !!value;
  const button = byId('mihomo-clash-diagnostics-run');
  const input = byId('mihomo-clash-diagnostics-domain');
  if (button) {
    button.disabled = busy;
    button.setAttribute('aria-busy', busy ? 'true' : 'false');
    button.innerHTML = busy ? `${iconHtml('loading')}<span>Проверяем…</span>` : `${iconHtml('ping')}<span>Проверить маршрут</span>`;
  }
  if (input) input.disabled = busy;
}

function setTrafficBusy(value) {
  trafficBusy = !!value;
  const clear = byId('mihomo-clash-traffic-clear');
  if (clear) clear.disabled = trafficBusy || trafficClearing || trafficPayload?.demo === true;
  const button = byId('mihomo-clash-traffic-refresh');
  if (!button) return;
  button.disabled = trafficBusy || trafficClearing;
  button.setAttribute('aria-busy', trafficBusy ? 'true' : 'false');
  button.innerHTML = trafficBusy
    ? `${iconHtml('loading')}<span>Обновляем…</span>`
    : `${iconHtml('refresh')}<span>Обновить</span>`;
}

function summaryValue(value, fallback = '—') {
  return value === null || value === undefined || value === '' ? fallback : String(value);
}

function routeLabelHtml(value) {
  const label = summaryValue(value);
  const marker = /[\u{1F1E6}-\u{1F1FF}]{2}|\u{1F3F4}[\u{E0020}-\u{E007E}]+\u{E007F}/u.exec(label);
  if (!marker) return escapeHtml(label);

  const flag = countryFlag(nodeCountryCode(marker[0]));
  const before = label.slice(0, marker.index);
  const after = label.slice(marker.index + marker[0].length).trimStart();
  return escapeHtml(before) + flag.svg + escapeHtml(before.trim() || after ? after : flag.label);
}

function render(result) {
  const output = byId('mihomo-clash-diagnostics-result');
  if (!output) return;
  if (!result) {
    output.hidden = true;
    return;
  }
  output.hidden = false;
  const copy = byId('mihomo-clash-diagnostics-copy');
  if (copy) copy.disabled = false;
  const dns = result.dns || {};
  const rule = result.matched_rule || {};
  const route = result.route || {};
  const dnsValue = Array.isArray(dns.addresses) && dns.addresses.length
    ? dns.addresses.join(', ')
    : 'Ответов нет';
  const leafType = route.leaf_type ? ` · ${route.leaf_type}` : '';
  const cards = [
    ['DNS', dns.ok ? dnsValue : 'Не разрешён', dns.ok ? 'positive' : 'danger'],
    ['Правило', `${summaryValue(rule.type)}${rule.payload ? ` · ${summaryValue(rule.payload)}` : ''}`, rule.result === 'match' ? 'positive' : 'warning'],
    ['Направление', summaryValue(route.policy), route.policy && route.policy !== '—' ? 'positive' : 'warning', routeLabelHtml(route.policy)],
    ['Конечный узел', summaryValue(route.leaf) + leafType, route.leaf && route.leaf !== '—' ? 'positive' : 'neutral', routeLabelHtml(route.leaf) + escapeHtml(leafType)],
  ];
  const summary = byId('mihomo-clash-diagnostics-summary');
  if (summary) {
    summary.innerHTML = cards.map(([label, value, tone, html = escapeHtml(value)]) => (
      `<div class="xk-mihomo-diagnostic-stat" data-tone="${tone}"><span>${escapeHtml(label)}</span><strong title="${escapeHtml(value)}">${html}</strong></div>`
    )).join('');
  }
  const chain = byId('mihomo-clash-diagnostics-chain');
  if (chain) {
    chain.innerHTML = Array.isArray(route.chain) && route.chain.length ? route.chain.map(routeLabelHtml).join(' → ') : 'Маршрут не определён';
  }
  const steps = byId('mihomo-clash-diagnostics-steps');
  if (steps) {
    steps.innerHTML = (Array.isArray(result.steps) ? result.steps : []).map((step) => {
      const tone = step.result === 'match' ? 'positive' : step.result === 'unknown' ? 'warning' : 'neutral';
      return `<li class="xk-mihomo-diagnostic-step" data-tone="${tone}">
        <span class="xk-mihomo-diagnostic-step-marker">${step.result === 'match' ? '✓' : step.result === 'unknown' ? '?' : '·'}</span>
        <div><strong>${escapeHtml(step.type || 'Правило')}</strong><code>${escapeHtml(step.payload || '—')}</code><small>${escapeHtml(step.reason || '')}</small></div>
        <em>${routeLabelHtml(step.target)}</em>
      </li>`;
    }).join('') || '<li class="xk-mihomo-diagnostics-empty">Правила не получены.</li>';
  }
  const truncation = byId('mihomo-clash-diagnostics-truncated');
  if (truncation) truncation.hidden = result.truncated !== true;
}

function resultText(result) {
  const rule = result?.matched_rule || {};
  const route = result?.route || {};
  const dns = result?.dns || {};
  const lines = [
    'Xkeen UI · диагностика Mihomo',
    `Домен: ${result?.domain || '—'}`,
    `DNS: ${dns.ok ? (dns.addresses || []).join(', ') || 'успешно' : 'ошибка'}`,
    `Правило: ${rule.type || '—'}${rule.payload ? ` ${rule.payload}` : ''}`,
    `Направление: ${route.policy || '—'}`,
    `Цепочка: ${(route.chain || []).join(' → ') || '—'}`,
    `Конечный узел: ${route.leaf || '—'}${route.leaf_type ? ` (${route.leaf_type})` : ''}`,
    '',
    ...(result?.steps || []).map((step) => `[${step.result}] ${step.type} ${step.payload} → ${step.target}: ${step.reason}`),
  ];
  return lines.join('\n');
}

function routeKey(item) {
  return JSON.stringify([String(item?.route || ''), String(item?.node || '')]);
}

function deviceDownload(device) {
  const explicit = Number(device?.total_download);
  const observed = Math.max(0, Number(device?.mihomo_download) || 0) + Math.max(0, Number(device?.outside_download) || 0);
  return Math.max(Number.isFinite(explicit) ? explicit : 0, observed, 0);
}

function deviceUpload(device) {
  const explicit = Number(device?.total_upload);
  const observed = Math.max(0, Number(device?.mihomo_upload) || 0) + Math.max(0, Number(device?.outside_upload) || 0);
  return Math.max(Number.isFinite(explicit) ? explicit : 0, observed, 0);
}

function filteredTrafficView(payload = trafficPayload) {
  const sourceDevices = Array.isArray(payload?.devices) ? payload.devices : [];
  const sourceRoutes = Array.isArray(payload?.routes) ? payload.routes : [];
  const selectedRoute = trafficFilters.route;
  const devices = sourceDevices
    .filter((device) => !trafficFilters.device || String(device?.ip || '') === trafficFilters.device)
    .map((device) => {
      const routes = (Array.isArray(device?.routes) ? device.routes : [])
        .filter((route) => !selectedRoute || routeKey(route) === selectedRoute);
      if (!selectedRoute) return { ...device, routes };
      const download = routes.reduce((total, route) => total + (Number(route.download) || 0), 0);
      const upload = routes.reduce((total, route) => total + (Number(route.upload) || 0), 0);
      return {
        ...device,
        routes,
        mihomo_download: download,
        mihomo_upload: upload,
        mihomo_bytes: download + upload,
        outside_download: 0,
        outside_upload: 0,
        outside_bytes: 0,
        total_download: download,
        total_upload: upload,
        total_bytes: download + upload,
        unmatched_mihomo_bytes: 0,
      };
    })
    .filter((device) => !selectedRoute || device.routes.length > 0);
  const routes = sourceRoutes.map((route) => {
    if (selectedRoute && routeKey(route) !== selectedRoute) return null;
    const breakdown = (route.breakdown || [])
      .filter((row) => !trafficFilters.device || row.ip === trafficFilters.device);
    if (trafficFilters.device && !breakdown.length) return null;
    if (!trafficFilters.device) return { ...route };
    return {
      ...route,
      download: breakdown.reduce((total, row) => total + (Number(row.download) || 0), 0),
      upload: breakdown.reduce((total, row) => total + (Number(row.upload) || 0), 0),
      bytes: breakdown.reduce((total, row) => total + (Number(row.download) || 0) + (Number(row.upload) || 0), 0),
      device_count: 1,
      device_ips: [trafficFilters.device],
    };
  }).filter(Boolean);
  if (!trafficFilters.device && !trafficFilters.route) {
    return {
      summary: { ...(payload?.summary || {}) },
      devices,
      routes,
    };
  }
  const summary = {
    mihomo_bytes: devices.reduce((total, item) => total + (Number(item?.mihomo_bytes) || 0), 0),
    outside_bytes: devices.reduce((total, item) => total + (Number(item?.outside_bytes) || 0), 0),
    unmatched_mihomo_bytes: devices.reduce((total, item) => total + (Number(item?.unmatched_mihomo_bytes) || 0), 0),
    download_bytes: devices.reduce((total, item) => total + deviceDownload(item), 0),
    upload_bytes: devices.reduce((total, item) => total + deviceUpload(item), 0),
    device_count: devices.length,
    route_count: routes.length,
  };
  summary.total_bytes = summary.download_bytes + summary.upload_bytes;
  return { summary, devices, routes };
}

function renderTrafficSummary(summary = {}) {
  const target = byId('mihomo-clash-traffic-summary');
  if (!target) return;
  const cards = [
    ['Всего учтено', formatBytes(summary.total_bytes), 'neutral'],
    ['Загрузка ↓', formatBytes(summary.download_bytes), 'neutral'],
    ['Отдача ↑', formatBytes(summary.upload_bytes), 'neutral'],
    ['Через Mihomo', formatBytes(summary.mihomo_bytes), 'positive'],
    ['Оценочный остаток', formatBytes(summary.outside_bytes), summary.outside_bytes ? 'warning' : 'neutral'],
    ['Устройства / маршруты', `${summary.device_count || 0} / ${summary.route_count || 0}`, 'neutral'],
  ];
  target.innerHTML = cards.map(([label, value, tone]) => (
    `<div class="xk-mihomo-diagnostic-stat xkm-card" data-tone="${tone}"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`
  )).join('');
}

function renderTrafficChart(payload) {
  const target = byId('mihomo-clash-traffic-chart');
  if (!target) return;
  const mobile = window.matchMedia(MOBILE_LAYOUT_QUERY).matches;
  target.setAttribute('role', mobile ? 'group' : 'img');
  target.setAttribute('aria-label', mobile ? 'Столбчатый график общего трафика по интервалам' : 'График трафика по пятиминутным интервалам. Стрелки влево и вправо показывают значения точек');
  target.tabIndex = mobile ? -1 : 0;
  target.onkeydown = null;
  target.onblur = null;
  const rows = Array.isArray(payload?.series) ? payload.series : [];
  const points = rows.filter((item) => Number.isFinite(Number(item?.at))).sort((a, b) => Number(a.at) - Number(b.at));
  if (!points.some((item) => Number(item.total_bytes) > 0)) {
    target.classList.add('is-empty');
    target.innerHTML = '<div class="xk-mihomo-traffic-empty">Данных для графика пока нет.</div>';
    renderTrafficChartStats([], mobile ? [mobileTrafficMetric] : undefined);
    return;
  }
  target.classList.remove('is-empty');
  if (mobile) { renderMobileTrafficChart(target, points); return; }
  const visibleSeries = Object.keys(TRAFFIC_SERIES).filter((key) => trafficVisibleSeries.has(key));
  const width = Math.max(320, Math.round(target.clientWidth || 1000));
  const height = 234;
  const padding = { top: 20, right: 14, bottom: 28, left: 58 };
  const innerWidth = width - padding.left - padding.right;
  const innerHeight = height - padding.top - padding.bottom;
  const value = (point, field) => Math.max(0, Number(point?.[field]) || 0);
  const plottedValue = (key, point) => key === 'outside'
    ? value(point, 'outside_bytes') + (trafficVisibleSeries.has('mihomo') ? value(point, 'mihomo_bytes') : 0)
    : value(point, TRAFFIC_SERIES[key].field);
  const peak = points.reduce((max, point) => Math.max(max, ...visibleSeries.map((key) => plottedValue(key, point))), 0);
  const magnitude = 10 ** Math.floor(Math.log10(Math.max(peak * 1.08, 1)));
  const maxValue = [1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10]
    .map((step) => step * magnitude).find((step) => step >= peak * 1.08) || 10 * magnitude;
  const firstAt = Number(points[0].at);
  const lastAt = Number(points.at(-1).at);
  const x = (index) => padding.left + (firstAt === lastAt ? innerWidth / 2 : (Number(points[index].at) - firstAt) / (lastAt - firstAt) * innerWidth);
  const y = (amount) => padding.top + innerHeight - Math.max(0, Number(amount) || 0) / maxValue * innerHeight;
  const linePath = (key) => {
    const d = points.map((point, index) => `${index ? 'L' : 'M'} ${x(index).toFixed(1)} ${y(plottedValue(key, point)).toFixed(1)}`).join(' ');
    return points.length === 1 ? `${d} l .1 0` : d;
  };
  const areaPath = (lower, upper) => {
    const upperEdge = points.map((point, index) => `${index ? 'L' : 'M'} ${x(index).toFixed(1)} ${y(upper(point)).toFixed(1)}`).join(' ');
    const lowerEdge = points.map((point, index) => `L ${x(points.length - 1 - index).toFixed(1)} ${y(lower(points[points.length - 1 - index])).toFixed(1)}`).join(' ');
    return `${upperEdge} ${lowerEdge} Z`;
  };
  const tickCount = Math.min(7, Math.max(3, Math.floor(innerWidth / 170) + 1));
  const tickIndexes = Array.from(new Set(Array.from({ length: tickCount }, (_, index) => Math.round(index * (points.length - 1) / (tickCount - 1)))));
  target.innerHTML = `${mihomoTrafficChartSvg({
    width,
    height,
    yTicks: [0, .25, .5, .75, 1].map((ratio) => ({
      x1: padding.left,
      y1: y(maxValue * ratio),
      x2: width - padding.right,
      y2: y(maxValue * ratio),
      labelX: padding.left - 8,
      labelY: y(maxValue * ratio) + 4,
      label: formatBytes(maxValue * ratio),
    })),
    xTicks: tickIndexes.map((index) => ({
      x: x(index),
      labelY: height - 7,
      anchor: index === 0 ? 'start' : index === points.length - 1 ? 'end' : 'middle',
      label: formatChartTime(points[index].at, payload?.range_seconds),
    })),
    areas: [
      ...(trafficVisibleSeries.has('mihomo') ? [{
        key: 'mihomo', tone: 'mihomo',
        d: areaPath(() => 0, (point) => value(point, 'mihomo_bytes')),
      }] : []),
      ...(trafficVisibleSeries.has('outside') ? [{
        key: 'outside', tone: 'outside',
        d: areaPath(
          (point) => trafficVisibleSeries.has('mihomo') ? value(point, 'mihomo_bytes') : 0,
          (point) => plottedValue('outside', point),
        ),
      }] : []),
    ],
    paths: visibleSeries.map((key) => ({
      key,
      tone: TRAFFIC_SERIES[key].tone,
      d: linePath(key),
    })),
    guide: {
      x: x(0),
      y1: padding.top,
      y2: height - padding.bottom,
    },
    hitArea: {
      x: padding.left,
      y: padding.top,
      width: innerWidth,
      height: innerHeight,
    },
    axisLabel: 'Б за 5 мин',
  })}<div id="mihomo-clash-traffic-tooltip" class="xk-mihomo-traffic-tooltip" role="status" aria-live="polite" hidden></div>`;
  syncTrafficSeriesButtons();
  renderTrafficChartStats(points);
  const svg = target.querySelector('.xk-mihomo-traffic-svg');
  const hit = target.querySelector('[data-chart-hit]');
  const guide = target.querySelector('[data-chart-guide]');
  const tooltip = target.querySelector('#mihomo-clash-traffic-tooltip');
  let activeIndex = points.length - 1;
  const showPoint = (index, event) => {
    if (!hit || !tooltip || !guide) return;
    const svgRect = svg.getBoundingClientRect();
    const targetRect = target.getBoundingClientRect();
    activeIndex = index;
    const point = points[index];
    const pointX = x(index);
    guide.setAttribute('x1', String(pointX));
    guide.setAttribute('x2', String(pointX));
    guide.removeAttribute('hidden');
    target.querySelectorAll('[data-chart-marker]').forEach((marker) => {
      marker.setAttribute('cx', String(pointX));
      marker.setAttribute('cy', String(y(plottedValue(marker.dataset.chartMarker, point))));
      marker.removeAttribute('hidden');
    });
    tooltip.innerHTML = `<strong>${escapeHtml(formatChartDate(point.at))}</strong>${visibleSeries.map((key) => (
      `<div class="xk-mihomo-traffic-tooltip-row" data-series="${key}"><i></i><span>${escapeHtml(TRAFFIC_SERIES[key].label)}</span><b>${escapeHtml(formatBytes(point[TRAFFIC_SERIES[key].field]))}</b></div>`
    )).join('')}`;
    tooltip.hidden = false;
    const clientX = event?.clientX ?? svgRect.left + pointX / width * svgRect.width;
    const clientY = event?.clientY ?? svgRect.top + 30;
    const left = Math.max(6, Math.min(targetRect.width - tooltip.offsetWidth - 6, clientX - targetRect.left + 10));
    const top = Math.max(6, Math.min(targetRect.height - tooltip.offsetHeight - 6, clientY - targetRect.top - tooltip.offsetHeight - 8));
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
  };
  const hidePoint = () => {
    if (guide) guide.setAttribute('hidden', '');
    if (tooltip) tooltip.hidden = true;
    target.querySelectorAll('[data-chart-marker]').forEach((marker) => { marker.setAttribute('hidden', ''); });
  };
  hit?.addEventListener('pointermove', (event) => {
    const svgRect = svg.getBoundingClientRect();
    const svgX = (event.clientX - svgRect.left) / svgRect.width * width;
    const at = firstAt + Math.max(0, Math.min(1, (svgX - padding.left) / innerWidth)) * (lastAt - firstAt);
    let low = 0;
    let high = points.length - 1;
    while (low < high) {
      const middle = Math.floor((low + high) / 2);
      if (Number(points[middle].at) < at) low = middle + 1;
      else high = middle;
    }
    const index = low > 0 && at - Number(points[low - 1].at) < Number(points[low].at) - at ? low - 1 : low;
    showPoint(index, event);
  });
  hit?.addEventListener('pointerleave', hidePoint);
  target.onkeydown = (event) => {
    if (event.key === 'Escape') { hidePoint(); return; }
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = event.key === 'Home' ? 0 : event.key === 'End' ? points.length - 1
      : Math.max(0, Math.min(points.length - 1, activeIndex + (event.key === 'ArrowLeft' ? -1 : 1)));
    showPoint(index);
  };
  target.onblur = hidePoint;
}

function renderMobileTrafficChart(target, points) {
  const key = mobileTrafficMetric, series = TRAFFIC_SERIES[key], field = series.field;
  const buckets = aggregateMihomoTraffic(points, field);
  const timeSpan = buckets.at(-1).until - buckets[0].at;
  const peak = Math.max(0, ...buckets.map(bucket => bucket[field]));
  const focused = target.contains(document.activeElement) ? document.activeElement : null;
  const focusedStep = focused?.dataset.chartStep;
  let selected = mobileTrafficSelection == null ? buckets.length - 1
    : buckets.findIndex(bucket => bucket.at <= mobileTrafficSelection && bucket.until > mobileTrafficSelection);
  if (selected < 0) selected = buckets.length - 1;
  target.innerHTML = `<div class="xk-mihomo-mobile-chart-scale"><span>Общий трафик роутера</span><span>Макс. ${escapeHtml(formatBytes(peak))}</span></div>
    <div class="xk-mihomo-mobile-chart-reading"><button type="button" class="btn-secondary btn-icon" data-chart-step="-1" aria-label="Предыдущий интервал">${iconHtml('back')}</button><div data-chart-reading role="status" aria-live="polite"></div><button type="button" class="btn-secondary btn-icon" data-chart-step="1" aria-label="Следующий интервал">${iconHtml('forward')}</button></div>
    <div class="xk-mihomo-mobile-bars" data-series="${key}" role="slider" tabindex="0" aria-label="${escapeHtml(series.label)} по интервалам" aria-valuemin="1" aria-valuemax="${buckets.length}" style="--bar-count:${buckets.length}">
      ${buckets.map(bucket => `<span class="xk-mihomo-mobile-bar${bucket.samples ? '' : ' is-gap'}" data-bytes="${bucket[field]}" style="--bar-height:${bucket[field] ? Math.max(2, bucket[field] / peak * 100) : 0}%" aria-hidden="true"><i></i></span>`).join('')}
    </div><div class="xk-mihomo-mobile-chart-axis"><span>${escapeHtml(formatChartTime(buckets[0].at, timeSpan))}</span><span>${escapeHtml(formatChartTime(buckets[Math.floor(buckets.length / 2)].at, timeSpan))}</span><span>${escapeHtml(formatChartTime(buckets.at(-1).until, timeSpan))}</span></div>
    <p class="xk-mihomo-mobile-chart-note">Столбик — сумма за интервал. Нажмите, чтобы увидеть значение.${buckets.some(bucket => !bucket.samples) ? ' Штриховка — нет снимков.' : ''}</p>`;
  const track = target.querySelector('.xk-mihomo-mobile-bars');
  const show = index => {
    selected = Math.max(0, Math.min(buckets.length - 1, index));
    const bucket = buckets[selected];
    mobileTrafficSelection = selected === buckets.length - 1 ? null : bucket.at;
    const interval = `${formatChartDate(bucket.at)} — ${formatChartDate(bucket.until)}`;
    const amount = bucket.samples ? formatBytes(bucket[field]) : 'Нет снимков';
    track.setAttribute('aria-valuenow', String(selected + 1));
    track.setAttribute('aria-valuetext', `${interval}: ${amount}`);
    track.querySelectorAll('.xk-mihomo-mobile-bar').forEach((bar, i) => bar.classList.toggle('is-selected', i === selected));
    target.querySelector('[data-chart-reading]').innerHTML = `<strong>${escapeHtml(amount)}</strong><span>${escapeHtml(interval)}</span>`;
    target.querySelector('[data-chart-step="-1"]').disabled = selected === 0;
    target.querySelector('[data-chart-step="1"]').disabled = selected === buckets.length - 1;
  };
  track.addEventListener('click', event => {
    const box = track.getBoundingClientRect();
    show(Math.floor((event.clientX - box.left) / box.width * buckets.length));
  });
  track.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    show(event.key === 'Home' ? 0 : event.key === 'End' ? buckets.length - 1 : selected + (event.key === 'ArrowLeft' ? -1 : 1));
  });
  target.querySelectorAll('[data-chart-step]').forEach(button => button.addEventListener('click', () => show(selected + Number(button.dataset.chartStep))));
  show(selected);
  if (focused) {
    const button = focusedStep ? target.querySelector(`[data-chart-step="${focusedStep}"]`) : null;
    (button && !button.disabled ? button : track).focus({ preventScroll: true });
  }
  renderTrafficChartStats(buckets.filter(bucket => bucket.samples), [key]);
}

function formatChartTime(value, rangeSeconds = 0) {
  const date = new Date(Number(value || 0) * 1000);
  if (Number(rangeSeconds) > 48 * 3600) {
    return date.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit' });
  }
  return date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
}

function formatChartDate(value) {
  return new Date(Number(value || 0) * 1000).toLocaleString('ru-RU', {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

function syncTrafficSeriesButtons() {
  document.querySelectorAll('[data-mihomo-traffic-series]').forEach((button) => {
    const key = button.dataset.mihomoTrafficSeries;
    const active = trafficVisibleSeries.has(key);
    button.setAttribute('aria-pressed', active ? 'true' : 'false');
    button.classList.toggle('is-active', active);
  });
}

function renderTrafficChartStats(points, visibleSeries = Object.keys(TRAFFIC_SERIES).filter((key) => trafficVisibleSeries.has(key))) {
  const target = byId('mihomo-clash-traffic-chart-stats');
  if (!target) return;
  target.innerHTML = visibleSeries.map((key) => {
    const field = TRAFFIC_SERIES[key].field;
    const values = points.map((point) => Number(point[field]) || 0);
    const min = values.length ? Math.min(...values) : 0;
    const max = values.length ? Math.max(...values) : 0;
    const avg = values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : 0;
    const current = values.at(-1) || 0;
    return `<div class="xk-mihomo-traffic-chart-stat" data-series="${key}">
      <header><i></i><span>${escapeHtml(TRAFFIC_SERIES[key].label)}</span></header>
      <dl><div><dt>Мин</dt><dd>${escapeHtml(formatBytes(min))}</dd></div><div><dt>Сред.</dt><dd>${escapeHtml(formatBytes(avg))}</dd></div><div><dt>Макс</dt><dd>${escapeHtml(formatBytes(max))}</dd></div><div><dt>${window.matchMedia(MOBILE_LAYOUT_QUERY).matches ? 'Последний' : 'Сейчас'}</dt><dd>${escapeHtml(formatBytes(current))}</dd></div></dl>
    </div>`;
  }).join('');
}

function routeBar(route, total) {
  const bytes = (Number(route?.download) || 0) + (Number(route?.upload) || 0);
  const width = total > 0 ? Math.max(2, Math.min(100, bytes * 100 / total)) : 0;
  return `<div class="xk-mihomo-device-route">
    <div><strong>${routeLabelHtml(route?.route)}</strong><span>${routeLabelHtml(route?.node)}</span><em>${escapeHtml(`${formatBytes(route?.download)} ↓ · ${formatBytes(route?.upload)} ↑`)}</em></div>
    <i><b style="width:${width.toFixed(1)}%"></b></i>
  </div>`;
}

function renderTrafficDevices(devices = []) {
  const target = byId('mihomo-clash-traffic-devices');
  if (!target) return;
  const mobile = window.matchMedia(MOBILE_LAYOUT_QUERY).matches;
  const expanded = new Set(mobile && target.dataset.mobile === 'true'
    ? [...target.querySelectorAll('.xk-mihomo-device-route-details[open]')].map(details => details.closest('[data-traffic-device]').dataset.trafficDevice)
    : []);
  target.dataset.mobile = String(mobile);
  target.innerHTML = devices.slice(0, 24).map((device) => {
    const total = Number(device.total_bytes) || 0;
    const mihomo = Number(device.mihomo_bytes) || 0;
    const outside = Number(device.outside_bytes) || 0;
    const routes = Array.isArray(device.routes) ? device.routes : [];
    const source = trafficDeviceIp(device) || (device.ip === 'mihomo-internal'
      ? 'Внутренние соединения ядра' : 'IP источника не передан Mihomo');
    return `<article class="xk-mihomo-traffic-device" data-traffic-device="${escapeHtml(device.ip || '')}">
      <header><div><strong>${escapeHtml(trafficDeviceName(device))}</strong><span>${escapeHtml(source)}</span></div><em>${escapeHtml(formatBytes(total))}</em></header>
      <div class="xk-mihomo-device-split" role="img" aria-label="${escapeHtml(`Через Mihomo ${formatBytes(mihomo)}, вне Mihomo ${formatBytes(outside)}`)}"><i class="is-mihomo" style="width:${total ? mihomo * 100 / total : 0}%"></i><i class="is-outside" style="width:${total ? outside * 100 / total : 0}%"></i></div>
      <div class="xk-mihomo-device-meta"><span>↓ <strong>${escapeHtml(formatBytes(deviceDownload(device)))}</strong></span><span>↑ <strong>${escapeHtml(formatBytes(deviceUpload(device)))}</strong></span><span>Через Mihomo <strong>${escapeHtml(formatBytes(mihomo))}</strong></span><span>Оценочный остаток <strong>${escapeHtml(formatBytes(outside))}</strong></span></div>
      ${routes.length
    ? `<details class="xk-mihomo-device-route-details" ${!mobile || expanded.has(String(device.ip || '')) ? 'open' : ''}><summary>Маршруты · ${routes.length}${iconHtml('chevron-down')}</summary><div class="xk-mihomo-device-routes">${routes.map((route) => routeBar(route, Math.max(mihomo, 1))).join('')}</div></details>`
    : '<small class="xk-mihomo-device-no-routes">Маршруты ещё не накоплены</small>'}
    </article>`;
  }).join('') || '<div class="xk-mihomo-traffic-empty">Устройства появятся после накопления трафика.</div>';
}

function renderTrafficTables({ routes = [] } = {}) {
  const routeBody = byId('mihomo-clash-traffic-routes');
  if (routeBody) {
    routeBody.innerHTML = routes.slice(0, 24).map((item) => `<tr><td data-label="Маршрут">${routeLabelHtml(item.route)}</td><td data-label="Узел">${routeLabelHtml(item.node)}</td><td data-label="Устройств">${Number(item.device_count) || 0}</td><td data-label="↓">${escapeHtml(formatBytes(item.download))}</td><td data-label="↑">${escapeHtml(formatBytes(item.upload))}</td></tr>`).join('') || '<tr class="xk-mihomo-traffic-empty-row"><td colspan="5">Данных по фильтру нет.</td></tr>';
  }
}

function stateCopy(value) {
  return {
    healthy: 'Данные актуальны',
    partial: 'Частичное покрытие',
    degraded: 'Есть ошибки',
    warming_up: 'Накопление данных',
    demo: 'Демо-данные',
    live: 'Доступен',
    stale: 'Устарел',
    error: 'Ошибка',
    unavailable: 'Недоступен',
    waiting: 'Ожидание',
  }[String(value || '')] || 'Неизвестно';
}

function stateTone(value) {
  if (['healthy', 'live'].includes(value)) return 'positive';
  if (['degraded', 'error'].includes(value)) return 'danger';
  if (['partial', 'stale', 'unavailable', 'warming_up', 'demo'].includes(value)) return 'warning';
  return 'neutral';
}

function formatAge(value) {
  const seconds = Number(value);
  if (!Number.isFinite(seconds)) return '—';
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))} с`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} мин`;
  return `${(seconds / 3600).toFixed(1)} ч`;
}

function renderTrafficQuality(payload) {
  const quality = payload?.quality || {};
  const connections = quality.connections || {};
  const clients = quality.clients || {};
  const storage = quality.storage || {};
  const coverage = payload?.coverage || {};
  const summary = payload?.summary || {};
  const mihomoBytes = Number(summary.mihomo_bytes) || Number(quality.confirmed_bytes) || 0;
  const unmatchedBytes = Number(coverage.unmatched_mihomo_bytes) || Number(summary.unmatched_mihomo_bytes) || 0;
  const matchedBytes = Number(coverage.matched_mihomo_bytes);
  const matchedValue = Number.isFinite(matchedBytes) ? matchedBytes : Math.max(0, mihomoBytes - unmatchedBytes);
  const unmatchedDevices = Number(coverage.unmatched_device_count) || 0;
  const state = byId('mihomo-clash-traffic-quality-state');
  if (state) {
    state.textContent = stateCopy(quality.state || payload?.collection?.state);
    state.dataset.tone = stateTone(quality.state || payload?.collection?.state);
  }
  const cards = [
    ['Классифицировано', quality.classification_percent == null ? '—' : `${quality.classification_percent}%`, quality.classification_percent >= 80 ? 'positive' : 'warning'],
    ['Mihomo API', `${stateCopy(connections.state)} · ${connections.errors || 0} ошибок`, stateTone(connections.state)],
    ['Keenetic', `${stateCopy(clients.state)} · ${clients.errors || 0} ошибок`, stateTone(clients.state)],
    ['Сопоставлено', `${formatBytes(matchedValue)} / ${formatBytes(mihomoBytes)}`, unmatchedBytes ? 'warning' : 'positive'],
    ['Без пары', unmatchedBytes ? `${formatBytes(unmatchedBytes)} · ${unmatchedDevices} устройств` : 'Нет', unmatchedBytes ? 'warning' : 'positive'],
    ['Снимки источников', `Mihomo ${formatAge(coverage.source_age_seconds?.mihomo)} · Keenetic ${formatAge(coverage.source_age_seconds?.keenetic)}`, 'neutral'],
    ['Локальная база', formatBytes(storage.database_size_bytes), 'neutral'],
  ];
  if (storage.last_error) cards.push(['Запись истории', storage.last_error, 'warning']);
  if (storage.dropped_pending_rows) cards.push(['Пропущено при сбое записи', `${storage.dropped_pending_rows} записей`, 'warning']);
  const target = byId('mihomo-clash-traffic-quality');
  if (target) {
    target.innerHTML = cards.map(([label, value, tone]) => `<div class="xk-mihomo-traffic-quality-item" data-tone="${tone}"><span>${escapeHtml(label)}</span><strong title="${escapeHtml(value)}">${escapeHtml(value)}</strong></div>`).join('');
  }
  const note = byId('mihomo-clash-traffic-quality-note');
  if (note) {
    const truncated = Number(connections.truncated_samples) || 0;
    note.textContent = payload?.demo === true
      ? 'Синтетические данные предназначены только для проверки интерфейса и алгоритмов.'
      : `История хранится до 30 дней. Статистика VPN является наблюдаемой нижней границей: короткие соединения между снимками могут быть пропущены.${unmatchedBytes ? ` Не сопоставлено с Keenetic: ${formatBytes(unmatchedBytes)} (${unmatchedDevices} устройств).` : ''}${truncated ? ` Снимков с усечённым списком: ${truncated}.` : ''}`;
  }
}

function syncTrafficFilters(payload) {
  const devices = Array.isArray(payload?.devices) ? payload.devices : [];
  const routes = Array.isArray(payload?.routes) ? payload.routes : [];
  const deviceSelect = byId('mihomo-clash-traffic-device');
  if (deviceSelect) {
    const selected = trafficFilters.device;
    deviceSelect.replaceChildren(new Option('Все устройства', ''));
    devices.forEach((device) => {
      const address = trafficDeviceIp(device);
      deviceSelect.add(new Option(`${trafficDeviceName(device)}${address ? ` · ${address}` : ''}`, device.ip));
    });
    trafficFilters.device = devices.some((device) => device.ip === selected) ? selected : '';
    deviceSelect.value = trafficFilters.device;
  }
  const routeSelect = byId('mihomo-clash-traffic-route');
  if (routeSelect) {
    const selected = trafficFilters.route;
    routeSelect.replaceChildren(new Option('Все маршруты', ''));
    routes.forEach((route) => routeSelect.add(new Option(`${route.route || '—'} → ${route.node || '—'}`, routeKey(route))));
    trafficFilters.route = routes.some((route) => routeKey(route) === selected) ? selected : '';
    routeSelect.value = trafficFilters.route;
  }
}

function renderFilteredTraffic() {
  if (!trafficPayload) return;
  const view = filteredTrafficView(trafficPayload);
  renderTrafficSummary(view.summary);
  renderTrafficDevices(view.devices);
  renderTrafficTables(view);
}

function renderTraffic(payload) {
  trafficPayload = payload;
  const content = byId('mihomo-clash-traffic-content');
  if (content) content.hidden = false;
  syncTrafficFilters(payload);
  renderFilteredTraffic();
  renderTrafficChart(payload);
  renderTrafficQuality(payload);
  const coverage = byId('mihomo-clash-traffic-coverage');
  if (coverage) {
    coverage.textContent = payload?.coverage?.keenetic_client_counters
      ? `${payload?.coverage?.unmatched_mihomo_bytes ? 'Есть Mihomo без пары · ' : ''}Mihomo + общие счётчики Keenetic · выборочное наблюдение`
      : 'Только трафик через Mihomo · выборочное наблюдение';
  }
}

function downloadTrafficFile(contents, filename, type) {
  const blob = new Blob([contents], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.hidden = true;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

function csvCell(value) {
  const text = String(value ?? '');
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function exportTraffic(format) {
  if (!trafficPayload) return false;
  const view = filteredTrafficView(trafficPayload);
  const date = new Date().toISOString().slice(0, 10);
  if (format === 'json') {
    const payload = {
      schema_version: 1,
      exported_at: new Date().toISOString(),
      range_seconds: trafficPayload.range_seconds,
      filters: { ...trafficFilters },
      summary: view.summary,
      quality: trafficPayload.quality || {},
      devices: view.devices,
      routes: view.routes,
    };
    downloadTrafficFile(
      `${JSON.stringify(payload, null, 2)}\n`,
      `xkeen-mihomo-traffic-${date}.json`,
      'application/json;charset=utf-8',
    );
    setTrafficNotice('JSON с текущими фильтрами подготовлен.', 'positive');
    return true;
  }
  const rows = [[
    'kind', 'device', 'ip', 'route', 'node',
    'download_bytes', 'upload_bytes', 'outside_bytes',
  ]];
  view.devices.forEach((device) => {
    (device.routes || []).forEach((route) => rows.push([
      'route', trafficDeviceName(device), trafficDeviceIp(device), route.route, route.node,
      Number(route.download) || 0, Number(route.upload) || 0, 0,
    ]));
    if (Number(device.outside_bytes) > 0) {
      rows.push([
        'outside_estimated', trafficDeviceName(device), trafficDeviceIp(device), '', '',
        Number(device.outside_download) || 0,
        Number(device.outside_upload) || 0,
        Number(device.outside_bytes) || 0,
      ]);
    }
  });
  downloadTrafficFile(
    `\uFEFF${rows.map((row) => row.map(csvCell).join(',')).join('\r\n')}\r\n`,
    `xkeen-mihomo-traffic-${date}.csv`,
    'text/csv;charset=utf-8',
  );
  setTrafficNotice('CSV с текущими фильтрами подготовлен.', 'positive');
  return true;
}

function resetTrafficFilters() {
  trafficFilters = { device: '', route: '' };
  syncTrafficFilters(trafficPayload);
  renderFilteredTraffic();
  setTrafficNotice('Фильтры сброшены. Показаны все устройства и маршруты.', 'positive');
}

async function refreshTraffic({ quiet = false } = {}) {
  if (trafficBusy || trafficClearing || !active || currentView !== 'traffic') return false;
  setTrafficBusy(true);
  if (!quiet) setTrafficNotice('Читаем локальную историю трафика…', 'neutral');
  const controller = new AbortController();
  trafficRequest = controller;
  try {
    const range = byId('mihomo-clash-traffic-range')?.value || '24h';
    const payload = await fetchMihomoClashTrafficAnalytics(range, { signal: controller.signal });
    if (!active || currentView !== 'traffic' || trafficRequest !== controller) return false;
    renderTraffic(payload);
    const last = payload?.collection?.last_sample_at;
    const error = payload?.collection?.last_error;
    const qualityState = payload?.quality?.state;
    setTrafficNotice(
      payload?.demo === true
        ? 'Демо-режим: показаны синтетические устройства и VPN; реальные данные роутера не используются.'
        : error
        ? `Последний сбор завершился ошибкой: ${error}. Показана накопленная история.`
        : qualityState === 'partial'
        ? 'Трафик Mihomo собирается, но общие счётчики Keenetic недоступны: объём вне Mihomo пока не определяется.'
        : qualityState === 'warming_up'
        ? 'Сборщик запущен и накапливает первые контрольные снимки.'
        : `Сбор активен${last ? ` · последний снимок ${new Date(last * 1000).toLocaleTimeString('ru-RU')}` : ''}.`,
      payload?.demo === true || error || ['partial', 'warming_up'].includes(qualityState) ? 'warning' : 'positive',
    );
    return true;
  } catch (error) {
    if (error?.name !== 'AbortError') setTrafficNotice(error?.message || 'Статистика трафика недоступна.', 'danger');
    return false;
  } finally {
    if (trafficRequest === controller) trafficRequest = null;
    setTrafficBusy(false);
  }
}

async function clearTrafficHistory() {
  if (trafficBusy || trafficClearing || trafficPayload?.demo === true) return false;
  trafficClearing = true;
  setTrafficBusy(trafficBusy);
  const button = byId('mihomo-clash-traffic-clear');
  try {
    const accepted = await confirmMihomoAction({
      title: 'Очистить историю трафика?',
      message: 'Вся локальная статистика по устройствам, маршрутам и ресурсам будет удалена без возможности восстановления. Сбор статистики начнётся заново.',
      okText: 'Очистить историю',
      cancelText: 'Отмена',
      danger: true,
    });
    if (!accepted || !active || currentView !== 'traffic') return false;
    if (button) {
      button.setAttribute('aria-busy', 'true');
      button.innerHTML = `${iconHtml('loading')}<span>Очищаем…</span>`;
    }
    setTrafficNotice('Очищаем локальную историю трафика и освобождаем место…');
    const result = await clearMihomoClashTrafficHistory();
    trafficPayload = null;
    trafficFilters = { device: '', route: '' };
    mobileTrafficSelection = null;
    const content = byId('mihomo-clash-traffic-content');
    if (content) content.hidden = true;
    trafficClearing = false;
    const refreshed = await refreshTraffic();
    setTrafficNotice(
      !refreshed
        ? 'История очищена, но статистику пока не удалось обновить. Нажмите «Обновить».'
        : result?.compacted === false
        ? 'История очищена, но сжать файл базы пока не удалось. Повторите очистку позже.'
        : 'История очищена, место освобождено. Сбор статистики начат заново. Пустая база занимает небольшой служебный объём.',
      !refreshed || result?.compacted === false ? 'warning' : 'positive',
    );
    return true;
  } catch (error) {
    setTrafficNotice(error?.message || 'Не удалось очистить историю трафика.', 'danger');
    return false;
  } finally {
    trafficClearing = false;
    if (button) {
      button.setAttribute('aria-busy', 'false');
      button.innerHTML = `${iconHtml('trash')}<span>Очистить историю</span>`;
    }
    setTrafficBusy(trafficBusy);
  }
}

function scheduleTraffic() {
  if (trafficTimer) window.clearInterval(trafficTimer);
  trafficTimer = 0;
  if (!active || currentView !== 'traffic') return;
  trafficTimer = window.setInterval(() => void refreshTraffic({ quiet: true }), 30000);
}

function switchView(view) {
  const previous = currentView;
  currentView = view === 'trace' ? 'trace' : 'traffic';
  workspaceRoot?.querySelectorAll('[data-mihomo-diagnostics-view]').forEach((button) => {
    const selected = button.dataset.mihomoDiagnosticsView === currentView;
    button.classList.toggle('is-active', selected);
    button.setAttribute('aria-selected', selected ? 'true' : 'false');
    button.tabIndex = selected ? 0 : -1;
  });
  root?.querySelectorAll('[data-mihomo-diagnostics-panel]').forEach((panel) => {
    panel.hidden = panel.dataset.mihomoDiagnosticsPanel !== currentView;
    if (!panel.hidden && previous !== currentView) animateScreenEnter(panel);
  });
  if (currentView === 'traffic') {
    void refreshTraffic();
    scheduleTraffic();
  } else {
    if (trafficTimer) window.clearInterval(trafficTimer);
    trafficTimer = 0;
    trafficRequest?.abort();
    trafficRequest = null;
  }
}

async function run() {
  if (busy) return;
  const input = byId('mihomo-clash-diagnostics-domain');
  const domain = String(input?.value || '').trim();
  if (!domain) {
    setNotice('Введите домен, например github.com.', 'warning');
    input?.focus();
    return;
  }
  setBusy(true);
  setNotice('Запрашиваем DNS, правила и текущую цепочку прокси…', 'neutral');
  try {
    lastResult = await traceMihomoClashDomain(domain);
    render(lastResult);
    const unknown = lastResult?.matched_rule?.result === 'unknown';
    const dnsUnavailable = lastResult?.dns?.ok === false;
    setNotice(
      dnsUnavailable
        ? 'Mihomo не вернул IP-адреса. Результат ограничен правилами, которые можно проверить без DNS.'
        : unknown
        ? 'Маршрут получен частично: это правило нельзя вычислить только по домену.'
        : 'Трассировка завершена. Уже открытые соединения не изменялись.',
      dnsUnavailable || unknown ? 'warning' : 'positive',
    );
  } catch (error) {
    lastResult = null;
    render(null);
    const copy = byId('mihomo-clash-diagnostics-copy');
    if (copy) copy.disabled = true;
    setNotice(error?.message || 'Не удалось построить трассировку маршрута.', 'danger');
  } finally {
    setBusy(false);
  }
}

async function copyReport() {
  if (!lastResult) return;
  try {
    await navigator.clipboard.writeText(resultText(lastResult));
    setNotice('Диагностический отчёт скопирован в буфер обмена.', 'positive');
  } catch (error) {
    setNotice('Браузер не разрешил копирование отчёта.', 'warning');
  }
}

export function initMihomoClashDiagnostics() {
  if (root) return true;
  root = byId('mihomo-clash-diagnostics');
  workspaceRoot = byId('view-mihomo') || root;
  if (!root) return false;
  restoreTrafficSeries();
  const mobile = window.matchMedia(MOBILE_LAYOUT_QUERY);
  const syncMobile = () => {
    for (const id of ['mihomo-clash-traffic-quality-details', 'mihomo-clash-traffic-filter-details']) {
      const details = byId(id);
      if (details) details.open = !mobile.matches;
    }
    renderFilteredTraffic();
    if (trafficPayload) renderTrafficChart(trafficPayload);
  };
  mobile.addEventListener('change', syncMobile);
  syncMobile();
  let chartWidth = 0;
  const chart = byId('mihomo-clash-traffic-chart');
  if (chart) new ResizeObserver(() => {
    const width = Math.round(chart.clientWidth);
    if (width === chartWidth || !width) return;
    chartWidth = width;
    if (active && currentView === 'traffic' && trafficPayload) renderTrafficChart(trafficPayload);
  }).observe(chart);
  byId('mihomo-clash-diagnostics-tabs')?.addEventListener('click', (event) => {
    const view = event.target.closest('[data-mihomo-diagnostics-view]')?.dataset.mihomoDiagnosticsView;
    if (view) switchView(view);
  });
  root.addEventListener('click', (event) => {
    const seriesButton = event.target.closest('[data-mihomo-traffic-series]');
    if (seriesButton) {
      const key = seriesButton.dataset.mihomoTrafficSeries;
      if (key && trafficVisibleSeries.has(key) && trafficVisibleSeries.size === 1) return;
      if (key) {
        if (trafficVisibleSeries.has(key)) trafficVisibleSeries.delete(key);
        else trafficVisibleSeries.add(key);
        saveTrafficSeries();
        renderTrafficChart(trafficPayload);
      }
    }
    if (event.target.closest('#mihomo-clash-diagnostics-run')) void run();
    if (event.target.closest('#mihomo-clash-diagnostics-copy')) void copyReport();
    if (event.target.closest('#mihomo-clash-traffic-refresh')) void refreshTraffic();
    if (event.target.closest('#mihomo-clash-traffic-clear')) void clearTrafficHistory();
    if (event.target.closest('#mihomo-clash-traffic-filters-reset')) resetTrafficFilters();
    if (event.target.closest('#mihomo-clash-traffic-export-csv')) exportTraffic('csv');
    if (event.target.closest('#mihomo-clash-traffic-export-json')) exportTraffic('json');
  });
  root.addEventListener('change', (event) => {
    if (event.target?.id === 'mihomo-clash-traffic-mobile-metric' && Object.hasOwn(TRAFFIC_SERIES, event.target.value)) {
      mobileTrafficMetric = event.target.value;
      mobileTrafficSelection = null;
      if (trafficPayload) renderTrafficChart(trafficPayload);
    }
    if (event.target?.id === 'mihomo-clash-traffic-range') void refreshTraffic();
    if (event.target?.id === 'mihomo-clash-traffic-device') {
      trafficFilters.device = event.target.value || '';
      renderFilteredTraffic();
    }
    if (event.target?.id === 'mihomo-clash-traffic-route') {
      trafficFilters.route = event.target.value || '';
      renderFilteredTraffic();
    }
  });
  byId('mihomo-clash-diagnostics-domain')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') void run();
  });
  return true;
}

export function activateMihomoClashDiagnostics() {
  if (!initMihomoClashDiagnostics()) return false;
  active = true;
  switchView(currentView);
  return true;
}

export function deactivateMihomoClashDiagnostics() {
  active = false;
  if (trafficTimer) window.clearInterval(trafficTimer);
  trafficTimer = 0;
  trafficRequest?.abort();
  trafficRequest = null;
  if (!busy) setNotice('Диагностика запускается только вручную и ничего не изменяет.', 'neutral');
  return true;
}
