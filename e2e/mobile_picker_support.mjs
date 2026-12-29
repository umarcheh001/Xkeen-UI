import { test, expect, settleAnimations } from './fixtures.mjs';

export async function checkMobilePicker(page, testInfo, name, trigger, menu = null) {
  for (const theme of ['dark', 'light']) {
    for (const glass of [false, true]) {
      const variant = `${name}-${theme}-${glass ? 'glass' : 'plain'}`;
      await test.step(variant, async () => {
        await page.evaluate(({ theme, glass }) => {
          const html = document.documentElement;
          html.dataset.theme = theme;
          html.style.colorScheme = theme;
          html.toggleAttribute('data-xk-liquid-glass', glass);
        }, { theme, glass });
        await trigger.click();
        await settleAnimations(menu || trigger);
        await expect.poll(() => (menu || trigger).evaluate((el, native) => {
          const css = getComputedStyle(el, native ? '::picker(select)' : null);
          return { padding: css.padding, radius: css.borderRadius, glass: css.backgroundImage.includes('linear-gradient'), opacity: css.opacity };
        }, !menu)).toEqual({ padding: '6px', radius: '10px', opacity: '1', glass });
        const items = menu ? menu.locator('button') : trigger.locator('option:not([hidden])');
        const rows = await items.evaluateAll(els => els.map(el => {
          const css = getComputedStyle(el);
          const { left, right, top, bottom, height } = el.getBoundingClientRect();
          return { left, right, top, bottom, height, border: css.borderTopWidth, radius: css.borderRadius,
            edge: css.borderTopColor, image: css.backgroundImage, selected: el.matches(':checked, [aria-selected="true"]') };
        }));
        expect(rows.length).toBeGreaterThan(1);
        for (const [index, row] of rows.entries()) {
          expect(row).toMatchObject({ border: '1px', radius: '8px' });
          expect(row.height).toBeGreaterThanOrEqual(40);
          expect(row.left).toBeGreaterThanOrEqual(0);
          expect(row.right).toBeLessThanOrEqual(page.viewportSize().width);
          expect(row.image.includes('linear-gradient')).toBe(glass);
          if (index) expect(row.top - rows[index - 1].bottom).toBeCloseTo(5, 0);
        }
        if (!menu || await menu.getAttribute('role') === 'listbox') {
          const selected = rows.filter(row => row.selected);
          expect(selected).toHaveLength(1);
          expect(selected[0].edge).not.toBe(rows.find(row => !row.selected).edge);
        } else {
          await expect(menu).toBeInViewport({ ratio: 1 });
        }
        await page.screenshot({ path: testInfo.outputPath(`picker-${variant}.png`) });
        if (menu) {
          await trigger.click();
          await expect(menu).toBeHidden();
        } else {
          await trigger.locator('option:checked').click();
          await settleAnimations(trigger);
          expect(await trigger.evaluate(el => el.matches(':open'))).toBe(false);
        }
      });
    }
  }
}
