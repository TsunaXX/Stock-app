"""IG7 index policy: dynamic short risk cap, momentum channel, secondary structure, tightening, recent trades."""
import json
import math
from datetime import timedelta

import pytest

import index_policy as policy
import short_wave_v4 as wave4
import model_tracking as mt
from model_tracking import ModelTracker, PROTECTION_POLICY, advance, new_trade
from test_core_calculations import load_app_symbols
from test_index_policy import plan
from test_operation_model_tracking import NOW
from test_short_wave_v4 import at, draft, step


def cfg7(**overrides):
    cfg = dict(policy.current())
    assert cfg['revision'] == 7
    cfg.update(overrides)
    return cfg


def wave_snapshot(direction='偏多', volume_ratio=1.5, aligned=True, atr=100, price=40000):
    up = direction == '偏多'
    return {
        'live_price': price, 'short_wave_direction': direction, 'fresh': True,
        'intraday_state': {'bullish_break': up, 'bearish_break': not up, 'trend_direction': direction,
                           'completed_bar_end': at(0)},
        'hourly': {'direction': direction if aligned else None, 'source_time': at(0)},
        'short_wave': {'ema_fast': 40000 - (1 if up else -1) * 50, 'ema_slow': 40000 - (1 if up else -1) * 80,
                       'atr': atr, 'volume_ratio': volume_ratio, 'completed_bar_end': at(0)},
        'plan': {'atr': 600},
    }


def test_ig7_policy_validation_and_short_v7_tag(tmp_path, monkeypatch):
    cfg = policy.current()
    assert cfg['tag'].startswith('IG7-') and cfg['failure_seconds'] == [90, 180, 360]
    assert cfg['max_short_risk_cap_points'] == 90 and cfg['short_trend_max_target_r'] == 2.4
    row = plan(policy.KINDS[0], 1, aligned=True, night=True)
    assert policy.short_v7(row) is cfg and policy.short_v6(row) is cfg
    old = plan(policy.KINDS[0], 1, aligned=True, night=True, settings=dict(cfg, revision=6))
    assert policy.short_v7(old) is None and policy.short_v6(old)
    path = tmp_path / 'policy.json'
    monkeypatch.setattr(policy, 'FILE', path)
    for bad in (dict(cfg, breakout_volume_ratio=0.5), dict(cfg, max_short_risk_cap_points=40),
                dict(cfg, breakout_chase_r=0.1), dict(cfg, breakout_extension_atr=1.0),
                dict(cfg, short_trend_max_target_r=1.0), dict(cfg, short_weak_break_seconds=5)):
        policy._read.cache_clear()
        path.write_text(json.dumps(bad), encoding='utf8')
        assert policy.current() is None


@pytest.mark.parametrize('sign', [1, -1])
def test_momentum_channel_relaxes_extension_chase_and_publish_gap(sign):
    direction = '偏多' if sign > 0 else '偏空'
    cfg = cfg7()
    snapshot = wave_snapshot(direction, price=40000 + sign * 100)
    spec = {'計畫類型': policy.KINDS[0], '方向': direction, '進場價': 40000, '條件快照': {}}
    policy.attach([spec], snapshot, cfg)
    assert spec['條件快照']['動能通道'] is True
    # 150 points from EMA5 (40000 - sign*50) is 1.5 ATR: extended normally (1.25), but not through the channel (1.6).
    assert spec['條件快照']['延伸'] is False
    plain = {'計畫類型': policy.KINDS[0], '方向': direction, '進場價': 40000, '條件快照': {}}
    policy.attach([plain], wave_snapshot(direction, volume_ratio=1.0, price=40000 + sign * 100), cfg)
    assert '動能通道' not in plain['條件快照'] and plain['條件快照']['延伸'] is True
    row = plan(policy.KINDS[0], sign, aligned=True, night=True)
    assert policy.short_chase_limit(row) == cfg['short_chase_r']
    row['條件快照']['動能通道'] = True
    assert policy.short_chase_limit(row) == cfg['breakout_chase_r'] == 0.25
    row['條件快照']['指數規則'] = dict(cfg, revision=6)
    assert policy.short_chase_limit(row) == cfg['short_chase_r']
    assert cfg['breakout_publish_max_r'] == 0.75
    pub_snap = wave_snapshot(direction, price=40000 + sign * 24)
    pub_snap.update(live_snapshot={'contract_code': 'TMFJ6'}, decision_time=at(0))
    pub_snap['short_wave'].update(previous_close=40000 - sign * 40,
                                  previous_ema_fast=40000 - sign * 60,
                                  ema_fast=40000 - sign * 60)
    assert prepare(published_draft(sign, 40, channel=False), pub_snap) is None
    assert prepare(published_draft(sign, 40, channel=True), pub_snap) is not None
    pub_snap['live_price'] = 40000 + sign * 30
    assert prepare(published_draft(sign, 40, channel=True), pub_snap) is None


