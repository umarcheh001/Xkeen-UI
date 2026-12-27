import { test, expect, selectPanelView, openMihomoConfig } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

async function setVisibility(page, state) {
  await page.evaluate((value) => {
    Object.defineProperty(document, 'visibilityState', { value, configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  }, state);
}

test('mobile reload restores proxies without waiting for Xray or the editor', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 393, height: 850 });
  await page.addInitScript(() => {
    localStorage.setItem('xkeen.panel.last_view.v1', 'mihomo');
    localStorage.setItem('xkeen-theme', 'dark');
    localStorage.setItem('xkeen-liquid-glass', '1');
  });
  let releaseStatus, releaseGroups, releaseImports;
  const statusGate = new Promise(resolve => { releaseStatus = resolve; });
  const groupsGate = new Promise(resolve => { releaseGroups = resolve; });
  const importsGate = new Promise(resolve => { releaseImports = resolve; });
  let reload = false;
  let statuses = 0, groups = 0;
  await page.route('**/api/mihomo/clash/status', async route => {
    if (reload) { statuses++; await statusGate; }
    await route.fulfill({ json: statusPayload() });
  });
  await page.route('**/api/mihomo/clash/proxy-groups', async route => {
    if (reload) { groups++; await groupsGate; }
    const data = groupsPayload();
    data.groups[0].icon = '';
    await route.fulfill({ json: data });
  });
  const list = page.locator('#mihomo-clash-groups-list');
  await page.goto('/');
  await expect(list.locator('[data-group-name="AUTO"]')).toBeVisible();
  await expect(page.locator('#global-xkeen-spinner')).toBeHidden();
  reload = true;
  const held = new Set();
  await page.route(/\/panel\.(routing|editor)\.bundle\.js/, async route => {
    held.add(route.request().url());
    await importsGate;
    await route.continue();
  });
  try {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect.poll(() => held.size).toBe(2);
    await expect(list.locator('.xk-mihomo-group-placeholder').first()).toBeVisible();
    await expect(page.locator('#global-xkeen-spinner')).toBeHidden();
    await expect(page.locator('#mihomo-clash-control-state')).toBeHidden();
    await expect(page.locator('#view-routing')).toBeHidden();
    await expect(list).not.toContainText('не найдены');
    await page.screenshot({ path: testInfo.outputPath('proxies-loading.png') });
    await expect.poll(() => groups).toBe(1);
    releaseStatus();
    await expect(list.locator('.xk-mihomo-group-placeholder').first()).toBeVisible();
    await expect(list).not.toContainText('не найдены');
    releaseGroups();
    await expect(list.locator('[data-group-name="AUTO"]')).toBeVisible();
    await expect(list.locator('.xk-mihomo-group-placeholder')).toHaveCount(0);
    expect({ statuses, groups }).toEqual({ statuses: 1, groups: 1 });
  } finally {
    releaseStatus();
    releaseGroups();
    releaseImports();
  }
  await openMihomoConfig(page);
  await expect(page.locator('#mihomo-editor-toolbar')).toBeVisible();
});

test('desktop proxies request groups in parallel and wait for controller readiness', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.addInitScript(() => localStorage.setItem('xkeen.panel.last_view.v1', 'mihomo'));
  let releaseStatus;
  const gate = new Promise(resolve => { releaseStatus = resolve; });
  let groups = 0;
  const hiddenRequests = [];
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (/^\/api\/(mihomo-templates|mihomo-config|mihomo\/dns|routing\/dns-over-vless|routing\/dat\/files)$/.test(path)) {
      hiddenRequests.push(path);
    }
  });
  await page.route('**/api/mihomo/clash/status', async route => {
    await gate;
    await route.fulfill({ json: statusPayload() });
  });
  await page.route('**/api/mihomo/clash/proxy-groups', route => {
    groups++;
    return route.fulfill({ json: groupsPayload() });
  });
  const response = page.waitForResponse('**/api/mihomo/clash/proxy-groups');
  await page.goto('/');
  const list = page.locator('#mihomo-clash-groups-list');
  try {
    await response;
    await expect(list.locator('.xk-mihomo-group-placeholder').first()).toBeVisible();
    await expect(list.locator('[data-group-name]')).toHaveCount(0);
  } finally {
    releaseStatus();
  }
  await expect(list.locator('[data-group-name="AUTO"]')).toBeVisible();
  expect(groups).toBe(1);
  expect(hiddenRequests).toEqual([]);
  await openMihomoConfig(page);
  await expect.poll(() => hiddenRequests).toEqual(expect.arrayContaining(['/api/mihomo-templates', '/api/mihomo/dns']));
  await selectPanelView(page, 'routing');
  await expect.poll(() => hiddenRequests).toContain('/api/routing/dns-over-vless');
  await page.locator('#routing-dat-header').click();
  await expect(page.locator('#routing-dat-refresh-btn')).toBeEnabled();
  await expect.poll(() => hiddenRequests).toContain('/api/routing/dat/files');
  expect(hiddenRequests.filter(path => path === '/api/routing/dat/files')).toHaveLength(1);
});

