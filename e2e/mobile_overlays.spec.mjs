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
  expect(layout.box.left).toBeCloseTo(layout.header.left, 0);
  expect(layout.box.right).toBeCloseTo(layout.header.right, 0);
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
    expect(layout.frame.left, selector).toBeCloseTo(4, 0);
    expect(layout.frame.right, selector).toBeCloseTo(size.width - 4, 0);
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

test('Liquid Glass uses continuous, opaque mobile menus and themed node selection', async ({ page }, testInfo) => {
  test.setTimeout(60_000);
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.route('**/api/system/resources', route => route.fulfill({
    json: { ok: true, cpu: { percent: 5 }, memory: { percent: 48 } },
  }));
  await page.route('**/api/xkeen/status', route => route.fulfill({
    json: { ok: true, running: true, core: 'mihomo' },
  }));
  await page.route('**/api/fs/list?**', route => route.fulfill({ json: {
    ok: true, path: new URL(route.request().url()).searchParams.get('path'),
    roots: ['/opt', '/tmp'], items: [{ name: 'settings.json', type: 'file', size: 1024 }],
  } }));
  await openPanel(page, { dns_query: true });

  async function expectGlassSheet(sheet) {
    await expect(sheet).toBeVisible();
    await settleAnimations(sheet);
    await expect(sheet).toHaveCSS('background-image', /linear-gradient/);
    await expect(sheet).toHaveCSS('background-color', /^rgb\(/);
  }

  async function expectGlassIcon(button) {
    await expect(button).toBeVisible();
    await expect(button).toHaveCSS('width', '32px');
    await expect(button).toHaveCSS('height', '32px');
    await expect(button).toHaveCSS('border-radius', '8px');
    await expect(button).toHaveCSS('background-image', /^linear-gradient\(rgb/);
    await expect(button.locator('.xk-action-icon')).toHaveCSS('width', '16px');
  }

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    await expect(page.locator('.xk-mihomo-workspace-head')).toHaveCSS('background-image', /linear-gradient/);
    for (const id of ['panel', 'service', 'parameters']) {
      const menu = page.locator(`#xk-mihomo-${id}-menu`);
      await page.locator(`[aria-controls="xk-mihomo-${id}-menu"]`).tap();
      await expectGlassSheet(menu);
      const seam = await menu.evaluate(sheet => {
        const heading = sheet.querySelector('.xk-header-popover-heading');
        const frame = sheet.getBoundingClientRect();
        const title = heading.getBoundingClientRect();
        return {
          left: Math.abs(frame.left - title.left), right: Math.abs(frame.right - title.right),
          top: Math.abs(frame.top - title.top),
          matches: getComputedStyle(sheet).backgroundImage.includes(getComputedStyle(heading).backgroundColor),
        };
      });
      expect(seam.matches, id).toBe(true);
      expect(Math.max(seam.left, seam.right, seam.top), id).toBeLessThanOrEqual(2);
      if (id === 'parameters') {
        const ip = menu.locator('#mihomo-clash-egress-toggle');
        const dns = menu.locator('#mihomo-clash-dns-toggle');
        const [ipBox, dnsBox] = await Promise.all([ip.boundingBox(), dns.boundingBox()]);
        expect(ipBox.width).toBeCloseTo(dnsBox.width, 0);
        expect(ipBox.height).toBeCloseTo(dnsBox.height, 0);
        const controls = menu.locator(':is(.xk-mihomo-panel-switch, .xk-mihomo-menu-action, .xk-mihomo-groups-hidden-toggle, .xk-mihomo-groups-disconnect-toggle, .xk-mihomo-status-strip):visible');
        for (const control of await controls.all()) {
          await expect(control).toHaveCSS('background-image', /linear-gradient/);
        }
        const hiddenGroups = menu.locator('.xk-mihomo-groups-hidden-toggle');
        const toggle = hiddenGroups.locator('input');
        const unchecked = await hiddenGroups.evaluate(label => getComputedStyle(label).backgroundColor);
        await hiddenGroups.tap();
        await expect(toggle).toBeChecked();
        await expect(hiddenGroups).not.toHaveCSS('background-color', unchecked);
        await hiddenGroups.tap();
        await expect(toggle).not.toBeChecked();
      }
      if (theme === 'dark') {
        await page.screenshot({ path: testInfo.outputPath(`liquid-glass-${id}.png`) });
      }
      const close = menu.locator('[data-xk-menu-close]');
      await expectGlassIcon(close);
      await close.tap();
    }
    const picker = page.locator('.xk-mihomo-picker-popover:modal');
    await page.locator('.xk-mihomo-picker-trigger').first().tap();
    await expectGlassSheet(picker);
    await expect(picker.locator('.xk-mihomo-picker-option:not(.is-current)').first()).toHaveCSS('background-image', /linear-gradient/);
    await expect(picker.locator('.xk-mihomo-picker-option.is-current')).toHaveCSS('background-image', /linear-gradient/);
    await expect.poll(() => picker.evaluate(element => getComputedStyle(element, '::backdrop').backgroundColor))
      .toBe(theme === 'light' ? 'rgba(35, 38, 46, 0.38)' : 'rgba(12, 13, 17, 0.62)');
    for (const button of await picker.locator('.xk-mihomo-picker-heading > button:visible').all()) {
      await expectGlassIcon(button);
    }
    await page.screenshot({ path: testInfo.outputPath(`liquid-glass-node-picker-${theme}.png`) });
    await picker.locator('[data-mihomo-picker-close]').tap();
    await expect(picker).toBeHidden();
  }

  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  await page.locator('.xk-notification-trigger').tap();
  await expectGlassSheet(page.locator('#xk-notification-popover'));
  await page.locator('#xk-notification-popover .xk-notification-close').tap();
  await page.locator('#mihomo-clash-tab-logs').tap();
  const mihomoLogHead = page.locator('#mihomo-clash-logs .xk-xlog-head');
  await expect(mihomoLogHead).toHaveCSS('border-radius', '12px');
  await expect(mihomoLogHead.locator('.xk-xlog-seg')).toHaveCSS('background-image', 'none');
  await page.setViewportSize(sizes[0]);
  const [panelBox, logsBox] = await Promise.all([page.locator('.panel-header-shell').boundingBox(), mihomoLogHead.boundingBox()]);
  expect(Math.abs(logsBox.x - panelBox.x)).toBeLessThanOrEqual(1);
  expect(Math.abs(logsBox.x + logsBox.width - panelBox.x - panelBox.width)).toBeLessThanOrEqual(1);
  await page.setViewportSize(sizes[1]);
  const field = await mihomoLogHead.locator('#mihomo-clash-logs-filter').evaluate(input => getComputedStyle(input).backgroundColor);
  for (const control of await mihomoLogHead.locator('select:visible, .xk-xlog-icon-btn:visible, .xk-xlog-seg-btn:visible, .xk-header-disclosure-trigger:visible').all()) {
    await expect(control).toHaveCSS('background-color', field);
    await expect(control).toHaveCSS('border-radius', '8px');
  }
  await page.screenshot({ path: testInfo.outputPath('liquid-glass-mihomo-logs.png') });
  await page.locator('#mihomo-clash-logs .xk-xlog-menu > summary').tap();
  const mihomoLogMenu = page.locator('#mihomo-clash-logs .xk-xlog-menu-panel');
  await expectGlassSheet(mihomoLogMenu);
  await mihomoLogMenu.locator('[data-xk-menu-close]').tap();
  await selectPanelView(page, 'xray-logs');
  const logTools = page.locator('#view-xray-logs .xk-xlog-head');
  await expect(logTools.locator('.xk-xlog-seg-btn.is-on')).toHaveCSS('background-image', /linear-gradient/);
  await expect(logTools.locator('#xray-log-mobile-search')).toHaveCSS('background-image', /linear-gradient/);
  await page.locator('#xray-log-more > summary').tap();
  await expectGlassSheet(page.locator('#xray-log-more .xk-xlog-menu-panel'));
  await page.locator('#xray-log-more [data-xk-menu-close]').tap();
  await selectPanelView(page, 'files');
  await expect(page.locator('#view-files .fm-header')).toHaveCSS('background-image', /linear-gradient/);
  await expect(page.locator('#view-files .fm-mobile-panels [aria-selected="true"]')).toHaveCSS('background-image', /linear-gradient/);
  await expect(page.locator('#fm-fullscreen-btn')).toHaveCSS('background-image', /linear-gradient/);
  await page.locator('.fm-mobile-menu > summary').tap();
  const fileMenu = page.locator('.fm-mobile-menu-panel');
  await expectGlassSheet(fileMenu);
  await expectGlassIcon(fileMenu.locator('[data-fm-mobile-close]'));
  await expect(fileMenu.locator('.fm-mobile-menu-actions')).toHaveCSS('background-image', 'none');
  await expect(fileMenu.locator('#fm-mkdir-btn')).toHaveCSS('border-radius', '8px');
  await page.screenshot({ path: testInfo.outputPath('liquid-glass-file-menu.png') });
  await fileMenu.locator('#fm-mkdir-btn').tap();
  await expectGlassSheet(page.locator('#fm-create-modal .modal-content'));
  await expectGlassIcon(page.locator('#fm-create-modal .modal-close'));
  await page.locator('#fm-create-modal .modal-close').tap();
  await page.locator('.fm-panel-active .fm-row[data-name="settings.json"] [data-fm-row-menu]').tap();
  await expectGlassSheet(page.locator('#fm-context-menu'));
  await expectGlassIcon(page.locator('#fm-context-menu .fm-context-heading button'));
  await page.screenshot({ path: testInfo.outputPath('liquid-glass-file-context.png') });
});

test('Liquid Glass gives the panel, sections, and notification windows one mobile surface', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openPanel(page);
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));

  for (const [id, trigger] of [
    ['panel', '[aria-controls="xk-mihomo-panel-menu"]'],
    ['sections', '[aria-controls="xk-mihomo-sections-menu"]'],
  ]) {
    await page.locator(trigger).tap();
    const menu = page.locator(`#xk-mihomo-${id}-menu`);
    await expect(menu).toHaveCSS('background-image', /linear-gradient/);
    await expect(menu).toHaveCSS('border-radius', '20px');
    await expect(menu.locator('.xk-header-popover-heading')).toHaveCSS('background-image', /linear-gradient/);
    await expect(menu.locator('button:visible').first()).toHaveCSS('background-image', /linear-gradient/);
    if (id === 'sections') await expect(menu.locator('.top-tab-btn.active')).toHaveCSS('background-image', /linear-gradient/);
    await menu.locator('[data-xk-menu-close]').tap();
  }

  await page.locator('.xk-notification-trigger').tap();
  const notification = page.locator('.xk-notification-popover');
  await expect(notification).toHaveCSS('background-image', /linear-gradient/);
  await expect(notification).toHaveCSS('border-radius', '20px');
  await expect(notification.locator('.xk-notification-popover__head')).toHaveCSS('background-image', /linear-gradient/);
  const records = notification.locator('.xk-notification-record:visible');
  const empty = notification.locator('.xk-notification-empty:visible');
  if (await records.count()) await expect(records.first()).toHaveCSS('background-image', /linear-gradient/);
  if (await empty.count()) await expect(empty).toHaveCSS('background-color', /^rgb\(/);
  await notification.screenshot({ path: testInfo.outputPath('panel-notification-glass.png'), animations: 'disabled' });
  await notification.locator('.xk-notification-close').tap();
});

