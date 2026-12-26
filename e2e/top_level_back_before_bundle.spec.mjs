import { test, expect } from './fixtures.mjs';


// Экран DevTools (как и копии, генератор, XKeen) показывает свою разметку
// сразу, а его скрипты догружаются следом — на роутере это секунды: десятки
// отдельных файлов с сервера в один поток. Раньше «← Назад» в это время не
// работала с первого раза по двум причинам. Ссылка становилась «своей» только
// в конце загрузки скриптов, а до того была обычной и перезагружала панель
// целиком. И даже подключённая, она ждала в очереди переходов, пока экран,
// с которого уходят, дозагрузит скрипты, которые уже не нужны.

const HOLD_MS = 4000;
// Whatever part of the DevTools screen the browser asks for first is held back.
const DEVTOOLS_SCRIPTS = /\/static\/js\/(?:pages\/devtools\.(?:init|screen\.bootstrap)|features\/devtools)\.js/;


async function holdScripts(page, pattern) {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  await page.route(pattern, async (route) => {
    await Promise.race([gate, new Promise((resolve) => setTimeout(resolve, HOLD_MS))]);
    await route.continue();
  });
  return release;
}


async function openPanelReadyForInPlaceNavigation(page) {
  await page.goto('/');
  // The panel has taken over its links and knows the DevTools screen:
  // from here on DevTools opens in place, without a page load.
  await expect(page.locator('a.xk-header-btn-devtools[data-xk-top-nav-wired="1"]')).toHaveCount(1);
  await expect.poll(() => page.evaluate(() => !!(
    window.XKeen && window.XKeen.topLevel && window.XKeen.topLevel.router
    && window.XKeen.topLevel.router.hasScreen('devtools')
  ))).toBe(true);
  await page.evaluate(() => { window.__sameDocument = true; });
}


async function enterDevtools(page) {
  await page.evaluate(() => document.querySelector('a.xk-header-btn-devtools').click());
  const back = page.locator('.xk-header-btn-back');
  await expect(back).toBeVisible();
  return back;
}


// The tabs answer only once the DevTools scripts have started; press until they do.
async function switchToLogsTab(page) {
  const tab = page.locator('#dt-tab-btn-logs');
  await expect(async () => {
    await tab.click();
    await expect(tab).toHaveAttribute('aria-selected', 'true', { timeout: 500 });
  }).toPass({ timeout: 20000 });
}


test('mobile navigation keeps the panel painted until DevTools styles are ready', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 393, height: 850 });
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-theme', 'dark');
    localStorage.setItem('xkeen-liquid-glass', '1');
  });
  await openPanelReadyForInPlaceNavigation(page);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/devtools-operator.css*', async route => {
    await pending;
    await route.continue();
  });
  const requested = page.waitForRequest('**/devtools-operator.css*');
  await page.locator('.xk-header-panel-trigger').click();
  await page.locator('a.xk-header-btn-devtools').click();
  await requested;
  try {
    await expect(page.locator('.panel-header-shell')).toBeVisible();
    await expect(page.locator('#dt-tab-btn-tools')).toHaveCount(0);
  } finally {
    release();
  }
  await expect(page.locator('#dt-tab-btn-tools .dt-tab-mobile-label')).toBeVisible();
  await expect(page.locator('#dt-tab-btn-tools .dt-tab-desktop-label')).toBeHidden();
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(13, 15, 19)');
  await page.screenshot({ path: testInfo.outputPath('devtools-first-open.png') });
  await page.locator('.xk-header-btn-back').click();
  await expect(page.locator('.panel-header-shell')).toBeVisible();
  await enterDevtools(page);
  await expect(page.locator('link[href*="devtools-operator.css"]')).toHaveCount(1);
  expect(await page.evaluate(() => window.__sameDocument)).toBe(true);
});

for (const stylesheetFails of [false, true]) {
  test(`browser Back cancels an opening screen when CSS ${stylesheetFails ? 'fails' : 'loads'}`, async ({ page }) => {
    await openPanelReadyForInPlaceNavigation(page);
    await page.evaluate(() => {
      window.__screenVisits = [];
      window.addEventListener('xkeen:top-level-route-change', event => {
        window.__screenVisits.push(event.detail.screen);
      });
    });
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    await page.route('**/devtools-operator.css*', async route => {
      await pending;
      await (stylesheetFails ? route.abort() : route.continue());
    }, { times: 1 });
    const requested = page.waitForRequest('**/devtools-operator.css*');
    await page.evaluate(() => document.querySelector('a.xk-header-btn-devtools').click());
    try {
      await requested;
      await page.evaluate(() => history.back());
      await expect(page).toHaveURL(/\/$/);
    } finally {
      release();
    }
    await page.waitForFunction(() => window.__screenVisits?.includes('panel'));
    expect(await page.evaluate(() => window.__screenVisits)).toEqual(['panel']);
    await expect(page).toHaveURL(/\/$/);
  });
}

test('Back in DevTools works at once while the DevTools scripts are still loading', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', (error) => pageErrors.push(String(error)));
  const release = await holdScripts(page, DEVTOOLS_SCRIPTS);
  await openPanelReadyForInPlaceNavigation(page);

  const back = await enterDevtools(page);
  // The markup is on screen, the scripts are not there yet - and the link is already ours.
  expect(await back.getAttribute('data-xk-top-nav-wired'), 'Back must be wired before the DevTools scripts arrive').toBe('1');

  const pressedAt = Date.now();
  await back.click();
  await expect(back).toBeHidden({ timeout: HOLD_MS - 1500 });
  await expect(page.locator('body')).toHaveClass(/panel-page/);
  expect(Date.now() - pressedAt, 'leaving must not wait for the scripts of the screen being left').toBeLessThan(HOLD_MS - 1000);
  await expect(page).toHaveURL(/\/$/);
  expect(await page.evaluate(() => window.__sameDocument === true), 'the panel must not be reloaded from scratch').toBe(true);

  release();
  // The interrupted visit must not leave DevTools half-started for the next one.
  const again = await enterDevtools(page);
  await switchToLogsTab(page);
  await again.click();
  await expect(again).toBeHidden();
  await expect(page.locator('body')).toHaveClass(/panel-page/);
  expect(await page.evaluate(() => window.__sameDocument === true)).toBe(true);
  expect(pageErrors).toEqual([]);
});


test('one press on Back is enough: no extra history entries pile up', async ({ page }) => {
  const release = await holdScripts(page, DEVTOOLS_SCRIPTS);
  await openPanelReadyForInPlaceNavigation(page);
  const before = await page.evaluate(() => history.length);

  const back = await enterDevtools(page);
  await back.click();
  await expect(back).toBeHidden({ timeout: HOLD_MS - 1500 });
  release();

  // panel -> devtools -> panel: two entries, however slow the scripts were.
  expect(await page.evaluate(() => history.length)).toBe(before + 2);
});


test('DevTools still starts normally when nobody leaves early', async ({ page }) => {
  const pageErrors = [];
  page.on('pageerror', (error) => pageErrors.push(String(error)));
  await openPanelReadyForInPlaceNavigation(page);

  const back = await enterDevtools(page);
  await switchToLogsTab(page);
  await expect(page.locator('#dt-tab-logs')).toBeVisible();
  await back.click();

  await expect(back).toBeHidden();
  await expect(page.locator('body')).toHaveClass(/panel-page/);
  expect(pageErrors).toEqual([]);
});
