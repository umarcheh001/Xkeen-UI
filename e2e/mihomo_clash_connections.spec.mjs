import { test, expect, selectPanelView, openMihomoConfig } from './fixtures.mjs';


function statusPayload() {
  return {
    ok: true,
    state: 'ready',
    schema_version: 1,
    core: { version: 'test-1.0' },
    runtime: { mode: 'rule' },
    capabilities: {
      status: true,
      connections_snapshot: true,
      connections_stream: false,
      connection_disconnect: true,
    },
  };
}


function connectionsPayload(ids = ['connection-one', 'connection-two']) {
  return {
    ok: true,
    schema_version: 1,
    download_total: 4096,
    upload_total: 2048,
    memory: 1048576,
    total_connections: ids.length,
    truncated: false,
    fallback: { transport: 'http-snapshot', poll_interval_ms: 2000 },
    capabilities: {
      connections_snapshot: true,
      connections_stream: false,
      connection_disconnect: true,
    },
    connections: ids.map((id, index) => ({
      id,
      metadata: {
        network: index ? 'udp' : 'tcp',
        type: 'Mixed',
        source_ip: `192.0.2.${index + 1}`,
        source_port: '5000',
        source_name: index ? 'Phone' : 'Laptop',
        source_geoip: ['PRIVATE'],
        source_ip_asn: '',
        destination_ip: '198.51.100.10',
        destination_geoip: ['US'],
        destination_ip_asn: 'AS64500',
        destination_port: '443',
        host: index ? 'video.example' : 'docs.example',
        sniff_host: '',
        inbound_name: 'mixed-in',
        inbound_user: '',
        inbound_ip: '192.0.2.254',
        inbound_port: '7890',
        remote_destination: '198.51.100.10:443',
        dns_mode: 'normal-redir',
        process: index ? 'browser' : '',
        process_path: index ? '/usr/bin/browser' : '',
        uid: index ? 1000 : 0,
        smart_block: index ? 'normal' : '',
      },
      upload: 100 + index,
      download: 200 + index,
      start: new Date(Date.now() - (index + 1) * 60000).toISOString(),
      chains: ['DE AUTO', index ? 'node-b' : '🇩🇪 node-a'],
      provider_chains: [],
      rule: 'DomainSuffix',
      rule_payload: 'example',
      routing_explanation: {
        confirmed: true,
        complete: true,
        chain: [
          { kind: 'device', value: index ? 'Phone' : 'Laptop', source: 'keenetic-map' },
          { kind: 'host', value: index ? 'video.example' : 'docs.example', source: 'mihomo' },
          { kind: 'rule', value: 'DomainSuffix', source: 'mihomo' },
          { kind: 'group', value: 'DE AUTO', source: 'mihomo' },
          { kind: 'selected_node', value: index ? 'node-b' : 'node-a', source: 'mihomo' },
        ],
      },
    })),
  };
}


function groupsPayload() {
  return {
    ok: true,
    schema_version: 1,
    groups: [{
      name: 'DE AUTO', type: 'Selector', now: '🇩🇪 node-a', icon: 'https://icons.example/auto.svg',
      nodes: [
        { name: '🇩🇪 node-a', type: 'VLESS', alive: true },
        { name: 'node-b', type: 'Trojan', alive: true },
      ],
    }],
    global_group: null,
    providers: [],
    truncated: false,
  };
}