test('mobile workspaces and their main cards share the header width', async ({ page }) => {
  test.setTimeout(75_000);
  await openPanel(page);
  const header = page.locator('.panel-header-shell');
  for (const view of ['mihomo', 'routing', 'xkeen', 'commands', 'xray-logs', 'files']) {
    await selectPanelView(page, view);
    const workspace = page.locator(`#view-${view}`);
    for (const size of [sizes[0], sizes[2]]) {
      await page.setViewportSize(size);
      await settleAnimations(workspace);
      const main = workspace.locator({
        mihomo: '.xk-mihomo-groups-list',
        routing: '.routing-layout',
        xkeen: '.commands-card',
        commands: '.commands-card',
        'xray-logs': '.xk-xlog-card',
        files: '.fm-card',
      }[view]).first();
      await expect(main).toBeVisible();
      const [frame, content] = await Promise.all([header.boundingBox(), main.boundingBox()]);
      expect(Math.abs(content.x - frame.x), view).toBeLessThanOrEqual(1);
      expect(Math.abs(content.x + content.width - frame.x - frame.width), view).toBeLessThanOrEqual(1);
      if (view === 'mihomo' || view === 'routing') {
        const navigation = workspace.locator(view === 'mihomo' ? '.xk-mihomo-workspace-tabs' : '.xk-routing-mobile-nav');
        await expect(navigation).toBeVisible();
        const bar = await navigation.boundingBox();
        expect(bar.x, view).toBeCloseTo(frame.x, 0);
        expect(bar.x + bar.width, view).toBeCloseTo(frame.x + frame.width, 0);
      }
    }
  }
});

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

