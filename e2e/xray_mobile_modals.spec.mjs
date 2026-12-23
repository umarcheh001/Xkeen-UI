import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const sizes = [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }];
const uuid = '11111111-1111-4111-8111-111111111111';
const link = `vless://${uuid}@very-long-server-hostname.example.test:443?type=tcp&security=tls#mobile`;

async function openXray(page, theme) {
  const payload = { ok: true, file: '04_outbounds.json', config: { outbounds: [] }, text: '{"outbounds":[]}', url: '' };
  await page.route('**/api/outbounds', r => r.fulfill({ json: payload }));
  await page.route('**/api/outbounds?*', r => r.fulfill({ json: payload }));
  await page.route('**/api/xray/outbounds/nodes**', r => r.fulfill({ json: { ok: true, nodes: [] } }));
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await expect(page.locator('#view-routing')).toHaveClass(/xk-routing-mobile-ready/);
  await page.locator('[data-routing-mobile-tab="outbounds"]').click();
  await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
}

test('Xray routing wizards keep stacked steps inside the scrolling body on a phone', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.route('**/api/xray/outbound-tags**', r => r.fulfill({ json: { ok: true, tags: ['proxy-a', 'proxy-b', 'direct'] } }));
  await openXray(page, 'dark');
  await page.locator('[data-routing-mobile-tab="rules"]').click();
  for (const size of sizes) {
    await page.setViewportSize(size);
    for (const [button, id, panels] of [
      ['routing-balancer-quick-btn', 'routing-balancer-quick-modal', '.xk-qb-panel'],
      ['routing-forced-rules-btn', 'routing-forced-rules-modal', '.xk-forced-wizard-panel'],
    ]) {
      await page.locator(`#${button}`).click();
      const modal = page.locator(`#${id}`);
      await expect(modal).toBeVisible();
      await checkWorkbench(page, modal, panels);
      if (size.width === 393) await modal.screenshot({ path: testInfo.outputPath(`${id}.png`) });
      await modal.locator('.modal-close').click();
      await expect(modal).toBeHidden();
    }
  }
});

test('quick balancer follows the Liquid Glass preference and stays usable on phones', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.route('**/api/xray/outbound-tags**', route => route.fulfill({ json: { ok: true, tags: ['proxy-a', 'proxy-b', 'direct'] } }));
  await page.route('**/api/xray/observatory/config', route => route.fulfill({ json: { ok: true, exists: false } }));
  await openXray(page, 'dark');
  await page.locator('[data-routing-mobile-tab="rules"]').click();
  const menu = page.locator('#xk-mihomo-panel-menu');
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
  await menu.getByText('Liquid Glass', { exact: true }).tap();
  await expect(page.locator('html')).toHaveAttribute('data-xk-liquid-glass', '');
  await menu.locator('[data-xk-menu-close]').click();

  const modal = page.locator('#routing-balancer-quick-modal');
  const launch = page.locator('#routing-balancer-quick-btn');
  const field = modal.locator('#routing-balancer-quick-tag');
  const tags = modal.locator('#routing-balancer-quick-tags');
  const option = modal.locator('.xk-qb-option-card').first();
  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await launch.tap();
      await expect(tags).toHaveValue('proxy-a\nproxy-b');
      await checkWorkbench(page, modal, '.xk-qb-panel');
      await expect(field).not.toBeFocused();
      for (const selector of ['.modal-content', '.modal-header', '.modal-actions', '.xk-qb-lead', '.xk-qb-panel', '.routing-rule-input', '.xk-qb-option-card', '.xkeen-textarea', '.xk-qb-footer-btn']) {
        await expect(modal.locator(selector).first()).toHaveCSS('background-image', /linear-gradient/);
      }
      expect((await field.boundingBox()).height).toBeGreaterThanOrEqual(44);
      expect((await modal.locator('.modal-close').boundingBox()).height).toBeGreaterThanOrEqual(40);
      const button = modal.locator('#routing-balancer-quick-run-btn');
      expect((await button.boundingBox()).height).toBeGreaterThanOrEqual(44);
      const activeBackground = await option.evaluate(node => getComputedStyle(node).backgroundImage);
      await option.tap();
      await expect(option).not.toHaveCSS('background-image', activeBackground);
      await option.tap();
      await tags.scrollIntoViewIfNeeded();
      await expect(button).toBeInViewport();
      if (size.width === 393) {
        await modal.screenshot({ path: testInfo.outputPath(`quick-balancer-glass-${theme}-tags.png`), animations: 'disabled' });
        await modal.locator('.modal-body').evaluate(node => { node.scrollTop = 0; });
        await modal.screenshot({ path: testInfo.outputPath(`quick-balancer-glass-${theme}.png`), animations: 'disabled' });
      }
      await modal.locator('#routing-balancer-quick-cancel-btn').tap();
      await expect(modal).toBeHidden();
    }
  }
  await page.setViewportSize(sizes[1]);
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
  await menu.getByText('Liquid Glass', { exact: true }).tap();
  await expect(page.locator('html')).not.toHaveAttribute('data-xk-liquid-glass', '');
  await menu.locator('[data-xk-menu-close]').click();
  await launch.tap();
  await expect(modal.locator('.modal-content')).toHaveCSS('background-image', 'none');
  await expect(field).toHaveCSS('background-image', 'none');
  await checkWorkbench(page, modal, '.xk-qb-panel');
});

