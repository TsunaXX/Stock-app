from collections import deque
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from types import SimpleNamespace
import ast
import math
import re
import threading

import numpy as np
import pandas as pd
import pytest
import pytz

APP_PATH = Path(__file__).resolve().parents[1] / 'app.py'
APP_SOURCE = APP_PATH.read_text(encoding='utf-8')
APP_TREE = ast.parse(APP_SOURCE, filename=str(APP_PATH))


def _load_app_symbols(*names):
    nodes = []
    wanted = set(names)
    for node in APP_TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            clone = ast.parse(ast.get_source_segment(APP_SOURCE, node)).body[0]
            clone.decorator_list = []
            nodes.append(clone)
    ns = {
        'pd': pd, 'np': np, 're': re, 'math': math, 'pytz': pytz,
        'datetime': datetime, 'dt_time': dt_time, 'timedelta': timedelta,
        'SimpleNamespace': SimpleNamespace, 'deque': deque,
        'threading': threading, 'time': __import__('time'),
        'ThreadPoolExecutor': __import__('concurrent.futures').futures.ThreadPoolExecutor,
        'ROUND_FLOOR': 'ROUND_FLOOR', 'ROUND_CEILING': 'ROUND_CEILING',
        'MODEL_VERSION': 'V1.2',
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(APP_PATH), 'exec'), ns)
    return ns


def _make_state():
    return {
        'lock': threading.RLock(),
        'quotes': {},
        'aliases': {},
        'subscriptions': {},
        'snapshot_retry_after': {},
        'callbacks_installed': False,
        'errors': [],
        'model_tick_buffers': {},
        'model_tick_sequences': {},
    }


def _make_book(bid_p, bid_v, ask_p, ask_v):
    return dict(
        bid_price=list(bid_p), bid_volume=list(bid_v),
        ask_price=list(ask_p), ask_volume=list(ask_v),
    )


def test_limit_up_6865_cold_start_stream_book_and_waiting_label():
    now_local = datetime(2026, 12, 30, 9, 10, 0)
    now_tz = pytz.timezone('Asia/Taipei').localize(now_local)
    state = _make_state()
    ns = _load_app_symbols(
        '_stream_number', '_stream_datetime', '_stream_contract_codes',
        '_stream_payload', '_stream_quote_for_contract', 'fresh_strategy_stream_quote',
        'refresh_daytrade_metrics_for_codes',
    )
    ns['_stream_state'] = lambda api: state

    api = object()
    # 6865 偉康科技 locked at limit-up 69.7 (ref 63.4) with volume=0 book update on cold start.
    payload = SimpleNamespace(
        code='6865', datetime=now_local - timedelta(seconds=15),
        close=69.7, price_chg=6.3, open=69.7, high=69.7, low=69.7, avg_price=69.7,
        volume=0, total_volume=469, simtrade=False, suspend=False, intraday_odd=False,
        **_make_book([69.7, 69.6, 69.5, 69.4, 69.3], [428, 12, 5, 3, 2], [0]*5, [0]*5),
    )
    ns['_stream_payload'](api, payload, 'STK')

    saved = state['quotes']['6865']
    assert saved['source'] == 'stream_book'
    assert saved['close'] == 69.7
    assert saved['total_volume'] == 469
    assert saved['change_price'] == pytest.approx(6.3)
    assert '6865' not in state['model_tick_buffers']
    assert not ns['fresh_strategy_stream_quote'](SimpleNamespace(**saved), now_tz)

    # refresh_daytrade_metrics_for_codes labels it 待新成交 instead of 缺資料 while still blocking entry.
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_tz if tz else now_local

    ns.update(
        datetime=Clock, ANALYSIS_MAX_WORKERS=1,
        fetch_stock_snapshot_map=lambda *a, **k: {'6865': SimpleNamespace(**saved)},
        get_strategy_intraday_history=lambda *a, **k: pd.DataFrame(),
        get_shioaji_stock_contract=lambda *a: None,
        sync_strategy_stream_scope=lambda *a: None,
        refresh_stock_quotes_for_codes=lambda rows, *a, **k: (rows, 0),
    )
    rows = pd.DataFrame([{'代號': '6865', '_daytrade_guard_ready': True}])
    refreshed, ready_count, _ = ns['refresh_daytrade_metrics_for_codes'](rows, True, api, stream_only=True)
    assert ready_count == 0
    assert refreshed.at[0, '_daytrade_health'] == '待新成交'
    assert not refreshed.at[0, '_daytrade_guard_ready']


