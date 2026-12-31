import { test, expect, selectPanelView, settleAnimations } from './fixtures.mjs';
import { devices } from '@playwright/test';


function statusPayload() {
  return {
    ok: true, state: 'ready', schema_version: 1,
    core: { version: 'Mihomo Meta pr9-fixture' }, runtime: { mode: 'rule' },
    capabilities: {
      status: true, rules: true, providers: true,
      provider_update: true, provider_healthcheck: true,
      logs: true, logs_stream: true,
    },
  };
}


function rulesPayload() {
  return {
    ok: true, schema_version: 1, total_rules: 3, truncated: false,
    rules: [
      { index: 0, type: 'DomainSuffix', payload: 'example.test', target: 'AUTO', disabled: null, size: null },
      { index: 1, type: 'RuleSet', payload: 'fixture-rules', target: 'DIRECT', disabled: false, size: 12 },
      { index: 2, type: 'Match', payload: '', target: 'AUTO', disabled: null, size: null },
    ],
  };
}


function providersPayload() {
  return {
    ok: true, schema_version: 1, total_providers: 2, truncated: false,
    providers: [
      { name: 'proxy/fixture', kind: 'proxy', type: 'Proxy', vehicle_type: 'HTTP', updated_at: '2026-08-10T10:00:00Z', count: 2, alive: 1, failed: 1, behavior: '', format: '', healthcheck: true, subscription: { used: 1073741824, total: 107374182400, expires_at: 1780000000 } },
      { name: 'fixture-rules', kind: 'rule', type: 'Rule', vehicle_type: 'HTTP', updated_at: '2026-08-10T10:01:00Z', count: 12, alive: null, failed: null, behavior: 'domain', format: 'mrs', healthcheck: false },
    ],
  };
}


function providerContentPayload(url) {
  const request = new URL(url);
  const query = String(request.searchParams.get('q') || '').trim().toLowerCase();
  const offset = Math.max(0, Number(request.searchParams.get('offset')) || 0);
  const limit = Math.max(1, Number(request.searchParams.get('limit')) || 200);
  const allRules = [
    'example.test', '+.filtered.test', 'DOMAIN-SUFFIX,fixture.test',
    ...Array.from({ length: 397 }, (_, index) => `page-rule-${index + 4}.test`),
  ];
  const matched = query ? allRules.filter((rule) => rule.toLowerCase().includes(query)) : allRules;
  const rules = matched.slice(offset, offset + limit);
  return {
    ok: true, schema_version: 1,
    provider: { name: 'fixture-rules', type: 'http', behavior: 'domain', format: 'mrs' },
    rules, query, offset, limit, total_rules: allRules.length, matched_rules: matched.length,
    truncated: offset + rules.length < matched.length, cache: { hit: false, key: 'mtime' }, source: { size_bytes: 512, mtime_ns: 1 },
  };
}


function connectionsPayload() {
  return {
    ok: true, schema_version: 1, download_total: 0, upload_total: 0, memory: 1024,
    total_connections: 1, truncated: false,
    capabilities: { connections_snapshot: true, connections_stream: false, connection_disconnect: true },
    connections: [{
      id: 'cross-link', metadata: { network: 'tcp', source_ip: '192.0.2.1', source_port: '1', source_name: 'Laptop', destination_ip: '198.51.100.1', destination_port: '443', host: 'example.test' },
      upload: 0, download: 0, start: new Date().toISOString(), chains: ['AUTO'], provider_chains: [],
      rule: 'DomainSuffix', rule_payload: 'example.test',
    }],
  };
}

test('rule usage uses one snapshot, marks ambiguous rules and links to matching connections', async ({ page }) => {
  await mockPr9(page);
  let snapshots = 0;
  await page.route('**/api/mihomo/clash/rules', route => route.fulfill({ json: {
    ...rulesPayload(), rules: [
      ...rulesPayload().rules,
      { index: 3, type: 'DOMAIN-SUFFIX', payload: 'example.test', target: 'DIRECT' },
    ], total_rules: 4,
  } }));
  await page.route('**/api/mihomo/clash/connections', route => {
    snapshots++;
    const base = connectionsPayload().connections[0];
    return route.fulfill({ json: {
      ...connectionsPayload(), total_connections: 4, truncated: true,
      connections: [
        { ...base, download: 2048, upload: 1024, chains: ['AUTO', 'Poland'] },
        { ...base, id: 'other', download: 1024, metadata: { ...base.metadata, host: 'video.example.test' } },
      ],
    } });
  });
  await page.setViewportSize({ width: 390, height: 760 });
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-rules').click();
  await expect(page.locator('[data-mihomo-rule-usage]')).toHaveCount(4);
  expect(snapshots).toBe(0);
  await page.locator('[data-mihomo-rule-usage="0"]').click();
  const usage = page.locator('.xk-mihomo-rule-usage');
  await expect(usage).toContainText('example.test');
  await expect(usage).toContainText('video.example.test');
  await expect(usage).toContainText('AUTO → Poland');
  await expect(usage).toContainText('Снимок неполный');
  await expect(usage).toContainText('Данные объединены');
  await page.locator('[data-mihomo-rule-usage="3"]').click();
  await expect(usage).toContainText('example.test');
  expect(snapshots).toBe(1);
  await usage.getByRole('button', { name: 'Открыть соединения' }).click();
  await expect(page.locator('#mihomo-clash-tab-connections')).toHaveAttribute('aria-selected', 'true');
});


