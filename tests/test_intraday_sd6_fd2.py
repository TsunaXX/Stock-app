"""Unified SD6 (stock) & FD2 (futures) intraday strategy behavioral tests."""
import ast
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import futures_day
import model_tracking as mt
import stock_day
from market_automation import vwap_guard
from test_core_calculations import load_app_symbols
from test_fresh_reentry import sample, seed
from test_model_tracking import quote

SD6_VERSION = "V1.2-exec2-test-sd6-rr12"
FD2_VERSION = "V1.2-exec2-test-fd2"


def _make_bars(closes, highs=None, lows=None, volumes=None, start="2026-12-22 09:00"):
    n = len(closes)
    return pd.DataFrame(
        {
            "Open": closes,
            "High": highs if highs is not None else [v + 0.1 for v in closes],
            "Low": lows if lows is not None else [v - 0.1 for v in closes],
            "Close": closes,
            "Volume": volumes if volumes is not None else [100] * n,
        },
        index=pd.date_range(start, periods=n, freq="min"),
    )


@pytest.fixture(scope="module")
def app_ns():
    ns = load_app_symbols(
        "determine_stock_direction",
        "calculate_risk_filter_result",
        "calculate_daytrade_metrics",
        "calculate_daytrade_filter_result",
        "build_trade_plan",
        "build_guarded_stock_trade_plan",
        "classify_signal_state",
        "parse_trade_plan_numbers",
        "calculate_entry_confidence",
        "calculate_futures_strategy_levels",
        "model_tracking_samples",
        "get_futures_trading_date",
        "get_futures_tick_size",
        "FUTURES_FIXED_TICK_SIZES",
        "round_futures_price",
        "clamp_futures_intraday_levels",
        "get_tick_size",
        "get_taiwan_tick_size",
        "move_tick",
        "round_to_tick",
        "fmt_price",
        "_safe_number",
        "_as_float",
        "_to_number",
        "_format_compact_number",
        "_is_opening_micro_window",
        "_stream_datetime",
    )
    ns["is_market_closed_func"] = lambda d: d.weekday() >= 5
    ns["calculate_limits"] = lambda close: (round(close * 1.1, 2), round(close * 0.9, 2))
    ns["market_risk_checked_for_row"] = lambda *_: True
    ns["stock_pattern_plan"] = lambda *a, **kw: {}
    return ns


def test_vwap_guard_pullback_zone_and_chop_opposing_none():
    assert not vwap_guard(None, 100.0, 100.0, 0.1)["pullback_zone"]
    assert vwap_guard(None, 100.0, 100.0, 0.1)["pullback_side"] is None

    # Clean uptrend pulling back into VWAP band -> pullback_zone=True, long
    up = _make_bars([100.0, 100.3, 100.7, 101.2, 101.5, 101.8, 101.4, 101.0, 100.8, 100.7])
    typical = (up["High"] + up["Low"] + up["Close"]) / 3
    vwap = float((typical * up["Volume"]).sum() / up["Volume"].sum())
    pb = vwap_guard(up, vwap + 0.05, vwap, 0.1)
    assert not pb["ready"] and pb["pullback_zone"] and pb["pullback_side"] == "long"

    # Clean downtrend pulling back into VWAP band -> pullback_zone=True, short
    dn = _make_bars([100.0, 99.7, 99.3, 98.8, 98.5, 98.2, 98.6, 99.0, 99.2, 99.3])
    typical_d = (dn["High"] + dn["Low"] + dn["Close"]) / 3
    vwap_d = float((typical_d * dn["Volume"]).sum() / dn["Volume"].sum())
    pb_d = vwap_guard(dn, vwap_d - 0.05, vwap_d, 0.1)
    assert not pb_d["ready"] and pb_d["pullback_zone"] and pb_d["pullback_side"] == "short"

    # Choppy bars -> pullback_zone=False
    chop = _make_bars([100.2, 99.8] * 5)
    assert not vwap_guard(chop, 100.0, 100.0, 0.05)["pullback_zone"]

    # Opposing slope against prior long side -> pullback_zone=False
    opp = _make_bars([102, 101.8, 101.6, 101.4, 101.2, 101, 100.8, 100.6])
    assert not vwap_guard(opp, 101.05, 101.0, 0.05, previous_side="long")["pullback_zone"]


