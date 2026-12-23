"""Stock auction and partial bar views must stay separate from model inputs."""
from collections import deque
from types import SimpleNamespace
from threading import RLock

import pandas as pd
import pytest

from stock_intraday_reference import reference_prices
from test_core_calculations import load_app_symbols


@pytest.fixture(scope="module")
def helpers():
    return load_app_symbols(
        '_stream_payload', '_stream_datetime', '_stream_number', 'stock_gap_reference',
        'render_stock_auction_prices', 'stock_close_display_rows', 'display_trade_plan_levels',
        'apply_opening_reference', 'render_stock_preopen_reference', 'parse_trade_plan_numbers',
        'has_trade_prediction_signal', 'fmt_price', '_to_number', '_safe_number',
        '_format_compact_number', '_signed_percent', 'move_tick', 'get_tick_size',
        'round_to_tick', 'get_taiwan_tick_size', 'calculate_limits',
    )


@pytest.fixture
def view(helpers):
    ns = helpers
    state = dict(lock=RLock(), quotes={}, aliases={}, model_tick_buffers={'2330': deque()})
    now = pd.Timestamp('2026-12-18 09:06:00', tz='Asia/Taipei')
    ui = dict(sj_api=object(), stock_auto_timer_seconds=2, stock_independent_auto_timer_seconds=2)
    ns.update(datetime=SimpleNamespace(now=lambda tz: now), _stream_state=lambda _: state,
              st=SimpleNamespace(session_state=ui), is_market_closed_func=lambda day: False,
              stock_close_display_day=lambda moment: None, model_market_open=lambda *a: True,
              latest_completed_stock_trading_date=lambda t: t.date() - pd.Timedelta(days=1),
              adjust_to_next_market_day=lambda day: day, load_model_tracking_costs=lambda: {},
              _json_safe=lambda x: x,
              stock_preopen_reference=lambda *a: ('進 101｜利 104｜損 99｜保啟 103', '',
                  dict(方向='多頭', 停損價=99, 目標價=104, 預判分級='候選預判')))
    def push(price, age, trial=False):
        stamp = (now.tz_localize(None) - pd.Timedelta(seconds=age)).to_pydatetime()
        ns['_stream_payload'](ui['sj_api'], SimpleNamespace(
            code='2330', close=price, price_chg=price-100, datetime=stamp,
            simtrade=trial, volume=1, total_volume=30), 'STK')

    def render(row, room='stock'):
        data = pd.DataFrame([dict(代號='2330', 收盤價='100', 進出場預判='等待｜缺資料',
                                  訊號狀態='⚪ 資料不足', 資料狀態='資料不足', _daytrade_health='缺資料',
                                  _交易日漲停價=110, _交易日跌停價=90) | row])
        before = data.copy()
        table = ns['render_stock_auction_prices'](data, room, '當沖')
        ns['display_trade_plan_levels'](table, '進出場預判', hints=True)
        pd.testing.assert_frame_equal(data, before)
        return table.iloc[0]
    return now, state, push, render


def test_quiet_trade_trial_and_resumption(view):
    now, state, push, render = view
    push(101, 80)
    push(102, 1, True)
    for room in ('stock', 'stock_independent'):
        row = render({}, room)
        assert row['收盤價'] == '101' and '試撮 102 09:05:59' in row['資料狀態']
        assert '可能緩撮' in row['資料狀態']
        assert '日K參考' in row['進出場預判'] and not row['_提示狀態']
    assert len(state['model_tick_buffers']['2330']) == 1
    assert state['quotes']['2330']['close'] == 101
    state['connection_down'] = True
    assert '末筆 09:04:40' in render({})['資料狀態']
    state['connection_down'] = False
    push(101, 0)
    assert '試撮' not in render({})['資料狀態']
    assert len(state['model_tick_buffers']['2330']) == 2