def prepare(draft_spec, snapshot):
    names = ('prepare_short_wave_spec', '_safe_number', 'short_wave_reversal', 'SHORT_WAVE_REVERSAL_ATR')
    ns = load_app_symbols(*names)
    return ns['prepare_short_wave_spec']([draft_spec], [], snapshot, {}, True)


def published_draft(sign, risk, target=None, channel=False, cfg=None):
    cfg = cfg or cfg7()
    spec = draft(sign, True)
    spec.pop('原始計畫ID', None)
    spec.update(進場價=40000, 停損價=40000 - sign * risk, 目標價=target or 40000 + sign * 100, 進場許可=True,
                條件快照={'指數規則': cfg, **({'動能通道': True} if channel else {})})
    return spec


@pytest.mark.parametrize('daily_atr,risk,allowed', [(300, 45, True), (300, 46, False), (500, 60, True),
                                                      (500, 61, False), (2000, 90, True), (2000, 91, False)])
def test_dynamic_short_risk_cap_between_45_and_90(daily_atr, risk, allowed):
    snapshot = wave_snapshot('偏多', price=40001)
    snapshot.update(plan={'atr': daily_atr}, live_snapshot={'contract_code': 'TMFJ6'}, decision_time=at(0))
    snapshot['short_wave'].update(previous_close=39960, previous_ema_fast=39940, ema_fast=39940)
    result = prepare(published_draft(1, risk), snapshot)
    assert bool(result) is allowed


def test_dynamic_short_risk_cap_fallback_and_ig6_unchanged():
    snapshot = wave_snapshot('偏多', price=40001)
    snapshot.update(plan={'atr': None}, live_snapshot={'contract_code': 'TMFJ6'}, decision_time=at(0))
    snapshot['short_wave'].update(previous_close=39960, previous_ema_fast=39940, ema_fast=39940)
    assert prepare(published_draft(1, 45), snapshot) is not None
    assert prepare(published_draft(1, 46), snapshot) is None
    snapshot['plan'] = {'atr': 600}
    assert prepare(published_draft(1, 46, cfg=dict(cfg7(), revision=6)), snapshot) is None


def test_resonant_target_cap_is_2_4r_and_non_resonant_stays():
    snapshot = wave_snapshot('偏多', price=40001)
    snapshot.update(live_snapshot={'contract_code': 'TMFJ6'}, decision_time=at(0))
    snapshot['short_wave'].update(previous_close=39960, previous_ema_fast=39940, ema_fast=39940, raw_target=40500)
    result = prepare(published_draft(1, 40, target=40072), snapshot)
    expected_target = 40000 + math.ceil(40 * 2.4)
    assert result['目標價'] == expected_target
    assert snapshot['short_wave']['target'] == expected_target
    assert snapshot['short_wave']['rr'] == pytest.approx(math.ceil(40 * 2.4) / 40)
    snapshot['hourly'] = {'direction': None}
    flat = prepare(published_draft(1, 40, target=40072), snapshot)
    assert flat['目標價'] == 40072


