import { test, expect, selectPanelView, openMihomoConfig, clickMihomoEditorAction, settleAnimations } from './fixtures.mjs';


const AMNEZIA_LOCATIONS = [
  'FI', 'DE', 'FR', 'GB', 'NL', 'SE', 'NO', 'PL', 'ES', 'IT',
  'CH', 'AT', 'BE', 'CZ', 'DK', 'EE', 'GR', 'HU', 'IE', 'IS',
  'LT', 'LU', 'LV', 'PT', 'RO', 'SK', 'SI', 'US-EAST', 'CA', 'BR',
  'AU', 'JP', 'KR', 'SG', 'HK', 'AE', 'TR', 'KZ', 'IN', 'ID',
].map((code) => ({ code, name: `Location ${code}` }));


async function openMihomoImport(page) {
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('#view-mihomo')).toBeVisible();
  await openMihomoConfig(page);
  const menu = page.locator('.xk-mihomo-menu');
  await menu.locator('summary').click();
  await expect(page.locator('#mihomo-import-node-btn')).toBeVisible();
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await expect(page.locator('#mihomo-import-modal')).toBeVisible();
}

test('source textarea keeps the shared preview line height after module CSS loads', async ({ page }) => {
  await page.goto('/');
  await openMihomoImport(page);
  const ratio = await page.locator('#mihomo-import-input').evaluate(node => {
    const css = getComputedStyle(node);
    return parseFloat(css.lineHeight) / parseFloat(css.fontSize);
  });
  expect(ratio).toBeCloseTo(1.35, 2);
});


test('Amnezia Premium locations use compact flags and a two-column scroller', async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 960 });
  await page.route('**/api/mihomo/amnezia-premium/locations', (route) => route.fulfill({
    json: { ok: true, locations: AMNEZIA_LOCATIONS },
  }));
  await page.goto('/');
  await openMihomoImport(page);

  await page.locator('#mihomo-import-mode').selectOption('amnezia-premium');
  await page.locator('#mihomo-import-input').fill('vpn://fixture-key');
  await page.locator('#mihomo-import-parse-btn').click();

  const shell = page.locator('#mihomo-import-amnezia-locations');
  await expect(shell.locator('.mihomo-import-amnezia-location-cb')).toHaveCount(40);

  const layout = await shell.evaluate((node) => {
    const flag = node.querySelector('.xk-mi-amnezia-location-flag');
    const svg = flag?.querySelector('svg');
    const flagRect = flag?.getBoundingClientRect();
    const svgRect = svg?.getBoundingClientRect();
    return {
      columns: getComputedStyle(node).gridTemplateColumns.split(' ').filter(Boolean).length,
      clientHeight: node.clientHeight,
      scrollHeight: node.scrollHeight,
      flagWidth: flagRect?.width,
      flagHeight: flagRect?.height,
      svgWidth: svgRect?.width,
      svgHeight: svgRect?.height,
    };
  });

  expect(layout.columns).toBe(2);
  expect(layout.clientHeight).toBeGreaterThanOrEqual(172);
  expect(layout.scrollHeight).toBeGreaterThan(layout.clientHeight);
  expect(layout.flagWidth).toBe(20);
  expect(layout.flagHeight).toBe(14);
  expect(layout.svgWidth).toBeGreaterThanOrEqual(12);
  expect(layout.svgWidth).toBeLessThanOrEqual(20);
  expect(layout.svgHeight).toBeGreaterThanOrEqual(10);
  expect(layout.svgHeight).toBeLessThanOrEqual(14);
  const usEastFlag = shell.locator('.xk-mi-amnezia-location-row:has([data-location-code="US-EAST"]) .xk-mi-amnezia-location-flag');
  await expect(usEastFlag).toHaveAttribute('data-country', 'US');
  await expect(usEastFlag.locator('svg')).toBeVisible();
});


