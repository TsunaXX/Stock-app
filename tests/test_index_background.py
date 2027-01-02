"""Session-owned index snapshots: cache-only ticks, stable signals and bounded lifetime."""
import threading
import time
import weakref
from types import SimpleNamespace

import pandas as pd
import pytest

from market_automation import IntradayBackground, BackgroundJobs
from test_core_calculations import load_app_symbols
from test_intraday_background import wait_result


def harness():
    ns = load_app_symbols('index_operation_snapshot', 'calculate_operation_snapshot',
                          'get_stable_index_trade_plan', 'index_operation_model_specs', 'index_timeframe_specs', '_safe_number', 'calculate_hourly_index_plan')
    api = object()
    state = {'lock': threading.RLock()}
    recording = threading.Event()
    recording.set()
    session = {'sj_api': api, 'sj_logged_in': True, '_index_model_recording': recording}
    worker = IntradayBackground(lambda: True)
    builds, records, subscriptions = [], [], {}
    def forbidden(*args, **kwargs):
        raise AssertionError('Worker must not access Streamlit state or broker polling')
    class UIState(dict):
        def get(self, *args):
            assert threading.current_thread() is threading.main_thread()
            return super().get(*args)
        def setdefault(self, *args):
            assert threading.current_thread() is threading.main_thread()
            return super().setdefault(*args)
        def __setitem__(self, *args):
            assert threading.current_thread() is threading.main_thread()
            return super().__setitem__(*args)
    session = UIState(session)
    price, connected, market = [20100.], [True], [True]
    def live(*args, **kwargs):
        assert kwargs['stream_only']
        return {'price': price[0], 'change': 100., 'contract_code': 'TMFJ6',
                'updated': pd.Timestamp.now(tz='Asia/Taipei')} if connected[0] else None
    def daily(*args):
        builds.append(1)
        return {'direction':'偏多', 'latest':20100., 'atr':100., 'trigger':'原策略',
                'entry_level':20000., 'invalidation':19900., 'target':20500.}
    def record(source, specs, api, seconds, *, tracker, cursors, **kwargs):
        assert tracker is not None
        records.append((source, [dict(spec) for spec in specs if spec]))
        cursors['kept'] = True
    def sync(api, contracts, scope):
        subscriptions[scope] = {c.code for c in contracts}
    ns.update(st=SimpleNamespace(session_state=session), weakref=weakref,
        get_intraday_background=lambda: worker, get_public_maintenance_jobs=lambda: SimpleNamespace(poll=lambda *a, **kw:None),
        _stream_state=lambda api:state, get_model_tracker=lambda url:object(), get_app_secret=lambda k:'',
        load_model_tracking_costs=lambda: {}, get_operation_model_version=lambda s:'unchanged-rules',
        get_near_futures_contract=lambda api, product:SimpleNamespace(code=product),
        get_taiex_contract=lambda api:SimpleNamespace(code='IX0001'), sync_strategy_stream_scope=sync,
        model_market_open=lambda *a:market[0], parse_strategy_data_time=lambda v:pd.Timestamp(v).tz_localize(None),
        merge_market_temperature_snapshot=lambda data, *a, **kw:data,
        _post_close_target_date=lambda:(None,pd.Timestamp('2026-10-16').date()),
        calculate_market_temperature=lambda data:{'score':50.,'change':100.}, calculate_index_trade_plan=daily,
        get_live_futures_snapshot=live,
        get_cached_futures_intraday_state=lambda *a, **kw:{'vwap':20000.},
        evaluate_trade_entry_state=lambda plan, price, *a, **kw:{'can_enter':True, 'entry_level':20000.,
            'invalidation':19900., 'target':20500., 'price':price},
        resolve_short_wave_direction=lambda *a:('偏多','原方向'), get_cached_short_wave_plan=lambda *a, **kw:None,
        get_cached_index_minutes=lambda api, interval, product: pd.DataFrame(),
        operation_model_spec=lambda source, kind, *a, **kw:{'商品鍵':'TMFJ6|'+kind, '進場價':a[2], '進場許可':a[5],
            '方向':a[1], '計畫類型':kind, '條件快照':{}},
        entry_economics=lambda *a:{'未建立原因':''}, record_operation_models=record)
    data = pd.DataFrame({'Close':[20000.,20100.]}, index=pd.to_datetime(['2026-10-15','2026-10-16']))
    seed = [('加權','^TWII',data,'快取',{'score':50.}), ('微台','TMF=F',data,'快取',{'score':50.})]
    return ns, worker, session, state, seed, price, connected, market, builds, records, subscriptions


