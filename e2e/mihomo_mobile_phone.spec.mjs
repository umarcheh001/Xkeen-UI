import { devices } from '@playwright/test';
import { test, expect, openMihomoConfig, selectPanelView, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], deviceScaleFactor: 1.5, viewport: { width: 393, height: 700 } });

function phoneGroups(count = 33) {
  const payload = groupsPayload();
  const base = payload.groups[0];
  const nodes = Array.from({ length: count }, (_, i) => ({
    ...base.nodes[0], name: `🇩🇪 [DE] reality-server-with-a-long-name-${i}`, delay_ms: 80 + i,
  }));
  payload.groups = [
    { ...base, name: 'Smart', type: 'Smart', icon: '', nodes: nodes.slice(0, 4), now: nodes[0].name },
    { ...base, name: 'YouTube', icon: '', nodes, now: nodes[0].name },
  ];
  return payload;
}

async function openPhone(page, payload) {
  await page.route('**/api/system/resources', r => r.fulfill({ json: { ok: true, cpu: { percent: 100 }, memory: { percent: 100 } } }));
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: { ...statusPayload(), capabilities: { ...statusPayload().capabilities, connections_snapshot: true, connections_stream: false } } }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: payload }));
  await page.route('**/api/mihomo/clash/smart/weights', r => r.fulfill({ json: { ok: true, weights: { Smart: [{ name: payload.groups[0].nodes[0].name, rank: 'best', weight: 75 }] } } }));
  await page.route('**/api/mihomo/clash/connections', r => r.fulfill({ json: { ok: true, schema_version: 1, total_connections: 1, connections: [{ id: 'phone-connection', metadata: { host: 'example.test', destination_port: '443', source_ip: '192.168.1.80', network: 'tcp' }, start: new Date().toISOString(), download: 1024, upload: 512, chains: ['DIRECT'] }], capabilities: { connections_stream: false } } }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('[data-group-name="YouTube"]')).toBeVisible();
}

test('Mihomo mobile screens match the configuration header and gap', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openPhone(page, phoneGroups());
  const header = page.locator('.panel-header-shell');
  const config = page.locator('#mihomo-clash-panel-config > .card:has(> #mihomo-body)');
  const screens = {
    connections: '.xk-mihomo-connections-view-tabs',
    rules: '.xk-mihomo-rules-views',
    logs: '#mihomo-clash-logs .xk-xlog-head',
  };
  for (const viewport of [{ width: 320, height: 700 }, { width: 393, height: 700 }, { width: 900, height: 360 }]) {
    await page.setViewportSize(viewport);
    await openMihomoConfig(page);
    await expect(config).toBeVisible();
    const radius = await header.evaluate(el => getComputedStyle(el).borderRadius);
    const [headerBox, configBox] = await Promise.all([header.boundingBox(), config.boundingBox()]);
    const gap = configBox.y - headerBox.y - headerBox.height;
    expect(gap).toBeCloseTo(6, 0);

    for (const [screen, selector] of Object.entries(screens)) {
      await page.locator(`#mihomo-clash-tab-${screen}`).click();
      const controls = page.locator(selector);
      await expect(controls).toBeVisible();
      await settleAnimations(controls);
      await expect(header).toHaveCSS('border-radius', radius);
      const [currentHeader, row] = await Promise.all([header.boundingBox(), controls.boundingBox()]);
      expect(row.y - currentHeader.y - currentHeader.height, screen).toBeCloseTo(gap, 0);
      if (viewport.width === 393) await page.screenshot({ path: testInfo.outputPath(`mihomo-header-${screen}.png`) });
    }
  }
});

test('Mihomo phone screens share the page background in the ordinary theme', async ({ page }, testInfo) => {
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-theme', 'dark');
    localStorage.setItem('xkeen-liquid-glass', '0');
  });
  const payload = phoneGroups();
  payload.groups.push(...Array.from({ length: 10 }, (_, index) => ({
    ...payload.groups[1], name: 'Proxy group ' + (index + 1),
  })));
  await openPhone(page, payload);
  const runtime = page.locator('#mihomo-clash-runtime');
  await expect(page.locator('html')).not.toHaveAttribute('data-xk-liquid-glass', '');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(13, 15, 19)');
  for (const screen of ['control', 'connections', 'rules', 'logs', 'diagnostics']) {
    await page.locator('#mihomo-clash-tab-' + screen).click();
    await expect(runtime).toBeVisible();
    await expect(runtime).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expect(runtime).toHaveCSS('background-image', 'none');
  }
  await page.locator('#mihomo-clash-tab-control').tap();
  await expect(runtime).toHaveAttribute('data-mihomo-clash-state', 'ready');
  await expect(page.locator('#mihomo-clash-groups')).toHaveAttribute('aria-busy', 'false');
  await page.locator('[data-group-name="Proxy group 10"]').scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath('mihomo-phone-dark-page-background.png') });
  await page.setViewportSize({ width: 900, height: 360 });
  await expect(runtime).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
});

