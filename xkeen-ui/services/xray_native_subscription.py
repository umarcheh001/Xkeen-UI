"""Short-lived export of native Xray configurations from a subscription."""

from __future__ import annotations

import json
import secrets
import threading
import time
from itertools import islice

from services.subscription_source import SourceError, _json_name_hint, _load_subscription_json


_LOCK = threading.Lock()
_PREVIEWS = {}
_WRAPPERS = ("configs", "items", "nodes", "profiles", "servers", "subscriptions")


def _profiles(value):
    if isinstance(value, list):
        for item in value:
            yield from _profiles(item)
    elif isinstance(value, dict):
        outbounds = value.get("outbounds")
        if isinstance(outbounds, list) and outbounds:
            if all(isinstance(item, dict) and isinstance(item.get("protocol"), str) for item in outbounds):
                yield value
        else:
            for key in _WRAPPERS:
                if key in value:
                    yield from _profiles(value[key])


def remember(owner, body):
    raw = _load_subscription_json(body)
    options = list(islice(_profiles(raw), 100))
    if not options:
        return {}
    descriptors = []
    for index, config in enumerate(options):
        routing = config.get("routing")
        balancers = routing.get("balancers") if isinstance(routing, dict) else None
        observatory = [name for name in ("observatory", "burstObservatory") if name in config]
        descriptors.append({"index": index, "name": _json_name_hint(config)[:160] or f"Профиль {index + 1}",
                            "outbounds": len(config["outbounds"]),
                            "balancers": len(balancers) if isinstance(balancers, list) else 0,
                            "observatory": observatory, "dns": "dns" in config})
    with _LOCK:
        now = time.monotonic()
        for token, (expires, _, _) in list(_PREVIEWS.items()):
            if now >= expires:
                del _PREVIEWS[token]
        if len(_PREVIEWS) >= 4:
            del _PREVIEWS[next(iter(_PREVIEWS))]
        token = secrets.token_urlsafe(24)
        _PREVIEWS[token] = (now + 300, owner, options)
    return {"native_token": token, "native_profiles": descriptors}


def export(owner, token, index):
    with _LOCK:
        record = _PREVIEWS.get(token) if isinstance(token, str) else None
        if not record or record[0] <= time.monotonic() or record[1] != owner:
            raise SourceError("native_preview_expired", "Повторите предпросмотр подписки.", status=409)
        if type(index) is not int or not 0 <= index < len(record[2]):
            raise SourceError("native_profile_missing", "Выберите профиль Xray.")
        config = record[2][index]
    return (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
