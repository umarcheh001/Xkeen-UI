from pathlib import Path

from scripts.panel_template_source import compose_panel_template


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = compose_panel_template(ROOT)
CSS = ROOT / "xkeen-ui/static/panel-operator.css"
SCRIPT = ROOT / "xkeen-ui/static/js/features/commands_list.js"
CORES_SCRIPT = ROOT / "xkeen-ui/static/js/features/cores_status.js"
PLAN = ROOT / "docs/panel-operator-redesign-completion-plan.md"
DOC = ROOT / "docs/panel-operator-stage4-commands.md"
INDEX = ROOT / "docs/README.md"


def test_commands_rows_keep_runtime_hooks_and_expose_string_action_model():
    text = TEMPLATE
    view = text[text.index('id="view-commands"') : text.index('<!-- Restart log -->')]
    # One template for XKeen commands and one for the panel's backup actions.
    for attr in ('class="command-item"', 'data-command="', 'data-action="run"', 'class="command-item-action"'):
        assert view.count(attr) == 2
    assert '{% for flag, command, label in backups %}' in view
    for command in ('entware-backup', 'backup-monitor', 'backup-monitor --verify'):
        assert f"'{command}'" in view
    for command in ('sysmon', 'memory-check', 'storage-dashboard', 'device-locks', 'version-check'):
        assert command not in view
    assert view.count('class="commands-column"') == 1
    assert "{% for column_indexes in command_column_indexes %}" in view


def test_commands_operator_layer_is_a_balanced_three_column_catalog():
    css = CSS.read_text(encoding="utf-8")
    stage = css[css.index("/* Commands: a balanced three-column catalog") : css.index("/* Logs are terminal-like")]
    for fragment in (
        "grid-template-columns: repeat(3, minmax(0, 1fr));",
        "gap: 12px;",
        "display: block;",
        ".commands-column",
        "flex-direction: column;",
        "grid-template-columns: minmax(126px, 0.38fr) minmax(0, 1fr) auto;",
        "display: none !important;",
        "border-bottom: 1px solid var(--op-border) !important;",
        ".command-item-action",
        "var(--op-data-muted)",
    ):
        assert fragment in stage
    assert "grid-template-columns: repeat(2, minmax(0, 1fr));" in CSS.read_text(encoding="utf-8")
    assert "grid-template-columns: minmax(0, 1fr);" in CSS.read_text(encoding="utf-8")
    assert "background: var(--op-accent) !important;" in stage
    assert "color: #fff !important;" in stage
    for legacy in ("border-radius: 999", "linear-gradient(", "transform: translate"):
        assert legacy not in stage


def test_commands_header_exposes_terminal_and_integrated_core_status():
    text = TEMPLATE
    view = text[text.index('id="view-commands"') : text.index('<!-- Restart log -->')]
    assert 'class="commands-header-actions"' in view
    assert view.count('<span class="commands-terminal-label">Открыть терминал</span>') == 2
    assert 'class="commands-status-panel"' in view
    assert 'class="commands-status-label">Ядра</span>' in view
    assert 'id="core-xray-state"' in view
    assert 'id="core-mihomo-state"' in view
    assert '<span>Проверить</span>' in view
    cores_script = CORES_SCRIPT.read_text(encoding="utf-8")
    assert "return 'GitHub недоступен';" in cores_script
    assert "setCoreState('xray'" in cores_script
    assert "setCoreState('mihomo'" in cores_script


def test_commands_runtime_uses_data_command_and_restores_busy_state():
    script = SCRIPT.read_text(encoding="utf-8")
    for fragment in (
        "el.getAttribute('data-command')",
        "const action = el.getAttribute('data-action') || 'run';",
        "el.setAttribute('aria-busy', 'true');",
        "el.classList.add('loading');",
        "actionNode.addEventListener('click'",
        "event.stopPropagation();",
        "actionNode.disabled = true;",
        "finally {",
        "el.removeAttribute('aria-busy');",
        "actionNode.disabled = false;",
    ):
        assert fragment in script
    assert "el.addEventListener('click'" not in script


def test_commands_closure_is_documented():
    plan = PLAN.read_text(encoding="utf-8")
    doc = DOC.read_text(encoding="utf-8")
    index = INDEX.read_text(encoding="utf-8")
    assert "задача «Commands» закрыта 29 июля 2026 года" in plan
    assert "[x] **Commands:**" in plan
    assert "panel-operator-stage4-commands.md" in plan
    assert "Статус: **задача «Commands» Этапа 4 закрыта 29 июля 2026 года**." in doc
    assert "## Action contract" in doc
    assert "## Автоматические проверки" in doc
    assert "panel-operator-stage4-commands.md" in index
