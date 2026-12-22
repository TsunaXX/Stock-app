"""Futures day trades (FD2) for 股期戰略室. No IO, clocks or mutable state."""

from math import isfinite

import pandas as pd

import stock_day

PLAN_LIFETIME_SECONDS = 12 * 60


def enabled(row):
    return (
        row.get("市場") == "期貨"
        and row.get("策略") == "當沖"
        and row.get("計畫來源", "股期戰略室") == "股期戰略室"
        and "-fd2" in str(row.get("策略版本", ""))
    )


def fill_context(row, quote, sign, price, clock):
    bias = str(quote.get("市場環境") or row.get("市場環境") or "")
    adverse = ("空" if sign > 0 else "多") in bias
    late = ("12:30" <= clock < "14:00") or ("03:30" <= clock < "05:00")
    threshold = 0.50 if (adverse or late) else 0.55
    return {
        "保本門檻R": threshold,
        "成交時指標": dict(quote.get("指標快照") or {}),
        "成交市場環境": bias,
    }


def floor_distance(peak, risk, cost, threshold=0.55):
    return stock_day.floor_distance(peak, risk, cost, threshold, staged_v6=True)


def weakness(row, quote, ts, entered, sign, price, decision):
    if entered is None or row.get("資料缺口"):
        return ""
    seconds = (ts - entered).total_seconds()
    if seconds < 120:
        return ""
    peak = row.get("MFE(R)", 0)
    entry_ref = row.get("模擬進場價") or row["進場價"]
    risk = row.get("初始風險") or abs(entry_ref - row["停損價"])
    adverse = sign * (entry_ref - price)
    prev = row.pop("快砍序號", None)
    seq, stream = quote.get("序號"), quote.get("串流識別")
    if peak < 0.15 and risk > 0 and adverse >= 0.55 * risk and seq is not None and stream:
        if prev == [stream, seq - 1]:
            return "假突破快砍"
        row["快砍序號"] = [stream, seq]
    if seconds >= 180 and peak < 0.15:
        row.setdefault("動能偏弱時間", ts.isoformat())
    if seconds >= 300 and sign * (price - row["進場價"]) < 0 and peak < 0.25:
        return "突破未守穩"
    if (
        seconds >= 600
        and peak < 0.30
        and sign * (price - row["進場價"]) < 0
        and decision
        and 0 <= (ts - decision).total_seconds() <= 30
    ):
        vwap = (quote.get("指標快照") or {}).get("VWAP")
        if vwap and vwap > 0 and sign * (price - vwap) < 0:
            return "動能反轉"
    return ""


def retry_reason(previous, candidate, evidence, elapsed):
    if previous.get("出場原因") != "停損":
        return ""
    sign = 1 if previous["方向"] in ("多頭", "偏多") else -1
    vwap = evidence.get("VWAP")
    same = all(previous.get(k) == candidate.get(k) for k in ("進場價", "停損價", "目標價"))
    if elapsed < 60 or not vwap or sign * (candidate["進場價"] - vwap) <= 0 or same:
        return "停損後等結構重啟"
    return ""


def _validate(entry, stop, target, side, limit_up, limit_down, tick, clamp_fn, min_rr=1.3):
    entry, stop, target = clamp_fn(entry, stop, target, limit_up, limit_down, tick)
    valid = (stop < entry < target) if side > 0 else (target < entry < stop)
    risk = abs(entry - stop)
    if not valid or risk <= 0 or abs(target - entry) / risk + 1e-9 < min_rr:
        return None
    return entry, stop, target


def _estimate_atr5m(session_bars, atr, tick):
    if isinstance(session_bars.index, pd.DatetimeIndex):
        five = (
            session_bars.resample("5min")
            .agg({"High": "max", "Low": "min", "Close": "last"})
            .dropna()
        )
        if len(five) >= 3:
            prev_close = five["Close"].shift(1)
            tr = pd.concat(
                [
                    five["High"] - five["Low"],
                    (five["High"] - prev_close).abs(),
                    (five["Low"] - prev_close).abs(),
                ],
                axis=1,
            ).max(axis=1)
            val = float(tr.tail(14).mean())
            if isfinite(val) and val > 0:
                return val
    return max((atr or tick * 2) * 2.2, tick * 4)


