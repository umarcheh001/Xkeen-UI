import { readFile } from 'node:fs/promises';
import { test, expect, selectPanelView, serveAdvancedEditorVariant } from './fixtures.mjs';
import { openSubscriptionsModal } from './subscriptions_modal_support.mjs';

test('a full Xray subscription exports its graph and opens its routing in templates', async ({ page }, testInfo) => {
  const original = JSON.parse(await readFile(new URL('../tests/fixtures/subscription-baseline/xray-balancer-loopback.json', import.meta.url)));
  let profileChecks = 0;
  let releaseApply;
  const applying = new Promise(resolve => { releaseApply = resolve; });
  await page.route('**/api/routing/templates/provider-profile', async route => {
    const payload = route.request().postDataJSON();
    expect(JSON.parse(payload.text)).toEqual({ ...original, remarks: 'Проверенный черновик' });
    profileChecks += 1;
    if (profileChecks === 1) return route.fulfill({ status: 422, json: {
      ok: false, error: 'Ядро Xray отклонило профиль.', hint: 'Проверьте теги выходов.',
    } });
    if (payload.revision) {
      expect(payload.revision).toBe('reviewed');
      await applying;
      return route.fulfill({ json: { ok: true, applied: true } });
    }
    return route.fulfill({ json: {
      ok: true, revision: 'reviewed', sections: ['dns', 'outbounds', 'routing'],
      local_sections: ['inbounds'], files: ['02_dns.json', '04_outbounds.json', '05_routing.json'],
    } });
  });
  await page.route('**/api/xray/subscriptions/preview', route => {
    expect(route.request().postDataJSON()).toMatchObject({ include_native: true });
    return route.fulfill({ json: { ok: true, subscription_usage: { expire: 1893456000 }, native_token: 'preview', native_profiles: [
      { index: 0, name: original.remarks, outbounds: 5, balancers: 1, observatory: ['observatory'] },
    ] } });
  });
  await page.route('**/api/xray/subscriptions/native-profile', route => {
    expect(route.request().postDataJSON()).toEqual({ token: 'preview', index: 0 });
    return route.fulfill({ json: original });
  });
  await openSubscriptionsModal(page);
  await page.locator('#outbounds-subscriptions-url').fill('https://provider.example/subscription');
  await page.locator('#outbounds-subscriptions-preview-btn').click();
  await expect(page.locator('#outbounds-subscriptions-usage')).toContainText('Действует до');
  await expect(page.getByLabel('Полная конфигурация Xray')).toBeVisible();
  const downloadEvent = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Скачать JSON Xray' }).click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toBe('xray-profile-1.json');
  expect(JSON.parse(await readFile(await download.path(), 'utf8'))).toEqual(original);
  const subscriptions = page.getByRole('dialog', { name: 'Подписки Xray' });
  await subscriptions.getByRole('button', { name: 'Открыть профиль Xray…' }).click();
  const templates = page.locator('#routing-template-modal');
  await expect(subscriptions).toBeHidden();
  const source = templates.getByLabel('Ссылка или JSON маршрутизации');
  await expect(source).toBeInViewport();
  expect(JSON.parse(await source.inputValue())).toEqual(original);
  await templates.getByRole('button', { name: 'Показать правила Xray' }).click();
  const routingPreview = templates.locator('#routing-template-preview');
  await expect(routingPreview).toHaveValue(/"balancers"/);
  expect(JSON.parse(await routingPreview.inputValue())).toEqual(original);
  await expect(templates.getByRole('button', { name: 'Проверить и применить' })).toBeVisible();
  await templates.getByRole('button', { name: 'Править JSON' }).click();
  const draft = page.getByRole('dialog', { name: 'Профиль Xray' });
  const editable = draft.locator('.cm-content');
  await expect(editable).toBeVisible();
  await editable.fill(JSON.stringify({ ...original, remarks: 'Проверенный черновик' }));
  await page.mouse.click(2, 2);
  await expect(draft).toBeVisible();
  const expandDraft = draft.getByRole('button', { name: 'На весь экран' });
  await expandDraft.click();
  await expect(expandDraft).toHaveAttribute('aria-pressed', 'true');
  await expect(draft.locator('.modal-content')).toHaveCSS('width', `${page.viewportSize().width}px`);
  await expandDraft.click();
  await expect(editable).toContainText('Проверенный черновик');
  await draft.getByRole('button', { name: 'В предпросмотр' }).click();
  await page.setViewportSize({ width: 393, height: 480 });
  const apply = templates.getByRole('button', { name: 'Проверить и применить' });
  const status = templates.locator('#routing-template-status');
  await apply.click();
  await expect(status).toContainText('Проверьте теги выходов.');
  await expect(status).toBeInViewport({ ratio: 1 });
  await expect(apply).toBeEnabled();
  await templates.locator('.modal-actions').screenshot({ path: testInfo.outputPath('xray-profile-error-phone.png'), animations: 'disabled' });
  await apply.click();
  await expect(page.locator('#confirm-modal')).toContainText('Секции профиля — dns, outbounds, routing');
  await page.getByRole('button', { name: 'Применить и перезапустить' }).click();
  await expect(status).toContainText('перезапускаем Xray');
  await expect(templates.getByRole('button', { name: 'Закрыть', exact: true })).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(templates).toBeVisible();
  releaseApply();
  await expect(templates.getByText('Профиль применён. Xray использует новую конфигурацию.')).toBeVisible();
  await expect(status).toBeInViewport({ ratio: 1 });
  expect(profileChecks).toBe(3);
  await page.setViewportSize({ width: 1440, height: 960 });
  await templates.getByLabel('Что показать').selectOption('routing');
  await expect(routingPreview).not.toHaveValue(/"outbounds"/);
  expect(JSON.parse(await routingPreview.inputValue())).toEqual({ routing: original.routing });
  await templates.getByRole('button', { name: 'Закрыть', exact: true }).click();
  await expect(subscriptions).toBeVisible();
  await expect(subscriptions.getByLabel('Полная конфигурация Xray')).toBeVisible();
  await page.locator('#outbounds-subscriptions-url').fill('https://other.example/subscription');
  await expect(page.locator('#outbounds-subscriptions-usage')).toBeHidden();
});

