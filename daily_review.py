"""Read-only review of the current model report, with no additional IO."""

from collections import defaultdict
from statistics import mean, median

import model_tracking
from model_tracking import number, stamp


def verified_close(row):
    # Streamlit can reload the UI before the cached writer module is replaced.
    check = getattr(model_tracking, 'verified_close', None)
    if check is not None:
        return check(row)
    return model_tracking.trade_display(row)['績效分類'] == '完整驗證'


def alignment(row):
    # Index and option signals formerly stored direction itself as market bias.
    if row.get('計畫來源') in ('指數操作計畫', '選擇權操作計畫'):
        aligned = row.get('短波共振')
        return {True: '短波共振', False: '短波未共振'}.get(aligned, '未提供')
    sides = {'多': 1, '多頭': 1, '偏多': 1, '空': -1, '空頭': -1, '偏空': -1}
    bias, direction = sides.get(row.get('市場環境')), sides.get(row.get('方向'))
    if not bias or not direction:
        return '中性或未提供'
    return '順勢' if bias == direction else '逆勢'


def review(records, day):
    rows = [r for r in records if r.get('交易日') == day]
    entered = [r for r in rows if r.get('模擬進場價') is not None and not r.get('重複持倉隔離')]
    closed = sorted((r for r in rows if verified_close(r)),
                    key=lambda r: (r.get('結案時間', ''), r.get('交易ID', '')))
    equity = peak = drawdown = streak = longest = 0
    durations, givebacks, costs, gross = [], [], [], []
    groups = defaultdict(list)
    lost = winners = 0
    for r in closed:
        pnl = float(r['模擬損益'])
        winners += pnl > 0
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
        streak = streak + 1 if r.get('出場原因') == '停損' else 0
        longest = max(streak, longest)
        start, end = stamp(r.get('進場時間')), stamp(r.get('結案時間'))
        if start is not None and end is not None and end >= start:
            durations.append((end - start).total_seconds() / 60)
        mfe, result = number(r.get('MFE(R)')), number(r.get('結果(R)'))
        if mfe is not None and result is not None:
            givebacks.append(max(0., mfe - result))
            lost += mfe >= 1 and pnl < 0
        cost, gain = number(r.get('交易成本')), number(r.get('毛損益'))
        if cost is not None and gain is not None:
            costs.append(cost)
            gross.append(gain)
        ordinal = number(r.get('進場次數'))
        for field, label in (
            ('進場時段', start.strftime('%H:00') if start is not None else '未提供'),
            ('方向', r.get('方向')),
            ('盤勢', alignment(r)),
            ('進場順序', ('首次' if ordinal == 1 else '再次') if ordinal else '未提供'),
            ('出場', r.get('出場原因')),
            ('計畫', r.get('計畫類型')),
        ):
            groups[field, label or '未提供'].append(pnl)
        if r.get('市場') == '股票' and r.get('策略') == '當沖':
            if start:
                groups['股票時段', '尾盤' if start.hour >= 13 else '午盤' if start.hour == 12 and start.minute >= 30 else '一般'].append(pnl)
            if mfe is not None and mfe >= .5:
                groups['股票浮盈達半R', '轉虧' if pnl < 0 else '未轉虧'].append(pnl)
            if ordinal and ordinal > 1:
                groups['股票再入', str(int(ordinal)) + '次'].append(pnl)
    details = [{'分類': key, '項目': label, '有效筆數': len(values),
                '勝率(%)': round(100 * sum(v > 0 for v in values) / len(values), 2),
                '淨損益': round(sum(values), 2), '每筆平均': round(mean(values), 2)}
               for (key, label), values in sorted(groups.items())]
    absolute = sum(map(abs, gross))
    return dict(entered=len(entered), gaps=sum(bool(r.get('資料缺口')) for r in entered),
                isolated=sum(bool(r.get('重複持倉隔離')) for r in rows),
                pending=sum(r.get('狀態') == '已平倉' and r.get('識別版本') == 2
                            and not r.get('同步確認') for r in entered),
                count=len(closed), wins=winners, net=equity, drawdown=drawdown, streak=longest,
                gross=sum(gross), fees=sum(costs), cost_count=len(costs),
                ratio=100 * sum(costs) / absolute if absolute else None,
                minutes=median(durations) if durations else None, timed=len(durations),
                giveback=mean(givebacks) if givebacks else None, measured=len(givebacks),
                lost=lost, details=details)


def render_review(st, records):
    panel = st.expander('📊 每日復盤', key='daily_model_review', on_change='rerun')
    if not panel.open:
        return
    with panel:
        days = sorted({r['交易日'] for r in records if r.get('交易日')}, reverse=True)
        if not days:
            st.caption('目前篩選範圍內沒有交易紀錄。')
            return
        day = st.selectbox('計畫交易日', days, format_func=lambda d: d.replace('-', '/'))
        r = review(records, day)
        st.caption(f"進場 {r['entered']}｜有缺口 {r['gaps']}｜結案待同步 {r['pending']}｜另隔離 {r['isolated']}")
        if not r['count']:
            st.caption('尚無完整驗證結案，暫不計算勝率及損益。')
            return
        st.markdown(f"**有效 {r['count']} 筆｜勝率 {100*r['wins']/r['count']:.2f}%｜淨損益 {r['net']:+,.2f} 元**")
        st.caption(f"最大回撤 {r['drawdown']:,.2f} 元｜最長連續停損 {r['streak']} 筆")
        if r['cost_count']:
            ratio = f"{r['ratio']:.2f}%" if r['ratio'] is not None else '—'
            st.caption(f"毛損益 {r['gross']:+,.2f} 元｜稅費 {r['fees']:,.2f} 元｜占各筆毛損益絕對值合計 {ratio}（{r['cost_count']} 筆）")
        if r['timed']:
            st.caption(f"持倉中位數 {r['minutes']:.2f} 分鐘（{r['timed']} 筆）")
        if r['measured']:
            st.caption(f"平均浮盈回吐 {r['giveback']:.2f}R｜曾達 1R 後淨虧 {r['lost']} 筆（可計算 {r['measured']} 筆）")
        st.caption('沿用上方篩選與計畫交易日，按結案順序計算。浮盈使用標的點位，滑價已反映於成交價。各分類分別統計，請勿加總。')
        import pandas as pd
        tf_map = {'短波5分K': '5M', '日線／15分K': '15M', '日線／60分K': '60M'}
        tf_colors = {'5M': '#38bdf8', '15M': '#c084fc', '60M': '#fb923c'}
        detail_df = pd.DataFrame(r['details'])
        if '項目' in detail_df.columns:
            detail_df['項目'] = detail_df['項目'].map(lambda v: tf_map.get(str(v).strip(), v))
            styled_details = detail_df.style.map(
                lambda v: f'color: {tf_colors[str(v).strip().upper()]}; font-weight: 700'
                if str(v).strip().upper() in tf_colors else '',
                subset=['項目'],
            )
            st.dataframe(styled_details, hide_index=True, width='stretch')
        else:
            st.dataframe(detail_df, hide_index=True, width='stretch')
