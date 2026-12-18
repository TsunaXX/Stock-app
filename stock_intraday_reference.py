"""Display-only stock references, independent of the active history repair worker."""
from math import isfinite

import pandas as pd

HELP = "盤中試撮另列，成交價保留末筆。缺棒時以當日成交區間、均價或日 K 顯示參考，保 ≈ 為 1R 啟動估值。"


def reference_prices(frame, quote, now):
    """Display-only observations. Do not fill missing minutes or change the audited frame."""
    end = pd.Timestamp(now).tz_localize(None)
    start = end.normalize() + pd.Timedelta(hours=9)
    stamp = pd.Timestamp(getattr(quote, 'updated_at', None))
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
    return stamp, latest, max(latest, float(bars.High.max())), min(latest, float(bars.Low.min())), mean
