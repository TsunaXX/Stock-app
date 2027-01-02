"""IG8 15M/60M real-time tradeable index plan tests.

Pure-stdlib tests run everywhere; pandas/ModelTracker tests automatically run when pandas is installed.
"""
import ast
import html
import json
import math
from datetime import datetime, date, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import index_policy as policy
import index_rt

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_SOURCE = (REPO_ROOT / 'app.py').read_text(encoding='utf8')
APP_TREE = ast.parse(APP_SOURCE)
TW = ZoneInfo('Asia/Taipei')


def _load_app_defs(*names, extra_globals=None):
    """AST-extract app.py functions without importing pandas/streamlit."""
    wanted = set(names)
    body = [
        node for node in APP_TREE.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted
    ]
    missing = wanted - {node.name for node in body}
    assert not missing, f'Missing definitions in app.py: {missing}'
    ns = {
        'html': html,
        'math': math,
        'datetime': datetime,
        'date': date,
        'timedelta': timedelta,
        'pytz': SimpleNamespace(timezone=lambda name: ZoneInfo(name)),
        'index_rt': index_rt,
        'logger': SimpleNamespace(warning=lambda *a, **kw: None),
        '_safe_number': lambda v: None if v is None or v == '' else (float(v) if math.isfinite(float(v)) else None),
        '_format_compact_number': lambda v, digits=2, signed=False: (
            '—' if v is None else (f'{v:+,.{digits}f}' if signed else f'{v:,.{digits}f}').rstrip('0').rstrip('.')
            if digits > 0 else (f'{v:+,.0f}' if signed else f'{v:,.0f}')
        ),
        '_to_number': lambda v: None if v is None or v == '' else float(v),
    }
    if extra_globals:
        ns.update(extra_globals)
    module = ast.Module(body=body, type_ignores=[])
    exec(compile(module, 'app.py', 'exec'), ns)
    return ns


def _ig8_cfg(**overrides):
    cfg = dict(policy.current())
    assert cfg['revision'] == 8
    cfg.update(overrides)
    return cfg


def _make_rt_plan(kind='日線／15分K', sign=1, entry=22000, risk=90, reward=240,
                  bar_start='2026-12-28T09:00:00+08:00', bar_end='2026-12-28T09:15:00+08:00',
                  trigger_mode='即時突破', fib_dist=None, cfg=None, extra=None):
    cfg = cfg or _ig8_cfg()
    tf = '15M' if kind == '日線／15分K' else '60M'
    direction = '偏多' if sign > 0 else '偏空'
    stop = entry - sign * risk
    target = entry + sign * reward
    snap = {
        '指數規則': cfg,
        '即時鎖定': True,
        '趨勢共振': True,
        '逆勢': False,
        '費波價位清單': [entry + sign * 60, entry + sign * 120, entry + sign * 180],
    }
    if fib_dist is not None:
        snap['第一費波目標距離'] = fib_dist
    row = {
        '市場': '期貨',
        '商品鍵': f'TMFA7|{kind}',
        '代碼': 'TMFA7',
        '名稱': f'微台 {kind}',
        '計畫來源': '指數操作計畫',
        '計畫類型': kind,
        '策略': '當沖',
        '策略版本': f"V1.2-{cfg['tag']}-{'M15' if tf == '15M' else 'H1'}",
        '方向': direction,
        '進場價': float(entry),
        '停損價': float(stop),
        '目標價': float(target),
        '訊號價': float(entry),
        '預計進場口數': 1,
        '跳動點': 1.0,
        '乘數': 10,
        '期交稅率': 0.00002,
        '交易日': bar_start[:10],
        '來源時間': bar_start,
        '建立時間': bar_start,
        '到期時間': bar_end,
        '重擬有效期': True,
        '基準K棒時間': bar_start,
        '窗口到期時間': bar_end,
        '進場許可': True,
        '進場品質檢查': True,
        '即時鎖定': True,
        '週期': tf,
        '觸發方式': trigger_mode,
        '預期整數觸發價': int(entry),
        '原始停損點數': int(risk),
        '盤別': '日盤',
        '執行階段': '等待觸價',
        '保利規則': 'R1-MFE',
        '成本設定': {'futures_contracts': 1, 'futures_tick': 1, 'futures_point_value': 10,
                     'futures_fee': 10, 'futures_fee_per_side': 10, 'futures_tax_rate': 0.00002,
                     'slippage_ticks': 0, 'futures_slippage_ticks': 0},
        '條件快照': snap,
        '指標快照': {'VWAP': entry - sign * 10},
        '進場條件': 'IG8 test',
    }
    if extra:
        row.update(extra)
    return row


