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
    # At the phase change, a pending seed may use this session's audited cache.
    key = next(iter(state['strategy_histories']))
    state['strategy_histories'][(*key[:3], 'opening')] = state['strategy_histories'].pop(key)
    assert get().attrs['stock_health'] == ''
    assert len(pool.jobs) == 3
    finish()
    assert get().attrs['stock_health'] == ''
    state['model_stream_epoch'] = 1
    assert get().empty and len(pool.jobs) == 4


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
        return data.attrs['stock_health']
    assert update(0) == '補齊中'
    assert pool.jobs[-1][2] == (DAYS[-1], DAYS[-1])
    pool.jobs[-1][0].set_exception(TimeoutError())
    assert update(1) == update(59) == '缺資料'
    assert len(errors) == 1
    assert update(60) == '補齊中'
    pool.jobs[-1][0].set_result(pd.DataFrame())
    assert update(120) == update(3600) == '缺資料' and len(pool.jobs) == 2
    live = bars(TODAY, 91)
    live.iloc[-1, 3] = 101
    merged = history.merge_repair(live, bars(TODAY), NOW.floor('min'))
    assert merged.equals(live)


def test_short_status_never_masks_position_or_claims_a_signal():
    ns = load_app_symbols('display_trade_plan_levels', 'parse_trade_plan_numbers')
    rows = pd.DataFrame({'進出場預判':['缺量','觀望','多·已進場','空·已出場'],
                         '_daytrade_health':['補齊中','缺資料','補齊中','缺資料'],
                         '訊號狀態':['🟡 等待']*4})
    ns['display_trade_plan_levels'](rows,'進出場預判',True)
    assert rows['進出場預判'].tolist() == ['補齊中','缺資料','多·已進場','空·已出場']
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
    assert '補齊中' in app.checkbox[0].help and '待新成交' in app.checkbox[0].help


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
    assert not blocked.at[0,'_daytrade_confirmation'] and blocked.at[1,'_daytrade_guard_ready']
    frame.attrs['stock_health'] = ''
    recovered, n, _ = refresh(blocked)
    assert n == 1 and recovered.at[0,'_daytrade_guard_ready']
    assert recovered.at[0,'_daytrade_health'] == '' and recovered.at[0,'_daytrade_volume_ratio'] == .7


def test_complete_cached_substitute_for_missing_comparison_minute():
    ns = load_app_symbols('calculate_daytrade_metrics','_is_opening_micro_window','_safe_number','_stream_datetime','get_tick_size')
    alt = bars(DAYS[0]-pd.Timedelta(days=1))
    old = bars(DAYS[-1])
    old.Volume = 99
    data = pd.concat([alt, bars(DAYS[0]), old.drop(old.index[1]), bars(TODAY, 91)])
    pool = Pool()
    quote = SimpleNamespace(updated_at=NOW, total_volume=910)
    live = history.update({'data':data},quote,NOW,lambda d:d.weekday()>=5,pool,None,
                          lambda frame,*a:frame,0,None)
    assert not pool.jobs and live.attrs['stock_health'] == ''
    metrics = ns['calculate_daytrade_metrics'](live, now_tw=NOW)
    assert metrics['_daytrade_recent_volume_ratio'] == metrics['_daytrade_volume_ratio'] == 1
    broken = data.drop(pd.Timestamp('2026-12-17 10:28'))
    blocked = history.update({'data':broken},quote,NOW,lambda d:d.weekday()>=5,pool,None,
                             lambda frame,*a:frame,0,None)
    assert blocked.attrs['stock_issue'] == '缺今日分K' and pool.jobs[-1][2] == (TODAY,TODAY)


def test_early_volume_excludes_unfinished_minute():
    ns = load_app_symbols('calculate_daytrade_metrics','_is_opening_micro_window','_safe_number','_stream_datetime','get_tick_size')
    time = NOW.replace(hour=9,minute=11)
    data = sample().loc[:time].copy()
    data.loc[time.floor('min'),'Volume'] = 1000
    quote = SimpleNamespace(updated_at=time, total_volume=1110, close=100, high=101, low=99, open=100, avg_price=100)
    result = ns['calculate_daytrade_metrics'](data,quote,time)
    assert result['_daytrade_phase'] == '開盤形成中'
    assert result['_daytrade_recent_volume_ratio'] == 1
    quote.open = quote.high = quote.low = 0
    data.attrs['stock_health'] = ''
    restored = ns['calculate_daytrade_metrics'](data,quote,time)
    assert restored['_daytrade_open'] == 100 and restored['_daytrade_early_high'] == 101
    data.attrs['stock_health'] = '缺資料'
    assert ns['calculate_daytrade_metrics'](data,quote,time) is None


def test_buffer_repair_requires_continuity_and_volume():
    data = sample().drop(pd.Timestamp('2026-12-17 10:29'))
    ticks = [dict(來源時間=f'2026-12-17T{clock}+08:00', 序號=i, 串流識別='a', 有效=True,
                  股票成交量=vol, 價格=price)
             for i,(clock,vol,price) in enumerate([('10:29:01',(4,894),100),
                                                   ('10:29:45',(6,900),102),
                                                   ('10:30:12',(2,902),101)])]
    fixed = history.recover_minutes(data,NOW,902,ticks)
    assert fixed.iloc[-2].tolist() == [100,102,100,102,10]
    assert fixed.iloc[-1].Volume == 2
    for invalid in [ticks[1:],ticks[::2],ticks[::-1],ticks[:1]+[dict(ticks[1],串流識別='b')]+ticks[2:]]:
        assert history.recover_minutes(data,NOW,902,invalid) is data
    assert history.recover_minutes(data,NOW,905,ticks) is data


