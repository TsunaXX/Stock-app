"""Unit and wiring tests for stock-linked futures alignment, stale price protection,
stream subscription shrinking, and futures_strategy_editor_revision initialization.
"""
import ast
from datetime import date, datetime, time as dt_time, timedelta
import math
from pathlib import Path
import re
import threading
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_PATH = ROOT / 'app.py'


def _load_app_tree():
    source = APP_PATH.read_text(encoding='utf-8')
    return source, ast.parse(source, filename=str(APP_PATH))


def _func_node(tree, name):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f'Function {name} not found in {APP_PATH}')


def _exec_funcs(tree, names, env):
    nodes = [_func_node(tree, name) for name in names]
    mod = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    exec(compile(mod, str(APP_PATH), 'exec'), env)
    return env


def test_shared_futures_display_columns_match_all_modes():
    _, tree = _load_app_tree()
    ns = _exec_funcs(tree, ['_get_futures_display_columns'], {})
    get_cols = ns['_get_futures_display_columns']

    expected_compact = [
        '忽略', '期貨代碼', '契約月份', '契約規格', '名稱', '收盤價', '漲跌幅', '方向',
        '進出場點位', '支撐壓力', '訊號狀態', '信心分', '信心判讀', '市場一致',
        '資料狀態', '可交易性', '交易時段', '當日成交口數', '未平倉量', '量倉比',
        '到期提醒', '所需保證金',
    ]
    expected_full = [
        '忽略', '期貨代碼', '契約月份', '契約規格', '名稱', '收盤價', '漲跌幅', '方向',
        '進出場點位', '支撐壓力', '觸發條件', '訊號狀態', '信心分', '信心判讀',
        '當日漲停價', '當日跌停價',
        '可交易性', '資料狀態', '市場一致', '買賣價差', '量倉比', '到期提醒',
        '交易時段', '當日成交口數', '未平倉量', '所需保證金', '維持保證金',
    ]
    expected_basic = [
        '忽略', '期貨代碼', '契約月份', '契約規格', '名稱', '收盤價', '漲跌幅', '方向',
        '進出場點位', '支撐壓力', '觸發條件', '當日漲停價', '當日跌停價',
        '交易時段', '當日成交口數', '未平倉量', '所需保證金', '維持保證金',
    ]

    for enhanced in (True, False):
        for compact in (True, False):
            for in_window in (False, True):
                for include_ignore in (True, False):
                    base = (expected_compact if compact else expected_full) if enhanced else expected_basic
                    expected = list(base)
                    if in_window:
                        expected.insert(3, '_leg_role')
                        expected.insert(8, '近遠月價差')
                    if not include_ignore:
                        expected = [c for c in expected if c != '忽略']
                    actual = get_cols(
                        enhanced_layer=enhanced,
                        compact_table=compact,
                        in_settlement_window=in_window,
                        include_ignore=include_ignore,
                    )
                    assert actual == expected


def test_shared_futures_column_config_and_wiring():
    source, tree = _load_app_tree()

    def _col(kind):
        def factory(*args, **kwargs):
            return {'kind': kind, 'args': args, 'kwargs': kwargs}
        return factory

    fake_st = SimpleNamespace(
        column_config=SimpleNamespace(
            CheckboxColumn=_col('checkbox'),
            TextColumn=_col('text'),
            NumberColumn=_col('number'),
            ProgressColumn=_col('progress'),
        )
    )
    ns = _exec_funcs(
        tree,
        ['_build_futures_column_config'],
        {
            'st': fake_st,
            'pd': SimpleNamespace(DataFrame=dict),
            '_content_column_width': lambda values, minimum, maximum=520, full_content=False: minimum,
        },
    )
    cfg_with = ns['_build_futures_column_config'](None, include_ignore=True)
    cfg_without = ns['_build_futures_column_config'](None, include_ignore=False)
    assert '忽略' in cfg_with and '忽略' not in cfg_without
    expected_keys = {
        '忽略', '期貨代碼', '契約月份', '_leg_role', '契約規格', '名稱',
        '交易時段', '當日成交口數', '未平倉量', '方向', '近遠月價差',
        '支撐壓力', '進出場點位', '觸發條件', '當日漲停價', '當日跌停價',
        '收盤價', '漲跌幅', '所需保證金', '維持保證金', '訊號狀態',
        '信心分', '信心判讀', '可交易性', '資料狀態', '市場一致',
        '買賣價差', '量倉比', '到期提醒',
    }
    assert set(cfg_with) == expected_keys
    assert set(cfg_without) == expected_keys - {'忽略'}
    for helped in ('交易時段', '量倉比', '觸發條件', '買賣價差', '可交易性', '資料狀態', '市場一致', '到期提醒'):
        assert cfg_with[helped]['kwargs'].get('help')
    assert cfg_with['維持保證金']['kwargs'].get('format') == '%,.0f'

    sec_src = ast.get_source_segment(source, _func_node(tree, 'render_stock_pool_futures_section'))
    assert '_get_futures_display_columns(' in sec_src
    assert '_build_futures_column_config(view_df, include_ignore=False)' in sec_src
    assert 'include_ignore=False' in sec_src
    assert 'extra_compact' not in sec_src and 'extra_full' not in sec_src

    room_src = ast.get_source_segment(source, _func_node(tree, 'render_futures_strategy_room'))
    assert '_get_futures_display_columns(' in room_src
    assert 'def futures_column_config(frame=None, include_ignore=True):' in room_src
    assert 'return _build_futures_column_config(frame, include_ignore=include_ignore)' in room_src
    assert '_build_futures_column_config(independent_display, include_ignore=False)' in room_src
    assert 'stock_strategy_compact_table' in source
    assert '_stock_strategy_compact_table_value' in source
    assert 'compact_table=stock_compact_table' in source


