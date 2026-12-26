import { test, expect } from './fixtures.mjs';
import { installIdleLifecycleRoutes } from './modules_manager_support.mjs';


// То же, что top_level_back_before_bundle.spec.mjs проверяет для DevTools,
// для остальных экранов вне панели: копий, генератора Mihomo и XKeen. Экран
// показывает разметку сразу, скрипты догружаются следом. Возврат в панель
// обязан сработать с первого нажатия и не ждать скриптов экрана, с которого
// уходят, а прерванный заход не должен оставлять экран наполовину запущенным.

const HOLD_MS = 4000;

// Генератор открывается из панели на месте, без загрузки страницы.
const GENERATOR = {
  name: 'mihomo_generator',
  path: '/mihomo_generator',
  bodyClass: /mihomo-generator-page/,
  back: 'a.xk-header-btn-ui[data-xk-top-nav="1"]',
  scripts: /\/static\/(?:js\/(?:pages\/mihomo_generator\.(?:screen\.bootstrap|shell\.shared)|features\/mihomo_generator)\.js|frontend-build\/(?:modules\/engine\.mihomo\/mihomo_generator[^/]*|assets\/mihomo_generator\.shell\.shared-[^/]+)\.js)/,
  ready: '#mihomo-preview-engine-select',
};

for (const width of [1440, 360]) {
  test(`Back opens the panel from the Mihomo generator at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(GENERATOR.path);

    const back = page.getByRole('link', { name: 'Назад' });
    await expect(back).toHaveAttribute('data-xk-top-nav-wired', '1');
    await back.click();

    await expect(page).toHaveURL(/\/$/);
    await expect(page.locator('body')).toHaveClass(/panel-page/);
    await expect(page.locator('.panel-header-shell')).toBeVisible();
  });
}

// XKeen открывается отдельной загрузкой страницы: ссылки «на месте»
// на него в панели нет.
const DIRECT = [
  {
    name: 'xkeen',
    path: '/xkeen',
    back: 'a.btn-link[data-xk-top-nav="1"][href="/"]',
    scripts: /\/static\/js\/(?:pages\/xkeen\.(?:init|screen\.bootstrap)|features\/xkeen_texts)\.js/,
  },
];


async function holdScripts(page, pattern) {
  let release;
  let held = 0;
  const gate = new Promise((resolve) => { release = resolve; });
  await page.route(pattern, async (route) => {
    held += 1;
    await Promise.race([gate, new Promise((resolve) => setTimeout(resolve, HOLD_MS))]);
    await route.continue();
  });
  return { release, heldCount: () => held };
}


async function openPanelReadyFor(page, screen) {
  await page.goto('/');
  await expect.poll(() => page.evaluate((name) => !!(
    window.XKeen && window.XKeen.topLevel && window.XKeen.topLevel.router
    && window.XKeen.topLevel.router.hasScreen(name)
  ), screen.name)).toBe(true);
  await page.evaluate(() => { window.__sameDocument = true; });
}


async function enter(page, screen) {
  const accepted = await page.evaluate((path) => window.XKeen.topLevel.router.navigate(path), screen.path);
  expect(accepted, 'the panel must open the screen in place').toBe(true);
  const back = page.locator(screen.back).first();
  await expect(back).toBeVisible();
  return back;
}

for (const theme of ['dark', 'light']) {
  test(`standalone screens keep the ${theme} palette on a cold mobile visit`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 360, height: 800 });
    await page.addInitScript(value => {
      localStorage.setItem('xkeen-theme', value);
      localStorage.setItem('xkeen-liquid-glass', '1');
    }, theme);
    await installIdleLifecycleRoutes(page);
    for (const path of ['/modules', '/mihomo_generator', '/xkeen']) {
      await page.goto(path);
      await expect(page.locator('.xk-page-header')).toBeVisible();
      await expect(page.locator('body')).toHaveCSS('background-color',
        theme === 'dark' ? 'rgb(13, 15, 19)' : 'rgb(241, 242, 245)');
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
      if (path === GENERATOR.path) {
        const actions = page.locator('.generator-header-actions-row .header-actions');
        expect(await actions.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
        await expect(page.locator(GENERATOR.back)).toBeVisible();
      } else {
        const icon = page.locator('#theme-toggle-btn .theme-toggle-icon');
        await expect(icon).toBeVisible();
        await expect.poll(() => icon.evaluate(el => el.getBBox().width)).toBeGreaterThan(0);
      }
      await page.screenshot({ path: testInfo.outputPath(`${path.slice(1)}-${theme}.png`) });
    }
    await page.locator('#theme-toggle-btn').click();
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme === 'dark' ? 'light' : 'dark');
  });
}

test('generator styles cannot repaint the panel during or after navigation', async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 850 });
  await openPanelReadyFor(page, GENERATOR);
  const panel = page.locator('.panel-header-shell');
  await expect(panel).toBeVisible();
  const background = await page.locator('body').evaluate(el => getComputedStyle(el).backgroundColor);
  // Model a module stylesheet requested by the panel but still in flight
  // when the user opens the generator.
  const hold = await holdScripts(page, /\/mihomo\.module\.css\?pending-test/);
  await page.evaluate(() => {
    const link = document.querySelector('link[data-xk-module-css="engine.mihomo"]') || document.createElement('link');
    link.rel = 'stylesheet';
    link.dataset.xkModuleCss = 'engine.mihomo';
    link.href = '/static/mihomo.module.css?pending-test';
    if (!link.isConnected) document.head.appendChild(link);
  });
  const navigation = enter(page, GENERATOR);
  try {
    await expect.poll(hold.heldCount).toBeGreaterThan(0);
    await expect(page.locator('link[href*="page-shell.css"]')).toHaveCount(1);
    await expect(page.locator('link[data-xk-module-css="engine.mihomo"]')).toHaveCount(1);
    await expect(panel).toBeVisible();
    await expect(page.locator('body')).toHaveCSS('background-color', background);
  } finally {
    hold.release();
  }
  const back = await navigation;
  await back.click();
  await expect(panel).toBeVisible();
  await expect(page.locator('body')).toHaveCSS('background-color', background);
  expect(await page.evaluate(() => window.__sameDocument)).toBe(true);
});


test.describe('leaving the Mihomo generator early', () => {
  const screen = GENERATOR;

  test('Back works at once while the scripts of the screen are still loading', async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (error) => pageErrors.push(String(error)));
    const hold = await holdScripts(page, screen.scripts);
    await openPanelReadyFor(page, screen);

    const back = await enter(page, screen);
    await expect.poll(() => hold.heldCount(), 'the scripts of the screen must be the ones held back').toBeGreaterThan(0);
    expect(await back.getAttribute('data-xk-top-nav-wired'), 'Back must be wired before the scripts arrive').toBe('1');

    const pressedAt = Date.now();
    await back.click();
    await expect(page.locator('body')).toHaveClass(/panel-page/, { timeout: HOLD_MS - 1500 });
    expect(Date.now() - pressedAt, 'leaving must not wait for the scripts of the screen being left').toBeLessThan(HOLD_MS - 1000);
    await expect(page).toHaveURL(/\/$/);
    expect(await page.evaluate(() => window.__sameDocument === true), 'the panel must not be reloaded from scratch').toBe(true);

    hold.release();
    // The interrupted visit must not leave the screen half-started for the next one.
    const again = await enter(page, screen);
    await expect(page.locator('body')).toHaveClass(screen.bodyClass);
    await expect(page.locator(screen.ready)).toBeVisible();
    await page.waitForLoadState('networkidle');
    await again.click();
    await expect(page.locator('body')).toHaveClass(/panel-page/);
    expect(await page.evaluate(() => window.__sameDocument === true)).toBe(true);
    expect(pageErrors).toEqual([]);
  });

  test('one press on Back is enough: no extra history entries pile up', async ({ page }) => {
    const hold = await holdScripts(page, screen.scripts);
    await openPanelReadyFor(page, screen);
    const before = await page.evaluate(() => history.length);

    const back = await enter(page, screen);
    await back.click();
    await expect(page.locator('body')).toHaveClass(/panel-page/, { timeout: HOLD_MS - 1500 });
    hold.release();

    // panel -> screen -> panel: two entries, however slow the scripts were.
    expect(await page.evaluate(() => history.length)).toBe(before + 2);
  });
});


for (const screen of DIRECT) {
  test(`${screen.name}: Back works with the first press while the page scripts are still loading`, async ({ page }) => {
    const pageErrors = [];
    page.on('pageerror', (error) => pageErrors.push(String(error)));
    const hold = await holdScripts(page, screen.scripts);

    // The markup arrives at once; the load event would wait for the held scripts.
    await page.goto(screen.path, { waitUntil: 'commit' });
    const back = page.locator(screen.back).first();
    await expect(back).toBeVisible();
    await expect.poll(() => hold.heldCount(), 'the scripts of the page must be the ones held back').toBeGreaterThan(0);

    const pressedAt = Date.now();
    await back.click();
    // In place or by an ordinary page load - either way one press opens the panel.
    await expect(page).toHaveURL(/\/$/, { timeout: HOLD_MS - 1500 });
    await expect(page.locator('body')).toHaveClass(/panel-page/, { timeout: HOLD_MS - 1500 });
    expect(Date.now() - pressedAt, 'leaving must not wait for the scripts of the page being left').toBeLessThan(HOLD_MS - 1000);
    hold.release();

    await expect(page.locator('.panel-header-shell')).toBeAttached();
    await page.waitForLoadState('networkidle');
    await expect(page).toHaveURL(/\/$/);
    expect(pageErrors).toEqual([]);
  });
}
