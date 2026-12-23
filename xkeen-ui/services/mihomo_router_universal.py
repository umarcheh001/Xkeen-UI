"""Build Xkeen Router Universal from simple nodes and subscription sources."""

from __future__ import annotations

import copy
import hashlib
import os
import re
from re import _constants, _parser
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


_GENERATOR_SETTINGS = (
    "mode", "log-level", "allow-lan", "bind-address", "lan-allowed-ips", "lan-disallowed-ips",
    "port", "socks-port", "mixed-port", "redir-port", "tproxy-port", "interface-name", "routing-mark",
    "find-process-mode", "unified-delay", "authentication", "skip-auth-prefixes",
    "external-controller-unix", "external-controller", "external-controller-pipe", "external-controller-tls",
    "external-controller-cors", "tls", "secret", "external-ui", "external-ui-name", "external-ui-url",
    "profile", "hosts", "dns", "listeners", "tun", "sniffer",
)
_GENERATOR_ROUTING = ("proxies", "proxy-providers", "proxy-groups", "rule-providers", "rules")


class _GeneratorDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, indentless=False)


def _dump_generator_yaml(config):
    ordered = {key: config[key] for key in _GENERATOR_SETTINGS if key in config}
    ordered.update((key, value) for key, value in config.items() if key not in ordered and key not in _GENERATOR_ROUTING)
    ordered.update((key, config[key]) for key in _GENERATOR_ROUTING if key in config)
    content = yaml.dump(ordered, Dumper=_GeneratorDumper, sort_keys=False, allow_unicode=True)
    return re.sub(r"\n(?=(?:profile|hosts|dns|listeners|tun|sniffer|proxies|proxy-providers|proxy-groups|rule-providers|rules):)",
                  "\n\n", content)


def _provider_maps_match(left, right):
    """Compare generated providers while ignoring rotating Reality camouflage."""
    left = copy.deepcopy(left)
    right = copy.deepcopy(right)
    for providers in (left, right):
        if not isinstance(providers, dict):
            continue
        for spec in providers.values():
            if not isinstance(spec, dict) or not isinstance(spec.get("payload"), list):
                continue
            for node in spec["payload"]:
                if not isinstance(node, dict) or not isinstance(node.get("reality-opts"), dict):
                    continue
                node["reality-opts"].pop("short-id", None)
                node["reality-opts"].pop("spider-x", None)
    return left == right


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


def read_local_template(template, *, allow_chains=False):
    config = load_subscription_yaml(template)
    groups = config.get("proxy-groups") if isinstance(config, dict) else None
    if not isinstance(groups, list) or not groups or not isinstance(config.get("rules"), list):
        raise SourceError("template_invalid", "Нужен шаблон Mihomo с группами и правилами.", field="template")
    if str(config.get("mode", "rule")).lower() != "rule":
        raise _template_error("Шаблону маршрутизации нужен режим rule.")
    if any(not isinstance(group, dict) or not isinstance(group.get("name"), str) for group in groups):
        raise SourceError("template_invalid", "У каждой группы должно быть имя.", field="template")
    for group in groups:
        for field in ("proxies", "use"):
            members = group.get(field)
            if members is not None and (not isinstance(members, list) or any(not isinstance(member, str) for member in members)):
                raise _template_error(f"Поле {field} группы «{group['name']}» должно быть списком имён.")
    providers = config.get("proxy-providers")
    if providers is not None and (not isinstance(providers, dict) or any(
        not isinstance(name, str) or not isinstance(spec, dict) for name, spec in providers.items()
    )):
        raise _template_error("Проверьте определения proxy-providers в шаблоне.")
    nodes = config.get("proxies")
    if nodes is not None and (not isinstance(nodes, list) or any(not isinstance(node, dict) for node in nodes)):
        raise _template_error("Поле proxies шаблона должно быть списком узлов.")
    if config.get("find-process-mode") is False:
        config["find-process-mode"] = "off"
    if not allow_chains and any(node.get("dialer-proxy") for node in nodes or []):
        raise SourceError("template_chain", "В шаблоне есть цепочка узлов.", field="template")
    return config


def _template_error(message):
    return SourceError("template_invalid", message, field="template")


def _group_matches(group, nodes, *, explicit=False):
    def patterns(field):
        value = group.get(field) or ""
        if not isinstance(value, str) or len(value) > 512:
            raise _template_error(f"Проверьте {field} группы «{group['name']}».")
        try:
            compiled = []
            for part in value.split("`"):
                if not part:
                    continue
                if _check_filter_expression(_parser.parse(part, 0)) > 1:
                    raise re.error("combined repetitions")
                compiled.append(re.compile(part))
            return compiled
        except re.error as exc:
            raise _template_error(f"Неподдерживаемый {field} группы «{group['name']}».") from exc

    include = [] if explicit else patterns("filter")
    exclude = patterns("exclude-filter")
    excluded = str(group.get("exclude-type") or "").lower().split("|")
    return [node for node in nodes if node.get("type", "").lower() not in excluded
            and (not include or any(pattern.search(node["name"]) for pattern in include))
            and not any(pattern.search(node["name"]) for pattern in exclude)]