test('active control tab and status checks preserve a running latency probe', async ({ page }) => {
  let statuses = 0;
  let groups = 0;
  let holdStatus = false;
  let releaseStatus;
  let releaseDelay;
  const statusGate = new Promise((resolve) => { releaseStatus = resolve; });
  const delayGate = new Promise((resolve) => { releaseDelay = resolve; });
  const failedProbes = [];
  page.on('requestfailed', (request) => {
    if (request.url().endsWith('/api/mihomo/clash/delay')) failedProbes.push(request.failure());
  });
  await page.route('**/api/mihomo/clash/status', async (route) => {
    statuses += 1;
    if (holdStatus) await statusGate;
    await route.fulfill({ json: statusPayload() });
  });
  await page.route('**/api/mihomo/clash/proxy-groups', (route) => {
    groups += 1;
    return route.fulfill({ json: groupsPayload() });
  });
  await page.route('**/api/mihomo/clash/delay', async (route) => {
    await delayGate;
    await route.fulfill({ json: {
      ok: true, results: [{ name: 'node-a', delay_ms: 42 }],
    } });
  });

  try {
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    const card = page.locator('[data-group-name="AUTO"]');
    await expect(card).toBeVisible();
    await card.locator('.xk-mihomo-group-head').click();
    const probe = card.locator('[data-mihomo-node-delay][data-node="node-a"]');
    const requested = page.waitForRequest('**/api/mihomo/clash/delay');
    await probe.click();
    await requested;
    await page.locator('#mihomo-clash-tab-control').click();
    await page.locator('#mihomo-clash-tab-control').click();
    await page.waitForTimeout(200);
    expect({ statuses, groups }).toEqual({ statuses: 1, groups: 1 });
    await expect(probe).toBeDisabled();

    holdStatus = true;
    await page.evaluate(async () => {
      const mod = await (await import('xk-module/engine.mihomo')).load('clash');
      void mod.refreshMihomoClashStatus({ reason: 'manual' });
    });
    await expect.poll(() => statuses).toBe(2);
    await expect(page.locator('#mihomo-clash-runtime')).toHaveAttribute('data-mihomo-clash-state', 'loading');
    await expect(page.locator('#mihomo-clash-control-content')).toBeVisible();
    await expect(probe).toBeDisabled();
    releaseStatus();
    await expect(page.locator('#mihomo-clash-runtime')).toHaveAttribute('data-mihomo-clash-state', 'ready');
    await expect(probe).toBeDisabled();
    expect(failedProbes).toEqual([]);

    releaseDelay();
    await expect(probe).toHaveText('42 мс');
    expect(failedProbes).toEqual([]);
  } finally {
    releaseStatus();
    releaseDelay();
  }
});

test('brief browser returns reuse fresh data, while expiry and configuration return reload it', async ({ page }) => {
  let statuses = 0;
  let groups = 0;
  let weights = 0;
  const data = groupsPayload();
  data.groups[0].type = 'Smart';
  await page.route('**/api/mihomo/clash/status', (route) => {
    statuses += 1;
    return route.fulfill({ json: statusPayload() });
  });
  await page.route('**/api/mihomo/clash/proxy-groups', (route) => {
    groups += 1;
    return route.fulfill({ json: data });
  });
  await page.route('**/api/mihomo/clash/smart/weights', (route) => {
    weights += 1;
    return route.fulfill({ json: { ok: true, weights: {} } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect.poll(() => weights).toBe(1);
  await expect(page.locator('[data-mihomo-smart-flush]')).toBeVisible();
  await page.clock.install();
  await setVisibility(page, 'hidden');
  await setVisibility(page, 'visible');
  await page.waitForTimeout(200);
  expect({ statuses, groups, weights }).toEqual({ statuses: 1, groups: 1, weights: 1 });

  await page.clock.fastForward(6000);
  await setVisibility(page, 'hidden');
  await setVisibility(page, 'visible');
  await expect.poll(() => groups).toBe(2);
  await expect(page.locator('#mihomo-clash-groups')).toHaveAttribute('aria-busy', 'false');
  expect({ statuses, groups }).toEqual({ statuses: 2, groups: 2 });
  expect(weights).toBe(1);

  await openMihomoConfig(page);
  await page.locator('#mihomo-clash-tab-control').click();
  await expect.poll(() => groups).toBe(3);
  await expect(page.locator('#mihomo-clash-groups')).toHaveAttribute('aria-busy', 'false');
  expect({ statuses, groups }).toEqual({ statuses: 3, groups: 3 });
  expect(weights).toBe(1);

  await setVisibility(page, 'hidden');
  await setVisibility(page, 'visible');
  await page.clock.fastForward(31000);
  await expect.poll(() => weights).toBe(2);
  expect({ statuses, groups }).toEqual({ statuses: 3, groups: 3 });
});
