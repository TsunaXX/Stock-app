"""Stock day trades only. No IO, clocks or mutable state."""

from math import isfinite


def enabled(row):
    return (
        row.get("市場") == "股票"
        and row.get("策略") == "當沖"
        and any(tag in str(row.get("策略版本", "")) for tag in ("-sd2-", "-sd3-", "-sd4-", "-sd5-", "-sd6-", "-sd7-", "-sd8-", "-sd9-"))
    )


def adaptive_exit(row):
    return enabled(row) and ("-sd3-" in str(row.get("策略版本", "")) or sd4(row))


PLAN_LIFETIME_SECONDS = 12 * 60
FAILED_EXITS = ("停損", "突破未守穩", "假突破快砍", "動能反轉")

# SD9 parameters (2026-12-30 intraday review: early leaders, anti-chase, anti-whipsaw)
SD9_EARLY_START = "09:05"
SD9_STANDARD_START = "09:10"
SD9_EARLY_MIN_VOL_RATIO = 0.85
SD9_EARLY_MIN_RECENT_VOL_RATIO = 1.20
SD9_EARLY_MIN_SESSION_EXT_ATR = 0.20
SD9_LIMIT_HEADROOM_MIN_PCT = 0.015
SD9_LIMIT_HEADROOM_MIN_TICKS = 3
SD9_LIMIT_HEADROOM_MIN_R = 1.25
SD9_WHIPSAW_VWAP_BUFFER_TICKS = 2
SD9_WHIPSAW_VWAP_BUFFER_PCT = 0.002
SD9_WHIPSAW_SOFT_R = 0.40
SD9_WHIPSAW_HARD_CAP_R = 0.65
SD9_REENTRY_VOL_RATIO_MIN = 1.15
SD9_REENTRY_COOLDOWN_SECONDS = 90
SD9_REENTRY_HARD_STOP_COOLDOWN_SECONDS = 180
SD9_REENTRY_REPEAT_COOLDOWN_SECONDS = 300
SD9_MAX_DAILY_REENTRIES = 2


def sd4(row):
    return enabled(row) and ("-sd4-" in str(row.get("策略版本", "")) or sd5(row))


def sd5(row):
    return enabled(row) and ("-sd5-" in str(row.get("策略版本", "")) or sd6(row))


def sd6(row):
    return enabled(row) and ("-sd6-" in str(row.get("策略版本", "")) or sd7(row))


def sd7(row):
    return enabled(row) and ("-sd7-" in str(row.get("策略版本", "")) or sd8(row))


def sd8(row):
    return enabled(row) and ("-sd8-" in str(row.get("策略版本", "")) or sd9(row))


def sd9(row):
    return enabled(row) and "-sd9-" in str(row.get("策略版本", ""))


def awaiting_auction(row, last, now):
    # Delay only the watchdog. Actual fills must still pass auction_bridge.
    if (row.get("市場") != "股票" or row.get("策略") != "當沖"
            or row.get("狀態") != "模擬持倉" or row.get("資料缺口")
            or not row.get("串流識別") or row.get("最後序號") is None
            or row.get("交易日") != now.date().isoformat()):
        return False
    close = now.replace(hour=13, minute=30, second=0, microsecond=0)
    return -300 <= (now - close).total_seconds() <= 30 and auction_bridge(last, close)


def fill_context(row, quote, sign, price, clock):
    indicators = quote.get("指標快照") or {}
    volume = indicators.get("近5分量比")
    bias = str(quote.get("市場環境") or row.get("市場環境"))
    aligned = ("多" if sign > 0 else "空") in bias
    adverse = ("空" if sign > 0 else "多") in bias
    strong = aligned and volume is not None and volume >= 1.5
    threshold = .5 if adverse or clock >= "12:30" else .65 if strong else .55
    vwap = indicators.get("VWAP")
    extended = (vwap and vwap > 0 and sign * (price - vwap) / vwap >= .03
                and volume is not None and volume < .8)
    return {"保本門檻R": threshold, "成交時指標": dict(indicators),
            "成交市場環境": bias, "進場提醒": "量弱遠離均價，留意回測" if extended else ""}


