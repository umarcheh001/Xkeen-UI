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
from urllib.error import HTTPError

from services import mihomo_dns, mihomo_runtime as runtime
from services.io.atomic import _atomic_write_json, _atomic_write_text
from services.mihomo_hwid_sub import fetch_mihomo_profile_source, get_device_info, happ_user_agent
from services.mihomo_xray_profile import convert_xray_profile
from services.subscription_source import (
    MAX_PROFILE_CONFIG_BYTES, MAX_PROFILE_SOURCE_BYTES, SourceError, describe_source, update_subscription_usage,
)
from services.url_policy import URLPolicy, env_flag


_LOCK = threading.RLock()
_STATE_FILE = "mihomo_profile_subscriptions.json"


ProfileImportError = SourceError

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


def _own_revision(content, items, draft=None):
    return _hash(content + json.dumps([items, draft], ensure_ascii=False, sort_keys=True))


def _removed_manual_group_names(saved, current):
    """Return Smart groups removed manually from the profile, if any."""

    saved = list(saved or [])
    current = list(current or [])
    saved_ids = [item.get("id") for item in saved]
    current_ids = [item.get("id") for item in current]
    current_id_set = set(current_ids)
    if saved_ids == current_ids or len(current_ids) > len(saved_ids):
        return ()
    if current_ids != [item_id for item_id in saved_ids if item_id in current_id_set]:
        return ()
    removed = [item for item in saved if item.get("id") not in current_id_set]
    if not removed or any(item.get("type") != "PROXY-GROUP" for item in removed):
        return ()
    return tuple(item["value"] for item in removed if isinstance(item.get("value"), str) and item["value"])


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
    from urllib.parse import urlsplit

    return {"managed": bool(entry.get("url")), "own_rules_conflict": (entry.get("own_rule_conflict") or {}).get("message"),
            "migration_host": urlsplit(entry.get("migration_url") or "").hostname,
            "can_restore_url": bool(entry.get("previous_url")),
            "template_last_success_ts": entry.get("template_last_success_ts"),
            "template_last_error": entry.get("template_last_error"),
            **({"subscription_usage": entry["subscription_usage"]} if entry.get("subscription_usage") else {}),
            **{key: entry.get(key) for key in (
        "format", "enabled", "interval_hours", "next_update_ts", "last_success_ts", "last_error", "warnings", "has_dns",
    )}}


def list_metadata(state_dir):
    return {name: _public(entry) for name, entry in _read(state_dir).items()}


ROUTER_SETTINGS = frozenset({
        "port", "socks-port", "redir-port", "tproxy-port", "mixed-port", "allow-lan", "bind-address",
        "lan-allowed-ips", "lan-disallowed-ips", "skip-auth-prefixes", "authentication", "listeners",
        "tun", "external-controller", "external-controller-unix", "external-controller-pipe",
        "external-controller-tls", "external-controller-cors", "tls", "secret", "external-ui",
        "external-ui-name", "external-ui-url", "interface-name", "routing-mark",
})


def _local_settings(content, original, *, initializing=False):
    import yaml

    current = _profile_yaml(original)
    if initializing and (not isinstance(current, dict) or not ROUTER_SETTINGS.intersection(current)):
        return content, False
    candidate = _profile_yaml(content)
    keys = ROUTER_SETTINGS
    if all((key in candidate) == (key in current) and candidate.get(key) == current.get(key) for key in keys):
        return content, False
    for key in keys:
        candidate.pop(key, None)
    candidate.update({key: value for key, value in current.items() if key in keys})
    return yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False), True