def _check_filter_expression(tokens, *, repeating=False):
    # A preview runs in the web process. Avoid exponential backtracking on names from subscriptions.
    repeated = 0
    for operation, argument in tokens:
        if operation in {_constants.MAX_REPEAT, _constants.MIN_REPEAT}:
            if repeating:
                raise re.error("nested repetitions")
            _check_filter_expression(argument[2], repeating=True)
            repeated += argument[1] > 1
        elif operation is _constants.SUBPATTERN:
            repeated += _check_filter_expression(argument[3], repeating=repeating)
        elif operation is _constants.BRANCH:
            if repeating:
                raise re.error("repeated alternatives")
            repeated += max(_check_filter_expression(branch) for branch in argument[1])
        elif operation in {_constants.ASSERT, _constants.ASSERT_NOT}:
            if repeating:
                raise re.error("repeated lookaround")
            repeated += _check_filter_expression(argument[1])
        elif operation in {_constants.GROUPREF, _constants.GROUPREF_EXISTS, _constants.ATOMIC_GROUP,
                           _constants.POSSESSIVE_REPEAT}:
            raise re.error("unsupported expression")
    return repeated


def configure_external_groups(config, sources, *, allow_approximate=False):
    groups = config["proxy-groups"]
    providers = config["proxy-providers"]
    explicit = any("remnawave" in group for group in groups) or "remnawave" in config
    warnings = []
    legacy = any(any(group.get(key) for key in ("include-all", "include-all-proxies", "include-all-providers", "use"))
                 for group in groups)
    for group in groups:
        options = group.pop("remnawave", {}) or {}
        if not isinstance(options, dict) or set(options) - {"include-proxies", "shuffle-proxies-order", "select-random-proxy"}:
            raise _template_error(f"Неподдерживаемые параметры remnawave группы «{group['name']}».")
        if any(type(options[key]) is not bool for key in options):
            raise _template_error(f"Параметры remnawave группы «{group['name']}» должны быть true или false.")
        if options.get("select-random-proxy"):
            raise _template_error(f"Группа «{group['name']}» требует select-random-proxy. Используйте шаблон с фиксированным составом группы.")
        if options.get("shuffle-proxies-order"):
            message = f"В группе «{group['name']}» сохраняется порядок узлов подписки вместо shuffle-proxies-order."
            if not allow_approximate:
                raise SourceError("routing_approximation_required", message, field="approximate")
            warnings.append(message)
        include = options.get("include-proxies", True)
        if not isinstance(include, bool):
            raise _template_error("include-proxies должен быть true или false.")
        used = group.get("use") or []
        marked = [name for name in used if _remnawave_provider(providers.get(name, {}))]
        if not explicit and legacy:
            include = bool(marked or any(group.get(key) for key in ("include-all", "include-all-proxies", "include-all-providers")))
        for key in ("include-all", "include-all-proxies", "include-all-providers"):
            group.pop(key, None)
        group["proxies"] = [member for member in group.get("proxies") or [] if member != "Example VLESS"]
        group["use"] = list(dict.fromkeys([*(name for name in used if name not in marked), *(sources if include else [])]))
        if not group["use"]:
            group.pop("use")
            if not group["proxies"]:
                if not group.get("empty-fallback"):
                    raise _template_error(f"Группа «{group['name']}» пуста. Укажите empty-fallback или добавьте участников.")
                group["proxies"] = [group["empty-fallback"]]
    for name in list(providers):
        if _remnawave_provider(providers[name]):
            providers.pop(name)
        else:
            providers[name].pop("remnawave", None)
    config.pop("remnawave", None)
    if not any(set(group.get("use") or []).intersection(sources) for group in groups):
        raise _template_error("Шаблон не подключает узлы подписки ни к одной группе.")
    check_external_groups(config, {name: providers[name]["payload"] for name in sources}, assemble=True)
    return warnings


def _remnawave_provider(provider):
    options = provider.get("remnawave")
    if options is None:
        return False
    if not isinstance(options, dict) or type(options.get("include-proxies", False)) is not bool:
        raise _template_error("Параметр include-proxies провайдера должен быть true или false.")
    return options.get("include-proxies", False)


