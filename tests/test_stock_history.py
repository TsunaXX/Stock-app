from concurrent.futures import Future
from datetime import datetime
from types import SimpleNamespace
import threading

import pandas as pd
import pytest

import stock_history as history
from test_core_calculations import load_app_symbols

NOW = pd.Timestamp('2026-12-17 10:30:12')
TODAY = NOW.date()
DAYS = history.prior_sessions(TODAY, lambda day: day.weekday() >= 5)


def bars(day, size=270):
    return pd.DataFrame(dict(Open=100, High=101, Low=99, Close=100, Volume=10),
                        index=pd.date_range(str(day)+' 09:00', periods=size, freq='min'))


def sample():
    return pd.concat([bars(d) for d in DAYS] + [bars(TODAY, 90)])


def test_shioaji_end_stamps_and_sessions():
    raw = bars(TODAY)
    raw.index += pd.Timedelta(minutes=1)
    assert history.stock_bars(raw).equals(bars(TODAY))
    raw.iloc[1, 4] = -1
    assert len(history.stock_bars(raw)) == 269
    days = history.prior_sessions(TODAY, lambda d: d.weekday() >= 5 or 11 <= d.day <= 16)
    assert [d.day for d in days] == [9, 10]


@pytest.mark.parametrize('gap,reason', [('09:00','開盤'), ('10:04','分 K'), ('10:29','近五分')])
def test_partial_nonempty_history(gap, reason):
    minute = NOW.floor('min')
    data = sample()
    assert not history.audit(data, minute, DAYS, 902)
    for day in (*DAYS, TODAY):
        partial = data.drop(pd.Timestamp(f'{day} {gap}'))
        assert history.audit(partial, minute, DAYS, 902) == {day:reason}
    assert history.audit(data, minute, DAYS, 899) == {TODAY:'累積量'}


class Pool:
    def __init__(self):
        self.jobs = []

    def submit(self, func, *args):
        future = Future()
        self.jobs.append((future, func, args))
        return future


def test_restart_partial_repair_once_for_both_rooms_and_epoch():
    ns = load_app_symbols('get_strategy_intraday_history', '_stream_number', '_stream_datetime',
                          'merge_stream_quote_into_intraday', 'calculate_daytrade_metrics',
                          '_is_opening_micro_window', '_safe_number')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.tz_localize(tz).to_pydatetime()

    pool = Pool()
    state = {'lock':threading.RLock(), 'strategy_history_pool':pool}
    quote = SimpleNamespace(updated_at=NOW, close=101, open=100, avg_price=100, total_volume=902)
    ns.update(datetime=Clock, get_tick_size=lambda p:.1, time=SimpleNamespace(monotonic=lambda:0, sleep=lambda _:None),
              _stream_state=lambda api:state, _stream_quote_for_contract=lambda *a:quote,
              API_REQUEST_GAP_SECONDS=.5, is_market_closed_func=lambda d:d.weekday() >= 5)
    calls = []
    class Raw(dict):
        __getattr__ = dict.__getitem__

    def kbars(contract, start, end):
        calls.append((start, end))
        frame = sample().loc[start:end]
        if len(calls) == 1:
            frame = frame.drop(pd.Timestamp('2026-12-17 09:05'))
        return Raw(ts=frame.index + pd.Timedelta(minutes=1), **frame.to_dict('list'))

    api, contract = SimpleNamespace(kbars=kbars), SimpleNamespace(code='2330')
    get = lambda: ns['get_strategy_intraday_history'](api, contract)
    def finish():
        f, func, args = pool.jobs[-1]
        f.set_result(func(*args))
    assert get().attrs['stock_health'] == '補齊中'
    finish()
    for _ in range(4):
        assert get().attrs['stock_health'] == '補齊中'
    assert len(pool.jobs) == 2
    finish()
    for _ in range(3):
        data = get()
        assert data.attrs['stock_health'] == ''
        assert data.loc[str(TODAY), 'Volume'].sum() == 902
        assert data.index.is_unique
    assert len(pool.jobs) == 2 and calls[-1] == (str(TODAY), str(TODAY))
    metrics = ns['calculate_daytrade_metrics'](data, quote, NOW)
    assert history.ready(metrics) and metrics['_daytrade_recent_volume_ratio'] == 1
    state['model_stream_epoch'] = 1
    assert get().empty and len(pool.jobs) == 3


