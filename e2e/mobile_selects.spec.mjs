import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';
import { checkMobilePicker } from './mobile_picker_support.mjs';
import { installIdleLifecycleRoutes } from './modules_manager_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const sizes = [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }];
const fragments = [
  '04_outbounds.cdn.pecan.run.json',
  '04_outbounds.cp.landing-cz.rfid-technologies.org.json',
  `04_outbounds.${'very-long-subscription-domain.'.repeat(8)}json`,
];

test('mobile picker themes on the panel', async ({ page }, testInfo) => {
  const config = { ok: true, file: fragments[0], config: { outbounds: [] }, text: '{"outbounds":[]}', url: '' };
  await page.route('**/api/outbounds', r => r.fulfill({ json: config }));
  await page.route('**/api/outbounds?*', r => r.fulfill({ json: config }));
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await expect(page.locator('#view-routing')).toHaveClass(/xk-routing-mobile-ready/);
  await page.locator('[data-routing-mobile-tab="outbounds"]').click();
  await checkMobilePicker(page, testInfo, 'panel', page.locator('#outbounds-proto'));
});

test('mobile picker themes in DevTools', async ({ page }, testInfo) => {
  await page.goto('/devtools');
  await expect(page.locator('.dt-env-group-toggle').first()).toBeVisible();
  const card = page.locator('#dt-ui-prefs-card');
  if (!await card.evaluate(el => el.open)) await card.locator('summary').first().click();
  await checkMobilePicker(page, testInfo, 'devtools', card.locator('#dt-typo-family'));
});

test('mobile picker themes in the module manager', async ({ page }, testInfo) => {
  await installIdleLifecycleRoutes(page);
  await page.goto('/modules');
  const menu = page.locator('.modules-tile-menu:has(.modules-tile-menu-item + .modules-tile-menu-item)').first();
  await checkMobilePicker(page, testInfo, 'modules', menu.locator('summary'), menu.locator('.modules-tile-menu-panel'));
});

async function checkSelect(page, select) {
  const indicator = await select.evaluate(el => {
    const icon = getComputedStyle(el, '::picker-icon');
    return { background: getComputedStyle(el).backgroundImage, size: getComputedStyle(el).backgroundSize, native: icon.display };
  });
  expect(indicator.background).toContain('data:image/svg+xml');
  expect(indicator.size).toBe('14px 14px');
  expect(indicator.native).toBe('none');
  await select.click();
  await expect(select).toHaveCSS('appearance', 'base-select');
  expect(await select.evaluate(el => el.matches(':open'))).toBe(true);
  await settleAnimations(select);
  const picker = await select.evaluate(el => {
    const css = getComputedStyle(el, '::picker(select)');
    const header = document.querySelector('.panel-header-shell').getBoundingClientRect();
    return { position: css.position, left: css.left, right: css.right, top: parseFloat(css.top),
      expectedTop: Math.max(12, Math.round(header.bottom + 8)) };
  });
  expect(picker).toMatchObject({ position: 'fixed', left: '4px', right: '4px', top: picker.expectedTop });
  const options = await select.evaluate(el => [...el.options].filter(option => option.getBoundingClientRect().height).map(option => {
    const range = document.createRange();
    range.selectNodeContents(option);
    return { label: option.textContent, box: option.getBoundingClientRect().toJSON(), text: [...range.getClientRects()].map(rect => rect.toJSON()) };
  }));
  expect(options.length).toBeGreaterThan(0);
  for (const { box, text } of options) {
    expect(box.width).toBeGreaterThanOrEqual(page.viewportSize().width - 40);
    expect(box.left).toBeGreaterThanOrEqual(0);
    expect(box.right).toBeLessThanOrEqual(page.viewportSize().width);
    for (const rect of text) {
      expect(rect.left).toBeGreaterThanOrEqual(box.left - 1);
      expect(rect.right).toBeLessThanOrEqual(box.right + 1);
    }
  }
  expect(Math.min(...options.map(({ box }) => box.top))).toBeLessThanOrEqual(picker.top + 8);
  return options;
}

