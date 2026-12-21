"""Visible stock history only. Historical bars never enter the trade evidence queue."""
from datetime import timedelta
from math import isfinite

import pandas as pd

FIELDS = ["Open", "High", "Low", "Close", "Volume"]
HELP = ("補齊中＝背景補抓分 K；待新成交＝訂閱正常但逾30秒無新成交；缺資料＝分 K 或量能仍不完整，暫停新訊號。"
        "量弱＝量能未達門檻；低分＝信心未達設定；待價＝價位或風報空間未符合。"
        "無成交的靜止分鐘在累積量核對一致或券商回傳確認後不視為缺棒；比較日缺棒時優先改用快取內最近兩個完整同時段，仍不足就等待。早盤先看已完成的前三／五分鐘，09:05 起可確認區間內順勢突破。只補分析資料，不補認成交。")

_BLOCKING_HEALTH = frozenset(("補齊中", "缺資料", "待新成交"))
_MAX_ACCUMULATOR_CODES = 200
_CLOCK_SKEW_SECONDS = 2.0
DIAGNOSTICS_V1 = True


def prior_sessions(day, closed, count=2):
    result = []
    guard = 0
    while len(result) < count and guard < 30:
        day -= timedelta(days=1)
        guard += 1
        if not closed(day):
            result.append(day)
    return tuple(reversed(result))


def stock_lookback_days(today, closed, trading_days=4, max_calendar_days=14):
    """Cover enough trading days across weekends/holidays on the initial seed."""
    found = 0
    day = today
    span = 0
    while found < trading_days and span < max_calendar_days:
        day -= timedelta(days=1)
        span += 1
        if not closed(day):
            found += 1
    return max(5, span)


def record_minute_trade(store, code, updated_at, price, volume, total_volume, stream_id=None):
    """Maintain a tiny per-day OHLCV accumulator independent of model_tick_buffers."""
    if store is None or not code or updated_at is None:
        return
    try:
        price_f = float(price)
        vol_f = float(volume)
        total_f = float(total_volume)
        if not all(isfinite(v) and v > 0 for v in (price_f, vol_f, total_f)):
            return
        ts = pd.Timestamp(updated_at)
        if ts.tzinfo is not None:
            ts = ts.tz_convert("Asia/Taipei").tz_localize(None)
    except (TypeError, ValueError, OverflowError):
        return
    if not (540 <= ts.hour * 60 + ts.minute < 810):
        return
    day = ts.date()
    bucket = ts.floor("min")
    acc = store.get(code)
    if acc is None or acc.get("day") != day:
        if code not in store and len(store) >= _MAX_ACCUMULATOR_CODES:
            stale = next((k for k, v in store.items() if v.get("day") != day), None)
            if stale is not None:
                store.pop(stale, None)
            else:
                return
        acc = {
            "day": day,
            "stream_id": stream_id,
            "bars": {},
            "first_total": total_f,
            "last_total": total_f,
            "last_time": ts,
            "contiguous_from_open": (vol_f == total_f),
            "gap_minutes": set() if vol_f == total_f else {bucket},
            "has_gap": (vol_f != total_f),
        }
        store[code] = acc
    else:
        prev_time = acc["last_time"]
        if ts < prev_time:
            return
        prev_total = acc["last_total"]
        if total_f < prev_total:
            return
        same_stream = (stream_id is None or acc.get("stream_id") == stream_id)
        if not same_stream or (total_f - prev_total != vol_f):
            # Mark every minute touched by the discontinuity so callers never treat it as quiet.
            acc["has_gap"] = True
            gap_cur = prev_time.floor("min")
            while gap_cur <= bucket:
                acc["gap_minutes"].add(gap_cur)
                gap_cur += pd.Timedelta(minutes=1)
            acc["stream_id"] = stream_id
        acc["last_total"] = total_f
        acc["last_time"] = ts
    bar = acc["bars"].get(bucket)
    if bar is None:
        acc["bars"][bucket] = [price_f, price_f, price_f, price_f, vol_f]
    else:
        bar[1] = max(bar[1], price_f)
        bar[2] = min(bar[2], price_f)
        bar[3] = price_f
        bar[4] += vol_f


def snapshot_minute_accumulator(acc):
    """Return a shallow immutable copy suitable for reading outside the stream lock."""
    if not acc:
        return None
    return {
        "day": acc.get("day"),
        "stream_id": acc.get("stream_id"),
        "bars": {k: list(v) for k, v in acc.get("bars", {}).items()},
        "first_total": acc.get("first_total"),
        "last_total": acc.get("last_total"),
        "last_time": acc.get("last_time"),
        "contiguous_from_open": bool(acc.get("contiguous_from_open")),
        "gap_minutes": frozenset(acc.get("gap_minutes", ())),
        "has_gap": bool(acc.get("has_gap")),
    }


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