def test_first_visit_hidden_updates_return_and_repeated_visits_do_not_duplicate():
    ns, worker, session, state, seed, price, connected, market, builds, records, subscriptions = harness()
    try:
        assert not worker.jobs  # A never-opened page has no job.
        ns['index_operation_snapshot'](seed, .02)
        first = wait_result(worker, 'index_plan', lambda r:r['rows'].get('live_price') == 20100.)
        job = worker.jobs['index_plan']
        session['_index_model_recording'].clear()
        recorded = len(records)
        price[0] = 20200.
        # Hidden analysis still advances without publishing fresh model plans.
        latest = wait_result(worker, 'index_plan', lambda r:r['rows'].get('live_price') == 20200.)
        assert len(records) == recorded
        session['_index_model_recording'].set()
        def no_recalculation(*args, **kwargs):
            raise AssertionError('Returning must read the snapshot')
        ns['calculate_operation_snapshot'] = no_recalculation
        for _ in range(10):
            snapshot = ns['index_operation_snapshot']([], .02)
            assert snapshot['live_price'] == 20200.
            assert worker.jobs['index_plan'] is job
        assert len(builds) == 1 and len(worker.jobs) == 1
        assert [codes for codes in subscriptions.values() if codes] == [{'TMF', 'IX0001'}]
        assert records and session['_index_operation_cursors']['kept']
        assert latest['rows']['plan'] == first['rows']['plan']
    finally:
        worker.close()
        worker.thread.join(2)
    assert all(not codes for codes in subscriptions.values())


def test_disconnected_market_closed_and_expired_quote_keep_last_levels_without_permission():
    ns, worker, session, state, seed, price, connected, market, builds, records, subs = harness()
    try:
        ns['index_operation_snapshot'](seed, .02)
        first = wait_result(worker, 'index_plan', lambda r:r['rows'].get('plan'))
        with state['lock']:
            state['connection_down'] = True
        market[0] = False
        paused = ns['index_operation_snapshot']([], .02)
        assert paused['plan'] == first['rows']['plan']
        assert not paused['trade_state']['can_enter']
        # A result is a detached copy, so disabling its permission cannot corrupt the worker.
        assert worker.result('index_plan')['rows']['trade_state']['can_enter']
        with state['lock']:
            state['connection_down'] = False
        market[0] = True
        connected[0] = False
        stale = wait_result(worker, 'index_plan', lambda r: not r['rows'].get('fresh', True))
        assert stale['rows']['live_snapshot']['updated'] == first['rows']['live_snapshot']['updated']
        assert not stale['rows']['trade_state']['can_enter']
        connected[0] = True
        price[0] = 20300.
        assert wait_result(worker, 'index_plan', lambda r:r['rows'].get('live_price') == 20300.)
    finally:
        worker.close()


def test_setting_changes_reuse_cursors_and_release_only_the_old_scope():
    ns, worker, session, state, seed, *_, subscriptions = harness()
    finish = threading.Event()
    try:
        ns['index_operation_snapshot'](seed, .02)
        wait_result(worker, 'index_plan')
        old_cursor = session['_index_operation_cursors']
        calculate = ns['calculate_operation_snapshot']
        def blocked(*args, **kwargs):
            assert finish.wait(2)
            return calculate(*args, **kwargs)
        ns['calculate_operation_snapshot'] = blocked
        session['trade_plan_position_count'] = 2
        pending = ns['index_operation_snapshot']([], .03)
        assert not pending['trade_state']['can_enter']
        finish.set()
        assert wait_result(worker, 'index_plan', lambda r:r['rows'].get('plan'))
        assert session['_index_operation_cursors'] is old_cursor and old_cursor['kept']
        assert len([codes for codes in subscriptions.values() if codes]) == 1
        current = worker.jobs['index_plan']
        session.pop('trade_plan_position_count')
        ns['index_operation_snapshot']([], .03)
        assert worker.jobs['index_plan'] is current
        assert session['_index_entry_profile'] == '積極（提早確認）' and 'trade_plan_entry_profile' not in session
    finally:
        finish.set()
        worker.close()


