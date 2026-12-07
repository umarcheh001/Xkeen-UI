"""Short-lived source and configuration previews for the Mihomo wizard."""

from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path

from services import mihomo_profile_subscriptions as profiles
from services.io.atomic import _atomic_write_json, _atomic_write_text
from services.mihomo_generator_meta import UNIVERSAL_TEMPLATE
from services.mihomo_xray_profile import ApproximateProfileRequired
from services.subscription_source import SourceError, describe_source, load_subscription_yaml


_LOCK = threading.RLock()
_PREVIEWS = {}
_CATALOG_FORMATS = {"mihomo-template": "template", "routing-yaml": "routing", "routing-json": "routing", "routing-link": "routing"}
_BUILTINS = {"custom.yaml", "zkeen.yaml", "template.yaml", UNIVERSAL_TEMPLATE}


def _preview(owner, kind, value=None, token=None):
    now = time.monotonic()
    with _LOCK:
        for key, record in list(_PREVIEWS.items()):
            if record[0] <= now:
                del _PREVIEWS[key]
        if value is not None:
            if len(_PREVIEWS) >= 8:
                del _PREVIEWS[next(iter(_PREVIEWS))]
            key = secrets.token_urlsafe(24)
            _PREVIEWS[key] = (now + 300, owner, kind, value)
            return key
        record = _PREVIEWS.get(token) if isinstance(token, str) else None
        if not record or record[1:3] != (owner, kind):
            raise SourceError("preview_expired", "Срок проверки истёк. Проверьте источник снова.", field="url", status=409)
        return record[3]


def discard(owner, token):
    with _LOCK:
        record = _PREVIEWS.get(token) if isinstance(token, str) else None
        if record and record[1] == owner:
            del _PREVIEWS[token]


def read(owner, data):
    entry, pasted = profiles._source_options(data)
    if entry["url"].lower().startswith(("prizrak-box://", "happ://routing", "happ://autorouting", "happ://template", "incy://")):
        source = describe_source(entry["url"])
        meta = {**source.public(), "user_agent": "", "origin": entry["url"].split(":", 1)[0]}
    else:
        source, meta = profiles._read_source(entry, pasted=pasted)
    result = {**source.public(), "user_agent": meta["user_agent"]}
    if source.format in _CATALOG_FORMATS:
        result["catalog_type"] = "template" if _template_link(source) else _CATALOG_FORMATS[source.format]
    elif source.format in {"html", "age", "unknown"}:
        error = source.error(field="url" if entry["url"] else "text")
        result["issue"] = {"code": error.code, "message": str(error), "field": error.field, "hint": error.hint}
        return result
    elif source.format == "xray":
        from services.mihomo_xray_profile import _profiles
        from services.subscription_source import load_subscription_json
        from services.xray_subscriptions import _json_name_hint

        result["profile_names"] = list(dict.fromkeys(
            name[:200] for item in _profiles(load_subscription_json(source.content))
            if (name := _json_name_hint(item)) and len(name) <= 200
        ))[:100]
    result["source_token"] = _preview(owner, "source", (entry, source, meta))
    return result


def _template_link(source):
    return source.format == "routing-link" and any(
        line.strip().lower().startswith(("prizrak-box://template", "happ://template", "incy://template"))
        for line in source.content.splitlines()
    )


