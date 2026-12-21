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
