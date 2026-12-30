"""Stock-pool linked single-stock futures sync, trigger/PnL evaluation, and dedup helpers.

Shared by both Futures Strategy Room and Stock Strategy Room's linked stock-futures
section so filtering, ordering, multiplier/tax economics, Taiwan coloring, and
cross-room tracking deduplication remain consistent.
"""

from __future__ import annotations

import html
import math
from typing import Any, Iterable

import pandas as pd

from futures_settlement import TW_COLOR_DOWN, TW_COLOR_NEUTRAL, TW_COLOR_UP
import model_tracking

FUTURES_TAX_RATE = 0.00002
SPEC_STANDARD = '標準型 (2000股)'
SPEC_SMALL = '小型 (100股)'
MULTIPLIER_STANDARD = 2000
MULTIPLIER_SMALL = 100
MULTIPLIER_ETF_STANDARD = 1000
INDEX_MULTIPLIERS = {'TX': 200, 'MTX': 50, 'TMF': 10, 'TE': 4000, 'TF': 1000}
INDEX_FIXED_TICK_SIZES = {'TX': 1.0, 'MTX': 1.0, 'TMF': 1.0, 'TE': 0.05, 'TF': 0.2, 'GTF': 0.05}

__all__ = [
    'TW_COLOR_UP',
    'TW_COLOR_DOWN',
    'TW_COLOR_NEUTRAL',
    'FUTURES_TAX_RATE',
    'SPEC_STANDARD',
    'SPEC_SMALL',
    'INDEX_MULTIPLIERS',
    'format_tw_colored_value',
    'stock_futures_tick_size',
    'resolve_futures_contract_spec',
    'filter_stock_pool_futures',
    'evaluate_futures_trigger_and_pnl',
    'canonical_futures_tracking_key',
    'deduplicate_futures_tracking_signals',
]


def _safe_float(value: Any) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return False
    return str(value).strip().casefold() in {'true', '1', 'yes', 'y'}


def format_tw_colored_value(
    value: Any,
    *,
    prefix: str = '',
    suffix: str = '',
    digits: int = 2,
    show_sign: bool = True,
) -> dict[str, str]:
    """Format a numeric value using Taiwan red-up / green-down coloring."""
    num = _safe_float(value)
    if num is None:
        return {
            'text': '—',
            'color': TW_COLOR_NEUTRAL,
            'html': f'<span style="color:{TW_COLOR_NEUTRAL};">—</span>',
        }
    if num > 0:
        color = TW_COLOR_UP
    elif num < 0:
        color = TW_COLOR_DOWN
    else:
        color = TW_COLOR_NEUTRAL

    fmt = f'+,.{digits}f' if show_sign and num != 0 else f',.{digits}f'
    formatted = f'{num:{fmt}}'
    if '.' in formatted and digits > 0:
        formatted = formatted.rstrip('0').rstrip('.')
    if formatted == '-0':
        formatted = '0'
    text = f'{prefix}{formatted}{suffix}'
    return {
        'text': text,
        'color': color,
        'html': f'<span style="color:{color};">{html.escape(text)}</span>',
    }


def stock_futures_tick_size(price: Any) -> float | None:
    """Return the TAIFEX single-stock futures tick size matching app.py tiers."""
    num = _safe_float(price)
    if num is None or num <= 0:
        return None
    if num < 10:
        return 0.01
    if num < 50:
        return 0.05
    if num < 100:
        return 0.1
    if num < 500:
        return 0.5
    if num < 2500:
        return 1.0
    return 5.0


