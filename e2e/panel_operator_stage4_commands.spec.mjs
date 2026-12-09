import { test, expect, selectPanelView } from './fixtures.mjs';


async function openCommands(page, theme, viewport) {
  await page.setViewportSize(viewport);
  await page.addInitScript((nextTheme) => {
    localStorage.setItem('xkeen-theme', nextTheme);
  }, theme);
  await page.goto('/');
  const commandsTab = page.locator('.top-tab-btn[data-view="commands"]');
  await selectPanelView(page, 'commands');
  await expect(commandsTab).toHaveClass(/\bactive\b/);
  await expect(page.locator('#view-commands')).toBeVisible();
}


async function readCommandGeometry(page) {
  return page.evaluate(() => {
    const body = document.querySelector('#commands-body');
    const groups = Array.from(body.querySelectorAll('.command-group'));
    const item = body.querySelector('.command-item');
    const prefix = item.querySelector('.command-item-prefix');
    const description = item.querySelector('.command-item-desc');
    const action = item.querySelector('.command-item-action');
    const itemRect = item.getBoundingClientRect();
    const groupRect = groups[0].getBoundingClientRect();
    const bodyStyle = getComputedStyle(body);
    const columns = Array.from(body.querySelectorAll('.commands-column'));
    const columnHeights = columns.map((column) => column.getBoundingClientRect().height);
    const terminal = document.querySelector('#terminal-open-pty-btn:not([style*="display:none"]), #terminal-open-shell-btn:not([style*="display:none"])');
    const statusPanel = document.querySelector('.commands-status-panel');
    return {
      gridColumns: bodyStyle.gridTemplateColumns.split(' ').filter(Boolean).length,
      columnDisplays: columns.map((column) => getComputedStyle(column).display),
      columnHeights,
      heightSpread: Math.max(...columnHeights) - Math.min(...columnHeights),
      groupWidth: groupRect.width,
      itemWidth: itemRect.width,
      itemHeight: itemRect.height,
      itemDisplay: getComputedStyle(item).display,
      prefixDisplay: getComputedStyle(prefix).display,
      descriptionDisplay: getComputedStyle(description).display,
      actionDisplay: getComputedStyle(action).display,
      actionText: action.textContent.trim(),
      terminalText: terminal?.textContent.trim() || '',
      terminalHeight: terminal?.getBoundingClientRect().height || 0,
      statusDisplay: getComputedStyle(statusPanel).display,
      pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
}


test.describe('Operator Console Stage 4 commands', () => {
  for (const theme of ['dark', 'light']) {
    test(`balanced three-column command catalog in ${theme}`, async ({ page }) => {
      await openCommands(page, theme, { width: 1440, height: 900 });
      const geometry = await readCommandGeometry(page);
      expect(geometry.gridColumns).toBe(3);
      expect(geometry.columnDisplays).toEqual(['flex', 'flex', 'flex']);
      expect(geometry.heightSpread).toBeLessThan(240);
      expect(geometry.groupWidth).toBeGreaterThan(400);
      expect(geometry.groupWidth).toBeLessThan(500);
      expect(geometry.itemWidth).toBeGreaterThan(400);
      expect(geometry.itemHeight).toBeGreaterThanOrEqual(44);
      expect(geometry.itemDisplay).toBe('grid');
      expect(geometry.prefixDisplay).toBe('none');
      expect(geometry.descriptionDisplay).not.toBe('none');
      expect(geometry.actionDisplay).toBe('flex');
      expect(geometry.actionText).toBe('Выполнить');
      expect(geometry.terminalText).toContain('Открыть терминал');
      expect(geometry.terminalHeight).toBeGreaterThanOrEqual(36);
      expect(geometry.statusDisplay).toBe('grid');
      expect(geometry.pageOverflow).toBeLessThanOrEqual(1);
    });
  }

  test('mobile uses one readable column without overflow', async ({ page }) => {
    await openCommands(page, 'dark', { width: 390, height: 844 });
    const geometry = await readCommandGeometry(page);
    expect(geometry.gridColumns).toBe(1);
    expect(geometry.itemWidth).toBeLessThanOrEqual(370);
    expect(geometry.itemHeight).toBeGreaterThanOrEqual(40);
    expect(geometry.prefixDisplay).toBe('none');
    expect(geometry.pageOverflow).toBeLessThanOrEqual(1);
  });

  test('only the explicit action button runs a command', async ({ page }) => {
    await openCommands(page, 'dark', { width: 1440, height: 900 });
    const row = page.locator('.command-item[data-flag="-i"]');
    const action = row.locator('.command-item-action');
    await expect(row).toBeVisible();
    await expect(action).toBeVisible();

    // The busy flag lasts milliseconds when the terminal answers at once, so
    // watch the attribute instead of polling it after the click.
    const watchBusy = (armed) => page.evaluate((state) => {
      window.__busySeen = false;
      const node = document.querySelector('.command-item[data-flag="-i"]');
      if (state) {
        new MutationObserver(() => {
          if (node.getAttribute('aria-busy') === 'true') window.__busySeen = true;
        }).observe(node, { attributes: true, attributeFilter: ['aria-busy'] });
      }
    }, armed);
    const busySeen = () => page.evaluate(() => window.__busySeen === true);

    await watchBusy(true);
    await row.locator('.command-item-desc').click();
    await expect(row).not.toHaveAttribute('aria-busy', 'true');
    expect(await busySeen()).toBe(false);

    await watchBusy(false);
    await action.click();
    await expect.poll(busySeen, { timeout: 5000 }).toBe(true);
  });

  test('GitHub failure is explained next to both cores', async ({ page }) => {
    await page.route('**/api/cores/versions', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          cores: {
            xray: { installed: true, version: '26.6.1' },
            mihomo: { installed: true, version: 'alpha-test' },
          },
        }),
      });
    });
    await page.route('**/api/cores/updates*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: false,
          refreshing: false,
          stale: false,
          latest: {
            xray: { ok: false, error: 'request_failed', meta: {} },
            mihomo: { ok: false, error: 'request_failed', meta: {} },
          },
          installed: {
            xray: { installed: true, version: '26.6.1' },
            mihomo: { installed: true, version: 'alpha-test' },
          },
          update_available: { xray: false, mihomo: false },
          prerelease_update_available: { xray: false, mihomo: false },
        }),
      });
    });

    await openCommands(page, 'dark', { width: 1440, height: 900 });
    await expect(page.locator('#core-xray-state')).toHaveText('GitHub недоступен');
    await expect(page.locator('#core-mihomo-state')).toHaveText('GitHub недоступен');
    await expect(page.locator('#core-pill-xray')).toHaveClass(/has-error/);
    await expect(page.locator('#core-pill-mihomo')).toHaveClass(/has-error/);
  });

  test('actions stay hidden for current cores and the absent core is not shown', async ({ page }) => {
    await page.route('**/api/cores/versions', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          cores: {
            xray: { installed: false, version: null },
            mihomo: { installed: true, version: '1.19.30' },
          },
        }),
      });
    });
    await page.route('**/api/cores/updates*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          refreshing: false,
          stale: false,
          latest: {
            // A stale release for an absent core must not leak into the UI.
            xray: {
              ok: true,
              stable: { tag: 'v99.0.0', url: 'https://example.test/xray' },
              prerelease: { tag: 'v100.0.0-rc1', url: 'https://example.test/xray-pre' },
            },
            mihomo: {
              ok: true,
              stable: { tag: 'v1.19.30', url: 'https://example.test/mihomo' },
              prerelease: {
                tag: 'Prerelease-Alpha',
                display_tag: 'alpha-current',
                url: 'https://example.test/mihomo-pre',
                install: {
                  mode: 'direct_asset',
                  supported: true,
                  build_ids: ['1.19.30'],
                },
              },
            },
          },
          installed: {
            xray: { installed: false, version: null },
            mihomo: { installed: true, version: '1.19.30' },
          },
          update_available: { xray: false, mihomo: false },
          prerelease_update_available: { xray: false, mihomo: false },
        }),
      });
    });

    await openCommands(page, 'dark', { width: 1440, height: 900 });
    await expect(page.locator('#core-pill-xray')).toBeHidden();
    await expect(page.locator('#core-pill-mihomo')).toBeVisible();
    await expect(page.locator('#core-mihomo-stable-release')).toBeVisible();
    // The buttons are always in the markup; a current core must not offer them.
    await expect(page.locator('#core-mihomo-update-btn')).toBeHidden();
    await expect(page.locator('#core-mihomo-prerelease-update-btn')).toBeHidden();
  });

});
