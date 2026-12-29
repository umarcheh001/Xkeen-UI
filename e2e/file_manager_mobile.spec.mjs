import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const sizes = [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }];
const left = '.fm-panel[data-side="left"]';
const right = '.fm-panel[data-side="right"]';

async function openFiles(page, theme = 'dark', lite = false) {
  const requests = [];
  await page.addInitScript(theme => {
    localStorage.setItem('xkeen-theme', theme);
    localStorage.setItem('xkeen.editor.engine', 'codemirror');
    localStorage.removeItem('xkeen.fm.panels.v1');
  }, theme);
  await page.route('**/api/capabilities', route => route.fulfill({ json: {
    storageUsb: { enabled: false }, remoteFs: { enabled: !lite, supported: !lite, arch: lite ? 'mips' : 'x86_64' },
  } }));
  await page.route('**/api/fs/list?**', route => {
    const path = new URL(route.request().url()).searchParams.get('path');
    const names = path.startsWith('/tmp') ? ['destination.txt'] : path.endsWith('/configs') ? ['config.json'] : ['configs', 'routing.json', ...Array.from({ length: 35 }, (_, i) => `file-${String(i).padStart(2, '0')}.txt`)];
    return route.fulfill({ json: { ok: true, path, roots: ['/opt', '/tmp'],
      items: names.map(name => ({ name, type: name === 'configs' ? 'dir' : 'file', size: 4096, perm: '-rw-r--r--', mtime: 1785312000 })),
      space: { free: 1024 ** 3, total: 2 * 1024 ** 3 },
    } });
  });
  await page.route('**/api/fs/read?**', route => route.fulfill({ json: { ok: true, text: '{"mobile":true}', encoding: 'utf-8', path: '/opt/var/routing.json' } }));
  await page.route('**/api/fs/write', route => {
    requests.push({ api: 'write', ...route.request().postDataJSON() });
    return route.fulfill({ json: { ok: true } });
  });
  await page.route('**/api/fileops/jobs', route => {
    if (route.request().method() !== 'POST') return route.fulfill({ json: { ok: true, jobs: [] } });
    requests.push({ api: 'job', ...route.request().postDataJSON() });
    return route.fulfill({ json: { ok: true, dry_run: !!route.request().postDataJSON().options.dry_run, conflicts: [], job_id: 'mobile-test', job: { op: 'copy', state: 'done', progress: {} } } });
  });
  await page.route('**/api/fileops/jobs/mobile-test', route => route.fulfill({ json: { ok: true, job: { id: 'mobile-test', state: 'done', op: 'copy', progress: {} } } }));
  await page.goto('/');
  await selectPanelView(page, 'files');
  await expect(page.locator(`${left} .fm-row[data-name]`)).toHaveCount(37);
  await expect(page.locator(`${right} .fm-row[data-name]`)).toHaveCount(1);
  await settleAnimations(page.locator('#view-files'));
  return requests;
}

async function checkWorkspace(page, size) {
  await settleAnimations(page.locator('#view-files'));
  const geometry = await page.locator('#view-files').evaluate(view => {
    const rect = node => node.getBoundingClientRect().toJSON();
    const card = view.querySelector('.fm-card'), list = view.querySelector('.fm-panel-active .fm-list');
    const toolbar = view.querySelector('.fm-mobile-actions');
    return { card: rect(card), list: rect(list), footer: rect(toolbar),
      actions: [...toolbar.querySelectorAll('button')].filter(node => node.getClientRects().length).map(rect),
      overflow: view.scrollWidth - view.clientWidth, listOverflow: list.scrollWidth - list.clientWidth,
      pageOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      panels: [...view.querySelectorAll('.fm-panel')].filter(node => node.getBoundingClientRect().width).length,
    };
  });
  expect(geometry.panels).toBe(1);
  expect(geometry.list.height, JSON.stringify(geometry)).toBeGreaterThan(90);
  expect(geometry.overflow).toBeLessThanOrEqual(1);
  expect(geometry.listOverflow).toBeLessThanOrEqual(1);
  expect(geometry.pageOverflow).toBeLessThanOrEqual(1);
  expect(geometry.footer.bottom, JSON.stringify(geometry)).toBeLessThanOrEqual(size.height + 1);
  expect(geometry.list.bottom).toBeLessThanOrEqual(geometry.footer.top + 1);
  for (const button of geometry.actions) {
    expect(button.top).toBeCloseTo(geometry.actions[0].top, 0);
    expect(button.right).toBeLessThanOrEqual(geometry.footer.right);
  }
}

