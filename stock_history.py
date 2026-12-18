"""Visible stock history only. Historical bars never enter the trade evidence queue."""
from datetime import timedelta
from math import isfinite

import pandas as pd

FIELDS = ["Open", "High", "Low", "Close", "Volume"]
HELP = ("補齊中＝背景補抓分 K；缺資料＝分 K 或量能仍不完整，暫停新訊號。"
        "歷史量比待補＝保留當日行情、VWAP 與開盤區間，但不放行依賴未驗證量比的新進場。"
        "量弱＝量能未達門檻；低分＝信心未達設定；待價＝價位或風報空間未符合。"
        "只補分析資料，不補認成交。")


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


def repair_from_opening_ticks(frame, day, raw):
    """Use regular broker trades only if overlap agrees with two original minute bars."""
    if frame.empty or raw is None:
        return frame
    start = pd.Timestamp(day) + pd.Timedelta(hours=9)
    stop = start + pd.Timedelta(minutes=20)
    columns = {key: getattr(raw, key, ()) for key in ('ts', 'close', 'volume')}
    if any(column is None for column in columns.values()):
        return frame
    if len({len(column) for column in columns.values()}) != 1:
        return frame
    ticks = pd.DataFrame(columns)
    if ticks.empty:
        return frame
    stamp = pd.to_datetime(ticks['ts'], errors='coerce')
    if stamp.dt.tz is not None:
        stamp = stamp.dt.tz_convert('Asia/Taipei').dt.tz_localize(None)
    if stamp.isna().any():
        return frame
    # Broker clients can return either local wall time or a UTC epoch.
    if not ((stamp >= start) & (stamp < stop)).any():
        stamp = stamp + pd.Timedelta(hours=8)
    if not ((stamp >= start) & (stamp <= stop)).all():
        return frame
    ticks['ts'] = stamp
    ticks = ticks.loc[ticks.ts < stop]
    ticks[['close', 'volume']] = ticks[['close', 'volume']].apply(pd.to_numeric, errors='coerce')
    if (ticks[['close', 'volume']].isna().any().any()
            or ticks[['close', 'volume']].isin([float('inf'), -float('inf')]).any().any()
            or (ticks[['close', 'volume']] <= 0).any().any()
            or (ticks['volume'] % 1 != 0).any() or ticks.duplicated().any()):
        return frame
    ticks = ticks.sort_values('ts', kind='stable')
    minute = ticks.set_index('ts').groupby(pd.Grouper(freq='min'))
    prices = minute.close.ohlc().rename(columns=str.capitalize)
    rebuilt = prices.assign(Volume=minute.volume.sum()).dropna()
    anchors = frame.index.intersection(rebuilt.index)
    if len(anchors) < 2 or not (frame.loc[anchors, FIELDS] == rebuilt.loc[anchors, FIELDS]).all().all():
        return frame
    missing = rebuilt.index.difference(frame.index)
    missing = missing[missing < anchors.max()]
    if not len(missing):
        return frame
    patch = rebuilt.loc[missing, FIELDS].copy()
    patch.index = patch.index.astype(frame.index.dtype)
    return pd.concat([frame, patch]).sort_index(kind='stable')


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


DIAGNOSTICS = {'開盤': '開盤分 K 缺漏', '近五分': '近五分 K 缺漏', '分 K': '分 K 缺漏',
               '比較量': '歷史比較量不足', '累積量': '累積量不符'}


def describe_issues(issues):
    return '、'.join(f"{day:%m/%d} {DIAGNOSTICS[issue]}" for day, issue in issues.items())


def collect_repair(entry, data, report):
    pending = entry.get('repair')
    if pending is None or not pending.done():
        return data
    entry.pop('repair')
    try:
        return merge_repair(data, pending.result(), entry['until'])
    except Exception as exc:
        report(exc)
        return data
    finally:
        entry.pop('checked', None)


def request_repair(entry, issues, minute, pool, fetch, monotonic, lane):
    if not issues or 'repair' in entry or monotonic < entry.get('retry_' + lane, 0):
        return
    key = tuple(issues.items())
    attempts = entry.setdefault('attempts_' + lane, {})
    if attempts.get(key, 0) < 2 and sum(attempts.values()) < 4:
        entry['until'] = minute
        entry['repair'] = pool.submit(fetch, min(issues), max(issues))
        attempts[key] = attempts.get(key, 0) + 1
        entry['retry_' + lane] = monotonic + 60


def update(entry, quote, now, closed, pool, fetch, overlay, monotonic, report):
    """Called under this contract's lock. The history pool owns all network I/O."""
    data = entry["data"]
    stamp = pd.Timestamp(now).tz_localize(None)
    minute = stamp.floor("min")
    clock = minute.hour * 60 + minute.minute
    data.attrs.pop('stock_history_diagnostic', None)
    data.attrs.pop('stock_prewarm', None)
    if 525 <= clock < 540:
        if 'previous' not in entry:
            entry['previous'] = prior_sessions(minute.date(), closed)
        data = collect_repair(entry, data, report)
        opening = minute.normalize() + pd.Timedelta(hours=9, minutes=14)
        issues = audit(data, opening, entry['previous'], None)
        issues.pop(minute.date(), None)
        request_repair(entry, issues, minute, pool, fetch, monotonic, 'history')
        data.attrs['stock_prewarm'] = describe_issues(issues) if issues else '開盤分 K 已核對'
        return data
    if not (540 <= clock < 810) or quote is None:
        data.attrs.pop("stock_health", None)
        data.attrs.pop("stock_diagnostic", None)
        return data
    data.attrs['stock_health'] = '缺資料'
    data.attrs['stock_diagnostic'] = '成交時間待確認'
    raw_time = getattr(quote, "updated_at", None)
    if raw_time is None:
        return data
    source = pd.Timestamp(raw_time)
    if source.tzinfo is not None:
        source = source.tz_convert("Asia/Taipei").tz_localize(None)
    age = (stamp - source).total_seconds()
    if not 0 <= age <= 30:
        if age > 30:
            data.attrs['stock_diagnostic'] = '成交報價過期'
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
    data = collect_repair(entry, data, report)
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
    today = {day: issue for day, issue in issues.items() if day == minute.date()}
    history = {day: issue for day, issue in issues.items() if day != minute.date()}
    if today:
        request_repair(entry, today, minute, pool, fetch, monotonic, 'today')
    else:
        request_repair(entry, history, minute, pool, fetch, monotonic, 'history')
    data.attrs['stock_health'] = ('補齊中' if 'repair' in entry else '缺資料') if today or total is None else ''
    data.attrs['stock_diagnostic'] = '、'.join(filter(None, (
        describe_issues(today), '缺累積成交量' if total is None else '')))
    data.attrs['stock_history_diagnostic'] = describe_issues(history)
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
