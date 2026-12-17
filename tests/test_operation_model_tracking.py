"""Plan-source simulations reuse subscribed evidence, never theoretical option premiums."""
from collections import deque
from concurrent.futures import Future
from datetime import date, datetime, timedelta
from types import SimpleNamespace
import io
import threading

import pandas as pd
import pytest
import pytz

from test_core_calculations import load_app_symbols
from model_tracking import DEFAULT_COSTS, ModelTracker, advance, new_trade, performance, excel_report, option_fills


NOW = pytz.timezone('Asia/Taipei').localize(datetime(2026, 10, 12, 10))


def adapter():
    ns = load_app_symbols('operation_model_spec', 'operation_model_samples', 'record_operation_models',
                          'index_operation_model_specs', 'index_timeframe_specs', 'calculate_short_wave_plan',
                          '_stream_payload', '_stream_number', '_stream_datetime',
                          'cathay_futures_fee', 'cathay_option_fee',
                          '_safe_number', 'parse_strategy_data_time')
    state = {'lock': threading.RLock(), 'strategy_stream_scopes': {'index': {'TMFJ6'}, 'options': {'C1', 'P1', 'P2'}},
             'model_tick_buffers': {}, 'aliases': {}}
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)
    fee_schedule = {'futures_tx_fee':38, 'futures_mtx_fee':18, 'futures_tmf_fee':10,
                    'futures_stock_fee':18, 'futures_small_stock_fee':10, 'futures_etf_fee':18,
                    'option_monthly_fee':12, 'option_wednesday_fee':18, 'option_friday_fee':12,
                    'futures_fee':DEFAULT_COSTS['futures_fee']}
    ns.update(datetime=Clock, deque=deque, normalize_costs=lambda c: dict(DEFAULT_COSTS),
              CATHAY_FEE_DEFAULTS=fee_schedule,
              load_model_tracking_costs=lambda: {**DEFAULT_COSTS, **fee_schedule},
              load_config=lambda: {}, get_operation_model_version=lambda s:'test-'+s,
              get_futures_trading_date=lambda now:now, model_market_open=lambda *a:True,
              _stream_state=lambda api:state)
    return ns, state


def spec(ns, option=None, spread=False, direction='偏多', kind='日線／15分K', allowed=True):
    source = '選擇權操作計畫' if option else '指數操作計畫'
    return ns['operation_model_spec'](source, kind, {'contract_code':'TMFJ6'}, direction,
                                     20000., 19950. if direction == '偏多' else 20050.,
                                     20200. if direction == '偏多' else 19800., allowed, 1, 'default',
                                     {'VWAP':19990.}, '原計畫條件', option_quote=option, spread=spread)


def option(spread=False, put=False):
    result = {'name':'價差單' if spread else ('單買BP' if put else '單買BC'), 'expiry':date(2026,10,14),
              'delivery_month':'202610W2',
              'contract':SimpleNamespace(code='P1' if put else 'C1'), 'model_probability':.99,
              'target_option_price':999999.}
    if spread:
        result.update(short_contract=SimpleNamespace(code='P1'), long_contract=SimpleNamespace(code='P2'),
                      short_strike=20000., long_strike=19900.)
    return result


def tick(state, code, price, second, sequence=None, epoch='test:0'):
    buf = state['model_tick_buffers'].setdefault(code, deque(maxlen=4096))
    buf.append({'價格':price, '來源時間':(NOW+timedelta(seconds=second)).isoformat(),
                '序號':sequence if sequence is not None else (buf[-1]['序號']+1 if buf else 1), '串流識別':epoch, '有效':True})


def sample(ns, specs, second):
    return ns['operation_model_samples'](specs, object(), 5, NOW+timedelta(seconds=second))


@pytest.mark.parametrize('direction,sign', [('偏多', 1), ('偏空', -1)])
def test_short_index_point_and_protection_use_actual_tmf_trades(tmp_path, direction, sign):
    from model_tracking import entry_economics
    ns, state = adapter()
    close = pd.Series([20000 + sign * i * 2 for i in range(30)], dtype=float)
    def minute_bars(api, interval, product):
        assert (interval, product) == ('5min', 'TMF')
        return pd.DataFrame({
            'Open': close, 'Close': close, 'High': close + 25, 'Low': close - 25, 'Volume': 10,
        })

    ns['get_cached_index_minutes'] = minute_bars
    ns['entry_economics'] = entry_economics
    wave = ns['calculate_short_wave_plan'](object(), direction, precise=True)
    assert all(isinstance(wave[key], int) for key in ('entry', 'stop', 'target'))
    assert wave['entry'] == close.iloc[-2] + sign and wave['momentum_ready']
    snapshot = {'plan': {'direction': direction, 'trigger': '日線計畫'}, 'live_snapshot': {'contract_code':'TMFJ6'},
                'trade_state': {'entry_level':0,'invalidation':0,'target':0,'can_enter':False},
                'intraday_state': {}, 'short_wave': wave, 'short_wave_direction': direction}
    costs = {**DEFAULT_COSTS, 'futures_tmf_fee': 10}
    plan = ns['index_operation_model_specs'](snapshot, 1, 'default', cost_settings=costs)[-1]
    assert plan['進場價'] == wave['entry'] and plan['新訊號']
    snapshot['short_wave'] = {**wave, 'momentum_ready': False}
    assert not ns['index_operation_model_specs'](snapshot, 1, 'default', cost_settings=costs)[-1]['新訊號']
    tracker = ModelTracker(tmp_path/'short-point.sqlite', start=False)
    state['quotes'] = {}
    state['model_tick_buffers']['TMFJ6'] = deque()
    api = object()
    def push(price, second, volume=1, simtrade=False):
        payload = SimpleNamespace(code='TMFJ6', close=price, volume=volume, simtrade=simtrade,
                                  datetime=(NOW + timedelta(seconds=second)).replace(tzinfo=None))
        ns['_stream_payload'](api, payload, 'FOP')
    push(wave['entry'] - sign, 1)
    tracker.process(*sample(ns, [plan], 1))
    assert tracker.records()[0]['狀態'] == '等待進場'
    push(wave['target'], 3, volume=0)
    push(wave['target'], 3, simtrade=True)
    push(wave['entry'], 2)
    assert [tick['序號'] for tick in state['model_tick_buffers']['TMFJ6']] == [1, 2]
    tracker.process(*sample(ns, [plan], 3))
    entered = tracker.records()[0]
    assert entered['狀態'] == '模擬持倉' and not entered.get('資料缺口')
    peak = entered['模擬進場價'] + sign * (entered['初始風險'] + 1)
    push(peak, 4)
    tracker.process(*sample(ns, [plan], 4))
    held = tracker.records()[0]
    assert held['保利狀態'] == '保利中' and held['保利價'] is not None
    push(held['保利價'], 5)
    tracker.process(*sample(ns, [plan], 5))
    closed = tracker.records()[0]
    assert closed['出場原因'] == '保利' and closed['模擬損益'] >= 0 and not closed.get('資料缺口')


