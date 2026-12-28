"""Micro futures 5-minute rules. No UI, storage, market or clock access."""

import pandas as pd


NIGHT_VERSION = '-短波鎖定5'


def night(row):
    return bool(row.get('短波鎖定') and str(row.get('策略版本')).endswith(NIGHT_VERSION))


def night_session(now):
    return bool(now and (local(now).hour >= 15 or local(now).hour < 5))


def use_v5(row, now):
    # IG3 and later share the same publishing and admission policy across sessions.
    # Keep the clock-based selection only for legacy snapshots and rollback.
    cfg = (row.get('條件快照') or {}).get('指數規則') or {}
    return cfg.get('revision', 0) >= 3 or night_session(now)


def enabled(row):
    return bool(row.get('短波鎖定') and str(row.get('策略版本')).endswith(('-短波鎖定4', NIGHT_VERSION)))


def context(snapshot, direction):
    wave = snapshot.get('short_wave') or {}
    intraday = snapshot.get('intraday_state') or {}
    hourly_info = snapshot.get('hourly') or {}
    hourly = None if hourly_info.get('forming') else hourly_info.get('direction')
    up = intraday.get('bullish_break') or intraday.get('is_up_bar')
    down = intraday.get('bearish_break') or intraday.get('is_down_bar')
    bar_dir = '偏多' if up and not down else '偏空' if down and not up else None
    trend_dir = intraday.get('trend_direction')
    middle_match = (direction in ('偏多', '偏空')
                    and (direction == bar_dir or direction == trend_dir))
    fast, slow = wave.get('ema_fast'), wave.get('ema_slow')
    aligned = (middle_match and direction == snapshot.get('short_wave_direction')
               and fast is not None and slow is not None
               and (fast >= slow if direction == '偏多' else fast <= slow))
    return {'短波共振': bool(aligned and hourly == direction),
            '短波雙週期同向': bool(aligned), '短波小時方向': hourly,
            '短波EMA5': fast, '短波完成K': wave.get('completed_bar_end')}


def streak(entered):
    stops = 0
    for trade in entered:
        if trade.get('狀態') != '已平倉' or trade.get('出場原因') != '停損':
            break
        stops += 1
        if stops == 3:
            break
    failures = 0
    for trade in entered[:3]:
        if trade.get('狀態') != '已平倉' or trade.get('出場原因') not in ('停損','突破失敗','升破EMA5','跌破EMA5'):
            break
        failures += 1
    return {'stops': stops, 'last_stop': entered[0].get('結案時間') if stops else None,
            'failures': failures, 'last_failure': entered[0].get('結案時間') if failures else None,
            'last_failure_direction': entered[0].get('方向') if failures else None}


def local(value):
    t = pd.Timestamp(value)
    return t.tz_localize('Asia/Taipei') if t.tzinfo is None else t.tz_convert('Asia/Taipei')


def cooldown(history, now, ctx):
    count = history.get('stops', 0)
    v5 = use_v5(ctx, now)
    recent_stop = count > 0 and v5
    if v5 and history.get('failures', 0) > count:
        count = history['failures']
        history = dict(history, last_stop=history.get('last_failure'))
    if not count:
        return ''
    end = local(history['last_stop'])
    if not now or pd.isna(end):
        return '等待停損時間確認'
    current = local(now)
    cfg = (ctx.get('條件快照') or {}).get('指數規則') or {}
    if cfg.get('revision', 0) >= 5:
        bar = ctx.get('短波完成K')
        elapsed = (current - end).total_seconds()
        last_dir = history.get('last_failure_direction') or history.get('direction')
        same_dir = bool(ctx.get('方向') and last_dir == ctx.get('方向'))
        if same_dir:
            base_wait = cfg['same_dir_cooldown_seconds']
            if count == 1:
                wait = base_wait
            elif count == 2 or cfg.get('revision', 0) < 6:
                wait = min(360, round(base_wait * 5 / 3))
            else:
                wait = min(360, round(base_wait * 2))
            if elapsed < wait:
                return f'同向失敗冷卻 {wait} 秒'
        elif elapsed < 30:
            return '停損冷卻 30 秒' if recent_stop else '失敗冷卻 30 秒'
        if count >= 3:
            if not (bar and end < local(bar) <= current):
                return '連續失敗，等出場後新 5 分 K'
            if not ctx.get('短波共振'):
                if cfg.get('revision', 0) < 6:
                    return '連續失敗，等三週期共振'
                if not ctx.get('短波雙週期同向'):
                    return '等 5 分與 15 分 K 同向'
                hourly = ctx.get('短波小時方向')
                if hourly != '盤整':
                    return '60 分 K 逆向，等轉向或盤整' if hourly else '等完整 60 分 K'
            return ''
        if same_dir and not (bar and end < local(bar) <= current):
            return '同向失敗，等出場後新 5 分 K'
        return ''
    if recent_stop and (current - end).total_seconds() < 30:
        return '停損冷卻 30 秒'
    if count >= 3:
        bar = ctx.get('短波完成K')
        if not (bar and end < local(bar) <= current):
            return '連續失敗，等出場後新 5 分 K'
        if not ctx.get('短波共振'):
            if not v5:
                return '連續停損，等多週期同向'
            if not ctx.get('短波雙週期同向'):
                return '等 5 分與 15 分 K 同向'
            hourly = ctx.get('短波小時方向')
            if hourly != '盤整':
                return '60 分 K 逆向，等轉向或盤整' if hourly else '等完整 60 分 K'
    elif not recent_stop and (current - end).total_seconds() < (60 if count == 1 else 180):
        return '停損冷卻 60 秒' if count == 1 else '連續停損冷卻 180 秒'
    return ''


