import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { textContrast } from './color_contrast_support.mjs';
import { scrollOneLogRow } from './virtual_scroll_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const sizes = [{ width: 320, height: 700 }, { width: 393, height: 850 }, { width: 900, height: 360 }];
const lines = Array.from({ length: 800 }, (_, i) => `2026/12/05 10:${String(Math.floor(i / 60) % 60).padStart(2, '0')}:${String(i % 60).padStart(2, '0')} from 192.168.1.34:53122 accepted tcp:host${i}.very-long-destination.example.test:443 [redirect-in -> ${i % 2 ? 'direct' : 'proxy-long-node'}]`);
const errors = ['2026/12/05 10:00:01 [Error] [12345] transport/internet/reality: A long error message that must wrap on a phone without pushing the details control outside the viewport'];

async function openLogs(page, theme) {
  await page.addInitScript(theme => {
    localStorage.setItem('xkeen-theme', theme);
    localStorage.setItem('xkeen.ui.xrayLogs.v1', JSON.stringify({ height: 1600 }));
    window.__clipboard = '';
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async value => { window.__clipboard = value; } } });
  }, theme);
  await page.route('**/api/xray-logs/status', route => route.fulfill({ json: { loglevel: 'warning' } }));
  await page.route('**/api/xray-logs/devices**', route => route.fulfill({ json: { devices: [{ ip: '192.168.1.34', name: 'Телефон с длинным названием', source: 'manual' }] } }));
  await page.route('**/api/xray-logs/outbound-names', route => route.fulfill({ json: { ok: true, names: { 'proxy-long-node': { name: '🇨🇿 reality-Umar-Xkeen-UI-very-long-node-name', subscription: 'Long subscription' } } } }));
  await page.route('**/api/xray-logs?**', route => route.fulfill({ json: { mode: 'full', cursor: 'mobile', lines: new URL(route.request().url()).searchParams.get('file') === 'error' ? errors : lines } }));
  await page.route('**/api/ws-token', route => route.fulfill({ status: 503, json: { ok: false } }));
  await page.goto('/');
  await selectPanelView(page, 'xray-logs');
  await expect(page.locator('#xray-log-output .tr').first()).toBeVisible();
}

async function toggleTools(page) {
  await page.locator('#xray-log-more > summary').click();
  await page.locator('#xray-log-mobile-tools').click();
}

test('mobile Xray scrolling replaces only the row crossing the virtual window', async ({ page }) => {
  await openLogs(page, 'dark');
  const output = page.locator('#xray-log-output');
  await settleAnimations(output);
  expect(await scrollOneLogRow(output)).toEqual({ added: 1, removed: 1 });
  const back = page.locator('#xray-log-scroll-bottom');
  await expect(back).toBeVisible();
  await back.click();
  await expect(back).toBeHidden();
  const start = await output.evaluate(el => el.scrollTop);
  const box = await output.boundingBox();
  const client = await page.context().newCDPSession(page);
  const x = Math.round(box.x + box.width / 2);
  const y = Math.round(box.y + box.height / 3);
  await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  for (const delta of [24, 48, 72, 96, 120]) {
    await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y + delta }] });
  }
  await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await client.detach();
  await expect.poll(() => output.evaluate(el => el.scrollTop)).toBeLessThan(start - 50);
  await expect(back).toBeVisible();
});

