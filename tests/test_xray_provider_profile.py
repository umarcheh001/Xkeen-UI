import json
from pathlib import Path

import pytest

from routes.routing.config import _validate_routing_outbound_refs
from services import xray_provider_profile as provider
from services.subscription_source import SourceError


def test_provider_profile_checks_edits_and_preserves_router_sections(tmp_path, monkeypatch):
    configs = tmp_path / "configs"
    configs.mkdir()
    outbounds = configs / "04_outbounds.json"
    routing = configs / "05_routing.json"
    local = configs / "03_inbounds.json"
    raw = tmp_path / "draft" / "05_routing.jsonc"
    old_outbounds = {"outbounds": [{"protocol": "freedom", "tag": "old"}]}
    outbounds.write_text(json.dumps(old_outbounds), encoding="utf-8")
    routing.write_text('{"routing":{"rules":[]}}', encoding="utf-8")
    local_text = '{"inbounds":[{"tag":"router"}],"api":{"tag":"local"}}'
    local.write_text(local_text, encoding="utf-8")
    profile = {
        "inbounds": [{"tag": "provider"}], "api": {"tag": "provider"},
        "outbounds": [{"protocol": "freedom", "tag": "new"}],
        "routing": {"rules": [{"type": "field", "network": "tcp", "outboundTag": "new"}]},
        "dns": {"servers": ["1.1.1.1"]},
    }
    text = "// Draft\n" + json.dumps(profile)
    checked = []
    snapshots = []
    restarts = []

    def check(stage):
        stage = Path(stage)
        if stage != configs:
            assert (stage / local.name).read_text(encoding="utf-8") == local_text
            assert json.loads((stage / outbounds.name).read_text(encoding="utf-8")) == {"outbounds": profile["outbounds"]}
        checked.append(stage)
        return {"ok": True}

    def restart(*, source):
        restarts.append(source)
        return len(restarts) > 1

    monkeypatch.setattr(provider.xray_transactions, "check_confdir", check)
    monkeypatch.setattr(provider.xray_subscriptions, "_xkeen_runtime_stopped", lambda: True)
    monkeypatch.setattr(provider.xray_subscriptions.xray_transactions, "xray_binary", lambda: "")
    monkeypatch.setattr(provider, "detect_xkeen_runtime_core", lambda: "xray")
    monkeypatch.setattr(provider, "jsonc_path_for", lambda path: str(raw.parent / (Path(path).stem + ".jsonc")))
    options = dict(configs_dir=str(configs), ui_state_dir=str(tmp_path), routing_file=str(routing),
                   routing_raw=str(raw), outbounds_file=str(outbounds), restart=restart,
                   check_refs=_validate_routing_outbound_refs, snapshot_file=snapshots.append)
    review = provider.change_profile(text, **options)
    assert review["sections"] == ["dns", "outbounds", "routing"]
    assert review["local_sections"] == ["api", "inbounds"]
    assert not snapshots and not restarts and not raw.exists()
    assert json.loads(outbounds.read_text(encoding="utf-8")) == old_outbounds

    with pytest.raises(SourceError, match="изменилась"):
        provider.change_profile(text + "\n", revision=review["revision"], **options)

    with pytest.raises(SourceError, match="восстановлена"):
        provider.change_profile(text, revision=review["revision"], **options)
    assert json.loads(outbounds.read_text(encoding="utf-8")) == old_outbounds
    assert not raw.exists() and not (configs / "02_dns.json").exists()

    result = provider.change_profile(text, revision=review["revision"], **options)
    assert result["applied"]
    assert local.read_text(encoding="utf-8") == local_text
    assert json.loads(raw.read_text(encoding="utf-8")) == {"routing": profile["routing"]}
    assert json.loads((configs / "02_dns.json").read_text(encoding="utf-8")) == {"dns": profile["dns"]}
    assert len(checked) >= 3