test('forced routing follows Liquid Glass and keeps editing feedback visible on phones', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.route('**/api/xray/outbound-tags**', route => route.fulfill({ json: { ok: true, tags: ['proxy-a', 'direct'] } }));
  await openXray(page, 'dark');
  await page.locator('[data-routing-mobile-tab="rules"]').click();
  const modal = page.locator('#routing-forced-rules-modal');
  const target = modal.locator('#routing-forced-rules-outbound');
  const values = modal.locator('#routing-forced-rules-values');
  const add = modal.locator('#routing-forced-rules-add-btn');
  const status = modal.locator('#routing-forced-rules-status');
  const run = modal.locator('#routing-forced-rules-run-btn');
  const domain = 'very-long-service-name-for-mobile-layout-testing.example.com';

  await page.locator('#routing-forced-rules-btn').tap();
  await expect(target).toBeEnabled();
  await add.tap();
  await expect(status).toHaveClass(/is-error/);
  await expect(status).toBeInViewport();
  await target.selectOption('direct');
  await values.fill(`youtube.com\n${domain}\n1.2.3.4/32`);
  await add.tap();
  await expect(status).toContainText('Добавлено');
  await expect(status).not.toHaveClass(/is-error/);
  await expect(status).toBeInViewport();
  const card = modal.locator('.xk-forced-rule-card');
  const collapse = card.locator('.xk-forced-rule-collapse');
  const chip = card.locator('.xk-chip').filter({ hasText: domain });
  await expect(chip).toBeVisible();
  await modal.locator('.xk-forced-advanced > summary').tap();

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await checkWorkbench(page, modal, '.xk-forced-wizard-panel');
      for (const selector of ['.modal-content', '.modal-header', '.modal-actions', '.xk-forced-wizard-lead', '.xk-forced-wizard-panel', '.routing-rule-input', '.xkeen-textarea', '.xk-forced-option-card', '.xk-forced-rule-card', '.xk-chip', '.xk-forced-primary-action']) {
        await expect(modal.locator(selector).first()).toHaveCSS('background-image', /linear-gradient/);
      }
      for (const control of [target, add, run]) expect((await control.boundingBox()).height).toBeGreaterThanOrEqual(44);
      expect((await modal.locator('.modal-close').boundingBox()).height).toBeGreaterThanOrEqual(40);
      await expect(run).toBeInViewport();
      await expect(status).toBeInViewport();
      await collapse.tap();
      await expect(chip).toBeHidden();
      await collapse.tap();
      await expect(chip).toBeVisible();
      if (size.width === 393) {
        await modal.locator('.modal-body').evaluate(node => { node.scrollTop = 0; });
        await modal.screenshot({ path: testInfo.outputPath(`forced-routing-glass-${theme}.png`), animations: 'disabled' });
        await modal.locator('.modal-body').evaluate(node => { node.scrollTop = node.scrollHeight; });
        await modal.screenshot({ path: testInfo.outputPath(`forced-routing-glass-${theme}-routes.png`), animations: 'disabled' });
      }
    }
  }
  await chip.locator('.xk-chip-remove').tap();
  await expect(chip).toBeHidden();
  await expect(status).toContainText('Адрес удалён');
  await modal.locator('#routing-forced-rules-cancel-btn').tap();
  await expect(modal).toBeHidden();
});

