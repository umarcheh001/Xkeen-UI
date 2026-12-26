import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { groupsPayload, statusPayload } from './mihomo_clash_groups_support.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1, locale: 'ru-RU' });

test('panel menu aligns the last operation with the update column', async ({ page }, testInfo) => {
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-theme', 'dark');
    localStorage.setItem('xkeen-liquid-glass', '1');
  });
  await page.goto('/');
  const menu = page.locator('#xk-mihomo-panel-menu');
  const activity = menu.locator('#last-load');
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
  await settleAnimations(menu);
  await page.evaluate(() => {
    window.updateLastActivity('loaded', 'Mihomo', 'default.yaml');
    const badge = document.querySelector('#xk-mihomo-panel-menu [data-xk-modules-update-badge]');
    badge.hidden = false;
    badge.textContent = 'Обновление';
  });
  if (await activity.getAttribute('aria-expanded') === 'true') await activity.click();
  for (const width of [393, 320]) {
    await page.setViewportSize({ width, height: 850 });
    await settleAnimations(menu);
    await expect(menu).toBeVisible();
    await expect.poll(() => menu.evaluate(el => {
      const rect = sel => el.querySelector(sel).getBoundingClientRect();
      const modules = rect('.xk-header-btn-modules');
      const badge = rect('[data-xk-modules-update-badge]');
      const last = rect('#last-load');
      return Math.max(Math.abs(last.left - modules.left), Math.abs(last.right - modules.right),
        badge.bottom - modules.bottom, badge.right - modules.right, el.scrollWidth - el.clientWidth);
    })).toBeLessThanOrEqual(1);
    await page.screenshot({ path: testInfo.outputPath(`panel-menu-${width}.png`), animations: 'disabled' });
  }
  await activity.click();
  await expect(activity).toHaveAttribute('aria-expanded', 'true');
  await expect(activity.locator('.last-load-chip__body')).toBeVisible();
});

async function openSettings(page) {
  await page.route('**/api/capabilities', route => route.fulfill({ json: {
    websocket: false, terminal: { pty: false },
    moduleRegistry: { effective_module_ids: ['core', 'tool.editor', 'engine.xray', 'engine.mihomo'] },
    editor: { variant: 'full', capabilities: ['codemirror', 'monaco', 'diff'] }, modules: {},
  } }));
  await page.goto('/');
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
  await page.locator('#ui-settings-open-btn').click();
  await expect(page.locator('#ui-settings-status')).toHaveText('Готово.');
}

test('Liquid Glass is a browser preference for the mobile panel', async ({ page }) => {
  await page.addInitScript(() => {
    if (!localStorage.getItem('xkeen-theme')) localStorage.setItem('xkeen-theme', 'dark');
  });
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', route => {
    const payload = groupsPayload();
    payload.groups[0].icon = '';
    return route.fulfill({ json: payload });
  });
  const root = page.locator('html');
  const header = page.locator('.panel-header-shell');
  const menu = page.locator('#xk-mihomo-panel-menu');
  const trigger = page.locator('[aria-controls="xk-mihomo-panel-menu"]');
  const toggle = menu.getByRole('switch', { name: 'Liquid Glass' });
  const card = page.locator('.xk-mihomo-group[data-group-name="AUTO"]');

  async function openPanelMenu() {
    await expect(async () => {
      if (await menu.isHidden()) await trigger.click();
      await settleAnimations(menu);
      await expect(toggle).toBeVisible({ timeout: 500 });
    }).toPass({ timeout: 7000 });
  }

  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(card).toBeVisible();
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute('content', '#14171c');
  await openPanelMenu();
  await expect(toggle).not.toBeChecked();

  await menu.getByText('Liquid Glass', { exact: true }).tap();
  await expect(toggle).toBeChecked();
  await expect(root).toHaveAttribute('data-xk-liquid-glass', '');
  await expect(root).toHaveAttribute('data-theme', 'dark');
  await expect(header).toHaveCSS('background-image', /linear-gradient/);
  await expect(card).toHaveCSS('background-image', /linear-gradient/);

  await menu.getByRole('button', { name: 'Переключить тему' }).tap();
  await expect(root).toHaveAttribute('data-theme', 'light');
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute('content', '#ffffff');
  await expect(card).toHaveCSS('background-color', 'rgb(247, 247, 249)');
  await page.reload();
  await selectPanelView(page, 'mihomo');
  await expect(card).toBeVisible();
  await openPanelMenu();
  await expect(toggle).toBeChecked();
  await expect(root).toHaveAttribute('data-theme', 'light');
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute('content', '#ffffff');

  await page.setViewportSize({ width: 1100, height: 850 });
  await trigger.click();
  await expect(menu).toBeVisible();
  await expect(toggle).toBeHidden();
  await expect(header).toHaveCSS('background-image', 'none');

  for (const viewport of [{ width: 860, height: 390 }, { width: 320, height: 650 }]) {
    await page.setViewportSize(viewport);
    await openPanelMenu();
    await expect(toggle).toBeChecked();
    const box = await menu.boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(viewport.width + 1);
  }
  await toggle.focus();
  await toggle.press('Space');
  await expect(toggle).not.toBeChecked();
  await expect(root).not.toHaveAttribute('data-xk-liquid-glass', '');
  await page.reload();
  await expect(root).not.toHaveAttribute('data-xk-liquid-glass', '');
});