@pytest.mark.parametrize('direction, sign, exit_reason', [
    ('偏多', 1, '停利'), ('偏空', -1, '停損'),
])
def test_index_short_wave_records_both_touches_between_refreshes(tmp_path, direction, sign, exit_reason):
    from model_tracking import entry_economics
    ns, state = adapter()
    ns['entry_economics'] = entry_economics
    tracker = ModelTracker(tmp_path / 'between-refreshes.sqlite', start=False)
    class Recorder:
        active_plans = tracker.active_plans

        def submit(self, signals, quotes):
            tracker.process(signals, quotes)
            return True

    now = NOW
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    ns['datetime'] = Clock
    wave = {'entry': 20000, 'stop': 20000 - sign * 50, 'target': 20000 + sign * 100,
            'trigger': '逐筆觸價', 'momentum_ready': False, 'tracking_ready': True}
    snapshot = {'plan': {'direction': direction, 'trigger': '日線計畫'}, 'live_snapshot': {'contract_code': 'TMFJ6'},
                'trade_state': {'entry_level': 0, 'invalidation': 0, 'target': 0, 'can_enter': False},
                'intraday_state': {}, 'short_wave': wave, 'short_wave_direction': direction}
    cursors = {'_record_from': NOW.isoformat()}
    api = object()
    recorder = Recorder()
    def refresh():
        plans = ns['index_operation_model_specs'](snapshot, 1, 'default', cost_settings={**DEFAULT_COSTS})
        ns['record_operation_models']('指數操作計畫', plans, api, 5, tracker=recorder, cursors=cursors)

    tick(state, 'TMFJ6', wave['entry'] - sign, 0)
    refresh()
    assert tracker.records()[0]['狀態'] == '等待進場'
    tick(state, 'TMFJ6', wave['entry'], 1)
    tick(state, 'TMFJ6', wave['target' if exit_reason == '停利' else 'stop'], 2)
    tick(state, 'TMFJ6', wave['entry'] - sign, 4)
    snapshot['short_wave'] = None  # Even if the next refresh no longer publishes the plan.
    now = NOW + timedelta(seconds=5)
    refresh()
    refresh()
    row, = tracker.records()
    assert row['狀態'] == '已平倉' and row['出場原因'] == exit_reason and not row.get('資料缺口')
    assert pd.Timestamp(row['進場時間']) == NOW + timedelta(seconds=1)
    assert pd.Timestamp(row['結案時間']) == NOW + timedelta(seconds=2)


def test_index_plan_permission_direction_freeze_replay_and_costs(tmp_path):
    ns, state = adapter()
    waiting = spec(ns, allowed=False)
    tracker = ModelTracker(tmp_path/'index.sqlite', start=False)
    tick(state, 'TMFJ6', 20000., 0)
    tracker.process(*sample(ns, [waiting], 0))
    assert tracker.records()[0]['狀態'] == '等待進場'
    active = {**waiting, '進場許可':True, '目標價':20300.}
    tick(state, 'TMFJ6', 20001., 1)
    tracker.process(*sample(ns, [active], 1))
    holding = tracker.records()[0]
    assert holding['狀態'] == '模擬持倉' and holding['目標價'] == 20200.
    active = {**waiting, '進場許可':True}
    tick(state, 'TMFJ6', 20210., 2)
    payload = sample(ns, [active], 2)
    tracker.process(*payload)
    tracker.process(*payload)
    row = tracker.records()[0]
    assert len(tracker.records()) == 1 and row['狀態'] == '已平倉'
    assert row['毛損益'] == (20209.-20002.)*10
    assert 0 < row['模擬損益'] < row['毛損益']
    assert row['計畫來源'] == '指數操作計畫'
    assert performance(tracker.records())[0]['有效交易數'] == 1
    # Opposite live permission cannot enter an old, waiting long plan.
    row = new_trade(sample(ns, [waiting], 2)[0][0])
    quote = {**payload[1]['期貨|TMFJ6|日線／15分K'], '價格':20001., '進場許可':True, '許可方向':'偏空'}
    assert advance(row, quote)['狀態'] == '等待進場'


