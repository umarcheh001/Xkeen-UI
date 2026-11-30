import assert from 'node:assert/strict';
import test from 'node:test';
import { aggregateMihomoTraffic } from '../../xkeen-ui/static/js/features/mihomo_clash/visuals.js';

test('a dense day becomes 24 hourly columns without losing bytes or a short peak', () => {
  const points = Array.from({ length: 288 }, (_, i) => ({ at: i * 300, bytes: i === 145 ? 100_000 : i }));
  const buckets = aggregateMihomoTraffic(points, 'bytes');
  assert.equal(buckets.length, 24);
  assert.equal(buckets[0].at, 0);
  assert.equal(buckets.at(-1).until, 86400);
  assert.equal(buckets.reduce((sum, bucket) => sum + bucket.bytes, 0), points.reduce((sum, point) => sum + point.bytes, 0));
  assert.ok(buckets[12].bytes >= 100_000);
  assert.ok(buckets.every(bucket => bucket.samples === 12));
});

test('missing intervals, measured zero and an empty history remain distinct', () => {
  const buckets = aggregateMihomoTraffic([{ at: 0, bytes: 0 }, { at: 900, bytes: 20 }], 'bytes');
  assert.equal(buckets.length, 4);
  assert.deepEqual(buckets.map(bucket => bucket.bytes), [0, 0, 0, 20]);
  assert.deepEqual(buckets.map(bucket => bucket.samples), [1, 0, 0, 1]);
  assert.deepEqual(aggregateMihomoTraffic([], 'bytes'), []);
  assert.equal(aggregateMihomoTraffic([{ at: 0, bytes: 15 }], 'bytes')[0].bytes, 15);
});
