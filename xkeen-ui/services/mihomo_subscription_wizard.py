"""Short-lived source and configuration previews for the Mihomo wizard."""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from services import mihomo_profile_subscriptions as profiles
from services import mihomo_external_routing as external
from services import mihomo_template_updates as updates
from services.io.atomic import _atomic_write_json, _atomic_write_text
from services.mihomo_generator_meta import UNIVERSAL_TEMPLATE
from services.mihomo_xray_profile import ApproximateProfileRequired
from services.subscription_source import MAX_PROFILE_CONFIG_BYTES, SourceError, describe_source, load_subscription_yaml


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
            _PREVIEWS[key] = (now + 900, owner, kind, value)
            return key
        record = _PREVIEWS.get(token) if isinstance(token, str) else None
        allowed = kind if isinstance(kind, tuple) else (kind,)
        if not record or record[1] != owner or record[2] not in allowed:
            raise SourceError("preview_expired", "Срок проверки истёк. Проверьте источник снова.", field="url", status=409)
        return record[3]


def discard(owner, token):
    with _LOCK:
        record = _PREVIEWS.get(token) if isinstance(token, str) else None
        if record and record[1] == owner:
            del _PREVIEWS[token]


def read(owner, data):
    entry, pasted = profiles._source_options(data)
    link = (entry["url"] or pasted).strip()
    direct_link = link.lower().startswith(("prizrak-box://", "happ://routing", "happ://autorouting", "happ://template", "incy://"))
    if direct_link:
        source = describe_source(link)
        meta = {**source.public(), "user_agent": "", "origin": link.split(":", 1)[0]}
    else:
        source, meta = profiles._read_source(entry, pasted=pasted)
    if data.get("catalog_intent") is True and source.format == "mihomo":
        source = replace(source, format="mihomo-template")
    if not direct_link and entry["url"].startswith("http://") and source.format in _CATALOG_FORMATS:
        raise SourceError("external_routing_invalid", "Внешний шаблон или маршрутизация требуют HTTPS.", field="url")
    proposal_field, links = external.proposals(source)
    meta = {**meta, "links": links}
    if source.format == "routing-link" and links:
        meta["selected_link"] = links[0]
    result = {**source.public(), "user_agent": meta["user_agent"]}
    if source.format in _CATALOG_FORMATS:
        result["catalog_type"] = (external.public_proposal(links[0])["kind"] if source.format == "routing-link" and links
                                  else "template" if source.format == "routing-link" and "://template/" in link.lower()
                                  else _CATALOG_FORMATS[source.format])
    elif source.format in {"html", "age", "unknown"}:
        error = source.error(field="url" if entry["url"] else "text")
        result["issue"] = {"code": error.code, "message": str(error), "field": error.field, "hint": error.hint}
        return result
    elif source.format == "xray":
        from services.mihomo_xray_profile import _profiles, _routing
        from services.subscription_source import load_subscription_json
        from services.subscription_source import _json_name_hint

        available = list(_profiles(load_subscription_json(source.content)))
        names = [name if len(name) <= 200 else "" for name in map(_json_name_hint, available)]
        result["profile_names"] = list(dict.fromkeys(filter(None, names)))[:100]
        result["profile_choices"] = [
            {"name": name, "outbounds": len(item["outbounds"]), "balancers": len(_routing(item).get("balancers") or [])}
            for name, item in zip(names, available) if name and name in result["profile_names"]
        ][:100]
        result["profile_selection_required"] = sum(bool(_routing(item).get("balancers")) for item in available) > 1
    elif source.format == "mihomo":
        from services.mihomo_profile_graph import group_options

        try:
            groups, suggested, required = group_options(load_subscription_yaml(source.content), source.metadata)
            result.update(primary_groups=groups, suggested_primary_group=suggested, primary_group_required=required)
        except SourceError:
            result["primary_groups"] = []
    if links and source.format != "routing-link":
        result["routing_proposals"] = [external.public_proposal(item) for item in links]
        result["proposal_field"] = proposal_field
    if advice := external.recommendations(source):
        result["provider_recommendations"] = advice
    if selected := meta.get("selected_link"):
        try:
            spec = external.parse_link(selected)
        except SourceError:
            spec = {}
        result.update(suggested_name=spec.get("name", ""), review_application=spec.get("onadd", False))
    elif source.format == "routing-json":
        result["suggested_name"] = _routing_name(source.content)
    result["source_token"] = _preview(owner, "source", (entry, source, meta))
    return result


