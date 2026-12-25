"""IG6 micro-TMF 5-min rules, 15m reachability filter, wait-event throttling, and stream health tests."""
import json
import math
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import add_simulation
import index_policy as policy
import model_tracking as mt
import monitoring
import short_wave_v4 as wave4
from model_tracking import ModelTracker, advance, event, event_count, new_trade
from test_core_calculations import load_app_symbols
from test_index_policy import at, plan, step


IG6_POLICY = {"revision": 6, "ema_clear_atr": 0.08, "same_dir_cooldown_seconds": 180, "short_chase_r": 0.15, "published_chase_ticks": 2, "short_reduce_r": 0.5, "short_min_confirm_seconds": 2, "max_short_risk_points": 45, "short_max_target_r": 1.8, "early_cover_r": 0.4, "retry_seconds": 180, "retry_radius_r": 0.5, "extension_atr": 1.25, "failure_window": 600, "fast_loss_r": 0.35, "fast_peak_r": 0.12, "weak_floor_r": 0.45, "hold_seconds": 5, "failure_seconds": [30, 90, 360], "weak_peak_r": 0.15, "failure_loss_r": 0.25, "night_start_r": 0.7, "night_trail_r": 0.45, "trend_trail_r": 1.2, "reset_r": 0.15, "tag": "IG6-33c6aca0"}


def _ig6_settings(**overrides):
    cfg = dict(IG6_POLICY)  # Frozen IG6 fixture; index_policy.json is now IG7.
    cfg.update(overrides)
    return cfg


def _held_ig6(sign, aligned=True, settings=None):
    cfg = settings or _ig6_settings()
    signal = plan(policy.KINDS[0], sign, aligned=aligned, night=True, settings=cfg)
    row = step(new_trade(signal), 1, 40000 + sign)
    if aligned:
        row = step(row, 2, 40000 + sign * 2)
    else:
        for sec, delta in ((1, 1), (2, 0), (3, 1), (4, 2), (5, 2)):
            row = step(new_trade(signal) if sec == 1 else row, sec, 40000 + sign * delta)
    return signal, row


