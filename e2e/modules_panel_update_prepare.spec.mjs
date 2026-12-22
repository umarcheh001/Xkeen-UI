import { test, expect } from './fixtures.mjs';
import {
  server, panelUpdatePlan, runningStatus, installIdleLifecycleRoutes,
  installPanelPrepareRoutes, prepareStep, prepareReady, PANEL_ARCHIVE_BYTES,
} from './modules_manager_support.mjs';

// «Обновить до …» prepares the release and starts the operation from the verified plan.

const downloading = (bytes) => prepareStep({ phase: 'downloading', downloaded_bytes: bytes, total_bytes: PANEL_ARCHIVE_BYTES });

async function openModules(page) {
  await installIdleLifecycleRoutes(page);
  await page.route('**/api/modules/panel/update-check', (route) => route.fulfill({ json: server.update_check }));
  await page.route('**/api/modules/operations/apply', (route) => route.abort());
  await page.goto('/modules');
}

const updateButton = (page) => page.getByRole('button', { name: 'Обновить до v2.11.0' });
const updateDialog = (page) => page.getByRole('dialog', { name: 'Обновить панель до v2.11.0' });
const progressBox = (page) => page.locator('#modules-plan-progress .modules-plan-progress-box');

test('окно открывается сразу и показывает загрузку', async ({ page }) => {
  const calls = await installPanelPrepareRoutes(page, { steps: [prepareStep(), downloading(7444889)] });
  await openModules(page);
  await updateButton(page).click();

  await expect(updateDialog(page)).toBeVisible();
  await expect(updateDialog(page)).toContainText('Роутер скачивает выпуск с GitHub и проверяет его.');
  await expect(progressBox(page).locator('output')).toHaveText('2 из 7');
  await expect(progressBox(page)).toContainText('Загрузка архива');
  await expect(progressBox(page)).toContainText('7,1 из 12,0 МБ');
  await expect(page.locator('#modules-plan-apply')).toHaveText('Подготовка…');
  await expect(page.locator('#modules-plan-apply')).toBeDisabled();
  expect(calls.starts).toBe(1);
});

test('одно нажатие запускает установку проверенного выпуска', async ({ page }) => {
  const { plan_id } = panelUpdatePlan;
  const calls = await installPanelPrepareRoutes(page, { steps: [downloading(1048576), prepareReady()] });
  await openModules(page);
  let releaseApply;
  const held = new Promise((resolve) => { releaseApply = resolve; });
  const requests = [];
  const running = { ...runningStatus, operation: 'panel-update', scope: 'panel', module_id: null, version: '2.11.0', step: 'applying' };
  await page.route('**/api/modules/operations/status', (route) => route.fulfill({ json: requests.length ? running : server.status_none }));
  await page.route('**/api/modules/operations/apply', async (route) => {
    requests.push(route.request().postDataJSON());
    await held;
    return route.fulfill({ status: 202, json: { ok: true, operation_id: running.operation_id, status: running } });
  });
  await updateButton(page).click();

  await expect(updateDialog(page)).toContainText('2.10.0 → 2.11.0');
  await expect(progressBox(page)).toContainText('Запускаем обновление');
  await expect(progressBox(page)).toContainText('Выпуск скачан и проверен за 27 с.');
  await expect(progressBox(page).locator('output')).toHaveText('3 из 7');
  await expect(progressBox(page).locator('li[data-state="done"]')).toHaveCount(3);
  await expect(page.locator('#modules-plan-apply')).toHaveText('Обновление…');
  await expect(page.locator('#modules-plan-apply')).toBeDisabled();
  await expect.poll(() => requests).toEqual([{ operation: 'panel-update', plan_id }]);
  releaseApply();
  await expect(progressBox(page).locator('output')).toHaveText('4 из 7');
  expect(calls.starts).toBe(1);
  expect(requests).toHaveLength(1);
});

test('другая версия требует подтверждения', async ({ page }) => {
  const plan = { ...panelUpdatePlan, target_version: '2.12.0' };
  await installPanelPrepareRoutes(page, { steps: [prepareReady(plan)] });
  await openModules(page);
  const requests = [];
  await page.route('**/api/modules/operations/apply', (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ status: 409, json: { ok: false, code: 'operation_plan_stale' } });
  });
  await updateButton(page).click();

  const dialog = page.getByRole('dialog', { name: 'Обновить панель до v2.12.0' });
  await expect(dialog).toContainText('Версия выпуска изменилась.');
  const apply = dialog.getByRole('button', { name: 'Обновить', exact: true });
  await expect(apply).toBeEnabled();
  expect(requests).toHaveLength(0);
  await apply.click();
  await expect.poll(() => requests).toEqual([{ operation: 'panel-update', plan_id: plan.plan_id }]);
});