async function checkWorkbench(page, modal, panels) {
  await settleAnimations(modal);
  const layout = await modal.evaluate((el, panels) => {
    const body = el.querySelector('.modal-body');
    const frame = el.querySelector('.modal-content').getBoundingClientRect();
    const header = el.querySelector('.modal-header').getBoundingClientRect();
    const footer = el.querySelector('.modal-actions').getBoundingClientRect();
    const bodyBox = body.getBoundingClientRect();
    const steps = [...el.querySelectorAll(panels)].map(panel => {
      const box = panel.getBoundingClientRect();
      return { box: box.toJSON(), childrenFit: [...panel.children].filter(child => child.getBoundingClientRect().height).every(child => {
        const childBox = child.getBoundingClientRect();
        return childBox.top >= box.top - 1 && childBox.bottom <= box.bottom + 1;
      }), scrolling: panel.scrollHeight > panel.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(panel).overflowY) };
    });
    return { frame: frame.toJSON(), header: header.toJSON(), footer: footer.toJSON(), body: bodyBox.toJSON(), overflow: body.scrollWidth > body.clientWidth + 1, steps };
  }, panels);
  const viewport = page.viewportSize();
  expect(layout.frame.left).toBeGreaterThanOrEqual(0);
  expect(layout.frame.top).toBeCloseTo(6, 0);
  expect(layout.frame.right).toBeLessThanOrEqual(viewport.width + 1);
  expect(layout.frame.bottom).toBeLessThanOrEqual(viewport.height + 1);
  expect(layout.header.bottom).toBeLessThanOrEqual(layout.body.top + 1);
  expect(layout.body.bottom).toBeLessThanOrEqual(layout.footer.top + 1);
  expect(layout.body.height).toBeGreaterThan(80);
  expect(layout.overflow).toBe(false);
  expect(layout.steps).toHaveLength(2);
  expect(layout.steps.every(step => step.childrenFit && !step.scrolling)).toBe(true);
  expect(layout.steps[0].box.bottom).toBeLessThanOrEqual(layout.steps[1].box.top + 1);
}