def _day_recent_volume_positive(frame, day, minute):
    minutes = int((minute - (minute.normalize() + pd.Timedelta(hours=9))).total_seconds() // 60)
    if minutes < 5:
        return True
    first = pd.Timestamp(day) + pd.Timedelta(hours=9)
    end = first + pd.Timedelta(minutes=minutes)
    window = frame.loc[(frame.index >= end - pd.Timedelta(minutes=5)) & (frame.index < end), "Volume"]
    return not window.empty and float(window.sum()) > 0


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
        elif day != minute.date() and size and (
                frame.loc[expected, "Volume"].sum() <= 0
                or not _day_recent_volume_positive(frame, day, minute)):
            issues[day] = '比較量'
    if total is not None and frame.loc[start:minute, "Volume"].sum() > total:
        issues[minute.date()] = '累積量'
    return issues


def _today_absent(frame, minute):
    start = minute.normalize() + pd.Timedelta(hours=9)
    minutes = int((minute - start).total_seconds() // 60)
    expected = pd.date_range(start, periods=minutes, freq="min")
    return expected.difference(frame.index)


def _day_has_usable_volume(frame, day, minute):
    first = pd.Timestamp(day) + pd.Timedelta(hours=9)
    minutes = int((minute - (minute.normalize() + pd.Timedelta(hours=9))).total_seconds() // 60)
    size = min(270, minutes + 1)
    if size <= 0:
        return False
    end = first + pd.Timedelta(minutes=size - 1)
    window = frame.loc[(frame.index >= first) & (frame.index <= end), "Volume"]
    return not window.empty and float(window.sum()) > 0 and _day_recent_volume_positive(frame, day, minute)


def comparison_sessions(data, minute, previous, issues, closed, quiet_days=()):
    """Use the newest two complete cached sessions. Accept repair-confirmed quiet days only after checking full ones."""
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
    if quiet_days:
        quiet_set = set(quiet_days)
        for day in reversed(previous):
            if day in valid or day not in quiet_set or closed(day):
                continue
            if _day_has_usable_volume(data, day, minute):
                valid.append(day)
                if len(valid) == 2:
                    return tuple(sorted(valid))
        for stamp in reversed(data.index.normalize().unique()):
            day = stamp.date()
            if day >= previous[0] or day in valid or day not in quiet_set or closed(day):
                continue
            if _day_has_usable_volume(data, day, minute):
                valid.append(day)
                if len(valid) == 2:
                    return tuple(sorted(valid))
    return previous


def merge_repair(current, patch, until, replace_today=False):
    """Only replace completed bars, keeping newer stream minutes and cumulative baseline."""
    if patch.empty:
        return current
    patch = patch.loc[patch.index < until]
    if patch.empty:
        return current
    base = current
    if replace_today:
        day_start = until.normalize() + pd.Timedelta(hours=9)
        today_patch = patch.loc[(patch.index >= day_start) & (patch.index < until)]
        if not today_patch.empty:
            drop_mask = (base.index >= day_start) & (base.index < until)
            base = base.loc[~drop_mask]
    merged = pd.concat([base, patch]).sort_index(kind="stable")
    merged = merged.loc[~merged.index.duplicated(keep="last")].copy()
    merged.attrs = current.attrs.copy()
    # Rebase on corrected bars, not on the pre-disconnect cumulative tick.
    merged.attrs.pop('_stream_cumulative_volume', None)
    return merged


def finalize_completed_minutes(data, minute, acc, total):
    """Update existing completed bars with exact gap-free OHLCV from the minute accumulator on rollover."""
    if not acc or acc.get("day") != minute.date():
        return data
    acc_last_time = acc.get("last_time")
    if acc_last_time is None or acc_last_time < minute:
        return data
    start = minute.normalize() + pd.Timedelta(hours=9)
    bars = acc.get("bars") or {}
    gaps = acc.get("gap_minutes") or frozenset()
    updates = {}
    for bucket, bar in bars.items():
        if not (start <= bucket < minute) or bucket in gaps or bucket not in data.index:
            continue
        bar_f = [float(x) for x in bar]
        existing = [float(data.at[bucket, col]) for col in FIELDS]
        if any(not isfinite(a) or abs(a - b) > 1e-9 for a, b in zip(existing, bar_f)):
            updates[bucket] = bar_f
    if not updates:
        return data
    patch = pd.DataFrame.from_dict(updates, orient="index", columns=FIELDS).sort_index()
    candidate = merge_repair(data, patch, minute)
    if total is not None:
        completed_sum = float(candidate.loc[(candidate.index >= start) & (candidate.index < minute), "Volume"].sum())
        if completed_sum > total:
            return data
    return candidate


def _tail_conservation(completed_sum, minute, source, total, acc):
    """Verify exact volume conservation for Case A (same quote) or Case B (newer accumulator)."""
    bars = acc.get("bars") or {}
    gaps = acc.get("gap_minutes") or frozenset()
    acc_last_time = acc.get("last_time")
    acc_last_total = acc.get("last_total")
    if acc_last_time == source and acc_last_total == total:
        if minute in gaps:
            return False
        live_bar = bars.get(minute)
        live_vol = float(live_bar[4]) if live_bar else 0.0
        return completed_sum + live_vol == float(total)
    if (acc_last_time is not None and acc_last_time > source
            and acc_last_total is not None and float(acc_last_total) >= float(total)):
        last_min = acc_last_time.floor("min")
        tail_minutes = pd.date_range(minute, last_min, freq="min")
        if any(m in gaps for m in tail_minutes):
            return False
        tail_vol = sum(float(v[4]) for m, v in bars.items() if minute <= m <= last_min)
        return completed_sum + tail_vol == float(acc_last_total)
    return False


def recover_from_minutes(data, source, total, acc):
    """Fill missing completed minutes from the stream accumulator without aborting on quiet minutes."""
    if not acc or total is None:
        return data, set()
    minute = source.floor("min")
    start = minute.normalize() + pd.Timedelta(hours=9)
    if acc.get("day") != source.date():
        return data, set()
    bars = acc.get("bars") or {}
    gaps = acc.get("gap_minutes") or frozenset()
    missing = pd.date_range(start, minute, inclusive="left", freq="min").difference(data.index)
    if not len(missing):
        return data, set()
    # Only patch minutes strictly before `minute` when the accumulator itself has no gap there.
    rows = {}
    quiet = set()
    for bucket in missing:
        if bucket in gaps:
            continue
        if bucket in bars:
            rows[bucket] = list(bars[bucket])
        elif acc.get("contiguous_from_open"):
            quiet.add(bucket)
    if not rows and not quiet:
        return data, set()
    candidate = data
    if rows:
        patch = pd.DataFrame.from_dict(rows, orient="index", columns=FIELDS).sort_index()
        candidate = merge_repair(data, patch, minute)
    completed_sum = float(candidate.loc[(candidate.index >= start) & (candidate.index < minute), "Volume"].sum())
    if completed_sum > total:
        return data, set()
    if _tail_conservation(completed_sum, minute, source, total, acc):
        quiet.update(bucket for bucket in missing if bucket not in bars and bucket not in gaps)
        return candidate, quiet
    return data, set()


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


def _quiet_proof_for_today(data, minute, total, acc, confirmed_quiet):
    """Determine whether absent completed minutes today are proven zero-trade minutes."""
    absent = _today_absent(data, minute)
    if not len(absent):
        return True
    start = minute.normalize() + pd.Timedelta(hours=9)
    completed_sum = float(data.loc[(data.index >= start) & (data.index < minute), "Volume"].sum())
    if total is not None and completed_sum == total:
        # Zero unaccounted volume across the entire session so far.
        return True
    if acc and acc.get("day") == minute.date() and total is not None:
        gaps = acc.get("gap_minutes") or frozenset()
        if not any(bucket in gaps for bucket in absent):
            acc_last_time = acc.get("last_time")
            acc_last_total = acc.get("last_total")
            if acc_last_total == total and minute not in gaps:
                live_bar = (acc.get("bars") or {}).get(minute)
                live_vol = float(live_bar[4]) if live_bar else 0.0
                if completed_sum + live_vol == total:
                    return True
            elif (acc_last_time is not None and acc_last_time >= minute
                  and acc_last_total is not None and float(acc_last_total) >= float(total)):
                last_min = acc_last_time.floor("min")
                tail_minutes = pd.date_range(minute, last_min, freq="min")
                if not any(bucket in gaps for bucket in tail_minutes):
                    tail_vol = sum(float(v[4]) for m, v in (acc.get("bars") or {}).items()
                                   if minute <= m <= last_min)
                    if completed_sum + tail_vol == float(acc_last_total):
                        return True
    if confirmed_quiet and all(bucket in confirmed_quiet for bucket in absent) and (total is None or completed_sum <= total):
        return True
    return False


def update(entry, quote, now, closed, pool, fetch, overlay, monotonic, report,
           tick_snapshot=None, minute_snapshot=None, record_diag=None):
    """Called under this contract's lock. The history pool owns all network I/O."""
    def _emit(event, **fields):
        if callable(record_diag):
            record_diag(event, **fields)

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
    age = (stamp - source).total_seconds()
    if not -_CLOCK_SKEW_SECONDS <= age <= 30:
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
    try:
        total = float(total) if total is not None and isfinite(float(total)) and float(total) > 0 else None
    except (TypeError, ValueError):
        total = None
    pending = entry.get("repair")
    if pending is not None and pending.done():
        entry.pop("repair")
        repair_dates = entry.pop("repair_dates", ())
        until = entry.get("until", minute)
        wait_ms = max(0.0, (monotonic - entry.pop("repair_submitted_at", monotonic)) * 1000.0)
        try:
            patch = pending.result()
            had_today = minute.date() in repair_dates
            if not patch.empty:
                if had_today:
                    day_start = until.normalize() + pd.Timedelta(hours=9)
                    patch_today_sum = float(patch.loc[(patch.index >= day_start) & (patch.index < until), "Volume"].sum())
                    replace_today = total is None or patch_today_sum <= total
                    data = merge_repair(data, patch, until, replace_today=replace_today)
                    # Record authoritative broker-confirmed quiet minutes strictly before `until`.
                    if replace_today:
                        confirmed = set(entry.get("confirmed_quiet") or ())
                        expected = pd.date_range(day_start, until, inclusive="left", freq="min")
                        patch_today = patch.loc[(patch.index >= day_start) & (patch.index < until)]
                        if not patch_today.empty:
                            confirmed.update(expected.difference(patch_today.index))
                            confirmed.difference_update(patch_today.index)
                        entry["confirmed_quiet"] = frozenset(confirmed)
                    # Drop stale live overlay bar at/after `until` if it inflates volume above total.
                    if total is not None and float(data.loc[day_start:minute, "Volume"].sum()) > total:
                        data = data.loc[~((data.index >= until) & (data.index <= minute))].copy()
                        data.attrs.pop('_stream_cumulative_volume', None)
                else:
                    data = merge_repair(data, patch, until)
                    confirmed_days = set(entry.get("confirmed_quiet_days") or ())
                    for rday in repair_dates:
                        if rday != minute.date() and _day_has_usable_volume(patch, rday, minute):
                            confirmed_days.add(rday)
                    entry["confirmed_quiet_days"] = frozenset(confirmed_days)
            _emit("repair_done", ok=True, wait_ms=wait_ms)
        except Exception as exc:
            report(exc)
            _emit("repair_done", ok=False, wait_ms=wait_ms)
        entry.pop("checked", None)

    acc = minute_snapshot() if minute_snapshot else None
    start = minute.normalize() + pd.Timedelta(hours=9)
    # Self-heal a stale unfinished-minute overlay bar whose volume pushed sum above total.
    if (total is not None
            and float(data.loc[start:minute, "Volume"].sum()) > total
            and minute in data.index
            and float(data.loc[(data.index >= start) & (data.index < minute), "Volume"].sum()) <= total):
        data = data.loc[data.index != minute].copy()
        data.attrs = entry["data"].attrs.copy()
        data.attrs.pop('_stream_cumulative_volume', None)
        entry.pop("checked", None)

    # Check before overlay: never attribute earlier missing volume to the current minute.
    if entry.get("checked") != minute or entry.get("issues", {}).get(minute.date()) == "累積量":
        if acc is not None:
            finalized = finalize_completed_minutes(data, minute, acc, total)
            if finalized is not data:
                data = finalized
        issues = audit(data, minute, entry["previous"], total)
        confirmed_quiet = entry.get("confirmed_quiet") or frozenset()
        quiet_cleared = False
        if minute.date() in issues and issues[minute.date()] != "累積量":
            if tick_snapshot and entry.get('replay_minute') != minute:
                entry['replay_minute'] = minute
                repaired = recover_minutes(data, source, total, tick_snapshot())
                if repaired is not data:
                    data = repaired
                    issues = audit(data, minute, entry['previous'], total)
            if minute.date() in issues and issues[minute.date()] != "累積量" and acc is not None:
                repaired, quiet_from_acc = recover_from_minutes(data, source, total, acc)
                if quiet_from_acc:
                    confirmed_quiet = frozenset(confirmed_quiet | quiet_from_acc)
                    entry["confirmed_quiet"] = confirmed_quiet
                if repaired is not data:
                    data = repaired
                    issues = audit(data, minute, entry['previous'], total)
                    _emit("acc_recovery")
            if minute.date() in issues and issues[minute.date()] != "累積量":
                if _quiet_proof_for_today(data, minute, total, acc, confirmed_quiet):
                    issues.pop(minute.date(), None)
                    data.attrs["quiet_today"] = True
                    quiet_cleared = True
                else:
                    data.attrs.pop("quiet_today", None)
        else:
            data.attrs.pop("quiet_today", None)
        confirmed_quiet_days = entry.get("confirmed_quiet_days") or frozenset()
        selected = comparison_sessions(
            data, minute, entry["previous"], issues, closed, quiet_days=confirmed_quiet_days
        )
        if selected != entry["previous"]:
            issues = {day: value for day, value in issues.items() if day == minute.date()}
        elif confirmed_quiet_days:
            for day in list(issues):
                if day != minute.date() and day in confirmed_quiet_days and _day_has_usable_volume(data, day, minute):
                    issues.pop(day, None)
                    quiet_cleared = True
        if quiet_cleared and entry.get("last_diag_quiet") != minute:
            entry["last_diag_quiet"] = minute
            _emit("quiet_confirmed")
        entry.update(checked=minute, issues=issues, selected=selected)
    data.attrs['comparison_sessions'] = entry['selected']
    confirmed_quiet_now = entry.get("confirmed_quiet") or frozenset()
    if confirmed_quiet_now:
        data.attrs['quiet_today'] = bool(_today_absent(data, minute).isin(confirmed_quiet_now).any())
    issues = entry["issues"]
    if minute.date() not in issues and total is not None:
        displayed = overlay(data, quote, "1m")
        if displayed.loc[minute.normalize():minute, "Volume"].sum() != total:
            issues[minute.date()] = "累積量"
        else:
            data = displayed
    if not issues:
        # Clear per-incident retry counts once healthy so a later distinct gap can repair.
        entry.pop("attempts", None)
    elif "repair" not in entry and monotonic >= entry.get("retry", 0):
        # At most two attempts for the same gap incident; session cap bounds total broker requests.
        # Today's missing candles must not be starved by retries for baseline volume.
        has_today = minute.date() in issues
        dates = [minute.date()] if has_today else sorted(issues)
        if has_today and issues[minute.date()] != "累積量":
            absent_today = _today_absent(data, minute)
            first_gap = absent_today[0] if len(absent_today) else None
            key = (minute.date(), issues[minute.date()], first_gap)
        else:
            key = tuple((d, issues[d]) for d in dates)
        attempts = entry.setdefault("attempts", {})
        session_repairs = entry.get("session_repairs", 0)
        budget = 8 if has_today else 2
        if attempts.get(key, 0) < 2 and session_repairs < budget:
            entry["until"] = minute
            entry["repair_dates"] = tuple(dates)
            entry["repair_submitted_at"] = monotonic
            entry["repair"] = pool.submit(fetch, min(dates), max(dates))
            attempts[key] = attempts.get(key, 0) + 1
            entry["session_repairs"] = session_repairs + 1
            entry["retry"] = monotonic + 60
            _emit("repair_submitted")
    reason = ""
    if issues or total is None:
        reason = "補齊中" if "repair" in entry else "缺資料"
    stock_issue = ('缺累積量' if total is None else
                   '核對累積量' if issues.get(minute.date()) == '累積量' else
                   '缺今日分K' if minute.date() in issues else
                   '缺比較量' if issues else '')
    if stock_issue:
        if entry.get("last_diag_issue") != (minute, stock_issue):
            entry["last_diag_issue"] = (minute, stock_issue)
            _emit("issue", label=stock_issue)
    else:
        entry.pop("last_diag_issue", None)
    data.attrs["stock_issue"] = stock_issue
    data.attrs["stock_health"] = reason
    return data


def hint(missing):
    labels = {'價位': '待價', '分數': '低分', '量': '量弱'}
    return '、'.join(labels.get(item, '缺' + item) for item in missing[:2])


def ready(row):
    if str(row.get('_daytrade_health', '')) in _BLOCKING_HEALTH:
        return False
    try:
        if not isfinite(float(row.get('_daytrade_volume_ratio'))):
            return False
        stamp = pd.Timestamp(row.get('_daytrade_data_time'))
        return not pd.isna(stamp) and (stamp.hour * 60 + stamp.minute < 555
                                      or isfinite(float(row.get('_daytrade_recent_volume_ratio'))))
    except (ValueError, TypeError):
        return False
