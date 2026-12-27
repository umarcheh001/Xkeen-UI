import { getXkeenCoreHttpApi } from 'xk-core/js/features/xkeen_runtime.js';
import { GUARD_RELEASED_BADGE, guardNotice, guardRelease, guardReleaseSummary, guardReleaseText, guardRescueNote } from 'xk-core/js/features/dns_guard_text.js';
import { getRoutingCardsNamespace } from '../../routing_cards_namespace.js';
import {
  awaitDnsOperation,
  createDnsOperationNotice,
  newDnsOperationId,
} from 'xk-core/js/features/dns_operation_recovery.js';

/* Guarded, one-click DNS-over-VLESS assistant. */
(function () {
  'use strict';

  const RC = getRoutingCardsNamespace();
  const C = RC.common || {};
  const IDS = RC.IDS || {};
  const $ = (typeof C.$ === 'function') ? C.$ : (id) => document.getElementById(id);
  const toast = (typeof C.toast === 'function') ? C.toast : (message) => console.log(message);

  const DOM = {
    modal: 'routing-dns-over-vless-modal',
    toolbarButton: 'routing-dns-over-vless-toolbar-btn',
    layout: 'routing-dns-over-vless-layout',
    close: 'routing-dns-over-vless-close',
    cancel: 'routing-dns-over-vless-cancel',
    apply: 'routing-dns-over-vless-apply',
    discard: 'routing-dns-over-vless-discard',
    upstreamsOver: 'routing-dns-over-vless-upstreams-over',
    badge: 'routing-dns-over-vless-badge',
    leadTitle: 'routing-dns-over-vless-lead-title',
    leadText: 'routing-dns-over-vless-lead-text',
    status: 'routing-dns-over-vless-status',
    details: 'routing-dns-over-vless-details',
    dot: 'routing-dns-over-vless-dot',
    toolbarDot: 'routing-dns-over-vless-toolbar-dot',
    route: 'routing-dns-over-vless-route',
    target: 'routing-dns-over-vless-target',
    targetTools: 'routing-dns-over-vless-target-tools',
    targetCount: 'routing-dns-over-vless-target-count',
    targetAll: 'routing-dns-over-vless-target-all',
    targetNone: 'routing-dns-over-vless-target-none',
    fallback: 'routing-dns-over-vless-route-fallback',
    multi: 'routing-dns-over-vless-multi',
    multiRow: 'routing-dns-over-vless-multi-row',
    upstreams: 'routing-dns-over-vless-upstreams',
    remote: 'routing-dns-over-vless-remote',
    local: 'routing-dns-over-vless-local',
    firmware: 'routing-dns-over-vless-firmware',
    localHint: 'routing-dns-over-vless-local-hint',
    localHintText: 'routing-dns-over-vless-local-hint-text',
    zones: 'routing-dns-over-vless-zones',
    zonesRow: 'routing-dns-over-vless-zones-row',
    zonePresets: 'routing-dns-over-vless-zone-presets',
    direct: 'routing-dns-over-vless-direct',
    directZones: 'routing-dns-over-vless-direct-zones',
    directZonesRow: 'routing-dns-over-vless-direct-zones-row',
    directFromRules: 'routing-dns-over-vless-direct-from-rules',
    directClear: 'routing-dns-over-vless-direct-clear',
    hosts: 'routing-dns-over-vless-hosts',
    hostsOn: 'routing-dns-over-vless-hosts-on',
    pass: 'routing-dns-over-vless-pass',
    passRow: 'routing-dns-over-vless-pass-row',
    passNode: 'routing-dns-over-vless-pass-node',
    passHealth: 'routing-dns-over-vless-pass-health',
    clients: 'routing-dns-over-vless-clients',
    clientsSummary: 'routing-dns-over-vless-clients-summary',
    clientsList: 'routing-dns-over-vless-clients-list',
    clientsDropped: 'routing-dns-over-vless-clients-dropped',
    clientsActions: 'routing-dns-over-vless-clients-actions',
    clientsActionsWhat: 'routing-dns-over-vless-clients-actions-what',
    clientsActionsWhy: 'routing-dns-over-vless-clients-actions-why',
    clientsApply: 'routing-dns-over-vless-clients-apply',
    clientsCancel: 'routing-dns-over-vless-clients-cancel',
    reset: 'routing-dns-over-vless-reset',
    lockedNote: 'routing-dns-over-vless-locked-note',
  };

  let status = null;
  let baseDotState = 'off';
  let clientWarning = '';
  let busy = false;
  // Итог «Выключить и удалить правки» — строка в списке окна. Нужна она в ту
  // минуту, когда это случилось; при следующем открытии окна её уже нет.
  let discardNote = '';
  // Функция включена: поля показываем, но правку запрещаем — применяются
  // они всё равно только при включении.
  let fieldsLocked = false;
  let ruleDnsDraft = null;
  let ruleDnsEditor = null;
  let chosenTargets = [];
  // Устройства, чей DNS заводим в туннель. Живёт отдельно от списка на
  // экране: список перечитывается сам по себе, а выбор должен пережить
  // и перечитывание, и уход устройства из сети.
  let capturedMacs = [];
  // Тронутый выбор не затирается ответом сервера -- то же, что dataset.touched
  // у полей окна; у галочек самих по себе такого места для отметки нет.
  let capturedTouched = false;
  // Что реально стоит в цепочке роутера -- с этим и сравнивается выбор:
  // сохранённый список пережил бы перестройку цепочек прошивкой, а рассказ
  // окна должен идти от firewall, а не от намерений.
  let appliedMacs = [];
  // Последний ответ про устройства: список перерисовывается и без нового
  // запроса — например, когда переключатель открывает галочки.
  let lastClients = null;
  let multiTouched = false;
  // A picked-clean list is a real answer ("nothing selected yet"), so the first
  // render may fill it in but a later manual clear must survive a re-render.
  let targetsTouched = false;
  let routePool = [];
  let routeVisible = false;
  // A failed DNS test is followed by a real rollback restart. Keep that
  // operation visible while the card polls the runtime instead of briefly
  // presenting pidof's transitional "unknown" as a final diagnosis.
  let rollbackStatus = null;
  let rollbackPollGeneration = 0;
  const ROLLBACK_POLL_INTERVAL_MS = 1000;
  const ROLLBACK_POLL_TIMEOUT_MS = 15000;

  function showModal(open) {
    const modal = $(DOM.modal);
    if (!modal) return;
    if (!open) {
      rollbackPollGeneration += 1;
      rollbackStatus = null;
    }
    modal.classList.toggle('hidden', !open);
    document.body.classList.toggle('modal-open', !!open);
    if (open) setTimeout(() => { try { $(DOM.cancel).focus(); } catch (e) {} }, 0);
  }

  function http() {
    return getXkeenCoreHttpApi();
  }

  async function getStatus() {
    const client = http();
    if (client && typeof client.fetchJSON === 'function') {
      return client.fetchJSON('/api/routing/dns-over-vless', { cache: 'no-store', timeoutMs: 15000 });
    }
    const response = await fetch('/api/routing/dns-over-vless', { cache: 'no-store' });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }

  function dnsSettings() {
    const upstreams = $(DOM.upstreams);
    const local = $(DOM.local);
    const settings = {};
    if (upstreams) settings.upstreams = String(upstreams.value || '').trim();
    const remote = $(DOM.remote);
    // Sent with the list itself: the same address is a mistake without it and
    // a deliberate choice with it.
    if (remote) settings.upstreams_remote = !!remote.checked;
    // Резолвер прошивки — отдельное решение, и оно всегда состояние, а не
    // событие: сервер должен знать его при каждом включении.
    const firmware = $(DOM.firmware);
    if (firmware) settings.use_firmware_resolver = !!firmware.checked;
    // Поле хранит только свои резолверы, поэтому уходит как есть: пустое
    // значит «своих нет», а не «отказываюсь от домашних имён».
    if (local) settings.local_resolver = String(local.value || '').trim();
    const zones = $(DOM.zones);
    // Зоны нужны обеим половинам: их обслуживает и прошивка, и свой резолвер.
    if (zones && (settings.local_resolver || settings.use_firmware_resolver)) {
      settings.local_domains = String(zones.value || '').trim();
    }
    const direct = $(DOM.direct);
    // Same rule as above: an empty string switches the bypass group off.
    if (direct) settings.direct_resolver = String(direct.value || '').trim();
    const directZones = $(DOM.directZones);
    // Отправляем безусловно, в паре с резолверами. Иначе очистка адресов
    // оставляет поле без значения, сервер берёт прежние домены из сохранённого
    // состояния, видит половину настройки и отказывается включаться — выключить
    // область через интерфейс становится нельзя.
    if (directZones) settings.direct_domains = String(directZones.value || '').trim();
    const hosts = $(DOM.hosts);
    // Текст уходит как есть, разбирает его сервер: ошибку он назовёт с номером
    // строки. Пустое поле — «подмены нет», поэтому шлём и его.
    if (hosts) settings.hosts = String(hosts.value || '').trim();
    // Переключатель отдельно от списка: выключенная подмена список не стирает.
    const hostsOn = $(DOM.hostsOn);
    if (hostsOn) settings.hosts_enabled = !!hostsOn.checked;
    const pass = $(DOM.pass);
    if (pass) {
      settings.pass_non_ip = !!pass.checked;
      const node = $(DOM.passNode);
      // The node only means anything while the pass-through is on; sending it
      // otherwise would pin a choice the user cannot see.
      if (pass.checked && node && node.value) settings.pass_non_ip_node = node.value;
    }
    // Отмеченное устройство и есть согласие на правило в firewall: отдельного
    // переключателя перед галочками нет, и пустой выбор означает выключённый
    // захват. Список шлём всегда -- снятая галочка должна запомниться.
    settings.capture_clients = !!capturedMacs.length;
    settings.capture_macs = capturedMacs.slice();
    settings.rule_dns = (ruleDnsDraft || []).map(({ rule_tag, upstream }) => ({ rule_tag, upstream: upstream.trim() }));
    return settings;
  }

  // Плашка ожидания живёт, пока операция не закончится; «итог неизвестен»
  // остаётся до следующей операции или повторного открытия окна.
  let operationNotice = null;

  function paintOperationNotice() {
    if (operationNotice) operationNotice.paint();
  }

  function dropOperationNotice() {
    if (operationNotice) operationNotice.clear();
    operationNotice = null;
  }

  function trackOperation(buttonId, run, labelId) {
    dropOperationNotice();
    const notice = createDnsOperationNotice({ labelId, statusId: DOM.status, buttonId });
    operationNotice = notice;
    return run((startedAt) => notice.waiting(startedAt)).then(
      (data) => {
        if (operationNotice === notice) dropOperationNotice();
        return data;
      },
      (error) => {
        if (operationNotice === notice) {
          if (error && error.unknown) notice.unknown();
          else dropOperationNotice();
        }
        throw error;
      },
    );
  }

  async function postAction(action, targets, extra) {
    const list = Array.isArray(targets) ? targets.filter(Boolean) : [];
    const payload = list.length ? { action, targets: list } : { action };
    if (extra) Object.assign(payload, extra);
    const button = (extra && extra.discard_edits) ? DOM.discard : DOM.apply;
    if (action === 'enable') Object.assign(payload, dnsSettings());
    // Выбор устройств едет один, без остальных настроек окна: они применяются
    // только при включении, и слать их отсюда значило бы применить незаметно
    // то, чего человек не просил.
    if (action === 'capture') {
      payload.capture_clients = !!capturedMacs.length;
      payload.capture_macs = capturedMacs.slice();
    }
    const client = http();
    if (client && typeof client.postJSON === 'function') {
      // Ответ может потеряться вместе с соединением, которое рвёт перезапуск
      // ядра: тогда итог достаётся из статуса по номеру операции.
      payload.operation_id = newDnsOperationId();
      return trackOperation(button, (onWaiting) => awaitDnsOperation({
        operationId: payload.operation_id,
        send: () => client.postJSON('/api/routing/dns-over-vless', payload, { timeoutMs: 90000, retry: 0 }),
        readStatus: (timeoutMs) => client.fetchJSON('/api/routing/dns-over-vless', {
          cache: 'no-store', timeoutMs, retry: 0,
        }),
        onWaiting,
      }));
    }
    const token = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
    const response = await fetch('/api/routing/dns-over-vless', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.error || `HTTP ${response.status}`);
      error.data = data;
      throw error;
    }
    return data;
  }

  function addDetail(text, kind) {
    const list = $(DOM.details);
    if (!list) return;
    const li = document.createElement('li');
    li.className = kind ? `is-${kind}` : '';
    li.textContent = String(text || '');
    list.appendChild(li);
  }

  function candidateMeta(item) {
    const bits = [];
    if (item.strategy_type) bits.push(item.strategy_type);
    if (item.kind === 'balancer') bits.push(`узлов: ${item.selector_count}`);
    if (!item.usable && item.reason) bits.push(item.reason);
    return bits.join(' · ');
  }

  function optionRow(item, selected, multi) {
    const row = document.createElement('div');
    row.className = 'routing-dns-over-vless-option';
    row.dataset.tag = item.tag;
    row.dataset.selected = selected ? '1' : '0';
    row.setAttribute('role', 'option');
    row.setAttribute('aria-selected', selected ? 'true' : 'false');
    row.tabIndex = -1;
    if (!item.usable || busy) row.setAttribute('aria-disabled', 'true');

    const mark = document.createElement('span');
    mark.className = 'routing-dns-over-vless-option-mark';
    mark.dataset.shape = multi ? 'check' : 'dot';
    mark.setAttribute('aria-hidden', 'true');
    if (multi) mark.textContent = '✓';
    row.appendChild(mark);

    const body = document.createElement('span');
    body.className = 'routing-dns-over-vless-option-body';
    const title = document.createElement('span');
    title.className = 'routing-dns-over-vless-option-title';
    title.textContent = item.label || item.tag;
    body.appendChild(title);
    const meta = candidateMeta(item);
    if (meta) {
      const small = document.createElement('small');
      small.className = 'routing-dns-over-vless-option-meta';
      small.textContent = meta;
      body.appendChild(small);
    }
    row.appendChild(body);
    return row;
  }

  function pickerRows(picker) {
    return Array.prototype.slice.call(picker.querySelectorAll('.routing-dns-over-vless-option'));
  }

  function renderPicker(picker, pool, wanted, multi) {
    // Redrawing throws the focused row away, so remember where the keyboard was.
    const active = document.activeElement;
    const hadFocus = !!(active && picker.contains(active));
    const focusedTag = hadFocus ? (active.dataset || {}).tag : '';

    picker.dataset.mode = multi ? 'multi' : 'single';
    picker.setAttribute('aria-multiselectable', multi ? 'true' : 'false');
    picker.textContent = '';
    pool.forEach((item) => {
      picker.appendChild(optionRow(item, wanted.indexOf(item.tag) !== -1, multi));
    });

    // Roving tabindex: one stop for the whole list, on the row that matters.
    const rows = pickerRows(picker).filter((row) => row.getAttribute('aria-disabled') !== 'true');
    const stop = rows.find((row) => row.dataset.tag === focusedTag)
      || rows.find((row) => row.dataset.selected === '1')
      || rows[0];
    if (stop) stop.tabIndex = 0;
    if (hadFocus && stop) { try { stop.focus(); } catch (e) {} }
  }

  function renderPickerTools(pool, wanted, multi) {
    const tools = $(DOM.targetTools);
    if (!tools) return;
    tools.classList.toggle('hidden', !multi);
    if (!multi) return;
    const usable = pool.filter((item) => item && item.usable);
    const count = $(DOM.targetCount);
    if (count) count.textContent = `Отмечено ${wanted.length} из ${usable.length}`;
    const all = $(DOM.targetAll);
    const none = $(DOM.targetNone);
    if (all) all.disabled = busy || wanted.length >= usable.length;
    if (none) none.disabled = busy || !wanted.length;
  }

  function toggleTarget(tag, multi) {
    if (!tag || busy) return;
    targetsTouched = true;
    if (!multi) {
      chosenTargets = [tag];
    } else if (chosenTargets.indexOf(tag) === -1) {
      chosenTargets = chosenTargets.concat([tag]);
    } else {
      chosenTargets = chosenTargets.filter((item) => item !== tag);
    }
    // A full redraw keeps the action button and the hint line in step with the
    // selection, not just the list itself.
    if (status) render(status);
  }

  function onPickerKeydown(event) {
    const picker = $(DOM.target);
    if (!picker) return;
    const rows = pickerRows(picker).filter((row) => row.getAttribute('aria-disabled') !== 'true');
    if (!rows.length) return;
    const current = rows.indexOf(document.activeElement);
    let next = -1;
    if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = Math.min(rows.length - 1, current + 1);
    else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = Math.max(0, (current === -1 ? 0 : current - 1));
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = rows.length - 1;
    else if (event.key === ' ' || event.key === 'Enter') {
      if (current === -1) return;
      event.preventDefault();
      toggleTarget(rows[current].dataset.tag, picker.dataset.mode === 'multi');
      return;
    } else {
      return;
    }
    event.preventDefault();
    rows.forEach((row) => { row.tabIndex = -1; });
    const target = rows[next < 0 ? 0 : next];
    target.tabIndex = 0;
    try { target.focus(); } catch (e) {}
  }

  function multiEnabled() {
    const box = $(DOM.multi);
    return !!(box && box.checked);
  }

  function renderRoute(data) {
    const wrap = $(DOM.route);
    const picker = $(DOM.target);
    if (!wrap || !picker) return;
    const candidates = (data && Array.isArray(data.candidates)) ? data.candidates : [];
    const usable = candidates.filter((item) => item && item.usable);
    // The route is only chosen while enabling; disabling touches nothing.
    // A route cannot be applied under another core either, so asking for one
    // next to a blocked action button would only be noise.
    const show = !!(data && !data.enabled && !data.can_disable && candidates.length
      && coreOf(data) === 'xray');
    routeVisible = show;
    wrap.classList.toggle('hidden', !show);
    // Вместе с телом уходит и шапка зоны: одно спрятанное тело оставляло на
    // весь ряд сетки пустую рамку с заголовком «Маршрут для DNS-запросов».
    const zone = wrap.closest ? wrap.closest('.xk-dns-zone') : null;
    if (zone) zone.classList.toggle('hidden', !show);
    // Освободившаяся ячейка сетки не исчезает вместе с зоной: в две колонки
    // рядом с высоким блоком состояния оставалась пустая левая колонка.
    const content = wrap.closest ? wrap.closest('.modal-content') : null;
    if (content) content.dataset.dnsRoute = show ? 'on' : 'off';
    setFieldsLocked(!!(data && data.enabled));
    if (!show) {
      picker.textContent = '';
      routePool = [];
      const tools = $(DOM.targetTools);
      if (tools) tools.classList.add('hidden');
      return;
    }

    // Xray routes a rule to one outbound or one balancer, so combining is only
    // possible across plain proxies — a balancer can never join them.
    const proxies = usable.filter((item) => item.kind === 'outbound');
    const multiRow = $(DOM.multiRow);
    const multiBox = $(DOM.multi);
    const canCombine = proxies.length > 1;
    if (multiRow) multiRow.classList.toggle('hidden', !canCombine);
    if (multiBox && !canCombine) multiBox.checked = false;
    // Reopen in combined mode when that is what was saved last time.
    const savedCombined = !!(data && (data.selected_targets || []).length > 1);
    if (multiBox && canCombine && savedCombined && !multiTouched) multiBox.checked = true;
    const multi = multiEnabled() && canCombine;

    const pool = multi ? candidates.filter((item) => item.kind === 'outbound') : candidates;
    const poolUsable = pool.filter((item) => item.usable);

    let wanted = (targetsTouched || chosenTargets.length)
      ? chosenTargets
      : (data && (data.selected_targets || []).length ? data.selected_targets : [data && data.default_target].filter(Boolean));
    wanted = wanted.filter((tag) => poolUsable.some((item) => item.tag === tag));
    // Until the list is touched, keep a working default; after that an empty
    // selection is what the user asked for and must not be refilled.
    if (!wanted.length && poolUsable.length && !targetsTouched) wanted = [poolUsable[0].tag];
    if (!multi) wanted = wanted.slice(0, 1);

    routePool = pool;
    renderPicker(picker, pool, wanted, multi);
    renderPickerTools(pool, wanted, multi);
    chosenTargets = wanted;
    renderFallback(multi ? null : pool.find((item) => item.tag === wanted[0]), multi, wanted);
  }

  const PRESET_LABELS = {
    local: 'Локальные',
    ptr: 'Обратные приватные',
    ptr172: '172.16/12',
    keenetic: 'Keenetic',
    netcraze: 'Netcraze',
  };

  function parseZones(text) {
    return String(text || '')
      .split(/[,;\s]+/)
      .map((item) => item.trim().toLowerCase())
      .filter(Boolean);
  }

  function writeZones(list) {
    const zones = $(DOM.zones);
    if (!zones) return;
    zones.value = list.join(', ');
    zones.dataset.touched = '1';
  }

  function togglePreset(key) {
    const presets = (status && status.zone_presets) || {};
    const group = (presets[key] || []).map((item) => String(item).toLowerCase());
    if (!group.length) return;
    const current = parseZones(($(DOM.zones) || {}).value);
    const hasAll = group.every((zone) => current.indexOf(zone) !== -1);
    const next = hasAll
      ? current.filter((zone) => group.indexOf(zone) === -1)
      : current.concat(group.filter((zone) => current.indexOf(zone) === -1));
    writeZones(next);
    renderZonePresets();
  }

  function renderZonePresets() {
    const holder = $(DOM.zonePresets);
    if (!holder) return;
    const presets = (status && status.zone_presets) || {};
    const keys = Object.keys(PRESET_LABELS).filter((key) => (presets[key] || []).length);
    const current = parseZones(($(DOM.zones) || {}).value);

    if (holder.dataset.keys !== keys.join(',')) {
      holder.dataset.keys = keys.join(',');
      holder.textContent = '';
      keys.forEach((key) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.preset = key;
        button.dataset.label = PRESET_LABELS[key];
        button.addEventListener('click', (event) => { event.preventDefault(); togglePreset(key); });
        holder.appendChild(button);
      });
      const reset = document.createElement('button');
      reset.type = 'button';
      reset.dataset.role = 'reset';
      reset.textContent = 'По умолчанию';
      reset.addEventListener('click', (event) => {
        event.preventDefault();
        writeZones(((status && status.default_local_domains) || []).map((item) => String(item).toLowerCase()));
        renderZonePresets();
      });
      holder.appendChild(reset);
    }

    Array.prototype.forEach.call(holder.querySelectorAll('button[data-preset]'), (button) => {
      const group = (presets[button.dataset.preset] || []).map((item) => String(item).toLowerCase());
      const active = group.length && group.every((zone) => current.indexOf(zone) !== -1);
      button.dataset.active = active ? '1' : '0';
      // Colour alone reads as focus rather than state, so mark it in the text.
      button.textContent = (active ? '✓ ' : '+ ') + button.dataset.label;
      button.setAttribute('aria-pressed', active ? 'true' : 'false');
      button.title = active ? 'Убрать этот набор из списка' : 'Добавить этот набор в список';
      button.disabled = busy || fieldsLocked;
    });
    const reset = holder.querySelector('button[data-role="reset"]');
    if (reset) reset.disabled = busy || fieldsLocked;
  }

  // Выбор маршрута и поля настроек жили в одном контейнере, поэтому при
  // включённой функции пряталось и то и другое: посмотреть, что настроено,
  // можно было только выключив защиту. Менять маршрут на ходу и правда
  // нельзя — а читать настройки и готовить их к следующему включению можно.
  function setFieldsLocked(locked) {
    fieldsLocked = !!locked;
    const note = $(DOM.lockedNote);
    if (note) note.classList.toggle('hidden', !fieldsLocked);
    const ids = [DOM.upstreams, DOM.remote, DOM.firmware, DOM.local, DOM.zones, DOM.direct,
      DOM.directZones, DOM.hosts, DOM.hostsOn, DOM.pass, DOM.passNode];
    for (let i = 0; i < ids.length; i += 1) {
      const field = $(ids[i]);
      if (field) field.disabled = fieldsLocked || busy;
    }
  }

  function ruleDnsRouteLabel(candidate) {
    const group = candidate.transport_group;
    if (!group) return candidate.outbound_tag;
    return group.name ? `${group.name} · группа транспортов` : 'Группа транспортов подписки';
  }

  function renderRuleDns(data) {
    const list = $('routing-rule-dns-list');
    if (!list) return;
    const candidates = (data && data.rule_dns_candidates) || [];
    if (ruleDnsDraft === null || fieldsLocked) {
      ruleDnsDraft = ((data && data.rule_dns) || []).map((row) => ({ ...row }));
    }
    if (fieldsLocked) ruleDnsEditor = null;
    const locked = busy || fieldsLocked;
    const selected = new Set(ruleDnsDraft.map((row) => row.rule_tag));
    const free = candidates.find((option) => !selected.has(option.rule_tag));
    const summary = $('routing-rule-dns-summary');
    summary.textContent = ruleDnsDraft.length ? `${ruleDnsDraft.length} • ${ruleDnsDraft.map((row) => row.rule_tag).join(', ')}` : 'не настроен';
    const note = $('routing-rule-dns-note');
    note.textContent = (data && data.rule_dns_drift) || (fieldsLocked
      ? 'Отключите защиту, чтобы изменить привязки. Они применятся при следующем включении.'
      : (candidates.length
        ? 'Для сайтов, которым важен регион подключения. Запросы A и AAAA идут через тот же прокси, что и трафик к сайту. Если VPS недоступен, сайты из правила не откроются, а DNS-запросы для них не пройдут. Запасной VPS для этого правила не предусмотрен.'
        : 'Нет подходящих правил Xray. Нужно доменное правило с уникальным ruleTag и одним доступным прокси-выходом.'));
    const title = $('routing-rule-dns-list-title');
    title.hidden = !ruleDnsDraft.length;
    title.textContent = fieldsLocked ? 'Применены' : 'К применению';
    $('routing-rule-dns-apply-note').hidden = fieldsLocked || !ruleDnsDraft.length;
    const add = $('routing-rule-dns-add');
    const editor = $('routing-rule-dns-editor');
    const beginEdit = (index, row) => {
      ruleDnsEditor = { index, row: { ...row } };
      renderRuleDns(data);
      editor.querySelector('select').focus();
    };
    add.textContent = ruleDnsDraft.length ? 'Добавить ещё правило' : 'Добавить правило';
    add.hidden = fieldsLocked || !free || !!ruleDnsEditor;
    add.disabled = locked;
    add.onclick = () => beginEdit(ruleDnsDraft.length, { rule_tag: free.rule_tag, upstream: '' });
    list.replaceChildren();
    ruleDnsDraft.forEach((row, index) => {
      const item = $('routing-rule-dns-entry').content.firstElementChild.cloneNode(true);
      const current = candidates.find((option) => option.rule_tag === row.rule_tag);
      item.querySelector('[data-rule-dns-name]').textContent = row.rule_tag;
      item.querySelector('[data-rule-dns-target]').textContent = current ? ruleDnsRouteLabel(current) : 'Правило недоступно';
      item.querySelector('[data-rule-dns-address]').textContent = `DNS ${row.upstream}`;
      item.querySelector('.xk-rule-dns-entry').toggleAttribute('data-unavailable', !current);
      const actions = item.querySelector('.xk-rule-dns-actions');
      if (fieldsLocked) actions.remove();
      else {
        const edit = actions.querySelector('[data-rule-dns-edit]');
        const remove = actions.querySelector('[data-rule-dns-remove]');
        edit.disabled = remove.disabled = locked || !!ruleDnsEditor;
        edit.onclick = () => beginEdit(index, row);
        remove.onclick = () => {
          ruleDnsDraft.splice(index, 1);
          renderRuleDns(data);
          (list.children[index]?.querySelector('[data-rule-dns-edit]') || add).focus();
        };
      }
      list.appendChild(item);
    });
    editor.replaceChildren();
    if (!ruleDnsEditor) return;
    const { index, row } = ruleDnsEditor;
    const editing = index < ruleDnsDraft.length;
    const item = $('routing-rule-dns-row').content.firstElementChild.cloneNode(true);
    const select = item.querySelector('select');
    const available = candidates.filter((option) => option.rule_tag === ruleDnsDraft[index]?.rule_tag || !selected.has(option.rule_tag));
    if (!available.some((option) => option.rule_tag === row.rule_tag)) {
      select.add(new Option(`${row.rule_tag} (недоступно)`, row.rule_tag));
    }
    available.forEach((option) => select.add(new Option(option.rule_tag, option.rule_tag)));
    select.value = row.rule_tag;
    select.disabled = locked;
    const resolver = item.querySelector('input');
    item.querySelector('[data-rule-dns-help]').id = 'routing-rule-dns-help';
    resolver.setAttribute('aria-describedby', 'routing-rule-dns-help');
    resolver.value = row.upstream;
    resolver.disabled = locked;
    const save = item.querySelector('[data-rule-dns-save]');
    save.textContent = editing ? 'Сохранить правило' : 'Добавить правило';
    const update = () => {
      const current = available.find((option) => option.rule_tag === select.value);
      row.rule_tag = select.value;
      row.upstream = resolver.value;
      save.disabled = locked || !current || !row.upstream.trim();
      item.querySelector('[data-rule-dns-domains]').textContent = current
        ? current.domains.map((domain) => domain.startsWith('domain:')
          ? `${domain.slice(7)} и поддомены`
          : domain.replace(/^full:/, '')).join(', ')
        : 'Правило недоступно';
      const group = current?.transport_group;
      const route = current ? (group ? ruleDnsRouteLabel(current) : `Узел ${current.outbound_tag}`) : '—';
      const transports = group?.transports?.join(' · ') || '';
      item.querySelector('[data-rule-dns-outbound]').textContent = route;
      item.querySelector('[data-rule-dns-route-details]').hidden = !current;
      item.querySelector('[data-rule-dns-route-rule]').textContent = row.rule_tag;
      item.querySelector('[data-rule-dns-route-target]').textContent = route;
      item.querySelector('[data-rule-dns-route-servers]').textContent = row.upstream.trim() || 'Не указаны';
      item.querySelector('[data-rule-dns-route-group]').hidden = !transports;
      item.querySelector('[data-rule-dns-route-transports]').textContent = transports;
      item.querySelector('[data-rule-dns-route-selection]').hidden = !group;
      const tag = item.querySelector('[data-rule-dns-route-tag]');
      tag.hidden = !group;
      tag.textContent = group ? `Служебный тег: ${current.outbound_tag}` : '';
    };
    const endEdit = () => {
      ruleDnsEditor = null;
      renderRuleDns(data);
      (list.children[index]?.querySelector('[data-rule-dns-edit]') || add).focus();
    };
    select.onchange = resolver.oninput = update;
    save.onclick = () => {
      ruleDnsDraft[index] = { ...row, upstream: row.upstream.trim() };
      endEdit();
    };
    const cancel = item.querySelector('[data-rule-dns-cancel]');
    cancel.disabled = locked;
    cancel.onclick = endEdit;
    update();
    editor.appendChild(item);
  }

  function renderDnsFields(data) {
    const upstreams = $(DOM.upstreams);
    const local = $(DOM.local);
    if (upstreams && !upstreams.dataset.touched) {
      upstreams.value = ((data && data.upstreams) || []).join(', ');
    }
    if (local && !local.dataset.touched) {
      local.value = ((data && data.local_resolvers) || []).join(', ');
    }
    const firmware = $(DOM.firmware);
    // Умолчание — включено: без резолвера прошивки домашние имена молча
    // уходят в туннель. Ответ статуса эту настройку всегда несёт.
    if (firmware && !firmware.dataset.touched) {
      firmware.checked = !(data && data.use_firmware_resolver === false);
    }
    if (upstreams) upstreams.disabled = busy || fieldsLocked;
    if (local) local.disabled = busy || fieldsLocked;
    if (firmware) firmware.disabled = busy || fieldsLocked;

    const zones = $(DOM.zones);
    const zonesRow = $(DOM.zonesRow);
    // Зоны имеют смысл, пока на них кто-то отвечает: прошивка или свой резолвер.
    const hasLocal = !!(local && String(local.value || '').trim())
      || !!(firmware && firmware.checked);
    if (zonesRow) zonesRow.classList.toggle('hidden', !hasLocal);
    if (zones) {
      if (!zones.dataset.touched) {
        const list = (data && data.local_domains) || (data && data.default_local_domains) || [];
        zones.value = list.join(', ');
      }
      zones.disabled = busy || fieldsLocked;
    }
    if (hasLocal) renderZonePresets();

    const direct = $(DOM.direct);
    if (direct && !direct.dataset.touched) {
      direct.value = ((data && data.direct_resolvers) || []).join(', ');
    }
    if (direct) direct.disabled = busy || fieldsLocked;

    const directZones = $(DOM.directZones);
    const directZonesRow = $(DOM.directZonesRow);
    if (directZones) {
      if (!directZones.dataset.touched) {
        directZones.value = ((data && data.direct_domains) || []).join(', ');
      }
      directZones.disabled = busy || fieldsLocked;
    }
    // Like the zone list above: the domains matter only once a resolver is
    // named, so the field appears together with one. Но пока в списке что-то
    // лежит, прятать его нельзя: иначе после очистки адресов домены остаются
    // на экране невидимыми, стереть их нечем, а сервер требует убрать обе
    // половины сразу.
    const hasDirect = !!(direct && String(direct.value || '').trim());
    const directHasDomains = !!(directZones && String(directZones.value || '').trim());
    if (directZonesRow) directZonesRow.classList.toggle('hidden', !hasDirect && !directHasDomains);
    const hosts = $(DOM.hosts);
    if (hosts) {
      if (!hosts.dataset.touched) hosts.value = hostsText(data && data.hosts);
      hosts.disabled = busy || fieldsLocked;
    }
    const hostsOn = $(DOM.hostsOn);
    if (hostsOn) {
      if (!hostsOn.dataset.touched) hostsOn.checked = !!(data && data.hosts_enabled);
      hostsOn.disabled = busy || fieldsLocked;
    }
    const remote = $(DOM.remote);
    if (remote) {
      if (!remote.dataset.touched) remote.checked = !!(data && data.upstreams_remote);
      remote.disabled = busy || fieldsLocked;
    }
    if (!capturedTouched) capturedMacs = ((data && data.capture_macs) || []).slice();
    const pass = $(DOM.pass);
    const passRow = $(DOM.passRow);
    const passNode = $(DOM.passNode);
    if (pass) {
      if (!pass.dataset.touched) pass.checked = !!(data && data.pass_non_ip);
      pass.disabled = busy || fieldsLocked;
    }
    // The node matters only while the switch is on, so it appears with it.
    const passOn = !!(pass && pass.checked);
    const missingPassNode = !!(data && data.pass_non_ip_missing);
    const passApplied = !!(data && (data.enabled || data.can_disable || data.can_resync));
    if (passRow) passRow.classList.toggle('hidden', !passOn);
    if (passNode) {
      const options = ((data && data.pass_non_ip_options) || []).slice();
      const wanted = passNode.dataset.touched
        ? passNode.value
        : ((data && data.pass_non_ip_node) || '');
      if (missingPassNode) {
        if (!passApplied) options.unshift('');
        else if (wanted && !options.includes(wanted)) options.unshift(wanted);
      }
      const same = JSON.stringify(options) === (passNode.dataset.options || '');
      if (!same) {
        passNode.dataset.options = JSON.stringify(options);
        passNode.innerHTML = '';
        options.forEach((tag) => {
          const option = document.createElement('option');
          option.value = tag;
          option.textContent = tag || 'Автоматически из выбранного маршрута';
          passNode.appendChild(option);
        });
      }
      if (wanted && options.indexOf(wanted) >= 0) passNode.value = wanted;
      else if (options.length) passNode.value = options[0];
      passNode.disabled = busy || fieldsLocked || !options.length;
    }
    renderPassHealth(passOn ? (missingPassNode
      ? { missing: true, node: data.pass_non_ip_node, applied: passApplied, resync: data.can_resync }
      : (data && data.pass_non_ip_health)) : null);
    const fromRules = $(DOM.directFromRules);
    if (fromRules) {
      // Nothing to offer when no rule of the user's own goes out directly.
      const offered = (data && data.direct_rule_domains) || [];
      fromRules.disabled = busy || fieldsLocked || !offered.length;
      fromRules.title = offered.length
        ? `Подставит домены из ваших правил: ${offered.join(', ')}`
        : 'В правилах роутинга нет доменов, ведущих напрямую';
    }
    const directClear = $(DOM.directClear);
    if (directClear) {
      // Чистить нечего, пока обе половины пусты.
      directClear.disabled = busy || fieldsLocked || (!hasDirect && !directHasDomains);
    }
    renderLocalHint(data);
  }

  // Адрес резолвера прошивки панель находит сама: порт равен 41100 плюс номер
  // по порядку создания политик доступа и уезжает вместе с ними. Человеку
  // остаётся видеть, что именно нашлось, — и узнать, если нашлось не то, что
  // записано в конфигурации: до часовой самопочинки домашние имена молчат.
  function renderLocalHint(data) {
    const row = $(DOM.localHint);
    const text = $(DOM.localHintText);
    const firmware = $(DOM.firmware);
    if (!row || !text) return;
    if (firmware && !firmware.checked) {
      row.classList.add('hidden');
      return;
    }
    const found = (data && data.firmware_resolvers) || [];
    const applied = (data && data.firmware_resolvers_applied) || [];
    row.classList.remove('hidden');
    let warn = false;
    if (!found.length) {
      warn = true;
      text.textContent = 'Панель не нашла, на каком адресе прошивка отвечает на домашние имена — имя роутера и имена устройств из DHCP. Пока адреса нет, по имени они не откроются. Обычно это временно: откройте окно ещё раз через минуту. Если в сети есть свой DNS (Pi-hole, контроллер домена), укажите его ниже в «Свои локальные DNS».';
    } else if (data && data.enabled && !applied.length) {
      // Найден, но в конфигурацию не попал: его адрес занят группой «мимо
      // туннеля» — панель уступает явной настройке, и молчать об этом нельзя.
      warn = true;
      text.textContent = `Резолвер прошивки не задействован: адрес ${found.join(', ')} уже занят в группе «DNS для доменов мимо туннеля».`;
    } else if (applied.length && !applied.some((item) => found.indexOf(item) >= 0)) {
      warn = true;
      text.textContent = `Записанный адрес прошивка больше не слушает. Она отвечает на ${found.join(', ')} — панель переключится сама в течение часа.`;
    } else if (applied.length) {
      // Найденных бывает несколько — по одному на политику доступа, — а
      // спрашивается один: Xray опрашивает список по очереди, и лишние адреса
      // добавляют только ожидание на именах, которых в сети нет.
      const rest = found.filter((item) => applied.indexOf(item) < 0);
      text.textContent = rest.length
        ? `Запросы идут на ${applied.join(', ')}; прошивка отвечает также на ${rest.join(', ')}.`
        : `Запросы идут на ${applied.join(', ')}.`;
    } else {
      text.textContent = `Прошивка отвечает на ${found.join(', ')}.`;
    }
    row.classList.toggle('routing-dns-over-vless-local-hint--warn', warn);
  }

  // Выключение области — явное действие. Чистим обе половины разом: сервер
  // принимает только пустую пару, а по одному полю пользователь до сих пор
  // упирался в «укажите и адреса DNS, и список доменов».
  function clearDirectZone() {
    const direct = $(DOM.direct);
    const directZones = $(DOM.directZones);
    // Без метки «поле трогали» следующий рендер подставит прежние значения.
    if (direct) {
      direct.value = '';
      direct.dataset.touched = '1';
    }
    if (directZones) {
      directZones.value = '';
      directZones.dataset.touched = '1';
    }
    if (status) renderDnsFields(status);
    renderZoneSummaries(status);
  }

  // Записи приходят объектом, как их читает ядро; в окне — по строке на имя.
  function hostsText(value) {
    if (!value || typeof value !== 'object') return '';
    return Object.keys(value).map((name) => {
      const answer = value[name];
      return `${name} = ${Array.isArray(answer) ? answer.join(', ') : answer}`;
    }).join('\n');
  }

  function hostsCount() {
    const field = $(DOM.hosts);
    return String((field && field.value) || '')
      .split('\n')
      .filter((line) => line.trim() && !line.trim().startsWith('#'))
      .length;
  }

  function passHealthMoment(seconds) {
    const value = Number(seconds);
    if (!Number.isFinite(value) || value <= 0) return '';
    try {
      return new Date(value * 1000).toLocaleString('ru-RU', {
        day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit',
      });
    } catch (error) {
      return '';
    }
  }

  /* Как живётся тем типам записей, что едут одним узлом.
   *
   * Проба сторожа спрашивает A, на который встроенный DNS отвечает сам, — то
   * есть отказ этого узла в остальном окне выглядит как полное здоровье.
   * Строка ниже — единственное место, где такой частичный отказ виден.
   */
  function renderPassHealth(health) {
    const line = $(DOM.passHealth);
    if (!line) return;
    if (!health) {
      line.classList.add('hidden');
      line.textContent = '';
      return;
    }
    line.classList.remove('hidden');
    const node = String(health.node || '').trim();
    const from = String(health.switched_from || '').trim();
    if (health.missing) {
      line.dataset.state = 'dropped';
      const next = health.resync
        ? 'Нажмите «Проверить снова», чтобы восстановить маршрут.'
        : (health.applied
          ? 'Чтобы выбрать другой узел, отключите защиту.'
          : 'При включении панель использует узел из текущего маршрута.');
      line.textContent = `Узел ${node} недоступен в выбранном маршруте. ${next}`;
      return;
    }
    if (health.exhausted) {
      line.dataset.state = 'failed';
      line.textContent = 'Прочие типы записей не проходят: ни один узел маршрута на них не отвечает. '
        + 'A и AAAA идут обычным путём — отказ частичный. Панель больше не переключает узлы сама.';
      return;
    }
    if (health.ok) {
      const when = passHealthMoment(health.checked_at);
      line.dataset.state = 'kept';
      line.textContent = when
        ? `Прочие типы записей проходят через ${node}. Проверено ${when}.`
        : `Прочие типы записей проходят через ${node}.`;
      return;
    }
    line.dataset.state = 'dropped';
    if (from) {
      const when = passHealthMoment(health.switched_at);
      line.textContent = when
        ? `Прочие типы записей переведены на ${node}: узел ${from} на них не отвечал. Переключено ${when}.`
        : `Прочие типы записей переведены на ${node}: узел ${from} на них не отвечал.`;
      return;
    }
    line.textContent = `Прочие типы записей не получили ответ через ${node}; сторож проверит ещё раз.`;
  }

  function renderFallback(candidate, multi, wanted) {
    const line = $(DOM.fallback);
    if (!line) return;
    if (multi) {
      line.classList.remove('hidden');
      const list = (wanted || []);
      if (list.length > 1) {
        line.dataset.state = 'kept';
        // Тот же язык, что и у причины с сервера: что произойдёт, а не что
        // панель собрала в конфигурации.
        line.textContent = `Выбрано ${list.length}: ${list.join(', ')}. Панель распределит DNS-запросы между ними. Если откажут все разом, DNS перестанет отвечать: запасного пути в обход VPN здесь нет — по нему запросы ушли бы к провайдеру. ${guardRescueNote(status)}`;
      } else if (list.length === 1) {
        // One proxy is not a balancer: be honest instead of promising one.
        line.dataset.state = 'dropped';
        line.textContent = `Выбран один прокси (${list[0]}) — балансировки не будет. Отметьте ещё хотя бы один.`;
      } else {
        line.dataset.state = 'dropped';
        line.textContent = 'Отметьте хотя бы два прокси, между которыми балансировать DNS.';
      }
      return;
    }
    const plan = candidate && candidate.fallback;
    const show = !!(plan && plan.tag);
    line.classList.toggle('hidden', !show);
    if (!show) {
      line.textContent = '';
      return;
    }
    line.dataset.state = plan.kept ? 'kept' : 'dropped';
    // Причина приходит с сервера целой фразой и печатается как есть. Прежняя
    // обёртка вокруг неё говорила языком конфигурации: читателю надо было знать,
    // что такое fallbackTag и что панель клонирует его балансировщик.
    line.textContent = plan.reason || '';
  }

  // Про сторожа оба окна — это и окно DNS Mihomo — говорят одними и теми же
  // словами: сторож у защит общий, и разные формулировки для разных ядер
  // читались как разные механизмы. Тексты живут в features/dns_guard_text.js.

  // Ядро определяет всё содержание карточки: DNS-over-VLESS собирает фрагмент
  // именно для Xray, а у Mihomo свой защищённый DNS в отдельном окне. Пока
  // тексты были написаны только про Xray, при активном Mihomo карточка
  // объясняла происходящее неверно.
  const CORE_NAMES = { xray: 'Xray', mihomo: 'Mihomo' };

  function coreOf(data) {
    return String((data && data.active_core) || '').toLowerCase();
  }

  function coreName(core) {
    return CORE_NAMES[core] || '';
  }

  function coreUnavailable(core) {
    return !core || core === 'unknown';
  }

  function xrayInstalled(data) {
    const available = data && data.available_cores;
    // Older backends did not send the installed-core list.  The card itself
    // is rendered only on Xray installations, so absence of the field keeps
    // the compatible, truthful default.
    return !Array.isArray(available) || available.indexOf('xray') !== -1;
  }

  function rollbackCopy() {
    if (!rollbackStatus) return null;
    if (rollbackStatus.phase === 'restored') {
      const featureResult = rollbackStatus.restoredEnabled
        ? 'DNS-over-VLESS остался включён — сохранено состояние до неудачной операции.'
        : 'DNS-over-VLESS остался выключен — исправьте исходную ошибку и повторите включение.';
      return {
        title: 'Откат завершён — Xray снова работает',
        lead: `Панель восстановила предыдущую конфигурацию и уже видит работающий процесс Xray. ${featureResult}`,
        badge: 'Откат завершён',
        state: 'enabled',
        summary: 'предыдущая конфигурация возвращена, Xray снова работает',
        text: 'Состояние подтвердилось автоматически. Дополнительный перезапуск или переустановка ядра не нужны.',
      };
    }
    if (rollbackStatus.phase === 'failed') {
      return {
        title: 'Конфигурация восстановлена, но Xray не запустился',
        lead: 'Панель вернула предыдущие настройки и 15 секунд проверяла запуск Xray, но процесс так и не появился. Откройте состояние XKeen и журнал ошибок Xray.',
        badge: 'Проверьте Xray',
        state: 'blocked',
        summary: 'откат выполнен, но процесс Xray не появился',
        text: 'Это уже не краткий момент перезапуска: автоматическая проверка завершилась. Запустите или перезапустите XKeen и посмотрите error.log Xray.',
      };
    }
    const elapsed = Math.max(0, Math.floor((Date.now() - rollbackStatus.startedAt) / 1000));
    return {
      title: 'Откат выполнен — проверяем запуск Xray',
      lead: `Предыдущая конфигурация уже восстановлена. После перезапуска процесс Xray может появиться с задержкой — карточка обновляется автоматически${elapsed ? ` · ${elapsed} с` : ''}. Ничего нажимать не нужно.`,
      badge: 'Проверяем Xray',
      state: 'blocked',
      summary: 'конфигурация восстановлена, ждём подтверждения запуска Xray',
      text: 'Краткая пауза после перезапуска не считается ошибкой. Панель проверяет Xray каждую секунду и сама покажет итог.',
    };
  }

  const MIHOMO_HINT = 'У Mihomo свой защищённый DNS — кнопка «DNS» на вкладке Mihomo.';

  function renderLead(data) {
    const title = $(DOM.leadTitle);
    const text = $(DOM.leadText);
    if (!title || !text) return;
    const rollback = rollbackCopy();
    if (rollback) {
      title.textContent = rollback.title;
      text.textContent = rollback.lead;
      return;
    }
    const core = coreOf(data);
    if (core === 'xray') {
      title.textContent = 'DNS через защищённый туннель Xray';
      text.textContent = 'Панель подготовит DNS-фрагмент и служебные правила, затем включит перехват DNS в Keenetic.';
      return;
    }
    if (core === 'mihomo') {
      // Единственное осмысленное действие при Mihomo — открыть его собственное
      // окно DNS, поэтому заголовок ведёт туда, а не упирается в запрет.
      title.textContent = 'Сейчас работает Mihomo — у него свой защищённый DNS';
      text.textContent = 'Настраивается он кнопкой «DNS» на вкладке Mihomo и прячет запросы так же. Это окно настраивает DNS-over-VLESS для ядра Xray, поэтому включение здесь доступно, только когда активно оно.';
      return;
    }
    if (coreUnavailable(core)) {
      const installed = xrayInstalled(data);
      title.textContent = installed ? 'Xray сейчас не работает' : 'Xray не установлен';
      text.textContent = installed
        ? 'Панель не видит запущенный процесс Xray. Если XKeen только что перезапускали, обновите окно через несколько секунд; иначе проверьте состояние XKeen и журнал ошибок Xray.'
        : 'Панель не нашла установленное ядро Xray. Установите Xray, затем снова откройте это окно.';
      return;
    }
    title.textContent = `Сейчас работает ядро ${core}`;
    text.textContent = 'Это окно настраивает DNS-over-VLESS для ядра Xray. Переключите активное ядро на Xray, чтобы включить его здесь.';
  }

  // Каждому состоянию — короткая расшифровка рядом с бейджем и объяснение
  // обычными словами: что сейчас происходит с DNS и что делать дальше.
  function describeState(data, flags) {
    const rollback = rollbackCopy();
    if (rollback) return rollback;
    const core = coreOf(data);
    const unavailable = coreUnavailable(core);
    const installed = xrayInstalled(data);
    // ``unknown`` means that pidof found no running core.  It is not the name
    // of another core and must never reach the "Нужно ядро Xray" branch.
    const otherCore = !unavailable && core !== 'xray' ? coreName(core) || core : '';
    // Ручная правка оставляет настройку и «неполной», но говорить о прерванной
    // операции тут неправда: что именно изменено, перечислено в списке ниже.
    // Ветка первая: правка бывает и во включённой защите (например, в правиле
    // своих резолверов), и тогда обычное «Отключить» сервер всё равно отклонит.
    if (data && data.tampered) {
      return {
        badge: 'Изменено вручную',
        state: 'blocked',
        summary: 'служебную настройку правили вне панели',
        text: 'Панель нашла свои объекты, но в них есть то, чего она сама не пишет. Чужие правки панель не трогает, поэтому включить или отключить защиту обычным способом сейчас нельзя. Исправьте то, что перечислено ниже, и нажмите «Проверить снова». Если разбираться не хочется — «Выключить и удалить правки» уберёт служебную настройку целиком и вернёт DNS роутеру.',
      };
    }
    if (flags.enabled && unavailable) {
      return {
        badge: installed ? 'Xray не запущен' : 'Нужно ядро Xray',
        state: 'blocked',
        summary: installed
          ? 'защита настроена, но работающий процесс Xray не обнаружен'
          : 'защита настроена, но ядро Xray не установлено',
        text: installed
          ? 'Служебная конфигурация сохранена, однако процесс Xray сейчас не найден и DNS через туннель не отвечает. Переустанавливать ядро не нужно: проверьте состояние XKeen и журнал ошибок Xray. Сторож вернёт DNS роутеру, если сбой сохранится. Ждать его не обязательно: кнопка ниже снимет настройку DNS-over-VLESS, а вместе с ней уйдёт и фрагмент, из-за которого ядро может не подниматься.'
          : 'Служебная конфигурация сохранена, однако ядро Xray не установлено и DNS через туннель не отвечает. Установите Xray; сторож вернёт DNS роутеру, если сбой сохранится.',
      };
    }
    if (flags.enabled && otherCore) {
      return {
        badge: 'Не действует',
        state: 'blocked',
        summary: `служебная конфигурация на месте, но активно ядро ${otherCore}`,
        text: `DNS-фрагмент и правила Xray сохранены, но работают они только под Xray, а сейчас активно ядро ${otherCore} — через туннель запросы не идут. Порт 53 при этом остаётся отданным Xray, поэтому имена могут вообще не разрешаться: сторож заметит это и вернёт DNS прошивке. Верните активным ядром Xray либо отключите настройку здесь.`,
      };
    }
    if (data && (data.can_resync || data.route_drift
        || (data.pass_non_ip_missing && (flags.enabled || flags.canDisable)))) {
      return {
        badge: 'Требуется проверка',
        state: 'blocked',
        summary: 'состав маршрута DNS изменился',
        text: data.can_resync
          ? 'После удаления узла служебный маршрут сохранил прежние ссылки. Нажмите «Проверить снова»: панель обновит маршрут, проверит конфигурацию Xray и ответ DNS. При ошибке изменения будут отменены.'
          : 'Служебный маршрут не совпадает с выбранным источником. Проверьте маршрут и доступные узлы; при необходимости выключите и включите DNS-over-VLESS.',
      };
    }
    if (flags.enabled) {
      if (data.rule_dns_drift) {
        return {
          badge: 'Требуется проверка',
          state: 'blocked',
          summary: 'привязки DNS расходятся с правилами Xray',
          text: data.rule_dns_drift,
        };
      }
      return {
        badge: 'Включено',
        state: 'enabled',
        summary: 'служебная конфигурация и настройка роутера согласованы',
        text: 'DNS-запросы всей сети уходят внутрь туннеля Xray: провайдер видит только зашифрованное соединение, а не список сайтов. Порт 53 обслуживает Xray, штатный резолвер роутера выключен.',
      };
    }
    if (flags.released) {
      // Сторож у обеих защит один, поэтому и бейдж, и первая фраза здесь те же,
      // что в окне DNS Mihomo: сначала общее «сторож вернул DNS роутеру» с его
      // собственной причиной, а уже потом — что делать именно с этой защитой.
      const back = otherCore
        // Сторож не перезапускает ядро, которое сменили намеренно: он сразу
        // отдаёт DNS прошивке и снимает служебную конфигурацию.
        ? ` Служебный DNS-фрагмент и правила Xray удалены; включить DNS-over-VLESS заново можно, вернув активным ядром Xray вместо ${otherCore}.`
        : ' Служебный DNS-фрагмент и правила Xray удалены; включите защиту заново, когда разберётесь, почему ядро перестало отвечать.';
      return {
        badge: GUARD_RELEASED_BADGE,
        state: 'blocked',
        summary: guardReleaseSummary(),
        text: `${guardReleaseText(data)}${back}`,
      };
    }
    if (unavailable) {
      return {
        badge: installed ? 'Xray не запущен' : 'Нужно ядро Xray',
        state: 'blocked',
        summary: installed ? 'работающий процесс Xray не обнаружен' : 'ядро Xray не установлено',
        text: installed
          ? 'Xray установлен, но панель сейчас не видит его работающий процесс. Переустанавливать ядро не нужно: если перезапуск только что выполнялся, обновите окно через несколько секунд; иначе проверьте состояние XKeen и журнал ошибок Xray.'
          : 'Панель не нашла установленное ядро Xray. Установите его и повторите проверку.',
      };
    }
    if (otherCore) {
      return {
        badge: 'Нужно ядро Xray',
        state: 'blocked',
        summary: `сейчас активно ядро ${otherCore}`,
        text: `Это окно готовит DNS-фрагмент и правила маршрутизации для Xray, поэтому с активным ядром ${otherCore} включать здесь нечего — свой защищённый DNS у него настраивается отдельно. Имена сейчас разрешает штатный резолвер роутера. Переключите активное ядро на Xray, чтобы включить DNS-over-VLESS.`,
      };
    }
    if (data && data.partial) {
      return {
        badge: 'Нужно восстановить',
        state: 'blocked',
        summary: 'осталась неполная настройка от прерванной операции',
        text: 'Часть служебных объектов на месте, часть — нет, и в таком виде DNS через туннель не работает. Кнопка ниже удалит только то, что создавала панель, и вернёт разрешение имён роутеру.',
      };
    }
    if (data && data.prepared) {
      return {
        badge: 'Нужно восстановить',
        state: 'blocked',
        summary: 'конфигурация Xray готова, но перехват DNS на роутере не включён',
        text: 'Запросы пока идут мимо туннеля. Включите ещё раз, чтобы панель довела настройку до конца, или отключите — тогда служебная конфигурация будет удалена.',
      };
    }
    if (flags.blocked) {
      return {
        badge: 'Требует внимания',
        state: 'blocked',
        summary: 'найден конфликт: занятый порт, чужой DNS-блок или своё правило на 53',
        text: 'Включение остановлено, чтобы не сломать уже настроенную маршрутизацию. Что именно мешает — в списке ниже; после того как уберёте конфликт, проверка пройдёт сама.',
      };
    }
    return {
      badge: 'Готово',
      state: 'ready',
      summary: 'конфигурация совместима, можно включать',
      text: 'Сейчас имена разрешает штатный резолвер роутера, и провайдер видит, к каким доменам обращается сеть. При включении панель проверит конфигурацию во временном каталоге, сохранит снимок и протестирует DNS: если что-то пойдёт не так, всё вернётся как было.',
    };
  }

  function plural(count, one, few, many) {
    const mod100 = count % 100;
    if (mod100 >= 11 && mod100 <= 14) return many;
    const mod10 = count % 10;
    if (mod10 === 1) return one;
    if (mod10 >= 2 && mod10 <= 4) return few;
    return many;
  }

  // Сводка нужна ровно для того, чтобы свёрнутое не значило «спрятанное»:
  // по шапкам должно читаться состояние всего окна, без раскрытия зон.
  // Возвращаем и тон: незаполненную обязательную зону видно по цвету, не
  // раскрывая её.
  function zoneSummary(zone, data) {
    if (zone === 'route') {
      if (!chosenTargets.length) return { text: 'маршрут не выбран', tone: 'warn' };
      return { text: chosenTargets.length === 1 ? chosenTargets[0] : `${chosenTargets.length} прокси` };
    }
    if (zone === 'servers') {
      const list = parseZones((($(DOM.upstreams) || {}).value) || '');
      if (!list.length) return { text: 'не указаны', tone: 'warn' };
      const count = `${list.length} ${plural(list.length, 'сервер', 'сервера', 'серверов')}`;
      const over = serversOverLimit(data);
      if (over) return { text: `${count}, панель пишет до ${over.max}`, tone: 'warn' };
      return { text: count };
    }
    if (zone === 'home') {
      const firmware = $(DOM.firmware);
      // Считаем по окну, а не по ответу сервера: сводка обязана меняться
      // вместе с галочкой, ещё до применения.
      const firmwareOn = firmware
        ? !!firmware.checked
        : !(data && data.use_firmware_resolver === false);
      const own = parseZones(($(DOM.local) || {}).value || '');
      // Галочка без найденной прошивки — не настройка, а пустое обещание:
      // отвечать на домашние имена в этом случае некому.
      const firmwareLive = firmwareOn && !!((data && data.firmware_resolvers) || []).length;
      if (!firmwareLive && !own.length) {
        // Сводка говорит о последствии, а не о внутренностях: что такое
        // «резолвер прошивки», человеку знать не обязательно.
        return {
          text: firmwareOn ? 'домашние имена не разрешаются' : 'домашние имена уходят в туннель',
          tone: 'warn',
        };
      }
      const zones = parseZones(($(DOM.zones) || {}).value || '');
      const parts = [];
      if (firmwareLive) parts.push('прошивка');
      if (own.length) parts.push(`${own.length} ${plural(own.length, 'свой', 'своих', 'своих')}`);
      return { text: `${parts.join(' + ')} · ${zones.length} зон` };
    }
    if (zone === 'direct') {
      const list = (data && data.direct_resolvers) || [];
      if (!list.length) return { text: 'не настроены' };
      const domains = (data && data.direct_domains) || [];
      return { text: `${list.length} резолвер(ов) · ${domains.length} доменов` };
    }
    if (zone === 'hosts') {
      const count = hostsCount();
      if (!count) return { text: 'не используется' };
      const text = `${count} ${plural(count, 'запись', 'записи', 'записей')}`;
      const on = $(DOM.hostsOn);
      return { text: on && !on.checked ? `выключено · ${text}` : text };
    }
    if (zone === 'records') {
      if (!$(DOM.pass)?.checked) return { text: 'выключено' };
      const node = $(DOM.passNode)?.value;
      return { text: node ? `включено · узел ${node}` : 'включено · узел из маршрута' };
    }
    if (zone === 'devices') {
      // Список устройств приходит отдельным запросом и позже остального:
      // берём его из последнего ответа, а не из строки под шапкой, — она
      // длинная и в шапку не помещается.
      if (!lastClients) return { text: 'проверяем…' };
      if (lastClients.available === false) return { text: 'проверить не удалось', tone: 'warn' };
      const counts = lastClients.counts || {};
      const total = counts.total || 0;
      if (!total) return { text: 'устройств не видно' };
      const reaches = (counts.reaches || 0) + (data?.enabled ? 0
        : (lastClients.clients || []).filter(plannedCapture).length);
      const coverage = reaches === total ? `все ${total}` : `${reaches} из ${total}`;
      return { text: data?.enabled ? coverage : `${coverage} после включения` };
    }
    return { text: '' };
  }

  const ZONES = '#routing-dns-over-vless-modal .xk-dns-zone';

  // Окно открывается компактным: все зоны свёрнуты, а что в них — видно по
  // сводкам в шапках. Окно живёт в разметке страницы и между открытиями не
  // пересоздаётся, поэтому сворачиваем сами, а не атрибутом open в шаблоне.
  function collapseZones() {
    const list = document.querySelectorAll(ZONES);
    for (let i = 0; i < list.length; i += 1) {
      list[i].open = false;
      delete list[i].dataset.autoOpen;
    }
  }

  // В две колонки список устройств заметно выше формы напротив: разворачиваем
  // вместе с ним и обязательные зоны, чтобы колонки не разъезжались. Связь
  // односторонняя — обязательные зоны список устройств не трогают.
  function syncRequiredZones(open) {
    const content = document.querySelector('#routing-dns-over-vless-modal .modal-content');
    if (!content || content.dataset.dnsLayout !== 'split') return;
    // Сама зона устройств тоже обязательная, но она здесь ведущая: тянуть
    // её за собой означало бы открывать то, что человек только что закрыл.
    const list = document.querySelectorAll(`${ZONES}[data-required="1"]:not([data-zone="devices"])`);
    for (let i = 0; i < list.length; i += 1) {
      const zone = list[i];
      // Зона маршрута прячется при включённой функции — разворачивать нечего.
      if (zone.classList.contains('hidden')) continue;
      if (open) {
        if (!zone.open) {
          zone.open = true;
          zone.dataset.autoOpen = '1';
        }
      } else if (zone.dataset.autoOpen === '1') {
        zone.open = false;
        delete zone.dataset.autoOpen;
      }
    }
  }

  function wireZones() {
    const devices = document.querySelector(`${ZONES}[data-zone="devices"]`);
    if (devices) devices.addEventListener('toggle', () => syncRequiredZones(devices.open));
    const required = document.querySelectorAll(`${ZONES}[data-required="1"]`);
    for (let i = 0; i < required.length; i += 1) {
      const zone = required[i];
      const head = zone.querySelector('.xk-dns-zone-head');
      // Зону, которую человек открыл или закрыл сам, автоматика больше не
      // трогает: событие toggle приходит отложенно и своё от чужого не
      // отличает, а клик по шапке — всегда чужой.
      if (head) head.addEventListener('click', () => { delete zone.dataset.autoOpen; });
    }
  }

  // Метка обязательной зоны — светофор состояния, а не ярлык.
  //   синяя  — делать нечего: ещё не применено, либо всё и так в порядке;
  //   зелёная — применено и работает целиком;
  //   оранжевая — применено, но не полностью: сюда надо посмотреть.
  // Слово меняется вместе с цветом: на один цвет полагаться нельзя, да и
  // зелёное «обязательно» читалось бы странно.
  function zoneMark(zone, data) {
    const applied = !!(data && data.enabled);
    // Служебный фрагмент записан не целиком -- например, включение оборвалось.
    const half = !!(data && data.partial);
    // Правку вручную метка показывает у той зоны, к которой она относится.
    if (handEdited(data, zone)) return { text: 'изменено вручную', state: 'warn' };
    if (zone === 'route') {
      if (!applied) return { text: 'обязательно', state: 'todo' };
      // Состав исходного балансировщика разошёлся с применённым: маршрут
      // стоит, но ведёт не туда, куда думает человек.
      if (data.route_drift) return { text: 'состав разошёлся', state: 'warn' };
      if (half) return { text: 'применено не целиком', state: 'warn' };
      return { text: 'маршрут применён', state: 'done' };
    }
    if (zone === 'servers') {
      if (!applied) return { text: 'обязательно', state: 'todo' };
      if (half) return { text: 'применено не целиком', state: 'warn' };
      // Работает как есть, но при следующем включении столько не запишется:
      // метка сразу говорит, сколько убрать.
      const over = serversOverLimit(data);
      if (over) return { text: `${over.extra} ${plural(over.extra, 'лишний', 'лишних', 'лишних')}`, state: 'warn' };
      return { text: 'серверы применены', state: 'done' };
    }
    if (zone === 'devices') {
      // Эта зона не ждёт применения: устройства, сидящие в политике доступа,
      // видно сразу, и решить по ним нужно до включения, а не после.
      if (!lastClients || lastClients.available === false) return { text: 'обязательно', state: 'todo' };
      const warning = deviceWarning(lastClients, applied);
      if (warning) return { text: warning, state: 'warn' };
      // «Определить не удалось» -- это не «всё хорошо»: зелёным не обещаем.
      if ((lastClients.clients || []).some((item) => item.verdict === 'unknown')) {
        return { text: 'обязательно', state: 'todo' };
      }
      if (!applied) return { text: 'обязательно', state: 'todo' };
      return { text: 'все пользуются', state: 'done' };
    }
    return null;
  }

  function plannedCapture(item) {
    return item.verdict === 'intercepted' && item.can_capture && capturedMacs.includes(item.mac);
  }

  function deviceWarning(data, applied) {
    const clients = data.clients || [];
    if (applied && clients.some((item) => item.captured && item.verdict !== 'reaches')) return 'правило не действует';
    if (clients.some((item) => item.verdict === 'intercepted' && !(applied ? item.captured : plannedCapture(item)))) {
      return 'есть кого добавить';
    }
    return '';
  }

  function renderDots() {
    const state = baseDotState === 'enabled' && clientWarning ? 'blocked' : baseDotState;
    [DOM.dot, DOM.toolbarDot].forEach((id) => {
      const dot = $(id);
      if (dot) dot.dataset.state = state;
    });
  }

  // Лишние серверы: строка в списке справа и пояснение под полем. Поле
  // заполняет renderDnsFields, поэтому зовётся после него.
  function renderOverLimit(data) {
    const hint = $(DOM.upstreamsOver);
    const over = (data && data.enabled) ? serversOverLimit(data) : null;
    if (hint) {
      hint.classList.toggle('hidden', !over);
      hint.textContent = over
        ? `В служебном файле ${over.count} ${plural(over.count, 'сервер', 'сервера', 'серверов')} — это вписано вручную. Xray работает с ними как есть, панель ничего не трогает. Панель сама записывает не больше ${over.max}: при следующем включении сократите список, иначе включение не пройдёт.`
        : '';
    }
    if (over) {
      addDetail(`В списке DNS-серверов ${over.count} ${plural(over.count, 'адрес', 'адреса', 'адресов')}, панель записывает до ${over.max}. Сейчас всё работает; лишние понадобится убрать перед следующим включением.`, 'warn');
    }
  }

  function handEdited(data, zone) {
    if (!data || !data.tampered) return false;
    return (data.tamper_details || []).some((item) => item && item.zone === zone);
  }

  // Серверов в поле больше, чем панель запишет. Бывает, только когда их
  // дописали в служебный файл руками: окно читает такой файл своим.
  function serversOverLimit(data) {
    const max = Number(data && data.max_upstreams) || 0;
    if (!max) return null;
    const count = parseZones((($(DOM.upstreams) || {}).value) || '').length;
    return count > max ? { count, max, extra: count - max } : null;
  }

  function renderZoneMarks(data) {
    const marks = document.querySelectorAll('[data-zone-req]');
    for (let i = 0; i < marks.length; i += 1) {
      const mark = marks[i];
      const info = zoneMark(mark.dataset.zoneReq, data);
      if (!info) continue;
      mark.textContent = info.text;
      mark.dataset.state = info.state;
      const zone = mark.closest ? mark.closest('.xk-dns-zone') : null;
      if (zone) zone.dataset.reqState = info.state;
    }
  }

  function renderZoneSummaries(data) {
    const slots = document.querySelectorAll('[data-zone-sum]');
    for (let i = 0; i < slots.length; i += 1) {
      const slot = slots[i];
      const info = zoneSummary(slot.dataset.zoneSum, data) || {};
      slot.textContent = info.text || '';
      if (info.tone) slot.dataset.tone = info.tone;
      else delete slot.dataset.tone;
    }
    renderZoneMarks(data);
  }

  function render(data) {
    status = data || null;
    const badge = $(DOM.badge);
    const text = $(DOM.status);
    const list = $(DOM.details);
    const apply = $(DOM.apply);
    if (list) list.textContent = '';

    const enabled = !!(data && data.enabled);
    const canDisable = !!(data && data.can_disable);
    const blocked = !enabled && !canDisable && !(data && data.can_enable);
    // An automatic release is not a neutral "ready" state: the protection was
    // switched off by itself and the user has to know.
    const released = !enabled && !!guardRelease(data);
    const info = describeState(data, { enabled, canDisable, blocked, released });
    renderLead(data);
    if (badge) {
      badge.textContent = info.badge;
      badge.dataset.state = info.state;
      // Расшифровка целиком не помещается в бейдж, но нужна для подсказки и
      // для тех, кто читает карточку экранным диктором.
      badge.title = `${info.badge} — ${info.summary}`;
    }
    const rollbackRestored = rollbackStatus && rollbackStatus.phase === 'restored';
    baseDotState = info.state === 'enabled' ? 'enabled' : ((info.state === 'ready' || rollbackRestored) ? 'off' : 'blocked');
    renderDots();
    if (text) {
      text.textContent = '';
      const summary = document.createElement('b');
      summary.className = 'routing-dns-over-vless-status-summary';
      summary.textContent = `${info.badge} — ${info.summary}`;
      const body = document.createElement('span');
      body.className = 'routing-dns-over-vless-status-text';
      body.textContent = info.text;
      text.appendChild(summary);
      text.appendChild(body);
    }

    if (data) {
      const core = coreOf(data);
      if (rollbackStatus) {
        if (rollbackStatus.reason) addDetail(`Причина отката: ${rollbackStatus.reason}`, 'warn');
        addDetail(
          rollbackStatus.phase === 'restored'
            ? 'Xray обнаружен: откатный перезапуск завершён.'
            : (rollbackStatus.phase === 'failed'
              ? 'Xray не обнаружен после 15 секунд автоматической проверки.'
              : 'Проверяем запуск Xray после отката…'),
          rollbackStatus.phase === 'restored' ? 'ok' : 'warn',
        );
      } else {
        addDetail(
          core === 'xray'
            ? 'Активное ядро: Xray — то, что нужно для DNS-over-VLESS.'
            : (core === 'mihomo'
              ? `Активное ядро: Mihomo. Это окно настраивает DNS-over-VLESS для Xray. ${MIHOMO_HINT}`
              : (coreUnavailable(core)
                ? (xrayInstalled(data)
                  ? 'Активное ядро: процесс не обнаружен. Xray установлен, но сейчас не запущен или ещё запускается.'
                  : 'Активное ядро: процесс не обнаружен. Xray не установлен.')
                : `Активное ядро: ${coreName(core) || core}. Это окно настраивает DNS-over-VLESS для Xray.`)),
          core === 'xray' ? 'ok' : 'warn',
        );
      }
      if (data.target && data.target.label) addDetail(`DNS-запросы идут через: ${data.target.label}`, 'ok');
      addDetail(
        data.dns_override === true
          ? 'Перехват DNS на роутере: включён — порт 53 отдан Xray.'
          : (data.dns_override === false
            ? 'Перехват DNS на роутере: выключен — имена разрешает штатный резолвер.'
            : 'Перехват DNS на роутере: определить не удалось.'),
        data.dns_override == null ? 'warn' : 'ok',
      );
      // Сторож следит по файлу состояния, а не по целости объектов: после
      // ручной правки окно уже не зовёт защиту включённой, а он всё ещё
      // проверяет DNS. Сказать тут «сторожить нечего» было бы неправдой.
      const guard = guardNotice(data, enabled || data.guard_watching === true);
      addDetail(guard.text, guard.kind);
      if (data.route_drift) {
        const drift = data.route_drift;
        const was = (drift.managed || []).join(', ') || '—';
        const now = (drift.current || []).join(', ') || '—';
        const parts = [];
        if (was !== now) parts.push(`узлы: было «${was}», стало «${now}»`);
        if ((drift.managed_fallback || '') !== (drift.current_fallback || '')) {
          parts.push(`резерв: было «${drift.managed_fallback || '—'}», стало «${drift.current_fallback || '—'}»`);
        }
        addDetail(`Балансировщик ${drift.source} изменился после включения (${parts.join('; ')}). Переключите DNS-over-VLESS, чтобы обновить маршрут.`, 'warn');
      }
      if (!rollbackStatus && data.tampered) {
        // Вместо общего «изменены вручную» — что именно и где. Остальные
        // препятствия подождут: пока правка на месте, включать всё равно
        // нечего.
        (data.tamper_details || []).forEach((item) => addDetail(item && item.text, 'warn'));
      } else if (!rollbackStatus) {
        (data.blockers || []).forEach((item) => addDetail(item, 'warn'));
      }
    }

    renderRoute(data);
    // Не внутри renderRoute: тот выходит раньше, когда выбор маршрута скрыт,
    // а скрыт он ровно при включённой функции — и тогда окно переставало
    // перечитывать с сервера и отмеченные устройства, и все прочие поля,
    // показывая вместо них то, что осталось в DOM.
    renderDnsFields(data);
    renderRuleDns(data);
    renderOverLimit(data);
    if (discardNote) addDetail(discardNote, 'warn');
    renderZoneSummaries(data);

    if (apply) {
      const waitingForRollback = rollbackStatus && rollbackStatus.phase === 'waiting';
      // With nothing ticked there is no route to build: block the action and let
      // the line under the list say what is missing.
      const needsTarget = routeVisible && !chosenTargets.length;
      // При ручной правке основная кнопка перечитывает состояние: человек
      // исправил файл и хочет увидеть, приняла ли его панель.
      const recheck = !!(data && (data.can_resync || (data.tampered && !canDisable)));
      apply.disabled = waitingForRollback || busy || (!recheck && !enabled && !canDisable && (blocked || needsTarget));
      // «Включить безопасно» на неподходящем ядре обещало бы невозможное.
      const applyCore = coreOf(data);
      const unavailableCore = coreUnavailable(applyCore) && !enabled && !canDisable;
      const wrongCore = !unavailableCore && applyCore !== 'xray' && !enabled && !canDisable;
      apply.textContent = waitingForRollback
        ? 'Проверяем Xray…'
        : (busy
          ? 'Выполняется…'
        : (recheck
          ? 'Проверить снова'
          : ((enabled || canDisable)
            ? 'Отключить и восстановить'
            : (unavailableCore
              ? (xrayInstalled(data) ? 'Xray не запущен' : 'Нужно ядро Xray')
              : (wrongCore ? 'Нужно ядро Xray' : 'Включить безопасно')))));
      // Обычное отключение — штатное действие: ничего не теряется, включается
      // обратно той же кнопкой. Красный цвет оставлен действию с потерей.
      const switchesOff = (enabled || canDisable) && !recheck;
      apply.classList.toggle('btn-secondary', switchesOff);
      apply.classList.toggle('btn-primary', !switchesOff);
    }
    const discardButton = $(DOM.discard);
    if (discardButton) {
      discardButton.classList.toggle('hidden', !(data && data.can_discard_edits));
      discardButton.disabled = busy || !!(rollbackStatus && rollbackStatus.phase === 'waiting');
    }
    const resetButton = $(DOM.reset);
    if (resetButton) resetButton.disabled = busy || !!(rollbackStatus && rollbackStatus.phase === 'waiting');
    paintOperationNotice();
  }

  function renderError(error) {
    status = null;
    baseDotState = 'blocked';
    renderDots();
    const badge = $(DOM.badge);
    const text = $(DOM.status);
    const apply = $(DOM.apply);
    if (badge) {
      badge.textContent = 'Ошибка проверки';
      badge.dataset.state = 'blocked';
    }
    if (text) text.textContent = String(error && error.message ? error.message : error || 'Не удалось проверить конфигурацию.');
    if (apply) {
      apply.disabled = true;
      apply.textContent = 'Недоступно';
    }
    paintOperationNotice();
  }

  // Настройки теперь переживают выключение функции, поэтому нужен способ
  // начать с чистого листа. Роутер при этом не трогаем: поля окна применятся
  // только при включении, как и любые другие правки в нём.
  function resetFields() {
    const data = status || {};
    ruleDnsDraft = [];
    ruleDnsEditor = null;
    const values = [
      [DOM.upstreams, ((data.default_upstreams) || []).join(', ')],
      [DOM.local, ''],
      [DOM.zones, ''],
      [DOM.direct, ''],
      [DOM.directZones, ''],
      [DOM.hosts, ''],
    ];
    values.forEach(([id, value]) => {
      const field = $(id);
      if (!field) return;
      field.value = value;
      field.dataset.touched = '1';
    });
    [DOM.remote, DOM.pass, DOM.multi, DOM.hostsOn].forEach((id) => {
      const box = $(id);
      if (!box) return;
      box.checked = false;
      box.dataset.touched = '1';
    });
    // Умолчание здесь обратное остальным переключателям: сброс — это
    // возврат к тому, что панель предложила бы сама, а не отказ от домашних имён.
    const firmwareDefault = $(DOM.firmware);
    if (firmwareDefault) {
      firmwareDefault.checked = true;
      firmwareDefault.dataset.touched = '1';
    }
    const node = $(DOM.passNode);
    if (node) delete node.dataset.touched;
    capturedMacs = [];
    capturedTouched = true;
    // Маршрут тоже возвращается к тому, что панель предложила бы сама.
    chosenTargets = [];
    targetsTouched = false;
    multiTouched = false;
    render(status || {});
    if (lastClients) renderClients(lastClients);
    toast('Настройки окна сброшены. Чтобы применить их, включите функцию.');
  }

  // Раскладок по-прежнему три: авто (решает ширина экрана) и два
  // принудительных выбора. Кнопка переключает ровно то, что видно, — одну
  // колонку и две; «авто» остаётся начальным значением, пока выбора не было.
  const LAYOUT_MODES = ['auto', 'single', 'split'];
  const LAYOUT_MIN_SPLIT_PX = 1100;
  const LAYOUT_STORAGE_KEY = 'xkeen-dns-over-vless-layout';
  // Столько ждём перед второй попыткой сохранить раскладку: панель после
  // обновления поднимается за пару секунд, а нажатие в эту щель не должно
  // выглядеть поломкой.
  const LAYOUT_SAVE_RETRY_MS = 1200;
  // Выбор этого сеанса главнее сохранённого. Раньше следующий режим считался
  // от значения с сервера, и там, где запись настроек не доходила до диска,
  // кнопка после первого нажатия всё время получала одно и то же значение —
  // и переставала работать.
  let layoutMode = '';
  let layoutSaveWarned = false;

  function normalizeLayout(value) {
    return LAYOUT_MODES.indexOf(value) === -1 ? '' : value;
  }

  function storedLayout() {
    try {
      return normalizeLayout(window.localStorage.getItem(LAYOUT_STORAGE_KEY));
    } catch (e) {
      return '';
    }
  }

  function serverLayout() {
    try {
      const settings = window.XKeen.ui.settings.get();
      return normalizeLayout(settings && settings.routing && settings.routing.dnsOverVlessLayout);
    } catch (e) {
      return '';
    }
  }

  function readLayout() {
    return layoutMode || storedLayout() || serverLayout() || 'auto';
  }

  function splitFits() {
    return window.innerWidth >= LAYOUT_MIN_SPLIT_PX;
  }

  // Ниже порога двух колонок физически нет, поэтому split там неотличим от
  // single — решает ширина, а не настройка.
  function resolveLayout(mode) {
    if (mode === 'single') return 'single';
    return splitFits() ? 'split' : 'single';
  }

  function currentLayout() {
    const content = document.querySelector('#routing-dns-over-vless-modal .modal-content');
    return (content && content.dataset.dnsLayout) || resolveLayout(readLayout());
  }

  function applyLayout(mode) {
    const content = document.querySelector('#routing-dns-over-vless-modal .modal-content');
    if (!content) return;
    const resolved = resolveLayout(mode);
    content.dataset.dnsLayout = resolved;
    const button = $(DOM.layout);
    if (button) {
      // Подпись называет не текущий режим, а то, что случится по нажатию:
      // кнопка теперь переключает две раскладки, а не перебирает три.
      const tip = splitFits()
        ? (resolved === 'split' ? 'Показать в одну колонку' : 'Показать в две колонки')
        : 'Для двух колонок не хватает ширины окна браузера';
      // Подсказки страницы переносят title в data-tooltip ровно один раз и
      // дальше его не трогают, поэтому меняем оба атрибута сами.
      button.title = tip;
      button.setAttribute('data-tooltip', tip);
    }
  }

  // Свой выбор запоминаем сразу в браузере и отправляем на сервер. Настройка
  // на сервере — это вкус человека, а не браузера, но окно должно открываться
  // таким же и там, где запись настроек не доходит.
  function setLayout(mode) {
    layoutMode = mode;
    applyLayout(mode);
    try {
      window.localStorage.setItem(LAYOUT_STORAGE_KEY, mode);
    } catch (e) {
      // Приватный режим или переполненное хранилище: остаётся сервер.
    }
    return persistLayout(mode);
  }

  async function persistLayout(mode) {
    let lastError = null;
    // Панель перезапускается после обновления за пару секунд, и нажатие,
    // попавшее в эту щель, роняло запрос. Одна осечка предупреждения не
    // стоит: сначала вторая попытка.
    for (let attempt = 0; attempt < 2; attempt += 1) {
      if (attempt) await wait(LAYOUT_SAVE_RETRY_MS);
      try {
        await window.XKeen.ui.settings.patch({ routing: { dnsOverVlessLayout: mode } });
        layoutSaveWarned = false;
        return;
      } catch (e) {
        lastError = e;
      }
    }

    // Причину тост назвать не может — она бывает и про CSRF, и про запись на
    // диск. Но и терять её нельзя: без неё она достаётся только из журнала
    // роутера.
    try {
      console.warn('DNS-over-VLESS: раскладка не сохранилась на роутере', lastError);
    } catch (e) {
      // Консоли может не быть — на диагностику это не влияет.
    }

    // Раскладка уже применена на экране и записана в браузере; молчать
    // нельзя только о том, что на другом устройстве её не будет.
    if (!layoutSaveWarned) {
      layoutSaveWarned = true;
      toast('Раскладка не сохранилась на роутере — запомнил её в этом браузере.', true);
    }
  }

  function toggleLayout() {
    if (currentLayout() === 'split') return setLayout('single');
    if (!splitFits()) {
      toast('Для двух колонок не хватает ширины окна браузера.');
      return Promise.resolve();
    }
    return setLayout('split');
  }

  let refreshGeneration = 0;
  async function refresh() {
    const generation = ++refreshGeneration;
    try {
      const data = await getStatus();
      if (generation === refreshGeneration) render(data);
      return data;
    } catch (error) {
      if (generation === refreshGeneration) renderError(error);
      return null;
    }
  }

  function wait(milliseconds) {
    return new Promise((resolve) => setTimeout(resolve, milliseconds));
  }

  async function followRollback(rollback, reason) {
    const generation = ++rollbackPollGeneration;
    const startedAt = Date.now();
    const restoredEnabled = !!(status && status.enabled);
    rollbackStatus = { phase: 'waiting', startedAt, reason: String(reason || ''), restoredEnabled };

    // The POST response reports what the rollback itself observed. Render it
    // immediately, then replace it with fresh status calls every second.
    const initial = Object.assign({}, status || {});
    initial.active_core = String((rollback && rollback.active_core) || 'unknown');
    if (!Array.isArray(initial.available_cores)) initial.available_cores = ['xray'];
    status = initial;
    render(initial);

    const deadline = startedAt + ROLLBACK_POLL_TIMEOUT_MS;
    while (generation === rollbackPollGeneration && Date.now() < deadline) {
      try {
        const current = await getStatus();
        if (generation !== rollbackPollGeneration) return current;
        status = current;
        if (coreOf(current) === 'xray') {
          rollbackStatus = { phase: 'restored', startedAt, reason: rollbackStatus.reason, restoredEnabled };
          render(current);
          return current;
        }
        render(current);
      } catch (error) {
        // A status request can overlap the service restart. Keep the last
        // known card on screen and retry instead of replacing it with a
        // second, unrelated error.
        if (status) render(status);
      }
      await wait(ROLLBACK_POLL_INTERVAL_MS);
    }

    if (generation === rollbackPollGeneration) {
      rollbackStatus = { phase: 'failed', startedAt, reason: rollbackStatus.reason, restoredEnabled };
      render(status || initial);
    }
    return status;
  }

  async function open() {
    if (!busy) dropOperationNotice();
    discardNote = '';
    rollbackPollGeneration += 1;
    rollbackStatus = null;
    showModal(true);
    applyLayout(readLayout());
    collapseZones();
    chosenTargets = [];
    multiTouched = false;
    targetsTouched = false;
    routePool = [];
    routeVisible = false;
    ruleDnsDraft = null;
    ruleDnsEditor = null;
    // Все поля, а не три: тронутый один раз переключатель иначе навсегда
    // переставал обновляться с сервера, даже после переоткрытия окна.
    [
      DOM.upstreams, DOM.local, DOM.firmware, DOM.zones, DOM.direct, DOM.directZones,
      DOM.hosts, DOM.hostsOn, DOM.remote, DOM.pass, DOM.passNode, DOM.multi,
    ].forEach((id) => {
      const field = $(id);
      if (field) delete field.dataset.touched;
    });
    capturedMacs = [];
    capturedTouched = false;
    lastClients = null;
    const text = $(DOM.status);
    const badge = $(DOM.badge);
    const apply = $(DOM.apply);
    if (text) text.textContent = 'Проверяем текущую конфигурацию…';
    if (badge) badge.textContent = 'Проверка…';
    if (apply) apply.disabled = true;
    await refresh();
    // Slower than everything else here -- it asks the firmware for the
    // device list -- so it fills in after the card is already usable.
    loadClients();
  }

  // Панель сама сняла правило, которому больше нечего заводить: устройство
  // вышло из политики доступа, до функции доходит само, а правило висело на
  // нём с прежних времён. Молча снять — значит оставить человека гадать, куда
  // делась галочка; поэтому говорим об этом прямо и заметно.
  function renderDroppedCapture(dropped) {
    const slot = $(DOM.clientsDropped);
    if (!slot) return;
    if (!dropped.length) {
      slot.textContent = '';
      slot.classList.add('hidden');
      return;
    }
    const names = dropped.map((item) => item.title || item.mac).join(', ');
    slot.textContent = dropped.length === 1
      ? `Правило панели снято: ${names} больше не состоит в политике доступа — его DNS идёт через туннель и без правила.`
      : `Правила панели сняты: ${names} больше не состоят в политике доступа — их DNS идёт через туннель и без правил.`;
    slot.classList.remove('hidden');
    // Выбор на роутере уже почищен. Оставить снятые адреса в окне — значит
    // вернуть правила обратно первым же «Применить».
    dropped.forEach((item) => {
      const at = capturedMacs.indexOf(item.mac);
      if (at !== -1) capturedMacs.splice(at, 1);
    });
  }

  // Выбор устройств применяется сам по себе: цепочка уже стоит, меняются
  // только правила в ней. Раньше список уходил на роутер лишь вместе с
  // «Включить» -- то есть добавить телефон можно было, только выключив и
  // включив защиту, а это отдаёт имена провайдеру на время перезапуска.
  function captureDiff() {
    const added = capturedMacs.filter((mac) => appliedMacs.indexOf(mac) === -1);
    const removed = appliedMacs.filter((mac) => capturedMacs.indexOf(mac) === -1);
    return { added, removed };
  }

  function nameOf(mac) {
    const clients = (lastClients && lastClients.clients) || [];
    for (let i = 0; i < clients.length; i += 1) {
      if (clients[i] && clients[i].mac === mac) return clients[i].title || mac;
    }
    return mac;
  }

  function plural(count, one, few, many) {
    const mod10 = count % 10;
    const mod100 = count % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
    return many;
  }

  function renderCaptureActions() {
    const slot = $(DOM.clientsActions);
    if (!slot) return;
    const { added, removed } = captureDiff();
    // Полоса правит живую цепочку firewall. Пока защита выключена, цепочки
    // нет, и расхождение отмеченного с нею мнимое: сравнивать не с чем, а
    // выбор и так уедет на роутер вместе с «Включить безопасно».
    if (!(status && status.enabled) || (!added.length && !removed.length)) {
      slot.classList.add('hidden');
      return;
    }
    slot.classList.remove('hidden');
    const what = $(DOM.clientsActionsWhat);
    const why = $(DOM.clientsActionsWhy);
    const apply = $(DOM.clientsApply);
    const cancel = $(DOM.clientsCancel);
    const names = added.concat(removed).map(nameOf).join(', ');
    if (what) {
      const parts = [];
      if (added.length) parts.push(`добавится ${added.length} ${plural(added.length, 'устройство', 'устройства', 'устройств')}`);
      if (removed.length) parts.push(`уйдёт ${removed.length} ${plural(removed.length, 'устройство', 'устройства', 'устройств')}`);
      what.textContent = `${parts.join(', ')}: ${names}`;
      what.textContent = what.textContent.charAt(0).toUpperCase() + what.textContent.slice(1);
    }
    if (why) {
      why.textContent = 'Меняются только правила firewall — защита остаётся включённой.';
    }
    if (apply) {
      apply.disabled = busy;
      // Подпись от существа правки: «добавить выбранное» соврало бы там,
      // где галочку сняли.
      if (added.length && !removed.length) {
        apply.textContent = `Добавить ${added.length} ${plural(added.length, 'устройство', 'устройства', 'устройств')}`;
      } else if (removed.length && !added.length) {
        apply.textContent = `Убрать ${removed.length} ${plural(removed.length, 'устройство', 'устройства', 'устройств')}`;
      } else {
        apply.textContent = 'Применить выбор';
      }
    }
    if (cancel) cancel.disabled = busy;
  }

  function renderClients(data) {
    lastClients = data;
    appliedMacs = ((data && data.capture && data.capture.macs) || []).slice();
    const summary = $(DOM.clientsSummary);
    const list = $(DOM.clientsList);
    if (!summary || !list) return;
    list.textContent = '';
    renderDroppedCapture((data && data.capture_dropped) || []);
    if (!data || data.available === false) {
      summary.textContent = (data && data.error) || 'Проверить не удалось.';
      renderZoneSummaries(status);
      return;
    }
    const counts = data.counts || {};
    const total = counts.total || 0;
    const taken = counts.intercepted || 0;
    const reaches = counts.reaches || 0;
    summary.textContent = status?.enabled
      ? (reaches === total ? `Пользуются все ${total}.` : `Пользуются ${reaches} из ${total}.`)
      : 'Отмеченные устройства будут добавлены при включении защиты.';
    if (taken) summary.textContent += ` Сейчас у ${taken} DNS забирает политика доступа.`;
    if (data.error) summary.textContent += ` Правила прочитать не удалось: ${data.error}`;
    // Сторож не смог поставить правило захвата на место. Без этой строки
    // метка «правило не действует» оставалась загадкой: видно, что не
    // работает, и непонятно почему.
    const captureError = status && status.capture_error;
    if (captureError) summary.textContent += ` Правило захвата не встало на место: ${captureError}`;

    // Устройства, до которых функция не доходит, идут первыми: ради них
    // и открывают этот список.
    const order = { intercepted: 0, unknown: 1, reaches: 2 };
    const clients = (data.clients || []).slice().sort((a, b) => {
      const byVerdict = (order[a.verdict] ?? 3) - (order[b.verdict] ?? 3);
      if (byVerdict) return byVerdict;
      if (a.active !== b.active) return a.active ? -1 : 1;
      return String(a.title || '').localeCompare(String(b.title || ''), 'ru');
    });
    clients.forEach((item) => {
      const row = document.createElement('li');
      row.dataset.verdict = item.verdict || 'unknown';
      const title = document.createElement('b');
      // Отмечать имеет смысл только тех, у кого DNS забирает политика:
      // остальные и так доходят, и галочка им ничего не даст.
      if (item.can_capture && item.mac) {
        const pick = document.createElement('input');
        pick.type = 'checkbox';
        pick.className = 'routing-dns-over-vless-clients-pick';
        pick.checked = capturedMacs.indexOf(item.mac) !== -1;
        pick.disabled = busy;
        pick.title = 'Завести DNS этого устройства в туннель';
        pick.setAttribute('aria-label', `Завести DNS: ${item.title || item.mac}`);
        pick.addEventListener('change', () => {
          const at = capturedMacs.indexOf(item.mac);
          if (pick.checked && at === -1) capturedMacs.push(item.mac);
          if (!pick.checked && at !== -1) capturedMacs.splice(at, 1);
          capturedTouched = true;
          renderCaptureActions();
          if (!status?.enabled) renderZoneSummaries(status);
        });
        title.appendChild(pick);
      }
      title.appendChild(document.createTextNode(item.title || item.mac || '—'));
      const where = document.createElement('span');
      where.className = 'routing-dns-over-vless-clients-addr';
      // Устройство, которое давно не появлялось, теряет аренду адреса, и
      // прошивка отдаёт его как 0.0.0.0 — такой адрес сюда не доходит, и
      // остаётся MAC. Про саму отлучку говорим прямо, а не подсказкой.
      if (!item.active) {
        const offline = document.createElement('i');
        offline.className = 'routing-dns-over-vless-clients-offline';
        offline.textContent = 'не в сети';
        // Адрес остаётся виден, пока за устройством держится аренда DHCP;
        // после её конца прошивка отдаёт 0.0.0.0, и остаётся MAC. Разница
        // настоящая, поэтому объясняем её, а не прячем адрес у всех подряд.
        offline.title = item.ip
          ? 'Устройства нет в сети; адрес за ним держит аренда DHCP'
          : 'Устройства нет в сети; аренда адреса истекла, показан MAC';
        where.appendChild(offline);
      }
      const address = item.ip || item.mac || '';
      if (address) where.appendChild(document.createTextNode(address));
      const why = document.createElement('span');
      why.className = 'routing-dns-over-vless-clients-why';
      // Только положение устройства сейчас. Адрес резолвера прошивки здесь
      // стоял советом на будущее — что вписать, чтобы не потерять домашние
      // имена, — но висел он у каждого перехваченного устройства, а нужен
      // немногим: обычный резолвер прошивки не знает ни одного имени, которого
      // не знает публичный DNS, и незаменим он только там, где в него
      // прописаны свои записи. Порты названы в подсказке к полю локальных
      // резолверов, то есть там, где адрес и вписывают.
      why.textContent = item.reason || '';
      row.appendChild(title);
      row.appendChild(where);
      row.appendChild(why);
      if (!item.active) row.dataset.offline = '1';
      list.appendChild(row);
    });
    // Список пришёл позже остального окна: без этого свёрнутая зона так и
    // оставалась со сводкой «проверяем…».
    renderZoneSummaries(status);
    renderCaptureActions();
  }

  // Правит только правила устройств: включение защиты не трогается, ядро не
  // перезапускается. Список после этого перечитывается с роутера -- вердикты
  // у отмеченных устройств меняются, и держать прежние значило бы врать.
  async function applyCapture() {
    if (busy) return;
    const { added, removed } = captureDiff();
    if (!added.length && !removed.length) return;
    busy = true;
    renderCaptureActions();
    try {
      await postAction('capture', []);
      const names = added.concat(removed).map(nameOf).join(', ');
      if (added.length && !removed.length) toast(`Правило поставлено: ${names}`);
      else if (removed.length && !added.length) toast(`Правило снято: ${names}`);
      else toast('Выбор устройств применён.');
    } catch (error) {
      const data = error && error.data ? error.data : null;
      toast(String((data && data.error) || (error && error.message) || 'Выбор применить не удалось.'), true);
    } finally {
      busy = false;
    }
    await loadClients();
    await refresh();
  }

  let clientsGeneration = 0;
  async function loadClients(readOnly = false) {
    const generation = ++clientsGeneration;
    const summary = readOnly ? null : $(DOM.clientsSummary);
    const list = readOnly ? null : $(DOM.clientsList);
    const url = '/api/routing/dns-over-vless/clients' + (readOnly ? '?read_only=1' : '');
    if (summary) summary.textContent = 'Проверяем…';
    if (list) list.textContent = '';
    try {
      const client = http();
      const data = (client && typeof client.fetchJSON === 'function')
        ? await client.fetchJSON(url, { cache: 'no-store', timeoutMs: 25000 })
        : await (await fetch(url, { cache: 'no-store' })).json();
      if (generation !== clientsGeneration) return;
      if (data && data.available !== false) {
        clientWarning = deviceWarning(data, true);
        renderDots();
      }
      if (!readOnly) renderClients(data);
    } catch (error) {
      if (readOnly || generation !== clientsGeneration) return;
      if (summary) {
        summary.textContent = `Проверить не удалось: ${error && error.message ? error.message : error}`;
      }
      lastClients = { available: false };
      renderZoneSummaries(status);
    }
  }

  function refreshClientWarning() {
    const modal = $(DOM.modal);
    if (!document.hidden && status && status.enabled && !busy && modal && modal.classList.contains('hidden')) {
      void loadClients(true);
    }
  }

  async function apply() {
    if (busy || !status) return;
    if (status.tampered && !status.can_disable) {
      await refresh();
      return;
    }
    const action = status.can_resync ? 'resync' : ((status.enabled || status.can_disable) ? 'disable' : 'enable');
    if (action === 'enable' && ruleDnsEditor) {
      toast('Добавьте или отмените текущую привязку DNS перед включением защиты.', true);
      return;
    }
    const labels = (status.candidates || [])
      .filter((item) => item && chosenTargets.indexOf(item.tag) !== -1)
      .map((item) => item.label);
    const routeNote = (action === 'enable' && labels.length)
      ? (labels.length > 1
        ? `DNS будет балансироваться между: ${labels.join(', ')}. `
        : `DNS пойдёт через ${labels[0]}. `)
      : '';
    const question = action === 'enable'
      ? routeNote + 'Панель создаст DNS-фрагмент и служебные правила, выполнит xray -test, включит DNS override Keenetic, перезапустит Xray и проверит DNS. При ошибке прежняя настройка будет восстановлена.'
      : 'Панель удалит только созданный ей DNS-фрагмент и служебные правила, восстановит исходное состояние DNS override Keenetic и перезапустит Xray.';
    let confirmed = true;
    if (action !== 'resync' && C && typeof C.confirmModal === 'function') {
      confirmed = await C.confirmModal({
        title: action === 'enable' ? 'Включить DNS-over-VLESS?' : 'Отключить DNS-over-VLESS?',
        message: question,
        okText: action === 'enable' ? 'Включить' : 'Отключить',
        cancelText: 'Отмена',
        danger: action === 'disable',
      });
    }
    if (!confirmed) return;

    rollbackPollGeneration += 1;
    rollbackStatus = null;
    busy = true;
    render(status);
    try {
      const result = await postAction(action, action === 'enable' ? chosenTargets : []);
      toast(action === 'resync' ? 'Маршрут DNS-over-VLESS восстановлен.' : (action === 'enable'
        ? `DNS-over-VLESS включён${result.probe && result.probe.latency_ms != null ? ` · DNS ${result.probe.latency_ms} мс` : ''}`
        : 'DNS-over-VLESS отключён, исходная настройка восстановлена.'));
      await refresh();
      // Строки списка сложились до применения: теперь у устройств другой
      // вердикт, и показывать прежний — значит показывать неправду.
      loadClients();
      try { document.dispatchEvent(new CustomEvent('xkeen-routing-fragment-saved', { detail: { reason: 'dns-over-vless' } })); } catch (e) {}
    } catch (error) {
      const data = error && error.data ? error.data : null;
      const message = String((data && data.error) || error.message || 'Операция не выполнена.');
      if (data && data.rolled_back) {
        toast(`${message} Предыдущая конфигурация восстановлена; проверяем запуск Xray.`, true);
        await followRollback(data.rollback || {}, message);
      } else {
        // «Итог неизвестен» уже сказан оранжевой плашкой; красное уведомление
        // с тем же текстом только пугало бы.
        if (!(error && error.unknown)) toast(message, true);
        await refresh();
      }
    } finally {
      busy = false;
      render(status || {});
    }
  }

  // Что именно удалит «Выключить и удалить правки» — по тем объектам, что
  // панель нашла на месте: обещать удалить отсутствующее незачем.
  function discardQuestion(data) {
    const presence = (data && data.presence) || {};
    const fragment = (data && data.managed_fragment) || '02_dns_over_vless.json';
    const routingName = (data && data.routing_file_name) || 'файле маршрутизации';
    const rules = [
      ['proxy_rule_owned', 'xk_dns_over_vless_proxy'],
      ['capture_rule_owned', 'xk_dns_over_vless_capture'],
      ['local_rule_owned', 'xk_dns_over_vless_local'],
      ['direct_rule_owned', 'xk_dns_over_vless_direct'],
    ].filter(([key]) => presence[key]).map(([, tag]) => tag);
    const lines = ['Панель удалит свою служебную настройку целиком, вместе с ручными правками в ней:'];
    if (presence.fragment_owned) lines.push(`• файл ${fragment};`);
    if (rules.length) {
      lines.push(`• ${rules.length > 1 ? 'правила' : 'правило'} ${rules.join(' и ')} в ${routingName};`);
    }
    if (presence.balancer_owned) lines.push('• балансировщик xk-dns-over-vless.');
    lines.push(
      '',
      'Остальные правила, балансировщики и прокси останутся как есть. Перехват DNS на роутере выключится, имена снова будет разрешать штатный резолвер.',
      '',
      'Перед удалением сохраняется снимок: если Xray не стартует, всё вернётся как было. Ваши правки служебной настройки пропадут — при необходимости скопируйте их заранее.',
    );
    return lines.join('\n');
  }

  async function discardEdits() {
    if (busy || !status || !status.can_discard_edits) return;
    let confirmed = true;
    if (C && typeof C.confirmModal === 'function') {
      confirmed = await C.confirmModal({
        title: 'Выключить DNS-over-VLESS и удалить правки',
        message: discardQuestion(status),
        okText: 'Выключить и удалить правки',
        cancelText: 'Отменить',
        danger: true,
      });
    }
    if (!confirmed) return;

    rollbackPollGeneration += 1;
    rollbackStatus = null;
    busy = true;
    render(status);
    try {
      await postAction('disable', [], { discard_edits: true });
      // Окно могли закрыть, пока шла операция: тогда итог скажет уведомление.
      toast('DNS-over-VLESS выключен, ручные правки удалены');
      discardNote = 'DNS-over-VLESS выключен, ручные правки служебной настройки удалены. Включить защиту заново можно обычной кнопкой.';
      await refresh();
      loadClients();
      try { document.dispatchEvent(new CustomEvent('xkeen-routing-fragment-saved', { detail: { reason: 'dns-over-vless' } })); } catch (e) {}
    } catch (error) {
      const data = error && error.data ? error.data : null;
      const message = String((data && data.error) || error.message || 'Операция не выполнена.');
      if (data && data.rolled_back) {
        toast(`${message} Предыдущая конфигурация восстановлена; проверяем запуск Xray.`, true);
        await followRollback(data.rollback || {}, message);
      } else {
        if (!(error && error.unknown)) toast(message, true);
        await refresh();
      }
    } finally {
      busy = false;
      render(status || {});
    }
  }

  function init() {
    const buttons = [];
    [IDS.dnsOverVless || 'routing-dns-over-vless-btn', DOM.toolbarButton].forEach((id) => {
      const el = $(id);
      if (el && buttons.indexOf(el) < 0) buttons.push(el);
    });
    const fresh = buttons.filter((el) => el.dataset.wired !== '1');
    if (!fresh.length) return;
    fresh.forEach((el) => {
      el.dataset.wired = '1';
      el.addEventListener('click', (event) => { event.preventDefault(); open(); });
    });
    const layoutBtn = $(DOM.layout);
    if (layoutBtn) layoutBtn.addEventListener('click', toggleLayout);
    window.addEventListener('resize', () => applyLayout(readLayout()));
    document.addEventListener('xkeen:ui-settings-changed', () => applyLayout(readLayout()));
    wireZones();
    [DOM.close, DOM.cancel].forEach((id) => {
      const el = $(id);
      if (el) el.addEventListener('click', (event) => { event.preventDefault(); showModal(false); });
    });
    const applyButton = $(DOM.apply);
    if (applyButton) applyButton.addEventListener('click', (event) => { event.preventDefault(); apply(); });
    const discardButton = $(DOM.discard);
    if (discardButton) discardButton.addEventListener('click', (event) => { event.preventDefault(); discardEdits(); });
    const resetButton = $(DOM.reset);
    if (resetButton) {
      resetButton.addEventListener('click', (event) => { event.preventDefault(); if (!busy) resetFields(); });
    }
    const picker = $(DOM.target);
    if (picker) {
      picker.addEventListener('click', (event) => {
        const row = event.target && event.target.closest
          ? event.target.closest('.routing-dns-over-vless-option')
          : null;
        if (!row || !picker.contains(row)) return;
        if (row.getAttribute('aria-disabled') === 'true') return;
        toggleTarget(row.dataset.tag, picker.dataset.mode === 'multi');
      });
      picker.addEventListener('keydown', onPickerKeydown);
    }
    const selectAll = $(DOM.targetAll);
    if (selectAll) {
      selectAll.addEventListener('click', (event) => {
        event.preventDefault();
        if (busy) return;
        targetsTouched = true;
        chosenTargets = routePool.filter((item) => item && item.usable).map((item) => item.tag);
        if (status) render(status);
      });
    }
    const selectNone = $(DOM.targetNone);
    if (selectNone) {
      selectNone.addEventListener('click', (event) => {
        event.preventDefault();
        if (busy) return;
        targetsTouched = true;
        chosenTargets = [];
        if (status) render(status);
      });
    }
    [DOM.upstreams, DOM.local, DOM.zones, DOM.direct, DOM.directZones, DOM.hosts].forEach((id) => {
      const field = $(id);
      if (!field) return;
      let wasEmpty = !String(field.value || '').trim();
      field.addEventListener('focus', () => { wasEmpty = !String(field.value || '').trim(); });
      field.addEventListener('input', () => {
        field.dataset.touched = '1';
        // Первая запись в пустой список включает подмену: иначе запись легко
        // вписать и не понять, почему она не действует.
        if (id === DOM.hosts) {
          const on = $(DOM.hostsOn);
          const hasText = !!String(field.value || '').trim();
          if (on && wasEmpty && hasText && !on.checked) {
            on.checked = true;
            on.dataset.touched = '1';
          }
          wasEmpty = !hasText;
        }
        // Typing a resolver reveals the matching domain list straight away.
        if ((id === DOM.local || id === DOM.direct) && status) renderDnsFields(status);
        // Сводка в шапке считается по полям, а не по ответу сервера.
        renderZoneSummaries(status);
        // Editing the list by hand must keep the group buttons honest.
        if (id === DOM.zones) renderZonePresets();
      });
    });
    const directClear = $(DOM.directClear);
    if (directClear) {
      directClear.addEventListener('click', (event) => {
        event.preventDefault();
        if (busy || fieldsLocked) return;
        clearDirectZone();
      });
    }
    const hostsOnBox = $(DOM.hostsOn);
    if (hostsOnBox) {
      hostsOnBox.addEventListener('change', () => {
        hostsOnBox.dataset.touched = '1';
        renderZoneSummaries(status);
      });
    }
    const fromRules = $(DOM.directFromRules);
    if (fromRules) {
      fromRules.addEventListener('click', () => {
        const offered = (status && status.direct_rule_domains) || [];
        const field = $(DOM.directZones);
        if (!field || !offered.length) return;
        // The routing rules are the source of truth: resolving these names
        // directly is only useful because they already travel directly.
        field.value = offered.join(', ');
        field.dataset.touched = '1';
      });
    }
    const remoteBox = $(DOM.remote);
    if (remoteBox) {
      remoteBox.addEventListener('change', () => { remoteBox.dataset.touched = '1'; });
    }
    const firmwareBox = $(DOM.firmware);
    if (firmwareBox) {
      firmwareBox.addEventListener('change', () => {
        firmwareBox.dataset.touched = '1';
        // Список зон и сводка держатся на этой настройке: снятая галочка без
        // своих резолверов оставляет домашние имена без ответа.
        if (status) renderDnsFields(status);
        renderZoneSummaries(status);
      });
    }
    const passBox = $(DOM.pass);
    if (passBox) {
      passBox.addEventListener('change', () => {
        passBox.dataset.touched = '1';
        if (status) renderDnsFields(status);
        renderZoneSummaries(status);
      });
    }
    const passNodeBox = $(DOM.passNode);
    if (passNodeBox) {
      passNodeBox.addEventListener('change', () => {
        passNodeBox.dataset.touched = '1';
        renderZoneSummaries(status);
      });
    }
    const applyPick = $(DOM.clientsApply);
    if (applyPick) applyPick.addEventListener('click', (event) => { event.preventDefault(); applyCapture(); });
    const cancelPick = $(DOM.clientsCancel);
    if (cancelPick) {
      cancelPick.addEventListener('click', (event) => {
        event.preventDefault();
        // Возврат к тому, что стоит на роутере: снимать галочки вручную по
        // одной человек догадываться не обязан.
        capturedMacs = appliedMacs.slice();
        capturedTouched = true;
        if (lastClients) renderClients(lastClients);
      });
    }
    const multiBox = $(DOM.multi);
    if (multiBox) {
      multiBox.addEventListener('change', () => {
        // Switching modes drops a selection the other mode cannot express.
        multiTouched = true;
        targetsTouched = false;
        chosenTargets = [];
        if (status) render(status);
      });
    }
    // Закрытия по клику мимо окна здесь нет намеренно: окно держит форму с
    // несохранёнными настройками, и промах мимо неё стоил бы всей настройки.
    // Общий механизм подложки выключен атрибутом data-modal-backdrop-close="0"
    // в разметке; остаются крестик, «Отмена» и Escape.
    // Клик по переключателю в подшапке меняет настройку, а не сворачивает зону.
    // <summary> сворачивает <details> от клика в любом своём месте, а
    // переключатель зоны records сидит внутри него.
    document.addEventListener('click', (event) => {
      const target = event.target;
      if (!target || !target.closest) return;
      if (target.closest('.xk-dns-zone-head .dt-switch')) event.stopPropagation();
    }, true);
    document.addEventListener('xkeen-routing-fragment-saved', (event) => {
      if (event.detail && event.detail.reason === 'xray-subscriptions' && !busy) void refresh();
    });
    // Both DNS indicators belong to the routing screen. A restored Mihomo
    // workspace can open before the Xray bundle has finished loading.
    const loadOnRouting = event => {
      if (event && event.detail?.view !== 'routing') return;
      document.removeEventListener('xkeen:panel-view-changed', loadOnRouting);
      void refresh().then(refreshClientWarning);
    };
    if ($('view-routing')?.style.display === 'none') {
      document.addEventListener('xkeen:panel-view-changed', loadOnRouting);
    } else {
      loadOnRouting();
    }
    setInterval(refreshClientWarning, 60000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