test('новый модуль диагностики назван понятно в плане обновления', async ({ page }) => {
  const plan = { ...panelUpdatePlan, affected_module_ids: ['core', 'tool.server-diagnostics'] };
  await installPanelPrepareRoutes(page, { steps: [prepareReady(plan)] });
  await openModules(page);
  const moduleNames = { ...server.installed.module_names };
  delete moduleNames['tool.server-diagnostics'];
  await page.route('**/api/modules/installed', (route) => route.fulfill({ json: { ...server.installed, module_names: moduleNames } }));
  await page.route('**/api/modules/available', (route) => route.fulfill({ json: {
    ...server.available, modules: server.available.modules.filter((item) => item.id !== 'tool.server-diagnostics'),
  } }));
  await page.reload();
  await updateButton(page).click();
  await expect(updateDialog(page)).toContainText('Xkeen UI Core, Диагностика серверов');
});

test('архив из кэша', async ({ page }) => {
  await installPanelPrepareRoutes(page, { steps: [prepareReady(panelUpdatePlan, { cached: true, finished_at: 1003 })] });
  await openModules(page);
  await updateButton(page).click();

  await expect(progressBox(page)).toContainText('Выпуск уже был скачан и проверен. Файлы панели пока не тронуты.');
  await expect(updateDialog(page)).toContainText('План не применён.');
});

test('мобильное окно обновления использует компактный крестик и Liquid Glass', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 393, height: 850 });
  await page.addInitScript(() => localStorage.setItem('xkeen-theme', 'dark'));
  await installPanelPrepareRoutes(page, { steps: [prepareReady(panelUpdatePlan, { cached: true })] });
  await openModules(page);
  await updateButton(page).click();
  const dialog = updateDialog(page);
  const close = dialog.getByRole('button', { name: 'Закрыть окно' });
  await expect(progressBox(page)).toBeVisible();

  for (const glass of [false, true]) {
    await page.locator('html').evaluate((html, enabled) => html.toggleAttribute('data-xk-liquid-glass', enabled), glass);
    for (const width of [320, 393]) {
      await page.setViewportSize({ width, height: 850 });
      await expect(close).toHaveCSS('width', '32px');
      await expect(close).toHaveCSS('height', '32px');
      await expect(dialog.locator('#modules-plan-apply')).toBeInViewport();
      expect(await dialog.locator('.modules-plan-body').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    }
  }

  for (const theme of ['dark', 'light']) {
    await page.locator('html').evaluate((html, theme) => { html.dataset.theme = theme; }, theme);
    for (const surface of [dialog, dialog.locator('.modules-plan-head'), dialog.locator('.modules-plan-facts'),
      dialog.locator('.modules-warning'), progressBox(page), dialog.locator('.modules-plan-actions')]) {
      await expect(surface).toHaveCSS('background-image', /linear-gradient/);
    }
    await dialog.screenshot({ path: testInfo.outputPath(`panel-update-glass-${theme}.png`), animations: 'disabled' });
  }

  await close.click();
  await expect(dialog).toBeHidden();
});

test('мобильный экран модулей получает стеклянную иерархию как DevTools', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 393, height: 850 });
  await page.addInitScript(() => localStorage.setItem('xkeen-theme', 'dark'));
  await openModules(page);
  await expect(page.locator('.modules-summary')).toBeVisible();
  await expect(page.locator('.modules-list')).toBeVisible();

  await page.locator('html').evaluate((html) => html.setAttribute('data-xk-liquid-glass', ''));
  const surfaces = page.locator('.modules-header, .modules-summary, .modules-list, .modules-summary .xk-summary-stat');
  await expect(surfaces).toHaveCount(6);
  for (const surface of [page.locator('.modules-header'), page.locator('.modules-summary'), page.locator('.modules-list'),
    page.locator('.modules-summary .xk-summary-stat').first()]) {
    await expect(surface).toHaveCSS('background-image', /linear-gradient/);
    await expect(surface).toHaveCSS('border-radius', /(?:10|12)px/);
  }
  await expect(page.locator('.modules-tabs .top-tab-btn.active')).toHaveCSS('background-image', /linear-gradient/);
  await expect(page.locator('.modules-summary .xk-summary-switch')).toHaveCSS('background-image', /linear-gradient/);
  await expect(page.locator('.modules-header .modules-tabs')).toHaveCSS('border-bottom-left-radius', '10px');
  await expect(page.locator('.modules-list-header')).toHaveCSS('border-radius', '10px');
  await expect(page.locator('.modules-tile-menu-button').first()).toHaveCSS('width', '32px');
  await expect(page.locator('.modules-tile-menu-button').first()).toHaveCSS('height', '32px');
  await page.screenshot({ path: testInfo.outputPath('modules-glass-mobile.png'), fullPage: true, animations: 'disabled' });
});