test('phone Mihomo parameters use 44px controls in both themes and orientations', async ({ page }) => {
  test.setTimeout(90_000);
  await openPanel(page, { dns_query: true });
  const menu = page.locator('#xk-mihomo-parameters-menu');
  for (const glass of [false, true]) {
    await page.evaluate(glass => document.documentElement.toggleAttribute('data-xk-liquid-glass', glass), glass);
    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
      for (const size of sizes) {
        await page.setViewportSize(size);
        await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').tap();
        await expect(menu).toBeVisible();
        await settleAnimations(menu);
        const [row, ip, dns] = await Promise.all(['.xk-mihomo-operator-actions', '#mihomo-clash-egress-toggle', '#mihomo-clash-dns-toggle']
          .map(selector => menu.locator(selector).boundingBox()));
        expect(ip.x).toBeCloseTo(row.x, 0);
        expect(ip.y).toBeCloseTo(dns.y, 0);
        expect(ip.width).toBeCloseTo(dns.width, 0);
        expect(dns.x + dns.width).toBeCloseTo(row.x + row.width, 0);
        for (const control of await menu.locator('button:not([data-xk-menu-close]):visible, select:visible, .dt-switch:visible').all()) {
          await expect(control).toHaveCSS('height', '44px');
        }
        const [led, status] = await Promise.all([
          menu.locator('.xk-mihomo-status-led').boundingBox(),
          menu.locator('#mihomo-clash-status-label').boundingBox(),
        ]);
        expect(led.y + led.height / 2).toBeCloseTo(status.y + status.height / 2, 0);
        const [frame, nav] = await Promise.all([
          menu.boundingBox(), page.locator('.xk-mihomo-workspace-tabs').boundingBox(),
        ]);
        expect(frame.y + frame.height).toBeLessThanOrEqual(nav.y);
        await menu.evaluate(el => { el.scrollTop = el.scrollHeight; });
        await menu.locator('[data-xk-menu-close]').tap();
        await expect(menu).toBeHidden();
      }
    }
  }
});

