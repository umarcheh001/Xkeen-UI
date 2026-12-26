import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, settleAnimations, clickMihomoEditorAction } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1, locale: 'ru-RU' });

async function expectButtonRow(row, count, minimumHeight = 40) {
  const layout = await row.evaluate(element => {
    const buttons = [...element.children].filter(child => child.matches('button:not([hidden]), a[href]'));
    return buttons.map(button => {
      const { x, y, width, height } = button.getBoundingClientRect();
      return { x, y, width, height, fits: button.scrollWidth <= button.clientWidth + 1 };
    });
  });
  expect(layout).toHaveLength(count);
  for (const box of layout) {
    expect(box.y).toBeCloseTo(layout[0].y, 0);
    expect(box.width).toBeCloseTo(layout[0].width, 0);
    expect(box.height).toBeCloseTo(layout[0].height, 0);
    expect(box.height).toBeGreaterThanOrEqual(minimumHeight);
    expect(box.fits).toBe(true);
  }
  expect(layout.map(box => box.x)).toEqual([...new Set(layout.map(box => box.x))].sort((a, b) => a - b));
}

test.describe('desktop import controls', () => {
  test.use({ isMobile: false, hasTouch: false, viewport: { width: 1440, height: 960 } });

  test('keeps profile and backup actions in one desktop row with larger text', async ({ page }) => {
    await page.route('**/api/mihomo/profiles', route => route.fulfill({ json: [{ name: 'default.yaml', is_active: true }] }));
    await page.route('**/api/mihomo/backups?*', route => route.fulfill({ json: [{
      profile: 'default.yaml', filename: 'default.yaml.20261202-214020.bak', created_at: '2026-12-02T21:40:20',
    }] }));
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    await page.locator('#mihomo-profiles-link').click();
    await page.evaluate(() => document.documentElement.style.setProperty('--xk-font-scale', '1.5'));
    const panel = page.locator('#mihomo-profiles-panel');
    for (const id of ['mihomo-profiles-list', 'mihomo-backups-list']) {
      const actions = panel.locator(`#${id} .xk-mihomo-row-actions`);
      await expect(actions).toBeVisible();
      await expectButtonRow(actions, 3, 28);
    }
  });

  test('one wizard entry, visible hover and keyboard tooltips', async ({ page }) => {
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    const menu = page.locator('.xk-mihomo-menu-panel');
    await page.locator('.xk-mihomo-menu-trigger').click();
    await expect(menu.getByRole('button', { name: 'Импорт в Mihomo' })).toHaveCount(1);
    await expect(menu.getByRole('group', { name: 'Расширенные инструменты' }).getByRole('button')).toHaveCount(2);
    await menu.getByRole('button', { name: 'Импорт в Mihomo' }).click();
    const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
    const next = wizard.getByRole('button', { name: 'Продолжить' });
    const background = await next.evaluate(button => getComputedStyle(button).backgroundColor);
    await next.hover();
    const tip = wizard.locator('#xk-tooltip-portal');
    await expect(tip).toBeVisible();
    await expect(tip).toContainText('открывает настройки импорта');
    await expect.poll(() => next.evaluate(button => getComputedStyle(button).backgroundColor)).not.toBe(background);

    const inspect = wizard.getByRole('button', { name: 'Проверить источник' });
    await expect(inspect).toBeHidden();
    await wizard.getByText('Дополнительные настройки').click();
    await inspect.hover();
    await expect(tip).toContainText('без перехода к настройкам');
    await page.keyboard.press('Tab');
    await wizard.getByRole('button', { name: 'Диагностика HWID' }).focus();
    await expect(tip).toContainText('диагностику HWID');
    await wizard.getByRole('button', { name: 'Закрыть мастер' }).click();
    await expect(page.locator('#xk-tooltip-portal')).toBeHidden();
  });

  test('shows schema hover for XHTTP fields after scrolling the profile preview', async ({ page }) => {
    const yaml = '# Profile preview\n'.repeat(320) + [
      'proxies:',
      '- name: sample',
      '  type: vless',
      '  alpn:',
      '  - h2',
      '  - h3',
      '  xhttp-opts:',
      '    reuse-settings:',
      '      max-connections: 1',
      'rules:',
      '- MATCH,DIRECT',
    ].join('\n');
    await page.route('**/api/mihomo/subscription/wizard/**', route => {
      const action = route.request().url().split('/').pop();
      if (action === 'read') return route.fulfill({ json: { ok: true, source: {
        format: 'xray', origin: 'provider.example', source_token: 'source',
      } } });
      if (action === 'prepare') return route.fulfill({ json: { ok: true, candidate: 'prepared', yaml, editable: true } });
      return route.fulfill({ json: { ok: true, candidate: 'validated' } });
    });
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
    const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
    await wizard.getByLabel('Ссылка подписки', { exact: true }).fill('https://provider.example/full');
    await wizard.getByRole('button', { name: 'Продолжить' }).click();
    await wizard.getByLabel('Имя профиля', { exact: true }).fill('preview-hover');
    await wizard.getByRole('button', { name: 'Проверить', exact: true }).click();
    const scroller = wizard.locator('#mihomo-profile-preview .cm-scroller');
    await scroller.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await scroller.getByText('max-connections', { exact: true }).hover();
    const tooltip = wizard.locator('.xk-yaml-schema-hover');
    await expect(tooltip).toBeVisible();
    await expect(tooltip).toContainText('Максимум XHTTP-соединений');
  });
});

test('phone import opens with the keyboard dismissed and fits its advanced actions', async ({ page }, testInfo) => {
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  const url = wizard.getByLabel('Ссылка подписки');
  await expect(wizard.getByRole('button', { name: 'Закрыть мастер' })).toBeFocused();
  await expect(url).toHaveAttribute('type', 'url');
  await wizard.getByText('Дополнительные настройки').tap();
  const actions = wizard.locator('.xk-mihomo-wizard-special-actions');
  const inspect = actions.getByRole('button', { name: 'Проверить источник' });
  const nodes = actions.getByRole('button', { name: 'Узлы в текущий конфиг' });
  const hwid = actions.getByRole('button', { name: 'Диагностика HWID' });

  for (const viewport of [{ width: 320, height: 600 }, { width: 850, height: 390 }, { width: 393, height: 850 }]) {
    await page.setViewportSize(viewport);
    expect((await wizard.boundingBox()).y).toBeCloseTo(6, 0);
    const sources = await wizard.locator('.xk-mihomo-wizard-source label').evaluateAll(labels =>
      labels.map(label => ({ top: label.offsetTop, width: label.offsetWidth, fits: label.scrollWidth <= label.clientWidth + 1 }))
    );
    expect(sources).toHaveLength(3);
    expect(sources.every(source => source.top === sources[0].top && Math.abs(source.width - sources[0].width) <= 1 && source.fits)).toBe(true);
    const [area, left, right, bottom] = await Promise.all([actions, inspect, nodes, hwid].map(el => el.boundingBox()));
    expect(left.y).toBeCloseTo(right.y, 0);
    expect(left.height).toBeCloseTo(right.height, 0);
    expect(left.width).toBeCloseTo(right.width, 0);
    expect(left.x).toBeCloseTo(area.x, 0);
    expect(right.x + right.width).toBeCloseTo(area.x + area.width, 0);
    expect(bottom.y).toBeGreaterThan(left.y + left.height);
    expect(bottom.x).toBeCloseTo(area.x, 0);
    expect(bottom.width).toBeCloseTo(area.width, 0);
  }
  await wizard.screenshot({ path: testInfo.outputPath('mobile-import-actions.png'), animations: 'disabled' });
  await url.tap();
  await expect(url).toBeFocused();
});