def test_ig6_policy_validation(tmp_path, monkeypatch):
    cfg = _ig6_settings()
    assert cfg['revision'] == 6
    assert cfg['tag'].startswith('IG6-')
    assert cfg['night_start_r'] == 0.7
    assert cfg['night_trail_r'] == 0.45
    assert cfg['max_short_risk_points'] == 45
    path = tmp_path / 'policy.json'
    monkeypatch.setattr(policy, 'FILE', path)
    for bad in (
        dict(cfg, short_reduce_r=0.3),
        dict(cfg, short_reduce_r=0.7),
        dict(cfg, short_min_confirm_seconds=0),
        dict(cfg, short_min_confirm_seconds=2.5),
        dict(cfg, short_min_confirm_seconds=6),
        dict(cfg, max_short_risk_points=14),
        dict(cfg, max_short_risk_points=101),
        dict(cfg, short_max_target_r=1.1),
        dict(cfg, short_max_target_r=3.1),
    ):
        policy._read.cache_clear()
        path.write_text(json.dumps(bad), encoding='utf8')
        assert policy.current() is None


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_count3_cooldown_bug_fixed(sign):
    direction = '偏多' if sign > 0 else '偏空'
    opposite = '偏空' if sign > 0 else '偏多'
    cfg6 = _ig6_settings()
    cfg5 = dict(cfg6, revision=5, night_start_r=0.75, night_trail_r=0.55)
    end = '2026-12-23T01:07:46+08:00'
    t = lambda s: (datetime.fromisoformat(end) + timedelta(seconds=s)).isoformat()

    def ctx(side, bar_sec, aligned=True, cfg=cfg6, dual=True, hourly='盤整'):
        return {'方向': side, '短波完成K': t(bar_sec), '短波共振': aligned,
                '短波雙週期同向': dual, '短波小時方向': hourly,
                '條件快照': {'指數規則': cfg}}

    h3 = wave4.streak([{'狀態': '已平倉', '出場原因': '停損', '結案時間': end, '方向': direction}] * 3)
    # Reproduce 01:07:46 -> 01:10:01 (135s) with new 5m bar and resonance.
    assert '360 秒' in wave4.cooldown(h3, t(135), ctx(direction, 134, aligned=True, cfg=cfg6))
    assert '360 秒' in wave4.cooldown(h3, t(359), ctx(direction, 300, aligned=True, cfg=cfg6))
    assert not wave4.cooldown(h3, t(360), ctx(direction, 300, aligned=True, cfg=cfg6))
    # IG6 allows 60m 盤整 when 5m+15m align after cooldown + new 5m bar.
    assert not wave4.cooldown(h3, t(360), ctx(direction, 300, aligned=False, cfg=cfg6, dual=True, hourly='盤整'))
    assert not wave4.cooldown(h3, t(30), ctx(opposite, 28, aligned=False, cfg=cfg6, dual=True, hourly='盤整'))
    # IG6 still blocks missing dual alignment, opposing 60m, or missing 60m.
    assert '5 分與 15 分 K 同向' in wave4.cooldown(h3, t(360), ctx(direction, 300, aligned=False, cfg=cfg6, dual=False, hourly='盤整'))
    assert '60 分 K 逆向' in wave4.cooldown(h3, t(360), ctx(direction, 300, aligned=False, cfg=cfg6, dual=True, hourly=opposite))
    assert '完整 60 分 K' in wave4.cooldown(h3, t(360), ctx(direction, 300, aligned=False, cfg=cfg6, dual=True, hourly=None))
    # IG5 also enforces its 300s cooldown on count >= 3 and keeps strict three-TF resonance.
    assert '300 秒' in wave4.cooldown(h3, t(135), ctx(direction, 134, aligned=True, cfg=cfg5))
    assert not wave4.cooldown(h3, t(300), ctx(direction, 300, aligned=True, cfg=cfg5))
    assert '三週期共振' in wave4.cooldown(h3, t(300), ctx(direction, 300, aligned=False, cfg=cfg5, dual=True, hourly='盤整'))
    # Opposite reversal enforces 30s even on count >= 3.
    assert '30 秒' in wave4.cooldown(h3, t(29), ctx(opposite, 28, aligned=True, cfg=cfg6))
    assert '新 5 分 K' in wave4.cooldown(h3, t(30), ctx(opposite, 0, aligned=True, cfg=cfg6))
    assert not wave4.cooldown(h3, t(30), ctx(opposite, 28, aligned=True, cfg=cfg6))


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_published_past_requires_min_confirm_seconds(sign):
    cfg = _ig6_settings()
    draft_past = plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg)
    snap_past = dict(live_price=40000 + sign * 2, short_wave={'ema_fast': 40000 - sign * 10, 'atr': 50})
    policy.attach([draft_past], snap_past, cfg)
    assert draft_past['條件快照']['發布已過價'] is True

    # Reproduce 0.94s bounce fill: must stay in 等守價 until >= 2s elapsed.
    row = new_trade(draft_past)
    for sec, delta in ((1.0, 0), (1.2, 1), (1.5, 2), (2.14, 2)):
        row = step(row, sec, 40000 + sign * delta)
        assert not row.get('模擬進場價')
    # Hold completes at 3.2s (elapsed 2.0s from 1.2s without resetting timer), enters 等續強;
    # second print at 3.5s confirms night_confirmation and fills.
    row = step(row, 3.2, 40000 + sign * 2)
    assert not row.get('模擬進場價') and row.get('夜盤突破證據')
    row = step(row, 3.5, 40000 + sign * 2)
    assert row.get('模擬進場價') == 40000 + sign * 3

    # Sticky 已守價 + 15s quiet-session window + micro-flicker (+2 -> +1) does not reset dwell timer.
    quiet = new_trade(draft_past)
    for sec, delta in ((1.0, 0), (1.2, 2), (1.5, 1)):
        quiet = step(quiet, sec, 40000 + sign * delta)
        assert not quiet.get('模擬進場價')
    assert quiet['逆勢確認']['時間'] == at(1.2)
    quiet = step(quiet, 3.2, 40000 + sign * 2)
    assert not quiet.get('模擬進場價')
    assert quiet['逆勢確認']['階段'] == '已守價' and quiet.get('夜盤突破證據')
    # Next print arrives 6.3s later (8.3s after 1.2s): stays 已守價 and fills via 15s window.
    quiet_filled = step(quiet, 9.5, 40000 + sign * 2)
    assert quiet_filled.get('模擬進場價') == 40000 + sign * 3

    # Dropping back to entry before filling still demotes to 等收復 and clears 夜盤突破證據.
    dropped = step(quiet, 5.0, 40000)
    assert not dropped.get('模擬進場價')
    assert dropped['逆勢確認']['階段'] == '等收復' and not dropped.get('夜盤突破證據')


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_completed_bar_volume_ratio_and_target_cap(sign):
    ns = load_app_symbols('calculate_short_wave_plan')
    idx = pd.date_range('2026-12-23 00:00:00', periods=20, freq='5min')
    base = 40000.0
    closes = [base + sign * i * 2 for i in range(20)]
    highs = [c + (80 if i == 15 else 5) for i, c in enumerate(closes)]
    lows = [c - (80 if i == 15 else 5) for i, c in enumerate(closes)]
    vols = [100.0] * 18 + [200.0, 0.0]  # Completed bar = 200, brand-new bar = 0
    df = pd.DataFrame({'Open': closes, 'High': highs, 'Low': lows, 'Close': closes, 'Volume': vols}, index=idx)
    ns['get_cached_index_minutes'] = lambda *a, **k: df
    direction = '偏多' if sign > 0 else '偏空'
    out = ns['calculate_short_wave_plan'](object(), direction, precise=True)
    assert out is not None
    # Volume ratio reads completed bar (iloc[-2] = 200 / mean(prior 19 bars)).
    expected_avg = sum(vols[:-1]) / len(vols[:-1])
    assert out['volume_ratio'] == pytest.approx(200.0 / expected_avg)
    # Target reward capped at ceil(risk * 1.8).
    assert abs(out['target'] - out['entry']) <= math.ceil(out['risk'] * 1.8)


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_prepare_blocks_wide_risk_and_over_chase(sign):
    ns = load_app_symbols('prepare_short_wave_spec', 'short_wave_reversal',
                          'SHORT_WAVE_REVERSAL_ATR', '_safe_number')
    prepare = ns['prepare_short_wave_spec']
    direction = '偏多' if sign > 0 else '偏空'
    cfg6 = _ig6_settings()
    cfg5 = dict(cfg6, revision=5, night_start_r=0.75, night_trail_r=0.55)
    base_snap = dict(
        fresh=True, live_price=40000, live_snapshot={'contract_code': 'TMFJ6'},
        decision_time='2026-12-23T01:05:00+08:00', short_wave_trading_day='2026-12-23',
        short_wave_direction=direction, hourly={'direction': '盤整'},
        intraday_state={'is_up_bar': sign > 0, 'is_down_bar': sign < 0},
        short_wave={
            'ema_fast': 40000 - sign * 10, 'ema_slow': 40000 - sign * 15,
            'atr': 50.0, 'previous_close': 40000 - sign * 2,
            'completed_bar_end': '2026-12-23T01:05:00+08:00',
        },
    )
    ok_draft = dict(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg6),
                    進場許可=True, 進場價=40000, 停損價=40000 - sign * 30, 目標價=40000 + sign * 54)
    assert prepare([ok_draft], [], dict(base_snap), {}, True) is not None

    # Risk <= 45 allowed on IG6; risk > 45 pts blocked on IG6.
    ok_40 = dict(ok_draft, 停損價=40000 - sign * 40, 目標價=40000 + sign * 72)
    assert prepare([ok_40], [], dict(base_snap), {}, True) is not None
    wide = dict(ok_draft, 停損價=40000 - sign * 46, 目標價=40000 + sign * 82)
    snap_wide = dict(base_snap)
    assert prepare([wide], [], snap_wide, {}, True) is None
    assert '過寬' in snap_wide['short_wave_permission']

    # Slightly past entry (0.17R < 0.50R) still publishes for 發布已過價 retest tracking; >= 0.50R blocked.
    past_snap = dict(base_snap, live_price=40000 + sign * 5)
    assert prepare([ok_draft], [], past_snap, {}, True) is not None
    chased_snap = dict(base_snap, live_price=40000 + sign * 15)
    assert prepare([ok_draft], [], chased_snap, {}, True) is None
    assert '大幅偏離' in chased_snap['short_wave_permission']

    # IG5 stays isolated from IG6-only guards.
    wide_ig5 = dict(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg5),
                    進場許可=True, 進場價=40000, 停損價=40000 - sign * 48, 目標價=40000 + sign * 96)
    assert prepare([wide_ig5], [], dict(base_snap), {}, True) is not None


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_small_risk_chase_floor_allows_night_confirm_fill(tmp_path, sign):
    cfg = _ig6_settings()
    draft = dict(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg),
                 進場價=40000, 停損價=40000 - sign * 12, 目標價=40000 + sign * 30)
    row = new_trade(draft)
    assert policy.short_chase_distance(row) == 3.0
    assert mt.entry_quality_reason(row, 40000 + sign * 2) == ''
    assert mt.entry_quality_reason(row, 40000 + sign * 3) == ''
    assert '0.15R' in mt.entry_quality_reason(row, 40000 + sign * 4)

    tracker = ModelTracker(tmp_path / f'ig6_small_{sign}.db', start=False)
    tracker.process([draft], {})
    stored = tracker.records()[0]
    assert sign * (stored['追價界線'] - stored['進場價']) == 3

    # Normal 2-tick night confirm fills even when second tick arrives 7s later (15s IG6 quiet window).
    first = step(row, 1, 40000 + sign)
    assert not first.get('模擬進場價')
    filled = step(first, 8, 40000 + sign * 2)
    assert filled.get('模擬進場價') == 40000 + sign * 3


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_stepped_floor_and_risk_reduction(sign):
    _, row = _held_ig6(sign, aligned=True)
    fill, risk = row['模擬進場價'], row['初始風險']
    assert risk == 102

    # 0.50R arms 縮減風險 at -0.45R (and persists across restore_profit_protection).
    row_red = step(row, 3, fill + sign * math.ceil(0.50 * risk))
    assert row_red['保利狀態'] == '縮減風險'
    assert sign * (row_red['保利價'] - fill) == pytest.approx(-0.45 * risk, abs=1)
    restored = dict(row_red, 保利價=None, 保利狀態='未啟動')
    mt.restore_profit_protection(restored)
    assert restored['保利狀態'] == '縮減風險' and restored['保利價'] == row_red['保利價']
    # Hitting 縮減風險 exits as 停損, not 保利.
    stopped = step(row_red, 4, row_red['保利價'])
    assert stopped['狀態'] == '已平倉' and stopped['出場原因'] == '停損'

    # Resonant stepped profit ladder: 0.70R -> cost+1, 0.85R -> 0.30R, 1.10R -> 0.60R, 1.40R -> peak - 0.45R.
    r = step(row, 3, fill + sign * math.ceil(0.70 * risk))
    assert 0 < sign * (r['保利價'] - fill) < 10
    for sec, mult, expected_r in ((4, 0.85, 0.30), (5, 1.10, 0.60), (6, 1.40, None)):
        peak = math.ceil(mult * risk)
        r = step(r, sec, fill + sign * peak)
        target_dist = (peak - 0.45 * risk) if expected_r is None else (expected_r * risk)
        assert sign * (r['保利價'] - fill) == pytest.approx(target_dist, abs=1)

    # Non-resonant ladder: 0.45R -> cost+1, 0.70R -> 0.25R, 0.95R -> 0.55R, 1.30R -> peak - 0.45R.
    _, weak = _held_ig6(sign, aligned=False)
    wfill, wrisk = weak['模擬進場價'], weak['初始風險']
    weak = step(weak, 6, wfill + sign * math.ceil(0.45 * wrisk))
    assert 0 < sign * (weak['保利價'] - wfill) < 10
    for sec, mult, expected_r in ((7, 0.70, 0.25), (8, 0.95, 0.55), (9, 1.30, None)):
        peak = math.ceil(mult * wrisk)
        weak = step(weak, sec, wfill + sign * peak)
        target_dist = (peak - 0.45 * wrisk) if expected_r is None else (expected_r * wrisk)
        assert sign * (weak['保利價'] - wfill) == pytest.approx(target_dist, abs=1)


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_short_wave_a2_restriction_keeps_60m_enabled(sign):
    _, row = _held_ig6(sign, aligned=True)
    row['加碼規則'] = 'A2'
    fill, risk = row['模擬進場價'], row['初始風險']
    slip = row['跳動點'] * row['成本設定']['slippage_ticks']

    def q(sec, price):
        text = at(sec)
        return dict(有效=True, 交易日=row['交易日'], 來源時間=text, 價格=price,
                    串流識別='ticks', 序號=10 + sec, 進場許可=True, 許可方向=row['方向'],
                    進場許可時間=text, 策略版本=row['策略版本'], 短波許可計畫ID=row['原始計畫ID'])

    # Block averaging down (攤平).
    at_reduce = step(row, 3, fill + sign * math.ceil(0.50 * risk))
    assert add_simulation._candidate(at_reduce, q(4, fill - sign * 5), datetime.fromisoformat(at(4)),
                                     fill - sign * 5, sign, slip, fill - sign * 6) is None
    # Block scale-in at 0.75R (< 1.0R).
    at_075 = step(row, 3, fill + sign * math.ceil(0.75 * risk))
    assert add_simulation._candidate(at_075, q(4, fill + sign * 20), datetime.fromisoformat(at(4)),
                                     fill + sign * 20, sign, slip, fill + sign * 19) is None
    # Allow scale-in once MFE >= 1.0R with breakeven+ floor.
    at_100 = step(row, 3, fill + sign * math.ceil(1.00 * risk))
    cand = add_simulation._candidate(at_100, q(4, fill + sign * 40), datetime.fromisoformat(at(4)),
                                     fill + sign * 40, sign, slip, fill + sign * 39)
    assert cand is not None and cand['方式'] == '加碼'

    # 60m trend plan A2 stays enabled.
    h60 = step(new_trade(plan(policy.KINDS[2], sign, aligned=True, settings=_ig6_settings())), 1, 40000)
    h60['加碼規則'] = 'A2'
    h60 = step(h60, 2, h60['模擬進場價'] + sign * math.ceil(2.0 * h60['初始風險']))
    cand60 = add_simulation._candidate(h60, {**q(3, h60['模擬進場價'] + sign * 100), '策略版本': h60['策略版本']},
                                       datetime.fromisoformat(at(3)), h60['模擬進場價'] + sign * 100,
                                       sign, slip, h60['模擬進場價'] + sign * 99)
    assert cand60 is not None and cand60['方式'] == '加碼'


