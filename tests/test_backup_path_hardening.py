from __future__ import annotations

import json
from pathlib import Path

import pytest
from flask import Flask

from routes import backups
from routes.backups import create_backups_blueprint
from utils.jsonc import strip_json_comments_text


def _write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _build_client(tmp_path: Path, raw_name: str = "05_routing.jsonc"):
    configs_dir = tmp_path / "configs"
    backup_dir = tmp_path / "backups"

    routing_file = configs_dir / "05_routing.json"
    inbounds_file = configs_dir / "03_inbounds.json"
    outbounds_file = configs_dir / "04_outbounds.json"
    routing_raw = tmp_path / "jsonc" / raw_name

    _write_json(routing_file, {"routing": "current"})
    _write_json(inbounds_file, {"inbounds": "current"})
    _write_json(outbounds_file, {"outbounds": "current"})

    def load_json(path: str, default=None):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return default

    def save_json(path: str, payload) -> None:
        _write_json(Path(path), payload)

    def list_backups():
        items = []
        if not backup_dir.is_dir():
            return items
        for entry in backup_dir.iterdir():
            if entry.is_file():
                items.append({"name": entry.name})
        return items

    def detect_backup_target_file(filename: str) -> str:
        name = str(filename or "")
        if name.startswith("03_inbounds"):
            return str(inbounds_file)
        if name.startswith("04_outbounds"):
            return str(outbounds_file)
        return str(routing_file)

    def find_latest_auto_backup_for(config_path: str):
        snapshots = sorted(backup_dir.glob(f"{Path(config_path).name}.auto-backup-*"))
        return (str(snapshots[-1]), snapshots[-1].stat().st_mtime) if snapshots else (None, None)

    restarts = []

    def restart_xkeen(**kwargs):
        restarts.append(kwargs)
        return True

    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test-secret")
    app.register_blueprint(
        create_backups_blueprint(
            BACKUP_DIR=str(backup_dir),
            ROUTING_FILE=str(routing_file),
            ROUTING_FILE_RAW=str(routing_raw),
            INBOUNDS_FILE=str(inbounds_file),
            OUTBOUNDS_FILE=str(outbounds_file),
            load_json=load_json,
            save_json=save_json,
            list_backups=list_backups,
            _detect_backup_target_file=detect_backup_target_file,
            _find_latest_auto_backup_for=find_latest_auto_backup_for,
            strip_json_comments_text=strip_json_comments_text,
            restart_xkeen=restart_xkeen,
        )
    )

    return app.test_client(), {
        "routing_file": routing_file,
        "routing_raw": routing_raw,
        "backup_dir": backup_dir,
        "configs_dir": configs_dir,
        "restarts": restarts,
    }


def test_api_restore_rejects_traversal_filename(tmp_path: Path):
    client, paths = _build_client(tmp_path)
    outside_backup = tmp_path / "escape.json"
    _write_json(outside_backup, {"routing": "pwned"})

    response = client.post("/api/restore", json={"filename": "../escape.json"})

    assert response.status_code == 404
    assert _read_json(paths["routing_file"]) == {"routing": "current"}
    assert _read_json(outside_backup) == {"routing": "pwned"}


def test_api_delete_rejects_traversal_filename(tmp_path: Path):
    client, _paths = _build_client(tmp_path)
    outside_backup = tmp_path / "escape.json"
    _write_json(outside_backup, {"keep": True})

    response = client.post("/api/delete-backup", json={"filename": "../escape.json"})

    assert response.status_code == 404
    assert outside_backup.exists()
    assert _read_json(outside_backup) == {"keep": True}


def test_api_snapshot_delete_rejects_traversal_filename(tmp_path: Path):
    client, _paths = _build_client(tmp_path)
    outside_snapshot = tmp_path / "05_routing.json"
    outside_snapshot.write_text('{"outside":true}', encoding="utf-8")

    response = client.post("/api/xray/snapshots/delete", json={"name": "../05_routing.json"})

    assert response.status_code == 400
    assert outside_snapshot.exists()