def test_previous_futures_trading_date_cannot_publish_a_new_operation_signal():
    ns, state = adapter()
    ns['get_futures_trading_date'] = lambda now: pd.Timestamp(now.date()) + timedelta(days=now.hour >= 15)
    tick(state, 'TMFJ6', 20000, 17999)
    signals, quotes = sample(ns, [spec(ns)], 18000)
    assert not signals and not next(iter(quotes.values()))['有效']


def test_option_recording_keeps_active_legs_when_candidate_changes(tmp_path):
    ns, state = adapter()
    tracker = ModelTracker(tmp_path / 'retained-option.sqlite', start=False)
    plan = spec(ns, option(True), spread=True)
    for code, price in [('P1', 30), ('P2', 12), ('TMFJ6', 20000)]:
        tick(state, code, price, 0)
    tracker.process(*sample(ns, [plan], 0))
    assert tracker.records()[0]['狀態'] == '模擬持倉'
    calls = []
    ns['sync_strategy_stream_scope'] = lambda api, contracts, room: calls.append((room, {c.code for c in contracts}))
    api = SimpleNamespace(contracts={'P1': SimpleNamespace(code='P1'), 'P2': SimpleNamespace(code='P2')})
    ns['record_operation_models']('選擇權操作計畫', [], api, 5, tracker=tracker, cursors={})
    assert calls == [('options_models', {'P1', 'P2'})]


@pytest.mark.parametrize('put', [False, True])
def test_single_bc_bp_use_observed_premium_and_option_tax(tmp_path, put):
    ns, state = adapter()
    plan = spec(ns, option(put=put), direction='偏空' if put else '偏多')
    tracker = ModelTracker(tmp_path/'option.sqlite', start=False)
    for second, underlying, premium in ((0,19999. if not put else 20001.,30.),
                                         (1,20000.,32.), (2,20200. if not put else 19800.,47.)):
        tick(state, 'P1' if put else 'C1', premium, second)
        tick(state, 'TMFJ6', underlying, second)
        tracker.process(*sample(ns, [plan], second))
    row = tracker.records()[0]
    assert row['狀態'] == '已平倉' and row['毛損益'] == (46.5-32.5)*50
    code = 'P1' if put else 'C1'
    assert row['進場權利金'] == {code:32.5} and row['出場權利金'] == {code:46.5}
    assert row['交易成本'] == 40 and row['模擬損益'] == 660
    assert row['乘數'] == 50 and row['計畫來源'] == '選擇權操作計畫'
    assert 'target_option_price' not in row  # An exaggerated model estimate never becomes evidence.


def test_credit_spread_preserves_both_legs_and_costs(tmp_path):
    ns, state = adapter()
    plan = spec(ns, option(True), spread=True)
    tracker = ModelTracker(tmp_path/'spread.sqlite', start=False)
    for second, underlying, short, long in ((0,19999.,31.,13.), (1,20000.,30.,12.), (2,20200.,10.,4.)):
        tick(state, 'P1', short, second)
        tick(state, 'P2', long, second)
        tick(state, 'TMFJ6', underlying, second)
        tracker.process(*sample(ns, [plan], second))
    row = tracker.records()[0]
    assert row['進場權利金'] == {'P1':29.5, 'P2':12.5}
    assert row['出場權利金'] == {'P1':10.5, 'P2':3.9}
    assert row['毛損益'] == 520 and row['交易成本'] == 75 and row['模擬損益'] == 445
    assert len(row['選擇權腿']) == 2 and performance(tracker.records())[0]['有效交易數'] == 1


def test_missing_future_stale_leg_and_reconnect_never_create_verified_win(tmp_path):
    ns, state = adapter()
    plan = spec(ns, option(True), spread=True)
    tick(state, 'P1', 30., 0)
    tick(state, 'P2', 12., 1)  # Future price cannot be used at second zero.
    tick(state, 'TMFJ6', 20000., 0)
    signals, quotes = sample(ns, [plan], 0)
    assert len(signals) == 1 and not next(iter(quotes.values()))['有效']
    tick(state, 'TMFJ6', 20000., 3)  # P1 is now too old to establish a paired fill.
    assert not next(iter(sample(ns, [plan], 3)[1].values()))['有效']
    for code, price in [('P1',30.), ('P2',12.), ('TMFJ6',20000.)]:
        tick(state, code, price, 4)
    tracker = ModelTracker(tmp_path/'gap.sqlite', start=False)
    tracker.process(*sample(ns, [plan], 4))
    assert tracker.records()[0]['狀態'] == '模擬持倉'
    tick(state, 'TMFJ6', 20200., 7)
    tracker.process(*sample(ns, [plan], 7))
    assert tracker.records()[0]['資料缺口'] and performance(tracker.records())[0]['有效交易數'] == 0
    for code, price in [('P1',10.), ('P2',4.), ('TMFJ6',20200.)]:
        tick(state, code, price, 8, epoch='test:1')
    tracker.process(*sample(ns, [plan], 8))
    assert tracker.records()[0]['狀態'] == '已平倉'
    assert performance(tracker.records())[0]['有效交易數'] == 0
    state['connection_down'] = True
    assert not sample(ns, [plan], 8)[0]
    assert not sample(ns, [plan], 40)[0]


