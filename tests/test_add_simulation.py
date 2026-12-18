from types import SimpleNamespace
import pytest
import model_tracking as mt
from test_fresh_reentry import seed, sample
from test_stock_sd5 import VERSION
from add_simulation import show, label


@pytest.mark.parametrize(
    "kind",
    ["股票", "股票波段", "期貨", "期貨波段", "短波5分K", "日線／15分K", "日線／60分K"],
)
@pytest.mark.parametrize("sign", [1, -1])
def test_add(kind, sign):
    stock = kind.startswith("股票")
    operation = "K" in kind
    plan = seed(
        "股票" if stock else "期貨",
        "波段" if "波段" in kind else "當沖",
        sign < 0,
        策略版本=VERSION if stock else "V1.2-plan-abc",
        加碼規則="A2",
        跳動點=0.1,
        目標價=100 + sign * 20,
        計畫類型=kind,
        計畫來源="指數操作計畫" if operation else "股期戰略室",
    )
    if operation:
        plan["方向"] = "偏多" if sign > 0 else "偏空"

    def step(r, sec, edge, **changes):
        q = sample(
            plan,
            100 + sign * edge,
            sec,
            股票成交量=[1, 100 + sec],
            指標快照={"VWAP": 100 - sign, "近5分量比": 2, "兩分突破": True},
        )
        q.update(進場許可=True, 許可方向=plan["方向"], 進場許可時間=q["來源時間"])
        return mt.advance(r, {**q, **changes})

    r = step(mt.new_trade(plan), 0, 0)
    r = step(r, 1, 5.5)
    r = step(r, 2, 2.25)
    pending = step(r, 3, 2.5)
    now = pending["來源時間"]
    assert label(pending, now).startswith("可加碼")
    assert not label(pending, mt.stamp(now) + mt.pd.Timedelta(seconds=6))
    for change in (dict(暫停記錄新交易=True), dict(進場許可=False), dict(序號=8)):
        assert not step(pending, 4, 3, **change).get("獨立加碼")
    done = step(pending, 4, 3)
    calls = []
    ui = SimpleNamespace(session_state={}, toast=calls.append)
    for state in (pending, pending, done, done):
        show(ui, state, state["來源時間"])
    assert len(calls) == 2 and "已加碼 均" in calls[-1]
    assert step(done, 5, 4)["獨立加碼"] == done["獨立加碼"]
    closed = step(done, 5, 20)
    closed["同步確認"] = True
    assert not mt.stock_add_comparison([closed])
    assert len(mt.stock_add_comparison([closed], "A2")) == 1
    assert not mt.stock_add_comparison([dict(closed, 資料缺口=True)], "A2")


@pytest.mark.parametrize("spread", [False, True])
def test_premiums(spread):
    import add_simulation

    plan = seed(
        "期貨",
        加碼規則="A2",
        計畫來源="選擇權操作計畫",
        計畫類型="BC",
        方向="偏多",
        選擇權腿=[{"買賣": 1, "代碼": "C"}]
        + ([{"買賣": -1, "代碼": "D"}] if spread else []),
        到期時間="2026-10-09T13:30:00+08:00",
        限定風險寬度=100 if spread else 0,
    )
    r = mt.new_trade(plan)
    r.update(
        模擬進場價=-30 if spread else 10,
        初始風險=3500 if spread else 500,
        保利淨額=2000,
        進場時間=plan["來源時間"],
        狀態="模擬持倉",
    )

    def tick(i, old=False):
        q = sample(plan, 101 + i, i)
        t = q["來源時間"]
        q.update(
            進場許可=True,
            許可方向="偏多",
            進場許可時間=t,
            權利金證據={
                "C": {"價格": 12 + i, "來源時間": t},
                "D": {"價格": 30, "來源時間": plan["來源時間"] if old else t},
            },
        )
        add_simulation.observe(r, q, mt.stamp(t), 101 + i, 1, 0, 100 + i, True)

    if spread:
        tick(1, True)
        assert "加碼候選" not in r
    tick(1)
    tick(2)
    assert len(r["獨立加碼"]["權利金"]) == len(plan["選擇權腿"])


@pytest.mark.parametrize("sign", [1, -1])
def test_independent_defense_does_not_close_base(sign):
    plan = seed(
        "期貨", short=sign < 0, 加碼規則="A2", 跳動點=0.1, 目標價=100 + sign * 20
    )
    row = mt.new_trade(plan)
    for sec, delta in enumerate([0, 3, -1.4, -1.2, -1, -2.5]):
        row = mt.advance(row, sample(plan, 100 + sign * delta, sec))
    assert row["狀態"] == "模擬持倉"
    assert row["獨立加碼"]["方式"] == "攤平"
    assert label(row, row["來源時間"]) == "已防守出場"
    row = mt.advance(row, sample(plan, 100 + sign * 20, 6))
    row["同步確認"] = True
    (pair,) = mt.stock_add_comparison([row], "A2")
    assert pair["合計淨損益"] < 0 < pair["原淨損益"]


@pytest.mark.parametrize(
    "room", ["stock", "stock_independent", "futures", "futures_independent"]
)
def test_table_and_alert(room):
    from test_core_calculations import load_app_symbols
    import pandas as pd

    ns = load_app_symbols(
        "apply_model_protection",
        "parse_trade_plan_numbers",
        "fmt_price",
        "_model_notice_amount_text",
    )
    stock = room.startswith("stock")
    column = "進出場預判" if stock else "進出場點位"
    calls = []
    record = dict(
        交易ID="a",
        名稱="測試",
        模擬進場價=100,
        進場價=100,
        目標價=110,
        停損價=95,
        狀態="模擬持倉",
        方向="多頭",
        進場時間="2026-12-18T09:00:01",
        獨立加碼=dict(方式="加碼", 價格=102),
    )
    ui = SimpleNamespace(
        session_state={"sj_logged_in": True},
        caption=lambda *a, **kw: None,
        toast=calls.append,
    )
    ns.update(
        st=ui,
        trade_display=mt.trade_display,
        get_app_secret=lambda k: "",
        get_futures_trading_date=lambda d: d,
        get_model_tracker=lambda url: SimpleNamespace(
            protection_plans=lambda *a: {"1234": record}
        ),
    )
    data = pd.DataFrame([{"代號": "1234", "契約鍵": "1234", column: "等待"}])
    ns["apply_model_protection"](data, stock, "當沖", room)
    assert "已加碼 均101" in data.at[0, column]
    assert calls == ["測試 多·模擬已加碼 均101"]
