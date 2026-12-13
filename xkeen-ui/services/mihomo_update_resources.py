"""Prepare the data files used by a Mihomo update before publishing its config."""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import yaml

from services.subscription_source import SourceError, load_subscription_yaml

_MAX_RULE_BYTES = 16 * 1024 * 1024
_MAX_GEO_BYTES = 64 * 1024 * 1024
_GEO_FILES = {
    "geosite": ("geosite.dat",),
    "geoip": ("geoip.dat",),
    "mmdb": ("country.mmdb", "geoip.db", "geoip.metadb"),
    "asn": ("asn.mmdb",),
}


def _error(message):
    return SourceError("update_resource_failed", message, field="template")


def _download(url, headers, limit, *, proxy_port=None):
    from services.mihomo_profile_subscriptions import policy
    from services.subscription_http import read_subscription

    try:
        body, _, _ = read_subscription(url, headers=headers, policy=policy(), timeout=16, max_bytes=limit,
                                       proxy_port=proxy_port)
    except (OSError, ValueError) as exc:
        raise _error("Не удалось скачать данные правил или геоданные.") from exc
    if not body or body.lstrip().startswith(b"<"):
        raise _error("Сервер вернул пустой файл или веб-страницу вместо данных.")
    return body


@contextlib.contextmanager
def _rule_egress(config, name):
    from services import mihomo_runtime as runtime

    binary = runtime._mihomo_binary()
    if not binary:
        raise _error("Ядро Mihomo недоступно для загрузки правил через прокси.")
    if not any(item.get("name") == name for section in ("proxies", "proxy-groups") for item in config.get(section, [])):
        raise _error("Для загрузчика правил указан отсутствующий прокси.")
    source = {key: config[key] for key in ("proxies", "proxy-groups", "proxy-providers", "hosts") if key in config}
    if config.get("dns"):
        source["dns"] = {**config["dns"], "listen": "", "enhanced-mode": "redir-host"}
        for key in ("fake-ip-filter", "nameserver-policy", "proxy-server-nameserver-policy"):
            source["dns"].pop(key, None)
    with tempfile.TemporaryDirectory(prefix="xkeen-rule-egress-") as directory:
        home = Path(directory)
        if "proxy-providers" in source:
            source["proxy-providers"] = {key: dict(spec) for key, spec in source["proxy-providers"].items()}
            for key, spec in source["proxy-providers"].items():
                if spec.get("type") == "file" and "path" in spec:
                    original = (runtime.MIHOMO_ROOT / spec["path"]).resolve()
                    if not original.is_relative_to(runtime.MIHOMO_ROOT.resolve()) or not original.is_file():
                        raise _error("Файл узлов для прокси загрузчика недоступен.")
                    local = home / (hashlib.sha256(key.encode()).hexdigest() + ".yaml")
                    shutil.copyfile(original, local)
                    spec["path"] = local.name
                else:
                    spec.pop("path", None)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        source.update(mode="rule", rules=["MATCH,DIRECT"], listeners=[
            {"name": "xkeen-rule-download", "type": "mixed", "listen": "127.0.0.1", "port": port, "proxy": name},
        ])
        path = home / "config.yaml"
        path.write_text(yaml.safe_dump(source, allow_unicode=True), encoding="utf-8")
        try:
            process = subprocess.Popen([binary, "-d", directory, "-f", str(path)],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise _error("Не удалось запустить загрузчик правил через выбранный прокси.") from exc
        try:
            for _ in range(24):
                if process.poll() is not None:
                    break
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise _error("Загрузчик правил через выбранный прокси не ответил.")
            if process.poll() is not None:
                raise _error("Mihomo отклонил конфигурацию прокси загрузчика.")
            yield port
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def _validate_rules(path, behavior, format):
    from services import mihomo_runtime as runtime

    if format == "mrs":
        binary = runtime._mihomo_binary()
        if not binary:
            raise _error("Ядро Mihomo недоступно для проверки MRS.")
        with tempfile.TemporaryDirectory(prefix="xkeen-rule-check-") as directory:
            output = Path(directory) / "rules.txt"
            try:
                result = subprocess.run([binary, "convert-ruleset", behavior, format, str(path), str(output)],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=18, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise _error("Проверка файла MRS не завершилась.") from exc
            if result.returncode or not output.is_file() or not output.stat().st_size:
                raise _error("Ядро отклонило файл MRS.")
        return
    try:
        with path.open(encoding="utf-8-sig") as source:
            if format == "yaml":
                data = load_subscription_yaml(source.read())
                lines = data.get("payload") if isinstance(data, dict) else None
            else:
                lines = [line.strip() for line in source if line.strip() and not line.lstrip().startswith(("#", "//"))]
    except (UnicodeError, yaml.YAMLError) as exc:
        raise _error("Набор правил не соответствует указанному формату.") from exc
    if not isinstance(lines, list) or not lines or not all(isinstance(line, str) and line.strip() for line in lines):
        raise _error("Файл набора правил не содержит правил.")
    try:
        if behavior == "ipcidr":
            for line in lines:
                ipaddress.ip_network(line.strip(), strict=False)
        elif behavior == "domain" and any(not re.fullmatch(r"[a-zA-Z0-9_+*.-]+", line.strip()) for line in lines):
            raise ValueError
        elif behavior == "classical" and any(not re.match(r"^[A-Z][A-Z0-9-]+,", line.strip(), re.I) for line in lines):
            raise ValueError
    except ValueError as exc:
        raise _error("Содержимое набора правил не соответствует его типу.") from exc


def _atomic_bytes(path, body):
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _cache(root):
    path = root.resolve() / "rule_providers/xkeen/updates"
    if path.resolve() != path:
        raise _error("Путь кеша наборов правил содержит символическую ссылку.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def prepare_rules(content, *, rows=None):
    from services import mihomo_own_rules as rules, mihomo_runtime as runtime

    clean, own = rules.read(content, rows=rows)
    config = load_subscription_yaml(clean)
    if not isinstance(config, dict):
        return content
    providers = config.get("rule-providers") or {}
    relevant = yaml.safe_dump({key: config.get(key) for key in ("rules", "sub-rules", "dns", "sniffer")}, allow_unicode=True)
    changed = False
    root = runtime.MIHOMO_ROOT.resolve()
    for name, provider in providers.items():
        if not re.search(
            r"(?:RULE-SET\s*,\s*|rule-set:[^\s\n]*\b)" + re.escape(name) + r"(?=[,\s'\")\]]|$)", relevant,
        ):
            continue
        url = provider.get("url")
        behavior, format = provider.get("behavior", "classical"), provider.get("format", "yaml")
        if provider.get("type") == "file":
            path = (root / provider.get("path", "")).resolve()
            if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size > _MAX_RULE_BYTES:
                raise _error("Локальный файл набора правил недоступен.")
            _validate_rules(path, behavior, format)
            continue
        if provider.get("type") != "http":
            continue
        headers = provider.get("header") or {}
        if not isinstance(url, str) or not isinstance(headers, dict) or any(
            str(key).lower() not in {"accept", "accept-language", "user-agent"} for key in headers
        ):
            raise _error("Проверьте адрес и заголовки загрузчика набора правил.")
        identity = json.dumps([url, behavior, format, provider.get("proxy"), headers, name], sort_keys=True)
        key = hashlib.sha256(identity.encode()).hexdigest()
        directory = _cache(root)
        path = directory / (key + "." + format)
        if format not in {"mrs", "yaml", "text"} or path.resolve() != path:
            raise _error("Неподдерживаемый формат или путь набора правил.")
        if not path.is_file():
            request_headers = {key: ", ".join(value) if isinstance(value, list) else str(value) for key, value in headers.items()}
            proxy = provider.get("proxy")
            if proxy and proxy != "DIRECT":
                with _rule_egress(config, proxy) as port:
                    body = _download(url, request_headers, _MAX_RULE_BYTES, proxy_port=port)
            else:
                body = _download(url, request_headers, _MAX_RULE_BYTES)
            with tempfile.TemporaryDirectory(prefix="xkeen-rules-") as stage:
                candidate = Path(stage) / "candidate"
                candidate.write_bytes(body)
                _validate_rules(candidate, behavior, format)
                _atomic_bytes(path, body)
        relative = "./" + path.relative_to(root).as_posix()
        changed = changed or provider.get("path") != relative
        provider["path"] = relative
    if not changed:
        return content
    return rules.apply(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), own)


def _geo_dependencies(content):
    config = load_subscription_yaml(content) or {}
    if not isinstance(config, dict):
        return {}
    urls = config.get("geox-url") or {}
    lines = yaml.safe_dump({key: config.get(key) for key in ("rules", "sub-rules", "dns", "sniffer", "rule-providers")})
    dependencies = {}
    for key, pattern in (("geosite", "geosite"), ("geoip" if config.get("geodata-mode") else "mmdb", "geoip"), ("asn", "ip-asn")):
        codes = sorted(set(re.findall(r"(?:^|[,(' \t])" + pattern + r"[:,](\!?[\w@-]+)", lines, flags=re.I | re.M)))
        if codes and key in urls:
            dependencies[key] = urls[key], codes
    return dependencies


def geodata_candidate(content, previous):
    from services import mihomo_runtime as runtime

    old, new = _geo_dependencies(previous), _geo_dependencies(content)
    if old == new:
        return {}
    root = runtime.MIHOMO_ROOT.resolve()
    existing = {file.name.casefold(): file for file in root.iterdir()} if root.is_dir() else {}
    assets = {}
    for key, (url, codes) in new.items():
        if not isinstance(url, str):
            raise _error("Проверьте URL геоданных.")
        if old.get(key) == (url, codes):
            continue
        names = _GEO_FILES[key]
        target = next((existing[name] for name in names if name in existing), root / names[-1])
        if target.resolve() != target:
            raise _error("Путь геоданных содержит символическую ссылку.")
        cache = _cache(root) / (hashlib.sha256(json.dumps([key, url, codes]).encode()).hexdigest() + ".geo")
        if cache.resolve() != cache:
            raise _error("Путь кеша геоданных содержит символическую ссылку.")
        if not cache.is_file():
            _atomic_bytes(cache, _download(url, {}, _MAX_GEO_BYTES))
        assets[target] = cache
    return assets


@contextlib.contextmanager
def validation_home(root, assets):
    if not assets:
        yield root
        return
    with tempfile.TemporaryDirectory(prefix="xkeen-geodata-check-") as directory:
        home = Path(directory)
        for relative in ("proxy_providers", "rule_providers", "rules", "proxies"):
            existing = root / relative
            if existing.is_dir():
                try:
                    (home / relative).symlink_to(existing.resolve(), target_is_directory=True)
                except OSError:
                    # The Windows validation binary can open the configured
                    # provider definitions without the filesystem links.
                    pass
        files = {name for names in _GEO_FILES.values() for name in names}
        for source in root.resolve().iterdir():
            if source.name.casefold() in files and source not in assets and source.is_file():
                shutil.copyfile(source, home / source.name)
        for target, source in assets.items():
            shutil.copyfile(source, home / target.name)
        try:
            yield home
        except Exception:
            for downloaded in assets.values():
                downloaded.unlink(missing_ok=True)
            raise


@contextlib.contextmanager
def install_geodata(assets):
    if not assets:
        yield
        return
    with tempfile.TemporaryDirectory(prefix="xkeen-geodata-backup-") as directory:
        backups = {}
        try:
            for target, candidate in assets.items():
                backup = Path(directory) / target.name
                if target.exists():
                    shutil.copyfile(target, backup)
                backups[target] = backup
                _atomic_bytes(target, candidate.read_bytes())
            yield
        except BaseException:
            for target, backup in backups.items():
                if backup.is_file():
                    _atomic_bytes(target, backup.read_bytes())
                else:
                    target.unlink(missing_ok=True)
            raise