test('subscriptions open the mobile routing form with the entered source and retain the draft', async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 700 });
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await page.locator('[data-routing-mobile-tab="outbounds"]').click();
  await page.locator('#outbounds-subscriptions-btn').click();
  const subscriptions = page.getByRole('dialog', { name: 'Подписки Xray' });
  await subscriptions.getByRole('button', { name: 'Настройки', exact: true }).click();
  const url = subscriptions.locator('#outbounds-subscriptions-url');
  const draft = 'https://provider.example/routing';
  await url.fill(draft);
  const shortcut = subscriptions.getByRole('button', { name: 'Импорт маршрутизации…' });
  await shortcut.click();
  const templates = page.locator('#routing-template-modal');
  await expect(subscriptions).toBeHidden();
  const source = templates.getByLabel('Ссылка или JSON маршрутизации');
  await expect(source).toHaveValue(draft);
  await expect(source).toBeInViewport();
  await page.keyboard.press('Escape');
  await expect(templates).toBeHidden();
  await expect(url).toHaveValue(draft);
  await expect(shortcut).toBeFocused();
  await shortcut.click();
  await source.fill('{"ProxySites":["full:handoff.example"]}');
  await templates.getByRole('button', { name: 'Показать правила Xray' }).click();
  await expect(templates.locator('#routing-template-preview')).toHaveValue(/handoff\.example/);
  await templates.getByRole('button', { name: 'В редактор' }).click();
  await expect(page.locator('#view-routing')).toHaveAttribute('data-routing-mobile-pane', 'config');
  await expect(page.locator('#routing-editor-dirty-badge')).toHaveClass(/\bis-warn\b/);
  await page.locator('[data-routing-mobile-tab="outbounds"]').click();
  await page.locator('#outbounds-subscriptions-btn').click();
  await expect(url).toBeVisible();
  await expect(url).toHaveValue(draft);
});

