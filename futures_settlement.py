"""Settlement window, near/far spread, and rollover advice helpers for Taiwan futures.

No I/O, no network calls, and no hardcoded holiday table. Pass ``settlement_fn``
(e.g. ``app.get_near_month_futures_settlement``), ``holidays_fn`` (e.g.
``app.fetch_official_market_holidays``), or an explicit ``closed_dates`` set.
"""

from __future__ import annotations

import calendar
import html
import math
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

import pandas as pd

# Taiwan market color convention: red = up/profit/favorable, green = down/loss/unfavorable.
TW_COLOR_UP = '#ff7373'
TW_COLOR_DOWN = '#55d6a8'
TW_COLOR_NEUTRAL = '#94a3b8'

TZ_TAIPEI = ZoneInfo('Asia/Taipei')
SETTLEMENT_CUTOFF_TIME = dt_time(13, 30)
SPREAD_FLAT_THRESHOLD_PCT = 0.15
SPREAD_WIDE_THRESHOLD_PCT = 0.80


def _safe_float(value: Any) -> float | None:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _to_taipei_dt(value: datetime | date | str | None) -> datetime:
    if value is None:
        return datetime.now(TZ_TAIPEI)
    if isinstance(value, str):
        parsed = pd.Timestamp(value)
        if pd.isna(parsed):
            return datetime.now(TZ_TAIPEI)
        dt = parsed.to_pydatetime()
    elif isinstance(value, date) and not isinstance(value, datetime):
        dt = datetime.combine(value, dt_time.min)
    else:
        dt = value
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ_TAIPEI)
    return dt.astimezone(TZ_TAIPEI)


def _as_date(value: date | datetime | str) -> date:
    if isinstance(value, datetime):
        return value.astimezone(TZ_TAIPEI).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    return pd.Timestamp(value).date()


def _normalize_closed_dates(
    years: Iterable[int],
    *,
    holidays_fn: Callable[[int], Any] | None = None,
    closed_dates: Iterable[date | datetime | str] | None = None,
) -> set[date]:
    closed: set[date] = set()
    if closed_dates:
        for item in closed_dates:
            if item is not None:
                closed.add(_as_date(item))
    if holidays_fn is None:
        return closed
    for year in sorted({int(y) for y in years}):
        raw = holidays_fn(year)
        if not raw:
            continue
        if isinstance(raw, dict):
            for key, title in raw.items():
                title_text = str(title or '').strip()
                if title_text == '封關日':
                    continue
                if isinstance(key, tuple) and len(key) == 2:
                    month, day = int(key[0]), int(key[1])
                    closed.add(date(year, month, day))
                elif isinstance(key, (date, datetime, str)):
                    closed.add(_as_date(key))
        else:
            for item in raw:
                if isinstance(item, tuple) and len(item) == 2:
                    closed.add(date(year, int(item[0]), int(item[1])))
                elif item is not None:
                    closed.add(_as_date(item))
    return closed


def is_taiwan_trading_day(d: date, closed_dates: set[date]) -> bool:
    """Return True when ``d`` is a weekday and not in ``closed_dates``."""
    target = _as_date(d)
    if target.weekday() >= 5:
        return False
    return target not in closed_dates


def previous_trading_days(target: date, count: int, closed_dates: set[date]) -> list[date]:
    """Return the ``count`` trading days strictly before ``target`` in ascending order."""
    if count <= 0:
        return []
    cursor = _as_date(target)
    found: list[date] = []
    while len(found) < count:
        cursor -= timedelta(days=1)
        if is_taiwan_trading_day(cursor, closed_dates):
            found.append(cursor)
    found.reverse()
    return found


def _third_wednesday(year: int, month: int) -> date:
    wednesdays = [
        day for week in calendar.monthcalendar(year, month)
        if (day := week[calendar.WEDNESDAY]) != 0
    ]
    return date(year, month, wednesdays[2])


def _adjust_to_next_trading_day(d: date, closed_dates: set[date]) -> date:
    cursor = d
    while not is_taiwan_trading_day(cursor, closed_dates):
        cursor += timedelta(days=1)
    return cursor


def _next_month_ym(ym: str) -> str:
    text = str(ym or '').strip()
    if len(text) != 6 or not text.isdigit():
        return ''
    year, month = int(text[:4]), int(text[4:6])
    if month == 12:
        year, month = year + 1, 1
    else:
        month += 1
    return f'{year:04d}{month:02d}'