def _make_stdlib_pd_pytz():
    class _FakeTimestamp:
        def __init__(self, value):
            if value is None or value == '':
                raise ValueError('empty')
            if isinstance(value, _FakeTimestamp):
                self._dt = value._dt
                self.tzinfo = value.tzinfo
                return
            if isinstance(value, datetime):
                self._dt = value
                self.tzinfo = value.tzinfo
                return
            if isinstance(value, date):
                self._dt = datetime(value.year, value.month, value.day)
                self.tzinfo = None
                return
            text = str(value).strip().replace('/', '-')
            self._dt = datetime.fromisoformat(text)
            self.tzinfo = self._dt.tzinfo

        def tz_convert(self, tz):
            return _FakeTimestamp(self._dt.replace(tzinfo=None))

        def tz_localize(self, tz):
            return _FakeTimestamp(self._dt.replace(tzinfo=None))

        def to_pydatetime(self):
            return self._dt

        def date(self):
            return self._dt.date()

    fake_pd = SimpleNamespace(
        Timestamp=_FakeTimestamp,
        isna=lambda v: v is None or (isinstance(v, float) and math.isnan(v)),
    )
    fake_pytz = SimpleNamespace(timezone=lambda name: None)
    return fake_pd, fake_pytz


def test_futures_quote_freshness_boundaries_stdlib():
    _, tree = _load_app_tree()
    fake_pd, fake_pytz = _make_stdlib_pd_pytz()
    ns = _exec_funcs(
        tree,
        ['_parse_futures_date', '_is_futures_quote_fresh_for_row'],
        {
            'pd': fake_pd,
            'pytz': fake_pytz,
            'math': math,
            're': re,
            'date': date,
            'datetime': datetime,
            'dt_time': dt_time,
            'timedelta': timedelta,
            'is_market_closed_func': lambda d: d.weekday() >= 5,
            'is_futures_night_session_product': lambda root: str(root).upper() in {'TX', 'CDF', 'QFF'},
        },
    )
    fresh = ns['_is_futures_quote_fresh_for_row']

    # Mini Nan Ya PCB futures (day-session-only): official close 494 on 2026/12/30 already published.
    # Intraday cached quote 498.5 at 2026/12/30 11:30 or prior day quote MUST NOT overwrite official 494.
    after_close_wed = datetime(2026, 12, 30, 16, 0, 0)
    assert fresh('2026/12/30 11:30:00', official_date='2026/12/30', session_label='日盤', root='UUF', now_tw=after_close_wed) is False
    assert fresh('2026/12/30 13:45:00', official_date='2026/12/30', session_label='日盤', root='UUF', now_tw=after_close_wed) is False
    assert fresh('2026/12/29 13:45:00', official_date='2026/12/30', session_label='日盤', root='UUF', now_tw=after_close_wed) is False
    assert fresh('2026/12/30 15:30:00', official_date='2026/12/30', session_label='日盤', root='UUF', now_tw=after_close_wed) is False

    # Official still on 2026/12/29 while today (2026/12/30) intraday/close quote arrives -> fresh!
    assert fresh('2026/12/30 10:15:00', official_date='2026/12/29', session_label='日盤', root='UUF', now_tw=datetime(2026, 12, 30, 10, 16, 0)) is True
    assert fresh('2026/12/30 13:45:00', official_date='2026/12/29', session_label='日盤', root='UUF', now_tw=after_close_wed) is True
    # Pre-open timestamp (<08:45) must be rejected for day-session-only product.
    assert fresh('2026/12/30 08:30:00', official_date='2026/12/29', session_label='日盤', root='UUF', now_tw=datetime(2026, 12, 30, 8, 31, 0)) is False
    # Prior-day quote on older official date (official 12/28, quote 12/29, now 12/30 intraday) -> stale!
    assert fresh('2026/12/29 13:45:00', official_date='2026/12/28', session_label='日盤', root='UUF', now_tw=datetime(2026, 12, 30, 10, 0, 0)) is False
    # Weekend after Friday session with official still Thursday -> Friday close accepted.
    assert fresh('2026/12/25 13:45:00', official_date='2026/12/24', session_label='日盤', root='UUF', now_tw=datetime(2026, 12, 26, 10, 0, 0)) is True

    # Night-session product (CDF / TX):
    # Official 2026/12/30 already published -> 12/30 day-session quote rejected, 12/30 15:30 night quote (trade day 12/31) accepted!
    assert fresh('2026/12/30 13:45:00', official_date='2026/12/30', session_label='日盤+夜盤', root='CDF', now_tw=after_close_wed) is False
    assert fresh('2026/12/30 15:30:00', official_date='2026/12/30', session_label='日盤+夜盤', root='CDF', now_tw=after_close_wed) is True
    # Official still 2026/12/29 after 15:00 on 12/30 -> 12/30 day-session quote accepted.
    assert fresh('2026/12/30 13:45:00', official_date='2026/12/29', session_label='日盤+夜盤', root='CDF', now_tw=after_close_wed) is True
    # Midnight rollover (2026/12/31 01:00) with official 12/30 -> accepted!
    assert fresh('2026/12/31 00:55:00', official_date='2026/12/30', session_label='日盤+夜盤', root='TX', now_tw=datetime(2026, 12, 31, 1, 0, 0)) is True

    # Invalid / missing / future (>300s) timestamps are rejected.
    assert fresh(None, official_date='2026/12/29', session_label='日盤', root='UUF', now_tw=after_close_wed) is False
    assert fresh('—', official_date='2026/12/29', session_label='日盤', root='UUF', now_tw=after_close_wed) is False
    assert fresh('2026/12/30 16:10:00', official_date='2026/12/29', session_label='日盤', root='UUF', now_tw=after_close_wed) is False

    # Fallback without official_date: rejects previous day, accepts same day.
    assert fresh('2026/12/29 13:45:00', official_date=None, session_label='日盤', root='UUF', now_tw=after_close_wed) is False
    assert fresh('2026/12/30 13:45:00', official_date=None, session_label='日盤', root='UUF', now_tw=after_close_wed) is True


