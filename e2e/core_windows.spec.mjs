import { test, expect } from './fixtures.mjs';

// The service menu shows the engines as a switch; the core dialog keeps a tab
// per engine. What either shows depends on which engines are on the router
// and which engine modules the panel has.

async function serveCores(page, { cores, current = 'xray', running = true }) {
  await page.route('**/api/xkeen/status', (route) => route.fulfill({ json: { ok: true, running, core: current } }));
  await page.route('**/api/xkeen/core', (route) => (route.request().method() === 'GET'
    ? route.fulfill({ json: { ok: true, cores, currentCore: current } })
    : route.continue()));
  await page.route('**/api/cores/versions', (route) => route.fulfill({ json: { ok: true, cores: {
    xray: { installed: cores.includes('xray'), version: cores.includes('xray') ? '26.9.9' : null },
    mihomo: { installed: cores.includes('mihomo'), version: cores.includes('mihomo') ? 'v1.19.14' : null },
  } } }));
}

// A profile without the engine module: the page no longer lists it as active
// and renders no source controls for it.
async function dropEngineModule(page, engine) {
  await page.evaluate((name) => {
    const ids = window.XKeen.pageConfig.frontendModules.activeModuleIds;
    const at = ids.indexOf(`engine.${name}`);
    if (at >= 0) ids.splice(at, 1);
    document.querySelector(`#core-modal [data-core-source][data-core-engine="${name}"]`)?.remove();
  }, engine);
}

async function openServiceMenu(page) {
  await expect(page.locator('body')).toHaveClass(/xk-operator-header-active/);
  await page.locator('.xk-brand-service-trigger').click();
  const menu = page.locator('#xk-mihomo-service-menu');
  await expect(menu).toBeVisible();
  return menu;
}

function engineSwitch(menu, engine) {
  return menu.locator(`[data-xk-svc-core][data-core="${engine}"]`);
}

function tab(page, engine) {
  return page.locator(`#core-modal .core-option[data-core="${engine}"]`);
}

test('the service menu marks the active engine and lays the service buttons out evenly', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.goto('/');
  const menu = await openServiceMenu(page);

  await expect(menu.locator('[data-xk-svc-state-text]')).toHaveText('Работает');
  await expect(engineSwitch(menu, 'xray')).toHaveAttribute('aria-pressed', 'true');
  await expect(engineSwitch(menu, 'xray')).toContainText('26.9.9 · активно');
  await expect(engineSwitch(menu, 'xray')).toHaveAttribute('data-tooltip', 'Открыть управление ядром Xray');
  await expect(engineSwitch(menu, 'mihomo')).toHaveAttribute('aria-pressed', 'false');
  await expect(engineSwitch(menu, 'mihomo')).toContainText('1.19.14');
  await expect(menu.locator('#xkeen-core-text')).toBeHidden();

  // Two equal buttons, and the gap between them equals the menu padding.
  const [stop, restart, box] = await Promise.all([
    menu.locator('#xkeen-stop-btn').boundingBox(),
    menu.locator('#xkeen-restart-btn').boundingBox(),
    menu.boundingBox(),
  ]);
  expect(Math.abs(stop.width - restart.width)).toBeLessThanOrEqual(1);
  const gap = restart.x - (stop.x + stop.width);
  const edge = box.x + box.width - (restart.x + restart.width);
  expect(Math.abs(gap - edge)).toBeLessThanOrEqual(2);
});

test('service menu and core window show the full installed build', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/cores/versions', route => route.fulfill({ json: { ok: true, cores: {
    xray: { installed: true, version: '26.11.9' },
    mihomo: { installed: true, version: '1.19.33', display_version: '1.19.33-r12' },
  } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await expect(engineSwitch(menu, 'mihomo')).toContainText('1.19.33-r12');
  await engineSwitch(menu, 'mihomo').click();
  await expect(tab(page, 'mihomo').locator('[data-core-option-version]')).toHaveText('1.19.33-r12');
});

test('core window keeps the running engine when its list response omits currentCore', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'], current: 'mihomo' });
  await page.unroute('**/api/xkeen/core');
  await page.route('**/api/xkeen/core', (route) => (route.request().method() === 'GET'
    ? route.fulfill({ json: { ok: true, cores: ['xray', 'mihomo'] } })
    : route.continue()));
  await page.goto('/');
  const menu = await openServiceMenu(page);

  await engineSwitch(menu, 'mihomo').click();
  await expect(tab(page, 'mihomo')).toContainText('Активно');
  await expect(page.locator('#core-modal-confirm-btn')).toBeHidden();
});

test('a stopped service offers Start in the place of Stop', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'], running: false });
  await page.goto('/');
  const menu = await openServiceMenu(page);

  await expect(menu.locator('[data-xk-svc-state-text]')).toHaveText('Остановлено');
  await expect(menu.locator('#xkeen-start-btn')).toBeVisible();
  await expect(menu.locator('#xkeen-stop-btn')).toBeHidden();
  await expect(menu.locator('#xkeen-restart-btn')).toBeVisible();
});

test('an engine with neither a binary nor a module stays out of the switch', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.goto('/');
  await dropEngineModule(page, 'mihomo');
  const menu = await openServiceMenu(page);

  await expect(engineSwitch(menu, 'mihomo')).toBeHidden();
  await expect(menu.locator('[data-xk-svc-cores]')).toHaveAttribute('data-cores', '1');

  // The dialog still has the tab, and it leads to the modules page.
  await engineSwitch(menu, 'xray').click();
  await expect(page.locator('#core-modal')).toBeVisible();
  await tab(page, 'mihomo').click();
  await expect(tab(page, 'mihomo')).toContainText('Не установлено');
  const absent = page.locator('#core-modal [data-core-absent]');
  await expect(absent).toBeVisible();
  await expect(absent).toContainText('Mihomo не установлено на роутере');
  await expect(absent.getByRole('link', { name: 'Открыть модули' })).toBeVisible();
  await expect(page.locator('#core-modal-confirm-btn')).toBeHidden();
});

