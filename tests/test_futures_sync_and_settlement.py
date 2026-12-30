"""Unit tests for futures_settlement.py, futures_sync.py, and cross-room dedup in model_tracking.py."""

from __future__ import annotations

from datetime import date, datetime, time as dt_time
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import futures_settlement as fs
import futures_sync as fsync
import model_tracking as mt

TZ_TW = ZoneInfo('Asia/Taipei')


def _sample_universe() -> pd.DataFrame:
    return pd.DataFrame([
        {
            '契約鍵': 'CDF:202701', '期貨代碼': 'CDF', '契約月份': '202701',
            '名稱': '台積電期貨', '標的代號': '2330', '商品類型': '股票',
            'ETF期貨': False, '指數期貨': False, '小型期貨': False,
            '次月期貨': False, '月份順位': 0, '乘數': 2000,
            '收盤價': 1000.0, '買價': 999.0, '賣價': 1001.0, '當日成交口數': 5000, '未平倉量': 12000,
        },
        {
            '契約鍵': 'CDF:202702', '期貨代碼': 'CDF', '契約月份': '202702',
            '名稱': '台積電期貨', '標的代號': '2330', '商品類型': '股票',
            'ETF期貨': False, '指數期貨': False, '小型期貨': False,
            '次月期貨': True, '月份順位': 1, '乘數': 2000,
            '收盤價': 1005.0, '買價': 1004.0, '賣價': 1006.0, '當日成交口數': 800, '未平倉量': 2000,
        },
        {
            '契約鍵': 'QFF:202701', '期貨代碼': 'QFF', '契約月份': '202701',
            '名稱': '小型台積電期貨', '標的代號': '2330', '商品類型': '股票',
            'ETF期貨': False, '指數期貨': False, '小型期貨': True,
            '次月期貨': False, '月份順位': 0, '乘數': 100,
            '收盤價': 1000.0, '買價': 999.0, '賣價': 1001.0, '當日成交口數': 9000, '未平倉量': 15000,
        },
        {
            '契約鍵': 'QFF:202702', '期貨代碼': 'QFF', '契約月份': '202702',
            '名稱': '小型台積電期貨', '標的代號': '2330', '商品類型': '股票',
            'ETF期貨': False, '指數期貨': False, '小型期貨': True,
            '次月期貨': True, '月份順位': 1, '乘數': 100,
            '收盤價': None, '買價': 1002.0, '賣價': 1006.0, '當日成交口數': 0, '未平倉量': 120,
        },
        {
            '契約鍵': 'DHF:202701', '期貨代碼': 'DHF', '契約月份': '202701',
            '名稱': '鴻海期貨', '標的代號': '2317', '商品類型': '股票',
            'ETF期貨': False, '指數期貨': False, '小型期貨': False,
            '次月期貨': False, '月份順位': 0, '乘數': 2000,
            '收盤價': 200.0, '買價': 199.5, '賣價': 200.5, '當日成交口數': 4000, '未平倉量': 8000,
        },
        {
            '契約鍵': 'DHF:202702', '期貨代碼': 'DHF', '契約月份': '202702',
            '名稱': '鴻海期貨', '標的代號': '2317', '商品類型': '股票',
            'ETF期貨': False, '指數期貨': False, '小型期貨': False,
            '次月期貨': True, '月份順位': 1, '乘數': 2000,
            '收盤價': None, '買價': None, '賣價': None, '當日成交口數': 0, '未平倉量': 0,
        },
        {
            '契約鍵': 'TX:202701', '期貨代碼': 'TX', '契約月份': '202701',
            '名稱': '臺股期貨', '標的代號': 'TX', '商品類型': '指數',
            'ETF期貨': False, '指數期貨': True, '小型期貨': False,
            '次月期貨': False, '月份順位': 0, '乘數': 200,
            '收盤價': 23000.0, '買價': 22999.0, '賣價': 23001.0, '當日成交口數': 100000, '未平倉量': 80000,
        },
        {
            '契約鍵': 'NYF:202701', '期貨代碼': 'NYF', '契約月份': '202701',
            '名稱': '元大台灣50ETF期貨', '標的代號': '0050', '商品類型': 'ETF',
            'ETF期貨': True, '指數期貨': False, '小型期貨': False,
            '次月期貨': False, '月份順位': 0, '乘數': 1000,
            '收盤價': 190.0, '買價': 189.9, '賣價': 190.1, '當日成交口數': 1200, '未平倉量': 3000,
        },
    ])