def test_get_stream_quotes_refreshes_cross_day_and_post_close_quotes():
    _, tree = _load_app_tree()
    clock = [datetime(2026, 12, 30, 14, 15, 0)]
    state = {
        'lock': threading.RLock(),
        'quotes': {},
        'aliases': {},
        'subscriptions': {},
        'snapshot_retry_after': {},
    }

    def fake_store(api, contract, snap):
        entry = {
            'code': snap.code,
            'close': snap.close,
            'total_volume': snap.total_volume,
            'updated_at': clock[0],
            'snapshot_ts': snap.snapshot_ts,
            'source': 'snapshot_seed',
        }
        state['quotes'][snap.code] = dict(entry)
        return SimpleNamespace(**entry)

    fake_pd, fake_pytz = _make_stdlib_pd_pytz()
    fake_pd.Series = tuple
    ns = _exec_funcs(
        tree,
        ['_stream_contract_codes', '_stream_number', '_stream_datetime', '_stream_quote_for_contract', 'get_stream_quotes'],
        {
            'pd': fake_pd,
            'np': SimpleNamespace(ndarray=tuple, isfinite=math.isfinite),
            'math': math,
            'SimpleNamespace': SimpleNamespace,
            'datetime': SimpleNamespace(now=lambda tz=None: clock[0]),
            'pytz': fake_pytz,
            'dt_time': dt_time,
            'time': SimpleNamespace(monotonic=lambda: clock[0].timestamp()),
            '_stream_state': lambda api: state,
            '_stream_store_snapshot': fake_store,
            '_is_contract_stream_session': lambda c, now: False,  # Market is closed!
            'ensure_market_stream_subscription': lambda *a: (_ for _ in ()).throw(AssertionError('subscribe must not run')),
        },
    )

    contract = SimpleNamespace(code='UUFA7', security_type='FUT', delivery_month='202701')
    calls = []

    def snapshots(batch):
        calls.append([c.code for c in batch])
        return [SimpleNamespace(code='UUFA7', close=494.0, total_volume=100, snapshot_ts=datetime(2026, 12, 30, 13, 45, 0))]

    api = SimpleNamespace(snapshots=snapshots)

    # Case 1: previous-day stale quote triggers snapshot fallback even while market is closed.
    state['quotes']['UUFA7'] = {
        'code': 'UUFA7', 'close': 498.5, 'total_volume': 80,
        'updated_at': datetime(2026, 12, 29, 13, 45, 0), 'source': 'stream',
    }
    res1 = ns['get_stream_quotes'](api, [contract], snapshot_fallback=True, subscribe=False)
    assert calls == [['UUFA7']]
    assert res1[0].close == 494.0

    # Throttled within 30s -> no extra snapshot call.
    ns['get_stream_quotes'](api, [contract], snapshot_fallback=True, subscribe=False)
    assert len(calls) == 1

    # Case 2: same-day pre-close stream quote (11:30) checked at 14:15 triggers snapshot fallback
    # and returns seed_quote (494.0) because snapshot_ts (13:45) > cached updated_at (11:30).
    state['snapshot_retry_after'].clear()
    state['quotes']['UUFA7'] = {
        'code': 'UUFA7', 'close': 498.5, 'total_volume': 100,
        'updated_at': datetime(2026, 12, 30, 11, 30, 0), 'source': 'stream',
    }
    def fake_store_preserve(api, contract, snap):
        # Simulate real _stream_store_snapshot preserving same-day stream quote in state['quotes']
        return SimpleNamespace(
            code=snap.code, close=snap.close, total_volume=snap.total_volume,
            updated_at=clock[0], snapshot_ts=snap.snapshot_ts, source='snapshot_seed',
        )
    ns['_stream_store_snapshot'] = fake_store_preserve
    res2 = ns['get_stream_quotes'](api, [contract], snapshot_fallback=True, subscribe=False)
    assert len(calls) == 2
    assert res2[0].close == 494.0 and res2[0].source == 'snapshot_seed'

    # Case 3: post-close quote at 13:50 checked at 14:15 while closed -> no unnecessary fallback.
    state['snapshot_retry_after'].clear()
    state['quotes']['UUFA7'] = {
        'code': 'UUFA7', 'close': 494.0, 'total_volume': 100,
        'updated_at': datetime(2026, 12, 30, 13, 50, 0), 'source': 'stream',
    }
    res3 = ns['get_stream_quotes'](api, [contract], snapshot_fallback=True, subscribe=False)
    assert len(calls) == 2
    assert res3[0].close == 494.0