def _catalog_meta(directory, name):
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
            "name": name, "title": meta.get("title", name), "id": meta.get("id") or name,
            "origin_format": meta.get("origin_format", ""), "builtin": name in _BUILTINS, "type": kind,
            "source": meta.get("source", "В поставке" if name in _BUILTINS else "Локальный файл"),
            **updates.public(meta),
            "last_error": meta.get("apply_error") or meta.get("last_error", ""),
            "usable": (kind == "template" and path.suffix in {".yaml", ".yml"})
                      or (kind == "routing" and meta.get("compiled") is True),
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


def _routing_name(text):
    from services.subscription_source import load_subscription_json

    config = load_subscription_json(text)
    return next((value[:200] for key, value in config.items() if key.lower() == "name" and isinstance(value, str)), "")


def _resolve(link):
    return external.resolve_link(link, external.fetch_resource)


def _template_config(source, spec, approximate):
    if source.format != "routing-json":
        return source.content, []
    policy, warnings = external.compile_routing(source.content, "VPN",
        origin=spec.get("origin", "json"), allow_approximate=approximate)
    return yaml.safe_dump({"proxy-groups": [{"name": "VPN", "type": "select", "include-all": True}], **policy},
                          allow_unicode=True, sort_keys=False), warnings


def _catalog_template(directory, name, universal):
    root = Path(directory)
    record = next((item for item in catalog(directory, root) if item["id"] == name and item["usable"]), None)
    filename = record["name"] if record else name
    if isinstance(filename, str) and Path(filename).name == filename and "/" not in filename and "\\" not in filename:
        meta = _catalog_meta(root, filename)
        if meta.get("latest"):
            return meta["latest"], root / filename
    if record and record["type"] == "routing":
        path = root / record["name"]
        return json.loads(path.read_text(encoding="utf-8"))["template"], path
    filename = record["name"] if record else name
    return _local_template(root, filename, universal), root / filename


def _review(content, base, *, proposed=False):
    config = load_subscription_yaml(content) or {}
    previous = load_subscription_yaml(base) or {}
    if not isinstance(previous, dict):
        previous = {}
    policy = config.get("rules") or []
    final = next((rule for rule in policy if isinstance(rule, str)
                  and rule.split(",", 1)[0].strip().upper() in {"MATCH", "FINAL"}), "")
    changes = []
    for key in ("dns", "hosts", "geox-url"):
        before, after = previous.get(key) or {}, config.get(key) or {}
        if isinstance(before, dict) and isinstance(after, dict):
            for field in sorted(set(before) | set(after)):
                if before.get(field) != after.get(field):
                    value = after.get(field)
                    if key == "geox-url" and isinstance(value, str):
                        changes.append(f"{key}.{field} → " + _display_dns(value))
                    elif key == "dns" and field in {"nameserver", "direct-nameserver", "proxy-server-nameserver", "default-nameserver", "fallback"} and isinstance(value, list):
                        endpoints = [_display_dns(item) for item in value]
                        changes.append(f"{key}.{field} → " + ", ".join(filter(None, endpoints)))
                    else:
                        changes.append(f"{key}.{field} · " + ("изменено" if field in after else "удалено"))
    return {
        "final": final, "dns_changed": any(config.get(key) != previous.get(key) for key in ("dns", "hosts")),
        "counts": {key: len(config.get(key)) if isinstance(config.get(key), (list, dict)) else 0
                   for key in ("proxies", "proxy-providers", "proxy-groups", "rules")},
        "dns_fields": sorted((config.get("dns") or {}).keys()) if isinstance(config.get("dns"), dict) else [],
        "hosts_count": len(config["hosts"]) if isinstance(config.get("hosts"), dict) else 0,
        "proposal": proposed, "dns_changes": changes,
    }


