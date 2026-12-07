"""Independent refresh state for external Mihomo templates."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from services.io.atomic import _atomic_write_json
from services.subscription_source import SourceError, load_subscription_json, load_subscription_yaml, describe_source

DEFAULT_HOURS = 24
RETRY_SECONDS = 900
_LOCK = threading.RLock()


def interval(*values):
    for value in values:
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).isascii() and str(value).isdigit():
            hours = int(value)
            if hours <= 8760:
                return hours
    return DEFAULT_HOURS


def initial(spec, source, *, override=None, headers=None):
    headers = headers or {}
    if source.format == "routing-json":
        raw = load_subscription_json(source.content)
        metadata = {str(key).casefold(): value for key, value in raw.items()}
        declared = metadata.get("updateinterval")
    else:
        raw = load_subscription_yaml(source.content)
        metadata = raw.get("metadata", {}) if isinstance(raw, dict) else {}
        declared = raw.get("template-update-interval") if isinstance(raw, dict) else None
        if declared is None and isinstance(metadata, dict):
            declared = metadata.get("update-interval")
    every = interval(override, spec.get("interval"), spec.get("header_interval") or headers.get("template-update-interval"),
                     source.metadata.get("template-update-interval"), declared)
    refs = [ref for ref in spec.get("refs", []) if ref.startswith("https://")]
    return {"refs": refs, "kind": spec.get("kind", "template"), "origin": spec.get("origin") or "yaml",
            "update_interval": str(every), "next_update_ts": time.time() + every * 3600 if refs and every else None,
            "fallback": spec.get("fallback", ""), "last_error": spec.get("last_error", "")}


def due(track, now=None):
    return bool(track and track.get("refs") and interval(track.get("update_interval")) and
                (track.get("next_update_ts") or 0) <= (time.time() if now is None else now))


def fetch(track, *, approximate=False, now=None):
    from services import mihomo_profile_subscriptions as profiles
    from services.mihomo_external_routing import _https
    from services.mihomo_router_universal import read_local_template
    from services.mihomo_subscription_wizard import _template_config

    now = time.time() if now is None else now
    updated = dict(track)
    validators = track.get("validators", {})
    for index, ref in enumerate(track["refs"]):
        try:
            _https(ref)
            body, response = profiles.fetch_mihomo_profile_source(
                ref, policy=replace(profiles.policy(), allow_http=False),
                validators=validators if validators.get("url") == ref else None,
            )
            if response.get("not_modified"):
                if validators.get("url") != ref:
                    continue
                template = None
            else:
                source = describe_source(body, headers=response.get("source_headers"))
                expected = {"mihomo-template", "mihomo"} if track["kind"] == "template" else {"routing-json"}
                if source.format not in expected:
                    continue
                template, _ = _template_config(source, track, approximate)
                read_local_template(template, allow_chains=True)
            updated.update(validators={**validators, **{k: v for k, v in response.get("validators", {}).items() if v}}
                           if template is None else response.get("validators", {}),
                           fallback=urlsplit(ref).hostname if index else "",
                           last_error="", last_success_ts=now,
                           next_update_ts=now + interval(track.get("update_interval")) * 3600)
            return template, updated
        except (ValueError, OSError):
            continue
    updated.update(last_error="Ни один адрес шаблона не вернул пригодную версию.", next_update_ts=now + RETRY_SECONDS)
    return None, updated


def _sidecar(directory, filename):
    if not isinstance(filename, str) or Path(filename).name != filename or not filename.endswith((".yaml", ".yml", ".routing.json")):
        raise ValueError("Некорректная запись каталога.")
    return Path(directory) / (filename + ".meta.json")


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _track(meta):
    if "kind" in meta:
        return meta
    return {**meta, "kind": "template" if meta.get("type") == "template" else "routing"}


def catalog_state(directory, binding):
    if not binding:
        return {}
    meta = _read(_sidecar(directory, binding["file"]))
    return meta if meta.get("id") == binding["id"] else {}


def public(meta):
    return {key: meta.get(key) for key in ("update_interval", "next_update_ts", "last_success_ts", "last_error", "fallback")} | {
        "refreshable": bool(meta.get("refs")), "candidate_ready": bool(meta.get("candidate"))}


def update_catalog(directory, filename, *, now=None, settings=None):
    path = _sidecar(directory, filename)
    with _LOCK:
        state = _track(_read(path))
        if not state.get("refs"):
            raise KeyError(filename)
        now = time.time() if now is None else now
        if settings is not None:
            every = interval(settings, state.get("update_interval"))
            state.update(update_interval=str(every), next_update_ts=now + every * 3600 if every else None)
        elif due(state, now):
            candidate, state = fetch(state, approximate=state.get("allow_approximate") is True, now=now)
            if "latest" not in state:
                initial_path = Path(directory) / filename
                raw = initial_path.read_text(encoding="utf-8")
                state["latest"] = json.loads(raw)["template"] if filename.endswith(".routing.json") else raw
            if candidate is not None:
                if candidate == state.get("latest"):
                    state.pop("candidate", None)
                else:
                    state.update(candidate=candidate, candidate_fallback=state.get("fallback", ""))
                    state.pop("apply_error", None)
        else:
            return public(state)
        _atomic_write_json(str(path), state, mode=0o600)
        return public(state)


def refresh_catalog(directory):
    for path in sorted(Path(directory).glob("*.meta.json")):
        try:
            update_catalog(directory, path.name.removesuffix(".meta.json"))
        except (ValueError, OSError, KeyError):
            continue


def accepted(directory, binding, template):
    if not binding:
        return
    path = _sidecar(directory, binding["file"])
    with _LOCK:
        state = catalog_state(directory, binding)
        if state.get("candidate") == template:
            state["latest"] = state.pop("candidate")
            state["fallback"] = state.pop("candidate_fallback", "")
            state.pop("apply_error", None)
            _atomic_write_json(str(path), state, mode=0o600)


def report_failure(directory, binding, template, message):
    if binding:
        path = _sidecar(directory, binding["file"])
        with _LOCK:
            state = catalog_state(directory, binding)
            if state.get("candidate") == template:
                state.update(apply_error=message)
                _atomic_write_json(str(path), state, mode=0o600)


def selected(selection, directory, *, now):
    binding = selection.get("catalog")
    if binding and directory:
        state = catalog_state(directory, binding)
        if state and interval(state.get("update_interval")) == 0:
            return selection["template"], None
        return state.get("candidate") or state.get("latest") or selection["template"], None
    track = selection.get("schedule")
    if due(track, now):
        template, track = fetch(track, approximate=selection.get("approximate") is True, now=now)
        return template or selection["template"], track
    return selection["template"], track


def existing_binding(directory, *, template=None, identifier=None):
    if not directory or (not template and not identifier):
        return None
    matches = []
    for path in Path(directory).glob("*.meta.json"):
        meta = _read(path)
        if not meta.get("refs") or not meta.get("id"):
            continue
        filename = path.name.removesuffix(".meta.json")
        if identifier:
            if identifier != meta["id"]:
                continue
        else:
            try:
                raw = (Path(directory) / filename).read_text(encoding="utf-8")
                original = json.loads(raw)["template"] if filename.endswith(".routing.json") else raw
            except (OSError, ValueError, KeyError):
                continue
            if original != template:
                continue
        matches.append({"file": filename, "id": meta["id"]})
    return matches[0] if len(matches) == 1 else None


def same_origin(old, new):
    from services.subscription_http import _origin

    return _origin(old) == _origin(new)


def migration_url(current, metadata):
    from services.mihomo_profile_subscriptions import policy
    from services.subscription_http import check_url

    if not current.startswith(("https://", "http://")):
        return ""
    try:
        old = urlsplit(current)
        target = metadata.get("new-url", "")
        domain = metadata.get("new-domain", "")
        if not target and domain and not any(char in domain for char in "/?#@\\"):
            target = urlunsplit(("https", domain, old.path, old.query, ""))
        if not target or target == current or not target.startswith("https://") or urlsplit(target).fragment:
            return ""
        check_url(target, replace(policy(), allow_http=False))
        return target
    except ValueError:
        return ""
