"""Regression tests for pure calculation helpers without starting Streamlit UI."""

import ast
import calendar
import html
import io
import itertools
import json
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as dt_time, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin

from model_tracking import PROTECTION_POLICY, entry_economics, executable_entry_band, normalize_costs

import numpy as np
import pandas as pd
import pytest
import pytz
import plotly.graph_objects as go
from bs4 import BeautifulSoup
from plotly.subplots import make_subplots
from market_automation import attach_macro_results, data_version, index_scenario, macro_results, merge_company_sections, merge_macro_results, vwap_guard


APP_PATH = Path(__file__).parents[1] / "app.py"
APPS_SCRIPT_PATH = Path(__file__).parents[1] / "google_apps_script.gs"


def load_app_symbols(*names):
    """Compile selected top-level helpers so importing app.py cannot render the UI."""
    names = set(names) | {"stock_daily_pattern", "STOCK_PATTERN_RULES", "merge_stock_preferences", "_newer_timestamped_state", "_state_updated_at",
                          "_stored_auto_time", "strategy_execution_terms", "check_plan_execution", "CATHAY_FEE_DEFAULTS", "cathay_futures_fee"}
    tree = ast.parse(APP_PATH.read_text(encoding="utf-8"))
    selected = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            selected.append(node)
        elif isinstance(node, ast.Assign):
            targets = {target.id for target in node.targets if isinstance(target, ast.Name)}
            if targets.intersection(names):
                selected.append(node)
    namespace = {
        "PROTECTION_POLICY": PROTECTION_POLICY, "entry_economics": entry_economics, "executable_entry_band": executable_entry_band, "normalize_costs": normalize_costs,
        "calendar": calendar,
        "html": html,
        "io": io,
        "itertools": itertools,
        "date": date,
        "datetime": datetime,
        "dt_time": dt_time,
        "timedelta": timedelta,
        "Decimal": Decimal,
        "ROUND_CEILING": ROUND_CEILING,
        "ROUND_FLOOR": ROUND_FLOOR,
        "ROUND_HALF_UP": ROUND_HALF_UP,
        "BeautifulSoup": BeautifulSoup,
        "json": json,
        "math": math,
        "np": np,
        "pd": pd,
        "pytz": pytz,
        "go": go,
        "make_subplots": make_subplots,
        "re": re,
        "threading": threading,
        "time": time,
        "ThreadPoolExecutor": ThreadPoolExecutor,
        "as_completed": as_completed,
        "urljoin": urljoin,
        "st": SimpleNamespace(cache_data=lambda **kwargs: lambda function: function),
        "vwap_guard": vwap_guard, "merge_company_sections": merge_company_sections,
        "data_version": data_version, "macro_results": macro_results,
        "attach_macro_results": attach_macro_results, "index_scenario": index_scenario,
        "merge_macro_results": merge_macro_results,
    }
    module = ast.fix_missing_locations(ast.Module(body=selected, type_ignores=[]))
    exec(compile(module, APP_PATH, "exec"), namespace)
    return namespace


DATE_SYMBOLS = (
    "get_holidays", "is_market_closed_func", "adjust_to_next_market_day",
    "get_near_month_futures_settlement", "futures_expiry_date",
    "get_txo_target_contract_specs",
)


def test_february_2026_expiry_moves_to_next_trading_day():
    symbols = load_app_symbols(*DATE_SYMBOLS)
    expected = date(2026, 2, 23)
    assert symbols["futures_expiry_date"]("202602") == expected
    assert symbols["get_near_month_futures_settlement"](date(2026, 2, 10)) == expected
    monthly = symbols["get_txo_target_contract_specs"]("月選", date(2026, 2, 10))[0]
    assert monthly["delivery_month"] == "202602"
    assert monthly["expiry"] == expected


def test_stock_limit_prices_are_decimal_tick_exact():
    symbols = load_app_symbols("get_tick_size", "calculate_limits")
    calculate_limits = symbols["calculate_limits"]
    assert calculate_limits(1.10) == (1.21, 0.99)
    assert calculate_limits(1.90) == (2.09, 1.71)
    assert calculate_limits(4.10) == (4.51, 3.69)
    assert calculate_limits(10.50) == (11.55, 9.45)


def test_stock_strategy_note_analysis_stays_inside_next_open_range():
    symbols = load_app_symbols(
        "get_tick_size", "calculate_limits", "fmt_price",
        "generate_note_from_points", "filter_strategy_note_points",
    )
    points = [
        {"val": 89, "tag": "低"}, {"val": 90, "tag": ""},
        {"val": 100, "tag": "多"}, {"val": 110, "tag": ""},
        {"val": 111, "tag": "高"},
    ]
    filtered = symbols["filter_strategy_note_points"](points, 100)
    note, auto_note = symbols["generate_note_from_points"](filtered, "", False)
    assert [point["val"] for point in filtered] == [90, 100, 110]
    assert note == auto_note == "90-🔴100多-110"


def test_stock_strategy_note_matches_limit_and_new_high_low_rules():
    symbols = load_app_symbols(
        "_safe_number", "get_tick_size", "apply_tick_rules", "apply_sr_rules",
        "calculate_limits", "detect_stock_candle_limit_touch", "fmt_price",
        "generate_note_from_points", "filter_strategy_note_points",
        "build_stock_strategy_points",
    )

    def note(rows):
        points, _ = symbols["build_stock_strategy_points"](pd.DataFrame(rows))
        return symbols["generate_note_from_points"](points, "", False)[0]

    assert note([
        {"Open": 158, "High": 229.5, "Low": 150, "Close": 158},
        {"Open": 160, "High": 190, "Low": 155, "Close": 160},
        {"Open": 161.5, "High": 185, "Low": 157, "Close": 161.5},
        {"Open": 175, "High": 190, "Low": 170, "Close": 180},
        {"Open": 183, "High": 198, "Low": 178.5, "Close": 198},
    ]) == "🔴171.5多-178.5-183-漲停198-203.5"

    assert note([
        {"Open": 96, "High": 101, "Low": 94, "Close": 96},
        {"Open": 97, "High": 102, "Low": 95, "Close": 97},
        {"Open": 99.5, "High": 102.5, "Low": 96, "Close": 99.5},
        {"Open": 96, "High": 102, "Low": 95, "Close": 95.5},
        {"Open": 100, "High": 103, "Low": 99, "Close": 102},
    ]) == "🔴98多-99-100-高103-106"

    assert note([
        {"Open": 111, "High": 120, "Low": 108.5, "Close": 111},
        {"Open": 112, "High": 119, "Low": 109, "Close": 112},
        {"Open": 112.5, "High": 118, "Low": 109, "Close": 112.5},
        {"Open": 116, "High": 120, "Low": 110, "Close": 116.5},
        {"Open": 110, "High": 111, "Low": 107, "Close": 108},
    ]) == "104-低107-110-111-🟢112空"

    high_points, _ = symbols["build_stock_strategy_points"](pd.DataFrame([
        {"Open": 175, "High": 190, "Low": 170, "Close": 180},
        {"Open": 190, "High": 198, "Low": 185, "Close": 198},
    ]))
    low_points, _ = symbols["build_stock_strategy_points"](pd.DataFrame([
        {"Open": 98, "High": 105, "Low": 95, "Close": 100},
        {"Open": 95, "High": 98, "Low": 90, "Close": 90},
    ]))
    assert "漲停高" in {point["tag"] for point in high_points}
    assert "跌停低" in {point["tag"] for point in low_points}


def test_downward_tick_uses_the_lower_price_band():
    symbols = load_app_symbols("get_tick_size", "move_tick")
    assert symbols["move_tick"](10.0, -1) == 9.99


def test_rsi_for_uninterrupted_rise_is_100():
    symbols = load_app_symbols("calculate_market_temperature")
    close = np.arange(100.0, 130.0)
    frame = pd.DataFrame({"High": close + 1, "Low": close - 1, "Close": close})
    result = symbols["calculate_market_temperature"](frame)
    assert result["rsi"] == 100.0


def test_option_wall_scores_use_otm_open_interest_as_primary_signal():
    calculate = load_app_symbols("calculate_option_wall_scores")["calculate_option_wall_scores"]
    rows = [
        {"right": "P", "strike": 21900, "open_interest": 800, "volume": 100, "ask_volume": 10},
        {"right": "P", "strike": 21800, "open_interest": 5000, "volume": 500, "ask_volume": 80},
        {"right": "P", "strike": 22100, "open_interest": 99999, "volume": 9999, "ask_volume": 999},
        {"right": "C", "strike": 22100, "open_interest": 10, "volume": 5, "ask_volume": 1},
        {"right": "C", "strike": 22300, "open_interest": 20, "volume": 10, "ask_volume": 2},
    ]
    result = calculate(rows, spot=22000, window_points=700)
    assert result["support"] == 21800
    assert result["resistance"] == 22300
    assert result["support_strength"] > 0
    assert result["resistance_strength"] > 0
    assert result["balance"] > 0
    assert result["status"] == "SP 支撐偏強"
    assert 21800 < result["support_center"] < 21900
    assert 22100 < result["resistance_center"] < 22300
    assert all(row["strike"] != 22100 for row in result["rows"] if row["right"] == "P")


def test_option_wall_scores_require_both_sides_and_real_wall_evidence():
    calculate = load_app_symbols("calculate_option_wall_scores")["calculate_option_wall_scores"]
    assert calculate([
        {"right": "P", "strike": 21900, "open_interest": 100},
    ], spot=22000) is None
    assert calculate([
        {"right": "P", "strike": 21900},
        {"right": "C", "strike": 22100},
    ], spot=22000) is None


def test_option_flow_strength_maps_call_put_trade_sides():
    symbols = load_app_symbols("_safe_number", "calculate_option_flow_strength")
    calculate = symbols["calculate_option_flow_strength"]
    result = calculate([
        {"right": "C", "active_buy": 70, "active_sell": 30},
        {"right": "P", "active_buy": 20, "active_sell": 80},
    ])
    assert result["BC"] == 70
    assert result["SC"] == 30
    assert result["BP"] == 20
    assert result["SP"] == 80
    assert result["bullish"] == 150
    assert result["bearish"] == 50
    assert result["bullish_share"] == 75
    assert round(result["seller_share"], 6) == 55
    assert result["status"] == "偏多"
    assert calculate([
        {"right": "C", "active_buy": 70, "active_sell": 30},
    ]) is None


def test_option_flow_operation_advice_matches_direction_and_seller_context():
    symbols = load_app_symbols(
        "_safe_number", "calculate_option_flow_strength", "build_option_flow_operation_advice",
    )
    calculate = symbols["calculate_option_flow_strength"]
    advice = symbols["build_option_flow_operation_advice"]
    bullish = advice(calculate([
        {"right": "C", "active_buy": 70, "active_sell": 30},
        {"right": "P", "active_buy": 20, "active_sell": 80},
    ]))
    assert bullish["tone"] == "bullish"
    assert "support" not in bullish["operation"].lower()
    assert bullish["seller_note"]

    neutral = advice(calculate([
        {"right": "C", "active_buy": 50, "active_sell": 50},
        {"right": "P", "active_buy": 50, "active_sell": 50},
    ]))
    assert neutral["tone"] == "neutral"
    assert neutral["operation"] != bullish["operation"]


def test_option_flow_direction_combines_recent_flow_price_and_walls():
    symbols = load_app_symbols(
        "_safe_number", "calculate_txo_cumulative_flow_series",
        "calculate_option_flow_direction",
    )
    calculate = symbols["calculate_option_flow_direction"]
    start = datetime(2026, 9, 1, 9, 0, 0)
    history = [
        {"time": start, "spot": 22000, "BC": 0, "BP": 0, "SC": 0, "SP": 0},
        {"time": start + timedelta(minutes=10), "spot": 22030,
         "BC": 70, "BP": 10, "SC": 20, "SP": 30},
        {"time": start + timedelta(minutes=16), "spot": 22080,
         "BC": 120, "BP": 15, "SC": 30, "SP": 60},
    ]
    result = calculate(history, {"balance": 20})
    assert result["status"] == "偏多確認"
    assert result["bullish_votes"] == 4
    assert result["dominant_votes"] == 4
    assert [signal["label"] for signal in result["signals"]] == [
        "5分鐘", "15分鐘", "台指期", "牆面",
    ]


def test_expanded_option_pressure_uses_twelve_official_strikes_each_side():
    symbols = load_app_symbols("build_txo_expanded_pressure_rows")
    expand = symbols["build_txo_expanded_pressure_rows"]
    expiry = date(2026, 9, 4)
    official = []
    for index in range(15):
        official.extend([
            {"expiry": expiry, "right": "P", "strike": 22000 - index * 50,
             "open_interest": 100 + index, "volume": 10 + index, "last": 20},
            {"expiry": expiry, "right": "C", "strike": 22000 + index * 50,
             "open_interest": 200 + index, "volume": 20 + index, "last": 30},
        ])
    live = [{
        "right": "C", "strike": 22000, "volume": 999,
        "ask_volume": 18, "last": 31,
    }]
    rows = expand(live, official, expiry, 22000)
    assert len([row for row in rows if row["right"] == "P"]) == 12
    assert len([row for row in rows if row["right"] == "C"]) == 12
    at_money_call = next(
        row for row in rows if row["right"] == "C" and row["strike"] == 22000
    )
    assert at_money_call["volume"] == 999
    assert at_money_call["ask_volume"] == 18


def test_option_flow_tracker_uses_per_contract_baselines_and_ignores_counter_resets():
    symbols = load_app_symbols(
        "_stream_number", "_stream_datetime", "_apply_txo_flow_counter_update",
    )
    apply_update = symbols["_apply_txo_flow_counter_update"]
    start = datetime(2026, 9, 1, 9, 0, 0)
    tracker = {
        "active_codes": {
            "CALL": {"right": "C"},
            "PUT": {"right": "P"},
        },
        "baselines": {},
        "components": {"BC": 0.0, "BP": 0.0, "SC": 0.0, "SP": 0.0},
    }
    assert apply_update(tracker, "CALL", 100, 50, start) is False
    assert tracker["components"] == {"BC": 0.0, "BP": 0.0, "SC": 0.0, "SP": 0.0}
    assert apply_update(tracker, "CALL", 112, 57, start + timedelta(seconds=1)) is True
    assert tracker["components"]["BC"] == 12
    assert tracker["components"]["SC"] == 7
    # A newly selected Put starts from its current counter and cannot jump.
    assert apply_update(tracker, "PUT", 800, 900, start + timedelta(seconds=2)) is False
    assert apply_update(tracker, "PUT", 805, 911, start + timedelta(seconds=3)) is True
    assert tracker["components"]["BP"] == 5
    assert tracker["components"]["SP"] == 11
    # Exchange counter reset replaces the baseline without subtracting flow.
    assert apply_update(tracker, "CALL", 2, 1, start + timedelta(seconds=4)) is False
    assert tracker["components"]["BC"] == 12
    assert tracker["components"]["SC"] == 7


def test_option_flow_tracker_treats_zero_to_day_total_as_warmup_seed():
    symbols = load_app_symbols(
        "_stream_number", "_stream_datetime", "_apply_txo_flow_counter_update",
    )
    apply_update = symbols["_apply_txo_flow_counter_update"]
    tracker = {
        "active_codes": {"CALL": {"right": "C"}},
        "baselines": {},
        "components": {"BC": 0.0, "BP": 0.0, "SC": 0.0, "SP": 0.0},
    }
    start = datetime(2026, 9, 1, 20, 0, 0)
    assert apply_update(tracker, "CALL", 0, 0, start) is False
    assert apply_update(tracker, "CALL", 3800, 3100, start + timedelta(seconds=1)) is False
    assert tracker["components"]["BC"] == 0
    assert tracker["components"]["SC"] == 0
    assert apply_update(tracker, "CALL", 3804, 3102, start + timedelta(seconds=2)) is True
    assert tracker["components"]["BC"] == 4
    assert tracker["components"]["SC"] == 2


def test_option_flow_tracker_refreshes_baseline_when_selected_strikes_change():
    symbols = load_app_symbols(
        "_stream_number", "_stream_datetime", "_txo_flow_session_date",
        "_new_txo_flow_tracker", "_apply_txo_flow_counter_update",
        "register_txo_flow_tracker",
    )
    shared = {"option_flow_trackers": {}}
    lock = threading.RLock()
    symbols["get_shared_market_data_cache"] = lambda: (shared, lock)
    register = symbols["register_txo_flow_tracker"]
    apply_update = symbols["_apply_txo_flow_counter_update"]
    api = object()
    start = datetime(2026, 9, 1, 9, 0, 0)

    key = register(api, "202609|weekly", [{
        "code": "OLD_CALL", "right": "C", "strike": 22000,
        "active_buy": 100, "active_sell": 70,
    }], now=start)
    tracker = shared["option_flow_trackers"][key]
    assert tracker["baselines"]["OLD_CALL"] == {
        "buy": 100, "sell": 70, "ready": True,
    }

    register(api, "202609|weekly", [{
        "code": "NEW_CALL", "right": "C", "strike": 22100,
        "active_buy": 900, "active_sell": 800,
    }], now=start + timedelta(seconds=5))
    assert "OLD_CALL" not in tracker["baselines"]
    assert tracker["baselines"]["NEW_CALL"] == {
        "buy": 900, "sell": 800, "ready": True,
    }
    assert tracker["components"] == {"BC": 0.0, "BP": 0.0, "SC": 0.0, "SP": 0.0}

    assert apply_update(
        tracker, "NEW_CALL", 906, 803, start + timedelta(seconds=6),
    ) is True
    assert tracker["components"]["BC"] == 6
    assert tracker["components"]["SC"] == 3


def test_option_flow_series_is_continuous_intraday_accumulation():
    calculate = load_app_symbols(
        "calculate_txo_cumulative_flow_series",
    )["calculate_txo_cumulative_flow_series"]
    start = datetime(2026, 9, 1, 9, 0, 0)
    history = [
        {"time": start, "spot": 22000, "BC": 0, "BP": 0, "SC": 0, "SP": 0},
        {"time": start + timedelta(seconds=5), "spot": 22005, "BC": 10, "BP": 4, "SC": 6, "SP": 8},
        {"time": start + timedelta(seconds=35), "spot": 22018, "BC": 25, "BP": 9, "SC": 11, "SP": 17},
    ]
    result = calculate(history)
    assert list(result["bullish_curve"]) == [0, 18, 42]
    assert list(result["bearish_curve"]) == [0, -10, -20]
    assert list(result["seller_curve"]) == [0, 14, 28]
    assert list(result["net_force"]) == [0, 8, 22]


def test_option_flow_chart_uses_curves_with_readable_txf_scale():
    symbols = load_app_symbols(
        "calculate_txo_cumulative_flow_series", "build_txo_flow_history_chart",
    )
    start = datetime(2026, 9, 1, 9, 0, 0)
    history = [
        {"time": start, "spot": 22000, "BC": 0, "BP": 0, "SC": 0, "SP": 0},
        {"time": start + timedelta(seconds=5), "spot": 22002, "BC": 5, "BP": 2, "SC": 3, "SP": 4},
    ]
    figure = symbols["build_txo_flow_history_chart"](history)
    txf_trace = next(trace for trace in figure.data if trace.name == "台指期")
    assert txf_trace.yaxis == "y2"
    assert all(trace.line.shape == "spline" for trace in figure.data)
    assert all(trace.line.smoothing == 0.6 for trace in figure.data)
    assert list(figure.layout.yaxis2.range) == [21950, 22052]


def test_strategy_market_environment_distinguishes_sideways_and_unconfirmed():
    symbols = load_app_symbols(
        "_safe_number", "calculate_market_alignment",
        "strategy_market_environment_from_inputs",
    )
    build = symbols["strategy_market_environment_from_inputs"]
    align = symbols["calculate_market_alignment"]
    live = build({"price": 22000, "change_pct": 0.1, "contract_code": "TXFI6"})
    assert live["bias"] == "盤整"
    assert live["confirmed"] is True
    assert align("多頭", live["bias"]) == "⚪ 盤整"
    missing = build(None, [])
    assert missing["bias"] == "未確認"
    assert missing["confirmed"] is False
    assert align("多頭", missing["bias"]) == "⚪ 未確認"
    fallback = build(None, [{
        "期貨代碼": "TX", "契約月份": "202609", "漲跌幅": -0.8,
        "月份順位": 0, "資料日期": "2026-09-01",
    }])
    assert fallback["bias"] == "偏空"
    assert align("空頭", fallback["bias"]) == "🟢 同向"


def test_stock_market_environment_updates_from_stream_and_labels_old_quotes():
    symbols = load_app_symbols(
        "_safe_number", "_stream_datetime", "fresh_strategy_stream_quote",
        "get_live_futures_snapshot", "strategy_market_environment_from_inputs",
        "resolve_strategy_market_environment",
    )
    now = datetime(2026, 11, 18, 10)
    quote = SimpleNamespace(close=22000, change_rate=2.05, updated_at=now, source="stream")
    clock = SimpleNamespace(now=lambda tz: tz.localize(now))

    class State(dict):
        __setattr__ = dict.__setitem__

    state = State()
    api = object()

    def quotes(connection, contracts, *, snapshot_fallback):
        assert connection is api and contracts[0].code == "TXFK6"
        assert not snapshot_fallback
        return [quote]

    symbols.update(
        st=SimpleNamespace(session_state=state), datetime=clock,
        get_near_futures_contract=lambda connection, product: SimpleNamespace(code=product + "K6"),
        get_stream_quotes=quotes,
    )
    resolve = symbols["resolve_strategy_market_environment"]
    first = resolve(api, stream_only=True)
    assert (first["bias"], first["change"], first["source"]) == ("偏多", 2.05, "TXFK6 即時")
    now += timedelta(seconds=5)
    quote.change_rate, quote.updated_at = -0.35, now
    next_quote = resolve(api, stream_only=True)
    assert (next_quote["bias"], next_quote["change"]) == ("偏空", -0.35)
    assert next_quote["updated"] == "2026-11-18 10:00:05"

    now += timedelta(seconds=31)
    delayed = resolve(api, stream_only=True)
    assert (delayed["bias"], delayed["source"], delayed["confirmed"]) == ("未確認", "TXFK6 行情延遲", False)
    assert delayed["updated"] == next_quote["updated"]
    quote.updated_at = now
    quote.source = "snapshot_seed"
    assert resolve(api, stream_only=True) == delayed
    quote.source = "stream"
    assert resolve(api, stream_only=True)["source"] == "TXFK6 即時"


def test_futures_ticks_follow_product_specification():
    symbols = load_app_symbols("_safe_number", "FUTURES_FIXED_TICK_SIZES", "get_futures_tick_size")
    get_tick = symbols["get_futures_tick_size"]
    assert get_tick("TE", 2200) == 0.05
    assert get_tick("TF", 1200) == 0.2
    assert get_tick("2330", 1000, "股票") == 1.0
    assert get_tick("0050", 50, "ETF") == 0.05


def test_futures_limit_color_requires_actual_equality():
    symbols = load_app_symbols("_safe_number", "futures_limit_state")
    state = symbols["futures_limit_state"]
    assert state("101", 100, 90) == ""
    assert state("100", 100, 90) == "up"
    assert state("90", 100, 90) == "down"


def test_small_futures_detection_handles_short_stock_future_names():
    symbols = load_app_symbols("is_small_futures_product")
    is_small = symbols["is_small_futures_product"]
    assert is_small("小台積電期貨", "CDF", "股票")
    assert is_small("微型臺指期貨", "TMF", "指數")
    assert is_small("小型台指期貨", "MTX", "指數")
    # Generic commodity names are not classified by the stock/ETF shorthand.
    assert not is_small("小麥期貨", "WTF", "未知")
    assert not is_small("台積電期貨", "CDF", "股票")


def test_futures_intraday_levels_are_clamped_to_daily_limits():
    symbols = load_app_symbols(
        "_safe_number", "round_futures_price", "clamp_futures_intraday_levels",
    )
    clamp = symbols["clamp_futures_intraday_levels"]
    assert clamp(101, 80, 130, 120, 90, 1) == (101.0, 90.0, 120.0)
    assert clamp(101, 80, 130, None, None, 1) == (101, 80, 130)


def test_futures_official_snapshot_keeps_last_known_good_values_for_partial_same_day():
    symbols = load_app_symbols(
        "_safe_number", "merge_futures_official_snapshot",
    )
    merge = symbols["merge_futures_official_snapshot"]
    previous = pd.DataFrame([{
        "契約鍵": "CDF:202609", "當日成交口數": 1234,
        "收盤價": 1050, "所需保證金": 180000, "資料日期": "20260819",
    }])
    current = pd.DataFrame([{
        "契約鍵": "CDF:202609", "當日成交口數": 0,
        "收盤價": None, "所需保證金": 0, "資料日期": "20260819",
    }])
    merged, meta = merge(
        current, previous, {"updated": "20260819", "margin_date": "20260819"},
        {"updated": "20260819", "margin_date": "20260819"},
    )
    row = merged.iloc[0]
    assert row["當日成交口數"] == 1234
    assert row["收盤價"] == 1050
    assert row["所需保證金"] == 180000
    assert meta["last_known_good"] is True


def test_new_market_day_does_not_clear_last_good_margin_when_margin_feed_is_partial():
    symbols = load_app_symbols("_safe_number", "merge_futures_official_snapshot")
    previous = pd.DataFrame([{
        "契約鍵": "CDF:202609", "當日成交口數": 1234,
        "收盤價": 1050, "所需保證金": 180000, "維持保證金": 138000,
    }])
    current = pd.DataFrame([{
        "契約鍵": "CDF:202609", "當日成交口數": 1500,
        "收盤價": 1060, "所需保證金": None, "維持保證金": 0,
    }])
    merged, meta = symbols["merge_futures_official_snapshot"](
        current, previous,
        {"updated": "20260820", "margin_date": "20260820"},
        {"updated": "20260819", "margin_date": "20260819"},
    )
    row = merged.iloc[0]
    assert row["收盤價"] == 1060
    assert row["所需保證金"] == 180000
    assert row["維持保證金"] == 138000
    assert meta["margin_date"] == "20260819"


def test_stock_limit_color_requires_actual_equality_not_stale_status():
    symbols = load_app_symbols("_safe_number", "get_tick_size", "stock_limit_state")
    state = symbols["stock_limit_state"]
    assert state("100", 100.5, 90) == ""
    assert state("100.5", 100.5, 90) == "up"
    assert state("90", 100.5, 90) == "down"