def test_filter_stock_pool_futures_standard_and_small_ordering_and_exclusions():
    stock_pool = pd.DataFrame([
        {'代號': '2330', '名稱': '台積電'},
        {'代號': '2317', '名稱': '鴻海'},
        {'代號': '0050', '名稱': '元大台灣50'},
        {'代號': 'TX', '名稱': '假指數'},
        {'代號': '9999', '名稱': '無股期'},
    ])
    result = fsync.filter_stock_pool_futures(stock_pool, _sample_universe())
    assert result['契約鍵'].tolist() == ['CDF:202701', 'QFF:202701', 'DHF:202701']
    assert result['_stock_pool_order'].tolist() == [0, 0, 1]
    assert result['契約規格'].tolist() == [
        '標準型 (2000股)', '小型 (100股)', '標準型 (2000股)',
    ]
    assert result['乘數'].tolist() == [2000, 100, 2000]
    assert result['期交稅率'].tolist() == [0.00002, 0.00002, 0.00002]

    reversed_pool = pd.DataFrame([
        {'代號': '2317', '名稱': '鴻海'},
        {'代號': '2330', '名稱': '台積電'},
    ])
    rev = fsync.filter_stock_pool_futures(reversed_pool, _sample_universe())
    assert rev['契約鍵'].tolist() == ['DHF:202701', 'CDF:202701', 'QFF:202701']
    assert rev['_stock_pool_order'].tolist() == [0, 1, 1]

    no_small = fsync.filter_stock_pool_futures(stock_pool, _sample_universe(), include_small=False)
    assert no_small['契約鍵'].tolist() == ['CDF:202701', 'DHF:202701']

    assert fsync.filter_stock_pool_futures(pd.DataFrame(), _sample_universe()).empty
    assert fsync.filter_stock_pool_futures(stock_pool, pd.DataFrame()).empty


def test_evaluate_futures_trigger_and_pnl_economics_standard_vs_small():
    costs = {'futures_contracts': 1, 'futures_fee': 10, 'slippage_ticks': 1}
    base_row = {
        '標的代號': '2330',
        '期貨代碼': 'CDF',
        '方向': '偏多',
        '進場價': 1000.0,
        '目標價': 1020.0,
        '停損價': 990.0,
        '保本價': 1001.0,
        '跳動點': 1.0,
        '期交稅率': 0.00002,
    }
    std = fsync.evaluate_futures_trigger_and_pnl(
        {**base_row, '契約鍵': 'CDF:202701', '小型期貨': False, '乘數': 2000},
        live_price=1010.0,
        costs=costs,
    )
    sml = fsync.evaluate_futures_trigger_and_pnl(
        {**base_row, '契約鍵': 'QFF:202701', '小型期貨': True, '乘數': 100},
        live_price=1010.0,
        costs=costs,
    )
    assert std['event'] == 'TRIGGERED'
    assert std['multiplier'] == 2000
    assert sml['multiplier'] == 100
    assert std['pnl']['毛損益'] == 20000.0
    assert std['pnl']['交易成本'] == 20 + round(1000.0 * 2000 * 0.00002) + round(1010.0 * 2000 * 0.00002)
    assert std['pnl']['模擬損益'] == std['pnl']['毛損益'] - std['pnl']['交易成本']
    assert std['pnl_display']['color'] == fsync.TW_COLOR_UP
    assert sml['pnl']['毛損益'] == 1000.0
    assert sml['pnl']['交易成本'] == 20 + round(1000.0 * 100 * 0.00002) + round(1010.0 * 100 * 0.00002)
    assert sml['pnl']['模擬損益'] == sml['pnl']['毛損益'] - sml['pnl']['交易成本']
    assert std['economics']['目標淨損益'] == mt.entry_economics(
        {**base_row, '市場': '期貨', '乘數': 2000, '成本設定': costs}, 1000.0
    )['目標淨損益']

    loss_eval = fsync.evaluate_futures_trigger_and_pnl(
        {**base_row, '契約鍵': 'CDF:202701', '小型期貨': False, '乘數': 2000, '模擬進場價': 1000.0},
        live_price=989.0,
        costs=costs,
        position_state='模擬持倉',
    )
    assert loss_eval['event'] == 'STOP_HIT'
    assert loss_eval['pnl']['模擬損益'] < 0
    assert loss_eval['pnl_display']['color'] == fsync.TW_COLOR_DOWN

    be_eval = fsync.evaluate_futures_trigger_and_pnl(
        {**base_row, '契約鍵': 'CDF:202701', '小型期貨': False, '乘數': 2000, '模擬進場價': 1000.0},
        live_price=1001.0,
        costs=costs,
        position_state='模擬持倉',
    )
    assert be_eval['event'] == 'BREAKEVEN_HIT'

    missing_eval = fsync.evaluate_futures_trigger_and_pnl(
        {**base_row, '契約鍵': 'CDF:202701', '小型期貨': False, '乘數': 2000},
        live_price=None,
    )
    assert missing_eval['event'] == 'NO_DATA'
    assert missing_eval['pnl_display']['text'] == '—'
    assert missing_eval['pnl_display']['color'] == fsync.TW_COLOR_NEUTRAL


