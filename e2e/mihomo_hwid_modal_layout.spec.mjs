import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, clickMihomoEditorAction, settleAnimations } from './fixtures.mjs';


test('HWID profile help explains mobile device fields and stays usable on a phone', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen.mihomo.hwid.diag.open.v3', '1'));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('.xk-mihomo-menu summary').click();
  await clickMihomoEditorAction(page, 'mihomo-hwid-sub-btn');

  await page.locator('#mihomo-hwid-diag').evaluate((node) => node.classList.remove('hidden'));
  const helpButton = page.locator('#mihomo-hwid-help-btn');
  await expect(helpButton.locator('..')).toHaveClass(/xk-hw-device-actions/);
  expect(await helpButton.evaluate((node) => node.previousElementSibling?.id)).toBe('mihomo-hwid-reset-btn');
  const help = page.locator('#mihomo-hwid-help-modal');
  const close = help.locator('.modal-header').getByRole('button', { name: 'Закрыть справку' });
  await helpButton.click();
  await expect(help).toBeVisible();
  await expect(help.getByRole('button', { name: /^Закрыть/ })).toHaveCount(1);
  await expect(help.locator('.modal-actions')).toHaveCount(0);
  await expect(close).toBeFocused();
  await expect(help).toContainText('Android, iPhone');
  await expect(help).toContainText('User-Agent');
  await expect(help).toContainText('proxy-provider');
  await expect(help).toContainText('x-device-model');
  await expect(help).toContainText('SM-A546E');
  await page.screenshot({ path: testInfo.outputPath('hwid-help-desktop.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await expect(help).toBeHidden();
  await expect(helpButton).toBeFocused();
  await helpButton.click();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: testInfo.outputPath('hwid-help-mobile.png'), animations: 'disabled' });
  await expect.poll(() => help.evaluate((node) => ({
    page: document.documentElement.scrollWidth <= innerWidth,
    body: node.querySelector('.xk-hw-help-body').scrollWidth <= node.querySelector('.xk-hw-help-body').clientWidth,
    header: node.querySelector('.modal-header').getBoundingClientRect().bottom
      <= node.querySelector('.xk-hw-help-body').getBoundingClientRect().top,
    closeRight: node.querySelector('.modal-close').getBoundingClientRect().right > innerWidth / 2,
  }))).toEqual({ page: true, body: true, header: true, closeRight: true });
  for (const [width, theme] of [[393, 'dark'], [320, 'light']]) {
    await page.setViewportSize({ width, height: 800 });
    await page.evaluate(value => {
      document.documentElement.dataset.theme = value;
      document.documentElement.toggleAttribute('data-xk-liquid-glass', true);
    }, theme);
    const body = help.locator('.xk-hw-help-body');
    await body.evaluate(el => { el.scrollTop = 0; });
    await settleAnimations(help);
    await expect(help.locator('.xk-hw-help-content')).toHaveCSS('background-image', /gradient/);
    await expect(help.locator('section').first()).toHaveCSS('background-image', /gradient/);
    await page.screenshot({ path: testInfo.outputPath(`hwid-help-glass-${theme}.png`), animations: 'disabled' });
    const before = await close.boundingBox();
    expect(await body.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    await body.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(help.locator('section').last()).toBeInViewport();
    await expect(close).toBeInViewport();
    expect((await close.boundingBox()).y).toBeCloseTo(before.y);
  }
  await close.click();
  await expect(help).toBeHidden();
  await expect(helpButton).toBeFocused();
  await expect(page.locator('#mihomo-hwid-modal')).toBeVisible();
});


test('HWID subscription uses the resizable Operator workbench and stretches its YAML preview', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.route('**/api/mihomo/hwid/probe', route => route.fulfill({
    json: { ok: true, profile: { suggested_name: 'Workbench' }, probe: { http_status: 200 } },
  }));
  await page.addInitScript(() => {
    localStorage.removeItem('xk.modal.state.v1.mihomo-hwid');
    localStorage.removeItem('xk.modal.state.v1.mihomo-hwid-source');
    localStorage.setItem('xkeen.mihomo.hwid.diag.open.v3', '0');
    localStorage.setItem('xkeen.mihomo.hwid.preview.open.v1', '0');
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('#view-mihomo')).toBeVisible();
  await openMihomoConfig(page);
  const menu = page.locator('.xk-mihomo-menu');
  await menu.locator('summary').click();
  await expect(page.locator('#mihomo-hwid-sub-btn')).toBeVisible();

  await clickMihomoEditorAction(page, 'mihomo-hwid-sub-btn');
  await expect(page.locator('#mihomo-hwid-modal')).toBeVisible();
  const modal = page.locator('#mihomo-hwid-modal');
  const content = modal.locator('.modal-content');
  const handle = modal.locator('.modal-resizer');
  await expect(handle).toBeHidden();
  await expect(modal.locator('#mihomo-hwid-preview-panel')).toBeHidden();
  await expect(modal.locator('#mihomo-hwid-diag-toggle')).toBeHidden();
  await expect(modal.locator('#mihomo-hwid-device-hwid')).toBeVisible();
  await expect(modal.locator('.modal-header #mihomo-hwid-engine-select + #mihomo-hwid-close-btn')).toBeVisible();
  await settleAnimations(modal);
  const source = await content.boundingBox();
  expect(source.width).toBeLessThanOrEqual(640);
  const title = await modal.locator('.modal-header .modal-title').boundingBox();
  const from = { x: title.x + title.width / 2, y: title.y + title.height / 2 };
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(from.x + 48, from.y, { steps: 5 });
  await page.mouse.up();
  const moved = await content.boundingBox();
  expect(moved.x).toBeCloseTo(source.x + 48, 0);
  expect(moved.height).toBeCloseTo(source.height, 0);

  await page.locator('#mihomo-hwid-url').fill('https://subscription.example/workbench');
  await page.locator('#mihomo-hwid-probe-btn').click();
  await expect(page.locator('#mihomo-hwid-preview-panel')).toBeVisible();
  await expect(modal.locator('#mihomo-hwid-preview-toggle')).toBeHidden();
  await expect(modal.locator('#mihomo-hwid-preview-body')).toBeVisible();
  await expect(handle).toBeVisible();
  await settleAnimations(modal);

  const before = await page.locator('#mihomo-hwid-modal .xk-hw-preview-wrap').evaluate((node) => {
    const modal = document.querySelector('#mihomo-hwid-modal');
    const content = modal?.querySelector('.modal-content');
    const style = getComputedStyle(node);
    const contentStyle = content ? getComputedStyle(content) : null;
    return {
      previewHeight: node.getBoundingClientRect().height,
      contentHeight: content ? content.getBoundingClientRect().height : 0,
      gridRows: contentStyle ? contentStyle.gridTemplateRows : '',
      previewFlexGrow: style.flexGrow,
    };
  });

  expect(before.gridRows).not.toBe('none');
  expect(before.previewFlexGrow).toBe('1');
  expect((await content.boundingBox()).width).toBeGreaterThan(source.width);

  const box = await handle.boundingBox();
  if (!box) throw new Error('HWID resize handle has no bounding box');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + 120, { steps: 8 });
  await page.mouse.up();

  await expect.poll(() => page.locator('#mihomo-hwid-modal .xk-hw-preview-wrap').evaluate((node) => node.getBoundingClientRect().height)).toBeGreaterThan(before.previewHeight + 40);

  const after = await page.locator('#mihomo-hwid-modal .xk-hw-preview-wrap').evaluate((node) => {
    const content = document.querySelector('#mihomo-hwid-modal .modal-content');
    const editor = node.querySelector('#mihomo-hwid-preview-monaco:not(.hidden), .xk-hw-preview-cm:not(.hidden), #mihomo-hwid-preview:not(.hidden)');
    return {
      previewHeight: node.getBoundingClientRect().height,
      contentHeight: content ? content.getBoundingClientRect().height : 0,
      editorHeight: editor ? editor.getBoundingClientRect().height : 0,
    };
  });

  expect(after.contentHeight).toBeGreaterThan(before.contentHeight + 40);
  expect(after.previewHeight).toBeGreaterThan(before.previewHeight + 40);
  expect(after.editorHeight).toBeGreaterThanOrEqual(after.previewHeight - 2);
  await modal.locator('#mihomo-hwid-url').fill('https://subscription.example/changed');
  await expect(handle).toBeHidden();
  await expect(modal.locator('#mihomo-hwid-preview-panel')).toBeHidden();
  await settleAnimations(modal);
  const reset = await content.boundingBox();
  expect(reset.x).toBeCloseTo(moved.x, 0);
  expect(reset.width).toBeCloseTo(source.width, 0);
  expect(reset.height).toBeCloseTo(source.height, 0);
});