@pytest.mark.parametrize("sign", [1, -1])
def test_stock_sd6_vwap_pullback_reclaim_inside_band_and_or(app_ns, sign):
    direction = "多頭" if sign > 0 else "空頭"
    row = {
        "代號": "2330",
        "收盤價": 80.0 + sign * 0.8,
        "_ma5": 79.0 if sign > 0 else 81.0,
        "_risk_ma20": 78.0 if sign > 0 else 82.0,
        "_risk_atr14": 4.0,
        "_交易日漲停價": 88.0,
        "_交易日跌停價": 72.0,
        "_daytrade_data_time": "2026/12/22 10:15:00",
        "_daytrade_open_confirmed": True,
        "_daytrade_adaptive": True,
        "_daytrade_phase": "開盤區間完成",
        "_daytrade_open": 79.5 if sign > 0 else 80.5,
        "_daytrade_vwap": 80.0,
        "_daytrade_close": 80.0 + sign * 0.8,
        "_daytrade_or_high": 83.5 if sign > 0 else 81.5,
        "_daytrade_or_low": 78.5 if sign > 0 else 76.5,
        "_daytrade_session_high": 82.2 if sign > 0 else 81.0,
        "_daytrade_session_low": 79.0 if sign > 0 else 77.8,
        "_daytrade_pullback_low": 79.6 if sign > 0 else 78.6,
        "_daytrade_pullback_high": 81.4 if sign > 0 else 80.4,
        "_daytrade_last_bar_high": 81.0 if sign > 0 else 80.4,
        "_daytrade_last_bar_low": 79.6 if sign > 0 else 79.0,
        "_daytrade_last_bar_close": 80.0 + sign * 0.8,
        "_daytrade_prev_bar_close": 80.0 + sign * 0.4,
        "_daytrade_volume_ratio": 0.75,
        "_daytrade_recent_volume_ratio": 0.95,
        "_daytrade_confirmation": "",
        "_daytrade_guard_ready": False,
        "_daytrade_guard_pullback_zone": True,
        "_daytrade_guard_pullback_side": "long" if sign > 0 else "short",
        "_daytrade_guard_crosses": 1,
        "_daytrade_guard_reason": "均價緩衝區內，等待有效突破",
        "_stock_market_bias": "偏多" if sign > 0 else "偏空",
    }
    res = app_ns["calculate_daytrade_filter_result"](row, direction, market_lists_updated=True)
    assert res["eligible"] and res["stock_setup"]["label"] == "VWAP回測轉折"
    plan = app_ns["build_trade_plan"](row, direction, True, res, mt.DEFAULT_COSTS)
    assert plan["valid"] and plan["reward_risk"] >= 1.25
    assert app_ns["classify_signal_state"](res["rule"], True, res["score"], 75) == "🔵 回測確認"

    # Direction surface uses pullback_side inside VWAP band
    dir_info = app_ns["determine_stock_direction"](row, True, "系統自動")
    assert dir_info["direction"] == direction and "回測帶" in dir_info["basis"]

    # Falling knife (no turn) rejected
    knife = {**row, "_daytrade_close": 80.0 - sign * 0.2, "_daytrade_last_bar_close": 80.0 - sign * 0.1}
    assert not app_ns["calculate_daytrade_filter_result"](knife, direction, market_lists_updated=True)["eligible"]

    # Chop veto rejected
    chop = {**row, "_daytrade_guard_crosses": 3, "_daytrade_guard_reason": "均價反覆穿越，等待脫離震盪區"}
    assert not app_ns["calculate_daytrade_filter_result"](chop, direction, market_lists_updated=True)["eligible"]

    # Adverse market requires strong RS (vol >= 1.5 and recent >= 1.25)
    adverse = {**row, "_stock_market_bias": "偏空" if sign > 0 else "偏多"}
    assert not app_ns["calculate_daytrade_filter_result"](adverse, direction, market_lists_updated=True)["eligible"]
    adverse_strong = {**adverse, "_daytrade_volume_ratio": 1.6, "_daytrade_recent_volume_ratio": 1.3}
    assert app_ns["calculate_daytrade_filter_result"](adverse_strong, direction, market_lists_updated=True)["eligible"]


@pytest.mark.parametrize("sign", [1, -1])
def test_stock_sd6_orb_failure_reversal(app_ns, sign):
    direction = "多頭" if sign > 0 else "空頭"
    row = {
        "代號": "2468",
        "收盤價": 100.0 + sign * 0.5,
        "_ma5": 100.0,
        "_risk_ma20": 100.0,
        "_risk_atr14": 5.0,
        "_交易日漲停價": 110.0,
        "_交易日跌停價": 90.0,
        "_daytrade_data_time": "2026/12/22 09:45:00",
        "_daytrade_open_confirmed": True,
        "_daytrade_adaptive": True,
        "_daytrade_phase": "開盤區間完成",
        "_daytrade_open": 100.0,
        "_daytrade_vwap": 100.0,
        "_daytrade_close": 100.0 + sign * 0.5,
        "_daytrade_or_high": 103.0,
        "_daytrade_or_low": 97.0,
        "_daytrade_or_failed_low": sign > 0,
        "_daytrade_or_failed_high": sign < 0,
        "_daytrade_last_bar_high": 100.6 if sign > 0 else 100.2,
        "_daytrade_last_bar_low": 99.8 if sign > 0 else 99.4,
        "_daytrade_volume_ratio": 0.9,
        "_daytrade_recent_volume_ratio": 1.2,
        "_daytrade_confirmation": direction,
        "_daytrade_guard_ready": True,
        "_daytrade_guard_reason": "",
        "_stock_market_bias": "盤整",
    }
    res = app_ns["calculate_daytrade_filter_result"](row, direction, market_lists_updated=True)
    assert res["eligible"] and res["stock_setup"]["label"] == "開盤假突破反轉"
    adverse = {**row, "_stock_market_bias": "偏空" if sign > 0 else "偏多"}
    assert not app_ns["calculate_daytrade_filter_result"](adverse, direction, market_lists_updated=True)["eligible"]


