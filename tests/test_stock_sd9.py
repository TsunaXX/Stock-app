"""Pure-stdlib unit tests for SD9 stock daytrade strategy upgrade."""
from datetime import datetime, timedelta
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import stock_day  # noqa: E402

SD7_VERSION = "V1.2-exec2-test-sd7-rr12"
SD8_VERSION = "V1.2-exec2-test-sd8-rr12"
SD9_VERSION = "V1.2-exec2-test-sd9-rr12"


def _tick_fn(price):
    for ceiling, step_size in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < ceiling:
            return step_size
    return 5.0


def _move(price, steps):
    return round(price + steps * _tick_fn(price), 2)


def _round(price):
    t = _tick_fn(price)
    return round(round(price / t) * t, 2)


def _base_pullback(**overrides):
    row = {
        "_daytrade_data_time": "2026/12/30 09:20:00",
        "_daytrade_open_confirmed": True,
        "_daytrade_adaptive": True,
        "_data_stale": False,
        "_daytrade_guard_ready": True,
        "_daytrade_guard_pullback_zone": True,
        "_daytrade_guard_crosses": 1,
        "_daytrade_guard_reason": "",
        "_daytrade_close": 194.5,
        "_daytrade_vwap": 193.0,
        "_daytrade_open": 192.0,
        "_risk_atr14": 17.25,
        "_daytrade_session_high": 198.0,
        "_daytrade_session_low": 190.5,
        "_daytrade_pullback_low": 192.5,
        "_daytrade_pullback_high": 195.5,
        "_daytrade_last_bar_high": 195.0,
        "_daytrade_last_bar_low": 192.5,
        "_daytrade_last_bar_close": 194.0,
        "_daytrade_prev_bar_close": 193.5,
        "_daytrade_volume_ratio": 1.25,
        "_daytrade_recent_volume_ratio": 1.35,
        "_交易日漲停價": 210.0,
        "_交易日跌停價": 172.0,
        "_ma5": 189.0,
        "_stock_market_bias": "偏多",
    }
    row.update(overrides)
    return row


def _base_short_pullback(**overrides):
    row = _base_pullback(
        _daytrade_close=191.5,
        _daytrade_vwap=193.0,
        _daytrade_open=194.0,
        _daytrade_session_high=195.5,
        _daytrade_session_low=188.0,
        _daytrade_pullback_low=190.5,
        _daytrade_pullback_high=193.5,
        _daytrade_last_bar_high=193.5,
        _daytrade_last_bar_low=191.0,
        _daytrade_last_bar_close=192.0,
        _daytrade_prev_bar_close=192.5,
        _ma5=197.0,
        _stock_market_bias="偏空",
    )
    row.update(overrides)
    return row


def _base_trade(version=SD9_VERSION, *, strategy_type="盤中回測型", direction="多頭",
                entry=100.0, risk=10.0, mfe=0.0, tick=0.5):
    sign = 1 if direction == "多頭" else -1
    return {
        "市場": "股票",
        "策略": "當沖",
        "策略版本": version,
        "策略類型": strategy_type,
        "方向": direction,
        "進場價": entry,
        "模擬進場價": entry,
        "停損價": entry - sign * risk,
        "目標價": entry + sign * risk * 1.6,
        "初始風險": risk,
        "MFE(R)": mfe,
        "跳動點": tick,
        "進場次數": 1,
        "連續停損": 0,
    }


def test_sd9_version_chaining_and_isolation():
    row_sd9 = _base_trade(SD9_VERSION)
    row_sd8 = _base_trade(SD8_VERSION)
    row_sd7 = _base_trade(SD7_VERSION)
    assert stock_day.enabled(row_sd9)
    assert stock_day.adaptive_exit(row_sd9)
    assert stock_day.sd4(row_sd9)
    assert stock_day.sd5(row_sd9)
    assert stock_day.sd6(row_sd9)
    assert stock_day.sd7(row_sd9)
    assert stock_day.sd8(row_sd9)
    assert stock_day.sd9(row_sd9)

    assert stock_day.sd8(row_sd8) and not stock_day.sd9(row_sd8)
    assert stock_day.sd7(row_sd7) and not stock_day.sd8(row_sd7) and not stock_day.sd9(row_sd7)

    # Non-stock or non-daytrade must remain disabled
    assert not stock_day.sd9({**row_sd9, "市場": "期貨"})
    assert not stock_day.sd9({**row_sd9, "策略": "波段"})

    # Inherited SD7 mid-tier lock (0.70R -> 0.20R)
    assert abs(stock_day.floor_distance(7.0, 10.0, 0.5, 0.55, staged_v6=True, staged_v7=True) - 2.0) < 1e-9


