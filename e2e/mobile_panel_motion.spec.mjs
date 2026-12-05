import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const list = '.fm-panel[data-side="left"] .fm-list';

async function ready(page, view = 'files') {
  await page.route('**/api/fs/list?**', route => route.fulfill({ json: {
    ok: true, path: new URL(route.request().url()).searchParams.get('path'), roots: ['/opt', '/tmp'],
    items: Array.from({ length: 100 }, (_, i) => ({ name: `motion-${i}.txt`, type: 'file', size: 100 })),
    space: { free: 1024 ** 3, total: 2 * 1024 ** 3 },
  } }));
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', route => route.fulfill({ json: groupsPayload() }));
  await page.goto('/');
  await selectPanelView(page, view);
  if (view === 'files') await expect(page.locator(`${list} .fm-row[data-name]`)).toHaveCount(100);
  await settleAnimations(page.locator(`#view-${view}`));
}

async function pull(page, selector, dx, dy, end = true) {
  return page.locator(selector).evaluate((host, { dx, dy, end }) => {
    const target = host.querySelector('.fm-name, [role="row"]') || host;
    const emit = (type, x, y) => {
      const touch = new Touch({ identifier: 1, target, clientX: x, clientY: y });
      const event = new TouchEvent(type, { bubbles: true, cancelable: true, composed: true,
        touches: type === 'touchend' ? [] : [touch], changedTouches: [touch] });
      target.dispatchEvent(event);
      return event.defaultPrevented;
    };
    emit('touchstart', 100, 300);
    const prevented = emit('touchmove', 100 + dx, 300 + dy);
    const translation = getComputedStyle(host).translate;
    if (end) emit('touchend', 100 + dx, 300 + dy);
    return { prevented, translation, animations: host.getAnimations().length };
  }, { dx, dy, end });
}

async function indicatorFits(nav) {
  return nav.evaluate(host => {
    const selected = host.querySelector('button:is([aria-selected="true"], [aria-pressed="true"])');
    const box = selected.getBoundingClientRect(), rect = host.getBoundingClientRect();
    const style = getComputedStyle(host, '::before');
    const matrix = new DOMMatrix(style.transform);
    return Math.abs(matrix.m41 - (box.left - rect.left - host.clientLeft + host.scrollLeft)) < 1
      && Math.abs(parseFloat(style.width) - box.width) < 1;
  });
}

test('directional tabs and moving indicators survive rapid navigation and rotation', async ({ page }, testInfo) => {
  await ready(page, 'mihomo');
  await expect(page.locator('.xk-mihomo-group[data-group-name="AUTO"]')).toBeVisible();
  const nav = page.locator('.xk-mihomo-workspace-tabs');
  const frames = await page.evaluate(() => {
    document.getElementById('mihomo-clash-tab-logs').click();
    const panel = document.getElementById('mihomo-clash-panel-logs');
    const first = panel.getAnimations()[0].effect.getKeyframes()[0].translate;
    document.getElementById('mihomo-clash-tab-control').click();
    const back = document.getElementById('mihomo-clash-panel-control').getAnimations()[0].effect.getKeyframes()[0].translate;
    document.getElementById('mihomo-clash-tab-logs').click();
    document.getElementById('mihomo-clash-tab-control').click();
    return { first, back };
  });
  expect(parseFloat(frames.first)).toBe(28);
  expect(parseFloat(frames.back)).toBe(-28);
  await settleAnimations(page.locator('#view-mihomo'));
  await expect.poll(() => indicatorFits(nav)).toBe(true);
  expect(await page.locator('#mihomo-clash-panel-control').evaluate(host => getComputedStyle(host).translate)).toBe('none');
  for (const size of [{ width: 320, height: 580 }, { width: 900, height: 360 }]) {
    await page.setViewportSize(size);
    await expect.poll(() => indicatorFits(nav)).toBe(true);
  }
  await page.setViewportSize({ width: 393, height: 850 });
  await selectPanelView(page, 'routing');
  await page.locator('[data-routing-mobile-tab="outbounds"]').click();
  await expect.poll(() => indicatorFits(page.locator('.xk-routing-mobile-nav'))).toBe(true);
  await settleAnimations(page.locator('#view-routing'));
  await page.screenshot({ path: testInfo.outputPath('mobile-tabs.png') });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('list edges spring back without blocking scrolling, selection or swipe', async ({ page }) => {
  await ready(page);
  const scrollport = page.locator(list);
  const top = await pull(page, list, 0, 170);
  expect(top.prevented).toBe(false);
  expect(parseFloat(top.translation.split(' ')[1])).toBeGreaterThan(5);
  expect(parseFloat(top.translation.split(' ')[1])).toBeLessThanOrEqual(18);
  expect(top.animations).toBe(1);
  await settleAnimations(scrollport);
  expect(await scrollport.evaluate(host => getComputedStyle(host).translate)).toBe('none');

  await scrollport.evaluate(host => host.scrollTop = host.scrollHeight);
  const bottom = await pull(page, list, 0, -170);
  expect(parseFloat(bottom.translation.split(' ')[1])).toBeLessThan(-5);
  await settleAnimations(scrollport);
  const maximum = await scrollport.evaluate(host => ({ top: host.scrollTop, max: host.scrollHeight - host.clientHeight }));
  expect(maximum.top).toBeCloseTo(maximum.max, 0);

  await scrollport.evaluate(host => host.scrollTop = 100);
  expect((await pull(page, list, 0, 100)).translation).toBe('none');
  await scrollport.evaluate(host => host.scrollTop = 0);
  expect((await pull(page, list, 100, 3)).translation).toBe('none');
  const checkbox = page.locator(`${list} .fm-row[data-name] .fm-check-input`).first();
  await checkbox.check();
  await page.locator('[data-fm-side="right"]').click();
  await page.locator('[data-fm-side="left"]').click();
  await settleAnimations(scrollport);
  await expect(checkbox).toBeChecked();
  await scrollport.dispatchEvent('pointerdown', { pointerType: 'touch', isPrimary: true, clientX: 280, clientY: 400 });
  await scrollport.dispatchEvent('pointerup', { pointerType: 'touch', isPrimary: true, clientX: 70, clientY: 403 });
  await expect(page.locator('.fm-panel[data-side="right"]')).toBeVisible();
});

test('native touch scrolling stays in the browser without JS interception', async ({ page, context }) => {
  await ready(page);
  const host = page.locator(list);
  const box = await host.boundingBox();
  await host.evaluate(node => {
    window.__touchEvents = [];
    node.addEventListener('touchmove', event => window.__touchEvents.push(event.defaultPrevented), { passive: true });
  });
  const client = await context.newCDPSession(page);
  const x = Math.round(box.x + box.width / 2), start = Math.round(box.y + box.height - 30);
  await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y: start }] });
  for (let i = 1; i <= 6; i++) {
    await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: start - i * 22 }] });
    await page.waitForTimeout(16);
  }
  await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  const released = await host.evaluate(node => node.scrollTop);
  expect(released).toBeGreaterThan(30);
  expect(await page.evaluate(() => window.__touchEvents.length)).toBeGreaterThan(0);
  expect(await page.evaluate(() => window.__touchEvents.some(Boolean))).toBe(false);
  expect(await host.evaluate(node => getComputedStyle(node).translate)).toBe('none');
});

