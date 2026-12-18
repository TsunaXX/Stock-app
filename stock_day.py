"""Stock day trades only. No IO, clocks or mutable state."""

from math import isfinite


def enabled(row):
    return (
        row.get("市場") == "股票"
        and row.get("策略") == "當沖"
        and any(tag in str(row.get("策略版本", "")) for tag in ("-sd2-", "-sd3-", "-sd4-", "-sd5-"))
    )


def adaptive_exit(row):
    return enabled(row) and ("-sd3-" in str(row.get("策略版本", "")) or sd4(row))


PLAN_LIFETIME_SECONDS = 12 * 60


def sd4(row):
    return enabled(row) and ("-sd4-" in row["策略版本"] or sd5(row))


def sd5(row):
    return enabled(row) and "-sd5-" in row["策略版本"]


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
    if seconds < 180:
        return ""
    peak = row["MFE(R)"]
    if peak < .15:
        row.setdefault("動能偏弱時間", ts.isoformat())
    if seconds < 300 or sign * (price - row["進場價"]) >= 0:
        return ""
    if peak < .25:
        return "突破未守穩"
    if seconds >= 600 and peak < .30 and decision and 0 <= (ts - decision).total_seconds() <= 30:
        data = quote.get("指標快照") or {}
        if any(level and level > 0 and sign * (price - level) < 0
               for level in (data.get("VWAP"), data.get("均線"))):
            return "動能反轉"
    return ""


def floor_distance(peak, risk, cost, threshold=.65):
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


def retry_reason(previous, candidate, evidence, elapsed):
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
