"""Local config import/export API routes."""

from __future__ import annotations

import json
import time
from typing import Any, Dict

from flask import Blueprint, current_app, jsonify, request

from services.config_exchange_local import build_user_configs_bundle, apply_user_configs_bundle
from services.request_limits import (
    PayloadTooLargeError,
    get_config_exchange_max_bytes,
    read_uploaded_file_bytes_limited,
)


def _api_error(message: str, status: int = 400, *, ok: bool | None = None, **extra: Any):
    """Local copy of app.api_error() to avoid circular imports."""
    payload: Dict[str, Any] = {"error": message}
    if ok is not None:
        payload["ok"] = ok
    if extra:
        payload.update(extra)
    return jsonify(payload), status


def _log_exception(tag: str, exc: Exception, **extra: Any) -> None:
    try:
        if extra:
            current_app.logger.exception("config_exchange.%s | %r", tag, extra)
        else:
            current_app.logger.exception("config_exchange.%s", tag)
    except Exception:
        pass


def _api_exception(
    error: str,
    hint: str,
    *,
    status: int,
    exc: Exception,
    **extra: Any,
):
    _log_exception(error, exc, **extra)
    return _api_error(error, status, ok=False, hint=hint, **extra)


def create_config_exchange_blueprint() -> Blueprint:
    bp = Blueprint("config_exchange", __name__)

    # ---------- Local export/import ----------

    @bp.get("/api/local/export-configs")
    def api_local_export_configs():
        """Export user configs (except 04_outbounds.json) into a single JSON file."""
        bundle = build_user_configs_bundle()
        filename = time.strftime("xkeen-config-%Y%m%d-%H%M%S.json")

        resp = current_app.response_class(
            response=json.dumps(bundle, ensure_ascii=False, indent=2),
            status=200,
            mimetype="application/json",
        )
        resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp

    @bp.post("/api/local/import-configs")
    def api_local_import_configs():
        """Import configs from a local JSON bundle file."""
        max_bytes = get_config_exchange_max_bytes()
        try:
            if request.content_length is not None and int(request.content_length) > max_bytes:
                return _api_error("payload too large", 413, ok=False, max_bytes=max_bytes)
        except Exception:
            pass

        file = request.files.get("file")
        if not file or file.filename == "":
            return _api_error("no file uploaded", 400, ok=False)

        try:
            raw = read_uploaded_file_bytes_limited(file, max_bytes=max_bytes).decode("utf-8", errors="replace")
        except PayloadTooLargeError:
            return _api_error("payload too large", 413, ok=False, max_bytes=max_bytes)
        except Exception as e:  # noqa: BLE001
            return _api_exception(
                "read_failed",
                "Не удалось прочитать загруженный файл конфигурации.",
                status=400,
                exc=e,
                filename=str(getattr(file, "filename", "") or ""),
            )

        try:
            bundle = json.loads(raw)
        except Exception as e:  # noqa: BLE001
            return _api_exception(
                "invalid_json",
                "Файл конфигурации содержит некорректный JSON.",
                status=400,
                exc=e,
                filename=str(getattr(file, "filename", "") or ""),
            )

        if not isinstance(bundle, dict):
            return _api_error("bundle must be a dict", 400, ok=False)

        try:
            apply_user_configs_bundle(bundle)
        except Exception as e:  # noqa: BLE001
            return _api_exception(
                "apply_failed",
                "Не удалось применить импортированный набор конфигураций.",
                status=500,
                exc=e,
            )

        return jsonify({"ok": True}), 200

    return bp