def test_repair_failure_is_bounded_and_does_not_replace_live_minute():
    pool = Pool()
    current = sample().drop(pd.Timestamp('2026-12-16 10:26'))
    entry = {'data': current}
    quote = SimpleNamespace(updated_at=NOW, total_volume=900)
    errors = []
    def update(t):
        data = history.update(entry, quote, NOW, lambda d:d.weekday() >= 5, pool, None,
                              lambda df,*args:df, t, errors.append)
        entry['data'] = data
        assert data.attrs['stock_health'] == ''
        return data.attrs['stock_history_diagnostic']
    expected = '12/16 近五分 K 缺漏'
    assert update(0) == expected
    assert pool.jobs[-1][2] == (DAYS[-1], DAYS[-1])
    pool.jobs[-1][0].set_exception(TimeoutError())
    assert update(1) == update(59) == expected
    assert len(errors) == 1
    assert update(60) == expected
    pool.jobs[-1][0].set_result(pd.DataFrame())
    assert update(120) == update(3600) == expected and len(pool.jobs) == 2
    live = bars(TODAY, 91)
    live.iloc[-1, 3] = 101
    merged = history.merge_repair(live, bars(TODAY), NOW.floor('min'))
    assert merged.equals(live)


def test_short_status_never_masks_position_or_claims_a_signal():
    ns = load_app_symbols('display_trade_plan_levels', 'parse_trade_plan_numbers')
    rows = pd.DataFrame({'進出場預判':['缺量','觀望','多·已進場','空·已出場'],
                         '_daytrade_health':['補齊中','缺資料','補齊中','缺資料'],
                         '_daytrade_diagnostic':['開盤分 K 缺漏','成交報價過期','分 K 缺漏','量能不足'],
                         '訊號狀態':['🟡 等待']*4})
    ns['display_trade_plan_levels'](rows,'進出場預判',True)
    assert rows['進出場預判'].tolist() == ['補齊中｜開盤分 K 缺漏','缺資料｜成交報價過期','多·已進場','空·已出場']
    assert not rows['_提示狀態'].any()
    assert history.hint(['量','分數']) == '量弱、低分'
    assert history.hint(['價位']) == '待價'
    assert not history.ready({'_daytrade_data_time':NOW,'_daytrade_volume_ratio':1})


def test_repaired_day_rebases_cumulative_volume():
    current = sample().drop(pd.Timestamp("2026-12-17 10:29"))
    current.attrs["_stream_cumulative_volume"] = {"volume":890, "session":"2026-12-17T00:00:00"}
    recovered = history.merge_repair(current, bars(TODAY, 90), NOW.floor("min"))
    assert "_stream_cumulative_volume" not in recovered.attrs
    assert recovered.loc[str(TODAY), "Volume"].sum() == 900
    assert history.audit(recovered, NOW.floor("min"), DAYS, 902) == {}


def test_app_status_does_not_grant_entry():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string("""
import streamlit as st
from stock_history import hint, HELP
st.caption(hint(['量','分數']))
st.checkbox('訊號變化提醒', help=HELP)
""").run(timeout=15)
    assert not app.exception and app.caption[0].value == '量弱、低分'
    assert '補齊中' in app.checkbox[0].help