def weakness(row, quote, ts, entered, sign, price, decision):
    if entered is None or row.get("資料缺口") or ts.date() != entered.date():
        return ""
    seconds = (ts - entered).total_seconds()
    peak = row["MFE(R)"]
    is_sd9 = sd9(row)
    if sd6(row) and seconds >= 120:
        entry_ref = row.get("模擬進場價") or row["進場價"]
        risk = row.get("初始風險") or abs(entry_ref - row["停損價"])
        adverse = sign * (entry_ref - price)
        if is_sd9 and peak < 0.25 and risk > 0 and adverse >= SD9_WHIPSAW_HARD_CAP_R * risk:
            row.pop("快砍序號", None)
            row.pop("未守穩序號", None)
            return "假突破快砍" if seconds < 300 or peak < 0.15 else "突破未守穩"
        prev = row.pop("快砍序號", None)
        seq, stream = quote.get("序號"), quote.get("串流識別")
        if peak < 0.15 and risk > 0 and adverse >= 0.55 * risk and seq is not None and stream:
            if prev == [stream, seq - 1]:
                return "假突破快砍"
            row["快砍序號"] = [stream, seq]
    if seconds < 180:
        return ""
    if peak < .15:
        row.setdefault("動能偏弱時間", ts.isoformat())
    if seconds < 300 or sign * (price - row["進場價"]) >= 0:
        if is_sd9 and sign * (price - row["進場價"]) >= 0:
            row.pop("未守穩序號", None)
        return ""
    if peak < .25:
        pullback_kinds = ("盤中回測型", "假突破反轉型", "回測支撐／壓力型") if sd8(row) else ("盤中回測型", "假突破反轉型")
        if sd7(row) and row.get("策略類型") in pullback_kinds:
            entry_ref = row.get("模擬進場價") or row["進場價"]
            risk = row.get("初始風險") or abs(entry_ref - row["停損價"])
            adverse = sign * (entry_ref - price)
            vwap = (quote.get("指標快照") or {}).get("VWAP")
            if is_sd9:
                prev_wb = row.pop("未守穩序號", None)
                tick = _num(row, "跳動點") or 0.0
                if vwap and vwap > 0:
                    raw_buf = max(SD9_WHIPSAW_VWAP_BUFFER_TICKS * tick, vwap * SD9_WHIPSAW_VWAP_BUFFER_PCT)
                    vwap_buf = min(raw_buf, 0.20 * risk) if risk > 0 else raw_buf
                    lost_vwap = sign * (vwap - price) >= vwap_buf - 1e-9
                else:
                    lost_vwap = False
                adverse_soft = bool(risk > 0 and adverse >= SD9_WHIPSAW_SOFT_R * risk - 1e-9)
                if lost_vwap or adverse_soft:
                    seq, stream = quote.get("序號"), quote.get("串流識別")
                    if seq is not None and stream:
                        if prev_wb == [stream, seq - 1]:
                            return "突破未守穩"
                        row["未守穩序號"] = [stream, seq]
                        return ""
                    return "突破未守穩"
                return ""
            lost_vwap = bool(vwap and vwap > 0 and sign * (price - vwap) < 0)
            if (risk > 0 and adverse >= 0.35 * risk) or lost_vwap:
                return "突破未守穩"
            return ""
        return "突破未守穩"
    if seconds >= 600 and peak < .30 and decision and 0 <= (ts - decision).total_seconds() <= 30:
        data = quote.get("指標快照") or {}
        if any(level and level > 0 and sign * (price - level) < 0
               for level in (data.get("VWAP"), data.get("均線"))):
            return "動能反轉"
    return ""