def test_minute_accumulator_recovers_with_quiet_minute_and_past_buffer_limit():
    store = {}
    base = pd.Timestamp('2026-12-17 09:00:00')
    total = 0
    # Feed >4096 trades (> model_tick_buffers maxlen), skipping 10:28 (quiet minute).
    for minute_idx in range(90):
        if minute_idx == 88:  # 10:28 quiet minute
            continue
        for sec in range(48):
            ts = base + pd.Timedelta(minutes=minute_idx, seconds=sec)
            total += 1
            history.record_minute_trade(store, '2330', ts, 100 + (sec % 3), 1, total, stream_id='s1')
    # Add final print at 10:30:12
    final_ts = NOW
    total += 2
    history.record_minute_trade(store, '2330', final_ts, 101, 2, total, stream_id='s1')
    acc = history.snapshot_minute_accumulator(store['2330'])
    assert acc['contiguous_from_open'] and not acc['has_gap']
    # Build data missing 10:27 (traded) and 10:28 (quiet) and 10:29 (traded)
    day_bars = pd.DataFrame.from_dict(acc['bars'], orient='index', columns=history.FIELDS).sort_index()
    incomplete = pd.concat([bars(d) for d in DAYS] + [day_bars.loc[day_bars.index < NOW.floor('min')].drop(pd.Timestamp('2026-12-17 10:27'))])
    incomplete = incomplete.drop(pd.Timestamp('2026-12-17 10:29'), errors='ignore')
    patched, quiet = history.recover_from_minutes(incomplete, final_ts, total, acc)
    assert pd.Timestamp('2026-12-17 10:27') in patched.index
    assert pd.Timestamp('2026-12-17 10:28') not in patched.index  # Never invent zero-volume bars
    assert pd.Timestamp('2026-12-17 10:28') in quiet
    # Gap inside accumulator prevents recovery for that minute
    store_gap = {}
    history.record_minute_trade(store_gap, '2330', pd.Timestamp('2026-12-17 10:27:00'), 100, 10, 880, stream_id='s1')
    history.record_minute_trade(store_gap, '2330', pd.Timestamp('2026-12-17 10:29:00'), 101, 10, 900, stream_id='s1')
    gap_acc = history.snapshot_minute_accumulator(store_gap['2330'])
    assert gap_acc['has_gap'] and pd.Timestamp('2026-12-17 10:28') in gap_acc['gap_minutes']


def test_quiet_today_exact_conservation_and_authoritative_repair():
    # Case 1: completed bars sum == quote.total_volume -> mathematically proven quiet minute.
    pool = Pool()
    data = sample().drop(pd.Timestamp('2026-12-17 10:28'))
    entry = {'data': data}
    quote = SimpleNamespace(updated_at=NOW, total_volume=890)
    res = history.update(entry, quote, NOW, lambda d: d.weekday() >= 5, pool, None,
                         lambda df, *a: df, 0, lambda _: None)
    assert not pool.jobs and res.attrs['stock_health'] == '' and res.attrs.get('quiet_today') is True
    # Case 2: real missing volume triggers repair; authoritative repair confirming same absent heals it.
    quote_live = SimpleNamespace(updated_at=NOW, total_volume=895)
    def overlay(df, q, interval):
        out = df.copy()
        bucket = NOW.floor('min')
        base = float(out.loc[str(TODAY), 'Volume'].sum())
        out.loc[bucket] = [100, 101, 99, 100, max(0, q.total_volume - base)]
        return out
    entry2 = {'data': data.copy()}
    res2 = history.update(entry2, quote_live, NOW, lambda d: d.weekday() >= 5, pool, None,
                          overlay, 0, lambda _: None)
    assert res2.attrs['stock_health'] == '補齊中' and res2.attrs['stock_issue'] == '缺今日分K'
    pool.jobs[-1][0].set_result(data.loc[str(TODAY):].copy())
    res3 = history.update(entry2, quote_live, NOW, lambda d: d.weekday() >= 5, pool, None,
                          overlay, 1, lambda _: None)
    assert res3.attrs['stock_health'] == '' and res3.attrs.get('quiet_today') is True


def test_quiet_comparison_day_confirmed_after_nonempty_repair():
    pool = Pool()
    current = sample().drop(pd.Timestamp('2026-12-16 10:26'))
    entry = {'data': current}
    quote = SimpleNamespace(updated_at=NOW, total_volume=900)
    res1 = history.update(entry, quote, NOW, lambda d: d.weekday() >= 5, pool, None,
                          lambda df, *a: df, 0, lambda _: None)
    assert res1.attrs['stock_health'] == '補齊中'
    # Broker confirms non-empty frame for 2026-12-16 with 10:26 still absent (quiet minute).
    pool.jobs[-1][0].set_result(current.loc[str(DAYS[-1])].copy())
    res2 = history.update(entry, quote, NOW, lambda d: d.weekday() >= 5, pool, None,
                          lambda df, *a: df, 1, lambda _: None)
    assert res2.attrs['stock_health'] == '' and res2.attrs['comparison_sessions'] == DAYS


def test_cumulative_mismatch_self_heals_stale_overlay_bar():
    pool = Pool()
    # Completed bars 09:00..10:29 sum to 900, stale live bar at 10:30 has 15 (total 915 > quote 905).
    data = pd.concat([bars(d) for d in DAYS] + [bars(TODAY, 91)])
    data.loc[pd.Timestamp('2026-12-17 10:30'), 'Volume'] = 15
    data.attrs['_stream_cumulative_volume'] = {'session': str(TODAY) + 'T00:00:00', 'volume': 915}
    entry = {'data': data}
    quote = SimpleNamespace(updated_at=NOW, total_volume=905)
    def overlay(df, q, interval):
        out = df.copy()
        bucket = NOW.floor('min')
        base = float(out.loc[str(TODAY), 'Volume'].sum())
        out.loc[bucket] = [100, 101, 99, 100, max(0, q.total_volume - base)]
        return out
    res = history.update(entry, quote, NOW, lambda d: d.weekday() >= 5, pool, None,
                         overlay, 0, lambda _: None)
    assert res.attrs['stock_health'] == ''
    assert res.loc[str(TODAY), 'Volume'].sum() == 905
    assert not pool.jobs