test('Mihomo selectors do not retain hover highlighting on phones', async ({ page }) => {
  await openPhone(page, phoneGroups());
  const group = page.locator('[data-group-name="YouTube"]');
  const head = group.locator('.xk-mihomo-group-head');
  const trigger = group.locator('.xk-mihomo-picker-trigger');
  const picker = page.locator('.xk-mihomo-picker-popover:modal');
  for (const glass of [false, true]) {
    await page.evaluate(glass => document.documentElement.toggleAttribute('data-xk-liquid-glass', glass), glass);
    for (const viewport of [{ width: 393, height: 700 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(viewport);
      await head.hover();
      await expect(head).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
      await trigger.hover();
      await expect(trigger).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
      await expect(trigger).toHaveCSS('border-top-color', 'rgba(0, 0, 0, 0)');
      await trigger.tap();
      await expect(picker).toBeVisible();
      // The trigger is already visible behind the fading modal before it
      // gets replaced by the collapsed card.
      await expect(trigger).toHaveAttribute('aria-expanded', 'true');
      await expect(trigger).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
      await expect(trigger).toHaveCSS('border-top-color', 'rgba(0, 0, 0, 0)');
      await picker.locator('[data-mihomo-picker-close]').tap();
      await expect(picker).toBeHidden();
      await expect(trigger).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
      await expect(trigger).toHaveCSS('border-top-color', 'rgba(0, 0, 0, 0)');
    }
  }
});

test('phone picker stays viewport-wide when an open dialog loses its modal state', async ({ page }, testInfo) => {
  const payload = phoneGroups(24);
  payload.groups.push(...['Discord', 'Twitch', 'Reddit', 'Meta'].map(name => ({ ...payload.groups[1], name })));
  await openPhone(page, payload);
  const card = page.locator('[data-group-name="Twitch"]');
  const picker = card.locator('.xk-mihomo-picker-popover');
  for (const [width, glass] of [[393, true], [320, false]]) {
    await page.setViewportSize({ width, height: 700 });
    await page.evaluate(glass => {
      document.documentElement.dataset.theme = glass ? 'dark' : 'light';
      document.documentElement.toggleAttribute('data-xk-liquid-glass', glass);
    }, glass);
    await card.locator('.xk-mihomo-group-head').tap();
    await expect(picker).toBeVisible();
    await settleAnimations(picker);
    const original = await picker.boundingBox();
    expect(original.width).toBeGreaterThanOrEqual(width - 16);
    // Reattaching an open dialog takes it out of the browser's top layer.
    const lostModality = await picker.evaluate((el, moveCard) => {
      const target = moveCard ? el.closest('.xk-mihomo-group') : el;
      const { parentNode, nextSibling } = target;
      target.remove();
      parentNode.insertBefore(target, nextSibling);
      return el.open && !el.matches(':modal');
    }, glass);
    expect(lostModality).toBe(true);
    await expect(picker).toBeVisible();
    await settleAnimations(picker);
    const geometry = await picker.evaluate(el => {
      const box = el.getBoundingClientRect();
      const title = el.querySelector('.xk-mihomo-picker-heading strong');
      const options = el.querySelector('.xk-mihomo-picker-options');
      return { width: box.width, left: box.left, bottom: box.bottom, top: box.top,
        overflow: [el, ...el.children].filter(child => child.scrollWidth > child.clientWidth + 1)
          .map(child => [child.className, child.scrollWidth, child.clientWidth]),
        closeInset: box.right - el.querySelector('[data-mihomo-picker-close]').getBoundingClientRect().right,
        tileInset: box.right - options.children[1].getBoundingClientRect().right,
        titleHeight: title.offsetHeight, listHeight: options.clientHeight,
        scrollable: options.scrollHeight > options.clientHeight, modal: el.matches(':modal') };
    });
    expect(geometry.width).toBeCloseTo(original.width, 0);
    expect(geometry.modal).toBe(true);
    expect(geometry.left).toBeCloseTo(original.x, 0);
    expect(geometry.top).toBeCloseTo(original.y, 0);
    expect(geometry.bottom).toBeLessThanOrEqual(700);
    expect(geometry.overflow).toEqual([]);
    expect(geometry.closeInset).toBeGreaterThanOrEqual(10);
    expect(geometry.tileInset).toBeGreaterThanOrEqual(10);
    expect(geometry.titleHeight).toBeLessThan(30);
    expect(geometry.listHeight).toBeGreaterThan(80);
    expect(geometry.scrollable).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`twitch-picker-${width}.png`) });
    await picker.locator('[data-mihomo-picker-close]').tap();
    await expect(picker).toHaveCount(0);
  }
});

test('phone controller setup actions fill the two-column grid', async ({ page }, testInfo) => {
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: {
    ...statusPayload(), state: 'controller_missing', capabilities: {}, security: { setup_required: true },
  } }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  const card = page.locator('#mihomo-clash-control-state');
  const actions = card.locator('.xk-mihomo-runtime-state-actions');
  const retry = actions.getByRole('button', { name: 'Проверить снова' });
  const setup = actions.getByRole('button', { name: 'Добавить Unix socket' });
  const config = actions.getByRole('button', { name: 'Открыть конфигурацию' });
  await expect(setup).toBeVisible();

  for (const width of [320, 360, 393, 430]) {
    await page.setViewportSize({ width, height: 700 });
    const [grid, left, right, full] = await Promise.all([actions, retry, setup, config].map(el => el.boundingBox()));
    expect(left.y).toBeCloseTo(right.y, 0);
    expect(left.width).toBeCloseTo(right.width, 0);
    expect(left.height).toBeCloseTo(right.height, 0);
    expect(left.x).toBeCloseTo(grid.x, 0);
    expect(right.x + right.width).toBeCloseTo(grid.x + grid.width, 0);
    expect(full.y).toBeGreaterThan(left.y + left.height);
    expect(full.x).toBeCloseTo(grid.x, 0);
    expect(full.width).toBeCloseTo(grid.width, 0);
    if (width === 393) await card.screenshot({ path: testInfo.outputPath('mihomo-controller-actions-phone.png') });
  }
});