def floor_distance(peak, risk, cost, threshold=.65, *, staged_v6=False, staged_v7=False):
    if staged_v7:
        if peak < 0.45 * risk:
            return None
        if peak < threshold * risk:
            return -0.45 * risk
        if peak < 0.70 * risk:
            return cost
        if peak < 0.85 * risk:
            return max(cost, 0.20 * risk)
        if peak < 1.15 * risk:
            return max(cost, 0.40 * risk)
        if peak < 1.45 * risk:
            return max(cost, 0.70 * risk)
        return max(cost, 0.70 * risk, peak - 0.45 * risk)
    if staged_v6:
        if peak < 0.45 * risk:
            return None
        if peak < threshold * risk:
            return -0.45 * risk
        if peak < 0.85 * risk:
            return cost
        if peak < 1.15 * risk:
            return max(cost, 0.40 * risk)
        if peak < 1.45 * risk:
            return max(cost, 0.70 * risk)
        return max(cost, 0.70 * risk, peak - 0.45 * risk)
    if peak < threshold * risk:
        return -0.5 * risk
    if peak < risk:
        return cost
    return max(cost, 0.3 * risk, peak - 0.7 * risk if peak >= 1.3 * risk else 0)


def auction_bridge(previous, current):
    if previous is None or previous.date() != current.date():
        return False
    auction = current.replace(hour=13, minute=30, second=0, microsecond=0)
    return (
        300 < (auction - previous).total_seconds() <= 330
        and 0 <= (current - auction).total_seconds() <= 30
    )


def evidence(row, sign):
    def read(key):
        try:
            value = float(row.get("_daytrade_" + key))
            return value if isfinite(value) else None
        except (TypeError, ValueError):
            return None

    first, second, price = map(read, ("completed_first", "completed_second", "close"))
    edge = read("first_high" if sign > 0 else "first_low")
    test = read("second_low" if sign > 0 else "second_high")
    vwap = read("vwap")
    recent = read("recent_volume_ratio") or 0
    volume = read("volume_ratio") or 0
    result = {"急勢": False, "回測守穩": False, "新突破": False}
    if (
        None in (first, second, price, edge, test, vwap)
        or min(first, second, price, edge, test, vwap) <= 0
    ):
        return result
    trend = (
        sign * (first - vwap) > 0
        and sign * (second - first) > 0
        and sign * (price - second) > 0
    )
    breakout = trend and sign * (price - edge) > 0
    local_edge = read("completed_high" if sign > 0 else "completed_low")
    # A pullback through the previous close followed by a directional recovery.
    held = trend and sign * (test - first) <= 0 and sign * (test - vwap) >= 0
    return {
        "急勢": breakout and (recent >= 1.5 or (not recent and volume >= 1.5)),
        "回測守穩": held,
        "新突破": breakout,
        "兩分突破": bool(breakout and local_edge and sign * (price - local_edge) > 0),
        "兩分動能": abs(price - first) if trend else 0.0,
    }


def wait_reason(clock, evidence, stretch, against, distance, minutes):
    if clock >= "13:25":
        return "收盤集合競價"
    fast = evidence["急勢"]
    held = evidence["回測守穩"]
    if clock >= "13:15" and not fast:
        return "尾盤等順勢放量突破"
    if stretch > 0.6 and not (held or fast):
        return "遠離均價，等回測或放量突破"
    if stretch > 0.35 and against and not (held or fast or evidence["新突破"]):
        return "逆均線，等守價"
    if clock >= "12:30" and distance and not fast:
        pace = evidence.get("兩分動能", 0)
        if clock >= "13:00" and not (held or evidence["新突破"]):
            return "尾盤等新結構"
        if distance > pace * minutes / 2 and not held:
            return "尾盤目標空間待確認"
    return ""


