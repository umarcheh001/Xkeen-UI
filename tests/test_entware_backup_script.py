from __future__ import annotations

import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import time
from contextlib import closing
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_SRC = REPO_ROOT / "xkeen-ui" / "tools" / "entware_backup.sh"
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


@pytest.fixture
def entware(tmp_path: Path):
    opt_dir = tmp_path / "opt"
    tmp_dir = tmp_path / "tmp"
    local_backup_dir = tmp_path / "opt-backups"
    bin_dir = tmp_path / "bin"

    for rel in ("bin", "etc", "lib", "sbin", "usr", "var"):
        (opt_dir / rel).mkdir(parents=True)
    (opt_dir / "etc" / "settings.conf").write_text("ok\n", encoding="utf-8")
    (opt_dir / "bin" / "busybox").write_text("ok\n", encoding="utf-8")
    (opt_dir / "lib" / "libc.so").write_text("ok\n", encoding="utf-8")
    tmp_dir.mkdir()
    local_backup_dir.mkdir()
    bin_dir.mkdir()

    script_text = SCRIPT_SRC.read_text(encoding="utf-8")
    script_text = script_text.replace('TMP_DIR="/tmp"', f'TMP_DIR="{_to_sh_path(tmp_dir)}"')
    script_text = script_text.replace('OPT_DIR="/opt"', f'OPT_DIR="{_to_sh_path(opt_dir)}"')
    script_text = script_text.replace(
        'LOCAL_BACKUP_DIR="${XKEEN_LOCAL_BACKUP_DIR:-/opt/backups}"',
        f'LOCAL_BACKUP_DIR="${{XKEEN_LOCAL_BACKUP_DIR:-{_to_sh_path(local_backup_dir)}}}"',
    )
    script_text = script_text.replace('STORAGE_DIR="/storage"', 'STORAGE_DIR="/definitely-missing-storage"')

    script_dst = tmp_path / "entware_backup.sh"
    script_dst.write_text(script_text, encoding="utf-8")
    script_dst.chmod(script_dst.stat().st_mode | stat.S_IEXEC)

    _write_exec(
        bin_dir / "curl",
        "#!/bin/sh\n"
        "exit 1\n",
    )
    _write_exec(
        bin_dir / "opkg",
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  list-installed)\n"
        "    printf '%s\\n' 'tar - 1.0'\n"
        "    printf '%s\\n' 'libacl - 1.0'\n"
        "    ;;\n"
        "  print-architecture)\n"
        "    printf '%s\\n' 'aarch64-3'\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n",
    )

    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["XKEEN_UI_STATE_DIR"] = _to_sh_path(tmp_path / "state")

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [SH_PATH, str(script_dst), *args],
            cwd=str(tmp_path),
            env=env,
            input="0\n",
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )

    return run


def test_entware_backup_uses_local_backup_dir_when_rci_is_unavailable(tmp_path: Path, entware) -> None:
    local_backup_dir = tmp_path / "opt-backups"
    result = entware()

    output = _strip_ansi(result.stdout + result.stderr)

    assert result.returncode == 0, output
    assert "Не удалось получить список накопителей" not in output
    assert "Локальная папка бэкапов" in output
    assert "Бэкап успешно сохранён" in output
    assert list(local_backup_dir.glob("*entware_backup*.tar.gz"))


