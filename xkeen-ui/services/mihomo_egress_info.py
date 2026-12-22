"""Small, cached public egress lookup routed through Mihomo's HTTP proxy."""

from __future__ import annotations

import http.client
import ipaddress
import json
import math
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit


IP_LOOKUP_URL = "https://ipapi.co/json/"
IP_LOOKUP_FALLBACK_URL = "https://api.ip2location.io/"
IP_LOOKUP_LAST_RESORT_URL = "https://api.ipify.org?format=json"
DEFAULT_RETRY_AFTER_SECONDS = 60
DEFAULT_CACHE_TTL_SECONDS = 300.0
MIN_FORCE_REFRESH_SECONDS = 10.0
MAX_RESPONSE_BYTES = 64 * 1024
DEFAULT_TIMEOUT_SECONDS = 7.0

_LOCK = threading.Lock()
_CACHE: dict[int, dict[str, Any]] = {}
_COOLDOWNS: dict[tuple[int, str], tuple[int, int]] = {}


class MihomoEgressInfoError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        status: int = 502,
        upstream_status: int | None = None,
        retry_after_seconds: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status = status
        self.upstream_status = upstream_status
        self.retry_after_seconds = retry_after_seconds


def _text(value: Any, limit: int = 256) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set, bool)):
        return ""
    return str(value).replace("\x00", "").strip()[: max(0, int(limit))]


def _normalize_payload(raw: Any) -> dict[str, Any]:
    payload = raw if isinstance(raw, Mapping) else {}
    if payload.get("error") is True:
        raise MihomoEgressInfoError(
            "Сервис определения IP отклонил запрос.",
            code="egress_lookup_rejected",
        )

    ip_text = _text(payload.get("ip"), 64)
    try:
        address = ipaddress.ip_address(ip_text)
    except ValueError as exc:
        raise MihomoEgressInfoError(
            "Сервис определения IP вернул некорректный адрес.",
            code="egress_lookup_invalid_response",
        ) from exc

    country_code = _text(payload.get("country_code") or payload.get("country"), 2).upper()
    asn = _text(payload.get("asn"), 32).upper()
    if asn and not asn.startswith("AS") and asn.isdigit():
        asn = f"AS{asn}"

    return {
        "ip": str(address),
        "ip_version": f"IPv{address.version}",
        "city": _text(payload.get("city") or payload.get("city_name"), 128),
        "region": _text(payload.get("region") or payload.get("region_name"), 128),
        "country": _text(payload.get("country_name"), 128),
        "country_code": country_code if len(country_code) == 2 else "",
        "asn": asn,
        "organization": _text(payload.get("org") or payload.get("as"), 256),
        "timezone": _text(payload.get("timezone") or payload.get("time_zone"), 128),
    }


def _retry_after(value: str, wall_clock: Callable[[], float]) -> int | None:
    value = value.strip()
    try:
        # RFC Retry-After allows a delay in seconds or a date in GMT.
        if value.isascii() and value.isdecimal():
            return max(1, int(value))
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(1, math.ceil(date.timestamp() - wall_clock()))
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _upstream_error(status: int, retry_after: int | None = None) -> MihomoEgressInfoError:
    if status == 429:
        return MihomoEgressInfoError(
            "Внешний сервис определения IP ограничил частоту запросов.",
            code="egress_lookup_rate_limited",
            upstream_status=status,
            retry_after_seconds=retry_after or DEFAULT_RETRY_AFTER_SECONDS,
        )
    return MihomoEgressInfoError(
        "Сервис определения IP временно недоступен.",
        code="egress_lookup_upstream_error",
        upstream_status=status,
        retry_after_seconds=retry_after,
    )