def check_external_groups(config, payloads, *, assemble=False):
    known = {item["name"]: item for item in [*(config.get("proxies") or []), *(config.get("proxy-groups") or [])]}
    known.update({name: {"name": name, "type": name.lower()} for name in ("DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE")})
    for group in config.get("proxy-groups") or []:
        used = group.get("use") or []
        if any(name not in payloads for name in used):
            continue
        nodes = [node for name in used for node in payloads[name]]
        explicit = [known[name] for name in group.get("proxies") or [] if name in known]
        if _group_matches(group, nodes) or _group_matches(group, explicit, explicit=True):
            continue
        fallback = group.get("empty-fallback")
        if assemble and fallback in known and fallback != group["name"] and _group_matches(group, [known[fallback]], explicit=True):
            group.setdefault("proxies", []).append(fallback)
        else:
            raise _template_error(f"Группа «{group['name']}» пуста после фильтрации. Укажите empty-fallback или измените фильтр.")


def build_universal(state, base, *, template_text=None, downloaded=None, local_template=False,
                    external_template=False, use_template_dns=False, allow_approximate=False, preview=False):
    """Assemble a self-contained preview and retain source metadata for applying it."""
    template = template_text if template_text is not None else load_template_text(UNIVERSAL_TEMPLATE)
    enabled = state.get("enabledRuleGroups", UNIVERSAL_DEFAULT_RULES)
    if local_template:
        config = read_local_template(template)
        external_template = external_template or "remnawave" in config or any(
            "remnawave" in group for group in config["proxy-groups"])
        config["proxies"] = [node for node in config.get("proxies") or [] if node.get("name") != "Example VLESS"]
        config["proxy-providers"] = {
            name: spec for name, spec in (config.get("proxy-providers") or {}).items() if name not in ROUTER_PROVIDER_NAMES
        }
    else:
        content = apply_rule_group_filtering(template, enabled, UNIVERSAL_PROFILE)
        config = yaml.safe_load(insert_proxies_from_state(content, state))
    config.pop("anchors", None)
    config.pop("prizrak-box", None)
    current = _profile_yaml(base) or {}
    if use_template_dns and "dns" in config:
        if not isinstance(config["dns"], dict):
            raise _template_error("Раздел DNS шаблона должен быть объектом.")
        config["dns"].pop("listen", None)
        config["dns"]["enable"] = bool(config["dns"].get("enable", True))
        active_dns = current.get("dns") or {}
        if isinstance(active_dns, dict) and "listen" in active_dns:
            config["dns"]["listen"] = active_dns["listen"]
    for key in (*sorted(ROUTER_SETTINGS), "dns", "hosts"):
        if use_template_dns and key in {"dns", "hosts"} and key in config:
            continue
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
        if prefix and not external_template:
            config["proxy-providers"][key]["override"] = {"additional-prefix": prefix}
        sources[key] = (url, meta)
        if state.get("_xk_collect_warnings"):
            state.setdefault("_xk_warnings", []).extend(meta["warnings"])

    groups = config["proxy-groups"]
    group_names = {group["name"] for group in groups}
    if group_names.intersection(_node_names(config["proxies"])):
        raise SourceError("duplicate_proxy_name", "Имя узла совпадает с именем группы.", field="proxies")
    needs_sources = not config["proxies"] and not sources
    if needs_sources and (not preview or local_template):
        raise SourceError(
            "empty_proxy_group", "Группы Fallback и Fastest остались без узлов.",
            field="proxies", hint="Добавьте узел или ссылку на простую подписку.",
        )
    if preview:
        state["_xk_needs_sources"] = needs_sources
    final_target = next((rule.split(",")[1] for rule in config["rules"] if isinstance(rule, str) and rule.startswith("MATCH,")), "")
    if external_template:
        warnings = configure_external_groups(config, sources, allow_approximate=allow_approximate)
        for _, meta in sources.values():
            meta["external_template"] = True
        state.setdefault("_xk_warnings", []).extend(warnings)
    for group in groups:
        if external_template:
            continue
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
    content = (yaml.safe_dump(config, sort_keys=False, allow_unicode=True) if local_template
               else _dump_generator_yaml(config))
    if len(content.encode("utf-8")) > MAX_PROFILE_CONFIG_BYTES:
        raise SourceError("subscription_too_large", "Итоговая конфигурация превышает 4 МиБ.", field="proxies", status=413)
    return content, sources


def node_blocks(nodes):
    return [yaml.safe_dump([{"name": node["name"], **node}], sort_keys=False, allow_unicode=True).rstrip() for node in nodes]


