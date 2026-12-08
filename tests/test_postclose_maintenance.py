"""Official feed and background post-close regression checks."""
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from test_core_calculations import APP_PATH, load_app_symbols


def helpers(*extra):
    return load_app_symbols('restore_stock_quick_search', 'dispatch_postclose_sync', '_as_float', '_ranking_number', '_ranking_market_date',
                            '_ranking_clamp', 'strategy_ranking_weights', 'postclose_risk_version', 'enrich_futures_ranking_fields', '_safe_number', *extra)


def context():
    return {'date': '20261002', 'errors': [], 'source_dates': {
        name: '20261002' for name in ('上市法人', '上市融資券', '上櫃法人', '上櫃融資券',
                                     '上市估值', '上櫃估值', '期貨法人')},
        'stocks': {'1815': {'foreign_net': 0, 'trust_net': 0, 'dealer_net': 0}}, 'scales': {}}


def test_chip_readiness_accepts_zero_but_rejects_missing_or_wrong_date():
    ns = helpers('ranking_context_issues')
    rows = pd.DataFrame([{'代號': '1815'}])
    check = ns['ranking_context_issues']
    data = context()
    assert check(data, rows, 'stock', date(2026, 10, 2)) == []
    data['stocks']['1815']['trust_net'] = None
    assert '1815 法人籌碼缺項' in check(data, rows, 'stock', date(2026, 10, 2))
    data['stocks']['1815']['margin_delta'] = None
    assert '1815 融資券缺項' in check(data, rows, 'stock', date(2026, 10, 2))
    data['source_dates']['上櫃法人'] = '20261001'
    assert '上櫃法人尚未就緒' in check(data, rows, 'stock', date(2026, 10, 2))


def test_official_source_rejects_empty_error_and_mixed_dates():
    ns = helpers('fetch_ranking_source')
    payload = [[]]
    ns['requests'] = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: payload[0]))
    ns['_TPEX_ORIGIN'] = 'https://www.tpex.org.tw/'
    fetch = ns['fetch_ranking_source']
    for invalid in ([], {'stat': 'ERROR', 'date': '20261002'},
                    [{'Date': '1151002', 'Code': '2330'}, {'Date': '1151001', 'Code': '2317'}]):
        payload[0] = invalid
        with pytest.raises(ValueError):
            fetch('twse_valuation', 'https://example.test/', None, '20261002')
    payload[0] = [{'Date': '1151002', 'Code': '2330'}]
    assert fetch('twse_valuation', 'https://example.test/', None, '20261002') == payload[0]


def test_tpex_parser_preserves_zero_and_missing_margin():
    ns = helpers('fetch_post_close_stock_ranking_context')
    ns.update(TWSE_MONTHLY_REVENUE_URL='revenue', TPEX_MONTHLY_REVENUE_URL='revenue')
    data = {
        'tpex_institutional': [{'Date': '1151002', 'SecuritiesCompanyCode': '1815',
            'TotalDifference': '12,000',
            'Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference': 0,
            'ForeignInvestorsInclude MainlandAreaInvestors-Difference': '999',
            'SecuritiesInvestmentTrustCompanies-Difference': '12000', 'Dealers-Difference': '0'}],
        'tpex_margin': [{'Date': '1151002', 'SecuritiesCompanyCode': '1815',
            'MarginPurchaseBalance': '--', 'MarginPurchaseBalancePreviousDay': '2',
            'ShortSaleBalance': '0', 'ShortSaleBalancePreviousDay': '0'}],
    }
    ns['fetch_ranking_source'] = lambda name, *args: data.get(name, [])
    row = ns['fetch_post_close_stock_ranking_context']('20261002', 'stock')['stocks']['1815']
    assert row['foreign_net'] == 0  # excludes foreign dealers, and 0 is not missing
    assert row['trust_net'] == 12000
    assert row['margin_delta'] is None
    assert row['short_delta'] == 0


def test_stock_daytrade_fetches_only_four_chip_sources_and_ignores_fundamental_failures():
    ns = helpers('fetch_post_close_stock_ranking_context', 'ranking_context_issues')
    ns.update(TWSE_MONTHLY_REVENUE_URL='revenue', TPEX_MONTHLY_REVENUE_URL='revenue')
    calls = []
    def fetch(name, *args):
        calls.append(name)
        if name.endswith(('valuation', 'revenue', 'eps')):
            raise ConnectionError('fundamentals unavailable')
        return []
    ns['fetch_ranking_source'] = fetch
    ns['fetch_post_close_stock_ranking_context']('20261002', 'stock', '當沖')
    assert set(calls) == {'twse_institutional', 'tpex_institutional', 'twse_margin', 'tpex_margin'}
    data = context()
    for source in ('上市估值', '上櫃估值'):
        data['source_dates'].pop(source)
    data['errors'] = ['twse_valuation: ConnectionError', 'tpex_revenue: ValueError', 'twse_eps: timeout']
    rows = pd.DataFrame([{'代號': '1815'}])
    assert not ns['ranking_context_issues'](data, rows, 'stock', date(2026, 10, 2), '當沖')
    assert ns['ranking_context_issues'](data, rows, 'stock', date(2026, 10, 2), '波段')
    data['stocks']['1815']['foreign_net'] = None
    assert ns['ranking_context_issues'](data, rows, 'stock', date(2026, 10, 2), '當沖') == ['1815 法人籌碼缺項']


def test_daytrade_scores_all_rows_without_calling_fundamentals_and_swing_still_uses_them():
    ns = helpers('_stock_ranking_technical_component', '_ranking_chip_component',
                 '_ranking_average', '_ranking_component_from_items', '_combine_ranking_components', '_score_stock_post_close')
    row = {'代號': '1815', '收盤價': 100, '_ma5': 99, '漲跌幅': 1}
    ns['_ranking_fundamental_component'] = lambda *a: (_ for _ in ()).throw(AssertionError('must not score fundamentals'))
    daytrade = ns['_score_stock_post_close'](row, '當沖', context())
    assert daytrade['coverage'] == 100 and '基本' not in daytrade['reason']
    ns['_ranking_fundamental_component'] = lambda *a: {'signal': 1, 'quality': 90, 'coverage': 1, 'text': 'EPS'}
    assert '基本偏多' in ns['_score_stock_post_close'](row, '波段', context())['reason']


