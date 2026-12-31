"""Regression tests for Streamlit stability, memory bounds, lazy loading, and Pandas 3.0 fixes."""

import ast
import sys
import threading
import time
from concurrent.futures import Future
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from market_automation import IntradayBackground
from model_tracking import ModelTracker
from test_core_calculations import APP_PATH, load_app_symbols


def test_lazy_module_defers_import_until_first_attribute_access():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls_node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_LazyModule")
    ns = {"threading": threading, "importlib": __import__("importlib")}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls_node], type_ignores=[])), str(APP_PATH), "exec"), ns)

    loaded = []
    fake_mod = SimpleNamespace(value=42, ping=lambda: "pong")
    with patch("importlib.import_module", side_effect=lambda name: loaded.append(name) or fake_mod):
        proxy = ns["_LazyModule"]("dummy_heavy_mod", on_load=lambda m: loaded.append(("hook", m.value)))
        assert loaded == []
        assert proxy.value == 42
        assert proxy.ping() == "pong"
        assert loaded == ["dummy_heavy_mod", ("hook", 42)]


def test_top_level_heavy_imports_are_lazy_proxies():
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    eager_imports = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                eager_imports.add(alias.name.split(".")[0])
    assert not eager_imports.intersection({"yfinance", "twstock", "pdfplumber", "fitz"})
    assert "yf = _LazyModule('yfinance', on_load=_configure_yfinance_runtime_cache)" in source
    assert "twstock = _LazyModule('twstock')" in source
    assert "pdfplumber = _LazyModule('pdfplumber')" in source
    assert "fitz = _LazyModule('fitz')" in source


def test_load_local_stock_names_uses_cache_resource_and_csv_reader(tmp_path):
    source = APP_PATH.read_text(encoding="utf-8")
    assert "@st.cache_resource(max_entries=1, show_spinner=False)\ndef load_local_stock_names():" in source
    assert "csv.reader" in source

    csv_path = tmp_path / "stock_names.csv"
    csv_path.write_text("\ufeff2330,台積電\n23301,台積電認購\n1101,台泥\n", encoding="utf-8")
    import csv, os
    tree = ast.parse(source)
    fn_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "load_local_stock_names")
    ns = {
        "st": SimpleNamespace(cache_resource=lambda **kw: (lambda fn: fn)),
        "os": os,
        "csv": csv,
        "re": __import__("re"),
        "__file__": str(tmp_path / "app.py"),
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn_node], type_ignores=[])), str(APP_PATH), "exec"), ns)
    code_map, name_map = ns["load_local_stock_names"]()
    assert code_map == {"2330": "台積電", "23301": "台積電認購", "1101": "台泥"}
    assert name_map["台積電"] == "2330"


def test_build_stock_search_options_matches_warrant_filter():
    ns = load_app_symbols(
        "_build_stock_search_options_tuple",
        "build_stock_search_options",
        "is_warrant",
    )
    ns["load_local_stock_names"] = lambda: (
        {"2330": "台積電", "050001": "權證甲", "1101": "台泥"},
        {},
    )
    ns["st"] = SimpleNamespace(session_state={"allow_warrant_search": False})
    assert ns["build_stock_search_options"]() == ["1101 台泥", "2330 台積電"]
    assert ns["build_stock_search_options"](allow_warrants=True) == ["050001 權證甲", "1101 台泥", "2330 台積電"]


def test_pandas_3_monthly_resample_uses_me():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "df.resample('M')" not in source
    assert "df.resample('ME').agg(agg_dict).dropna()" in source
    frame = pd.DataFrame(
        {"Open": [10.0, 11.0], "High": [12.0, 13.0], "Low": [9.0, 10.0], "Close": [11.0, 12.0], "Volume": [100, 200]},
        index=pd.to_datetime(["2026-01-15", "2026-02-15"]),
    )
    out = frame.resample("ME").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna()
    assert len(out) == 2