for (const theme of ['dark', 'light']) {
  test(`phone outbound hints align by row and their help stays readable in ${theme}`, async ({ page }, testInfo) => {
    const config = { ok: true, file: fragments[0], config: { outbounds: [] }, text: '{"outbounds":[]}', url: '' };
    await page.route('**/api/outbounds', r => r.fulfill({ json: config }));
    await page.route('**/api/outbounds?*', r => r.fulfill({ json: config }));
    await page.goto('/');
    await selectPanelView(page, 'routing');
    await expect(page.locator('#view-routing')).toHaveClass(/xk-routing-mobile-ready/);
    await page.locator('[data-routing-mobile-tab="outbounds"]').click();
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    const hints = page.locator('#outbounds-body .outbounds-hints');
    const help = hints.locator('.outbounds-help-popover');
    for (const size of sizes) {
      await page.setViewportSize(size);
      await hints.scrollIntoViewIfNeeded();
      const controls = await hints.locator('select, summary').evaluateAll(elements => elements.map(el => el.getBoundingClientRect().toJSON()));
      expect(controls).toHaveLength(4);
      const [protocol, transport, security, info] = controls;
      const rows = size.width <= 440 ? [[protocol, info], [transport, security]] : [controls];
      if (rows.length === 2) expect(transport.top).toBeGreaterThan(protocol.bottom);
      for (const row of rows) {
        expect(Math.max(...row.map(box => box.bottom)) - Math.min(...row.map(box => box.bottom))).toBeLessThanOrEqual(1);
        for (let i = 1; i < row.length; i++) expect(row[i].left).toBeGreaterThanOrEqual(row[i - 1].right);
      }
      await help.locator('summary').click();
      await expect(help).toHaveAttribute('open', '');
      await settleAnimations(help);
      const panel = help.locator('.outbounds-help-panel');
      const layout = await panel.evaluate(el => {
        const box = el.getBoundingClientRect();
        const header = document.querySelector('.panel-header-shell').getBoundingClientRect();
        const center = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
        return { box: box.toJSON(), top: Math.max(12, Math.round(header.bottom + 8)),
          overflow: el.scrollWidth > el.clientWidth + 1, onTop: el.contains(center) };
      });
      expect(layout.overflow).toBe(false);
      expect(layout.onTop).toBe(true);
      expect(layout.box.left).toBeGreaterThanOrEqual(0);
      expect(layout.box.right).toBeLessThanOrEqual(size.width);
      expect(layout.box.top).toBeCloseTo(layout.top, 0);
      expect(layout.box.bottom).toBeLessThanOrEqual(size.height);
      if (size.width === 393) await page.screenshot({ path: testInfo.outputPath(`outbounds-help-${theme}.png`) });
      await page.keyboard.press('Escape');
      await expect(help).not.toHaveAttribute('open', '');
    }
  });

  test(`phone TCP and proxy controls stay aligned in ${theme}`, async ({ page }, testInfo) => {
    const nodes = ['tcp', 'xhttp'].map((transport, index) => ({ key: `node-${index}`, name: `Server ${index + 1}`, tag: `proxy-${index}`, protocol: 'vless', transport, security: 'tls', host: 'example.test', port: 443 }));
    const config = { ok: true, file: fragments[0], text: '// Generated by XKeen UI (outbounds pool)', config: { outbounds: [{ protocol: 'vless', tag: 'proxy' }] }, url: '' };
    await page.route('**/api/outbounds/fragments', r => r.fulfill({ json: { ok: true, current: fragments[0], items: [{ name: fragments[0] }] } }));
    await page.route('**/api/outbounds', r => r.fulfill({ json: config }));
    await page.route('**/api/outbounds?*', r => r.fulfill({ json: config }));
    await page.route('**/api/xray/outbounds/nodes**', r => r.fulfill({ json: { ok: true, nodes } }));
    await page.goto('/');
    await selectPanelView(page, 'routing');
    await expect(page.locator('#view-routing')).toHaveClass(/xk-routing-mobile-ready/);
    await page.locator('[data-routing-mobile-tab="outbounds"]').click();
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    const toolbar = page.locator('.xk-outbounds-probe-toolbar');
    await expect(toolbar).toBeVisible();
    await expect(page.locator('#outbounds-nodes-summary')).toHaveText('2');
    const modeSwitch = toolbar.locator('#outbounds-nodes-probe-mode');
    for (const glass of [false, true]) {
      await page.evaluate(glass => document.documentElement.toggleAttribute('data-xk-liquid-glass', glass), glass);
      for (const size of sizes) {
        await page.setViewportSize(size);
        await expect(modeSwitch).toHaveCSS('border-top-width', '1px');
        for (const mode of ['tcp', 'proxy']) {
          const button = toolbar.locator(`[data-probe-mode="${mode}"]`);
          await button.click();
          await expect(button).toHaveAttribute('aria-pressed', 'true');
          const layout = await toolbar.evaluate(el => {
            const frame = el.getBoundingClientRect();
            const header = el.parentElement.getBoundingClientRect();
            const controls = [...el.querySelectorAll('button, #outbounds-nodes-summary')].map(control => {
              const box = control.getBoundingClientRect();
              const range = document.createRange();
              range.selectNodeContents(control);
              const content = control.querySelector('svg')?.getBoundingClientRect() || range.getBoundingClientRect();
              return { width: box.width, height: box.height, center: box.y + box.height / 2, fits: box.left >= frame.left && box.right <= frame.right && box.top >= frame.top && box.bottom <= frame.bottom, centered: Math.abs(content.y + content.height / 2 - box.y - box.height / 2) };
            });
            const edgeDifference = Math.max(Math.abs(frame.left - header.left), Math.abs(frame.right - header.right));
            return { edgeDifference, controls };
          });
          const { controls } = layout;
          expect(controls).toHaveLength(4);
          expect(layout.edgeDifference).toBeLessThanOrEqual(1);
          expect(controls.every(control => control.height === 32 && control.fits && control.centered <= 2)).toBe(true);
          expect(Math.max(...controls.map(control => control.center)) - Math.min(...controls.map(control => control.center))).toBeLessThanOrEqual(1);
          const [tcp, proxy, ping, summary] = controls;
          expect(tcp.width).toBeCloseTo(proxy.width, 0);
          expect(ping.width).toBeCloseTo(summary.width, 0);
        }
        if (size.width === 393) await toolbar.screenshot({ path: testInfo.outputPath(`outbounds-probe-${theme}${glass ? '-glass' : ''}.png`) });
      }
    }
  });

  test(`phone file selectors wrap long filenames inside the screen in ${theme}`, async ({ page }, testInfo) => {
    await page.route('**/api/outbounds/fragments', r => r.fulfill({ json: { ok: true, current: fragments[0], items: fragments.map(name => ({ name })) } }));
    const config = { ok: true, file: fragments[0], config: { outbounds: [] }, text: '{"outbounds":[]}', url: '' };
    await page.route('**/api/outbounds', r => r.fulfill({ json: config }));
    await page.route('**/api/outbounds?*', r => r.fulfill({ json: config }));
    await page.goto('/');
    await selectPanelView(page, 'routing');
    await expect(page.locator('#view-routing')).toHaveClass(/xk-routing-mobile-ready/);
    await page.locator('[data-routing-mobile-tab="outbounds"]').click();
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    const select = page.locator('#outbounds-fragment-select');
    await expect(select.locator('option').filter({ hasText: fragments[2] })).toHaveCount(1);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await settleAnimations(page.locator('.panel-header-shell'));
      const options = await checkSelect(page, select);
      expect(options.find(option => option.label === fragments[2]).text.length).toBeGreaterThan(1);
      if (size.width === 393) await page.screenshot({ path: testInfo.outputPath(`outbounds-picker-${theme}.png`) });
      await select.locator('option').filter({ hasText: fragments[1] }).click();
      await expect(select).toHaveValue(fragments[1]);
      await expect(page.locator('#view-routing')).toBeVisible();
      if (size.width === 393) await page.screenshot({ path: testInfo.outputPath(`outbounds-selects-${theme}.png`) });
      await page.locator('#outbounds-url').fill('vless://11111111-1111-4111-8111-111111111111@example.test:443?type=tcp&security=tls#mobile');
      for (const id of ['outbounds-proto', 'outbounds-type', 'outbounds-security']) {
        await checkSelect(page, page.locator(`#${id}`));
        await page.keyboard.press('Escape');
      }
    }
  });

  test(`phone Mihomo selects show one chevron and bounded options in ${theme}`, async ({ page }, testInfo) => {
    await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: {
      ...statusPayload(), capabilities: { ...statusPayload().capabilities, runtime_mode_switch: true },
    } }));
    await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await expect(page.locator('.xk-mihomo-picker-trigger').first()).toBeVisible();
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    const parameters = page.locator('#xk-mihomo-parameters-menu');
    for (const size of sizes) {
      await page.setViewportSize(size);
      await settleAnimations(page.locator('.panel-header-shell'));
      await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').click();
      await expect(parameters).toBeVisible();
      await expect(parameters.locator('.xk-mihomo-select-field > .xk-disclosure-chevron')).toHaveCount(2);
      for (const icon of await parameters.locator('.xk-mihomo-select-field > .xk-disclosure-chevron').all()) await expect(icon).toBeHidden();
      for (const id of ['mihomo-clash-groups-sort', 'mihomo-clash-latency-preset']) {
        const select = page.locator(`#${id}`);
        await checkSelect(page, select);
        await select.locator('option:checked').click();
        await expect(parameters).toBeVisible();
      }
      if (size.width === 393) await parameters.screenshot({ path: testInfo.outputPath(`mihomo-selects-${theme}.png`) });
      await parameters.locator('[data-xk-menu-close]').click();
    }
  });
}