def test_background_daytrade_survives_failed_swing_and_rebuilds_legacy_formula():
    ns = helpers('build_postclose_job', 'ranking_context_issues', 'postclose_scope')
    calls = []
    def fetch(*a, **kw):
        calls.append(kw['strategy_mode'])
        if kw['strategy_mode'] == '波段':
            raise ConnectionError('fundamentals offline')
        return context()
    ns['fetch_post_close_stock_ranking_context'] = fetch
    ns['build_strategy_ranking_entries'] = lambda rows, *a, **kw: [
        {'code': row['代號'], 'score': 90, 'reason': '籌碼'} for _, row in rows.iterrows()]
    rows = pd.DataFrame([{'代號': '1815', '_strategy_close': 100, '_strategy_change_rate': 0,
                         '_ma5': 99, '_strategy_data_as_of': '2026/10/02'}])
    legacy = {'daytrade': {'target_date': '2026-10-02', 'entries': [{'code': '1815', 'score': 50}]}}
    result = ns['build_postclose_job']({'stock': rows}, date(2026, 10, 2), False, False,
                                     {'updated': '2026/10/02', 'errors': []}, legacy)
    assert calls == ['當沖', '波段']
    assert set(result['rankings']['stock']) == {'daytrade'}
    snapshot = result['rankings']['stock']['daytrade']
    assert snapshot['entries'][0]['score'] == 90
    assert snapshot['weights'] == {'technical': .6, 'chips': .4, 'fundamental': 0}
    assert 'stock:swing' in result['errors'] and legacy['daytrade']['entries'][0]['score'] == 50
    calls.clear()
    result = ns['build_postclose_job']({'stock': rows}, date(2026, 10, 2), False, False,
                                     {'updated': '2026/10/02', 'errors': []}, legacy, ('當沖',))
    assert calls == ['當沖'] and not result['errors']


def test_missing_risk_retries_in_stock_job_but_failure_preserves_last_complete_lists():
    ns = helpers('build_postclose_job', 'merge_market_risk_refresh')
    previous = {'updated': '2026/10/02', 'attention': {'1815': 2}, 'disposition': ['2330'],
                'errors': ['上櫃注意連線失敗']}
    calls = []
    def fetch():
        calls.append(True)
        return {}, [], [], {}, ['上櫃處置公告頁連線失敗']
    ns['fetch_market_risk_lists'] = fetch
    ns['fetch_post_close_stock_ranking_context'] = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('incomplete risk'))
    result = ns['build_postclose_job']({'stock': pd.DataFrame([{'代號': '1815'}])}, date(2026, 10, 2),
                                     False, False, previous, stock_modes=('當沖',))
    assert calls == [True] and result['rankings'] == {}
    assert result['risk']['attention'] == previous['attention']
    assert result['risk']['disposition'] == previous['disposition'] and result['risk']['using_last_success']
    assert result['errors']['注意／處置'] == '上櫃處置公告頁連線失敗'
    assert result['errors']['stock'] == '注意／處置名單尚未完整'
    assert previous['errors'] == ['上櫃注意連線失敗']


def test_daytrade_ranking_page_shows_60_40_and_keeps_legacy_scores_hidden():
    import ast
    from streamlit.testing.v1 import AppTest
    source = APP_PATH.read_text(encoding='utf-8')
    names = {'render_strategy_ranking', 'strategy_ranking_weights', 'format_ranking_reason_component',
             'format_ranking_entry_identity'}
    functions = '\n\n'.join(ast.get_source_segment(source, node) for node in ast.parse(source).body
                            if isinstance(node, ast.FunctionDef) and node.name in names)
    app_source = '''
import html
import pandas as pd
import streamlit as st
from datetime import date
_post_close_target_date = lambda: (pd.Timestamp('2026-10-06 10:00'), date(2026, 10, 5))
parse_strategy_data_time = pd.Timestamp
st.session_state.setdefault('stock_strategy_ranking_snapshots', {'daytrade': {
    'weights': {'technical': .6, 'chips': .4, 'fundamental': 0},
    'source_date': '20261005', 'target_date': '2026-10-05', 'updated_at': '2026-10-06T08:00:00+08:00',
    'entries': [{'code':'1815','name':'富喬','score':80,'direction':'多','coverage':100,'reason':'技術偏多｜籌碼偏多'}]}})
st.session_state['_stock_swing_ranking_waiting'] = ['上櫃估值尚未就緒']
st.session_state['_stock_daytrade_ranking_waiting'] = []
''' + functions + "\nrender_strategy_ranking(pd.DataFrame([{'代號':'1815'}]), '當沖', '股票')"
    app = AppTest.from_string(app_source).run()
    assert not app.exception
    displayed = '\n'.join(item.value for item in [*app.markdown, *app.caption])
    assert '技術 60%' in displayed and '籌碼 40%' in displayed
    assert '基本 0%' not in displayed and '月營收' not in displayed and 'EPS' not in displayed
    assert '基本面採' not in displayed and '估值尚未就緒' not in displayed
    app.session_state['stock_strategy_ranking_snapshots']['daytrade'].pop('weights')
    app.run()
    assert not app.exception and app.info
    assert not any('(80·多)' in item.value for item in app.markdown)


def test_maintenance_freeze_and_postclose_boundaries():
    ns = helpers('_post_close_target_date', 'postclose_maintenance_window')
    ns['is_market_closed_func'] = lambda d: d.weekday() >= 5
    window = ns['postclose_maintenance_window']
    assert window('2026-10-05 08:29:59')[1:] == (date(2026, 10, 2), True, True)
    assert window('2026-10-05 08:30:00')[2:] == (False, False)
    assert window('2026-10-05 14:30:00')[1:] == (date(2026, 10, 5), True, False)
    assert window('2026-10-05 20:59:59')[3] is False
    assert window('2026-10-05 21:00:00')[1:] == (date(2026, 10, 5), True, True)
    assert window('2026-10-04 10:00:00')[1:] == (date(2026, 10, 2), True, True)


def test_snapshot_readiness_tracks_both_modes_and_visible_contract_month():
    ns = helpers('postclose_scope', 'postclose_snapshot_ready')
    rows = pd.DataFrame([{'期貨代碼': 'TX', '契約月份': '202610'}])
    snapshot = {'complete': True, 'target_date': '2026-10-02', 'scope': ['TX:202610']}
    check = ns['postclose_snapshot_ready']
    assert not check({'daytrade': snapshot, 'swing': snapshot}, rows, 'futures', date(2026, 10, 2))
    snapshot.update(contract_keys=True, entries=[{'code': 'TX:202610'}])
    assert check({'daytrade': snapshot, 'swing': snapshot}, rows, 'futures', date(2026, 10, 2))
    assert not check({'daytrade': snapshot}, rows, 'futures', date(2026, 10, 2))
    rows['契約月份'] = '202611'
    assert not check({'daytrade': snapshot, 'swing': snapshot}, rows, 'futures', date(2026, 10, 2))


