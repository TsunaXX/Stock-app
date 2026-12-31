"""Versioned TMF simulation policy. No market I/O and no wall-clock decisions on fills."""
from functools import lru_cache
from datetime import datetime
import hashlib
import json
from pathlib import Path
import time

KINDS = ('短波5分K', '日線／15分K', '日線／60分K')
FILE = Path(__file__).with_suffix('.json')


@lru_cache(maxsize=2)
def _read(path, window):
    settings = json.loads(path.read_text(encoding='utf8'))
    delays = settings['failure_seconds']
    if not isinstance(settings, dict) or not isinstance(delays, list):
        raise ValueError('invalid index policy')
    if (type(settings['revision']) is not int or settings['revision'] < 1
            or len(delays) != 3 or not all(type(x) is int and 10 <= x <= 3600 for x in delays)
            or not 1 <= settings['hold_seconds'] <= 30
            or not 0 < settings['weak_peak_r'] <= .25
            or not 0 < settings['failure_loss_r'] < 1
            or not .5 <= settings['night_start_r'] <= 1
            or not .35 <= settings['night_trail_r'] <= 1
            or not 1 <= settings['trend_trail_r'] <= 2
            or not 0 < settings['reset_r'] < 1):
        raise ValueError('invalid index policy')
    if settings['revision'] >= 2 and not (
            .5 <= settings['extension_atr'] <= 3 and 60 <= settings['failure_window'] <= 1800
            and settings['failure_loss_r'] <= settings['fast_loss_r'] < 1
            and 0 < settings['fast_peak_r'] <= settings['weak_peak_r']
            and .3 <= settings['weak_floor_r'] <= .5):
        raise ValueError('invalid IG2 policy')
    if settings['revision'] >= 4 and not (
            0 < settings['early_cover_r'] <= settings['weak_floor_r']
            and 30 <= settings['retry_seconds'] <= settings['failure_window']
            and 0 < settings['retry_radius_r'] <= 1):
        raise ValueError('invalid IG4 policy')
    if settings['revision'] >= 5 and not (
            0 < settings['ema_clear_atr'] <= .5
            and 60 <= settings['same_dir_cooldown_seconds'] <= 900
            and .05 <= settings['short_chase_r'] <= .25
            and type(settings['published_chase_ticks']) is int
            and 1 <= settings['published_chase_ticks'] <= 10):
        raise ValueError('invalid IG5 policy')
    if settings['revision'] >= 6 and not (
            .35 <= settings['short_reduce_r'] < settings['night_start_r']
            and type(settings['short_min_confirm_seconds']) is int
            and 1 <= settings['short_min_confirm_seconds'] <= settings['hold_seconds']
            and 15 <= settings['max_short_risk_points'] <= 100
            and 1.2 <= settings['short_max_target_r'] <= 3.0):
        raise ValueError('invalid IG6 policy')
    if settings['revision'] >= 7 and not (
            0 < settings['max_short_risk_daily_atr'] <= .5
            and settings['max_short_risk_points'] <= settings['max_short_risk_cap_points'] <= 150
            and 1 <= settings['breakout_volume_ratio'] <= 3
            and .05 <= settings['short_chase_r'] <= settings['breakout_chase_r'] <= .5
            and .5 <= settings['breakout_publish_max_r'] <= 1.5
            and settings['extension_atr'] <= settings['breakout_extension_atr'] <= 3
            and settings['short_max_target_r'] <= settings['short_trend_max_target_r'] <= 4
            and .3 <= settings['trend_short_trail_r'] <= 1
            and type(settings['short_weak_break_seconds']) is int
            and 30 <= settings['short_weak_break_seconds'] <= 600
            and type(settings['short_weak_ema_seconds']) is int
            and 30 <= settings['short_weak_ema_seconds'] <= 600):
        raise ValueError('invalid IG7 policy')
    if settings['revision'] >= 8:
        def _valid_hhmm(value):
            if not isinstance(value, str) or len(value) != 5 or value[2] != ':':
                return False
            hh, mm = value[:2], value[3:]
            return hh.isdigit() and mm.isdigit() and 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59

        if not (
                type(settings['rt_15m_buffer_points']) is int and 0 <= settings['rt_15m_buffer_points'] <= 20
                and type(settings['rt_15m_confirm_updates']) is int and 1 <= settings['rt_15m_confirm_updates'] <= 10
                and type(settings['rt_60m_confirm_updates']) is int and 1 <= settings['rt_60m_confirm_updates'] <= 10
                and type(settings['rt_entry_slippage_ticks']) is int and 0 <= settings['rt_entry_slippage_ticks'] <= 10
                and .05 <= settings['rt_max_chase_r'] <= 1.0
                and 5 <= settings['rt_15m_max_chase_points'] <= 200
                and 5 <= settings['rt_60m_max_chase_points'] <= 300
                and 0 <= settings['rt_15m_min_atr'] <= 200
                and 0 <= settings['rt_15m_min_ema_slope'] <= 100
                and type(settings['rt_15m_max_vwap_crosses']) is int and 1 <= settings['rt_15m_max_vwap_crosses'] <= 20
                and .5 <= settings['rt_60m_wide_bar_atr'] <= 5.0
                and type(settings['rt_15m_cooldown_bars']) is int and 0 <= settings['rt_15m_cooldown_bars'] <= 10
                and type(settings['rt_60m_cooldown_bars']) is int and 0 <= settings['rt_60m_cooldown_bars'] <= 10
                and all(_valid_hhmm(settings[k]) for k in (
                    'rt_15m_day_no_new_hhmm', 'rt_15m_night_no_new_hhmm',
                    'rt_15m_day_close_hhmm', 'rt_15m_night_close_hhmm',
                    'rt_settlement_no_new_hhmm',
                ))
                and type(settings['rt_macro_blackout_minutes']) is int and 5 <= settings['rt_macro_blackout_minutes'] <= 240
                and .5 <= settings['rt_15m_breakeven_r'] <= 3.0
                and .2 <= settings['rt_15m_trail_r'] <= 2.0
                and .5 <= settings['rt_60m_breakeven_r'] <= 3.0
                and settings['rt_60m_breakeven_r'] < settings['rt_60m_step1_r'] < settings['rt_60m_step2_r'] <= 5.0
                and 0 < settings['rt_60m_step1_lock_r'] < settings['rt_60m_step2_lock_r'] < settings['rt_60m_step2_r']
                and .2 <= settings['rt_60m_trail_r'] <= 2.0):
            raise ValueError('invalid IG8 policy')
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:8]
    return dict(settings, tag=f"IG{settings['revision']}-{digest}")