test('phone Amnezia Premium key, locations and result fit the import dialog', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 360, height: 700 });
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-liquid-glass', '1');
    localStorage.setItem('xkeen-theme', 'dark');
  });
  const locations = [
    { code: 'DE', name: 'Германия' },
    { code: 'US-EAST', name: 'Соединённые Штаты Америки (восток)' },
    { code: 'AE', name: 'Объединённые Арабские Эмираты' },
    { code: 'PL', name: 'Польша' },
    { code: 'FI', name: 'Финляндия' },
    { code: 'NL', name: 'Нидерланды' },
    { code: 'JP', name: 'Япония' },
  ];
  await page.route('**/api/mihomo/amnezia-premium/locations', route => route.fulfill({
    json: route.request().postDataJSON().text === 'vpn://invalid'
      ? { ok: false, error: 'Проверьте ключ и состояние подписки.' }
      : { ok: true, locations },
  }));
  const requests = [];
  await page.route('**/api/mihomo/parse/amnezia-premium', route => {
    const codes = route.request().postDataJSON().server_country_codes;
    requests.push(codes);
    return route.fulfill({ json: { ok: true, proxies: codes.map(code => ({
      proxy_name: `Amnezia-${code}`, proxy_yaml: `- name: Amnezia-${code}\n  type: wireguard\n  server: example.test\n  port: 1234\n`,
    })) } });
  });
  await page.goto('/');
  await openMihomoImport(page);
  const modal = page.locator('#mihomo-import-modal');
  const submit = modal.locator('#mihomo-import-parse-btn');
  const shell = modal.locator('#mihomo-import-amnezia-locations');
  const count = modal.locator('#mihomo-import-amnezia-locations-count');
  const review = modal.locator('#mihomo-import-review-btn');
  const status = modal.locator('#mihomo-import-status');
  const input = modal.locator('#mihomo-import-input');
  const capture = name => page.screenshot({ path: testInfo.outputPath(name + '.png'), animations: 'disabled' });
  await modal.locator('#mihomo-import-mode').selectOption('amnezia-premium');
  await input.fill('vpn://' + 'synthetic'.repeat(100));
  await capture('key');
  await submit.click();
  await expect(shell.locator('input')).toHaveCount(locations.length);
  await expect(shell).toBeInViewport({ ratio: 1 });
  await expect(submit).toBeDisabled();
  await capture('loaded');
  await modal.locator('#mihomo-import-amnezia-locations-all-btn').click();
  await expect(count).toContainText('7 из 7');
  await modal.locator('#mihomo-import-amnezia-locations-none-btn').click();
  await expect(count).toContainText('0 из 7');
  await expect(submit).toBeDisabled();
  await shell.locator('[data-location-code="US-EAST"]').check();
  await expect(count).toContainText('1 из 7');
  expect(requests).toEqual([]);
  for (const [width, height, theme, glass] of [
    [320, 568, 'light', true], [390, 844, 'dark', false], [680, 360, 'light', false], [360, 700, 'dark', true],
  ]) {
    await page.setViewportSize({ width, height });
    await page.evaluate(({ theme, glass }) => {
      window.XKeen.ui.applyTheme(theme);
      document.documentElement.toggleAttribute('data-xk-liquid-glass', glass);
    }, { theme, glass });
    await count.scrollIntoViewIfNeeded();
    await expect(submit).toBeInViewport({ ratio: 1 });
    await expect(shell.locator('label:has(:checked)')).toHaveCSS('background-image', glass ? /linear-gradient/ : 'none');
    expect(await modal.evaluate(node => ['.xk-mi-body', '.xk-mi-footer', '#mihomo-import-amnezia-locations', '.xk-mi-amnezia-location-row']
      .every(selector => [...node.querySelectorAll(selector)].every(el => el.scrollWidth <= el.clientWidth + 1)))).toBe(true);
    await capture(`locations-${width}`);
  }
  await capture('selected');
  await submit.click();
  await expect(review).toBeEnabled();
  await expect(status).toBeInViewport({ ratio: 1 });
  await expect(review).toBeInViewport({ ratio: 1 });
  await capture('result');
  expect(requests).toEqual([['US-EAST']]);
  await modal.locator('#mihomo-import-preview-toggle').click();
  await expect(modal.locator('.cm-content')).toContainText('Amnezia-US-EAST');
  await expect(modal.locator('.xk-mi-preview-wrap')).toBeInViewport({ ratio: 1 });
  await capture('preview');
  await modal.locator('#mihomo-import-preview-toggle').click();
  await shell.locator('[data-location-code="JP"]').check();
  await expect(review).toBeHidden();
  await expect(submit).toBeEnabled();
  await input.fill('vpn://invalid');
  await expect(shell).toBeHidden();
  await expect(submit).toHaveText('Распознать');
  await submit.click();
  await expect(status).toHaveClass(/error/);
  await expect(status).toBeInViewport({ ratio: 1 });
  await capture('error');
  expect(requests).toEqual([['US-EAST']]);
});

