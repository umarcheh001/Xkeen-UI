import { bytesText, esc } from "./tools_format.js";
import { requestJson } from "./tools_net.js";

const API = "/api/system/router/";
const CONFIG = { ok: "Проверка пройдена", error: "Ошибка конфигурации", missing: "Нет конфигурации", unavailable: "Ядро недоступно" };
const NAMES = { xkeen: "XKeen", "xkeen-ui": "XKeen UI", xray: "Xray", mihomo: "Mihomo" };

function volumeCard(item) {
  const mounted = item.mounts.length > 0;
  const active = mounted || item.swap;
  const label = item.swap && item.label.endsWith("…") ? "" : item.label;
  const title = label || (item.swap ? "Подкачка" : item.device);
  const status = item.swap ? "Активный swap" : mounted ? "Смонтирован" : "Не смонтирован";
  const meta = [title !== item.device && item.device, item.filesystem !== "-" && item.filesystem].filter(Boolean);
  const space = item.total_bytes != null
    ? `Свободно ${bytesText(item.free_bytes)} из ${bytesText(item.total_bytes)}`
    : item.size_bytes ? bytesText(item.size_bytes) : "";
  const used = item.total_bytes ? Math.max(0, Math.min(100, 100 * (1 - item.free_bytes / item.total_bytes))) : 0;
  return `<div class="xkt-check-row xkt-volume">
    <div class="xkt-volume-title"><b>${esc(title)}</b><span class="xkm-badge ${active ? "" : "none"}">${status}</span></div>
    <small>${esc(meta.join(" · "))}</small>
    <div class="xkt-volume-space">${esc(space)}
      ${item.total_bytes ? `<div class="hw-meter"><i style="width:${used.toFixed(1)}%"></i></div>` : ""}
    </div>
    ${mounted ? `<small class="xkt-mounts">${esc(item.mounts.join(" · "))}</small>` : ""}
    ${active ? `<button class="xkt-btn" type="button" data-device="${esc(item.device)}" aria-pressed="false">Кто использует?</button>` : ""}
  </div>`;
}

function storageRows(devices) {
  if (!devices.length) return "Накопители не найдены.";
  return devices.filter(item => !item.parent).map(disk => {
    const partitions = devices.filter(item => item.parent === disk.device);
    if (!partitions.length) return volumeCard(disk);
    return `<div class="xkt-disk"><b>Диск ${esc(disk.device)}</b>
      <span>${esc(bytesText(disk.size_bytes))} · Разделов ${partitions.length}</span></div>
      ${partitions.map(volumeCard).join("")}`;
  }).join("");
}

function holders(data) {
  const processes = data.processes.map(p =>
    `<span>PID ${esc(p.pid)} · ${esc(p.name === "?" ? "Имя недоступно" : p.name)}</span>`);
  const usage = processes.length
    ? `<div class="xkt-processes">${processes.join("")}</div>`
    : "Открытых файлов и рабочих каталогов процессов на разделе не обнаружено.";
  return `${data.swap ? "<div>Система использует раздел для подкачки.</div>" : ""}
    ${usage}
    ${data.partial ? '<div class="xkt-warn">Часть данных недоступна. Не удалось проверить все открытые файлы, рабочие каталоги или точки монтирования.</div>' : ""}`;
}

function versionRows(versions, online) {
  return Object.keys(NAMES).filter(key => versions[key]).map(key => {
    const item = versions[key];
    const notes = [];
    if (item.profile && item.profile !== "official") notes.push(item.profile);
    if (online && item.local) {
      if (item.status === "update") notes.push(`Доступна ${item.latest}`);
      else if (item.status === "current") notes.push("Актуальная версия");
      else if (item.status === "profile") notes.push("Сравнение недоступно для этого профиля");
      else notes.push("Нет данных об обновлениях");
    }
    return `<div class="xkt-check-row"><b>${esc(NAMES[key])}</b>
      <strong>${esc(item.local || "Нет данных")}</strong>
      ${notes.length ? `<small>${esc(notes.join(" · "))}</small>` : ""}</div>`;
  }).join("");
}

