import os
import shutil
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "xkeen-ui" / "tools" / "storage_dashboard.sh"


@pytest.mark.skipif(os.name == "nt" or not shutil.which("sh"), reason="requires POSIX shell")
def test_storage_dashboard_uuid_aliases_full_label_and_swap(tmp_path: Path) -> None:
    label = "Архив семейных фотографий"
    (tmp_path / "partitions").write_text("8 0 4096 sda\n8 1 1024 sda1\n8 2 2048 sda2\n")
    (tmp_path / "mounts").write_text(
        r"UUID=abc /mnt/disk\040a ext4 rw 0 0" + "\n/dev/sda2 /opt ext4 rw 0 0\n"
    )
    (tmp_path / "swaps").write_text(
        "Filename Type Size Used Priority\n/dev/sda1 partition 1024 256 -2\n"
    )
    for command, body in (
        ("blkid", f"""[ "$1" != /dev/sda1 ] || printf '/dev/sda1: LABEL="Новый то\\320" TYPE="swap"\\n'
[ "$1" != /dev/sda2 ] || echo '/dev/sda2: LABEL="{label}" UUID="abc" TYPE="ext4"'"""),
        ("df", """[ "$2" = "/mnt/disk a" ] || exit 1
echo 'Filesystem Size Used Avail Use% Mounted'
echo 'disk a 2097152 1048576 1048576 50% /mnt/disk a'"""),
    ):
        path = tmp_path / command
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "XKEEN_PROC_ROOT": str(tmp_path)}
    result = subprocess.run(["sh", str(SCRIPT)], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert "Диск /dev/sda " in result.stdout
    swap, mounted = result.stdout.split("Раздел /dev/sda2")
    assert "Активный swap" in swap.split("Раздел /dev/sda1")[1]
    assert "Новый то…" in swap
    assert "Не смонтирован" not in swap.split("Раздел /dev/sda1")[1]
    assert label in mounted
    assert "/mnt/disk a" in mounted and "/opt" in mounted
    assert "Свободно: 1.00 ГБ из 2.00 ГБ" in mounted
    assert "UUID=abc" not in mounted
    records = subprocess.run(["sh", str(SCRIPT), "--records"], env=env, text=True, capture_output=True, check=True)
    assert f"device\t/dev/sda2\t2048\text4\t0\t{label}" in records.stdout
    assert "mount\t/mnt/disk a" in records.stdout
    assert "mount\t/opt" in records.stdout