def test_background_job_uses_closed_prices_and_keeps_room_failures_independent():
    ns = helpers('build_postclose_job', 'ranking_context_issues', 'postclose_scope')
    captured = []
    ns['fetch_post_close_stock_ranking_context'] = lambda *a, **kw: context()
    def score(rows, mode, **kwargs):
        captured.append(rows.iloc[0].to_dict())
        return [{'code': '1815', 'score': 80, 'reason': '籌碼'}]
    ns['build_strategy_ranking_entries'] = score
    ns['fetch_postclose_futures_rows'] = lambda target: (_ for _ in ()).throw(ValueError('not ready'))
    stocks = pd.DataFrame([{'代號': '1815', '收盤價': 120, '漲跌幅': 10,
                           '_strategy_close': 100, '_strategy_change_rate': 0, '_ma5': 99,
                           '_strategy_data_as_of': '2026/10/02', '_daytrade_vwap': 119}])
    futures = pd.DataFrame([{'期貨代碼': 'TX', '契約鍵': 'TX:202610', '契約月份': '202610'}])
    result = ns['build_postclose_job']({'stock': stocks, 'futures': futures}, date(2026, 10, 2),
                                      False, False, {'updated': '2026/10/02', 'errors': []})
    assert set(result['rankings']['stock']) == {'daytrade', 'swing'}
    assert 'futures' not in result['rankings']
    assert result['errors']['futures'] == 'not ready'
    assert captured[0]['收盤價'] == 100 and captured[0]['漲跌幅'] == 0
    assert '_daytrade_vwap' not in captured[0]
    assert stocks.iloc[0]['收盤價'] == 120


def test_failed_context_cannot_overwrite_existing_snapshot():
    ns = helpers('refresh_strategy_ranking_snapshots', 'ranking_context_issues')
    old = {'daytrade': {'entries': [{'code': '1815', 'score': 80}]}}
    state = {'stock_strategy_ranking_snapshots': old}
    ns['st'] = SimpleNamespace(session_state=state)
    ns['ranking_snapshot_refresh_allowed'] = lambda *a: True
    ns['_state_updated_at'] = lambda *a: None
    ns['_post_close_target_date'] = lambda *a: (None, date(2026, 10, 2))
    ns['is_market_closed_func'] = lambda *a: True
    ns['resolve_post_close_ranking_context'] = lambda *a, **kw: {'errors': ['上櫃法人 timeout']}
    assert not ns['refresh_strategy_ranking_snapshots'](pd.DataFrame([{'代號': '1815'}]), 'stock', analysis=True)
    assert state['stock_strategy_ranking_snapshots'] is old
    assert state['_stock_ranking_waiting']


def test_manual_analysis_saves_daytrade_without_overwriting_failed_swing():
    ns = helpers('refresh_strategy_ranking_snapshots', 'ranking_context_issues')
    old_swing = {'entries': [{'code': '1815', 'score': 70}]}
    state = {'stock_strategy_ranking_snapshots': {'swing': old_swing}}
    ns['st'] = SimpleNamespace(session_state=state)
    ns['ranking_snapshot_refresh_allowed'] = lambda *a: True
    ns['_state_updated_at'] = lambda *a: None
    ns['_post_close_target_date'] = lambda *a: (None, date(2026, 10, 2))
    ns['is_market_closed_func'] = lambda *a: True
    data = context()
    data['errors'] = ['twse_eps: ConnectionError']
    data['source_dates'].pop('上市估值')
    ns['resolve_post_close_ranking_context'] = lambda *a, **kw: data
    ns['build_strategy_ranking_entries'] = lambda *a, **kw: [{'code': '1815', 'score': 90}]
    assert ns['refresh_strategy_ranking_snapshots'](pd.DataFrame([{'代號': '1815'}]), 'stock', analysis=True)
    assert state['stock_strategy_ranking_snapshots']['daytrade']['entries'][0]['score'] == 90
    assert state['stock_strategy_ranking_snapshots']['swing'] is old_swing
    assert not state['_stock_daytrade_ranking_waiting'] and state['_stock_swing_ranking_waiting']

def test_background_completion_respects_freeze_and_newer_manual_snapshot():
    import ast
    import time
    from test_core_calculations import APP_PATH
    ns = helpers('_post_close_target_date', 'postclose_maintenance_window', 'postclose_scope', 'check_intraday_auto_timer', 'supplement_frozen_stock_rankings')
    tree = ast.parse(APP_PATH.read_text(encoding='utf-8'))
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                and node.name == 'render_postclose_maintenance')
    node.decorator_list = []
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), APP_PATH, 'exec'), ns)
    ns['is_market_closed_func'] = lambda day: day.weekday() >= 5
    ns['time'] = time
    ns['check_model_stock_closes'] = lambda: None
    current = [pd.Timestamp('2026-10-05 08:30:00', tz='Asia/Taipei')]
    def timestamp(value):
        return pd.Timestamp(value)
    timestamp.now = lambda **kw: current[0]
    ns['pd'] = SimpleNamespace(Timestamp=timestamp)
    old = {'daytrade': {'updated_at': 'new-manual', 'entries': [1]}}
    pending = SimpleNamespace(done=lambda: True, result=lambda: {
        'rankings': {'stock': {'daytrade': {'updated_at': 'background', 'scope': ['1815']}}}, 'errors': {}})
    state = {'stock_strategy_ranking_snapshots': old, '_postclose_maintenance': {
        'sync_restored': True, 'seed_loaded': True, 'future': pending, 'target': '2026-10-02', 'versions': {'stock': {'daytrade': 'old-manual'}}}}
    ns['st'] = SimpleNamespace(session_state=state, caption=lambda *a: None)
    ns['render_postclose_maintenance']()
    assert state['stock_strategy_ranking_snapshots'] is old
    assert 'future' not in state['_postclose_maintenance']
    current[0] = pd.Timestamp('2026-10-04 21:00:00', tz='Asia/Taipei')
    state['_postclose_maintenance'].update(future=pending, phase='2026-10-02:2026-10-04:postclose', scopes={})
    ns['render_postclose_maintenance']()
    assert state['stock_strategy_ranking_snapshots'] is old

