import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { mockPty, mockPtyCapabilities } from './pty_terminal_mock.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const desktopGeometry = { x: 700, y: 400, w: 640, h: 480 };

async function openTerminal(page, options = {}) {
  await mockPtyCapabilities(page);
  const inputs = await mockPty(page, options);
  await page.goto('/');
  await selectPanelView(page, 'commands');
  await page.locator('#terminal-open-pty-btn:visible').click();
  await expect(page.locator('.terminal-window')).toBeVisible();
  await expect(page.locator('.xterm-helper-textarea')).toBeAttached();
  return inputs;
}

test('phone terminal opens at the top, keeps compact actions and follows the keyboard viewport', async ({ page }, testInfo) => {
  test.setTimeout(90_000);
  await page.addInitScript(geom => localStorage.setItem('xkeen_terminal_geom_v1', JSON.stringify(geom)), desktopGeometry);
  await openTerminal(page);
  const terminal = page.locator('.terminal-window');
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    await expect.poll(() => terminal.evaluate(el => {
      const theme = window.XKeen.terminal.__xtermManager.term.options.theme;
      const style = getComputedStyle(el);
      return theme.foreground === style.getPropertyValue('--op-text').trim() && theme.background === style.getPropertyValue('--op-editor').trim();
    })).toBe(true);
    for (const size of [{ width: 393, height: 850 }, { width: 320, height: 580 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(size);
      await settleAnimations(terminal);
      const rect = await terminal.boundingBox();
      expect(rect.y).toBeLessThanOrEqual(8);
      expect(rect.x).toBeGreaterThanOrEqual(0);
      expect(rect.x + rect.width).toBeLessThanOrEqual(size.width);
      expect(rect.y + rect.height).toBeLessThanOrEqual(size.height);
      expect(rect.height).toBeCloseTo(size.height - 12, 0);
      expect(await terminal.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
      await expect.poll(() => terminal.evaluate(el => getComputedStyle(el.querySelector('.xterm-rows > div > span')).color === getComputedStyle(el.querySelector('.xterm')).color)).toBe(true);
      const run = page.locator('.command-item-action').first();
      expect((await run.boundingBox()).height).toBe(36);
      expect((await run.boundingBox()).width).toBeLessThanOrEqual(90);
      await expect(page.locator('#terminal-btn-fullscreen')).toBeHidden();
      await expect(page.locator('#terminal-search-row')).toBeHidden();
      for (const id of ['terminal-btn-close', 'terminal-btn-search', 'terminal-btn-overflow', 'terminal-btn-view-menu', 'terminal-btn-buffer-menu', 'terminal-btn-commands']) {
        expect((await page.locator(`#${id}`).boundingBox()).height).toBe(32);
      }
      const searchIcon = await page.locator('#terminal-btn-search').evaluate(button => {
        const rect = button.getBoundingClientRect();
        const icon = button.querySelector('.xk-action-icon').getBoundingClientRect();
        return { x: icon.x + icon.width / 2 - rect.x - rect.width / 2, y: icon.y + icon.height / 2 - rect.y - rect.height / 2 };
      });
      expect(Math.abs(searchIcon.x)).toBeLessThanOrEqual(0.5);
      expect(Math.abs(searchIcon.y)).toBeLessThanOrEqual(0.5);
      for (const [button, menuId] of [['terminal-btn-overflow', 'terminal-overflow-menu'], ['terminal-btn-view-menu', 'terminal-view-menu'], ['terminal-btn-buffer-menu', 'terminal-buffer-menu'], ['terminal-btn-commands', 'terminal-commands-menu']]) {
        await page.locator(`#${button}`).click();
        const menu = page.locator(`#${menuId}`);
        await expect(menu).toBeVisible();
        const bounds = await menu.boundingBox();
        expect(bounds.x).toBeGreaterThanOrEqual(0);
        expect(bounds.x + bounds.width).toBeLessThanOrEqual(size.width);
        expect(bounds.y + bounds.height).toBeLessThanOrEqual(size.height);
        expect(await menu.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
        await page.keyboard.press('Escape');
        await expect(menu).toBeHidden();
      }
    }
  }
  await page.setViewportSize({ width: 393, height: 850 });
  expect((await terminal.boundingBox()).height).toBe(838);
  await page.evaluate(() => {
    Object.defineProperty(visualViewport, 'height', { configurable: true, value: 390 });
    Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 20 });
    visualViewport.dispatchEvent(new Event('resize'));
  });
  await expect.poll(async () => (await terminal.boundingBox()).height).toBe(378);
  expect((await terminal.boundingBox()).y).toBe(26);
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('xkeen_terminal_geom_v1')))).toEqual(desktopGeometry);
  await page.evaluate(() => {
    delete visualViewport.height;
    delete visualViewport.offsetTop;
    visualViewport.dispatchEvent(new Event('resize'));
  });
  await settleAnimations(terminal.locator('.terminal-header'));
  await page.screenshot({ path: testInfo.outputPath('terminal-mobile.png') });
  await page.locator('#terminal-btn-close').click();
  await page.locator('.command-item[data-flag="-i"]').screenshot({ path: testInfo.outputPath('command-mobile.png') });
  await page.setViewportSize({ width: 1440, height: 960 });
  await page.locator('#terminal-open-pty-btn:visible').click();
  await expect.poll(async () => (await terminal.boundingBox()).width).toBe(desktopGeometry.w);
  expect((await terminal.boundingBox()).y).toBe(desktopGeometry.y);
  await expect(page.locator('#terminal-btn-fullscreen')).toBeVisible();
  await expect(page.locator('#terminal-btn-search')).toBeHidden();
  await expect(page.locator('#terminal-search-row')).toBeVisible();
});