def test_futures_room_cache_clearing_and_stream_wiring():
    source, tree = _load_app_tree()
    room_src = ast.get_source_segment(source, _func_node(tree, 'render_futures_strategy_room'))
    assert 'official_date_changed = bool(' in room_src
    assert 'st.session_state.futures_strategy_live_cache = {}' in room_src
    assert 'st.session_state.futures_strategy_live_time = None' in room_src
    assert 'st.session_state.futures_strategy_rank_cache = {}' in room_src
    assert 'st.session_state.futures_strategy_rank_time = None' in room_src
    assert 'stale_cache_pruned' in room_src
    assert '_is_futures_quote_fresh_for_row(' in room_src
    assert "stream_room='futures_independent'" in room_src
    assert "_prune_futures_scope_to_rows(st.session_state.sj_api, display_rows, 'futures')" in room_src
    assert "_prune_futures_scope_to_rows(st.session_state.sj_api, independent_rows, 'futures_independent')" in room_src
    assert "sync_strategy_stream_scope(st.session_state.sj_api, [], 'futures_settlement_far')" in room_src
    assert "sync_strategy_stream_scope(st.session_state.sj_api, [], 'futures_indep_settlement_far')" in room_src

    # Verify full-universe ranking and kbars reads never subscribe to streaming.
    univ_src = ast.get_source_segment(source, _func_node(tree, 'update_futures_universe_live'))
    assert 'snapshot_fallback=True, subscribe=False' in univ_src
    kbar_src = ast.get_source_segment(source, _func_node(tree, 'fetch_futures_contract_kbars'))
    assert 'snapshot_fallback=False, subscribe=False' in kbar_src

    # Verify manual/auto update_futures_live_rows converges scope unconditionally.
    live_src = ast.get_source_segment(source, _func_node(tree, 'update_futures_live_rows'))
    assert 'sync_fn(api, [contract for _, contract in resolved], stream_room)' in live_src
    assert 'subscribe=False' in live_src

    # Verify tab-leave cleanup clears direct, worker, settlement, and stock_linked_futures scopes.
    assert "('stock', 'stock_independent', 'stock_linked_futures')" in source
    assert "('futures', 'futures_independent')" in source
    assert "extra_scopes=('futures_settlement_far', 'futures_indep_settlement_far')" in source


def test_prune_and_clear_strategy_room_stream_scopes():
    _, tree = _load_app_tree()
    worker = SimpleNamespace(tag='w')
    wid = id(worker)
    state = {
        'lock': threading.RLock(),
        'strategy_stream_scopes': {
            'futures': {'CDFA7', 'UUFA7'},
            f'futures_{wid}': {'CDFA7'},
            f'futures_model_{wid}': {'TXFA7'},
            'futures_999999': {'OLD1'},
            'futures_independent_888888': {'INDEP1'},
            'futures_settlement_far': {'CDFB7'},
            'futures_indep_settlement_far': {'TXFB7'},
            'model_futures_held_t1_123': {'HELD1'},
            'index': {'TMFA7'},
            'options': {'OPT1'},
        },
        'strategy_owned_subscriptions': {},
    }
    stopped = []
    synced = []
    session = {
        '_fut_quote_keys_futures_settlement_far': {'CDF:202702'},
        '_fut_quote_keys_futures_indep_settlement_far': {'TX:202702'},
    }
    ns = _exec_funcs(
        tree,
        ['_prune_futures_scope_to_rows', '_clear_strategy_room_stream_scopes'],
        {
            're': re,
            'pd': SimpleNamespace(DataFrame=dict),
            '_stream_state': lambda api: state,
            'stop_intraday_background': lambda room: stopped.append(room),
            'sync_strategy_stream_scope': lambda api, contracts, room: synced.append((room, [c.code for c in contracts])),
            'st': SimpleNamespace(session_state=session),
        },
    )

    # Clear futures scopes: must NOT touch model_futures_held_*, futures_independent_*, index, or options.
    ns['_clear_strategy_room_stream_scopes'](
        object(), ('futures',),
        extra_scopes=('futures_settlement_far', 'futures_indep_settlement_far'),
        worker=worker,
    )
    cleared_rooms = [room for room, contracts in synced if contracts == []]
    assert stopped == ['futures']
    assert 'futures' in cleared_rooms
    assert f'futures_{wid}' in cleared_rooms
    assert f'futures_model_{wid}' in cleared_rooms
    assert 'futures_999999' in cleared_rooms
    assert 'futures_settlement_far' in cleared_rooms
    assert 'futures_indep_settlement_far' in cleared_rooms
    assert 'futures_independent_888888' not in cleared_rooms
    assert 'model_futures_held_t1_123' not in cleared_rooms
    assert 'index' not in cleared_rooms
    assert 'options' not in cleared_rooms
    assert '_fut_quote_keys_futures_settlement_far' not in session
    assert '_fut_quote_keys_futures_indep_settlement_far' not in session

    # Prune skips unowned scopes so rendering never creates new subscriptions.
    synced.clear()
    ns['_prune_futures_scope_to_rows'](object(), None, 'unowned_room')
    assert synced == []


