"""Import external routing proposals and compile a bounded Mihomo subset."""

import hashlib
import ipaddress
import re
from dataclasses import replace
from urllib.parse import parse_qs, unquote, urlsplit

from services.subscription_source import (
    MAX_PROFILE_SOURCE_BYTES, SourceError, _decode_base64, describe_source, load_subscription_json,
)


_LINK = re.compile(r"^(happ|incy|prizrak-box)://(template|routing|autorouting)/(add|onadd)(?:/(.+)|\?data=(.+))$", re.I)
_LINK_SCHEMES = r"(?:happ|incy|prizrak-box)://"
_BODY_LINK = re.compile(
    _LINK_SCHEMES + r"(?:template|routing|autorouting)/(?:add|onadd)(?:/|\?data=)\S+?"
    r"(?=;\s*" + _LINK_SCHEMES + r"|\s|$)", re.I,
)
_CATEGORIES = {"direct": "DIRECT", "block": "REJECT", "proxy": None}
_DNS_KEYS = {f"{zone}dns{field}" for zone in ("remote", "domestic") for field in ("type", "domain", "ip")}
_LIST_KEYS = {f"{category}{suffix}" for category in _CATEGORIES for suffix in ("sites", "ip", "rules")}
_FIELDS = _DNS_KEYS | _LIST_KEYS | {
    "name", "globalproxy", "routeorder", "domainstrategy", "geositeurl", "geoipurl", "lastupdated",
    "geositehash", "geoiphash", "geoupdateintervalhours", "ruleseturls",
    "fakedns", "dnshosts", "remotedns", "domesticdns", "usechunkfiles", "bypassprivateips", "bypasslocaldns",
    "id", "description", "type", "isdefault", "iseditable", "sortorder", "createdat", "updatedat",
    "sourceurl", "updateinterval", "sourcelastupdated",
}


def _error(message, hint=""):
    return SourceError("external_routing_invalid", message, field="url", hint=hint)


def parse_link(value):
    main, _, fragment = value.strip().partition("#")
    match = _LINK.fullmatch(main)
    if not match:
        raise _error("Неподдерживаемая ссылка на шаблон или маршрутизацию.")
    origin, category, action, path, query = match.groups()
    payload = path or query
    try:
        params = parse_qs(fragment, keep_blank_values=True, max_num_fields=32)
    except ValueError as exc:
        raise _error("Слишком много параметров внешней ссылки.") from exc
    refs = [payload if payload.lower().startswith("https://") else unquote(payload), *params.get("fallback", [])]
    if len(refs) > 6:
        raise _error("Допускается до пяти резервных адресов.")
    interval = params.get("update-interval", [""])[0]
    if interval and (not re.fullmatch(r"[0-9]{1,4}", interval) or int(interval) > 8760):
        raise _error("Интервал внешнего источника должен быть от 0 до 8760 часов.")
    try:
        primary_scheme = urlsplit(refs[0].removeprefix("base64:")).scheme
    except ValueError as exc:
        raise _error("Некорректный адрес внешнего источника.") from exc
    if category.lower() == "autorouting" or primary_scheme:
        _https(refs[0])
    for ref in refs[1:]:
        _https(ref)
    return {"origin": origin.lower(), "kind": category.lower(), "onadd": action.lower() == "onadd",
            "refs": refs, "name": params.get("name", [""])[0][:200], "interval": interval}


def proposals(source):
    for field in ("prizrak-routing", "routing"):
        if source.metadata.get(field):
            return field, _links(source.metadata[field])
    return "body", _links(source.content)


def proposal_fingerprint(source):
    field, links = proposals(source)
    if not links:
        return ""
    return hashlib.sha256(repr((field, links, recommendations(source))).encode("utf-8")).hexdigest()


def _links(text):
    return list(dict.fromkeys(link.removesuffix(";") for link in _BODY_LINK.findall(text)))[:10]


def public_proposal(link):
    try:
        spec = parse_link(link)
        label = spec["name"] or urlsplit(spec["refs"][0]).hostname or spec["origin"]
        return {"name": label, "kind": "template" if spec["kind"] == "template" else "routing"}
    except (SourceError, ValueError):
        return {"name": "Некорректная ссылка", "kind": "routing"}


