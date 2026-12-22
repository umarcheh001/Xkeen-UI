from __future__ import annotations

from unittest.mock import MagicMock, call

import pytest

from services.mihomo_egress_info import (
    MAX_RESPONSE_BYTES,
    MihomoEgressInfoError,
    get_mihomo_egress_info,
    reset_mihomo_egress_info_cache,
)


def setup_function():
    reset_mihomo_egress_info_cache()


def test_egress_info_normalizes_and_caches_bounded_fields():
    calls = []

    def fetcher(port, timeout):
        calls.append((port, timeout))
        return {
            "ip": "2001:db8::8",
            "version": "IPv6",
            "city": "Helsinki",
            "region": "Uusimaa",
            "country_name": "Finland",
            "country_code": "fi",
            "asn": "64500",
            "org": "Example Network",
            "timezone": "Europe/Helsinki",
            "latitude": 60.1,
            "longitude": 24.9,
            "postal": "00100",
        }

    first = get_mihomo_egress_info(
        7890, fetcher=fetcher, clock=lambda: 100, wall_clock=lambda: 1000,
    )
    second = get_mihomo_egress_info(
        7890, fetcher=fetcher, clock=lambda: 120, wall_clock=lambda: 1001,
    )

    assert first == {
        "ip": "2001:db8::8",
        "ip_version": "IPv6",
        "city": "Helsinki",
        "region": "Uusimaa",
        "country": "Finland",
        "country_code": "FI",
        "asn": "AS64500",
        "organization": "Example Network",
        "timezone": "Europe/Helsinki",
        "checked_at": 1000,
        "cached": False,
        "cache_age_seconds": 0,
    }
    assert second["cached"] is True
    assert second["cache_age_seconds"] == 20
    assert calls == [(7890, 7.0)]


def test_egress_info_force_refresh_is_rate_limited():
    values = iter(({"ip": "203.0.113.1"}, {"ip": "203.0.113.2"}))
    fetcher = lambda _port, _timeout: next(values)
    first = get_mihomo_egress_info(7890, fetcher=fetcher, clock=lambda: 10)
    limited = get_mihomo_egress_info(7890, force_refresh=True, fetcher=fetcher, clock=lambda: 15)
    refreshed = get_mihomo_egress_info(7890, force_refresh=True, fetcher=fetcher, clock=lambda: 21)
    assert first["ip"] == "203.0.113.1"
    assert limited["ip"] == "203.0.113.1"
    assert limited["cached"] is True
    assert refreshed["ip"] == "203.0.113.2"


@pytest.mark.parametrize("port", (None, 0, 65536, "bad"))
def test_egress_info_rejects_missing_proxy_port(port):
    with pytest.raises(MihomoEgressInfoError) as captured:
        get_mihomo_egress_info(port, fetcher=lambda *_args: {"ip": "203.0.113.8"})
    assert captured.value.code == "mihomo_proxy_port_unavailable"


@pytest.mark.parametrize("payload", ({}, {"ip": "not-an-ip"}, {"ip": "203.0.113.8", "error": True}))
def test_egress_info_rejects_invalid_upstream_payload(payload):
    with pytest.raises(MihomoEgressInfoError):
        get_mihomo_egress_info(7890, fetcher=lambda *_args: payload)


