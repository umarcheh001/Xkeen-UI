import { test, expect, settleAnimations } from './fixtures.mjs';
import { mkdirSync } from 'node:fs';

/* Screenshots of the subscription/DNS knobs now reachable from the ENV editor. */

const SHOTS = process.env.XKEEN_ENV_SHOTS_DIR || 'playwright-report/env-subscriptions';
mkdirSync(SHOTS, { recursive: true });

async function openEnvEditor(page, theme) {
  await page.addInitScript((nextTheme) => {
    localStorage.setItem('xkeen-theme', nextTheme);
  }, theme);
  await page.goto('/devtools');
  await expect(page.locator('body')).toHaveClass(/\bdevtools-page\b/);
  await expect(page.locator('#dt-env-card')).toBeVisible();
  await expect(page.locator('.dt-env-group-toggle').first()).toBeVisible();
}

async function search(page, query) {
  const input = page.locator('#dt-env-search');
  await input.fill(query);
  // Rendering is synchronous on input, but wait for the first matching row.
  await expect(page.locator('#dt-env-tbody tr')).not.toHaveCount(0);
}

async function shot(page, name) {
  await page.locator('#dt-env-card').screenshot({ path: `${SHOTS}/${name}.png` });
}

test.describe('ENV editor exposes subscription and DNS knobs', () => {
  test.use({ viewport: { width: 1600, height: 1400 } });

  for (const theme of ['dark', 'light']) {
    test(`subscription auto-refresh settings are listed in ${theme}`, async ({ page }) => {
      await openEnvEditor(page, theme);

      // The exact key from the report: it used to render "Ничего не найдено".
      await search(page, 'XKEEN_SUBSCRIPTIONS_LOOKAHEAD_SEC');
      await expect(
        page.locator('#dt-env-tbody').getByText('XKEEN_SUBSCRIPTIONS_LOOKAHEAD_SEC', { exact: true }),
      ).toBeVisible();
      await expect(page.locator('#dt-env-tbody')).not.toContainText('Ничего не найдено');
      await shot(page, `01-lookahead-${theme}`);

      // Whole group: Xray + Mihomo schedulers and the URL policy.
      await search(page, 'SUBSCRIPTION');
      await expect(page.locator('#dt-env-tbody')).toContainText('Подписки и автообновление');
      for (const key of [
        'XKEEN_SUBSCRIPTIONS_SCHEDULER',
        'XKEEN_SUBSCRIPTIONS_SCHEDULER_TICK',
        'XKEEN_SUBSCRIPTIONS_LOOKAHEAD_SEC',
        'XKEEN_SUBSCRIPTIONS_RESTART_BATCH',
        'XKEEN_MIHOMO_SUBSCRIPTIONS_SCHEDULER',
        'XKEEN_MIHOMO_SUBSCRIPTIONS_SCHEDULER_TICK',
        'XKEEN_MIHOMO_SUBSCRIPTIONS_LOOKAHEAD_SEC',
        'XKEEN_MIHOMO_SUBSCRIPTIONS_RESTART_BATCH',
        'XKEEN_SUBSCRIPTION_ALLOW_HTTP',
        'XKEEN_SUBSCRIPTION_ALLOW_PRIVATE_HOSTS',
      ]) {
        await expect(page.locator('#dt-env-tbody').getByText(key, { exact: true })).toBeVisible();
      }
      await shot(page, `02-subscriptions-group-${theme}`);

      // DNS-over-VLESS watchdog knobs, documented since the DNS rework.
      await search(page, 'WATCHDOG');
      await expect(page.locator('#dt-env-tbody')).toContainText('DNS-over-VLESS');
      await shot(page, `03-dns-watchdog-${theme}`);
    });
  }

});

