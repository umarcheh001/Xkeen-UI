from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


TOOLS = Path(__file__).resolve().parents[1] / "xkeen-ui" / "tools"
SHELL = shutil.which("sh") or shutil.which(r"C:\Program Files\Git\bin\sh.exe")
pytestmark = pytest.mark.skipif(not SHELL, reason="Requires a POSIX shell")


@pytest.fixture()
def run_tool(tmp_path: Path):
    def stub(name: str, body: str):
        path = tmp_path / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
        path.chmod(0o755)

    stub("nslookup", 'printf "%s\\n" "$ANSWER"; exit "$DNS_RC"')
    stub("curl", "exit 0")
    stub("sleep", "exit 0")
    stub("ping", "exit 1")
    stub("df", "echo 'Filesystem Size Used Free Capacity Mounted on'; echo 'Disk Name 10000 4200 5800 42% /data disk'")
    stub("logread", 'echo "$TEST_LOG"')
    stub("xray", 'echo "$*" > xray.args; echo sensitive; exit "$XRAY_RC"')
    stub("mihomo", 'echo "$*" > mihomo.args; echo sensitive >&2')
    (tmp_path / "meminfo").write_text(
        "MemTotal: 102400 kB\nMemFree: 20480 kB\nBuffers: 10240 kB\nCached: 10240 kB\n"
        "SwapTotal: 200 kB\nSwapFree: 300 kB\n", encoding="utf-8"
    )
    env = dict(os.environ, MEMINFO_FILE="meminfo", DNS_DOMAIN="private.example", LOG="",
               HTTP_URL="https://private.example", DNS_RC="0", XRAY_RC="0",
               XRAY_CONFDIR="xray configs", XKEEN_XRAY_BINARY="xray",
               MIHOMO_CONFIG_FILE="mihomo config.yaml", MIHOMO_BIN="mihomo")

    def run(*args, tool="sysmon_keenetic.sh", **overrides):
        return subprocess.run(
            [SHELL, "-c", 'PATH="$PWD:$PATH"; . "$0"', (TOOLS / tool).as_posix(), *args],
            env={**env, **overrides}, cwd=tmp_path, timeout=30, capture_output=True,
            text=True, encoding="utf-8", errors="replace",
        )
    return run


def test_memory_snapshot_and_legacy_output(run_tool, tmp_path):
    tool = "memory_check.sh"
    stats = json.loads(run_tool("--format", "json", tool=tool).stdout)
    assert stats["mem_available_kb"] == 40960
    assert stats["mem_used_pct"] == 60
    assert stats["swap_used_pct"] == 0
    assert "mem_available_kb=40960" in run_tool("--json", tool=tool).stdout
    (tmp_path / "meminfo").write_text("MemTotal: 102400 kB\nMemAvailable: 100 kB\n")
    result = run_tool("--support", "--format=json")
    assert result.returncode == 2
    assert json.loads(result.stdout)["memory_status"] == "CRITICAL"


@pytest.mark.parametrize(("answer", "rc", "status"), [
    ("** server can't find private.example: NXDOMAIN", "1", "no_record"),
    ("Address: 192.0.2.3", "0", "no_record"),
    ("connection timed out", "1", "timeout"),
    ("Name: private.example\nAddress 1: 192.0.2.3", "0", "ok"),
    ("private.example canonical name = example.org.\nName: example.org\nAddress: ::1", "0", "ok"),
    ("SERVFAIL", "1", "error"),
])
def test_dns_and_support_privacy(run_tool, answer, rc, status):
    result = run_tool("--support", "--json", "--no-color", DNS_RC=rc,
                      ANSWER="Server: resolver\nAddress: 192.0.2.1\n" + answer)
    assert "private.example" not in result.stdout
    assert "192.0.2" not in result.stdout
    data = json.loads(result.stdout.splitlines()[-1])
    assert data["dns_status"] == status
    assert data["http_status"] == "ok"
    assert data["mem_used_pct"] == 60
    assert data["exit_code"] == result.returncode == int(status != "ok")


def test_explicit_config_checks_use_actual_files_and_hide_core_output(run_tool, tmp_path):
    missing = run_tool("--check-config", "--format=json")
    assert missing.returncode == 1
    assert json.loads(missing.stdout)["xray_config"] == "missing"
    (tmp_path / "xray configs").mkdir()
    (tmp_path / "xray configs" / "01_log.json").write_text("{}")
    (tmp_path / "mihomo config.yaml").write_text("mode: rule")
    result = run_tool("--check-config", "--format", "json", XRAY_RC="23")
    assert "sensitive" not in result.stdout + result.stderr
    assert result.returncode == 2
    data = json.loads(result.stdout)
    assert data["xray_config"] == "error"
    assert data["mihomo_config"] == "ok"
    assert (tmp_path / "xray.args").read_text().strip() == "-test -confdir xray configs"
    assert (tmp_path / "mihomo.args").read_text().strip() == "-t -d . -f mihomo config.yaml"


@pytest.mark.parametrize(("line", "crash"), [("mtdoops_proc: Attached to MTD device 7", False),
                                              ("Oops: kernel fault", True)])
def test_normal_report_distinguishes_driver_startup_from_kernel_fault(run_tool, tmp_path, line, crash):
    (tmp_path / "mihomo config.yaml").write_text("mode: rule")
    result = run_tool("--short", "--no-color", "--json", TEST_LOG=line)
    assert ("есть признаки падения ядра" in result.stdout) == crash
    assert "/tmp: 42%" in result.stdout
    assert json.loads(result.stdout.splitlines()[-1])["mihomo_config"] == "found"
    assert not (tmp_path / "mihomo.args").exists()