test('phone proxy list scrolls by touch with hidden scrollbars', async ({ page, context }) => {
  const payload = phoneGroups();
  const group = payload.groups[1];
  payload.groups.push(...Array.from({ length: 24 }, (_, index) => ({ ...group, name: `Proxy ${index + 1}` })));
  await openPhone(page, payload);
  const workspace = page.locator('#view-mihomo');
  await expect(page.locator('[data-group-name="Proxy 24"]')).toBeAttached();
  await expect(page.locator('html')).toHaveCSS('scrollbar-width', 'none');
  await expect(workspace).toHaveCSS('scrollbar-width', 'none');

  const scrollTop = () => workspace.evaluate(element => element.scrollTop + window.scrollY);
  const initialScroll = await scrollTop();
  const client = await context.newCDPSession(page);
  const { x, y, width, height } = await workspace.boundingBox();
  const start = { x: Math.round(x + width / 2), y: Math.round(y + Math.min(height, 500) - 32) };
  await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [start] });
  for (const distance of [22, 44, 66, 88, 110, 132]) {
    await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: start.x, y: start.y - distance }] });
  }
  await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await client.detach();
  await expect.poll(scrollTop).toBeGreaterThan(initialScroll + 30);

  await page.setViewportSize({ width: 900, height: 360 });
  await expect(workspace).toHaveCSS('scrollbar-width', 'none');
});

