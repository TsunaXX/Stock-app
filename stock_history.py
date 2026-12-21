"""Visible stock history only. Historical bars never enter the trade evidence queue."""
from datetime import timedelta
from math import isfinite

import pandas as pd

FIELDS = ["Open", "High", "Low", "Close", "Volume"]
HELP = ("補齊中＝背景補抓分 K；缺資料＝分 K 或量能仍不完整，暫停新訊號。"
        "量弱＝量能未達門檻；低分＝信心未達設定；待價＝價位或風報空間未符合。"
        "比較日缺棒時改用快取內最近兩個完整同時段，仍不足就等待。早盤先看已完成的前三／五分鐘，09:05 起可確認區間內順勢突破。只補分析資料，不補認成交。")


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


def comparison_sessions(data, minute, previous, issues, closed):
    """Use the newest two complete cached sessions. Never fill a hole with zero."""
    valid = [day for day in previous if day not in issues]
    if len(valid) == 2:
        return previous
    for stamp in reversed(data.index.normalize().unique()):
        day = stamp.date()
        if day >= previous[0] or closed(day):
            continue
        if day not in audit(data, minute, (day,), None):
            valid.append(day)
            if len(valid) == 2:
                return tuple(sorted(valid))
    return previous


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


def recover_minutes(data, source, total, ticks):
    """Restore only contiguous real trades from the first missing minute to this quote."""
    minute = source.floor("min")
    start = minute.normalize() + pd.Timedelta(hours=9)
    missing = pd.date_range(start, minute, inclusive="left", freq="min").difference(data.index)
    if not len(missing) or missing[0] >= minute or total is None or not ticks:
        return data
    first = missing[0]
    baseline = data.loc[(data.index >= start) & (data.index < first), "Volume"].sum()
    rows = {}
    previous = None
    try:
        for tick in reversed(ticks):
            stamp = pd.Timestamp(tick['來源時間']).tz_convert('Asia/Taipei').tz_localize(None)
            if stamp > source:
                continue
            if stamp < first:
                break
            volume, cumulative = map(float, tick['股票成交量'])
            price = float(tick['價格'])
            if (tick.get('有效') is not True or not tick.get('串流識別')
                    or not all(isfinite(x) and x > 0 for x in (price, volume, cumulative))
                    or cumulative != total or (previous and (
                        stamp > previous[0] or tick['序號'] + 1 != previous[1]
                        or tick['串流識別'] != previous[2]))):
                return data
            if previous is None and stamp != source:
                return data
            previous = stamp, tick['序號'], tick['串流識別']
            total -= volume
            bucket = stamp.floor("min")
            bar = rows.setdefault(bucket, [price, price, price, price, 0])
            bar[0], bar[1], bar[2] = price, max(price, bar[1]), min(price, bar[2])
            bar[4] += volume
    except (KeyError, TypeError, ValueError, OverflowError):
        return data
    if total != baseline or len(rows) != 1 + int((minute-first).total_seconds() // 60):
        return data
    patch = pd.DataFrame.from_dict(rows, orient="index", columns=FIELDS).sort_index()
    return merge_repair(data, patch, minute + pd.Timedelta(minutes=1))


def update(entry, quote, now, closed, pool, fetch, overlay, monotonic, report, tick_snapshot=None):
    """Called under this contract's lock. The history pool owns all network I/O."""
    data = entry["data"]
    stamp = pd.Timestamp(now).tz_localize(None)
    minute = stamp.floor("min")
    if not (540 <= minute.hour * 60 + minute.minute < 810) or quote is None:
        data.attrs.pop("stock_health", None)
        return data
    data.attrs['stock_health'] = '缺資料'
    data.attrs['stock_issue'] = '待新成交'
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
    if entry.get("checked") != minute or entry.get("issues", {}).get(minute.date()) == "累積量":
        issues = audit(data, minute, entry["previous"], total)
        if (tick_snapshot and minute.date() in issues and entry.get('replay_minute') != minute):
            entry['replay_minute'] = minute
            repaired = recover_minutes(data, source, total, tick_snapshot())
            if repaired is not data:
                data = repaired
                issues = audit(data, minute, entry['previous'], total)
        selected = comparison_sessions(data, minute, entry["previous"], issues, closed)
        if selected != entry["previous"]:
            issues = {day: value for day, value in issues.items() if day == minute.date()}
        entry.update(checked=minute, issues=issues, selected=selected)
    data.attrs['comparison_sessions'] = entry['selected']
    issues = entry["issues"]
    if minute.date() not in issues and total is not None:
        displayed = overlay(data, quote, "1m")
        if displayed.loc[minute.normalize():minute, "Volume"].sum() != total:
            issues[minute.date()] = "累積量"
        else:
            data = displayed
    if issues and "repair" not in entry and monotonic >= entry.get("retry", 0):
        # At most two attempts for the same gap, four extra requests per cache epoch.
        # Today's missing candles must not be starved by retries for baseline volume.
        dates = [minute.date()] if minute.date() in issues else sorted(issues)
        key = tuple((d, issues[d]) for d in dates)
        attempts = entry.setdefault("attempts", {})
        budget = 4 if minute.date() in issues else 2
        if attempts.get(key, 0) < 2 and sum(attempts.values()) < budget:
            entry["until"] = minute
            entry["repair"] = pool.submit(fetch, min(dates), max(dates))
            attempts[key] = attempts.get(key, 0) + 1
            entry["retry"] = monotonic + 60
    reason = ""
    if issues or total is None:
        reason = "補齊中" if "repair" in entry else "缺資料"
    data.attrs["stock_issue"] = ('缺累積量' if total is None else
                                 '核對累積量' if issues.get(minute.date()) == '累積量' else
                                 '缺今日分K' if minute.date() in issues else
                                 '缺比較量' if issues else '')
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