def recommendations(source):
    values = {}
    for part in source.metadata.get("prizrak-routing-override", "").split(";"):
        key, _, value = part.strip().lower().partition("=")
        allowed = {"keys": {"true", "false"}, "templates": {"true", "false"},
                   "rule": {"true", "false", "subonly", "onlyadding"}}
        if value.strip() in allowed.get(key.strip(), {}):
            values[key.strip()] = value.strip()
    return values


def fetch_resource(url):
    from services import mihomo_profile_subscriptions as profiles

    _https(url)
    body, meta = profiles.fetch_mihomo_profile_source(url, policy=replace(profiles.policy(), allow_http=False))
    return body, {name.lower(): value for name, value in meta.get("source_headers", {}).items()}


def resolve_link(link, fetch):
    spec = parse_link(link)
    errors = []
    for index, ref in enumerate(spec["refs"]):
        try:
            parsed = urlsplit(ref.removeprefix("base64:"))
            if parsed.scheme == "https" and parsed.hostname:
                text, headers = fetch(ref)
                host = parsed.hostname
            elif not parsed.scheme and index == 0:
                text = _decode_base64(ref.removeprefix("base64:"), MAX_PROFILE_SOURCE_BYTES)
                if text is None:
                    raise _error("Неверное содержимое Base64.")
                headers, host = {}, ""
            else:
                raise _error("Для внешнего источника требуется HTTPS.")
            source = describe_source(text, headers=headers)
            expected = {"mihomo-template", "mihomo"} if spec["kind"] == "template" else {"routing-json"}
            if source.format not in expected:
                raise _error("Содержимое источника не соответствует типу ссылки.")
            if spec["kind"] == "template":
                from services.mihomo_router_universal import read_local_template

                read_local_template(source.content)
            return source, {**spec, "host": host, "fallback": host if index else "", "last_error": " · ".join(errors),
                            "header_interval": headers.get("template-update-interval", "")}
        except (SourceError, OSError, ValueError) as exc:
            message = str(exc) if isinstance(exc, SourceError) else "Ошибка получения внешнего источника"
            errors.append(message)
    raise _error("Не удалось открыть внешний источник.", " · ".join(errors))


def _boolean(value, field="GlobalProxy"):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise _error(f"{field} должен быть true или false.")


def _list(value, field):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise _error(f"{field} должен быть списком строк.")
    return [item.strip() for item in value]


def _domain(item):
    prefix, separator, value = item.partition(":")
    kind = {"full": "DOMAIN", "domain": "DOMAIN-SUFFIX", "keyword": "DOMAIN-KEYWORD",
            "regexp": "DOMAIN-REGEX", "geosite": "GEOSITE"}.get(prefix.lower()) if separator else "DOMAIN-KEYWORD"
    value = value if separator else item
    if not kind or not value or "," in value or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise _error(f"Неподдерживаемое доменное условие «{item[:80]}».")
    return kind, value


def _ip(item):
    if item.lower().startswith("geoip:") and re.fullmatch(r"[A-Za-z0-9_!@-]+", item[6:]):
        return "GEOIP", item[6:]
    try:
        network = ipaddress.ip_network(item, strict=False)
    except ValueError as exc:
        raise _error(f"Недопустимая IP-сеть «{item[:80]}».") from exc
    return ("IP-CIDR" if network.version == 4 else "IP-CIDR6"), str(network)


def _https(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme == "https" and parts.hostname and parts.username is None and not parts.fragment
                and parts.port != 0 and not any(ord(char) <= 32 or ord(char) == 127 for char in value)):
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise _error("Укажите HTTPS-адрес ресурса без учётных данных.")


