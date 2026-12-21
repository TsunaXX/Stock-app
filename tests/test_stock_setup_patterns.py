import pandas as pd
import pytest

from test_core_calculations import load_app_symbols
from test_model_tracking import quote, signal
from model_tracking import DEFAULT_COSTS, ModelTracker, advance, new_trade, performance
from stock_preopen import preopen_profile, preopen_report, preopen_risk_labels


@pytest.fixture(scope='module')
def patterns():
    symbols = load_app_symbols('stock_pattern_plan', 'stock_pattern_confirmation', 'stock_opening_reference', 'display_trade_plan_levels',
                               'calculate_daytrade_filter_result', 'build_guarded_stock_trade_plan', 'build_trade_plan', 'get_tick_size',
                               'move_tick', 'round_to_tick', 'get_taiwan_tick_size', '_safe_number', '_as_float',
                               'STOCK_PREOPEN_RULES', 'stock_preopen_reference', 'calculate_risk_filter_result',
                               '_format_compact_number', '_to_number')
    symbols['calculate_limits'] = lambda close: (round(close * 1.1, 2), round(close * .9, 2))
    symbols['fmt_price'] = str
    symbols.update(preopen_risk_labels=preopen_risk_labels, market_risk_checked_for_row=lambda *_: True)
    symbols['determine_stock_direction'] = lambda *args, **kwargs: {'direction': '多頭'}
    return symbols


def base(**fields):
    return {'_strategy_close': 100, '_risk_atr14': 4, '_plan_prev_high': 104,
            '_plan_prev_low': 94, '_ma5': 97, '_risk_ma20': 94,
            '_strategy_change_rate': 4.5, '_stock_daily_pattern': {},
            '_交易日漲停價': 110, '_交易日跌停價': 90,
            '_strategy_data_as_of': '2026/12/03', **fields}


def test_daily_range_rejects_single_outlier(patterns):
    bars = pd.DataFrame({'High': [104, 104.5, 103, 104, 104.5],
                         'Low': [98, 98.5, 99, 99, 98], 'Close': [100] * 5})
    profile = patterns['stock_daily_pattern'](bars, 4)
    assert profile == {'high': 104.5, 'low': 98}
    bars.loc[0, 'High'] = 125
    assert patterns['stock_daily_pattern'](bars, 4) == {}


def test_preopen_selects_range_pullback_and_gap(patterns):
    choose = patterns['stock_pattern_plan']
    assert choose(base(), '多頭', reference=True)['label'] == '回測'
    quiet = base(_plan_prev_low=98, _risk_ma20=99, _strategy_change_rate=0, _stock_daily_pattern={'high': 104, 'low': 96})
    assert choose(quiet, '空頭', reference=True)['label'] == '區間'
    quiet['_stock_daily_pattern'] = {}
    assert choose(quiet, '多頭', reference=True)['label'] == '突破'
    gap = choose(base(_plan_prev_high=102, _points=[]), '多頭', 105, reference=True)
    assert gap['label'] == '跳空回測'
    assert gap['target'] > gap['entry'] > gap['stop']
    summary, status = patterns['stock_opening_reference'](base(), '2026/12/03', '系統自動', trial_price=107)
    assert '跳空' in status or '跳空' in summary
    assert patterns['stock_opening_reference'](base(), '2026/12/02', '系統自動')[0] == '—'


def test_pullback_requires_touch_reclaim_volume_and_vwap(patterns):
    check = patterns['calculate_daytrade_filter_result']
    row = base(_daytrade_phase='開盤區間完成', _daytrade_open=100, _daytrade_close=97.1,
               _daytrade_vwap=96.5, _daytrade_or_high=103, _daytrade_or_low=96,
               _daytrade_completed_first=96.9, _daytrade_completed_second=97.1,
               _daytrade_completed_low=96.8, _daytrade_completed_high=97.2,
               _daytrade_confirmation='多頭', _daytrade_volume_ratio=1.1, 代號='2330')
    outcome = check(row, '多頭')
    assert outcome['eligible'] and outcome['stock_setup']['label'] == '回測'
    assert '回測' in patterns['build_trade_plan'](row, '多頭', True, outcome)['summary']
    assert not check({**row, '_daytrade_completed_second': 96.95}, '多頭')['eligible']
    assert not check({**row, '_daytrade_completed_low': 94}, '多頭')['eligible']
    assert not check({**row, '_daytrade_completed_low': 97.05}, '多頭')['eligible']
    assert not check({**row, '_daytrade_volume_ratio': None}, '多頭')['eligible']
    assert not check({**row, '_daytrade_confirmation': ''}, '多頭')['eligible']
    assert not check({**row, '_daytrade_phase': '開盤形成中'}, '多頭')['eligible']
    assert not check(row, '多頭', disposition_codes=['2330'])['eligible']


