import json
import threading
from datetime import datetime, timedelta

import pytest

import index_policy as policy
import short_wave_v4 as wave4
from model_tracking import ModelTracker, advance, entry_quality_reason, new_trade
from test_core_calculations import load_app_symbols
from test_index_policy import at, plan, step


def _ig5_settings(**overrides):
    cfg = dict(policy.current(), revision=5, night_start_r=0.75, night_trail_r=0.55)
    cfg.update(overrides)
    return cfg


def _held_ig5(sign, aligned=True, settings=None):
    cfg = settings or _ig5_settings()
    signal = plan(policy.KINDS[0], sign, aligned=aligned, night=True, settings=cfg)
    row = step(new_trade(signal), 1, 40000 + sign)
    if aligned:
        row = step(row, 2, 40000 + sign * 2)
    else:
        for sec, delta in ((1, 1), (2, 0), (3, 1), (4, 2), (5, 2)):
            row = step(new_trade(signal) if sec == 1 else row, sec, 40000 + sign * delta)
    return signal, row


def test_ig5_policy_validation(tmp_path, monkeypatch):
    cfg = _ig5_settings()
    path = tmp_path / 'policy.json'
    monkeypatch.setattr(policy, 'FILE', path)
    policy._read.cache_clear()
    path.write_text(json.dumps(cfg), encoding='utf8')
    loaded = policy.current()
    assert loaded['revision'] == 5
    assert loaded['tag'].startswith('IG5-')
    for bad in (
        dict(cfg, ema_clear_atr=0),
        dict(cfg, ema_clear_atr=0.6),
        dict(cfg, same_dir_cooldown_seconds=59),
        dict(cfg, same_dir_cooldown_seconds=901),
        dict(cfg, short_chase_r=0.04),
        dict(cfg, short_chase_r=0.26),
        dict(cfg, published_chase_ticks=0),
        dict(cfg, published_chase_ticks=2.5),
        dict(cfg, published_chase_ticks=11),
    ):
        policy._read.cache_clear()
        path.write_text(json.dumps(bad), encoding='utf8')
        assert policy.current() is None


@pytest.mark.parametrize('sign', [1, -1])
def test_ig5_blocks_at_ema5_and_misaligned_dual_tf(sign):
    ns = load_app_symbols('prepare_short_wave_spec', 'short_wave_reversal',
                          'SHORT_WAVE_REVERSAL_ATR', '_safe_number')
    prepare = ns['prepare_short_wave_spec']
    direction = '偏多' if sign > 0 else '偏空'
    other = '偏空' if sign > 0 else '偏多'
    cfg = _ig5_settings()
    draft = dict(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg),
                 進場許可=True, 進場價=40000, 停損價=40000 - sign * 45, 目標價=40000 + sign * 90)
    base_snap = dict(
        fresh=True,
        live_price=40000,
        live_snapshot={'contract_code': 'TMFJ6'},
        decision_time='2026-12-22T20:05:00+08:00',
        short_wave_trading_day='2026-12-22',
        short_wave_direction=direction,
        hourly={'direction': '盤整'},
        intraday_state={'is_up_bar': sign > 0, 'is_down_bar': sign < 0},
        short_wave={
            'ema_fast': 40000 - sign * 10,
            'ema_slow': 40000 - sign * 15,
            'atr': 100.0,
            'previous_close': 40000 - sign * 2,
            'completed_bar_end': '2026-12-22T20:05:00+08:00',
        },
    )
    # Valid dual-aligned + clear of EMA5 passes (even when H1 is 盤整).
    spec = prepare([draft], [], dict(base_snap), {}, True)
    assert spec is not None and spec['短波雙週期同向']

    # Misaligned 15m blocks.
    bad_tf = dict(base_snap, intraday_state={'is_up_bar': sign < 0, 'is_down_bar': sign > 0})
    assert prepare([draft], [], bad_tf, {}, True) is None
    assert '15 分' in bad_tf['short_wave_permission']

    # Previous close on wrong side of EMA5 blocks.
    bad_close = dict(base_snap, short_wave={**base_snap['short_wave'], 'previous_close': 40000 - sign * 12})
    assert prepare([draft], [], bad_close, {}, True) is None
    assert 'EMA5' in bad_close['short_wave_permission']

    # Entry too close to EMA5 (< max(2, 0.08*100) = 8) blocks.
    near_ema = dict(base_snap, short_wave={**base_snap['short_wave'], 'ema_fast': 40000 - sign * 7,
                                            'ema_slow': 40000 - sign * 12, 'previous_close': 40000 - sign * 2})
    assert prepare([draft], [], near_ema, {}, True) is None
    assert 'EMA5' in near_ema['short_wave_permission']

    # Opposite direction snap also fails dual alignment.
    bad_dir = dict(base_snap, short_wave_direction=other)
    assert prepare([draft], [], bad_dir, {}, True) is None