def test_api_snapshot_delete_and_delete_all_only_touch_snapshot_files(tmp_path: Path):
    client, paths = _build_client(tmp_path)
    paths["backup_dir"].mkdir(parents=True, exist_ok=True)
    snapshot_a = paths["backup_dir"] / "05_routing.json"
    snapshot_b = paths["backup_dir"] / "07_observatory.json"
    history_backup = paths["backup_dir"] / "05_routing-20260408-223000.json"
    auto_backup = paths["backup_dir"] / "05_routing.json.auto-backup-20260408-223000"

    snapshot_a.write_text('{"routing":"snap-a"}', encoding="utf-8")
    snapshot_b.write_text('{"observatory":"snap-b"}', encoding="utf-8")
    _write_json(history_backup, {"routing": "history"})
    auto_backup.write_text('{"routing":"auto"}', encoding="utf-8")

    delete_one = client.post("/api/xray/snapshots/delete", json={"name": snapshot_a.name})
    assert delete_one.status_code == 200
    assert delete_one.get_json() == {"ok": True, "name": snapshot_a.name}
    assert not snapshot_a.exists()
    assert snapshot_b.exists()
    assert history_backup.exists()
    assert auto_backup.exists()

    delete_all = client.post("/api/xray/snapshots/delete-all", json={"confirm": True})
    assert delete_all.status_code == 200
    assert delete_all.get_json() == {"ok": True, "deleted": 1, "failed": []}
    assert not snapshot_b.exists()
    assert history_backup.exists()
    assert auto_backup.exists()


def test_api_snapshot_delete_all_requires_confirm_flag(tmp_path: Path):
    client, paths = _build_client(tmp_path)
    paths["backup_dir"].mkdir(parents=True, exist_ok=True)
    snapshot = paths["backup_dir"] / "05_routing.json"
    snapshot.write_text('{"routing":"snap"}', encoding="utf-8")

    response = client.post("/api/xray/snapshots/delete-all", json={})

    assert response.status_code == 400
    assert response.get_json() == {"ok": False, "error": "confirm_required"}
    assert snapshot.exists()


def test_legacy_history_backup_restore_and_delete_still_work(tmp_path: Path):
    client, paths = _build_client(tmp_path)
    history_backup = paths["backup_dir"] / "05_routing-20260408-223000.json"
    _write_json(history_backup, {"routing": "restored"})

    restore_response = client.post("/api/restore", json={"filename": history_backup.name})
    delete_response = client.post("/api/delete-backup", json={"filename": history_backup.name})

    assert restore_response.status_code == 200
    assert restore_response.get_json() == {"ok": True, "file": "05_routing.json"}
    assert _read_json(paths["routing_file"]) == {"routing": "restored"}
    assert delete_response.status_code == 200
    assert delete_response.get_json() == {"ok": True}
    assert not history_backup.exists()


@pytest.mark.parametrize("name", ["05_routing.jsonc", "routing-with-comments.jsonc"])
def test_snapshot_restore_jsonc_updates_live_config_and_editor(tmp_path: Path, name: str):
    from flask import Blueprint
    from routes.routing.config import register_config_routes

    client, paths = _build_client(tmp_path, raw_name=name)
    text = '// Восстановленный комментарий\n{"routing":{"rules":[]}}\n'
    snapshot = paths["backup_dir"] / name
    snapshot.parent.mkdir()
    snapshot.write_bytes(text.encode("utf-8"))
    raw = paths["routing_raw"]
    raw.parent.mkdir()
    raw.write_text('// Текущий комментарий\n{"routing":"current"}', encoding="utf-8")

    routing = Blueprint("routing_test", __name__)
    register_config_routes(
        routing,
        routing_file=str(paths["routing_file"]),
        routing_file_raw=str(raw),
        xray_configs_dir=str(paths["configs_dir"]),
        xray_configs_dir_real=str(paths["configs_dir"].resolve()),
        backup_dir="",
        backup_dir_real="",
        load_json=lambda path, default=None: _read_json(Path(path)),
        strip_json_comments_text=strip_json_comments_text,
        restart_xkeen=lambda **kwargs: False,
    )
    client.application.register_blueprint(routing)

    response = client.post("/api/xray/snapshots/restore", json={"name": name, "restart": False})

    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "file": "05_routing.json", "restarted": False}
    assert _read_json(paths["routing_file"]) == {"routing": {"rules": []}}
    assert raw.read_bytes() == snapshot.read_bytes()
    assert raw.stat().st_mtime_ns >= paths["routing_file"].stat().st_mtime_ns
    assert not (paths["configs_dir"] / name).exists()
    assert paths["restarts"] == []
    editor_response = client.get("/api/routing?file=05_routing.json")
    assert editor_response.headers["X-XKeen-JSONC-Using"] == "1"
    assert editor_response.get_data(as_text=True) == text