test('phone connection summary recovers a missing sprite symbol without a reload', async ({ page }) => {
  // Simulate missing symbols in both the template and JS sprite versions.
  await page.route(/\/static\/icons\/operator\.svg\?v=\w+$/, async route => {
    const response = await route.fetch();
    const body = (await response.text()).replace(/<symbol id="xk-(?:statistics|ping)"[\s\S]*?<\/symbol>/g, '');
    await route.fulfill({ response, body });
  });
  await openPhone(page, phoneGroups());
  const ping = page.locator('#mihomo-clash-test-visible use');
  await expect(ping).toHaveAttribute('href', /&retry=1#xk-ping$/);
  await expect.poll(() => ping.evaluate(use => use.getBBox().width)).toBeGreaterThan(0);
  const toggle = page.locator('#mihomo-clash-connections-summary-toggle');
  for (let i = 0; i < 2; i++) {
    await page.locator('#mihomo-clash-tab-connections').click();
    await expect(toggle).toBeVisible();
    await expect.poll(() => toggle.locator('use').evaluate(use => use.getBBox().width)).toBeGreaterThan(0);
    await expect(toggle.locator('use')).toHaveAttribute('href', /&retry=1#xk-statistics$/);
    await toggle.click();
    await expect(toggle).toHaveAttribute('aria-expanded', String(i === 0));
    await page.locator('#mihomo-clash-tab-control').click();
  }
});

test('phone header stays above controls after scrolling and Smart keeps the same card height', async ({ page }) => {
  await openPhone(page, phoneGroups());
  await expect(page.locator('link[href*="panel-operator.css"]')).toHaveAttribute('href', /v=\d{10,}$/);
  await page.locator('[data-group-name="Smart"] .xk-mihomo-group-head').click();
  await expect(page.locator('.xk-mihomo-picker-heading [data-mihomo-smart-flush]')).toBeVisible();
  await page.locator('[data-mihomo-picker-close]').click();
  await expect(page.locator('#xk-resource-cpu')).toHaveText('100%');
  for (const width of [320, 360, 393, 430]) {
    await page.setViewportSize({ width, height: 700 });
    for (const top of [0, 45, 100]) {
      await page.evaluate(top => window.scrollTo(0, top), top);
      const layout = await page.evaluate(() => {
        const box = selector => document.querySelector(selector).getBoundingClientRect();
        const items = [...document.querySelectorAll('.xk-resource-monitor-item')].map(el => el.getBoundingClientRect());
        return { headerBottom: box('.panel-header-shell').bottom, toolbarTop: box('.xk-mihomo-groups-toolbar').top, smartHeight: box('[data-group-name="Smart"]').height, otherHeight: box('[data-group-name="YouTube"]').height, overflow: document.documentElement.scrollWidth > innerWidth,
          cpuY: items[0].y, ramY: items[1].y, cpuRight: items[0].right, ramLeft: items[1].left,
          brandRight: box('#xk-brand-title').right, resourcesLeft: box('#xk-resource-monitor').left, resourcesRight: box('#xk-resource-monitor').right, bellLeft: box('.xk-notification-trigger').left };
      });
      expect(layout.headerBottom).toBeLessThanOrEqual(layout.toolbarTop);
      expect(Math.abs(layout.smartHeight - layout.otherHeight)).toBeLessThanOrEqual(1);
      expect(layout.overflow).toBe(false);
      expect(layout.cpuY).toBe(layout.ramY);
      expect(layout.cpuRight).toBeLessThanOrEqual(layout.ramLeft);
      expect(layout.brandRight).toBeLessThanOrEqual(layout.resourcesLeft);
      expect(layout.resourcesRight).toBeLessThanOrEqual(layout.bellLeft);
      expect(Math.abs((layout.resourcesLeft + layout.resourcesRight) / 2 - (layout.brandRight + layout.bellLeft) / 2)).toBeLessThanOrEqual(4);
    }
  }
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('[data-connection-id]')).toBeVisible();
  const statistics = page.locator('#mihomo-clash-connections-summary-toggle use');
  await expect(statistics).toHaveAttribute('href', /operator\.svg\?v=[a-f0-9]{12}#xk-statistics$/);
  await expect.poll(() => statistics.evaluate(use => use.getBBox().width)).toBeGreaterThan(0);
  await page.evaluate(() => window.scrollTo(0, 70));
  const spacing = await page.evaluate(() => ({
    headerBottom: document.querySelector('.panel-header-shell').getBoundingClientRect().bottom,
    controlsTop: document.querySelector('.xk-mihomo-connections-view-tabs').getBoundingClientRect().top,
  }));
  expect(spacing.headerBottom).toBeLessThanOrEqual(spacing.controlsTop);
  await page.setViewportSize({ width: 393, height: 580 });
  for (const [pageScroll, workspaceScroll] of [[true, true], [false, true], [true, false]]) {
    for (const sticky of [true, false]) {
      for (const sectionClass of [true, false]) {
        const layout = await page.evaluate(({ pageScroll, workspaceScroll, sticky, sectionClass }) => {
          const body = document.body, view = document.querySelector('#view-mihomo');
          body.classList.toggle('xk-page-scroll-disabled', !pageScroll);
          body.classList.toggle('xk-workspace-scroll-disabled', !workspaceScroll);
          body.classList.toggle('xk-header-sticky', sticky);
          // Initial view restoration must not determine whether the header overlaps controls.
          body.classList.toggle('xk-mihomo-header-active', sectionClass);
          window.scrollTo(0, 70); view.scrollTop = 60;
          const header = document.querySelector('.panel-header-shell').getBoundingClientRect();
          const clip = view.getBoundingClientRect();
          const tools = document.querySelector('.xk-mihomo-connections-view-tabs').getBoundingClientRect();
          return { headerBottom: Math.max(0, header.bottom), toolsTop: Math.max(0, tools.top, clip.top), toolsBottom: Math.min(innerHeight, tools.bottom, clip.bottom) };
        }, { pageScroll, workspaceScroll, sticky, sectionClass });
        if (layout.toolsBottom > layout.toolsTop) expect(layout.headerBottom).toBeLessThanOrEqual(layout.toolsTop);
      }
    }
  }
  await page.evaluate(() => {
    document.body.classList.remove('xk-page-scroll-disabled', 'xk-workspace-scroll-disabled');
    document.body.classList.add('xk-header-sticky', 'xk-mihomo-header-active');
    window.scrollTo(0, 0); document.querySelector('#view-mihomo').scrollTop = 0;
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.locator('.panel-header-shell')).toHaveCSS('position', 'sticky');
});

test('phone selector keeps metadata and ping inside large tiles when the list is long and scrolled', async ({ page }) => {
  await openPhone(page, phoneGroups());
  await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').click();
  const sheet = page.locator('.xk-mihomo-picker-popover');
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const height of [700, 580]) {
      await page.setViewportSize({ width: 393, height });
      await settleAnimations(sheet);
      await sheet.locator('.xk-mihomo-picker-options').evaluate(el => { el.scrollTop = el.scrollHeight; });
      const layout = await sheet.evaluate(el => ({
        top: el.getBoundingClientRect().top,
        bottom: el.getBoundingClientRect().bottom,
        headerBottom: document.querySelector('.panel-header-shell').getBoundingClientRect().bottom,
        scrollable: el.querySelector('.xk-mihomo-picker-options').scrollHeight > el.querySelector('.xk-mihomo-picker-options').clientHeight,
        tiles: [...el.querySelectorAll('.xk-mihomo-picker-option')].map(tile => {
          const box = tile.getBoundingClientRect(), meta = tile.querySelector('.xk-mihomo-picker-node-copy small').getBoundingClientRect(), ping = tile.querySelector('.xk-mihomo-node-probe').getBoundingClientRect();
          return { height: box.height, top: box.top, bottom: box.bottom, metaTop: meta.top, metaBottom: meta.bottom, pingBottom: ping.bottom, metaRight: meta.right, pingLeft: ping.left };
        }),
      }));
      expect(layout.top).toBeCloseTo(Math.max(12, Math.round(layout.headerBottom + 8)), 0);
      expect(layout.bottom).toBeCloseTo(height - 84, 0);
      expect(layout.scrollable).toBe(true);
      for (const tile of layout.tiles) {
        expect(tile.height).toBeGreaterThanOrEqual(80);
        expect(tile.metaTop).toBeGreaterThanOrEqual(tile.top);
        expect(tile.metaBottom).toBeLessThanOrEqual(tile.bottom);
        expect(tile.pingBottom).toBeLessThanOrEqual(tile.bottom);
        expect(tile.metaRight).toBeLessThanOrEqual(tile.pingLeft);
      }
    }
    await page.screenshot({ path: `.tmp/mihomo-phone-selector-${theme}.png` });
  }
});

test('short Smart selector opens near the top with centered outlined header buttons', async ({ page }) => {
  await openPhone(page, phoneGroups());
  await page.locator('[data-group-name="Smart"] .xk-mihomo-group-head').click();
  const sheet = page.locator('.xk-mihomo-picker-popover:modal');
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const viewport of [{ width: 320, height: 580 }, { width: 393, height: 700 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(viewport);
      await settleAnimations(sheet);
      const layout = await sheet.evaluate(el => ({
        ...el.getBoundingClientRect().toJSON(),
        headerBottom: document.querySelector('.panel-header-shell').getBoundingClientRect().bottom,
        buttons: [...el.querySelectorAll('.xk-mihomo-picker-heading > button')].map(button => {
          const box = button.getBoundingClientRect(), icon = button.querySelector('svg').getBoundingClientRect();
          return { width: box.width, height: box.height, border: getComputedStyle(button).borderTopWidth,
            dx: (box.left + box.right - icon.left - icon.right) / 2, dy: (box.top + box.bottom - icon.top - icon.bottom) / 2 };
        }),
      }));
      expect(layout.top).toBeCloseTo(Math.max(12, Math.round(layout.headerBottom + 8)), 0);
      expect(layout.bottom).toBeLessThanOrEqual(viewport.height - 8);
      expect(layout.height).toBeLessThan(400);
      for (const button of layout.buttons) {
        expect(button.border).toBe('1px');
        expect(button.width).toBe(32);
        expect(button.height).toBe(32);
        expect(Math.abs(button.dx)).toBeLessThan(1);
        expect(Math.abs(button.dy)).toBeLessThan(1);
      }
    }
    await page.setViewportSize({ width: 393, height: 700 });
    await page.screenshot({ path: `.tmp/mihomo-smart-selector-${theme}.png` });
  }
  await sheet.locator('[data-mihomo-picker-close]').tap();
  await expect(sheet).toHaveCount(0);
});

test('compact header frame contains its controls when the viewport or workspace height is constrained', async ({ page }) => {
  await openPhone(page, phoneGroups());
  await expect(page.locator('#xk-resource-cpu')).toHaveText('100%');
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const viewport of [{ width: 393, height: 700 }, { width: 320, height: 580 }, { width: 393, height: 260 }, { width: 720, height: 260 }]) {
      await page.setViewportSize(viewport);
      for (const [pageScroll, workspaceScroll] of [[true, true], [false, true], [true, false]]) {
        await page.evaluate(({ pageScroll, workspaceScroll }) => {
          document.body.classList.toggle('xk-page-scroll-disabled', !pageScroll);
          document.body.classList.toggle('xk-workspace-scroll-disabled', !workspaceScroll);
          window.scrollTo(0, 0); document.querySelector('#view-mihomo').scrollTop = 0;
        }, { pageScroll, workspaceScroll });
        const layout = await page.locator('.panel-header-shell').evaluate(header => {
          const frame = header.getBoundingClientRect(), main = header.querySelector('.header-main').getBoundingClientRect();
          return {
            frame: frame.toJSON(), main: main.toJSON(),
            controls: [...header.querySelectorAll('#xk-brand-title, #xk-resource-monitor, .xk-header-sections-trigger, .xk-notification-trigger, .xk-header-panel-trigger')].map(el => ({ name: el.id || el.getAttribute('aria-label'), ...el.getBoundingClientRect().toJSON() })),
          };
        });
        expect(layout.main.top).toBeGreaterThanOrEqual(layout.frame.top);
        expect(layout.main.bottom, JSON.stringify({ viewport, pageScroll, workspaceScroll, layout })).toBeLessThanOrEqual(layout.frame.bottom);
        for (const control of layout.controls) {
          expect(control.top).toBeGreaterThanOrEqual(layout.frame.top);
          expect(control.bottom, control.name).toBeLessThanOrEqual(layout.frame.bottom);
        }
      }
    }
  }
});