async function mockPr9(page) {
  const actions = [];
  let groupRequests = 0;
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/proxy-groups', (route) => {
    groupRequests += 1;
    return route.fulfill({ json: { ok: true, schema_version: 1, groups: [], providers: [] } });
  });
  await page.route('**/api/mihomo/clash/rules', (route) => route.fulfill({ json: rulesPayload() }));
  await page.route(/\/api\/mihomo\/clash\/providers(?:\/.*)?(?:\?.*)?$/, (route) => {
    if (new URL(route.request().url()).pathname.endsWith('/content')) {
      return route.fulfill({ json: providerContentPayload(route.request().url()) });
    }
    if (route.request().method() === 'POST') {
      actions.push(decodeURIComponent(new URL(route.request().url()).pathname));
      return route.fulfill({ json: { ok: true, schema_version: 1 } });
    }
    return route.fulfill({ json: providersPayload() });
  });
  await page.route('**/api/mihomo/clash/connections', (route) => route.fulfill({ json: connectionsPayload() }));
  await page.route('**/api/ws-token', (route) => {
    const scope = route.request().postDataJSON()?.scope || 'mihomo-clash';
    return route.fulfill({ json: { ok: true, token: 'pr9-token', scope } });
  });
  return { actions, groupRequests: () => groupRequests };
}