def retry_reason(previous, candidate, evidence, elapsed, *, daily_reentries=None):
    if sd9(previous):
        if previous.get("出場原因") not in FAILED_EXITS:
            return ""
        if daily_reentries is not None:
            reentry_count = int(daily_reentries)
        elif previous.get("當日重入次數") is not None:
            reentry_count = int(previous["當日重入次數"])
        else:
            reentry_count = max(0, int(previous.get("進場次數", 1) or 1) - 1)
        if reentry_count >= SD9_MAX_DAILY_REENTRIES:
            return "當日已達重入上限（最多2次）"
        exit_reason = previous.get("出場原因")
        whipsaw_exit = exit_reason in ("突破未守穩", "假突破快砍")
        old = abs(previous["進場價"] - previous["停損價"])
        wider = old > 0 and abs(candidate["進場價"] - candidate["停損價"]) > 1.5 * old
        repeated = previous.get("連續停損", 0) >= 1
        recent_vol = evidence.get("近5分量比") or 0
        vol_recovered = recent_vol >= SD9_REENTRY_VOL_RATIO_MIN
        if repeated:
            cooldown = SD9_REENTRY_REPEAT_COOLDOWN_SECONDS
        elif whipsaw_exit and vol_recovered:
            cooldown = SD9_REENTRY_COOLDOWN_SECONDS
        else:
            cooldown = SD9_REENTRY_HARD_STOP_COOLDOWN_SECONDS
        sign = 1 if previous["方向"] == "多頭" else -1
        vwap = evidence.get("VWAP")
        reclaimed_vwap = bool(vwap and vwap > 0 and sign * (candidate["進場價"] - vwap) > 0)
        prev_anchor = previous.get("模擬進場價") or previous.get("進場價")
        reclaimed_anchor = bool(prev_anchor and prev_anchor > 0 and sign * (candidate["進場價"] - prev_anchor) >= 0)
        structure_ok = bool(evidence.get("回測守穩") or evidence.get("急勢"))
        if (
            elapsed < cooldown
            or not reclaimed_vwap
            or not evidence.get("兩分突破")
            or not vol_recovered
            or ((repeated or wider) and not structure_ok)
            or (whipsaw_exit and not repeated and not (reclaimed_anchor or structure_ok))
        ):
            return "洗盤後等量價收復" if (whipsaw_exit and not repeated) else "失敗後等量價重啟"
        return ""
    if sd7(previous):
        if previous.get("出場原因") not in FAILED_EXITS:
            return ""
        old = abs(previous["進場價"] - previous["停損價"])
        wider = abs(candidate["進場價"] - candidate["停損價"]) > 1.5 * old
        repeated = previous.get("連續停損", 0) >= 1
        cooldown = 300 if repeated else 180
        sign = 1 if previous["方向"] == "多頭" else -1
        vwap = evidence.get("VWAP")
        if (elapsed < cooldown or not vwap or sign * (candidate["進場價"] - vwap) <= 0
                or not evidence.get("兩分突破") or (evidence.get("近5分量比") or 0) < 1
                or ((repeated or wider) and not (evidence.get("回測守穩") or evidence.get("急勢")))):
            return "失敗後等量價重啟"
        return ""
    if previous.get("出場原因") != "停損":
        return ""
    same = all(
        previous.get(k) == candidate.get(k) for k in ("進場價", "停損價", "目標價")
    )
    old = abs(previous["進場價"] - previous["停損價"])
    wider = abs(candidate["進場價"] - candidate["停損價"]) > 1.5 * old
    repeated = previous.get("連續停損", 0) >= 1
    if sd4(previous):
        # SD5 allows previously completed bars for context. The new quote/permission
        # must still postdate the exit and break the two-bar range.
        cooldown = 60 if sd5(previous) else 180
        sign = 1 if previous["方向"] == "多頭" else -1
        vwap = evidence.get("VWAP")
        if (elapsed < cooldown or not vwap or sign * (candidate["進場價"] - vwap) <= 0
                or not evidence.get("兩分突破") or (evidence.get("近5分量比") or 0) < 1
                or ((repeated or wider) and not (evidence.get("回測守穩") or evidence.get("急勢")))):
            return "停損後等量價重啟"
        return ""
    if not (same or wider or repeated):
        return ""
    # Both completed one-minute bars must begin after the exit.
    if elapsed < 180 or not (
        evidence.get("回測守穩")
        or evidence.get("急勢")
        or (not repeated and not wider and evidence.get("新突破"))
    ):
        return "停損後等新結構"
    return ""


def _num(row, key):
    try:
        value = float(row.get(key))
        return value if isfinite(value) and value > 0 else None
    except (TypeError, ValueError):
        return None