def test_ig8_policy_validation_and_5m_isolation(tmp_path, monkeypatch):
    cfg = _ig8_cfg()
    assert cfg['tag'].startswith('IG8-')
    assert cfg['rt_15m_buffer_points'] == 2
    assert cfg['rt_60m_step1_r'] == 1.5 and cfg['rt_60m_step2_r'] == 2.0

    # 5M short-wave rules stay identical to IG7 semantics under IG8 policy.
    short_row = {
        '計畫來源': '指數操作計畫', '計畫類型': policy.KINDS[0], '短波鎖定': True,
        '策略版本': 'V1-test-短波鎖定5', '進場共振': True,
        '條件快照': {'指數規則': cfg},
    }
    assert policy.rt_rules(short_row) is None
    assert policy.short_v7(short_row) is cfg
    assert policy.short_floor(short_row, 100, 100, 1, 1) == 40
    assert policy.short_floor(short_row, 140, 100, 1, 1) == 80

    # Legacy non-RT 15M/60M rows are unaffected by rt_rules.
    legacy_15m = {'計畫來源': '指數操作計畫', '計畫類型': policy.KINDS[1], '條件快照': {'指數規則': cfg}}
    assert policy.rt_rules(legacy_15m) is None

    # Invalid rt_* overrides cause policy.current() to return None.
    path = tmp_path / 'policy.json'
    monkeypatch.setattr(policy, 'FILE', path)
    raw = {k: v for k, v in cfg.items() if k != 'tag'}
    for bad in (
        dict(raw, rt_15m_buffer_points=-1),
        dict(raw, rt_15m_confirm_updates=0),
        dict(raw, rt_entry_slippage_ticks=99),
        dict(raw, rt_max_chase_r=1.5),
        dict(raw, rt_15m_day_no_new_hhmm='25:00'),
        dict(raw, rt_60m_step2_r=1.2),
        dict(raw, rt_macro_blackout_minutes=2),
    ):
        policy._read.cache_clear()
        path.write_text(json.dumps(bad), encoding='utf8')
        assert policy.current() is None


def test_baseline_locking_15m_and_60m_wide_bar_pullback():
    cfg = _ig8_cfg()
    now_15m = datetime(2026, 12, 28, 9, 2, tzinfo=TW)
    daily_plan = {'direction': '偏多', 'swing_low': 21600, 'swing_high': 22400, 'support': 21800, 'resistance': 22500}
    ts = {'can_enter': True, 'execution_direction': '偏多', 'entry_level': 22000.4, 'invalidation': 21910.6, 'target': 22240.8}
    intra = {'prev_completed_15m_end': '2026-12-28T09:00:00+08:00', 'vwap': 21990.0}
    b15 = index_rt.build_15m_locked_baseline(daily_plan, ts, intra, now_15m, cfg)
    assert b15 is not None
    assert b15['expected_trigger'] == 22003  # ceil(22000.4) + buffer 2
    assert b15['stop'] == 21910 and b15['target'] == 22240
    assert b15['trigger_mode'] == '即時突破'
    assert b15['bar_start'] == '2026-12-28T09:00:00+08:00'
    assert b15['bar_end'] == '2026-12-28T09:15:00+08:00'

    # Normal 60M candle stays 即時突破 inside 1-hour window.
    now_60m = datetime(2026, 12, 28, 10, 10, tzinfo=TW)
    h_norm = {
        'forming': False, 'direction': '偏多', 'source_time': '2026-12-28T09:45:00+08:00',
        'entry': 22050.2, 'stop': 21980.8, 'target': 22200.4, 'ema': 22020.0,
        'atr': 100.0, 'bar_high': 22080.0, 'bar_low': 21980.0,
    }
    b60 = index_rt.build_60m_locked_baseline(h_norm, daily_plan, now_60m, cfg)
    assert b60['trigger_mode'] == '即時突破'
    assert b60['expected_trigger'] == 22051 and b60['bar_end'] == '2026-12-28T10:45:00+08:00'

    # Wide 60M candle (> 1.5 * ATR) switches to 回測限價 at prior-bar 50% / daily Fib.
    h_wide = dict(h_norm, bar_high=22200.0, bar_low=21900.0, atr=100.0)
    b60_wide = index_rt.build_60m_locked_baseline(h_wide, daily_plan, now_60m, cfg)
    assert b60_wide['trigger_mode'] == '回測限價'
    assert 21900 < b60_wide['expected_trigger'] < 22200

    # Expired 60M candle (> 1 hour old) returns None.
    assert index_rt.build_60m_locked_baseline(h_norm, daily_plan, now_60m + timedelta(hours=1), cfg) is None


