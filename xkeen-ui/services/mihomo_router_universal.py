"""Build Xkeen Router Universal from simple nodes and subscription sources."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from services.mihomo_generator_meta import (
    ROUTER_PROVIDER_NAMES, UNIVERSAL_DEFAULT_RULES, UNIVERSAL_PROFILE, UNIVERSAL_TEMPLATE, load_template_text,
    provider_name_for_index,
)
from services.mihomo_generator_proxies import insert_proxies_from_state
from services.mihomo_generator_rules import apply_rule_group_filtering
from services.mihomo_profile_subscriptions import ROUTER_SETTINGS, _interval, _profile_yaml, _read_source
from services.subscription_source import MAX_PROFILE_CONFIG_BYTES, SourceError, load_subscription_yaml


def fetch_nodes(url, validators=None, *, source_options=None):
    source, meta = _read_source({"url": url, **(source_options or {})}, validators=validators)
    return nodes_from_source(source, meta)


def nodes_from_source(source, meta):
    """Use the same source classification on first import and on refresh."""
    from services.mihomo_xray_json import (
        STRUCTURED_PROFILE_REASON, SubscriptionPlaceholderError, convert_subscription_source_text,
    )

    if source is None:
        return [], meta
    if source.format == "mihomo-nodes":
        config = load_subscription_yaml(source.content)
        nodes = config if isinstance(config, list) else config["proxies"]
    elif source.format in {"share-links", "xray-nodes", "sing-box", "xray"}:
        try:
            proxies, skipped, _ = convert_subscription_source_text(source.content)
        except SubscriptionPlaceholderError as exc:
            raise SourceError("subscription_placeholder", str(exc), field="url") from exc
        if any(item["reason"] == STRUCTURED_PROFILE_REASON for item in skipped):
            raise _full_profile_required()
        nodes = [yaml.safe_load(proxy.yaml)[0] for proxy in proxies]
        if skipped:
            meta["warnings"].append(f"Пропущено неподдерживаемых узлов: {len(skipped)}.")
    elif source.format == "mihomo":
        raise _full_profile_required()
    else:
        raise source.error()
    _node_names(nodes)
    if any(node.get("dialer-proxy") for node in nodes):
        raise _full_profile_required()
    if not nodes:
        raise SourceError("no_supported_proxies", "В подписке нет поддерживаемых узлов.", field="url")
    return nodes, meta


def _full_profile_required():
    return SourceError(
        "requires_full_profile", "Источник требует импорта полного профиля.",
        field="url", hint="Откройте ссылку в мастере «Новый профиль Mihomo».",
    )


def _node_names(nodes):
    names = set()
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("name"), str) or not node["name"].strip() or not node.get("type"):
            raise SourceError("invalid_proxy_node", "У каждого узла должны быть имя и тип.", field="proxies")
        if node["name"] in names:
            raise SourceError("duplicate_proxy_name", f"Повторяется имя узла «{node['name']}».", field="proxies")
        if node["name"] in {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL"}:
            raise SourceError("invalid_proxy_node", f"Имя «{node['name']}» зарезервировано Mihomo.", field="proxies")
        names.add(node["name"])
    return names


def build_universal(state, base, *, template_text=None, downloaded=None, local_template=False):
    """Assemble a self-contained preview and retain source metadata for applying it."""
    template = template_text if template_text is not None else load_template_text(UNIVERSAL_TEMPLATE)
    enabled = state.get("enabledRuleGroups", UNIVERSAL_DEFAULT_RULES)
    if local_template:
        config = load_subscription_yaml(template)
        groups = config.get("proxy-groups") if isinstance(config, dict) else None
        if not groups or not isinstance(config.get("rules"), list):
            raise SourceError("template_invalid", "Нужен шаблон Mihomo с группами и правилами.", field="template")
        if config.get("find-process-mode") is False:
            config["find-process-mode"] = "off"
        if any(node.get("dialer-proxy") for node in config.get("proxies") or []):
            raise SourceError("template_chain", "В шаблоне есть цепочка узлов.", field="template")
        config["proxies"] = [node for node in config.get("proxies") or [] if node.get("name") != "Example VLESS"]
        config["proxy-providers"] = {
            name: spec for name, spec in (config.get("proxy-providers") or {}).items() if name not in ROUTER_PROVIDER_NAMES
        }
    else:
        content = apply_rule_group_filtering(template, enabled, UNIVERSAL_PROFILE)
        config = yaml.safe_load(insert_proxies_from_state(content, state))
    config.pop("anchors", None)
    current = _profile_yaml(base) or {}
    for key in (*sorted(ROUTER_SETTINGS), "dns", "hosts"):
        config.pop(key, None)
        if key in current:
            config[key] = current[key]
    if not current or current == {"proxies": []}:
        config.update({
            "allow-lan": True, "redir-port": 5000, "tproxy-port": 5001, "routing-mark": 255,
            "external-controller-unix": "./mihomo-api.sock",
        })

    sources = {}
    urls = downloaded if downloaded is not None else dict.fromkeys(
        url.strip() for url in state.get("subscriptions", []) if isinstance(url, str) and url.strip()
    )
    health = {"enable": True, "url": "https://www.gstatic.com/generate_204", "interval": 300, "lazy": True, "expected-status": 204}
    for index, url in enumerate(urls):
        nodes, meta = nodes_from_source(*downloaded[url]) if downloaded is not None else fetch_nodes(url)
        key = provider_name_for_index(index)
        host = urlsplit(url).hostname if url.startswith(("http://", "https://")) else "Подписка"
        identifier = hashlib.sha256(url.encode()).hexdigest()[:8]
        prefix = f"[{host} · {identifier}] " if url else ""
        config["proxy-providers"][key] = {
            "type": "inline", "payload": nodes, "health-check": health.copy(),
        }
        if prefix:
            config["proxy-providers"][key]["override"] = {"additional-prefix": prefix}
        sources[key] = (url, meta)
        if state.get("_xk_collect_warnings"):
            state.setdefault("_xk_warnings", []).extend(meta["warnings"])

    groups = config["proxy-groups"]
    group_names = {group["name"] for group in groups}
    if group_names.intersection(_node_names(config["proxies"])):
        raise SourceError("duplicate_proxy_name", "Имя узла совпадает с именем группы.", field="proxies")
    if not config["proxies"] and not sources:
        raise SourceError(
            "empty_proxy_group", "Группы Fallback и Fastest остались без узлов.",
            field="proxies", hint="Добавьте узел или ссылку на простую подписку.",
        )
    final_target = next((rule.split(",")[1] for rule in config["rules"] if isinstance(rule, str) and rule.startswith("MATCH,")), "")
    for group in groups:
        if local_template:
            members = group.get("proxies") or []
            group["proxies"] = [member for member in members if member != "Example VLESS"]
            used = group.get("use") or []
            kept = [name for name in used if name not in ROUTER_PROVIDER_NAMES]
            if (kept != used or group.get("include-all") or group.get("include-all-providers")
                    or not group["proxies"] or group["name"] in {"Заблок. сервисы", final_target}):
                group["use"] = [*kept, *sources]
        elif group["name"] in {"Заблок. сервисы", "Fallback", "Fastest"}:
            members = group["proxies"]
            group["proxies"] = list(dict.fromkeys([*members, *(node["name"] for node in config["proxies"])]))
            if sources:
                group["use"] = list(sources)
    if not local_template and "telegram@ipcidr" in config["rule-providers"]:
        config["sniffer"]["skip-dst-address"] = ["rule-set:telegram@ipcidr"]
    if local_template and not any(set(group.get("use") or []).intersection(sources) for group in groups):
        raise SourceError("template_groups", "Шаблон не подключает узлы подписки к своим группам.", field="template")
    content = yaml.safe_dump(config, sort_keys=False, allow_unicode=True)
    if len(content.encode("utf-8")) > MAX_PROFILE_CONFIG_BYTES:
        raise SourceError("subscription_too_large", "Итоговая конфигурация превышает 4 МиБ.", field="proxies", status=413)
    return content, sources


def node_blocks(nodes):
    return [yaml.safe_dump([{"name": node["name"], **node}], sort_keys=False, allow_unicode=True).rstrip() for node in nodes]


def managed_config(content, sources, config_file, *, profile_path=None, source_options=None):
    from services import mihomo_subscription_providers as providers

    config_path = os.path.realpath(profile_path or config_file)
    config = yaml.safe_load(content)
    names = {}
    updates = {}
    entries = []
    for key, (url, meta) in sources.items():
        if not url:
            continue
        digest = hashlib.sha256((config_path + "\0" + url).encode()).hexdigest()[:24]
        sub_id = "universal-" + digest
        name, path = providers.provider_identity(config_file, sub_id, profile_path=profile_path)
        spec = config["proxy-providers"].pop(key)
        nodes = spec.pop("payload")
        blocks = node_blocks(nodes)
        updates[str(path)] = providers.provider_payload(blocks)
        config["proxy-providers"][name] = {
            **spec, "type": "file", "path": "./proxy_providers/xkeen/" + path.name, "interval": 0,
        }
        names[key] = name
        entries.append({
            "id": sub_id, "url": url, "source": "config", "tag": key, "universal_profile_path": config_path,
            "refresh_parser": "router-universal", "provider_name": name,
            "proxy_names": [node["name"] for node in nodes], "managed_yaml": "\n\n".join(blocks),
            "last_count": len(nodes), "interval_hours": _interval(meta.get("profile_update_interval")),
            "http_validators": meta["validators"],
            **(source_options or {}),
        })
    for group in config["proxy-groups"]:
        if "use" in group:
            group["use"] = [names.get(key, key) for key in group["use"]]
    return yaml.safe_dump(config, sort_keys=False, allow_unicode=True), updates, entries


def save_universal(state, config_file, ui_state_dir, *, template_text, save_config, override=""):
    from services import mihomo_dns, mihomo_runtime, mihomo_subscriptions as subscriptions
    from services.io.atomic import _atomic_write_text
    from services.mihomo_profile_subscriptions import _validate

    path = Path(config_file).resolve()
    original = path.read_text(encoding="utf-8") if path.is_file() else ""
    state["_xk_collect_warnings"] = True
    content, sources = build_universal(state, original, template_text=template_text)
    if override.strip() and override.rstrip() != content.rstrip():
        edited = _profile_yaml(override)
        generated = _profile_yaml(content)
        if not isinstance(edited, dict) or edited.get("proxy-providers") != generated["proxy-providers"]:
            raise SourceError("source_changed", "Состав узлов изменился. Обновите предпросмотр и повторите применение.")
        for key in (*ROUTER_SETTINGS, "dns", "hosts"):
            edited.pop(key, None)
            if key in generated:
                edited[key] = generated[key]
        content = yaml.safe_dump(edited, sort_keys=False, allow_unicode=True)
    _validate(content)
    with subscriptions._STATE_LOCK, mihomo_runtime.CONFIG_LOCK:
        current = Path(config_file).resolve()
        if path != current or original != (current.read_text(encoding="utf-8") if current.is_file() else ""):
            raise SourceError("active_config_changed", "Активная конфигурация изменилась. Повторите применение.")
        if save_config is mihomo_runtime.save_config:
            mihomo_runtime.ensure_mihomo_layout()
            path = Path(config_file).resolve()
        content, updates, entries = managed_config(content, sources, config_file)
        config_before = path.read_text(encoding="utf-8") if path.is_file() else None
        snapshots = {file: Path(file).read_text(encoding="utf-8") if Path(file).is_file() else None for file in updates}
        dns_base = mihomo_dns.profile_dns_original(original, config_file=config_file, ui_state_dir=ui_state_dir)
        previous_state = subscriptions.load_subscription_state(ui_state_dir) if dns_base is not None else None
        try:
            save_config(content, provider_updates=updates)
            subscriptions.sync_universal_sources(ui_state_dir, str(path), entries, content)
            if dns_base is not None:
                restored = _profile_yaml(content)
                original_dns = _profile_yaml(dns_base)
                restored.pop("dns", None)
                if "dns" in original_dns:
                    restored["dns"] = original_dns["dns"]
                mihomo_dns.update_profile_dns_snapshot(
                    yaml.safe_dump(restored, sort_keys=False, allow_unicode=True), content,
                    config_file=config_file, ui_state_dir=ui_state_dir,
                )
        except Exception:
            if config_before is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write_text(str(path), config_before)
            for file, previous in snapshots.items():
                if previous is None:
                    Path(file).unlink(missing_ok=True)
                else:
                    _atomic_write_text(file, previous, mode=0o600)
            if previous_state is not None:
                subscriptions._write_state(ui_state_dir, previous_state)
            raise
    return content, state.get("_xk_warnings", [])
