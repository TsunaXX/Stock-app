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