test('mobile file actions fill the visible workspace without clipping in each scroll mode', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openFiles(page);
  const view = page.locator('#view-files');
  for (const mode of ['page', 'workspace', 'both']) {
    await page.evaluate(mode => {
      document.body.classList.toggle('xk-page-scroll-disabled', mode === 'page');
      document.body.classList.toggle('xk-workspace-scroll-disabled', mode === 'workspace');
    }, mode);
    for (const size of [{ width: 393, height: 714 }, ...sizes]) {
      await page.setViewportSize(size);
      await checkWorkspace(page, size);
      await expect(page.locator('.panel-footer')).toBeHidden();
      await expect.poll(() => view.evaluate(el => {
        const toolbar = el.querySelector('.fm-mobile-actions');
        const bottom = toolbar.getBoundingClientRect().bottom;
        const gutter = parseFloat(getComputedStyle(el.closest('.container')).paddingBottom);
        return Math.max(Math.abs(visualViewport.height - gutter - bottom),
          bottom - el.getBoundingClientRect().bottom, el.scrollHeight - el.clientHeight);
      })).toBeLessThanOrEqual(2);
      for (const button of await view.locator('.fm-mobile-actions button:visible').all()) {
        await expect(button).toBeInViewport({ ratio: 1 });
      }
      if (mode === 'page' && size.height === 714) {
        await page.screenshot({ path: testInfo.outputPath('files-mobile-height.png'), animations: 'disabled' });
      }
    }
  }
  await selectPanelView(page, 'xkeen');
  await expect(page.locator('.panel-footer')).toBeVisible();
});

