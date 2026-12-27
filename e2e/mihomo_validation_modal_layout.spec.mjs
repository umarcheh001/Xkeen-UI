import { test, expect, selectPanelView, openMihomoConfig, clickMihomoEditorAction, settleAnimations } from './fixtures.mjs';

const ROUTING_VALIDATION_MODAL = '#mihomo-validation-modal';

async function openRoutingMihomoValidation(page, result = { ok: true, log: 'configuration test is successful\n' }) {
  const yaml = 'mixed-port: 7890\n';
  await page.route('**/api/mihomo-config', route => route.fulfill({ json: { ok: true, content: yaml } }));
  await page.route('**/api/mihomo/validate_raw', async (route) => {
    await route.fulfill({ json: result });
  });

  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('#view-mihomo')).toBeVisible();
  await openMihomoConfig(page);
  await clickMihomoEditorAction(page, 'mihomo-load-btn');
  await expect.poll(() => page.evaluate(() => window.XKeen?.features?.mihomoPanel?.getEditorText?.())).toBe(yaml);
  await clickMihomoEditorAction(page, 'mihomo-validate-btn');
  await expect(page.locator(ROUTING_VALIDATION_MODAL)).toBeVisible();
  await settleAnimations(page.locator(ROUTING_VALIDATION_MODAL));
}

test('routing Mihomo validation uses the flat operator diagnostic', async ({ page }) => {
  await openRoutingMihomoValidation(page);

  await expect(page.locator(`${ROUTING_VALIDATION_MODAL} .modal-content`)).toHaveCSS('background-image', 'none');
  await expect(page.locator(`${ROUTING_VALIDATION_MODAL} .xk-mihomo-validation-state-badge`)).toHaveCSS('border-radius', '6px');
  await expect(page.locator(`${ROUTING_VALIDATION_MODAL} .xk-mihomo-validation-grid`)).toHaveCSS('border-radius', '9px');

  const geometry = await page.locator(ROUTING_VALIDATION_MODAL).evaluate((modal) => {
    const body = modal.querySelector('.xk-mihomo-validation-body');
    const grid = modal.querySelector('#mihomo-validation-grid');
    const bodyRect = body.getBoundingClientRect();
    const gridRect = grid.getBoundingClientRect();
    return Math.round(bodyRect.bottom - gridRect.bottom);
  });
  expect(geometry).toBeLessThanOrEqual(16);
});

test('routing Mihomo validation is fullscreen with one scroll region on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openRoutingMihomoValidation(page);

  const layout = await page.locator(ROUTING_VALIDATION_MODAL).evaluate((modal) => {
    const content = modal.querySelector('.modal-content');
    const body = modal.querySelector('.xk-mihomo-validation-body');
    const footer = modal.querySelector('.xk-mihomo-validation-footer');
    const contentRect = content.getBoundingClientRect();
    const bodyRect = body.getBoundingClientRect();
    const footerRect = footer.getBoundingClientRect();
    return {
      contentHeight: Math.round(contentRect.height),
      viewportHeight: window.innerHeight,
      bodyOverflows: getComputedStyle(body).overflowY,
      footerHeight: Math.round(footerRect.height),
      bodyHeight: Math.round(bodyRect.height),
    };
  });

  expect(layout.contentHeight).toBe(layout.viewportHeight);
  expect(layout.bodyOverflows).toBe('auto');
  expect(layout.footerHeight).toBeGreaterThanOrEqual(50);
  await expect(page.locator('#mihomo-validation-copy-btn')).toBeVisible();
  await expect(page.locator('#mihomo-validation-modal .modal-close')).toBeVisible();
  expect(layout.bodyHeight).toBeGreaterThan(0);
});

test('phone validation keeps the full header and long log readable in glass', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 320, height: 600 });
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-liquid-glass', '1');
    localStorage.setItem('xkeen-theme', 'dark');
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => { window.copiedDetails = text; } } });
  });
  const log = '$ /opt/sbin/mihomo -t\n' + 'level=info msg="Start initial configuration in progress"\n'.repeat(25) + '[exit code: 0]';
  await openRoutingMihomoValidation(page, { ok: true, log });
  const modal = page.locator(ROUTING_VALIDATION_MODAL);
  const body = modal.locator('.modal-body');
  await expect(page.locator('#toast-container .toast')).toHaveCount(0);
  await expect(modal.locator('.xk-mihomo-validation-grid')).not.toHaveCSS('background-image', 'none');
  await expect(modal.locator('.xk-mihomo-validation-terminal')).toHaveCSS('overflow-y', 'visible');
  expect(await modal.evaluate(el => {
    const subtitle = el.querySelector('.xk-mihomo-validation-subtitle');
    const header = el.querySelector('.modal-header');
    return subtitle.scrollWidth <= subtitle.clientWidth && subtitle.getBoundingClientRect().bottom <= header.getBoundingClientRect().bottom;
  })).toBe(true);
  await body.evaluate(el => { el.scrollTop = el.scrollHeight; });
  await expect(modal.locator('.log-line').last()).toBeInViewport();
  await modal.locator('#mihomo-validation-copy-btn').click();
  await expect(modal.locator('#mihomo-validation-copy-status')).toContainText('скопированы');
  expect(await page.evaluate(() => window.copiedDetails)).toContain('[exit code: 0]');
  await page.evaluate(() => window.toast('Ошибка проверки подключения', 'error'));
  const toast = page.locator('#toast-container .toast').last();
  await expect(toast).not.toHaveCSS('background-image', 'none');
  await settleAnimations(toast);
  const bounds = await toast.boundingBox();
  expect(bounds.y).toBeGreaterThan((await modal.locator('.modal-header').boundingBox()).height);
  expect(bounds.y + bounds.height).toBeLessThanOrEqual((await modal.locator('.modal-actions').boundingBox()).y);
  await page.screenshot({ path: testInfo.outputPath('mobile-validation.png') });
  await toast.locator('.toast-close').click();
});