def test_stock_daily_extended_restricts_chasing_allows_pullback_and_hard_blocks_risk(app_ns):
    risk = app_ns["calculate_risk_filter_result"](
        {"代號": "2330", "收盤價": 115, "_ma5": 110, "_risk_ma20": 100, "_risk_atr14": 5},
        "多頭", 2.0, market_lists_updated=True,
    )
    assert risk["too_extended"] and not risk["hard_blocked"] and not risk["eligible"]

    disposed = app_ns["calculate_risk_filter_result"](
        {"代號": "2330", "收盤價": 101, "_ma5": 100, "_risk_ma20": 100, "_risk_atr14": 5},
        "多頭", 2.0, disposition_codes=["2330"], market_lists_updated=True,
    )
    assert disposed["hard_blocked"] and not disposed["eligible"]

    # Extended daily blocks plain breakout, allows VWAP pullback
    breakout = {
        "代號": "2330", "收盤價": 105, "_ma5": 100, "_risk_ma20": 98, "_risk_atr14": 4,
        "_交易日漲停價": 115, "_交易日跌停價": 85, "_daytrade_close": 105, "_daytrade_vwap": 101,
        "_daytrade_or_high": 104, "_daytrade_or_low": 99, "_daytrade_phase": "開盤區間完成",
        "_daytrade_volume_ratio": 1.5, "_daytrade_confirmation": "多頭",
        "_daytrade_guard_ready": True, "_daytrade_guard_reason": "",
        "_daytrade_daily_extended": True,
    }
    b_res = app_ns["calculate_daytrade_filter_result"](breakout, "多頭", market_lists_updated=True)
    assert not b_res["eligible"] and "乖離偏高" in b_res["rule"]

    pb_row = {
        **breakout, "收盤價": 80.8, "_ma5": 79.0, "_risk_ma20": 78.0,
        "_交易日漲停價": 88.0, "_交易日跌停價": 72.0,
        "_daytrade_close": 80.8, "_daytrade_vwap": 80.0, "_daytrade_open": 79.5,
        "_daytrade_data_time": "2026/12/22 10:10:00", "_daytrade_open_confirmed": True,
        "_daytrade_adaptive": True, "_daytrade_session_high": 82.5, "_daytrade_session_low": 79.0,
        "_daytrade_pullback_low": 79.6, "_daytrade_pullback_high": 81.4,
        "_daytrade_last_bar_high": 81.0, "_daytrade_last_bar_low": 79.6,
        "_daytrade_last_bar_close": 80.8, "_daytrade_prev_bar_close": 80.4,
        "_daytrade_or_high": 83.5, "_daytrade_or_low": 78.5,
        "_daytrade_confirmation": "", "_daytrade_guard_ready": False,
        "_daytrade_guard_pullback_zone": True, "_daytrade_guard_pullback_side": "long",
        "_daytrade_guard_crosses": 1, "_daytrade_guard_reason": "均價緩衝區內，等待有效突破",
    }
    p_res = app_ns["calculate_daytrade_filter_result"](pb_row, "多頭", market_lists_updated=True)
    assert p_res["eligible"] and p_res["stock_setup"]["label"] == "VWAP回測轉折"
    assert not app_ns["calculate_daytrade_filter_result"](pb_row, "多頭", disposition_codes=["2330"])["eligible"]
    assert not app_ns["calculate_daytrade_filter_result"](pb_row, "多頭", attention_counts={"2330": 2})["eligible"]


def test_quiet_minute_tolerance_and_confidence_scoring(app_ns):
    now = pd.Timestamp("2026-12-22 10:05:10", tz="Asia/Taipei")
    idx = pd.to_datetime(["2026-12-22 09:00", "2026-12-22 10:02", "2026-12-22 10:04"])
    bars = pd.DataFrame({"Open": [100, 101, 102], "High": [101, 102, 103],
                         "Low": [99, 100, 101], "Close": [100, 101, 102], "Volume": [10, 10, 10]}, index=idx)
    snap = SimpleNamespace(close=102.5, avg_price=100.5, total_volume=35, updated_at=now, source="stream")
    unhealthy = app_ns["calculate_daytrade_metrics"](bars, snap, now_tw=now)
    assert not unhealthy["_daytrade_adaptive"]
    bars.attrs["stock_health"] = ""
    healthy = app_ns["calculate_daytrade_metrics"](bars, snap, now_tw=now)
    assert healthy["_daytrade_adaptive"] and healthy["_daytrade_confirmation"] == "多頭"

    near = app_ns["calculate_entry_confidence"](75, "🟡 接近觸發", 100, "進 101｜停 99｜目 104", "多頭", "🟢 即時")
    assert near["score"] == 75
    pb = app_ns["calculate_entry_confidence"](75, "🔵 回測確認", 100, "進 101｜停 99｜目 104", "多頭", "🟢 即時")
    assert pb["score"] == 80


