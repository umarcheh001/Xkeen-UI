import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import {
  buildDemoNodes, buildNodeLatency, buildDemoSubscription, openSubscriptionsModal,
  selectSubscriptionProbeMode, selectOutboundsProbeMode, openOutboundsPanel,
} from './subscriptions_modal_support.mjs';

// Xray subscriptions window: layout of the window and of the outbounds card,
// server tiles, flags and latency.

test('source fields share one row when the subscriptions form is wide enough', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 850, height: 900 });
  await page.route('**/api/xray/subscriptions', (route) => route.fulfill({ json: { ok: true, subscriptions: [] } }));
  await openSubscriptionsModal(page);

  const fields = await page.evaluate(() => {
    const input = (id) => document.getElementById(id);
    const bounds = (element) => {
      const rect = element.getBoundingClientRect();
      return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
    };
    return {
      name: bounds(input('outbounds-subscriptions-name').closest('label')),
      tag: bounds(input('outbounds-subscriptions-tag').closest('label')),
      mode: bounds(input('outbounds-subscriptions-schedule-mode').closest('label')),
      interval: bounds(input('outbounds-subscriptions-interval-field')),
      url: bounds(input('outbounds-subscriptions-url')),
      panel: bounds(document.querySelector('#outbounds-subscriptions-modal .xk-sub-form-panel')),
    };
  });
  expect(Math.max(...['name', 'tag', 'mode', 'interval'].map((key) => fields[key].top))
    - Math.min(...['name', 'tag', 'mode', 'interval'].map((key) => fields[key].top))).toBeLessThanOrEqual(1);
  expect(fields.name.right).toBeLessThan(fields.tag.left);
  expect(fields.tag.right).toBeLessThan(fields.mode.left);
  expect(fields.mode.right).toBeLessThan(fields.interval.left);
  expect(fields.interval.right).toBeLessThanOrEqual(fields.panel.right);
  expect(fields.url.top).toBeGreaterThan(fields.name.bottom);
  const urlRow = page.locator('.xk-sub-url-row');
  const url = urlRow.getByRole('textbox', { name: 'URL подписки' });
  const importRouting = urlRow.getByRole('button', { name: 'Импорт', exact: true });
  const optional = urlRow.getByText('Опционально', { exact: true });
  await expect(importRouting).toHaveAccessibleDescription('Опционально');
  for (const width of [850, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const control = urlRow.locator('.xk-sub-url-control');
    const [field, group, shortcut, hint] = await Promise.all([url, control, importRouting, optional].map(item => item.boundingBox()));
    expect(group.x + group.width).toBeLessThan(shortcut.x);
    expect(shortcut.y).toBeCloseTo(group.y, 0);
    expect(hint.y).toBeGreaterThan(shortcut.y + shortcut.height);
    const actions = control.getByRole('button');
    await expect(actions).toHaveCount(3);
    for (const action of await actions.all()) {
      const box = await action.boundingBox();
      expect(box.x).toBeGreaterThanOrEqual(field.x + field.width);
      expect(box.x + box.width).toBeLessThan(group.x + group.width);
      expect(box.y).toBeGreaterThan(group.y);
      expect(box.y + box.height).toBeLessThan(group.y + group.height);
    }
    if (width === 1440) {
      await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
      await url.fill('https://provider.example/subscription');
      await expect(control.getByRole('button', { name: 'Сохранить настройки' })).toBeEnabled();
      await urlRow.screenshot({ path: testInfo.outputPath('desktop-subscription-url.png') });
      await url.clear();
    }
  }
  await page.setViewportSize({ width: 850, height: 900 });
  await page.screenshot({ path: testInfo.outputPath('source-fields-850.png') });

  await page.locator('#outbounds-subscriptions-schedule-mode').selectOption('cron');
  await page.locator('#outbounds-subscriptions-repeat').selectOption('custom');
  const cronField = page.locator('#outbounds-subscriptions-cron-field');
  await expect(cronField).toBeVisible();
  const cronGeometry = await page.evaluate(() => ({
    cron: document.getElementById('outbounds-subscriptions-cron-field').getBoundingClientRect().toJSON(),
    name: document.getElementById('outbounds-subscriptions-name').closest('label').getBoundingClientRect().toJSON(),
    panel: document.querySelector('#outbounds-subscriptions-modal .xk-sub-form-panel').getBoundingClientRect().toJSON(),
  }));
  expect(cronGeometry.cron.top).toBeGreaterThan(cronGeometry.name.top);
  expect(cronGeometry.cron.right).toBeLessThanOrEqual(cronGeometry.panel.right + 1);
  await page.locator('#outbounds-subscriptions-schedule-mode').selectOption('interval');

  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    if (width === 390) await page.getByRole('navigation', { name: 'Разделы подписок' }).getByRole('button', { name: 'Настройки' }).click();
    const geometry = await page.locator('#outbounds-subscriptions-form').evaluate((form) => {
      const panel = form.closest('.xk-sub-form-panel');
      const panelBounds = panel.getBoundingClientRect();
      const fieldIds = ['name', 'tag', 'schedule-mode', 'interval'];
      return {
        formFits: form.scrollWidth <= form.clientWidth + 1,
        fieldsFit: fieldIds.every((suffix) => {
          const field = document.getElementById(`outbounds-subscriptions-${suffix}`);
          const bounds = field.getBoundingClientRect();
          return bounds.left >= panelBounds.left - 1 && bounds.right <= panelBounds.right + 1;
        }),
      };
    });
    expect(geometry.formFits, `form overflows at ${width}px`).toBe(true);
    expect(geometry.fieldsFit, `field overflows at ${width}px`).toBe(true);
  }
});