def test_entware_snapshot_includes_committed_wal_and_restores_long_names(tmp_path: Path, entware) -> None:
    opt = tmp_path / "opt"
    db = Path("etc/xkeen-ui/mihomo-traffic.sqlite3")
    (opt / db).parent.mkdir()
    module = Path("lib/python3.13/site-packages/gevent/_gevent_c_greenlet_primitives.cpython-313-aarch64-linux-gnu.so")
    (opt / module).parent.mkdir(parents=True)
    for suffix in ("", ".debug"):
        (opt / (str(module) + suffix)).write_bytes(b"gevent" + suffix.encode())
    with closing(sqlite3.connect(opt / db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE traffic (value INTEGER)")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("INSERT INTO traffic VALUES (42)")
        writer.commit()
        writer.execute("INSERT INTO traffic VALUES (99)")
        result = entware()
        assert result.returncode == 0, result.stdout + result.stderr
        assert "длиннее 100 байт" in result.stdout
        assert writer.execute("SELECT COUNT(*) FROM traffic").fetchone() == (2,)

    archive, = (tmp_path / "opt-backups").glob("*.tar.gz")
    with tarfile.open(archive) as tar:
        assert [p for p in tar.getnames() if "mihomo-traffic.sqlite3" in p] == ["./" + db.as_posix()]
    restored = tmp_path / "new drive"
    restored.mkdir()
    args = ("--restore-to", _to_sh_path(archive), _to_sh_path(restored))
    result = entware(*args)
    assert result.returncode == 0, result.stdout + result.stderr
    with closing(sqlite3.connect(restored / db)) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert copy.execute("SELECT * FROM traffic").fetchall() == [(42,)]
    for suffix in ("", ".debug"):
        assert (restored / (str(module) + suffix)).read_bytes() == b"gevent" + suffix.encode()
    assert entware(*args).returncode != 0
    assert entware("--restore-to", args[1], _to_sh_path(opt)).returncode != 0


def test_entware_refuses_broken_traffic_database(tmp_path: Path, entware) -> None:
    state = tmp_path / "opt/etc/xkeen-ui"
    state.mkdir()
    (state / "mihomo-traffic.sqlite3").write_bytes(b"not a database")
    result = entware()
    assert result.returncode != 0
    assert "Бэкап отменён" in result.stdout
    assert "state=failed" in (tmp_path / "state/backup.state").read_text()
    assert not list((tmp_path / "opt-backups").iterdir())


def test_keenetic_install_restores_long_names_before_starting_services(tmp_path: Path, entware) -> None:
    opt = tmp_path / "opt"
    init = Path("etc/init.d/rc.unslung")
    (opt / init.parent).mkdir()
    for tool in ("sh", "ash", "gzip", "tar", "sha256sum", "rm", "rmdir", "mkdir", "mv"):
        _write_exec(opt / "bin" / tool, f'#!/bin/sh\nexec /usr/bin/{tool} "$@"\n')
    module = Path("lib/python3.13/site-packages/gevent/_gevent_c_greenlet_primitives.cpython-313-aarch64-linux-gnu.so")
    (opt / module.parent).mkdir(parents=True)
    original = f'#!/bin/sh\ntest -f "{module.as_posix()}" && test -f etc/init.d/S99panel || exit 1\necho "$1" > started\n'
    _write_exec(opt / init, original)
    _write_exec(opt / init.parent / "S99panel", "#!/bin/sh\nexit 0\n")
    for suffix in ("", ".debug"):
        (opt / (str(module) + suffix)).write_bytes(b"gevent" + suffix.encode())
    if os.name != "nt":
        (opt / "lib/link").symlink_to(str(module.relative_to("lib")))
        (opt / "bin/short").symlink_to("busybox")
        os.link(opt / module, opt / "lib/hardlink")

    result = entware("--keenetic")
    assert result.returncode == 0, result.stdout + result.stderr
    bundle, = (tmp_path / "opt-backups").glob("*_keenetic")
    archive, = bundle.glob("*_keenetic.tar.gz")
    bootstrap = bundle / "install/restore.tar.gz"
    state = (tmp_path / "state/backup.state").read_text()
    assert "state=done" in state and archive.name in state
    monitor = [SH_PATH, str(SCRIPT_SRC.with_name("backup_monitor.sh")), "--verify", _to_sh_path(archive)]
    checked = subprocess.run(monitor, capture_output=True, encoding="utf-8", timeout=15)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "Комплект Keenetic проверен" in checked.stdout
    renamed = archive.with_name("another_entware_backup_keenetic.tar.gz")
    shutil.copyfile(archive, renamed)
    wrong = subprocess.run(monitor[:-1] + [_to_sh_path(renamed)], capture_output=True, encoding="utf-8", timeout=15)
    assert wrong.returncode != 0 and "Не совпадает" in wrong.stdout
    renamed.unlink()
    with tarfile.open(bootstrap) as tar:
        directories = {Path(".")}
        for item in tar:
            assert Path(item.name).parent in directories
            if item.isdir():
                directories.add(Path(item.name))
            assert len(os.fsencode(item.name)) + item.isdir() <= 80
            assert len(os.fsencode(item.linkname)) <= 80
            assert not item.pax_headers
        assert "./etc/init.d/S99panel" not in tar.getnames()
    usb = tmp_path / "usb"
    usb.mkdir()
    assert entware("--restore-to", _to_sh_path(bootstrap), _to_sh_path(usb)).returncode != 0
    subprocess.run([SH_PATH, "-c", 'tar -xzf "$1"', "sh", _to_sh_path(bootstrap)], cwd=usb, check=True)
    assert not (usb / module).exists()
    boot = [SH_PATH, _to_sh_path(usb / init), "start"]
    payload = usb / archive.name
    payload.write_bytes(archive.read_bytes()[:-1])
    subprocess.run(boot, cwd=usb, check=True)
    work = usb / ".xkeen-install"
    for _ in range(100):
        if not (work / "running").exists():
            break
        time.sleep(0.05)
    assert "FAILED" in (work / "restore.log").read_text()
    assert not (usb / "started").exists()
    assert not (usb / module).exists()
    shutil.copyfile(archive, payload)
    subprocess.run(boot, cwd=usb, check=True)
    for _ in range(100):
        if (usb / "started").exists() and (usb / "started").stat().st_size:
            break
        time.sleep(0.05)
    assert (usb / "started").read_text().strip() == "start"
    offline = tmp_path / "offline"
    offline.mkdir()
    result = entware("--restore-to", _to_sh_path(archive), _to_sh_path(offline))
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (offline / "started").exists()
    for dest in (usb, offline):
        assert (dest / init).read_text() == original
        assert not (dest / ".xkeen-install").exists()
        for suffix in ("", ".debug"):
            assert (dest / (str(module) + suffix)).read_bytes() == b"gevent" + suffix.encode()
        if os.name != "nt":
            assert (dest / "lib/link").resolve() == dest / module
            assert (dest / "bin/short").is_symlink()
            assert (dest / "lib/hardlink").samefile(dest / module)


def test_entware_backup_deduplicates_same_device_mounted_via_opt(tmp_path: Path) -> None:
    opt_dir = tmp_path / "opt"
    tmp_dir = tmp_path / "tmp"
    local_backup_dir = tmp_path / "opt-backups"
    usb_reserve_dir = tmp_path / "usb-reserve"
    usb_entware_dir = tmp_path / "usb-entware"
    bin_dir = tmp_path / "bin"
    mounts_file = tmp_path / "mounts.txt"

    for path in (opt_dir, tmp_dir, local_backup_dir, usb_reserve_dir, usb_entware_dir, bin_dir):
        path.mkdir(parents=True, exist_ok=True)

    script_text = SCRIPT_SRC.read_text(encoding="utf-8")
    script_text = script_text.replace('TMP_DIR="/tmp"', f'TMP_DIR="{_to_sh_path(tmp_dir)}"')
    script_text = script_text.replace('OPT_DIR="/opt"', f'OPT_DIR="{_to_sh_path(opt_dir)}"')
    script_text = script_text.replace(
        'LOCAL_BACKUP_DIR="${XKEEN_LOCAL_BACKUP_DIR:-/opt/backups}"',
        f'LOCAL_BACKUP_DIR="${{XKEEN_LOCAL_BACKUP_DIR:-{_to_sh_path(local_backup_dir)}}}"',
    )
    script_text = script_text.replace('STORAGE_DIR="/storage"', 'STORAGE_DIR="/definitely-missing-storage"')

    script_dst = tmp_path / "entware_backup.sh"
    script_dst.write_text(script_text, encoding="utf-8")
    script_dst.chmod(script_dst.stat().st_mode | stat.S_IEXEC)

    mounts_file.write_text(
        "\n".join(
            [
                f"/dev/sda2 {_to_sh_path(usb_reserve_dir)} ext4 rw 0 0",
                f"/dev/sda3 {_to_sh_path(usb_entware_dir)} ext4 rw 0 0",
                f"/dev/sda3 {_to_sh_path(opt_dir)} ext4 rw 0 0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    _write_exec(
        bin_dir / "curl",
        "#!/bin/sh\n"
        "exit 1\n",
    )
    _write_exec(
        bin_dir / "opkg",
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  list-installed)\n"
        "    printf '%s\\n' 'tar - 1.0'\n"
        "    printf '%s\\n' 'libacl - 1.0'\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n",
    )
    _write_exec(
        bin_dir / "blkid",
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  /dev/sda2)\n"
        "    printf '%s\\n' '/dev/sda2: LABEL=\"Rezerv\"'\n"
        "    ;;\n"
        "  /dev/sda3)\n"
        "    printf '%s\\n' '/dev/sda3: LABEL=\"Entware\"'\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n",
    )

    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["XKEEN_UI_STATE_DIR"] = _to_sh_path(tmp_path / "state")
    env["XKEEN_PROC_MOUNTS_FILE"] = _to_sh_path(mounts_file)

    result = subprocess.run(
        [SH_PATH, str(script_dst)],
        cwd=str(tmp_path),
        env=env,
        input="00\n",
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )

    output = _strip_ansi(result.stdout + result.stderr)

    assert result.returncode == 0, output
    assert output.count("USB: Entware") == 1
    assert "USB: Rezerv" in output


def test_entware_backup_stages_archive_when_destination_is_entware_root(tmp_path: Path) -> None:
    opt_dir = tmp_path / "opt"
    tmp_dir = tmp_path / "tmp"
    bin_dir = tmp_path / "bin"
    mounts_file = tmp_path / "mounts.txt"

    for rel in ("bin", "etc", "include/python3.13/greenlet", "lib", "sbin", "usr", "var"):
        (opt_dir / rel).mkdir(parents=True, exist_ok=True)
    (opt_dir / "etc" / "settings.conf").write_text("ok\n", encoding="utf-8")
    (opt_dir / "include" / "python3.13" / "greenlet" / "greenlet.h").write_text("header\n", encoding="utf-8")
    (opt_dir / "lib" / "libc.so").write_text("ok\n", encoding="utf-8")
    tmp_dir.mkdir()
    bin_dir.mkdir()
    mounts_file.write_text("", encoding="utf-8")

    script_text = SCRIPT_SRC.read_text(encoding="utf-8")
    script_text = script_text.replace('TMP_DIR="/tmp"', f'TMP_DIR="{_to_sh_path(tmp_dir)}"')
    script_text = script_text.replace('OPT_DIR="/opt"', f'OPT_DIR="{_to_sh_path(opt_dir)}"')
    script_text = script_text.replace(
        'LOCAL_BACKUP_DIR="${XKEEN_LOCAL_BACKUP_DIR:-/opt/backups}"',
        f'LOCAL_BACKUP_DIR="${{XKEEN_LOCAL_BACKUP_DIR:-{_to_sh_path(opt_dir)}}}"',
    )
    script_text = script_text.replace('STORAGE_DIR="/storage"', 'STORAGE_DIR="/definitely-missing-storage"')

    script_dst = tmp_path / "entware_backup.sh"
    script_dst.write_text(script_text, encoding="utf-8")
    script_dst.chmod(script_dst.stat().st_mode | stat.S_IEXEC)

    _write_exec(
        bin_dir / "opkg",
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  list-installed)\n"
        "    printf '%s\\n' 'tar - 1.0'\n"
        "    printf '%s\\n' 'libacl - 1.0'\n"
        "    ;;\n"
        "  print-architecture)\n"
        "    printf '%s\\n' 'aarch64-3'\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n",
    )

    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["XKEEN_UI_STATE_DIR"] = _to_sh_path(tmp_path / "state")
    env["XKEEN_PROC_MOUNTS_FILE"] = _to_sh_path(mounts_file)

    result = subprocess.run(
        [SH_PATH, str(script_dst)],
        cwd=str(tmp_path),
        env=env,
        input="0\n",
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )

    output = _strip_ansi(result.stdout + result.stderr)

    assert result.returncode == 0, output
    assert "file changed as we read it" not in output
    assert "Бэкап успешно сохранён" in output
    assert not list(opt_dir.glob(".xkeen-entware-backup.*"))

    archives = list(opt_dir.glob("*_entware_backup_*.tar.gz"))
    assert len(archives) == 1

    tar_cmd = shutil.which("tar")
    assert tar_cmd is not None
    listing = subprocess.run(
        # Архив передаётся именем, а работа идёт из его каталога: GNU tar
        # принимает абсолютный путь вида ``C:\...`` за адрес удалённого хоста
        # и пытается открыть соединение. Относительное имя одинаково понятно
        # и GNU tar, и bsdtar, и на роутере ничего не меняет.
        [tar_cmd, "-tzf", archives[0].name],
        cwd=str(archives[0].parent),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    assert listing.returncode == 0, listing.stderr
    assert "aarch64_entware_backup_" not in listing.stdout
    assert ".xkeen-entware-backup" not in listing.stdout
