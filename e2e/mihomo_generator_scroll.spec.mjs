import { test, expect } from './fixtures.mjs';

test.use({ hasTouch: true });

function readYaml(page) {
  return page.evaluate(() => window.__xkeenEditors?.find(editor => editor.getValue().includes('proxy-groups:'))?.getValue());
}

test('Xkeen Router Universal exposes the compact preset and optional ads package', async ({ page }) => {
  await page.goto('/mihomo_generator');
  const profile = page.locator('#profileSelect');
  await profile.selectOption('router_universal');
  await expect(page.locator('#statusMessage')).toContainText('Добавьте подписку или узел');
  await expect(page.getByRole('button', { name: 'Применить', exact: true })).toBeDisabled();
  await expect.poll(() => readYaml(page)).toContain('name: Fastest');
  const packages = page.locator('.rule-group-checkbox');
  await expect(packages.filter({ visible: true })).toHaveCount(15);
  await expect(page.locator('.rule-group-checkbox:checked')).toHaveCount(4);
  await expect(page.locator('.rule-group-checkbox[value="Telegram"]')).toBeChecked();
  await expect(page.locator('.rule-group-checkbox[value="Ad-Filter"]')).not.toBeChecked();
  await page.getByRole('button', { name: 'Добавить узел' }).click();
  const card = page.locator('#proxiesList .proxy-card');
  await card.locator('select').first().selectOption('yaml');
  await card.locator('textarea').fill('- name: Local test\n  type: direct');
  await expect(page.getByRole('button', { name: 'Применить', exact: true })).toBeEnabled();
  await expect.poll(() => readYaml(page)).toContain('Local test');
  await profile.selectOption('router_custom');
  await expect(page.locator('.rule-group-checkbox[value="Ad-Filter"]')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Проверить', exact: true })).toBeEnabled();
});

test('Mihomo Generator keeps inputs and YAML reachable on a narrow phone', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-theme', 'light');
    localStorage.setItem('xkeen-liquid-glass', '1');
  });
  await page.goto('/mihomo_generator');
  const source = page.locator('#generator-source');
  const preview = page.locator('#generator-preview');
  const views = page.getByRole('navigation', { name: 'Рабочая область генератора' });
  await expect(source).toBeVisible();
  await expect(page.locator('html')).toHaveAttribute('data-xk-liquid-glass', '');
  for (const selector of ['.generator-page-header', '#generator-source .generator-section-panel', '#generator-source .generator-field-card', '#generator-source .generator-node-actions > .btn']) {
    await expect(page.locator(selector).first()).toHaveCSS('background-image', /linear-gradient/);
  }
  const heading = page.getByRole('heading', { level: 1, name: 'Mihomo генератор' });
  await expect(heading).toHaveCSS('font-size', '14px');
  const header = page.locator('.generator-page-header');
  expect((await header.boundingBox()).height).toBeLessThanOrEqual(56);
  const headerMenu = header.getByLabel('Меню страницы', { exact: true });
  const headerButtons = [header.getByRole('button', { name: 'Уведомления' }), header.getByRole('link', { name: 'Назад' }), headerMenu];
  for (const button of headerButtons) expect(await button.boundingBox()).toMatchObject({ width: 32, height: 32 });
  const removeButton = source.getByRole('button', { name: 'Удалить подписку' });
  const removeSubscription = await removeButton.boundingBox();
  const removeIcon = await removeButton.locator('svg').boundingBox();
  const subscriptionUrl = await source.getByRole('textbox', { name: 'URL подписки' }).boundingBox();
  expect(removeSubscription.width).toBe(removeSubscription.height);
  expect(removeIcon.x + removeIcon.width / 2).toBeCloseTo(removeSubscription.x + removeSubscription.width / 2, 0);
  expect(removeSubscription.y + removeSubscription.height).toBeCloseTo(subscriptionUrl.y + subscriptionUrl.height, 0);
  const nodeActions = source.locator('.generator-node-actions');
  await expect(nodeActions.locator('.generator-mobile-only').filter({ visible: true })).toHaveText(['Узел', 'Импорт', 'Заполнить']);
  const nodeButtons = await nodeActions.getByRole('button').evaluateAll(buttons => buttons.map(button => {
    const rect = button.getBoundingClientRect();
    return { y: rect.y, width: rect.width, fits: button.scrollWidth <= button.clientWidth };
  }));
  expect(nodeButtons).toHaveLength(3);
  expect(nodeButtons.every(button => button.fits && button.y === nodeButtons[0].y && Math.abs(button.width - nodeButtons[0].width) < 1)).toBe(true);
  const nodeGaps = await nodeActions.evaluate(row => {
    const panel = row.closest('.generator-section-panel');
    const frame = panel.getBoundingClientRect();
    const [first, second, third] = Array.from(row.children, button => button.getBoundingClientRect());
    return [first.left - frame.left - panel.clientLeft, second.left - first.right,
      third.left - second.right, frame.left + panel.clientLeft + panel.clientWidth - third.right];
  });
  for (const gap of nodeGaps) expect(gap).toBeCloseTo(8, 0);
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-mobile-source-320.png'), animations: 'disabled' });
  await expect(header.getByRole('link', { name: 'Модули и обновления' })).toBeHidden();
  await headerMenu.click();
  await expect(header.getByRole('link', { name: 'Модули и обновления' })).toBeVisible();
  await expect(header.getByRole('button', { name: 'Переключить тему' })).toBeVisible();
  const menuPanel = header.locator('.generator-header-menu-panel');
  const tiles = await menuPanel.locator('.xk-header-btn').evaluateAll(items => items.map(item => {
    const { x, width, height } = item.getBoundingClientRect();
    return { x, width, height };
  }));
  expect(new Set(tiles.map(tile => tile.x)).size).toBe(2);
  expect(tiles.every(tile => Math.abs(tile.width - tiles[0].width) < 1 && tile.height === 44)).toBe(true);
  await expect(menuPanel).toHaveCSS('background-image', /linear-gradient/);
  await expect(menuPanel).toHaveCSS('background-color', /^rgb\(/);
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-mobile-menu-320.png'), animations: 'disabled' });
  const closeHeaderMenu = header.getByRole('button', { name: 'Закрыть меню страницы' });
  expect(await closeHeaderMenu.boundingBox()).toMatchObject({ width: 32, height: 32 });
  await closeHeaderMenu.click();
  await expect(header.getByRole('button', { name: 'Выйти' })).toBeHidden();
  await expect(headerMenu).toBeFocused();
  const rules = source.locator('#generator-rules');
  await expect(rules.locator('input').first()).toBeHidden();
  await rules.getByText('Группы и правила', { exact: true }).click();
  await expect(rules.locator('input').first()).toBeVisible();
  await rules.getByText('Группы и правила', { exact: true }).click();
  await page.locator('#profileSelect').selectOption('router_universal');
  await expect(preview).toBeHidden();
  await views.getByRole('button', { name: 'Предпросмотр YAML' }).click();
  await expect(source).toBeHidden();
  await expect(preview).toBeVisible();
  await expect(preview.locator('#statusMessage')).toContainText('Добавьте подписку или узел');
  await expect.poll(() => readYaml(page)).toContain('name: Fastest');
  await expect(preview.locator('.cm-content')).toHaveClass(/cm-lineWrapping/);
  await expect(preview.locator('#generator-validation-log')).not.toHaveAttribute('open');
  const actions = preview.getByLabel('Действия с YAML');
  await expect(preview.locator('#previewToolbarHost')).toBeHidden();
  const fullscreen = preview.getByRole('button', { name: 'Полный экран' });
  const fullscreenBox = await fullscreen.boundingBox();
  for (const control of [actions, preview.locator('#validateBtn'), preview.locator('#applyBtn')]) {
    expect(await control.boundingBox()).toMatchObject({ y: fullscreenBox.y, height: fullscreenBox.height });
  }
  await fullscreen.click();
  const fullEditor = page.getByRole('dialog', { name: 'Редактор на весь экран' });
  await expect(fullEditor.locator('.cm-content')).toBeVisible();
  await page.evaluate(() => {
    Object.defineProperty(visualViewport, 'height', { configurable: true, value: 280 });
    Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 20 });
    visualViewport.dispatchEvent(new Event('resize'));
  });
  await expect(fullEditor).toHaveCSS('height', '280px');
  await expect(fullEditor).toHaveCSS('top', '20px');
  await page.keyboard.press('Escape');
  await expect(fullEditor).toBeHidden();
  await expect(preview.locator('.cm-content')).toBeVisible();
  await page.evaluate(() => {
    delete visualViewport.height;
    delete visualViewport.offsetTop;
    visualViewport.dispatchEvent(new Event('resize'));
  });
  await actions.click();
  await expect(preview.locator('#previewToolbarHost')).toBeVisible();
  await expect(preview.locator('[data-action-id="compare"]:visible')).toHaveCount(0);
  await expect(preview.getByLabel('Править YAML')).toBeVisible();
  await expect(preview.getByRole('button', { name: 'Копировать YAML' })).toBeVisible();
  await expect.poll(() => preview.locator('.generator-yaml-menu-panel').evaluate(panel => {
    const header = document.querySelector('.generator-page-header').getBoundingClientRect();
    return Math.abs(panel.getBoundingClientRect().top - Math.max(12, Math.round(header.bottom + 8)));
  })).toBeLessThanOrEqual(1);
  const commandRects = await preview.locator('.generator-yaml-menu-actions > button').evaluateAll(buttons => buttons.map(button => {
    const rect = button.getBoundingClientRect();
    return { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
  }));
  expect(commandRects).toHaveLength(4);
  const [first, second, third, fourth] = commandRects;
  expect(commandRects.every(rect => rect.height === 44 && Math.abs(rect.width - first.width) < 1)).toBe(true);
  expect(second.y).toBe(first.y);
  expect(fourth.y).toBe(third.y);
  expect(third.x).toBe(first.x);
  expect(fourth.x).toBe(second.x);
  expect(second.x).toBeGreaterThan(first.x + first.width);
  expect(third.y).toBeGreaterThan(first.y + first.height);
  await expect(preview.locator('.generator-yaml-menu-actions .generator-mobile-only:visible')).toHaveText(['Пересобрать', 'Копировать', 'Скачать', 'Сбросить']);
  const engineRect = await preview.locator('#mihomo-preview-engine-select').boundingBox();
  const closeYamlMenu = preview.getByRole('button', { name: 'Закрыть меню YAML' });
  const closeRect = await closeYamlMenu.boundingBox();
  expect(engineRect).toMatchObject({ y: closeRect.y, height: closeRect.height });
  expect(engineRect.x + engineRect.width).toBeLessThanOrEqual(closeRect.x);
  await expect(preview.locator('.generator-menu-heading #mihomo-preview-engine-select')).toBeVisible();
  const searchTools = await preview.locator('#previewToolbarHost button:visible').all();
  for (const tool of searchTools) {
    const box = await tool.boundingBox();
    expect(box.height).toBe(fullscreenBox.height);
    expect(box.y).toBeGreaterThan(engineRect.y + engineRect.height);
    expect(box.y + box.height).toBeLessThan(first.y);
  }
  await expect(preview.locator('#previewToolbarHost button[data-action-id="find"]')).toBeVisible();
  await expect(preview.locator('.generator-editor-menu-tools')).toHaveCSS('background-image', 'none');
  await expect(preview.locator('.generator-yaml-menu-panel')).toHaveCSS('background-image', /linear-gradient/);
  await expect(preview.locator('.generator-yaml-menu-actions > button').first()).toHaveCSS('background-image', /linear-gradient/);
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-mobile-menu.png'), animations: 'disabled' });
  expect(await closeYamlMenu.boundingBox()).toMatchObject({ width: fullscreenBox.width, height: fullscreenBox.height });
  await closeYamlMenu.click();
  await expect(actions).toBeFocused();
  await expect(preview.getByRole('button', { name: 'Копировать YAML' })).toBeHidden();
  await actions.click();
  await page.keyboard.press('Escape');
  await expect(preview.getByRole('button', { name: 'Копировать YAML' })).toBeHidden();
  await actions.click();
  await preview.locator('#previewToolbarHost button[data-action-id="find"]').click();
  await expect(preview.locator('.cm-search')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(preview.locator('.cm-search')).toBeHidden();
  await expect(preview.getByRole('button', { name: 'Копировать YAML' })).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  const code = await preview.locator('.CodeMirror').boundingBox();
  expect(code.y).toBeLessThan(220);
  expect(code.height).toBeGreaterThan(500);
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-mobile-320.png'), animations: 'disabled' });
  await page.setViewportSize({ width: 390, height: 844 });
  await headerMenu.click();
  await header.getByRole('button', { name: 'Переключить тему' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await headerMenu.click();
  await expect(header.getByRole('button', { name: 'Выйти' })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-header-menu.png'), animations: 'disabled' });
  await header.getByRole('button', { name: 'Закрыть меню страницы' }).click();
  await actions.click();
  await preview.locator('#mihomo-preview-engine-select').selectOption('monaco');
  await expect(preview.locator('#previewMonaco .monaco-editor')).toBeVisible({ timeout: 30_000 });
  await expect(preview.locator('.generator-editor-menu-tools')).toBeHidden();
  await expect(preview.locator('.generator-menu-heading #mihomo-preview-engine-select')).toBeVisible();
  await closeYamlMenu.click();
  await page.evaluate(() => window.scrollTo(0, 0));
  await actions.click();
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-mobile-menu-monaco-dark.png'), animations: 'disabled' });
  await page.evaluate(() => document.documentElement.removeAttribute('data-xk-liquid-glass'));
  for (const button of await preview.locator('.generator-yaml-menu-actions > button').all()) {
    await expect(button).toHaveCSS('height', '44px');
  }
  await page.evaluate(() => document.documentElement.setAttribute('data-xk-liquid-glass', ''));
  await preview.locator('#mihomo-preview-engine-select').selectOption('codemirror');
  await expect(preview.locator('.cm-content')).toBeVisible();
  await closeYamlMenu.click();
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-mobile-yaml.png'), animations: 'disabled' });
  await views.getByRole('button', { name: 'Настройка' }).click();
  await expect(page.locator('#profileSelect')).toHaveValue('router_universal');
  await expect(preview).toBeHidden();
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-mobile-source.png'), fullPage: true });
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(source).toBeVisible();
  await expect(preview).toBeVisible();
  await expect(views).toBeHidden();
  expect(await page.locator('#statusMessage').evaluate(node => {
    const editor = document.querySelector('#generator-preview .CodeMirror');
    return node.getBoundingClientRect().bottom <= editor.getBoundingClientRect().top;
  })).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-desktop.png'), fullPage: true });
});

test('Mihomo Generator aligns subscription refresh actions on mobile', async ({ page }, testInfo) => {
  const subscriptions = ['nl', 'pl'].map((region, index) => ({
    id: region, tag: `xray-sub:cp.landing-${region}.example.test`,
    interval_hours: 24, last_count: 2, next_update_ts: 1797000000 + 3600 * index,
  }));
  await page.route('**/api/mihomo/subscriptions', route => route.fulfill({ json: { ok: true, subscriptions } }));
  await page.setViewportSize({ width: 393, height: 740 });
  await page.goto('/mihomo_generator');
  const block = page.locator('#mihomoManagedSubscriptionsBlock');
  await expect(block).toBeVisible();
  if (!await block.evaluate(element => element.open)) await block.locator('summary').click();
  const item = block.locator('.mihomo-managed-sub-item').first();
  const itemButtons = item.getByRole('button');
  const bulk = block.locator('.generator-action-row');

  for (const width of [320, 393, 540]) {
    await page.setViewportSize({ width, height: 740 });
    const controls = await itemButtons.evaluateAll(buttons => buttons.map(button => button.getBoundingClientRect().toJSON()));
    expect(controls).toHaveLength(3);
    expect(controls.every(box => box.width === 36 && box.height === 36 && box.y === controls[0].y)).toBe(true);
    const bounds = await bulk.boundingBox();
    const [list, refresh, align] = await bulk.getByRole('button').evaluateAll(buttons => buttons.map(button => button.getBoundingClientRect().toJSON()));
    expect(list.top).toBeCloseTo(refresh.top, 0);
    expect(list.width).toBeCloseTo(refresh.width, 0);
    expect(list.height).toBeCloseTo(refresh.height, 0);
    expect(align.top).toBeGreaterThan(list.bottom);
    expect(align.left).toBeCloseTo(bounds.x, 0);
    expect(align.width).toBeCloseTo(bounds.width, 0);
    expect(await block.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
    if (width === 393) await block.screenshot({ path: testInfo.outputPath('mihomo-managed-subscriptions-phone.png') });
  }
});

test('Mihomo Generator aligns desktop inputs and uses the full width of the log', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 950 });
  await page.addInitScript(() => localStorage.setItem('xkeen-theme', 'dark'));
  await page.route('**/api/mihomo/validate_raw', route => route.fulfill({ json: {
    ok: true, log: 'Start initial configuration\nInitial configuration complete\nconfiguration file config.yaml test is successful',
  } }));
  await page.goto('/mihomo_generator');
  const source = page.locator('#generator-source');
  const narrowWidth = (await source.boundingBox()).width;
  expect(narrowWidth).toBeGreaterThanOrEqual(420);
  await page.setViewportSize({ width: 1920, height: 1080 });
  const wideWidth = (await source.boundingBox()).width;
  expect(wideWidth).toBeGreaterThan(narrowWidth + 50);
  const addNode = source.getByRole('button', { name: 'Добавить узел' });
  await expect.poll(() => addNode.evaluate(button => typeof button.onclick)).toBe('function');
  await addNode.click();
  const fields = source.locator('.proxy-advanced-grid > div');
  await source.getByText('Дополнительно', { exact: true }).click();
  const rects = await fields.evaluateAll(items => items.map(item => item.getBoundingClientRect().toJSON()));
  expect(rects).toHaveLength(5);
  expect(rects[0].top).toBe(rects[1].top);
  expect(rects[2].top).toBeGreaterThan(rects[0].bottom);
  expect(rects[2].top).toBe(rects[3].top);
  expect(rects[3].top).toBe(rects[4].top);
  await expect(source.locator('#ruleGroupsList')).toHaveCSS('grid-template-columns', /^(?:[\d.]+px ){2,}[\d.]+px$/);
  const nodeActions = await source.locator('.generator-node-actions > button').evaluateAll(items => items.map(item => item.offsetTop));
  expect(nodeActions).toHaveLength(3);
  expect(new Set(nodeActions).size).toBe(1);

  await page.getByRole('button', { name: 'Проверить', exact: true }).click();
  const result = page.locator('#mihomoResultModal');
  await expect(result).toBeVisible();
  await result.getByLabel('Закрыть', { exact: true }).click();
  const log = page.locator('#validationLog');
  const clear = page.getByRole('button', { name: 'Очистить', exact: true });
  await expect(log).toContainText('test is successful');
  const panelBox = await page.locator('.generator-validation-body').boundingBox();
  const logBox = await log.boundingBox();
  const clearBox = await clear.boundingBox();
  expect(logBox.width).toBeCloseTo(panelBox.width - 18, 0);
  expect(clearBox.y).toBeGreaterThanOrEqual(logBox.y + logBox.height);
  expect(clearBox.x + clearBox.width).toBeCloseTo(logBox.x + logBox.width, 0);
  await page.screenshot({ path: testInfo.outputPath('mihomo-generator-desktop-layout.png'), animations: 'disabled' });
  await clear.click();
  await expect(log).toBeEmpty();
  await expect(page.locator('#generator-validation-log')).not.toHaveAttribute('open');
});

test('Mihomo Generator keeps its document-scroll page contract', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 400 });
  await page.goto('/mihomo_generator');
  await expect(page.locator('body.mihomo-generator-page')).toBeVisible();

  await page.evaluate(() => {
    const spacer = document.createElement('div');
    spacer.dataset.generatorScrollProbe = '1';
    spacer.style.cssText = 'height: 1200px; width: 1px; pointer-events: none;';
    document.querySelector('.container.container-wide').appendChild(spacer);
  });

  const contract = await page.evaluate(() => {
    const body = document.body;
    const root = document.documentElement;
    return {
      bodyOverflowY: getComputedStyle(body).overflowY,
      rootOverflowY: getComputedStyle(root).overflowY,
      bodyScrollHeight: body.scrollHeight,
      bodyClientHeight: body.clientHeight,
      rootScrollHeight: root.scrollHeight,
      rootClientHeight: root.clientHeight,
      scrollY: window.scrollY,
      viewSectionCount: document.querySelectorAll('.view-section').length,
      panelHeaderCount: document.querySelectorAll('.panel-header').length,
    };
  });

  expect(['auto', 'visible'], 'Generator body overflow').toContain(contract.bodyOverflowY);
  expect(['auto', 'visible'], 'Generator root overflow').toContain(contract.rootOverflowY);
  expect(contract.viewSectionCount, 'Generator must not use a panel workspace').toBe(0);
  expect(contract.panelHeaderCount, 'Generator must not use the panel shell').toBe(0);
  expect(contract.bodyScrollHeight).toBeGreaterThanOrEqual(contract.bodyClientHeight);
  expect(contract.rootScrollHeight).toBeGreaterThan(contract.rootClientHeight);

  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);

  await page.locator('[data-generator-scroll-probe="1"]').evaluate((node) => node.remove());
});