def managed_config(content, sources, config_file, *, profile_path=None, source_options=None, existing_id=None,
                   generator=False):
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
        sub_id = existing_id or "universal-" + digest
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
            "routing_proposal": meta.get("routing_proposal", ""),
            **({"subscription_usage": meta["subscription_usage"]} if meta.get("subscription_usage") else {}),
            **({"migration_url": meta["migration_url"]} if meta.get("migration_url") else {}),
            **({"external_template": True} if meta.get("external_template") else {}),
            **(source_options or {}),
        })
    for group in config["proxy-groups"]:
        if "use" in group:
            group["use"] = [names.get(key, key) for key in group["use"]]
    content = _dump_generator_yaml(config) if generator else yaml.safe_dump(config, sort_keys=False, allow_unicode=True)
    return content, updates, entries


def save_universal(state, config_file, ui_state_dir, *, template_text, save_config, override=""):
    from services import mihomo_dns, mihomo_own_rules as rules, mihomo_runtime, mihomo_subscriptions as subscriptions
    from services.io.atomic import _atomic_write_text
    from services import mihomo_profile_subscriptions as profiles

    path = Path(config_file).resolve()
    original = path.read_text(encoding="utf-8") if path.is_file() else ""
    dns_base = mihomo_dns.profile_dns_original(original, config_file=config_file, ui_state_dir=ui_state_dir)
    base = dns_base if dns_base is not None else original
    items = profiles.rules_for_rebuild(ui_state_dir, path, base)
    state["_xk_collect_warnings"] = True
    content, sources = build_universal(state, original, template_text=template_text)
    preview = profiles.apply_template_rules(ui_state_dir, path, base, content, items)
    if override.strip() and override.rstrip() not in {content.rstrip(), rules.without_marker(preview).rstrip()}:
        # Read metadata from a portable export or the matching generated preview.
        _, preview_rows = rules.storage_parts(preview)
        edited = _profile_yaml(rules.read(override, rows=preview_rows)[0])
        generated = _profile_yaml(content)
        generated_providers = generated.get("proxy-providers")
        if (
            not isinstance(edited, dict)
            or not isinstance(generated_providers, dict)
            or not _provider_maps_match(
                edited.get("proxy-providers"), generated_providers,
            )
        ):
            raise SourceError("source_changed", "Состав узлов изменился. Обновите предпросмотр и повторите применение.")
        edited["proxy-providers"] = generated_providers
        for key in (*ROUTER_SETTINGS, "dns", "hosts"):
            edited.pop(key, None)
            if key in generated:
                edited[key] = generated[key]
        content = _dump_generator_yaml(edited)
    profiles._validate(profiles.apply_template_rules(ui_state_dir, path, base, content, items))
    with profiles._LOCK, subscriptions._STATE_LOCK, mihomo_runtime.CONFIG_LOCK:
        current = Path(config_file).resolve()
        if path != current or original != (current.read_text(encoding="utf-8") if current.is_file() else ""):
            raise SourceError("active_config_changed", "Активная конфигурация изменилась. Повторите применение.")
        if profiles.rules_for_rebuild(ui_state_dir, path, base) != items:
            raise SourceError("active_config_changed", "Свои правила изменились. Повторите применение.")
        if save_config is mihomo_runtime.save_config:
            mihomo_runtime.ensure_mihomo_layout()
            path = Path(config_file).resolve()
        content, updates, entries = managed_config(content, sources, config_file, generator=True)
        restored = content
        if dns_base is not None:
            config = _profile_yaml(content)
            original_dns = _profile_yaml(dns_base)
            config.pop("dns", None)
            if "dns" in original_dns:
                config["dns"] = original_dns["dns"]
            restored = _dump_generator_yaml(config)
        content, restored = rules.apply(content, items), rules.apply(restored, items)
        content, rows = rules.storage_parts(content)
        config_before = path.read_text(encoding="utf-8") if path.is_file() else None
        snapshots = {file: Path(file).read_text(encoding="utf-8") if Path(file).is_file() else None for file in updates}
        previous_state = subscriptions.load_subscription_state(ui_state_dir)
        previous_rows = rules.load_records(path)
        try:
            save_config(content, provider_updates=updates)
            rules.save_records(path, rows or [])
            subscriptions.sync_universal_sources(ui_state_dir, str(path), entries, content)
            profiles.commit_template_rules(ui_state_dir, config_file, path, restored, content, items,
                                           with_dns=dns_base is not None)
        except Exception:
            if config_before is None:
                path.unlink(missing_ok=True)
            else:
                _atomic_write_text(str(path), config_before)
            rules.save_records(path, previous_rows)
            for file, previous in snapshots.items():
                if previous is None:
                    Path(file).unlink(missing_ok=True)
                else:
                    _atomic_write_text(file, previous, mode=0o600)
            subscriptions._write_state(ui_state_dir, previous_state)
            raise
    return content, state.get("_xk_warnings", [])