def _dns_config(data, target):
    if not any(data.get(key) for key in _DNS_KEYS | {"dnshosts", "remotedns", "domesticdns"}):
        return {}, {}
    dns, hosts, bootstrap = {}, {}, []
    entries = data.get("dnshosts") or {}
    if not isinstance(entries, dict):
        raise _error("DnsHosts должен быть объектом.")
    for name, value in entries.items():
        values = value if isinstance(value, list) else [value]
        try:
            if not re.fullmatch(r"[\w.-]+", name) or not values:
                raise ValueError
            hosts[name] = [str(ipaddress.ip_address(ip)) for ip in values]
        except (ValueError, TypeError) as exc:
            raise _error("DnsHosts поддерживает имена и IP-адреса.") from exc
    for zone in ("remote", "domestic"):
        domain, ip = data.get(zone + "dnsdomain"), data.get(zone + "dnsip")
        legacy = data.get(zone + "dns")
        protocol = str(data.get(zone + "dnstype") or ("DoH" if domain else "DoU")).lower()
        if ip:
            try:
                ip = str(ipaddress.ip_address(ip))
            except ValueError as exc:
                raise _error("DNSIP должен быть IP-адресом.") from exc
            bootstrap.append(ip)
        host = domain or (f"[{ip}]" if ip and ":" in ip else ip) or legacy
        if not host:
            continue
        if not isinstance(host, str) or any(char.isspace() or char == "#" for char in host):
            raise _error("Недопустимый адрес DNS в маршрутизации.")
        if protocol == "doh" or (not domain and not ip and host.startswith("https://")):
            endpoint = _https(host if host.startswith("https://") else "https://" + host + "/dns-query")
        elif protocol in {"dot", "dou", "tcp"} and re.fullmatch(r"[\w.:[\]-]+", host):
            endpoint = {"dot": "tls://", "dou": "tcp://", "tcp": "tcp://"}[protocol] + host
        else:
            raise _error("Неподдерживаемый тип DNS.")
        try:
            hostname = urlsplit(endpoint).hostname
            if not hostname or urlsplit(endpoint).port == 0:
                raise ValueError
        except ValueError as exc:
            raise _error("Некорректный адрес DNS.") from exc
        if domain and ip and hostname:
            hosts.setdefault(hostname, [ip])
        if zone == "remote":
            dns["nameserver"] = [endpoint + "#" + target]
        else:
            dns.update({"direct-nameserver": [endpoint], "proxy-server-nameserver": [endpoint]})
    if bootstrap:
        dns["default-nameserver"] = list(dict.fromkeys(bootstrap))
    policy = {}
    for category, key in (("direct", "direct-nameserver"), ("proxy", "nameserver")):
        if key in dns:
            for item in _list(data.get(category + "sites"), category + "Sites"):
                kind, match = _domain(item)
                dns_key = {"DOMAIN": match, "DOMAIN-SUFFIX": "+." + match, "GEOSITE": "geosite:" + match}.get(kind)
                if dns_key:
                    policy[dns_key] = dns[key]
    if policy:
        dns["nameserver-policy"] = policy
    return dns, hosts