def test_stock_strategy_rejects_old_daily_candle_after_close():
    symbols = load_app_symbols(
        "latest_completed_stock_trading_date", "completed_stock_strategy_history",
    )
    symbols["is_market_closed_func"] = lambda value: value.weekday() >= 5
    history = pd.DataFrame(
        {"Close": [100, 101, 102]},
        index=pd.to_datetime(["2026-09-28", "2026-09-29", "2026-09-30"]),
    )
    before_close = pytz.timezone("Asia/Taipei").localize(datetime(2026, 9, 30, 10, 0))
    after_close = before_close.replace(hour=15)

    completed, expected = symbols["completed_stock_strategy_history"](history, before_close)
    assert expected == date(2026, 9, 29)
    assert completed.index[-1].date() == expected

    stale, expected = symbols["completed_stock_strategy_history"](history.iloc[:2], after_close)
    assert expected == date(2026, 9, 30)
    assert stale.empty

    source = APP_PATH.read_text(encoding="utf-8")
    plot_start = source.index("def plot_fibonacci_chart")
    plot_end = source.index("def ", plot_start + 10)
    plot_source = source[plot_start:plot_end]
    no_login_guard = plot_source.index('ticker in ("TWF=F", "TMF=F")')
    yahoo_fallback = plot_source.index("df = fetch_fibonacci_yahoo_history", no_login_guard)
    assert no_login_guard < yahoo_fallback
    assert "永豐詳細錯誤" not in plot_source[no_login_guard:yahoo_fallback]


def test_restored_stock_rows_use_fresh_values_and_mark_failed_rows_stale():
    symbols = load_app_symbols("_stale_stock_identity_row", "_merge_refreshed_stock_rows")
    merge = symbols["_merge_refreshed_stock_rows"]
    cached = pd.DataFrame([
        {"代號": "2330", "名稱": "台積電", "收盤價": 100, "_source": "upload", "_order": 0, "_source_rank": 1},
        {"代號": "2408", "名稱": "南亞科", "收盤價": 50, "_source": "search", "_order": 1, "_source_rank": 2},
    ])
    refreshed, count = merge(cached, [
        ("2330", {"代號": "2330", "名稱": "台積電", "收盤價": 110, "_data_as_of": "2026/08/12"}),
        ("2408", None),
    ])
    assert count == 1
    assert refreshed.loc[0, "收盤價"] == 110
    assert refreshed.loc[0, "_source"] == "upload"
    assert not bool(refreshed.loc[0, "_data_stale"])
    assert pd.isna(refreshed.loc[1, "收盤價"])
    assert refreshed.loc[1, "代號"] == "2408"
    assert bool(refreshed.loc[1, "_data_stale"])


def test_persisted_stock_refresh_fetches_every_cached_symbol():
    symbols = load_app_symbols(
        "ANALYSIS_MAX_WORKERS", "API_REQUEST_GAP_SECONDS",
        "_stale_stock_identity_row", "_merge_refreshed_stock_rows",
        "refresh_persisted_stock_rows",
    )
    fetched_codes = []

    def fake_fetch(code, name, extra, futures, notes, names, logged_in, api):
        fetched_codes.append(code)
        return {"代號": code, "名稱": name, "收盤價": 200 + len(fetched_codes)}

    symbols["fetch_stock_data_raw"] = fake_fetch
    symbols["API_REQUEST_GAP_SECONDS"] = 0
    cached = pd.DataFrame([
        {"代號": "2330", "名稱": "台積電", "收盤價": 100},
        {"代號": "2408", "名稱": "南亞科", "收盤價": 50},
    ])
    refreshed, count = symbols["refresh_persisted_stock_rows"](
        cached, {}, {}, {}, False, None,
    )
    assert sorted(fetched_codes) == ["2330", "2408"]
    assert count == 2
    assert set(refreshed["收盤價"]) == {201, 202}


def test_futures_day_and_night_sessions_display_in_the_table_cell():
    symbols = load_app_symbols(
        "TAIFEX_NIGHT_SESSION_ROOTS", "is_futures_night_session_product",
        "get_futures_session_label",
    )
    label = symbols["get_futures_session_label"]
    assert label(["一般交易時段", "盤後交易時段"]) == "日盤+夜盤"
    assert label(["一般交易時段"]) == "日盤"
    assert label(["一般交易時段"], root="QF") == "日盤+夜盤"
    assert label(["一般"], root="QFF") == "日盤+夜盤"


def test_monthly_revenue_prefers_latest_official_month_for_each_company():
    symbols = load_app_symbols("select_latest_monthly_revenue_rows")
    rows = symbols["select_latest_monthly_revenue_rows"]([
        {"公司代號": "2408", "資料年月": "11506", "營業收入-當月營收": "100"},
        {"公司代號": "2408", "資料年月": "11507", "營業收入-當月營收": "110"},
        {"公司代號": "2330", "資料年月": "11507", "營業收入-當月營收": "120"},
    ])
    assert rows["2408"]["資料年月"] == "11507"
    assert rows["2408"]["營業收入-當月營收"] == "110"


def test_mops_monthly_revenue_probes_early_announcements_before_deadline():
    symbols = load_app_symbols(
        "_latest_completed_roc_month_for_date", "_mops_monthly_revenue_probe_months",
    )
    probe_months = symbols["_mops_monthly_revenue_probe_months"]
    # 9 月初即可看到部分公司提前公布的 8 月營收，並以 7 月作為完整公告備援。
    assert probe_months(date(2026, 9, 2)) == [(115, 8), (115, 7)]
    # 到申報期限後只需查上一曆月，避免產生不必要的重複 MOPS 請求。
    assert probe_months(date(2026, 9, 11)) == [(115, 8)]


def test_mops_monthly_revenue_parser_rejects_security_page_and_keeps_source():
    symbols = load_app_symbols(
        "_roc_month_text", "_parse_mops_company_monthly_revenue_response",
    )
    parse = symbols["_parse_mops_company_monthly_revenue_response"]
    assert parse("FOR SECURITY REASONS", "2408", 115, 8, "MOPS+") is None
    page = """
        <div>民國115年08月 本資料由 (2408)南亞科技 公司提供</div>
        <table>
          <tr><td>本月</td><td>123</td></tr>
          <tr><td>去年同期</td><td>100</td></tr>
          <tr><td>增減百分比</td><td>23.0</td></tr>
          <tr><td>本年累計</td><td>800</td></tr>
          <tr><td>去年累計</td><td>700</td></tr>
          <tr><td>增減百分比</td><td>14.3</td></tr>
        </table>
    """
    row = parse(page, "2408", 115, 8, "MOPS+")
    assert row["資料年月"] == "11508"
    assert row["_source"] == "MOPS+ 單一公司月營收"
    assert "_report_date" not in row


def test_mops_ezsearch_parser_matches_exact_company_period_and_time():
    parse = load_app_symbols("_parse_mops_ezsearch_monthly_revenue")[
        "_parse_mops_ezsearch_monthly_revenue"
    ]
    rows = [
        {
            "COMPANY_ID": "2330", "AN_CODE": "F22", "CDATE": "115/09/09",
            "CTIME": "08:01:02", "HYPERLINK": "?year=115&month=07&co_id=2330",
        },
        {
            "COMPANY_ID": "2317", "AN_CODE": "F22", "CDATE": "115/09/10",
            "CTIME": "09:00:00", "HYPERLINK": "?year=115&month=08&co_id=2317",
        },
        {
            "COMPANY_ID": "2330", "AN_CODE": "F22", "CDATE": "115/09/10",
            "CTIME": "13:42:00", "HYPERLINK": "?year=115&month=08&co_id=2330",
        },
    ]
    assert parse(rows, "2330", 115, 8) == "2026-09-10T13:42:00"


def test_taiwan_revenue_uses_mops_before_twse_and_keeps_actual_time():
    fetch = load_app_symbols("fetch_taiwan_monthly_revenue_events")[
        "fetch_taiwan_monthly_revenue_events"
    ]
    calls = []
    row = {
        "公司代號": "2330", "公司名稱": "台積電", "資料年月": "11508",
        "營業收入-當月營收": "100", "營業收入-上月營收": "90",
        "營業收入-上月比較增減(%)": "11.1", "營業收入-去年同月增減(%)": "20",
        "_mops_direct": True, "_source": "MOPS+ 單一公司月營收",
    }
    fetch.__globals__.update({
        "resolve_earnings_ticker": lambda value: {
            "candidates": ["2330.TW"], "display_name": "台積電"
        },
        "_mops_monthly_revenue_probe_months": lambda: [(115, 8)],
        "_roc_month_text": lambda year, month: f"{year:03d}{month:02d}",
        "fetch_mops_company_monthly_revenue": lambda *args: dict(row),
        "fetch_twse_monthly_revenue_rows": lambda: calls.append("twse") or [],
        "select_latest_monthly_revenue_rows": lambda rows: {},
        "fetch_finmind_monthly_revenue_rows": lambda *args: [],
        "build_finmind_monthly_revenue_row": lambda *args: None,
        "fetch_mops_monthly_revenue_announcement": lambda *args: "2026-09-10T13:42:00",
        "_signed_percent": lambda value: f"{value}%",
        "_thousand_currency": str,
        "_to_number": float,
    })
    result = fetch(["2330"])
    event = result["events"][0]
    assert calls == []
    assert event["date"] == "2026-09-10T13:42:00"
    assert event["title"].startswith("2026/09/10 13:42｜台積電 8月營收")

    twse_row = {**row, "_mops_direct": False, "_source": "", "出表日期": "1150910"}
    fetch.__globals__.update({
        "fetch_mops_company_monthly_revenue": lambda *args: None,
        "fetch_twse_monthly_revenue_rows": lambda: calls.append("twse") or [twse_row],
        "select_latest_monthly_revenue_rows": lambda rows: {"2330": rows[0]},
        "fetch_mops_monthly_revenue_announcement": lambda *args: None,
        "_roc_compact_date": lambda value: date(2026, 9, 10),
    })
    fallback = fetch(["2330"])["events"][0]
    assert calls == ["twse"]
    assert fallback["date"] == "2026-09-10"
    assert fallback["revenue"]["date_source"] == "TWSE OpenAPI 出表日期（公告時間未取得）"


def test_nanya_published_month_overrides_stale_aggregate_and_keeps_source_date():
    ns = load_app_symbols('_to_number', '_roc_month_text', '_signed_percent', '_thousand_currency',
                          '_format_compact_number', '_roc_compact_date',
                          'parse_nanya_monthly_revenue_release', 'fetch_taiwan_monthly_revenue_events')
    content = '''<div>2026/10/05 南亞科技2026年9月營收報告 (單位: 新台幣千元)</div>
    <table><tr><td>2026年9月營收</td><td>45,091,089</td></tr>
    <tr><td>2026年8月營收</td><td>44,690,268</td></tr>
    <tr><td>月增(減)%</td><td>0.9%</td></tr>
    <tr><td>2025年9月營收</td><td>6,664,140</td></tr>
    <tr><td>年增(減)%</td><td>576.62%</td></tr></table>'''
    parse = ns['parse_nanya_monthly_revenue_release']
    latest = parse(content, 115, 9, 'https://www.nanya.com/tw/IR/16/?IRId=14187')
    assert latest['營業收入-當月營收'] == 45_091_089
    assert latest['營業收入-上月比較增減(%)'] == .9
    assert latest['營業收入-去年同月增減(%)'] == 576.62
    assert parse(content, 115, 10, 'official') is None
    assert parse(content.replace('新台幣千元', '新台幣億元'), 115, 9, 'official') is None
    ns.update({
        'resolve_earnings_ticker': lambda _: {'candidates':['2408.TW'], 'display_name':'南亞科'},
        '_mops_monthly_revenue_probe_months': lambda: [(115,9),(115,8)],
        'fetch_mops_company_monthly_revenue': lambda *a: None,
        'fetch_twse_monthly_revenue_rows': lambda: [{'公司代號':'2408','資料年月':'11508'}],
        'select_latest_monthly_revenue_rows': lambda rows: {'2408':rows[0]},
        'fetch_nanya_monthly_revenue': lambda *a: latest,
        'fetch_finmind_monthly_revenue_rows': lambda *a: (_ for _ in ()).throw(AssertionError('new official month already available')),
        'fetch_mops_monthly_revenue_announcement': lambda *a: None,
    })
    event = ns['fetch_taiwan_monthly_revenue_events'](['2408'])['events'][0]
    assert event['revenue']['revenue_month'] == '11509'
    assert event['date'] == '2026-10-05'
    assert event['revenue']['yoy'] == '+576.62%'
    assert 'www.nanya.com' in event['source']
    # All companies must still probe a newer fallback when an older TWSE row exists.
    ns.update({
        'resolve_earnings_ticker': lambda _: {'candidates':['2330.TW'], 'display_name':'台積電'},
        'select_latest_monthly_revenue_rows': lambda rows: {'2330':{'公司代號':'2330','資料年月':'11508'}},
        'fetch_finmind_monthly_revenue_rows': lambda *a: [],
        'build_finmind_monthly_revenue_row': lambda *a: {**latest,'公司代號':'2330','公司名稱':'台積電'},
    })
    assert ns['fetch_taiwan_monthly_revenue_events'](['2330'])['events'][0]['revenue']['revenue_month'] == '11509'


def test_finmind_monthly_revenue_fallback_converts_july_data():
    symbols = load_app_symbols(
        "_to_number", "_roc_month_text", "build_finmind_monthly_revenue_row",
    )
    row = symbols["build_finmind_monthly_revenue_row"]([
        {"date": "2025-08-01", "stock_id": "2408", "revenue": 100_000_000,
         "revenue_month": 7, "revenue_year": 2025, "create_time": "2025-08-05"},
        {"date": "2026-07-01", "stock_id": "2408", "revenue": 120_000_000,
         "revenue_month": 6, "revenue_year": 2026, "create_time": "2026-07-03"},
        {"date": "2026-08-01", "stock_id": "2408", "revenue": 150_000_000,
         "revenue_month": 7, "revenue_year": 2026, "create_time": "2026-08-05"},
    ], "2408", 2026, 7, "南亞科")
    assert row["資料年月"] == "11507"
    assert row["營業收入-當月營收"] == 150_000
    assert row["營業收入-上月比較增減(%)"] == 25
    assert row["營業收入-去年同月增減(%)"] == 50
    assert row["_report_date"] == "2026-08-05"

    fallback = symbols["build_finmind_monthly_revenue_row"]([
        {"date": "2026-07-01", "stock_id": "2408", "revenue": 120_000_000,
         "revenue_month": 6, "revenue_year": 2026, "create_time": "2026-07-03"},
    ], "2408", 2026, 7, "南亞科")
    assert fallback["資料年月"] == "11506"


def test_goodinfo_table_requires_real_turnover_rows():
    symbols = load_app_symbols("_goodinfo_normalize_text", "_clean_goodinfo_table")
    clean = symbols["_clean_goodinfo_table"]
    valid = pd.DataFrame({
        "股票代號": [f"{2300 + index}" for index in range(12)],
        "名稱": [f"股票{index}" for index in range(12)],
        "週轉率(%)": [f"{index + 1}.2%" for index in range(12)],
    })
    assert clean(valid) is not None
    invalid = valid.assign(**{"週轉率(%)": ["--"] * len(valid)})
    assert clean(invalid) is None


def test_goodinfo_parser_uses_only_verified_ranking_table_html():
    symbols = load_app_symbols(
        "_goodinfo_normalize_text", "_clean_goodinfo_table", "_parse_goodinfo_table_html"
    )
    row_html = ''.join(
        f"<tr><td>{2300 + index}</td><td>股票{index}</td><td>{index + 1}.2%</td></tr>"
        for index in range(12)
    )
    table_html = (
        "<table><thead><tr><th>股票代號</th><th>名稱</th><th>週轉率(%)</th></tr></thead>"
        f"<tbody>{row_html}</tbody></table>"
    )
    whole_page = (
        "<html><body><table><tr><td>廣告</td></tr></table>"
        f"{table_html}</body></html>"
    )
    parsed = symbols["_parse_goodinfo_table_html"]([whole_page])
    assert parsed is not None
    assert len(parsed) == 12


def test_goodinfo_legacy_parser_restores_original_large_table_flow():
    symbols = load_app_symbols(
        "_goodinfo_normalize_text", "_parse_goodinfo_legacy_page",
    )
    rows = ''.join(
        f"<tr><td>{index + 1}</td><td>{2400 + index}</td><td>股票{index}</td>"
        f"<td>{100 + index}</td><td>{1000 + index}</td><td>{index + 1}.2%</td></tr>"
        for index in range(12)
    )
    markup = (
        "<html><body><div>累計成交量週轉率（當日）</div>"
        "<table><tr><th>排名</th><th>股票代號</th><th>名稱</th><th>成交價</th>"
        "<th>成交張數</th><th>週轉率</th></tr>"
        f"{rows}</table></body></html>"
    )
    parsed = symbols["_parse_goodinfo_legacy_page"](markup)
    assert parsed is not None
    assert len(parsed) == 12
    assert "股票代號" in parsed.columns


def test_goodinfo_legacy_parser_prefers_completed_rank_table_over_menu_table():
    symbols = load_app_symbols(
        "_goodinfo_normalize_text", "_parse_goodinfo_legacy_page",
    )
    rows = ''.join(
        f"<tr><td>{index + 1}</td><td>{3000 + index}</td><td>標的{index}</td>"
        f"<td>{index + 2}.4%</td><td>{1000 + index}</td><td>上市</td></tr>"
        for index in range(12)
    )
    markup = (
        "<html><body><table><tr><td>選單</td><td>累計成交量週轉率</td></tr></table>"
        "<table><tr><th>排名</th><th>股票代號</th><th>名稱</th><th>週轉率</th>"
        "<th>成交張數</th><th>市場</th></tr>"
        f"{rows}</table></body></html>"
    )
    parsed = symbols["_parse_goodinfo_legacy_page"](markup)
    assert parsed is not None
    assert len(parsed) == 12
    assert parsed.iloc[0]["股票代號"] == 3000


def test_goodinfo_original_parser_keeps_historical_largest_table_behavior():
    parser = load_app_symbols("_parse_goodinfo_original_page")[
        "_parse_goodinfo_original_page"
    ]
    small_rows = "".join(
        f"<tr><td>{index}</td><td>選單{index}</td><td>A</td><td>B</td><td>C</td><td>D</td></tr>"
        for index in range(11)
    )
    ranking_rows = "".join(
        f"<tr><td>{index + 1}</td><td>{2400 + index}</td><td>股票{index}</td>"
        f"<td>{100 + index}</td><td>{1000 + index}</td><td>{index + 1}.2%</td>"
        f"<td>上市</td></tr>"
        for index in range(15)
    )
    markup = (
        "<html><body>"
        "<table><tr><th>甲</th><th>乙</th><th>丙</th><th>丁</th><th>戊</th><th>己</th></tr>"
        f"{small_rows}</table>"
        "<table><tr><th>排名</th><th>代號欄</th><th>名稱欄</th><th>成交價</th>"
        "<th>成交量</th><th>百分比</th><th>市場</th></tr>"
        f"{ranking_rows}</table></body></html>"
    )
    parsed = parser(markup)
    assert parsed is not None
    assert len(parsed) == 15
    assert parsed.iloc[0]["代號欄"] == 2400


def test_goodinfo_turnover_parser_restores_legacy_completed_table_check():
    parser = load_app_symbols("_parse_goodinfo_turnover_table")[
        "_parse_goodinfo_turnover_table"
    ]
    rows = "".join(
        f"<tr><td>{index + 1}</td><td>{2400 + index}</td><td>股票{index}</td>"
        f"<td>{100 + index}</td><td>{1000 + index}</td><td>{index + 1}.2%</td></tr>"
        for index in range(12)
    )
    markup = (
        "<html><body><table><tr><th>排名</th><th>股票代號</th><th>名稱</th>"
        "<th>成交價</th><th>成交量</th><th>週轉率</th></tr>"
        f"{rows}</table></body></html>"
    )
    parsed = parser(markup)
    assert parsed is not None
    assert len(parsed) == 12
    assert parser("<html><body>驗證中，請稍候</body></html>") is None


def test_goodinfo_turnover_parser_recovers_mojibake_code_and_name_columns():
    parser = load_app_symbols("_parse_goodinfo_turnover_table")[
        "_parse_goodinfo_turnover_table"
    ]
    rows = "".join(
        f"<tr><td>{index + 1}</td><td>{3000 + index}</td><td>�Ѳ�{index}</td>"
        f"<td>{50 + index}</td><td>{500 + index}</td><td>{index + 2}.1%</td></tr>"
        for index in range(12)
    )
    markup = (
        "<table><tr><th>�ƦW</th><th>�N��</th><th>�W��</th>"
        "<th>����</th><th>����q</th><th>�g��v</th></tr>"
        f"{rows}</table>"
    )
    parsed = parser(markup)
    assert parsed is not None
    assert len(parsed) == 12
    assert parsed["代號"].astype(str).iloc[0] == "3000"
    assert parsed["名稱"].eq("").all()


def test_goodinfo_manual_csv_backup_promotes_cp950_embedded_header():
    symbols = load_app_symbols(
        "_goodinfo_normalize_text",
        "_promote_uploaded_stock_header",
        "_read_uploaded_stock_csv",
    )
    content = (
        "Goodinfo累計成交量週轉率排行,,\r\n"
        "資料時間,2026/08/21,\r\n"
        "代號,名稱,週轉率\r\n"
        '=\"2330\",台積電,1.25%\r\n'
        '=\"2408\",南亞科,9.8%\r\n'
    ).encode("cp950")
    parsed = symbols["_read_uploaded_stock_csv"](io.BytesIO(content))
    assert list(parsed.columns) == ["代號", "名稱", "週轉率"]
    assert parsed["代號"].tolist() == ['="2330"', '="2408"']
    assert parsed["名稱"].tolist() == ["台積電", "南亞科"]


def test_goodinfo_manual_csv_backup_accepts_utf8_bom_standard_header():
    symbols = load_app_symbols(
        "_goodinfo_normalize_text",
        "_promote_uploaded_stock_header",
        "_read_uploaded_stock_csv",
    )
    content = "代號,名稱,週轉率\n2330,台積電,1.25%\n".encode("utf-8-sig")
    parsed = symbols["_read_uploaded_stock_csv"](io.BytesIO(content))
    assert parsed.iloc[0].to_dict() == {
        "代號": "2330", "名稱": "台積電", "週轉率": "1.25%",
    }


def test_goodinfo_cloudflare_block_is_detected_without_waiting_for_table():
    detector = load_app_symbols("_is_goodinfo_block_page")["_is_goodinfo_block_page"]
    assert detector("<title>Just a moment...</title>") is True
    assert detector("<div id='cf-chl-widget'>Checking your browser</div>") is True
    assert detector("", status_code=403) is True
    assert detector("", status_code=429) is True
    assert detector("", status_code=430) is True
    assert detector("Too many requests") is True
    assert detector("<table><th>代號</th><th>週轉率</th></table>", 200) is False


def test_official_turnover_ranking_merges_twse_tpex_and_etf_units():
    symbols = load_app_symbols(
        "_parse_roc_trade_date", "_official_number", "_is_turnover_security_code",
        "_build_official_turnover_ranking",
    )
    twse_payload = {"tables": [{
        "fields": ["證券代號", "證券名稱", "成交股數"],
        "data": [["2330", "台積電", "100,000"], ["0050", "元大台灣50", "200,000"]],
    }]}
    companies = [{
        "公司代號": "2330", "已發行普通股數或TDR原股發行股數": "1000000",
    }]
    funds = [{"基金代號": "0050", "發行單位數/轉換數": "1000000"}]
    tpex = [{
        "Date": "1150824", "SecuritiesCompanyCode": "6488",
        "CompanyName": "環球晶", "TradingShares": "300000", "Capitals": "1000000",
    }, {
        "Date": "1150824", "SecuritiesCompanyCode": "708516",
        "CompanyName": "權證應排除", "TradingShares": "900000", "Capitals": "1000000",
    }]
    ranking, source_date = symbols["_build_official_turnover_ranking"](
        tpex, twse_payload, companies, funds,
    )
    assert source_date == date(2026, 8, 24)
    assert ranking["代號"].tolist() == ["6488", "0050", "2330"]
    assert ranking["週轉率(%)"].round(2).tolist() == [30.0, 20.0, 10.0]
    assert ranking["市場"].tolist() == ["上櫃", "上市", "上市"]
    assert ranking["排名"].tolist() == [1, 2, 3]


def test_official_turnover_ranking_rejects_missing_same_date_rows():
    symbols = load_app_symbols(
        "_parse_roc_trade_date", "_official_number", "_is_turnover_security_code",
        "_build_official_turnover_ranking",
    )
    try:
        symbols["_build_official_turnover_ranking"]([], {"tables": []}, [], [])
    except ValueError as exc:
        assert "TPEx" in str(exc)
    else:
        raise AssertionError("missing TPEx date must not produce an empty ranking")


def test_tpex_ssl_compatibility_keeps_verification_and_is_host_scoped():
    import ssl

    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    definitions = {
        node.name: ast.get_source_segment(source, node)
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef))
    }
    adapter_source = definitions["_TpexRelaxedStrictSSLAdapter"]
    session_source = definitions["_tpex_verified_session"]
    fetch_source = definitions["fetch_official_turnover_ranking"]
    ranking_fetch_source = definitions["fetch_ranking_source"]
    assert 'context.load_verify_locations(certifi.where())' in adapter_source
    assert 'context.load_verify_locations(_TPEX_INTERMEDIATE_CERT)' in adapter_source
    assert 'context.verify_flags &= ~strict_flag' in adapter_source
    assert 'context.check_hostname = False' not in adapter_source
    assert 'verify=False' not in adapter_source
    assert 'session.mount(_TPEX_ORIGIN, _TpexRelaxedStrictSSLAdapter())' in session_source
    assert 'with _tpex_verified_session() as session' in fetch_source
    assert 'with _tpex_verified_session() as session' in ranking_fetch_source
    ssl.create_default_context().load_verify_locations(
        APP_PATH.parent / "certs" / "twca_cyber_ssl_2023.pem"
    )


def test_official_turnover_auto_analysis_cannot_fall_back_to_stale_url():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "st.session_state['_stock_analysis_source_once'] = 'official'" in source
    assert "forced_analysis_source = st.session_state.pop(" in source
    forced_branch = source.index("if forced_analysis_source == 'official':")
    upload_branch = source.index("elif uploaded_file:", forced_branch)
    cloud_branch = source.index("elif st.session_state.cloud_url_input:", upload_branch)
    assert forced_branch < upload_branch < cloud_branch
    assert "本次官方週轉率排行不存在，已停止分析以避免載入舊資料" in source