def test_sec_caches_prune_unused_concepts_and_fields():
    ns = load_app_symbols("fetch_sec_submissions", "fetch_sec_facts")
    ns["get_app_secret"] = lambda *a, **kw: "ua"
    raw_sub = {
        "name": "HugeCorp",
        "addresses": {"huge": [1, 2, 3]},
        "filings": {
            "files": [{"name": "archive.json"}],
            "recent": {
                "form": ["10-Q"],
                "items": [""],
                "filingDate": ["2026-10-01"],
                "accessionNumber": ["0001-26-000001"],
                "primaryDocument": ["doc.htm"],
                "size": [99999],
            },
        },
    }
    raw_facts = {
        "entityName": "HugeCorp",
        "facts": {
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {}}},
            "us-gaap": {
                "Revenues": {"units": {"USD": [{"val": 123}]}},
                "EarningsPerShareDiluted": {"units": {"USD/shares": [{"val": 1.5}]}},
                "AccountsPayableCurrent": {"units": {"USD": [{"val": 999}] * 100}},
            },
        },
    }
    ns["sec_get"] = lambda url, ua: SimpleNamespace(json=lambda: raw_sub if "submissions" in url else raw_facts)
    sub = ns["fetch_sec_submissions"](1)
    assert set(sub["filings"]["recent"]) == {"form", "items", "filingDate", "accessionNumber", "primaryDocument"}
    assert "addresses" not in sub
    facts = ns["fetch_sec_facts"](1, "0001-26-000001")
    assert set(facts["facts"]) == {"us-gaap"}
    assert set(facts["facts"]["us-gaap"]) == {"Revenues", "EarningsPerShareDiluted"}


def test_cache_and_shared_dict_bounds_in_app():
    import re
    source = APP_PATH.read_text(encoding="utf-8")
    assert re.search(r"@st\.cache_data\(ttl=300, max_entries=1, show_spinner=False\)\s+def fetch_ssf_margin_info\(\):", source)
    assert "@st.cache_data(ttl=7200, max_entries=16, show_spinner=False)\ndef fetch_ranking_source(" in source
    assert "for key in retired[:-8]:" in source
    assert "if len(histories) >= 64:" in source
    assert "while len(cache) > 8:" in source
    assert "while len(histories) > 6:" in source


def test_temperature_and_option_pressure_evict_oldest_entries():
    ns = load_app_symbols("get_cached_market_temperature_data", "append_txo_pressure_history")
    shared = {"temperature": {}, "option_pressure": {}}
    lock = threading.RLock()
    ns["get_shared_market_data_cache"] = lambda: (shared, lock)
    ns["st"] = SimpleNamespace(session_state={"sj_logged_in": False})
    sample = pd.DataFrame({"High": [1.0], "Low": [1.0], "Close": [1.0]}, index=pd.to_datetime(["2026-12-23"]))
    ns["fetch_market_temperature_data"] = lambda code, lookback_days=180: (sample, "test")

    for i in range(12):
        ns["get_cached_market_temperature_data"](f"SYM{i}", max_age_seconds=180)
    assert len(shared["temperature"]) == 8

    for i in range(10):
        ns["append_txo_pressure_history"](
            f"exp_{i}",
            {"spot": 23000.0, "support": 22500.0, "resistance": 23500.0,
             "support_center": 22600.0, "resistance_center": 23400.0, "balance": 0.0},
            min_interval_seconds=0,
        )
    assert len(shared["option_pressure"]) == 6


