"""Display-only, session-bound interpretation of Shioaji stock Quote v1."""
from datetime import time
from math import isfinite


def market_queue(book, sign):
    """Best market order must have size. Never infer an empty side from missing fields."""
    own, other = ('bid', 'ask') if sign > 0 else ('ask', 'bid')
    try:
        levels = {}
        for side in (own, other):
            prices, volumes = (book[side + suffix] for suffix in ('_price', '_volume'))
            if len(prices) != 5 or len(volumes) != 5:
                return False
            pairs = [(float(p), float(v)) for p, v in zip(prices, volumes)]
            if any(not isfinite(p) or p < 0 or not isfinite(v) or v < 0
                   or (p and not v) or (i and not p and v)
                   for i, (p, v) in enumerate(pairs)):
                return False
            levels[side] = pairs
        price, size = levels[own][0]
        return price == 0 and size > 0 and all(v == 0 for _, v in levels[other])
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def parse_shioaji_snapshot_ts(raw_ts, now_tw=None, *, is_fop=False, closing_day=None):
    """Parse Shioaji Snapshot.ts (Taiwan wall-clock epoch ns) or UTC epoch/ISO timestamp.

    Shioaji Python SDK encodes Snapshot.ts as Taiwan wall-clock time stored as naive epoch
    nanoseconds (same convention as ticks/kbars), while some tests/adapters pass UTC epoch
    nanoseconds or timezone-aware strings. Returns an Asia/Taipei tz-aware pandas.Timestamp
    or None.
    """
    if raw_ts is None or (isinstance(raw_ts, str) and not raw_ts.strip()):
        return None
    import pandas as pd

    numeric = None
    if not isinstance(raw_ts, bool):
        if isinstance(raw_ts, (int, float)):
            numeric = float(raw_ts) if isfinite(float(raw_ts)) else None
        elif isinstance(raw_ts, str):
            stripped = raw_ts.strip()
            try:
                val = float(stripped)
                if isfinite(val):
                    numeric = val
            except (ValueError, TypeError, OverflowError):
                numeric = None
        else:
            try:
                import numpy as np
                if isinstance(raw_ts, (np.integer, np.floating)):
                    val = float(raw_ts)
                    numeric = val if isfinite(val) else None
            except ImportError:
                pass

    if numeric is None or abs(numeric) < 1e12:
        try:
            parsed = pd.to_datetime(raw_ts, errors='coerce')
        except (TypeError, ValueError, OverflowError):
            return None
        if pd.isna(parsed):
            return None
        if parsed.tzinfo is None:
            return parsed.tz_localize('Asia/Taipei')
        return parsed.tz_convert('Asia/Taipei')

    try:
        ns = int(numeric) * (10 ** 6 if abs(numeric) < 1e15 else 1)
        wall = pd.Timestamp(ns, unit='ns').tz_localize('Asia/Taipei')
        utc_tw = pd.Timestamp(ns, unit='ns', tz='UTC').tz_convert('Asia/Taipei')
    except (ValueError, TypeError, OverflowError):
        return None

    if now_tw is None:
        now = pd.Timestamp.now(tz='Asia/Taipei')
    else:
        now = pd.Timestamp(now_tw)
        if now.tzinfo is None:
            now = now.tz_localize('Asia/Taipei')
        else:
            now = now.tz_convert('Asia/Taipei')
    now_limit = now + pd.Timedelta(seconds=2)

    def _in_stock_hours(t):
        return time(8, 30) <= t.time() <= time(14, 35)

    def _in_fop_hours(t):
        return time(8, 45) <= t.time() <= time(13, 45) or t.time() >= time(15, 0) or t.time() <= time(5, 5)

    if closing_day is not None:
        def _in_close(t):
            return t.date() == closing_day and time(13, 30) <= t.time() < time(13, 34)
        wall_ok = wall <= now_limit and _in_close(wall)
        utc_ok = utc_tw <= now_limit and _in_close(utc_tw)
        if wall_ok != utc_ok:
            return wall if wall_ok else utc_tw
        if wall <= now_limit and utc_tw > now_limit:
            return wall
        if utc_tw <= now_limit and wall > now_limit:
            return utc_tw
        wall_stock, utc_stock = _in_stock_hours(wall), _in_stock_hours(utc_tw)
        if wall_stock != utc_stock:
            return wall if wall_stock else utc_tw
        return wall

    wall_past = wall <= now_limit
    utc_past = utc_tw <= now_limit
    if wall_past and not utc_past:
        return wall
    if utc_past and not wall_past:
        return utc_tw
    if wall_past and utc_past:
        in_hours = _in_fop_hours if is_fop else _in_stock_hours
        wall_in, utc_in = in_hours(wall), in_hours(utc_tw)
        if wall_in != utc_in:
            return wall if wall_in else utc_tw
        if is_fop and wall_in and utc_in:
            if (now - utc_tw).total_seconds() <= 600 and (now - wall).total_seconds() > 4 * 3600:
                return utc_tw
        return wall
    return wall


