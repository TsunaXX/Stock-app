from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from model_tracking import ModelTracker, advance, new_trade
from stock_gap_recovery import confirmed_same_close, first_anchor, replay, verified_ticks
from test_model_tracking import quote, signal


def fixture(middle=104, end=111):
    holding = advance(new_trade(signal()), quote(100, 0, 序號=1, 串流識別='api:0:1', 股票成交量=(1,100)))
    terminal = quote(end, 40, 序號=2, 串流識別='api:0:1', 股票成交量=(2,105))
    raw = SimpleNamespace(ts=[pd.Timestamp(quote(1, i)['來源時間']).value for i in (0,10,40)],
                          close=[100,middle,end], volume=[1,3,2])
    return holding, terminal, raw


def test_broker_range_taiwan_wall_clock_matches_the_same_live_anchors():
    holding, terminal, raw = fixture()
    raw.ts = [t + 8 * 60 * 60 * 10**9 for t in raw.ts]
    ticks = verified_ticks(first_anchor(holding), terminal, raw)
    assert ticks is not None
    assert [lots for _, _, lots in ticks] == [3, 2]


@pytest.mark.parametrize('failure',['missing','duplicate','out_of_order','wrong_anchor','bad_volume'])
def test_unverifiable_ranges_keep_gap(failure):
    holding, terminal, raw = fixture()
    if failure == 'missing':
        raw.ts.pop(1); raw.close.pop(1); raw.volume.pop(1)
    elif failure == 'duplicate':
        raw.ts[1] = raw.ts[0]
    elif failure == 'out_of_order':
        raw.ts[1], raw.ts[2] = raw.ts[2], raw.ts[1]
    elif failure == 'wrong_anchor':
        raw.close[0] += 1
    else:
        raw.volume[1] = 3.5
    assert verified_ticks(first_anchor(holding),terminal,raw) is None


def test_replay_preserves_order_and_never_turns_a_different_close_into_verified():
    holding, terminal, raw = fixture(middle=94)
    result = replay(holding,first_anchor(holding),terminal,raw)
    assert result['出場原因'] == '停損'
    assert advance(holding,terminal)['出場原因'] == '停利'
    assert not confirmed_same_close(advance(holding,terminal),result)


def test_worker_repairs_only_corrobated_terminal_result(tmp_path):
    holding, terminal, raw = fixture()
    actual = advance(holding, terminal)
    assert actual['資料缺口'] and actual['狀態'] == '已平倉'
    tracker = ModelTracker(tmp_path/'local.db',start=False)
    with tracker.write_db() as db:
        tracker._stock_gap_checkpoint(db,holding)
        tracker._stock_gap_terminal(db,actual,terminal)
        tracker.store(db,actual)
    real_datetime = pd.Timestamp
    calls = []
    def fetch(code, start, end):
        calls.append((code,start,end))
        return raw
    with patch('model_tracking.datetime') as dt:
        dt.now.return_value = real_datetime('2026-10-08T12:00:00+08:00')
        tracker._repair_one_stock_gap(fetch)
        tracker._repair_one_stock_gap(fetch)
    with closing(tracker.db()) as db:
        import json
        body, dirty = db.execute('SELECT body,dirty FROM trades').fetchone()
    new = json.loads(body)
    assert len(calls)==1 and dirty
    assert new['資料缺口'] is False and new['成交缺口回補']['來源']=='Shioaji歷史逐筆'
    assert new['出場原因']==actual['出場原因'] and new['事件']==actual['事件']


def test_background_skips_normal_trades_and_legacy_gap_without_checkpoint(tmp_path):
    holding, terminal, _ = fixture()
    tracker = ModelTracker(tmp_path/'local.db',start=False)
    with tracker.write_db() as db:
        original = advance(holding, terminal)
        tracker.store(db, original)
    with patch('model_tracking.datetime') as dt:
        dt.now.return_value = pd.Timestamp('2026-10-08T12:00:00+08:00')
        tracker._repair_one_stock_gap(lambda *_: pytest.fail('legacy gap must not query'))
    with tracker.write_db() as db:
        tracker._stock_gap_checkpoint(db,holding)
        ordinary_close = advance(holding,quote(111,1, 序號=2, 串流識別='api:0:1',
                                                股票成交量=(2,102)))
        tracker.store(db,ordinary_close)
    with patch('model_tracking.datetime') as dt:
        dt.now.return_value = pd.Timestamp('2026-10-08T12:00:00+08:00')
        tracker._repair_one_stock_gap(lambda *_: pytest.fail('ordinary close must not query'))

def test_recovered_target_does_not_enable_an_extra_live_entry(tmp_path):
    from test_fresh_reentry import seed, sample
    s = seed('股票', '當沖')
    tracker = ModelTracker(tmp_path/'local.db',start=False)
    tracker.process([s], {'股票|2330':sample(s,100,0)})
    tracker.process([], {'股票|2330':sample(s,111,2)})
    actual = tracker.records()[0]
    assert actual['資料缺口'] and actual['狀態'] == '已平倉'
    with tracker.write_db() as db:
        tracker.store(db,{**actual,'資料缺口':False,'成交缺口回補':{'來源':'Shioaji歷史逐筆'}})
    current = seed('股票','當沖',進場價=97.,停損價=92.,目標價=109.)
    tracker.process([current],{'股票|2330':sample(current,97,4)})
    tracker.process([],{'股票|2330':sample(current,110,5)})
    assert len(tracker.records()) == 1
