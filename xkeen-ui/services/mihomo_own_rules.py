"""Build and recover profile-owned rules without changing a downloaded source."""

import hashlib
import ipaddress
import json
import re
import uuid

import yaml

from services.subscription_source import SourceError, load_subscription_yaml


MARKER = "# xkeen-own-rules-v1 "
ACTIONS = ("DIRECT", "REJECT", "REJECT-DROP", "PASS")
MATCH_TYPES = ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "RULE-SET")
_LOCAL_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10",
))
_LOCAL_MATCHES = {
    ("domain-suffix", "lan"), ("domain-suffix", "local"), ("domain", "localhost"),
    ("rule-set", "private@domain"), ("geosite", "private"), ("geoip", "private"), ("geoip", "lan"),
}


def _reserved_local(rule):
    parts = [part.strip().casefold() for part in rule.split(",")]
    if len(parts) < 3 or parts[2] != "direct":
        return False
    kind, value = parts[:2]
    if kind not in ("ip-cidr", "ip-cidr6"):
        return (kind, value) in _LOCAL_MATCHES
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return False
    return any(network.version == local.version and network.subnet_of(local) for local in _LOCAL_NETWORKS)


class RuleConflict(SourceError):
    def __init__(self, item, missing, available):
        super().__init__("own_rule_conflict",
                         f"Правило «{item['value']}» ссылается на отсутствующую цель «{missing}».",
                         field="rules", hint="Перепривяжите правило или явно отключите его.", status=409)
        self.details = {"id": item["id"], "message": str(self),
                        "targets": available["targets"], "providers": available["providers"]}


def _digest(rules):
    return hashlib.sha256(json.dumps(rules, ensure_ascii=False).encode()).hexdigest()


def _conflict(message):
    return SourceError("own_rule_invalid", message, field="rules")


def _config(content):
    try:
        config = load_subscription_yaml(content)
    except yaml.YAMLError as exc:
        raise _conflict("В конфигурации Mihomo ошибка YAML.") from exc
    if not isinstance(config, dict):
        raise _conflict("Ожидалась конфигурация Mihomo.")
    return config


def _rule_list(config):
    rules = config.get("rules")
    if rules is None:
        return []
    if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
        raise _conflict("Раздел rules должен быть списком правил Mihomo.")
    return list(rules)


def _replace_rules(content, rules):
    tree = yaml.compose(content)
    entries = [(key, value) for key, value in tree.value if key.value == "rules"]
    if not entries:
        index = tree.end_mark.index
        if tree.flow_style:
            index -= 1
            section = (", " if tree.value else "") + "rules: " + json.dumps(rules, ensure_ascii=False)
            return content[:index] + section + content[index:]
        section = yaml.safe_dump({"rules": rules}, allow_unicode=True, width=10**9)
        return content[:index].rstrip() + "\n" + section + content[index:]
    if len(entries) != 1:
        raise _conflict("В конфигурации должен быть один раздел rules.")
    key, value = entries[0]
    # Replace just the value, leaving the rest of the provider YAML intact.
    colon = content.find(":", key.end_mark.index, value.start_mark.index + 1)
    if colon < 0:
        raise _conflict("Разверните ссылку YAML в разделе rules.")
    end = value.end_mark.index
    encoded = json.dumps(rules, ensure_ascii=False)
    if not tree.flow_style and (end == len(content) or value.end_mark.column == 0):
        encoded += "\n"
    updated = content[:colon + 1] + " " + encoded + content[end:]
    before, after = _config(content), _config(updated)
    before["rules"] = rules
    if before != after:
        raise _conflict("Раздел rules связан с другими секциями YAML.")
    return updated


def edited_error():
    return SourceError("profile_edited", "Профиль изменён вручную.", status=409,
                       hint="Сохраните текущий YAML как локальную копию.")


def without_marker(content):
    while content.startswith(MARKER):
        content = content.partition("\n")[2]
    return content


def read(content):
    header = content.split("\n", 1)[0]
    if not header.startswith(MARKER):
        return content, []
    try:
        record = json.loads(header[len(MARKER):])
        effective = _rule_list(_config(content))
        rules = list(effective)
        for offset, count in reversed(record["insertions"]):
            if offset < 0 or count < 1 or offset + count > len(rules):
                raise ValueError
            del rules[offset:offset + count]
        items = record["items"]
        if (_digest(effective) != record["effective"] or _digest(rules) != record["base"]
                or not items or normalize(items) != items):
            raise ValueError
        clean = content[len(header) + 1:]
        if record["insertions"]:
            clean = _replace_rules(clean, rules)
        if _assemble(_config(clean), items)[0] != effective:
            raise ValueError
    except (TypeError, ValueError, KeyError) as exc:
        raise edited_error() from exc
    return clean, items


