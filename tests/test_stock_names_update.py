"""Tests for stock_names.csv update script and runtime live-name merging."""

from __future__ import annotations

import ast
import csv
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
APP_PATH = ROOT / "app.py"
SCRIPT_PATH = ROOT / "scripts" / "update_stock_names.py"
CSV_PATH = ROOT / "stock_names.csv"


def _load_update_script():
    spec = importlib.util.spec_from_file_location("update_stock_names", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _load_app_funcs(*names: str, extra: dict | None = None) -> dict:
    source = APP_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    body = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in set(names)
    ]
    ns = {
        "re": re,
        "_STOCK_CODE_PATTERN": re.compile(r"^[0-9A-Za-z]{4,7}$"),
        "st": SimpleNamespace(
            session_state={"allow_warrant_search": False},
            cache_resource=lambda **kw: (lambda fn: fn),
            cache_data=lambda **kw: (lambda fn: fn),
        ),
    }
    if extra:
        ns.update(extra)
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])),
            str(APP_PATH),
            "exec",
        ),
        ns,
    )
    return ns


def test_stock_names_csv_contains_6907():
    with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = {row[0].strip(): row[1].strip() for row in csv.reader(fh) if len(row) >= 2}
    assert rows.get("6907") == "雅特力-KY"


def test_update_script_merge_preserves_warrants_and_adds_new(tmp_path):
    mod = _load_update_script()
    existing = [
        ("2330", "台積電"),
        ("036907", "智原富邦53購01"),
        ("6906", "現觀科"),
        ("9999", "舊名公司"),
    ]
    official = {
        "2330": "台積電",
        "6907": "雅特力-KY",
        "9999": "新名公司",
    }
    merged, added, updated = mod.merge_stock_rows(existing, official)
    assert added == 1
    assert updated == 1
    merged_map = dict(merged)
    assert merged_map["036907"] == "智原富邦53購01"
    assert merged_map["6907"] == "雅特力-KY"
    assert merged_map["9999"] == "新名公司"

    out_path = tmp_path / "stock_names.csv"
    mod.write_rows_atomic(out_path, merged)
    raw = out_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw
    reloaded = mod.load_existing_rows(out_path)
    assert reloaded == merged


def test_update_script_extract_pairs_filters_invalid():
    mod = _load_update_script()
    payload = [
        {"SecuritiesCompanyCode": "6907", "CompanyName": "雅特力-KY"},
        {"SecuritiesCompanyCode": "bad code", "CompanyName": "無效"},
        {"SecuritiesCompanyCode": "1234", "CompanyName": "-"},
        {"SecuritiesCompanyCode": "0050", "CompanyName": "元大台灣50"},
    ]
    pairs = mod.extract_pairs(payload, ("SecuritiesCompanyCode",), ("CompanyName",))
    assert pairs == {"6907": "雅特力-KY", "0050": "元大台灣50"}


def test_app_merge_stock_name_maps_and_extract_pairs():
    ns = _load_app_funcs(
        "_extract_official_stock_name_pairs",
        "_merge_stock_name_maps",
    )
    extracted = ns["_extract_official_stock_name_pairs"](
        [
            {"公司代號": "6907", "公司簡稱": "雅特力-KY"},
            {"公司代號": "99999", "公司簡稱": "雅特力-KY"},
        ],
        ("公司代號",),
        ("公司簡稱",),
    )
    assert extracted == {"6907": "雅特力-KY", "99999": "雅特力-KY"}

    code_map, name_map = ns["_merge_stock_name_maps"](
        {"2330": "台積電", "036907": "權證甲"},
        {"6907": "雅特力-KY", "99999": "雅特力-KY", "2330": "台積電"},
    )
    assert code_map["6907"] == "雅特力-KY"
    assert code_map["036907"] == "權證甲"
    # 4-digit code must win duplicate display name lookup
    assert name_map["雅特力-KY"] == "6907"


def test_build_stock_search_options_prefers_live_merged_loader():
    ns = _load_app_funcs(
        "_build_stock_search_options_tuple",
        "_cached_stock_search_options",
        "build_stock_search_options",
        "is_warrant",
        extra={
            "load_local_stock_names": lambda: ({"2330": "台積電"}, {}),
            "get_latest_stock_names": lambda: (
                {"2330": "台積電", "6907": "雅特力-KY", "050001": "權證甲"},
                {},
            ),
        },
    )
    assert ns["build_stock_search_options"]() == ["2330 台積電", "6907 雅特力-KY"]
    assert ns["build_stock_search_options"](allow_warrants=True) == [
        "050001 權證甲",
        "2330 台積電",
        "6907 雅特力-KY",
    ]


def test_load_local_stock_names_contract_preserved():
    source = APP_PATH.read_text(encoding="utf-8")
    assert "@st.cache_resource(max_entries=1, show_spinner=False)\ndef load_local_stock_names():" in source