test('phone Xray and Mihomo log menus use uniform 44px action rows', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await openPanel(page);
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  for (const engine of ['mihomo', 'xray']) {
    await selectPanelView(page, engine === 'mihomo' ? 'mihomo' : 'xray-logs');
    if (engine === 'mihomo') await page.locator('#mihomo-clash-tab-logs').tap();
    const details = page.locator(engine === 'mihomo' ? '#mihomo-clash-logs .xk-xlog-menu' : '#xray-log-more');
    const menu = details.locator('.xk-xlog-menu-panel');
    for (const glass of [false, true]) {
      await page.evaluate(glass => document.documentElement.toggleAttribute('data-xk-liquid-glass', glass), glass);
      for (const size of sizes) {
        await page.setViewportSize(size);
        await details.locator('summary').tap();
        await expect(menu).toBeVisible();
        await settleAnimations(menu);
        const rows = menu.locator('.xk-xlog-menu-item:visible, .xk-xlog-run > button:visible');
        for (const row of await rows.all()) await expect(row).toHaveCSS('height', '44px');
        const heading = menu.locator('.xk-header-popover-heading');
        const close = heading.locator('[data-xk-menu-close]');
        await expect(close).toHaveCSS('height', '32px');
        if (engine === 'mihomo') {
          const fullscreen = heading.locator('#mihomo-log-fullscreen');
          await expect(fullscreen).toBeVisible();
          const [fullBox, closeBox, copy, clear] = await Promise.all([
            fullscreen.boundingBox(), close.boundingBox(),
            menu.locator('#mihomo-clash-logs-copy').boundingBox(),
            menu.locator('#mihomo-clash-logs-clear').boundingBox(),
          ]);
          expect(fullBox).toMatchObject({ width: 32, height: 32, y: closeBox.y });
          expect(fullBox.x + fullBox.width).toBeLessThanOrEqual(closeBox.x);
          expect(copy.y).toBeCloseTo(clear.y, 0);
          expect(copy.width).toBeCloseTo(clear.width, 0);
          expect(copy.x + copy.width).toBeLessThanOrEqual(clear.x);
        }
        const scroller = engine === 'xray' ? menu.locator('.xk-xlog-menu-scroll') : menu;
        expect(await scroller.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        if (glass && size.width === 393) await page.screenshot({ path: testInfo.outputPath(`${engine}-logs-menu-mobile-glass.png`) });
        await scroller.evaluate(el => el.scrollTop = el.scrollHeight);
        const [last, frame] = await Promise.all([rows.last().boundingBox(), menu.boundingBox()]);
        expect(last.y + last.height).toBeLessThanOrEqual(frame.y + frame.height + 1);
        await close.tap();
        await expect(menu).toBeHidden();
        if (engine === 'mihomo' && glass && size.width === 393) {
          for (const pressed of ['true', 'false']) {
            await details.locator('summary').tap();
            const fullscreen = heading.locator('#mihomo-log-fullscreen');
            await fullscreen.tap();
            await expect(fullscreen).toHaveAttribute('aria-pressed', pressed);
            await expect(menu).toBeHidden();
          }
        }
      }
    }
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
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.route('**/api/mihomo/clash/dns/query?**', route => route.fulfill({ json: { ok: true, rcode_name: 'NOERROR', answers: [{ data: '2001:db8::1', type: 'AAAA', ttl: 60 }] } }));
  await openPanel(page, { dns_query: true, dns_flush: true, fake_ip_flush: true });
  await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').tap();
  await page.locator('#mihomo-clash-dns-toggle').tap();
  // Close the parameters popover so it does not cover the diagnostics controls.
  await page.locator('#xk-mihomo-parameters-menu [data-xk-menu-close]').tap();
  const diagnostics = page.locator('#mihomo-clash-dns-diagnostics');
  await expect(diagnostics).toBeVisible();
  await expect(diagnostics).toHaveCSS('background-image', /linear-gradient/);
  await diagnostics.locator('select').selectOption('CNAME');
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