test('routing templates fit the phone and import the selected code into the editor', async ({ page }, testInfo) => {
  await page.route('**/api/xray/outbound-tags?all=1', route => route.fulfill({
    json: { ok: true, tags: ['direct', 'block', 'vless-reality'] },
  }));
  await openXray(page, 'dark');
  await page.locator('[data-routing-mobile-tab="config"]').click();
  const modal = page.locator('#routing-template-modal');
  const items = modal.locator('.routing-template-item');
  const preview = modal.locator('.routing-template-preview');
  const back = modal.getByRole('button', { name: 'К списку шаблонов' });
  const expand = modal.getByRole('button', { name: 'Развернуть редактор' });
  const close = modal.getByRole('button', { name: 'Закрыть', exact: true });
  const engine = modal.locator('.modal-header').getByRole('combobox', { name: 'Выбор движка редактора' });
  const apply = modal.getByRole('button', { name: 'В редактор' });

  const menu = page.locator('.xk-routing-menu');
  await menu.locator('summary').click();
  await page.locator('#routing-import-template-btn').click();
  await expect(menu).not.toHaveAttribute('open');
  await expect(items).toHaveCount(3);

  for (const size of sizes) {
    await page.setViewportSize(size);
    await settleAnimations(modal);
    expect((await modal.locator('.modal-content').boundingBox()).y).toBeCloseTo(6, 0);
    await expect(preview).toBeHidden();
    await expect(engine).toBeHidden();
    await expect(apply).toBeHidden();
    const cards = await items.evaluateAll(buttons => buttons.map(button => {
      const box = button.getBoundingClientRect();
      const description = button.querySelector('.routing-template-item-desc').getBoundingClientRect();
      return { top: box.top, bottom: box.bottom, height: box.height, fits: description.bottom <= box.bottom };
    }));
    expect(cards.every(card => card.fits && card.height >= 44)).toBe(true);
    expect(cards[0].bottom).toBeLessThan(cards[1].top);
    expect(cards[1].bottom).toBeLessThan(cards[2].top);
    const disclosure = await modal.locator('.routing-template-external > summary').boundingBox();
    expect(disclosure.y - cards[2].bottom).toBeGreaterThanOrEqual(0);
    expect(disclosure.y - cards[2].bottom).toBeLessThan(16);
    if (size.width === 393) await modal.screenshot({ path: testInfo.outputPath('routing-templates-list.png') });

    await items.first().click();
    await expect(back).toBeFocused();
    await expect(items.first()).toBeHidden();
    await expect(modal.locator('#routing-template-preview')).toHaveValue(/proxy-telegram-ip/);
    await expect(modal.locator('#routing-template-profile-field')).toBeHidden();
    await expect(modal.locator('#routing-template-view-field')).toBeHidden();
    await expect(engine).toBeVisible();
    const [engineBox, closeBox] = await Promise.all([engine.boundingBox(), close.boundingBox()]);
    expect(engineBox.y).toBeCloseTo(closeBox.y, 0);
    expect(engineBox.x + engineBox.width).toBeLessThan(closeBox.x);
    for (const button of [back, expand, close]) {
      await expect(button).toBeVisible();
      expect(await button.boundingBox()).toMatchObject({ width: 32, height: 32 });
    }
    await expect(apply).toBeEnabled();
    await expect(modal.getByRole('button', { name: 'Редактировать шаблон' })).toBeHidden();
    const code = await preview.locator('.xkeen-cm6-host, .CodeMirror, textarea:visible').first().boundingBox();
    const footer = await modal.locator('.modal-actions').boundingBox();
    expect(code.height).toBeGreaterThan(size.height <= 360 ? 75 : 110);
    expect(code.y + code.height).toBeLessThanOrEqual(footer.y + 1);
    expect(footer.y + footer.height).toBeLessThanOrEqual(size.height + 1);
    if (size.width === 393) {
      await modal.screenshot({ path: testInfo.outputPath('routing-templates-preview.png') });
      await expand.click();
      const fullscreen = page.getByRole('dialog', { name: 'Редактор на весь экран' });
      const exit = fullscreen.getByRole('button', { name: 'Выйти из полного экрана' });
      await expect(exit).toBeVisible();
      expect(await exit.boundingBox()).toMatchObject({ width: 32, height: 32 });
      await page.screenshot({ path: testInfo.outputPath('routing-templates-fullscreen.png') });
      await exit.click();
      await expect(fullscreen).toBeHidden();
      await expect(expand).toBeFocused();
    }
    await back.click();
    await expect(items.first()).toBeFocused();
  }

  await page.setViewportSize(sizes[1]);
  await page.evaluate(() => window.XKeen.ui.applyTheme('light'));
  await items.last().click();
  await expect(modal.locator('#routing-template-preview')).toHaveValue(/proxy-fallback/);
  await modal.screenshot({ path: testInfo.outputPath('routing-templates-preview-light.png') });
  const imported = page.evaluate(() => new Promise(resolve => {
    document.addEventListener('xkeen:routing-editor-content', event => {
      if (event.detail.reason === 'template-import') resolve(event.detail.dirty);
    });
  }));
  await apply.click();
  await expect(modal).toBeHidden();
  expect(await imported).toBe(true);
  await expect(page.locator('#view-routing .cm-content')).toContainText('proxy-fallback');
});

