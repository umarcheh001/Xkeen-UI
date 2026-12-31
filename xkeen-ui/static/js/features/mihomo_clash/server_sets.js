const KEY = 'xkeen:mihomo-server-sets.v1';
const GROUP_TYPES = new Set(['selector', 'select', 'urltest', 'fallback', 'smart', 'loadbalance', 'load-balance']);
const manual = group => group?.selectable === true && !group.selection_locked
  && ['selector', 'select'].includes(String(group.type).toLowerCase());

export function captureSelectors(groups) {
  return groups.filter(group => manual(group) && group.name && group.now)
    .map(group => [group.name, group.now]);
}

function validName(value) {
  return typeof value === 'string' && value.trim() && value.length <= 256 && !/[\x00-\x1f]/.test(value);
}

export function readServerSets() {
  const sets = JSON.parse(window.localStorage.getItem(KEY) || '[]');
  if (!Array.isArray(sets) || !sets.every(item => validName(item?.name)
      && Array.isArray(item.choices) && item.choices.length && item.choices.length <= 257
      && item.choices.every(pair => Array.isArray(pair) && pair.length === 2 && pair.every(validName))
      && new Map(item.choices).size === item.choices.length)) throw new Error('Invalid selector sets');
  return sets;
}

export function writeServerSets(sets) {
  window.localStorage.setItem(KEY, JSON.stringify(sets));
}

// Resolve the proposed graph, not the current one. Dependencies must be switched
// first so that even intermediate selections cannot form a loop.
export function planSelectors(choices, groups) {
  const byName = new Map(groups.map(group => [group.name, group]));
  const wanted = new Map(choices);
  return choices.map(([name, target]) => {
    const group = byName.get(name);
    const row = { name, target, from: group?.now || '', path: [], problem: '' };
    if (!group) return { ...row, problem: 'Группа отсутствует' };
    if (!manual(group)) return { ...row, problem: 'Группа больше не ручная' };
    const seen = new Set();
    let current = group;
    while (current) {
      if (seen.has(current.name)) return { ...row, problem: 'Цикл в цепочке' };
      seen.add(current.name);
      if (wanted.has(current.name) && !manual(current)) return { ...row, problem: 'Вложенная группа изменилась' };
      const next = wanted.get(current.name) || current.now;
      const node = current.nodes?.find(item => item.name === next);
      if (!node) return { ...row, problem: current.nodes_truncated ? 'Неполный список узлов' : 'Узел отсутствует' };
      row.path.push(next);
      current = byName.get(next);
      if (!current && GROUP_TYPES.has(String(node.type).toLowerCase())) return { ...row, problem: 'Нет вложенной группы' };
    }
    return row;
  });
}

export async function restoreSelectors(rows, select, stopped, update) {
  const blocked = new Set();
  for (const row of rows) {
    row.state = row.problem ? 'skipped' : row.from === row.target ? 'same' : 'waiting';
    if (row.problem) blocked.add(row.name);
  }
  for (const row of [...rows].sort((a, b) => a.path.length - b.path.length)) {
    if (row.state !== 'waiting') continue;
    if (stopped()) break;
    if (row.path.some(name => blocked.has(name))) {
      row.problem = 'Вложенная группа не переключена';
      row.state = 'skipped';
    } else {
      row.state = 'applying';
      update();
      try {
        const result = await select(row);
        if (!result?.reconciled || result.group?.now !== row.target) {
          row.state = 'unknown';
        } else row.state = 'done';
      } catch (error) {
        const code = error?.data?.code;
        row.state = error?.status >= 400 && error.status < 500 ? 'failed' : 'unknown';
        if (code === 'proxy_selection_changed') row.problem = 'Назначение изменилось';
        if (code === 'action_rate_limited' || code === 'action_busy') {
          row.problem = 'Панель занята, повторите позже';
          row.state = 'failed';
          break;
        }
      }
    }
    if (row.state !== 'done') blocked.add(row.name);
    update();
  }
  for (const row of rows) if (row.state === 'waiting') row.state = 'stopped';
  update();
}
