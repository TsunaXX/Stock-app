"""Verify broker gap evidence without polling or trusting minute bars."""
from concurrent.futures import ThreadPoolExecutor
from math import isfinite
from threading import BoundedSemaphore

import re

import pandas as pd

_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='market-gap-repair')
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
    vals = quote.get('期貨成交量') if quote.get('歷史逐筆契約') else quote.get('股票成交量')
    when, price = stamp(quote.get('來源時間')), number(quote.get('價格'))
    if (not quote.get('有效') or quote.get('試撮') or not when or not price or price <= 0
            or not isinstance(vals, (list, tuple)) or len(vals) != 2):
        return None
    volume, total = map(number, vals)
    if (total is None or total <= 0 or total % 1
            or (not opening and (volume is None or not (0 < volume <= total) or volume % 1))):
        return None
    return when, price, None if volume is None else int(volume), int(total)


def futures_session(when):
    minute = when.hour * 60 + when.minute
    if 8 * 60 + 45 <= minute < 13 * 60 + 25:
        return ('day', when.date())
    if minute >= 15 * 60:
        return ('night', when.date())
    if minute < 5 * 60:
        return ('night', (when - pd.Timedelta(days=1)).date())
    return None


def futures_anchor(quote):
    code, day = quote.get('歷史逐筆契約'), quote.get('交易日')
    if (not isinstance(code, str) or not re.fullmatch(r'[A-Z0-9]{2,8}[A-L][0-9]', code)
            or not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day)
            or not anchor(quote)):
        return None
    return {k: quote[k] for k in ('來源時間','價格','有效','期貨成交量','歷史逐筆契約','交易日')}


def interval(first, last):
    start, end = anchor(first, opening=True), anchor(last)
    if not start or not end or not 0 < (end[0] - start[0]).total_seconds() <= MAX_SECONDS:
        return None
    if first.get('歷史逐筆契約') or last.get('歷史逐筆契約'):
        session = futures_session(start[0])
        if (not session or session != futures_session(end[0]) or not futures_anchor(first) or not futures_anchor(last)
                or any(first.get(k) != last.get(k) for k in ('歷史逐筆契約','交易日'))):
            return None
        if session[0] == 'day' and first['交易日'] != session[1].isoformat():
            return None
        if session[0] == 'night' and first['交易日'] <= session[1].isoformat():
            return None
    elif (start[0].date() != end[0].date() or start[0].hour < 9
            or (end[0].hour, end[0].minute) >= (13, 25)):
        return None
    return start, end


def verified_ticks(first, last, payload):
    bounds = interval(first,last)
    if not bounds:
        return None
    start, end = bounds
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
    if (not ticks or ticks[0][:2] != start[:2] or ticks[-1] != end[:3]
            or (start[2] is not None and ticks[0][2] != start[2])):
        return None
    if sum(tick[2] for tick in ticks[1:]) != end[3] - start[3]:
        return None  # Truncation / odd lots / different volume units fail closed.
    return ticks[1:]


def replay(checkpoint, first, last, payload):
    """Return original strategy's replay result; use no synthetic trading signals."""
    from model_tracking import advance, stamp
    from stock_day import adaptive_exit
    from short_wave_v4 import enabled as short_wave
    futures = checkpoint.get('市場') == '期貨'
    if (checkpoint.get('市場') not in ('股票','期貨') or checkpoint.get('策略') != '當沖'
            or checkpoint.get('選擇權腿') or checkpoint.get('到期未確認')
            or checkpoint.get('狀態') != '模擬持倉' or not checkpoint.get('模擬進場價')
            or checkpoint.get('資料缺口') or checkpoint.get('暫定收盤')):
        return None
    start, finish = anchor(first, opening=True), anchor(last)
    if not start or not finish or stamp(checkpoint.get('來源時間')) != start[0]:
        return None
    if futures:
        if (not first.get('歷史逐筆契約') or first.get('交易日') != checkpoint.get('交易日')
                or first['歷史逐筆契約'] != (checkpoint.get('觸發商品') or checkpoint.get('代碼'))
                or checkpoint.get('歷史逐筆錨點') != first):
            return None
    elif (first.get('歷史逐筆契約') or last.get('歷史逐筆契約')
          or start[0].date().isoformat() != checkpoint.get('交易日')
          or first_anchor(checkpoint) != first):
        return None
    entered = stamp(checkpoint.get('進場時間'))
    if (entered is None or entered > start[0]
            or (adaptive_exit(checkpoint) and (finish[0] - entered).total_seconds() >= 600)
            or (futures and checkpoint.get('短波鎖定')
                and (not short_wave(checkpoint) or (finish[0] - entered).total_seconds() >= 120))):
        return None  # SD3/SD4 can depend on unarchived intraday indicator snapshots.
    ticks = verified_ticks(first, last, payload)
    if ticks is None:
        return None
    stream = checkpoint.get('串流識別')
    sequence = checkpoint.get('最後序號')
    if not stream or not isinstance(sequence, int) or (not futures and checkpoint.get('前次累計成交量') != start[3]):
        return None
    result, total = checkpoint, start[3]
    for i, (when, price, volume) in enumerate(ticks, 1):
        total += volume
        sample = {'來源時間': when.isoformat(), '價格': price, '有效': True,
                  '串流識別': stream, '序號': sequence + i, '交易日': checkpoint['交易日']}
        if futures:
            sample.update(期貨成交量=[volume,total], 歷史逐筆契約=first['歷史逐筆契約'],
                          微台成交量=[volume,total], 更新秒數=MAX_SECONDS)
        else:
            sample['股票成交量'] = [volume,total]
        result = advance(result, sample)
        if result.get('資料缺口'):
            return None
        if result.get('狀態') == '已平倉':
            break
    return result


