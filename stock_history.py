"""Visible stock history only. Historical bars never enter the trade evidence queue."""
from datetime import timedelta
from math import isfinite

import pandas as pd

FIELDS = ["Open", "High", "Low", "Close", "Volume"]
HELP = ("補齊中＝背景補抓分 K；缺資料＝分 K 或量能仍不完整，暫停新訊號。"
        "量弱＝量能未達門檻；低分＝信心未達設定；待價＝價位或風報空間未符合。"
        "盤中試撮另列，成交價保留末筆。缺棒時以當日成交區間、均價或日 K 顯示參考，保 ≈ 為 1R 啟動估值。只補分析資料，不補認成交。")


def prior_sessions(day, closed):
    result = []
    while len(result) < 2:
        day -= timedelta(days=1)
        if not closed(day):
            result.append(day)
    return tuple(reversed(result))


def stock_bars(frame):
    """Shioaji 09:01 represents 09:00–09:01. Align once, before overlaying ticks."""
    if frame.empty or not set(FIELDS).issubset(frame):
        return pd.DataFrame()
    bars = frame[FIELDS].apply(pd.to_numeric, errors="coerce").dropna()
    bars = bars[~bars.isin([float("inf"), -float("inf")]).any(axis=1)]
    bars = bars.loc[(bars.Volume >= 0) & (bars.Low > 0)
                    & (bars.Low <= bars.Open) & (bars.Open <= bars.High)
                    & (bars.Low <= bars.Close) & (bars.Close <= bars.High)].copy()
    bars.index = bars.index - pd.Timedelta(minutes=1)
    return bars.between_time("09:00", "13:30", inclusive="left")


def audit(frame, minute, previous, total):
    """Check completed minutes only. Never invent a bar for a quiet minute."""
    start = minute.normalize() + pd.Timedelta(hours=9)
    minutes = int((minute - start).total_seconds() // 60)
    issues = {}
    for day in (*previous, minute.date()):
        first = pd.Timestamp(day) + pd.Timedelta(hours=9)
        size = minutes if day == minute.date() else min(270, minutes + 1)
        expected = pd.date_range(first, periods=size, freq="min")
        absent = expected.difference(frame.index)
        if len(absent):
            issues[day] = ('開盤' if absent[0] < first + pd.Timedelta(minutes=15)
                           else '近五分' if absent[-1] >= first + pd.Timedelta(minutes=minutes-5)
                           else '分 K')
        elif day != minute.date() and size and frame.loc[expected, "Volume"].sum() <= 0:
            issues[day] = '比較量'
    if total is not None and frame.loc[start:minute, "Volume"].sum() > total:
        issues[minute.date()] = '累積量'
    return issues


def merge_repair(current, patch, until):
    """Only replace completed bars, keeping newer stream minutes and cumulative baseline."""
    if patch.empty:
        return current
    patch = patch.loc[patch.index < until]
    merged = pd.concat([current, patch]).sort_index(kind="stable")
    merged = merged.loc[~merged.index.duplicated(keep="last")].copy()
    merged.attrs = current.attrs.copy()
    # Rebase on corrected bars, not on the pre-disconnect cumulative tick.
    merged.attrs.pop('_stream_cumulative_volume', None)
    return merged


def update(entry, quote, now, closed, pool, fetch, overlay, monotonic, report):
    """Called under this contract's lock. The history pool owns all network I/O."""
    data = entry["data"]
    stamp = pd.Timestamp(now).tz_localize(None)
    minute = stamp.floor("min")
    if not (540 <= minute.hour * 60 + minute.minute < 810) or quote is None:
        data.attrs.pop("stock_health", None)
        return data
    data.attrs['stock_health'] = '缺資料'
    raw_time = getattr(quote, "updated_at", None)
    if raw_time is None:
        return data
    source = pd.Timestamp(raw_time)
    if source.tzinfo is not None:
        source = source.tz_convert("Asia/Taipei").tz_localize(None)
    if not 0 <= (stamp - source).total_seconds() <= 30:
        return data
    minute = source.floor("min")
    if minute.hour < 9:
        return data
    if source < entry.get("latest_checked", source):
        return data
    entry["latest_checked"] = source
    if "previous" not in entry:
        entry["previous"] = prior_sessions(minute.date(), closed)
    total = getattr(quote, "total_volume", None)
    total = float(total) if total is not None and isfinite(float(total)) and float(total) > 0 else None
    pending = entry.get("repair")
    if pending is not None and pending.done():
        entry.pop("repair")
        try:
            data = merge_repair(data, pending.result(), entry["until"])
        except Exception as exc:
            report(exc)
        entry.pop("checked", None)

    # Check before overlay: never attribute earlier missing volume to the current minute.
    if entry.get("checked") != minute:
        issues = audit(data, minute, entry["previous"], total)
        entry.update(checked=minute, issues=issues)
    issues = entry["issues"]
    if minute.date() not in issues and total is not None:
        displayed = overlay(data, quote, "1m")
        if displayed.loc[minute.normalize():minute, "Volume"].sum() != total:
            issues[minute.date()] = "累積量"
        else:
            data = displayed
    if issues and "repair" not in entry and monotonic >= entry.get("retry", 0):
        # At most two attempts for the same gap, four extra requests per cache epoch.
        key = tuple(issues.items())
        attempts = entry.setdefault("attempts", {})
        if attempts.get(key, 0) < 2 and sum(attempts.values()) < 4:
            entry["until"] = minute
            entry["repair"] = pool.submit(fetch, min(issues), max(issues))
            attempts[key] = attempts.get(key, 0) + 1
            entry["retry"] = monotonic + 60
    reason = ""
    if issues or total is None:
        reason = "補齊中" if "repair" in entry else "缺資料"
    data.attrs["stock_health"] = reason
    return data


def hint(missing):
    labels = {'價位': '待價', '分數': '低分', '量': '量弱'}
    return '、'.join(labels.get(item, '缺' + item) for item in missing[:2])


def ready(row):
    if str(row.get('_daytrade_health', '')) in ('補齊中', '缺資料'):
        return False
    try:
        if not isfinite(float(row.get('_daytrade_volume_ratio'))):
            return False
        stamp = pd.Timestamp(row.get('_daytrade_data_time'))
        return not pd.isna(stamp) and (stamp.hour * 60 + stamp.minute < 555
                                      or isfinite(float(row.get('_daytrade_recent_volume_ratio'))))
    except (ValueError, TypeError):
        return False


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
