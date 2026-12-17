"""SD4 stock-day scenarios with ordered synthetic ticks, no broker access."""

from datetime import datetime, timedelta
from unittest.mock import patch
import pytest
import model_tracking as mt
from test_model_tracking import quote
from test_fresh_reentry import seed, sample
from test_stock_setup_patterns import base, patterns  # noqa: F401

VERSION = "V1.2-exec2-test-sd4-rr12"
KEY = "股票|2330"


@pytest.mark.parametrize("seconds", [1, 2, 5, 30])
@pytest.mark.parametrize(
    "seq,total,valid", [(21, 110, True), (22, 110, False), (21, 111, False)]
)
def test_auction_watchdog_then_broker_and_official(
    tmp_path, seconds, seq, total, valid
):
    tracker = mt.ModelTracker(tmp_path / "a.db", start=False)
    plan = seed(策略版本=VERSION, 來源時間="2026-10-08T13:24:59+08:00")
    held = mt.advance(
        mt.new_trade(plan),
        quote(
            100,
            來源時間=plan["來源時間"],
            序號=20,
            串流識別="a",
            更新秒數=seconds,
            股票成交量=(1, 100),
            指標快照={"急勢": True},
        ),
    )
    with tracker.write_db() as db:
        tracker.store(db, held)
    with patch.object(mt, "datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime.fromisoformat("2026-10-08T13:25:59+08:00")
        tracker.mark_gaps()
    assert tracker.records()[0]["狀態"] == "模擬持倉"
    broker = {
        "2330": dict(
            time="2026-10-08T13:30:00+08:00",
            sequence=seq,
            stream="a",
            price=103,
            volumes=(10, total),
        )
    }
    tracker.settle_stock_closes("2026-10-08", {}, broker)
    tracker.settle_stock_closes("2026-10-08", {"2330": 103})
    (result,) = tracker.records()
    assert bool(result.get("資料缺口")) != valid
    assert result["出場原因"] == "收盤"


def test_auction_grace_bounded():
    now = mt.stamp("2026-10-08T13:25:59+08:00")
    last = mt.stamp("2026-10-08T13:24:59+08:00")
    held = seed(狀態="模擬持倉", 串流識別="a", 最後序號=20)
    grace = mt.stock_day.awaiting_auction
    assert grace(held, last, now)
    for change in [
        dict(市場="期貨"),
        dict(策略="波段"),
        dict(狀態="等待進場"),
        dict(資料缺口=True),
    ]:
        assert not grace({**held, **change}, last, now)
    assert not grace(held, last - timedelta(seconds=31), now)
    assert not grace(held, last, now + timedelta(minutes=5))


def test_expire_then_revalidate(tmp_path):
    tracker = mt.ModelTracker(tmp_path / "b.db", start=False)
    plan = seed(策略版本=VERSION)
    first = mt.advance(mt.new_trade(plan), quote(99, 序號=1, 串流識別="desktop:0"))
    first["來源時間"] = "2026-10-08T09:41:59+08:00"
    with tracker.write_db() as db:
        tracker.store(db, first)

    def step(i, price):
        tick = sample(plan, price, i + 1, 候選診斷={"方向": "多頭"})
        ts = f"2026-10-08T09:42:0{i}+08:00"
        tick["來源時間"] = tick["進場品質時間"] = tick["候選計畫"]["來源時間"] = tick[
            "成交證據"
        ][0]["來源時間"] = ts
        tracker.process([], {KEY: tick})

    step(0, 100)
    (old,) = tracker.records()
    assert old["狀態"] == "訊號失效" and "12分鐘" in old["訊號失效原因"]
    step(1, 100)
    step(2, 100)
    step(2, 100)
    assert sorted(x["狀態"] for x in tracker.records()) == sorted(
        ["模擬持倉", "訊號失效"]
    )


@pytest.mark.parametrize("sign", [1, -1])
def test_recovery(tmp_path, sign):
    tracker = mt.ModelTracker(tmp_path / "c.db", start=False)
    plan = seed(short=sign < 0, 策略版本=VERSION)
    tracker.process([plan], {KEY: sample(plan, 100, 0)})
    tracker.process([], {KEY: sample(plan, 100 - sign * 6, 1)})
    new = dict(plan, 進場價=100 + sign, 停損價=100 - 4 * sign, 目標價=100 + 11 * sign)
    for i in range(2, 10):
        proof = {"VWAP": 100, "近5分量比": 1.3, "兩分突破": i != 8, "回測守穩": True}
        tick = sample(new, new["進場價"], i, 指標快照=proof)
        ts = (
            mt.stamp(plan["來源時間"]) + timedelta(seconds=(i - 1) * 30 + 1)
        ).isoformat()
        tick["來源時間"] = tick["進場品質時間"] = tick["候選計畫"]["來源時間"] = tick[
            "成交證據"
        ][0]["來源時間"] = ts
        if i == 7:
            proof["近5分量比"] = 0.8
        tracker.process([], {KEY: tick})
        assert len(tracker.records()) == (2 if i == 9 else 1)
    current = max(tracker.records(), key=lambda x: x["進場次數"])
    assert current["進場價"] == new["進場價"] and current["狀態"] == "模擬持倉"


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("held", [True, False])
def test_new_edge_and_adverse(patterns, monkeypatch, sign, held):
    monkeypatch.setitem(patterns, "stock_pattern_plan", lambda *a, **kw: {})
    side = "多頭" if sign > 0 else "空頭"
    row = base(
        代號="2330",
        收盤價=80,
        _ma5=80 - 2 * sign,
        _risk_ma20=80 - 3 * sign,
        _risk_atr14=8,
        _交易日漲停價=88,
        _交易日跌停價=72,
        _daytrade_close=80,
        _daytrade_adaptive=True,
        _daytrade_data_time="2026/12/17 10:00:00",
        _daytrade_open_confirmed=True,
        _daytrade_vwap=80 - 3 * sign,
        _daytrade_phase="開盤區間完成",
        _daytrade_confirmation=side,
        _daytrade_or_high=77.5 if sign > 0 else 86,
        _daytrade_or_low=74 if sign > 0 else 82.5,
        _daytrade_guard_ready=True,
        _daytrade_volume_ratio=0.9,
        _daytrade_recent_volume_ratio=1.4,
        _daytrade_completed_first=80 - 1.5 * sign,
        _daytrade_completed_second=80 - sign,
        _daytrade_first_high=79.9 if sign > 0 else 82,
        _daytrade_first_low=78 if sign > 0 else 80.1,
        _daytrade_second_low=78 if held else 78.7,
        _daytrade_second_high=82 if held else 81.3,
        _daytrade_completed_high=79.9 if sign > 0 else 82,
        _daytrade_completed_low=78 if sign > 0 else 80.1,
    )
    evaluate = patterns["calculate_daytrade_filter_result"]
    result = evaluate(row, side, market_lists_updated=True)
    assert result["eligible"] and result["stock_setup"]["entry"] == 80
    assert result["stock_setup"]["label"] == ("回測續攻" if held else "整理再突破")
    assert patterns["build_trade_plan"](row, side, True, result, mt.DEFAULT_COSTS)[
        "valid"
    ]
    assert evaluate(dict(row, _data_stale=True), side).get("stock_setup", {}).get(
        "label"
    ) not in ("回測續攻", "整理再突破")
    adverse = dict(row, _stock_market_bias="偏空" if sign > 0 else "偏多")
    assert evaluate(adverse, side)["eligible"] == held