def test_tpex_eps_supports_official_english_company_code():
    ns = helpers('fetch_ranking_source')
    payload = [{'SecuritiesCompanyCode': '1815', '基本每股盈餘': '2.24'}]
    ns['requests'] = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: payload))
    ns['_TPEX_ORIGIN'] = 'unused'
    assert ns['fetch_ranking_source']('tpex_eps', 'https://example.test', None, '20261002') == payload


def test_saved_futures_scope_keeps_contract_month_and_ignores_removed_rows():
    from test_futures_ranking_identity import contract_helpers
    ns = contract_helpers('postclose_futures_seed_rows')
    select = ns['select_futures_ranking_contracts']
    ns['select_futures_ranking_contracts'] = lambda rows: select(rows, '2026-10-19T10:00:00+08:00')
    saved = {'universe': [{'期貨代碼': 'TX', '契約鍵': 'TX:202610', '契約月份': '202610'},
                          {'期貨代碼': 'TX', '契約鍵': 'TX:202611', '契約月份': '202611'},
                          {'期貨代碼': 'TMF', '契約鍵': 'TMF:202610', '契約月份': '202610'}],
             'strategy_ranking_snapshots': {'daytrade': {'scope': ['TX:202610', 'TMF:202610']}},
             'ignored': ['TMF:202610']}
    assert ns['postclose_futures_seed_rows'](saved)['契約鍵'].tolist() == ['TX:202610']

def test_sync_worker_is_defined_before_pending_unignore_saves_stock_data():
    import ast
    from test_core_calculations import APP_PATH

    tree = ast.parse(APP_PATH.read_text(encoding='utf-8'))
    restore_ignored = next(
        node for node in tree.body
        if isinstance(node, ast.If) and "'pending_unignore'" in ast.unparse(node.test)
    )
    definitions = {node.name: node.lineno for node in tree.body if isinstance(node, ast.FunctionDef)}
    for function in ('dispatch_postclose_sync', 'get_postclose_worker', 'run_postclose_job',
                     'sync_postclose_scopes', 'merge_postclose_scope'):
        assert definitions[function] < restore_ignored.lineno, function


def test_maintenance_fragment_does_not_block_controls_while_worker_waits():
    import ast
    from test_core_calculations import APP_PATH
    from streamlit.testing.v1 import AppTest
    source = APP_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source)
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == 'render_postclose_maintenance')
    dispatch_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                         and n.name == 'dispatch_postclose_sync')
    function_source = ast.get_source_segment(source, dispatch_node) + '\n@st.fragment(run_every=60)\n' + ast.get_source_segment(source, node)
    app_source = '''
import streamlit as st
import pandas as pd
import time
from datetime import date, time as dt_time
from types import SimpleNamespace
restore_stock_quick_search = lambda: None
check_model_stock_closes = lambda: None
check_intraday_auto_timer = lambda room: None
supplement_frozen_stock_rankings = lambda *a: None
postclose_maintenance_window = lambda now: (pd.Timestamp('2026-10-02 21:00'), date(2026, 10, 2), True, True)
st.session_state.setdefault('_postclose_maintenance', {'sync_restored': True, 'seed_loaded': True, 'future': SimpleNamespace(done=lambda: False)})
''' + function_source + '''
with st.expander('選股條件', expanded=True):
    st.toggle('測試控制', key='control')
render_postclose_maintenance()
'''
    app = AppTest.from_string(app_source).run()
    assert not app.exception
    assert '背景補齊缺項中' in app.caption[0].value
    app.toggle(key='control').set_value(True).run()
    assert not app.exception
    assert app.toggle(key='control').value
    assert '背景補齊缺項中' in app.caption[0].value

def test_background_job_builds_four_modes_from_complete_sources():
    ns = helpers('build_postclose_job', 'ranking_context_issues', 'postclose_scope')
    ns['fetch_post_close_stock_ranking_context'] = lambda *a, **kw: context()
    ns['build_strategy_ranking_entries'] = lambda rows, mode, **kw: [{'code': 'ok', 'score': 80}]
    stocks = pd.DataFrame([{'代號': '1815', '_strategy_close': 100, '_strategy_change_rate': 0,
                           '_ma5': 99, '_strategy_data_as_of': '2026/10/02'}])
    futures = pd.DataFrame([{'期貨代碼': 'TX', '契約鍵': 'TX:202610', '契約月份': '202610'}])
    ns['fetch_postclose_futures_rows'] = lambda target: (futures, {})
    result = ns['build_postclose_job']({'stock': stocks, 'futures': futures}, date(2026, 10, 2),
                                      False, False, {'updated': '2026/10/02', 'errors': []})
    assert result['errors'] == {}
    assert set(result['rankings']) == {'stock', 'futures'}
    for asset in result['rankings'].values():
        assert set(asset) == {'daytrade', 'swing'}
        assert all(snapshot['complete'] and snapshot['source_date'] == '20261002' for snapshot in asset.values())

def test_background_cloud_sync_merges_each_scope_and_requires_readback(tmp_path):
    import json
    import threading
    ns = helpers('sync_postclose_scopes')
    stock_path, futures_path = tmp_path / 'stock.json', tmp_path / 'futures.json'
    stock_path.write_text(json.dumps({'updated_at': 'stock-new'}), encoding='utf-8')
    futures_path.write_text(json.dumps({'updated_at': 'futures-new'}), encoding='utf-8')
    ns.update(STOCK_STRATEGY_CACHE_FILE=stock_path, FUTURES_STATE_CACHE_FILE=futures_path,
              GOOGLE_SCOPE_STOCK='stock_strategy', GOOGLE_SCOPE_FUTURES='futures_strategy',
              _RUNTIME_FILE_LOCK=threading.RLock(), get_data_cache_sync_lock=lambda: threading.RLock())
    ns['_fetch_remote_scope'] = lambda url, scope, **kw: ({'from_remote': scope}, '')
    ns['merge_postclose_scope'] = lambda remote, local, asset: {**remote, **local}
    writes = []
    def save(url, scope, payload, **kwargs):
        writes.append((scope, payload, kwargs))
        return scope == 'stock_strategy', ''
    ns['_save_remote_scope'] = save
    ns['_write_json_atomic'] = lambda path, data, **kw: path.write_text(json.dumps(data), encoding='utf-8')
    assert ns['sync_postclose_scopes']('configured-url', ['stock', 'futures']) == ['stock']
    assert [row[1]['updated_at'] for row in writes] == ['stock-new', 'futures-new']
    assert all(row[1]['from_remote'] == row[0] and row[2]['verify'] is True for row in writes)

