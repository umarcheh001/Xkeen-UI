"""API routes for Xray subscription-managed outbounds."""

from __future__ import annotations

import os
import secrets
import time
from io import BytesIO
from contextlib import nullcontext
from typing import Any, Callable

from flask import Blueprint, jsonify, request, send_file, session
from services import subscription_pause
from services.latency_jobs import create_latency_job, get_latency_job
from services.subscription_cron import next_cron, router_timezone
from services.subscription_request_profile import (
    detected_xray_request_profile,
    validate_request_profile,
)
from services.xray_config_files import ROUTING_FILE
from services.xray_subscriptions import (
    RouteMappingRequired,
    SubscriptionConfigRejected,
    SubscriptionPlaceholderError,
    _compile_regex_filter,
    _subscription_filter_reasons,
    apply_schedule_alignment,
    delete_subscription,
    get_subscription_routing_meta,
    list_subscription_routing_balancers,
    list_subscriptions,
    plan_schedule_alignment,
    preview_subscription,
    probe_subscription_node_latency,
    probe_subscription_node_tcp_latency,
    probe_subscription_nodes_latency,
    probe_subscription_nodes_tcp_latency,
    refresh_due_subscriptions,
    refresh_subscription,
    upsert_subscription,
)

from routes.common.errors import error_response, exception_response


