"""Regression test ensuring indep_direction is initialized when risk_preview_enabled is False."""
import ast
from pathlib import Path

APP_PATH = Path(__file__).resolve().parents[1] / 'app.py'


def test_indep_direction_initialized_outside_risk_preview_guard():
    source = APP_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(APP_PATH))

    container_node = None
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == 'risk_preview_enabled':
            # Find the stock independent section containing the indep_direction radio widget.
            segment = ast.get_source_segment(source, node) or ''
            if 'key="indep_risk_direction"' in segment:
                container_node = node
                break

    assert container_node is not None, 'Could not find if risk_preview_enabled block for indep_risk_direction'

    # Locate the parent st.container() `with` block owning that `if risk_preview_enabled:`.
    parent_body = None
    for node in ast.walk(tree):
        for field in ('body', 'orelse'):
            items = getattr(node, field, None)
            if isinstance(items, list) and container_node in items:
                parent_body = items
                break
        if parent_body is not None:
            break

    assert parent_body is not None
    if_index = parent_body.index(container_node)
    prior_assigns = {
        target.id
        for stmt in parent_body[:if_index]
        if isinstance(stmt, ast.Assign)
        for target in stmt.targets
        if isinstance(target, ast.Name)
    }
    assert 'indep_strategy_mode' in prior_assigns
    assert 'indep_compact_table' in prior_assigns
    assert 'indep_direction' in prior_assigns

    # Execute the initialization snippet alone to confirm fallback works without indep_risk_direction.
    init_stmt = next(
        stmt for stmt in parent_body[:if_index]
        if isinstance(stmt, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == 'indep_direction' for t in stmt.targets)
    )
    class _ST:
        session_state = {}
    ns = {'st': _ST}
    exec(compile(ast.Module(body=[init_stmt], type_ignores=[]), str(APP_PATH), 'exec'), ns)
    assert ns['indep_direction'] == '系統自動'

    _ST.session_state = {'indep_risk_direction': '多'}
    exec(compile(ast.Module(body=[init_stmt], type_ignores=[]), str(APP_PATH), 'exec'), ns)
    assert ns['indep_direction'] == '多'