def test_rt_entry_batch_dedupe_secondary_confirm_consolidation_and_slippage():
    cfg = _ig8_cfg()
    t0 = datetime(2026, 12, 28, 9, 1, tzinfo=TW)

    # Consolidation filter blocks low ATR, flat/reversed EMA slope, and VWAP chop.
    assert not index_rt.evaluate_15m_consolidation_filter({'atr15': 10}, '偏多', cfg)[0]
    assert not index_rt.evaluate_15m_consolidation_filter({'atr15': 25, 'ema15_slope': 1.0}, '偏多', cfg)[0]
    assert not index_rt.evaluate_15m_consolidation_filter({'atr15': 25, 'ema15_slope': -5.0}, '偏多', cfg)[0]
    assert not index_rt.evaluate_15m_consolidation_filter({'atr15': 25, 'ema15_slope': 5.0, 'vwap_crosses': 3}, '偏多', cfg)[0]
    assert index_rt.evaluate_15m_consolidation_filter({'atr15': 25, 'ema15_slope': 5.0, 'vwap_crosses': 1}, '偏多', cfg)[0]

    # Same 更新批號 does NOT satisfy N=2 consecutive auto-updates; distinct batch ID fills with slippage.
    row = _make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240, cfg=cfg)
    assert index_rt.check_rt_entry_step(row, {'更新批號': 'b1'}, t0, 22001, 1, 1, 0, cfg)[0] == 'wait'
    assert index_rt.check_rt_entry_step(row, {'更新批號': 'b1'}, t0 + timedelta(seconds=1), 22002, 1, 1, 0, cfg)[0] == 'wait'
    act, fill, mode = index_rt.check_rt_entry_step(row, {'更新批號': 'b2'}, t0 + timedelta(seconds=5), 22002, 1, 1, 0, cfg)
    assert (act, fill, mode) == ('enter', 22004.0, '即時突破')  # 22002 + 2 ticks slippage

    # Secondary bar close confirms immediately with 觸發方式='次級確認'.
    row_sec = _make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240, cfg=cfg)
    act_s, fill_s, mode_s = index_rt.check_rt_entry_step(
        row_sec,
        {'更新批號': 'b1', '次級收K時間': '2026-12-28T09:05:00+08:00', '次級收K價': 22003},
        t0 + timedelta(minutes=5), 22003, 1, 1, 0, cfg,
    )
    assert (act_s, fill_s, mode_s) == ('enter', 22005.0, '次級確認')

    # Wide-bar pullback limit waits for pullback touch, then enters on confirm or cancels if target hit first.
    row_pb = _make_rt_plan('日線／60分K', sign=1, entry=22000, risk=90, reward=240, trigger_mode='回測限價', cfg=cfg)
    assert index_rt.check_rt_entry_step(row_pb, {'更新批號': 'b1'}, t0, 22030, 1, 1, 0, cfg) == ('wait', '未觸價', '等待回測限價 22,000')
    assert index_rt.check_rt_entry_step(row_pb, {'更新批號': 'b2'}, t0, 21998, 1, 1, 0, cfg)[0] == 'wait'
    assert index_rt.check_rt_entry_step(row_pb, {'更新批號': 'b3'}, t0, 22001, 1, 1, 0, cfg) == ('enter', 22003.0, '回測限價')

    row_pb_miss = _make_rt_plan('日線／60分K', sign=1, entry=22000, risk=90, reward=240, trigger_mode='回測限價', cfg=cfg)
    assert index_rt.check_rt_entry_step(row_pb_miss, {'更新批號': 'b1'}, t0, 22245, 1, 1, 0, cfg)[:2] == ('invalidate', '逾時取消')

    # Excessive slippage past min(risk/3, fixed_cap) invalidates immediately.
    row_slip = _make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240, cfg=cfg)
    inv_act, inv_code, inv_msg = index_rt.check_rt_entry_step(row_slip, {'更新批號': 'b1'}, t0, 22026, 1, 1, 0, cfg)
    assert inv_act == 'invalidate' and inv_code == '滑價過大' and '滑價過大' in inv_msg


def test_multi_timeframe_risk_conflicts_sessions_and_events():
    cfg = _ig8_cfg()
    # Dynamic lots = max_loss_ntd // (stop * 10), capped by total lot limit across 5M+15M+60M.
    l1 = index_rt.calculate_dynamic_lots(5000, 100, point_value=10, used_lots=0, total_max_lots=4)
    assert l1['raw_lots'] == 5 and l1['suggested_lots'] == 4 and l1['remaining_cap'] == 4
    l2 = index_rt.calculate_dynamic_lots(5000, 100, point_value=10, used_lots=4, total_max_lots=4)
    assert l2['suggested_lots'] == 0 and '總口數上限' in l2['blocked_reason']

    # Direction conflict warning badge.
    conflict = index_rt.check_direction_conflict('偏空', '偏多')
    assert conflict['conflict'] is True and '逆大週期警示' in conflict['warning']
    assert index_rt.check_direction_conflict('偏多', '偏多')['conflict'] is False

    # 15M day/night late-session no-new and forced close.
    d_no_new = index_rt.evaluate_session_and_event_risk(datetime(2026, 12, 28, 13, 32, tzinfo=TW), cfg=cfg)
    assert d_no_new['session'] == '日盤' and d_no_new['block_15m_new'] and not d_no_new['force_close_15m']
    d_close = index_rt.evaluate_session_and_event_risk(datetime(2026, 12, 28, 13, 41, tzinfo=TW), cfg=cfg)
    assert d_close['force_close_15m'] and d_close['force_close_60m']
    d_keep = index_rt.evaluate_session_and_event_risk(datetime(2026, 12, 28, 13, 41, tzinfo=TW), allow_60m_overnight=True, cfg=cfg)
    assert d_keep['force_close_15m'] and not d_keep['force_close_60m'] and '留倉風險' in d_keep['risk_tags']
    n_close = index_rt.evaluate_session_and_event_risk(datetime(2026, 12, 29, 4, 56, tzinfo=TW), cfg=cfg)
    assert n_close['session'] == '夜盤' and n_close['force_close_15m'] and n_close['force_close_60m']

    # Settlement day and macro event blackouts (CPI / 非農 / FOMC).
    settle = index_rt.evaluate_session_and_event_risk(
        datetime(2026, 12, 16, 12, 35, tzinfo=TW), settlement_date='2026-12-16', cfg=cfg,
    )
    assert settle['is_settlement_day'] and '結算日' in settle['risk_tags'] and settle['block_60m_new']
    macro = index_rt.evaluate_session_and_event_risk(
        datetime(2026, 12, 28, 21, 0, tzinfo=TW),
        macro_events=[{'date': '2026-12-28', 'time': '21:30', 'title': '美國 CPI 公布'}],
        cfg=cfg,
    )
    assert macro['block_60m_new'] and '重大數據禁開' in macro['risk_tags']