test('routing templates use the mobile Liquid Glass surface', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openXray(page, 'dark');
  await page.locator('[data-routing-mobile-tab="config"]').click();
  await page.locator('.xk-routing-menu-trigger').click();
  await page.locator('#routing-import-template-btn').click();

  const modal = page.locator('#routing-template-modal');
  await expect(modal.locator('.routing-template-item')).toHaveCount(3);
  await expect(modal.locator('.modal-content')).toHaveCSS('background-image', /linear-gradient/);
  await expect(modal.locator('.modal-content')).toHaveCSS('border-radius', '16px');
  await expect(modal.locator('.modal-header')).toHaveCSS('background-image', /linear-gradient/);
  await expect(modal.locator('.routing-template-item').first()).toHaveCSS('background-image', /linear-gradient/);
  const external = modal.locator('.routing-template-external');
  const summary = external.locator('summary');
  await expect(external).toHaveCSS('background-image', /linear-gradient/);
  await expect(summary).toHaveCSS('border-radius', '9px');
  await expect(modal.locator('.routing-template-actions button').first()).toHaveCSS('background-image', /linear-gradient/);
  await modal.screenshot({ path: testInfo.outputPath('routing-templates-glass-collapsed-mobile.png'), animations: 'disabled' });
  await summary.click();
  await expect(summary).toHaveCSS('border-radius', '9px 9px 0px 0px');
  await expect(modal.locator('#routing-template-external-source')).toHaveCSS('background-image', /linear-gradient/);
  await expect(modal.locator('.routing-template-tag-field input').first()).toHaveCSS('background-image', /linear-gradient/);
  await expect(modal.locator('#routing-template-external-form button').first()).toHaveCSS('background-image', /linear-gradient/);
  expect(await modal.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
  await modal.screenshot({ path: testInfo.outputPath('routing-templates-glass-mobile.png'), animations: 'disabled' });
});

