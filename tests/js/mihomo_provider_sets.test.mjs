import test from 'node:test';
import assert from 'node:assert/strict';
import { observeQuota, quotaEstimate } from '../../xkeen-ui/static/js/features/mihomo_clash/quota.js';
import { captureSelectors, planSelectors, restoreSelectors } from '../../xkeen-ui/static/js/features/mihomo_clash/server_sets.js';

const day = 86400000;
const now = Date.UTC(2026, 11, 30);
const plan = { total: 100, used: 70, expires_at: (now + 5 * day) / 1000 };

test('provider forecast uses distinct provider timestamps and consumption only', () => {
  const first = observeQuota(null, plan, now - day, now);
  assert.equal(observeQuota(first, plan, now - day, now), first);
  assert.equal(observeQuota(first, plan, now - 2 * day, now), first);
  assert.equal(quotaEstimate(first, now, 70, now), null);
  const second = observeQuota(first, { ...plan, used: 80 }, now, now);
  assert.deepEqual(quotaEstimate(second, now, 80, now), { perDay: 10, end: now + 2 * day, risk: true });
  const slow = observeQuota(first, { ...plan, used: 71 }, now, now);
  assert.equal(quotaEstimate(slow, now, 71, now).risk, false);
  assert.equal(quotaEstimate(slow, now, 71, now + 3 * day), null);
  const same = observeQuota(first, plan, now, now);
  assert.equal(quotaEstimate(same, now, 70, now), null);
  const short = observeQuota(null, plan, now - 1000, now);
  assert.equal(quotaEstimate(observeQuota(short, { ...plan, used: 80 }, now, now), now, 80, now), null);
});

test('quota changes, renewal, counter reset, missing data and stale snapshots invalidate the estimate', () => {
  const initial = observeQuota(null, plan, now - day, now);
  for (const change of [{ total: 101 }, { expires_at: plan.expires_at + 1 }, { used: 1 }]) {
    const renewed = observeQuota(initial, { ...plan, ...change }, now, now);
    assert.equal(renewed.samples.length, 1);
  }
  for (const change of [{ total: 0 }, { usage_known: false }, { expires_at: now / 1000 }]) {
    assert.equal(observeQuota(initial, { ...plan, ...change }, now, now), null);
  }
  for (const time of [0, now - 3 * day, now + day]) assert.equal(observeQuota(initial, plan, time, now), null);
});

function group(name, now, nodes, type = 'Selector') {
  return { name, now, type, selectable: true, nodes: nodes.map(name => ({ name })) };
}

test('capture skips automatic selectors, plans flag loops, changed types and missing nodes', () => {
  const groups = [group('A', 'x', ['B', 'x']), group('B', 'y', ['A', 'y']), group('S', 'x', ['x'], 'Smart')];
  assert.deepEqual(captureSelectors(groups), [['A', 'x'], ['B', 'y']]);
  const rows = planSelectors([['A', 'B'], ['B', 'A'], ['S', 'x'], ['gone', 'x']], groups);
  assert.ok(rows.every(row => row.problem));
  assert.match(rows[0].problem, /Цикл/);
  assert.match(planSelectors([['A', 'old']], groups)[0].problem, /отсутствует/);
  const nested = group('nested', 'x', ['parent']);
  nested.nodes[0].type = 'Selector';
  assert.match(planSelectors([['nested', 'parent']], [nested])[0].problem, /вложенной/);
});

test('restore switches children first, skips dependents on failure and never touches unchanged selections', async () => {
  const groups = [group('A', 'x', ['B', 'x']), group('B', 'A', ['A', 'y']), group('C', 'x', ['x']), group('D', 'x', ['y'])];
  const choices = [['A', 'B'], ['B', 'y'], ['C', 'x'], ['D', 'y']];
  for (const fail of [true, false]) {
    const rows = planSelectors(choices, groups);
    const calls = [];
    await restoreSelectors(rows, async row => {
      calls.push(row.name);
      if (fail && row.name === 'B') throw Object.assign(new Error('changed'), { status: 409, data: { code: 'proxy_selection_changed' } });
      return { reconciled: true, group: { now: row.target } };
    }, () => false, () => {});
    assert.deepEqual(calls, fail ? ['B', 'D'] : ['B', 'D', 'A']);
    assert.equal(rows[0].state, fail ? 'skipped' : 'done');
    assert.equal(rows[2].state, 'same');
  }
});

test('a stopped restore finishes the current request and sends no other assignments', async () => {
  const rows = planSelectors([['A', 'x'], ['B', 'y']], [group('A', 'y', ['x']), group('B', 'x', ['y'])]);
  let stop = false;
  await restoreSelectors(rows, async row => {
    stop = true;
    return { reconciled: true, group: { now: row.target } };
  }, () => stop, () => {});
  assert.deepEqual(rows.map(row => row.state), ['done', 'stopped']);
});