def test_6690_bookless_trade_preserves_limit_book_and_higher_vol_book_goes_to_seed():
    now_local = datetime(2026, 12, 30, 9, 25, 0)
    now_tz = pytz.timezone('Asia/Taipei').localize(now_local)
    state = _make_state()
    state['model_tick_buffers']['6690'] = deque(maxlen=100)
    ns = _load_app_symbols(
        '_stream_number', '_stream_datetime', '_stream_contract_codes',
        '_stream_payload', '_stream_store_snapshot',
    )
    ns['_stream_state'] = lambda api: state
    ns['datetime'] = SimpleNamespace(
        now=lambda tz=None: now_tz if tz else now_local,
        combine=datetime.combine,
        fromtimestamp=datetime.fromtimestamp,
    )
    api = object()

    # Initial regular trade at 365.
    t0 = now_local - timedelta(seconds=60)
    ns['_stream_payload'](api, SimpleNamespace(
        code='6690', datetime=t0, close=365.0, price_chg=26.5,
        volume=5, total_volume=500, simtrade=False, suspend=False, intraday_odd=False,
        **_make_book([365.0, 364.5, 0, 0, 0], [10, 5, 0, 0, 0], [365.5, 0, 0, 0, 0], [2, 0, 0, 0, 0]),
    ), 'STK')
    assert state['quotes']['6690']['source'] == 'stream'
    assert len(state['model_tick_buffers']['6690']) == 1

    # Market-order limit-up lock book frame (372).
    t1 = now_local - timedelta(seconds=45)
    ns['_stream_payload'](api, SimpleNamespace(
        code='6690', datetime=t1, close=372.0, price_chg=33.5,
        volume=0, total_volume=520, simtrade=False, suspend=False, intraday_odd=False,
        **_make_book([0, 372.0, 0, 0, 0], [150, 40, 0, 0, 0], [0]*5, [0]*5),
    ), 'STK')
    # Stream trade evidence is preserved; higher-volume observation lands in snapshot_seeds.
    assert state['quotes']['6690']['source'] == 'stream'
    assert state['quotes']['6690']['close'] == 365.0
    assert state['snapshot_seeds']['6690']['close'] == 372.0
    assert state['snapshot_seeds']['6690']['total_volume'] == 520
    assert len(state['model_tick_buffers']['6690']) == 1

    # Subsequent pure trade packet WITHOUT book attributes must NOT wipe stock_limit_books.
    t2 = now_local - timedelta(seconds=20)
    ns['_stream_payload'](api, SimpleNamespace(
        code='6690', datetime=t2, close=372.0, price_chg=33.5,
        volume=2, total_volume=522, simtrade=False, suspend=False, intraday_odd=False,
    ), 'STK')
    assert state['stock_limit_books']['6690']['bid_volume'][0] == 150
    assert len(state['model_tick_buffers']['6690']) == 2

    # Lower-volume snapshot_seed must not overwrite a newer same-day stream_book quote.
    state['quotes']['6865'] = {
        'code': '6865', 'source': 'stream_book', 'close': 69.7, 'total_volume': 500.0, 'updated_at': t1,
    }
    ns['_stream_store_snapshot'](
        api, SimpleNamespace(code='6865'), SimpleNamespace(code='6865', close=69.5, total_volume=450.0),
    )
    assert state['quotes']['6865']['close'] == 69.7
    assert state['quotes']['6865']['total_volume'] == 500.0


def test_zero_close_fop_and_stk_never_poison_quote_or_tick_buffer():
    now_local = datetime(2026, 12, 30, 9, 30, 0)
    state = _make_state()
    state['model_tick_buffers']['CDFA7'] = deque(maxlen=100)
    ns = _load_app_symbols('_stream_number', '_stream_datetime', '_stream_contract_codes', '_stream_payload')
    ns['_stream_state'] = lambda api: state
    api = object()

    # Valid futures quote at 1000.
    ns['_stream_payload'](api, SimpleNamespace(
        code='CDFA7', datetime=now_local - timedelta(seconds=5),
        close=1000.0, reference=950.0, open=990.0, high=1010.0, low=985.0, avg_price=998.0,
        volume=1, total_volume=50,
    ), 'FOP')
    assert state['quotes']['CDFA7']['close'] == 1000.0
    assert len(state['model_tick_buffers']['CDFA7']) == 1

    # Book-only / zero-close update must NOT overwrite close with 0 or compute -100% change.
    ns['_stream_payload'](api, SimpleNamespace(
        code='CDFA7', datetime=now_local,
        close=0.0, reference=950.0, open=0.0, high=0.0, low=0.0, avg_price=0.0,
        volume=0, total_volume=50, bid_price=[1045.0], ask_price=[0.0],
    ), 'FOP')
    q = state['quotes']['CDFA7']
    assert q['close'] == 1000.0
    assert q['open'] == 990.0
    assert q['change_rate'] == pytest.approx((1000.0 - 950.0) / 950.0 * 100)
    assert q['buy_price'] == 1045.0
    assert len(state['model_tick_buffers']['CDFA7']) == 1


def test_seed_missing_or_quiet_display_snapshots_throttles_and_preserves_stream():
    now_local = datetime(2026, 12, 30, 9, 40, 0)
    now_tz = pytz.timezone('Asia/Taipei').localize(now_local)
    state = _make_state()
    state['quotes']['6690'] = {
        'code': '6690', 'source': 'stream', 'close': 365.0, 'total_volume': 100.0,
        'updated_at': now_local - timedelta(seconds=60),
    }
    ns = _load_app_symbols(
        '_stream_number', '_stream_datetime', '_stream_contract_codes',
        '_is_contract_stream_session', '_stream_store_snapshot',
        '_seed_missing_or_quiet_display_snapshots',
    )
    ns['_stream_state'] = lambda api: state
    ns['datetime'] = SimpleNamespace(
        now=lambda tz=None: now_tz if tz else now_local,
        combine=datetime.combine,
        fromtimestamp=datetime.fromtimestamp,
    )
    ns['report_shioaji_stream_failure'] = lambda *a: None

    calls = []

    def snapshots(batch):
        calls.append([c.code for c in batch])
        return [
            SimpleNamespace(code='6865', close=69.7, change_price=6.3, total_volume=469, buy_price=69.7, sell_price=0.0),
            SimpleNamespace(code='6690', close=372.0, change_price=33.5, total_volume=250, buy_price=372.0, sell_price=0.0),
        ]

    api = SimpleNamespace(snapshots=snapshots)
    contracts = [SimpleNamespace(code='6865'), SimpleNamespace(code='6690')]
    seeded = ns['_seed_missing_or_quiet_display_snapshots'](api, contracts, now_local)
    assert calls == [['6865', '6690']]
    assert seeded['6865'].close == 69.7
    assert state['quotes']['6865']['source'] == 'snapshot_seed'
    # 6690 stream quote is preserved intact; newer snapshot lands in snapshot_seeds.
    assert state['quotes']['6690']['source'] == 'stream'
    assert state['quotes']['6690']['close'] == 365.0
    assert state['snapshot_seeds']['6690']['close'] == 372.0

    # Immediate repeat call is throttled (no extra API call).
    ns['_seed_missing_or_quiet_display_snapshots'](api, contracts, now_local)
    assert len(calls) == 1

    # When connection_down, no snapshot calls are made.
    state['snapshot_retry_after'].clear()
    state['connection_down'] = True
    assert ns['_seed_missing_or_quiet_display_snapshots'](api, contracts, now_local) == {}
    assert len(calls) == 1