test('external routing keeps all three Xray tags on one phone row', async ({ page }, testInfo) => {
  await openXray(page, 'dark');
  await page.locator('[data-routing-mobile-tab="config"]').click();
  await page.locator('.xk-routing-menu-trigger').click();
  await page.locator('#routing-import-template-btn').click();
  const modal = page.locator('#routing-template-modal');
  const body = modal.locator('.modal-body');
  const footer = modal.locator('.modal-actions');
  const disclosure = modal.locator('.routing-template-external > summary');
  const submit = modal.getByRole('button', { name: 'Показать правила Xray' });
  const source = modal.getByLabel('Ссылка или JSON маршрутизации');
  const tags = ['Прямой выход', 'Блокировка', 'Прокси'].map(name => modal.getByLabel(name, { exact: true }));
  await expect(modal.locator('.routing-template-item')).toHaveCount(3);
  await disclosure.click();
  for (const field of await modal.locator('.routing-template-tag-field').all()) await expect(field).toHaveAttribute('data-tooltip', /Тег Xray/);
  await expect(source).toHaveAttribute('aria-label', 'Ссылка или JSON маршрутизации');
  await expect(submit).toHaveAttribute('data-tooltip', /сгенерированные правила Xray/);

  for (const size of sizes) {
    await page.setViewportSize(size);
    await submit.scrollIntoViewIfNeeded();
    const [first, second, third, sourceBox, submitBox] = await Promise.all([...tags, source, submit].map(el => el.boundingBox()));
    expect(first.y).toBeCloseTo(second.y, 0);
    expect(first.y).toBeCloseTo(third.y, 0);
    expect(first.width).toBeCloseTo(second.width, 0);
    expect(first.width).toBeCloseTo(third.width, 0);
    expect(first.x).toBeCloseTo(sourceBox.x, 0);
    expect(third.x + third.width).toBeCloseTo(sourceBox.x + sourceBox.width, 0);
    expect(submitBox.y).toBeGreaterThan(third.y + third.height);
    expect(submitBox.width).toBeLessThan(sourceBox.width);
    expect(await body.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    expect((await footer.boundingBox()).y).toBeGreaterThanOrEqual(submitBox.y + submitBox.height - 1);
    if (size.width === 393) await modal.screenshot({ path: testInfo.outputPath('routing-templates-external-mobile.png') });
  }

  await source.fill('{');
  await submit.click();
  const status = modal.locator('#routing-template-external-status');
  await expect(status).toHaveText(/Некорректный JSON/);
  await expect(status).toBeInViewport();

  await source.fill(JSON.stringify({ ProxySites: ['full:video.example'] }));
  await tags[2].fill('exit');
  await submit.click();
  const back = modal.getByRole('button', { name: 'К списку шаблонов' });
  await expect(back).toBeFocused();
  await expect(disclosure).toBeHidden();
  await expect(modal.locator('#routing-template-preview')).toHaveValue(/"outboundTag": "exit"/);
  await expect(modal.locator('#routing-template-profile-field')).toBeHidden();
  await back.click();
  await expect(disclosure).toBeFocused();
  await disclosure.click();
  await expect(tags[2]).toHaveValue('exit');
});

test('custom routing templates can be saved, edited and removed from the phone', async ({ page }) => {
  test.skip(!!process.env.E2E_BASE_URL, 'Uses disposable local templates');
  await openXray(page, 'light');
  await page.locator('[data-routing-mobile-tab="config"]').click();
  await page.locator('.xk-routing-menu-trigger').click();
  await page.locator('#routing-import-template-btn').click();

  const modal = page.locator('#routing-template-modal');
  await modal.getByRole('button', { name: 'Сохранить как шаблон' }).click();
  const save = page.locator('#routing-template-save-modal');
  await save.getByLabel('Имя файла').fill('mobile-test.jsonc');
  await save.getByLabel('Название (опционально)').fill('Мой шаблон');
  await save.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(save).toBeHidden();
  await expect(modal.locator('#routing-template-title')).toHaveText('Мой шаблон');

  await modal.getByRole('button', { name: 'Редактировать шаблон' }).click();
  const edit = page.locator('#routing-template-edit-modal');
  await expect(edit.locator('.cm-content')).toBeVisible();
  await expect(edit.locator('#routing-template-edit-content')).toHaveValue(/proxy-telegram-ip/);
  await edit.getByLabel('Название (опционально)').fill('Мой новый шаблон');
  await edit.getByRole('button', { name: 'Сохранить', exact: true }).click();
  await expect(edit).toBeHidden();
  await expect(modal.locator('#routing-template-title')).toHaveText('Мой новый шаблон');

  await modal.getByRole('button', { name: 'Удалить шаблон' }).click();
  await expect(page.locator('#confirm-modal-title')).toHaveText('Удалить шаблон?');
  await page.locator('#confirm-modal-ok-btn').click();
  await expect(modal.locator('.routing-template-item')).toHaveCount(3);
});

test('mini-generator keeps glass form, result and feedback reachable on a phone', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openXray(page, 'dark');
  await page.locator('#outbounds-build-btn').tap();
  const modal = page.locator('#outbounds-generator-modal');
  const host = modal.locator('#outbounds-gen-host');
  const status = modal.locator('#outbounds-gen-status');
  const generate = modal.locator('#outbounds-gen-generate-btn');
  const insert = modal.locator('#outbounds-gen-insert-btn');
  const preview = modal.locator('#outbounds-gen-preview');
  const advanced = modal.locator('#outbounds-gen-advanced');
  await expect(host).not.toBeFocused();
  await generate.tap();
  await expect(status).toHaveAttribute('data-state', 'error');
  await expect(status).toBeInViewport();
  await expect(insert).toBeDisabled();

  await modal.locator('#outbounds-gen-proto').selectOption('ss');
  await expect(modal.locator('#outbounds-gen-ss-method')).toBeVisible();
  await expect(modal.locator('#outbounds-gen-uuid')).toBeHidden();
  await modal.locator('#outbounds-gen-proto').selectOption('vless');
  await modal.locator('#outbounds-gen-type').selectOption('tcp');
  await modal.locator('#outbounds-gen-security').selectOption('tls');
  await host.fill('very-long-server-hostname.example.test');
  await modal.locator('#outbounds-gen-port').fill('443');
  await modal.locator('#outbounds-gen-uuid').fill(uuid);
  await advanced.locator('summary').tap();
  await modal.locator('#outbounds-gen-sni').fill('very-long-server-hostname.example.test');
  await generate.tap();
  await expect(preview).toHaveValue(/^vless:\/\//);
  await expect(status).toHaveAttribute('data-state', 'success');
  await expect(preview).toBeInViewport();

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await checkWorkbench(page, modal, '.xk-gen-panel');
      for (const selector of ['.modal-content', '.modal-header', '.modal-actions', '.xk-gen-lead', '.xk-gen-panel', '.xk-gen-summary', '#outbounds-gen-host', '#outbounds-gen-proto', '#outbounds-gen-advanced', '#outbounds-gen-advanced > summary', '#outbounds-gen-preview', '#outbounds-gen-generate-btn', '#outbounds-gen-insert-btn']) {
        await expect(modal.locator(selector).first()).toHaveCSS('background-image', /linear-gradient/);
      }
      for (const control of [host, generate, insert, advanced.locator('summary')]) {
        expect((await control.boundingBox()).height).toBeGreaterThanOrEqual(44);
      }
      await expect(status).toBeInViewport();
      await expect(insert).toBeInViewport();
      if (size.width === 393) {
        await modal.locator('.modal-body').evaluate(el => { el.scrollTop = 0; });
        await modal.screenshot({ path: testInfo.outputPath(`mini-generator-glass-${theme}.png`), animations: 'disabled' });
        await preview.scrollIntoViewIfNeeded();
        await modal.screenshot({ path: testInfo.outputPath(`mini-generator-glass-${theme}-result.png`), animations: 'disabled' });
      }
    }
  }
  await host.fill('edited.example.test');
  await expect(preview).toHaveValue('');
  await expect(insert).toBeDisabled();
  await expect(status).toContainText('Параметры изменены');
  await generate.tap();
  await expect(insert).toBeEnabled();
  await insert.tap();
  await expect(modal).toBeHidden();
  await expect(page.locator('#outbounds-url')).toHaveValue(/edited\.example\.test/);
});