def test_pattern_permission_does_not_fill_old_plan():
    plan = new_trade({**signal(), '進場型態識別': '回測|100'})
    hit = {**quote(100, 1), '進場品質許可': True, '進場品質方向': plan['方向'],
           '進場品質時間': plan['來源時間'], '進場型態識別': '區間|100'}
    hit['價格'] = plan['進場價']
    updated = advance(plan, hit)
    assert updated.get('模擬進場價') is None


def test_performance_counts_waiting_and_gap_by_pattern():
    records = [{'市場': '股票', '策略': '當沖', '策略類型': '回測支撐／壓力型', '策略版本': '新版',
                '交易ID': '1', '資料缺口': True, '模擬進場價': 100, '狀態': '監控中斷'},
               {'市場': '股票', '策略': '當沖', '策略類型': '回測支撐／壓力型', '策略版本': '新版',
                '交易ID': '2', '狀態': '訊號失效'}]
    cohort = performance(records)[1].iloc[0]
    assert cohort['已發布訊號數'] == 2 and cohort['實際進場率(%)'] == 50
    assert cohort['訊號失效比例(%)'] == 50 and cohort['資料缺口比例(%)'] == 50
    assert cohort['勝率(%)'] is None



@pytest.mark.parametrize('label, first, second, low, passes', [
    ('區間', 104, 104.2, 103.9, True),
    ('區間', 103.9, 104.2, 103.8, False),
    ('跳空延續', 104, 104.2, 103.9, True),
    ('跳空回測', 104.05, 104.2, 103.99, True),
    ('跳空回測', 104.05, 104.2, 104.01, False),
    ('缺口回補', 103.9, 104.2, 103.9, False),
    ('缺口回補', 104, 104.2, 103.9, True),
])
def test_distinct_intraday_confirmation(patterns, label, first, second, low, passes):
    row = {'_daytrade_phase': '開盤區間完成', '_daytrade_close': 104.2,
           '_daytrade_completed_first': first, '_daytrade_completed_second': second,
           '_daytrade_completed_high': 104.2, '_daytrade_completed_low': low}
    setup = {'label': label, 'entry': 104.1, 'anchor': 104, 'stop': 102}
    assert patterns['stock_pattern_confirmation'](row, setup, '多頭') is passes


def test_preopen_low_range_keeps_points_and_costs_only_make_it_candidate(patterns):
    history = pd.DataFrame({'High': [101.0]*10, 'Low': [100.0]*10, 'Close': [100.5]*10,
                            'Volume': [100.0]*9 + [250.0]},
                           index=pd.bdate_range(end='2026-12-03', periods=10))
    history.iloc[0, 0] = 150.0
    profile = preopen_profile(history, 2.0)
    assert profile['近5日平均振幅'] == profile['近10日振幅中位數'] == 1
    assert profile['近10日平均振幅'] > profile['近10日振幅中位數']
    assert profile['近期振幅／ATR14'] == .5
    row = base(代號='6199', _strategy_close=100.5, _plan_prev_high=101, _plan_prev_low=100,
               _risk_ma20=100, _ma5=100.3, _risk_atr14=2, _strategy_change_rate=.1,
               _stock_preopen_profile=profile)
    reference = patterns['stock_preopen_reference']
    config = {'risk': {}, 'extension': 2, 'block_attention': True,
              'costs': {**DEFAULT_COSTS, 'stock_min_fee': 0, 'slippage_ticks': 0, 'stock_discount': 1}}
    summary, status, details = reference(row, '2026/12/03', '系統自動', None, config, None)
    assert '進 ' in summary and '｜利 ' in summary and '｜損 ' in summary and '｜保啟 ' in summary
    assert details['預判分級'] == '開盤參考'
    assert {'振幅不足', '高量低振幅'}.issubset(details['風險標示'])
    assert '振幅不足' in status
    costs = {**config['costs'], 'slippage_ticks': 15}
    points, status, details = reference(row, '2026/12/03', '系統自動', None, {**config, 'costs': costs}, None)
    assert points == summary and details['預判分級'] == '候選預判'
    assert '風報比' in status and '振幅不足' in status
    for market in ({'disposition': ['6199']}, {'attention': {'6199': 2}}):
        points, status, _ = reference(row, '2026/12/03', '系統自動', None, {**config, 'risk': market}, None)
        assert points == '—' and '排除' in status
    assert reference(row, '2026/12/04', '系統自動', None, config, None)[0] == '—'