def _validate(content, *, home=None):
    import os

    binary = runtime._mihomo_binary()
    if not binary:
        raise ProfileImportError("profile_core_unavailable", "Ядро Mihomo недоступно.",
                                 hint="Проверьте установку Mihomo в разделе «Ядра».", status=503)
    if len(content.encode("utf-8")) > MAX_PROFILE_CONFIG_BYTES:
        raise ValueError("subscription_too_large")
    with tempfile.TemporaryDirectory(prefix="xkeen-mihomo-profile-") as directory:
        path = Path(directory) / "config.yaml"
        path.write_text(content, encoding="utf-8")
        try:
            result = subprocess.run(
                [binary, "-t", "-d", str(home or runtime.MIHOMO_ROOT), "-f", str(path)],
                capture_output=True, timeout=40, check=False,
                env={**os.environ, "SAFE_PATHS": str(runtime.MIHOMO_ROOT)} if home else None,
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


def _read_source(entry, *, pasted="", validators=None):
    url = entry.get("url") or ""
    field = "url" if url else ""
    body, meta = pasted, {}
    if url:
        try:
            options = {"request_headers": get_device_info()["headers"]} if entry.get("hwid") else {}
            body, meta = fetch_mihomo_profile_source(
                url, policy=policy(), user_agent=entry.get("user_agent", ""), validators=validators, **options,
            )
        except HTTPError as exc:
            raise ProfileImportError("profile_fetch_http", f"Сервер подписки ответил HTTP {exc.code}.",
                                     field=field, hint="Проверьте ссылку и срок действия подписки.", status=502) from exc
        except (ValueError, OSError) as exc:
            reason = str(getattr(exc, "reason", exc))
            if reason.startswith("url_blocked:"):
                raise ProfileImportError("profile_url_blocked", "Адрес подписки заблокирован настройками роутера.",
                                         field=field, hint="Укажите доступную HTTP(S)-ссылку.") from exc
            if reason == "subscription_too_large":
                raise ProfileImportError(reason, "Подписка превышает разрешённый размер.", field=field, status=413) from exc
            if not isinstance(exc, OSError):
                raise
            raise ProfileImportError("profile_fetch_network", "Роутер не смог скачать профиль.",
                                     field=field, hint="Проверьте доступ к серверу подписки с роутера.", status=502) from exc
        if meta.get("not_modified"):
            return None, meta
    headers = dict(meta.get("source_headers") or {})
    if meta.get("profile_update_interval"):
        headers.setdefault("profile-update-interval", meta["profile_update_interval"])
    if meta.get("content_type"):
        headers.setdefault("content-type", meta["content_type"])
    try:
        source = describe_source(body, url=url, headers=headers)
    except SourceError as exc:
        exc.field = field or "text"
        raise
    if meta.get("warnings"):
        source.warnings.extend(meta["warnings"])
    from services.mihomo_external_routing import proposal_fingerprint

    from services.mihomo_template_updates import migration_url

    return source, {"validators": meta.get("validators", {}), **source.public(), "user_agent": meta.get("user_agent", ""),
                    "routing_proposal": proposal_fingerprint(source),
                    "migration_url": migration_url(url, source.metadata),
                    "template_update_interval": headers.get("template-update-interval", "")}


def _source_snapshot(source, meta):
    return {"content": source.content, "metadata": source.metadata,
            "meta": {key: meta[key] for key in ("format", "warnings", "routing_proposal", "migration_url",
                                                "profile_update_interval", "validators") if key in meta}}


def _prepare(entry, *, base, pasted="", validators=None, downloaded=None, refreshing=False):
    import yaml

    source, meta = downloaded if downloaded is not None else _read_source(entry, pasted=pasted, validators=validators)
    if source is None:
        return None, meta
    requested = entry.get("format")
    selection = entry.get("graph_template")
    if entry.get("nodes_template"):
        from services.mihomo_router_universal import build_universal

        settings = entry["nodes_template"]
        content, _ = build_universal({}, base, template_text=settings["template"], local_template=True,
                                     external_template=True, use_template_dns=settings["template_dns"],
                                     allow_approximate=settings["approximate"], downloaded={"": (source, meta)})
        return content, {**meta, "format": "mihomo", "nodes_template": settings, "source_snapshot": _source_snapshot(source, meta)}
    if selection:
        from services.mihomo_profile_graph import compose

        if source.format != "mihomo" or requested == "xray":
            raise ProfileImportError("profile_chain_changed", "Для выбранного шаблона нужен полный профиль Mihomo YAML.",
                                     field="format")
        content, graph_template, summary, warnings = compose(source, selection["template"], base, selection)
        return content, {**meta, "graph_template": graph_template, "graph_summary": summary,
                         "source_snapshot": _source_snapshot(source, meta) if selection.get("catalog") or selection.get("schedule") else None,
                         "warnings": [*meta["warnings"], *selection["warnings"], *warnings]}
    if source.format == "mihomo":
        if requested != "xray":
            content = source.content
            if entry.get("url") and base:
                try:
                    content, preserved = _local_settings(content, base, initializing=not refreshing)
                except yaml.YAMLError as exc:
                    raise ProfileImportError("profile_base_invalid", "В текущем конфиге Mihomo ошибка YAML.",
                                             hint="Исправьте текущий config.yaml в редакторе.") from exc
                if preserved:
                    meta = {**meta, "warnings": [*meta["warnings"],
                        "Сохранены локальные входы и настройки контроллера Mihomo."]}
            return content, meta
        raise ProfileImportError("profile_received_mihomo", "Сервер вернул профиль Mihomo YAML.",
                                 field="format", hint="Выберите «Авто» или «Mihomo YAML».")
    if source.format in {"share-links", "mihomo-nodes", "xray-nodes", "sing-box"}:
        raise ProfileImportError("profile_received_links", "Источник поддерживается в импорте узлов.",
                                 field="format", hint="Откройте «Импорт в Mihomo» или запросите полный профиль у провайдера.")
    if source.format != "xray":
        raise source.error(field="url" if entry.get("url") else "text")
    if requested == "mihomo":
        raise ProfileImportError("profile_received_xray", "С этим User-Agent сервер вернул Xray JSON.",
                                 field="format", hint="Верните стандартный User-Agent для Mihomo или выберите «Авто» для переноса Xray JSON.")
    try:
        base_config = _profile_yaml(base) or {}
    except yaml.YAMLError as exc:
        raise ProfileImportError("profile_base_invalid", "В текущем конфиге Mihomo ошибка YAML.",
                                 hint="Исправьте конфиг в редакторе или выберите готовый Mihomo YAML от провайдера.") from exc
    if not isinstance(base_config, dict):
        raise ValueError("Активная конфигурация Mihomo должна быть YAML-объектом.")
    content, profile, warnings = convert_xray_profile(
        source.content, base_config, profile_name=entry.get("profile_name", ""),
        allow_approximate=entry.get("allow_approximate", False),
    )
    return content, {**meta, "format": "xray", "profile_name": profile, "warnings": [*meta["warnings"], *warnings]}


def _install(config_file, path, original, content, commit, *, verify_dns=False, geo_assets=None):
    from services.mihomo_clash_client import MihomoClashClient
    from services.mihomo_clash_target import discover_mihomo_clash_target
    from services.mihomo_update_resources import install_geodata
    from services import mihomo_own_rules as rules

    with runtime.CONFIG_LOCK:
        if path.read_text(encoding="utf-8") != original:
            raise ValueError("Профиль изменился во время обновления.")
        effective, rows = rules.storage_parts(content)
        config_path = Path(config_file).absolute()
        client = None
        active = config_path.resolve() == path.resolve()
        if verify_dns and not active:
            raise ValueError("Активный профиль изменился во время обновления DNS.")
        if active and effective != original:
            discovery = discover_mihomo_clash_target(config_file, str(runtime.MIHOMO_ROOT))
            if discovery.target is None:
                raise ValueError("Контроллер Mihomo недоступен для обновления активного профиля.")
            client = MihomoClashClient(discovery.target)
        runtime.create_backup_for_profile(path)
        previous_rows = rules.load_records(path)
        if effective != original:
            rules.write_profile(path, effective, rows=rows or [])
        else:
            rules.save_records(path, rows or [])
        try:
            with install_geodata(geo_assets):
                if client:
                    client.reload_config_file(str(config_path))
                    if verify_dns:
                        mihomo_dns.check_profile_dns_after_reload(content)
                commit()
        except Exception as exc:
            if effective != original:
                _atomic_write_text(str(path), original)
            rules.save_records(path, previous_rows)
            if client:
                try:
                    client.reload_config_file(str(config_path))
                except Exception:
                    raise ValueError("Старая версия профиля восстановлена на диске. Проверьте состояние Mihomo.") from exc
            error = str(exc) if isinstance(exc, mihomo_dns.MihomoDnsError) else "Обновление не применилось."
            raise ValueError(f"{error} Старая версия профиля восстановлена.") from exc
        if client:
            try:
                from services.mihomo_clash_cache import invalidate_shared_mihomo_cache

                invalidate_shared_mihomo_cache(namespaces={"status", "groups", "providers", "rules", "yaml", "dns"})
            except Exception:
                pass
        return client is not None


def _source_options(data):
    from services import happ_links

    source_format = data.get("format") or "auto"
    if source_format not in ("auto", "mihomo", "xray"):
        raise ValueError("Неизвестный формат профиля.")
    url, pasted = data.get("url") or "", data.get("text") or ""
    use_happ = data.get("user_agent_preset") == "happ"
    use_hwid = data.get("user_agent_preset") == "hwid"
    user_agent = happ_user_agent() if use_happ else data.get("user_agent") or ("INCY" if source_format == "xray" and not use_hwid else "")
    selected_profile = data.get("profile_name") or ""
    if not all(isinstance(value, str) for value in (url, pasted, user_agent, selected_profile)):
        raise ValueError("Некорректные параметры источника профиля.")
    if len(pasted.encode("utf-8")) > MAX_PROFILE_SOURCE_BYTES:
        raise SourceError("subscription_too_large", "Подписка превышает разрешённый размер.", field="text", status=413)
    invalid_agent = len(user_agent) > 256 or any(not 32 <= ord(char) <= 126 for char in user_agent)
    if use_happ and (not user_agent or invalid_agent):
        raise ProfileImportError("profile_happ_agent_invalid", "На роутере неверно задан выбранный User-Agent.",
                                 field="format", hint="Выберите «Свой User-Agent» и укажите значение от провайдера.")
    if invalid_agent:
        raise ProfileImportError("profile_agent_invalid", "Некорректный User-Agent подписки.",
                                 field="agent", hint="Используйте печатные ASCII-символы, цифры и пробелы.")
    url = happ_links.normalize_happ_deep_link(url)
    if not url and len(pasted.strip().splitlines()) == 1 and happ_links.is_happ_deep_link(pasted):
        url, pasted = happ_links.normalize_happ_deep_link(pasted), ""
    if bool(url) == bool(pasted.strip()):
        raise ValueError("Укажите ссылку или вставьте содержимое подписки.")
    return {
        "url": url, "user_agent": user_agent, "format": source_format,
        "profile_name": selected_profile.strip(), "allow_approximate": data.get("allow_approximate") is True,
        "hwid": use_hwid,
        "enabled": bool(url and data.get("auto_update") is True),
    }, pasted


def inspect_source(data):
    entry, pasted = _source_options(data)
    source, _ = _read_source(entry, pasted=pasted)
    result = source.public()
    if source.format in {"html", "age", "routing-json", "routing-link", "unknown"}:
        error = source.error(field="url" if entry.get("url") else "text")
        result["issue"] = {"code": error.code, "message": str(error), "field": error.field, "hint": error.hint}
    return result


def create(state_dir, name, data, *, base):
    try:
        name = file_name(name)
    except ValueError as exc:
        raise ProfileImportError("profile_name_invalid", "Имя профиля содержит недопустимые символы.",
                                 field="name", hint="Введите имя без слешей и двоеточий.") from exc
    entry, pasted = _source_options(data)
    path = runtime.PROFILES_DIR / name
    if path.exists():
        raise FileExistsError(name)
    content, meta = _prepare(entry, base=base, pasted=pasted)
    _validate(content)
    return save_prepared(state_dir, name, entry, data, content, meta)


def save_prepared(state_dir, name, entry, data, content, meta):
    from services import mihomo_own_rules as rules

    if entry.get("url"):
        content = rules.without_marker(content)
    elif rules.has_marker(content):
        entry["own_rules"] = rules.read(content)[1]
    path = runtime.PROFILES_DIR / name
    now = time.time()
    entry.update({
        "format": meta["format"], "profile_name": meta.get("profile_name", ""),
        "warnings": meta["warnings"], "validator": meta.get("validators", {}),
        "interval_hours": _interval(data.get("interval_hours") or meta.get("profile_update_interval")),
        "revision": _hash(rules.without_marker(content)), "last_success_ts": now,
        "has_dns": meta["format"] == "mihomo" and mihomo_dns.has_config_nameservers(content),
        "routing_proposal": meta.get("routing_proposal", ""),
    })
    update_subscription_usage(entry, meta.get("subscription_usage"))
    for key in ("graph_template", "nodes_template"):
        if key in meta:
            entry[key] = meta[key]
    if meta.get("source_snapshot"):
        entry["source_snapshot"] = meta["source_snapshot"]
    if meta.get("migration_url"):
        entry["migration_url"] = meta["migration_url"]
    entry["next_update_ts"] = now + entry["interval_hours"] * 3600 if entry["enabled"] else None
    with _LOCK, runtime.CONFIG_LOCK:
        state = _read(state_dir)
        if entry.get("graph_template", {}).get("uses_http"):
            from services.mihomo_profile_graph import prepare_cache

            prepare_cache(runtime.MIHOMO_ROOT)
        runtime.create_profile(name, content)
        try:
            state[name] = entry
            _write(state_dir, state)
        except Exception:
            path.unlink()
            rules.save_records(path, [])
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


def own_rules(state_dir, name, data=None, *, config_file):
    from services import mihomo_own_rules as rules

    name = file_name(name)
    path = runtime.PROFILES_DIR / name
    with _LOCK, runtime.CONFIG_LOCK:
        original = path.read_text(encoding="utf-8")
        active = Path(config_file).resolve() == path.resolve()
        dns_original = mihomo_dns.profile_dns_original(
            original, config_file=config_file, ui_state_dir=state_dir, include_managed=True,
        ) if active else None
        base = dns_original if dns_original is not None else original
        state = _read(state_dir)
        entry = state.get(name, {})
        try:
            saved_rows = entry.get("own_rules") if "own_rules" in entry else None
            if saved_rows is None and not rules.has_marker(original):
                saved_rows = [row for row in rules.load_records(path) if "id" in row]
            clean, previous = rules.read_profile(path, original, allow_edits=True)
            if saved_rows is not None and [item["id"] for item in saved_rows] != [item["id"] for item in previous]:
                removed_group_names = _removed_manual_group_names(saved_rows, previous)
                if not removed_group_names:
                    raise rules.edited_error()
                original_before_reconcile = original
                records_before_reconcile = rules.load_records(path)
                state_before_reconcile = json.loads(json.dumps(state))
                sanitized = rules.remove_proxy_group_references(original, removed_group_names)
                try:
                    if sanitized != original:
                        _atomic_write_text(str(path), sanitized)
                        original = sanitized
                        if dns_original is not None:
                            dns_original = rules.remove_proxy_group_references(dns_original, removed_group_names)
                        base = dns_original if dns_original is not None else original
                    entry = {**entry, "own_rules": previous, "revision": _hash(base)}
                    state[name] = entry
                    if not rules.has_marker(original):
                        rules.save_records(path, previous)
                    _write(state_dir, state)
                except Exception:
                    if sanitized != original_before_reconcile:
                        _atomic_write_text(str(path), original_before_reconcile)
                    rules.save_records(path, records_before_reconcile)
                    _write(state_dir, state_before_reconcile)
                    raise
        except SourceError as exc:
            if exc.code != "profile_edited":
                raise
            raise SourceError("own_rules_changed", "Правки YAML затронули правила, которыми управляет панель.",
                              hint="Восстановите эти правила в YAML или из резервной копии.", status=409) from exc
        # Rule edits can be merged into the live YAML. A provider refresh replaces the
        # source, so retain the old revision if a manual edit already put it on hold.
        source_bound = bool(entry.get("url") or entry.get("graph_template") or entry.get("nodes_template"))
        profile_changed = bool(entry.get("revision") and entry["revision"] != _hash(base))
        source_changed = source_bound and profile_changed
        draft = None if source_changed else entry.get("rule_draft")
        revision = _own_revision(original, previous, draft)
        conflict = None if source_changed else entry.get("own_rule_conflict")
        if data is None:
            return {"rules": previous if draft is None else draft, "revision": revision, "conflict": conflict,
                    "profile_changed": profile_changed,
                    "smart_supported": rules.smart_supported(state_dir),
                    **rules.choices(clean, root=runtime.MIHOMO_ROOT)}
        if data.get("revision") != revision:
            raise SourceError("profile_edited", "Профиль изменился во время редактирования.", status=409)
        items = rules.normalize(data.get("rules"), previous, allow_disable=data.get("allow_disable") is True)
        items = rules.discard_empty_provider_filters(clean, items)
        if any(item["type"] == rules.GROUP_ITEM_TYPE and item not in previous for item in items) and not rules.smart_supported(state_dir):
            raise SourceError("smart_unsupported", "Установленное ядро не поддерживает Smart-группы.", field="rules")
        if conflict and conflict.get("template"):
            rules.check_references(items, conflict)
            state[name] = {**entry, "rule_draft": items}
            _write(state_dir, state)
            return {"rules": items, "revision": _own_revision(original, previous, items), "draft": True}
        if entry.get("url") and conflict and data.get("retry_update") is True:
            result = refresh(state_dir, name, config_file=config_file, proposed_rules=items)
            if not result["ok"]:
                error = SourceError("own_rule_conflict", result["last_error"], field="rules", status=409)
                error.details = _read(state_dir).get(name, {}).get("own_rule_conflict")
                raise error
            return {"rules": items, "revision": _own_revision(path.read_text(encoding="utf-8"), items), **result}
        if items == previous and not rules.has_marker(base):
            return {"rules": items, "revision": revision, "changed": False}
        candidate = rules.apply(clean, items)
        with_dns = dns_original is not None
        if with_dns:
            restore_base, _ = rules.read_profile(path, dns_original, allow_edits=True)
            content = rules.apply(restore_base, items)
        else:
            content = candidate
        _validate(candidate)

        def commit():
            if items or entry.get("url") or entry.get("format"):
                state[name] = {**entry, "own_rules": items}
                if not source_changed:
                    state[name]["revision"] = _hash(rules.without_marker(content))
            else:
                state.pop(name, None)
            _commit_config(state_dir, state, config_file, content, candidate, with_dns=with_dns)

        applied = _install(config_file, path, original, candidate, commit, verify_dns=with_dns)
        return {"rules": items, "revision": _own_revision(rules.without_marker(candidate), items),
                "changed": True, "hot_applied": applied}


def copy_as_local(name, destination):
    from services import mihomo_own_rules as rules
    from services.mihomo_subscription_providers import freeze_for_backup

    with runtime.CONFIG_LOCK:
        name = file_name(name)
        path = runtime.PROFILES_DIR / name
        content = runtime.get_profile_content(name)
        try:
            exported = rules.export_profile(path, content, require_rules=True)
        except SourceError as exc:
            if exc.code != "profile_edited":
                raise
            raise SourceError("own_rules_changed", "Не удалось перенести изменённые правила в копию.",
                              hint="Текущую конфигурацию можно скачать в YAML.", status=409) from exc
        runtime.create_profile(file_name(destination), freeze_for_backup(exported, runtime.MIHOMO_ROOT))


def restore_backup(state_dir, filename, *, config_file):
    from services import mihomo_own_rules as rules

    with _LOCK, runtime.CONFIG_LOCK:
        backup = runtime.read_backup(filename)
        _, items = rules.read_profile(runtime.BACKUP_DIR / filename, backup)
        state = _read(state_dir)
        runtime.ensure_mihomo_layout()
        path = Path(config_file).resolve()
        name = path.name
        entry = state.get(name, {})
        original = path.read_text(encoding="utf-8")
        previous_rows = rules.load_records(path)
        runtime.restore_backup(filename)
        if items or entry.get("own_rules") or "rule_draft" in entry or entry.get("own_rule_conflict"):
            try:
                if items or entry.get("url") or entry.get("format"):
                    state[name] = {**entry, "own_rules": items, "revision": _hash(rules.without_marker(backup)),
                                   "validator": {}, "last_error": "",
                                   "has_dns": entry.get("format") == "mihomo" and mihomo_dns.has_config_nameservers(backup)}
                    state[name].pop("own_rule_conflict", None)
                    state[name].pop("rule_draft", None)
                else:
                    state.pop(name, None)
                _write(state_dir, state)
            except Exception:
                _atomic_write_text(str(path), original)
                rules.save_records(path, previous_rows)
                raise


def rules_for_rebuild(state_dir, path, content):
    from services import mihomo_own_rules as rules

    entry = _read(state_dir).get(path.name, {})
    if (entry.get("url") or entry.get("own_rules") or "rule_draft" in entry) and entry.get("revision") != _hash(content):
        raise rules.edited_error()
    if "rule_draft" in entry:
        return entry["rule_draft"]
    _, items = rules.read_profile(path, content)
    if entry.get("own_rules", items) != items:
        raise rules.edited_error()
    return items


def apply_template_rules(state_dir, path, base, content, items):
    from services import mihomo_own_rules as rules

    try:
        return rules.apply(content, items)
    except rules.RuleConflict as exc:
        with _LOCK:
            state = _read(state_dir)
            entry = state.get(path.name, {})
            if not entry.get("revision") or entry["revision"] == _hash(base):
                state[path.name] = {**entry, "revision": _hash(base),
                                    "own_rule_conflict": {**exc.details, "template": True}}
                _write(state_dir, state)
        exc.hint = "Откройте «Свои правила» этого профиля, сохраните новую привязку и повторите сборку шаблона."
        raise


def commit_template_rules(state_dir, config_file, path, base, candidate, items, *, with_dns):
    from services import mihomo_own_rules as rules

    base, candidate = rules.without_marker(base), rules.without_marker(candidate)
    state = _read(state_dir)
    entry = state.get(path.name, {})
    if items or "rule_draft" in entry or entry.get("own_rule_conflict"):
        entry.update(own_rules=items, revision=_hash(base))
        entry.pop("own_rule_conflict", None)
        entry.pop("rule_draft", None)
        state[path.name] = entry
        _commit_config(state_dir, state, config_file, base, candidate, with_dns=with_dns)
    elif with_dns:
        mihomo_dns.update_profile_dns_snapshot(base, candidate, config_file=config_file, ui_state_dir=state_dir)


def save_generated(state_dir, config_file, content, save_config):
    from services import mihomo_own_rules as rules

    with _LOCK, runtime.CONFIG_LOCK:
        path = Path(config_file).resolve()
        original = path.read_text(encoding="utf-8") if path.is_file() else ""
        dns_base = mihomo_dns.profile_dns_original(original, config_file=config_file, ui_state_dir=state_dir)
        base = dns_base if dns_base is not None else original
        items = rules_for_rebuild(state_dir, path, base)
        entry = _read(state_dir).get(path.name, {})
        if not items and "rule_draft" not in entry:
            save_config(content)
            return content

        rebuilt = apply_template_rules(state_dir, path, base, rules.read(content)[0], items)
        candidate = mihomo_dns.preserve_profile_dns(original, rebuilt) if dns_base is not None else rebuilt
        _validate(candidate)
        candidate, rows = rules.storage_parts(candidate)
        previous_rows = rules.load_records(path)
        try:
            save_config(candidate)
            rules.save_records(path, rows or [])
            commit_template_rules(state_dir, config_file, path, rebuilt, candidate, items, with_dns=dns_base is not None)
        except Exception:
            _atomic_write_text(str(path), original)
            rules.save_records(path, previous_rows)
            raise
        return candidate


def _commit_config(state_dir, state, config_file, content, candidate, *, with_dns):
    from services import mihomo_own_rules as rules

    previous = _read(state_dir) if with_dns else None
    _write(state_dir, state)
    if with_dns:
        try:
            mihomo_dns.update_profile_dns_snapshot(rules.without_marker(content), rules.without_marker(candidate),
                                                   config_file=config_file, ui_state_dir=state_dir)
        except Exception:
            _write(state_dir, previous)
            raise


def refresh(state_dir, name, *, config_file, due_only=False, proposed_rules=None, templates_dir=None,
            template_only=False, migration=None):
    from services import mihomo_own_rules as rules
    from services import mihomo_template_updates as templates
    from services.subscription_source import SubscriptionSource

    with _LOCK:
        name = file_name(name)
        state = _read(state_dir)
        previous = state[name]
        selection_key = "nodes_template" if previous.get("nodes_template") else "graph_template"
        if not previous.get("url") and not previous.get(selection_key):
            raise KeyError(name)
        entry = dict(previous)
        now = time.time()
        target = None
        if migration:
            if migration not in {"accept", "restore"}:
                raise ValueError("Неизвестное действие для адреса подписки.")
            target = previous.get("migration_url" if migration == "accept" else "previous_url")
            if not target:
                raise ValueError("Адрес для перехода отсутствует.")
        source_due = not template_only and bool(entry.get("url")) and (not due_only or (
            entry["enabled"] and (entry["next_update_ts"] or 0) <= now))
        selection = entry.get(selection_key)
        active = Path(config_file).resolve() == (runtime.PROFILES_DIR / name).resolve()
        binding_added = False
        if selection and (active or not due_only) and not (selection.get("catalog") or selection.get("schedule")):
            binding = templates.existing_binding(templates_dir, template=selection["template"])
            if binding:
                selection = {**selection, "catalog": binding}
                entry[selection_key] = selection
                binding_added = True
        next_template, schedule = (templates.selected(selection, templates_dir, now=now) if selection and
                                   (active or not due_only) and (not due_only or (entry.get("template_retry_ts") or 0) <= now)
                                   else (None, None))
        template_changed = next_template is not None and next_template != selection["template"]
        if not source_due and not template_changed:
            if binding_added or (schedule is not None and schedule != selection.get("schedule")):
                if schedule is not None:
                    entry[selection_key] = {**selection, "schedule": schedule}
                state[name] = entry
                _write(state_dir, state)
            return None
        if schedule is not None or template_changed:
            entry[selection_key] = {**selection, "template": next_template,
                                       **({"schedule": schedule} if schedule is not None else {})}
        path = runtime.PROFILES_DIR / name
        changed = applied = False
        try:
            original = path.read_text(encoding="utf-8")
            dns_transaction = mihomo_dns.profile_dns_original(
                original, config_file=config_file, ui_state_dir=state_dir,
            ) if Path(config_file).resolve() == path.resolve() else None
            base = original if dns_transaction is None else dns_transaction
            if _hash(base) != entry["revision"]:
                raise rules.edited_error()
            clean, embedded_rules = rules.read_profile(path, base)
            saved_rules = entry.get("own_rules", embedded_rules)
            if saved_rules != embedded_rules:
                raise rules.edited_error()
            items = saved_rules if proposed_rules is None else proposed_rules
            if target:
                entry["url"] = target
                entry["validator"] = {}
                if migration == "restore":
                    entry.update(previous.get("previous_request") or {})
                elif not templates.same_origin(previous["url"], target):
                    entry.update(hwid=False, user_agent="")
            downloaded = (_read_source(entry, validators=entry.get("validator") if proposed_rules is None else None)
                          if source_due else (None, {}))
            if downloaded[0] is None and template_changed:
                snapshot = entry.get("source_snapshot")
                if snapshot:
                    cached = SubscriptionSource(snapshot["meta"]["format"], snapshot["content"], "", snapshot["metadata"],
                                                list(snapshot["meta"].get("warnings", [])))
                    downloaded = cached, {**snapshot["meta"], **downloaded[1]}
                elif entry.get("url"):
                    downloaded = _read_source(entry)
                else:
                    raise ValueError("Исходный YAML для пересборки отсутствует. Повторите импорт.")
            content, meta = _prepare(entry, base=clean, downloaded=downloaded, refreshing=True)
            if content is None and proposed_rules is not None:
                raise ValueError("Подписка не вернула конфигурацию для перепривязки правила.")
            if content is not None:
                if selection and active:
                    from services.mihomo_update_resources import prepare_rules

                    content = prepare_rules(content)
                content = rules.apply(rules.without_marker(content), items)
                if selection_key in meta:
                    entry[selection_key] = meta[selection_key]
                if meta.get("source_snapshot"):
                    entry["source_snapshot"] = meta["source_snapshot"]
                entry["own_rules"] = items
                entry["warnings"] = meta["warnings"]
                proposal = meta.get("routing_proposal", "")
                if entry.get("routing_proposal", "") != proposal:
                    entry["warnings"].append("Предложение маршрутизации провайдера изменилось. Сохраняется вручную выбранный профиль.")
                entry["routing_proposal"] = proposal
                entry["has_dns"] = entry["format"] == "mihomo" and mihomo_dns.has_config_nameservers(content)
                entry["revision"] = _hash(rules.without_marker(content))
            if migration:
                if content is None:
                    raise ValueError("Новый адрес не вернул профиль.")
                if migration == "accept":
                    entry["previous_url"] = previous["url"]
                    entry["previous_request"] = {key: previous.get(key) for key in ("hwid", "user_agent")}
                else:
                    entry.pop("previous_url", None)
                    entry.pop("previous_request", None)
            if source_due:
                if "migration_url" in meta:
                    entry["migration_url"] = meta["migration_url"]
                elif migration:
                    entry.pop("migration_url", None)
            received = meta.get("validators", {})
            if not (entry.get("own_rule_conflict") or {}).get("template"):
                entry.pop("own_rule_conflict", None)
            if content is None:
                entry["validator"] = {**entry.get("validator", {}), **{key: value for key, value in received.items() if value}}
            else:
                entry["validator"] = received
            if source_due:
                update_subscription_usage(entry, meta.get("subscription_usage"), not_modified=meta.get("not_modified", False))
                entry.update(last_success_ts=now, last_error="")
            if template_changed:
                entry.pop("template_retry_ts", None)
                entry.update(template_last_success_ts=now, template_last_error="")
            if source_due:
                entry["next_update_ts"] = now + entry["interval_hours"] * 3600 if entry["enabled"] else None
            state[name] = entry
            if content is not None and (entry["revision"] != previous["revision"]
                                        or rules.storage_parts(content)[1] != (rules.load_records(path) or None)):
                candidate = content if dns_transaction is None else mihomo_dns.preserve_profile_dns(original, content)
                geo_assets = {}
                if selection and active:
                    from services.mihomo_update_resources import geodata_candidate, validation_home

                    geo_assets = geodata_candidate(candidate, original)
                    if geo_assets:
                        with validation_home(runtime.MIHOMO_ROOT, geo_assets) as home:
                            _validate(candidate, home=home)
                if not geo_assets:
                    _validate(candidate)
                if entry.get("graph_template", {}).get("uses_http"):
                    from services.mihomo_profile_graph import prepare_cache

                    prepare_cache(runtime.MIHOMO_ROOT)

                def commit():
                    _commit_config(state_dir, state, config_file, content, candidate, with_dns=dns_transaction is not None)

                applied = _install(config_file, path, original, candidate, commit,
                                   verify_dns=dns_transaction is not None, **({"geo_assets": geo_assets} if geo_assets else {}))
                changed = True
            else:
                _write(state_dir, state)
            if template_changed and templates_dir:
                try:
                    templates.accepted(templates_dir, selection.get("catalog"), next_template)
                except OSError:
                    pass
        except Exception as exc:
            # Network exceptions may include the private subscription URL.
            entry = previous
            if isinstance(exc, rules.RuleConflict):
                entry["own_rule_conflict"] = exc.details
            error = str(exc)[:700] if isinstance(exc, ValueError) else "Не удалось скачать или проверить профиль."
            if getattr(exc, "code", None) == "profile_edited":
                error += " " + exc.hint
            if source_due:
                entry["last_error"] = error
            if source_due:
                entry["next_update_ts"] = now + 900 if entry["enabled"] else None
            if template_changed and templates_dir:
                try:
                    templates.report_failure(templates_dir, selection.get("catalog"), next_template, error)
                except OSError:
                    pass
            if template_changed and schedule:
                entry[selection_key] = {**selection, "schedule": {**selection["schedule"],
                    "next_update_ts": now + templates.RETRY_SECONDS, "last_error": error}}
            if template_changed:
                entry["template_last_error"] = error
                entry["template_retry_ts"] = now + templates.RETRY_SECONDS
            state[name] = entry
            _write(state_dir, state)
            return {**_public(entry), "ok": False, "changed": False, "hot_applied": False, "last_error": error}
        return {**_public(entry), "ok": True, "changed": changed, "hot_applied": applied}


def refresh_due(state_dir, *, config_file, templates_dir=None):
    active = Path(config_file).resolve()
    for name, entry in _read(state_dir).items():
        if ((entry.get("graph_template") or entry.get("nodes_template")) and (runtime.PROFILES_DIR / name).resolve() == active) or (
            entry.get("enabled") and float(entry.get("next_update_ts") or 0) <= time.time()
        ):
            try:
                refresh(state_dir, name, config_file=config_file, due_only=True, templates_dir=templates_dir)
            except KeyError:
                continue
