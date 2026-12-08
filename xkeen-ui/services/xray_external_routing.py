"""Preview native Xray routing or compile compatible external routing fields."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import replace

from services.subscription_routing import _https, parse_link, resolve_link
from services.subscription_source import MAX_PROFILE_SOURCE_BYTES, SourceError, load_subscription_json

_CATEGORIES = ("block", "direct", "proxy")
_DNS = {"remotedns", "domesticdns", "dnshosts", "fakedns", "bypasslocaldns"} | {
    zone + "dns" + suffix for zone in ("remote", "domestic") for suffix in ("type", "domain", "ip")
}
_EXTENSIONS = {"directrules", "proxyrules", "blockrules", "ruleseturls"}
_GEODATA = {"geoipurl", "geositeurl", "geoiphash", "geositehash", "geoupdateintervalhours", "usechunkfiles"}
_METADATA = {"name", "id", "description", "type", "isdefault", "iseditable", "sortorder", "lastupdated",
             "createdat", "updatedat", "sourceurl", "updateinterval", "sourcelastupdated"}
_FIELDS = {"globalproxy", "routeorder", "domainstrategy", "bypassprivateips"} | {
    category + suffix for category in _CATEGORIES for suffix in ("sites", "ip")
}


def _error(message, code="xray_routing_invalid"):
    return SourceError(code, message, field="source")


def _boolean(value, default):
    if value in (None, ""):
        return default
    if type(value) is bool:
        return value
    if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
        return value.strip().lower() == "true"
    raise _error("Ожидалось значение true или false.")


def _list(value, name):
    if value in (None, ""):
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise _error(f"Поле {name} должно быть списком строк.")
    return [item.strip() for item in value]


def _domain(value):
    prefix, sep, pattern = value.partition(":")
    if not sep:
        return value
    if prefix.casefold() not in {"full", "domain", "keyword", "regexp", "geosite"} or not pattern:
        raise _error("Неподдерживаемое доменное условие.")
    return pattern if prefix.casefold() == "keyword" else prefix.casefold() + ":" + pattern


def _ip(value):
    if re.fullmatch(r"geoip:!?[a-z0-9_-]+", value, re.I):
        return value.lower()
    try:
        ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise _error("Некорректное IP-условие.") from exc
    return value


def _fetch(url):
    from services.subscription_http import read_subscription
    from services.url_policy import URLPolicy

    _https(url)
    data, headers, _ = read_subscription(
        url, headers={"Accept": "application/json, */*", "User-Agent": "Xkeen-UI"},
        policy=URLPolicy(allow_hosts=(), allow_custom_urls=True, allow_http=False, allow_private_hosts=False),
        timeout=12, max_bytes=MAX_PROFILE_SOURCE_BYTES,
    )
    return data.decode("utf-8-sig"), headers


def preview(value, targets, *, fetch=None):
    value = value.strip()
    if not value or len(value.encode("utf-8")) > MAX_PROFILE_SOURCE_BYTES:
        raise _error("Укажите ссылку маршрутизации или вставьте JSON до 2 МиБ.")
    details = {}
    if value.lower().startswith(("happ://", "incy://", "prizrak-box://")):
        if parse_link(value)["kind"] == "template":
            raise _error("Ссылка template содержит профиль Mihomo. Для Xray используйте routing или autorouting.",
                         "xray_requires_mihomo")
        source, details = resolve_link(value, fetch or _fetch)
        value = source.content
    elif value.startswith("https://"):
        try:
            value, _ = (fetch or _fetch)(value)
        except (OSError, ValueError) as exc:
            raise _error("Не удалось скачать маршрутизацию по HTTPS.") from exc
    try:
        raw = load_subscription_json(value)
    except ValueError as exc:
        raise _error("Некорректный JSON маршрутизации.") from exc
    if not isinstance(raw, dict):
        raise _error("Маршрутизация должна быть объектом JSON.")
    if "routing" in raw or "rules" in raw or "balancers" in raw:
        routing = raw.get("routing", raw)
        if not isinstance(routing, dict) or not {"rules", "balancers"}.intersection(routing):
            raise _error("В конфигурации Xray нет списка правил или балансировщиков.")
        for field in ("rules", "balancers"):
            items = routing.get(field, [])
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise _error(f"Поле Xray {field} должно быть списком объектов.")
        return {
            "routing": routing,
            "name": str(raw.get("remarks") or "Маршрутизация Xray")[:160],
            "origin": "Xray JSON",
            "warnings": ["Проверьте, что выходы и балансировщики из правил доступны в конфигурации Xray."],
        }
    data = {key.casefold(): value for key, value in raw.items()}
    incompatible = sorted(key for key in _EXTENSIONS if data.get(key))
    if incompatible:
        raise _error("Поля " + ", ".join(incompatible) + " используют наборы и правила Mihomo.",
                     "xray_requires_mihomo")
    unknown = sorted(data.keys() - _FIELDS - _METADATA - _DNS - _GEODATA)
    if unknown:
        raise _error("Неподдерживаемые поля маршрутизации " + ", ".join(unknown)[:200] + ".")
    if _boolean(data.get("usechunkfiles"), False):
        raise _error("UseChunkFiles требует формата загрузчика геоданных исходного клиента.",
                     "xray_geo_capability_required")
    strategy = str(data.get("domainstrategy") or "IPIfNonMatch").casefold()
    strategies = {"asis": "AsIs", "ipifnonmatch": "IPIfNonMatch", "ipondemand": "IPOnDemand"}
    if strategy not in strategies:
        raise _error("Неизвестный DomainStrategy.")
    order = str(data.get("routeorder") or "block-direct-proxy").strip().casefold().split("-")
    if sorted(order) != sorted(_CATEGORIES):
        raise _error("RouteOrder должен перечислять block, direct и proxy по одному разу.")
    if not all(isinstance(targets.get(category), str) and re.fullmatch(r"[^\s,\x00-\x1f]{1,128}", targets[category])
               for category in _CATEGORIES):
        raise _error("Укажите теги выходов Xray для прямых соединений, блокировки и прокси.")
    rules = []
    if _boolean(data.get("bypassprivateips"), False):
        rules.append({"type": "field", "ip": ["geoip:private"], "outboundTag": targets["direct"]})
    for category in order:
        for key, field, convert in (("sites", "domain", _domain), ("ip", "ip", _ip)):
            values = _list(data.get(category + key), category + key)
            if values:
                rules.append({"type": "field", field: [convert(item) for item in values], "outboundTag": targets[category]})
    fallback = targets["proxy"] if _boolean(data.get("globalproxy"), True) else targets["direct"]
    rules.append({"type": "field", "network": "tcp,udp", "outboundTag": fallback})
    warnings = []
    if any(data.get(key) for key in _DNS):
        warnings.append("DNS задаётся отдельно в настройках Xray. Предпросмотр содержит правила маршрутизации.")
    if any(data.get(key) for key in _GEODATA):
        warnings.append("Правила используют установленные на роутере базы Xray. URL геоданных из источника не применяются.")
    return {"routing": {"domainStrategy": strategies[strategy], "rules": rules},
            "name": str(data.get("name") or details.get("name") or "Внешняя маршрутизация")[:160],
            "origin": details.get("origin", "json"), "warnings": warnings}
