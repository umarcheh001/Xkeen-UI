// Current UI with synthetic API responses. No router or persistent actions.
import fs from 'node:fs';
import path from 'node:path';
import { test, expect, selectPanelView, openMihomoConfig, clickMihomoEditorAction, settleAnimations } from './fixtures.mjs';

if (process.env.E2E_BASE_URL) throw new Error('Stage 0 capture requires a disposable local server');
const dir = path.resolve(process.env.SUBSCRIPTION_BASELINE_DIR || '.tmp/subscription-stage0-ui');
const longName = 'synthetic-very-long-profile-name-for-home-network-without-spaces.yaml';
const viewports = [{ width: 360, height: 800 }, { width: 390, height: 844 }, { width: 768, height: 1024 }, { width: 1440, height: 960 }];

for (const viewport of viewports) test.describe(`viewport ${viewport.width}`, () => {
test.use({ isMobile: viewport.width < 400, hasTouch: viewport.width < 400, deviceScaleFactor: 1 });
test(`baseline ${viewport.width}`, async ({ page }) => {
  test.setTimeout(120_000);
  fs.mkdirSync(dir, { recursive: true });
  await page.setViewportSize(viewport);
  const calls = [];
  const blocked = [];
  let saveMode = 'error';
  // Fail closed: every API mutation is mocked below or refused by this guard.
  await page.route('**/api/**', async route => {
    const request = route.request();
    if (request.method() !== 'GET') {
      blocked.push({ path: new URL(request.url()).pathname, method: request.method() });
      await route.fulfill({ status: 409, json: { error: 'Baseline blocks unmocked mutations' } });
    } else await route.fallback();
  });
  await page.route('**/api/mihomo-config', r => r.fulfill({ json: { ok: true, content: 'mixed-port: 17890\nproxies: []\nrules: [MATCH,DIRECT]\n' } }));
  await page.route('**/api/routing/dat/stat', r => r.fulfill({ json: { ok: true, items: [] } }));
  await page.route('**/api/mihomo/profiles', r => r.fulfill({ json: [
    { name: 'default.yaml', is_active: true },
    { name: longName, is_active: false, subscription: { managed: true, enabled: true, interval_hours: 12, warnings: [] } },
  ] }));
  await page.route('**/api/mihomo/backups?*', r => r.fulfill({ json: [
    { profile: 'default.yaml', filename: 'default_20261207_100000.yaml', created_at: '2026-12-07T10:00:00' },
  ] }));
  await page.route('**/api/mihomo/profiles/synthetic', async r => {
    calls.push({ method: r.request().method(), path: '/api/mihomo/profiles/synthetic' });
    await r.fulfill(saveMode === 'error' ? {
      status: 422, json: { error: 'Балансировщик использует leastLoad.', field: 'approximate', hint: 'Разрешите приближённый перенос или выберите нативный Mihomo YAML.' },
    } : { json: { ok: true, subscription: { has_dns: true, warnings: ['Synthetic conversion warning'] } } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
  const measurements = [];
  async function shot(name, locator) {
    await settleAnimations(locator);
    await page.screenshot({ path: path.join(dir, `${viewport.width}-${name}.png`), animations: 'disabled' });
    measurements.push(await locator.evaluate((el, name) => {
      const r = el.getBoundingClientRect();
      const body = el.querySelector('.xk-mihomo-wizard-content') || el;
      return { name, width: innerWidth, height: innerHeight, bounds: { x: r.x, y: r.y, width: r.width, height: r.height },
        pageOverflow: document.documentElement.scrollWidth > innerWidth + 1,
        overflow: el.scrollWidth > el.clientWidth + 1, scrollHeight: body.scrollHeight, clientHeight: body.clientHeight,
        focusedId: document.activeElement?.id || '', closeSize: (() => { const c = el.querySelector('[data-profile-wizard="close"]'); return c ? { width: c.offsetWidth, height: c.offsetHeight } : null; })() };
    }, name));
  }
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await shot('node-source', page.locator('#mihomo-import-modal'));
  await page.keyboard.press('Escape');
  await clickMihomoEditorAction(page, 'mihomo-hwid-sub-btn');
  await shot('hwid-source', page.locator('#mihomo-hwid-modal'));
  await page.keyboard.press('Escape');
  await clickMihomoEditorAction(page, 'mihomo-profile-menu-btn');
  const wizard = page.locator('#mihomo-profile-wizard');
  await expect(wizard).toBeVisible();
  await shot('source', wizard);
  await wizard.getByRole('button', { name: 'Продолжить', exact: true }).click();
  await expect(wizard.getByLabel('Ссылка подписки', { exact: true })).toHaveAttribute('aria-invalid', 'true');
  await shot('required-error', wizard);
  await wizard.getByLabel('Ссылка подписки', { exact: true }).fill('https://provider.example.com/synthetic');
  await wizard.getByText('Дополнительные настройки', { exact: true }).click();
  await wizard.getByLabel('User-Agent', { exact: true }).selectOption('custom');
  await wizard.getByLabel('Значение User-Agent', { exact: true }).fill('Synthetic Client/1.0');
  await shot('advanced', wizard);
  await wizard.getByRole('button', { name: 'Продолжить', exact: true }).click();
  await wizard.getByLabel('Имя профиля', { exact: true }).fill('synthetic');
  await shot('save', wizard);
  await wizard.getByRole('button', { name: 'Создать профиль', exact: true }).click();
  await expect(wizard.locator('[data-profile-wizard="repair"]')).toBeVisible();
  await shot('conversion-error', wizard);
  await wizard.locator('[data-profile-wizard="repair"]').click();
  await wizard.getByLabel('Разрешить приближённый перенос правил и балансировки').check();
  await wizard.getByRole('button', { name: 'Продолжить', exact: true }).click();
  saveMode = 'success';
  await wizard.getByRole('button', { name: 'Создать профиль', exact: true }).click();
  await expect(wizard.locator('[data-profile-step="done"]')).toBeVisible();
  await shot('done-dns', wizard);
  await wizard.getByRole('button', { name: 'Закрыть мастер', exact: true }).click();
  await page.locator('#mihomo-profiles-link').click();
  await expect(page.locator('#mihomo-profiles-list')).toContainText(longName);
  const longRow = page.locator('#mihomo-profiles-list tr').filter({ hasText: longName });
  await longRow.scrollIntoViewIfNeeded();
  await expect(longRow).toBeInViewport();
  await shot('profiles-long-name', page.locator('#mihomo-profiles-panel'));
  // Desktop Chromium cannot emulate a real IME: short viewport is an explicit proxy.
  if (viewport.width < 400) {
    await page.locator('#mihomo-new-profile-btn').click();
    await page.setViewportSize({ width: viewport.width, height: 440 });
    await wizard.getByLabel('Ссылка подписки', { exact: true }).focus();
    await shot('short-viewport-focused', wizard);
  }
  expect(blocked).toEqual([]);
  expect(calls).toHaveLength(2);
  fs.writeFileSync(path.join(dir, `${viewport.width}-measurements.json`), JSON.stringify({ viewport, mocks: true, calls, blocked, measurements }, null, 2) + '\n');
});
});
