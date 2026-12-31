export const TARGETS = Object.freeze({ google: 'Google', cloudflare: 'Cloudflare', yandex: 'Яндекс' });
export const SERIES_SIZE = 10;
const KEY = 'xkeen:mihomo-clash-delay-history.v2';
const LIMIT = 10;

// Zero is a completed probe without a reply. Absence from a group response
// and an error talking to the API are separate outcomes.
export function probeSamples(response, result, preset) {
  const samples = {};
  for (const target of Object.keys(TARGETS)) {
    const values = response.probes?.[target];
    if (values === undefined) continue;
    const value = typeof values === 'object' ? values?.[result.name] : undefined;
    samples[target] = Number.isFinite(value) && value >= 0 ? value
      : values === 'timeout' ? 0 : values === 'error' ? 'error' : 'missing';
  }
  if (!Object.keys(samples).length) {
    const target = response.effective_preset || preset;
    // Older servers only supplied the minimum for "all".
    if (target !== 'all') samples[target === 'auto' ? 'google' : target] = result.delay_ms;
  }
  return samples;
}

export function partialLabel(preset, samples) {
  if (preset !== 'all' || !samples) return '';
  const values = Object.values(samples);
  const count = values.filter(value => value > 0).length;
  return values.length === 3 && count && count < 3 ? `${count}/3` : '';
}

export function summarizeSeries(samples) {
  const values = samples.filter(value => value > 0).sort((a, b) => a - b);
  const n = values.length;
  return {
    replies: n,
    median: n ? (values[Math.floor((n - 1) / 2)] + values[Math.floor(n / 2)]) / 2 : null,
    min: values[0],
    max: values[n - 1],
  };
}

export function createDelayHistory() {
  const records = new Map();
  let timer = null;
  let dirty = false;
  try {
    const stored = JSON.parse(window.sessionStorage.getItem(KEY) || '[]');
    for (const [id, entries] of stored) {
      if (typeof id !== 'string' || !Array.isArray(entries)) continue;
      const valid = entries.filter(row => row && ['google', 'cloudflare', 'yandex', 'auto', 'all'].includes(row.preset)
        && Number.isFinite(Date.parse(row.measuredAt)) && Number.isFinite(row.delay)
        && row.samples && typeof row.samples === 'object'
        && Object.entries(row.samples).every(([key, value]) => Object.hasOwn(TARGETS, key)
          && (Number.isFinite(value) || ['error', 'missing'].includes(value))));
      records.set(id, valid.slice(-LIMIT * 5));
    }
  } catch { /* Storage may be disabled. */ }

  function flush() {
    clearTimeout(timer);
    timer = null;
    if (!dirty) return;
    dirty = false;
    try {
      window.sessionStorage.setItem(KEY, JSON.stringify([...records]));
    } catch { /* Keep in-memory history even if browser quota is exhausted. */ }
  }

  function remember(id, preset, delay, samples) {
    const entries = records.get(id) || [];
    entries.push({ preset, delay, samples, measuredAt: new Date().toISOString() });
    // Preserve independent histories when the user changes test mode.
    if (entries.filter(row => row.preset === preset).length > LIMIT) {
      entries.splice(entries.findIndex(row => row.preset === preset), 1);
    }
    records.set(id, entries);
    dirty = true;
    if (timer === null) timer = setTimeout(flush, 1500);
  }

  function latest(id, preset) {
    return records.get(id)?.findLast(row => row.preset === preset);
  }

  function rows(id, target = '') {
    const entries = records.get(id) || [];
    if (!target) return entries.slice(-LIMIT);
    return entries.filter(row => Object.hasOwn(row.samples, target)).slice(-LIMIT);
  }
  return { latest, rows, flush, remember };
}