for (const theme of ['dark', 'light']) {
  test(`Xray mobile logs keep events readable and controls reachable in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
    await openLogs(page, theme);
    const output = page.locator('#xray-log-output');
    const rows = output.locator('.tr:not([hidden])');
    const card = page.locator('#view-xray-logs .xk-xlog-card');
    for (const size of sizes) {
      await page.setViewportSize(size);
      await settleAnimations(card);
      const head = card.locator('.xk-xlog-head');
      await expect(head).toHaveCSS('background-image', 'none');
      await expect(head).toHaveCSS('box-shadow', 'none');
      await expect(head).toHaveCSS('border-bottom-width', '0px');
      await expect(page.locator('#xray-log-summary')).toBeHidden();
      const frame = await card.boundingBox();
      expect(frame.y).toBeGreaterThanOrEqual(0);
      expect(frame.y + frame.height).toBeLessThanOrEqual(size.height + 1);
      await page.locator('#xray-log-more > summary').tap();
      const menu = page.locator('#xray-log-more .xk-xlog-menu-panel');
      await expect(menu).toBeVisible();
      await expect(menu.locator('#xray-log-disable-btn')).toBeVisible();
      await expect(menu.locator('#xray-log-order')).toBeVisible();
      const menuItems = await menu.locator('.xk-xlog-menu-item:visible').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
      for (let i = 1; i < menuItems.length; i++) expect(menuItems[i].top - menuItems[i - 1].bottom).toBeGreaterThanOrEqual(5);
      const scrollArea = menu.locator('.xk-xlog-menu-scroll');
      const heading = menu.locator('.xk-header-popover-heading');
      const headingTop = (await heading.boundingBox()).y;
      await scrollArea.evaluate(node => { node.scrollTop = node.scrollHeight; });
      expect(await scrollArea.evaluate(node => node.scrollTop)).toBeGreaterThan(0);
      expect(await menu.evaluate(node => node.scrollTop)).toBe(0);
      const headingBox = await heading.boundingBox();
      const scrollBox = await scrollArea.boundingBox();
      expect(headingBox.y).toBeCloseTo(headingTop, 0);
      expect(scrollBox.y).toBeCloseTo(headingBox.y + headingBox.height, 0);
      expect(await heading.evaluate(node => {
        const box = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(box.left + 16, box.top + 1));
      })).toBe(true);
      await menu.locator('[data-xk-menu-close]').tap();
      await expect(menu).toBeHidden();
      await page.locator('#xray-log-more > summary').tap();
      await expect.poll(() => scrollArea.evaluate(node => node.scrollTop)).toBe(0);
      await page.keyboard.press('Escape');
      await expect(menu).toBeHidden();
      const layout = await output.evaluate(el => {
        const head = document.querySelector('#view-xray-logs .xk-xlog-head');
        const frame = el.getBoundingClientRect();
        return {
          overflow: el.scrollWidth > el.clientWidth || document.documentElement.scrollWidth > innerWidth,
          headHeight: head.getBoundingClientRect().height,
          cards: [...el.shadowRoot.querySelectorAll('.tr:not([hidden])')].map(row => {
            const box = row.getBoundingClientRect();
            const text = row.querySelector('.dst').getBoundingClientRect();
            const detail = row.querySelector('.chev').getBoundingClientRect();
            return { height: box.height, fits: box.left >= frame.left && box.right <= frame.right, textFits: text.left >= box.left && text.right <= box.right, detailFits: detail.right <= box.right };
          }),
        };
      });
      expect(layout.overflow).toBe(false);
      expect(layout.headHeight).toBeLessThanOrEqual(42);
      expect(layout.cards.length).toBeGreaterThan(0);
      expect(layout.cards.length).toBeLessThan(35);
      expect(layout.cards.every(row => row.height === 70 && row.fits && row.textFits && row.detailFits)).toBe(true);
      await output.evaluate(el => el.scrollTop = 0);
      await expect(rows.first()).toContainText('host0.');
      await rows.first().locator('.dst').tap();
      const detail = output.locator('.detail');
      await expect(detail).toContainText('host0.very-long-destination.example.test');
      expect(await detail.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
      await detail.locator('[data-act="copy-line"]').tap();
      await expect.poll(() => page.evaluate(() => window.__clipboard)).toBe(lines[0]);
      await rows.first().locator('.chev').tap();
      await rows.first().locator('.cb').tap();
      await expect(page.locator('#xray-log-selbar')).toBeVisible();
      await page.locator('#xray-log-selbar [data-xlog-act="clear-selection"]').tap();
      await expect(page.locator('#xray-log-selbar')).toBeHidden();
      await output.evaluate(el => { el.style.height = '1600px'; el.scrollTop = el.scrollHeight; });
      const last = rows.filter({ hasText: 'host799.' });
      await expect(last).toBeVisible();
      const end = await last.evaluate(row => {
        const box = row.getRootNode().host.getBoundingClientRect();
        const foot = document.querySelector('#view-xray-logs .xk-xlog-foot').getBoundingClientRect();
        return { box: box.toJSON(), last: row.getBoundingClientRect().toJSON(), foot: foot.toJSON() };
      });
      expect(end.last.bottom).toBeLessThanOrEqual(end.box.bottom + 1);
      expect(end.last.top).toBeGreaterThanOrEqual(end.box.top);
      expect(end.foot.bottom).toBeLessThanOrEqual(size.height + 1);
      await last.locator('.cb').tap();
      const bar = page.locator('#xray-log-selbar');
      await expect(bar).toBeVisible();
      const copyLines = await bar.locator('[data-xlog-act="copy-selected"]').boundingBox();
      const copyTable = await bar.locator('[data-xlog-act="copy-selected-tsv"]').boundingBox();
      expect(copyTable.y).toBeGreaterThanOrEqual(copyLines.y + copyLines.height);
      expect(copyTable.x).toBeCloseTo(copyLines.x, 0);
      expect(copyTable.width).toBeCloseTo(copyLines.width, 0);
      expect(copyTable.height).toBeCloseTo(copyLines.height, 0);
      const actions = await bar.locator('button').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
      for (const button of actions) {
        expect(button.left).toBeGreaterThanOrEqual(0);
        expect(button.right).toBeLessThanOrEqual(size.width + 1);
        expect(button.bottom).toBeLessThanOrEqual(size.height + 1);
      }
      await bar.locator('[data-xlog-act="copy-selected"]').tap();
      await expect.poll(() => page.evaluate(() => window.__clipboard)).toBe(lines[799]);
      await bar.locator('[data-xlog-act="copy-selected-tsv"]').tap();
      await expect.poll(() => page.evaluate(() => window.__clipboard)).toContain('host799.');
      if (size.width === 393) await card.screenshot({ path: testInfo.outputPath(`xray-selection-${theme}.png`) });
      await bar.locator('[data-xlog-act="clear-selection"]').tap();
      const search = page.locator('#xray-log-mobile-search');
      await search.tap();
      await expect(search).toHaveAttribute('aria-expanded', 'true');
      await expect(page.locator('#xray-log-filter')).toBeFocused();
      await page.locator('#xray-log-filter').fill('host799.');
      await expect(rows).toHaveCount(1);
      await page.locator('#xray-log-filter-clear').tap();
      await search.tap();
      await expect(page.locator('#xray-log-filter')).toBeHidden();
      await toggleTools(page);
      await expect(page.locator('#xray-log-chips')).toBeVisible();
      if (theme === 'light') {
        for (const kind of ['proxy', 'direct', 'block', 'dns']) {
          const chip = page.locator(`#xray-log-chips .xk-xlog-chip[data-value="${kind}"]`);
          const colors = await textContrast(chip);
          expect(colors.backgroundLuminance, JSON.stringify(colors)).toBeGreaterThan(.65);
          expect(colors.contrast, `${kind}: ${JSON.stringify(colors)}`).toBeGreaterThanOrEqual(4.5);
        }
      }
      await page.locator('#xray-log-chips [data-value="direct"]').click();
      await expect(rows.first()).toHaveClass(/k-proxy/);
      await page.locator('#xray-log-chips [data-value="direct"]').click();
      if (size.width === 393) await card.screenshot({ path: testInfo.outputPath(`xray-tools-${theme}.png`) });
      await page.locator('#xray-log-tools-close').tap();
      await page.locator('[data-xlog-file-btn="error"]').tap();
      await expect(rows).toHaveCount(1);
      await expect(rows.first().locator('.msg')).toContainText('A long error message');
      expect(await output.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
      await page.locator('[data-xlog-file-btn="access"]').tap();
      await expect(rows.first().locator('.dst')).toBeVisible();
      await page.locator('#xray-log-fullscreen').tap();
      await expect(card).toHaveClass(/is-fullscreen/);
      const box = await card.boundingBox();
      expect(box).toMatchObject({ x: 4, y: 4, width: size.width - 8, height: size.height - 8 });
      await expect(card).toHaveCSS('box-shadow', /0px 0px 0px/);
      if (size.width === 393) await page.screenshot({ path: testInfo.outputPath(`xray-logs-fullscreen-${theme}.png`) });
      await page.locator('#xray-log-fullscreen').tap();
      if (size.width === 393) await card.screenshot({ path: testInfo.outputPath(`xray-logs-${theme}.png`) });
    }
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(page.locator('#xray-log-mobile-search')).toBeHidden();
    await expect(card.locator('.xk-xlog-head #xray-log-disable-btn')).toBeVisible();
    await expect(card.locator('.xk-xlog-head #xray-log-filter')).toBeVisible();
    await page.locator('#xray-log-more > summary').click();
    await expect(page.locator('#xray-log-more #xray-log-privacy')).toBeVisible();
    await expect(page.locator('#xray-log-mobile-tools')).toBeHidden();
    await page.keyboard.press('Escape');
    expect(await rows.first().evaluate(el => el.getBoundingClientRect().height)).toBe(32);
    await expect(output.locator('.thead')).toBeVisible();
  });
}