def _display_dns(value):
    if not isinstance(value, str):
        return ""
    try:
        endpoint, _, route = value.partition("#")
        address = urlsplit(endpoint if "://" in endpoint else "//" + endpoint)
        display = (address.scheme + "://" if address.scheme else "") + (address.hostname or endpoint.split("?", 1)[0])
        return display + (" через " + route if route and route.isidentifier() else "")
    except ValueError:
        return ""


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
        spec = {}
        if source.format == "routing-link":
            if not meta.get("selected_link"):
                raise SourceError("external_link_invalid", "Проверьте ссылку на шаблон или маршрутизацию.", field="url")
            source, spec = _resolve(meta["selected_link"])
        kind = ("template" if spec.get("kind") == "template" else _CATALOG_FORMATS[source.format])
        try:
            template, warnings = _template_config(source, spec, entry["allow_approximate"])
        except SourceError as exc:
            if exc.field == "url" and not entry["url"]:
                exc.field = "text"
            raise
        if kind == "template":
            from services.mihomo_router_universal import read_local_template

            read_local_template(template, allow_chains=True)
        review = _review(template, base, proposed=True)
        review["fallback"] = spec.get("fallback", "")
        meta.update(external=spec, source_format=source.format, template=template,
                    warnings=[*meta["warnings"], *warnings],
                    routing_preview=review)
        if entry["url"].startswith("https://") and not spec:
            spec.update(refs=[entry["url"]], kind=kind)
        meta["schedule"] = updates.initial(spec, source, override=data.get("template_interval"),
                                           headers={"template-update-interval": meta.get("template_update_interval")})
        value = (name, entry, source.content, meta, {}, kind, base, data)
    elif source.format in {"mihomo", "xray"}:
        options = dict(data)
        proposal = data.get("provider_routing")
        if source.format == "xray" and proposal is not None:
            raise SourceError("template_invalid", "Выбор шаблона поддерживается для полного YAML Mihomo.", field="template")
        if source.format == "mihomo" and (proposal is not None or data.get("template")):
            template, _, warnings = _chosen_template(data, meta, templates_dir, universal, options)
            entry["graph_template"] = {
                "template": template, "profile": name, "primary": data.get("primary_group"),
                "template_dns": data.get("template_dns") is True, "approximate": entry["allow_approximate"],
                "warnings": warnings, "universal": proposal is None and options["template"] == UNIVERSAL_TEMPLATE,
                **options.get("template_tracking", {}),
            }
        try:
            content, meta = profiles._prepare(entry, base=base, downloaded=(source, meta))
        except ApproximateProfileRequired as exc:
            raise SourceError("profile_approximation_required", str(exc), field="approximate",
                              hint="Разрешите приближённый перенос правил и балансировки.") from exc
        except ValueError as exc:
            if isinstance(exc, SourceError) or source.format != "xray":
                raise
            raise SourceError("profile_conversion_failed", str(exc), field="profile_name") from exc
        meta["routing_preview"] = _review(content, base)
        if "graph_summary" in meta:
            meta["routing_preview"]["graph"] = meta["graph_summary"]
        value = (name, entry, content, meta, {}, "profile", base, options)
    else:
        template_name = data.get("template") or UNIVERSAL_TEMPLATE
        options = dict(data)
        template, spec, warnings = _chosen_template(data, meta, templates_dir, universal, options)
        meta["warnings"].extend(warnings)
        proposal = data.get("provider_routing")
        external_template = bool(spec.get("external") or spec.get("compiled") or proposal is not None)
        state = {}
        content, sources = build_universal(state, base, template_text=template,
                                           downloaded={entry["url"]: (source, meta)},
                                           local_template=template_name != UNIVERSAL_TEMPLATE or external_template,
                                           external_template=external_template, use_template_dns=data.get("template_dns") is True,
                                           allow_approximate=entry["allow_approximate"])
        meta["warnings"].extend(state.get("_xk_warnings", []))
        meta["routing_preview"] = _review(content, base)
        options["routing_choice"] = spec.get("id") or ("provider" if proposal is not None else template_name)
        if options.get("template_tracking"):
            options["node_template"] = {
                "template": template, "template_dns": data.get("template_dns") is True,
                "approximate": entry["allow_approximate"], "warnings": list(warnings),
                **options["template_tracking"],
            }
            if not entry["url"]:
                entry["nodes_template"] = options["node_template"]
                meta.update(format="mihomo", source_snapshot=profiles._source_snapshot(source, {**meta, "format": source.format}),
                            nodes_template=entry["nodes_template"])
                sources = {}
                value = (name, entry, content, meta, sources, "profile", base, options)
                return _prepared(owner, value)
        value = (name, entry, content, meta, sources, "nodes", base, options)
    return _prepared(owner, value)


