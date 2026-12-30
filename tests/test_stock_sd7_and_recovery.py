"""SD7 stock daytrade rules, quiet-stock heartbeat, and active gap-recovery protection tests."""
from collections import deque
from datetime import datetime, timedelta
from types import SimpleNamespace
import threading

import pandas as pd
import pytest

import index_policy as policy
import model_tracking as mt
import stock_day
from model_tracking import ModelTracker, advance, new_trade
from test_core_calculations import load_app_symbols
from test_fresh_reentry import sample, seed
from test_index_policy import at, plan, step
from test_model_tracking import quote

SD7_VERSION = "V1.2-exec2-test-sd7-rr12"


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


def test_sd7_version_string_and_label():
    import ast
    from pathlib import Path
    source = (Path(__file__).parents[1] / 'app.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    fn_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'get_model_rules_version')
    fn_node.decorator_list = []
    dummy = lambda *a, **k: None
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
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), 'app.py', 'exec'), fn_ns)
    assert fn_ns['get_model_rules_version'](True).endswith('-sd9-rr12')
    assert fn_ns['get_model_rules_version'](False).endswith('-fd2')
    ns = load_app_symbols('model_version_display_labels', '_model_market_version_key', '_model_version_first_date')
    ns.update(_RUNTIME_FILE_LOCK=threading.RLock(), load_config=lambda: {},
              CONFIG_FILE='unused', _write_json_atomic=lambda *a: None, MODEL_VERSION='V1.2')
    sd8_version = SD7_VERSION.replace('-sd7-', '-sd8-')
    labels = ns['model_version_display_labels']([
        {'策略版本': SD7_VERSION, '市場': '股票', '建立時間': '2026-12-23'},
        {'策略版本': sd8_version, '市場': '股票', '建立時間': '2026-12-29'},
    ])
    assert labels['stock', SD7_VERSION].endswith('-SD7')
    assert labels['stock', sd8_version].endswith('-SD8')


@pytest.mark.parametrize('sign', [1, -1])
def test_sd7_pullback_and_orb_hardening_blocks_far_vwap_and_counter_ma5(sign):
    direction = '多頭' if sign > 0 else '空頭'
    vwap = 650.0
    row = {
        '_daytrade_data_time': '2026/12/23 10:15:00',
        '_daytrade_open_confirmed': True,
        '_daytrade_adaptive': True,
        '_data_stale': False,
        '_daytrade_guard_ready': True,
        '_daytrade_guard_pullback_zone': True,
        '_daytrade_guard_crosses': 1,
        '_daytrade_guard_reason': '',
        '_daytrade_close': vwap + sign * 2.0,
        '_daytrade_vwap': vwap,
        '_daytrade_open': vwap - sign * 3.0,
        '_risk_atr14': 50.0,
        '_daytrade_session_high': vwap + 20.0,
        '_daytrade_session_low': vwap - 20.0,
        '_daytrade_pullback_low': vwap - 1.0,
        '_daytrade_pullback_high': vwap + 1.0,
        '_daytrade_last_bar_high': vwap + 3.0,
        '_daytrade_last_bar_low': vwap - 1.0,
        '_daytrade_last_bar_close': vwap + sign * 2.0,
        '_daytrade_prev_bar_close': vwap + sign * 1.0,
        '_daytrade_volume_ratio': 1.0,
        '_daytrade_recent_volume_ratio': 1.1,
        '_交易日漲停價': 720.0,
        '_交易日跌停價': 580.0,
        '_ma5': vwap - sign * 10.0,  # aligned
        '_stock_market_bias': '偏多' if sign > 0 else '偏空',
    }
    ok = stock_day.pullback_setup(row, direction, _move, _round, _tick_fn)
    assert ok is not None and ok['label'] == 'VWAP回測轉折'

    # Reproduce 7765: 13 pts away from VWAP 650.8 (> min(0.25*50, 0.015*650)=9.75).
    far_vwap = {**row, '_daytrade_close': vwap + sign * 13.0, '_daytrade_last_bar_close': vwap + sign * 13.0}
    assert stock_day.pullback_setup(far_vwap, direction, _move, _round, _tick_fn) is None

    # Reproduce 7765/7767: counter-daily-MA5 extension >= 5%.
    counter_ma5 = {**row, '_ma5': vwap / (1 + 0.10) if sign < 0 else vwap / (1 - 0.10)}
    assert stock_day.pullback_setup(counter_ma5, direction, _move, _round, _tick_fn) is None

    orb_row = {
        **row,
        '_daytrade_phase': '開盤區間完成',
        '_daytrade_or_high': vwap + 10.0,
        '_daytrade_or_low': vwap - 10.0,
        '_daytrade_or_failed_low': sign > 0,
        '_daytrade_or_failed_high': sign < 0,
        '_daytrade_confirmation': direction,
    }
    assert stock_day.orb_failure_setup(orb_row, direction, _move, _round, _tick_fn) is not None
    assert stock_day.orb_failure_setup({**orb_row, '_ma5': counter_ma5['_ma5']}, direction, _move, _round, _tick_fn) is None


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('exit_reason', stock_day.FAILED_EXITS)
def test_sd7_retry_cooldown_no_daily_cap(sign, exit_reason):
    prev = seed(short=sign < 0, 策略版本=SD7_VERSION, 出場原因=exit_reason, 連續停損=0)
    proof = {'VWAP': 100 - sign, '兩分突破': True, '近5分量比': 1.2, '回測守穩': True}
    check = stock_day.retry_reason
    assert check(prev, prev, proof, 179)
    assert not check(prev, prev, proof, 180)
    # 2nd+ consecutive failure requires 300s + structure re-check, NO daily ban on 3rd/4th/5th attempt.
    repeated = dict(prev, 連續停損=2)
    assert check(repeated, repeated, proof, 299)
    assert not check(repeated, repeated, proof, 300)
    assert check(repeated, repeated, {**proof, '回測守穩': False, '急勢': False}, 300)


