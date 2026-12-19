from unittest.mock import Mock, patch

import pandas as pd
import pytest

from model_tracking import ModelTracker, advance
from test_stock_gap_recovery import futures_fixture


def night():
    holding, terminal, raw = futures_fixture(source='指數操作計畫')
    holding['前次累計成交量'] = 100
    middle = dict(terminal, 來源時間='2026-10-09T00:00:00+08:00', 序號=2, 價格=104,
                  期貨成交量=[3, 103], 微台成交量=[3, 103])
    terminal['微台成交量'] = terminal['期貨成交量']
    return holding, middle, terminal, raw


@pytest.mark.parametrize('changes,expected', [
    ({}, False), ({'序號': 2}, True), ({'串流識別': 'api:1:2'}, True),
    ({'期貨成交量': [3, 104]}, True), ({'歷史逐筆契約': 'TMFK6'}, True),
    ({'來源時間': '2026-10-09T00:01:00+08:00'}, True)])
def test_buffer_roll_requires_proof(changes, expected):
    holding, middle, _, _ = night()
    middle.update(序號=1, 串流識別='api:0:2')
    result = advance(holding, {**middle, **changes})
    assert result['資料缺口'] is expected
    assert bool(result.get('緩衝銜接時間')) != expected


@pytest.mark.parametrize('missing', [False, True])
def test_delayed_close_replayed_before_history(tmp_path, missing):
    holding, middle, terminal, raw = night()
    tracker = ModelTracker(tmp_path / 'night.db', start=False)
    with tracker.write_db() as db:
        tracker.store(db, holding)
    tracker.mark_gaps()
    interrupted, = tracker.records()
    assert interrupted['資料缺口']
    ticks = [terminal] if missing else [middle, terminal]
    key = '期貨|' + holding['商品鍵']
    tracker.process([], {key: dict(terminal, 成交證據=ticks)})
    original, = tracker.records()
    assert original['狀態'] == '已平倉' and original['資料缺口']
    fetch = Mock(return_value=raw)
    with patch('model_tracking.datetime') as dt:
        dt.now.return_value = pd.Timestamp('2026-10-09T00:01:00+08:00')
        tracker._repair_one_stock_gap(fetch, '期貨')
        tracker._repair_one_stock_gap(fetch, '期貨')
    result, = tracker.records()
    assert not result['資料缺口']
    assert fetch.call_count == int(missing)
    assert result['成交缺口回補']['來源'] == ('Shioaji歷史逐筆' if missing else 'Shioaji串流逐筆')
    for field in ('交易ID', '模擬損益', '結案時間', '事件'):
        assert result[field] == original[field]


def test_no_terminal_never_fetches_or_creates_an_exit(tmp_path):
    holding, _, _, _ = night()
    tracker = ModelTracker(tmp_path / 'night.db', start=False)
    with tracker.write_db() as db:
        tracker.store(db, holding)
    tracker.mark_gaps()
    fetch = Mock()
    with patch('model_tracking.datetime') as dt:
        dt.now.return_value = pd.Timestamp('2026-10-09T06:00:00+08:00')
        tracker._repair_one_stock_gap(fetch, '期貨')
    row, = tracker.records()
    assert row['資料缺口'] and not row.get('模擬出場價')
    fetch.assert_not_called()


def test_invalid_window_does_not_spend_broker_budget(tmp_path):
    holding, _, terminal, _ = night()
    tracker = ModelTracker(tmp_path / 'night.db', start=False)
    terminal['來源時間'] = '2026-10-09T00:16:00+08:00'
    with tracker.write_db() as db:
        tracker.store(db, tracker._advance_with_gap_capture(db, holding, terminal))
    fetch = Mock()
    with patch('model_tracking.datetime') as dt:
        dt.now.return_value = pd.Timestamp('2026-10-09T06:00:00+08:00')
        tracker._repair_one_stock_gap(fetch, '期貨')
    fetch.assert_not_called()
    with tracker.write_db() as db:
        assert db.execute('SELECT attempts,status FROM stock_gap_recovery').fetchone() == (0, 'invalid-interval')


def test_after_hours_existing_worker_checks_verification_without_new_plans():
    from types import SimpleNamespace
    from test_index_background import harness, wait_result
    ns, worker, _, _, seed, _, _, market, _, records, _ = harness()
    schedule = Mock()
    ns.update(get_model_tracker=lambda _: SimpleNamespace(schedule_futures_gap_repair=Mock()),
              schedule_stock_gap_repair=schedule)
    try:
        ns['index_operation_snapshot'](seed, .02)
        wait_result(worker, 'index_plan', lambda r: r['rows'].get('plan'))
        market[0] = False
        wait_result(worker, 'index_plan', lambda r: r['outside'])
        before = (len(records), schedule.call_count)
        wait_result(worker, 'index_plan', lambda r: schedule.call_count > before[1])
        assert len(records) == before[0]
    finally:
        worker.close()