test('Mihomo import compact form is draggable, remembers its position, and keeps the refresh interval compact', async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 960 });
  await page.addInitScript(() => {
    localStorage.removeItem('xk.modal.state.v1.mihomo-import-source-v3');
  });
  await page.goto('/');
  await openMihomoImport(page);

  const content = page.locator('#mihomo-import-modal .modal-content');
  const header = page.locator('#mihomo-import-modal .modal-header');
  const start = await content.boundingBox();
  const headerBox = await header.boundingBox();
  if (!start || !headerBox) throw new Error('Mihomo import modal geometry is unavailable');

  await page.mouse.move(headerBox.x + 180, headerBox.y + 20);
  await page.mouse.down();
  await page.mouse.move(headerBox.x + 270, headerBox.y + 80, { steps: 8 });
  await page.mouse.up();

  await expect.poll(async () => (await content.boundingBox())?.x || 0).toBeGreaterThan(start.x + 50);
  const moved = await content.boundingBox();
  if (!moved) throw new Error('Mihomo import modal did not move');

  await page.locator('#mihomo-import-close-btn').click();
  await expect(page.locator('#mihomo-import-modal')).toBeHidden();
  await openMihomoImport(page);
  const restored = await content.boundingBox();
  if (!restored) throw new Error('Mihomo import modal position was not restored');
  expect(Math.abs(restored.x - moved.x)).toBeLessThanOrEqual(2);
  expect(Math.abs(restored.y - moved.y)).toBeLessThanOrEqual(2);

  const intervalWidth = await page.locator('#mihomo-import-xray-interval').evaluate(
    (input) => Number.parseFloat(getComputedStyle(input).width),
  );
  expect(intervalWidth).toBe(64);
});