test('a core list error remains visible when no switch action is available', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/xkeen/core', route => route.fulfill({ status: 503, json: { ok: false, error: 'Список ядер недоступен' } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'xray').click();
  await expect(page.locator('#core-modal-confirm-btn')).toBeHidden();
  await expect(page.locator('#core-modal-status')).toBeVisible();
  await expect(page.locator('#core-modal-status')).toContainText('Ошибка загрузки списка ядер');
});

test('an absent engine with its module enabled stays listed and installable', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.goto('/');
  const menu = await openServiceMenu(page);

  await expect(engineSwitch(menu, 'mihomo')).toBeVisible();
  await expect(engineSwitch(menu, 'mihomo')).toContainText('не установлено');
  await engineSwitch(menu, 'mihomo').click();

  await expect(page.locator('#core-modal')).toBeVisible();
  await expect(tab(page, 'mihomo')).toHaveAttribute('aria-selected', 'true');
  const source = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]');
  await expect(source).toBeVisible();
  await expect(page.locator('#core-modal [data-core-source][data-core-engine="xray"]')).toBeHidden();
  await expect(source.getByRole('button', { name: 'Выбрать источник' })).toBeVisible();
  await expect(page.locator('#core-modal-confirm-btn')).toBeHidden();
});

for (const [missing, running] of [['mihomo', 'xray'], ['xray', 'mihomo']]) {
  test(`an installed ${missing} module waiting for its core remains visible in the service menu`, async ({ page }) => {
    await serveCores(page, { cores: [running], current: running });
    await page.goto('/');
    await page.evaluate((engine) => {
      const ids = window.XKeen.pageConfig.frontendModules.activeModuleIds;
      const at = ids.indexOf(`engine.${engine}`);
      if (at >= 0) ids.splice(at, 1);
      document.querySelector(`#core-modal [data-core-source][data-core-engine="${engine}"]`).dataset.firstInstall = 'true';
    }, missing);
    const menu = await openServiceMenu(page);
    await expect(engineSwitch(menu, missing)).toBeVisible();
    await expect(engineSwitch(menu, missing)).toContainText('не установлено');
    await engineSwitch(menu, missing).click();
    await expect(tab(page, missing)).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator(`#core-modal [data-core-source][data-core-engine="${missing}"] [data-core-source-action="prepare"]`)).toBeVisible();
  });
}

test('an absent Mihomo shows the selected source and installable version', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle', installed_release_tag: 'v1.19.20' },
    profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: true, stable: { tag: 'v1.19.20' } } }],
    platform: {},
  } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const source = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]');
  await expect(source.locator('[data-core-first-install-note]')).toBeVisible();
  await expect(source.locator('[data-core-first-source]')).toHaveText('Официальный Mihomo');
  await expect(source.getByRole('button', { name: 'Установить 1.19.20' })).toBeVisible();
  await expect(source.locator('[data-core-source-action="retry"]')).toBeHidden();
});

test('an absent Xray shows the selected source and installable version', async ({ page }) => {
  await serveCores(page, { cores: ['mihomo'], current: 'mihomo' });
  await page.route('**/api/xray/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Официальный Xray', release: { installable: true, stable: { tag: 'v26.11.9' } } }],
    platform: {},
  } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'xray').click();
  const source = page.locator('#core-modal [data-core-source][data-core-engine="xray"]');
  await expect(source.locator('[data-core-first-install-note]')).toBeVisible();
  await expect(source.locator('[data-core-first-source]')).toHaveText('Официальный Xray');
  await expect(source.getByRole('button', { name: 'Установить 26.11.9' })).toBeVisible();
});

test('an absent core names the version for an alternative source even with stale alpha state', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'prizrak-core', installed_profile_id: 'official', installed_asset_name: 'mihomo-linux-alpha-abcdef.gz', last_status: 'idle' },
    profiles: [{ profile_id: 'prizrak-core', display_name: 'Prizrak-Core', release: { installable: true, stable: { tag: 'v1.19.20' }, asset: { name: 'mihomo-linux-alpha-abcdef.gz' } } }], platform: {},
  } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const source = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]');
  await expect(source.getByRole('button', { name: 'Установить 1.19.20' })).toBeVisible();
});

test('an absent core offers retry when its source cannot be loaded', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ status: 503, json: { ok: false, error: 'Источник недоступен' } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const source = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]');
  await expect(source.locator('[data-core-first-status]')).toBeVisible();
  await expect(source.getByRole('button', { name: 'Повторить проверку' })).toBeVisible();
  await expect(source.locator('[data-core-source-action="prepare"]')).toBeDisabled();
});

test('an absent core explains why the selected release cannot be installed', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: false, reason: 'asset_missing' } }], platform: {},
  } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const source = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]');
  await expect(source.locator('[data-core-first-status]')).toContainText('нет сборки для архитектуры');
  await expect(source.locator('[data-core-source-action="prepare"]')).toBeDisabled();
});