test('phone rotation keeps navigation, header menus and server selection usable in landscape', async ({ page }) => {
  test.setTimeout(60_000);
  await page.setViewportSize({ width: 900, height: 360 });
  const payload = phoneGroups();
  payload.groups.push(...['Discord', 'Twitch', 'Meta', 'Spotify'].map(name => ({ ...payload.groups[1], name })));
  await openPhone(page, payload);
  await expect(page.locator('#xk-resource-cpu')).toHaveText('100%');
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const viewport of [{ width: 900, height: 360 }, { width: 393, height: 700 }, { width: 780, height: 320 }, { width: 1024, height: 400 }]) {
      await page.setViewportSize(viewport);
      await expect(page.locator('.xk-mihomo-workspace-tabs')).toHaveCSS('position', 'fixed');
      await expect(page.locator('.xk-mihomo-groups-toolbar > .xk-mihomo-groups-search')).toBeVisible();
      const layout = await page.evaluate(() => {
        const box = s => document.querySelector(s).getBoundingClientRect().toJSON();
        return { frame: box('.panel-header-shell'), main: box('.header-main'), toolbar: box('.xk-mihomo-groups-toolbar'), nav: box('.xk-mihomo-workspace-tabs'), brand: box('#xk-brand-title'), resources: box('#xk-resource-monitor'), bell: box('.xk-notification-trigger'),
          overflow: document.documentElement.scrollWidth > innerWidth,
          controls: [...document.querySelectorAll('.header-main > *, .header-main #xk-brand-title, .header-main .xk-resource-monitor, .header-main .xk-header-panel-trigger')].filter(el => el.getBoundingClientRect().height).map(el => el.getBoundingClientRect().toJSON()) };
      });
      expect(layout.main.bottom).toBeLessThanOrEqual(layout.frame.bottom);
      expect(layout.frame.bottom).toBeLessThanOrEqual(layout.toolbar.top);
      expect(layout.toolbar.bottom).toBeLessThan(layout.nav.top);
      expect(layout.nav.bottom).toBeLessThanOrEqual(viewport.height);
      expect(layout.overflow).toBe(false);
      expect((await page.locator('#mihomo-clash-tab-control').boundingBox()).height).toBeGreaterThanOrEqual(40);
      expect(layout.brand.right).toBeLessThanOrEqual(layout.resources.left);
      expect(layout.resources.right).toBeLessThanOrEqual(layout.bell.left);
      for (const control of layout.controls) {
        expect(control.top).toBeGreaterThanOrEqual(layout.frame.top);
        expect(control.bottom).toBeLessThanOrEqual(layout.frame.bottom);
      }
      for (const id of ['sections', 'panel']) {
        await page.locator(`[aria-controls="xk-mihomo-${id}-menu"]`).click();
        const menu = page.locator(`#xk-mihomo-${id}-menu`);
        await expect(menu).toBeVisible();
        const bounds = await menu.boundingBox();
        expect(bounds.y).toBeGreaterThanOrEqual(0);
        expect(bounds.y + bounds.height).toBeLessThanOrEqual(viewport.height);
        await page.keyboard.press('Escape');
      }
      if (viewport.width === 900) await page.screenshot({ path: `.tmp/phone-landscape-${theme}.png` });
    }
    await page.locator('#mihomo-clash-tab-connections').click();
    await expect(page.locator('.xk-mihomo-connections-view-tabs > .xk-mihomo-groups-toolbar')).toBeVisible();
    await expect(page.locator('[data-connection-id]')).toHaveCSS('display', 'grid');
    await expect(page.locator('#mihomo-clash-connections-summary')).toBeHidden();
    await page.locator('#mihomo-clash-tab-control').click();
    await page.setViewportSize({ width: 393, height: 700 });
    await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').click();
    await page.setViewportSize({ width: 900, height: 360 });
    const picker = page.locator('.xk-mihomo-picker-popover:modal');
    await expect(picker).toBeVisible();
    const layout = await picker.evaluate(el => ({
      top: el.getBoundingClientRect().top, bottom: el.getBoundingClientRect().bottom,
      listHeight: el.querySelector('.xk-mihomo-picker-options').clientHeight,
      tileHeight: el.querySelector('.xk-mihomo-picker-option').getBoundingClientRect().height,
    }));
    expect(layout.top).toBeGreaterThanOrEqual(0);
    expect(layout.bottom).toBeLessThanOrEqual(360);
    expect(layout.listHeight).toBeGreaterThanOrEqual(80);
    expect(layout.tileHeight).toBeGreaterThanOrEqual(80);
    await page.screenshot({ path: `.tmp/phone-landscape-picker-${theme}.png` });
    await picker.locator('[data-mihomo-picker-close]').click();
    await expect(picker).toHaveCount(0);
  }
});