test('Mihomo import opens as a compact source form and expands into the Operator workbench', async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 960 });
  await page.addInitScript(() => {
    localStorage.removeItem('xk.modal.state.v1.mihomo-import');
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await expect(page.locator('#view-mihomo')).toBeVisible();
  await openMihomoConfig(page);
  const menu = page.locator('.xk-mihomo-menu');
  await menu.locator('summary').click();
  await expect(page.locator('#mihomo-import-node-btn')).toBeVisible();

  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await expect(page.locator('#mihomo-import-modal')).toBeVisible();
  await expect(page.locator('#mihomo-import-modal .modal-resizer')).toBeHidden();

  const before = await page.locator('#mihomo-import-modal .xk-mi-preview-wrap').evaluate((node) => {
    const content = document.querySelector('#mihomo-import-modal .modal-content');
    const style = getComputedStyle(node);
    const contentStyle = content ? getComputedStyle(content) : null;
    return {
      previewHeight: node.getBoundingClientRect().height,
      contentHeight: content ? content.getBoundingClientRect().height : 0,
      contentWidth: content ? content.getBoundingClientRect().width : 0,
      gridRows: contentStyle ? contentStyle.gridTemplateRows : '',
      previewFlexGrow: style.flexGrow,
    };
  });

  expect(before.contentWidth).toBeLessThanOrEqual(760);
  expect(before.previewHeight).toBe(0);
  await expect(page.locator('#mihomo-import-groups-block')).toBeHidden();

  await page.locator('#mihomo-import-input').fill(
    'vless://11111111-1111-1111-1111-111111111111@example.com:443?encryption=none&type=tcp#compact',
  );
  await page.locator('#mihomo-import-parse-btn').click();
  await expect(page.locator('#mihomo-import-review-btn')).toBeEnabled();
  const reviewButton = page.locator('#mihomo-import-review-btn');
  await expect(reviewButton).toHaveClass(/xk-mi-review-attention/);
  await expect(reviewButton.locator('.xk-mi-review-ring')).toHaveCSS('animation-name', 'xk-mi-review-pulse');
  await expect(page.locator('#mihomo-import-modal .modal-resizer')).toBeHidden();
  await expect(page.locator('#mihomo-import-groups-block')).toBeVisible();
  await expect(page.locator('#mihomo-import-modal .xk-mi-panel--preview')).toBeHidden();
  const content = page.locator('#mihomo-import-modal .modal-content');
  await settleAnimations(content);
  const motion = await page.locator('#mihomo-import-preview-toggle').evaluate(button => {
    const content = button.closest('.modal-content');
    const before = content.getBoundingClientRect();
    button.click();
    const animation = content.getAnimations().find(item => item.effect.getKeyframes()[0].scale);
    animation.pause();
    animation.currentTime = 0;
    const start = content.getBoundingClientRect();
    animation.play();
    return { before: before.toJSON(), start: start.toJSON() };
  });
  expect(motion.start.width).toBeCloseTo(motion.before.width, 0);
  expect(motion.start.left).toBeCloseTo(motion.before.left, 0);
  await settleAnimations(content);
  await expect(page.locator('#mihomo-import-modal .modal-resizer')).toBeVisible();
  await expect(page.locator('#mihomo-import-modal .xk-mi-panel--preview')).toBeVisible();

  const expanded = await page.locator('#mihomo-import-modal .xk-mi-preview-wrap').evaluate((node) => {
    const content = document.querySelector('#mihomo-import-modal .modal-content');
    const style = getComputedStyle(node);
    const contentStyle = content ? getComputedStyle(content) : null;
    return {
      previewHeight: node.getBoundingClientRect().height,
      contentHeight: content ? content.getBoundingClientRect().height : 0,
      contentWidth: content ? content.getBoundingClientRect().width : 0,
      gridRows: contentStyle ? contentStyle.gridTemplateRows : '',
      previewFlexGrow: style.flexGrow,
    };
  });

  expect(expanded.gridRows).not.toBe('none');
  expect(expanded.previewFlexGrow).toBe('1');
  expect(expanded.contentWidth).toBeGreaterThan(1000);

  const handle = page.locator('#mihomo-import-modal .modal-resizer');
  const box = await handle.boundingBox();
  if (!box) throw new Error('Mihomo import resize handle has no bounding box');
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + 140, { steps: 8 });
  await page.mouse.up();

  await expect.poll(() => page.locator('#mihomo-import-modal .xk-mi-preview-wrap').evaluate((node) => node.getBoundingClientRect().height)).toBeGreaterThan(expanded.previewHeight + 40);

  const after = await page.locator('#mihomo-import-modal .xk-mi-preview-wrap').evaluate((node) => {
    const content = document.querySelector('#mihomo-import-modal .modal-content');
    const editor = node.querySelector('.xk-mihomo-import-preview');
    return {
      previewHeight: node.getBoundingClientRect().height,
      contentHeight: content ? content.getBoundingClientRect().height : 0,
      editorHeight: editor ? editor.getBoundingClientRect().height : 0,
    };
  });

  expect(after.contentHeight).toBeGreaterThan(expanded.contentHeight + 40);
  expect(after.previewHeight).toBeGreaterThan(expanded.previewHeight + 40);
  expect(after.editorHeight).toBeGreaterThanOrEqual(after.previewHeight - 2);
});


test('mobile import separates picker options and fills the provider interval background', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 720 });
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.route('**/api/mihomo/parse/xray-json', r => r.fulfill({ json: { ok: false, code: 'not_xray_json' } }));
  await page.route('**/api/mihomo/provider/probe', r => r.fulfill({ json: {
    ok: true, provider_mode: 'adapter', provider_url: 'https://provider.example/fixture.yaml',
  } }));
  await page.goto('/');
  await openMihomoImport(page);
  const mode = page.locator('#mihomo-import-mode');
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    await mode.click();
    await settleAnimations(mode);
    const options = mode.locator('option:visible');
    await expect(options.first()).toHaveCSS('border-top-width', '1px');
    await expect(options.nth(1)).toHaveCSS('background-image', /linear-gradient/);
    const first = await options.first().boundingBox();
    expect((await options.nth(1).boundingBox()).y).toBeGreaterThan(first.y + first.height);
    await page.screenshot({ path: testInfo.outputPath(`import-options-${theme}.png`) });
    await page.keyboard.press('Escape');
  }
  await page.locator('#mihomo-import-input').fill('https://provider.example/subscription');
  await page.locator('#mihomo-import-parse-btn').click();
  const hours = page.locator('#mihomo-import-provider-interval');
  await expect(hours).toBeVisible();
  await expect(hours).toHaveCSS('background-size', '100% 100%');
  await expect(hours).toHaveCSS('background-image', /linear-gradient/);
  await hours.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath('provider-hours.png') });
});