def test_two_sessions_are_independent_and_ended_session_releases_its_subscription():
    active, released = [True], []
    one = IntradayBackground(lambda: active[0], disconnected_grace=.01)
    two = IntradayBackground(lambda: True)
    def update(snapshot):
        return {'price':snapshot.get('price',0)+1}, 1
    try:
        for i,worker in enumerate((one,two)):
            worker.configure('index_plan','same',{},.01,update,lambda:True,lambda i=i:released.append(i))
        wait_result(one,'index_plan'); wait_result(two,'index_plan')
        active[0] = False
        one.thread.join(2)
        assert one.closed and not two.closed and released == [0]
        assert wait_result(two,'index_plan',lambda r:r['rows']['price'] > 1)
    finally:
        one.close(); two.close()


def test_slow_index_job_backs_off_but_failed_updates_never_replace_complete_snapshot():
    worker = IntradayBackground(lambda: True)
    fail = [False]
    def update(snapshot):
        if fail[0]:
            snapshot['levels'][0] = 999
            raise ConnectionError('temporary')
        time.sleep(.02)
        return {'levels':[20000], 'source':'original'}, 1
    try:
        worker.configure('index_plan','one',{},.001,update,lambda:True,lambda:None,low_priority=True)
        good = wait_result(worker,'index_plan')
        assert worker.jobs['index_plan']['next'] - time.monotonic() > .04
        fail[0] = True
        failed = wait_result(worker,'index_plan',lambda r:r['error'])
        assert failed['rows'] == good['rows'] and failed['updated_at'] == good['updated_at']
    finally:
        worker.close()


def test_background_history_shares_successes_and_retries_partial_failures_without_erasing():
    ns = load_app_symbols('refresh_index_background_history')
    shared, lock = {'temperature':{}}, threading.RLock()
    ns['get_shared_market_data_cache'] = lambda:(shared,lock)
    ns['calculate_market_temperature'] = lambda data:{'score':50}
    calls, failed = [], [False]
    api = object()
    frame = pd.DataFrame({'Close':[100.]}, index=[pd.Timestamp.now(tz='Asia/Taipei').tz_localize(None).normalize()])
    seed = [('加權','^TWII',frame,'last-good',{}),('期貨','TWF=F',frame,'last-good',{})]
    def fetch(code, **kwargs):
        assert kwargs['api'] is api and kwargs['logged_in'] is True
        assert kwargs.get('lookback_days',180) == (180 if len(calls) < 2 else 7)
        calls.append(code)
        return (pd.DataFrame() if failed[0] and code == 'TWF=F' else frame.copy()),'official'
    ns['fetch_market_temperature_data'] = fetch
    result = ns['refresh_index_background_history'](api,seed)
    assert len(result) == 2 and len(calls) == 2
    ns['refresh_index_background_history'](api,seed)
    assert len(calls) == 2
    for cached in shared['temperature'].values():
        cached['saved_at'] -= 181
    failed[0] = True
    with pytest.raises(RuntimeError):
        ns['refresh_index_background_history'](api,seed)
    assert not shared['temperature'][('TWF=F',180,True,id(api))]['df'].empty


def test_background_model_specs_and_recorder_are_identical_to_foreground(tmp_path):
    from test_operation_model_tracking import adapter, tick, sample, NOW
    from model_tracking import ModelTracker
    ns, state = adapter()
    live = {'contract_code':'TMFJ6', 'price':20000.,'updated':NOW.isoformat()}
    args = ('指數操作計畫','日線／15分K',live,'偏多',20000.,19950.,20200.,True,1,'default',{},'原策略')
    foreground = ns['operation_model_spec'](*args)
    costs = ns['load_model_tracking_costs']()
    ns['load_model_tracking_costs'] = lambda: (_ for _ in ()).throw(AssertionError('background config read'))
    background = ns['operation_model_spec'](*args,cost_settings=costs,version='test-指數操作計畫')
    assert background == foreground
    tick(state,'TMFJ6',20000.,0)
    tracker = ModelTracker(tmp_path/'index.sqlite',start=False)
    # An explicit tracker/cursor must bypass all Streamlit and credential access.
    ns['st'] = SimpleNamespace()
    class Sink:
        def active_plans(self,*a): return []
        def submit(self,signals,quotes): tracker.process(signals,quotes); return True
    cursors = {}
    ns['record_operation_models']('指數操作計畫',[background],object(),5,tracker=Sink(),cursors=cursors)
    ns['record_operation_models']('指數操作計畫',[background],object(),5,tracker=Sink(),cursors=cursors)
    assert len(tracker.records()) == 1 and cursors