test('external Xray rules are previewed and transferred to the routing editor', async ({ page }) => {
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await page.locator('#routing-import-template-btn').dispatchEvent('click');
  const modal = page.locator('#routing-template-modal');
  await expect(modal).toBeVisible();
  await modal.getByText('Внешняя маршрутизация', { exact: true }).click();
  const submit = modal.getByRole('button', { name: 'Показать правила Xray' });
  const { background, border } = await submit.evaluate(button => {
    const style = getComputedStyle(button);
    return {
      background: style.getPropertyValue('--op-accent-soft').trim(),
      border: style.getPropertyValue('--op-accent-border').trim(),
    };
  });
  await submit.hover();
  await expect(submit).toHaveCSS('background-color', background);
  await expect(submit).toHaveCSS('border-top-color', border);
  await modal.getByLabel('Ссылка или JSON маршрутизации').fill(JSON.stringify({
    ProxySites: ['full:video.example'], DirectIp: ['192.0.2.0/24'], RemoteDns: 'https://dns.example/dns-query',
  }));
  await modal.getByLabel('Прокси', { exact: true }).fill('exit');
  await submit.click();
  await expect(modal.locator('#routing-template-preview')).toHaveValue(/full:video\.example/);
  await expect(modal.locator('#routing-template-preview-counts')).toContainText('Правил — 3');
  await expect(modal.getByText('DNS задаётся отдельно', { exact: false })).toBeVisible();
  await expect(modal.getByRole('button', { name: 'В редактор' })).toBeEnabled();
  const config = JSON.parse(await modal.locator('#routing-template-preview').inputValue());
  expect(config.routing.rules.some(rule => rule.outboundTag === 'exit')).toBe(true);
  expect(config.dns).toBeUndefined();
  await modal.getByRole('button', { name: 'В редактор' }).click();
  await expect(modal).toBeHidden();
  await expect(page.locator('#routing-editor-dirty-badge')).toHaveClass(/\bis-warn\b/);
});