def test_premium_tick_boundaries_expiry_and_impossible_spread():
    ns, _ = adapter()
    row = new_trade({**spec(ns, option()), '交易日':NOW.date().isoformat(), '來源時間':NOW.isoformat()})
    for price, expected in ((9.9,10.), (49.5,50.), (499.,500.), (995.,1000.), (1000.,1010.)):
        q = {'來源時間':NOW.isoformat(), '權利金證據':{'C1':{'價格':price, '來源時間':NOW.isoformat()}}}
        assert option_fills(row,q,True) == {'C1':expected}
    expired = {**row, '到期時間':NOW.isoformat()}
    assert advance(expired, {'有效':True,'價格':20000.,'來源時間':NOW.isoformat(),'交易日':NOW.date().isoformat()})['狀態'] == '訊號失效'
    spread = new_trade({**spec(ns,option(True),spread=True), '交易日':NOW.date().isoformat(),'來源時間':NOW.isoformat()})
    q = {'來源時間':NOW.isoformat(), '權利金證據':{code:{'價格':p,'來源時間':NOW.isoformat()} for code,p in [('P1',200.),('P2',1.)]}}
    assert option_fills(spread,q,True) is None
    q['權利金證據']['P1']['價格'] = 101.
    assert option_fills(spread,q,False) == {'P1':102., 'P2':.9}  # Maximum-loss spread still includes adverse slippage.
    with pytest.raises(ValueError):
        new_trade({**spread, '選擇權腿':[{'代碼':'P1','買賣':-1}]})
    no_slip = {**row, '成本設定':{**row['成本設定'],'slippage_ticks':0}}
    q = {'有效':True,'價格':20000.,'來源時間':NOW.isoformat(),'交易日':NOW.date().isoformat(),
         '權利金證據':{'C1':{'價格':50.,'來源時間':NOW.isoformat()}}}
    holding = advance(no_slip,q)
    q.update(價格=20200.,來源時間=(NOW+timedelta(seconds=1)).isoformat())
    q['權利金證據']['C1']['來源時間'] = q['來源時間']
    assert advance(holding,q)['交易成本'] == 42  # 2.5 NTD tax per side rounds half up to 3.
    expired_holding = advance({**holding,'到期時間':NOW.isoformat()}, {**q,'有效':False})
    assert expired_holding['狀態'] == '資料不足' and expired_holding['到期未確認']
    assert advance(expired_holding,{**q,'來源時間':(NOW+timedelta(seconds=2)).isoformat()}) == expired_holding


def test_no_extra_broker_query_subscription_or_timer_and_gate_timestamp():
    ns, state = adapter()
    plan = spec(ns)
    assert sample(ns, [plan], 0) == ([], {'期貨|TMFJ6|日線／15分K': {
        '有效':False,'成交證據':[], '交易日':'2026-10-12','更新秒數':5,
        '策略':plan['策略'],'策略版本':plan['策略版本'],'計畫來源':plan['計畫來源'],'計畫類型':plan['計畫類型'],'成本設定':plan['成本設定'],
        '指標快照':plan['指標快照'],'條件快照':plan['條件快照'],
        '來源時間':NOW.isoformat(), '休市':False, '進場許可':True,'許可方向':'偏多','進場許可時間':None,'收盤確認':False,'暖機等待':False}})
    assert set(state['model_tick_buffers']) == {'TMFJ6'}
    tick(state,'TMFJ6',20000.,0)
    old_signal = sample(ns,[plan],0)[0][0]
    tick(state,'TMFJ6',20001.,1)
    payload = sample(ns,[plan],1)[1]['期貨|TMFJ6|日線／15分K']
    old_tick = payload['成交證據'][0]
    assert advance(new_trade(old_signal), {**payload, **old_tick})['狀態'] == '等待進場'
    assert advance(new_trade(old_signal), payload)['狀態'] == '模擬持倉'


def test_active_option_continues_exit_when_recommendation_waits_and_storage_is_shared(tmp_path):
    ns, state = adapter()
    plan = spec(ns,option())
    for code,p in [('C1',32.),('TMFJ6',20000.)]:
        tick(state,code,p,0)
    desktop = ModelTracker(tmp_path/'desktop.sqlite',start=False)
    desktop.process(*sample(ns,[plan],0))
    desktop.process(*sample(ns,[plan],0))
    assert len(desktop.records()) == 1
    phone = ModelTracker(tmp_path/'phone.sqlite',start=False)
    with phone.db() as db:
        phone.store(db, desktop.records()[0])
    assert phone.active_plans('選擇權操作計畫','2026-10-12') == desktop.active_plans('選擇權操作計畫','2026-10-12')
    for code,p in [('C1',47.),('TMFJ6',20200.)]:
        tick(state,code,p,1)
    calls=[]
    ns['st'] = SimpleNamespace(session_state={'sj_logged_in':True})
    ns['get_model_tracker'] = lambda url:phone
    ns['get_app_secret'] = lambda key:''
    def submit_confirmed(signals, quotes):
        calls.append(signals)
        done = Future()
        done.set_result(phone.process(signals, quotes) is not False)
        return done
    phone.submit_confirmed = submit_confirmed
    ns['record_operation_models']('選擇權操作計畫', [], object(), 5)
    assert calls == [[]] and phone.records()[0]['狀態'] == '已平倉'
    assert phone.active_plans('選擇權操作計畫','2026-10-12') == []
    workbook = pd.read_excel(io.BytesIO(excel_report(phone.records())),sheet_name='歷史明細')
    assert workbook.iloc[0]['計畫來源'] == '選擇權操作計畫'
    assert 'C1' in workbook.iloc[0]['選擇權腿']