def test_cross_room_futures_deduplication_and_model_tracker(tmp_path):
    def _fut_sig(contract_key, source_room, source_label, multiplier, entry=1000.0):
        return {
            '交易日': '2027-01-18',
            '市場': '期貨',
            '商品鍵': contract_key,
            '契約鍵': contract_key,
            '代碼': contract_key,
            '名稱': '台積電期貨',
            '交易時段': '日盤',
            '策略': '當沖',
            '策略版本': 'V1.2-exec2-fd2',
            '方向': '偏多',
            '訊號價': entry,
            '來源時間': '2027-01-18T09:10:00+08:00',
            '進場價': entry,
            '停損價': entry - 10.0,
            '目標價': entry + 20.0,
            '跳動點': 1.0,
            '乘數': multiplier,
            '期交稅率': 0.00002,
            '計畫來源': source_label,
            '計畫類型': '期貨當沖',
            '來源房間': source_room,
            '保利規則': mt.PROTECTION_POLICY,
        }

    s_std_fut = _fut_sig('CDF:202701', 'futures', '股期戰略室', 2000)
    s_std_linked = _fut_sig('CDF:202701', 'stock_linked_futures', '股票連動期貨', 2000)
    s_sml_linked = _fut_sig('QFF:202701', 'stock_linked_futures', '股票連動期貨', 100)

    deduped, deduped_quotes = fsync.deduplicate_futures_tracking_signals(
        [s_std_linked, s_std_fut, s_sml_linked],
        {
            '期貨|CDF:202701': {'有效': False, '來源時間': '2027-01-18T09:09:59+08:00'},
            '期貨|cdf:202701': {'有效': True, '來源時間': '2027-01-18T09:10:00+08:00'},
        },
    )
    assert [s['契約鍵'] for s in deduped] == ['CDF:202701', 'QFF:202701']
    assert deduped[0]['來源房間'] == 'futures'
    assert list(deduped_quotes.keys()) == ['期貨|CDF:202701']
    assert deduped_quotes['期貨|CDF:202701']['有效'] is True

    filtered_existing, _ = fsync.deduplicate_futures_tracking_signals(
        [s_std_fut, s_sml_linked], {}, existing_keys={'期貨|CDF:202701'}
    )
    assert [s['契約鍵'] for s in filtered_existing] == ['QFF:202701']

    # ModelTracker cross-batch deduplication across rooms + independent std/small tracking
    tracker = mt.ModelTracker(tmp_path / 'dedup.sqlite', start=False)
    tracker.process([s_std_fut], {})
    tracker.process([s_std_linked, s_sml_linked], {})
    records = tracker.records()
    assert sorted(r['商品鍵'] for r in records) == ['CDF:202701', 'QFF:202701']
    cdf_record = next(r for r in records if r['商品鍵'] == 'CDF:202701')
    assert cdf_record['計畫來源'] == '股期戰略室'

    # Also verify `標的` fallback in submit batch deduplication
    alias_sig = {k: v for k, v in s_std_linked.items() if k not in ('商品鍵', '契約鍵')}
    alias_sig['標的'] = 'CDF:202701'
    batched = mt._deduplicate_futures_batch([alias_sig, s_std_fut, s_sml_linked])
    assert sorted(r['商品鍵'] for r in batched) == ['CDF:202701', 'QFF:202701']


