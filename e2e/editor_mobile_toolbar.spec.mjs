import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';
import { textContrast } from './color_contrast_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });

test('Liquid Glass keeps compact header buttons and a flat editor toolbar', async ({ page }, testInfo) => {
  test.setTimeout(60_000);
  await page.addInitScript(() => localStorage.setItem('xkeen.editor.engine', 'codemirror'));
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.goto('/');
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  for (const name of ['routing', 'mihomo']) {
    await selectPanelView(page, name);
    if (name === 'mihomo') await openMihomoConfig(page);
    const toolbar = page.locator(`#${name}-editor-toolbar`);
    const more = toolbar.locator('details > summary');
    await expect(more).toBeVisible();
    const save = toolbar.locator('.xk-save-btn-primary');
    const original = await save.evaluate(el => getComputedStyle(el).backgroundImage);
    await page.evaluate(() => document.documentElement.setAttribute('data-xk-liquid-glass', ''));
    const chrome = page.locator('.panel-header :is(.xk-header-sections-trigger, .xk-header-panel-trigger, .xk-notification-trigger)');
    for (const button of await chrome.all()) {
      await expect(button).toHaveCSS('width', '28px');
      await expect(button).toHaveCSS('height', '28px');
      await expect(button).toHaveCSS('border-radius', '8px');
    }
    for (const strip of [toolbar, toolbar.locator('..')]) {
      await expect(strip).toHaveCSS('background-image', 'none');
      await expect(strip).toHaveCSS('border-top-width', '0px');
      await expect(strip).toHaveCSS('box-shadow', 'none');
    }
    await expect(save).toHaveCSS('background-image', /linear-gradient/);
    await expect(more).toHaveCSS('background-image', /linear-gradient/);
    if (name === 'routing') {
      await expect(toolbar.locator('#routing-fragment-select')).toHaveCSS('background-image', /url\(.*linear-gradient/);
    }
    await page.screenshot({ path: testInfo.outputPath(`liquid-glass-${name}-editor.png`) });
    await more.click();
    const menu = toolbar.locator('.dt-log-menu-panel');
    await expect(menu.locator('.xkeen-cm-tool:visible').first()).toHaveCSS('background-image', /linear-gradient/);
    await expect(menu.locator('.terminal-menu-section:visible').first()).toHaveCSS('background-image', /linear-gradient/);
    const fullscreen = toolbar.locator('.xk-editor-fullscreen-btn');
    if (name === 'mihomo') {
      await menu.locator('[data-xk-menu-close]').tap();
      await fullscreen.tap();
      await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
      await more.tap();
    }
    await menu.locator('[data-command="findPersistent"]:visible').tap();
    const searchPanel = page.locator('.cm-search:visible');
    const query = searchPanel.locator('input[name="search"]');
    const close = searchPanel.locator('button[name="close"]');
    await expect(query).toBeFocused();
    await expect(searchPanel).toHaveCSS('display', 'grid');
    await expect(searchPanel).toHaveCSS('background-image', /linear-gradient/);
    await page.setViewportSize({ width: 320, height: 580 });
    if (name === 'mihomo') {
      await page.evaluate(() => {
        Object.defineProperty(visualViewport, 'height', { configurable: true, value: 310 });
        visualViewport.dispatchEvent(new Event('resize'));
      });
    }
    const [queryBox, closeBox] = await Promise.all([query.boundingBox(), close.boundingBox()]);
    expect(closeBox).toMatchObject({ width: 36, height: 36 });
    expect(closeBox.y).toBeCloseTo(queryBox.y, 0);
    if (name === 'mihomo') expect(closeBox.y + closeBox.height).toBeLessThan(310);
    const rows = await searchPanel.evaluate(el => {
      const positions = selector => [...el.querySelectorAll(selector)].map(child => child.getBoundingClientRect().top);
      return {
        actions: new Set(positions('button:is([name="next"], [name="prev"], [name="select"])')).size,
        options: new Set(positions('label')).size,
        fits: el.scrollWidth <= el.clientWidth + 1,
      };
    });
    expect(rows).toEqual({ actions: 1, options: 1, fits: true });
    await query.fill('proxy');
    await page.screenshot({ path: testInfo.outputPath(`liquid-glass-${name}-search.png`) });
    await close.tap();
    await expect(searchPanel).toBeHidden();
    if (name === 'mihomo') {
      await page.evaluate(() => {
        delete visualViewport.height;
        visualViewport.dispatchEvent(new Event('resize'));
      });
      await fullscreen.tap();
      await expect(toolbar).not.toHaveClass(/is-editor-fullscreen/);
    }
    await page.setViewportSize({ width: 393, height: 850 });
    await page.evaluate(() => document.documentElement.removeAttribute('data-xk-liquid-glass'));
    await expect(save).toHaveCSS('background-image', original);
  }
});

test('light mobile editor action labels have readable contrast in both editors', async ({ page }, testInfo) => {
  test.setTimeout(60_000);
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-theme', 'light');
    localStorage.setItem('xkeen.editor.engine', 'codemirror');
  });
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.goto('/');
  for (const name of ['routing', 'mihomo']) {
    await selectPanelView(page, name);
    if (name === 'mihomo') await openMihomoConfig(page);
    const toolbar = page.locator(`#${name}-editor-toolbar`);
    await expect(toolbar).toHaveClass(/xk-editor-toolbar-mobile/);
    await toolbar.locator('details > summary').click();
    const menu = toolbar.locator('.dt-log-menu-panel');
    await expect(menu.locator('.xkeen-cm-tool:visible').first()).toBeVisible();
    await settleAnimations(menu);
    const buttons = await menu.locator('.xkeen-cm-tool:visible:not(:disabled):not(.is-disabled)').all();
    expect(buttons.length).toBeGreaterThanOrEqual(3);
    for (const button of buttons) {
      const colors = await textContrast(button, '::after');
      expect(colors.contrast, JSON.stringify(colors)).toBeGreaterThanOrEqual(4.5);
    }
    await page.screenshot({ path: testInfo.outputPath(`${name}-light-actions.png`), animations: 'allow', timeout: 10_000 });
    await menu.locator('[data-xk-menu-close]').click();
  }
});

