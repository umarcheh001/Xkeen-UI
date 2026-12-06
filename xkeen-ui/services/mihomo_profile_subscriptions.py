"""Scheduled refreshes for complete, named Mihomo profiles."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError

from services import mihomo_dns, mihomo_runtime as runtime
from services.io.atomic import _atomic_write_json, _atomic_write_text
from services.mihomo_hwid_sub import fetch_mihomo_profile_source, happ_user_agent, parse_mihomo_profile
from services.mihomo_xray_profile import convert_xray_profile, is_xray_profile
from services.url_policy import URLPolicy, env_flag
from services.xray_subscriptions import parse_subscription_links


_LOCK = threading.RLock()
_STATE_FILE = "mihomo_profile_subscriptions.json"


class ProfileImportError(ValueError):
    def __init__(self, code, message, *, field="", hint="", status=422):
        super().__init__(message)
        self.code = code
        self.field = field
        self.hint = hint
        self.status = status


def _state_path(state_dir):
    return Path(state_dir or "/opt/etc/xkeen-ui") / _STATE_FILE


def _read(state_dir):
    try:
        return json.loads(_state_path(state_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write(state_dir, state):
    _atomic_write_json(str(_state_path(state_dir)), state, mode=0o600)


def _hash(content):
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _interval(value):
    try:
        return min(168, max(1, int(value)))
    except (TypeError, ValueError):
        return 24


def policy():
    return URLPolicy(
        allow_hosts=(), allow_custom_urls=True,
        allow_http=env_flag("XKEEN_MIHOMO_PROVIDER_ALLOW_HTTP", True),
        allow_private_hosts=env_flag("XKEEN_MIHOMO_PROVIDER_ALLOW_PRIVATE_HOSTS", False),
    )


def file_name(name):
    if not isinstance(name, str) or not name.strip() or name in {".", ".."} or re.search(r"[/\\:\x00-\x1f]", name):
        raise ValueError("Недопустимое имя профиля.")
    return name if name.endswith(".yaml") else name + ".yaml"


def _profile_yaml(content):
    import yaml

    config = yaml.safe_load(content)
    # PyYAML reads the unquoted Mihomo enum 'off' as a YAML 1.1 boolean.
    if isinstance(config, dict) and config.get("find-process-mode") is False:
        config["find-process-mode"] = "off"
    return config


def _public(entry):
    return {"managed": bool(entry.get("url")), **{key: entry.get(key) for key in (
        "format", "enabled", "interval_hours", "next_update_ts", "last_success_ts", "last_error", "warnings", "has_dns",
    )}}


def list_metadata(state_dir):
    return {name: _public(entry) for name, entry in _read(state_dir).items()}


def _local_settings(content, original):
    import yaml

    candidate = _profile_yaml(content)
    current = _profile_yaml(original)
    # Remote rules can change. Local ingress and controller settings belong to this router.
    keys = {
        "port", "socks-port", "redir-port", "tproxy-port", "mixed-port", "allow-lan", "bind-address",
        "lan-allowed-ips", "lan-disallowed-ips", "skip-auth-prefixes", "authentication", "listeners",
        "tun", "external-controller", "external-controller-unix", "external-controller-pipe",
        "external-controller-tls", "external-controller-cors", "tls", "secret", "external-ui",
        "external-ui-name", "external-ui-url", "interface-name", "routing-mark",
    }
    if all((key in candidate) == (key in current) and candidate.get(key) == current.get(key) for key in keys):
        return content, False
    for key in keys:
        candidate.pop(key, None)
    candidate.update({key: value for key, value in current.items() if key in keys})
    return yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False), True


def _validate(content):
    binary = runtime._mihomo_binary()
    if not binary:
        raise ProfileImportError("profile_core_unavailable", "Ядро Mihomo недоступно.",
                                 hint="Проверьте установку Mihomo в разделе «Ядра».", status=503)
    if len(content.encode("utf-8")) > 4 * 1024 * 1024:
        raise ValueError("subscription_too_large")
    with tempfile.TemporaryDirectory(prefix="xkeen-mihomo-profile-") as directory:
        path = Path(directory) / "config.yaml"
        path.write_text(content, encoding="utf-8")
        try:
            result = subprocess.run(
                [binary, "-t", "-d", str(runtime.MIHOMO_ROOT), "-f", str(path)],
                capture_output=True, timeout=40, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ProfileImportError("profile_core_timeout", "Истекло время проверки профиля ядром Mihomo.",
                                     hint="Проверьте доступ роутера к геоданным и провайдерам правил.", status=504) from exc
    if result.returncode:
        output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        rule = re.search(r"rules\[(\d+)\]", output)
        if "invalid find process mode" in output.lower():
            hint = "Проверьте find-process-mode. Допустимые значения — off, strict и always."
        elif rule:
            hint = f"Ошибка в правиле №{int(rule[1]) + 1}. Проверьте его тип, группу и геоданные."
        elif re.search(r"(?i)geo(?:site|ip)|mmdb", output):
            hint = "Проверьте, доступны ли файлы GeoIP и GeoSite и скачивает ли их роутер."
        elif re.search(r"(?i)proxy\s*\[[^\]]+\]|unsupported proxy|unsupported transport", output):
            hint = "Проверьте протокол и транспорт узла в подписке и их поддержку установленным ядром."
        else:
            hint = "Откройте исходный конфиг в редакторе и запустите «Проверку» для просмотра журнала ядра."
        raise ProfileImportError("profile_core_rejected", "Ядро Mihomo отклонило профиль.", hint=hint)


def _prepare(entry, *, base, pasted="", validators=None):
    import yaml

    if entry.get("url"):
        try:
            body, meta = fetch_mihomo_profile_source(
                entry["url"], policy=policy(), user_agent=entry.get("user_agent", ""), validators=validators,
            )
        except HTTPError as exc:
            raise ProfileImportError("profile_fetch_http", f"Сервер подписки ответил HTTP {exc.code}.",
                                     field="url", hint="Проверьте ссылку и срок действия подписки.", status=502) from exc
        except (TimeoutError, URLError) as exc:
            raise ProfileImportError("profile_fetch_network", "Роутер не смог скачать профиль.",
                                     field="url", hint="Проверьте доступ к серверу подписки с роутера.", status=502) from exc
        except ValueError as exc:
            if str(exc).startswith("url_blocked:"):
                raise ProfileImportError("profile_url_blocked", "Адрес подписки заблокирован настройками роутера.",
                                         field="url", hint="Укажите доступную HTTP(S)-ссылку.") from exc
            raise
        if meta.get("not_modified"):
            return None, meta
    else:
        body, meta = pasted, {}
    source_format = entry.get("format")
    try:
        content = parse_mihomo_profile(body)
    except ValueError:
        if source_format == "mihomo" and is_xray_profile(body):
            raise ProfileImportError("profile_received_xray", "С этим User-Agent сервер вернул Xray JSON.",
                                     field="format", hint="Верните стандартный User-Agent для Mihomo или выберите «Авто» для переноса Xray JSON.")
    else:
        if source_format != "xray":
            return content, {**meta, "format": "mihomo", "warnings": []}
        raise ProfileImportError("profile_received_mihomo", "Сервер вернул профиль Mihomo YAML.",
                                 field="format", hint="Выберите «Авто» или «Mihomo YAML».")
    if source_format == "mihomo" or not is_xray_profile(body):
        if parse_subscription_links(body):
            raise ProfileImportError("profile_received_links", "Подписка вернула список узлов.",
                                     field="format", hint="Добавьте его через «Узел» или выберите User-Agent, для которого провайдер отдаёт полный профиль.")
        raise ProfileImportError("profile_format_unknown", "Ответ не удалось распознать как полный профиль.",
                                 field="url" if entry.get("url") else "", hint="Проверьте ссылку, формат и User-Agent.")
    try:
        base_config = _profile_yaml(base) or {}
    except yaml.YAMLError as exc:
        raise ProfileImportError("profile_base_invalid", "В текущем конфиге Mihomo ошибка YAML.",
                                 hint="Исправьте конфиг в редакторе или выберите готовый Mihomo YAML от провайдера.") from exc
    if not isinstance(base_config, dict):
        raise ValueError("Активная конфигурация Mihomo должна быть YAML-объектом.")
    content, profile, warnings = convert_xray_profile(
        body, base_config, profile_name=entry.get("profile_name", ""),
        allow_approximate=entry.get("allow_approximate", False),
    )
    return content, {**meta, "format": "xray", "profile_name": profile, "warnings": warnings}


def _install(config_file, path, original, content, commit, *, verify_dns=False):
    from services.mihomo_clash_client import MihomoClashClient
    from services.mihomo_clash_target import discover_mihomo_clash_target

    with runtime.CONFIG_LOCK:
        if path.read_text(encoding="utf-8") != original:
            raise ValueError("Профиль изменился во время обновления.")
        config_path = Path(config_file).absolute()
        client = None
        active = config_path.resolve() == path.resolve()
        if verify_dns and not active:
            raise ValueError("Активный профиль изменился во время обновления DNS.")
        if active:
            discovery = discover_mihomo_clash_target(config_file, str(runtime.MIHOMO_ROOT))
            if discovery.target is None:
                raise ValueError("Контроллер Mihomo недоступен для обновления активного профиля.")
            client = MihomoClashClient(discovery.target)
        runtime.create_backup_for_profile(path)
        _atomic_write_text(str(path), content)
        try:
            if client:
                client.reload_config_file(str(config_path))
                if verify_dns:
                    mihomo_dns.check_profile_dns_after_reload(content)
            commit()
        except Exception as exc:
            _atomic_write_text(str(path), original)
            if client:
                try:
                    client.reload_config_file(str(config_path))
                except Exception:
                    raise ValueError("Старая версия профиля восстановлена на диске. Проверьте состояние Mihomo.") from exc
            error = str(exc) if isinstance(exc, mihomo_dns.MihomoDnsError) else "Обновление не применилось."
            raise ValueError(f"{error} Старая версия профиля восстановлена.") from exc
        return client is not None


def create(state_dir, name, data, *, base):
    try:
        name = file_name(name)
    except ValueError as exc:
        raise ProfileImportError("profile_name_invalid", "Имя профиля содержит недопустимые символы.",
                                 field="name", hint="Введите имя без слешей и двоеточий.") from exc
    source_format = data.get("format") or "auto"
    if source_format not in {"auto", "mihomo", "xray"}:
        raise ValueError("Неизвестный формат профиля.")
    url, pasted = data.get("url") or "", data.get("text") or ""
    use_happ = data.get("user_agent_preset") == "happ"
    user_agent = happ_user_agent() if use_happ else data.get("user_agent") or ("INCY" if source_format == "xray" else "")
    selected_profile = data.get("profile_name") or ""
    if not all(isinstance(value, str) for value in (url, pasted, user_agent, selected_profile)):
        raise ValueError("Некорректные параметры источника профиля.")
    if len(pasted.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("subscription_too_large")
    invalid_agent = len(user_agent) > 256 or any(not 32 <= ord(char) <= 126 for char in user_agent)
    if use_happ and (not user_agent or invalid_agent):
        raise ProfileImportError("profile_happ_agent_invalid", "На роутере неверно задан выбранный User-Agent.",
                                 field="format", hint="Выберите «Свой User-Agent» и укажите значение от провайдера.")
    if invalid_agent:
        raise ProfileImportError("profile_agent_invalid", "Некорректный User-Agent подписки.",
                                 field="agent", hint="Используйте печатные ASCII-символы, цифры и пробелы.")
    url = url.strip()
    if bool(url) == bool(pasted.strip()):
        raise ValueError("Укажите ссылку или вставьте один JSON-профиль.")
    path = runtime.PROFILES_DIR / name
    if path.exists():
        raise FileExistsError(name)
    entry = {
        "url": url, "user_agent": user_agent, "format": source_format,
        "profile_name": selected_profile.strip(), "allow_approximate": data.get("allow_approximate") is True,
        "enabled": bool(url and data.get("auto_update") is True),
    }
    content, meta = _prepare(entry, base=base, pasted=pasted)
    _validate(content)
    now = time.time()
    entry.update({
        "format": meta["format"], "profile_name": meta.get("profile_name", ""),
        "warnings": meta["warnings"], "validator": meta.get("validators", {}),
        "interval_hours": _interval(data.get("interval_hours") or meta.get("profile_update_interval")),
        "revision": _hash(content), "last_success_ts": now,
        "has_dns": meta["format"] == "mihomo" and mihomo_dns.has_config_nameservers(content),
    })
    entry["next_update_ts"] = now + entry["interval_hours"] * 3600 if entry["enabled"] else None
    with _LOCK, runtime.CONFIG_LOCK:
        state = _read(state_dir)
        runtime.create_profile(name, content)
        try:
            state[name] = entry
            _write(state_dir, state)
        except Exception:
            path.unlink()
            raise
    return _public(entry)


def delete(state_dir, name):
    with _LOCK, runtime.CONFIG_LOCK:
        name = file_name(name)
        state = _read(state_dir)
        runtime.delete_profile(name)
        if state.pop(name, None) is not None:
            _write(state_dir, state)


def set_schedule(state_dir, name, data):
    with _LOCK:
        state = _read(state_dir)
        entry = state[file_name(name)]
        if not entry.get("url"):
            raise KeyError(name)
        if "enabled" in data:
            entry["enabled"] = data["enabled"] is True
        if "interval_hours" in data:
            entry["interval_hours"] = _interval(data["interval_hours"])
        entry["next_update_ts"] = time.time() + entry["interval_hours"] * 3600 if entry["enabled"] else None
        _write(state_dir, state)
        return _public(entry)


def refresh(state_dir, name, *, config_file, due_only=False):
    from services.mihomo_clash_cache import invalidate_shared_mihomo_cache

    with _LOCK:
        name = file_name(name)
        state = _read(state_dir)
        previous = state[name]
        if not previous.get("url"):
            raise KeyError(name)
        entry = dict(previous)
        now = time.time()
        if due_only and (not entry["enabled"] or (entry["next_update_ts"] or 0) > now):
            return None
        path = runtime.PROFILES_DIR / name
        changed = applied = False
        try:
            original = path.read_text(encoding="utf-8")
            dns_transaction = mihomo_dns.profile_dns_original(
                original, config_file=config_file, ui_state_dir=state_dir,
            ) if Path(config_file).resolve() == path.resolve() else None
            base = original if dns_transaction is None else dns_transaction
            if _hash(base) != entry["revision"]:
                raise ValueError("Профиль изменён вручную. Для дальнейшего обновления создайте профиль из ссылки заново.")
            content, meta = _prepare(entry, base=base, validators=entry.get("validator"))
            if content is not None and entry["format"] == "mihomo":
                content, preserved = _local_settings(content, base)
                if preserved:
                    meta["warnings"].append("Сохранены локальные входы и настройки контроллера Mihomo.")
            if content is not None:
                entry["warnings"] = meta["warnings"]
                entry["has_dns"] = entry["format"] == "mihomo" and mihomo_dns.has_config_nameservers(content)
                entry["revision"] = _hash(content)
            entry["validator"] = meta.get("validators") or entry.get("validator", {})
            entry["last_success_ts"] = now
            entry["last_error"] = ""
            entry["next_update_ts"] = now + entry["interval_hours"] * 3600 if entry["enabled"] else None
            state[name] = entry
            if content is not None and entry["revision"] != previous["revision"]:
                candidate = content if dns_transaction is None else mihomo_dns.preserve_profile_dns(original, content)
                _validate(candidate)

                def commit():
                    _write(state_dir, state)
                    if dns_transaction is not None:
                        mihomo_dns.update_profile_dns_snapshot(content, candidate, config_file=config_file, ui_state_dir=state_dir)

                applied = _install(config_file, path, original, candidate, commit,
                                   verify_dns=dns_transaction is not None)
                changed = True
            else:
                _write(state_dir, state)
        except Exception as exc:
            # Network exceptions may include the private subscription URL.
            entry = previous
            entry["last_error"] = str(exc)[:700] if isinstance(exc, ValueError) else "Не удалось скачать или проверить профиль."
            entry["next_update_ts"] = now + 900 if entry["enabled"] else None
            state[name] = entry
            _write(state_dir, state)
        if applied:
            try:
                invalidate_shared_mihomo_cache(namespaces={"status", "groups", "providers", "rules", "yaml", "dns"})
            except Exception:
                pass
        return {**_public(entry), "ok": not entry["last_error"], "changed": changed, "hot_applied": applied}


def refresh_due(state_dir, *, config_file):
    due = list_metadata(state_dir)
    for name, entry in due.items():
        if entry["enabled"] and float(entry["next_update_ts"] or 0) <= time.time():
            try:
                refresh(state_dir, name, config_file=config_file, due_only=True)
            except KeyError:
                continue
