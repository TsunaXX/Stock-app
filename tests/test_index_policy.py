import json

import pytest

import index_policy as policy
from model_tracking import ModelTracker, new_trade
from test_short_wave_v4 import at, draft, step


def plan(kind, sign, reverse=False, aligned=False, night=False, settings=None):
    row = draft(sign, aligned)
    if kind != policy.KINDS[0]:
        row.pop('短波鎖定')
    elif night:
        row['策略版本'] = 'V1.2-test-短波鎖定5'
    row.update(計畫類型=kind, 商品鍵='TMFJ6|' + kind, 條件快照={
        '指數規則': settings or policy.current(), '逆勢': reverse, '趨勢共振': aligned})
    return row


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('kind', policy.KINDS)
def test_direct_trend_entry_identical_and_two_adverse_ticks(kind, sign):
    signal = plan(kind, sign, aligned=True)
    legacy = new_trade(dict(signal, 條件快照={}))
    row = step(new_trade(signal), 1, 40000)
    legacy = step(legacy, 1, 40000)
    assert row['模擬進場價'] == legacy['模擬進場價'] == 40000 + sign
    delay = policy.current()['failure_seconds'][policy.KINDS.index(kind)]
    for s in range(10, delay, 10):
        row, legacy = [step(x, s, 40000) for x in (row, legacy)]
    for s in (delay+1, delay+2):
        row, legacy = [step(x, s, 40000-sign*30) for x in (row, legacy)]
        if s == delay+1:
            assert row['狀態'] == '模擬持倉'
    assert row['出場原因'] == '突破失敗'
    # The legacy 5-minute row has its own 60-second breakout-failure rule (IG7 delays are longer).
    assert legacy['狀態'] == ('已平倉' if kind == policy.KINDS[0] and delay >= 60 else '模擬持倉')


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('kind', policy.KINDS)
def test_retest_hold_and_gap(kind, sign):
    row = new_trade(plan(kind, sign, reverse=True))
    for s, delta in enumerate([1, 0, 2, -1, 2], 1):
        row = step(row, s, 40000+sign*delta)
        assert row['狀態'] == '等待進場'
    gap = dict(row, 資料缺口=True)
    assert not step(gap, 6, 40000+sign*3).get('模擬進場價')
    assert step(row, 6, 40000+sign*3)['模擬進場價'] == 40000+sign*4


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('kind', policy.KINDS)
def test_trend_trail_never_recedes(kind, sign):
    row = new_trade(plan(kind, sign, aligned=True, night=True))
    row = step(row, 1, 40000+sign)
    row = step(row, 2, 40000+2*sign)
    assert row['進場共振']
    fill, risk = row['模擬進場價'], row['初始風險']
    below = 45 if kind == policy.KINDS[0] and policy.current().get('revision', 0) >= 6 else 60
    row = step(row, 3, fill + sign*below)
    assert row.get('保利價') is None
    row = step(row, 4, fill + sign*2*risk)
    cfg = policy.current()
    trail = ((cfg['trend_short_trail_r'] if cfg.get('revision', 0) >= 7 else cfg['night_trail_r'])
             if kind == policy.KINDS[0] else cfg['trend_trail_r'])
    expected = 2 - trail
    old = row['保利價']
    assert expected*risk - .01 <= sign*(old-fill) <= expected*risk+1
    assert step(row, 5, fill + sign*1.5*risk)['保利價'] == old


def test_config_reload_and_invalid_file_preserve_open_positions(tmp_path, monkeypatch):
    path = tmp_path / 'test.json'
    cfg = json.loads(policy.FILE.read_text(encoding='utf8'))
    monkeypatch.setattr(policy, 'FILE', path)
    def load():
        policy._read.cache_clear()
        return policy.current()
    path.write_text(json.dumps(cfg))
    old = load()
    opened = step(new_trade(plan(policy.KINDS[1], 1, aligned=True, settings=old)), 1, 40000)
    path.write_text(json.dumps(dict(cfg, trend_trail_r=1.5)))
    updated = load()
    assert old['tag'] != updated['tag']
    after = step(new_trade(plan(policy.KINDS[1], 1, aligned=True, settings=updated)), 1, 40000)
    path.write_text('{}')
    assert load() is None
    assert step(opened, 2, 40201)['保利價'] == 40081
    assert step(after, 2, 40201)['保利價'] == 40051