def test_background_merge_preserves_remote_selections_and_newer_ranking():
    ns = helpers('merge_postclose_scope', '_newer_timestamped_state', '_state_updated_at',
                 '_prefer_newer_cache_payload', '_cache_payload_timestamp')
    remote = {'stock_data': [{'代號': '2330'}], 'quick_search_state': {'codes': ['2330']},
              'strategy_ranking_snapshots': {'daytrade': {'updated_at': '2026-10-02T22:00:00+08:00', 'score': 99}}}
    local = {'stock_data': [{'代號': '1815'}], 'quick_search_state': {'codes': ['1815']},
             'strategy_ranking_snapshots': {'daytrade': {'updated_at': '2026-10-02T21:30:00+08:00', 'score': 10},
                                            'swing': {'updated_at': '2026-10-02T21:30:00+08:00', 'score': 80}}}
    result = ns['merge_postclose_scope'](remote, local, 'stock')
    assert result['stock_data'] == remote['stock_data']
    assert result['quick_search_state'] == remote['quick_search_state']
    assert result['strategy_ranking_snapshots']['daytrade']['score'] == 99
    assert result['strategy_ranking_snapshots']['swing']['score'] == 80


def test_sync_does_not_clear_new_query_edit_during_write(tmp_path):
    import json
    import threading
    ns = helpers('sync_postclose_scopes')
    path = tmp_path / 'stock.json'
    original = {'quick_search_state':{'main':['2330'], 'updated_at':'2026-10-13'},
                'postclose_sync_pending':True}
    newer = {'quick_search_state':{'main':['1815'], 'updated_at':'2026-10-14'},
             'postclose_sync_pending':True}
    path.write_text(json.dumps(original))
    ns.update(STOCK_STRATEGY_CACHE_FILE=path, GOOGLE_SCOPE_STOCK='stock_strategy',
              _RUNTIME_FILE_LOCK=threading.RLock(), get_data_cache_sync_lock=lambda:threading.RLock(),
              _fetch_remote_scope=lambda *a,**kw:({},None),
              merge_postclose_scope=lambda remote,local,asset:dict(local),
              _write_json_atomic=lambda p,d,**kw:p.write_text(json.dumps(d)))
    def post(*a,**kw):
        newer['edit_during_write'] = newer.get('edit_during_write', 0) + 1
        path.write_text(json.dumps(newer))
        return True, None
    ns['_save_remote_scope'] = post
    assert ns['sync_postclose_scopes']('configured',['stock']) == []
    assert json.loads(path.read_text()) == newer


def test_dispatch_shares_worker_and_defers_without_blocking():
    import threading
    ns = helpers()
    state = {'pending_sync':{'stock':1}, 'sync_retry_at':0}
    slot = threading.BoundedSemaphore(1)
    submitted = []
    running = SimpleNamespace(done=lambda:False)
    worker = {'slot':slot, 'executor':SimpleNamespace(submit=lambda *args:submitted.append(args) or running)}
    ns.update(st=SimpleNamespace(session_state={'_postclose_maintenance':state}),
              get_postclose_worker=lambda:worker, get_app_secret=lambda _:'configured',
              run_postclose_job=lambda *a:None, sync_postclose_scopes=lambda *a:None)
    slot.acquire()
    ns['dispatch_postclose_sync']()
    assert not submitted and state['pending_sync'] == {'stock':1}
    slot.release()
    ns['dispatch_postclose_sync']()
    assert len(submitted) == 1 and state['sync_task'] is running
    ns['dispatch_postclose_sync']()
    assert len(submitted) == 1
    slot.release()


def test_sync_follows_up_settings_changed_during_first_write(tmp_path):
    import json
    import threading
    ns = helpers('sync_postclose_scopes')
    path = tmp_path / 'stock.json'
    original = {'display_settings': {'limit_rows': 5}, 'postclose_sync_pending': True}
    newer = {'display_settings': {'limit_rows': 6}, 'postclose_sync_pending': True}
    path.write_text(json.dumps(original))
    writes = []
    def post(url, scope, payload, **kwargs):
        writes.append(payload)
        if len(writes) == 1:
            path.write_text(json.dumps(newer))
        return True, None
    ns.update(STOCK_STRATEGY_CACHE_FILE=path, GOOGLE_SCOPE_STOCK='stock_strategy',
              _RUNTIME_FILE_LOCK=threading.RLock(), get_data_cache_sync_lock=lambda: threading.RLock(),
              _fetch_remote_scope=lambda *a, **kw: ({}, None),
              merge_postclose_scope=lambda remote, local, asset: dict(local),
              _save_remote_scope=post,
              _write_json_atomic=lambda p, d, **kw: p.write_text(json.dumps(d)))
    assert ns['sync_postclose_scopes']('configured', ['stock']) == ['stock']
    assert [row['display_settings']['limit_rows'] for row in writes] == [5, 6]
    assert json.loads(path.read_text()) == {'display_settings': {'limit_rows': 6}}


def test_official_closing_quotes_validate_dates_and_preserve_model_prices():
    ns = helpers('fetch_official_stock_closes',
                 '_official_number', '_parse_roc_trade_date')
    day = date(2026, 11, 11)
    twse = {'date': '20261111', 'tables': [{
        'fields': ['證券代號', '收盤價', '漲跌(+/-)', '漲跌價差'],
        'data': [['2468', '68.30', '<p>+</p>', '2.30'],
                 ['2227', '35', '<p>-</p>', '1.00'],
                 ['2330', '630', 'X', '0.00'],
                 ['5203', '--', '', '0']],
    }]}
    tpex = [{'Date': '1151111', 'SecuritiesCompanyCode': '1815', 'Close': '140.50', 'Change': '+12.50'},
            {'Date': '1151111', 'SecuritiesCompanyCode': '6925', 'Close': '104.50', 'Change': '0.00'},
            {'Date': '1151110', 'SecuritiesCompanyCode': '6538', 'Close': '309.50', 'Change': '-2.00'}]

    def response(data):
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)

    class Tpex:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, *args, **kwargs):
            return response(tpex)

    ns.update(requests=SimpleNamespace(get=lambda *args, **kwargs: response(twse), RequestException=OSError),
              _TWSE_DAILY_QUOTES_URL='twse', _TPEX_DAILY_QUOTES_URL='tpex', _tpex_verified_session=Tpex)
    quotes = ns['fetch_official_stock_closes'](day)
    assert quotes == {
        '2468': {'price': 68.3, 'change': 2.3},
        '2227': {'price': 35.0, 'change': -1.0},
        '2330': {'price': 630.0, 'change': None},
        '1815': {'price': 140.5, 'change': 12.5},
        '6925': {'price': 104.5, 'change': 0.0},
    }
    selected = ns['fetch_official_stock_closes'](day, ('2468', '1815', '6538'))
    assert {code: quote['price'] for code, quote in selected.items()} == {'2468': 68.3, '1815': 140.5}
    twse['date'] = '20261110'
    assert set(ns['fetch_official_stock_closes'](day)) == {'1815', '6925'}