def test_apps_script_rejects_only_older_stock_strategy_snapshots():
    source = APPS_SCRIPT_PATH.read_text(encoding="utf-8")
    assert "existingRow && scope === 'stock_strategy'" in source
    assert "incomingTime < existingTime" in source
    assert "incomingTime <= existingTime" not in source
    assert "incomingUpdatedAt" in source


def test_apps_script_splits_large_scope_data_across_columns_and_rows():
    source = APPS_SCRIPT_PATH.read_text(encoding="utf-8")
    assert "['scope', 'part', 'data', 'updated_at']" in source
    assert "function splitJsonChunks_" in source
    assert "splitJsonChunks_(serialized)" in source
    assert "'market_risk_data', 'display_settings'" in source
    assert "sheet.getRange('A1').getDisplayValue()" in source


def test_stock_display_settings_are_normalized_for_reboot_restore():
    symbols = load_app_symbols("normalize_stock_display_settings")
    normalize = symbols["normalize_stock_display_settings"]
    assert normalize({
        "limit_rows": "8", "hide_non_stock": False,
        "allow_warrant_search": True, "show_3d_hilo": True,
    }) == {
        "limit_rows": 8, "hide_non_stock": False,
        "allow_warrant_search": True, "show_3d_hilo": True,
    }
    assert normalize({"limit_rows": 0})["limit_rows"] == 1
    assert normalize({"limit_rows": "invalid"})["limit_rows"] == 5


def test_stock_quick_search_uses_newest_cross_device_selection():
    symbols = load_app_symbols(
        "_state_updated_at", "_newer_timestamped_state",
        "normalize_stock_quick_search_state", "get_stock_quick_search_state",
        "persist_stock_quick_search_state",
    )
    normalize = symbols["normalize_stock_quick_search_state"]
    older = normalize({
        "main": ["2330 台積電", "2330 台積電"],
        "updated_at": "2026-09-18T09:00:00+08:00",
    })
    newer = normalize({
        "main": ["2408 南亞科"], "independent": ["2317 鴻海"],
        "updated_at": "2026-09-18T09:05:00+08:00",
    })
    assert older["main"] == ["2330 台積電"]
    assert symbols["_newer_timestamped_state"](older, newer) == newer

    class State(dict):
        __getattr__ = dict.__getitem__

    class FakeStreamlit:
        session_state = State({
            "search_multiselect": ["2408 南亞科"],
            "indep_search_multiselect": ["2317 鴻海"],
            "stock_data": pd.DataFrame(), "ignored_stocks": set(),
            "all_candidates": [], "saved_notes": {},
        })

    local_saves, cloud_saves = [], []
    symbols.update({
        "st": FakeStreamlit(),
        "save_search_cache": lambda items: local_saves.append(list(items)),
        "save_data_cache": lambda *args, **kwargs: cloud_saves.append((args, kwargs)) or True,
    })
    assert symbols["persist_stock_quick_search_state"]()
    assert local_saves == [["2408 南亞科"]]
    assert symbols["st"].session_state["_stock_quick_search_state"]["independent"] == ["2317 鴻海"]
    assert cloud_saves[0][1]["replace_stock_data"] is False


def test_post_21_strategy_ranking_uses_visible_rows_and_selected_mode():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "_as_float", "_ranking_number",
        "_ranking_clamp", "_ranking_component_from_items", "_ranking_average",
        "_post_close_target_date", "_ranking_fundamental_component",
        "_ranking_chip_component", "_stock_ranking_technical_component",
        "_futures_ranking_technical_component", "_futures_contract_chip_component",
        "_combine_ranking_components", "strategy_ranking_weights", "_score_stock_post_close",
        "_score_futures_post_close", "build_strategy_ranking_entries",
    )
    rows = pd.DataFrame([
        {"代號": "2330", "名稱": "台積電", "信心分": 1, "收盤價": 110,
         "漲跌幅": 3.5, "_ma5": 102, "_risk_atr14": 3, "_risk_ma20_slope": 1,
         "_risk_close_position": 85, "_daytrade_vwap": 104},
        {"代號": "2408", "名稱": "南亞科", "信心分": 99, "收盤價": 92,
         "漲跌幅": -2.5, "_ma5": 100, "_risk_atr14": 4, "_risk_ma20_slope": -1,
         "_risk_close_position": 20, "_daytrade_vwap": 97},
    ])
    original_codes = rows["代號"].tolist()
    context = {
        "stocks": {
            "2330": {"institutional_net": 800000, "margin_delta": -200,
                     "short_delta": 20, "pe": 18, "pb": 3, "yield": 2.5},
            "2408": {"institutional_net": -700000, "margin_delta": 180,
                     "short_delta": -15, "pe": 55, "pb": 6.5, "yield": 0.5},
        },
        "scales": {"institutional": 800000, "margin": 200, "short": 20},
    }
    before_21 = symbols["build_strategy_ranking_entries"](
        rows, "當沖", now_value="2026-08-24 20:59:00", market_context=context,
    )
    intraday = symbols["build_strategy_ranking_entries"](
        rows, "當沖", now_value="2026-08-24 21:00:00", market_context=context,
    )
    swing = symbols["build_strategy_ranking_entries"](
        rows, "隔日／波段", now_value="2026-08-24 21:00:00", market_context=context,
    )
    assert {item["code"] for item in before_21} == {"2330", "2408"}
    assert {item["code"] for item in intraday} == {"2330", "2408"}
    assert {item["code"] for item in swing} == {"2330", "2408"}
    assert all(item["direction"] in {"多", "空"} for item in intraday + swing)
    assert all("技術偏" in item["reason"] and "籌碼偏" in item["reason"] for item in intraday)
    assert all("基本偏" in item["reason"] for item in swing)
    assert rows["代號"].tolist() == original_codes
    assert intraday[0]["score"] != rows.loc[rows["代號"] == intraday[0]["code"], "信心分"].iloc[0]


def test_post_close_ranking_date_uses_previous_session_before_21():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "_post_close_target_date",
    )
    _, before_21 = symbols["_post_close_target_date"]("2026-08-25 20:59:00")
    _, at_21 = symbols["_post_close_target_date"]("2026-08-25 21:00:00")
    _, monday_before_21 = symbols["_post_close_target_date"]("2026-08-24 10:00:00")
    _, holiday_before_21 = symbols["_post_close_target_date"]("2026-09-28 10:00:00")
    assert before_21 == date(2026, 8, 24)
    assert at_21 == date(2026, 8, 25)
    assert monday_before_21 == date(2026, 8, 21)
    assert holiday_before_21 == date(2026, 9, 24)


def test_ranking_reason_uses_consistent_category_and_direction_colors():
    formatter = load_app_symbols("format_ranking_reason_component")[
        "format_ranking_reason_component"
    ]
    technical = formatter("技術偏多 80（站上5日線）")
    chips = formatter("量倉／籌碼偏空 70（外資淨部位-1,000口）")
    fundamental = formatter("標的基本偏多 65（本益比 12）")
    unavailable = formatter("基本面不適用或未取得，不以零分處理")
    assert "#4fc3f7" in technical and "#ff6b6b" in technical
    assert "#ffb74d" in chips and "#35d07f" in chips
    assert "#c4b5fd" in fundamental and "#ff6b6b" in fundamental
    assert "#94a3b8" in unavailable


def test_strategy_ranking_weights_match_stock_and_futures_modes():
    weights = load_app_symbols("strategy_ranking_weights")["strategy_ranking_weights"]
    assert weights("stock", "當沖") == {
        "technical": 0.60, "chips": 0.40, "fundamental": 0.00,
    }
    assert weights("stock", "隔日／波段") == {
        "technical": 0.40, "chips": 0.30, "fundamental": 0.30,
    }
    assert weights("futures", "當沖") == {
        "technical": 0.50, "chips": 0.45, "fundamental": 0.05,
    }
    assert weights("futures", "隔日／波段") == {
        "technical": 0.35, "chips": 0.50, "fundamental": 0.15,
    }


def test_fundamental_ranking_uses_revenue_eps_and_reweights_missing_groups():
    symbols = load_app_symbols(
        "_as_float", "_ranking_number", "_ranking_clamp",
        "_ranking_component_from_items", "_ranking_average",
        "_ranking_fundamental_component",
    )
    complete = symbols["_ranking_fundamental_component"]({
        "revenue_yoy": 25, "revenue_mom": 8, "revenue_cumulative_yoy": 18,
        "eps": 5, "operating_margin": 20, "pe": 15, "pb": 2, "yield": 3,
    }, False)
    valuation_only = symbols["_ranking_fundamental_component"]({
        "pe": 15, "pb": 2, "yield": 3,
    }, False)
    assert complete is not None and valuation_only is not None
    assert "營收YoY" in complete["text"] and "EPS" in complete["text"]
    assert valuation_only["coverage"] == complete["coverage"] == 1
    assert valuation_only["source_coverage"] < complete["source_coverage"]
    assert valuation_only["quality"] > 0


def test_ranking_explanation_identity_includes_code_and_direction_color():
    formatter = load_app_symbols("format_ranking_entry_identity")[
        "format_ranking_entry_identity"
    ]

    long_entry = formatter(1, "台積電", "2330", "多")
    short_entry = formatter(2, "南亞科", "2408", "空")

    assert "1.台積電(2330)" in long_entry
    assert "#ff6b6b" in long_entry
    assert "2.南亞科(2408)" in short_entry
    assert "#35d07f" in short_entry


def test_futures_post_close_ranking_uses_taifex_position_direction():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "_as_float", "_ranking_number",
        "_ranking_clamp", "_ranking_component_from_items", "_ranking_average",
        "_post_close_target_date", "_ranking_fundamental_component",
        "_ranking_chip_component", "_stock_ranking_technical_component",
        "_futures_ranking_technical_component", "_futures_contract_chip_component",
        "_combine_ranking_components", "strategy_ranking_weights", "_score_stock_post_close",
        "_score_futures_post_close", "build_strategy_ranking_entries",
    )
    rows = pd.DataFrame([
        {"期貨代碼": "TX", "名稱": "臺股期貨", "商品類型": "指數", "收盤價": 22000,
         "開盤價": 22000, "漲跌幅": 0, "當日成交口數": 90000, "未平倉量": 70000},
        {"期貨代碼": "MTX", "名稱": "小型臺指期貨", "商品類型": "指數", "收盤價": 22000,
         "開盤價": 22000, "漲跌幅": 0, "當日成交口數": 80000, "未平倉量": 60000},
    ])
    context = {
        "stocks": {}, "scales": {},
        "futures_products": {
            "臺股期貨": {"signal": 0.9, "quality": 90, "text": "外資淨部位+10,000口"},
            "小型臺指期貨": {"signal": -0.9, "quality": 90, "text": "外資淨部位-10,000口"},
        },
    }
    entries = symbols["build_strategy_ranking_entries"](
        rows, "當沖", now_value="2026-08-24 21:00:00",
        market_context=context, asset_type="futures",
    )
    assert {item["code"]: item["direction"] for item in entries} == {"TX": "多", "MTX": "空"}
    assert all("籌碼偏" in item["reason"] for item in entries)


def test_stock_search_options_are_shared_without_leaking_local_scope():
    symbols = load_app_symbols("build_stock_search_options")
    symbols["load_local_stock_names"] = lambda: (
        {"2330": "台積電", "123456": "測試權證"}, {}
    )
    symbols["is_warrant"] = lambda code: len(str(code)) > 4
    symbols["st"] = type("FakeStreamlit", (), {"session_state": {}})()
    assert symbols["build_stock_search_options"]() == ["2330 台積電"]
    assert symbols["build_stock_search_options"](allow_warrants=True) == [
        "123456 測試權證", "2330 台積電",
    ]
    source = APP_PATH.read_text(encoding="utf-8")
    assert "render_stock_quick_search('independent')" in source


def test_futures_ranking_derives_curve_oi_range_and_spot_basis_without_fake_values():
    symbols = load_app_symbols(
        "_safe_number", "_as_float", "_ranking_number", "_ranking_clamp",
        "_ranking_market_date", "_ranking_component_from_items", "_ranking_average",
        "_ranking_fundamental_component", "_ranking_chip_component",
        "_futures_ranking_technical_component", "_futures_contract_chip_component",
        "_combine_ranking_components", "strategy_ranking_weights",
        "_score_futures_post_close", "enrich_futures_ranking_fields",
    )
    current = pd.DataFrame([
        {"契約鍵": "CDF:202609", "期貨代碼": "CDF", "契約月份": "202609",
         "月份順位": 0, "商品類型": "股票", "標的代號": "2330", "名稱": "台積電期貨",
         "收盤價": 100, "開盤價": 98, "當日高": 105, "當日低": 95,
         "漲跌幅": 2, "當日成交口數": 5000, "未平倉量": 1000, "方向": "偏多"},
        {"契約鍵": "CDF:202610", "期貨代碼": "CDF", "契約月份": "202610",
         "月份順位": 1, "商品類型": "股票", "標的代號": "2330", "名稱": "台積電期貨",
         "收盤價": 99, "開盤價": 98, "當日高": 102, "當日低": 96,
         "漲跌幅": 1, "當日成交口數": 800, "未平倉量": 300},
    ])
    previous = pd.DataFrame([
        {"契約鍵": "CDF:202609", "未平倉量": 800},
        {"契約鍵": "CDF:202610", "未平倉量": 350},
    ])
    enriched = symbols["enrich_futures_ranking_fields"](
        current, previous, {"updated": "20260827"}, {"updated": "20260826"},
    )
    assert enriched.loc[0, "近遠月價差"] == 1
    assert enriched.loc[0, "未平倉增減"] == 200
    same_day = symbols["enrich_futures_ranking_fields"](
        current, previous, {"updated": "20260827"}, {"updated": "20260827"},
    )
    assert "未平倉增減" not in same_day.columns

    context = {
        "stocks": {"2330": {
            "close": 98, "foreign_net": 100000, "trust_net": 20000,
            "dealer_net": 5000, "revenue_yoy": 10, "eps": 5, "pe": 18,
        }},
        "scales": {"foreign": 100000, "trust": 20000, "dealer": 5000,
                   "margin": 100, "short": 20},
        "futures_products": {"股票期貨": {
            "signal": 0.5, "quality": 70, "text": "外資淨部位+1,000口",
        }},
    }
    row_scales = {"volume": 5000, "open_interest": 1000}
    baseline = symbols["_score_futures_post_close"](
        current.iloc[0], "當沖", context, row_scales,
    )
    improved = symbols["_score_futures_post_close"](
        enriched.iloc[0], "當沖", context, row_scales,
    )
    assert improved["source_coverage"] > baseline["source_coverage"]
    assert "日內位置" in improved["reason"]
    assert "價格×OI" in improved["reason"]
    assert "基差" in improved["reason"] or "近遠月" in improved["reason"]
    assert "外資淨部位+1,000口" not in improved["reason"]
    assert improved["coverage"] >= 95

    # TAIFEX's stock-futures row is an aggregate, not a per-stock-future row.
    assert symbols["_futures_contract_chip_component"](current.iloc[0], context) is None
    index_context = {"futures_products": {
        "臺股期貨": {"signal": 0.4, "quality": 65, "text": "外資淨部位+2,000口"},
    }}
    index_row = pd.Series({"期貨代碼": "TX", "商品類型": "指數", "名稱": "臺股期貨"})
    assert symbols["_futures_contract_chip_component"](index_row, index_context)["signal"] == 0.4


def test_limit_note_uses_the_candles_own_previous_close():
    symbols = load_app_symbols(
        "_safe_number", "get_tick_size", "calculate_limits",
        "detect_stock_candle_limit_touch",
    )
    touch = symbols["detect_stock_candle_limit_touch"](21.2, 23.3, 21.0)
    assert touch["limit_up"] == 23.3
    assert touch["limit_down"] == 19.1
    assert touch["touched_up"] is True
    assert touch["touched_down"] is False


def test_realtime_stock_snapshots_merge_one_batch_without_network_calls():
    symbols = load_app_symbols(
        "_safe_number", "get_tick_size", "calculate_limits", "stock_limit_context",
        "snapshot_change_rate", "price_change_amount", "stock_snapshot_limit_context",
        "merge_realtime_stock_snapshots",
    )

    class Snapshot:
        close = 110
        change_rate = 10
        change_price = 10
        buy_price = 109.5
        sell_price = 110

    source = pd.DataFrame([{"代號": "2330", "收盤價": 100, "漲跌幅": 0}])
    merged, count = symbols["merge_realtime_stock_snapshots"](
        source, {"2330": Snapshot()}, quote_time="2026/08/21 10:00:00",
    )
    assert count == 1
    assert merged.at[0, "收盤價"] == 110
    assert merged.at[0, "漲跌幅"] == 10
    assert merged.at[0, "_quote_time"] == "2026/08/21 10:00:00"
    assert merged.at[0, "_交易日漲停價"] == 110
    assert merged.at[0, "_交易日跌停價"] == 90


def test_live_stock_limit_context_can_fall_back_to_change_rate():
    symbols = load_app_symbols(
        "_safe_number", "get_tick_size", "calculate_limits", "stock_limit_context",
        "stock_snapshot_limit_context",
    )
    snapshot = type("Snapshot", (), {"change_price": None, "change": None})()
    context = symbols["stock_snapshot_limit_context"](
        snapshot, 110, 10, now_tw=datetime(2026, 8, 21, 10, 0),
    )
    assert (context["today_up"], context["today_down"]) == (110, 90)


def test_profit_rooms_center_and_highlight_the_entered_target_price():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "st.session_state.calc_view_price = target_tick_price" in source
    assert "st.session_state.swing_view_price = swing_target_tick_price" in source
    assert '"_is_target": is_target' in source
    assert "border: 2px solid #40c4ff" in source
    assert "<div>維持率:" in source
    assert "<div>強制回補價:" in source
    assert "on_change=sync_swing_credit_defaults" in source
    assert "st.session_state.margin_ratio = 60.0" in source
    assert "st.session_state.margin_ratio = 90.0" in source


def test_stock_quote_refresh_uses_one_snapshot_batch_for_all_rows():
    symbols = load_app_symbols(
        "_safe_number", "get_tick_size", "calculate_limits", "stock_limit_context",
        "snapshot_change_rate", "price_change_amount", "stock_snapshot_limit_context",
        "fetch_stock_snapshot_map", "merge_realtime_stock_snapshots",
        "refresh_stock_quotes_for_codes", "shioaji_contract_limits", "get_shioaji_stock_contract", "_is_shioaji_auth_error",
    )

    class Snapshot:
        def __init__(self, code, close):
            self.code = code
            self.close = close
            self.change_rate = 1.5
            self.buy_price = close - 0.5
            self.sell_price = close

    class Contracts:
        Stocks = {"2330": SimpleNamespace(limit_up=111.5, limit_down=91.5),
                  "2317": SimpleNamespace(limit_up=222.5, limit_down=182.5)}

    api = type("API", (), {})()
    api.Contracts = Contracts()

    calls = []
    symbols["get_stream_quotes"] = lambda _api, contracts, **kwargs: (
        calls.append(list(contracts)) or [Snapshot("2330", 101), Snapshot("2317", 202)]
    )
    source = pd.DataFrame([
        {"代號": "2330", "收盤價": 100, "漲跌幅": 0},
        {"代號": "2317", "收盤價": 200, "漲跌幅": 0},
    ])
    refreshed, count = symbols["refresh_stock_quotes_for_codes"](
        source, True, api,
    )
    assert count == 2
    assert len(calls) == 1
    assert refreshed["收盤價"].tolist() == [101, 202]
    assert refreshed['_交易日漲停價'].tolist() == [111.5, 222.5]
    assert refreshed['_交易日跌停價'].tolist() == [91.5, 182.5]


def test_stock_price_only_refresh_preserves_every_strategy_field():
    symbols = load_app_symbols(
        "_safe_number", "snapshot_change_rate", "price_change_amount",
        "merge_realtime_stock_snapshots",
    )
    snapshot = type("Snapshot", (), {"close": 105, "change_rate": 5})()
    source = pd.DataFrame([{
        "代號": "2330", "收盤價": 100, "漲跌幅": 2,
        "戰略備註": "95-100平-105", "_points": [{"val": 100, "tag": "平"}],
        "_strategy_close": 100, "_ma5": 100, "狀態": "命中",
        "當日漲停價": 110, "當日跌停價": 90, "成交價價差": 2,
    }])
    strategy_columns = [column for column in source.columns
                        if column not in ("收盤價", "漲跌幅", "成交價價差")]
    refreshed, count = symbols["merge_realtime_stock_snapshots"](
        source, {"2330": snapshot}, price_only=True,
    )
    assert count == 1 and refreshed.at[0, "收盤價"] == 105
    assert refreshed.at[0, "漲跌幅"] == 5
    assert refreshed.at[0, "成交價價差"] == 5
    pd.testing.assert_frame_equal(
        refreshed[strategy_columns], source[strategy_columns], check_dtype=False,
    )

    full_symbols = load_app_symbols(
        "_safe_number", "snapshot_change_rate", "price_change_amount",
        "merge_realtime_stock_snapshots", "recalculate_row", "_stream_datetime",
    )
    full_symbols["stock_snapshot_limit_context"] = lambda *a, **k: None
    full_source = pd.DataFrame([{
        "代號": "2330", "收盤價": 100, "漲跌幅": 2,
        "戰略備註": "95-100平-105", "_points": [{"val": 100, "tag": "平"}],
        "_strategy_close": 100, "_ma5": 100, "狀態": "命中",
        "_交易日漲停價": 110, "_交易日跌停價": 90,
        "當日漲停價": 110, "當日跌停價": 90, "成交價價差": 2,
    }])
    limit_snapshot = type("Snapshot", (), {"close": 110, "change_rate": 10})()
    full_refreshed, full_count = full_symbols["merge_realtime_stock_snapshots"](
        full_source, {"2330": limit_snapshot}, points_map={}, price_only=False,
    )
    assert full_count == 1 and full_refreshed.at[0, "收盤價"] == 110
    assert full_refreshed.at[0, "漲跌幅"] == 10
    assert full_refreshed.at[0, "成交價價差"] == pytest.approx(10)
    assert full_refreshed.at[0, "狀態"] == "漲停"
    assert str(full_refreshed.at[0, "_quote_time"]).strip() != ""
    pd.testing.assert_frame_equal(
        full_refreshed[["戰略備註", "_points", "_strategy_close", "_ma5"]],
        full_source[["戰略備註", "_points", "_strategy_close", "_ma5"]],
        check_dtype=False,
    )

    app_source = APP_PATH.read_text(encoding="utf-8")
    button_start = app_source.index('"⏱️ 即時更新最新成交價"')
    button_end = app_source.index("if btn_clear_notes:", button_start)
    button_source = app_source[button_start:button_end]
    assert "price_only=False" in button_source
    assert "recalculate_row(" in button_source
    assert "refresh_persisted_stock_rows" not in button_source
    assert "update_strategy_signal_outcomes" not in button_source


def test_stock_main_and_independent_tables_share_column_order_and_compact_mode():
    columns = load_app_symbols("stock_strategy_display_columns")[
        "stock_strategy_display_columns"
    ]
    main_compact = columns(True, True, True, include_remove=True)
    independent_compact = columns(True, True, True, include_remove=False)
    assert main_compact[1:] == independent_compact
    assert main_compact[:7] == [
        "移除", "代號", "名稱", "戰略備註", "收盤價", "漲跌幅", "建議方向",
    ]
    full = columns(True, True, False, include_remove=False)
    assert full.index("訊號狀態") < full.index("市場一致")
    assert "盤中觸發" in full
    source = APP_PATH.read_text(encoding="utf-8")
    assert 'key="indep_stock_compact_table"' in source
    assert re.search(r'stock_strategy_display_columns\(\s+True, indep_is_daytrade', source)


def test_stock_refresh_actions_also_refresh_available_quotes_and_explanation_matches():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "重抓日 K、更新盤中條件或更新注意／處置名單時，會一併更新可取得的即時報價" in source
    assert "updated_count, quote_count = refresh_risk_metrics_for_codes" in source
    assert "updated_count, quote_count = refresh_daytrade_metrics_for_codes" in source
    market_button = source.index('key="refresh_risk_filter_market_data"')
    market_end = source.index("cache_sync_notice =", market_button)
    assert "refresh_stock_quotes_for_codes" in source[market_button:market_end]


def test_market_risk_rejects_error_pages_and_accepts_explicit_empty():
    import pytest
    validate = load_app_symbols('validate_market_risk_payload')['validate_market_risk_payload']
    for payload in ({}, {'stat': '系統忙碌'}, {'data': None}):
        with pytest.raises(ValueError):
            validate(payload, dict)
    assert validate({'stat': '很抱歉，沒有符合條件的資料!'}, dict)
    assert validate({'stat': '查詢成功', 'tables': []}, dict)
    assert validate([], list) == []


def test_risk_verification_is_scoped_to_each_stock_market():
    from types import SimpleNamespace
    checked = load_app_symbols('market_risk_checked_for_row', 'get_shioaji_stock_contract', '_is_shioaji_auth_error')['market_risk_checked_for_row']
    partial = {'last_attempt': '2026/09/05', 'updated': '', 'errors': ['上市注意: HTTPError']}
    assert not checked({'市場': '上市', '代號': '2330'}, partial)
    assert checked({'市場': '上櫃', '代號': '3441'}, partial)
    partial['errors'] = ['上櫃處置: HTTPError']
    assert checked({'市場': '上市', '代號': '2330'}, partial)
    assert not checked({'代號': '3441.TWO'}, partial)
    assert not checked({'代號': '2330'}, partial)
    partial['market_by_code'] = {'2221': '上櫃'}
    assert not checked({'代號': '2221'}, partial)
    partial['errors'] = ['上市處置: HTTPError']
    assert checked({'代號': '2221'}, partial)
    api = SimpleNamespace(Contracts=SimpleNamespace(Stocks={
        '2330': SimpleNamespace(exchange=SimpleNamespace(value='TSE')),
    }))
    partial['errors'] = ['上櫃處置: HTTPError']
    assert checked({'代號': '2330'}, partial, api)
    partial['errors'] = ['未知錯誤']
    assert not checked({'市場': '上市'}, partial)
    assert not checked({'市場': '上市'}, {})
    assert checked({'代號': '2330'}, {'updated': '2026/09/05', 'errors': []})