def test_15m_reachability_filter_in_index_operation_model_specs():
    ns = load_app_symbols('index_operation_model_specs', '_safe_number')
    captured = []
    ns['operation_model_spec'] = lambda *a, **k: captured.append(a) or {'進場價': a[4], '進場許可': True}
    ns['entry_economics'] = lambda *a, **k: {'未建立原因': ''}
    base = {
        'plan': {'direction': '偏空', 'atr': 400.0, 'trigger': 't'},
        'live_snapshot': {'contract_code': 'TMFJ6'},
        'live_price': 38322.0,
        'intraday_state': {'vwap': 38300.0},
        'short_wave': None,
        'trade_state': {'can_enter': True, 'execution_direction': '偏空',
                        'entry_level': 37612.9, 'invalidation': 37800.0, 'target': 37200.0},
    }
    assert ns['index_operation_model_specs'](base, 1, '積極') == []
    mid = dict(base, trade_state={**base['trade_state'], 'entry_level': 38100.0})
    assert len(ns['index_operation_model_specs'](mid, 1, '積極')) == 1
    near = dict(base, trade_state={**base['trade_state'], 'entry_level': 38250.0})
    assert len(ns['index_operation_model_specs'](near, 1, '積極')) == 1


def test_wait_event_ping_pong_throttling():
    row = new_trade(plan(policy.KINDS[1], 1, aligned=True))
    for i in range(100):
        reason = '已偏離原進場點超過 0.25R' if i % 2 == 0 else '等止穩'
        event(row, '等待進場', at(i + 1), reason)
    throttled = [e for e in row['事件'] if e.get('原因') in ('已偏離原進場點超過 0.25R', '等止穩')]
    assert len(throttled) == 2
    assert sum(e.get('次數', 1) for e in throttled) == 100
    assert len(row['事件']) == 3
    assert event_count(row) == 101


