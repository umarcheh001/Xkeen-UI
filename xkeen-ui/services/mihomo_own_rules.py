"""Build and recover profile-owned rules without changing a downloaded source."""

import hashlib
import ipaddress
import json
import re
import subprocess
import uuid
from pathlib import Path

import yaml

from services.subscription_source import SourceError, load_subscription_yaml


_LEGACY_MARKER = "# xkeen-own-rules-v1 "
_MARKER = "# xkeen-own-rules-v2 "
ACTIONS = ("DIRECT", "REJECT", "REJECT-DROP", "PASS")
MATCH_TYPES = (
    "DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DOMAIN-REGEX", "GEOSITE", "GEOIP",
    "IP-CIDR", "IP-CIDR6", "IP-SUFFIX", "IP-ASN", "SRC-IP-CIDR", "SRC-IP-CIDR6",
    "SRC-IP-SUFFIX", "SRC-IP-ASN", "SRC-PORT", "DST-PORT", "IN-PORT", "IN-TYPE",
    "IN-USER", "IN-NAME", "NETWORK", "DSCP", "UID", "RULE-SET", "SUB-RULE",
    "AND", "OR", "NOT",
)
LEGACY_MATCH_TYPES = ("PROCESS-NAME", "PROCESS-NAME-REGEX", "PROCESS-PATH", "PROCESS-PATH-REGEX")
ALL_MATCH_TYPES = (*MATCH_TYPES, *LEGACY_MATCH_TYPES)
PROVIDER_ITEM_TYPE = "PROXY-PROVIDER"
GROUP_ITEM_TYPE = "PROXY-GROUP"
PROVIDER_FILTER_KEYS = ("filter", "exclude-filter", "exclude-type")
PROVIDER_NODE_LIMIT = 512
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
        if item["type"] == GROUP_ITEM_TYPE:
            message = f"Селектор «{missing}» недоступен для Smart-группы «{item['value']}»."
            hint = "Выберите другой селектор или уберите привязку Smart-группы."
        else:
            message = f"Правило «{item['value']}» ссылается на отсутствующую цель «{missing}»."
            hint = "Перепривяжите правило или явно отключите его."
        super().__init__("own_rule_conflict", message, field="rules", hint=hint, status=409)
        self.details = {"id": item["id"], "message": str(self),
                        "targets": available["targets"], "providers": available["providers"],
                        "target_types": available.get("target_types", {}),
                        "proxy_providers": available.get("proxy_providers", [])}


def _legacy_digest(rules):
    return hashlib.sha256(json.dumps(rules, ensure_ascii=False).encode()).hexdigest()


def _record_json(value, *, sort_keys=False):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys)
    return encoded.replace("\x85", r"\u0085").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029")


def _compact_digest(value):
    return hashlib.blake2s(_record_json(value, sort_keys=True).encode(), digest_size=12).hexdigest()


def _provider_filters(spec):
    return {key: spec[key] for key in PROVIDER_FILTER_KEYS if key in spec}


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


def _patch_provider_filters(content, mapping, before, after):
    """Patch scalar fields without rewriting provider nodes."""
    edits = []
    for name_key, spec in mapping.value:
        name = name_key.value
        previous = _provider_filters(before[name])
        current = _provider_filters(after[name])
        if previous == current:
            continue
        if not isinstance(spec, yaml.MappingNode) or spec.start_mark.index < name_key.end_mark.index:
            return None
        if spec.flow_style:
            if spec.start_mark.line != spec.end_mark.line or any(
                value.start_mark.index < key.end_mark.index for key, value in spec.value
            ):
                return None
            # Retain the original spelling of unrelated entries, including inline payloads.
            fields = {
                key.value: content[key.start_mark.index:value.end_mark.index]
                for key, value in spec.value if key.value not in previous or key.value in current
            }
            for field, value in current.items():
                if field not in previous or previous[field] != value:
                    scalar = yaml.safe_dump({field: value}, allow_unicode=True, width=10**9, default_flow_style=True).strip()
                    fields[field] = scalar[1:-1]
            edits.append((spec.start_mark.index, spec.end_mark.index, "{" + ", ".join(fields.values()) + "}"))
            continue
        fields = {key.value: (key, value) for key, value in spec.value}
        for field in previous:
            if field in current and previous[field] == current[field]:
                continue
            if field not in fields:
                return None
            key, node = fields[field]
            if node.start_mark.index < key.end_mark.index or node.end_mark.line != key.start_mark.line:
                return None
            if field in current:
                scalar = yaml.safe_dump({field: current[field]}, allow_unicode=True, width=10**9).rstrip("\n")
                edits.append((key.start_mark.index, node.end_mark.index, scalar))
            else:
                start = key.start_mark.index - key.start_mark.column
                end = content.find("\n", node.end_mark.index)
                edits.append((start, end + 1 if end != -1 else len(content), ""))
        added = {field: value for field, value in current.items() if field not in previous}
        if added:
            first = spec.value[0][0].start_mark
            start = first.index - first.column
            encoded = yaml.safe_dump(added, allow_unicode=True, width=10**9, sort_keys=False)
            edits.append((start, start, "".join(" " * first.column + line for line in encoded.splitlines(keepends=True))))
    for start, end, replacement in sorted(edits, reverse=True):
        content = content[:start] + replacement + content[end:]
    return content