test('Mihomo import keeps its mobile frame and source actions within the viewport', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-theme', 'dark');
    localStorage.setItem('xkeen-liquid-glass', '1');
  });
  await page.goto('/');
  await openMihomoImport(page);
  const modal = page.locator('#mihomo-import-modal');
  const frame = modal.locator('.xk-mi-modal');
  const footer = modal.locator('.xk-mi-footer');
  const parse = modal.getByRole('button', { name: 'Распознать', exact: true });
  const cancel = modal.getByRole('button', { name: 'Отмена', exact: true });
  for (const selector of ['.xk-mi-modal', '.xk-mi-header', '.xk-mi-grid', '#mihomo-import-input', '.xk-mi-footer']) {
    await expect(modal.locator(selector)).toHaveCSS('background-image', /linear-gradient/);
  }
  await expect(frame).toHaveCSS('border-top-width', '1px');
  await expect(frame).toHaveCSS('border-radius', '16px');
  await expect(modal.locator('#mihomo-import-mode')).toHaveCSS('background-image', /url\(.+linear-gradient/);
  await settleAnimations(frame);
  await frame.screenshot({ path: testInfo.outputPath('mihomo-import-mobile-glass.png') });

  for (const glass of [true, false]) {
    await page.locator('html').evaluate((el, enabled) => el.toggleAttribute('data-xk-liquid-glass', enabled), glass);
    for (const viewport of [{ width: 390, height: 844 }, { width: 320, height: 460 }]) {
      await page.setViewportSize(viewport);
      await settleAnimations(frame);
      const [bounds, actions, primary, secondary] = await Promise.all([frame, footer, parse, cancel].map(el => el.boundingBox()));
      expect(bounds.width).toBeGreaterThan(viewport.width - 30);
      expect(bounds.x).toBeGreaterThanOrEqual(0);
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(viewport.width);
      expect(primary.y).toBeCloseTo(secondary.y, 0);
      expect(primary.width).toBeCloseTo(secondary.width, 0);
      expect(primary.height).toBeCloseTo(secondary.height, 0);
      expect(primary.x + primary.width).toBeLessThan(secondary.x);
      expect(secondary.x + secondary.width).toBeLessThanOrEqual(actions.x + actions.width);
      expect(secondary.y + secondary.height).toBeLessThanOrEqual(viewport.height);
    }
  }
  await cancel.click();
  await expect(modal).toBeHidden();
});

test('Mihomo import status stays readable and keeps the final action reachable at 390px', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await openMihomoImport(page);
  await page.locator('#mihomo-import-input').fill(
    'vless://11111111-1111-1111-1111-111111111111@example.com:443?encryption=none&type=tcp#mobile-card',
  );
  await page.locator('#mihomo-import-parse-btn').click();

  const status = page.locator('#mihomo-import-status');
  await expect(page.locator('#mihomo-import-result-cards')).toHaveCount(0);
  await expect(status).toBeVisible();
  await expect(status).toContainText('example.com:443');
  const geometry = await page.evaluate(() => {
    const statusNode = document.querySelector('#mihomo-import-status');
    const insert = document.querySelector('#mihomo-import-review-btn');
    const statusRect = statusNode?.getBoundingClientRect();
    const insertRect = insert?.getBoundingClientRect();
    return {
      statusWidth: statusRect?.width || 0,
      insertBottom: insertRect?.bottom || 0,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
    };
  });
  expect(geometry.statusWidth).toBeGreaterThan(0);
  expect(geometry.statusWidth).toBeLessThanOrEqual(geometry.viewportWidth - 16);
  expect(geometry.insertBottom).toBeLessThanOrEqual(geometry.viewportHeight);
});


test('global error toasts stay above the Mihomo import modal', async ({ page }) => {
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('.xk-mihomo-menu summary').click();
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await expect(page.locator('#mihomo-import-modal')).toBeVisible();

  await page.evaluate(() => window.toast('Не удалось удалить подписку: тестовая ошибка.', 'error'));
  const toast = page.locator('#toast-container .toast').last();
  await expect(toast).toBeVisible();

  const layers = await page.evaluate(() => {
    const modal = document.querySelector('#mihomo-import-modal');
    const container = document.querySelector('#toast-container');
    const toast = container?.querySelector('.toast:last-child');
    const toastRect = toast?.getBoundingClientRect();
    const point = toastRect
      ? document.elementFromPoint(toastRect.left + toastRect.width / 2, toastRect.top + toastRect.height / 2)
      : null;
    return {
      modalZ: Number(getComputedStyle(modal).zIndex || 0),
      toastZ: Number(getComputedStyle(container).zIndex || 0),
      toastOwnsTopPoint: !!(point && point.closest('#toast-container')),
    };
  });

  expect(layers.toastZ).toBeGreaterThan(layers.modalZ);
  expect(layers.toastOwnsTopPoint).toBe(true);
});