def filter_stock_pool_futures(
    stock_pool_df: pd.DataFrame | None,
    futures_universe_df: pd.DataFrame | None,
    *,
    include_small: bool = True,
    near_month_only: bool = True,
) -> pd.DataFrame:
    """Filter single-stock futures whose ``標的代號`` matches ``stock_pool_df['代號']``.

    Preserves exact ordering of ``stock_pool_df`` via ``_stock_pool_order``. When an
    underlying stock has both standard (2000 shares) and small (100 shares) futures,
    both are listed adjacently with standard placed before small.
    """
    if (
        stock_pool_df is None
        or futures_universe_df is None
        or not isinstance(stock_pool_df, pd.DataFrame)
        or not isinstance(futures_universe_df, pd.DataFrame)
        or stock_pool_df.empty
        or futures_universe_df.empty
        or '代號' not in stock_pool_df.columns
        or '標的代號' not in futures_universe_df.columns
    ):
        return pd.DataFrame()

    order_map: dict[str, int] = {}
    for raw_code in stock_pool_df['代號']:
        code = str(raw_code or '').strip().upper()
        if code and code not in order_map:
            order_map[code] = len(order_map)
    if not order_map:
        return pd.DataFrame()

    df = futures_universe_df.copy()
    df['_underlying_key'] = df['標的代號'].astype(str).str.strip().str.upper()
    mask = df['_underlying_key'].isin(order_map)

    # Strictly single-stock futures only (exclude index & ETF futures).
    if '商品類型' in df.columns:
        mask &= df['商品類型'].astype(str).str.strip() == '股票'
    if '指數期貨' in df.columns:
        mask &= ~df['指數期貨'].map(_is_truthy)
    if 'ETF期貨' in df.columns:
        mask &= ~df['ETF期貨'].map(_is_truthy)

    if not include_small and '小型期貨' in df.columns:
        mask &= ~df['小型期貨'].map(_is_truthy)

    filtered = df[mask].copy()
    if filtered.empty:
        return pd.DataFrame()

    if near_month_only:
        if '月份順位' in filtered.columns:
            ranks = pd.to_numeric(filtered['月份順位'], errors='coerce')
            filtered = filtered[ranks == 0].copy()
        elif '次月期貨' in filtered.columns:
            filtered = filtered[~filtered['次月期貨'].map(_is_truthy)].copy()
        elif '契約月份' in filtered.columns and '期貨代碼' in filtered.columns:
            filtered['_month_sort'] = filtered['契約月份'].astype(str).str.strip()
            min_months = filtered.groupby('期貨代碼')['_month_sort'].transform('min')
            filtered = filtered[filtered['_month_sort'] == min_months].copy()
            filtered = filtered.drop(columns=['_month_sort'])
        if filtered.empty:
            return pd.DataFrame()

    is_small_series = (
        filtered['小型期貨'].map(_is_truthy)
        if '小型期貨' in filtered.columns
        else pd.Series(False, index=filtered.index)
    )
    filtered['_stock_pool_order'] = filtered['_underlying_key'].map(order_map).astype(int)
    filtered['_is_small_int'] = is_small_series.astype(int)
    filtered['契約規格'] = is_small_series.map(lambda s: SPEC_SMALL if s else SPEC_STANDARD)
    filtered['乘數'] = is_small_series.map(lambda s: MULTIPLIER_SMALL if s else MULTIPLIER_STANDARD)
    filtered['期交稅率'] = FUTURES_TAX_RATE

    sort_cols = ['_stock_pool_order', '_is_small_int']
    if '月份順位' in filtered.columns:
        filtered['_month_rank_sort'] = pd.to_numeric(filtered['月份順位'], errors='coerce').fillna(0)
        sort_cols.append('_month_rank_sort')
    if '期貨代碼' in filtered.columns:
        sort_cols.append('期貨代碼')
    if '契約月份' in filtered.columns:
        sort_cols.append('契約月份')

    filtered = filtered.sort_values(sort_cols, ascending=True).reset_index(drop=True)
    drop_cols = [c for c in ('_underlying_key', '_is_small_int', '_month_rank_sort') if c in filtered.columns]
    return filtered.drop(columns=drop_cols)


