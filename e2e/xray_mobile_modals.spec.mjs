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