def test_stock_table_reconciles_missing_closes_after_auction_and_keeps_strategy_rows_intact():
    ns = helpers('stock_close_display_day', 'latest_completed_stock_trading_date',
                 'saved_stock_closing_quotes', 'check_stock_table_closes', 'stock_close_display_rows', 'broker_stock_closes',
                 'fmt_price', '_signed_percent', '_to_number', '_format_compact_number')
    ns['is_market_closed_func'] = lambda day: day.weekday() >= 5
    state = {'stock_main_visible_codes': ['2468', '1815']}
    ns['st'] = SimpleNamespace(session_state=state)
    old = {'date': '2026-11-10', 'price': 128.0, 'change': 0.0}
    saved = {'1815': old}
    ns['get_stock_display_settings'] = lambda: {'stock_closing_quotes': {'values': saved}}
    calls = []
    feed = {'2468': {'price': 68.3, 'change': 2.3}, '5202': {'price': 21.1, 'change': None}}
    ns['fetch_targeted_stock_closes'] = lambda day, scope: feed
    ns['stock_stream_auction_closes'] = lambda api, day: {}

    def poll(key, fetch, interval):
        calls.append((key, interval))
        return fetch()

    def persist(group, values):
        assert group == 'stock_closing_quotes'
        saved.update(values)
        return True

    ns['get_public_maintenance_jobs'] = lambda: SimpleNamespace(poll=poll)
    ns['persist_shared_display_setting'] = persist
    day = date(2026, 11, 11)
    now = pd.Timestamp('2026-11-11 13:33', tz='Asia/Taipei')
    check = ns['check_stock_table_closes']
    assert not check(now - pd.Timedelta(seconds=1))
    assert calls == []
    assert check(now)
    assert '5202' not in saved and saved['1815'] == old
    assert set(ns['saved_stock_closing_quotes'](day)) == {'2468'}
    feed = {'1815': {'price': 140.5, 'change': 12.5}}
    assert check(now + pd.Timedelta(minutes=12))
    assert not check(now + pd.Timedelta(minutes=13))
    assert calls == [(('stock-table-closes', day, ('1815', '2468')), 180),
                     (('stock-table-closes', day, ('1815',)), 180)]
    assert ns['stock_close_display_day'](pd.Timestamp('2026-11-12 08:55', tz='Asia/Taipei')) == day
    assert ns['stock_close_display_day'](pd.Timestamp('2026-11-12 09:00', tz='Asia/Taipei')) is None

    rows = pd.DataFrame([{'代號': '2468', '收盤價': '66', '漲跌幅': '0%', '成交價價差': '0', '5日線價差': '1',
                          '_ma5': 65, '_strategy_close': 66, '_quote_time': '2026/11/10 13:30:00',
                          '進出場預判': '待進｜進 67', '戰略備註': '原戰略', '訊號狀態': '等待'},
                         {'代號': '5202', '收盤價': '21', '漲跌幅': '0%', '成交價價差': '0', '5日線價差': '1'}])
    original = rows.copy(deep=True)
    display = ns['stock_close_display_rows'](rows, ns['saved_stock_closing_quotes'](day))
    assert display.loc[0, ['收盤價', '成交價價差', '5日線價差']].tolist() == ['68.3', '2.3', '3.3']
    assert '+3.48%' in display.at[0, '漲跌幅']
    protected = ['_strategy_close', '_quote_time', '_ma5', '進出場預判', '戰略備註', '訊號狀態']
    pd.testing.assert_frame_equal(display[protected], original[protected])
    pd.testing.assert_series_equal(display.loc[1], original.loc[1])
    pd.testing.assert_frame_equal(rows, original)


def test_stock_close_sync_preserves_both_devices_and_newer_trade_date():
    ns = load_app_symbols('normalize_stock_display_settings', '_parse_roc_trade_date', '_to_number')
    normalize = ns['normalize_stock_display_settings']
    merge = ns['merge_stock_preferences']
    earlier = '2026-11-11T14:00:00+08:00'
    later = '2026-11-11T15:00:00+08:00'
    today = '2026-11-11'
    local = {'display_settings': {'updated_at': earlier, 'limit_rows': 6, 'stock_closing_quotes': {
        'updated_at': later, 'values': {
            '2468': {'date': '2026-11-10', 'price': 66, 'change': 0},
            '1815': {'date': today, 'price': 140, 'change': 12, 'source': 'shioaji'},
        },
    }}}
    remote = {'display_settings': {'updated_at': later, 'limit_rows': 8, 'stock_closing_quotes': {
        'updated_at': earlier, 'values': {
            '2468': {'date': today, 'price': 68.3, 'change': 2.3},
            '1815': {'date': today, 'price': 140.5, 'change': 12.5},
            '5202': {'date': today, 'price': 21.1, 'change': None},
        },
    }}}
    merged = normalize(merge(remote, local)['display_settings'])
    assert merged['limit_rows'] == 8
    assert merged['stock_closing_quotes']['values'] == {
        '2468': {'date': today, 'price': 68.3, 'change': 2.3},
        '1815': {'date': today, 'price': 140.5, 'change': 12.5},
        '5202': {'date': today, 'price': 21.1, 'change': None},
    }


def test_auto_status_prioritizes_current_window_over_stale_worker_status():
    ns = helpers('intraday_auto_status_text', 'intraday_auto_interval', 'intraday_auto_settings',
                 'intraday_auto_window_open')
    ns['is_market_closed_func'] = lambda day: False
    real_datetime = ns['datetime']
    after_close = real_datetime(2026, 11, 11, 13, 45, 3)
    ns['datetime'] = SimpleNamespace(now=lambda tz: tz.localize(after_close))
    ns['load_config'] = lambda: {'stock_auto_start': '08:55', 'stock_auto_end': '13:45'}
    state = {'sj_logged_in': True, 'sj_api': object(), 'stock_auto_status': '伺服器背景更新啟動中'}
    ns['st'] = SimpleNamespace(session_state=state)
    status = ns['intraday_auto_status_text']
    assert status('stock', True).startswith('自動更新：開啟｜目前不在更新時段')
    state['sj_logged_in'] = False
    assert status('stock', True).startswith('自動更新：開啟｜等待 Shioaji')
    assert status('stock', False) == '自動更新：關閉'


