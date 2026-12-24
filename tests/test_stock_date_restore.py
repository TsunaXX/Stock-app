"""Regression tests for stock trading-date precedence and stale-data restore guards."""
from datetime import date
import threading
from types import SimpleNamespace

import pandas as pd
import pytest

from stock_cache_guard import (
    find_outdated_stock_rows,
    parse_trade_ymd,
    sanitize_restored_stock_rows,
    stock_payload_strategy_date,
)
from test_core_calculations import load_app_symbols


def _cache_ns():
    return load_app_symbols(
        '_prefer_newer_cache_payload',
        '_cache_payload_timestamp',
        '_merge_data_cache_payload',
        '_merge_unique_records',
        '_merge_unique_values',
        '_newer_fibo_tag_payload',
        '_extract_fibo_tags',
        '_valid_fibo_tags',
        '_fibo_tag_timestamp',
        'merge_strategy_signal_state',
        '_newer_company_event_snapshot',
        'empty_company_event_snapshot',
        'normalize_company_event_snapshot',
        '_merge_futures_strategy_state',
        'compact_futures_strategy_state',
        '_safe_number',
        'merge_futures_official_snapshot',
        '_parse_futures_state_time',
        '_prefer_futures_state_section',
        'merge_postclose_scope',
        'load_data_cache',
        'save_data_cache',
        'normalize_stock_display_settings',
        'get_stock_display_settings',
        'normalize_stock_quick_search_state',
        'get_stock_quick_search_state',
        '_json_safe',
        '_parse_roc_trade_date',
        'DEFAULT_FIBO_TAGS',
    )


def _stock_payload(codes, as_of, updated_at, *, source_kind='official', source_date=None, source_updated_at=None, risk=None):
    payload = {
        'stock_data': [{'代號': code, '_strategy_data_as_of': as_of, '收盤價': 100.0} for code in codes],
        'stock_data_updated_at': updated_at,
        'all_candidates': [[code, f'name-{code}', 'upload', idx] for idx, code in enumerate(codes)],
        'stock_source_kind': source_kind,
        'stock_source_date': source_date or as_of.replace('/', '-'),
        'stock_source_updated_at': source_updated_at or updated_at,
    }
    if risk is not None:
        payload['market_risk_data'] = risk
    return payload


def test_parse_trade_ymd_handles_mixed_formats():
    assert parse_trade_ymd('2026-12-22') == date(2026, 12, 22)
    assert parse_trade_ymd('2026/12/21 14:34:23') == date(2026, 12, 21)
    assert parse_trade_ymd('20261218') == date(2026, 12, 18)
    assert parse_trade_ymd('2026-12-22T09:00:00+08:00') == date(2026, 12, 22)
    assert parse_trade_ymd('') is None
    assert parse_trade_ymd('invalid') is None


def test_newer_trading_date_beats_older_date_with_newer_wall_clock():
    ns = _cache_ns()
    older = _stock_payload(['6697'], '2026/12/18', '2026-12-23T08:45:35+08:00')
    newer = _stock_payload(['2464'], '2026/12/22', '2026-12-22T18:00:00+08:00')

    # _prefer_newer_cache_payload
    picked, src = ns['_prefer_newer_cache_payload'](newer, older)
    assert picked is newer and src == 'google_sheet'
    picked2, src2 = ns['_prefer_newer_cache_payload'](older, newer)
    assert picked2 is newer and src2 == 'local_newer'

    # _merge_data_cache_payload (both replace_stock_data=True and False must NOT mix dates)
    for replace_flag in (True, False):
        merged = ns['_merge_data_cache_payload'](newer, older, replace_stock_data=replace_flag)
        assert [row['代號'] for row in merged['stock_data']] == ['2464']
        merged_rev = ns['_merge_data_cache_payload'](older, newer, replace_stock_data=replace_flag)
        assert [row['代號'] for row in merged_rev['stock_data']] == ['2464']

    # merge_postclose_scope
    assert [row['代號'] for row in ns['merge_postclose_scope'](newer, older, 'stock')['stock_data']] == ['2464']
    assert [row['代號'] for row in ns['merge_postclose_scope'](older, newer, 'stock')['stock_data']] == ['2464']

    # load_data_cache
    state = {}
    disk = {'stock.json': older}
    ns.update(
        st=SimpleNamespace(session_state=state),
        STOCK_STRATEGY_CACHE_FILE='stock.json',
        DATA_CACHE_FILE='legacy.json',
        GOOGLE_SCOPE_STOCK='stock_strategy',
        _RUNTIME_FILE_LOCK=threading.RLock(),
        _read_json_cache_file=lambda p: disk.get(p, {}),
        _write_json_atomic=lambda p, d, **kw: disk.update({p: d}),
        get_app_secret=lambda _: 'configured',
        _fetch_remote_scope_cached=lambda *a, **kw: (newer, ''),
        _is_valid_data_cache_payload=lambda _: False,
        load_search_cache=lambda: [],
    )
    df, *_ = ns['load_data_cache']()
    assert df['代號'].tolist() == ['2464']
    assert state['_data_cache_source'] == 'google_sheet'


