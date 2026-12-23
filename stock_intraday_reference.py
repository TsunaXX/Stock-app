"""Display-only stock references, independent of the active history repair worker."""
from math import floor, isfinite

import pandas as pd

HELP = "盤中試撮另列，成交價保留末筆。缺棒時以當日成交區間與均價，或固定結構價位／等距價帶與四分之一 ATR 估停，不隨最新成交逐檔追價。仍無點位時檢查日 K 參考，保 ≈ 為 1R 啟動估值。市價鎖單依末筆與五檔判讀，疑緩撮依盤中試撮推估。復撮回測參考須等恢復成交，漲停回落再站回、跌停反彈再跌破，仍須重驗量價與風控。"


def reference_prices(frame, quote, now):
    """Display-only observations. Do not fill missing minutes or change the audited frame."""
    end = pd.Timestamp(now).tz_localize(None)
    start = end.normalize() + pd.Timedelta(hours=9)
    stamp = pd.to_datetime(getattr(quote, 'updated_at', None), errors='coerce')
    if stamp is None:
        stamp = pd.NaT
    if stamp.tzinfo:
        stamp = stamp.tz_convert('Asia/Taipei').tz_localize(None)
    def price(key):
        try:
            value = float(getattr(quote, key, 0))
            return value if value > 0 and isfinite(value) else None
        except (ValueError, TypeError):
            return None

    latest = (price('close') if start <= stamp <= end and not getattr(quote, 'simtrade', False)
              and getattr(quote, 'source', '') != 'snapshot_seed' else None)
    bars = frame.loc[start:end.floor('min') - pd.Timedelta(minutes=1)] if not frame.empty else frame
    if not bars.empty:
        bars = bars[bars.Volume > 0].tail(5)
    if latest and (bars.empty or stamp >= bars.index[-1]):
        high, low, mean = price('high'), price('low'), price('avg_price')
        if high and low and mean and low <= latest <= high and low <= mean <= high and high > low:
            return stamp, latest, high, low, mean
    if bars.empty:
        return None
    if not latest or stamp < bars.index[-1]:
        stamp, latest = bars.index[-1], float(bars.Close.iloc[-1])
    typical = (bars.High + bars.Low + bars.Close) / 3
    mean = float((typical * bars.Volume).sum() / bars.Volume.sum())
    return stamp, latest, float(bars.High.max()), float(bars.Low.min()), mean


def local_reference(row, basis, now, direction, move, rounded, fmt):
    """Fixed structural or grid anchor with quarter ATR stop. No execution state."""
    del move  # Kept for caller compatibility; entries must not chase 1 tick ahead of live price.

    def positive(value):
        try:
            n = float(value)
            return n if isfinite(n) and n > 0 else None
        except (TypeError, ValueError):
            return None

    end = pd.Timestamp(now).tz_localize(None)
    start = end.normalize() + pd.Timedelta(hours=9)
    choices = [(row.get('_quote_time'), row.get('收盤價'))]
    if isinstance(basis, tuple) and len(basis) == 5:
        choices.append(basis[:2])
    valid = []
    for raw, value in choices:
        stamp = pd.to_datetime(raw, errors='coerce')
        if pd.isna(stamp) or not positive(value):
            continue
        if stamp.tzinfo:
            stamp = stamp.tz_convert('Asia/Taipei').tz_localize(None)
        if start <= stamp <= end:
            valid.append((stamp, float(value)))
    if not valid:
        return
    stamp, price = max(valid, key=lambda pair: pair[0])
    top = positive(row.get('_交易日漲停價')) or positive(row.get('當日漲停價'))
    bottom = positive(row.get('_交易日跌停價')) or positive(row.get('當日跌停價'))
    atr = positive(row.get('_risk_atr14'))
    if not (bottom and top and bottom <= price <= top and atr):
        return
    if direction not in ('多', '多頭', '空', '空頭'):
        direction = row.get('_系統方向')
        if direction not in ('多', '多頭', '空', '空頭'):
            anchor = positive(row.get('_strategy_close'))
            if not anchor or anchor == price:
                return
            direction = '多' if price > anchor else '空'
    sign = 1 if direction.startswith('多') else -1
    if (sign > 0 and price >= top) or (sign < 0 and price <= bottom):
        return
    risk = atr / 4

    def build_plan(entry_raw):
        entry = rounded(entry_raw)
        stop = rounded(entry - sign * risk)
        if not (bottom <= entry <= top and bottom <= stop <= top):
            return None
        if sign * (entry - stop) <= 0 or sign * (price - stop) <= 0:
            return None
        target = rounded(min(top, max(bottom, entry + 1.5 * (entry - stop))))
        if not (bottom <= target <= top) or sign * (target - entry) <= 0 or sign * (target - price) <= 0:
            return None
        return entry, target, stop

    # Priority 1: fixed structural levels from same-day basis and row metadata.
    raw_levels = []
    if isinstance(basis, tuple) and len(basis) == 5:
        b_stamp = pd.to_datetime(basis[0], errors='coerce')
        if pd.notna(b_stamp):
            if b_stamp.tzinfo:
                b_stamp = b_stamp.tz_convert('Asia/Taipei').tz_localize(None)
            if start <= b_stamp <= end:
                raw_levels.append(positive(basis[4]))
                edge = positive(basis[2] if sign > 0 else basis[3])
                if edge and sign * (edge - price) > 0:
                    raw_levels.append(edge)
    row_keys = (
        '_daytrade_or_high' if sign > 0 else '_daytrade_or_low',
        '_daytrade_vwap',
        '_daytrade_open',
        '_strategy_close',
        '_ma5',
        '_plan_prev_high',
        '_plan_prev_low',
    )
    for key in row_keys:
        raw_levels.append(positive(row.get(key)))
    points = row.get('_points')
    if isinstance(points, list):
        for item in points:
            if isinstance(item, dict):
                raw_levels.append(positive(item.get('val')))

    seen_entries = set()
    candidates = []
    for lvl in raw_levels:
        if not lvl or not (bottom < lvl < top):
            continue
        rounded_lvl = rounded(lvl)
        if rounded_lvl in seen_entries:
            continue
        seen_entries.add(rounded_lvl)
        plan = build_plan(rounded_lvl)
        if not plan:
            continue
        entry, target, stop = plan
        diff = sign * (price - entry)
        if (0 <= diff <= 0.75 * atr + 1e-9) or (-0.50 * atr - 1e-9 <= diff < 0):
            candidates.append((abs(entry - price), 0 if diff >= 0 else 1, -sign * entry, plan))

    chosen = min(candidates, key=lambda item: item[:3])[3] if candidates else None

    # Priority 2: fixed daily volatility grid fallback when no structural level qualifies.
    if chosen is None:
        origin = positive(row.get('_strategy_close')) or (top + bottom) / 2
        step = risk
        k = floor(sign * (price - origin) / step)
        for idx in (k, k + 1):
            plan = build_plan(origin + sign * idx * step)
            if plan:
                chosen = plan
                break
    if chosen is None:
        return
    entry, target, stop = chosen
    activation = rounded(2 * entry - stop)
    protection = '≈' + fmt(activation) if min(entry, target) < activation < max(entry, target) else '—'
    return (f'{direction[0]}·盤中參考｜進 {fmt(entry)}｜目 {fmt(target)}｜停 {fmt(stop)}｜保 {protection}', stamp)