def test_stream_health_index_room_stall_and_silent_benchmark_repair():
    # 1. shioaji_auto_stream_stalled detects 120s silence when Index Room is active without stock/futures timers.
    ns = load_app_symbols('shioaji_auto_stream_stalled')
    now_dt = datetime(2026, 12, 23, 2, 20, 0)
    session = {'_index_plan_bound_api': object()}
    clock = [125.0]
    ns.update(
        st=SimpleNamespace(session_state=session),
        time=SimpleNamespace(monotonic=lambda: clock[0]),
        datetime=SimpleNamespace(now=lambda tz: tz.localize(now_dt)),
        is_market_closed_func=lambda day: False,
        _is_contract_stream_session=lambda c, now: True,
    )
    state = {
        'lock': threading.RLock(),
        'strategy_stream_scopes': {'index_1': {'TMFL6'}},
        'subscriptions': {'TMFL6': {'status': 'active', 'subscribed_at': 0.0, 'contract': SimpleNamespace(code='TMFL6')}},
        'last_stream_activity': 0.0,
    }
    assert ns['shioaji_auto_stream_stalled'](state) is True

    # 2. repair_subscriptions re-subscribes silent active benchmark at 60s, never individual stocks.
    repairs = []
    pool = SimpleNamespace(poll=lambda key, job, interval: job())
    check_now = datetime(2026, 12, 23, 2, 20, 0, tzinfo=ZoneInfo('Asia/Taipei'))
    orig_mono = monitoring.time.monotonic
    monitoring.time.monotonic = lambda: 65.0
    try:
        st_sub = {
            'lock': threading.RLock(),
            'strategy_stream_scopes': {'index_1': {'TMFL6'}, 'stock_1': {'2330'}},
            'subscriptions': {
                'TMFL6': {'status': 'active', 'subscribed_at': 0.0, 'contract': SimpleNamespace(code='TMFL6')},
                '2330': {'status': 'active', 'subscribed_at': 0.0, 'contract': SimpleNamespace(code='2330')},
            },
            'last_stream_activity': 0.0,
        }
        monitoring.repair_subscriptions(st_sub, None, lambda: pool,
                                        lambda api, contract: repairs.append(contract.code),
                                        lambda c, now: True)
        assert repairs == ['TMFL6']
        assert st_sub['subscriptions']['TMFL6']['status'] == 'reconnect'
        assert st_sub['subscriptions']['2330']['status'] == 'active'
    finally:
        monitoring.time.monotonic = orig_mono


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_15m_ema_trend_unblocks_dual_tf_during_pullback_and_boundary(sign):
    ns = load_app_symbols('get_futures_intraday_state', 'get_cached_index_minutes')
    direction = '偏多' if sign > 0 else '偏空'
    # Build 6 completed 15m bars (90 1m bars): 5 trending bars + 1 doji pause bar.
    closes_15m = [37600 + sign * i * 25 for i in range(5)] + [37600 + sign * 100]
    rows = []
    times = []
    start = pd.Timestamp('2026-12-23 15:01')
    for bi, c_end in enumerate(closes_15m):
        c_open = (closes_15m[bi - 1] if bi > 0 else 37600)
        for m in range(15):
            px = c_open + (c_end - c_open) * ((m + 1) / 15.0)
            rows.append({'Open': px, 'High': px + 5, 'Low': px - 5, 'Close': px, 'Volume': 10.0})
            times.append(start + pd.Timedelta(minutes=bi * 15 + m))
    df = pd.DataFrame(rows, index=pd.DatetimeIndex(times))
    now = [pd.Timestamp('2026-12-23 16:31').to_pydatetime()]
    ns.update(
        datetime=SimpleNamespace(now=lambda tz: now[0]),
        get_near_futures_contract=lambda *a: object(),
        ensure_market_stream_subscription=lambda *a: True,
        get_strategy_intraday_history=lambda *a, **kw: df,
    )
    state = ns['get_futures_intraday_state'](object(), direction, logged_in=True, product='TMF')
    assert state['available'] is True
    assert state['is_up_bar'] is False and state['is_down_bar'] is False
    assert state['trend_direction'] == direction
    snap = {
        'short_wave_direction': direction,
        'intraday_state': state,
        'hourly': {'direction': '盤整'},
        'short_wave': {'ema_fast': 37690.0, 'ema_slow': 37690.0 - sign * 5.0,
                       'completed_bar_end': '2026-12-23T16:30:00+08:00'},
    }
    ctx = wave4.context(snap, direction)
    assert ctx['短波雙週期同向'] is True

    # Boundary window: 16m30s past last 15m label stays available (<= 17m); 18m becomes unavailable.
    now[0] = pd.Timestamp('2026-12-23 16:31:30').to_pydatetime()
    assert ns['get_futures_intraday_state'](object(), direction, logged_in=True, product='TMF')['available'] is True
    now[0] = pd.Timestamp('2026-12-23 16:33:00').to_pydatetime()
    assert ns['get_futures_intraday_state'](object(), direction, logged_in=True, product='TMF')['available'] is False

    # Flat 15m series must return trend_direction=None (no artificial directional bias).
    flat = pd.DataFrame({'Open': 37600.0, 'High': 37605.0, 'Low': 37595.0, 'Close': 37600.0, 'Volume': 10.0},
                        index=pd.DatetimeIndex(times))
    now[0] = pd.Timestamp('2026-12-23 16:31').to_pydatetime()
    ns['get_strategy_intraday_history'] = lambda *a, **kw: flat
    flat_state = ns['get_futures_intraday_state'](object(), direction, logged_in=True, product='TMF')
    assert flat_state['available'] is True and flat_state['trend_direction'] is None


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_snapshot_flips_short_wave_direction_when_5m_and_15m_agree(sign):
    direction = '偏多' if sign > 0 else '偏空'
    opposite = '偏空' if sign > 0 else '偏多'
    ns = load_app_symbols('calculate_operation_snapshot')
    calls = []
    intraday = [{'is_up_bar': False, 'is_down_bar': False, 'bullish_break': False, 'bearish_break': False,
                 'trend_direction': opposite, 'vwap': 37650.0}]
    perm = ['允許小部位進場']

    def fake_short(api, side, max_age_seconds=0, precise=False):
        calls.append(side)
        return {
            'entry': 37650, 'stop': 37650 - (-sign) * 20, 'target': 37650 + (-sign) * 36,
            'ema_fast': 37650 - sign * 8, 'ema_slow': 37650 - sign * 2,
            'atr': 40.0, 'momentum_ready': True,
        }

    ns.update(
        merge_market_temperature_snapshot=lambda data, *a, **kw: data,
        calculate_market_temperature=lambda data: {'score': 50.0, 'change': 0.0},
        get_stable_index_trade_plan=lambda *a, **kw: {'direction': direction, 'latest': 37650.0, 'atr': 400.0},
        get_live_futures_snapshot=lambda *a, **kw: {'contract_code': 'TMFA7', 'price': 37650.0, 'change': 0.0},
        get_cached_futures_intraday_state=lambda *a, **kw: dict(intraday[0]),
        evaluate_trade_entry_state=lambda *a, **kw: {'can_enter': True, 'execution_direction': direction,
                                                     'permission': perm[0], 'shock_ratio': 0.0},
        resolve_short_wave_direction=lambda *a, **kw: (direction, '日線方向'),
        get_cached_short_wave_plan=fake_short,
        calculate_hourly_index_plan=lambda *a, **kw: None,
        get_cached_index_minutes=lambda *a, **kw: pd.DataFrame(),
    )
    daily_df = pd.DataFrame({'Close': [37650.0]}, index=pd.to_datetime(['2026-12-23']))
    seed = [('加權', '^TWII', daily_df, 'cache', {'score': 50.0}),
            ('微台', 'TMF=F', daily_df, 'cache', {'score': 50.0})]
    snap = ns['calculate_operation_snapshot'](seed, object(), '積極（提早確認）', {'include_hourly': True})
    assert snap['short_wave_direction'] == opposite
    assert calls == [direction, opposite]

    # Do NOT flip when opposite side is explicitly prohibited.
    calls.clear()
    perm[0] = '禁止追空' if opposite == '偏空' else '禁止追多'
    snap_blocked = ns['calculate_operation_snapshot'](seed, object(), '積極（提早確認）', {'include_hourly': True})
    assert snap_blocked['short_wave_direction'] == direction
    assert calls == [direction]

    # Do NOT flip when 15m still agrees with original direction.
    calls.clear()
    perm[0] = '允許小部位進場'
    intraday[0]['trend_direction'] = direction
    snap_keep = ns['calculate_operation_snapshot'](seed, object(), '積極（提早確認）', {'include_hourly': True})
    assert snap_keep['short_wave_direction'] == direction
    assert calls == [direction]


