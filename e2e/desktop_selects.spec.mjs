import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

async function checkSelect(select, { compact = false } = {}) {
  await expect(select).toBeVisible();
  const style = await select.evaluate(el => {
    const css = getComputedStyle(el);
    const context = document.createElement('canvas').getContext('2d');
    context.font = css.font;
    const available = el.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
    return {
      display: css.display, align: css.alignItems,
      arrows: (css.backgroundImage.match(/data:image\/svg\+xml/g) || []).length,
      size: css.backgroundSize, positionY: css.backgroundPositionY,
      native: getComputedStyle(el, '::picker-icon').display,
      paddingDifference: Math.abs(parseFloat(css.paddingTop) - parseFloat(css.paddingBottom)),
      textFits: context.measureText(el.selectedOptions[0].label).width <= available + 1,
    };
  });
  expect(style.display).toMatch(/^(inline-)?flex$/);
  expect(style.align).toBe('center');
  expect(style.arrows).toBe(1);
  expect(style.native).toBe('none');
  expect(style.size).toBe('14px 14px');
  expect(style.positionY).toBe('50%');
  expect(style.paddingDifference).toBeLessThanOrEqual(1);
  if (compact) expect(style.textFits).toBe(true);
  if (await select.isDisabled()) return;
  await select.click();
  expect(await select.evaluate(el => el.matches(':open'))).toBe(true);
  await select.locator('option:checked').click();
  expect(await select.evaluate(el => el.matches(':open'))).toBe(false);
}

for (const theme of ['dark', 'light']) {
  test(`desktop selects center their values and show one chevron in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    page.setDefaultTimeout(15_000);
    const outbounds = { ok: true, file: '04_outbounds.json', config: { outbounds: [] }, text: '{"outbounds":[]}', url: '' };
    await page.route('**/api/outbounds', route => route.fulfill({ json: outbounds }));
    await page.route('**/api/outbounds?*', route => route.fulfill({ json: outbounds }));
    await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: {
      ...statusPayload(), capabilities: { ...statusPayload().capabilities, runtime_mode_switch: true },
    } }));
    await page.route('**/api/mihomo/clash/proxy-groups', route => route.fulfill({ json: groupsPayload() }));
    await page.addInitScript(theme => localStorage.setItem('xkeen-theme', theme), theme);
    await page.goto('/');
    for (const width of [1280, 1920]) {
      await page.setViewportSize({ width, height: 960 });
      await selectPanelView(page, 'routing');
      const body = page.locator('#outbounds-body');
      if (!await body.isVisible()) await page.locator('#outbounds-header').click();
      await page.locator('#outbounds-url').fill('vless://11111111-1111-4111-8111-111111111111@example.test:443?type=tcp&security=tls#desktop');
      for (const id of ['outbounds-fragment-select', 'outbounds-proto', 'outbounds-type', 'outbounds-security']) {
        await checkSelect(page.locator(`#${id}`));
      }
      await page.locator('#outbounds-proto').click();
      await page.keyboard.press('ArrowDown');
      await page.keyboard.press('Enter');
      await expect(page.locator('#outbounds-proto')).not.toHaveValue('auto');
      if (width === 1920) await body.screenshot({ path: testInfo.outputPath(`xray-${theme}.png`) });

      await selectPanelView(page, 'files');
      for (const source of await page.locator('#view-files .fm-target-select').all()) {
        await checkSelect(source, { compact: true });
      }
      if (width === 1920) await page.locator('#fm-root').screenshot({ path: testInfo.outputPath(`files-${theme}.png`) });

      await selectPanelView(page, 'mihomo');
      await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').click();
      const menu = page.locator('#xk-mihomo-parameters-menu');
      await expect(menu).toBeVisible();
      await settleAnimations(menu);
      for (const id of ['mihomo-clash-groups-sort', 'mihomo-clash-latency-preset']) {
        await checkSelect(page.locator(`#${id}`));
      }
      for (const icon of await menu.locator('.xk-mihomo-select-field > .xk-disclosure-chevron').all()) await expect(icon).toBeHidden();
      if (width === 1920) await menu.screenshot({ path: testInfo.outputPath(`mihomo-${theme}.png`) });
      await page.keyboard.press('Escape');
    }
  });
}
