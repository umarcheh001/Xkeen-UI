from __future__ import annotations

from tests.support.style_sources import read_style_source

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from scripts.panel_template_source import compose_panel_template


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "xkeen-ui/templates/panel.html"
OPERATOR_CSS = ROOT / "xkeen-ui/static/panel-operator.css"
LEGACY_CSS = ROOT / "xkeen-ui/static/styles.css"
GENERATOR = ROOT / "scripts/generate_panel_operator_inventory.py"
SNAPSHOT = ROOT / "docs/panel-operator-stage0-inventory.json"
CONTRACT_DOC = ROOT / "docs/panel-operator-stage0-contract.md"
PLAN_DOC = ROOT / "docs/panel-operator-redesign-completion-plan.md"
DOCS_INDEX = ROOT / "docs/README.md"

EXPECTED_VIEWS = {"routing", "mihomo", "xkeen", "xray-logs", "commands", "files"}
EXPECTED_ENGINES = {"codemirror", "monaco"}
EXPECTED_VIEWPORTS = {
    (1920, 1080),
    (1440, 900),
    (1280, 720),
    (1024, 768),
    (390, 844),
    (360, 800),
}


def _split_selector_list(prelude: str) -> list[str]:
    selectors: list[str] = []
    start = 0
    paren_depth = 0
    bracket_depth = 0
    quote: str | None = None
    escaped = False
    for index, char in enumerate(prelude):
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == "(":
            paren_depth += 1
        elif char == ")":
            paren_depth = max(0, paren_depth - 1)
        elif char == "[":
            bracket_depth += 1
        elif char == "]":
            bracket_depth = max(0, bracket_depth - 1)
        elif char == "," and paren_depth == 0 and bracket_depth == 0:
            selectors.append(prelude[start:index].strip())
            start = index + 1
    selectors.append(prelude[start:].strip())
    return selectors


def _generate(tmp_path: Path) -> dict[str, object]:
    output = tmp_path / "panel-operator-stage0-inventory.generated.json"
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--root", str(ROOT), "--json-out", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return json.loads(output.read_text(encoding="utf-8"))


def test_stage0_inventory_snapshot_is_reproducible(tmp_path):
    payload = _generate(tmp_path)
    assert SNAPSHOT.is_file(), "Stage 0 inventory snapshot must be committed under docs/"
    assert payload == json.loads(SNAPSHOT.read_text(encoding="utf-8")), (
        "docs/panel-operator-stage0-inventory.json must match the generator output"
    )