def plan_intraday_setup(
    session_bars,
    close,
    vwap,
    atr,
    tick,
    direction,
    guard,
    limit_up,
    limit_down,
    market_bias,
    round_fn,
    clamp_fn,
):
    """Plan FD2 intraday futures entry: VWAP pullback, ORB failure, or 12-bar box."""
    if (
        not isinstance(session_bars, pd.DataFrame)
        or len(session_bars) < 6
        or vwap is None
        or close is None
        or tick is None
        or tick <= 0
        or limit_up is None
        or limit_down is None
        or not (0 < limit_down < limit_up)
        or direction not in ("偏多", "偏空")
    ):
        return None
    completed = session_bars.iloc[:-1]
    if completed.empty:
        return None
    atr_5m = _estimate_atr5m(session_bars, atr, tick)
    ema10 = float(
        completed["Close"].ewm(span=min(10, len(completed)), adjust=False).mean().iloc[-1]
    )
    session_high = max(float(session_bars["High"].max()), close)
    session_low = min(float(session_bars["Low"].min()), close)
    recent6 = completed.tail(6)
    last = completed.iloc[-1]
    side = 1 if direction == "偏多" else -1
    adverse_market = market_bias == ("偏空" if side > 0 else "偏多")
    guard_ready = bool(guard.get("ready"))
    guard_pb = bool(guard.get("pullback_zone"))
    guard_reason = str(guard.get("reason") or "")
    crosses = guard.get("crosses") or 0

    # Priority 1: VWAP / EMA10 pullback reclaim
    if (guard_ready or guard_pb) and crosses <= 2 and "斜率反向" not in guard_reason:
        session_ext = session_high if side > 0 else session_low
        if side * (session_ext - vwap) >= max(3 * tick, 0.35 * atr_5m):
            pb_ext = float(recent6["Low"].min()) if side > 0 else float(recent6["High"].max())
            support_ref = max(vwap, ema10) if side > 0 else min(vwap, ema10)
            if (
                side * (pb_ext - support_ref) <= 0.35 * atr_5m
                and side * (pb_ext - vwap) >= -0.35 * atr_5m
                and side * (session_ext - close) >= tick
                and side * (close - pb_ext) >= tick
                and side * (float(last["Close"]) - pb_ext) >= 0
            ):
                anchor = float(last["High"]) if side > 0 else float(last["Low"])
                entry = round_fn(anchor + side * tick)
                raw_stop = round_fn(
                    (min(pb_ext, vwap) if side > 0 else max(pb_ext, vwap))
                    - side * max(2 * tick, 0.20 * atr_5m)
                )
                raw_risk = side * (entry - raw_stop)
                min_risk = max(3 * tick, 0.35 * atr_5m)
                max_risk = 0.95 * atr_5m
                if 0 < raw_risk <= max_risk:
                    risk = max(raw_risk, min_risk)
                    stop = round_fn(entry - side * risk)
                    risk = side * (entry - stop)
                    if risk > 0:
                        target = round_fn(entry + side * risk * 1.6)
                        if (
                            side * (close - entry) <= 0.25 * risk + 1e-9
                            and side * (entry - close) <= 0.45 * atr_5m
                        ):
                            levels = _validate(
                                entry, stop, target, side, limit_up, limit_down, tick, clamp_fn, 1.3
                            )
                            if levels is not None:
                                e, s, t = levels
                                return {
                                    "entry": e,
                                    "stop": s,
                                    "target": t,
                                    "label": "期貨VWAP回測承接",
                                    "kind": "回測承接型",
                                    "anchor": anchor,
                                    "trigger": "VWAP／均線回測止穩轉折",
                                }

    # Priority 2: Opening-range failed breakout reversal
    if guard_ready and not adverse_market and len(completed) >= 15:
        if isinstance(session_bars.index, pd.DatetimeIndex):
            session_start = session_bars.index[0]
            or_end = session_start + pd.Timedelta(minutes=15)
            or_bars = session_bars.loc[session_bars.index < or_end]
            post_or = completed.loc[completed.index >= or_end]
            if not or_bars.empty and len(post_or) >= 2:
                or_hi, or_lo = float(or_bars["High"].max()), float(or_bars["Low"].min())
                failed = (
                    float(post_or["High"].max()) > or_hi + tick
                    if side < 0
                    else float(post_or["Low"].min()) < or_lo - tick
                )
                if (
                    failed
                    and or_lo < close < or_hi
                    and (side * (completed["Close"].tail(2) - vwap) > 0).all()
                ):
                    anchor = float(last["High"]) if side > 0 else float(last["Low"])
                    entry = round_fn(anchor + side * tick)
                    stop_ref = min(float(last["Low"]), vwap) if side > 0 else max(float(last["High"]), vwap)
                    raw_stop = round_fn(stop_ref - side * max(2 * tick, 0.20 * atr_5m))
                    raw_risk = side * (entry - raw_stop)
                    min_risk = max(3 * tick, 0.35 * atr_5m)
                    max_risk = 0.95 * atr_5m
                    if 0 < raw_risk <= max_risk:
                        risk = max(raw_risk, min_risk)
                        stop = round_fn(entry - side * risk)
                        risk = side * (entry - stop)
                        if risk > 0:
                            target = round_fn(entry + side * risk * 1.6)
                            if side * (close - entry) <= 0.25 * risk + 1e-9:
                                levels = _validate(
                                    entry, stop, target, side, limit_up, limit_down, tick, clamp_fn, 1.3
                                )
                                if levels is not None:
                                    e, s, t = levels
                                    return {
                                        "entry": e,
                                        "stop": s,
                                        "target": t,
                                        "label": "開盤假突破反轉",
                                        "kind": "假突破反轉型",
                                        "anchor": anchor,
                                        "trigger": "開盤區間假突破反轉",
                                    }

    # Priority 3: 12-bar consolidation breakout
    if guard_ready and not adverse_market:
        box = completed.tail(12)
        if len(box) >= 6:
            box_hi, box_lo = float(box["High"].max()), float(box["Low"].min())
            width = box_hi - box_lo
            if 0 < width <= max(1.8 * atr_5m, tick * 6):
                anchor = box_hi if side > 0 else box_lo
                entry = round_fn(anchor + side * tick)
                risk = max(atr_5m * 0.55, tick * 3)
                stop = round_fn(entry - side * risk)
                actual_risk = side * (entry - stop)
                if actual_risk <= 0:
                    return None
                target = round_fn(entry + side * actual_risk * 1.5)
                levels = _validate(entry, stop, target, side, limit_up, limit_down, tick, clamp_fn, 1.3)
                if levels is not None:
                    e, s, t = levels
                    return {
                        "entry": e,
                        "stop": s,
                        "target": t,
                        "label": "結構壓縮突破",
                        "kind": "整理突破型",
                        "anchor": anchor,
                        "trigger": "近12分整理壓縮突破且均價一致",
                    }

    return None