test('rules search, connection cross-link and provider actions stay explicit', async ({ page }) => {
  const runtime = await mockPr9(page);
  const { actions } = runtime;
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-rules').click();

  await expect(page.locator('#mihomo-clash-rules-rows tr')).toHaveCount(3);
  await expect(page.locator('#mihomo-clash-providers-list .xk-mihomo-provider')).toHaveCount(2);
  await expect(page.locator('[data-provider-key="proxy:proxy/fixture"]')).toContainText('1.0 ГБ из 100 ГБ');
  await expect(page.locator('[data-provider-key="proxy:proxy/fixture"]')).toContainText('Срок истёк');
  await expect(page.locator('[data-provider-key="proxy:proxy/fixture"]')).toContainText('Обновлено');
  await expect(page.locator('#mihomo-clash-providers-update-http')).toBeVisible();
  const layout = await page.evaluate(() => {
    const ruleHead = document.querySelector('.xk-mihomo-rules-section .xk-mihomo-rules-section-head').getBoundingClientRect();
    const providerHead = document.querySelector('.xk-mihomo-providers-section .xk-mihomo-rules-section-head').getBoundingClientRect();
    const rules = document.querySelector('#mihomo-clash-rules').getBoundingClientRect();
    const ruleSection = document.querySelector('.xk-mihomo-rules-section').getBoundingClientRect();
    const providerSection = document.querySelector('.xk-mihomo-providers-section').getBoundingClientRect();
    const providerList = document.querySelector('#mihomo-clash-providers-list');
    const tableWrap = document.querySelector('.xk-mihomo-rules-table-wrap');
    return {
      headerBottomDelta: Math.abs(ruleHead.bottom - providerHead.bottom),
      workspaceHeight: rules.height,
      viewportHeight: window.innerHeight,
      sectionHeightDelta: Math.abs(ruleSection.height - providerSection.height),
      providerListOverflow: getComputedStyle(providerList).overflowY,
      tableMaxHeight: getComputedStyle(tableWrap).maxHeight,
    };
  });
  expect(layout.headerBottomDelta).toBeLessThanOrEqual(1);
  expect(layout.workspaceHeight).toBeCloseTo(Math.max(420, layout.viewportHeight - 230), 0);
  expect(layout.sectionHeightDelta).toBeLessThanOrEqual(1);
  expect(layout.providerListOverflow).toBe('auto');
  expect(layout.tableMaxHeight).toBe('none');
  await page.locator('#mihomo-clash-rules-filter').fill('fixture-rules');
  await expect(page.locator('#mihomo-clash-rules-rows tr')).toHaveCount(1);
  await page.locator('#mihomo-clash-provider-kind').selectOption('rule');
  await expect(page.locator('#mihomo-clash-providers-list .xk-mihomo-provider')).toHaveCount(1);
  await page.locator('#mihomo-clash-provider-kind').selectOption('all');

  await page.locator('[data-provider-key="rule:fixture-rules"] [data-mihomo-provider-inspect]').click();
  await expect(page.locator('#mihomo-clash-provider-inspector')).toBeVisible();
  await expect(page.locator('#mihomo-clash-provider-inspector-meta')).toContainText('MRS');
  await expect(page.locator('#mihomo-clash-provider-rules li')).toHaveCount(200);
  const inspectorLayout = await page.locator('#mihomo-clash-provider-rules').evaluate((list) => ({
    columns: getComputedStyle(list).gridTemplateColumns.split(' ').length,
    display: getComputedStyle(list).display,
  }));
  expect(inspectorLayout.display).toBe('grid');
  expect(inspectorLayout.columns).toBeGreaterThanOrEqual(2);
  const inspectorHeight = await page.locator('#mihomo-clash-provider-inspector').evaluate((element) => element.getBoundingClientRect().height);
  // Вторую страницу держим до явного разрешения: проверки ниже описывают состояние
  // «страница ещё грузится», и таймер здесь давал гонку — под нагрузкой полного
  // прогона ответ успевал прийти раньше, чем проверялось старое содержимое списка.
  let releaseSecondPage = () => {};
  const secondPageGate = new Promise((resolve) => { releaseSecondPage = resolve; });
  await page.route(/\/api\/mihomo\/clash\/providers\/rule\/fixture-rules\/content(?:\?.*)?$/, async (route) => {
    const request = new URL(route.request().url());
    if (request.searchParams.get('offset') === '200') await secondPageGate;
    return route.fulfill({ json: providerContentPayload(route.request().url()) });
  });
  await page.locator('#mihomo-clash-provider-next').click();
  await expect(page.locator('#mihomo-clash-provider-inspector')).toHaveAttribute('aria-busy', 'true');
  await expect(page.locator('#mihomo-clash-provider-rules li')).toHaveCount(200);
  await expect(page.locator('#mihomo-clash-provider-rules li').first()).toContainText('example.test');
  await expect.poll(() => page.locator('#mihomo-clash-provider-inspector').evaluate((element) => element.getBoundingClientRect().height)).toBeCloseTo(inspectorHeight, 0);
  releaseSecondPage();
  await expect(page.locator('#mihomo-clash-provider-rules li').first()).toContainText('page-rule-201.test');
  await expect(page.locator('#mihomo-clash-provider-inspector')).toHaveAttribute('aria-busy', 'false');
  await expect.poll(() => page.locator('#mihomo-clash-provider-inspector').evaluate((element) => element.getBoundingClientRect().height)).toBeCloseTo(inspectorHeight, 0);
  await page.locator('#mihomo-clash-provider-filter').fill('filtered');
  await expect(page.locator('#mihomo-clash-provider-rules li')).toHaveCount(1);
  await expect(page.locator('#mihomo-clash-provider-rules')).toContainText('+.filtered.test');

  await page.locator('[data-provider-key="proxy:proxy/fixture"] [data-mihomo-provider-healthcheck]').click();
  await page.locator('#confirm-modal-ok-btn').click();
  await expect.poll(() => actions.length).toBe(1);
  await page.locator('[data-provider-key="rule:fixture-rules"] [data-mihomo-provider-update]').click();
  await page.locator('#confirm-modal-ok-btn').click();
  await expect.poll(() => actions.length).toBe(2);
  expect(actions).toEqual([
    '/api/mihomo/clash/providers/proxy/proxy/fixture/healthcheck',
    '/api/mihomo/clash/providers/rule/fixture-rules/update',
  ]);

  await page.locator('#mihomo-clash-tab-control').click();
  await expect.poll(runtime.groupRequests).toBeGreaterThan(0);

  await page.locator('#mihomo-clash-tab-connections').click();
  await page.locator('[data-connection-id="cross-link"]').click();
  await page.locator('#mihomo-clash-connection-rule-link').click();
  await expect(page.locator('#mihomo-clash-panel-rules')).toBeVisible();
  await expect(page.locator('#mihomo-clash-rules-filter')).toHaveValue('DomainSuffix example.test');
  await expect(page.locator('#mihomo-clash-rules-rows tr')).toHaveCount(1);
});