@pytest.mark.parametrize('sign', [1, -1])
def test_ig5_pullback_tolerance_preserves_ema5_clearance(sign):
    ns = load_app_symbols('get_cached_short_wave_plan')
    cache, lock = {'short_wave': {}}, threading.Lock()
    ns['get_shared_market_data_cache'] = lambda: (cache, lock)
    direction = '偏多' if sign > 0 else '偏空'

    # Above EMA5 floor -> pulls closer (1000 -> 991 / 1009).
    far = {'entry': 1000, 'stop': 1000 - sign * 30, 'target': 1000 + sign * 60,
           'ema_fast': 1000 - sign * 15, 'ema_slow': 1000 - sign * 20,
           'atr': 60, 'risk': 30, 'latest': 1000 - sign * 8, 'momentum_ready': False}
    ns['calculate_short_wave_plan'] = lambda *a, **k: dict(far)
    out = ns['get_cached_short_wave_plan'](object(), direction, max_age_seconds=-1, precise=True)
    assert out['entry'] == 1000 - sign * 9

    # Already inside EMA5 clearance -> must not pull back closer to EMA5.
    tight = {**far, 'entry': 1000, 'ema_fast': 1000 - sign * 4, 'ema_slow': 1000 - sign * 10}
    ns['calculate_short_wave_plan'] = lambda *a, **k: dict(tight)
    out_tight = ns['get_cached_short_wave_plan'](object(), direction, max_age_seconds=-1, precise=True)
    assert out_tight['entry'] == 1000


@pytest.mark.parametrize('sign', [1, -1])
def test_ig5_same_dir_cooldown_vs_fast_reversal(tmp_path, sign):
    direction = '偏多' if sign > 0 else '偏空'
    opposite = '偏空' if sign > 0 else '偏多'
    cfg = _ig5_settings()
    end = '2026-12-22T20:00:00+08:00'
    t = lambda s: (datetime.fromisoformat(end) + timedelta(seconds=s)).isoformat()

    def ctx(side, bar_sec, aligned=False):
        return {'方向': side, '短波完成K': t(bar_sec), '短波共振': aligned,
                '條件快照': {'指數規則': cfg}}

    h1 = wave4.streak([{'狀態': '已平倉', '出場原因': '停損', '結案時間': end, '方向': direction}])
    assert h1['last_failure_direction'] == direction
    assert '180 秒' in wave4.cooldown(h1, t(179), ctx(direction, 300))
    assert '新 5 分 K' in wave4.cooldown(h1, t(180), ctx(direction, 0))
    assert not wave4.cooldown(h1, t(180), ctx(direction, 180))
    # Opposite reversal still uses 30s.
    assert '30 秒' in wave4.cooldown(h1, t(29), ctx(opposite, 0))
    assert not wave4.cooldown(h1, t(30), ctx(opposite, 0))

    h2 = wave4.streak([{'狀態': '已平倉', '出場原因': '突破失敗', '結案時間': end, '方向': direction},
                       {'狀態': '已平倉', '出場原因': '停損', '結案時間': t(-60), '方向': direction}])
    assert '300 秒' in wave4.cooldown(h2, t(299), ctx(direction, 300))
    assert not wave4.cooldown(h2, t(300), ctx(direction, 300))
    assert not wave4.cooldown(h2, t(30), ctx(opposite, 0))

    h3 = wave4.streak([{'狀態': '已平倉', '出場原因': '停損', '結案時間': end, '方向': direction}] * 3)
    assert '新 5 分 K' in wave4.cooldown(h3, t(300), ctx(direction, 0, aligned=True))
    assert '三週期共振' in wave4.cooldown(h3, t(300), ctx(direction, 300, aligned=False))
    assert not wave4.cooldown(h3, t(300), ctx(direction, 300, aligned=True))

    # DB-side enforcement in ModelTracker.process uses $.方向.
    tracker = ModelTracker(tmp_path / 'ig5_cool.db', start=False)
    closed = dict(new_trade(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg)),
                  狀態='已平倉', 出場原因='停損', 模擬進場價=40000, 結案時間=at(0))
    with tracker.write_db() as db:
        tracker.store(db, closed)

    same_early = dict(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg),
                      計畫發布時間=at(60), 來源時間=at(60), 短波完成K=at(300))
    rev_ok = dict(plan(policy.KINDS[0], -sign, aligned=True, night=True, settings=cfg),
                  計畫發布時間=at(60), 來源時間=at(60), 短波完成K=at(300))
    tracker.process([same_early], {})
    assert len(tracker.records()) == 1
    tracker.process([rev_ok], {})
    assert len(tracker.records()) == 2 and tracker.records()[-1]['方向'] == opposite


