"""Shared HTTP transport for subscription bodies."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import Future
from urllib.parse import urlsplit

from services.url_policy import is_url_allowed


_CONDITIONAL = {"if-none-match", "if-modified-since"}
_IN_FLIGHT: dict[tuple, Future] = {}
_LOCK = threading.Lock()
_MAX_FETCHES = 8
_MIHOMO_FAKE_IP_RANGE = ipaddress.ip_network("198.18.0.0/15")


def check_url(url, policy):
    try:
        parsed = urlsplit(url)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        if parsed.port == 0 or any(ord(char) <= 32 or ord(char) == 127 for char in url):
            raise ValueError
        allowed, reason = is_url_allowed(url, policy)
    except ValueError:
        raise ValueError("url_blocked:invalid_url") from None
    if not allowed:
        raise ValueError("url_blocked:" + reason)


def _checked_endpoints(address, policy, *, allow_fake_ip=False):
    host, port = address
    endpoints = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not endpoints:
        raise OSError("No usable address for the subscription host")
    addresses = []
    for _, _, _, _, peer in endpoints:
        ip = ipaddress.ip_address(peer[0].split("%", 1)[0])
        mapped = ip.ipv4_mapped if ip.version == 6 else None
        addresses.append(mapped or ip)
    if not policy.allow_private_hosts and not (
        allow_fake_ip and all(ip in _MIHOMO_FAKE_IP_RANGE for ip in addresses)
    ) and any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
        raise OSError("url_blocked:private_address")
    return endpoints


def _connect(address, timeout, source_address, policy):
    endpoints = _checked_endpoints(address, policy)
    deadline = time.monotonic() + timeout
    error = OSError("No usable address for the subscription host")
    for family, kind, protocol, _, peer in endpoints:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Subscription connection timed out")
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect(peer)
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    raise error


def _connection_factory(connection_type, policy):
    def factory(*args, **kwargs):
        connection = connection_type(*args, **kwargs)
        # Keep the original HTTP host and HTTPS SNI. Only the socket dials the
        # already checked address so a second DNS lookup cannot change it.
        connection._create_connection = lambda address, timeout, source_address: _connect(
            address, timeout, source_address, policy
        )
        return connection
    return factory


def _origin(url):
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def without_validators(headers):
    return {key: value for key, value in (headers or {}).items() if key.lower() not in _CONDITIONAL}


class SubscriptionRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, policy):
        self.policy = policy

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            check_url(newurl, self.policy)
        except ValueError as exc:
            if fp is not None:
                fp.close()
            raise urllib.error.URLError(str(exc)) from exc
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            other_origin = _origin(req.full_url) != _origin(newurl)
            for name, _ in redirected.header_items():
                if name.lower() in _CONDITIONAL or (other_origin and name.lower() != "accept"):
                    redirected.remove_header(name)
            # urllib drains the response before redirecting. Close the
            # HTTPResponse here so that read cannot block or buffer its body.
            if isinstance(fp, http.client.HTTPResponse):
                fp.close()
        return redirected


def subscription_opener(policy, *, insecure=False, proxy_port=None, redirect=None):
    handlers = [redirect or SubscriptionRedirect(policy)]
    if proxy_port is not None:
        # The configured Mihomo listener resolves names for the existing
        # fake-IP fallback. System proxy environment variables are ignored.
        class MihomoProxy(urllib.request.ProxyHandler):
            def proxy_open(self, req, proxy, scheme):
                try:
                    _, host, port = _origin(req.full_url)
                    _checked_endpoints((host, port), policy, allow_fake_ip=True)
                except OSError as exc:
                    raise urllib.error.URLError(exc) from exc
                # This route is explicit. NO_PROXY must not silently bypass it.
                req.set_proxy(urlsplit(proxy).netloc, "http")

        proxy = f"http://127.0.0.1:{int(proxy_port)}"
        handlers.append(MihomoProxy({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))

        class HTTPHandler(urllib.request.HTTPHandler):
            def http_open(self, req):
                return self.do_open(_connection_factory(http.client.HTTPConnection, policy), req)

        class HTTPSHandler(urllib.request.HTTPSHandler):
            def https_open(self, req):
                return self.do_open(_connection_factory(http.client.HTTPSConnection, policy), req, context=self._context)

        handlers.extend([HTTPHandler(), HTTPSHandler(context=ssl._create_unverified_context() if insecure else None)])
    return urllib.request.build_opener(*handlers)


def _read(url, headers, policy, timeout, max_bytes, insecure, proxy_port):
    request = urllib.request.Request(url, headers=headers)
    opener = subscription_opener(policy, insecure=insecure, proxy_port=proxy_port)
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 304 or not (
            exc.geturl() == url and any(key.lower() in _CONDITIONAL for key in headers)
        ):
            exc.close()
            raise
        response = exc
    with response:
        status = response.status
        response_headers = {key.lower(): value for key, value in response.headers.items()}
        if response.geturl() != url:
            response_headers.pop("etag", None)
            response_headers.pop("last-modified", None)
        return response.read(max_bytes + 1), response_headers, status


def read_subscription(url, *, headers, policy, timeout, max_bytes, insecure=False, proxy_port=None):
    """Share a currently running fetch with identical inputs. Keep no body cache."""
    check_url(url, policy)
    # Conditional and unconditional requests have different results (304/200).
    request_headers = tuple(sorted(urllib.request.Request(url, headers=headers).header_items()))
    key = (url, request_headers, policy, timeout, max_bytes, insecure, proxy_port)
    with _LOCK:
        pending = _IN_FLIGHT.get(key)
        if pending is None:
            if len(_IN_FLIGHT) >= _MAX_FETCHES:
                raise urllib.error.URLError("subscription_fetch_busy")
            pending = _IN_FLIGHT[key] = Future()
            owner = True
        else:
            owner = False
    if not owner:
        body, response_headers, status = pending.result(timeout=timeout)
        return body, dict(response_headers), status
    try:
        result = _read(url, headers, policy, timeout, max_bytes, insecure, proxy_port)
        if len(result[0]) > max_bytes:
            raise ValueError("subscription_too_large")
        pending.set_result(result)
        body, response_headers, status = result
        return body, dict(response_headers), status
    except BaseException as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _LOCK:
            del _IN_FLIGHT[key]