def test_visible_rows_block_old_permission_and_recover():
    ns = load_app_symbols('refresh_daytrade_metrics_for_codes')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.tz_localize(tz).to_pydatetime()

    frame = sample()
    frame.attrs['stock_health'] = '補齊中'
    quote = SimpleNamespace(updated_at=NOW, close=100)
    ns.update(datetime=Clock, ANALYSIS_MAX_WORKERS=1, fetch_stock_snapshot_map=lambda *a, **k:{'2330':quote},
              get_strategy_intraday_history=lambda *a,**k: frame, get_shioaji_stock_contract=lambda *a: None,
              refresh_stock_quotes_for_codes=lambda rows,*a,**k:(rows,1),
              calculate_daytrade_metrics=lambda *a,**k: {'_daytrade_close':100, '_daytrade_vwap':99,
                  '_daytrade_data_time':str(NOW), '_daytrade_volume_ratio':.7, '_daytrade_recent_volume_ratio':1.2},
              get_tick_size=lambda x:.1, vwap_guard=lambda *a:{'ready':True,'reason':''},
              _safe_number=lambda x:x, snapshot_change_rate=lambda *a:None, _stream_datetime=lambda x:x)
    rows = pd.DataFrame([{'代號':s, '_daytrade_guard_ready':True,
                          '_daytrade_confirmation':'多頭', '_daytrade_volume_ratio':2} for s in ('2330','2317')])
    def refresh(rows):
        return ns['refresh_daytrade_metrics_for_codes'](rows,True,object(),['2330'])
    blocked, n, _ = refresh(rows)
    assert n == 0 and not blocked.at[0,'_daytrade_guard_ready']
    assert blocked.at[0,'_daytrade_diagnostic'] == '分 K 補抓中'
    assert not blocked.at[0,'_daytrade_confirmation'] and blocked.at[1,'_daytrade_guard_ready']
    frame.attrs['stock_health'] = ''
    recovered, n, _ = refresh(blocked)
    assert n == 1 and recovered.at[0,'_daytrade_guard_ready']
    assert recovered.at[0,'_daytrade_health'] == '' and recovered.at[0,'_daytrade_volume_ratio'] == .7
    assert recovered.at[0,'_daytrade_diagnostic'] == ''


def test_intraday_trial_diagnostic_does_not_touch_trade_or_close_evidence():
    ns = load_app_symbols('_stream_payload', '_stream_number', '_stream_datetime',
                          '_stream_contract_codes', 'stock_stream_diagnostic', 'mark_shioaji_transport_down')
    api, contract = object(), SimpleNamespace(code='6614')
    state = {'lock': threading.RLock(), 'quotes': {}, 'aliases': {}, 'model_tick_buffers': {'6614': []}}
    ns['_stream_state'] = lambda api: state

    def push(ts, trial=False, odd=False, volume=1, price=100):
        ns['_stream_payload'](api, SimpleNamespace(code='6614', datetime=datetime.fromisoformat(ts),
                              close=price, volume=volume, simtrade=trial, intraday_odd=odd), 'STK')

    def diagnose(ts):
        quote = SimpleNamespace(**state['quotes']['6614']) if state['quotes'] else None
        return ns['stock_stream_diagnostic'](api, contract, quote, datetime.fromisoformat(ts))

    push('2026-12-18T08:59:58', trial=True)
    assert state['stock_trial_quotes']['6614']['price'] == 100 and not state['quotes']
    push('2026-12-18T09:05:00')
    push('2026-12-18T09:05:32', trial=True, price=110)
    assert diagnose('2026-12-18T09:05:33') == '盤中試撮（緩撮待確認）'
    assert diagnose('2026-12-18T09:06:03') == '成交報價過期'
    assert state['quotes']['6614']['close'] == 100
    assert len(state['model_tick_buffers']['6614']) == 1 and 'stock_auction_closes' not in state
    push('2026-12-18T09:05:24')
    assert diagnose('2026-12-18T09:05:34') == '盤中試撮（緩撮待確認）'
    push('2026-12-18T09:05:40', odd=True)
    assert diagnose('2026-12-18T09:05:41') == '盤中試撮（緩撮待確認）'
    push('2026-12-18T09:05:45')
    assert not state['stock_intraday_trials']
    push('2026-12-18T09:05:33', trial=True)
    assert not state['stock_intraday_trials']
    push('2026-12-18T09:06:00', trial=True)
    ns['mark_shioaji_transport_down'](state)
    assert not state.get('stock_intraday_trials')
    assert diagnose('2026-12-18T09:06:02') == '行情連線異常'
    state['connection_down'] = False
    push('2026-12-18T13:25:00', trial=True)
    push('2026-12-18T13:30:00', trial=True)
    assert not state.get('stock_intraday_trials') and 'stock_auction_closes' not in state
    push('2026-12-18T13:33:00', price=102)
    assert state['stock_auction_closes']['6614']['price'] == 102