def test_save_data_cache_refuses_older_trading_date_overwrite(tmp_path):
    import json
    ns = _cache_ns()
    path = tmp_path / 'stock.json'
    newer = _stock_payload(
        ['2464'], '2026/12/22', '2026-12-22T18:00:00+08:00',
        risk={'updated': '2026/12/22 15:00:00', 'disposition': ['9999']},
    )
    newer['strategy_ranking_snapshots'] = {
        'swing': {'target_date': '2026-12-22', 'updated_at': '2026-12-22T18:00:00+08:00', 'entries': []},
    }
    path.write_text(json.dumps(newer, ensure_ascii=False))
    state = {
        '_stock_data_updated_at': '2026-12-23T08:45:35+08:00',
        '_stock_source_kind': 'official',
        '_stock_source_date': '2026-12-18',
        '_stock_source_updated_at': '2026-12-23T08:45:35+08:00',
        'stock_strategy_ranking_snapshots': {
            'swing': {'target_date': '2026-12-18', 'updated_at': '2026-12-23T08:45:00+08:00', 'entries': []},
        },
        'risk_filter_market_data': {'updated': '2026/12/21 14:34:23', 'disposition': []},
    }
    ns.update(
        st=SimpleNamespace(session_state=state),
        STOCK_STRATEGY_CACHE_FILE=path,
        _RUNTIME_FILE_LOCK=threading.RLock(),
        get_app_secret=lambda _: '',
        _read_json_cache_file=lambda p: json.loads(p.read_text()) if p.exists() else {},
        _write_json_atomic=lambda p, d, **kw: p.write_text(json.dumps(d, ensure_ascii=False)),
    )
    older_df = pd.DataFrame([{'代號': '6697', '_strategy_data_as_of': '2026/12/18', '收盤價': 50.0}])
    assert ns['save_data_cache'](older_df, set(), [['6697', '東捷', 'upload', 0]], sync_cloud=False)
    saved = json.loads(path.read_text())
    assert [row['代號'] for row in saved['stock_data']] == ['2464']
    assert saved['strategy_ranking_snapshots']['swing']['target_date'] == '2026-12-22'
    assert saved['market_risk_data']['updated'] == '2026/12/22 15:00:00'


def test_explicit_clear_still_overrides_newer_trading_date():
    ns = _cache_ns()
    newer = _stock_payload(['2464'], '2026/12/22', '2026-12-22T18:00:00+08:00')
    cleared = {
        'stock_data': [],
        'stock_source_kind': 'none',
        'stock_data_updated_at': '2026-12-23T09:00:00+08:00',
    }
    merged = ns['_merge_data_cache_payload'](newer, cleared, clear_stock_data=True)
    assert merged['stock_data'] == []
    assert merged['stock_source_kind'] == 'none'


def test_newer_timestamped_state_prefers_newer_target_date():
    ns = _cache_ns()
    old_swing = {'target_date': '2026-12-18', 'updated_at': '2026-12-23T08:45:00+08:00', 'entries': [{'code': '6697'}]}
    new_swing = {'target_date': '2026-12-22', 'updated_at': '2026-12-22T21:10:00+08:00', 'entries': [{'code': '2464'}]}
    assert ns['_newer_timestamped_state'](old_swing, new_swing)['target_date'] == '2026-12-22'
    assert ns['_newer_timestamped_state'](new_swing, old_swing)['target_date'] == '2026-12-22'