for (const theme of ['dark', 'light']) {
  test(`mobile file panels, menus and dialogs fit in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(100_000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await openFiles(page, theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await checkWorkspace(page, size);
      await page.locator('.fm-mobile-menu > summary').click();
      const menu = page.locator('.fm-mobile-menu-panel');
      await expect(menu).toBeVisible();
      await settleAnimations(menu);
      const box = await menu.boundingBox();
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(size.width + 1);
      expect(box.y + box.height).toBeLessThanOrEqual(size.height + 1);
      const hidden = await menu.locator('#fm-dotfiles-wrap').boundingBox();
      const help = await menu.locator('#fm-help-btn').boundingBox();
      expect(await menu.locator('.fm-mobile-menu-actions > :visible, :scope > button:visible, select:visible')
        .evaluateAll(nodes => nodes.every(node => node.getBoundingClientRect().height >= 40))).toBe(true);
      expect(hidden.y).toBeCloseTo(help.y, 0);
      expect(hidden.width).toBeCloseTo(help.width, 0);
      expect(hidden.height).toBeCloseTo(help.height, 0);
      const items = await menu.locator('button:visible').evaluateAll(nodes => nodes.map(node => {
        const label = node.querySelector('.xk-action-label, .fm-mobile-control-label, span:not(.xk-action-icon)');
        const icon = node.querySelector('.xk-action-icon');
        const box = node.getBoundingClientRect();
        return { width: box.width, label: label?.getBoundingClientRect().toJSON(), icon: icon?.getBoundingClientRect().toJSON() };
      }).filter(item => item.label));
      for (const item of items) {
        expect(item.width).toBeGreaterThan(100);
        expect(item.label.left).toBeGreaterThanOrEqual(item.icon.right);
        expect(Math.abs(item.label.top + item.label.height / 2 - item.icon.top - item.icon.height / 2)).toBeLessThanOrEqual(1);
      }
      if (size.width === 393) await menu.screenshot({ path: testInfo.outputPath(`main-menu-${theme}.png`) });
      await menu.locator('#fm-mkdir-btn').click();
      const modal = page.locator('#fm-create-modal');
      await expect(modal).toBeVisible();
      await settleAnimations(modal);
      const dialog = await modal.locator('.modal-content').boundingBox();
      if (size.width === 393) expect(dialog.height).toBeLessThan(500);
      expect(dialog.y).toBeGreaterThanOrEqual(0);
      expect(dialog.y + dialog.height).toBeLessThanOrEqual(size.height + 1);
      const buttons = await modal.locator('.modal-actions button:visible').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
      for (const button of buttons) {
        expect(button.x).toBeGreaterThanOrEqual(0);
        expect(button.right).toBeLessThanOrEqual(size.width + 1);
        expect(button.bottom).toBeLessThanOrEqual(size.height + 1);
      }
      await modal.locator('.modal-close').click();
      if (size.width === 320) {
        await page.locator('.fm-mobile-menu > summary').click();
        await menu.locator('#fm-help-btn').click();
        const helpDialog = page.locator('#fm-help-modal');
        await expect(helpDialog).toBeVisible();
        await settleAnimations(helpDialog);
        await expect(helpDialog.getByRole('button', { name: 'Закрыть справку' })).toBeInViewport();
        const body = helpDialog.locator('.modal-body');
        expect(await body.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
        await helpDialog.screenshot({ path: testInfo.outputPath(`help-${theme}.png`) });
        await helpDialog.getByRole('button', { name: 'Закрыть справку' }).click();
      }
      await page.locator(`${left} .fm-row[data-name="routing.json"] [data-fm-row-menu]`).click();
      const context = page.locator('#fm-context-menu');
      await expect(context).toBeVisible();
      await expect(context.locator('.fm-context-kind')).toHaveText('Файл');
      await expect(context.locator('.fm-context-kind use')).toHaveAttribute('href', /#xk-edit$/);
      await expect(context.locator('.fm-context-heading strong')).toHaveText('routing.json');
      await page.evaluate(() => window.dispatchEvent(new Event('scroll')));
      await expect(context).toBeVisible();
      const contextBox = await context.boundingBox();
      expect(contextBox.y + contextBox.height).toBeLessThanOrEqual(size.height + 1);
      await context.screenshot({ path: testInfo.outputPath(`file-menu-${theme}-${size.width}.png`) });
      await page.keyboard.press('Escape');
      await page.locator('#view-files').screenshot({ path: testInfo.outputPath(`files-${theme}-${size.width}.png`) });
    }
    expect(errors).toEqual([]);
  });
}

test('mobile panels preserve selection and scroll, support swipe, filtering and navigation', async ({ page }) => {
  await openFiles(page);
  const routing = page.locator(`${left} .fm-row[data-name="routing.json"]`);
  await routing.locator('.fm-check-input').check();
  await page.locator(`${left} .fm-list`).evaluate(node => node.scrollTop = 300);
  const before = await page.locator(`${left} .fm-list`).evaluate(node => node.scrollTop);
  await page.locator('[data-fm-side="right"]').click();
  await expect(page.locator(right)).toBeVisible();
  await expect(page.locator(left)).toBeHidden();
  await page.locator('[data-fm-side="left"]').click();
  await expect(routing.locator('.fm-check-input')).toBeChecked();
  expect(await page.locator(`${left} .fm-list`).evaluate(node => node.scrollTop)).toBe(before);
  await page.locator(`${left} .fm-list`).dispatchEvent('pointerdown', { pointerType: 'touch', isPrimary: true, clientX: 270, clientY: 400 });
  await page.locator(`${left} .fm-list`).dispatchEvent('pointerup', { pointerType: 'touch', isPrimary: true, clientX: 80, clientY: 405 });
  await expect(page.locator(right)).toBeVisible();
  await page.locator('[data-fm-side="left"]').click();
  await page.locator(`${left} .fm-filter-input`).fill('routing');
  await expect(page.locator(`${left} .fm-row[data-name]`)).toHaveCount(1);
  await page.locator(`${left} .fm-filter-clear-btn`).click();
  await expect(page.locator(`${left} .fm-row[data-name]`)).toHaveCount(37);
  await page.locator(`${left} .fm-row[data-name="configs"] .fm-name`).click();
  await expect(page.locator(`${left} .fm-path-input`)).toHaveValue('/opt/var/configs');
  await page.locator(`${left} .fm-up-btn`).click();
  await expect(page.locator(`${left} .fm-path-input`)).toHaveValue('/opt/var');
});

for (const theme of ['dark', 'light']) {
  test(`mobile file chrome, top-layer menus and bookmark actions stay compact in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(120_000);
    await openFiles(page, theme);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await checkWorkspace(page, size);
      const chrome = await page.locator('#view-files').evaluate(view => {
        const rect = node => node.getBoundingClientRect();
        const header = rect(view.querySelector('.fm-header'));
        const panels = view.querySelector('.fm-mobile-panels');
        const fullscreen = rect(view.querySelector('#fm-fullscreen-btn'));
        const icon = rect(view.querySelector('#fm-fullscreen-btn .xk-action-icon'));
        const filter = rect(view.querySelector('.fm-panel-active .fm-filter-wrap'));
        const path = rect(view.querySelector('.fm-panel-active .fm-path-input'));
        const bookmark = rect(view.querySelector('.fm-panel-active .fm-bookmarks-control'));
        const up = rect(view.querySelector('.fm-panel-active .fm-up-btn'));
        return { title: getComputedStyle(view.querySelector('#fm-title')).display,
          inline: panels.parentElement.classList.contains('fm-header'), header: header.height,
          centerX: icon.x + icon.width / 2 - fullscreen.x - fullscreen.width / 2,
          centerY: icon.y + icon.height / 2 - fullscreen.y - fullscreen.height / 2,
          filterAfterBookmark: filter.left >= bookmark.right,
          filterBeforeUp: filter.right <= up.left,
          sameRow: Math.abs(filter.y - bookmark.y) < 2 && Math.abs(path.y - filter.y) < 2,
          pathWidth: path.width, filterWidth: filter.width, toolbarHeight: rect(view.querySelector('.fm-panel-active .fm-panel-bar')).height };
      });
      expect(chrome.title).toBe('none');
      expect(chrome.inline).toBe(true);
      expect(chrome.header).toBeLessThanOrEqual(50);
      expect(Math.abs(chrome.centerX)).toBeLessThan(1);
      expect(Math.abs(chrome.centerY)).toBeLessThan(1);
      expect(chrome.filterAfterBookmark && chrome.filterBeforeUp && chrome.sameRow).toBe(true);
      expect(chrome.pathWidth).toBeGreaterThan(45);
      expect(chrome.filterWidth).toBeGreaterThan(40);
      expect(chrome.toolbarHeight).toBeLessThanOrEqual(44);

      await page.locator('.fm-mobile-menu > summary').click();
      const menu = page.locator('.fm-mobile-menu-panel');
      await expect.poll(() => menu.evaluate(node => node.matches(':popover-open'))).toBe(true);
      const opacity = await menu.evaluate(async node => {
        const result = [];
        for (let i = 0; i < 18; i++) {
          await new Promise(requestAnimationFrame);
          result.push(Number(getComputedStyle(node).opacity));
        }
        return result;
      });
      for (let i = 1; i < opacity.length; i++) expect(opacity[i]).toBeGreaterThanOrEqual(opacity[i - 1] - 0.01);
      await settleAnimations(menu);
      await menu.evaluate(node => node.scrollTop = node.scrollHeight);
      const close = menu.locator('[data-fm-mobile-close]');
      expect(await close.evaluate(node => {
        const box = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
      })).toBe(true);
      await close.click();
      await expect(menu).toHaveCSS('pointer-events', 'none');
      await expect(menu).toBeHidden();
      await expect(page.locator('.fm-mobile-menu > summary')).toBeFocused();
      await page.locator('.fm-mobile-menu > summary').click();
      await expect.poll(() => menu.evaluate(node => node.matches(':popover-open'))).toBe(true);
      await page.keyboard.press('Escape');
      await expect(menu).toBeHidden();

      await page.locator(`${left} .fm-row[data-name="configs"] [data-fm-row-menu]`).click();
      const context = page.locator('#fm-context-menu');
      await expect(context).toBeVisible();
      await expect(context.locator('.fm-context-kind')).toHaveText('Папка');
      await expect(context.locator('.fm-context-kind use')).toHaveAttribute('href', /#xk-open$/);
      await expect(context.locator('.fm-context-heading strong')).toHaveText('configs');
      const items = await context.locator('.fm-context-item').evaluateAll(nodes => nodes.slice(0, 2).map(node => {
        const box = node.getBoundingClientRect(), style = getComputedStyle(node);
        return { x: box.x, y: box.y, border: parseFloat(style.borderTopWidth) };
      }));
      expect(Math.abs(items[0].y - items[1].y)).toBeLessThan(1);
      expect(items[0].x).toBeLessThan(items[1].x);
      expect(items.every(item => item.border >= 1)).toBe(true);
      await context.evaluate(node => node.scrollTop = node.scrollHeight);
      const contextClose = context.locator('.fm-context-heading button');
      const closeBox = await contextClose.boundingBox();
      expect(closeBox.width).toBeCloseTo(32, 0);
      expect(closeBox.height).toBeCloseTo(32, 0);
      expect(await contextClose.evaluate(node => {
        const box = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
      })).toBe(true);
      if (size.width === 393) await context.screenshot({ path: testInfo.outputPath(`compact-actions-${theme}.png`) });
      await contextClose.click();

      await page.locator('.fm-mobile-menu > summary').click();
      await page.locator('[data-fm-mobile-bookmark="edit"]').click();
      const bookmarks = page.locator('#fm-bookmarks-modal');
      await expect(bookmarks).toBeVisible();
      await settleAnimations(bookmarks);
      const actions = await bookmarks.locator('.modal-actions button:visible').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
      expect(actions).toHaveLength(4);
      expect(Math.max(...actions.map(box => box.y)) - Math.min(...actions.map(box => box.y))).toBeLessThan(1);
      expect(Math.max(...actions.map(box => box.bottom))).toBeLessThanOrEqual(size.height);
      const list = bookmarks.locator('#fm-bookmarks-list');
      const gap = await bookmarks.evaluate(node => {
        const list = node.querySelector('#fm-bookmarks-list').getBoundingClientRect();
        const actions = node.querySelector('.modal-actions').getBoundingClientRect();
        return actions.top - list.bottom;
      });
      expect(gap).toBeLessThan(24);
      if (size.width === 393) {
        expect(await bookmarks.locator('.modal-content').evaluate(node => node.getBoundingClientRect().height)).toBeLessThan(750);
      }
      await list.evaluate(node => node.scrollTop = node.scrollHeight);
      await expect(list.locator('.fm-bm-row').last()).toBeInViewport();
      if (size.width === 393) await bookmarks.screenshot({ path: testInfo.outputPath(`compact-bookmarks-${theme}.png`) });
      await bookmarks.locator('.modal-close').click();
    }

    await page.setViewportSize({ width: 393, height: 850 });
    await page.locator('.fm-mobile-menu > summary').click();
    await page.locator('[data-fm-mobile-bookmark="edit"]').click();
    const bookmarks = page.locator('#fm-bookmarks-modal');
    await bookmarks.locator('.fm-bm-row').first().locator('.fm-bm-label').fill('Мобильная закладка');
    await bookmarks.locator('.fm-bm-row').first().locator('.fm-bm-path').fill('/opt/mobile-test');
    await bookmarks.locator('.fm-bm-row').first().getByRole('button', { name: 'Переместить закладку вниз' }).click();
    await bookmarks.locator('.fm-bm-row').nth(1).getByRole('button', { name: 'Переместить закладку вверх' }).click();
    await bookmarks.locator('#fm-bookmarks-save-btn').click();
    await expect(bookmarks).toBeHidden();
    await expect(page.locator(`${left} .fm-bookmarks-select`)).toContainText('Мобильная закладка');
  });
}