def _count_trading_days_between(start_date: date, end_date: date, closed_dates: set[date]) -> int:
    if start_date == end_date:
        return 0
    if start_date < end_date:
        count = 0
        cursor = start_date
        while cursor < end_date:
            cursor += timedelta(days=1)
            if is_taiwan_trading_day(cursor, closed_dates):
                count += 1
        return count
    count = 0
    cursor = end_date
    while cursor < start_date:
        cursor += timedelta(days=1)
        if is_taiwan_trading_day(cursor, closed_dates):
            count += 1
    return -count


def get_settlement_window_status(
    now_dt: datetime | date | str | None = None,
    *,
    settlement_fn: Callable[[datetime], date] | None = None,
    holidays_fn: Callable[[int], Any] | None = None,
    closed_dates: Iterable[date | datetime | str] | None = None,
) -> dict[str, Any]:
    """Evaluate whether ``now_dt`` (Asia/Taipei) is inside the 3-day settlement window.

    The settlement window comprises the active near-month settlement day (before
    13:30) and its previous 2 trading days (skipping weekends and official holidays).
    At or after 13:30 on settlement day, automatically switches to the next near
    month and reports ``rolled_after_close=True``.
    """
    now_tw = _to_taipei_dt(now_dt)
    today = now_tw.date()
    closed = _normalize_closed_dates(
        (today.year - 1, today.year, today.year + 1),
        holidays_fn=holidays_fn,
        closed_dates=closed_dates,
    )

    rolled_after_close = False
    if settlement_fn is not None:
        active_settlement = _as_date(settlement_fn(now_tw))
        morning_ref = datetime.combine(today, dt_time(9, 0), tzinfo=TZ_TAIPEI)
        morning_settlement = _as_date(settlement_fn(morning_ref))
        if now_tw.time() >= SETTLEMENT_CUTOFF_TIME and (
            morning_settlement == today and active_settlement > morning_settlement
        ):
            rolled_after_close = True
    else:
        current_settlement = _adjust_to_next_trading_day(
            _third_wednesday(today.year, today.month), closed
        )
        if today > current_settlement or (
            today == current_settlement and now_tw.time() >= SETTLEMENT_CUTOFF_TIME
        ):
            rolled_after_close = today == current_settlement and now_tw.time() >= SETTLEMENT_CUTOFF_TIME
            next_year = today.year + (1 if today.month == 12 else 0)
            next_month = 1 if today.month == 12 else today.month + 1
            active_settlement = _adjust_to_next_trading_day(
                _third_wednesday(next_year, next_month), closed
            )
        else:
            active_settlement = current_settlement

    near_month = f'{active_settlement.year:04d}{active_settlement.month:02d}'
    far_month = _next_month_ym(near_month)
    prev_two = previous_trading_days(active_settlement, 2, closed)
    window_dates = prev_two + [active_settlement]
    in_window = today in window_dates
    trading_days_to_settlement = _count_trading_days_between(today, active_settlement, closed)

    return {
        'in_window': in_window,
        'settlement_date': active_settlement,
        'near_month': near_month,
        'far_month': far_month,
        'trading_days_to_settlement': trading_days_to_settlement,
        'window_dates': window_dates,
        'rolled_after_close': rolled_after_close,
    }