test('phone ping all replaces the clock with one centered spinner', async ({ page }, testInfo) => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/mihomo/clash/delay', async r => {
    await held;
    await r.fulfill({ json: { ok: true, results: [{ name: r.request().postDataJSON().name, delay_ms: 42 }] } });
  });
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openPhone(page, phoneGroups(3));
  const ping = page.locator('#mihomo-clash-test-visible');
  const icon = ping.locator('.xk-action-icon');
  const spinner = ping.locator('.xk-mihomo-delay-spinner');
  await expect(icon).toBeVisible();
  await ping.click();
  try {
    await expect(ping).toHaveAttribute('aria-busy', 'true');
    await expect(icon).toBeHidden();
    await expect(spinner).toBeVisible();
    const box = await ping.boundingBox();
    const spin = await spinner.boundingBox();
    expect(spin.x + spin.width / 2).toBeCloseTo(box.x + box.width / 2, 0);
    expect(spin.y + spin.height / 2).toBeCloseTo(box.y + box.height / 2, 0);
    await page.screenshot({ path: testInfo.outputPath('ping-all-mobile.png') });
  } finally { release(); }
  await expect(ping).toBeEnabled();
  await expect(spinner).toHaveCount(0);
  await expect(icon).toBeVisible();
});

test('phone ping keeps the last server visible as the result opens', async ({ page }, testInfo) => {
  const payload = phoneGroups(22);
  payload.groups[1].nodes.at(-1).name = '🇵🇱 Польша ab45';
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.route('**/api/mihomo/clash/delay', route => route.fulfill({
    json: { ok: true, results: [{ name: route.request().postDataJSON().name, delay_ms: 0 }] },
  }));
  await openPhone(page, payload);
  await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').tap();
  const picker = page.locator('.xk-mihomo-picker-popover:modal');
  const list = picker.locator('.xk-mihomo-picker-options');
  const tile = list.locator('.xk-mihomo-picker-option').last();
  await settleAnimations(picker);
  await list.evaluate(el => el.scrollTo({ top: el.scrollHeight, behavior: 'instant' }));
  await expect(tile).toBeInViewport({ ratio: 1 });
  await tile.locator('.xk-mihomo-node-probe').tap();
  await expect(picker.locator('.xk-mihomo-picker-delay-summary')).toContainText('Без ответа: 1');
  await settleAnimations(picker);
  const gap = await tile.evaluate(el => el.parentElement.getBoundingClientRect().bottom - el.getBoundingClientRect().bottom);
  expect(gap).toBeGreaterThanOrEqual(10);
  await page.screenshot({ path: testInfo.outputPath('poland-ping.png') });
});

