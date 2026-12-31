// Provider timestamps are the sample clock. Reopening the panel is not a measurement.
const KEY = 'xkeen:mihomo-quota.v1';
const HOUR = 3600000;
const DAY = 24 * HOUR;
const WINDOW = 7 * DAY;
const FRESH = 2 * DAY;
const INTERVAL = 6 * HOUR;

export function freshProviderTime(time, now = Date.now()) {
  return Number.isFinite(time) && time > 0 && time <= now + 5 * 60000 && now - time <= FRESH;
}

export function observeQuota(previous, subscription, time, now = Date.now()) {
  const { used, total, expires_at: expiry = 0 } = subscription || {};
  if (!(total > 0) || !Number.isFinite(used) || used < 0 || subscription.usage_known === false
      || (expiry > 0 && expiry * 1000 <= now)) return null;
  if (!freshProviderTime(time, now)) return null;
  const samePlan = previous?.total === total && previous.expiry === expiry;
  const samples = samePlan && Array.isArray(previous.samples)
    ? previous.samples.filter(row => Number.isFinite(row?.time) && Number.isFinite(row.used)
      && row.used >= 0 && now - row.time <= WINDOW && row.time <= now + 5 * 60000) : [];
  const last = samples.at(-1);
  if (last && (time < last.time || (time === last.time && last.used === used))) {
    return samples.length === previous.samples.length ? previous : { total, expiry, samples };
  }
  if (last && (used < last.used || time - last.time > FRESH)) samples.length = 0;
  // Bound storage even with providers that refresh every few minutes.
  if (samples.length && (time === last.time || (samples.length > 1
      && Math.floor(time / INTERVAL) === Math.floor(last.time / INTERVAL)))) samples.pop();
  samples.push({ time, used });
  return { total, expiry, samples };
}

export function quotaEstimate(record, time, used, now = Date.now()) {
  const first = record?.samples?.[0];
  const last = record?.samples?.at(-1);
  if (!first || last.time !== time || last.used !== used || !freshProviderTime(time, now)
      || last.time - first.time < INTERVAL || first.used >= used || record.total <= used) return null;
  const perDay = (used - first.used) * DAY / (last.time - first.time);
  const end = last.time + DAY * (record.total - used) / perDay;
  if (!Number.isFinite(end) || perDay <= 0) return null;
  const expiry = record.expiry * 1000;
  if (expiry && now >= expiry) return null;
  return { perDay, end, risk: expiry ? end < expiry : null };
}

export function quotaHistory() {
  let records = new Map();
  try { records = new Map(JSON.parse(window.localStorage.getItem(KEY) || '[]')); } catch { /* Optional cache. */ }
  return {
    get: name => records.get(name),
    update(providers, timestampMs) {
      if (!Array.isArray(providers)) return;
      const next = new Map();
      for (const provider of providers) {
        if (provider.kind !== 'proxy' || !provider.name) continue;
        const time = timestampMs(provider.subscription_updated_at ?? provider.updated_at);
        const entry = observeQuota(records.get(provider.name), provider.subscription, time);
        if (entry) next.set(provider.name, entry);
      }
      if (next.size === records.size && [...next].every(([key, value]) => records.get(key) === value)) return;
      records = next;
      try { window.localStorage.setItem(KEY, JSON.stringify([...records])); } catch { /* Keep this tab's observations. */ }
    },
  };
}
