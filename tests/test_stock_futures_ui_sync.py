"""UI integration tests for stock-pool linked futures, settlement window, ranking removal, and SD9 wiring."""
import ast
from datetime import date, datetime, time as dt_time
from pathlib import Path
from types import SimpleNamespace
import sys
import threading

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

APP_PATH = ROOT / 'app.py'


def _load_app_tree():
    source = APP_PATH.read_text(encoding='utf-8')
    return source, ast.parse(source, filename=str(APP_PATH))


def _func_node(tree, name):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f'Function {name} not found in {APP_PATH}')


def test_old_postclose_ranking_ui_calls_removed():
    source, tree = _load_app_tree()
    call_lines = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == 'render_strategy_ranking'
        ):
            call_lines.append(node.lineno)
    assert call_lines == [], f'Unexpected render_strategy_ranking UI calls at lines: {call_lines}'
    # Definition remains for backward-compatible AST tests.
    assert 'def render_strategy_ranking(' in source


def test_stock_futures_section_mounted_inside_stock_refresh_fragment():
    source, tree = _load_app_tree()
    # Confirm render_stock_pool_futures_section is called inside render_stock_main_table
    fn_main = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == 'render_stock_main_table':
            fn_main = node
            break
    assert fn_main is not None
    main_src = ast.get_source_segment(source, fn_main)
    assert "configure_intraday_auto_timer('stock')" in source
    assert 'render_stock_pool_futures_section(' in main_src
    assert 'df_display,' in main_src
    assert 'auto_enabled=stock_auto_enabled' in main_src

    sec_src = ast.get_source_segment(source, _func_node(tree, 'render_stock_pool_futures_section'))
    assert '#### 🔗 個股期貨(含小型)' in sec_src
    assert '股票選股池—對應個股期貨' not in sec_src
    assert "'模擬損益'" not in sec_src
    assert "'損益%'" not in sec_src
    assert '目前選股池無對應的個股期貨（含小型）。' in sec_src
    assert 'include_small=True, near_month_only=True' in sec_src
    assert "record_model_table('stock_linked_futures', working, False, fut_mode, fut_dir, sync_room='stock')" in sec_src
    assert "apply_model_protection(working, False, fut_mode, 'stock_linked_futures')" in sec_src
    assert '_apply_settlement_window_view(' in sec_src
    assert '_enrich_futures_spec_and_pnl_columns(' in sec_src
    assert '_render_settlement_rollover_advice(' in sec_src
    # Must NOT block on REST snapshot fallback inside the stock refresh cycle
    quote_src = ast.get_source_segment(source, _func_node(tree, '_collect_futures_quote_map'))
    assert 'snapshot_fallback=False' in quote_src
    assert 'throttle_seconds' in quote_src


def test_settlement_window_and_taiwan_colors_wired_in_both_rooms():
    source, tree = _load_app_tree()
    fut_room_src = ast.get_source_segment(source, _func_node(tree, 'render_futures_strategy_room'))
    assert '_load_settlement_window_status()' in fut_room_src
    assert '_apply_settlement_window_view(' in fut_room_src
    assert '_render_settlement_rollover_advice(' in fut_room_src
    assert '_enrich_futures_spec_and_pnl_columns(' in fut_room_src
    assert '_settlement_far_keys(' in fut_room_src
    assert "scope='futures_settlement_far'" in fut_room_src
    assert "scope='futures_indep_settlement_far'" in fut_room_src
    assert 'refresh_strategy_ranking_snapshots(' not in fut_room_src
    assert 'near_key_by_group' in fut_room_src
    assert "notify_rows" in fut_room_src
    assert "'模擬損益'" not in fut_room_src
    assert "'損益%'" not in fut_room_src

    style_src = ast.get_source_segment(source, _func_node(tree, 'style_futures_row'))
    assert '#ff7373' in style_src  # Taiwan red = up / profit / positive spread
    assert '#55d6a8' in style_src  # Taiwan green = down / loss / negative spread
    assert '近遠月價差' in style_src
    assert '模擬損益' not in style_src
    assert '損益%' not in style_src
    assert '契約規格' in style_src

    apply_src = ast.get_source_segment(source, _func_node(tree, '_apply_settlement_window_view'))
    assert "'_pair_order'" in apply_src
    enrich_src = ast.get_source_segment(source, _func_node(tree, '_enrich_futures_spec_and_pnl_columns'))
    assert 'resolve_futures_contract_spec' in enrich_src

    # Mobile <700px CSS covers rollover advice & linked futures grid
    assert '.st-key-stock-linked-futures-grid' in source
    assert '.settlement-rollover-wrap' in source
    assert '@media (max-width: 700px)' in source