test('an absent core cannot use a stale release after source loading fails', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  let fail = false;
  await page.route('**/api/mihomo/core-profiles', route => fail
    ? route.fulfill({ status: 503, json: { ok: false, error: 'Источник недоступен' } })
    : route.fulfill({ json: { ok: true, data: { state: { selected_profile_id: 'official' }, profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {} } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const source = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]');
  await expect(source.locator('[data-core-source-action="prepare"]')).toBeEnabled();
  fail = true;
  await source.getByRole('button', { name: 'Выбрать источник' }).click();
  await page.locator('#mihomo-core-source-modal').getByRole('button', { name: 'Закрыть выбор источника' }).click();
  await expect(source.locator('[data-core-source-action="prepare"]')).toBeDisabled();
});

test('first installation restarts the panel and reloads after the new process starts', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.route('**/api/mihomo/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: { confirmation_id: 'first', first_install: true, profile: {}, release: {} } } }));
  await page.route('**/api/mihomo/core-install/apply', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op' } } }));
  await page.route('**/api/mihomo/core-install/status?*', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op', first_install: true, status: 'succeeded', phase: 'complete', progress: 100 } } }));
  let restartCount = 0;
  let instance = 'old';
  await page.route('**/api/modules/instance', route => route.fulfill({ json: { ok: true, instance } }));
  await page.route('**/api/modules/restart', route => { restartCount += 1; instance = 'new'; return route.fulfill({ json: { ok: true, restart_requested: true } }); });
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').getByRole('button', { name: 'Установить 1.19.20' }).click();
  const dialog = page.locator('#mihomo-core-install-modal');
  await expect(dialog.locator('[data-core-install-description]')).toContainText('без переключения');
  await dialog.getByRole('button', { name: 'Установить', exact: true }).click();
  await expect.poll(() => restartCount).toBe(1);
  await expect(dialog).toBeHidden({ timeout: 10000 });
});

test('core download shows measured bytes and speed and distributes five steps', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.route('**/api/mihomo/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: { confirmation_id: 'first', first_install: true, profile: {}, release: {} } } }));
  await page.route('**/api/mihomo/core-install/apply', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'download-op', first_install: true, status: 'running', phase: 'download', progress: 8 } } }));
  let polls = 0;
  let release;
  let releaseThird;
  const later = new Promise(resolve => { release = resolve; });
  const third = new Promise(resolve => { releaseThird = resolve; });
  await page.route('**/api/mihomo/core-install/status?*', async route => {
    polls += 1;
    if (polls > 1) await later;
    if (polls > 2) await third;
    await route.fulfill({ json: { ok: true, operation: { operation_id: 'download-op', first_install: true, status: 'running', phase: 'download', progress: 12, downloaded_bytes: (polls === 1 ? 1 : 3) * 1048576, total_bytes: polls > 2 ? 0 : 8 * 1048576 } } });
  });
  try {
    await page.goto('/');
    const menu = await openServiceMenu(page);
    await engineSwitch(menu, 'mihomo').click();
    await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').getByRole('button', { name: 'Установить 1.19.20' }).click();
    const dialog = page.locator('#mihomo-core-install-modal');
    await dialog.getByRole('button', { name: 'Установить', exact: true }).click();
    const note = dialog.locator('[data-core-install-progress-note]');
    await expect(note).toContainText('1,0 из 8,0 МБ');
    await expect(note).not.toContainText('Мбит/с');
    const geometry = await dialog.locator('[data-core-install-steps]').evaluate(el => ({ box: el.getBoundingClientRect().width, steps: [...el.children].map(node => node.getBoundingClientRect().width) }));
    expect(geometry.steps).toHaveLength(5);
    expect(geometry.steps.reduce((a, b) => a + b, 0)).toBeGreaterThan(geometry.box * 0.9);
    release();
    await expect(note).toContainText('3,0 из 8,0 МБ');
    await expect(note).toContainText('Мбит/с');
    releaseThird();
    await expect(note).toHaveText('3,0 МБ');
  } finally { release(); releaseThird(); }
});

test('active Xray update uses seven full-width steps and stays readable on mobile', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/xray/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', detected_version: '26.9.9', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v26.11.9' } } }], platform: {},
  } } }));
  await page.route('**/api/xray/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: {
    confirmation_id: 'update', first_install: false, profile: { display_name: 'Официальный Xray' },
    release: { stable: { tag: 'v26.11.9' }, asset: { name: 'Xray-linux-arm64-v26.11.9.zip' }, checksum: { sha256: '0123456789abcdef'.repeat(4) } },
  } } }));
  await page.route('**/api/xray/core-install/apply', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'update-op', status: 'running', phase: 'download', progress: 8 } } }));
  await page.route('**/api/xray/core-install/status?*', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'update-op', status: 'running', phase: 'download', progress: 12, downloaded_bytes: 1048576, total_bytes: 0 } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'xray').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="xray"] [data-core-source-action="prepare"]').click();
  const dialog = page.locator('#xray-core-install-modal');
  const footer = dialog.locator('.modal-actions');
  const checkMobileFooter = async () => {
    const [cancel, apply] = await Promise.all([
      footer.locator('[data-core-source-action="close-confirm"]').boundingBox(),
      footer.locator('[data-core-source-action="apply"]').boundingBox(),
    ]);
    expect(cancel.y).toBeCloseTo(apply.y, 0);
    expect(cancel.width).toBeCloseTo(apply.width, 0);
    expect(cancel.height).toBeGreaterThanOrEqual(44);
    await expect(footer).toBeInViewport({ ratio: 1 });
  };
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  await page.setViewportSize({ width: 390, height: 650 });
  await checkMobileFooter();
  await expect(dialog.locator('.modal-content')).toHaveCSS('background-image', /linear-gradient/);
  await dialog.locator('.modal-content').screenshot({ path: testInfo.outputPath('mobile-confirm-install.png') });
  await dialog.getByRole('button', { name: 'Установить', exact: true }).click();
  await expect(dialog.locator('[data-core-install-progress-note]')).toHaveText('1,0 МБ');
  await page.setViewportSize({ width: 1440, height: 900 });
  const geometry = await dialog.locator('[data-core-install-steps]').evaluate(el => ({ box: el.getBoundingClientRect().width, steps: [...el.children].map(node => node.getBoundingClientRect().width) }));
  expect(geometry.steps).toHaveLength(7);
  expect(geometry.steps.reduce((a, b) => a + b, 0)).toBeGreaterThan(geometry.box * 0.9);
  await page.setViewportSize({ width: 390, height: 650 });
  await checkMobileFooter();
  await expect(dialog.locator('[data-core-install-progress]')).toHaveCSS('background-image', /linear-gradient/);
  await dialog.locator('.modal-content').screenshot({ path: testInfo.outputPath('mobile-install-progress.png') });
  await page.setViewportSize({ width: 320, height: 400 });
  await checkMobileFooter();
  const overflow = await dialog.locator('[data-core-install-progress]').evaluate(el => el.scrollWidth - el.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  const body = dialog.locator('.modal-body');
  expect(await body.evaluate(element => element.scrollHeight)).toBeGreaterThan(await body.evaluate(element => element.clientHeight));
  await body.evaluate(element => { element.scrollTop = element.scrollHeight; });
  await expect(dialog.locator('.xk-core-install-steps li').last()).toBeInViewport();
  await expect(footer).toBeInViewport({ ratio: 1 });
});