@pytest.mark.parametrize('sign', [1, -1])
def test_ig6_ema_clear_uses_previous_ema_fast_and_live_price_breakout(sign):
    direction = '偏多' if sign > 0 else '偏空'
    # 1. Verify calculate_short_wave_plan(..., precise=True) exposes previous_ema_fast.
    calc_ns = load_app_symbols('calculate_short_wave_plan')
    idx = pd.date_range('2026-12-23 18:00:00', periods=20, freq='5min')
    closes = [37600.0 + sign * i * 2 for i in range(20)]
    df = pd.DataFrame({
        'Open': closes, 'High': [c + 10 for c in closes],
        'Low': [c - 10 for c in closes], 'Close': closes, 'Volume': 100.0,
    }, index=idx)
    calc_ns['get_cached_index_minutes'] = lambda *a, **k: df
    wave_out = calc_ns['calculate_short_wave_plan'](object(), direction, precise=True)
    expected_prev_ema = float(pd.Series(closes).ewm(span=5, adjust=False).mean().iloc[-2])
    assert wave_out['previous_ema_fast'] == pytest.approx(expected_prev_ema)

    # 2. Verify IG6 compares previous_close vs previous_ema_fast and accepts live_price clearance,
    #    while IG5 stays isolated and rejects live ema_fast catch-up.
    prep_ns = load_app_symbols('prepare_short_wave_spec', 'short_wave_reversal',
                               'SHORT_WAVE_REVERSAL_ATR', '_safe_number')
    prepare = prep_ns['prepare_short_wave_spec']
    cfg6 = _ig6_settings()
    cfg5 = dict(cfg6, revision=5, night_start_r=0.75, night_trail_r=0.55)
    # Breakout pulled live ema_fast past previous_close, though previous_close cleared previous_ema_fast.
    # atr=60 -> min_clear = max(2.0, 60 * 0.08) = 4.8.
    base_snap = dict(
        fresh=True, live_price=40000 + sign * 8, live_snapshot={'contract_code': 'TMFA7'},
        decision_time='2026-12-23T19:05:00+08:00', short_wave_trading_day='2026-12-24',
        short_wave_direction=direction, hourly={'direction': '盤整'},
        intraday_state={'is_up_bar': sign > 0, 'is_down_bar': sign < 0},
        short_wave={
            'ema_fast': 40000 + sign * 2,
            'previous_ema_fast': 40000 - sign * 5,
            'ema_slow': 40000 - sign * 10,
            'atr': 60.0,
            'previous_close': 40000 - sign * 1,  # Right side of prev_ema (-5), wrong side of live ema (+2)
            'completed_bar_end': '2026-12-23T19:05:00+08:00',
        },
    )
    draft6 = dict(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg6),
                  進場許可=True, 進場價=40000, 停損價=40000 - sign * 30, 目標價=40000 + sign * 54)
    assert prepare([draft6], [], dict(base_snap), {}, True) is not None

    # Live price clearing ema_fast by >= 4.8 unlocks entry even when entry is only 3 pts from ema_fast.
    near_entry_snap = dict(base_snap, live_price=40000 + sign * 6, short_wave={
        **base_snap['short_wave'], 'ema_fast': 40000 - sign * 3, 'previous_ema_fast': 40000 - sign * 4,
        'previous_close': 40000 - sign * 1,
    })
    assert prepare([draft6], [], near_entry_snap, {}, True) is not None

    # Still blocked when BOTH entry and live_price are inside min_clear of ema_fast.
    too_close = dict(near_entry_snap, live_price=40000 + sign * 1)
    assert prepare([draft6], [], too_close, {}, True) is None
    assert 'EMA5' in too_close['short_wave_permission']

    # Still blocked when previous_close closed on wrong side of previous_ema_fast.
    wrong_prev = dict(base_snap, short_wave={**base_snap['short_wave'], 'previous_close': 40000 - sign * 6})
    assert prepare([draft6], [], wrong_prev, {}, True) is None
    assert 'EMA5' in wrong_prev['short_wave_permission']

    # IG5 stays unchanged: compares previous_close vs live ema_fast (rejects base_snap).
    draft5 = dict(plan(policy.KINDS[0], sign, aligned=True, night=True, settings=cfg5),
                  進場許可=True, 進場價=40000, 停損價=40000 - sign * 30, 目標價=40000 + sign * 60)
    assert prepare([draft5], [], dict(base_snap), {}, True) is None


