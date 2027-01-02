#!/usr/bin/env python3
"""Fetch official TAIFEX OpenAPI endpoints and write a compact gzipped snapshot."""

from __future__ import annotations

import argparse
from datetime import datetime
import gzip
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

ENDPOINTS = (
    "SingleStockFuturesMargining",
    "SingleStockFuturesETFMargining",
    "IndexFuturesAndOptionsMargining",
    "DailyMarketReportFut",
)
BASE_URL = "https://openapi.taifex.com.tw/v1"
DEFAULT_OUTPUT = Path(__file__).resolve().parent.parent / "data" / "taifex_openapi_snapshot.json.gz"
HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://openapi.taifex.com.tw/",
}


def fetch_endpoint(endpoint: str, timeout: float = 20.0) -> list[dict]:
    url = f"{BASE_URL}/{endpoint}"
    last_error: Exception | None = None
    for attempt in range(2):
        req = urllib.request.Request(url, headers=HEADERS, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            text = raw.decode("utf-8-sig")
            payload = json.loads(text)
            if not isinstance(payload, list) or not payload:
                raise ValueError(f"{endpoint} returned empty or non-list payload")
            return payload
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < 1:
                time.sleep(0.5)
    raise RuntimeError(f"Failed to fetch {endpoint}: {last_error}")


def _load_existing_endpoints(output_path: Path) -> dict | None:
    if not output_path.exists():
        return None
    try:
        with gzip.open(output_path, "rt", encoding="utf-8") as gz_file:
            envelope = json.load(gz_file)
        if isinstance(envelope, dict) and isinstance(envelope.get("endpoints"), dict):
            return envelope["endpoints"]
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return None


def write_snapshot(output_path: Path, endpoints_data: dict[str, list[dict]]) -> None:
    fetched_at = datetime.now(ZoneInfo("Asia/Taipei")).isoformat(timespec="seconds")
    envelope = {
        "fetched_at": fetched_at,
        "source": f"{BASE_URL}/",
        "endpoints": endpoints_data,
    }
    serialized = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=str(output_path.parent),
    )
    try:
        with os.fdopen(fd, "wb") as raw_file:
            with gzip.GzipFile(fileobj=raw_file, mode="wb", mtime=0) as gz_file:
                gz_file.write(serialized)
        os.replace(tmp_name, output_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Destination path for the gzipped JSON snapshot.",
    )
    parser.add_argument(
        "--allow-blocked",
        action="store_true",
        help="Exit 0 without overwriting the snapshot if TAIFEX blocks or errors.",
    )
    parser.add_argument(
        "--skip-unchanged",
        action="store_true",
        help="Skip rewriting the snapshot when all endpoint payloads match the existing file.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="HTTP timeout in seconds per endpoint.",
    )
    args = parser.parse_args(argv)

    endpoints_data: dict[str, list[dict]] = {}
    for endpoint in ENDPOINTS:
        try:
            rows = fetch_endpoint(endpoint, timeout=args.timeout)
        except Exception as exc:
            msg = f"[update_taifex_snapshot] {exc}"
            if args.allow_blocked:
                print(f"{msg} (keeping existing snapshot due to --allow-blocked)", file=sys.stderr)
                return 0
            print(msg, file=sys.stderr)
            return 1
        endpoints_data[endpoint] = rows
        print(f"[update_taifex_snapshot] fetched {endpoint}: {len(rows)} rows")

    if args.skip_unchanged:
        existing_endpoints = _load_existing_endpoints(args.output)
        if existing_endpoints == endpoints_data:
            print("[update_taifex_snapshot] no data changes; keeping existing snapshot")
            return 0

    write_snapshot(args.output, endpoints_data)
    size_bytes = args.output.stat().st_size
    print(f"[update_taifex_snapshot] wrote {args.output} ({size_bytes:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
