"""Pure-stdlib helpers for IG8 15M/60M real-time tradeable index plans.

No Streamlit, Shioaji, pandas, or network imports so unit tests can load it standalone.
"""
from datetime import datetime, date, time as dt_time, timedelta
import math
from zoneinfo import ZoneInfo

TW_TZ = ZoneInfo('Asia/Taipei')

TIMEFRAME_LABELS = {
    '短波5分K': '5M',
    '日線／15分K': '15M',
    '日線／60分K': '60M',
}
TIMEFRAME_KINDS = {value: key for key, value in TIMEFRAME_LABELS.items()}

DEFAULT_RT_PREFS = {
    'max_loss_ntd': 5000,
    'total_max_lots': 5,
    'counter_trend_mode': '分帳獨立計算',
    'allow_60m_overnight': False,
}
COUNTER_TREND_MODES = ('分帳獨立計算', '濾除逆勢單')

STAGE_ORDER = {
    '等待觸價': 0,
    '已鎖定進場': 1,
    '啟動保利': 2,
    '已平倉': 3,
    '已平倉（冷卻中）': 3,
    '訊號失效': 3,
}

MACRO_EVENT_KEYWORDS = ('CPI', '非農', 'FOMC')
STOP_EXIT_REASONS = ('停損', '即時硬停損', '突破失敗')


def _finite_float(value):
    try:
        num = float(value)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _hhmm_to_time(value, fallback):
    text = str(value or fallback).strip()
    try:
        hh, mm = text.split(':', 1)
        return dt_time(int(hh), int(mm))
    except (TypeError, ValueError):
        hh, mm = fallback.split(':', 1)
        return dt_time(int(hh), int(mm))


def display_timeframe(kind_or_row):
    """Map index plan kind or record dict to '5M', '15M', or '60M'."""
    if isinstance(kind_or_row, dict):
        saved = str(kind_or_row.get('週期') or '').strip().upper()
        if saved in ('5M', '15M', '60M'):
            return saved
        kind = str(kind_or_row.get('計畫類型') or '')
        if not kind:
            key = str(kind_or_row.get('商品鍵') or '')
            if '|' in key:
                kind = key.rsplit('|', 1)[-1]
    else:
        kind = str(kind_or_row or '')
    if kind in TIMEFRAME_LABELS:
        return TIMEFRAME_LABELS[kind]
    upper = kind.upper()
    if upper in ('5M', '15M', '60M'):
        return upper
    if '5分' in kind:
        return '5M'
    if '15分' in kind:
        return '15M'
    if '60分' in kind:
        return '60M'
    return kind or ''


def parse_tw_time(value):
    """Convert ISO strings, datetimes, or pandas Timestamps to Asia/Taipei aware datetime."""
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        to_py = getattr(value, 'to_pydatetime', None)
        if callable(to_py):
            try:
                dt = to_py()
            except (TypeError, ValueError):
                return None
        else:
            text = str(value).strip().replace('/', '-')
            if text.endswith('Z'):
                text = text[:-1] + '+00:00'
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TW_TZ)
    return dt.astimezone(TW_TZ)


def session_label(now_tw):
    dt = parse_tw_time(now_tw)
    if dt is None:
        return '休市'
    t = dt.time()
    if dt_time(8, 45) <= t <= dt_time(13, 45):
        return '日盤'
    if t >= dt_time(15, 0) or t < dt_time(5, 0):
        return '夜盤'
    return '休市'


