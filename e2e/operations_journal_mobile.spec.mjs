import { devices } from '@playwright/test';
import { test, expect, selectPanelView, openMihomoConfig, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1, locale: 'ru-RU' });

async function mockJournal(page) {
  await page.route('**/api/restart-log', r => r.fulfill({ json: { lines: [
    '[2026-12-01 20:15:28] source=mihomo-dns result=OK\n',
    '[2026-12-02 00:51:34] source=xray-subscription-refresh result=OK changed=3 xray_restarted=True\n',
    '[2026-12-03 09:51:51] source=job-restart result=OK runtime_core=mihomo runtime_status=running\n',
    'time="2026-12-03T10:00:00Z" level=error msg="Invalid configuration in /opt/etc/xray/configs/very-long-configuration-filename-without-spaces.json"\n',
    '[2026-12-03 10:00:01] source=xray-preflight result=FAIL file=very-long-configuration-filename-without-spaces.json phase=validation returncode=23\n',
  ] } }));
  await page.route('**/api/ws-token', r => r.fulfill({ status: 503, json: { ok: false } }));
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.addInitScript(() => localStorage.setItem('xkeen-theme', 'dark'));
}

test('short mobile journal keeps glass actions above the dock after a network error and refresh', async ({ page }, testInfo) => {
  await mockJournal(page);
  let failed = true;
  await page.route('**/api/restart-log', r => failed ? r.abort() : r.fulfill({ json: { lines: [] } }));
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  const card = page.locator('#view-mihomo .xk-restart-log-card');
  const menu = card.locator('.xk-jr-menu-panel');
  for (const state of ['Не удалось загрузить журнал', 'Журнал пуст']) {
    await expect(card.locator('.xk-jr-empty')).toContainText(state);
    await card.evaluate(el => el.scrollIntoView({ block: 'end', behavior: 'instant' }));
    await card.locator('.xk-jr-menu summary').click();
    await settleAnimations(menu);
    await expect(menu).toHaveCSS('background-image', /linear-gradient/);
    await expect(menu.getByRole('menuitem').last()).toHaveCSS('background-image', /linear-gradient/);
    const dock = await page.locator('.xk-mihomo-workspace-tabs').boundingBox();
    const box = await menu.boundingBox();
    expect(box.y + box.height).toBeLessThanOrEqual(dock.y);
    const message = await card.locator('.xk-jr-empty').boundingBox();
    expect(message.y + message.height).toBeLessThanOrEqual(dock.y);
    await menu.getByRole('menuitem').last().click({ trial: true });
    await page.screenshot({ path: testInfo.outputPath(failed ? 'journal-error.png' : 'journal-empty.png') });
    if (!failed) {
      await page.setViewportSize({ width: 900, height: 360 });
      await settleAnimations(menu);
      const landscape = await menu.boundingBox();
      const tabs = await page.locator('.xk-mihomo-workspace-tabs').boundingBox();
      expect(landscape.y).toBeGreaterThanOrEqual(0);
      expect(landscape.y + landscape.height).toBeLessThanOrEqual(tabs.y);
    }
    failed = false;
    await menu.getByRole('menuitem', { name: 'Обновить' }).click();
    await expect(menu).toBeHidden();
  }
});

