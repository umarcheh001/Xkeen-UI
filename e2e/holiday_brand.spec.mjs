import { test, expect } from './fixtures.mjs';

test.use({ timezoneId: 'Europe/Moscow' });

test('holiday branding follows local dates and leaves room for custom titles', async ({ page }) => {
  const decoration = page.locator('.xk-holiday-brand');
  const title = page.locator('#xk-brand-title');
  for (const [date, visible] of [
    ['2026-12-23T23:59:00+03:00', false],
    ['2026-12-24T00:00:00+03:00', true],
    ['2027-01-10T23:59:00+03:00', true],
    ['2027-01-11T00:00:00+03:00', false],
  ]) {
    await page.clock.setFixedTime(new Date(date));
    await page.goto('/', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('body')).toHaveClass(/xk-operator-header-active/);
    await expect(decoration).toHaveCount(visible ? 1 : 0);
  }

  await page.clock.setFixedTime(new Date('2027-01-01T12:00:00+03:00'));
  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect(decoration).toHaveAttribute('data-tree', 'true');
  await expect(decoration).toHaveAttribute('aria-hidden', 'true');
  for (const part of ['left', 'right', 'tree', 'snowman']) {
    const image = decoration.locator(`img[data-part="${part}"]`);
    await expect(image).toBeVisible();
    await expect.poll(() => image.evaluate(el => el.naturalWidth)).toBeGreaterThan(0);
  }
  const tree = decoration.locator('[data-part="tree"]');
  const snowman = decoration.locator('[data-part="snowman"]');
  const treeBox = await tree.boundingBox();
  const snowmanBox = await snowman.boundingBox();
  expect(snowmanBox.height).toBeLessThan(treeBox.height);
  expect(snowmanBox.y).toBeGreaterThan(treeBox.y);
  await page.setViewportSize({ width: 393, height: 850 });
  await page.evaluate(() => window.XKeen.ui.branding.apply({ title: 'Xray Forever' }));
  await expect(title).toHaveText('Xray Forever');
  await expect(decoration).toHaveAttribute('data-tree', 'true');
  await expect(snowman).toBeVisible();
  await page.evaluate(() => window.XKeen.ui.branding.apply({ title: 'Северный узел домашней сети' }));
  await expect(title).toHaveText('Северный узел домашней сети');
  await expect(decoration).toHaveAttribute('data-tree', 'false');
  await expect(tree).toBeHidden();
  await expect(snowman).toBeHidden();
  expect(await title.evaluate(el => el.scrollWidth > el.clientWidth)).toBe(true);
  await page.locator('.xk-brand-service-trigger').click();
  await expect(page.locator('#xkeen-restart-btn')).toBeVisible();
});