def test_duplicate_structure_ignored_across_sessions(tmp_path):
    tracker = ModelTracker(tmp_path / 'test.db', start=False)
    row = plan(policy.KINDS[0], 1, aligned=True)
    row['短波完成K'] = at(0)
    tracker.process([row], {})
    tracker.process([], {'期貨|' + row['商品鍵']:dict(有效=True, 交易日=row['交易日'], 來源時間=at(1),
                    價格=39899, 序號=1, 串流識別='tmf')})
    assert tracker.records()[0]['狀態'] == '訊號失效'
    other = ModelTracker(tmp_path / 'test.db', start=False)
    other.process([dict(row, 計畫發布時間=at(2), 來源時間=at(2))], {})
    assert len(other.records()) == 1
    other.process([dict(row, 計畫發布時間=at(301), 來源時間=at(301), 短波完成K=at(300))], {})
    assert len(other.records()) == 2


@pytest.mark.parametrize('sign', [1, -1])
@pytest.mark.parametrize('kind', policy.KINDS)
def test_switch_retires_unfilled_but_keeps_old_held_until_exit(tmp_path, sign, kind):
    tracker = ModelTracker(tmp_path / 'release.db', start=False)
    legacy = plan(kind, sign, aligned=True)
    legacy['條件快照'] = {}
    key = '期貨|' + legacy['商品鍵']
    updated = plan(kind, sign, aligned=True)
    updated['策略版本'] = updated['策略版本'].replace('test', 'test-IG')
    def quote(n, delta):
        return {key:dict(交易日=legacy['交易日'], 來源時間=at(n), 有效=True, 價格=40000+sign*delta,
                         串流識別='ticks', 序號=n, 指數版本=policy.current()['tag'], 進場許可=True)}
    tracker.process([legacy], {})
    tracker.process([], quote(1, 0))
    old, = tracker.records()
    assert old['狀態'] == '訊號失效' and not old.get('模擬進場價')
    held = step(new_trade(legacy), 1, 40000)
    held['串流識別'] = 'ticks'
    held['串流序號'] = {'ticks': 1}
    tracker = ModelTracker(tmp_path / 'held.db', start=False)
    with tracker.write_db() as db:
        tracker.store(db, held)
    tracker.process([updated], quote(2, 201))
    old, = tracker.records()
    assert old['策略版本'] == legacy['策略版本'] and old['保利價'] == 40000+sign*(121 if kind == policy.KINDS[0] else 101)
    tracker.process([], quote(3, 99))
    assert tracker.records()[0]['狀態'] == '已平倉'
    tracker.process([dict(updated, 計畫發布時間=at(400), 來源時間=at(400))], {})
    assert {x['策略版本'] for x in tracker.records()} == {updated['策略版本'], legacy['策略版本']}


@pytest.mark.parametrize('sign', [1, -1])
def test_classification_uses_observed_peers(sign):
    direction = '偏多' if sign > 0 else '偏空'
    other = '偏空' if sign > 0 else '偏多'
    snap = dict(intraday_state={'is_up_bar': sign > 0, 'is_down_bar': sign < 0},
                hourly={'direction':direction}, short_wave_direction=direction,
                short_wave={'ema_fast':40000+sign, 'ema_slow':40000})
    specs = [plan(k, sign) for k in policy.KINDS]
    policy.attach(specs, snap, policy.current())
    assert all(x['條件快照']['趨勢共振'] and not x['條件快照']['逆勢'] for x in specs)
    snap['hourly']['direction'] = other
    specs[-1]['方向'] = other
    policy.attach(specs, snap, policy.current())
    assert all(x['條件快照']['逆勢'] and not x['條件快照']['趨勢共振'] for x in specs)
