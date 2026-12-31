import test from 'node:test';
import assert from 'node:assert/strict';
import {
  createDelayHistory, probeSamples, partialLabel, summarizeSeries,
} from '../../xkeen-ui/static/js/features/mihomo_clash/delay_history.js';

test('partial probes preserve missing nodes, errors, timeouts and the actual auto target', () => {
  const result = { name: 'length', delay_ms: 65 };
  const mixed = probeSamples({ probes: { google: { length: 65 }, cloudflare: {}, yandex: 'error' } }, result, 'all');
  assert.deepEqual(mixed, { google: 65, cloudflare: 'missing', yandex: 'error' });
  assert.equal(partialLabel('all', mixed), '1/3');
  const fallback = probeSamples({ probes: { google: 'timeout', cloudflare: { length: 65 } } }, result, 'auto');
  assert.deepEqual(fallback, { google: 0, cloudflare: 65 });
  assert.equal(partialLabel('auto', fallback), '');
  assert.deepEqual(probeSamples({ effective_preset: 'yandex' }, result, 'auto'), { yandex: 65 });
  assert.deepEqual(probeSamples({}, result, 'all'), {});
  assert.equal(partialLabel('all', { google: 0, cloudflare: 0, yandex: 0 }), '');
  assert.equal(partialLabel('all', { google: 10, cloudflare: 11, yandex: 12 }), '');
});

test('stability statistics use replies only and never pad an interrupted series', () => {
  assert.deepEqual(summarizeSeries([89, 11, 0, 'error', 32, 23]), { replies: 4, min: 11, median: 27.5, max: 89 });
  assert.deepEqual(summarizeSeries([11, 0, 81, 35]), { replies: 3, min: 11, median: 35, max: 81 });
  assert.deepEqual(summarizeSeries([0, 'error']), { replies: 0, min: undefined, median: null, max: undefined });
});

test('250 node updates flush once and retain independent provider and target history on reload', t => {
  let writes = 0;
  let stored;
  const previous = globalThis.window;
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });
  globalThis.window = { sessionStorage: {
    getItem: () => stored,
    setItem: (key, value) => { stored = value; writes++; },
  } };
  const history = createDelayHistory();
  for (let i = 0; i < 250; i++) history.remember('p\0' + i, 'google', i, { google: i });
  assert.equal(writes, 0);
  history.flush();
  history.flush();
  assert.equal(writes, 1);
  const a = 'p\0same', b = 'q\0same';
  history.remember(a, 'all', 65, { google: 65, cloudflare: 140, yandex: 0 });
  history.remember(b, 'cloudflare', 22, { cloudflare: 22 });
  for (let i = 1; i <= 12; i++) history.remember(a, 'google', i, { google: i });
  history.flush();
  const restored = createDelayHistory();
  assert.equal(restored.latest('p\0' + 249, 'google').delay, 249);
  assert.equal(restored.rows(a, 'google').length, 10);
  assert.equal(restored.rows(a, 'google')[0].delay, 3);
  assert.equal(restored.rows(a, 'cloudflare')[0].samples.cloudflare, 140);
  assert.equal(restored.latest(a, 'cloudflare'), undefined);
  assert.equal(restored.latest(b, 'cloudflare').delay, 22);
  assert.equal(restored.latest(a, 'all').samples.yandex, 0);
});
