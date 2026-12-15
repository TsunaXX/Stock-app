from datetime import timedelta

import pytest

from model_tracking import (DEFAULT_COSTS, PROTECTION_POLICY, ModelTracker, advance, new_trade,
                            short_wave_operability)
from short_wave_v4 import context, cooldown
from test_operation_model_tracking import NOW, lifecycle_adapter, tick


def at(seconds):
    return (NOW + timedelta(seconds=seconds)).isoformat()


def draft(sign=1, aligned=True, published=0):
    return dict(交易日=at(0)[:10], 計畫發布時間=at(published), 來源時間=at(published),
                商品鍵='TMFJ6|短波5分K', 代碼='TMFJ6', 名稱='微台', 市場='期貨', 策略='當沖',
                計畫來源='指數操作計畫', 計畫類型='短波5分K', 策略版本='V1.2-test-短波鎖定4',
                短波鎖定=True, 短波共振=aligned, 方向='偏多' if sign > 0 else '偏空',
                進場價=40000, 停損價=40000 - sign * 99, 目標價=40000 + sign * 300, 訊號價=40000,
                乘數=10, 期交稅率=.00002, 成本設定={**DEFAULT_COSTS, 'slippage_ticks': 1, 'futures_fee': 10},
                跳動點=1, 進場品質檢查=True, 保利規則=PROTECTION_POLICY)


def step(row, sec, price, **changes):
    return advance(row, dict(來源時間=at(sec), 交易日=at(0)[:10], 有效=True, 串流識別='stream',
                             序號=row.get('最後序號', 0) + 1, 價格=price, 進場許可=True,
                             短波共振=row['短波共振'], 短波許可計畫ID=row['原始計畫ID'], **changes))


@pytest.mark.parametrize('sign', [1, -1])
def test_staged_observed_floors(sign):
    row = step(new_trade(draft(sign)), 1, 40000)
    fill = row['模擬進場價']
    assert row['初始風險'] == 100
    for sec, (peak, distance) in enumerate([(69, None), (70, -30), (100, 20), (130, 50),
                                            (150, 80), (200, 120), (190, 120)], 2):
        row = step(row, sec, fill + sign * peak)
        if distance is None:
            assert row.get('保利價') is None
        else:
            assert row['保利價'] == fill + sign * distance
        if peak == 70:
            reduced = step(row, sec + 1, fill - sign * 31)
            assert reduced['出場原因'] == '停損' and reduced['模擬損益'] < 0
    taken = step(row, 9, fill + sign * 118)
    assert taken['出場原因'] == '保利' and taken['模擬出場價'] == fill + sign * 117


@pytest.mark.parametrize('sign', [1, -1])
def test_retest_needs_three_distinct_ticks(sign):
    row = new_trade(draft(sign, False))
    for sec, offset in enumerate([0, 1, 2, 0], 1):
        row = step(row, sec, 40000 + sign * offset)
        assert not row.get('提醒觸發時間')
    assert step(row, 5, 40000 + sign)['進場時間'] == at(5)
    assert step(row, 5, 40000 + sign * 26)['回測階段'] == '等回測'
    assert step(row, 45, 40000 + sign)['狀態'] == '訊號失效'


@pytest.mark.parametrize('sign', [1, -1])
def test_early_exit_observed_only(sign):
    row = step(new_trade(draft(sign)), 1, 40000)
    row = step(row, 31, 40000)
    assert row['動能偏弱']
    assert step(row, 61, 40000 - sign)['出場原因'] == '突破失敗'
    assert step(row, 61, 40000 - sign * 100)['出場原因'] == '停損'
    assert step(row, 64, 40000 - sign)['資料缺口']
    assert not step(row, 64, 40000 - sign).get('結案時間')
    for sec in (61, 91):
        row = step(row, sec, 40000 + sign * 35)
    assert step(row, 121, 40000 + sign * 5, 短波EMA5=40000 + sign * 10)['出場原因'].endswith('EMA5')