test('compact Xray file picker keeps full option names and protects an unsaved draft', async ({ page }) => {
  const names = ['05_routing.json', '05_routing.long-subscription-name.json', '05_routing.alternative.json'];
  await page.route('**/api/routing/fragments', r => r.fulfill({ json: { ok: true, current: names[0], items: names.map(name => ({ name })) } }));
  const reply = r => r.fulfill({ contentType: 'text/plain', body: `// ${new URL(r.request().url()).searchParams.get('file') || names[0]}\n{"routing":{"rules":[]}}` });
  await page.route('**/api/routing', reply);
  await page.route('**/api/routing?*', reply);
  await page.goto('/');
  await selectPanelView(page, 'routing');
  const toolbar = page.locator('#routing-editor-toolbar');
  const files = toolbar.locator('#routing-fragment-select');
  const value = files.locator('selectedcontent');
  await expect(files.locator('option')).toHaveCount(3);
  await files.selectOption(names[1]);
  await expect.poll(() => page.evaluate(() => window.XKeen.features.routingShell.getEditorText())).toContain(names[1]);
  await expect(value).toContainText(names[1]);
  expect(await value.evaluate(el => el.scrollWidth > el.clientWidth)).toBe(true);
  await toolbar.locator('details > summary').click();
  await Promise.all([page.waitForResponse('**/api/routing/fragments'), page.locator('#routing-fragment-refresh-btn').click()]);
  await expect(value).toContainText(names[1]);
  const draft = `// unsaved draft\n${await page.evaluate(() => window.XKeen.features.routingShell.getEditorText())}`;
  await page.evaluate(text => window.XKeen.features.routing.replaceEditorText(text, { markDirty: true }), draft);
  await files.selectOption(names[2]);
  const confirm = page.locator('#confirm-modal');
  await expect(confirm).toBeVisible();
  await confirm.locator('#confirm-modal-cancel-btn').click();
  await expect(files).toHaveValue(names[1]);
  await expect(value).toContainText(names[1]);
  expect(await page.evaluate(() => window.XKeen.features.routingShell.getEditorText())).toBe(draft);
});