def limit_chase_blocked(row, direction, entry, stop=None, tick_fn=None, *, close=None):
    """Return a non-empty reason string when an SD9 entry is too close to daily limit-up/down."""
    if direction not in ("多頭", "空頭") or entry is None or not isfinite(entry) or entry <= 0:
        return ""
    limit_up = _num(row, "_交易日漲停價") or _num(row, "當日漲停價")
    limit_down = _num(row, "_交易日跌停價") or _num(row, "當日跌停價")
    if None in (limit_up, limit_down) or limit_down >= limit_up:
        return ""
    side = 1 if direction == "多頭" else -1
    limit = limit_up if side > 0 else limit_down
    ref_price = float(entry)
    if close is not None and isfinite(close) and close > 0:
        ref_price = max(ref_price, float(close)) if side > 0 else min(ref_price, float(close))
    headroom = side * (limit - ref_price)
    label = "漲停" if side > 0 else "跌停"
    action = "不追價" if side > 0 else "不追殺"
    if headroom <= 0:
        return f"已觸{label}，{action}"
    tick = tick_fn(ref_price) if tick_fn is not None else 0.0
    if tick > 0 and headroom < SD9_LIMIT_HEADROOM_MIN_TICKS * tick - 1e-9:
        return f"接近{label}，{action}"
    if headroom / ref_price < SD9_LIMIT_HEADROOM_MIN_PCT - 1e-9:
        return f"接近{label}，{action}"
    risk = abs(float(entry) - float(stop)) if stop is not None and isfinite(stop) else None
    if risk is not None and risk > 0 and headroom < SD9_LIMIT_HEADROOM_MIN_R * risk - 1e-9:
        return f"距{label}空間不足，{action}"
    return ""