test('proxy pool uses glass cards and full-width link editing on a phone', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openXray(page, 'dark');
  await page.locator('#outbounds-pool-btn').tap();
  const modal = page.locator('#outbounds-pool-modal');
  const input = modal.locator('#outbounds-pool-input');
  const add = modal.locator('#outbounds-pool-add-btn');
  const status = modal.locator('#outbounds-pool-status');
  const save = modal.locator('#outbounds-pool-save-btn');
  const rows = modal.locator('#outbounds-pool-tbody tr');
  const mark = modal.locator('#outbounds-pool-entware-mark-btn');
  await expect(modal.locator('.xk-pool-lead-icon use')).toHaveAttribute('href', /#xk-pool$/);
  await expect(input).not.toBeFocused();
  await expect(modal.locator('#outbounds-pool-empty')).toHaveCSS('background-image', /linear-gradient/);
  await expect(save).toBeDisabled();
  await add.tap();
  await expect(status).toHaveClass(/is-error/);
  await expect(status).toBeInViewport();
  await input.fill(`mobile | ${link}\nsecond | ${link}`);
  await add.tap();
  await expect(input).not.toBeFocused();
  await expect(rows).toHaveCount(2);
  await expect(status).not.toHaveClass(/is-error/);
  await expect(status).toContainText('Итог строк: 2');
  await expect(save).toBeEnabled();
  await expect(mark).toHaveAttribute('aria-pressed', 'false');
  await mark.tap();
  await expect(mark).toHaveAttribute('aria-pressed', 'true');
  const replaceCard = modal.locator('.xk-pool-replace-card');
  await modal.locator('#outbounds-pool-replace').check();
  await expect(modal.locator('#outbounds-pool-replace')).toBeChecked();

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await checkWorkbench(page, modal, '.xk-pool-panel');
      await expect(rows.first()).toHaveCSS('border-radius', '12px');
      await expect(modal.locator('.xk-pool-table')).toHaveCSS('border-top-width', '0px');
      await expect(modal.locator('.xk-pool-table')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
      for (const selector of ['.modal-content', '.modal-header', '.modal-actions', '.xk-pool-lead', '.xk-pool-panel', '#outbounds-pool-input', '.xk-pool-action', '#outbounds-pool-tbody tr', '.xray-log-filter', '#outbounds-pool-entware-mark-btn', '#outbounds-pool-save-btn']) {
        await expect(modal.locator(selector).first()).toHaveCSS('background-image', /linear-gradient/);
      }
      for (const control of [add, save, mark, rows.first().locator('.xk-pool-delete-btn')]) {
        expect((await control.boundingBox()).height).toBeGreaterThanOrEqual(44);
      }
      expect((await replaceCard.boundingBox()).height).toBeLessThanOrEqual(48);
      const tag = await rows.first().getByRole('textbox', { name: 'Tag 1' }).boundingBox();
      const url = await rows.first().getByRole('textbox', { name: 'URL 1' }).boundingBox();
      if (size.width < 600) {
        expect(url.y).toBeGreaterThanOrEqual(tag.y + tag.height);
        expect(url.width).toBeGreaterThan(tag.width);
      }
      await expect(status).toBeInViewport();
      await expect(save).toBeInViewport();
      if (size.width === 393) {
        await modal.locator('.modal-body').evaluate(el => { el.scrollTop = 0; });
        await modal.screenshot({ path: testInfo.outputPath(`pool-glass-${theme}.png`), animations: 'disabled' });
        await rows.last().scrollIntoViewIfNeeded();
        await modal.screenshot({ path: testInfo.outputPath(`pool-glass-${theme}-result.png`), animations: 'disabled' });
      }
    }
  }
  await rows.first().getByRole('textbox', { name: 'Tag 1' }).fill('edited');
  await rows.last().locator('.xk-pool-delete-btn').tap();
  await expect(rows).toHaveCount(1);
  await expect(rows.first().getByRole('textbox', { name: 'Tag 1' })).toHaveValue('edited');
  await expect(status).toContainText('Строка удалена');
  await modal.locator('.modal-close').tap();
  await expect(modal).toBeHidden();
});