def _choices(config):
    targets = set()
    for section in ("proxies", "proxy-groups"):
        entries = config.get(section)
        if isinstance(entries, list):
            targets.update(item["name"] for item in entries
                           if isinstance(item, dict) and isinstance(item.get("name"), str))
    providers = config.get("rule-providers")
    return {"targets": [*ACTIONS, *sorted(targets.difference(ACTIONS))],
            "providers": sorted(name for name in providers if isinstance(name, str)) if isinstance(providers, dict) else []}


def choices(content):
    return {"types": MATCH_TYPES, **_choices(_config(content))}


def normalize(items, previous=(), *, allow_disable=False):
    if not isinstance(items, list) or len(items) > 128:
        raise _conflict("Укажите до 128 собственных правил.")
    result, ids = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise _conflict("Каждое правило должно быть объектом.")
        key = item.get("id") or uuid.uuid4().hex
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key) or key in ids:
            raise _conflict("Недопустимый идентификатор правила.")
        ids.add(key)
        kind, argument, target = (item.get(field) for field in ("type", "value", "target"))
        if kind not in MATCH_TYPES or not all(
            isinstance(field, str) and 0 < len(field.strip()) <= 256 and not re.search(r"[,\r\n\x00-\x1f]", field)
            for field in (argument, target)
        ):
            raise _conflict("Проверьте тип, значение и действие правила.")
        if kind in ("IP-CIDR", "IP-CIDR6"):
            try:
                network = ipaddress.ip_network(argument.strip(), strict=False)
                if network.version != (6 if kind == "IP-CIDR6" else 4):
                    raise ValueError
                argument = str(network)
            except ValueError as exc:
                raise _conflict("Укажите IP-сеть в формате CIDR.") from exc
        placement = item.get("placement", "before-provider")
        if placement not in ("before-provider", "before-final"):
            raise _conflict("Выберите место правила в списке.")
        if item.get("override_local") is True and placement != "before-provider":
            raise _conflict("Для переопределения локальных маршрутов выберите размещение до правил провайдера.")
        result.append(dict(id=key, type=kind, value=argument.strip(), target=target.strip(),
                           enabled=item.get("enabled", True) is True, placement=placement,
                           override_local=item.get("override_local") is True))
    by_id = {item["id"]: item for item in result if item["enabled"]}
    if not allow_disable and any(
        old["enabled"] and old["target"] not in ("DIRECT", "PASS") and
        (old["id"] not in by_id or by_id[old["id"]]["target"] in ("DIRECT", "PASS"))
        for old in previous
    ):
        raise SourceError("own_rule_disable_confirmation",
                          "Подтвердите отключение правила, которое блокирует трафик или направляет его через VPN.",
                          field="rules", status=409)
    return result


def apply(content, items):
    if not items:
        return content
    config = _config(content)
    base = _rule_list(config)
    rules, insertions = _assemble(config, items)
    record = {"items": items, "insertions": insertions, "base": _digest(base), "effective": _digest(rules)}
    output = _replace_rules(content, rules) if insertions else content
    return MARKER + json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n" + output


def check_references(items, available):
    for item in items:
        if not item["enabled"]:
            continue
        if item["target"] not in available["targets"]:
            raise RuleConflict(item, item["target"], available)
        if item["type"] == "RULE-SET" and item["value"] not in available["providers"]:
            raise RuleConflict(item, item["value"], available)


def _assemble(config, items):
    available = _choices(config)
    rules = _rule_list(config)
    if any(item["enabled"] for item in items) and str(config.get("mode", "rule")).lower() != "rule":
        raise _conflict("Свои правила требуют режима rule в профиле.")
    check_references(items, available)
    early, before, late = [], [], []
    for item in items:
        if not item["enabled"]:
            continue
        target, kind, argument = item["target"], item["type"], item["value"]
        rule = f"{kind},{argument},{target}" + (",no-resolve" if kind in ("IP-CIDR", "IP-CIDR6") else "")
        bucket = early if item["override_local"] else before if item["placement"] == "before-provider" else late
        bucket.append(rule)
    insertions = []
    final = next((i for i, rule in enumerate(rules) if rule.split(",", 1)[0].strip().upper() == "MATCH"), len(rules))
    reserved = max((i + 1 for i, rule in enumerate(rules[:final]) if _reserved_local(rule)), default=0)
    for offset, bucket in ((0, early), (reserved, before), (final, late)):
        if bucket:
            start = offset + sum(count for _, count in insertions)
            rules[start:start] = bucket
            insertions.append([start, len(bucket)])
    return rules, insertions