test('mobile device names keep matching header buttons, a scrollable list and an accessible editor', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openLogs(page, 'dark');
  const entries = Array.from({ length: 14 }, (_, i) => ({
    ip: `192.168.1.${35 + i}`, name: ['Umka', 'Keenetic Z8102AX', 'iPhone — Основная — 2026-11-23 15:20', 'MiTV'][i] || `Устройство ${i + 1}`,
    source: i === 1 ? 'manual' : 'router', mac: '58:79:e0:c0:10:a2',
  }));
  entries.at(-1).name = 'СетевоеУстройство'.repeat(5);
  entries.at(-1).ip = '2001:db8:1234:1234:5678:5678:abcd:ef01';
  let saved;
  let unavailable = false;
  await page.route('**/api/xray-logs/devices**', route => {
    if (unavailable) return route.fulfill({ json: { devices: [], router_error: 'offline' } });
    if (route.request().method() === 'POST') saved = route.request().postDataJSON();
    return route.fulfill({ json: { devices: entries } });
  });
  await page.locator('#xray-log-more > summary').tap();
  await page.locator('#xray-log-devices-btn').tap();
  const dialog = page.locator('#xray-devices-modal');
  const list = dialog.locator('#xray-devices-list');
  const rows = list.getByRole('listitem');
  await expect(rows).toHaveCount(entries.length);
  await settleAnimations(dialog);
  for (const [theme, glass] of [['dark', true], ['light', true], ['light', false], ['dark', false]]) {
    await page.evaluate(({ theme, glass }) => {
      window.XKeen.ui.applyTheme(theme);
      document.documentElement.toggleAttribute('data-xk-liquid-glass', glass);
    }, { theme, glass });
    for (const size of sizes) {
      await page.setViewportSize(size);
      await settleAnimations(dialog);
      if (glass && size.width !== 900) await page.screenshot({ path: testInfo.outputPath(`devices-${theme}-${size.width}.png`) });
      const layout = await dialog.evaluate(el => {
        const box = selector => el.querySelector(selector).getBoundingClientRect();
        const close = box('#xray-devices-close-btn');
        const refresh = box('#xray-devices-refresh-btn');
        const summary = box('.xray-devices-summary');
        const list = el.querySelector('.xray-devices-list');
        return {
          buttons: [close.width, close.height, refresh.width, refresh.height],
          dy: Math.abs(close.y - refresh.y),
          canRefresh: !!document.elementFromPoint(refresh.x + 16, refresh.y + 16)?.closest('#xray-devices-refresh-btn'),
          crowded: [...list.children].some(row => row.scrollHeight > row.clientHeight + 1),
          overlap: summary.right > refresh.left || refresh.right > close.left || box('.modal-title').bottom > summary.top + 1,
          overflow: [...el.querySelectorAll('.modal-content, .xray-devices-form, .xray-device-row, .xray-device-name, .xray-device-ip, .xray-devices-list')].some(item => item.scrollWidth > item.clientWidth + 1),
          scrollable: list.clientHeight > 90 && list.scrollHeight > list.clientHeight,
        };
      });
      expect(layout.buttons).toEqual([32, 32, 32, 32]);
      expect(layout.dy).toBeLessThanOrEqual(1);
      expect(layout.canRefresh).toBe(true);
      expect(layout.overlap || layout.overflow || layout.crowded).toBe(false);
      expect(layout.scrollable).toBe(true);
      if (glass) {
        for (const selector of ['.modal-content', '.modal-header', '.xray-log-filter', '#xray-devices-refresh-btn', '.xray-device-row']) {
          await expect(dialog.locator(selector).first()).toHaveCSS('background-image', /gradient/);
        }
      }
    }
  }
  await page.setViewportSize({ width: 393, height: 850 });
  const refresh = page.waitForRequest('**/api/xray-logs/devices?refresh=1');
  await dialog.locator('#xray-devices-refresh-btn').tap();
  await refresh;
  await rows.last().locator('[data-action="edit"]').tap();
  const name = dialog.locator('#xray-devices-name');
  await expect(dialog.locator('#xray-devices-ip')).toHaveValue(entries.at(-1).ip);
  await expect(name).toHaveValue(entries.at(-1).name);
  await expect(name).toBeFocused();
  await page.evaluate(() => {
    Object.defineProperty(visualViewport, 'height', { configurable: true, value: 340 });
    Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 14 });
    visualViewport.dispatchEvent(new Event('resize'));
  });
  await expect.poll(() => list.evaluate(el => el.getBoundingClientRect().bottom)).toBeLessThanOrEqual(354);
  await name.fill('Телефон');
  await dialog.locator('#xray-devices-save-btn').tap();
  await expect.poll(() => saved).toEqual({ ip: entries.at(-1).ip, name: 'Телефон' });
  await page.evaluate(() => {
    delete visualViewport.height;
    delete visualViewport.offsetTop;
    visualViewport.dispatchEvent(new Event('resize'));
  });
  unavailable = true;
  await dialog.locator('#xray-devices-refresh-btn').tap();
  await expect(dialog.locator('#xray-devices-summary')).toHaveAttribute('data-tone', 'warning');
  await expect(list.locator('.xray-devices-empty')).toBeVisible();
  await dialog.locator('#xray-devices-close-btn').tap();
  await expect(dialog).toBeHidden();
});