def compile_routing(text, target, *, origin="json", allow_approximate=False):
    raw = load_subscription_json(text)
    if not isinstance(raw, dict):
        raise _error("Ожидался JSON-объект маршрутизации.")
    data = {key.lower(): value for key, value in raw.items()}
    if len(data) != len(raw):
        raise _error("Обнаружены повторяющиеся поля маршрутизации.")
    unknown = sorted(set(data) - _FIELDS)
    if unknown:
        raise _error("Неподдерживаемые поля маршрутизации: " + ", ".join(unknown)[:400])
    strategy = str(data.get("domainstrategy") or "IPIfNonMatch").strip().lower()
    if strategy not in {"asis", "ipifnonmatch", "ipondemand"}:
        raise _error("Неизвестный DomainStrategy.")
    warnings = []
    if strategy != "asis" and any(data.get(category + "ip") for category in _CATEGORIES):
        message = ("IPIfNonMatch" if strategy == "ipifnonmatch" else "IPOnDemand") + (
            " переносится приближённо: Mihomo использует собственный порядок резолвинга DNS и IP-условий."
        )
        if not allow_approximate:
            raise SourceError("routing_approximation_required", message, field="approximate")
        warnings.append(message)
    global_proxy = _boolean(True if data.get("globalproxy") in (None, "") else data["globalproxy"])
    order = str(data.get("routeorder") or "block-direct-proxy").strip().lower().split("-")
    if len(order) != 3 or set(order) != set(_CATEGORIES):
        raise _error("RouteOrder должен перечислять block, direct и proxy по одному разу.")
    targets = {**_CATEGORIES, "proxy": target}
    rules = []
    if any(data.get(key) for key in (*[f"{category}rules" for category in order], "ruleseturls")) and origin in {"happ", "incy"}:
        raise _error("Поля DirectRules, ProxyRules, BlockRules и RuleSetUrls требуют формата Prizrak.")
    for category in order:
        for value in _list(data.get(f"{category}rules", []), f"{category}Rules"):
            parts = value.split(",")
            if len(parts) not in (2, 3) or parts[0] not in {
                "DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DOMAIN-REGEX", "GEOSITE", "GEOIP", "IP-CIDR", "IP-CIDR6", "RULE-SET",
            } or (len(parts) == 3 and parts[2] != "no-resolve"):
                raise _error(f"Неподдерживаемое правило Prizrak «{value[:80]}».")
            rules.append(",".join([*parts[:2], targets[category], *parts[2:]]))
    def site_rules(category):
        return [",".join([*_domain(item), targets[category]]) for item in _list(data.get(category + "sites"), category + "Sites")]

    def ip_rules(category):
        suffix = ",no-resolve" if strategy == "asis" else ""
        return [",".join([*_ip(item), targets[category]]) + suffix for item in _list(data.get(category + "ip"), category + "Ip")]

    if strategy == "ipifnonmatch":
        rules.extend(rule for build in (site_rules, ip_rules) for category in order for rule in build(category))
    else:
        rules.extend(rule for category in order for build in (site_rules, ip_rules) for rule in build(category))
    if _boolean(data.get("bypassprivateips") or False, "bypassPrivateIPs"):
        rules.insert(0, "GEOIP,private,DIRECT,no-resolve")
    for field in ("fakedns", "bypasslocaldns"):
        if _boolean(data.get(field) or False, field):
            raise _error(f"Параметр {field} требует отдельной настройки DNS роутера.")
    result = {"rules": [*rules, f"MATCH,{target if global_proxy else 'DIRECT'}"]}
    dns, hosts = _dns_config(data, target)
    if dns:
        result["dns"] = dns
    if hosts:
        result["hosts"] = hosts
    geox = {key.removesuffix("url"): _https(data[key]) for key in ("geositeurl", "geoipurl") if data.get(key)}
    if geox:
        result["geox-url"] = geox
    if geox or any(rule.startswith(("GEOIP,", "GEOSITE,")) for rule in rules):
        result["geodata-mode"] = True
    for key in ("geositehash", "geoiphash", "geoupdateintervalhours", "usechunkfiles"):
        if data.get(key):
            warnings.append(f"Параметр {key} сохранён в источнике и относится к обновлению геоданных.")
    providers = _rule_providers(data.get("ruleseturls"), rules, target)
    if providers:
        result["rule-providers"] = providers
    return result, warnings


def _rule_providers(value, rules, target):
    definitions = value or {}
    if not isinstance(definitions, dict):
        raise _error("RuleSetUrls должен быть объектом.")
    names = dict.fromkeys(rule.split(",")[1] for rule in rules if rule.startswith("RULE-SET,"))
    providers = {}
    for name in names:
        spec = definitions.get(name)
        if isinstance(spec, str):
            spec = {"url": spec}
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", name) or not isinstance(spec, dict)
                or set(spec) - {"url", "format", "behavior", "interval", "proxy", "size-limit"}):
            raise _error(f"Проверьте определение RuleSetUrls для «{name}».")
        url = _https(spec.get("url"))
        extension = urlsplit(url).path.rsplit(".", 1)[-1].lower()
        kind = spec.get("format", {"yaml": "yaml", "yml": "yaml", "mrs": "mrs"}.get(extension, "text"))
        behavior = spec.get("behavior", "classical")
        proxy = spec.get("proxy", "PROXY")
        interval = spec.get("interval", 86400)
        limit = spec.get("size-limit") or MAX_PROFILE_SOURCE_BYTES
        if (kind not in {"yaml", "text", "mrs"} or behavior not in {"domain", "ipcidr", "classical"}
                or (kind == "mrs" and behavior == "classical") or proxy not in {"DIRECT", "PROXY"}
                or type(interval) is not int or interval < 0 or type(limit) is not int or limit < 1):
            raise _error(f"Проверьте формат, поведение и параметры набора «{name}».")
        digest = hashlib.sha256(repr((url, kind, behavior)).encode("utf-8")).hexdigest()[:20]
        providers[name] = {"type": "http", "url": url, "behavior": behavior, "format": kind,
                           "interval": interval, "size-limit": limit, "proxy": target if proxy == "PROXY" else proxy,
                           "path": f"./ruleset/xkeen/{digest}.{kind}"}
    return providers