def test_risk_fetch_recovers_failed_source_without_refetching_successes(monkeypatch):
    import requests
    from types import SimpleNamespace
    symbols = load_app_symbols('fetch_market_risk_lists', 'validate_market_risk_payload',
                               'parse_twse_disposition_page_payload', 'parse_tpex_disposition_page_payload',
                               '_TPEX_SECURITY_LIST_URL')
    counts = {}
    sessions = []
    class Session:
        def __init__(self):
            sessions.append(self)
        def get(self, url, **kwargs):
            counts[url] = counts.get(url, 0) + 1
            if url.endswith('/announcement/notice') and counts[url] < 3:
                raise requests.ConnectionError('temporary gateway failure')
            payload = [] if '/v1/' in url else {'stat': 'OK', 'data': [], 'tables': []}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
        def close(self):
            pass
    monkeypatch.setattr(requests, 'Session', Session)
    symbols.update(requests=requests, _TPEX_ORIGIN='https://www.tpex.org.tw/',
                   _tpex_verified_session=Session, adjust_to_next_market_day=lambda d: d)
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    result = symbols['fetch_market_risk_lists']()
    assert result == ({}, [], [], {}, [])
    assert sorted(counts.values()) == [1] * 9 + [3]
    assert symbols['_TPEX_SECURITY_LIST_URL'] in counts
    assert len(sessions) == 11


def test_first_failed_risk_refresh_does_not_claim_success():
    merge = load_app_symbols('merge_market_risk_refresh')['merge_market_risk_refresh']
    result = merge({}, {'2330': 1}, ['2408'], [], ['上櫃未取得'], attempted_at='2026/09/05 12:00:00')
    assert result['updated'] == ''
    assert result['attention'] == {'2330': 1}
    recovered = merge(result, {}, [], [], [], attempted_at='2026/09/05 12:01:00')
    assert recovered['updated'] == '2026/09/05 12:01:00'
    assert recovered['disposition'] == []


def test_partial_refresh_preserves_new_current_risks():
    merge = load_app_symbols('merge_market_risk_refresh')['merge_market_risk_refresh']
    result = merge({'updated': 'yesterday', 'attention': {'2330': 2}, 'disposition': ['2408']},
                   {'2330': 1, '6226': 4}, ['3441'], [], ['timeout'])
    assert result['attention'] == {'2330': 2, '6226': 4}
    assert result['disposition'] == ['2408', '3441']
    assert result['updated'] == 'yesterday'


def test_partial_market_risk_refresh_keeps_last_complete_lists():
    merge = load_app_symbols("merge_market_risk_refresh")["merge_market_risk_refresh"]
    previous = {
        "attention": {"2330": 2}, "disposition": ["2408"],
        "disposition_tomorrow": [], "updated": "2026/08/21 09:00:00",
        "errors": [],
    }
    result = merge(
        previous, {}, [], [], ["上市注意: timeout"],
        attempted_at="2026/08/21 10:00:00",
    )
    assert result["attention"] == {"2330": 2}
    assert result["disposition"] == ["2408"]
    assert result["updated"] == "2026/08/21 09:00:00"
    assert result["last_attempt"] == "2026/08/21 10:00:00"
    assert result["using_last_success"] is True


def test_partial_market_risk_refresh_keeps_new_confirmed_next_open_disposition():
    merge = load_app_symbols("merge_market_risk_refresh")["merge_market_risk_refresh"]
    previous = {
        "attention": {"6226": 4}, "disposition": [],
        "disposition_tomorrow": [], "updated": "2026/08/31 17:00:00",
        "errors": [],
    }
    result = merge(
        previous, {}, [], ["6226"], ["上櫃注意: timeout"],
        attempted_at="2026/08/31 18:00:00",
    )
    assert result["attention"] == {"6226": 4}
    assert result["disposition_tomorrow"] == ["6226"]
    assert result["using_last_success"] is True


def test_disposition_preview_uses_next_market_day_not_calendar_tomorrow():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "adjust_to_next_market_day(" in source
    assert "_tpex_verified_session()" in source
    assert "'🔶 下個開盤日處置'" in source
    assert "'🔶 明天處置'" not in source


def test_disposition_period_status_skips_weekend_to_next_open_day():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "adjust_to_next_market_day",
        "disposition_period_status",
    )
    status = symbols["disposition_period_status"]
    assert status("1150824~1150828", date(2026, 8, 21)) == "next_open"
    assert status("115/08/24～115/08/28", date(2026, 8, 24)) == "today"


def test_tpex_live_disposition_page_fills_delayed_openapi_announcement():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "adjust_to_next_market_day",
        "disposition_period_status", "parse_tpex_disposition_page_payload",
    )
    parse = symbols["parse_tpex_disposition_page_payload"]
    payload = {
        "tables": [{
            "data": [[
                1, "115/08/28", "3441", "聯一光", 4,
                "115/08/31~115/09/04", "處置原因",
            ]],
        }],
    }
    current, next_open = parse(payload, target_date=date(2026, 8, 29))
    assert current == set()
    assert next_open == {"3441"}


def test_twse_live_disposition_page_fills_delayed_openapi_announcement():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "adjust_to_next_market_day",
        "disposition_period_status", "parse_twse_disposition_page_payload",
    )
    parse = symbols["parse_twse_disposition_page_payload"]
    payload = {
        "fields": ["序號", "公布日期", "證券代號", "證券名稱", "累計", "原因", "處置起迄時間"],
        "data": [[
            3, "*115/08/31", "6226", "光鼎", 1,
            "連續三次", "115/09/01～115/09/07",
        ]],
    }
    current, next_open = parse(payload, target_date=date(2026, 8, 31))
    assert current == set()
    assert next_open == {"6226"}


def test_attention_count_label_is_explicit_and_next_open_has_priority():
    symbols = load_app_symbols(
        "_as_float", "_format_compact_number", "calculate_risk_filter_result",
    )
    calculate = symbols["calculate_risk_filter_result"]
    row = {
        "代號": "6226", "收盤價": 22, "_ma5": 21,
        "_risk_ma20": 20, "_risk_ma20_slope": 1,
        "_risk_atr14": 1, "_risk_close_position": 70,
        "_risk_prev_high": 21.5, "_risk_prev_low": 19,
    }
    attention = calculate(
        row, "多頭", 2.0, attention_counts={"6226": 4},
        market_lists_updated=True,
    )
    assert attention["risk"] == "🔴 注意累計 4 次"
    next_open = calculate(
        row, "多頭", 2.0, attention_counts={"6226": 4},
        disposition_tomorrow_codes=["6226"], market_lists_updated=True,
    )
    assert next_open["risk"] == "🔶 下個開盤日處置"


def test_stock_ranking_and_option_plan_skip_redundant_fetches():
    source = APP_PATH.read_text(encoding="utf-8")
    ranking_start = source.index("def fetch_post_close_stock_ranking_context")
    ranking_end = source.index("def resolve_post_close_ranking_context", ranking_start)
    ranking_source = source[ranking_start:ranking_end]
    assert "'twse_daily'" not in ranking_source
    assert "'tpex_daily'" not in ranking_source
    assert "if asset_type in ('futures', 'combined')" in ranking_source

    option_start = source.index("if refresh_option_plan or settings_changed or direction_changed:")
    option_end = source.index("directional_quote = option_cache.get", option_start)
    option_source = source[option_start:option_end]
    assert option_source.count("select_txo_expiry(") == 1
    assert option_source.count("expiry_selection=expiry_selection") == 2

    pressure_start = source.index("def get_taifex_txo_open_interest_rows_nonblocking")
    pressure_end = source.index("def build_txo_pressure_rows", pressure_start)
    pressure_source = source[pressure_start:pressure_end]
    assert "daemon=True" in pressure_source
    build_pressure_end = source.index("def append_txo_pressure_history", pressure_end)
    assert "get_taifex_txo_open_interest_rows_nonblocking()" in source[
        pressure_end:build_pressure_end
    ]


def test_option_flow_and_swing_credit_use_mobile_safe_refresh_and_layout():
    source = APP_PATH.read_text(encoding="utf-8")
    select_start = source.index("def select_txo_flow_contracts")
    select_end = source.index("def calculate_option_flow_strength", select_start)
    assert "max_strikes=6" in source[select_start:select_end]
    calculate_end = source.index("def calculate_option_wall_scores", select_end)
    calculate_source = source[select_end:calculate_end]
    assert "bullish = components['BC'] + components['SP']" in calculate_source
    assert "bearish = components['SC'] + components['BP']" in calculate_source
    assert "seller = components['SC'] + components['SP']" in calculate_source
    history_start = source.index("def _new_txo_flow_tracker")
    history_end = source.index("def fetch_taifex_txo_daily_quotes", history_start)
    flow_source = source[history_start:history_end]
    assert "def _update_txo_flow_trackers_from_stream" in flow_source
    assert "def register_txo_flow_tracker" in flow_source
    assert "newly selected strike starts at its current exchange counter" in flow_source.lower()
    assert "max_points=5000" in flow_source
    assert "@st.fragment(run_every=5)" in flow_source
    assert "def render_txo_flow_indicator" in flow_source
    assert "build_option_flow_operation_advice(" in flow_source
    assert "訊號與操作判讀說明" in flow_source
    assert "calculate_txo_cumulative_flow_series(history)" in flow_source
    assert "build_txo_expanded_pressure_rows(" in flow_source
    assert "max_each_side=12, window_points=1200" in flow_source
    assert "calculate_option_flow_direction(history, pressure_result)" in flow_source
    assert "render_txo_pressure_profile(pressure_result)" in flow_source
    pressure_renderer = source[
        source.index("def render_txo_pressure_profile"):
        source.index("def build_txo_pressure_history_chart")
    ]
    assert "SC／SP 履約價支撐壓力" in pressure_renderer
    assert "不增加永豐快照" in pressure_renderer
    assert "盤中累積力量（口）" in flow_source
    assert "name='台指期'" in flow_source
    assert "autorange=True" in flow_source
    assert "range=[0, 100]" not in flow_source
    assert "最近 6 個履約價的 Call／Put" in flow_source
    shared_quote_source = source[source.index("def build_txo_flow_rows"):history_start]
    assert "snapshot_fallback=False" in shared_quote_source
    assert "get_taifex_txo_open_interest_rows_nonblocking()" in shared_quote_source
    assert "build_txo_pressure_rows(" not in flow_source
    oi_cache_source = source[
        source.index("def get_taifex_txo_open_interest_rows_nonblocking"):
        source.index("def build_txo_pressure_rows")
    ]
    assert "retry_after" in oi_cache_source
    assert "completed_at + 120.0" in oi_cache_source
    stream_payload_start = source.index("def _stream_payload")
    stream_payload_end = source.index("def _install_stream_callbacks", stream_payload_start)
    assert "_update_txo_flow_trackers_from_stream" in source[
        stream_payload_start:stream_payload_end
    ]

    swing_start = source.index('with tab2_2:')
    swing_end = source.index('with tab2_3:', swing_start)
    swing_source = source[swing_start:swing_end]
    assert 'delta_color="inverse"' in swing_source
    assert "swing_stop_delta = -swing_stop_loss_percent if swing_is_long" in swing_source
    table_start = swing_source.index("if not df_swing_calc.empty:")
    table_source = swing_source[table_start:]
    assert "width=swing_table_width" in table_source
    assert "width='stretch'" not in table_source

    day_start = source.index('with tab2:')
    day_end = source.index('with tab2_2:', day_start)
    day_source = source[day_start:day_end]
    assert 'day_is_long = direction.startswith("當沖多")' in day_source
    assert "day_stop_delta = -day_stop_loss_percent if day_is_long" in day_source
    assert 'f"{day_stop_delta:+g}%"' in day_source
    assert 'delta_color="inverse"' in day_source


def test_next_open_disposition_warns_without_changing_score_or_eligibility():
    symbols = load_app_symbols(
        "_as_float", "_to_number", "_format_compact_number", "calculate_risk_filter_result",
    )
    calculate = symbols["calculate_risk_filter_result"]
    row = {
        "代號": "3441", "收盤價": 130, "_ma5": 125,
        "_risk_ma20": 120, "_risk_ma20_slope": 1,
        "_risk_atr14": 10, "_risk_close_position": 70,
        "_risk_prev_high": 128, "_risk_prev_low": 110,
    }
    result = calculate(
        row, "多頭", 2.0, market_lists_updated=True,
        disposition_tomorrow_codes=["3441"],
    )
    normal = calculate(row, "多頭", 2.0, market_lists_updated=True)
    assert result == {**normal, "risk": "🔶 下個開盤日處置"}
    assert result["eligible"] is True

    active = calculate(row, "多頭", 2.0, disposition_codes=["3441"], disposition_tomorrow_codes=["3441"])
    assert active["risk"] == "🚫 處置中" and not active["eligible"]
    for threshold, attention in ((.5, {}), (2.0, {"3441": 2})):
        blocked = calculate(row, "多頭", threshold, attention_counts=attention, disposition_tomorrow_codes=["3441"])
        assert not blocked["eligible"] and blocked["risk"] == "🔶 下個開盤日處置"

    incomplete = calculate({"代號": "3441"}, "多頭", 2.0, disposition_tomorrow_codes=["3441"])
    assert not incomplete["eligible"] and incomplete["risk"] == "🔶 下個開盤日處置"


def test_strategy_prediction_width_fits_the_longest_visible_value():
    width = load_app_symbols("_content_column_width")["_content_column_width"]
    short = "多·待進場｜進 100｜停 96.5｜目 108.5｜保 —"
    long = "暫無新行情，保留上次預判" * 5 + short
    assert width([short, long] + [short] * 30, 108, full_content=True) == width([long], 108, full_content=True)
    assert width([long], 108, full_content=True) > 720
    assert width([short], 108, full_content=True) < 500
    assert width(["—"], 108, full_content=True) == 108
    assert width([long], 44, 120) == 120


def test_company_sync_is_deduplicated_capped_and_section_bounded():
    symbols = load_app_symbols(
        "COMPANY_SYNC_MAX_TICKERS", "fetch_company_event_sections",
    )
    calls = []

    def fake_fetcher(values):
        calls.append(tuple(values))
        return {"events": [{"ticker": values[0]}]}

    symbols["fetch_earnings_events"] = fake_fetcher
    symbols["fetch_taiwan_monthly_revenue_events"] = fake_fetcher
    symbols["fetch_us_revenue_events"] = fake_fetcher
    inputs = [f"{index:04d}" for index in range(20)] + ["0001"]
    results, errors, used = symbols["fetch_company_event_sections"](inputs)
    assert set(results) == {"earnings", "taiwan_revenue", "us_revenue"}
    assert errors == []
    assert len(used) == 12
    assert len(calls) == 3
    assert all(call == used for call in calls)


def test_calendar_sources_are_bounded_and_keep_partial_results():
    symbols = load_app_symbols(
        "fetch_calendar_base_sources", "fetch_selected_calendar_sources",
    )
    symbols["fetch_twse_holiday_events"] = lambda year: [{"date": f"{year}-01-01"}]
    symbols["fetch_twse_temporary_closure_events"] = lambda: [{"date": "2026-08-21"}]
    base, base_errors = symbols["fetch_calendar_base_sources"](2026)
    assert base_errors == []
    assert base["holidays"] == [{"date": "2026-01-01"}]
    assert base["temporary"] == [{"date": "2026-08-21"}]

    symbols["fetch_fomc_events"] = lambda year: [{"title": "FOMC", "year": year}]

    def failed_cpi(_year):
        raise TimeoutError("test")

    symbols["fetch_bls_cpi_events"] = failed_cpi
    selected, selected_errors = symbols["fetch_selected_calendar_sources"](
        2026, {"FOMC 利率決議", "美國 CPI"}, set(),
    )
    assert selected["FOMC"] == [{"title": "FOMC", "year": 2026}]
    assert selected["CPI"] == []
    assert selected_errors == ["CPI: TimeoutError"]


def test_calendar_source_failure_keeps_each_last_success_feed():
    merge = load_app_symbols("merge_calendar_last_success")["merge_calendar_last_success"]
    previous = {
        "FOMC": [{"date": "2026-09-17"}],
        "CPI": [{"date": "2026-09-11"}],
    }
    merged, retained = merge(
        {"FOMC": [], "CPI": [{"date": "2026-10-14"}]}, previous,
    )
    assert merged["FOMC"] == previous["FOMC"]
    assert merged["CPI"] == [{"date": "2026-10-14"}]
    assert retained == ["FOMC"]


def test_taiex_history_fetches_months_independently_and_in_parallel():
    symbols = load_app_symbols("fetch_twse_taiex_daily_history")
    calls = []

    def fake_month(month_text, refresh_bucket=None):
        calls.append((month_text, refresh_bucket))
        year, month = int(month_text[:4]), int(month_text[4:6])
        return [{
            "ts": pd.Timestamp(year=year, month=month, day=15),
            "Open": 100.0, "High": 102.0, "Low": 99.0,
            "Close": 101.0, "Volume": np.nan,
        }]

    symbols["fetch_twse_taiex_month"] = fake_month
    result = symbols["fetch_twse_taiex_daily_history"](lookback_days=60)
    assert not result.empty
    assert {"Open", "High", "Low", "Close", "Volume"}.issubset(result.columns)
    assert 2 <= len(calls) <= 4
    assert sum(bucket is not None for _month, bucket in calls) == 1


def test_index_history_empty_refresh_keeps_stale_nonempty_data():
    symbols = load_app_symbols("get_cached_market_temperature_data")

    class FakeStreamlit:
        session_state = {
            "sj_logged_in": False,
            "sj_api": None,
            "_market_temperature_history_cache": {
                ("^TWII", 180, False, None): {
                    "saved_at": 0.0,
                    "df": pd.DataFrame(
                        [{"Open": 100, "High": 102, "Low": 99, "Close": 101}],
                        index=[pd.Timestamp("2026-08-20")],
                    ),
                    "attrs": {},
                    "source": "證交所官方歷史日K",
                }
            },
        }

    symbols["st"] = FakeStreamlit()
    symbols["fetch_market_temperature_data"] = lambda *_args, **_kwargs: (
        pd.DataFrame(), "",
    )
    # This case verifies the expired-cache fallback.  Do not rely on the
    # runner's uptime: a freshly started CI runner can have monotonic < 180.
    data, source = symbols["get_cached_market_temperature_data"](
        "^TWII", max_age_seconds=0,
    )
    assert not data.empty
    assert "暫時沿用" in source


def test_heavy_hidden_sources_require_an_active_keyed_tab():
    source = APP_PATH.read_text(encoding="utf-8")
    assert 'key="main_workspace_active_tab", on_change="rerun"' in source
    assert 'key="strategy_database_active_tab", on_change="rerun"' in source
    assert 'key="strategy_room_active_tab", on_change="rerun"' in source
    assert 'if tab1.open and futures_strategy_tab.open' in source
    assert 'key="profit_room_active_tab", on_change="rerun"' in source
    assert 'options_profit_active = bool(tab2.open and tab2_3.open)' in source
    assert 'if tab_fibo.open and (' in source
    assert 'database_institutional_active = bool(tab_db.open and sub_tab1.open)' in source
    assert 'reports_active = bool(tab_db.open and sub_tab2.open)' in source
    assert 'calendar_network_active = bool(tab3.open)' in source
    assert 'if tab1.open and stock_strategy_tab.open:' in source
    assert 'schedule_calendar_source_preload(' in source
    assert "calendar_preload_task['event'].wait(timeout=12)" in source


def test_stock_strategy_settings_are_manual_and_strategy_validation_tab_is_removed():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "key='stock_strategy_settings_open'" in source
    assert "手動開啟或收合；更新資料與頁面重新執行後會維持目前狀態" in source
    assert "_reopen_stock_strategy_settings = True" not in source
    assert '["📈 股票戰略室", "🧭 期貨戰略室"]' in source
    assert "validation_strategy_tab" not in source
    assert ")['hide_non_stock']" in source


def test_old_post_close_ranking_ui_removed_and_stock_futures_mounted():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "render_strategy_ranking(display_rows, strategy_mode, '期貨'," not in source
    assert "independent_rows, strategy_mode, '期貨獨立計算'" not in source
    assert "render_strategy_ranking(df_display, strategy_mode, '股票'," not in source
    assert "df_indep, indep_strategy_mode, '股票獨立計算'" not in source
    main_futures_table = source.index("key=futures_editor_key", source.index("def futures_column_config"))
    main_futures_advice = source.index("_render_settlement_rollover_advice(settlement_advice, settlement_window)")
    assert main_futures_table < main_futures_advice
    main_stock_table = source.index("key=stock_editor_key", source.index("stock_editor_key ="))
    stock_futures_call = source.index("render_stock_pool_futures_section(", main_stock_table)
    assert main_stock_table < stock_futures_call
    assert "查看策略信心明細" not in source
    assert "查看期貨策略信心明細" not in source
    assert "查看獨立計算信心明細" not in source


def test_streamlit_magic_ast_rewrite_is_disabled_for_large_app():
    config = (APP_PATH.parent / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    assert "magicEnabled = false" in config
    assert 'fileWatcherType = "none"' in config


def test_calendar_http_has_a_short_single_attempt_deadline():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    calendar_get = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_calendar_get"
    )
    calendar_source = ast.get_source_segment(source, calendar_get)
    assert "timeout=(3, 8)" in calendar_source
    assert "range(3)" not in calendar_source
    tradingview = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "fetch_tradingview_us_calendar"
    )
    tradingview_source = ast.get_source_segment(source, tradingview)
    assert "max_workers=4" in tradingview_source
    assert "timeout=(3, 9)" in tradingview_source


def test_daily_risk_refresh_uses_one_separate_batched_quote_update():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    raw_fetch = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "fetch_stock_data_raw"
    )
    risk_refresh = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "refresh_risk_metrics_for_codes"
    )
    raw_source = ast.get_source_segment(source, raw_fetch)
    risk_source = ast.get_source_segment(source, risk_refresh)
    assert "include_live_quote=True" in raw_source
    assert "include_live_quote and re.fullmatch" in raw_source
    assert "include_live_quote=False" in risk_source
    assert "refresh_stock_quotes_for_codes" in risk_source
    assert "fetch_stock_snapshot_map" not in risk_source


def test_goodinfo_fetch_uses_legacy_user_agent_without_browser_or_crawler_retries():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    wrapper = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "fetch_goodinfo_data"
    )
    wrapper_source = ast.get_source_segment(source, wrapper)
    assert 'requests.Session()' in wrapper_source
    assert "_GOODINFO_LEGACY_USER_AGENT" in wrapper_source
    assert "total_budget = 12.0" in wrapper_source
    assert '_parse_goodinfo_original_page' in wrapper_source
    assert "rate_limited" in wrapper_source
    assert "session.get(" in wrapper_source
    assert "session.post(" in wrapper_source
    assert "webdriver" not in wrapper_source
    assert "while " not in wrapper_source
    assert "crawl4ai" not in wrapper_source.lower()
    assert 'scrapling' not in wrapper_source.lower()


def test_verified_2026_bls_schedules_skip_blocked_network_retries():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for function_name, release_type in (
        ("fetch_bls_cpi_events", "cpi"),
        ("fetch_bls_employment_events", "employment"),
    ):
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == function_name
        )
        function_source = ast.get_source_segment(source, function)
        verified_position = function_source.index(
            f'_verified_bls_2026_events(year, "{release_type}")'
        )
        calendar_get_position = function_source.index('_calendar_get(')
        assert verified_position < calendar_get_position
        assert 'if verified_events:' in function_source
        assert 'return verified_events' in function_source


def test_current_bea_schedule_uses_full_official_page_before_fallback():
    source = APP_PATH.read_text(encoding="utf-8")
    assert 'BEA_RELEASE_SCHEDULE_URL = "https://www.bea.gov/news/schedule/full"' in source
    tree = ast.parse(source)
    for function_name in ("fetch_bea_gdp_events", "fetch_bea_core_pce_events"):
        function = next(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == function_name
        )
        function_source = ast.get_source_segment(source, function)
        assert function_source.index("_parse_bea_release_schedule") < function_source.index(
            "_tradingview_macro_events"
        )
        assert "if official_events and year >= current_year" in function_source


def test_opening_yahoo_batch_does_not_request_nonexistent_twf_symbol():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "fetch_opening_overseas_signals"
    )
    function_source = ast.get_source_segment(source, function)
    assert "['TWF=F']" not in function_source
    assert "_extract_yfinance_close(downloaded, 'TWF=F')" not in function_source
    assert "[item[1] for item in intraday_symbols.values()]" in function_source


def test_goodinfo_http_path_has_no_browser_dependency():
    requirements = (APP_PATH.parent / "requirements.txt").read_text(encoding="utf-8")
    packages_path = APP_PATH.parent / "packages.txt"
    packages = packages_path.read_text(encoding="utf-8") if packages_path.exists() else ""
    assert "selenium" not in requirements.lower()
    assert "crawl4ai" not in requirements.lower()
    assert "scrapling" not in requirements.lower()
    assert "chromium" not in packages.lower()


def test_fibo_tag_slots_keep_positions_and_restore_codes():
    symbols = load_app_symbols(
        "DEFAULT_FIBO_TAGS", "normalize_fibo_quick_tag", "normalize_fibo_tag_slots",
    )
    symbols["load_local_stock_names"] = lambda: (
        {"2330": "台積電", "2408": "南亞科", "2454": "聯發科", "6215": "和椿", "3535": "晶彩科"},
        {"台積電": "2330", "南亞科": "2408", "聯發科": "2454", "和椿": "6215", "晶彩科": "3535"},
    )
    values = ["台積電", "", "南亞科", "和椿", "晶彩科"]
    fallback = ["台積電(2330)", "南亞科(2408)", "聯發科(2454)", "和椿(6215)", "晶彩科(3535)"]
    assert symbols["normalize_fibo_tag_slots"](values, fallback) == [
        "台積電(2330)", "南亞科(2408)", "南亞科(2408)", "和椿(6215)", "晶彩科(3535)",
    ]


def test_shioaji_credentials_are_never_mixed_across_sources():
    symbols = load_app_symbols("resolve_shioaji_credentials")
    runtime = {"sj_key": "render-key", "sj_secret": ""}
    symbols["get_app_secret"] = lambda key, default='': runtime.get(key, default)
    symbols["logger"] = type("Logger", (), {"warning": staticmethod(lambda *_args: None)})()
    assert symbols["resolve_shioaji_credentials"]({
        "sj_key": "saved-key", "sj_secret": "saved-secret", "remember_sj": True,
    })[:2] == ("saved-key", "saved-secret")
    runtime["sj_secret"] = "render-secret"
    assert symbols["resolve_shioaji_credentials"]({})[:2] == ("render-key", "render-secret")