test('phone cancelling a server switch returns to the tile without opening search', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openPhone(page, phoneGroups(24));
  await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').tap();
  const picker = page.locator('.xk-mihomo-picker-popover:modal');
  const list = picker.locator('.xk-mihomo-picker-options');
  const search = picker.locator('[data-mihomo-picker-search]');
  const choice = list.locator('[data-mihomo-group-select]').last();
  const confirm = page.locator('#confirm-modal');
  await search.fill('reality');
  await settleAnimations(picker);
  const scroll = await list.evaluate(el => {
    el.scrollTo({ top: el.scrollHeight, behavior: 'instant' });
    return el.scrollTop;
  });
  expect(scroll).toBeGreaterThan(0);
  const selected = await list.locator('[aria-selected="true"]').getAttribute('data-node');
  await page.evaluate(() => {
    window.searchFocusedOnCancel = false;
    document.addEventListener('focusin', event => {
      if (event.target.matches('[data-mihomo-picker-search]')) window.searchFocusedOnCancel = true;
    });
  });
  for (const [theme, dismiss] of [['dark', 'cancel'], ['light', 'close']]) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    await choice.tap();
    await expect(confirm).toBeVisible();
    await settleAnimations(confirm);
    await expect(confirm.locator('.modal-content')).toHaveCSS('border-radius', '16px');
    for (const selector of ['.modal-content', '.modal-actions', '#confirm-modal-cancel-btn']) {
      await expect(confirm.locator(selector)).toHaveCSS('background-image', /linear-gradient/);
    }
    const offsets = await confirm.locator('.modal-actions > button').evaluateAll(buttons => buttons.map(button => {
      const range = document.createRange();
      range.selectNodeContents(button);
      const text = range.getBoundingClientRect();
      const box = button.getBoundingClientRect();
      return text.top + text.height / 2 - (box.top + box.height / 2);
    }));
    expect(offsets).toHaveLength(2);
    expect(Math.abs(offsets[0] - offsets[1])).toBeLessThanOrEqual(1);
    await page.screenshot({ path: testInfo.outputPath(`switch-${theme}.png`) });
    await page.evaluate(async () => {
      const clash = await (await import('xk-module/engine.mihomo')).load('clash');
      await clash.refreshMihomoClashStatus({ reason: 'e2e-switch-confirmation' });
    });
    await confirm.locator(`#confirm-modal-${dismiss}-btn`).tap();
    await expect(picker).toBeVisible();
    await settleAnimations(picker);
    expect(await page.evaluate(() => window.searchFocusedOnCancel)).toBe(false);
    await expect(choice).toBeFocused();
    await expect(search).toHaveValue('reality');
    await expect(list.locator('[aria-selected="true"]')).toHaveAttribute('data-node', selected);
    expect(await list.evaluate(el => el.scrollTop)).toBeCloseTo(scroll, 0);
  }
  await search.tap();
  await expect(search).toBeFocused();
});

test('phone background refresh keeps the open dialog, search and backdrop mounted', async ({ page }) => {
  const payload = phoneGroups(22);
  const group = payload.groups[1];
  group.nodes[0] = { ...group.nodes[0], name: 'Smart', type: 'Smart', delay_ms: 0 };
  group.now = 'Smart';
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/mihomo/clash/delay', async route => {
    await held;
    await route.fulfill({ json: { ok: true, results: [{ name: 'Smart', delay_ms: 73 }] } });
  });
  await openPhone(page, payload);
  await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').tap();
  const picker = page.locator('.xk-mihomo-picker-popover:modal');
  const search = picker.locator('[data-mihomo-picker-search]');
  await search.fill('reality');
  await settleAnimations(picker);
  const original = await picker.elementHandle();
  release();
  await expect(picker.locator('.xk-mihomo-picker-current .xk-mihomo-picker-delay')).toHaveText('73 мс');
  expect(await original.evaluate(el => el.isConnected && el.matches(':modal'))).toBe(true);
  await page.evaluate(async () => {
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    await mod.refreshMihomoClashStatus({ reason: 'e2e-background-refresh' });
  });
  await expect(page.locator('#mihomo-clash-groups')).not.toHaveAttribute('aria-busy', 'true');
  expect(await original.evaluate(el => el.isConnected && el.matches(':modal'))).toBe(true);
  await expect(search).toBeFocused();
  await expect(search).toHaveValue('reality');
  await picker.locator('[data-mihomo-picker-close]').tap();
  await expect(picker).toHaveCount(0);
});