def test_ig7_weakness_seconds_and_resonant_floor_steps():
    cfg = cfg7()
    assert cfg['failure_seconds'] == [90, 180, 360]
    for sign in (1, -1):
        ema_reason = '跌破EMA5' if sign > 0 else '升破EMA5'
        for version, break_s, ema_s in ((cfg, 120, 180), (dict(cfg, revision=6), 60, 120)):
            row = {'條件快照': {'指數規則': version}, 'MFE(R)': 0.0, '進場價': 40000, '進場時間': at(0)}
            quote = {'短波EMA5': 40000 + sign * 10}
            adverse = 40000 - sign
            assert wave4.weakness(dict(row), quote, NOW + timedelta(seconds=break_s - 1), adverse, sign) == ''
            assert wave4.weakness(dict(row), quote, NOW + timedelta(seconds=break_s), adverse, sign) == '突破失敗'
            above_entry_below_ema = 40000 + sign * 5
            assert wave4.weakness(dict(row), quote, NOW + timedelta(seconds=ema_s - 1), above_entry_below_ema, sign) == ''
            assert wave4.weakness(dict(row), quote, NOW + timedelta(seconds=ema_s), above_entry_below_ema, sign) == ema_reason
    row = plan(policy.KINDS[0], 1, aligned=True, night=True)
    row['進場共振'] = True
    risk, cost, tick = 100, 1, 1
    expected = [(49, None), (50, -45), (69, -45), (70, cost + tick), (99, cost + tick), (100, 40), (139, 40),
                (140, 80), (174, 80), (175, 115), (200, 140)]
    for peak, floor in expected:
        assert policy.short_floor(row, peak, risk, cost, tick) == floor
    plain = dict(row, 進場共振=False)
    assert policy.short_floor(plain, 130, risk, cost, tick) == policy.short_floor(
        dict(plain, 條件快照={'指數規則': dict(cfg7(), revision=6)}), 130, risk, cost, tick)
    ig6 = dict(row, 條件快照={'指數規則': dict(cfg7(), revision=6)})
    assert policy.short_floor(ig6, 70, risk, cost, tick) == cost + tick


def trade_plan(direction, live, entry=40000, **extra):
    return {'direction': direction, 'atr': 500, 'zone_points': 75, 'entry_level': entry,
            'invalidation': entry - 300 if direction == '偏多' else entry + 300, 'support': entry - 500,
            'resistance': entry + 500, 'target': entry + 800 if direction == '偏多' else entry - 800,
            'swing_high': 41000, 'swing_low': 36000, 'swing20_low': 40000, 'swing20_high': 42000,
            'latest': live, **extra}


def evaluate(plan_, price, change, intra):
    ns = load_app_symbols('evaluate_trade_entry_state')
    return ns['evaluate_trade_entry_state'](plan_, price, change, intra, micro_plan=True)


def test_extreme_breakout_secondary_structure_takeover_keeps_1_5_atr_ban():
    intra = {'vwap': 41480, 'latest': 41490, 'opening_high': 41400, 'opening_low': 41300, 'is_up_bar': True}
    # Entry 40000 is unreachable at 41500 (> 60-day high); the 20-day Fibonacci 0.5 level (41000) is too far,
    # so the 0.618 level and above (41236/41572) are tried before intraday structure.
    state = evaluate(trade_plan('偏多', 41500), 41500, 100, intra)
    assert state['can_enter'] and state['stage'] == '極值突破接手（20日結構）' and '20日' in state['reason']
    assert state['invalidation'] < state['entry_level'] < state['target']
    assert state['rr_ratio'] >= 1.3
    banned = evaluate(trade_plan('偏多', 41500), 41500, 760, intra)
    assert not banned['can_enter'] and banned['permission'] == '禁止追多'
    # Intraday fallback when the 20-day range is missing.
    plain = {k: v for k, v in trade_plan('偏多', 41500).items() if not k.startswith('swing20')}
    state = evaluate(plain, 41500, 100, intra)
    assert state['can_enter'] and state['stage'] == '極值突破接手（盤中結構）' and state['entry_level'] == 41480
    # Bearish mirror below the 60-day low.
    down = {'vwap': 35520, 'latest': 35510, 'opening_high': 35700, 'opening_low': 35600, 'is_down_bar': True}
    sell = trade_plan('偏空', 35500, entry=36000, swing20_low=34000, swing20_high=36000)
    state = evaluate(sell, 35500, -100, down)
    assert state['can_enter'] and state['execution_direction'] == '偏空'
    assert state['target'] < state['entry_level'] < state['invalidation']
    assert not evaluate(sell, 35500, -760, down)['can_enter']