test('HWID device profile is compact, editable, and resets to Mihomo panel defaults', async ({ page }) => {
  await page.addInitScript(() => localStorage.removeItem('xkeen.mihomo.hwid.device-profile.v1'));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('#view-mihomo')).toBeVisible();
  await openMihomoConfig(page);
  const menu = page.locator('.xk-mihomo-menu');
  await menu.locator('summary').click();
  await clickMihomoEditorAction(page, 'mihomo-hwid-sub-btn');

  const editor = page.locator('#mihomo-hwid-diag');
  await expect(editor).toBeVisible();
  const hwid = page.locator('#mihomo-hwid-device-hwid');
  const userAgent = page.locator('#mihomo-hwid-device-ua');
  await expect(hwid).not.toHaveValue('');
  const panelHwid = await hwid.inputValue();
  const panelUa = await userAgent.inputValue();

  await expect(userAgent).toHaveValue(/mihomo\//);
  await expect(page.locator('#mihomo-hwid-ua-android-btn')).toHaveCount(0);
  await expect(page.locator('#mihomo-hwid-ua-iphone-btn')).toHaveCount(0);
  await hwid.fill('CUSTOM-HWID');

  await page.locator('#mihomo-hwid-reset-btn').click();
  await expect(hwid).toHaveValue(panelHwid);
  await expect(userAgent).toHaveValue(panelUa);

  const density = await editor.evaluate((node) => {
    const fields = node.querySelectorAll('.xk-hw-device-input');
    const style = getComputedStyle(node);
    return {
      gap: parseFloat(style.gap || '0'),
      paddingTop: parseFloat(style.paddingTop || '0'),
      maxInputHeight: Math.max(...Array.from(fields).map((field) => field.getBoundingClientRect().height)),
    };
  });
  expect(density.gap).toBeLessThanOrEqual(8);
  expect(density.paddingTop).toBeLessThanOrEqual(10);
  expect(density.maxInputHeight).toBeLessThanOrEqual(36);

  await page.setViewportSize({ width: 390, height: 900 });
  await expect(page.locator('#mihomo-hwid-preview-panel')).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});