@pytest.mark.parametrize("hour,side,close", [(9,'多',101), (10,'空',99)])
@pytest.mark.parametrize("missing", [1, 2])
def test_partial_bars_display_only(helpers, view, hour, side, close, missing):
    now, _, _, render = view
    now = now.replace(hour=hour)
    helpers['datetime'] = SimpleNamespace(now=lambda tz: now)
    bars = pd.DataFrame(dict(High=102., Low=98., Close=100., Volume=10.),
                        index=pd.date_range(now.tz_localize(None) - pd.Timedelta(minutes=6),
                                            periods=6, freq='min')).drop(
        pd.date_range(now.tz_localize(None) - pd.Timedelta(minutes=3), periods=missing, freq='min'))
    ref = reference_prices(bars, SimpleNamespace(updated_at=now, close=close), now)
    assert len(bars) == 6 - missing
    for room in ('stock', 'stock_independent'):
        row = render({'_quote_reference':ref}, room)
        plan = row['進出場預判']
        assert plan.startswith(side + '·盤中參考｜進 ') and '｜目 ' in plan and '｜停 ' in plan and '｜保 ≈' in plan
        assert not row['_提示狀態'] and not helpers['has_trade_prediction_signal'](plan, row)
        assert '缺資料' in row['資料狀態']
    assert '日K參考' in render({})['進出場預判']


def test_no_stale_levels_or_overwritten_model(view):
    now, _, push, render = view
    push(102, 31, True)
    old = (now.tz_localize(None) - pd.Timedelta(days=1), 101, 102, 99, 100)
    row = render({'_quote_reference':old})
    assert '試撮' not in row['資料狀態'] and '盤中參考' not in row['進出場預判']
    for state in ('多·已進場', '空·已出場', '取消進場'):
        assert render({'進出場預判':state})['進出場預判'] == state
    assert render({'風險':'🚫 處置中'})['進出場預判'] == '報價 100｜待確認'


@pytest.mark.parametrize('risk', ['🔶 下個開盤日處置', '🚫 處置中'])
@pytest.mark.parametrize('gap', [True, False])
def test_disposition_keeps_prices_but_does_not_grant_permission(view, risk, gap):
    now, _, _, render = view
    fields = dict(風險=risk, 訊號狀態='⛔ 暫停', 盤中觸發='不交易：處置／注意風險',
                  _daytrade_data_time='2026/12/18 09:05:00', _daytrade_close=101,
                  _daytrade_vwap=100, _daytrade_or_high=102, _daytrade_or_low=98,
                  _daytrade_health='缺資料' if gap else '', _附加可記錄=False,
                  _quote_reference=(now.tz_localize(None),101,102,98,100) if gap else None)
    for room in ('stock','stock_independent'):
        row = render(fields, room)
        assert '盤中參考｜進 102.5' in row['進出場預判']
        assert row['風險'] == risk and row['訊號狀態'] == '⛔ 暫停'
        assert not row['_提示狀態'] and not row['_附加可記錄']


def test_refresh_preserves_last_print_for_reference_without_marking_it_fresh(view, monkeypatch):
    # Streamlit may retain a pre-upgrade stock_history module until a safe restart.
    import sys
    monkeypatch.setitem(sys.modules, 'stock_history', SimpleNamespace())
    now, _, _, render = view
    ns = load_app_symbols('refresh_daytrade_metrics_for_codes', 'fresh_strategy_stream_quote', '_stream_datetime')
    quotes = {'2330': SimpleNamespace(updated_at=now - pd.Timedelta(seconds=90), close=101, high=102,
                                      low=98, avg_price=100, source='stream')}
    calls = []
    ns.update(datetime=SimpleNamespace(now=lambda tz: now), ANALYSIS_MAX_WORKERS=1,
              fetch_stock_snapshot_map=lambda api, codes, snapshot_fallback: calls.append(snapshot_fallback) or quotes,
              get_shioaji_stock_contract=lambda *args: None, sync_strategy_stream_scope=lambda *args: None,
              get_strategy_intraday_history=lambda *a, **kw: pd.DataFrame(),
              refresh_stock_quotes_for_codes=lambda rows,*a,**kw:(rows,len(kw['snapshot_map'])))
    rows = pd.DataFrame([dict(代號='2330', 收盤價=100, _daytrade_guard_ready=True)])
    refreshed, ready, count = ns['refresh_daytrade_metrics_for_codes'](rows, True, object(), stream_only=True)
    assert calls == [False] and (ready, count) == (0, 0)
    assert not refreshed.at[0,'_daytrade_guard_ready']
    assert refreshed.at[0,'_daytrade_data_time'] is None
    row = render(refreshed.iloc[0].to_dict())
    assert '多·盤中參考' in row['進出場預判'] and '09:04:30' in row['資料狀態']
    assert not row['_提示狀態']


