import { devices } from '@playwright/test';
import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1 });
const sizes = [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }];

async function checkJsonLayout(modal, viewport, engine) {
  await settleAnimations(modal);
  const layout = await modal.evaluate(el => {
    const rect = node => node.getBoundingClientRect().toJSON();
    const body = el.querySelector('.modal-body');
    const header = el.querySelector('.modal-header');
    const toolbar = el.querySelector('.xkeen-cm-toolbar');
    return {
      body: rect(body), footer: rect(el.querySelector('.modal-actions')),
      header: rect(header), title: rect(el.querySelector('#json-editor-title')),
      engine: rect(el.querySelector('#json-editor-engine-select')),
      controls: [...header.querySelectorAll('button, select')].filter(node => node.getBoundingClientRect().height).map(rect),
      toolbar: toolbar && header.contains(toolbar) ? rect(toolbar) : null,
      editor: rect([...body.querySelectorAll('.xkeen-cm6-host, #json-editor-monaco')].find(node => node.getBoundingClientRect().height)),
      buttons: [...el.querySelectorAll('.modal-actions > button')].filter(node => node.getBoundingClientRect().height).map(rect),
      overflow: body.scrollWidth > body.clientWidth + 1,
    };
  });
  expect(layout.overflow).toBe(false);
  expect(layout.editor.height).toBeGreaterThan(100);
  expect(layout.editor.bottom, JSON.stringify(layout)).toBeLessThanOrEqual(layout.footer.top + 1);
  expect(layout.footer.bottom).toBeLessThanOrEqual(viewport.bottom + 1);
  expect(layout.header.height).toBeLessThanOrEqual(50);
  expect(layout.title.right).toBeLessThanOrEqual(layout.engine.left);
  expect(layout.controls.length).toBeGreaterThanOrEqual(3);
  for (const box of layout.controls) {
    expect(box.top).toBeCloseTo(layout.engine.top, 0);
    expect(box.right).toBeLessThanOrEqual(layout.header.right);
  }
  expect(layout.buttons).toHaveLength(2);
  for (const box of layout.buttons) {
    expect(box.left).toBeGreaterThanOrEqual(0);
    expect(box.right).toBeLessThanOrEqual(viewport.width);
    expect(box.top).toBeGreaterThanOrEqual(layout.footer.top);
    expect(box.bottom).toBeLessThanOrEqual(layout.footer.bottom + 1);
  }
  if (engine === 'codemirror') {
    expect(Math.abs(layout.engine.top - layout.toolbar.top)).toBeLessThanOrEqual(1);
    expect(layout.editor.top - layout.header.bottom).toBeLessThanOrEqual(8);
  }
}

for (const theme of ['dark', 'light']) {
  test(`small JSON editor keeps its toolbar compact and saves on a phone in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    const posts = [];
    const payload = { ok: true, file: '04_outbounds.cdn.example.test.json', config: { outbounds: [] }, text: '{"outbounds":[]}', url: '' };
    const outbounds = route => {
      if (route.request().method() === 'POST') {
        posts.push(route.request().postDataJSON());
        return route.fulfill({ json: { ok: true, restarted: false } });
      }
      return route.fulfill({ json: payload });
    };
    await page.route('**/api/outbounds', outbounds);
    await page.route('**/api/outbounds?*', outbounds);
    await page.route('**/api/xray/outbounds/nodes**', route => route.fulfill({ json: { ok: true, nodes: [] } }));
    await page.addInitScript(theme => {
      localStorage.setItem('xkeen-theme', theme);
      localStorage.setItem('xkeen.editor.engine', 'codemirror');
    }, theme);
    await page.goto('/');
    await selectPanelView(page, 'routing');
    await page.locator('[data-routing-mobile-tab="outbounds"]').click();
    const modal = page.locator('#json-editor-modal');
    for (const engine of ['codemirror', 'monaco']) {
      for (const size of sizes) {
        await page.setViewportSize(size);
        await page.locator('#outbounds-open-editor-btn').click();
        await expect(modal).toBeVisible();
        await page.locator('#json-editor-engine-select').selectOption(engine);
        const input = modal.locator(engine === 'codemirror' ? '.cm-content' : '#json-editor-monaco textarea.inputarea');
        await expect(input).toBeVisible();
        const expand = modal.getByRole('button', { name: 'Развернуть редактор' });
        await expect(expand).toBeVisible();
        await expect(modal.locator('.xkeen-cm-toolbar [data-action-id="fs"]:visible')).toHaveCount(0);
        await expect(modal.getByRole('button', { name: 'Сравнить' })).toHaveCount(0);
        if (engine === 'codemirror') {
          await expect(modal.locator('.modal-header').getByRole('button', { name: 'Поиск' })).toBeVisible();
        }
        await checkJsonLayout(modal, { width: size.width, bottom: size.height }, engine);
        await input.focus();
        await page.keyboard.press('Control+End');
        await page.keyboard.insertText('\n// phone draft');
        if (size.width === 393) {
          await page.evaluate(() => {
            Object.defineProperty(visualViewport, 'height', { configurable: true, value: 390 });
            Object.defineProperty(visualViewport, 'offsetTop', { configurable: true, value: 20 });
            visualViewport.dispatchEvent(new Event('resize'));
          });
          await checkJsonLayout(modal, { width: size.width, bottom: 410 }, engine);
          await modal.screenshot({ path: testInfo.outputPath(`json-${engine}-${theme}-keyboard.png`) });
          await expand.click();
          const expanded = page.getByRole('dialog', { name: 'Редактор на весь экран' });
          await expect(expanded).toHaveCSS('height', '390px');
          await expect(expanded).toHaveCSS('top', '20px');
          await expanded.locator(engine === 'codemirror' ? '.cm-content' : '#json-editor-monaco textarea.inputarea').focus();
          await page.keyboard.press('Control+End');
          await page.keyboard.insertText('\n// fullscreen draft');
          await expanded.getByRole('button', { name: 'Выйти из полного экрана' }).click();
          await expect(expanded).toBeHidden();
        }
        const count = posts.length;
        await page.locator('#json-editor-save-btn').click();
        await expect(modal).toBeHidden();
        expect(posts).toHaveLength(count + 1);
        expect(posts.at(-1).text).toContain('// phone draft');
        if (size.width === 393) expect(posts.at(-1).text).toContain('// fullscreen draft');
        await page.evaluate(() => {
          delete visualViewport.height;
          delete visualViewport.offsetTop;
          visualViewport.dispatchEvent(new Event('resize'));
        });
      }
    }
  });
}