test('Mihomo telemetry retries HTTP after a failed snapshot while the remote socket stays silent', async ({ page }) => {
  test.setTimeout(45_000);
  const status = statusPayload();
  status.capabilities.telemetry_stream = true;
  let requests = 0;
  let stream;
  await page.route('**/api/mihomo/clash/status', r => r.fulfill({ json: status }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.route('**/api/ws-token', r => r.fulfill({ json: { ok: true, token: 'silent-telemetry' } }));
  await page.routeWebSocket(/\/ws\/mihomo-clash\/telemetry/, socket => { stream = socket; });
  await page.route('**/api/mihomo/clash/connections', r => {
    requests += 1;
    if (requests === 1) return r.fulfill({ status: 503, json: { error: 'temporary remote failure' } });
    return r.fulfill({ json: { ...connectionsPayload(['remote-recovered']), capabilities: { ...status.capabilities } } });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('[data-connection-id="remote-recovered"]')).toBeVisible();
  expect(requests).toBeGreaterThanOrEqual(2);
  await expect(page.locator('#mihomo-clash-connections-notice')).not.toContainText('Не удалось');
  await expect.poll(() => !!stream).toBe(true);
  stream.send(JSON.stringify({ type: 'mihomo-clash-telemetry', schema_version: 1, state: 'live', received_at_ms: Date.now(),
    payload: { connections: connectionsPayload(['stream-recovered']) } }));
  await expect(page.locator('[data-connection-id="stream-recovered"]')).toBeVisible();
  const beforeSilence = requests;
  await expect.poll(() => requests, { timeout: 15_000 }).toBeGreaterThan(beforeSilence);
  await expect(page.locator('[data-connection-id="remote-recovered"]')).toBeVisible();
});

test('Mihomo connections use HTTP fallback, local filters, inspector and confirmed disconnect', async ({ page }) => {
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  let ids = ['connection-one', 'connection-two'];
  const disconnects = [];
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', (route) => route.fulfill({ json: groupsPayload() }));
  await page.route(/\/api\/mihomo\/clash\/connections(?:\/.*)?$/, async (route) => {
    const request = route.request();
    if (request.method() === 'DELETE') {
      const id = decodeURIComponent(new URL(request.url()).pathname.split('/').pop());
      disconnects.push(id);
      await route.fulfill({ json: { ok: true, schema_version: 1, disconnected: true } });
      return;
    }
    await route.fulfill({ json: connectionsPayload(ids) });
  });

  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.evaluate(async () => {
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    mod.activateMihomoClashWorkspace({ reason: 'e2e' });
  });
  await page.locator('#mihomo-clash-tab-connections').click();

  await expect(page.locator('#mihomo-clash-stream-state')).toHaveText('HTTP fallback');
  await expect(page.locator('#mihomo-clash-connection-count')).toHaveText('2');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(2);
  await expect(page.locator('#mihomo-clash-connections-rows')).toContainText('Laptop');
  await expect(page.locator('#mihomo-clash-connections-rows')).toContainText('DE AUTO');
  await expect(page.locator('#mihomo-clash-connections-rows')).toContainText('node-a');
  const firstRoute = page.locator('[data-connection-id="connection-one"] [data-label="Маршрут"]');
  await expect(firstRoute.locator('.xk-mihomo-connection-route-icon img')).toHaveAttribute('src', 'https://icons.example/auto.svg');
  await expect(firstRoute.locator('.xk-mihomo-connection-flag')).toHaveAttribute('data-country', 'DE');
  await expect(firstRoute.locator('.xk-mihomo-connection-flag')).toHaveAttribute('aria-label', 'Germany');
  const firstSource = page.locator('[data-connection-id="connection-one"] td').first();
  await expect(firstSource).toContainText('192.0.2.1:5000');
  await expect(firstSource.locator('.xk-mihomo-device-name')).toHaveText('Laptop');
  await expect.poll(() => firstSource.locator('.xk-mihomo-device-name').evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      background: style.backgroundColor,
      borderRadius: style.borderRadius,
      borderLeftStyle: style.borderLeftStyle,
    };
  })).toEqual({
    background: 'rgb(236, 238, 242)',
    borderRadius: '999px',
    borderLeftStyle: 'solid',
  });

  await firstSource.locator('.xk-mihomo-device-name').click();
  await expect(page.locator('#mihomo-clash-connection-exact-filter')).toContainText('192.0.2.1');
  await expect(page.locator('#mihomo-clash-connections-filter')).toHaveValue('');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await page.locator('#mihomo-clash-connection-exact-filter').click();

  const destinationSort = page.locator('thead [data-mihomo-connection-sort="destination"]');
  await destinationSort.click();
  await expect(destinationSort).toHaveAttribute('aria-sort', 'ascending');
  await destinationSort.click();
  await expect(destinationSort).toHaveAttribute('aria-sort', 'descending');

  const closeButton = page.locator('[data-mihomo-connection-close="connection-one"]');
  await expect(closeButton).toHaveAttribute('data-tooltip', 'Завершить соединение');
  const closeColorBeforeHover = await closeButton.evaluate((element) => getComputedStyle(element).color);
  await closeButton.hover();
  await expect.poll(() => closeButton.evaluate((element) => getComputedStyle(element).color))
    .not.toBe(closeColorBeforeHover);

  await page.locator('#mihomo-clash-connections-filter').fill('video.example');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await page.locator('#mihomo-clash-connections-filter').fill('');
  await page.locator('#mihomo-clash-connections-network').selectOption('udp');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await page.locator('#mihomo-clash-connections-network').selectOption('all');

  await page.locator('[data-connection-id="connection-one"]').click();
  await expect(page.locator('#mihomo-clash-connection-inspector')).toBeVisible();
  await expect(page.locator('#mihomo-clash-connection-inspector-title')).toHaveText('docs.example:443');
  await expect(page.locator('#mihomo-clash-connection-inspector-source')).toHaveText('Laptop · 192.0.2.1:5000');
  await expect(page.locator('#mihomo-clash-connection-inspector-summary > div')).toHaveCount(4);
  await expect(page.locator('#mihomo-clash-connection-inspector-summary')).toContainText('↓ 200 Б · ↑ 100 Б');
  // A hidden Smart action must not take the disconnect footer down with it.
  await expect(page.locator('#mihomo-clash-connection-inspector-disconnect')).toBeVisible();
  await expect(page.locator('#mihomo-clash-connection-inspector-smart-block')).toBeHidden();
  await expect(page.locator('[data-connection-id="connection-one"] .xk-mihomo-connection-smart-block')).toHaveCount(0);
  await expect(page.locator('[data-connection-id="connection-two"] .xk-mihomo-connection-smart-block')).toHaveCount(1);
  await expect(page.locator('#mihomo-clash-connection-inspector-summary')).toContainText('DomainSuffix');
  await expect(page.locator('#mihomo-clash-connection-inspector-summary')).toContainText('Подтверждён');
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).toContainText('normal-redir');
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).toContainText('AS64500');
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).not.toContainText('Не определён');
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).not.toContainText('Объяснение маршрута');
  await expect(page.locator('#mihomo-clash-connection-inspector-details dt').filter({ hasText: /^Удалённый адрес$/ })).toHaveCount(0);
  const detailLabels = page.locator('#mihomo-clash-connection-inspector-details dt');
  for (const repeatedLabel of ['Устройство', 'IP источника', 'Порт источника', 'Назначение', 'Порт назначения', 'UID']) {
    await expect(detailLabels.filter({ hasText: new RegExp(`^${repeatedLabel}$`) })).toHaveCount(0);
  }
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).toContainText('Длительность');
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).not.toContainText('Закрыто—');
  const inspectorLayout = await page.locator('#mihomo-clash-connection-inspector').evaluate((element) => {
    const details = element.querySelector('#mihomo-clash-connection-inspector-details');
    const metadataRows = [...details.children];
    const actions = [...element.querySelectorAll('.xk-mihomo-connection-inspector-actions > button')];
    return {
      display: getComputedStyle(element).display,
      columns: getComputedStyle(details).gridTemplateColumns.split(' ').length,
      rowsSeparated: metadataRows.every((row) => getComputedStyle(row).display === 'grid'),
      iconActions: actions.every((button) => button.classList.contains('btn-icon')
        && Math.abs(button.getBoundingClientRect().width - button.getBoundingClientRect().height) <= 2),
      overflow: element.scrollWidth > element.clientWidth,
    };
  });
  expect(inspectorLayout).toEqual({
    display: 'grid', columns: 1, rowsSeparated: true, iconActions: true, overflow: false,
  });
  await page.locator('#mihomo-clash-connection-copy').click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toContain('Источник: 192.0.2.1:5000');
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).not.toContain('UID:');

  await page.locator('[data-connection-id="connection-two"]').click();
  await expect(page.locator('#mihomo-clash-connection-inspector-details dt').filter({ hasText: /^UID$/ })).toHaveCount(1);
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).toContainText('1000');
  await expect(page.locator('#mihomo-clash-connection-inspector-smart-block')).toBeVisible();
  await expect(page.locator('#mihomo-clash-connection-inspector-disconnect')).toBeVisible();
  await page.locator('[data-connection-id="connection-one"]').click();

  await page.locator('#mihomo-clash-connection-inspector-disconnect').click();
  await expect(page.locator('#confirm-modal')).not.toHaveClass(/hidden/);
  await page.locator('#confirm-modal-ok-btn').click();
  await expect.poll(() => disconnects).toEqual(['connection-one']);
  // The row remains until a subsequent authoritative snapshot removes it.
  await expect(page.locator('[data-connection-id="connection-one"]')).toHaveCount(1);

  ids = ['connection-two'];
  await page.locator('#mihomo-clash-connections-refresh').click();
  await expect(page.locator('[data-connection-id="connection-one"]')).toHaveCount(0);
  await page.locator('#mihomo-clash-connections-closed-tab').click();
  await expect(page.locator('#mihomo-clash-closed-count')).toHaveText('1');
  await expect(page.locator('[data-connection-id="connection-one"]')).toHaveAttribute('data-connection-state', 'closed');
  await expect(page.locator('[data-connection-id="connection-one"]')).toContainText('Закрыто');
  await page.locator('[data-connection-id="connection-one"]').click();
  await expect(page.locator('#mihomo-clash-connection-inspector-summary')).toContainText('Недавно закрыто');
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).toContainText('Закрыто');
  await expect(page.locator('#mihomo-clash-connection-inspector-details')).toContainText('Длительность сеанса');
  await page.locator('#mihomo-clash-closed-clear').click();
  await expect(page.locator('#mihomo-clash-closed-count')).toHaveText('0');

  await openMihomoConfig(page);
  await expect(page.locator('#mihomo-clash-runtime')).toBeHidden();
  await expect(page.locator('#mihomo-clash-stream-state')).toHaveText('Пауза');
});


