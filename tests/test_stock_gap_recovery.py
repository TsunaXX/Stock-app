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


def futures_fixture(start='2026-10-08T23:59:50+08:00', middle='2026-10-09T00:00:00+08:00',
                    end='2026-10-09T00:00:10+08:00', contract='TMFJ6', source='股期戰略室'):
    trading_day = '2026-10-09'
    s = signal(市場='期貨', 商品鍵='TMF:202610', 代碼='TMFJ6', 方向='偏多',
               進場價=100., 停損價=95., 目標價=110., 跳動點=1, 乘數=10, 期交稅率=.00002,
               計畫來源=source, 來源時間=start, 交易日=trading_day)
    def sample(t,p,i,quantity,total):
        return {'來源時間':t,'價格':p,'有效':True,'交易日':trading_day,
                '序號':i,'串流識別':'api:0:1','歷史逐筆契約':contract,
                '期貨成交量': [quantity,total]}
    first = sample(start,100,1,1,100)
    terminal = sample(end,111,3,2,105)
    holding = advance(new_trade(s),first)
    raw = SimpleNamespace(ts=[pd.Timestamp(t).value for t in (start,middle,end)],
                          close=[100,104,111],volume=[1,3,2])
    return holding, terminal, raw


@pytest.mark.parametrize('source',['股期戰略室','指數操作計畫'])
def test_futures_same_contract_and_exchange_night_volume_across_midnight(source):
    holding,terminal,raw = futures_fixture(source=source)
    first = first_anchor(holding)
    result = replay(holding,first,terminal,raw)
    actual = advance(holding,terminal)
    assert result and result['出場原因']=='停利' and confirmed_same_close(actual,result)
    assert replay(holding,first,{**terminal,'歷史逐筆契約':'TMFK6'},raw) is None
    assert replay(holding,first,{**terminal,'交易日':'2026-10-08'},raw) is None
    assert replay(holding,first,{**terminal,'期貨成交量':[2,106]},raw) is None


def test_futures_rejects_rolling_alias_and_out_of_session():
    holding,terminal,raw=futures_fixture(contract='TMFR1')
    assert first_anchor(holding) is None
    holding,terminal,raw=futures_fixture(start='2026-10-09T04:59:50+08:00',
                                         middle='2026-10-09T04:59:56+08:00',
                                         end='2026-10-09T05:00:01+08:00')
    assert replay(holding,first_anchor(holding),terminal,raw) is None


def test_futures_worker_single_physical_contract_uses_original_model(tmp_path):
    holding,terminal,raw = futures_fixture()
    tracker=ModelTracker(tmp_path/'futures.db',start=False)
    with tracker.write_db() as db:
        actual=tracker._advance_with_gap_capture(db,holding,terminal)
        tracker.store(db,actual)
    calls=[]
    def fetch(code, start, end):
        calls.append(code)
        return raw
    with patch('model_tracking.datetime') as dt:
        dt.now.return_value=pd.Timestamp('2026-10-09T00:01:00+08:00')
        tracker._repair_one_stock_gap(fetch,'期貨')
    repaired=tracker.records()[0]
    assert calls==['TMFJ6'] and repaired['資料缺口'] is False
    assert repaired['模擬出場價']==actual['模擬出場價']


def test_futures_shortwave_ema_adaptive_interval_does_not_guess():
    holding,terminal,raw=futures_fixture(source='指數操作計畫')
    first=first_anchor(holding)
    holding.update(短波鎖定=True, 策略版本='IG3-短波鎖定5',
                   進場時間='2026-10-08T23:56:00+08:00')
    assert verified_ticks(first,terminal,raw) is not None
    assert replay(holding,first,terminal,raw) is None


def test_same_close_does_not_accept_different_protection_state():
    holding,terminal,raw=futures_fixture()
    actual=advance(holding,terminal)
    recovered=replay(holding,first_anchor(holding),terminal,raw)
    assert confirmed_same_close(actual,recovered)
    assert not confirmed_same_close(actual,{**recovered,'保利價':105})
    assert not confirmed_same_close(actual,{**recovered,'方向':'偏空'})

def test_wrong_contract_and_changed_opening_volume_fail_closed():
    holding, terminal, raw = futures_fixture()
    first = first_anchor(holding)
    assert replay({**holding, '觸發商品':'TMFK6'}, first, terminal, raw) is None
    raw.volume[0] += 1
    assert verified_ticks(first, terminal, raw) is None


def test_repair_never_erases_other_evidence_conflicts():
    holding, terminal, raw = fixture()
    actual = advance(holding, terminal)
    checked = replay(holding, first_anchor(holding), terminal, raw)
    for change in (dict(異常原因='跨裝置成本設定不一致'), dict(商品鍵='2471'),
                   dict(保利最大浮盈=500), dict(到期未確認=True)):
        assert not confirmed_same_close({**actual, **change}, checked)