def test_render_futures_quick_add_handles_missing_editor_revision():
    source, tree = _load_app_tree()
    assert "if 'futures_strategy_editor_revision' not in st.session_state:\n    st.session_state.futures_strategy_editor_revision = 0" in source

    # Intentionally omit futures_strategy_editor_revision, manual, and ignored.
    session = {
        'futures_strategy_live_cache': {'CDF:202701': {'收盤價': 1000}, 'TX:202701': {'收盤價': 22000}},
        'futures_strategy_rank_cache': {'CDF:202701': {'當日成交口數': 500}},
    }
    captured = {}

    class _Ctx:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_st = SimpleNamespace(
        session_state=session,
        markdown=lambda *a, **k: None,
        caption=lambda *a, **k: None,
        multiselect=lambda *a, **k: captured.update(k),
    )
    ns = _exec_funcs(tree, ['render_futures_quick_add'], {'st': fake_st})

    class _Universe:
        def iterrows(self):
            return iter([(0, {'契約鍵': 'CDF:202701', '期貨代碼': 'CDF', '契約月份': '202701', '名稱': '台積電期', '當日成交口數': 100})])

    persisted = []
    # Seed manual selection removal scenario via callback
    ns['render_futures_quick_add'](_Universe(), _Ctx(), lambda **kw: persisted.append(kw))
    assert session['futures_strategy_editor_revision'] == 0
    session['futures_strategy_manual'] = ['CDF:202701']
    session['futures_quick_add'] = []
    del session['futures_strategy_editor_revision']
    del session['futures_strategy_ignored']
    captured['on_change']()
    assert session['futures_strategy_editor_revision'] == 1
    assert session['futures_strategy_manual'] == []
    assert session['futures_strategy_ignored'] == set()
    assert 'CDF:202701' not in session['futures_strategy_live_cache']
    assert 'CDF:202701' not in session['futures_strategy_rank_cache']
    assert 'TX:202701' in session['futures_strategy_live_cache']
    assert persisted == [{'sync_cloud': False}]


def test_update_futures_universe_live_no_subscribe_and_skips_stale():
    pd = pytest.importorskip('pandas')
    pytz = pytest.importorskip('pytz')
    from test_core_calculations import load_app_symbols

    ns = load_app_symbols(
        'update_futures_universe_live', 'filter_active_futures_rows', 'is_futures_contract_settled',
        'adjust_to_next_market_day', 'futures_expiry_date', 'FUTURES_STANDARD_SETTLEMENT_TYPES',
        'FUTURES_STANDARD_SETTLEMENT_ROOTS', 'FUTURES_SETTLEMENT_CUTOFF',
        '_normalize_futures_taipei_datetime', 'expected_shioaji_futures_code',
        'shioaji_futures_root_candidates', 'SHIOAJI_FUTURES_ROOT_ALIASES', 'FUTURES_MONTH_CODE',
        '_safe_number', 'snapshot_change_rate', '_stream_datetime',
        '_parse_futures_date', '_is_futures_quote_fresh_for_row', 'is_futures_night_session_product',
        'TAIFEX_NIGHT_SESSION_ROOTS', 'get_futures_trading_date',
    )
    now_tw = datetime.now(pytz.timezone('Asia/Taipei'))
    prev_day = now_tw.date() - timedelta(days=1)
    while prev_day.weekday() >= 5:
        prev_day -= timedelta(days=1)
    prev_str = prev_day.strftime('%Y/%m/%d')

    c_fresh = SimpleNamespace(code='TXFA7')
    c_stale = SimpleNamespace(code='UUFA7')
    ns.update(
        is_market_closed_func=lambda d: d.weekday() >= 5,
        filter_active_futures_rows=lambda r: (r.copy(), []),
        _list_shioaji_futures_contracts=lambda api: [c_fresh, c_stale],
        _is_actual_futures_contract=lambda c: True,
        _contract_delivery_month=lambda c: '202701',
    )
    calls = []
    fresh_ts = now_tw.replace(tzinfo=None)
    stale_ts = datetime(prev_day.year, prev_day.month, prev_day.day, 11, 30, 0)

    def fake_get_stream(api, contracts, snapshot_fallback=True, subscribe=True):
        calls.append((snapshot_fallback, subscribe, [c.code for c in contracts]))
        return [
            SimpleNamespace(code='TXFA7', close=23050.0, total_volume=5000, snapshot_ts=fresh_ts, updated_at=fresh_ts),
            SimpleNamespace(code='UUFA7', close=498.5, total_volume=999, snapshot_ts=stale_ts, updated_at=now_tw.replace(tzinfo=None)),
        ]

    ns['get_stream_quotes'] = fake_get_stream
    rows = pd.DataFrame([
        {'契約鍵': 'TX:202701', '期貨代碼': 'TX', '契約月份': '202701', '月份順位': 0, '商品類型': '指數', '交易時段': '日盤+夜盤', '資料日期': prev_str, '開盤價': 23000.0, '當日高': 23100.0, '當日低': 22950.0, '收盤價': 23000.0, '漲跌幅': 0.0, '當日成交口數': 4000},
        {'契約鍵': 'UUF:202701', '期貨代碼': 'UUF', '契約月份': '202701', '月份順位': 0, '商品類型': '股票', '交易時段': '日盤', '資料日期': prev_str, '開盤價': 494.0, '當日高': 496.0, '當日低': 492.0, '收盤價': 494.0, '漲跌幅': 0.0, '當日成交口數': 100},
    ])
    updated, count = ns['update_futures_universe_live'](rows, object())
    assert calls and calls[0][0] is True and calls[0][1] is False
    assert count == 1
    assert float(updated.loc[updated['期貨代碼'] == 'UUF', '收盤價'].iloc[0]) == 494.0
    assert float(updated.loc[updated['期貨代碼'] == 'TX', '收盤價'].iloc[0]) == 23050.0
    assert updated.loc[updated['期貨代碼'] == 'TX', '報價時間'].iloc[0] == fresh_ts.strftime('%Y/%m/%d %H:%M:%S')