def test_accordion_inventory_requires_every_aria_controls_target(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from scripts.generate_panel_operator_inventory import TemplateParser, _build_accordions

    parser = TemplateParser()
    parser.feed('<button aria-expanded="false" aria-controls="summary chips"></button>'
                '<div id="summary"></div><div id="chips"></div>')
    assert _build_accordions(parser.elements)[0]["target_present"] is True
    assert _build_accordions(parser.elements[:-1])[0]["target_present"] is False


def test_stage0_inventory_covers_views_accordions_engines_and_all_modals(tmp_path):
    payload = _generate(tmp_path)

    views = payload["top_level_views"]
    assert {item["name"] for item in views} == EXPECTED_VIEWS
    assert all(item["target_present"] for item in views)
    assert all(item["states"] for item in views)

    accordions = payload["accordions"]
    assert not any(item["target_id"] == "mihomo-profile-review-details" for item in accordions)
    assert len(accordions) == 30
    assert {
        "commands-cores-content", "mihomo-hwid-diag-body", "mihomo-hwid-preview-body",
        "mihomo-profiles-panel", "routing-dat-contents-items-pane", "routing-dat-contents-tags-pane",
        "terminal-search-row", "ui-settings-sections",
    } <= {item["target_id"] for item in accordions}
    assert all(item["target_id"] and item["target_present"] for item in accordions)
    assert all(item["states"] == ["collapsed", "expanded"] for item in accordions)
    log_tools = next(item for item in accordions if item["control_id"] == "mihomo-log-mobile-tools")
    assert log_tools["target_id"].split() == ["mihomo-log-summary", "mihomo-log-chips"]
    xray_tools = next(item for item in accordions if item["control_id"] == "xray-log-mobile-tools")
    assert xray_tools["target_id"].split() == ["xray-log-summary", "xray-log-chips"]
    xray_search = next(item for item in accordions if item["control_id"] == "xray-log-mobile-search")
    assert xray_search["target_id"] == "xray-log-filter"
    assert xray_search["initial_expanded"] is False
    # the diagnostics window's menu replaced the old DNS guidance disclosure
    more_menu = next(item for item in accordions if item["control_id"] == "xk-resource-more")
    assert more_menu["target_id"] == "xk-resource-more-menu"
    assert more_menu["initial_expanded"] is False
    assert not any(item["control_id"] == "xk-internet-check-dns-row" for item in accordions)

    engines = payload["editor_engines"]
    assert set(engines["valid"]) == EXPECTED_ENGINES
    assert engines["default"] == "codemirror"
    assert len(engines["selectors"]) == 9
    assert {
        "id": "mihomo-profile-preview-engine-select",
        "default": "codemirror",
        "valid_values": ["codemirror", "monaco"],
    } in engines["selectors"]

    modal_inventory = payload["modal_inventory"]
    assert modal_inventory["count"] == 53
    assert modal_inventory["missing_family_ids"] == []
    assert modal_inventory["stale_family_ids"] == []
    assert set(modal_inventory["family_counts"]) == {
        "confirm-compact-form",
        "editor-workbench",
        "master-detail",
        "drawer-help",
    }
    assert all(item["states"] for item in modal_inventory["items"])
    assert all(item["operator_family"] == item["family"] for item in modal_inventory["items"])
    assert all(item["icon_inventory"]["close_control_count"] == 1 for item in modal_inventory["items"])
    assert all(item["icon_inventory"]["close_icons"] == ["close"] for item in modal_inventory["items"])
    assert all(not item["icon_inventory"]["icon_only_without_accessible_name"] for item in modal_inventory["items"])
    assert all(not item["icon_inventory"]["legacy_glyph_controls"] for item in modal_inventory["items"])


def test_stage0_inventory_classifies_all_inline_styles_and_dom_hooks(tmp_path):
    payload = _generate(tmp_path)
    inline = payload["inline_styles"]
    dom = payload["dom_contract"]

    # Moving disk refresh into the header removed its inline-styled wrapper.
    assert inline["attribute_count"] == 194
    assert sum(inline["attribute_kind_counts"].values()) == inline["attribute_count"]
    assert inline["attribute_kind_counts"]["state-visibility-hook"] > 0
    assert inline["attribute_kind_counts"]["presentation-geometry"] > 0
    assert inline["attribute_kind_counts"]["mixed-state-and-presentation"] > 0
    assert inline["declaration_kind_counts"]["state-visibility"] > 0
    assert inline["declaration_kind_counts"]["presentation-geometry"] > 0

    assert dom["id_count"] == dom["unique_id_count"]
    assert dom["duplicate_ids"] == []
    assert dom["data_attribute_count"] > 0
    assert dom["hidden_runtime_node_count"] > 0
    assert dom["js_referenced_template_id_count"] > 0
    for required_id in (
        "json-editor-file-label",
        "inbounds-file-code",
        "outbounds-file-code",
    ):
        assert required_id in dom["ids"]


def test_operator_stylesheet_is_last_owned_and_fully_scoped():
    template = compose_panel_template(ROOT)
    operator_css = read_style_source(OPERATOR_CSS)
    legacy_css = LEGACY_CSS.read_text(encoding="utf-8")

    stylesheet_tags = re.findall(
        r"<link\b[^>]*\brel=[\"']stylesheet[\"'][^>]*>", template, flags=re.IGNORECASE | re.DOTALL
    )
    assert stylesheet_tags
    # A stylesheet of an optional module comes only with the module and refines
    # the operator styles, so it may follow them; nothing of the core may.
    module_stylesheets = ("server-diagnostics.css",)
    core_tags = [tag for tag in stylesheet_tags if not any(name in tag for name in module_stylesheets)]
    assert "panel-operator.css" in core_tags[-1]
    assert stylesheet_tags[len(core_tags):] == [
        tag for tag in stylesheet_tags if any(name in tag for name in module_stylesheets)
    ]
    assert template.count("panel-operator.css") == 1
    assert re.search(r"<body\b[^>]*\bclass=[\"'][^\"']*\bpanel-page\b", template)

    # Existing panel blocks in styles.css are legacy debt and are frozen by a
    # normalized block digest. New redesign rules have panel-operator.css as
    # their only owner.
    assert "panel-operator.css" not in legacy_css
    without_legacy_comments = re.sub(r"/\*.*?\*/", "", legacy_css, flags=re.DOTALL)
    legacy_blocks = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", without_legacy_comments):
        prelude = " ".join(match.group(1).split())
        declarations = " ".join(match.group(2).split())
        if "body.panel-page" in prelude:
            legacy_blocks.append(f"{prelude}{{{declarations}}}")
    legacy_digest = hashlib.sha256(("\n".join(legacy_blocks) + "\n").encode("utf-8")).hexdigest()
    assert "compact blue retune" not in legacy_css
    assert "body.panel-page::before" not in without_legacy_comments
    assert not re.search(r"#[\da-f]{3,8}\b|rgba?\(|gradient\(", "\n".join(
        block.partition("{")[2] for block in legacy_blocks
    ), re.IGNORECASE)
    assert len(legacy_blocks) == 346
    assert legacy_digest == "ce3fae7a46e0eb176781fd5660341879df6aec6c3fe2b29634f9a7fdbcff6930"

    without_comments = re.sub(r"/\*.*?\*/", "", operator_css, flags=re.DOTALL)
    # Animation steps are not selectors. Scope is enforced on the rule that
    # attaches the animation, just like @media wrappers below.
    without_comments = re.sub(
        r"@keyframes\s+[\w-]+\s*\{(?:[^{}]|\{[^{}]*\})*\}",
        "", without_comments,
    )
    unscoped: list[str] = []
    for match in re.finditer(r"([^{}]+)\{", without_comments):
        prelude = match.group(1).strip()
        if not prelude or prelude.startswith("@"):
            continue
        for selector in _split_selector_list(prelude):
            selector = selector.strip()
            if selector and "body.panel-page" not in selector:
                unscoped.append(selector)
    assert unscoped == [], f"operator selectors must stay scoped to body.panel-page: {unscoped[:5]}"


def test_all_twelve_stage0_visual_baselines_are_present_and_match_viewports(tmp_path):
    payload = _generate(tmp_path)
    captures = payload["visual_baselines"]["captures"]
    assert len(captures) == 12
    assert {item["theme"] for item in captures} == {"dark", "light"}
    assert {tuple(item["viewport"]) for item in captures} == EXPECTED_VIEWPORTS
    for item in captures:
        assert item["present"], f"missing baseline: {item['path']}"
        assert item["sha256"], f"baseline has no digest: {item['path']}"
        assert item["png_size"] == item["viewport"], f"baseline dimensions drifted: {item['path']}"


def test_stage0_closure_is_reflected_in_documentation():
    contract = CONTRACT_DOC.read_text(encoding="utf-8")
    plan = PLAN_DOC.read_text(encoding="utf-8")
    index = DOCS_INDEX.read_text(encoding="utf-8")

    for fragment in (
        "Статус: **Этап 0 закрыт 28 июля 2026 года**.",
        "## Матрица top-level views",
        "## Матрица modal families",
        "## Классификация inline-style",
        "## Visual baseline",
        "Критерий завершения выполнен",
    ):
        assert fragment in contract
    for fragment in (
        "### Этап 0. Зафиксировать контракт и матрицу состояний — закрыт",
        "Критерий завершения: **выполнен**",
        "panel-operator-stage0-inventory.json",
    ):
        assert fragment in plan
    for fragment in (
        "panel-operator-redesign-completion-plan.md",
        "panel-operator-stage0-contract.md",
        "panel-operator-stage0-inventory.json",
    ):
        assert fragment in index


def test_top_level_styles_do_not_restore_the_retired_navy_palette():
    static = ROOT / "xkeen-ui/static"
    navy = re.compile(r"#(?:020617|0f172a|030814|010409)\b|rgba?\(\s*2,\s*6,\s*23\b", re.I)
    for name in (
        "styles.css", "panel-operator.css", "operator-tokens.css", "page-shell.css",
        "devtools.css", "devtools-operator.css", "modules-manager.css", "mihomo.module.css",
        "auth-operator.css", "notification-center.css", "server-diagnostics.css",
    ):
        assert not navy.search((static / name).read_text(encoding="utf-8")), name
