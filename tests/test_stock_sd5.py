"""Stock SD5 display, retry and paired simulation without broker calls."""
import pytest
import model_tracking as mt
from test_fresh_reentry import seed, sample
from test_stock_auction_reference import helpers, view  # noqa: F401

VERSION = "V1.2-exec2-test-sd5-rr12"


@pytest.mark.parametrize("sign", [1, -1])
def test_retry_version_and_evidence(sign):
    plan = seed(short=sign < 0, 策略版本=VERSION, 出場原因="停損")
    proof = {"VWAP": 100-sign, "兩分突破": True, "近5分量比": 1}
    check = mt.stock_day.retry_reason
    assert check(plan, plan, proof, 59)
    assert not check(plan, plan, proof, 60)
    assert check(plan, plan, dict(proof, 近5分量比=.9), 60)
    assert check(plan, plan, dict(proof, 兩分突破=False), 60)
    assert check(dict(plan, 連續停損=1), plan, proof, 60)
    assert check(dict(plan, 策略版本=VERSION.replace("sd5", "sd4")), plan, proof, 179)


@pytest.mark.parametrize("room", ["stock", "stock_independent"])
@pytest.mark.parametrize("health", ["", "缺資料", "補齊中"])
def test_reference_uses_new_print_only(view, room, health):
    now, _, _, render = view
    fields = dict(_daytrade_health=health, 風險="下個開盤日處置", _risk_atr14=4,
                  _系統方向="多頭", _quote_time=now, 進出場預判="觀望")
    for price, expected_entry in ((101, 101), (101.5, 101), (102, 102)):
        result = render(dict(fields, 收盤價=price), room)
        assert f"盤中參考｜進 {expected_entry}｜" in result["進出場預判"]
        assert result["_預判階段"] == "reference" and not result["_提示狀態"]
    assert "盤中參考" not in render(dict(fields, _quote_time="2026/12/17 09:02:00"), room)["進出場預判"]
    assert "盤中參考" not in render(dict(fields, 收盤價=110), room)["進出場預判"]
    assert render(dict(fields, 進出場預判="多·已進場"), room)["進出場預判"] == "多·已進場"
    assert "已出場｜多·盤中參考" in render(dict(fields, 進出場預判="空·已出場"), room)["進出場預判"]


def trial(sign, average, **changes):
    plan = seed(short=sign < 0, 策略版本=VERSION, 跳動點=.1, 目標價=100+sign*12)
    def step(row, delta, sec, **kw):
        price = 100+sign*delta
        proof = {"VWAP": 100-sign*2, "近5分量比": 1.5, "兩分突破": True, "回測守穩": True}
        tick = sample(plan, price, sec, 指標快照=proof, 市場環境="偏多" if sign > 0 else "偏空", 股票成交量=[1, sec+10])
        return mt.advance(row, {**tick, **kw})
    held = step(mt.new_trade(plan), 0, 0)
    held = step(held, 2.7 if average else 3.7, 1)
    held = step(held, -1.5 if average else 1, 2, 進場品質許可=False)
    return step(held, -1 if average else 1.5, 3, **changes), step


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("average", [True, False])
def test_paired_trade(tmp_path, sign, average):
    held, step = trial(sign, average)
    add = held["獨立加碼"]
    assert add["方式"] == ("攤平" if average else "加碼")
    assert add["合計估損益"] >= round(held["成交停損淨損益"], 2)
    assert step(held, 2, 4)["獨立加碼"] == add
    closed = step(held, 12, 4)
    control = step(trial(sign, average, 進場品質許可=False)[0], 12, 4)
    assert closed["模擬損益"] == control["模擬損益"]
    assert not mt.stock_add_comparison([closed])
    closed["同步確認"] = True
    tracker = mt.ModelTracker(tmp_path / "sd5.db", start=False)
    with tracker.write_db() as db:
        tracker.store(db, closed)
    pair, = mt.stock_add_comparison(tracker.records(details=False))
    assert pair["合計淨損益"] == pytest.approx(pair["原淨損益"] + pair["淨增減"])
    assert pair["淨增減"] < abs(closed["模擬出場價"] - add["價格"]) * 1000
    assert not mt.stock_add_comparison([dict(closed, 資料缺口=True)])
    assert mt.performance([closed])[0]["有效交易數"] == 1


@pytest.mark.parametrize("edge", [dict(暫停記錄新交易=True), dict(序號=7), dict(股票成交量=[1, 20]),
                                  dict(進場品質時間="2026-10-08T09:30:04+08:00"),
                                  dict(指標快照={}), dict(進場品質方向="空頭")])
def test_shadow_rejects_unproven(edge):
    assert not trial(1, False, **edge)[0].get("獨立加碼")


@pytest.mark.parametrize("sign", [1, -1])
def test_sd5_background_path(tmp_path, sign):
    tracker = mt.ModelTracker(tmp_path / "loop.db", start=False)
    plan = seed(short=sign < 0, 策略版本=VERSION, 跳動點=.1, 目標價=100+sign*12)
    proof = {"VWAP": 100-sign*2, "近5分量比": 1.5, "兩分突破": True}
    for sec, delta in enumerate([0, 3.7, 1, 1.5, 12]):
        q = sample(plan, 100+sign*delta, sec, 指標快照=proof)
        q["成交證據"][0]["股票成交量"] = [1, 10+sec]
        tracker.process([plan] if not sec else [], {"股票|2330": q})
    closed, = tracker.records(details=False)
    assert closed["出場原因"] == "停利"
    assert closed["獨立加碼"]["序號"] == 4
    assert len(mt.stock_add_comparison([closed])) == 1
