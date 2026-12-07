"""Parse subscription routing links and metadata for either engine."""

import hashlib
import re
from urllib.parse import parse_qs, unquote, urlsplit

from services.subscription_source import MAX_PROFILE_SOURCE_BYTES, SourceError, _decode_base64, describe_source

_LINK = re.compile(r"^(happ|incy|prizrak-box)://(template|routing|autorouting)/(add|onadd)(?:/(.+)|\?data=(.+))$", re.I)
_LINK_SCHEMES = r"(?:happ|incy|prizrak-box)://"
_BODY_LINK = re.compile(
    _LINK_SCHEMES + r"(?:template|routing|autorouting)/(?:add|onadd)(?:/|\?data=)\S+?"
    r"(?=;\s*" + _LINK_SCHEMES + r"|\s|$)", re.I,
)
def _error(message, hint=""):
    return SourceError("external_routing_invalid", message, field="url", hint=hint)


def parse_link(value):
    main, _, fragment = value.strip().partition("#")
    match = _LINK.fullmatch(main)
    if not match:
        raise _error("Неподдерживаемая ссылка на шаблон или маршрутизацию.")
    origin, category, action, path, query = match.groups()
    payload = path or query
    try:
        params = parse_qs(fragment, keep_blank_values=True, max_num_fields=32)
    except ValueError as exc:
        raise _error("Слишком много параметров внешней ссылки.") from exc
    refs = [payload if payload.lower().startswith("https://") else unquote(payload), *params.get("fallback", [])]
    if len(refs) > 6:
        raise _error("Допускается до пяти резервных адресов.")
    interval = params.get("update-interval", [""])[0]
    if interval and (not re.fullmatch(r"[0-9]{1,4}", interval) or int(interval) > 8760):
        raise _error("Интервал внешнего источника должен быть от 0 до 8760 часов.")
    try:
        primary_scheme = urlsplit(refs[0].removeprefix("base64:")).scheme
    except ValueError as exc:
        raise _error("Некорректный адрес внешнего источника.") from exc
    if category.lower() == "autorouting" or primary_scheme:
        _https(refs[0])
    for ref in refs[1:]:
        _https(ref)
    return {"origin": origin.lower(), "kind": category.lower(), "onadd": action.lower() == "onadd",
            "refs": refs, "name": params.get("name", [""])[0][:200], "interval": interval}


def proposals(source):
    for field in ("prizrak-routing", "routing"):
        if source.metadata.get(field):
            return field, _links(source.metadata[field])
    return "body", _links(source.content)


def proposal_fingerprint(source):
    field, links = proposals(source)
    if not links:
        return ""
    return hashlib.sha256(repr((field, links, recommendations(source))).encode("utf-8")).hexdigest()


def _links(text):
    return list(dict.fromkeys(link.removesuffix(";") for link in _BODY_LINK.findall(text)))[:10]


def public_proposal(link):
    try:
        spec = parse_link(link)
        label = spec["name"] or urlsplit(spec["refs"][0]).hostname or spec["origin"]
        return {"name": label, "kind": "template" if spec["kind"] == "template" else "routing"}
    except (SourceError, ValueError):
        return {"name": "Некорректная ссылка", "kind": "routing"}


def recommendations(source):
    values = {}
    for part in source.metadata.get("prizrak-routing-override", "").split(";"):
        key, _, value = part.strip().lower().partition("=")
        allowed = {"keys": {"true", "false"}, "templates": {"true", "false"},
                   "rule": {"true", "false", "subonly", "onlyadding"}}
        if value.strip() in allowed.get(key.strip(), {}):
            values[key.strip()] = value.strip()
    return values


def _https(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme == "https" and parts.hostname and parts.username is None and not parts.fragment
                and parts.port != 0 and not any(ord(char) <= 32 or ord(char) == 127 for char in value)):
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise _error("Укажите HTTPS-адрес ресурса без учётных данных.")


def resolve_link(link, fetch, *, template_validator=None):
    spec = parse_link(link)
    errors = []
    for index, ref in enumerate(spec["refs"]):
        try:
            parsed = urlsplit(ref.removeprefix("base64:"))
            if parsed.scheme == "https" and parsed.hostname:
                text, headers = fetch(ref)
                host = parsed.hostname
            elif not parsed.scheme and index == 0:
                text = _decode_base64(ref.removeprefix("base64:"), MAX_PROFILE_SOURCE_BYTES)
                if text is None:
                    raise _error("Неверное содержимое Base64.")
                headers, host = {}, ""
            else:
                raise _error("Для внешнего источника требуется HTTPS.")
            source = describe_source(text, headers=headers)
            expected = {"mihomo-template", "mihomo"} if spec["kind"] == "template" else {"routing-json"}
            if source.format not in expected:
                raise _error("Содержимое источника не соответствует типу ссылки.")
            if spec["kind"] == "template" and template_validator is not None:
                template_validator(source.content)
            return source, {**spec, "host": host, "fallback": host if index else "", "last_error": " · ".join(errors),
                            "header_interval": headers.get("template-update-interval", "")}
        except (SourceError, OSError, ValueError) as exc:
            message = str(exc) if isinstance(exc, SourceError) else "Ошибка получения внешнего источника"
            errors.append(message)
    raise _error("Не удалось открыть внешний источник.", " · ".join(errors))