def test_sd9_wiring_and_version_labels_in_app():
    source, tree = _load_app_tree()
    dt_src = ast.get_source_segment(source, _func_node(tree, 'calculate_daytrade_filter_result'))
    assert 'stock_day.pullback_setup(row, direction, move_tick, round_to_tick, get_tick_size, sd9=True)' in dt_src
    assert 'stock_day.orb_failure_setup(row, direction, move_tick, round_to_tick, get_tick_size, sd9=True)' in dt_src
    assert 'stock_day.limit_chase_blocked(' in dt_src

    labels_node = _func_node(tree, 'model_version_display_labels')
    mkt_node = _func_node(tree, '_model_market_version_key')
    dt_first_node = _func_node(tree, '_model_version_first_date')
    class _Stamp:
        def __init__(self, value):
            self._d = datetime.fromisoformat(str(value)[:10])
            self.tzinfo = None

        def strftime(self, fmt):
            return self._d.strftime(fmt)

    ns = dict(
        _RUNTIME_FILE_LOCK=threading.RLock(),
        load_config=lambda: {},
        CONFIG_FILE='unused',
        _write_json_atomic=lambda *a, **k: None,
        MODEL_VERSION='V1.2',
        datetime=datetime,
        pd=SimpleNamespace(Timestamp=_Stamp, isna=lambda v: v is None),
        pytz=SimpleNamespace(timezone=lambda _: None),
    )
    exec(
        compile(ast.Module(body=[mkt_node, dt_first_node, labels_node], type_ignores=[]), str(APP_PATH), 'exec'),
        ns,
    )
    sd9_ver = 'V1.2-exec2-0123456789-sd9-rr12'
    sd8_ver = 'V1.2-exec2-0123456789-sd8-rr12'
    labels = ns['model_version_display_labels']([
        {'策略版本': sd8_ver, '市場': '股票', '建立時間': '2026-12-29'},
        {'策略版本': sd9_ver, '市場': '股票', '建立時間': '2026-12-30'},
    ])
    assert labels['stock', sd8_ver].endswith('-SD8')
    assert labels['stock', sd9_ver].endswith('-SD9')


def test_record_model_table_accepts_sync_room_and_deduplicates_futures():
    source, tree = _load_app_tree()
    rec_src = ast.get_source_segment(source, _func_node(tree, 'record_model_table'))
    assert 'sync_room=None' in rec_src
    assert 'intraday_auto_settings(sync_room or room)' in rec_src
    assert "signal.setdefault('來源房間', room)" in rec_src
    assert 'deduplicate_futures_tracking_signals' in rec_src