test('reduced motion and interrupted gestures leave no displaced content', async ({ page }) => {
  await ready(page);
  const host = page.locator(list);
  await pull(page, list, 0, 140, false);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect.poll(() => host.evaluate(node => getComputedStyle(node).translate)).toBe('none');
  expect((await pull(page, list, 0, 140)).animations).toBe(0);
  await page.locator('[data-fm-side="right"]').click();
  expect(await page.locator('.fm-panel[data-side="right"] .fm-list').evaluate(node => node.getAnimations().length)).toBe(0);
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.locator('[data-fm-side="left"]').click();
  await settleAnimations(host);
  await pull(page, list, 0, 140, false);
  await page.setViewportSize({ width: 320, height: 580 });
  await expect.poll(() => host.evaluate(node => getComputedStyle(node).translate)).toBe('none');
  await host.dispatchEvent('touchcancel', { touches: [] });
  await page.locator('[data-fm-side="right"]').click();
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect.poll(() => page.locator('.fm-panel[data-side="right"] .fm-list').evaluate(node => node.getAnimations().length)).toBe(0);
});

test('elastic log edges preserve virtual rows and the last event', async ({ page }) => {
  const lines = Array.from({ length: 800 }, (_, i) => `2026/12/05 10:00:01 from 192.168.1.34:53122 accepted tcp:motion${i}.example.test:443 [redirect-in -> proxy]`);
  await page.route('**/api/xray-logs?**', route => route.fulfill({ json: { mode: 'full', cursor: 'motion', lines } }));
  await page.route('**/api/ws-token', route => route.fulfill({ status: 503, json: { ok: false } }));
  await ready(page, 'xray-logs');
  const output = page.locator('#xray-log-output');
  await expect(output.locator('.tr').first()).toBeVisible();
  await output.evaluate(node => node.scrollTop = node.scrollHeight);
  await expect(output).toContainText('motion799.example.test');
  const before = await output.evaluate(node => node.scrollTop);
  const edge = await pull(page, '#xray-log-output', 0, -160);
  expect(edge.animations).toBe(1);
  await settleAnimations(output);
  expect(await output.evaluate(node => node.scrollTop)).toBe(before);
  await expect(output).toContainText('motion799.example.test');
  expect(await output.evaluate(node => getComputedStyle(node).translate)).toBe('none');
  await output.evaluate(node => node.scrollTop = 0);
  await expect(output).toContainText('motion0.example.test');
  const selection = output.locator('.tr [role="checkbox"]').first();
  await selection.evaluate(target => {
    for (const [type, y] of [['touchstart', 300], ['touchmove', 440], ['touchend', 440]]) {
      const touch = new Touch({ identifier: 2, target, clientX: 100, clientY: y });
      target.dispatchEvent(new TouchEvent(type, { bubbles: true, composed: true,
        touches: type === 'touchend' ? [] : [touch], changedTouches: [touch] }));
    }
  });
  expect(await output.evaluate(node => node.getAnimations().length)).toBe(0);
  await selection.click();
  await expect(selection).toHaveAttribute('aria-checked', 'true');
});
