"""Characterize the pre-migration boundaries; change deliberately in later stages."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

from services import mihomo_profile_subscriptions as profiles
from services.mihomo_xray_profile import convert_xray_profile

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tests/fixtures/subscription-baseline"
CASES = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))["cases"]
SPEC = importlib.util.spec_from_file_location("subscription_baseline", ROOT / "scripts/capture_subscription_baseline.py")
BASELINE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BASELINE)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_existing_parser_boundary(case, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline characterization must not fetch, validate against a live core or write state")

    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", forbidden)
    monkeypatch.setattr(profiles, "_validate", forbidden)
    monkeypatch.setattr(profiles, "_write", forbidden)
    assert BASELINE.observe(case) == BASELINE.expected_after_stage1(case)


def test_full_yaml_preserves_provider_override_and_nested_chain():
    body = (DATA / "chain-provider.yaml").read_text(encoding="utf-8")
    content, meta = profiles._prepare({"format": "auto"}, base="", pasted=body)
    assert content == body
    config = yaml.safe_load(content)
    assert meta["format"] == "mihomo"
    assert config["proxy-providers"]["exits"]["override"]["dialer-proxy"] == "Entry"
    assert config["proxy-groups"][0]["proxies"] == ["Exit fallback"]
    assert config["proxy-groups"][1]["use"] == ["exits"]
    assert config["proxy-groups"][2]["proxies"] == ["Synthetic Entry"]


def test_full_xray_conversion_preserves_chain_loopback_reserve_and_local_port():
    body = (DATA / "xray-balancer-loopback.json").read_text(encoding="utf-8")
    content, _, warnings = convert_xray_profile(body, {"mixed-port": 17890})
    config = yaml.safe_load(content)
    assert not warnings
    assert config["mixed-port"] == 17890
    assert next(p for p in config["proxies"] if p["name"] == "Xray main")["dialer-proxy"] == "Xray entry"
    assert config["proxy-groups"][0]["type"] == "fallback"
    assert config["proxy-groups"][0]["proxies"] == ["Xray main", "Xray reserve"]
    assert config["rules"] == ["DOMAIN-SUFFIX,lan,DIRECT", "MATCH,Xray auto"]


@pytest.mark.parametrize("filename", ["uri.txt", "uri-base64.txt", "routing.json", "age-envelope.txt", "provider-error.html"])
def test_rejected_full_profile_does_not_register_or_write(tmp_path, monkeypatch, filename):
    from services import mihomo_runtime as runtime

    monkeypatch.setattr(runtime, "PROFILES_DIR", tmp_path / "profiles")
    body = (DATA / filename).read_text(encoding="utf-8")
    with pytest.raises(profiles.ProfileImportError):
        profiles.create(str(tmp_path), "synthetic", {"text": body}, base="")
    assert not list(tmp_path.rglob("*"))