def test_p1_lookback_and_opening_carry_and_separate_pools_and_early_backoff():
    # Trading-day lookback spans weekend properly (Monday needs >= 6 calendar days for 4 trading days).
    monday = pd.Timestamp('2026-12-21').date()
    span = history.stock_lookback_days(monday, lambda d: d.weekday() >= 5, trading_days=4)
    assert span >= 6

    ns = load_app_symbols('get_strategy_intraday_history', '_stream_number', '_stream_datetime',
                          'merge_stream_quote_into_intraday', 'fresh_strategy_stream_quote')
    class Clock(datetime):
        current = pd.Timestamp('2026-12-17 09:00:30')
        @classmethod
        def now(cls, tz=None):
            return cls.current.tz_localize(tz).to_pydatetime()

    stock_pool, fut_pool = Pool(), Pool()
    state = {'lock': threading.RLock(), 'strategy_history_pool': stock_pool,
             'strategy_futures_history_pool': fut_pool}
    clock = [0.0]
    ns.update(datetime=Clock, time=SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda _: None),
              _stream_state=lambda api: state, _stream_quote_for_contract=lambda *a: None,
              API_REQUEST_GAP_SECONDS=0, ANALYSIS_MAX_WORKERS=2,
              is_market_closed_func=lambda d: d.weekday() >= 5,
              report_shioaji_stream_failure=lambda *a: None, _remember_stream_error=lambda *a: None)
    calls = []
    class Raw(dict):
        __getattr__ = dict.__getitem__
    def kbars(contract, start, end):
        calls.append((contract.code, start, end))
        if contract.code == 'EMPTY':
            return Raw(ts=[], Open=[], High=[], Low=[], Close=[], Volume=[])
        frame = sample().loc[start:end]
        return Raw(ts=frame.index + pd.Timedelta(minutes=1), **frame.to_dict('list'))
    api = SimpleNamespace(kbars=kbars)
    # Early 09:00 empty response retries after 15s (not 60s).
    c_empty = SimpleNamespace(code='EMPTY')
    assert ns['get_strategy_intraday_history'](api, c_empty).attrs['stock_health'] == '補齊中'
    stock_pool.jobs[-1][0].set_result(stock_pool.jobs[-1][1]())
    assert ns['get_strategy_intraday_history'](api, c_empty).attrs['stock_health'] == '缺資料'
    clock[0] = 14
    ns['get_strategy_intraday_history'](api, c_empty)
    assert len(stock_pool.jobs) == 1
    clock[0] = 16
    ns['get_strategy_intraday_history'](api, c_empty)
    assert len(stock_pool.jobs) == 2

    # Futures uses separate pool so stock pool isn't blocked.
    ns['get_strategy_intraday_history'](api, SimpleNamespace(code='TXFA7'), asset='futures')
    assert len(fut_pool.jobs) == 1 and len(stock_pool.jobs) == 2

    # Phase transition at 09:15 carries over prior days and requests TODAY only.
    Clock.current = pd.Timestamp('2026-12-17 09:16:00')
    c_ok = SimpleNamespace(code='2330')
    state['strategy_histories'][('2330', 'stock', TODAY, 'opening')] = {
        'future': Future(), 'data': sample(), 'mutex': threading.Lock(), 'epoch': 0
    }
    state['strategy_histories'][('2330', 'stock', TODAY, 'opening')]['future'].set_result(sample())
    ns['get_strategy_intraday_history'](api, c_ok)
    calls.clear()
    res = stock_pool.jobs[-1][1]()
    assert calls == [('2330', str(TODAY), str(TODAY))]
    assert set(res.index.date) == {*DAYS, TODAY}

    # snapshot_seed quote is ignored by get_strategy_intraday_history.
    seed_quote = SimpleNamespace(updated_at=NOW, total_volume=10, source='snapshot_seed')
    ns['_stream_quote_for_contract'] = lambda *a: seed_quote
    state['strategy_histories'][('2330', 'stock', TODAY, 'formed')]['data'] = res
    state['strategy_histories'][('2330', 'stock', TODAY, 'formed')]['future'].set_result(res)
    out = ns['get_strategy_intraday_history'](api, c_ok)
    assert 'stock_health' not in out.attrs  # Did not run audit against snapshot_seed

    # Clock skew tolerance: -1s accepted, -3s and +31s rejected.
    q_skew = lambda sec: SimpleNamespace(source='stream', updated_at=Clock.current - pd.Timedelta(seconds=sec))
    assert ns['fresh_strategy_stream_quote'](q_skew(-1), Clock.current.to_pydatetime())
    assert not ns['fresh_strategy_stream_quote'](q_skew(-3), Clock.current.to_pydatetime())
    assert not ns['fresh_strategy_stream_quote'](q_skew(31), Clock.current.to_pydatetime())


def test_quiet_stream_labeled_waiting_for_trade_and_still_blocks_entry():
    ns = load_app_symbols('refresh_daytrade_metrics_for_codes', 'fresh_strategy_stream_quote', '_stream_datetime')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.tz_localize(tz).to_pydatetime()
    old_stream = SimpleNamespace(updated_at=NOW - pd.Timedelta(seconds=45), close=100, source='stream')
    state = {'lock': threading.RLock()}
    ns.update(datetime=Clock, ANALYSIS_MAX_WORKERS=1, _stream_state=lambda api: state,
              fetch_stock_snapshot_map=lambda *a, **k: {'2330': old_stream},
              get_strategy_intraday_history=lambda *a, **k: pd.DataFrame(),
              get_shioaji_stock_contract=lambda *a: None, sync_strategy_stream_scope=lambda *a: None,
              refresh_stock_quotes_for_codes=lambda rows, *a, **k: (rows, 0))
    rows = pd.DataFrame([{'代號': '2330', '_daytrade_guard_ready': True}])
    refreshed, ready_count, _ = ns['refresh_daytrade_metrics_for_codes'](rows, True, object(), stream_only=True)
    assert ready_count == 0
    assert refreshed.at[0, '_daytrade_health'] == '待新成交'
    assert refreshed.at[0, '_daytrade_issue'] == '待新成交'
    assert not refreshed.at[0, '_daytrade_guard_ready']
    assert not history.ready(refreshed.iloc[0].to_dict())
    # When transport is down, report 缺資料 rather than 待新成交.
    state['connection_down'] = True
    down_rows, _, _ = ns['refresh_daytrade_metrics_for_codes'](rows, True, object(), stream_only=True)
    assert down_rows.at[0, '_daytrade_health'] == '缺資料'