test('Mihomo connections fill the desktop viewport and scroll inside the table', async ({ page }) => {
  const ids = Array.from({ length: 60 }, (_, index) => `scroll-${index}`);
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/connections', (route) => route.fulfill({ json: connectionsPayload(ids) }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(60);

  const layout = await page.evaluate(() => {
    const workspace = document.querySelector('#mihomo-clash-connections');
    const tableWrap = document.querySelector('#mihomo-clash-connections-table-wrap');
    const tableHead = document.querySelector('.xk-mihomo-connections-table th');
    const workspaceRect = workspace.getBoundingClientRect();
    const wrapStyle = getComputedStyle(tableWrap);
    return {
      workspaceHeight: workspaceRect.height,
      viewportHeight: window.innerHeight,
      overflowY: wrapStyle.overflowY,
      scrollable: tableWrap.scrollHeight > tableWrap.clientHeight,
      stickyHead: getComputedStyle(tableHead).position,
    };
  });
  expect(layout.workspaceHeight).toBeCloseTo(Math.max(420, layout.viewportHeight - 230), 0);
  expect(layout.overflowY).toBe('auto');
  expect(layout.scrollable).toBe(true);
  expect(layout.stickyHead).toBe('sticky');
});


test('Mihomo connection summary can be hidden, keeps updating and remembers its visibility', async ({ page }) => {
  let ids = Array.from({ length: 30 }, (_, index) => `summary-${index}`);
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/connections', route => route.fulfill({ json: connectionsPayload(ids) }));
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  const toggle = page.locator('#mihomo-clash-connections-summary-toggle');
  const summary = page.locator('#mihomo-clash-connections-summary');
  const table = page.locator('#mihomo-clash-connections-table-wrap');
  await expect(toggle).toBeHidden();
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(30);
  await expect(summary).toBeVisible();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(toggle.locator('use')).toHaveAttribute('href', /#xk-statistics$/);
  const parametersBox = await page.locator('[aria-controls="xk-mihomo-parameters-menu"]').boundingBox();
  const toggleBox = await toggle.boundingBox();
  expect(toggleBox.x).toBeGreaterThan(parametersBox.x + parametersBox.width);
  expect(toggleBox.height).toBe(parametersBox.height);
  expect(toggleBox.y).toBe(parametersBox.y);
  const expandedTable = await table.boundingBox();
  const summaryBox = await summary.boundingBox();
  await toggle.click();
  await expect(summary).toBeHidden();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  const compactTable = await table.boundingBox();
  expect(expandedTable.y - compactTable.y).toBeGreaterThanOrEqual(summaryBox.height);
  expect(compactTable.height - expandedTable.height).toBeGreaterThanOrEqual(summaryBox.height);

  // Hiding the statistics must not stop polling or remove the connection inspector.
  ids = ['summary-0'];
  await expect(page.locator('#mihomo-clash-connection-count')).toHaveText('1');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await page.locator('[data-connection-id="summary-0"]').click();
  const inspector = page.locator('#mihomo-clash-connection-inspector');
  await expect(inspector).toBeVisible();
  expect((await inspector.boundingBox()).y).toBe((await table.boundingBox()).y);
  await page.locator('#mihomo-clash-tab-rules').click();
  await expect(toggle).toBeHidden();
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(summary).toBeHidden();
  await page.reload();
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(summary).toBeHidden();
  await expect(toggle).toHaveAttribute('aria-pressed', 'false');
  await toggle.click();
  await expect(summary).toBeVisible();
  await expect(page.locator('#mihomo-clash-connection-count')).toHaveText('1');
  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 960 });
      await toggle.click();
      await expect(summary).toBeHidden();
      await page.screenshot({ path: `.tmp/mihomo-connections-compact-${theme}-${width}.png` });
      await toggle.press('Space');
      await expect(summary).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
  }
});

