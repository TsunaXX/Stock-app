"""Distinguish unentered gaps from incomplete and confirmed model outcomes."""
import json
from types import SimpleNamespace

from model_tracking import ModelTracker
from test_core_calculations import load_app_symbols


def test_short_wave_summary_keeps_gap_population_and_sync_counts_separate(tmp_path):
    tracker = ModelTracker(tmp_path / 'short_wave_summary.sqlite', start=False)
    day = '2026-12-11'
    product = 'TMFL6|短波5分K'
    complete = {
        '交易日': day, '狀態': '已平倉', '資料缺口': False, '模擬進場價': 36824,
        '模擬損益': 0, '識別版本': 2, '同步確認': True,
    }
    rows = [
        {**complete, '狀態': '訊號失效', '模擬進場價': None, '資料缺口': True},
        {**complete, '資料缺口': True},
        {**complete, '狀態': '模擬持倉', '資料缺口': True, '同步確認': False},
        {**complete, '同步確認': False},
        complete,
        {**complete, '識別版本': 1, '同步確認': False},
        {**complete, '模擬損益': None, '同步確認': False},
        {**complete, '交易日': '2026-12-10', '資料缺口': True},
    ]
    try:
        with tracker.write_db() as db:
            for index, row in enumerate(rows):
                slot = product + '|期貨|當沖|' + str(index)
                db.execute('INSERT INTO trades VALUES (?,?,?,?,?,?)',
                           (str(index), '202612', slot, row['狀態'], json.dumps(row), 0))

        summary = tracker.short_wave_summary(product, day)
        assert summary['confirmed'] == 6
        assert summary['open'] == 1
        assert summary['gaps'] == 3
        assert summary['entered_gaps'] == 2
        assert summary['unentered_gaps'] == 1
        assert summary['pending_sync'] == 1
        assert summary['valid'] == 2
        assert summary['current']['狀態'] == '模擬持倉'
        with tracker.write_db() as db:
            stored_bodies = [body for body, in db.execute('SELECT body FROM trades ORDER BY id')]
        assert list(map(json.loads, stored_bodies)) == rows
    finally:
        tracker.close()


def test_short_wave_card_labels_all_evidence_categories():
    ns = load_app_symbols('render_short_wave_status')
    lines = []
    ns['st'] = SimpleNamespace(session_state={}, markdown=lambda value, **_kwargs: lines.append(value))
    ns['render_short_wave_status'](
        {'confirmed': 6, 'open': 1, 'gaps': 3, 'entered_gaps': 2, 'unentered_gaps': 1,
         'pending_sync': 1, 'valid': 2},
        {'fresh': True}, None,
    )
    assert len(lines) == 1
    assert all(label in lines[0] for label in (
        '今日模型', '進場 6', '持倉 1', '已確認有效 2', '完整待同步 1',
        '已進場缺口 2', '未進場缺口 1', '缺口合計 3',
    ))
