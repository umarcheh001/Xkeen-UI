import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { STATUS } from './dns_over_vless_fixtures.mjs';

test.use({ ...devices['Pixel 7'], deviceScaleFactor: 1 });

test('keeps footer actions aligned in portrait and landscape', async ({ page }, testInfo) => {
  let status = { ...STATUS, enabled: true, can_enable: false, can_disable: true, dns_override: true };
  await page.route('**/api/routing/dns-over-vless', route => route.fulfill({ json: status }));
  await page.goto('/');
  await selectPanelView(page, 'routing');
  const opener = page.locator('#routing-dns-over-vless-toolbar-btn');
  const modal = page.locator('#routing-dns-over-vless-modal');
  const footer = modal.locator('.routing-dns-over-vless-actions');
  await expect(page.locator('#routing-editor-toolbar')).toHaveAttribute('data-menu-wired', '1');

  for (const state of [
    { name: 'enabled', apply: 'Отключить и восстановить' },
    { name: 'ready', apply: 'Включить безопасно' },
    { name: 'edited', apply: 'Проверить снова' },
  ]) {
    await page.setViewportSize({ width: 393, height: 820 });
    if (state.name === 'ready') status = STATUS;
    if (state.name === 'edited') status = {
      ...STATUS, tampered: true, partial: true, can_enable: false, can_discard_edits: true,
    };
    await opener.tap();
    await expect(modal.locator('#routing-dns-over-vless-apply')).toHaveText(state.apply);
    for (const viewport of [{ width: 320, height: 620 }, { width: 393, height: 820 }, { width: 844, height: 390 }]) {
      await page.setViewportSize(viewport);
      await settleAnimations(modal);
      const buttons = footer.locator('button:visible');
      await expect(buttons).toHaveCount(state.name === 'edited' ? 3 : 2);
      const [left, right, full] = await Promise.all((await buttons.all()).map(button => button.boundingBox()));
      expect(left.y).toBeCloseTo(right.y, 0);
      expect(left.width).toBeCloseTo(right.width, 0);
      expect(left.height).toBeCloseTo(right.height, 0);
      expect(right.x - left.x - left.width).toBeCloseTo(8, 0);
      if (full) {
        expect(full.y - left.y - left.height).toBeCloseTo(8, 0);
        expect(full.width).toBeCloseTo(left.width + right.width + 8, 0);
      }
      for (const button of full ? [left, right, full] : [left, right]) {
        expect(button.height).toBeGreaterThanOrEqual(43.9);
        expect(button.y + button.height).toBeLessThanOrEqual(viewport.height);
      }
      expect(await footer.evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
      if (state.name === 'enabled' && viewport.width === 393) {
        await footer.screenshot({ path: testInfo.outputPath('dns-over-vless-mobile-actions.png') });
      }
    }
    await modal.getByRole('button', { name: 'Закрыть', exact: true }).tap();
    await expect(modal).toBeHidden();
  }
});