def test_intraday_history_explains_missing_bar_and_accumulated_volume():
    pool = Pool()
    missing = sample().drop(pd.Timestamp('2026-12-17 09:05'))
    entry = {'data': missing}
    def check(total):
        return history.update(entry, SimpleNamespace(updated_at=NOW, total_volume=total), NOW,
                              lambda day: day.weekday() >= 5, pool, None, lambda frame,*_: frame,
                              0, lambda _:None).attrs
    attrs = check(902)
    assert attrs['stock_health'] == '補齊中' and attrs['stock_diagnostic'] == '12/17 開盤分 K 缺漏'
    attrs = check(None)
    assert attrs['stock_diagnostic'] == '12/17 開盤分 K 缺漏、缺累積成交量'


def test_stream_only_refresh_surfaces_trial_without_passing_it_as_snapshot():
    ns = load_app_symbols('refresh_daytrade_metrics_for_codes', 'fresh_strategy_stream_quote',
                          'stock_stream_diagnostic', '_stream_datetime', '_stream_contract_codes')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.tz_localize(tz).to_pydatetime()

    api, contract = object(), SimpleNamespace(code='7765')
    quote = SimpleNamespace(code='7765', source='stream', updated_at=NOW-pd.Timedelta(seconds=31), close=100)
    state = {'lock':threading.RLock(), 'stock_intraday_trials':{'7765':(NOW-pd.Timedelta(seconds=1), 0)}}
    passed = []
    ns.update(datetime=Clock, ANALYSIS_MAX_WORKERS=1, sync_strategy_stream_scope=lambda *a:None,
              fetch_stock_snapshot_map=lambda *a,**k:{'7765':quote}, _stream_state=lambda _:state,
              get_strategy_intraday_history=lambda *a,**k:sample(), get_shioaji_stock_contract=lambda *a:contract,
              refresh_stock_quotes_for_codes=lambda rows,*a,**k:(rows, passed.append(k['snapshot_map']) or 0))
    rows = pd.DataFrame([{'代號':'7765', '_daytrade_guard_ready':True}])
    blocked, n, _ = ns['refresh_daytrade_metrics_for_codes'](rows, True, api, stream_only=True)
    assert n == 0 and not blocked.at[0,'_daytrade_guard_ready']
    assert blocked.at[0,'_daytrade_diagnostic'] == '盤中試撮（緩撮待確認）'
    assert passed == [{}]