def pullback_setup(row, direction, move, rounded, tick_fn, *, sd9=False):
    """VWAP/structure pullback-reclaim entry without chasing session extremes."""
    if direction not in ("多頭", "空頭"):
        return None
    clock = str(row.get("_daytrade_data_time") or "")[11:16]
    start_clock = SD9_EARLY_START if sd9 else SD9_STANDARD_START
    if (
        not (start_clock <= clock < "13:15")
        or row.get("_daytrade_open_confirmed") != True
        or row.get("_daytrade_adaptive") != True
        or bool(row.get("_data_stale", False))
    ):
        return None
    is_early_open = bool(sd9 and SD9_EARLY_START <= clock < SD9_STANDARD_START)
    guard_ready = row.get("_daytrade_guard_ready") == True
    guard_pb = row.get("_daytrade_guard_pullback_zone") == True
    guard_reason = str(row.get("_daytrade_guard_reason") or "")
    max_crosses = 1 if is_early_open else 2
    if (
        not (guard_ready or guard_pb)
        or (row.get("_daytrade_guard_crosses") or 0) > max_crosses
        or "反覆穿越" in guard_reason
        or "斜率反向" in guard_reason
    ):
        return None
    close = _num(row, "_daytrade_close")
    vwap = _num(row, "_daytrade_vwap")
    open_p = _num(row, "_daytrade_open")
    atr = _num(row, "_risk_atr14")
    session_high = _num(row, "_daytrade_session_high")
    session_low = _num(row, "_daytrade_session_low")
    pb_low = _num(row, "_daytrade_pullback_low")
    pb_high = _num(row, "_daytrade_pullback_high")
    last_high = _num(row, "_daytrade_last_bar_high")
    last_low = _num(row, "_daytrade_last_bar_low")
    last_close = _num(row, "_daytrade_last_bar_close")
    prev_close = _num(row, "_daytrade_prev_bar_close")
    limit_up = _num(row, "_交易日漲停價") or _num(row, "當日漲停價")
    limit_down = _num(row, "_交易日跌停價") or _num(row, "當日跌停價")
    if (
        None in (
            close, vwap, open_p, atr, session_high, session_low,
            pb_low, pb_high, last_high, last_low, last_close, prev_close,
            limit_up, limit_down,
        )
        or limit_down >= limit_up
    ):
        return None
    side = 1 if direction == "多頭" else -1
    tick = tick_fn(close)
    session_extreme = session_high if side > 0 else session_low
    min_session_ext = max(3 * tick, SD9_EARLY_MIN_SESSION_EXT_ATR * atr) if is_early_open else max(2 * tick, 0.15 * atr)
    if side * (session_extreme - open_p) <= 0 or side * (session_extreme - vwap) < min_session_ext:
        return None
    if side * (session_extreme - close) < tick:
        return None
    pullback_extreme = pb_low if side > 0 else pb_high
    or_edge = _num(row, "_daytrade_or_high" if side > 0 else "_daytrade_or_low")
    touched_vwap = side * (pullback_extreme - vwap) <= max(3 * tick, 0.25 * atr)
    touched_or = (
        or_edge is not None
        and side * (session_extreme - or_edge) > 0
        and side * (pullback_extreme - or_edge) <= max(2 * tick, 0.15 * atr)
    )
    if not (touched_vwap or touched_or):
        return None
    if side * (pullback_extreme - vwap) < -max(2 * tick, 0.25 * atr):
        return None
    max_vwap_dist = max(3 * tick, min(0.25 * atr, 0.015 * vwap))
    min_vwap_dist = 0.0 if is_early_open else -max(tick, 0.10 * atr)
    if is_early_open:
        if side * (close - vwap) <= 0 or side * (close - vwap) > max_vwap_dist:
            return None
    elif not (min_vwap_dist <= side * (close - vwap) <= max_vwap_dist):
        return None
    ma5 = _num(row, "_ma5")
    if ma5 is not None and -side * (close - ma5) >= 0.05 * ma5:
        return None
    if side * (close - pullback_extreme) < tick:
        return None
    if side * (last_close - vwap) < 0 or side * (last_close - pullback_extreme) < tick:
        return None
    if is_early_open:
        if side * (close - last_close) <= 0:
            return None
    elif not (side * (close - last_close) > 0 or side * (last_close - prev_close) > 0):
        return None
    vol = _num(row, "_daytrade_volume_ratio")
    recent = _num(row, "_daytrade_recent_volume_ratio")
    adverse = row.get("_stock_market_bias") == ("偏空" if side > 0 else "偏多")
    if adverse:
        if vol is None or vol < 1.5 or recent is None or recent < 1.25:
            return None
    elif is_early_open:
        if vol is None or vol < SD9_EARLY_MIN_VOL_RATIO or recent is None or recent < SD9_EARLY_MIN_RECENT_VOL_RATIO:
            return None
    elif (vol is not None and vol < 0.45) or not ((vol is not None and vol >= 0.55) or (recent is not None and recent >= 0.85)):
        return None
    anchor = last_high if side > 0 else last_low
    entry = move(anchor, side)
    max_entry_vwap_dist = max(4 * tick, min(0.30 * atr, 0.015 * vwap))
    if side * (entry - vwap) > max_entry_vwap_dist + 1e-9:
        return None
    if ma5 is not None and -side * (entry - ma5) >= 0.05 * ma5:
        return None
    if side * (close - entry) < 0 and ((recent is not None and recent < 0.90) or (recent is None and (vol is None or vol < 1.0))):
        return None
    raw_stop = move(min(pullback_extreme, vwap) if side > 0 else max(pullback_extreme, vwap), -side)
    raw_risk = side * (entry - raw_stop)
    min_risk = max(3 * tick, 0.18 * atr)
    max_risk = 0.65 * atr
    if raw_risk < min_risk:
        stop = rounded(entry - side * min_risk)
    elif raw_risk > max_risk:
        return None
    else:
        stop = rounded(raw_stop)
    risk = side * (entry - stop)
    if (
        risk <= 0
        or not (limit_down <= min(entry, stop) < max(entry, stop) <= limit_up)
        or side * (close - stop) <= 0
    ):
        return None
    if sd9 and limit_chase_blocked(row, direction, entry, stop, tick_fn, close=close):
        return None
    if side * (entry - close) > max(2 * tick, 0.30 * atr) or side * (close - entry) > 0.25 * risk + 1e-9:
        return None
    target = rounded(min(limit_up, max(limit_down, entry + side * risk * 1.6)))
    if side * (target - entry) / risk < 1.25 - 1e-9:
        return None
    result = {
        "kind": "盤中回測型",
        "label": "VWAP回測轉折",
        "anchor": anchor,
        "entry": entry,
        "stop": stop,
        "target": target,
        "pullback_entry": True,
    }
    if sd9:
        result["early_open"] = is_early_open
    return result