test.describe('phone subscriptions', () => {
  test.use({ isMobile: true, hasTouch: true, viewport: { width: 393, height: 700 }, deviceScaleFactor: 1 });

  test('mobile proxy and subscription cards share the same ping control', async ({ page }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
    const nodes = buildDemoNodes().slice(0, 2);
    const node_tcp_latency = { [nodes[0].key]: { status: 'ok', delay_ms: 65, checked_at: Date.now() / 1000 } };
    const subscription = buildDemoSubscription(nodes, { node_tcp_latency });
    const file = subscription.output_file;
    await page.route('**/api/outbounds/fragments', r => r.fulfill({ json: { ok: true, current: file, items: [{ name: file }] } }));
    const fragment = { ok: true, file, text: '// Generated by XKeen UI subscription', config: { outbounds: nodes } };
    await page.route(/\/api\/outbounds(?:\?.*)?$/, r => r.fulfill({ json: fragment }));
    await page.route('**/api/xray/outbounds/nodes**', r => r.fulfill({ json: { ok: true, nodes, node_tcp_latency } }));
    await page.route('**/api/xray/subscriptions', r => r.fulfill({ json: { ok: true, subscriptions: [subscription] } }));
    await openOutboundsPanel(page);
    await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
    await selectOutboundsProbeMode(page, 'tcp');
    const measure = async list => {
      const probes = list.locator('.xk-xray-node-probe');
      await expect(probes).toHaveCount(2);
      await expect(probes.locator('.xk-action-icon')).toHaveCount(1);
      await expect(probes.filter({ hasText: '65 мс' })).toBeVisible();
      await settleAnimations(list);
      return probes.evaluateAll(buttons => Object.fromEntries(buttons.map(button => {
        const { width, height, fontSize, letterSpacing, backgroundImage, borderWidth, boxShadow } = getComputedStyle(button);
        return [button.dataset.nodeKey, { width, height, fontSize, letterSpacing, backgroundImage, borderWidth, boxShadow }];
      })));
    };
    const cards = page.locator('#outbounds-nodes-list');
    const proxy = await measure(cards);
    await cards.screenshot({ path: testInfo.outputPath('proxy-ping.png') });
    await page.locator('#outbounds-subscriptions-btn').click();
    await page.getByRole('button', { name: `Серверы подписки ${subscription.name}` }).click();
    await selectSubscriptionProbeMode(page, 'tcp');
    const servers = page.locator('#outbounds-subscriptions-nodes-list');
    const reference = await measure(servers);
    await servers.screenshot({ path: testInfo.outputPath('subscription-ping.png') });
    expect(proxy).toEqual(reference);
  });

  test('fills the phone width with server controls when hidden nodes are available', async ({ page }, testInfo) => {
    const nodes = buildDemoNodes();
    const subscription = buildDemoSubscription(nodes, {
      excluded_node_keys: [nodes[0].key, nodes[1].key],
    });
    await page.route('**/api/xray/subscriptions', route => route.fulfill({
      json: { ok: true, subscriptions: [subscription] },
    }));
    await openSubscriptionsModal(page);
    const modal = page.getByRole('dialog', { name: 'Подписки Xray' });
    await modal.getByRole('button', { name: `Серверы подписки ${subscription.name}` }).click();
    const toolbar = modal.locator('#outbounds-subscriptions-nodes-panel .xk-sub-nodes-head-actions');
    await expect(modal.locator('#outbounds-subscriptions-nodes-show-hidden')).toBeVisible();

    for (const width of [320, 393, 540]) {
      await page.setViewportSize({ width, height: 700 });
      const layout = await toolbar.evaluate((element) => {
        const panel = element.closest('.xk-sub-panelhead');
        const toolbarRect = element.getBoundingClientRect();
        const panelRect = panel.getBoundingClientRect();
        return {
          fits: toolbarRect.left >= panelRect.left - 1 && toolbarRect.right <= panelRect.right + 1,
          leftGap: toolbarRect.left - panelRect.left,
          rightGap: panelRect.right - toolbarRect.right,
          controls: [...element.children].filter(child => child.getClientRects().length)
            .map(child => child.getBoundingClientRect().toJSON()),
          scrollWidth: element.scrollWidth,
          clientWidth: element.clientWidth,
        };
      });
      expect(layout.fits, `toolbar overflows at ${width}px`).toBe(true);
      expect(layout.scrollWidth, `toolbar scrolls at ${width}px`).toBeLessThanOrEqual(layout.clientWidth + 1);
      expect(layout.leftGap).toBeCloseTo(0, 0);
      expect(layout.rightGap).toBeCloseTo(0, 0);
      expect(layout.controls).toHaveLength(4);
      const [hidden, probe, ping, count] = layout.controls;
      expect(hidden.width).toBeCloseTo(probe.width, 0);
      expect(count.right - hidden.left).toBeCloseTo(layout.clientWidth, 0);
      for (const item of [probe, ping, count]) {
        expect(item.top).toBeCloseTo(hidden.top, 0);
        expect(item.height).toBeCloseTo(hidden.height, 0);
      }
      if (width === 393) await modal.screenshot({ path: testInfo.outputPath('phone-servers-hidden.png') });
    }
  });

  test('keeps every subscription tab on the glass surface hierarchy', async ({ page }, testInfo) => {
    await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
    const nodes = buildDemoNodes();
    const subscription = buildDemoSubscription(nodes);
    await page.route('**/api/xray/subscriptions', route => route.fulfill({
      json: { ok: true, subscriptions: [subscription] },
    }));
    await openSubscriptionsModal(page);
    await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
    const modal = page.getByRole('dialog', { name: 'Подписки Xray' });
    const nav = modal.getByRole('navigation', { name: 'Разделы подписок' });

    const assertGlass = async (selector) => {
      await expect(modal.locator(selector).first()).toHaveCSS('background-image', /linear-gradient/);
      await expect(modal.locator(selector).first()).toHaveCSS('border-radius', /\d+px/);
    };

    await expect(page.locator('html')).toHaveAttribute('data-xk-liquid-glass', '');
    await assertGlass('.xk-sub-modal');
    await assertGlass('.xk-sub-header');
    await assertGlass('.xk-sub-mobile-nav');

    await nav.getByRole('button', { name: 'Серверы', exact: true }).click();
    await expect(modal.locator('.xk-sub-node-panel')).toBeVisible();
    await assertGlass('.xk-sub-node-panel');
    await assertGlass('.xk-sub-node-item');

    await nav.getByRole('button', { name: 'Настройки', exact: true }).click();
    await expect(modal.locator('.xk-sub-form-panel')).toBeVisible();
    await assertGlass('.xk-sub-form-panel');
    await assertGlass('#outbounds-subscriptions-url');
    await modal.locator('.xk-sub-advanced > summary').click();
    await assertGlass('.xk-sub-advanced');

    await nav.getByRole('button', { name: 'Подписки', exact: true }).click();
    await expect(modal.locator('.xk-sub-table tbody tr')).toHaveCount(1);
    await assertGlass('.xk-sub-table tbody tr');
    await expect(modal.locator('.xk-sub-table tbody tr')).toHaveCSS('border-radius', '12px');
    await modal.screenshot({ path: testInfo.outputPath('phone-glass-subscriptions.png') });
    await page.evaluate(() => document.documentElement.removeAttribute('data-xk-liquid-glass'));
    for (const theme of ['dark', 'light']) {
      await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
      for (const selector of ['.xk-sub-tablewrap', '.xk-sub-table']) {
        await expect(modal.locator(selector)).toHaveCSS('border-width', '0px');
        await expect(modal.locator(selector)).toHaveCSS('box-shadow', 'none');
      }
      await expect(modal.locator('.xk-sub-table tbody tr')).toHaveCSS('border-radius', '12px');
      await modal.screenshot({ path: testInfo.outputPath(`phone-subscriptions-${theme}.png`) });
    }
  });

  test('shows all downloaded servers by subscription until a subscription is selected', async ({ page }, testInfo) => {
    const [first, second, unavailable] = buildDemoNodes();
    const primary = buildDemoSubscription([first, { ...unavailable, tag: '' }], { name: 'Первая подписка' });
    const secondary = buildDemoSubscription([{ ...second, key: first.key }], { id: 'other', name: 'Вторая подписка', tag: 'second' });
    const pending = buildDemoSubscription([], { id: 'pending', name: 'Новая без серверов', tag: 'pending' });
    await page.route('**/api/xray/subscriptions', route => route.fulfill({
      json: { ok: true, subscriptions: [primary, secondary, pending] },
    }));
    await page.route('**/api/xray/subscriptions/other/nodes/ping', route => route.fulfill({
      json: { ok: true, entry: { status: 'ok', delay_ms: 42, checked_at: Math.floor(Date.now() / 1000) } },
    }));
    const batches = [];
    await page.route('**/api/xray/subscriptions/*/nodes/ping-bulk', route => {
      const id = new URL(route.request().url()).pathname.split('/').at(-3);
      batches.push({ id, ...route.request().postDataJSON() });
      return route.fulfill({ json: {
        ok: true, ok_count: 1, failed_count: 0, requested: 1,
        results: [{
          node_key: first.key,
          entry: { status: 'ok', delay_ms: id === primary.id ? 65 : 85, checked_at: Math.floor(Date.now() / 1000) },
        }],
      } });
    });
    await openSubscriptionsModal(page);
    await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
    const modal = page.getByRole('dialog', { name: 'Подписки Xray' });
    const frame = await modal.locator('.modal-content').boundingBox();
    expect(frame.y).toBeCloseTo(6, 0);
    expect(frame.y + frame.height).toBeCloseTo(page.viewportSize().height - 6, 0);
    const nav = modal.getByRole('navigation', { name: 'Разделы подписок' });
    const firstGroup = modal.getByRole('region', { name: primary.name });
    const secondGroup = modal.getByRole('region', { name: secondary.name });
    const cards = modal.locator('.xk-sub-node-item');
    const allServers = modal.getByRole('button', { name: 'Все серверы' });

    await nav.getByRole('button', { name: 'Серверы' }).click();
    const pingAll = modal.getByRole('button', { name: 'Пинг всех серверов', exact: true });
    await expect(pingAll).toBeEnabled();
    await expect(firstGroup.locator('.xk-sub-node-item')).toHaveCount(2);
    await expect(firstGroup.getByText('не добавлен в файл узлов')).toBeVisible();
    await expect(secondGroup.locator('.xk-sub-node-item')).toHaveCount(1);
    await expect(modal.getByRole('region', { name: pending.name })).toContainText('после обновления подписки');
    const pingRequest = page.waitForRequest('**/api/xray/subscriptions/other/nodes/ping');
    await secondGroup.getByRole('button', { name: /Проверить задержку/ }).click();
    expect((await pingRequest).postDataJSON()).toEqual({ node_key: first.key, mode: 'tcp' });
    await expect(secondGroup.locator('.xk-sub-node-ping')).toHaveText('42 мс');
    await pingAll.click();
    await expect(firstGroup.locator('.xk-sub-node-ping').first()).toHaveText('65 мс');
    await expect(secondGroup.locator('.xk-sub-node-ping')).toHaveText('85 мс');
    await expect(pingAll).toBeEnabled();
    expect(batches).toEqual([primary.id, secondary.id].map(id => ({
      id, node_keys: [first.key], mode: 'tcp', async: true,
    })));
    await modal.screenshot({ path: testInfo.outputPath('phone-all-servers.png') });

    const listTab = nav.getByRole('button', { name: 'Подписки', exact: true });
    await listTab.click();
    await modal.getByRole('button', { name: `Серверы подписки ${secondary.name}` }).click();
    await expect(cards).toHaveCount(1);
    await expect(firstGroup).toHaveCount(0);
    await expect(modal.locator('#outbounds-subscriptions-nodes-caption')).toContainText(secondary.name);
    await listTab.click();
    const selected = modal.locator('tr[data-sub-id="other"]');
    await expect(selected).toHaveClass(/is-selected/);
    await expect(selected.locator('td').first()).toHaveCSS('box-shadow', 'none');
    expect(await selected.evaluate(row => getComputedStyle(row).borderColor))
      .not.toBe(await modal.locator('tr[data-sub-id="demo-sub"]').evaluate(row => getComputedStyle(row).borderColor));
    await modal.screenshot({ path: testInfo.outputPath('phone-selected-subscription.png') });

    await nav.getByRole('button', { name: 'Серверы' }).click();
    await allServers.click();
    await expect(firstGroup).toBeVisible();
    await expect(secondGroup).toBeVisible();
    await expect(allServers).toBeHidden();
  });

  test('keeps request modes, switches and the suggested interval aligned', async ({ page }, testInfo) => {
    const subscription = buildDemoSubscription([], { interval_hours: 24 });
    await page.route('**/api/xray/subscriptions', route => route.fulfill({ json: { ok: true, subscriptions: [subscription] } }));
    await openSubscriptionsModal(page);
    await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
    const modal = page.getByRole('dialog', { name: 'Подписки Xray' });
    await modal.getByRole('button', { name: `Серверы подписки ${subscription.name}` }).click();
    await modal.getByRole('navigation', { name: 'Разделы подписок' }).getByRole('button', { name: 'Настройки' }).click();
    const interval = modal.locator('.xk-sub-interval-value');
    const recommendation = modal.getByRole('button', { name: /Принять рекомендацию провайдера/ });
    const schedule = modal.locator('#outbounds-subscriptions-schedule-mode');
    const intervalRow = modal.locator('.xk-sub-interval-inline');
    await expect(recommendation).toBeVisible();
    await modal.locator('.xk-sub-advanced > summary').click();
    await modal.locator('.xk-sub-request-profile > summary').click();

    for (const width of [320, 393, 540]) {
      await page.setViewportSize({ width, height: 700 });
      const [value, button, row, mode] = await Promise.all([interval, recommendation, intervalRow, schedule].map(el => el.boundingBox()));
      expect(value.y).toBeCloseTo(mode.y, 0);
      expect(button.y).toBeCloseTo(value.y, 0);
      expect(button.height).toBeCloseTo(value.height, 0);
      expect(button.x).toBeGreaterThan(value.x + value.width);
      expect(button.x + button.width).toBeCloseTo(row.x + row.width, 0);
      const modes = await modal.locator('.xk-sub-request-mode button').evaluateAll(elements =>
        elements.map(el => el.getBoundingClientRect().y)
      );
      expect(new Set(modes).size).toBe(1);
      const switches = await modal.locator('.xk-sub-controls > .xk-sub-check').evaluateAll(elements =>
        elements.map(el => el.getBoundingClientRect().y)
      );
      expect(switches.filter(top => top === switches[0])).toHaveLength(width === 540 ? 4 : 3);
      expect(await modal.locator('.modal-body').evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    }
    await page.setViewportSize({ width: 393, height: 700 });
    await modal.screenshot({ path: testInfo.outputPath('phone-interval-recommendation.png') });
    await recommendation.click();
    await expect(modal.locator('#outbounds-subscriptions-interval')).toHaveValue('1');
    await expect(recommendation).toBeHidden();
    const [value, row] = await Promise.all([interval, intervalRow].map(el => el.boundingBox()));
    expect(value.width).toBeCloseTo(row.width, 0);
    await modal.locator('.xk-sub-controls').scrollIntoViewIfNeeded();
    await modal.screenshot({ path: testInfo.outputPath('phone-switch-grid.png') });
  });

  test('saved subscriptions and downloaded previews open visible server cards', async ({ page }, testInfo) => {
    const nodes = buildDemoNodes();
    const now = Math.floor(Date.now() / 1000);
    const subscription = buildDemoSubscription(nodes, { last_update_ts: now - 900, next_update_ts: now + 2700 });
    const savedSubscriptions = [subscription];
    await page.route('**/api/xray/subscriptions', async (route) => {
      if (route.request().method() === 'POST') {
        const saved = buildDemoSubscription([], { ...route.request().postDataJSON(), id: 'new-sub', name: 'Новая сохранённая подписка' });
        savedSubscriptions.push(saved);
        return route.fulfill({ json: { ok: true, subscription: saved } });
      }
      return route.fulfill({ json: { ok: true, subscriptions: savedSubscriptions } });
    });
    await page.route('**/api/xray/subscriptions/preview', route => route.fulfill({ json: {
      ok: true, nodes: nodes.slice(0, 16), count: 16, source_count: 20,
      subscription_usage: { total: 500 * 2 ** 30, download: 230 * 2 ** 30, expire: 1893456000 },
      native_token: 'preview', native_profiles: [{ index: 0, name: 'Профиль', outbounds: 16, balancers: 0, observatory: [] }],
    } }));
    await page.goto('/');
    await selectPanelView(page, 'routing');
    await page.locator('[data-routing-mobile-tab="outbounds"]').click();
    await page.locator('#outbounds-subscriptions-btn').click();
    const modal = page.getByRole('dialog', { name: 'Подписки Xray' });
    const nav = modal.getByRole('navigation', { name: 'Разделы подписок' });
    const list = nav.getByRole('button', { name: 'Подписки', exact: true });
    const settings = nav.getByRole('button', { name: 'Настройки' });
    const servers = nav.getByRole('button', { name: 'Серверы' });
    const url = modal.locator('#outbounds-subscriptions-url');
    const cards = modal.locator('.xk-sub-node-item');
    const body = modal.locator('.modal-body');
    await expect(list).toBeFocused();
    await expect(url).toBeHidden();
    await page.evaluate(() => window.XKeen.ui.applyTheme('dark'));
    await expect(modal.getByRole('button', { name: 'Серверы подписки cdn.pecan.run' })).toBeVisible();
    const [navigation, listBody, listPanel] = await Promise.all([nav, body, modal.locator('.xk-sub-list-panel')].map(el => el.boundingBox()));
    expect(navigation.y + navigation.height).toBeCloseTo(listBody.y, 0);
    expect(listPanel.y).toBeCloseTo(listBody.y, 0);
    const row = modal.locator('tr[data-sub-id="demo-sub"]');
    const cardLayout = await row.evaluate(element => ({
      row: element.clientWidth,
      text: element.firstElementChild.clientWidth,
      actionTops: [...element.querySelectorAll('.xk-sub-row-actions-inner > button')].map(button => button.getBoundingClientRect().top),
    }));
    expect(cardLayout.text).toBeGreaterThan(cardLayout.row - 24);
    expect(new Set(cardLayout.actionTops).size).toBe(1);
    const listControls = modal.locator('.xk-sub-list-head-actions').locator(':scope > :visible');
    await expect(listControls.first()).toHaveText('1 шт.');
    for (const width of [320, 393]) {
      await page.setViewportSize({ width, height: 700 });
      const controls = await listControls.evaluateAll(elements => elements.map(element => element.getBoundingClientRect().toJSON()));
      expect(controls).toHaveLength(4);
      for (const button of controls.slice(1)) {
        expect(button.height).toBeCloseTo(controls[0].height, 0);
        expect(button.y).toBeCloseTo(controls[0].y, 0);
      }
    }
    await modal.screenshot({ path: testInfo.outputPath('phone-subscriptions.png') });
    await modal.getByRole('button', { name: 'Серверы подписки cdn.pecan.run' }).click();
    await expect(servers).toHaveAttribute('aria-pressed', 'true');
    await expect(cards).toHaveCount(nodes.length);
    await expect(cards.first()).toBeInViewport();
    const nodeToolbar = modal.locator('#outbounds-subscriptions-nodes-panel .xk-sub-nodes-head-actions');
    const toolbarLayout = await nodeToolbar.evaluate((toolbar) => {
      const panel = toolbar.closest('.xk-sub-panelhead');
      const toolbarRect = toolbar.getBoundingClientRect();
      const panelRect = panel.getBoundingClientRect();
      return {
        fits: toolbarRect.left >= panelRect.left - 1 && toolbarRect.right <= panelRect.right + 1,
        scrollWidth: toolbar.scrollWidth,
        clientWidth: toolbar.clientWidth,
      };
    });
    expect(toolbarLayout.fits).toBe(true);
    expect(toolbarLayout.scrollWidth).toBeLessThanOrEqual(toolbarLayout.clientWidth + 1);
    const nodeControls = await Promise.all(['nodes-probe-mode', 'nodes-pingall', 'nodes-summary']
      .map(key => modal.locator(`#outbounds-subscriptions-${key}`).boundingBox()));
    for (const control of nodeControls.slice(1)) {
      expect(control.height).toBeCloseTo(nodeControls[0].height, 0);
      expect(control.y).toBeCloseTo(nodeControls[0].y, 0);
    }
    const [first, second] = await Promise.all([cards.nth(0).boundingBox(), cards.nth(1).boundingBox()]);
    expect(first.y).toBeCloseTo(second.y, 0);
    await modal.screenshot({ path: testInfo.outputPath('phone-servers.png') });
    for (const size of [{ width: 320, height: 580 }, { width: 850, height: 390 }, { width: 393, height: 700 }]) {
      await page.setViewportSize(size);
      expect(await body.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
      await cards.last().scrollIntoViewIfNeeded();
      await expect(cards.last()).toBeInViewport();
      await expect(nav).toBeInViewport();
    }
    await settings.click();
    await expect(url).toHaveValue(subscription.url);
    await expect(cards.first()).toBeHidden();
    const intervalField = modal.locator('.xk-sub-interval-value');
    const intervalInput = modal.locator('#outbounds-subscriptions-interval');
    const intervalUnit = modal.locator('#outbounds-subscriptions-interval-unit');
    const [name, tag, schedule, form, interval] = await Promise.all([
      ...['name', 'tag', 'schedule-mode', 'form'].map(key => modal.locator(`#outbounds-subscriptions-${key}`).boundingBox()),
      intervalField.boundingBox(),
    ]);
    expect(form.y - listBody.y).toBeLessThan(45);
    expect(name.y).toBeCloseTo(tag.y, 0);
    expect(schedule.y).toBeCloseTo(interval.y, 0);
    expect(schedule.x).toBeCloseTo(name.x, 0);
    expect(interval.x).toBeCloseTo(tag.x, 0);
    expect(interval.width).toBeCloseTo(tag.width, 0);
    expect(interval.height).toBeCloseTo(schedule.height, 0);
    await modal.screenshot({ path: testInfo.outputPath('phone-settings.png') });
    await intervalField.click({ position: { x: interval.width - 10, y: interval.height / 2 } });
    await expect(intervalInput).toBeFocused();
    for (const value of ['1', '24', '168']) {
      await intervalInput.fill(value);
      const [number, unit] = await Promise.all([intervalInput.boundingBox(), intervalUnit.boundingBox()]);
      expect(unit.x - number.x - number.width).toBeCloseTo(4, 0);
      expect(unit.x - interval.x).toBeLessThan(55);
    }
    await intervalInput.fill('1');
    await list.click();
    await modal.getByRole('button', { name: 'Новая подписка' }).click();
    await expect(url).toHaveValue('');
    await url.fill('https://provider.example/preview');
    await modal.getByRole('button', { name: 'Скачать подписку (предпросмотр)', exact: true }).click();
    await expect(servers).toHaveAttribute('aria-pressed', 'true');
    await expect(cards).toHaveCount(16);
    await expect(modal.locator('.xk-sub-status')).toContainText('16 из 20 узлов');
    await expect(modal.locator('.xk-sub-usage')).toContainText('Действует до');
    const profileToggle = modal.getByRole('button', { name: 'Полная конфигурация Xray' });
    await expect(profileToggle).toHaveAttribute('aria-expanded', 'false');
    await profileToggle.click();
    await expect(modal.getByLabel('Полная конфигурация Xray')).toBeVisible();
    await expect(modal.getByRole('button', { name: 'Скачать JSON Xray' })).toBeVisible();
    await modal.screenshot({ path: testInfo.outputPath('profile-expanded.png') });
    await profileToggle.click();
    await expect(cards.first()).toBeInViewport();
    await expect(modal.locator('.xk-sub-list-head-actions')).toBeHidden();
    await expect(url).toBeHidden();
    for (const width of [320, 393, 540]) {
      await page.setViewportSize({ width, height: 700 });
      const draftLayout = await cards.first().evaluate(card => {
        const main = card.querySelector('.xk-sub-node-main').getBoundingClientRect();
        const actions = card.querySelector('.xk-sub-node-actions').getBoundingClientRect();
        const header = card.closest('.xk-sub-node-panel').querySelector('.xk-sub-panelhead');
        const toolbar = header.querySelector('.xk-sub-nodes-head-actions');
        return {
          actionsFit: actions.left >= main.right && actions.top < main.bottom,
          fullWidth: Math.abs(toolbar.getBoundingClientRect().right - header.getBoundingClientRect().right) <= 1,
        };
      });
      expect(draftLayout).toEqual({ actionsFit: true, fullWidth: true });
      expect(await body.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true);
      const buttons = await cards.first().evaluate(card => {
        const hide = card.querySelector('.xk-sub-node-toggle');
        const ping = card.querySelector('.xk-sub-node-ping');
        const box = hide.getBoundingClientRect();
        return { radius: getComputedStyle(hide).borderRadius, square: box.width === box.height,
          gap: ping.getBoundingClientRect().top - box.bottom };
      });
      expect(buttons.radius).toBe('50%');
      expect(buttons.square).toBe(true);
      expect(buttons.gap).toBeGreaterThanOrEqual(12);
      const positions = await modal.locator('.xk-sub-status, .xk-sub-usage, #outbounds-subscriptions-native-profiles, .xk-sub-node-panel').evaluateAll(elements =>
        elements.map(el => ({ top: el.getBoundingClientRect().top, bottom: el.getBoundingClientRect().bottom, fits: el.scrollHeight <= el.clientHeight + 1 })));
      for (let i = 0; i < positions.length; i++) {
        expect(positions[i].fits).toBe(true);
        if (i) expect(positions[i].top).toBeGreaterThanOrEqual(positions[i - 1].bottom);
      }
      if (width === 393) await modal.screenshot({ path: testInfo.outputPath('phone-new-subscription-preview.png') });
    }
    await page.setViewportSize({ width: 360, height: 700 });
    for (const theme of ['light', 'dark']) {
      for (const glass of [true, false]) {
        await page.evaluate(({ theme, glass }) => {
          window.XKeen.ui.applyTheme(theme);
          document.documentElement.toggleAttribute('data-xk-liquid-glass', glass);
        }, { theme, glass });
        await body.evaluate(el => { el.scrollTop = 0; });
        await modal.screenshot({ path: testInfo.outputPath(`preview-${theme}-${glass}.png`) });
        await body.evaluate(el => { el.scrollTop = el.scrollHeight; });
        await expect(cards.last()).toBeInViewport();
        await expect(modal.locator('.xk-sub-node-panel > .xk-sub-panelhead')).not.toBeInViewport();
        await expect(nav).toBeInViewport();
      }
    }
    await body.evaluate(el => { el.scrollTop = 0; });
    await settings.click();
    await expect(url).toHaveValue('https://provider.example/preview');
    const refreshNow = modal.locator('#outbounds-subscriptions-refresh-now');
    await refreshNow.evaluate(input => { input.checked = false; });
    await servers.click();
    const excludedKey = await cards.first().locator('.xk-sub-node-toggle').getAttribute('data-node-key');
    await cards.first().locator('.xk-sub-node-toggle').click();
    const save = modal.getByRole('button', { name: 'Сохранить', exact: true });
    await expect(save).toBeInViewport();
    const request = page.waitForRequest(req => req.method() === 'POST' && new URL(req.url()).pathname === '/api/xray/subscriptions');
    await save.click();
    expect((await request).postDataJSON()).toMatchObject({
      url: 'https://provider.example/preview', excluded_node_keys: [excludedKey],
    });
    await expect(list).toHaveAttribute('aria-pressed', 'true');
    await expect(modal.getByRole('button', { name: 'Серверы подписки Новая сохранённая подписка' })).toBeVisible();
  });
});

test('subscription controls expose one tooltip per field', async ({ page }) => {
  const subscription = buildDemoSubscription(buildDemoNodes());
  await page.route('**/api/xray/subscriptions', (route) => route.fulfill({
    json: { ok: true, subscriptions: [subscription] },
  }));
  await openSubscriptionsModal(page);
  await expect(page.locator('#outbounds-subscriptions-modal .xk-sub-table tbody tr')).toHaveCount(1);

  const nestedOwners = await page.locator('#outbounds-subscriptions-modal').evaluate((modal) => (
    [...modal.querySelectorAll('[data-tooltip]')]
      .filter((element) => element.parentElement?.closest('[data-tooltip]'))
      .map((element) => element.id || element.className || element.tagName)
  ));
  expect(nestedOwners).toEqual([]);

  for (const suffix of ['name', 'tag', 'schedule-mode', 'interval', 'url', 'name-filter', 'type-filter', 'transport-filter']) {
    const input = page.locator(`#outbounds-subscriptions-${suffix}`);
    await expect(input).toHaveAttribute('data-tooltip', /\S/);
    await expect(input.locator('xpath=..')).not.toHaveAttribute('data-tooltip');
  }
  await expect(page.locator('#outbounds-subscriptions-tag')).toHaveAttribute('data-tooltip', /балансировщики/);
  await expect(page.locator('#outbounds-subscriptions-schedule-mode')).toHaveAttribute('data-tooltip', /Cron по времени роутера/);
  await expect(page.locator('#outbounds-subscriptions-url')).toHaveAttribute('data-tooltip', /JSON-списки/);
  for (const suffix of ['enabled', 'ping', 'refresh-now', 'routing-auto-rule', 'entware-mark-btn']) {
    const input = page.locator(`#outbounds-subscriptions-${suffix}`);
    await expect(input.locator('xpath=..')).toHaveAttribute('data-tooltip', /\S/);
    await expect(input).not.toHaveAttribute('data-tooltip');
    await expect(input).not.toHaveAttribute('title');
  }
  await expect(page.locator('#outbounds-subscriptions-ping')).not.toHaveAttribute('data-tooltip-placement');
  await expect(page.locator('#outbounds-subscriptions-ping').locator('xpath=..')).toHaveAttribute('data-tooltip-placement', 'bottom');
  await expect(page.locator('#outbounds-subscriptions-routing-mode')).toHaveAttribute('data-tooltip-placement', 'bottom');

  await page.locator('#outbounds-subscriptions-name').hover();
  await expect(page.locator('#xk-tooltip-portal .xk-tooltip-text')).toContainText('Короткое имя подписки');
  await page.locator('#outbounds-subscriptions-schedule-mode').hover();
  await expect(page.locator('#xk-tooltip-portal .xk-tooltip-text')).toContainText('Cron по времени роутера');
  await page.locator('label:has(#outbounds-subscriptions-name) > .xk-pool-fieldlabel').hover();
  await expect(page.locator('#xk-tooltip-portal')).toBeHidden();
});

test('clicking outside the subscriptions modal keeps it open', async ({ page }) => {
  await page.route('**/api/xray/subscriptions', (route) => route.fulfill({ json: { ok: true, subscriptions: [] } }));
  await openSubscriptionsModal(page);

  const modal = page.locator('#outbounds-subscriptions-modal');
  await expect(modal).toHaveAttribute('data-modal-backdrop-close', '0');
  const name = page.locator('#outbounds-subscriptions-name');
  await name.fill('Новая подписка');
  await page.mouse.click(5, 5);
  await expect(modal).toBeVisible();
  await expect(name).toHaveValue('Новая подписка');
  await expect(page.locator('#confirm-modal')).toHaveClass(/hidden/);

  await page.locator('#outbounds-subscriptions-close-btn').click();
  await expect(page.locator('#confirm-modal')).not.toHaveClass(/hidden/);
  await expect(modal).toBeVisible();
});

test('global toasts stay above the runtime Xray subscriptions modal', async ({ page }) => {
  await page.route('**/api/xray/subscriptions', async (route) => {
    await route.fulfill({ json: { ok: true, subscriptions: [] } });
  });
  await openSubscriptionsModal(page);

  await page.evaluate(() => window.toast('Тестовая ошибка подписки Xray.', 'error'));
  const toast = page.locator('#toast-container .toast').last();
  await expect(toast).toBeVisible();

  const layers = await page.evaluate(() => {
    const modal = document.querySelector('#outbounds-subscriptions-modal');
    const container = document.querySelector('#toast-container');
    const toastNode = container?.querySelector('.toast:last-child');
    const toastRect = toastNode?.getBoundingClientRect();
    const point = toastRect
      ? document.elementFromPoint(toastRect.left + toastRect.width / 2, toastRect.top + toastRect.height / 2)
      : null;
    return {
      portalAtBodyRoot: container?.parentElement === document.body,
      modalZ: Number(getComputedStyle(modal).zIndex || 0),
      toastZ: Number(getComputedStyle(container).zIndex || 0),
      toastOwnsTopPoint: !!(point && point.closest('#toast-container')),
    };
  });

  expect(layers.portalAtBodyRoot).toBe(true);
  expect(layers.toastZ).toBeGreaterThan(layers.modalZ);
  expect(layers.toastOwnsTopPoint).toBe(true);
});

test('main outbounds card keeps proxy nodes inside scrollable panel', async ({ page }) => {
  const nodes = buildDemoNodes();
  const nodeLatency = buildNodeLatency(nodes);

  await page.addInitScript(() => {
    localStorage.setItem('xkeen.outbounds.fragment', '04_outbounds.json');
  });

  await page.route('**/api/ui-settings', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        settings: {
          schemaVersion: 2,
          editor: {
            engine: 'codemirror',
            codemirrorFontScale: 100,
            monacoFontScale: 100,
            schemaHoverEnabled: true,
            beginnerModeEnabled: true,
            expertModeEnabled: false,
          },
          format: { preferPrettier: false, tabWidth: 2, printWidth: 80 },
          logs: { ansi: false, ws2: false, view: {} },
          routing: {
            guiEnabled: false,
            autoApply: false,
            showActiveOutbound: true,
          },
        },
      }),
    });
  });

  await page.route('**/api/outbounds/fragments', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        dir: '/tmp/xray/configs',
        current: '04_outbounds.json',
        items: [{ name: '04_outbounds.json' }],
      }),
    });
  });

  const outboundsPayload = {
    ok: true,
    file: '04_outbounds.json',
    url: 'vless://demo@example.com:443?type=tcp&security=reality#demo',
    config: {
      outbounds: [
        { tag: 'proxy', protocol: 'vless' },
      ],
    },
  };

  await page.route('**/api/outbounds', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(outboundsPayload),
    });
  });

  await page.route('**/api/outbounds?**', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(outboundsPayload),
    });
  });

  await page.route('**/api/xray/outbounds/nodes**', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, nodes, node_latency: nodeLatency, node_tcp_latency: buildNodeLatency(nodes) }),
    });
  });

  await page.route('**/api/xray/outbounds/active**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        available: true,
        reason: 'observed',
        active: {
          key: nodes[1].key,
          tag: nodes[1].tag,
          name: nodes[1].name,
          source: 'access',
          last_seen: '2026/05/22 20:10:05',
        },
      }),
    });
  });

  await openOutboundsPanel(page);
  await expect(page.locator('#outbounds-nodes-panel')).toBeVisible();
  const probeMode = page.locator('#outbounds-nodes-probe-mode');
  await expect(probeMode).toBeVisible();
  await expect(probeMode.locator('[data-probe-mode="tcp"]')).toHaveAttribute('aria-pressed', 'true');
  await expect(probeMode.locator('[data-probe-mode="tcp"]')).toHaveClass(/is-active/);
  await probeMode.locator('[data-probe-mode="proxy"]').click();
  await expect(probeMode.locator('[data-probe-mode="proxy"]')).toHaveAttribute('aria-pressed', 'true');
  await expect(probeMode.locator('[data-probe-mode="proxy"]')).toHaveClass(/is-active/);
  await expect(probeMode.locator('[data-probe-mode="tcp"]')).not.toHaveClass(/is-active/);
  await probeMode.locator('[data-probe-mode="tcp"]').click();
  await expect(probeMode.locator('[data-probe-mode="tcp"]')).toHaveAttribute('aria-pressed', 'true');
  await expect(probeMode.locator('[data-probe-mode="tcp"]')).toHaveClass(/is-active/);
  await expect(page.locator('#outbounds-nodes-list .xk-outbounds-node-item')).toHaveCount(nodes.length);
  await expect(page.locator('#outbounds-active-node-status')).toContainText('Сейчас/последний выбор');
  await expect(page.locator('#outbounds-nodes-list .xk-outbounds-node-item.is-active-route')).toHaveCount(1);
  await expect(page.locator('#outbounds-nodes-list .xk-outbounds-node-item.is-active-route')).toContainText('se-YYY-Sweden.e026');
  await page.waitForTimeout(250);

  const layout = await page.evaluate(() => {
    const panel = document.querySelector('#outbounds-nodes-panel');
    const list = document.querySelector('#outbounds-nodes-list');
    const cards = Array.from(document.querySelectorAll('#outbounds-nodes-list .xk-outbounds-node-item'));
    const rects = cards.map((card, index) => {
      const rect = card.getBoundingClientRect();
      return {
        index,
        left: rect.left,
        top: rect.top,
        right: rect.right,
        bottom: rect.bottom,
      };
    });
    const overlaps = [];
    for (let i = 0; i < rects.length; i += 1) {
      for (let j = i + 1; j < rects.length; j += 1) {
        const a = rects[i];
        const b = rects[j];
        const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (x > 2 && y > 2) overlaps.push({ i, j, x, y });
      }
    }
    const listStyle = list ? window.getComputedStyle(list) : null;
    const panelStyle = panel ? window.getComputedStyle(panel) : null;
    return {
      panelOverflow: panelStyle ? panelStyle.overflow : '',
      listOverflowY: listStyle ? listStyle.overflowY : '',
      clientHeight: list ? Math.round(list.clientHeight) : 0,
      scrollHeight: list ? Math.round(list.scrollHeight) : 0,
      maxHeight: listStyle ? listStyle.maxHeight : '',
      display: listStyle ? listStyle.display : '',
      columns: new Set(rects.map((item) => Math.round(item.left))).size,
      cardHeights: rects.map((item) => Math.round(item.bottom - item.top)),
      detailsHidden: cards.every((card) => {
        const detail = card.querySelector('.xk-sub-node-detail');
        return !detail || window.getComputedStyle(detail).display === 'none';
      }),
      pingButtons: cards.map((card) => {
        const button = card.querySelector('.xk-outbounds-node-ping');
        const rect = button?.getBoundingClientRect();
        return {
          width: rect ? Math.round(rect.width) : 0,
          height: rect ? Math.round(rect.height) : 0,
          radius: button ? window.getComputedStyle(button).borderRadius : '',
        };
      }),
      pingAll: (() => {
        const button = document.querySelector('#outbounds-nodes-pingall');
        const rect = button?.getBoundingClientRect();
        return {
          width: rect ? Math.round(rect.width) : 0,
          height: rect ? Math.round(rect.height) : 0,
          radius: button ? window.getComputedStyle(button).borderRadius : '',
        };
      })(),
      summary: (() => {
        const badge = document.querySelector('#outbounds-nodes-summary');
        const style = badge ? window.getComputedStyle(badge) : null;
        return {
          radius: style ? style.borderRadius : '',
          backgroundImage: style ? style.backgroundImage : '',
        };
      })(),
      globalMarker: (() => {
        const marker = document.createElement('span');
        marker.className = 'xk-sub-node-country is-globe';
        list?.appendChild(marker);
        const rect = marker?.getBoundingClientRect();
        const result = {
          width: rect ? Math.round(rect.width) : 0,
          height: rect ? Math.round(rect.height) : 0,
          radius: marker ? window.getComputedStyle(marker).borderRadius : '',
        };
        marker.remove();
        return result;
      })(),
      latency: (() => {
        const badge = cards[0]?.querySelector('.xk-sub-node-latency');
        const style = badge ? window.getComputedStyle(badge) : null;
        return {
          radius: style ? style.borderRadius : '',
          backgroundImage: style ? style.backgroundImage : '',
        };
      })(),
      technicalTooltips: cards.map((card) => {
        const protocol = card.querySelector('.xk-sub-node-protocol');
        const endpoint = card.querySelector('.xk-sub-node-endpoint-cell');
        return {
          protocol: protocol?.getAttribute('data-tooltip') || '',
          endpoint: endpoint?.getAttribute('data-tooltip') || '',
        };
      }),
      overlaps,
    };
  });

  expect(layout.panelOverflow).toBe('hidden');
  expect(['auto', 'scroll']).toContain(layout.listOverflowY);
  expect(layout.maxHeight).not.toBe('none');
  expect(layout.scrollHeight).toBeGreaterThan(layout.clientHeight);
  expect(layout.display).toBe('grid');
  expect(layout.columns).toBeGreaterThanOrEqual(1);
  expect(layout.cardHeights.every((height) => height >= 72 && height <= 100)).toBe(true);
  expect(layout.detailsHidden).toBe(true);
  expect(layout.pingButtons.every((button) => (
    button.width >= 24 && button.height === 22 && button.radius === '4px'
  ))).toBe(true);
  expect(layout.pingAll.width).toBe(layout.pingAll.height);
  expect(layout.pingAll.width).toBeGreaterThanOrEqual(28);
  expect(layout.pingAll.radius).toBe('50%');
  expect(layout.summary.radius).toBe('6px');
  expect(layout.summary.backgroundImage).toBe('none');
  expect(layout.globalMarker).toEqual({ width: 20, height: 14, radius: '3px' });
  expect(layout.latency.radius).toBe('4px');
  expect(layout.latency.backgroundImage).toBe('none');
  expect(layout.technicalTooltips.every(({ protocol, endpoint }) => !protocol && !endpoint)).toBe(true);
  expect(layout.overlaps).toEqual([]);
});

