"""Compose a routing template with an intact Mihomo subscription group."""

from __future__ import annotations

import hashlib
import json
import os
import re
from graphlib import CycleError, TopologicalSorter
from urllib.parse import quote, unquote

import yaml

from services.mihomo_generator_meta import ROUTER_PROVIDER_NAMES
from services.subscription_http import check_url
from services.subscription_source import SourceError, load_subscription_yaml


BUILTINS = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "PASS-RULE", "COMPATIBLE", "GLOBAL"}
INCLUDE_ALL = ("include-all", "include-all-proxies", "include-all-providers")
NAME_SERVERS = {"nameserver", "fallback", "default-nameserver", "proxy-server-nameserver", "direct-nameserver"}
DNS_POLICIES = {"nameserver-policy", "proxy-server-nameserver-policy"}
TEMPLATE_ROUTING = ("rules", "sub-rules", "rule-providers", "sniffer")
CACHE_DIR = "proxy_providers/xkeen/graph"


def _error(message, *, field="template", code="profile_graph_invalid"):
    return SourceError(code, message, field=field)


def _name(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip() and not re.search(r"[,\x00-\x1f\x7f]", value)


def _objects(config, key):
    values = config.get(key, [])
    if not isinstance(values, list) or any(not isinstance(item, dict) or not _name(item.get("name")) for item in values):
        raise _error(f"Проверьте имена в разделе {key}.")
    return values


def _detach(value):
    if isinstance(value, dict):
        return {key: _detach(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_detach(item) for item in value]
    return value


def _providers(config, key):
    values = config.get(key, {})
    if not isinstance(values, dict) or any(not _name(name) or not isinstance(spec, dict) for name, spec in values.items()):
        raise _error(f"Проверьте определения в разделе {key}.")
    return values


def group_options(config, metadata):
    groups = _objects(config, "proxy-groups")
    names = [group["name"] for group in groups]
    visible = list(dict.fromkeys(group["name"] for group in groups if group.get("hidden") is not True))
    extension = config.get("prizrak-box")
    hints = {
        item for item in (metadata.get("primary-group"), config.get("primary-group"),
                          extension.get("primary-group") if isinstance(extension, dict) else None)
        if isinstance(item, str) and item in names
    }
    # Independent visible groups require a choice; nested groups keep their source order.
    nested = {item for group in groups if isinstance(group.get("proxies"), list)
              for item in group["proxies"] if isinstance(item, str)}
    roots = [name for name in visible if name not in nested]
    suggested = ""
    if len(hints) == 1:
        suggested = next(iter(hints))
    elif not hints and len(roots) <= 1 and visible:
        suggested = visible[0]
    return names, suggested, bool(names and not suggested)


def _members(group, key):
    values = group.get(key, [])
    if not isinstance(values, list) or not all(_name(value) for value in values):
        raise _error(f"Поле {key} группы «{group['name']}» должно быть списком имён.")
    return values


def _dns_endpoint(value, proxy):
    if not isinstance(value, str) or "#" not in value:
        return value
    endpoint, fragment = value.split("#", 1)
    parts = []
    for token in fragment.split("&"):
        name = unquote(token)
        if token and "=" not in name and name != "RULES":
            target = proxy(name)
            if target != name:
                token = quote(target, safe="")
        parts.append(token)
    return endpoint + "#" + "&".join(parts)


def _dns(config, proxy, provider):
    def endpoints(value):
        return [_dns_endpoint(item, proxy) for item in value] if isinstance(value, list) else _dns_endpoint(value, proxy)

    def policy_key(key):
        if isinstance(key, str) and key.startswith("rule-set:"):
            return "rule-set:" + ",".join(provider(name.strip()) for name in key[9:].split(","))
        return key

    for key, value in config.items():
        if key in NAME_SERVERS:
            config[key] = endpoints(value)
        elif key in DNS_POLICIES and isinstance(value, dict):
            config[key] = {policy_key(pattern): endpoints(servers) for pattern, servers in value.items()}
        elif key == "fake-ip-filter" and isinstance(value, list):
            config[key] = [re.sub(r"^RULE-SET,([^,]+)", lambda m: "RULE-SET," + provider(m[1].strip()), item)
                           if isinstance(item, str) and config.get("fake-ip-filter-mode") == "rule" else policy_key(item)
                           for item in value]


def _references(record, proxy, *, kind):
    for key, value in record.items():
        if key == "dialer-proxy" or (key == "proxy" and kind in {"provider", "listener"}):
            if value != "":
                record[key] = proxy(value)
        elif key == "override" and kind == "provider":
            if not isinstance(value, dict):
                raise _error("Проверьте override у proxy-provider.")
            _references(value, proxy, kind="override")
        elif key == "dns" and kind == "wireguard" and isinstance(value, list):
            record[key] = [_dns_endpoint(item, proxy) for item in value]
        elif isinstance(key, str) and (key == "override-expr" or key.endswith(("-proxy", "-provider", "-group"))):
            raise _error(f"Ссылочное поле «{key}» нельзя безопасно перенести.")


def _provider_payload(spec):
    payload = _objects(spec, "payload")
    if payload and len({item["name"] for item in payload}) != len(payload):
        raise _error("Повторяется имя узла в payload провайдера.")
    return payload


def _provider_dialer(spec):
    return spec.get("override", {}).get("dialer-proxy", spec.get("dialer-proxy", ""))


def _graph(config):
    from services.mihomo_router_universal import _group_matches

    nodes = _objects(config, "proxies")
    groups = _objects(config, "proxy-groups")
    providers = _providers(config, "proxy-providers")
    outbounds = {item["name"]: item for item in nodes + groups}
    if len(outbounds) != len(nodes) + len(groups) or BUILTINS.intersection(outbounds) or (
        set(outbounds).intersection(providers) or "default" in providers
    ):
        raise _error("В конфигурации повторяются или зарезервированы имена групп, узлов или провайдеров.")

    def edge(name, namespace="outbound"):
        if not _name(name) or name not in (outbounds.keys() | (BUILTINS - {"GLOBAL"}) if namespace == "outbound" else providers):
            label = name if _name(name) else namespace
            raise _error(f"Отсутствует зависимость «{label}».")
        return namespace, name

    graph = {}
    kinds = {}
    for node in nodes:
        refs = []
        _references(node, lambda name: refs.append(edge(name)) or name, kind=node.get("type"))
        key = edge(node["name"])
        graph[key] = list(dict.fromkeys(refs))
        kinds[key] = node.get("type")
    for group in groups:
        members = _members(group, "proxies")
        used = _members(group, "use")
        if any(key in group and type(group[key]) is not bool for key in INCLUDE_ALL):
            raise _error("Параметры include-all у группы должны быть true или false.")
        if group.get("include-all") or group.get("include-all-proxies"):
            static = sorted(nodes, key=lambda item: item["name"])
            members = [*members, *(item["name"] for item in _group_matches({**group, "exclude-filter": "", "exclude-type": ""}, static))]
        if group.get("include-all") or group.get("include-all-providers"):
            used = sorted(providers)
        group["proxies"] = members
        if used:
            group["use"] = used
        else:
            group.pop("use", None)
        for key in INCLUDE_ALL:
            group.pop(key, None)
        refs = [*(edge(name) for name in members), *(edge(name, "provider") for name in used)]
        if fallback := group.get("empty-fallback"):
            refs.append(edge(fallback))
        _references(group, lambda name: refs.append(edge(name)) or name, kind="group")
        if not refs or (not members and not used):
            raise _error(f"Группа «{group['name']}» пуста.")
        key = edge(group["name"])
        graph[key] = list(dict.fromkeys(refs))
        kinds[key] = group.get("type")
    for name, spec in providers.items():
        refs = []
        _references(spec, lambda target: refs.append(edge(target)) or target, kind="provider")
        for node in _provider_payload(spec):
            effective = dict(node)
            if _provider_dialer(spec):
                effective["dialer-proxy"] = _provider_dialer(spec)
            _references(effective, lambda target: refs.append(edge(target)) or target, kind=node.get("type"))
        key = edge(name, "provider")
        graph[key] = list(dict.fromkeys(refs))
        kinds[key] = spec.get("type")
    return graph, kinds, edge


def _closure(graph, roots):
    selected = set()
    pending = list(roots)
    while pending:
        key = pending.pop()
        if key not in selected and key in graph:
            selected.add(key)
            pending.extend(graph[key])
    try:
        TopologicalSorter({key: graph[key] for key in selected}).prepare()
    except CycleError as exc:
        cycle = " → ".join(name for _, name in exc.args[1])
        raise _error(f"Цикл зависимостей Mihomo: {cycle}.") from exc
    return selected


def _aliases(names, occupied, previous):
    mapping = {}
    occupied = set(occupied) | set(previous.values())
    reserved = set(names) | occupied
    for name in sorted(names):
        if name in previous:
            mapping[name] = previous[name]
        elif name in occupied:
            candidate = name + " [подписка]"
            while candidate in reserved:
                candidate += " [подписка]"
            mapping[name] = candidate
        else:
            mapping[name] = name
        reserved.add(mapping[name])
    return mapping


def _secure_provider(spec, profile, section, name, *, source_name=None):
    from services.mihomo_profile_subscriptions import policy, runtime

    kind = spec.get("type")
    if kind == "inline":
        spec.pop("path", None)
        return
    if kind != "http":
        raise _error("Для переноса поддерживаются провайдеры http и inline. Локальные файлы должны быть встроены в YAML.")
    url, headers = spec.get("url"), spec.get("header", {})
    try:
        if not isinstance(url, str):
            raise ValueError
        check_url(url, policy())
    except ValueError as exc:
        origin = "подписке" if source_name is not None else "шаблоне"
        raise _error(f"В {origin} у {section} «{source_name or name}» отсутствует или недопустим URL. "
                     "Проверьте адрес в поле url.") from exc
    # Mihomo forwards arbitrary HTTP headers on redirects. Keep transport headers only.
    if not isinstance(headers, dict) or any(
        not isinstance(name, str) or name.lower() not in {"accept", "accept-language", "user-agent"} for name in headers
    ):
        raise _error("HTTP-загрузчик содержит заголовки, которые ядро может передать при редиректе.")
    identity = [profile, section, source_name is not None, source_name or name]
    digest = hashlib.sha256(json.dumps([identity, url, headers, spec.get("proxy")], sort_keys=True).encode()).hexdigest()
    relative = f"{CACHE_DIR}/{digest}.{'rules' if section == 'rule-providers' else 'yaml'}"
    root = runtime.MIHOMO_ROOT.resolve()
    target = root / relative
    if target.resolve() != target:
        raise _error("Путь кеша провайдера содержит символическую ссылку.")
    spec["path"] = "./" + relative


def prepare_cache(root):
    target = root.resolve() / CACHE_DIR
    if target.resolve() != target:
        raise _error("Путь кеша провайдера содержит символическую ссылку.")
    target.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.name == "posix":
        target.chmod(0o700)


def _template_slots(providers):
    from services.mihomo_router_universal import _remnawave_provider

    return {
        name for name, spec in providers.items()
        if _remnawave_provider(spec) or (
            name in ROUTER_PROVIDER_NAMES and spec.get("type") == "http"
            and spec.get("url") in (None, "", "https://example.com/subscription")
        )
    }


def _attach(config, primary, root, approximate, *, universal, marked):
    from services.mihomo_router_universal import _group_matches

    groups = _objects(config, "proxy-groups")
    providers = _providers(config, "proxy-providers")
    local_nodes = [node for node in _objects(config, "proxies") if node["name"] != "Example VLESS"]
    explicit = "remnawave" in config or any("remnawave" in group for group in groups)
    legacy = any(group.get("use") or any(group.get(key) for key in INCLUDE_ALL) for group in groups)
    warnings = []
    attached = []
    for group in groups:
        options = group.pop("remnawave", {})
        if not isinstance(options, dict) or set(options) - {"include-proxies", "shuffle-proxies-order", "select-random-proxy"} or any(
            type(value) is not bool for value in options.values()
        ):
            raise _error("Проверьте параметры remnawave группы.")
        used = _members(group, "use")
        include_nodes = group.get("include-all") or group.get("include-all-proxies")
        include_providers = group.get("include-all") or group.get("include-all-providers")
        if universal:
            include = group["name"] in {"Fallback", "Fastest"}
        elif explicit:
            include = options.get("include-proxies", True)
        else:
            include = not legacy or bool(marked.intersection(used) or any(group.get(key) for key in INCLUDE_ALL))
        members = _members(group, "proxies")
        group["proxies"] = [member for member in members if member != "Example VLESS"]
        if include_nodes:
            group["proxies"].extend(node["name"] for node in _group_matches(group, sorted(local_nodes, key=lambda node: node["name"])))
        if include_providers:
            used = sorted(providers)
        group["use"] = [name for name in used if name not in marked]
        # Expanding include-all on the merged graph would expose individual hops.
        for key in INCLUDE_ALL:
            if key in group and type(group.pop(key)) is not bool:
                raise _error("Параметры include-all у группы должны быть true или false.")
        if include and _group_matches(group, [primary]):
            if options.get("select-random-proxy"):
                raise _error("select-random-proxy не сохраняет порядок участников исходной группы.")
            if options.get("shuffle-proxies-order"):
                warning = f"Группа «{group['name']}» сохранит порядок участников подписки."
                if not approximate:
                    raise _error(warning, field="approximate", code="routing_approximation_required")
                warnings.append(warning)
            group["proxies"].append(root)
            attached.append(group["name"])
        if not group["proxies"] and not group["use"]:
            if not group.get("empty-fallback"):
                raise _error(f"Группа шаблона «{group['name']}» пуста.")
            group["proxies"] = [group["empty-fallback"]]
    if not attached:
        raise _error("Ни одна группа шаблона не принимает выбранную группу подписки.", field="primary_group")
    config["proxy-providers"] = {name: spec for name, spec in providers.items() if name not in marked}
    config["proxies"] = local_nodes
    return attached, warnings


def _rule_references(line, proxy, rule_set, subrules):
    if not isinstance(line, str):
        raise _error("Ожидалось правило Mihomo.")
    parts = line.split(",")
    kind = parts[0].strip().upper()
    index = {"MATCH": 1, "AND": -1, "OR": -1, "NOT": -1, "SUB-RULE": -1,
             "DOMAIN-REGEX": -1, "PROCESS-NAME-REGEX": -1, "PROCESS-PATH-REGEX": -1}.get(kind, 2)
    if len(parts) < (2 if kind == "MATCH" else 3):
        raise _error("Проверьте синтаксис правил шаблона.")
    target = parts[index].strip()
    if kind == "SUB-RULE":
        if target not in subrules:
            raise _error(f"Отсутствует раздел sub-rules «{target}».")
    elif (replacement := proxy(target)) != target:
        parts[index] = replacement
    if kind == "RULE-SET":
        parts[1] = rule_set(parts[1].strip())
    elif kind in {"AND", "OR", "NOT", "SUB-RULE"}:
        for part in re.finditer(r"\(\s*RULE-SET\s*,\s*([^,)]+)", line, flags=re.I):
            rule_set(part[1].strip())
    return ",".join(parts)


def _check_groups(config):
    from services.mihomo_router_universal import _group_matches

    groups = _objects(config, "proxy-groups")
    nodes = {item["name"]: item for item in [*_objects(config, "proxies"), *groups]}
    nodes.update({name: {"name": name, "type": name.lower()} for name in BUILTINS})
    providers = config["proxy-providers"]
    for group in groups:
        used = [providers[name] for name in group.get("use", [])]
        explicit = [nodes[name] for name in group["proxies"]]
        if _group_matches(group, explicit, explicit=True):
            continue
        if any(_group_matches(group, _group_matches({**spec, "name": group["name"]}, _provider_payload(spec))) for spec in used):
            continue
        if any(spec["type"] == "http" for spec in used):
            if not group.get("empty-fallback"):
                group["empty-fallback"] = "REJECT"
            continue
        fallback = group.get("empty-fallback")
        if fallback not in nodes or fallback in {"DIRECT", "COMPATIBLE"}:
            raise _error(f"Группа «{group['name']}» пуста после фильтрации.")


def _preserve_exclusions(group, members, aliases, known):
    from services.mihomo_router_universal import _group_matches

    original = group.get("exclude-filter")
    renamed = [name for name in members if name in aliases and aliases[name] != name]
    if not original or not renamed:
        return
    for name in renamed:
        kept_before = _group_matches(group, [known[name]], explicit=True)
        kept_after = _group_matches(group, [{**known[name], "name": aliases[name]}], explicit=True)
        if bool(kept_before) != bool(kept_after):
            raise _error(f"Переименование меняет exclude-filter группы «{group['name']}».")


def compose(source, template, base, selection):
    from services.mihomo_profile_subscriptions import ROUTER_SETTINGS, _profile_yaml
    from services.mihomo_router_universal import read_local_template

    original = _detach(load_subscription_yaml(source.content))
    config = _detach(read_local_template(template, allow_chains=True))
    current = _profile_yaml(base) or {}
    if not isinstance(current, dict):
        raise _error("Локальная конфигурация Mihomo должна быть YAML-объектом.")
    keep = {name: config[name] for name in TEMPLATE_ROUTING if name in config}
    config.update({key: current[key] for key in sorted(ROUTER_SETTINGS | {"tunnels", "ntp"}) if key in current})
    for key in (ROUTER_SETTINGS | {"tunnels", "ntp"}) - current.keys():
        config.pop(key, None)
    for key in ("geodata-mode", "geodata-loader", "geosite-matcher", "geox-url", "geo-auto-update", "geo-update-interval"):
        if key not in config and key in original:
            config[key] = original[key]
    config.pop("anchors", None)
    config.pop("prizrak-box", None)
    graph, kinds, edge = _graph(original)
    groups = {group["name"]: group for group in _objects(original, "proxy-groups")}
    names, suggested, _ = group_options(original, source.metadata)
    primary = selection.get("primary") or suggested
    if not isinstance(primary, str) or primary not in groups:
        raise _error("Выберите основную группу подписки." if names else "В подписке нет групп для подключения к шаблону.",
                     field="primary_group", code="primary_group_required")
    root = edge(primary)
    template_rules = _providers(config, "rule-providers")
    source_rules = _providers(original, "rule-providers")
    template_outbounds = {item["name"] for section in ("proxies", "proxy-groups") for item in _objects(config, section)}
    roots = [root]
    prior_names = selection.get("outbounds", {})
    previous_aliases = {value: key for key, value in prior_names.items()}
    source_rule_refs = set()
    router_ref = lambda name: scoped_ref(previous_aliases.get(name, name), source_first=True)

    def scoped_ref(name, *, source_first=False):
        if _name(name) and (name in BUILTINS or (not source_first and name in template_outbounds)):
            return name
        if _name(name) and ("outbound", name) in graph:
            roots.append(edge(name))
            return name
        if _name(name) and name in template_outbounds:
            return name
        raise _error("Отсутствует выход для ссылки «" + (name if _name(name) else "прокси") + "».")

    def source_rule(name):
        if name not in source_rules:
            raise _error(f"Отсутствует rule-provider «{name}».")
        source_rule_refs.add(name)
        return name

    source_dns = not selection["template_dns"] or "dns" not in config
    if source_dns:
        for key in ("dns", "hosts"):
            if key in original:
                config[key] = original[key]
            else:
                config.pop(key, None)
    dns = config.get("dns", {})
    if not isinstance(dns, dict):
        raise _error("Раздел DNS должен быть объектом.")
    if dns:
        dns.pop("listen", None)
        active_dns = current.get("dns")
        if isinstance(active_dns, dict) and "listen" in active_dns:
            dns["listen"] = active_dns["listen"]
        _dns(dns, lambda name: scoped_ref(name, source_first=source_dns),
             source_rule if source_dns else lambda name: name)
    for key in ("listeners", "tunnels"):
        for item in config.get(key, []):
            if isinstance(item, dict):
                _references(item, router_ref, kind="listener")
            elif key == "tunnels":
                raise _error("Для переноса ссылок tunnels должны использовать YAML-объекты.")
    if "ntp" in config:
        _references(config["ntp"], router_ref, kind="listener")
    subrules = keep.get("sub-rules", {})
    if not isinstance(subrules, dict) or any(not _name(name) or not isinstance(lines, list) for name, lines in subrules.items()):
        raise _error("Раздел sub-rules должен содержать именованные списки правил.")
    for rules in [keep["rules"], *subrules.values()]:
        for line in rules:
            _rule_references(line, scoped_ref, lambda name: name, subrules)
    for spec in template_rules.values():
        _references(spec, scoped_ref, kind="provider")
    for node in _objects(config, "proxies"):
        _references(node, scoped_ref, kind=node.get("type"))
    template_providers = _providers(config, "proxy-providers")
    marked = _template_slots(template_providers)
    for name, spec in template_providers.items():
        if name not in marked:
            _references(spec, scoped_ref, kind="provider")
            for node in _provider_payload(spec):
                _references(node, scoped_ref, kind=node.get("type"))
    for name in source_rule_refs:
        _references(source_rules[name], lambda target: scoped_ref(target, source_first=True), kind="provider")
    selected = _closure(graph, roots)
    transports = [(namespace, name) for namespace, name in _closure(graph, [root])
                  if namespace == "provider" or name not in groups]
    if not any(kinds[item] not in {"direct", "reject", "reject-drop", "pass", "pass-rule", "compatible"} for item in transports):
        raise _error("В выбранной группе нет выхода через прокси.", field="primary_group")
    signature = [[*key, kinds[key], [list(dep) for dep in graph[key]]] for key in sorted(selected)]
    current_edges = {(namespace, name): (kind, {tuple(dep) for dep in refs}) for namespace, name, kind, refs in signature}
    for namespace, name, kind, refs in selection.get("graph", []):
        actual = current_edges.get((namespace, name))
        if actual is None or kind != actual[0] or not {tuple(ref) for ref in refs}.issubset(actual[1]):
            raise _error(f"Обновление изменило или удалило звено «{name}». Сохранена рабочая версия.", code="profile_chain_changed")
    outbound_names = [name for namespace, name in selected if namespace == "outbound"]
    provider_names = [name for namespace, name in selected if namespace == "provider"]
    provider_specs = _providers(original, "proxy-providers")
    payloads = {
        name: {node["name"]: node.get("type") for node in _provider_payload(provider_specs[name])}
        for name in provider_names
    }
    for name, prior_nodes in selection.get("payloads", {}).items():
        if not prior_nodes.items() <= payloads.get(name, {}).items():
            raise _error(f"В провайдере «{name}» удалён или изменён узел. Сохранена рабочая версия.", code="profile_chain_changed")
    outbounds = _aliases(outbound_names, template_outbounds | template_providers.keys(), prior_names)
    providers = _aliases(provider_names, template_outbounds | template_providers.keys() | set(outbounds.values()),
                         selection.get("providers", {}))
    for name, spec in provider_specs.items():
        if name in providers and spec.get("type") == "http" and not _provider_dialer(spec) and any(
            original_name != new_name for original_name, new_name in outbounds.items()
        ):
            raise _error("HTTP-провайдер без dialer-proxy может содержать ссылки на переименованные группы.")
    rule_aliases = _aliases(source_rule_refs, template_rules, selection.get("rule_providers", {}))

    def source_proxy(name):
        return outbounds.get(name, name)

    def template_proxy(name):
        return name if name in template_outbounds or name in BUILTINS else source_proxy(name)

    attached, warnings = _attach(config, groups[primary], outbounds[primary], selection["approximate"],
                                 universal=selection.get("universal", False), marked=marked)
    for node in config["proxies"]:
        _references(node, template_proxy, kind=node.get("type"))
    for spec in config["proxy-providers"].values():
        _references(spec, template_proxy, kind="provider")
        for node in _provider_payload(spec):
            _references(node, template_proxy, kind=node.get("type"))
    original_names = {item["name"]: dict(item) for section in ("proxies", "proxy-groups")
                      for item in _objects(original, section)}
    for section in ("proxies", "proxy-groups"):
        for item in _objects(original, section):
            name = item["name"]
            if name not in outbounds:
                continue
            item["name"] = outbounds[name]
            _references(item, source_proxy, kind=item.get("type"))
            if section == "proxy-groups":
                _preserve_exclusions(item, item["proxies"], outbounds, original_names)
                item["proxies"] = [source_proxy(member) for member in item["proxies"]]
                if "use" in item:
                    item["use"] = [providers[provider] for provider in item["use"]]
                if "empty-fallback" in item:
                    item["empty-fallback"] = source_proxy(item["empty-fallback"])
            config.setdefault(section, []).append(item)
    for name, alias in providers.items():
        spec = provider_specs[name]
        for item in _provider_payload(spec):
            if _provider_dialer(spec) and "dialer-proxy" in item:
                item.pop("dialer-proxy")
            _references(item, source_proxy, kind=item.get("type"))
        _references(spec, source_proxy, kind="provider")
        config["proxy-providers"][alias] = spec
    for name, spec in template_rules.items():
        _references(spec, template_proxy, kind="provider")
    for name, alias in rule_aliases.items():
        spec = source_rules[name]
        _references(spec, source_proxy, kind="provider")
        template_rules[alias] = spec
    if template_rules or "rule-providers" in config:
        config["rule-providers"] = template_rules
    for key in ("listeners", "tunnels", "ntp"):
        if key not in config:
            continue
        for spec in config[key] if key != "ntp" else [config[key]]:
            _references(spec, lambda name: source_proxy(previous_aliases.get(name, name)), kind="listener")

    def template_rule(name):
        if name not in template_rules:
            raise _error(f"Отсутствует rule-provider «{name}».")
        return name

    config["rules"] = [_rule_references(line, template_proxy, template_rule, subrules) for line in keep["rules"]]
    if subrules:
        config["sub-rules"] = {name: [_rule_references(line, template_proxy, template_rule, subrules) for line in rules]
                               for name, rules in subrules.items()}
    _dns(dns, source_proxy if source_dns else template_proxy,
         rule_aliases.__getitem__ if source_dns else template_rule)
    uses_http = False
    for section in ("proxy-providers", "rule-providers"):
        source_mapping = providers if section == "proxy-providers" else rule_aliases
        from_source = {alias: name for name, alias in source_mapping.items()}
        for name, spec in config.get(section, {}).items():
            _secure_provider(spec, selection["profile"], section, name, source_name=from_source.get(name))
            uses_http = uses_http or spec["type"] == "http"
    merged_graph, _, _ = _graph(config)
    _closure(merged_graph, merged_graph)
    _check_groups(config)
    settings = {**selection, "primary": primary, "graph": signature, "outbounds": outbounds, "payloads": payloads,
                "providers": providers, "rule_providers": rule_aliases, "uses_http": uses_http}
    summary = {"primary": primary, "attached": attached, "outbounds": len(outbounds), "providers": len(providers),
               "dns_source": "подписка" if source_dns else "шаблон"}
    return yaml.safe_dump(config, sort_keys=False, allow_unicode=True), settings, summary, warnings