def test_update_futures_live_rows_syncs_scope_on_manual_and_guards_stale():
    pd = pytest.importorskip('pandas')
    pytz = pytest.importorskip('pytz')
    from test_core_calculations import load_app_symbols

    ns = load_app_symbols(
        'update_futures_live_rows', 'shioaji_contract_limits', '_safe_number', '_stream_datetime',
        'snapshot_change_rate', 'fresh_strategy_stream_quote', 'set_futures_row_values',
        'parse_trade_plan_numbers', '_parse_futures_date', '_is_futures_quote_fresh_for_row',
        'is_futures_night_session_product', 'TAIFEX_NIGHT_SESSION_ROOTS', 'get_futures_trading_date',
    )
    now_tw = datetime.now(pytz.timezone('Asia/Taipei'))
    prev_day = now_tw.date() - timedelta(days=1)
    while prev_day.weekday() >= 5:
        prev_day -= timedelta(days=1)
    prev_str = prev_day.strftime('%Y/%m/%d')

    synced = []
    quote_calls = []
    c_uuf = SimpleNamespace(code='UUFA7')
    ns.update(
        is_market_closed_func=lambda d: d.weekday() >= 5,
        filter_active_futures_rows=lambda r: (r.copy(), []),
        resolve_shioaji_futures_contract=lambda api, root, month: c_uuf,
        sync_strategy_stream_scope=lambda api, contracts, room: synced.append((room, [c.code for c in contracts])),
        get_stream_quotes=lambda api, contracts, snapshot_fallback=True, subscribe=True: (
            quote_calls.append((snapshot_fallback, subscribe)) or [
                SimpleNamespace(
                    code='UUFA7', close=498.5, open=495.0, high=499.0, low=494.0,
                    total_volume=100, change_price=4.5,
                    snapshot_ts=datetime(prev_day.year, prev_day.month, prev_day.day, 11, 30, 0),
                    updated_at=now_tw.replace(tzinfo=None),
                )
            ]
        ),
        get_futures_tick_size=lambda *a: 0.5,
        round_futures_price=lambda price, *a: price,
        get_strategy_intraday_history=lambda *a, **k: pd.DataFrame(),
        calculate_futures_strategy_levels=lambda *a, **k: {'方向': '偏多', '進出場點位': '等待'},
    )
    rows = pd.DataFrame([{
        '契約鍵': 'UUF:202701', '期貨代碼': 'UUF', '契約月份': '202701', '商品類型': '股票',
        '交易時段': '日盤', '資料日期': prev_str, '收盤價': 494.0, '開盤價': 494.0,
        '當日高': 496.0, '當日低': 492.0, '當日成交口數': 80,
        '原始保證金率': 13.5, '維持保證金率': 10.35, '乘數': 100.0,
    }])
    updated, count = ns['update_futures_live_rows'](rows, object(), '當沖', '自動', include_analysis=True, stream_only=False, stream_room='futures_independent')
    assert synced == [('futures_independent', ['UUFA7'])]
    assert quote_calls == [(True, False)]
    assert count == 0
    assert updated.iloc[0]['收盤價'] == 494.0

    # Empty rows clear the scope even when stream_only=False.
    synced.clear()
    ns['update_futures_live_rows'](rows.iloc[0:0], object(), '當沖', '自動', stream_only=False, stream_room='futures_independent')
    assert synced == [('futures_independent', [])]


def test_collect_futures_quote_map_empty_clears_scope_and_bypasses_throttle_on_change():
    pd = pytest.importorskip('pandas')
    pytz = pytest.importorskip('pytz')
    from test_core_calculations import load_app_symbols

    ns = load_app_symbols(
        '_collect_futures_quote_map', '_safe_number', '_stream_datetime', '_stream_contract_codes',
        '_parse_futures_date', '_is_futures_quote_fresh_for_row',
        'is_futures_night_session_product', 'TAIFEX_NIGHT_SESSION_ROOTS', 'get_futures_trading_date',
    )
    now_tw = datetime.now(pytz.timezone('Asia/Taipei'))
    prev_day = now_tw.date() - timedelta(days=1)
    while prev_day.weekday() >= 5:
        prev_day -= timedelta(days=1)
    prev_str = prev_day.strftime('%Y/%m/%d')

    session = {
        'sj_api': object(),
        'sj_logged_in': True,
        'futures_strategy_live_cache': {
            'UUF:202701': {'收盤價': 498.5, '報價時間': f'{prev_str} 11:30:00'},
        },
    }
    synced = []
    qcalls = []
    ns.update(
        is_market_closed_func=lambda d: d.weekday() >= 5,
        st=SimpleNamespace(session_state=session),
        check_shioaji_connection=lambda api: True,
        resolve_shioaji_futures_contract=lambda api, root, month: SimpleNamespace(code=f'{root}A7'),
        sync_strategy_stream_scope=lambda api, contracts, scope: synced.append((scope, [c.code for c in contracts])),
        get_stream_quotes=lambda api, contracts, snapshot_fallback=False, subscribe=True: (
            qcalls.append((snapshot_fallback, subscribe, [c.code for c in contracts])) or [None] * len(contracts)
        ),
        fresh_strategy_stream_quote=lambda snap: False,
    )
    universe = pd.DataFrame([
        {'契約鍵': 'UUF:202701', '期貨代碼': 'UUF', '契約月份': '202701', '交易時段': '日盤', '資料日期': prev_str},
        {'契約鍵': 'CDF:202701', '期貨代碼': 'CDF', '契約月份': '202701', '交易時段': '日盤+夜盤', '資料日期': prev_str},
    ])

    qmap1 = ns['_collect_futures_quote_map'](universe, {'UUF:202701', 'CDF:202701'}, throttle_seconds=60.0, scope='stock_linked_futures')
    assert 'UUF:202701' not in qmap1  # Stale cache entry filtered out.
    assert synced[-1] == ('stock_linked_futures', ['UUFA7', 'CDFA7'])
    assert qcalls[-1][0] is False and qcalls[-1][1] is False

    # Changing target_keys bypasses the 60s throttle to unsubscribe removed contracts immediately.
    ns['_collect_futures_quote_map'](universe, {'CDF:202701'}, throttle_seconds=60.0, scope='stock_linked_futures')
    assert synced[-1] == ('stock_linked_futures', ['CDFA7'])

    # Empty target_keys clears the scope immediately.
    ns['_collect_futures_quote_map'](universe, set(), throttle_seconds=60.0, scope='stock_linked_futures')
    assert synced[-1] == ('stock_linked_futures', [])


