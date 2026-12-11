import { test, expect, selectPanelView, settleAnimations as settle } from './fixtures.mjs';
import { statusPayload, groupsPayload } from './mihomo_clash_groups_support.mjs';

async function readyMihomo(page) {
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.route('**/api/mihomo/clash/diagnostics/traffic**', r => r.fulfill({ json: {
    ok: true, summary: {}, devices: [], routes: [], series: [], quality: {}, collection: {},
  } }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('.xk-mihomo-group[data-group-name="AUTO"]')).toBeVisible();
}

test('modal motion keeps rapid close/reopen, focus and geometry correct', async ({ page }) => {
  await readyMihomo(page);
  await page.evaluate(() => { void window.XKeen.ui.confirm({ title: 'Проверка движения', message: 'Диалог', okText: 'Готово' }); });
  const modal = page.locator('#confirm-modal');
  const content = modal.locator('.modal-content');
  await expect(modal).toBeVisible();
  await expect.poll(() => content.evaluate(e => e.getAnimations().length)).toBeGreaterThan(0);
  await settle(modal);
  const closed = await modal.evaluate(element => {
    window.XKeen.ui.modal.close(element);
    return { hidden: element.classList.contains('hidden'), open: window.XKeen.ui.modal.isOpen(element) };
  });
  expect(closed).toEqual({ hidden: true, open: false });
  await expect(modal).toHaveAttribute('inert', '');
  await page.evaluate(() => { void window.XKeen.ui.confirm({ title: 'Повторное открытие', message: 'Диалог', okText: 'Готово' }); });
  await expect(modal).toBeVisible();
  await expect(modal).not.toHaveAttribute('inert');
  await settle(modal);
  const geometry = await content.evaluate(element => {
    const r = element.getBoundingClientRect();
    return { fits: r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight, translate: getComputedStyle(element).translate, scale: getComputedStyle(element).scale };
  });
  expect(geometry).toEqual({ fits: true, translate: 'none', scale: 'none' });
  await page.keyboard.press('Escape');
  await expect(modal).toBeHidden();
  await expect(page.locator('body')).not.toHaveClass(/modal-open/);
});

for (const width of [1440, 393]) {
  test(`native selectors, disclosures and workspace tabs animate at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await readyMihomo(page);
    await page.locator('#mihomo-clash-tab-diagnostics').click();
    const panel = page.locator('#mihomo-clash-panel-diagnostics');
    await expect(panel).toBeVisible();
    await settle(panel);
    const select = page.locator('#mihomo-clash-traffic-range');
    await expect(select).toHaveCSS('appearance', 'base-select');
    await select.click();
    expect(await select.evaluate(e => e.matches(':open'))).toBe(true);
    await page.screenshot({ path: test.info().outputPath(`selector-${width}.png`) });
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    await expect(select).toHaveValue('7d');
    expect(await select.evaluate(e => e.matches(':open'))).toBe(false);

    const details = page.locator('#mihomo-clash-traffic-quality-details');
    await details.evaluate(e => { e.open = true; });
    await settle(details);
    await expect.poll(() => details.evaluate(e => getComputedStyle(e, '::details-content').overflow)).toBe('visible');
    const openHeight = await details.evaluate(e => e.getBoundingClientRect().height);
    await details.locator('summary').click();
    expect(await details.evaluate(e => e.open)).toBe(false);
    await settle(details);
    expect(await details.evaluate(e => e.getBoundingClientRect().height)).toBeLessThan(openHeight);
    await details.locator('summary').click();
    await details.locator('summary').click();
    await details.locator('summary').click();
    await settle(details);
    expect(await details.evaluate(e => e.open)).toBe(true);
    expect(await details.evaluate(e => e.getBoundingClientRect().height)).toBeCloseTo(openHeight, 0);
    expect(await details.evaluate(e => getComputedStyle(e, '::details-content').overflow)).toBe('visible');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

test('group picker animates once, keeps search usable and closes on Escape', async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 850 });
  await readyMihomo(page);
  const motion = await page.evaluate(() => {
    const group = document.querySelector('.xk-mihomo-group[data-group-name="AUTO"]');
    const origin = group.getBoundingClientRect();
    group.querySelector('.xk-mihomo-group-head').click();
    const picker = document.querySelector('dialog.xk-mihomo-picker-popover');
    const animation = picker.getAnimations()[0];
    animation.pause();
    animation.currentTime = 0;
    const first = picker.getBoundingClientRect();
    animation.play();
    return { width: first.width, height: first.height, originWidth: origin.width, originHeight: origin.height };
  });
  const picker = page.locator('dialog.xk-mihomo-picker-popover');
  await expect(picker).toBeVisible();
  expect(motion.width).toBeCloseTo(motion.originWidth, 0);
  expect(motion.height).toBeCloseTo(motion.originHeight, 0);
  await settle(picker);
  await picker.locator('[data-mihomo-picker-search]').fill('node-a');
  await expect(picker.locator('[role="option"]')).toHaveCount(1);
  expect(await picker.evaluate(e => e.getAnimations().length)).toBe(0);
  await page.keyboard.press('Escape');
  await expect(picker).toHaveCount(0);
  await expect(page.locator('.xk-mihomo-group[data-group-name="AUTO"] .xk-mihomo-picker-trigger')).toBeFocused();
});

test('group expansion settles at its natural height after repeated toggles', async ({ page }) => {
  await readyMihomo(page);
  const group = page.locator('.xk-mihomo-group[data-group-name="AUTO"]');
  const header = group.locator('.xk-mihomo-group-head');
  const initial = await header.getAttribute('aria-expanded');
  await header.click();
  expect(await header.getAttribute('aria-expanded')).not.toBe(initial);
  expect(await group.evaluate(e => e.getAnimations().length)).toBeGreaterThan(0);
  await settle(group);
  await page.evaluate(() => {
    for (let i = 0; i < 4; i++) document.querySelector('.xk-mihomo-group[data-group-name="AUTO"] .xk-mihomo-group-head').click();
  });
  await settle(group);
  expect(await header.getAttribute('aria-expanded')).not.toBe(initial);
  expect(await group.evaluate(e => e.getAnimations().length)).toBe(0);
});

test('Xray card collapse reverses from the rendered height and releases the body', async ({ page }) => {
  await page.goto('/');
  await selectPanelView(page, 'routing');
  const header = page.locator('#routing-help-header');
  const body = page.locator('#routing-help-body');
  await header.click();
  await expect(header).toHaveAttribute('aria-expanded', 'true');
  await settle(body);
  await body.locator('a').first().focus();

  const motion = await header.evaluate((element) => {
    const panel = document.getElementById(element.getAttribute('aria-controls'));
    const height = () => panel.getBoundingClientRect().height;
    const full = height();
    element.click();
    const closing = panel.getAnimations().find(animation => animation.constructor.name === 'Animation');
    closing.pause();
    closing.currentTime = closing.effect.getTiming().duration / 3;
    const intermediate = height();
    const inert = panel.inert && document.activeElement === element;
    element.click();
    const opening = panel.getAnimations().find(animation => animation.constructor.name === 'Animation');
    opening.pause();
    opening.currentTime = 0;
    const reversed = height();
    opening.play();
    return { full, intermediate, inert, reversed };
  });
  expect(motion.intermediate).toBeGreaterThan(0);
  expect(motion.intermediate).toBeLessThan(motion.full);
  expect(motion.reversed).toBeCloseTo(motion.intermediate, 0);
  expect(motion.inert).toBe(true);
  await settle(body);
  expect(await body.evaluate(element => ({ height: element.getBoundingClientRect().height, animations: element.getAnimations().length })))
    .toEqual({ height: motion.full, animations: 0 });

  await header.focus();
  await page.keyboard.press('Space');
  await expect(header).toHaveAttribute('aria-expanded', 'false');
  await expect(body).toBeHidden();
});

for (const width of [1440, 393]) {
  test(`Xray editor folds and opens with its viewport height at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('/');
    await selectPanelView(page, 'routing');
    const header = page.locator('#routing-header');
    const body = page.locator('#routing-body');
    await expect(header).toHaveAttribute('data-xkeen-wired', '1');
    await expect(body.locator('.cm-editor, .monaco-editor').first()).toBeVisible();

    const closed = await header.evaluate(element => {
      const panel = element.nextElementSibling;
      const height = panel.getBoundingClientRect().height;
      element.click();
      return { height, expanded: element.getAttribute('aria-expanded'), moving: panel.getAnimations().length > 0 };
    });
    expect(closed).toMatchObject({ expanded: 'false', moving: true });
    await expect(body).toBeHidden();
    await header.press('Enter');
    await expect(header).toHaveAttribute('aria-expanded', 'true');
    await settle(body);
    expect(await body.evaluate(element => element.getBoundingClientRect().height)).toBeCloseTo(closed.height, 0);
  });
}

test('reduced motion makes dialogs and disclosure changes immediate', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await readyMihomo(page);
  await page.evaluate(() => { void window.XKeen.ui.confirm({ title: 'Без движения', message: 'Диалог' }); });
  const modal = page.locator('#confirm-modal');
  await expect(modal).toBeVisible();
  expect(await modal.evaluate(e => e.getAnimations({ subtree: true }).filter(a => a.constructor.name === 'Animation').length)).toBe(0);
  await page.locator('#confirm-modal-close-btn').click();
  await expect(modal).toBeHidden();
  await selectPanelView(page, 'routing');
  const state = await page.locator('#routing-help-header').evaluate(element => {
    element.click();
    const panel = element.nextElementSibling;
    const open = panel.offsetHeight > 0;
    element.click();
    return { open, height: panel.offsetHeight, animations: panel.getAnimations().length };
  });
  expect(state).toEqual({ open: true, height: 0, animations: 0 });
});
