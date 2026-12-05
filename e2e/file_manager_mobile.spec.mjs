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
    return { card: rect(card), list: rect(list), footer: rect(view.querySelector('.fm-mobile-actions')),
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
}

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
      const box = await menu.boundingBox();
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(size.width + 1);
      expect(box.y + box.height).toBeLessThanOrEqual(size.height + 1);
      const items = await menu.locator('button:visible').evaluateAll(nodes => nodes.map(node => {
        const label = node.querySelector('.xk-action-label, .fm-mobile-control-label, span:not(.xk-action-icon)');
        const icon = node.querySelector('.xk-action-icon');
        const box = node.getBoundingClientRect();
        return { width: box.width, label: label?.getBoundingClientRect().toJSON(), icon: icon?.getBoundingClientRect().toJSON() };
      }).filter(item => item.label));
      for (const item of items) {
        expect(item.width).toBeGreaterThan(150);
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
      await page.locator(`${left} .fm-row[data-name="routing.json"] [data-fm-row-menu]`).click();
      const context = page.locator('#fm-context-menu');
      await expect(context).toBeVisible();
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
  await page.locator(`${left} .fm-mobile-filter-toggle`).click();
  await page.locator(`${left} .fm-filter-input`).fill('routing');
  await expect(page.locator(`${left} .fm-row[data-name]`)).toHaveCount(1);
  await page.locator(`${left} .fm-filter-clear-btn`).click();
  await expect(page.locator(`${left} .fm-row[data-name]`)).toHaveCount(37);
  await page.locator(`${left} .fm-row[data-name="configs"] .fm-name`).click();
  await expect(page.locator(`${left} .fm-path-input`)).toHaveValue('/opt/var/configs');
  await page.locator(`${left} .fm-up-btn`).click();
  await expect(page.locator(`${left} .fm-path-input`)).toHaveValue('/opt/var');
});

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
  await page.locator(`${left} .fm-row[data-name="routing.json"] .fm-check-input`).check();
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
  await expect(page.locator('[data-fm-mobile-action="copy"]')).toHaveText('Загрузить');
  await expect(page.locator('[data-fm-mobile-action="move"]')).toHaveText('Скачать');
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