def test_shioaji_auctions_display_before_official_without_recording_trial_trades():
    from collections import deque
    from datetime import datetime
    import threading

    ns = load_app_symbols('_stream_payload', '_stream_datetime', '_stream_number',
                          'render_stock_auction_prices', 'stock_close_display_rows', 'fmt_price',
                          '_signed_percent', '_to_number', '_format_compact_number', '_safe_number')
    state = {'lock': threading.RLock(), 'quotes': {}, 'aliases': {}, 'model_tick_buffers': {'2330': deque()}}
    api = object()
    shown = []
    now = pd.Timestamp('2026-11-12 08:55:00', tz='Asia/Taipei')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.to_pydatetime()
    official = {'2330': {'price': 100., 'change': 0.}}
    ns.update(datetime=Clock, _stream_state=lambda _: state, is_market_closed_func=lambda _: False,
              stock_close_display_day=lambda moment: moment.date() if moment.minute >= 33 or moment.hour < 9 else None,
              saved_stock_closing_quotes=lambda _: official, check_stock_table_closes=lambda *a, **k: False,
              st=SimpleNamespace(session_state={'sj_api': api, 'stock_auto_timer_seconds': 5}, caption=shown.append))
    rows = pd.DataFrame([{'代號': '2330', '收盤價': '100', '漲跌幅': '0%', '_strategy_close': 100}])

    def push(price, when, **kwargs):
        ns['_stream_payload'](api, SimpleNamespace(code='2330', close=price, price_chg=price-100,
                                                  datetime=datetime.fromisoformat(when), volume=3, total_volume=320, **kwargs), 'STK')

    push(101, '2026-11-12T08:54:59', simtrade=True)
    assert not state['quotes'] and not state['model_tick_buffers']['2330']
    render = ns['render_stock_auction_prices']
    assert render(rows, 'stock').iloc[0]['收盤價'] == '101'
    assert render(rows, 'stock_independent').iloc[0]['收盤價'] == '100'  # Its timer is paused.
    assert rows.iloc[0]['收盤價'] == '100'

    now = pd.Timestamp('2026-11-12 13:30:07', tz='Asia/Taipei')
    push(103, '2026-11-12T13:29:58', simtrade=True)
    push(102, '2026-11-12T13:30:00.100')
    push(110, '2026-11-12T13:30:05', intraday_odd=True)
    assert render(rows, 'stock').iloc[0]['收盤價'] == '102'
    assert '待官方核對' in shown[-1]
    assert len(state['model_tick_buffers']['2330']) == 1
    assert state['model_tick_buffers']['2330'][0]['股票成交量'] == (3, 320)

    now = pd.Timestamp('2026-11-12 13:45:00', tz='Asia/Taipei')
    official = {'2330': {'price': 102.5, 'change': 2.5}}
    result = render(rows, 'stock')
    assert result.iloc[0]['收盤價'] == '102.5'
    assert result.iloc[0]['_strategy_close'] == 100
    assert '已依官方更正：2330' in shown[-1]


def test_snapshot_persists_today_broker_until_official_close_replaces_it():
    ns = helpers('stock_close_display_day', 'latest_completed_stock_trading_date',
                 'saved_stock_closing_quotes', 'check_stock_table_closes', 'stock_stream_auction_closes', 'broker_stock_closes')
    day = date(2026, 11, 12)
    now = pd.Timestamp('2026-11-12 13:33', tz='Asia/Taipei')
    saved = {'4526': {'date': '2026-11-11', 'price': 55.0, 'change': 1.0}}
    official = {}
    ns.update(st=SimpleNamespace(session_state={'stock_main_visible_codes': ['4526'], 'sj_api': object()}),
              is_market_closed_func=lambda day: False,
              get_stock_display_settings=lambda: {'stock_closing_quotes': {'values': saved}},
              get_public_maintenance_jobs=lambda: SimpleNamespace(poll=lambda key, fetch, **kw: fetch()),
              fetch_targeted_stock_closes=lambda *_: official,
              stock_stream_auction_closes=lambda api, day: {'4526': {'price': 58.2, 'change': 3.2}},
              persist_shared_display_setting=lambda group, values: saved.update(values) or True)
    check = ns['check_stock_table_closes']
    assert check(now)
    assert saved['4526'] == {'date': day.isoformat(), 'price': 58.2, 'change': 3.2, 'source': 'shioaji'}
    assert not check(now)
    official['4526'] = {'price': 58.4, 'change': 3.4}
    assert check(now + pd.Timedelta(minutes=5))
    assert saved['4526'] == {'date': day.isoformat(), 'price': 58.4, 'change': 3.4}
    assert not check(now + pd.Timedelta(minutes=6))


def test_model_settlement_uses_today_while_daily_strategy_still_uses_yesterday():
    from datetime import datetime
    import inspect
    ns = helpers('check_model_stock_closes', 'latest_completed_stock_trading_date', 'broker_stock_closes')
    now = pd.Timestamp('2026-11-12 13:31', tz='Asia/Taipei').to_pydatetime()
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    calls = []
    def settle(day, prices, broker_closes=None):
        calls.append((day, prices, broker_closes))
    tracker = SimpleNamespace(settle_stock_closes=settle,
                              active_plans=lambda *args: [{'市場': '股票', '策略': '當沖', '模擬進場價': 57.1, '商品鍵': '4526'}])
    broker = {'4526': {'price': 58.2}}
    ns.update(datetime=Clock, st=SimpleNamespace(session_state={'sj_api': object()}), inspect=inspect,
              model_market_open=lambda row, now: False, is_market_closed_func=lambda day: False,
              stock_stream_auction_closes=lambda api, day: broker,
              get_public_maintenance_jobs=lambda: SimpleNamespace(poll=lambda key, fetch, **kw: fetch()))
    assert ns['latest_completed_stock_trading_date'](now).isoformat() == '2026-11-11'
    ns['check_model_stock_closes'](tracker)
    assert calls == [('2026-11-12', {}, broker)]