@pytest.mark.parametrize("sign", [1, -1])
def test_sd6_fast_fail_and_upgraded_profit_lock_preserve_legacy(sign):
    plan = seed(short=sign < 0, 策略版本=SD6_VERSION, 進場價=100, 停損價=100 - sign * 10, 目標價=100 + sign * 20)
    held = mt.advance(mt.new_trade(plan), quote(100, 序號=1, 串流識別="s:0", 市場環境="偏多" if sign > 0 else "偏空"))
    start = datetime.fromisoformat(held["進場時間"])
    fill = held["模擬進場價"]
    risk = held["初始風險"]

    def tick(sec, price, seq):
        t = (start + timedelta(seconds=sec)).isoformat()
        return quote(price, 來源時間=t, 序號=seq, 串流識別="s:0")

    # Keep stream continuous through 30s, 60s, 90s (default gap_limit=30s)
    state = held
    for idx, sec in enumerate((30, 60, 90), start=2):
        state = mt.advance(state, tick(sec, fill, idx))
    # Single tick at 120s (-0.6R) does NOT exit
    one = mt.advance(state, tick(120, fill - sign * 0.6 * risk, 5))
    assert one["狀態"] == "模擬持倉" and not one["資料缺口"]
    # Second consecutive tick exits with 假突破快砍
    two = mt.advance(one, tick(121, fill - sign * 0.6 * risk, 6))
    assert two["狀態"] == "已平倉" and two["出場原因"] == "假突破快砍"

    # Legacy SD5 at 120s stays open
    sd5_plan = {**plan, "策略版本": SD6_VERSION.replace("-sd6-", "-sd5-")}
    sd5_held = mt.advance(mt.new_trade(sd5_plan), quote(100, 序號=1, 串流識別="s:0"))
    sd5_t = datetime.fromisoformat(sd5_held["進場時間"])
    for idx, sec in enumerate((30, 60, 90), start=2):
        sd5_held = mt.advance(sd5_held, quote(sd5_held["模擬進場價"], 來源時間=(sd5_t + timedelta(seconds=sec)).isoformat(), 序號=idx, 串流識別="s:0"))
    sd5_1 = mt.advance(sd5_held, quote(sd5_held["模擬進場價"] - sign * 0.6 * sd5_held["初始風險"], 來源時間=(sd5_t + timedelta(seconds=120)).isoformat(), 序號=5, 串流識別="s:0"))
    sd5_2 = mt.advance(sd5_1, quote(sd5_held["模擬進場價"] - sign * 0.6 * sd5_held["初始風險"], 來源時間=(sd5_t + timedelta(seconds=121)).isoformat(), 序號=6, 串流識別="s:0"))
    assert sd5_2["狀態"] == "模擬持倉" and not sd5_2["資料缺口"]

    # Upgraded staged lock curve on SD6
    assert stock_day.floor_distance(0.40 * 10, 10, 0.5, 0.55, staged_v6=True) is None
    assert stock_day.floor_distance(0.45 * 10, 10, 0.5, 0.55, staged_v6=True) == pytest.approx(-4.5)
    assert stock_day.floor_distance(0.60 * 10, 10, 0.5, 0.55, staged_v6=True) == pytest.approx(0.5)
    assert stock_day.floor_distance(0.85 * 10, 10, 0.5, 0.55, staged_v6=True) == pytest.approx(4.0)
    assert stock_day.floor_distance(1.15 * 10, 10, 0.5, 0.55, staged_v6=True) == pytest.approx(7.0)
    assert stock_day.floor_distance(1.60 * 10, 10, 0.5, 0.55, staged_v6=True) == pytest.approx(11.5)

    # SD5 curve unchanged at 1.25R -> 0.3R (not 0.7R)
    assert stock_day.floor_distance(1.25 * 10, 10, 0.5, 0.55) == pytest.approx(3.0)