def _normalize_contract_row(contract_row: Any) -> dict[str, Any]:
    if isinstance(contract_row, pd.Series):
        return contract_row.to_dict()
    if isinstance(contract_row, dict):
        return dict(contract_row)
    return dict(contract_row)


def _futures_root(row: dict[str, Any]) -> str:
    root = str(row.get('期貨代碼') or '').strip().upper()
    if root:
        return root
    contract_key = canonical_futures_tracking_key(row)
    return contract_key.split(':', 1)[0].strip().upper() if contract_key else ''


def resolve_futures_contract_spec(contract_row: dict[str, Any] | pd.Series) -> tuple[str, int]:
    """Return ``(spec_label, multiplier)`` for stock, index, or ETF futures contracts."""
    row = _normalize_contract_row(contract_row)
    root = _futures_root(row)
    product_type = str(row.get('商品類型') or '').strip()
    is_small = _is_truthy(row.get('小型期貨', False))
    raw_mult = _safe_float(row.get('乘數'))
    is_index = product_type == '指數' or _is_truthy(row.get('指數期貨', False)) or root in INDEX_MULTIPLIERS
    is_etf = product_type == 'ETF' or _is_truthy(row.get('ETF期貨', False))

    if is_index:
        # app.py stores margin-table placeholder `乘數=1` for index futures; prefer INDEX_MULTIPLIERS.
        multiplier = (
            int(raw_mult) if raw_mult is not None and raw_mult > 1
            else INDEX_MULTIPLIERS.get(root, 200)
        )
        return f'指數 ({multiplier}元/點)', multiplier
    if is_etf:
        multiplier = (
            int(raw_mult) if raw_mult is not None and raw_mult > 0
            else (MULTIPLIER_SMALL if is_small else MULTIPLIER_ETF_STANDARD)
        )
        return f'ETF ({multiplier:,}股)', multiplier

    multiplier = (
        int(raw_mult) if raw_mult is not None and raw_mult > 0
        else (MULTIPLIER_SMALL if is_small else MULTIPLIER_STANDARD)
    )
    spec = SPEC_SMALL if multiplier == MULTIPLIER_SMALL else SPEC_STANDARD
    return spec, multiplier