test('desktop inspectors resize their tables continuously when opened and closed', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockPr9(page);
  await page.goto('/');
  await selectPanelView(page, 'mihomo');

  const cases = [
    ['connections', '#mihomo-clash-connections-table-wrap', 'width', 'grid-template-columns', '[data-connection-id="cross-link"]', 'connection'],
    ['rules', '.xk-mihomo-rules-layout', 'height', 'grid-template-rows', '[data-provider-key="rule:fixture-rules"] [data-mihomo-provider-inspect]', 'provider'],
  ];
  for (const [view, panel, axis, property, trigger, inspectorKind] of cases) {
    await page.locator(`#mihomo-clash-tab-${view}`).click();
    const workspace = page.locator(`#mihomo-clash-${view}`);
    const inspector = page.locator(`#mihomo-clash-${inspectorKind}-inspector`);
    const measure = async (button) => {
      await expect(workspace.locator(button)).toBeVisible();
      return workspace.evaluate((element, { panel, axis, property, button }) => {
        const table = element.querySelector(panel);
        const size = () => table.getBoundingClientRect()[axis];
        const start = size();
        element.querySelector(button).click();
        const transition = element.getAnimations().find(item => item.transitionProperty === property);
        transition.pause();
        transition.currentTime = transition.effect.getTiming().duration / 4;
        const during = size();
        transition.finish();
        return { start, during, end: size() };
      }, { panel, axis, property, button });
    };

    const opening = await measure(trigger);
    expect(opening.during).toBeLessThan(opening.start);
    expect(opening.during).toBeGreaterThan(opening.end);
    await settleAnimations(workspace);
    await expect(inspector).toBeVisible();

    const closing = await measure(`[data-mihomo-${inspectorKind}-inspector-close]`);
    expect(closing.during).toBeGreaterThan(closing.start);
    expect(closing.during).toBeLessThan(closing.end);
    await expect(inspector).toBeHidden();
  }
});


test('HTTP provider batch confirms count, limits concurrency, reports progress and result', async ({ page }) => {
  const providers = Array.from({ length: 8 }, (_, index) => ({
    name: `http-${index + 1}`, kind: 'proxy', type: 'Proxy', vehicle_type: 'HTTP',
    updated_at: '2026-08-10T10:00:00Z', count: 1, alive: 1, failed: 0,
    behavior: '', format: '', healthcheck: false, subscription: null,
  }));
  let activeUpdates = 0;
  let maxActiveUpdates = 0;
  const updated = [];
  await page.route('**/api/mihomo/clash/status', (route) => route.fulfill({ json: statusPayload() }));
  await page.route('**/api/mihomo/clash/rules', (route) => route.fulfill({ json: rulesPayload() }));
  await page.route(/\/api\/mihomo\/clash\/providers(?:\/.*)?(?:\?.*)?$/, async (route) => {
    const request = route.request();
    if (request.method() !== 'POST') {
      return route.fulfill({ json: { ok: true, schema_version: 1, total_providers: providers.length, truncated: false, providers } });
    }
    const path = decodeURIComponent(new URL(request.url()).pathname);
    activeUpdates += 1;
    maxActiveUpdates = Math.max(maxActiveUpdates, activeUpdates);
    await new Promise((resolve) => setTimeout(resolve, 120));
    activeUpdates -= 1;
    updated.push(path);
    if (path.includes('/http-6/')) return route.fulfill({ status: 502, json: { ok: false, error: 'fixture failure' } });
    return route.fulfill({ json: { ok: true, schema_version: 1 } });
  });

  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-rules').click();
  await expect(page.locator('#mihomo-clash-providers-update-http')).toContainText('Обновить HTTP (8)');
  await expect.poll(() => page.locator('#mihomo-clash-providers-list').evaluate((list) => (
    list.scrollHeight > list.clientHeight && getComputedStyle(list).overflowY === 'auto'
  ))).toBe(true);
  await page.locator('#mihomo-clash-providers-update-http').click();
  await expect(page.locator('#confirm-modal-title')).toContainText('8');
  await expect(page.locator('#confirm-modal-message')).toContainText('8 HTTP providers');
  await page.locator('#confirm-modal-ok-btn').click();
  await expect(page.locator('#mihomo-clash-rules-notice')).toContainText(/Обновление HTTP providers: [1-7]\/8/);
  await expect(page.locator('#mihomo-clash-rules-notice')).toContainText('обновлено 7, с ошибкой 1');
  expect(updated).toHaveLength(8);
  expect(maxActiveUpdates).toBeLessThanOrEqual(2);
});


