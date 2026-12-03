import pandas as pd
import pytest

from test_core_calculations import load_app_symbols
from test_model_tracking import quote, signal
from model_tracking import advance, new_trade, performance


@pytest.fixture(scope='module')
def patterns():
    symbols = load_app_symbols('stock_pattern_plan', 'stock_pattern_confirmation', 'stock_opening_reference',
                               'calculate_daytrade_filter_result', 'build_trade_plan', 'get_tick_size',
                               'move_tick', 'round_to_tick', 'get_taiwan_tick_size', '_safe_number', '_as_float')
    symbols['calculate_limits'] = lambda close: (round(close * 1.1, 2), round(close * .9, 2))
    symbols['fmt_price'] = str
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