test('first Xray installation also restarts the panel once and reloads it', async ({ page }) => {
  await serveCores(page, { cores: ['mihomo'], current: 'mihomo' });
  await page.route('**/api/xray/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Official Xray', release: { installable: true, stable: { tag: 'v26.11.9' } } }], platform: {},
  } } }));
  await page.route('**/api/xray/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: { confirmation_id: 'first-xray', first_install: true, profile: {}, release: {} } } }));
  await page.route('**/api/xray/core-install/apply', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-xray-op' } } }));
  await page.route('**/api/xray/core-install/status?*', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-xray-op', first_install: true, status: 'succeeded', phase: 'complete', progress: 100 } } }));
  let restartCount = 0;
  let instance = 'old';
  await page.route('**/api/modules/instance', route => route.fulfill({ json: { ok: true, instance } }));
  await page.route('**/api/modules/restart', route => { restartCount += 1; instance = 'new'; return route.fulfill({ json: { ok: true, restart_requested: true } }); });
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'xray').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="xray"]').getByRole('button', { name: 'Установить 26.11.9' }).click();
  const dialog = page.locator('#xray-core-install-modal');
  await dialog.getByRole('button', { name: 'Установить', exact: true }).click();
  await expect.poll(() => restartCount).toBe(1);
  await expect(dialog).toBeHidden({ timeout: 10000 });
});

