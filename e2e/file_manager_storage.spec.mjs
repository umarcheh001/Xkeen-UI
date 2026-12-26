import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';

const disk = {
  id: 'Media0', product: 'USB DISK 3.0', manufacturer: '', serial: 'serial-1',
  size: 31042043904, state: 'active', port: '1', version: '3.20',
  ejectable: true, protected: true,
  partitions: [
    { media_id: 'Media0', partition_id: 'Partition3', uuid: 'opkg-uuid', label: 'OPKG',
      fstype: 'ext4', state: 'mounted', mountpoint: '/tmp/mnt/opkg-uuid',
      total: 5000000000, free: 4000000000, used_by: ['opkg'], protected: true,
      format_types: ['ext4', 'exfat'], labelable_format_types: ['ext4'],
      check_supported: true, label_tool: 'tune2fs', label_available: true },
    { media_id: 'Media0', partition_id: 'Partition4', uuid: 'test-uuid', label: 'KEEN2',
      fstype: 'ext4', state: 'mounted', mountpoint: '/tmp/mnt/test-uuid',
      total: 5000000000, free: 4900000000, used_by: ['cifs'], protected: false,
      format_types: ['ext4', 'exfat'], labelable_format_types: ['ext4'],
      check_supported: true, label_tool: 'tune2fs', label_available: true },
  ],
};

async function prepare(page, requests, availableDisks = [disk]) {
  const inventory = structuredClone(availableDisks);
  let formatSequence = 0;
  await page.route('**/api/capabilities', async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({ response, json: { ...data, storageUsb: { enabled: true, supported: true } } });
  });
  await page.route('**/api/storage/usb', async (route) => {
    await route.fulfill({ json: { ok: true, disks: inventory,
      items: inventory.flatMap((item) => item.partitions), ts: 1 } });
  });
  await page.route('**/api/storage/usb/*', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const body = route.request().postDataJSON();
    requests.push({ path, body });
    const operation = path.split('/').at(-1);
    const targetDisk = inventory.find((item) => item.id === body.media_id);
    const part = targetDisk?.partitions.find((item) => item.partition_id === body.partition_id);
    let createdIds = [];
    const newPart = (id, start, end) => ({
      media_id: targetDisk.id, partition_id: id, uuid: '', label: '', fstype: '',
      state: 'unmounted', used_by: [], protected: false, empty: false,
      start_sector: start, end_sector: end,
      format_types: ['ext4', 'exfat'], labelable_format_types: ['ext4'],
    });
    if (operation === 'repartition') {
      targetDisk.partitions = body.sizes_mib.map((_, index) => ({
        media_id: targetDisk.id, partition_id: `Partition${index + 1}`, uuid: '', label: '',
        fstype: '', state: 'unmounted', used_by: [], protected: false,
        format_types: ['ext4', 'exfat'], labelable_format_types: ['ext4'],
      }));
    } else if (operation === 'add') {
      const number = Math.max(0, ...targetDisk.partitions.map((item) => Number(item.partition_id.replace('Partition', '')))) + 1;
      const id = `Partition${number}`;
      targetDisk.partitions.push(newPart(id, body.start_sector, body.start_sector + body.size_mib * 2048 - 1));
      targetDisk.free_ranges = [];
      createdIds = [id];
    } else if (operation === 'delete') {
      targetDisk.partitions = targetDisk.partitions.filter((item) => item !== part);
    } else if (operation === 'split') {
      const id = `Partition${Math.max(...targetDisk.partitions.map((item) => Number(item.partition_id.replace('Partition', '')))) + 1}`;
      const boundary = part.start_sector + body.size_mib * 2048;
      targetDisk.partitions = targetDisk.partitions.filter((item) => item !== part);
      targetDisk.partitions.push(newPart(part.partition_id, part.start_sector, boundary - 1), newPart(id, boundary, part.end_sector));
      createdIds = [part.partition_id, id];
    } else if (operation === 'merge') {
      const merged = targetDisk.partitions.filter((item) => body.merge_parts.some((entry) => entry.partition_id === item.partition_id));
      targetDisk.partitions = targetDisk.partitions.filter((item) => !merged.includes(item));
      targetDisk.partitions.push(newPart(part.partition_id, Math.min(...merged.map((item) => item.start_sector)),
        Math.max(...merged.map((item) => item.end_sector))));
      createdIds = [part.partition_id];
    } else if (operation === 'format') {
      const wasMounted = part.state === 'mounted';
      part.uuid = `formatted-${++formatSequence}`;
      part.fstype = body.fstype;
      part.label = '';
      part.state = wasMounted ? 'mounted' : 'unmounted';
    } else if (operation === 'unmount') {
      part.state = 'unmounted';
    } else if (operation === 'mount') {
      part.state = 'mounted';
    } else if (operation === 'label') {
      part.label = body.label;
    }
    await route.fulfill({ json: { ok: true, created_partition_ids: createdIds, status: [{ status: 'message' }] } });
  });
  await page.goto('/');
  await selectPanelView(page, 'files');
  if (await page.locator('.fm-mobile-menu > summary').isVisible()) {
    if (!await page.locator('.fm-mobile-menu').evaluate(node => node.open)) await page.locator('.fm-mobile-menu > summary').click();
    await expect.poll(() => page.locator('.fm-mobile-menu-panel').evaluate(node => node.matches(':popover-open'))).toBe(true);
  }
  await page.locator('#fm-volumes-btn').click();
  await expect(page.locator('#fm-volumes-modal')).toBeVisible();
  return inventory;
}