def create_xray_subscriptions_blueprint(
    *,
    ui_state_dir: str,
    xray_configs_dir: str,
    restart_xkeen: Callable[..., Any],
    snapshot_xray_config_before_overwrite: Callable[[str], None],
) -> Blueprint:
    bp = Blueprint("xray_subscriptions", __name__)

    def _bool_arg(name: str, default: bool) -> bool:
        raw = request.args.get(name)
        if raw is None:
            return bool(default)
        try:
            return str(raw or "").strip().lower() in {"1", "true", "yes", "on", "y"}
        except Exception:
            return bool(default)

    def _bool_payload(payload: dict[str, Any], name: str, default: bool = False) -> bool:
        raw = payload.get(name)
        if raw is None:
            raw = payload.get(name.replace("_", "-"))
        if raw is None:
            raw = request.args.get(name)
        if raw is None:
            return bool(default)
        try:
            return str(raw or "").strip().lower() in {"1", "true", "yes", "on", "y"}
        except Exception:
            return bool(default)

    def _probe_mode(payload: dict[str, Any]) -> str:
        value = str(payload.get("mode") or request.args.get("mode") or "proxy").strip().lower()
        if value not in {"proxy", "tcp"}:
            raise ValueError("mode must be proxy or tcp")
        return value

    @bp.get("/api/xray/latency-jobs/<string:job_id>")
    def api_xray_latency_job_status(job_id: str):
        job = get_latency_job(job_id)
        if job is None:
            return error_response("latency job not found", 404, ok=False)
        return jsonify(job.to_dict()), 200

    @bp.get("/api/xray/subscriptions")
    def api_list_xray_subscriptions():
        try:
            wait_for_switch = request.headers.get("X-Subscriptions-Wait-Switch") == "1"
            with subscription_pause._LOCK if wait_for_switch else nullcontext():
                subscriptions = list_subscriptions(ui_state_dir)
                switch_notice = subscription_pause.last_notice(ui_state_dir)
            subscriptions = [
                {**sub, "next_update_local": time.strftime("%Y-%m-%d %H:%M", time.localtime(float(sub["next_update_ts"])))}
                if sub.get("schedule_mode") == "cron" and sub.get("next_update_ts") else sub
                for sub in subscriptions
            ]
            # Opt-in projection keeps API compatibility while avoiding full generated
            # outbound configs in the browser on every list reload.
            if _bool_arg("compact", False) or request.headers.get("X-Subscriptions-Compact") == "1":
                subscriptions = [
                    {key: value for key, value in sub.items() if key != "last_generated_outbounds"}
                    for sub in subscriptions
                ]
            paused_since = [item.get("paused_ts") for item in subscriptions if item.get("paused")]
            return (
                jsonify(
                    {
                        "ok": True,
                        "subscriptions": subscriptions,
                        "router_timezone": router_timezone(),
                        # One switch for all of them; the date is when it was thrown.
                        "paused": bool(paused_since),
                        "paused_ts": min((ts for ts in paused_since if ts), default=None),
                        # Для окна, которое потеряло ответ на перезапуске ядра.
                        "switch_notice": switch_notice,
                        "routing_balancers": list_subscription_routing_balancers(xray_configs_dir),
                        "routing_meta": get_subscription_routing_meta(xray_configs_dir),
                    }
                ),
                200,
            )
        except Exception as exc:
            return exception_response(
                "Не удалось прочитать список подписок Xray.",
                500,
                ok=False,
                code="subscription_list_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.list_failed",
            )

    @bp.post("/api/xray/subscriptions/validate-filters")
    def api_validate_subscription_filters():
        payload = request.get_json(silent=True) or {}
        try:
            patterns = {
                key: _compile_regex_filter(payload.get(key), label)
                for key, label in (("name_filter", "фильтра имени"), ("type_filter", "фильтра типа"), ("transport_filter", "фильтра транспорта"))
            }
            nodes = payload.get("nodes", [])
            if not isinstance(nodes, list) or len(nodes) > 10000:
                raise ValueError("Укажите не более 10000 узлов для предпросмотра.")
            reasons = {}
            for node in nodes:
                if not isinstance(node, dict):
                    raise ValueError("Некорректный узел.")
                key = str(node.get("key") or "")
                reasons[key] = _subscription_filter_reasons(
                    key=key, node_name=str(node.get("name") or ""),
                    protocol=str(node.get("protocol") or ""), transport=str(node.get("transport") or ""),
                    name_filter=patterns["name_filter"], type_filter=patterns["type_filter"],
                    transport_filter=patterns["transport_filter"],
                )
            return jsonify({"ok": True, "reasons": reasons})
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)

    @bp.route("/api/xray/subscriptions/hot-apply", methods=["GET", "POST"])
    def api_xray_subscription_hot_apply():
        from services import xray_handler_setup

        if request.method == "GET":
            return jsonify({"ok": True, **xray_handler_setup.status(xray_configs_dir)})
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or type(payload.get("enabled")) is not bool:
            return error_response("Укажите enabled: true или false.", 400, ok=False)
        try:
            result = xray_handler_setup.configure(
                xray_configs_dir, ui_state_dir, payload["enabled"], restart_xkeen,
                snapshot=snapshot_xray_config_before_overwrite,
            )
            return jsonify({"ok": True, **result})
        except ValueError as exc:
            return error_response(str(exc), 409, ok=False)
        except Exception as exc:
            return exception_response("Не удалось настроить обновление без перезапуска.", 500, ok=False, exc=exc,
                                      log_tag="xray_subscriptions.hot_apply_failed")

    @bp.post("/api/xray/subscriptions/schedule-preview")
    def api_subscription_schedule_preview():
        payload = request.get_json(silent=True) or {}
        try:
            stamp = next_cron(str(payload.get("cron_expression") or ""), time.time())
            return jsonify({"ok": True, "next_update_ts": stamp, "next_update_local": time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)), "router_timezone": router_timezone()})
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)

    @bp.post("/api/xray/subscriptions")
    def api_upsert_xray_subscription():
        payload = request.get_json(silent=True) or {}
        try:
            if "request_profile" in payload:
                payload["request_profile"] = validate_request_profile(payload.get("request_profile"))
            sub = upsert_subscription(ui_state_dir, payload)
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)
        except Exception as exc:
            return exception_response(
                "Не удалось сохранить подписку Xray.",
                500,
                ok=False,
                code="subscription_save_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.save_failed",
            )
        return jsonify({"ok": True, "subscription": sub}), 200

    @bp.post("/api/xray/subscriptions/preview")
    def api_preview_xray_subscription():
        payload = request.get_json(silent=True) or {}
        try:
            if "request_profile" in payload:
                payload["request_profile"] = validate_request_profile(payload.get("request_profile"))
            payload.pop("_native_owner", None)
            if payload.pop("include_native", False) is True:
                if "xray_native_owner" not in session:
                    session["xray_native_owner"] = secrets.token_urlsafe(24)
                payload["_native_owner"] = session["xray_native_owner"]
            result = preview_subscription(payload)
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)
        except SubscriptionPlaceholderError as exc:
            return error_response(
                str(exc),
                422,
                ok=False,
                code="subscription_placeholder",
                hint="Проверьте данные устройства/HWID и повторите импорт исходной ссылки.",
            )
        except Exception as exc:
            return exception_response(
                "Не удалось получить предпросмотр подписки Xray.",
                500,
                ok=False,
                code="subscription_preview_failed",
                hint="Проверьте URL подписки и фильтры.",
                exc=exc,
                log_tag="xray_subscriptions.preview_failed",
            )
        return jsonify(result), 200

    @bp.post("/api/xray/subscriptions/native-profile")
    def api_export_xray_subscription_profile():
        from services.subscription_source import SourceError
        from services.xray_native_subscription import export

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return error_response("Выберите профиль Xray.", 400, ok=False)
        try:
            body = export(session.get("xray_native_owner"), data.get("token"), data.get("index"))
        except SourceError as exc:
            return error_response(str(exc), exc.status, ok=False, code=exc.code)
        response = send_file(BytesIO(body), mimetype="application/json", as_attachment=True,
                             download_name=f"xray-profile-{data['index'] + 1}.json")
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.get("/api/xray/subscriptions/request-profile")
    def api_xray_subscription_request_profile():
        try:
            return jsonify({"ok": True, "profile": detected_xray_request_profile()}), 200
        except Exception as exc:
            return exception_response(
                "Не удалось определить профиль устройства.",
                500,
                ok=False,
                code="subscription_request_profile_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.request_profile_failed",
            )

    @bp.delete("/api/xray/subscriptions/<string:sub_id>")
    def api_delete_xray_subscription(sub_id: str):
        restart = _bool_arg("restart", True)
        remove_file = _bool_arg("remove_file", True)
        payload = request.get_json(silent=True)
        payload = payload if isinstance(payload, dict) else {}
        try:
            result = delete_subscription(
                ui_state_dir,
                sub_id,
                xray_configs_dir=xray_configs_dir,
                snapshot=snapshot_xray_config_before_overwrite,
                remove_file=remove_file,
                restart_xkeen=restart_xkeen if restart else None,
                **({"route_mappings": payload["route_mappings"]} if "route_mappings" in payload else {}),
            )
        except KeyError:
            return error_response("subscription not found", 404, ok=False)
        except RouteMappingRequired as exc:
            return jsonify({"ok": False, "error": str(exc), "code": "route_mapping_choice_required",
                            "route_mappings": exc.groups}), 409
        except SubscriptionConfigRejected as exc:
            return error_response(str(exc), 409, ok=False, code="xray_config_rejected")
        except Exception as exc:
            return exception_response(
                "Не удалось удалить подписку Xray.",
                500,
                ok=False,
                code="subscription_delete_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.delete_failed",
            )
        return jsonify({"ok": True, **result}), 200

    @bp.post("/api/xray/subscriptions/<string:sub_id>/refresh")
    def api_refresh_xray_subscription(sub_id: str):
        restart = _bool_arg("restart", True)
        payload = request.get_json(silent=True) or {}
        try:
            result = refresh_subscription(
                ui_state_dir,
                sub_id,
                xray_configs_dir=xray_configs_dir,
                snapshot=snapshot_xray_config_before_overwrite,
                restart_xkeen=restart_xkeen,
                restart=restart,
                **({"route_mappings": payload["route_mappings"]} if "route_mappings" in payload else {}),
                **({"offer_route_mappings": True} if _bool_arg("offer_route_mappings", False) else {}),
            )
        except KeyError:
            return error_response("subscription not found", 404, ok=False)
        except Exception as exc:
            return exception_response(
                "Не удалось обновить подписку Xray.",
                500,
                ok=False,
                code="subscription_refresh_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.refresh_failed",
            )
        status = 200 if result.get("ok") else (409 if result.get("code") == "route_mapping_choice_required" else 400)
        return jsonify(result), status

    @bp.post("/api/xray/subscriptions/<string:sub_id>/nodes/ping")
    def api_probe_xray_subscription_node(sub_id: str):
        payload = request.get_json(silent=True) or {}
        node_key = str(
            payload.get("node_key")
            or payload.get("nodeKey")
            or payload.get("key")
            or ""
        ).strip()
        timeout_raw = payload.get("timeout_s", payload.get("timeoutSec", payload.get("timeout")))
        try:
            mode = _probe_mode(payload)
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)
        try:
            timeout_s = float(timeout_raw) if timeout_raw is not None and str(timeout_raw).strip() != "" else (3.0 if mode == "tcp" else 8.0)
        except Exception:
            timeout_s = 3.0 if mode == "tcp" else 8.0
        try:
            if mode == "tcp":
                result = probe_subscription_node_tcp_latency(
                    ui_state_dir,
                    sub_id,
                    node_key,
                    timeout_s=timeout_s,
                )
            else:
                result = probe_subscription_node_latency(
                    ui_state_dir,
                    sub_id,
                    node_key,
                    xray_configs_dir=xray_configs_dir,
                    timeout_s=timeout_s,
                )
        except KeyError as exc:
            msg = str(exc)
            if "subscription" in msg:
                return error_response("subscription not found", 404, ok=False)
            return error_response("node not found", 404, ok=False)
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)
        except Exception as exc:
            return exception_response(
                "Не удалось проверить задержку узла подписки.",
                500,
                ok=False,
                code="subscription_node_ping_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.node_ping_failed",
            )
        # A completed connectivity probe is a successful API operation even when
        # the target itself is unreachable. Validation and lookup failures are
        # still handled above as 4xx responses.
        return jsonify(result), 200

    @bp.post("/api/xray/subscriptions/<string:sub_id>/nodes/ping-bulk")
    def api_probe_xray_subscription_nodes(sub_id: str):
        payload = request.get_json(silent=True) or {}
        node_keys = payload.get("node_keys", payload.get("nodeKeys", payload.get("keys")))
        timeout_raw = payload.get("timeout_s", payload.get("timeoutSec", payload.get("timeout")))
        try:
            mode = _probe_mode(payload)
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)
        try:
            timeout_s = float(timeout_raw) if timeout_raw is not None and str(timeout_raw).strip() != "" else (3.0 if mode == "tcp" else 8.0)
        except Exception:
            timeout_s = 3.0 if mode == "tcp" else 8.0
        def _run_probe():
            if mode == "tcp":
                return probe_subscription_nodes_tcp_latency(
                    ui_state_dir,
                    sub_id,
                    node_keys,
                    timeout_s=timeout_s,
                )
            return probe_subscription_nodes_latency(
                ui_state_dir,
                sub_id,
                node_keys,
                xray_configs_dir=xray_configs_dir,
                timeout_s=timeout_s,
            )

        if _bool_payload(payload, "async", False) or _bool_payload(payload, "background", False):
            job = create_latency_job(_run_probe)
            return jsonify({"ok": True, "async": True, "job_id": job.id, "status": job.status}), 202
        try:
            result = _run_probe()
        except KeyError:
            return error_response("subscription not found", 404, ok=False)
        except ValueError as exc:
            return error_response(str(exc), 400, ok=False)
        except Exception as exc:
            return exception_response(
                "Не удалось проверить задержку узлов подписки.",
                500,
                ok=False,
                code="subscription_nodes_ping_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.nodes_ping_failed",
            )
        return jsonify(result), 200

    @bp.post("/api/xray/subscriptions/refresh-due")
    def api_refresh_due_xray_subscriptions():
        restart = _bool_arg("restart", True)
        try:
            results = refresh_due_subscriptions(
                ui_state_dir,
                xray_configs_dir=xray_configs_dir,
                snapshot=snapshot_xray_config_before_overwrite,
                restart_xkeen=restart_xkeen,
                restart=restart,
                include_new=True,
                **({"offer_route_mappings": True} if _bool_arg("offer_route_mappings", False) else {}),
            )
        except Exception as exc:
            return exception_response(
                "Не удалось обновить подписки Xray.",
                500,
                ok=False,
                code="subscription_refresh_due_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.refresh_due_failed",
            )
        ok_count = sum(1 for item in results if item.get("ok"))
        return jsonify({"ok": True, "updated": len(results), "ok_count": ok_count, "results": results}), 200

    @bp.post("/api/xray/subscriptions/align-schedule")
    def api_align_xray_subscriptions_schedule():
        dry = _bool_arg("dry", False)
        try:
            plan = plan_schedule_alignment(ui_state_dir) if dry else apply_schedule_alignment(ui_state_dir)
        except Exception as exc:
            return exception_response(
                "Не удалось выровнять расписание подписок Xray.",
                500,
                ok=False,
                code="subscription_align_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.align_failed",
            )
        return jsonify({"ok": True, "dry": dry, **plan}), 200

    def _pause_paths() -> dict[str, str]:
        return {
            "ui_state_dir": ui_state_dir,
            "xray_configs_dir": xray_configs_dir,
            "routing_file": os.path.join(xray_configs_dir, os.path.basename(ROUTING_FILE)),
        }

    @bp.get("/api/xray/subscriptions/pause-plan")
    def api_xray_subscriptions_pause_plan():
        try:
            return jsonify(subscription_pause.plan(**_pause_paths())), 200
        except Exception as exc:
            return exception_response(
                "Не удалось проверить, что изменит пауза подписок.",
                500,
                ok=False,
                code="subscription_pause_plan_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag="xray_subscriptions.pause_plan_failed",
            )

    def _switch_subscriptions(action: str):
        payload = request.get_json(silent=True) or {}
        run = {
            "pause": subscription_pause.pause_all,
            "resume": subscription_pause.resume_all,
            "delete_all": subscription_pause.delete_all,
        }[action]
        failure = {
            "pause": "Не удалось приостановить подписки Xray.",
            "resume": "Не удалось возобновить подписки Xray.",
            "delete_all": "Не удалось удалить подписки Xray.",
        }[action]
        try:
            result = run(
                **_pause_paths(),
                snapshot=snapshot_xray_config_before_overwrite,
                restart_xkeen=restart_xkeen,
                dns_target=payload.get("dns_target") or "",
                **({"route_mappings": payload["route_mappings"]} if action == "resume" and "route_mappings" in payload else {}),
            )
        except subscription_pause.PauseError as exc:
            # Nothing is left half-done: the switch undoes itself before raising.
            return jsonify({"ok": False, "error": str(exc), "code": exc.code, **exc.details}), 409
        except Exception as exc:
            return exception_response(
                failure,
                500,
                ok=False,
                code=f"subscription_{action}_failed",
                hint="Подробности смотрите в server logs.",
                exc=exc,
                log_tag=f"xray_subscriptions.{action}_failed",
            )
        return jsonify(result), 200

    @bp.post("/api/xray/subscriptions/pause")
    def api_pause_xray_subscriptions():
        return _switch_subscriptions("pause")

    @bp.post("/api/xray/subscriptions/resume")
    def api_resume_xray_subscriptions():
        return _switch_subscriptions("resume")

    @bp.post("/api/xray/subscriptions/delete-all")
    def api_delete_all_xray_subscriptions():
        return _switch_subscriptions("delete_all")

    return bp