def test_worker_fetch_errors_and_empty_minutes_do_not_touch_session_state():
    ns = load_app_symbols('fetch_shioaji_data','get_futures_intraday_state',
                          '_list_shioaji_futures_contracts','remember_shioaji_auth_error','_is_shioaji_auth_error')
    ns['st'] = SimpleNamespace()
    ns['get_taiex_contract'] = lambda api:SimpleNamespace(code='IX0001')
    ns['time'] = SimpleNamespace(sleep=lambda seconds:None)
    api = SimpleNamespace(kbars=lambda **kw:None)
    assert ns['fetch_shioaji_data'](api,'^TWII',lookback_days=1,background=True).empty
    def fail(**kw): raise ConnectionError('temporary')
    api.kbars = fail
    assert ns['fetch_shioaji_data'](api,'^TWII',lookback_days=1,background=True).empty
    ns['get_cached_index_minutes'] = lambda *a:pd.DataFrame(columns=['Open','High','Low','Close'])
    assert not ns['get_futures_intraday_state'](api,'偏多',logged_in=True)['available']
    ns['sj'] = None
    stream = {'lock':threading.RLock()}
    ns['_stream_state'] = lambda api:stream
    def auth(*args): raise RuntimeError('Not authenticated')
    def forbidden(*args): raise AssertionError('background cannot invalidate UI login')
    ns['invalidate_shioaji_connection'] = forbidden
    api.contracts = SimpleNamespace(list=auth)
    assert ns['_list_shioaji_futures_contracts'](api) == []
    assert stream['connection_down'] and stream['auth_error'] == 'RuntimeError'



def test_shared_contract_ownership_survives_one_session_leaving():
    ns = load_app_symbols('sync_strategy_stream_scope')
    stream = {'lock':threading.RLock(), 'subscriptions':{}}
    removed = []
    ns['_stream_state'] = lambda api:stream
    def subscribe(api,contract):
        stream['subscriptions'].setdefault(contract.code,{'contract':contract})
        return True
    ns['ensure_market_stream_subscription'] = subscribe
    ns['_unsubscribe_market_stream'] = lambda api,state,code,metadata:removed.append(code)
    contract = SimpleNamespace(code='TMFJ6')
    sync = ns['sync_strategy_stream_scope']
    sync(object(),[contract],'index_device_one')
    sync(object(),[contract],'index_device_two')
    sync(object(),[],'index_device_one')
    assert removed == []
    assert 'TMFJ6' in stream['strategy_owned_subscriptions']['index_device_two']
    sync(object(),[],'index_device_two')
    assert removed == ['TMFJ6']


@pytest.mark.parametrize('code, product', [('TWF=F', 'TXF'), ('TMF=F', 'TMF')])
def test_background_daily_overlay_reads_owned_near_contract_without_extra_subscription(code, product):
    ns = load_app_symbols('merge_market_temperature_snapshot')
    ns['get_near_futures_contract'] = lambda api, requested: SimpleNamespace(code=requested + 'J6', reference=20000.)
    ns['get_futures_trading_date'] = lambda now:pd.Timestamp(now.date())
    ns['fresh_strategy_stream_quote'] = lambda quote:True
    calls = []
    def quotes(api,contracts,**kwargs):
        calls.append((contracts[0].code,kwargs))
        return [SimpleNamespace(close=20100.,open=20000.,high=20110.,low=19990.,total_volume=100,
                                change_price=100.,change_rate=.5)]
    ns['get_stream_quotes'] = quotes
    frame = pd.DataFrame({'Open':[20000.],'High':[20050.],'Low':[19900.],'Close':[20000.],'Volume':[99.]},
                         index=[pd.Timestamp.now(tz='Asia/Taipei').tz_localize(None).normalize()])
    result = ns['merge_market_temperature_snapshot'](frame,object(),code,stream_only=True,subscribe=False)
    assert result['Close'].iloc[-1] == 20100.
    assert calls == [(product + 'J6',{'snapshot_fallback':False,'subscribe':False})]


