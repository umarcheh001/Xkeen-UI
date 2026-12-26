import { test, expect } from './fixtures.mjs';

async function preparePanelBuildRefresh(page) {
  let visits = 0;
  await page.addInitScript(() => {
    if (!sessionStorage.getItem('animation-build-seeded')) {
      sessionStorage.setItem('animation-build-seeded', '1');
      localStorage.setItem('xkeen-ui-build-stamp', 'old-animation-build');
      localStorage.setItem('xkeen-ui-static-seen-v1', JSON.stringify(['/static/animation-build-probe.js']));
    }
    const clear = window.clearTimeout;
    window.clearTimeout = function (timer) {
      if (window.__xkPanelStartupFailOpen && timer === window.__xkPanelStartupFailOpen) window.__startupReady = true;
      return clear.call(window, timer);
    };
  });
  await page.route('**/', async route => {
    if (!route.request().isNavigationRequest()) return route.fallback();
    visits += 1;
    const response = await route.fetch();
    const html = (await response.text()).replace('<head>', '<head><script src="/static/js/ui/build_refresh.js?animation-test=1" data-build-stamp="new-animation-build" data-static-base="/static/"></script>');
    await route.fulfill({ response, body: html });
  });
  return () => visits;
}

test('a panel update stays under one loader until the cache refresh reloads the page', async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 850 });
  const visits = await preparePanelBuildRefresh(page);
  let release;
  let reached;
  const blocked = new Promise(resolve => { reached = resolve; });
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/static/animation-build-probe.js', async route => {
    reached();
    await pending;
    await route.fulfill({ contentType: 'text/javascript', body: '// refreshed' });
  });
  await page.goto('/');
  await blocked;
  await page.waitForFunction(() => window.__startupReady);
  // Allow the normal startup fade to finish while cache revalidation is still held.
  await page.waitForTimeout(700);
  try {
    await expect(page.locator('body')).toHaveClass(/xk-panel-startup/);
    await expect(page.locator('#global-xkeen-spinner')).toBeVisible();
    await expect(page.locator('#global-xkeen-spinner')).toHaveClass(/is-startup/);
    expect(visits()).toBe(1);
  } finally {
    release();
  }
  await expect.poll(visits).toBe(2);
  await expect(page.locator('body')).not.toHaveClass(/xk-panel-startup/);
  await expect(page.locator('#global-xkeen-spinner')).toBeHidden();
  expect(await page.evaluate(() => localStorage.getItem('xkeen-ui-build-stamp'))).toBe('new-animation-build');
  await page.reload();
  await expect(page.locator('#global-xkeen-spinner')).toBeHidden();
  expect(visits()).toBe(3);
});

test('a failed build cache refresh releases panel startup and leaves the build eligible to retry', async ({ page }) => {
  const visits = await preparePanelBuildRefresh(page);
  await page.route('**/static/animation-build-probe.js', route => route.fulfill({ status: 503, body: 'Try later' }));
  await page.goto('/');
  await expect(page.locator('body')).not.toHaveClass(/xk-panel-startup/);
  await expect(page.locator('#global-xkeen-spinner')).toBeHidden();
  expect(await page.evaluate(() => localStorage.getItem('xkeen-ui-build-stamp'))).toBe('old-animation-build');
  expect(visits()).toBe(1);
});

test('a stalled build cache refresh times out and releases the panel loader', async ({ page }) => {
  await page.clock.install();
  const visits = await preparePanelBuildRefresh(page);
  await page.addInitScript(() => {
    const originalFetch = window.fetch.bind(window);
    window.fetch = (input, options = {}) => {
      if (String(input) !== '/static/animation-build-probe.js') return originalFetch(input, options);
      return new Promise((resolve, reject) => {
        options.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
      });
    };
  });
  await page.goto('/');
  await page.waitForFunction(() => window.__startupReady);
  await expect(page.locator('#global-xkeen-spinner')).toBeVisible();
  await page.clock.fastForward(16_000);
  await expect(page.locator('#global-xkeen-spinner')).toBeHidden();
  expect(await page.evaluate(() => localStorage.getItem('xkeen-ui-build-stamp'))).toBe('old-animation-build');
  expect(visits()).toBe(1);
});

test('DevTools waits for a new panel process after scheduling a restart', async ({ page }) => {
  let scheduled = false;
  let probes = 0;
  await page.route('**/api/capabilities', async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    await route.fulfill({ response, json: { ...json, runtime: { ...json.runtime, mode: 'router' } } });
  });
  await page.route('**/api/devtools/ui/status', (route) => {
    if (scheduled && ++probes === 2) return route.abort();
    return route.fulfill({ json: { ok: true, running: true, pid: probes >= 3 ? 101 : 100 } });
  });
  await page.route('**/api/devtools/ui/restart', (route) => {
    scheduled = true;
    return route.fulfill({ json: { ok: true, scheduled: true, mode: 'initd', previous_pid: 100 } });
  });
  await page.goto('/devtools');
  const status = page.locator('#dt-ui-status');
  await expect(status).toHaveText('Панель работает');
  await page.locator('#dt-ui-restart').click();
  await expect(status).toHaveText('Ожидаем перезапуска панели…');
  await expect(status).toHaveText('Панель работает');
  expect(probes).toBeGreaterThanOrEqual(3);
});