def _prepared(owner, value):
    name, entry, content, meta, sources, kind, base, options = value
    return {"candidate": _preview(owner, "prepared", value), "warnings": meta["warnings"],
            "routing_preview": meta.get("routing_preview"),
            "yaml": meta["template"] if kind in {"template", "routing"} else content,
            "editable": kind in {"profile", "nodes"}}


def _chosen_template(data, meta, templates_dir, universal, options):
    proposal = data.get("provider_routing")
    if proposal is not None:
        if type(proposal) is not int or not 0 <= proposal < len(meta["links"]):
            raise SourceError("routing_proposal_invalid", "Выберите предложение провайдера.", field="template")
        source, spec = _resolve(meta["links"][proposal])
        template, warnings = _template_config(source, spec, data.get("allow_approximate") is True)
        track = updates.initial(spec, source, override=data.get("template_interval"))
        if track["refs"]:
            options["template_tracking"] = {"schedule": track}
        return template, spec, warnings
    name = data.get("template") or UNIVERSAL_TEMPLATE
    template, path = _catalog_template(templates_dir, name, universal)
    options.update(template=name, template_revision=profiles._hash(template))
    spec = _catalog_meta(path.parent, path.name)
    if spec.get("refs") and spec.get("id"):
        options["template_tracking"] = {"catalog": {"file": path.name, "id": spec["id"]}}
    return template, spec, spec.get("warnings", [])


def validate(owner, token):
    value = _preview(owner, "prepared", token=token)
    if value[5] in {"profile", "nodes"}:
        profiles._validate(value[2])
    result = _preview(owner, "validated", value)
    discard(owner, token)
    return result


def validate_draft(owner, token, content):
    name, entry, original, meta, sources, kind, base, options = _preview(owner, ("prepared", "validated"), token=token)
    if kind not in {"profile", "nodes"}:
        raise SourceError("draft_unavailable", "Здесь можно изменять только собранный профиль.", field="draft")
    if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_PROFILE_CONFIG_BYTES:
        raise SourceError("subscription_too_large", "Черновик превышает разрешённый размер.", field="draft", status=413)
    try:
        parsed = load_subscription_yaml(content)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        hint = f"Строка {mark.line + 1}, столбец {mark.column + 1}." if mark else ""
        raise SourceError("draft_yaml_invalid", "Исправьте синтаксис YAML.", field="draft", hint=hint) from exc
    except SourceError as exc:
        exc.field = "draft"
        raise
    if not isinstance(parsed, dict) or not parsed:
        raise SourceError("draft_yaml_invalid", "YAML профиля должен содержать настройки Mihomo.", field="draft")
    try:
        profiles._validate(content)
    except SourceError as exc:
        exc.field = "draft"
        raise
    review = _review(content, base)
    edited = content != original
    value = (name, entry, content, {**meta, "routing_preview": review},
             {} if edited else sources, "edited" if edited else kind, base, options)
    return {"candidate": _preview(owner, "validated", value), "routing_preview": review, "edited": edited}