def test_apply_settlement_window_view_pairs_and_colors_with_pandas():
    pd = pytest.importorskip('pandas')
    import futures_settlement
    import futures_sync

    source, tree = _load_app_tree()
    fn_apply = _func_node(tree, '_apply_settlement_window_view')
    fn_style = _func_node(tree, 'style_futures_row')

    ns = dict(
        pd=pd,
        re=__import__('re'),
        _safe_number=lambda v, default=None: default if v is None else float(v),
        strategy_row_limit_state=lambda *a, **k: '',
        has_trade_prediction_signal=lambda *a, **k: False,
        trade_plan_text_style=lambda *a, **k: '',
        _load_settlement_window_status=lambda now_dt=None: {
            'in_window': True,
            'settlement_date': date(2027, 1, 20),
            'near_month': '202701',
            'far_month': '202702',
            'trading_days_to_settlement': 1,
            'window_dates': [date(2027, 1, 18), date(2027, 1, 19), date(2027, 1, 20)],
            'rolled_after_close': False,
        },
        futures_settlement=futures_settlement,
    )
    exec(compile(ast.Module(body=[fn_apply, fn_style], type_ignores=[]), str(APP_PATH), 'exec'), ns)

    stock_pool = pd.DataFrame([
        {'代號': '2330', '名稱': '台積電'},
        {'代號': '2317', '名稱': '鴻海'},
    ])
    universe = pd.DataFrame([
        {'契約鍵': 'CDF:202701', '期貨代碼': 'CDF', '契約月份': '202701', '標的代號': '2330', '名稱': '台積電期', '商品類型': '股票', '小型期貨': False, '月份順位': 0, '收盤價': 1000.0},
        {'契約鍵': 'CDF:202702', '期貨代碼': 'CDF', '契約月份': '202702', '標的代號': '2330', '名稱': '台積電期', '商品類型': '股票', '小型期貨': False, '月份順位': 1, '收盤價': 1012.0},
        {'契約鍵': 'QFF:202701', '期貨代碼': 'QFF', '契約月份': '202701', '標的代號': '2330', '名稱': '小型台積電期', '商品類型': '股票', '小型期貨': True, '月份順位': 0, '收盤價': 1000.0},
        {'契約鍵': 'QFF:202702', '期貨代碼': 'QFF', '契約月份': '202702', '標的代號': '2330', '名稱': '小型台積電期', '商品類型': '股票', '小型期貨': True, '月份順位': 1, '收盤價': 990.0},
        {'契約鍵': 'DHF:202701', '期貨代碼': 'DHF', '契約月份': '202701', '標的代號': '2317', '名稱': '鴻海期', '商品類型': '股票', '小型期貨': False, '月份順位': 0, '收盤價': 200.0},
        {'契約鍵': 'DHF:202702', '期貨代碼': 'DHF', '契約月份': '202702', '標的代號': '2317', '名稱': '鴻海期', '商品類型': '股票', '小型期貨': False, '月份順位': 1, '收盤價': None},
    ])
    matched = futures_sync.filter_stock_pool_futures(stock_pool, universe, include_small=True, near_month_only=True)
    # 2330 standard + small strictly adjacent, followed by 2317 standard
    assert matched['契約鍵'].tolist() == ['CDF:202701', 'QFF:202701', 'DHF:202701']

    paired, status, advice = ns['_apply_settlement_window_view'](matched, universe)
    assert status['in_window'] is True
    # Each near/far pair stays strictly adjacent in stock-pool order
    assert paired['契約鍵'].tolist() == [
        'CDF:202701', 'CDF:202702',
        'QFF:202701', 'QFF:202702',
        'DHF:202701', 'DHF:202702',
    ]
    assert advice is not None and '#ff7373' in advice['html'] and '#55d6a8' in advice['html']
    # Missing far price shows safe fallback '—'
    assert paired.loc[paired['契約鍵'] == 'DHF:202701', '近遠月價差'].iloc[0] == '—'

    # Taiwan color convention in row styler
    pos_row = paired.loc[paired['契約鍵'] == 'CDF:202701'].iloc[0]
    neg_row = paired.loc[paired['契約鍵'] == 'QFF:202701'].iloc[0]
    pos_styles = ns['style_futures_row'](pos_row, source_frame=paired)
    neg_styles = ns['style_futures_row'](neg_row, source_frame=paired)
    spread_idx = list(pos_row.index).index('近遠月價差')
    assert '#ff7373' in pos_styles[spread_idx]
    assert '#55d6a8' in neg_styles[spread_idx]


