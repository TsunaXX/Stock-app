"""Only public model data, no broker/network access."""
from datetime import datetime, timedelta
import pytest
from test_fresh_reentry import seed, sample
from test_model_tracking import quote
from test_room_restore import cache_helpers, configure_cache
from model_tracking import ModelTracker, advance, new_trade, trade_display

VERSION = "V1.2-exec2-test-sd3-rr12"


def test_legacy_empty_cannot_displace_table_or_source():
    ns = cache_helpers()
    full = dict(stock_data=[{"代號":"2468"}], all_candidates=[["2468","華經"]],
                stock_data_updated_at="2026-12-16T08:56:35", stock_source_kind="official")
    empty = dict(stock_data=[], all_candidates=[], stock_source_kind="legacy",
                 stock_data_updated_at="2026-12-16T13:37:55", stock_source_updated_at="2026-12-16T13:37:55")
    for a,b in ((empty,full),(full,empty)):
        merged = ns["merge_postclose_scope"](a,b,"stock")
        assert merged["stock_data"] == full["stock_data"]
        assert merged["all_candidates"] == full["all_candidates"]
        state = {}
        configure_cache(ns, state, {"stock.json":b}, (a,None))
        ns["restore_stock_cache_to_session"]()
        assert state["stock_data"]["代號"].tolist() == ["2468"]
    assert ns["merge_postclose_scope"](full, dict(empty,stock_source_kind="none"), "stock")["stock_data"] == []


@pytest.mark.parametrize("market", ["股票","期貨"])
def test_submitted_stock_room_shared_watchdog_and_expiry(tmp_path, market):
    path = tmp_path / "room.db"
    owner = ModelTracker(path, start=False)
    plan = seed(market=market, 策略版本=VERSION)
    key = market + "|2330"
    owner.submit([plan], {key: sample(plan,100,0)})
    owner.process(*owner.queue.get_nowait())
    peer = ModelTracker(path, start=False)
    peer.mark_gaps()
    row, = peer.records()
    assert not row["資料缺口"]
    with peer.write_db() as db:
        db.execute("UPDATE index_monitors SET expires=0")
    peer.mark_gaps()
    gap, = peer.records()
    assert gap["資料缺口"] and gap["來源時間"] == row["來源時間"]
    resumed = advance(gap,quote(108,1,串流識別="desktop:0",序號=2))
    assert resumed["資料缺口"] and resumed["最新價"] == 108
    assert resumed.get("保利價") is None and resumed.get("恢復參考保價") is not None


@pytest.mark.parametrize("sign", [1,-1])
@pytest.mark.parametrize("bias,volume,threshold", [("同",2,.65),("反",2,.5),("同",.43,.55)])
def test_fill_snapshot_is_advisory_and_break_even(sign,bias,volume,threshold):
    plan = seed(short=sign<0,策略版本=VERSION,停損價=100-10*sign,目標價=100+20*sign)
    trend = "偏多" if (bias=="同") == (sign==1) else "偏空"
    row = advance(new_trade(plan),quote(100,指標快照={"VWAP":100-5*sign,"近5分量比":volume},市場環境=trend))
    assert row["保本門檻R"] == threshold and row["成交停損淨損益"] < 0
    assert bool(row["進場提醒"]) == (volume < .8)
    assert "估淨損" in trade_display(row)["狀態說明"]
    r = advance(row, quote(row["模擬進場價"] + sign * row["初始風險"] * .56,1))
    assert (sign * (r["保利價"]-row["模擬進場價"]) >= 0) == (threshold < .6)


@pytest.mark.parametrize("sign", [1,-1])
def test_weak_exit_only_ordered_fills_and_sd3(sign):
    plan = seed(short=sign<0,策略版本=VERSION)
    row = advance(new_trade(plan),quote(100))
    start = datetime.fromisoformat(row["進場時間"])
    def at(sec,price):
        text = (start + timedelta(seconds=sec)).isoformat()
        return quote(price,來源時間=text,進場品質時間=text,指標快照={"VWAP":100})
    for sec in range(30,301,30):
        row = advance(row,at(sec,100))
    assert row["狀態"] == "模擬持倉" and row.get("動能偏弱時間")
    tick = at(301,100-sign*.5)
    assert advance(row,tick)["出場原因"] == "突破未守穩"
    for patch in (dict(資料缺口=True),dict(策略版本="V1.2-sd2-rr12"),dict(策略="波段")):
        assert advance({**row,**patch},tick)["狀態"] == "模擬持倉"
    row["MFE(R)"] = .27
    for sec in range(330,600,30):
        row = advance(row,at(sec,100-sign*.5))
    tick = at(600,100-sign*.5)
    assert advance(row,tick)["出場原因"] == "動能反轉"
    assert advance(row,{**tick,"進場品質時間":row["進場時間"]})["狀態"] == "模擬持倉"


def test_diagnostics_restore_without_extra_trade(tmp_path):
    t = ModelTracker(tmp_path/"a.db", start=False)
    plan = seed(策略版本=VERSION)
    q = sample(plan,99,0,候選診斷={"候選":True,"方向":"多頭","未建立原因":"未觸價"})
    t.process([plan],{"股票|2330":q})
    t.process([],{"股票|2330":sample(plan,99,1)})
    other = ModelTracker(tmp_path/"b.db",start=False)
    other.merge_synced_rows(t.records())
    assert len(other.records()) == 1
    assert other.diagnostics(plan["交易日"],plan["交易日"])[0]["候選計畫數"] == 1
    assert other.missed_entries(other.records())[0]["主要缺項"] == "未觸價"
