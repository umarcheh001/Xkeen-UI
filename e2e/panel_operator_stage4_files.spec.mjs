import { test, expect, selectPanelView } from './fixtures.mjs';


const leftItems = [
  { name: 'configs', type: 'dir', size: 0, perm: 'drwxr-xr-x', mtime: 1785312000 },
  { name: 'routing.json', type: 'file', size: 4096, perm: '-rw-r--r--', mtime: 1785312060 },
  { name: 'xray.log', type: 'file', size: 8192, perm: '-rw-r--r--', mtime: 1785312120 },
];


async function mockFiles(page, options = {}) {
  const emptyRight = options.emptyRight !== false;
  await page.route('**/api/capabilities', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        storageUsb: { enabled: false },
        remoteFs: { enabled: true, supported: true, arch: 'x86_64' },
      }),
    });
  });
  await page.route('**/api/fs/list?**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.searchParams.get('path') || '';
    const isRight = path === '/tmp' || path.includes('/tmp/mnt');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        path,
        roots: [],
        items: isRight && emptyRight ? [] : leftItems,
        space: { free: 1024 * 1024 * 1024, total: 2 * 1024 * 1024 * 1024 },
      }),
    });
  });
}


async function openFiles(page, theme, viewport) {
  await page.setViewportSize(viewport);
  await page.addInitScript((nextTheme) => {
    localStorage.setItem('xkeen-theme', nextTheme);
    localStorage.removeItem('xkeen.fm.panels.v1');
  }, theme);
  await mockFiles(page);
  await page.goto('/');
  await selectPanelView(page, 'files');
  await expect(page.locator('#view-files')).toBeVisible();
  await expect(page.locator('.fm-panel[data-side="left"] .fm-row[data-name]')).toHaveCount(3);
  await expect(page.locator('.fm-panel[data-side="right"] .fm-empty')).toBeAttached();
}