def current_bar_bounds(now_tw, timeframe):
    """Return TAIFEX session-aligned (bar_start, bar_end) in Asia/Taipei, or (None, None) when closed."""
    dt = parse_tw_time(now_tw)
    if dt is None:
        return None, None
    tf = display_timeframe(timeframe)
    minutes = 15 if tf == '15M' else (60 if tf == '60M' else 5)
    t = dt.time()
    day_base = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if dt_time(8, 45) <= t < dt_time(13, 45):
        sess_start = day_base + timedelta(hours=8, minutes=45)
        sess_end = day_base + timedelta(hours=13, minutes=45)
    elif t >= dt_time(15, 0):
        sess_start = day_base + timedelta(hours=15)
        sess_end = day_base + timedelta(days=1, hours=5)
    elif t < dt_time(5, 0):
        prev_base = day_base - timedelta(days=1)
        sess_start = prev_base + timedelta(hours=15)
        sess_end = day_base + timedelta(hours=5)
    else:
        return None, None
    elapsed_min = int((dt - sess_start).total_seconds() // 60)
    if elapsed_min < 0:
        return None, None
    slot = elapsed_min // minutes
    bar_start = sess_start + timedelta(minutes=slot * minutes)
    bar_end = min(bar_start + timedelta(minutes=minutes), sess_end)
    return bar_start, bar_end


def bar_countdown_seconds(now_tw, end_time):
    now_dt = parse_tw_time(now_tw)
    end_dt = parse_tw_time(end_time)
    if now_dt is None or end_dt is None:
        return None
    return max(0, int(math.ceil((end_dt - now_dt).total_seconds())))


def format_countdown(seconds):
    if seconds is None:
        return '—'
    secs = max(0, int(seconds))
    hours, rem = divmod(secs, 3600)
    mins, sec = divmod(rem, 60)
    if hours > 0:
        return f'{hours:02d}:{mins:02d}:{sec:02d}'
    return f'{mins:02d}:{sec:02d}'


def _parse_event_datetime(event, fallback_date):
    raw_date = event.get('date') if isinstance(event, dict) else None
    ev_date = None
    if isinstance(raw_date, datetime):
        ev_date = raw_date.date()
    elif isinstance(raw_date, date):
        ev_date = raw_date
    elif raw_date:
        text = str(raw_date).strip().replace('/', '-')[:10]
        try:
            ev_date = date.fromisoformat(text)
        except ValueError:
            ev_date = None
    if ev_date is None:
        ev_date = fallback_date
    title = str(event.get('title') or '') if isinstance(event, dict) else ''
    raw_time = str(event.get('time') or '').strip() if isinstance(event, dict) else ''
    if not raw_time and '(' in title and ':' in title:
        start = title.rfind('(')
        end = title.rfind(')')
        if start < end:
            candidate = title[start + 1:end].strip()
            if len(candidate) == 5 and candidate[2] == ':':
                raw_time = candidate
    if raw_time and len(raw_time) >= 5 and raw_time[2] == ':':
        hh_s, mm_s = raw_time[:2], raw_time[3:5]
        if hh_s.isdigit() and mm_s.isdigit() and 0 <= int(hh_s) <= 23 and 0 <= int(mm_s) <= 59:
            return datetime(ev_date.year, ev_date.month, ev_date.day, int(hh_s), int(mm_s), tzinfo=TW_TZ), ev_date
    return None, ev_date


def evaluate_session_and_event_risk(now_tw, settlement_date=None, macro_events=None,
                                    allow_60m_overnight=False, cfg=None):
    """Evaluate day/night session restrictions, forced closes, settlement day, and macro event windows."""
    cfg = cfg or {}
    now_dt = parse_tw_time(now_tw)
    sess = session_label(now_dt)
    result = {
        'session': sess,
        'allow_60m_overnight': bool(allow_60m_overnight),
        'block_15m_new': False,
        'block_15m_reason': '',
        'force_close_15m': False,
        'block_60m_new': False,
        'block_60m_reason': '',
        'force_close_60m': False,
        'is_settlement_day': False,
        'macro_alerts': [],
        'risk_tags': [],
        'retention_note': '',
    }
    if now_dt is None:
        return result

    if sess != '休市':
        result['risk_tags'].append(sess)
    else:
        result['risk_tags'].append('休市')
    result['risk_tags'].append('跨盤留倉' if allow_60m_overnight else '不留倉')

    t = now_dt.time()
    d_no_new = _hhmm_to_time(cfg.get('rt_15m_day_no_new_hhmm'), '13:30')
    n_no_new = _hhmm_to_time(cfg.get('rt_15m_night_no_new_hhmm'), '04:45')
    d_close = _hhmm_to_time(cfg.get('rt_15m_day_close_hhmm'), '13:40')
    n_close = _hhmm_to_time(cfg.get('rt_15m_night_close_hhmm'), '04:55')
    settle_no_new = _hhmm_to_time(cfg.get('rt_settlement_no_new_hhmm'), '12:30')
    blackout_min = int(cfg.get('rt_macro_blackout_minutes') or 60)

    if sess == '日盤':
        if t >= d_no_new:
            result['block_15m_new'] = True
            result['block_15m_reason'] = '收盤禁開（尾盤禁開新倉）'
        if t >= d_close:
            result['force_close_15m'] = True
        if not allow_60m_overnight:
            if t >= dt_time(13, 0):
                result['block_60m_new'] = True
                result['block_60m_reason'] = '收盤禁開（未啟用跨盤留倉）'
            if t >= d_close:
                result['force_close_60m'] = True
                result['retention_note'] = f'日盤 {d_close:%H:%M} 起強制跨盤平倉'
            elif t >= dt_time(13, 0):
                result['retention_note'] = f'未啟用留倉，{d_close:%H:%M} 將強制平倉'
        elif t >= dt_time(13, 15):
            result['retention_note'] = '接近收盤：跨日／轉夜盤具跳空風險，留意部位與重大數據'
            result['risk_tags'].append('留倉風險')
    elif sess == '夜盤':
        in_late_night = t < dt_time(5, 0)
        if in_late_night and t >= n_no_new:
            result['block_15m_new'] = True
            result['block_15m_reason'] = '收盤禁開（尾盤禁開新倉）'
        if in_late_night and t >= n_close:
            result['force_close_15m'] = True
        if not allow_60m_overnight:
            if in_late_night and t >= dt_time(4, 0):
                result['block_60m_new'] = True
                result['block_60m_reason'] = '收盤禁開（未啟用跨盤留倉）'
            if in_late_night and t >= n_close:
                result['force_close_60m'] = True
                result['retention_note'] = f'夜盤 {n_close:%H:%M} 起強制跨盤平倉'
            elif in_late_night and t >= dt_time(4, 0):
                result['retention_note'] = f'未啟用留倉，{n_close:%H:%M} 將強制平倉'
        elif in_late_night and t >= dt_time(4, 30):
            result['retention_note'] = '接近夜盤收盤：跨日盤具跳空風險，留意部位與國際盤'
            result['risk_tags'].append('留倉風險')

    # Settlement day handling (TAIFEX monthly futures settle at 13:30)
    settle_d = None
    if isinstance(settlement_date, datetime):
        settle_d = settlement_date.date()
    elif isinstance(settlement_date, date):
        settle_d = settlement_date
    elif settlement_date:
        try:
            settle_d = date.fromisoformat(str(settlement_date).strip().replace('/', '-')[:10])
        except ValueError:
            settle_d = None
    if settle_d is not None and settle_d == now_dt.date() and (sess == '日盤' and t < dt_time(13, 30)):
        result['is_settlement_day'] = True
        msg = '台指期結算日（13:30 結算）：建議減碼／尾盤禁開新倉'
        result['risk_tags'].append('結算日')
        if result['retention_note']:
            result['retention_note'] += '；' + msg
        else:
            result['retention_note'] = msg
        if t >= settle_no_new:
            result['block_60m_new'] = True
            result['block_60m_reason'] = '結算日禁開新倉'
        if t >= dt_time(13, 0):
            result['block_15m_new'] = True
            result['block_15m_reason'] = '結算日禁開新倉'

    # Major macro event reminders and blackout windows (CPI, 非農, FOMC)
    today = now_dt.date()
    tomorrow = today + timedelta(days=1)
    for event in (macro_events or ()):
        if not isinstance(event, dict):
            continue
        title = str(event.get('title') or '').strip()
        if not title or not any(kw in title.upper() if kw.isascii() else kw in title for kw in MACRO_EVENT_KEYWORDS):
            continue
        ev_dt, ev_date = _parse_event_datetime(event, today)
        if ev_date not in (today, tomorrow):
            continue
        if ev_dt is not None:
            diff_min = (ev_dt - now_dt).total_seconds() / 60.0
            if -15.0 <= diff_min <= blackout_min:
                reason = f'重大數據前禁開新倉（{title}）'
                result['block_60m_new'] = True
                result['block_60m_reason'] = reason
                result['macro_alerts'].append(f'{title}（禁開新倉／建議減碼）')
                if '重大數據禁開' not in result['risk_tags']:
                    result['risk_tags'].append('重大數據禁開')
                continue
        if ev_date == today or (sess == '夜盤' and ev_date == tomorrow):
            result['macro_alerts'].append(f'{title}（建議減碼）')
            if '建議減碼' not in result['risk_tags']:
                result['risk_tags'].append('建議減碼')

    if result['macro_alerts']:
        macro_text = '、'.join(dict.fromkeys(result['macro_alerts']))
        if result['retention_note']:
            result['retention_note'] += f'；重大數據：{macro_text}'
        else:
            result['retention_note'] = f'重大數據：{macro_text}'

    return result


def normalize_rt_prefs(raw):
    src = raw if isinstance(raw, dict) else {}
    max_loss = _finite_float(src.get('max_loss_ntd'))
    max_loss = int(max(500, min(1_000_000, round(max_loss)))) if max_loss is not None else DEFAULT_RT_PREFS['max_loss_ntd']
    total_lots = _finite_float(src.get('total_max_lots'))
    total_lots = int(max(1, min(50, round(total_lots)))) if total_lots is not None else DEFAULT_RT_PREFS['total_max_lots']
    mode = str(src.get('counter_trend_mode') or DEFAULT_RT_PREFS['counter_trend_mode'])
    if mode not in COUNTER_TREND_MODES:
        mode = DEFAULT_RT_PREFS['counter_trend_mode']
    overnight = bool(src.get('allow_60m_overnight', DEFAULT_RT_PREFS['allow_60m_overnight']))
    return {
        'max_loss_ntd': max_loss,
        'total_max_lots': total_lots,
        'counter_trend_mode': mode,
        'allow_60m_overnight': overnight,
    }


def calculate_dynamic_lots(max_loss_ntd, stop_points, *, point_value=10, used_lots=0, total_max_lots=5):
    """Calculate suggested lots: max_loss_ntd // (stop_points * point_value), capped by remaining total lots."""
    loss_budget = max(0.0, _finite_float(max_loss_ntd) or 0.0)
    stop = _finite_float(stop_points) or 0.0
    pv = max(1.0, _finite_float(point_value) or 10.0)
    used = max(0, int(used_lots or 0))
    cap = max(0, int(total_max_lots or 0))
    remaining = max(0, cap - used)
    if stop <= 0:
        return {
            'raw_lots': 0,
            'suggested_lots': 0,
            'remaining_cap': remaining,
            'used_lots': used,
            'total_max_lots': cap,
            'blocked_reason': '停損點數無效',
        }
    raw_lots = int(loss_budget // (stop * pv))
    suggested = min(raw_lots, remaining)
    reason = ''
    if raw_lots < 1:
        reason = '單筆最大虧損額度不足 1 口'
    elif remaining < 1:
        reason = f'已達總口數上限（{used}/{cap} 口）'
    return {
        'raw_lots': raw_lots,
        'suggested_lots': suggested,
        'remaining_cap': remaining,
        'used_lots': used,
        'total_max_lots': cap,
        'blocked_reason': reason,
    }


def check_direction_conflict(tf_direction, hourly_direction):
    """Flag when 5M or 15M direction opposes a valid completed 60M trend."""
    if tf_direction in ('偏多', '偏空') and hourly_direction in ('偏多', '偏空') and tf_direction != hourly_direction:
        return {
            'conflict': True,
            'warning': f'逆大週期警示（60分K為{hourly_direction}）',
        }
    return {'conflict': False, 'warning': ''}


def evaluate_15m_consolidation_filter(intraday_state, direction, cfg=None):
    """Filter choppy/flat 15M regimes using ATR15, EMA15 slope, and VWAP crosses."""
    if not isinstance(intraday_state, dict):
        return True, ''
    cfg = cfg or {}
    min_atr = _finite_float(cfg.get('rt_15m_min_atr'))
    min_slope = _finite_float(cfg.get('rt_15m_min_ema_slope'))
    max_crosses = int(cfg.get('rt_15m_max_vwap_crosses') or 3)

    atr15 = _finite_float(intraday_state.get('atr15'))
    if atr15 is not None and min_atr is not None and atr15 < min_atr:
        return False, f'波動不足（15M ATR {atr15:.1f} < {min_atr:g}）'

    slope = _finite_float(intraday_state.get('ema15_slope'))
    if slope is not None and min_slope is not None and direction in ('偏多', '偏空'):
        sign = 1 if direction == '偏多' else -1
        if abs(slope) < min_slope:
            return False, f'均線斜率不足（斜率 {slope:+.1f}，門檻 ±{min_slope:g}）'
        if sign * slope < 0:
            return False, f'均線斜率反向（斜率 {slope:+.1f}）'

    crosses = intraday_state.get('vwap_crosses')
    if crosses is not None:
        try:
            cross_count = int(crosses)
        except (TypeError, ValueError):
            cross_count = 0
        if cross_count >= max_crosses:
            return False, f'VWAP 糾結（穿越 {cross_count} 次 ≥ {max_crosses}）'

    return True, ''


def daily_fib_levels(plan):
    """Derive sorted integer daily Fibonacci levels from swing range (fallback to support/resistance)."""
    if not isinstance(plan, dict):
        return []
    low = _finite_float(plan.get('swing_low'))
    high = _finite_float(plan.get('swing_high'))
    levels = set()
    if low is not None and high is not None and high > low:
        rng = high - low
        for ratio in (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.272):
            levels.add(int(round(low + ratio * rng)))
    for key in ('support', 'resistance', 'swing20_low', 'swing20_high'):
        val = _finite_float(plan.get(key))
        if val is not None and val > 0:
            levels.add(int(round(val)))
    return sorted(levels)


def _first_fib_distance(trigger, target, sign, fib_levels):
    candidates = [
        sign * (lvl - trigger) for lvl in (fib_levels or ())
        if sign * (lvl - trigger) > 0 and sign * (target - lvl) >= 0
    ]
    if not candidates:
        return None
    return float(min(candidates))


def build_15m_locked_baseline(plan, trade_state, intraday_state, now_tw, cfg=None):
    """Freeze exact integer trigger, stop, and target for the active 15M bar."""
    cfg = cfg or {}
    if not isinstance(plan, dict) or not isinstance(trade_state, dict):
        return None
    if not trade_state.get('can_enter'):
        return None
    direction = trade_state.get('execution_direction') or plan.get('direction')
    if direction not in ('偏多', '偏空'):
        return None
    entry_raw = _finite_float(trade_state.get('entry_level'))
    stop_raw = _finite_float(trade_state.get('invalidation'))
    target_raw = _finite_float(trade_state.get('target'))
    if None in (entry_raw, stop_raw, target_raw) or min(entry_raw, stop_raw, target_raw) <= 0:
        return None
    bar_start, bar_end = current_bar_bounds(now_tw, '15M')
    if bar_start is None or bar_end is None:
        return None

    sign = 1 if direction == '偏多' else -1
    buf = int(cfg.get('rt_15m_buffer_points', 2) or 0)
    trigger = (math.ceil(entry_raw) + buf) if sign > 0 else (math.floor(entry_raw) - buf)
    stop = math.floor(stop_raw) if sign > 0 else math.ceil(stop_raw)
    target = math.floor(target_raw) if sign > 0 else math.ceil(target_raw)
    if sign * (trigger - stop) <= 0 or sign * (target - trigger) <= 0:
        return None
    risk = int(abs(trigger - stop))
    reward = int(abs(target - trigger))
    if risk <= 0 or reward / risk < 1.0:
        return None

    fibs = daily_fib_levels(plan)
    first_fib = _first_fib_distance(trigger, target, sign, fibs)
    intraday = intraday_state if isinstance(intraday_state, dict) else {}
    return {
        'timeframe': '15M',
        'direction': direction,
        'trigger_mode': '即時突破',
        'expected_trigger': int(trigger),
        'stop': int(stop),
        'target': int(target),
        'risk_points': risk,
        'reward_points': reward,
        'rr_ratio': reward / risk,
        'bar_start': bar_start.isoformat(),
        'bar_end': bar_end.isoformat(),
        'ref_bar_end': str(intraday.get('prev_completed_15m_end') or intraday.get('completed_bar_end') or ''),
        'fib_levels': fibs,
        'first_fib_distance': first_fib,
        'vwap': _finite_float(intraday.get('vwap')),
    }


def build_60m_locked_baseline(hourly, daily_plan, now_tw, cfg=None):
    """Freeze exact integer trigger, stop, and target for a completed 60M candle's 1-hour window.

    Wide prior 60M candles switch to a pullback limit entry (midpoint or daily Fib inside range).
    """
    cfg = cfg or {}
    if not isinstance(hourly, dict) or hourly.get('forming'):
        return None
    direction = hourly.get('direction')
    if direction not in ('偏多', '偏空'):
        return None
    entry_raw = _finite_float(hourly.get('entry'))
    stop_raw = _finite_float(hourly.get('stop'))
    target_raw = _finite_float(hourly.get('target'))
    if None in (entry_raw, stop_raw, target_raw) or min(entry_raw, stop_raw, target_raw) <= 0:
        return None
    bar_start = parse_tw_time(hourly.get('source_time'))
    now_dt = parse_tw_time(now_tw)
    if bar_start is None or now_dt is None:
        return None
    bar_end = bar_start + timedelta(hours=1)
    if not (bar_start <= now_dt < bar_end):
        return None

    sign = 1 if direction == '偏多' else -1
    atr = _finite_float(hourly.get('atr'))
    bar_high = _finite_float(hourly.get('bar_high'))
    bar_low = _finite_float(hourly.get('bar_low'))
    wide_mult = _finite_float(cfg.get('rt_60m_wide_bar_atr')) or 1.5
    fibs = daily_fib_levels(daily_plan)

    trigger_mode = '即時突破'
    trigger = math.ceil(entry_raw) if sign > 0 else math.floor(entry_raw)
    stop = math.floor(stop_raw) if sign > 0 else math.ceil(stop_raw)
    target = math.floor(target_raw) if sign > 0 else math.ceil(target_raw)

    if atr and atr > 0 and bar_high is not None and bar_low is not None and (bar_high - bar_low) > atr * wide_mult:
        midpoint = int(round((bar_high + bar_low) / 2.0))
        inside_fibs = [lvl for lvl in fibs if bar_low < lvl < bar_high]
        if inside_fibs:
            candidate = min(inside_fibs, key=lambda lvl: abs(lvl - midpoint))
        else:
            candidate = midpoint
        pb_stop = math.floor(bar_low) - 1 if sign > 0 else math.ceil(bar_high) + 1
        if sign * (candidate - pb_stop) > 0:
            pb_risk = abs(candidate - pb_stop)
            pb_target = candidate + sign * max(
                int(round(pb_risk * 2.0)),
                int(round(sign * (bar_high - candidate) if sign > 0 else sign * (bar_low - candidate))),
            )
            if isinstance(daily_plan, dict):
                cap_lvl = _finite_float(daily_plan.get('resistance') if sign > 0 else daily_plan.get('support'))
                if cap_lvl is not None and sign * (cap_lvl - candidate) >= pb_risk:
                    pb_target = min(pb_target, math.floor(cap_lvl)) if sign > 0 else max(pb_target, math.ceil(cap_lvl))
            if sign * (pb_target - candidate) >= pb_risk:
                trigger_mode = '回測限價'
                trigger = int(candidate)
                stop = int(pb_stop)
                target = int(pb_target)

    if sign * (trigger - stop) <= 0 or sign * (target - trigger) <= 0:
        return None
    risk = int(abs(trigger - stop))
    reward = int(abs(target - trigger))
    if risk <= 0 or reward / risk < 1.0:
        return None

    first_fib = _first_fib_distance(trigger, target, sign, fibs)
    return {
        'timeframe': '60M',
        'direction': direction,
        'trigger_mode': trigger_mode,
        'expected_trigger': int(trigger),
        'stop': int(stop),
        'target': int(target),
        'risk_points': risk,
        'reward_points': reward,
        'rr_ratio': reward / risk,
        'bar_start': bar_start.isoformat(),
        'bar_end': bar_end.isoformat(),
        'ref_bar_end': bar_start.isoformat(),
        'fib_levels': fibs,
        'first_fib_distance': first_fib,
        'ema': _finite_float(hourly.get('ema')),
    }


def cooldown_and_same_bar_block(history_rows, bar_start, bar_end, timeframe, cooldown_bars=1):
    """Block same-bar re-entry/flips (all directions) and enforce K-bar cooldown after stop/invalidation."""
    b_start = parse_tw_time(bar_start)
    b_end = parse_tw_time(bar_end)
    if b_start is None or b_end is None or not history_rows:
        return {'blocked': False, 'same_bar_locked': False, 'remaining_bars': 0, 'reason': '', 'lock_record': None, 'unlock_time': None}

    tf = display_timeframe(timeframe)
    bar_minutes = 15 if tf == '15M' else 60
    cd_bars = max(0, int(cooldown_bars or 0))

    # 1. Strict same-bar lock across ALL directions: once entered or closed in this bar, no flip/re-entry.
    for row in history_rows:
        if not isinstance(row, dict):
            continue
        state = row.get('狀態')
        entered = row.get('模擬進場價') is not None
        if not entered and state not in ('已平倉', '模擬持倉', '監控中斷', '資料不足'):
            continue
        base_bar = parse_tw_time(row.get('基準K棒時間'))
        if base_bar is not None and b_start <= base_bar < b_end:
            return {
                'blocked': True,
                'same_bar_locked': True,
                'remaining_bars': 1,
                'reason': '同 K 棒鎖定（當根 K 棒結束前禁止翻單／二次進場）',
                'lock_record': row,
                'unlock_time': b_end.isoformat(),
            }
        for key in ('進場時間', '結案時間'):
            ev_dt = parse_tw_time(row.get(key))
            if ev_dt is not None and b_start <= ev_dt < b_end:
                return {
                    'blocked': True,
                    'same_bar_locked': True,
                    'remaining_bars': 1,
                    'reason': '同 K 棒鎖定（當根 K 棒結束前禁止翻單／二次進場）',
                    'lock_record': row,
                    'unlock_time': b_end.isoformat(),
                }

    # 2. Post-stop / non-timeout invalidation K-bar cooldown.
    if cd_bars > 0:
        for row in history_rows:
            if not isinstance(row, dict):
                continue
            state = row.get('狀態')
            is_stop = state == '已平倉' and row.get('出場原因') in STOP_EXIT_REASONS
            inv_code = str(row.get('失效原因') or '')
            is_inv = state == '訊號失效' and inv_code and inv_code != '逾時取消' and '逾時' not in str(row.get('訊號失效原因') or '')
            if not (is_stop or is_inv):
                continue
            ev_dt = parse_tw_time(row.get('結案時間') if is_stop else row.get('訊號失效時間'))
            if ev_dt is None:
                continue
            _, ev_bar_end = current_bar_bounds(ev_dt, tf)
            if ev_bar_end is None:
                ev_bar_end = ev_dt
            unlock = ev_bar_end + timedelta(minutes=cd_bars * bar_minutes)
            if b_start < unlock:
                rem = max(1, int(math.ceil((unlock - b_start).total_seconds() / (bar_minutes * 60))))
                return {
                    'blocked': True,
                    'same_bar_locked': False,
                    'remaining_bars': rem,
                    'reason': f'冷卻中（剩餘 {rem} 根 K 棒）',
                    'lock_record': row,
                    'unlock_time': unlock.isoformat(),
                }

    return {'blocked': False, 'same_bar_locked': False, 'remaining_bars': 0, 'reason': '', 'lock_record': None, 'unlock_time': None}


def check_rt_entry_step(row, quote, ts, price, sign, tick, slip, cfg):
    """Evaluate one ordered update for an IG8 15M/60M waiting plan.

    Returns tuple:
      - ('enter', fill_price, trigger_mode)
      - ('wait', category, detail)
      - ('invalidate', fail_code, detail)
    """
    expected = int(round(float(row.get('預期整數觸發價', row['進場價']))))
    stop = float(row['停損價'])
    target = float(row['目標價'])
    is_15m = row.get('計畫類型') == '日線／15分K'
    risk = abs(expected - stop)
    cap = float(cfg['rt_15m_max_chase_points'] if is_15m else cfg['rt_60m_max_chase_points'])
    max_chase = max(3.0, min(risk * float(cfg['rt_max_chase_r']), cap))
    req_n = int(cfg['rt_15m_confirm_updates'] if is_15m else cfg['rt_60m_confirm_updates'])
    rt_slip = max(float(slip or 0.0), float(tick or 1.0) * int(cfg.get('rt_entry_slippage_ticks', 2)))
    mode = str(row.get('觸發方式') or '即時突破')

    # 1. Pre-entry hard stop breach
    if sign * (price - stop) <= 0:
        return ('invalidate', '觸及停損', f'訊號失效（未進場前觸及停損價 {int(round(stop)):,d}）')

    # 2. Session / settlement / macro blackout
    no_new_reason = str(quote.get('禁開新倉原因') or '').strip()
    if no_new_reason:
        code = '事件禁開' if ('重大數據' in no_new_reason or '結算' in no_new_reason) else '收盤禁開'
        return ('invalidate', code, f'訊號失效（{no_new_reason}）')

    # 3. Counter-trend filter switch
    if quote.get('逆大週期濾除'):
        return ('invalidate', '與大週期逆向', '訊號失效（與大週期逆向濾除）')

    created = parse_tw_time(row.get('建立時間'))
    sec_time = parse_tw_time(quote.get('次級收K時間'))
    sec_close = _finite_float(quote.get('次級收K價'))
    sec_confirmed = (
        sec_time is not None and sec_close is not None
        and (created is None or sec_time > created)
        and sign * (sec_close - expected) >= 0
    )

    token = str(quote.get('更新批號') or f"{quote.get('串流識別', '')}:{quote.get('序號', ts.isoformat())}")
    prog = row.setdefault('確認進度', {})
    delta = sign * (price - expected)

    if mode == '回測限價':
        if sign * (price - target) >= 0:
            return ('invalidate', '逾時取消', '訊號失效（未回測限價即已達目標）')
        if delta <= 0:
            prog['已觸回測位'] = True
        if not prog.get('已觸回測位'):
            return ('wait', '未觸價', f'等待回測限價 {expected:,d}')
        if delta > max_chase:
            return ('invalidate', '滑價過大', f'訊號失效（滑價過大：偏離 {delta:g} 點，上限 {max_chase:g} 點）')
        if sec_confirmed and delta >= 0:
            base_px = max(price, expected) if sign > 0 else min(price, expected)
            fill = base_px + sign * rt_slip
            if sign * (target - fill) <= 0:
                return ('invalidate', '滑價過大', '訊號失效（滑價過大：成交價已逾目標）')
            return ('enter', float(fill), '回測限價')
        tokens = list(prog.get('批號') or [])
        if token not in tokens:
            tokens.append(token)
        prog['批號'] = tokens[-req_n:]
        if len(tokens) < req_n:
            return ('wait', '未滿確認次數', f'回測確認中（{len(tokens)}/{req_n}）')
        base_px = max(price, expected) if sign > 0 else min(price, expected)
        fill = base_px + sign * rt_slip
        if sign * (target - fill) <= 0:
            return ('invalidate', '滑價過大', '訊號失效（滑價過大：成交價已逾目標）')
        return ('enter', float(fill), '回測限價')

    # Default: 即時突破
    if delta > max_chase:
        return ('invalidate', '滑價過大', f'訊號失效（滑價過大：偏離 {delta:g} 點，上限 {max_chase:g} 點）')

    chop_reason = str(quote.get('盤整濾網阻擋') or '').strip()
    if chop_reason:
        prog['批號'] = []
        return ('wait', '盤整濾網', chop_reason)

    if sec_confirmed and delta >= 0:
        base_px = max(price, expected) if sign > 0 else min(price, expected)
        fill = base_px + sign * rt_slip
        if sign * (target - fill) <= 0:
            return ('invalidate', '滑價過大', '訊號失效（滑價過大：成交價已逾目標）')
        return ('enter', float(fill), '次級確認')

    if delta < 0:
        prog['批號'] = []
        return ('wait', '未觸價', f'等待觸價（確切觸發價 {expected:,d}）')

    tokens = list(prog.get('批號') or [])
    if token not in tokens:
        tokens.append(token)
    prog['批號'] = tokens[-req_n:]
    if len(tokens) < req_n:
        return ('wait', '未滿確認次數', f'未滿確認次數（{len(tokens)}/{req_n}）')

    base_px = max(price, expected) if sign > 0 else min(price, expected)
    fill = base_px + sign * rt_slip
    if sign * (target - fill) <= 0:
        return ('invalidate', '滑價過大', '訊號失效（滑價過大：成交價已逾目標）')
    return ('enter', float(fill), '即時突破')


def stage_badge(row, *, cooldown_info=None, filter_reason='', window_expired=False):
    """Map persisted state to monotonic actionable stage label (never redundant intermediate wording)."""
    cd = cooldown_info if isinstance(cooldown_info, dict) else {}
    if row and isinstance(row, dict):
        state = row.get('狀態')
        entered = row.get('模擬進場價') is not None
        if state == '已平倉':
            if cd.get('blocked'):
                return {'stage': '已平倉（冷卻中）', 'color': '#fbbf24', 'reason': cd.get('reason') or '冷卻中'}
            return {'stage': '已平倉', 'color': '#94a3b8', 'reason': str(row.get('出場原因') or '已平倉')}
        if state == '訊號失效':
            reason = str(row.get('失效原因') or row.get('訊號失效原因') or '訊號失效')
            if cd.get('blocked') and not cd.get('same_bar_locked'):
                reason = f"{reason}｜{cd.get('reason')}"
            return {'stage': '訊號失效', 'color': '#fbbf24', 'reason': reason}
        if entered and state in ('模擬持倉', '監控中斷', '資料不足'):
            fill = _finite_float(row.get('模擬進場價'))
            floor = _finite_float(row.get('保利價'))
            sign = 1 if row.get('方向') in ('多頭', '偏多') else -1
            if floor is not None and fill is not None and sign * (floor - fill) >= 0:
                return {'stage': '啟動保利', 'color': '#40c4ff', 'reason': f'保利價 {int(round(floor)):,d}'}
            if row.get('執行階段') == '啟動保利':
                return {'stage': '啟動保利', 'color': '#40c4ff', 'reason': str(row.get('保利狀態') or '保利中')}
            return {'stage': '已鎖定進場', 'color': '#ff4b4b' if sign > 0 else '#00c853', 'reason': f'成交價 {int(round(fill)):,d}' if fill is not None else ''}
        wait_reason = str(row.get('最後進場等待原因') or filter_reason or '').strip()
        if wait_reason == '尚未確認成交':
            wait_reason = ''
        return {'stage': '等待觸價', 'color': '#67e8f9', 'reason': wait_reason}

    if cd.get('blocked'):
        label = '已平倉（冷卻中）' if cd.get('same_bar_locked') or (cd.get('lock_record') or {}).get('狀態') == '已平倉' else '訊號失效'
        return {'stage': label, 'color': '#fbbf24', 'reason': cd.get('reason') or '冷卻中'}
    if window_expired:
        return {'stage': '訊號失效', 'color': '#fbbf24', 'reason': '逾時取消（窗口已結束）'}
    if filter_reason:
        return {'stage': '等待觸價', 'color': '#fbbf24', 'reason': filter_reason}
    return {'stage': '等待觸價', 'color': '#67e8f9', 'reason': ''}


def record_matches_plan_source(row, plan_source):
    """Strictly isolate index plan records from stock/futures/option dropdowns."""
    if not isinstance(row, dict):
        return False
    if not plan_source or plan_source == '全部':
        return True
    src = str(row.get('計畫來源') or '')
    if plan_source == '指數操作計畫':
        if src != '指數操作計畫':
            return False
        if row.get('選擇權腿') or row.get('商品類型') == '選擇權':
            return False
        kind = str(row.get('計畫類型') or '')
        if kind and kind not in TIMEFRAME_LABELS:
            return False
        return True
    effective_src = src or ('選擇權操作計畫' if row.get('選擇權腿') else '股期戰略室')
    return effective_src == plan_source


def invalidation_archive_rows(records):
    """Aggregate invalidated plans by timeframe/version/reason (excluded from win-rate denominator)."""
    counts = {}
    for row in records or ():
        if not isinstance(row, dict) or row.get('狀態') != '訊號失效':
            continue
        tf = display_timeframe(row) or '未分類'
        ver = str(row.get('策略版本') or '')
        reason = str(row.get('失效原因') or row.get('訊號失效原因') or '未分類')
        key = (tf, ver, reason)
        counts[key] = counts.get(key, 0) + 1
    rows = [
        {'週期': tf, '策略版本': ver, '失效原因': reason, '筆數': cnt, '計入勝率分母': '否'}
        for (tf, ver, reason), cnt in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return rows