def test_limit_down_spread_ticks_not_bogus_in_stocks_and_futures():
    ns = _load_app_symbols('enrich_futures_strategy_rows', '_safe_number', 'parse_trade_plan_numbers')
    ns.update(
        get_futures_trading_date=lambda dt: dt,
        get_futures_tick_size=lambda *a: 0.1,
        build_data_health=lambda *a, **k: '🟢 即時',
        futures_expiry_date=lambda *a: datetime(2027, 1, 20).date(),
        calculate_market_alignment=lambda *a: '⚪ 盤整',
        calculate_entry_confidence=lambda *a: {'score': 50, 'label': '中', 'detail': ''},
    )
    rows = pd.DataFrame([{
        '契約鍵': 'CDFA7:202701', '期貨代碼': 'CDF', '契約月份': '202701',
        '商品類型': '股票', '收盤價': 59.0, '買價': 0.0, '賣價': 59.0,
        '當日成交口數': 1000, '未平倉量': 500, '報價時間': '2026/12/30 09:10:00',
        '方向': '偏空', '進出場點位': '等待',
    }])
    out = ns['enrich_futures_strategy_rows'](rows, '當沖', '盤整')
    assert out.at[0, '買賣價差'] == '—'

    # Also verify stock main table, independent stock table, and model_tracking_samples guard bid > 0 and ask > 0.
    assert 'bid > 0 and ask > 0 and ask >= bid' in APP_SOURCE
    assert APP_SOURCE.count('bid > 0 and ask > 0 and ask >= bid') >= 4


def test_render_stock_auction_prices_surfaces_stream_book_and_newer_seed():
    now_local = datetime(2026, 12, 30, 9, 30, 0)
    now_tz = pytz.timezone('Asia/Taipei').localize(now_local)
    state = _make_state()
    state['quotes']['6865'] = {
        'code': '6865', 'source': 'stream_book', 'close': 69.7, 'change_price': 6.3,
        'total_volume': 469.0, 'updated_at': now_local - timedelta(seconds=10),
    }
    state['quotes']['6690'] = {
        'code': '6690', 'source': 'stream', 'close': 365.0, 'change_price': 26.5,
        'total_volume': 200.0, 'updated_at': now_local - timedelta(seconds=60),
    }
    state['snapshot_seeds'] = {
        '6690': {
            'code': '6690', 'source': 'snapshot_seed', 'close': 372.0, 'change_price': 33.5,
            'total_volume': 320.0, 'updated_at': now_local - timedelta(seconds=5),
            'snapshot_ts': now_local - timedelta(seconds=12),
        }
    }
    ns = _load_app_symbols('render_stock_auction_prices', '_safe_number')
    ns.update(
        datetime=SimpleNamespace(now=lambda tz=None: now_tz if tz else now_local),
        stock_close_display_day=lambda now: None,
        saved_stock_closing_quotes=lambda day: {},
        is_market_closed_func=lambda d: False,
        _stream_state=lambda api: state,
        st=SimpleNamespace(session_state={'sj_api': object(), 'stock_auto_timer_seconds': 5}, caption=lambda *a: None),
        stock_close_display_rows=lambda rows, q: rows.assign(
            收盤價=rows['代號'].map(lambda c: f"{q[c]['price']}" if c in q else rows.loc[rows['代號'] == c, '收盤價'].iloc[0])
        ),
        calculate_limits=lambda ref: (round(ref * 1.1, 1), round(ref * 0.9, 1)),
        fmt_price=lambda v: f'{float(v):g}',
        apply_opening_reference=lambda *a, **k: None,
        stock_gap_reference=lambda *a, **k: None,
    )
    rows = pd.DataFrame([
        {'代號': '6865', '收盤價': '63.4', '_交易日漲停價': 69.7, '_交易日跌停價': 57.1, '_daytrade_health': '待新成交'},
        {'代號': '6690', '收盤價': '365', '_交易日漲停價': 372.0, '_交易日跌停價': 305.0, '_daytrade_health': '待新成交'},
    ])
    display = ns['render_stock_auction_prices'](rows, 'stock')
    assert display.at[0, '收盤價'] == '69.7'
    assert '末筆漲停' in display.at[0, '狀態']
    assert display.at[1, '收盤價'] == '372.0'
    assert '末筆漲停' in display.at[1, '狀態']
    assert '09:29:48' in display.at[1, '狀態']