def orb_failure_setup(row, direction, move, rounded, tick_fn, *, sd9=False):
    """Opening-range failed-breakout reversal once price re-enters range across VWAP."""
    if direction not in ("多頭", "空頭"):
        return None
    clock = str(row.get("_daytrade_data_time") or "")[11:16]
    if (
        not ("09:15" <= clock < "12:30")
        or row.get("_daytrade_phase") != "開盤區間完成"
        or row.get("_daytrade_open_confirmed") != True
        or row.get("_daytrade_adaptive") != True
        or bool(row.get("_data_stale", False))
        or row.get("_daytrade_guard_ready") != True
        or str(row.get("_daytrade_guard_reason") or "")
    ):
        return None
    side = 1 if direction == "多頭" else -1
    if row.get("_stock_market_bias") == ("偏空" if side > 0 else "偏多"):
        return None
    failed = row.get("_daytrade_or_failed_low" if side > 0 else "_daytrade_or_failed_high") == True
    if not failed:
        return None
    close = _num(row, "_daytrade_close")
    vwap = _num(row, "_daytrade_vwap")
    atr = _num(row, "_risk_atr14")
    or_high = _num(row, "_daytrade_or_high")
    or_low = _num(row, "_daytrade_or_low")
    last_high = _num(row, "_daytrade_last_bar_high")
    last_low = _num(row, "_daytrade_last_bar_low")
    limit_up = _num(row, "_交易日漲停價") or _num(row, "當日漲停價")
    limit_down = _num(row, "_交易日跌停價") or _num(row, "當日跌停價")
    if (
        None in (close, vwap, atr, or_high, or_low, last_high, last_low, limit_up, limit_down)
        or limit_down >= limit_up
    ):
        return None
    if not (or_low < close < or_high) or side * (close - vwap) <= 0:
        return None
    ma5 = _num(row, "_ma5")
    if ma5 is not None and -side * (close - ma5) >= 0.05 * ma5:
        return None
    if row.get("_daytrade_confirmation") != direction:
        return None
    vol = _num(row, "_daytrade_volume_ratio")
    recent = _num(row, "_daytrade_recent_volume_ratio")
    if (vol is not None and vol < 0.45) or not ((vol is not None and vol >= 0.75) or (recent is not None and recent >= 1.15)):
        return None
    tick = tick_fn(close)
    anchor = last_high if side > 0 else last_low
    entry = move(anchor, side)
    if ma5 is not None and -side * (entry - ma5) >= 0.05 * ma5:
        return None
    stop_ref = min(last_low, vwap) if side > 0 else max(last_high, vwap)
    raw_stop = move(stop_ref, -side)
    raw_risk = side * (entry - raw_stop)
    min_risk = max(3 * tick, 0.20 * atr)
    max_risk = 0.70 * atr
    if raw_risk < min_risk:
        stop = rounded(entry - side * min_risk)
    elif raw_risk > max_risk:
        return None
    else:
        stop = rounded(raw_stop)
    risk = side * (entry - stop)
    if risk <= 0:
        return None
    if sd9 and limit_chase_blocked(row, direction, entry, stop, tick_fn, close=close):
        return None
    target = rounded(min(limit_up, max(limit_down, entry + side * risk * 1.6)))
    if (
        not (limit_down <= min(entry, stop, target) < max(entry, stop, target) <= limit_up)
        or side * (target - entry) / risk < 1.25 - 1e-9
        or side * (entry - close) > max(2 * tick, 0.30 * atr)
        or side * (close - entry) > 0.25 * risk + 1e-9
    ):
        return None
    return {
        "kind": "假突破反轉型",
        "label": "開盤假突破反轉",
        "anchor": anchor,
        "entry": entry,
        "stop": stop,
        "target": target,
        "pullback_entry": True,
    }