test('automatic restart blocks both restart buttons and sends only one request', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.route('**/api/mihomo/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: { confirmation_id: 'first', first_install: true, profile: {}, release: {} } } }));
  await page.route('**/api/mihomo/core-install/apply', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op' } } }));
  await page.route('**/api/mihomo/core-install/status?*', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op', first_install: true, status: 'succeeded', phase: 'complete', progress: 100 } } }));
  await page.route('**/api/modules/instance', route => route.fulfill({ json: { ok: true, instance: 'old' } }));
  let restartCount = 0;
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/api/modules/restart', async route => { restartCount += 1; await pending; await route.fulfill({ status: 503, json: { ok: false, error: 'Недоступно' } }); });
  try {
    await page.goto('/');
    const menu = await openServiceMenu(page);
    await engineSwitch(menu, 'mihomo').click();
    await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').getByRole('button', { name: 'Установить 1.19.20' }).click();
    await page.locator('#mihomo-core-install-modal').getByRole('button', { name: 'Установить', exact: true }).click();
    await expect.poll(() => restartCount).toBe(1);
    const installButton = page.locator('#mihomo-core-install-modal [data-core-source-action="restart-panel"]');
    const mainButton = page.locator('#core-modal [data-core-engine="mihomo"] [data-core-source-action="restart-panel"]');
    await expect(installButton).toBeDisabled();
    await expect(mainButton).toBeDisabled();
    await mainButton.evaluate(el => el.dispatchEvent(new MouseEvent('click', { bubbles: true })));
    expect(restartCount).toBe(1);
  } finally { release(); }
  await expect(page.locator('#mihomo-core-install-modal [data-core-source-action="restart-panel"]')).toBeEnabled();
});

test('first installation defers automatic restart while edits are unsaved', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.route('**/api/mihomo/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: { confirmation_id: 'first', first_install: true, profile: {}, release: {} } } }));
  await page.route('**/api/mihomo/core-install/apply', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op' } } }));
  await page.route('**/api/mihomo/core-install/status?*', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op', first_install: true, status: 'succeeded', phase: 'complete', progress: 100 } } }));
  let restartCount = 0;
  await page.route('**/api/modules/restart', route => { restartCount += 1; return route.fulfill({ json: { ok: true } }); });
  await page.goto('/');
  await page.waitForFunction(() => Boolean(window.XKeen?.ui?.configDirty));
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').getByRole('button', { name: 'Установить 1.19.20' }).click();
  await page.evaluate(() => window.XKeen.ui.configDirty.setDirty('file-manager', 'test-unsaved', true, { scopeLabel: 'Файлы' }));
  await page.locator('#mihomo-core-install-modal').getByRole('button', { name: 'Установить', exact: true }).click();
  await expect(page.locator('#mihomo-core-install-modal [data-core-source-action="restart-panel"]')).toBeEnabled();
  await page.waitForTimeout(2000);
  expect(restartCount).toBe(0);
});

test('core detection does not reload the page while first installation is finishing', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  let installed = false;
  let reads = 0;
  await page.route('**/api/xkeen/core', route => { reads += 1; return route.fulfill({ json: { ok: true, cores: installed ? ['xray', 'mihomo'] : ['xray'], currentCore: 'xray' } }); });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.route('**/api/mihomo/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: { confirmation_id: 'first', first_install: true, profile: {}, release: {} } } }));
  await page.route('**/api/mihomo/core-install/apply', route => { installed = true; return route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op' } } }); });
  let finishInstall;
  const pending = new Promise(resolve => { finishInstall = resolve; });
  await page.route('**/api/mihomo/core-install/status?*', async route => { await pending; await route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op', first_install: true, status: 'succeeded', phase: 'complete', progress: 100 } } }); });
  let instance = 'old';
  await page.route('**/api/modules/instance', route => route.fulfill({ json: { ok: true, instance } }));
  await page.route('**/api/modules/restart', route => { instance = 'new'; return route.fulfill({ json: { ok: true, restart_requested: true } }); });
  try {
    await page.goto('/');
    const menu = await openServiceMenu(page);
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await page.waitForTimeout(3000);
    await engineSwitch(menu, 'mihomo').click();
    await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').getByRole('button', { name: 'Установить 1.19.20' }).click();
    await page.locator('#mihomo-core-install-modal').getByRole('button', { name: 'Установить', exact: true }).click();
    await expect.poll(() => installed).toBe(true);
    const before = reads;
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    await expect.poll(() => reads).toBeGreaterThan(before);
    await page.waitForTimeout(1500);
    await expect(page.locator('#mihomo-core-install-modal')).toBeVisible();
  } finally { finishInstall(); }
  await expect(page.locator('#mihomo-core-install-modal')).toBeHidden({ timeout: 10000 });
});

test('an open dialog reconciles a core installed after its initial list was read', async ({ page }) => {
  let installed = false;
  let releaseProfiles;
  const profilesReady = new Promise(resolve => { releaseProfiles = resolve; });
  await page.route('**/api/xkeen/status', route => route.fulfill({ json: { ok: true, running: true, core: 'xray' } }));
  await page.route('**/api/xkeen/core', route => route.fulfill({ json: { ok: true, cores: installed ? ['xray', 'mihomo'] : ['xray'], currentCore: 'xray' } }));
  await page.route('**/api/cores/versions', route => route.fulfill({ json: { ok: true, cores: {
    xray: { installed: true, version: '26.9.9' }, mihomo: { installed, version: installed ? '1.19.20' : null },
  } } }));
  await page.route('**/api/mihomo/core-profiles', async route => {
    await profilesReady;
    installed = true;
    return route.fulfill({ json: { ok: true, data: {
      state: { selected_profile_id: 'official', detected_version: '1.19.20', last_status: 'succeeded' },
      profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
    } } });
  });
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  await expect(tab(page, 'mihomo')).toContainText('Не установлено');
  releaseProfiles();
  await expect(tab(page, 'mihomo')).toContainText('Установлено');
});

test('a newly installed core still offers panel restart after reopening the page', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', detected_version: '1.19.20', last_status: 'succeeded' },
    profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.goto('/');
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').evaluate(el => { el.dataset.firstInstall = 'true'; el.dispatchEvent(new CustomEvent('xkeen:core-installation-state')); });
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const source = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]');
  await expect(source.getByRole('button', { name: 'Перезапустить панель' })).toBeVisible();
  await expect(source.locator('[data-core-source-action="prepare"]')).toBeDisabled();
});

test('restart prompt and switch action fit when the viewport has room', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', detected_version: '1.19.20', last_status: 'succeeded' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.goto('/');
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').evaluate(el => { el.dataset.firstInstall = 'true'; el.dispatchEvent(new CustomEvent('xkeen:core-installation-state')); });
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const geometry = await page.locator('#core-modal .xk-core-modal-body').evaluate(el => ({ height: el.clientHeight, scroll: el.scrollHeight }));
  expect(geometry.scroll).toBeLessThanOrEqual(geometry.height + 1);
  await expect(page.locator('#core-modal-confirm-btn')).toBeInViewport();
});

test('restart wait is visible immediately and recovers when the request fails', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', detected_version: '1.19.20', last_status: 'succeeded' },
    profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  let finishRestart;
  const restartResponse = new Promise(resolve => { finishRestart = resolve; });
  await page.route('**/api/modules/restart', async route => {
    await restartResponse;
    await route.fulfill({ status: 503, json: { ok: false, error: 'Перезапуск недоступен' } });
  });
  await page.goto('/');
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').evaluate(el => { el.dataset.firstInstall = 'true'; el.dispatchEvent(new CustomEvent('xkeen:core-installation-state')); });
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  const section = page.locator('#core-modal [data-core-source][data-core-engine="mihomo"] [data-core-restart-needed]');
  const button = section.locator('[data-core-source-action="restart-panel"]');
  try {
    await button.click();
    await expect(button).toBeDisabled();
    await expect(button).toContainText('Перезапускаем');
    await expect(section.locator('[data-core-restart-elapsed]')).toContainText('Прошло 1 с', { timeout: 4000 });
  } finally { finishRestart(); }
  await expect(button).toBeEnabled();
  await expect(button).toHaveText('Перезапустить панель');
  await expect(section).toContainText('Перезапуск недоступен');
  await expect(section.locator('[data-core-restart-elapsed]')).toHaveCount(0);
});

test('restart reloads only after the panel process changes', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', detected_version: '1.19.20', last_status: 'succeeded' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  let instance = 'old';
  await page.route('**/api/modules/instance', route => route.fulfill({ json: { ok: true, instance } }));
  await page.route('**/api/modules/restart', route => route.fulfill({ json: { ok: true, restart_requested: true } }));
  await page.goto('/');
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').evaluate(el => { el.dataset.firstInstall = 'true'; el.dispatchEvent(new CustomEvent('xkeen:core-installation-state')); });
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"] [data-core-source-action="restart-panel"]').click();
  await page.waitForTimeout(2500);
  await expect(page.locator('#core-modal')).toBeVisible();
  instance = 'new';
  await expect(page.locator('#core-modal')).toBeHidden({ timeout: 10000 });
});

test('restart still waits for the new process when the restart response is lost', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', detected_version: '1.19.20', last_status: 'succeeded' },
    profiles: [{ profile_id: 'official', display_name: 'Official', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  let instance = 'old';
  await page.route('**/api/modules/instance', route => route.fulfill({ json: { ok: true, instance } }));
  await page.route('**/api/modules/restart', route => { instance = 'new'; return route.abort(); });
  await page.goto('/');
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').evaluate(el => { el.dataset.firstInstall = 'true'; el.dispatchEvent(new CustomEvent('xkeen:core-installation-state')); });
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"] [data-core-source-action="restart-panel"]').click();
  await expect(page.locator('#core-modal')).toBeHidden({ timeout: 10000 });
});

test('first installation confirmation shows restart wait while the request is pending', async ({ page }) => {
  await serveCores(page, { cores: ['xray'] });
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: { ok: true, data: {
    state: { selected_profile_id: 'official', last_status: 'idle' },
    profiles: [{ profile_id: 'official', display_name: 'Официальный Mihomo', release: { installable: true, stable: { tag: 'v1.19.20' } } }], platform: {},
  } } }));
  await page.route('**/api/mihomo/core-install/prepare', route => route.fulfill({ json: { ok: true, confirmation: { confirmation_id: 'first', first_install: true, profile: {}, release: {} } } }));
  await page.route('**/api/mihomo/core-install/apply', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op' } } }));
  await page.route('**/api/mihomo/core-install/status?*', route => route.fulfill({ json: { ok: true, operation: { operation_id: 'first-op', first_install: true, status: 'succeeded', phase: 'complete', progress: 100 } } }));
  let finishRestart;
  const restartResponse = new Promise(resolve => { finishRestart = resolve; });
  await page.route('**/api/modules/restart', async route => { await restartResponse; await route.fulfill({ json: { ok: true, restart_requested: true } }); });
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"]').getByRole('button', { name: 'Установить 1.19.20' }).click();
  const dialog = page.locator('#mihomo-core-install-modal');
  await dialog.getByRole('button', { name: 'Установить', exact: true }).click();
  const button = dialog.locator('[data-core-source-action="restart-panel"]');
  try {
    await expect(button).toContainText('Перезапускаем');
    await expect(dialog.locator('[data-core-restart-elapsed]')).toContainText('Прошло 1 с', { timeout: 4000 });
    const messageBox = await dialog.locator('[data-core-install-message]').boundingBox();
    const buttonBox = await button.boundingBox();
    expect(buttonBox.y - (messageBox.y + messageBox.height)).toBeGreaterThanOrEqual(12);
  } finally { finishRestart(); }
});

test('the only installed engine is shown active, and another installed one can be activated', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'] });
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'xray').click();

  await expect(tab(page, 'xray')).toHaveAttribute('aria-selected', 'true');
  await expect(tab(page, 'xray')).toContainText('Активно');
  await expect(tab(page, 'xray')).toBeEnabled();
  await expect(tab(page, 'mihomo')).toContainText('Установлено');
  await expect(page.locator('#core-modal-confirm-btn')).toBeHidden();

  await tab(page, 'mihomo').click();
  await expect(page.locator('#core-modal-confirm-btn')).toBeVisible();
  await expect(page.locator('#core-modal-confirm-btn')).toHaveText('Сделать Mihomo активным');
  await expect(page.locator('#core-modal-status')).toContainText('Служба xkeen перезапустится');
});