def evaluate_futures_trigger_and_pnl(
    contract_row: dict[str, Any] | pd.Series,
    live_price: Any,
    *,
    costs: dict[str, Any] | None = None,
    strategy_mode: str = '當沖',
    position_state: str | None = None,
) -> dict[str, Any]:
    """Evaluate a futures contract's triggers and simulated PnL on its own live price."""
    row = _normalize_contract_row(contract_row)
    contract_key = canonical_futures_tracking_key(row)
    underlying_code = str(row.get('標的代號', '')).strip().upper()
    root = _futures_root(row)
    product_type = str(row.get('商品類型') or '').strip()
    is_index = product_type == '指數' or _is_truthy(row.get('指數期貨', False)) or root in INDEX_MULTIPLIERS
    is_etf = product_type == 'ETF' or _is_truthy(row.get('ETF期貨', False))
    spec, multiplier = resolve_futures_contract_spec(row)
    raw_tax = _safe_float(row.get('期交稅率'))
    tax_rate = raw_tax if raw_tax is not None and raw_tax >= 0 else FUTURES_TAX_RATE

    direction = str(row.get('方向') or '偏多').strip()
    is_long = direction in ('多頭', '偏多')
    sign = 1 if is_long else -1

    price = _safe_float(live_price)
    entry = _safe_float(row.get('進場價'))
    target = _safe_float(row.get('目標價'))
    stop = _safe_float(row.get('停損價'))
    breakeven = _safe_float(row.get('保本價'))
    sim_entry = _safe_float(row.get('模擬進場價'))
    ref_price = price if (price is not None and price > 0) else entry
    raw_tick = _safe_float(row.get('跳動點'))
    if raw_tick is not None and raw_tick > 0:
        tick = raw_tick
    elif is_index:
        tick = INDEX_FIXED_TICK_SIZES.get(root, 1.0)
    elif is_etf:
        tick = (0.01 if ref_price < 50 else 0.05) if (ref_price is not None and ref_price > 0) else None
    else:
        tick = stock_futures_tick_size(ref_price)

    normalized_costs = model_tracking.normalize_costs(costs or row.get('成本設定'))
    strategy = '當沖' if strategy_mode == '當沖' else '波段'

    economics: dict[str, Any] | None = None
    if (
        entry is not None
        and stop is not None
        and target is not None
        and entry != stop
        and tick is not None
        and tick > 0
    ):
        econ_row = {
            '市場': '期貨',
            '方向': direction,
            '策略': strategy,
            '進場價': entry,
            '停損價': stop,
            '目標價': target,
            '跳動點': tick,
            '乘數': multiplier,
            '期交稅率': tax_rate,
            '成本設定': normalized_costs,
        }
        economics = model_tracking.entry_economics(econ_row, float(entry))

    pnl: dict[str, Any] | None = None
    pnl_entry = sim_entry if (sim_entry is not None and sim_entry > 0) else entry
    if price is not None and price > 0 and pnl_entry is not None and pnl_entry > 0:
        pnl_row = {
            '市場': '期貨',
            '方向': direction,
            '策略': strategy,
            '模擬進場價': float(pnl_entry),
            '乘數': multiplier,
            '期交稅率': tax_rate,
            '成本設定': normalized_costs,
        }
        pnl = model_tracking.trade_pnl(pnl_row, float(price))

    in_position = position_state == '模擬持倉' or sim_entry is not None
    if price is None or price <= 0:
        event, status = 'NO_DATA', '⚪ 資料不足'
    elif None in (entry, stop, target):
        event, status = 'NO_PLAN', '⚪ 無有效點位'
    elif in_position:
        if (is_long and price <= stop) or (not is_long and price >= stop):
            event, status = 'STOP_HIT', '🛑 觸及停損'
        elif breakeven is not None and ((is_long and price <= breakeven) or (not is_long and price >= breakeven)):
            event, status = 'BREAKEVEN_HIT', '🟡 觸及保本'
        elif (is_long and price >= target) or (not is_long and price <= target):
            event, status = 'TARGET_HIT', '🎯 觸及目標'
        else:
            event, status = 'HOLD', '🔵 持倉中'
    else:
        if (is_long and price <= stop) or (not is_long and price >= stop):
            event, status = 'INVALIDATED', '⛔ 條件失效'
        elif (is_long and price >= target) or (not is_long and price <= target):
            event, status = 'PASSED_TARGET', '⛔ 已過目標'
        elif (is_long and price >= entry) or (not is_long and price <= entry):
            event, status = 'TRIGGERED', '✅ 已觸發'
        else:
            risk = abs(entry - stop)
            dist = abs(entry - price)
            if risk > 0 and dist <= risk * 0.5:
                event, status = 'APPROACHING', '🟡 接近觸發'
            else:
                event, status = 'WAITING', '⚪ 等待'

    pnl_val = pnl['模擬損益'] if pnl is not None else None
    qty = normalized_costs['futures_contracts']
    notional = (pnl_entry * multiplier * qty) if (pnl_entry is not None and pnl_entry > 0) else None
    return_pct = (pnl_val / notional * 100.0) if (pnl_val is not None and notional) else None

    return {
        'contract_key': contract_key,
        'underlying_code': underlying_code,
        'spec': spec,
        'multiplier': multiplier,
        'tax_rate': tax_rate,
        'tick_size': tick,
        'live_price': price,
        'direction': direction,
        'strategy_mode': strategy,
        'event': event,
        'status': status,
        'economics': economics,
        'pnl': pnl,
        'pnl_display': format_tw_colored_value(pnl_val, suffix=' 元', digits=0),
        'return_pct_display': format_tw_colored_value(return_pct, suffix='%', digits=2),
    }