test('mobile profile wizard carries Liquid Glass through the source form', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  const steps = wizard.locator('.xk-mihomo-wizard-steps');
  const advanced = wizard.locator('#mihomo-profile-advanced');
  const url = wizard.getByLabel('Ссылка подписки');
  const next = wizard.getByRole('button', { name: 'Продолжить' });
  await wizard.getByText('Дополнительные настройки').tap();
  await expect(wizard).toHaveCSS('border-radius', '16px');
  await expect(wizard.locator('form')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  for (const surface of [wizard.locator('header'), wizard.locator('footer'), steps.locator('[aria-current="step"]'), advanced, url]) {
    await expect(surface).toHaveCSS('background-image', /linear-gradient/);
  }
  await expect(wizard.getByLabel('Формат', { exact: true })).toHaveCSS('background-image', /url\(.+linear-gradient/);
  const selected = wizard.locator('.xk-mihomo-wizard-source label:has(:checked)');
  await expect(selected).toHaveText('Ссылка');
  await wizard.getByRole('radio', { name: 'Вставить текст' }).check();
  await expect(selected).toHaveText('Вставить текст');
  await expect(wizard.getByLabel('Содержимое источника')).toHaveCSS('background-image', /linear-gradient/);
  await wizard.getByRole('radio', { name: 'Ссылка', exact: true }).check();

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    await page.setViewportSize({ width: 320, height: 600 });
    await expect(next).toBeInViewport();
    expect(await steps.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await page.setViewportSize({ width: 393, height: 850 });
    await settleAnimations(wizard);
    await wizard.screenshot({ path: testInfo.outputPath(`profile-wizard-glass-${theme}.png`) });
  }
});

test('keeps native routing by default and asks which group the external template should use', async ({ page }, testInfo) => {
  await page.route('**/api/mihomo/subscription/catalog', route => route.fulfill({ json: {
    ok: true, items: [{ name: 'external.yaml', id: 'external', title: 'Внешний шаблон', usable: true }],
  } }));
  await page.route('**/api/mihomo/subscription/wizard/**', route => {
    const action = route.request().url().split('/').pop();
    if (action === 'read') return route.fulfill({ json: { ok: true, source: {
      format: 'mihomo', origin: 'feed.example', source_token: 'native', primary_groups: ['VPN', 'Other'],
      primary_group_required: true,
      subscription_usage: { upload: 0, download: 4 * 1024 ** 3, total: 16 * 1024 ** 3, expire: 1893456000 },
    } } });
    if (action === 'prepare') {
      expect(route.request().postDataJSON()).toMatchObject({ template: 'external', primary_group: 'Other' });
      return route.fulfill({ json: { ok: true, candidate: 'prepared', yaml: 'rules: [MATCH,DIRECT]', editable: true,
        warnings: ['Проверьте основную группу.'], routing_preview: {
        final: 'MATCH,VPN', graph: { primary: 'Other', attached: ['VPN'], outbounds: 3, providers: 1, dns_source: 'подписка' },
      } } });
    }
    return route.fulfill({ json: { ok: true, candidate: 'validated' } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  await wizard.getByLabel('Ссылка подписки', { exact: true }).fill('https://feed.example/profile');
  await wizard.getByRole('button', { name: 'Продолжить' }).click();
  await expect(wizard.locator('#mihomo-profile-source-summary')).toContainText('Осталось 12 ГиБ из 16 ГиБ · Действует до');
  const template = wizard.getByLabel('Шаблон', { exact: true });
  const primary = wizard.getByLabel('Основная группа подписки');
  await expect(template.locator('option:checked')).toHaveText('Маршрутизация провайдера');
  await expect(primary).toBeHidden();
  await template.selectOption('external');
  await expect(primary).toBeVisible();
  await wizard.getByRole('textbox', { name: 'Имя профиля' }).fill('chain');
  await wizard.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(primary).toHaveAttribute('aria-invalid', 'true');
  await primary.selectOption('Other');
  await wizard.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(wizard.getByRole('button', { name: 'Сохранить профиль' })).toBeVisible();
  await page.setViewportSize({ width: 1280, height: 900 });
  const detailsButton = wizard.getByRole('button', { name: 'Подробности' });
  const details = page.locator('#mihomo-profile-review-details');
  await expect(detailsButton).toHaveCSS('border-style', 'none');
  await expect(detailsButton).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  const headerEdit = wizard.locator('header #mihomo-profile-preview-engine-select + [data-profile-wizard="edit-yaml"]:has(+ [data-modal-expand])');
  await expect(headerEdit).toBeVisible();
  await page.setViewportSize({ width: 393, height: 850 });
  await expect(wizard.locator('.xk-mihomo-profile-preview-tools').getByRole('button', { name: 'Править YAML' })).toBeVisible();
  await page.setViewportSize({ width: 1280, height: 900 });
  await expect(headerEdit).toBeVisible();
  await expect(details).toBeHidden();
  await detailsButton.click();
  await expect(details.getByText('Основная группа «Other» → VPN')).toBeVisible();
  await expect(details.getByText('Проверьте основную группу.')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(details).toBeHidden();
  await expect(detailsButton).toBeFocused();
  await page.mouse.click(2, 2);
  await expect(wizard).toBeVisible();
  await wizard.screenshot({ path: testInfo.outputPath('mihomo-review-desktop.png'), animations: 'disabled' });
  const expand = wizard.getByRole('button', { name: 'На весь экран' });
  await expand.click();
  await expect(wizard).toHaveCSS('width', '1280px');
  await expect(wizard).toHaveCSS('height', '900px');
  await expect(expand).toHaveAttribute('aria-pressed', 'true');
  await expect(wizard.getByRole('button', { name: 'Сохранить профиль' })).toBeInViewport({ ratio: 1 });
  await wizard.screenshot({ path: testInfo.outputPath('mihomo-review-expanded.png'), animations: 'disabled' });
  await expand.click();
  await expect(wizard).toHaveCSS('width', '980px');
  await expect(expand).toHaveAttribute('aria-pressed', 'false');
  await wizard.locator('#mihomo-profile-preview-engine-select').selectOption('monaco');
  const monaco = wizard.locator('#mihomo-profile-preview-monaco .monaco-editor');
  await expect(monaco).toBeVisible();
  const standardWidth = (await monaco.boundingBox()).width;
  await expand.click();
  await expect.poll(async () => (await monaco.boundingBox()).width).toBeGreaterThan(standardWidth + 200);
  await wizard.getByRole('button', { name: 'Назад' }).click();
  await expect(wizard).not.toHaveAttribute('data-modal-expanded', '');
  await expect(expand).toBeHidden();
  await expect(wizard.locator('[data-profile-wizard="edit-yaml"]')).toBeHidden();
});

test('adds the first own rule using the profile API choices at a short viewport', async ({ page }, testInfo) => {
  let finishSave;
  const saving = new Promise(resolve => { finishSave = resolve; });
  await page.setViewportSize({ width: 704, height: 384 });
  await page.route('**/api/mihomo/profiles/default.yaml/own-rules', async route => {
    if (route.request().method() === 'GET') return route.continue();
    expect(route.request().postDataJSON()).toMatchObject({
      rules: [{ type: 'DOMAIN-SUFFIX', value: 'example.net', target: 'DIRECT' }],
    });
    await saving;
    return route.fulfill({ json: { ok: true, changed: true } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('#mihomo-profiles-link').click();
  await page.locator('tr[data-name="default.yaml"]').getByRole('button', { name: 'Свои правила' }).click();
  const dialog = page.getByRole('dialog', { name: 'Свои правила · default.yaml' });
  const download = dialog.getByRole('link', { name: 'Скачать YAML' });
  const save = dialog.getByRole('button', { name: 'Сохранить правила' });
  await expect(dialog.getByText('Своих правил пока нет.')).toBeVisible();
  await expectButtonRow(dialog.locator('footer'), 2);
  const downloadEvent = page.waitForEvent('download');
  await download.click();
  expect((await downloadEvent).suggestedFilename()).toBe('default.yaml');

  await dialog.getByRole('button', { name: 'Добавить правило' }).click();
  await dialog.getByLabel('Тип').selectOption('DOMAIN-SUFFIX');
  await expect(dialog.getByLabel('Значение')).toBeFocused();
  await dialog.getByLabel('Значение').fill('example.net');
  await dialog.getByLabel('Цель').selectOption('DIRECT');
  await expect(save).toBeInViewport({ ratio: 1 });
  await expect(download).toBeInViewport({ ratio: 1 });
  await dialog.getByRole('button', { name: 'Удалить' }).scrollIntoViewIfNeeded();
  await expect(save).toBeInViewport({ ratio: 1 });
  await dialog.screenshot({ path: testInfo.outputPath('mihomo-own-rules-short.png'), animations: 'disabled' });
  await save.click();
  try {
    await expect(save).toBeDisabled();
    await expect(save).toHaveAttribute('aria-busy', 'true');
    await expect(dialog.getByRole('status')).toHaveText('Проверяем правила…');
  } finally {
    finishSave();
  }
  await expect(dialog).toBeHidden();
});

test('mobile own rules carries Liquid Glass through fields and actions', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 393, height: 710 });
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.route('**/api/mihomo/profiles/default.yaml/own-rules', route => route.fulfill({ json: {
    ok: true,
    revision: 'glass',
    rules: [{ type: 'PROXY-PROVIDER', value: 'nodes', filter: '(?i)ru|russia', 'exclude-filter': '', 'exclude-type': 'ss|http' }],
    types: ['DOMAIN', 'PROXY-PROVIDER'],
    targets: ['DIRECT'],
    providers: [],
    proxy_providers: [{ name: 'nodes', nodes: [
      { name: '🇸🇪 Stockholm', type: 'vless', server: 'stockholm.example' },
      { name: '🇳🇱 Amsterdam', type: 'vless', server: 'amsterdam.example' },
      ...['Berlin', 'Helsinki', 'Warsaw', 'Paris', 'Vienna'].map(city => ({
        name: city, type: 'vless', server: `${city.toLowerCase()}.example`,
      })),
    ] }],
  } }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('#mihomo-profiles-link').click();
  await page.locator('tr[data-name="default.yaml"]').getByRole('button', { name: 'Свои правила' }).click();
  const dialog = page.getByRole('dialog', { name: 'Свои правила · default.yaml' });
  const fieldset = dialog.getByRole('group', { name: 'Фильтр провайдера 1' });
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  await expect(dialog).toHaveCSS('border-radius', '16px');
  await expect(dialog.locator('form')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  for (const surface of [dialog.locator('header'), fieldset, fieldset.getByLabel('Провайдер'),
    fieldset.getByLabel('Фильтр (регулярное выражение)'), fieldset.locator('.xk-mihomo-provider-node-picker'),
    fieldset.locator('[data-provider-node-row]').first(), dialog.locator('footer'), dialog.getByRole('button', { name: 'Сохранить правила' })]) {
    await expect(surface).toHaveCSS('background-image', /linear-gradient/);
  }
  await expect(dialog.getByRole('link', { name: 'Скачать YAML' })).toHaveCSS('background-image', /linear-gradient/);
  const nodes = fieldset.locator('[data-provider-nodes]');
  await expect(nodes.locator('[data-provider-node-row]')).toHaveCount(7);
  const layout = await dialog.evaluate(el => {
    const header = el.querySelector('header').getBoundingClientRect();
    const content = el.querySelector('.xk-mihomo-wizard-content').getBoundingClientRect();
    const list = el.querySelector('[data-provider-nodes]');
    const bottom = list.getBoundingClientRect().bottom;
    return {
      gap: content.top - header.bottom,
      fullRows: [...list.children].filter(row => row.getBoundingClientRect().bottom <= bottom + 0.5).length,
    };
  });
  expect(layout).toEqual({ gap: 0, fullRows: 6 });
  await page.setViewportSize({ width: 320, height: 600 });
  expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
  await fieldset.locator('.xk-mihomo-provider-node-picker').scrollIntoViewIfNeeded();
  await dialog.screenshot({ path: testInfo.outputPath('mihomo-own-rules-glass-phone.png'), animations: 'disabled' });
});

test('repairs a subscription rule conflict on a phone', async ({ page }) => {
  const profile = { name: 'remote.yaml', is_active: false, subscription: { subscription_usage: { expire: 1704067200 } } };
  const rule = { id: 'a'.repeat(32), type: 'DOMAIN', value: 'test.example', target: 'VPN', enabled: true,
    placement: 'before-provider', override_local: false };
  let attempts = 0;
  await page.setViewportSize({ width: 360, height: 600 });
  await page.route('**/api/mihomo/profiles', r => r.fulfill({ json: [profile] }));
  await page.route('**/api/mihomo/backups**', r => r.fulfill({ json: [] }));
  await page.route('**/api/mihomo/profiles/remote.yaml/own-rules', async route => {
    if (route.request().method() === 'GET') {
      return route.fulfill({ json: { ok: true, revision: 'old', rules: [rule], types: ['DOMAIN', 'RULE-SET'],
        targets: ['VPN', 'DIRECT'], providers: [],
        conflict: { id: rule.id, message: 'Цель VPN отсутствует.', targets: ['New VPN', 'DIRECT'], providers: [] } } });
    }
    const data = route.request().postDataJSON();
    expect(data).toMatchObject({ revision: 'old', retry_update: true });
    if (++attempts === 1) {
      expect(data.rules[0].enabled).toBe(false);
      expect(data.allow_disable).toBe(false);
      return route.fulfill({ status: 409, json: { code: 'own_rule_disable_confirmation', error: 'Подтвердите отключение.' } });
    }
    expect(data.rules[0]).toEqual({ ...rule, target: 'New VPN' });
    return route.fulfill({ json: { ok: true, changed: true } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('#mihomo-profiles-link').click();
  await expect(page.locator('tr[data-name="remote.yaml"]')).toContainText('Срок истёк');
  await page.getByRole('button', { name: 'Свои правила', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Свои правила · remote.yaml' });
  await expect(dialog.getByText('Цель VPN отсутствует.', { exact: false })).toBeVisible();
  await expect(dialog.getByRole('link', { name: 'Скачать YAML' })).toHaveAttribute('href', '/api/mihomo/profiles/remote.yaml?download=1');
  const enabled = dialog.getByLabel('Включено');
  const save = dialog.getByRole('button', { name: 'Сохранить и обновить' });
  await expect(save).toBeInViewport({ ratio: 1 });
  await enabled.uncheck();
  await save.click();
  await expect(dialog.getByLabel(/Разрешить отключение защиты/)).toBeVisible();
  await enabled.check();
  await dialog.getByLabel('Цель').selectOption('New VPN');
  expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
  await save.click();
  await expect(dialog).toBeHidden();
  expect(attempts).toBe(2);
});

test('keeps local-copy controls aligned and gives the profile name room', async ({ page }) => {
  const path = '**/api/mihomo/profiles/default.yaml';
  let copy;
  await page.route(path + '/own-rules', route => route.fulfill({ json: {
    ok: true, revision: 'manual', profile_changed: true, types: ['DOMAIN'], targets: ['REJECT'],
    rules: [{ type: 'DOMAIN', value: 'existing.example', target: 'REJECT', enabled: true, placement: 'before-provider' }],
  } }));
  await page.route(path + '/local-copy', route => {
    copy = route.request().postDataJSON();
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('#mihomo-profiles-link').click();
  const profile = page.locator('tr[data-name="default.yaml"]');
  const opener = profile.getByRole('button', { name: 'Свои правила' });
  const dialog = page.getByRole('dialog', { name: 'Свои правила · default.yaml' });
  const filename = dialog.getByLabel('Имя локальной копии');
  const save = dialog.getByRole('button', { name: 'Сохранить как локальную копию' });
  for (const size of [{ width: 1440, height: 960 }, { width: 320, height: 650 }]) {
    await page.setViewportSize(size);
    await expect(opener).toBeVisible();
    const nameBox = await profile.locator('.xk-mihomo-profile-identity').boundingBox();
    const openerBox = await opener.boundingBox();
    expect(openerBox.y - nameBox.y - nameBox.height).toBeGreaterThanOrEqual(5);
    await opener.click();
    await expect(filename).toHaveValue('default-local');
    await expect(dialog.getByLabel('Значение')).toHaveValue('existing.example');
    await expect(dialog.getByRole('button', { name: 'Сохранить правила' })).toBeEnabled();
    const [field, button] = await Promise.all([filename.boundingBox(), save.boundingBox()]);
    if (size.width > 720) {
      expect(field.y).toBeCloseTo(button.y, 0);
      expect(field.height).toBeCloseTo(button.height, 0);
      expect(button.x - field.x - field.width).toBeGreaterThanOrEqual(7);
    } else {
      expect(button.x).toBeCloseTo(field.x, 0);
      expect(button.width).toBeCloseTo(field.width, 0);
      expect(button.y - field.y - field.height).toBeGreaterThanOrEqual(7);
    }
    await dialog.getByRole('button', { name: 'Закрыть' }).click();
  }
  await opener.click();
  await filename.fill('default-copy');
  await save.click();
  await expect(dialog).toBeHidden();
  expect(copy).toEqual({ name: 'default-copy' });
});

test('excludes a provider node and creates a Smart group from profile choices', async ({ page }, testInfo) => {
  const excluded = 'FREE WhatsApp & Telegram';
  const flag = '🇸🇪';
  const node = { name: `${flag} Stockholm`, type: 'vless', provider: 'nodes' };
  let submitted;
  await page.route('**/api/mihomo/profiles/default.yaml/own-rules', route => {
    if (route.request().method() === 'GET') {
      return route.fulfill({ json: {
        ok: true, revision: 'old', rules: [], types: ['DOMAIN'], targets: ['REJECT', 'Services', 'Fastest'], providers: [],
        target_types: { Services: 'select', Fastest: 'url-test' },
        smart_supported: true, proxy_nodes: [node], proxy_providers: [{ name: 'nodes', nodes: [{ name: excluded }, node] }],
      } });
    }
    submitted = route.request().postDataJSON();
    return route.fulfill({ json: { ok: true, changed: true } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('#mihomo-profiles-link').click();
  await page.locator('tr[data-name="default.yaml"]').getByRole('button', { name: 'Свои правила' }).click();
  const dialog = page.getByRole('dialog', { name: 'Свои правила · default.yaml' });
  await dialog.getByRole('button', { name: 'Добавить правило' }).click();
  await dialog.getByRole('button', { name: 'Добавить фильтр провайдера' }).click();
  const filter = dialog.getByRole('group', { name: 'Фильтр провайдера 2' });
  await filter.getByRole('combobox', { name: 'Провайдер', exact: true }).selectOption('nodes');
  const providerNode = filter.locator('[data-provider-node-row]').filter({ hasText: 'Stockholm' });
  await expect(providerNode.locator('svg.xk-sub-node-country-svg')).toBeVisible();
  await expect(providerNode.locator('span')).toHaveText('Stockholm');
  await expect(providerNode.getByRole('checkbox')).toHaveValue(node.name);
  const providerSearch = filter.getByPlaceholder('Имя сервера');
  await providerSearch.fill(flag);
  await expect(providerNode).toBeVisible();
  await expect(filter.locator('[data-provider-node-row]').filter({ hasText: excluded })).toBeHidden();
  await providerSearch.clear();
  const ruleActions = dialog.getByRole('group', { name: 'Правило 1' }).locator('.xk-mihomo-wizard-actions');
  const filterActions = filter.locator('.xk-mihomo-provider-node-actions');
  const addActions = dialog.locator('[data-rules-add-actions]');
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  for (const width of [320, 393]) {
    await page.setViewportSize({ width, height: 680 });
    await expectButtonRow(ruleActions, 3);
    await expectButtonRow(filterActions, 2);
    await expectButtonRow(dialog.locator('footer'), 2);
    const [ruleButton, providerButton, smartButton] = await addActions.getByRole('button').all();
    const [ruleBox, providerBox, smartBox, actionsBox] = await Promise.all([
      ruleButton.boundingBox(), providerButton.boundingBox(), smartButton.boundingBox(), addActions.boundingBox(),
    ]);
    expect(ruleBox.y).toBeCloseTo(providerBox.y, 0);
    expect(ruleBox.width).toBeCloseTo(providerBox.width, 0);
    expect(ruleBox.height).toBeCloseTo(providerBox.height, 0);
    expect(smartBox.width).toBeCloseTo(actionsBox.width, 0);
    expect(smartBox.y).toBeGreaterThan(ruleBox.y + ruleBox.height);
    expect(await dialog.evaluate(element => {
      const content = element.querySelector('.xk-mihomo-wizard-content');
      return content.scrollWidth <= content.clientWidth + 1;
    })).toBe(true);
  }
  await filterActions.scrollIntoViewIfNeeded();
  await dialog.screenshot({ path: testInfo.outputPath('mihomo-own-rules-provider-phone.png'), animations: 'disabled' });
  await filter.getByRole('checkbox', { name: excluded }).check();
  await filter.getByRole('button', { name: 'Исключить отмеченные' }).click();
  await expect(filter.getByLabel('Исключить по имени')).toHaveValue('^(?:FREE WhatsApp & Telegram)$');
  await dialog.getByRole('button', { name: 'Создать Smart-группу' }).click();
  const smart = dialog.getByRole('group', { name: 'Smart-группа 3' });
  await smart.getByLabel('Имя группы').fill('Smart Sweden');
  const smartNode = smart.getByRole('checkbox', { name: /Stockholm/ });
  await expect(smart.locator('svg.xk-sub-node-country-svg')).toBeVisible();
  await expect(smartNode).toHaveValue(node.name);
  await smartNode.check();
  const selector = smart.getByLabel('Добавить в селектор');
  await expect(selector.locator('option')).toHaveText(['Без привязки', 'Services']);
  await selector.selectOption('Services');
  await expect(dialog.getByLabel('Цель').locator('option[value="Smart Sweden"]')).toHaveText('Smart Sweden · smart');
  for (const width of [320, 393]) {
    await page.setViewportSize({ width, height: 680 });
    const [url, interval, tolerance] = await Promise.all(
      ['URL проверки', 'Интервал, секунд', 'Допуск, мс'].map(label => smart.getByLabel(label).boundingBox()),
    );
    expect(interval.y).toBeCloseTo(tolerance.y, 0);
    expect(interval.width).toBeCloseTo(tolerance.width, 0);
    expect(tolerance.x - interval.x - interval.width).toBeGreaterThanOrEqual(7);
    expect(tolerance.x + tolerance.width).toBeCloseTo(url.x + url.width, 0);
  }
  await page.setViewportSize({ width: 1440, height: 760 });
  await expect(dialog).toHaveCSS('top', '8px');
  const footer = dialog.locator('footer');
  const content = dialog.locator('.xk-mihomo-wizard-content');
  expect(await content.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true);
  const footerBox = await footer.boundingBox();
  expect(footerBox.y + footerBox.height).toBeLessThanOrEqual(748);
  await dialog.getByRole('button', { name: 'Сохранить правила' }).click();
  await expect(dialog).toBeHidden();
  expect(submitted).toMatchObject({ rules: [
    { type: 'DOMAIN', value: '' },
    { type: 'PROXY-PROVIDER', value: 'nodes', 'exclude-filter': '^(?:FREE WhatsApp & Telegram)$' },
    { type: 'PROXY-GROUP', value: 'Smart Sweden', target: 'Services', nodes: [node.name] },
  ] });
});

test('profiles and backups fit phones with long names and keep their actions reachable', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  const longName = 'very-long-profile-name-without-spaces-for-home-network.yaml';
  const subscriptionState = { managed: true, format: 'xray', enabled: true, interval_hours: 12, warnings: ['Проверка переноса'] };
  const profiles = [{ name: 'default.yaml', is_active: true }, { name: longName, is_active: false, subscription: subscriptionState }];
  const backups = ['default.yaml', longName].map((profile, index) => ({
    profile, filename: `${profile}.20261202-21402${index}.bak`, created_at: `2026-12-02T21:40:2${index}`,
  }));
  let empty = false;
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.route('**/api/mihomo/profiles', r => r.fulfill({ json: empty ? [] : profiles }));
  await page.route('**/api/mihomo/profiles/*/subscription', async route => {
    Object.assign(subscriptionState, route.request().postDataJSON());
    await route.fulfill({ json: subscriptionState });
  });
  await page.route('**/api/mihomo/profiles/*/subscription/refresh', route => route.fulfill({ json: { ok: true, changed: false } }));
  await page.route('**/api/mihomo/backups?*', r => r.fulfill({ json: empty ? [] : backups.filter(b => b.profile === 'default.yaml') }));
  await page.route('**/api/mihomo/backups', r => r.fulfill({ json: empty ? [] : backups }));
  await page.route('**/api/mihomo/subscription/wizard/read', r => {
    expect(r.request().postDataJSON()).toMatchObject({ format: 'xray', user_agent_preset: 'happ' });
    return r.fulfill({ json: { ok: true, source: { format: 'xray', origin: 'provider.example', user_agent: 'Happ', source_token: 'source' } } });
  });
  await page.route('**/api/mihomo/subscription/wizard/prepare', r => r.fulfill({ json: { ok: true, candidate: 'prepared' } }));
  await page.route('**/api/mihomo/subscription/wizard/validate', r => r.fulfill({ json: { ok: true, candidate: 'validated' } }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('#mihomo-profiles-link').click();
  const panel = page.locator('#mihomo-profiles-panel');
  await expect(panel.locator('#mihomo-profiles-list tr')).toHaveCount(2);
  await expect(panel.locator('#mihomo-backups-list tr')).toHaveCount(1);
  await page.locator('#mihomo-backups-active-only').uncheck();
  await expect(panel.locator('#mihomo-backups-list tr')).toHaveCount(2);
  await expect(panel.locator('#mihomo-backups-list tr').last().getByRole('button', { name: 'Восстановить бэкап' })).toBeDisabled();
  const activeProfile = panel.locator('#mihomo-profiles-list [data-active]');
  const rules = activeProfile.getByRole('button', { name: 'Свои правила' });
  await expect(rules).toHaveCSS('background-image', /linear-gradient/);
  await expect(activeProfile.getByRole('button', { name: 'Удалить профиль' })).toHaveCSS('background-image', /linear-gradient/);
  await expect(panel.locator('#mihomo-backups-list [data-action="preview"]').first()).toHaveCSS('background-image', /linear-gradient/);
  for (const selector of ['.xk-mihomo-vault-head', '.xk-mihomo-backups-toolbar', '#mihomo-backups-clean-limit', '#mihomo-new-profile-btn', 'tr[data-name]', 'tr[data-filename]']) {
    await expect(panel.locator(selector).first()).toHaveCSS('background-image', /gradient/);
  }

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => { window.XKeen.ui.applyTheme(theme); }, theme);
    for (const viewport of [
      { width: 320, height: 580 }, { width: 360, height: 740 }, { width: 393, height: 850 },
      { width: 430, height: 930 }, { width: 900, height: 360 },
    ]) {
      await page.setViewportSize(viewport);
      await settleAnimations(panel);
      const layout = await panel.evaluate(element => {
        const bounds = element.getBoundingClientRect();
        const rows = [...element.querySelectorAll('tr[data-name], tr[data-filename]')];
        const buttons = [...element.querySelectorAll('button')].filter(button =>
          !button.closest('details:not([open])') && button.getClientRects().length
        );
        return {
          overflow: element.scrollWidth > element.clientWidth + 1,
          rowOverflow: rows.some(row => row.scrollWidth > row.clientWidth + 1),
          cleanHeights: [...element.querySelectorAll('.xk-mihomo-backups-clean :is(input, button)')].map(control => control.offsetHeight),
          headerWrap: element.querySelector('.xk-mihomo-vault-actions').offsetHeight > 40,
          buttons: buttons.map(button => {
            const rect = button.getBoundingClientRect();
            const label = button.querySelector('.xk-mihomo-row-action-label');
            const textBox = label?.getBoundingClientRect();
            return {
              label: button.getAttribute('aria-label') || button.textContent.trim(),
              height: rect.height,
              fits: rect.left >= bounds.left && rect.right <= bounds.right + 1,
              textFits: !textBox || (textBox.width > 0 && textBox.left >= rect.left && textBox.right <= rect.right),
            };
          }),
          nestedScroll: [...element.querySelectorAll('.xk-mihomo-vault-table-shell')].some(shell => shell.scrollHeight > shell.clientHeight + 1),
        };
      });
      expect(layout.overflow).toBe(false);
      expect(layout.rowOverflow).toBe(false);
      expect(layout.cleanHeights).toEqual([36, 36]);
      expect(layout.headerWrap).toBe(false);
      expect(layout.nestedScroll).toBe(false);
      for (const button of layout.buttons) {
        expect(button.fits, button.label).toBe(true);
        expect(button.height, button.label).toBeGreaterThanOrEqual(36);
        expect(button.textFits, button.label).toBe(true);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
    await page.setViewportSize({ width: 393, height: 1300 });
    await settleAnimations(panel);
    await panel.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
    await panel.screenshot({ path: testInfo.outputPath(`profiles-backups-${theme}.png`) });
  }

  await page.locator('#mihomo-new-profile-btn').click();
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  const close = wizard.getByRole('button', { name: 'Закрыть мастер' });
  await expect(close).toHaveCSS('width', '32px');
  await expect(close).toHaveCSS('height', '32px');
  await expect(close).toHaveAttribute('data-tooltip-silent', '1');
  await close.hover();
  await expect(close).not.toHaveAttribute('data-tooltip');
  const subscription = 'https://provider.example/full-profile';
  await wizard.getByLabel('Ссылка подписки', { exact: true }).fill(subscription);
  await wizard.getByText('Дополнительные настройки').click();
  await wizard.getByLabel('Формат', { exact: true }).selectOption('xray');
  await expect(wizard.getByText('По умолчанию используется INCY.', { exact: false })).toBeVisible();
  await wizard.getByLabel('User-Agent', { exact: true }).selectOption({ label: 'Happ' });
  await wizard.screenshot({ path: testInfo.outputPath('profile-wizard-mobile.png'), animations: 'disabled' });
  await page.setViewportSize({ width: 320, height: 360 });
  await expect(wizard.getByRole('button', { name: 'Продолжить' })).toBeInViewport();
  expect(await wizard.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth + 1)).toBe(true);
  await wizard.getByRole('button', { name: 'Продолжить' }).click();
  await expect(wizard.getByText('Профиль Xray JSON · provider.example · Happ')).toBeVisible();
  const verify = wizard.getByRole('button', { name: 'Проверить', exact: true });
  await expect(verify).toBeInViewport();
  await page.setViewportSize({ width: 393, height: 850 });
  await verify.click();
  await expect(page.locator('#mihomo-new-profile-name')).toHaveAttribute('aria-invalid', 'true');
  await expect(page.locator('#mihomo-new-profile-name-error')).toBeVisible();
  let completeSave;
  const saving = new Promise(resolve => { completeSave = resolve; });
  await page.route('**/api/mihomo/subscription/wizard/save', async route => {
    expect(route.request().postDataJSON()).toEqual({ candidate: 'validated' });
    await saving;
    await route.fulfill({ json: { ok: true, profile: 'provider.yaml', subscription: { has_dns: true } } });
  });
  let completeActivation;
  const applying = new Promise(resolve => { completeActivation = resolve; });
  await page.route('**/api/mihomo/profiles/provider.yaml/activate', async route => {
    expect(route.request().postDataJSON()).toEqual({ use_profile_dns: true });
    await applying;
    await route.fulfill({ json: { ok: true, restarted: true, dns: { enabled: true, mode: 'redir-host', mode_fallback: true } } });
  });
  await page.locator('#mihomo-new-profile-name').fill('provider');
  await verify.click();
  await wizard.getByRole('button', { name: 'Сохранить профиль', exact: true }).click();
  await expect(wizard.getByText('Сохраняем профиль…')).toBeVisible();
  await expect(wizard.getByRole('button', { name: 'Закрыть мастер' })).toBeDisabled();
  completeSave();
  await expect(wizard.getByText('Сохранён профиль «provider.yaml».')).toBeVisible();
  await wizard.getByRole('checkbox', { name: 'Использовать DNS из подписки' }).check();
  await wizard.getByRole('button', { name: 'Активировать', exact: true }).click();
  await expect(wizard.getByText('Активируем профиль и перезапускаем Mihomo…')).toBeVisible();
  completeActivation();
  await expect(wizard.getByText('Активен профиль «provider.yaml».')).toBeVisible();
  await expect(wizard.getByText('DNS подписки включён в режиме redir-host.', { exact: false })).toBeVisible();
  await wizard.getByRole('button', { name: 'Готово' }).click();
  await panel.getByRole('button', { name: 'Приостановить автообновление' }).click();
  await expect(panel.getByText('Автообновление на паузе')).toBeVisible();
  await panel.getByRole('button', { name: 'Включить автообновление' }).click();
  await expect(panel.getByText('Автообновление каждые 12 ч')).toBeVisible();
  await panel.getByText('Интервал обновления', { exact: true }).click();
  const interval = panel.locator('form[data-action="subscription-interval"]');
  await interval.getByLabel('Часы').fill('24');
  await interval.getByRole('button', { name: 'Сохранить интервал' }).click();
  await expect(panel.getByText('Автообновление каждые 24 ч')).toBeVisible();
  await panel.getByRole('button', { name: 'Обновить профиль из подписки' }).click();
  await page.locator('#mihomo-backups-active-only').check();
  await expect(panel.locator('#mihomo-backups-list tr')).toHaveCount(1);
  await panel.getByLabel('Оставить последних').fill('0');
  await panel.getByRole('button', { name: 'Очистить бэкапы' }).click();
  const confirm = page.locator('#confirm-modal');
  await expect(confirm.getByText('Удалить все бэкапы профиля «default.yaml»?')).toBeVisible();
  await confirm.getByRole('button', { name: 'Закрыть', exact: true }).click();
  await panel.getByLabel('Оставить последних').fill('5');
  await page.setViewportSize({ width: 1440, height: 960 });
  await expect(panel.locator('table').first()).toHaveCSS('display', 'table');
  await expect(panel.locator('thead').first()).toHaveCSS('position', 'static');
  const profileCard = await panel.locator('.xk-mihomo-vault-card--profiles').boundingBox();
  const backupCard = await panel.locator('.xk-mihomo-vault-card--backups').boundingBox();
  expect(backupCard.x).toBeGreaterThan(profileCard.x + profileCard.width);
  const [filter, clean] = await Promise.all([
    panel.locator('.xk-mihomo-backups-filter').boundingBox(),
    panel.getByRole('button', { name: 'Очистить бэкапы' }).boundingBox(),
  ]);
  expect(Math.abs(filter.y + filter.height / 2 - clean.y - clean.height / 2)).toBeLessThan(2);
  await expect(panel.locator('#mihomo-backups-list .xk-mihomo-row-action-label').first()).toBeVisible();
  for (const selector of ['#mihomo-profiles-list tr[data-active]', '#mihomo-backups-list tr[data-filename]']) {
    const rowActions = panel.locator(selector).first().locator('.xk-mihomo-row-actions button');
    const tops = await rowActions.evaluateAll(buttons => buttons.map(button => button.getBoundingClientRect().top));
    expect(Math.max(...tops) - Math.min(...tops)).toBeLessThan(2);
  }
  for (const selector of ['#mihomo-refresh-profiles-btn', '#mihomo-refresh-backups-btn']) {
    const fits = await panel.locator(selector).evaluate(button => button.scrollWidth <= button.clientWidth + 1);
    expect(fits).toBe(true);
  }
  await panel.screenshot({ path: testInfo.outputPath('profiles-backups-desktop.png') });
  await panel.getByRole('button', { name: 'Новый профиль' }).click();
  await wizard.getByText('Дополнительные настройки').click();
  for (const agent of ['', 'custom']) {
    await wizard.getByLabel('User-Agent', { exact: true }).selectOption(agent);
    const [select, format] = await Promise.all([
      wizard.getByLabel('User-Agent', { exact: true }).boundingBox(),
      wizard.getByLabel('Формат', { exact: true }).boundingBox(),
    ]);
    expect(Math.abs(select.y - format.y)).toBeLessThan(1);
    expect(select.x).toBeGreaterThanOrEqual(format.x + format.width);
  }
  await wizard.screenshot({ path: testInfo.outputPath('profile-wizard-desktop.png'), animations: 'disabled' });
  await close.click();
  await page.setViewportSize({ width: 393, height: 850 });
  empty = true;
  await page.locator('#mihomo-refresh-profiles-btn').click();
  await page.locator('#mihomo-refresh-backups-btn').click();
  await expect(panel.locator('#mihomo-profiles-list')).toContainText('Профили пока не созданы');
  await expect(panel.locator('#mihomo-backups-list')).toContainText('Бэкапы не найдены');
  expect(await panel.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);

});

test('the common wizard cancels a stale download and adds a template to the catalog at 360px', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 360, height: 680 });
  const url = 'https://example.test/delayed';
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  let requestSeen;
  const started = new Promise(resolve => { requestSeen = resolve; });
  await page.route('**/api/mihomo/subscription/wizard/read', async route => {
    if (route.request().postDataJSON().url === url) {
      requestSeen();
      await pending;
      await route.fulfill({ json: { ok: true, source: { format: 'xray', source_token: 'stale' } } }).catch(() => {});
      return;
    }
    await route.fallback();
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  const menu = page.locator('summary.xk-mihomo-menu-trigger');
  await menu.click();
  await page.locator('.xk-mihomo-menu-panel').getByRole('button', { name: 'Импорт в Mihomo', exact: true }).click();
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  await wizard.getByLabel('Ссылка подписки').fill(url);
  await wizard.getByRole('button', { name: 'Продолжить' }).click();
  await started;
  await wizard.getByRole('button', { name: 'Отменить', exact: true }).click();
  await expect(wizard.getByText(/Проверка отменена/)).toBeInViewport();
  await expect(wizard.getByLabel('Ссылка подписки')).toHaveValue(url);
  release();
  await wizard.getByText('Вставить текст', { exact: true }).click();
  const template = "dns: {enable: true, nameserver: [1.1.1.1]}\n" +
    "proxy-groups: [{name: Route, type: select, proxies: [DIRECT]}]\nrules: ['MATCH,Route']";
  const file = wizard.getByLabel('Или выберите файл');
  const text = wizard.getByLabel('Содержимое источника');
  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    expect(await file.evaluate(element => {
      const input = getComputedStyle(element);
      const nativeButton = getComputedStyle(element, '::file-selector-button');
      return {
        panelField: input.backgroundColor === getComputedStyle(element.closest('[data-profile-paste]').querySelector('textarea')).backgroundColor,
        panelButton: nativeButton.borderRadius === input.borderRadius && nativeButton.backgroundColor !== input.backgroundColor,
        fits: element.scrollWidth <= element.clientWidth + 1,
      };
    })).toEqual({ panelField: true, panelButton: true, fits: true });
  }
  await file.setInputFiles({
    name: 'template.yaml', mimeType: 'application/x-yaml', buffer: Buffer.from(template),
  });
  await expect(text).toHaveValue(template);
  await wizard.getByRole('button', { name: 'Продолжить' }).click();
  await wizard.getByLabel('Имя записи').fill('Local template');
  await wizard.getByRole('button', { name: 'Проверить', exact: true }).click();
  await wizard.getByRole('button', { name: 'Подробности' }).click();
  const details = page.getByRole('dialog', { name: 'Подробности импорта' });
  await expect(details.getByText(/Финальный маршрут.*MATCH,Route/)).toBeVisible();
  await expect(details.getByText(/dns.nameserver.*1.1.1.1/)).toBeVisible();
  await details.getByRole('button', { name: 'Закрыть подробности' }).click();
  await wizard.getByRole('button', { name: 'Добавить шаблон' }).click();
  await expect(wizard.getByText('Добавлено в каталог «Local template.yaml».')).toBeVisible();
  await expect(wizard.getByRole('button', { name: 'Активировать' })).toBeHidden();
  expect(await wizard.evaluate(root => root.scrollWidth <= root.clientWidth + 1)).toBe(true);
  await wizard.getByRole('button', { name: 'Готово' }).click();
  let xrayRequests = 0;
  await page.route('**/api/routing/templates', route => {
    xrayRequests += 1;
    return route.fulfill({ json: { items: [{ title: 'Шаблон Xray', builtin: true }] } });
  });
  const catalogTrigger = page.locator('#mihomo-template-catalog-btn');
  if (!(await catalogTrigger.isVisible())) await menu.click();
  await catalogTrigger.click();
  const catalog = page.getByRole('dialog', { name: 'Каталог шаблонов' });
  await expect(catalog.getByText('Local template.yaml')).toBeVisible();
  expect(xrayRequests).toBe(0);
  const type = catalog.getByLabel('Тип');
  const add = catalog.getByRole('button', { name: 'Добавить', exact: true });
  const close = catalog.getByRole('button', { name: 'Закрыть каталог' });
  const header = catalog.locator('header');
  const body = catalog.locator('.xk-mihomo-catalog');
  const [selectBox, addBox] = await Promise.all([type.boundingBox(), add.boundingBox()]);
  expect(Math.abs(selectBox.y + selectBox.height - addBox.y - addBox.height)).toBeLessThan(2);
  const catalogHeader = await header.boundingBox();
  expect(Math.abs((await body.boundingBox()).y - catalogHeader.y - catalogHeader.height)).toBeLessThan(2);
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  await catalog.screenshot({ path: testInfo.outputPath('template-catalog-mobile.png'), animations: 'disabled' });
  await page.setViewportSize({ width: 360, height: 280 });
  const headerBeforeScroll = await header.boundingBox();
  const closeBox = await close.boundingBox();
  expect(Math.abs(headerBeforeScroll.y + headerBeforeScroll.height / 2 - closeBox.y - closeBox.height / 2)).toBeLessThan(2);
  const scrollTop = await body.evaluate(element => {
    element.scrollTop = element.scrollHeight;
    return element.scrollTop;
  });
  expect(scrollTop).toBeGreaterThan(0);
  expect(await header.boundingBox()).toEqual(headerBeforeScroll);
  await catalog.getByLabel('Тип').selectOption('routing');
  await expect(catalog.getByText('Local template.yaml')).toHaveCount(0);
  expect(await catalog.evaluate(root => root.scrollWidth <= root.clientWidth + 1)).toBe(true);
  await close.click();
  await expect(menu).toBeFocused();
});

test('Mihomo catalog keeps glass cards and filter reachable on phones', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  const custom = {
    name: 'Very long custom template for mobile testing.yaml', type: 'template',
    builtin: false, source: 'https://example.test/templates/router-universal.yaml',
    refreshable: true, update_interval: 0, usable: true,
  };
  const items = [
    ...['custom.yaml', 'router-universal.yaml', 'template.yaml', 'zkeen.yaml'].map(name => ({
      name, type: 'template', builtin: true, source: 'В поставке', usable: true,
    })),
    custom,
    { name: 'custom.routing.json', type: 'routing', builtin: false, source: 'Локальный файл', usable: true },
  ];
  await page.route('**/api/mihomo/subscription/catalog', route => route.fulfill({ json: { ok: true, items } }));
  await page.route('**/api/mihomo/subscription/catalog/*/schedule', route => {
    custom.update_interval = route.request().postDataJSON().interval_hours;
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-template-catalog-btn');
  const catalog = page.getByRole('dialog', { name: 'Каталог шаблонов' });
  const filter = catalog.getByLabel('Тип');
  const add = catalog.getByRole('button', { name: 'Добавить', exact: true });
  const rows = catalog.locator('.xk-mihomo-catalog-row');
  const body = catalog.locator('.xk-mihomo-catalog');
  const interval = catalog.getByRole('spinbutton', { name: /Интервал обновления/ });
  const status = catalog.getByRole('status');
  await expect(rows).toHaveCount(6);
  await expect(interval).toHaveValue('0');
  await interval.fill('12');
  await catalog.getByRole('button', { name: 'Сохранить интервал' }).tap();
  await expect(status).toContainText('Интервал шаблона сохранён');
  await expect(interval).toHaveValue('12');
  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    for (const size of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(size);
      await settleAnimations(catalog);
      for (const control of [catalog, catalog.locator('header'), filter, add, rows.first(), interval]) {
        await expect(control).toHaveCSS('background-image', /linear-gradient/);
      }
      expect((await filter.boundingBox()).height).toBeGreaterThanOrEqual(44);
      expect((await add.boundingBox()).height).toBeGreaterThanOrEqual(44);
      expect((await catalog.boundingBox()).width).toBeLessThanOrEqual(size.width);
      expect(await body.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
      await body.evaluate(node => { node.scrollTop = node.scrollHeight; });
      await expect(filter).toBeInViewport();
      const top = await filter.boundingBox();
      const header = await catalog.locator('header').boundingBox();
      expect(top.y).toBeGreaterThanOrEqual(header.y + header.height);
      await body.evaluate(node => { node.scrollTop = 0; });
      if (size.width === 393) await catalog.screenshot({ path: testInfo.outputPath(`catalog-glass-${theme}.png`), animations: 'disabled' });
    }
  }
  await filter.selectOption('routing');
  await expect(rows).toHaveCount(1);
  await expect(catalog.getByText('Нет записей')).toHaveCSS('background-image', /linear-gradient/);
  await add.tap();
  await expect(catalog).toBeHidden();
  await expect(page.getByRole('dialog', { name: 'Новый профиль Mihomo' })).toBeVisible();
});

test('full profiles are discoverable in the editor and Node import forwards a single URL', async ({ page }) => {
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  await expect(wizard).toBeVisible();
  await wizard.getByRole('button', { name: 'Закрыть мастер' }).click();
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  const url = 'https://provider.example/subscription';
  await page.route('**/api/mihomo/provider/probe', route => route.fulfill({ json: { ok: true } }));
  await page.route('**/api/mihomo/parse/xray-json', route => route.fulfill({ status: 422, json: {
    ok: false, code: 'requires_full_profile', error: 'Источник содержит только полный профиль.',
  } }));
  const input = page.locator('#mihomo-import-input');
  const fullProfile = page.getByRole('button', { name: 'Импортировать полный профиль' });
  await input.fill(url);
  await expect(fullProfile).toBeHidden();
  await page.locator('#mihomo-import-parse-btn').click();
  await expect(fullProfile).toBeVisible();
  await input.fill('vless://11111111-1111-1111-1111-111111111111@example.com:443#Node');
  await expect(fullProfile).toBeHidden();
  await input.fill(url);
  await page.locator('#mihomo-import-parse-btn').click();
  await fullProfile.click();
  await expect(page.locator('#mihomo-import-modal')).toBeHidden();
  await expect(wizard.getByLabel('Ссылка подписки', { exact: true })).toHaveValue(url);
  await wizard.getByText('Дополнительные настройки').click();
  await wizard.getByLabel('User-Agent', { exact: true }).selectOption('custom');
  await wizard.getByRole('button', { name: 'Продолжить' }).click();
  await expect(wizard.getByText('Введите User-Agent латиницей.', { exact: false })).toBeVisible();
  await wizard.getByLabel('Значение User-Agent').fill('Custom Client/1.0');
  let inspected = 0;
  await page.route('**/api/mihomo/subscription/wizard/read', async route => {
    inspected += 1;
    expect(route.request().postDataJSON()).toMatchObject({ url, user_agent: 'Custom Client/1.0' });
    await route.fulfill({ json: { ok: true, source: { format: 'xray', origin: 'provider.example', user_agent: 'Custom Client/1.0', source_token: 'source' } } });
  });
  await wizard.getByRole('button', { name: 'Проверить источник' }).click();
  await expect(wizard.getByText('Профиль Xray JSON. User-Agent Custom Client/1.0.', { exact: true })).toBeVisible();
  await wizard.getByRole('button', { name: 'Продолжить' }).click();
  await expect(wizard.getByText('Профиль Xray JSON · provider.example · Custom Client/1.0')).toBeVisible();
  expect(inspected).toBe(1);
});

for (const [action, modalId, inputId] of [
  ['Узлы в текущий конфиг', 'mihomo-import-modal', 'mihomo-import-input'],
  ['Диагностика HWID', 'mihomo-hwid-modal', 'mihomo-hwid-url'],
]) {
  test(`profile wizard opens «${action}» on first use and transfers the subscription URL`, async ({ page }) => {
    const url = 'https://provider.example/subscription?fmt=best';
    await page.route('**/api/mihomo/provider/probe', route => route.fulfill({ json: {
      ok: true, hwid_supported: true, provider_mode: 'direct_headers', provider_payload: { has_nodes: true, node_count: 3 },
    } }));
    await page.route('**/api/mihomo/hwid/probe', route => route.fulfill({ json: {
      ok: true, profile: { suggested_name: 'Test' }, probe: { http_status: 200 },
    } }));
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
    const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
    await wizard.getByLabel('Ссылка подписки', { exact: true }).fill(url);
    await wizard.getByText('Дополнительные настройки').click();
    const modal = page.locator('#' + modalId);
    const importing = modalId === 'mihomo-import-modal';
    const request = page.waitForRequest('**/api/mihomo/' + (importing ? 'provider' : 'hwid') + '/probe');
    await wizard.getByRole('button', { name: action, exact: true }).click();
    await expect(wizard).toBeHidden();
    await expect(modal).toBeVisible();
    await expect(modal.locator('#' + inputId)).toHaveValue(url);
    if (!importing) await modal.locator('#mihomo-hwid-probe-btn').click();
    expect((await request).postDataJSON()).toMatchObject({ url });
  });
}

test('profile wizard highlights required fields and returns directly to the conversion setting', async ({ page }) => {
  let saveRequests = 0;
  await page.route('**/api/mihomo/subscription/wizard/read', r => r.fulfill({ json: {
    ok: true, source: { format: 'xray', source_token: 'source', profile_names: ['Balanced'] },
  } }));
  await page.route('**/api/mihomo/subscription/wizard/validate', r => r.fulfill({ json: { ok: true, candidate: 'validated' } }));
  await page.route('**/api/mihomo/subscription/wizard/save', r => r.fulfill({ json: {
    ok: true, profile: 'trial.yaml', subscription: { warnings: ['Маршрутизация перенесена приближённо.'] },
  } }));
  await page.route('**/api/mihomo/subscription/wizard/prepare', async route => {
    const data = route.request().postDataJSON();
    saveRequests += 1;
    if (data.allow_approximate) {
      await route.fulfill({ json: { ok: true, candidate: 'prepared' } });
      return;
    }
    await route.fulfill({
      status: 422,
      json: {
        error: 'Балансировщик использует leastLoad.',
        hint: 'Разрешите приближённый перенос или выберите нативный Mihomo YAML.',
        field: 'approximate',
      },
    });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  const url = wizard.getByLabel('Ссылка подписки', { exact: true });
  const name = wizard.getByLabel('Имя профиля', { exact: true });
  const next = wizard.getByRole('button', { name: 'Продолжить' });
  await expect(url).toHaveAttribute('required', '');
  await next.click();
  await expect(url).toHaveAttribute('aria-invalid', 'true');
  await expect(url).toBeFocused();
  await url.fill('https://provider.example/full');
  await expect(url).toHaveAttribute('aria-invalid', 'false');
  await next.click();
  await name.fill('trial');
  const verify = wizard.getByRole('button', { name: 'Проверить', exact: true });
  await verify.click();
  const approximate = wizard.getByRole('checkbox', { name: 'Разрешить приближённый перенос', exact: false });
  await expect(approximate).toBeFocused();
  await expect(approximate).toHaveAttribute('aria-invalid', 'true');
  await approximate.check();
  await expect(name).toHaveValue('trial');
  await verify.click();
  await wizard.getByRole('button', { name: 'Сохранить профиль', exact: true }).click();
  await expect(wizard.getByText('Сохранён профиль «trial.yaml».')).toBeVisible();
  await expect(wizard.getByText('Маршрутизация перенесена приближённо.')).toBeVisible();
  expect(saveRequests).toBe(2);
});

test('profile wizard lets a phone recover from a failed core check by editing and rechecking YAML', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  const generated = 'rules:\n  - MATCH,MissingGroup\n';
  const corrected = 'rules:\n  - MATCH,DIRECT\n';
  await page.route('**/api/mihomo/subscription/wizard/**', async route => {
    const action = route.request().url().split('/').pop();
    const payload = route.request().postDataJSON();
    if (action === 'read') return route.fulfill({ json: { ok: true, source: {
      format: 'xray', origin: 'provider.example', source_token: 'source',
      profile_names: ['First', 'Second'], profile_selection_required: true,
      profile_choices: [{ name: 'Second', outbounds: 2, balancers: 1 }],
    } } });
    if (action === 'prepare') {
      expect(payload.profile_name).toBe('Second');
      return route.fulfill({ json: { ok: true, candidate: 'prepared', yaml: generated, editable: true } });
    }
    if (action === 'validate') return route.fulfill({ status: 422, json: {
      ok: false, code: 'profile_core_rejected', error: 'Ядро Mihomo отклонило профиль.',
    } });
    if (action === 'validate-draft') {
      expect(payload.candidate).toBe('prepared');
      if (payload.yaml !== corrected.trimEnd() && payload.yaml !== corrected) return route.fulfill({ status: 422, json: {
        ok: false, field: 'draft', error: 'Исправьте синтаксис YAML.', hint: 'Строка 1, столбец 8.',
      } });
      return route.fulfill({ json: { ok: true, candidate: 'edited', edited: true, routing_preview: { final: 'MATCH,DIRECT' } } });
    }
    if (action === 'save') {
      expect(payload.candidate).toBe('edited');
      return route.fulfill({ json: { ok: true, profile: 'fixed.yaml', edited: true } });
    }
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  const engine = wizard.locator('header').getByRole('combobox', { name: 'Выбор движка редактора' });
  await expect(engine).toBeHidden();
  await wizard.getByLabel('Ссылка подписки', { exact: true }).fill('https://provider.example/full');
  await wizard.getByRole('button', { name: 'Продолжить' }).click();
  const profiles = wizard.getByLabel('Профиль Xray', { exact: true });
  await expect(profiles).toBeFocused();
  await profiles.selectOption('Second');
  await wizard.getByLabel('Имя профиля', { exact: true }).fill('fixed');
  await wizard.getByRole('button', { name: 'Проверить', exact: true }).click();
  await expect(wizard.getByText('Ядро Mihomo отклонило профиль.')).toBeVisible();
  const editor = wizard.locator('.xk-mihomo-profile-preview .cm-content');
  await expect(editor).toContainText('MissingGroup');
  await editor.click();
  await editor.press('ControlOrMeta+a');
  await page.keyboard.insertText('rules: [');
  await expect(wizard.locator('#mihomo-profile-review')).toContainText('Требуется проверка YAML');
  await expect(engine).toHaveValue('codemirror');
  await engine.selectOption('monaco');
  const monaco = wizard.locator('#mihomo-profile-preview-monaco');
  await expect(monaco.locator('.view-lines')).toContainText(/rules:\s*\[/);
  await expect(engine).toBeEnabled();
  await engine.selectOption('codemirror');
  await expect(editor).toHaveText('rules: [');
  await expect(monaco).toBeHidden();
  await wizard.getByRole('button', { name: 'Проверить правки' }).click();
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  const feedback = wizard.locator('#mihomo-profile-wizard-feedback');
  const verify = wizard.getByRole('button', { name: 'Проверить правки' });
  const back = wizard.getByRole('button', { name: 'Назад', exact: true });
  for (const size of [{ width: 320, height: 480 }, { width: 393, height: 850 }, { width: 740, height: 360 }]) {
    await page.setViewportSize(size);
    await expect(feedback).toContainText('Строка 1, столбец 8.');
    await expect(feedback).toBeInViewport({ ratio: 1 });
    await expect(feedback).toHaveCSS('text-align', 'start');
    await expect(verify).toBeInViewport({ ratio: 1 });
    const [statusBox, backBox, verifyBox, labelBox, resetBox, headerBox, stepsBox, contentBox, footerBox] = await Promise.all([
      feedback, back, verify, wizard.locator('label[for="mihomo-profile-preview-yaml"]'), wizard.getByRole('button', { name: 'Сбросить правки' }),
      wizard.locator('header'), wizard.locator('.xk-mihomo-wizard-steps'), wizard.locator('.xk-mihomo-wizard-content'), wizard.locator('footer'),
    ].map(locator => locator.boundingBox()));
    expect(backBox.x).toBeCloseTo(statusBox.x, 0);
    expect(verifyBox.x + verifyBox.width).toBeCloseTo(statusBox.x + statusBox.width, 0);
    expect(backBox.y).toBeCloseTo(verifyBox.y, 0);
    expect(backBox.width).toBeCloseTo(verifyBox.width, 0);
    expect(backBox.height).toBeGreaterThanOrEqual(44);
    expect(resetBox.x).toBeGreaterThan(labelBox.x + labelBox.width);
    expect(stepsBox.y).toBeCloseTo(headerBox.y + headerBox.height, 0);
    const [engineBox, closeBox] = await Promise.all([engine.boundingBox(), wizard.getByRole('button', { name: 'Закрыть мастер' }).boundingBox()]);
    expect(engineBox.x + engineBox.width).toBeLessThan(closeBox.x);
    expect(engineBox.y).toBeCloseTo(closeBox.y, 0);
    const title = wizard.locator('#mihomo-profile-wizard-title');
    await expect(title.locator('.xk-mihomo-profile-title-core')).toBeHidden();
    const titleOverflow = await title.evaluate(el => {
      const text = document.createRange();
      text.selectNodeContents(el.firstChild);
      return text.getBoundingClientRect().right - el.getBoundingClientRect().right;
    });
    expect(titleOverflow).toBeLessThanOrEqual(0.25);
    expect(footerBox.y).toBeCloseTo(contentBox.y + contentBox.height, 0);
    expect(await wizard.locator('.xk-mihomo-wizard-steps').evaluate(steps => steps.scrollWidth <= steps.clientWidth)).toBe(true);
    expect(await wizard.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth)).toBe(true);
    if (size.width === 320) await wizard.screenshot({ path: testInfo.outputPath('mihomo-yaml-error-phone.png'), animations: 'disabled' });
  }
  await expect(editor).toHaveText('rules: [');
  await wizard.getByRole('button', { name: 'Развернуть редактор' }).click();
  const fullEditor = page.getByRole('dialog', { name: 'Редактор на весь экран' });
  await expect(fullEditor).toHaveCSS('height', '360px');
  await expect(fullEditor.locator('.cm-content')).toHaveText('rules: [');
  await fullEditor.getByRole('button', { name: 'Выйти из полного экрана' }).click();
  await expect(editor).toHaveText('rules: [');
  await editor.press('ControlOrMeta+a');
  await page.keyboard.insertText(corrected);
  await wizard.getByRole('button', { name: 'Проверить правки' }).click();
  await expect(wizard.locator('#mihomo-profile-review')).toContainText('Правки прошли проверку Mihomo');
  await wizard.getByRole('button', { name: 'Подробности' }).click();
  const details = page.getByRole('dialog', { name: 'Подробности импорта' });
  await expect(details.getByText('Финальный маршрут — MATCH,DIRECT')).toBeVisible();
  await details.getByRole('button', { name: 'Закрыть подробности' }).click();
  await wizard.getByRole('button', { name: 'Сохранить профиль', exact: true }).click();
  await expect(wizard.getByText('Сохранён профиль «fixed.yaml».', { exact: false })).toBeVisible();
  await expect(wizard.getByRole('button', { name: 'Активировать', exact: true })).toBeVisible();
  await expect(engine).toBeHidden();
});

test('expired Mihomo checks return to the pasted source and preserve edited YAML for copying', async ({ page }) => {
  const original = 'rules:\n  - MATCH,Provider\n';
  const edited = 'rules:\n  - MATCH,DIRECT\n';
  let reads = 0;
  await page.route('**/api/mihomo/subscription/wizard/**', route => {
    const action = route.request().url().split('/').pop();
    if (action === 'read') {
      expect(route.request().postDataJSON().text).toBe(original.trim());
      reads += 1;
      return route.fulfill({ json: { ok: true, source: { format: 'mihomo', source_token: 'source-' + reads } } });
    }
    if (action === 'prepare') return route.fulfill({ json: { ok: true, candidate: 'prepared', yaml: original, editable: true } });
    if (action === 'validate') return route.fulfill({ json: { ok: true, candidate: 'validated' } });
    if (action === 'validate-draft' || action === 'save') return route.fulfill({ status: 409, json: {
      ok: false, code: 'preview_expired', error: 'Срок проверки истёк. Проверьте источник снова.', field: 'url',
    } });
    return route.fulfill({ json: { ok: true } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  const wizard = page.getByRole('dialog', { name: 'Новый профиль Mihomo' });
  await wizard.getByText('Вставить текст', { exact: true }).click();
  const source = wizard.getByLabel('Содержимое источника');
  await source.fill(original);
  const next = wizard.getByRole('button', { name: 'Продолжить' });
  const name = wizard.getByLabel('Имя профиля', { exact: true });
  const verify = wizard.getByRole('button', { name: 'Проверить', exact: true });
  await next.click();
  await name.fill('provider');
  await verify.click();
  await wizard.getByRole('button', { name: 'Сохранить профиль', exact: true }).click();
  await expect(source).toBeFocused();
  await expect(source).toHaveValue(original);
  await expect(wizard.getByText('Срок проверки истёк. Проверьте источник снова.')).toBeInViewport();
  await next.click();
  await expect(name).toHaveValue('provider');
  await verify.click();
  const editor = wizard.locator('.xk-mihomo-profile-preview .cm-content');
  await expect(editor).toBeVisible();
  await wizard.getByRole('button', { name: 'Править YAML' }).click();
  await editor.press('ControlOrMeta+a');
  await page.keyboard.insertText(edited);
  await wizard.getByRole('button', { name: 'Проверить правки' }).click();
  await expect(editor).toContainText('MATCH,DIRECT');
  await expect(wizard.getByText(/Скопируйте правки из предпросмотра/)).toBeInViewport();
  await wizard.getByRole('button', { name: 'К источнику' }).click();
  await expect(source).toHaveValue(original);
  expect(reads).toBe(2);
});