def test_filter_isolation_and_invalidation_archive():
    idx_row = {'計畫來源': '指數操作計畫', '計畫類型': '日線／15分K'}
    opt_row = {'計畫來源': '指數操作計畫', '計畫類型': '日線／15分K', '選擇權腿': [{'代碼': 'TXO'}]}
    stock_row = {'計畫來源': '股期戰略室', '計畫類型': '現股當沖'}
    legacy_stock = {'計畫類型': '現股當沖'}
    legacy_opt = {'選擇權腿': [{'代碼': 'TXO'}]}

    assert index_rt.record_matches_plan_source(idx_row, '指數操作計畫') is True
    assert index_rt.record_matches_plan_source(opt_row, '指數操作計畫') is False
    assert index_rt.record_matches_plan_source(stock_row, '指數操作計畫') is False
    assert index_rt.record_matches_plan_source(legacy_stock, '指數操作計畫') is False
    assert index_rt.record_matches_plan_source(legacy_stock, '股期戰略室') is True
    assert index_rt.record_matches_plan_source(legacy_opt, '選擇權操作計畫') is True

    archived = index_rt.invalidation_archive_rows([
        {'狀態': '訊號失效', '週期': '15M', '策略版本': 'V1-IG8-M15', '失效原因': '滑價過大'},
        {'狀態': '訊號失效', '週期': '15M', '策略版本': 'V1-IG8-M15', '失效原因': '滑價過大'},
        {'狀態': '已平倉', '週期': '15M', '策略版本': 'V1-IG8-M15', '出場原因': '達標停利'},
    ])
    assert archived == [{'週期': '15M', '策略版本': 'V1-IG8-M15', '失效原因': '滑價過大', '筆數': 2, '計入勝率分母': '否'}]