@pytest.mark.parametrize('sign', [1, -1])
def test_sd7_weakness_pullback_noise_guard_and_floor_v7(sign):
    # Pullback/reversal setups do NOT exit on 1-3 tick noise (0.22R) while on right side of VWAP.
    plan_pb = seed(short=sign < 0, 策略版本=SD7_VERSION, 策略類型='盤中回測型',
                   進場價=100, 停損價=100 - sign * 10, 目標價=100 + sign * 20)
    row = advance(new_trade(plan_pb), quote(100))
    start = datetime.fromisoformat(row['進場時間'])
    t = lambda s: (start + timedelta(seconds=s)).isoformat()
    q_noise = quote(100 - sign * 2.2, 來源時間=t(301), 進場品質時間=t(301),
                    指標快照={'VWAP': 100 - sign * 5})
    assert stock_day.weakness(row, q_noise, datetime.fromisoformat(t(301)), start, sign, 100 - sign * 2.2, None) == ''
    # Meaningful adverse move >= 0.35R triggers exit.
    assert stock_day.weakness(row, q_noise, datetime.fromisoformat(t(301)), start, sign, 100 - sign * 3.5, None) == '突破未守穩'
    # Losing VWAP also triggers exit even at 0.22R.
    q_lost = quote(100 - sign * 2.2, 來源時間=t(301), 進場品質時間=t(301),
                   指標快照={'VWAP': 100 - sign * 1})
    assert stock_day.weakness(row, q_lost, datetime.fromisoformat(t(301)), start, sign, 100 - sign * 2.2, None) == '突破未守穩'
    # Breakout setup retains legacy immediate exit.
    row_bo = {**row, '策略類型': '趨勢突破型'}
    assert stock_day.weakness(row_bo, q_noise, datetime.fromisoformat(t(301)), start, sign, 100 - sign * 2.2, None) == '突破未守穩'

    # SD7 adds 0.70R -> 0.20R mid-tier lock while SD6 keeps cost only.
    assert stock_day.floor_distance(0.70 * 10, 10, 0.5, 0.55, staged_v6=True, staged_v7=True) == pytest.approx(2.0)
    assert stock_day.floor_distance(0.70 * 10, 10, 0.5, 0.55, staged_v6=True, staged_v7=False) == pytest.approx(0.5)