def test_sd9_early_entry_window_and_prescreen_long_and_short():
    # 09:04 is blocked even for SD9
    at_0904 = _base_pullback(_daytrade_data_time="2026/12/30 09:04:59")
    assert stock_day.pullback_setup(at_0904, "多頭", _move, _round, _tick_fn, sd9=True) is None

    # 09:05-09:09 with strong momentum pre-screen: SD9 passes, SD8 blocks
    at_0905 = _base_pullback(_daytrade_data_time="2026/12/30 09:05:00")
    at_0909 = _base_pullback(_daytrade_data_time="2026/12/30 09:09:30")
    res_0905 = stock_day.pullback_setup(at_0905, "多頭", _move, _round, _tick_fn, sd9=True)
    res_0909 = stock_day.pullback_setup(at_0909, "多頭", _move, _round, _tick_fn, sd9=True)
    assert res_0905 is not None and res_0905["early_open"] is True
    assert res_0909 is not None and res_0909["early_open"] is True
    assert stock_day.pullback_setup(at_0905, "多頭", _move, _round, _tick_fn) is None
    assert stock_day.pullback_setup(at_0909, "多頭", _move, _round, _tick_fn) is None

    # Short early-open leader also works at 09:06
    short_0906 = _base_short_pullback(_daytrade_data_time="2026/12/30 09:06:00")
    res_short = stock_day.pullback_setup(short_0906, "空頭", _move, _round, _tick_fn, sd9=True)
    assert res_short is not None and res_short["early_open"] is True
    assert stock_day.pullback_setup(short_0906, "空頭", _move, _round, _tick_fn) is None

    # Early-open pre-screen rejects noisy/low-volume/weak-structure ticks
    assert stock_day.pullback_setup(
        {**at_0905, "_daytrade_volume_ratio": 0.84}, "多頭", _move, _round, _tick_fn, sd9=True
    ) is None
    assert stock_day.pullback_setup(
        {**at_0905, "_daytrade_recent_volume_ratio": 1.19}, "多頭", _move, _round, _tick_fn, sd9=True
    ) is None
    assert stock_day.pullback_setup(
        {**at_0905, "_daytrade_session_high": 196.0}, "多頭", _move, _round, _tick_fn, sd9=True
    ) is None  # ext 3.0 < 0.20 * 17.25 = 3.45
    assert stock_day.pullback_setup(
        {**at_0905, "_daytrade_close": 193.0, "_daytrade_last_bar_close": 192.5},
        "多頭", _move, _round, _tick_fn, sd9=True,
    ) is None  # close not strictly above VWAP
    assert stock_day.pullback_setup(
        {**at_0905, "_daytrade_close": 194.0, "_daytrade_last_bar_close": 194.0, "_daytrade_prev_bar_close": 193.5},
        "多頭", _move, _round, _tick_fn, sd9=True,
    ) is None  # close must strictly push beyond last_close during 09:05-09:09
    assert stock_day.pullback_setup(
        {**at_0905, "_daytrade_guard_crosses": 2}, "多頭", _move, _round, _tick_fn, sd9=True
    ) is None

    # 09:10+ uses normal SD8 gates and flags early_open=False; SD8 omits early_open key
    at_0910 = _base_pullback(
        _daytrade_data_time="2026/12/30 09:10:00",
        _daytrade_volume_ratio=0.60,
        _daytrade_recent_volume_ratio=0.95,
    )
    res_0910_sd9 = stock_day.pullback_setup(at_0910, "多頭", _move, _round, _tick_fn, sd9=True)
    res_0910_sd8 = stock_day.pullback_setup(at_0910, "多頭", _move, _round, _tick_fn)
    assert res_0910_sd9 is not None and res_0910_sd9["early_open"] is False
    assert res_0910_sd8 is not None and "early_open" not in res_0910_sd8