@pytest.mark.parametrize('sign', [1, -1])
def test_ig5_tighter_chase_015r_and_published_past_retest(tmp_path, sign):
    cfg5 = _ig5_settings()
    cfg4 = dict(cfg5, revision=4)
    # 99pt risk * 0.15 = 14.85pt -> 14pt allowed, 15pt rejected for IG5; IG4 & 15m/60m allow up to 24pt.
    s5 = new_trade(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg5))
    s4 = new_trade(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg4))
    m15 = new_trade(plan(policy.KINDS[1], sign, aligned=True, settings=cfg5))
    assert not entry_quality_reason(s5, 40000 + sign * 14)
    assert '0.15R' in entry_quality_reason(s5, 40000 + sign * 15)
    assert not entry_quality_reason(s4, 40000 + sign * 20)
    assert not entry_quality_reason(m15, 40000 + sign * 20)

    # DB-stored 追價界線 respects 0.15R.
    tracker = ModelTracker(tmp_path / 'chase.db', start=False)
    tracker.process([plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg5)], {})
    stored = tracker.records()[0]
    assert sign * (stored['追價界線'] - stored['進場價']) == 14

    # attach() sets 發布已過價 only for short-wave IG5 when live price >= entry + published_chase_ticks.
    draft_past = plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg5)
    draft_15 = plan(policy.KINDS[1], sign, aligned=True, settings=cfg5)
    snap_past = dict(live_price=40000 + sign * 2, short_wave={'ema_fast': 40000 - sign * 10, 'atr': 50})
    policy.attach([draft_past, draft_15], snap_past, cfg5)
    assert draft_past['條件快照']['發布已過價'] is True
    assert '發布已過價' not in draft_15['條件快照']

    # Published-past plan refuses immediate [+3, +3] breakout and requires pullback -> reclaim -> hold -> night confirm.
    row = new_trade(draft_past)
    for sec in (1, 2):
        row = step(row, sec, 40000 + sign * 3)
        assert not row.get('模擬進場價')
    for sec, delta in ((3, 0), (4, 1), (5, 2)):
        row = step(row, sec, 40000 + sign * delta)
        assert not row.get('模擬進場價')
    row = step(row, 6, 40000 + sign * 2)
    assert row['模擬進場價'] == 40000 + sign * 3

    # Fresh un-crossed plan enters cleanly on normal 2-tick night confirmation.
    draft_ok = plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg5)
    policy.attach([draft_ok], dict(snap_past, live_price=40000 - sign), cfg5)
    assert draft_ok['條件快照']['發布已過價'] is False
    ok_row = step(new_trade(draft_ok), 1, 40000 + sign)
    assert not ok_row.get('模擬進場價')
    ok_row = step(ok_row, 2, 40000 + sign * 2)
    assert ok_row['模擬進場價'] == 40000 + sign * 3