def test_verified_quiet_minute_in_metrics_and_late_open_fallback():
    ns = load_app_symbols('calculate_daytrade_metrics', '_is_opening_micro_window', '_safe_number',
                          '_stream_datetime', 'get_tick_size')
    # Verified healthy frame with a quiet minute at 10:27 still computes recent_volume_ratio.
    data = sample().drop(pd.Timestamp('2026-12-17 10:27'))
    data.attrs['stock_health'] = ''
    res = ns['calculate_daytrade_metrics'](data, now_tw=NOW)
    assert res['_daytrade_recent_volume_ratio'] == pytest.approx(0.8)
    # Late-opening stock (first trade at 09:02) succeeds in 09:00-09:15 fallback when healthy and volume matches.
    early_time = NOW.replace(hour=9, minute=5)
    late_bars = pd.DataFrame(dict(Open=100, High=102, Low=99, Close=101, Volume=5),
                             index=pd.date_range(str(TODAY) + ' 09:02', periods=3, freq='min'))
    late_bars.attrs['stock_health'] = ''
    q = SimpleNamespace(updated_at=early_time, total_volume=15, close=101, open=0, high=0, low=0, avg_price=100)
    early_metrics = ns['calculate_daytrade_metrics'](late_bars, q, early_time)
    assert early_metrics is not None and early_metrics['_daytrade_open'] == 100
    assert early_metrics['_daytrade_or_high'] == 102 and early_metrics['_daytrade_or_low'] == 99
    assert early_metrics['_daytrade_early_high'] is None


def test_tz_aware_kbars_convert_without_type_error():
    ns = load_app_symbols('get_strategy_intraday_history', '_stream_number', '_stream_datetime',
                          'merge_stream_quote_into_intraday')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.tz_localize(tz).to_pydatetime()
    pool = Pool()
    state = {'lock': threading.RLock(), 'strategy_history_pool': pool}
    ns.update(datetime=Clock, time=SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _: None),
              _stream_state=lambda api: state, _stream_quote_for_contract=lambda *a: None,
              API_REQUEST_GAP_SECONDS=0, ANALYSIS_MAX_WORKERS=2,
              is_market_closed_func=lambda d: d.weekday() >= 5,
              report_shioaji_stream_failure=lambda *a: None, _remember_stream_error=lambda *a: None)
    class Raw(dict):
        __getattr__ = dict.__getitem__
    def kbars(contract, start, end):
        frame = bars(TODAY, 5)
        aware = (frame.index + pd.Timedelta(minutes=1)).tz_localize('Asia/Taipei').tz_convert('UTC')
        return Raw(ts=aware, **frame.to_dict('list'))
    api, contract = SimpleNamespace(kbars=kbars), SimpleNamespace(code='2330')
    assert ns['get_strategy_intraday_history'](api, contract).attrs['stock_health'] == '補齊中'
    result = pool.jobs[-1][1]()
    pool.jobs[-1][0].set_result(result)
    assert len(result) == 5 and result.index.tz is None
    assert result.index[0] == pd.Timestamp(f'{TODAY} 09:00')
    assert result.index[-1] == pd.Timestamp(f'{TODAY} 09:04')


def test_mid_session_accumulator_gap_and_strict_newer_conservation():
    store = {}
    # Mid-session start (vol=5 != total=100) must mark starting bucket 10:27 as partial gap.
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:27:45'), 100, 5, 100, stream_id='s1')
    assert pd.Timestamp(f'{TODAY} 10:27') in store['2330']['gap_minutes']
    # Contiguous subsequent minute 10:28 is NOT in gap_minutes.
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:28:10'), 101, 10, 110, stream_id='s1')
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:29:05'), 102, 5, 115, stream_id='s1')
    acc = history.snapshot_minute_accumulator(store['2330'])
    assert pd.Timestamp(f'{TODAY} 10:28') not in acc['gap_minutes']
    # Build data up to 10:26 summing to 95, missing 10:27 (partial), 10:28, and 10:29.
    data = sample().loc[:pd.Timestamp(f'{TODAY} 10:26')].copy()
    data.iloc[-1, data.columns.get_loc('Volume')] = 95 - float(data.loc[str(TODAY), 'Volume'].iloc[:-1].sum())
    # Newer tick arrived after quote (last_time=10:29:05 > source=10:28:10); must reject because 10:27 is gapped.
    patched, quiet = history.recover_from_minutes(data, pd.Timestamp(f'{TODAY} 10:28:10'), 110, acc)
    assert patched is data and not quiet
    # Now supply full 10:27 (vol=5 so sum=100) and newer tick at 10:30:20 -> Case B conservation passes for 10:28+10:29!
    data_with_27 = pd.concat([data, pd.DataFrame([dict(Open=100, High=100, Low=100, Close=100, Volume=5)],
                                                 index=[pd.Timestamp(f'{TODAY} 10:27')])])
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:30:20'), 103, 7, 122, stream_id='s1')
    acc_newer = history.snapshot_minute_accumulator(store['2330'])
    source_at_30 = pd.Timestamp(f'{TODAY} 10:30:05')
    patched_ok, quiet_ok = history.recover_from_minutes(data_with_27, source_at_30, 115, acc_newer)
    assert pd.Timestamp(f'{TODAY} 10:28') in patched_ok.index
    assert pd.Timestamp(f'{TODAY} 10:29') in patched_ok.index
    assert not quiet_ok
    # Quiet proof Case B passes when completed sum + tail_vol == acc.last_total, and rejects if mismatch.
    bad_acc = dict(acc_newer, last_total=130)
    assert not history._quiet_proof_for_today(data_with_27, pd.Timestamp(f'{TODAY} 10:30'), 115, bad_acc, frozenset())