def test_render_uses_persistent_shioaji_env_and_cached_startup_snapshots():
    source = APP_PATH.read_text(encoding="utf-8")
    render_yaml = (APP_PATH.parent / "render.yaml").read_text(encoding="utf-8")
    requirements = (APP_PATH.parent / "requirements.txt").read_text(encoding="utf-8")
    assert "SHIOAJI_API_KEY" in render_yaml
    assert "SHIOAJI_SECRET_KEY" in render_yaml
    assert "st.session_state['_stock_cache_refresh_pending'] = False" in source
    assert "def _fetch_remote_scope_cached" in source
    assert "save_fibo_config(sync_cloud=False)" in source
    assert "def fetch_fibonacci_yahoo_history" in source
    assert "shioaji==1.7.8" in requirements


def test_shioaji_futures_resolver_uses_v17_lazy_root_api():
    symbols = load_app_symbols(
        "SHIOAJI_FUTURES_ROOT_ALIASES", "FUTURES_MONTH_CODE",
        "shioaji_futures_root_candidates", "expected_shioaji_futures_code",
        "_is_shioaji_auth_error", "_contract_delivery_month", "_is_actual_futures_contract",
        "resolve_shioaji_futures_contract",
    )

    class Contract:
        def __init__(self, code, root, month):
            self.code = code
            self.root = root
            self.delivery_month = month
            self.delivery_date = date(2026, 9, 16)

    class LazyContracts:
        def __init__(self):
            self.calls = []

        def futures(self, root, delivery_month=None):
            self.calls.append((root, delivery_month))
            if root == "MXF" and delivery_month == "202609":
                return [Contract("MXFI6", "MXF", "202609")]
            return []

    class API:
        def __init__(self):
            self.contracts = LazyContracts()

    api = API()
    contract = symbols["resolve_shioaji_futures_contract"](api, "MTX", "202609")
    assert contract.code == "MXFI6"
    assert api.contracts.calls[0] == ("MXF", "202609")
    assert symbols["expected_shioaji_futures_code"]("MTX", "202608") == "MXFH6"
    assert symbols["expected_shioaji_futures_code"]("CDF", "202609") == "CDFI6"


def test_expired_shioaji_session_is_invalidated_without_crashing_futures_room():
    symbols = load_app_symbols(
        "SHIOAJI_FUTURES_ROOT_ALIASES", "FUTURES_MONTH_CODE",
        "shioaji_futures_root_candidates", "expected_shioaji_futures_code",
        "_is_shioaji_auth_error", "_contract_delivery_month", "_is_actual_futures_contract",
        "_list_shioaji_futures_contracts", "resolve_shioaji_futures_contract", "remember_shioaji_auth_error",
    )

    class AuthError(Exception):
        pass

    class ExpiredContracts:
        def futures(self, *_args, **_kwargs):
            raise AuthError("Not authenticated")

    class API:
        contracts = ExpiredContracts()

    state = {"lock": threading.RLock()}
    symbols["_stream_state"] = lambda api: state
    assert symbols["resolve_shioaji_futures_contract"](API(), "TMF", "202609") is None
    assert state["connection_down"] and state["auth_error"] == "AuthError"
    assert symbols["_is_shioaji_auth_error"](TimeoutError("temporary timeout")) is False


def test_mobile_layout_prevents_metrics_and_table_cells_from_overlapping():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "@media (max-width: 480px)" in source
    assert "flex:1 1 100% !important" in source
    assert "text-overflow:ellipsis" in source
    assert "overflow-wrap:anywhere" in source
    assert "def render_compact_metric_card_grid" in source
    assert "compact-metric-grid index-level-metric-grid" in source
    assert "compact-metric-grid fibo-suggestion-metric-grid" in source
    assert "@media(max-width:700px){.compact-metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))" in source
    assert "@media(max-width:340px){.compact-metric-grid{grid-template-columns:1fr}}" in source


def test_index_operation_plan_colors_entry_stop_target_and_reward_risk_metrics():
    source = APP_PATH.read_text(encoding="utf-8")
    function_source = ast.get_source_segment(
        source,
        next(
            node for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef)
            and node.name == "render_index_plan_metric_cards"
        ),
    )
    assert "label_color" in function_source
    assert "index-plan-main-label' style='color:" in function_source
    assert "index-plan-main-value' style='color:" in function_source


def test_index_operation_plan_waits_and_retries_without_missing_data_warning():
    source = APP_PATH.read_text(encoding='utf-8')
    start = source.index('    if plan is None:', source.index('def render_operation_plan'))
    end = source.index("    st.session_state.pop('_index_trade_plan_auto_retry'", start)
    waiting_source = source[start:end]
    assert '正在載入加權與期貨日 K' in waiting_source
    assert "clear_index_market_data_cache()" in waiting_source
    assert '目前缺少足夠的加權或期貨日 K' not in source
    assert "'label': entry_label_15m, 'label_color': '#40c4ff'" in source
    assert "entry_label_15m = '確切觸發價（MIT）' if is_rt_15m else '觀察進場區'" in source
    assert "'label': '失效／停損', 'label_color': '#ffc107'" in source
    assert "'label': '短波進場點', 'label_color': '#40c4ff'" in source
    assert "'label': '短波停損', 'label_color': '#ffc107'" in source
    assert "entry_rr_color" in source
    assert "short_rr_color" in source
    assert 'seed_date = _post_close_target_date()[1]' in source
    assert 'if option_page and _post_close_target_date()[1] != seed_date:' in source


def test_phone_charts_keep_payoff_levels_outside_the_plot_canvas():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = {
        node.name: ast.get_source_segment(source, node)
        for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    payoff_source = functions["build_txo_payoff_chart"]
    level_source = functions["get_txo_payoff_level_items"]
    fibo_source = functions["plot_fibonacci_chart"]
    assert "'目前'" in level_source
    assert "'損益兩平'" in level_source
    assert "fig.add_annotation" not in payoff_source
    assert "fig.add_vline" not in payoff_source
    assert "showlegend=False" in payoff_source
    assert "title=dict(text='到期損益曲線" not in payoff_source
    assert 'st.markdown("#### 到期損益曲線（每口／每組）")' in source
    assert "compact-metric-grid txo-payoff-level-grid" in source
    assert "padding_ratio=0.10" in fibo_source
    assert "displayModeBar': False" in fibo_source
    assert "orientation='h'" in fibo_source


def test_futures_settlement_cutover_uses_taipei_1330_and_official_date_first():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "adjust_to_next_market_day",
        "futures_expiry_date", "FUTURES_STANDARD_SETTLEMENT_TYPES",
        "FUTURES_STANDARD_SETTLEMENT_ROOTS", "FUTURES_SETTLEMENT_CUTOFF",
        "_normalize_futures_taipei_datetime", "is_futures_contract_settled",
    )
    is_settled = symbols["is_futures_contract_settled"]
    tz_tw = pytz.timezone("Asia/Taipei")
    before = tz_tw.localize(datetime(2026, 8, 19, 13, 29))
    after = tz_tw.localize(datetime(2026, 8, 19, 13, 30))
    assert not is_settled("CDF", "202608", "股票", now_dt=before)
    assert is_settled("CDF", "202608", "股票", now_dt=after)
    assert not is_settled("CDF", "202609", "股票", now_dt=after)

    # 非第三週三商品不套錯誤的月契約估算；若官方提供最後交易日，則優先採用。
    assert not is_settled("ABC", "202608", "商品", now_dt=after)
    assert is_settled(
        "ABC", "202608", "商品", actual_last_trading="2026/08/19",
        now_dt=after,
    )
    # 官方只給日期或 midnight 時，結算切點仍是 13:30，不可在午夜提前刪除。
    assert not is_settled(
        "ABC", "202608", "商品", actual_last_trading="2026-08-19",
        now_dt=tz_tw.localize(datetime(2026, 8, 19, 13, 29)),
    )
    assert is_settled(
        "ABC", "202608", "商品", actual_last_trading="2026-08-19 00:00:00",
        now_dt=after,
    )
    assert is_settled(
        "ABC", "202608", "商品", actual_last_trading="115/08/19",
        now_dt=after,
    )


def test_filter_active_futures_rows_restarts_near_month_after_settlement():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "adjust_to_next_market_day",
        "futures_expiry_date", "FUTURES_STANDARD_SETTLEMENT_TYPES",
        "FUTURES_STANDARD_SETTLEMENT_ROOTS", "FUTURES_SETTLEMENT_CUTOFF",
        "_normalize_futures_taipei_datetime", "is_futures_contract_settled",
        "filter_active_futures_rows",
    )
    rows = pd.DataFrame([
        {"契約鍵": "CDF:202608", "期貨代碼": "CDF", "契約月份": "202608", "商品類型": "股票"},
        {"契約鍵": "CDF:202609", "期貨代碼": "CDF", "契約月份": "202609", "商品類型": "股票"},
        {"契約鍵": "TX:202608", "期貨代碼": "TX", "契約月份": "202608", "商品類型": "指數", "指數期貨": True},
        {"契約鍵": "TX:202609", "期貨代碼": "TX", "契約月份": "202609", "商品類型": "指數", "指數期貨": True},
    ])
    tz_tw = pytz.timezone("Asia/Taipei")
    active, removed = symbols["filter_active_futures_rows"](
        rows, tz_tw.localize(datetime(2026, 8, 19, 13, 30)),
    )
    assert set(removed) == {"CDF:202608", "TX:202608"}
    assert set(active["契約鍵"]) == {"CDF:202609", "TX:202609"}
    assert set(active["月份順位"]) == {0}
    assert not active["次月期貨"].any()


def test_prune_futures_settlement_state_removes_old_rank_and_live_keys():
    symbols = load_app_symbols(
        "get_holidays", "is_market_closed_func", "adjust_to_next_market_day",
        "futures_expiry_date", "FUTURES_STANDARD_SETTLEMENT_TYPES",
        "FUTURES_STANDARD_SETTLEMENT_ROOTS", "FUTURES_SETTLEMENT_CUTOFF",
        "_normalize_futures_taipei_datetime", "is_futures_contract_settled",
        "filter_active_futures_rows", "prune_futures_settlement_state",
    )
    state = {
        "universe": [
            {"契約鍵": "CDF:202608", "期貨代碼": "CDF", "契約月份": "202608", "商品類型": "股票"},
            {"契約鍵": "CDF:202609", "期貨代碼": "CDF", "契約月份": "202609", "商品類型": "股票"},
        ],
        "rank_cache": {"CDF:202608": {"當日成交口數": 99}, "CDF:202609": {"當日成交口數": 10}},
        "live_cache": {"CDF:202608": {"收盤價": 99}, "CDF:202609": {"收盤價": 10}},
        "manual": ["CDF:202608", "CDF:202609"],
        "ignored": ["CDF:202608"],
    }
    tz_tw = pytz.timezone("Asia/Taipei")
    pruned, removed = symbols["prune_futures_settlement_state"](
        state, tz_tw.localize(datetime(2026, 8, 19, 13, 30)),
    )
    assert removed == ["CDF:202608"]
    assert "CDF:202608" not in pruned["rank_cache"]
    assert "CDF:202608" not in pruned["live_cache"]
    assert pruned["manual"] == ["CDF:202608", "CDF:202609"]
    assert pruned["ignored"] == []


def test_only_small_stock_futures_excludes_index_and_etf_products():
    predicate = load_app_symbols("is_small_stock_futures_record")["is_small_stock_futures_record"]
    assert predicate({"商品類型": "股票", "小型期貨": True, "指數期貨": False, "ETF期貨": False})
    assert not predicate({"商品類型": "指數", "小型期貨": True, "指數期貨": True, "ETF期貨": False})
    assert not predicate({"商品類型": "ETF", "小型期貨": True, "指數期貨": False, "ETF期貨": True})
    assert not predicate({"商品類型": "股票", "小型期貨": False, "指數期貨": False, "ETF期貨": False})


def test_only_night_futures_filter_excludes_day_contracts_and_uses_night_volume_order():
    symbols = load_app_symbols(
        "TAIFEX_NIGHT_SESSION_ROOTS", "is_futures_night_session_product",
        "is_small_stock_futures_record", "filter_futures_strategy_display_rows",
    )
    filter_rows = symbols["filter_futures_strategy_display_rows"]
    rows = pd.DataFrame([
        {
            "契約鍵": "TX:202609", "期貨代碼": "TX", "交易時段": "日盤+夜盤",
            "商品類型": "指數", "指數期貨": True, "ETF期貨": False, "小型期貨": False,
            "次月期貨": False, "月份順位": 0, "當日成交口數": 900, "夜盤成交口數": 45,
        },
        {
            "契約鍵": "QFF:202609", "期貨代碼": "QFF", "交易時段": "日盤+夜盤",
            "商品類型": "股票", "指數期貨": False, "ETF期貨": False, "小型期貨": False,
            "次月期貨": False, "月份順位": 0, "當日成交口數": 300, "夜盤成交口數": 80,
        },
        {
            "契約鍵": "DAY:202609", "期貨代碼": "DAY", "交易時段": "日盤",
            "商品類型": "股票", "指數期貨": False, "ETF期貨": False, "小型期貨": False,
            "次月期貨": False, "月份順位": 0, "當日成交口數": 1200,
        },
    ])

    visible = filter_rows(rows, only_night=True, hide_index=False, minimum_volume=1)
    assert visible["契約鍵"].tolist() == ["QFF:202609", "TX:202609"]
    assert "DAY:202609" not in set(visible["契約鍵"])

    without_index = filter_rows(rows, only_night=True, hide_index=True, minimum_volume=1)
    assert without_index["契約鍵"].tolist() == ["QFF:202609"]


def test_requested_futures_controls_and_company_tab_order_are_present():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "🚨 官方上市處置公告" in source
    assert "🚨 官方上櫃處置公告" in source
    assert "st.columns(\n            3, gap='small', vertical_alignment='center'\n        )" in source
    assert "taiwan_tab, us_tab, earnings_tab, event_tab = st.tabs" in source
    assert "只顯示夜盤期貨" in source
    assert source.index("只顯示夜盤期貨") > source.index("只顯示小型股票期貨")
    assert source.index("只顯示夜盤期貨") < source.index("隱藏小型期貨")
    compact_start = source.index("futures_compact_columns = [")
    compact_end = source.index("futures_full_columns = [", compact_start)
    compact_columns = source[compact_start:compact_end]
    assert compact_columns.index("'收盤價'") < compact_columns.index("'方向'")
    assert compact_columns.index("'進出場點位'") < compact_columns.index("'支撐壓力'")
    assert "精簡主表（獨立計算）" in source
    assert "futures_independent_compact_table" in source


def test_directional_option_quality_rejects_negative_or_unreachable_trades():
    evaluate = load_app_symbols("evaluate_txo_directional_quality")["evaluate_txo_directional_quality"]
    good = evaluate(100, 3500, -2000, 0.48, 8, "中", True)
    assert good["trade_ready"]
    assert good["payoff_ratio"] >= 1.25

    # 放寬版只讓仍有正目標情境、可達損益兩平且報酬／風險尚可的
    # 候選進入小部位觀察；不會把負損益候選標成可交易。
    small = evaluate(100, 2000, -2000, 0.35, 19, "中", True)
    assert not small["trade_ready"]
    assert small["small_position_ready"]

    poor = evaluate(100, -500, -2000, 0.32, 22, "低", False)
    assert not poor["trade_ready"]
    assert not poor["small_position_ready"]
    assert "目標情境仍未獲利" in poor["quality_notes"]
    assert "買賣價差過寬" in poor["quality_notes"]


def test_option_scenario_color_follows_actual_profit_sign():
    color = load_app_symbols("_txo_scenario_color")["_txo_scenario_color"]
    assert color(100) == "#ff4b4b"
    assert color(-100) == "#00c853"
    assert color(0) == "#cbd5e1"


def test_stock_limit_context_switches_display_reference_at_1430():
    symbols = load_app_symbols(
        "_safe_number", "get_tick_size", "calculate_limits", "stock_limit_context"
    )
    context = symbols["stock_limit_context"]
    before = context(100, 105, datetime(2026, 8, 20, 14, 29, tzinfo=pytz.timezone("Asia/Taipei")))
    after = context(100, 105, datetime(2026, 8, 20, 14, 30, tzinfo=pytz.timezone("Asia/Taipei")))
    assert (before["today_up"], before["today_down"]) == (110.0, 90.0)
    assert (before["display_up"], before["display_down"]) == (110.0, 90.0)
    assert (after["today_up"], after["today_down"]) == (110.0, 90.0)
    assert (after["display_up"], after["display_down"]) == (115.5, 94.5)


def test_stock_direction_basis_is_compact_but_keeps_key_signals():
    symbols = load_app_symbols("_as_float", "determine_stock_direction")
    result = symbols["determine_stock_direction"]({
        "收盤價": 100, "漲跌幅": 1, "_ma5": 95, "_risk_ma20": 90,
        "_risk_ma20_slope": 1, "_risk_prev_high": 105, "_risk_prev_low": 85,
        "_risk_close_position": 70,
    })
    assert result["label"] == "🔴 建議多"
    assert result["basis"] == "日K｜日 K 站上 5 日線、日 K 站上 20 日線"
    assert "多 " not in result["basis"]


def test_fibo_quick_tag_resolves_nanya_technology_code():
    symbols = load_app_symbols("normalize_fibo_quick_tag")
    normalize = symbols["normalize_fibo_quick_tag"]
    code_map = {"2408": "南亞科"}
    name_map = {"南亞科": "2408"}
    assert normalize("南亞科", code_map, name_map) == "南亞科(2408)"
    assert normalize("南亞科（2408.TW）", code_map, name_map) == "南亞科(2408)"


def test_sinopac_list_parser_reads_current_direct_pdf_layout():
    symbols = load_app_symbols("parse_sinopac_report_list")
    reports = symbols["parse_sinopac_report_list"](
        """
        <div class="research-list"><ul><li>
          <a href="/upload/sinopac/researchContent/latest.pdf">台指期籌碼快訊</a>
          <span>2026/08/11</span>
        </li></ul></div>
        """,
        "https://www.spf.com.tw/sinopacSPF/research/list.do?id=test",
    )
    assert reports == [{
        "日期": "2026-08-11",
        "title": "台指期籌碼快訊",
        "url": "https://www.spf.com.tw/upload/sinopac/researchContent/latest.pdf",
    }]


def test_sinopac_text_proxy_parser_keeps_official_pdf_link():
    symbols = load_app_symbols("parse_sinopac_report_markdown")
    reports = symbols["parse_sinopac_report_markdown"](
        "[台指期籌碼快訊](https://www.spf.com.tw/upload/sinopac/researchContent/latest.pdf) 2026/08/11"
    )
    assert reports == [{
        "日期": "2026-08-11",
        "title": "台指期籌碼快訊",
        "url": "https://www.spf.com.tw/upload/sinopac/researchContent/latest.pdf",
    }]


def test_legacy_company_events_are_restored_to_calendar_sections():
    symbols = load_app_symbols("empty_company_event_snapshot", "normalize_company_event_snapshot")
    snapshot = symbols["normalize_company_event_snapshot"]({
        "updated_at": "2026/08/11 12:00",
        "tickers": "2408",
        "events": [{
            "date": "2026-08-11", "title": "南亞科 月營收 MOM+1%／YOY+2%",
            "source": "TWSE OpenAPI（MOPS 每月營收）", "ticker": "2408",
        }],
    })
    assert len(snapshot["taiwan_revenue"]["events"]) == 1
    assert snapshot["taiwan_revenue"]["events"][0]["market"] == "台股"
    assert len(snapshot["events"]) == 1


def test_revenue_announcement_date_override_persists_in_snapshot():
    symbols = load_app_symbols(
        "empty_company_event_snapshot", "normalize_company_event_snapshot",
        "apply_revenue_announcement_date_overrides",
    )
    snapshot = {
        "taiwan_revenue": {"events": [{
            "date": "2026-08-05", "title": "南亞科 7月營收",
            "ticker": "2408", "market": "台股", "source": "MOPS 單一公司月營收",
            "detail": "MOPS 單一公司資料（公告日未提供，顯示系統偵測日）；",
            "revenue": {"company": "南亞科", "revenue_month": "11507"},
        }]},
    }
    corrected = symbols["apply_revenue_announcement_date_overrides"](
        snapshot, {"2408:11507": "2026-08-04"}
    )
    event = corrected["taiwan_revenue"]["events"][0]
    assert event["date"] == "2026-08-04"
    assert event["revenue"]["report_date"] == "2026-08-04"
    assert corrected["revenue_date_overrides"] == {"2408:11507": "2026-08-04"}

    event["date"] = "2026-08-05T13:42:00"
    event["revenue"]["announcement_datetime"] = "2026-08-05T13:42:00"
    official = symbols["apply_revenue_announcement_date_overrides"](corrected)
    assert official["taiwan_revenue"]["events"][0]["date"] == "2026-08-05T13:42:00"


def test_saved_manual_revenue_date_remains_authoritative_after_sync():
    symbols = load_app_symbols(
        "empty_company_event_snapshot", "normalize_company_event_snapshot",
        "apply_revenue_announcement_date_overrides",
    )
    snapshot = {
        "revenue_date_overrides": {"2408:11507": "2026-08-04"},
        "taiwan_revenue": {"events": [{
            "date": "2026-08-05", "title": "南亞科 7月營收", "ticker": "2408",
            "revenue": {
                "company": "南亞科", "revenue_month": "11507",
                "date_source": "月營收值採 MOPS；公告日採 FinMind 收錄日",
            },
        }]},
    }
    corrected = symbols["apply_revenue_announcement_date_overrides"](snapshot)
    assert corrected["taiwan_revenue"]["events"][0]["date"] == "2026-08-04"
    assert corrected["revenue_date_overrides"]["2408:11507"] == "2026-08-04"


def test_finmind_revenue_date_is_unchanged_without_manual_override():
    symbols = load_app_symbols(
        "empty_company_event_snapshot", "normalize_company_event_snapshot",
        "apply_revenue_announcement_date_overrides",
    )
    snapshot = {
        "taiwan_revenue": {"events": [{
            "date": "2026-08-10", "title": "台積電 7月營收", "ticker": "2330",
            "revenue": {
                "company": "台積電", "revenue_month": "11507",
                "date_source": "月營收值採 MOPS；公告日採 FinMind 收錄日",
            },
        }]},
    }
    corrected = symbols["apply_revenue_announcement_date_overrides"](snapshot)
    assert corrected["taiwan_revenue"]["events"][0]["date"] == "2026-08-10"
    assert corrected["revenue_date_overrides"] == {}


def test_explicit_user_revenue_date_correction_is_not_discarded():
    symbols = load_app_symbols(
        "empty_company_event_snapshot", "normalize_company_event_snapshot",
        "apply_revenue_announcement_date_overrides",
    )
    snapshot = {
        "taiwan_revenue": {"events": [{
            "date": "2026-08-03", "title": "南亞科 7月營收", "ticker": "2408",
            "revenue": {
                "company": "南亞科", "revenue_month": "11507",
                "date_source": "多來源公開營收報導日期（採 Google News 營收報導）",
            },
        }]},
    }
    corrected = symbols["apply_revenue_announcement_date_overrides"](
        snapshot, {"2408:11507": "2026-08-04"},
    )
    assert corrected["taiwan_revenue"]["events"][0]["date"] == "2026-08-04"
    assert corrected["revenue_date_overrides"]["2408:11507"] == "2026-08-04"


def test_calendar_date_only_value_does_not_shift_to_previous_day():
    parse_date = load_app_symbols("parse_calendar_event_date")["parse_calendar_event_date"]
    assert parse_date("2026-08-04") == date(2026, 8, 4)
    assert parse_date("2026-08-03T17:00:00Z") == date(2026, 8, 4)


def test_fibonacci_initial_view_is_core_zero_to_one_range():
    view = load_app_symbols("fibonacci_initial_y_range")["fibonacci_initial_y_range"]
    assert view(100, 200) == (95, 205)
    assert view(100, 100) == (None, None)


def test_fibo_stock_price_format_keeps_significant_trailing_zeroes():
    symbols = load_app_symbols(
        "get_taiwan_tick_size", "round_to_tick", "_round_fibo_asset_price",
        "_format_fibo_number", "_format_fibo_trade_price", "_format_fibo_price_change",
    )
    # A whole-number stock price must never be rendered as 54 by stripping
    # the significant trailing zero from 540.
    assert symbols["_format_fibo_trade_price"](540, "stock") == "540.00"
    assert symbols["_format_fibo_trade_price"](550, "stock") == "550.00"
    assert symbols["_format_fibo_trade_price"](45958.6, "futures") == "45,959"
    assert symbols["_format_fibo_number"](540, 0) == "540"
    assert symbols["_format_fibo_price_change"](-1, "stock") == "-1.00"
    assert symbols["_format_fibo_price_change"](15.6, "futures") == "+16"


def test_fibo_advice_uses_compact_full_width_blocks():
    source = APP_PATH.read_text(encoding="utf-8")
    function_source = ast.get_source_segment(
        source,
        next(
            node for node in ast.parse(source).body
            if isinstance(node, ast.FunctionDef)
            and node.name == "render_fibonacci_trade_suggestion"
        ),
    )
    assert "fibo-range-grid" in function_source
    assert "fibo-explanation-box fibo-range-explanation" in function_source
    assert "header_cols = st.columns" not in function_source


def test_nested_google_sheet_payload_restores_fibo_tags():
    symbols = load_app_symbols(
        "_is_valid_data_cache_payload", "_decode_data_cache_payload",
        "_valid_fibo_tags", "_extract_fibo_tags",
    )
    tags = ["南亞科(2408)", "台積電(2330)", "鴻海(2317)", "聯發科(2454)", "和椿(6215)"]
    payload = {
        "success": True,
        "stock_data": [],
        "data": json.dumps({"fibo_tags": tags}, ensure_ascii=False),
    }
    decoded = symbols["_decode_data_cache_payload"](payload)
    assert symbols["_extract_fibo_tags"](decoded) == tags
    legacy = symbols["_decode_data_cache_payload"]({"tags": tags})
    assert symbols["_extract_fibo_tags"](legacy) == tags
    backup = {"fibo_tags": [], "fibo_tags_backup": {"tags": tags}}
    assert symbols["_extract_fibo_tags"](backup) == tags


def test_newer_fibo_backup_wins_over_valid_but_stale_primary_tags():
    symbols = load_app_symbols("_valid_fibo_tags", "_extract_fibo_tags")
    old_tags = ["A", "B", "C", "D", "E"]
    new_tags = ["南亞科(2408)", "台積電(2330)", "鴻海(2317)", "聯發科(2454)", "和椿(6215)"]
    payload = {
        "fibo_tags": old_tags,
        "fibo_tags_updated_at": "2026-08-20T09:00:00+08:00",
        "fibo_tags_backup": {
            "tags": new_tags,
            "updated_at": "2026-08-20T09:05:00+08:00",
        },
    }
    assert symbols["_extract_fibo_tags"](payload) == new_tags