test('first Xray setup offers subscriptions and binds the bundled template to the saved pool', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  let poolReady = false;
  const pool = { tag: 'proxy', selector: ['starter--'], strategy: { type: 'leastPing' }, fallbackTag: 'direct' };
  await page.route('**/api/xray/outbound-tags?all=1', route => route.fulfill({
    json: { ok: true, tags: poolReady ? ['direct', 'block', 'starter--tls'] : [] },
  }));
  await page.route('**/api/routing', route => route.fulfill({
    json: poolReady ? { routing: { rules: [{ ruleTag: 'xk_auto_leastPing', balancerTag: 'proxy' }], balancers: [pool] } } : {},
  }));
  await page.goto('/');
  await selectPanelView(page, 'routing');
  const opener = page.locator('#routing-import-template-btn');
  const modal = page.locator('#routing-template-modal');
  const useTemplate = modal.getByRole('button', { name: 'В редактор' });
  await opener.dispatchEvent('click');
  const selectedTemplate = modal.locator('.routing-template-item[data-filename="05_routing_zkeen_only.jsonc"]');
  await selectedTemplate.click();
  await expect(modal.locator('#routing-template-preview')).toHaveValue(/proxy-zkeen-domains/);
  await useTemplate.click();
  await expect(modal.locator('#routing-template-status')).toContainText('Добавьте и обновите подписку');
  const subscriptions = modal.getByRole('button', { name: 'Открыть подписки Xray' });
  const pulse = () => subscriptions.evaluate(button => {
    const style = getComputedStyle(button, '::after');
    return { name: style.animationName, repeats: style.animationIterationCount };
  });
  expect(await pulse()).toEqual({ name: 'xk-template-subscription-pulse', repeats: '2' });
  const highlight = await subscriptions.evaluate(button => getComputedStyle(button).backgroundColor);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect.poll(pulse).toMatchObject({ name: 'none' });
  await expect(subscriptions).toHaveCSS('background-color', highlight);
  await subscriptions.click();
  await expect(page.locator('#outbounds-subscriptions-modal')).toBeVisible();
  await expect(modal).toBeHidden();
  poolReady = true;
  await page.locator('#outbounds-subscriptions-close-btn').click();
  await expect(modal).toBeVisible();
  await expect(selectedTemplate).toHaveClass(/\bactive\b/);
  await expect(modal.locator('#routing-template-preview')).toHaveValue(/proxy-zkeen-domains/);
  await expect(useTemplate).toBeFocused();
  await useTemplate.click();
  await expect(modal).toBeHidden();
  const draft = await page.evaluate(async () => {
    const { getRoutingShellApi } = await (await import('xk-module/engine.xray')).load('routing_shell');
    return getRoutingShellApi().getEditorText();
  });
  expect(draft).toContain('// Нужны zkeen.dat');
  const { routing } = JSON.parse(draft.split('\n').filter(line => !line.trimStart().startsWith('//')).join('\n'));
  expect(routing.balancers).toEqual([pool]);
  expect(routing.rules.find(rule => rule.ruleTag === 'xk-template-pool-proxy-zkeen-domains')).toMatchObject({ balancerTag: 'proxy' });
  expect(routing.rules.find(rule => rule.ruleTag === 'direct-fallback')).toMatchObject({ outboundTag: 'direct' });
});

test('desktop templates open with a preview and expand the whole dialog', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1181, height: 1286 });
  await page.addInitScript(() => {
    localStorage.setItem('xk.modal.state.v1.routing-template-modal', JSON.stringify({ v: 1, x: 19, y: 3, w: 1140, h: 1260 }));
  });
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await page.locator('#routing-import-template-btn').dispatchEvent('click');
  const modal = page.locator('#routing-template-modal');
  const panel = modal.locator('.modal-content');
  const items = modal.locator('.routing-template-item');
  await expect(items).toHaveCount(3);
  for (const item of await items.all()) await expect(item).toBeInViewport({ ratio: 0.95 });
  const preview = modal.locator('#routing-template-preview');
  await expect(preview).toHaveValue(/proxy-telegram-ip/);
  await expect(modal.getByLabel('Ссылка или JSON маршрутизации')).toBeHidden();
  await expect(panel).toHaveCSS('width', '1088px');
  const height = (await panel.boundingBox()).height;
  expect(height).toBeGreaterThan(950);
  expect(height).toBeLessThan(1050);
  await page.mouse.click(2, 2);
  await expect(modal).toBeVisible();
  const expand = modal.getByRole('button', { name: 'На весь экран' });
  await expand.click();
  await expect(expand).toHaveAttribute('aria-pressed', 'true');
  await expect(panel).toHaveCSS('width', '1181px');
  await expect(panel).toHaveCSS('height', '1286px');
  await expect(modal.locator('.modal-header')).toBeInViewport();
  await expect(modal.locator('.modal-actions')).toBeInViewport();
  await expand.click();
  await expect(panel).toHaveCSS('width', '1088px');
  await expect(preview).toHaveValue(/proxy-telegram-ip/);
  await panel.screenshot({ path: testInfo.outputPath('routing-templates-default.png'), animations: 'disabled' });
});