def test_settlement_window_boundaries_holidays_and_after_close():
    # Jan 2027 third Wednesday is 2027-01-20; no holidays.
    holidays_empty = lambda _y: {}
    t_minus_3 = fs.get_settlement_window_status(datetime(2027, 1, 15, 10, 0, tzinfo=TZ_TW), holidays_fn=holidays_empty)
    assert t_minus_3['in_window'] is False
    assert t_minus_3['trading_days_to_settlement'] == 3
    assert t_minus_3['settlement_date'] == date(2027, 1, 20)
    assert t_minus_3['near_month'] == '202701'
    assert t_minus_3['far_month'] == '202702'
    assert t_minus_3['rolled_after_close'] is False

    t_minus_2 = fs.get_settlement_window_status(datetime(2027, 1, 18, 9, 0, tzinfo=TZ_TW), holidays_fn=holidays_empty)
    assert t_minus_2['in_window'] is True
    assert t_minus_2['trading_days_to_settlement'] == 2
    assert t_minus_2['window_dates'] == [date(2027, 1, 18), date(2027, 1, 19), date(2027, 1, 20)]

    t_minus_1 = fs.get_settlement_window_status(datetime(2027, 1, 19, 12, 0, tzinfo=TZ_TW), holidays_fn=holidays_empty)
    assert t_minus_1['in_window'] is True
    assert t_minus_1['trading_days_to_settlement'] == 1

    t_before = fs.get_settlement_window_status(datetime(2027, 1, 20, 13, 29, tzinfo=TZ_TW), holidays_fn=holidays_empty)
    assert t_before['in_window'] is True
    assert t_before['trading_days_to_settlement'] == 0
    assert t_before['rolled_after_close'] is False
    assert t_before['near_month'] == '202701'

    t_after = fs.get_settlement_window_status(datetime(2027, 1, 20, 13, 30, tzinfo=TZ_TW), holidays_fn=holidays_empty)
    assert t_after['rolled_after_close'] is True
    assert t_after['in_window'] is False
    assert t_after['near_month'] == '202702'
    assert t_after['far_month'] == '202703'
    assert t_after['settlement_date'] == date(2027, 2, 17)

    # Holiday skipping: mark Tue 2027-01-19 closed (matching TWSE (month, day) dict format).
    holidays_tue = lambda y: {(1, 19): '模擬國定假日'} if y == 2027 else {}
    t_hol = fs.get_settlement_window_status(datetime(2027, 1, 15, 10, 0, tzinfo=TZ_TW), holidays_fn=holidays_tue)
    assert t_hol['window_dates'] == [date(2027, 1, 15), date(2027, 1, 18), date(2027, 1, 20)]
    assert t_hol['in_window'] is True
    assert t_hol['trading_days_to_settlement'] == 2

    # Holiday on 3rd Wednesday shifts settlement day to Thursday 2027-01-21.
    holidays_wed = lambda y: {(1, 20): '模擬結算休市'} if y == 2027 else {}
    t_shifted_holiday = fs.get_settlement_window_status(datetime(2027, 1, 20, 10, 0, tzinfo=TZ_TW), holidays_fn=holidays_wed)
    assert t_shifted_holiday['settlement_date'] == date(2027, 1, 21)
    assert t_shifted_holiday['window_dates'] == [date(2027, 1, 18), date(2027, 1, 19), date(2027, 1, 21)]
    assert t_shifted_holiday['in_window'] is False
    t_shifted_t1 = fs.get_settlement_window_status(datetime(2027, 1, 19, 10, 0, tzinfo=TZ_TW), holidays_fn=holidays_wed)
    assert t_shifted_t1['in_window'] is True
    assert t_shifted_t1['trading_days_to_settlement'] == 1
    t_shifted_t0 = fs.get_settlement_window_status(datetime(2027, 1, 21, 10, 0, tzinfo=TZ_TW), holidays_fn=holidays_wed)
    assert t_shifted_t0['in_window'] is True
    assert t_shifted_t0['trading_days_to_settlement'] == 0

    # Explicit settlement_fn callback compatibility (matches app.get_near_month_futures_settlement).
    def fake_settlement_fn(ref_dt):
        if ref_dt.date() == date(2027, 1, 20) and ref_dt.time() >= dt_time(13, 30):
            return date(2027, 2, 17)
        return date(2027, 1, 20)

    cb_after = fs.get_settlement_window_status(
        datetime(2027, 1, 20, 13, 45, tzinfo=TZ_TW),
        settlement_fn=fake_settlement_fn,
        holidays_fn=holidays_empty,
    )
    assert cb_after['rolled_after_close'] is True
    assert cb_after['near_month'] == '202702'
    assert cb_after['in_window'] is False

    # Direct helpers
    closed = {date(2027, 1, 19)}
    assert fs.is_taiwan_trading_day(date(2027, 1, 16), closed) is False  # Saturday
    assert fs.is_taiwan_trading_day(date(2027, 1, 19), closed) is False  # Holiday
    assert fs.is_taiwan_trading_day(date(2027, 1, 18), closed) is True
    assert fs.previous_trading_days(date(2027, 1, 20), 2, closed) == [date(2027, 1, 15), date(2027, 1, 18)]