def test_load_stock_pool_futures_universe_prefers_full_over_compact_cache():
    pd = pytest.importorskip('pandas')
    import futures_sync

    _, tree = _load_app_tree()
    fn_load = _func_node(tree, '_load_stock_pool_futures_universe')
    full_universe = pd.DataFrame([
        {'契約鍵': 'TX:202701', '期貨代碼': 'TX', '契約月份': '202701', '標的代號': 'TX', '名稱': '臺股期貨', '商品類型': '指數', '小型期貨': False, '月份順位': 0, '交易時段': '日盤+夜盤'},
        {'契約鍵': 'ROF:202701', '期貨代碼': 'ROF', '契約月份': '202701', '標的代號': '6245', '名稱': '立端期貨', '商品類型': '股票', '小型期貨': False, '月份順位': 0, '交易時段': '日盤'},
        {'契約鍵': 'GRF:202701', '期貨代碼': 'GRF', '契約月份': '202701', '標的代號': '2449', '名稱': '京元電子期貨', '商品類型': '股票', '小型期貨': False, '月份順位': 0, '交易時段': '日盤'},
        {'契約鍵': 'VOF:202701', '期貨代碼': 'VOF', '契約月份': '202701', '標的代號': '2449', '名稱': '小型京元電子期貨', '商品類型': '股票', '小型期貨': True, '月份順位': 0, '交易時段': '日盤'},
    ])
    # Compact cache intentionally omits 6245 and 2449 (simulating 32-row persistence cap).
    compact_records = [
        {'契約鍵': 'TX:202701', '期貨代碼': 'TX', '契約月份': '202701', '標的代號': 'TX', '名稱': '臺股期貨', '商品類型': '指數', '小型期貨': False, '月份順位': 0},
    ]
    ns = dict(
        pd=pd,
        st=SimpleNamespace(session_state={'_cached_futures_strategy_state': {'universe': compact_records}}),
        futures_rollover_cache_key=lambda: '20261230_pre_settlement',
        fetch_futures_strategy_universe=lambda key: (full_universe.copy(), {'errors': []}),
        load_futures_strategy_state=lambda sync_cloud=False: {'universe': compact_records},
        get_futures_session_label=lambda sessions, fallback, root: fallback,
    )
    exec(compile(ast.Module(body=[fn_load], type_ignores=[]), str(APP_PATH), 'exec'), ns)

    loaded = ns['_load_stock_pool_futures_universe']()
    pool = pd.DataFrame([
        {'代號': '6245', '名稱': '立端'},
        {'代號': '2449', '名稱': '京元電子'},
    ])
    matched = futures_sync.filter_stock_pool_futures(pool, loaded, include_small=True, near_month_only=True)
    assert matched['契約鍵'].tolist() == ['ROF:202701', 'GRF:202701', 'VOF:202701']
    assert matched['契約規格'].tolist() == ['標準型 (2000股)', '標準型 (2000股)', '小型 (100股)']

    # Falls back to compact cache when fetch_futures_strategy_universe fails or returns empty.
    ns['fetch_futures_strategy_universe'] = lambda key: (_ for _ in ()).throw(RuntimeError('offline'))
    fallback = ns['_load_stock_pool_futures_universe']()
    assert fallback['契約鍵'].tolist() == ['TX:202701']


