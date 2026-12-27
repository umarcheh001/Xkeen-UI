import { test, expect, selectPanelView, serveAdvancedEditorVariant, openMihomoConfig } from './fixtures.mjs';

for (const engine of ['codemirror', 'monaco']) {
  test('Mihomo rule autocomplete follows the cursor in ' + engine, async ({ page }) => {
    await serveAdvancedEditorVariant(page);
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    const monaco = engine === 'monaco';
    const config = 'proxy-groups:\n  - name: Main\n    type: select\n    proxies: [DIRECT]\nrules:\n  - ';
    await page.evaluate(text => window.XKeen.features.mihomoPanel.setEditorText(text), config);
    if (monaco) await page.locator('#mihomo-editor-engine-select').selectOption(engine);
    const editor = page.locator(monaco ? '#mihomo-editor-monaco .view-lines' : '#mihomo-body .cm-content').first();
    const popup = page.locator(monaco ? '.suggest-widget.visible' : '.cm-tooltip-autocomplete');
    const waitForChoice = async (label) => {
      await expect(popup).toContainText(label);
      // CodeMirror ignores navigation keys for the first 75 ms after opening.
      if (!monaco) await page.waitForTimeout(100);
    };
    const read = () => page.evaluate(() => window.XKeen.features.mihomoPanel.getEditorText());
    await editor.click();
    await page.keyboard.press('Control+End');
    await page.keyboard.type('do');
    await waitForChoice('DOMAIN-SUFFIX');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    await expect.poll(read).toBe(config + 'DOMAIN-SUFFIX,');
    await page.keyboard.type('example.com,');
    await waitForChoice('Main');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    await expect.poll(read).toBe(config + 'DOMAIN-SUFFIX,example.com,Main');
    await page.keyboard.press('Enter');
    await expect.poll(read).toBe(config + 'DOMAIN-SUFFIX,example.com,Main\n  - ');
    await page.keyboard.type('mat');
    await waitForChoice('MATCH');
    await page.keyboard.press('Enter');
    await expect(popup).toContainText('REJECT');
  });
}

// proxies of a group as a bare name instead of a list.
const SCALAR_PROXIES_CONFIG = [
  'proxy-groups:',
  '  - name: G',
  '    type: select',
  '    proxies: DIRECT',
  'rules:',
  '  - MATCH,G',
  '',
].join('\n');

test('Mihomo CodeMirror offers quick fixes as buttons of the diagnostic tooltip', async ({ page }) => {
  await serveAdvancedEditorVariant(page);
  await page.goto('/');
  await expect.poll(() => page.evaluate(() => window.XKeen?.pageConfig?.frontendModules?.editor?.variant)).toBe('advanced');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  const mihomo = page.locator('#view-mihomo');
  await expect(mihomo.locator('.cm-editor').first()).toBeVisible();

  await mihomo.locator('.cm-content').first().click();
  await page.keyboard.press('Control+A');
  await page.keyboard.insertText(SCALAR_PROXIES_CONFIG);
  await page.keyboard.press('Escape');
  const fixButton = page.locator('.cm-tooltip-lint .cm-diagnosticAction', { hasText: 'Обернуть значение в список' });
  // Diagnostics arrive after a validation delay, the tooltip after a hover delay.
  await expect(async () => {
    await page.mouse.move(8, 8);
    await mihomo.locator('.cm-lintRange', { hasText: 'proxies' }).first().hover();
    await expect(fixButton).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 15000 });

  await fixButton.first().click();
  await expect(mihomo.locator('.cm-content').first()).not.toContainText('proxies: DIRECT');
  await expect(mihomo.locator('.cm-content').first()).toContainText('DIRECT');
});