def test_collect_futures_quote_map_seeds_cold_start_and_keeps_same_day_quiet():
    now_local = datetime(2026, 12, 30, 9, 45, 0)
    now_tz = pytz.timezone('Asia/Taipei').localize(now_local)
    ns = _load_app_symbols('_collect_futures_quote_map', '_safe_number', '_stream_datetime', '_stream_contract_codes')
    c_cold = SimpleNamespace(code='CDFB7')
    c_quiet = SimpleNamespace(code='CDFA7')
    seed_cold = SimpleNamespace(
        code='CDFB7', source='snapshot_seed', close=0.0, buy_price=1001.0, sell_price=1003.0,
        total_volume=0, updated_at=now_local,
    )
    quiet_near = SimpleNamespace(
        code='CDFA7', source='stream', close=1000.0, buy_price=999.0, sell_price=1000.0,
        total_volume=150, updated_at=now_local - timedelta(seconds=90),
    )
    calls = []
    ns.update(
        datetime=SimpleNamespace(now=lambda tz=None: now_tz if tz else now_local),
        st=SimpleNamespace(session_state={'sj_api': object(), 'sj_logged_in': True}),
        check_shioaji_connection=lambda api: True,
        resolve_shioaji_futures_contract=lambda api, root, month: c_quiet if month == '202701' else c_cold,
        sync_strategy_stream_scope=lambda *a: None,
        get_stream_quotes=lambda api, cs, snapshot_fallback=False: (
            calls.append(snapshot_fallback) or [quiet_near, None]
        ),
        _seed_missing_or_quiet_display_snapshots=lambda api, cs: {'CDFB7': seed_cold},
        fresh_strategy_stream_quote=lambda snap: False,
    )
    universe = pd.DataFrame([
        {'契約鍵': 'CDF:202701', '期貨代碼': 'CDF', '契約月份': '202701'},
        {'契約鍵': 'CDF:202702', '期貨代碼': 'CDF', '契約月份': '202702'},
    ])
    qmap = ns['_collect_futures_quote_map'](universe, {'CDF:202701', 'CDF:202702'}, throttle_seconds=0.0)
    assert calls == [False]
    assert qmap['CDF:202701']['收盤價'] == 1000.0
    assert qmap['CDF:202701']['_data_stale'] is True
    assert qmap['CDF:202702']['買價'] == 1001.0
    assert qmap['CDF:202702']['賣價'] == 1003.0
    assert '收盤價' not in qmap['CDF:202702']


def test_parse_shioaji_snapshot_ts_disambiguates_tw_wall_clock_and_utc():
    from stock_limit_view import parse_shioaji_snapshot_ts

    tz = pytz.timezone('Asia/Taipei')
    # Intraday 09:03:00 TW wall-clock ns vs UTC ns (now = 09:05:00).
    now_intraday = tz.localize(datetime(2026, 12, 30, 9, 5, 0))
    wall_intraday_ns = pd.Timestamp('2026-12-30 09:03:00').value
    parsed = parse_shioaji_snapshot_ts(wall_intraday_ns, now_tw=now_intraday)
    assert parsed is not None and parsed.hour == 9 and parsed.minute == 3 and parsed.date() == now_intraday.date()

    # Close 13:30:00 TW wall-clock ns vs UTC epoch ns (legacy test compat).
    now_close = tz.localize(datetime(2026, 11, 17, 13, 35, 0))
    wall_close_ns = pd.Timestamp('2026-11-17 13:30:00').value
    utc_close_ns = pd.Timestamp('2026-11-17 13:30:00+08:00').value
    parsed_wall_close = parse_shioaji_snapshot_ts(wall_close_ns, now_tw=now_close, closing_day=now_close.date())
    parsed_utc_close = parse_shioaji_snapshot_ts(utc_close_ns, now_tw=now_close, closing_day=now_close.date())
    assert parsed_wall_close.strftime('%Y-%m-%d %H:%M:%S') == '2026-11-17 13:30:00'
    assert parsed_utc_close.strftime('%Y-%m-%d %H:%M:%S') == '2026-11-17 13:30:00'

    # Night session FOP 20:00:00 (now = 20:02:00).
    now_night = tz.localize(datetime(2026, 12, 30, 20, 2, 0))
    wall_night_ns = pd.Timestamp('2026-12-30 20:00:00').value
    utc_night_ns = pd.Timestamp('2026-12-30 20:00:00+08:00').value
    assert parse_shioaji_snapshot_ts(wall_night_ns, now_tw=now_night, is_fop=True).hour == 20
    assert parse_shioaji_snapshot_ts(utc_night_ns, now_tw=now_night, is_fop=True).hour == 20

    # ISO strings and +2s clock skew tolerance.
    skew_ts = tz.localize(datetime(2026, 12, 30, 9, 5, 1)).isoformat()
    parsed_iso = parse_shioaji_snapshot_ts(skew_ts, now_tw=now_intraday)
    assert parsed_iso is not None and parsed_iso.second == 1
    assert parsed_iso <= pd.Timestamp(now_intraday) + pd.Timedelta(seconds=2)


