#!/usr/bin/env python3
"""從 TWSE／TPEx 官方 OpenAPI 更新 stock_names.csv（保留既有權證與歷史代號）。"""

from __future__ import annotations

import csv
import json
import os
import re
import ssl
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
STOCK_NAMES_PATH = ROOT_DIR / "stock_names.csv"
TPEX_INTERMEDIATE_CERT = ROOT_DIR / "certs" / "twca_cyber_ssl_2023.pem"

OFFICIAL_SOURCES = (
    (
        "TWSE 上市公司",
        "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
        ("公司代號", "Code", "SecuritiesCompanyCode"),
        ("公司簡稱", "公司名稱", "Name"),
        False,
    ),
    (
        "TWSE 上市基金/ETF",
        "https://openapi.twse.com.tw/v1/opendata/t187ap47_L",
        ("基金代號", "證券代號", "Code"),
        ("基金簡稱", "證券簡稱", "基金名稱", "Name"),
        False,
    ),
    (
        "TWSE 上市全市場",
        "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
        ("Code", "證券代號"),
        ("Name", "證券名稱"),
        False,
    ),
    (
        "TPEx 上櫃公司",
        "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
        ("SecuritiesCompanyCode", "公司代號", "Code"),
        ("CompanyAbbreviation", "公司簡稱", "CompanyName"),
        True,
    ),
    (
        "TPEx 上櫃全市場",
        "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes",
        ("SecuritiesCompanyCode", "Code", "代號"),
        ("CompanyName", "CompanyAbbreviation", "Name", "名稱"),
        True,
    ),
)

CODE_PATTERN = re.compile(r"^[0-9A-Za-z]{4,7}$")
HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "User-Agent": "Mozilla/5.0 (compatible; StockApp/1.0; +https://github.com/TsunaXX/Stock-app)",
}


def build_tpex_ssl_context() -> ssl.SSLContext:
    """保留 CA／主機驗證，僅放寬 TPEx 中繼憑證缺少 SKI 的嚴格檢查。"""
    context = ssl.create_default_context()
    if TPEX_INTERMEDIATE_CERT.exists():
        context.load_verify_locations(cafile=str(TPEX_INTERMEDIATE_CERT))
    strict_flag = getattr(ssl, "VERIFY_X509_STRICT", 0)
    if strict_flag:
        context.verify_flags &= ~strict_flag
    return context


def fetch_json(url: str, *, use_tpex_ssl: bool = False, timeout: int = 20) -> list[dict]:
    req = urllib.request.Request(url, headers=HEADERS)
    context = build_tpex_ssl_context() if use_tpex_ssl else None
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        raw = resp.read()
    text = raw.decode("utf-8-sig", errors="replace")
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError(f"非預期的 JSON 格式：{type(data).__name__}")
    return data


def extract_pairs(
    payload: list[dict],
    code_keys: tuple[str, ...],
    name_keys: tuple[str, ...],
) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        code = ""
        for key in code_keys:
            val = row.get(key)
            if val is not None and str(val).strip():
                code = str(val).strip().upper()
                break
        name = ""
        for key in name_keys:
            val = row.get(key)
            if val is not None and str(val).strip():
                name = str(val).strip()
                break
        if not code or not name or not CODE_PATTERN.match(code):
            continue
        # 排除純標記或無效名稱
        if name in {"-", "N/A", "nan", "None"}:
            continue
        pairs[code] = name
    return pairs


def load_existing_rows(csv_path: Path) -> list[tuple[str, str]]:
    if not csv_path.exists():
        return []
    rows: list[tuple[str, str]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.reader(fh):
            if len(row) < 2:
                continue
            code = row[0].strip().upper()
            name = row[1].strip()
            if code and name:
                rows.append((code, name))
    return rows


def merge_stock_rows(
    existing_rows: list[tuple[str, str]],
    official_map: dict[str, str],
) -> tuple[list[tuple[str, str]], int, int]:
    """合併既有清單與官方最新清單，保留既有順序與權證／歷史代號。"""
    merged_rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    updated_count = 0

    for code, old_name in existing_rows:
        if code in seen:
            continue
        seen.add(code)
        new_name = official_map.get(code)
        if new_name and new_name != old_name:
            merged_rows.append((code, new_name))
            updated_count += 1
        else:
            merged_rows.append((code, old_name))

    added_codes = sorted(code for code in official_map if code not in seen)
    for code in added_codes:
        merged_rows.append((code, official_map[code]))

    return merged_rows, len(added_codes), updated_count


def write_rows_atomic(csv_path: Path, rows: list[tuple[str, str]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".stock_names_", suffix=".csv.tmp", dir=str(csv_path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, lineterminator="\r\n")
            writer.writerows(rows)
        os.replace(tmp_name, csv_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def main() -> int:
    official_map: dict[str, str] = {}
    succeeded_sources = 0
    errors: list[str] = []

    for label, url, code_keys, name_keys, use_tpex_ssl in OFFICIAL_SOURCES:
        try:
            payload = fetch_json(url, use_tpex_ssl=use_tpex_ssl)
            pairs = extract_pairs(payload, code_keys, name_keys)
            if not pairs:
                raise ValueError("回傳空資料")
            # 較前面的來源（t187ap03_L / mopsfin_t187ap03_O 簡稱）優先，不覆蓋已取得的簡稱
            for code, name in pairs.items():
                official_map.setdefault(code, name)
            succeeded_sources += 1
            print(f"[OK] {label}: {len(pairs)} 筆")
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError, OSError) as exc:
            msg = f"{label}: {type(exc).__name__}: {exc}"
            errors.append(msg)
            print(f"[WARN] {msg}", file=sys.stderr)

    if succeeded_sources == 0 or len(official_map) < 1000:
        print(
            f"[ERROR] 官方資料不足（成功來源 {succeeded_sources}，取得 {len(official_map)} 筆），中止寫入以保護既有檔案。",
            file=sys.stderr,
        )
        return 1

    existing_rows = load_existing_rows(STOCK_NAMES_PATH)
    merged_rows, added_count, updated_count = merge_stock_rows(existing_rows, official_map)

    if added_count == 0 and updated_count == 0:
        print("stock_names.csv 已是最新，無須更新。")
        return 0

    write_rows_atomic(STOCK_NAMES_PATH, merged_rows)
    print(
        f"已更新 stock_names.csv：新增 {added_count} 筆、更名 {updated_count} 筆、總計 {len(merged_rows)} 筆。"
    )
    if "6907" in official_map:
        print(f"已確認包含 6907：{official_map['6907']}")
    if errors:
        print(f"部分次要來源失敗（已由其餘來源補齊）：{len(errors)} 個", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