test('USB manager shows disks and protects OPKG while formatting another partition', async ({ page }) => {
  const requests = [];
  await page.setViewportSize({ width: 2560, height: 1360 });
  await prepare(page, requests);
  if (process.env.XKEEN_STORAGE_VISUAL) await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  const wide = await page.locator('#fm-volumes-modal .modal-content').evaluate((element) => ({
    left: element.getBoundingClientRect().left,
    top: element.getBoundingClientRect().top,
    width: element.getBoundingClientRect().width,
    height: element.getBoundingClientRect().height,
  }));
  expect(wide.width).toBeGreaterThanOrEqual(1240);
  expect(wide.height).toBeGreaterThanOrEqual(940);
  expect(wide.top).toBeLessThanOrEqual(65);
  expect(wide.left).toBeGreaterThan(600);
  if (process.env.XKEEN_STORAGE_VISUAL) await page.screenshot({ path: '.tmp/storage-usb/overview-wide.png' });
  await expect(page.locator('.fm-volume-disk-head')).toContainText('USB DISK 3.0');
  await expect(page.locator('[data-act="eject"] .fm-volume-eject-label')).toBeVisible();
  await expect(page.locator('[data-act="eject"] .fm-volume-eject-mobile')).toBeHidden();
  const opkg = page.locator('.fm-volumes-table tr').filter({ hasText: 'OPKG' });
  await expect(opkg.getByRole('button', { name: 'Форматировать' })).toBeDisabled();
  await expect(opkg.getByRole('button', { name: 'Отключить' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Безопасно извлечь' })).toBeDisabled();
  await expect(opkg.getByRole('button', { name: 'Форматировать' }).locator('svg')).toBeVisible();

  const testPart = page.locator('.fm-volumes-table tr').filter({ hasText: 'KEEN2' });
  await testPart.getByRole('button', { name: 'Форматировать' }).click();
  const form = page.locator('#fm-volume-form');
  if (process.env.XKEEN_STORAGE_VISUAL) await page.screenshot({ path: '.tmp/storage-usb/format.png' });
  await form.getByLabel('Метка тома').fill('CUSTOM');
  await form.getByLabel(/Для подтверждения/).fill('KEEN2');
  await form.getByRole('button', { name: 'Форматировать' }).click();
  await expect(page.locator('#fm-volumes-progress')).toBeVisible();
  await expect.poll(() => requests.length).toBe(4);
  expect(requests[0]).toEqual({
    path: '/api/storage/usb/format',
    body: { media_id: 'Media0', partition_id: 'Partition4', uuid: 'test-uuid',
      fstype: 'ext4', confirm: 'FORMAT Media0/Partition4' },
  });
  expect(requests.slice(1).map((item) => item.path)).toEqual([
    '/api/storage/usb/unmount', '/api/storage/usb/label', '/api/storage/usb/mount',
  ]);
  expect(requests[2].body.label).toBe('CUSTOM');
  await expect(page.locator('#fm-volumes-progress')).toBeHidden();
});

test('USB manager remains usable on a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await prepare(page, []);
  await expect(page.locator('.fm-volume-disk-head')).toBeVisible();
  await expect(page.locator('.fm-volume-table-wrap')).toBeVisible();
  const refresh = page.locator('#fm-volumes-modal .modal-header #fm-volumes-refresh-btn');
  await expect(refresh).toBeVisible();
  const reloaded = page.waitForResponse('**/api/storage/usb');
  await refresh.click();
  await reloaded;
  await expect(refresh).toBeEnabled();
  expect(await page.locator('#fm-volumes-modal .modal-body').evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
  await expect(page.locator('.fm-volumes-table thead')).toBeHidden();
  await expect(page.locator('.fm-volume-actions').first()).toBeVisible();
});

for (const theme of ['dark', 'light']) {
  test(`mobile USB More stays inside its partition without flashing or jumping in ${theme}`, async ({ page }, testInfo) => {
    await page.addInitScript(theme => localStorage.setItem('xkeen-theme', theme), theme);
    await page.setViewportSize({ width: 393, height: 850 });
    const requests = [];
    const storage = structuredClone(disk);
    storage.partitions.push(...Array.from({ length: 3 }, (_, i) => ({ ...disk.partitions[1], partition_id: `Partition${i + 5}`, label: `USB-${i}` })));
    await prepare(page, requests, [storage]);
    const modal = page.locator('#fm-volumes-modal');
    await settleAnimations(modal);
    await expect(modal.locator('[data-act="eject"] .fm-volume-eject-mobile')).toBeVisible();
    await expect(modal.locator('[data-act="eject"] .fm-volume-eject-label')).toBeHidden();
    const row = modal.locator('.fm-volume-partition').nth(1);
    const more = row.locator('[data-act="more"]');
    const extra = row.locator('.fm-volume-extra');
    await more.scrollIntoViewIfNeeded();
    await expect(more).toHaveAttribute('aria-expanded', 'false');
    const original = await more.evaluate(button => {
      const modal = button.closest('.modal'), body = modal.querySelector('.modal-body');
      window.__usbPartition = button.closest('tbody');
      return { top: body.scrollTop, width: body.clientWidth, height: modal.querySelector('.modal-content').getBoundingClientRect().height };
    });
    for (let repeat = 0; repeat < 3; repeat++) {
      await more.click();
      await expect(more).toHaveAttribute('aria-expanded', 'true');
      await expect(extra).toBeVisible();
      const frames = await modal.evaluate(async modal => {
        const frames = [], content = modal.querySelector('.modal-content'), body = modal.querySelector('.modal-body');
        for (let frame = 0; frame < 12; frame++) {
          await new Promise(requestAnimationFrame);
          const box = content.getBoundingClientRect();
          frames.push({ top: body.scrollTop, width: body.clientWidth, height: box.height,
            opacity: getComputedStyle(content).opacity, translate: getComputedStyle(content).translate,
            animations: content.getAnimations().length,
            samePartition: modal.contains(window.__usbPartition) });
        }
        return frames;
      });
      for (const frame of frames) {
        expect(frame.top).toBeCloseTo(original.top, 0);
        expect(frame.width).toBe(original.width);
        expect(frame.height).toBeCloseTo(original.height, 0);
        expect(frame.opacity).toBe('1');
        expect(['none', '0px', '0px 0px']).toContain(frame.translate);
        expect(frame.animations).toBe(0);
        expect(frame.samePartition).toBe(true);
      }
      await more.click();
      await expect(extra).toBeHidden();
    }
    expect(requests).toEqual([]);
    await more.click();
    const buttons = await extra.locator('button').evaluateAll(nodes => nodes.slice(0, 2).map(node => node.getBoundingClientRect().toJSON()));
    expect(Math.abs(buttons[0].y - buttons[1].y)).toBeLessThan(1);
    await modal.screenshot({ path: testInfo.outputPath(`usb-mobile-${theme}.png`) });
    for (const size of [{ width: 320, height: 580 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(size);
      await settleAnimations(modal);
      expect(await modal.locator('.modal-body').evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
      const close = await modal.locator('#fm-volumes-close-btn').boundingBox();
      expect(close.y).toBeGreaterThanOrEqual(0);
      expect(close.y + close.height).toBeLessThanOrEqual(size.height);
    }
    await modal.locator('#fm-volumes-close-btn').click();
    await expect(modal).toBeHidden();
  });
}

test.describe('phone storage', () => {
  test.use({ isMobile: true, hasTouch: true, viewport: { width: 393, height: 700 } });

  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  });

  test('glass cards keep identifiers and formatting in More and return to the same partition', async ({ page }, testInfo) => {
    const requests = [];
    const uuid = '55fb8d1d-7827-4210-9179-95edd7a6bcd2';
    const swap = { ...disk.partitions[1], partition_id: 'Partition1', label: '', mountpoint: '',
      fstype: 'swap', used_by: ['swap'], total: 1400000000, free: 1400000000 };
    const data = { ...disk.partitions[1], partition_id: 'Partition2', label: 'KEENETIC', uuid };
    await prepare(page, requests, [{ ...disk, partitions: [swap, data, disk.partitions[0],
      { ...data, partition_id: 'Partition4', label: 'LONG_VOLUME_NAME_FOR_NARROW_SCREEN' },
      { ...data, partition_id: 'Partition5', state: 'unmounted', used_by: [] }] }]);
    const modal = page.locator('#fm-volumes-modal');
    const body = modal.locator('.modal-body');
    const cards = modal.locator('.fm-volume-partition');
    const row = cards.nth(1);
    const more = row.locator('[data-act="more"]');
    const format = row.locator('[data-act="format"]');
    await expect(modal.locator('#fm-volumes-summary')).toHaveText('1 накопитель · 5 разделов');
    const refresh = modal.locator('.modal-header #fm-volumes-refresh-btn');
    const close = modal.locator('.modal-header #fm-volumes-close-btn');
    async function checkHeader() {
      const a = await refresh.boundingBox(), b = await close.boundingBox();
      expect(a.width).toBe(32);
      expect(a.height).toBe(32);
      expect(a.width).toBe(b.width);
      expect(a.height).toBe(b.height);
      expect(a.y).toBeCloseTo(b.y, 0);
      expect(b.x - a.x - a.width).toBeGreaterThanOrEqual(4);
      expect(b.x - a.x - a.width).toBeLessThanOrEqual(10);
    }
    await expect(format).toBeHidden();
    await expect(cards.first().locator('.fm-volume-actions button')).toHaveCount(2);
    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
      await settleAnimations(modal);
      await checkHeader();
      for (const surface of [modal.locator('.modal-content'), modal.locator('.fm-volume-disk-head'), row, more]) {
        await expect(surface).toHaveCSS('background-image', /linear-gradient/);
      }
      await expect(more).toBeInViewport({ ratio: 1 });
      await modal.screenshot({ path: testInfo.outputPath(`usb-glass-${theme}.png`) });
    }
    await more.tap();
    await expect(row.locator('.fm-volume-extra')).toContainText(uuid);
    await expect(format).toBeEnabled();
    await modal.screenshot({ path: testInfo.outputPath('usb-glass-more.png') });
    for (const size of [{ width: 320, height: 580 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(size);
      await settleAnimations(modal);
      await checkHeader();
      expect(await body.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      await expect(row.locator('.fm-volume-extra [data-act="format"]')).toBeVisible();
      expect(await modal.locator('.fm-volume-text-btn:visible').evaluateAll(buttons =>
        buttons.every(b => b.clientWidth >= b.scrollWidth - 1 && b.getBoundingClientRect().height >= 44))).toBe(true);
      await modal.screenshot({ path: testInfo.outputPath(`usb-glass-${size.width}.png`) });
    }
    await format.scrollIntoViewIfNeeded();
    const top = await body.evaluate(el => el.scrollTop);
    await format.tap();
    await expect(modal.locator('#fm-volumes-list')).toBeHidden();
    await expect(refresh).toBeHidden();
    await expect(modal.locator('[name="confirmation"]')).toHaveCSS('background-image', /linear-gradient/);
    await modal.locator('[data-close-action]').tap();
    await expect(format).toBeFocused();
    expect(await body.evaluate(el => el.scrollTop)).toBeCloseTo(top, 0);
    await page.setViewportSize({ width: 1024, height: 768 });
    await expect(row.locator('.fm-volume-actions [data-act="format"]')).toBeVisible();
    await expect(row.locator('.fm-volume-name')).toContainText(uuid);
    expect(requests).toEqual([]);
  });

  test('four-partition layout scrolls through warnings and controls on a short phone', async ({ page }, testInfo) => {
    const requests = [];
    await prepare(page, requests, [{ ...disk, partitionable: true, protected: false, partitions: [disk.partitions[1]] }]);
    const modal = page.locator('#fm-volumes-modal');
    await modal.locator('[data-act="repartition"]').tap();
    await modal.locator('[data-count="4"]').tap();
    await expect(modal.locator('.fm-layout-row')).toHaveCount(4);
    await modal.screenshot({ path: testInfo.outputPath('usb-glass-layout.png'), animations: 'disabled' });
    for (const size of [{ width: 320, height: 580 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(size);
      await settleAnimations(modal);
      expect(await modal.locator('.modal-body').evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      for (const selector of ['[data-size-range="0"]', '[data-volume-label="3"]', '.fm-layout-warning', '[name="confirmation"]', '.fm-volume-commit']) {
        const control = modal.locator(selector);
        await control.evaluate(el => el.scrollIntoView({ block: 'center', behavior: 'instant' }));
        await expect(control).toBeInViewport({ ratio: 1 });
      }
    }
    await modal.getByRole('button', { name: 'Отмена' }).tap();
    await expect(modal.locator('#fm-volumes-list')).toBeVisible();
    expect(requests).toEqual([]);
  });
});

test('USB manager submits a confirmed layout for the selected disk', async ({ page }) => {
  const requests = [];
  const spare = { ...disk, id: 'Media1', product: 'Storage Media', serial: 'spare-serial',
    size: 16231956480, protected: false, partitionable: true,
    partitions: [{ ...disk.partitions[1], media_id: 'Media1', partition_id: 'Partition1',
      uuid: 'spare-uuid', label: 'DATA', used_by: [], mountpoint: '/tmp/mnt/spare-uuid' }] };
  await page.setViewportSize({ width: 1440, height: 960 });
  await prepare(page, requests, [disk, spare]);
  if (process.env.XKEEN_STORAGE_VISUAL) await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  if (process.env.XKEEN_STORAGE_VISUAL) await page.screenshot({ path: '.tmp/storage-usb/overview.png' });
  const spareSection = page.locator('.fm-volume-disk').filter({ hasText: 'Storage Media' });
  await spareSection.getByRole('button', { name: 'Разметить' }).click();
  const form = page.locator('#fm-volume-form');
  await expect(page.locator('#fm-volumes-list')).toBeHidden();
  await form.locator('.fm-layout-count').getByRole('button', { name: '3' }).click();
  await expect(form.locator('input[name="size_gib"]')).toHaveCount(2);
  expect(await form.locator('.fm-layout-segment').allTextContents()).toEqual(['1', '2', '3']);
  await expect(form.locator('.fm-layout-count').getByRole('button', { name: '3' })).toHaveAttribute('aria-pressed', 'true');
  const before = await form.locator('[data-partition-size="2"]').textContent();
  await form.locator('input[type="range"]').first().focus();
  await form.locator('input[type="range"]').first().press('ArrowRight');
  await expect(form.locator('[data-partition-size="2"]')).not.toHaveText(before);
  await form.locator('input[name="size_gib"]').first().fill('2');
  await form.locator('input[name="size_gib"]').last().fill('4');
  await form.getByLabel('Метка раздела 1').fill('SYSTEM');
  await form.getByLabel('Метка раздела 2').fill('MEDIA');
  await form.getByLabel('Метка раздела 3').fill('BACKUP');
  await form.getByLabel(/Для подтверждения/).fill('Media1');
  if (process.env.XKEEN_STORAGE_VISUAL) await page.screenshot({ path: '.tmp/storage-usb/layout.png' });
  await form.getByRole('button', { name: 'Создать разделы' }).click();
  await expect(page.locator('#fm-volumes-progress')).toBeVisible();
  await expect.poll(() => requests.length, { timeout: 30000 }).toBe(7);
  expect(requests[0]).toEqual({ path: '/api/storage/usb/repartition', body: {
    media_id: 'Media1', serial: 'spare-serial',
    expected_parts: [{ partition_id: 'Partition1', uuid: 'spare-uuid' }],
    sizes_mib: [2048, 4096, 0], confirm: 'REPARTITION Media1/spare-serial',
  } });
  expect(requests.slice(1).map((item) => item.path)).toEqual([
    '/api/storage/usb/format', '/api/storage/usb/label',
    '/api/storage/usb/format', '/api/storage/usb/label',
    '/api/storage/usb/format', '/api/storage/usb/label',
  ]);
  expect(requests.filter((item) => item.path.endsWith('/label')).map((item) => item.body.label))
    .toEqual(['SYSTEM', 'MEDIA', 'BACKUP']);
  await expect(page.locator('#fm-volumes-progress')).toBeHidden();
});

test('partition editor fits a phone viewport', async ({ page }) => {
  // Native details can open before the lazy file-manager module has loaded.
  await page.addInitScript(() => document.addEventListener('DOMContentLoaded', () => {
    document.querySelector('.fm-mobile-menu').open = true;
  }));
  const spare = { ...disk, id: 'Media1', product: 'Storage Media', serial: 'spare-serial',
    size: 16231956480, protected: false, partitionable: true,
    partitions: [{ ...disk.partitions[1], media_id: 'Media1', partition_id: 'Partition1',
      uuid: 'spare-uuid', label: 'DATA', used_by: [] }] };
  await page.setViewportSize({ width: 390, height: 800 });
  await prepare(page, [], [spare]);
  if (process.env.XKEEN_STORAGE_VISUAL) await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await page.getByRole('button', { name: 'Разметить' }).click();
  await expect(page.locator('#fm-volume-form .fm-layout-bar')).toBeVisible();
  const bounds = await page.locator('#fm-volumes-modal .modal-content').evaluate((element) => ({
    left: element.getBoundingClientRect().left, right: element.getBoundingClientRect().right,
  }));
  expect(bounds.left).toBeGreaterThanOrEqual(0);
  expect(bounds.right).toBeLessThanOrEqual(390);
  if (process.env.XKEEN_STORAGE_VISUAL) await page.screenshot({ path: '.tmp/storage-usb/layout-mobile.png' });
  await page.getByRole('button', { name: 'Назад к накопителям' }).click();
  await expect(page.locator('#fm-volumes-list')).toBeVisible();
});

test('one partition and local add, delete, split and merge workflows', async ({ page }) => {
  const requests = [];
  const spare = { ...disk, id: 'Media1', product: 'Storage Media', serial: 'spare-serial',
    size: 4294967296, protected: false, partitionable: true, sector_size: 512,
    free_ranges: [{ start_sector: 4196352, end_sector: 8388607, size_bytes: 2146435072 }],
    partitions: [{ ...disk.partitions[1], media_id: 'Media1', partition_id: 'Partition1',
      uuid: 'spare-uuid', label: 'LAB', used_by: [], empty: true,
      start_sector: 2048, end_sector: 4196351 }] };
  const inventory = await prepare(page, requests, [spare]);
  const section = page.locator('.fm-volume-disk').filter({ hasText: 'Storage Media' });
  await expect(section.getByRole('button', { name: 'Добавить' })).toBeEnabled();
  await section.getByRole('button', { name: 'Разметить' }).click();
  await expect(page.locator('[data-count="1"]')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('.fm-layout-row')).toHaveCount(1);
  await page.locator('[data-close-action]').first().click();

  await section.getByRole('button', { name: 'Добавить' }).click();
  await page.locator('#fm-volume-form [data-volume-label="0"]').fill('NEW');
  await page.locator('#fm-volume-form [name="confirmation"]').fill('Media1');
  await page.locator('#fm-volume-form button[type="submit"]').click();
  await expect(page.locator('#fm-volumes-progress')).toBeHidden({ timeout: 30000 });
  expect(requests.find((item) => item.path.endsWith('/add')).body.start_sector).toBe(4196352);
  await expect(section).toContainText('NEW');

  const added = section.locator('.fm-volumes-table tr').filter({ hasText: 'NEW' });
  await added.getByRole('button', { name: 'Ещё' }).click();
  await added.locator('xpath=following-sibling::tr[1]').getByRole('button', { name: 'Удалить' }).click();
  await page.locator('#fm-volume-form [name="confirmation"]').fill('Media1');
  await page.locator('#fm-volume-form button[type="submit"]').click();
  await expect(page.locator('#fm-volumes-progress')).toBeHidden({ timeout: 30000 });
  expect(requests.some((item) => item.path.endsWith('/delete'))).toBe(true);

  const original = section.locator('.fm-volumes-table tr').filter({ hasText: 'LAB' });
  await original.getByRole('button', { name: 'Ещё' }).click();
  await original.locator('xpath=following-sibling::tr[1]').getByRole('button', { name: 'Разделить' }).click();
  await page.locator('#fm-volume-form [data-volume-label="0"]').fill('LEFT');
  await page.locator('#fm-volume-form [data-volume-label="1"]').fill('RIGHT');
  await page.locator('#fm-volume-form [name="confirmation"]').fill('Media1');
  await page.locator('#fm-volume-form button[type="submit"]').click();
  await expect(page.locator('#fm-volumes-progress')).toBeHidden({ timeout: 30000 });
  expect(requests.some((item) => item.path.endsWith('/split'))).toBe(true);
  await expect(section).toContainText('RIGHT');

  inventory[0].partitions.forEach((item) => { item.state = 'mounted'; item.empty = true; });
  await page.locator('#fm-volumes-refresh-btn').click();
  const left = section.locator('.fm-volumes-table tr').filter({ hasText: 'LEFT' });
  await left.getByRole('button', { name: 'Ещё' }).click();
  await left.locator('xpath=following-sibling::tr[1]').getByRole('button', { name: 'Объединить' }).click();
  await page.getByRole('checkbox', { name: /RIGHT/ }).check();
  await page.locator('#fm-volume-form [data-volume-label="0"]').fill('JOINED');
  await page.locator('#fm-volume-form [name="confirmation"]').fill('Media1');
  await page.locator('#fm-volume-form button[type="submit"]').click();
  await expect(page.locator('#fm-volumes-progress')).toBeHidden({ timeout: 30000 });
  expect(requests.some((item) => item.path.endsWith('/merge'))).toBe(true);
  await expect(section).toContainText('JOINED');
});
