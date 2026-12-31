from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_SRC = REPO_ROOT / "xkeen-ui" / "tools" / "device_lock_detector.sh"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _find_sh() -> str | None:
    candidates = [
        shutil.which("sh"),
        r"C:\Program Files\Git\bin\sh.exe",
        r"C:\Program Files\Git\usr\bin\sh.exe",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return str(candidate)
    return None


def _to_sh_path(path: Path) -> str:
    resolved = path.resolve()
    text = resolved.as_posix()
    if len(text) >= 3 and text[1:3] == ":/":
        return f"/{text[0].lower()}{text[2:]}"
    return text


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text).replace("\r", "")


SH_PATH = _find_sh()
pytestmark = pytest.mark.skipif(not SH_PATH, reason="POSIX shell is not available")


def test_device_lock_detector_deduplicates_alias_mounts_and_pids(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    mounts_file = tmp_path / "mounts.txt"
    script_dst = tmp_path / "device_lock_detector.sh"
    primary_mount = tmp_path / "tmp" / "mnt" / "disk-a"
    alias_mount = tmp_path / "opt"

    for path in (bin_dir, primary_mount, alias_mount):
        path.mkdir(parents=True, exist_ok=True)

    script_dst.write_text(SCRIPT_SRC.read_text(encoding="utf-8"), encoding="utf-8")
    shutil.copy(SCRIPT_SRC.with_name("storage_inventory.sh"), tmp_path)
    script_dst.chmod(script_dst.stat().st_mode | stat.S_IEXEC)

    mounts_file.write_text(
        "\n".join(
            [
                f"/dev/sda3 {_to_sh_path(primary_mount)} ext4 rw 0 0",
                f"/dev/sda3 {_to_sh_path(alias_mount)} ext4 rw 0 0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    _write_exec(
        bin_dir / "fuser",
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  -m)\n"
        "    printf '%s\\n' '1 1'\n"
        "    ;;\n"
        "  *)\n"
        "    printf '%s\\n' '1'\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n",
    )

    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["XKEEN_PROC_MOUNTS_FILE"] = _to_sh_path(mounts_file)
    env["XKEEN_PROC_ROOT"] = _to_sh_path(tmp_path)

    result = subprocess.run(
        [SH_PATH, str(script_dst)],
        cwd=str(tmp_path),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )

    output = _strip_ansi(result.stdout + result.stderr)

    assert result.returncode == 0, output
    assert output.count("sda3 (") == 1
    assert _to_sh_path(primary_mount) in output
    assert _to_sh_path(alias_mount) in output
    assert len(re.findall(r"PID\s+1\b", output)) == 1
    records = subprocess.run(
        [SH_PATH, str(script_dst), "--records", "/dev/sda3"],
        cwd=str(tmp_path), env=env, text=True, encoding="utf-8", capture_output=True, check=True,
    )
    assert records.stdout.count("holder\t1\t") == 1
    assert records.stdout.splitlines()[-1].startswith("status\t0\t")


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX symlinks and isolated PATH")
def test_proc_fallback_and_partition_choice(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    disk = tmp_path / "disk a"
    other = tmp_path / "disk a2"
    alias = tmp_path / "opt"
    for path in (proc, disk, other, alias):
        path.mkdir()
    (proc / "partitions").write_text("8 1 1024 sda1\n8 2 1024 sda2\n")
    mount = str(disk).replace(" ", r"\040")
    (proc / "mounts").write_text(
        f"UUID=abc {mount} ext4 rw 0 0\n/dev/sda1 {alias} ext4 rw 0 0\n"
        f"/dev/sda2 {mount}2 ext4 rw 0 0\n"
    )
    for pid, target, link in ((11, disk, "cwd"), (12, alias / "file", "fd/4"), (13, other, "cwd")):
        process = proc / str(pid)
        (process / "fd").mkdir(parents=True)
        (process / link).symlink_to(target)
        (process / "comm").write_text("worker\n")
        (process / "cmdline").write_bytes(b"worker\0--password=secret\0")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for command in ("awk", "dirname", "sed", "sort", "tr"):
        (bin_dir / command).symlink_to(shutil.which(command))
    calls = tmp_path / "readlink.calls"
    _write_exec(bin_dir / "readlink", f"""#!/bin/sh
printf '%s\n' "$*" >> "{calls}"
[ "$SINGLE_LINK" != 1 ] || [ "$#" = 1 ] || exit 1
if [ "$1" = "{proc}/12/fd/7" ]; then
  if [ "$CLOSE_LINK" = 1 ]; then
    unlink "$1"
    exit 1
  fi
  [ "$DENY_LINK" != 1 ] || exit 1
fi
exec "{shutil.which("readlink")}" "$@"
""")
    (proc / "12/fd/5").symlink_to(disk / "another file")
    (proc / "12/fd/6").symlink_to(other / "file (deleted)")
    _write_exec(bin_dir / "blkid", """#!/bin/sh
[ "$1" != /dev/sda1 ] || echo '/dev/sda1: UUID="abc" TYPE="ext4"'
""")
    env = {**os.environ, "PATH": str(bin_dir), "XKEEN_PROC_ROOT": str(proc)}

    def run(*args: str, choice: str = "") -> subprocess.CompletedProcess:
        return subprocess.run(
            [SH_PATH, str(SCRIPT_SRC), *args], input=choice, env=env,
            text=True, capture_output=True,
        )

    for result in (run("/dev/sda1"), run("-m", str(alias)), run("--choose", choice="1\n")):
        assert result.returncode == 0, result.stderr
        assert "Занято" in result.stdout
        assert re.findall(r"PID\s+(\d+)", result.stdout) == ["11", "12"]
        assert "secret" not in result.stdout
    calls.write_text("")
    result = run()
    assert sorted(re.findall(r"PID\s+(\d+)", result.stdout)) == ["11", "12", "12", "13"]
    assert len([line for line in calls.read_text().splitlines() if str(proc) in line]) == 3
    env["SINGLE_LINK"] = "1"
    assert run().stdout == result.stdout
    del env["SINGLE_LINK"]
    assert run("--choose", choice="0\n").returncode == 0
    for result in (run("-m", str(tmp_path / "missing")), run("/dev/sdz9"), run("--choose", choice="9\n")):
        assert result.returncode != 0
        assert "Проверка недоступна" in result.stderr

    (proc / "13/cwd").unlink()
    (proc / "13/cwd").symlink_to(tmp_path)
    (proc / "12/fd/6").unlink()
    assert "Ничего не обнаружено" in run("/dev/sda2").stdout
    (bin_dir / "unlink").symlink_to(shutil.which("unlink"))
    (proc / "12/fd/7").symlink_to(disk / "temporary")
    env.update(SINGLE_LINK="1", DENY_LINK="1")
    assert "Проверено частично" in run("/dev/sda2").stdout
    env["CLOSE_LINK"] = "1"
    assert "Ничего не обнаружено" in run("/dev/sda2").stdout
    assert not (proc / "12/fd/7").is_symlink()
    (proc / "14").mkdir()
    assert "Проверено частично" in run("/dev/sda2").stdout
    shutil.rmtree(proc / "11")
    shutil.rmtree(proc / "12")
    shutil.rmtree(proc / "13")
    assert "Проверка недоступна" in run("/dev/sda2").stderr