test('mobile file editor keeps save visible above the keyboard', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  const requests = await openFiles(page);
  for (const size of sizes) {
    await page.setViewportSize(size);
    await page.locator(`${left} .fm-row[data-name="routing.json"] .fm-name`).click();
    const modal = page.locator('#fm-editor-modal');
    await expect(modal).toBeVisible();
    const input = modal.locator('.cm-content');
    await expect(input).toBeVisible();
    await settleAnimations(modal);
    const heading = await modal.locator('#fm-editor-title').evaluate(node => {
      const box = el => el.getBoundingClientRect().toJSON();
      return { title: box(node), parent: box(node.parentElement), text: node.textContent, display: getComputedStyle(node).display, header: box(node.closest('.modal-header')) };
    });
    expect(heading.title.width, JSON.stringify(heading)).toBeGreaterThan(50);
    expect(heading.title.height, JSON.stringify(heading)).toBeGreaterThan(10);
    const header = modal.locator('.modal-header');
    const engine = await header.getByRole('combobox', { name: 'Выбор движка редактора' }).boundingBox();
    expect(heading.title.right).toBeLessThanOrEqual(engine.x);
    for (const name of ['Развернуть редактор', 'Закрыть']) {
      const button = await header.getByRole('button', { name, exact: true }).boundingBox();
      expect(button.y).toBeCloseTo(engine.y, 0);
      expect(button.x + button.width).toBeLessThanOrEqual(heading.header.right);
    }
    await input.focus();
    await page.keyboard.press('Control+End');
    await page.keyboard.insertText('\n// mobile save');
    if (size.width === 393) await page.evaluate(() => {
      Object.defineProperty(visualViewport, 'height', { configurable: true, value: 390 });
      Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 20 });
      visualViewport.dispatchEvent(new Event('resize'));
    });
    await settleAnimations(modal);
    const geometry = await modal.evaluate(node => ({
      editor: node.querySelector('.xkeen-cm6-host').getBoundingClientRect().toJSON(),
      save: node.querySelector('#fm-editor-save-btn').getBoundingClientRect().toJSON(),
      footer: node.querySelector('.modal-actions').getBoundingClientRect().toJSON(),
      overflow: node.querySelector('.modal-body').scrollWidth - node.querySelector('.modal-body').clientWidth,
    }));
    expect(geometry.editor.height, JSON.stringify(geometry)).toBeGreaterThan(100);
    expect(geometry.editor.top - heading.title.bottom).toBeGreaterThan(8);
    expect(geometry.editor.bottom).toBeLessThanOrEqual(geometry.footer.top + 1);
    expect(geometry.save.right).toBeLessThanOrEqual(size.width + 1);
    expect(geometry.save.bottom).toBeLessThanOrEqual((size.width === 393 ? 410 : size.height) + 1);
    expect(geometry.overflow).toBeLessThanOrEqual(1);
    await modal.screenshot({ path: testInfo.outputPath(`file-editor-${size.width}.png`) });
    await page.locator('#fm-editor-save-btn').click();
    await expect.poll(() => requests.filter(item => item.api === 'write').length).toBe(sizes.indexOf(size) + 1);
    expect(requests.at(-1).text).toContain('// mobile save');
    await page.locator('#fm-editor-close-btn').click();
    await expect(modal).toBeHidden();
    await page.evaluate(() => {
      delete visualViewport.height; delete visualViewport.offsetTop;
      visualViewport.dispatchEvent(new Event('resize'));
    });
  }
});