def held_15m(sign, cfg=None):
    row = plan(policy.KINDS[1], sign, aligned=True, settings=cfg or cfg7())
    row.update(進場價=40000, 停損價=40000 - sign * 100, 目標價=40000 + sign * 400)
    return step(new_trade(row), 1, 40000)


def evidence(sign, **extra):
    return {('15分空頭突破' if sign > 0 else '15分多頭突破'): True, **extra}


@pytest.mark.parametrize('sign', [1, -1])
def test_15m_reversal_tightens_profit_and_loss_side_without_widening_stop(sign):
    row = held_15m(sign)
    fill, stop = row['模擬進場價'], row['停損價']
    pivot_key = '前15分低' if sign > 0 else '前15分高'
    profit_price = fill + sign * 60
    out = step(row, 2, profit_price, **evidence(sign, **{pivot_key: fill + sign * 40}))
    assert out['保利狀態'] == '反向收緊保利'
    assert sign * (out['保利價'] - (fill + sign * 40)) == 0 or sign * (out['保利價'] - fill) > 0
    assert sign * (profit_price - out['保利價']) > 0
    hit = step(out, 3, out['保利價'] - sign)
    assert hit['狀態'] == '已平倉'
    # High floating profit (>= 1.0R): update_profit_protection must not clobber 反向收緊保利 back to 保利中.
    high_out = step(held_15m(sign), 2, fill + sign * 120, **evidence(sign, **{pivot_key: fill + sign * 90}))
    assert high_out['保利狀態'] == '反向收緊保利'
    # Invalid crossed pivot (> current price for long / < current price for short) falls back to breakeven + tick.
    crossed = step(held_15m(sign), 2, profit_price, **evidence(sign, **{pivot_key: fill + sign * 70}))
    assert crossed['保利狀態'] == '反向收緊保利'
    assert sign * (crossed['保利價'] - fill) > 0 and sign * (profit_price - crossed['保利價']) > 0
    loss_row = held_15m(sign)
    price = fill - sign * 30
    pivot = fill - sign * 60
    out = step(loss_row, 2, price, **evidence(sign, **{pivot_key: pivot}))
    assert out['保利狀態'] == '縮減風險' and out['保利價'] == pivot
    assert sign * (out['保利價'] - stop) > 0 and out['停損價'] == stop
    assert out['事件'][-1]['原因'] == '縮減風險' and out['事件'][-1].get('保利價') == pivot
    restored = {key: value for key, value in out.items()
                if key not in ('保利價', '保利狀態', '保利啟動時間', '保利更新時間')}
    mt.restore_profit_protection(restored)
    assert restored['保利價'] == pivot and restored['保利狀態'] == '縮減風險'
    stopped = step(out, 3, pivot - sign)
    assert stopped['出場原因'] == '停損'
    far = step(held_15m(sign), 2, price, **evidence(sign, **{pivot_key: stop - sign * 20}))
    assert far.get('保利價') is None
    old = step(held_15m(sign, dict(cfg7(), revision=6)), 2, price, **evidence(sign, **{pivot_key: pivot}))
    assert old.get('保利價') is None