def test_incremental_cursor_keeps_transient_entry_and_exit_without_backfilling_permission(tmp_path):
    ns, state = adapter()
    tracker = ModelTracker(tmp_path/'transient.sqlite',start=False)
    plans = [spec(ns)]
    tick(state,'TMFJ6',19999.,0)
    initial = sample(ns,plans,0)
    tracker.process(*initial)
    cursor = {'TMFJ6|日線／15分K':{'stream':'test:0','sequence':1,'time':NOW.isoformat(),
                                  'allowed':True,'direction':'偏多'}}
    tick(state,'TMFJ6',20000.,1)
    tick(state,'TMFJ6',20200.,2)
    tick(state,'TMFJ6',20020.,3)
    payload = ns['operation_model_samples']([{**plans[0],'進場許可':False}],object(),5,NOW+timedelta(seconds=3),after=cursor)
    tracker.process(*payload)
    row = tracker.records()[0]
    assert row['狀態'] == '已平倉' and row['進場時間'] == (NOW+timedelta(seconds=1)).isoformat()
    assert row['結案時間'] == (NOW+timedelta(seconds=2)).isoformat()
    assert performance(tracker.records())[0]['有效交易數'] == 1
    # If permission had been off, later permission does not backfill the intermediate crossing.
    cursor['TMFJ6|日線／15分K']['allowed'] = False
    quotes = ns['operation_model_samples'](plans,object(),5,NOW+timedelta(seconds=3),after=cursor)[1]
    early = quotes['期貨|TMFJ6|日線／15分K']['成交證據'][1]
    assert not early['進場許可']
    # Replay is only an overlap plus new ticks, and a transport epoch restores the whole buffer.
    cursor['TMFJ6|日線／15分K']['sequence'] = 3
    assert len(ns['operation_model_samples'](plans,object(),5,NOW+timedelta(seconds=3),after=cursor)[1]['期貨|TMFJ6|日線／15分K']['成交證據']) == 2
    tick(state,'TMFJ6',20020.,4,epoch='test:1')
    assert len(ns['operation_model_samples'](plans,object(),5,NOW+timedelta(seconds=4),after=cursor)[1]['期貨|TMFJ6|日線／15分K']['成交證據']) == 5


def test_initial_live_plan_is_listed_before_ticks_and_first_verified_entry_can_count(tmp_path):
    ns,state = adapter()
    plan = {**spec(ns, option(True), spread=True), '觀察時間':NOW.isoformat(), '觀察價格':19999.}
    tracker = ModelTracker(tmp_path/'warming.sqlite',start=False)
    tracker.process(*sample(ns,[plan],0))
    row = tracker.records()[0]
    assert row['狀態'] == '資料不足' and not row['資料缺口'] and row.get('模擬進場價') is None
    assert performance([row])[0]['有效交易數'] == 0 and performance([row])[0]['資料完整率(%)'] == 0
    for second,price,p1,p2 in [(1,20000.,30.,12.),(2,20200.,10.,4.)]:
        for code,p in [('P1',p1),('P2',p2),('TMFJ6',price)]: tick(state,code,p,second)
        tracker.process(*sample(ns,[plan],second))
    assert len(tracker.records()) == 1 and performance(tracker.records())[0]['有效交易數'] == 1

@pytest.mark.parametrize('missing_sequence', [False, True])
def test_resuming_index_preserves_buffered_continuity_without_replaying_entry(
        tmp_path, missing_sequence):
    ns, state = adapter()
    tracker = ModelTracker(tmp_path / 'resume.sqlite', start=False)
    now = NOW
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    ns['datetime'] = Clock

    class Recorder:
        active_plans = tracker.active_plans

        def submit(self, signals, quotes):
            tracker.process(signals, quotes)
            return True

    plan = spec(ns)
    cursors = {}
    recorder = Recorder()

    def refresh():
        ns['record_operation_models']('指數操作計畫', [plan], object(), 5,
                                      tracker=recorder, cursors=cursors)

    tick(state, 'TMFJ6', 19990, 0)
    refresh()
    if not missing_sequence:
        tick(state, 'TMFJ6', 20000, 1)
    tick(state, 'TMFJ6', 19949, 2, sequence=3)
    now = NOW + timedelta(seconds=3, milliseconds=500)
    cursors['_record_from'] = (NOW + timedelta(seconds=3)).isoformat()
    tick(state, 'TMFJ6', 19990, 3.5)
    refresh()
    row, = tracker.records()
    assert row['狀態'] == '等待進場' and row.get('模擬進場價') is None
    assert bool(row.get('資料缺口')) == missing_sequence
    assert row['最後序號'] == 4

    now = NOW + timedelta(seconds=4)
    tick(state, 'TMFJ6', 20000, 4)
    refresh()
    row, = tracker.records()
    assert row['狀態'] == '模擬持倉'
    assert row['進場時間'] == now.isoformat()


def test_index_15_minute_model_waits_for_positive_vwap_permission_and_net_rr():
    from model_tracking import entry_economics
    ns, _ = adapter()
    ns['entry_economics'] = entry_economics
    trade = {'entry_level': 20000, 'invalidation': 19950, 'target': 20200, 'can_enter': False}
    snapshot = {'plan': {'direction': '偏多', 'trigger': '日線計畫'},
                'live_snapshot': {'contract_code': 'TMFJ6'}, 'trade_state': trade,
                'intraday_state': {'vwap': None}, 'short_wave': None}

    def specs():
        return ns['index_operation_model_specs'](snapshot, 1, 'default')

    assert not specs()
    trade['can_enter'] = True
    assert not specs()
    snapshot['intraday_state']['vwap'] = 19999
    trade['target'] = 20050
    assert not specs()
    trade['target'] = 20200
    assert specs()[0]['進場許可']


