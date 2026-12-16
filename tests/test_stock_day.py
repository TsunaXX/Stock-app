import pytest
from test_fresh_reentry import seed, sample
from test_model_tracking import quote
from model_tracking import ModelTracker, advance, new_trade
import stock_day
from protection_display import protection_label

VERSION = "V1.2-exec2-test-sd2-rr12"


@pytest.mark.parametrize("sign", [1, -1])
def test_staged_stock_protection(sign):
    plan = seed(
        short=sign < 0, 策略版本=VERSION, 停損價=100 - 10 * sign, 目標價=100 + 20 * sign
    )
    row = advance(new_trade(plan), quote(100))
    fill = row["模擬進場價"]
    risk = row["初始風險"]
    for i, multiple in enumerate((0.51, 0.66, 1.01, 1.4), 1):
        row = advance(row, quote(fill + sign * risk * multiple, i))
        floor = sign * (row["保利價"] - fill)
        assert floor >= (-0.5, 0, 0.3, 0.69)[i - 1] * risk - 1e-6
        assert row["保利狀態"] == ("縮減風險" if i == 1 else "保利中")
        assert protection_label(row) == ('🟡防', '🔵本', '🔴保', '🔴保')[i-1]
        if i == 1:
            assert row["事件"][-1]["保利價"] == row["保利價"]
            assert advance(row, quote(row["保利價"], 2))["出場原因"] == "停損"
    assert advance(row, quote(row["保利價"], 5))["出場原因"] == "保利"
    assert not stock_day.enabled(seed()) and not stock_day.enabled(
        seed(market="期貨", 策略版本=VERSION)
    )


@pytest.mark.parametrize("side", [1, -1])
def test_tail_burst(side):
    row = {
        "_daytrade_completed_first": 100 + side,
        "_daytrade_completed_second": 100 + 2 * side,
        "_daytrade_close": 100 + 3 * side,
        "_daytrade_vwap": 100,
        "_daytrade_recent_volume_ratio": 2,
        "_daytrade_first_high": 102,
        "_daytrade_first_low": 98,
        "_daytrade_second_low": 100,
        "_daytrade_second_high": 100,
    }
    proof = stock_day.evidence(row, side)
    assert proof["急勢"]
    assert not stock_day.wait_reason("13:23", proof, 0.8, True, 4, 2)
    assert stock_day.wait_reason("13:25", proof, 0.8, True, 4, 0)
    proof = stock_day.evidence({**row, "_daytrade_recent_volume_ratio": 0.8}, side)
    assert stock_day.wait_reason("13:23", proof, 0.2, False, 4, 2)
    assert not stock_day.wait_reason("10:15", proof, 0.2, False, 4, 190)


@pytest.mark.parametrize(
    "seq,stream,total,ok",
    [
        (21, "a", 110, True),
        (22, "a", 110, False),
        (21, "b", 110, False),
        (21, "a", 111, False),
    ],
)
def test_close_bridge(tmp_path, seq, stream, total, ok):
    tracker = ModelTracker(tmp_path / "test.db", start=False)
    held = advance(new_trade(seed()), quote(100, 序號=1, 串流識別="a"))
    held.update(來源時間="2026-10-08T13:24:59+08:00", 最後序號=20, 前次累計成交量=100)
    with tracker.write_db() as db:
        tracker.store(db, held)
    broker = {
        "2330": dict(
            time="2026-10-08T13:30:00+08:00",
            sequence=seq,
            stream=stream,
            price=103,
            volumes=(10, total),
        )
    }
    tracker.settle_stock_closes("2026-10-08", {}, broker)
    assert tracker.records()[0]["暫定收盤"]["連續證據"] is ok
    tracker.settle_stock_closes("2026-10-08", {"2330": 103})
    assert bool(tracker.records()[0].get("資料缺口")) != ok


def test_loss_retry(tmp_path):
    plan = seed(策略版本=VERSION)
    t = ModelTracker(tmp_path / "test.db", start=False)
    key = "股票|2330"
    t.process([plan], {key: sample(plan, 100, 0)})
    t.process([], {key: sample(plan, 94, 1)})
    t.process([plan], {key: sample(plan, 100, 2)})
    assert len(t.records()) == 1 and t.records()[0]["出場原因"] == "停損"
    old = t.records()[0]
    assert stock_day.retry_reason(old, plan, {}, 500)
    assert not stock_day.retry_reason(old, plan, {"回測守穩": True}, 500)
    assert not stock_day.retry_reason(old, {**plan, "進場價": 101}, {}, 10)
