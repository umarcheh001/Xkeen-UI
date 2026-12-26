export async function prepare() {
  const entry = await import('xk-module/engine.mihomo');
  // Warm the workspace only for a restored Mihomo tab. The lazy binding
  // still owns activation, error reporting and retries.
  if (document.querySelector('.top-tab-btn.active[data-view="mihomo"]')) {
    void entry.load('clash').catch(() => {});
  }
  await entry.load('bundle');
}

export async function activate(context) {
  const entry = await import('xk-module/engine.mihomo');
  return entry.activate(context);
}