@pytest.mark.parametrize('direction,price', [('偏多', 1055), ('偏空', 945)])
def test_aggressive_index_widens_entry_zone_without_changing_other_modes(direction, price):
    ns = load_app_symbols('evaluate_trade_entry_state')
    evaluate = ns['evaluate_trade_entry_state']
    plan = {'direction': direction, 'atr': 100, 'zone_points': 20,
            'entry_level': 1000, 'invalidation': 900 if direction == '偏多' else 1100,
            'support': 800, 'resistance': 1200, 'target': 1200 if direction == '偏多' else 800}
    intra = {'vwap': 1000, 'latest': 1000}
    assert evaluate(plan, price, 0, intra, micro_plan=True)['can_enter']
    assert not evaluate(plan, price, 0, intra)['can_enter']
    assert not evaluate(plan, price, 0, intra, entry_profile='穩健（完整確認）', micro_plan=True)['can_enter']
    reverse = -150 if direction == '偏多' else 150
    assert not evaluate(plan, price, reverse, intra, micro_plan=True)['can_enter']


def test_index_entry_alert_distinguishes_live_permission_from_model_fill_and_dedupes():
    from model_tracking import entry_quality_reason
    ns, _ = adapter()
    plan = spec(ns)
    alert = load_app_symbols('render_index_entry_alert', 'parse_strategy_data_time', '_safe_number')
    toasts, captions = [], []
    alert.update(st=SimpleNamespace(session_state={}, toast=lambda text, **kw:toasts.append(text),
                                   caption=captions.append), datetime=ns['datetime'],
                 entry_quality_reason=entry_quality_reason)
    render = alert['render_index_entry_alert']
    snapshot = {'fresh': True, 'live_snapshot': {'contract_code': 'TMFJ6'},
                'live_price': 19999, 'model_specs': [plan]}
    render(snapshot, {})
    assert not toasts
    render({**snapshot, 'fresh': False, 'live_price': 20000}, {})
    assert not toasts
    snapshot['live_price'] = 20020
    render(snapshot, {})
    assert not toasts  # Beyond 0.25R.
    snapshot['live_price'] = 20000
    render(snapshot, {})
    render(snapshot, {})
    assert len(toasts) == 1 and '可進場' in toasts[0] and '可進場' in captions[-1]
    held = {plan['商品鍵']: {**plan, '狀態': '模擬持倉', '交易ID': 'new-fill',
                         '模擬進場價': 20001., '進場時間': NOW.isoformat()}}
    render(snapshot, held)
    render(snapshot, held)
    assert len(toasts) == 2 and '已進場' in toasts[-1] and '模擬' in toasts[-1]


def lifecycle_adapter(tmp_path):
    from model_tracking import plan_id
    ns, state = adapter()
    clock = [0]
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = NOW + timedelta(seconds=clock[0])
            return value.astimezone(tz) if tz else value.replace(tzinfo=None)
    helpers = load_app_symbols('prepare_short_wave_spec', 'short_wave_reversal', 'SHORT_WAVE_REVERSAL_ATR',
                               '_safe_number')
    ns.update(helpers, datetime=Clock, model_plan_id=plan_id)
    tracker = ModelTracker(tmp_path / 'short.sqlite', start=False)
    def submit_confirmed(signals, quotes):
        receipt = Future()
        receipt.set_result(tracker.process(signals, quotes))
        return receipt
    tracker.submit_confirmed = submit_confirmed
    cursor = {}
    def evaluate(second, direction='偏多', price=41253, enabled=True, rr_ready=True):
        clock[0] = second
        draft = spec(ns, direction=direction, kind='短波5分K')
        draft.update(策略版本='V1.2-plan-short-test', 進場價=41254 if direction == '偏多' else 41230,
                     停損價=41220 if direction == '偏多' else 41256,
                     目標價=41334 if direction == '偏多' else 41150, 進場許可=rr_ready)
        snapshot = {'fresh': True, 'live_snapshot': {'contract_code': 'TMFJ6'}, 'live_price': price,
                    'short_wave_direction': direction,
                    'hourly': {'direction': direction},
                    'intraday_state': {'is_up_bar': direction == '偏多', 'is_down_bar': direction == '偏空'},
                    'short_wave': {'atr': 50., 'ema_slow': 41251., 'ema_fast': 41251., 'previous_high': 41272., 'previous_low': 41231.}}
        ns['record_operation_models']('指數操作計畫', [draft], object(), 1, tracker=tracker,
                                      cursors=cursor, short_context=snapshot, record_enabled=enabled)
        return snapshot
    return tracker, state, evaluate


def test_short_wave_freezes_pending_direction_and_cancels_only_confirmed_reversal(tmp_path):
    tracker, state, evaluate = lifecycle_adapter(tmp_path)
    tick(state, 'TMFJ6', 41253, 0)
    evaluate(0)
    before = tracker.records()[0]
    assert before['狀態'] == '等待進場' and before['進場價'] == 41254
    tick(state, 'TMFJ6', 41245, 1)
    assert '等待' in evaluate(1, '偏空', 41245)['short_wave_permission']
    after = tracker.records()[0]
    assert after['原始計畫ID'] == before['原始計畫ID'] and after['方向'] == '偏多'
    tick(state, 'TMFJ6', 41230, 2)
    evaluate(2, '偏空', 41230)
    assert tracker.records()[0]['狀態'] == '訊號失效'
    assert '反向突破' in tracker.records()[0]['訊號失效原因']
    tick(state, 'TMFJ6', 41230, 3)
    evaluate(3, '偏空', 41230)
    rows = tracker.records()
    assert len(rows) == 2 and {row['方向'] for row in rows} == {'偏多', '偏空'}
    assert len({row['原始計畫ID'] for row in rows}) == 2