def test_quiet_stock_heartbeat_prevents_false_watchdog_gap(tmp_path):
    ns = load_app_symbols('held_model_quotes', '_safe_number', 'parse_strategy_data_time')
    ns.update(dt_time=datetime.min.time().__class__, timedelta=timedelta,
              model_market_open=lambda *a, **k: True)
    day = '2026-12-23'
    now = datetime.fromisoformat('2026-12-23T10:05:00+08:00')
    tick_time = '2026-12-23T10:03:00+08:00'
    tick = {'價格': 100.0, '來源時間': tick_time, '序號': 1, '串流識別': 'stk:0',
            '有效': True, '股票成交量': [1, 100]}
    state = {
        'lock': threading.RLock(),
        'subscriptions': {'2330': {'status': 'active'}},
        'model_tick_buffers': {'2330': deque([tick])},
    }
    row_plan = seed(交易日=day, 來源時間=tick_time, 建立時間=tick_time, 策略版本=SD7_VERSION, 計畫來源='股期戰略室')
    held = advance(new_trade(row_plan), {**tick, '交易日': day, '更新秒數': 5})
    assert held['狀態'] == '模擬持倉' and not held['資料缺口']
    positions = {held['交易ID']: held}
    cursor = {'2330': {'stream': 'stk:0', 'sequence': 1, 'time': tick_time, 'allowed': False, 'direction': '多頭'}}
    quotes = ns['held_model_quotes'](positions, state, None, True, day, now, cursor)
    hb = quotes['股票|2330']
    assert hb['等待新成交'] is True and hb['有效'] is False and '持倉成交游標' not in hb

    tracker = ModelTracker(tmp_path / 'hb.db', start=False)
    with tracker.write_db() as db:
        tracker.store(db, held)
    tracker.submit([], quotes)
    tracker.process(*tracker.queue.get_nowait())
    tracker.mark_gaps()
    peer = ModelTracker(tmp_path / 'hb.db', start=False)
    peer.mark_gaps()
    after_hb, = peer.records()
    assert not after_hb['資料缺口'] and after_hb.get('等待新成交') is True

    # Next sequential trade with zero missed volume stays gap-free.
    next_tick = {**tick, '來源時間': '2026-12-23T10:06:00+08:00', '序號': 2, '股票成交量': [1, 101]}
    res = advance(after_hb, {**next_tick, '交易日': day, '更新秒數': 5})
    assert not res['資料缺口'] and not res.get('等待新成交')

    # Real missed volume (volume_delta > 0) still marks gap.
    missed = {**tick, '來源時間': '2026-12-23T10:06:00+08:00', '序號': 2, '股票成交量': [1, 105]}
    assert advance(after_hb, {**missed, '交易日': day, '更新秒數': 5})['資料缺口'] is True