@pytest.mark.parametrize('side,stop,target,expected', [
    ('多頭', 68, 72.2, '—'), ('多頭', 68, 74.2, '—'), ('多頭', 68, 76, '≈74.2'),
    ('空頭', 74.2, 70, '—'), ('空頭', 74.2, 68, '—'), ('空頭', 74.2, 66, '≈68.0'),
])
def test_preopen_protection_must_activate_before_target(patterns, monkeypatch, side, stop, target, expected):
    import re
    monkeypatch.setitem(patterns, 're', re)
    monkeypatch.setitem(patterns, 'determine_stock_direction', lambda *a, **kw: {'direction': side})
    monkeypatch.setitem(patterns, 'stock_pattern_plan', lambda *a, **kw: {
        'kind': '突破', 'entry': 71.1, 'stop': stop, 'target': target})
    config = {'risk': {}, 'extension': 2, 'block_attention': True, 'costs': DEFAULT_COSTS}
    row = base(代號='2468', _strategy_close=71, _ma5=71, _risk_ma20=71)
    summary, status, _ = patterns['stock_preopen_reference'](row, '2026/12/03', '系統自動', None, config, None)
    rows = pd.DataFrame({'進出場預判': [summary]})
    patterns['display_trade_plan_levels'](rows, '進出場預判')
    assert rows.at[0, '進出場預判'] == f'進 71.1｜目 {target}｜停 {stop}｜保 {expected}'
    if expected == '—':
        assert '候選預判' in status and '風報比不足' in status


def test_preopen_trials_follow_original_gap_and_do_not_use_out_of_range_price(patterns):
    row = base(代號='2330', _plan_prev_high=102, _points=[])
    evaluate = patterns['stock_preopen_reference']
    config = {'risk': {}, 'extension': 2, 'block_attention': True, 'costs': DEFAULT_COSTS}
    points, _, _ = evaluate(row, '2026/12/03', '系統自動', None, config, None)
    assert evaluate(row, '2026/12/03', '系統自動', 130, config, None)[0] == points
    trial = evaluate(row, '2026/12/03', '系統自動', 105, config, None)[2]
    assert trial['策略類型'] == '跳空應對型' and trial['試撮參考']


def test_preopen_records_only_diagnostics_and_checks_later_completed_candles(tmp_path):
    tracker = ModelTracker(tmp_path / 'preopen.sqlite', start=False)
    quote = {'盤前評估': True, '休市': True, '有效': False, '交易日': '2026-12-04',
             '策略': '當沖', '策略版本': '股票當沖盤前 v1', '計畫類型': '股票當沖',
             '計畫來源': '股期戰略室', '來源時間': '2026-12-04T08:43:00+08:00',
             '候選診斷': {'商品鍵': '6199', '方向': '多頭', '策略類型': '回測支撐／壓力型',
                          '預判分級': '候選預判', '候選': True, '評估階段': '盤前參考', '未建立原因': '淨風報比不足',
                          '進場價': 100, '停損價': 99, '目標價': 103, '風險標示': ['振幅不足']}}
    assert tracker.submit([], {'股票|6199': quote})
    assert not tracker.leases
    tracker.process([], {'股票|6199': quote})
    tracker.process([], {'股票|6199': {**quote, '來源時間': '2026-12-04T08:44:00+08:00',
                                         '候選診斷': {**quote['候選診斷'], '策略類型': '整理區間突破型'}}})
    tracker.process([], {'股票|6199': {**quote, '交易日': '2026-12-07',
                                         '來源時間': '2026-12-04T14:30:00+08:00',
                                         '盤前核對日K': [('2026-12-04', 102, 98)]}})
    rows = tracker.diagnostics('2026-12-04', '2026-12-04')
    assert len(rows) == 1 and rows[0]['策略類型'] == '整理區間突破型'
    assert rows[0]['進場點位觸及'] is True and rows[0]['停利點位觸及'] is False
    report, warnings, _, _ = preopen_report(rows, [], rows)
    assert report[0]['候選預判率(%)'] == report[0]['進場點位觸及率(%)'] == 100
    assert report[0]['停利點位觸及率(%)'] == 0 and report[0]['盤中監控樣本'] == 0
    assert warnings[0]['標示'] == '振幅不足'
    trade = {'交易日': '2026-12-04', '商品鍵': '6199', '市場': '股票', '策略': '當沖',
             '狀態': '已平倉', '識別版本': 2, '同步確認': True, '模擬進場價': 100, '模擬損益': '150.00'}
    cohort = preopen_report(rows, [trade, {**trade, '資料缺口': True}], rows)[0][0]
    assert cohort['完整交易數'] == 1 and cohort['完整交易淨損益'] == 150
    assert cohort['完整交易勝率(%)'] == cohort['盤中記錄進場率(%)'] == 100
    assert not tracker.records() and not tracker.entry_permissions