test('structured logs use a full workspace tab, one on-demand socket, ring buffer and lifecycle', async ({ page }) => {
  await page.addInitScript(() => {
    window.__pr9LogSockets = [];
    class LogSocket {
      constructor(url) {
        this.url = url; this.closed = false;
        if (String(url).includes('/ws/mihomo-clash/logs')) window.__pr9LogSockets.push(this);
        setTimeout(() => { this.onopen?.({}); }, 0);
      }
      close() { this.closed = true; }
      emit(payload) { this.onmessage?.({ data: JSON.stringify(payload) }); }
    }
    window.WebSocket = LogSocket;
  });
  await mockPr9(page);
  await page.goto('/');
  await selectPanelView(page, 'mihomo');
  await page.locator('#mihomo-clash-tab-logs').click();
  await expect(page.locator('#mihomo-clash-panel-logs')).toBeVisible();
  await expect(page.locator('#mihomo-clash-panel-rules')).toBeHidden();
  await page.locator('#mihomo-clash-logs-play').click();
  const workspaceGeometry = await page.evaluate(() => {
    const panel = document.querySelector('#mihomo-clash-panel-logs').getBoundingClientRect();
    const workspace = document.querySelector('#mihomo-clash-logs').getBoundingClientRect();
    return {
      position: getComputedStyle(document.querySelector('#mihomo-clash-logs')).position,
      insidePanel: workspace.left >= panel.left && workspace.right <= panel.right + 1,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
  expect(workspaceGeometry.position).not.toBe('fixed');
  expect(workspaceGeometry.insidePanel).toBe(true);
  expect(workspaceGeometry.overflow).toBeLessThanOrEqual(1);
  await expect.poll(() => page.evaluate(() => window.__pr9LogSockets.length)).toBe(1);

  await page.evaluate(() => {
    const socket = window.__pr9LogSockets[0];
    for (let index = 0; index < 505; index += 1) {
      socket.emit({
        type: 'mihomo-clash-logs', schema_version: 1, state: 'live', sequence: index + 1,
        payload: { sequence: index + 1, time: `t-${index}`, level: index % 2 ? 'info' : 'warning', message: `[TCP] 192.0.2.10:5000 --> fixture-${index}.test:443 using Telegram[PL [PL] reality-Umar-Xkeen-UI]`, fields: { network: 'tcp' }, devices: [{ ip: '192.0.2.10', name: 'Ноутбук' }] },
      });
    }
  });
  await expect(page.locator('#mihomo-log-stats')).toContainText('500');
  expect(await page.locator('#mihomo-clash-logs-list .tr').count()).toBeLessThan(100);
  await expect(page.locator('#mihomo-clash-logs-list')).not.toContainText('fixture-0');
  await expect(page.locator('#mihomo-clash-logs-list')).toContainText('fixture-504');
  await expect(page.locator('#mihomo-clash-logs-list .tr').first()).toContainText('fixture-504');
  await page.locator('#mihomo-clash-logs-order').click();
  await page.locator('#mihomo-clash-logs-list').evaluate(el=>{el.scrollTop=0;el.dispatchEvent(new Event('scroll'));});
  await expect(page.locator('#mihomo-clash-logs-list .tr').first()).toContainText('fixture-5');
  await page.locator('#mihomo-clash-logs-order').click();
  await expect(page.locator('#mihomo-clash-logs-list .tr').first()).toContainText('fixture-504');
  await expect(page.locator('#mihomo-clash-logs-list .tr').first().locator('.device')).toContainText('Ноутбук');
  await expect(page.locator('#mihomo-clash-logs-list .tr').first().locator('.flag')).toHaveAttribute('data-country', 'PL');
  await expect(page.locator('#mihomo-clash-logs-list .tr').first()).toContainText('Telegram');
  const logLayout = await page.locator('#mihomo-clash-logs').evaluate((workspace) => {
    const list = workspace.querySelector('#mihomo-clash-logs-list');
    const row = list.shadowRoot.querySelector('.tr');
    const card = row;
    const time = row?.querySelector('.time');
    return {
      workspaceHeight: workspace.getBoundingClientRect().height,
      viewportHeight: window.innerHeight,
      overflowY: getComputedStyle(list).overflowY,
      scrollable: list.scrollHeight > list.clientHeight,
      followsEdge: list.scrollTop <= 1,
      rowWidth: row?.getBoundingClientRect().width || 0,
      cardWidth: card?.getBoundingClientRect().width || 0,
      timeInsideCard: !!(card && time && card.contains(time)),
    };
  });
  expect(logLayout.workspaceHeight).toBeGreaterThan(420);
  expect(logLayout.overflowY).toBe('auto');
  expect(logLayout.scrollable).toBe(true);
  expect(logLayout.followsEdge).toBe(true);
  expect(logLayout.cardWidth).toBeCloseTo(logLayout.rowWidth, 0);
  expect(logLayout.timeInsideCard).toBe(true);
  await expect.poll(() => page.locator('#mihomo-clash-logs-list').evaluate((list) => list.scrollTop)).toBe(0);

  await page.locator('#mihomo-clash-logs-list').evaluate((list) => { list.scrollTop = 0; });
  await page.evaluate(() => window.__pr9LogSockets[0].emit({
    type: 'mihomo-clash-logs', schema_version: 1, state: 'live', sequence: 506,
    payload: { sequence: 506, time: 'after-scroll', level: 'info', message: 'keep-position', fields: {} },
  }));
  await expect(page.locator('#mihomo-clash-logs-list')).toContainText('keep-position');
  await expect.poll(() => page.locator('#mihomo-clash-logs-list').evaluate((list) => list.scrollTop)).toBe(0);

  await page.locator('#mihomo-clash-logs-pause').click();
  await expect(page.locator('#mihomo-clash-logs-pause')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#mihomo-clash-logs-pause')).toHaveClass(/is-paused/);
  await expect.poll(() => page.locator('#mihomo-clash-logs-pause').evaluate((button) => ({
    background: getComputedStyle(button).backgroundColor,
    shadow: getComputedStyle(button).boxShadow,
  }))).toMatchObject({
    background: /rgba?\(/,
    shadow: /.+/,
  });
  await page.evaluate(() => window.__pr9LogSockets[0].emit({
    type: 'mihomo-clash-logs', schema_version: 1, state: 'live', sequence: 507,
    payload: { sequence: 507, time: 'paused', level: 'error', message: 'while-paused', fields: {} },
  }));
  await expect(page.locator('#mihomo-clash-logs-list')).not.toContainText('while-paused');
  await page.locator('#mihomo-clash-logs-pause').click();
  await expect(page.locator('#mihomo-clash-logs-pause')).toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('#mihomo-clash-logs-pause')).not.toHaveClass(/is-paused/);
  await expect(page.locator('#mihomo-clash-logs-list')).toContainText('while-paused');

  await page.locator('#mihomo-clash-tab-control').click();
  expect(await page.evaluate(() => window.__pr9LogSockets.every((socket) => socket.closed))).toBe(true);
  await expect(page.locator('#mihomo-clash-panel-logs')).toBeHidden();
});


test.describe('mobile rules', () => {
  test.use({ userAgent: devices['Pixel 7'].userAgent, isMobile: true, hasTouch: true, deviceScaleFactor: 1.5, viewport: { width: 393, height: 700 } });

  test('cards stay readable, wrap long conditions and preserve search across views', async ({ page }) => {
    await mockPr9(page);
    await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
    const rules = [
      { type: 'RuleSet', payload: 'adlist@domain', target: 'REJECT', size: 238580 },
      { type: 'RuleSet', payload: 'quic@inline', target: 'REJECT', size: 1 },
      { type: 'OR', payload: '((DomainSuffix,gql.twitch.tv),(DomainSuffix,usher.ttvnw.net),(DomainSuffix,very-long-domain-without-spaces.example.test))', target: 'Заблокированные сервисы с длинным названием' },
      { type: 'RuleSet', payload: 'category-ai@domain', target: 'AI', size: 219 },
      { type: 'RuleSet', payload: 'steam@domain', target: 'Steam', size: 61, disabled: true, hitCount: 3, missCount: 1 },
      { type: 'RuleSet', payload: 'spotify@domain', target: 'Spotify', size: 28 },
      { type: 'Match', payload: '', target: 'DIRECT' },
    ].map((rule, index) => ({ ...rule, index }));
    await page.route('**/api/mihomo/clash/rules', r => r.fulfill({ json: { ok: true, schema_version: 1, rules, total_rules: rules.length } }));
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await page.locator('#mihomo-clash-tab-rules').click();
    const rows = page.locator('#mihomo-clash-rules-rows tr');
    await expect(rows).toHaveCount(7);
    await expect(page.locator('.xk-mihomo-providers-section')).toBeHidden();
    await expect(rows.first()).toHaveCSS('background-image', /linear-gradient/);
    await expect(page.locator('.xk-mihomo-rules-view-switch')).toHaveCSS('background-image', /linear-gradient/);
    await expect(rows.nth(4)).toContainText('Временно отключено');
    await expect(rows.nth(4)).toContainText('hits: 3 · misses: 1');
    for (const theme of ['light', 'dark']) {
      await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
      for (const width of [320, 360, 393, 430, 900]) {
        await page.setViewportSize({ width, height: width > 720 ? 360 : 700 });
        const layout = await rows.evaluateAll(rows => {
          const header = document.querySelector('.panel-header-shell').getBoundingClientRect();
          const cards = rows.map(row => {
            const card = row.getBoundingClientRect(), payload = row.children[2].getBoundingClientRect(), route = row.children[3].getBoundingClientRect();
            return { height: card.height, right: card.right, edgeGap: Math.max(Math.abs(card.left - header.left), Math.abs(card.right - header.right)), payloadRight: payload.right, routeBottom: route.bottom, bottom: card.bottom, font: parseFloat(getComputedStyle(row.children[2].querySelector('strong')).fontSize) };
          });
          return { overflow: document.documentElement.scrollWidth > innerWidth, cards };
        });
        expect(layout.overflow).toBe(false);
        expect(layout.cards[0].height).toBeGreaterThanOrEqual(70);
        expect(layout.cards[0].height).toBeLessThanOrEqual(85);
        for (const card of layout.cards) {
          expect(card.edgeGap).toBeLessThanOrEqual(1);
          expect(card.payloadRight).toBeLessThanOrEqual(card.right);
          expect(card.routeBottom).toBeLessThanOrEqual(card.bottom);
          expect(card.font).toBeGreaterThanOrEqual(14);
        }
      }
      const header = await page.evaluate(() => ({
        firstCardTop: document.querySelector('#mihomo-clash-rules-rows tr').getBoundingClientRect().top,
        active: getComputedStyle(document.querySelector('[data-mihomo-rules-view="rules"]')).backgroundColor,
        inactive: getComputedStyle(document.querySelector('[data-mihomo-rules-view="providers"]')).backgroundColor,
      }));
      expect(header.firstCardTop).toBeLessThan(210);
      expect(header.active).not.toBe(header.inactive);
      await page.setViewportSize({ width: 393, height: 700 });
      await page.evaluate(() => { document.getElementById('view-mihomo').scrollTop = 0; window.scrollTo(0, 0); });
      await page.screenshot({ path: `.tmp/mobile-rules-${theme}.png` });
    }
    const search = page.locator('#mihomo-clash-rules-filter');
    await search.fill('category-ai');
    await expect(rows).toHaveCount(1);
    await expect(page.locator('#mihomo-clash-rules-mobile-count')).toHaveText('1/7');
    await page.locator('[data-mihomo-rules-view="providers"]').click();
    await expect(search).toHaveValue('');
    await search.fill('proxy/fixture');
    await expect(page.locator('#mihomo-clash-providers-list article')).toHaveCount(1);
    await page.locator('[data-mihomo-rules-view="rules"]').click();
    await expect(search).toHaveValue('category-ai');
    await page.locator('#mihomo-clash-rules-clear').click();
    await expect(rows).toHaveCount(7);
    await search.fill('no-such-rule');
    await expect(page.locator('#mihomo-clash-rules-empty')).toBeVisible();
    await page.locator('[data-mihomo-rules-view="providers"]').click();
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(page.locator('.xk-mihomo-rules-views')).toBeHidden();
    await expect(page.locator('.xk-mihomo-rules-section')).toBeVisible();
    await expect(page.locator('#mihomo-clash-providers-list article')).toHaveCount(2);
    await expect(search).toHaveValue('no-such-rule');
  });

  test('provider inspection, update confirmation and connection cross-link work on a phone', async ({ page }) => {
    const { actions } = await mockPr9(page);
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await page.locator('#mihomo-clash-tab-rules').click();
    await page.locator('[data-mihomo-rules-view="providers"]').click();
    const provider = page.locator('[data-provider-key="rule:fixture-rules"]');
    await provider.click();
    const inspector = page.locator('#mihomo-clash-provider-inspector');
    await expect(inspector).toBeVisible();
    await expect(page.locator('#mihomo-clash-provider-rules li')).toHaveCount(200);
    const bounds = await inspector.boundingBox();
    const nav = await page.locator('.xk-mihomo-workspace-tabs').boundingBox();
    expect(bounds.x).toBeGreaterThanOrEqual(0);
    expect(bounds.x + bounds.width).toBeLessThanOrEqual(393);
    expect(bounds.y + bounds.height).toBeLessThanOrEqual(nav.y);
    await page.locator('#mihomo-clash-provider-filter').fill('filtered');
    await expect(page.locator('#mihomo-clash-provider-rules li')).toHaveCount(1);
    await page.keyboard.press('Escape');
    await expect(inspector).toBeHidden();
    await expect(provider).toBeFocused();
    await provider.locator('[data-mihomo-provider-update]').click();
    await expect(page.locator('#confirm-modal')).toBeVisible();
    expect(actions).toHaveLength(0);
    await page.locator('#confirm-modal-ok-btn').click();
    await expect.poll(() => actions.length).toBe(1);
    await page.locator('#mihomo-clash-tab-connections').click();
    await page.locator('[data-connection-id="cross-link"]').click();
    await page.locator('#mihomo-clash-connection-rule-link').click();
    await expect(page.locator('[data-mihomo-rules-view="rules"]')).toHaveAttribute('aria-pressed', 'true');
    await expect(page.locator('#mihomo-clash-rules-filter')).toHaveValue('DomainSuffix example.test');
    await expect(page.locator('#mihomo-clash-rules-rows tr')).toHaveCount(1);
  });

  test('rule preview eyes open matching providers in a compact searchable mobile window', async ({ page }) => {
    await mockPr9(page);
    const providerNames = ['fixture-rules', 'fixture-ipcidr'];
    await page.route('**/api/mihomo/clash/providers', route => route.fulfill({ json: {
      ...providersPayload(), total_providers: 3,
      providers: [...providersPayload().providers, { ...providersPayload().providers[1], name: providerNames[1] }],
    } }));
    await page.route('**/api/mihomo/clash/rules', route => route.fulfill({ json: {
      ok: true, total_rules: 3, rules: [
        { index: 0, type: 'RuleSet', payload: 'fixture-rules', target: 'DIRECT' },
        { index: 1, type: 'OR', payload: '((RuleSet,fixture-rules) || (RuleSet,fixture-ipcidr))', target: 'AUTO' },
        { index: 2, type: 'Domain', payload: 'fixture-rules', target: 'DIRECT' },
      ],
    } }));
    await page.route('**/api/mihomo/clash/providers/rule/*/content?**', route => {
      const payload = providerContentPayload(route.request().url());
      payload.provider.name = decodeURIComponent(new URL(route.request().url()).pathname.split('/').at(-2));
      return route.fulfill({ json: payload });
    });
    await page.goto('/');
    await selectPanelView(page, 'mihomo');
    await page.locator('#mihomo-clash-tab-rules').tap();
    const rows = page.locator('#mihomo-clash-rules-rows tr');
    const preview = rows.first().locator('[data-mihomo-rule-provider]');
    await expect(preview).toBeVisible();
    await expect(rows.nth(1).locator('[data-mihomo-rule-provider]')).toHaveCount(2);
    await expect(rows.nth(2).locator('[data-mihomo-rule-provider]')).toHaveCount(0);
    const inspector = page.locator('#mihomo-clash-provider-inspector');
    for (const theme of ['light', 'dark']) {
      await page.evaluate(theme => document.documentElement.dataset.theme = theme, theme);
      for (const size of [{ width: 320, height: 580 }, { width: 393, height: 700 }, { width: 900, height: 360 }]) {
        await page.setViewportSize(size);
        expect((await preview.boundingBox()).height).toBe(28);
        expect((await preview.boundingBox()).width).toBe(28);
        await preview.tap();
        await expect(inspector).toBeVisible();
        await expect(page.locator('#mihomo-clash-provider-rules li')).toHaveCount(200);
        await settleAnimations(inspector);
        const layout = await inspector.evaluate(el => {
          const box = el.getBoundingClientRect(), close = el.querySelector('[data-mihomo-provider-inspector-close]').getBoundingClientRect(), icon = el.querySelector('[data-mihomo-provider-inspector-close] svg').getBoundingClientRect();
          const list = el.querySelector('.xk-mihomo-provider-rules');
          return { ...box.toJSON(),
            navTop: document.querySelector('.xk-mihomo-workspace-tabs').getBoundingClientRect().top,
            columns: getComputedStyle(list).gridTemplateColumns.split(' ').length, scrollable: list.scrollHeight > list.clientHeight,
            overflow: el.scrollWidth > el.clientWidth, close: close.toJSON(), border: getComputedStyle(el.querySelector('[data-mihomo-provider-inspector-close]')).borderTopWidth,
            dx: (close.left + close.right - icon.left - icon.right) / 2, dy: (close.top + close.bottom - icon.top - icon.bottom) / 2 };
        });
        expect(layout.top).toBeCloseTo(6, 0);
        expect(layout.bottom).toBeLessThanOrEqual(layout.navTop);
        expect(layout.columns).toBe(1);
        expect(layout.scrollable).toBe(true);
        expect(layout.overflow).toBe(false);
        expect(layout.close.width).toBe(32);
        expect(layout.close.height).toBe(32);
        expect(layout.border).toBe('1px');
        expect(Math.abs(layout.dx)).toBeLessThan(1);
        expect(Math.abs(layout.dy)).toBeLessThan(1);
        if (size.width === 393) await page.screenshot({ path: `.tmp/mobile-rule-preview-${theme}.png` });
        await inspector.locator('[data-mihomo-provider-inspector-close]').tap();
        await expect(inspector).toBeHidden();
        await expect(preview).toBeFocused();
      }
    }
    await page.setViewportSize({ width: 393, height: 700 });
    await rows.nth(1).getByRole('button', { name: 'Просмотреть содержимое rule-provider fixture-ipcidr', exact: true }).tap();
    await expect(page.locator('#mihomo-clash-provider-inspector-title')).toHaveText('fixture-ipcidr');
    await page.locator('#mihomo-clash-provider-next').tap();
    await expect(page.locator('#mihomo-clash-provider-rules li').first()).toContainText('page-rule-201.test');
    await page.locator('#mihomo-clash-provider-filter').fill('filtered');
    await expect(page.locator('#mihomo-clash-provider-rules li')).toHaveCount(1);
    await page.keyboard.press('Escape');
    await expect(inspector).toBeHidden();
    await page.route('**/api/mihomo/clash/providers/rule/*/content?**', route => route.fulfill({
      status: 409, json: { error: 'Эта сборка Mihomo не поддерживает команду декодирования MRS.', code: 'mrs_converter_unsupported' },
    }));
    await preview.tap();
    await expect(page.locator('#mihomo-clash-provider-rules-empty')).toContainText('не поддерживает команду');
    await expect(page.locator('#mihomo-clash-provider-inspector-meta')).toHaveText('Содержимое недоступно');
    await page.keyboard.press('Escape');
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(preview).toBeHidden();
    await expect(page.locator('[data-provider-key="rule:fixture-rules"] [data-mihomo-provider-inspect]')).toBeVisible();
  });
});