def test_snapshot_seed_preserves_same_day_stream_quote_and_cold_start():
    ns = load_app_symbols('_stream_store_snapshot', '_stream_quote_for_contract', '_stream_contract_codes',
                          '_stream_number', '_stream_datetime', 'get_stream_quotes')
    now_local = NOW.to_pydatetime()
    stream_time = now_local - pd.Timedelta(seconds=45)
    state = {
        'lock': threading.RLock(),
        'quotes': {'2330': {'code': '2330', 'source': 'stream', 'close': 101.0, 'total_volume': 500.0, 'updated_at': stream_time}},
        'aliases': {}, 'subscriptions': {}, 'snapshot_retry_after': {},
    }
    ns.update(SimpleNamespace=SimpleNamespace, _stream_state=lambda api: state,
              ensure_market_stream_subscription=lambda *a: True,
              _is_contract_stream_session=lambda *a: True,
              datetime=SimpleNamespace(now=lambda tz=None: NOW.tz_localize(tz).to_pydatetime()))
    contract = SimpleNamespace(code='2330')
    # Same total volume snapshot must NOT overwrite stream timestamp or source.
    snap_same = SimpleNamespace(code='2330', close=101.0, total_volume=500.0)
    out = ns['get_stream_quotes'](SimpleNamespace(snapshots=lambda cs: [snap_same]), [contract], snapshot_fallback=True)[0]
    assert out.source == 'stream' and out.updated_at == stream_time
    assert state['quotes']['2330']['source'] == 'stream'
    assert state['snapshot_seeds']['2330']['source'] == 'snapshot_seed'
    # Higher volume snapshot returns seed for manual read WITHOUT clobbering state['quotes'].
    state['snapshot_retry_after'].clear()
    snap_higher = SimpleNamespace(code='2330', close=102.0, total_volume=520.0)
    out_hi = ns['get_stream_quotes'](SimpleNamespace(snapshots=lambda cs: [snap_higher]), [contract], snapshot_fallback=True)[0]
    assert out_hi.source == 'snapshot_seed' and out_hi.total_volume == 520.0
    assert state['quotes']['2330']['source'] == 'stream' and state['quotes']['2330']['updated_at'] == stream_time
    # Cold start (empty quotes) stores snapshot_seed normally.
    state['snapshot_retry_after'].clear()
    state['quotes'].clear()
    out_cold = ns['get_stream_quotes'](SimpleNamespace(snapshots=lambda cs: [snap_same]), [contract], snapshot_fallback=True)[0]
    assert out_cold.source == 'snapshot_seed' and state['quotes']['2330']['source'] == 'snapshot_seed'
    # Post-disconnect allows snapshot_seed overwrite.
    state['quotes']['2330'] = {'code': '2330', 'source': 'stream', 'close': 101.0, 'total_volume': 500.0, 'updated_at': stream_time}
    state['connection_down'] = True
    ns['_stream_store_snapshot'](object(), contract, snap_same)
    assert state['quotes']['2330']['source'] == 'snapshot_seed'


def test_tail_second_trades_finalized_on_minute_rollover():
    data = sample()  # 09:00..10:29, Volume=10 each (sum=900)
    store = {}
    # Accumulator recorded exact 10:29 including a tail trade at 10:29:59 (total volume 14 instead of 10).
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:28:50'), 100, 10, 890, stream_id='s1')
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:29:10'), 100, 10, 900, stream_id='s1')
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:29:59'), 103, 4, 904, stream_id='s1')
    history.record_minute_trade(store, '2330', pd.Timestamp(f'{TODAY} 10:30:01'), 102, 2, 906, stream_id='s1')
    acc = history.snapshot_minute_accumulator(store['2330'])
    data.attrs['_stream_cumulative_volume'] = {'session': f'{TODAY}T00:00:00', 'volume': 900}
    pool = Pool()
    entry = {'data': data}
    quote = SimpleNamespace(updated_at=pd.Timestamp(f'{TODAY} 10:30:01'), total_volume=906)
    def overlay(df, q, interval):
        out = df.copy()
        base = float(out.loc[str(TODAY), 'Volume'].sum())
        out.loc[pd.Timestamp(f'{TODAY} 10:30')] = [102, 102, 102, 102, max(0, q.total_volume - base)]
        return out
    res = history.update(entry, quote, pd.Timestamp(f'{TODAY} 10:30:02'), lambda d: d.weekday() >= 5,
                         pool, None, overlay, 0, lambda _: None, minute_snapshot=lambda: acc)
    assert res.attrs['stock_health'] == ''
    assert res.loc[pd.Timestamp(f'{TODAY} 10:29'), 'High'] == 103
    assert res.loc[pd.Timestamp(f'{TODAY} 10:29'), 'Close'] == 103
    assert res.loc[pd.Timestamp(f'{TODAY} 10:29'), 'Volume'] == 14
    assert res.loc[pd.Timestamp(f'{TODAY} 10:30'), 'Volume'] == 2


