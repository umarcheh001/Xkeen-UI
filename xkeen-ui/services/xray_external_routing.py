"""Preview native Xray routing or compile compatible external routing fields."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urldefrag

from services import happ_links, happ_payloads
from services.subscription_routing import _https, parse_link, resolve_link
from services.subscription_source import MAX_PROFILE_SOURCE_BYTES, SourceError, describe_source, load_subscription_json
from utils.jsonc import strip_json_comments_text

_CATEGORIES = ("block", "direct", "proxy")
_PROFILE_WRAPPERS = ("configs", "items", "nodes", "profiles", "servers", "subscriptions")
_NATIVE_SECTIONS = {"routing", "rules", "balancers"}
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


def _fetch(url, *, request_headers=None):
    from services.subscription_http import read_subscription
    from services.url_policy import URLPolicy

    _https(url)
    data, headers, _ = read_subscription(
        url, headers={"Accept": "application/json, */*", "User-Agent": "Xkeen-UI", **(request_headers or {})},
        policy=URLPolicy(allow_hosts=(), allow_custom_urls=True, allow_http=False, allow_private_hosts=False),
        timeout=12, max_bytes=MAX_PROFILE_SOURCE_BYTES,
    )
    return data.decode("utf-8-sig"), headers


def _fetch_source(url, fetch, *, allow_happ_redirect=False):
    try:
        url = _https(urldefrag(url).url)
        return (fetch or _fetch)(url)
    except HTTPError as exc:
        if allow_happ_redirect and (target := happ_links.crypt_redirect(exc)):
            return _fetch_crypt(target, fetch)
        raise _error(f"Поставщик вернул HTTP {exc.code}. Проверьте ссылку и доступ к подписке.",
                     "xray_routing_http_error") from exc
    except UnicodeDecodeError as exc:
        raise _error("Источник вернул данные в неподдерживаемой кодировке. Ожидается UTF-8.") from exc
    except (OSError, ValueError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        message = "Не удалось подключиться к источнику по HTTPS."
        if str(reason).startswith("url_blocked:"):
            message = "Адрес источника заблокирован. Используйте публичный HTTPS-адрес."
        elif str(reason) == "subscription_too_large":
            message = "Источник превышает разрешённый размер (2 МиБ)."
        elif isinstance(reason, ssl.SSLError):
            message = "Не удалось установить защищённое соединение с поставщиком. Проверьте TLS и время роутера."
        elif isinstance(reason, socket.gaierror):
            message = "Не удалось найти адрес поставщика через DNS на роутере."
        elif isinstance(reason, TimeoutError):
            message = "Поставщик не ответил вовремя. Повторите запрос или проверьте доступ с роутера."
        elif isinstance(reason, SourceError):
            message = str(reason)
        raise _error(message, "xray_routing_fetch_error") from exc


def _fetch_crypt(link, fetch):
    resolved = happ_links.resolve_crypt_link(link)
    value = resolved["value"]
    headers = resolved.get("headers") or {}
    if resolved["kind"] == "url":
        request_headers = headers
        downloader = fetch or (lambda url: _fetch(url, request_headers=request_headers))
        text, headers = _fetch_source(value, downloader)
        try:
            value = happ_payloads.decrypt_subscription_body(value, text, headers) or text
        except happ_payloads.HappPayloadError as exc:
            raise _error("Не удалось расшифровать данные подписки Happ.", "happ_payload_decrypt_failed") from exc
    if len(value.encode("utf-8")) > MAX_PROFILE_SOURCE_BYTES:
        raise _error("Источник превышает разрешённый размер (2 МиБ).")
    return value, headers


def _native_routing(profile, fallback_name, include_profile=False):
    outbounds = profile.get("outbounds")
    full = include_profile and isinstance(outbounds, list) and outbounds and all(
        isinstance(item, dict) and isinstance(item.get("protocol"), str) for item in outbounds
    )
    routing = profile.get("routing", {} if full else profile)
    if not isinstance(routing, dict) or (not full and not {"rules", "balancers"}.intersection(routing)):
        raise _error("В конфигурации Xray нет списка правил или балансировщиков.")
    for field in ("rules", "balancers"):
        items = routing.get(field, [])
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise _error(f"Поле Xray {field} должно быть списком объектов.")
    warnings = ["Проверьте теги входов, выходов и балансировщиков в конфигурации роутера."]
    omitted = [key for key in ("dns", "inbounds", "outbounds", "observatory", "burstObservatory") if key in profile]
    if omitted:
        warnings.append("Предпросмотр переносит только routing. Остальные секции профиля: " + ", ".join(omitted) + ".")
    result = {
        "routing": routing,
        "name": str(profile.get("remarks") or fallback_name)[:160],
        "origin": "Xray JSON",
        "warnings": warnings,
    }
    if full:
        result["profile"] = profile
    return result


def _routing_profiles(value):
    if isinstance(value, list):
        for entry in value:
            yield from _routing_profiles(entry)
    elif isinstance(value, dict):
        if _NATIVE_SECTIONS.intersection(value) or "outbounds" in value:
            yield value
        else:
            for key in _PROFILE_WRAPPERS:
                if key in value:
                    yield from _routing_profiles(value[key])


def _source_format_error(source):
    if source.format in {"xray-nodes", "share-links"}:
        raise _error("Источник содержит только узлы. Добавьте их в окне «Подписки Xray».",
                     "xray_routing_nodes_only")
    messages = {
        "xray": "В подписке Xray нет конфигураций с маршрутизацией.",
        "mihomo-nodes": "Источник содержит узлы Mihomo. Используйте «Импорт в Mihomo».",
        "sing-box": "Источник содержит конфигурацию sing-box. Для шаблонов нужен формат Xray.",
        "html": "Поставщик вернул HTML. Проверьте ссылку и доступ к подписке.",
        "age": "Источник зашифрован AGE. Откройте его в окне «Подписки Xray».",
        "mihomo": "Источник содержит профиль Mihomo. Откройте его в мастере профилей Mihomo.",
        "mihomo-template": "Источник содержит шаблон Mihomo. Откройте его в разделе Mihomo.",
        "routing-yaml": "Источник содержит маршрутизацию YAML. Откройте её в разделе Mihomo.",
    }
    if source.format in messages:
        raise _error(messages[source.format], "xray_routing_source_format")


def preview(value, targets, *, fetch=None, include_profile=False):
    value = happ_links.normalize_happ_deep_link(value.strip().lstrip("\ufeff"))
    if not value or len(value.encode("utf-8")) > MAX_PROFILE_SOURCE_BYTES:
        raise _error("Укажите ссылку маршрутизации или вставьте JSON до 2 МиБ.")
    details, headers = {}, {}
    if happ_links.is_happ_deep_link(value):
        value, headers = _fetch_crypt(value, fetch)
    elif value.lower().startswith(("happ://", "incy://", "prizrak-box://")):
        if parse_link(value)["kind"] == "template":
            raise _error("Ссылка template содержит профиль Mihomo. Для Xray используйте routing или autorouting.",
                         "xray_requires_mihomo")
        source, details = resolve_link(value, fetch or _fetch)
        value = source.content
    elif value.lower().startswith("https://"):
        value, headers = _fetch_source(value, fetch, allow_happ_redirect=True)
    elif value.lower().startswith("http://"):
        raise _error("Для внешнего источника требуется HTTPS.")
    try:
        raw = load_subscription_json(strip_json_comments_text(value.lstrip("\ufeff")))
    except json.JSONDecodeError as exc:
        source = describe_source(value, headers=headers)
        if source.format in {"xray", "routing-json"} and source.content != value:
            raw = load_subscription_json(source.content)
        else:
            _source_format_error(source)
            raise _error(f"Некорректный JSON маршрутизации. Строка {exc.lineno}, столбец {exc.colno}.") from exc
    except SourceError:
        raise
    except ValueError as exc:
        raise _error("Некорректный JSON маршрутизации.") from exc
    if isinstance(raw, list) or isinstance(raw, dict) and not _NATIVE_SECTIONS.intersection(raw) and any(
        key in raw for key in _PROFILE_WRAPPERS
    ):
        profiles = []
        skipped = 0
        for index, profile in enumerate(_routing_profiles(raw), 1):
            try:
                profiles.append(_native_routing(profile, f"Профиль {index}", include_profile))
            except SourceError:
                skipped += 1
        if not profiles:
            _source_format_error(describe_source(value, headers=headers))
            raise _error("В источнике нет профилей Xray с корректной маршрутизацией.")
        result = dict(profiles[0])
        if len(profiles) > 1:
            result["profiles"] = profiles
        if skipped:
            result["notice"] = f"Пропущено профилей без корректной маршрутизации: {skipped}."
        return result
    if not isinstance(raw, dict):
        raise _error("Маршрутизация должна быть объектом JSON.")
    if _NATIVE_SECTIONS.intersection(raw) or include_profile and "outbounds" in raw:
        return _native_routing(raw, "Профиль Xray", include_profile)
    if any(key in raw for key in ("outbounds", "inbounds", "proxies", "proxy-providers")):
        _source_format_error(describe_source(value, headers=headers))
        raise _error("В конфигурации нет правил маршрутизации Xray.")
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
