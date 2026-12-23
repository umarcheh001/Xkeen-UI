"""Translate Xray client routing onto the router's existing Mihomo listeners."""

from __future__ import annotations

import ipaddress
import re

from services.mihomo_xray_json import convert_outbound_to_mihomo
from services.subscription_source import _json_name_hint, _load_subscription_json


class ApproximateProfileRequired(ValueError):
    """The source contains routing behavior that needs explicit consent to translate."""


def is_xray_profile(body):
    return next(_profiles(_load_subscription_json(body)), None) is not None


def _profiles(value):
    if isinstance(value, list):
        for item in value:
            yield from _profiles(item)
    elif isinstance(value, dict):
        if isinstance(value.get("outbounds"), list):
            yield value
        else:
            for key in ("configs", "items", "nodes", "profiles", "servers", "subscriptions"):
                yield from _profiles(value.get(key))


def _routing(value):
    routing = value.get("routing") or {}
    if not isinstance(routing, dict):
        raise ValueError("Некорректная секция routing в Xray JSON.")
    return routing


def _values(value):
    if isinstance(value, list):
        return [str(item) for item in value]
    return [item.strip() for item in str(value or "").split(",") if item.strip()]


def _or(conditions):
    return conditions[0] if len(conditions) == 1 else "OR,(" + ",".join(f"({c})" for c in conditions) + ")"


def _rule_argument(value):
    if not value or any(char in value for char in ",()\r\n"):
        raise ValueError("значение правила содержит недопустимые разделители")
    return value


def _domain_rule(value):
    prefix, sep, pattern = value.partition(":")
    if not sep:
        prefix, pattern = "keyword", value
    kind = {
        "full": "DOMAIN", "domain": "DOMAIN-SUFFIX", "keyword": "DOMAIN-KEYWORD",
        "regexp": "DOMAIN-REGEX", "geosite": "GEOSITE",
    }.get(prefix)
    if not kind:
        raise ValueError(f"тип домена {prefix}")
    return f"{kind},{_rule_argument(pattern)}"


def _ip_rule(value, *, source=False, no_resolve=False):
    if value.startswith("geoip:") and not source and not value.startswith("geoip:!"):
        return f"GEOIP,{_rule_argument(value[6:])}" + (",no-resolve" if no_resolve else "")
    network = ipaddress.ip_network(value, strict=False)
    kind = "SRC-IP-CIDR" if source else ("IP-CIDR6" if network.version == 6 else "IP-CIDR")
    return f"{kind},{network}" + (",no-resolve" if no_resolve and not source else "")


def _route_match(rule, *, inbound_names, no_resolve):
    known = {"type", "ruleTag", "outboundTag", "balancerTag", "domain", "ip", "source", "sourceIP",
             "port", "sourcePort", "network", "inboundTag"}
    unsupported = set(rule) - known
    if unsupported:
        raise ValueError("условия " + ", ".join(sorted(unsupported)))
    if rule.get("type", "field") != "field" or ("source" in rule and "sourceIP" in rule):
        raise ValueError("неподдерживаемый тип правила")
    terms = []
    for field in ("domain", "ip", "source", "sourceIP", "network", "inboundTag", "port", "sourcePort"):
        values = _values(rule.get(field))
        if not values:
            continue
        if field == "domain":
            conditions = [_domain_rule(value) for value in values]
        elif field in ("ip", "source", "sourceIP"):
            conditions = [_ip_rule(value, source=field != "ip", no_resolve=no_resolve) for value in values]
        elif field == "network":
            if set(values) == {"tcp", "udp"}:
                continue
            if any(value not in ("tcp", "udp") for value in values):
                raise ValueError("неподдерживаемый тип сети")
            conditions = [f"NETWORK,{value}" for value in values]
        elif field == "inboundTag":
            if not set(values) <= inbound_names:
                raise ValueError("привязка к входу Xray отсутствует среди входов Mihomo")
            conditions = [f"IN-NAME,{_rule_argument(value)}" for value in values]
        else:
            if not all(re.fullmatch(r"[0-9]+(?:-[0-9]+)?", value) for value in values):
                raise ValueError("неподдерживаемое условие порта")
            kind = "DST-PORT" if field == "port" else "SRC-PORT"
            conditions = [f"{kind},{value}" for value in values]
        terms.append(_or(conditions))
    if len(terms) > 1:
        return "AND,(" + ",".join(f"({term})" for term in terms) + ")"
    return terms[0] if terms else "MATCH"