def test_fibo_scope_readback_must_match_exact_saved_tags():
    symbols = load_app_symbols(
        "_valid_fibo_tags", "_extract_fibo_tags", "_json_safe",
        "_remote_scope_payload_matches",
    )
    symbols["GOOGLE_SCOPE_FIBO"] = "fibo_strategy"
    symbols["normalize_fibo_quick_tag"] = lambda value: str(value).strip()
    expected = {
        "fibo_tags": ["南亞科(2408)", "台積電(2330)", "鴻海(2317)", "聯發科(2454)", "和椿(6215)"],
        "fibo_tags_updated_at": "2026-08-20T10:00:00+08:00",
    }
    same = dict(expected, _scope_updated_at="2026-08-20T10:00:00+08:00")
    stale = dict(expected, fibo_tags=["A", "B", "C", "D", "E"])
    matches = symbols["_remote_scope_payload_matches"]
    assert matches("fibo_strategy", expected, same)
    assert not matches("fibo_strategy", expected, stale)


def test_scope_readback_ignores_envelope_time_but_verifies_query_removals():
    symbols = load_app_symbols('_json_safe', '_remote_scope_payload_matches')
    symbols['GOOGLE_SCOPE_FIBO'] = 'fibo_strategy'
    expected = {
        'quick_search_state': {'main': [], 'independent': ['2330 台積電'],
                               'updated_at': '2026-10-06T18:04:31+08:00'},
        '_scope_updated_at': '2026-10-06T17:14:02+08:00',
    }
    actual = dict(expected, _scope_updated_at='2026-10-06T18:05:11+08:00')
    matches = symbols['_remote_scope_payload_matches']
    for scope in ('stock_strategy', 'futures_strategy', 'company_events', 'strategy_signals'):
        assert matches(scope, expected, actual)
        assert matches(scope, expected, {k: v for k, v in actual.items() if k != '_scope_updated_at'})
        stale = dict(actual, quick_search_state=dict(expected['quick_search_state'], main=['2408 南亞科']))
        assert not matches(scope, expected, stale)
        stale_time = dict(actual, quick_search_state=dict(expected['quick_search_state'],
                                                          updated_at='2026-10-05T18:04:31+08:00'))
        assert not matches(scope, expected, stale_time)
    assert expected['_scope_updated_at'] == '2026-10-06T17:14:02+08:00'
    assert actual['_scope_updated_at'] == '2026-10-06T18:05:11+08:00'


def test_fibo_local_tags_are_available_without_cloud_and_survive_failed_restore():
    symbols = load_app_symbols('load_fibo_tags_from_local', 'reload_fibo_tags_from_cloud',
                               '_extract_fibo_tags', '_valid_fibo_tags', '_fibo_tag_timestamp',
                               '_newer_fibo_tag_payload', '_fibo_local_edit_time')
    local = ['手機1', '手機2', '手機3', '手機4', '手機5']
    state = {}
    symbols.update(
        st=SimpleNamespace(session_state=state),
        FIBO_TAG_CACHE_FILE='fibo', DEFAULT_FIBO_TAGS=['預設'] * 5,
        load_fibo_tag_cache=lambda: local,
        load_config=lambda: {},
        _read_json_cache_file=lambda path: {'updated_at': '2026-11-20 18:30:00'},
        normalize_fibo_quick_tag=str,
    )
    state['fibo_tags'] = symbols['load_fibo_tags_from_local']()
    assert state['fibo_tags'] == local and state['_fibo_tags_source'] == 'local_tag_cache'
    assert symbols['reload_fibo_tags_from_cloud']({}) == '雲端尚無五組有效的快速標籤'
    assert state['fibo_tags'] == local


def test_cache_merge_preserves_remote_device_sections():
    symbols = load_app_symbols(
        "_json_safe", "_valid_fibo_tags", "_merge_unique_records",
        "_merge_unique_values", "merge_strategy_signal_state", "_cache_payload_timestamp",
        "_state_updated_at", "_newer_timestamped_state", "_extract_fibo_tags",
        "_fibo_tag_timestamp", "_newer_fibo_tag_payload",
        "_safe_number", "merge_futures_official_snapshot", "_parse_futures_state_time",
        "_prefer_futures_state_section", "_merge_futures_strategy_state",
        "compact_futures_strategy_state",
        "empty_company_event_snapshot",
        "normalize_company_event_snapshot", "_newer_company_event_snapshot",
        "_merge_data_cache_payload",
    )
    remote = {
        "stock_data": [{"代號": "2330", "收盤價": 100}],
        "ignored_stocks": [],
        "all_candidates": ["2330"],
        "saved_notes": {"2330": "remote"},
        "cached_notes": {},
        "fibo_tags": ["A", "B", "C", "D", "E"],
        "strategy_signal_log": [{"dedupe_key": "remote-1"}],
        "company_event_snapshot": {"updated_at": "2026/08/10 10:00", "events": [{"date": "2026-08-10"}]},
        "quick_search_state": {
            "main": ["2330 台積電"], "independent": [],
            "updated_at": "2026-08-10T10:00:00+08:00",
        },
    }
    local = {
        "stock_data": [{"代號": "2317", "收盤價": 200}],
        "ignored_stocks": [],
        "all_candidates": ["2317"],
        "saved_notes": {"2317": "local"},
        "cached_notes": {},
        "fibo_tags": ["1", "2", "3", "4", "5"],
        "strategy_signal_log": [{"dedupe_key": "local-1"}],
        "company_event_snapshot": {"updated_at": "2026/08/11 10:00", "events": [{"date": "2026-08-11"}]},
        "quick_search_state": {
            "main": ["2408 南亞科"], "independent": ["2317 鴻海"],
            "updated_at": "2026-08-11T10:00:00+08:00",
        },
    }
    merged = symbols["_merge_data_cache_payload"](remote, local)
    assert {row["代號"] for row in merged["stock_data"]} == {"2330", "2317"}
    assert merged["fibo_tags"] == remote["fibo_tags"]
    assert {row["dedupe_key"] for row in merged["strategy_signal_log"]} == {"remote-1", "local-1"}
    assert merged["company_event_snapshot"]["updated_at"] == "2026/08/11 10:00"
    assert merged["quick_search_state"] == local["quick_search_state"]
    remote['display_settings'] = {'limit_rows': 5, 'hide_non_stock': False, 'updated_at': '2026-10-14'}
    local['display_settings'] = {'limit_rows': 6, 'hide_non_stock': True, 'updated_at': '2026-10-15'}
    remote['stock_source_updated_at'], local['stock_source_updated_at'] = '2026-10-14', '2026-10-15'
    merged = symbols['_merge_data_cache_payload'](remote, local)
    assert merged['display_settings'] == local['display_settings']
    assert merged['all_candidates'] == local['all_candidates']
    remote['strategy_ranking_snapshots'] = {
        'daytrade': {'updated_at': '2026-09-09T08:29:00+08:00', 'entries': [{'score': 80}]},
        'swing': {'updated_at': '2026-09-09T08:00:00+08:00', 'entries': [{'score': 60}]},
    }
    local['strategy_ranking_snapshots'] = {
        'daytrade': {'updated_at': '2026-09-09T08:00:00+08:00', 'entries': [{'score': 20}]},
        'swing': {'updated_at': '2026-09-09T08:20:00+08:00', 'entries': [{'score': 70}]},
    }
    merged = symbols['_merge_data_cache_payload'](remote, local)
    assert merged['strategy_ranking_snapshots']['daytrade']['entries'][0]['score'] == 80
    assert merged['strategy_ranking_snapshots']['swing']['entries'][0]['score'] == 70



def test_cache_merge_can_replace_cloud_stock_snapshot_without_resurrecting_old_rows():
    symbols = load_app_symbols(
        "_json_safe", "_valid_fibo_tags", "_merge_unique_records",
        "_merge_unique_values", "merge_strategy_signal_state", "_cache_payload_timestamp",
        "_state_updated_at", "_newer_timestamped_state", "_extract_fibo_tags",
        "_fibo_tag_timestamp", "_newer_fibo_tag_payload",
        "_safe_number", "merge_futures_official_snapshot", "_parse_futures_state_time",
        "_prefer_futures_state_section", "_merge_futures_strategy_state",
        "compact_futures_strategy_state",
        "empty_company_event_snapshot",
        "normalize_company_event_snapshot", "_newer_company_event_snapshot",
        "_merge_data_cache_payload",
    )
    remote = {
        "stock_data": [{"代號": "2330", "收盤價": 100}],
        "stock_data_updated_at": "2026-08-20T09:00:00+08:00",
        "fibo_tags": ["A", "B", "C", "D", "E"],
    }
    local = {
        "stock_data": [{"代號": "2408", "收盤價": 60}],
        "stock_data_updated_at": "2026-08-20T09:05:00+08:00",
        "fibo_tags": ["1", "2", "3", "4", "5"],
    }
    merged = symbols["_merge_data_cache_payload"](
        remote, local, replace_stock_data=True,
    )
    assert [row["代號"] for row in merged["stock_data"]] == ["2408"]
    assert merged["fibo_tags"] == remote["fibo_tags"]


def test_cache_merge_keeps_newer_remote_snapshot_when_local_session_is_stale():
    symbols = load_app_symbols(
        "_json_safe", "_valid_fibo_tags", "_merge_unique_records",
        "_merge_unique_values", "merge_strategy_signal_state", "_cache_payload_timestamp",
        "_state_updated_at", "_newer_timestamped_state", "_extract_fibo_tags",
        "_fibo_tag_timestamp", "_newer_fibo_tag_payload",
        "_safe_number", "merge_futures_official_snapshot", "_parse_futures_state_time",
        "_prefer_futures_state_section", "_merge_futures_strategy_state",
        "compact_futures_strategy_state",
        "empty_company_event_snapshot", "normalize_company_event_snapshot",
        "_newer_company_event_snapshot", "_merge_data_cache_payload",
    )
    remote = {
        "stock_data": [{"代號": "2330", "收盤價": 105}],
        "stock_data_updated_at": "2026-08-17T09:05:00+08:00",
        "fibo_tags": ["A", "B", "C", "D", "E"],
    }
    local = {
        "stock_data": [{"代號": "2330", "收盤價": 100}],
        "stock_data_updated_at": "2026-08-17T09:00:00+08:00",
    }
    merged = symbols["_merge_data_cache_payload"](
        remote, local, replace_stock_data=True,
    )
    assert merged["stock_data"][0]["收盤價"] == 105
    assert merged["stock_data_updated_at"] == remote["stock_data_updated_at"]


def test_newer_local_cache_snapshot_is_not_replaced_by_delayed_cloud_read():
    symbols = load_app_symbols(
        "_cache_payload_timestamp", "_prefer_newer_cache_payload",
    )
    remote = {
        "stock_data": [{"代號": "2330", "收盤價": 100}],
        "stock_data_updated_at": "2026-08-17T09:00:00+08:00",
    }
    local = {
        "stock_data": [{"代號": "2330", "收盤價": 105}],
        "stock_data_updated_at": "2026-08-17T09:05:00+08:00",
    }
    selected, source = symbols["_prefer_newer_cache_payload"](remote, local)
    assert source == "local_newer"
    assert selected["stock_data"][0]["收盤價"] == 105


def test_unversioned_local_stock_snapshot_cannot_replace_versioned_cloud_snapshot():
    symbols = load_app_symbols(
        "_cache_payload_timestamp", "_prefer_newer_cache_payload",
        "_json_safe", "_valid_fibo_tags", "_merge_unique_records",
        "_merge_unique_values", "merge_strategy_signal_state",
        "_state_updated_at", "_newer_timestamped_state", "_extract_fibo_tags",
        "_fibo_tag_timestamp", "_newer_fibo_tag_payload", "_safe_number",
        "merge_futures_official_snapshot", "_parse_futures_state_time",
        "_prefer_futures_state_section", "_merge_futures_strategy_state",
        "compact_futures_strategy_state",
        "empty_company_event_snapshot", "normalize_company_event_snapshot",
        "_newer_company_event_snapshot", "_merge_data_cache_payload",
    )
    remote = {
        "stock_data": [{"代號": "2330", "收盤價": 105}],
        "stock_data_updated_at": "2026-08-20T09:05:00+08:00",
    }
    local = {"stock_data": [{"代號": "2330", "收盤價": 90}]}
    merged = symbols["_merge_data_cache_payload"](
        remote, local, replace_stock_data=True,
    )
    assert merged["stock_data"][0]["收盤價"] == 105


def test_stock_snapshot_verification_checks_all_saved_strategy_fields():
    symbols = load_app_symbols("_json_safe", "_stock_rows_signature", "_stock_snapshot_matches")
    expected = {
        "stock_data": [{"代號": "8043", "收盤價": 154, "_daytrade_vwap": 157.45}],
    }
    assert symbols["_stock_snapshot_matches"](expected, expected)
    stale = {
        "stock_data": [{"代號": "8043", "收盤價": 160.5, "_daytrade_vwap": 158}],
    }
    assert not symbols["_stock_snapshot_matches"](stale, expected)


def test_timestamped_fibo_save_survives_failed_cloud_write_and_keeps_recovery_copy():
    symbols = load_app_symbols(
        "_json_safe", "_valid_fibo_tags", "_merge_unique_records",
        "_merge_unique_values", "merge_strategy_signal_state", "_cache_payload_timestamp",
        "_state_updated_at", "_newer_timestamped_state", "_fibo_tag_timestamp",
        "_newer_fibo_tag_payload", "_safe_number", "merge_futures_official_snapshot",
        "_parse_futures_state_time", "_prefer_futures_state_section",
        "_merge_futures_strategy_state", "compact_futures_strategy_state",
        "empty_company_event_snapshot",
        "normalize_company_event_snapshot", "_newer_company_event_snapshot",
        "_merge_data_cache_payload", "_extract_fibo_tags",
    )
    remote = {"stock_data": [], "fibo_tags": []}
    local = {
        "stock_data": [],
        "fibo_tags": ["南亞科(2408)", "台積電(2330)", "鴻海(2317)", "聯發科(2454)", "和椿(6215)"],
        "fibo_tags_updated_at": "2026-08-13T10:00:00+08:00",
    }
    ordinary = symbols["_merge_data_cache_payload"](remote, local)
    assert ordinary["fibo_tags"] == local["fibo_tags"]
    assert ordinary["fibo_tags_backup"]["tags"] == local["fibo_tags"]
    explicit = symbols["_merge_data_cache_payload"](
        remote, local, explicit_fibo_tag_save=True,
    )
    assert explicit["fibo_tags"] == local["fibo_tags"]
    assert explicit["fibo_tags_backup"]["tags"] == local["fibo_tags"]
    damaged_primary = dict(explicit, fibo_tags=[])
    assert symbols["_extract_fibo_tags"](damaged_primary) == local["fibo_tags"]


def test_untimestamped_default_tags_cannot_replace_empty_cloud_section():
    symbols = load_app_symbols(
        "_valid_fibo_tags", "_extract_fibo_tags", "_fibo_tag_timestamp",
        "_newer_fibo_tag_payload",
    )
    local_defaults = {"fibo_tags": ["A", "B", "C", "D", "E"]}
    assert symbols["_newer_fibo_tag_payload"](
        {"stock_data": []}, local_defaults,
    ) == {}


def test_futures_state_uses_its_own_timestamp_during_device_merge():
    symbols = load_app_symbols(
        "_json_safe", "_valid_fibo_tags", "_merge_unique_records",
        "_merge_unique_values", "merge_strategy_signal_state", "_cache_payload_timestamp",
        "_state_updated_at", "_newer_timestamped_state", "_extract_fibo_tags",
        "_fibo_tag_timestamp", "_newer_fibo_tag_payload",
        "_safe_number", "merge_futures_official_snapshot", "_parse_futures_state_time",
        "_prefer_futures_state_section", "_merge_futures_strategy_state",
        "compact_futures_strategy_state",
        "empty_company_event_snapshot", "normalize_company_event_snapshot",
        "_newer_company_event_snapshot", "_merge_data_cache_payload",
    )
    remote = {
        "stock_data": [], "fibo_tags": ["A", "B", "C", "D", "E"],
        "futures_strategy_state": {
            "updated_at": "2026-08-20T09:05:00+08:00",
            "rank_time": "2026/08/20 09:05:00",
            "rank_cache": {"MTX": {"當日成交口數": 12345}},
            "live_time": "2026/08/20 09:00:00",
            "live_cache": {"MTX": {"收盤價": 100}},
            "strategy_ranking_snapshots": {
                "daytrade": {"updated_at": "2026-08-20T08:29:00+08:00", "entries": [{"score": 80}]},
            },
        },
    }
    local = {
        "stock_data": [],
        "futures_strategy_state": {
            "updated_at": "2026-08-20T09:00:00+08:00",
            "rank_time": "2026/08/20 09:00:00",
            "rank_cache": {"MTX": {"當日成交口數": 100}},
            "live_time": "2026/08/20 09:06:00",
            "live_cache": {"MTX": {"收盤價": 105}},
            "strategy_ranking_snapshots": {
                "daytrade": {"updated_at": "2026-08-20T08:00:00+08:00", "entries": [{"score": 20}]},
                "swing": {"updated_at": "2026-08-20T08:20:00+08:00", "entries": [{"score": 70}]},
            },
        },
    }
    merged = symbols["_merge_data_cache_payload"](remote, local)
    assert merged["futures_strategy_state"]["rank_cache"]["MTX"]["當日成交口數"] == 12345
    assert merged["futures_strategy_state"]["live_cache"]["MTX"]["收盤價"] == 105
    assert merged["futures_strategy_state"]["strategy_ranking_snapshots"]["daytrade"]["entries"][0]["score"] == 80
    assert merged["futures_strategy_state"]["strategy_ranking_snapshots"]["swing"]["entries"][0]["score"] == 70


def test_newer_empty_futures_cache_is_a_tombstone_not_resurrected_data():
    symbols = load_app_symbols(
        "_json_safe", "_safe_number", "_state_updated_at", "_newer_timestamped_state",
        "merge_futures_official_snapshot", "_parse_futures_state_time",
        "_prefer_futures_state_section", "_merge_futures_strategy_state",
        "compact_futures_strategy_state",
    )
    remote = {
        "updated_at": "2026-08-20T09:00:00+08:00",
        "rank_updated_at": "2026-08-20T09:00:00+08:00",
        "rank_time": "2026/08/20 09:00:00",
        "rank_cache": {"MTX": {"當日成交口數": 12345}},
    }
    local = {
        "updated_at": "2026-08-20T09:05:00+08:00",
        "rank_updated_at": "2026-08-20T09:05:00+08:00",
        "rank_time": None,
        "rank_cache": {},
    }
    merged = symbols["_merge_futures_strategy_state"](remote, local)
    assert merged["rank_cache"] == {}
    assert merged["rank_time"] is None


def test_futures_cloud_snapshot_is_bounded_for_single_cell_storage():
    symbols = load_app_symbols("_json_safe", "_safe_number", "compact_futures_strategy_state")
    universe = [
        {
            "契約鍵": f"SSF:{index}", "期貨代碼": f"S{index}", "名稱": f"測試期貨{index}",
            "契約月份": "202609", "當日成交口數": 2000 - index,
            "收盤價": 100 + index, "進出場點位": "進100｜停95｜目110",
        }
        for index in range(1811)
    ]
    state = {
        "universe": universe,
        "rank_cache": {
            row["契約鍵"]: {"當日成交口數": row["當日成交口數"], "收盤價": row["收盤價"]}
            for row in universe
        },
        "live_cache": {}, "manual": ["SSF:1800"], "ignored": [],
        "updated_at": "2026-08-20T09:00:00+08:00",
    }
    compact = symbols["compact_futures_strategy_state"](state)
    assert len(json.dumps(compact, ensure_ascii=False)) <= 45000
    assert "SSF:1800" in compact["manual"]
    assert len(compact["universe"]) < len(universe)


def test_full_cloud_payload_compacts_logs_without_dropping_stock_indicators():
    symbols = load_app_symbols(
        "_json_safe", "_safe_number", "compact_futures_strategy_state",
        "_compact_cloud_data_cache_payload",
    )
    stock_rows = [{"代號": "2330", "收盤價": 100, "方向": "多頭", "信心分": 80}]
    payload = {
        "stock_data": stock_rows,
        "strategy_signal_log": [
            {"dedupe_key": f"signal-{index}", "detail": "測試訊號" * 20}
            for index in range(2000)
        ],
        "futures_strategy_state": {},
        "company_event_snapshot": {"events": []},
    }
    compact = symbols["_compact_cloud_data_cache_payload"](payload)
    assert compact["stock_data"] == stock_rows
    assert len(compact["strategy_signal_log"]) < 2000
    assert len(json.dumps(compact, ensure_ascii=False, separators=(",", ":"))) < 45100


def test_deleted_strategy_signal_wins_over_stale_cloud_copy():
    symbols = load_app_symbols(
        "_json_safe", "_merge_unique_records", "_merge_unique_values",
        "merge_strategy_signal_state",
    )
    remote = [
        {"dedupe_key": "deleted-1", "名稱": "舊訊號"},
        {"dedupe_key": "remote-2", "名稱": "遠端保留"},
    ]
    local = [{"dedupe_key": "local-3", "名稱": "本機新增"}]
    records, deleted = symbols["merge_strategy_signal_state"](
        remote, local, ["deleted-1"], [],
    )
    assert {row["dedupe_key"] for row in records} == {"remote-2", "local-3"}
    assert deleted == ["deleted-1"]


def test_daytrade_plan_rejects_limit_up_chase_with_low_reward_risk():
    symbols = load_app_symbols(
        "get_taiwan_tick_size", "round_to_tick", "get_tick_size", "move_tick",
        "_safe_number", "_as_float", "fmt_price", "build_trade_plan",
    )
    plan = symbols["build_trade_plan"](
        {
            "_daytrade_vwap": 158,
            "_daytrade_or_high": 160,
            "_daytrade_or_low": 157,
            "_daytrade_close": 160.5,
            "_daytrade_phase": "開盤區間完成",
            "當日漲停價": 162,
            "當日跌停價": 130,
        },
        "多頭", True, {"eligible": True, "rule": "觸發"},
    )
    assert plan["valid"] is False
    assert plan["reward_risk"] < 1.3
    assert "不追價" in plan["summary"]
    assert "可接受進場 ≤159.5" in plan["summary"]


def test_daytrade_plan_keeps_normal_breakout_when_space_is_sufficient():
    symbols = load_app_symbols(
        "get_taiwan_tick_size", "round_to_tick", "get_tick_size", "move_tick",
        "_safe_number", "_as_float", "fmt_price", "build_trade_plan",
    )
    plan = symbols["build_trade_plan"](
        {
            "_daytrade_vwap": 158,
            "_daytrade_or_high": 160,
            "_daytrade_or_low": 157,
            "_daytrade_close": 160.5,
            "_daytrade_phase": "開盤區間完成",
            "當日漲停價": 180,
            "當日跌停價": 130,
        },
        "多頭", True, {"eligible": True, "rule": "觸發"},
    )
    assert plan["valid"] is True
    assert plan["reward_risk"] >= 1.3
    assert "RR" in plan["summary"]


def test_daytrade_breakout_at_daily_limit_is_rejected_instead_of_moved_backwards():
    symbols = load_app_symbols(
        "get_taiwan_tick_size", "round_to_tick", "get_tick_size", "move_tick",
        "_safe_number", "_as_float", "fmt_price", "build_trade_plan",
    )
    common = {
        "_daytrade_vwap": 100, "_daytrade_or_high": 110,
        "_daytrade_or_low": 90, "_daytrade_close": 110,
        "_daytrade_phase": "開盤區間完成",
        "_交易日漲停價": 110, "_交易日跌停價": 90,
    }
    long_plan = symbols["build_trade_plan"](
        common, "多頭", True, {"eligible": True, "rule": "觸發"},
    )
    short_plan = symbols["build_trade_plan"](
        dict(common, _daytrade_close=90), "空頭", True,
        {"eligible": True, "rule": "觸發"},
    )
    assert long_plan["valid"] is False and long_plan["blocking_reason"] == "已到漲停"
    assert short_plan["valid"] is False and short_plan["blocking_reason"] == "已到跌停"


def test_stock_intraday_targets_use_today_limits_and_invalid_private_values_fall_back():
    ns = load_app_symbols('get_taiwan_tick_size', 'round_to_tick', 'get_tick_size',
                          'move_tick', '_as_float', '_safe_number', 'fmt_price', 'build_trade_plan',
                          'parse_trade_plan_numbers')
    base = {'_daytrade_vwap': 106.5, '_daytrade_or_high': 108,
            '_daytrade_or_low': 105, '_daytrade_close': 108.5,
            '_交易日漲停價': 110, '_交易日跌停價': 90,
            '當日漲停價': 119, '當日跌停價': 98}  # Next-session display after 14:30.
    long = ns['build_trade_plan'](base, '多頭', True, {'eligible': True})
    assert '目 110' in long['summary'] and not long['valid']  # Capped RR remains below 1.3.
    short = ns['build_trade_plan']({**base, '_daytrade_vwap': 94, '_daytrade_or_high': 95,
                                  '_daytrade_or_low': 92, '_daytrade_close': 91.9},
                                 '空頭', True, {'eligible': True})
    assert '目 90' in short['summary']
    fallback = ns['build_trade_plan']({**base, '_交易日漲停價': float('nan'),
                                     '_交易日跌停價': None, '當日漲停價': 110, '當日跌停價': 90},
                                    '多頭', True, {'eligible': True})
    assert fallback == long
    missing = ns['build_trade_plan']({k: v for k, v in base.items() if '停價' not in k},
                                   '多頭', True, {'eligible': True})
    assert not missing['valid'] and '尚未確認' in missing['summary']


def test_futures_capped_targets_and_contract_limits():
    ns = load_app_symbols('calculate_futures_strategy_levels', 'shioaji_contract_limits',
                          '_safe_number', 'round_futures_price', 'get_futures_tick_size',
                          'FUTURES_FIXED_TICK_SIZES', 'clamp_futures_intraday_levels', 'fmt_price')
    row = {'期貨代碼': 'CDF', '商品類型': '股票', '收盤價': 108, '開盤價': 106,
           '當日高': 108, '當日低': 105, '當日漲停價': 111, '當日跌停價': 90}
    long = ns['calculate_futures_strategy_levels'](row, '當沖', '偏多')
    assert '目 111' in long['進出場點位']
    short = ns['calculate_futures_strategy_levels'](
        {**row, '收盤價': 92, '當日高': 95, '當日低': 92, '當日跌停價': 89.5}, '當沖', '偏空')
    assert '目 89.5' in short['進出場點位']
    missing = ns['calculate_futures_strategy_levels']({**row, '當日漲停價': None}, '當沖', '偏多')
    assert '尚未確認' in missing['進出場點位']
    contract = SimpleNamespace(code='CDFJ6')
    api = SimpleNamespace(contracts=SimpleNamespace(info=lambda c: SimpleNamespace(limit_up=111.5, limit_down=91.5)))
    assert ns['shioaji_contract_limits'](api, contract) == (111.5, 91.5)
    assert ns['shioaji_contract_limits'](object(), SimpleNamespace(limit_up=110, limit_down=90)) == (110, 90)
    assert ns['clamp_futures_intraday_levels'](101, 80, 130, 119.7, 90.2, 1) == (101, 91, 119)