test('Отмена зовёт отмену и закрывает окно', async ({ page }) => {
  const calls = await installPanelPrepareRoutes(page, { steps: [downloading(1048576)] });
  await openModules(page);
  await updateButton(page).click();
  await expect(progressBox(page).locator('output')).toHaveText('2 из 7');

  await page.locator('#modules-plan-cancel').click();

  await expect(updateDialog(page)).toBeHidden();
  await expect.poll(() => calls.cancels).toBe(1);
});

test('Отмена до ответа на запуск всё равно отменяет подготовку', async ({ page }) => {
  let answerStart;
  const holdStart = new Promise((resolve) => { answerStart = resolve; });
  const calls = await installPanelPrepareRoutes(page, { steps: [downloading(1048576)], holdStart });
  await openModules(page);
  await updateButton(page).click();
  await expect(updateDialog(page)).toBeVisible();
  await expect.poll(() => calls.starts).toBe(1);

  await page.locator('#modules-plan-cancel').click();
  await expect(updateDialog(page)).toBeHidden();
  answerStart();

  await expect.poll(() => calls.cancels).toBe(1);
  await page.waitForTimeout(1500);
  expect(calls.polls).toBe(0);
});

test('повторное нажатие подхватывает подготовку', async ({ page }) => {
  const calls = await installPanelPrepareRoutes(page, { steps: [downloading(1048576), downloading(3145728)] });
  await openModules(page);
  await updateButton(page).click();
  await expect(progressBox(page)).toContainText('3,0 из 12,0 МБ');

  await page.locator('#modules-plan-close').click();
  await expect(updateDialog(page)).toBeHidden();
  expect(calls.cancels).toBe(0);
  await updateButton(page).click();

  await expect(updateDialog(page)).toBeVisible();
  await expect(progressBox(page)).toContainText('Загрузка архива');
  expect(calls.starts).toBe(2);
});

test('ошибка на шаге', async ({ page }) => {
  const failed = prepareStep({
    state: 'failed', phase: 'downloading', total_bytes: PANEL_ARCHIVE_BYTES, finished_at: 1005,
    error: { code: 'panel_update_unavailable', message: 'no trusted compatible panel update is available' },
  });
  await installPanelPrepareRoutes(page, { steps: [prepareStep(), failed] });
  await openModules(page);
  await updateButton(page).click();

  await expect(progressBox(page)).toHaveClass(/is-bad/);
  await expect(progressBox(page).locator('li').nth(1)).toHaveAttribute('data-state', 'failed');
  await expect(page.locator('#modules-plan-recheck')).toBeVisible();
  await expect(page.locator('#modules-plan-cancel')).toHaveText('Закрыть');
});

test('актуальная панель', async ({ page }) => {
  const current = {
    ...panelUpdatePlan, applicable: false, plan_id: null, target_version: '2.10.0',
    blockers: [{ code: 'panel_version_current', message: 'the selected catalog does not contain a newer panel release' }],
  };
  await installPanelPrepareRoutes(page, { steps: [prepareReady(current)] });
  await openModules(page);
  await updateButton(page).click();

  await expect(updateDialog(page)).toBeHidden();
  await expect(page.getByRole('dialog')).toBeHidden();
  await expect(updateButton(page)).toHaveCount(0);
});

test('уход с экрана останавливает опрос', async ({ page }) => {
  const calls = await installPanelPrepareRoutes(page, { steps: [downloading(1048576)] });
  await openModules(page);
  await updateButton(page).click();
  await expect.poll(() => calls.polls).toBeGreaterThan(0);

  // The open window covers the page; the panel's own navigation still runs.
  await page.locator('header .xk-header-btn-back').dispatchEvent('click');
  await expect(page).not.toHaveURL(/\/modules$/);
  await page.waitForTimeout(300);
  const seen = calls.polls;
  await page.waitForTimeout(2500);

  expect(calls.polls).toBe(seen);
});

test('сбой опроса', async ({ page }) => {
  const broken = (route) => route.fulfill({ status: 500, json: { ok: false, code: 'module_lifecycle_failed' } });
  await installPanelPrepareRoutes(page, { steps: [prepareStep(), broken, prepareReady()] });
  await openModules(page);
  await updateButton(page).click();

  await expect(progressBox(page)).toContainText('Готово к обновлению');
});

test('три сбоя опроса подряд краснят шаг, на котором шла работа', async ({ page }) => {
  const broken = (route) => route.fulfill({ status: 500, json: { ok: false, code: 'module_lifecycle_failed' } });
  await installPanelPrepareRoutes(page, { steps: [downloading(1048576), broken, broken, broken] });
  await openModules(page);
  await updateButton(page).click();

  await expect(progressBox(page)).toHaveClass(/is-bad/, { timeout: 15000 });
  await expect(progressBox(page).locator('li').nth(1)).toHaveAttribute('data-state', 'failed');
  await expect(progressBox(page).locator('li').nth(0)).toHaveAttribute('data-state', 'done');
  await expect(page.locator('#modules-plan-recheck')).toBeVisible();
});

