import pytest

import index_policy as policy
from model_tracking import ModelTracker, new_trade
from test_index_policy import plan, step, at


def held(sign, revision=4):
    signal = plan(policy.KINDS[0], sign, aligned=True, night=True,
                  settings=dict(policy.current(), revision=revision))
    row = step(new_trade(signal), 1, 40000 + sign)
    return signal, step(row, 2, 40000 + sign * 2)


@pytest.mark.parametrize('sign', [1, -1])
def test_early_cover(sign):
    _, row = held(sign)
    fill = row['模擬進場價']
    price = fill + sign * 42
    row = step(row, 3, price)
    assert not row.get('保利價')
    row = step(row, 4, price)
    floor = row['保利價']
    assert 0 < sign * (floor - fill) < 42
    closed = step(row, 5, floor)
    assert closed['出場原因'] == '保利'
    assert closed['模擬損益'] >= 0


@pytest.mark.parametrize('mode', ['old', 'gap', 'fade', 'late'])
def test_unconfirmed(mode):
    _, row = held(1, 3 if mode == 'old' else 4)
    row = step(row, 3, 40045)
    if mode == 'fade':
        row = step(row, 3.5, 40020)
    if mode == 'gap':
        row['資料缺口'] = True
    row = step(row, 9 if mode == 'late' else 4, 40045)
    assert not row.get('保利價')


@pytest.mark.parametrize('sign', [1, -1])
def test_retry(tmp_path, sign):
    tracker = ModelTracker(tmp_path / 'test.db', start=False)
    signal, row = held(sign)
    row = step(row, 3, 40000 - sign * 110)
    assert row['出場原因'] == '停損'
    with tracker.write_db() as db:
        tracker.store(db, row)
        for sec, offset in [(60, 0), (60, 60), (190, 0)]:
            candidate = new_trade(dict(signal, 來源時間=at(sec), 計畫發布時間=at(sec),
                                       進場價=40000 + sign * offset,
                                       停損價=40000 + sign * (offset - 99)))
            tracker._failure_guard(db, candidate)
            if offset or sec == 190:
                assert '連敗重驗' not in candidate
                continue
            assert candidate['連敗重驗'] == 0
            for i in range(1, 4):
                candidate = step(candidate, sec + i, 40000 + sign * i)
                assert bool(candidate.get('模擬進場價')) == (i == 3)


def test_expired_nearby_guard():
    row = new_trade(plan(policy.KINDS[0], 1, aligned=True, night=True))
    row.update(連敗截止=at(2), 連敗重驗=20)
    row = step(row, 1, 40001)
    assert row['逆勢確認']['階段'] == '等回測'
    row = step(row, 3, 40002)
    assert not row.get('逆勢確認')