def _replace_proxy_providers(content, providers):
    """Replace only the top-level proxy-providers value, preserving other YAML."""
    tree = yaml.compose(content)
    if tree is None or not isinstance(tree, yaml.MappingNode):
        raise _conflict("Ожидалась конфигурация Mihomo.")
    entries = [(key, value) for key, value in tree.value if key.value == "proxy-providers"]
    if not entries:
        raise _conflict("В конфигурации нет раздела proxy-providers.")
    if len(entries) != 1:
        raise _conflict("В конфигурации должен быть один раздел proxy-providers.")
    key, value = entries[0]
    before = _config(content)
    if isinstance(value, yaml.MappingNode):
        updated = _patch_provider_filters(content, value, before["proxy-providers"], providers)
        if updated is not None:
            try:
                if _config(updated) == {**before, "proxy-providers": providers}:
                    return updated
            except SourceError:
                pass
    colon = content.find(":", key.end_mark.index, value.start_mark.index + 1)
    if colon < 0:
        raise _conflict("Разверните ссылку YAML в разделе proxy-providers.")
    encoded = yaml.safe_dump(providers, allow_unicode=True, sort_keys=False, default_flow_style=False).rstrip()
    updated = content[:colon + 1] + "\n" + "\n".join(
        "  " + line if line else line for line in encoded.splitlines()
    ) + "\n" + content[value.end_mark.index:]
    after = _config(updated)
    before.pop("proxy-providers", None)
    after.pop("proxy-providers", None)
    if before != after:
        raise _conflict("Раздел proxy-providers связан с другими секциями YAML.")
    return updated


def _replace_proxy_groups(content, groups):
    tree = yaml.compose(content)
    if tree is None or not isinstance(tree, yaml.MappingNode):
        raise _conflict("Ожидалась конфигурация Mihomo.")
    entries = [(key, value) for key, value in tree.value if key.value == "proxy-groups"]
    encoded = yaml.safe_dump(groups, allow_unicode=True, sort_keys=False, default_flow_style=False).rstrip()
    if not entries:
        return content.rstrip() + "\nproxy-groups:\n" + "\n".join("  " + line for line in encoded.splitlines()) + "\n"
    if len(entries) != 1:
        raise _conflict("В конфигурации должен быть один раздел proxy-groups.")
    key, value = entries[0]
    colon = content.find(":", key.end_mark.index, value.start_mark.index + 1)
    if colon < 0:
        raise _conflict("Разверните ссылку YAML в разделе proxy-groups.")
    updated = content[:colon + 1] + "\n" + "\n".join("  " + line for line in encoded.splitlines()) + "\n" + content[value.end_mark.index:]
    before, after = _config(content), _config(updated)
    before.pop("proxy-groups", None)
    after.pop("proxy-groups", None)
    if before != after:
        raise _conflict("Раздел proxy-groups связан с другими секциями YAML.")
    return updated


def remove_proxy_group_references(content, names):
    """Remove deleted panel groups from selector member lists in the YAML."""

    names = {str(name) for name in names if str(name)}
    if not names:
        return content
    config = _config(content)
    groups = config.get("proxy-groups")
    if not isinstance(groups, list):
        return content
    updated = []
    changed = False
    for group in groups:
        if not isinstance(group, dict):
            updated.append(group)
            continue
        copy = dict(group)
        members = copy.get("proxies")
        if isinstance(members, list):
            filtered = [member for member in members if member not in names]
            changed = changed or filtered != members
            copy["proxies"] = filtered
        updated.append(copy)
    return _replace_proxy_groups(content, updated) if changed else content