def test_sunday_rebuild_targets_friday_and_daily_history_falls_back_when_nonempty_but_stale():
    ns = helpers('_post_close_target_date', 'postclose_maintenance_window', 'fetch_stock_data_raw', 'taiwan_yahoo_candidates')
    ns['is_market_closed_func'] = lambda day: day.weekday() >= 5
    _, target, sources_open, ranking_open = ns['postclose_maintenance_window']('2026-11-15T10:00:00+08:00')
    assert (target, sources_open, ranking_open) == (date(2026, 11, 13), True, True)
    assert ns['_post_close_target_date']('2026-11-16T08:29:00+08:00')[1] == target
    stale = SimpleNamespace(date=pd.Timestamp('2026-11-12'), open=10, high=11, low=9, close=10, capacity=50)
    history = pd.DataFrame({'Open':[10], 'High':[11], 'Low':[9], 'Close':[10], 'Volume':[50]},
                           index=pd.to_datetime(['2026-11-13']))
    calls = []
    def ticker(symbol):
        calls.append(symbol)
        return SimpleNamespace(history=lambda **kwargs: history if symbol.endswith('.TWO') else history.iloc[:0])
    ns.update(twstock=SimpleNamespace(codes={}, Stock=lambda code: SimpleNamespace(fetch_from=lambda *a: [vars(stale)])),
              si=None, yf=SimpleNamespace(Ticker=ticker))
    def expect_history(frame, asof):
        assert frame.index[-1].date() == asof.date() == target
        return pd.DataFrame(), target  # End the fixture after provider selection.
    ns['completed_stock_strategy_history'] = expect_history
    ns['fetch_stock_data_raw']('3441', include_live_quote=False, strategy_target_date='20261113')
    assert calls == ['3441.TW','3441.TWO']


def test_disabled_timer_does_not_rerun_from_a_stale_inactive_table():
    ns = helpers('check_intraday_auto_timer')
    calls = []
    ns.update(st=SimpleNamespace(session_state={'stock_auto_timer_seconds':5}, rerun=lambda: calls.append('rerun')),
              intraday_auto_settings=lambda room: (False, 5, None, None),
              intraday_auto_interval=lambda *args: None)
    ns['check_intraday_auto_timer']('stock')
    assert calls == []
    ns['intraday_auto_settings'] = lambda room: (True, 5, None, None)
    ns['check_intraday_auto_timer']('stock')
    assert calls == ['rerun']



def test_yahoo_candidates_use_the_registered_taiwan_market():
    ns = helpers('taiwan_yahoo_candidates')
    ns['twstock'] = SimpleNamespace(codes={code: SimpleNamespace(market=market) for code, market in
                                           [('6234', '上櫃'), ('2221', '上櫃'), ('2330', '上市')]})
    candidates = ns['taiwan_yahoo_candidates']
    assert candidates('6234') == ('6234.TWO',)
    assert candidates('2221') == ('2221.TWO',)
    assert candidates('2330') == ('2330.TW',)
    assert candidates('0000') == ('0000.TW', '0000.TWO')



def test_date_pinned_tpex_close_recovers_6234_after_the_latest_feed_has_moved_on():
    ns = helpers('fetch_official_stock_closes', '_official_number', '_parse_roc_trade_date')
    day = date(2026, 11, 17)
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs.get('params', {})))
        payload = {'date': '20261117', 'tables': [{'fields': ['代號', '名稱', '收盤', '漲跌'],
                   'data': [['6234', '高僑', '52.00', '-3.20']]}]} if 'dailyQuotes' in url else {'date': '20261117'}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
    class Market:
        def __enter__(self):
            return SimpleNamespace(get=get)
        def __exit__(self, *_):
            return False
    ns.update(requests=SimpleNamespace(get=get, RequestException=OSError),
              _TWSE_DAILY_QUOTES_URL='twse', _tpex_verified_session=Market)
    assert ns['fetch_official_stock_closes'](day, ['6234']) == {'6234': {'price': 52.0, 'change': -3.2}}
    assert calls[1][1]['date'] == '2026/11/17'


def test_broker_snapshot_accepts_same_day_auction_only_using_source_time():
    ns = helpers('fetch_broker_stock_display_quotes', 'snapshot_change_rate', 'price_change_amount', '_safe_number')
    now = pd.Timestamp('2026-11-17 14:48:00', tz='Asia/Taipei')
    calls = []
    def snapshots(contracts, timeout):
        calls.append(timeout)
        return [SimpleNamespace(code=code, close=52., change_price=-3.2, ts=pd.Timestamp(when).value)
                for code, when in [('6234', '2026-11-17 13:30:00+08:00'),
                                   ('2221', '2026-11-16 13:30:00+08:00'),
                                   ('2330', '2026-11-17 14:30:00+08:00')]]
    ns.update(_stream_state=lambda api: {}, get_shioaji_stock_contract=lambda api, code: code)
    result = ns['fetch_broker_stock_display_quotes'](
        SimpleNamespace(snapshots=snapshots), {'6234','2221','2330'}, now, closing_day=now.date())
    assert calls == [5000]
    assert set(result) == {'6234'} and result['6234']['price'] == 52
    assert result['6234']['time'] == '2026-11-17T13:30:00+08:00'



def test_tpex_individual_close_validates_security_and_exact_day():
    ns = helpers('fetch_tpex_stock_close', '_official_number', '_parse_roc_trade_date')
    day = date(2026, 11, 17)
    payload = {'code': '6234', 'tables': [{'fields': ['日 期', '收盤', '漲跌'],
               'data': [['115/11/16', '55.20', '-3.20'], ['115/11/17', '52.00', '-3.20']]}]}
    class Market:
        def __enter__(self):
            def get(url, params, timeout):
                assert url.endswith('/tradingStock')
                assert params == {'date': '2026/11/01', 'code': '6234', 'response': 'json'}
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
            return SimpleNamespace(get=get)
        def __exit__(self, *_):
            return False
    ns.update(requests=SimpleNamespace(RequestException=OSError), _tpex_verified_session=Market)
    take = ns['fetch_tpex_stock_close']
    assert take(day, '6234') == {'price': 52, 'change': -3.2}
    assert take(day.replace(day=18), '6234') is None
    payload['code'] = '2221'
    assert take(day, '6234') is None


def test_targeted_close_keeps_verified_otc_when_full_market_is_unavailable():
    ns = helpers('fetch_targeted_stock_closes')
    day = date(2026, 11, 17)
    calls = []
    ns.update(twstock=SimpleNamespace(codes={'6234': SimpleNamespace(market='上櫃')}),
              fetch_tpex_stock_close=lambda d, code: {'price': 52.0, 'change': -3.2},
              fetch_official_stock_closes=lambda d, codes: calls.append((d, codes)) or {})
    assert ns['fetch_targeted_stock_closes'](day, ['6234', '2330']) == {'6234': {'price': 52.0, 'change': -3.2}}
    assert calls == [(day, {'2330'})]
