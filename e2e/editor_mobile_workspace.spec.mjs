import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });

async function setVisualViewport(page, height, top = 0) {
  await page.evaluate(({ height, top }) => {
    Object.defineProperty(visualViewport, 'height', { configurable: true, value: height });
    Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: top });
    visualViewport.dispatchEvent(new Event('resize'));
    visualViewport.dispatchEvent(new Event('scroll'));
  }, { height, top });
}

for (const scope of ['routing', 'mihomo']) {
  for (const engine of ['codemirror', 'monaco']) {
    test(`${scope} ${engine} mobile workspace keeps the draft, cursor and feedback above the keyboard`, async ({ page }, testInfo) => {
      await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
      await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
      await page.goto('/');
      await selectPanelView(page, scope);
      if (scope === 'mihomo') await openMihomoConfig(page);
      const toolbar = page.locator(`#${scope}-editor-toolbar`);
      const more = toolbar.locator('details > summary');
      await expect(toolbar).toHaveClass(/xk-editor-toolbar-mobile/);
      await expect(page.locator(`#${scope}-body .cm-editor`)).toBeVisible();
      await more.click();
      await page.locator(`#${scope}-editor-engine-select`).selectOption(engine);
      const canvas = page.locator(engine === 'codemirror'
        ? `.xkeen-cm6-host[data-xkeen-diff-scope="${scope}"]`
        : `#${scope}-editor-monaco`);
      const input = canvas.locator(engine === 'codemirror' ? '.cm-content' : 'textarea.inputarea');
      await expect(canvas).toBeVisible();
      const draft = `${scope === 'routing' ? '// ' : '# '}Мобильный черновик — ` + 'long-domain.example.'.repeat(18);
      await input.focus();
      await page.keyboard.press('Control+End');
      await page.keyboard.insertText(`\n${draft}`);
      const readText = () => page.evaluate(scope => scope === 'routing'
        ? window.XKeen.features.routingShell.getEditorText()
        : window.XKeen.features.mihomoPanel.getEditorText(), scope);
      await expect.poll(readText).toContain(draft);
      const text = await readText();
      await page.keyboard.press('Control+z');
      await expect.poll(readText).not.toContain(draft);
      await page.keyboard.press('Control+y');
      await expect.poll(readText).toBe(text);

      const status = page.locator(`#${scope}-status`);
      const meta = page.locator(`#${scope}-editor-meta`);
      const normalHeight = (await canvas.boundingBox()).height;
      await setVisualViewport(page, 410, 12);
      const checkGap = () => expect.poll(() => status.evaluate(el =>
        Math.round(visualViewport.offsetTop + visualViewport.height - el.getBoundingClientRect().bottom))).toBe(6);
      await checkGap();
      expect((await meta.boundingBox()).height).toBeLessThanOrEqual(24);
      const compact = await canvas.boundingBox();
      expect(422 - compact.y - compact.height).toBeLessThanOrEqual(50);
      await page.screenshot({ path: testInfo.outputPath(`${scope}-${engine}-inline-keyboard.png`),
        clip: { x: 0, y: 12, width: 393, height: 410 } });

      // A wrapped diagnostic must still fit, and the canvas should reclaim its space afterwards.
      const feedback = scope === 'routing' ? page.locator('#routing-error') : status;
      const original = await feedback.textContent();
      await feedback.evaluate(el => { el.textContent = 'Ошибка проверки конфигурации. '.repeat(4); });
      await expect.poll(async () => (await canvas.boundingBox()).height).toBeLessThan(compact.height);
      await checkGap();
      await feedback.evaluate((el, text) => { el.textContent = text; }, original);

      await page.evaluate(() => {
        window.XKeen.ui.applyTheme('dark');
        document.documentElement.setAttribute('data-xk-liquid-glass', '');
      });
      for (const [width, height, visible, top] of [[320, 680, 350, 0], [850, 393, 255, 60]]) {
        await page.setViewportSize({ width, height });
        await setVisualViewport(page, visible, top);
        await checkGap();
        expect(await meta.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
        await page.screenshot({ path: testInfo.outputPath(`${scope}-${engine}-glass-${width}.png`),
          clip: { x: 0, y: top, width, height: visible } });
      }
      await page.evaluate(() => document.documentElement.removeAttribute('data-xk-liquid-glass'));
      await page.setViewportSize({ width: 393, height: 850 });
      await page.evaluate(() => window.scrollTo({ top: 0, behavior: 'instant' }));
      await setVisualViewport(page, 850);
      await expect.poll(async () => (await canvas.boundingBox()).height).toBeCloseTo(normalHeight, 0);

      if (engine === 'codemirror') {
        expect(await canvas.locator('.cm-editor').evaluate(el => parseFloat(getComputedStyle(el).fontSize))).toBeLessThan(16);
        await expect(page.locator('.cm-tooltip-autocomplete')).toBeHidden();
        expect((await canvas.locator('.cm-gutters').boundingBox()).width).toBeLessThan(65);
      }
      await input.press('Control+Space');
      await expect(page.locator('.cm-tooltip-autocomplete, .suggest-widget.visible')).toBeHidden();
      await toolbar.locator('.xk-editor-fullscreen-btn').click();
      await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
      const footer = page.locator('body > .xk-editor-mobile-status');
      await expect(footer.locator(`#${scope}-status`)).toBeVisible();
      await expect(footer.locator(`#${scope}-editor-meta`)).toBeVisible();
      if (engine === 'monaco') {
        await input.dispatchEvent('contextmenu');
        await expect(page.locator('.xk-routing-monaco-menu')).toBeHidden();
        await expect(page.locator('.monaco-menu')).toBeHidden();
      }
      await expect.poll(() => canvas.evaluate(el => {
        if (el.classList.contains('xk-monaco-editor')) {
          const editor = monaco.editor.getEditors().find(editor => el.contains(editor.getDomNode()));
          return editor.getScrollWidth() <= editor.getLayoutInfo().contentWidth + 1;
        }
        const scroller = el.querySelector('.cm-scroller');
        return scroller.scrollWidth <= scroller.clientWidth + 1;
      })).toBe(true);

      for (const theme of ['dark', 'light']) {
        await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
        await input.focus();
        await page.keyboard.press('Control+End');
        await setVisualViewport(page, 390, 20);
        await expect.poll(async () => {
          const [bar, editor, status] = await Promise.all([toolbar.boundingBox(), canvas.boundingBox(), footer.boundingBox()]);
          return bar.y >= 20 && editor.y >= bar.y + bar.height
            && editor.height >= 200 && editor.y + editor.height <= status.y + 1
            && status.y + status.height <= 410 + 1;
        }).toBe(true);
        await expect.poll(() => canvas.evaluate(el => {
          const cursor = el.querySelector('.cm-cursor, .cursors-layer .cursor');
          const bounds = el.getBoundingClientRect();
          const caret = cursor?.getBoundingClientRect();
          return !!caret && caret.top >= bounds.top - 1 && caret.bottom <= bounds.bottom + 1;
        })).toBe(true);
        await more.click();
        const menu = toolbar.locator('.dt-log-menu-panel');
        await settleAnimations(menu);
        const menuBounds = await menu.boundingBox();
        const footerBounds = await footer.boundingBox();
        expect(menuBounds.y).toBeGreaterThanOrEqual(20);
        expect(menuBounds.y + menuBounds.height).toBeLessThanOrEqual(footerBounds.y);
        const lastAction = menu.locator('.terminal-menu-section > button:visible').last();
        await lastAction.scrollIntoViewIfNeeded();
        await expect(lastAction).toBeInViewport({ ratio: 1 });
        await lastAction.click({ trial: true });
        await more.click();
        expect(await readText()).toBe(text);
        await page.screenshot({ path: testInfo.outputPath(`${scope}-${engine}-${theme}-keyboard.png`) });
      }
      await page.evaluate(() => {
        delete visualViewport.height;
        delete visualViewport.offsetTop;
        visualViewport.dispatchEvent(new Event('resize'));
      });
      await toolbar.locator('.xk-editor-fullscreen-btn').click();
      await expect(footer).toHaveCount(0);
      await expect(page.locator(`#${scope}-body #${scope}-editor-meta`)).toBeVisible();
      expect(await readText()).toBe(text);
      await page.screenshot({ path: testInfo.outputPath(`${scope}-${engine}-workspace.png`) });
      await page.setViewportSize({ width: 1440, height: 960 });
      await expect(toolbar).not.toHaveClass(/xk-editor-toolbar-mobile/);
      expect(await readText()).toBe(text);
      const otherEngine = engine === 'codemirror' ? 'monaco' : 'codemirror';
      await page.locator(`#${scope}-editor-engine-select`).selectOption(otherEngine);
      await expect(page.locator(`#${scope}-body ${otherEngine === 'monaco' ? '.monaco-editor' : '.cm-editor'}`)).toBeVisible();
      expect(await readText()).toBe(text);
    });
  }
}