def test_failed_slow_source_preserves_snapshot_but_keeps_observing_existing_positions():
    ns, worker, session, state, seed, price, connected, market, builds, records, subscriptions = harness()
    jobs, failing = BackgroundJobs(), [False]
    ns['get_public_maintenance_jobs'] = lambda:SimpleNamespace(poll=lambda key,loader,**kw:jobs.poll(key,loader,interval=0))
    def refresh(api,seed):
        if failing[0]: raise ConnectionError('daily source unavailable')
        return seed
    ns['refresh_index_background_history'] = refresh
    try:
        ns['index_operation_snapshot'](seed,.02)
        good = wait_result(worker,'index_plan',lambda r:r['rows'].get('plan'))
        live = ns['get_live_futures_snapshot']
        ns['get_live_futures_snapshot'] = lambda *a, **kw:good['rows']['live_snapshot']
        failing[0] = True
        failed = wait_result(worker,'index_plan',lambda r:r.get('error'))
        assert failed['rows']['live_price'] == good['rows']['live_price'] and failed['updated_at'] == good['updated_at']
        assert records[-1][1] and all(not spec['進場許可'] and not spec['新訊號'] for spec in records[-1][1])
        failing[0] = False
        ns['get_live_futures_snapshot'] = live
        price[0] = 20200.
        assert wait_result(worker,'index_plan',lambda r:r['rows'].get('live_price') == 20200. and not r['error'])
    finally:
        worker.close()
        jobs.pool.shutdown(wait=True)


def test_synchronous_fallback_also_keeps_valid_snapshot_on_failure():
    ns, worker, session, state, seed, price, connected, market, builds, records, subscriptions = harness()
    ns['get_intraday_background'] = lambda:None
    try:
        first = ns['index_operation_snapshot'](seed,5)
        assert first['plan'] and first['trade_state']['can_enter']
        def fail(*args,**kwargs): raise ConnectionError('minute cache temporarily unavailable')
        ns['get_cached_futures_intraday_state'] = fail
        result = ns['index_operation_snapshot'](seed,5)
        assert result['live_price'] == first['live_price'] and result['plan'] == first['plan']
        assert result['error'] and not result['trade_state']['can_enter']
        assert session['_index_operation_fallback']['trade_state']['can_enter']
    finally:
        worker.close()


@pytest.mark.parametrize('close_time',['2026-10-19T13:45:00+08:00','2026-10-20T05:00:00+08:00'])
def test_closing_evidence_gets_original_freshness_grace_without_ui_entry_permission(close_time):
    ns, worker, session, state, seed, price, connected, market, builds, records, subscriptions = harness()
    from datetime import datetime
    clock = [pd.Timestamp(close_time)-pd.Timedelta(seconds=1)]
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            value = clock[0].to_pydatetime()
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)
    opened = load_app_symbols('model_market_open')
    opened['is_market_closed_func'] = lambda day:day.weekday() >= 5
    ns['datetime'], ns['model_market_open'] = Clock, opened['model_market_open']
    try:
        ns['index_operation_snapshot'](seed,.02)
        wait_result(worker,'index_plan',lambda result:result['rows'].get('plan'))
        clock[0] = pd.Timestamp(close_time)+pd.Timedelta(seconds=5)
        assert worker.jobs['index_plan']['ready']()
        assert not ns['index_operation_snapshot']([], .02)['trade_state']['can_enter']
        clock[0] = pd.Timestamp(close_time)+pd.Timedelta(seconds=31)
        assert not worker.jobs['index_plan']['ready']()
    finally:
        worker.close()