@pytest.mark.parametrize('sign', [1, -1])
def test_ig5_resonance_skips_early_cover_and_uses_stepped_floor(sign):
    import math
    _, row = _held_ig5(sign, aligned=True)
    assert row['進場共振'] is True
    fill, risk = row['模擬進場價'], row['初始風險']
    assert risk == 102
    # Two ticks at 0.40R and 0.60R must NOT trigger IG4 early cover.
    for sec, mult in ((3, 0.40), (4, 0.40), (5, 0.60), (6, 0.60)):
        row = step(row, sec, fill + sign * math.ceil(mult * risk))
        assert not row.get('保利價')
    # 0.75R triggers cost+1t floor.
    row = step(row, 7, fill + sign * math.ceil(0.75 * risk))
    cost_floor = row['保利價']
    assert 0 < sign * (cost_floor - fill) < 10
    # 1.00R -> 0.40R, 1.30R -> 0.70R, 1.60R -> peak - 0.55R.
    for sec, mult, expected_r in ((8, 1.00, 0.40), (9, 1.30, 0.70), (10, 1.60, None)):
        peak = math.ceil(mult * risk)
        row = step(row, sec, fill + sign * peak)
        target_dist = (peak - 0.55 * risk) if expected_r is None else (expected_r * risk)
        assert sign * (row['保利價'] - fill) == pytest.approx(target_dist, abs=1)
    best = row['保利價']
    assert step(row, 11, fill + sign * math.ceil(1.20 * risk))['保利價'] == best

    # Non-resonant IG5 also skips 0.40R early cover, starts at 0.45R, steps 0.90->0.40, 1.25->0.70, 1.60->peak-0.50R.
    _, weak = _held_ig5(sign, aligned=False)
    assert weak['進場共振'] is False
    wfill, wrisk = weak['模擬進場價'], weak['初始風險']
    weak = step(weak, 6, wfill + sign * math.floor(0.40 * wrisk))
    weak = step(weak, 7, wfill + sign * math.floor(0.40 * wrisk))
    assert not weak.get('保利價')
    weak = step(weak, 8, wfill + sign * math.ceil(0.45 * wrisk))
    assert 0 < sign * (weak['保利價'] - wfill) < 10
    for sec, mult, expected_r in ((9, 0.90, 0.40), (10, 1.25, 0.70), (11, 1.60, None)):
        peak = math.ceil(mult * wrisk)
        weak = step(weak, sec, wfill + sign * peak)
        target_dist = (peak - 0.50 * wrisk) if expected_r is None else (expected_r * wrisk)
        assert sign * (weak['保利價'] - wfill) == pytest.approx(target_dist, abs=1)

    # Protection card distinguishes IG4 vs IG5.
    ns = load_app_symbols('index_plan_protection_card', 'model_protection_text')
    ig5_res = dict(new_trade(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=_ig5_settings())),
                   狀態='模擬持倉', 保利狀態='未啟動', 模擬進場價=fill, 初始風險=risk, 進場共振=True)
    ig5_weak = dict(ig5_res, 進場共振=False)
    ig4_row = dict(ig5_res, 條件快照={'指數規則': _ig5_settings(revision=4)})
    assert '0.75R' in ns['index_plan_protection_card'](ig5_res)['detail']
    assert '護本' not in ns['index_plan_protection_card'](ig5_res)['detail']
    assert '0.45R' in ns['index_plan_protection_card'](ig5_weak)['detail']
    assert '兩筆 0.4R 護本' in ns['index_plan_protection_card'](ig4_row)['detail']


@pytest.mark.parametrize('sign', [1, -1])
def test_ig5_preserves_ig4_and_15m_60m_isolation(tmp_path, sign):
    cfg4 = _ig5_settings(revision=4)
    cfg5 = _ig5_settings(revision=5)
    old_sig = plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg4)
    old_sig['條件快照']['指數規則']['tag'] = 'IG4-legacy01'
    held_ig4 = step(step(new_trade(old_sig), 1, 40000 + sign), 2, 40000 + sign * 2)
    fill = held_ig4['模擬進場價']
    held_ig4 = step(held_ig4, 3, fill + sign * 42)
    assert not held_ig4.get('保利價')
    held_ig4 = step(held_ig4, 4, fill + sign * 42)
    assert sign * (held_ig4['保利價'] - fill) > 0

    # Pending IG4 plan retires when IG5 quote arrives.
    tracker = ModelTracker(tmp_path / 'retire.db', start=False)
    tracker.process([old_sig], {})
    key = '期貨|' + old_sig['商品鍵']
    tracker.process([], {key: dict(交易日=old_sig['交易日'], 來源時間=at(5), 有效=True,
                                   價格=40000, 串流識別='tmf', 序號=1, 指數版本=cfg5['tag'], 進場許可=True)})
    assert tracker.records()[0]['狀態'] == '訊號失效'
    assert '升版' in tracker.records()[0]['訊號失效原因']

    # 15m and 60m keep 0.25R chase limit and ignore short-wave IG5 floor.
    for kind in policy.KINDS[1:]:
        s = new_trade(plan(kind, sign, aligned=True, settings=cfg5))
        assert policy.short_v5(s) is None
        assert policy.short_chase_limit(s) == 0.25
        m_row = step(s, 1, 40000)
        assert not m_row.get('保利價')
        m_fill = m_row['模擬進場價']
        m_row = step(m_row, 2, m_fill + sign * 200)
        assert sign * (m_row['保利價'] - m_fill) == pytest.approx(80, abs=1)