def test_cooldown_both_sides_and_completed_structure():
    for n, secs in [(1, 60), (2, 180)]:
        history = dict(stops=n, last_stop=at(0))
        assert cooldown(history, at(secs - 1), {})
        assert not cooldown(history, at(secs), {})
    history = dict(stops=3, last_stop=at(0))
    aligned = context(dict(short_wave_direction='偏空', hourly=dict(direction='偏空'),
                           intraday_state=dict(is_down_bar=True),
                           short_wave=dict(ema_fast=12., ema_slow=15., completed_bar_end=at(300))), '偏空')
    assert cooldown(history, at(299), aligned)
    assert cooldown(history, at(300), {**aligned, '短波共振': False})
    assert not cooldown(history, at(300), aligned)


def test_delay_only_estimates_when_continuously_executable_and_verified():
    row = step(new_trade(draft()), 1, 40000)
    for sec in (3, 4, 6):
        row = step(row, sec, 40000 + sec)
    row = step(row, 7, 40300)
    assert len(row['延遲成交觀察']) == 3
    row['同步確認'] = True
    metrics, _ = short_wave_operability([row])
    assert metrics['四版延遲2秒同出場均損益'] == row['模擬損益'] - 30 * row['成本設定']['futures_contracts']
    for change in [dict(資料缺口=True), dict(同步確認=False)]:
        assert not short_wave_operability([{**row, **change}])[0]['四版延遲2秒樣本']


def test_synced_pending_cannot_enter_over_holding(tmp_path):
    tracker = ModelTracker(tmp_path / 'test.sqlite', start=False)
    held = step(new_trade(draft()), 1, 40000)
    pending = new_trade(draft(-1, published=2))
    tracker.merge_synced_rows([held, pending])
    tracker.process([], {'期貨|TMFJ6|短波5分K': dict(來源時間=at(3), 交易日=at(0)[:10], 有效=True,
                    串流識別='stream', 序號=2, 價格=40000, 進場許可=True, 短波共振=True, 短波管理=True,
                    短波許可計畫ID=pending['原始計畫ID'])})
    records = tracker.records()
    assert len(records) == 2 and sum(bool(r.get('進場時間')) for r in records) == 1
    assert any(r['狀態'] == '訊號失效' for r in records)


def test_stop_cooldown_reaches_producer_and_writer(tmp_path):
    tracker, state, evaluate = lifecycle_adapter(tmp_path)
    for sec, price in enumerate([41253, 41254, 41219, 41253]):
        tick(state, 'TMFJ6', price, sec)
        result = evaluate(sec, price=price)
    assert '冷卻' in result['short_wave_permission']
    tracker.process([draft(-1, published=4)], {})
    assert len(tracker.records()) == 1
    tick(state, 'TMFJ6', 41253, 62)
    evaluate(62)
    assert len(tracker.records()) == 2


def test_notice_is_once_and_distinct_from_formal_entry():
    from types import SimpleNamespace
    from test_core_calculations import load_app_symbols
    ns = load_app_symbols('render_short_wave_status', '_safe_number', '_as_float')
    messages = []
    ns['st'] = SimpleNamespace(session_state={}, toast=lambda msg, icon: messages.append((msg, icon)),
                               markdown=lambda *args, **kwargs: None)
    row = new_trade(draft())
    for _ in range(2):
        ns['render_short_wave_status']({}, {'fresh': True, 'live_price': 39995}, row)
    short = new_trade(draft(-1))
    ns['render_short_wave_status']({}, {'fresh': True, 'live_price': 40005}, short)
    assert messages == [(':red[微台5分多｜接近計畫價，等確認]', '🎯'),
                        (':green[微台5分空｜接近計畫價，等確認]', '🎯')]
    assert '提醒觸發時間' not in row


def test_legacy_holding_retains_old_exit_policy():
    row = step(new_trade({**draft(), '策略版本': 'V1.2-test-短波鎖定3'}), 1, 40000)
    row = step(row, 2, 40080)
    assert '保利價' not in row
    assert step(row, 3, 39950)['狀態'] == '模擬持倉'
