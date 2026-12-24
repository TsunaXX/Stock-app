"""Pure helpers guarding stock cache trading-date precedence and stale intraday fields."""
import copy
from datetime import date, datetime
from math import isfinite
import re
import threading
import time

import pandas as pd
import pytz

_YMD_PATTERN = re.compile(r'(?<!\d)(\d{4})[-/]?(\d{2})[-/]?(\d{2})(?!\d)')
_TAIPEI_TZ = pytz.timezone('Asia/Taipei')
_EPHEMERAL_QUOTE_COLUMNS = ('_quote_time', '_quote_bid', '_quote_ask')


def parse_trade_ymd(value):
    """Parse date/datetime/Timestamp or YYYY-MM-DD / YYYY/MM/DD / YYYYMMDD strings safely."""
    if value is None:
        return None
    if isinstance(value, pd.Timestamp):
        if pd.isna(value):
            return None
        if value.tzinfo is not None:
            value = value.tz_convert(_TAIPEI_TZ)
        return value.date()
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(_TAIPEI_TZ)
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    match = _YMD_PATTERN.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _finite_number(value, *, positive=False):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(number):
        return None
    if positive and number <= 0:
        return None
    return number


def stock_payload_strategy_date(payload):
    """Return the latest valid _strategy_data_as_of trading date from non-empty stock_data."""
    if not isinstance(payload, dict):
        return None
    rows = payload.get('stock_data')
    if not isinstance(rows, list) or not rows:
        return None
    fresh_dates = []
    all_dates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = parse_trade_ymd(row.get('_strategy_data_as_of'))
        if day is None:
            continue
        all_dates.append(day)
        if not bool(row.get('_data_stale', False)):
            fresh_dates.append(day)
    chosen = fresh_dates or all_dates
    return max(chosen) if chosen else None


def cache_payload_timestamp(payload):
    """Return the stock snapshot timestamp when available, otherwise cache time."""
    if not isinstance(payload, dict):
        return None
    if (payload.get('stock_data') == [] and payload.get('stock_source_kind') in ('', 'legacy')
            and not payload.get('ignored_stocks') and not payload.get('all_candidates')):
        return None
    value = payload.get('stock_data_updated_at') or payload.get('updated_at')
    try:
        timestamp = pd.Timestamp(value)
        if pd.isna(timestamp):
            return None
        if timestamp.tzinfo is not None:
            timestamp = timestamp.tz_convert(_TAIPEI_TZ).tz_localize(None)
        return timestamp
    except (TypeError, ValueError, OverflowError):
        return None


_UNSET = object()


def prefer_local_stock_payload(remote, local, remote_time=_UNSET, local_time=_UNSET, *, prefer_local_on_tie=False):
    """Decide whether local stock payload beats remote, prioritizing newer trading date."""
    remote = remote if isinstance(remote, dict) else {}
    local = local if isinstance(local, dict) else {}
    if not remote:
        return bool(local), 'presence'
    if not local:
        return False, 'presence'
    remote_day = stock_payload_strategy_date(remote)
    local_day = stock_payload_strategy_date(local)
    if remote_day is not None and local_day is not None and remote_day != local_day:
        return local_day > remote_day, 'strategy_date'
    if remote_time is _UNSET:
        remote_time = cache_payload_timestamp(remote)
    if local_time is _UNSET:
        local_time = cache_payload_timestamp(local)
    if local_time is not None and (
        remote_time is None
        or (local_time >= remote_time if prefer_local_on_tie else local_time > remote_time)
    ):
        return True, 'timestamp'
    return False, 'timestamp'


def merge_market_risk_payload(remote_risk, local_risk, newer_state_fn, merge_refresh_fn=None):
    """Merge market_risk_data by timestamp while preserving partial-failure fallback semantics."""
    old = remote_risk if isinstance(remote_risk, dict) else {}
    new = local_risk if isinstance(local_risk, dict) else {}
    if not old and not new:
        return {}
    selected = newer_state_fn(
        {**old, 'updated_at': old.get('last_attempt') or old.get('updated')},
        {**new, 'updated_at': new.get('last_attempt') or new.get('updated')},
    )
    new_stamp = new.get('last_attempt') or new.get('updated')
    if new.get('errors') and selected.get('updated_at') == new_stamp and merge_refresh_fn is not None:
        selected = merge_refresh_fn(
            old, new.get('attention'), new.get('disposition'), new.get('disposition_tomorrow'),
            new['errors'], market_by_code=new.get('market_by_code'), attempted_at=new.get('last_attempt'),
        )
    return selected


