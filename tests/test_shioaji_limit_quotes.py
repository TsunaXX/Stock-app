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
    state = _make_state()
    state['model_tick_buffers']['6690'] = deque(maxlen=100)
    ns = _load_app_symbols(
        '_stream_number', '_stream_datetime', '_stream_contract_codes',
        '_stream_payload', '_stream_store_snapshot',
    )
    ns['_stream_state'] = lambda api: state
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