def test_price_limit_and_flat_market(helpers, view):
    now, _, _, render = view
    stamp = now.tz_localize(None)
    assert '日K參考' in render({'_quote_reference':(stamp,100,100,100,100)})['進出場預判']
    assert '盤中參考' not in render({'_quote_reference':(stamp,109,110,100,102)})['進出場預判']
    limited = render({'_quote_reference':(stamp,108,108.5,102,106)})['進出場預判']
    assert '目 110' in limited and '保 —' in limited


def test_waiting_reason_for_both_stock_tables(view):
    now, _, _, render = view
    for room in ('stock', 'stock_independent'):
        row = render(dict(方向依據='缺資料', _daytrade_issue='缺比較量',
                          _quote_reference=(now.tz_localize(None),101,102,98,100)), room)
        assert row['方向依據'] == '缺比較量' and '缺比較量' in row['資料狀態']
        assert '盤中參考' in row['進出場預判'] and not row['_提示狀態']


@pytest.mark.parametrize('price,label', [(110,'漲停'), (90,'跌停'), (74.3,'漲停')])
def test_quiet_limit_is_last_trade_only(view, price, label):
    _, state, push, render = view
    push(price, 80)
    if price == 74.3:
        state['quotes']['2330']['change_price'] = 6.7
    for room in ('stock', 'stock_independent'):
        fields = {'_交易日漲停價':None, '_交易日跌停價':None} if price == 74.3 else {}
        row = render(fields, room)
        assert f'末筆{label} 09:04:40' in row['資料狀態']
        assert f'末筆{label} {price}｜待新成交' == row['進出場預判']
        assert not row['_提示狀態']
        assert '已進場' in render({'進出場預判':'多·已進場'}, room)['進出場預判']
    state['connection_down'] = True
    assert '斷線' in render({})['資料狀態']
    state['connection_down'] = False
    push(101, 0)
    assert label not in render({})['資料狀態']


def test_intraday_trial_precedes_quiet_limit_until_real_trade(view):
    _, state, push, render = view
    push(90, 80)
    push(91, 2, True)
    row = render({})
    assert '可能緩撮' in row['資料狀態'] and '跌停' not in row['資料狀態']
    assert row['收盤價'] == '90' and not row['_提示狀態']
    assert len(state['model_tick_buffers']['2330']) == 1
    push(92, 0)
    assert '可能緩撮' not in render({})['資料狀態']


def book_update(helpers, now, side, *, age=1, **overrides):
    fields = {key: [0] * 5 for key in ('bid_price', 'bid_volume', 'ask_price', 'ask_volume')}
    fields[side + '_volume'][0] = 42
    fields.update(code='2330', volume=0, close=0, simtrade=False,
                  datetime=(now.tz_localize(None) - pd.Timedelta(seconds=age)).to_pydatetime())
    helpers['_stream_payload'](None, SimpleNamespace(**(fields | overrides)), 'STK')


@pytest.mark.parametrize('price,side,label,levels', [
    (110, 'bid', '漲停', '多·復撮回測參考｜進 107｜目 110｜停 105｜保 ≈109'),
    (90, 'ask', '跌停', '空·復撮回測參考｜進 93｜目 90｜停 95｜保 ≈91'),
])
@pytest.mark.parametrize('trial', [True, False])
def test_live_limit_view(helpers, view, price, side, label, levels, trial):
    now, state, push, render = view
    traded = 100 if trial else price
    push(traded, 80)
    book_update(helpers, now, side, close=price, simtrade=trial)
    for room in ('stock', 'stock_independent'):
        row = render({'_risk_atr14':8}, room)
        expected = '疑緩撮·試撮' + label if trial else label + '市價鎖單'
        assert expected in row['資料狀態']
        assert row['進出場預判'] == levels
        assert not row['_提示狀態'] and row['收盤價'] == str(traded)
        assert '已進場' in render({'進出場預判':'多·已進場｜進 100｜目 105｜停 98｜保 —'}, room)['進出場預判']
    assert len(state['model_tick_buffers']['2330']) == 1
    assert state['quotes']['2330']['close'] == traded
    state['connection_down'] = True
    assert expected not in render({})['資料狀態']
    state['connection_down'] = False
    push(101, 0)
    assert expected not in render({})['資料狀態']
    assert len(state['model_tick_buffers']['2330']) == 2


