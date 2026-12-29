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
    for kind in ('entry', 'exit', 'warning'):
        uri = build(kind)
        assert uri.startswith('data:audio/wav;base64,')
        raw = base64.b64decode(uri.split(',', 1)[1])
        assert raw[:4] == b'RIFF' and raw[8:12] == b'WAVE' and len(raw) > 4000
        assert build(kind) is uri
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
    # Multiple queued alerts collapse to the latest single chime per rerun.
    assert st_stub.session_state['_pending_alert_sound'] == (2, 'exit')

    # Shared display_settings overrides default when session toggle is not initialized.
    ns['get_stock_display_settings'] = lambda: {'alert_settings': {'values': {'sound_enabled': False}}}
    assert ns['get_alert_sound_enabled']() is False
    assert ns['queue_alert_sound']('entry') is False

    # Config fallback when alert_settings is absent.
    ns['get_stock_display_settings'] = lambda: {}
    saved_config['alert_sound_enabled'] = False
    assert ns['get_alert_sound_enabled']() is False

    # Persisting saves both local config and shared display_settings.
    assert ns['persist_alert_sound_enabled'](False) is True
    assert saved_config['alert_sound_enabled'] is False
    assert saved_shared == [('alert_settings', {'sound_enabled': False}, ['sound_enabled'])]

    # Active session state takes precedence and flush emits once.
    st_stub.session_state['alert_sound_enabled'] = True
    st_stub.session_state['_pending_alert_sound'] = (3, 'warning')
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
    finally:
        for k, v in old_mods.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    assert len(rendered) == 1
    html_text, height = rendered[0]
    assert height == 0 and 'data:audio/wav;base64,' in html_text and '<!-- 3 -->' in html_text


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


def test_source_wires_alert_sound_toggle_and_compact_recent_points():
    source = APP_PATH.read_text(encoding='utf-8')
    assert "st.toggle('🔔 提醒音效', key='alert_sound_enabled', on_change=save_alert_sound_setting" in source
    assert "entry_text = _format_compact_number(entry_p, 2) if entry_p is not None else '—'" in source
    assert "exit_text = _format_compact_number(exit_p, 2) if exit_p is not None else '—'" in source
    assert "'點數差距': points_diff_text" in source
    assert source.count("globals().get('queue_alert_sound')") >= 6
    assert source.count("globals().get('flush_alert_sound')") >= 3
