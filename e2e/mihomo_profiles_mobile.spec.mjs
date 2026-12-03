import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1, locale: 'ru-RU' });

test('profiles and backups fit phones with long names and keep their actions reachable', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  const longName = 'very-long-profile-name-without-spaces-for-home-network.yaml';
  const profiles = [{ name: 'default.yaml', is_active: true }, { name: longName, is_active: false }];
  const backups = ['default.yaml', longName].map((profile, index) => ({
    profile, filename: `${profile}.20261202-21402${index}.bak`, created_at: `2026-12-02T21:40:2${index}`,
  }));
  let empty = false;
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.route('**/api/mihomo/profiles', r => r.fulfill({ json: empty ? [] : profiles }));
  await page.route('**/api/mihomo/backups?*', r => r.fulfill({ json: empty ? [] : backups.filter(b => b.profile === 'default.yaml') }));
  await page.route('**/api/mihomo/backups', r => r.fulfill({ json: empty ? [] : backups }));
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

  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => { window.XKeen.ui.applyTheme(theme); }, theme);
    for (const viewport of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(viewport);
      await settleAnimations(panel);
      const layout = await panel.evaluate(element => {
        const bounds = element.getBoundingClientRect();
        const rows = [...element.querySelectorAll('tr[data-name], tr[data-filename]')];
        const buttons = [...element.querySelectorAll('button')];
        return {
          overflow: element.scrollWidth > element.clientWidth + 1,
          rowOverflow: rows.some(row => row.scrollWidth > row.clientWidth + 1),
          buttons: buttons.map(button => {
            const rect = button.getBoundingClientRect();
            return { width: rect.width, height: rect.height, fits: rect.left >= bounds.left && rect.right <= bounds.right + 1 };
          }),
          nestedScroll: [...element.querySelectorAll('.xk-mihomo-vault-table-shell')].some(shell => shell.scrollHeight > shell.clientHeight + 1),
        };
      });
      expect(layout.overflow).toBe(false);
      expect(layout.rowOverflow).toBe(false);
      expect(layout.nestedScroll).toBe(false);
      for (const button of layout.buttons) expect(button).toEqual({ width: 32, height: 32, fits: true });
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
    await page.setViewportSize({ width: 393, height: 1300 });
    await settleAnimations(panel);
    await panel.scrollIntoViewIfNeeded();
    await panel.screenshot({ path: testInfo.outputPath(`profiles-backups-${theme}.png`) });
  }

  await page.locator('#mihomo-save-profile-btn').click();
  await expect(page.locator('#mihomo-new-profile-name')).toHaveAttribute('aria-invalid', 'true');
  await expect(page.locator('#mihomo-new-profile-name-error')).toBeVisible();
  await page.locator('#mihomo-backups-active-only').check();
  await expect(panel.locator('#mihomo-backups-list tr')).toHaveCount(1);
  empty = true;
  await page.locator('#mihomo-refresh-profiles-btn').click();
  await page.locator('#mihomo-refresh-backups-btn').click();
  await expect(panel.locator('#mihomo-profiles-list')).toContainText('Профили пока не созданы');
  await expect(panel.locator('#mihomo-backups-list')).toContainText('Бэкапы не найдены');
  expect(await panel.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);

  await page.setViewportSize({ width: 1440, height: 960 });
  await settleAnimations(panel);
  await expect(panel.locator('table').first()).toHaveCSS('display', 'table');
  await expect(panel.locator('thead').first()).toHaveCSS('position', 'static');
});