def test_spread_fallbacks_rollover_advice_and_paired_expansion():
    pos = fs.compute_near_far_spread(1000.0, 1010.0)
    assert pos['spread'] == 10.0
    assert pos['spread_pct'] == pytest.approx(1.0)
    assert pos['state'] == 'contango'
    assert pos['color'] == fs.TW_COLOR_UP
    assert pos['far_price_source'] == 'trade'

    neg = fs.compute_near_far_spread(1000.0, 990.0)
    assert neg['spread'] == -10.0
    assert neg['state'] == 'backwardation'
    assert neg['color'] == fs.TW_COLOR_DOWN

    flat = fs.compute_near_far_spread(1000.0, 1000.0)
    assert flat['spread'] == 0.0
    assert flat['state'] == 'flat'
    assert flat['color'] == fs.TW_COLOR_NEUTRAL

    mid = fs.compute_near_far_spread(1000.0, None, far_bid=1002.0, far_ask=1006.0)
    assert mid['spread'] == 4.0
    assert mid['far_price_source'] == 'mid'
    assert '(中價)' in mid['display']
    assert '中價' in mid['liquidity_warning']

    none_res = fs.compute_near_far_spread(1000.0, None)
    assert none_res['spread'] is None
    assert none_res['display'] == '—'
    assert none_res['far_price_source'] == 'none'
    assert none_res['liquidity_warning'] == '遠月無成交價，流動性不足'
    assert none_res['color'] == fs.TW_COLOR_NEUTRAL

    window = fs.get_settlement_window_status(datetime(2027, 1, 19, 10, 0, tzinfo=TZ_TW), closed_dates=set())
    advice = fs.build_rollover_advice(
        [
            {'root': 'CDF', 'name': '台積電期貨', 'near_month': '202701', 'far_month': '202702', **pos},
            {'root': 'QFF', 'name': '小型台積電期貨', 'near_month': '202701', 'far_month': '202702', **neg},
            {'root': 'DHF', 'name': '鴻海期貨', 'near_month': '202701', 'far_month': '202702', **none_res},
        ],
        window,
    )
    assert len(advice['items']) == 3
    cdf_adv, qff_adv, dhf_adv = advice['items']
    assert cdf_adv['long_color'] == fs.TW_COLOR_DOWN
    assert cdf_adv['short_color'] == fs.TW_COLOR_UP
    assert '價差鎖定套利' in cdf_adv['arbitrage']
    assert qff_adv['long_color'] == fs.TW_COLOR_UP
    assert qff_adv['short_color'] == fs.TW_COLOR_DOWN
    assert dhf_adv['regime'] == 'illiquid'
    assert fs.TW_COLOR_UP in advice['html']
    assert fs.TW_COLOR_DOWN in advice['html']
    assert fs.TW_COLOR_NEUTRAL in advice['html']

    universe = _sample_universe()
    pool = pd.DataFrame([{'代號': '2330'}, {'代號': '2317'}])
    near_rows = fsync.filter_stock_pool_futures(pool, universe)

    # Outside window: untouched
    non_win = fs.get_settlement_window_status(datetime(2027, 1, 11, 10, 0, tzinfo=TZ_TW), closed_dates=set())
    unchanged = fs.expand_settlement_paired_rows(near_rows, universe, non_win)
    assert unchanged['契約鍵'].tolist() == ['CDF:202701', 'QFF:202701', 'DHF:202701']

    # Inside window: adjacent near/far pairs with spread & mid-price / illiquid fallbacks
    paired = fs.expand_settlement_paired_rows(near_rows, universe, window)
    assert paired['契約鍵'].tolist() == [
        'CDF:202701', 'CDF:202702',
        'QFF:202701', 'QFF:202702',
        'DHF:202701', 'DHF:202702',
    ]
    assert paired['_leg_role'].tolist() == ['近月', '遠月', '近月', '遠月', '近月', '遠月']
    assert paired['_pair_group_id'].tolist() == [
        'CDF:202701', 'CDF:202701',
        'QFF:202701', 'QFF:202701',
        'DHF:202701', 'DHF:202701',
    ]
    assert paired.loc[0, '_spread_info']['spread'] == 5.0
    assert paired.loc[2, '_spread_info']['far_price_source'] == 'mid'
    assert paired.loc[2, '_spread_info']['spread'] == 4.0
    assert paired.loc[4, '_spread_info']['display'] == '—'
    assert paired.loc[4, '_spread_info']['liquidity_warning'] == '遠月無成交價，流動性不足'

    # Live quote override for far leg
    paired_live = fs.expand_settlement_paired_rows(
        near_rows,
        universe,
        window,
        live_quotes={'DHF:202702': {'收盤價': 202.0}},
    )
    assert paired_live.loc[4, '_spread_info']['spread'] == 2.0
    assert paired_live.loc[4, '_spread_info']['far_price_source'] == 'trade'

    # Sorting by pair group preserves adjacency
    resorted = paired.sort_values(['_stock_pool_order', '_pair_group_id', '_pair_leg_order']).reset_index(drop=True)
    assert resorted['契約鍵'].tolist() == paired['契約鍵'].tolist()