test('HWID HAPP redirect stays inside the form and opens the node importer', async ({ page }) => {
  await page.route('**/api/mihomo/hwid/probe', (route) => route.fulfill({
    status: 400,
    json: {
      ok: false,
      error: {
        code: 'HAPP_REDIRECT',
        message: 'Ссылка ведёт на зашифрованную HAPP-подписку.',
        hint: 'Откройте эту ссылку в модале «Узел», чтобы импортировать подписку.',
      },
    },
  }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('.xk-mihomo-menu summary').click();
  await clickMihomoEditorAction(page, 'mihomo-hwid-sub-btn');
  await expect(page.locator('#mihomo-hwid-modal .xk-hw-panel--controls .xk-hw-panel-head')).toBeVisible();

  const layout = await page.locator('#mihomo-hwid-modal').evaluate((modal) => {
    const body = modal.querySelector('.xk-hw-body').getBoundingClientRect();
    const header = modal.querySelector('.xk-hw-header').getBoundingClientRect();
    const controls = modal.querySelector('.xk-hw-panel--controls').getBoundingClientRect();
    const heading = modal.querySelector('.xk-hw-panel--controls .xk-hw-panel-head').getBoundingClientRect();
    return { outerInset: controls.left - body.left, topGap: heading.top - header.bottom };
  });
  expect(layout.outerInset).toBeGreaterThanOrEqual(12);
  expect(layout.topGap).toBeGreaterThanOrEqual(12);

  const source = 'https://provider.example/sub/happ';
  await page.locator('#mihomo-hwid-url').fill(source);
  await page.locator('#mihomo-hwid-probe-btn').click();
  await expect(page.locator('#mihomo-hwid-status')).toContainText('зашифрованную HAPP-подписку');
  await expect(page.locator('#mihomo-hwid-open-node-btn')).toBeVisible();

  await page.locator('#mihomo-hwid-status').evaluate((node) => {
    node.textContent = 'Ошибка: ' + 'happ://crypt4/' + 'A'.repeat(250);
  });
  const overflow = await page.locator('#mihomo-hwid-status').evaluate((node) =>
    node.scrollWidth > node.clientWidth + 1);
  expect(overflow).toBe(false);
  await page.setViewportSize({ width: 390, height: 900 });
  const mobileOverflow = await page.locator('#mihomo-hwid-status').evaluate((node) =>
    node.scrollWidth > node.clientWidth + 1);
  expect(mobileOverflow).toBe(false);

  await page.locator('#mihomo-hwid-open-node-btn').click();
  await expect(page.locator('#mihomo-hwid-modal')).toBeHidden();
  await expect(page.locator('#mihomo-import-modal')).toBeVisible();
  await expect(page.locator('#mihomo-import-input')).toHaveValue(source);
});

test.describe('phone HWID subscription', () => {
  test.use({ isMobile: true, hasTouch: true, userAgent: devices['Pixel 7'].userAgent, viewport: { width: 393, height: 700 }, deviceScaleFactor: 1 });

  test('Liquid Glass follows the theme through the source and device profile', async ({ page }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
    await page.route('**/api/mihomo/hwid/probe', route => route.fulfill({
      json: { ok: true, profile: { suggested_name: 'Mobile' }, probe: { http_status: 200 } },
    }));
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    await clickMihomoEditorAction(page, 'mihomo-hwid-sub-btn');
    const modal = page.locator('#mihomo-hwid-modal');
    const profile = modal.locator('#mihomo-hwid-diag-toggle');
    const url = modal.locator('#mihomo-hwid-url');
    const probe = modal.locator('#mihomo-hwid-probe-btn');
    const apply = modal.locator('#mihomo-hwid-apply-restart-btn');
    await expect(modal.locator('.modal-content')).toHaveCSS('border-radius', '16px');
    await expect(modal.locator('.xk-hw-body')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
      await settleAnimations(modal);
      for (const selector of [
        '.xk-hw-header', '#mihomo-hwid-url', '#mihomo-hwid-name', '.xk-hw-switch',
        '#mihomo-hwid-diag', '#mihomo-hwid-diag-toggle', '.xk-hw-footer', '#mihomo-hwid-probe-btn',
      ]) {
        await expect(modal.locator(selector)).toHaveCSS('background-image', /linear-gradient/);
      }
      const disabledColor = await apply.evaluate(el => getComputedStyle(el).color);
      await expect(modal.locator('#mihomo-hwid-wizard-btn')).not.toHaveCSS('color', disabledColor);
      await modal.screenshot({ path: testInfo.outputPath(`hwid-phone-glass-${theme}.png`) });
    }
    const accent = await probe.evaluate(el => getComputedStyle(el).backgroundColor);
    await url.fill('https://subscription.example/mobile');
    await probe.tap();
    await expect(apply).toBeEnabled();
    await expect(apply).toHaveCSS('background-color', accent);
    await expect(apply).toHaveCSS('background-image', /linear-gradient/);
    await expect(probe).not.toHaveCSS('background-color', accent);
    await profile.tap();
    const device = modal.locator('#mihomo-hwid-device-hwid');
    await expect(device).toBeVisible();
    await expect(device).toHaveCSS('background-image', /linear-gradient/);
    await device.scrollIntoViewIfNeeded();
    await modal.screenshot({ path: testInfo.outputPath('hwid-phone-glass-profile.png'), animations: 'disabled' });
    await page.locator('#xk-liquid-glass-toggle').evaluate(toggle => toggle.click());
    await expect(url).toHaveCSS('background-image', 'none');
    await expect(device).toHaveCSS('background-image', 'none');
  });

  test('profile, preview and actions stay usable through checking, rotation and the keyboard', async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    let releaseProbe;
    let requests = 0;
    await page.route('**/api/mihomo/hwid/probe', async route => {
      requests++;
      await new Promise(resolve => { releaseProbe = resolve; });
      await route.fulfill({ json: { ok: true, profile: { suggested_name: 'Mobile' }, probe: { http_status: 200 } } });
    });
    await page.addInitScript(() => {
      localStorage.setItem('xkeen-theme', 'dark');
      localStorage.removeItem('xkeen.mihomo.hwid.diag.open.v3');
      localStorage.removeItem('xkeen.mihomo.hwid.preview.open.v1');
    });
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    await clickMihomoEditorAction(page, 'mihomo-hwid-sub-btn');
    const modal = page.locator('#mihomo-hwid-modal');
    const input = modal.locator('#mihomo-hwid-url');
    const profile = modal.locator('#mihomo-hwid-diag-toggle');
    const preview = modal.locator('#mihomo-hwid-preview-toggle');
    const probe = modal.locator('#mihomo-hwid-probe-btn');
    const insert = modal.locator('#mihomo-hwid-insert-btn');
    const apply = modal.locator('#mihomo-hwid-apply-restart-btn');
    await expect(profile).toHaveAttribute('aria-expanded', 'false');
    await expect(preview).toHaveAttribute('aria-expanded', 'false');
    await expect(preview).toBeHidden();
    const close = modal.locator('#mihomo-hwid-close-btn');
    await expect(close).toHaveCSS('width', '32px');
    await expect(close).toHaveCSS('height', '32px');
    await expect(apply).toHaveText('Сохранить+рестарт');
    await expect(input).not.toBeFocused();
    await expect(insert).toBeDisabled();
    await expect(apply).toBeDisabled();
    await settleAnimations(modal);
    await modal.screenshot({ path: testInfo.outputPath('hwid-phone-source.png') });

    await input.fill('https://subscription.example/mobile');
    await probe.tap();
    await expect(probe).toBeDisabled();
    await expect(preview).toBeHidden();
    await expect(modal).toHaveAttribute('aria-busy', 'true');
    await input.press('Control+Enter');
    expect(requests).toBe(1);
    releaseProbe();
    await expect(insert).toBeEnabled();
    await expect(apply).toBeEnabled();
    await expect(probe).toBeEnabled();
    await expect(preview).toBeVisible();
    await profile.tap();
    await expect(modal.locator('#mihomo-hwid-device-hwid')).toBeVisible();
    await preview.tap();
    await expect(modal.locator('#mihomo-hwid-preview-engine #mihomo-hwid-engine-select')).toBeVisible();
    await expect(modal.locator('.cm-editor')).toBeVisible();
    await settleAnimations(modal);
    const profileBody = modal.locator('#mihomo-hwid-diag-body');
    const motion = await profile.evaluate(button => {
      const body = document.getElementById(button.getAttribute('aria-controls'));
      button.click();
      return { moving: body.getAnimations().length > 0, inert: body.inert };
    });
    expect(motion).toEqual({ moving: true, inert: true });
    await expect(profileBody).toBeHidden();
    await profile.tap();
    await settleAnimations(modal);

    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => {
        document.documentElement.dataset.theme = theme;
        document.dispatchEvent(new CustomEvent('xkeen-theme-change', { detail: { theme } }));
      }, theme);
      for (const size of [{ width: 320, height: 580 }, { width: 393, height: 700 }, { width: 900, height: 360 }]) {
        await page.setViewportSize(size);
        await settleAnimations(modal);
        const layout = await modal.evaluate(modal => {
          const box = el => el.getBoundingClientRect().toJSON();
          const body = modal.querySelector('.modal-body');
          return { content: box(modal.querySelector('.modal-content')), overflow: body.scrollWidth - body.clientWidth,
            buttons: [...modal.querySelectorAll('.xk-hw-footer-actions > button')].map(box),
            preview: box(modal.querySelector('.cm-editor')), wrap: box(modal.querySelector('.xk-hw-preview-wrap')) };
        });
        expect(layout.overflow).toBeLessThanOrEqual(1);
        expect(layout.content.top).toBeCloseTo(6, 0);
        expect(layout.content.bottom).toBeCloseTo(size.height - 6, 0);
        expect(layout.preview.height).toBeGreaterThanOrEqual(layout.wrap.height - 2);
        for (const button of layout.buttons) {
          expect(button.height).toBeGreaterThanOrEqual(44);
          expect(button.left).toBeGreaterThanOrEqual(0);
          expect(button.right).toBeLessThanOrEqual(size.width);
          expect(button.bottom).toBeLessThanOrEqual(size.height);
        }
        expect(layout.buttons[0].width).toBeCloseTo(layout.buttons[1].width, 0);
        expect(layout.buttons[0].top).toBeCloseTo(layout.buttons[1].top, 0);
        expect(layout.buttons[2].width).toBeCloseTo(layout.buttons[3].width, 0);
        expect(layout.buttons[2].top).toBeCloseTo(layout.buttons[3].top, 0);
        if (size.width === 393) {
          await modal.locator('#mihomo-hwid-device-ua').scrollIntoViewIfNeeded();
          await modal.screenshot({ path: testInfo.outputPath(`hwid-phone-profile-${theme}.png`) });
          await modal.locator('.xk-hw-preview-wrap').scrollIntoViewIfNeeded();
          await modal.screenshot({ path: testInfo.outputPath(`hwid-phone-preview-${theme}.png`) });
        }
      }
    }
    await page.setViewportSize({ width: 393, height: 700 });
    await modal.locator('#mihomo-hwid-engine-select').selectOption('monaco');
    const monaco = modal.locator('#mihomo-hwid-preview-monaco .monaco-editor');
    await expect(monaco).toBeVisible();
    await expect.poll(() => monaco.evaluate(editor => editor.getBoundingClientRect().height)).toBeGreaterThan(180);
    await modal.locator('.xk-hw-preview-wrap').scrollIntoViewIfNeeded();
    await modal.screenshot({ path: testInfo.outputPath('hwid-phone-monaco.png') });
    await page.evaluate(() => {
      Object.defineProperty(visualViewport, 'height', { configurable: true, value: 380 });
      Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 20 });
      visualViewport.dispatchEvent(new Event('resize'));
    });
    await expect.poll(() => apply.evaluate(button => button.getBoundingClientRect().bottom)).toBeLessThanOrEqual(400);
    const frame = await modal.locator('.modal-content').boundingBox();
    expect(frame.y).toBeCloseTo(26, 0);
    expect(frame.y + frame.height).toBeCloseTo(394, 0);
    await input.fill('https://subscription.example/changed');
    await expect(preview).toBeHidden();
    await expect(insert).toBeDisabled();
    await expect(apply).toBeDisabled();
    await page.evaluate(() => {
      delete visualViewport.height;
      delete visualViewport.offsetTop;
      visualViewport.dispatchEvent(new Event('resize'));
    });
  });
});
