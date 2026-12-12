"""Micro futures 5-minute rules. No UI, storage, market or clock access."""

import pandas as pd


def enabled(row):
    return bool(row.get('短波鎖定') and str(row.get('策略版本')).endswith('-短波鎖定4'))


def context(snapshot, direction):
    wave = snapshot.get('short_wave') or {}
    intraday = snapshot.get('intraday_state') or {}
    hourly = (snapshot.get('hourly') or {}).get('direction')
    up = intraday.get('bullish_break') or intraday.get('is_up_bar')
    down = intraday.get('bearish_break') or intraday.get('is_down_bar')
    middle = '偏多' if up and not down else '偏空' if down and not up else None
    fast, slow = wave.get('ema_fast'), wave.get('ema_slow')
    aligned = (direction == snapshot.get('short_wave_direction') == middle == hourly
               and fast is not None and slow is not None and (fast >= slow if direction == '偏多' else fast <= slow))
    return {'短波共振': bool(aligned), '短波EMA5': fast, '短波完成K': wave.get('completed_bar_end')}


def streak(entered):
    stops = 0
    for trade in entered:
        if trade.get('狀態') != '已平倉' or trade.get('出場原因') != '停損':
            break
        stops += 1
        if stops == 3:
            break
    return {'stops': stops, 'last_stop': entered[0].get('結案時間') if stops else None}


def local(value):
    t = pd.Timestamp(value)
    return t.tz_localize('Asia/Taipei') if t.tzinfo is None else t.tz_convert('Asia/Taipei')


def cooldown(history, now, ctx):
    count = history.get('stops', 0)
    if not count:
        return ''
    end = local(history['last_stop'])
    if not now or pd.isna(end):
        return '等待停損時間確認'
    current = local(now)
    if count >= 3:
        bar = ctx.get('短波完成K')
        if not (bar and end < local(bar) <= current and ctx.get('短波共振')):
            return '連續停損，等新 5 分 K 與多週期同向'
    elif (current - end).total_seconds() < (60 if count == 1 else 180):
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


def weakness(row, quote, ts, price, sign):
    if row.get('資料缺口') or not row.get('進場時間'):
        return ''
    age = (ts - local(row['進場時間'])).total_seconds()
    peak = row['MFE(R)']
    row['動能偏弱'] = age >= 30 and peak < .25
    if age >= 60 and peak < .25 and sign * (price - row['進場價']) < 0:
        return '突破失敗'
    ema = quote.get('短波EMA5')
    if age >= 120 and peak < .5 and ema is not None and sign * (price - ema) < 0:
        return '跌破EMA5' if sign > 0 else '升破EMA5'
    return ''


def floor_distance(peak, risk, cost):
    if peak >= 2 * risk:
        return max(cost, peak - .8 * risk)
    for threshold, floor in ((1.5, .8), (1.3, .5), (1., .2)):
        if peak >= threshold * risk:
            return max(cost, floor * risk)
    return -.3 * risk