test('main outbounds pool card relayouts cleanly after switching between Routing Xray and Routing Mihomo', async ({ page }) => {
  const nodes = buildDemoNodes();
  const nodeLatency = buildNodeLatency(nodes);

  await page.route('**/api/outbounds**', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        file: '04_outbounds.json',
        url: '',
        text: '// Generated by XKeen UI (outbounds pool)',
        config: {
          outbounds: nodes.map((node) => ({
            tag: node.tag,
            protocol: node.protocol,
          })),
        },
      }),
    });
  });

  await page.route('**/api/xray/outbounds/nodes**', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, nodes, node_latency: nodeLatency }),
    });
  });

  await page.route('**/api/mihomo-config', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, content: 'mode: rule\n' }),
    });
  });

  await page.route('**/api/mihomo-templates', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, templates: [] }),
    });
  });

  await openOutboundsPanel(page);
  await expect(page.locator('#outbounds-nodes-panel')).toBeVisible();
  await expect(page.locator('#outbounds-nodes-list .xk-outbounds-node-item')).toHaveCount(nodes.length);
  await expect(page.locator('#outbounds-body')).toHaveClass(/xk-outbounds-pool-fragment/);
  await expect(page.locator('#outbounds-body .outbounds-hints')).toBeHidden();

  const poolPresentation = await page.evaluate(() => {
    const summary = document.querySelector('#outbounds-fragment-summary');
    const flags = Array.from(document.querySelectorAll('#outbounds-nodes-list .xk-sub-node-country'));
    return {
      summaryVisible: !!summary && !summary.classList.contains('hidden')
        && window.getComputedStyle(summary).display !== 'none',
      flagCountries: flags.map((flag) => flag.getAttribute('data-country')),
      summaryMode: document.querySelector('#outbounds-body')?.classList.contains('xk-outbounds-summary-fragment') || false,
      hintsDisplay: window.getComputedStyle(document.querySelector('#outbounds-body .outbounds-hints')).display,
    };
  });
  expect(poolPresentation.summaryVisible).toBe(false);
  expect(poolPresentation.flagCountries).toContain('NL');
  expect(poolPresentation.flagCountries).toContain('DE');
  expect(poolPresentation.flagCountries).toContain('SE');
  expect(poolPresentation.summaryMode).toBe(true);
  expect(poolPresentation.hintsDisplay).toBe('none');

  await selectPanelView(page, 'mihomo');
  await expect(page.locator('#view-mihomo')).toBeVisible();

  await selectPanelView(page, 'routing');
  await expect(page.locator('#view-routing')).toBeVisible();
  await expect(page.locator('#outbounds-nodes-panel')).toBeVisible();
  await page.waitForTimeout(450);

  const layout = await page.evaluate(() => {
    const panel = document.querySelector('#outbounds-nodes-panel');
    const list = document.querySelector('#outbounds-nodes-list');
    const cards = Array.from(document.querySelectorAll('#outbounds-nodes-list .xk-outbounds-node-item'));
    const rects = cards.map((card, index) => {
      const rect = card.getBoundingClientRect();
      return {
        index,
        left: rect.left,
        top: rect.top,
        right: rect.right,
        bottom: rect.bottom,
      };
    });
    const overlaps = [];
    for (let i = 0; i < rects.length; i += 1) {
      for (let j = i + 1; j < rects.length; j += 1) {
        const a = rects[i];
        const b = rects[j];
        const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (x > 2 && y > 2) overlaps.push({ i, j, x, y });
      }
    }
    const listStyle = list ? window.getComputedStyle(list) : null;
    const panelStyle = panel ? window.getComputedStyle(panel) : null;
    return {
      panelOverflow: panelStyle ? panelStyle.overflow : '',
      listOverflowY: listStyle ? listStyle.overflowY : '',
      clientHeight: list ? Math.round(list.clientHeight) : 0,
      scrollHeight: list ? Math.round(list.scrollHeight) : 0,
      overlaps,
    };
  });

  expect(layout.panelOverflow).toBe('hidden');
  expect(['auto', 'scroll']).toContain(layout.listOverflowY);
  expect(layout.scrollHeight).toBeGreaterThan(layout.clientHeight);
  expect(layout.overlaps).toEqual([]);
});