def test_stock_preopen_shared_view_reuses_daily_result_and_hands_off_at_open(patterns):
    from datetime import datetime
    from types import SimpleNamespace
    import pytz

    symbols = load_app_symbols('apply_opening_reference', 'render_stock_preopen_reference', 'STOCK_PREOPEN_VERSION',
                               '_safe_number', '_to_number', 'latest_completed_stock_trading_date',
                               'adjust_to_next_market_day', 'display_trade_plan_levels', 'parse_trade_plan_numbers',
                               'has_trade_prediction_signal')
    clock = pytz.timezone('Asia/Taipei').localize(datetime(2026, 12, 4, 8, 44))

    class FrozenClock:
        now = staticmethod(lambda _tz: clock)

    submissions = []
    state = {}
    calls = []

    def evaluate(*args):
        calls.append(args[3])
        return patterns['stock_preopen_reference'](*args)

    symbols.update(datetime=FrozenClock, st=SimpleNamespace(session_state=state),
                   is_market_closed_func=lambda day: day.weekday() >= 5,
                   model_market_open=lambda row, now: now.weekday() < 5 and 9 <= now.hour < 13,
                   get_app_secret=lambda _: None, _json_safe=lambda v: v,
                   load_model_tracking_costs=lambda: DEFAULT_COSTS, stock_preopen_reference=evaluate,
                   get_model_tracker=lambda _: SimpleNamespace(submit=lambda _, q: not submissions.append(q)))
    main = pd.DataFrame([base(代號='6199', 名稱='天品', 進出場預判='—', 訊號狀態='')])
    independent = main.copy()
    apply = symbols['apply_opening_reference']
    trial = {'6199': 105}
    apply(main, True, '當沖', room='stock', trials=trial)
    apply(independent, True, '當沖', room='stock_independent', trials=trial)
    assert main['進出場預判'].tolist() == independent['進出場預判'].tolist()
    assert '保啟' in main.at[0, '進出場預判']
    apply(main, True, '當沖', room='stock', trials=trial)
    assert calls == [None, None] and len(submissions) == 2
    clock = clock.replace(hour=8, minute=50)
    apply(main, True, '當沖', room='stock', trials=trial)
    assert calls[-1] == 105 and submissions[-1]['股票|6199']['交易日'] == '2026-12-04'
    clock = clock.replace(hour=9, minute=0)
    main.at[0, '進出場預判'] = '盤中點位'
    apply(main, True, '當沖', room='stock', trials=trial)
    assert main.at[0, '進出場預判'] == '盤中點位' and len(submissions) == 3
    import re
    symbols['re'] = re
    waiting = main.copy()
    waiting.at[0, '進出場預判'] = '等待｜累積分 K'
    waiting.at[0, '資料狀態'] = '🟢 正常'
    waiting.at[0, '訊號狀態'] = '觀望'
    for room in ('stock', 'stock_independent'):
        view = waiting.copy()
        apply(view, True, '當沖', room=room, trials=trial)
        assert calls[-1] is None
        symbols['display_trade_plan_levels'](view, '進出場預判', hints=True)
        plan = view.at[0, '進出場預判']
        assert '開盤參考' in plan and all(tag in plan for tag in ('進 ', '目 ', '停 ', '保 '))
        assert '累積分 K' in view.at[0, '訊號狀態']
        assert not symbols['has_trade_prediction_signal'](plan) and not view.at[0, '_提示狀態']
    count = len(calls)
    clock = clock.replace(minute=14, second=59)
    for original in ('—', '觀望｜風報空間不足'):
        view = waiting.copy()
        view.at[0, '進出場預判'] = original
        apply(view, True, '當沖', room='stock')
        assert '開盤參考' in view.at[0, '進出場預判']
    assert len(calls) == count
    for override in ({'進出場預判': '多·已進場｜進 100｜目 106｜停 96'},
                     {'進出場預判': '候選｜進 100｜目 106｜停 96'}, {'進出場預判': '取消進場'},
                     {'盤中觸發': '不交易：處置／注意風險'}, {'建議方向': '🟢 空'},
                     {'_daytrade_close': 150}, {'_data_stale': True}):
        view = waiting.assign(**override)
        original = view.copy()
        apply(view, True, '當沖', room='stock')
        pd.testing.assert_frame_equal(view, original)
    clock = clock.replace(minute=15, second=0)
    view = waiting.copy()
    apply(view, True, '當沖', room='stock')
    pd.testing.assert_frame_equal(view, waiting)
    assert len(submissions) == 3
    clock = clock.replace(day=5, hour=8, minute=50)
    main.at[0, '_strategy_data_as_of'] = '2026/12/04'
    apply(main, True, '當沖', room='stock')
    assert calls[-1] is None and submissions[-1]['股票|6199']['交易日'] == '2026-12-07'