def test_cold_start_snapshot_limit_locks_and_strategy_row_limit_state():
    from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
    from stock_limit_view import limit_state, snapshot_limit_lock

    tz = pytz.timezone('Asia/Taipei')
    now_local = datetime(2026, 12, 30, 9, 30, 0)
    now_tz = tz.localize(now_local)
    state = _make_state()
    ns = _load_app_symbols(
        '_stream_number', '_stream_datetime', '_stream_contract_codes',
        '_stream_store_snapshot', 'strategy_row_limit_state',
        'render_stock_auction_prices', 'parse_strategy_data_time',
        'stock_limit_state', 'futures_limit_state', '_safe_number',
        'calculate_limits', 'apply_tick_rules', 'get_tick_size',
        'round_to_tick', 'get_taiwan_tick_size', 'move_tick',
    )
    ns.update(
        Decimal=Decimal, ROUND_CEILING=ROUND_CEILING, ROUND_FLOOR=ROUND_FLOOR, ROUND_HALF_UP=ROUND_HALF_UP,
        _stream_state=lambda api: state,
        datetime=SimpleNamespace(now=lambda tz=None: now_tz if tz else now_local),
        model_market_open=lambda *a: True,
        latest_completed_stock_trading_date=lambda *a: datetime(2026, 12, 29).date(),
        stock_close_display_day=lambda now: None,
        saved_stock_closing_quotes=lambda day: {},
        is_market_closed_func=lambda d: False,
        st=SimpleNamespace(session_state={'sj_api': object(), 'stock_auto_timer_seconds': 5}, caption=lambda *a: None),
        stock_close_display_rows=lambda rows, q: rows.assign(
            收盤價=rows['代號'].map(lambda c: f"{q[c]['price']}" if c in q else rows.loc[rows['代號'] == c, '收盤價'].iloc[0])
        ),
        fmt_price=lambda v: f'{float(v):g}',
        apply_opening_reference=lambda *a, **k: None,
        stock_gap_reference=lambda *a, **k: None,
    )
    api = object()
    snap_ts_ns = pd.Timestamp('2026-12-30 09:12:00').value
    # 6865 limit-up snapshot with average_price and LimitUp change_type.
    ns['_stream_store_snapshot'](
        api,
        SimpleNamespace(code='6865', security_type='STK'),
        SimpleNamespace(
            code='6865', close=69.7, change_price=6.3, average_price=68.0,
            total_volume=469, buy_volume=428, sell_volume=0,
            change_type=SimpleNamespace(name='LimitUp', value=1), ts=snap_ts_ns,
        ),
    )
    # 1234 limit-down snapshot with sell_volume > 0, buy_volume == 0.
    ns['_stream_store_snapshot'](
        api,
        SimpleNamespace(code='1234', security_type='STK'),
        SimpleNamespace(
            code='1234', close=90.0, change_price=-10.0, avg_price=92.0,
            total_volume=300, buy_volume=0, sell_volume=120,
            change_type=SimpleNamespace(name='LimitDown', value=5), ts=snap_ts_ns,
        ),
    )
    # Zero-close update must NOT overwrite existing positive seed/quote.
    ns['_stream_store_snapshot'](
        api, SimpleNamespace(code='6865', security_type='STK'),
        SimpleNamespace(code='6865', close=0.0, total_volume=469, ts=snap_ts_ns),
    )
    saved_up = state['quotes']['6865']
    assert saved_up['close'] == 69.7
    assert saved_up['avg_price'] == 68.0
    assert saved_up['change_type'] == 'LimitUp'
    assert saved_up['snapshot_ts'].strftime('%H:%M:%S') == '09:12:00'
    assert '6865' not in state['model_tick_buffers']

    assert snapshot_limit_lock(saved_up, 69.7, 57.1) == ('漲停鎖單(快照)', 1)
    assert snapshot_limit_lock(state['quotes']['1234'], 110.0, 90.0) == ('跌停鎖單(快照)', -1)

    # limit_state accepts snapshot_seed when total_volume > 0 and 5-level market_queue matches.
    book_up = {
        'time': now_local - timedelta(seconds=5),
        'bid_price': [0.0, 69.7, 69.6, 69.5, 69.4], 'bid_volume': [100, 20, 5, 3, 2],
        'ask_price': [0.0]*5, 'ask_volume': [0.0]*5,
    }
    assert limit_state(now_local, saved_up, book_up, None, 69.7, 57.1)[:2] == ('漲停市價鎖單', 1)

    # strategy_row_limit_state uses _strategy_close prior-day fallback when 漲跌幅 is None,
    # rejects rate == 0, and rejects same-day _strategy_data_as_of.
    assert ns['strategy_row_limit_state']({
        '收盤價': 69.7, '漲跌幅': None, '_quote_time': '2026/12/30 09:12:00',
        '_strategy_close': 63.4, '_strategy_data_as_of': '2026/12/29',
    }, stock=True, now_tw=now_tz) == 'up'
    assert ns['strategy_row_limit_state']({
        '收盤價': 90.0, '漲跌幅': None, '_quote_time': '2026/12/30 09:12:00',
        '_strategy_close': 100.0, '_strategy_data_as_of': '2026/12/29',
    }, stock=True, now_tw=now_tz) == 'down'
    assert ns['strategy_row_limit_state']({
        '收盤價': 69.7, '漲跌幅': 0.0, '_quote_time': '2026/12/30 09:12:00',
        '_strategy_close': 63.4, '_strategy_data_as_of': '2026/12/29',
    }, stock=True, now_tw=now_tz) == ''
    assert ns['strategy_row_limit_state']({
        '收盤價': 69.7, '漲跌幅': None, '_quote_time': '2026/12/30 09:12:00',
        '_strategy_close': 63.4, '_strategy_data_as_of': '2026/12/30',
    }, stock=True, now_tw=now_tz) == ''

    # render_stock_auction_prices displays snapshot lock + 復撮回測參考 (avg_price fallback),
    # upgrades to 漲停市價鎖單 when quiet_quotes feeds limit_frames, and labels manual _quote_time rows.
    rows = pd.DataFrame([
        {'代號': '6865', '收盤價': '63.4', '_交易日漲停價': 69.7, '_交易日跌停價': 57.1, '_risk_atr14': 4.0, '_daytrade_health': '待新成交', '進出場預判': '等待'},
        {'代號': '1234', '收盤價': '100', '_交易日漲停價': 110.0, '_交易日跌停價': 90.0, '_risk_atr14': 8.0, '_daytrade_health': '待新成交', '進出場預判': '等待'},
        {'代號': '9999', '收盤價': '110', '_交易日漲停價': 110.0, '_交易日跌停價': 90.0, '_quote_time': '2026/12/30 09:15:00', '進出場預判': '等待'},
    ])
    display = ns['render_stock_auction_prices'](rows, 'stock', mode='當沖')
    assert '漲停鎖單(快照)' in display.at[0, '狀態']
    assert '復撮回測參考' in display.at[0, '進出場預判']
    assert '跌停鎖單(快照)' in display.at[1, '狀態']
    assert '復撮回測參考' in display.at[1, '進出場預判']
    assert '末筆漲停 09:15:00' in display.at[2, '狀態']
    assert 'model_tick_buffers' in state and not state['model_tick_buffers']

    # Newer snapshot_seed in snapshot_seeds + 5-level bid book upgrades limit_frames to 漲停市價鎖單.
    state['stock_limit_books'] = {'6865': book_up}
    display_locked = ns['render_stock_auction_prices'](rows.iloc[[0]].copy(), 'stock', mode='當沖')
    assert '漲停市價鎖單' in display_locked.at[0, '狀態']


