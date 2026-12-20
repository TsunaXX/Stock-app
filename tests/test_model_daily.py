import shutil
import subprocess

import pytest

from model_tracking import ModelTracker


def test_daily_storage():
    if not shutil.which('node'):
        pytest.skip('Node required for Apps Script tests')
    subprocess.run(['node', 'tests/model_daily.cjs'], check=True)


def test_same_version_can_expand_dates_without_loading_old_months(tmp_path):
    tracker = ModelTracker(tmp_path/'daily.sqlite', 'fake', start=False)
    catalog = dict(model_schema=1, model_history=1, model_sync=2, model_daily=1,
                   model_months=['202001','202002','209901'], model_versions={'202001':'2','202002':'3','209901':'4'},
                   model_active_months={}, model_days={'202001':{'20200101':False},
                   '202002':{'20200201':True,'20200202':False},'209901':{'20990101':False}})
    calls = []

    def get(scope, *, days=None):
        if scope == 'strategy_signals':
            return catalog
        calls.append(sorted(days))
        return dict(model_selected_days=sorted(days), model_version=catalog['model_versions'][scope[-6:]], model_trades=[{'交易日':d} for d in days])

    tracker.remote_get = get
    tracker.merge_synced_rows = lambda rows, indexed: None
    tracker.sync()
    assert calls == [['20990101'], ['20200201']]
    tracker.request_history('2020-02-02', '2020-02-02')
    tracker.sync()
    tracker.sync()
    assert calls[2:] == [['20200201','20200202']]
    tracker.request_history('2020-01-01','2020-01-01')
    tracker.sync()
    assert calls[3:] == [['20200101']]
    assert tracker.sync_months(catalog,['202001'])[0] == '202001'