def resolve_near_far_pair(
    universe_df: pd.DataFrame | None,
    root: str,
    near_month: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return ``(near_contract_dict, far_contract_dict)`` for a futures root."""
    if universe_df is None or not isinstance(universe_df, pd.DataFrame) or universe_df.empty:
        return None, None
    normalized_root = str(root or '').strip().upper()
    if not normalized_root or '期貨代碼' not in universe_df.columns or '契約月份' not in universe_df.columns:
        return None, None

    subset = universe_df[
        universe_df['期貨代碼'].astype(str).str.strip().str.upper() == normalized_root
    ].copy()
    if subset.empty:
        return None, None

    subset['_month_key'] = subset['契約月份'].astype(str).str.strip()
    if '月份順位' in subset.columns:
        subset['_rank_key'] = pd.to_numeric(subset['月份順位'], errors='coerce').fillna(999)
    else:
        subset['_rank_key'] = 999
    subset = subset.sort_values(['_month_key', '_rank_key'], ascending=[True, True])
    subset = subset.drop_duplicates(subset=['_month_key'], keep='first')

    ordered = [
        {k: v for k, v in rec.items() if not k.startswith('_')}
        for rec in subset.to_dict(orient='records')
    ]
    if not ordered:
        return None, None

    if near_month is not None and str(near_month).strip():
        target = str(near_month).strip()
        near_idx = next(
            (i for i, row in enumerate(ordered) if str(row.get('契約月份', '')).strip() == target),
            None,
        )
        if near_idx is None:
            return None, None
        near_row = ordered[near_idx]
        far_row = ordered[near_idx + 1] if near_idx + 1 < len(ordered) else None
        return near_row, far_row

    near_row = ordered[0]
    far_row = ordered[1] if len(ordered) > 1 else None
    return near_row, far_row


def _resolve_leg_price(
    trade_price: Any,
    bid: Any,
    ask: Any,
) -> tuple[float | None, str]:
    traded = _safe_float(trade_price)
    if traded is not None and traded > 0:
        return traded, 'trade'
    bid_val = _safe_float(bid)
    ask_val = _safe_float(ask)
    if bid_val is not None and ask_val is not None and bid_val > 0 and ask_val >= bid_val:
        return (bid_val + ask_val) / 2.0, 'mid'
    return None, 'none'


def _compact_number(value: float, max_digits: int = 2) -> str:
    text = f'{value:+,.{max_digits}f}' if value != 0 else '0'
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text


def compute_near_far_spread(
    near_price: Any,
    far_price: Any,
    *,
    far_bid: Any = None,
    far_ask: Any = None,
    near_bid: Any = None,
    near_ask: Any = None,
) -> dict[str, Any]:
    """Compute ``far - near`` spread and percentage with illiquid far-month fallbacks."""
    eff_near, near_source = _resolve_leg_price(near_price, near_bid, near_ask)
    eff_far, far_source = _resolve_leg_price(far_price, far_bid, far_ask)

    if far_source == 'none':
        warning = '遠月無成交價，流動性不足'
    elif far_source == 'mid':
        warning = '遠月無成交價，改用買賣中價估算（留意流動性）'
    elif near_source == 'none':
        warning = '近月無成交價，無法計算價差'
    elif near_source == 'mid':
        warning = '近月無成交價，改用買賣中價估算'
    else:
        warning = ''

    if eff_near is None or eff_far is None or eff_near <= 0:
        return {
            'spread': None,
            'spread_pct': None,
            'near_price_used': eff_near,
            'far_price_used': eff_far,
            'near_price_source': near_source,
            'far_price_source': far_source,
            'state': 'illiquid',
            'label': '流動性不足',
            'display': '—',
            'color': TW_COLOR_NEUTRAL,
            'liquidity_warning': warning or '遠月無成交價，流動性不足',
        }

    spread = round(eff_far - eff_near, 4)
    spread_pct = round((eff_far - eff_near) / eff_near * 100.0, 4)

    if spread > 0:
        state, label, color = 'contango', '正價差', TW_COLOR_UP
    elif spread < 0:
        state, label, color = 'backwardation', '逆價差', TW_COLOR_DOWN
    else:
        state, label, color = 'flat', '平價差', TW_COLOR_NEUTRAL

    display = f'{_compact_number(spread)} ({spread_pct:+.2f}%)' if spread != 0 else '0 (0.00%)'
    if far_source == 'mid':
        display += ' (中價)'

    return {
        'spread': spread,
        'spread_pct': spread_pct,
        'near_price_used': eff_near,
        'far_price_used': eff_far,
        'near_price_source': near_source,
        'far_price_source': far_source,
        'state': state,
        'label': label,
        'display': display,
        'color': color,
        'liquidity_warning': warning,
    }


def _extract_spread_item(item: dict[str, Any]) -> dict[str, Any]:
    nested = item.get('_spread_info') or item.get('spread_info')
    base = dict(nested) if isinstance(nested, dict) else {}
    root = str(item.get('root') or item.get('期貨代碼') or '').strip().upper()
    name = str(item.get('name') or item.get('名稱') or root).strip()
    near_month = str(item.get('near_month') or item.get('近月') or '').strip()
    far_month = str(item.get('far_month') or item.get('遠月') or '').strip()
    spread = _safe_float(item.get('spread', base.get('spread')))
    spread_pct = _safe_float(item.get('spread_pct', base.get('spread_pct')))
    far_source = str(item.get('far_price_source') or base.get('far_price_source') or ('trade' if spread is not None else 'none'))
    display = str(item.get('display') or base.get('display') or ('—' if spread is None else f'{_compact_number(spread)} ({spread_pct or 0:+.2f}%)'))
    warning = str(item.get('liquidity_warning') or base.get('liquidity_warning') or '')
    return {
        'root': root,
        'name': name,
        'near_month': near_month,
        'far_month': far_month,
        'spread': spread,
        'spread_pct': spread_pct,
        'far_price_source': far_source,
        'display': display,
        'liquidity_warning': warning,
    }


def build_rollover_advice(
    spread_items: list[dict[str, Any]],
    window_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate quantified rollover reminders, long/short advantage, and arbitrage advice."""
    status = window_status or {}
    days_left = status.get('trading_days_to_settlement')
    settle_date = status.get('settlement_date')
    near_m = status.get('near_month', '')
    far_m = status.get('far_month', '')
    settle_text = settle_date.strftime('%Y/%m/%d') if isinstance(settle_date, date) else str(settle_date or '—')

    if status.get('in_window'):
        day_label = '今日結算（13:30 前）' if days_left == 0 else f'距結算 {days_left} 個交易日'
        summary = f'結算轉倉視窗中｜{settle_text}（{day_label}）｜近月 {near_m} → 遠月 {far_m}'
    elif status.get('rolled_after_close'):
        summary = f'結算日 13:30 後已切換新近月 {near_m}（次月 {far_m}，下次結算 {settle_text}）'
    else:
        summary = f'非結算三日視窗｜下次結算 {settle_text}（近月 {near_m}）'

    structured: list[dict[str, Any]] = []
    html_rows: list[str] = []

    for raw in spread_items or []:
        if not isinstance(raw, dict):
            continue
        info = _extract_spread_item(raw)
        spread = info['spread']
        pct = info['spread_pct']
        far_source = info['far_price_source']
        abs_pct = abs(pct) if pct is not None else None

        if spread is None or far_source == 'none':
            regime = 'illiquid'
            regime_label = '遠月流動性不足'
            spread_color = TW_COLOR_NEUTRAL
            long_adv, long_color = '謹慎', TW_COLOR_NEUTRAL
            short_adv, short_color = '謹慎', TW_COLOR_NEUTRAL
            reminder = info['liquidity_warning'] or '遠月無成交價，流動性不足；避免市價轉倉。'
            arbitrage = '遠月流動性不足，勿掛市價單鎖價；評估近月平倉或等待委買賣價差收窄。'
        elif abs_pct is not None and abs_pct < SPREAD_FLAT_THRESHOLD_PCT:
            regime = 'flat'
            regime_label = '平價差'
            spread_color = TW_COLOR_NEUTRAL
            long_adv, long_color = '中性', TW_COLOR_NEUTRAL
            short_adv, short_color = '中性', TW_COLOR_NEUTRAL
            reminder = f'近遠月價差僅 {info["display"]}（低於 ±{SPREAD_FLAT_THRESHOLD_PCT:.2f}% 門檻），轉倉滑價風險低。'
            arbitrage = '價差貼近 0，無明顯跨月套利空間；優先以跨月價差委託單平穩換月。'
        elif spread > 0:
            regime = 'contango'
            is_wide = abs_pct is not None and abs_pct >= SPREAD_WIDE_THRESHOLD_PCT
            regime_label = '顯著正價差' if is_wide else '正價差'
            spread_color = TW_COLOR_UP
            long_adv, long_color = '不利（付成本）', TW_COLOR_DOWN
            short_adv, short_color = '有利（賺貼水）', TW_COLOR_UP
            reminder = (
                f'遠月高於近月 {info["display"]}；多單轉倉成本偏高，建議等回落或限價掛單。'
                if is_wide else
                f'遠月高於近月 {info["display"]}；多單轉倉須付出正價差，空單轉倉較有利。'
            )
            arbitrage = (
                '價差鎖定套利（顯著正價差）：可評估賣遠月／買近月鎖定正價差收斂，並以跨月價差單限價成交。'
                if is_wide else
                '可採跨月價差單鎖定買近賣遠價差；留意手續費、期交稅與雙邊滑價是否侵蝕利潤。'
            )
        else:
            regime = 'backwardation'
            is_wide = abs_pct is not None and abs_pct >= SPREAD_WIDE_THRESHOLD_PCT
            regime_label = '顯著逆價差' if is_wide else '逆價差'
            spread_color = TW_COLOR_DOWN
            long_adv, long_color = '有利（買折價）', TW_COLOR_UP
            short_adv, short_color = '不利（付成本）', TW_COLOR_DOWN
            reminder = (
                f'遠月低於近月 {info["display"]}；空單轉倉成本偏高，須留意除息折價影響。'
                if is_wide else
                f'遠月低於近月 {info["display"]}；多單轉倉可買較便宜遠月，空單轉倉較不利。'
            )
            arbitrage = (
                '價差鎖定套利（顯著逆價差）：可評估買遠月／賣近月鎖定逆價差收斂，除息季須先扣除預期息值。'
                if is_wide else
                '可採跨月價差單鎖定買遠賣近價差；確認標的是否接近除權息日以免誤判逆價差。'
            )

        if far_source == 'mid' and spread is not None:
            reminder += '（遠月採買賣中價估算）'

        item_out = {
            **info,
            'regime': regime,
            'regime_label': regime_label,
            'spread_color': spread_color,
            'long_advantage': long_adv,
            'long_color': long_color,
            'short_advantage': short_adv,
            'short_color': short_color,
            'reminder': reminder,
            'arbitrage': arbitrage,
        }
        structured.append(item_out)

        title = html.escape(f'{info["name"]} ({info["root"]})' if info['name'] and info['name'] != info['root'] else info['root'])
        pair_txt = html.escape(f'{info["near_month"]} → {info["far_month"]}'.strip(' →'))
        html_rows.append(
            '<div style="border-top:1px solid rgba(148,163,184,0.22);padding:8px 0;font-size:13px;line-height:1.5;">'
            f'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:baseline;">'
            f'<strong>{title}</strong>'
            f'<span style="color:{TW_COLOR_NEUTRAL};font-size:12px;">{pair_txt}</span>'
            f'<span style="color:{spread_color};font-weight:700;">{html.escape(regime_label)} {html.escape(info["display"])}</span>'
            f'<span>多單：<span style="color:{long_color};font-weight:600;">{html.escape(long_adv)}</span></span>'
            f'<span>空單：<span style="color:{short_color};font-weight:600;">{html.escape(short_adv)}</span></span>'
            '</div>'
            f'<div style="color:#cbd5e1;margin-top:2px;">提醒：{html.escape(reminder)}</div>'
            f'<div style="color:#cbd5e1;">套利／操作：{html.escape(arbitrage)}</div>'
            '</div>'
        )

    body_html = ''.join(html_rows) if html_rows else (
        f'<div style="color:{TW_COLOR_NEUTRAL};font-size:13px;padding:4px 0;">目前無可配對的近遠月契約資料。</div>'
    )
    panel_html = (
        '<div style="border:1px solid rgba(148,163,184,0.35);border-radius:10px;'
        'padding:10px 14px;background:rgba(15,23,42,0.55);margin-top:8px;">'
        f'<div style="font-weight:700;font-size:14px;margin-bottom:4px;">📅 {html.escape(summary)}</div>'
        f'<div style="font-size:12px;color:{TW_COLOR_NEUTRAL};margin-bottom:6px;">'
        f'顏色慣例：<span style="color:{TW_COLOR_UP};">紅字＝上漲／有利／正價差</span>　'
        f'<span style="color:{TW_COLOR_DOWN};">綠字＝下跌／不利／逆價差</span>　'
        f'<span style="color:{TW_COLOR_NEUTRAL};">灰字＝中性／流動性不足</span>'
        '</div>'
        f'{body_html}'
        '</div>'
    )

    return {
        'summary': summary,
        'items': structured,
        'html': panel_html,
    }


def _quote_overlay(raw_quote: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw_quote, dict):
        return {}
    overlay: dict[str, Any] = {}
    price = _safe_float(raw_quote.get('收盤價', raw_quote.get('價格')))
    bid = _safe_float(raw_quote.get('買價', raw_quote.get('bid')))
    ask = _safe_float(raw_quote.get('賣價', raw_quote.get('ask')))
    if price is not None:
        overlay['收盤價'] = price
    if bid is not None:
        overlay['買價'] = bid
    if ask is not None:
        overlay['賣價'] = ask
    for col in ('報價時間', '當日成交口數', '未平倉量', '資料狀態', '漲跌幅'):
        if col in raw_quote and raw_quote[col] is not None:
            overlay[col] = raw_quote[col]
    return overlay


_FAR_ROW_OVERRIDDEN_KEYS = {
    '契約鍵', '契約月份', '月份順位', '次月期貨', '收盤價', '開盤價', '當日高', '當日低',
    '漲跌幅', '當日漲停價', '當日跌停價', '所需保證金', '維持保證金', '買價', '賣價',
    '當日成交口數', '未平倉量', '量倉比', '買賣價差', '報價時間', '契約最後交易日',
    '方向', '訊號狀態', '進出場點位', '進場價', '停損價', '目標價', '保本價', '觸發條件',
    '信心分', '信心判讀', '_信心明細', '_附加可記錄',
    '_提示狀態', '_提示摘要', '_預判階段', '_計畫可執行性', '模擬進場價', '保利價',
}


def expand_settlement_paired_rows(
    near_rows_df: pd.DataFrame | None,
    universe_df: pd.DataFrame | None,
    window_status: dict[str, Any] | None,
    *,
    live_quotes: dict[str, dict[str, Any]] | None = None,
) -> pd.DataFrame:
    """Pair near-month rows with their adjacent far-month leg during the settlement window.

    Each pair shares ``_pair_group_id`` and ``_pair_order`` with ``_leg_role`` set to
    ``'近月'`` or ``'遠月'`` and ``_pair_leg_order`` (``0`` / ``1``) so downstream sorting
    keeps pairs together in the original input order. Outside the settlement window,
    returns a copy of ``near_rows_df`` unchanged.
    """
    if near_rows_df is None or not isinstance(near_rows_df, pd.DataFrame):
        return pd.DataFrame()
    if near_rows_df.empty:
        return near_rows_df.copy()

    status = window_status or {}
    if not status.get('in_window'):
        return near_rows_df.copy().reset_index(drop=True)

    quotes = live_quotes or {}
    output_rows: list[dict[str, Any]] = []
    seen_group_ids: dict[str, int] = {}

    for pair_order, row in enumerate(near_rows_df.to_dict(orient='records')):
        root = str(row.get('期貨代碼', '')).strip().upper()
        near_month = str(row.get('契約月份') or status.get('near_month') or '').strip()
        base_group_id = f'{root}:{near_month}' if root else str(row.get('契約鍵', 'pair'))
        count = seen_group_ids.get(base_group_id, 0)
        seen_group_ids[base_group_id] = count + 1
        pair_group_id = base_group_id if count == 0 else f'{base_group_id}#{count}'

        near_meta, far_meta = resolve_near_far_pair(universe_df, root, near_month=near_month or None)
        near_key = str(row.get('契約鍵') or (near_meta or {}).get('契約鍵') or '').strip()
        near_quote = _quote_overlay(quotes.get(near_key))
        near_row = {**row, **near_quote}

        far_row: dict[str, Any] | None = None
        if far_meta is not None:
            far_key = str(far_meta.get('契約鍵') or '').strip()
            far_quote = _quote_overlay(quotes.get(far_key))
            far_row = {
                k: v for k, v in row.items()
                if k not in _FAR_ROW_OVERRIDDEN_KEYS
            }
            far_row.update(far_meta)
            far_row.update(far_quote)
            far_row['次月期貨'] = True
            far_row['訊號狀態'] = '📅 遠月配對'

        spread_info = compute_near_far_spread(
            near_row.get('收盤價'),
            far_row.get('收盤價') if far_row is not None else None,
            far_bid=far_row.get('買價') if far_row is not None else None,
            far_ask=far_row.get('賣價') if far_row is not None else None,
            near_bid=near_row.get('買價'),
            near_ask=near_row.get('賣價'),
        )

        near_row.update({
            '_pair_order': pair_order,
            '_pair_group_id': pair_group_id,
            '_leg_role': '近月',
            '_pair_leg_order': 0,
            '近遠月價差': spread_info['display'],
            '_spread_info': spread_info,
        })
        output_rows.append(near_row)

        if far_row is not None:
            far_row.update({
                '_pair_order': pair_order,
                '_pair_group_id': pair_group_id,
                '_leg_role': '遠月',
                '_pair_leg_order': 1,
                '近遠月價差': spread_info['display'],
                '_spread_info': spread_info,
            })
            output_rows.append(far_row)

    return pd.DataFrame(output_rows).reset_index(drop=True)