test('main outbounds subscription fragment hides single-outbound technical fields', async ({ page }) => {
  const nodes = buildDemoNodes().slice(0, 2);
  const fragment = '04_outbounds.cdn.pecan.run.json';

  await page.addInitScript((selectedFragment) => {
    localStorage.setItem('xkeen.outbounds.fragment', selectedFragment);
  }, fragment);

  await page.route('**/api/outbounds/fragments', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        current: fragment,
        items: [{ name: fragment }],
      }),
    });
  });

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        subscriptions: [{ id: 'demo-sub', output_file: fragment }],
      }),
    });
  });

  await page.route('**/api/outbounds**', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        file: fragment,
        url: '',
        config: {
          outbounds: nodes.map((node) => ({ tag: node.tag, protocol: node.protocol })),
        },
      }),
    });
  });

  await page.route('**/api/xray/outbounds/nodes**', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, nodes, node_latency: buildNodeLatency(nodes) }),
    });
  });

  await openOutboundsPanel(page);
  await expect(page.locator('#outbounds-body')).toHaveClass(/xk-outbounds-subscription-fragment/);
  await expect(page.locator('#outbounds-body .outbounds-hints')).toBeHidden();
  await expect(page.locator('#outbounds-proto')).toBeHidden();
  await expect(page.locator('#outbounds-type')).toBeHidden();
  await expect(page.locator('#outbounds-security')).toBeHidden();
  await expect(page.locator('#outbounds-nodes-list .xk-outbounds-node-item')).toHaveCount(nodes.length);
});