test('external preview shows progress, cancels, and hands off node-only subscriptions', async ({ page }, testInfo) => {
  const url = 'https://provider.example/nodes';
  let releaseFirst;
  const pending = new Promise(resolve => { releaseFirst = resolve; });
  let requests = 0;
  await page.route('**/api/routing/templates/external-preview', async route => {
    expect(route.request().postDataJSON().source).toBe(url);
    if (++requests === 1) {
      await pending;
      await route.fulfill({ json: { ok: true, routing: { rules: [] }, name: 'Stale result' } }).catch(() => {});
      return;
    }
    await route.fulfill({ status: 422, json: {
      ok: false, code: 'xray_routing_nodes_only', error: 'Источник содержит только узлы.',
    } });
  });
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await page.locator('#routing-import-template-btn').dispatchEvent('click');
  const modal = page.locator('#routing-template-modal');
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  await modal.locator('.routing-template-external > summary').click();
  const source = modal.getByLabel('Ссылка или JSON маршрутизации');
  const submit = modal.getByRole('button', { name: 'Показать правила Xray' });
  await source.fill(url);
  const sent = page.waitForRequest('**/api/routing/templates/external-preview');
  await submit.click();
  await sent;
  await expect(submit).toHaveAttribute('aria-busy', 'true');
  const feedback = modal.locator('#routing-template-feedback');
  await expect(feedback).toBeInViewport();
  await expect(feedback.locator('.xk-inline-spinner')).toBeVisible();
  await modal.getByRole('button', { name: 'Отменить запрос' }).click();
  await expect(feedback).toContainText('Запрос отменён');
  await expect(source).toHaveValue(url);
  await expect(submit).toBeEnabled();
  releaseFirst();
  await submit.click();
  await expect(feedback).toContainText('В источнике только узлы');
  await expect(submit).toHaveAttribute('aria-busy', 'false');
  await expect(modal.locator('#routing-template-import-btn')).toBeHidden();
  const action = feedback.getByRole('button', { name: 'Открыть в «Подписках Xray»' });
  const status = feedback.getByRole('status');
  const [desktopMessage, desktopAction] = await Promise.all([status.boundingBox(), action.boundingBox()]);
  expect(desktopAction.x - (desktopMessage.x + desktopMessage.width)).toBeGreaterThanOrEqual(15);
  expect(desktopAction.y + desktopAction.height / 2).toBeCloseTo(desktopMessage.y + desktopMessage.height / 2, 0);
  await feedback.screenshot({ path: testInfo.outputPath('node-only-desktop.png') });

  await page.setViewportSize({ width: 393, height: 850 });
  const [phoneMessage, phoneAction] = await Promise.all([status.boundingBox(), action.boundingBox()]);
  expect(phoneAction.y).toBeGreaterThan(phoneMessage.y + phoneMessage.height);
  expect(phoneAction.x).toBeCloseTo(phoneMessage.x, 0);
  expect(phoneAction.width).toBeCloseTo(phoneMessage.width, 0);
  await feedback.screenshot({ path: testInfo.outputPath('node-only-phone.png') });
  await action.click();
  await expect(modal).toBeHidden();
  const subscriptions = page.getByRole('dialog', { name: 'Подписки Xray' });
  await expect(subscriptions.locator('#outbounds-subscriptions-url')).toHaveValue(url);
  await expect(subscriptions.locator('#outbounds-subscriptions-preview-btn')).toBeEnabled();
  const name = subscriptions.locator('#outbounds-subscriptions-name');
  const close = subscriptions.locator('#outbounds-subscriptions-close-btn');
  await name.fill('Черновик подписки');
  await close.click();
  const confirmation = page.locator('#confirm-modal');
  await confirmation.getByRole('button', { name: 'Остаться' }).click();
  await expect(subscriptions).toBeVisible();
  await expect(modal).toBeHidden();
  await expect(name).toHaveValue('Черновик подписки');
  await name.fill('');
  await page.keyboard.press('Escape');
  await expect(subscriptions).toBeHidden();
  await expect(modal).toBeVisible();
  await expect(source).toHaveValue(url);
  await expect(action).toBeFocused();

  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await page.locator('[data-routing-mobile-tab="outbounds"]').click();
  await page.locator('#outbounds-subscriptions-btn').click();
  await expect(subscriptions).toBeVisible();
  await close.click();
  await expect(subscriptions).toBeHidden();
  await expect(modal).toBeHidden();
});