@pytest.mark.parametrize('fields', [
    dict(bid_price=[110,0,0,0,0]), dict(bid_volume=[0]*5), dict(ask_volume=[]),
    dict(ask_volume=[1,0,0,0,0]), dict(ask_volume=[0,0,0,0,1]),
    dict(suspend=True), dict(intraday_odd=True), dict(age=31),
    dict(ask_volume=[float('nan')]*5), dict(ask_price=None),
])
def test_no_lock_from_uncertain_books(helpers, view, fields):
    now, state, push, render = view
    push(110, 80)
    book_update(helpers, now, 'bid', **fields)
    assert '鎖單' not in render({'_risk_atr14':8})['資料狀態']
    assert len(state['model_tick_buffers']['2330']) == 1


def test_lock_clears_on_book_change_without_a_fill(helpers, view):
    now, state, push, render = view
    push(90, 5)
    book_update(helpers, now, 'ask', age=3)
    assert '跌停市價鎖單' in render({})['資料狀態']
    book_update(helpers, now, 'ask', bid_price=[90,0,0,0,0], bid_volume=[2,0,0,0,0])
    assert '鎖單' not in render({})['資料狀態']
    assert len(state['model_tick_buffers']['2330']) == 1


def test_no_limit_trial_before_opening_trade_or_at_close(view, helpers):
    now, _, push, render = view
    push(110, 1, True)
    assert '疑緩撮' not in render({})['資料狀態']
    push(101, 50)
    push(110, 15, True)
    from stock_limit_view import limit_state
    last = dict(source='stream', updated_at=now.tz_localize(None) - pd.Timedelta(seconds=50),
                close=101, volume=1)
    for at, age in [(now,15), (now.replace(hour=13,minute=25),1)]:
        local = at.tz_localize(None)
        assert not limit_state(local, last, None, dict(time=local-pd.Timedelta(seconds=age), price=110),110,90)


def test_book_repeat_is_not_trade_and_old_lock_remains_only_a_reference(helpers, view):
    now, state, push, render = view
    push(110, 80)
    book_update(helpers, now, 'bid', age=40, close=110, volume=1, total_volume=30)
    row = render({'_risk_atr14':8})
    assert '末筆漲停' in row['資料狀態'] and '鎖單' not in row['資料狀態']
    assert '復撮回測參考' in row['進出場預判'] and not row['_提示狀態']
    assert len(state['model_tick_buffers']['2330']) == 1


def test_limit_reference_bounds_and_manual_side(helpers):
    from stock_limit_view import unlock_reference
    def preview(sign, atr, mean=None, side='系統自動'):
        return unlock_reference(sign, 110, 90, atr, mean, side, helpers['round_to_tick'], helpers['fmt_price'])
    assert '指定方向' in preview(1, 8, side='空')
    assert '指定方向' in preview(-1, 8, side='多')
    assert '進 ' not in preview(1, .01)
    assert '進 ' not in preview(-1, 80)
    assert '停 100' in preview(1, None, mean=100)
    assert '停 100' in preview(-1, None, mean=100)


@pytest.mark.parametrize('room', ['stock', 'stock_independent'])
def test_short_2464_reference_stays_anchored_without_chasing(view, room):
    now, _, _, render = view
    base = dict(
        _daytrade_data_time='2026/12/18 09:05:00',
        _daytrade_or_high=191.5, _daytrade_or_low=182.0, _daytrade_vwap=183.0,
        _risk_atr14=17.0, _交易日漲停價=210.0, _交易日跌停價=172.0,
        _系統方向='空頭', _daytrade_health='', 訊號狀態='⛔ 暫停',
        盤中觸發='不交易：風控測試', 風險='🚫 處置中',
    )
    plans = []
    for price in (180.0, 179.5, 179.0):
        row = render({**base, '收盤價': price, '_daytrade_close': price}, room)
        assert row['進出場預判'].startswith('空·盤中參考｜進 182｜'), row['進出場預判']
        assert not row['_提示狀態']
        plans.append(row['進出場預判'])
    assert len(set(plans)) == 1


@pytest.mark.parametrize('room', ['stock', 'stock_independent'])
def test_gap_mode_new_low_anchors_to_vwap_without_chasing(view, room):
    now, _, _, render = view
    stamp = now.tz_localize(None)
    plans = []
    for price in (180.0, 179.5, 179.0):
        row = render({
            '收盤價': price, '_risk_atr14': 17.0,
            '_交易日漲停價': 210.0, '_交易日跌停價': 172.0,
            '_daytrade_health': '缺資料',
            '_quote_reference': (stamp, price, 191.5, price, 183.0),
        }, room)
        assert row['進出場預判'].startswith('空·盤中參考｜進 183｜'), row['進出場預判']
        assert not row['_提示狀態']
        plans.append(row['進出場預判'])
    assert len(set(plans)) == 1