test('подготовка, отменённая в другой вкладке, закрывает окно', async ({ page }) => {
  await installPanelPrepareRoutes(page, { steps: [downloading(1048576), prepareStep({ state: 'cancelled', finished_at: 1010 })] });
  await openModules(page);
  await updateButton(page).click();
  await expect(updateDialog(page)).toBeVisible();

  await expect(updateDialog(page)).toBeHidden();
  await expect(page.locator('#modules-error')).toBeEmpty();
});

test('операция не откатывается ниже 4 из 7', async ({ page }) => {
  await installPanelPrepareRoutes(page, { steps: [prepareReady()] });
  const running = { ...runningStatus, operation: 'panel-update', module_id: null, version: '2.11.0', step: 'downloading' };
  await openModules(page);
  await page.route('**/api/modules/operations/apply', (route) => route.fulfill({
    status: 202, json: { ok: true, operation_id: running.operation_id, status: running },
  }));
  await page.unroute('**/api/modules/operations/status');
  await page.route('**/api/modules/operations/status', (route) => route.fulfill({ json: running }));
  await updateButton(page).click();

  await expect(progressBox(page).locator('output')).toHaveText('4 из 7');
  await expect(progressBox(page).locator('li[data-state="done"]')).toHaveCount(3);
  // The runner checks its copy of the archive: the words say so, not «Замена файлов».
  await expect(progressBox(page).locator('strong')).toHaveText('Сверка копии архива');
});

test('повисший запрос статуса во время перезапуска не останавливает окно', async ({ page }) => {
  test.setTimeout(90_000);
  await installPanelPrepareRoutes(page, { steps: [prepareReady()] });
  const panel = { operation: 'panel-update', scope: 'panel', module_id: null, version: '2.11.0' };
  const running = { ...runningStatus, ...panel, step: 'applying' };
  const committed = {
    ...server.install_committed, ...panel, operation_id: running.operation_id,
    log: ['prepared', 'downloading', 'verifying', 'applying', 'state', 'restarting', 'health', 'committed']
      .map((step, index) => ({ step, at: 1791463146 + index })),
  };
  let phase = 'idle';
  let hung = 0;
  await openModules(page);
  await page.route('**/api/modules/operations/apply', (route) => {
    phase = 'running';
    return route.fulfill({ status: 202, json: { ok: true, operation_id: running.operation_id, status: running } });
  });
  await page.unroute('**/api/modules/operations/status');
  await page.route('**/api/modules/operations/status', async (route) => {
    if (phase === 'idle') return route.fulfill({ json: server.status_none });
    if (phase === 'running') {
      // The panel went away while this question was on the way: no answer, no error.
      phase = 'restarted';
      hung += 1;
      return new Promise(() => {});
    }
    return route.fulfill({ json: committed });
  });
  await updateButton(page).click();

  await expect(page.getByRole('dialog', { name: 'Панель обновлена до v2.11.0' })).toBeVisible({ timeout: 40_000 });
  expect(hung).toBe(1);
});

test('сорванное на сверке обновление не откатывает полосу назад', async ({ page }) => {
  await installPanelPrepareRoutes(page, { steps: [prepareReady()] });
  const panel = { operation: 'panel-update', scope: 'panel', module_id: null, version: '2.11.0' };
  let current = { ...runningStatus, ...panel, step: 'verifying' };
  await openModules(page);
  await page.route('**/api/modules/operations/apply', (route) => route.fulfill({
    status: 202, json: { ok: true, operation_id: current.operation_id, status: current },
  }));
  await page.unroute('**/api/modules/operations/status');
  await page.route('**/api/modules/operations/status', (route) => route.fulfill({ json: current }));
  await updateButton(page).click();
  await expect(progressBox(page).locator('output')).toHaveText('4 из 7');

  current = {
    ...server.interrupted, ...panel, operation_id: current.operation_id, step: 'verifying',
    log: [{ step: 'prepared', at: 1791463146.9 }, { step: 'downloading', at: 1791463147.1 }, { step: 'verifying', at: 1791463147.3 }],
  };

  await expect(progressBox(page)).toHaveClass(/is-bad/);
  await expect(progressBox(page).locator('li[data-state="done"]')).toHaveCount(3);
  await expect(progressBox(page).locator('li').nth(3)).toHaveAttribute('data-state', 'failed');
  await expect(progressBox(page).locator('output')).toHaveText('3 из 7');
});