def test_sd9_anti_chase_near_limit_up_and_limit_down():
    limits_long = {"_交易日漲停價": 210.0, "_交易日跌停價": 172.0}
    # Ample headroom passes
    assert stock_day.limit_chase_blocked(limits_long, "多頭", 195.0, 192.0, _tick_fn, close=194.5) == ""
    # At limit-up
    assert "漲停" in stock_day.limit_chase_blocked(limits_long, "多頭", 210.0, 206.0, _tick_fn)
    # Within 1.5% of limit-up (207.5 -> 2.5/207.5 = 1.20%)
    assert "接近漲停" in stock_day.limit_chase_blocked(limits_long, "多頭", 207.5, 205.5, _tick_fn)
    # Live close pressed against limit even if entry is lower
    assert "接近漲停" in stock_day.limit_chase_blocked(limits_long, "多頭", 206.0, 204.0, _tick_fn, close=207.5)
    # Fewer than 3 ticks on a low-priced stock
    low_lim = {"_交易日漲停價": 101.0, "_交易日跌停價": 82.0}
    assert "接近漲停" in stock_day.limit_chase_blocked(low_lim, "多頭", 100.0, 99.0, _tick_fn)
    # Insufficient R headroom (< 1.25R even though > 1.5% and > 3 ticks)
    assert "空間不足" in stock_day.limit_chase_blocked(limits_long, "多頭", 205.0, 200.5, _tick_fn)

    # Short mirrors for limit-down
    assert stock_day.limit_chase_blocked(limits_long, "空頭", 191.0, 194.0, _tick_fn, close=191.5) == ""
    assert "跌停" in stock_day.limit_chase_blocked(limits_long, "空頭", 172.0, 175.0, _tick_fn)
    assert "接近跌停" in stock_day.limit_chase_blocked(limits_long, "空頭", 174.0, 176.0, _tick_fn)
    assert "空間不足" in stock_day.limit_chase_blocked(limits_long, "空頭", 176.5, 180.5, _tick_fn)

    # Missing limits does not spuriously block
    assert stock_day.limit_chase_blocked({}, "多頭", 207.5, 205.5, _tick_fn) == ""

    # Pullback setup blocks near limit-up under SD9 (while SD8 still allows if target room >= 1.25R)
    near_lim_pb = _base_pullback(
        _daytrade_data_time="2026/12/30 09:20:00",
        _daytrade_close=194.5,
        _daytrade_vwap=193.0,
        _daytrade_open=192.0,
        _risk_atr14=17.25,
        _daytrade_session_high=198.0,
        _daytrade_last_bar_high=195.0,
        _daytrade_last_bar_close=194.5,
        _daytrade_prev_bar_close=194.0,
        _交易日漲停價=199.5,  # entry=195.5, risk=3.5 -> headroom=4.0 (1.14R < 1.25R)
        _交易日跌停價=172.0,
    )
    assert stock_day.pullback_setup(near_lim_pb, "多頭", _move, _round, _tick_fn, sd9=True) is None
    assert stock_day.pullback_setup(near_lim_pb, "多頭", _move, _round, _tick_fn) is None  # target clipped to 1.14R

    near_lim_pb_pct = _base_pullback(
        _daytrade_close=194.5,
        _daytrade_vwap=194.0,
        _daytrade_open=192.0,
        _risk_atr14=10.0,
        _daytrade_session_high=198.0,
        _daytrade_pullback_low=194.0,
        _daytrade_last_bar_high=195.0,
        _daytrade_last_bar_low=194.0,
        _daytrade_last_bar_close=194.5,
        _daytrade_prev_bar_close=194.0,
        _交易日漲停價=198.2,  # entry=195.5, raw_stop=193.5, risk=2.0 -> headroom=2.7 (1.38% < 1.5%, target=198.0 -> 1.25R)
        _交易日跌停價=172.0,
    )
    assert stock_day.pullback_setup(near_lim_pb_pct, "多頭", _move, _round, _tick_fn, sd9=True) is None
    assert stock_day.pullback_setup(near_lim_pb_pct, "多頭", _move, _round, _tick_fn) is not None

    # ORB failure setup blocks near limit-up under SD9 while SD8 allows
    near_lim_orb = _base_pullback(
        _daytrade_data_time="2026/12/30 09:50:00",
        _daytrade_phase="開盤區間完成",
        _daytrade_or_high=199.0,
        _daytrade_or_low=186.0,
        _daytrade_or_failed_low=True,
        _daytrade_confirmation="多頭",
        _daytrade_close=194.5,
        _daytrade_vwap=194.0,
        _risk_atr14=10.0,
        _daytrade_last_bar_high=195.0,
        _daytrade_last_bar_low=194.0,
        _daytrade_last_bar_close=194.5,
        _daytrade_prev_bar_close=194.0,
        _交易日漲停價=198.2,
        _交易日跌停價=172.0,
    )
    assert stock_day.orb_failure_setup(near_lim_orb, "多頭", _move, _round, _tick_fn, sd9=True) is None
    assert stock_day.orb_failure_setup(near_lim_orb, "多頭", _move, _round, _tick_fn) is not None