test('Mihomo connections mobile cards stay dense and keep filtering, sorting and disconnect controls', async ({ page }) => {
  test.setTimeout(90_000);
  let ids = Array.from({ length: 12 }, (_, i) => `mobile-${i}`);
  const disconnects = [];
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', r => r.fulfill({ json: groupsPayload() }));
  await page.route(/\/api\/mihomo\/clash\/connections(?:\/.*)?$/, r => {
    if (r.request().method() === 'DELETE') {
      disconnects.push(decodeURIComponent(new URL(r.request().url()).pathname.split('/').pop()));
      return r.fulfill({ json: { ok: true, disconnected: true } });
    }
    const payload = connectionsPayload(ids);
    payload.connections.forEach((row, i) => {
      row.metadata.host = i ? `video-${i}.example` : 'a-very-long-destination-name-for-mobile.example';
      row.chains = ['DE AUTO', i ? 'DIRECT' : '🇩🇪 node-a'];
    });
    return r.fulfill({ json: payload });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(12);
  await expect(page.locator('#mihomo-clash-connections-summary')).toBeHidden();
  for (const theme of ['dark', 'light']) {
    await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
    for (const width of [320, 360, 390, 430]) {
      await page.setViewportSize({ width, height: 844 });
      // Resizing can replace a row between resolving the locator and measuring it.
      await expect(async () => {
        const layout = await page.locator('#mihomo-clash-connections-rows tr').first().evaluate(row => {
          const box = row.getBoundingClientRect();
          const host = row.querySelector('[data-label="Назначение"]').getBoundingClientRect();
          const age = row.querySelector('[data-label="Возраст"]').getBoundingClientRect();
          const route = row.querySelector('[data-label="Маршрут"]').getBoundingClientRect();
          const close = row.querySelector('[data-label="Действие"]').getBoundingClientRect();
          const header = document.querySelector('.panel-header-shell').getBoundingClientRect();
          return { display: getComputedStyle(row).display, height: box.height, top: box.top, tabsTop: document.querySelector('.xk-mihomo-connections-view-tabs').getBoundingClientRect().top, headerBottom: header.bottom, edgeGap: Math.max(Math.abs(box.left - header.left), Math.abs(box.right - header.right)), hostRight: host.right, ageLeft: age.left, routeRight: route.right, closeLeft: close.left, overflow: document.documentElement.scrollWidth > innerWidth };
        });
        expect(layout.display).toBe('grid');
        expect(layout.overflow).toBe(false);
        expect(layout.edgeGap).toBeLessThanOrEqual(1);
        expect(layout.height).toBeLessThanOrEqual(110);
        expect(layout.top).toBeLessThan(240);
        expect(layout.tabsTop).toBeGreaterThanOrEqual(layout.headerBottom);
        expect(layout.routeRight).toBeLessThanOrEqual(layout.closeLeft);
        expect(layout.hostRight - 75).toBeLessThanOrEqual(layout.ageLeft);
      }).toPass({ timeout: 5000 });
      await expect(page.locator('#mihomo-clash-connections-sort')).toBeVisible();
      await expect(page.locator('.xk-mihomo-connections-table-wrap')).toHaveCSS('overflow', 'visible');
      for (const selector of [
        '.xk-mihomo-connections-view-tabs',
        '.xk-mihomo-connections-toolbar select',
        '.xk-mihomo-connections-notice',
        '#mihomo-clash-connections-rows tr',
      ]) {
        await expect(page.locator(selector).first()).toHaveCSS('background-image', /linear-gradient/);
      }
    }
    await page.screenshot({ path: `.tmp/mihomo-connections-mobile-${theme}.png` });
  }
  await page.locator('#mihomo-clash-connections-sort').selectOption('destination');
  await expect(page.locator('#mihomo-clash-connections-rows tr').first()).toHaveAttribute('data-connection-id', 'mobile-0');
  await page.locator('#mihomo-clash-connections-sort-direction').click();
  await expect(page.locator('#mihomo-clash-connections-rows tr').first()).not.toHaveAttribute('data-connection-id', 'mobile-0');
  await page.locator('#mihomo-clash-connections-network').selectOption('tcp');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await page.locator('#mihomo-clash-connections-network').selectOption('all');
  await page.locator('#mihomo-clash-connections-filter').fill('video-3');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await page.locator('#mihomo-clash-connections-filter').fill('');
  await page.locator('[data-connection-id="mobile-0"]').press('Enter');
  await expect(page.locator('#mihomo-clash-connection-inspector')).toBeVisible();
  const inspectorLayout = await page.locator('#mihomo-clash-connection-inspector').evaluate((inspector) => ({
    width: inspector.getBoundingClientRect().width,
    bottom: inspector.getBoundingClientRect().bottom,
    viewport: document.documentElement.clientWidth,
    overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
  }));
  expect(inspectorLayout.width).toBeLessThanOrEqual(inspectorLayout.viewport);
  expect(inspectorLayout.bottom).toBeLessThan(780);
  expect(inspectorLayout.overflow).toBe(false);
  await page.locator('[data-mihomo-connection-inspector-close]').click();
  await page.locator('tr [data-mihomo-connection-close="mobile-0"]').click();
  await expect(page.locator('#confirm-modal')).toBeVisible();
  expect(disconnects).toEqual([]);
  await page.locator('#confirm-modal-ok-btn').click();
  await expect.poll(() => disconnects).toEqual(['mobile-0']);
  ids = ids.slice(1);
  await expect(page.locator('#mihomo-clash-closed-count')).toHaveText('1');
  await page.locator('#mihomo-clash-connections-closed-tab').click();
  await expect(page.locator('[data-connection-id="mobile-0"]')).toHaveAttribute('data-connection-state', 'closed');
});


test('Mihomo connections keeps one WebSocket and closes it outside the subview', async ({ page }) => {
  await page.addInitScript(() => {
    window.__clashSockets = [];
    class ClashSocket {
      constructor(url) {
        this.url = url;
        this.readyState = 0;
        this.closed = false;
        this.isClash = String(url).includes('/ws/mihomo-clash/connections');
        if (this.isClash) window.__clashSockets.push(this);
        setTimeout(() => {
          this.readyState = 1;
          this.onopen?.({});
          this.onmessage?.({
            data: JSON.stringify({
              type: 'mihomo-clash-connections', schema_version: 1, sequence: 1,
              received_at_ms: Date.now(), state: 'live', payload: connectionsPayloadForBrowser(),
            }),
          });
        }, 0);
      }
      close() { this.closed = true; this.readyState = 3; }
    }
    function connectionsPayloadForBrowser() {
      return {
        schema_version: 1, download_total: 10, upload_total: 5, memory: 1024,
        total_connections: 1, truncated: false,
        connections: [{
          id: 'ws-one', metadata: { network: 'tcp', source_ip: '192.0.2.1', source_port: '1', source_name: 'TV', destination_ip: '198.51.100.1', destination_port: '443', host: 'ws.example' },
          upload: 5, download: 10, start: new Date().toISOString(), chains: ['AUTO'], provider_chains: [], rule: 'Match', rule_payload: '',
        }],
      };
    }
    window.WebSocket = ClashSocket;
  });
  const status = statusPayload();
  status.capabilities.connections_stream = true;
  const bootstrap = connectionsPayload([]);
  bootstrap.capabilities.connections_stream = true;
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: status }));
  await page.route('**/api/mihomo/clash/connections', (route) => route.fulfill({ json: bootstrap }));
  await page.route('**/api/ws-token', (route) => route.fulfill({ json: { ok: true, token: 'fixture-token', scope: 'mihomo-clash', ttl: 60 } }));

  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('#mihomo-clash-stream-state')).toHaveText('Live');
  await expect(page.locator('[data-connection-id="ws-one"]')).toBeVisible();
  expect(await page.evaluate(() => window.__clashSockets.filter((socket) => !socket.closed).length)).toBe(1);

  const snapshot = connectionsPayload(Array.from({ length: 100 }, (_, i) => `stream-${i}`));
  const push = (sequence, scrolling = false) => page.evaluate(({ payload, sequence, scrolling }) => {
    if (scrolling) document.dispatchEvent(new Event('scroll'));
    window.__clashSockets.find(socket => !socket.closed).onmessage({
      data: JSON.stringify({ type: 'mihomo-clash-connections', schema_version: 1, sequence,
        received_at_ms: Date.now(), state: 'live', payload }),
    });
    return document.querySelector('#mihomo-clash-connections-rows tr')?.dataset.connectionId;
  }, { payload: snapshot, sequence, scrolling });
  await page.setViewportSize({ width: 390, height: 844 });
  await push(2);
  const card = page.locator('[data-connection-id="stream-50"]');
  await card.scrollIntoViewIfNeeded();
  const original = await card.elementHandle();
  snapshot.connections[50].download = 1048576;
  snapshot.connections[51].metadata.host = 'updated.example';
  expect(await push(3, true)).toBe('stream-99');
  await expect(page.locator('#mihomo-clash-connections-rows tr').first()).toHaveAttribute('data-connection-id', 'stream-50');
  await expect(card.locator('.xk-mihomo-connection-download')).toContainText('1.00 МБ');
  await expect(page.locator('[data-connection-id="stream-51"]')).toContainText('updated.example');
  expect(await original.evaluate(row => row.isConnected)).toBe(true);

  await page.evaluate(() => {
    window.XKeen.ui.applyTheme('dark');
    document.documentElement.setAttribute('data-xk-liquid-glass', '');
  });
  await page.setViewportSize({ width: 390, height: 640 });
  await card.click();
  const inspector = page.locator('#mihomo-clash-connection-inspector');
  const body = inspector.locator('.xk-mihomo-connection-inspector-body');
  await expect(body).toHaveCSS('scroll-behavior', 'auto');
  await expect(inspector).toHaveCSS('overflow-y', 'hidden');
  await expect(inspector.locator('dl').first()).toHaveCSS('background-image', /linear-gradient/);
  await inspector.screenshot({ path: '.tmp/connection-glass.png' });
  const copy = await body.locator('.xk-mihomo-connection-copy').last().elementHandle();
  await body.hover();
  await page.mouse.wheel(0, 900);
  await expect.poll(() => body.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
  const position = await body.evaluate(el => el.scrollTop);
  snapshot.connections[50].download = 2097152;
  await push(4);
  await expect(inspector.locator('[data-summary-kind="traffic"]')).toContainText('2.00 МБ');
  expect(await copy.evaluate(el => el.isConnected)).toBe(true);
  expect(await body.evaluate(el => el.scrollTop)).toBe(position);
  await expect(inspector.locator('.xk-mihomo-connection-inspector-footer')).toBeInViewport();
  await inspector.locator('[data-mihomo-connection-inspector-close]').click();
  await card.click();
  expect(await body.evaluate(el => el.scrollTop)).toBe(0);
  await inspector.locator('[data-mihomo-connection-inspector-close]').click();
  await page.locator('#mihomo-clash-tab-control').click();
  expect(await page.evaluate(() => window.__clashSockets.every((socket) => socket.closed))).toBe(true);
  const countBeforeReentry = await page.evaluate(() => window.__clashSockets.length);
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('#mihomo-clash-stream-state')).toHaveText('Live');
  expect(await page.evaluate(() => ({
    count: window.__clashSockets.length,
    active: window.__clashSockets.filter((socket) => !socket.closed).length,
  }))).toEqual({ count: countBeforeReentry + 1, active: 1 });
});


