from datetime import timedelta

import pandas as pd
import pytest

from model_tracking import advance, new_trade
from test_core_calculations import load_app_symbols
from test_operation_model_tracking import NOW, adapter, tick
from test_short_wave_v4 import draft, step, at


@pytest.mark.parametrize('sign', [1, -1])
def test_held_wave_matches_visible_ema_and_exit(sign):
    ns, state = adapter()
    held = load_app_symbols('held_model_quotes')['held_model_quotes']
    held.__globals__.update(ns)
    row = step(new_trade(dict(draft(sign), 短波管理=True, 短波EMA5=40000 - sign * 10,
                             觸發商品='TMFJ6', 指標快照={}, 條件快照={})), 1, 40000)
    for sec in (31, 61, 91):
        row = step(row, sec, 40000 + sign * 35)
    index = pd.date_range(end=NOW.replace(tzinfo=None), periods=155, freq='min')
    data = pd.DataFrame({'Close': 40000 + sign * 14.}, index=index)
    state['strategy_histories'] = {('TMFJ6', 'futures', NOW.date(), 'day'): {'data': data}}
    tick(state, 'TMFJ6', 40000 + sign * 5, 121, sequence=5, epoch='stream')
    now = NOW + timedelta(seconds=121)
    active = {**row, '新訊號': False, '進場許可': True, '短波EMA5': 40000 + sign * 10}
    _, visible = ns['operation_model_samples']([active], object(), 5, now_value=now, after={})
    hidden = held({row['交易ID']:row}, state, object(), False, at(0)[:10], now, {})
    for quotes in (hidden, visible):
        q = next(iter(quotes.values()))
        sample = {**q, **q['成交證據'][-1]}
        assert sample['短波EMA5'] == 40000 + sign * 11
        result = advance(row, sample)
        assert result['出場原因'].endswith('EMA5') and not result['資料缺口']
    assert not next(iter(hidden.values()))['進場許可']


def test_no_cached_minutes_never_reuses_published_ema():
    from short_wave_v4 import apply_evidence_ema
    import threading
    evidence = [dict(有效=True, 價格=40000, 來源時間=at(121), 短波EMA5=39990)]
    apply_evidence_ema({'lock':threading.Lock()}, 'TMFJ6', evidence)
    assert evidence[0]['短波EMA5'] is None


def test_futures_handoff_uses_retained_alias_and_ordered_ticks(tmp_path):
    from test_model_holding_handoff import harness, own
    from test_model_tracking import signal
    _, state = adapter()
    ns, worker, tracker, api, now, unsubscribed = harness(tmp_path, state)
    state['strategy_stream_scopes'].clear()
    own(state, 'futures', ['TMFJ6'])
    state['aliases']['TMFJ6'] = 'TMF202610'
    tick(state, 'TMF202610', 100., 0)
    key = 'TMF:202610'
    plan = signal(市場='期貨', 商品鍵=key, 交易日=at(0)[:10], 來源時間=at(0),
                  觸發商品='TMFJ6', 期交稅率=.00002, 乘數=10, 計畫來源='股期戰略室')
    tracker.process([plan], {'期貨|' + key: {**state['model_tick_buffers']['TMF202610'][-1], '交易日':at(0)[:10]}})
    ns['retain_open_model_positions'](api, '股期戰略室', futures=True)
    ns['sync_strategy_stream_scope'](api, [], 'futures')
    assert not unsubscribed and len(worker.jobs) == 1
    tick(state, 'TMF202610', 110., 1)
    tick(state, 'TMF202610', 94., 2)
    now[0] += timedelta(seconds=2)
    job = next(iter(worker.jobs.values()))
    assert job['update']({}) == ({}, 1)
    signals, quotes, *receipts = tracker.queue.get_nowait()
    assert not signals
    tracker.process(signals, quotes)
    if receipts:
        receipts[0].set_result(True)
    assert tracker.records()[0]['出場原因'] == '停利'
    job['update']({})
    assert unsubscribed == ['TMFJ6']