def confirmed_same_close(actual, recovered):
    return bool(recovered and recovered.get('狀態') == actual.get('狀態') == '已平倉'
                and actual.get('資料缺口') and not recovered.get('資料缺口')
                and not any(actual.get(k) for k in ('異常原因','到期未確認','暫定收盤','選擇權腿'))
                and all(recovered.get(k) == actual.get(k) for k in (
                    '市場', '商品鍵', '代碼', '觸發商品', '交易日', '策略', '計畫來源', '計畫類型',
                    '保利最大浮盈', '保利淨額', '毛損益', '交易成本',
                    '交易ID', '模擬進場價', '進場時間', '模擬出場價', '結案時間', '出場原因',
                    '模擬損益', 'MFE(R)', 'MAE(R)', '方向', '進場價', '停損價', '目標價',
                    '策略版本', '成本設定', '保利規則', '初始風險', '保利價', '保利狀態')))


def first_anchor(row):
    if row.get('市場') == '期貨':
        return futures_anchor(row.get('歷史逐筆錨點') or {})
    first = {'來源時間': row.get('最近有效成交時間'), '價格': row.get('最近有效成交價'),
             '有效': True, '股票成交量': [None, row.get('前次累計成交量')]}
    return first if anchor(first, opening=True) else None


def continuous_buffer_change(row, quote):
    """Only a new local buffer, never a broker reconnect. Require exact adjacent volume."""
    if (row.get('計畫來源') != '指數操作計畫' or row.get('資料缺口')
            or not str(row.get('代碼', '')).startswith('TMF')
            or quote.get('序號') != 1 or quote.get('交易日') != row.get('交易日')
            or quote.get('歷史逐筆契約') != row.get('代碼')):
        return False
    first = first_anchor(row)
    last = futures_anchor(quote)
    bounds = interval(first, last) if first and last else None
    if not bounds:
        return False
    start, end = bounds
    return (first['來源時間'] == row.get('來源時間') and row.get('前次累計成交量') == start[3]
            and 0 < (end[0] - start[0]).total_seconds() <= 30
            and end[3] - start[3] == end[2])


def buffered_prints(saved, first, last, evidence):
    """Keep a bounded copy for background replay only when a delayed batch closes a holding."""
    from model_tracking import stamp
    seq, stream = saved.get('最後序號'), saved.get('串流識別')
    bounds = interval(first, last)
    if not bounds or not stream or not isinstance(seq, int):
        return None
    start, end = bounds
    points = [[start[0].value, start[1], start[2]]]
    total = start[3]
    for tick in evidence:
        when = stamp(tick.get('來源時間'))
        if when is None:
            return None
        if when <= start[0]:
            continue
        if (len(points) > 512 or tick.get('串流識別') != stream or tick.get('序號') != seq + len(points)
                or tick.get('歷史逐筆契約') != first['歷史逐筆契約']
                or tick.get('交易日', first['交易日']) != first['交易日']):
            return None
        point = anchor(tick)
        if not point or point[3] != total + point[2] or when.value <= points[-1][0]:
            return None
        total = point[3]
        points.append([when.value, point[1], point[2]])
        if when >= end[0]:
            return points if point == end else None
    return None