def test_sd9_daily_reentries_forwarded_by_model_tracker(tmp_path, monkeypatch):
    import stock_day

    seen_calls = []
    orig_retry = stock_day.retry_reason

    def spy_retry(previous, candidate, evidence, elapsed, **kwargs):
        seen_calls.append(dict(kwargs))
        return orig_retry(previous, candidate, evidence, elapsed, **kwargs)

    monkeypatch.setattr(stock_day, 'retry_reason', spy_retry)

    tracker = mt.ModelTracker(tmp_path / 'sd9_hook.sqlite', start=False)
    sig = {
        '交易日': '2027-01-18',
        '市場': '股票',
        '商品鍵': '2330',
        '代碼': '2330',
        '名稱': '台積電',
        '交易時段': '日盤',
        '策略': '當沖',
        '策略版本': 'V1.2-exec2-sd9-rr12',
        '方向': '多頭',
        '訊號價': 100.0,
        '來源時間': '2027-01-18T09:10:00+08:00',
        '進場價': 100.0,
        '停損價': 95.0,
        '目標價': 110.0,
        '跳動點': 0.5,
        '乘數': 1,
        '期交稅率': None,
        '進場品質檢查': True,
        '失效重觸規則': 'executable-reset-v1',
        '計畫來源': '股期戰略室',
        '計畫類型': '股票當沖',
        '保利規則': mt.PROTECTION_POLICY,
    }

    def _tick(price, sec, seq, cand=None):
        ts = f'2027-01-18T09:{10 + sec // 60:02d}:{sec % 60:02d}+08:00'
        t = {'來源時間': ts, '價格': price, '序號': seq, '串流識別': 'desktop:0', '有效': True}
        q = {
            **t, '交易日': '2027-01-18', '成交證據': [t],
            '策略': '當沖', '策略版本': sig['策略版本'],
            '計畫來源': '股期戰略室', '計畫類型': '股票當沖',
            '進場品質許可': True, '進場品質方向': '多頭', '進場品質時間': ts,
            '候選已重估': True, '再入規則': 'fresh-plan-v1',
            '指標快照': {'VWAP': 99.0, '近5分量比': 1.25},
            '候選計畫': {**(cand or sig), '來源時間': ts},
        }
        return q

    key = '股票|2330'
    tracker.process([sig], {key: _tick(100.0, 0, 1)})
    tracker.process([], {key: _tick(94.0, 1, 2)})
    cand = {**sig, '進場價': 102.0, '停損價': 97.0, '目標價': 112.0, '觸發條件': '兩分突破|回測守穩'}
    tracker.process([], {key: _tick(102.0, 190, 3, cand=cand)})
    assert seen_calls and seen_calls[0].get('daily_reentries') == 0


