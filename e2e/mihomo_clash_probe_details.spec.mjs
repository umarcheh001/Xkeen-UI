import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

async function setup(page, theme, glass, { data = groupsPayload(), providers = [], rules } = {}) {
  await page.addInitScript(({ theme, glass }) => {
    localStorage.setItem('xkeen-theme', theme);
    localStorage.setItem('xkeen-liquid-glass', glass ? '1' : '0');
  }, { theme, glass });
  const status = statusPayload();
  Object.assign(status.capabilities, { rules: true, connections_snapshot: true, connections_stream: false });
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: status }));
  data.groups[0].icon = '';
  await page.route('**/api/mihomo/clash/proxy-groups', route => route.fulfill({ json: data }));
  await page.route('**/api/mihomo/clash/providers', route => route.fulfill({ json: { ok: true, providers, total_providers: providers.length } }));
  await page.route('**/api/mihomo/clash/rules', route => route.fulfill({ json: {
    ok: true, total_rules: rules?.length || 1, rules: rules || [{ index: 0, type: 'DOMAIN-SUFFIX', payload: 'example.test', target: 'AUTO' }],
  } }));
  await page.route('**/api/mihomo/clash/connections', route => route.fulfill({ json: {
    ok: true, schema_version: 1, total_connections: 1, capabilities: status.capabilities,
    connections: [{ id: 'one', metadata: { network: 'tcp', source_ip: '192.0.2.1', destination_ip: '192.0.2.2',
      host: 'video.example.test', destination_port: '443' }, download: 4096, upload: 560,
      rule: 'DomainSuffix', rule_payload: 'example.test', chains: ['AUTO', 'node-a'], start: new Date().toISOString() }],
  } }));
  const probes = [];
  await page.route('**/api/mihomo/clash/delay', async route => {
    const { name, preset, provider } = route.request().postDataJSON();
    if (preset === 'all') return route.fulfill({ json: {
      ok: true, results: [{ name, delay_ms: 65 }], preset, effective_preset: preset,
      probes: { google: { [name]: 65 }, cloudflare: { [name]: 140 }, yandex: { [name]: 0 } },
    } });
    probes.push({ name, preset, provider });
    const delay = [65, 72, 81, 79, 412, 0, 76, 80, 90, 68][probes.length - 1] ?? 55;
    if (probes.length > 10) await new Promise(resolve => setTimeout(resolve, 1500));
    return route.fulfill({ json: { ok: true, preset, results: [{ name, delay_ms: delay }] } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.evaluate(async () => {
    window.XKeen.ui.settings.setLocal({ mihomo: { latencyPreset: 'all' } });
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    mod.activateMihomoClashWorkspace({ reason: 'e2e' });
  });
  return probes;
}

test('delay history animates both ways and can reopen during dismissal', async ({ page }) => {
  await setup(page, 'dark', true);
  const card = page.locator('[data-group-name="AUTO"]');
  const probe = card.locator('[data-mihomo-node-delay][data-node="node-b"]');
  if (!await probe.isVisible()) await card.locator('.xk-mihomo-group-head').click();
  await probe.focus();
  const dialog = page.locator('dialog.xk-delay-details');
  await page.evaluate(() => {
    window.historyMotion = [];
    document.addEventListener('transitionrun', event => {
      if (event.target.matches('.xk-delay-details') && !event.pseudoElement && event.propertyName === 'opacity') {
        window.historyMotion.push(event.target.open ? 'open' : 'close');
      }
    });
  });
  await page.keyboard.press('Shift+Enter');
  await expect(dialog).toBeVisible();
  await settleAnimations(dialog);
  await page.keyboard.press('Escape');
  await expect(probe).toBeFocused();
  await expect(dialog).toHaveCount(0);
  expect(await page.evaluate(() => window.historyMotion)).toEqual(['open', 'close']);

  await page.keyboard.press('Shift+Enter');
  await settleAnimations(dialog);
  await dialog.evaluate(node => {
    node.close();
    document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true }));
  });
  await expect(dialog).toHaveCount(1);
  await expect(dialog).toHaveJSProperty('open', true);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await dialog.locator('[data-close]').click();
  await expect(dialog).toHaveCount(0);
  await expect(probe).toBeFocused();
  await page.keyboard.press('Shift+Enter');
  expect(await dialog.evaluate(node => node.getAnimations().length)).toBe(0);
});