test('subscriptions modal cards stay separated at medium width', async ({ page }) => {
  const nodes = buildDemoNodes();
  const subscription = buildDemoSubscription(nodes);

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, subscriptions: [subscription] }),
    });
  });

  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();

  const modal = page.locator('#outbounds-subscriptions-modal .modal-content');
  await modal.evaluate((node) => {
    node.style.width = '820px';
    node.style.maxWidth = '820px';
  });

  await expect(page.locator('#outbounds-subscriptions-modal .xk-sub-node-item')).toHaveCount(nodes.length);
  await page.waitForTimeout(300);

  const layout = await page.evaluate(() => {
    const modal = document.querySelector('#outbounds-subscriptions-modal .modal-content');
    const modalBody = document.querySelector('#outbounds-subscriptions-modal .modal-body');
    const panel = document.querySelector('#outbounds-subscriptions-nodes-panel');
    const list = document.querySelector('#outbounds-subscriptions-nodes-list');
    const cards = Array.from(document.querySelectorAll('#outbounds-subscriptions-nodes-list .xk-sub-node-item'));
    const rects = cards.map((card, index) => {
      const rect = card.getBoundingClientRect();
      return {
        index,
        left: rect.left,
        top: rect.top,
        right: rect.right,
        bottom: rect.bottom,
        width: rect.width,
        height: rect.height,
        text: String(card.querySelector('.xk-sub-node-name')?.textContent || '').trim(),
      };
    });
    const overlaps = [];
    for (let i = 0; i < rects.length; i += 1) {
      for (let j = i + 1; j < rects.length; j += 1) {
        const a = rects[i];
        const b = rects[j];
        const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (x > 2 && y > 2) {
          overlaps.push({ a: a.text, b: b.text, x, y });
        }
      }
    }
    const columns = Array.from(new Set(rects.map((item) => Math.round(item.left))));
    return {
      modalWidth: modal ? Math.round(modal.getBoundingClientRect().width) : 0,
      modalBodyHeight: modalBody ? Math.round(modalBody.getBoundingClientRect().height) : 0,
      modalBodyScrollHeight: modalBody ? Math.round(modalBody.scrollHeight) : 0,
      panelTop: panel ? Math.round(panel.getBoundingClientRect().top) : 0,
      panelHeight: panel ? Math.round(panel.getBoundingClientRect().height) : 0,
      listWidth: list ? Math.round(list.getBoundingClientRect().width) : 0,
      listHeight: list ? Math.round(list.getBoundingClientRect().height) : 0,
      columns: columns.length,
      overlaps,
      compact: !!(modal && modal.classList.contains('xk-sub-modal-compact')),
      narrow: !!(modal && modal.classList.contains('xk-sub-modal-narrow')),
      firstCardHeights: rects.slice(0, 4).map((item) => ({ text: item.text, height: Math.round(item.height) })),
    };
  });

  // Scroll the modal body to the nodes section so the screenshot shows the broken layout directly.
  await page.locator('#outbounds-subscriptions-nodes-panel').scrollIntoViewIfNeeded();

  expect(layout.overlaps).toEqual([]);
});