def test_merge_stock_preferences_prefers_newer_official_source_date():
    ns = _cache_ns()
    old_src = _stock_payload(['6697'], '2026/12/18', '2026-12-23T08:45:00+08:00', source_date='2026-12-18')
    new_src = _stock_payload(['2464'], '2026/12/22', '2026-12-22T18:00:00+08:00', source_date='2026-12-22')
    merged = ns['merge_stock_preferences'](old_src, new_src)
    assert merged['stock_source_date'] == '2026-12-22'
    assert merged['all_candidates'][0][0] == '2464'
    merged_rev = ns['merge_stock_preferences'](new_src, old_src)
    assert merged_rev['stock_source_date'] == '2026-12-22'


def test_merge_data_cache_payload_preserves_market_risk_data():
    ns = _cache_ns()
    remote = _stock_payload(
        ['2464'], '2026/12/22', '2026-12-22T18:00:00+08:00',
        risk={'updated': '2026/12/21 14:34:23', 'disposition': ['1111']},
    )
    local = _stock_payload(
        ['2464'], '2026/12/22', '2026-12-22T18:05:00+08:00',
        risk={'updated': '2026/12/22 15:00:00', 'disposition': ['2222']},
    )
    merged = ns['_merge_data_cache_payload'](remote, local, replace_stock_data=True)
    assert merged['market_risk_data']['updated'] == '2026/12/22 15:00:00'
    assert merged['market_risk_data']['disposition'] == ['2222']


def test_build_postclose_job_refreshes_stale_date_market_risk():
    ns = load_app_symbols('build_postclose_job', 'ranking_context_issues', 'postclose_scope', '_ranking_market_date', '_ranking_number')
    calls = []
    ns['fetch_market_risk_lists'] = lambda: (calls.append(True) or ({}, [], [], {}, []))
    ns['merge_market_risk_refresh'] = lambda prev, att, disp, tom, errs, market_by_code=None: {
        'updated': '2026/12/22 21:00:00', 'errors': errs,
    }
    ns['fetch_post_close_stock_ranking_context'] = lambda *a, **kw: {
        'errors': [], 'market_lists': {}, 'target_date': '2026-12-22',
    }
    ns['build_strategy_ranking_entries'] = lambda rows, mode, **kw: [{'code': '2464', 'score': 80, 'reason': 'ok'}]
    stocks = pd.DataFrame([
        {'代號': '2464', '_strategy_close': 179, '_strategy_change_rate': -1.0,
         '_ma5': 185, '_strategy_data_as_of': '2026/12/22'},
    ])
    stale_res = ns['build_postclose_job']({'stock': stocks}, date(2026, 12, 22), False, False, {'updated': '2026/12/21 14:34:23', 'errors': []})
    assert len(calls) == 1
    assert stale_res['risk']['updated'] == '2026/12/22 21:00:00'

    calls.clear()
    fresh_res = ns['build_postclose_job']({'stock': stocks}, date(2026, 12, 22), False, False, {'updated': '2026/12/22 15:00:00', 'errors': []})
    assert len(calls) == 0
    assert 'risk' not in fresh_res


def test_sanitize_restored_stock_rows_clears_previous_day_intraday_only():
    df = pd.DataFrame([
        {
            '代號': '2464', '收盤價': 179.0, '漲跌幅': -5.0,
            '_strategy_close': 189.0, '_strategy_change_rate': 1.5,
            '_daytrade_data_time': '2026/12/22 13:20:00',
            '_daytrade_vwap': 183.0, '_daytrade_guard_ready': True,
            '_daytrade_guard_session': '2026-12-22',
            '_quote_time': '2026/12/22 13:20:00', '_quote_bid': 178.5, '_quote_ask': 179.0,
        },
        {
            '代號': '2330', '收盤價': 1050.0, '漲跌幅': 2.0,
            '_strategy_close': 1030.0, '_strategy_change_rate': 0.5,
            '_daytrade_data_time': '2026/12/23 09:46:34',
            '_daytrade_vwap': 1045.0, '_daytrade_guard_ready': True,
            '_daytrade_guard_session': '2026-12-23',
            '_quote_time': '2026/12/23 09:46:34', '_quote_bid': 1049.0, '_quote_ask': 1050.0,
        },
    ])
    cleaned = sanitize_restored_stock_rows(df, today_tw=date(2026, 12, 23))
    r_old = cleaned.iloc[0]
    assert r_old['_daytrade_data_time'] is None
    assert r_old['_daytrade_vwap'] is None
    assert r_old['_daytrade_guard_ready'] is False
    assert r_old['_quote_time'] is None and r_old['_quote_bid'] is None and r_old['_quote_ask'] is None
    assert r_old['收盤價'] == 189.0 and r_old['漲跌幅'] == 1.5

    r_today = cleaned.iloc[1]
    assert r_today['_daytrade_data_time'] == '2026/12/23 09:46:34'
    assert r_today['_daytrade_vwap'] == 1045.0
    assert r_today['_daytrade_guard_ready'] is True
    assert r_today['收盤價'] == 1050.0