@pytest.mark.parametrize('code,gaps', [
    ('6614', ('2026-12-16 09:04', '2026-12-17 09:07')),
    ('7765', ('2026-12-16 09:00',)),
])
def test_today_after_0915_survives_prior_opening_gap_but_cannot_open_trade(code, gaps):
    stamp = pd.Timestamp('2026-12-18 09:28:12')
    previous = history.prior_sessions(stamp.date(), lambda d:d.weekday() >= 5)
    raw = pd.concat([*(bars(d) for d in previous), bars(stamp.date(), 28)]).drop(pd.to_datetime(list(gaps)))
    pool = Pool()
    quote = SimpleNamespace(source='stream', code=code, close=102, high=102, low=99, open=100,
                            updated_at=stamp, avg_price=100.5, volume=2, total_volume=282)
    ns = load_app_symbols('refresh_daytrade_metrics_for_codes', 'calculate_daytrade_metrics',
                          '_stream_number', '_stream_datetime', '_safe_number', 'fresh_strategy_stream_quote',
                          'merge_stream_quote_into_intraday', '_is_opening_micro_window',
                          'display_trade_plan_levels', 'parse_trade_plan_numbers')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp.tz_localize(tz).to_pydatetime()

    ns['datetime'] = Clock
    def today_view(data):
        return history.update({'data':data}, quote, stamp, lambda d:d.weekday() >= 5,
                              pool, None, ns['merge_stream_quote_into_intraday'], 0, lambda _:None)
    checked = today_view(raw)
    assert checked.attrs['stock_health'] == ''
    assert checked.attrs['stock_history_diagnostic'].count('開盤分 K 缺漏') == len(gaps)
    assert checked.loc[str(stamp.date()), 'Volume'].sum() == 282

    ns.update(ANALYSIS_MAX_WORKERS=1, get_tick_size=lambda _:0.1,
              fetch_stock_snapshot_map=lambda *a,**k:{code:quote}, get_shioaji_stock_contract=lambda *a: None,
              sync_strategy_stream_scope=lambda *a:None, get_strategy_intraday_history=lambda *a,**k:checked,
              refresh_stock_quotes_for_codes=lambda rows,*a,**k:(rows,1),
              snapshot_change_rate=lambda *a:None, vwap_guard=lambda *a:{'ready':True,'reason':''})
    seed = pd.DataFrame([{'代號':code, '進出場預判':'觀望', '訊號狀態':'🟡 等待'}])
    refresh = lambda rows:ns['refresh_daytrade_metrics_for_codes'](rows, True, object(), stream_only=True)
    view, count, qcount = refresh(seed)
    assert (count, qcount) == (1, 1)
    assert view.at[0,'收盤價'] == 102 and view.at[0,'_daytrade_vwap'] == 100.5
    assert view.at[0,'_daytrade_phase'] == '開盤區間完成'
    assert not view.at[0,'_daytrade_guard_ready'] and pd.isna(view.at[0,'_daytrade_volume_ratio'])
    assert pd.isna(view.at[0,'_daytrade_recent_volume_ratio'])
    ns['display_trade_plan_levels'](view, '進出場預判', True)
    assert 'VWAP 100.5' in view.at[0,'進出場預判']
    assert view.at[0,'_提示狀態'] == '🟡 歷史量比觀察'
    assert ns['parse_trade_plan_numbers'](view.at[0,'進出場預判'])['entry'] is None

    # A complete historical patch restores ratios and the original guard.
    checked = today_view(pd.concat([*(bars(d) for d in previous), bars(stamp.date(), 28)]))
    view, _, _ = refresh(seed)
    assert view.at[0,'_daytrade_guard_ready'] and view.at[0,'_daytrade_history_diagnostic'] == ''
    checked = today_view(raw.drop(pd.Timestamp('2026-12-18 09:21')))
    view, count, _ = refresh(seed)
    assert count == 0 and view.at[0,'_daytrade_health'] == '補齊中' and not view.at[0,'_daytrade_guard_ready']
    assert '12/18' in view.at[0,'_daytrade_diagnostic']


def test_prewarm_without_quote_audits_historical_open_and_reuses_bounded_jobs():
    stamp = pd.Timestamp('2026-12-18 08:45:00')
    previous = history.prior_sessions(stamp.date(), lambda d:d.weekday() >= 5)
    clean = pd.concat([bars(day) for day in previous])
    entry = {'data': clean.drop(pd.Timestamp('2026-12-16 09:05'))}
    pool = Pool()
    def prewarm():
        entry['data'] = history.update(entry, None, stamp, lambda d:d.weekday() >= 5,
                         pool, None, lambda frame,*_:frame, 0, lambda _:None)
        return entry['data'].attrs['stock_prewarm']
    assert prewarm() == prewarm() == '12/16 開盤分 K 缺漏'
    assert len(pool.jobs) == 1 and pool.jobs[0][2] == (previous[0], previous[0])
    pool.jobs[0][0].set_result(clean)
    assert prewarm() == '開盤分 K 已核對'
    assert len(pool.jobs) == 1 and set(entry['data'].index.date) == set(previous)