test('mobile copy and move use the opposite panel, and desktop restores both toolbars', async ({ page }) => {
  const requests = await openFiles(page);
  const footer = page.locator('.fm-mobile-actions');
  await expect(footer.locator('button:visible')).toHaveCount(6);
  const chooserPromise = page.waitForEvent('filechooser');
  await footer.getByRole('button', { name: 'Загрузить' }).click();
  expect(await (await chooserPromise).element().getAttribute('id')).toBe('fm-upload-input');
  await page.locator(`${left} .fm-row[data-name="file-00.txt"] .fm-check-input`).check();
  await page.locator(`${left} .fm-row[data-name="routing.json"] .fm-check-input`).check();
  await footer.getByRole('button', { name: 'Скачать' }).click();
  const downloadDialog = page.locator('#fm-download-multi-modal');
  await expect(downloadDialog).toBeVisible();
  await downloadDialog.locator('.modal-close').click();
  await page.locator(`${left} .fm-row[data-name="file-00.txt"] .fm-check-input`).uncheck();
  await expect(page.locator('.fm-mobile-destination')).toContainText('/tmp');
  await page.locator('[data-fm-mobile-action="copy"]').click();
  await expect.poll(() => requests.filter(item => item.api === 'job').length).toBe(2);
  expect(requests[0]).toMatchObject({ op: 'copy', src: { target: 'local', cwd: '/opt/var' }, dst: { target: 'local', path: '/tmp' }, options: { dry_run: true, overwrite: 'ask' } });
  expect(requests[0].src.paths).toEqual(['routing.json']);
  expect(requests[0].sources[0].path).toBe('/opt/var/routing.json');
  expect(requests[1].options).toMatchObject({ overwrite: 'replace' });
  await expect(page.locator('#fm-progress-modal')).toBeHidden();
  await page.locator('[data-fm-side="right"]').click();
  await page.locator(`${right} .fm-row[data-name="destination.txt"] .fm-check-input`).check();
  await expect(page.locator('.fm-mobile-destination')).toContainText('/opt/var');
  await page.locator('[data-fm-mobile-action="move"]').click();
  await expect.poll(() => requests.filter(item => item.api === 'job').length).toBe(4);
  expect(requests[2]).toMatchObject({ op: 'move', src: { cwd: '/tmp' }, dst: { path: '/opt/var' }, options: { overwrite: 'ask', dry_run: true } });
  await expect(page.locator('#fm-progress-modal')).toBeHidden();
  await page.locator('#fm-fullscreen-btn').click();
  await checkWorkspace(page, { width: 393, height: 850 });
  await page.locator('#fm-fullscreen-btn').click();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.locator(left)).toBeVisible();
  await expect(page.locator(right)).toBeVisible();
  await expect(page.locator('.fm-mobile-panels')).toBeHidden();
  await expect(page.locator('.fm-header-actions #fm-dotfiles-wrap')).toBeVisible();
  await expect(page.locator('.fm-footer-actions #fm-mkdir-btn')).toBeVisible();
  await expect(page.locator('[data-fm-row-menu]').first()).toBeHidden();
});