for (const theme of ['dark', 'light']) {
  test(`Xray generator and pool keep their steps and actions separate on a phone in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await openXray(page, theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await page.locator('#outbounds-build-btn').click();
      const generator = page.locator('#outbounds-generator-modal');
      await expect(generator).toBeVisible();
      await checkWorkbench(page, generator, '.xk-gen-panel');
      await page.locator('#outbounds-gen-proto').selectOption('vless');
      await page.locator('#outbounds-gen-type').selectOption('tcp');
      await page.locator('#outbounds-gen-security').selectOption('tls');
      await page.locator('#outbounds-gen-host').fill('very-long-server-hostname.example.test');
      await page.locator('#outbounds-gen-port').fill('443');
      await page.locator('#outbounds-gen-uuid').fill(uuid);
      if (!await generator.locator('#outbounds-gen-advanced').evaluate(el => el.open)) {
        await generator.locator('#outbounds-gen-advanced > summary').click();
      }
      await page.locator('#outbounds-gen-sni').fill('very-long-server-hostname.example.test');
      await page.locator('#outbounds-gen-generate-btn').click();
      await expect(page.locator('#outbounds-gen-preview')).toHaveValue(/^vless:\/\//);
      await checkWorkbench(page, generator, '.xk-gen-panel');
      if (size.width === 393) {
        await generator.locator('.modal-body').evaluate(el => el.scrollTop = 0);
        await generator.screenshot({ path: testInfo.outputPath(`generator-form-${theme}.png`) });
        await page.locator('#outbounds-gen-preview').scrollIntoViewIfNeeded();
        await generator.screenshot({ path: testInfo.outputPath(`generator-result-${theme}.png`) });
      }
      await page.locator('#outbounds-gen-insert-btn').click();
      await expect(generator).toBeHidden();
      await expect(page.locator('#outbounds-url')).toHaveValue(/^vless:\/\//);

      await page.locator('#outbounds-pool-btn').click();
      const pool = page.locator('#outbounds-pool-modal');
      await expect(pool).toBeVisible();
      await checkWorkbench(page, pool, '.xk-pool-panel');
      await page.locator('#outbounds-pool-input').fill(`mobile | ${link}\nsecond | ${link}`);
      await page.locator('#outbounds-pool-add-btn').click();
      await expect(page.locator('#outbounds-pool-tbody tr')).toHaveCount(2);
      await checkWorkbench(page, pool, '.xk-pool-panel');
      await expect(page.locator('#outbounds-pool-save-btn')).toBeEnabled();
      if (size.width === 393) {
        await pool.locator('.modal-body').evaluate(el => el.scrollTop = 0);
        await pool.screenshot({ path: testInfo.outputPath(`pool-source-${theme}.png`) });
        await page.locator('#outbounds-pool-tbody tr').last().scrollIntoViewIfNeeded();
        await pool.screenshot({ path: testInfo.outputPath(`pool-result-${theme}.png`) });
      }
      await page.locator('#outbounds-pool-close-btn').click();
      await expect(pool).toBeHidden();
    }
  });
}
