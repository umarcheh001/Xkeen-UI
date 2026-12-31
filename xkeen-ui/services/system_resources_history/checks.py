"""On-demand diagnostics shared with the panel's terminal utilities."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from pathlib import Path


TOOLS = Path(__file__).resolve().parents[2] / "tools"
DEVICE = re.compile(r"(?:/dev/(?:sd[a-z]+[0-9]*|mmcblk[0-9]+(?:p[0-9]+)?|nvme[0-9]+n[0-9]+(?:p[0-9]+)?)|UUID=[a-zA-Z0-9._-]{1,80})")
_busy = threading.Lock()


def _run(script: str, *args: str, timeout: int = 10, codes: tuple[int, ...] = (0,)) -> str:
    # One expensive check at a time, independent of the regular resource sampler.
    if not _busy.acquire(blocking=False):
        raise BlockingIOError
    try:
        result = subprocess.run(
            ["sh", str(TOOLS / script), *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
        )
        if result.returncode not in codes or len(result.stdout) > 256 * 1024:
            raise ValueError("unavailable")
        return result.stdout.decode("utf-8", errors="replace")
    finally:
        _busy.release()


def storage() -> dict:
    devices = []
    for line in _run("storage_dashboard.sh", "--records").splitlines():
        fields = line.split("\t", 5)
        if fields[0] == "device" and len(fields) == 6:
            _, device, blocks, fs, swap, label = fields
            if not DEVICE.fullmatch(device) or not blocks.isdigit() or swap not in ("0", "1"):
                raise ValueError("invalid inventory")
            devices.append({
                "device": device, "size_bytes": int(blocks) * 1024, "filesystem": fs[:32],
                "swap": swap == "1", "label": label[:128], "mounts": [],
            })
        elif fields[0] == "mount" and devices and len(fields) == 2 and fields[1].startswith("/"):
            devices[-1]["mounts"].append(fields[1])
        else:
            raise ValueError("invalid inventory")
    # A partitioned disk is a container. Its mount points belong to its partitions.
    names = {item["device"] for item in devices}
    for item in devices:
        partition = re.fullmatch(r"(/dev/sd[a-z]+|/dev/(?:mmcblk[0-9]+|nvme[0-9]+n[0-9]+))p?[0-9]+", item["device"])
        if partition and partition.group(1) in names:
            item["parent"] = partition.group(1)
        for mount in item["mounts"]:
            try:
                usage = shutil.disk_usage(mount)
            except OSError:
                continue
            item.update(total_bytes=usage.total, free_bytes=usage.free)
            break
    return {"devices": devices}


def holders(device: str) -> dict:
    if not DEVICE.fullmatch(device):
        raise ValueError("invalid device")
    rows = _run("device_lock_detector.sh", "--records", device).splitlines()
    if not rows or rows[-1] not in ("status\t0\t0", "status\t0\t1", "status\t1\t0", "status\t1\t1"):
        raise ValueError("invalid status")
    _, swap, partial = rows.pop().split("\t")
    processes = []
    for row in rows:
        kind, pid, name = row.split("\t", 2)
        if kind != "holder" or not pid.isdigit():
            raise ValueError("invalid process")
        processes.append({"pid": int(pid), "name": name[:64]})
    return {"processes": processes, "swap": swap == "1", "partial": partial == "1"}


def configurations() -> dict:
    # sysmon returns 1 for warnings and 2 for invalid configurations.
    raw = _run("sysmon_keenetic.sh", "--check-config", "--format", "json", timeout=25, codes=(0, 1, 2))
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("invalid config status")
    allowed = {"missing", "unavailable", "ok", "error"}
    return {"configs": {
        engine: data.get(engine + "_config") if data.get(engine + "_config") in allowed else "unavailable"
        for engine in ("xray", "mihomo")
    }}


def versions(online: bool) -> dict:
    args = ("--records",) if online else ("--records", "--offline")
    rows = _run("version_check.sh", *args, timeout=75 if online else 12).splitlines()
    versions = {}
    profiles = {}
    for row in rows:
        fields = row.split("\t")
        if fields[0] == "version" and len(fields) == 5:
            _, key, local, latest, status = fields
            if key in ("xkeen", "xkeen-ui", "xray", "mihomo") and status in ("unknown", "current", "update", "profile"):
                versions[key] = {"local": local[:96], "latest": latest[:96], "status": status}
        elif fields[0] == "profile" and len(fields) == 3:
            profiles[fields[1]] = fields[2][:64]
    if not versions:
        raise ValueError("versions unavailable")
    for key, item in versions.items():
        if key in profiles:
            item["profile"] = profiles[key]
    return {"versions": versions}


def packages() -> dict:
    rows = _run("version_check.sh", "--records", "-c", "entware").splitlines()
    return {"packages": [
        {"name": name[:128], "version": version[:96]}
        for name, version in (row.split("\t", 1) for row in rows)
    ]}