def sanitize_restored_stock_rows(df, today_tw=None):
    """Clear previous-day ephemeral intraday/quote fields without touching clean or same-day rows."""
    if not isinstance(df, pd.DataFrame) or df.empty:
        return df
    columns = set(df.columns)
    if not (columns & {'_daytrade_data_time', '_daytrade_guard_session', '_quote_time'}):
        return df
    today = today_tw or datetime.now(_TAIPEI_TZ).date()
    daytrade_cols = [col for col in df.columns if str(col).startswith('_daytrade_')]
    out = None

    def ensure_copy():
        nonlocal out
        if out is None:
            out = df.copy().astype(object)
        return out

    for idx in df.index:
        row = df.loc[idx]
        dt_day = (
            parse_trade_ymd(row.get('_daytrade_data_time'))
            or parse_trade_ymd(row.get('_daytrade_guard_session'))
        )
        if dt_day is not None and dt_day != today and daytrade_cols:
            target = ensure_copy()
            for col in daytrade_cols:
                target.at[idx, col] = False if col == '_daytrade_guard_ready' else None
        q_day = parse_trade_ymd(row.get('_quote_time'))
        if q_day is not None and q_day != today:
            target = ensure_copy()
            for col in _EPHEMERAL_QUOTE_COLUMNS:
                if col in columns:
                    target.at[idx, col] = None
            if '_strategy_close' in columns and '收盤價' in columns:
                sc = _finite_number(row.get('_strategy_close'), positive=True)
                if sc is not None:
                    target.at[idx, '收盤價'] = sc
            if '_strategy_change_rate' in columns and '漲跌幅' in columns:
                scr = _finite_number(row.get('_strategy_change_rate'))
                if scr is not None:
                    target.at[idx, '漲跌幅'] = scr
    return out if out is not None else df


def find_outdated_stock_rows(df, expected_day):
    """Return (row_indices, sorted_date_labels) for rows whose _strategy_data_as_of < expected_day."""
    if not isinstance(df, pd.DataFrame) or df.empty or expected_day is None:
        return [], []
    if '_strategy_data_as_of' not in df.columns:
        return [], []
    stale_indices = []
    stale_dates = set()
    for idx, value in df['_strategy_data_as_of'].items():
        day = parse_trade_ymd(value)
        if day is not None and day < expected_day:
            stale_indices.append(idx)
            stale_dates.add(day.strftime('%Y/%m/%d'))
    return stale_indices, sorted(stale_dates)


def compact_stock_candidates(candidates, max_upload=300):
    """Keep all non-upload entries and at most the first max_upload upload entries in order."""
    if not isinstance(candidates, (list, tuple)):
        return []
    upload_count = 0
    compacted = []
    for item in candidates:
        is_upload = isinstance(item, (list, tuple)) and len(item) >= 3 and item[2] == 'upload'
        if is_upload:
            if upload_count >= max_upload:
                continue
            upload_count += 1
        compacted.append(item)
    return compacted


class RemoteScopeCache:
    """Thread-safe TTL cache for successful remote scope snapshots only (never caches errors)."""

    def __init__(self, ttl=60.0, max_entries=24, clock=time.monotonic):
        self._ttl = float(ttl)
        self._max_entries = int(max_entries)
        self._clock = clock
        self._lock = threading.RLock()
        self._entries = {}

    def fetch(self, gsheet_api_url, scope, loader):
        key = (str(gsheet_api_url or ''), str(scope or '').strip())
        now = self._clock()
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached[0] > now:
                return copy.deepcopy(cached[1]), None
        data, error = loader()
        if error is None and isinstance(data, dict):
            with self._lock:
                if len(self._entries) >= self._max_entries and key not in self._entries:
                    oldest = min(self._entries, key=lambda k: self._entries[k][0])
                    self._entries.pop(oldest, None)
                self._entries[key] = (self._clock() + self._ttl, copy.deepcopy(data))
        return data, error

    def clear(self):
        with self._lock:
            self._entries.clear()

