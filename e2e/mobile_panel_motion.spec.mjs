import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';
import { installIdleLifecycleRoutes } from './modules_manager_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const list = '.fm-panel[data-side="left"] .fm-list';

async function ready(page, view = 'files', count = 100) {
  await page.route('**/api/fs/list?**', route => route.fulfill({ json: {
    ok: true, path: new URL(route.request().url()).searchParams.get('path'), roots: ['/opt', '/tmp'],
    items: Array.from({ length: count }, (_, i) => ({ name: `motion-${i}.txt`, type: 'file', size: 100 })),
    space: { free: 1024 ** 3, total: 2 * 1024 ** 3 },
  } }));
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', route => route.fulfill({ json: groupsPayload() }));
  await page.goto('/');
  await selectPanelView(page, view);
  if (view === 'files') await expect(page.locator(`${list} .fm-row[data-name]`)).toHaveCount(count);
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
  await ready(page, 'files', 1400);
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

test('scrolling Modules with moving browser chrome leaves panel overlay geometry alone', async ({ page, context }) => {
  await page.setViewportSize({ width: 393, height: 640 });
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await installIdleLifecycleRoutes(page);
  await page.goto('/');
  await page.locator('.xk-header-panel-trigger').tap();
  await page.locator('#xk-mihomo-panel-menu a[href$="/modules"]').tap();
  await expect(page.locator('.modules-tile').first()).toBeVisible();
  await settleAnimations(page.locator('body'));

  const overlayGeometry = () => page.evaluate(() => [
    document.documentElement.style.getPropertyValue('--xk-editor-viewport-height'),
    document.body.style.getPropertyValue('--xk-mobile-viewport-bottom'),
  ]);
  const initial = await overlayGeometry();
  const client = await context.newCDPSession(page);
  await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: 120, y: 540 }] });
  for (let i = 1; i <= 6; i++) {
    await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: 120, y: 540 - 30 * i }] });
    // Headless Chromium has no address bar to collapse during a swipe.
    await page.evaluate(async height => {
      Object.defineProperty(visualViewport, 'height', { configurable: true, value: height });
      visualViewport.dispatchEvent(new Event('resize'));
      await new Promise(requestAnimationFrame);
    }, 640 + 8 * i);
    expect(await overlayGeometry()).toEqual(initial);
  }
  await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(50);
  await page.locator('.modules-header .xk-header-btn-back').tap();
  await expect(page.locator('.xk-header-panel-trigger')).toBeVisible();
  await expect.poll(overlayGeometry).toEqual(['688px', '688px']);
  await page.evaluate(() => {
    delete visualViewport.height;
    visualViewport.dispatchEvent(new Event('resize'));
  });
});

test('mobile menus reverse their transitions on rapid reopen', async ({ page }) => {
  await ready(page, 'mihomo');
  const trigger = page.locator('[aria-controls="xk-mihomo-panel-menu"]');
  const menu = page.locator('#xk-mihomo-panel-menu');
  await trigger.tap();
  await settleAnimations(menu);
  const exit = await menu.evaluate(element => {
    const trigger = document.querySelector(`[aria-controls="${element.id}"]`);
    trigger.click();
    getComputedStyle(element).transform;
    const closing = { inert: element.inert, animated: element.getAnimations().some(a => a.transitionProperty === 'transform') };
    trigger.click();
    return closing;
  });
  expect(exit).toEqual({ inert: true, animated: true });
  await settleAnimations(menu);
  await expect(menu).toHaveCSS('transform', 'none');
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  await page.setViewportSize({ width: 900, height: 360 });
  await expect(menu).toBeVisible();
  await expect.poll(() => menu.evaluate(element => element.getBoundingClientRect().bottom <= innerHeight)).toBe(true);
  await page.keyboard.press('Escape');
  await expect(trigger).toBeFocused();
  await expect(menu).toBeHidden();
});

