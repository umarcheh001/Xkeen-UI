import test from 'node:test';
import assert from 'node:assert/strict';

test('terminal passes sysmon actions through the fixed argument list', async (t) => {
  const calls = [];
  const previous = globalThis.window;
  t.after(() => { globalThis.window = previous; });
  globalThis.window = { XKeen: { util: { commandJob: {
    async runShellCommand(command) { calls.push(command); return { data: { ok: true } }; },
  } } } };
  await import('../../xkeen-ui/static/js/terminal/commands/builtins/sysmon.js');
  const { getTerminalBuiltinCommandCompatApi } = await import('../../xkeen-ui/static/js/terminal/runtime.js');
  const command = getTerminalBuiltinCommandCompatApi('sysmon');
  const run = cmdText => command.run({ events: { emit() {} } }, { cmdText });
  for (const opt of ['--support', '--check-config', '--format json', '--full']) {
    assert.equal((await run('sysmon ' + opt)).ok, true);
    assert.equal(calls.at(-1), 'sh /opt/etc/xkeen-ui/tools/sysmon_keenetic.sh ' + opt.replace(' ', '='));
  }
  assert.equal((await run('sysmon --support; echo')).ok, false);
  assert.equal(calls.length, 4);
});