def test_consistent_negative_two_second_clock_skew():
    import monitoring
    from collections import deque
    from stock_limit_view import limit_state

    # 1) calculate_daytrade_metrics: compare_local & early fallback
    ns_m = load_app_symbols('calculate_daytrade_metrics', '_is_opening_micro_window', '_safe_number',
                            '_stream_datetime', 'get_tick_size')
    base_data = sample()
    base_data.attrs['stock_health'] = ''
    # Minute timestamp is 1s ahead of local clock -> accepted; 3.5s ahead -> rejected.
    now_1s = pd.Timestamp(f'{TODAY} 10:29:59.0')
    q_ahead = SimpleNamespace(updated_at=pd.Timestamp(f'{TODAY} 10:30:00.0'), close=100, open=100,
                              high=101, low=99, avg_price=100, total_volume=900, source='stream')
    m_ahead = ns_m['calculate_daytrade_metrics'](base_data, q_ahead, now_1s)
    assert m_ahead['_daytrade_recent_volume_ratio'] == pytest.approx(1.0)
    now_3s = pd.Timestamp(f'{TODAY} 10:29:56.5')
    assert ns_m['calculate_daytrade_metrics'](base_data, q_ahead, now_3s)['_daytrade_recent_volume_ratio'] is None

    # 2) held_model_quotes
    now_tz = pd.Timestamp(f'{TODAY} 10:30:00', tz='Asia/Taipei').to_pydatetime()
    def check_held(offset_sec):
        ns_h = load_app_symbols('held_model_quotes')
        ts = (pd.Timestamp(now_tz) - pd.Timedelta(seconds=offset_sec)).isoformat()
        state = {'lock': threading.RLock(), 'aliases': {},
                 'model_tick_buffers': {'2330': deque([{'來源時間': ts, '串流識別': 's1', '序號': 1, '價格': 100.0}])}}
        ns_h.update(model_market_open=lambda *a: True)
        pos = {'t1': {'商品鍵': '2330', '市場': '股票', '方向': '多頭'}}
        return ns_h['held_model_quotes'](pos, state, None, True, str(TODAY), now_tz, {})
    assert check_held(-1) and not check_held(-3)

    # 3) monitoring.snapshot
    def check_mon(offset_sec):
        ts = (pd.Timestamp(now_tz) - pd.Timedelta(seconds=offset_sec)).isoformat()
        state = {'lock': threading.RLock(), 'subscriptions': {'TMF': {'contract': 'TMF', 'status': 'active'}},
                 'strategy_stream_scopes': {'index_1': {'TMF'}}, 'model_tick_buffers': {'TMF': [{'來源時間': ts}]}}
        return monitoring.snapshot(state, None, None, lambda *a: True, now_tz)[0]
    assert '正常' in check_mon(-1)
    assert '30秒' in check_mon(-3)

    # 4) stock_limit_view.limit_state
    local_now = pd.Timestamp(f'{TODAY} 10:30:00').to_pydatetime()
    book_1s_ahead = {'time': local_now + pd.Timedelta(seconds=1), 'bid_price': [0]*5, 'bid_volume': [10,0,0,0,0],
                     'ask_price': [0]*5, 'ask_volume': [0]*5}
    last_1s_ahead = {'source': 'stream', 'updated_at': local_now + pd.Timedelta(seconds=1), 'volume': 1, 'close': 110}
    assert limit_state(local_now, last_1s_ahead, book_1s_ahead, None, 110, 90)[0] == '漲停市價鎖單'
    book_3s_ahead = {**book_1s_ahead, 'time': local_now + pd.Timedelta(seconds=3)}
    assert limit_state(local_now, last_1s_ahead, book_3s_ahead, None, 110, 90) is None

    # 5) render_stock_auction_prices (intraday trial 1s ahead accepted, 3s ahead rejected)
    ns_r = load_app_symbols('render_stock_auction_prices', 'stock_close_display_rows', 'calculate_limits',
                            'fmt_price', '_safe_number', 'apply_opening_reference',
                            'move_tick', 'round_to_tick', 'get_tick_size', 'get_taiwan_tick_size')
    r_state = {'lock': threading.RLock(), 'quotes': {}, 'aliases': {},
               'stock_intraday_trials': {'2330': {'time': local_now + pd.Timedelta(seconds=1), 'price': 102.0}}}
    ns_r.update(datetime=SimpleNamespace(now=lambda tz=None: pd.Timestamp(local_now, tz=tz)),
                _stream_state=lambda _: r_state,
                st=SimpleNamespace(session_state={'sj_api': object(), 'stock_auto_timer_seconds': 2}),
                is_market_closed_func=lambda d: False, stock_close_display_day=lambda t: None,
                apply_opening_reference=lambda *a, **k: None,
                stock_gap_reference=lambda *a: None)
    df_row = pd.DataFrame([{'代號': '2330', '收盤價': '100', '進出場預判': '等待', '訊號狀態': '⚪ 等待',
                            '資料狀態': '資料不足', '_daytrade_health': '缺資料'}])
    assert '試撮 102' in ns_r['render_stock_auction_prices'](df_row, 'stock', '當沖').iloc[0]['資料狀態']
    r_state['stock_intraday_trials']['2330']['time'] = local_now + pd.Timedelta(seconds=3)
    assert '試撮 102' not in ns_r['render_stock_auction_prices'](df_row, 'stock', '當沖').iloc[0]['資料狀態']

    # 6) operation_model_samples & model_tracking_samples
    ns_om = load_app_symbols('operation_model_samples', 'parse_strategy_data_time', 'model_market_open',
                             'get_futures_trading_date', 'is_market_closed_func', 'get_holidays')
    om_state = {'lock': threading.RLock(), 'aliases': {}, 'strategy_stream_scopes': {'index_1': {'TMFJ6'}},
                'subscriptions': {'TMFJ6': {}}, 'model_tick_buffers': {}}
    ns_om.update(_stream_state=lambda _: om_state, model_market_open=lambda *a: True,
                 get_futures_trading_date=lambda d: pd.Timestamp(d.date()))
    for off, expect_valid in ((-1, True), (-3, False)):
        ts = (pd.Timestamp(now_tz) - pd.Timedelta(seconds=off)).isoformat()
        om_state['model_tick_buffers']['TMFJ6'] = deque([{'來源時間': ts, '價格': 20000., '序號': 1, '串流識別': 's1', '有效': True}])
        spec = {'商品鍵': 'TMF', '觸發商品': 'TMFJ6', '選擇權腿': [], '進場許可': False, '方向': '偏多',
                '策略': '當沖', '策略版本': 'v1', '計畫來源': '指數操作計畫', '計畫類型': '短波',
                '成本設定': {}, '指標快照': {}, '條件快照': {}, '觀察時間': ts, '新訊號': False}
        _, q_map = ns_om['operation_model_samples']([spec], object(), 5, now_value=now_tz, after={})
        assert next(iter(q_map.values()))['有效'] is expect_valid

    ns_mt = load_app_symbols('model_tracking_samples', 'parse_strategy_data_time', 'model_market_open',
                             '_safe_number', 'parse_trade_plan_numbers', 'get_tick_size', 'get_taiwan_tick_size')
    mt_state = {'lock': threading.RLock(), 'aliases': {}, 'model_tick_buffers': {}}
    ns_mt.update(_stream_state=lambda _: mt_state, model_market_open=lambda *a: True,
                 determine_stock_direction=lambda *a: {'direction': '多頭'},
                 DEFAULT_COSTS={}, MODEL_VERSION='v1',
                 datetime=SimpleNamespace(now=lambda tz=None: now_tz))
    for off, expect_valid in ((-1, True), (-3, False)):
        ts = (pd.Timestamp(now_tz) - pd.Timedelta(seconds=off)).isoformat()
        mt_state['model_tick_buffers']['2330'] = deque([{'來源時間': ts, '價格': 100., '序號': 1, '串流識別': 's1', '有效': True}])
        r_df = pd.DataFrame([{'代號': '2330', '收盤價': 100., '_quote_time': ts, '_data_stale': False,
                              '_系統方向': '多頭', '進出場預判': '等待', '訊號狀態': '等待', '_預判僅追蹤': True}])
        _, mt_q = ns_mt['model_tracking_samples'](r_df, True, '當沖', '自動', {'rules_version': 'v1'}, 5, api=object())
        assert mt_q['股票|2330']['有效'] is expect_valid