def test_archival_ticks_fill_only_a_missing_minute_when_original_anchors_agree():
    day = pd.Timestamp('2026-12-16').date()
    start = pd.Timestamp('2026-12-16 09:00:00')
    index = pd.date_range(start, periods=4, freq='min')
    good = pd.DataFrame(dict(Open=[80., 81., 82., 83.], High=[81., 82., 83., 84.],
                             Low=[80., 81., 82., 83.], Close=[81., 82., 83., 84.], Volume=[10, 16, 12, 14]),
                        index=index)
    partial = good.drop(index[1])
    times = [t + pd.Timedelta(seconds=offset) for t in index[:3] for offset in (1, 2)]
    raw = SimpleNamespace(ts=[(t-pd.Timedelta(hours=8)).value for t in times],
                          close=[80, 81, 81, 82, 82, 83], volume=[4, 6, 7, 9, 5, 7])
    fixed = history.repair_from_opening_ticks(partial, day, raw)
    pd.testing.assert_frame_equal(fixed, good, check_freq=False, check_dtype=False)
    bad = SimpleNamespace(**vars(raw))
    bad.volume = [4, 6, 7, 9, 5, 8]
    assert history.repair_from_opening_ticks(partial, day, bad).equals(partial)
    assert history.repair_from_opening_ticks(partial, day, None).equals(partial)
    assert history.repair_from_opening_ticks(partial.drop(index[2]), day, raw).equals(partial.drop(index[2]))
    assert len(history.repair_from_opening_ticks(partial, day, raw)) == 4  # No synthetic bars beyond trades.


def test_main_forecast_is_today_only_short_and_keeps_reasons_in_details():
    names = load_app_symbols('stock_forecast_display')
    requests = []
    def reference(row, expected, direction, trial, config, api, *, confirmed_open=None):
        requests.append((row['代號'], expected, confirmed_open))
        if row['代號'] == 'no-data':
            return '—', '沒有可核實的前日資料', {'方向':'觀望'}
        return '進 531｜利 539｜損 523｜保啟 —', '觀察用，非進場訊號', {'方向':'多頭'}
    names.update(latest_completed_stock_trading_date=lambda _:pd.Timestamp('2026-12-17'),
                 is_market_closed_func=lambda _:False, _safe_number=lambda x:x,
                 stock_preopen_reference=reference)
    when = datetime(2026, 12, 18, 9, 44)
    rows = pd.DataFrame([
        {'代號':'6614', '進出場預判':'觸價｜進 87｜目 90｜停 85｜保 ≈89｜說明',
         '_預判階段':'plan', '_系統方向':'多頭', '_daytrade_data_time':'2026/12/18 09:44',
         '_預判僅追蹤':False, '_data_stale':False},
        {'代號':'7765', '進出場預判':'歷史量比待補（觀察）｜12/16 開盤分 K 缺漏',
         '_預判階段':'reference','_daytrade_data_time':'2026/12/18 09:44',
         '_daytrade_open_confirmed':True, '_daytrade_open':524},
        {'代號':'old', '進出場預判':'進 12｜目 15｜停 11', '_預判階段':'plan',
         '_daytrade_data_time':'2026/12/17 13:00', '_daytrade_open_confirmed':True, '_daytrade_open':12},
        {'代號':'no-data', '進出場預判':'缺資料｜未取得分 K', '_預判階段':'inactive'},
        *({'代號':tag, '進出場預判':f'空·已進場⚠｜進 87｜停 90｜{tag} {price}｜目 80',
           '_預判階段':'holding'} for tag, price in (('防', 88), ('本', 86.9), ('保', 85))),
        {'代號':'open', '進出場預判':'空·開盤參考｜進 87｜停 90｜目 80｜保啟84',
         '_預判階段':'reference'}
    ])
    names['stock_forecast_display'](rows, {}, None, '系統自動', when)
    assert rows['進出場預判'].tolist() == [
        '多｜進 87｜目 90｜停 85｜保 ≈89',
        '多估｜進 531｜目 539｜停 523', '多估｜進 531｜目 539｜停 523', '—',
        '空持⚠｜進 87｜目 80｜停 90｜防 88', '空持⚠｜進 87｜目 80｜停 90｜本 86.9',
        '空持⚠｜進 87｜目 80｜停 90｜保 85', '空估｜進 87｜目 80｜停 90｜保 ≈84',
    ]
    assert rows['_預判階段'].tolist()[4:7] == ['holding'] * 3
    assert '12/16 開盤分 K 缺漏' in rows.at[1,'_預判明細']
    assert rows.at[1,'_預判僅追蹤'] and rows.at[2,'_預判階段'] == 'reference'
    assert requests == [('7765','2026/12/17',524),('old','2026/12/17',None),('no-data','2026/12/17',None)]