test('busy spinner in the import status is centred on the first line of text', async ({ page }) => {
  let releaseParse;
  let resolveParseStarted;
  const parseStarted = new Promise((resolve) => {
    resolveParseStarted = resolve;
  });
  await page.route('**/api/mihomo/parse/xray-json', async (route) => {
    resolveParseStarted();
    await new Promise((resume) => {
      releaseParse = resume;
    });
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: false, code: 'not_xray_json' }),
    });
  });

  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('.xk-mihomo-menu summary').click();
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await expect(page.locator('#mihomo-import-modal')).toBeVisible();

  await page.locator('#mihomo-import-input').fill(
    'https://right-side.example.com/api/v1/client/subscribe?token=0123456789abcdef0123456789abcdef',
  );
  await page.locator('#mihomo-import-parse-btn').click();
  await parseStarted;

  const busy = page.locator('#mihomo-import-status .xk-status-inline.is-busy');
  await expect(busy).toBeVisible();

  const geometry = await busy.evaluate((wrap) => {
    const spinner = wrap.querySelector('.xk-inline-spinner');
    const message = wrap.querySelector('.xk-status-message');
    const spinnerRect = spinner.getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(message);
    const firstLine = range.getClientRects()[0];
    return {
      spinnerCentre: spinnerRect.top + spinnerRect.height / 2,
      firstLineCentre: firstLine.top + firstLine.height / 2,
      lines: range.getClientRects().length,
    };
  });

  // Кружок должен стоять по центру первой строки, а не по центру всего блока
  // и не над ним: при многострочном сообщении разъезд особенно заметен.
  expect(Math.abs(geometry.spinnerCentre - geometry.firstLineCentre)).toBeLessThanOrEqual(1);

  releaseParse();
});


test('editing source or mode invalidates the previous import result', async ({ page }) => {
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('.xk-mihomo-menu summary').click();
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await expect(page.locator('#mihomo-import-modal')).toBeVisible();

  const input = page.locator('#mihomo-import-input');
  await input.fill('vless://11111111-1111-1111-1111-111111111111@example.com:443?encryption=none&type=tcp#first');
  await page.locator('#mihomo-import-parse-btn').click();
  await expect(page.locator('#mihomo-import-review-btn')).toBeEnabled();

  await input.fill('vless://22222222-2222-2222-2222-222222222222@example.com:443?encryption=none&type=tcp#second');
  await expect(page.locator('#mihomo-import-review-btn')).toBeDisabled();

  await page.locator('#mihomo-import-mode').selectOption('wireguard');
  await expect(page.locator('#mihomo-import-review-btn')).toBeDisabled();
});


test('closing the modal invalidates a late parse response', async ({ page }) => {
  let releaseParse;
  const parseStarted = new Promise((resolve) => {
    page.route('**/api/mihomo/parse/xray-json', async (route) => {
      resolve();
      await new Promise((resume) => { releaseParse = resume; });
      await route.fulfill({
        json: {
          ok: true,
          proxies: [{ proxy_name: 'Late node', proxy_yaml: '- name: Late node\n  type: direct\n' }],
        },
      });
    });
  });

  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  await page.locator('.xk-mihomo-menu summary').click();
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await expect(page.locator('#mihomo-import-modal')).toBeVisible();

  await page.locator('#mihomo-import-mode').selectOption('subscription');
  await page.locator('#mihomo-import-input').fill('https://late.example/subscription');
  await page.locator('#mihomo-import-parse-btn').click();
  await parseStarted;

  await page.locator('#mihomo-import-close-btn').click();
  releaseParse();
  await expect(page.locator('#mihomo-import-modal')).toBeHidden();

  // Reopen must be a clean session; the late response cannot enable Insert.
  await page.locator('.xk-mihomo-menu summary').click();
  await clickMihomoEditorAction(page, 'mihomo-import-node-btn');
  await expect(page.locator('#mihomo-import-review-btn')).toBeDisabled();
});