def test_resolve_contract_spec_and_index_etf_pnl():
    # Index futures with None AND margin-table placeholder 乘數=1
    for root, mult in [('TX', 200), ('MTX', 50), ('TMF', 10), ('TE', 4000), ('TF', 1000)]:
        for raw_m in (None, 1):
            spec, got_m = fsync.resolve_futures_contract_spec({
                '契約鍵': f'{root}:202701', '期貨代碼': root, '商品類型': '指數',
                '指數期貨': True, '小型期貨': root in ('MTX', 'TMF'), '乘數': raw_m,
            })
            assert got_m == mult
            assert spec == f'指數 ({mult}元/點)'

    # ETF standard & small
    etf_std_spec, etf_std_m = fsync.resolve_futures_contract_spec({
        '契約鍵': 'NYF:202701', '期貨代碼': 'NYF', '商品類型': 'ETF',
        'ETF期貨': True, '小型期貨': False, '乘數': None,
    })
    assert (etf_std_spec, etf_std_m) == ('ETF (1,000股)', 1000)
    etf_sml_spec, etf_sml_m = fsync.resolve_futures_contract_spec({
        '契約鍵': 'SRF:202701', '期貨代碼': 'SRF', '商品類型': 'ETF',
        'ETF期貨': True, '小型期貨': True, '乘數': None,
    })
    assert (etf_sml_spec, etf_sml_m) == ('ETF (100股)', 100)

    # Stock standard & small
    assert fsync.resolve_futures_contract_spec({
        '契約鍵': 'CDF:202701', '期貨代碼': 'CDF', '商品類型': '股票', '小型期貨': False, '乘數': None,
    }) == ('標準型 (2000股)', 2000)
    assert fsync.resolve_futures_contract_spec({
        '契約鍵': 'QFF:202701', '期貨代碼': 'QFF', '商品類型': '股票', '小型期貨': True, '乘數': None,
    }) == ('小型 (100股)', 100)

    # PnL check on TX (200/pt), MTX (50/pt), TMF (10/pt) with placeholder 乘數=1 and missing tick
    costs = {'futures_contracts': 1, 'futures_fee': 20, 'slippage_ticks': 1}
    for root, mult in [('TX', 200), ('MTX', 50), ('TMF', 10)]:
        ev = fsync.evaluate_futures_trigger_and_pnl(
            {
                '契約鍵': f'{root}:202701', '期貨代碼': root, '商品類型': '指數',
                '指數期貨': True, '乘數': 1, '方向': '偏多',
                '進場價': 23000.0, '停損價': 22950.0, '目標價': 23100.0,
            },
            live_price=23010.0,
            costs=costs,
        )
        assert ev['multiplier'] == mult
        assert ev['spec'] == f'指數 ({mult}元/點)'
        assert ev['tick_size'] == 1.0
        assert ev['pnl']['毛損益'] == 10.0 * mult
        expected_tax = round(23000.0 * mult * 0.00002) + round(23010.0 * mult * 0.00002)
        assert ev['pnl']['交易成本'] == 40 + expected_tax
        assert ev['pnl']['模擬損益'] == 10.0 * mult - (40 + expected_tax)


