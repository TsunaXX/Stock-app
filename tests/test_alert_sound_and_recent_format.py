"""Pure-stdlib regression tests for alert sound preference, WAV synthesis, and recent trade formatting."""
import ast
import base64
import io
import logging
import math
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

APP_PATH = Path(__file__).resolve().parents[1] / 'app.py'


def _load_symbols(names, extra_ns=None):
    source = APP_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(APP_PATH))
    selected = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    module = ast.Module(body=selected, type_ignores=[])
    ns = {
        'io': io,
        'math': math,
        'logger': logging.getLogger('test_alert_sound'),
        '_ALERT_SOUND_URIS': {},
        '_RUNTIME_FILE_LOCK': threading.RLock(),
        'CONFIG_FILE': 'unused-config.json',
    }
    if extra_ns:
        ns.update(extra_ns)
    exec(compile(module, filename=str(APP_PATH), mode='exec'), ns)
    return ns


def test_alert_sound_data_uri_produces_cached_valid_wav():
    ns = _load_symbols({'_alert_sound_data_uri'})
    build = ns['_alert_sound_data_uri']
    raw_by_kind = {}
    for kind in ('fill', 'entry', 'exit', 'warning'):
        uri = build(kind)
        assert uri.startswith('data:audio/wav;base64,')
        raw = base64.b64decode(uri.split(',', 1)[1])
        assert raw[:4] == b'RIFF' and raw[8:12] == b'WAVE' and len(raw) > 4000
        assert build(kind) is uri
        raw_by_kind[kind] = raw
    # Entry-fill chime is distinct and longer than secondary alerts.
    assert raw_by_kind['fill'] != raw_by_kind['entry']
    assert len(raw_by_kind['fill']) > len(raw_by_kind['entry'])
    assert build('unknown') is build('entry')


def test_alert_sound_preference_defaults_on_and_persists():
    saved_config = {}
    saved_shared = []
    st_stub = SimpleNamespace(session_state={})
    ns = _load_symbols(
        {'get_alert_sound_enabled', 'persist_alert_sound_enabled',
         'queue_alert_sound', 'flush_alert_sound', '_alert_sound_data_uri'},
        extra_ns={
            'st': st_stub,
            'load_config': lambda: dict(saved_config),
            '_write_json_atomic': lambda path, payload: saved_config.update(payload),
            'get_stock_display_settings': lambda: {},
            'persist_shared_display_setting': lambda group, values, updated_keys=None: (
                saved_shared.append((group, dict(values), list(updated_keys or []))) or True
            ),
        },
    )

    # Default is ON (True).
    assert ns['get_alert_sound_enabled']() is True
    assert ns['queue_alert_sound']('entry') is True
    assert ns['queue_alert_sound']('exit') is True
    # Equal-priority alerts keep the latest single chime per rerun.
    assert st_stub.session_state['_pending_alert_sound'] == (2, 'exit')
    # Higher-priority entry fill overrides lower-priority alerts and is not downgraded.
    assert ns['queue_alert_sound']('fill') is True
    assert ns['queue_alert_sound']('warning') is True
    assert ns['queue_alert_sound']('entry') is True
    assert st_stub.session_state['_pending_alert_sound'] == (3, 'fill')

    # Shared display_settings overrides default when session toggle is not initialized.
    ns['get_stock_display_settings'] = lambda: {'alert_settings': {'values': {'sound_enabled': False}}}
    assert ns['get_alert_sound_enabled']() is False
    assert ns['queue_alert_sound']('fill') is False

    # Config fallback when alert_settings is absent.
    ns['get_stock_display_settings'] = lambda: {}
    saved_config['alert_sound_enabled'] = False
    assert ns['get_alert_sound_enabled']() is False

    # Persisting saves both local config and shared display_settings.
    assert ns['persist_alert_sound_enabled'](False) is True
    assert saved_config['alert_sound_enabled'] is False
    assert saved_shared == [('alert_settings', {'sound_enabled': False}, ['sound_enabled'])]

    # Active session state takes precedence and flush emits once with higher volume for fill.
    st_stub.session_state['alert_sound_enabled'] = True
    st_stub.session_state['_pending_alert_sound'] = (3, 'fill')
    rendered = []
    fake_st = types.ModuleType('streamlit')
    fake_components = types.ModuleType('streamlit.components')
    fake_v1 = types.ModuleType('streamlit.components.v1')
    fake_v1.html = lambda html, height=None: rendered.append((html, height))
    old_mods = {k: sys.modules.get(k) for k in ('streamlit', 'streamlit.components', 'streamlit.components.v1')}
    try:
        sys.modules['streamlit'] = fake_st
        sys.modules['streamlit.components'] = fake_components
        sys.modules['streamlit.components.v1'] = fake_v1
        assert ns['flush_alert_sound']() is True
        assert ns['flush_alert_sound']() is False
        st_stub.session_state['_pending_alert_sound'] = (4, 'warning')
        assert ns['flush_alert_sound']() is True
    finally:
        for k, v in old_mods.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    assert len(rendered) == 2
    fill_html, fill_height = rendered[0]
    warn_html, warn_height = rendered[1]
    assert fill_height == 0 and 'data:audio/wav;base64,' in fill_html and 'a.volume=0.85;' in fill_html
    assert '<!-- 3 -->' in fill_html
    assert warn_height == 0 and 'a.volume=0.6;' in warn_html and '<!-- 4 -->' in warn_html


