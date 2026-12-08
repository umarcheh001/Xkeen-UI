"""Helpers for Happ deep-link/landing-page resolution via external decryptor."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List
from urllib.parse import parse_qsl, quote, unquote, urlparse
from pathlib import Path


HAPP_HELPER_CMD_ENV = "XKEEN_HAPP_HELPER_CMD"
HAPP_DECRYPTOR_CMD_ENV = "XKEEN_HAPP_DECRYPTOR_CMD"
HAPP_DECRYPTOR_REMOTE_URL_ENV = "XKEEN_HAPP_DECRYPTOR_REMOTE_URL"
HAPP_HELPER_TIMEOUT_ENV = "XKEEN_HAPP_HELPER_TIMEOUT"
# Internal: headers of a subscription with its own request profile, as JSON.
# The helper downloads the landing page itself and must send them too.
HAPP_HELPER_REQUEST_HEADERS_ENV = "XKEEN_HAPP_HELPER_REQUEST_HEADERS"
HAPP_DECRYPTOR_TIMEOUT_ENV = "XKEEN_HAPP_DECRYPTOR_TIMEOUT"
HAPP_RESOLVED_HEADER = "x-xkeen-happ-resolved"
HAPP_LINK_HEADER = "x-xkeen-happ-link"
HAPP_ERROR_HEADER = "x-xkeen-happ-error"

_DEFAULT_HELPER_TIMEOUT_SECONDS = 15.0
_DEFAULT_DECRYPTOR_TIMEOUT_SECONDS = 45.0
# happ-decrypt-universal answers in well under a second even on a router.
_NATIVE_DECRYPTOR_TIMEOUT_SECONDS = 15.0
# Where messages send the user to install the decryptor or update its keys.
HAPP_DECRYPTOR_CARD_LABEL = "DevTools → «Расшифровка подписок»"
_MAX_TIMEOUT_SECONDS = 120.0
_HTML_LANDING_RE = re.compile(r"(?is)^\s*(?:<!doctype html|<html\b)")
# Accept the escaped scheme emitted by some provider panels/JSON exports
# (``happ\://`` and ``happ:\/\/``) as well as the native ``happ://`` form.
_HAPP_LINK_RE = re.compile(r"(?i)\bhapp\\*:(?:\\?/){2}crypt[0-9]*/[^\s\"'<>]+")
_INCY_IMPORT_RE = re.compile(r"(?i)\bincy://import/([^\s\"'<>]+)")
_RESULT_HEADER_RE = re.compile(r"(?i)^result\s*:?\s*$")
_SUPPORTED_TEXT_SCHEMES = (
    "http://",
    "https://",
    "vless://",
    "vmess://",
    "trojan://",
    "ss://",
    "shadowsocks://",
    "hy2://",
    "hysteria2://",
    "hysteria://",
    "tuic://",
    "wireguard://",
)
_DECRYPTOR_DROPIN_NAMES = (
    "happ_decryptor.py",
    "happ-decryptor.py",
    "happ_decrypt_universal.py",
    "happ-decrypt-universal.py",
    "happwner.py",
    "Happwner.py",
    "happ_decryptor",
    "happ-decryptor",
    "happ_decrypt_universal",
    "happ-decrypt-universal",
    "happwner",
)


def _is_http_url(value: Any) -> bool:
    scheme = urlparse(str(value or "").strip()).scheme.lower()
    return scheme in {"http", "https"}


def _bundled_helper_script_path() -> str:
    try:
        here = Path(__file__).resolve()
        candidates = (
            here.parents[1] / "scripts" / "happ_transport_helper.py",
            here.parents[2] / "scripts" / "happ_transport_helper.py",
        )
        for script in candidates:
            if script.is_file():
                return str(script)
    except Exception:
        pass
    return ""


def _command_parts_from_path(path: str) -> List[str]:
    script = str(path or "").strip()
    if not script:
        return []
    exe = str(sys.executable or "").strip()
    suffix = Path(script).suffix.lower()
    if suffix in {".js", ".mjs", ".cjs"} or _path_has_node_shebang(script):
        node = str(shutil.which("node") or "").strip()
        if not node:
            return []
        return [node, script]
    if suffix == ".py":
        if not exe:
            exe = str(shutil.which("python3") or shutil.which("python") or "").strip()
        if not exe:
            return []
        return [exe, script]
    return [script]


def _path_has_node_shebang(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            first = f.readline(160).decode("utf-8", errors="ignore").strip().lower()
        return first.startswith("#!") and "node" in first
    except Exception:
        return False


def _bundled_helper_command_parts() -> List[str]:
    return _command_parts_from_path(_bundled_helper_script_path())


def _is_native_binary(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            header = f.read(4)
        if header == b"\x7fELF":
            return True
        return sys.platform == "darwin" and header in {
            b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
            b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
            b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
        }
    except OSError:
        return False


def _bundled_decryptor_command_parts(roots=None) -> List[str]:
    try:
        if roots is None:
            here = Path(__file__).resolve()
            roots = (here.parents[1], here.parents[2])
        candidates = [
            root / relative_dir / name
            for root in roots
            for relative_dir in ("bin", "scripts")
            for name in _DECRYPTOR_DROPIN_NAMES
            if (root / relative_dir / name).is_file()
        ]
        # The engine installed from DevTools is a native binary; it wins over
        # script drop-ins left from earlier manual setups.
        for candidate in candidates:
            if _is_native_binary(str(candidate)):
                return [str(candidate)]
        for candidate in candidates:
            parts = _command_parts_from_path(str(candidate))
            if parts:
                return parts
    except Exception:
        pass
    return []


def helper_env_configured() -> bool:
    return bool(str(os.environ.get(HAPP_HELPER_CMD_ENV) or "").strip())


def helper_command_parts() -> List[str]:
    raw = str(os.environ.get(HAPP_HELPER_CMD_ENV) or "").strip()
    if raw:
        return _parse_command(raw)
    return _bundled_helper_command_parts()


def decryptor_command_parts() -> List[str]:
    raw = str(os.environ.get(HAPP_DECRYPTOR_CMD_ENV) or "").strip()
    if raw:
        return _parse_command(raw)
    return _bundled_decryptor_command_parts()


def _format_command_parts(parts: List[str], *, include_placeholder: bool = False) -> str:
    out = list(parts or [])
    if not out:
        return ""
    if include_placeholder:
        out.append("%LINK%")
    if os.name == "nt":
        return subprocess.list2cmdline(out)
    try:
        return shlex.join(out)
    except Exception:
        return " ".join(out)


def helper_command() -> str:
    raw = str(os.environ.get(HAPP_HELPER_CMD_ENV) or "").strip()
    if raw:
        return raw
    return _format_command_parts(_bundled_helper_command_parts(), include_placeholder=True)


def decryptor_command() -> str:
    raw = str(os.environ.get(HAPP_DECRYPTOR_CMD_ENV) or "").strip()
    if raw:
        return raw
    return _format_command_parts(_bundled_decryptor_command_parts(), include_placeholder=True)


def remote_decryptor_url() -> str:
    raw = str(os.environ.get(HAPP_DECRYPTOR_REMOTE_URL_ENV) or "").strip()
    if not raw:
        return ""
    return raw if _is_http_url(raw) else ""


def helper_configured() -> bool:
    return bool(helper_command_parts())


def decryptor_configured() -> bool:
    return bool(decryptor_command_parts())


def remote_decryptor_configured() -> bool:
    return bool(remote_decryptor_url())


def _remote_decryptor_template_url(target: str, link: str) -> str:
    template = str(target or "").strip()
    source = normalize_happ_deep_link(link)
    if not template or not source:
        return ""
    encoded = quote(source, safe="")
    pairs = (
        ("%LINK_ENCODED%", encoded),
        ("{link_encoded}", encoded),
        ("{input_encoded}", encoded),
        ("%LINK%", source),
        ("{link}", source),
        ("{input}", source),
    )
    out = template
    replaced = False
    for token, value in pairs:
        if token in out:
            out = out.replace(token, value)
            replaced = True
    return out if replaced else ""


def _timeout_seconds(raw: Any, default: float) -> float:
    raw_s = str(raw or "").strip()
    if not raw_s:
        return default
    try:
        timeout = float(raw_s)
    except Exception:
        timeout = default
    return max(1.0, min(_MAX_TIMEOUT_SECONDS, timeout))


def helper_timeout_seconds() -> float:
    return _timeout_seconds(os.environ.get(HAPP_HELPER_TIMEOUT_ENV), _DEFAULT_HELPER_TIMEOUT_SECONDS)


def default_decryptor_timeout_seconds() -> float:
    """Short budget for the native engine, the long one for script decryptors."""
    parts = decryptor_command_parts()
    if parts and _is_native_binary(parts[0]):
        return _NATIVE_DECRYPTOR_TIMEOUT_SECONDS
    return _DEFAULT_DECRYPTOR_TIMEOUT_SECONDS


def decryptor_timeout_seconds() -> float:
    default = default_decryptor_timeout_seconds()
    raw = os.environ.get(HAPP_DECRYPTOR_TIMEOUT_ENV)
    if str(raw or "").strip():
        return _timeout_seconds(raw, default)
    return max(default, helper_timeout_seconds())


def is_happ_deep_link(value: Any) -> bool:
    return normalize_happ_deep_link(value).lower().startswith("happ://crypt")


def crypt_redirect(error):
    if error.code in {301, 302, 303, 307, 308}:
        target = normalize_happ_deep_link((error.headers or {}).get("Location", ""))
        if is_happ_deep_link(target):
            return target
    return ""


def normalize_happ_deep_link(value: Any) -> str:
    """Normalize provider-escaped Happ schemes to ``happ://``.

    A few subscription panels copy the URI out of JSON/YAML with a literal
    backslash before the colon or slashes.  Keep the payload untouched and
    only rewrite the leading scheme so the decryptor and URL policy see the
    same canonical deep-link.
    """

    raw = str(value or "").strip()
    if not raw:
        return ""
    return re.sub(r"(?i)^happ\\*:(?:\\?/){2}", "happ://", raw, count=1)


def looks_like_html_landing(text: Any, *, content_type: Any = None) -> bool:
    body = str(text or "")
    ctype = str(content_type or "").strip().lower()
    return "text/html" in ctype or bool(_HTML_LANDING_RE.match(body.lstrip("\ufeff\r\n\t ")))


def extract_happ_links(text: Any) -> List[str]:
    body = str(text or "")
    out: List[str] = []
    seen: set[str] = set()
    for match in _HAPP_LINK_RE.finditer(body):
        link = normalize_happ_deep_link(match.group(0))
        if link and link not in seen:
            seen.add(link)
            out.append(link)
    return out


def extract_happ_links_from_url(value: Any) -> List[str]:
    """Extract Happ deep-links embedded in a connector/landing URL.

    A number of mobile-only connectors (for example
    ``connector.masquerade.run/mobile.html``) keep the actual ``happ://``
    link in a URL query parameter instead of rendering it into the returned
    HTML document.  Query values are percent-decoded by ``parse_qsl``; we
    still run ``unquote`` once more because some connectors double-encode the
    value before putting it into ``link``.
    """

    raw = str(value or "").strip()
    if not raw or not _is_http_url(raw):
        return []

    try:
        pairs = parse_qsl(urlparse(raw).query, keep_blank_values=True)
    except Exception:
        return []

    out: List[str] = []
    seen: set[str] = set()
    # ``link`` is the connector convention; accepting the other common names
    # makes this useful for equivalent mobile landing pages without treating
    # arbitrary query values as subscriptions.
    keys = {"link", "url", "uri", "target", "import"}
    for key, raw_value in pairs:
        if str(key or "").strip().lower() not in keys:
            continue
        candidate = normalize_happ_deep_link(unquote(str(raw_value or "").strip()))
        if not is_happ_deep_link(candidate):
            continue
        if candidate not in seen:
            seen.add(candidate)
            out.append(candidate)
    return out


def extract_incy_import_urls(text: Any) -> List[str]:
    body = str(text or "")
    out: List[str] = []
    seen: set[str] = set()
    for match in _INCY_IMPORT_RE.finditer(body):
        value = str(match.group(1) or "").strip()
        if value and value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _parse_command(cmd: str) -> List[str]:
    raw = str(cmd or "").strip()
    if not raw:
        return []
    try:
        return shlex.split(raw, posix=(os.name != "nt"))
    except Exception:
        return [raw]


def _command_with_link(parts: List[str], link: str) -> List[str]:
    out: List[str] = []
    replaced = False
    for part in parts:
        next_part = str(part or "")
        if next_part in {"%LINK%", "{link}", "{input}"}:
            out.append(link)
            replaced = True
            continue
        patched = next_part
        for token in ("%LINK%", "{link}", "{input}"):
            if token in patched:
                patched = patched.replace(token, link)
                replaced = True
        out.append(patched)
    if not replaced:
        out.append(link)
    return out


def _json_helper_value(obj: Any) -> Dict[str, Any] | None:
    if isinstance(obj, dict):
        headers = obj.get("headers") if isinstance(obj.get("headers"), dict) else {}
        for key in ("url", "uri", "link", "decryptedUrl", "decrypted_url"):
            value = normalize_happ_deep_link(obj.get(key))
            if value:
                return {"kind": "url", "value": value, "headers": headers}
        for key in ("text", "body", "payload", "result", "output", "decrypted"):
            value = obj.get(key)
            if value is None:
                continue
            value_text = str(value).strip()
            if value_text:
                nested = _normalize_helper_output(value_text)
                if nested:
                    if headers and not nested.get("headers"):
                        nested["headers"] = headers
                    return nested
    elif isinstance(obj, str) and obj.strip():
        return _normalize_helper_output(obj)
    return None


def _extract_result_block(text: str) -> str:
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if not _RESULT_HEADER_RE.match(stripped):
            continue
        collected: List[str] = []
        for candidate in lines[idx + 1 :]:
            if not candidate.strip():
                if collected:
                    break
                continue
            if not candidate.startswith((" ", "\t")) and collected:
                break
            collected.append(candidate.strip())
        if collected:
            return "\n".join(collected).strip()
    return ""


def _normalize_helper_output(text: Any) -> Dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None

    normalized_link = normalize_happ_deep_link(raw)
    if is_happ_deep_link(normalized_link):
        return {"kind": "url", "value": normalized_link, "headers": {}}

    try:
        data = json.loads(raw)
    except Exception:
        data = None
    parsed = _json_helper_value(data)
    if parsed:
        return parsed

    result_block = _extract_result_block(raw)
    if result_block and result_block != raw:
        parsed = _normalize_helper_output(result_block)
        if parsed:
            return parsed

    lines = [line.strip() for line in raw.replace("\r", "\n").split("\n") if line.strip()]
    if len(lines) == 1:
        line = lines[0]
        lowered = line.lower()
        if lowered.startswith("incy://import/"):
            return {"kind": "url", "value": line[len("incy://import/") :].strip(), "headers": {}}
        if any(lowered.startswith(prefix) for prefix in _SUPPORTED_TEXT_SCHEMES):
            return {"kind": "url", "value": line, "headers": {}}
    return {"kind": "text", "value": raw, "headers": {}}


def _run_command(
    parts: List[str],
    link: str,
    *,
    error_prefix: str,
    extra_env: Dict[str, str] | None = None,
) -> Dict[str, Any]:
    if not str(link or "").strip():
        raise RuntimeError(f"{error_prefix}invalid_input")
    if not parts:
        raise RuntimeError(f"{error_prefix}not_configured")

    command = _command_with_link(parts, str(link).strip())
    timeout = decryptor_timeout_seconds() if error_prefix.startswith("happ_decryptor_") else helper_timeout_seconds()
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, **extra_env} if extra_env else None,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"{error_prefix}missing:" + str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{error_prefix}timeout") from exc
    except Exception as exc:
        raise RuntimeError(f"{error_prefix}failed:" + str(exc)) from exc

    stdout = str(completed.stdout or "").strip()
    stderr = str(completed.stderr or "").strip()
    if completed.returncode != 0:
        detail = stderr or stdout or f"exit_{completed.returncode}"
        raise RuntimeError(f"{error_prefix}failed:" + detail[:900])
    if not stdout:
        raise RuntimeError(f"{error_prefix}empty")

    parsed = _normalize_helper_output(stdout)
    if not parsed:
        raise RuntimeError(f"{error_prefix}unparsed_output")
    parsed["helper_stdout"] = stdout
    return parsed


def run_helper(link: str, *, request_headers: Dict[str, str] | None = None) -> Dict[str, Any]:
    extra_env = None
    if request_headers:
        extra_env = {HAPP_HELPER_REQUEST_HEADERS_ENV: json.dumps(dict(request_headers), ensure_ascii=False)}
    return _run_command(helper_command_parts(), link, error_prefix="happ_helper_", extra_env=extra_env)


_UNKNOWN_KEY_MARKER_RE = re.compile(r'marker "([A-Za-z0-9+/=_-]{8})"')


def _log(level: str, message: str, **extra: Any) -> None:
    try:
        from core.logging import core_log

        core_log(level, message, **extra)
    except Exception:
        pass


def run_decryptor(link: str) -> Dict[str, Any]:
    try:
        return _run_command(
            decryptor_command_parts(),
            normalize_happ_deep_link(link),
            error_prefix="happ_decryptor_",
        )
    except RuntimeError as exc:
        reason = str(exc)
        if "unknown_key" in reason:
            # The marker tells which key set is missing; the link itself stays out of the log.
            match = _UNKNOWN_KEY_MARKER_RE.search(reason)
            _log("warning", "happ decryptor: no key for link", marker=match.group(1) if match else "")
        raise


def decryptor_failure_message(reason: Any) -> str | None:
    """Russian explanation of a local decryptor failure, or None for other failures.

    happ-decrypt-universal prints ``happ-decrypt-universal: <code>: …`` on stderr,
    which reaches this function inside ``happ_decryptor_failed:``.
    """
    text = str(reason or "").lower()
    card = HAPP_DECRYPTOR_CARD_LABEL
    if "happ_decryptor_not_configured" in text:
        return f"Для ссылок happ://crypt… нужна расшифровка подписок. Установите её: {card}."
    if "happ_decryptor_" not in text:
        return None
    if "unknown_key" in text:
        return f"Для этой ссылки нет ключа — вышли новые ключи. Обновите ключи: {card}."
    if "no_keys" in text:
        return f"Ключи не установлены. Установите их: {card}."
    if "bad_link" in text or "corrupt" in text:
        return "Ссылка повреждена или обрезана — скопируйте её заново."
    if "happ_decryptor_timeout" in text:
        return f"Движок расшифровки не ответил вовремя. Проверьте его: {card}."
    if "happ_decryptor_missing" in text:
        return f"Движок расшифровки не найден. Установите его: {card}."
    return f"Не удалось расшифровать ссылку. Проверьте движок: {card}."


def resolve_crypt_link(link, *, request_headers=None):
    """Report a safe source error to importers without exposing decrypted data."""
    from services.subscription_source import SourceError

    try:
        result = resolve_source(link, helper_headers=request_headers)
        if result and result.get("kind") in {"text", "url"} and result.get("value"):
            if result["kind"] == "url" and result["value"].lower().startswith(_SUPPORTED_TEXT_SCHEMES[2:]):
                return {**result, "kind": "text"}
            return result
    except RuntimeError as exc:
        message = decryptor_failure_message(exc) or "Не удалось расшифровать ссылку подписки."
        raise SourceError("happ_resolution_failed", message, field="url") from exc
    raise SourceError("happ_resolution_empty", "Утилита расшифровки не вернула подписку.", field="url")


def run_remote_decryptor(link: str) -> Dict[str, Any]:
    link = normalize_happ_deep_link(link)
    target = remote_decryptor_url()
    if not str(link or "").strip():
        raise RuntimeError("happ_decryptor_remote_invalid_input")
    if not target:
        raise RuntimeError("happ_decryptor_remote_not_configured")

    headers = {
        "Accept": "application/json, text/plain;q=0.9, */*;q=0.8",
    }
    template_url = _remote_decryptor_template_url(target, link)
    if template_url:
        request = urllib.request.Request(
            template_url,
            headers=headers,
            method="GET",
        )
    else:
        payload = json.dumps({"url": str(link).strip()}).encode("utf-8")
        headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            target,
            data=payload,
            headers=headers,
            method="POST",
        )
    timeout = decryptor_timeout_seconds()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace").strip()
        except Exception:
            detail = ""
        raise RuntimeError(
            "happ_decryptor_remote_failed:" + (detail or f"http_{exc.code}")[:240]
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("happ_decryptor_remote_failed:" + str(exc.reason)[:240]) from exc
    except TimeoutError as exc:
        raise RuntimeError("happ_decryptor_remote_timeout") from exc
    except Exception as exc:
        raise RuntimeError("happ_decryptor_remote_failed:" + str(exc)[:240]) from exc

    text = bytes(raw or b"").decode("utf-8", errors="replace").strip()
    if status >= 400:
        raise RuntimeError(f"happ_decryptor_remote_failed:http_{status}")
    if not text:
        raise RuntimeError("happ_decryptor_remote_empty")

    parsed = _normalize_helper_output(text)
    if not parsed:
        raise RuntimeError("happ_decryptor_remote_unparsed_output")
    parsed["helper_stdout"] = text
    return parsed


def _resolve_candidates(
    candidates: List[str],
    runner,
    *,
    via: str,
) -> tuple[Dict[str, Any] | None, RuntimeError | None]:
    seen: set[str] = set()
    last_error: RuntimeError | None = None
    for candidate in candidates:
        candidate_s = str(candidate or "").strip()
        if not candidate_s or candidate_s in seen:
            continue
        seen.add(candidate_s)
        try:
            parsed = runner(candidate_s)
        except RuntimeError as exc:
            last_error = exc
            continue
        parsed["via"] = via
        parsed["candidate"] = candidate_s
        return parsed, None
    return None, last_error


def resolve_source(
    url: str,
    *,
    body: Any = None,
    content_type: Any = None,
    helper_headers: Dict[str, str] | None = None,
) -> Dict[str, Any] | None:
    """Turn a Happ link or landing page into a subscription source.

    ``helper_headers`` are the headers of a subscription that sets its own
    HWID and User-Agent: the helper fetches the landing page with them.
    """
    raw_url = normalize_happ_deep_link(url)
    if not raw_url and body is None:
        return None

    candidates: List[str] = []
    helper_inputs: List[str] = []
    incy_targets: List[str] = []
    if is_happ_deep_link(raw_url):
        candidates.append(raw_url)
    else:
        links = extract_happ_links(body)
        # Mobile connector pages commonly put the deep-link in the source
        # URL (``?link=happ%3A%2F%2Fcrypt4%2F...``) and return a static HTML
        # shell with no literal ``happ://`` text.  Discover those candidates
        # before falling back to the regular landing-page body scan.
        url_links = extract_happ_links_from_url(raw_url)
        incy_targets = extract_incy_import_urls(body)
        if _is_http_url(raw_url):
            helper_inputs.append(raw_url)
        for target in incy_targets:
            if _is_http_url(target):
                helper_inputs.append(target.strip())
        if links or url_links:
            candidates.extend(url_links)
            candidates.extend(links)
        elif incy_targets:
            for target in incy_targets:
                if _is_http_url(target) and target.strip() != raw_url:
                    return {
                        "kind": "url",
                        "value": target.strip(),
                        "headers": {},
                        "via": "incy-import",
                        "candidate": target.strip(),
                    }

    last_error: RuntimeError | None = None

    helper = run_helper
    if helper_headers:
        def helper(link: str) -> Dict[str, Any]:
            return run_helper(link, request_headers=helper_headers)

    if helper_inputs and helper_configured():
        parsed, last_error = _resolve_candidates(helper_inputs, helper, via="helper")
        if parsed:
            return parsed

    if candidates and decryptor_configured():
        parsed, last_error = _resolve_candidates(candidates, run_decryptor, via="decryptor")
        if parsed:
            return parsed

    if candidates and remote_decryptor_configured():
        parsed, last_error = _resolve_candidates(
            candidates,
            run_remote_decryptor,
            via="decryptor-remote",
        )
        if parsed:
            return parsed

    if candidates and helper_env_configured():
        parsed, last_error = _resolve_candidates(candidates, helper, via="helper")
        if parsed:
            return parsed

    if last_error is not None and candidates:
        raise last_error

    if not candidates:
        return None

    if is_happ_deep_link(candidates[0]):
        if decryptor_configured():
            parsed = run_decryptor(candidates[0])
            parsed["via"] = "decryptor"
            parsed["candidate"] = candidates[0]
            return parsed
        if remote_decryptor_configured():
            parsed = run_remote_decryptor(candidates[0])
            parsed["via"] = "decryptor-remote"
            parsed["candidate"] = candidates[0]
            return parsed
        if helper_env_configured():
            parsed = run_helper(candidates[0])
            parsed["via"] = "helper"
            parsed["candidate"] = candidates[0]
            return parsed
        raise RuntimeError("happ_decryptor_not_configured")

    if helper_configured() and candidates and _is_http_url(candidates[0]):
        parsed = run_helper(candidates[0])
        parsed["via"] = "helper"
        parsed["candidate"] = candidates[0]
        return parsed

    return None