def test_stock_and_futures_ranking_freeze_boundaries():
    ns = load_app_symbols('ranking_snapshot_refresh_allowed', 'stock_swing_refresh_allowed')
    ns['is_market_closed_func'] = lambda day: day.weekday() >= 5
    allowed = ns['stock_swing_refresh_allowed']
    assert allowed('2026-09-09 08:29:59')
    assert not allowed('2026-09-09 08:30:00', True)
    assert not allowed('2026-09-09 13:29:59', True)
    assert not allowed('2026-09-09 14:00:00')
    assert allowed('2026-09-09 13:30:00', True)
    assert not allowed('2026-09-09T00:30:00Z', True)
    assert allowed('2026-09-12 12:00:00', True)


def test_calendar_only_explicitly_selected_companies():
    ns = load_app_symbols('company_calendar_key', 'selected_company_calendar_snapshot')
    snapshot = {'calendar_companies': ['2330'], 'earnings': {'events': [
        {'ticker': '2330.TW'}, {'ticker': 'META'}]},
        'us_revenue': {'events': [{'revenue': {'ticker': 'META'}}]}}
    filtered = ns['selected_company_calendar_snapshot'](snapshot)
    assert filtered['earnings']['events'] == [{'ticker': '2330.TW'}]
    assert filtered['us_revenue']['events'] == []
    assert len(snapshot['earnings']['events']) == 2
    snapshot['calendar_companies'] = []
    assert ns['selected_company_calendar_snapshot'](snapshot)['earnings']['events'] == []


def test_taiwan_revenue_calendar_text_keeps_only_company_month_and_growth():
    text = load_app_symbols('taiwan_revenue_calendar_text')['taiwan_revenue_calendar_text']
    assert text({
        'company': '台積電', 'revenue_month': '11508',
        'mom': '+10.1%', 'yoy': '+53.32%', 'announcement_time': '13:42',
    }) == '台積電 8月 MoM+10.1%／YoY+53.32%'


def test_all_ranking_snapshots_keep_scores_during_intraday_analysis():
    from types import SimpleNamespace
    ns = load_app_symbols(
        '_state_updated_at',
        'ranking_snapshot_refresh_allowed', 'stock_swing_refresh_allowed',
        'refresh_strategy_ranking_snapshots', 'refresh_stock_swing_snapshot', 'strategy_ranking_weights',
    )
    ns['is_market_closed_func'] = lambda day: False
    current = [pd.Timestamp('2026-09-09 08:29:00', tz='Asia/Taipei')]
    def timestamp(value):
        return pd.Timestamp(value)
    timestamp.now = lambda **kwargs: current[0]
    ns['pd'] = SimpleNamespace(Timestamp=timestamp, isna=pd.isna)
    state = {'stock_data': pd.DataFrame([{'代號': '2330', '收盤價': 100}])}
    ns['st'] = SimpleNamespace(session_state=state)
    ns['_post_close_target_date'] = lambda now: (now, date(2026, 9, 8))
    ns['resolve_post_close_ranking_context'] = lambda *args, **kwargs: {}
    ns['ranking_context_issues'] = lambda *args: []
    ns['build_strategy_ranking_entries'] = lambda rows, *args, **kwargs: [
        {'code': '2330', 'score': int(rows.iloc[0]['收盤價'])}]
    refresh = ns['refresh_stock_swing_snapshot']
    assert refresh(analysis=True)
    assert set(state['stock_strategy_ranking_snapshots']) == {'daytrade', 'swing'}
    original = dict(state['stock_strategy_ranking_snapshots'])
    state['stock_data'].loc[0, '收盤價'] = 999
    current[0] = pd.Timestamp('2026-09-09 09:00', tz='Asia/Taipei')
    assert not refresh(analysis=True)
    assert state['stock_strategy_ranking_snapshots'] == original
    current[0] = pd.Timestamp('2026-09-09 13:30', tz='Asia/Taipei')
    assert refresh(analysis=True)
    assert state['stock_strategy_ranking_snapshots']['daytrade']['entries'][0]['score'] == 999
    assert state['stock_strategy_ranking_snapshots']['swing']['target_date'] == '2026-09-09'
    futures = pd.DataFrame([{'期貨代碼': 'TX', '收盤價': 200}])
    assert ns['refresh_strategy_ranking_snapshots'](futures, 'futures', analysis=True)
    assert set(state['futures_strategy_ranking_snapshots']) == {'daytrade', 'swing'}


def test_intraday_auto_window_and_completion_gate():
    ns = load_app_symbols('intraday_auto_window_open', 'intraday_auto_interval', 'begin_intraday_auto_update', 'finish_intraday_auto_update')
    ns['is_market_closed_func'] = lambda d: d.weekday() >= 5
    tz = pytz.timezone('Asia/Taipei')
    window = ns['intraday_auto_window_open']
    assert window(tz.localize(datetime(2026, 9, 30, 9)), dt_time(9), dt_time(13, 30), stock=True)
    assert not window(tz.localize(datetime(2026, 9, 30, 13, 31)), dt_time(9), dt_time(13, 30), stock=True)
    assert not window(tz.localize(datetime(2026, 10, 3, 10)), dt_time(9), dt_time(13, 30), stock=True)
    assert window(tz.localize(datetime(2026, 10, 3, 1)), dt_time(15), dt_time(5))
    assert window(tz.localize(datetime(2026, 9, 30, 23)))  # Futures have no default window.
    state = {'sj_logged_in': True, 'sj_api': object()}
    ns['st'] = SimpleNamespace(session_state=state)
    assert not ns['begin_intraday_auto_update']('futures', False, 2)
    assert ns['begin_intraday_auto_update']('futures', True, 2)
    assert not ns['begin_intraday_auto_update']('futures', True, 2)
    ns['finish_intraday_auto_update']('futures', time.monotonic(), 1)
    assert not ns['begin_intraday_auto_update']('futures', True, 2)


def test_stream_refresh_only_visible_stocks_preserves_daily_strategy_and_quote_age():
    ns = load_app_symbols(
        'refresh_daytrade_metrics_for_codes', 'refresh_stock_quotes_for_codes', 'shioaji_contract_limits',
        'get_shioaji_stock_contract', '_is_shioaji_auth_error',
        'merge_realtime_stock_snapshots', 'fresh_strategy_stream_quote', '_stream_datetime',
        '_safe_number', '_stream_number', 'snapshot_change_rate', 'price_change_amount', 'get_tick_size',
    )
    now = pytz.timezone('Asia/Taipei').localize(datetime(2026, 11, 12, 10))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    ns['datetime'] = Clock
    rows = pd.DataFrame([{'代號': c, '收盤價': 100, '_ma5': 98, '_strategy_close': 100,
                          '戰略備註': '固定備註', '_points': [{'val': 99}], '漲跌幅': 0}
                         for c in ('2330', '2317', '0050', '9999')])
    quotes = {c: SimpleNamespace(code=c, close=101, source='stream', updated_at=now.replace(tzinfo=None),
                                change_rate=1, buy_price=100.5, sell_price=101) for c in ('2330', '2317')}
    calls = []
    ns['fetch_stock_snapshot_map'] = lambda api, codes, snapshot_fallback: (
        calls.append((codes, snapshot_fallback)) or {c: quotes[c] for c in codes})
    ns['ANALYSIS_MAX_WORKERS'] = 2
    subscriptions = []
    ns['sync_strategy_stream_scope'] = lambda api, contracts, room: subscriptions.append([c.code for c in contracts])
    ns['_is_opening_micro_window'] = lambda now: False
    ns['get_strategy_intraday_history'] = lambda api, contract, wait: pd.DataFrame()
    ns['calculate_daytrade_metrics'] = lambda *args, **kwargs: {'_daytrade_close': 101, '_daytrade_vwap': 100}
    ns['stock_snapshot_limit_context'] = lambda *a, **kw: None
    api = SimpleNamespace(Contracts=SimpleNamespace(Stocks={c: SimpleNamespace(code=c) for c in quotes}))
    # Restrict to one actual displayed row; hidden rows must remain byte-for-byte unchanged.
    result, metrics, count = ns['refresh_daytrade_metrics_for_codes'](
        rows, True, api, visible_codes=['2330'], stream_only=True,
    )
    assert calls == [(['2330'], False)]
    assert (metrics, count) == (1, 1)
    assert result.loc[0, '收盤價'] == 101
    for col in ('_ma5', '_strategy_close', '戰略備註', '_points'):
        assert result[col].tolist() == rows[col].tolist()
    pd.testing.assert_frame_equal(result.loc[1:, rows.columns].reset_index(drop=True),
                                  rows.loc[1:].reset_index(drop=True), check_dtype=False)
    quotes['2330'].updated_at -= timedelta(minutes=5)
    result, metrics, count = ns['refresh_daytrade_metrics_for_codes'](
        rows, True, api, visible_codes=['2330'], stream_only=True,
    )
    assert (metrics, count) == (0, 0)
    assert result['收盤價'].tolist() == [100] * 4

    for hour, minute in ((8, 55), (13, 45)):
        now = now.replace(hour=hour, minute=minute)
        calls.clear()
        result, metrics, count = ns['refresh_daytrade_metrics_for_codes'](
            rows, True, api, visible_codes=['2330'], stream_only=True,
        )
        assert subscriptions[-1] == ['2330']
        assert not calls and (metrics, count) == (0, 0)
        pd.testing.assert_frame_equal(result, rows)


def test_stream_cumulative_volume_is_not_counted_twice():
    ns = load_app_symbols('merge_stream_quote_into_intraday', '_stream_number', '_stream_datetime')
    now = datetime.now(pytz.timezone('Asia/Taipei')).replace(tzinfo=None)
    frame = pd.DataFrame([{'Open': 100., 'High': 100., 'Low': 100., 'Close': 100., 'Volume': 10.}],
                         index=[pd.Timestamp(now).floor('min')])
    quote = SimpleNamespace(close=101, total_volume=12, updated_at=now)
    first = ns['merge_stream_quote_into_intraday'](frame, quote, '1m')
    second = ns['merge_stream_quote_into_intraday'](first, quote, '1m')
    assert first['Volume'].sum() == second['Volume'].sum() == 12
    quote.total_volume = 15
    third = ns['merge_stream_quote_into_intraday'](second, quote, '1m')
    assert third['Volume'].sum() == 15


def test_intraday_history_seed_is_background_and_reused():
    ns = load_app_symbols('get_strategy_intraday_history')
    state = {'lock': threading.RLock()}
    ns['_stream_state'] = lambda api: state
    ns['API_REQUEST_GAP_SECONDS'] = 0
    ns['_stream_quote_for_contract'] = lambda *args: None
    ns['merge_stream_quote_into_intraday'] = lambda data, *args: data
    ns['_remember_stream_error'] = lambda *args: None
    ns['ANALYSIS_MAX_WORKERS'] = 2
    calls = []
    class Raw(dict):
        __getattr__ = dict.__getitem__
    class API:
        def kbars(self, **kwargs):
            calls.append(kwargs['contract'].code)
            time.sleep(0.2)
            return Raw(ts=[pd.Timestamp('2026-12-17 09:01').value], Open=[100], High=[101], Low=[99], Close=[100], Volume=[1])
    api = API()
    contract = SimpleNamespace(code='2330')
    get_history = ns['get_strategy_intraday_history']
    started = time.monotonic()
    assert get_history(api, contract).empty
    assert time.monotonic() - started < 0.15
    next(iter(state['strategy_histories'].values()))['future'].result(timeout=3)
    assert not get_history(api, contract).empty
    assert not get_history(api, contract).empty
    assert calls == ['2330']
    state['strategy_history_pool'].shutdown()


def test_futures_auto_reads_stream_only_and_waits_for_history():
    ns = load_app_symbols('update_futures_live_rows', 'shioaji_contract_limits', '_safe_number', '_stream_datetime',
                          'snapshot_change_rate', 'fresh_strategy_stream_quote', 'set_futures_row_values', 'parse_trade_plan_numbers')
    rows = pd.DataFrame([{'期貨代碼':'CDF', '契約月份':'202610', '契約鍵':'CDF:202610',
                          '收盤價':100, '開盤價':99, '當日高':101, '當日低':98,
                          '當日成交口數':10, '原始保證金率':13., '維持保證金率':10., '乘數':2000.,
                          '商品類型':'股票'}])
    ns['filter_active_futures_rows'] = lambda r: (r.copy(), [])
    ns['resolve_shioaji_futures_contract'] = lambda *args: SimpleNamespace(code='CDFJ6')
    ns['sync_strategy_stream_scope'] = lambda *args: None
    calls = []
    quote = SimpleNamespace(code='CDFJ6', source='stream', close=102.5, open=100., high=103., low=99.,
                            total_volume=12, change_price=2, avg_price=101.,
                            updated_at=datetime.now(pytz.timezone('Asia/Taipei')).replace(tzinfo=None))
    ns['get_stream_quotes'] = lambda api, contracts, snapshot_fallback: (
        calls.append(snapshot_fallback) or [quote])
    ns['get_strategy_intraday_history'] = lambda api, contract, asset, wait: (
        calls.append(('history_wait', wait)) or pd.DataFrame())
    ns['get_futures_tick_size'] = lambda *args: 0.5
    ns['round_futures_price'] = lambda price, *args: price
    ns['calculate_futures_strategy_levels'] = lambda row, *args: {'方向':'偏多', 'VWAP':100.}
    updated, count = ns['update_futures_live_rows'](rows, object(), '當沖', '自動', stream_only=True)
    assert calls == [False, ('history_wait', False)]
    assert count == 1 and updated.iloc[0]['收盤價'] == 102.5
    assert updated.iloc[0]['開盤價'] == 100
    assert updated.iloc[0]['VWAP'] == 101
    assert updated.iloc[0]['_intraday_history_pending'] == True


def test_manual_intraday_button_updates_table_without_full_page_rerun(tmp_path):
    from unittest.mock import patch
    import requests
    from streamlit.testing.v1 import AppTest
    from streamlit.runtime.scriptrunner_utils.script_run_context import ScriptRunContext
    native_intervals = []
    original_enqueue = ScriptRunContext.enqueue
    def record_timer(ctx, message):
        if message.HasField('auto_rerun'):
            native_intervals.append(message.auto_rerun.interval)
        return original_enqueue(ctx, message)
    source = APP_PATH.read_text(encoding='utf-8')
    source = source.replace('STOCK_STRATEGY_CACHE_FILE = "stock_strategy_cache.json"',
                            'STOCK_STRATEGY_CACHE_FILE = ' + repr(str(tmp_path / 'auto-stock-cache.json')))
    # Inject only market inputs; exercise the real fragment, button and editor.
    setup = """
st.session_state.stock_data = pd.DataFrame([{
    '代號':'2330','名稱':'台積電','收盤價':100.,'漲跌幅':0.,'戰略備註':'固定',
    '_points':[],'_ma5':98.,'_strategy_close':100.,'_source':'upload',
    '_source_rank':1,'_order':0,'期貨':'有','狀態':''}])
st.session_state.all_candidates = []
st.session_state.sj_logged_in = True
st.session_state.sj_api = SimpleNamespace(Contracts=SimpleNamespace(Stocks={'2330':SimpleNamespace(code='2330')}))
st.session_state.setdefault('stock_strategy_settings_open', True)
get_strategy_intraday_history = lambda *args, **kwargs: pd.DataFrame()
st.session_state.setdefault('stock_independent_raw_results', [{**st.session_state.stock_data.iloc[0].to_dict(), '_strategy_data_as_of':latest_completed_stock_trading_date().strftime('%Y/%m/%d')}])
intraday_auto_window_open = lambda *a, **kw: True
st.session_state['stock_independent_auto_completed'] = 0

def refresh_daytrade_metrics_for_codes(rows, *args, **kwargs):
    if kwargs.get('stream_room') == 'stock_independent' and st.session_state.get('_test_fail_once', True):
        st.session_state['_test_fail_once'] = False
        raise ConnectionError('temporary independent update failure')
    return rows.assign(**{'收盤價':101.}), 1, 1
"""
    anchor = 'tab1, tab_fibo, tab2, tab_db, tab_company, tab3 = st.tabs(['
    setup = 'CONFIG_FILE = ' + repr(str(tmp_path / 'auto-config.json')) + '\n' + setup
    source = source.replace(anchor, setup + '\nrender_postclose_maintenance = lambda: None\n' + anchor)
    with patch.object(ScriptRunContext, 'enqueue', record_timer), \
         patch('requests.get', side_effect=requests.ConnectionError('offline UI check')), \
         patch('requests.post', side_effect=requests.ConnectionError('offline UI check')), \
         patch('yfinance.download', return_value=pd.DataFrame()), \
         patch('yfinance.Ticker', return_value=SimpleNamespace(history=lambda *a, **kw: pd.DataFrame(), fast_info={}, info={})):
        app = AppTest.from_string(source, default_timeout=120).run()
        assert not app.exception
        assert app.toggle(key='stock_auto_enabled').value is False
        assert app.session_state['stock_auto_timer_seconds'] is None
        assert app.session_state['stock_independent_auto_timer_seconds'] is None
        assert 1 not in native_intervals
        assert app.time_input(key='stock_auto_start').value == dt_time(9)
        assert app.time_input(key='stock_auto_end').value == dt_time(13, 30)
        app.button(key='refresh_daytrade_filter_metrics').click().run()
        assert not app.exception
        tables = [d.value for d in app.dataframe if '代號' in d.value.columns and '收盤價' in d.value.columns]
        assert float(tables[0]['收盤價'].iloc[0]) == 101
        app.toggle(key='stock_auto_enabled').set_value(True).run()
        assert not app.exception
        assert app.session_state['stock_auto_config']['enabled'] is True
        assert app.session_state['stock_auto_timer_seconds'] == 5
        app.toggle(key='stock_strategy_settings_open').set_value(False).run()
        assert not app.exception
        assert app.toggle(key='stock_strategy_settings_open').value is False
        app.run()
        app.toggle(key='stock_strategy_settings_open').set_value(True).run()
        assert not app.exception
        assert app.toggle(key='stock_auto_enabled').value is True
        app.toggle(key='stock_auto_enabled').set_value(False).run()
        assert not app.exception
        assert app.session_state['stock_auto_config']['enabled'] is False
        app.number_input(key='stock_auto_seconds').set_value(12).run()
        assert not app.exception
        saved = json.loads((tmp_path / 'auto-config.json').read_text(encoding='utf-8'))
        assert saved['stock_auto_seconds'] == 12
        restarted = AppTest.from_string(source, default_timeout=120).run()
        assert not restarted.exception
        assert restarted.number_input(key='stock_auto_seconds').value == 12
        assert restarted.toggle(key='stock_auto_enabled').value is False
        assert app.toggle(key='stock_independent_auto_enabled').value is False
        app.toggle(key='stock_independent_auto_enabled').set_value(True).run()
        assert not app.exception
        assert '下一輪重試' in app.session_state['stock_independent_auto_status']
        assert app.session_state['stock_independent_auto_timer_seconds'] == 5
        assert app.session_state['stock_independent_raw_results'][0]['收盤價'] == 100
        app.run()
        assert not app.exception
        assert app.session_state['stock_independent_raw_results'][0]['收盤價'] == 101
        assert app.session_state['stock_independent_raw_results'][0]['戰略備註'] == '固定'
        native_intervals.clear()
        app.number_input(key='stock_independent_auto_seconds').set_value(7).run()
        assert 7 in native_intervals and 1 not in native_intervals
        assert app.session_state['stock_independent_auto_timer_seconds'] == 7
        saved = json.loads((tmp_path / 'auto-config.json').read_text(encoding='utf-8'))
        assert saved['stock_independent_auto_seconds'] == 7 and saved['stock_auto_seconds'] == 12


def test_auto_scope_cancels_removed_jobs_without_unsubscribing_existing_consumers():
    from concurrent.futures import Future
    ns = load_app_symbols('sync_strategy_stream_scope')
    pending = Future()
    state = {'lock': threading.RLock(),
             'subscriptions': {'manual': {'status':'active'}, 'old': {'status':'active'}},
             'strategy_owned_subscriptions': {'stock': {'old': {'contract':SimpleNamespace(code='old')}}},
             'strategy_histories': {('old','stock',date.today(),'formed'): {'future':pending}}}
    ns['_stream_state'] = lambda api: state
    removed = []
    ns['_unsubscribe_market_stream'] = lambda api, state, code, metadata: removed.append(code)
    def subscribe(api, contract):
        state['subscriptions'].setdefault(contract.code, {'status':'active', 'contract':contract})
        return True
    ns['ensure_market_stream_subscription'] = subscribe
    ns['sync_strategy_stream_scope'](object(), [SimpleNamespace(code='manual'),SimpleNamespace(code='new')], 'stock')
    assert removed == ['old']
    assert pending.cancelled() and not state['strategy_histories']
    assert set(state['strategy_owned_subscriptions']['stock']) == {'new'}
    assert 'manual' in state['subscriptions']


def test_futures_trading_dates_are_batched_and_preserve_holiday_night_grouping():
    ns = load_app_symbols('calculate_futures_strategy_levels', '_safe_number',
                          'get_futures_trading_date', 'is_market_closed_func', 'get_holidays')
    ns['get_futures_tick_size'] = lambda *a: 0.5
    ns['round_futures_price'] = lambda price, *a: price
    ns['fmt_price'] = str
    ns['clamp_futures_intraday_levels'] = lambda a, b, c, *args: (a, b, c)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 9, 30, 1)
            return tz.localize(value) if tz else value
    ns['datetime'] = Clock
    index = pd.DatetimeIndex(['2026-09-24 13:00','2026-09-24 13:30',
                             '2026-09-24 15:00','2026-09-24 15:30','2026-09-24 16:00',
                             '2026-09-29 09:00','2026-09-29 09:30',
                             '2026-09-29 15:00','2026-09-29 15:30','2026-09-29 16:00'])
    bars = pd.DataFrame({'Open':100.,'High':range(103,113),'Low':range(96,106),
                         'Close':101.,'Volume':10.}, index=index)
    row = {'期貨代碼':'CDF','收盤價':101.,'開盤價':100.,'當日高':112.,'當日低':96.}
    date_fn = ns['get_futures_trading_date']
    oracle = [date_fn(ts.to_pydatetime()).date() for ts in index]
    assert oracle[2] == date(2026, 9, 29)  # 9/25 and 9/28 closures plus weekend.
    calls = []
    ns['get_futures_trading_date'] = lambda ts: calls.append(ts) or date_fn(ts)
    calculate = ns['calculate_futures_strategy_levels']
    intraday = calculate(row, '當沖', '偏多', bars)
    assert intraday['支撐壓力'] == '支 103.0｜壓 112.0'
    assert len(calls) == 4  # Distinct adjusted dates, not ten minute bars.
    daily = bars.assign(trade_date=oracle).groupby('trade_date').agg(
        {'Open':'first','High':'max','Low':'min','Close':'last','Volume':'sum'})
    daily.index = pd.to_datetime(daily.index) + pd.Timedelta(hours=12)
    assert calculate(row, '波段', '偏多', bars) == calculate(row, '波段', '偏多', daily)
    aware = bars.copy()
    aware.index = aware.index.tz_localize('Asia/Taipei').tz_convert('UTC')
    assert calculate(row, '當沖', '偏多', aware) == intraday


def test_futures_cache_types_and_night_auto_restore():
    ns = load_app_symbols('set_futures_row_values', 'futures_auto_night_scope',
                          'filter_futures_strategy_display_rows', 'parse_strategy_data_time')
    rows = pd.DataFrame({'契約鍵':['day','night'], '交易時段':['日盤','日盤+夜盤'],
                         '收盤價':[100,200], '當日成交口數':[200,100], '月份順位':[0,0]})
    original = rows.copy()
    ns['set_futures_row_values'](rows, 0, {'收盤價':100.5, 'VWAP':101.2, 'ATR':None})
    ns['set_futures_row_values'](rows, 1, {'收盤價':'', 'VWAP':'—', 'ATR':0.5})
    assert rows.loc[0,'收盤價'] == 100.5 and rows.loc[1,'VWAP'] == '—'
    for hour, enabled, expected in [(15,True,['night']), (0,True,['night']),
                                    (5,True,['day','night']), (16,False,['day','night'])]:
        only_night = ns['futures_auto_night_scope'](enabled, datetime(2026,9,30,hour))
        selected = ns['filter_futures_strategy_display_rows'](original, only_night=only_night)
        assert selected['契約鍵'].tolist() == expected
    assert original['收盤價'].tolist() == [100,200]
    stamp = ns['parse_strategy_data_time']('2026-09-30T14:39:37.649478+08:00')
    assert stamp.strftime('%Y/%m/%d %H:%M:%S') == '2026/09/30 14:39:37'


