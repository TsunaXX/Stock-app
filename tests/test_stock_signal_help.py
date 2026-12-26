"""Regression tests for stock_signal_help formatting and outdated UI notes cleanup."""
import ast
from pathlib import Path

APP_PATH = Path(__file__).resolve().parents[1] / 'app.py'


def _load_app_tree():
    source = APP_PATH.read_text(encoding='utf-8')
    return source, ast.parse(source, filename=str(APP_PATH))


def _load_function(name):
    source, tree = _load_app_tree()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            module = ast.Module(body=[node], type_ignores=[])
            ns = {}
            exec(compile(module, filename=str(APP_PATH), mode='exec'), ns)
            return ns[name]
    raise AssertionError(f'Function {name} not found in {APP_PATH}')


def test_format_stock_signal_help_states_and_keywords():
    format_help = _load_function('format_stock_signal_help')
    keywords = ('補齊中', '待新成交', '缺資料', '量弱', '低分', '待價')

    # Case 1: updated present, no errors
    ok = format_help({'updated': '2026/12/21 14:34:23', 'errors': []}, 3, 2, 5)
    assert ok.startswith('上市／上櫃注意與處置名單更新：2026/12/21 14:34:23\n\n')
    assert '日 K：3/5 檔可計算｜當沖：2/5 檔可計算（盤前／試撮僅供參考）' in ok
    assert all(word in ok for word in keywords)

    # Case 1b: updated present with errors (with/without last success)
    fallback = format_help(
        {'updated': '2026/12/21 14:34:23', 'errors': ['上櫃處置失敗'], 'using_last_success': True},
        4, 4, 5,
    )
    assert fallback.startswith(
        '上市／上櫃注意與處置名單更新：2026/12/21 14:34:23（沿用上次成功資料／來源未完整）\n\n'
    )
    partial_updated = format_help(
        {'updated': '2026/12/21 14:34:23', 'errors': ['上櫃處置失敗'], 'using_last_success': False},
        4, 4, 5,
    )
    assert partial_updated.startswith(
        '上市／上櫃注意與處置名單更新：2026/12/21 14:34:23（來源未完整）\n\n'
    )

    # Case 2: empty updated, last_attempt present with/without errors
    first_partial = format_help(
        {'updated': '', 'last_attempt': '2026/12/21 14:34:23', 'errors': ['上市注意失敗']},
        1, 0, 5,
    )
    assert first_partial.startswith(
        '上市／上櫃注意與處置名單更新：尚未取得完整名單（最後嘗試：2026/12/21 14:34:23／來源未完整）\n\n'
    )
    assert all(word in first_partial for word in keywords)

    first_attempt_no_err = format_help(
        {'updated': '', 'last_attempt': '2026/12/21 14:34:23', 'errors': []},
        1, 0, 5,
    )
    assert first_attempt_no_err.startswith(
        '上市／上櫃注意與處置名單更新：尚未取得完整名單（最後嘗試：2026/12/21 14:34:23）\n\n'
    )

    # Case 3: neither updated nor last_attempt, plus empty/None
    for empty in ({}, {'updated': '  ', 'last_attempt': ''}, None):
        text = format_help(empty, 0, 0, 0)
        assert text.startswith('上市／上櫃注意與處置名單更新：尚未更新\n\n')
        assert all(word in text for word in keywords)


def test_outdated_ui_notes_updated_and_fingerprinted_docstrings_preserved():
    source, tree = _load_app_tree()

    assert 'stock_signal_help = format_stock_signal_help(' in source
    assert 'stock_history.HELP + stock_intraday_reference.HELP' in source
    assert '09:15 後改用 5 分 K' not in source
    assert 'Goodinfo 不再由雲端伺服器爬取' not in source
    assert '將原本 0.5~1.5 秒的長時間延遲' not in source
    assert '刪除原本冗長重複的區塊，只留下這一段' not in source
    assert 'TPEx 三個 API 維持原本解析方式' not in source
    assert '💡 將圖表字體大小設定獨立：' not in source

    def func_node(name):
        return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)

    # Default interval label reflects 1-minute K bars.
    daytrade_fn = func_node('calculate_daytrade_metrics')
    defaults = [ast.literal_eval(d) for d in daytrade_fn.args.defaults]
    assert defaults[-1] == '1 分 K'

    # IG7 notes synced in model tracking guide, column config tooltips, and 15m plan caption.
    model_room_src = ast.get_source_segment(source, func_node('render_model_tracking_room'))
    col_cfg_src = ast.get_source_segment(source, func_node('_model_column_config'))
    op_plan_src = ast.get_source_segment(source, func_node('render_operation_plan'))
    assert 'IG7' in model_room_src and '反向突破' in model_room_src and '主動收緊保利' in model_room_src
    assert 'IG7' in col_cfg_src and '反向收緊保利' in col_cfg_src
    assert '20 日／盤中結構' in op_plan_src and '反向突破' in op_plan_src

    # Fingerprinted functions keep their original docstrings to avoid unintended version shifts.
    assert ast.get_docstring(func_node('calculate_risk_filter_result')) == (
        '建立風險篩選預覽資料；不會改寫原本的選股資料或下單行為。'
    )
    assert ast.get_docstring(func_node('calculate_daytrade_filter_result')) == (
        '建立當沖用的盤中預覽；分數代表條件一致性，並非交易指令。'
    )