def test_long_side_breakout_symmetry(view):
    now, _, _, render = view
    # Near OR high breakout (7767): 95.6 -> fixed entry 95.7 even at price 95.7.
    near = render({
        '收盤價': 95.7, '_daytrade_data_time': '2026/12/18 09:05:00',
        '_daytrade_close': 95.7, '_daytrade_or_high': 95.6, '_daytrade_or_low': 92.0,
        '_daytrade_vwap': 94.0, '_risk_atr14': 6.0,
        '_交易日漲停價': 102.0, '_交易日跌停價': 83.8, '_系統方向': '多頭',
        '_daytrade_health': '', '風險': '下個開盤日處置',
    })
    assert near['進出場預判'].startswith('多·盤中參考｜進 95.7｜'), near['進出場預判']
    # Above OR high with higher completed bar high (7765): anchors to completed high 659 -> entry 660.
    above = render({
        '收盤價': 656.0, '_daytrade_data_time': '2026/12/18 09:05:00',
        '_daytrade_close': 656.0, '_daytrade_or_high': 650.0, '_daytrade_or_low': 620.0,
        '_daytrade_completed_high': 659.0, '_daytrade_vwap': 653.0, '_risk_atr14': 40.0,
        '_交易日漲停價': 700.0, '_交易日跌停價': 570.0, '_系統方向': '多頭',
        '_daytrade_health': '', '風險': '下個開盤日處置',
    })
    # Fixed OR retest (650) or completed breakout (660) — must NOT chase 657 (656 + 1 tick).
    assert '進 657｜' not in above['進出場預判']
    assert '多·盤中參考｜進 650｜' in above['進出場預判'] or '多·盤中參考｜進 660｜' in above['進出場預判']


def test_reference_prices_does_not_expand_completed_bars_with_latest():
    now = pd.Timestamp('2026-12-18 09:10:00')
    bars = pd.DataFrame(
        dict(High=102.0, Low=98.0, Close=100.0, Volume=10.0),
        index=pd.date_range('2026-12-18 09:04:00', periods=5, freq='min'),
    )
    ref = reference_prices(bars, SimpleNamespace(updated_at=now, close=97.0), now)
    assert ref is not None
    _, latest, high, low, _ = ref
    assert latest == 97.0 and high == 102.0 and low == 98.0


def test_local_reference_anchors_to_structural_levels(helpers):
    from stock_intraday_reference import local_reference
    now = pd.Timestamp('2026-12-18 09:10:00')
    plans = []
    for price in (180.0, 179.5, 179.0):
        row = {
            '_quote_time': '2026/12/18 09:09:30', '收盤價': price,
            '_交易日漲停價': 210.0, '_交易日跌停價': 172.0, '_risk_atr14': 17.0,
            '_daytrade_or_low': 182.0, '_daytrade_vwap': 183.0,
            '_points': [{'tag': '支', 'val': 175.0}],
        }
        result = local_reference(
            row, None, now, '空', helpers['move_tick'], helpers['round_to_tick'], helpers['fmt_price'],
        )
        assert result is not None
        text, _ = result
        assert text.startswith('空·盤中參考｜進 182｜'), text
        plans.append(text)
    assert len(set(plans)) == 1


def test_stock_close_display_rows_guards_mismatched_strategy_date(helpers):
    rows = pd.DataFrame([
        {'代號': '2330', '_ma5': 95.0, '_strategy_data_as_of': '2026/12/18', '5日線價差': 'OLD'},
        {'代號': '2317', '_ma5': 100.0, '_strategy_data_as_of': '2026/12/22', '5日線價差': ''},
        {'代號': '2454', '_ma5': 100.0, '_strategy_data_as_of': '', '5日線價差': ''},
    ])
    quotes = {
        '2330': {'price': 102.0, 'change': 2.0, 'date': '2026-12-22'},
        '2317': {'price': 105.0, 'change': 5.0, 'date': '2026-12-22'},
        '2454': {'price': 103.0, 'change': 3.0, 'date': '2026-12-22'},
    }
    display = helpers['stock_close_display_rows'](rows, quotes)
    assert display.loc[display['代號'] == '2330', '5日線價差'].iloc[0] == ''
    assert display.loc[display['代號'] == '2317', '5日線價差'].iloc[0] == '5'
    assert display.loc[display['代號'] == '2454', '5日線價差'].iloc[0] == '3'