for (const theme of ['dark', 'light']) {
  for (const glass of [false, true]) {
    test(`Mihomo partial results, stability and rule handoff in ${theme} glass=${glass}`, async ({ page }, testInfo) => {
      const mobile = { width: 360, height: 740 };
      const desktop = { width: 1360, height: 840 };
      await page.setViewportSize(mobile);
      const probes = await setup(page, theme, glass);
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      expect(await page.locator('html').evaluate(el => el.hasAttribute('data-xk-liquid-glass'))).toBe(glass);
      await page.locator('[data-group-name="AUTO"] .xk-mihomo-group-head').click();
      const picker = page.locator('dialog.xk-mihomo-picker-popover[open]');
      const badge = picker.locator('[data-mihomo-node-delay][data-node="node-b"]');
      await badge.click();
      await expect(badge).toContainText('65 мс · 2/3');
      await expect(badge).toHaveAttribute('data-delay-tone', 'warning');
      await expect(picker.locator('.xk-mihomo-picker-delay-summary')).toContainText('Частично');
      const history = picker.locator('[data-probe-details]');
      const pickerClose = await picker.locator('[data-mihomo-picker-close]').boundingBox();
      expect((await history.boundingBox()).height).toBeLessThanOrEqual(30);
      if (process.env.XK_MIHOMO_SHOTS) await page.screenshot({ path: testInfo.outputPath('summary-phone.png') });
      await history.click();
      const dialog = page.locator('dialog.xk-delay-details');
      await expect(dialog).toContainText('140 мс');
      await settleAnimations(dialog);
      const close = await dialog.locator('[data-close]').boundingBox();
      expect(close.width).toBeCloseTo(pickerClose.width, 2);
      expect(close.height).toBeCloseTo(pickerClose.height, 2);
      await expect(dialog).toContainText('Без ответа');
      await dialog.locator('[data-target=cloudflare]').click();
      await expect(dialog).not.toContainText('Без ответа');
      await dialog.locator('[data-series]').click();
      await expect(dialog.locator('[data-stats]')).toContainText('Ответов 9 из 10');
      await expect(dialog.locator('[data-stats]')).toContainText('Медиана 79 мс');
      expect(probes).toEqual(Array(10).fill({ name: 'node-b', preset: 'cloudflare', provider: 'provider-one' }));
      async function checkLayout(locator, name) {
        await expect(locator).toBeVisible();
        expect(await locator.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        if (process.env.XK_MIHOMO_SHOTS) await page.screenshot({ path: testInfo.outputPath(name + '.png') });
      }
      await checkLayout(dialog, 'history-phone');
      await dialog.locator('[data-series]').click();
      await expect.poll(() => probes.length).toBe(11);
      await dialog.getByRole('button', { name: 'Остановить' }).click();
      await expect(dialog.locator('[data-progress]')).toContainText('Остановлено');
      await dialog.locator('[data-close]').click();
      await expect(picker).toBeVisible();
      await picker.locator('[data-mihomo-picker-close]').click();
      await page.setViewportSize(desktop);
      const card = page.locator('[data-group-name="AUTO"]');
      if (!await card.locator('[data-node-name="node-b"]').isVisible()) await card.locator('.xk-mihomo-group-head').click();
      const desktopProbe = card.locator('[data-mihomo-node-delay][data-node="node-b"]');
      const popup = page.locator('#mihomo-clash-delay-history-popover');
      await desktopProbe.focus();
      await expect(popup).toBeVisible();
      await desktopProbe.click({ button: 'right' });
      await expect(popup).toBeHidden();
      await settleAnimations(dialog);
      const desktopClose = await dialog.locator('[data-close]').boundingBox();
      expect(desktopClose.width).toBeCloseTo(desktopClose.height, 2);
      await dialog.locator('[data-series]').hover();
      await expect(dialog.locator('[data-series]')).toHaveCSS('translate', '0px -1px');
      await checkLayout(dialog, 'history-desktop');
      await dialog.locator('[data-close]').click();
      await expect(dialog).toHaveCount(0);
      await expect(desktopProbe).toBeFocused();
      await expect(popup).toBeHidden();
      await expect(desktopProbe).not.toHaveAttribute('aria-describedby', 'mihomo-clash-delay-history-popover');
      await desktopProbe.hover();
      await expect(popup).toBeVisible();
      await desktopProbe.click({ button: 'right' });
      await expect(dialog).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
      await expect(popup).toBeHidden();
      expect(probes).toHaveLength(11);
      await page.locator('#mihomo-clash-tab-rules').click();
      const toggle = page.locator('[data-mihomo-rule-usage="0"]');
      await expect(toggle).toBeVisible();
      await toggle.click();
      const usage = page.locator('.xk-mihomo-rule-usage');
      await expect(usage).toContainText('video.example.test');
      await checkLayout(usage, 'rules-desktop');
      await page.setViewportSize(mobile);
      await checkLayout(usage, 'rules-phone');
      await usage.getByRole('button', { name: 'Открыть соединения' }).click();
      await expect(page.locator('#mihomo-clash-connection-exact-filter')).toContainText('example.test');
      await expect(page.locator('[data-connection-id=one]')).toBeVisible();
      const toolbar = page.locator('.xk-mihomo-connections-toolbar');
      await checkLayout(toolbar, 'connections-phone');
      await page.setViewportSize(desktop);
      await checkLayout(toolbar, 'connections-desktop');
      await page.locator('[data-connection-id=one]').click();
      await page.locator('#mihomo-clash-connection-rule-link').click();
      await expect(page.locator('#mihomo-clash-rules-filter')).toHaveValue('DomainSuffix example.test');
      await expect(page.locator('#mihomo-clash-rules-rows [data-rule-index]')).toHaveCount(1);
    });
  }
}

test('Mihomo shows all three timed-out attempts in history without a successful badge', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  await setup(page, 'dark', true);
  await page.route('**/api/mihomo/clash/delay', route => route.fulfill({ status: 504, json: {
    ok: false, code: 'upstream_timeout', probes: { google: 'timeout', cloudflare: 'timeout', yandex: 'timeout' },
  } }));
  await page.locator('[data-group-name="AUTO"] .xk-mihomo-group-head').click();
  const picker = page.locator('dialog.xk-mihomo-picker-popover[open]');
  const badge = picker.locator('[data-mihomo-node-delay][data-node="node-b"]');
  await badge.click();
  await expect(badge).toHaveAttribute('data-delay-tone', 'unavailable');
  await picker.locator('[data-probe-details]').click();
  const rows = page.locator('dialog.xk-delay-details .xk-mihomo-delay-history-row');
  await expect(rows.filter({ hasText: 'Без ответа' })).toHaveCount(3);
});