def test_short_wave_tracks_buffered_touch_and_exit_and_uses_one_id(tmp_path):
    from model_tracking import short_wave_operability
    tracker, state, evaluate = lifecycle_adapter(tmp_path)
    tick(state, 'TMFJ6', 41254, 0)
    evaluate(.5, price=41254)
    assert tracker.records()[0]['狀態'] == '等待進場'  # A pre-publication tick cannot enter.
    tick(state, 'TMFJ6', 41254, 1)
    tick(state, 'TMFJ6', 41245, 2)
    tick(state, 'TMFJ6', 41219, 3)
    evaluate(3, '偏空', 41219)
    row = tracker.records()[0]
    assert row['出場原因'] == '停損' and row['提醒觸發價'] == 41254
    assert row['提醒觸發時間'] == row['進場時間']
    assert row['發布至提醒秒數'] == .5 and row['提醒後有效秒數'] == 1.
    assert row['手動進場檢查'] == {'2': '失效', '3': '失效', '5': '失效', '10': '失效'}
    summary = tracker.short_wave_summary('TMFJ6|短波5分K', NOW.date().isoformat())
    assert summary['recent'][0]['原始計畫ID'] == row['原始計畫ID']
    assert summary['confirmed'] == summary['valid'] == 1 and not summary['open']
    metrics, reasons = short_wave_operability([row])
    assert metrics['提醒與進場對應率(%)'] == 100 and metrics['3秒有效率(%)'] == 0 and reasons


def test_short_wave_chase_pause_and_reconnect_do_not_create_reminders(tmp_path):
    tracker, state, evaluate = lifecycle_adapter(tmp_path)
    tick(state, 'TMFJ6', 41253, 0)
    evaluate(0)
    tick(state, 'TMFJ6', 41275, 1)
    evaluate(1, price=41275)
    assert not tracker.records()[0].get('提醒觸發時間')
    tick(state, 'TMFJ6', 41254, 2)
    evaluate(2, price=41254, enabled=False)
    assert tracker.records()[0]['狀態'] == '訊號失效'
    assert not tracker.records()[0].get('模擬進場價')
    tick(state, 'TMFJ6', 41253, 3)
    evaluate(3)
    tick(state, 'TMFJ6', 41254, 4, epoch='reconnected:1')
    evaluate(4, price=41254)
    assert all(not row.get('提醒觸發時間') for row in tracker.records())


def test_short_wave_operability_uses_observed_checkpoints_and_leaves_gaps_unknown():
    from model_tracking import short_wave_observe
    ns, _ = adapter()
    draft = spec(ns, kind='短波5分K')
    row = {**draft, '原始計畫ID': 'one', '提醒觸發時間': NOW.isoformat()}
    allowed = {'進場許可': True, '有效': True, '短波許可計畫ID': 'one'}
    for second in (3, 5):
        short_wave_observe(row, allowed, pd.Timestamp(NOW + timedelta(seconds=second)), 20000)
    short_wave_observe(row, {**allowed, '有效': False}, pd.Timestamp(NOW + timedelta(seconds=6)), None)
    assert row['手動進場檢查'] == {'3': '仍有效', '5': '仍有效', '10': '待確認'}
    assert '提醒後有效秒數' not in row


def test_short_wave_same_direction_requires_signal_reset(tmp_path):
    tracker, state, evaluate = lifecycle_adapter(tmp_path)
    tick(state, 'TMFJ6', 41253, 0)
    evaluate(0)
    tick(state, 'TMFJ6', 41254, 1)
    evaluate(1, price=41254)
    tick(state, 'TMFJ6', 41335, 2)
    evaluate(2, price=41335)
    assert tracker.records()[0]['狀態'] == '已平倉'
    tick(state, 'TMFJ6', 41255, 3)
    assert '等待原訊號解除' in evaluate(3, price=41255)['short_wave_permission']
    assert len(tracker.records()) == 1
    tick(state, 'TMFJ6', 41253, 4)
    evaluate(4)
    assert len(tracker.records()) == 2
    assert len({row['原始計畫ID'] for row in tracker.records()}) == 2


def test_short_wave_operability_export_keeps_original_event_and_plan_sheets(tmp_path):
    from openpyxl import load_workbook
    tracker, state, evaluate = lifecycle_adapter(tmp_path)
    tick(state, 'TMFJ6', 41253, 0)
    evaluate(0)
    tick(state, 'TMFJ6', 41254, 1)
    evaluate(1, price=41254)
    book = load_workbook(io.BytesIO(excel_report(tracker.records())), read_only=True)
    assert {'短波可操作性', '事件', '原始計畫'}.issubset(book.sheetnames)
    assert len(list(book['事件'].values)) > 1