for (const view of ['routing', 'mihomo']) {
  test(`${view} editor keeps compact quick actions on one row in both engines`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
    await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
    await page.route('**/api/mihomo/validate_raw', r => r.fulfill({ json: { ok: true, message: 'Конфигурация корректна' } }));
    await page.goto('/');
    await selectPanelView(page, view);
    if (view === 'mihomo') await openMihomoConfig(page);
    const toolbar = page.locator(`#${view}-editor-toolbar`);
    const more = toolbar.locator('details > summary');
    const menu = toolbar.locator('.dt-log-menu-panel');
    const engine = page.locator(`#${view}-editor-engine-select`);
    const fullscreen = toolbar.locator('.xk-editor-fullscreen-btn');
    await expect(toolbar).toHaveClass(/xk-editor-toolbar-mobile/);
    for (const nextEngine of ['codemirror', 'monaco']) {
      await more.click();
      await expect(engine).toBeVisible();
      await engine.selectOption(nextEngine);
      await expect(toolbar.locator('details')).not.toHaveAttribute('open');
      await expect(page.locator(`#${view}-body ${nextEngine === 'monaco' ? '.monaco-editor' : '.cm-editor'}`)).toBeVisible();
      for (const theme of ['light', 'dark']) {
        await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
        for (const viewport of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
          await page.setViewportSize(viewport);
          await settleAnimations(toolbar.locator('.xk-save-btn-primary'));
          const layout = await toolbar.evaluate(element => {
            const controls = [...element.querySelectorAll(':scope > button, :scope > select, :scope > details > summary')].filter(button => button.getBoundingClientRect().width);
            return {
              height: element.getBoundingClientRect().height,
              controls: controls.map(button => ({ height: button.getBoundingClientRect().height, top: Math.round(button.getBoundingClientRect().top), name: button.getAttribute('aria-label') })),
              overflow: element.scrollWidth > element.clientWidth + 1,
            };
          });
          expect(layout.height).toBe(32);
          const nodesInToolbar = view === 'mihomo' && viewport.width > 350;
          expect(layout.controls).toHaveLength(view === 'mihomo' ? 7 + Number(nodesInToolbar) : 6);
          expect(new Set(layout.controls.map(control => control.top)).size).toBe(1);
          expect(layout.controls.every(control => control.height === 32 && control.name)).toBe(true);
          expect(layout.overflow).toBe(false);
          expect((await toolbar.locator('.xk-save-btn-primary').boundingBox()).width).toBe(32);
          if (view === 'routing') {
            await expect(toolbar.locator('#routing-fragment-select')).toBeVisible();
            await expect(toolbar.locator('selectedcontent')).toContainText('05_');
            await expect(toolbar.locator('#routing-save-btn + #routing-reset-btn + #routing-dns-over-vless-toolbar-btn')).toBeVisible();
          } else {
            if (nodesInToolbar) await expect(toolbar.getByRole('button', { name: 'Узлы', exact: true })).toBeVisible();
            for (const id of ['mihomo-profile-menu-btn', 'mihomo-validate-btn']) await expect(toolbar.locator(`#${id}`)).toBeVisible();
            const restart = toolbar.locator('#mihomo-save-btn + #mihomo-save-restart-btn');
            await expect(restart).toHaveAccessibleName('Сохранить и перезапустить Mihomo');
            expect(await restart.boundingBox()).toMatchObject({ width: 32, height: 32 });
          }
          await more.click();
          await settleAnimations(menu);
          const headingStyle = await menu.evaluate(element => {
            const heading = element.querySelector('.xk-header-popover-heading');
            const close = heading.querySelector('[data-xk-menu-close]');
            const box = element.getBoundingClientRect(), head = heading.getBoundingClientRect(), button = close.getBoundingClientRect();
            const select = heading.querySelector('.xk-editor-engine-select');
            const picker = select.getBoundingClientRect();
            const label = getComputedStyle(select);
            const reference = getComputedStyle(document.getElementById('json-editor-engine-select'));
            return { surface: getComputedStyle(element).backgroundColor, heading: getComputedStyle(heading).backgroundColor,
              inset: head.left - box.left, closeWidth: button.width, closeHeight: button.height,
              pickerBesideClose: picker.right <= button.left && Math.abs(picker.top - button.top) <= 1,
              pickerAlignment: label.alignItems, pickerUsesFlex: label.display.endsWith('flex'),
              pickerMatchesModal: label.fontSize === reference.fontSize && label.lineHeight === reference.lineHeight };
          });
          expect(headingStyle.heading).toBe(headingStyle.surface);
          expect(headingStyle.inset).toBeLessThanOrEqual(1);
          expect(headingStyle.closeWidth).toBeCloseTo(32, 0);
          expect(headingStyle.closeHeight).toBeCloseTo(32, 0);
          expect(headingStyle.pickerBesideClose).toBe(true);
          expect(headingStyle.pickerUsesFlex).toBe(true);
          expect(headingStyle.pickerAlignment).toBe('center');
          expect(headingStyle.pickerMatchesModal).toBe(true);
          const bounds = await menu.boundingBox();
          expect(bounds.x).toBeGreaterThanOrEqual(0);
          expect(bounds.x + bounds.width).toBeLessThanOrEqual(viewport.width + 1);
          expect(bounds.y).toBeGreaterThanOrEqual(0);
          expect(bounds.y + bounds.height).toBeLessThanOrEqual(viewport.height + 1);
          expect(await menu.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
          await expect(engine).toBeVisible();
          if (view === 'mihomo') {
            await expect(menu.locator('#mihomo-save-restart-btn')).toHaveCount(0);
            const [catalog, picker] = await Promise.all([
              menu.getByRole('button', { name: 'Каталог шаблонов' }).boundingBox(),
              menu.getByRole('combobox', { name: 'Выберите шаблон' }).boundingBox(),
            ]);
            expect(catalog.y).toBeCloseTo(picker.y, 0);
            expect(catalog.width).toBeCloseTo(picker.width, 0);
            expect(catalog.height).toBeCloseTo(picker.height, 0);
          }
          await expect(page.locator('[data-action-id="compare"]:visible')).toHaveCount(0);
          if (nextEngine === 'codemirror') {
            const find = menu.locator('[data-command="findPersistent"]:visible');
            const label = await find.evaluate(el => {
              const style = getComputedStyle(el, '::after');
              return { text: style.content, display: style.display, lineHeight: parseFloat(style.lineHeight), zIndex: style.zIndex };
            });
            expect(label.text).toContain('Поиск');
            expect(label.display).not.toBe('none');
            expect(label.lineHeight).toBeGreaterThan(0);
            expect(label.zIndex).toBe('auto');
            const actionWidth = (await find.boundingBox()).width;
            expect(actionWidth).toBeGreaterThan(bounds.width * 0.4);
            expect(actionWidth).toBeLessThan(bounds.width * 0.55);
            const comment = await menu.locator('[data-action-id="comment"]:visible').boundingBox();
            const servers = await menu.locator('[data-provider-check-core]').boundingBox();
            expect(servers.y).toBeCloseTo(comment.y, 0);
            expect(servers.x).toBeGreaterThan(comment.x + comment.width);
          }
          if (viewport.height <= 580) {
            const headerAfterScroll = await menu.evaluate(element => {
              const heading = element.querySelector('.xk-header-popover-heading');
              element.scrollTop = element.scrollHeight;
              const box = heading.getBoundingClientRect();
              const top = element.getBoundingClientRect().top + element.clientTop;
              const aboveContent = [0.1, 0.5, 0.9].every(fraction =>
                [top + 2, top + box.height / 2, box.bottom - 2].every(y =>
                  heading.contains(document.elementFromPoint(box.left + box.width * fraction, y))));
              return { scrolled: element.scrollTop > 0, coversTop: Math.abs(box.top - top) <= 1, aboveContent };
            });
            expect(headerAfterScroll).toEqual({ scrolled: true, coversTop: true, aboveContent: true });
          }
          await page.keyboard.press('Escape');
          await expect(toolbar.locator('details')).not.toHaveAttribute('open');
          await expect(more).toBeFocused();
        }
        await page.setViewportSize({ width: 393, height: 850 });
        await toolbar.screenshot({ path: testInfo.outputPath(`${view}-${nextEngine}-${theme}-toolbar.png`) });
      }
      await fullscreen.click();
      await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
      if (view === 'routing') {
        const files = toolbar.locator('#routing-fragment-select');
        await files.click();
        expect(await files.evaluate(el => el.matches(':open'))).toBe(true);
        await page.keyboard.press('Escape');
        await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
      }
      await expect(fullscreen).toHaveAttribute('aria-label', 'Выйти из полного экрана');
      const canvas = page.locator(nextEngine === 'monaco' ? `#${view}-editor-monaco.is-fullscreen` : `.CodeMirror-fullscreen[data-xkeen-diff-scope="${view}"]`);
      const rowBounds = await toolbar.boundingBox();
      expect((await canvas.boundingBox()).y).toBeGreaterThanOrEqual(rowBounds.y + rowBounds.height);
      await more.click();
      await expect(menu).toBeVisible();
      await expect(page.locator('[data-action-id="compare"]:visible')).toHaveCount(0);
      await more.click();
      await toolbar.locator(view === 'routing' ? '#routing-dns-over-vless-toolbar-btn' : '#mihomo-dns-btn').click();
      const dns = page.locator(view === 'routing' ? '#routing-dns-over-vless-modal' : '#mihomo-dns-modal');
      await expect(dns).toBeVisible();
      await dns.locator('.modal-close').click({ timeout: 5000 });
      await expect(dns).toBeHidden();
      await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
      await settleAnimations(fullscreen);
      if (view === 'routing') {
        const baseline = await page.evaluate(() => window.XKeen.features.routingShell.getEditorText());
        await page.evaluate(text => window.XKeen.features.routing.replaceEditorText(`// unsaved quick action\n${text}`, { markDirty: true }), baseline);
        const reset = toolbar.locator('#routing-reset-btn');
        await expect(reset).toBeEnabled();
        await reset.click();
        const confirm = page.locator('#confirm-modal');
        await expect(confirm).toBeVisible();
        await confirm.getByRole('button', { name: 'Откатить', exact: true }).click();
        await expect(confirm).toBeHidden();
        await expect.poll(() => page.evaluate(() => window.XKeen.features.routingShell.getEditorText())).toBe(baseline);
        await expect(reset).toBeDisabled();
      } else {
        for (const [id, modalId] of [['mihomo-profile-menu-btn', 'mihomo-profile-wizard'], ['mihomo-validate-btn', 'mihomo-validation-modal']]) {
          if (id === 'mihomo-validate-btn') await page.evaluate(() => window.XKeen.features.mihomoPanel.setEditorText('mode: rule\nproxies: []\nproxy-groups: []\nrules: []\n'));
          await toolbar.locator(`#${id}`).click();
          const modal = page.locator(`#${modalId}`);
          await expect(modal).toBeVisible();
          await modal.locator('.modal-close').first().click();
          await expect(modal).toBeHidden();
          await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
        }
      }
      await page.screenshot({ path: testInfo.outputPath(`${view}-${nextEngine}-fullscreen.png`) });
      await fullscreen.click();
      await expect(toolbar).not.toHaveClass(/is-editor-fullscreen/);
      await expect(page.locator(`#${view}-body`)).toContainText('Сохранить');
    }
    await more.click();
    await engine.selectOption('codemirror');
    await more.click();
    await expect(menu.locator('[data-command="findPersistent"]:visible')).toBeVisible();
    await menu.locator('[data-command="findPersistent"]:visible').click();
    await expect(page.locator(`#${view}-body .cm-search`)).toBeVisible();
    await page.keyboard.press('Escape');
    await more.click();
    await settleAnimations(menu);
    await menu.evaluate(el => el.scrollTop = 0);
    await menu.screenshot({ path: testInfo.outputPath(`${view}-more-menu.png`) });
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(toolbar).not.toHaveClass(/xk-editor-toolbar-mobile/);
    await expect(fullscreen).toBeHidden();
    await expect(engine).toBeVisible();
    await expect(page.locator(`#${view}-toolbar-host .xkeen-cm-toolbar:visible`)).toHaveCount(1);
    await expect(page.locator(`#${view}-toolbar-host [data-action-id="compare"]:visible`)).toHaveCount(1);
    await expect(toolbar.locator('.xk-editor-tools-section')).toBeHidden();
    if (view === 'routing') {
      await expect(page.locator('#routing-body .xk-routing-fileblock #routing-fragment-select')).toBeVisible();
      const reset = toolbar.locator('#routing-save-btn + #routing-reset-btn:has(+ #routing-dns-over-vless-toolbar-btn)');
      await expect(reset).toBeVisible();
      await expect(reset).toHaveAccessibleName('Откатить изменения');
      const { width, height } = await toolbar.locator('#routing-save-btn').boundingBox();
      expect(await reset.boundingBox()).toMatchObject({ width, height });
    } else {
      for (const id of ['mihomo-profile-menu-btn', 'mihomo-import-node-btn', 'mihomo-hwid-sub-btn', 'mihomo-validate-btn']) await expect(menu.locator(`#${id}`)).toHaveCount(1);
    }
  });
}
