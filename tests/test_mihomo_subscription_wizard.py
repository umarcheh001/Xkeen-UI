from pathlib import Path

import pytest
import yaml
from flask import Flask

from routes.mihomo import create_mihomo_blueprint
from services import mihomo_profile_subscriptions as profiles, mihomo_runtime as runtime, mihomo_subscriptions as subscriptions


@pytest.fixture
def wizard(tmp_path, monkeypatch):
    config = tmp_path / "config.yaml"
    original = "mixed-port: 7899\ndns: {enable: false}\n"
    config.write_text(original, encoding="utf-8")
    templates = tmp_path / "templates"
    templates.mkdir()
    (tmp_path / "profiles").mkdir()
    monkeypatch.setattr(runtime, "PROFILES_DIR", tmp_path / "profiles")

    def create_profile(name, content):
        with (runtime.PROFILES_DIR / name).open("x", encoding="utf-8") as target:
            target.write(content)

    monkeypatch.setattr(runtime, "create_profile", create_profile)
    validated = []
    monkeypatch.setattr(profiles, "_validate", lambda text: validated.append(yaml.safe_load(text)))
    app = Flask(__name__)
    app.secret_key = "test-session"
    app.register_blueprint(create_mihomo_blueprint(
        MIHOMO_CONFIG_FILE=str(config), MIHOMO_TEMPLATES_DIR=str(templates), MIHOMO_DEFAULT_TEMPLATE="custom.yaml",
        restart_xkeen=None, ui_state_dir=str(tmp_path),
    ))
    client = app.test_client()
    with client.session_transaction() as session:
        session["csrf"] = "wizard-session"

    def post(action, **payload):
        return client.post("/api/mihomo/subscription/wizard/" + action, json=payload)

    return post, app, client, config, templates, validated


def test_node_subscription_uses_one_download_and_saves_an_inactive_profile(wizard, monkeypatch):
    post, app, _, config, _, validated = wizard
    seen = []

    def fetch(url, **kwargs):
        seen.append((url, kwargs["user_agent"]))
        return "proxies: [{name: Test, type: socks5, server: node.example, port: 1080}]", {"user_agent": "Selected/1"}

    url = "https://feed.example/path?token=hidden"
    monkeypatch.setattr(profiles, "fetch_mihomo_profile_source", fetch)
    source = post("read", url=url, user_agent="Selected/1").get_json()["source"]
    assert source["format"] == "mihomo-nodes" and source["user_agent"] == "Selected/1"
    assert url not in str(source)
    foreign = app.test_client().post("/api/mihomo/subscription/wizard/prepare", json={"source_token": source["source_token"]})
    assert foreign.status_code == 409
    prepared = post("prepare", name="home", source_token=source["source_token"], auto_update=True)
    assert prepared.status_code == 200, prepared.get_json()
    raw = prepared.get_json()["candidate"]
    assert post("save", candidate=raw).status_code == 409
    token = post("validate", candidate=raw).get_json()["candidate"]
    assert not list(runtime.PROFILES_DIR.iterdir())
    assert not subscriptions.list_subscriptions(str(config.parent))
    response = post("save", candidate=token)
    assert response.status_code == 200, response.get_json()
    new_config = yaml.safe_load((runtime.PROFILES_DIR / "home.yaml").read_text(encoding="utf-8"))
    provider = next(iter(new_config["proxy-providers"].values()))
    assert provider["type"] == "file"
    assert (config.parent / provider["path"]).is_file()
    assert validated[0]["dns"] == new_config["dns"] == {"enable": False}
    assert config.read_text(encoding="utf-8") == "mixed-port: 7899\ndns: {enable: false}\n"
    assert seen == [(url, "Selected/1")]
    entry, = subscriptions.list_subscriptions(str(config.parent))
    assert entry["enabled"] and entry["source_options"]["user_agent"] == "Selected/1"
    assert entry["universal_profile_path"] == str((runtime.PROFILES_DIR / "home.yaml").resolve())
    assert post("save", candidate=token).status_code == 409


def test_routerless_template_is_saved_to_catalog_only_and_can_be_selected(wizard):
    post, _, client, _, templates, validated = wizard
    text = "find-process-mode: off\nproxy-groups: [{name: Choice, type: select, proxies: [DIRECT]}]\nrules: ['MATCH,Choice']\n"
    source = post("read", text=text).get_json()["source"]
    assert source["catalog_type"] == "template"
    prepared = post("prepare", name="local", source_token=source["source_token"]).get_json()["candidate"]
    token = post("validate", candidate=prepared).get_json()["candidate"]
    assert post("save", candidate=token).get_json()["item"] == "local.yaml"
    items = client.get("/api/mihomo/subscription/catalog").get_json()["items"]
    item = next(item for item in items if item["name"] == "local.yaml")
    assert item["type"] == "template" and item["usable"] and not item["builtin"]
    assert item["source"] == "Вставленный текст" and item["last_success_ts"] is None
    assert (templates / "local.yaml").read_text(encoding="utf-8") == text
    assert not validated and not list(runtime.PROFILES_DIR.iterdir())
    source = post("read", text="proxies: [{name: Test, type: direct}]").get_json()["source"]
    prepared = post("prepare", name="home", template="local.yaml", source_token=source["source_token"])
    assert prepared.status_code == 200, prepared.get_json()
    token = post("validate", candidate=prepared.get_json()["candidate"]).get_json()["candidate"]
    assert post("save", candidate=token).get_json()["profile"] == "home.yaml"
    assert validated[0]["rules"] == ["MATCH,Choice"]
    assert validated[0]["proxy-groups"][0]["use"] == ["proxy-sub"]
    assert validated[0]["find-process-mode"] == "off"


def test_discarding_source_prevents_preparation(wizard):
    post, *_ = wizard
    source = post("read", url="prizrak-box://template/add/placeholder").get_json()["source"]
    assert source["catalog_type"] == "template"
    token = source["source_token"]
    assert post("discard", token=token).status_code == 200
    assert post("prepare", name="discarded", source_token=token).status_code == 409
