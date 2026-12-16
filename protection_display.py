"""Read-only display of model protection levels."""
from model_tracking import number, protection_tick, trade_pnl


def protection_label(row, reference=None):
    options = bool(row.get('選擇權腿'))
    value = number(reference if reference is not None else row.get('保利淨額' if options else '保利價'))
    if value is None:
        return '保'
    if options:
        return '🟡防' if value < 0 else '🔵本' if value == 0 else '🔴保'
    direction = row.get('方向')
    fill = number(row.get('模擬進場價'))
    if fill is None or direction not in ('多頭', '偏多', '空頭', '偏空'):
        return '🟡防' if row.get('保利狀態') == '縮減風險' else '保'
    sign = 1 if direction in ('多頭', '偏多') else -1
    if sign * (value - fill) < 0:
        return '🟡防'
    try:
        slip = row['跳動點'] * row['成本設定']['slippage_ticks']
        price = value - sign * slip
        # At a stock tick boundary the preceding long tick uses the lower band.
        tick = protection_tick(row, value - 1e-8 if sign > 0 else value)
        current = trade_pnl(row, price)
        previous = trade_pnl(row, price - sign * tick)
    except (KeyError, TypeError, ValueError):
        return '保'  # Legacy records without a verifiable cost basis.
    if not current or not previous:
        return '保'
    if current['模擬損益'] < 0:
        return '🟡防'
    if current['模擬損益'] == 0 or previous['模擬損益'] < 0:
        return '🔵本'
    return '🔴保'