test('an active Mihomo router keeps Xray as a pending switch with confirmation', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'], current: 'mihomo' });
  await page.goto('/');
  const menu = await openServiceMenu(page);

  await expect(engineSwitch(menu, 'mihomo')).toHaveAttribute('aria-pressed', 'true');
  await engineSwitch(menu, 'xray').click();

  await expect(tab(page, 'xray')).toHaveAttribute('aria-selected', 'true');
  await expect(tab(page, 'xray')).toContainText('Установлено');
  await expect(tab(page, 'xray')).not.toContainText('Активно');
  await expect(tab(page, 'mihomo')).toContainText('Активно');
  await expect(page.locator('#core-modal-confirm-btn')).toBeVisible();
  await expect(page.locator('#core-modal-confirm-btn')).toHaveText('Сделать Xray активным');
});

test('a Mihomo-only router shows one Mihomo card', async ({ page }) => {
  await serveCores(page, { cores: ['mihomo'], current: 'mihomo' });
  await page.goto('/');
  await dropEngineModule(page, 'xray');
  const menu = await openServiceMenu(page);

  await expect(engineSwitch(menu, 'xray')).toBeHidden();
  await expect(engineSwitch(menu, 'mihomo')).toHaveAttribute('aria-pressed', 'true');
  // The card shows its state itself; the hover hint only names the action.
  // It used to keep the first aria-label, read before the engines arrived.
  await expect(engineSwitch(menu, 'mihomo')).toHaveAttribute('data-tooltip', 'Открыть управление ядром Mihomo');
  await engineSwitch(menu, 'mihomo').click();
  await expect(tab(page, 'mihomo')).toHaveAttribute('aria-selected', 'true');
  await expect(tab(page, 'mihomo')).toContainText('Активно');
});

// A stopped service (or a crashed core) has no running engine. The window
// names the one the panel last saw running and starts xkeen with the engine
// of the open tab.
async function serveStopped(page, { lastCore = null } = {}) {
  const posts = [];
  await page.route('**/api/xkeen/status', (route) => route.fulfill({ json: { ok: true, running: false, status: 'stopped', core: null } }));
  await page.route('**/api/xkeen/core', (route) => {
    if (route.request().method() === 'GET') {
      return route.fulfill({ json: { ok: true, cores: ['xray', 'mihomo'], currentCore: null, lastCore } });
    }
    posts.push(route.request().postDataJSON());
    return route.fulfill({ json: { ok: true, core: posts.at(-1).core, restarted: true } });
  });
  await page.route('**/api/cores/versions', (route) => route.fulfill({ json: { ok: true, cores: {
    xray: { installed: true, version: '26.9.9' }, mihomo: { installed: true, version: 'v1.19.14' },
  } } }));
  return posts;
}

