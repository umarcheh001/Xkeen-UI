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
from services.subscription_source import MAX_PROFILE_CONFIG_BYTES, MAX_PROFILE_SOURCE_BYTES, SourceError, describe_source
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
    return {"managed": bool(entry.get("url")), "own_rules_conflict": (entry.get("own_rule_conflict") or {}).get("message"),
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


def _local_settings(content, original):
    import yaml

    candidate = _profile_yaml(content)
    current = _profile_yaml(original)
    keys = ROUTER_SETTINGS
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
    if len(content.encode("utf-8")) > MAX_PROFILE_CONFIG_BYTES:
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


def _read_source(entry, *, pasted="", validators=None):
    url = entry.get("url") or ""
    field = "url" if url else ""
    body, meta = pasted, {}
    if url:
        try:
            if url.lower().startswith("happ://crypt"):
                from services.xray_subscriptions import fetch_subscription_body_for_xray

                body, headers, details = fetch_subscription_body_for_xray(url)
                meta = {"source_headers": headers, "warnings": details.get("warnings", [])}
            else:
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

    return source, {"validators": meta.get("validators", {}), **source.public(), "user_agent": meta.get("user_agent", ""),
                    "routing_proposal": proposal_fingerprint(source),
                    "template_update_interval": headers.get("template-update-interval", "")}


def _prepare(entry, *, base, pasted="", validators=None, downloaded=None):
    import yaml

    source, meta = downloaded if downloaded is not None else _read_source(entry, pasted=pasted, validators=validators)
    if source is None:
        return None, meta
    requested = entry.get("format")
    if source.format == "mihomo":
        if requested != "xray":
            return source.content, meta
        raise ProfileImportError("profile_received_mihomo", "Сервер вернул профиль Mihomo YAML.",
                                 field="format", hint="Выберите «Авто» или «Mihomo YAML».")
    if source.format in {"share-links", "mihomo-nodes", "xray-nodes", "sing-box"}:
        raise ProfileImportError("profile_received_links", "Источник поддерживается в импорте узлов.",
                                 field="format", hint="Откройте «Узел» или запросите полный профиль у провайдера.")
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
        if client:
            try:
                from services.mihomo_clash_cache import invalidate_shared_mihomo_cache

                invalidate_shared_mihomo_cache(namespaces={"status", "groups", "providers", "rules", "yaml", "dns"})
            except Exception:
                pass
        return client is not None


def _source_options(data):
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
    url = url.strip()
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
    elif content.startswith(rules.MARKER):
        entry["own_rules"] = rules.read(content)[1]
    path = runtime.PROFILES_DIR / name
    now = time.time()
    entry.update({
        "format": meta["format"], "profile_name": meta.get("profile_name", ""),
        "warnings": meta["warnings"], "validator": meta.get("validators", {}),
        "interval_hours": _interval(data.get("interval_hours") or meta.get("profile_update_interval")),
        "revision": _hash(content), "last_success_ts": now,
        "has_dns": meta["format"] == "mihomo" and mihomo_dns.has_config_nameservers(content),
        "routing_proposal": meta.get("routing_proposal", ""),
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


def own_rules(state_dir, name, data=None, *, config_file):
    from services import mihomo_own_rules as rules

    name = file_name(name)
    path = runtime.PROFILES_DIR / name
    with _LOCK:
        original = path.read_text(encoding="utf-8")
        active = Path(config_file).resolve() == path.resolve()
        base = original
        if active:
            base = mihomo_dns.profile_dns_original(original, config_file=config_file, ui_state_dir=state_dir) or original
        state = _read(state_dir)
        entry = state.get(name, {})
        if entry.get("revision") and entry["revision"] != _hash(base):
            raise rules.edited_error()
        clean, previous = rules.read(base)
        draft = entry.get("rule_draft")
        revision = _hash(original if draft is None else original + json.dumps(draft))
        conflict = entry.get("own_rule_conflict")
        if data is None:
            return {"rules": previous if draft is None else draft, "revision": revision, "conflict": conflict,
                    **rules.choices(clean)}
        if data.get("revision") != revision:
            raise SourceError("profile_edited", "Профиль изменился во время редактирования.", status=409)
        items = rules.normalize(data.get("rules"), previous, allow_disable=data.get("allow_disable") is True)
        if conflict and conflict.get("template"):
            rules.check_references(items, conflict)
            state[name] = {**entry, "rule_draft": items}
            _write(state_dir, state)
            return {"rules": items, "revision": _hash(original + json.dumps(items)), "draft": True}
        if entry.get("url") and conflict and data.get("retry_update") is True:
            result = refresh(state_dir, name, config_file=config_file, proposed_rules=items)
            if not result["ok"]:
                error = SourceError("own_rule_conflict", result["last_error"], field="rules", status=409)
                error.details = _read(state_dir).get(name, {}).get("own_rule_conflict")
                raise error
            return {"rules": items, "revision": _hash(path.read_text(encoding="utf-8")), **result}
        if items == previous:
            return {"rules": items, "revision": revision, "changed": False}
        content = rules.apply(clean, items)
        with_dns = base != original
        candidate = mihomo_dns.preserve_profile_dns(original, content) if with_dns else content
        _validate(candidate)

        def commit():
            if items or entry.get("url") or entry.get("format"):
                state[name] = {**entry, "own_rules": items, "revision": _hash(content)}
            else:
                state.pop(name, None)
            _commit_config(state_dir, state, config_file, content, candidate, with_dns=with_dns)

        applied = _install(config_file, path, original, candidate, commit, verify_dns=with_dns)
        return {"rules": items, "revision": _hash(candidate), "changed": True, "hot_applied": applied}


def copy_as_local(name, destination):
    from services.mihomo_own_rules import without_marker
    from services.mihomo_subscription_providers import freeze_for_backup

    with runtime.CONFIG_LOCK:
        content = runtime.get_profile_content(file_name(name))
        runtime.create_profile(file_name(destination), freeze_for_backup(without_marker(content), runtime.MIHOMO_ROOT))


def restore_backup(state_dir, filename, *, config_file):
    from services import mihomo_own_rules as rules

    with _LOCK, runtime.CONFIG_LOCK:
        backup = runtime.read_backup(filename)
        _, items = rules.read(backup)
        state = _read(state_dir)
        runtime.ensure_mihomo_layout()
        path = Path(config_file).resolve()
        name = path.name
        entry = state.get(name, {})
        original = path.read_text(encoding="utf-8")
        runtime.restore_backup(filename)
        if items or entry.get("own_rules") or "rule_draft" in entry or entry.get("own_rule_conflict"):
            try:
                if items or entry.get("url") or entry.get("format"):
                    state[name] = {**entry, "own_rules": items, "revision": _hash(backup),
                                   "validator": {}, "last_error": "",
                                   "has_dns": entry.get("format") == "mihomo" and mihomo_dns.has_config_nameservers(backup)}
                    state[name].pop("own_rule_conflict", None)
                    state[name].pop("rule_draft", None)
                else:
                    state.pop(name, None)
                _write(state_dir, state)
            except Exception:
                _atomic_write_text(str(path), original)
                raise


def rules_for_rebuild(state_dir, path, content):
    from services import mihomo_own_rules as rules

    entry = _read(state_dir).get(path.name, {})
    if (entry.get("url") or entry.get("own_rules") or "rule_draft" in entry) and entry.get("revision") != _hash(content):
        raise rules.edited_error()
    return entry["rule_draft"] if "rule_draft" in entry else rules.read(content)[1]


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
        save_config(candidate)
        try:
            commit_template_rules(state_dir, config_file, path, rebuilt, candidate, items, with_dns=dns_base is not None)
        except Exception:
            _atomic_write_text(str(path), original)
            raise
        return candidate


def _commit_config(state_dir, state, config_file, content, candidate, *, with_dns):
    previous = _read(state_dir) if with_dns else None
    _write(state_dir, state)
    if with_dns:
        try:
            mihomo_dns.update_profile_dns_snapshot(content, candidate, config_file=config_file, ui_state_dir=state_dir)
        except Exception:
            _write(state_dir, previous)
            raise


def refresh(state_dir, name, *, config_file, due_only=False, proposed_rules=None):
    from services import mihomo_own_rules as rules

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
                raise rules.edited_error()
            clean, embedded_rules = rules.read(base)
            saved_rules = entry.get("own_rules", embedded_rules)
            if saved_rules != embedded_rules:
                raise rules.edited_error()
            items = saved_rules if proposed_rules is None else proposed_rules
            content, meta = _prepare(entry, base=clean, validators=entry.get("validator") if proposed_rules is None else None)
            if content is None and proposed_rules is not None:
                raise ValueError("Подписка не вернула конфигурацию для перепривязки правила.")
            if content is not None and entry["format"] == "mihomo":
                content, preserved = _local_settings(content, clean)
                if preserved:
                    meta["warnings"].append("Сохранены локальные входы и настройки контроллера Mihomo.")
            if content is not None:
                content = rules.apply(rules.without_marker(content), items)
                entry["own_rules"] = items
                entry["warnings"] = meta["warnings"]
                proposal = meta.get("routing_proposal", "")
                if entry.get("routing_proposal", "") != proposal:
                    entry["warnings"].append("Предложение маршрутизации провайдера изменилось. Сохраняется вручную выбранный профиль.")
                entry["routing_proposal"] = proposal
                entry["has_dns"] = entry["format"] == "mihomo" and mihomo_dns.has_config_nameservers(content)
                entry["revision"] = _hash(content)
            received = meta.get("validators", {})
            if not (entry.get("own_rule_conflict") or {}).get("template"):
                entry.pop("own_rule_conflict", None)
            if content is None:
                entry["validator"] = {**entry.get("validator", {}), **{key: value for key, value in received.items() if value}}
            else:
                entry["validator"] = received
            entry["last_success_ts"] = now
            entry["last_error"] = ""
            entry["next_update_ts"] = now + entry["interval_hours"] * 3600 if entry["enabled"] else None
            state[name] = entry
            if content is not None and entry["revision"] != previous["revision"]:
                candidate = content if dns_transaction is None else mihomo_dns.preserve_profile_dns(original, content)
                _validate(candidate)

                def commit():
                    _commit_config(state_dir, state, config_file, content, candidate, with_dns=dns_transaction is not None)

                applied = _install(config_file, path, original, candidate, commit,
                                   verify_dns=dns_transaction is not None)
                changed = True
            else:
                _write(state_dir, state)
        except Exception as exc:
            # Network exceptions may include the private subscription URL.
            entry = previous
            if isinstance(exc, rules.RuleConflict):
                entry["own_rule_conflict"] = exc.details
            entry["last_error"] = str(exc)[:700] if isinstance(exc, ValueError) else "Не удалось скачать или проверить профиль."
            if getattr(exc, "code", None) == "profile_edited":
                entry["last_error"] += " " + exc.hint
            entry["next_update_ts"] = now + 900 if entry["enabled"] else None
            state[name] = entry
            _write(state_dir, state)
        return {**_public(entry), "ok": not entry["last_error"], "changed": changed, "hot_applied": applied}


def refresh_due(state_dir, *, config_file):
    due = list_metadata(state_dir)
    for name, entry in due.items():
        if entry["enabled"] and float(entry["next_update_ts"] or 0) <= time.time():
            try:
                refresh(state_dir, name, config_file=config_file, due_only=True)
            except KeyError:
                continue