def test_comparison_day_zero_recent_volume_flagged_and_substituted():
    minute = NOW.floor('min')
    alt = bars(DAYS[0] - pd.Timedelta(days=1))
    zero_recent = bars(DAYS[-1]).copy()
    zero_recent.loc[pd.date_range(f'{DAYS[-1]} 10:25', periods=5, freq='min'), 'Volume'] = 0
    data = pd.concat([alt, bars(DAYS[0]), zero_recent, bars(TODAY, 90)])
    # Directly caught by audit() as '比較量'.
    assert history.audit(data, minute, DAYS, 900) == {DAYS[-1]: '比較量'}
    # comparison_sessions skips the zero-5m day and picks the earlier healthy cached day.
    selected = history.comparison_sessions(data, minute, DAYS, {DAYS[-1]: '比較量'}, lambda d: d.weekday() >= 5)
    assert DAYS[-1] not in selected and len(selected) == 2
    # refresh_daytrade_metrics_for_codes labels missing ratio as '缺比較量'.
    ns = load_app_symbols('refresh_daytrade_metrics_for_codes', 'fresh_strategy_stream_quote', '_stream_datetime')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.tz_localize(tz).to_pydatetime()
    frame = sample()
    frame.attrs['stock_health'] = ''
    quote = SimpleNamespace(updated_at=NOW, close=100, source='stream')
    ns.update(datetime=Clock, ANALYSIS_MAX_WORKERS=1, _stream_state=lambda api: {'lock': threading.RLock()},
              fetch_stock_snapshot_map=lambda *a, **k: {'2330': quote},
              get_strategy_intraday_history=lambda *a, **k: frame, get_shioaji_stock_contract=lambda *a: None,
              refresh_stock_quotes_for_codes=lambda rows, *a, **k: (rows, 1),
              calculate_daytrade_metrics=lambda *a, **k: {'_daytrade_close': 100, '_daytrade_vwap': 99,
                  '_daytrade_data_time': str(NOW), '_daytrade_volume_ratio': 1.0, '_daytrade_recent_volume_ratio': None},
              get_tick_size=lambda x: .1, vwap_guard=lambda *a: {'ready': True, 'reason': ''},
              _safe_number=lambda x: x, snapshot_change_rate=lambda *a: None, _stream_datetime=lambda x: x)
    rows = pd.DataFrame([{'代號': '2330'}])
    out, count, _ = ns['refresh_daytrade_metrics_for_codes'](rows, True, object())
    assert count == 0 and out.at[0, '_daytrade_health'] == '缺資料' and out.at[0, '_daytrade_issue'] == '缺比較量'


def test_opening_carry_skips_broken_prior_and_copies_quiet_days():
    ns = load_app_symbols('get_strategy_intraday_history', '_stream_number', '_stream_datetime',
                          'merge_stream_quote_into_intraday')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return pd.Timestamp(f'{TODAY} 09:16:00').tz_localize(tz).to_pydatetime()
    pool = Pool()
    state = {'lock': threading.RLock(), 'strategy_history_pool': pool, 'strategy_histories': {}}
    ns.update(datetime=Clock, time=SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _: None),
              _stream_state=lambda api: state, _stream_quote_for_contract=lambda *a: None,
              API_REQUEST_GAP_SECONDS=0, ANALYSIS_MAX_WORKERS=2,
              is_market_closed_func=lambda d: d.weekday() >= 5,
              report_shioaji_stream_failure=lambda *a: None, _remember_stream_error=lambda *a: None)
    calls = []
    class Raw(dict):
        __getattr__ = dict.__getitem__
    def kbars(contract, start, end):
        calls.append((contract.code, start, end))
        frame = sample().loc[start:end]
        return Raw(ts=frame.index + pd.Timedelta(minutes=1), **frame.to_dict('list'))
    api = SimpleNamespace(kbars=kbars)
    # 1) Healthy opening with confirmed_quiet_days carries over prior days + quiet days.
    quiet_set = frozenset({DAYS[-1]})
    f_ok = Future()
    f_ok.set_result(sample())
    state['strategy_histories'][('2330', 'stock', TODAY, 'opening')] = {
        'future': f_ok, 'data': sample(), 'mutex': threading.Lock(), 'epoch': 0,
        'issues': {}, 'confirmed_quiet_days': quiet_set,
    }
    ns['get_strategy_intraday_history'](api, SimpleNamespace(code='2330'))
    pool.jobs[-1][1]()
    assert calls == [('2330', str(TODAY), str(TODAY))]
    assert state['strategy_histories'][('2330', 'stock', TODAY, 'formed')]['confirmed_quiet_days'] == quiet_set
    # 2) Opening with unresolved prior-day issue does NOT carry over; performs full fetch.
    calls.clear()
    f_bad = Future()
    f_bad.set_result(sample())
    state['strategy_histories'][('2317', 'stock', TODAY, 'opening')] = {
        'future': f_bad, 'data': sample(), 'mutex': threading.Lock(), 'epoch': 0,
        'issues': {DAYS[-1]: '分 K'},
    }
    ns['get_strategy_intraday_history'](api, SimpleNamespace(code='2317'))
    pool.jobs[-1][1]()
    assert calls and calls[0][1] < str(TODAY)