def test_daily_refresh_only_downloads_recent_days_and_preserves_bounded_complete_history():
    ns = load_app_symbols('refresh_index_background_history')
    shared, lock, api = {'temperature':{}}, threading.RLock(), object()
    end = pd.Timestamp.now(tz='Asia/Taipei').tz_localize(None).normalize()
    old = pd.DataFrame({'Close':[100.]*180},index=pd.date_range(end=end,periods=180))
    shared['temperature'][('TWF=F',180,True,id(api))] = {'df':old,'source':'cached','saved_at':time.monotonic()-181,'attrs':{}}
    recent = pd.DataFrame({'Close':[200.]*7},index=pd.date_range(end=end,periods=7))
    recent.attrs['market_temperature_reference_close'] = 190.
    calls = []
    def fetch(code,**kwargs):
        calls.append(kwargs['lookback_days'])
        return recent.copy(),'official'
    ns.update(get_shared_market_data_cache=lambda:(shared,lock),fetch_market_temperature_data=fetch,
              calculate_market_temperature=lambda data:{'score':50.})
    result = ns['refresh_index_background_history'](api,[('期貨','TWF=F',old,'cached',{})])[0][2]
    assert calls == [7] and len(result) == 180 and not result.index.has_duplicates
    assert result['Close'].iloc[0] == 100. and result['Close'].iloc[-1] == 200.
    assert result.attrs['market_temperature_reference_close'] == 190.


@pytest.mark.parametrize('offset_seconds,expected_fresh', [
    (1.5, True),
    (-1.5, True),
    (-3.0, False),
    (31.0, False),
])
def test_index_operation_snapshot_allows_two_second_clock_skew(offset_seconds, expected_fresh):
    ns, worker, session, state, seed, price, connected, market, builds, records, subscriptions = harness()
    from datetime import datetime
    base_now = pd.Timestamp('2027-01-01T01:03:28+08:00')
    quote_ts = base_now - pd.Timedelta(seconds=offset_seconds)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = base_now.to_pydatetime()
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)

    ns['datetime'] = Clock
    ns['get_live_futures_snapshot'] = lambda api, product='TMF', stream_only=False: {
        'price': price[0], 'change': 100., 'contract_code': 'TMFA7', 'updated': quote_ts,
    }
    ns['get_cached_short_wave_plan'] = lambda *a, **kw: {
        'entry': 20000., 'stop': 19950., 'target': 20100., 'risk': 50., 'reward': 100.,
        'rr': 2.0, 'ema_fast': 20010., 'ema_slow': 20020., 'volume_ratio': 1.0,
        'trigger': '5分K突破', 'tracking_ready': True, 'momentum_ready': True,
    }
    try:
        ns['index_operation_snapshot'](seed, .02)
        wait_result(worker, 'index_plan', lambda r: r['rows'].get('plan'))
        snap = ns['index_operation_snapshot']([], .02)
        assert snap['fresh'] is expected_fresh
        assert snap['trade_state']['can_enter'] is expected_fresh
        if expected_fresh:
            assert snap['trade_state'].get('permission') != '等待最新串流'
            assert snap.get('short_wave_permission') != '等待最新串流'
            assert not snap.get('stale_reason')
        else:
            assert snap['trade_state'].get('permission') == '等待最新串流'
            assert snap.get('short_wave_permission') == '等待最新串流'
            assert '報價間隔' in str(snap.get('stale_reason', ''))
    finally:
        worker.close()


def test_2027_holidays_and_new_year_night_session_open():
    import datetime, pytz
    ns = load_app_symbols('get_holidays', 'is_market_closed_func', 'model_market_open',
                          'intraday_auto_window_open', 'get_futures_trading_date')
    h2027 = ns['get_holidays'](2027)
    assert h2027[(1, 1)] == '元旦'
    assert h2027[(2, 1)] == '封關日'
    assert ns['is_market_closed_func'](datetime.date(2026, 12, 31)) is False
    assert ns['is_market_closed_func'](datetime.date(2027, 1, 1)) is True
    assert ns['is_market_closed_func'](datetime.date(2027, 2, 1)) is False
    now_tw = pytz.timezone('Asia/Taipei').localize(datetime.datetime(2027, 1, 1, 1, 52))
    assert ns['model_market_open']({'市場': '期貨', '交易時段': '日盤+夜盤'}, now_tw) is True
    assert ns['get_futures_trading_date'](now_tw).date() == datetime.date(2027, 1, 4)