test('Mihomo closed history ignores disappearance from a truncated snapshot and stays bounded', async ({ page }) => {
  await page.goto('/');
  const result = await page.evaluate(async () => {
    const mod = await import('/static/js/features/mihomo_clash/connections.js');
    const previous = Array.from({ length: 305 }, (_, index) => ({ id: `closed-${index}`, metadata: {} }));
    return {
      truncated: mod.reconcileMihomoClosedConnectionsForTest(previous.slice(0, 2), [], { authoritative: false }),
      bounded: mod.reconcileMihomoClosedConnectionsForTest(previous, [], { authoritative: true, closedAt: 1000 }),
    };
  });
  expect(result.truncated).toEqual([]);
  expect(result.bounded).toHaveLength(300);
  expect(result.bounded[0].id).toBe('closed-5');
  expect(result.bounded.at(-1).closed_at).toBe('1970-01-01T00:00:01.000Z');
});

test('Mihomo exact filters, bounded paging and confirmed batch close use the received IDs only', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  let ids = Array.from({ length: 130 }, (_, i) => `batch-${i}`);
  const batches = [];
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', route => route.fulfill({ json: groupsPayload() }));
  await page.route(/\/api\/mihomo\/clash\/connections(?:\/.*)?$/, async route => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON();
      batches.push(body.ids);
      await route.fulfill({ json: { ok: true, disconnected: body.ids.length - 1, missing: 1, failed: 0 } });
      return;
    }
    const payload = connectionsPayload(ids);
    payload.total_connections += 20;
    payload.truncated = true;
    await route.fulfill({ json: payload });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.evaluate(async () => {
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    mod.activateMihomoClashWorkspace({ reason: 'e2e' });
  });
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('#mihomo-clash-connections-result-count')).toContainText('получено 130 из 150');
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(100);
  await page.locator('#mihomo-clash-connections-more').click();
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(130);
  await page.locator('[data-connection-id="batch-0"] [data-filter-kind="source"]').click();
  await expect(page.locator('#mihomo-clash-connection-exact-filter')).toContainText('192.0.2.1');
  await expect(page.locator('#mihomo-clash-connections-filter')).not.toBeFocused();
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await page.locator('#mihomo-clash-connection-exact-filter').click();
  await page.locator('#mihomo-clash-connections-filter').fill('video.example');
  await page.locator('#mihomo-clash-disconnect-matched').click();
  await expect(page.locator('#confirm-modal')).toBeVisible();
  await expect(page.locator('#confirm-modal')).toContainText('129');
  ids = [...ids, 'arrived-after-confirmation'];
  await page.locator('#confirm-modal-ok-btn').click();
  await expect(page.locator('#mihomo-clash-matched-status')).toContainText('129 из 129');
  expect(batches.every(batch => batch.length <= 24)).toBe(true);
  expect(new Set(batches.flat()).size).toBe(129);
  expect(batches.flat()).not.toContain('arrived-after-confirmation');
});

test('Mihomo rule filter matches type and payload exactly', async ({ page }) => {
  await page.route('**/api/mihomo/clash/status', route => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', route => route.fulfill({ json: groupsPayload() }));
  await page.route(/\/api\/mihomo\/clash\/connections(?:\/.*)?$/, route => {
    const payload = connectionsPayload();
    payload.connections[1].rule_payload = 'example.net';
    return route.fulfill({ json: payload });
  });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.evaluate(async () => {
    const mod = await (await import('xk-module/engine.mihomo')).load('clash');
    mod.activateMihomoClashWorkspace({ reason: 'e2e' });
  });
  await page.locator('#mihomo-clash-tab-connections').click();
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(2);
  await page.evaluate(() => {
    document.getElementById('view-mihomo').dispatchEvent(new CustomEvent('xkeen:mihomo-clash-open-rule-connections', {
      bubbles: true, detail: { type: 'DOMAIN-SUFFIX', payload: 'example' },
    }));
  });
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveCount(1);
  await expect(page.locator('#mihomo-clash-connections-rows tr')).toHaveAttribute('data-connection-id', 'connection-one');
});