test('phone keyboard resizes only the terminal and restores the scrolled buffer', async ({ page }) => {
  await openTerminal(page);
  const terminal = page.locator('.terminal-window');
  await settleAnimations(terminal);
  const result = await page.evaluate(async () => {
    const { term, fitAddon } = window.XKeen.terminal.__xtermManager.getRefs();
    const frame = () => new Promise(requestAnimationFrame);
    await new Promise(resolve => term.write(Array.from({ length: 400 }, (_, i) => `row ${i}\r\n`).join(''), resolve));
    term.scrollToLine(100);
    await frame();
    await frame();
    const root = document.documentElement;
    const panelSize = () => [root.style.getPropertyValue('--xk-editor-viewport-height'), document.body.style.getPropertyValue('--xk-mobile-viewport-bottom')];
    const before = panelSize();
    const fullRows = term.rows;
    const original = fitAddon.fit;
    let fits = 0;
    fitAddon.fit = function () { fits++; return original.call(this); };
    for (const height of [620, 480, 390]) {
      Object.defineProperty(visualViewport, 'height', { configurable: true, value: height });
      visualViewport.dispatchEvent(new Event('resize'));
      visualViewport.dispatchEvent(new Event('scroll'));
    }
    await frame();
    await frame();
    const smallRows = term.rows;
    const during = panelSize();
    delete visualViewport.height;
    visualViewport.dispatchEvent(new Event('resize'));
    await frame();
    await frame();
    fitAddon.fit = original;
    return { before, during, fits, smallRows, fullRows, rows: term.rows, line: term.buffer.active.viewportY };
  });
  expect(result.during).toEqual(result.before);
  expect(result.smallRows).toBeLessThan(result.fullRows);
  expect(result.rows).toBe(result.fullRows);
  expect(result.line).toBe(100);
  expect(result.fits).toBe(2);
  expect((await terminal.boundingBox()).height).toBe(838);
});

test('a fast touch flick continues in terminal history and stops on the next touch', async ({ page, context }) => {
  await openTerminal(page);
  const viewport = page.locator('.xterm-viewport');
  await page.evaluate(async () => {
    const term = window.XKeen.terminal.__xtermManager.term;
    await new Promise(resolve => term.write('scrollback\r\n'.repeat(400), resolve));
  });
  const position = () => viewport.evaluate(el => el.scrollTop);
  await expect.poll(position).toBeGreaterThan(2000);
  const start = await position();
  const client = await context.newCDPSession(page);
  let timestamp = Date.now() / 1000;
  const touch = (type, y) => {
    timestamp += 0.02;
    return client.send('Input.dispatchTouchEvent', { type, timestamp, touchPoints: y ? [{ x: 180, y }] : [] });
  };
  await touch('touchStart', 210);
  for (const y of [250, 300, 360, 430]) await touch('touchMove', y);
  await touch('touchEnd');
  await expect.poll(position).toBeLessThan(start - 250);
  await touch('touchStart', 430);
  const stopped = await position();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  expect(await position()).toBe(stopped);
  await touch('touchEnd');

  await page.emulateMedia({ reducedMotion: 'reduce' });
  const before = await position();
  await touch('touchStart', 210);
  for (const y of [250, 300, 360, 430]) await touch('touchMove', y);
  await touch('touchEnd');
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const moved = before - await position();
  expect(moved).toBeGreaterThan(0);
  expect(moved).toBeLessThanOrEqual(220);
});

