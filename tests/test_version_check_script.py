from __future__ import annotations

import json
import os
import re
import shutil
import site
import stat
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_SRC = REPO_ROOT / "xkeen-ui" / "tools" / "version_check.sh"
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


SH_PATH = _find_sh()
pytestmark = pytest.mark.skipif(not SH_PATH, reason="POSIX shell is not available")


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def _run_version_check(
    tmp_path: Path,
    component: str,
    *,
    build_info: dict[str, str] | None = None,
    xkeen_output: str | None = None,
    opkg_lines: list[str] | None = None,
    cache_ns: str = "v2",
    legacy_cache_entries: dict[str, str] | None = None,
    curl_payloads: dict[str, str] | None = None,
    offline: bool = True,
    extra_env: dict[str, str] | None = None,
    channel: str | None = None,
    mihomo_profile: dict[str, object] | None = None,
    mihomo_output: str = "Mihomo Meta v1.19.0",
    clear_cache: bool = False,
) -> str:
    project_dir = tmp_path / "xkeen-ui"
    tools_dir = project_dir / "tools"
    bin_dir = tmp_path / "bin"
    cache_dir = tmp_path / "cache"

    tools_dir.mkdir(parents=True)
    bin_dir.mkdir()
    cache_dir.mkdir()

    script_dst = tools_dir / "version_check.sh"
    _write_exec(script_dst, SCRIPT_SRC.read_text(encoding="utf-8"))
    if os.name == "nt":
        # Use the test interpreter and its user packages even under Python -I.
        user_site = Path(site.getusersitepackages()).as_posix()
        _write_exec(
            bin_dir / "python3",
            "#!/bin/sh\n"
            'code="$4"\nshift 4\n'
            f'exec "{Path(sys.executable).as_posix()}" -I -B -c '
            f'"import sys; sys.path.append(\'{user_site}\'); $code" "$@"\n',
        )

    services = SCRIPT_SRC.parents[1] / "services"
    (project_dir / "services").mkdir()
    shutil.copytree(services / "io", project_dir / "services" / "io")
    for module in [
        "__init__.py",
        "module_registry.py",
        "module_package_contract.py",
        "module_catalog_trust.py",
        "module_catalog_client.py",
        "module_update_channel.py",
    ]:
        shutil.copyfile(services / module, project_dir / "services" / module)

    if build_info is not None:
        (project_dir / "BUILD.json").write_text(json.dumps(build_info), encoding="utf-8")

    if channel:
        (project_dir / "module-update-channel.json").write_text(json.dumps({"channel": channel}), encoding="utf-8")
    if mihomo_profile:
        state = project_dir / "core-profiles" / "state.json"
        state.parent.mkdir()
        state.write_text(json.dumps({"mihomo": mihomo_profile}), encoding="utf-8")
    _write_exec(bin_dir / "mihomo", f"#!/bin/sh\nprintf '%s\\n' '{mihomo_output}'\n")

    if xkeen_output is not None:
        _write_exec(
            bin_dir / "xkeen",
            "#!/bin/sh\n"
            "if [ \"$1\" = \"-v\" ] || [ \"$1\" = \"--version\" ]; then\n"
            f"  printf '%s\\n' '{xkeen_output}'\n"
            "  exit 0\n"
            "fi\n"
            "exit 1\n",
        )

    if opkg_lines is not None:
        body = ["#!/bin/sh", "if [ \"$1\" = \"list-installed\" ]; then"]
        for line in opkg_lines:
            body.append(f"  printf '%s\\n' '{line}'")
        body.extend(["  exit 0", "fi", "exit 0", ""])
        _write_exec(bin_dir / "opkg", "\n".join(body))

    if curl_payloads is not None or not component:
        body = [
            "#!/bin/sh",
            "url=\"$@\"",
        ]
        for url, payload in (curl_payloads or {}).items():
            body.extend(
                [
                    f"printf '%s' \"$url\" | grep -F -- '{url}' >/dev/null 2>&1 && {{ printf '%s' '{payload}'; exit 0; }}",
                ]
            )
        body.extend(["exit 1", ""])
        _write_exec(bin_dir / "curl", "\n".join(body))

    if legacy_cache_entries:
        for key, value in legacy_cache_entries.items():
            (cache_dir / key).write_text(value, encoding="utf-8")

    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["XKEEN_UI_CACHE_DIR"] = cache_dir.as_posix()
    env["XKEEN_UI_CACHE_NS"] = cache_ns
    env["XKEEN_UI_STATE_DIR"] = project_dir.as_posix()
    env.pop("XKEEN_UI_UPDATE_CHANNEL", None)
    env.pop("XKEEN_UI_UPDATE_REPO", None)
    env.pop("XKEEN_UI_GITHUB_TOKEN", None)
    env.update(extra_env or {})

    # Git Bash prepends its own curl to PATH at startup.
    args = [SH_PATH, "-c", 'PATH="$(cd "$1" && pwd):$PATH"; shift; . "$0"', str(script_dst), bin_dir.as_posix()]
    if offline:
        args.append("--offline")
    if clear_cache:
        args.append("--clear-cache")
    if component:
        args.extend(["--component", component])

    result = subprocess.run(
        args,
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    return _strip_ansi(result.stdout)


def test_version_check_reads_panel_version_from_build_json(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path,
        "xkeen-ui",
        build_info={"version": "v1.7.7", "repo": "umarcheh001/Xkeen-UI"},
    )

    assert "xkeen-ui" in output
    assert "1.7.7" in output
    assert "7.7" not in output.replace("1.7.7", "")
    assert "╔" in output
    assert "╚" in output


def test_version_check_reads_xkeen_version_from_cli_output(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path,
        "xkeen",
        xkeen_output="XKeen 1.1.3.10 Beta (build time: 2026-03-01 15:09:25 MSK)",
    )

    assert "xkeen" in output
    assert "1.1.3.10 Beta" in output
    assert "3.10 Beta" not in output.replace("1.1.3.10 Beta", "")


def test_version_check_reads_colored_xkeen_banner_after_blank_line(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path,
        "xkeen",
        xkeen_output="\n  \x1b[93mXKeen 2.3 Beta\x1b[0m (время сборки: 2026-12-29 21:18:49 MSK)\nMihomo 26.12.30",
    )
    assert "2.3 Beta" in output
    assert "26.12.30" not in output


def test_version_check_lists_installed_entware_packages(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path,
        "entware",
        opkg_lines=[
            "bash - 5.2.37-1",
            "xray-core - 25.10.15-1",
        ],
    )

    assert "2" in output
    assert "bash" in output
    assert "5.2.37-1" in output
    assert "xray-core" in output
    assert "25.10.15-1" in output


def test_version_check_ignores_legacy_cached_bad_ui_version(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path,
        "xkeen-ui",
        build_info={"version": "v1.7.7", "repo": "umarcheh001/Xkeen-UI"},
        legacy_cache_entries={"github_umarcheh001_Xkeen-UI": "7.7"},
        curl_payloads={
            "https://api.github.com/repos/umarcheh001/Xkeen-UI/releases/latest":
                '{"tag_name":"v1.7.7"}'
        },
        offline=False,
    )

    assert "1.7.7" in output
    assert "7.7" not in output.replace("1.7.7", "")


def test_version_check_reads_the_latest_version_from_the_web_redirect_not_the_api(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path,
        "xkeen-ui",
        build_info={"version": "v1.7.7", "repo": "umarcheh001/Xkeen-UI"},
        curl_payloads={
            "https://github.com/umarcheh001/Xkeen-UI/releases/latest":
                "HTTP/2 302\r\nlocation: https://github.com/umarcheh001/Xkeen-UI/releases/tag/v1.8.0\r\n",
            "https://api.github.com/repos/umarcheh001/Xkeen-UI/releases/latest":
                '{"tag_name":"v9.9.9"}',
        },
        offline=False,
    )

    assert "1.8.0" in output
    assert "9.9.9" not in output


@pytest.mark.parametrize("channel, expected", [("stable", "3.2.1"), ("prerelease", "3.2.1-beta.10")])
def test_version_check_respects_selected_panel_channel(tmp_path: Path, channel: str, expected: str) -> None:
    releases = [
        {"tag_name": "v3.2.1-beta.20", "draft": True, "prerelease": True},
        {"tag_name": "v3.2.1", "draft": False, "prerelease": False},
        {"tag_name": "v3.2.1-beta.5", "draft": False, "prerelease": True},
        {"tag_name": "v3.2.1-beta.10", "draft": False, "prerelease": True},
    ]
    output = _run_version_check(
        tmp_path, "ui", offline=False, channel=channel,
        build_info={"version": "3.2.1-beta.4+build.2", "channel": "stable"},
        extra_env={"XKEEN_UI_UPDATE_CHANNEL": "prerelease"},
        legacy_cache_entries={
            f"version-check_v2_github_{'prerelease' if channel == 'stable' else 'panel_stable'}_umarcheh001_Xkeen-UI":
                "9.9.9",
        },
        curl_payloads={
            "https://github.com/umarcheh001/Xkeen-UI/releases/latest":
                "HTTP/2 302\r\nlocation: https://github.com/umarcheh001/Xkeen-UI/releases/tag/v3.2.1\r\n",
            "https://api.github.com/repos/umarcheh001/Xkeen-UI/releases?per_page=10": json.dumps(releases),
        },
    )
    assert channel in output
    assert f"3.2.1-beta.4+build.2  ->  {expected}  обновление доступно" in output


def test_version_check_offline_keeps_complete_tag_and_only_counts_packages(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path, "", build_info={"version": "v3.2.1-beta.4"},
        opkg_lines=["bash - 5.2.37-1", "xray-core - 25.10.15-1"],
    )
    assert "3.2.1-beta.4" in output
    assert re.search(r"Установлено\s+2\b", output)
    assert "bash" not in output
    assert "xray-core" not in output


@pytest.mark.parametrize("profile", [
    {"installed_profile_id": "vernesong"},
    {"selected_profile_id": "vernesong", "selected_explicit": True},
    {"selected_profile_id": "official", "selected_explicit": True, "installed_profile_id": "vernesong"},
])
def test_version_check_avoids_official_comparison_for_mihomo_forks(tmp_path: Path, profile: dict) -> None:
    output = _run_version_check(
        tmp_path, "mihomo", offline=False, mihomo_profile=profile,
        curl_payloads={"MetaCubeX/mihomo": '{"tag_name":"v9.9.9"}'},
    )
    assert "vernesong" in output
    assert "Сравнение недоступно" in output
    assert "9.9.9" not in output


def test_version_check_preserves_mihomo_alpha_commit(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path, "mihomo", offline=False,
        mihomo_output="Mihomo Meta alpha-94b13ae linux arm64 with go1.25.1",
        curl_payloads={"MetaCubeX/mihomo": '{"tag_name":"v9.9.9"}'},
    )
    assert "alpha-94b13ae" in output
    assert "official-prerelease" in output
    assert "Сравнение недоступно" in output
    assert "9.9.9" not in output


def test_version_check_clears_only_owned_cache_files(tmp_path: Path) -> None:
    own = "version-check_v2_github_panel_stable_umarcheh001_Xkeen-UI"
    others = ["v2_github_other", "version-check_v2_other", "version-check_v3_github_stable_Xray", "settings.json"]
    _run_version_check(tmp_path, "", clear_cache=True, legacy_cache_entries={name: "data" for name in [own, *others]})
    assert {file.name for file in (tmp_path / "cache").iterdir()} == set(others)


def test_version_check_sends_the_configured_token_to_the_api(tmp_path: Path) -> None:
    output = _run_version_check(
        tmp_path,
        "xkeen-ui",
        build_info={"version": "v1.7.7", "repo": "umarcheh001/Xkeen-UI"},
        curl_payloads={"Authorization: Bearer secret-token": '{"url":"https://example.test","tag_name":"v1.8.0"}'},
        offline=False,
        extra_env={"XKEEN_UI_GITHUB_TOKEN": "secret-token"},
    )

    assert "1.8.0" in output