def test_closed_market_shows_historical_60m_reference_without_model_spec():
    import datetime, pytz, index_policy
    ns = load_app_symbols(
        'calculate_operation_snapshot', 'index_timeframe_specs', 'index_operation_model_specs',
        'render_hourly_index_plan', 'get_stable_index_trade_plan', '_safe_number', '_format_compact_number', '_to_number',
    )
    old_end = pd.Timestamp('2027-01-01 05:00:00')
    hist_60m = {
        'direction': '偏多', 'source_time': old_end, 'ema': 22010.0,
        'support': 21800.0, 'resistance': 22300.0,
        'entry': 22050.0, 'stop': 21950.0, 'target': 22250.0,
        'high': 22050.0, 'low': 21950.0,
    }
    waited = []
    class FakeClock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            dt = datetime.datetime(2027, 1, 2, 21, 30, 0)
            return pytz.timezone('Asia/Taipei').localize(dt) if tz else dt
    ns.update(
        datetime=FakeClock,
        _post_close_target_date=lambda: (None, datetime.date(2026, 12, 31)),
        model_market_open=lambda *a: False,
        merge_market_temperature_snapshot=lambda data, *a, **kw: data,
        calculate_market_temperature=lambda data: {'score': 55.0, 'change': 50.0},
        calculate_index_trade_plan=lambda *a: {
            'direction': '偏多', 'latest': 22020.0, 'atr': 200.0, 'trigger': '突破',
            'entry_level': 22000.0, 'invalidation': 21900.0, 'target': 22400.0,
            'swing_low': 21600.0, 'swing_high': 22400.0,
        },
        get_live_futures_snapshot=lambda *a, **kw: None,
        get_cached_futures_intraday_state=lambda *a, **kw: {'vwap': 22000.0},
        evaluate_trade_entry_state=lambda *a, **kw: {'can_enter': False, 'permission': '休市'},
        resolve_short_wave_direction=lambda *a: ('偏多', '休市'),
        get_cached_short_wave_plan=lambda *a, **kw: None,
        get_near_futures_contract=lambda api, product: SimpleNamespace(code='TMFA7'),
        get_strategy_intraday_history=lambda api, contract, asset, wait=False, copy_result=False: (
            waited.append(wait) or pd.DataFrame({'Close': [22000.0]})
        ),
        get_cached_index_minutes=lambda api, interval, product: (
            pd.DataFrame({'Close': [22000.0]}) if waited else pd.DataFrame()
        ),
        calculate_hourly_index_plan=lambda data, plan: dict(hist_60m) if not data.empty else None,
        operation_model_spec=lambda *a, **kw: {'計畫類型': a[1], '進場價': a[4], '進場許可': True, '條件快照': {}},
        entry_economics=lambda *a: {'未建立原因': ''},
    )
    data = pd.DataFrame({'Close': [21900.0, 22020.0]}, index=pd.to_datetime(['2026-12-30', '2026-12-31']))
    seed = [('加權', '^TWII', data, '快取', {'score': 55.0}), ('微台', 'TMF=F', data, '快取', {'score': 55.0})]
    state = {'include_hourly': True}
    snap = ns['calculate_operation_snapshot'](seed, object(), '積極（提早確認）', state, background=True)
    assert snap['hourly'] is not None
    assert snap['hourly'].get('closed_reference') is True
    assert snap['hourly'].get('forming') is False
    assert waited == [True]

    # Must not emit any 60M model spec for a closed-market reference.
    snap['index_policy'] = index_policy.current()
    snap['live_snapshot'] = {'contract_code': 'TMFA7', 'price': 22020.0, 'updated': '2027-01-01T05:00:00+08:00'}
    snap['fresh'] = True
    specs = ns['index_timeframe_specs'](snap, 1, '積極（提早確認）', {}, 'V1.2')
    assert not any(s.get('計畫類型') == '日線／60分K' for s in specs)

    rendered = []
    cards = []
    ns['st'] = SimpleNamespace(
        divider=lambda: None,
        markdown=lambda text, **kw: rendered.append(str(text)),
        caption=lambda text, **kw: rendered.append(str(text)),
        info=lambda text, **kw: rendered.append(str(text)),
    )
    ns['render_index_plan_metric_cards'] = lambda items: cards.append(items)
    ns['render_index_plan_risk_cards'] = lambda *a: None
    ns['render_hourly_index_plan'](snap['hourly'], 22020.0, False, 200.0, 1)
    output = '\n'.join(rendered)
    assert '等待 60 分 K' not in output
    assert '休市參考' in output
    assert cards and len(cards[0]) == 4