def test_shioaji_stream_callbacks_isolate_unexpected_exceptions():
    ns = load_app_symbols("_install_stream_callbacks", "_remember_stream_error")
    registered = {}
    state = {"lock": threading.RLock(), "callbacks_installed": False, "errors": [], "subscriptions": {}, "strategy_histories": {}}
    ns["_stream_state"] = lambda api: state
    ns["_stream_payload"] = lambda *a: (_ for _ in ()).throw(RuntimeError("malformed tick"))
    ns["mark_shioaji_transport_down"] = lambda s: (_ for _ in ()).throw(ValueError("bad event"))
    api = SimpleNamespace(
        set_on_quote_stk_v1_callback=lambda cb: registered.setdefault("stk", cb),
        set_on_quote_fop_v1_callback=lambda cb: registered.setdefault("fop", cb),
        set_event_callback=lambda cb: registered.setdefault("evt", cb),
    )
    assert ns["_install_stream_callbacks"](api) is True
    registered["stk"](object())
    registered["evt"](0, 1, "info", "event")
    assert any("RuntimeError" in err for err in state["errors"])
    assert any("ValueError" in err for err in state["errors"])


def test_intraday_background_default_grace_and_dataframe_isolation():
    worker = IntradayBackground(lambda: True)
    try:
        assert worker.disconnected_grace == 45
        df = pd.DataFrame([{"代號": "2330", "收盤價": 100.0}])
        worker.configure("stock", "sig", df, 5, lambda rows: (rows, 1), lambda: True, lambda: None)
        df.at[0, "收盤價"] = 999.0
        with worker.lock:
            assert worker.jobs["stock"]["rows"].at[0, "收盤價"] == 100.0
    finally:
        worker.close()


def test_model_tracker_wal_pragmas_and_in_memory_bounds(tmp_path):
    db_path = tmp_path / "tracker.sqlite3"
    tracker = ModelTracker(db_path, start=False)
    try:
        with tracker.db() as db:
            assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
            assert db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 400
        old_clock = time.monotonic() - 4000
        tracker.leases = {
            "股票|OLD": (old_clock, 30),
            "股票|FRESH": (time.monotonic(), 30),
            ("股票|TUP", "t1"): (old_clock, 30),
        }
        tracker.entry_permissions = {f"k{i}": {"i": i} for i in range(300)}
        tracker.source_quotes = {f"s{i}": {"i": i} for i in range(280)}
        tracker.primary_streams = {f"p{i}": {"i": i} for i in range(270)}
        tracker.mark_gaps()
        assert "股票|OLD" not in tracker.leases
        assert ("股票|TUP", "t1") not in tracker.leases
        assert "股票|FRESH" in tracker.leases
        assert len(tracker.entry_permissions) == 256
        assert len(tracker.source_quotes) == 256
        assert len(tracker.primary_streams) == 256
    finally:
        tracker.close()


def test_strategy_histories_lru_and_superseded_opening_cleanup():
    ns = load_app_symbols("get_strategy_intraday_history")
    state = {
        "lock": threading.RLock(),
        "model_stream_epoch": 0,
        "strategy_stream_scopes": {"stock": {"KEEP"}},
        "strategy_histories": {},
    }
    today = pd.Timestamp.now(tz="Asia/Taipei").date()
    for i in range(64):
        code = "KEEP" if i == 0 else f"S{i:03d}"
        done_future = Future()
        done_future.set_result(pd.DataFrame())
        state["strategy_histories"][(code, "stock", today, "formed")] = {
            "future": done_future,
            "data": pd.DataFrame(),
            "mutex": threading.Lock(),
            "epoch": 0,
            "last_used": float(i),
        }

    class DummyPool:
        def submit(self, fn):
            f = Future()
            f.set_result(pd.DataFrame({"Close": [1.0]}, index=pd.to_datetime(["2026-12-23 09:00"])))
            return f

    state["strategy_history_pool"] = DummyPool()
    ns["_stream_state"] = lambda api: state
    ns["_stream_quote_for_contract"] = lambda api, contract: None
    contract = SimpleNamespace(code="NEW1")
    out = ns["get_strategy_intraday_history"](object(), contract, asset="stock", wait=True)
    assert not out.empty
    assert len(state["strategy_histories"]) <= 64
    assert ("KEEP", "stock", today, "formed") in state["strategy_histories"]
    assert ("S001", "stock", today, "formed") not in state["strategy_histories"]