def canonical_futures_tracking_key(signal: dict[str, Any]) -> str:
    """Return the canonical futures contract tracking key (e.g. ``CDF:202701``)."""
    for field in ('契約鍵', '商品鍵', '標的', '代碼'):
        raw = str(signal.get(field) or '').strip()
        if raw:
            if raw.startswith('期貨|'):
                return raw.split('|', 1)[1].strip().upper()
            return raw.upper()
    return ''


def _normalize_existing_key(item: Any) -> str:
    if isinstance(item, tuple) and item:
        raw = str(item[0] or '').strip()
    else:
        raw = str(item or '').strip()
    if raw.startswith('期貨|'):
        raw = raw.split('|', 1)[1].strip()
    return raw.upper()


def _room_priority(signal: dict[str, Any]) -> int:
    source = str(signal.get('來源房間') or signal.get('計畫來源') or '').strip()
    if source in {'futures', '股期戰略室', '期貨戰略室'}:
        return 0
    if source in {'stock_linked_futures', '股票連動期貨'}:
        return 1
    return 2


def deduplicate_futures_tracking_signals(
    signals: list[dict[str, Any]] | None,
    quotes: dict[str, dict[str, Any]] | None,
    *,
    existing_keys: Iterable[Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Deduplicate futures tracking signals across rooms by canonical contract key.

    Standard (e.g. ``CDF:202701``) and small (e.g. ``QFF:202701``) contracts for the
    same underlying stock carry distinct contract keys and track independently. The
    same contract key appearing in both Futures Strategy Room and Stock Strategy Room
    maps to one single tracking record.
    """
    seen_existing = {
        _normalize_existing_key(item)
        for item in (existing_keys or ())
        if _normalize_existing_key(item)
    }

    chosen: dict[tuple[str, str, str], dict[str, Any]] = {}
    passthrough: list[dict[str, Any]] = []

    for raw_sig in signals or []:
        if not isinstance(raw_sig, dict):
            continue
        if raw_sig.get('市場') != '期貨' or raw_sig.get('選擇權腿'):
            passthrough.append(raw_sig)
            continue
        key = canonical_futures_tracking_key(raw_sig)
        if not key:
            passthrough.append(raw_sig)
            continue
        if key in seen_existing:
            continue
        strategy = str(raw_sig.get('策略') or '當沖')
        day = str(raw_sig.get('交易日') or '') if strategy == '當沖' else ''
        dedup_id = (key, strategy, day)
        sig_copy = dict(raw_sig)
        sig_copy.setdefault('商品鍵', key)
        sig_copy.setdefault('契約鍵', key)
        if dedup_id not in chosen:
            chosen[dedup_id] = sig_copy
        elif _room_priority(sig_copy) < _room_priority(chosen[dedup_id]):
            chosen[dedup_id] = sig_copy

    deduped_quotes: dict[str, dict[str, Any]] = {}
    for raw_key, quote in (quotes or {}).items():
        if not isinstance(quote, dict):
            continue
        key_text = str(raw_key or '').strip()
        if key_text.startswith('期貨|'):
            canonical_key = '期貨|' + key_text.split('|', 1)[1].strip().upper()
        else:
            canonical_key = key_text
        existing_q = deduped_quotes.get(canonical_key)
        if existing_q is None:
            deduped_quotes[canonical_key] = quote
            continue
        new_valid = bool(quote.get('有效'))
        old_valid = bool(existing_q.get('有效'))
        new_ts = str(quote.get('來源時間') or '')
        old_ts = str(existing_q.get('來源時間') or '')
        if (new_valid and not old_valid) or (new_valid == old_valid and new_ts > old_ts):
            deduped_quotes[canonical_key] = quote

    return passthrough + list(chosen.values()), deduped_quotes