def _change_type_matches(change_type, target_name, target_code):
    if change_type is None or isinstance(change_type, bool):
        return False
    value = getattr(change_type, 'value', change_type)
    if not isinstance(value, bool) and isinstance(value, (int, float)) and value == target_code:
        return True
    text = f"{change_type} {getattr(change_type, 'name', '')} {value}"
    return target_name in text


def snapshot_limit_lock(last, top, bottom):
    """Classify a cold-start snapshot_seed/stream_book quote at limit-up or limit-down."""
    if not isinstance(last, dict):
        return None
    if last.get('source') not in ('snapshot_seed', 'stream_book'):
        return None
    if not (top and bottom and 0 < bottom < top):
        return None
    try:
        price = float(last.get('close'))
        traded_vol = float(last.get('total_volume') or last.get('volume') or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (isfinite(price) and price > 0 and isfinite(traded_vol) and traded_vol > 0):
        return None
    buy_vol = last.get('buy_volume')
    sell_vol = last.get('sell_volume')
    try:
        buy_v = float(buy_vol) if buy_vol is not None else None
        sell_v = float(sell_vol) if sell_vol is not None else None
    except (TypeError, ValueError, OverflowError):
        buy_v = sell_v = None
    ct = last.get('change_type')
    if abs(price - top) < 1e-6:
        locked = _change_type_matches(ct, 'LimitUp', 1) or (
            buy_v is not None and sell_v is not None and buy_v > 0 and sell_v == 0
        )
        return ('漲停鎖單(快照)' if locked else '末筆漲停', 1)
    if abs(price - bottom) < 1e-6:
        locked = _change_type_matches(ct, 'LimitDown', 5) or (
            sell_v is not None and buy_v is not None and sell_v > 0 and buy_v == 0
        )
        return ('跌停鎖單(快照)' if locked else '末筆跌停', -1)
    return None


def limit_state(now, last, book, trial, top, bottom):
    """Return label, limit direction and evidence time. Require a regular trade first."""
    stamp = last.get('snapshot_ts') or last.get('updated_at')
    src = last.get('source')
    if src == 'stream':
        has_trade = (last.get('volume') or 0) > 0
    elif src in ('stream_book', 'snapshot_seed'):
        has_trade = (last.get('total_volume') or last.get('volume') or 0) > 0
    else:
        has_trade = False
    if not (time(9) <= now.time() < time(13, 25) and top and bottom and 0 < bottom < top
            and stamp and stamp.date() == now.date() and time(9) <= stamp.time()
            and (now - stamp).total_seconds() >= -2 and has_trade
            and (last.get('close') or 0) > 0):
        return
    if trial:
        when = trial['time']
        if not (stamp < when and -2 <= (now - when).total_seconds() <= 12):
            return
        price = trial['price']
    else:
        if not book:
            return
        when = book['time']
        if not (stamp <= when and -2 <= (now - when).total_seconds() <= 30):
            return
        price = last['close']
    if abs(price - top) < 1e-6:
        sign, label = 1, '漲停'
    elif abs(price - bottom) < 1e-6:
        sign, label = -1, '跌停'
    else:
        return
    if trial:
        return '疑緩撮·試撮' + label, sign, when
    if market_queue(book, sign):
        return label + '市價鎖單', sign, when


def unlock_reference(sign, top, bottom, atr, mean, direction, rounded, fmt):
    """A conditional pullback/reclaim, never a fill or a permission."""
    side = '多' if sign > 0 else '空'
    edge = top if sign > 0 else bottom
    if direction in ('多', '多頭', '空', '空頭') and not direction.startswith(side):
        return '待恢復成交｜重驗指定方向'
    # Keep the existing local reference scale and cap the target at the band.
    if atr and atr > 0:
        risk = atr / 4
    elif mean and bottom < mean < top:
        risk = abs(edge - mean) / 2.5
    else:
        return f'待恢復成交｜重驗 {fmt(edge)}'
    if not isfinite(risk) or risk * 2.5 > top - bottom:
        return '待恢復成交｜空間不足'
    entry = rounded(edge - sign * 1.5 * risk)
    stop = rounded(edge - sign * 2.5 * risk)
    if not (bottom <= stop <= top and sign * (entry - stop) > 0 and sign * (edge - entry) > 0):
        return '待恢復成交｜空間不足'
    activation = rounded(2 * entry - stop)
    protection = '≈' + fmt(activation) if min(entry, edge) < activation < max(entry, edge) else '—'
    return (f'{side}·復撮回測參考｜進 {fmt(entry)}｜目 {fmt(edge)}'
            f'｜停 {fmt(stop)}｜保 {protection}')