def test_health_quiet_market_does_not_create_requests():
    from monitoring import snapshot, repair_subscriptions
    from types import SimpleNamespace
    import threading
    state = dict(lock=threading.RLock(), subscriptions={'TMF':dict(contract='TMF',status='active')},
                 strategy_stream_scopes={'index_1':{'TMF'}},
                 model_tick_buffers={'TMF':[{'來源時間':at(0)}]})
    check = lambda *args: True
    assert '正常' in snapshot(state,None,None,check,NOW)[0]
    assert '30秒' in snapshot(state,None,None,check,NOW+timedelta(seconds=31))[0]
    assert '休市' in snapshot(state,None,None,lambda *a:False,NOW)[0]
    repairs = []
    pool = SimpleNamespace(poll=lambda key, job, interval: job())
    def repair():
        repair_subscriptions(state, None, lambda:pool, lambda api, code:repairs.append(code), check)
    repair()
    assert not repairs
    state['subscriptions']['TMF']['status']='error'
    repair()
    assert repairs == ['TMF']
    state['connection_down']=True
    repair()
    assert repairs == ['TMF'] and '中斷' in snapshot(state,None,None,check,NOW)[0]


def test_worker_restart_only_when_stopped():
    import threading
    from market_automation import IntradayBackground
    from monitoring import job_health
    worker = IntradayBackground(lambda:True)
    worker.close()
    worker.thread.join(2)
    assert not worker.thread.is_alive()
    worker.closed = False
    ran = threading.Event()
    try:
        worker.configure('stock', 1, {}, 5, lambda seed:(ran.set() or seed,1),
                         lambda:True, lambda:None)
        job_health(worker,0)
        restarted = worker.thread
        assert ran.wait(2)
        job_health(worker,0)
        assert worker.thread is restarted
    finally:
        worker.close()


def test_concurrent_confirmed_positions_keep_first_evidence(tmp_path):
    from model_tracking import ModelTracker, trade_display
    tracker = ModelTracker(tmp_path / 'duplicate.sqlite', start=False)
    kept = step(new_trade(draft()), 1, 40000)
    later = step(new_trade(draft(-1, published=2)), 3, 40000)
    tracker.merge_synced_rows([later, kept])
    for seq in (2, 3):
        tracker.process([], {'期貨|TMFJ6|短波5分K': dict(來源時間=at(seq+3), 交易日=at(0)[:10],
                        有效=True, 串流識別='stream', 序號=seq, 價格=40000, 進場許可=False)})
    rows = {r['交易ID']:r for r in tracker.records()}
    isolated = rows[later['交易ID']]
    assert rows[kept['交易ID']]['狀態'] == '模擬持倉'
    assert isolated['重複持倉隔離'] == kept['交易ID']
    assert isolated['事件'][:-1] == later['事件'] and isolated.get('模擬損益') is None
    assert trade_display(isolated)['交易狀態'] == '重複持倉已隔離'
    assert tracker.health['重複持倉隔離'] == 1


def test_status_nonblocking_and_feature_rollback(tmp_path, monkeypatch):
    import monitoring
    import threading
    from model_tracking import ModelTracker
    tracker = ModelTracker(tmp_path / 'receipt.sqlite', start=False)
    tracker.synced_at = '2026/12/11 15:13:02'
    tracker.status = '尚有 2 筆待同步'
    state = dict(lock=threading.Lock())
    with state['lock']:
        lines = monitoring.snapshot(state, None, tracker, lambda *a:True, NOW)
    assert lines[0] == '行情檢查中'
    assert '尚有 2 筆待同步' in lines[-1] and '15:13:02' in lines[-1]
    monkeypatch.setattr(monitoring, '_DISABLED', {'evidence'})
    cursors = {}
    monitoring.submit_batch(tracker, [], {'股票|2330':{}}, cursors, {'stock':1})
    assert cursors == {'stock':1} and len(tracker.queue.get_nowait()) == 2
    monitoring.submit_batch(tracker, [], {'期貨|TMF':{}}, cursors, {'index':1}, index=True)
    assert not monitoring.ready(cursors) and 'index' not in cursors
    tracker.queue.get_nowait()[2].set_result(True)
    assert monitoring.ready(cursors) and cursors['index'] == 1


def test_previous_wave_module_does_not_supply_obsolete_ema(monkeypatch):
    import short_wave_v4
    monkeypatch.delattr(short_wave_v4, 'apply_evidence_ema')
    ns, state = adapter()
    tick(state, 'TMFJ6', 40000, 0)
    spec = dict(draft(), 新訊號=False, 短波管理=True, 短波EMA5=39990, 觸發商品='TMFJ6',
                指標快照={}, 條件快照={}, 進場許可=False)
    _, quotes = ns['operation_model_samples']([spec], object(), 5, now_value=NOW, after={})
    assert next(iter(quotes.values()))['成交證據'][-1]['短波EMA5'] is None
