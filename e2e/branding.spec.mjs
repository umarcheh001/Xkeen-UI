import { test, expect } from './fixtures.mjs';

test('panel logo is opt-in and stays off after saving and reloading', async ({ page }) => {
  test.skip(!!process.env.E2E_BASE_URL, 'Changes router-wide branding on the disposable test panel');
  const logo = page.locator('#xk-brand-logo');
  const toggle = page.getByRole('checkbox', { name: 'Показывать логотип в шапке панели' });
  const openSettings = async () => {
    await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
    await page.locator('.panel-header .xk-header-btn-devtools').click();
    await expect(page.locator('#dt-branding-card')).toBeVisible();
    await expect(toggle).toBeEnabled();
  };
  const save = async (enabled) => {
    await page.getByText('Показывать логотип в шапке панели', { exact: true }).click();
    await expect(toggle).toBeChecked({ checked: enabled });
    const saved = page.waitForResponse(r => r.url().endsWith('/api/devtools/branding') && r.request().method() === 'POST');
    await page.locator('#dt-branding-save').click();
    const response = await saved;
    expect((await response.json()).config.showHeaderLogo).toBe(enabled);
    await expect(page.locator('#dt-branding-status')).toContainText('Брендинг сохранён на роутере');
    await page.locator('.xk-header-btn-back').click();
    await expect(logo).toBeAttached();
    await expect(logo).toBeVisible({ visible: enabled });
  };

  await page.goto('/');
  await expect(logo).toBeAttached();
  await expect(logo).toBeHidden();
  try {
    await openSettings();
    await expect(toggle).not.toBeChecked();
    await save(true);
    await page.reload();
    await expect(logo).toBeVisible();
    await openSettings();
    await expect(toggle).toBeChecked();
    await save(false);
    await page.reload();
    await expect(logo).toBeHidden();
  } finally {
    await page.evaluate(() => window.XKeen.ui.branding.reset());
  }
});

test('clearing cached branding restores the panel logo and every icon link', async ({ page }) => {
  const custom = '/static/favicon-32x32.png?custom';
  const prefs = { showHeaderLogo: true, logoSrc: custom, faviconSrc: custom };
  await page.addInitScript(config => {
    localStorage.setItem('xkeen-branding-cache-v1', JSON.stringify(config));
  }, prefs);
  await page.route('**/ui/branding.json*', route => route.fulfill({ status: 204 }));
  await page.goto('/');
  await expect(page.locator('body')).toHaveClass(/xk-operator-header-active/);
  const logo = page.locator('#xk-brand-logo');
  const icons = page.locator('link[rel="icon"], link[rel="apple-touch-icon"]');
  await expect(logo).toHaveAttribute('src', custom);
  expect(await icons.evaluateAll((links, url) => links.every(link => link.getAttribute('href') === url), custom)).toBe(true);

  await page.evaluate(() => window.XKeen.ui.branding.apply({ showHeaderLogo: true }));
  await expect(logo).toBeVisible();
  await expect(logo).toHaveAttribute('src', /\/favicon\.svg/);
  await logo.evaluate(img => img.decode());
  expect(await icons.evaluateAll(links => links.map(link => new URL(link.href).pathname))).toEqual([
    '/static/favicon.ico', '/static/favicon-32x32.png', '/static/favicon-16x16.png',
    '/static/favicon.svg', '/static/apple-touch-icon.png',
  ]);
  await page.evaluate(config => window.XKeen.ui.branding.apply(config), { logoSrc: custom });
  await expect(logo).toBeHidden();
});
