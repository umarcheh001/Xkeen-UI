"""Describe a subscription before choosing an engine-specific importer."""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


MAX_PROFILE_SOURCE_BYTES = 2 * 1024 * 1024
MAX_PROFILE_CONFIG_BYTES = 4 * 1024 * 1024
SUPPORTED_SCHEMES = (
    "vless://", "trojan://", "vmess://", "ss://", "shadowsocks://",
    "hy2://", "hysteria2://", "hysteria://",
)
_METADATA_KEYS = (
    "profile-title", "profile-update-interval", "subscription-userinfo",
    "prizrak-routing", "routing", "prizrak-routing-override", "primary-group",
    "template-update-interval", "new-url", "new-domain",
)
_METADATA_ALIASES = {
    "profile_update_interval": "profile-update-interval",
    "x-profile-update-interval": "profile-update-interval",
}
_BODY_HEADER = re.compile(r"^#\s*([\w-]+)\s*:\s*(.*?)\s*$")
_ROUTING_LINK = re.compile(r"^(?:happ|incy|prizrak-box)://(?:autorouting|routing|template)(?:/|\?|$)", re.I)
_HTML = re.compile(r"^(?:<!doctype\s+html\b|<(?:html|head|body|title|meta|script|div|p|a|form|h[1-6])\b)", re.I)
_ROUTING_KEYS = {
    "routes", "routeorder", "directsites", "directip", "proxysites", "proxyip", "blocksites", "blockip",
    "directrules", "proxyrules", "blockrules", "globalproxy", "remotednsdomain", "domesticdnsdomain",
    "domainstrategy", "remotedns", "domesticdns", "ruleseturls",
}
_PROFILE_WRAPPERS = ("configs", "items", "nodes", "profiles", "servers", "subscriptions")
_LIMIT_ERROR = "subscription_too_large"
_DEPTH_HINT = "Попробуйте другой формат подписки или обратитесь к провайдеру."


class SourceError(ValueError):
    def __init__(self, code, message, *, hint="", field="", status=422):
        super().__init__(message)
        self.code = code
        self.field = field
        self.hint = hint
        self.status = status


_FORMAT_ERRORS = {
    "html": ("source_html", "Сервер вернул веб-страницу.", "Откройте ссылку у провайдера и скопируйте прямой адрес подписки."),
    "age": ("source_age", "Подписка зашифрована AGE.", "Запросите у провайдера незашифрованный формат для роутера."),
    "routing-json": ("source_routing", "Источник содержит только правила маршрутизации.", "Для профиля укажите подписку с узлами или полную конфигурацию."),
    "routing-link": ("source_routing", "Это ссылка на шаблон или маршрутизацию.", "Для профиля укажите подписку с узлами или полную конфигурацию."),
    "unknown": ("source_unknown", "Формат источника не распознан.", "Проверьте ссылку и выберите User-Agent, рекомендованный провайдером."),
}


@dataclass
class SubscriptionSource:
    format: str
    content: str = field(repr=False)
    origin: str
    metadata: dict[str, str] = field(repr=False)
    warnings: list[str]

    def public(self):
        interval = self.metadata.get("profile-update-interval", "")
        usage = parse_subscription_userinfo(self.metadata.get("subscription-userinfo"))
        return {
            "format": self.format, "origin": self.origin, "warnings": self.warnings,
            "profile_update_interval": interval if re.fullmatch(r"[0-9]{1,4}", interval) else "",
            **({"subscription_usage": usage} if usage else {}),
        }

    def error(self, *, field="url"):
        code, message, hint = _FORMAT_ERRORS[self.format]
        return SourceError(code, message, hint=hint, field=field)


def parse_subscription_userinfo(value):
    """Read provider byte counters and a Unix timestamp in seconds."""
    if not isinstance(value, str) or len(value) > 8192:
        return {}
    usage = {}
    for field in value.split(";"):
        name, sep, number = field.partition("=")
        name, number = name.strip().lower(), number.strip()
        if not sep or name not in {"upload", "download", "total", "expire"} or not re.fullmatch(r"[0-9]{1,19}", number):
            continue
        count = int(number)
        if name == "expire":
            if 0 < count <= 253402300799:
                usage[name] = count
        elif count <= 2**63 - 1 and (count or name != "total"):
            usage[name] = count
    return usage


def update_subscription_usage(entry, usage, *, not_modified=False):
    if usage:
        entry["subscription_usage"] = usage
    elif not not_modified:
        entry.pop("subscription_usage", None)


def _decode_base64(text, limit):
    compact = re.sub(r"\s+", "", text)
    if len(compact) > (limit + 2) // 3 * 4 or not re.fullmatch(r"[A-Za-z0-9+/_-]+={0,2}", compact):
        return None
    try:
        decoded = base64.b64decode(compact + "=" * (-len(compact) % 4), altchars=b"-_", validate=True)
        return decoded.decode("utf-8-sig") if len(decoded) <= limit else None
    except (ValueError, binascii.Error):
        return None