def test_render_strategy_ranking_warns_on_stale_swing_date():
    ns = load_app_symbols('render_strategy_ranking', 'strategy_ranking_weights', 'parse_strategy_data_time')
    captions = []
    infos = []
    state = {
        'stock_strategy_ranking_snapshots': {
            'swing': {
                'target_date': '2026-12-18',
                'updated_at': '2026-12-19T13:06:52+08:00',
                'entries': [],
            }
        }
    }
    ns.update(
        st=SimpleNamespace(
            session_state=state,
            caption=lambda msg: captions.append(msg),
            info=lambda msg: infos.append(msg),
        ),
        datetime=SimpleNamespace(now=lambda tz=None: pd.Timestamp('2026-12-23 09:00:00', tz=tz)),
        _post_close_target_date=lambda *a, **kw: (None, date(2026, 12, 22)),
    )
    rows = pd.DataFrame([{'代號': '2464', '名稱': '盟立'}])
    ns['render_strategy_ranking'](rows, '隔日／波段', '股票', allow_refresh=False)
    assert any('目標盤後資料日 2026/12/22' in c and '2026/12/18' in c for c in captions), captions


def test_find_outdated_stock_rows_and_payload_date():
    df = pd.DataFrame([
        {'代號': '6697', '_strategy_data_as_of': '2026/12/18'},
        {'代號': '2464', '_strategy_data_as_of': '2026/12/22'},
        {'代號': '2330', '_strategy_data_as_of': ''},
    ])
    indices, dates = find_outdated_stock_rows(df, date(2026, 12, 22))
    assert indices == [0] and dates == ['2026/12/18']
    assert stock_payload_strategy_date({'stock_data': df.to_dict('records')}) == date(2026, 12, 22)


def test_remote_scope_cache_caches_success_and_never_caches_errors():
    from stock_cache_guard import RemoteScopeCache

    now = [100.0]
    cache = RemoteScopeCache(ttl=60.0, max_entries=24, clock=lambda: now[0])
    calls = []

    def fail_then_succeed():
        calls.append('call')
        if len(calls) == 1:
            return None, 'ReadTimeout'
        return {'stock_data': [{'代號': '2330'}]}, None

    assert cache.fetch('https://example.test', 'stock_strategy', fail_then_succeed) == (None, 'ReadTimeout')
    assert len(calls) == 1

    # Error must NOT be cached: next call retries immediately.
    data1, err1 = cache.fetch('https://example.test', 'stock_strategy', fail_then_succeed)
    assert err1 is None and data1 == {'stock_data': [{'代號': '2330'}]}
    assert len(calls) == 2

    # Mutating returned dict must not mutate cached copy.
    data1['stock_data'].append({'代號': '2317'})
    data2, err2 = cache.fetch('https://example.test', 'stock_strategy', fail_then_succeed)
    assert err2 is None and data2 == {'stock_data': [{'代號': '2330'}]}
    assert len(calls) == 2

    # clear() forces a fresh read.
    cache.clear()
    data3, err3 = cache.fetch('https://example.test', 'stock_strategy', fail_then_succeed)
    assert err3 is None and data3 == {'stock_data': [{'代號': '2330'}]}
    assert len(calls) == 3

    # After TTL expires, cache reloads.
    now[0] += 61.0
    data4, err4 = cache.fetch('https://example.test', 'stock_strategy', fail_then_succeed)
    assert err4 is None and data4 == {'stock_data': [{'代號': '2330'}]}
    assert len(calls) == 4