def test_futures_fragment_cached_decimal_and_settings_ui():
    from unittest.mock import patch
    import requests
    from streamlit.testing.v1 import AppTest
    source = APP_PATH.read_text(encoding='utf-8')
    setup = """
_now_tw_fixture = datetime.now(pytz.timezone('Asia/Taipei'))
_prev_day_fixture = _now_tw_fixture.date() - timedelta(days=1)
while is_market_closed_func(_prev_day_fixture):
    _prev_day_fixture -= timedelta(days=1)
_prev_day_str = _prev_day_fixture.strftime('%Y/%m/%d')
_quote_time_str = _now_tw_fixture.strftime('%Y/%m/%d %H:%M:%S')
st.session_state.strategy_room_active_tab = '🧭 期貨戰略室'
fixture_rows = pd.DataFrame([{'契約鍵':'CDF:202610','期貨代碼':'CDF','契約月份':'202610',
    '名稱':'台積電期貨','標的代號':'2330','商品類型':'股票','當日成交口數':1000,
    '未平倉口數':500,'收盤價':100,'開盤價':99,'當日高':101,'當日低':98,
    '漲跌幅':1,'當日漲停價':110,'當日跌停價':90,'所需保證金':26000,
    '維持保證金':20000,'原始保證金率':13,'維持保證金率':10,'乘數':2000,
    '指數期貨':False,'ETF期貨':False,'小型期貨':False,'次月期貨':False,
    '月份順位':0,'交易時段':'日盤+夜盤','資料日期':_prev_day_str}])
fetch_futures_strategy_universe = lambda *a, **kw: (fixture_rows.copy(), {'updated':_prev_day_str,'errors':[]})
load_futures_strategy_state = lambda: {'live_cache':{'CDF:202610':{'收盤價':100.5,'VWAP':'—','報價時間':_quote_time_str,
    '_daytrade_guard_side':'long','_last_intraday_stop':99.5,'_last_intraday_session':'night'}}}
original_futures_levels = calculate_futures_strategy_levels
def verify_futures_live_cache(row, *args, **kwargs):
    st.session_state['_test_futures_cache_seen'] = (
        row.get('_daytrade_guard_side') == 'long' and row.get('_last_intraday_stop') == 99.5)
    return original_futures_levels(row, *args, **kwargs)
calculate_futures_strategy_levels = verify_futures_live_cache
save_futures_strategy_state = lambda *a, **kw: None
render_postclose_maintenance = lambda: None
st.session_state.sj_logged_in = True
st.session_state.sj_api = SimpleNamespace()
st.session_state.setdefault('futures_independent_result', {'strategy_mode':'當沖','rows':[
    {**fixture_rows.iloc[0].to_dict(), '契約鍵':'NONE:202610', '期貨代碼':'NONE', '交易時段':'日盤'},
    fixture_rows.iloc[0].to_dict()]})
futures_auto_night_scope = lambda enabled, now: enabled
st.session_state['futures_independent_auto_completed'] = 0
def update_futures_live_rows(rows, *args, **kwargs):
    return rows.assign(**{'收盤價':101.5}).reset_index(drop=True), len(rows)
"""
    source = source.replace('tab1, tab_fibo, tab2, tab_db, tab_company, tab3 = st.tabs([',
                            setup + '\n' + 'tab1, tab_fibo, tab2, tab_db, tab_company, tab3 = st.tabs([')
    with patch('requests.get', side_effect=requests.ConnectionError('offline')), \
         patch('requests.post', side_effect=requests.ConnectionError('offline')), \
         patch('yfinance.download', return_value=pd.DataFrame()), \
         patch('yfinance.Ticker', return_value=SimpleNamespace(history=lambda *a, **kw: pd.DataFrame(), fast_info={}, info={})):
        app = AppTest.from_string(source, default_timeout=120).run()
        assert not app.exception
        assert app.toggle(key='futures_auto_enabled').value is False
        assert app.session_state['futures_auto_timer_seconds'] is None
        assert app.session_state['futures_independent_auto_timer_seconds'] is None
        assert app.checkbox(key='futures_auto_restricted').value is False
        assert app.session_state['_test_futures_cache_seen'] is True
        assert app.toggle(key='futures_independent_auto_enabled').value is False
        assert app.checkbox(key='futures_independent_auto_restricted').value is False
        app.toggle(key='futures_independent_auto_enabled').set_value(True).run()
        assert not app.exception
        assert app.session_state['futures_independent_auto_timer_seconds'] == 5
        cached = app.session_state['futures_independent_result']['rows']
        assert len(cached) == 2
        assert cached[0]['期貨代碼'] == 'NONE' and cached[0]['收盤價'] == 100
        assert cached[1]['期貨代碼'] == 'CDF' and cached[1]['收盤價'] == 101.5
        app.toggle(key='futures_independent_auto_enabled').set_value(False).run()
        assert not app.exception
        assert app.session_state['futures_independent_auto_timer_seconds'] is None
        independent = [table.value for table in app.dataframe if '期貨代碼' in table.value.columns and len(table.value) == 2]
        assert independent
        app.toggle(key='futures_auto_enabled').set_value(True).run()
        assert not app.exception
        app.toggle(key='futures_auto_enabled').set_value(False).run()
        assert not app.exception


def test_auto_status_marks_switch_and_hides_waiting_when_disabled():
    ns = load_app_symbols('intraday_auto_status_text')
    waiting = '等待新串流或背景分 K 資料；保留上次資料與來源時間。'
    ns['st'] = SimpleNamespace(session_state={'stock_auto_status': waiting})
    ns['intraday_auto_settings'] = lambda room: (True, 5, None, None)
    ns['intraday_auto_interval'] = lambda *args: 5
    text = ns['intraday_auto_status_text']
    assert text('stock', True) == '自動更新：開啟｜' + waiting
    assert text('stock', False) == '自動更新：關閉'


def test_auto_intervals_restore_separately_without_enabling_refresh():
    ns = load_app_symbols('intraday_auto_settings')
    saved = {'stock_auto_seconds':12, 'futures_auto_seconds':30}
    state = {'_stock_display_settings': {'auto_update_settings': {'values': {
        'stock': {'seconds':8, 'restricted':True, 'start':'09:15', 'end':'13:20'},
        'futures': {'seconds':18, 'restricted':True, 'start':'08:45', 'end':'13:45'},
    }}}}
    ns['load_config'] = lambda: saved
    ns['st'] = SimpleNamespace(session_state=state)
    settings = ns['intraday_auto_settings']
    assert settings('stock') == (False,8,dt_time(9,15),dt_time(13,20))
    assert settings('futures') == (False,18,dt_time(8,45),dt_time(13,45))
    state.clear()
    assert settings('stock') == (False,12,dt_time(9),dt_time(13,30))
    assert settings('futures') == (False,30,None,None)
    for invalid, expected in [('bad',5),(0,1),(999,300),(None,5)]:
        saved['stock_auto_seconds'] = invalid
        ns['st'].session_state.clear()
        assert settings('stock')[1] == expected


def test_quote_only_refresh_keeps_reported_rates_with_the_same_prices():
    ns = load_app_symbols('merge_realtime_stock_snapshots', '_safe_number',
                          'snapshot_change_rate', 'price_change_amount')
    source = pd.DataFrame({'代號':['4956','1727','1815'],
                           '收盤價':[47.25,112,116], '漲跌幅':[1.29,2.29,-0.43],
                           '戰略備註':['fixed']*3})
    quotes = {code:SimpleNamespace(close=price,change_rate=rate)
              for code,price,rate in [('4956',47.4,1.61),('1727',112.5,2.75),('1815',116.5,0)]}
    updated, count = ns['merge_realtime_stock_snapshots'](source, quotes, price_only=True)
    assert count == 3
    assert updated['漲跌幅'].tolist() == [1.61,2.75,0]
    assert updated['戰略備註'].tolist() == ['fixed']*3
    missing, _ = ns['merge_realtime_stock_snapshots'](
        source, {'4956':SimpleNamespace(close=47.4)}, price_only=True)
    assert pd.isna(missing.loc[0,'漲跌幅'])


def test_replacements_append_after_source_rows_before_quick_queries():
    ns = load_app_symbols('append_replacement_stock_rows', '_merge_refreshed_stock_rows')
    rows = pd.DataFrame([
        {'代號':'3441', '_source':'upload', '_source_rank':1, '_order':0},
        {'代號':'2413', '_source':'upload', '_source_rank':1, '_order':1},
        {'代號':'7751', '_source':'upload', '_source_rank':1, '_order':4},
        {'代號':'1815', '_source':'search', '_source_rank':2, '_order':0},
    ])
    remaining = rows[rows['代號'] != '3441']
    for replacement in ({'代號':'8111', '_source_rank':2, '_order':0}, {'代號':'8111', '_order':99}):
        result = ns['append_replacement_stock_rows'](remaining, [replacement])
        assert result['代號'].tolist() == ['2413','7751','8111','1815']
        refreshed, count = ns['_merge_refreshed_stock_rows'](result, [(c, {'代號':c,'收盤價':100}) for c in result['代號']])
        assert count == 4 and refreshed['代號'].tolist() == result['代號'].tolist()
        second = ns['append_replacement_stock_rows'](result[result['代號'] != '2413'], [{'代號':'1727','_order':0}])
        assert second['代號'].tolist() == ['7751','8111','1727','1815']
    assert rows['代號'].tolist() == ['3441','2413','7751','1815']
    legacy = ns['append_replacement_stock_rows'](pd.DataFrame([{'代號':'7751'}]), [{'代號':'8111'}])
    assert legacy['_source'].tolist() == ['upload', 'upload']


def test_stream_status_names_actual_fallbacks_and_clears_recovered_warning():
    ns = load_app_symbols('get_market_stream_status', '_stream_quote_for_contract', '_stream_contract_codes', '_stream_number')
    ns['SimpleNamespace'] = SimpleNamespace
    contract = lambda code, name: SimpleNamespace(code=code, name=name)
    state = {'lock':threading.RLock(), 'subscriptions':{
        '2330':{'contract':contract('2330','台積電'), 'status':'active'},
        'TXFJ6':{'contract':contract('TXFJ6','臺股期貨'), 'status':'error'},
        '1815':{'contract':contract('1815','富喬'), 'status':'pending'}},
        'aliases':{}, 'quotes':{'2330':{'code':'2330','source':'stream','close':100},
        'TXFJ6':{'code':'TXFJ6','source':'snapshot_seed','close':30000}},
        'errors':['historical connection error']}
    ns['_stream_state'] = lambda api: state
    status = ns['get_market_stream_status'](object())
    assert status['fallback_products'] == [
        {'code':'TXFJ6','name':'臺股期貨','status':'暖機報價備援'},
        {'code':'1815','name':'富喬','status':'等待串流／報價'}]
    for code in ('TXFJ6','1815'):
        state['subscriptions'][code]['status'] = 'active'
        state['quotes'][code] = {'code':code,'source':'stream','close':100}
    assert not ns['get_market_stream_status'](object())['fallback_products']
    state['connection_down'] = True
    assert len(ns['get_market_stream_status'](object())['fallback_products']) == 3
    assert not ns['get_market_stream_status'](None)['fallback_products']


@pytest.mark.parametrize('auto_refill', [False, True])
def test_stock_refill_ui_keeps_quick_query_after_replacement(auto_refill):
    from unittest.mock import patch
    import requests
    from streamlit.testing.v1 import AppTest
    source = APP_PATH.read_text(encoding='utf-8')
    setup = """
st.session_state.stock_data = pd.DataFrame([
    {'代號':code, '名稱':name, '收盤價':100, '漲跌幅':0, '狀態':'', '期貨':'無', '戰略備註':'固定', '_ma5':99, '_points':[],
     '_source':src, '_source_rank':1 if src=='upload' else 2, '_order':order}
    for code,name,src,order in [('2413','環科','upload',1),('6226','光鼎','upload',2),
        ('4989','榮科','upload',3),('7751','天二科技','upload',4),('1815','富喬','search',0)]])
st.session_state.ignored_stocks = {'3441'}
st.session_state.limit_rows = 5
st.session_state.all_candidates = [('8111','立碁','upload',0)]
st.session_state._stock_source_kind = 'file'
st.session_state.prefetch_cache = {'8111':{'代號':'8111','名稱':'立碁','收盤價':100,
    '_ma5':99,'_points':[],'狀態':'','期貨':'無','戰略備註':'固定','漲跌幅':0,'_source':'search','_source_rank':2,'_order':0}}
save_data_cache = lambda *args, **kwargs: True
render_postclose_maintenance = lambda: None
render_opening_direction_prompt = lambda: None
"""
    # Set up once: the deletion path reruns after a replacement is inserted.
    setup = "if not st.session_state.get('_refill_fixture'):\n" + ''.join('    '+line+'\n' for line in setup.strip().splitlines()) + "    st.session_state['_refill_fixture'] = True\n"
    if auto_refill:
        setup += """
if 'refill_row' not in st.session_state:
    st.session_state.refill_row = st.session_state.prefetch_cache.pop('8111')
def fixture_auto_timer(room):
    st.session_state[f'{room}_auto_timer_seconds'] = 5 if room == 'stock' else None
    return st.session_state[f'{room}_auto_timer_seconds']
configure_intraday_auto_timer = fixture_auto_timer
check_intraday_auto_timer = lambda room: None
def poll_replacement(key, loader, interval):
    if key[0] == 'stock-table-closes':
        return None
    assert key[0] == 'stock-replacements' and interval == 60
    return loader() if st.session_state.get('refill_ready') else None
get_public_maintenance_jobs = lambda: SimpleNamespace(poll=poll_replacement)
def fixture_replacement(*args, include_live_quote, background):
    assert background and not include_live_quote
    return st.session_state.refill_row
fetch_stock_data_raw = fixture_replacement
API_REQUEST_GAP_SECONDS = 0
"""
    anchor = 'tab1, tab_fibo, tab2, tab_db, tab_company, tab3 = st.tabs(['
    source = source.replace(anchor, setup + '\n' + anchor)
    with patch('requests.get', side_effect=requests.ConnectionError('offline')), \
         patch('requests.post', side_effect=requests.ConnectionError('offline')), \
         patch('yfinance.download', return_value=pd.DataFrame()), \
         patch('yfinance.Ticker', return_value=SimpleNamespace(history=lambda *a, **kw: pd.DataFrame(), fast_info={}, info={})):
        app = AppTest.from_string(source, default_timeout=120).run()
        assert not app.exception
        if auto_refill:
            assert app.session_state['stock_data']['代號'].tolist() == ['2413','6226','4989','7751','1815']
            assert any('正在背景遞補股票' in caption.value for caption in app.caption)
            app.session_state['refill_ready'] = True
            app.run()
            assert not app.exception
        assert app.session_state['stock_data']['代號'].tolist() == ['2413','6226','4989','7751','8111','1815']


def test_calendar_same_day_revenues_keep_both_legacy_company_codes():
    symbols=load_app_symbols('empty_company_event_snapshot','normalize_company_event_snapshot',
                             'company_calendar_key','selected_company_calendar_snapshot','taiwan_revenue_calendar_text',
                             'parse_calendar_event_date')
    events=[{'date':'2026-10-08T16:00:00+08:00','title':'月營收','source':'MOPS','market':'台股',
             'revenue':{'code':code,'company':name,'revenue_month':'11509','mom':'+1%','yoy':'+2%'}}
            for code,name in [('2330','台積電'),('1815','富喬')]]
    snapshot=symbols['normalize_company_event_snapshot']({'events':events,'calendar_companies':['2330','1815']})
    assert len(snapshot['events'])==2
    selected=symbols['selected_company_calendar_snapshot'](snapshot)['taiwan_revenue']['events']
    assert len(selected)==2
    event_date=symbols['parse_calendar_event_date']
    by_day={}
    for e in selected: by_day.setdefault(event_date(e['date']),[]).append(e)
    tree=ast.parse(APP_PATH.read_text(encoding='utf-8'))
    node=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=='calendar_day_content')
    symbols.update(current_holidays={},network_event_dict=by_day,override_dict={},real_settlements={})
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),APP_PATH,'exec'),symbols)
    content=symbols['calendar_day_content'](date(2026,10,8))
    assert content.count('台積電 9月')==1 and content.count('富喬 9月')==1
    legacy_events=[{**e,'title':e['revenue']['company']+'月營收'} for e in events]
    migrated=symbols['normalize_company_event_snapshot']({'taiwan_revenue':{'events':legacy_events+[dict(legacy_events[0])]},'calendar_companies':['台積電月營收','富喬月營收']})
    assert migrated['calendar_companies']==['2330','1815'] and len(migrated['taiwan_revenue']['events'])==2
    snapshot['calendar_companies']=['2330']
    assert len(symbols['selected_company_calendar_snapshot'](snapshot)['taiwan_revenue']['events'])==1


def test_full_calendar_shows_same_day_company_revenues_on_desktop_and_mobile(tmp_path):
    from unittest.mock import patch
    import requests
    from streamlit.testing.v1 import AppTest
    events=[{'date':'2026-10-08T16:00:00+08:00','title':name+'月營收','source':'MOPS','market':'台股',
             'revenue':{'code':code,'company':name,'revenue_month':'11509','mom':'+1%','yoy':'+2%'}}
            for code,name in [('2330','台積電'),('1815','富喬')]]
    source=APP_PATH.read_text(encoding='utf-8')
    events.append({'ticker':'2330','date':'2026-10-08','title':'台積電｜台積公司2026年9月營收報告','category':'disclosures','market':'台股'})
    setup=f"CONFIG_FILE={str(tmp_path/'calendar-config.json')!r}\n"+f"st.session_state.company_event_snapshot={dict(events=events,calendar_companies=['2330','1815'],tickers='2330,1815')!r}\n"+"""
st.session_state['main_workspace_active_tab']='📅 股市行事曆'
st.session_state.company_calendar_selection=['台積電月營收','富喬月營收']
st.session_state.cal_year=2026
st.session_state.cal_month=10
st.session_state.calendar_preferences={'groups':['台股公司營收與財報'],'macro_events':[],'tickers':'2330,1815'}
render_company_tracking_status=lambda *args:None
render_postclose_maintenance=lambda:None
get_app_secret=lambda key,default=None:default
"""
    anchor='tab1, tab_fibo, tab2, tab_db, tab_company, tab3 = st.tabs(['
    source=source.replace(anchor,setup+anchor)
    with patch('requests.get',side_effect=requests.ConnectionError('offline UI check')), \
         patch('requests.post',side_effect=requests.ConnectionError('offline UI check')), \
         patch('yfinance.download',return_value=pd.DataFrame()), \
         patch('yfinance.Ticker',return_value=SimpleNamespace(history=lambda *a,**kw:pd.DataFrame(),fast_info={},info={})):
        app=AppTest.from_string(source,default_timeout=120).run()
        assert not app.exception
        assert app.session_state['company_calendar_selection']==['2330','1815']
        calendar_html=next(e.value for e in app.markdown if "<div class='calendar-desktop-grid'>" in e.value)
        for mode in ('calendar-desktop-grid','calendar-mobile-list'):
            section=BeautifulSoup(calendar_html,'html.parser').find('div',class_=mode)
            assert section.get_text().count('台積電 9月')==1
            assert section.get_text().count('富喬 9月')==1
            assert '台積公司2026年9月營收報告' not in section.get_text()


def test_fibonacci_without_usable_login_never_fetches_or_draws_old_quotes():
    ns = load_app_symbols('plot_fibonacci_chart')
    messages = []
    for state in ({}, {'sj_logged_in':False, 'sj_api':object()}, {'sj_logged_in':True, 'sj_api':None}):
        ns['st'] = SimpleNamespace(session_state=state, info=messages.append)
        for symbol in ('2330', '^TWII', 'TWF=F'):
            assert ns['plot_fibonacci_chart'](symbol, '1d') is None
    assert len(messages) == 9 and all('尚未登入永豐 API' in m for m in messages)


def test_calendar_hides_company_disclosures_but_preserves_stored_history():
    ns = load_app_symbols('company_calendar_key', 'selected_company_calendar_snapshot')
    reports = [{'ticker':'2330', 'title':'台積電｜台積公司2026年9月營收報告'},
               {'ticker':'1815', 'title':'富喬｜115年9月營收報告'}]
    retained = [{'ticker':'2330', 'title':'台積電｜2026年8月營收報告'},
                {'ticker':'2408', 'title':'南亞科｜2026年9月營收報告'},
                {'ticker':'2330', 'title':'更正2026年9月營收報告'},
                {'ticker':'2330', 'title':'代子公司公告2026年9月營收報告'},
                {'ticker':'2330', 'title':'台積電董事會決議'}]
    snapshot = {'calendar_companies':['2330','1815','2408'],
                'taiwan_revenue':{'events':[{'ticker':code,'revenue':{'revenue_month':'11509'}} for code in ('2330','1815')]},
                'disclosures':{'events':reports+retained}}
    filtered = ns['selected_company_calendar_snapshot'](snapshot)
    assert filtered['disclosures']['events'] == []
    assert len(snapshot['disclosures']['events']) == 7
    snapshot['taiwan_revenue']['events'] = []
    assert ns['selected_company_calendar_snapshot'](snapshot)['disclosures']['events'] == []


@pytest.mark.parametrize('direction, closes, price, expected', [
    ('多頭', [101., 102.], 106., True),
    ('多頭', [99., 102.], 106., False),
    ('空頭', [99., 98.], 94., True),
    ('空頭', [101., 98.], 94., False),
])
def test_stock_daytrade_rejects_first_vwap_cross_without_two_completed_bars(direction, closes, price, expected):
    ns = load_app_symbols('calculate_daytrade_metrics', 'calculate_daytrade_filter_result',
                          '_is_opening_micro_window', '_safe_number', '_as_float', '_stream_datetime',
                          'fmt_price', '_to_number', '_format_compact_number')
    now = pd.Timestamp('2026-11-12 09:18:05', tz='Asia/Taipei')
    bars = pd.DataFrame({'Close': [100., *closes, price], 'High': [105., 104., 104., price],
                         'Low': [95., 96., 96., price], 'Volume': [10., 10., 10., 10.]},
                        index=pd.to_datetime(['2026-11-12 09:00', '2026-11-12 09:16',
                                              '2026-11-12 09:17', '2026-11-12 09:18']))
    quote = SimpleNamespace(close=price, avg_price=100., updated_at=now, source='stream')
    ns.update(vwap_guard=lambda *args: {'ready': True}, get_tick_size=lambda price: .5,
              move_tick=lambda price, steps: price + .5 * steps)
    result = ns['calculate_daytrade_metrics'](bars, quote, now_tw=now)
    outcome = ns['calculate_daytrade_filter_result'](result, direction)
    assert outcome['eligible'] is expected
    if not expected:
        assert '兩根完成的 1 分 K' in outcome['rule']


def test_stock_local_volume_uses_same_five_completed_minutes():
    ns = load_app_symbols('calculate_daytrade_metrics', 'calculate_daytrade_filter_result',
                          '_is_opening_micro_window', '_safe_number', '_as_float', '_stream_datetime')
    ns.update(vwap_guard=lambda *args: {'ready': True}, get_tick_size=lambda price: .1,
              move_tick=lambda price, steps: price + .1 * steps, fmt_price=str)
    frames = []
    for day, volume, opening in [('2026-12-01', 10, 500), ('2026-12-02', 30, 500), ('2026-12-03', 30, 10)]:
        index = pd.DatetimeIndex([day + ' 09:00', *pd.date_range(day + ' 10:25', periods=6, freq='min')])
        frames.append(pd.DataFrame({'High': [100]+[103]*6, 'Low': 98, 'Close': 102,
                                    'Volume': [opening]+[volume]*5+[10000]}, index=index))
    bars = pd.concat(frames)
    now = pd.Timestamp('2026-12-03 10:30:05', tz='Asia/Taipei')
    snap = SimpleNamespace(close=102, avg_price=100, updated_at=now, total_volume=160)
    def metrics(data):
        return ns['calculate_daytrade_metrics'](data, snap, now_tw=now)
    row = metrics(bars)
    assert row['_daytrade_recent_volume_ratio'] == 1.5 and row['_daytrade_volume_ratio'] < 1
    evaluate = ns['calculate_daytrade_filter_result']
    assert not evaluate(row, '多頭')['eligible']
    eligible_row = {**row, '_daytrade_volume_ratio': 0.5}
    assert '近5分放量' in evaluate(eligible_row, '多頭')['rule']
    assert not evaluate({**eligible_row, '_daytrade_recent_volume_ratio': 1.49}, '多頭')['eligible']
    assert not evaluate({**eligible_row, '_daytrade_confirmation': ''}, '多頭')['eligible']
    assert metrics(bars.drop(pd.Timestamp('2026-12-02 10:27')))['_daytrade_recent_volume_ratio'] is None


def test_preopen_profile_sample_gate_and_exact_volume_reference():
    from stock_preopen import preopen_profile

    candles = pd.DataFrame({'High': [101.2, 101.3, 101, 102, 101.2] + [101] * 5,
                            'Low': [100] * 10, 'Close': [100] * 10,
                            'Volume': [10, 200, 100, 100, 150] + [100] * 5},
                           index=pd.date_range('2026-12-01', periods=10))
    assert set(preopen_profile(candles.head(4), 2)) == {'bars'}
    profile = preopen_profile(candles.head(5), 2)
    assert profile['近5日平均振幅'] == 1.34
    assert profile['近期振幅／ATR14'] == .6
    assert profile['低振幅日占比(%)'] == 60
    assert profile['成交量比'] == 1.5
    assert '近10日振幅中位數' not in profile
    assert preopen_profile(candles, 2)['近10日振幅中位數'] == 1
    candles.iloc[-1, candles.columns.get_loc('Low')] = 0
    assert '近10日振幅中位數' not in preopen_profile(candles, 2)


@pytest.mark.parametrize('profile, expected', [
    ({'近5日振幅中位數(%)': 1.2, '成交量比': 1.5}, ['振幅不足', '高量低振幅']),
    ({'近期振幅／ATR14': .60, '成交量比': None, '週轉率(%)': 5}, ['振幅不足', '高量低振幅']),
    ({'近期振幅／ATR14': .60, '成交量比': None, '週轉率(%)': None}, ['振幅不足']),
    ({'近期振幅／ATR14': .60, '成交量比': 1.499, '週轉率(%)': 4.999}, ['振幅不足']),
    ({'近5日振幅中位數(%)': 1.2001, '近期振幅／ATR14': .6001, '週轉率(%)': 5}, []),
    ({'近5日振幅中位數(%)': 6}, ['波動過大']),
    ({'近期振幅／ATR14': 1.35}, ['波動過大']),
])
def test_preopen_risk_threshold_boundaries(profile, expected):
    from stock_preopen import preopen_risk_labels

    assert preopen_risk_labels(profile) == expected

def test_ignored_stock_labels_use_saved_names_and_never_repeat_code():
    ns = load_app_symbols('ignored_stock_labels')
    labels = ns['ignored_stock_labels'](
        ['6614','7765','2330','9999'],
        {'6614':'6614','2330':'台積電','9999':'9999'},
        [('6614','資拓宏宇','upload',0),('7765','7765','upload',1)],
        pd.DataFrame([{'代號':'7765','名稱':'中華資安'}]),
    )
    assert labels == {'6614':'資拓宏宇 6614','7765':'中華資安 7765',
                      '2330':'台積電 2330','9999':'9999'}
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string("""
import streamlit as st
labels = {'6614':'資拓宏宇 6614','2330':'台積電 2330'}
st.write(st.multiselect('忽略名單',list(labels),default=list(labels),format_func=labels.__getitem__,key='ignored'))
""").run()
    assert app.multiselect[0].options == ['資拓宏宇 6614','台積電 2330']
    assert app.multiselect[0].value == ['6614','2330']
    app.multiselect[0].set_value(['2330']).run()
    assert app.multiselect[0].value == ['2330']
    assert not app.exception