test('mobile file operations show empty, filtered, failed and running states in glass', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openFiles(page);
  let jobs = [];
  await page.route('**/api/fileops/jobs?**', route => route.fulfill({ json: { ok: !!jobs, jobs } }));
  const menu = page.locator('.fm-mobile-menu > summary');
  await menu.click();
  const actions = page.locator('.fm-mobile-menu-panel');
  await settleAnimations(actions);
  await expect(actions.locator('#fm-mkdir-btn')).toHaveCSS('min-height', '40px');
  await actions.screenshot({ path: testInfo.outputPath('files-actions-glass.png') });
  await page.locator('#fm-ops-btn').click();
  const modal = page.locator('#fm-ops-modal');
  const summary = modal.getByRole('status');
  const refresh = modal.locator('#fm-ops-refresh-btn');
  const filter = modal.locator('#fm-ops-filter');
  await expect(summary).toHaveText('Операций пока нет');
  await expect(modal.locator('.fm-ops-head')).toHaveCount(0);
  await expect(modal.locator('#fm-ops-clear-btn')).toBeDisabled();
  await expect(refresh).toHaveCSS('width', '32px');
  await settleAnimations(modal);
  await page.screenshot({ path: testInfo.outputPath('operations-empty.png') });
  jobs = null;
  await refresh.click();
  await expect(summary).toContainText('Не удалось загрузить');
  jobs = [
    { job_id: 'abcdef01234567', op: 'copy', state: 'running', created_ts: 1785312000, progress: { bytes_total: 200, bytes_done: 84 } },
    { job_id: '0123456789', op: 'checksum', state: 'done', created_ts: 1785311900 },
  ];
  await refresh.click();
  await expect(modal.locator('.fm-ops-progress').first()).toHaveText('42%');
  await expect(modal.locator('.fm-ops-head')).toBeHidden();
  await filter.selectOption('errors');
  await expect(summary).toHaveText('По этому фильтру операций нет');
  await filter.selectOption('all');
  for (const size of sizes) {
    await page.setViewportSize(size);
    await expect(modal.locator('.fm-ops-row[data-state]')).toHaveCount(2);
    expect(await modal.locator('.fm-ops-list').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
    if (size.width === 393) await page.screenshot({ path: testInfo.outputPath('operations.png') });
  }
  await page.route('**/api/fileops/jobs/abcdef01234567/cancel', route => {
    jobs[0].state = 'canceled';
    return route.fulfill({ json: { ok: true, canceled: true } });
  });
  await modal.getByRole('button', { name: 'Отменить' }).click();
  await expect(modal.locator('.fm-ops-state').first()).toHaveText('Отменено');
  jobs = Array.from({ length: 30 }, (_, i) => ({ job_id: String(i + 1), state: 'queued', op: 'copy' }));
  await refresh.click();
  await expect(summary).toHaveText('Показано 30 из 30');
  await modal.locator('.fm-ops-list').evaluate(el => el.scrollTop = el.scrollHeight);
  await expect(modal.locator('.fm-ops-actions').last()).toBeInViewport();
  await expect(filter).toBeInViewport();
  await modal.locator('.modal-close').click();
  await page.setViewportSize({ width: 393, height: 850 });
  await menu.click();
  await page.locator('[data-fm-mobile-bookmark="edit"]').click();
  const bookmarks = page.locator('#fm-bookmarks-modal');
  const rows = bookmarks.locator('.fm-bm-row');
  await expect(rows.first()).toHaveCSS('background-image', /linear-gradient/);
  await settleAnimations(bookmarks);
  await page.screenshot({ path: testInfo.outputPath('bookmarks.png') });
  await bookmarks.locator('#fm-bookmarks-add-row-btn').click();
  await expect(rows.last().locator('.fm-bm-label')).toBeFocused();
  await rows.last().locator('.fm-bm-label').fill('Новая');
  await rows.last().getByRole('button', { name: 'Переместить закладку вверх' }).click();
  await expect(rows.nth((await rows.count()) - 2).locator('.fm-bm-label')).toHaveValue('Новая');
});