@pytest.mark.parametrize('sign', [1, -1])
def test_sd7_and_ig6_execute_recovered_protection_while_preserving_gap_flag(tmp_path, sign):
    # 1. SD7 reproduces 7767: short watchdog gap, resumes to +0.88R, reverses and exits at 恢復參考保價.
    s = seed(short=sign < 0, 策略版本=SD7_VERSION, 進場價=100, 停損價=100 - sign * 10, 目標價=100 + sign * 20)
    held = advance(new_trade(s), sample(s, 100, 0)['成交證據'][0] | {'交易日': s['交易日'], '更新秒數': 5})
    gap = {**held, '資料缺口': True, '狀態': '監控中斷'}
    resumed = advance(gap, quote(held['模擬進場價'] + sign * 8.8, 10, 串流識別='desktop:0', 序號=2))
    assert resumed['資料缺口'] is True and resumed['狀態'] == '模擬持倉'
    ref_floor = resumed['恢復參考保價']
    assert ref_floor is not None and sign * (ref_floor - held['模擬進場價']) > 0
    closed = advance(resumed, quote(ref_floor, 11, 串流識別='desktop:0', 序號=3))
    assert closed['狀態'] == '已平倉' and closed['出場原因'] == '保利'
    assert closed['恢復保利出場'] is True and closed['資料缺口'] is True

    # Legacy SD6 stays display-only on gaps.
    s6 = {**s, '策略版本': SD7_VERSION.replace('-sd7-', '-sd6-')}
    held6 = advance(new_trade(s6), sample(s6, 100, 0)['成交證據'][0] | {'交易日': s6['交易日'], '更新秒數': 5})
    gap6 = {**held6, '資料缺口': True, '狀態': '監控中斷'}
    res6 = advance(gap6, quote(held6['模擬進場價'] + sign * 8.8, 10, 串流識別='desktop:0', 序號=2))
    assert res6.get('恢復參考保價') is not None
    assert advance(res6, quote(res6['恢復參考保價'], 11, 串流識別='desktop:0', 序號=3))['狀態'] == '模擬持倉'

    # 2. IG6 short wave also executes recovered profit protection and treats recovered 縮減風險 as 停損.
    sig6 = plan(policy.KINDS[0], sign, aligned=True, night=True, settings=policy.current())
    irow = step(step(new_trade(sig6), 1, 40000 + sign), 2, 40000 + sign * 2)
    igap = {**irow, '資料缺口': True, '狀態': '監控中斷'}
    fill, risk = irow['模擬進場價'], irow['初始風險']
    ires = step(igap, 10, fill + sign * round(0.9 * risk))
    assert ires['資料缺口'] is True and ires.get('恢復參考保價') is not None
    iclosed = step(ires, 11, ires['恢復參考保價'])
    assert iclosed['狀態'] == '已平倉' and iclosed['出場原因'] == '保利'
    assert iclosed['恢復保利出場'] is True and iclosed['資料缺口'] is True

    ired = step(igap, 10, fill + sign * round(0.55 * risk))
    istop = step(ired, 11, ired['恢復參考保價'])
    assert istop['狀態'] == '已平倉' and istop['出場原因'] == '停損' and istop['資料缺口'] is True

    # IG6 trade that entered 縮減風險 pre-gap and recovered to +1.0R must exit as 保利, not 停損.
    pre_red = step(irow, 3, fill + sign * round(0.55 * risk))
    assert pre_red['保利狀態'] == '縮減風險'
    pre_gap = {**pre_red, '資料缺口': True, '狀態': '監控中斷'}
    rec_prof = step(pre_gap, 10, fill + sign * round(1.0 * risk))
    assert sign * (rec_prof['恢復參考保價'] - fill) > 0
    rec_exit = step(rec_prof, 11, rec_prof['恢復參考保價'])
    assert rec_exit['狀態'] == '已平倉' and rec_exit['出場原因'] == '保利'
    assert rec_exit['恢復保利出場'] is True and rec_exit['資料缺口'] is True