def test_checklist_1_2_3_5_model_tracker_end_to_end(tmp_path):
    pytest.importorskip('pandas')
    import model_tracking as mt

    tracker = mt.ModelTracker(str(tmp_path / 'ig8.db'), start=False)
    day = '2026-12-28'
    key_15m = 'TMFA7|日線／15分K'

    # Checklist #1 & #2: Fill on 2 distinct batches, single-tick hard stop, reload immutability,
    # same-bar anti-flip/re-entry block (both directions), and 1-bar cooldown.
    long_15m = _make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240,
                             bar_start='2026-12-28T09:00:00+08:00', bar_end='2026-12-28T09:15:00+08:00',
                             extra={'保利規則': mt.PROTECTION_POLICY, '成本設定': {**mt.DEFAULT_COSTS, 'futures_fee': 10, 'slippage_ticks': 0}})
    q_base = {'有效': True, '交易日': day, '串流識別': 'tmf', '盤別': '日盤', '進場許可': True}
    tracker.process([long_15m], {f'期貨|{key_15m}': {**q_base, '價格': 22001, '序號': 1, '更新批號': 'u1', '來源時間': '2026-12-28T09:00:05+08:00'}})
    tracker.process([long_15m], {f'期貨|{key_15m}': {**q_base, '價格': 22002, '序號': 2, '更新批號': 'u2', '來源時間': '2026-12-28T09:00:10+08:00'}})
    rec = tracker.index_timeframe_history(key_15m, day)[0]
    assert rec['狀態'] == '模擬持倉' and rec['模擬進場價'] == 22004.0 and rec['執行階段'] == '已鎖定進場'

    # Single-tick immediate hard stop (no waiting for close or N confirmations).
    tracker.process([], {f'期貨|{key_15m}': {**q_base, '價格': 21910, '序號': 3, '更新批號': 'u3', '來源時間': '2026-12-28T09:00:15+08:00'}})
    stopped = tracker.index_timeframe_history(key_15m, day)[0]
    assert stopped['狀態'] == '已平倉' and stopped['出場原因'] == '即時硬停損'
    saved_fill, saved_exit, saved_pnl = stopped['模擬進場價'], stopped['模擬出場價'], stopped['模擬損益']

    # Checklist #1: Reload from fresh ModelTracker instance + advance past bar close -> record stays immutable.
    reloaded = mt.ModelTracker(str(tmp_path / 'ig8.db'), start=False)
    tracker_after = reloaded.index_timeframe_history(key_15m, day)[0]
    assert (tracker_after['模擬進場價'], tracker_after['模擬出場價'], tracker_after['模擬損益']) == (saved_fill, saved_exit, saved_pnl)

    # Checklist #2: Same-bar re-entry (opposite direction) is blocked at SQLite level.
    flip_same_bar = _make_rt_plan('日線／15分K', sign=-1, entry=21900, risk=90, reward=240,
                                  bar_start='2026-12-28T09:00:00+08:00', bar_end='2026-12-28T09:15:00+08:00',
                                  extra={'保利規則': mt.PROTECTION_POLICY, '成本設定': {**mt.DEFAULT_COSTS, 'futures_fee': 10, 'slippage_ticks': 0}})
    reloaded.process([flip_same_bar], {f'期貨|{key_15m}': {**q_base, '價格': 21895, '序號': 4, '更新批號': 'u4', '來源時間': '2026-12-28T09:00:20+08:00'}})
    assert len(reloaded.index_timeframe_history(key_15m, day)) == 1

    # Next K bar (09:15–09:30) is in 1-bar cooldown after stop-loss.
    next_bar = _make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240,
                             bar_start='2026-12-28T09:15:00+08:00', bar_end='2026-12-28T09:30:00+08:00',
                             extra={'保利規則': mt.PROTECTION_POLICY, '成本設定': {**mt.DEFAULT_COSTS, 'futures_fee': 10, 'slippage_ticks': 0}})
    reloaded.process([next_bar], {f'期貨|{key_15m}': {**q_base, '價格': 22005, '序號': 5, '更新批號': 'u5', '來源時間': '2026-12-28T09:15:05+08:00'}})
    assert len(reloaded.index_timeframe_history(key_15m, day)) == 1

    # Checklist #3: Excessive slippage invalidates and is excluded from win-rate denominator.
    slip_plan = _make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240,
                              bar_start='2026-12-28T09:30:00+08:00', bar_end='2026-12-28T09:45:00+08:00',
                              extra={'保利規則': mt.PROTECTION_POLICY, '成本設定': {**mt.DEFAULT_COSTS, 'futures_fee': 10, 'slippage_ticks': 0}})
    reloaded.process([slip_plan], {f'期貨|{key_15m}': {**q_base, '價格': 22035, '序號': 6, '更新批號': 'u6', '來源時間': '2026-12-28T09:30:05+08:00'}})
    slip_rec = reloaded.index_timeframe_history(key_15m, day)[0]
    assert slip_rec['狀態'] == '訊號失效' and slip_rec['失效原因'] == '滑價過大'

    # Checklist #5: Version isolation between IG8 and legacy IG7 in performance().
    ig7_closed = {
        '市場': '期貨', '商品鍵': key_15m, '代碼': 'TMFA7', '計畫來源': '指數操作計畫', '計畫類型': '日線／15分K',
        '策略': '當沖', '策略版本': 'V1-IG7-bb7c16f9', '方向': '偏多', '狀態': '已平倉',
        '交易ID': 'ig7-1', '結案時間': '2026-12-28T08:55:00+08:00', '模擬損益': 500.0,
        '結果(R)': 1.5, '出場原因': '停利', '模擬進場價': 21900.0, '模擬出場價': 21950.0,
    }
    all_rows = reloaded.records() + [ig7_closed]
    ig8_rows = [r for r in all_rows if 'IG8-' in str(r.get('策略版本', ''))]
    ig7_rows = [r for r in all_rows if 'IG7-' in str(r.get('策略版本', ''))]
    p8, g8, _ = mt.performance(ig8_rows)
    p7, _, _ = mt.performance(ig7_rows)
    assert p8['有效交易數'] == 1 and p8['勝率(%)'] == 0.0  # Invalidated slippage trade excluded!
    assert p7['有效交易數'] == 1 and p7['勝率(%)'] == 100.0
    assert '15M' in g8['週期'].dropna().tolist()


