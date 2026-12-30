import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { mockPty, mockPtyCapabilities } from './pty_terminal_mock.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1, locale: 'ru-RU' });

async function mockCommands(page, updates = true) {
  await mockPtyCapabilities(page);
  await page.route('**/api/xkeen/command-capabilities', async route => route.fulfill({ json: { known: true,
    flags: await page.locator('.command-item[data-availability]').evaluateAll(items => items.map(item => item.dataset.flag)),
  } }));
  const installed = { xray: { installed: true, version: '26.11.10' }, mihomo: { installed: true, version: '1.19.34-r4' } };
  await page.route('**/api/cores/versions', route => route.fulfill({ json: { ok: true, cores: installed } }));
  await page.route('**/api/cores/updates*', route => route.fulfill({ json: { ok: true, checked_ts: 1796569080, installed,
    update_available: { xray: updates, mihomo: updates }, prerelease_update_available: { xray: updates, mihomo: updates },
    latest: Object.fromEntries(['xray', 'mihomo'].map(core => [core, { ok: true,
      stable: { tag: core === 'xray' ? 'v26.11.11' : 'v1.19.35', url: `https://example.test/${core}` },
      prerelease: { tag: 'alpha-8800161-extra-long-build-version', url: `https://example.test/${core}-pre`,
        install: { mode: 'direct_asset', supported: true, build_ids: ['alpha-8800161-extra-long-build-version'] } },
    }])),
  } }));
  await page.route('**/api/restart-log**', route => route.fulfill({ json: { lines: [] } }));
}

async function openCommands(page) {
  await page.goto('/');
  await selectPanelView(page, 'commands');
  await expect(page.locator('.command-item[data-flag="-i"]')).toHaveAttribute('data-availability', 'available');
}