def test_sd8_blocks_counter_trend_daily_pullback_counter_ma5_and_dead_volume():
    ns = load_app_symbols(
        'stock_pattern_plan', 'stock_pattern_confirmation', 'calculate_daytrade_filter_result',
        'build_trade_plan', 'check_plan_execution', 'strategy_execution_terms', 'model_tracking_samples',
        'determine_stock_direction', 'calculate_risk_filter_result', 'classify_signal_state',
        'parse_trade_plan_numbers', 'get_tick_size', 'get_taiwan_tick_size', 'move_tick',
        'round_to_tick', 'fmt_price', '_safe_number', '_as_float', '_to_number',
        '_format_compact_number', 'STOCK_PATTERN_RULES',
    )
    ns['calculate_limits'] = lambda close: (round(close * 1.1, 2), round(close * 0.9, 2))
    ns['market_risk_checked_for_row'] = lambda *_: True
    ns['model_market_open'] = lambda *a, **kw: True
    ns['parse_strategy_data_time'] = lambda s: pd.Timestamp(s)
    ns['MODEL_VERSION'] = mt.VERSION
    ns['PROTECTION_POLICY'] = mt.PROTECTION_POLICY
    ns['DEFAULT_COSTS'] = mt.DEFAULT_COSTS

    # 1. 12/29 4540: rally stock (close 75.1 > ma20 58.4, +4.45%) must NOT produce a short 回測 setup.
    rally_row = {
        '代號': '4540', '名稱': '全球傳動', '收盤價': 75.1, '_strategy_close': 75.1,
        '_risk_atr14': 5.21, '_plan_prev_high': 74.9, '_plan_prev_low': 67.6,
        '_ma5': 68.0, '_risk_ma20': 58.42, '_risk_ma20_slope': 6.14,
        '_strategy_change_rate': 4.45, '_stock_daily_pattern': {},
        '_points': [{'val': 74.9, 'tag': '昨高'}],
        '_交易日漲停價': 79.0, '_交易日跌停價': 64.8,
        '_daytrade_adaptive': True, '_daytrade_phase': '開盤區間完成',
        '_daytrade_open_confirmed': True, '_daytrade_data_time': '2026/12/29 09:25:40',
        '_daytrade_open': 73.5, '_daytrade_vwap': 74.94, '_daytrade_close': 74.6,
        '_daytrade_or_high': 77.2, '_daytrade_or_low': 72.5,
        '_daytrade_completed_first': 74.9, '_daytrade_completed_second': 74.6,
        '_daytrade_completed_high': 75.0, '_daytrade_completed_low': 74.5,
        '_daytrade_confirmation': '空頭', '_daytrade_volume_ratio': 2.28,
        '_daytrade_recent_volume_ratio': 2.67, '_daytrade_guard_ready': True,
        '_daytrade_guard_reason': '', '_stock_market_bias': '偏多',
    }
    short_plan = ns['stock_pattern_plan'](rally_row, '空頭', 73.5, costs=mt.DEFAULT_COSTS)
    assert not short_plan or short_plan.get('label') != '回測'

    # 2. Global counter-MA5 >= 5% blocks adaptive daytrade even when setup is a valid pullback/breakout.
    blocked_adverse = ns['calculate_daytrade_filter_result'](rally_row, '空頭', market_lists_updated=True, costs=mt.DEFAULT_COSTS)
    assert not blocked_adverse['eligible']

    rally_ma5 = {
        **rally_row, '_stock_market_bias': '盤整',
        '_daytrade_close': 72.4, '_daytrade_or_low': 72.5,
        '_daytrade_completed_first': 73.0, '_daytrade_completed_second': 72.4,
    }
    blocked_ma5 = ns['calculate_daytrade_filter_result'](rally_ma5, '空頭', market_lists_updated=True, costs=mt.DEFAULT_COSTS)
    assert not blocked_ma5['eligible'] and '逆日 5 日線' in blocked_ma5['rule']

    # Also reproduce 12/24 6690: short Opening Range Alternative at 393 vs MA5 363.5 (-8.1%) blocked.
    or_counter_ma5 = {
        **rally_row, '代號': '6690', '收盤價': 393.0, '_strategy_close': 393.0,
        '_ma5': 363.5, '_risk_ma20': 350.0, '_risk_atr14': 35.0,
        '_plan_prev_high': 410.0, '_plan_prev_low': 380.0, '_points': [],
        '_交易日漲停價': 430.0, '_交易日跌停價': 355.0,
        '_daytrade_close': 393.0, '_daytrade_vwap': 402.5,
        '_daytrade_or_high': 408.0, '_daytrade_or_low': 393.5,
        '_daytrade_volume_ratio': 1.13, '_daytrade_recent_volume_ratio': 1.33,
        '_stock_market_bias': '盤整',
    }
    blocked_6690 = ns['calculate_daytrade_filter_result'](or_counter_ma5, '空頭', market_lists_updated=True, costs=mt.DEFAULT_COSTS)
    assert not blocked_6690['eligible'] and '逆日 5 日線' in blocked_6690['rule']

    # 3. Dead cumulative volume (< 0.45) cannot trigger local_breakout even with recent >= 1.5.
    dead_local = {
        '代號': '2330', '收盤價': 102.0, '_strategy_close': 102.0,
        '_ma5': 100.0, '_risk_ma20': 99.0, '_risk_atr14': 4.0,
        '_plan_prev_high': 101.0, '_plan_prev_low': 98.0, '_stock_daily_pattern': {},
        '_交易日漲停價': 110.0, '_交易日跌停價': 90.0,
        '_daytrade_adaptive': True, '_daytrade_phase': '開盤區間完成',
        '_daytrade_open_confirmed': True, '_daytrade_data_time': '2026/12/29 10:00:00',
        '_daytrade_open': 100.0, '_daytrade_vwap': 100.0, '_daytrade_close': 102.0,
        '_daytrade_or_high': 101.5, '_daytrade_or_low': 99.0,
        '_daytrade_completed_first': 101.2, '_daytrade_completed_second': 101.8,
        '_daytrade_completed_high': 101.9, '_daytrade_completed_low': 101.0,
        '_daytrade_confirmation': '多頭', '_daytrade_volume_ratio': 0.30,
        '_daytrade_recent_volume_ratio': 2.0, '_daytrade_guard_ready': True,
        '_daytrade_guard_reason': '', '_stock_market_bias': '偏多',
    }
    ns_no_pat = dict(ns, stock_pattern_plan=lambda *a, **kw: {})
    assert not ns_no_pat['calculate_daytrade_filter_result'](dead_local, '多頭', market_lists_updated=True)['eligible']
    assert ns_no_pat['calculate_daytrade_filter_result']({**dead_local, '_daytrade_volume_ratio': 0.50}, '多頭', market_lists_updated=True)['eligible']

    # 4. model_tracking_samples reports plan blocking_reason instead of '策略條件未放行：觸發：...'.
    now = datetime.now().strftime('%Y/%m/%d %H:%M:%S')
    sample_row = pd.DataFrame([{
        '代號': '2330', '名稱': '台積電', '收盤價': 104.5, '_strategy_close': 104.5,
        '_ma5': 100.0, '_risk_ma20': 99.0, '_risk_atr14': 10.0,
        '_plan_prev_high': 101.0, '_plan_prev_low': 98.0, '_stock_daily_pattern': {},
        '_交易日漲停價': 110.0, '_交易日跌停價': 90.0,
        '_quote_time': now, '_data_stale': False,
        '_daytrade_adaptive': True, '_daytrade_phase': '開盤區間完成',
        '_daytrade_open_confirmed': True, '_daytrade_data_time': '2026/12/29 10:00:00',
        '_daytrade_open': 100.0, '_daytrade_vwap': 100.0, '_daytrade_close': 104.5,
        '_daytrade_or_high': 101.5, '_daytrade_or_low': 99.0,
        '_daytrade_completed_first': 101.2, '_daytrade_completed_second': 101.8,
        '_daytrade_completed_high': 101.9, '_daytrade_completed_low': 101.0,
        '_daytrade_confirmation': '多頭', '_daytrade_volume_ratio': 1.5,
        '_daytrade_recent_volume_ratio': 1.5, '_daytrade_guard_ready': True,
        '_daytrade_guard_reason': '',
    }])
    config = {'rules_version': 'V1.2-exec2-test-sd8-rr12', 'costs': mt.DEFAULT_COSTS,
              'fee_schedule': {}, 'market_bias': '偏多', 'risk': {}, 'extension': 2, 'block_attention': True}
    ns['stock_pattern_plan'] = lambda *a, **kw: {}
    signals, quotes = ns['model_tracking_samples'](sample_row, True, '當沖', '多', config, 5)
    reason = quotes['股票|2330']['候選診斷']['未建立原因']
    assert not signals and reason == '已偏離進場點' and not reason.startswith('策略條件未放行：觸發：')

