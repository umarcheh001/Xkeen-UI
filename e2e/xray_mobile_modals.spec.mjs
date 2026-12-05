import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const sizes = [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }];
const uuid = '11111111-1111-4111-8111-111111111111';
const link = `vless://${uuid}@very-long-server-hostname.example.test:443?type=tcp&security=tls#mobile`;

async function openXray(page, theme) {
  const payload = { ok: true, file: '04_outbounds.json', config: { outbounds: [] }, text: '{"outbounds":[]}', url: '' };
  await page.route('**/api/outbounds', r => r.fulfill({ json: payload }));
  await page.route('**/api/outbounds?*', r => r.fulfill({ json: payload }));
  await page.route('**/api/xray/outbounds/nodes**', r => r.fulfill({ json: { ok: true, nodes: [] } }));
  await page.goto('/');
  await selectPanelView(page, 'routing');
  await expect(page.locator('#view-routing')).toHaveClass(/xk-routing-mobile-ready/);
  await page.locator('[data-routing-mobile-tab="outbounds"]').click();
  await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
}

test('Xray routing wizards keep stacked steps inside the scrolling body on a phone', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.route('**/api/xray/outbound-tags**', r => r.fulfill({ json: { ok: true, tags: ['proxy-a', 'proxy-b', 'direct'] } }));
  await openXray(page, 'dark');
  await page.locator('[data-routing-mobile-tab="rules"]').click();
  for (const size of sizes) {
    await page.setViewportSize(size);
    for (const [button, id, panels] of [
      ['routing-balancer-quick-btn', 'routing-balancer-quick-modal', '.xk-qb-panel'],
      ['routing-forced-rules-btn', 'routing-forced-rules-modal', '.xk-forced-wizard-panel'],
    ]) {
      await page.locator(`#${button}`).click();
      const modal = page.locator(`#${id}`);
      await expect(modal).toBeVisible();
      await checkWorkbench(page, modal, panels);
      if (size.width === 393) await modal.screenshot({ path: testInfo.outputPath(`${id}.png`) });
      await modal.locator('.modal-close').click();
      await expect(modal).toBeHidden();
    }
  }
});

async function checkWorkbench(page, modal, panels) {
  await settleAnimations(modal);
  const layout = await modal.evaluate((el, panels) => {
    const body = el.querySelector('.modal-body');
    const frame = el.querySelector('.modal-content').getBoundingClientRect();
    const header = el.querySelector('.modal-header').getBoundingClientRect();
    const footer = el.querySelector('.modal-actions').getBoundingClientRect();
    const bodyBox = body.getBoundingClientRect();
    const steps = [...el.querySelectorAll(panels)].map(panel => {
      const box = panel.getBoundingClientRect();
      return { box: box.toJSON(), childrenFit: [...panel.children].filter(child => child.getBoundingClientRect().height).every(child => {
        const childBox = child.getBoundingClientRect();
        return childBox.top >= box.top - 1 && childBox.bottom <= box.bottom + 1;
      }), scrolling: panel.scrollHeight > panel.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(panel).overflowY) };
    });
    return { frame: frame.toJSON(), header: header.toJSON(), footer: footer.toJSON(), body: bodyBox.toJSON(), overflow: body.scrollWidth > body.clientWidth + 1, steps };
  }, panels);
  const viewport = page.viewportSize();
  expect(layout.frame.left).toBeGreaterThanOrEqual(0);
  expect(layout.frame.top).toBeGreaterThanOrEqual(0);
  expect(layout.frame.right).toBeLessThanOrEqual(viewport.width + 1);
  expect(layout.frame.bottom).toBeLessThanOrEqual(viewport.height + 1);
  expect(layout.header.bottom).toBeLessThanOrEqual(layout.body.top + 1);
  expect(layout.body.bottom).toBeLessThanOrEqual(layout.footer.top + 1);
  expect(layout.body.height).toBeGreaterThan(80);
  expect(layout.overflow).toBe(false);
  expect(layout.steps).toHaveLength(2);
  expect(layout.steps.every(step => step.childrenFit && !step.scrolling)).toBe(true);
  expect(layout.steps[0].box.bottom).toBeLessThanOrEqual(layout.steps[1].box.top + 1);
}

for (const theme of ['dark', 'light']) {
  test(`Xray generator and pool keep their steps and actions separate on a phone in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await openXray(page, theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await page.locator('#outbounds-build-btn').click();
      const generator = page.locator('#outbounds-generator-modal');
      await expect(generator).toBeVisible();
      await checkWorkbench(page, generator, '.xk-gen-panel');
      await page.locator('#outbounds-gen-proto').selectOption('vless');
      await page.locator('#outbounds-gen-type').selectOption('tcp');
      await page.locator('#outbounds-gen-security').selectOption('tls');
      await page.locator('#outbounds-gen-host').fill('very-long-server-hostname.example.test');
      await page.locator('#outbounds-gen-port').fill('443');
      await page.locator('#outbounds-gen-uuid').fill(uuid);
      if (!await generator.locator('#outbounds-gen-advanced').evaluate(el => el.open)) {
        await generator.locator('#outbounds-gen-advanced > summary').click();
      }
      await page.locator('#outbounds-gen-sni').fill('very-long-server-hostname.example.test');
      await page.locator('#outbounds-gen-generate-btn').click();
      await expect(page.locator('#outbounds-gen-preview')).toHaveValue(/^vless:\/\//);
      await checkWorkbench(page, generator, '.xk-gen-panel');
      if (size.width === 393) {
        await generator.locator('.modal-body').evaluate(el => el.scrollTop = 0);
        await generator.screenshot({ path: testInfo.outputPath(`generator-form-${theme}.png`) });
        await page.locator('#outbounds-gen-preview').scrollIntoViewIfNeeded();
        await generator.screenshot({ path: testInfo.outputPath(`generator-result-${theme}.png`) });
      }
      await page.locator('#outbounds-gen-insert-btn').click();
      await expect(generator).toBeHidden();
      await expect(page.locator('#outbounds-url')).toHaveValue(/^vless:\/\//);

      await page.locator('#outbounds-pool-btn').click();
      const pool = page.locator('#outbounds-pool-modal');
      await expect(pool).toBeVisible();
      await checkWorkbench(page, pool, '.xk-pool-panel');
      await page.locator('#outbounds-pool-input').fill(`mobile | ${link}\nsecond | ${link}`);
      await page.locator('#outbounds-pool-add-btn').click();
      await expect(page.locator('#outbounds-pool-tbody tr')).toHaveCount(2);
      await checkWorkbench(page, pool, '.xk-pool-panel');
      await expect(page.locator('#outbounds-pool-save-btn')).toBeEnabled();
      if (size.width === 393) {
        await pool.locator('.modal-body').evaluate(el => el.scrollTop = 0);
        await pool.screenshot({ path: testInfo.outputPath(`pool-source-${theme}.png`) });
        await page.locator('#outbounds-pool-tbody tr').last().scrollIntoViewIfNeeded();
        await pool.screenshot({ path: testInfo.outputPath(`pool-result-${theme}.png`) });
      }
      await page.locator('#outbounds-pool-close-btn').click();
      await expect(pool).toBeHidden();
    }
  });
}
