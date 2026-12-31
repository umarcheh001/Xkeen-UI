import { iconHtml } from 'xk-core/js/ui/operator_icons.js';
import { captureSelectors, planSelectors, readServerSets, writeServerSets, restoreSelectors } from './server_sets.js';

const labels = {
  skipped: 'Пропуск', same: 'Без изменений', waiting: 'К переключению', applying: 'Переключение…',
  done: 'Переключено', failed: 'Ошибка', unknown: 'Не подтверждено', stopped: 'Не отправлено',
};

export function openServerSets({ snapshot, select, finish, escapeHtml }) {
  const dialog = document.createElement('dialog');
  dialog.className = 'xk-mihomo-sheet xk-server-sets';
  dialog.setAttribute('aria-labelledby', 'xk-sets-title');
  dialog.innerHTML = `<header><div><h3 id="xk-sets-title">Наборы серверов</h3><div>Хранятся в этом браузере</div></div>
    <button class="btn-secondary btn-icon" type="button" aria-label="Закрыть" data-close autofocus>${iconHtml('close')}</button></header>
    <div class="xk-sets-body"></div><footer></footer>`;
  const body = dialog.querySelector('.xk-sets-body');
  const footer = dialog.querySelector('footer');
  const close = dialog.querySelector('[data-close]');
  let sets;
  let running = false;
  let stopping = false;
  let current;
  const button = (action, text, style = 'secondary') =>
    `<button type="button" data-sets-action="${action}" class="btn-${style}">${text}</button>`;
  const back = button('back', 'Назад');
  const note = '<div role="status" class="xk-sets-note"></div>';
  function message(text, tone = 'neutral') {
    const status = body.querySelector('[role=status]');
    status.dataset.tone = tone;
    status.textContent = text;
  }
  function home(success = '') {
    try { sets = readServerSets(); } catch {
      body.innerHTML = note;
      message('Не удалось прочитать наборы в этом браузере. Проверьте доступ к локальному хранилищу.', 'danger');
      footer.innerHTML = button('back', 'Повторить');
      return;
    }
    body.innerHTML = `<p>Сохраните выбор во всех ручных группах, чтобы позже вернуть его за один раз. Например, запомните серверы для YouTube и Telegram перед сменой сети.</p>
      <form><label for="xk-set-name">Сохранить текущий выбор</label>
        <div><input id="xk-set-name" maxlength="60" placeholder="Название набора" autocomplete="off" required>
        <button type="submit" class="btn-primary">Сохранить</button></div>
      </form>${note}
      <div class="xk-sets-list">${sets.map((set, i) => `<div data-index="${i}">
        <button type="button" class="btn-secondary" data-sets-action="preview"><span><strong>${escapeHtml(set.name)}</strong>
        <small>Групп · ${set.choices.length}${set.global ? ' · GLOBAL' : ''}</small></span>
        <span class="xk-set-review">Сравнить ${iconHtml('forward')}</span></button>
        <button type="button" class="btn-secondary btn-icon" data-sets-action="remove" aria-label="Удалить набор ${escapeHtml(set.name)}">${iconHtml('trash')}</button>
      </div>`).join('')}</div>`;
    footer.replaceChildren();
    body.scrollTop = 0;
    if (success) message(success, 'positive');
    else if (sets.length) message('Откройте набор, чтобы сравнить его с текущим выбором.');
    else message('Сохранённых наборов пока нет.');
  }
  function persist(next, text) {
    try {
      if (JSON.stringify(sets) !== JSON.stringify(readServerSets())) {
        home();
        message('Список изменился в другой вкладке. Проверьте его ещё раз.', 'warning');
        return;
      }
      writeServerSets(next);
      home(text);
    } catch { message('Браузер не смог сохранить изменения.', 'danger'); }
  }
  async function load() {
    body.querySelectorAll('input,button').forEach(el => { el.disabled = true; });
    message('Проверяем текущие группы…');
    const data = await snapshot();
    if (!dialog.open) return null;
    body.querySelectorAll('input,button').forEach(el => { el.disabled = false; });
    if (!data) message('Не удалось обновить группы. Повторите проверку.', 'danger');
    return data;
  }
  body.onsubmit = async event => {
    event.preventDefault();
    const name = body.querySelector('input').value.trim();
    if (!name) return message('Введите название набора.', 'warning');
    if (sets.some(item => item.name.toLowerCase() === name.toLowerCase())) return message('Такое название уже есть.', 'warning');
    const data = await load();
    if (!data) return;
    const choices = captureSelectors(data.groups);
    if (!choices.length) return message('Нет ручных селекторов с выбранным сервером.', 'warning');
    if (data.truncated) return message('Список групп неполный. Набор не сохранён.', 'warning');
    persist([{ name, choices, global: data.global }, ...sets], `Сохранено групп · ${choices.length}. После смены серверов откройте набор и нажмите «Применить».`);
  };
  function renderRows() {
    const statuses = body.querySelectorAll('.xk-set-row small');
    for (const [i, row] of current.rows.entries()) {
      const status = statuses[i];
      const text = row.problem || labels[row.state];
      if (status.textContent === text) continue;
      status.textContent = text;
      status.dataset.tone = row.problem || ['unknown','stopped'].includes(row.state) ? 'warning'
        : row.state === 'failed' ? 'danger' : row.state === 'done' ? 'positive' : 'neutral';
    }
  }
  async function preview(set) {
    const data = await load();
    if (!data) return;
    if (Boolean(set.global) !== data.global) return message(set.global
      ? 'Этот набор доступен в режиме GLOBAL.' : 'Для этого набора выйдите из режима GLOBAL.', 'warning');
    const rows = planSelectors(set.choices, data.all);
    for (const row of rows) {
      row.state = row.problem ? 'skipped' : row.from === row.target ? 'same' : 'waiting';
    }
    const changes = rows.filter(row => row.state === 'waiting');
    const problems = rows.filter(row => row.problem);
    const same = rows.filter(row => row.state === 'same');
    const count = changes.length;
    current = { rows: [...changes, ...problems, ...same] };
    const list = items => `<div class="xk-sets-list">${items.map(row => `<div class="xk-set-row">
      <strong>${escapeHtml(row.name)}</strong><small></small>
      <div>${escapeHtml(row.from || '—')}${row.from !== row.target ? ` → <b>${escapeHtml(row.target)}</b>` : ''}</div>
      ${row.path.length > 1 ? `<div>Цепочка · ${escapeHtml(row.path.join(' → '))}</div>` : ''}
    </div>`).join('')}</div>`;
    const explanation = count
      ? 'Слева текущий выбор, справа сохранённый. Нажмите «Применить», чтобы вернуть сохранённые серверы. Открытые соединения продолжат работу.'
      : problems.length
        ? 'Проверьте группы с ошибками. Остальные уже совпадают с набором.'
        : 'Если измените серверы в группах, вернитесь сюда и нажмите «Применить», чтобы восстановить этот выбор.';
    body.innerHTML = `<h4>${escapeHtml(set.name)}</h4>${note}<p>${explanation}</p>
      ${list([...changes, ...problems])}
      ${same.length ? `<details class="xk-sets-same"><summary>Без изменений · ${same.length}</summary>${list(same)}</details>` : ''}`;
    renderRows();
    if (count) message(`К переключению · ${count} из ${rows.length}${problems.length ? ` · Будут пропущены · ${problems.length}` : ''}`);
    else if (problems.length) message(`Недоступных групп · ${problems.length}`, 'warning');
    else message('Текущий выбор уже совпадает с набором.', 'positive');
    body.scrollTop = 0;
    footer.innerHTML = back + (count ? button('apply', `Применить · ${count}`, 'primary') : '');
  }
  function stop() {
    stopping = true;
    footer.innerHTML = '<span>Завершаем текущий запрос…</span>';
  }
  async function apply() {
    running = true;
    stopping = false;
    const { rows } = current;
    footer.innerHTML = button('stop', 'Остановить');
    const update = () => {
      if (!dialog.open) return;
      renderRows();
      const completed = rows.filter(row => !['waiting', 'applying'].includes(row.state)).length;
      message(`Проверено групп · ${completed} из ${rows.length}`);
    };
    try {
      await restoreSelectors(rows, select, () => stopping || !dialog.open, update);
    } finally {
      running = false;
      finish();
    }
    if (!dialog.open) return;
    const done = rows.filter(row => row.state === 'done').length;
    const same = rows.filter(row => row.state === 'same').length;
    const issues = rows.length - done - same;
    message(`Переключено · ${done}   Без изменений · ${same}   Не применено или не подтверждено · ${issues}`, issues ? 'warning' : 'positive');
    body.scrollTop = 0;
    footer.innerHTML = back + button('close', 'Готово', 'primary');
  }
  dialog.onclick = event => {
    const target = event.target.closest('button');
    if (!target) return;
    const action = target.dataset.setsAction;
    if (running) { if (target === close || action === 'stop') stop(); return; }
    if (target === close || action === 'close') dialog.close();
    if (action === 'back') home();
    if (action === 'preview') void preview(sets[target.closest('[data-index]').dataset.index]);
    if (action === 'remove') {
      current = sets[target.closest('[data-index]').dataset.index];
      body.innerHTML = `<h4>Удалить набор «${escapeHtml(current.name)}»?</h4><p>Выбор серверов в Mihomo сохранится.</p>${note}`;
      footer.innerHTML = back + button('delete', 'Удалить', 'danger');
    }
    if (action === 'delete') persist(sets.filter(set => set !== current), 'Набор удалён.');
    if (action === 'apply') void apply();
  };
  dialog.oncancel = event => { if (running) { event.preventDefault(); stop(); } };
  dialog.onclose = () => {
    dialog.remove();
    document.querySelector('[aria-controls="xk-mihomo-parameters-menu"]')?.focus({ preventScroll: true });
  };
  document.body.appendChild(dialog);
  home();
  dialog.showModal();
  return dialog;
}