def _catalog_meta(directory, name):
    import json

    try:
        meta = json.loads((directory / (name + ".meta.json")).read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        return {}


def catalog(templates_dir, bundled_dir):
    dirs = (Path(templates_dir), Path(bundled_dir))
    paths = {
        p.name: p for directory in reversed(dirs) for suffix in ("*.yaml", "*.yml", "*.routing.json", "*.template.json")
        for p in directory.glob(suffix) if p.is_file()
    }
    result = []
    for name, path in sorted(paths.items(), key=lambda pair: pair[0].casefold()):
        meta = _catalog_meta(path.parent, name)
        kind = meta.get("type", "routing" if name.endswith(".routing.json") else "template")
        result.append({
            "name": name, "builtin": name in _BUILTINS, "type": kind,
            "source": meta.get("source", "В поставке" if name in _BUILTINS else "Локальный файл"),
            "last_success_ts": meta.get("last_success_ts"), "last_error": meta.get("last_error", ""),
            "fallback": meta.get("fallback", ""), "usable": kind == "template" and path.suffix in {".yaml", ".yml"},
        })
    return result


def _local_template(directory, name, universal):
    if name == UNIVERSAL_TEMPLATE:
        return universal
    if not isinstance(name, str) or not name.endswith((".yaml", ".yml")) or Path(name).name != name or any(c in name for c in "/\\:"):
        raise SourceError("template_invalid", "Выберите локальный шаблон.", field="template")
    try:
        return (Path(directory) / name).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        from services.mihomo_generator_meta import DEVEL_TEMPLATES_DIR

        if name in _BUILTINS:
            return (DEVEL_TEMPLATES_DIR / name).read_text(encoding="utf-8")
        raise SourceError("template_missing", "Выбранный шаблон недоступен.", field="template") from exc


def prepare(owner, data, base, *, templates_dir, universal):
    from services.mihomo_router_universal import build_universal

    entry, source, meta = _preview(owner, "source", token=data.get("source_token"))
    meta = {**meta, "warnings": list(meta["warnings"])}
    entry = {
        **entry, "profile_name": data.get("profile_name") or "", "allow_approximate": data.get("allow_approximate") is True,
        "enabled": bool(entry["url"] and data.get("auto_update") is True),
    }
    if not isinstance(entry["profile_name"], str) or len(entry["profile_name"]) > 200:
        raise SourceError("profile_name_invalid", "Выберите профиль Xray.", field="profile_name")
    try:
        name = profiles.file_name(data.get("name"))
    except ValueError as exc:
        raise SourceError("profile_name_invalid", str(exc), field="name") from exc
    if source.format in _CATALOG_FORMATS:
        kind = "template-link" if _template_link(source) else _CATALOG_FORMATS[source.format]
        value = (name, entry, source.content, meta, {}, kind, base, data)
    elif source.format in {"mihomo", "xray"}:
        try:
            content, meta = profiles._prepare(entry, base=base, downloaded=(source, meta))
        except ApproximateProfileRequired as exc:
            raise SourceError("profile_approximation_required", str(exc), field="approximate",
                              hint="Разрешите приближённый перенос правил и балансировки.") from exc
        except ValueError as exc:
            if isinstance(exc, SourceError) or source.format != "xray":
                raise
            raise SourceError("profile_conversion_failed", str(exc), field="profile_name") from exc
        value = (name, entry, content, meta, {}, "profile", base, data)
    else:
        template_name = data.get("template") or UNIVERSAL_TEMPLATE
        template = _local_template(templates_dir, template_name, universal)
        content, sources = build_universal({}, base, template_text=template,
                                           downloaded={entry["url"]: (source, meta)},
                                           local_template=template_name != UNIVERSAL_TEMPLATE)
        options = {**data, "template": template_name, "template_revision": profiles._hash(template)}
        value = (name, entry, content, meta, sources, "nodes", base, options)
    return {"candidate": _preview(owner, "prepared", value), "warnings": meta["warnings"]}


def validate(owner, token):
    value = _preview(owner, "prepared", token=token)
    if value[5] in {"profile", "nodes"}:
        profiles._validate(value[2])
    result = _preview(owner, "validated", value)
    discard(owner, token)
    return result


def save(owner, token, state_dir, templates_dir, config_file, base, *, universal):
    from services import mihomo_runtime as runtime, mihomo_subscriptions as subscriptions
    from services.mihomo_router_universal import managed_config

    name, entry, content, meta, sources, kind, previous_base, options = _preview(owner, "validated", token=token)
    if kind in {"profile", "nodes"} and base != previous_base:
        raise SourceError("active_config_changed", "Активная конфигурация изменилась. Повторите сборку.", status=409)
    if kind == "nodes":
        template = _local_template(templates_dir, options["template"], universal)
        if profiles._hash(template) != options["template_revision"]:
            raise SourceError("template_changed", "Шаблон изменился. Проверьте конфигурацию снова.", field="template", status=409)
    if kind in {"template", "template-link", "routing"}:
        source_format = "routing-link" if kind == "template-link" else describe_source(content).format
        if kind == "template-link":
            import json

            name = name.removesuffix(".yaml") + ".template.json"
            content = json.dumps({"link": content.strip()}, ensure_ascii=False)
            kind = "template"
        if kind == "routing":
            name = name.removesuffix(".yaml") + ".routing.json"
            import json

            if source_format == "routing-yaml":
                content = json.dumps(load_subscription_yaml(content), ensure_ascii=False, indent=2)
            elif source_format == "routing-link":
                content = json.dumps({"link": content.strip()}, ensure_ascii=False)
        directory = Path(templates_dir)
        with _LOCK:
            path = directory / name
            if name in _BUILTINS or path.exists():
                raise FileExistsError(name)
            _atomic_write_text(str(path), content, mode=0o600)
            try:
                _atomic_write_json(str(directory / (name + ".meta.json")), {
                    "type": kind, "source": meta["origin"] if entry["url"] else "Вставленный текст",
                    "last_success_ts": time.time() if entry["url"] and source_format != "routing-link" else None,
                    "last_error": "", "fallback": "",
                }, mode=0o600)
            except Exception:
                path.unlink()
                raise
        result = {"item": name}
    elif kind == "profile":
        result = {"profile": name, "subscription": profiles.save_prepared(state_dir, name, entry, options, content, meta)}
    else:
        path = runtime.PROFILES_DIR / name
        with subscriptions._STATE_LOCK, runtime.CONFIG_LOCK:
            if path.exists():
                raise FileExistsError(name)
            content, files, entries = managed_config(
                content, sources, config_file, profile_path=str(path), source_options={
                    "enabled": entry["enabled"], "source_options": {"user_agent": entry["user_agent"], "hwid": entry["hwid"]},
                },
            )
            for registration in entries:
                registration["interval_hours"] = profiles._interval(options.get("interval_hours") or registration["interval_hours"])
            runtime.create_profile(name, content)
            try:
                for file, payload in files.items():
                    _atomic_write_text(file, payload, mode=0o600)
                if entries:
                    subscriptions.sync_universal_sources(state_dir, str(path.resolve()), entries, content, active=False)
            except Exception:
                path.unlink()
                for file in files:
                    Path(file).unlink(missing_ok=True)
                raise
        result = {"profile": name, "subscription": {"warnings": meta["warnings"], "has_dns": False}}
    discard(owner, token)
    return result