async function geometry(page) {
  return page.evaluate(() => {
    const view = document.querySelector('#view-files');
    const toolbar = document.querySelector('.fm-panel-bar');
    const row = document.querySelector('.fm-row[data-name]');
    const empty = document.querySelector('.fm-empty');
    return {
      toolbarHeight: toolbar?.getBoundingClientRect().height || 0,
      rowHeight: row?.getBoundingClientRect().height || 0,
      rowRadius: row ? getComputedStyle(row).borderRadius : '',
      emptyBorderLeft: empty ? getComputedStyle(empty).borderLeftWidth : '',
      rowFontSize: row ? parseFloat(getComputedStyle(row).fontSize) : 0,
      activePanel: (() => {
        const panel = document.querySelector('.fm-panel-active');
        if (!panel) return null;
        const styles = getComputedStyle(panel);
        const list = panel.querySelector('.fm-list');
        const bar = panel.querySelector('.fm-panel-bar');
        return {
          borderColor: styles.borderTopColor,
          borderWidth: styles.borderTopWidth,
          background: styles.backgroundColor,
          boxShadow: styles.boxShadow,
          listBackground: list ? getComputedStyle(list).backgroundColor : '',
          barBackground: bar ? getComputedStyle(bar).backgroundColor : '',
        };
      })(),
      viewOverflow: view ? view.scrollWidth - view.clientWidth : 999,
      pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
}


test.describe('Operator Console Stage 4 files', () => {
  for (const theme of ['dark', 'light']) {
    test(`toolbar, rows and empty state share one contract in ${theme}`, async ({ page }) => {
      await openFiles(page, theme, { width: 1440, height: 900 });
      const g = await geometry(page);
      expect(g.toolbarHeight).toBeGreaterThanOrEqual(40);
      expect(g.toolbarHeight).toBeLessThanOrEqual(48);
      expect(g.rowHeight).toBeGreaterThanOrEqual(34);
      expect(g.rowFontSize).toBeGreaterThanOrEqual(13);
      expect(g.rowRadius).toBe('0px');
      expect(g.emptyBorderLeft).toBe('2px');
      expect(g.activePanel.borderWidth).toBe('1px');
      expect(g.activePanel.borderColor).not.toBe('rgba(0, 0, 0, 0)');
      expect(g.activePanel.boxShadow).not.toBe('none');
      expect(g.activePanel.listBackground).not.toBe(g.activePanel.background);
      expect(g.activePanel.barBackground).not.toBe(g.activePanel.background);
      expect(g.viewOverflow).toBeLessThanOrEqual(1);
      expect(g.pageOverflow).toBeLessThanOrEqual(1);
    });
  }

  test('bookmark actions use centered Operator icons without presentation emoji', async ({ page }) => {
    await openFiles(page, 'dark', { width: 1440, height: 900 });
    const controls = page.locator('.fm-panel[data-side="left"] .fm-panel-bar');
    await expect(controls.locator('.fm-bookmarks-control .xk-action-icon')).toBeVisible();
    await expect(controls.locator('.fm-bookmarks-add .xk-action-icon')).toBeVisible();
    await expect(controls.locator('.fm-bookmarks-edit .xk-action-icon')).toBeVisible();

    const geometry = await controls.locator('.fm-bookmarks-control').evaluate((control) => {
      const icon = control.querySelector('.xk-action-icon');
      const outer = control.getBoundingClientRect();
      const inner = icon.getBoundingClientRect();
      return {
        deltaX: Math.abs((inner.left + inner.width / 2) - (outer.left + outer.width / 2)),
        deltaY: Math.abs((inner.top + inner.height / 2) - (outer.top + outer.height / 2)),
      };
    });
    expect(geometry.deltaX).toBeLessThanOrEqual(1);
    expect(geometry.deltaY).toBeLessThanOrEqual(1);

    await controls.locator('.fm-bookmarks-edit').click();
    const modal = page.locator('#fm-bookmarks-modal');
    await expect(modal).toBeVisible();
    await expect(modal.locator('.modal-close .xk-action-icon')).toBeVisible();
    await expect(modal.locator('#fm-bookmarks-add-current-btn .xk-action-icon')).toBeVisible();
    await expect(modal).not.toContainText('⭐');
    await expect(modal).not.toContainText('📌');
  });

  test('bottom file actions keep their icon and persistent text label together', async ({ page }) => {
    await openFiles(page, 'dark', { width: 1440, height: 900 });

    const actions = [
      ['#fm-help-btn', 'Справка'],
      ['#fm-mkdir-btn', 'Новая папка'],
      ['#fm-touch-btn', 'Новый файл'],
      ['#fm-upload-btn', 'Загрузить'],
      ['#fm-download-btn', 'Скачать'],
    ];

    for (const [selector, label] of actions) {
      const action = page.locator(selector);
      await expect(action).toBeVisible();
      await expect(action.locator('.xk-action-icon')).toBeVisible();
      await expect(action.locator('.xk-action-label')).toHaveText(label);
    }

    const layout = await page.locator('#fm-mkdir-btn').evaluate((button) => {
      const icon = button.querySelector('.xk-action-icon')?.getBoundingClientRect();
      const label = button.querySelector('.xk-action-label')?.getBoundingClientRect();
      return { iconRight: icon?.right || 0, labelLeft: label?.left || 0 };
    });
    expect(layout.iconRight).toBeLessThan(layout.labelLeft);
  });

  test('progress modal stays content-sized after stale geometry is present', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript(() => {
      localStorage.setItem('xk.modal.state.v1.fm-progress-modal', JSON.stringify({
        v: 1, x: 210, y: 170, w: 860, h: 640,
      }));
    });
    await openFiles(page, 'dark', { width: 1440, height: 900 });

    await page.evaluate(() => {
      const modal = document.querySelector('#fm-progress-modal');
      const title = document.querySelector('#fm-progress-title');
      const meta = document.querySelector('#fm-progress-meta');
      const bar = document.querySelector('#fm-progress-bar-inner');
      modal.classList.remove('hidden');
      title.textContent = 'Download — archive.tar.gz';
      meta.textContent = '5.53 MB / 204.7 MB (3%) · 380.5 KB/s · ETA 8m 56s';
      bar.style.width = '3%';
      window.XKeen?.ui?.modal?.syncBodyScrollLock?.();
    });

    const modal = page.locator('#fm-progress-modal');
    const content = modal.locator('.modal-content');
    await expect(modal).toBeVisible();
    await expect(content.locator('.modal-resizer')).toHaveCount(0);

    const geometry = await content.evaluate((node) => {
      const rect = node.getBoundingClientRect();
      return {
        height: rect.height,
        inlineHeight: node.style.height,
        position: node.style.position,
      };
    });
    expect(geometry.height).toBeLessThan(260);
    expect(geometry.inlineHeight).toBe('');
    expect(geometry.position).toBe('');
  });

  test('conflict review wraps router paths and keeps decisions readable', async ({ page }) => {
    await openFiles(page, 'dark', { width: 1440, height: 900 });
    await page.route('**/api/fileops/jobs', async (route) => {
      const payload = route.request().postDataJSON();
      expect(payload.op).toBe('copy');
      expect(payload.options.overwrite).toBe('ask');
      expect(payload.options.dry_run).toBe(true);
      await route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          dry_run: true,
          conflicts: [{
            src_path: '/tmp/mnt/very-long-volume-id/mihomo/profiles/default.yaml',
            dst_path: '/tmp/mnt/another-long-volume-id/etc/mihomo/profiles/default.yaml',
          }],
        }),
      });
    });

    const row = page.locator('.fm-panel[data-side="left"] .fm-row[data-name="routing.json"]');
    await row.click();
    await page.keyboard.press('F5');

    const modal = page.locator('#fm-conflicts-modal');
    const content = modal.locator('.modal-content');
    await expect(modal).toBeVisible();
    await expect(content.locator('.modal-resizer')).toHaveCount(0);
    await expect(modal.locator('#fm-conflicts-summary')).toHaveText('Найден 1 конфликт');
    await expect(modal.locator('.fm-conflict-action')).toHaveValue('replace');
    await expect(modal.locator('.fm-conflict-action option')).toHaveText(['Заменить', 'Пропустить']);

    const geometry = await content.evaluate((node) => {
      const body = node.querySelector('.modal-body');
      const rect = node.getBoundingClientRect();
      return {
        height: rect.height,
        scrollWidth: body?.scrollWidth || 0,
        clientWidth: body?.clientWidth || 0,
      };
    });
    expect(geometry.height).toBeLessThan(440);
    expect(geometry.scrollWidth - geometry.clientWidth).toBeLessThanOrEqual(1);
  });

  test('legacy horizontal geometry is ignored and footer actions stay in view', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript(() => {
      localStorage.setItem('xkeen.fm.geom_v3', JSON.stringify({ w: 1000, h: 4096, shiftX: -420 }));
    });
    await mockFiles(page);
    await page.goto('/');
    await selectPanelView(page, 'files');
    await expect(page.locator('#view-files')).toBeVisible();
    await expect(page.locator('#fm-upload-btn')).toBeVisible();

    const geometry = await page.evaluate(() => {
      const view = document.querySelector('#view-files');
      const card = document.querySelector('.fm-card');
      const footer = document.querySelector('.fm-footer');
      return {
        card: card?.getBoundingClientRect().toJSON(),
        view: view?.getBoundingClientRect().toJSON(),
        footer: footer?.getBoundingClientRect().toJSON(),
        sideHandles: document.querySelectorAll('.fm-resize-handle-left, .fm-resize-handle-right').length,
      };
    });

    expect(geometry.sideHandles).toBe(0);
    expect(Math.abs(geometry.card.left - geometry.view.left)).toBeLessThanOrEqual(1);
    expect(Math.abs(geometry.card.width - geometry.view.width)).toBeLessThanOrEqual(2);
    expect(geometry.card.bottom).toBeLessThanOrEqual(geometry.view.bottom + 1);
    expect(geometry.footer.bottom).toBeLessThanOrEqual(geometry.view.bottom + 1);
  });

  test('selection and keyboard focus remain distinct and accessible', async ({ page }) => {
    await openFiles(page, 'dark', { width: 1440, height: 900 });
    const list = page.locator('.fm-panel[data-side="left"] .fm-list');
    const first = list.locator('.fm-row[data-name]').first();
    const second = list.locator('.fm-row[data-name]').nth(1);

    await first.click();
    await expect(first).toHaveAttribute('aria-selected', 'true');
    await expect(first).toHaveClass(/is-focused/);
    await second.click({ modifiers: ['ControlOrMeta'] });
    await expect(first).toHaveAttribute('aria-selected', 'true');
    await expect(second).toHaveAttribute('aria-selected', 'true');
    await expect(list).toHaveAttribute('aria-activedescendant', await second.getAttribute('id'));
    await list.focus();
    await list.press('ArrowUp');
    await expect(first).toHaveClass(/is-focused/);
  });

  test('drag source and destination publish explicit visual state', async ({ page }) => {
    await openFiles(page, 'dark', { width: 1440, height: 900 });
    const source = page.locator('.fm-panel[data-side="left"] .fm-row[data-name="routing.json"]');
    const targetList = page.locator('.fm-panel[data-side="right"] .fm-list');

    await page.evaluate(() => {
      const sourceRow = document.querySelector('.fm-panel[data-side="left"] .fm-row[data-name="routing.json"]');
      const sourceList = sourceRow.closest('.fm-list');
      sourceRow.classList.add('is-dragging');
      sourceList.dataset.dragCount = '1';
      const target = document.querySelector('.fm-panel[data-side="right"] .fm-list');
      target.classList.add('is-drop-target');
      target.dataset.dropState = 'panel';
      target.dataset.dropEffect = 'Переместить';
    });

    await expect(source).toHaveClass(/is-dragging/);
    await expect(targetList).toHaveClass(/is-drop-target/);
    await expect(targetList).toHaveAttribute('data-drop-state', 'panel');
    await expect(targetList).toHaveAttribute('data-drop-effect', 'Переместить');
  });

  test('bottom grip resizes height without changing width', async ({ page }) => {
    await openFiles(page, 'dark', { width: 1440, height: 1400 });
    const card = page.locator('.fm-card');
    const grip = page.locator('.fm-resize-handle-bottom');
    await expect(grip).toBeVisible();

    const before = await card.boundingBox();
    const box = await grip.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + 260, { steps: 10 });
    await page.mouse.up();
    const after = await card.boundingBox();

    expect(after.height).toBeGreaterThan(before.height + 220);
    expect(after.height).toBeGreaterThan(760);
    expect(Math.abs(after.width - before.width)).toBeLessThanOrEqual(2);
  });

  test('mobile shows the active panel without page overflow', async ({ page }) => {
    await openFiles(page, 'light', { width: 390, height: 844 });
    const g = await geometry(page);
    await expect(page.locator('.fm-panel[data-side="right"]')).toBeHidden();
    await expect(page.locator('[data-fm-side="right"]')).toBeVisible();
    expect(g.viewOverflow).toBeLessThanOrEqual(1);
    expect(g.pageOverflow).toBeLessThanOrEqual(1);
  });
});
