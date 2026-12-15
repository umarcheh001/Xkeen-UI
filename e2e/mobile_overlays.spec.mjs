import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, settleAnimations, clickMihomoEditorAction } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 700 }, deviceScaleFactor: 1 });
const sizes = [{ width: 320, height: 580 }, { width: 393, height: 700 }, { width: 900, height: 360 }];

async function openPanel(page, capabilities = {}) {
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: { ...statusPayload(), capabilities: { ...statusPayload().capabilities, runtime_mode_switch: true, ...capabilities } } }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.route('**/api/xkeen/core', r => r.fulfill({ json: { ok: true, cores: ['xray', 'mihomo'], currentCore: 'mihomo' } }));
  await page.route('**/api/cores/versions', r => r.fulfill({ json: { ok: true, cores: { xray: { installed: true, version: '26.11.9' }, mihomo: { installed: true, version: '1.19.33-r12' } } } }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('.xk-mihomo-picker-trigger').first()).toBeVisible();
}

async function checkMenu(page, menu) {
  await expect(menu).toBeVisible();
  await settleAnimations(menu);
  const layout = await menu.evaluate(el => ({
    box: el.getBoundingClientRect().toJSON(),
    scrollTop: el.scrollTop,
    nav: document.querySelector('.xk-mihomo-workspace-tabs').getBoundingClientRect().height
      ? document.querySelector('.xk-mihomo-workspace-tabs').getBoundingClientRect().toJSON() : { top: innerHeight },
    header: document.querySelector('.panel-header-shell').getBoundingClientRect().toJSON(),
    overflow: el.scrollWidth > el.clientWidth + 1,
    heading: ['fontSize', 'fontWeight', 'color'].map(key => getComputedStyle(el.querySelector('.xk-header-popover-heading strong'))[key]),
    headingBackground: getComputedStyle(el.querySelector('.xk-header-popover-heading')).backgroundColor,
    buttons: [...el.querySelectorAll('button, a[href], #last-load')].filter(button => button.getClientRects().length && !button.matches('[data-xk-menu-close]')).map(button => ({ name: button.textContent.trim(), border: getComputedStyle(button).borderTopWidth, radius: getComputedStyle(button).borderRadius })),
  }));
  const viewport = page.viewportSize();
  expect(layout.box.left).toBeGreaterThanOrEqual(8);
  expect(layout.box.right).toBeLessThanOrEqual(viewport.width - 8);
  expect(layout.box.top).toBeGreaterThanOrEqual(0);
  expect(Math.abs(layout.box.top - Math.max(12, Math.round(layout.header.bottom + 8)))).toBeLessThanOrEqual(1);
  expect(layout.box.bottom).toBeLessThanOrEqual(layout.nav.top);
  expect(layout.overflow).toBe(false);
  expect(layout.scrollTop).toBe(0);
  expect(layout.headingBackground).toMatch(/^rgb\(/);
  for (const button of layout.buttons) {
    expect(button.border, button.name).toBe('1px');
    expect(button.radius, button.name).toBe('8px');
  }
  await menu.evaluate(el => { el.scrollTop = el.scrollHeight; });
  const close = menu.locator('[data-xk-menu-close]');
  const box = await close.boundingBox();
  expect(box.y).toBeGreaterThanOrEqual(layout.box.top + 6);
  expect(box.y + box.height).toBeLessThanOrEqual(layout.box.bottom);
  await close.tap();
  await expect(menu).toBeHidden();
  return layout.heading;
}

async function checkDialog(page, selector) {
  const modal = page.locator(selector);
  await expect(modal).toBeVisible();
  for (const size of sizes) {
    await page.setViewportSize(size);
    await settleAnimations(modal);
    const layout = await modal.evaluate(el => {
      const content = el.querySelector('.modal-content'), body = content.querySelector('.modal-body');
      return {
        frame: content.getBoundingClientRect().toJSON(), header: content.querySelector('.modal-header').getBoundingClientRect().toJSON(),
        body: body.getBoundingClientRect().toJSON(), footer: content.querySelector('.modal-actions')?.getBoundingClientRect().toJSON(),
        overflow: body.scrollWidth > body.clientWidth + 1, frameOverflow: content.scrollHeight > content.clientHeight + 1,
      };
    });
    expect(layout.frame.left, selector).toBeGreaterThanOrEqual(0);
    expect(layout.frame.right, selector).toBeLessThanOrEqual(size.width);
    const inset = selector === '#xk-resource-dashboard-modal' ? 0 : 6;
    expect(layout.frame.top, selector).toBeCloseTo(inset, 0);
    expect(layout.frame.bottom, selector).toBeLessThanOrEqual(size.height - inset);
    expect(layout.header.bottom, selector).toBeLessThanOrEqual(layout.body.top);
    expect(layout.body.height, selector).toBeGreaterThanOrEqual(80);
    if (layout.footer?.height) expect(layout.body.bottom, selector).toBeLessThanOrEqual(layout.footer.top);
    expect(layout.overflow, selector).toBe(false);
    expect(layout.frameOverflow, selector).toBe(false);
    if (await modal.locator('.modal-resizer').count()) await expect(modal.locator('.modal-resizer')).toBeHidden();
    await modal.locator('.modal-body').evaluate(el => { el.scrollTop = el.scrollHeight; });
  }
  await modal.locator('.modal-close, [data-core-source-action="close"]').first().tap();
  await expect(modal).toBeHidden();
}

test('phone menus share a bounded sheet with a reachable close button in both orientations', async ({ page }) => {
  test.setTimeout(90_000);
  await openPanel(page);
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      const headings = [];
      const neutralHeadingColors = [];
      for (const name of ['sections', 'panel', 'service', 'parameters']) {
        const trigger = page.locator(`[aria-controls="xk-mihomo-${name}-menu"]`);
        await trigger.tap();
        const [fontSize, fontWeight, color] = await checkMenu(page, page.locator(`#xk-mihomo-${name}-menu`));
        headings.push(`${fontSize}/${fontWeight}`);
        if (name !== 'service') neutralHeadingColors.push(color);
        await expect(trigger).toBeFocused();
      }
      await page.locator('#mihomo-clash-tab-logs').tap();
      await page.locator('#mihomo-clash-logs .xk-xlog-menu > summary').tap();
      await expect(page.locator('.xk-mihomo-logs-view-title')).toBeHidden();
      const [fontSize, fontWeight, color] = await checkMenu(page, page.locator('#mihomo-clash-logs .xk-xlog-menu-panel'));
      headings.push(`${fontSize}/${fontWeight}`);
      neutralHeadingColors.push(color);
      expect(new Set(headings).size).toBe(1);
      expect(new Set(neutralHeadingColors).size).toBe(1);
      await page.locator('#mihomo-clash-tab-control').tap();
    }
    await page.locator('#mihomo-clash-tab-connections').tap();
    for (const size of sizes) {
      await page.setViewportSize(size);
      const centered = await page.locator('#mihomo-clash-connections-summary-toggle').evaluate(button => {
        const box = button.getBoundingClientRect(), icon = button.querySelector('.xk-action-icon').getBoundingClientRect();
        return { x: Math.abs(box.x + box.width / 2 - icon.x - icon.width / 2), y: Math.abs(box.y + box.height / 2 - icon.y - icon.height / 2) };
      });
      expect(centered.x).toBeLessThanOrEqual(1);
      expect(centered.y).toBeLessThanOrEqual(1);
      await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').tap();
      const status = page.locator('#xk-mihomo-parameters-menu .xk-mihomo-status-strip');
      await expect(status).toBeVisible();
      expect((await status.boundingBox()).height).toBeLessThanOrEqual(85);
      await checkMenu(page, page.locator('#xk-mihomo-parameters-menu'));
    }
    await openMihomoConfig(page);
    await page.locator('.xk-mihomo-menu > summary').tap();
    await checkMenu(page, page.locator('.xk-mihomo-menu-panel'));
    await page.locator('#mihomo-clash-tab-control').tap();
  }
});