test('mobile logs keep selection actions above the keyboard and expanded filters can close', async ({ page }) => {
  await openLogs(page, 'light');
  const output = page.locator('#xray-log-output');
  await output.evaluate(node => node.scrollTop = node.scrollHeight);
  await output.locator('.tr').filter({ hasText: 'host799.' }).locator('.cb').tap();
  await page.evaluate(() => {
    Object.defineProperty(visualViewport, 'height', { configurable: true, value: 430 });
    Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 16 });
    visualViewport.dispatchEvent(new Event('resize'));
  });
  const bar = page.locator('#xray-log-selbar');
  const box = await bar.boundingBox();
  expect(box.y).toBeGreaterThanOrEqual(16);
  expect(box.y + box.height).toBeLessThanOrEqual(446);
  await bar.locator('[data-xlog-act="copy-selected"]').tap();
  await expect.poll(() => page.evaluate(() => window.__clipboard)).toBe(lines[799]);
  await bar.locator('[data-xlog-act="clear-selection"]').tap();
  await page.evaluate(() => {
    delete visualViewport.height; delete visualViewport.offsetTop;
    visualViewport.dispatchEvent(new Event('resize'));
  });
  await toggleTools(page);
  await page.locator('[data-xlog-summary-toggle]').tap();
  await expect(page.locator('#xray-log-summary-body')).toBeVisible();
  await page.locator('.xk-xlog-tools').evaluate(node => node.scrollTop = node.scrollHeight);
  await page.locator('#xray-log-tools-close').tap();
  await expect(page.locator('.xk-xlog-tools')).toBeHidden();
  expect((await output.boundingBox()).height).toBeGreaterThan(200);
});
