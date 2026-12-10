"""Daily-candle diagnostics for stock preopen forecasts."""
from collections import Counter, defaultdict

import pandas as pd

from model_tracking import number


def preopen_profile(history, atr):
    daily = history.tail(10)
    daily = daily[(daily['High'] >= daily['Low']) & (daily['Low'] > 0) & (daily['Close'] > 0)]
    spread = daily['High'] - daily['Low']
    bars = [(pd.Timestamp(day).date().isoformat(), float(row.High), float(row.Low))
            for day, row in daily[['High', 'Low']].iterrows()]
    profile = {'bars': bars}
    if len(bars) < 5:
        return profile
    for count in (5, 10):
        sample = spread.tail(count)
        if len(sample) == count:
            profile[f'近{count}日平均振幅'] = round(float(sample.mean()), 4)
            profile[f'近{count}日振幅中位數'] = round(float(sample.median()), 4)
    normalized = spread / daily['Close'].where(daily['Close'] > 0)
    profile['近5日振幅中位數(%)'] = round(float(normalized.tail(5).median()) * 100, 4)
    # Round away subtraction noise at the inclusive 1.2% boundary.
    profile['低振幅日占比(%)'] = round(float((normalized.round(12) <= .012).mean()) * 100, 1)
    if atr and atr > 0:
        profile['近期振幅／ATR14'] = round(profile['近5日振幅中位數'] / atr, 4)
    if 'Volume' in daily:
        reference = daily['Volume'].iloc[:-1].median()
        latest = daily['Volume'].iloc[-1]
        if pd.notna(reference) and reference > 0 and pd.notna(latest) and latest >= 0:
            profile['成交量比'] = round(float(latest / reference), 3)
    return profile


def preopen_risk_labels(profile):
    flags = []
    ratio = profile.get('近期振幅／ATR14')
    recent = profile.get('近5日振幅中位數(%)')
    typical = profile.get('近5日振幅中位數')
    low = (recent is not None and recent <= 1.2 or ratio is not None and ratio <= .60)
    if low:
        flags.append('振幅不足')
        if (number(profile.get('成交量比')) or 0) >= 1.5 or (number(profile.get('週轉率(%)')) or 0) >= 5:
            flags.append('高量低振幅')
    if recent is not None and recent >= 6 or ratio is not None and ratio >= 1.35:
        flags.append('波動過大')
    if typical is not None and '進場距離(點)' in profile:
        if profile['進場距離(點)'] > typical:
            flags.append('進場距離偏遠')
        if profile['停利距離(點)'] > 1.25 * typical:
            flags.append('停利可達性偏低')
    return flags


def preopen_report(opening, records, diagnostics):
    """Compare preopen marks with observed sessions and confirmed simulations."""
    def key(row):
        return (row['交易日'], row.get('商品鍵', row.get('代碼')))

    trades = defaultdict(list)
    for row in records:
        if row.get('市場') == '股票' and row.get('策略') == '當沖':
            trades[key(row)].append(row)
    intraday = [row for row in diagnostics if row.get('評估階段', '盤中') == '盤中' and row.get('計畫類型') == '股票當沖']
    observed = {key(row) for row in intraday}
    released = {key(row) for row in intraday if row.get('進場許可') == '有效'}

    def percent(value, count):
        return round(value / count * 100, 2) if count else None

    def comparison(rows, version, group):
        scores = Counter(row['預判分級'] for row in rows)
        measured_entry = [row['進場點位觸及'] for row in rows if row.get('進場點位觸及') is not None]
        measured_target = [row['停利點位觸及'] for row in rows if row.get('停利點位觸及') is not None]
        monitored = [row for row in rows if key(row) in observed or key(row) in trades]
        outcomes = [pnl for row in monitored for trade in trades[key(row)]
                    if trade.get('狀態') == '已平倉' and not trade.get('資料缺口')
                    and (trade.get('識別版本') != 2 or trade.get('同步確認'))
                    and (pnl := number(trade.get('模擬損益'))) is not None]
        return {'盤前版本': version, '分組': group, '評估數': len(rows),
                '有效預判數': scores['開盤參考'], '有效預判率(%)': percent(scores['開盤參考'], len(rows)),
                '候選預判數': scores['候選預判'], '候選預判率(%)': percent(scores['候選預判'], len(rows)),
                '無法建立數': scores['無法建立預判'], '已核對日K': len(measured_entry),
                '進場點位觸及率(%)': percent(sum(measured_entry), len(measured_entry)),
                '停利點位觸及率(%)': percent(sum(measured_target), len(measured_target)),
                '盤中監控樣本': len(monitored),
                '盤中放行率(%)': percent(sum(key(row) in released or any(t.get('模擬進場價') is not None for t in trades[key(row)])
                                         for row in monitored), len(monitored)),
                '盤中記錄進場率(%)': percent(sum(any(t.get('模擬進場價') is not None for t in trades[key(row)]) for row in monitored), len(monitored)),
                '完整交易數': len(outcomes), '完整交易勝率(%)': percent(sum(pnl > 0 for pnl in outcomes), len(outcomes)),
                '完整交易淨損益': sum(outcomes)}

    versions = defaultdict(list)
    for row in opening:
        versions[row.get('策略版本', '')].append(row)
    comparisons, warnings, shapes, reasons = [], [], [], []
    for version, rows in sorted(versions.items()):
        comparisons.append(comparison(rows, version, '總覽'))
        low_rows = [row for row in rows if '振幅不足' in row.get('風險標示', ())]
        if low_rows:
            comparisons.append(comparison(low_rows, version, '振幅不足'))
        others = [row for row in rows if '振幅不足' not in row.get('風險標示', ())]
        if others:
            comparisons.append(comparison(others, version, '未標示振幅不足'))
        for flag, count in Counter(flag for row in rows for flag in row.get('風險標示', ())).items():
            warnings.append({'盤前版本': version, '標示': flag, '數量': count, '占評估數(%)': percent(count, len(rows))})
        for kind in sorted({row['策略類型'] for row in rows}):
            group = [row for row in rows if row['策略類型'] == kind]
            found = sum(row['預判分級'] != '無法建立預判' for row in group)
            shapes.append({'盤前版本': version, '策略型態': kind, '評估數': len(group), '有點位': found,
                           '預判產出率(%)': percent(found, len(group)),
                           '占總評估數(%)': percent(found, len(rows))})
        for (status, reason), count in Counter((row['預判分級'], row['未建立原因'])
                                              for row in rows if row.get('未建立原因')).items():
            reasons.append({'盤前版本': version, '預判分級': status, '原因': reason, '數量': count})
    return comparisons, warnings, shapes, reasons
