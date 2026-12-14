"""Exercise the real index fragment across fresh and stale UI refreshes."""
import ast
import textwrap

from streamlit.testing.v1 import AppTest

from test_core_calculations import APP_PATH


def test_status_does_not_shift_cards_or_remove_alerts():
    source = APP_PATH.read_text(encoding="utf8")
    helpers = "\n".join(ast.unparse(node) for node in ast.parse(source).body
                        if isinstance(node, ast.FunctionDef) and node.name in {
                            "render_short_wave_status", "_safe_number", "render_index_plan_metric_cards"})
    start = source.index("            @st.fragment(run_every=interval)")
    end = source.index("    with tab_fibo_thermometer:", start)
    fragment = textwrap.dedent(source[start:end])
    script = """
import streamlit as st
from datetime import datetime
import html, math, pytz
option_page, record_enabled, seconds, interval = False, True, 2, 2
thermometer_data = []
def intraday_auto_interval(*args):
    return interval
def index_operation_snapshot(*args):
    return dict(fresh=st.session_state.get("fresh", True), live_price=39089)
def render_operation_plan(seed, option, sec, snap, enabled):
    row = dict(代碼="TMFL6", 原始計畫ID="abcdef1234", 短波鎖定=True, 方向="偏空",
               進場價=39059, 狀態="等待進場")
    if not snap["fresh"]:
        row.update(提醒觸發價=39058, 狀態="訊號失效", 訊號失效原因="失效<test>")
    render_short_wave_status({}, snap, row)
    render_index_plan_metric_cards([("短波進場點", "39,059")])
"""
    app = AppTest.from_string(script + helpers + "\n" + fragment, default_timeout=15)
    for fresh in (True, False, True):
        app.session_state["fresh"] = fresh
        app.run()
        assert not app.exception
        assert len(app.caption) == 1
        assert ("等待最新串流" in app.caption[0].value) == (not fresh)
        assert len(app.markdown) == 2
        assert "短波進場點" in app.markdown[1].value
        status = app.markdown[0].value
        assert ("失效&lt;test&gt;" in status) == (not fresh)
        assert ("觸發價 39,058" in status) == (not fresh)