test('Mihomo schema help and diagnostics fit above a field at the bottom of the window', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 650 });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await openMihomoConfig(page);
  const editor = page.locator('#mihomo-body .cm-editor').first();
  await expect(editor).toBeVisible();
  const setConfig = content => page.evaluate(text => window.XKeen.features.mihomoPanel.setEditorText(text), content);
  const prefix = 'mode: rule\nrules: [MATCH,DIRECT]\n' + '# previous config\n'.repeat(150);
  const positionLastLine = async () => {
    const field = editor.locator('.cm-yaml-root-key', { hasText: /^proxies$/ });
    await editor.locator('.cm-content').press('Control+End');
    await expect(field).toBeVisible();
    await field.evaluate(key => {
      const workspace = key.closest('#view-mihomo');
      workspace.scrollTop += key.getBoundingClientRect().bottom - window.innerHeight + 28;
    });
    const box = await field.boundingBox();
    expect(box.y + box.height).toBeGreaterThan(570);
    expect(box.y + box.height).toBeLessThan(650);
    return field;
  };
  const assertAbove = async (tooltip, anchor) => {
    await expect(tooltip).toBeInViewport({ ratio: 1 });
    const [popup, field] = await Promise.all([tooltip.boundingBox(), anchor.boundingBox()]);
    expect(popup.y + popup.height).toBeLessThanOrEqual(field.y + 1);
    const scroller = await editor.locator('.cm-scroller').boundingBox();
    expect(popup.y).toBeGreaterThanOrEqual(Math.max(0, scroller.y));
  };

  await setConfig(prefix + 'proxies: []');
  const valid = await positionLastLine();
  await valid.hover();
  const help = editor.locator('.cm-tooltip-hover:has(.xk-yaml-schema-hover)');
  await expect(help).toContainText('Список прокси-серверов');
  await assertAbove(help, valid);

  await page.mouse.move(8, 8);
  await setConfig(prefix + 'proxies:');
  const invalid = await positionLastLine();
  const marker = editor.locator('.cm-lint-marker-error').last();
  await expect(marker).toBeVisible();
  await marker.hover();
  const diagnostic = editor.locator('.cm-tooltip.cm-tooltip-lint');
  await expect(diagnostic).toContainText('получено null');
  await assertAbove(diagnostic, invalid);
  await invalid.hover();
  await expect(editor.locator('.cm-tooltip-hover .cm-diagnostic')).toContainText('получено null');
  await expect(help).toHaveCount(0);
});

test.describe('Mihomo mobile CodeMirror', () => {
  test.use({ isMobile: true, hasTouch: true, viewport: { width: 393, height: 670 } });

  test('shows the whole diagnostic above the last line in fullscreen', async ({ page }) => {
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await openMihomoConfig(page);
    const editor = page.locator('.xkeen-cm6-host[data-xkeen-diff-scope="mihomo"]');
    await expect(editor).toBeVisible();
    await page.evaluate(() => {
      window.XKeen.features.mihomoPanel.setEditorText('mode: rule\n' + '# previous config\n'.repeat(150) + 'proxies:');
    });
    await page.locator('#mihomo-fullscreen-btn').tap();
    await expect(editor).toHaveClass(/CodeMirror-fullscreen/);
    await editor.locator('.cm-content').press('Control+End');
    const marker = editor.locator('.cm-lint-marker-error').last();
    await expect(marker).toBeInViewport({ ratio: 1 });
    await marker.tap();
    const tooltip = editor.locator('.cm-tooltip.cm-tooltip-lint');
    await expect(tooltip).toContainText('получено null');
    await expect(tooltip).toBeInViewport({ ratio: 1 });
    const [popup, anchor, canvas] = await Promise.all([tooltip.boundingBox(), marker.boundingBox(), editor.boundingBox()]);
    expect(popup.y).toBeGreaterThanOrEqual(canvas.y - 1);
    expect(popup.y + popup.height).toBeLessThanOrEqual(anchor.y + 1);
    expect(popup.x + popup.width).toBeLessThanOrEqual(canvas.x + canvas.width + 1);
    await expect(tooltip).toHaveClass(/cm-tooltip-above/);
  });
});