test('phone ping results distinguish timeout, errors, mixed and successful runs', async ({ page }, testInfo) => {
  const payload = phoneGroups(6);
  const selected = payload.groups[1].now;
  let outcome = 'mixed';
  await page.route('**/api/mihomo/clash/delay', async route => {
    const { name } = route.request().postDataJSON();
    if (outcome === 'error') return route.fulfill({ status: 502, json: { ok: false, code: 'upstream_unreachable' } });
    const silent = outcome === 'timeout' || (outcome === 'mixed' && name === selected);
    await route.fulfill({ json: { ok: true, results: [{ name, delay_ms: silent ? 0 : 42 }] } });
  });
  await openPhone(page, payload);
  await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').tap();
  const picker = page.locator('.xk-mihomo-picker-popover:modal');
  const summary = picker.locator('.xk-mihomo-picker-delay-summary');
  const current = picker.locator('.xk-mihomo-picker-current .xk-mihomo-picker-delay');
  const probe = picker.locator('.xk-mihomo-picker-option.is-current .xk-mihomo-node-probe');
  await summary.evaluate(el => {
    new MutationObserver(() => {
      if (!el.hidden) el.dataset.animated = String(el.getAnimations().some(animation =>
        animation.effect.getKeyframes().some(frame => frame.height && frame.opacity !== undefined)));
    }).observe(el, { attributes: true, attributeFilter: ['hidden'] });
  });
  for (const [result, tone, nodeTone, text, theme, glass] of [
    ['mixed', 'warning', 'unavailable', 'Без ответа: 1', 'dark', true],
    ['timeout', 'warning', 'unavailable', 'Без ответа: 1', 'light', false],
    ['error', 'danger', 'failed', 'Ошибок: 1', 'dark', false],
    ['success', 'success', 'good', 'Успешно: 1', 'light', true],
  ]) {
    outcome = result;
    await page.evaluate(({ theme, glass }) => {
      document.documentElement.dataset.theme = theme;
      document.documentElement.toggleAttribute('data-xk-liquid-glass', glass);
    }, { theme, glass });
    if (result === 'success') await page.emulateMedia({ reducedMotion: 'reduce' });
    if (result === 'mixed') await picker.locator('[data-mihomo-group-delay]').tap();
    else await probe.tap();
    await expect(summary).toBeVisible();
    await expect(summary).toHaveAttribute('data-delay-tone', tone);
    await expect(summary).toHaveAttribute('data-animated', String(result !== 'success'));
    await expect(summary).toContainText(text);
    await expect(summary.locator('[data-result]')).toHaveCount(result === 'mixed' ? 2 : 1);
    if (result === 'mixed') await expect(summary).toContainText('Успешно: 5');
    await expect(current).toHaveAttribute('data-delay-tone', nodeTone);
    await expect(probe).toHaveAttribute('data-delay-tone', nodeTone);
    const status = summary.locator(`[data-result="${tone}"]`);
    const color = await status.evaluate(el => getComputedStyle(el).color);
    await expect(current).toHaveCSS('color', color);
    await expect(probe).toHaveCSS('color', color);
    await settleAnimations(picker);
    expect(await summary.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`ping-${result}-${theme}.png`) });
  }
});

test('phone group ping checks every server in the open selector and keeps the selector open', async ({ page }) => {
  const payload = phoneGroups(6);
  const probes = [];
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/mihomo/clash/delay', async r => {
    const request = r.request().postDataJSON();
    probes.push(request.name);
    await held;
    await r.fulfill({ json: { ok: true, results: [{ name: request.name, delay_ms: 42 }] } });
  });
  await openPhone(page, payload);
  await page.locator('[data-group-name="YouTube"] .xk-mihomo-group-head').click();
  const ping = page.locator('.xk-mihomo-picker-heading [data-mihomo-group-delay]');
  const icon = ping.locator('.xk-action-icon');
  const spinner = ping.locator('.xk-mihomo-delay-spinner');
  await expect(icon).toBeVisible();
  await ping.click();
  await expect(ping).toHaveAttribute('aria-busy', 'true');
  await expect(ping).toBeDisabled();
  await expect(icon).toBeHidden();
  await expect(spinner).toBeVisible();
  release();
  await expect.poll(() => new Set(probes).size).toBe(6);
  await expect(ping).toBeEnabled();
  await expect(icon).toBeVisible();
  await expect(spinner).toHaveCount(0);
  expect([...new Set(probes)].sort()).toEqual(payload.groups[1].nodes.map(n => n.name).sort());
  await expect(page.locator('.xk-mihomo-picker-popover')).toBeVisible();
  await expect(page.locator('.xk-mihomo-picker-option .xk-mihomo-node-probe').first()).toHaveText('42 мс');
});

test('phone routing modes highlight the selected button without a dot over its label', async ({ page }) => {
  const payload = phoneGroups(3);
  await openPhone(page, payload);
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: {
    ...statusPayload(), runtime: { mode: 'rule' }, capabilities: { ...statusPayload().capabilities, runtime_mode_switch: true },
  } }));
  await page.evaluate(async () => {
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    await mod.refreshMihomoClashStatus({ reason: 'e2e-mode' });
  });
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const size of [{ width: 320, height: 700 }, { width: 393, height: 700 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(size);
      await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').click();
      await page.locator('#mihomo-clash-status-mode').click();
      const selected = page.locator('[data-mihomo-runtime-mode="rule"]');
      await expect(selected).toHaveAttribute('aria-checked', 'true');
      expect(await selected.evaluate(el => getComputedStyle(el, '::before').display)).toBe('none');
      const background = await selected.evaluate(el => getComputedStyle(el).backgroundColor);
      expect(background).not.toBe('rgba(0, 0, 0, 0)');
      expect(await selected.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      if (size.width === 393) await page.screenshot({ path: `.tmp/mihomo-routing-mode-${theme}.png` });
      await page.keyboard.press('Escape');
      await page.keyboard.press('Escape');
    }
  }
});