@pytest.mark.parametrize('side, close, entry, ma5', [
    ('多頭', 103.9, 104.5, 101),
    ('空頭', 96.2, 95.9, 99),
])
def test_completed_opening_range_releases_an_alternative_without_relaxing_risk(patterns, monkeypatch, side, close, entry, ma5):
    monkeypatch.setitem(patterns, 'stock_pattern_plan', lambda *a, **kw: {'kind': '跳空應對型', 'label': '跳空觀察'})
    row = base(代號='2330', 收盤價=close, _daytrade_phase='開盤區間完成', _daytrade_open_confirmed=True,
               _daytrade_open=100, _daytrade_close=close, _daytrade_vwap=100,
               _daytrade_or_high=104, _daytrade_or_low=96, _daytrade_confirmation=side,
               _daytrade_guard_ready=True, _daytrade_volume_ratio=.85, _daytrade_recent_volume_ratio=1.2,
               _ma5=ma5, _交易日漲停價=115, _交易日跌停價=85)
    evaluate = patterns['calculate_daytrade_filter_result']
    allowed = evaluate(row, side)
    sign = 1 if side == '多頭' else -1
    edge = 104 if sign == 1 else 96
    adverse = {**row, '_stock_market_bias': '偏空' if sign == 1 else '偏多', '_risk_atr14': 5}
    assert not evaluate(adverse, side)['eligible']
    held = {**adverse, '_daytrade_completed_first': edge + sign,
            '_daytrade_completed_second': edge + sign * .5,
            '_daytrade_second_low' if sign == 1 else '_daytrade_second_high': edge,
            '_daytrade_close': edge + sign}
    assert evaluate(held, side)['eligible']
    assert allowed['eligible'] and allowed['stock_setup']['entry'] == entry
    assert allowed['rule'].startswith('觀察：接近') and '同向量能回升' in allowed['rule']
    costs = {**DEFAULT_COSTS, 'slippage_ticks': 0}
    build = patterns['build_trade_plan']
    assert build(row, side, True, allowed, costs)['valid']
    hit = {**row, '_daytrade_close': entry}
    assert evaluate(hit, side)['rule'].startswith('觸發：開盤區間替代')
    assert build(hit, side, True, evaluate(hit, side), costs)['valid']
    assert not build(hit, side, True, evaluate(hit, side), {**costs, 'slippage_ticks': 25})['valid']
    limited = {**row, '_交易日漲停價': 105, '_交易日跌停價': 95}
    assert not build(limited, side, True, evaluate(limited, side), costs)['valid']
    assert not evaluate(row, side, disposition_codes=['2330'])['eligible']
    for overrides in (
        {'_daytrade_phase': '開盤形成中'}, {'_daytrade_open_confirmed': False},
        {'_daytrade_confirmation': ''}, {'_daytrade_guard_reason': '均價反覆穿越'},
        {'_daytrade_close': 101 if side == '多頭' else 99},
        {'_daytrade_volume_ratio': .79}, {'_daytrade_recent_volume_ratio': 1.09},
        {'_ma5': 105 if side == '多頭' else 95}, {'_daytrade_recent_volume_ratio': None},
    ):
        assert not evaluate({**row, **overrides}, side)['eligible']

    far = {**row, '_daytrade_close': 101 if side == '多頭' else 99, '_daytrade_confirmation': ''}
    waiting = evaluate(far, side)
    assert waiting['preview_only'] and not waiting['eligible']
    preview = patterns['build_guarded_stock_trade_plan'](far, side, True, waiting, costs)
    assert preview['tracking_only'] and not preview['valid'] and '待' in preview['summary']
    assert str(entry) in preview['summary']

    reclaim = {**row, '_daytrade_close': 101.4 if side == '多頭' else 98.6,
               '_daytrade_completed_first': 100.5 if side == '多頭' else 99.5,
               '_daytrade_completed_second': 101 if side == '多頭' else 99,
               '_daytrade_first_low': 99.9, '_daytrade_first_high': 100.5,
               '_daytrade_completed_low': 99.9 if side == '多頭' else 98.8,
               '_daytrade_completed_high': 101 if side == '多頭' else 100.5}
    recovered = evaluate(reclaim, side)
    assert recovered['eligible'] and recovered['stock_setup']['label'] == '盤中回測再啟動'
    assert 96 <= recovered['stock_setup']['target'] <= 104
    assert not evaluate({**reclaim, '_daytrade_confirmation': ''}, side)['eligible']