test('the saved Liquid Glass preference follows mobile navigation and sign-out', async ({ page, context }) => {
  await page.goto('/');
  await page.evaluate(() => {
    localStorage.setItem('xkeen-theme', 'dark');
    localStorage.setItem('xkeen-liquid-glass', '1');
  });
  for (const path of ['/modules', '/devtools']) {
    await page.goto(path);
    await expect(page.locator('.xk-page-header')).toHaveCSS('background-image', /linear-gradient/);
    await expect(page.locator('#theme-toggle-btn')).toHaveCSS('background-image', /linear-gradient/);
  }
  await context.clearCookies();
  await page.goto('/login');
  const card = page.locator('.auth-card');
  const input = page.getByLabel('Логин');
  const submit = page.getByRole('button', { name: 'Войти' });
  await expect(card).toHaveCSS('background-image', /linear-gradient/);
  await expect(input).toHaveCSS('background-image', /linear-gradient/);
  await expect(submit).toHaveCSS('background-image', /linear-gradient/);
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute('content', '#14171c');
  await page.evaluate(() => localStorage.setItem('xkeen-liquid-glass', '0'));
  await page.reload();
  await expect(card).toHaveCSS('background-image', 'none');
  await expect(submit).toHaveCSS('background-image', 'none');
});

test('Liquid Glass centers the mobile settings section picker in its frame', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openSettings(page);
  const modal = page.locator('#ui-settings-modal');
  const row = modal.locator('.xk-ui-settings-mobile-nav');
  await row.locator('select').selectOption('editor');
  await expect(page.locator('html')).toHaveAttribute('data-xk-liquid-glass', '');

  for (const [theme, width] of [['dark', 393], ['light', 320]]) {
    await page.setViewportSize({ width, height: 708 });
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    await settleAnimations(modal);
    const { top, bottom, gap } = await row.evaluate(el => {
      const frame = el.getBoundingClientRect();
      const picker = el.querySelector('select').getBoundingClientRect();
      const sections = el.parentElement.querySelector('.xk-ui-settings-sections').getBoundingClientRect();
      return { top: picker.top - frame.top, bottom: frame.bottom - picker.bottom, gap: sections.top - frame.bottom };
    });
    expect(top).toBeCloseTo(bottom, 0);
    expect(gap).toBeGreaterThan(0);
  }
});

