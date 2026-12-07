import base64
import json
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from services import subscription_http
from services.mihomo_hwid_sub import fetch_mihomo_profile_source
from services.subscription_source import SourceError, describe_source
from services.url_policy import URLPolicy


def test_metadata_precedence_and_url_safe_encoding():
    title = base64.urlsafe_b64encode("Дом 🌐".encode()).decode().rstrip("=")
    config = '{"outbounds": [{"protocol": "vless"}]}'
    inner = f"# profile-update-interval: 12\n# profile-title: base64:{title}\n{config}"
    encoded = base64.urlsafe_b64encode(inner.encode()).decode().rstrip("=")
    source = describe_source(
        f"# PROFILE-UPDATE-INTERVAL: 24\nbase64:{encoded}",
        headers={"Profile-Update-Interval": "36", "Cookie": "private"},
        url="https://example.test/private?token=secret",
    )
    assert source.format == "xray"
    assert source.content == config
    assert source.metadata == {"profile-title": "Дом 🌐", "profile-update-interval": "36"}
    assert source.public() == {
        "format": "xray", "origin": "example.test", "profile_update_interval": "36", "warnings": [],
    }


def test_subscription_userinfo_keeps_valid_numbers_and_discards_other_metadata():
    config = '# subscription-userinfo: upload=90; total=200\nvless://test'
    assert describe_source(config).public()["subscription_usage"] == {"upload": 90, "total": 200}
    usage = describe_source(config, headers={"Subscription-Userinfo": (
        "Upload=0; download=80; total=1000; expire=1893456000; secret=hidden; broken"
    )}).public()["subscription_usage"]
    assert usage == {"upload": 0, "download": 80, "total": 1000, "expire": 1893456000}
    bad = {"subscription-userinfo": "upload=-1; download=NaN; total=0; expire=9999999999999999"}
    assert "subscription_usage" not in describe_source(config, headers=bad).public()


def test_html_with_proxy_link_and_yaml_with_anchors():
    html = "<!-- header --><html><body>vless://example</body></html>"
    assert describe_source(html).format == "html"
    yaml = "defaults: &local {type: direct}\nproxies: [{<<: *local, name: direct-node}]\nrules: ['MATCH,direct-node']"
    assert describe_source(yaml).content == yaml
    with pytest.raises(SourceError, match="циклическая"):
        describe_source("proxies: &loop [*loop]\nrules: []")
    encoded = base64.b64encode(base64.b64encode(yaml.encode())).decode()
    assert describe_source(encoded).format == "unknown"


def test_recognizes_a_bare_yaml_node_list():
    assert describe_source("- name: Local\n  type: direct\n").format == "mihomo-nodes"


@pytest.mark.parametrize("shape", ["outbounds", "proxies", "routing"])
def test_json_depth_is_checked_inside_recognized_sections(shape):
    nested = [0]
    for _ in range(32):
        nested = [nested]
    with pytest.raises(SourceError) as error:
        describe_source(json.dumps({shape: nested, "rules": []}))
    assert error.value.code == "source_depth"
    assert error.value.hint


@pytest.fixture
def server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{self.server.server_port}/feed")
                self.end_headers()
                return
            unchanged = self.headers.get("If-None-Match") == '"revision"'
            self.send_response(304 if unchanged else 200)
            if unchanged and self.path == "/usage":
                self.send_header("subscription-userinfo", "download=600; expire=1893456000")
            if not unchanged:
                self.send_header("ETag", '"revision"')
            self.end_headers()
            if not unchanged:
                self.wfile.write(b"proxies: [{name: Synthetic, type: direct}]\nrules: ['MATCH,Synthetic']")

        def log_message(self, *_):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", seen
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_conditional_response_carries_updated_usage(server):
    origin, _ = server
    policy = URLPolicy((), True, True, True)
    url = origin + "/usage"
    _, info = fetch_mihomo_profile_source(url, policy=policy)
    body, unchanged = fetch_mihomo_profile_source(url, policy=policy, validators=info["validators"])
    assert not body and unchanged["not_modified"]
    assert unchanged["subscription_usage"] == {"download": 600, "expire": 1893456000}


def test_conditional_request_depends_on_url_and_profile(server):
    origin, seen = server
    policy = URLPolicy((), True, True, True)
    url = origin + "/feed"
    _, info = fetch_mihomo_profile_source(url, policy=policy, user_agent="Client/1")
    validators = info["validators"]
    _, unchanged = fetch_mihomo_profile_source(url, policy=policy, user_agent="Client/1", validators=validators)
    assert unchanged["not_modified"]
    for next_url, agent in ((url, "Client/2"), (url + "?new", "Client/1")):
        assert fetch_mihomo_profile_source(next_url, policy=policy, user_agent=agent, validators=validators)[0]
    assert [headers.get("If-None-Match") for _, headers in seen] == [None, '"revision"', None, None]


def test_cross_origin_redirect_drops_device_auth_and_validators(server):
    origin, seen = server
    policy = URLPolicy((), True, True, True)
    headers = {"Authorization": "Bearer private", "X-Hwid": "private", "If-None-Match": '"revision"'}
    _, response, status = subscription_http.read_subscription(
        origin + "/redirect", headers=headers, policy=policy, timeout=3, max_bytes=2048,
    )
    assert status == 200
    assert "etag" not in response
    assert "X-Hwid" in seen[0][1]
    assert all(name not in seen[1][1] for name in headers)


def test_explicit_mihomo_proxy_ignores_no_proxy(server, monkeypatch):
    origin, seen = server
    monkeypatch.setenv("NO_PROXY", "*")
    _, _, status = subscription_http.read_subscription(
        origin + "/feed", headers={}, policy=URLPolicy((), True, True, True),
        timeout=3, max_bytes=2048, proxy_port=int(origin.rsplit(":", 1)[1]),
    )
    assert status == 200
    assert seen[0][0] == origin + "/feed"


def test_direct_connection_checks_resolved_addresses_before_opening_socket(monkeypatch):
    monkeypatch.setattr(subscription_http.socket, "getaddrinfo", lambda *_a, **_kw: [
        (2, 1, 6, "", ("127.0.0.1", 80)),
    ])
    monkeypatch.setattr(subscription_http.socket, "socket", lambda *_: pytest.fail("Socket opened before checking DNS"))
    with pytest.raises(OSError, match="url_blocked:private_address"):
        subscription_http._connect(("example.test", 80), 3, None, URLPolicy((), True, False, True))


def test_concurrent_requests_share_only_identical_headers(monkeypatch):
    reading = threading.Event()
    waiting = threading.Event()
    release = threading.Event()
    requests = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    def read(_url, headers, *_):
        requests.append(headers)
        if headers["X-Hwid"] == "first":
            reading.set()
            assert release.wait(3)
        return headers["X-Hwid"].encode(), {}, 200

    monkeypatch.setattr(subscription_http, "Future", ObservedFuture)
    monkeypatch.setattr(subscription_http, "_read", read)

    def fetch(hwid):
        return subscription_http.read_subscription(
            "https://example.test/feed", headers={"X-Hwid": hwid},
            policy=URLPolicy((), allow_custom_urls=True), timeout=3, max_bytes=2048,
        )[0]

    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(fetch, "first")
        try:
            assert reading.wait(3)
            duplicate = pool.submit(fetch, "first")
            assert waiting.wait(3)
            assert pool.submit(fetch, "second").result(3) == b"second"
        finally:
            release.set()
        assert first.result(3) == duplicate.result(3) == b"first"
    assert requests == [{"X-Hwid": "first"}, {"X-Hwid": "second"}]
    assert not subscription_http._IN_FLIGHT