def test_snapshot_restore_json_preserves_bytes_and_can_restart(tmp_path: Path):
    client, paths = _build_client(tmp_path)
    name = "05_routing.json"
    snapshot = paths["backup_dir"] / name
    snapshot.parent.mkdir()
    snapshot.write_bytes(b'{"routing": { "rules": [] }}\n')

    response = client.post("/api/xray/snapshots/restore", json={"name": name})

    assert response.get_json() == {"ok": True, "file": name, "restarted": True}
    assert paths["routing_file"].read_bytes() == snapshot.read_bytes()
    assert paths["restarts"] == [{"source": "snapshot-restore"}]


def test_snapshot_restore_invalid_jsonc_leaves_current_config(tmp_path: Path):
    client, paths = _build_client(tmp_path)
    snapshot = paths["backup_dir"] / paths["routing_raw"].name
    snapshot.parent.mkdir()
    snapshot.write_text('// incomplete\n{"routing":', encoding="utf-8")

    response = client.post("/api/xray/snapshots/restore", json={"name": snapshot.name})

    assert response.status_code == 400
    assert _read_json(paths["routing_file"]) == {"routing": "current"}
    assert not paths["routing_raw"].exists()
    assert paths["restarts"] == []


def test_snapshot_restore_rolls_back_clean_write_when_sidecar_write_fails(tmp_path: Path, monkeypatch):
    client, paths = _build_client(tmp_path)
    raw = paths["routing_raw"]
    raw.parent.mkdir()
    old_text = b'// Current comment\n{"routing":"current"}\n'
    raw.write_bytes(old_text)
    snapshot = paths["backup_dir"] / raw.name
    snapshot.parent.mkdir()
    snapshot.write_bytes(b'{"routing":{"rules":[]}}\n')
    write = backups.atomic_write_bytes

    def fail_sidecar(path, data):
        return False if Path(path) == raw else write(path, data)

    monkeypatch.setattr(backups, "atomic_write_bytes", fail_sidecar)
    previous_mtime = paths["routing_file"].stat().st_mtime_ns
    response = client.post("/api/xray/snapshots/restore", json={"name": snapshot.name})

    assert response.status_code == 500
    assert _read_json(paths["routing_file"]) == {"routing": "current"}
    assert paths["routing_file"].stat().st_mtime_ns == previous_mtime
    assert raw.read_bytes() == old_text
    assert paths["restarts"] == []


@pytest.mark.parametrize("endpoint,body", [
    ("/api/restore", {"filename": "05_routing-20260408-223000.json"}),
    ("/api/restore-auto", {"target": "routing", "file": "05_routing.json"}),
    ("/api/restore-auto-fragment", {"file": "05_routing.json"}),
])
def test_backup_restore_rejects_wrapper_without_valid_config(tmp_path: Path, endpoint, body):
    client, paths = _build_client(tmp_path)
    filename = body.get("filename", "05_routing.json.auto-backup-20260408-223000")
    backup = paths["backup_dir"] / filename
    _write_json(backup, {"__xkeen_raw_jsonc__": "// no config"})

    response = client.post(endpoint, json=body)

    assert response.status_code == 400
    assert _read_json(paths["routing_file"]) == {"routing": "current"}
    assert not paths["routing_raw"].exists()

    saved = {"routing": {"rules": []}}
    _write_json(backup, {"__xkeen_raw_jsonc__": "// no config", "__xkeen_data__": saved})

    assert client.post(endpoint, json=body).status_code == 200
    assert _read_json(paths["routing_file"]) == saved
    assert not paths["routing_raw"].exists()
