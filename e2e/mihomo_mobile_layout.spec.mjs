import { test, expect, selectPanelView } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

function mobileGroups() {
  const payload = groupsPayload();
  const base = payload.groups[0];
  payload.groups = ['YouTube', 'Discord', 'Twitch', 'Reddit', 'Meta', 'Spotify', 'Speedtest', 'Telegram', 'Steam', 'CDN', 'Google', 'GitHub'].map(name => ({
    ...base, name, icon: '',
    nodes: Array.from({ length: 40 }, (_, i) => ({ ...base.nodes[0], name: `🇩🇪 Германия — длинное имя ${i}`, delay_ms: 80 + i })),
    now: '🇩🇪 Германия — длинное имя 0',
  }));
  return payload;
}

test('mobile proxies keep two readable columns, inline search and reachable bottom navigation', async ({ page }) => {
  test.setTimeout(90_000);
  await page.route('**/api/system/resources', r => r.fulfill({ json: { ok: true, cpu: { percent: 12 }, memory: { percent: 48 }, zones: { cpu: 0, memory: 0 } } }));
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: mobileGroups() }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('.xk-mihomo-group')).toHaveCount(12);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator('#mihomo-clash-test-visible')).toBeEnabled();
  await expect(page.locator('.panel-shell-identity #xk-resource-monitor')).toBeVisible();
  await expect(page.locator('#xk-resource-cpu')).toHaveText('12%');
  await expect(page.locator('#xk-resource-memory')).toHaveText('48%');

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    for (const width of [320, 360, 390, 430]) {
      await page.setViewportSize({ width, height: 844 });
      await expect(page.locator('.xk-mihomo-groups-toolbar > .xk-mihomo-groups-search')).toBeVisible();
      const geometry = await page.evaluate(() => {
        const boxes = selector => [...document.querySelectorAll(selector)].map(el => el.getBoundingClientRect().toJSON());
        return {
          overflow: document.documentElement.scrollWidth > innerWidth,
          cards: boxes('.xk-mihomo-group'),
          nav: boxes('.xk-mihomo-workspace-tabs')[0],
          tabs: boxes('.xk-mihomo-workspace-tabs > button'),
          header: boxes('.panel-header-shell')[0],
          toolbar: boxes('.xk-mihomo-groups-toolbar')[0],
          titleSize: parseFloat(getComputedStyle(document.querySelector('.xk-mihomo-group-title strong')).fontSize),
          brand: boxes('#xk-brand-title')[0],
          resources: boxes('#xk-resource-monitor')[0],
          bell: boxes('.xk-notification-trigger')[0],
        };
      });
      expect(geometry.overflow).toBe(false);
      expect(geometry.header.top).toBeCloseTo(4, 0);
      expect(geometry.header.left).toBeCloseTo(4, 0);
      expect(geometry.header.right).toBeCloseTo(width - 4, 0);
      expect(geometry.header.height).toBeLessThan(75);
      expect(geometry.toolbar.height).toBeLessThanOrEqual(36);
      expect(geometry.brand.right).toBeLessThanOrEqual(geometry.resources.left);
      expect(geometry.resources.right).toBeLessThanOrEqual(geometry.bell.left);
      expect(geometry.cards[0].y).toBeLessThan(170);
      expect(geometry.cards[0].y).toBe(geometry.cards[1].y);
      expect(geometry.cards[2].y).toBeGreaterThan(geometry.cards[0].y);
      expect(geometry.cards[0].height).toBeLessThan(130);
      expect(geometry.titleSize).toBeGreaterThanOrEqual(14);
      expect(geometry.nav.left).toBeCloseTo(4, 0);
      expect(geometry.nav.right).toBeCloseTo(width - 4, 0);
      expect(geometry.nav.bottom).toBeCloseTo(840, 0);
      expect(geometry.nav.top).toBeGreaterThan(740);
      for (const tab of geometry.tabs) {
        expect(tab.left).toBeGreaterThanOrEqual(geometry.nav.left);
        expect(tab.right).toBeLessThanOrEqual(geometry.nav.right);
        expect(tab.height).toBeGreaterThanOrEqual(44);
      }
    }
    await page.screenshot({ path: `.tmp/mihomo-mobile-${theme}.png` });
  }

  await page.locator('#mihomo-clash-groups-filter').fill('YouTube');
  await expect(page.locator('.xk-mihomo-group')).toHaveCount(1);
  await page.locator('#mihomo-clash-groups-filter').fill('');
  await expect(page.locator('.xk-mihomo-group')).toHaveCount(12);
  for (const subview of ['connections', 'rules', 'logs', 'diagnostics', 'control']) {
    await page.locator(`#mihomo-clash-tab-${subview}`).click();
    await expect(page.locator(`#mihomo-clash-tab-${subview}`)).toHaveAttribute('aria-selected', 'true');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  await page.setViewportSize({ width: 1440, height: 960 });
  await expect(page.locator('.panel-shell-summary > #xk-resource-monitor')).toBeVisible();
  await expect(page.locator('#xk-mihomo-parameters-menu .xk-mihomo-groups-search')).toHaveCount(1);
  expect(await page.locator('.xk-mihomo-workspace-tabs').evaluate(el => getComputedStyle(el).position)).not.toBe('fixed');
});