test('phone search opens on demand, resets on close and keeps the terminal usable with the keyboard', async ({ page }) => {
  await openTerminal(page, { echo: true });
  const terminal = page.locator('.terminal-window');
  const toggle = page.locator('#terminal-btn-search');
  const search = page.locator('#terminal-search-input');
  const rows = await page.evaluate(() => window.XKeen.terminal.__xtermManager.term.rows);
  await expect(page.locator('#terminal-search-row')).toBeHidden();
  await toggle.tap();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(search).toBeFocused();
  await expect.poll(() => page.evaluate(() => window.XKeen.terminal.__xtermManager.term.rows)).toBeLessThan(rows);
  await search.fill('PTY');
  await page.locator('#terminal-search-next').tap();
  await expect(page.locator('#terminal-search-counter')).not.toHaveText('0/0');
  await page.locator('#terminal-search-clear').tap();
  await expect(page.locator('#terminal-search-row')).toBeHidden();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.tap();
  await expect(search).toHaveValue('');
  await search.fill('not-a-match');
  await page.keyboard.press('Escape');
  await expect(page.locator('#terminal-search-row')).toBeHidden();
  await expect(terminal).toBeVisible();
  await page.keyboard.press('Control+f');
  await expect(search).toBeFocused();
  await page.evaluate(() => {
    Object.defineProperty(visualViewport, 'height', { configurable: true, value: 390 });
    Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 20 });
    visualViewport.dispatchEvent(new Event('resize'));
  });
  await expect.poll(async () => (await terminal.boundingBox()).height).toBe(378);
  expect((await page.locator('#terminal-search-row').boundingBox()).y).toBeGreaterThanOrEqual(26);
  await toggle.tap();
  await page.locator('#terminal-btn-close').click();
  await expect.poll(() => page.evaluate(() => document.documentElement.style.getPropertyValue('--xk-editor-viewport-height'))).toBe('390px');
  await page.locator('#terminal-open-pty-btn:visible').click();
  await expect(page.locator('#terminal-search-row')).toBeHidden();
});

test('phone input keeps hyphens, spaces, IME text and the cursor in sync', async ({ page }) => {
  const inputs = await openTerminal(page, { echo: true });
  const input = page.locator('.xterm-helper-textarea');
  await input.focus();
  for (const text of ['xkeen', ' ', '-', 'v']) await page.keyboard.insertText(text);
  await expect.poll(() => inputs.join('')).toBe('xkeen -v');
  await expect.poll(() => page.evaluate(() => window.XKeen.terminal.__xtermManager.term.buffer.active.cursorX)).toBe(8);
  await expect.poll(() => page.locator('#terminal-xterm').evaluate(el => {
    const term = window.XKeen.terminal.__xtermManager.term;
    const cursor = el.querySelector('.xterm-cursor');
    const screen = el.querySelector('.xterm-screen');
    if (!cursor || !screen) return Infinity;
    const expected = term.buffer.active.cursorX * term._core._renderService.dimensions.css.cell.width;
    return Math.abs(cursor.getBoundingClientRect().x - screen.getBoundingClientRect().x - expected);
  })).toBeLessThanOrEqual(1);
  await page.keyboard.press('Backspace');
  await page.keyboard.insertText('help');
  await expect.poll(() => inputs.join('')).toBe('xkeen -v\x7fhelp');
  await input.evaluate(el => {
    el.value = '';
    el.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: '' }));
    el.value = ' тест';
    el.dispatchEvent(new CompositionEvent('compositionupdate', { bubbles: true, data: ' тест' }));
    el.dispatchEvent(new InputEvent('input', { bubbles: true, data: ' тест', inputType: 'insertCompositionText', isComposing: true }));
    el.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: ' тест' }));
  });
  await expect.poll(() => inputs.join('')).toBe('xkeen -v\x7fhelp тест');
  await page.keyboard.press('Enter');
  await expect.poll(() => inputs.join('')).toBe('xkeen -v\x7fhelp тест\r');
  const metrics = await input.evaluate(el => {
    const term = window.XKeen.terminal.__xtermManager.term;
    const style = getComputedStyle(el);
    return { height: el.getBoundingClientRect().height, font: parseFloat(style.fontSize), cellHeight: term._core._renderService.dimensions.css.cell.height, expectedFont: term.options.fontSize, autocorrect: el.getAttribute('autocorrect'), autocapitalize: el.getAttribute('autocapitalize'), spellcheck: el.spellcheck };
  });
  expect(metrics.height).toBeLessThanOrEqual(metrics.cellHeight + 1);
  expect(metrics.font).toBe(metrics.expectedFont);
  expect(metrics.autocorrect).toBe('off');
  expect(metrics.autocapitalize).toBe('off');
  expect(metrics.spellcheck).toBe(false);
  await page.locator('#terminal-btn-font-inc').evaluate(el => el.click());
  expect(await input.evaluate(el => parseFloat(getComputedStyle(el).fontSize))).toBe(metrics.font + 1);
});