def _fetch_via_mihomo(
    proxy_port: int, timeout: float, url: str, wall_clock: Callable[[], float],
) -> Mapping[str, Any]:
    source = urlsplit(url)
    target = source.path or "/"
    if source.query:
        target += f"?{source.query}"
    try:
        # CONNECT keeps both fixed HTTPS requests on the same Mihomo listener.
        with closing(http.client.HTTPSConnection("127.0.0.1", proxy_port, timeout=timeout)) as conn:
            conn.set_tunnel(source.hostname, 443)
            conn.request("GET", target, headers={
                "Accept": "application/json",
                "Connection": "close",
                "User-Agent": "Xkeen-UI egress-check/1",
            })
            with conn.getresponse() as response:
                if response.status != 200:
                    retry_after = response.getheader("Retry-After", "") if response.status in (429, 503) else ""
                    raise _upstream_error(response.status, _retry_after(retry_after, wall_clock))
                content_type = (response.getheader("Content-Type") or "").lower()
                body = response.read(MAX_RESPONSE_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise MihomoEgressInfoError(
            "Не удалось проверить IP через Mihomo.",
            code="egress_lookup_unreachable",
        ) from exc

    if "json" not in content_type:
        raise MihomoEgressInfoError(
            "Сервис определения IP вернул неожиданный ответ.",
            code="egress_lookup_invalid_response",
        )
    if len(body) > MAX_RESPONSE_BYTES:
        raise MihomoEgressInfoError(
            "Ответ сервиса определения IP слишком большой.",
            code="egress_lookup_response_too_large",
        )
    try:
        decoded = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MihomoEgressInfoError(
            "Сервис определения IP вернул повреждённый ответ.",
            code="egress_lookup_invalid_response",
        ) from exc
    return decoded if isinstance(decoded, Mapping) else {}


def _fetch_source(
    port: int, timeout: float, url: str, clock: Callable[[], float], wall_clock: Callable[[], float],
) -> Mapping[str, Any]:
    key = (port, url)
    deadline, status = _COOLDOWNS.get(key, (0, 0))
    remaining = deadline - math.floor(clock())
    if remaining > 0:
        raise _upstream_error(status, remaining)

    _COOLDOWNS.pop(key, None)
    try:
        return _fetch_via_mihomo(port, timeout, url, wall_clock)
    except MihomoEgressInfoError as exc:
        if exc.upstream_status and exc.retry_after_seconds is not None:
            _COOLDOWNS[key] = (math.ceil(clock()) + exc.retry_after_seconds, exc.upstream_status)
        raise


def _lookup_via_mihomo(
    port: int, timeout: float, clock: Callable[[], float], wall_clock: Callable[[], float],
) -> dict[str, Any]:
    sources = (IP_LOOKUP_URL, IP_LOOKUP_FALLBACK_URL, IP_LOOKUP_LAST_RESORT_URL)
    errors: list[MihomoEgressInfoError] = []
    rate_limited_sources: list[str] = []

    for index, url in enumerate(sources):
        primary = index == 0
        try:
            raw = _fetch_source(port, timeout, url, clock, wall_clock)
            result = _normalize_payload(raw)
        except MihomoEgressInfoError as exc:
            if exc.upstream_status == 429:
                host = urlsplit(url).hostname
                if host and host not in rate_limited_sources:
                    rate_limited_sources.append(host)
            status = exc.upstream_status or 0
            primary_failure = primary and exc.code in {
                "egress_lookup_invalid_response",
                "egress_lookup_rejected",
                "egress_lookup_response_too_large",
                "egress_lookup_upstream_error",
            }
            temporary = exc.code == "egress_lookup_unreachable" or status in (408, 429) or status >= 500
            secondary_failure = not primary and (
                temporary or exc.code in {
                    "egress_lookup_invalid_response",
                    "egress_lookup_rejected",
                    "egress_lookup_response_too_large",
                    "egress_lookup_upstream_error",
                }
            )
            if not temporary and not primary_failure and not secondary_failure:
                raise
            errors.append(exc)
            continue

        host = urlsplit(url).hostname or ""
        response = {**result, "lookup_host": host}
        if index:
            response["fallback_used"] = True
            response["geo_available"] = any(
                result.get(field) for field in ("city", "region", "country", "country_code", "asn", "organization", "timezone")
            )
        if rate_limited_sources:
            response["rate_limited_sources"] = rate_limited_sources
            response["primary_rate_limited"] = urlsplit(IP_LOOKUP_URL).hostname in rate_limited_sources
        return response

    if errors:
        raise errors[-1]
    raise MihomoEgressInfoError(
        "Не удалось проверить IP через Mihomo.",
        code="egress_lookup_unreachable",
    )


def get_mihomo_egress_info(
    proxy_port: int,
    *,
    force_refresh: bool = False,
    ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    minimum_refresh_seconds: float = MIN_FORCE_REFRESH_SECONDS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], float] = time.time,
    fetcher: Callable[[int, float], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a bounded lookup, cached per local Mihomo proxy port."""

    try:
        port = int(proxy_port)
    except (TypeError, ValueError, OverflowError) as exc:
        raise MihomoEgressInfoError(
            "HTTP/mixed-port Mihomo не настроен.",
            code="mihomo_proxy_port_unavailable",
            status=409,
        ) from exc
    if not 1 <= port <= 65535:
        raise MihomoEgressInfoError(
            "HTTP/mixed-port Mihomo не настроен.",
            code="mihomo_proxy_port_unavailable",
            status=409,
        )

    ttl = max(10.0, float(ttl_seconds))
    minimum_refresh = max(1.0, float(minimum_refresh_seconds))
    with _LOCK:
        now = float(clock())
        cached = _CACHE.get(port)
        age = now - float(cached.get("cached_at", 0.0)) if cached else float("inf")
        if cached and ((age < ttl and not force_refresh) or age < minimum_refresh):
            return {
                **dict(cached["payload"]),
                "cached": True,
                "cache_age_seconds": max(0, int(age)),
            }

        timeout = float(timeout_seconds)
        normalized = (
            _lookup_via_mihomo(port, timeout, clock, wall_clock)
            if fetcher is None else _normalize_payload(fetcher(port, timeout))
        )
        normalized["checked_at"] = max(0, int(wall_clock()))
        _CACHE[port] = {"cached_at": clock(), "payload": dict(normalized)}
        return {**normalized, "cached": False, "cache_age_seconds": 0}


def reset_mihomo_egress_info_cache() -> None:
    with _LOCK:
        _CACHE.clear()
        _COOLDOWNS.clear()


__all__ = [
    "DEFAULT_CACHE_TTL_SECONDS",
    "IP_LOOKUP_URL",
    "IP_LOOKUP_FALLBACK_URL",
    "IP_LOOKUP_LAST_RESORT_URL",
    "MihomoEgressInfoError",
    "get_mihomo_egress_info",
    "reset_mihomo_egress_info_cache",
]