def test_futures_night_key_stable_across_midnight_and_locked():
    ns = load_app_symbols('get_strategy_intraday_history', '_stream_number', '_stream_datetime',
                          'merge_stream_quote_into_intraday')
    class Clock(datetime):
        current = pd.Timestamp('2026-12-17 23:59:30')
        @classmethod
        def now(cls, tz=None):
            return cls.current.tz_localize(tz).to_pydatetime()
    fut_pool = Pool()
    state = {'lock': threading.RLock(), 'strategy_futures_history_pool': fut_pool}
    ns.update(datetime=Clock, time=SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda _: None),
              _stream_state=lambda api: state, _stream_quote_for_contract=lambda *a: None,
              API_REQUEST_GAP_SECONDS=0, ANALYSIS_MAX_WORKERS=2,
              is_market_closed_func=lambda d: d.weekday() >= 5,
              report_shioaji_stream_failure=lambda *a: None, _remember_stream_error=lambda *a: None)
    api, contract = SimpleNamespace(kbars=lambda **kw: None), SimpleNamespace(code='TXFA7')
    ns['get_strategy_intraday_history'](api, contract, asset='futures')
    assert len(fut_pool.jobs) == 1
    entry = next(iter(state['strategy_histories'].values()))
    fut_pool.jobs[0][0].set_result(bars(TODAY, 10))
    ns['get_strategy_intraday_history'](api, contract, asset='futures')
    # Cross midnight to 00:01:00 -> same cache key, no refetch!
    Clock.current = pd.Timestamp('2026-12-18 00:01:00')
    ns['get_strategy_intraday_history'](api, contract, asset='futures')
    assert len(fut_pool.jobs) == 1
    assert ('TXFA7', 'futures', TODAY, 'night') in state['strategy_histories']
    # Verify futures overlay acquires entry['mutex'].
    locked_during_overlay = []
    class TrackLock:
        def __init__(self):
            self._real = threading.Lock()
            self.held = False
        def __enter__(self):
            self._real.acquire()
            self.held = True
        def __exit__(self, *a):
            self.held = False
            self._real.release()
    tracker_lock = TrackLock()
    entry['mutex'] = tracker_lock
    ns['_stream_quote_for_contract'] = lambda *a: SimpleNamespace(close=101, updated_at=Clock.current)
    ns['merge_stream_quote_into_intraday'] = lambda df, *a: (locked_during_overlay.append(tracker_lock.held) or df)
    ns['get_strategy_intraday_history'](api, contract, asset='futures')
    assert locked_during_overlay == [True]


def test_sync_strategy_stream_scope_cleans_stock_minute_bars():
    ns = load_app_symbols('sync_strategy_stream_scope')
    state = {'lock': threading.RLock(), 'subscriptions': {}, 'aliases': {},
             'strategy_stream_scopes': {'stock': {'2330', '2317'}},
             'strategy_owned_subscriptions': {'stock': {'2330': {}, '2317': {}}},
             'model_tick_buffers': {'2330': [], '2317': []},
             'stock_minute_bars': {'2330': {'day': TODAY}, '2317': {'day': TODAY}}}
    def subscribe(api, contract):
        state['subscriptions'].setdefault(contract.code, {'contract': contract, 'status': 'active'})
        return True
    ns.update(_stream_state=lambda api: state, _unsubscribe_market_stream=lambda *a: None,
              ensure_market_stream_subscription=subscribe)
    ns['sync_strategy_stream_scope'](object(), [SimpleNamespace(code='2330')], 'stock')
    assert set(state['stock_minute_bars']) == {'2330'}
    assert set(state['model_tick_buffers']) == {'2330'}


def test_per_incident_repair_reset_and_monitoring_diagnostics():
    import monitoring
    pool = Pool()
    diag_events = []
    rec = lambda ev, **kw: diag_events.append((ev, kw))
    # First gap at 10:15 resolves cleanly -> clears per-incident attempts so a second distinct gap repairs.
    d1 = sample().drop(pd.Timestamp(f'{TODAY} 10:15'))
    entry = {'data': d1}
    q = SimpleNamespace(updated_at=NOW, total_volume=900)
    entry['data'] = history.update(entry, q, NOW, lambda d: d.weekday() >= 5, pool, None,
                                   lambda df, *a: df, 0, lambda _: None, record_diag=rec)
    assert len(pool.jobs) == 1 and entry['session_repairs'] == 1
    pool.jobs[-1][0].set_result(sample().loc[str(TODAY):].copy())
    entry['data'] = history.update(entry, q, NOW, lambda d: d.weekday() >= 5, pool, None,
                                   lambda df, *a: df, 1.5, lambda _: None, record_diag=rec)
    assert 'attempts' not in entry and entry['data'].attrs.get('stock_health', '') == ''
    # Inject a new distinct gap at 10:20 -> still allowed to repair (session cap 8).
    d2 = sample().drop(pd.Timestamp(f'{TODAY} 10:20'))
    entry['data'] = d2
    entry['data'] = history.update(entry, q, NOW, lambda d: d.weekday() >= 5, pool, None,
                                   lambda df, *a: df, 65, lambda _: None, record_diag=rec)
    assert len(pool.jobs) == 2 and entry['session_repairs'] == 2
    assert any(ev == 'repair_submitted' for ev, _ in diag_events)
    assert any(ev == 'repair_done' and kw.get('ok') is True and kw.get('wait_ms') == pytest.approx(1500.0)
               for ev, kw in diag_events)
    # monitoring.snapshot omits diagnostics when empty/absent and renders summary when populated.
    base_state = {'lock': threading.RLock(), 'subscriptions': {}, 'strategy_stream_scopes': {}}
    assert not any('分K診斷' in line for line in monitoring.snapshot(base_state, None, None, lambda *a: True, NOW.to_pydatetime()))
    base_state['stock_history_diagnostics'] = {
        'day': str(TODAY), 'issues': {'缺今日分K': 2}, 'repairs_submitted': 2,
        'repairs_completed': 1, 'repairs_failed': 1, 'repair_wait_max_ms': 1500.0,
        'acc_recoveries': 3, 'quiet_confirmed': 1,
    }
    lines = monitoring.snapshot(base_state, None, None, lambda *a: True, NOW.to_pydatetime())
    assert any('分K診斷 補抓 1/2(敗1)｜本機補 3｜靜止確認 1｜最長 1500ms｜缺今日分K 2' in line for line in lines)

