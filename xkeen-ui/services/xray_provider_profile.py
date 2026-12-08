"""Check and install the provider-owned sections of a client Xray profile."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

from services import dns_over_vless, xray_subscriptions, xray_transactions
from services.io.atomic import _atomic_write_json
from services.subscription_source import SourceError, load_subscription_json
from services.xkeen import detect_xkeen_runtime_core
from services.xray_config_files import jsonc_path_for
from utils.jsonc import strip_json_comments_text


def _error(message, *, code="xray_provider_profile_invalid", hint="", status=422):
    return SourceError(code, message, hint=hint, status=status)


def _read_profile(text):
    try:
        profile = load_subscription_json(strip_json_comments_text(text))
        json.dumps(profile, allow_nan=False)
    except ValueError as exc:
        raise _error("Исправьте синтаксис JSON/JSONC.") from exc
    outbounds = profile.get("outbounds") if isinstance(profile, dict) else None
    if not isinstance(outbounds, list) or not outbounds or not all(
        isinstance(item, dict) and isinstance(item.get("protocol"), str) for item in outbounds
    ):
        raise _error("В профиле Xray нужен непустой массив outbounds с протоколом у каждого выхода.")
    tags = [item["tag"] for item in outbounds if isinstance(item.get("tag"), str) and item["tag"]]
    if len(tags) != len(set(tags)):
        raise _error("В профиле есть повторяющиеся теги выходов. Исправьте outbounds перед применением.")
    return profile


def _plan(profile, files, defaults):
    documents = {}
    for name, raw in files.items():
        if Path(name).suffix.lower() not in {".json", ".jsonc"}:
            continue
        try:
            value = json.loads(strip_json_comments_text(raw.decode("utf-8-sig")))
        except (ValueError, UnicodeError) as exc:
            raise _error(f"Исправьте JSON в локальном файле {name}.") from exc
        if isinstance(value, dict):
            documents[name] = value

    replacements = {}
    for key in defaults:
        if key not in profile:
            continue
        owners = [name for name, value in documents.items() if key in value]
        default = defaults[key]
        if len(owners) > 1 and (key != "outbounds" or default not in owners):
            raise _error(f"Секция {key} задана в нескольких файлах Xray.",
                         hint="Оставьте один основной фрагмент этой секции и снова проверьте профиль.")
        target = default if default in owners or not owners else owners[0]
        replacements.setdefault(target, dict(documents.get(target, {})))[key] = profile[key]
        if key == "outbounds":
            other_tags = {
                item.get("tag") for name in owners if name != target and isinstance(documents[name]["outbounds"], list)
                for item in documents[name]["outbounds"] if isinstance(item, dict) and isinstance(item.get("tag"), str)
            }
            if any(isinstance(item.get("tag"), str) and item["tag"] in other_tags for item in profile[key]):
                raise _error("Выходы профиля конфликтуют по тегам с другими фрагментами Xray.",
                             hint="Измените конфликтующие теги и ссылки на них в JSON профиля.")
    return replacements


def change_profile(text, *, configs_dir, ui_state_dir, routing_file, routing_raw, outbounds_file,
                   restart, check_refs, snapshot_file, revision=None):
    profile = _read_profile(text)
    defaults = {
        "outbounds": Path(outbounds_file).name,
        "routing": Path(routing_file).name,
        "dns": "02_dns.json",
        "observatory": "07_observatory.json",
        "burstObservatory": "07_observatory.json",
        "reverse": "08_reverse.json",
        "fakedns": "02_dns.json",
    }
    with dns_over_vless.config_update_lock(), xray_subscriptions._CONFIG_LOCK:
        if dns_over_vless._load_state(ui_state_dir).get("enabled"):
            raise _error("Активен управляемый DNS-over-VLESS.",
                         hint="Временно отключите его перед заменой маршрутизации и выходов Xray.")
        if detect_xkeen_runtime_core() == "mihomo":
            raise _error("Сейчас запущен Mihomo. Переключите ядро на Xray перед применением профиля.")
        guard = xray_transactions.MemoryGuard(dirs=[configs_dir])
        files = guard.directory_files(configs_dir)
        replacements = _plan(profile, files, defaults)
        sidecars = {
            name: routing_raw if name == Path(routing_file).name else jsonc_path_for(str(Path(configs_dir) / name))
            for name in replacements
        }
        digest = hashlib.sha256(text.encode("utf-8"))
        for name, raw in sorted(files.items()):
            digest.update(name.encode("utf-8") + b"\0" + hashlib.sha256(raw).digest())
        current_revision = digest.hexdigest()
        if revision is not None and revision != current_revision:
            raise _error("Конфигурация изменилась после проверки. Проверьте профиль ещё раз.", status=409)
        with tempfile.TemporaryDirectory(prefix="xkeen-provider-profile-") as stage:
            xray_transactions.stage_confdir(configs_dir, replacements, stage)
            refs = check_refs(stage)
            if refs:
                raise _error("В профиле есть ссылки на отсутствующие выходы Xray.",
                             hint=" ".join(filter(None, [refs.get("summary"), refs.get("hint")])))
            validation = xray_transactions.check_confdir(stage)
        if validation.get("ok") is not True:
            message = "Ядро Xray отклонило профиль." if validation.get("ok") is False else "Не удалось проверить профиль ядром Xray."
            details = validation.get("details") or validation.get("reason") or ""
            if ".dat" in details.lower():
                message = "Не найдена база GeoIP/GeoSite или категория из правил. Проверьте базы DAT на роутере либо поправьте правило."
            raise _error(message, hint=details)
        result = {
            "revision": current_revision, "sections": sorted(defaults.keys() & profile.keys()),
            "local_sections": sorted(profile.keys() - defaults.keys() - {"remarks"}),
            "files": sorted(replacements),
        }
        if any(item.get("enabled") and not item.get("paused") and item.get("routing_auto_rule")
               for item in xray_subscriptions.list_subscriptions(ui_state_dir)):
            result["warning"] = "Автообновление действующих подписок Xray может обновить правила этих подписок."
        if revision is None:
            return result

        raw_guard = xray_transactions.MemoryGuard(paths=sidecars.values())
        try:
            for name, value in replacements.items():
                main = str(Path(configs_dir) / name)
                raw = sidecars[name]
                snapshot_file(main)
                snapshot_file(raw)
                _atomic_write_json(main, value)
                _atomic_write_json(raw, value)
        except Exception as exc:
            guard.restore()
            raw_guard.restore()
            raise _error("Не удалось записать профиль. Предыдущая конфигурация восстановлена.", status=500) from exc
        applied = xray_subscriptions._restart_subscription_update(restart, guard, configs_dir, "xray-provider-profile")
        if not (applied.get("restarted") or applied.get("hot_applied")):
            raw_guard.restore()
            raise _error(applied["error"], code=applied["code"], status=500)
        return {**result, "applied": True}
