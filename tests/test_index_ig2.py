import pytest

import index_policy as policy
from model_tracking import ModelTracker, new_trade, short_wave_operability, trade_id
from test_index_policy import plan
from test_short_wave_v4 import at, step


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('kind', policy.KINDS)
def test_extension_and_countertrend_require_ordered_prints(sign, kind):
    draft = plan(kind, sign, aligned=True)
    policy.attach([draft], dict(live_price=40000, short_wave=dict(
        ema_fast=40000-sign*125, atr=100)), policy.current())
    assert draft['條件快照']['延伸']
    row = new_trade(draft)
    for n, d in enumerate([1, 2, 0, 3, 2], 1):
        row = step(row, n, 40000+sign*d)
        assert row['狀態'] == '等待進場'
    assert step(row, 6, 40000+sign*3)['狀態'] == '模擬持倉'
    row = new_trade(plan(kind, sign, reverse=True))
    for n, d in enumerate([1, 0, 2, 2], 1):
        row = step(row, n, 40000+sign*d)
        assert row['狀態'] == '等待進場'
    assert step(row, 5, 40000+sign*3)['狀態'] == '模擬持倉'


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('kind', policy.KINDS)
def test_fast_failure_old_policy_and_cost_floor(sign, kind):
    row = step(new_trade(plan(kind, sign, aligned=True)), 1, 40000)
    delay = policy.current()['failure_seconds'][policy.KINDS.index(kind)]//3
    for n in range(10, delay, 10):
        row = step(row, n, 40000)
    row = step(row, delay+1, 40000-sign*36)
    assert row['狀態'] == '模擬持倉'
    old = dict(row, 條件快照={'指數規則': dict(policy.current(), revision=1)})
    assert step(old, delay+2, 40000-sign*37)['狀態'] == '模擬持倉'
    assert step(row, delay+2, 40000-sign*37)['出場原因'] == '突破失敗'
    weak = new_trade(plan(kind, sign))
    for n, d in enumerate((1, 0, 1), 1):
        weak = step(weak, n, 40000+sign*d)
    weak = step(weak, 4, 40000+sign*50)
    assert sign*(weak['保利價']-weak['模擬進場價']) > 0


@pytest.mark.parametrize('kind,minutes', list(zip(policy.KINDS[1:], (15, 60))))
def test_replacement_only_after_new_completed_bar(tmp_path, kind, minutes):
    tracker = ModelTracker(tmp_path/'new.db', start=False)
    draft = dict(plan(kind, 1), 進場許可=True)
    failed = step(new_trade(draft), 1, 39800)
    with tracker.write_db() as db:
        tracker.store(db, failed)
    draft['條件快照']['結構時間'] = at(0)
    tracker.process([dict(draft, 來源時間=at(10))], {})
    assert len(tracker.records()) == 1
    end = minutes*60
    draft['條件快照']['結構時間'] = at(end)
    draft['來源時間'] = at(end+1)
    tracker.process([draft], {})
    tracker.process([draft], {})
    assert len(tracker.records()) == 2
    row, = [x for x in tracker.records() if x.get('重擬有效期')]
    assert row['交易ID'] == trade_id(row) != failed['交易ID']
    assert step(row, 2*end, 40000)['狀態'] == '訊號失效'
    held = step(row, end+2, 40000)
    assert step(held, 2*end+1, 40301)['狀態'] == '已平倉'


@pytest.mark.parametrize('sign', [1, -1])
def test_loss_guard_preserves_new_breakout(tmp_path, sign):
    tracker = ModelTracker(tmp_path/'guard.db', start=False)
    for n in (0, 100):
        draft = dict(plan(policy.KINDS[0], sign, aligned=True, settings=dict(policy.current(), revision=2)), 計畫發布時間=at(n), 來源時間=at(n))
        held = step(new_trade(draft), n+1, 40000)
        closed = step(held, n+2, 40000-sign*101)
        with tracker.write_db() as db:
            tracker.store(db, closed)
    tracker.process([dict(draft, 計畫發布時間=at(300), 來源時間=at(300))], {})
    row, = [x for x in tracker.records() if x['狀態']=='等待進場']
    assert row['連敗重驗'] == 0 and abs(row['追價界線']-40000) <= 99*.25
    row = step(row, 301, 40000+sign)
    assert row['狀態'] == '等待進場'
    assert step(row, 302, 40000+sign*2)['狀態'] == '模擬持倉'