for (const theme of ['dark', 'light']) {
  test(`mobile commands have compact actions and collapsed cores in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await mockCommands(page);
    await openCommands(page);
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    const view = page.locator('#view-commands');
    const toggle = view.locator('#commands-cores-toggle');
    const cores = view.locator('#commands-cores-content');
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    for (const size of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(size);
      await page.evaluate(glass => document.documentElement.toggleAttribute('data-xk-liquid-glass', glass), size.width !== 320);
      await toggle.scrollIntoViewIfNeeded();
      await expect(cores).toBeHidden();
      const header = await view.locator('.commands-header').evaluate(el => {
        const title = el.querySelector('h2').getBoundingClientRect();
        const action = [...el.querySelectorAll('.commands-title-action')].find(button => button.getBoundingClientRect().width).getBoundingClientRect();
        return { title: title.toJSON(), action: action.toJSON(), height: el.getBoundingClientRect().height };
      });
      expect(Math.abs(header.title.top + header.title.height / 2 - header.action.top - header.action.height / 2)).toBeLessThan(1);
      expect(header.action.height).toBeGreaterThanOrEqual(36);
      expect(header.height).toBeLessThan(125);
      await expect(view.locator('.command-group').first()).toBeInViewport();
      if (size.width === 393) await view.screenshot({ path: testInfo.outputPath(`commands-collapsed-${theme}.png`), style: '#toast-container { visibility: hidden }' });
      await toggle.tap();
      await expect(toggle).toHaveAttribute('aria-expanded', 'true');
      await expect(view.locator('#core-mihomo-prerelease-update-btn')).toBeVisible();
      await expect(view.locator('.core-update-action:visible')).toHaveCount(4);
      if (size.width === 393) {
        await expect(view.locator('.core-pill').first()).toHaveCSS('background-image', /linear-gradient/);
        await expect(view.locator('.command-group').first()).toHaveCSS('background-image', /linear-gradient/);
      }
      await settleAnimations(view);
      const layout = await toggle.evaluate(button => {
        const card = button.closest('.commands-card').getBoundingClientRect();
        const toggle = button.getBoundingClientRect();
        const firstCore = document.querySelector('.core-pill').getBoundingClientRect();
        const heading = document.querySelector('.commands-status-heading');
        return {
          left: toggle.left - card.left,
          right: card.right - toggle.right,
          coreOffset: firstCore.left - toggle.left,
          gap: firstCore.top - heading.querySelector('.commands-status-meta').getBoundingClientRect().bottom,
          divider: getComputedStyle(heading).borderBottomWidth,
        };
      });
      expect(layout.left).toBeGreaterThanOrEqual(10);
      expect(layout.right).toBeCloseTo(layout.left, 0);
      expect(layout.coreOffset).toBeCloseTo(0, 0);
      expect(layout.gap).toBeGreaterThanOrEqual(8);
      expect(layout.divider).toBe('0px');
      expect(await view.evaluate(el => [...el.querySelectorAll('.commands-card, .commands-header, .commands-status-panel, .core-pill, .core-release, #commands-body, .command-group, .command-item, .command-item-desc')]
        .every(node => !node.clientWidth || node.scrollWidth <= node.clientWidth + 1))).toBe(true);
      const sizes = await view.locator('.command-item-action').evaluateAll(buttons => buttons.map(button => button.getBoundingClientRect().height));
      expect(sizes.every(height => height >= 36)).toBe(true);
      if (size.width === 393) await view.screenshot({ path: testInfo.outputPath(`commands-expanded-${theme}.png`), style: '#toast-container { visibility: hidden }' });
      await view.locator('#cores-check-btn').tap();
      await expect(toggle).toHaveAttribute('aria-expanded', 'true');
      await expect(view.locator('#cores-check-btn')).toBeEnabled();
      await toggle.focus();
      await page.keyboard.press('Enter');
      await expect(cores).toBeHidden();
      const lastAction = view.locator('.command-item-action').last();
      await lastAction.scrollIntoViewIfNeeded();
      await expect(lastAction).toBeInViewport();
      await view.locator('.xk-jr-title').scrollIntoViewIfNeeded();
      await expect(view.locator('.xk-jr-title')).toBeInViewport();
    }
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(toggle).toBeHidden();
    await expect(cores).toBeVisible();
    await expect(cores).toHaveJSProperty('inert', false);
    expect(await view.locator('#commands-body').evaluate(el => getComputedStyle(el).gridTemplateColumns.split(' ').length)).toBe(3);
    await page.setViewportSize({ width: 393, height: 850 });
    await expect(cores).toBeHidden();
    await toggle.tap();
    await expect(cores).toBeVisible();
    await openCommands(page);
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await expect(cores).toBeHidden();
  });
}

test('mobile cores keep versions aligned when there is no update action', async ({ page }) => {
  await mockCommands(page, false);
  await openCommands(page);
  await page.locator('#commands-cores-toggle').tap();
  const release = page.locator('#core-xray-stable-release');
  await expect(release.locator('.core-latest')).toHaveText('v26.11.11');
  await expect(release.locator('button')).toBeHidden();
  const label = await release.locator('.core-release-kind').boundingBox();
  const version = await release.locator('.core-latest').boundingBox();
  expect(label.y + label.height / 2).toBeCloseTo(version.y + version.height / 2, 0);
  expect(version.x).toBeGreaterThan(label.x + label.width);
});

test('four panel utility sections dispatch their terminal actions separately', async ({ page }, testInfo) => {
  await mockCommands(page);
  const inputs = await mockPty(page);
  await openCommands(page);
  const utilities = page.locator('#view-commands .panel-utilities');
  await expect(utilities.locator('.command-group-count')).toHaveText('4');
  await expect(utilities.locator('h4')).toHaveText([
    'Диагностика системы', 'Накопители', 'Резервные копии', 'Проверка версий',
  ]);
  for (const width of [320, 393, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    await utilities.scrollIntoViewIfNeeded();
    if (width === 393 || width === 1440) {
      await utilities.screenshot({ path: testInfo.outputPath(`utilities-${width}.png`) });
    }
    expect(await utilities.locator('button').evaluateAll(nodes => nodes.every(node =>
      node.scrollWidth <= node.clientWidth + 1 && node.scrollHeight <= node.clientHeight + 1
      && node.getBoundingClientRect().height >= 36))).toBe(true);
  }
  await page.setViewportSize({ width: 393, height: 800 });
  await utilities.locator('h4').first().tap();
  expect(inputs.join('')).toBe('');
  for (const cmd of ['sysmon --support', 'device-locks --choose', 'backup-monitor --verify', 'version-check --offline']) {
    await utilities.locator(`[data-command="${cmd}"] button`).tap();
    await expect.poll(() => inputs.join('')).toContain(cmd + '\r');
    await page.locator('#terminal-btn-close').click();
    await expect(page.locator('#terminal-overlay')).toBeHidden();
  }
});

test('mobile commands run only from their action and the terminal button opens the shell', async ({ page }) => {
  await mockCommands(page);
  const inputs = await mockPty(page);
  await openCommands(page);
  const row = page.locator('.command-item[data-flag="-i"]');
  await row.locator('.command-item-desc').tap();
  expect(inputs.join('')).toBe('');
  await expect(page.locator('#terminal-overlay')).toBeHidden();
  await row.locator('.command-item-action').tap();
  await expect.poll(() => inputs.join('')).toContain('xkeen -i\r');
  await page.locator('#terminal-btn-close').click();
  await expect(page.locator('#terminal-overlay')).toBeHidden();
  await page.locator('#terminal-open-pty-btn').tap();
  await expect(page.locator('#terminal-overlay')).toBeVisible();
});

test('the mobile cores card reverses while moving and respects reduced motion', async ({ page }) => {
  await mockCommands(page);
  await openCommands(page);
  const toggle = page.locator('#commands-cores-toggle');
  const cores = page.locator('#commands-cores-content');
  await expect(toggle).toHaveAttribute('data-xk-wired', '1');
  await settleAnimations(page.locator('#view-commands'));

  const motion = await toggle.evaluate(button => {
    const panel = button.nextElementSibling;
    button.click();
    const opening = panel.getAnimations()[0];
    opening.pause();
    opening.currentTime = opening.effect.getTiming().duration / 2;
    const height = panel.offsetHeight;
    button.click();
    const closing = panel.getAnimations()[0];
    closing.pause();
    closing.currentTime = 0;
    const reversed = panel.offsetHeight;
    closing.play();
    return { height, reversed, inert: panel.inert };
  });
  expect(motion.height).toBeGreaterThan(0);
  expect(motion.reversed).toBe(motion.height);
  expect(motion.inert).toBe(true);
  await expect(cores).toBeHidden();

  await page.emulateMedia({ reducedMotion: 'reduce' });
  await toggle.tap();
  await expect(cores).toBeVisible();
  expect(await cores.evaluate(panel => panel.getAnimations().length)).toBe(0);
});

test('the first tap opens cores while their module is still loading', async ({ page }) => {
  await mockCommands(page);
  await page.route(/\/cores_status[-.][^/]*\.js(\?|$)/, async route => {
    await new Promise(resolve => setTimeout(resolve, 1500));
    await route.continue();
  });
  await page.goto('/');
  await selectPanelView(page, 'commands');
  const toggle = page.locator('#commands-cores-toggle');
  await expect(page.locator('#commands-cores-content')).toBeHidden();
  await toggle.tap();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('#commands-cores-content')).toBeVisible();
});