@pytest.mark.parametrize('fields, side, trial, kind', [
    ({'_plan_prev_low': 98, '_risk_ma20': 99, '_strategy_change_rate': 0}, '空頭', None, '趨勢突破型'),
    ({}, '多頭', None, '回測支撐／壓力型'),
    ({'_plan_prev_low': 98, '_risk_ma20': 99, '_strategy_change_rate': 0,
      '_stock_daily_pattern': {'high': 104, 'low': 96}}, '空頭', None, '整理區間突破型'),
    ({'_plan_prev_high': 102, '_points': []}, '多頭', 105, '跳空應對型'),
])
def test_preopen_low_range_preserves_each_setup(patterns, monkeypatch, fields, side, trial, kind):
    monkeypatch.setitem(patterns, 'determine_stock_direction', lambda *a, **kw: {'direction': side})
    evaluate = patterns['stock_preopen_reference']
    row = base(代號='2330')
    row.update(fields)
    config = {'risk': {}, 'extension': 2, 'block_attention': True, 'costs': DEFAULT_COSTS}
    points, _, normal = evaluate(row, '2026/12/03', '系統自動', trial, config, None)
    low_points, status, low = evaluate({**row, '_stock_preopen_profile': {'近期振幅／ATR14': .6}},
                                       '2026/12/03', '系統自動', trial, config, None)
    assert normal['策略類型'] == low['策略類型'] == kind
    assert points == low_points and points.startswith('進 ')
    assert normal['預判分級'] == low['預判分級']
    assert '振幅不足' in status and '振幅不足' in low['風險標示']


def test_preopen_report_compares_cohorts_and_counts_only_available_touch_results():
    day = '2026-12-04'
    low = {'交易日': day, '商品鍵': 'L', '預判分級': '候選預判', '策略類型': '突破',
           '風險標示': preopen_risk_labels({'近期振幅／ATR14': .6}), '進場點位觸及': True}
    normal = {**low, '商品鍵': 'N', '預判分級': '開盤參考', '風險標示': [],
              '進場點位觸及': False, '停利點位觸及': False}
    trades = [{'交易日': day, '商品鍵': 'L', '市場': '股票', '策略': '當沖', '狀態': '已平倉',
               '模擬損益': 50, '識別版本': 2, '同步確認': True}]
    diagnostics = [{'交易日': day, '商品鍵': code, '計畫類型': '股票當沖', '進場許可': permission}
                   for code, permission in [('L', '有效'), ('N', '等待')]]
    summary = {r['分組']: r for r in preopen_report([low, normal], trades, diagnostics)[0]}
    metrics = ('有效預判率(%)', '候選預判率(%)', '進場點位觸及率(%)', '停利點位觸及率(%)',
               '盤中放行率(%)', '完整交易勝率(%)')
    assert [summary['振幅不足'][key] for key in metrics] == [0, 100, 100, None, 100, 100]
    assert [summary['未標示振幅不足'][key] for key in metrics] == [100, 0, 0, 0, 0, None]


def test_early_and_late_candidates_do_not_grant_permission(patterns, monkeypatch):
    monkeypatch.setitem(patterns, 'stock_pattern_plan', lambda *a, **kw: {'kind':'跳空應對型','label':'跳空觀察'})
    evaluate = patterns['calculate_daytrade_filter_result']
    row = base(代號='2330', 收盤價=104, _daytrade_close=104, _daytrade_adaptive=True,
               _daytrade_open=101, _daytrade_vwap=100, _daytrade_open_confirmed=True,
               _daytrade_phase='開盤形成中', _daytrade_confirmation='多頭',
               _daytrade_or_high=105, _daytrade_or_low=96, _daytrade_guard_ready=True,
               _daytrade_early_high=104, _daytrade_early_low=96,
               _daytrade_volume_ratio=.7, _交易日漲停價=115)
    assert not evaluate(dict(row,_daytrade_early_low=None),'多頭')['eligible']
    assert evaluate(row,'多頭')['eligible']
    assert not evaluate(row,'多頭',disposition_codes=['2330'])['preview_only']
    for phase in ['開盤形成中','開盤區間完成']:
        thin = dict(row, _daytrade_phase=phase, _daytrade_or_high=104, _daytrade_volume_ratio=.5)
        result = evaluate(thin,'多頭')
        assert not result['eligible'] and result['preview_only']
        plan = patterns['build_guarded_stock_trade_plan'](thin,'多頭',True,result,dict(DEFAULT_COSTS,slippage_ticks=0))
        assert '候選' in plan['summary'] and '104.5' in plan['summary'] and not plan['valid'] and plan['tracking_only']
    for ratio, recent in [(.85,None),(.65,1.05),(.52,1.25)]:
        assert evaluate(dict(thin,_daytrade_volume_ratio=ratio,_daytrade_recent_volume_ratio=recent),'多頭')['eligible']
    assert not evaluate(dict(thin,_daytrade_volume_ratio=.84,_daytrade_recent_volume_ratio=1.04),'多頭')['eligible']