def retest(row, quote, delta, tick):
    # A retest, once required, cannot be bypassed by a later change of bias.
    if not row.get('短波共振') or not quote.get('短波共振'):
        row.setdefault('回測階段', '等突破')
    stage = row.get('回測階段')
    if not stage:
        return ''
    if stage == '等突破' and delta >= tick and quote.get('進場許可'):
        row['回測階段'] = '等回測'
    elif stage == '等回測' and delta <= 0:
        row['回測階段'] = '等再突破'
    elif stage == '等再突破' and delta >= tick:
        return ''
    return row['回測階段']


def night_confirmation(row, quote, ts, delta, tick):
    # A second, distinct allowed print must hold the breakout before paying the spread.
    previous = row.pop('夜盤突破證據', None)
    if delta < tick or not quote.get('進場許可'):
        return '等待突破'
    cfg = (row.get('條件快照') or {}).get('指數規則') or {}
    window = 15 if cfg.get('revision', 0) >= 6 else 5
    if previous and delta >= max(2*tick, previous['距離']) and previous['序號'] < quote['序號']:
        elapsed = (ts-local(previous['時間'])).total_seconds()
        if 0 <= elapsed <= window:
            return ''
    row['夜盤突破證據'] = {'時間':ts.isoformat(), '距離':delta, '序號':quote['序號']}
    return '等續強'


def night_floor(peak, risk, cost, tick):
    # Leave room for movement, but never round the cost floor down.
    return max(cost + tick, peak - (.5 if peak < 1.5*risk else .7) * risk)


def weakness(row, quote, ts, price, sign):
    if row.get('資料缺口') or not row.get('進場時間'):
        return ''
    age = (ts - local(row['進場時間'])).total_seconds()
    peak = row['MFE(R)']
    row['動能偏弱'] = age >= 30 and peak < .25
    cfg = (row.get('條件快照') or {}).get('指數規則') or {}
    v7 = cfg.get('revision', 0) >= 7
    break_s = cfg['short_weak_break_seconds'] if v7 else 60
    ema_s = cfg['short_weak_ema_seconds'] if v7 else 120
    if age >= break_s and peak < .25 and sign * (price - row['進場價']) < 0:
        return '突破失敗'
    ema = quote.get('短波EMA5')
    if age >= ema_s and peak < .5 and ema is not None and sign * (price - ema) < 0:
        return '跌破EMA5' if sign > 0 else '升破EMA5'
    return ''


def floor_distance(peak, risk, cost):
    if peak >= 2 * risk:
        return max(cost, peak - .8 * risk)
    for threshold, floor in ((1.5, .8), (1.3, .5), (1., .2)):
        if peak >= threshold * risk:
            return max(cost, floor * risk)
    return -.3 * risk


def apply_evidence_ema(state, contract, evidence):
    """As-of EMA5 using the same 30 five-minute closes for visible and retained positions.

    Keep only the previous completed bars per stream and the latest observed price
    per bucket. Never read a later close into an earlier buffered tick.
    """
    if not evidence:
        return
    from datetime import datetime
    from math import isfinite

    def bucket(dt):
        return dt.toordinal() * 288 + dt.hour * 12 + dt.minute // 5

    with state['lock']:
        aliases = state.get('aliases', {})
        code = aliases.get(contract, contract)
        epoch = state.get('model_stream_epoch', 0)
        history = next((v.get('data') for k, v in reversed(state.get('strategy_histories', {}).items())
                        if k[1] == 'futures' and aliases.get(k[0], k[0]) == code
                        and v.get('epoch', 0) == epoch and v.get('data') is not None
                        and not v['data'].empty), None)
        cache = state.setdefault('wave_closes', {})
        key = (code, epoch)
        if key not in cache and len(cache) >= 4:
            cache.pop(next(iter(cache)))
        bars = cache.setdefault(key, {})
        saved = dict(bars)
    closes = {}
    # The price history is replaced, never mutated by the stream callback.
    if history is not None and 'Close' in history:
        for dt, close in history['Close'].tail(160).items():
            if not pd.isna(close) and isfinite(close) and close > 0:
                closes[bucket(dt)] = float(close)
    closes.update({b: item[1] for b, item in saved.items()})
    updates = {}
    previous, baseline = None, None
    for tick in evidence:
        tick['短波EMA5'] = None
        if not tick.get('有效') or not tick.get('價格'):
            continue
        dt = datetime.fromisoformat(tick['來源時間'])
        b = bucket(dt)
        if b != previous:
            previous = b
            keys = sorted(k for k in closes if k < b)[-29:]
            baseline = None
            if len(keys) >= 14:
                baseline = closes[keys[0]]
                for k in keys[1:]:
                    baseline += (closes[k] - baseline) / 3
        price = float(tick['價格'])
        if baseline is not None:
            tick['短波EMA5'] = baseline + (price - baseline) / 3
        order = (dt.timestamp(), tick.get('序號') or 0)
        if order >= updates.get(b, ((0, 0),))[0]:
            updates[b] = (order, price)
            closes[b] = price
    with state['lock']:
        for b, item in updates.items():
            if item[0] >= bars.get(b, ((0, 0),))[0]:
                bars[b] = item
        if len(bars) > 32:
            for b in sorted(bars)[:-32]:
                bars.pop(b)