test('subscriptions modal presents nodes as a compact server tile grid on desktop', async ({ page }) => {
  await page.setViewportSize({ width: 1365, height: 768 });
  const nodes = buildDemoNodes();
  const subscription = buildDemoSubscription(nodes);

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, subscriptions: [subscription] }),
    });
  });

  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();
  await expect(page.locator('#outbounds-subscriptions-modal .xk-sub-node-item')).toHaveCount(nodes.length);
  await page.waitForTimeout(250);

  const layout = await page.evaluate(() => {
    const modal = document.querySelector('#outbounds-subscriptions-modal .modal-content');
    const list = document.querySelector('#outbounds-subscriptions-nodes-list');
    const cards = Array.from(document.querySelectorAll('#outbounds-subscriptions-nodes-list .xk-sub-node-item'));
    const rects = cards.map((card) => {
      const rect = card.getBoundingClientRect();
      const endpoint = card.querySelector('.xk-sub-node-endpoint');
      return {
        left: Math.round(rect.left),
        top: Math.round(rect.top),
        right: Math.round(rect.right),
        bottom: Math.round(rect.bottom),
        width: Math.round(rect.width),
        endpoint: String(endpoint?.textContent || '').trim(),
        endpointDisplay: endpoint ? window.getComputedStyle(endpoint).display : '',
        endpointClipped: endpoint ? endpoint.scrollWidth > endpoint.clientWidth + 1 : true,
      };
    });
    const overlaps = [];
    for (let i = 0; i < rects.length; i += 1) {
      for (let j = i + 1; j < rects.length; j += 1) {
        const a = rects[i];
        const b = rects[j];
        const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (x > 2 && y > 2) overlaps.push({ i, j, x, y });
      }
    }
    return {
      modalWidth: modal ? Math.round(modal.getBoundingClientRect().width) : 0,
      listWidth: list ? Math.round(list.getBoundingClientRect().width) : 0,
      columns: Array.from(new Set(rects.map((item) => item.left))).length,
      minTileWidth: rects.length ? Math.min(...rects.map((item) => item.width)) : 0,
      maxTileWidth: rects.length ? Math.max(...rects.map((item) => item.width)) : 0,
      maxTileHeight: rects.length ? Math.max(...rects.map((item) => item.bottom - item.top)) : 0,
      endpoints: rects.map((item) => item.endpoint),
      endpointDisplays: rects.map((item) => item.endpointDisplay),
      clippedEndpoints: rects.filter((item) => item.endpointClipped).map((item) => item.endpoint),
      overlaps,
    };
  });

  expect(layout.columns).toBeGreaterThanOrEqual(5);
  expect(layout.modalWidth).toBeGreaterThanOrEqual(1280);
  expect(layout.minTileWidth).toBeGreaterThanOrEqual(232);
  expect(layout.maxTileWidth).toBeLessThanOrEqual(275);
  expect(layout.maxTileHeight).toBeLessThanOrEqual(88);
  expect(layout.endpoints).toContain('195.133.25.89:443');
  expect(layout.endpointDisplays.every((display) => display !== 'none')).toBe(true);
  expect(layout.clippedEndpoints).toEqual([]);
  expect(layout.overlaps).toEqual([]);
});

