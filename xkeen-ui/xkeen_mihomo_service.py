"""High-level glue layer between:
  * mihomo_config_generator.py  – builds config.yaml from UI state;
  * mihomo_server_core.py       – profiles, backups, save & restart, parsers.

This module is intended to be called from the XKeen UI backend (Flask)
to perform one-shot actions like:
  - generate config from state;
  - generate + save into active profile;
  - generate + save + restart mihomo and get log.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple, List

from mihomo_config_generator import build_full_config, get_profile_rule_presets
from mihomo_server_core import (
    ensure_mihomo_layout,
    get_active_profile_name,
    save_config,
    restart_mihomo_and_get_log,
)

import os
import re

from services.xkeen import append_restart_log as _svc_append_restart_log

RESTART_LOG_FILE = os.environ.get("XKEEN_RESTART_LOG_FILE", "/opt/etc/xkeen-ui/restart.log")



def generate_config_from_state(state: Dict[str, Any]) -> str:
    """Return full mihomo config.yaml text for given UI state (no disk I/O).

    Thin wrapper around :func:`build_full_config` from mihomo_config_generator.
    The *state* argument is expected to be the normalized dict that the
    frontend sends for the new generator (profile, subscriptions, proxies, ...).
    """
    return build_full_config(state)


def _build_full_config_and_warnings(state: Dict[str, Any]) -> Tuple[str, List[str]]:
    """Build config.yaml from *state* and collect non-fatal generator warnings.

    Warnings are collected only when the generator supports it via the internal
    `_xk_collect_warnings` flag. This function is safe to call for all states.
    """
    st: Dict[str, Any] = dict(state) if isinstance(state, dict) else {}
    st["_xk_collect_warnings"] = True

    cfg = build_full_config(st)

    warnings = st.get("_xk_warnings")
    if not isinstance(warnings, list):
        warnings_list: List[str] = []
    else:
        warnings_list = [str(w).strip() for w in warnings if str(w).strip()]

    return cfg, warnings_list



def generate_and_save_config(state: Dict[str, Any], *, save_callback=None) -> Tuple[str, str, List[str]]:
    """Generate config from state and save it into the active profile.

    Returns:
        (config_yaml, active_profile_name, warnings)

    A backup is created automatically by :func:`save_config`
    (see :mod:`mihomo_server_core`).
    """
    cfg, warnings = _build_full_config_and_warnings(state)
    ensure_mihomo_layout()
    if save_callback is None:
        save_config(cfg)
    else:
        cfg = save_callback(cfg)
    active_profile = get_active_profile_name()
    return cfg, active_profile, warnings



def generate_save_and_restart(payload: Dict[str, Any], *, save_callback=None) -> Tuple[str, str, List[str]]:
    """Generate config, save it and restart mihomo via xkeen.

    The *payload* parameter is intentionally a bit more generic than just
    ``state`` to support both the old and the new UI flows:

      1. **Old behaviour (backwards compatible)**

         ``payload`` is the plain state dict::

             {
               "profile": "router_zkeen",
               "subscriptions": [...],
               ...
             }

         In this case the config is always generated via ``build_full_config``.

      2. **New generator UI with manual override**

         ``payload`` is an extended object coming directly from the new
         ``mihomo_generator.html`` page::

             {
               "state": { ... очищенное состояние UI ... },
               "configOverride": "raw YAML from editor (optional)"
             }

         If ``configOverride`` is a non-empty string, it is used *as is* as
         the final config.yaml (manual edit in the web editor wins).
         Otherwise the config is generated from ``payload['state']`` using
         :func:`build_full_config`.

    Returns:
        (config_yaml, restart_log, warnings)

    The *warnings* list contains non-fatal issues (e.g. bad proxy YAML blocks)
    that the generator intentionally skips.
    """
    # Detect whether we were given a plain state dict (old API) or an extended
    # payload (new API) with manual override support.
    if "profile" in payload and "state" not in payload and "configOverride" not in payload:
        state: Dict[str, Any] = payload
        override = ""
    else:
        # New-style payload: { "state": {...}, "configOverride": "..." }
        state = payload.get("state") or {}
        if not isinstance(state, dict):
            raise ValueError("payload.state must be an object when provided")
        override = str(payload.get("configOverride") or "")

    # Normalise override (strip trailing newlines to avoid extra blank lines,
    # but keep inner whitespace exactly as the user typed it).
    override = override.rstrip("\n")

    warnings_list: List[str] = []

    if override.strip():
        cfg = override
        # Even when configOverride is used, collect warnings from state so that
        # the user can see non-fatal issues in their inputs (e.g. bad YAML proxy blocks).
        try:
            _cfg_tmp, warnings_list = _build_full_config_and_warnings(state)
        except Exception:
            warnings_list = []
    else:
        cfg, warnings_list = _build_full_config_and_warnings(state)

    ensure_mihomo_layout()
    if save_callback is None:
        log = restart_mihomo_and_get_log(cfg)
    else:
        cfg = save_callback(cfg)
        log = restart_mihomo_and_get_log()

    # Log restart result into the common restart.log so that all restarts are tracked.
    try:
        ok_restart = False
        match = re.search(r"\[exit code:\s*(-?\d+)\]", log)
        if match:
            try:
                ok_restart = int(match.group(1)) == 0
            except Exception:
                ok_restart = False

        _svc_append_restart_log(RESTART_LOG_FILE, ok_restart, source="mihomo-config")
    except Exception:
        # Logging errors must not affect the main flow.
        pass

    return cfg, log, warnings_list




def generate_preview(payload: Dict[str, Any]) -> Tuple[str, List[str]]:
    """Generate mihomo config.yaml for preview only.

    This uses the same build pipeline as :func:`generate_save_and_restart`, but
    does **not** save anything to disk and does **not** restart mihomo.

    Returns:
        (config_yaml, warnings)

    The *warnings* list contains non-fatal issues (e.g. bad proxy YAML blocks)
    that the generator intentionally skips during preview.
    """
    # Support both bare state and new-style {"state": {...}} payloads.
    if "profile" in payload and "state" not in payload and "configOverride" not in payload:
        state: Dict[str, Any] = payload  # type: ignore[assignment]
    else:
        state_obj = payload.get("state") or {}
        if not isinstance(state_obj, dict):
            raise ValueError("payload.state must be an object when provided")
        state = state_obj  # type: ignore[assignment]

    # Ask generator to collect non-fatal warnings into state.
    state = dict(state)
    state["_xk_collect_warnings"] = True

    cfg = build_full_config(state)
    warnings = state.get("_xk_warnings")
    if not isinstance(warnings, list):
        warnings_list: List[str] = []
    else:
        warnings_list = [str(w).strip() for w in warnings if str(w).strip()]

    return cfg, warnings_list



def get_profile_defaults(profile: str | None) -> Dict[str, Any]:
    """Expose profile-specific default rule presets for the frontend.

    This is a thin wrapper around :func:`get_profile_rule_presets` from
    :mod:`mihomo_config_generator` so that the Flask app does not need
    to know the internal details of how presets are computed.
    """
    return get_profile_rule_presets(profile)


__all__ = [
    "generate_config_from_state",
    "generate_and_save_config",
    "generate_save_and_restart",
    "generate_preview",
    "get_profile_defaults",
]