@pytest.mark.parametrize("session_start", ["2026-12-22 09:00", "2026-12-22 15:00"])
@pytest.mark.parametrize("side", [1, -1])
def test_futures_fd2_pullback_orb_failure_and_adverse_guard(app_ns, session_start, side):
    direction = "偏多" if side > 0 else "偏空"
    # Build realistic pullback kbars inside rising/falling VWAP band (day and night sessions)
    moves = [0.0, 0.3, 0.7, 1.1, 1.5, 1.9, 2.2, 2.5, 2.3, 2.0, 1.7, 1.65, 1.75]
    vols = [100, 100, 100, 120, 120, 150, 150, 180, 90, 80, 70, 70, 110]
    closes = [80.0 + side * m for m in moves]
    highs = [c + 0.25 for c in closes]
    lows = [c - 0.25 for c in closes]
    bars = _make_bars(closes, highs, lows, vols, start=session_start)
    vwap = float((((bars["High"] + bars["Low"] + bars["Close"]) / 3) * bars["Volume"]).sum() / bars["Volume"].sum())
    guard = vwap_guard(bars, closes[-1], vwap, 0.1)
    assert guard["pullback_zone"] and guard["pullback_side"] == ("long" if side > 0 else "short")
    setup = futures_day.plan_intraday_setup(
        bars, closes[-1], vwap, 0.5, 0.1, direction, guard, 88.0, 72.0, "盤整",
        lambda v: round(v, 1), app_ns["clamp_futures_intraday_levels"],
    )
    assert setup is not None and setup["label"] == "期貨VWAP回測承接"
    assert abs(setup["target"] - setup["entry"]) / abs(setup["entry"] - setup["stop"]) + 1e-9 >= 1.3

    # ORB failure reversal (20 bars) with opening range [98.5, 101.5]
    orb_closes = [100.0 + side * (-0.5)] * 15 + [100.0 - side * 1.2, 100.0 - side * 1.1, 100.0 + side * 0.4, 100.0 + side * 0.6, 100.0 + side * 0.8]
    orb_highs = [c + (0.6 if i in (15, 16) and side < 0 else 0.25) for i, c in enumerate(orb_closes)]
    orb_lows = [c - (0.6 if i in (15, 16) and side > 0 else 0.25) for i, c in enumerate(orb_closes)]
    orb_highs[0] = 101.5
    orb_lows[0] = 98.5
    orb_bars = _make_bars(orb_closes, orb_highs, orb_lows, [100] * len(orb_closes), start=session_start)
    # Put extreme poke beyond opening range in post-OR bars
    if side < 0:
        orb_bars.iloc[15, orb_bars.columns.get_loc("High")] = 102.0
    else:
        orb_bars.iloc[15, orb_bars.columns.get_loc("Low")] = 98.0
    orb_vwap = 100.0
    orb_guard = {"ready": True, "pullback_zone": False, "reason": "", "crosses": 1}
    orb = futures_day.plan_intraday_setup(
        orb_bars, orb_closes[-1], orb_vwap, 0.4, 0.1, direction, orb_guard, 110.0, 90.0, "盤整",
        lambda v: round(v, 1), app_ns["clamp_futures_intraday_levels"],
    )
    assert orb is not None and orb["label"] == "開盤假突破反轉"

    # Adverse market blocks ORB failure and blind breakout in calculate_futures_strategy_levels
    orb_adverse = futures_day.plan_intraday_setup(
        orb_bars, orb_closes[-1], orb_vwap, 0.4, 0.1, direction, orb_guard, 110.0, 90.0,
        "偏空" if side > 0 else "偏多", lambda v: round(v, 1), app_ns["clamp_futures_intraday_levels"],
    )
    assert orb_adverse is None or orb_adverse["label"] != "開盤假突破反轉"


def test_futures_fd2_near_limit_rescue_and_model_execution(tmp_path):
    # Near-limit pullback rescue degrades cleanly without immediate fill above VWAP
    rescue = futures_day.vwap_pullback_rescue(
        100.3, 100.0, 0.3, 0.1, 1, 110.0, 90.0,
        lambda v: round(v, 1), lambda e, s, t, u, d, tk: (e, s, t),
    )
    assert rescue is not None and rescue["label"] == "期貨VWAP回測承接"
    # Way above VWAP -> None (do not publish chase fill)
    assert futures_day.vwap_pullback_rescue(
        108.0, 100.0, 0.3, 0.1, 1, 110.0, 90.0,
        lambda v: round(v, 1), lambda e, s, t, u, d, tk: (e, s, t),
    ) is None

    # FD2 execution: 12-min expiry, fast-fail, staged profit lock, 60s stop retry
    plan = seed(market="期貨", 策略版本=FD2_VERSION, 進場價=100.0, 停損價=96.0, 目標價=108.0, 跳動點=0.1, 乘數=2000, 期交稅率=0.00002)
    held = mt.advance(mt.new_trade(plan), quote(100.0, 序號=1, 串流識別="f:0", 市場環境="偏多"))
    assert held["狀態"] == "模擬持倉" and held["保本門檻R"] == 0.55
    t0 = datetime.fromisoformat(held["進場時間"])
    for idx, sec in enumerate((30, 60, 90), start=2):
        held = mt.advance(held, quote(100.0, 來源時間=(t0 + timedelta(seconds=sec)).isoformat(), 序號=idx, 串流識別="f:0"))
    f1 = mt.advance(held, quote(97.5, 來源時間=(t0 + timedelta(seconds=120)).isoformat(), 序號=5, 串流識別="f:0"))
    assert f1["狀態"] == "模擬持倉" and not f1["資料缺口"]
    f2 = mt.advance(f1, quote(97.5, 來源時間=(t0 + timedelta(seconds=121)).isoformat(), 序號=6, 串流識別="f:0"))
    assert f2["狀態"] == "已平倉" and f2["出場原因"] == "假突破快砍"

    # Legacy futures trade (no -fd2) keeps 1R protection and no fast-fail
    legacy = {**plan, "策略版本": "V1.2-exec2-legacy"}
    leg_held = mt.advance(mt.new_trade(legacy), quote(100.0, 序號=1, 串流識別="f:0"))
    lt0 = datetime.fromisoformat(leg_held["進場時間"])
    for idx, sec in enumerate((30, 60, 90), start=2):
        leg_held = mt.advance(leg_held, quote(100.0, 來源時間=(lt0 + timedelta(seconds=sec)).isoformat(), 序號=idx, 串流識別="f:0"))
    leg_1 = mt.advance(leg_held, quote(97.5, 來源時間=(lt0 + timedelta(seconds=120)).isoformat(), 序號=5, 串流識別="f:0"))
    leg_2 = mt.advance(leg_1, quote(97.5, 來源時間=(lt0 + timedelta(seconds=121)).isoformat(), 序號=6, 串流識別="f:0"))
    assert leg_2["狀態"] == "模擬持倉" and leg_2.get("保利價") is None and not leg_2["資料缺口"]

    # 60s stop retry cooldown
    prev = {**plan, "出場原因": "停損"}
    assert futures_day.retry_reason(prev, {**plan, "進場價": 100.5}, {"VWAP": 100.0}, 59)
    assert futures_day.retry_reason(prev, plan, {"VWAP": 99.0}, 60)
    assert not futures_day.retry_reason(prev, {**plan, "進場價": 100.5}, {"VWAP": 100.0}, 60)

    # 12-min expiry for waiting FD2
    waiting = mt.new_trade(plan)
    expired = mt.advance(waiting, quote(99.5, 來源時間=(mt.stamp(plan["建立時間"] if "建立時間" in plan else plan["來源時間"]) + timedelta(seconds=721)).isoformat(), 序號=1, 串流識別="f:0"))
    assert expired["狀態"] == "訊號失效" and "12分鐘" in expired["訊號失效原因"]