test('phone editor dialogs keep their title, close button and actions outside the scrolling body', async ({ page }) => {
  test.setTimeout(90_000);
  await openPanel(page);
  await openMihomoConfig(page);
  for (const [button, modal] of [
    ['mihomo-import-node-btn', '#mihomo-import-modal'],
    ['mihomo-hwid-sub-btn', '#mihomo-hwid-modal'],
    ['mihomo-proxy-tools-btn', '#mihomo-proxy-tools-modal'],
  ]) {
    await clickMihomoEditorAction(page, button);
    await checkDialog(page, modal);
  }
  await page.locator('#mihomo-dns-btn').tap();
  await checkDialog(page, '#mihomo-dns-modal');
  await page.locator('#xk-resource-monitor').tap();
  await checkDialog(page, '#xk-resource-dashboard-modal');
});

test('phone Xray section and panel menus open below the header with bordered actions', async ({ page }) => {
  await openPanel(page);
  await selectPanelView(page, 'routing');
  for (const size of sizes) {
    await page.setViewportSize(size);
    for (const name of ['sections', 'panel']) {
      await page.locator(`[aria-controls="xk-mihomo-${name}-menu"]`).tap();
      await checkMenu(page, page.locator(`#xk-mihomo-${name}-menu`));
    }
  }
});