@pytest.mark.parametrize("retry_after", ("30", "Thu, 01 Jan 1970 00:17:10 GMT"))
def test_egress_info_uses_same_listener_and_caches_fallback_until_retry_after(monkeypatch, retry_after):
    primary = MagicMock(status=429)
    primary.getheader.return_value = retry_after
    fallback = MagicMock(status=200)
    fallback.getheader.return_value = "application/json"
    fallback.read.return_value = (
        b'{"ip":"203.0.113.8","country_code":"NL","country_name":"Netherlands",'
        b'"region_name":"Noord-Holland","city_name":"Amsterdam","asn":"210644",'
        b'"as":"Aeza Group LLC","time_zone":"+01:00"}'
    )
    primary_recovered = MagicMock(status=200)
    primary_recovered.getheader.return_value = "application/json"
    primary_recovered.read.return_value = b'{"ip":"203.0.113.9","country_code":"FI"}'
    connection = MagicMock()
    connection.getresponse.side_effect = [
        response_context(response)
        for response in (primary, fallback, fallback, primary_recovered)
    ]
    connect = MagicMock(return_value=connection)
    monkeypatch.setattr("services.mihomo_egress_info.http.client.HTTPSConnection", connect)
    monkeypatch.setenv("NO_PROXY", "*")

    result = get_mihomo_egress_info(7890, clock=lambda: 100, wall_clock=lambda: 1000)
    cached = get_mihomo_egress_info(7890, clock=lambda: 105)
    early = get_mihomo_egress_info(7890, force_refresh=True, clock=lambda: 110)
    recovered = get_mihomo_egress_info(7890, force_refresh=True, clock=lambda: 130)

    assert result["ip"] == "203.0.113.8"
    assert result["lookup_host"] == "api.ip2location.io"
    assert result["geo_available"] is True
    assert result["primary_rate_limited"] is True
    assert result["country_code"] == "NL"
    assert result["organization"] == "Aeza Group LLC"
    assert cached == {**result, "cached": True, "cache_age_seconds": 5}
    assert early["lookup_host"] == "api.ip2location.io"
    assert recovered["lookup_host"] == "ipapi.co"
    assert recovered["country_code"] == "FI"
    assert connect.call_args_list == [call("127.0.0.1", 7890, timeout=7.0)] * 4
    assert connection.set_tunnel.call_args_list == [
        call("ipapi.co", 443),
        call("api.ip2location.io", 443),
        call("api.ip2location.io", 443),
        call("ipapi.co", 443),
    ]
    fallback.read.assert_called_with(MAX_RESPONSE_BYTES + 1)


def test_egress_info_uses_ipify_when_ip2location_is_unavailable(monkeypatch):
    primary = MagicMock(status=429)
    primary.getheader.return_value = "60"
    secondary = MagicMock(status=503)
    secondary.getheader.return_value = "60"
    tertiary = MagicMock(status=200)
    tertiary.getheader.return_value = "application/json"
    tertiary.read.return_value = b'{"ip":"203.0.113.8"}'
    connection = MagicMock()
    connection.getresponse.side_effect = [
        response_context(response) for response in (primary, secondary, tertiary)
    ]
    monkeypatch.setattr("services.mihomo_egress_info.http.client.HTTPSConnection", MagicMock(return_value=connection))

    result = get_mihomo_egress_info(7890, clock=lambda: 100, wall_clock=lambda: 1000)

    assert result["lookup_host"] == "api.ipify.org"
    assert result["geo_available"] is False
    assert result["rate_limited_sources"] == ["ipapi.co"]
    assert result["primary_rate_limited"] is True
    assert connection.set_tunnel.call_args_list == [
        call("ipapi.co", 443),
        call("api.ip2location.io", 443),
        call("api.ipify.org", 443),
    ]


def test_egress_info_uses_ip2location_when_ipapi_is_forbidden(monkeypatch):
    primary = MagicMock(status=403)
    primary.getheader.return_value = "text/html"
    fallback = MagicMock(status=200)
    fallback.getheader.return_value = "application/json"
    fallback.read.return_value = (
        b'{"ip":"203.0.113.10","country_code":"NL","country_name":"Netherlands",'
        b'"city_name":"Amsterdam","asn":"210644","as":"Aeza Group LLC"}'
    )
    connection = MagicMock()
    connection.getresponse.side_effect = [response_context(primary), response_context(fallback)]
    monkeypatch.setattr("services.mihomo_egress_info.http.client.HTTPSConnection", MagicMock(return_value=connection))

    result = get_mihomo_egress_info(7890, clock=lambda: 100, wall_clock=lambda: 1000)

    assert result["lookup_host"] == "api.ip2location.io"
    assert result["fallback_used"] is True
    assert result["geo_available"] is True
    assert result["country_code"] == "NL"
    assert result.get("primary_rate_limited") is None
    assert connection.set_tunnel.call_args_list == [
        call("ipapi.co", 443),
        call("api.ip2location.io", 443),
    ]


def response_context(response):
    context = MagicMock()
    context.__enter__.return_value = response
    return context