def edited_error():
    return SourceError("profile_edited", "Профиль изменён вручную.", status=409,
                       hint="Сохраните текущий YAML как локальную копию.")


def has_marker(content):
    return content.startswith((_MARKER, _LEGACY_MARKER))


def has_legacy_marker(content):
    return content.startswith(_LEGACY_MARKER)


def without_marker(content):
    while has_marker(content):
        content = content.partition("\n")[2]
    return content


def _pack(content, rows):
    return "".join(_MARKER + _record_json(row) + "\n" for row in rows) + content


def _unpack(content):
    rows = []
    try:
        while content.startswith(_MARKER):
            line, _, content = content.partition("\n")
            row = json.loads(line[len(_MARKER):])
            if not isinstance(row, dict):
                raise ValueError
            rows.append(row)
    except ValueError as exc:
        raise edited_error() from exc
    return content, rows


def records_path(path):
    return path.with_suffix(".own-rules.json")


def load_records(path):
    try:
        rows = json.loads(records_path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError as exc:
        raise edited_error() from exc
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise edited_error()
    return rows


def save_records(path, rows):
    from services.io.atomic import _atomic_write_json

    if rows:
        _atomic_write_json(str(records_path(path)), rows, mode=0o600)
    else:
        records_path(path).unlink(missing_ok=True)


def read_profile(path, content, *, allow_edits=False):
    rows = None if has_marker(content) else load_records(path)
    return read(content, rows=rows, allow_edits=allow_edits)


def export_profile(path, content, *, require_rules=False):
    """Attach editable rule data to an explicit portable export."""
    effective = without_marker(content)
    try:
        clean, items = read_profile(path, content, allow_edits=True)
        if not items:
            return effective
        base, current = _config(clean), _config(effective)
        _, insertions = _assemble(base, items)
        return _pack(effective, _records(base, current, items, insertions))
    except SourceError:
        if require_rules:
            raise
        # Keep the effective YAML downloadable when editable rules cannot be reconstructed.
        return effective


def storage_parts(content):
    """Split portable rule data from the effective Mihomo configuration."""
    if content.startswith(_MARKER):
        return _unpack(content)
    if has_legacy_marker(content):
        clean, items = _read_legacy(content)
        effective = without_marker(content)
        config = _config(effective)
        legacy = json.loads(content.partition("\n")[0][len(_LEGACY_MARKER):])
        return effective, _records(_config(clean), config, items, legacy["insertions"])
    return content, None


def write_profile(path, content, *, rows=None):
    """Write the effective configuration, keeping panel data out of the YAML."""
    from services.io.atomic import _atomic_write_text

    content, embedded = storage_parts(content)
    rows = embedded if rows is None else rows
    if rows is None:
        _atomic_write_text(str(path), content)
        return
    previous = load_records(path)
    save_records(path, rows or [])
    try:
        _atomic_write_text(str(path), content)
    except Exception:
        save_records(path, previous)
        raise


def _remove_insertions(effective, insertions):
    rules = list(effective)
    for offset, count in reversed(insertions):
        if offset < 0 or count < 1 or offset + count > len(rules):
            raise ValueError
        del rules[offset:offset + count]
    return rules


def _read_legacy(content):
    header, _, clean = content.partition("\n")
    try:
        record = json.loads(header[len(_LEGACY_MARKER):])
        config = _config(clean)
        effective = _rule_list(config)
        rules = _remove_insertions(effective, record["insertions"])
        items = record["items"]
        if (_legacy_digest(effective) != record["effective"] or _legacy_digest(rules) != record["base"]
                or not items or normalize(items) != items):
            raise ValueError
        if record["insertions"]:
            clean = _replace_rules(clean, rules)
        provider_items = [item for item in items if item.get("type") == PROVIDER_ITEM_TYPE]
        group_items = [item for item in items if item.get("type") == GROUP_ITEM_TYPE]
        provider_base = record.get("provider_base") or {}
        provider_effective = record.get("provider_effective") or {}
        if provider_items:
            current_providers = dict(config.get("proxy-providers") or {})
            for item in provider_items:
                name = item["value"]
                spec = dict(current_providers[name])
                # Export and backup may turn a file provider into an inline snapshot.
                for key in PROVIDER_FILTER_KEYS:
                    if spec.get(key) != provider_effective[name].get(key):
                        raise ValueError
                    spec.pop(key, None)
                    if key in provider_base[name]:
                        spec[key] = provider_base[name][key]
                current_providers[name] = spec
            clean = _replace_proxy_providers(clean, current_providers)
        if group_items:
            group_base = record.get("group_base") or []
            group_effective = record.get("group_effective") or []
            if (_config(clean).get("proxy-groups") or []) != group_effective:
                raise ValueError
            clean = _replace_proxy_groups(clean, group_base)
        if _assemble({**config, "rules": rules}, items)[0] != effective:
            raise ValueError
    except (TypeError, ValueError, KeyError) as exc:
        raise edited_error() from exc
    return clean, items


def _read_compact(content, rows, *, allow_edits=False):
    """Recover editable items from the YAML and the overrides needed to undo them."""
    try:
        summary, rows = (rows[0], rows[1:]) if "id" not in rows[0] else ({}, rows)
        if not rows or has_marker(content):
            raise ValueError

        config = _config(content)
        effective = _rule_list(config)
        insertions = summary.get("insertions", [])
        if insertions and _compact_digest(effective) != summary["rules"]:
            if not allow_edits:
                raise ValueError
            managed = [_route_text(row) for row in rows if row.get("type") in ALL_MATCH_TYPES and row.get("enabled", True)]
            if len(managed) != len(set(managed)) or any(effective.count(rule) != 1 for rule in managed):
                raise ValueError
            rules = [rule for rule in effective if rule not in managed]
        else:
            rules = _remove_insertions(effective, insertions)
        clean = _replace_rules(content, rules) if insertions else content

        group_names = [row["value"] for row in rows if row.get("type") == GROUP_ITEM_TYPE]
        groups = {}
        groups_changed = False
        if group_names:
            current_groups = config.get("proxy-groups") or []
            current_names = {
                group.get("name") for group in current_groups
                if isinstance(group, dict) and isinstance(group.get("name"), str)
            }
            missing_names = set(group_names).difference(current_names)
            if missing_names:
                if not allow_edits:
                    raise ValueError
                rows = [
                    row for row in rows
                    if not (row.get("type") == GROUP_ITEM_TYPE and row.get("value") in missing_names)
                ]
                group_names = [name for name in group_names if name not in missing_names]
                current_groups = [dict(group) for group in current_groups if isinstance(group, dict)]
                groups_sanitized = False
                for group in current_groups:
                    members = group.get("proxies")
                    if isinstance(members, list):
                        filtered = [name for name in members if name not in missing_names]
                        groups_sanitized = groups_sanitized or filtered != members
                        group["proxies"] = filtered
                config["proxy-groups"] = current_groups
                if groups_sanitized:
                    clean = _replace_proxy_groups(clean, current_groups)
                groups_changed = True
            if not group_names:
                current_groups = []
            base = [dict(group) for group in current_groups if group.get("name") not in group_names]
            owned = [group for group in current_groups if group.get("name") in group_names]
            if len(owned) != len(group_names) or {group["name"] for group in owned} != set(group_names):
                raise ValueError
            groups = {group["name"]: group for group in owned}
            if group_names and "managed_groups" in summary and not groups_changed:
                groups_changed = _compact_digest(groups) != summary["managed_groups"]
            elif group_names and not groups_changed:
                groups_changed = _compact_digest(current_groups) != summary["groups"]
            if groups_changed and not allow_edits:
                raise ValueError
            selectors = {group["name"]: group for group in base if group.get("type") == "select"}
            for row in rows:
                if row.get("type") == GROUP_ITEM_TYPE and row.get("target"):
                    selector = selectors[row["target"]]
                    members = selector["proxies"]
                    if not isinstance(members, list) or members.count(row["value"]) != 1:
                        raise ValueError
                    selector["proxies"] = [name for name in members if name != row["value"]]
            for name, had_key in summary.get("selector_proxies", {}).items():
                if selectors[name]["proxies"]:
                    continue
                if had_key:
                    selectors[name]["proxies"] = None
                else:
                    del selectors[name]["proxies"]
            clean = _replace_proxy_groups(clean, base)

        providers = dict(config.get("proxy-providers") or {})
        items = []
        for row in rows:
            if "type" not in row:
                name = row["provider"]
                spec = providers[name]
                filters = _provider_filters(spec)
                before = row.get("before", {})
                if ((not allow_edits and _compact_digest(filters) != row["check"]) or not isinstance(before, dict)
                        or before.keys() - set(PROVIDER_FILTER_KEYS)):
                    raise ValueError
                if before != filters:
                    providers[name] = {key: value for key, value in spec.items() if key not in PROVIDER_FILTER_KEYS}
                    providers[name].update(before)
                items.append(dict(id=row["id"], type=PROVIDER_ITEM_TYPE, value=name, **filters))
            elif row["type"] == GROUP_ITEM_TYPE:
                group = groups[row["value"]]
                items.append({**row, **{key: group[key] for key in ("url", "interval", "tolerance", "uselightgbm")
                                        if key in group}})
            else:
                items.append(row)
        if providers != (config.get("proxy-providers") or {}):
            clean = _replace_proxy_providers(clean, providers)
        if any(not item.get("id") for item in items):
            raise ValueError
        normalized = normalize(items)
        if len(normalized) != len(items):
            raise ValueError
        items = normalized
        rendered_rules, rendered_insertions = _assemble({**config, "rules": rules}, items)
        if rendered_rules != effective or (not allow_edits and rendered_insertions != insertions):
            raise ValueError
        if groups_changed:
            available = _choices(config)
            node_index = {node["name"]: node for node in available["proxy_nodes"]}
            if any(_smart_group(item, config, node_index) != groups[item["value"]]
                   for item in items if item["type"] == GROUP_ITEM_TYPE):
                raise ValueError
    except (TypeError, ValueError, KeyError) as exc:
        raise edited_error() from exc
    return clean, items


def read(content, *, rows=None, allow_edits=False):
    if content.startswith(_MARKER):
        return _read_compact(*_unpack(content), allow_edits=allow_edits)
    if has_legacy_marker(content):
        return _read_legacy(content)
    if rows:
        return _read_compact(content, rows, allow_edits=allow_edits)
    return content, []


def _provider_nodes(config, root=None):
    providers = config.get("proxy-providers")
    if not isinstance(providers, dict):
        return {}
    if root is None:
        try:
            from services import mihomo_runtime as runtime
            root = runtime.MIHOMO_ROOT
        except Exception:
            root = "/opt/etc/mihomo"
    root_path = Path(root).expanduser().resolve()
    result = {}

    def add(provider_name, payload):
        rows = payload.get("proxies") if isinstance(payload, dict) else payload
        if isinstance(rows, str):
            try:
                rows = yaml.safe_load(rows)
            except yaml.YAMLError:
                rows = []
            rows = rows.get("proxies") if isinstance(rows, dict) else rows
        if not isinstance(rows, list):
            return
        output = []
        for raw in rows[:PROVIDER_NODE_LIMIT]:
            if isinstance(raw, dict) and isinstance(raw.get("name"), str) and raw["name"].strip():
                output.append({
                    "name": raw["name"].strip(),
                    "type": str(raw.get("type") or "").strip(),
                    "server": str(raw.get("server") or "").strip(),
                })
        if output:
            result[str(provider_name)] = output

    for name, spec in providers.items():
        if not isinstance(spec, dict):
            continue
        if isinstance(spec.get("payload"), (list, dict, str)):
            add(name, spec["payload"])
            continue
        raw_path = str(spec.get("path") or "").strip()
        if not raw_path:
            continue
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            path = root_path / path
        try:
            path = path.resolve(strict=True)
            path.relative_to(root_path)
            if path.stat().st_size > 4 * 1024 * 1024:
                continue
            add(name, yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        except (OSError, ValueError, yaml.YAMLError):
            continue
    return result


def smart_supported(state_dir):
    from services.core_profile_state import CoreProfileStateStore
    from services import mihomo_runtime as runtime

    installed = CoreProfileStateStore(str(state_dir or "/opt/etc/xkeen-ui")).get("mihomo")["installed_profile_id"]
    if installed:
        return installed in {"prizrak-core", "vernesong"}
    try:
        binary = runtime._mihomo_binary()
        if not binary:
            return False
        result = subprocess.run([binary, "-v"], capture_output=True, timeout=2, check=False)
        return b"prizrak" in (result.stdout + result.stderr).lower()
    except (OSError, subprocess.SubprocessError):
        return False


def _choices(config, *, root=None):
    targets = set()
    for section in ("proxies", "proxy-groups"):
        entries = config.get(section)
        if isinstance(entries, list):
            targets.update(item["name"] for item in entries
                           if isinstance(item, dict) and isinstance(item.get("name"), str))
    providers = config.get("rule-providers")
    proxy_providers = config.get("proxy-providers")
    provider_nodes = _provider_nodes(config, root)
    proxy_provider_rows = []
    if isinstance(proxy_providers, dict):
        for name, spec in proxy_providers.items():
            if isinstance(name, str) and isinstance(spec, dict):
                proxy_provider_rows.append({"name": name, "nodes": provider_nodes.get(name, []), **{
                    key: spec.get(key, "") if isinstance(spec.get(key, ""), str) else ""
                    for key in PROVIDER_FILTER_KEYS
                }})
    groups = config.get("proxy-groups")
    group_types = {
        item.get("name"): item.get("type") for item in groups or []
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    proxy_nodes = [
        {"name": item["name"], "type": item.get("type", ""), "server": item.get("server", ""), "provider": ""}
        for item in config.get("proxies") or []
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    ]
    for provider in proxy_provider_rows:
        proxy_nodes.extend({**node, "provider": provider["name"]} for node in provider.get("nodes", []))
    unique_nodes = []
    seen_nodes = set()
    for node in proxy_nodes:
        if node["name"] in seen_nodes:
            continue
        seen_nodes.add(node["name"])
        unique_nodes.append(node)
    return {"targets": [*ACTIONS, *sorted(targets.difference(ACTIONS))],
            "target_types": {name: group_types[name] for name in group_types if name in targets},
            "providers": sorted(name for name in providers if isinstance(name, str)) if isinstance(providers, dict) else [],
            "proxy_providers": sorted(proxy_provider_rows, key=lambda item: item["name"]),
            "proxy_nodes": unique_nodes}


def choices(content, *, root=None):
    return {"types": MATCH_TYPES, **_choices(_config(content), root=root)}


def discard_empty_provider_filters(content, items):
    if not any(item["type"] == PROVIDER_ITEM_TYPE and not any(item[key] for key in PROVIDER_FILTER_KEYS)
               for item in items):
        return items
    providers = _config(content).get("proxy-providers") or {}
    return [
        item for item in items
        if item["type"] != PROVIDER_ITEM_TYPE
        or any(item[key] for key in PROVIDER_FILTER_KEYS)
        or any(key in providers.get(item["value"], {}) for key in PROVIDER_FILTER_KEYS)
    ]


def normalize(items, previous=(), *, allow_disable=False):
    if not isinstance(items, list) or len(items) > 128:
        raise _conflict("Укажите до 128 собственных правил.")
    result, ids, provider_names, group_names = [], set(), set(), set()
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise _conflict("Каждое правило должно быть объектом.")
        kind, argument, target = (item.get(field) for field in ("type", "value", "target"))
        if kind in ALL_MATCH_TYPES and isinstance(argument, str) and not argument.strip():
            if "id" not in item:
                continue
            raise _conflict(f"Заполните значение правила {index} или удалите его.")
        key = item.get("id") or uuid.uuid4().hex
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key) or key in ids:
            raise _conflict("Недопустимый идентификатор правила.")
        ids.add(key)
        if kind == PROVIDER_ITEM_TYPE:
            fields = {key: item.get(key, "") for key in PROVIDER_FILTER_KEYS}
            if not isinstance(argument, str) or not argument.strip() or any(
                not isinstance(value, str) or len(value) > 512 or re.search(r"[\r\n\x00-\x1f]", value)
                for value in fields.values()
            ):
                raise _conflict("Проверьте имя и фильтры proxy-provider.")
            if argument.strip() in provider_names:
                raise _conflict("Для каждого proxy-provider укажите только один набор фильтров.")
            provider_names.add(argument.strip())
            result.append(dict(
                id=key, type=kind, value=argument.strip(), target="", enabled=True,
                placement="before-provider", override_local=False, **{
                    name: fields[name].strip() for name in PROVIDER_FILTER_KEYS
                },
            ))
            continue
        if kind == GROUP_ITEM_TYPE:
            nodes = item.get("nodes")
            if not isinstance(argument, str) or not argument.strip() or not isinstance(nodes, list) or not nodes or len(nodes) > PROVIDER_NODE_LIMIT \
                    or any(not isinstance(node, str) or not node.strip() or len(node.strip()) > 256 for node in nodes):
                raise _conflict("Укажите имя Smart-группы и хотя бы один сервер.")
            group_name = argument.strip()
            if group_name in group_names or re.search(r"[,\r\n\x00-\x1f]", group_name):
                raise _conflict("Укажите уникальное имя Smart-группы без запятых и переносов строк.")
            group_names.add(group_name)
            selector = item.get("target", "")
            if not isinstance(selector, str) or len(selector.strip()) > 256 or re.search(r"[\x00-\x1f]", selector):
                raise _conflict("Выберите селектор для Smart-группы.")
            url = str(item.get("url") or "https://www.gstatic.com/generate_204").strip()
            try:
                interval = max(0, min(86400, int(item.get("interval", 300))))
                tolerance = max(0, min(60000, int(item.get("tolerance", 0))))
            except (TypeError, ValueError) as exc:
                raise _conflict("Проверьте интервал и допуск Smart-группы.") from exc
            if not url or len(url) > 2048 or re.search(r"[\r\n\x00-\x1f]", url):
                raise _conflict("Укажите корректный URL проверки Smart-группы.")
            result.append(dict(
                id=key, type=kind, value=group_name, target=selector.strip(), enabled=True,
                placement="before-provider", override_local=False, group_type="smart",
                provider=str(item.get("provider") or "").strip(),
                nodes=list(dict.fromkeys(node.strip() for node in nodes)), url=url,
                interval=interval, tolerance=tolerance, uselightgbm=item.get("uselightgbm") is True,
            ))
            continue
        if kind not in ALL_MATCH_TYPES or not isinstance(argument, str) or not isinstance(target, str) \
                or not 0 < len(argument.strip()) <= 1024 or not 0 < len(target.strip()) <= 256 \
                or re.search(r"[\r\n\x00-\x1f]", argument) or re.search(r"[,\r\n\x00-\x1f]", target):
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
        old.get("type") not in (PROVIDER_ITEM_TYPE, GROUP_ITEM_TYPE) and old["enabled"] and old["target"] not in ("DIRECT", "PASS") and
        (old["id"] not in by_id or by_id[old["id"]]["target"] in ("DIRECT", "PASS"))
        for old in previous
    ):
        raise SourceError("own_rule_disable_confirmation",
                          "Подтвердите отключение правила, которое блокирует трафик или направляет его через VPN.",
                          field="rules", status=409)
    return result


def _smart_group(item, config, node_index):
    name = item["value"]
    local, providers, names = [], [], []
    for node_name in item["nodes"]:
        node = node_index.get(node_name)
        if node is None:
            raise _conflict(f"Сервер «{node_name}» недоступен для группы «{name}».")
        provider = node["provider"]
        if not provider:
            local.append(node_name)
            continue
        providers.append(provider)
        override = config["proxy-providers"][provider].get("override") or {}
        effective_name = f"{override.get('additional-prefix', '')}{node_name}{override.get('additional-suffix', '')}"
        names.append(re.escape(effective_name).replace("`", r"\x60"))
    spec = {"name": name, "type": "smart", "url": item["url"], "interval": item["interval"]}
    if local:
        spec["proxies"] = local
    if providers:
        spec["use"] = list(dict.fromkeys(providers))
        spec["filter"] = "^(?:" + "|".join(names) + ")$"
    if item["tolerance"]:
        spec["tolerance"] = item["tolerance"]
    if item["uselightgbm"]:
        spec["uselightgbm"] = True
    return spec


def apply(content, items):
    if not items:
        return content
    config = _config(content)
    provider_items = [item for item in items if item.get("type") == PROVIDER_ITEM_TYPE]
    group_items = [item for item in items if item.get("type") == GROUP_ITEM_TYPE]
    output = content
    if provider_items:
        current = config.get("proxy-providers") or {}
        updated = {name: dict(spec) for name, spec in current.items()}
        for item in provider_items:
            name = item["value"]
            if name not in updated:
                raise _conflict(f"Proxy-provider «{name}» не найден.")
            for key in PROVIDER_FILTER_KEYS:
                value = item[key]
                if value:
                    updated[name][key] = value
                else:
                    updated[name].pop(key, None)
        if updated != current:
            output = _replace_proxy_providers(output, updated)
    if group_items:
        current_groups = list(config.get("proxy-groups") or [])
        updated_groups = [dict(group) for group in current_groups if isinstance(group, dict)]
        selectors = {group["name"]: group for group in updated_groups if group.get("type") == "select" and "name" in group}
        available = _choices(config)
        node_index = {node["name"]: node for node in available["proxy_nodes"]}
        for item in group_items:
            name = item["value"]
            if name in available["targets"]:
                raise _conflict(f"Имя «{name}» уже занято в профиле.")
            updated_groups.append(_smart_group(item, config, node_index))
            target = item["target"]
            if target:
                if target not in selectors:
                    raise RuleConflict(item, target, available)
                selector = selectors[target]
                members = selector.get("proxies")
                if members is None:
                    members = []
                if not isinstance(members, list) or name in members:
                    raise _conflict(f"Проверьте список proxies селектора «{target}».")
                selector["proxies"] = [*members, name]
        output = _replace_proxy_groups(output, updated_groups)
    rules, insertions = _assemble(_config(output), items)
    if insertions:
        output = _replace_rules(output, rules)
    return _pack(output, _records(config, _config(output), items, insertions))


def _records(base, effective, items, insertions):
    summary = {}
    group_names = {item["value"] for item in items if item["type"] == GROUP_ITEM_TYPE}
    if group_names:
        summary["groups"] = _compact_digest(effective["proxy-groups"])
        summary["managed_groups"] = _compact_digest({
            group["name"]: group for group in effective["proxy-groups"] if group["name"] in group_names
        })
        targets = {item["target"] for item in items if item["type"] == GROUP_ITEM_TYPE and item["target"]}
        empty_selectors = {
            group["name"]: "proxies" in group for group in base.get("proxy-groups") or []
            if group.get("name") in targets and group.get("proxies") is None
        }
        if empty_selectors:
            summary["selector_proxies"] = empty_selectors
    if insertions:
        summary.update(insertions=insertions, rules=_compact_digest(_rule_list(effective)))
    records = [summary] if summary else []
    for item in items:
        if item["type"] == PROVIDER_ITEM_TYPE:
            name = item["value"]
            before = _provider_filters(base["proxy-providers"][name])
            after = _provider_filters(effective["proxy-providers"][name])
            record = {"provider": name, "id": item["id"], "check": _compact_digest(after)}
            if before:
                record["before"] = before
        elif item["type"] == GROUP_ITEM_TYPE:
            record = {key: item[key] for key in ("id", "type", "value", "nodes")}
            if item["target"]:
                record["target"] = item["target"]
            if item["provider"]:
                record["provider"] = item["provider"]
        else:
            record = {key: item[key] for key in ("id", "type", "value", "target")}
            for key, default in (("enabled", True), ("placement", "before-provider"), ("override_local", False)):
                if item[key] != default:
                    record[key] = item[key]
        records.append(record)
    return records


def check_references(items, available):
    targets = set(available["targets"])
    targets.update(item["value"] for item in items if item["type"] == GROUP_ITEM_TYPE)
    proxy_providers = {row["name"] for row in available.get("proxy_providers", [])}
    for item in items:
        if item["type"] == PROVIDER_ITEM_TYPE:
            if item["value"] not in proxy_providers:
                raise RuleConflict(item, item["value"], available)
            continue
        if item["type"] == GROUP_ITEM_TYPE:
            target = item["target"]
            if target and available.get("target_types", {}).get(target) != "select":
                raise RuleConflict(item, target, available)
            continue
        if not item["enabled"]:
            continue
        if item["target"] not in targets:
            raise RuleConflict(item, item["target"], available)
        if item["type"] == "RULE-SET" and item["value"] not in available["providers"]:
            raise RuleConflict(item, item["value"], available)


def _route_text(item):
    kind = item["type"]
    return f"{kind},{item['value']},{item['target']}" + (",no-resolve" if kind in ("IP-CIDR", "IP-CIDR6") else "")


def _assemble(config, items):
    available = _choices(config)
    rules = _rule_list(config)
    if any(item["enabled"] and item["type"] not in (PROVIDER_ITEM_TYPE, GROUP_ITEM_TYPE) for item in items) and str(config.get("mode", "rule")).lower() != "rule":
        raise _conflict("Свои правила требуют режима rule в профиле.")
    check_references(items, available)
    early, before, late = [], [], []
    for item in items:
        if item["type"] in (PROVIDER_ITEM_TYPE, GROUP_ITEM_TYPE):
            continue
        if not item["enabled"]:
            continue
        bucket = early if item["override_local"] else before if item["placement"] == "before-provider" else late
        bucket.append(_route_text(item))
    insertions = []
    final = next((i for i, rule in enumerate(rules) if rule.split(",", 1)[0].strip().upper() == "MATCH"), len(rules))
    reserved = max((i + 1 for i, rule in enumerate(rules[:final]) if _reserved_local(rule)), default=0)
    for offset, bucket in ((0, early), (reserved, before), (final, late)):
        if bucket:
            start = offset + sum(count for _, count in insertions)
            rules[start:start] = bucket
            insertions.append([start, len(bucket)])
    return rules, insertions