export function mountChecks(host, signal) {
  host.innerHTML = `<div class="xkm-panel-h"><h3>Проверки системы</h3><button type="button" class="xkt-btn" data-close>Закрыть</button></div>
    <details data-check="storage"><summary>Накопители</summary>
      <div class="xkt-check-body">
        <div class="xkt-check-result"></div>
        <div class="xkt-holders" role="status"></div>
        <button type="button" class="xkt-btn" data-run="storage">Обновить</button>
      </div>
    </details>
    <details data-check="config-check"><summary>Конфигурации Xray и Mihomo</summary>
      <div class="xkt-check-body">
        <div class="xkt-check-result">Проверка сохранённых конфигураций без перезапуска.</div>
        <button type="button" class="xkt-btn" data-run="config-check">Проверить</button>
      </div>
    </details>
    <details data-check="versions"><summary>Версии и пакеты</summary>
      <div class="xkt-check-body">
        <div class="xkt-check-result"></div>
        <div class="xkt-actions">
          <button type="button" class="xkt-btn" data-run="versions">Проверить обновления</button>
          <button type="button" class="xkt-btn" data-run="packages">Пакеты Entware</button>
        </div>
        <div class="xkt-packages"></div>
      </div>
    </details>`;
  const sections = [...host.querySelectorAll("details")];
  const loaded = new Set();
  let busy = false;
  let pending = null;
  const configHint = host.querySelector('[data-check="config-check"] .xkt-check-result');
  const configText = configHint.textContent;
  const usage = host.querySelector(".xkt-holders");

  function reveal(element) {
    element.scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
  }

  async function run(key, button = null) {
    if (busy) return;
    const device = button?.dataset.device;
    const section = host.querySelector(`[data-check="${key === "packages" ? "versions" : key}"]`);
    let target = section.querySelector(key === "packages" ? ".xkt-packages" : ".xkt-check-result");
    if (key === "storage") {
      usage.replaceChildren();
      if (device) {
        section.querySelectorAll("[data-device]").forEach(el => el.setAttribute("aria-pressed", String(el === button)));
        const title = button.closest(".xkt-volume").querySelector("b").textContent;
        const heading = document.createElement("b");
        heading.textContent = title === device ? device : `${title} · ${device}`;
        target = document.createElement("div");
        usage.append(heading, target);
      }
    }
    const online = key === "versions" && !!button;
    const method = online || key === "config-check" ? "POST" : "GET";
    const path = device ? `storage/holders?device=${encodeURIComponent(device)}` : key;
    const current = signal();
    busy = true;
    host.querySelectorAll("button:not([data-close])").forEach(el => { el.disabled = true; });
    target.textContent = "Проверяем…";
    try {
      const { ok, data } = await requestJson(API + path, { method, signal: current, timeoutMs: online ? 80000 : 30000 });
      if (current.aborted) return;
      if (!ok || !data.ok) {
        target.textContent = data.error || "Проверка недоступна.";
        return;
      }
      if (device) target.innerHTML = holders(data);
      else if (key === "storage") target.innerHTML = storageRows(data.devices);
      else if (key === "versions") target.innerHTML = versionRows(data.versions, online);
      else if (key === "config-check") {
        target.innerHTML = Object.entries(data.configs).map(([engine, status]) =>
          `<div class="xkt-check-row"><b>${esc(NAMES[engine])}</b><span data-result="${esc(status)}">${esc(CONFIG[status])}</span></div>`).join("");
      } else {
        target.innerHTML = `<b>Установлено · ${data.packages.length}</b><div class="xkt-package-list">${data.packages.map(pkg =>
          `<div class="xkt-check-row"><span>${esc(pkg.name)}</span><span>${esc(pkg.version)}</span></div>`).join("")}</div>`;
      }
      loaded.add(key);
    } catch {
      if (!current.aborted) target.textContent = "Не удалось получить данные. Повторите проверку.";
    } finally {
      if (!current.aborted) {
        busy = false;
        if (device && section.open && !host.hidden) reveal(usage);
        host.querySelectorAll("button").forEach(el => { el.disabled = false; });
        const next = pending;
        pending = null;
        if (next?.open && !host.hidden && !loaded.has(next.dataset.check)) void run(next.dataset.check);
      }
    }
  }

  for (const section of sections) {
    section.addEventListener("toggle", () => {
      if (!section.open || host.hidden) return;
      for (const other of sections) if (other !== section) other.open = false;
      const key = section.dataset.check;
      if (key === "config-check" || loaded.has(key)) return;
      if (busy) pending = section;
      else void run(key);
    });
  }
  host.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.hasAttribute("data-close")) {
      host.hidden = true;
      document.getElementById("xk-resource-more")?.focus();
    } else void run(button.dataset.run || "storage", button);
  });
  return {
    show() {
      host.hidden = false;
      host.querySelector("summary").focus({ preventScroll: true });
      reveal(host);
    },
    reset() {
      host.hidden = true;
      loaded.clear();
      usage.replaceChildren();
      pending = null;
      busy = false;
      for (const section of sections) section.open = false;
      host.querySelectorAll("button").forEach(el => { el.disabled = false; });
      host.querySelectorAll(".xkt-check-result, .xkt-packages").forEach(el => { el.textContent = ""; });
      configHint.textContent = configText;
    },
  };
}