test('mobile bookmarks, remote connect and lite mode keep their controls accessible', async ({ page }) => {
  await openFiles(page);
  await page.locator('.fm-mobile-menu > summary').click();
  await page.locator('[data-fm-mobile-bookmark="edit"]').click();
  const bookmarks = page.locator('#fm-bookmarks-modal');
  await expect(bookmarks).toBeVisible();
  await settleAnimations(bookmarks);
  expect(await bookmarks.locator('.modal-body').evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
  await bookmarks.locator('.modal-close').click();
  await page.locator(`${left} .fm-target-select`).selectOption('remote');
  const connect = page.locator('#fm-connect-modal');
  await expect(connect).toBeVisible();
  await settleAnimations(connect);
  expect(await connect.locator('.modal-body').evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
  const button = await connect.locator('#fm-connect-ok-btn').boundingBox();
  expect(button.y + button.height).toBeLessThanOrEqual(850);
  await connect.locator('.modal-close').click();
  await page.locator(`${left} .fm-target-select`).selectOption('local');
  await page.route('**/api/capabilities', route => route.fulfill({ json: { storageUsb: { enabled: false }, remoteFs: { enabled: true, supported: false, arch: 'mips' } } }));
  await page.reload();
  await selectPanelView(page, 'files');
  await expect(page.locator('[data-fm-mobile-action="copy"]')).toBeHidden();
  await expect(page.locator('[data-fm-mobile-action="move"]')).toBeHidden();
  await expect(page.locator('[data-fm-mobile-action="upload"]')).toBeVisible();
  await expect(page.locator('[data-fm-mobile-action="download"]')).toBeVisible();
  await checkWorkspace(page, { width: 393, height: 850 });
});

test('mobile row menu renames in the active directory and preserves filename validation', async ({ page }) => {
  const renamed = [];
  await openFiles(page);
  await page.route('**/api/fs/rename', route => {
    renamed.push(route.request().postDataJSON());
    return route.fulfill({ json: { ok: true } });
  });
  await page.locator(`${left} .fm-row[data-name="routing.json"] [data-fm-row-menu]`).click();
  await expect(page.locator('#fm-context-menu .fm-context-kind')).toHaveText('Файл');
  await expect(page.locator('#fm-context-menu .fm-context-heading strong')).toHaveText('routing.json');
  await expect(page.locator('#fm-context-menu [data-action="compare"]')).toBeHidden();
  await page.locator('#fm-context-menu [data-action="rename"]').click();
  const modal = page.locator('#fm-rename-modal');
  await expect(modal).toBeVisible();
  await page.locator('#fm-rename-name').fill('../escape');
  await page.locator('#fm-rename-ok-btn').click();
  await expect(page.locator('#fm-rename-error')).toContainText('корректное имя');
  expect(renamed).toEqual([]);
  await page.locator('#fm-rename-name').fill('mobile-routing.json');
  await page.locator('#fm-rename-ok-btn').click();
  await expect(modal).toBeHidden();
  expect(renamed).toEqual([{ target: 'local', src: '/opt/var/routing.json', dst: '/opt/var/mobile-routing.json' }]);
});

test('mobile Monaco saves and protected files remain read only', async ({ page }) => {
  const requests = await openFiles(page);
  await page.locator(`${left} .fm-row[data-name="routing.json"] .fm-name`).click();
  const modal = page.locator('#fm-editor-modal');
  await page.locator('#fm-editor-engine-select').selectOption('monaco');
  const input = modal.locator('#fm-editor-monaco textarea.inputarea');
  await expect(input).toBeVisible();
  await input.focus();
  await page.keyboard.press('Control+End');
  await page.keyboard.insertText('\n// monaco phone');
  await page.locator('#fm-editor-save-btn').click();
  await expect.poll(() => requests.filter(item => item.api === 'write').length).toBe(1);
  expect(requests.at(-1).text).toContain('// monaco phone');
  await page.locator('#fm-editor-close-btn').click();
  await expect(modal).toBeHidden();
  await page.route('**/api/fs/read?**', route => route.fulfill({ json: { ok: true, text: 'protected content', protected: true } }));
  await page.locator(`${left} .fm-row[data-name="routing.json"] .fm-name`).click();
  await expect(modal).toBeVisible();
  await expect(page.locator('#fm-editor-warning')).toContainText('Править их нельзя');
  await expect(page.locator('#fm-editor-save-btn')).toBeDisabled();
  await page.locator('#fm-editor-close-btn').click();
  expect(requests.filter(item => item.api === 'write')).toHaveLength(1);
});