def test_save_remote_scope_retries_busy_for_stock_and_futures():
    import logging
    from unittest.mock import patch
    import requests

    ns = load_app_symbols('_fetch_remote_scope', '_save_remote_scope', '_remote_scope_payload_matches')
    cleared = []
    sleeps = []
    ns.update(
        requests=requests,
        logger=logging.getLogger('retry-test'),
        _json_safe=lambda value: dict(value),
        GOOGLE_SCOPE_FIBO='fibo_strategy',
        _fetch_remote_scope_cached=SimpleNamespace(clear=lambda: cleared.append(True)),
        time=SimpleNamespace(
            sleep=lambda s: sleeps.append(s),
            monotonic=lambda: 0.0,
            time_ns=lambda: 12345,
        ),
    )
    busy = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'success': False, 'error_code': 'busy'})
    ok_post = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'success': True})
    payload = {'stock_data': [{'代號': '2330'}]}
    ok_get = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'success': True, 'data': dict(payload)})

    for scope in ('stock_strategy', 'futures_strategy'):
        sleeps.clear()
        with patch('requests.post', side_effect=[busy, busy, ok_post]) as post, \
             patch('requests.get', return_value=ok_get):
            saved_ok, _ = ns['_save_remote_scope']('https://example.test', scope, payload, timeout=25)
        assert saved_ok is True
        assert post.call_count == 3
        assert sleeps == [0.75, 1.5]

    # _fetch_remote_scope gets 3 attempts on busy for stock_strategy within a generous timeout budget.
    clock = [0.0]
    ns['time'] = SimpleNamespace(
        sleep=lambda s: None,
        monotonic=lambda: (clock.__setitem__(0, clock[0] + 0.1) or clock[0]),
        time_ns=lambda: int(clock[0] * 1e9),
    )
    with patch('requests.get', side_effect=[busy, busy, ok_get]) as get:
        data, err = ns['_fetch_remote_scope']('https://example.test', 'stock_strategy', timeout=18)
    assert err is None and data == payload
    assert get.call_count == 3


def test_compact_stock_candidates_and_cloud_payload_strip_scope_timestamp(tmp_path):
    import json
    from stock_cache_guard import compact_stock_candidates

    uploads = [[f'{i:04d}', f'n{i}', 'upload', i] for i in range(2236)]
    searches = [['2464', '盟立', 'search', 0]]
    compacted = compact_stock_candidates(uploads + searches, max_upload=300)
    assert len(compacted) == 301
    assert compacted[:300] == uploads[:300]
    assert compacted[-1] == searches[0]

    small = uploads[:120] + searches
    assert compact_stock_candidates(small, max_upload=300) == small

    # Verify save_data_cache and merge_postclose_scope strip _scope_updated_at and compact all_candidates.
    ns = _cache_ns()
    path = tmp_path / 'stock.json'
    remote = {
        'stock_data': [{'代號': '2330', '_strategy_data_as_of': '2026/12/23'}],
        'stock_data_updated_at': '2026-12-23T18:00:00+08:00',
        'all_candidates': uploads + searches,
        'stock_source_kind': 'official',
        'stock_source_date': '2026-12-23',
        'stock_source_updated_at': '2026-12-23T18:00:00+08:00',
        '_scope_updated_at': '2026-12-23T18:00:00+08:00',
    }
    local = dict(remote)
    merged_bg = ns['merge_postclose_scope'](remote, local, 'stock')
    assert '_scope_updated_at' not in merged_bg
    assert len(merged_bg['all_candidates']) == 301
    assert merged_bg['all_candidates'][-1] == searches[0]

    posted = []
    state = {
        '_stock_data_updated_at': '2026-12-23T18:05:00+08:00',
        '_stock_source_kind': 'official',
        '_stock_source_date': '2026-12-23',
        '_stock_source_updated_at': '2026-12-23T18:05:00+08:00',
    }
    ns.update(
        st=SimpleNamespace(session_state=state),
        STOCK_STRATEGY_CACHE_FILE=path,
        GOOGLE_SCOPE_STOCK='stock_strategy',
        _RUNTIME_FILE_LOCK=threading.RLock(),
        get_data_cache_sync_lock=lambda: threading.RLock(),
        get_app_secret=lambda _: 'https://example.test',
        _read_json_cache_file=lambda p: json.loads(p.read_text()) if p.exists() else {},
        _write_json_atomic=lambda p, d, **kw: p.write_text(json.dumps(d, ensure_ascii=False)),
        _fetch_remote_scope=lambda *a, **kw: (dict(remote), None),
        _save_remote_scope=lambda url, scope, payload, **kw: (posted.append((payload, kw)) or (True, payload)),
        dispatch_postclose_sync=lambda: None,
    )
    df = pd.DataFrame([{'代號': '2330', '_strategy_data_as_of': '2026/12/23', '收盤價': 1050.0}])
    assert ns['save_data_cache'](df, set(), uploads + searches, sync_cloud=True) is True
    assert len(posted) == 1
    cloud_payload, kwargs = posted[0]
    assert '_scope_updated_at' not in cloud_payload
    assert len(cloud_payload['all_candidates']) == 301
    assert cloud_payload['all_candidates'][-1] == searches[0]
    assert kwargs['timeout'] == 25