def test_taifex_openapi_helper_clean_headers_and_cffi_fallback(monkeypatch):
    import gzip
    import json
    import sys
    import time as time_mod
    import requests

    source, tree = _load_app_tree()
    univ_src = ast.get_source_segment(source, _func_node(tree, 'fetch_futures_strategy_universe'))
    assert 'tpex.org.tw' not in univ_src
    assert 'openapi.taifex.com.tw' in univ_src

    ns = {'requests': requests, 'time': time_mod, 'json': json}
    _exec_funcs(tree, ['_load_taifex_openapi_snapshot', '_fetch_taifex_openapi_json'], ns)
    seen_headers = []

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.encoding = None

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(f'HTTP {self.status_code}')

        def json(self):
            return self._payload

    def fail_requests_get(url, headers=None, params=None, timeout=None):
        seen_headers.append(dict(headers or {}))
        return FakeResp(403, [])

    cffi_calls = []
    fake_cffi_requests = SimpleNamespace(
        get=lambda url, headers=None, impersonate=None, timeout=None: (
            cffi_calls.append((url, impersonate, dict(headers or {})))
            or FakeResp(200, [{'Contract': 'TX', 'InitialMargin': '701000'}])
        )
    )
    monkeypatch.setattr(ns['requests'], 'get', fail_requests_get)
    monkeypatch.setattr(ns['time'], 'sleep', lambda _s: None)
    monkeypatch.setitem(sys.modules, 'curl_cffi', SimpleNamespace(requests=fake_cffi_requests))

    status_cffi = {}
    data = ns['_fetch_taifex_openapi_json']('IndexFuturesAndOptionsMargining', status_out=status_cffi)
    assert data == [{'Contract': 'TX', 'InitialMargin': '701000'}]
    assert status_cffi.get('source') == 'live_cffi'
    assert len(seen_headers) == 2
    assert all('openapi.taifex.com.tw' in h.get('Referer', '') for h in seen_headers)
    assert all('tpex.org.tw' not in h.get('Referer', '') for h in seen_headers)
    assert len(cffi_calls) == 1 and cffi_calls[0][1] == 'chrome'
    assert 'User-Agent' not in cffi_calls[0][2]
    assert 'If-Modified-Since' not in cffi_calls[0][2]

    # When both requests and curl_cffi return HTTP 403, fall back to bundled official snapshot.
    blocked_cffi = SimpleNamespace(
        get=lambda url, headers=None, impersonate=None, timeout=None: FakeResp(403, [])
    )
    monkeypatch.setitem(sys.modules, 'curl_cffi', SimpleNamespace(requests=blocked_cffi))
    status_snap = {}
    snap_data = ns['_fetch_taifex_openapi_json']('IndexFuturesAndOptionsMargining', status_out=status_snap)
    assert isinstance(snap_data, list) and len(snap_data) > 0
    assert status_snap.get('source') == 'snapshot'
    assert status_snap.get('fetched_at')
    assert 'HTTP 403' in status_snap.get('live_error', '')

    # Validate bundled snapshot integrity for all 4 required endpoints.
    snap_path = ROOT / 'data' / 'taifex_openapi_snapshot.json.gz'
    assert snap_path.exists()
    with gzip.open(snap_path, 'rt', encoding='utf-8') as fh:
        envelope = json.load(fh)
    assert envelope.get('fetched_at')
    endpoints = envelope.get('endpoints') or {}
    for ep in (
        'SingleStockFuturesMargining',
        'SingleStockFuturesETFMargining',
        'IndexFuturesAndOptionsMargining',
        'DailyMarketReportFut',
    ):
        assert isinstance(endpoints.get(ep), list) and len(endpoints[ep]) > 0


