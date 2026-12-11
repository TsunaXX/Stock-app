import queue
import sqlite3
import threading
from datetime import timedelta

import pytest

from market_automation import IntradayBackground
from model_tracking import ModelTracker
from test_core_calculations import load_app_symbols
from test_model_database_locking import wait_for
from test_model_holding_handoff import harness, own
from test_model_tracking import quote, signal
from test_operation_model_tracking import adapter, sample, spec, tick


def test_receipt_waits_for_real_database_commit_and_replays_in_order(tmp_path):
    tracker = ModelTracker(tmp_path / 'wait.sqlite', start=False)
    baseline = ModelTracker(tmp_path / 'baseline.sqlite', start=False)
    tracker.queue = queue.Queue(maxsize=1)
    tracker.db = lambda: sqlite3.connect(tracker.path, timeout=.02)
    enter = ([signal()], {'股票|2330': quote(100, 序號=1)})
    leave = ([], {'股票|2330': quote(111, 1, 序號=2)})
    baseline.process(*enter)
    baseline.process(*leave)
    blocker = tracker.db()
    blocker.execute('BEGIN IMMEDIATE')
    tracker.thread = threading.Thread(target=tracker.run, daemon=True)
    tracker.thread.start()
    try:
        first = tracker.submit_confirmed(*enter)
        wait_for(lambda: '最近 SQLite 鎖定' in tracker.health)
        next_receipt = tracker.submit_confirmed(*leave)
        assert first is not None and next_receipt is not None
        assert tracker.submit_confirmed(*leave) is None
        assert not first.done() and not next_receipt.done() and not tracker.overloaded
        assert not tracker.records()
        blocker.rollback()
        assert first.result(timeout=5) and next_receipt.result(timeout=5)
        actual, = tracker.records()
        expected, = baseline.records()
        keys = ('狀態', '模擬進場價', '模擬出場價', '模擬損益', '資料缺口', '事件')
        assert {key: actual[key] for key in keys} == {key: expected[key] for key in keys}
        assert not actual['資料缺口']
    finally:
        blocker.rollback()
        blocker.close()
        tracker.close()


def test_same_index_scope_survives_timer_and_manual_refresh_reconfiguration():
    worker = IntradayBackground.__new__(IntradayBackground)
    worker.lock, worker.wake, worker.jobs = threading.RLock(), threading.Event(), {}
    releases = []
    for generation in (1, 2, 3):
        worker.configure('index_plan', (generation, 2), {}, 2, lambda x: (x, 0),
                         lambda: True, lambda generation=generation: releases.append(generation),
                         resource='same-broker-session')
    assert releases == []
    worker.remove('index_plan')
    assert releases == [3]


@pytest.mark.parametrize('sequence, expected_gap', [(2, False), (3, True)])
def test_hidden_index_position_preserves_true_gap_and_does_not_fill_waiting(tmp_path, sequence, expected_gap):
    operation, state = adapter()
    ns, worker, tracker, api, now, unsubscribed = harness(tmp_path, state, operation)
    helper = load_app_symbols('update_index_held_evidence')['update_index_held_evidence']
    # Inject the same subscribed API/clock as the existing handoff tests.
    helper.__globals__.update({key: value for key, value in ns.items()})
    plan = spec(operation)
    state['strategy_stream_scopes'].clear()
    scope = 'index_stable'
    own(state, scope, ['TMFJ6'])
    state['aliases']['TMFJ6'] = 'TMF202610'
    tick(state, 'TMF202610', 20000., 0, epoch='api:0:1')
    signals, quotes = sample(operation, [plan], 0)
    tracker.process(signals, quotes)
    entered, = tracker.records()
    assert entered['狀態'] == '模擬持倉'
    waiting = {**signals[0], '策略版本': 'waiting', '進場價': 20201., '目標價': 20400.}
    tracker.process([waiting], {})
    assert len(tracker.records()) == 2
    now[0] += timedelta(seconds=2)
    tick(state, 'TMF202610', 20201., 2, sequence=sequence, epoch='api:0:1')
    cursors = {}
    assert helper(tracker, api, state, scope, [], cursors) == 1
    assert helper(tracker, api, state, scope, [], cursors) == 0  # Uncommitted: no duplicate.
    signals, quotes, receipt = tracker.queue.get_nowait()
    assert not signals and next(iter(quotes.values()))['僅追蹤持倉'] == (entered['交易ID'],)
    tracker.process(signals, quotes)
    receipt.set_result(True)
    assert helper(tracker, api, state, scope, [], cursors) == 0
    assert 'TMFJ6' in unsubscribed  # Last held position has now ended.
    rows = {row['交易ID']: row for row in tracker.records()}
    assert rows[entered['交易ID']]['狀態'] == '已平倉'
    assert rows[entered['交易ID']]['資料缺口'] is expected_gap
    assert any('佇列缺漏' in event.get('原因', '') for event in rows[entered['交易ID']]['事件']) is expected_gap
    assert all(row.get('模擬進場價') is None for key, row in rows.items() if key != entered['交易ID'])


def test_nonreplay_overflow_does_not_create_gap_on_unrelated_contract(tmp_path):
    tracker = ModelTracker(tmp_path / 'scoped.sqlite', start=False)
    tracker.process([signal(), signal(商品鍵='2317', 代碼='2317')],
                    {'股票|2330': quote(100), '股票|2317': quote(100)})
    tracker.queue = queue.Queue(maxsize=1)
    assert tracker.submit([], {'股票|2330': quote(101, 1)})
    assert not tracker.submit([], {'股票|2330': quote(102, 2)})
    tracker.process(*tracker.queue.get_nowait())
    rows = {row['商品鍵']: row for row in tracker.records()}
    assert rows['2330']['資料缺口']
    assert not rows['2317']['資料缺口']


def test_index_producer_uses_committed_cursor_not_queued_cursor(tmp_path):
    ns, state = adapter()
    tracker = ModelTracker(tmp_path / 'position-cursor.sqlite', start=False)
    plan = spec(ns)
    api, cursors = object(), {}
    tick(state, 'TMFJ6', 20000., 0)
    record = ns['record_operation_models']
    record('指數操作計畫', [plan], api, 2, tracker=tracker, cursors=cursors)
    assert plan['商品鍵'] not in cursors
    record('指數操作計畫', [plan], api, 2, tracker=tracker, cursors=cursors)
    assert tracker.queue.qsize() == 1
    signals, quotes, receipt = tracker.queue.get_nowait()
    receipt.set_result(tracker.process(signals, quotes))
    record('指數操作計畫', [plan], api, 2, tracker=tracker, cursors=cursors)
    assert cursors[plan['商品鍵']]['sequence'] == 1
    assert len(tracker.records()) == 1