test('desktop probe history scrolls across the hover gap and subscription sources precede compatible groups', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1680, height: 760 });
  const data = groupsPayload();
  const node = data.groups[0].nodes[0];
  node.server = 'long-hostname-in-a-narrow-tile.example.test';
  node.delay_history = Array.from({ length: 10 }, (_, i) => ({
    measured_at: new Date(Date.now() - (10-i)*60000).toISOString(), delay_ms: 60 + i,
  }));
  for (let i = 1; i < 10; i++) data.groups[0].nodes.push({ ...node, name: `[DE] long server name ${i}` });
  const providers = [
    { name: 'CDN', vehicle_type: 'Compatible', updated_at: '0001-01-01T00:00:00Z' },
    { name: 'Домашняя', vehicle_type: 'File', subscription: { used: 7000, total: 10000 }, subscription_updated_at: Date.now() / 1000 },
    { name: 'Европа', vehicle_type: 'HTTP' },
  ].map(row => ({ kind: 'proxy', alive: 8, updated_at: new Date().toISOString(), ...row }));
  const rules = Array.from({ length: 6 }, (_, index) => ({
    index, type: 'DOMAIN-SUFFIX', payload: index ? `media-${index}.example.test` : 'example.test', target: index ? 'CDN' : 'AUTO',
  }));
  await setup(page, 'dark', false, { data, providers, rules });
  const shot = async name => {
    if (process.env.XK_MIHOMO_SHOTS) await page.screenshot({ path: testInfo.outputPath(name + '.png') });
  };
  await page.locator('[data-group-name="AUTO"] .xk-mihomo-group-head').click();
  const card = page.locator('[data-group-name=AUTO] [data-node-name=node-a]');
  await page.locator('#mihomo-clash-latency-preset').selectOption('all', { force: true });
  const probe = card.locator('[data-mihomo-node-delay]');
  for (let i = 1; i <= 3; i++) {
    await probe.click();
    await expect(probe).toContainText('2/3');
    await expect.poll(() => page.evaluate(() => JSON.parse(sessionStorage.getItem('xkeen:mihomo-clash-delay-history.v2') || '[]')[0]?.[1].length)).toBe(i);
  }
  expect(await card.evaluate(el => el.querySelector('.xk-mihomo-node-endpoint').getBoundingClientRect().right
    <= el.querySelector('.xk-mihomo-node-probe').getBoundingClientRect().left)).toBe(true);
  await probe.hover();
  const popup = page.locator('#mihomo-clash-delay-history-popover');
  await expect(popup).toBeVisible();
  const rect = await popup.boundingBox();
  await page.mouse.move(rect.x + rect.width / 2, rect.y + 44, { steps: 10 });
  await page.mouse.wheel(0, 330);
  await expect.poll(() => popup.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
  await expect(popup).toBeVisible();
  await shot('hover');
  await page.mouse.move(1, 1);
  await expect(popup).toBeHidden();
  await page.locator('#mihomo-clash-tab-rules').click();
  const list = page.locator('#mihomo-clash-providers-list');
  await expect(list.locator('article').first()).toContainText('Домашняя');
  await expect(list).toContainText('Из конфигурации Mihomo');
  await expect(list).toContainText('Нет данных о расходе подписки');
  await page.locator('#mihomo-clash-provider-kind').selectOption('subscriptions');
  await expect(list.locator('article')).toHaveCount(2);
  await shot('providers');
  await page.locator('[data-mihomo-rule-usage="0"]').click();
  await page.locator('[data-mihomo-rule-connections="0"]').click();
  const matched = page.locator('#mihomo-clash-disconnect-matched');
  await expect(matched).toBeVisible();
  expect(Math.abs((await matched.boundingBox()).y - (await page.locator('#mihomo-clash-connections-filter').boundingBox()).y)).toBeLessThan(5);
  await shot('toolbar');
});