def test_taifex_proxy_url_caching_format_and_log_fixes(monkeypatch):
    import json
    import time as time_mod
    import warnings
    import pandas as pd
    import requests

    source, tree = _load_app_tree()

    # 1. URL assembly and base URL fallback/override
    secret_store = {}
    fake_st = SimpleNamespace(secrets=secret_store)
    ns = {
        'TAIFEX_OFFICIAL_BASE': 'https://openapi.taifex.com.tw',
        'st': fake_st,
        'pd': pd,
        'requests': requests,
        'time': time_mod,
        'json': json,
    }
    _exec_funcs(
        tree,
        [
            'get_taifex_base_url',
            '_build_taifex_endpoint_url',
            '_format_taifex_snapshot_time',
            '_load_taifex_openapi_snapshot',
            '_fetch_taifex_openapi_json',
        ],
        ns,
    )
    monkeypatch.delenv('TAIFEX_OPENAPI_PROXY_URL', raising=False)
    assert ns['get_taifex_base_url']() == 'https://openapi.taifex.com.tw'
    secret_store['taifex_openapi_proxy_url'] = 'https://taifex-proxy.example.workers.dev/'
    assert ns['get_taifex_base_url']() == 'https://taifex-proxy.example.workers.dev'

    assert ns['_build_taifex_endpoint_url']('https://taifex-proxy.example.workers.dev/', '/v1/DailyMarketReportFut') == (
        'https://taifex-proxy.example.workers.dev/v1/DailyMarketReportFut'
    )
    assert ns['_build_taifex_endpoint_url']('https://taifex-proxy.example.workers.dev/', 'DailyMarketReportFut') == (
        'https://taifex-proxy.example.workers.dev/v1/DailyMarketReportFut'
    )
    assert ns['_build_taifex_endpoint_url']('https://taifex-proxy.example.workers.dev/v1/', '/v1/DailyMarketReportFut') == (
        'https://taifex-proxy.example.workers.dev/v1/DailyMarketReportFut'
    )

    # 2. Proxy prioritized when configured; errors never cached
    calls = []
    should_fail = {'proxy': False}

    def fake_cached_fetch(url):
        calls.append(url)
        if 'example.workers.dev' in url and should_fail['proxy']:
            raise requests.HTTPError('HTTP 502')
        if 'example.workers.dev' in url:
            return [{'Contract': 'TX', 'source': 'proxy'}]
        return [{'Contract': 'TX', 'source': 'live'}]

    ns['_fetch_taifex_json_cached'] = fake_cached_fetch
    st_proxy = {}
    res_proxy = ns['_fetch_taifex_openapi_json']('IndexFuturesAndOptionsMargining', status_out=st_proxy)
    assert res_proxy == [{'Contract': 'TX', 'source': 'proxy'}]
    assert st_proxy.get('source') == 'proxy'
    assert calls == ['https://taifex-proxy.example.workers.dev/v1/IndexFuturesAndOptionsMargining']

    calls.clear()
    should_fail['proxy'] = True
    st_fallback = {}
    res_fallback = ns['_fetch_taifex_openapi_json']('IndexFuturesAndOptionsMargining', status_out=st_fallback)
    assert res_fallback == [{'Contract': 'TX', 'source': 'live'}]
    assert st_fallback.get('source') == 'live'
    assert calls == [
        'https://taifex-proxy.example.workers.dev/v1/IndexFuturesAndOptionsMargining',
        'https://openapi.taifex.com.tw/v1/IndexFuturesAndOptionsMargining',
    ]

    # Verify the actual cached helper declaration uses ttl=60 and has no try/except swallowing errors.
    cached_node = _func_node(tree, '_fetch_taifex_json_cached')
    cached_src = ast.get_source_segment(source, cached_node)
    assert 'raise_for_status()' in cached_src
    assert 'try:' not in cached_src
    assert any(
        isinstance(dec, ast.Call) and 'ttl=60' in ast.get_source_segment(source, dec)
        for dec in cached_node.decorator_list
    )

    # 3. Unified snapshot fetched_at format (Asia/Taipei YYYY/MM/DD HH:MM:SS)
    assert ns['_format_taifex_snapshot_time']('2027-01-02T22:11:51+08:00') == '2027/01/02 22:11:51'
    assert ns['_format_taifex_snapshot_time']('2027-01-02T14:11:51Z') == '2027/01/02 22:11:51'
    assert ns['_format_taifex_snapshot_time'](None) == '—'
    assert ns['_format_taifex_snapshot_time']('') == '—'
    assert ns['_format_taifex_snapshot_time']('not-a-timestamp') == 'not-a-timestamp'

    # 4. Log fixes: nanosecond warning floor + yfinance period='7d'
    assert "values['snapshot_ts'] = parsed_ts.floor('us').tz_localize(None).to_pydatetime()" in source
    ns_ts = pd.Timestamp('2027-01-02 14:51:07.123456789', tz='Asia/Taipei')
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        dt_val = ns_ts.floor('us').tz_localize(None).to_pydatetime()
    assert dt_val.microsecond == 123456
    assert not any('Discarding nonzero nanoseconds' in str(w.message) for w in caught)

    overseas_src = ast.get_source_segment(source, _func_node(tree, 'fetch_opening_overseas_signals'))
    assert "period='7d'" in overseas_src
    assert "period='5d'" not in overseas_src


def test_update_taifex_snapshot_skip_unchanged(tmp_path, monkeypatch):
    import gzip
    import importlib.util
    import json

    script_path = ROOT / 'scripts' / 'update_taifex_snapshot.py'
    spec = importlib.util.spec_from_file_location('update_taifex_snapshot_mod', script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)

    out_path = tmp_path / 'taifex_openapi_snapshot.json.gz'
    payload_state = {'version': 1}

    def fake_fetch(endpoint, timeout=20.0):
        return [{'endpoint': endpoint, 'version': payload_state['version']}]

    monkeypatch.setattr(mod, 'fetch_endpoint', fake_fetch)

    # First run writes snapshot.
    assert mod.main(['--output', str(out_path), '--skip-unchanged']) == 0
    assert out_path.exists()
    with gzip.open(out_path, 'rt', encoding='utf-8') as fh:
        env1 = json.load(fh)
    first_fetched_at = env1['fetched_at']
    first_mtime_ns = out_path.stat().st_mtime_ns

    # Second run with identical payload skips rewrite (keeps mtime & fetched_at).
    assert mod.main(['--output', str(out_path), '--skip-unchanged']) == 0
    assert out_path.stat().st_mtime_ns == first_mtime_ns
    with gzip.open(out_path, 'rt', encoding='utf-8') as fh:
        env2 = json.load(fh)
    assert env2['fetched_at'] == first_fetched_at

    # Third run with modified payload rewrites snapshot.
    payload_state['version'] = 2
    assert mod.main(['--output', str(out_path), '--skip-unchanged']) == 0
    with gzip.open(out_path, 'rt', encoding='utf-8') as fh:
        env3 = json.load(fh)
    assert env3['endpoints']['DailyMarketReportFut'][0]['version'] == 2