def current():
    try:
        return _read(FILE, int(time.monotonic() // 5))
    except (OSError, KeyError, TypeError, ValueError):
        return None


def policy(row):
    if row.get('計畫來源') == '指數操作計畫' and row.get('計畫類型') in KINDS:
        return (row.get('條件快照') or {}).get('指數規則')


def adaptive(row):
    return (policy(row) or {}).get('revision', 0) >= 2


def attach(specs, snapshot, settings):
    import short_wave_v4
    intraday = snapshot.get('intraday_state') or {}
    up = intraday.get('bullish_break') or intraday.get('is_up_bar')
    down = intraday.get('bearish_break') or intraday.get('is_down_bar')
    middle = ('偏多' if up else '偏空') if bool(up) != bool(down) else None
    raw_hourly = snapshot.get('hourly') or {}
    hourly = {} if raw_hourly.get('forming') else raw_hourly
    for spec in specs:
        kind, direction = spec['計畫類型'], spec['方向']
        opposite = '偏空' if direction == '偏多' else '偏多'
        peers = (middle, hourly.get('direction')) if kind == KINDS[0] else (
            (hourly.get('direction'),) if kind == KINDS[1] else (middle,))
        aligned = short_wave_v4.context(snapshot, direction)['短波共振']
        bar = ((snapshot.get('short_wave') or {}).get('completed_bar_end') if kind == KINDS[0]
               else intraday.get('completed_bar_end') if kind == KINDS[1] else hourly.get('source_time'))
        spec['條件快照'] = dict(spec['條件快照'], 指數規則=settings, 逆勢=opposite in peers,
                            趨勢共振=aligned, 結構時間=str(bar or ''))
        channel = False
        if settings['revision'] >= 7 and kind == KINDS[0]:
            wave = snapshot.get('short_wave') or {}
            brk = intraday.get('bullish_break') if direction == '偏多' else intraday.get('bearish_break')
            channel = bool(aligned and (wave.get('volume_ratio') or 0) >= settings['breakout_volume_ratio'] and brk)
            if channel:
                spec['條件快照']['動能通道'] = True
            else:
                spec['條件快照'].pop('動能通道', None)
        if settings['revision'] >= 2:
            # A shared fast observation measures extension even for a slower plan.
            wave = snapshot.get('short_wave') or {}
            ema, atr = wave.get('ema_fast'), wave.get('atr')
            sign = 1 if direction == '偏多' else -1
            if ema and atr and atr > 0 and spec.get('進場價'):
                # Evaluate at the observed price; a distant daily level alone is not an extension.
                limit_atr = settings['breakout_extension_atr'] if channel else settings['extension_atr']
                spec['條件快照']['延伸'] = sign * ((snapshot.get('live_price') or spec['進場價']) - ema) >= limit_atr * atr
        if settings['revision'] >= 5 and kind == KINDS[0]:
            live = snapshot.get('live_price')
            sign = 1 if direction == '偏多' else -1
            if live and spec.get('進場價'):
                spec['條件快照']['發布已過價'] = sign * (live - spec['進場價']) >= settings['published_chase_ticks']


def confirm(row, quote, ts, delta, tick):
    """Require ordered evidence only for guarded plans."""
    cfg = policy(row)
    if not cfg or rt_rules(row):
        return ''
    ctx = row['條件快照']
    live = quote.get('條件快照') or {}
    if row.get('資料缺口'):
        return '行情不連續'
    adaptive_guard = adaptive(row)
    reverse = live.get('逆勢', ctx.get('逆勢'))
    extended = adaptive_guard and (ctx.get('延伸') or live.get('延伸'))
    published_past = bool(cfg['revision'] >= 5 and row.get('短波鎖定') and ctx.get('發布已過價'))
    stressed = (adaptive_guard and row.get('連敗重驗') is not None
                and ts <= datetime.fromisoformat(row['連敗截止']))
    if (row.get('逆勢確認') or {}).get('近價重試') and not stressed:
        row.pop('逆勢確認', None)
    required = extended or stressed or published_past
    if adaptive_guard and not (required or reverse or row.get('逆勢確認')):
        # Preserve the first advancing breakout. A fading touch from above/below
        # must first stop retreating before it can authorize an entry.
        prior = row.pop('突破前距離', None)
        seq, stream = quote.get('序號'), quote.get('串流識別')
        if stream and seq is not None and quote.get('進場許可'):
            row['突破前距離'] = [stream, seq, delta]
            if prior and prior[:2] == [stream, seq-1] and 0 <= delta < prior[2]:
                return '等止穩'
        return ''
    if not required and not reverse and live.get('趨勢共振') and not (adaptive_guard and row.get('逆勢確認')):
        row.pop('逆勢確認', None)
        return ''
    if not (required or reverse or row.get('逆勢確認')):
        return ''
    def reset():
        row['逆勢確認'] = {'階段': '等回測' if published_past else '等突破'}
    seq, stream = quote.get('序號'), quote.get('串流識別')
    if (not stream or seq is None or not quote.get('進場許可')
            or quote.get('許可方向', row['方向']) != row['方向']):
        reset()
        return '等同向許可'
    proof = row.setdefault('逆勢確認', {'階段': '等回測' if published_past else '等突破'})
    if (adaptive_guard and proof.get('階段') == '已守價' and proof.get('序號') == seq
            and proof.get('串流') == stream):
        return ''  # The re-entry candidate validates the same confirmed print.
    if proof.get('串流', stream) != stream or seq != proof.get('序號', seq-1) + 1:
        reset()
        proof = row['逆勢確認']
    if cfg['revision'] >= 4 and stressed and not (extended or reverse or published_past):
        proof['近價重試'] = True
    proof.update(串流=stream, 序號=seq)
    stage = proof['階段']
    if stressed and not (reverse or extended or published_past) and stage in ('等突破', '等回測') and delta >= tick and delta > row['連敗重驗']:
        proof.update(階段='等守價', 時間=ts.isoformat(), 收復距離=delta, 新突破=True)
        return '等守價'
    if stage == '等突破' and delta >= tick:
        proof['階段'] = '等回測'
    elif stage == '等回測' and delta <= 0:
        proof['階段'] = '等收復'
    elif stage in ('等收復', '等守價', '已守價'):
        elapsed = (ts - datetime.fromisoformat(proof['時間'])).total_seconds() if stage != '等收復' and proof.get('時間') else -1
        ig6_past = bool(cfg['revision'] >= 6 and published_past)
        hold_window = max(cfg['hold_seconds'], 15) if ig6_past else cfg['hold_seconds']
        if delta < tick:
            proof['階段'] = '等收復'
        elif ig6_past and stage == '已守價':
            return ''
        elif stage == '等收復' or not 0 <= elapsed <= hold_window:
            proof.update(階段='等守價', 時間=ts.isoformat(), 收復距離=delta)
        elif ig6_past and elapsed < cfg['short_min_confirm_seconds']:
            proof['階段'] = '等守價'
            proof['收復距離'] = min(proof.get('收復距離', delta), delta)
            return '等守價'
        elif adaptive_guard and delta < proof.get('收復距離', tick) + (tick if reverse else 0):
            # A retreat is not follow-through. Require another advancing print against the prior trend.
            if stressed and delta <= row['連敗重驗'] and proof.get('新突破'):
                proof.update(階段='等回測')
                return '等回測'
            proof.update(時間=ts.isoformat(), 收復距離=delta)
            return '等守價'
        else:
            proof['階段'] = '已守價'
            return ''
    return proof['階段']


def weakness(row, ts, entered, price, sign):
    cfg = policy(row)
    if not cfg or rt_rules(row) or row.get('資料缺口') or entered is None:
        return ''
    age = (ts-entered).total_seconds()
    delay = cfg['failure_seconds'][KINDS.index(row['計畫類型'])]
    adverse = sign * (row['進場價'] - price)
    weak = (age >= delay and row['MFE(R)'] < cfg['weak_peak_r']
            and adverse >= cfg['failure_loss_r'] * row['初始風險'])
    if adaptive(row) and age >= delay / 3 and row['MFE(R)'] < cfg['fast_peak_r']:
        weak = weak or adverse >= cfg['fast_loss_r'] * row['初始風險']
    prev = row.pop('弱勢序號', None)
    seq = row.get('最後序號')
    if weak and seq is not None and row.get('串流識別'):
        if prev == [row['串流識別'], seq - 1]:
            return '突破失敗'
        row['弱勢序號'] = [row['串流識別'], seq]
    return ''


def duplicate(last, spec):
    if (not last or last.get('狀態') != '訊號失效' or not policy(spec)
            or '策略升版' in str(last.get('訊號失效原因', ''))):
        return False
    return (all(last.get(k) == spec.get(k) for k in ('方向', '進場價', '目標價', '停損價'))
            and last.get('短波完成K') == spec.get('短波完成K'))


def trend(row):
    return policy(row) if row.get('進場共振') else None


def short_rules(row):
    cfg = policy(row)
    if (cfg and cfg.get('revision', 0) >= 4 and row.get('計畫類型') == KINDS[0]
            and row.get('短波鎖定') and str(row.get('策略版本')).endswith('-短波鎖定5')):
        return cfg


def short_v5(row):
    cfg = short_rules(row)
    return cfg if cfg and cfg.get('revision', 0) >= 5 else None


def short_v6(row):
    cfg = short_rules(row)
    return cfg if cfg and cfg.get('revision', 0) >= 6 else None


def short_v7(row):
    cfg = short_rules(row)
    return cfg if cfg and cfg.get('revision', 0) >= 7 else None


def short_chase_limit(row):
    cfg = short_v5(row)
    if short_v7(row) and (row.get('條件快照') or {}).get('動能通道'):
        return cfg['breakout_chase_r']
    return cfg['short_chase_r'] if cfg else .25


def short_chase_distance(row):
    risk = abs(row['進場價'] - row['停損價'])
    dist = risk * short_chase_limit(row)
    if short_v6(row) and row.get('跳動點'):
        dist = max(dist, 3 * float(row['跳動點']))
    return dist


def short_floor(row, peak, risk, cost, tick):
    cfg = short_v5(row)
    if not cfg or risk <= 0:
        return None
    base = cost + tick
    if cfg.get('revision', 0) >= 7 and row.get('進場共振'):
        if peak < .50 * risk:
            return None
        if peak < .70 * risk:
            return -0.45 * risk
        if peak < 1.00 * risk:
            return base
        if peak < 1.40 * risk:
            return max(base, 0.40 * risk)
        if peak < 1.75 * risk:
            return max(base, 0.80 * risk)
        return max(base, 0.80 * risk, peak - cfg['trend_short_trail_r'] * risk)
    if cfg.get('revision', 0) >= 6:
        if row.get('進場共振'):
            if peak < cfg['short_reduce_r'] * risk:
                return None
            if peak < cfg['night_start_r'] * risk:
                return -0.45 * risk
            if peak >= 1.35 * risk:
                return max(base, 0.60 * risk, peak - cfg['night_trail_r'] * risk)
            if peak >= 1.10 * risk:
                return max(base, 0.60 * risk)
            if peak >= 0.85 * risk:
                return max(base, 0.30 * risk)
            return base
        if peak < cfg['weak_floor_r'] * risk:
            return None
        if peak >= 1.25 * risk:
            return max(base, 0.55 * risk, peak - 0.45 * risk)
        if peak >= 0.95 * risk:
            return max(base, 0.55 * risk)
        if peak >= 0.70 * risk:
            return max(base, 0.25 * risk)
        return base
    if row.get('進場共振'):
        if peak >= 1.55 * risk:
            return max(base, peak - cfg['night_trail_r'] * risk)
        if peak >= 1.3 * risk:
            return max(base, .7 * risk)
        if peak >= risk:
            return max(base, .4 * risk)
        return base
    if peak >= 1.5 * risk:
        return max(base, peak - .5 * risk)
    if peak >= 1.25 * risk:
        return max(base, .7 * risk)
    if peak >= .9 * risk:
        return max(base, .4 * risk)
    return base


def cover_ready(row, sign, price, text):
    # Confirm against current ordered trades, never a historical high or a gap estimate.
    cfg = short_rules(row)
    if not cfg or cfg.get('revision', 0) >= 5:
        return False
    prev = row.pop('護本確認', None)
    seq, stream = row.get('最後序號'), row.get('串流識別')
    if (seq is None or not stream or row.get('資料缺口') or
            sign * (price - row['模擬進場價']) < cfg['early_cover_r'] * row['初始風險']):
        return False
    row['護本確認'] = [stream, seq, text]
    return bool(prev and prev[:2] == [stream, seq - 1] and
                0 < (datetime.fromisoformat(text) - datetime.fromisoformat(prev[2])).total_seconds()
                <= cfg['hold_seconds'])


def rt_rules(row):
    """Return IG8 policy dict iff row is an IG8 real-time locked 15M or 60M plan."""
    if not isinstance(row, dict):
        return None
    cfg = policy(row)
    if (cfg and cfg.get('revision', 0) >= 8 and row.get('計畫類型') in (KINDS[1], KINDS[2])
            and (row.get('即時鎖定') or (row.get('條件快照') or {}).get('即時鎖定'))):
        return cfg
    return None


def rt_15m(row):
    cfg = rt_rules(row)
    return cfg if cfg and row.get('計畫類型') == KINDS[1] else None


def rt_60m(row):
    cfg = rt_rules(row)
    return cfg if cfg and row.get('計畫類型') == KINDS[2] else None


def rt_chase_limit_points(row):
    """Max allowed adverse slippage past the integer trigger price for IG8 15M/60M."""
    cfg = rt_rules(row)
    if not cfg:
        return None
    risk = abs(float(row['進場價']) - float(row['停損價']))
    cap = float(cfg['rt_15m_max_chase_points'] if row.get('計畫類型') == KINDS[1] else cfg['rt_60m_max_chase_points'])
    return max(3.0, min(risk * float(cfg['rt_max_chase_r']), cap))


def rt_floor(row, peak, risk, cost, tick):
    """Compute IG8 profit-protection distance for 15M (swing) and 60M (stepped)."""
    cfg = rt_rules(row)
    if not cfg or risk <= 0:
        return None
    base = float(cost) + float(tick)
    is_15m = row.get('計畫類型') == KINDS[1]
    be_r = float(cfg['rt_15m_breakeven_r'] if is_15m else cfg['rt_60m_breakeven_r'])
    be_thresh = be_r * risk
    raw_fib = (row.get('條件快照') or {}).get('第一費波目標距離')
    try:
        fib_dist = float(raw_fib) if raw_fib is not None else None
    except (TypeError, ValueError):
        fib_dist = None
    if fib_dist is not None and fib_dist > base:
        be_thresh = min(be_thresh, fib_dist)
    if peak < be_thresh:
        return None
    if is_15m:
        trail = float(cfg['rt_15m_trail_r'])
        if peak < 1.5 * risk:
            return base
        if peak < 2.0 * risk:
            return max(base, 0.5 * risk, peak - trail * risk)
        return max(base, 1.0 * risk, peak - trail * risk)
    step1_r = float(cfg['rt_60m_step1_r'])
    step1_lock = float(cfg['rt_60m_step1_lock_r'])
    step2_r = float(cfg['rt_60m_step2_r'])
    step2_lock = float(cfg['rt_60m_step2_lock_r'])
    trail = float(cfg['rt_60m_trail_r'])
    if peak < step1_r * risk:
        return base
    if peak < step2_r * risk:
        return max(base, step1_lock * risk)
    return max(base, step2_lock * risk, peak - trail * risk)