def _body_header(text):
    metadata = {}
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip("\ufeff\t ")
        if stripped.strip() and not stripped.startswith("#"):
            break
        offset += len(line)
        match = _BODY_HEADER.fullmatch(stripped.rstrip("\r\n"))
        if match and 0 < len(match[2]) <= 8192:
            key = match[1].lower()
            key = _METADATA_ALIASES.get(key, key)
            if key in _METADATA_KEYS:
                metadata.setdefault(key, match[2])
    return metadata, text[offset:]


def _check_json_depth(value, depth=0):
    if depth > 32:
        raise SourceError(
            "source_depth", "Структура подписки слишком глубоко вложена.",
            hint=_DEPTH_HINT,
        )
    if isinstance(value, dict):
        for child in value.values():
            _check_json_depth(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check_json_depth(child, depth + 1)


def load_subscription_json(text):
    try:
        data = json.loads(text)
    except RecursionError as exc:
        raise SourceError(
            "source_depth", "Структура подписки слишком глубоко вложена.", hint=_DEPTH_HINT,
        ) from exc
    _check_json_depth(data)
    return data


def _decode_subscription_base64_text(text: str) -> str | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    compact = re.sub(r"\s+", "", raw)
    if not compact:
        return None
    if not re.fullmatch(r"[A-Za-z0-9+/=_-]+", compact):
        return None
    try:
        padded = compact.replace("-", "+").replace("_", "/")
        padded += "=" * (-len(padded) % 4)
        decoded = base64.b64decode(padded.encode("utf-8"), validate=False).decode("utf-8", errors="replace")
    except Exception:
        return None
    decoded = decoded.strip()
    return decoded or None


def _load_subscription_json(body: str) -> Any | None:
    text = str(body or "").strip().lstrip("\ufeff")
    if not text:
        return None

    candidates = [text]
    decoded = _decode_subscription_base64_text(text)
    if decoded and decoded not in candidates:
        candidates.append(decoded)

    for candidate in candidates:
        stripped = str(candidate or "").strip().lstrip("\ufeff")
        if not stripped or stripped[0] not in "[{":
            continue
        try:
            return load_subscription_json(stripped)
        except ValueError:
            continue
    return None


def _json_name_hint(obj: Dict[str, Any]) -> str:
    for key in ("remarks", "remark", "name", "ps", "title", "tag"):
        value = str(obj.get(key) or "").strip()
        if value:
            return value
    return ""


def _json_format(data):
    pending = [data]
    shapes = set()
    while pending:
        value = pending.pop()
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            outbounds = value.get("outbounds")
            if isinstance(outbounds, list):
                if any(isinstance(item, dict) and item.get("type") and not item.get("protocol") for item in outbounds):
                    shapes.add("sing-box")
                else:
                    shapes.add("xray")
            elif value.get("protocol") and isinstance(value.get("settings"), dict):
                shapes.add("xray-nodes")
            else:
                pending.extend(value[key] for key in _PROFILE_WRAPPERS if key in value)
    for kind in ("xray", "sing-box", "xray-nodes"):
        if kind in shapes:
            return kind
    if isinstance(data, dict) and _ROUTING_KEYS.intersection(key.lower() for key in data):
        return "routing-json"
    return "unknown"


def mihomo_yaml_format(config):
    if isinstance(config, list) and config and all(
        isinstance(node, dict) and isinstance(node.get("name"), str)
        and isinstance(node.get("type"), str) and "outbounds" not in node for node in config
    ):
        return "mihomo-nodes"
    if isinstance(config, dict):
        nodes = config.get("proxies")
        providers = config.get("proxy-providers")
        if (isinstance(nodes, list) and nodes) or (isinstance(providers, dict) and providers):
            if isinstance(config.get("proxy-groups"), list) or isinstance(config.get("rules"), list):
                return "mihomo"
        if isinstance(nodes, list):
            if nodes:
                return "mihomo-nodes"
        if not nodes and not providers and isinstance(config.get("rules"), list):
            return "mihomo-template" if isinstance(config.get("proxy-groups"), list) and config["proxy-groups"] else "routing-yaml"
        if isinstance(nodes, list):
            return "mihomo-nodes"
    return "unknown"


def load_subscription_yaml(content):
    import yaml

    class LimitedLoader(yaml.SafeLoader):
        depth = aliases = nodes = 0

        def get_single_data(self):
            root = self.get_single_node()
            if root is None:
                return None
            sizes = {}
            active = set()

            def expanded_size(node, depth):
                if depth > 64 or node in active:
                    raise SourceError("source_depth", "В YAML обнаружена циклическая или глубокая ссылка.")
                if node in sizes:
                    size, height = sizes[node]
                    if depth + height > 64:
                        raise SourceError("source_depth", "В YAML слишком много уровней вложенности.")
                    return size, height
                active.add(node)
                if isinstance(node, yaml.MappingNode):
                    children = (item for pair in node.value for item in pair)
                elif isinstance(node, yaml.SequenceNode):
                    children = iter(node.value)
                else:
                    children = ()
                size, height = 1, 0
                for child in children:
                    child_size, child_height = expanded_size(child, depth + 1)
                    size += child_size
                    height = max(height, child_height + 1)
                    if size > 150_000:
                        raise SourceError("source_depth", "В YAML слишком много элементов после подстановки ссылок.")
                active.remove(node)
                sizes[node] = size, height
                return size, height

            expanded_size(root, 0)
            return self.construct_document(root)

        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                self.aliases += 1
            self.nodes += 1
            self.depth += 1
            if self.depth > 64 or self.aliases > 256 or self.nodes > 150_000:
                raise SourceError("source_depth", "В YAML слишком много ссылок или уровней вложенности.")
            try:
                return super().compose_node(parent, index)
            finally:
                self.depth -= 1

        def flatten_mapping(self, node):
            active = getattr(self, "_active_mappings", set())
            self._active_mappings = active
            if node in active:
                raise SourceError("source_depth", "В YAML обнаружена циклическая ссылка.")
            active.add(node)
            try:
                super().flatten_mapping(node)
                self.mapping_items = getattr(self, "mapping_items", 0) + len(node.value)
                if self.mapping_items > 100_000:
                    raise SourceError("source_depth", "В YAML слишком много элементов после подстановки ссылок.")
            finally:
                active.remove(node)

    return yaml.load(content, Loader=LimitedLoader)


def _format(text):
    trimmed = text.lstrip("\ufeff\r\n\t ")
    html_head = trimmed
    while html_head.startswith("<!--"):
        _, end, html_head = html_head.partition("-->")
        if not end:
            break
        html_head = html_head.lstrip()
    if _HTML.match(html_head):
        return "html"
    meaningful = trimmed.strip()
    if meaningful.startswith(("-----BEGIN AGE ENCRYPTED FILE-----", "age-encryption.org/v1")):
        return "age"
    if _ROUTING_LINK.match(meaningful) and all(
        _ROUTING_LINK.match(line.strip()) for line in meaningful.splitlines() if line.strip()
    ):
        return "routing-link"
    if meaningful.startswith(("{", "[")):
        try:
            data = load_subscription_json(meaningful)
        except json.JSONDecodeError:
            # A flow-style YAML mapping can also begin with a brace.
            pass
        except SourceError:
            raise
        except ValueError:
            return "unknown"
        else:
            kind = mihomo_yaml_format(data)
            return _json_format(data) if kind == "unknown" else kind
    if any(line.strip().lower().startswith(SUPPORTED_SCHEMES) for line in meaningful.splitlines()):
        return "share-links"
    if ":" in meaningful:
        import yaml
        try:
            kind = mihomo_yaml_format(load_subscription_yaml(text))
        except SourceError as exc:
            exc.hint = _DEPTH_HINT
            raise
        except (yaml.YAMLError, ValueError):
            kind = "unknown"
        if kind != "unknown":
            return kind
    return "unknown"


def describe_source(body, *, url="", headers=None, max_bytes=MAX_PROFILE_SOURCE_BYTES):
    if len(body) > max_bytes or len(body.encode("utf-8")) > max_bytes:
        raise SourceError(_LIMIT_ERROR, "Подписка превышает разрешённый размер.", status=413)
    response = {key.lower(): str(value).strip() for key, value in (headers or {}).items()}
    for alias, key in _METADATA_ALIASES.items():
        if response.get(alias):
            response.setdefault(key, response[alias])
    content_type = response.get("content-type", "").lower()
    content = body
    metadata, payload = _body_header(content)
    kind = "html" if "text/html" in content_type and payload.lstrip("\ufeff\r\n\t ").startswith("<") else _format(payload)
    if kind == "unknown":
        envelope = payload.strip().lstrip("\ufeff")
        if envelope.lower().startswith("base64:"):
            envelope = envelope[7:]
        decoded = _decode_base64(envelope, max_bytes)
        if decoded:
            decoded_metadata, decoded_payload = _body_header(decoded)
            decoded_kind = _format(decoded_payload)
            if decoded_kind != "unknown":
                kind, content, payload = decoded_kind, decoded, decoded_payload
                metadata = {**decoded_metadata, **metadata}
    if kind in {"xray", "xray-nodes", "sing-box", "routing-json"}:
        content = payload
    if kind == "unknown" and "text/html" in content_type:
        kind = "html"
    metadata.update({key: response[key] for key in _METADATA_KEYS if key in response and 0 < len(response[key]) <= 8192})
    warnings = []
    for key, value in list(metadata.items()):
        if value.lower().startswith("base64:"):
            value = _decode_base64(value[7:], 8192)
        if value and all(ord(char) >= 32 and ord(char) != 127 for char in value):
            metadata[key] = value
        else:
            metadata.pop(key)
            warnings.append("Пропущено некорректное поле " + key + ".")
    try:
        parsed = urlsplit(url)
        origin = parsed.hostname if parsed.scheme in {"https", "http"} else parsed.scheme
    except ValueError:
        origin = ""
    return SubscriptionSource(kind, content, origin or "text", metadata, warnings)