def test_option_protection_emits_entry_fill_and_exit_alerts_without_initial_spam():
    toasts = []
    sounds = []
    captions = []
    plans_box = {'plans': {}}
    st_stub = SimpleNamespace(
        session_state={'sj_logged_in': True},
        caption=lambda text: captions.append(text),
        toast=lambda text, icon=None: toasts.append((text, icon)),
    )
    fake_add = types.ModuleType('add_simulation')
    fake_add.show = lambda _st, _row, _now: ''
    fake_pytz = types.ModuleType('pytz')
    fake_pytz.timezone = lambda _name: None
    from datetime import datetime
    ns = _load_symbols(
        {'render_operation_protection'},
        extra_ns={
            'st': st_stub,
            'datetime': datetime,
            'pytz': fake_pytz,
            'read_operation_protection': lambda _source, _keys: dict(plans_box['plans']),
            'model_protection_text': lambda row: f"狀態 {row.get('狀態', '')}",
            'queue_alert_sound': lambda kind='entry': sounds.append(kind) or True,
        },
    )
    old_add = sys.modules.get('add_simulation')
    try:
        sys.modules['add_simulation'] = fake_add
        specs = [{'商品鍵': 'TXO'}]

        # First load with an existing open position should not spam.
        plans_box['plans'] = {'TXO': {'交易ID': 't1', '名稱': '單買BC', '計畫類型': '單買BC', '狀態': '模擬持倉', '模擬進場價': 100.0}}
        ns['render_operation_protection']('選擇權操作計畫', specs)
        assert not toasts and not sounds and len(captions) == 1

        # Repeating the same open state stays silent.
        ns['render_operation_protection']('選擇權操作計畫', specs)
        assert not toasts and not sounds

        # A new waiting plan does not emit an entry chime yet.
        plans_box['plans']['TXO2'] = {'交易ID': 't2', '名稱': '價差單', '計畫類型': '買權價差', '狀態': '等待進場'}
        ns['render_operation_protection']('選擇權操作計畫', specs)
        assert not toasts and not sounds

        # Transitioning into simulated holding fires 'fill' + clear entry toast.
        plans_box['plans']['TXO2'] = {'交易ID': 't2', '名稱': '價差單', '計畫類型': '買權價差', '狀態': '模擬持倉', '模擬進場價': 50.0}
        ns['render_operation_protection']('選擇權操作計畫', specs)
        assert sounds == ['fill']
        assert len(toasts) == 1 and toasts[0][0].startswith('進場提醒：') and '已進場（模擬）' in toasts[0][0]
        assert toasts[0][1] == '🚨'

        # Closing fires 'exit'.
        plans_box['plans']['TXO2'] = {'交易ID': 't2', '名稱': '價差單', '計畫類型': '買權價差', '狀態': '已平倉', '模擬進場價': 50.0}
        ns['render_operation_protection']('選擇權操作計畫', specs)
        assert sounds == ['fill', 'exit']
        assert len(toasts) == 2 and '已平倉' in toasts[1][0]
    finally:
        if old_add is None:
            sys.modules.pop('add_simulation', None)
        else:
            sys.modules['add_simulation'] = old_add


def test_normalize_stock_display_settings_preserves_alert_sound():
    ns = _load_symbols({'normalize_stock_display_settings'})
    normalize = ns['normalize_stock_display_settings']
    base = normalize({})
    assert 'alert_settings' not in base
    saved = normalize({
        'alert_settings': {
            'values': {'sound_enabled': False},
            'updated_at': '2026-12-29T10:00:00+08:00',
            'field_updated_at': {'sound_enabled': '2026-12-29T10:00:00+08:00'},
        }
    })
    assert saved['alert_settings']['values'] == {'sound_enabled': False}
    assert saved['alert_settings']['field_updated_at'] == {'sound_enabled': '2026-12-29T10:00:00+08:00'}


def test_source_wires_global_sidebar_toggle_and_all_plan_rooms():
    source = APP_PATH.read_text(encoding='utf-8')
    sidebar_idx = source.index('with st.sidebar:')
    ext_idx = source.index('def render_stock_external_resources():')
    sidebar_block = source[sidebar_idx:ext_idx]
    assert "'🔔 提醒音效'" in sidebar_block
    assert "key='alert_sound_enabled'" in sidebar_block
    assert "on_change=save_alert_sound_setting" in sidebar_block
    # Only one global toggle definition exists, not inside if active_plan:.
    assert source.count("key='alert_sound_enabled'") == 1
    assert source.count("globals().get('queue_alert_sound')") >= 7
    assert source.count("globals().get('flush_alert_sound')") >= 6
    assert "entry_text = _format_compact_number(entry_p, 2) if entry_p is not None else '—'" in source
    assert "exit_text = _format_compact_number(exit_p, 2) if exit_p is not None else '—'" in source
    assert "'點數差距': points_diff_text" in source