test('a stopped service names the engine that ran last and starts the engine of the open tab', async ({ page }) => {
  const posts = await serveStopped(page, { lastCore: 'xray' });
  await page.goto('/');
  const menu = await openServiceMenu(page);
  const confirm = page.locator('#core-modal-confirm-btn');
  const status = page.locator('#core-modal-status');

  await expect(engineSwitch(menu, 'xray').locator('[data-xk-svc-core-last]')).toBeVisible();
  await expect(engineSwitch(menu, 'xray').locator('[data-xk-svc-core-note]')).toHaveText('26.9.9');
  await expect(engineSwitch(menu, 'mihomo').locator('[data-xk-svc-core-last]')).toBeHidden();

  await engineSwitch(menu, 'xray').click();
  await expect(tab(page, 'xray')).toContainText('Было активным');
  await expect(tab(page, 'xray').locator('[data-core-option-version]')).toHaveText('26.9.9');
  await expect(tab(page, 'mihomo').locator('[data-core-option-version]')).toHaveText('1.19.14');
  await expect(confirm).toHaveText('Запустить xkeen с Xray');
  await expect(status).toHaveText('Служба xkeen остановлена. Последним работало ядро Xray. Кнопка запустит службу с Xray.');

  // The button follows the tab: what is picked is what starts.
  await tab(page, 'mihomo').click();
  await expect(confirm).toHaveText('Запустить xkeen с Mihomo');
  await expect(status).toHaveText('Служба xkeen остановлена. Последним работало ядро Xray. Кнопка выберет Mihomo и запустит службу.');
  await confirm.click();
  await expect.poll(() => posts).toEqual([{ core: 'mihomo' }]);
});

test('a stopped service the panel never saw running offers both engines without a mark', async ({ page }) => {
  await serveStopped(page);
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await expect(menu.locator('[data-xk-svc-core-last]:visible')).toHaveCount(0);

  await engineSwitch(menu, 'xray').click();
  await expect(tab(page, 'xray')).toContainText('Установлено');
  await expect(page.locator('#core-modal-confirm-btn')).toHaveText('Запустить xkeen с Xray');
  await expect(page.locator('#core-modal-status')).toHaveText('Служба xkeen остановлена. Кнопка выберет Xray и запустит службу.');
  await tab(page, 'mihomo').click();
  await expect(page.locator('#core-modal-confirm-btn')).toHaveText('Запустить xkeen с Mihomo');
});

// Both engines have an update. The window has one main action: while its
// footer offers to switch, the update of the card is an ordinary button.
const sourceProfiles = (engine, installed, latest) => ({
  ok: true,
  data: {
    engine_id: engine,
    platform: { machine: 'aarch64', opkg_arch: 'aarch64-3.10', endianness: 'le' },
    state: { selected_profile_id: 'official', installed_profile_id: 'official', last_status: 'idle', detected_version: installed, installed_release_tag: `v${installed}` },
    profiles: [{
      profile_id: 'official', display_name: engine === 'xray' ? 'Официальный Xray' : 'Официальный Mihomo', repo: 'x/y', description: '',
      release: { installable: true, stable: { tag: `v${latest}` }, asset: { name: `${engine}.zip` }, checksum: { sha256: 'a'.repeat(64) } },
    }],
  },
});

for (const [running, other] of [['xray', 'mihomo'], ['mihomo', 'xray']]) {
  test(`with ${running} running, the update of ${other} steps back while switching is offered`, async ({ page }) => {
    await serveCores(page, { cores: ['xray', 'mihomo'], current: running });
    await page.route('**/api/xray/core-profiles', (route) => route.fulfill({ json: sourceProfiles('xray', '26.9.9', '26.10.1') }));
    await page.route('**/api/mihomo/core-profiles', (route) => route.fulfill({ json: sourceProfiles('mihomo', '1.19.14', '1.19.32') }));
    await page.goto('/');
    const menu = await openServiceMenu(page);
    const update = (engine) => page.locator(`#core-modal [data-core-source][data-core-engine="${engine}"] [data-core-source-action="prepare"]`);

    await engineSwitch(menu, other).click();
    await expect(page.locator('#core-modal-confirm-btn')).toBeVisible();
    await expect(update(other)).toContainText('Обновить до');
    await expect(update(other)).toHaveClass(/btn-secondary/);
    await expect(update(other)).not.toHaveClass(/btn-primary/);

    // The running engine's tab offers no switch: its update is the main action.
    await tab(page, running).click();
    await expect(page.locator('#core-modal-confirm-btn')).toBeHidden();
    await expect(update(running)).toContainText('Обновить до');
    await expect(update(running)).toHaveClass(/btn-primary/);
  });
}