test('Xray subscriptions display Somalia and a neutral globe for unknown flags', async ({page})=>{
  const base=buildDemoNodes()[0];
  const nodes=['🇸🇴 Анти «Белые списки» 90','🇿🇿 Unknown'].map((name,i)=>({...base,key:`flag-${i}`,name,tag:name}));
  const subscription=buildDemoSubscription(nodes);
  await page.route('**/api/xray/subscriptions',r=>r.fulfill({json:{ok:true,subscriptions:[subscription]}}));
  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();
  const cards=page.locator('#outbounds-subscriptions-nodes-list .xk-sub-node-item');
  await expect(cards).toHaveCount(2);
  await expect(cards.nth(0).locator('.xk-sub-node-country svg use')).toHaveAttribute('href',/#flag-SO$/);
  await expect(cards.nth(0).locator('.xk-sub-node-title-text')).toHaveText('Анти «Белые списки» 90');
  await expect(cards.nth(1).locator('.xk-country-globe')).toBeVisible();
  await expect(cards.nth(1).locator('.xk-sub-node-title-text')).toHaveText('Unknown');
});

test('Xray server cards do not duplicate a country flag from the provider name', async ({ page }) => {
  const nodes = buildDemoNodes().slice(0, 3);
  const subscription = buildDemoSubscription(nodes);

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, subscriptions: [subscription] }),
    });
  });

  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();

  const cards = page.locator('#outbounds-subscriptions-nodes-list .xk-sub-node-item');
  await expect(cards).toHaveCount(3);
  await expect(cards.nth(0).locator('.xk-sub-node-country')).toHaveAttribute('data-country', 'DE');
  await expect(cards.nth(0).locator('.xk-sub-node-title-text')).toHaveText('de-XXX-Germany.98.1016');
  await expect(cards.nth(1).locator('.xk-sub-node-title-text')).toHaveText('se-YYY-Sweden.e026');
  await expect(cards.nth(2).locator('.xk-sub-node-title-text')).toHaveText('nl-YYY-Netherlands.0005');
});

test('Xray latency values use the same color scale as Mihomo', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-05-03T03:09:37Z') });
  const nodes = buildDemoNodes().slice(0, 3);
  const subscription = buildDemoSubscription(nodes, {
    node_latency: {
      [nodes[0].key]: { status: 'ok', delay_ms: 200, checked_at: 1777777777 },
      [nodes[1].key]: { status: 'ok', delay_ms: 500, checked_at: 1777777777 },
      [nodes[2].key]: { status: 'ok', delay_ms: 900, checked_at: 1777777777 },
    },
  });

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, subscriptions: [subscription] }),
    });
  });

  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();
  await selectSubscriptionProbeMode(page, 'proxy');

  const probes = page.locator('#outbounds-subscriptions-nodes-list .xk-xray-node-probe');
  await expect(probes).toHaveCount(3);
  await expect(probes.nth(0)).toHaveAttribute('data-probe-tone', 'good');
  await expect(probes.nth(1)).toHaveAttribute('data-probe-tone', 'warning');
  await expect(probes.nth(2)).toHaveAttribute('data-probe-tone', 'bad');

  const colors = await probes.evaluateAll((items) => items.map((item) => window.getComputedStyle(item).color));
  expect(new Set(colors).size).toBe(3);
});