@pytest.mark.parametrize('sign',[1,-1])
def test_tail_new_range_preserves_quality_and_risk_gates(patterns,monkeypatch,sign):
    monkeypatch.setitem(patterns,'stock_pattern_plan',lambda *a,**kw: {})
    direction='多頭' if sign==1 else '空頭'
    row=base(代號='2330',收盤價=100,_daytrade_close=100,_daytrade_adaptive=True,
             _daytrade_data_time='2026/12/15 13:21:00',_daytrade_open_confirmed=True,
             _daytrade_vwap=100-4*sign,_daytrade_phase='開盤區間完成',
             _daytrade_confirmation=direction,_daytrade_or_high=110,_daytrade_or_low=90,
             _daytrade_guard_ready=True,_daytrade_volume_ratio=1.7,_daytrade_recent_volume_ratio=2,
             _daytrade_completed_first=100-2*sign,_daytrade_completed_second=100-sign,
             _daytrade_first_high=99.5 if sign==1 else 103,_daytrade_first_low=97 if sign==1 else 100.5,
             _daytrade_second_high=103,_daytrade_second_low=97,
             _daytrade_completed_high=99.9 if sign==1 else 103,_daytrade_completed_low=97 if sign==1 else 100.5)
    evaluate=patterns['calculate_daytrade_filter_result']
    result=evaluate(row,direction)
    assert result['eligible'] and result['stock_setup']['label']=='尾盤順勢突破'
    assert not evaluate(row,direction,disposition_codes=['2330'])['eligible']
    for field,value in [('_daytrade_recent_volume_ratio',.4),('_daytrade_confirmation',''),
                        ('_daytrade_data_time','2026/12/15 13:25:00')]:
        assert not evaluate({**row,field:value},direction)['eligible']


def test_stock_adaptive_rr_gate(patterns):
    from model_tracking import stock_plan_rr
    check = patterns['check_plan_execution']
    row = {'收盤價':100,'_rr12':True}
    costs = dict(DEFAULT_COSTS,slippage_ticks=0,stock_discount=1)
    assert not check(row,True,'多頭',100,90,112,costs)['未建立原因']
    assert check(row,True,'多頭',100,90,111.5,costs)['未建立原因']
    assert check(row,True,'多頭',100,99,101.2,DEFAULT_COSTS)['未建立原因']
    assert check({'收盤價':100},True,'多頭',100,90,112,costs)['未建立原因']
    assert stock_plan_rr(signal(策略版本='V1.2-exec2-test-rr12'))==1.2
    assert stock_plan_rr(signal())==stock_plan_rr(signal(市場='期貨',策略版本='test-rr12'))==1.3


def test_early_windows_exclude_unfinished_bar():
    from types import SimpleNamespace
    ns = load_app_symbols('calculate_daytrade_metrics','_is_opening_micro_window','_safe_number','_stream_datetime')
    ns.update(vwap_guard=lambda *a:{'ready':True}, get_tick_size=lambda p:.5)
    bars = pd.DataFrame(dict(High=[101,102,103,104,105,199],Low=98,Close=101,Volume=5),
                        index=pd.date_range('2026-12-14 09:00',periods=6,freq='min'))
    for minute, expected in [(2,None),(3,103),(4,103),(5,105)]:
        now = pd.Timestamp(f'2026-12-14 09:0{minute}:05',tz='Asia/Taipei')
        snap = SimpleNamespace(close=102,open=100,high=105,low=98,avg_price=100,total_volume=25,updated_at=now)
        result = ns['calculate_daytrade_metrics'](bars,snap,now_tw=now)
        assert result['_daytrade_early_high']==expected


def test_early_pattern_needs_complete_window_and_reclaim(patterns):
    confirm = patterns['stock_pattern_confirmation']
    setup = dict(entry=101,stop=98,anchor=100,label='跳空回測')
    row = dict(_daytrade_phase='開盤形成中',_daytrade_adaptive=True,_daytrade_open_confirmed=True,
               _daytrade_early_low=99,_daytrade_early_high=103,_daytrade_close=102,
               _daytrade_completed_first=100.5,_daytrade_completed_second=101.5,
               _daytrade_completed_low=99.5,_daytrade_completed_high=102)
    assert confirm(row,setup,'多頭')
    for change in [dict(_daytrade_early_low=None),dict(_daytrade_completed_low=98),
                   dict(_daytrade_completed_second=100),dict(_daytrade_open_confirmed=False)]:
        assert not confirm({**row,**change},setup,'多頭')