def test_settlement_pair_order_and_far_row_stripping():
    # Small root 'QAF' sorts alphabetically before standard root 'SXF'.
    universe = pd.DataFrame([
        {
            '契約鍵': 'SXF:202701', '期貨代碼': 'SXF', '契約月份': '202701',
            '名稱': '測試標準期貨', '標的代號': '3008', '商品類型': '股票',
            '小型期貨': False, '月份順位': 0, '乘數': 2000, '收盤價': 2500.0,
        },
        {
            '契約鍵': 'SXF:202702', '期貨代碼': 'SXF', '契約月份': '202702',
            '名稱': '測試標準期貨', '標的代號': '3008', '商品類型': '股票',
            '小型期貨': False, '月份順位': 1, '乘數': 2000, '收盤價': 2510.0,
        },
        {
            '契約鍵': 'QAF:202701', '期貨代碼': 'QAF', '契約月份': '202701',
            '名稱': '測試小型期貨', '標的代號': '3008', '商品類型': '股票',
            '小型期貨': True, '月份順位': 0, '乘數': 100, '收盤價': 2500.0,
        },
        {
            '契約鍵': 'QAF:202702', '期貨代碼': 'QAF', '契約月份': '202702',
            '名稱': '測試小型期貨', '標的代號': '3008', '商品類型': '股票',
            '小型期貨': True, '月份順位': 1, '乘數': 100, '收盤價': 2510.0,
        },
    ])
    near_rows = universe[universe['月份順位'] == 0].copy().reset_index(drop=True)
    near_rows['_stock_pool_order'] = 0
    near_rows['_提示狀態'] = 'trigger'
    near_rows['_提示摘要'] = '近月已觸發'
    near_rows['_預判階段'] = 'active'
    near_rows['_計畫可執行性'] = '通過'
    near_rows['模擬進場價'] = 2495.0
    near_rows['保利價'] = 2498.0

    window = fs.get_settlement_window_status(datetime(2027, 1, 19, 10, 0, tzinfo=TZ_TW), closed_dates=set())
    paired = fs.expand_settlement_paired_rows(near_rows, universe, window)
    assert paired['契約鍵'].tolist() == ['SXF:202701', 'SXF:202702', 'QAF:202701', 'QAF:202702']
    assert paired['_pair_order'].tolist() == [0, 0, 1, 1]
    assert paired['_pair_leg_order'].tolist() == [0, 1, 0, 1]

    # Sorting by (_stock_pool_order, _pair_order, _pair_leg_order) keeps standard before small.
    sorted_df = paired.sort_values(['_stock_pool_order', '_pair_order', '_pair_leg_order']).reset_index(drop=True)
    assert sorted_df['契約鍵'].tolist() == ['SXF:202701', 'SXF:202702', 'QAF:202701', 'QAF:202702']

    # Near-leg alert/position fields are stripped from far-month rows.
    for col in ('_提示狀態', '_提示摘要', '_預判階段', '_計畫可執行性', '模擬進場價', '保利價'):
        far_vals = paired.loc[paired['_leg_role'] == '遠月', col]
        assert far_vals.isna().all(), f'expected {col} stripped on far-month rows'