test('phone settings and core windows ignore saved desktop geometry without overwriting it', async ({ page }) => {
  test.setTimeout(60_000);
  const saved = JSON.stringify({ v: 1, x: 100, y: 60, w: 700, h: 500 });
  await page.addInitScript(saved => localStorage.setItem('xk.modal.state.v1.ui-settings-modal', saved), saved);
  await openPanel(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').tap();
  await page.locator('#ui-settings-open-btn').tap();
  await expect(page.locator('#ui-settings-modal .modal-content')).toHaveCSS('position', 'fixed');
  await checkDialog(page, '#ui-settings-modal');
  expect(await page.evaluate(() => localStorage.getItem('xk.modal.state.v1.ui-settings-modal'))).toBe(saved);
  await page.locator('.xk-brand-service-trigger').tap();
  await page.locator('#xk-mihomo-service-menu [data-xk-svc-core][data-core="mihomo"]').tap();
  await checkDialog(page, '#core-modal');
  await page.locator('.xk-brand-service-trigger').tap();
  await page.locator('#xk-mihomo-service-menu [data-xk-svc-core][data-core="mihomo"]').tap();
  await page.locator('#core-modal [data-core-engine="mihomo"] [data-core-source-action="open"]').tap();
  await checkDialog(page, '#mihomo-core-source-modal');
  await page.locator('#core-modal-close-btn').tap();
});

test('phone mode confirmation and notifications keep their close and cancel controls reachable', async ({ page }) => {
  test.setTimeout(60_000);
  await openPanel(page);
  for (const size of sizes) {
    await page.setViewportSize(size);
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, size.width === 320 ? 'light' : 'dark');
    await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').tap();
    await page.locator('#mihomo-clash-status-mode').tap();
    const mode = page.locator('[data-mihomo-runtime-mode="direct"]');
    await mode.tap();
    const confirm = page.locator('#confirm-modal');
    await expect(confirm).toBeVisible();
    await settleAnimations(confirm);
    const layout = await confirm.locator('.modal-content').boundingBox();
    expect(layout.y).toBeGreaterThanOrEqual(0);
    expect(layout.y + layout.height).toBeLessThanOrEqual(size.height);
    await confirm.locator('#confirm-modal-cancel-btn').tap();
    await expect(confirm).toBeHidden();
    await page.locator('.xk-notification-trigger').tap();
    const notification = page.locator('#xk-notification-popover');
    await expect(notification).toBeVisible();
    const box = await notification.boundingBox();
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.y + box.height).toBeLessThanOrEqual(size.height);
    const close = await notification.locator('.xk-notification-close').evaluate(el => {
      const button = el.getBoundingClientRect(), icon = el.querySelector('svg').getBoundingClientRect();
      return { width: button.width, height: button.height, border: getComputedStyle(el).borderTopWidth,
        dx: (button.left + button.right - icon.left - icon.right) / 2, dy: (button.top + button.bottom - icon.top - icon.bottom) / 2 };
    });
    expect(close.width).toBe(32);
    expect(close.height).toBe(32);
    expect(close.border).toBe('1px');
    expect(Math.abs(close.dx)).toBeLessThan(1);
    expect(Math.abs(close.dy)).toBeLessThan(1);
    if (size.width === 393) await page.screenshot({ path: '.tmp/mobile-notifications-close.png' });
    await notification.locator('.xk-notification-close').tap();
    await expect(notification).toBeHidden();
  }
});

test('phone DNS diagnostics fills the name row and keeps compact actions aligned in either orientation', async ({ page }) => {
  await page.route('**/api/mihomo/clash/dns/query?**', route => route.fulfill({ json: { ok: true, rcode_name: 'NOERROR', answers: [{ data: '2001:db8::1', type: 'AAAA', ttl: 60 }] } }));
  await openPanel(page, { dns_query: true, dns_flush: true, fake_ip_flush: true });
  await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').tap();
  await page.locator('#mihomo-clash-dns-toggle').tap();
  // Close the parameters popover so it does not cover the diagnostics controls.
  await page.locator('#xk-mihomo-parameters-menu [data-xk-menu-close]').tap();
  const diagnostics = page.locator('#mihomo-clash-dns-diagnostics');
  await expect(diagnostics).toBeVisible();
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      const layout = await diagnostics.locator('.xk-mihomo-dns-query-row').evaluate(el => {
        const box = selector => el.querySelector(selector).getBoundingClientRect().toJSON();
        return { row: el.getBoundingClientRect().toJSON(), label: box('label'), name: box('input'), type: box('select'), query: box('#mihomo-clash-dns-query'), listener: box('#mihomo-clash-dns-route-check'), overflow: document.documentElement.scrollWidth > innerWidth };
      });
      expect(layout.name.left).toBe(layout.row.left);
      expect(layout.name.width).toBe(layout.row.width);
      expect(layout.name.top - layout.label.bottom).toBeLessThanOrEqual(8);
      expect(layout.type.top).toBe(layout.query.top);
      expect(layout.listener.left).toBe(layout.row.left);
      expect(layout.listener.width).toBe(layout.row.width);
      expect(layout.row.height).toBeLessThan(150);
      expect(layout.overflow).toBe(false);
      for (const control of [layout.name, layout.type, layout.query, layout.listener]) expect(control.height).toBe(36);
      if (size.width === 393) {
        await diagnostics.scrollIntoViewIfNeeded();
        await page.screenshot({ path: `.tmp/mobile-dns-diagnostics-${theme}.png` });
      }
    }
  }
  await page.setViewportSize({ width: 393, height: 700 });
  const dns = page.getByRole('tabpanel', { name: 'Прокси' });
  await dns.getByLabel('Имя', { exact: true }).fill('example.com');
  await dns.getByLabel('Тип', { exact: true }).selectOption('AAAA');
  await page.locator('#mihomo-clash-dns-query').tap();
  await expect(page.locator('#mihomo-clash-dns-result')).toContainText('2001:db8::1');
});
