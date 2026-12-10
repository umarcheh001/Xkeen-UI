from pathlib import Path

from scripts import run_changed_tests
from scripts.run_changed_tests import ROOT, requires_python_tests, select


def test_shared_mihomo_proxy_config_selects_route_tests():
    selected = {
        path.relative_to(ROOT).as_posix()
        for path in select([Path("xkeen-ui/services/mihomo_proxy_config.py")])
    }

    assert "tests/test_mihomo_node_import_route.py" in selected


def test_unmatched_python_source_requires_an_explicit_test_result():
    assert requires_python_tests([Path("xkeen-ui/services/new_feature.py")])
    assert not requires_python_tests([Path("docs/new_feature.md")])


def test_unmatched_python_source_returns_failure_instead_of_skipping(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["run_changed_tests.py"])
    monkeypatch.setattr(run_changed_tests, "changed_files", lambda _since: [Path("xkeen-ui/services/new_feature.py")])
    monkeypatch.setattr(run_changed_tests, "select", lambda _changed: [])

    assert run_changed_tests.main() == 2
    assert "No related Python tests were selected" in capsys.readouterr().err