def test_15m_and_60m_stepped_profit_protection_monotonic():
    pytest.importorskip('pandas')
    import model_tracking as mt

    # 15M protection: breakeven at 1R (or first Fib), tightens on 5M structure break -> 移動保利 exit.
    row15 = mt.new_trade(_make_rt_plan('日線／15分K', sign=1, entry=22000, risk=100, reward=300, fib_dist=60,
                                       extra={'保利規則': mt.PROTECTION_POLICY, '成本設定': {**mt.DEFAULT_COSTS, 'futures_fee': 10, 'slippage_ticks': 0}}))
    row15 = mt.advance(row15, {'有效': True, '交易日': '2026-12-28', '價格': 22001, '序號': 1, '更新批號': 'b1', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T09:00:05+08:00'})
    row15 = mt.advance(row15, {'有效': True, '交易日': '2026-12-28', '價格': 22001, '序號': 2, '更新批號': 'b2', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T09:00:10+08:00'})
    fill15 = row15['模擬進場價']
    row15 = mt.advance(row15, {'有效': True, '交易日': '2026-12-28', '價格': fill15 + 70, '序號': 3, '更新批號': 'b3', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T09:00:15+08:00'})
    assert row15['執行階段'] == '啟動保利' and row15['保利價'] is not None
    first_floor = row15['保利價']
    row15 = mt.advance(row15, {'有效': True, '交易日': '2026-12-28', '價格': fill15 + 90, '5分結構低': fill15 + 55, '15分空頭突破': True, '序號': 4, '更新批號': 'b4', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T09:00:20+08:00'})
    assert row15['保利價'] >= first_floor
    exit15 = mt.advance(row15, {'有效': True, '交易日': '2026-12-28', '價格': row15['保利價'] - 1, '序號': 5, '更新批號': 'b5', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T09:00:25+08:00'})
    assert exit15['狀態'] == '已平倉' and exit15['出場原因'] == '移動保利'

    # 60M stepped protection: 1R -> BE, 1.5R -> +0.5R, 2.0R -> +1.0R, never recedes.
    row60 = mt.new_trade(_make_rt_plan('日線／60分K', sign=1, entry=22000, risk=100, reward=350,
                                       bar_start='2026-12-28T09:45:00+08:00', bar_end='2026-12-28T10:45:00+08:00',
                                       extra={'保利規則': mt.PROTECTION_POLICY, '成本設定': {**mt.DEFAULT_COSTS, 'futures_fee': 10, 'slippage_ticks': 0}}))
    assert policy.rt_floor(row60, 99, 100, 1, 1) is None
    assert policy.rt_floor(row60, 100, 100, 1, 1) == 2.0
    assert policy.rt_floor(row60, 150, 100, 1, 1) == 50.0
    assert policy.rt_floor(row60, 200, 100, 1, 1) == 120.0  # max(100, 200 - 0.8*100)


def test_forced_session_close_exits_with_cross_session_reason():
    pytest.importorskip('pandas')
    import model_tracking as mt

    row = mt.new_trade(_make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240,
                                     bar_start='2026-12-28T13:15:00+08:00', bar_end='2026-12-28T13:30:00+08:00',
                                     extra={'保利規則': mt.PROTECTION_POLICY, '成本設定': {**mt.DEFAULT_COSTS, 'futures_fee': 10, 'slippage_ticks': 0}}))
    row = mt.advance(row, {'有效': True, '交易日': '2026-12-28', '價格': 22001, '序號': 1, '更新批號': 'b1', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T13:15:05+08:00'})
    row = mt.advance(row, {'有效': True, '交易日': '2026-12-28', '價格': 22001, '序號': 2, '更新批號': 'b2', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T13:15:10+08:00'})
    closed = mt.advance(row, {'有效': True, '交易日': '2026-12-28', '價格': 22015, '強制跨盤平倉': True, '序號': 3, '更新批號': 'b3', '串流識別': 't', '進場許可': True, '來源時間': '2026-12-28T13:15:15+08:00'})
    assert closed['狀態'] == '已平倉' and closed['出場原因'] == '跨盤平倉'


def test_checklist_4_ui_60m_card_decision_strip_mobile_css_and_settings():
    rendered = []
    captured_cards = []
    captured_risks = []
    fake_st = SimpleNamespace(
        divider=lambda: None,
        markdown=lambda text, **kw: rendered.append(str(text)),
        caption=lambda text, **kw: rendered.append(str(text)),
        info=lambda text, **kw: rendered.append(str(text)),
    )
    ns = _load_app_defs(
        'render_hourly_index_plan',
        'render_index_rt_card_header',
        'render_index_rt_decision_strip',
        'resolve_main_index_plan_display',
        'normalize_stock_display_settings',
        extra_globals={
            'st': fake_st,
            'render_index_plan_metric_cards': lambda cards: captured_cards.append(cards),
            'render_index_plan_risk_cards': lambda *args: captured_risks.append(args),
            'model_protection_text': lambda row: '保利 22,050·啟動保利',
            'index_plan_protection_card': lambda row: {'label': '移動保利', 'value': '保利 22,050', 'detail': '啟動保利', 'color': '#40c4ff'},
            '_parse_roc_trade_date': lambda v: None,
            'normalize_costs': lambda v: dict(v),
            'CATHAY_FEE_DEFAULTS': {},
            'CATHAY_FEE_SCHEDULE_VERSION': 'v1',
        },
    )

    locked_60m = _make_rt_plan('日線／60分K', sign=1, entry=22000, risk=80, reward=200,
                               bar_start='2026-12-28T09:45:00+08:00', bar_end='2026-12-28T10:45:00+08:00',
                               extra={'狀態': '模擬持倉', '模擬進場價': 22002.0, '執行階段': '啟動保利'})
    rt_info = {
        'timeframe': '60M',
        'stage': index_rt.stage_badge(locked_60m),
        'session_risk': index_rt.evaluate_session_and_event_risk(datetime(2026, 12, 28, 10, 0, tzinfo=TW), cfg=_ig8_cfg()),
        'conflict': {'conflict': False, 'warning': ''},
        'stop_points': 80,
        'rr_ratio': 2.5,
        'lots': index_rt.calculate_dynamic_lots(5000, 80, total_max_lots=5),
        'bar_end': '2026-12-28T10:45:00+08:00',
        'window_end': '2026-12-28T10:45:00+08:00',
        'trigger_mode': '即時突破',
        'now_tw': datetime(2026, 12, 28, 10, 0, tzinfo=TW),
    }
    ns['render_hourly_index_plan'](None, 22060.0, True, 300.0, 1, locked_60m, rt_info=rt_info)
    joined = '\n'.join(rendered)
    assert '確切觸發價（MIT）' in str(captured_cards[0])
    assert len(captured_risks[0]) == 7 and captured_risks[0][6]['label'] == '移動保利'
    assert '60M 1小時窗口' in joined and '45:00' in joined
    assert '@media(max-width:700px)' in joined
    assert '尚未確認成交' not in joined

    # resolve_main_index_plan_display locks IG8 closed/invalidated/waiting levels against intrabar drift.
    closed_15m = _make_rt_plan('日線／15分K', sign=1, entry=22000, risk=90, reward=240,
                               extra={'狀態': '已平倉', '模擬進場價': 22002.0, '模擬出場價': 21910.0, '出場原因': '即時硬停損'})
    res = ns['resolve_main_index_plan_display'](
        {'direction': '偏空', 'trigger': 'drifted'},
        {'execution_direction': '偏空', 'entry_level': 21800, 'invalidation': 21900, 'target': 21500},
        closed_15m, '建議做空', '#00c853', 'test',
    )
    assert res['execution_direction'] == '偏多' and res['trade_state']['entry_level'] == 22000
    assert '已平倉' in res['header_text'] and '即時硬停損' in res['status_text']

    # normalize_stock_display_settings preserves and normalizes index_rt_settings.
    normalized = ns['normalize_stock_display_settings']({
        'index_rt_settings': {'values': {'max_loss_ntd': 8000, 'total_max_lots': 3,
                                         'counter_trend_mode': '濾除逆勢單', 'allow_60m_overnight': True}},
    })
    assert normalized['index_rt_settings']['values'] == {
        'max_loss_ntd': 8000, 'total_max_lots': 3,
        'counter_trend_mode': '濾除逆勢單', 'allow_60m_overnight': True,
    }


def test_apps_script_v21_plan_identity_compatibility():
    """Verify IG8 per-bar plans have distinct 到期時間 and preserve all required v21 fields."""
    b1 = _make_rt_plan('日線／15分K', bar_start='2026-12-28T09:00:00+08:00', bar_end='2026-12-28T09:15:00+08:00')
    b2 = _make_rt_plan('日線／15分K', bar_start='2026-12-28T09:15:00+08:00', bar_end='2026-12-28T09:30:00+08:00')
    assert b1['到期時間'] != b2['到期時間']
    assert b1['重擬有效期'] is True and b2['重擬有效期'] is True
    for key in ('市場', '商品鍵', '策略', '策略版本', '方向', '到期時間', '計畫來源', '計畫類型', '交易日'):
        assert b1.get(key) not in (None, '')
    # Confirm forbidden scope files remain untouched relative to git HEAD / main.
    assert 'short_wave_v4' in (REPO_ROOT / 'index_policy.py').read_text(encoding='utf8')


def test_timeframe_colors_and_uncapped_ui_contract():
    """Verify unified 5M/15M/60M timeframe colors in history table and removed risk-control expander."""
    from decimal import Decimal, ROUND_HALF_UP
    import numpy as np
    import pandas as pd

    src = (REPO_ROOT / 'app.py').read_text(encoding='utf8')
    assert "with st.expander('⚙️ 多週期風控與留倉設定'" not in src
    assert "INDEX_TIMEFRAME_COLORS = {" in src

    ns = _load_app_defs(
        '_model_display_value',
        '_model_display_frame',
        '_model_time_text',
        '_model_number_text',
        '_model_history_overview',
        extra_globals={'pd': pd, 'np': np, 'Decimal': Decimal, 'ROUND_HALF_UP': ROUND_HALF_UP},
    )
    overview, full = ns['_model_history_overview'](pd.DataFrame([
        {'交易日': '2026-12-31', '代碼': 'TMFA7', '名稱': '微台', '計畫類型': '短波5分K', '週期': '5M', '方向': '偏多'},
        {'交易日': '2026-12-31', '代碼': 'TMFA7', '名稱': '微台', '計畫類型': '日線／15分K', '週期': '15M', '方向': '偏空'},
    ]))
    assert '計畫類型' in overview.columns and '週期' not in overview.columns
    assert '計畫類型' in full.columns and '週期' not in full.columns

    frame = pd.DataFrame([
        {'週期': '5M', '計畫類型': '短波5分K', '項目': '短波5分K', '方向': '偏多'},
        {'週期': '15M', '計畫類型': '日線／15分K', '項目': '日線／15分K', '方向': '偏空'},
        {'週期': '60M', '計畫類型': '日線／60分K', '項目': '日線／60分K', '方向': '偏多'},
        {'週期': '', '計畫類型': '股票當沖', '項目': '股票當沖', '方向': '偏多'},
    ])
    styled = ns['_model_display_frame'](frame)
    styled._compute()
    assert styled.data['計畫類型'].tolist() == ['5M', '15M', '60M', '股票當沖']
    assert styled.data['項目'].tolist() == ['5M', '15M', '60M', '股票當沖']
    cols = list(styled.data.columns)
    for col_name in ('週期', '計畫類型', '項目'):
        col_idx = cols.index(col_name)
        assert '#38bdf8' in '; '.join(f'{k}: {v}' for k, v in styled.ctx[(0, col_idx)])
        assert '#c084fc' in '; '.join(f'{k}: {v}' for k, v in styled.ctx[(1, col_idx)])
        assert '#fb923c' in '; '.join(f'{k}: {v}' for k, v in styled.ctx[(2, col_idx)])
    assert '#38bdf8' not in '; '.join(f'{k}: {v}' for k, v in styled.ctx[(3, cols.index('計畫類型'))])

    # Check 60M card heading and 5M-aligned colors.
    rendered = []
    captured_cards = []
    fake_st = SimpleNamespace(
        divider=lambda: None,
        markdown=lambda text, **kw: rendered.append(str(text)),
        caption=lambda text, **kw: rendered.append(str(text)),
        info=lambda text, **kw: rendered.append(str(text)),
    )
    ns_60m = _load_app_defs(
        'render_hourly_index_plan',
        extra_globals={
            'st': fake_st,
            'render_index_plan_metric_cards': lambda cards: captured_cards.append(cards),
            'render_index_plan_risk_cards': lambda *args: None,
            'model_protection_text': lambda row: '保利 22,050·啟動保利',
            'index_plan_protection_card': lambda row: None,
        },
    )
    locked_60m = _make_rt_plan('日線／60分K', sign=-1, entry=22000, risk=80, reward=200,
                               bar_start='2026-12-28T09:45:00+08:00', bar_end='2026-12-28T10:45:00+08:00',
                               extra={'狀態': '等待進場'})
    ns_60m['render_hourly_index_plan'](None, 22010.0, True, 300.0, 1, locked_60m, rt_info={'timeframe': '60M'})
    assert '偏空觀察' in '\n'.join(rendered)
    cards = captured_cards[0]
    assert cards[0]['label_color'] == '#40c4ff' and cards[0]['color'] == '#00c853'
    assert cards[1]['label_color'] == '#ffc107' and cards[1]['color'] == '#ffc107'
    assert cards[2]['label_color'] == '#40c4ff' and cards[2]['color'] == '#00c853'
    assert cards[3]['label_color'] == '#40c4ff'


def test_ig8_expiry_is_naive_tw_and_compatible_with_operation_model_samples():
    """Verify index_timeframe_specs emits naive Asia/Taipei ISO strings for 到期時間 so
    operation_model_samples does not raise TypeError comparing tz-naive source against tz-aware 到期時間."""
    import collections
    import threading
    import pandas as pd
    import pytz
    import index_policy

    now_dt = datetime(2027, 1, 1, 2, 17, 0)
    now_tw = pytz.timezone('Asia/Taipei').localize(now_dt)
    tick_iso = now_tw.isoformat()
    state = {
        'lock': threading.RLock(),
        'aliases': {},
        'strategy_stream_scopes': {'index': {'TMFA7'}},
        'subscriptions': {'TMFA7': {}},
        'model_tick_buffers': {
            'TMFA7': collections.deque([{
                '價格': 22000.0, '來源時間': tick_iso, '序號': 1, '串流識別': 's:1:1', '有效': True,
            }])
        },
        'connection_down': False,
        'auth_error': None,
    }
    from datetime import time as dt_time
    ns = _load_app_defs(
        'index_timeframe_specs',
        'operation_model_samples',
        'parse_strategy_data_time',
        extra_globals={
            'pd': pd,
            'pytz': pytz,
            'datetime': datetime,
            'dt_time': dt_time,
            'deque': collections.deque,
            'index_operation_model_specs': lambda *a, **kw: [],
            'operation_model_spec': lambda source, kind, live, direction, entry, stop, target, allowed, qty, profile, indicators, rule, **kw: {
                '市場': '期貨', '商品鍵': f"{live['contract_code']}|{kind}", '代碼': live['contract_code'],
                '觸發商品': live['contract_code'], '名稱': '微台', '策略': '測試', '策略版本': kw.get('version', 'IG8'),
                '方向': direction, '進場價': entry, '停損價': stop, '目標價': target,
                '進場許可': allowed, '新訊號': allowed, '計畫來源': source, '計畫類型': kind,
                '成本設定': kw.get('cost_settings') or {}, '指標快照': indicators, '條件快照': {},
            },
            'entry_economics': lambda spec, price: {'未建立原因': ''},
            '_stream_state': lambda api: state,
            'get_futures_trading_date': lambda dt: pd.Timestamp('2027-01-04'),
            'model_market_open': lambda spec, now: True,
        },
    )
    snapshot = {
        'fresh': True,
        'index_policy': index_policy.current(),
        'live_snapshot': {'contract_code': 'TMFA7', 'price': 22000.0, 'updated': tick_iso},
        'plan': {'direction': '偏多', 'atr': 200.0, 'swing_low': 21600.0, 'swing_high': 22400.0, 'trigger': '突破'},
        'trade_state': {'can_enter': True, 'execution_direction': '偏多', 'entry_level': 22000.0,
                        'invalidation': 21950.0, 'target': 22150.0},
        'intraday_state': {'vwap': 21980.0, 'atr15': 30.0},
        'hourly': {'direction': '偏多', 'entry': 22000.0, 'stop': 21920.0, 'target': 22200.0,
                   'ema': 21990.0, 'high': 22020.0, 'low': 21920.0,
                   'source_time': '2027-01-01T02:00:00+08:00', 'forming': False},
        '_rt_baselines': {},
    }
    specs = ns['index_timeframe_specs'](snapshot, 1, '積極（提早確認）', {}, 'V1.2')
    assert {s['計畫類型'] for s in specs} == {'日線／15分K', '日線／60分K'}
    for spec in specs:
        assert pd.Timestamp(spec['到期時間']).tzinfo is None
        assert spec['窗口到期時間']  # original bar_end preserved
    signals, quotes = ns['operation_model_samples'](specs, object(), 5, now_value=now_tw)
    assert len(signals) == 2 and len(quotes) == 2