def test_manual_metrics_exclude_gap_and_unconfirmed():
    row = step(new_trade(plan(policy.KINDS[0], 1, aligned=True)), 1, 40000)
    for n in (3, 4, 6, 7):
        row = step(row, n, 40000+n if n < 7 else 40300)
    valid = dict(row, 同步確認=True)
    metrics, _ = short_wave_operability([row, valid, dict(valid, 資料缺口=True)])
    assert metrics['即時樣本'] == 1
    for seconds in (2, 3, 5):
        assert metrics[f'延遲{seconds}秒同出場勝率(%)'] == 100
        assert metrics[f'四版延遲{seconds}秒樣本'] == 1


def test_pending_quiet_tick_is_not_a_fill_or_disconnect():
    row = step(new_trade(plan(policy.KINDS[1], 1)), 1, 39990)
    from model_tracking import advance
    quote = dict(來源時間=at(1), 交易日=row['交易日'], 有效=False, 等待微台成交=True,
                 價格=39990, 串流識別='stream', 序號=1)
    row = advance(row, quote)
    assert not row['資料缺口'] and row['狀態'] == '等待進場'
    assert advance(row, dict(quote, 等待微台成交=False))['資料缺口']


def test_contract_lookup_miss_keeps_the_existing_scope():
    from types import SimpleNamespace
    from test_index_background import harness, wait_result
    ns, worker, session, state, seed, price, *_, subscriptions = harness()
    try:
        ns['index_operation_snapshot'](seed, .02)
        wait_result(worker, 'index_plan')
        scope = next(iter(subscriptions))
        state['strategy_stream_scopes'] = {scope: {'TMFA7'}}
        state['subscriptions'] = {'TMFA7': {'contract': SimpleNamespace(code='TMFA7')}}
        ns['get_near_futures_contract'] = lambda *a: None
        price[0] += 1
        wait_result(worker, 'index_plan', lambda r: r['rows'].get('live_price') == price[0])
        assert 'TMFA7' in subscriptions[scope]
    finally:
        worker.close()


@pytest.mark.parametrize('sign', [1, -1])
def test_early_notice_once_before_entry(sign):
    from types import SimpleNamespace
    from test_core_calculations import load_app_symbols
    ns = load_app_symbols('render_short_wave_status', '_safe_number', '_as_float')
    messages = []
    ns['st'] = SimpleNamespace(session_state={}, toast=lambda msg, icon: messages.append(msg),
                               markdown=lambda *args, **kwargs: None)
    row = dict(new_trade(plan(policy.KINDS[0], sign, aligned=True)), 追價界線=40000+sign*12)
    for delta in (15, 5, 1):
        ns['render_short_wave_status']({}, {'fresh': True, 'live_price': 40000-sign*delta}, row)
    assert len(messages) == 1 and '追至' in messages[0] and '等確認' in messages[0]
    assert not row.get('提醒觸發時間')


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('kind', policy.KINDS)
def test_fading_print_waits_but_advancing_breakout_is_immediate(sign, kind):
    spec = plan(kind, sign, aligned=True)
    row = step(new_trade(spec), 1, 40000+sign*30)
    assert not row.get('模擬進場價')
    row = step(row, 2, 40000+sign*2)
    if kind == policy.KINDS[0]:
        assert row['最後進場等待原因'] == '等回測'  # 0.25R chase lock still takes precedence.
        assert not step(row, 3, 40000+sign*3).get('模擬進場價')
    else:
        assert row['最後進場等待原因'] == '等止穩'
        assert step(row, 3, 40000+sign*3).get('模擬進場價')
    row = step(new_trade(spec), 1, 40000-sign)
    assert step(row, 2, 40000+sign).get('模擬進場價')