def save(owner, token, state_dir, templates_dir, config_file, base, *, universal):
    from services import mihomo_runtime as runtime, mihomo_subscriptions as subscriptions
    from services.mihomo_router_universal import managed_config

    name, entry, content, meta, sources, kind, previous_base, options = _preview(owner, "validated", token=token)
    if kind in {"profile", "nodes", "edited"} and base != previous_base:
        raise SourceError("active_config_changed", "Активная конфигурация изменилась. Повторите сборку.", status=409)
    if kind in {"nodes", "profile"} and "template_revision" in options:
        template, _ = _catalog_template(templates_dir, options["template"], universal)
        if profiles._hash(template) != options["template_revision"]:
            raise SourceError("template_changed", "Шаблон изменился. Проверьте конфигурацию снова.", field="template", status=409)
    if kind in {"template", "routing"}:
        source_format = meta["source_format"]
        spec = meta["external"]
        if kind == "template":
            content = meta["template"]
        if kind == "routing":
            name = name.removesuffix(".yaml") + ".routing.json"
            raw = load_subscription_yaml(content) if source_format == "routing-yaml" else json.loads(content)
            content = json.dumps({"source": raw, "template": meta["template"], "warnings": meta["warnings"]},
                                 ensure_ascii=False, indent=2)
        directory = Path(templates_dir)
        with _LOCK:
            _preview(owner, "validated", token=token)
            title = name.removesuffix(".routing.json").removesuffix(".yaml")
            path = directory / name
            if name in _BUILTINS or path.exists():
                suffix = ".routing.json" if kind == "routing" else ".yaml"
                name = name.removesuffix(suffix) + "-" + secrets.token_hex(4) + suffix
                path = directory / name
            _atomic_write_text(str(path), content, mode=0o600)
            try:
                _atomic_write_json(str(directory / (name + ".meta.json")), {
                    "id": secrets.token_hex(16), "title": title, "type": kind,
                    "source": spec.get("host") or (meta["origin"] if entry["url"] else "Вставленный текст"),
                    "origin_format": spec.get("origin") or ("json" if source_format == "routing-json" else "yaml"),
                    "last_success_ts": time.time() if spec.get("host") or entry["url"].startswith("https://") else None,
                    "last_error": spec.get("last_error", ""), "fallback": spec.get("fallback", ""),
                    **meta["schedule"],
                    "allow_approximate": options.get("allow_approximate") is True,
                    "compiled": source_format == "routing-json", "external": kind == "template",
                    "warnings": meta["warnings"],
                }, mode=0o600)
            except Exception:
                path.unlink()
                raise
            discard(owner, token)
        result = {"item": name}
    elif kind == "profile":
        result = {"profile": name, "subscription": profiles.save_prepared(state_dir, name, entry, options, content, meta)}
    elif kind == "edited":
        with runtime.CONFIG_LOCK:
            runtime.create_profile(name, content)
        result = {"profile": name, "edited": True,
                  "subscription": {"warnings": meta["warnings"], "has_dns": profiles.mihomo_dns.has_config_nameservers(content)}}
    else:
        path = runtime.PROFILES_DIR / name
        with subscriptions._STATE_LOCK, runtime.CONFIG_LOCK:
            if path.exists():
                raise FileExistsError(name)
            content, files, entries = managed_config(
                content, sources, config_file, profile_path=str(path), source_options={
                    "enabled": entry["enabled"], "source_options": {"user_agent": entry["user_agent"], "hwid": entry["hwid"]},
                    "routing_choice": options["routing_choice"],
                    **({"node_template": options["node_template"]} if options.get("node_template") else {}),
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
        result = {"profile": name, "subscription": {"warnings": meta["warnings"],
                  "has_dns": options.get("template_dns") is True and profiles.mihomo_dns.has_config_nameservers(content)}}
    discard(owner, token)
    return result