def test_main_15m_plan_display_aligns_header_and_targets_with_held_position():
    ns = load_app_symbols('resolve_main_index_plan_display', '_safe_number')
    resolve = ns['resolve_main_index_plan_display']

    # Case 1: Reproduce user screenshot — live flipped 偏空 while held 偏多 position is still open.
    plan_short = {'direction': '偏空', 'trigger': '價格反彈到 37,613 ± 256 點壓力區，且 15 分 K 受壓下收。'}
    ts_short = {
        'execution_direction': '偏空', 'entry_level': 37612.9, 'invalidation': 40030.5, 'target': 36779.7,
        'risk_points': 2417.6, 'reward_points': 833.2, 'rr_ratio': 0.34,
    }
    held_long = {
        '狀態': '模擬持倉', '方向': '偏多', '模擬進場價': 37614,
        '進場價': 37612.924, '停損價': 36779.674, '目標價': 40030.538,
    }
    out = resolve(plan_short, ts_short, held_long, '建議做空｜可快進快出', '#00c853', '15 分 K 已出現受壓下收確認。')
    assert out['execution_direction'] == '偏多'
    assert out['held_main'] is True
    assert out['header_text'] == '沿用已進場做多｜模擬持倉中'
    assert out['header_color'] == '#ff4b4b'
    assert out['trade_state']['invalidation'] == 36779.674
    assert out['trade_state']['target'] == 40030.538
    assert '建議做空｜可快進快出' in out['trigger_text']
    assert '參考進場 37,612／停損 40,031／目標 36,779' in out['trigger_text']
    assert out['status_kind'] == 'warning' and '反向' in out['status_text']

    # Case 2: Mirror — live is 偏多 while held 偏空 position is still open.
    plan_long = {'direction': '偏多', 'trigger': '價格回到 37,613 ± 256 點支撐區。'}
    ts_long = {
        'execution_direction': '偏多', 'entry_level': 37613.0, 'invalidation': 36780.0, 'target': 40030.0,
        'risk_points': 833.0, 'reward_points': 2417.0, 'rr_ratio': 2.9,
    }
    held_short = {
        '狀態': '模擬持倉', '方向': '偏空', '模擬進場價': 37612,
        '進場價': 37613.0, '停損價': 40030.0, '目標價': 36780.0,
    }
    out_m = resolve(plan_long, ts_long, held_short, '建議做多｜可快進快出', '#ff4b4b', '15 分 K 已出現止跌上收確認。')
    assert out_m['execution_direction'] == '偏空'
    assert out_m['header_text'] == '沿用已進場做空｜模擬持倉中'
    assert out_m['header_color'] == '#00c853'
    assert out_m['status_kind'] == 'warning' and '反向' in out_m['status_text']

    # Case 3: Same direction held — info banner, no reversal warning.
    out_same = resolve(plan_short, ts_short, held_short, '建議做空｜可快進快出', '#00c853', '15 分 K 已出現受壓下收確認。')
    assert out_same['execution_direction'] == '偏空'
    assert out_same['header_text'] == '沿用已進場做空｜模擬持倉中'
    assert out_same['status_kind'] == 'info'
    assert '已轉為' not in out_same['trigger_text']

    # Case 4: No held model or unfilled opposite 等待進場 model — keep live short recommendation & levels.
    unfilled_long = {'狀態': '等待進場', '方向': '偏多', '模擬進場價': None,
                     '進場價': 37612.924, '停損價': 36779.674, '目標價': 40030.538}
    for model in (None, unfilled_long):
        out_live = resolve(plan_short, ts_short, model, '建議做空｜可快進快出', '#00c853', '15 分 K 已出現受壓下收確認。')
        assert out_live['execution_direction'] == '偏空'
        assert out_live['held_main'] is False
        assert out_live['header_text'] == '建議做空｜可快進快出'
        assert out_live['trade_state']['target'] == 36779.7
        assert out_live['trade_state']['invalidation'] == 40030.5
        assert out_live['status_text'] is None


