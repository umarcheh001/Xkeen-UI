import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });

for (const view of ['routing', 'mihomo']) {
  test(`${view} editor keeps one action row and all other commands in More in both engines`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
    await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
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
            const controls = [...element.querySelectorAll(':scope > button, :scope > details > summary')].filter(button => button.getBoundingClientRect().width);
            return {
              height: element.getBoundingClientRect().height,
              controls: controls.map(button => ({ height: button.getBoundingClientRect().height, top: Math.round(button.getBoundingClientRect().top), name: button.getAttribute('aria-label') })),
              overflow: element.scrollWidth > element.clientWidth + 1,
            };
          });
          expect(layout.height).toBe(36);
          expect(layout.controls).toHaveLength(4);
          expect(new Set(layout.controls.map(control => control.top)).size).toBe(1);
          expect(layout.controls.every(control => control.height === 36 && control.name)).toBe(true);
          expect(layout.overflow).toBe(false);
          await more.click();
          await settleAnimations(menu);
          const bounds = await menu.boundingBox();
          expect(bounds.x).toBeGreaterThanOrEqual(0);
          expect(bounds.x + bounds.width).toBeLessThanOrEqual(viewport.width + 1);
          expect(bounds.y).toBeGreaterThanOrEqual(0);
          expect(bounds.y + bounds.height).toBeLessThanOrEqual(viewport.height + 1);
          expect(await menu.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
          await expect(engine).toBeVisible();
          await expect(page.locator(view === 'routing' ? '#routing-reset-btn' : '#mihomo-save-restart-btn')).toBeVisible();
          const compare = menu.locator('[data-action-id="compare"]:visible');
          await expect(compare).toHaveCount(1);
          const label = await compare.evaluate(el => {
            const style = getComputedStyle(el, '::after');
            return { text: style.content, display: style.display, lineHeight: parseFloat(style.lineHeight) };
          });
          expect(label.text).toContain('Сравнить');
          expect(label.display).not.toBe('none');
          expect(label.lineHeight).toBeGreaterThan(0);
          expect((await engine.boundingBox()).width).toBeGreaterThan(bounds.width - 50);
          expect((await compare.boundingBox()).width).toBeGreaterThan(bounds.width - 50);
          await page.keyboard.press('Escape');
          await expect(toolbar.locator('details')).not.toHaveAttribute('open');
          await expect(more).toBeFocused();
        }
        await page.setViewportSize({ width: 393, height: 850 });
        await toolbar.screenshot({ path: testInfo.outputPath(`${view}-${nextEngine}-${theme}-toolbar.png`) });
      }
      await fullscreen.click();
      await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
      await expect(fullscreen).toHaveAttribute('aria-label', 'Выйти из полного экрана');
      const canvas = page.locator(nextEngine === 'monaco' ? `#${view}-editor-monaco.is-fullscreen` : `.CodeMirror-fullscreen[data-xkeen-diff-scope="${view}"]`);
      const rowBounds = await toolbar.boundingBox();
      expect((await canvas.boundingBox()).y).toBeGreaterThanOrEqual(rowBounds.y + rowBounds.height);
      await more.click();
      await expect(menu).toBeVisible();
      await expect(menu.locator('[data-action-id="compare"]:visible')).toHaveCount(1);
      await more.click();
      await toolbar.locator(view === 'routing' ? '#routing-dns-over-vless-toolbar-btn' : '#mihomo-dns-btn').click();
      const dns = page.locator(view === 'routing' ? '#routing-dns-over-vless-modal' : '#mihomo-dns-modal');
      await expect(dns).toBeVisible();
      await dns.locator('.modal-close').click({ timeout: 5000 });
      await expect(dns).toBeHidden();
      await expect(toolbar).toHaveClass(/is-editor-fullscreen/);
      await settleAnimations(fullscreen);
      await page.screenshot({ path: testInfo.outputPath(`${view}-${nextEngine}-fullscreen.png`) });
      await fullscreen.click();
      await expect(toolbar).not.toHaveClass(/is-editor-fullscreen/);
      await expect(page.locator(`#${view}-body`)).toContainText('Сохранить');
    }
    await more.click();
    await menu.locator('[data-action-id="compare"]:visible').click();
    await expect(toolbar.locator('details')).not.toHaveAttribute('open');
    await expect(page.locator('#xkeen-diff-modal')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(page.locator('#xkeen-diff-modal')).toBeHidden();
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
    await expect(toolbar.locator('.xk-editor-tools-section')).toBeHidden();
  });
}