test('external preview keeps layout on error, selects a profile and edits a JSONC draft', async ({ page }) => {
  await serveAdvancedEditorVariant(page);
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await page.locator('#routing-import-template-btn').dispatchEvent('click');
  const modal = page.locator('#routing-template-modal');
  await modal.getByText('Внешняя маршрутизация', { exact: true }).click();
  const source = modal.getByLabel('Ссылка или JSON маршрутизации');
  const submit = modal.getByRole('button', { name: 'Показать правила Xray' });
  const header = modal.locator('.modal-header');
  const originalHeader = await header.boundingBox();
  await source.fill('{"ProxySites":[,]}');
  await submit.click();
  await expect(modal.getByRole('status').filter({ hasText: 'Строка 1, столбец' })).toBeVisible();
  expect(Math.abs((await header.boundingBox()).height - originalHeader.height)).toBeLessThan(2);
  await expect(source).toHaveValue('{"ProxySites":[,]}');
  await expect(modal.locator('#routing-template-import-btn')).toBeHidden();

  const rules = tag => ({ rules: [{ type: 'field', network: 'tcp', outboundTag: tag }] });
  await source.fill(JSON.stringify([
    { remarks: 'Основной', routing: rules('primary') },
    { remarks: 'Резервный', routing: rules('secondary') },
  ]));
  await submit.click();
  const preview = modal.getByLabel('Код шаблона');
  await expect(preview).toHaveValue(/primary/);
  const profiles = modal.getByLabel('Профиль подписки');
  await page.setViewportSize({ width: 393, height: 800 });
  await profiles.click();
  const width = await profiles.evaluate(select => getComputedStyle(select, '::picker(select)').width);
  expect(parseFloat(width)).toBe(393 - 2 * 4);
  await page.keyboard.press('Escape');
  await expect(modal).toBeVisible();
  await profiles.selectOption('1');
  await expect(preview).toHaveValue(/secondary/);
  await modal.getByRole('button', { name: 'Развернуть редактор' }).click();
  const fullEditor = page.getByRole('dialog', { name: 'Редактор на весь экран' });
  await expect(fullEditor).toHaveCSS('width', '393px');
  await expect(fullEditor.locator('.cm-content')).toContainText('secondary');
  await page.keyboard.press('Escape');
  await expect(fullEditor).toBeHidden();
  await expect(modal).toBeVisible();
  await modal.getByRole('button', { name: 'Править JSON' }).click();

  const draft = page.getByRole('dialog', { name: 'Правила Xray' });
  const editor = draft.locator('.cm-content');
  await expect(editor).toBeVisible();
  await editor.fill('{"routing":');
  await draft.getByRole('button', { name: 'В предпросмотр' }).click();
  await expect(draft.getByRole('status')).not.toBeEmpty();
  await editor.fill('// local draft\n' + JSON.stringify({ routing: rules('modified') }));
  await draft.getByRole('button', { name: 'Форматировать' }).click();
  await expect(editor).toContainText('"routing": {');
  await draft.getByRole('button', { name: 'В предпросмотр' }).click();
  await expect(preview).toHaveValue(/local draft[\s\S]*modified/);
  await profiles.selectOption('0');
  await expect(preview).toHaveValue(/primary/);
  await profiles.selectOption('1');
  await expect(preview).toHaveValue(/modified/);
  await modal.getByRole('button', { name: 'К списку шаблонов' }).click();
  await modal.locator('.routing-template-item').first().click();
  await expect(preview).toHaveValue(/proxy-telegram-ip/);
  await expect(profiles).toBeHidden();
  await expect(modal.locator('#routing-template-view-field')).toBeHidden();
});