test.describe('ENV help mobile layout', () => {
  test.use({ isMobile: true, hasTouch: true, viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });

  test('help modal describes the new keys and keeps the glass header reachable', async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
    await openEnvEditor(page, 'dark');
    await page.setViewportSize({ width: 320, height: 700 });
    const badge = page.locator('tr[data-group="updates"] .dt-env-group-count');
    await expect(badge).toBeVisible();
    expect(await badge.evaluate(element => {
      const center = node => (node.top + node.bottom) / 2;
      return Math.abs(center(element.getBoundingClientRect())
        - center(element.closest('button').getBoundingClientRect()));
    })).toBeLessThanOrEqual(1);
    await search(page, 'LOOKAHEAD');
    await page.locator('#dt-env-help-btn').click();
    const modal = page.locator('#dt-env-help-modal');
    await expect(modal).toBeVisible();
    const input = modal.getByRole('searchbox', { name: 'Найти переменную ENV' });
    await input.fill('XKEEN_SUBSCRIPTIONS_LOOKAHEAD_SEC');
    const result = modal.locator('tbody tr:not([hidden])');
    await expect(result).toHaveCount(1);
    await expect(result).toContainText('XKEEN_SUBSCRIPTIONS_LOOKAHEAD_SEC');
    await expect(result.locator('.dt-env-help-restart-mobile')).toBeVisible();
    expect((await input.boundingBox()).height).toBe(44);
    const geometry = await modal.locator('.modal-content').evaluate((el) => ({
      width: el.getBoundingClientRect().width,
      viewport: window.innerWidth,
      overflow: el.scrollWidth - el.clientWidth,
    }));
    expect(geometry.width).toBeCloseTo(312, 0);
    expect(geometry.viewport).toBe(320);
    expect(geometry.overflow).toBeLessThanOrEqual(1);
    await modal.screenshot({ path: `${SHOTS}/04-help-lookahead-dark.png` });
    await input.fill('переменная не существует');
    await expect(modal.getByText('Переменные не найдены.')).toBeVisible();
    const close = modal.getByRole('button', { name: 'Закрыть справку' });
    await expect(close).toHaveCSS('width', '40px');
    await expect(close).toHaveCSS('height', '40px');
    const guide = modal.locator('.dt-env-help-guide');
    const body = modal.locator('#dt-env-help-body');
    const header = modal.locator('.modal-header');
    await input.fill('');
    await expect(guide).toBeVisible();
    await expect(modal.locator('.dt-env-help-tools > .xk-action-icon')).toHaveCSS('fill', 'none');
    await expect(guide.locator('summary > .xk-action-icon')).toHaveCSS('fill', 'none');
    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
      for (const size of [{ width: 320, height: 700 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
        await page.setViewportSize(size);
        await settleAnimations(modal);
        for (const control of [modal.locator('.modal-content'), header, input, guide, guide.locator('summary'), result.first()]) {
          await expect(control).toHaveCSS('background-image', /linear-gradient/);
        }
        const headerBox = await header.boundingBox();
        expect(headerBox.y).toBeGreaterThanOrEqual(0);
        expect((await modal.locator('.modal-content').boundingBox()).height).toBeLessThanOrEqual(size.height);
        await body.evaluate(node => { node.scrollTop = node.scrollHeight; });
        await expect(input).toBeInViewport();
        await expect(close).toBeInViewport();
        expect(await header.boundingBox()).toEqual(headerBox);
        expect(await body.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
        await body.evaluate(node => { node.scrollTop = 0; });
        if (size.width === 393) {
          await modal.screenshot({ path: testInfo.outputPath(`env-help-glass-${theme}.png`), animations: 'disabled' });
          await guide.locator('summary').tap();
          await expect(guide).toHaveAttribute('open', '');
          await modal.screenshot({ path: testInfo.outputPath(`env-help-glass-${theme}-guide.png`), animations: 'disabled' });
          await guide.locator('summary').tap();
        }
      }
    }
    await guide.locator('summary').tap();
    await input.fill('XKEEN_SUBSCRIPTIONS_LOOKAHEAD_SEC');
    await expect(guide).toBeHidden();
    await expect(result).toHaveCount(1);
    await input.fill('');
    await expect(guide).toBeVisible();
    await expect(guide).toHaveAttribute('open', '');
    await expect(modal.getByRole('button')).toHaveCount(1);
    await close.click();
    await expect(modal).toBeHidden();
  });
});
