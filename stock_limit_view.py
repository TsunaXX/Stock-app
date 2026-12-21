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


def limit_state(now, last, book, trial, top, bottom):
    """Return label, limit direction and evidence time. Require a regular trade first."""
    stamp = last.get('updated_at')
    if not (time(9) <= now.time() < time(13, 25) and top and bottom and 0 < bottom < top
            and stamp and stamp.date() == now.date() and time(9) <= stamp.time()
            and (now - stamp).total_seconds() >= -2 and last.get('source') == 'stream'
            and (last.get('volume') or 0) > 0 and (last.get('close') or 0) > 0):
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