def test_futures_spread_gate_in_model_tracking_samples(app_ns):
    now = datetime.now()
    rows = pd.DataFrame([{
        "契約鍵": "CDF:202612", "期貨代碼": "CDF", "契約月份": "202612", "名稱": "台積電期貨",
        "商品類型": "股票", "乘數": 2000, "收盤價": 100.0, "買價": 99.5, "賣價": 102.0,
        "方向": "偏多", "進出場點位": "進 100.5｜停 98.5｜目 104.0", "訊號狀態": "🟡 等待",
        "觸發條件": "VWAP／均線回測止穩轉折", "報價時間": now.strftime("%Y/%m/%d %H:%M:%S"),
        "策略類型": "回測承接型", "策略情境": "期貨VWAP回測承接", "進場型態識別": "期貨VWAP回測承接|100.4",
    }])
    config = {"rules_version": FD2_VERSION, "costs": mt.DEFAULT_COSTS, "fee_schedule": {}, "market_bias": "偏多"}
    app_ns["enrich_futures_strategy_rows"] = lambda r, *a, **kw: r
    app_ns["model_market_open"] = lambda *a, **kw: True
    app_ns["parse_strategy_data_time"] = lambda s: pd.Timestamp(s)
    app_ns["parse_trade_plan_numbers"] = lambda text: {"entry": 100.5, "stop": 98.5, "target": 104.0}
    app_ns["strategy_execution_terms"] = lambda row, *a: {"跳動點": 0.5, "乘數": 2000, "期交稅率": 0.00002, "成本設定": mt.DEFAULT_COSTS}
    app_ns["check_plan_execution"] = lambda *a: {"未建立原因": "", "原始RR": 1.75, "淨RR": 1.5, "計畫可執行性": "通過"}
    app_ns["MODEL_VERSION"] = mt.VERSION
    app_ns["PROTECTION_POLICY"] = mt.PROTECTION_POLICY
    app_ns["DEFAULT_COSTS"] = mt.DEFAULT_COSTS
    signals, quotes = app_ns["model_tracking_samples"](rows, False, "當沖", "自動", config, 2)
    assert not signals and "價差" in quotes["期貨|CDF:202612"]["候選診斷"]["未建立原因"]
    assert quotes["期貨|CDF:202612"]["策略情境"] == "期貨VWAP回測承接"


def test_synthetic_comparison_sd6_and_fd2_reduce_giveback_and_unlock_pullbacks(app_ns):
    # Peak 1.25R giveback comparison: SD5 keeps +0.30R vs SD6/FD2 keeps +0.70R
    assert stock_day.floor_distance(1.25 * 10, 10, 0.5, 0.55, staged_v6=True) > stock_day.floor_distance(1.25 * 10, 10, 0.5, 0.55)
    assert futures_day.floor_distance(1.25 * 10, 10, 0.5, 0.55) == pytest.approx(7.0)

    # Pullback + extended daily scenario: SD6 enters where SD5 blocks
    row = {
        "代號": "2330", "收盤價": 80.8, "_ma5": 79.0, "_risk_ma20": 78.0, "_risk_atr14": 4.0,
        "_交易日漲停價": 88.0, "_交易日跌停價": 72.0, "_daytrade_data_time": "2026/12/22 10:15:00",
        "_daytrade_open_confirmed": True, "_daytrade_adaptive": True, "_daytrade_phase": "開盤區間完成",
        "_daytrade_open": 79.5, "_daytrade_vwap": 80.0, "_daytrade_close": 80.8,
        "_daytrade_or_high": 83.5, "_daytrade_or_low": 78.5,
        "_daytrade_session_high": 82.2, "_daytrade_session_low": 79.0,
        "_daytrade_pullback_low": 79.6, "_daytrade_pullback_high": 81.4,
        "_daytrade_last_bar_high": 81.0, "_daytrade_last_bar_low": 79.6,
        "_daytrade_last_bar_close": 80.8, "_daytrade_prev_bar_close": 80.4,
        "_daytrade_volume_ratio": 0.75, "_daytrade_recent_volume_ratio": 0.95,
        "_daytrade_confirmation": "", "_daytrade_guard_ready": False,
        "_daytrade_guard_pullback_zone": True, "_daytrade_guard_pullback_side": "long",
        "_daytrade_guard_crosses": 1, "_daytrade_guard_reason": "均價緩衝區內，等待有效突破",
        "_stock_market_bias": "偏多", "_daytrade_daily_extended": True,
    }
    res = app_ns["calculate_daytrade_filter_result"](row, "多頭", market_lists_updated=True)
    assert res["eligible"] and res["stock_setup"]["label"] == "VWAP回測轉折"
    assert res["stock_setup"]["entry"] - res["stock_setup"]["stop"] <= 0.65 * 4.0