def test_futures_pnl_and_pct_rendered_in_trade_notice_matching_stock_room():
    pd = pytest.importorskip('pandas')
    import html
    import re
    import pytz
    from model_tracking import trade_display

    _, tree = _load_app_tree()
    fn_amt = _func_node(tree, '_model_notice_amount_text')
    fn_color = _func_node(tree, '_futures_notice_pnl_color')
    fn_pnl_html = _func_node(tree, '_futures_record_pnl_and_pct_html')
    fn_protect = _func_node(tree, 'apply_model_protection')
    fn_parse = _func_node(tree, 'parse_trade_plan_numbers')

    captions = []
    records = {
        'ROF:202701': {
            '交易ID': 't1', '狀態': '已平倉', '出場原因': '停利', '方向': '偏多',
            '進場價': 160.0, '停損價': 155.0, '目標價': 170.0, '模擬進場價': 160.0,
            '模擬出場價': 165.0, '模擬損益': 9900.0, '乘數': 2000, '期貨代碼': 'ROF',
            '結案時間': '2026-12-30T10:05:00+08:00', '識別版本': 2, '同步確認': True,
            '成本設定': {'futures_contracts': 1},
        },
        'VOF:202701': {
            '交易ID': 't2', '狀態': '已平倉', '出場原因': '停損', '方向': '偏多',
            '進場價': 170.0, '停損價': 166.0, '目標價': 180.0, '模擬進場價': 170.0,
            '模擬出場價': 166.0, '模擬損益': -425.0, '乘數': 100, '期貨代碼': 'VOF',
            '結案時間': '2026-12-30T10:04:00+08:00', '識別版本': 2, '同步確認': True,
            '成本設定': {'futures_contracts': 1},
        },
        'GRF:202701': {
            '交易ID': 't3', '狀態': '模擬持倉', '方向': '偏多',
            '進場價': 170.0, '停損價': 165.0, '目標價': 180.0, '模擬進場價': 170.0,
            '乘數': 2000, '期貨代碼': 'GRF', '進場時間': '2026-12-30T10:06:00+08:00',
            '成本設定': {'futures_contracts': 1},
        },
    }
    ns = dict(
        pd=pd, html=html, re=re, pytz=pytz, datetime=datetime,
        _safe_number=lambda v, default=None: default if v is None else float(v),
        trade_display=trade_display,
        fmt_price=lambda v: f'{float(v):g}',
        get_app_secret=lambda key: '',
        get_futures_trading_date=lambda day: day,
        get_model_tracker=lambda url: SimpleNamespace(protection_plans=lambda *a: records),
        st=SimpleNamespace(
            session_state={'sj_logged_in': True},
            caption=lambda text, **kw: captions.append((text, kw)),
            toast=lambda *a, **kw: None,
        ),
    )
    exec(
        compile(ast.Module(body=[fn_amt, fn_color, fn_pnl_html, fn_parse, fn_protect], type_ignores=[]), str(APP_PATH), 'exec'),
        ns,
    )

    frame = pd.DataFrame([
        {'契約鍵': 'ROF:202701', '期貨代碼': 'ROF', '名稱': '立端期貨', '收盤價': 165.0, '方向': '偏多', '進出場點位': '等待', '乘數': 2000},
        {'契約鍵': 'VOF:202701', '期貨代碼': 'VOF', '名稱': '小型京元電子期貨', '收盤價': 166.0, '方向': '偏多', '進出場點位': '等待', '乘數': 100},
        {'契約鍵': 'GRF:202701', '期貨代碼': 'GRF', '名稱': '京元電子期貨', '收盤價': 172.0, '方向': '偏多', '進出場點位': '等待', '乘數': 2000},
    ])
    for room in ('futures', 'stock_linked_futures'):
        captions.clear()
        ns['apply_model_protection'](frame.copy(), False, '當沖', room)
        assert len(captions) == 1
        text, kw = captions[0]
        assert kw.get('unsafe_allow_html') is True
        assert text.startswith('交易提醒：')
        # Profit ROF (+9,900 / 320,000 = +3.09%) -> Taiwan red #ff5252
        assert '模擬淨損益 <strong style="color:#ff5252">+9,900</strong> 元（<strong style="color:#ff5252">+3.09%</strong>）' in text
        # Loss VOF (-425 / 17,000 = -2.5%) -> Taiwan green #00c853
        assert '模擬淨損益 <strong style="color:#00c853">-425</strong> 元（<strong style="color:#00c853">-2.5%</strong>）' in text
        # Holding GRF live price 172 vs entry 170 includes live colored 模擬淨損益 & 損益%
        assert '京元電子期貨（GRF:202701） 已進場' in text
        assert text.count('模擬淨損益 <strong style="color:') == 3
        assert '元 元' not in text