test('mobile sheets track a header drag, cancel a short pull and close on a long pull', async ({ page, context, browserName }) => {
  await ready(page, 'routing');
  const trigger = page.locator('[aria-controls="xk-mihomo-panel-menu"]');
  const modal = page.locator('#ui-settings-modal');
  async function open() {
    await trigger.tap();
    await page.locator('#ui-settings-open-btn').tap();
    await expect(modal).toBeVisible();
    await settleAnimations(modal);
  }
  async function drag(selector, dx, dy, release = 'pointerup') {
    return modal.locator(selector).evaluate((target, { dx, dy, release }) => {
      const emit = (type, x, y) => target.dispatchEvent(new PointerEvent(type, {
        bubbles: true, pointerType: 'touch', isPrimary: true, pointerId: 12, clientX: x, clientY: y,
      }));
      emit('pointerdown', 100, 40);
      emit('pointermove', 100 + dx, 40 + dy);
      const pulled = target.closest('.modal').style.getPropertyValue('--xk-modal-pull');
      target.closest('.modal').querySelector('.modal-content').getBoundingClientRect();
      emit(release, 100 + dx, 40 + dy);
      return pulled;
    }, { dx, dy, release });
  }
  await open();
  expect(await drag('.modal-body', 0, 140)).toBe('');
  expect(await drag('.modal-header .modal-close', 0, 140)).toBe('');
  expect(await drag('.modal-title', 80, 10)).toBe('');
  expect(await drag('.modal-title', 0, 30)).toBe('30px');
  await settleAnimations(modal);
  await expect(modal.locator('.modal-content')).toHaveCSS('translate', /^0px(?: 0px)?$/);
  expect(await drag('.modal-title', 0, 140, 'pointercancel')).toBe('140px');
  await settleAnimations(modal);
  await expect(modal).toBeVisible();
  if (browserName === 'chromium') {
    const box = await modal.locator('.modal-title').boundingBox();
    const client = await context.newCDPSession(page);
    const x = Math.round(box.x + box.width / 2), y = Math.round(box.y + box.height / 2);
    await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
    for (const delta of [25, 55, 90, 130]) {
      await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y + delta }] });
    }
    await expect(modal).toHaveAttribute('data-xk-modal-pulling', '');
    await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await client.detach();
  } else {
    expect(await drag('.modal-title', 0, 140)).toBe('140px');
  }
  await expect(modal).toBeHidden();
  await expect(page.locator('body')).not.toHaveClass(/modal-open/);

  await page.emulateMedia({ reducedMotion: 'reduce' });
  await open();
  expect(await drag('.modal-title', 0, 140)).toBe('');
  await expect(modal).toBeVisible();
  await modal.locator('.modal-close').tap();
  await expect(modal).toBeHidden();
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

test('one short swipe up the log history leaves the newest edge', async ({ page }) => {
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
  expect(edge).toMatchObject({ animations: 0, translation: 'none' });
  expect(await output.evaluate(node => node.scrollTop)).toBe(before);
  await expect(output).toContainText('motion799.example.test');
  const box = await output.boundingBox();
  const x = Math.round(box.x + box.width / 2);
  const y = Math.round(box.y + box.height / 2);
  const client = await page.context().newCDPSession(page);
  await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  for (const delta of [12, 24, 36, 48]) {
    await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y + delta }] });
  }
  await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  let previousTop = before;
  await expect.poll(async () => {
    const top = await output.evaluate(node => node.scrollTop);
    const settledAwayFromEdge = top < before - 1 && top === previousTop;
    previousTop = top;
    return settledAwayFromEdge;
  }).toBe(true);
  const jump = page.locator('#xray-log-scroll-bottom');
  await expect(jump).toBeVisible();
  const jumpBox = await jump.boundingBox();
  const modeBox = await page.locator('#xray-log-mode').boundingBox();
  expect(jumpBox.y + jumpBox.height + 6).toBeLessThanOrEqual(modeBox.y);
  await jump.tap();
  await expect.poll(() => output.evaluate(node => node.scrollHeight - node.clientHeight - node.scrollTop)).toBeLessThanOrEqual(1);
  await expect(jump).toBeHidden();
  await expect(output.locator('.tr:not([hidden])').filter({ hasText: 'motion799.example.test' })).toBeInViewport();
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