def test_broker_display_quotes_fallback_raw_and_manual_merge():
    from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

    tz = pytz.timezone('Asia/Taipei')
    now_local = datetime(2026, 12, 30, 9, 30, 0)
    now_tz = tz.localize(now_local)
    state = _make_state()
    ns = _load_app_symbols(
        '_stream_number', '_stream_datetime', '_stream_contract_codes',
        '_stream_store_snapshot', 'fetch_broker_stock_display_quotes',
        'fetch_stock_display_fallback', 'merge_realtime_stock_snapshots',
        'snapshot_change_rate', 'price_change_amount', 'stock_snapshot_limit_context',
        'stock_limit_context', 'calculate_limits', 'apply_tick_rules',
        'get_tick_size', 'round_to_tick', 'get_taiwan_tick_size',
        'recalculate_row', '_safe_number',
    )
    ns.update(Decimal=Decimal, ROUND_CEILING=ROUND_CEILING, ROUND_FLOOR=ROUND_FLOOR, ROUND_HALF_UP=ROUND_HALF_UP)
    ns['_stream_state'] = lambda api: state
    ns['report_shioaji_stream_failure'] = lambda *a: None
    ns['get_shioaji_stock_contract'] = lambda api, code: SimpleNamespace(code=code, security_type='STK')
    ns['shioaji_contract_limits'] = lambda api, c: (69.7, 57.1) if c.code == '6865' else (110.0, 90.0)

    calls = []
    snap_ts_ns = pd.Timestamp('2026-12-30 09:29:50').value

    def snapshots(batch, timeout=5000):
        codes = [c.code for c in batch]
        calls.append(codes)
        if len(codes) > 1:
            # Omit 6865 in batch call to verify single-contract retry.
            return [SimpleNamespace(
                code='1234', close=90.0, change_price=-10.0, change_rate=-10.0,
                buy_price=0.0, sell_price=90.0, buy_volume=0, sell_volume=50,
                total_volume=300, change_type=SimpleNamespace(name='LimitDown', value=5), ts=snap_ts_ns,
            )]
        return [SimpleNamespace(
            code='6865', close=69.7, change_price=6.3, change_rate=9.94,
            buy_price=69.7, sell_price=0.0, buy_volume=428, sell_volume=0,
            total_volume=469, change_type=SimpleNamespace(name='LimitUp', value=1), ts=snap_ts_ns,
        )]

    api = SimpleNamespace(snapshots=snapshots)
    quotes = ns['fetch_broker_stock_display_quotes'](api, ['6865', '1234'], now_tz)
    assert calls == [['6865', '1234'], ['6865']]
    assert quotes['6865']['price'] == 69.7
    assert quotes['6865']['change_type'] == 'LimitUp'
    assert quotes['6865']['limit_up'] == 69.7
    assert quotes['6865']['limit_down'] == 57.1
    assert quotes['6865']['total_volume'] == 469
    assert state['snapshot_seeds']['6865']['close'] == 69.7

    # twstock.realtime.get_raw recovers locked limit-up and limit-down when z='-'.
    tlong_ms = int(pd.Timestamp('2026-12-30 09:29:55+08:00').value // 10**6)
    ns['twstock'] = SimpleNamespace(realtime=SimpleNamespace(
        get_raw=lambda codes: {'msgArray': [
            {
                'c': '6865', 'tlong': str(tlong_ms), 'z': '-', 'y': '63.4',
                'u': '69.7', 'w': '57.1', 'o': '69.7', 'h': '69.7', 'l': '69.7',
                'v': '469', 'b': '69.7_69.6_', 'g': '428_10_', 'a': '-', 'f': '-',
            },
            {
                'c': '1234', 'tlong': str(tlong_ms), 'z': '-', 'y': '100.0',
                'u': '110.0', 'w': '90.0', 'o': '90.0', 'h': '90.0', 'l': '90.0',
                'v': '200', 'b': '-', 'g': '-', 'a': '90.0_90.1_', 'f': '300_20_',
            },
        ]},
        get=lambda *a, **k: {},
    ))
    fb = ns['fetch_stock_display_fallback'](['6865', '1234'], now_tz)
    assert fb['6865']['price'] == 69.7 and fb['6865']['change_type'] == 'LimitUp'
    assert fb['6865']['change'] == pytest.approx(6.3)
    assert fb['6865']['limit_up'] == 69.7 and fb['6865']['limit_down'] == 57.1
    assert fb['1234']['price'] == 90.0 and fb['1234']['change_type'] == 'LimitDown'
    assert fb['1234']['change'] == pytest.approx(-10.0)

    # Fallback to twstock.realtime.get on flat lock when get_raw is unavailable.
    ns['twstock'] = SimpleNamespace(realtime=SimpleNamespace(
        get=lambda codes, retry=0: {
            '6865': {
                'timestamp': tlong_ms / 1000.0,
                'realtime': {'latest_trade_price': '-', 'accumulate_trade_volume': '10', 'high': '69.7', 'low': '69.7'},
            }
        }
    ))
    fb_flat = ns['fetch_stock_display_fallback'](['6865'], now_tz)
    assert fb_flat['6865']['price'] == 69.7 and fb_flat['6865']['change'] is None

    # Intraday manual merge (price_only=False) updates 狀態, _quote_time, and limits.
    stock_df = pd.DataFrame([
        {'代號': '6865', '收盤價': 63.4, '漲跌幅': 0.0, '狀態': '', '戰略備註': '', '_交易日漲停價': 69.7, '_交易日跌停價': 57.1},
        {'代號': '1234', '收盤價': 100.0, '漲跌幅': 0.0, '狀態': '', '戰略備註': '', '_交易日漲停價': 110.0, '_交易日跌停價': 90.0},
    ])
    snap_map = {
        code: SimpleNamespace(
            close=info['price'], change_price=info['change'], change_rate=info['change_rate'],
            buy_price=info['buy_price'], sell_price=info['sell_price'],
            updated_at=now_local - timedelta(seconds=5),
        )
        for code, info in {'6865': quotes['6865'], '1234': quotes['1234']}.items()
    }
    merged, count = ns['merge_realtime_stock_snapshots'](stock_df, snap_map, points_map={}, price_only=False)
    assert count == 2
    assert merged.at[0, '狀態'] == '漲停'
    assert merged.at[1, '狀態'] == '跌停'
    assert merged.at[0, '_quote_time'].startswith('2026/12/30 ')
    assert merged.at[0, '_交易日漲停價'] == 69.7
    assert merged.at[1, '_交易日跌停價'] == 90.0


def test_sidebar_stream_status_names_aliases_and_fragment_ast():
    state = _make_state()
    ns = _load_app_symbols(
        '_stream_number', '_stream_contract_codes', '_stream_quote_for_contract',
        'ensure_market_stream_subscription', '_resolve_stream_contract_name',
        'get_market_stream_status',
    )
    ns.update(
        _stream_state=lambda api: state,
        _install_stream_callbacks=lambda api: None,
        _unsubscribe_market_stream=lambda *a: None,
        _shioaji_quote_type=lambda: 'quote',
        report_shioaji_stream_failure=lambda *a: None,
        load_local_stock_names=lambda: ({'6865': '偉康科技'}, {}),
        twstock=SimpleNamespace(codes={}),
        st=SimpleNamespace(session_state={'stock_data': pd.DataFrame([{'代號': '6416', '名稱': '瑞祺電通'}])}),
    )
    api = SimpleNamespace(
        quote=SimpleNamespace(subscribe=lambda *a, **k: None),
        contracts=SimpleNamespace(info=lambda c: SimpleNamespace(name='')),
    )
    # Stock contract with .symbol='TSE6416' must NOT alias 6416 -> TSE6416.
    stk_contract = SimpleNamespace(code='6416', symbol='TSE6416', name='')
    assert ns['ensure_market_stream_subscription'](api, stk_contract)
    assert state['aliases']['6416'] == '6416'

    # Futures contract with .target_code='TXFH6' MUST preserve target_code alias.
    fut_contract = SimpleNamespace(code='TXFA6', target_code='TXFH6', name='臺指期')
    assert ns['ensure_market_stream_subscription'](api, fut_contract)
    assert state['aliases']['TXFA6'] == 'TXFH6'

    # Compact stock contracts without .name resolve readable names and status labels.
    state['subscriptions']['6865'] = {'contract': SimpleNamespace(code='6865', name=''), 'status': 'active', 'last_used': 0}
    state['subscriptions']['6416']['status'] = 'active'
    state['subscriptions']['2330'] = {'contract': SimpleNamespace(code='2330', name=''), 'status': 'active', 'last_used': 0}
    state['quotes']['6865'] = {'code': '6865', 'source': 'stream_book', 'close': 69.7}
    state['quotes']['6416'] = {'code': '6416', 'source': 'snapshot_seed', 'close': 215.5}
    status = ns['get_market_stream_status'](api)
    by_code = {item['code']: item for item in status['fallback_products']}
    assert by_code['6865'] == {'code': '6865', 'name': '偉康科技', 'status': '盤口報價備援'}
    assert by_code['6416'] == {'code': '6416', 'name': '瑞祺電通', 'status': '暖機報價備援'}
    assert by_code['2330'] == {'code': '2330', 'name': '2330', 'status': '等待串流／報價'}

    # AST check: render_shioaji_recovery formats half-width name(code) and omits duplicate code(code);
    # top-level `with st.sidebar:` no longer duplicates 暫無串流商品.
    rec_node = next(n for n in APP_TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'render_shioaji_recovery')
    rec_src = ast.get_source_segment(APP_SOURCE, rec_node)
    assert '暫無串流商品：' in rec_src
    assert "{item['name']}({item['code']})：{item['status']}" in rec_src
    assert "else f\"{item['code']}：{item['status']}\"" in rec_src
    sidebar_nodes = [
        n for n in APP_TREE.body
        if isinstance(n, ast.With) and any('st.sidebar' in ast.unparse(item.context_expr) for item in n.items)
    ]
    assert sidebar_nodes
    assert all('暫無串流商品' not in ast.get_source_segment(APP_SOURCE, n) for n in sidebar_nodes)


def test_6416_ma5_extended_candidate_never_rewrites_to_pending_entry():
    from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
    import monitoring
    import stock_day
    from model_tracking import trade_display

    rules_assign = next(
        n for n in APP_TREE.body
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'STOCK_PATTERN_RULES' for t in n.targets)
    )
    ns = _load_app_symbols(
        'calculate_daytrade_filter_result', 'stock_pattern_confirmation', 'stock_pattern_plan',
        'build_guarded_stock_trade_plan', 'build_trade_plan', 'check_plan_execution',
        'apply_model_protection', 'display_trade_plan_levels', 'has_trade_prediction_signal',
        'parse_trade_plan_numbers', 'record_model_table',
        '_as_float', '_safe_number', 'fmt_price', 'get_tick_size', 'get_taiwan_tick_size',
        'move_tick', 'round_to_tick', 'calculate_limits',
    )
    exec(compile(ast.Module(body=[rules_assign], type_ignores=[]), str(APP_PATH), 'exec'), ns)
    ns.update(
        Decimal=Decimal, ROUND_CEILING=ROUND_CEILING, ROUND_FLOOR=ROUND_FLOOR, ROUND_HALF_UP=ROUND_HALF_UP,
        stock_day=stock_day,
        monitoring=monitoring,
        trade_display=trade_display,
        st=SimpleNamespace(session_state={'sj_logged_in': True, 'sj_api': object()}, caption=lambda *a, **k: None),
        get_app_secret=lambda key: '',
        get_futures_trading_date=lambda day: day,
        get_model_tracker=lambda url: SimpleNamespace(protection_plans=lambda *a: {}),
    )
    row_6416 = {
        '代號': '6416', '契約鍵': '6416', '名稱': '瑞祺電通',
        '收盤價': 215.5, '_strategy_close': 208.5, '_ma5': 184.0,
        '_risk_atr14': 12.0, '_交易日漲停價': 229.0, '_交易日跌停價': 188.0,
        '_daytrade_data_time': '2026/12/30 09:20:00',
        '_daytrade_close': 215.5,
        '_daytrade_or_high': 224.0, '_daytrade_or_low': 216.0,
        '_daytrade_vwap': 223.68, '_daytrade_session_low': 215.5,
        '_daytrade_volume_ratio': 1.17, '_daytrade_recent_volume_ratio': 1.3038,
        '_daytrade_confirmation': '空頭', '_daytrade_adaptive': True,
        '_daytrade_guard_ready': True, '_stock_market_bias': '盤整',
    }
    res = ns['calculate_daytrade_filter_result'](row_6416, '空頭', {}, [], True, True)
    assert res['eligible'] is False
    assert res['preview_only'] is True
    assert '逆日 5 日線延伸逾 5%' in res['rule']

    plan = ns['build_guarded_stock_trade_plan'](row_6416, '空頭', True, res)
    assert plan['tracking_only'] is True
    assert plan['summary'].startswith('候選｜')
    assert not ns['has_trade_prediction_signal'](plan['summary'])

    frame = pd.DataFrame([{
        '代號': '6416', '契約鍵': '6416', '資料狀態': '🟢 即時',
        '進出場預判': plan['summary'], '_預判僅追蹤': True, '_預判階段': 'candidate',
    }])
    ns['apply_model_protection'](frame, True, '當沖', 'stock')
    ns['display_trade_plan_levels'](frame, '進出場預判', hints=True)
    assert '待進場' not in frame.at[0, '進出場預判']
    assert frame.at[0, '_預判階段'] != 'plan'
    assert not ns['has_trade_prediction_signal'](frame.at[0, '進出場預判'], frame.iloc[0])

    # record_model_table (auto off) must exclude _預判僅追蹤 / 候選 / 待突破 / 待跌破 rows.
    removed = []
    ns.update(
        get_intraday_background=lambda: SimpleNamespace(remove=lambda r: removed.append(r)),
        check_shioaji_connection=lambda api: True,
        intraday_auto_settings=lambda room: (False, 5, None, None),
    )
    excluded_df = pd.DataFrame([
        {'代號': '6416', '進出場預判': '候選｜開盤區間替代｜進 215.5｜停 223.5｜目 203.5｜RR 1.50｜保 —', '_預判僅追蹤': True},
        {'代號': '6417', '進出場預判': '待突破｜進 100｜停 98｜目 104', '_預判僅追蹤': False},
        {'代號': '6418', '進出場預判': '待跌破｜進 100｜停 102｜目 96', '_預判僅追蹤': False},
    ])
    ns['record_model_table']('stock', excluded_df, True, '當沖')
    assert removed == ['stock_model']