test('stalled DevTools reads leave loading state with an error', async ({ page }) => {
  await page.clock.install();
  await page.addInitScript(() => {
    const originalFetch = window.fetch.bind(window);
    const stalled = new Set(['/api/devtools/ui/status', '/api/devtools/env', '/api/modules/installed']);
    window.fetch = (input, options = {}) => {
      const path = new URL(typeof input === 'string' ? input : input.url, location.href).pathname;
      if (!stalled.has(path)) return originalFetch(input, options);
      return new Promise((resolve, reject) => {
        options.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true });
      });
    };
  });

  await page.goto('/devtools');
  await expect(page.locator('#dt-ui-status')).toContainText('Загрузка');
  await page.clock.fastForward(12_500);
  await expect(page.locator('#dt-ui-status')).toContainText('Ошибка');
  await expect(page.locator('#dt-panel-status')).toContainText('Не удалось загрузить сведения о панели');
  await expect(page.locator('#dt-env-tbody')).toContainText('Ошибка');
});

test('a stalled status response body does not leave the panel checking forever', async ({ page }) => {
  await page.clock.install();
  await page.addInitScript(() => {
    const originalFetch = window.fetch.bind(window);
    window.__xkStatusReads = 0;
    window.__xkStatusAborted = 0;
    window.fetch = (input, options = {}) => {
      const path = new URL(typeof input === 'string' ? input : input.url, location.href).pathname;
      if (path !== '/api/xkeen/status') return originalFetch(input, options);
      window.__xkStatusReads += 1;
      const stalledBody = () => new Promise((resolve, reject) => {
        options.signal?.addEventListener('abort', () => {
          window.__xkStatusAborted += 1;
          reject(new DOMException('Aborted', 'AbortError'));
        }, { once: true });
      });
      return Promise.resolve({ ok: true, status: 200, json: stalledBody, text: stalledBody });
    };
  });

  await page.goto('/');
  await page.waitForFunction(() => window.__xkStatusReads >= 1);
  await page.clock.fastForward(3_000);
  await page.waitForFunction(() => window.__xkStatusAborted >= 1);
  await expect(page.locator('#xkeen-service-text')).toHaveText('Ошибка статуса');
});

test('a fresh install skips old revision URLs and resources already downloaded on this visit', async ({ page }) => {
  await page.goto('/devtools');
  const result = await page.evaluate(async () => {
    const seen = ['/static/styles.css?v=1766716500000000000', '/static/panel-operator.css?v=1766716500000000000'];
    const downloaded = performance.getEntriesByType('resource').find(entry =>
      entry.name.includes('/static/js/ui/sections.js') && entry.transferSize && entry.decodedBodySize);
    if (!downloaded) throw new Error('Expected sections.js from the network');
    const url = new URL(downloaded.name);
    seen.push(url.pathname + url.search);
    localStorage.setItem('xkeen-ui-static-seen-v1', JSON.stringify(seen));
    localStorage.setItem('xkeen-ui-build-stamp', 'before-install');
    const script = document.createElement('script');
    script.src = '/static/js/ui/build_refresh.js?install-test=1';
    script.dataset.buildStamp = 'after-install';
    await new Promise(resolve => {
      script.onload = resolve;
      document.head.append(script);
    });
    const reloading = await window.XKeen.buildRefresh.done;
    return { reloading, stamp: localStorage.getItem('xkeen-ui-build-stamp') };
  });
  expect(result).toEqual({ reloading: false, stamp: 'after-install' });
});

test('interrupted cache refresh retries without overloading the panel', async ({ page }) => {
  await page.goto('/devtools');
  const keys = Array.from({ length: 12 }, (_, index) => `/static/cache-probe-${index}.js`);
  await page.evaluate((seen) => {
    localStorage.setItem('xkeen-ui-build-stamp', 'previous-build');
    localStorage.setItem('xkeen-ui-static-seen-v1', JSON.stringify(seen));
    window.cacheProbe = { active: 0, maximum: 0, fail: true, modes: [] };
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (input, options = {}) => {
      const url = String(input);
      if (!url.startsWith('/static/cache-probe-')) return originalFetch(input, options);
      const state = window.cacheProbe;
      state.active += 1;
      state.maximum = Math.max(state.maximum, state.active);
      state.modes.push(options.cache);
      try {
        await new Promise((resolve, reject) => {
          const timer = setTimeout(resolve, 30);
          options.signal?.addEventListener('abort', () => {
            clearTimeout(timer);
            reject(new DOMException('Aborted', 'AbortError'));
          }, { once: true });
        });
        if (state.fail && url.endsWith('cache-probe-0.js')) throw new Error('Connection lost');
        return new Response('ok', { status: 200 });
      } finally {
        state.active -= 1;
      }
    };
  }, keys);

  async function inject(stamp) {
    await page.evaluate((nextStamp) => {
      const script = document.createElement('script');
      script.src = `/static/js/ui/build_refresh.js?recovery-test=${nextStamp}`;
      script.dataset.buildStamp = nextStamp;
      script.dataset.staticBase = '/static/';
      document.head.append(script);
    }, stamp);
    await page.waitForFunction((nextStamp) => window.XKeen?.buildRefresh?.stamp === nextStamp, stamp);
  }

  await inject('recovered-build');
  await page.evaluate(() => window.XKeen.buildRefresh.done);
  const failed = await page.evaluate(() => ({
    stamp: localStorage.getItem('xkeen-ui-build-stamp'),
    maximum: window.cacheProbe.maximum,
    modes: window.cacheProbe.modes,
  }));
  expect(failed.stamp).toBe('previous-build');
  expect(failed.maximum).toBeLessThanOrEqual(4);
  expect(failed.modes).toContain('no-cache');

  await page.evaluate(() => { window.cacheProbe.fail = false; });
  const reloaded = page.waitForEvent('load');
  await inject('recovered-build');
  await reloaded;
  expect(await page.evaluate(() => localStorage.getItem('xkeen-ui-build-stamp'))).toBe('recovered-build');
});
