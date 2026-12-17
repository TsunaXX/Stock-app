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
            or not .5 <= settings['night_trail_r'] <= 1
            or not 1 <= settings['trend_trail_r'] <= 2
            or not 0 < settings['reset_r'] < 1):
        raise ValueError('invalid index policy')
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


def attach(specs, snapshot, settings):
    import short_wave_v4
    intraday = snapshot.get('intraday_state') or {}
    up = intraday.get('bullish_break') or intraday.get('is_up_bar')
    down = intraday.get('bearish_break') or intraday.get('is_down_bar')
    middle = ('偏多' if up else '偏空') if bool(up) != bool(down) else None
    hourly = snapshot.get('hourly') or {}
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


def confirm(row, quote, ts, delta, tick):
    """Countertrend only: ordered breakout, retest, then recovery and a held print."""
    cfg = policy(row)
    if not cfg:
        return ''
    ctx = row['條件快照']
    live = quote.get('條件快照') or {}
    if row.get('資料缺口'):
        return '行情不連續'
    if not live.get('逆勢', ctx.get('逆勢')) and live.get('趨勢共振'):
        row.pop('逆勢確認', None)
        return ''
    if not (live.get('逆勢', ctx.get('逆勢')) or row.get('逆勢確認')):
        return ''
    def reset():
        row['逆勢確認'] = {'階段': '等突破'}
    seq, stream = quote.get('序號'), quote.get('串流識別')
    if (not stream or seq is None or not quote.get('進場許可')
            or quote.get('許可方向', row['方向']) != row['方向']):
        reset()
        return '等同向許可'
    proof = row.setdefault('逆勢確認', {'階段': '等突破'})
    if proof.get('串流', stream) != stream or seq != proof.get('序號', seq-1) + 1:
        reset()
        proof = row['逆勢確認']
    proof.update(串流=stream, 序號=seq)
    stage = proof['階段']
    if stage == '等突破' and delta >= tick:
        proof['階段'] = '等回測'
    elif stage == '等回測' and delta <= 0:
        proof['階段'] = '等收復'
    elif stage in ('等收復', '等守價', '已守價'):
        if delta < tick:
            proof['階段'] = '等收復'
        elif stage == '等收復' or not 0 <= (ts-datetime.fromisoformat(proof['時間'])).total_seconds() <= cfg['hold_seconds']:
            proof.update(階段='等守價', 時間=ts.isoformat())
        else:
            proof['階段'] = '已守價'
            return ''
    return proof['階段']


def weakness(row, ts, entered, price, sign):
    cfg = policy(row)
    if not cfg or row.get('資料缺口') or entered is None:
        return ''
    age = (ts-entered).total_seconds()
    delay = cfg['failure_seconds'][KINDS.index(row['計畫類型'])]
    adverse = sign * (row['進場價'] - price)
    weak = (age >= delay and row['MFE(R)'] < cfg['weak_peak_r']
            and adverse >= cfg['failure_loss_r'] * row['初始風險'])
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
