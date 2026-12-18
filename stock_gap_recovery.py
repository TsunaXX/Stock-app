"""Verify stock gap evidence without polling or trusting minute bars."""
from concurrent.futures import ThreadPoolExecutor
from math import isfinite
from threading import BoundedSemaphore

import pandas as pd

_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='stock-gap-repair')
_SLOT = BoundedSemaphore(1)
MAX_SECONDS = 15 * 60


def schedule(fn, *args):
    """A single in-flight task across sessions; never queue work behind broker IO."""
    if not _SLOT.acquire(blocking=False):
        return False
    try:
        future = _POOL.submit(fn, *args)
    except RuntimeError:
        _SLOT.release()
        return False
    future.add_done_callback(lambda _: _SLOT.release())
    return True


def anchor(quote, opening=False):
    from model_tracking import number, stamp
    vals = quote.get('股票成交量')
    when, price = stamp(quote.get('來源時間')), number(quote.get('價格'))
    if (not quote.get('有效') or quote.get('試撮') or not when or not price or price <= 0
            or not isinstance(vals, (list, tuple)) or len(vals) != 2):
        return None
    volume, total = map(number, vals)
    if (total is None or total <= 0 or total % 1
            or (not opening and (volume is None or not (0 < volume <= total) or volume % 1))):
        return None
    return when, price, None if volume is None else int(volume), int(total)


def verified_ticks(first, last, payload):
    start, end = anchor(first, opening=True), anchor(last)
    if not start or not end or start[0].date() != end[0].date():
        return None
    if not 0 < (end[0] - start[0]).total_seconds() <= MAX_SECONDS:
        return None
    if start[0].hour < 9 or (end[0].hour, end[0].minute) >= (13, 25):
        return None  # No auctions or odd-lot after-hours in a recoverable interval.
    # Shioaji's documented RangeTime example encodes Taiwan wall time as epoch
    # nanoseconds. Some evidence providers use UTC epoch; accept either only
    # when the same exact live anchors and market volume reconcile.
    return (_anchored_ticks(start, end, payload, taiwan_wall=True)
            or _anchored_ticks(start, end, payload, taiwan_wall=False))


def _anchored_ticks(start, end, payload, *, taiwan_wall):
    try:
        ts, prices, vols = (getattr(payload, k) for k in ('ts', 'close', 'volume'))
        if not (0 < len(ts) == len(prices) == len(vols) <= 20000):
            return None
        ticks = []
        for t, p, v in zip(ts, prices, vols):
            when = (pd.Timestamp(int(t), unit='ns').tz_localize('Asia/Taipei') if taiwan_wall
                    else pd.Timestamp(int(t), unit='ns', tz='Asia/Taipei'))
            if not start[0] <= when <= end[0]:
                continue
            price, lots = float(p), float(v)
            if (not isfinite(price) or not isfinite(lots) or price <= 0 or lots <= 0 or lots % 1
                    or (ticks and ticks[-1][0] >= when)):
                return None
            ticks.append((when, price, int(lots)))
    except (AttributeError, ValueError, OverflowError, TypeError):
        return None
    if not ticks or ticks[0][:2] != start[:2] or ticks[-1] != end[:3]:
        return None
    if sum(tick[2] for tick in ticks[1:]) != end[3] - start[3]:
        return None  # Truncation / odd lots / different volume units fail closed.
    return ticks[1:]


def replay(checkpoint, first, last, payload):
    """Return original strategy's replay result; use no synthetic trading signals."""
    from model_tracking import advance, stamp
    from stock_day import adaptive_exit
    if (checkpoint.get('市場') != '股票' or checkpoint.get('策略') != '當沖'
            or checkpoint.get('狀態') != '模擬持倉' or not checkpoint.get('模擬進場價')
            or checkpoint.get('資料缺口') or checkpoint.get('暫定收盤')):
        return None
    start, finish = anchor(first, opening=True), anchor(last)
    if not start or not finish or stamp(checkpoint.get('來源時間')) != start[0]:
        return None
    entered = stamp(checkpoint.get('進場時間'))
    if entered is None or (adaptive_exit(checkpoint) and (finish[0] - entered).total_seconds() >= 600):
        return None  # SD3/SD4 can depend on unarchived intraday indicator snapshots.
    ticks = verified_ticks(first, last, payload)
    if ticks is None:
        return None
    stream = checkpoint.get('串流識別')
    sequence = checkpoint.get('最後序號')
    if not stream or not isinstance(sequence, int) or checkpoint.get('前次累計成交量') != start[3]:
        return None
    result, total = checkpoint, start[3]
    for i, (when, price, volume) in enumerate(ticks, 1):
        total += volume
        result = advance(result, {'來源時間': when.isoformat(), '價格': price, '有效': True,
                                  '串流識別': stream, '序號': sequence + i,
                                  '股票成交量': [volume, total], '交易日': checkpoint['交易日']})
        if result.get('資料缺口'):
            return None
        if result.get('狀態') == '已平倉':
            break
    return result


def confirmed_same_close(actual, recovered):
    return bool(recovered and recovered.get('狀態') == actual.get('狀態') == '已平倉'
                and actual.get('資料缺口') and not recovered.get('資料缺口')
                and all(recovered.get(k) == actual.get(k) for k in (
                    '交易ID', '模擬進場價', '進場時間', '模擬出場價', '結案時間', '出場原因',
                    '模擬損益', 'MFE(R)', 'MAE(R)')))


def first_anchor(row):
    first = {'來源時間': row.get('最近有效成交時間'), '價格': row.get('最近有效成交價'),
             '有效': True, '股票成交量': [None, row.get('前次累計成交量')]}
    return first if anchor(first, opening=True) else None