test('subscription TCP and Proxy modes keep independent latency histories', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-05-03T03:09:37Z') });
  const nodes = buildDemoNodes().slice(0, 1);
  const checkedAt = 1777777777;
  const subscription = buildDemoSubscription(nodes, {
    node_tcp_latency: {
      [nodes[0].key]: { status: 'ok', delay_ms: 111, checked_at: checkedAt },
    },
    node_latency: {
      [nodes[0].key]: { status: 'ok', delay_ms: 777, checked_at: checkedAt },
    },
  });

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({ json: { ok: true, subscriptions: [subscription] } });
  });

  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();

  const probe = page.locator('#outbounds-subscriptions-nodes-list .xk-xray-node-probe');
  await expect(probe).toHaveText('111 мс');
  await expect(probe).toHaveAttribute('data-probe-mode', 'tcp');

  await selectSubscriptionProbeMode(page, 'proxy');
  await expect(probe).toHaveText('777 мс');
  await expect(probe).toHaveAttribute('data-probe-mode', 'proxy');
});

test('Xray server cards use Mihomo-style latency icons, concise hints and history', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-05-03T03:09:37Z') });
  const nodes = buildDemoNodes().slice(0, 3);
  const checkedAt = 1777777777;
  const subscription = buildDemoSubscription(nodes, {
    node_latency: {
      [nodes[0].key]: {
        status: 'ok', delay_ms: 180, checked_at: checkedAt,
        history: [
          { status: 'ok', delay_ms: 180, checked_at: checkedAt },
          { status: 'ok', delay_ms: 240, checked_at: checkedAt - 60 },
        ],
      },
      [nodes[1].key]: {
        status: 'error', error: 'timeout', checked_at: checkedAt,
        history: [{ status: 'error', error: 'timeout', checked_at: checkedAt }],
      },
    },
  });

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, subscriptions: [subscription] }),
    });
  });

  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();
  await selectSubscriptionProbeMode(page, 'proxy');

  const probes = page.locator('#outbounds-subscriptions-nodes-list .xk-xray-node-probe');
  const measured = probes.nth(0);
  const failed = probes.nth(1);
  const idle = probes.nth(2);

  await expect(measured).toHaveText('180 мс');
  await expect(measured).toHaveAttribute('data-xray-delay-history', '1');
  await expect(measured).toHaveAttribute('data-tooltip-silent', '1');
  await expect(failed.locator('use')).toHaveAttribute('href', /#xk-alert$/);
  await expect(idle.locator('use')).toHaveAttribute('href', /#xk-bolt$/);
  await expect(idle).toHaveAttribute(
    'data-tooltip',
    /Задержка не измерена\. Нажмите, чтобы проверить\.[\s\S]*Proxy-проверка/,
  );

  await measured.hover();
  const history = page.locator('#xray-delay-history-popover');
  await expect(history).toBeVisible();
  await expect(history).toContainText('История задержки');
  await expect(history).toContainText('180 мс');
  await expect(history).toContainText('240 мс');
  await expect(history.locator('.xk-xray-delay-history-row')).toHaveCount(2);
});

test('Xray latency stays visible but becomes muted after five minutes on cards and in subscriptions', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-08-18T20:00:00Z') });
  const nodes = buildDemoNodes().slice(0, 1);
  const checkedAt = Date.parse('2026-08-18T20:00:00Z') / 1000;
  const nodeLatency = {
    [nodes[0].key]: {
      status: 'ok', delay_ms: 180, checked_at: checkedAt,
      history: [{ status: 'ok', delay_ms: 180, checked_at: checkedAt }],
    },
  };
  const subscription = buildDemoSubscription(nodes, { node_latency: nodeLatency });

  await page.addInitScript(() => {
    localStorage.setItem('xkeen.outbounds.fragment', '04_outbounds.json');
  });
  await page.route('**/api/outbounds/fragments', (route) => route.fulfill({
    json: {
      ok: true, dir: '/tmp/xray/configs', current: '04_outbounds.json',
      items: [{ name: '04_outbounds.json' }],
    },
  }));
  await page.route('**/api/outbounds**', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      json: {
        ok: true,
        file: '04_outbounds.json',
        url: 'vless://demo@example.com:443?type=tcp&security=reality#demo',
        config: { outbounds: [{ tag: 'proxy', protocol: 'vless' }] },
      },
    });
  });
  await page.route('**/api/xray/outbounds/nodes**', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({ json: { ok: true, nodes, node_latency: nodeLatency } });
  });
  await page.route('**/api/xray/outbounds/active**', (route) => route.fulfill({
    json: { ok: true, available: false, active: null, reason: 'no_match' },
  }));
  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({ json: { ok: true, subscriptions: [subscription] } });
  });

  await openOutboundsPanel(page);
  await selectOutboundsProbeMode(page, 'proxy');
  const cardProbe = page.locator('#outbounds-nodes-list .xk-xray-node-probe');
  await expect(cardProbe).toHaveText('180 мс');
  await expect(cardProbe).toHaveAttribute('data-probe-tone', 'good');

  await page.locator('#outbounds-subscriptions-btn').click();
  await expect(page.locator('#outbounds-subscriptions-modal')).toBeVisible();
  await page.locator('tr[data-sub-id="demo-sub"]').click();
  await selectSubscriptionProbeMode(page, 'proxy');
  const subscriptionProbe = page.locator('#outbounds-subscriptions-nodes-list .xk-xray-node-probe');
  await expect(subscriptionProbe).toHaveText('180 мс');
  await expect(subscriptionProbe).toHaveAttribute('data-probe-tone', 'good');

  await page.clock.fastForward((5 * 60 * 1000) + 100);
  await expect(cardProbe).toHaveText('180 мс');
  await expect(cardProbe).toHaveAttribute('data-probe-tone', 'stale');
  await expect(subscriptionProbe).toHaveText('180 мс');
  await expect(subscriptionProbe).toHaveAttribute('data-probe-tone', 'stale');

  const staleOpacity = await subscriptionProbe.evaluate((node) => window.getComputedStyle(node).opacity);
  expect(Number(staleOpacity)).toBeLessThan(1);
});

test('subscriptions servers expand into a resized modal and keep compact actions', async ({ page }) => {
  await page.setViewportSize({ width: 1400, height: 1200 });
  const nodes = Array.from({ length: 60 }, (_, index) => ({
    ...buildDemoNodes()[index % buildDemoNodes().length],
    key: `resized-node-${index + 1}`,
    name: `Resized server ${index + 1}`,
    tag: `demo-sub--resized-node-${index + 1}`,
  }));
  const subscription = buildDemoSubscription(nodes);

  await page.route('**/api/xray/subscriptions', async (route) => {
    if (route.request().method() !== 'GET') {
      await route.fallback();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, subscriptions: [subscription] }),
    });
  });

  await openSubscriptionsModal(page);
  await page.locator('tr[data-sub-id="demo-sub"]').click();
  await expect(page.locator('#outbounds-subscriptions-nodes-list .xk-sub-node-item')).toHaveCount(nodes.length);

  await page.locator('#outbounds-subscriptions-modal .modal-content').evaluate((node) => {
    node.style.width = '1300px';
    node.style.height = '1000px';
  });
  await page.waitForTimeout(100);

  const layout = await page.evaluate(() => {
    const box = (node) => {
      const rect = node?.getBoundingClientRect();
      return rect ? {
        height: Math.round(rect.height),
        clientHeight: node.clientHeight,
        scrollHeight: node.scrollHeight,
      } : null;
    };
    const modal = document.querySelector('#outbounds-subscriptions-modal .modal-content');
    const body = document.querySelector('#outbounds-subscriptions-modal .modal-body');
    const list = document.querySelector('#outbounds-subscriptions-nodes-list');
    const ping = document.querySelector('#outbounds-subscriptions-nodes-list .xk-sub-node-ping');
    const exclude = document.querySelector('#outbounds-subscriptions-nodes-list .xk-sub-node-toggle');
    return {
      modal: box(modal),
      body: box(body),
      list: box(list),
      ping: ping ? {
        width: Math.round(ping.getBoundingClientRect().width),
        height: Math.round(ping.getBoundingClientRect().height),
        radius: window.getComputedStyle(ping).borderRadius,
      } : null,
      exclude: exclude ? {
        width: Math.round(exclude.getBoundingClientRect().width),
        height: Math.round(exclude.getBoundingClientRect().height),
        radius: window.getComputedStyle(exclude).borderRadius,
        background: window.getComputedStyle(exclude).backgroundColor,
      } : null,
    };
  });

  expect(layout.modal.height).toBeGreaterThanOrEqual(990);
  expect(layout.list.height).toBeGreaterThan(350);
  // The server list grows with its cards instead of scrolling inside itself;
  // the window is what scrolls once the cards outgrow the modal.
  expect(layout.list.scrollHeight).toBeLessThanOrEqual(layout.list.clientHeight + 1);
  expect(layout.body.scrollHeight).toBeGreaterThan(layout.body.clientHeight);
  expect(layout.ping.width).toBeGreaterThanOrEqual(28);
  expect(layout.ping.height).toBe(22);
  expect(layout.ping.radius).toBe('4px');
  expect(layout.exclude.width).toBe(layout.exclude.height);
  expect(layout.exclude.width).toBe(22);
  expect(layout.exclude.radius).not.toBe('50%');
  expect(layout.exclude.background).toBe('rgba(0, 0, 0, 0)');
});