for (const theme of ['dark', 'light']) {
  test(`mobile UI settings show one section with reachable navigation in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await openSettings(page);
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    const modal = page.locator('#ui-settings-modal');
    const picker = modal.locator('#ui-settings-section-picker');
    const keys = await picker.locator('option').evaluateAll(options => options.map(option => option.value));
    expect(keys).toContain('scrolling');
    expect(keys).toContain('resources');
    expect(keys).toEqual(['scrolling', 'editor', 'resources', 'logs', 'routing', 'mihomo', 'auth']);
    await expect(modal.locator('#ui-settings-close-btn')).toBeFocused();
    for (const viewport of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(viewport);
      await settleAnimations(modal);
      await expect(modal.locator('#ui-settings-nav')).toBeHidden();
      for (const key of keys) {
        await picker.selectOption(key);
        await expect(modal.locator('.xk-ui-settings-section:visible')).toHaveCount(1);
        await expect(modal.locator(`#ui-settings-section-${key}`)).toBeVisible();
        const layout = await modal.evaluate(el => {
          const rect = selector => el.querySelector(selector).getBoundingClientRect().toJSON();
          const selectors = ['.modal-content', '.modal-body', '.xk-ui-settings-mobile-nav', '.xk-ui-settings-shell', '.xk-ui-settings-sections', '.xk-ui-settings-section', '.xk-ui-settings-item', '.xk-ui-settings-item-copy', '.xk-ui-settings-input', '.xk-ui-settings-select', '.xk-ui-settings-actions'];
          return { frame: rect('.modal-content'), header: rect('.modal-header'), picker: rect('#ui-settings-section-picker'),
            content: rect('.xk-ui-settings-sections'), close: rect('.modal-close'), scrollTop: el.querySelector('.xk-ui-settings-sections').scrollTop,
            overflowing: selectors.filter(selector => [...el.querySelectorAll(selector)].some(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1)),
          };
        });
        expect(layout.overflowing).toEqual([]);
        expect(layout.frame.y).toBeGreaterThanOrEqual(0);
        expect(layout.frame.bottom).toBeLessThanOrEqual(viewport.height + 1);
        expect(layout.picker.top).toBeGreaterThanOrEqual(layout.header.bottom);
        expect(layout.picker.height).toBeGreaterThanOrEqual(40);
        expect(layout.picker.bottom).toBeLessThanOrEqual(layout.content.top + 1);
        expect(layout.close.bottom).toBeLessThanOrEqual(viewport.height);
        expect(layout.content.height).toBeGreaterThan(100);
        expect(layout.scrollTop).toBe(0);
        if (viewport.width === 393 && ['editor', 'scrolling', 'resources'].includes(key)) {
          await modal.screenshot({ path: testInfo.outputPath(`settings-${key}-${theme}.png`) });
        }
        await modal.locator('.xk-ui-settings-sections').evaluate(el => { el.scrollTop = el.scrollHeight; });
        await expect(picker).toHaveValue(key);
        await expect(modal.locator(`#ui-settings-nav-btn-${key}`)).toHaveAttribute('aria-current', 'true');
      }
    }
    await picker.selectOption('editor');
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(picker).toBeHidden();
    await expect(modal.locator('#ui-settings-nav')).toBeVisible();
    await expect(modal.locator('.xk-ui-settings-section:visible')).toHaveCount(keys.length);
    await page.setViewportSize({ width: 393, height: 850 });
    await expect(modal.locator('.xk-ui-settings-section:visible')).toHaveCount(1);
    await modal.locator('#ui-settings-close-btn').click();
    await expect(modal).toBeHidden();
  });
}

test('mobile settings save values and keep controls visible above the keyboard', async ({ page }) => {
  await openSettings(page);
  const modal = page.locator('#ui-settings-modal');
  const picker = modal.locator('#ui-settings-section-picker');
  await picker.selectOption('resources');
  const budget = modal.locator('[data-ui-settings-control="runtime-memory-budget"]');
  await budget.selectOption('128');
  await expect(modal.locator('#ui-settings-status')).toHaveText('Сохранено.');
  await modal.locator('#ui-settings-close-btn').click();
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
  await page.locator('#ui-settings-open-btn').click();
  await expect(budget).toHaveValue('128');
  await picker.selectOption('editor');
  await modal.locator('[data-ui-settings-control="editor-codemirror-font-scale"]').focus();
  await page.evaluate(() => {
    Object.defineProperty(window.visualViewport, 'height', { configurable: true, value: 400 });
    Object.defineProperty(window.visualViewport, 'offsetTop', { configurable: true, value: 65 });
    window.visualViewport.dispatchEvent(new Event('resize'));
  });
  await settleAnimations(modal);
  const frame = await modal.locator('.modal-content').boundingBox();
  expect(frame.y).toBeCloseTo(71, 0);
  expect(frame.height).toBeCloseTo(388, 0);
  const close = await modal.locator('.modal-close').boundingBox();
  expect(close.y).toBeGreaterThanOrEqual(65);
  expect(close.y + close.height).toBeLessThanOrEqual(465);
  await picker.selectOption('scrolling');
  await expect(modal.locator('#ui-settings-section-scrolling')).toBeVisible();
  await modal.locator('#ui-settings-close-btn').click();
  await expect(modal).toBeHidden();
});

test('mobile UI settings keep numeric controls compact in Liquid Glass mode', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-theme', 'dark');
    localStorage.setItem('xkeen-liquid-glass', '1');
  });
  await openSettings(page);

  const modal = page.locator('#ui-settings-modal');
  const picker = modal.locator('#ui-settings-section-picker');
  await expect(modal.locator('.xk-ui-settings-modal-content')).toHaveCSS('background-image', /linear-gradient/);
  await expect(modal.locator('.xk-ui-settings-shell')).toHaveCSS('border-top-width', '1px');

  await picker.selectOption('editor');
  const input = modal.locator('#ui-settings-section-editor .xk-ui-settings-item-number .xk-ui-settings-input').first();
  await expect(input).toBeVisible();
  await expect(input).toHaveCSS('height', '34px');
  await expect(input).toHaveCSS('background-image', /linear-gradient/);
  const box = await input.boundingBox();
  expect(box.width).toBeLessThanOrEqual(98);
  expect(box.height).toBeLessThanOrEqual(35);
});
