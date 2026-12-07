"""Opt-in offline characterization of existing subscription parsers, not a new parser."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/subscription-baseline"
sys.path.insert(0, str(ROOT / "xkeen-ui"))


def observe(case):
    from services import mihomo_profile_subscriptions as profiles
    from services.mihomo_xray_json import convert_subscription_source_text
    from services.xray_subscriptions import parse_subscription_links
    import yaml

    body = (FIXTURES / case["file"]).read_text(encoding="utf-8")
    try:
        content, meta = profiles._prepare(
            {"format": "auto", "allow_approximate": case.get("allow_approximate", False)},
            base='mixed-port: 17890\nfind-process-mode: "off"\n', pasted=body,
        )
        config = yaml.safe_load(content)
        profile = {
            "format": meta["format"], "warnings": len(meta["warnings"]),
            "unchanged": content == body, "rules": config.get("rules", []),
        }
    except ValueError as exc:
        profile = {"error": type(exc).__name__, "code": getattr(exc, "code", "")}
    try:
        proxies, skipped, parser = convert_subscription_source_text(body)
        nodes = {"parser": parser, "count": len(proxies), "skipped": [item["reason"] for item in skipped]}
    except ValueError as exc:
        nodes = {"error": str(exc)}
    return {"profile": profile, "nodes": nodes, "share_links": len(parse_subscription_links(body))}


def expected_after_stage1(case):
    expected = case["expected"]
    profile = expected["profile"]
    if profile.get("error") != "ProfileImportError":
        return expected
    codes = {"age-envelope": "source_age", "provider-error": "source_html", "routing": "source_routing"}
    return {**expected, "profile": {"error": "SourceError", "code": codes.get(case["id"], profile["code"])}}


def collect():
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    cases = []
    for case in manifest["cases"]:
        actual = observe(case)
        cases.append({"id": case["id"], "file": case["file"], "actual": actual, "matches_expected": actual == expected_after_stage1(case)})
    files = [
        "xkeen-ui/services/mihomo_profile_subscriptions.py",
        "xkeen-ui/services/mihomo_xray_profile.py", "xkeen-ui/services/mihomo_xray_json.py",
        "xkeen-ui/services/mihomo_node_import.py", "xkeen-ui/services/mihomo_hwid_sub.py",
        "xkeen-ui/services/mihomo_subscriptions.py", "xkeen-ui/services/xray_subscriptions.py",
        "xkeen-ui/services/mihomo_subscription_providers.py", "xkeen-ui/services/mihomo_runtime.py",
        "xkeen-ui/services/mihomo_dns.py", "xkeen-ui/services/subscription_request_profile.py",
        "xkeen-ui/services/url_policy.py", "xkeen-ui/routes/mihomo.py",
        "xkeen-ui/routes/xray_subscriptions.py",
        "xkeen-ui/static/js/features/mihomo_import.js", "xkeen-ui/static/js/features/mihomo_panel.js",
        "xkeen-ui/static/js/features/mihomo_hwid_sub.js",
        "xkeen-ui/templates/panel/slots/mihomo_profile_wizard.html",
        "xkeen-ui/opt/etc/mihomo/templates/custom.yaml",
    ]
    return {
        "schema_version": 1,
        "base_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "scope": "offline parsers; no source fetching, registration, config writes or core reload",
        "sources": [{"path": name, "sha256": hashlib.sha256((ROOT / name).read_bytes()).hexdigest()} for name in files],
        "fixtures": [{"path": name, "sha256": hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest()} for name in sorted({c["file"] for c in manifest["cases"]})],
        "cases": cases,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = collect()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not all(case["matches_expected"] for case in report["cases"]):
        raise SystemExit("Characterization differs from fixture expectations; inspect report before updating baseline")
    print(f"{len(report['cases'])} baseline cases match; report: {args.output}")