def test_index_recent_trades_mixed_timeframes(tmp_path):
    tracker = ModelTracker(str(tmp_path / 'models.db'))
    day = at(0)[:10]
    kinds = [('短波5分K', 'a', 1), ('日線／15分K', 'b', 5), ('日線／60分K', 'c', 3)]
    keys = [f'TMFJ6|{kind}' for kind, *_ in kinds]
    with tracker.db() as db:
        for n, (kind, tag, minute) in enumerate(kinds * 3):
            row = dict(draft(1, True), 計畫類型=kind, 商品鍵=f'TMFJ6|{kind}', 交易ID=f'{tag}{n}',
                       原始計畫ID=f'plan{tag}{n}-long-id', 狀態='已平倉', 模擬進場價=40000.,
                       進場時間=at(n * 60 + minute), 結案時間=at(n * 60 + minute + 10), 出場原因='停利')
            tracker.store(db, new_trade(row) | {'交易ID': row['交易ID'], '狀態': '已平倉',
                                               '模擬進場價': 40000., '結案時間': row['結案時間'],
                                               '進場時間': row['進場時間'], '出場原因': '停利'})
    rows = tracker.index_recent_trades(keys, day, limit=5)
    assert len(rows) == 5
    assert [row['結案時間'] for row in rows] == sorted((row['結案時間'] for row in rows), reverse=True)
    assert {row['計畫類型'] for row in rows} <= {kind for kind, *_ in kinds}
    assert all(row['計畫來源'] == '指數操作計畫' and row['模擬進場價'] is not None for row in rows)


def test_ui_has_no_conservative_profile_duplicate_source_time_and_recent_five_below_quantity():
    from pathlib import Path
    source = Path(__file__).resolve().parents[1].joinpath('app.py').read_text(encoding='utf8')
    start = source.index('def render_operation_plan(')
    body = source[start:source.index('\ndef ', start + 10)]
    assert '穩健（完整確認）' not in body and 'trade_plan_entry_profile' not in body
    assert body.count("st.caption('來源時間：'") == 1 and 'if option_page and live_snapshot:' in body
    assert body.index('"預計進場口數"') < body.index("st.expander('最近五筆模型交易')")
    assert "最近三筆短波模型交易" not in source


def test_ui_refresh_button_next_to_interval_and_hides_unissued_short_protection():
    from pathlib import Path
    source = Path(__file__).resolve().parents[1].joinpath('app.py').read_text(encoding='utf8')
    start = source.index('def render_operation_plan(')
    body = source[start:source.index('\ndef ', start + 10)]
    assert 'refresh_trade_plan_live' not in body
    assert 'short_protection = index_plan_protection_card(short_model)' in body
    assert 'if recorded_short else None' not in body
    assert 'render_compact_metric_card_grid([short_protection]' not in body
    active_block = source[source.index('if active_plan:'):source.index('with tab_fibo_thermometer:')]
    assert active_block.index("key=timer_key, on_change=save_operation_seconds") < active_block.index('key="refresh_trade_plan_live"')
    tracking_start = source.index('def render_model_tracking_room(')
    tracking_body = source[tracking_start:source.index('\n@st.cache_resource', tracking_start)]
    assert '股票當沖｜攤平與加碼模擬 A1' not in tracking_body
    assert '股期與指數｜攤平與加碼模擬 A2' in tracking_body


def test_merge_taiex_history_appends_newer_shioaji_bars():
    import pandas as pd
    ns = load_app_symbols('merge_taiex_history_with_shioaji')
    twse = pd.DataFrame(
        [{'Open': 39904.0, 'High': 41208.0, 'Low': 39904.0, 'Close': 41119.55, 'Volume': float('nan')}],
        index=pd.to_datetime(['2026-11-30']),
    )
    shioaji = pd.DataFrame(
        [
            {'Open': 39900.0, 'High': 41200.0, 'Low': 39900.0, 'Close': 41110.0, 'Volume': 100.0},
            {'Open': 37965.7, 'High': 38220.8, 'Low': 37208.3, 'Close': 37870.34, 'Volume': 200.0},
        ],
        index=pd.to_datetime(['2026-11-30', '2026-12-28']),
    )
    merged = ns['merge_taiex_history_with_shioaji'](twse, shioaji)
    assert list(merged.index) == list(pd.to_datetime(['2026-11-30', '2026-12-28']))
    # Official TWSE OHLC preserved for shared date; newer Shioaji bar appended.
    assert merged.loc[pd.Timestamp('2026-11-30'), 'Close'] == pytest.approx(41119.55)
    assert merged.loc[pd.Timestamp('2026-11-30'), 'Volume'] == pytest.approx(100.0)
    assert merged.loc[pd.Timestamp('2026-12-28'), 'Close'] == pytest.approx(37870.34)