def test_dispatch_postclose_sync_uses_progressive_backoff_not_900s():
    ns = load_app_symbols('dispatch_postclose_sync')
    now = [100.0]
    state = {'pending_sync': {'stock': 1}}
    worker = {
        'slot': threading.BoundedSemaphore(1),
        'executor': SimpleNamespace(submit=lambda *a: SimpleNamespace(done=lambda: True, result=lambda: [])),
    }
    ns.update(
        st=SimpleNamespace(session_state={'_postclose_maintenance': state}),
        time=SimpleNamespace(monotonic=lambda: now[0]),
        get_postclose_worker=lambda: worker,
        get_app_secret=lambda _: 'https://example.test',
        run_postclose_job=lambda *a: None,
        sync_postclose_scopes=lambda *a: [],
    )
    expected_delays = [30, 60, 120, 240, 300, 300]
    for idx, delay in enumerate(expected_delays, start=1):
        state['sync_task'] = SimpleNamespace(done=lambda: True, result=lambda: [])
        state['sync_versions'] = {'stock': 1}
        ns['dispatch_postclose_sync']()
        assert state['sync_failures'] == min(5, idx)
        assert state['sync_retry_at'] == now[0] + delay
        now[0] = state['sync_retry_at']
        state.pop('sync_task', None)

    # Success resets sync_failures and sync_retry_at.
    state['sync_task'] = SimpleNamespace(done=lambda: True, result=lambda: ['stock'])
    state['sync_versions'] = {'stock': 1}
    ns['dispatch_postclose_sync']()
    assert state['sync_failures'] == 0
    assert state['sync_retry_at'] == 0

    # Newer edit also resets backoff to 0.
    state['sync_failures'] = 3
    state['pending_sync'] = {'stock': 2}
    state['sync_versions'] = {'stock': 1}
    state['sync_task'] = SimpleNamespace(done=lambda: True, result=lambda: [])
    ns['dispatch_postclose_sync']()
    assert state['sync_failures'] == 0
    assert state['sync_retry_at'] == 0