@pytest.mark.parametrize('sign', [1, -1])
def test_midday_breakout_inside_opening_range(patterns, monkeypatch, sign):
    monkeypatch.setitem(patterns, 'stock_pattern_plan', lambda *a, **kw: {})
    direction = '多頭' if sign == 1 else '空頭'
    row = base(代號='2330', 收盤價=80.0, _交易日漲停價=88, _交易日跌停價=72, _ma5=80.0-2*sign, _risk_ma20=80.0-3*sign,
               _daytrade_close=80.0, _daytrade_adaptive=True, _daytrade_data_time='2026/12/17 10:00:00',
               _daytrade_open_confirmed=True, _daytrade_vwap=80.0-3*sign, _risk_atr14=6,
               _daytrade_phase='開盤區間完成', _daytrade_confirmation=direction,
               _daytrade_or_high=86.0, _daytrade_or_low=74.0, _daytrade_guard_ready=True,
               _daytrade_volume_ratio=.65, _daytrade_recent_volume_ratio=1.0,
               _daytrade_completed_first=80.0-1.5*sign, _daytrade_completed_second=80.0-sign,
               _daytrade_first_high=79.9 if sign == 1 else 82.0,
               _daytrade_first_low=78.0 if sign == 1 else 80.1,
               _daytrade_second_high=79.9 if sign == 1 else 82.0,
               _daytrade_second_low=78.0 if sign == 1 else 80.1,
               _daytrade_completed_high=79.9 if sign == 1 else 82.0,
               _daytrade_completed_low=78.0 if sign == 1 else 80.1)
    evaluate = patterns['calculate_daytrade_filter_result']
    result = evaluate(row, direction, market_lists_updated=True)
    assert result['eligible'] and result['score'] >= 75 and not result['preview_only']
    assert result['stock_setup']['label'] == '盤中順勢突破'
    plan = patterns['build_trade_plan'](row, direction, True, result, DEFAULT_COSTS)
    assert plan['valid'] and plan['reward_risk'] >= 1.2, plan
    assert result['stock_setup']['entry'] == 80.0
    costly = dict(DEFAULT_COSTS, slippage_ticks=10)
    assert not patterns['build_trade_plan'](row, direction, True, result, costly)['valid']
    assert not evaluate(dict(row, _daytrade_guard_reason='盤整'), direction)['eligible']
    opening = dict(row, _daytrade_phase='開盤形成中', _daytrade_early_low=74,
                   _daytrade_early_high=86, _daytrade_data_time='2026/12/17 09:11:39')
    early = evaluate(opening, direction)
    assert early['eligible'] and early['stock_setup']['entry'] == 80
    assert patterns['build_trade_plan'](opening, direction, True, early, DEFAULT_COSTS)['valid']
    for invalid in [dict(_daytrade_recent_volume_ratio=None), dict(_daytrade_early_high=None),
                    dict(_daytrade_guard_ready=False), dict(_data_stale=True),
                    dict(_daytrade_data_time='2026/12/17 09:04:59')]:
        assert not evaluate({**opening, **invalid}, direction)['eligible']
    # Without a held pullback only the stronger volume path is allowed.
    unheld = dict(row, **({'_daytrade_second_low': 78.7} if sign == 1 else {'_daytrade_second_high': 81.3}))
    assert not evaluate(unheld, direction)['eligible']
    assert not evaluate(row, direction, disposition_codes=['2330'])['eligible']
    assert not evaluate(row, direction, attention_counts={'2330': 2})['eligible']
    for changes in [
        {'_daytrade_recent_volume_ratio': .99}, {'_daytrade_recent_volume_ratio': None},
        {'_daytrade_volume_ratio': .64}, {'_daytrade_guard_ready': False},
        {'_daytrade_confirmation': ''}, {'_daytrade_completed_second': 80.0},
        {'_stock_market_bias': '偏空' if sign == 1 else '偏多'},
        {'_daytrade_data_time': '2026/12/17 12:30:00'}, {'_daytrade_data_time': '2026/12/17 09:14:59'},
        {'_data_stale': True}, {'_daytrade_adaptive': False},
        {'_daytrade_or_high': 81.0, '_daytrade_or_low': 79.0},
        {'_daytrade_close': 80.0 + sign},
    ]:
        assert not evaluate({**row, **changes}, direction)['eligible'], changes
    burst = dict(unheld, _daytrade_volume_ratio=.55, _daytrade_recent_volume_ratio=1.25)
    assert evaluate(burst, direction)['eligible']
    assert not evaluate(dict(burst, _daytrade_volume_ratio=.54), direction)['eligible']