def vwap_pullback_rescue(
    close,
    vwap,
    atr,
    tick,
    side,
    limit_up,
    limit_down,
    round_fn,
    clamp_fn,
    session_bars=None,
):
    """Near-limit fallback: propose a VWAP pullback entry only when price is already close to VWAP."""
    if (
        close is None
        or vwap is None
        or tick is None
        or tick <= 0
        or limit_up is None
        or limit_down is None
        or not (0 < limit_down < limit_up)
    ):
        return None
    atr_5m = _estimate_atr5m(session_bars, atr, tick) if isinstance(session_bars, pd.DataFrame) and len(session_bars) >= 3 else max((atr or tick * 2) * 2.2, tick * 4)
    entry = round_fn(vwap + side * max(2 * tick, 0.15 * atr_5m))
    stop = round_fn(vwap - side * max(3 * tick, 0.35 * atr_5m))
    risk = side * (entry - stop)
    if risk <= 0 or side * (entry - vwap) <= 0:
        return None
    if side * (close - entry) > 0.25 * risk + 1e-9:
        return None
    target = round_fn(entry + side * risk * 1.6)
    levels = _validate(entry, stop, target, side, limit_up, limit_down, tick, clamp_fn, 1.3)
    if levels is None:
        return None
    e, s, t = levels
    return {
        "entry": e,
        "stop": s,
        "target": t,
        "label": "期貨VWAP回測承接",
        "kind": "回測承接型",
        "anchor": vwap,
        "trigger": "接近漲跌停，改等均價回測確認",
    }