def test_restore_stock_quick_search_upgrades_stale_local_session_to_newer_cloud_date(tmp_path):
    import json
    import logging

    ns = load_app_symbols(
        'restore_stock_quick_search', 'normalize_stock_quick_search_state',
        'get_stock_quick_search_state', '_newer_timestamped_state', '_state_updated_at',
        'merge_stock_preferences', '_parse_roc_trade_date',
    )
    path = tmp_path / 'stock.json'
    path.write_text(json.dumps({
        'stock_data': [{'代號': '2464', '_strategy_data_as_of': '2026/12/22'}],
        'strategy_ranking_snapshots': {
            'swing': {'target_date': '2026-12-18', 'updated_at': '2026-12-19T13:00:00+08:00', 'entries': []},
        },
        'market_risk_data': {'updated': '2026/12/21 14:00:00', 'errors': []},
    }))
    restored_calls = []
    reruns = []
    stale_df = pd.DataFrame([{'代號': '2464', '_strategy_data_as_of': '2026/12/22'}])
    newer_remote = {
        'stock_data': [{'代號': '2330', '_strategy_data_as_of': '2026/12/23'}],
        'stock_data_updated_at': '2026-12-23T21:00:00+08:00',
        'stock_source_kind': 'official',
    }
    state = {
        'stock_data': stale_df,
        '_stock_data_updated_at': '2026-12-23T08:53:06+08:00',
        '_stock_source_kind': 'official',
        '_stock_query_restore_pending': True,
        '_postclose_maintenance': {
            'query_restore_task': SimpleNamespace(done=lambda: True, result=lambda: (newer_remote, None)),
        },
    }
    ns.update(
        st=SimpleNamespace(session_state=state, rerun=lambda: reruns.append(True)),
        STOCK_STRATEGY_CACHE_FILE=path,
        GOOGLE_SCOPE_STOCK='stock_strategy',
        _RUNTIME_FILE_LOCK=threading.RLock(),
        logger=logging.getLogger('restore-upgrade-test'),
        _read_json_cache_file=lambda p: json.loads(p.read_text()) if p.exists() else {},
        _write_json_atomic=lambda p, d, **kw: p.write_text(json.dumps(d, ensure_ascii=False)),
        restore_stock_cache_to_session=lambda res: restored_calls.append(res),
    )
    ns['restore_stock_quick_search']()
    assert restored_calls == [(newer_remote, None)]
    assert reruns == [True]

    # When stock date is tied and local is newer/equal, keep session stock_data but merge newer swing & risk.
    restored_calls.clear()
    reruns.clear()
    tied_remote = {
        'stock_data': [{'代號': '2464', '_strategy_data_as_of': '2026/12/22'}],
        'stock_data_updated_at': '2026-12-23T08:00:00+08:00',
        'strategy_ranking_snapshots': {
            'swing': {'target_date': '2026-12-22', 'updated_at': '2026-12-22T21:10:00+08:00', 'entries': [{'code': '2464'}]},
        },
        'market_risk_data': {'updated': '2026/12/22 15:00:00', 'errors': []},
    }
    state['_postclose_maintenance'] = {
        'query_restore_task': SimpleNamespace(done=lambda: True, result=lambda: (tied_remote, None)),
    }
    state['_stock_query_restore_pending'] = True
    state['stock_strategy_ranking_snapshots'] = {
        'swing': {'target_date': '2026-12-18', 'updated_at': '2026-12-19T13:00:00+08:00', 'entries': []},
    }
    state['risk_filter_market_data'] = {'updated': '2026/12/21 14:00:00', 'errors': []}
    ns['restore_stock_quick_search']()
    assert restored_calls == []
    assert reruns == [True]
    assert state['stock_strategy_ranking_snapshots']['swing']['target_date'] == '2026-12-22'
    assert state['risk_filter_market_data']['updated'] == '2026/12/22 15:00:00'
    saved = json.loads(path.read_text())
    assert saved['strategy_ranking_snapshots']['swing']['target_date'] == '2026-12-22'
    assert saved['market_risk_data']['updated'] == '2026/12/22 15:00:00'


def test_fetch_stock_data_raw_falls_back_when_primary_provider_returns_stale_date():
    ns = load_app_symbols('fetch_stock_data_raw', 'taiwan_yahoo_candidates', '_safe_number')
    stale_hist = pd.DataFrame(
        {'Open': [100.0], 'High': [102.0], 'Low': [99.0], 'Close': [101.0], 'Volume': [1000]},
        index=pd.to_datetime(['2026-12-22']),
    )
    fresh_hist = pd.DataFrame(
        {'Open': [101.0], 'High': [105.0], 'Low': [100.0], 'Close': [104.0], 'Volume': [2000]},
        index=pd.to_datetime(['2026-12-23']),
    )
    yf_calls = []

    def fake_ticker(symbol):
        yf_calls.append(symbol)
        return SimpleNamespace(history=lambda **kwargs: fresh_hist if symbol == '2330.TW' else pd.DataFrame())

    stale_tw = SimpleNamespace(date=pd.Timestamp('2026-12-22'), open=100, high=102, low=99, close=101, capacity=1000)
    captured = {}

    def stop_at_completed(frame, asof):
        captured['dates'] = list(frame.index.date)
        return pd.DataFrame(), date(2026, 12, 23)

    ns.update(
        latest_completed_stock_trading_date=lambda *a, **kw: date(2026, 12, 23),
        fetch_shioaji_data=lambda *a, **kw: stale_hist,
        twstock=SimpleNamespace(
            codes={'2330': SimpleNamespace(market='上市')},
            Stock=lambda code: SimpleNamespace(fetch_from=lambda *a: [vars(stale_tw)]),
        ),
        si=None,
        yf=SimpleNamespace(Ticker=fake_ticker),
        completed_stock_strategy_history=stop_at_completed,
    )
    result = ns['fetch_stock_data_raw']('2330', sj_logged_in=True, sj_api=object(), include_live_quote=False)
    assert result is None
    assert yf_calls == ['2330.TW']
    assert captured['dates'] == [date(2026, 12, 23)]