def test_short_wave_ema_aligned_pullback_brings_trigger_closer():
    import threading

    ns = load_app_symbols('get_cached_short_wave_plan')
    cache, lock = {'short_wave': {}}, threading.Lock()
    ns['get_shared_market_data_cache'] = lambda: (cache, lock)
    for direction, sign in [('偏多', 1), ('偏空', -1)]:
        plan = {'entry': 1000, 'stop': 1000 - sign * 30, 'target': 1000 + sign * 60,
                'ema_fast': 1000 - sign * 15, 'ema_slow': 1000 - sign * 20,
                'atr': 60, 'risk': 30, 'latest': 1000 - sign * 8, 'momentum_ready': False}
        ns['calculate_short_wave_plan'] = lambda *a, **k: dict(plan)
        out = ns['get_cached_short_wave_plan'](object(), direction, precise=True)
        assert out['entry'] == 1000 - sign * 9 and out['momentum_ready']
        assert abs(out['entry'] - out['stop']) == 30 and out['target'] == plan['target']
        plan['ema_slow'] = plan['ema_fast'] + sign
        out = ns['get_cached_short_wave_plan'](object(), direction, max_age_seconds=-1, precise=True)
        assert out['entry'] == 1000 and not out['momentum_ready']
        out = ns['get_cached_short_wave_plan'](object(), direction, precise=False)
        assert out['entry'] == 1000


def test_short_wave_compact_summary_colors_the_signed_distance():
    from types import SimpleNamespace

    ns = load_app_symbols('render_short_wave_status', '_safe_number', '_as_float')
    lines = []
    ns['st'] = SimpleNamespace(session_state={}, markdown=lambda value, **kw: lines.append(value))
    row = {'代碼': 'TMFL6', '原始計畫ID': 'id' * 32, '方向': '偏空', '短波鎖定': True,
           '進場價': 39059, '狀態': '等待進場'}
    for price, delta, color in [(39089, '+30', '#ff7373'), (39029, '-30', '#55d6a8')]:
        # For the crossed sample, return no additional quality warning.
        ns['entry_quality_reason'] = lambda *a: ''
        ns['render_short_wave_status']({'confirmed': 1}, {'fresh': True, 'live_price': price}, row)
        assert '沿用' in lines[-1] and '今日模型' in lines[-1] and '待進場 39,059' in lines[-1]
        assert f"color:{color}'>{delta}</strong>" in lines[-1]


def test_short_wave_replans_after_new_completed_structure():
    ns = load_app_symbols('prepare_short_wave_spec', '_safe_number')
    previous = dict(contract='TMF', day='2026-12-11', direction='偏多', entry=36590,
                    terminal='2026-12-11T10:01:00+08:00')
    cursors = {'_short_wave_direction': previous}
    snapshot = dict(fresh=True, live_price=36900, live_snapshot={'contract_code': 'TMF'},
                    short_wave_direction='偏多', short_wave_trading_day=previous['day'],
                    short_wave={'completed_bar_end': '2026-12-11T10:00:00'})
    draft = dict(計畫類型='短波5分K', 進場許可=True, 進場價=36895, 策略版本='V1.2')
    prepare = ns['prepare_short_wave_spec']
    assert prepare([draft], [], snapshot, cursors, True) is None
    snapshot['short_wave']['completed_bar_end'] = '2026-12-11T10:05:00'
    assert prepare([{**draft, '進場價': 36590}], [], snapshot, cursors, True) is None
    assert prepare([{**draft, '進場許可': False}], [], snapshot, cursors, True) is None
    assert prepare([draft], [], snapshot, cursors, True)['策略版本'].endswith('短波鎖定4')


def test_index_three_independent_positions_one_tmf_stream(tmp_path):
    from model_tracking import entry_economics
    ns, state = adapter()
    ns['entry_economics'] = entry_economics
    tracker = ModelTracker(tmp_path / 'parallel.sqlite', start=False)

    class Recorder:
        active_plans = tracker.active_plans

        def submit(self, signals, quotes):
            tracker.process(signals, quotes)
            return True

    snapshot = dict(fresh=True, plan=dict(direction='偏多', trigger='日線計畫'),
                    live_snapshot=dict(contract_code='TMFJ6'),
                    trade_state=dict(can_enter=True, entry_level=20000, invalidation=19950, target=20200),
                    intraday_state=dict(vwap=19990), short_wave_direction='偏多',
                    short_wave=dict(entry=20000, stop=19950, target=20100, trigger='突破', momentum_ready=True),
                    hourly=dict(direction='偏多', entry=20000, stop=19950, target=20150,
                                source_time=NOW, ema=19995))
    def plans(**patch):
        return ns['index_timeframe_specs']({**snapshot, **patch}, 1, 'default', DEFAULT_COSTS, 'v')

    assert len(plans()) == 3
    for patch in [dict(fresh=False), dict(hourly=None), dict(hourly={'direction': '盤整'}),
                  dict(hourly=dict(snapshot['hourly'], source_time=NOW-timedelta(hours=1))),
                  dict(hourly=dict(snapshot['hourly'], target=20001))]:
        assert plans(**patch) == plans()[:2]
    cursors = {'_record_from': (NOW-timedelta(seconds=5)).isoformat()}
    def refresh():
        ns['record_operation_models']('指數操作計畫', plans(), object(), 5, tracker=Recorder(), cursors=cursors)

    tick(state, 'TMFJ6', 19999, -3)
    refresh()
    tick(state, 'TMFJ6', 20000, -2)
    refresh()
    refresh()
    rows = tracker.records()
    assert len(rows) == len({r['交易ID'] for r in rows}) == 3
    assert all(r['狀態'] == '模擬持倉' for r in rows)
    tick(state, 'TMFJ6', 20100, -1)
    refresh()
    assert {r['計畫類型']: r['狀態'] for r in tracker.records()} == {
        '短波5分K': '已平倉', '日線／15分K': '模擬持倉', '日線／60分K': '模擬持倉'}