for (const [running, other] of [['xray', 'mihomo'], ['mihomo', 'xray']]) {
  for (const [size, width] of [['desktop', 1440], ['mobile', 390]]) {
    test(`switch action aligns with its explanation and matches button text for ${other} on ${size}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await serveCores(page, { cores: ['xray', 'mihomo'], current: running });
      await page.route('**/api/xray/core-profiles', route => route.fulfill({ json: sourceProfiles('xray', '26.9.9', '26.10.1') }));
      await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: sourceProfiles('mihomo', '1.19.14', '1.19.32') }));
      await page.goto('/');
      const menu = await openServiceMenu(page);
      await engineSwitch(menu, other).click();
      const button = page.locator('#core-modal-confirm-btn');
      const status = page.locator('#core-modal-status');
      const source = page.locator(`#core-modal [data-core-source][data-core-engine="${other}"] [data-core-source-action="open"]`);
      await expect(button).toBeVisible();
      await expect(status).toContainText('Служба xkeen перезапустится');
      const actual = await page.evaluate(({ buttonSelector, sourceSelector }) => {
        const button = document.querySelector(buttonSelector);
        const source = document.querySelector(sourceSelector);
        const status = document.querySelector('#core-modal-status');
        const row = button.parentElement;
        const rect = element => { const r = element.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height }; };
        const font = element => { const s = getComputedStyle(element); return [s.fontFamily, s.fontSize, s.fontWeight, s.lineHeight]; };
        const rowStyle = getComputedStyle(row);
        return { sameRow: row === status.parentElement, button: rect(button), status: rect(status), row: rect(row), padding: parseFloat(rowStyle.paddingLeft) + parseFloat(rowStyle.paddingRight), buttonFont: font(button), sourceFont: font(source) };
      }, { buttonSelector: '#core-modal-confirm-btn', sourceSelector: `#core-modal [data-core-source][data-core-engine="${other}"] [data-core-source-action="open"]` });
      expect(actual.sameRow).toBe(true);
      expect(actual.buttonFont).toEqual(actual.sourceFont);
      if (size === 'desktop') {
        expect(Math.abs((actual.button.y + actual.button.height / 2) - (actual.status.y + actual.status.height / 2))).toBeLessThan(2);
        expect(actual.button.x).toBeGreaterThan(actual.status.x);
      } else {
        expect(actual.button.y).toBeGreaterThan(actual.status.y);
        expect(Math.abs(actual.button.width - (actual.row.width - actual.padding - 2))).toBeLessThan(3);
      }
    });
  }
}

test('mobile Mihomo installation shows all file details in glass', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await serveCores(page, { cores: ['xray', 'mihomo'], current: 'mihomo' });
  const payload = sourceProfiles('mihomo', '1.19.14', '1.19.35');
  const profile = payload.data.profiles[0];
  profile.release.asset.name = 'prizrak-core-linux-arm64-v1.19.35-r1.gz';
  await page.route('**/api/mihomo/core-profiles', r => r.fulfill({ json: payload }));
  await page.route('**/api/mihomo/core-install/prepare', r => r.fulfill({ json: {
    ok: true, confirmation: { confirmation_id: 'mobile', profile, release: profile.release },
  } }));
  await page.goto('/');
  await engineSwitch(await openServiceMenu(page), 'mihomo').click();
  await page.locator('#core-modal [data-core-engine="mihomo"] [data-core-source-action="prepare"]').click();
  const dialog = page.locator('#mihomo-core-install-modal');
  const details = dialog.locator('[data-core-install-details]');
  await expect(details).toContainText(profile.release.checksum.sha256);
  for (const width of [320, 393]) {
    await page.setViewportSize({ width, height: 700 });
    await page.evaluate(t => window.XKeen.ui.applyTheme(t), width === 320 ? 'light' : 'dark');
    await expect(details).toHaveCSS('background-image', /linear-gradient/);
    await expect(dialog.locator('.modal-actions')).toBeInViewport({ ratio: 1 });
    expect(await details.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    await dialog.locator('.modal-content').screenshot({ path: testInfo.outputPath(`install-glass-${width}.png`) });
  }
});

test('reinstalling an inactive core explains that the current service keeps running', async ({ page }) => {
  await serveCores(page, { cores: ['xray', 'mihomo'], current: 'xray' });
  const payload = sourceProfiles('mihomo', '1.19.14', '1.19.14');
  await page.route('**/api/mihomo/core-profiles', route => route.fulfill({ json: payload }));
  await page.route('**/api/mihomo/core-install/prepare', route => route.fulfill({ json: {
    ok: true, confirmation: { confirmation_id: 'inactive', inactive_install: true, profile: payload.data.profiles[0], release: payload.data.profiles[0].release },
  } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'mihomo').click();
  await page.locator('#core-modal [data-core-source][data-core-engine="mihomo"] [data-core-source-action="prepare"]').click();
  const dialog = page.locator('#mihomo-core-install-modal');
  await expect(dialog.locator('[data-core-install-description]')).toContainText('без переключения и перезапуска');
  await expect(dialog.locator('[data-core-install-progress]')).toBeHidden();
});

test('an open core window follows the service when it stops and starts again', async ({ page }) => {
  await page.clock.install();
  let status = { ok: true, running: true, status: 'running', core: 'mihomo' };
  await page.route('**/api/xkeen/status', (route) => route.fulfill({ json: status }));
  await page.route('**/api/xkeen/core', (route) => route.fulfill({ json: {
    ok: true, cores: ['xray', 'mihomo'], currentCore: status.running ? status.core : null, lastCore: 'mihomo',
  } }));
  await page.route('**/api/cores/versions', (route) => route.fulfill({ json: { ok: true, cores: {
    xray: { installed: true, version: '26.9.9' }, mihomo: { installed: true, version: 'v1.19.14' },
  } } }));
  await page.goto('/');
  const menu = await openServiceMenu(page);
  await engineSwitch(menu, 'xray').click();
  const confirm = page.locator('#core-modal-confirm-btn');
  await expect(tab(page, 'mihomo')).toContainText('Активно');
  await expect(confirm).toHaveText('Сделать Xray активным');

  // The core crashed: the next status poll turns the switch into a start.
  status = { ok: true, running: false, status: 'stopped', core: null };
  await page.clock.fastForward(16000);
  await expect(tab(page, 'mihomo')).toContainText('Было активным');
  await expect(confirm).toHaveText('Запустить xkeen с Xray');
  await expect(page.locator('#core-modal-status')).toHaveText('Служба xkeen остановлена. Последним работало ядро Mihomo. Кнопка выберет Xray и запустит службу.');

  // Started again from the console: the window says so without reopening.
  status = { ok: true, running: true, status: 'running', core: 'mihomo' };
  await page.clock.fastForward(16000);
  await expect(tab(page, 'mihomo')).toContainText('Активно');
  await expect(confirm).toHaveText('Сделать Xray активным');
});