def test_futures_fd2_end_to_end_calculate_levels(app_ns, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = app_ns["pytz"].timezone("Asia/Taipei").localize(cls(2026, 12, 22, 10, 0))
            return value if tz else value.replace(tzinfo=None)

    monkeypatch.setitem(app_ns, "datetime", Clock)
    calc = app_ns["calculate_futures_strategy_levels"]

    # 1. Pullback-zone override returns valid 期貨VWAP回測承接 instead of blocking in VWAP band
    moves = [0.0, 0.3, 0.7, 1.1, 1.5, 1.9, 2.2, 2.5, 2.3, 2.0, 1.7, 1.65, 1.75]
    vols = [100, 100, 100, 120, 120, 150, 150, 180, 90, 80, 70, 70, 110]
    pb_closes = [80.0 + m for m in moves]
    pb_bars = _make_bars(pb_closes, [c + 0.25 for c in pb_closes], [c - 0.25 for c in pb_closes], vols)
    pb_row = {
        "期貨代碼": "CDF", "商品類型": "股票", "收盤價": pb_closes[-1], "開盤價": pb_closes[0],
        "當日高": max(pb_bars["High"]), "當日低": min(pb_bars["Low"]),
        "當日漲停價": 88.0, "當日跌停價": 72.0,
    }
    pb_res = calc(pb_row, "當沖", "自動", pb_bars, None, "盤整")
    assert pb_res.get("策略情境") == "期貨VWAP回測承接"
    assert pb_res["進出場點位"].startswith("進 ")

    # 2. 12-bar consolidation box returns 結構壓縮突破 when market_bias is neutral
    box_closes = [80.0, 80.5, 81.0, 81.5, 81.5, 81.6, 81.5, 81.6, 81.5, 81.6, 81.5, 81.6, 81.5, 81.6, 81.5, 81.8]
    box_highs = [c + 0.1 for c in box_closes[:-1]] + [81.8]
    box_lows = [c - 0.1 for c in box_closes]
    box_bars = _make_bars(box_closes, box_highs, box_lows, [100] * len(box_closes))
    box_row = {
        "期貨代碼": "CDF", "商品類型": "股票", "收盤價": box_closes[-1], "開盤價": box_closes[0],
        "當日高": max(box_highs), "當日低": min(box_lows),
        "當日漲停價": 88.0, "當日跌停價": 72.0,
    }
    box_res = calc(box_row, "當沖", "自動", box_bars, None, "盤整")
    assert box_res.get("策略情境") == "結構壓縮突破"
    assert box_res["進出場點位"].startswith("進 ")

    # 3. Adverse market_bias vetoes blind breakout
    veto_res = calc(box_row, "當沖", "自動", box_bars, None, "偏空")
    assert veto_res["進出場點位"] == "等待｜逆勢突破等回測守穩"
    assert veto_res["方向"] == "觀望"

    # 4a. Near-limit fallback rescues via vwap_pullback_rescue when close is near VWAP
    rescue_closes = [80.0] * 14 + [80.3]
    rescue_highs = [80.2] * 13 + [82.0, 80.4]
    rescue_lows = [79.9] * 13 + [79.8, 80.1]
    rescue_bars = _make_bars(rescue_closes, rescue_highs, rescue_lows, [100] * len(rescue_closes))
    rescue_row = {
        "期貨代碼": "CDF", "商品類型": "股票", "收盤價": 80.3, "開盤價": 80.0,
        "當日高": 82.0, "當日低": 79.8, "當日漲停價": 81.8, "當日跌停價": 72.0,
        "_live_vwap": 80.0,
    }
    rescue_res = calc(rescue_row, "當沖", "偏多", rescue_bars, None, "偏多")
    assert rescue_res.get("策略情境") == "期貨VWAP回測承接"
    assert rescue_res["觸發條件"] == "接近漲跌停，改等均價回測確認"
    assert rescue_res["進出場點位"].startswith("進 ")

    # 4b. Near-limit chased far above VWAP degrades to wait without chase fill
    chase_closes = [80.0, 80.5, 81.0, 81.5, 81.8, 81.9]
    chase_bars = _make_bars(chase_closes, [c + 0.1 for c in chase_closes], [c - 0.1 for c in chase_closes], [100] * len(chase_closes))
    chase_row = {
        "期貨代碼": "CDF", "商品類型": "股票", "收盤價": 81.9, "開盤價": 80.0,
        "當日高": 82.0, "當日低": 79.9, "當日漲停價": 82.1, "當日跌停價": 72.0,
        "_live_vwap": 80.0,
    }
    chase_res = calc(chase_row, "當沖", "偏多", chase_bars, None, "偏多")
    assert chase_res["進出場點位"].startswith("等待｜接近漲跌停，改等回測均價")
    assert chase_res["方向"] == "觀望"


@pytest.mark.parametrize("kind", ["stock", "futures"])
@pytest.mark.parametrize("sign", [1, -1])
def test_staged_profit_lock_end_to_end_sd6_and_fd2(kind, sign):
    if kind == "stock":
        version = SD6_VERSION
        legacy_version = SD6_VERSION.replace("-sd6-", "-sd5-")
        plan = seed(short=sign < 0, 策略版本=version, 進場價=100.0, 停損價=100.0 - sign * 10.0, 目標價=100.0 + sign * 25.0)
        stream = "s:0"
    else:
        version = FD2_VERSION
        legacy_version = "V1.2-exec2-legacy"
        plan = seed(
            market="期貨", short=sign < 0, 策略版本=version,
            進場價=100.0, 停損價=100.0 - sign * 10.0, 目標價=100.0 + sign * 25.0,
            跳動點=0.1, 乘數=2000, 期交稅率=0.00002,
        )
        stream = "f:0"

    bias = "偏多" if sign > 0 else "偏空"
    held = mt.advance(mt.new_trade(plan), quote(100.0, 序號=1, 串流識別=stream, 市場環境=bias))
    assert held["狀態"] == "模擬持倉" and held["保本門檻R"] == 0.55
    fill = held["模擬進場價"]
    risk = held["初始風險"]
    t0 = datetime.fromisoformat(held["進場時間"])

    def step(state, sec, r_multiple, seq):
        price = round(fill + sign * r_multiple * risk, 4)
        return mt.advance(state, quote(price, 來源時間=(t0 + timedelta(seconds=sec)).isoformat(), 序號=seq, 串流識別=stream))

    s40 = step(held, 10, 0.40, 2)
    assert s40["保利狀態"] == "未啟動" and s40.get("保利價") is None

    s45 = step(s40, 20, 0.451, 3)
    assert s45["保利狀態"] == "縮減風險" and s45.get("保利價") is not None
    assert sign * (s45["保利價"] - (fill - sign * 0.45 * risk)) >= -1e-6

    # Pulling back to the 0.45R risk-reduction floor exits as 停損, not 移動保利
    floor_hit = mt.advance(s45, quote(s45["保利價"], 來源時間=(t0 + timedelta(seconds=25)).isoformat(), 序號=4, 串流識別=stream))
    assert floor_hit["狀態"] == "已平倉" and floor_hit["出場原因"] == "停損"

    s60 = step(s45, 30, 0.60, 4)
    assert s60["保利狀態"] == "保利中" and sign * (s60["保利價"] - fill) >= 0

    s85 = step(s60, 40, 0.851, 5)
    assert sign * (s85["保利價"] - fill) >= 0.40 * risk - 1e-6

    s115 = step(s85, 50, 1.151, 6)
    assert sign * (s115["保利價"] - fill) >= 0.70 * risk - 1e-6

    s160 = step(s115, 60, 1.601, 7)
    assert sign * (s160["保利價"] - fill) >= 1.15 * risk - 1e-6

    # Legacy SD5 / pre-FD2 futures do not trigger protection at 0.45R
    legacy = {**plan, "策略版本": legacy_version}
    leg_held = mt.advance(mt.new_trade(legacy), quote(100.0, 序號=1, 串流識別=stream, 市場環境=bias))
    lt0 = datetime.fromisoformat(leg_held["進場時間"])
    leg_fill, leg_risk = leg_held["模擬進場價"], leg_held["初始風險"]
    leg_45 = mt.advance(
        leg_held,
        quote(round(leg_fill + sign * 0.45 * leg_risk, 4), 來源時間=(lt0 + timedelta(seconds=20)).isoformat(), 序號=2, 串流識別=stream),
    )
    assert leg_45["保利狀態"] == "未啟動" and leg_45.get("保利價") is None


def test_apptest_strategy_explanations_render_cleanly():
    tree = ast.parse(Path("app.py").read_text(encoding="utf-8"))
    parts = ["import streamlit as st"]
    for name in ("render_stock_strategy_explanation", "render_futures_strategy_explanation"):
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
        parts.append(ast.unparse(node))
    parts.append("render_stock_strategy_explanation()\nrender_futures_strategy_explanation()\n")
    at = AppTest.from_string("\n\n".join(parts)).run()
    assert not at.exception
    rendered = "\n".join(m.value for m in at.markdown)
    for token in ("SD6", "VWAP 回測轉折", "FD2", "買賣價差"):
        assert token in rendered

