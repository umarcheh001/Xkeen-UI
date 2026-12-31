import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

for (const theme of ['dark', 'light']) {
  for (const glass of [true, false]) {
    test(`server sets and provider quota in ${theme} glass=${glass}`, async ({ page }, testInfo) => {
      const mobile = { width: 360, height: 740 };
      const desktop = { width: 1360, height: 840 };
      await page.setViewportSize(mobile);
      await page.addInitScript(({ theme, glass }) => {
        localStorage.setItem('xkeen-theme', theme);
        localStorage.setItem('xkeen-liquid-glass', glass ? '1' : '0');
      }, { theme, glass });
      const status = statusPayload();
      Object.assign(status.capabilities, { rules: true, providers: true, provider_update: true });
      const payload = groupsPayload();
      const group = payload.groups[0];
      group.icon = '';
      group.name = 'Видео';
      const other = { ...group, name: 'Музыка', now: 'DIRECT' };
      payload.groups.push(other);
      const requests = [];
      await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: status }));
      await page.route('**/api/mihomo/clash/proxy-groups', route => route.fulfill({ json: payload }));
      await page.route('**/api/mihomo/clash/proxy-groups/*', route => {
        const body = route.request().postDataJSON();
        requests.push(body);
        group.now = body.name;
        return route.fulfill({ json: { ok: true, group, reconciled: true } });
      });
      const now = Date.now();
      const day = 86400000;
      let first = true;
      await page.route('**/api/mihomo/clash/rules', route => route.fulfill({ json: { ok: true, schema_version: 1, rules: [] } }));
      await page.route('**/api/mihomo/clash/providers', route => route.fulfill({ json: {
        ok: true, schema_version: 1, total_providers: 2,
        providers: [0, 1].map(i => ({
          name: i ? 'Домашняя' : 'Путешествия', kind: 'proxy', vehicle_type: 'HTTP',
          alive: 8, failed: 0, updated_at: new Date(now - (first ? day : 0)).toISOString(),
          subscription: { used: ((i ? 20 : 80) + (first ? 0 : 5)) * 2 ** 30, total: 100 * 2 ** 30,
            expires_at: Math.floor((now + 10 * day) / 1000) },
        })),
      } }));
      async function layout(el, name) {
        await expect(el).toBeVisible();
        const sizes = await el.evaluate(node => [node.scrollWidth, node.clientWidth]);
        expect(sizes[0], name).toBeLessThanOrEqual(sizes[1] + 1);
        if (process.env.XK_MIHOMO_SHOTS) await page.screenshot({ path: testInfo.outputPath(name + '.png') });
      }
      await page.goto('/');
      await selectPanelView(page, 'mihomo');
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      expect(await page.locator('html').evaluate(el => el.hasAttribute('data-xk-liquid-glass'))).toBe(glass);
      const menu = page.locator('.xk-mihomo-groups-menu-trigger');
      async function open() {
        await menu.click();
        await page.locator('#mihomo-clash-server-sets').click();
        await expect(dialog).toBeVisible();
        expect(await page.evaluate(() => document.activeElement.tagName)).not.toBe('INPUT');
      }
      const dialog = page.locator('dialog.xk-server-sets');
      await open();
      await layout(dialog, 'empty-phone');
      const close = await dialog.locator('[data-close]').boundingBox();
      expect([close.width, close.height]).toEqual([32, 32]);
      const menuTop = await page.evaluate(() => parseFloat(getComputedStyle(document.body).getPropertyValue('--xk-mobile-menu-top')));
      expect((await dialog.boundingBox()).y).toBeCloseTo(menuTop, 0);
      await dialog.locator('input').fill('Домашний набор');
      await dialog.getByRole('button', { name: 'Сохранить', exact: true }).click();
      await expect(dialog).toContainText('Сохранено групп · 2');
      await layout(dialog, 'saved-phone');
      const preview = dialog.locator('[data-sets-action=preview]');
      const remove = dialog.locator('[data-sets-action=remove]');
      const size = await remove.boundingBox();
      expect(size.width).toBe(size.height);
      expect(await preview.evaluate(el => el.scrollHeight <= el.clientHeight + 1)).toBe(true);
      await preview.click();
      await expect(dialog).toContainText('Текущий выбор уже совпадает с набором');
      await expect(dialog.locator('[data-sets-action=apply]')).toHaveCount(0);
      await expect(dialog.locator('.xk-set-row:visible')).toHaveCount(0);
      await layout(dialog, 'same-phone');
      await dialog.locator('summary').click();
      await expect(dialog.locator('.xk-set-row:visible')).toHaveCount(2);
      expect(requests).toEqual([]);
      await dialog.locator('[data-close]').click();
      group.now = 'node-b';
      other.now = 'node-a';
      other.nodes = other.nodes.filter(node => node.name !== 'DIRECT');
      await open();
      await dialog.locator('[data-sets-action=preview]').click();
      await expect(dialog).toContainText('Узел отсутствует');
      await expect(dialog).toContainText('node-b → node-a');
      await expect(dialog.locator('footer .btn-primary')).toBeEnabled();
      expect(requests).toEqual([]);
      await layout(dialog, 'sets-phone');
      await page.setViewportSize(desktop);
      await layout(dialog, 'sets-desktop');
      await dialog.locator('[data-sets-action=back]').click();
      await remove.hover();
      await expect(remove).toHaveCSS('translate', '0px -1px');
      await expect(dialog.locator('.xk-tooltip-bubble')).toBeVisible();
      await layout(dialog, 'saved-desktop');
      expect(requests).toEqual([]);
      await dialog.locator('[data-sets-action=preview]').click();
      await dialog.locator('[data-sets-action=apply]').click();
      await expect(dialog).toContainText('Переключено · 1');
      expect(requests).toEqual([{ name: 'node-a', disconnect_affected: false, expected_now: 'node-b', expected_path: ['node-a'] }]);
      await dialog.locator('[data-sets-action=back]').click();
      await dialog.locator('[data-sets-action=remove]').click();
      await page.mouse.move(0, 0);
      await settleAnimations(dialog);
      const desktopClose = await dialog.locator('[data-close]').boundingBox();
      expect(desktopClose.width).toBe(desktopClose.height);
      const back = await dialog.locator('[data-sets-action=back]').boundingBox();
      const del = await dialog.locator('[data-sets-action=delete]').boundingBox();
      expect([back.width, back.height, back.y]).toEqual([del.width, del.height, del.y]);
      await layout(dialog, 'remove-desktop');
      await dialog.locator('[data-sets-action=delete]').click();
      await expect(dialog).toContainText('Набор удалён');
      await dialog.locator('[data-close]').click();
      await page.locator('#mihomo-clash-tab-rules').click();
      const providers = page.locator('#mihomo-clash-providers-list');
      await expect(providers.locator('.xk-mihomo-quota').first()).toContainText('Для прогноза');
      first = false;
      await page.locator('#mihomo-clash-rules-refresh').click();
      await expect(providers.locator('[data-tone=warning]')).toContainText('5.0 ГБ/сутки');
      await expect(providers.locator('[data-tone=positive]')).toContainText('хватит до конца подписки');
      await layout(providers, 'quota-desktop');
      await page.setViewportSize(mobile);
      await page.locator('[data-mihomo-rules-view=providers]').click();
      await layout(providers, 'quota-phone');
      await page.setViewportSize({ width: 320, height: 640 });
      const last = providers.locator('.xk-mihomo-quota').last();
      await last.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
      await expect.poll(() => last.evaluate(el => {
        const box = el.getBoundingClientRect();
        return el.contains(document.elementFromPoint(box.left + box.width / 2, box.bottom - 3));
      })).toBe(true);
      await layout(providers, 'quota-narrow');
    });
  }
}