test('mobile node sheet scrolls, searches, restores focus and yields to selection confirmation', async ({ page }) => {
  const payload = mobileGroups();
  const selections = [];
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route(/\/api\/mihomo\/clash\/proxy-groups(?:\/.*)?$/, r => {
    if (r.request().method() === 'PUT') {
      payload.groups[0].now = r.request().postDataJSON().name;
      selections.push(payload.groups[0].now);
      return r.fulfill({ json: { ok: true, schema_version: 1, group: payload.groups[0], reconciled: true } });
    }
    return r.fulfill({ json: payload });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  const trigger = page.locator('[data-group-name="YouTube"] [data-mihomo-picker-toggle]');
  const sheet = page.locator('.xk-mihomo-picker-popover');
  await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').click();
  await expect(sheet).toBeVisible();
  expect(await sheet.evaluate(el => el.matches(':modal'))).toBe(true);
  await expect(sheet.locator('[data-mihomo-picker-close]')).toBeFocused();
  const geometry = await sheet.evaluate(el => {
    const options = el.querySelector('.xk-mihomo-picker-options');
    const tiles = [...options.children].slice(0, 2).map(el => el.getBoundingClientRect().toJSON());
    return { box: el.getBoundingClientRect().toJSON(), scrolls: options.scrollHeight > options.clientHeight, tiles };
  });
  expect(geometry.box.top).toBeGreaterThanOrEqual(0);
  expect(geometry.box.bottom).toBeLessThanOrEqual(844);
  expect(geometry.scrolls).toBe(true);
  expect(geometry.tiles[0].top).toBe(geometry.tiles[1].top);
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Tab');
  await expect(sheet.locator('[data-mihomo-picker-close]')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(sheet).toHaveCount(0);
  await expect(trigger).toBeFocused();

  await trigger.click();
  await sheet.locator('[data-mihomo-picker-search]').fill('имя 39');
  await expect(sheet.locator('.xk-mihomo-picker-option')).toHaveCount(1);
  await sheet.locator('[data-mihomo-group-select]').click();
  await expect(page.locator('#confirm-modal')).toBeVisible();
  await page.evaluate(async () => {
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    await mod.refreshMihomoClashStatus({ reason: 'e2e-pending-confirmation' });
  });
  await expect(page.locator('dialog:modal')).toHaveCount(0);
  await page.locator('#confirm-modal-close-btn').click();
  await expect(sheet).toBeVisible();
  expect(await sheet.evaluate(el => el.matches(':modal'))).toBe(true);
  await sheet.locator('[data-mihomo-group-select]').click();
  await page.locator('#confirm-modal-ok-btn').click();
  await expect(sheet).toHaveCount(0);
  await expect(trigger).toContainText('имя 39');
  await expect(trigger).toBeFocused();
  expect(selections).toEqual(['🇩🇪 Германия — длинное имя 39']);

  await trigger.click();
  await page.setViewportSize({ width: 844, height: 390 });
  await expect(sheet).toHaveCount(0);
  await expect(page.locator('dialog:modal')).toHaveCount(0);
});