def convert_xray_profile(body, base, *, profile_name="", allow_approximate=False):
    import yaml

    profiles = list(_profiles(_load_subscription_json(body)))
    if not profiles:
        raise ValueError("not_mihomo_profile")
    names = [_json_name_hint(item) for item in profiles]
    matches = [index for index, name in enumerate(names) if name == profile_name]
    if profile_name and len(matches) != 1:
        raise ValueError("Уточните имя Xray-профиля. Доступны " + ", ".join(name for name in names if name)[:500])
    with_balancers = [i for i, item in enumerate(profiles) if _routing(item).get("balancers")]
    if not profile_name and len(with_balancers) > 1:
        raise ValueError("Укажите имя одного из Xray-профилей с балансировкой. Доступны " +
                         ", ".join(names[i] or f"№{i + 1}" for i in with_balancers)[:500])
    index = matches[0] if profile_name else (with_balancers[0] if with_balancers else 0)
    source = profiles[index]
    if any("type" in item and "protocol" not in item for item in source["outbounds"] if isinstance(item, dict)):
        raise ValueError("Выбранный JSON не является профилем Xray.")
    warnings = []

    def approximate(message):
        if not allow_approximate:
            raise ApproximateProfileRequired(message)
        if message not in warnings:
            warnings.append(message)

    routing = _routing(source)
    strategy = str(routing.get("domainStrategy") or "AsIs")
    if strategy == "IPIfNonMatch":
        approximate("IPIfNonMatch переносится как разрешение IP при проверке IP-правил Mihomo.")
    elif strategy not in ("AsIs", "IPOnDemand"):
        raise ValueError("Неизвестная стратегия DNS в маршрутизации Xray.")
    rules = routing.get("rules") or []
    outbounds = source["outbounds"]
    if not outbounds or any(not isinstance(item, dict) for item in outbounds):
        raise ValueError("В Xray-профиле отсутствуют исходящие подключения.")
    by_tag = {}
    for i, outbound in enumerate(outbounds):
        tag = str(outbound.get("tag") or "")
        if not tag:
            if i != 0:
                raise ValueError("У исходящего подключения Xray отсутствует tag.")
            tag = "Xray default"
        if tag in by_tag:
            raise ValueError("Повторяющиеся теги исходящих подключений Xray.")
        by_tag[tag] = outbound
    balancers = {}
    for balancer in routing.get("balancers") or []:
        tag = str(balancer.get("tag") or "")
        if not tag or tag in balancers or tag in by_tag:
            raise ValueError("Повторяющийся или пустой тег балансировщика Xray.")
        balancers[tag] = balancer
    reserved = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL"}
    tags = {tag: "Xray " + re.sub(r"[,()\r\n]", " ", tag) for tag in (*by_tag, *balancers)}
    occupied = set(tags.values())
    if len(occupied) != len(tags):
        raise ValueError("Теги Xray совпадают после преобразования для Mihomo.")
    proxies, groups, targets = [], [], {}
    resolving = set()
    dns = source.get("dns") or {}
    if dns:
        warnings.append("DNS Xray не переносится. Профиль использует DNS текущей конфигурации Mihomo.")
    observation = source.get("burstObservatory") or source.get("observatory") or {}
    probe = observation.get("pingConfig") or {}
    probe_url = probe.get("destination") or observation.get("probeUrl") or "https://www.gstatic.com/generate_204"
    interval = str(probe.get("interval") or observation.get("probeInterval") or "300s")
    duration = re.fullmatch(r"(\d+)(s|m|h)", interval)
    seconds = int(duration[1]) * {"s": 1, "m": 60, "h": 3600}[duration[2]] if duration else 300
    consumed_loopbacks = set()

    def resolve(tag):
        if tag in targets:
            return targets[tag]
        if tag in resolving:
            raise ValueError(f"Циклическая ссылка Xray «{tag}».")
        resolving.add(tag)
        try:
            target = from_balancer(tag) if tag in balancers else from_outbound(tag)
        finally:
            resolving.remove(tag)
        targets[tag] = target
        return target

    def add_group(name, kind, members, **options):
        groups.append({"name": name, "type": kind, "proxies": list(dict.fromkeys(members)),
                       "url": probe_url, "interval": max(1, seconds), "lazy": False, **options})
        return name

    def from_balancer(tag):
        balancer = balancers[tag]
        prefixes = _values(balancer.get("selector"))
        members = [resolve(key) for key in by_tag if prefixes and any(key.startswith(p) for p in prefixes)]
        fallback_tag = balancer.get("fallbackTag")
        fallback = resolve(fallback_tag) if fallback_tag else None
        if not members:
            if fallback:
                return fallback
            raise ValueError(f"Балансировщик «{tag}» не нашёл узлы по selector.")
        strategy = (balancer.get("strategy") or {}).get("type") or "random"
        if strategy in ("leastPing", "leastLoad"):
            kind, options = "url-test", {"tolerance": 0}
            if strategy == "leastLoad":
                approximate(f"Балансировщик «{tag}» использует url-test вместо leastLoad с весами и порогами.")
        elif strategy == "roundRobin":
            kind, options = "load-balance", {"strategy": "round-robin"}
        elif strategy == "random":
            approximate(f"Балансировщик «{tag}» использует round-robin для стратегии random.")
            kind, options = "load-balance", {"strategy": "round-robin"}
        else:
            raise ValueError(f"Неизвестная стратегия балансировщика «{tag}».")
        name = tags[tag]
        if any(member in reserved for member in members):
            raise ValueError(f"Служебный outbound входит в балансировщик «{tag}».")
        if not fallback:
            return add_group(name, kind, members, **options)
        # Separate ordered fallback keeps the backup out of the primary strategy.
        if len(members) == 1:
            primary = members[0]
        else:
            primary = name + " primary"
            while primary in occupied:
                primary += " primary"
            occupied.add(primary)
            add_group(primary, kind, members, **options)
        return add_group(name, "fallback", [primary, fallback])

    def from_outbound(tag):
        item = by_tag.get(tag)
        if item is None:
            raise ValueError(f"Цель маршрута Xray «{tag}» отсутствует.")
        protocol = str(item.get("protocol") or "")
        settings = item.get("settings") or {}
        if protocol in {"freedom", "direct"}:
            if settings in (
                {"firewall": [{"action": "block", "logLevel": "none"}]},
                {"firewall": [{"action": "block", "logLevel": "none", "reply": {"type": "http"}}]},
            ):
                return "REJECT"
            if settings.get("firewall") or settings.get("finalRules"):
                raise ValueError(f"Правила firewall прямого outbound «{tag}» не переносятся в Mihomo.")
            if settings.get("redirect") or item.get("sendThrough") or item.get("proxySettings") or (
                (item.get("streamSettings") or {}).get("sockopt") or {}
            ).get("dialerProxy"):
                raise ValueError(f"Прямой outbound «{tag}» содержит перенаправление, привязку или цепочку.")
            return "DIRECT"
        if protocol in {"blackhole", "block"}:
            return "REJECT"
        if protocol == "loopback":
            inbound = settings.get("inboundTag")
            for i, rule in enumerate(rules):
                if set(rule) <= {"type", "inboundTag", "outboundTag", "balancerTag", "ruleTag"} and (
                    inbound and _values(rule.get("inboundTag")) == [inbound]
                ):
                    if i != 0:
                        approximate(f"Loopback «{tag}» переносится в группу без повторного прохода предыдущих правил.")
                    consumed_loopbacks.add(i)
                    return resolve(rule.get("balancerTag") or rule.get("outboundTag"))
            raise ValueError(f"Для loopback «{tag}» требуется отдельное правило по inboundTag.")
        stream = item.get("streamSettings") or {}
        network = str(stream.get("network") or "tcp").lower()
        if network == "raw":
            item = {**item, "streamSettings": {**stream, "network": "tcp"}}
        elif network not in {"tcp", "ws", "grpc", "httpupgrade", "xhttp", "hysteria", "hysteria2", "mkcp", "kcp"}:
            raise ValueError(f"Неподдерживаемый транспорт «{network}» у «{tag}».")
        if item.get("sendThrough"):
            raise ValueError(f"Привязка исходящего адреса sendThrough у «{tag}» не переносится.")
        if len(settings.get("vnext") or settings.get("servers") or []) > 1 or any(
            len(server.get("users") or []) > 1 for server in settings.get("vnext") or []
        ):
            raise ValueError(f"Outbound «{tag}» содержит несколько серверов или пользователей.")
        converted = convert_outbound_to_mihomo(item, tags[tag])
        if not converted:
            raise ValueError(f"Неподдерживаемый или неполный outbound «{tag}» ({protocol}).")
        proxy = yaml.safe_load(converted.yaml)[0]
        legacy = item.get("proxySettings") or {}
        dialer = (stream.get("sockopt") or {}).get("dialerProxy")
        if legacy.get("tag"):
            if dialer:
                raise ValueError(f"У «{tag}» одновременно заданы proxySettings и dialerProxy.")
            if not legacy.get("transportLayer"):
                approximate(f"Цепочка «{tag}» из proxySettings переносится через dialer-proxy.")
            dialer = legacy["tag"]
        if dialer:
            proxy["dialer-proxy"] = resolve(dialer)
        proxies.append(proxy)
        return tags[tag]

    default = resolve(next(iter(by_tag)))
    inbound_names = {listener["name"] for listener in (base.get("listeners") or [])
                     if isinstance(listener, dict) and isinstance(listener.get("name"), str)}
    # Resolve referenced loopbacks before iterating so their private ingress rules can be removed.
    for rule in rules:
        if rule.get("balancerTag") and rule.get("outboundTag"):
            raise ValueError("У правила Xray одновременно заданы balancerTag и outboundTag.")
        target = rule.get("balancerTag") or rule.get("outboundTag")
        if target:
            resolve(target)
    mihomo_rules = []
    for i, rule in enumerate(rules):
        if i in consumed_loopbacks:
            continue
        try:
            match = _route_match(rule, inbound_names=inbound_names, no_resolve=strategy == "AsIs")
        except ValueError as error:
            approximate(f"Правило Xray №{i + 1} пропущено — {error}.")
            continue
        target = resolve(rule.get("balancerTag") or rule.get("outboundTag"))
        if match.startswith(("IP-CIDR,", "IP-CIDR6,", "GEOIP,")) and match.endswith(",no-resolve"):
            mihomo_rules.append(f"{match.removesuffix(',no-resolve')},{target},no-resolve")
        else:
            mihomo_rules.append(f"{match},{target}")
        if match == "MATCH":
            break
    if not mihomo_rules or not mihomo_rules[-1].startswith("MATCH,"):
        mihomo_rules.append(f"MATCH,{default}")
    if not proxies:
        raise ValueError("Ни один прокси Xray не используется в маршрутизации.")
    config = dict(base)
    config.pop("sub-rules", None)
    config.update({"mode": "rule", "proxies": proxies, "proxy-groups": groups, "rules": mihomo_rules})
    return yaml.safe_dump(config, allow_unicode=True, sort_keys=False), names[index], warnings
