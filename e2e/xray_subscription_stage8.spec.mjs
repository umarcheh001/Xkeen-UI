import { readFile } from 'node:fs/promises';
import { test, expect, selectPanelView } from './fixtures.mjs';
import { openSubscriptionsModal } from './subscriptions_modal_support.mjs';

test('a full Xray subscription exports its original graph from preview', async ({ page }) => {
  const original = JSON.parse(await readFile(new URL('../tests/fixtures/subscription-baseline/xray-balancer-loopback.json', import.meta.url)));
  await page.route('**/api/xray/subscriptions/preview', route => {
    expect(route.request().postDataJSON()).toMatchObject({ include_native: true });
    return route.fulfill({ json: { ok: true, subscription_usage: { expire: 1893456000 }, native_token: 'preview', native_profiles: [
      { index: 0, name: original.remarks, outbounds: 5, balancers: 1, observatory: ['observatory'] },
    ] } });
  });
  await page.route('**/api/xray/subscriptions/native-profile', route => {
    expect(route.request().postDataJSON()).toEqual({ token: 'preview', index: 0 });
    return route.fulfill({ json: original });
  });
  await openSubscriptionsModal(page);
  await page.locator('#outbounds-subscriptions-url').fill('https://provider.example/subscription');
  await page.locator('#outbounds-subscriptions-preview-btn').click();
  await expect(page.locator('#outbounds-subscriptions-usage')).toContainText('Действует до');
  await expect(page.getByLabel('Полная конфигурация Xray')).toBeVisible();
  const downloadEvent = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Скачать JSON Xray' }).click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toBe('xray-profile-1.json');
  expect(JSON.parse(await readFile(await download.path(), 'utf8'))).toEqual(original);
  await page.locator('#outbounds-subscriptions-url').fill('https://other.example/subscription');
  await expect(page.locator('#outbounds-subscriptions-usage')).toBeHidden();
});

test('external Xray rules are previewed and transferred to the routing editor', async ({ page }) => {
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await page.locator('#routing-import-template-btn').dispatchEvent('click');
  const modal = page.locator('#routing-template-modal');
  await expect(modal).toBeVisible();
  await modal.getByText('Внешняя маршрутизация Happ / INCY / Prizrak').click();
  await modal.getByLabel('Ссылка или JSON маршрутизации').fill(JSON.stringify({
    ProxySites: ['full:video.example'], DirectIp: ['192.0.2.0/24'], RemoteDns: 'https://dns.example/dns-query',
  }));
  await modal.getByLabel('Прокси', { exact: true }).fill('exit');
  await modal.getByRole('button', { name: 'Показать правила Xray' }).click();
  await expect(modal.locator('#routing-template-preview')).toHaveValue(/full:video\.example/);
  await expect(modal.getByText('DNS задаётся отдельно', { exact: false })).toBeVisible();
  await expect(modal.getByRole('button', { name: 'В редактор' })).toBeEnabled();
  const config = JSON.parse(await modal.locator('#routing-template-preview').inputValue());
  expect(config.routing.rules.some(rule => rule.outboundTag === 'exit')).toBe(true);
  expect(config.dns).toBeUndefined();
  await modal.getByRole('button', { name: 'В редактор' }).click();
  await expect(modal).toBeHidden();
  await expect(page.locator('#routing-editor-dirty-badge')).toHaveClass(/\bis-warn\b/);
});