def test_sd9_weakness_anti_whipsaw_buffer_and_hard_cap():
    entered = datetime.fromisoformat("2026-12-30T09:20:00+08:00")
    t301 = entered + timedelta(seconds=301)

    for sign, direction in ((1, "多頭"), (-1, "空頭")):
        row_sd9 = _base_trade(SD9_VERSION, strategy_type="盤中回測型", direction=direction,
                              entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        row_sd8 = _base_trade(SD8_VERSION, strategy_type="盤中回測型", direction=direction,
                              entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        vwap = 100.0 - sign * 2.0  # 98 (long) or 102 (short)
        # Buffer = min(max(2*0.5, 0.002*vwap), 0.20*10) = 1.0 -> breach at 97.0 (long) / 103.0 (short)

        # 1) Tiny dip past VWAP (0.4 pts < buffer 1.0): SD9 survives, SD8 exits immediately
        p_tiny = vwap - sign * 0.4
        q_tiny = {"指標快照": {"VWAP": vwap}, "序號": 1, "串流識別": "stk:0"}
        assert stock_day.weakness(row_sd9, q_tiny, t301, entered, sign, p_tiny, None) == ""
        assert "未守穩序號" not in row_sd9
        assert stock_day.weakness(row_sd8, q_tiny, t301, entered, sign, p_tiny, None) == "突破未守穩"

        # 2) Single tick past buffer -> waits for confirmation; reclaim clears mark
        p_breach = vwap - sign * 1.1
        q1 = {"指標快照": {"VWAP": vwap}, "序號": 10, "串流識別": "stk:0"}
        assert stock_day.weakness(row_sd9, q1, t301, entered, sign, p_breach, None) == ""
        assert row_sd9.get("未守穩序號") == ["stk:0", 10]
        q_reclaim = {"指標快照": {"VWAP": vwap}, "序號": 11, "串流識別": "stk:0"}
        assert stock_day.weakness(row_sd9, q_reclaim, t301 + timedelta(seconds=1), entered, sign, p_tiny, None) == ""
        assert "未守穩序號" not in row_sd9

        # 3) Two consecutive ticks past buffer -> exits 突破未守穩
        assert stock_day.weakness(row_sd9, {"指標快照": {"VWAP": vwap}, "序號": 20, "串流識別": "stk:0"},
                                  t301 + timedelta(seconds=2), entered, sign, p_breach, None) == ""
        assert stock_day.weakness(row_sd9, {"指標快照": {"VWAP": vwap}, "序號": 21, "串流識別": "stk:0"},
                                  t301 + timedelta(seconds=3), entered, sign, p_breach, None) == "突破未守穩"

        # 4) Soft adverse R: 0.36R survives in SD9 (above VWAP buffer), exits in SD8
        q_far_vwap = {"指標快照": {"VWAP": 100.0 - sign * 6.0}, "序號": 30, "串流識別": "stk:0"}
        row_soft9 = _base_trade(SD9_VERSION, strategy_type="盤中回測型", direction=direction,
                                entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        row_soft8 = _base_trade(SD8_VERSION, strategy_type="盤中回測型", direction=direction,
                                entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        assert stock_day.weakness(row_soft9, q_far_vwap, t301, entered, sign, 100.0 - sign * 3.6, None) == ""
        assert stock_day.weakness(row_soft8, q_far_vwap, t301, entered, sign, 100.0 - sign * 3.6, None) == "突破未守穩"

        # 5) 0.40R confirmed on 2 consecutive ticks exits in SD9
        assert stock_day.weakness(row_soft9, {"指標快照": {"VWAP": 100.0 - sign * 6.0}, "序號": 31, "串流識別": "stk:0"},
                                  t301 + timedelta(seconds=1), entered, sign, 100.0 - sign * 4.0, None) == ""
        assert stock_day.weakness(row_soft9, {"指標快照": {"VWAP": 100.0 - sign * 6.0}, "序號": 32, "串流識別": "stk:0"},
                                  t301 + timedelta(seconds=2), entered, sign, 100.0 - sign * 4.0, None) == "突破未守穩"

        # 6) Hard risk cap >= 0.65R exits IMMEDIATELY on single tick (even without seq/stream)
        row_cap = _base_trade(SD9_VERSION, strategy_type="盤中回測型", direction=direction,
                              entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        assert stock_day.weakness(row_cap, {}, entered + timedelta(seconds=150), entered, sign, 100.0 - sign * 6.5, None) == "假突破快砍"
        row_cap_mid = _base_trade(SD9_VERSION, strategy_type="盤中回測型", direction=direction,
                                  entry=100.0, risk=10.0, mfe=0.20, tick=0.5)
        assert stock_day.weakness(row_cap_mid, {}, t301, entered, sign, 100.0 - sign * 6.5, None) == "突破未守穩"

        # 7) 0.55R..0.64R at 120s+ still requires 2 consecutive ticks
        row_fc = _base_trade(SD9_VERSION, strategy_type="盤中回測型", direction=direction,
                             entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        t150 = entered + timedelta(seconds=150)
        assert stock_day.weakness(row_fc, {"序號": 5, "串流識別": "stk:0"}, t150, entered, sign, 100.0 - sign * 5.8, None) == ""
        assert stock_day.weakness(row_fc, {"序號": 6, "串流識別": "stk:0"}, t150 + timedelta(seconds=1), entered, sign, 100.0 - sign * 5.8, None) == "假突破快砍"

        # 8) Non-pullback breakout setup exits immediately as before
        row_bo = _base_trade(SD9_VERSION, strategy_type="趨勢突破型", direction=direction,
                             entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        assert stock_day.weakness(row_bo, q_tiny, t301, entered, sign, 100.0 - sign * 2.0, None) == "突破未守穩"

        # 9) Reclaiming entry clears pending 未守穩序號
        row_clr = _base_trade(SD9_VERSION, strategy_type="盤中回測型", direction=direction,
                              entry=100.0, risk=10.0, mfe=0.0, tick=0.5)
        assert stock_day.weakness(row_clr, q1, t301, entered, sign, p_breach, None) == ""
        assert "未守穩序號" in row_clr
        assert stock_day.weakness(row_clr, q_reclaim, t301 + timedelta(seconds=1), entered, sign, 100.0 + sign * 0.5, None) == ""
        assert "未守穩序號" not in row_clr


def test_sd9_secondary_reentry_rules_and_daily_cap():
    for sign, direction in ((1, "多頭"), (-1, "空頭")):
        prev = {
            **_base_trade(SD9_VERSION, direction=direction, entry=50.0, risk=2.0),
            "出場原因": "突破未守穩",
            "連續停損": 0,
            "進場次數": 1,
        }
        cand_reclaim = {"進場價": 50.0 + sign * 0.1, "停損價": 50.0 - sign * 1.9}
        cand_below = {"進場價": 50.0 - sign * 0.2, "停損價": 50.0 - sign * 2.2}
        vwap = 50.0 - sign * 0.4
        good_ev = {"VWAP": vwap, "兩分突破": True, "近5分量比": 1.15, "回測守穩": False, "急勢": False}

        # Shorter 90s cooldown on first whipsaw when volume recovers & price reclaims VWAP + anchor
        assert stock_day.retry_reason(prev, cand_reclaim, good_ev, 89, daily_reentries=0) == "洗盤後等量價收復"
        assert stock_day.retry_reason(prev, cand_reclaim, good_ev, 90, daily_reentries=0) == ""

        # Volume below 1.15 blocked even after 300s
        low_vol_ev = {**good_ev, "近5分量比": 1.14}
        assert stock_day.retry_reason(prev, cand_reclaim, low_vol_ev, 300, daily_reentries=0) == "洗盤後等量價收復"

        # Without VWAP reclaim blocked
        bad_vwap_ev = {**good_ev, "VWAP": 50.0 + sign * 0.5}
        assert stock_day.retry_reason(prev, cand_reclaim, bad_vwap_ev, 120, daily_reentries=0) == "洗盤後等量價收復"

        # Below prior anchor requires 回測守穩 or 急勢
        assert stock_day.retry_reason(prev, cand_below, good_ev, 120, daily_reentries=0) == "洗盤後等量價收復"
        assert stock_day.retry_reason(prev, cand_below, {**good_ev, "回測守穩": True}, 90, daily_reentries=0) == ""

        # Regular hard stop (停損) still requires 180s cooldown
        prev_stop = {**prev, "出場原因": "停損"}
        assert stock_day.retry_reason(prev_stop, cand_reclaim, good_ev, 179, daily_reentries=0) == "失敗後等量價重啟"
        assert stock_day.retry_reason(prev_stop, cand_reclaim, good_ev, 180, daily_reentries=0) == ""

        # Repeated failure (連續停損 >= 1) requires 300s + structure recovery
        prev_rep = {**prev, "連續停損": 1}
        assert stock_day.retry_reason(prev_rep, cand_reclaim, {**good_ev, "回測守穩": True}, 299, daily_reentries=1) == "失敗後等量價重啟"
        assert stock_day.retry_reason(prev_rep, cand_reclaim, good_ev, 300, daily_reentries=1) == "失敗後等量價重啟"
        assert stock_day.retry_reason(prev_rep, cand_reclaim, {**good_ev, "回測守穩": True}, 300, daily_reentries=1) == ""

        # Max daily re-entry count per symbol (2 re-entries max -> 3 total entries)
        assert stock_day.retry_reason(prev, cand_reclaim, good_ev, 120, daily_reentries=1) == ""
        assert "上限" in stock_day.retry_reason(prev, cand_reclaim, good_ev, 600, daily_reentries=2)
        # Fallback to previous['當日重入次數'] and then 進場次數 - 1
        assert "上限" in stock_day.retry_reason({**prev, "當日重入次數": 2}, cand_reclaim, good_ev, 600)
        assert "上限" in stock_day.retry_reason({**prev, "進場次數": 3}, cand_reclaim, good_ev, 600)
        # Non-failed exit ignores retry cap
        assert stock_day.retry_reason({**prev, "出場原因": "保利"}, cand_reclaim, {}, 10, daily_reentries=5) == ""

        # SD8 backward compatibility: 180s cooldown, vol >= 1.0, NO daily re-entry cap
        prev_sd8 = {**prev, "策略版本": SD8_VERSION, "進場次數": 5}
        ev_sd8 = {**good_ev, "近5分量比": 1.0}
        assert stock_day.retry_reason(prev_sd8, cand_reclaim, ev_sd8, 179) == "失敗後等量價重啟"
        assert stock_day.retry_reason(prev_sd8, cand_reclaim, ev_sd8, 180) == ""
