import { test, expect, selectPanelView } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

async function setVisibility(page, state) {
  await page.evaluate((value) => {
    Object.defineProperty(document, 'visibilityState', { value, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  }, state);
}

async function checkStatus(page) {
  await page.evaluate(async () => {
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    await mod.refreshMihomoClashStatus({ reason: 'manual' });
  });
  await expect(page.locator('#mihomo-clash-groups')).toHaveAttribute('aria-busy', 'false');
}

test('unsupported Smart weights stay stopped across group reloads and resume after a core upgrade', async ({ page }) => {
  let weights = 0;
  let groups = 0;
  let upgraded = false;
  const data = groupsPayload();
  data.groups[0].type = 'Smart';
  await page.route('**/api/mihomo/clash/status', (route) => {
    const status = statusPayload();
    if (upgraded) status.core.version += '-new';
    return route.fulfill({ json: status });
  });
  await page.route('**/api/mihomo/clash/proxy-groups', (route) => {
    groups += 1;
    return route.fulfill({ json: data });
  });
  await page.route('**/api/mihomo/clash/smart/weights', (route) => {
    weights += 1;
    return route.fulfill(upgraded
      ? { json: { ok: true, weights: {} } }
      : { status: 502, json: { ok: false, code: 'endpoint_not_supported', upstream_status: 404, retryable: false } });
  });
  const initial = page.waitForResponse('**/api/mihomo/clash/smart/weights');
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await initial;
  await page.waitForTimeout(100);
  await page.clock.install();
  await page.clock.fastForward(10 * 60 * 1000);
  await checkStatus(page);
  await expect.poll(() => groups).toBe(2);
  await setVisibility(page, 'hidden');
  await setVisibility(page, 'visible');
  await page.clock.fastForward(60000);
  await page.waitForTimeout(100);
  expect(weights).toBe(1);
  await expect(page.locator('[data-group-name="AUTO"]')).toBeVisible();

  upgraded = true;
  await checkStatus(page);
  await expect(page.locator('[data-mihomo-smart-flush]')).toBeVisible();
  expect(weights).toBe(2);
  await page.clock.fastForward(31000);
  await expect.poll(() => weights).toBe(3);
});

test('Smart retries back off to five minutes, survive navigation and return to thirty seconds after recovery', async ({ page }) => {
  let weights = 0;
  let groups = 0;
  let recovered = false;
  const data = groupsPayload();
  data.groups[0].type = 'Smart';
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', (route) => {
    groups += 1;
    return route.fulfill({ json: data });
  });
  await page.route('**/api/mihomo/clash/smart/weights', (route) => {
    weights += 1;
    return route.fulfill(recovered
      ? { json: { ok: true, weights: {} } }
      : { status: 503, json: { ok: false, code: 'upstream_http_error', retryable: true } });
  });
  const initial = page.waitForResponse('**/api/mihomo/clash/smart/weights');
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await initial;
  await page.waitForTimeout(100);
  await page.clock.install();

  const gaps = [60000, 120000, 240000, 300000, 300000];
  for (const [index, gap] of gaps.entries()) {
    const before = weights;
    await page.clock.fastForward(gap - 2000);
    if (index === 0) {
      await checkStatus(page);
      await expect.poll(() => groups).toBe(2);
      await setVisibility(page, 'hidden');
      await setVisibility(page, 'visible');
    }
    await page.waitForTimeout(100);
    expect(weights).toBe(before);
    if (index === gaps.length - 1) recovered = true;
    await page.clock.fastForward(3000);
    await expect.poll(() => weights).toBe(before + 1);
    await page.waitForTimeout(100);
  }
  await expect(page.locator('[data-mihomo-smart-flush]')).toBeVisible();
  const before = weights;
  await page.clock.fastForward(28000);
  await page.waitForTimeout(100);
  expect(weights).toBe(before);
  await page.clock.fastForward(3000);
  await expect.poll(() => weights).toBe(before + 1);
  await expect(page.locator('[data-mihomo-smart-flush]')).toBeVisible();

  await setVisibility(page, 'hidden');
  await page.clock.fastForward(10 * 60 * 1000);
  await page.waitForTimeout(100);
  expect(weights).toBe(before + 1);
  await setVisibility(page, 'visible');
  await expect.poll(() => weights).toBe(before + 2);
});

test('Smart reset cancels an older weight read and fetches fresh weights immediately', async ({ page }) => {
  let weights = 0;
  let resets = 0;
  let releaseRead;
  const heldRead = new Promise((resolve) => { releaseRead = resolve; });
  const data = groupsPayload();
  data.groups[0].type = 'Smart';
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', (route) => route.fulfill({ json: data }));
  await page.route('**/api/mihomo/clash/smart/weights', async (route) => {
    weights += 1;
    if (weights === 2) await heldRead;
    await route.fulfill({ json: { ok: true, weights: {} } }).catch(() => {});
  });
  await page.route('**/api/mihomo/clash/smart/flush', (route) => {
    resets += 1;
    return route.fulfill({ json: { ok: true } });
  });
  try {
    await page.clock.install();
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    const reset = page.locator('[data-mihomo-smart-flush]');
    await expect(reset).toBeVisible();
    await page.clock.fastForward(31000);
    await expect.poll(() => weights).toBe(2);
    const aborted = page.waitForEvent('requestfailed', {
      predicate: (request) => request.url().endsWith('/api/mihomo/clash/smart/weights'),
    });
    await reset.click();
    await page.locator('#confirm-modal-ok-btn').click();
    await aborted;
    await expect.poll(() => weights).toBe(3);
    await expect(reset).toBeVisible();
    expect(resets).toBe(1);
    releaseRead();
    await reset.click();
    await page.locator('#confirm-modal-ok-btn').click();
    await expect.poll(() => weights).toBe(4);
    await expect(reset).toBeVisible();
    expect(resets).toBe(2);
  } finally {
    releaseRead();
  }
});
