"""Pure-stdlib regression tests for 2026-12-29 stock war room review (SD8)."""
import ast
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import stock_day  # noqa: E402

APP_PATH = ROOT / 'app.py'
SD7_VERSION = 'V1.2-exec2-test-sd7-rr12'
SD8_VERSION = 'V1.2-exec2-test-sd8-rr12'


def _tick_fn(price):
    for ceiling, step_size in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < ceiling:
            return step_size
    return 5.0


def _move(price, steps):
    return round(price + steps * _tick_fn(price), 2)


def _round(price):
    t = _tick_fn(price)
    return round(round(price / t) * t, 2)


def _base_pullback(**overrides):
    row = {
        '_daytrade_data_time': '2026/12/29 09:20:00',
        '_daytrade_open_confirmed': True,
        '_daytrade_adaptive': True,
        '_data_stale': False,
        '_daytrade_guard_ready': True,
        '_daytrade_guard_pullback_zone': True,
        '_daytrade_guard_crosses': 1,
        '_daytrade_guard_reason': '',
        '_daytrade_close': 194.5,
        '_daytrade_vwap': 193.0,
        '_daytrade_open': 192.0,
        '_risk_atr14': 17.25,
        '_daytrade_session_high': 198.0,
        '_daytrade_session_low': 190.5,
        '_daytrade_pullback_low': 192.5,
        '_daytrade_pullback_high': 195.5,
        '_daytrade_last_bar_high': 195.0,
        '_daytrade_last_bar_low': 192.5,
        '_daytrade_last_bar_close': 194.5,
        '_daytrade_prev_bar_close': 194.0,
        '_daytrade_volume_ratio': 1.25,
        '_daytrade_recent_volume_ratio': 1.05,
        '_交易日漲停價': 210.0,
        '_交易日跌停價': 172.0,
        '_ma5': 189.0,
        '_stock_market_bias': '偏多',
    }
    row.update(overrides)
    return row


def test_sd8_pullback_blocks_early_open_far_entry_vwap_and_weak_pretrigger():
    # Well-formed 09:10+ pullback passes
    ok = stock_day.pullback_setup(_base_pullback(), '多頭', _move, _round, _tick_fn)
    assert ok is not None and ok['label'] == 'VWAP回測轉折'

    # 12/29 2464: 09:09 early open (< 09:10) blocked; 09:10 allowed
    early = _base_pullback(_daytrade_data_time='2026/12/29 09:09:03')
    assert stock_day.pullback_setup(early, '多頭', _move, _round, _tick_fn) is None
    at_0910 = _base_pullback(_daytrade_data_time='2026/12/29 09:10:00')
    assert stock_day.pullback_setup(at_0910, '多頭', _move, _round, _tick_fn) is not None

    # 12/29 2464: entry=196.0 is +1.55% above vwap=193.0 (> 1.5%)
    far_entry = _base_pullback(_daytrade_last_bar_high=195.5)
    assert stock_day.pullback_setup(far_entry, '多頭', _move, _round, _tick_fn) is None

    # 12/29 2464: pre-trigger (close < entry) with recent_volume_ratio=0.87 (< 0.90)
    weak_pretrigger = _base_pullback(_daytrade_recent_volume_ratio=0.87)
    assert stock_day.pullback_setup(weak_pretrigger, '多頭', _move, _round, _tick_fn) is None
    # Missing recent ratio: vol=0.8 blocked, vol=1.5 allowed
    assert stock_day.pullback_setup(_base_pullback(_daytrade_recent_volume_ratio=None, _daytrade_volume_ratio=0.8), '多頭', _move, _round, _tick_fn) is None
    assert stock_day.pullback_setup(_base_pullback(_daytrade_recent_volume_ratio=None, _daytrade_volume_ratio=1.5), '多頭', _move, _round, _tick_fn) is not None

    # Flat non-turning bar (close == last_close and last_close <= prev_close) rejected
    flat = _base_pullback(_daytrade_close=194.5, _daytrade_last_bar_close=194.5, _daytrade_prev_bar_close=194.5)
    assert stock_day.pullback_setup(flat, '多頭', _move, _round, _tick_fn) is None

    # Entry exceeding counter-MA5 >= 5% rejected even if close is just inside (short entry > MA5)
    short_ma5_row = _base_pullback(
        _daytrade_close=73.8,
        _daytrade_vwap=74.0,
        _daytrade_open=76.0,
        _risk_atr14=5.2,
        _daytrade_session_high=77.0,
        _daytrade_session_low=73.0,
        _daytrade_pullback_low=73.2,
        _daytrade_pullback_high=75.0,
        _daytrade_last_bar_high=74.8,
        _daytrade_last_bar_low=74.1,
        _daytrade_last_bar_close=73.8,
        _daytrade_prev_bar_close=74.2,
        _交易日漲停價=82.0,
        _交易日跌停價=66.0,
        _ma5=70.4,  # close=73.8 is +4.83% above ma5, entry=74.0 is +5.11% above ma5
        _stock_market_bias='偏空',
    )
    assert stock_day.pullback_setup(short_ma5_row, '空頭', _move, _round, _tick_fn) is None