test('mobile journal keeps controls and full-width messages readable, including expanded errors', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await mockJournal(page);
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  const card = page.locator('#view-mihomo .xk-restart-log-card');
  const rows = card.locator('.xk-jr-row');
  await expect(rows).toHaveCount(4);
  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    for (const viewport of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(viewport);
      await settleAnimations(card.locator('.xk-jr-title'));
      const layout = await card.evaluate(element => {
        const head = element.querySelector('.xk-jr-head');
        const row = element.querySelector('.xk-jr-row');
        const rect = row.getBoundingClientRect();
        const message = row.querySelector('.msg').getBoundingClientRect();
        return {
          headHeight: head.getBoundingClientRect().height,
          iconSizes: [...head.querySelectorAll('.xk-jr-icon-btn')].map(button => [button.getBoundingClientRect().width, button.getBoundingClientRect().height]),
          overflow: [...element.querySelectorAll('.xk-jr-head, .xk-jr-row, .xk-jr-box')].some(node => node.scrollWidth > node.clientWidth + 1),
          messageInset: message.left - rect.left,
        };
      });
      expect(layout.headHeight).toBeLessThan(105);
      expect(layout.iconSizes).toEqual([[32, 32], [32, 32], [32, 32]]);
      expect(layout.overflow).toBe(false);
      expect(layout.messageInset).toBeLessThanOrEqual(12);
      expect(await card.getByRole('searchbox').evaluate(el => parseFloat(getComputedStyle(el).fontSize))).toBeLessThanOrEqual(14);
      const summary = await card.locator('.xk-jr-sum > span').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().top));
      expect(summary).toHaveLength(3);
      expect(summary[1]).toBeGreaterThan(summary[0]);
      expect(summary[2]).toBeCloseTo(summary[1], 0);
      for (const selector of ['.xk-jr-day', '.xk-jr-row', '.xk-jr-search input']) {
        await expect(card.locator(selector).first()).toHaveCSS('background-image', /gradient/);
      }
      const error = rows.filter({ hasText: 'Проверка конфигурации Xray' });
      await error.click();
      await expect(error).toHaveAttribute('aria-expanded', 'true');
      await expect(card.locator('.xk-jr-out')).toContainText('Invalid configuration');
      await expect(card.locator('.xk-jr-more')).toHaveCSS('background-image', /gradient/);
      expect(await card.locator('.xk-jr-more').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      expect(await card.locator('.xk-jr-out').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      await error.click();
      await card.locator('.xk-jr-menu summary').click();
      await settleAnimations(card.locator('.xk-jr-menu-panel'));
      const menu = await card.locator('.xk-jr-menu-panel').boundingBox();
      expect(menu.x).toBeGreaterThanOrEqual(0);
      expect(menu.x + menu.width).toBeLessThanOrEqual(viewport.width);
      await card.locator('.xk-jr-menu summary').click();
    }
    await page.setViewportSize({ width: 393, height: 850 });
    await settleAnimations(card.locator('.xk-jr-title'));
    await card.scrollIntoViewIfNeeded();
    await page.locator('#view-mihomo').evaluate(el => { el.scrollTop = el.scrollHeight; });
    await page.evaluate(() => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' }));
    await settleAnimations(card.locator('.xk-jr-title'));
    const cardBounds = await card.boundingBox();
    const dockBounds = await page.locator('.xk-mihomo-workspace-tabs').boundingBox();
    expect(cardBounds.y + cardBounds.height).toBeLessThanOrEqual(dockBounds.y);
    await card.screenshot({ path: testInfo.outputPath(`operations-journal-${theme}.png`) });
  }
  await card.locator('[data-xk-restart-log-filter="errors"]').click();
  await expect(rows).toHaveCount(1);
  await card.locator('[data-xk-restart-log-filter="all"]').click();
  const search = card.getByRole('searchbox');
  await search.fill('mihomo-dns');
  await expect(rows).toHaveCount(1);
  await card.getByRole('button', { name: 'Очистить поиск' }).click();
  await expect(rows).toHaveCount(4);
  await card.locator('[data-xk-restart-log-action="order"]').click();
  await expect(rows.first()).toHaveClass(/k-err/);
  for (const viewport of [{ width: 320, height: 580 }, { width: 900, height: 360 }]) {
    await page.setViewportSize(viewport);
    const fullscreen = card.locator('[data-xk-restart-log-action="fullscreen"]');
    await fullscreen.click();
    await expect(card).toHaveClass(/is-fullscreen/);
    await settleAnimations(card.locator('.xk-jr-box'));
    expect(await card.boundingBox()).toMatchObject({ x: 4, y: 4, width: viewport.width - 8, height: viewport.height - 8 });
    await expect(card).toHaveCSS('box-shadow', /0px 0px 0px/);
    if (viewport.width === 320) await page.screenshot({ path: testInfo.outputPath('operations-journal-fullscreen.png') });
    const box = await card.locator('.xk-jr-box').boundingBox();
    expect(box.height).toBeGreaterThan(90);
    expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
    await fullscreen.click();
    await expect(card).not.toHaveClass(/is-fullscreen/);
  }
});

test('shared journal uses the same mobile layout in the other four panels', async ({ page }) => {
  await mockJournal(page);
  await page.setViewportSize({ width: 320, height: 580 });
  await page.goto('/');
  for (const view of ['routing', 'xkeen', 'commands', 'xray-logs']) {
    await selectPanelView(page, view);
    const card = page.locator(`#view-${view} .xk-restart-log-card`);
    await expect(card.locator('.xk-jr-row')).toHaveCount(4);
    await settleAnimations(card);
    await expect(card.locator('.xk-jr-head')).toHaveCSS('display', 'grid');
    expect(await card.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  }
});