def test_sd8_blocks_dead_volume_in_pullback_and_orb_failure():
    # 12/29 6588: vol=0.23 bypassed old OR recent >= 0.85
    dead_pb = _base_pullback(
        _daytrade_data_time='2026/12/29 09:52:13',
        _daytrade_close=89.0,
        _daytrade_vwap=88.26,
        _daytrade_open=87.5,
        _risk_atr14=8.0,
        _daytrade_session_high=91.0,
        _daytrade_session_low=87.0,
        _daytrade_pullback_low=88.0,
        _daytrade_pullback_high=89.5,
        _daytrade_last_bar_high=89.0,
        _daytrade_last_bar_low=88.2,
        _daytrade_last_bar_close=89.0,
        _daytrade_prev_bar_close=88.6,
        _交易日漲停價=97.0,
        _交易日跌停價=79.0,
        _ma5=87.3,
        _daytrade_volume_ratio=0.23,
        _daytrade_recent_volume_ratio=1.65,
    )
    assert stock_day.pullback_setup(dead_pb, '多頭', _move, _round, _tick_fn) is None
    assert stock_day.pullback_setup({**dead_pb, '_daytrade_volume_ratio': 0.45}, '多頭', _move, _round, _tick_fn) is not None

    # 12/29 6588: orb_failure with vol=0.22 rejected; vol=0.45 with recent >= 1.15 allowed
    dead_orb = {
        **dead_pb,
        '_daytrade_data_time': '2026/12/29 09:50:03',
        '_daytrade_phase': '開盤區間完成',
        '_daytrade_or_high': 92.0,
        '_daytrade_or_low': 86.0,
        '_daytrade_or_failed_low': True,
        '_daytrade_confirmation': '多頭',
        '_daytrade_volume_ratio': 0.22,
        '_daytrade_recent_volume_ratio': 1.41,
    }
    assert stock_day.orb_failure_setup(dead_orb, '多頭', _move, _round, _tick_fn) is None
    assert stock_day.orb_failure_setup({**dead_orb, '_daytrade_volume_ratio': 0.45}, '多頭', _move, _round, _tick_fn) is not None
    # Counter-MA5 >= 5% at orb entry blocked
    assert stock_day.orb_failure_setup(
        {**dead_orb, '_daytrade_volume_ratio': 0.45, '_ma5': 95.0},
        '多頭', _move, _round, _tick_fn,
    ) is None


def test_sd8_version_inheritance_and_weakness_kind_isolation():
    row_sd8 = {
        '市場': '股票', '策略': '當沖', '策略版本': SD8_VERSION,
        '策略類型': '回測支撐／壓力型', '方向': '多頭', '進場價': 100.0,
        '模擬進場價': 100.0, '停損價': 90.0, '初始風險': 10.0, 'MFE(R)': 0.0,
    }
    row_sd7 = {**row_sd8, '策略版本': SD7_VERSION}
    assert stock_day.enabled(row_sd8) and stock_day.sd7(row_sd8) and stock_day.sd8(row_sd8)
    assert stock_day.enabled(row_sd7) and stock_day.sd7(row_sd7) and not stock_day.sd8(row_sd7)

    entered = datetime.fromisoformat('2026-12-29T09:30:00+08:00')
    ts = entered + timedelta(seconds=301)
    q_noise = {'指標快照': {'VWAP': 95.0}}
    # SD8 回測支撐／壓力型 suppresses 0.22R noise while above VWAP; SD7 retains legacy exit
    assert stock_day.weakness(row_sd8, q_noise, ts, entered, 1, 97.8, None) == ''
    assert stock_day.weakness(row_sd8, q_noise, ts, entered, 1, 96.5, None) == '突破未守穩'
    assert stock_day.weakness(row_sd7, q_noise, ts, entered, 1, 97.8, None) == '突破未守穩'


def test_app_sd8_version_ui_notes_and_fingerprinted_docstrings(monkeypatch):
    source = APP_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(APP_PATH))

    def func_node(name):
        return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)

    fn_node = func_node('get_model_rules_version')
    fn_node.decorator_list = []
    dummy = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, 'futures_day', SimpleNamespace(
        plan_intraday_setup=dummy, floor_distance=dummy, weakness=dummy,
    ))
    fn_ns = dict(
        MODEL_VERSION='V1.2', PROTECTION_POLICY='p', STOCK_PATTERN_RULES={},
        data_version=lambda x: '0123456789abcdef', stock_day=stock_day,
        inspect=SimpleNamespace(getsource=lambda f: 'def f(): pass'),
        **{name: dummy for name in (
            'determine_stock_direction', 'calculate_risk_filter_result', 'calculate_daytrade_filter_result',
            'build_trade_plan', 'calculate_entry_confidence', 'stock_daily_pattern', 'stock_pattern_plan',
            'stock_pattern_confirmation', 'calculate_futures_strategy_levels', 'enrich_futures_strategy_rows',
            'model_tracking_samples', 'strategy_execution_terms', 'check_plan_execution',
            'entry_economics', 'executable_entry_band',
        )},
    )
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), str(APP_PATH), 'exec'), fn_ns)
    assert fn_ns['get_model_rules_version'](True).endswith('-sd9-rr12')
    assert fn_ns['get_model_rules_version'](False).endswith('-fd2')

    stock_exp = ast.get_source_segment(source, func_node('render_stock_strategy_explanation'))
    assert 'SD8' in stock_exp and 'SD6' in stock_exp and 'VWAP 回測轉折' in stock_exp

    model_room_src = ast.get_source_segment(source, func_node('render_model_tracking_room'))
    col_cfg_src = ast.get_source_segment(source, func_node('_model_column_config'))
    for token in ('SD8', 'IG7', '反向突破', '主動收緊保利'):
        assert token in model_room_src
    for token in ('SD8', 'IG7', '反向收緊保利'):
        assert token in col_cfg_src

    assert ast.get_docstring(func_node('calculate_risk_filter_result')) == (
        '建立風險篩選預覽資料；不會改寫原本的選股資料或下單行為。'
    )
    assert ast.get_docstring(func_node('calculate_daytrade_filter_result')) == (
        '建立當沖用的盤中預覽；分數代表條件一致性，並非交易指令。'
    )
