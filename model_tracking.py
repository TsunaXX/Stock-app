"""Evidence-based simulation on existing quotes; one local writer, atomic cloud merge."""
import hashlib
import io
import json
import logging
import math
import queue
import sqlite3
import threading
import time
from concurrent.futures import Future
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING, ROUND_FLOOR
from zoneinfo import ZoneInfo

import pandas as pd
import re
import requests

import short_wave_v4 as wave4
import stock_day
import futures_day
import index_policy
import index_rt

logger = logging.getLogger(__name__)

VERSION = 'V1.2'
PROTECTION_POLICY = 'balanced-1R-v1'
TZ = ZoneInfo('Asia/Taipei')
ACTIVE = {'等待進場', '模擬持倉', '監控中斷', '資料不足'}
DEFAULT_COSTS = {'stock_shares': 1000, 'stock_discount': 2.8, 'stock_min_fee': 20,
                 'futures_contracts': 1, 'futures_fee': 10, 'slippage_ticks': 1}


def sheet_transport_is_retryable(error):
    if isinstance(error, (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)):
        return True
    return (isinstance(error, requests.HTTPError) and error.response is not None
            and error.response.status_code in (408, 429, 500, 502, 503, 504))


def normalize_costs(values):
    values = values if isinstance(values,dict) else {}
    result = {}
    for key,default in DEFAULT_COSTS.items():
        value = number(values.get(key, default))
        minimum = .1 if key == 'stock_discount' else (1 if key in ('stock_shares','futures_contracts') else 0)
        maximum = 10 if key == 'stock_discount' else 10000000
        value = value if value is not None and minimum <= value <= maximum else default
        result[key] = value if key == 'stock_discount' else int(value)
    return result


def stamp(value):
    try:
        dt = pd.Timestamp(value)
        if pd.isna(dt):
            return None
        return dt.tz_localize('Asia/Taipei') if dt.tzinfo is None else dt.tz_convert('Asia/Taipei')
    except (ValueError, TypeError, OverflowError):
        return None


def model_date_column_format(column):
    if column.endswith(('交易日', '資料日', '日期', '到期日', '結算日')):
        return '%Y/%m/%d'
    if column.endswith(('時間', '時間戳記')):
        return '%Y/%m/%d %H:%M:%S'
    return None


def model_date_text(value, date_format):
    moment = stamp(value)
    return moment.strftime(date_format) if moment is not None else ''


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def option_tick(price):
    """TXO premium ticks, not the underlying index tick."""
    return next((tick for ceiling, tick in ((10, .1), (50, .5), (500, 1), (1000, 5))
                 if price < ceiling), 10)


def option_fills(record, quote, opening):
    prices = quote.get('權利金證據', {})
    fills = {}
    for leg in record.get('選擇權腿', []):
        evidence = prices.get(leg['代碼'], {})
        price, source, trigger_time = number(evidence.get('價格')), stamp(evidence.get('來源時間')), stamp(quote.get('來源時間'))
        if (price is None or price <= 0 or source is None or trigger_time is None
                or not 0 <= (trigger_time - source).total_seconds() <= 2):
            return None
        sign = leg['買賣'] * (1 if opening else -1)
        fill = max(0, price + sign * option_tick(price) * record['成本設定']['slippage_ticks'])
        step = option_tick(fill)
        fills[leg['代碼']] = round((math.ceil(fill / step - 1e-9) if sign > 0 else math.floor(fill / step + 1e-9)) * step, 2)
    if len(fills) == 2:
        credit = -sum(leg['買賣'] * fills[leg['代碼']] for leg in record['選擇權腿'])
        raw_credit = -sum(leg['買賣'] * prices[leg['代碼']]['價格'] for leg in record['選擇權腿'])
        width = number(record.get('限定風險寬度'))
        if width is None or not 0 <= raw_credit <= width or (opening and not 0 <= credit < width):
            return None
    return fills


def trade_id(signal):
    if signal.get('識別版本') == 2 or str(signal.get('策略版本', '')).startswith('V1.2'):
        return hashlib.sha256(('execution-v2|' + plan_id(signal) + '|' + str(signal.get('前次執行ID', ''))).encode()).hexdigest()
    # Decimal spellings and different device receipt times cannot change identity.
    fields = [signal.get(k, '') for k in ('交易日', '市場', '商品鍵', '策略', '策略版本', '方向')]
    if signal.get('選擇權腿'):
        fields.append(json.dumps(signal['選擇權腿'], sort_keys=True, ensure_ascii=False))
    fields += [format(float(signal[k]), '.10g') for k in ('進場價', '停損價', '目標價')]
    return hashlib.sha256('|'.join(map(str, fields)).encode()).hexdigest()


def plan_labels(row):
    source = row.get('計畫來源')
    kind = row.get('計畫類型')
    if not source:
        if row.get('選擇權腿'):
            source = '選擇權操作計畫'
        elif kind in ('日線／15分K', '日線／60分K', '短波5分K') or str(row.get('商品鍵', '')).endswith(('|日線／15分K', '|日線／60分K', '|短波5分K')):
            source = '指數操作計畫'
        elif row.get('市場') in ('股票', '期貨') and not row.get('觸發商品'):
            source = '股期戰略室'
        else:
            source = '未確認'
    if not kind:
        kind = (str(row.get('市場', '')) + str(row.get('策略', '')) if source == '股期戰略室'
                else str(row.get('商品鍵', '')).rsplit('|', 1)[-1] if source == '指數操作計畫' else '未確認')
    return {'計畫來源': source, '計畫類型': kind}


def plan_id(signal):
    fields = {key: signal.get(key, '') for key in ('市場', '商品鍵', '策略', '策略版本', '方向', '到期時間')}
    fields.update(plan_labels(signal))
    if signal.get('短波鎖定') and signal.get('計畫發布時間'):
        fields['計畫發布時間'] = signal['計畫發布時間']
    fields['交易日'] = signal.get('交易日', '') if signal.get('策略') == '當沖' else ''
    if signal.get('失效重觸規則') == 'executable-reset-v1' and signal.get('重新觸發來源ID'):
        fields['重新觸發來源ID'] = signal['重新觸發來源ID']
    fields['選擇權腿'] = sorted(signal.get('選擇權腿', []), key=lambda leg: (leg['代碼'], leg['買賣']))
    return hashlib.sha256(('plan-v2|' + json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(',', ':'))).encode()).hexdigest()


def overlapping_positions(rows):
    """Existing short-wave lane or same plan execution only. Never merge unrelated legs."""
    groups = {}
    for row in rows:
        if (row.get('模擬進場價') is None or row.get('模擬出場價') is not None
                or row.get('暫定收盤') or row.get('到期未確認') or not row.get('進場時間')):
            continue
        if row.get('短波鎖定'):
            identity = ('wave', row['商品鍵'], row['交易日'])
        elif row.get('原始計畫ID') and row.get('進場次數'):
            identity = (trade_slot(row), row['原始計畫ID'], row['進場次數'])
        else:
            continue
        groups.setdefault(identity, {})[row['交易ID']] = row
    for group in groups.values():
        if len(group) < 2 or any(stamp(r['進場時間']) is None for r in group.values()):
            continue
        first, *others = sorted(group.values(), key=lambda r: (stamp(r['進場時間']), r['交易ID']))
        for row in others:
            yield row, first['交易ID']


def trade_slot(row):
    fields = [str(row.get(key, '')) for key in ('商品鍵', '市場', '策略', '策略版本', '方向')]
    if row.get('識別版本') == 2:
        fields += list(plan_labels(row).values())
    return '|'.join(fields)


def plan_scope(row):
    return '|'.join(str(row.get(key, '')) for key in ('市場', '商品鍵', '策略', '策略版本')) + '|' + '|'.join(plan_labels(row).values())


def _is_cross_room_futures_signal(row):
    return (
        isinstance(row, dict)
        and row.get('市場') == '期貨'
        and not row.get('選擇權腿')
        and not row.get('短波鎖定')
        and row.get('計畫來源') != '指數操作計畫'
        and not index_policy.policy(row)
    )


def _futures_contract_key(row):
    for field in ('契約鍵', '商品鍵', '標的'):
        value = str(row.get(field) or '').strip()
        if value:
            return value.upper()
    return ''


def _futures_room_priority(row):
    source = str(row.get('來源房間') or row.get('計畫來源') or '').strip()
    if source in ('futures', '股期戰略室', '期貨戰略室'):
        return 0
    if source in ('stock_linked_futures', '股票連動期貨'):
        return 1
    return 2


def _deduplicate_futures_batch(signals):
    if not signals:
        return signals
    passthrough = []
    chosen = {}
    for sig in signals:
        if not _is_cross_room_futures_signal(sig):
            passthrough.append(sig)
            continue
        key = _futures_contract_key(sig)
        if not key:
            passthrough.append(sig)
            continue
        strategy = str(sig.get('策略') or '當沖')
        day = str(sig.get('交易日') or '') if strategy == '當沖' else ''
        dedup_id = (key, strategy, day)
        normalized = sig if sig.get('商品鍵') else {**sig, '商品鍵': key}
        if dedup_id not in chosen or _futures_room_priority(normalized) < _futures_room_priority(chosen[dedup_id]):
            chosen[dedup_id] = normalized
    return passthrough + list(chosen.values())


def waiting(record, ts, category, reason):
    changed = record.get('最後進場等待原因') != reason or record.get('未進場分類') != category
    record.update({'來源時間': ts, '進場等待原因': reason, '最後進場等待原因': reason,
                   '最後進場等待時間': ts, '未進場分類': category})
    if changed:
        event(record, record['狀態'], ts, reason)


def event_count(row):
    archive = row.get('事件封存', {})
    return archive.get('事件數', 0) - archive.get('保留事件數', 0) + sum(value.get('次數', 1) for value in row.get('事件', []))


def merge_trades(remote, local):
    merged = {}
    for row in list(remote or []) + list(local or []):
        if not isinstance(row, dict) or not row.get('交易ID'):
            continue
        row = dict(row)
        old = merged.get(row['交易ID'])
        if old:
            incoming = row
            if old.get('事件封存') != incoming.get('事件封存') and (old.get('事件封存') or incoming.get('事件封存')):
                raise ValueError('事件封存格式須先核對；保留本機待同步')
            same_stream = incoming.get('串流識別') == old.get('串流識別')
            newer = (str(incoming.get('來源時間', '')), (number(incoming.get('最後序號')) or 0) if same_stream else 0, len(incoming.get('事件', []))) > (
                str(old.get('來源時間', '')), (number(old.get('最後序號')) or 0) if same_stream else 0, len(old.get('事件', [])))
            terminal = incoming.get('狀態') == '已平倉'
            old_terminal = old.get('狀態') == '已平倉'
            if terminal and old_terminal:
                chosen = min((old, incoming), key=lambda r: (bool(r.get('資料缺口')), str(r.get('結案時間', r.get('來源時間',''))), str(r.get('進場時間',''))))
            else:
                chosen = incoming if (newer and not old_terminal) or (terminal and not old_terminal) else old
            row = dict(chosen)
            row['資料缺口'] = bool(row.get('資料缺口')) if row.get('狀態') == '已平倉' else bool(old.get('資料缺口') or incoming.get('資料缺口'))
            if old.get('模擬進場價') is not None and incoming.get('模擬進場價') is not None and old['模擬進場價'] != incoming['模擬進場價']:
                row['資料缺口'] = True
                row['異常原因'] = '跨裝置模擬成交證據不一致，排除有效績效'
            if old.get('成本設定') != incoming.get('成本設定'):
                row['資料缺口'] = True
                row['異常原因'] = '跨裝置成本設定不一致，排除有效績效'
            first = min((old, incoming), key=lambda r: str(r.get('建立時間', '')))
            for key in ('建立時間', '指標快照', '成本設定', '訊號價', '市場環境', '觸發條件', '條件快照',
                        '預期整數觸發價', '觸發方式', '原始停損點數', '基準K棒時間', '窗口到期時間', '週期', '盤別', '即時鎖定'):
                if key in first:
                    row[key] = first[key]
            if row.get('識別版本') == 2:
                for key in ('進場價', '停損價', '目標價'):
                    row[key] = first[key]
            for key in ('最後進場等待原因', '最後進場等待時間', '訊號失效原因', '訊號失效時間', '未進場分類',
                        '失效原因', '紀錄成交價', '出場價', '實際R倍數'):
                value = incoming.get(key) or old.get(key)
                if not row.get(key) and value is not None:
                    row[key] = value
            stage_candidates = [str(item.get('執行階段') or '') for item in (old, incoming) if item.get('執行階段')]
            if stage_candidates:
                row['執行階段'] = max(stage_candidates, key=lambda s: index_rt.STAGE_ORDER.get(s, -1))
            causes = list(dict.fromkeys([value for item in (old, incoming) for value in item.get('資料缺口原因', [])]))
            if causes:
                row['資料缺口原因'] = causes
            events = {}
            for item in (old, incoming):
                for value in item.get('事件', []):
                    if not value.get('事件ID'):
                        continue
                    prior = events.get(value['事件ID'])
                    if prior is None or (str(value.get('結束時間', value['時間'])), value.get('次數', 1)) >= (str(prior.get('結束時間', prior['時間'])), prior.get('次數', 1)):
                        events[value['事件ID']] = value
            row['事件'] = sorted(events.values(), key=lambda e: e['時間'])
            row['事件數'] = event_count(row)
        row.update(plan_labels(row))
        if row.get('進場等待原因') and not row.get('最後進場等待原因'):
            row['最後進場等待原因'] = row['進場等待原因']
        for value in reversed(row.get('事件', [])):
            if value.get('狀態') == '訊號失效' and value.get('原因'):
                row.setdefault('訊號失效原因', value['原因'])
                row.setdefault('訊號失效時間', value['時間'])
                break
        if row.get('識別版本') == 2 and old:
            row['同步確認'] = bool(old.get('同步確認') or incoming.get('同步確認'))
            for key in ('重入解除', '重入來源時間', '重入最後序號', '重入串流識別', '重入前次累計成交量', '重入等待原因',
                        '新計畫解除', '新計畫來源時間', '新計畫最後序號', '新計畫串流識別', '新計畫前次累計成交量', '新訊號觸發狀態'):
                candidates = [item for item in (old, incoming) if key in item]
                if candidates:
                    row[key] = max(candidates, key=lambda item: str(item.get('新計畫來源時間' if key.startswith(('新計畫', '新訊號')) else '重入來源時間', '')))[key]
        restore_profit_protection(row)
        merged[row['交易ID']] = row
    return list(merged.values())



def invalidation_detail(record, reason):
    """Known invalidations have explicit meanings; prose containing 結束 is not a timeout."""
    # advance is fingerprinted; translate wording here without creating a new strategy version.
    if reason == '未進場前已越過停損或交易日已結束':
        stop, price = number(record.get('停損價')), number(record.get('最新價'))
        prices = f'（停損 {stop:.10g}，最新 {price:.10g}）' if stop is not None and price is not None else ''
        return '取消進場｜尚未成交，價格已觸及原停損防線' + prices, '進場前風險失效'
    if reason == '當沖交易日已結束；缺少收盤成交證據時不估算損益':
        return ('取消進場｜當沖交易日已結束，本次計畫未完成進場' if record.get('模擬進場價') is None else reason), '交易時段結束'
    if reason == '契約已到期；沒有結算或到期前平倉證據，不估算損益':
        return reason, '契約到期'
    return reason, '訊號失效'


def gap_reference_trade(row):
    """Saved fills with incomplete monitoring are estimates, never verified performance."""
    if (row.get('狀態') != '已平倉' or not row.get('資料缺口') or row.get('到期未確認')
            or str(row.get('異常原因', '')).startswith('跨裝置')):
        return False
    entered, closed = stamp(row.get('進場時間')), stamp(row.get('結案時間'))
    values = [number(row.get(key)) for key in ('模擬進場價','模擬出場價','毛損益','交易成本','模擬損益')]
    return (entered is not None and closed is not None and entered <= closed
            and all(value is not None for value in values)
            and values[3] >= 0 and math.isclose(values[2] - values[3], values[4], rel_tol=0, abs_tol=.01))


def reference_performance_rows(metrics):
    return [{'績效範圍': label, '交易數': metrics[count], '獲勝': metrics[wins], '虧損': metrics[losses],
             '勝率(%)': metrics[rate], '累積模擬損益': metrics[pnl]}
            for label,count,wins,losses,rate,pnl in (
                ('完整驗證','有效交易數','獲勝','虧損','勝率(%)','累積模擬損益'),
                ('缺口參考','缺口參考交易數','缺口參考獲勝','缺口參考虧損','缺口參考勝率(%)','缺口參考損益'),
                ('合併參考','合併參考交易數','合併參考獲勝','合併參考虧損','合併參考勝率(%)','合併參考損益'))]


def trade_display(record):
    """A read-only presentation of saved evidence, never a new fill or historical rewrite."""
    row = dict(record)
    state, entered = row.get('狀態'), row.get('模擬進場價') is not None
    gap = bool(row.get('資料缺口') or row.get('到期未確認') or state in ('監控中斷', '資料不足'))
    reason = row.get('訊號失效原因') or row.get('異常原因', '')
    preview = row.get('暫定收盤') or {}
    pnl = number(preview.get('模擬損益') if preview else row.get('模擬損益'))
    amount = f'{pnl:+,.2f}'.rstrip('0').rstrip('.') if pnl else '0'
    if not entered and reason == '未進場前已越過停損或交易日已結束':
        row['訊號失效原因'], row['未進場分類'] = invalidation_detail(row, reason)
    if state == '已平倉':
        cause = row.get('出場原因') or '原因待確認'
        status = '已出場（' + cause + '）' + ('⚠' if gap else '')
        confirmed = not gap and (row.get('識別版本') != 2 or row.get('同步確認')) and number(row.get('模擬損益')) is not None
        result = '已納入績效' if confirmed else ('績效未確認，不納入勝率與累積損益' if gap else '待同步確認，暫不納入績效')
        detail = cause + '出場｜' + (f'模擬淨損益 {amount} 元；' if pnl is not None else '') + result
    elif row.get('重複持倉隔離'):
        status, detail = '重複持倉已隔離', reason
    elif entered and preview:
        status = '已收盤（待核對）'
        detail = '永豐收盤成交｜' + (f'模擬淨損益 {amount} 元；' if pnl is not None else '') + '待官方收盤價核對'
        row.update({key: preview[key] for key in ('模擬出場價', '模擬損益', '結案時間') if key in preview})
    elif entered:
        status = '已進場' + ('⚠' if gap or state == '訊號失效' else '')
        if index_policy.rt_rules(row):
            detail = '已鎖定進場' if not gap and state != '訊號失效' else '已鎖定進場；行情證據有缺口，持倉／出場待確認'
        else:
            detail = '已確認模擬進場，尚未確認出場' if not gap and state != '訊號失效' else '已確認模擬進場；行情證據有缺口，持倉／出場待確認'
    elif state == '訊號失效':
        status = '取消進場'
        detail = row.get('訊號失效原因') or reason or ('訊號失效' if index_policy.rt_rules(row) else '原計畫失效，尚未模擬成交')
    else:
        status = '待進場' + ('⚠' if gap else '')
        if index_policy.rt_rules(row):
            detail = ('進場判定未確認｜成交證據不足' if gap else
                      row.get('最後進場等待原因') or row.get('進場等待原因') or '等待觸價')
        else:
            detail = ('進場判定未確認｜成交證據不足' if gap else
                      row.get('最後進場等待原因') or row.get('進場等待原因') or '等待有效進場條件及成交證據')
    if state != '已平倉' and row.get('計畫來源') == '股期戰略室' and row.get('策略') == '當沖':
        loss = number(row.get('成交停損淨損益', row.get('停損淨損益')))
        if loss is not None and loss < 0 and state != '訊號失效':
            detail += f'｜原停損估淨損 {abs(loss):,.0f} 元'
        if row.get('進場提醒'):
            detail += '｜' + row['進場提醒']
        if row.get('動能偏弱時間') and (number(row.get('MFE(R)')) or 0) < .15:
            detail += '｜動能偏弱'
    reference = gap_reference_trade(row)
    category = ('缺口參考' if reference else '完整驗證' if state == '已平倉' and confirmed else
                '待確認' if state == '已平倉' or row.get('暫定收盤') else '未結案')
    if reference:
        detail = detail.replace('績效未確認，不納入勝率與累積損益', '行情有缺口，已列入缺口參考績效')
    if entered:
        row['未進場分類'] = ''
    if row.get('計畫來源') == '指數操作計畫':
        if not row.get('週期'):
            row['週期'] = index_rt.display_timeframe(row)
        if row.get('預期整數觸發價') is None and number(row.get('進場價')) is not None:
            row['預期整數觸發價'] = int(round(number(row['進場價'])))
        if row.get('紀錄成交價') is None and number(row.get('模擬進場價')) is not None:
            row['紀錄成交價'] = row['模擬進場價']
        if row.get('原始停損點數') is None and number(row.get('進場價')) is not None and number(row.get('停損價')) is not None:
            row['原始停損點數'] = round(abs(number(row['進場價']) - number(row['停損價'])), 2)
        if row.get('實際R倍數') is None and number(row.get('結果(R)')) is not None:
            row['實際R倍數'] = row['結果(R)']
        if row.get('出場價') is None and number(row.get('模擬出場價')) is not None:
            row['出場價'] = row['模擬出場價']
        if state == '訊號失效' and not row.get('失效原因'):
            row['失效原因'] = row.get('訊號失效原因') or reason or '訊號失效'
    row.update({'交易狀態': status, '狀態說明': detail, '績效分類': category})
    return row


def gap_display(record, item):
    recovery = str(item.get('原因', '')).startswith('恢復追蹤')
    if not recovery and (item.get('狀態') not in ('監控中斷', '資料不足') or '暖機' in str(item.get('原因', ''))):
        return {}
    if not record.get('資料缺口'):
        return {}
    detected = stamp(item.get('時間'))
    entry, exit_time = stamp(record.get('進場時間')), stamp(record.get('結案時間'))
    if detected is None:
        stage = '時間待確認'
    elif exit_time is not None and detected > exit_time:
        stage = '出場後'
    elif entry is None or detected < entry:
        stage = '進場前'
    elif detected == entry or detected == exit_time:
        stage = '成交同時，先後待確認'
    else:
        stage = '持倉中'
    evidence = item.get('缺漏證據')
    evidence = evidence if isinstance(evidence, dict) else {}
    evidence = {**evidence, **{k: v for k, v in (item.get('缺口行情') or {}).items() if v is not None}}
    return {'缺口偵測階段': ('恢復時：' if recovery else '') + stage, '缺口前行情時間': evidence.get('前次來源時間'),
            '缺口後行情時間': evidence.get('目前來源時間'), '缺口前價': evidence.get('前次成交價'),
            '缺口後價': evidence.get('目前成交價'),
            '缺口前串流': evidence.get('前次串流識別', evidence.get('串流識別')),
            '缺口後串流': evidence.get('目前串流識別', evidence.get('串流識別')),
            '缺漏起序': evidence.get('缺漏起序'), '缺漏迄序': evidence.get('缺漏迄序'),
            '缺口前序號': evidence.get('前次序號'), '缺口後序號': evidence.get('目前序號'),
            '缺口間隔秒數': evidence.get('間隔秒數'), '缺口累計量差額': evidence.get('累計量差額')}


def event_message(record, item):
    """Explain an archived event without changing its original reason or identity."""
    reason = item.get('原因') or ''
    if item.get('狀態') == '訊號失效':
        return invalidation_detail(record, reason)[0]
    if not reason and item.get('狀態') == '已平倉':
        return trade_display(record)['狀態說明']
    if not reason and item.get('狀態') == '模擬持倉':
        return f"第 {record.get('進場次數', 1)} 次進場確認"
    return reason[:240] + '…（完整內容見原原因）' if len(reason) > 240 else reason


def event(record, state, ts, reason='', evidence=None, *, quote_context=None):
    if state == '訊號失效':
        reason, category = invalidation_detail(record, reason)
    if state in ('監控中斷', '資料不足') and record.get('資料缺口') and record.get('最近有效成交時間'):
        quote_context = {'前次來源時間': record['最近有效成交時間'], '前次成交價': record.get('最近有效成交價'), **(quote_context or {})}
    record['狀態'] = state
    record['來源時間'] = ts
    record['異常原因'] = reason
    if state == '訊號失效':
        record.update({'訊號失效原因': reason, '訊號失效時間': ts})
        if record.get('模擬進場價') is None:
            record['未進場分類'] = category
    if record.get('資料缺口') and reason and state in ('監控中斷', '資料不足'):
        causes = record.setdefault('資料缺口原因', [])
        if reason not in causes:
            causes.append(reason)
    if state in ('監控中斷', '資料不足') and record.get('模擬進場價') is None:
        record['未進場分類'] = '成交證據不足' if record.get('資料缺口') else '暖機等待'
    is_ig7_15m = record.get('計畫類型') == '日線／15分K' and (index_policy.policy(record) or {}).get('revision', 0) >= 7
    is_ig8_rt = bool(index_policy.rt_rules(record))
    protection = {key: record[key] for key in ('保利價', '保利淨額', '保利最大浮盈', '初始風險') if key in record} if reason.startswith('保利') or (reason == '縮減風險' and (stock_day.enabled(record) or futures_day.enabled(record) or index_policy.short_v6(record) or is_ig7_15m or is_ig8_rt)) else {}
    identity = '|'.join([record['交易ID'], state, ts, reason]) + (json.dumps(protection, sort_keys=True) if protection else '')
    if evidence:
        identity += json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    eid = hashlib.sha256(identity.encode()).hexdigest()
    events = record.setdefault('事件', [])
    diagnostic = record.get('識別版本') == 2 and reason and not protection and state in ('監控中斷', '資料不足', '等待進場')
    if diagnostic and state == '等待進場' and not evidence and not quote_context:
        for item in reversed(events):
            if item.get('狀態') != '等待進場' or item.get('缺漏證據') or item.get('缺口行情'):
                break
            if item.get('原因') == reason:
                if ts > item.get('結束時間', item['時間']):
                    item.update({'起始時間': item.get('起始時間', item['時間']), '結束時間': ts, '次數': item.get('次數', 1) + 1})
                record['事件數'] = event_count(record)
                return
    last = events[-1] if events else None
    if diagnostic and last and last['狀態'] == state and last.get('原因') == reason and last.get('缺漏證據') == evidence:
        if ts > last.get('結束時間', last['時間']):
            last.update({'起始時間': last['時間'], '結束時間': ts, '次數': last.get('次數', 1) + 1})
        record['事件數'] = event_count(record)
        return
    if not any(e.get('事件ID') == eid for e in record.setdefault('事件', [])):
        item = {'事件ID': eid, '時間': ts, '狀態': state, '原因': reason, **protection}
        if diagnostic:
            item.update({'起始時間': ts, '結束時間': ts, '次數': 1})
        if evidence:
            item['缺漏證據'] = evidence
        if quote_context:
            item['缺口行情'] = quote_context
        events.append(item)
        record['事件數'] = event_count(record)


def new_trade(signal):
    entry,stop,target = (number(signal.get(k)) for k in ('進場價','停損價','目標價'))
    long = signal.get('方向') in ('多頭','偏多')
    if None in (entry,stop,target) or min(entry,stop,target) <= 0 or not (stop < entry < target if long else target < entry < stop):
        raise ValueError('模擬計畫缺少有效進場、停損或目標')
    if signal.get('方向') not in ('多頭','偏多','空頭','偏空') or signal.get('策略') not in ('當沖','波段') or not signal.get('策略版本') or stamp(signal.get('交易日')) is None:
        raise ValueError('訊號方向、策略版本或交易日無效')
    if not signal.get('商品鍵') or signal.get('市場') not in ('股票','期貨') or stamp(signal.get('來源時間')) is None:
        raise ValueError('訊號商品或來源時間無效')
    legs = signal.get('選擇權腿')
    if legs is not None and (not isinstance(legs, list) or len(legs) not in (1, 2)
            or any(not isinstance(leg, dict) or not leg.get('代碼') or leg.get('買賣') not in (-1, 1) for leg in legs)
            or len({leg['代碼'] for leg in legs}) != len(legs)
            or sum(leg['買賣'] for leg in legs) != (1 if len(legs) == 1 else 0)
            or (len(legs) == 2 and number(signal.get('限定風險寬度')) not in (50, 100))
            or signal.get('乘數') != 50 or stamp(signal.get('到期時間')) is None):
        raise ValueError('選擇權腿、乘數或到期時間無效')
    row = {**signal, '交易ID': trade_id(signal), '紀錄類型': '自動', '資料缺口': False,
           'MFE(R)': 0.0, 'MAE(R)': 0.0, '事件': []}
    row.pop('獨立加碼', None)
    row.pop('加碼候選', None)
    row.update(plan_labels(row))
    if str(signal.get('策略版本', '')).startswith('V1.2') or signal.get('識別版本') == 2:
        previous = str(signal.get('前次執行ID', ''))
        ordinal = signal.get('進場次數', 1)
        if (previous and (len(previous) != 64 or any(c not in '0123456789abcdef' for c in previous))) or not isinstance(ordinal, int) or ordinal < 1:
            raise ValueError('交易執行鏈或進場次數無效')
        row.update({'原始計畫ID': plan_id(signal), '交易執行ID': row['交易ID'], '前次執行ID': previous,
                    '進場次數': ordinal, '識別版本': 2, '同步確認': False})
    row['成本設定'] = normalize_costs(row.get('成本設定'))
    if row.get('保利規則') == PROTECTION_POLICY:
        row['保利狀態'] = '待進場'
    row['建立時間'] = row['來源時間']
    event(row, '等待進場', row['來源時間'])
    return row


def entry_economics(row, price):
    """The same unrounded fee/tax/slippage calculation at publication and observed entry."""
    sign = 1 if row['方向'] in ('多頭', '偏多') else -1
    entry, stop, target = (float(row[k]) for k in ('進場價', '停損價', '目標價'))
    if (number(row.get('跳動點')) is None or row['跳動點'] <= 0
            or number(row.get('乘數')) is None or row['乘數'] <= 0 or entry == stop):
        return {'原始RR': None, '淨RR': None, '計畫可執行性': '未通過', '未建立原因': '未確認跳動點或乘數，等待資料'}
    costs = normalize_costs(row.get('成本設定'))
    slip = row['跳動點'] * costs['slippage_ticks']
    fill, exit_target, exit_stop = price + sign * slip, target - sign * slip, stop - sign * slip
    qty = costs['stock_shares'] if row['市場'] == '股票' else costs['futures_contracts']
    multiplier = row['乘數']
    charges = []
    def net(exit_price):
        if row['市場'] == '股票':
            fee = sum(max(costs['stock_min_fee'], math.floor(p * qty * .001425 * costs['stock_discount'] / 10)) for p in (fill, exit_price))
            tax = math.floor((exit_price if sign > 0 else fill) * qty * .0015)
        else:
            rate = number(row.get('期交稅率'))
            if rate is None:
                return None
            fee = costs['futures_fee'] * qty * 2
            tax = sum(round(p * multiplier * qty * rate) for p in (fill, exit_price))
        charges.append((fee,tax))
        return sign * (exit_price - fill) * multiplier * qty - fee - tax
    reward, loss = net(exit_target), net(exit_stop)
    reason = ('未確認交易成本，等待資料' if reward is None or loss is None else
              '扣除雙邊滑價與成本後風報比不足 1，等待回測'
              if reward <= 0 or loss >= 0 or reward / -loss < 1 else '')
    return {'原始RR': abs(target-entry)/abs(entry-stop),
            '淨RR': reward / -loss if reward is not None and loss is not None and loss < 0 else None,
            '預估成交價': fill, '進場滑價': slip, '出場滑價': slip,
            '目標淨損益': reward, '停損淨損益': loss,
            '目標雙邊手續費':charges[0][0] if charges else None, '目標交易稅':charges[0][1] if charges else None,
            '停損雙邊手續費':charges[1][0] if len(charges)>1 else None, '停損交易稅':charges[1][1] if len(charges)>1 else None,
            '目標雙邊成本': sign*(exit_target-fill)*multiplier*qty-reward if reward is not None else None,
            '停損雙邊成本': sign*(exit_stop-fill)*multiplier*qty-loss if loss is not None else None,
            '計畫可執行性': '待調整' if reason else '通過', '未建立原因': reason}


def stock_plan_rr(row):
    return (1.2 if row.get('市場') == '股票' and row.get('策略') == '當沖'
            and '-rr12' in str(row.get('策略版本', '')) else 1.3)


def entry_quality_reason(row, price):
    """Check executable prices and both-side costs; never alter an existing position."""
    if not row.get('進場品質檢查') or row.get('選擇權腿') or row.get('策略') != '當沖':
        return ''
    sign = 1 if row['方向'] in ('多頭', '偏多') else -1
    limit = index_policy.short_chase_limit(row)
    if sign * (price - row['進場價']) > index_policy.short_chase_distance(row):
        return f'已偏離原進場點超過 {limit:g}R，等待回測'
    return entry_economics(row, price)['未建立原因']


def executable_entry_band(row):
    """Reference only: keep frozen stop/target and search legal trigger prices up to 0.25R."""
    entry, stop = row['進場價'], row['停損價']
    sign = 1 if row['方向'] in ('多頭', '偏多') else -1
    if entry_economics(row, entry)['未建立原因']:
        return None
    minimum = row.get('最低原始RR', 1.3)
    lo, hi = 0., min(index_policy.short_chase_distance(row), max(0., sign*((row['目標價']+minimum*stop)/(1+minimum)-entry)))
    for _ in range(18):
        mid = (lo+hi)/2
        if entry_economics(row, entry+sign*mid)['未建立原因']:
            hi = mid
        else:
            lo = mid
    step = row['跳動點']
    edge = float((Decimal(str(entry+sign*lo))/Decimal(str(step))).to_integral_value(
        rounding=ROUND_FLOOR if sign > 0 else ROUND_CEILING)*Decimal(str(step)))
    return [min(entry, edge), max(entry, edge)]


def trade_pnl(row, exit_price, fills=None):
    """One cost definition for simulated exits and the cost-covering protection floor."""
    costs, legs = row['成本設定'], row.get('選擇權腿')
    qty = costs['stock_shares'] if row['市場'] == '股票' else costs['futures_contracts']
    multiplier, entry = row['乘數'], row['模擬進場價']
    sign = 1 if row['方向'] in ('多頭', '偏多') else -1
    gross = sign * (exit_price - entry) * multiplier * qty
    if row['市場'] == '股票':
        fee = sum(max(costs['stock_min_fee'], math.floor(p * qty * .001425 * costs['stock_discount'] / 10)) for p in (entry, exit_price))
        tax = math.floor((exit_price if sign > 0 else entry) * qty * (.0015 if row['策略'] == '當沖' else .003))
    elif legs:
        if fills is None:
            return None
        gross = sum(leg['買賣'] * (fills[leg['代碼']] - row['進場權利金'][leg['代碼']]) for leg in legs) * multiplier * qty
        fee = costs['futures_fee'] * qty * 2 * len(legs)
        tax = sum(int((Decimal(str(p)) * Decimal(str(multiplier)) * qty * Decimal('.001')).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
                  for values in (row['進場權利金'], fills) for p in values.values())
    else:
        rate = number(row.get('期交稅率'))
        if rate is None:
            return None
        fee = costs['futures_fee'] * qty * 2
        tax = sum(round(p * multiplier * qty * rate) for p in (entry, exit_price))
    return {'毛損益': round(gross, 2), '交易成本': round(fee + tax, 2), '模擬損益': round(gross - fee - tax, 2)}


def protection_tick(row, price):
    if row['市場'] == '股票':
        return next((step for ceiling, step in ((10, .01), (50, .05), (100, .1), (500, .5), (1000, 1)) if price < ceiling), 5)
    return row['跳動點']


def restore_profit_protection(row):
    """The existing cloud event union also carries monotonic protection across devices."""
    if row.get('保利規則') != PROTECTION_POLICY or row.get('狀態') not in ACTIVE:
        return
    for item in row.get('事件', []):
        if item.get('時間', '') > row.get('來源時間', ''):
            continue
        for key in ('保利價', '保利淨額', '保利最大浮盈'):
            value = number(item.get(key))
            if value is not None:
                old = number(row.get(key))
                row[key] = value if old is None else (min(old, value) if key == '保利價' and row['方向'] in ('空頭', '偏空') else max(old, value))
        if '初始風險' in item:
            row.setdefault('初始風險', item['初始風險'])
        if item.get('保利價') is not None or item.get('保利淨額') is not None:
            row.setdefault('保利啟動時間', item['時間'])
            row['保利更新時間'] = max(row.get('保利更新時間', ''), item['時間'])
    if row.get('保利價') is not None or row.get('保利淨額') is not None:
        row['保利狀態'] = ('縮減風險' if wave4.enabled(row) and not wave4.night(row) and
                         row.get('保利最大浮盈', 0) < row.get('初始風險', 0) else '保利中')
    is_ig7_15m = row.get('計畫類型') == '日線／15分K' and (index_policy.policy(row) or {}).get('revision', 0) >= 7
    is_ig8_rt = bool(index_policy.rt_rules(row))
    if ((stock_day.enabled(row) or futures_day.enabled(row) or index_policy.short_v6(row) or is_ig7_15m or is_ig8_rt) and row.get('保利價') is not None
            and row.get('模擬進場價') is not None):
        signed_edge = (row['保利價'] - row['模擬進場價']) * (1 if row['方向'] in ('多頭', '偏多') else -1)
        if signed_edge < 0:
            row['保利狀態'] = '縮減風險'
        elif is_ig8_rt and index_rt.STAGE_ORDER.get(str(row.get('執行階段') or ''), -1) < index_rt.STAGE_ORDER['啟動保利']:
            row['執行階段'] = '啟動保利'
    if row.get('初始風險', 0) > 0:
        row['保利最大浮盈(R)'] = round(row.get('保利最大浮盈', 0) / row['初始風險'], 4)


def _recoverable_gap_protection(row):
    return bool(
        row.get('資料缺口')
        and row.get('狀態') == '模擬持倉'
        and row.get('保利規則') == PROTECTION_POLICY
        and not row.get('選擇權腿')
        and (stock_day.sd7(row) or index_policy.short_v6(row))
    )


def update_profit_protection(row, price, text, pnl=None):
    """Only observed post-entry prices can raise protection; initial risk never changes."""
    if row.get('保利規則') != PROTECTION_POLICY or row.get('資料缺口'):
        return
    legs = row.get('選擇權腿')
    sign = 1 if row['方向'] in ('多頭', '偏多') else -1
    entry, risk = row['模擬進場價'], row['初始風險']
    if legs:
        if pnl is None:
            row['保利狀態'] = '權利金待確認'
            return
        peak = max(row.get('保利最大浮盈', 0), pnl['模擬損益'])
        row['保利最大浮盈'] = peak
        row['保利最大浮盈(R)'] = round(peak / risk, 4)
        if peak < risk:
            return
        candidate = max(0, peak - risk)
        old = row.get('保利淨額')
        row['保利淨額'] = max(old or 0, round(candidate, 2))
        changed = old != row['保利淨額']
    else:
        peak = max(row.get('保利最大浮盈', 0), sign * (price - entry))
        if peak == row.get('保利最大浮盈') and row.get('保利價') is not None:
            return
        row['保利最大浮盈'] = peak
        row['保利最大浮盈(R)'] = round(peak / risk, 4)
        is_rt = bool(index_policy.rt_rules(row))
        staged = wave4.enabled(row)
        trend = index_policy.trend(row)
        v6 = index_policy.short_v6(row)
        is_sd6_or_fd2 = stock_day.sd6(row) or futures_day.enabled(row)
        start = .45 if is_sd6_or_fd2 else (.5 if stock_day.enabled(row) or wave4.night(row) else .7 if staged else 1.)
        if trend and wave4.night(row):
            start = v6['short_reduce_r'] if v6 else trend['night_start_r']
        weak_index = index_policy.adaptive(row) and not trend
        if weak_index:
            start = min(start, index_policy.policy(row)['weak_floor_r'])
        early_cover = (not is_rt) and (peak < start * risk)
        if early_cover and not index_policy.cover_ready(row, sign, price, text):
            return
        slip = row['跳動點'] * row['成本設定']['slippage_ticks']
        # Solve the exact existing fee/tax definition, including adverse exit slippage.
        lo, hi = 0., peak
        threshold = (row.get('保本門檻R', .55 if futures_day.enabled(row) else .65)
                     if (stock_day.adaptive_exit(row) or futures_day.enabled(row)) else .65)
        skip_cost_search = (
            ((stock_day.enabled(row) or futures_day.enabled(row)) and peak < threshold * risk)
            or (bool(v6) and bool(row.get('進場共振')) and peak < v6['night_start_r'] * risk)
        )
        for _ in range(0 if skip_cost_search else 40):
            distance = (lo + hi) / 2
            result = trade_pnl(row, entry + sign * (distance - slip))
            if result is None:
                row['保利狀態'] = '成本待確認'
                return
            if result['模擬損益'] >= 0:
                hi = distance
            else:
                lo = distance
        if is_rt:
            distance = index_policy.rt_floor(row, peak, risk, hi, row['跳動點'])
        else:
            distance = wave4.floor_distance(peak, risk, hi) if staged else max(hi, peak - risk)
            if wave4.night(row):
                distance = wave4.night_floor(peak, risk, hi, row['跳動點'])
            if trend and wave4.night(row):
                distance = max(hi + row['跳動點'], peak - trend['night_trail_r'] * risk)
            elif trend and peak >= risk:
                distance = max(hi, peak - trend['trend_trail_r'] * risk)
            if weak_index:
                distance = max(distance, hi + row['跳動點'])
            if early_cover:
                distance = hi + row['跳動點']
            if index_policy.short_v5(row):
                distance = index_policy.short_floor(row, peak, risk, hi, row['跳動點'])
            if stock_day.enabled(row):
                distance = stock_day.floor_distance(peak, risk, hi, threshold, staged_v6=stock_day.sd6(row), staged_v7=stock_day.sd7(row))
            elif futures_day.enabled(row):
                distance = futures_day.floor_distance(peak, risk, hi, threshold)
        if distance is None:
            return
        candidate = entry + sign * distance
        step = Decimal(str(protection_tick(row, candidate)))
        candidate = float((Decimal(str(candidate)) / step).to_integral_value(rounding=ROUND_CEILING if sign > 0 else ROUND_FLOOR) * step)
        # A cost floor beyond the observed market is not an executable protection level.
        if sign * (price - candidate) <= 0:
            row['保利狀態'] = '成本待確認'
            return
        old = row.get('保利價')
        row['保利價'] = candidate if old is None else (max(old, candidate) if sign > 0 else min(old, candidate))
        changed = old != row['保利價']
    row['保利狀態'] = '縮減風險' if wave4.enabled(row) and not wave4.night(row) and peak < risk and not index_policy.adaptive(row) else '保利中'
    if not legs and (((stock_day.enabled(row) or futures_day.enabled(row)) and peak < threshold * risk) or (index_policy.adaptive(row) and sign*(row['保利價']-entry) < 0)):
        row['保利狀態'] = '縮減風險'
    if not legs and is_rt and row.get('保利價') is not None and sign * (row['保利價'] - entry) >= 0:
        row['執行階段'] = '啟動保利'
        if index_policy.rt_60m(row):
            row['保利狀態'] = '階梯移動保利'
    if changed:
        row.setdefault('保利啟動時間', text)
        row['保利更新時間'] = text
        event(row, '模擬持倉', text, '縮減風險' if row['保利狀態'] == '縮減風險' else
              '保利啟動' if old is None else '保利移動')


def tighten_index_protection(row, quote, price, text, sign, slip):
    """IG7/IG8: tighten held 15M plans on background/5M reversal, and ratchet held 60M plans on 15M/Fib levels."""
    cfg = index_policy.policy(row) or {}
    if (row.get('狀態') != '模擬持倉' or row.get('資料缺口')
            or row.get('保利規則') != PROTECTION_POLICY or row.get('選擇權腿')):
        return
    rt_cfg = index_policy.rt_rules(row)
    if rt_cfg:
        entry, stop, tick = row['模擬進場價'], row['停損價'], row['跳動點']
        old = row.get('保利價')
        if row.get('計畫類型') == '日線／60分K':
            active_prot = (old is not None and sign * (old - entry) >= 0) or (
                (number(row.get('保利最大浮盈(R)')) or 0) >= float(rt_cfg['rt_60m_breakeven_r'])
            )
            if not active_prot:
                return
            candidates = []
            pivot = number(quote.get('前15分低') if sign > 0 else quote.get('前15分高'))
            if pivot is not None and sign * (price - pivot) > 0 and sign * (pivot - entry) > 0:
                candidates.append(pivot)
            fibs = quote.get('費波價位清單') or (row.get('條件快照') or {}).get('費波價位清單') or ()
            for raw_lvl in fibs:
                lvl = number(raw_lvl)
                if lvl is not None and sign * (price - lvl) > 0 and sign * (lvl - entry) > 0:
                    candidates.append(lvl)
            if not candidates:
                return
            new = max(candidates) if sign > 0 else min(candidates)
            step = Decimal(str(protection_tick(row, new)))
            new = float((Decimal(str(new)) / step).to_integral_value(rounding=ROUND_CEILING if sign > 0 else ROUND_FLOOR) * step)
            if sign * (price - new) <= 0:
                return
            new = new if old is None else (max(old, new) if sign > 0 else min(old, new))
            if new != old:
                row['保利價'] = new
                row['保利狀態'] = '階梯移動保利'
                row['執行階段'] = '啟動保利'
                row.setdefault('保利啟動時間', text)
                row['保利更新時間'] = text
                event(row, '模擬持倉', text, '保利移動')
            return

        # IG8 15M: tighten on 15m background reversal OR 5m structural pivot once protection is active.
        reversed_15m = bool(quote.get('15分空頭突破') if sign > 0 else quote.get('15分多頭突破'))
        struct5 = number(quote.get('5分結構低') if sign > 0 else quote.get('5分結構高'))
        if struct5 is not None and sign * (price - struct5) <= 0:
            struct5 = None
        if not reversed_15m:
            if (struct5 is None or old is None or sign * (old - entry) < 0
                    or sign * (struct5 - old) <= 0):
                return
            step = Decimal(str(protection_tick(row, struct5)))
            new = float((Decimal(str(struct5)) / step).to_integral_value(rounding=ROUND_CEILING if sign > 0 else ROUND_FLOOR) * step)
            if sign * (price - new) <= 0 or sign * (new - old) <= 0:
                return
            row['保利價'] = new
            row['保利狀態'] = '反向收緊保利'
            row['執行階段'] = '啟動保利'
            row.setdefault('保利啟動時間', text)
            row['保利更新時間'] = text
            event(row, '模擬持倉', text, '保利移動')
            return
        pivot = number(quote.get('前15分低') if sign > 0 else quote.get('前15分高'))
        if pivot is not None and sign * (price - pivot) <= 0:
            pivot = None
        new = status = None
        if sign * (price - entry) > 0:
            at_price = trade_pnl(row, price - sign * slip)
            if at_price is None:
                return
            if at_price['模擬損益'] >= 0:
                lo, hi = 0., sign * (price - entry)
                for _ in range(40):
                    distance = (lo + hi) / 2
                    result = trade_pnl(row, entry + sign * (distance - slip))
                    if result is None:
                        return
                    if result['模擬損益'] >= 0:
                        hi = distance
                    else:
                        lo = distance
                breakeven = entry + sign * hi
                if sign * (price - breakeven) > 0:
                    candidates = [breakeven + sign * tick]
                    if pivot is not None:
                        candidates.append(pivot)
                    if struct5 is not None:
                        candidates.append(struct5)
                    new = max(candidates) if sign > 0 else min(candidates)
                    status = '反向收緊保利'
        if new is None:
            tight_candidates = [c for c in (pivot, struct5) if c is not None and sign * (c - stop) > 0]
            if not tight_candidates:
                return
            new = max(tight_candidates) if sign > 0 else min(tight_candidates)
            status = '縮減風險'
        step = Decimal(str(protection_tick(row, new)))
        new = float((Decimal(str(new)) / step).to_integral_value(rounding=ROUND_CEILING if sign > 0 else ROUND_FLOOR) * step)
        if sign * (price - new) <= 0:
            return
        new = new if old is None else (max(old, new) if sign > 0 else min(old, new))
        if new != old or status == '反向收緊保利':
            row['保利狀態'] = status
        if status == '反向收緊保利' and sign * (new - entry) >= 0:
            row['執行階段'] = '啟動保利'
        if new != old:
            row['保利價'] = new
            row.setdefault('保利啟動時間', text)
            row['保利更新時間'] = text
            event(row, '模擬持倉', text, '縮減風險' if status == '縮減風險' else '保利移動')
        return

    if row.get('計畫類型') != '日線／15分K' or cfg.get('revision', 0) < 7:
        return
    if not (quote.get('15分空頭突破') if sign > 0 else quote.get('15分多頭突破')):
        return
    entry, stop, tick = row['模擬進場價'], row['停損價'], row['跳動點']
    pivot = number(quote.get('前15分低') if sign > 0 else quote.get('前15分高'))
    if pivot is not None and sign * (price - pivot) <= 0:
        pivot = None
    old = row.get('保利價')
    new = status = None
    if sign * (price - entry) > 0:
        at_price = trade_pnl(row, price - sign * slip)
        if at_price is None:
            return
        if at_price['模擬損益'] >= 0:
            lo, hi = 0., sign * (price - entry)
            for _ in range(40):
                distance = (lo + hi) / 2
                result = trade_pnl(row, entry + sign * (distance - slip))
                if result is None:
                    return
                if result['模擬損益'] >= 0:
                    hi = distance
                else:
                    lo = distance
            breakeven = entry + sign * hi
            if sign * (price - breakeven) > 0:
                candidates = [breakeven + sign * tick]
                if pivot is not None:
                    candidates.append(pivot)
                new = max(candidates) if sign > 0 else min(candidates)
                status = '反向收緊保利'
    if new is None:
        if pivot is None or sign * (pivot - stop) <= 0:
            return
        new, status = pivot, '縮減風險'
    step = Decimal(str(protection_tick(row, new)))
    new = float((Decimal(str(new)) / step).to_integral_value(rounding=ROUND_CEILING if sign > 0 else ROUND_FLOOR) * step)
    if sign * (price - new) <= 0:
        return
    new = new if old is None else (max(old, new) if sign > 0 else min(old, new))
    if new != old or status == '反向收緊保利':
        row['保利狀態'] = status
    if new != old:
        row['保利價'] = new
        row.setdefault('保利啟動時間', text)
        row['保利更新時間'] = text
        event(row, '模擬持倉', text, '縮減風險' if status == '縮減風險' else '保利移動')


SHORT_WAVE_CHECKPOINTS = (3, 5, 10)


def short_wave_permission_reason(row, quote, price):
    """A live price must meet the original trigger and executable economics."""
    if quote.get('短波許可計畫ID') != row.get('原始計畫ID'):
        return '等待原計畫許可'
    if quote.get('暫停記錄新交易') or not quote.get('進場許可', False):
        return quote.get('短波撤銷原因') or '盤面條件已失效'
    side = 1 if row['方向'] == '偏多' else -1
    if side * (price - row['進場價']) < 0:
        return '價格退回原進場點'
    if side * (row['目標價'] - price) <= 0:
        return '已達原目標'
    return entry_quality_reason(row, price)


def short_wave_observe(row, quote, ts, price, *, closed=False):
    """Measure the first uninterrupted executable window on ordered ticks."""
    if not row.get('提醒觸發時間') or '進場許可終止時間' in row:
        return
    started = stamp(row['提醒觸發時間'])
    if started is None or ts < started:
        return
    unknown = row.get('資料缺口') or not quote.get('有效') or price is None
    failure = ('行情缺口／中斷' if unknown else
               short_wave_permission_reason(row, quote, price) or ('模型已出場' if closed else ''))
    elapsed = (ts - started).total_seconds()
    checkpoints = row.setdefault('手動進場檢查', {})
    staged = wave4.enabled(row)
    if staged and not failure:
        for delay in (2, 3, 5):
            if elapsed >= delay:
                row.setdefault('延遲成交觀察', {}).setdefault(str(delay), {'價格': price, '時間': ts.isoformat()})
    for seconds in ((2, *SHORT_WAVE_CHECKPOINTS) if staged else SHORT_WAVE_CHECKPOINTS):
        if str(seconds) not in checkpoints and (failure or elapsed >= seconds):
            checkpoints[str(seconds)] = (
                '待確認' if unknown or (staged and failure and elapsed > seconds) else
                '失效' if failure and elapsed <= seconds else '仍有效')
    if failure:
        row['進場許可終止時間'] = ts.isoformat()
        row['進場許可終止原因'] = failure
        if not unknown:
            row['提醒後有效秒數'] = round(elapsed, 3)


def _gap_quote_context(row, quote, text, price):
    # Diagnostic context is separate from the saved evidence used to derive event IDs.
    return {
        '前次來源時間': row.get('最近有效成交時間'),
        '前次成交價': row.get('最近有效成交價'),
        '目前來源時間': text if quote.get('有效') and price is not None and price > 0 else None,
        '目前成交價': price if quote.get('有效') and price is not None and price > 0 else None,
    }


def observe_miss(watch, prior, row, sample):
    # Read-only shadow of accepted, ordered waiting ticks. Never mutate trade evidence.
    if (watch.get('結果') or prior['狀態'] != '等待進場' or row.get('模擬進場價') is not None
            or row.get('資料缺口') or not sample.get('有效') or sample.get('試撮')
            or row.get('最新價') != sample.get('價格') or row['來源時間'] == prior['來源時間']):
        return
    price = number(sample.get('價格'))
    if price is None:
        return
    side = 1 if row['方向'] in ('多頭', '偏多') else -1
    entry, stop, target = (float(row[k]) for k in ('進場價','停損價','目標價'))
    distance = side * (entry - price)
    ts = row['來源時間']
    if not watch:
        if not 0 <= distance <= abs(entry - stop) * .5 or row['狀態'] != '等待進場':
            return
        watch.update({'接近時間':ts, '主要缺項':'未觸價'})
    if distance <= 0 and not watch.get('觸價時間'):
        if side*(price-target) >= 0:
            watch.update({'結果':'跳過進場至目標', '結果時間':ts})
            return
        reason = row.get('未進場分類') or '未確認'
        if reason == '品質檢查不符':
            text = row.get('最後進場等待原因','')
            reason = '追價超限' if '追價' in text else '品質檢查不符'
        if reason == '策略未放行':
            published = stamp(sample.get('進場品質時間'))
            if published is not None and stamp(ts) is not None and published <= stamp(ts):
                reason = sample.get('進場缺項') or reason
        watch.update({'觸價時間':ts, '主要缺項':reason})
    if side*(price-stop) <= 0:
        watch.update({'結果':'先碰停損' if watch.get('觸價時間') else '未觸價先碰停損', '結果時間':ts})
    elif side*(price-target) >= 0 and watch.get('觸價時間') and ts != watch['觸價時間']:
        watch.update({'結果':'先碰目標', '結果時間':ts})


def _stock_add_observation(row, quote, ts, price, sign, slip, previous):
    """A1: one independent same-size leg on a fresh, ordered stock trade."""
    if (row.get('獨立加碼') or row.get('資料缺口') or row.get('暫定收盤')
            or row.get('計畫來源') != '股期戰略室' or row.get('狀態') != '模擬持倉'
            or quote.get('暫停記錄新交易') or quote.get('休市') or not quote.get('進場品質許可')
            or quote.get('進場品質方向') != row['方向'] or quote.get('進場許可') is False
            or quote.get('策略版本') != row['策略版本'] or quote.get('暖機等待')
            or quote.get('試撮') or quote.get('simtrade')
            or ts.hour < 9 or (ts.hour, ts.minute) >= (13, 15)):
        return
    check, start = stamp(quote.get('進場品質時間')), stamp(row.get('進場時間'))
    if not check or not start or not start < check <= ts or (ts - check).total_seconds() > 5:
        return
    indicators = quote.get('指標快照') or {}
    vwap = number(indicators.get('VWAP'))
    previous = number(previous)
    if (not previous or sign * (price - previous) <= 0 or not vwap or sign * (price - vwap) <= 0
            or (number(indicators.get('近5分量比')) or 0) < 1):
        return
    fill = price + sign * slip
    edge = sign * (fill - row['模擬進場價'])
    if edge == 0 or not indicators.get('回測守穩' if edge < 0 else '兩分突破'):
        return
    floor = row['保利價']
    if (sign * (floor - row['停損價']) <= 0 or sign * (price - floor) <= 0
            or sign * (row['目標價'] - fill) <= 0):
        return
    leg = {**row, '進場價': price, '停損價': floor}
    economics = entry_economics(leg, price)
    if economics['未建立原因']:
        return
    combined = trade_pnl(row, floor - sign * slip)['模擬損益'] + economics['停損淨損益']
    baseline = trade_pnl(row, row['停損價'] - sign * slip)['模擬損益']
    if round(combined, 2) < baseline:
        return
    row['獨立加碼'] = {'版本': 'A1', '方式': '攤平' if edge < 0 else '加碼', '時間': ts.isoformat(),
                      '價格': fill, '防護': floor, '合計估損益': round(combined, 2),
                      '序號': quote['序號'], '串流識別': quote['串流識別']}


def stock_add_comparison(records, version='A1'):
    """Reprice only the independent leg at the original verified exit (already slipped)."""
    pairs = []
    for row in records:
        add = row.get('獨立加碼')
        if not (isinstance(add, dict) and add.get('版本') == version and verified_close(row)
                and (version == 'A2' or stock_day.sd5(row)) and not row.get('重複持倉隔離') and not row.get('暫定收盤')
                and number(row.get('模擬出場價')) is not None and number(add.get('價格')) is not None):
            continue
        start, when, end = map(stamp, (row.get('進場時間'), add.get('時間'), row.get('結案時間')))
        if not (start and when and end and start < when < end):
            continue
        leg = {**row, '模擬進場價': add['價格']}
        if row.get('選擇權腿'):
            if not add.get('權利金') or not row.get('出場權利金'):
                continue
            leg['進場權利金'] = add['權利金']
        delta = trade_pnl(leg, row['模擬出場價'], row.get('出場權利金'))['模擬損益']
        base = number(row['模擬損益'])
        if add.get('結案時間'):
            early = stamp(add['結案時間'])
            if not early or not when < early <= end or number(add.get('合計淨損益')) is None:
                continue
            delta = round(add['合計淨損益'] - base, 2)
        pairs.append({'模擬出場': '防守' if add.get('結案時間') else '隨原倉', '計畫': row.get('計畫類型', row['策略']), '方向': row['方向'],
                      '商品': str(row['代碼']) + ' ' + (row.get('名稱') or ''), '方式': add['方式'],
                      '加碼時間': when.strftime('%Y/%m/%d %H:%M:%S'), '加碼價': add['價格'],
                      '原淨損益': base, '淨增減': delta, '合計淨損益': round(base + delta, 2)})
    return pairs


def advance(record, quote):
    """Only ordered observed prices establish fills. Gaps never count as verified wins."""
    row = json.loads(json.dumps(record, ensure_ascii=False))
    if row['狀態'] not in ACTIVE or row.get('到期未確認'):
        return row
    ts, prior = stamp(quote.get('來源時間')), stamp(row.get('來源時間'))
    price = number(quote.get('價格'))
    pending_close = stamp((row.get('暫定收盤') or {}).get('結案時間'))
    if ts is None or (pending_close is not None and ts >= pending_close):
        return row
    if (row.get('計畫類型') == '短波5分K' and quote.get('短波撤銷原因')
            and quote.get('短波許可計畫ID') == row.get('原始計畫ID') and (prior is None or ts >= prior)):
        if row.get('模擬進場價') is None:
            event(row, '訊號失效', ts.isoformat(), quote['短波撤銷原因'])
            return row
        short_wave_observe(row, {**quote, '進場許可': False}, ts, price)
    if prior is not None and ts < prior:
        stream, seq = quote.get('串流識別'), quote.get('序號')
        previous = row.get('串流序號', {}).get(stream, row.get('最後序號'))
        if stream == row.get('串流識別') and seq is not None and previous is not None and seq > previous:
            if seq > previous + 1:
                row['資料缺口'] = True
                event(row, '監控中斷', prior.isoformat(), '成交證據佇列缺漏，不能確認停利停損先後',
                      {'串流識別':stream,'缺漏起序':previous+1,'缺漏迄序':seq-1,'目前序號':seq})
            # A received late tick advances evidence delivery, never the trade's market time or fills.
            row['最後序號'] = seq
            row.setdefault('串流序號', {})[stream] = seq
            row.pop('前次累計成交量', None)
            created = stamp(row.get('建立時間'))
            if created is not None and ts >= created:
                row['資料缺口'] = True
                event(row, '監控中斷', prior.isoformat(), '成交時間倒序；觸價先後未確認',
                      {'原始來源時間':ts.isoformat(),'前次來源時間':prior.isoformat(),'串流識別':stream,'序號':seq,'價格':price})
        return row
    restore_profit_protection(row)
    if row.get('重擬有效期') and index_policy.adaptive(row):
        if row.get('模擬進場價') is None and ts >= stamp(row['到期時間']):
            if index_policy.rt_rules(row):
                row['失效原因'] = '逾時取消'
                row['執行階段'] = '訊號失效'
                window_note = '60分K 1小時窗口結束' if row['計畫類型'] == '日線／60分K' else '15分K 結束'
                event(row, '訊號失效', ts.isoformat(), f'訊號失效（逾時取消：{window_note}）')
                row['未進場分類'] = '逾時取消'
            else:
                event(row, '訊號失效', ts.isoformat(), '重擬計畫到期，等待新完成棒')
            return row
    elif row.get('到期時間') and ts >= stamp(row['到期時間']):
        row['到期未確認'] = row.get('模擬進場價') is not None
        row['資料缺口'] = bool(row['到期未確認'] or row.get('資料缺口'))
        event(row, '資料不足' if row['到期未確認'] else '訊號失效', ts.isoformat(),
              '契約已到期；沒有結算或到期前平倉證據，不估算損益')
        return row
    if (quote.get('有效') or not str(row.get('代碼', '')).startswith('TMF')) and prior is not None and ts == prior and row['狀態'] != '等待進場' and quote.get('序號') == row.get('最後序號') and quote.get('串流識別') == row.get('串流識別'):
        if quote.get('等待新成交') and row.get('計畫來源') == '股期戰略室' and row.get('模擬進場價') is not None:
            row['等待新成交'] = True
        return row
    text = ts.isoformat()
    stream = quote.get('串流識別')
    old_stream = row.get('串流識別')
    if old_stream is not None and stream is not None and old_stream != stream and (old_stream.split(':')[0] == stream.split(':')[0] or not quote.get('銜接確認')):
        previous_parts, current_parts = old_stream.split(':'), stream.split(':')
        buffer_reset = (len(previous_parts) >= 3 and len(current_parts) >= 3
                        and previous_parts[:2] == current_parts[:2] and previous_parts[2] != current_parts[2])
        from stock_gap_recovery import continuous_buffer_change
        if buffer_reset and continuous_buffer_change(row, quote):
            row['緩衝銜接時間'] = text
        else:
            row['資料缺口'] = True
            reason = '成交緩衝區重建；中斷區間未確認' if buffer_reset else '串流重新連線；中斷區間未確認'
            event(row, '監控中斷', text, reason, {'前次串流識別':old_stream,'目前串流識別':stream}, quote_context=_gap_quote_context(row, quote, text, price))
    if stream is not None:
        row['串流識別'] = stream
    seq = quote.get('序號')
    old_seq = row.get('串流序號', {}).get(stream) if stream else row.get('最後序號')
    if stream == old_stream and seq is not None and old_seq is not None and seq <= old_seq:
        if quote.get('有效'):
            return row
        if quote.get('等待微台成交') and (row.get('模擬進場價') is not None or index_policy.adaptive(row)):
            row['等待微台成交'] = True
            return row
        if quote.get('等待新成交') and row.get('計畫來源') == '股期戰略室' and row.get('模擬進場價') is not None:
            row['等待新成交'] = True
            return row
        seq = None  # Record the invalid source without rewinding the last observed evidence cursor.
    if seq is not None and old_seq is not None and seq > old_seq + 1:
        row['資料缺口'] = True
        event(row, '監控中斷', text, '成交證據佇列缺漏，不能確認停利停損先後',
              {'串流識別': stream, '缺漏起序': old_seq + 1, '缺漏迄序': seq - 1, '目前序號': seq},
              quote_context=_gap_quote_context(row, quote, text, price))
    if seq is not None:
        row['最後序號'] = seq
        if stream:
            row.setdefault('串流序號', {})[stream] = seq
    if not quote.get('有效', False) or price is None or price <= 0:
        if quote.get('等待新成交') and row.get('計畫來源') == '股期戰略室' and row.get('模擬進場價') is not None:
            row['等待新成交'] = True
            return row
        if row.get('短波鎖定'):
            short_wave_observe(row, quote, ts, price)
        row.pop('前次累計成交量', None)
        if row['狀態'] != '資料不足':
            row['資料缺口'] = True
            event(row, '資料不足', text, '行情過期、來源失效或成交證據不足')
        return row
    row.pop('等待微台成交', None)
    row.pop('等待新成交', None)
    gap_limit = max(30, float(quote.get('更新秒數', 5)) * 3)
    sequential = bool(stream and stream == old_stream and seq is not None and old_seq is not None and seq == old_seq + 1)
    rest_bridge = row.get('策略') == '波段' and quote.get('休市銜接') and sequential
    elapsed = (ts - prior).total_seconds() if prior is not None else 0
    volume_delta = None
    micro = row.get('計畫來源') == '指數操作計畫' and str(row.get('代碼', '')).startswith('TMF')
    if row.get('市場') == '股票' or micro:
        previous_total = number(row.pop('前次累計成交量', None))
        volumes = quote.get('微台成交量' if micro else '股票成交量')
        if isinstance(volumes, (list, tuple)) and len(volumes) == 2:
            tick_volume, current_total = map(number, volumes)
            if tick_volume is not None and current_total is not None and 0 <= tick_volume <= current_total and current_total > 0:
                row['前次累計成交量'] = current_total
                if sequential and previous_total is not None and prior is not None and prior.date() == ts.date():
                    volume_delta = current_total - previous_total - tick_volume
    if (row['市場'] == '股票' and row['策略'] == '當沖' and sequential
            and volume_delta in (None, 0) and stock_day.auction_bridge(prior, ts)):
        rest_bridge = True
    if (volume_delta is not None and volume_delta > 0) or (elapsed > gap_limit and not rest_bridge and volume_delta != 0):
        row['資料缺口'] = True
        reason = ('券商累計成交量不連續；未確認區間不回填' if volume_delta is not None and volume_delta > 0
                  else '兩次可驗證行情之間有缺口；不回填當時進出場')
        evidence = {'前次來源時間': prior.isoformat(), '目前來源時間': text, '間隔秒數': round(elapsed, 3),
                    '串流識別': stream, '前次序號': old_seq, '目前序號': seq}
        if volume_delta is not None:
            evidence.update(前次累計成交量=previous_total, 目前累計成交量=current_total,
                            單筆成交量=tick_volume, 累計量差額=volume_delta)
        event(row, '監控中斷', text, reason, evidence, quote_context=_gap_quote_context(row, quote, text, price))
    if row['狀態'] in ('監控中斷', '資料不足'):
        event(row, '模擬持倉' if row.get('模擬進場價') is not None else '等待進場', text,
              '恢復追蹤；缺口仍保留並排除有效績效' if row.get('資料缺口') else '串流成交證據已就緒',
              quote_context={'目前來源時間': text, '目前成交價': price} if row.get('資料缺口') else None)
    row['最近有效成交時間'], row['最近有效成交價'] = text, price
    if row.get('市場') == '期貨' and not row.get('選擇權腿'):
        if quote.get('歷史逐筆契約') and not row.get('資料缺口'):
            from stock_gap_recovery import futures_anchor
            anchor = futures_anchor(quote)
            if anchor and anchor['交易日'] == row.get('交易日'):
                row['歷史逐筆錨點'] = {**anchor, '來源時間': text}
            else:
                row.pop('歷史逐筆錨點', None)
        else:
            row.pop('歷史逐筆錨點', None)
    if row['策略'] == '當沖' and row['交易日'] != quote.get('交易日'):
        row['資料缺口'] = bool(row.get('模擬進場價') is not None or row.get('資料缺口'))
        event(row, '訊號失效', text, '當沖交易日已結束；缺少收盤成交證據時不估算損益')
        return row
    long = row['方向'] in ('多頭', '偏多')
    sign = 1 if long else -1
    entry, stop, target = (float(row[k]) for k in ('進場價', '停損價', '目標價'))
    tick, multiplier = number(row.get('跳動點')), number(row.get('乘數'))
    if tick is None or tick <= 0 or multiplier is None or multiplier <= 0:
        event(row, '資料不足', text, '缺少有效跳動點或契約乘數，無法驗證成本')
        row['資料缺口'] = True
        return row
    option_legs = row.get('選擇權腿')
    slip = 0 if option_legs else tick * row['成本設定']['slippage_ticks']
    if row['狀態'] == '等待進場':
        # Cross-device continuity compares the price and time of the same observed tick.
        row['最新價'] = price
        if quote.get('暫停記錄新交易'):
            row.pop('逆勢確認', None)
            row.pop('突破前距離', None)
            row.pop('夜盤突破證據', None)
            row.pop('確認進度', None)
            row['來源時間'] = text
            return row
        rt_cfg = index_policy.rt_rules(row)
        if rt_cfg:
            if row.get('資料缺口'):
                row['失效原因'] = '行情不連續'
                row['執行階段'] = '訊號失效'
                event(row, '訊號失效', text, '訊號失效（進場前行情不連續）')
                row['未進場分類'] = '行情不連續'
                return row
            if str(row.get('交易日')) != str(quote.get('交易日')):
                row['失效原因'] = '逾時取消'
                row['執行階段'] = '訊號失效'
                event(row, '訊號失效', text, '訊號失效（逾時取消：當沖交易日已結束）')
                row['未進場分類'] = '逾時取消'
                return row
            action, val1, val2 = index_rt.check_rt_entry_step(row, quote, ts, price, sign, tick, slip, rt_cfg)
            if action == 'invalidate':
                row['失效原因'] = val1
                row['執行階段'] = '訊號失效'
                event(row, '訊號失效', text, val2)
                row['未進場分類'] = val1
                return row
            if action == 'wait':
                row['執行階段'] = '等待觸價'
                waiting(row, text, val1, val2)
                return row
            fill, mode = float(val1), val2
            econ = entry_economics(row, fill - sign * slip)
            if econ['未建立原因']:
                row['執行階段'] = '等待觸價'
                waiting(row, text, '品質檢查不符', econ['未建立原因'])
                return row
            expected_trigger = int(round(float(row.get('預期整數觸發價', entry))))
            row.update({
                '模擬進場價': fill,
                '紀錄成交價': fill,
                '進場時間': text,
                '最新價': price,
                '觸發方式': mode,
                '預期整數觸發價': expected_trigger,
                '進場滑價點數': round(sign * (fill - float(expected_trigger)), 2),
                '原始停損點數': int(round(abs(float(expected_trigger) - stop))),
                '執行階段': '已鎖定進場',
                '週期': index_rt.display_timeframe(row),
            })
            if row.get('識別版本') == 2:
                row['進場觸發時間'] = text
                row['成交證據識別'] = {key: quote.get(key) for key in ('來源時間', '序號', '串流識別', '價格', '權利金證據') if key in quote}
                if quote.get('進場許可識別'):
                    row['進場許可識別'] = quote['進場許可識別']
            if row.get('保利規則') == PROTECTION_POLICY:
                row.update({'初始風險': abs(fill - stop), '初始風險單位': '點',
                            '保利狀態': '未啟動', '保利最大浮盈': 0., '保利最大浮盈(R)': 0.})
            ctx = quote.get('條件快照') or row.get('條件快照') or {}
            row['進場共振'] = bool(ctx.get('趨勢共振') and not ctx.get('逆勢'))
            event(row, '模擬持倉', text)
            return row
        invalid = price <= stop if long else price >= stop
        if invalid or (row.get('策略') == '當沖' and str(row.get('交易日')) != str(quote.get('交易日'))):
            event(row, '訊號失效', text, '未進場前已越過停損或交易日已結束')
            return row
        if stock_day.sd4(row) or futures_day.enabled(row):
            created = stamp(row.get('建立時間'))
            if created is None or (ts - created).total_seconds() >= stock_day.PLAN_LIFETIME_SECONDS:
                event(row, '訊號失效', text, '等待滿12分鐘，重新評估')
                return row
        pattern_changed = quote.get('進場型態識別') and (
            quote['進場型態識別'] != row.get('進場型態識別', '突破')
            or (quote.get('進場型態版本') and quote['進場型態版本'] != row.get('策略版本')))
        if (pattern_changed and quote.get('進場品質許可')
                and quote.get('進場品質方向') == row['方向']
                and (published := stamp(quote.get('進場品質時間'))) is not None and ts >= published):
            event(row, '訊號失效', text, '原型態已失效，等待新計畫重新確認')
            return row
        guard = index_policy.policy(row)
        if guard and row.get('資料缺口'):
            event(row, '訊號失效', text, '進場前行情不連續，重新確認計畫')
            return row
        hold = ''
        if guard and not row.get('短波鎖定'):
            hold = index_policy.confirm(row, quote, ts, sign * (price - entry), tick)
            if hold:
                waiting(row, text, '策略未放行', hold)
                return row
        if wave4.enabled(row):
            if row.get('資料缺口'):
                event(row, '訊號失效', text, '進場前行情不連續，重新確認計畫')
                return row
            if (seq is None or not stream or quote.get('短波許可計畫ID') != row.get('原始計畫ID')
                    or (published := stamp(row.get('計畫發布時間'))) is None or ts <= published):
                return row
            if sign * (price + sign * slip - target) >= 0:
                event(row, '訊號失效', text, '未進場已越過目標')
                return row
            hold = index_policy.confirm(row, quote, ts, sign * (price - entry), tick)
            stage = wave4.retest(row, quote, sign * (price - entry), tick) or hold
            if wave4.night(row):
                if not quote.get('進場許可'):
                    stage = stage or '等待進場許可'
                if stage or short_wave_permission_reason(row, quote, price):
                    row.pop('夜盤突破證據', None)
                else:
                    stage = wave4.night_confirmation(row, quote, ts, sign * (price - entry), tick)
            if stage:
                waiting(row, text, '策略未放行', stage)
                return row
        if stock_day.enabled(row) and (ts.hour, ts.minute) >= (13, 15):
            if ts.hour > 13 or ts.minute >= 25 or not (quote.get('指標快照') or {}).get('急勢'):
                waiting(row, text, '策略未放行', '尾盤等順勢放量突破' if ts.hour == 13 and ts.minute < 25 else '收盤集合競價')
                return row
        if sign * (price - entry) < 0:
            waiting(row, text, '未觸價', '尚未觸及原進場價')
            return row
        if (not quote.get('進場許可', True) or
                (quote.get('許可方向') and quote['許可方向'] != row['方向']) or
                (quote.get('進場許可時間') and ts < stamp(quote['進場許可時間']))):
            waiting(row, text, '策略未放行', '原策略尚未發布有效同向進場許可')
            return row
        if row.get('進場品質檢查') and (
            quote.get('進場品質許可') is False or
            (quote.get('進場品質時間') and ts < stamp(quote['進場品質時間'])) or
            (quote.get('進場品質方向') and quote['進場品質方向'] != row['方向']) or
            pattern_changed
        ):
            waiting(row, text, '策略未放行', '目前條件未放行同向進場，保留原點位追蹤')
            return row
        fill = price + sign * slip
        if sign * (target - fill) <= 0:
            event(row, '訊號失效', text, '首個成交證據已越過目標；不得回填計畫價成交')
            return row
        quality_reason = entry_quality_reason(row, price)
        if quality_reason:
            if wave4.enabled(row) and sign * (price - entry) > index_policy.short_chase_distance(row):
                row['回測階段'] = '等回測'
            # Keep the original levels and wait; do not relabel an old loss or move the target.
            waiting(row, text, '品質檢查不符', quality_reason)
            return row
        if option_legs:
            fills = option_fills(row, quote, True)
            if fills is None:
                row['資料缺口'] = True
                event(row, '資料不足', text, '觸及進場但缺少同時段的各腿權利金成交證據')
                return row
            row['進場權利金'] = fills
            row['觸發進場點位'] = price
            fill = sum(leg['買賣'] * fills[leg['代碼']] for leg in option_legs)
        if row.get('短波鎖定'):
            if (quote.get('短波許可計畫ID') != row.get('原始計畫ID')
                    or seq is None or not stream):
                waiting(row, text, '策略未放行', '等待同一筆短波計畫的有效許可')
                return row
            row.update({'提醒觸發時間': text, '提醒觸發價': price,
                        '提醒產生時間': datetime.now(TZ).isoformat(), '手動進場檢查': {}})
            published = stamp(row.get('計畫發布時間'))
            if published is not None:
                row['發布至提醒秒數'] = round((ts - published).total_seconds(), 3)
        row['模擬進場價'], row['進場時間'], row['最新價'] = fill, text, price
        if stock_day.adaptive_exit(row):
            row.update(stock_day.fill_context(row, quote, sign, price, text[11:16]))
            row['成交停損淨損益'] = entry_economics(row, price)['停損淨損益']
        elif futures_day.enabled(row):
            row.update(futures_day.fill_context(row, quote, sign, price, text[11:16]))
            row['成交停損淨損益'] = entry_economics(row, price)['停損淨損益']
        if row.get('識別版本') == 2:
            row['進場觸發時間'] = text
            row['成交證據識別'] = {key: quote.get(key) for key in ('來源時間', '序號', '串流識別', '價格', '權利金證據') if key in quote}
            if quote.get('進場許可識別'):
                row['進場許可識別'] = quote['進場許可識別']
        if row.get('保利規則') == PROTECTION_POLICY:
            qty = row['成本設定']['stock_shares'] if row['市場'] == '股票' else row['成本設定']['futures_contracts']
            risk = ((fill if len(option_legs) == 1 else row['限定風險寬度'] + fill) * multiplier * qty
                    if option_legs else abs(fill - stop))
            row.update({'初始風險': risk, '初始風險單位': '元' if option_legs else '點',
                        '保利狀態': '未啟動', '保利最大浮盈': 0., '保利最大浮盈(R)': 0.})
        if guard:
            context = quote.get('條件快照') or row['條件快照']
            row['進場共振'] = bool(context.get('趨勢共振') and not context.get('逆勢')
                                  and (not row.get('短波鎖定') or quote.get('短波共振')))
        event(row, '模擬持倉', text)
        return row  # The entry sample cannot also prove a later exit.
    fill = row['模擬進場價']
    trigger_fill = row.get('觸發進場點位', fill)
    risk = abs(trigger_fill - stop)
    r = sign * (price - trigger_fill) / risk if risk else 0
    row['MFE(R)'] = max(row['MFE(R)'], r)
    row['MAE(R)'] = max(row['MAE(R)'], -r)
    row['來源時間'], row['最新價'] = text, price
    stopped = price <= stop if long else price >= stop
    targeted = price >= target if long else price <= target
    # OHLC extrema never establish the order of stop and target.
    high, low = number(quote.get('最高')), number(quote.get('最低'))
    observed_stop = (number(row.get('保利價')) or stop) if row.get('保利規則') == PROTECTION_POLICY and not option_legs else stop
    ambiguous = high is not None and low is not None and high >= max(observed_stop, target) and low <= min(observed_stop, target)
    if ambiguous:
        row['資料缺口'] = True
        event(row, '監控中斷', text, '同一根 K 同時觸及停利停損，先後順序未確認')
        return row
    exit_fills = option_fills(row, quote, False) if option_legs else None
    exit_price = (sum(leg['買賣'] * exit_fills[leg['代碼']] for leg in option_legs)
                  if exit_fills is not None else price - sign * slip)
    pnl = trade_pnl(row, exit_price, exit_fills)
    if row.get('保利規則') == PROTECTION_POLICY and option_legs and exit_fills is None:
        row['資料缺口'] = True
        event(row, '資料不足', text, '保利追蹤缺少同時段的各腿權利金成交證據')
        return row
    protected = False
    floor = None
    recovered_floor = None
    active_floor = None
    if row.get('保利規則') == PROTECTION_POLICY:
        if option_legs:
            floor = number(row.get('保利淨額'))
            protected = floor is not None and pnl is not None and pnl['模擬損益'] <= floor
        else:
            floor = number(row.get('保利價'))
            recovered_floor = number(row.get('恢復參考保價')) if _recoverable_gap_protection(row) else None
            active_floor = floor
            if recovered_floor is not None:
                active_floor = recovered_floor if active_floor is None else (max(active_floor, recovered_floor) if sign > 0 else min(active_floor, recovered_floor))
            protected = active_floor is not None and sign * (price - active_floor) <= 0
    cutoff = ts.time()
    reached_close = (cutoff.hour == 13 and cutoff.minute >= (30 if row['市場'] == '股票' else 45)) or (row['市場'] == '期貨' and cutoff.hour == 5)
    close_session = quote.get('收盤確認', False) and reached_close and row['策略'] == '當沖'
    rt_active = bool(index_policy.rt_rules(row))
    force_close = rt_active and bool(quote.get('強制跨盤平倉'))
    early = ''
    if (stock_day.enabled(row) or futures_day.enabled(row)) and protected and (stopped or sign * (active_floor - fill) < 0):
        stopped, protected = True, False
    if (protected and not option_legs and (row.get('計畫類型') == '日線／15分K' or rt_active)
            and (index_policy.policy(row) or {}).get('revision', 0) >= 7
            and active_floor is not None and sign * (active_floor - fill) < 0):
        stopped, protected = True, False  # A loss-side floor is still the original stop, never a profit lock.
    if wave4.enabled(row):
        loss_floor = (active_floor is not None and sign * (active_floor - fill) < 0) if index_policy.short_v6(row) else (row.get('保利狀態') == '縮減風險')
        if protected and (stopped or loss_floor):
            stopped, protected = True, False
        if not (stopped or targeted or protected or close_session):
            early = wave4.weakness(row, quote, ts, price, sign)
    if stock_day.adaptive_exit(row) and not (stopped or targeted or protected or close_session):
        early = stock_day.weakness(row, quote, ts, stamp(row.get('進場時間')), sign, price,
                                   stamp(quote.get('進場品質時間')))
    elif futures_day.enabled(row) and not (stopped or targeted or protected or close_session):
        early = futures_day.weakness(row, quote, ts, stamp(row.get('進場時間')), sign, price,
                                     stamp(quote.get('進場品質時間')))
    if index_policy.policy(row) and not (stopped or targeted or protected or close_session or force_close or early):
        early = index_policy.weakness(row, ts, stamp(row['進場時間']), price, sign)
    closing_now = bool(stopped or targeted or protected or close_session or force_close or early)
    if row.get('短波鎖定'):
        short_wave_observe(row, quote, ts, price, closed=closing_now)
    if not closing_now and '損失界線' in (row.get('獨立加碼') or {}):
        from add_simulation import guard_pair
        guard_pair(row, price, exit_price, exit_fills, ts, sign)
    if closing_now:
        row.pop('加碼候選', None)
        if (close_session or force_close) and not option_legs and not (stopped or targeted or protected):
            exit_price = price
            pnl = trade_pnl(row, exit_price)
        if option_legs:
            if exit_fills is None:
                row['資料缺口'] = True
                event(row, '資料不足', text, '觸及出場但缺少同時段的各腿權利金成交證據')
                return row
            row['出場權利金'] = exit_fills
        if pnl is None:
            event(row, '資料不足', text, '此商品未確認期交稅率')
            row['資料缺口'] = True
            return row
        recovered_exit = bool(protected and recovered_floor is not None and (floor is None or active_floor != floor))
        if protected:
            row['保利狀態'] = '恢復保利出場' if recovered_exit else '保利出場'
            if recovered_exit:
                row['恢復保利出場'] = True
        if rt_active:
            exit_reason = (
                '即時硬停損' if stopped
                else '移動保利' if protected
                else '達標停利' if targeted
                else '跨盤平倉'
            )
            r_mult = round(sign * (exit_price - fill) / risk, 4) if risk else 0.0
            row.update({**pnl, '模擬出場價': exit_price, '出場價': exit_price, '結案時間': text,
                        '結果(R)': r_mult, '實際R倍數': r_mult, '出場原因': exit_reason,
                        '執行階段': '已平倉'})
        else:
            row.update({**pnl, '模擬出場價': exit_price, '結案時間': text,
                        '結果(R)': round(sign * (price - trigger_fill) / risk, 4) if option_legs else round(sign * (exit_price - fill) / risk, 4),
                        '出場原因': early or ('保利' if protected else ('停損' if stopped else ('停利' if targeted else '收盤')))})
        row.pop('暫定收盤', None)
        event(row, '已平倉', text, '恢復追蹤後觸及參考保利出場' if recovered_exit else '')
    elif row.get('保利規則') == PROTECTION_POLICY:
        if row.get('加碼規則') == 'A2':
            from add_simulation import observe
            continuous = sequential and (row['市場'] != '股票' or (volume_delta == 0 and tick_volume > 0))
            observe(row, quote, ts, price, sign, slip, record.get('最新價'), continuous)
        elif sequential and volume_delta == 0 and floor is not None and stock_day.sd5(row) and (tick_volume or 0) > 0:
            _stock_add_observation(row, quote, ts, price, sign, slip, record.get('最新價'))
        if (micro or row.get('計畫來源') == '股期戰略室') and row.get('資料缺口'):
            # Keep the official floor frozen. Only the display projection sees recovered ticks.
            reference = row.get('恢復參考保價', row.get('保利價'))
            row.pop('護本確認', None)
            shadow = {**row, '資料缺口': False, '事件': [], '保利價': reference,
                      '保利最大浮盈': row.get('恢復參考浮盈', 0)}
            update_profit_protection(shadow, price, text, pnl)
            row['恢復參考浮盈'] = shadow['保利最大浮盈']
            if shadow.get('保利價') is not None and shadow.get('保利更新時間') == text:
                row['恢復參考時間'] = text
                row['恢復參考保價'] = shadow['保利價']
        else:
            update_profit_protection(row, price, text, pnl)
            if not option_legs:
                tighten_index_protection(row, quote, price, text, sign, slip)
    return row


def short_wave_operability(records):
    rows = [row for row in records if row.get('短波鎖定')]
    if not rows:
        return {}, []
    alerts = [row for row in rows if row.get('提醒觸發時間')]
    matched = sum(row.get('模擬進場價') is not None for row in alerts)
    metric = {'發布計畫數': len(rows), '正式提醒數': len(alerts), '提醒對應模型進場': matched,
              '提醒與進場對應率(%)': matched / len(alerts) * 100 if alerts else None}
    for label in ('發布至提醒秒數', '提醒後有效秒數'):
        values = [n for row in alerts if (n := number(row.get(label))) is not None]
        metric['平均' + label] = sum(values) / len(values) if values else None
        metric[label + '樣本數'] = len(values)
    staged = [row for row in alerts if wave4.enabled(row)]
    for delay in (2, 3, 5) if staged else ():
        nets = []
        for row in staged:
            observed = row.get('延遲成交觀察', {}).get(str(delay))
            if (not observed or row.get('資料缺口') or row['狀態'] != '已平倉'
                    or not row.get('同步確認') or row.get('模擬出場價') is None):
                continue
            sign = 1 if row['方向'] == '偏多' else -1
            fill = observed['價格'] + sign * row['跳動點'] * row['成本設定']['slippage_ticks']
            result = trade_pnl({**row, '模擬進場價': fill}, row['模擬出場價'])
            if result:
                nets.append(result['模擬損益'])
        if delay == 2:
            immediate = [number(x['模擬損益']) for x in staged if x.get('同步確認') and not x.get('資料缺口')
                         and x.get('狀態') == '已平倉' and number(x.get('模擬損益')) is not None]
            metric['即時樣本'] = len(immediate)
            metric['即時勝率(%)'] = 100*sum(n > 0 for n in immediate)/len(immediate) if immediate else None
            metric['即時均損益'] = sum(immediate)/len(immediate) if immediate else None
        metric[f'延遲{delay}秒同出場勝率(%)'] = 100*sum(n > 0 for n in nets)/len(nets) if nets else None
        metric[f'四版延遲{delay}秒樣本'] = len(nets)
        metric[f'四版延遲{delay}秒同出場均損益'] = sum(nets) / len(nets) if nets else None
    if staged:
        metric['四版2秒有效率(%)'] = None
        known_two = [r.get('手動進場檢查', {}).get('2') for r in staged]
        two = [v for v in known_two if v in ('仍有效', '失效')]
        if two:
            metric['四版2秒有效率(%)'] = two.count('仍有效') / len(two) * 100
    for seconds in SHORT_WAVE_CHECKPOINTS:
        outcomes = [row.get('手動進場檢查', {}).get(str(seconds)) for row in alerts]
        known = sum(value in ('仍有效', '失效') for value in outcomes)
        metric[f'{seconds}秒有效率(%)'] = (outcomes.count('仍有效') / known * 100) if known else None
        metric[f'{seconds}秒待確認'] = len(outcomes) - known
    counts = {}
    for row in rows:
        reason = row.get('進場許可終止原因') or row.get('訊號失效原因')
        if reason:
            category = ('交易方向反轉' if '反向' in reason or '反轉' in reason else
                        '追價超限' if '0.25R' in reason else
                        '淨風報比不足' if '風報比' in reason else reason)
            counts[category] = counts.get(category, 0) + 1
    reasons = [{'失效原因': category, '筆數': count, '占發布計畫(%)': count / len(rows) * 100}
               for category, count in sorted(counts.items())]
    return metric, reasons


def verified_close(r):
    return bool(r.get('狀態') == '已平倉' and not r.get('資料缺口')
              and (r.get('識別版本') != 2 or r.get('同步確認'))
              and number(r.get('模擬損益')) is not None)


def performance(records, state=None):
    data = pd.DataFrame([trade_display(row) for row in records])
    if {'停損淨損益', '模擬損益', '出場原因'}.issubset(data.columns):
        difference = pd.to_numeric(data['模擬損益'], errors='coerce') - pd.to_numeric(data['停損淨損益'], errors='coerce')
        data['停損淨額差異'] = difference.where(data['出場原因'].isin(['停損', '即時硬停損']))
    closed = [r for r in records if verified_close(r)]
    closed.sort(key=lambda r: (r.get('結案時間', ''), r.get('交易ID', '')))
    # Only newly completed trades are folded. Cloud corrections/removals rebuild this filtered view.
    state = {} if state is None else state
    fingerprints = [json.dumps({k:r.get(k) for k in ('交易ID','結案時間','模擬損益','結果(R)','出場原因','市場','策略','策略版本','方向','市場環境','指標快照','條件快照','計畫來源','計畫類型')}, ensure_ascii=False, sort_keys=True) for r in closed]
    previous = state.get('fingerprints', [])
    if fingerprints[:len(previous)] != previous:
        state.clear()
        previous = []
    state.setdefault('wins', 0); state.setdefault('losses', 0)
    state.setdefault('profit', 0.); state.setdefault('loss', 0.)
    state.setdefault('equity', 0.); state.setdefault('peak', 0.); state.setdefault('drawdown', 0.)
    state.setdefault('groups', {})
    state.setdefault('r_total', 0.); state.setdefault('r_count', 0); state.setdefault('protected', 0)
    added = closed[len(previous):]
    for r in added:
        value = float(r['模擬損益'])
        state['wins'] += value > 0; state['losses'] += value < 0
        state['profit'] += max(0, value); state['loss'] += min(0, value)
        state['equity'] += value
        state['peak'] = max(state['peak'], state['equity'])
        state['drawdown'] = max(state['drawdown'], state['peak'] - state['equity'])
        if number(r.get('結果(R)')) is not None:
            state['r_total'] += float(r['結果(R)'])
            state['r_count'] += 1
        state['protected'] += r.get('出場原因') in ('保利', '移動保利')
        labels = [{k:r.get(k, '未取得') for k in keys} for keys in (('市場','策略','策略版本'), ('方向','市場環境'))]
        labels.append({'計畫來源': r.get('計畫來源', '股期戰略室'), '計畫類型': r.get('計畫類型', r.get('策略'))})
        if r.get('計畫來源') == '指數操作計畫':
            labels.append({'計畫來源': '指數操作計畫', '週期': index_rt.display_timeframe(r), '策略版本': r.get('策略版本', '未取得')})
        labels += [{'指標':k} for k,v in r.get('指標快照', {}).items() if v is not None]
        labels += [{'進場條件':k,'判定':'符合' if v else '未符合'} for k,v in r.get('條件快照', {}).items() if isinstance(v,bool)]
        for label in labels:
            key = json.dumps(label, ensure_ascii=False, sort_keys=True)
            group = state['groups'].setdefault(key, {**label, '有效交易數':0, '獲勝':0, '累積模擬損益':0.})
            group['有效交易數'] += 1; group['獲勝'] += value > 0; group['累積模擬損益'] += value
    state['fingerprints'], state['added'] = fingerprints, len(added)
    count, wins, losses = len(closed), state['wins'], state['losses']
    insufficient = sum(bool(r.get('資料缺口') or r.get('到期未確認') or
                            r.get('狀態') in ('資料不足', '監控中斷')) for r in records)
    metrics = {'追蹤執行紀錄數': len(records), '含資料缺口的執行紀錄數': sum(bool(r.get('資料缺口')) for r in records), '待確認執行紀錄數': insufficient,
               '有效交易數': count, '獲勝': wins, '虧損': losses,
               '勝率(%)': wins / count * 100 if count else None,
               '累積模擬損益': state['equity'], '平均獲利': state['profit'] / wins if wins else None,
               '平均虧損': state['loss'] / losses if losses else None,
               '獲利因子': state['profit'] / abs(state['loss']) if losses else None,
               '每筆期望值': state['equity'] / count if count else None, '最大回撤': state['drawdown'],
               '平均R值': state['r_total'] / state['r_count'] if state['r_count'] else None,
               '保利出場比例(%)': state['protected'] / count * 100 if count else None,
               '可計入績效比例(%)': count / len(records) * 100 if records else None,
               '資料完整率(%)': sum(not r.get('資料缺口', False) and r.get('狀態') != '資料不足' for r in records) / len(records) * 100 if records else None}
    reference = [row for row in records if gap_reference_trade(row)]
    reference_count = len(reference)
    reference_wins = sum(number(row['模擬損益']) > 0 for row in reference)
    reference_losses = sum(number(row['模擬損益']) < 0 for row in reference)
    reference_pnl = sum(number(row['模擬損益']) for row in reference)
    combined = count + reference_count
    metrics.update({'缺口參考交易數': reference_count, '缺口參考獲勝': reference_wins, '缺口參考虧損': reference_losses,
                    '缺口參考勝率(%)': reference_wins / reference_count * 100 if reference_count else None,
                    '缺口參考損益': reference_pnl, '合併參考交易數': combined,
                    '合併參考獲勝': wins + reference_wins, '合併參考虧損': losses + reference_losses,
                    '合併參考勝率(%)': (wins + reference_wins) / combined * 100 if combined else None,
                    '合併參考損益': state['equity'] + reference_pnl})
    groups = [{**g, '勝率(%)':g['獲勝']/g['有效交易數']*100} for g in state['groups'].values()]

    # Count published executions too, including candidates still waiting for a fill.
    volume_counts = {}
    for record in records:
        flag = record.get('條件快照', {}).get('近5分放量替代')
        if isinstance(flag, bool):
            verdict = '符合' if flag else '未符合'
            volume_counts[verdict] = volume_counts.get(verdict, 0) + 1
    for verdict, total in volume_counts.items():
        group = next((g for g in groups if g.get('進場條件') == '近5分放量替代' and g['判定'] == verdict), None)
        if group is None:
            group = {'進場條件': '近5分放量替代', '判定': verdict, '有效交易數': 0, '獲勝': 0,
                     '累積模擬損益': 0, '勝率(%)': None}
            groups.append(group)
        group['已發布訊號數'] = total
    patterns = {}
    for record in records:
        if record.get('市場') == '股票' and record.get('策略') == '當沖':
            key = (record.get('策略類型') or '趨勢突破型（舊版）', record.get('策略版本', '未取得'))
            patterns.setdefault(key, []).append(record)
    verified_ids = {r.get('交易ID') for r in closed}
    for (pattern, version), cohort in patterns.items():
        verified = sorted((r for r in cohort if r.get('交易ID') in verified_ids),
                          key=lambda r: (r.get('結案時間', ''), r.get('交易ID', '')))
        pnl = [float(r['模擬損益']) for r in verified]
        equity = peak = drawdown = 0.
        for net in pnl:
            equity += net
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
        gains, losses = [n for n in pnl if n > 0], [n for n in pnl if n < 0]
        groups.append({'策略類型': pattern, '策略版本': version, '已發布訊號數': len(cohort),
                       '實際進場率(%)': sum(r.get('模擬進場價') is not None for r in cohort) / len(cohort) * 100,
                       '有效交易數': len(pnl), '獲勝': len(gains), '勝率(%)': len(gains) / len(pnl) * 100 if pnl else None,
                       '累積模擬損益': sum(pnl), '平均獲利': sum(gains) / len(gains) if gains else None,
                       '平均虧損': sum(losses) / len(losses) if losses else None,
                       '每筆期望值': sum(pnl) / len(pnl) if pnl else None, '最大回撤': drawdown if pnl else None,
                       '訊號失效比例(%)': sum(r.get('狀態') == '訊號失效' for r in cohort) / len(cohort) * 100,
                       '資料缺口比例(%)': sum(bool(r.get('資料缺口')) for r in cohort) / len(cohort) * 100})
    return metrics, pd.DataFrame(groups), data


def plan_performance(records):
    plans = {}
    for row in records:
        if row.get('原始計畫ID'):
            plans.setdefault(row['原始計畫ID'], []).append(row)
    result, first, repeated = [], [], []
    for key, rows in plans.items():
        valid = [row for row in rows if row.get('狀態') == '已平倉' and not row.get('資料缺口')
                 and row.get('同步確認') and number(row.get('模擬損益')) is not None]
        first += [row for row in valid if row['進場次數'] == 1]
        repeated += [row for row in valid if row['進場次數'] > 1]
        known = {row['交易ID'] for row in rows}
        complete = all(not row.get('前次執行ID') or row['前次執行ID'] in known for row in rows)
        latest = trade_display(max(rows, key=lambda row: (row['進場次數'], row['來源時間'])))
        triggered = any(row.get('模擬進場價') is not None for row in rows)
        result.append({'原始計畫ID': key, **plan_labels(rows[0]), '策略版本': rows[0]['策略版本'],
                       '商品': str(rows[0].get('代碼', '')) + ' ' + str(rows[0].get('名稱', '')),
                       '已觸發': triggered, '執行鏈完整': complete,
                       '行情證據完整': all(not row.get('資料缺口') and row.get('狀態') not in ('資料不足','監控中斷') for row in rows),
                       '未進場分類': '' if triggered else latest.get('未進場分類', '等待進場'),
                       '訊號失效原因': '' if triggered else latest.get('訊號失效原因', ''),
                       '有效交易數': len(valid), '計畫累積損益': sum(row['模擬損益'] for row in valid) if complete else None,
                       '未確認執行數': sum(bool(row.get('資料缺口') or not row.get('同步確認') or row.get('狀態') in ACTIVE) for row in rows)})
    count = len(result)
    triggered = sum(row['已觸發'] for row in result)
    metrics = {'原始計畫數': count, '已觸發原始計畫數': triggered,
               '首次有效交易數': len(first), '二次以上有效交易數': len(repeated), '計畫觸發率(%)': triggered / count * 100 if count else None,
               '計畫有效率(%)': sum(row['有效交易數'] > 0 for row in result) / triggered * 100 if triggered and all(row['執行鏈完整'] for row in result) else None,
               '首次進場勝率(%)': sum(row['模擬損益'] > 0 for row in first) / len(first) * 100 if first else None,
               '二次以上勝率(%)': sum(row['模擬損益'] > 0 for row in repeated) / len(repeated) * 100 if repeated else None}
    return metrics, pd.DataFrame(result)


def excel_report(records):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.utils import get_column_letter
    light = [{**{key: value for key, value in row.items() if key != '事件'},
              '事件數': sum(e.get('次數', 1) for e in row.get('事件', []))} for row in records]
    metrics, groups, data = performance(light)
    book = Workbook(write_only=True)
    long_sheet = None
    price_columns = {'訊號價','進場價','停損價','目標價','模擬進場價','模擬出場價','保利價','最新價'}
    numeric_columns = price_columns | {'毛損益', '模擬損益', '交易成本', '停損淨損益', '停損淨額差異',
                                       '缺口前價', '缺口後價', '缺漏起序', '缺漏迄序', '缺口前序號', '缺口後序號', '缺口間隔秒數', '缺口累計量差額'}
    def write(name, columns, rows):
        nonlocal long_sheet
        sheet, page, count = None, 0, 0
        for values in rows:
            if sheet is None or count >= 1_000_000:
                page += 1
                sheet = book.create_sheet(name if page == 1 else name + str(page))
                sheet.freeze_panes = 'A2'
                sheet.auto_filter.ref = f'A1:{get_column_letter(len(columns))}1000000'
                for i, column in enumerate(columns, 1):
                    sheet.column_dimensions[get_column_letter(i)].width = min(45, max(12, len(str(column)) * 2 + 4))
                sheet.append(columns)
                count = 0
            output = []
            for column, value in zip(columns, values):
                if date_format := model_date_column_format(column):
                    value = model_date_text(value, date_format)
                elif column in numeric_columns:
                    value = number(value)
                if isinstance(value, (dict, list, tuple)):
                    value = json.dumps(value, ensure_ascii=False, default=str)
                if isinstance(value, str) and len(value) > 16000:
                    if long_sheet is None:
                        long_sheet = book.create_sheet('長文字')
                        long_sheet.append(['交易ID', '事件ID', '欄位', '分段', '總段數', '文字'])
                    row = dict(zip(columns, values))
                    parts = [value[i:i+16000] for i in range(0, len(value), 16000)]
                    for index, part in enumerate(parts, 1):
                        cell = WriteOnlyCell(long_sheet, value=part)
                        cell.data_type = 's'
                        long_sheet.append([row.get('交易ID', ''), row.get('事件ID', ''), column, index, len(parts), cell])
                    value = f'完整文字見長文字：{column}（{len(parts)}段）'
                if not isinstance(value, (str, bool, int, float)) and value is not None:
                    value = None if pd.isna(value) else str(value)
                if isinstance(value, float) and not math.isfinite(value):
                    value = None
                cell = WriteOnlyCell(sheet, value=value)
                if column in price_columns and isinstance(value, (int, float)):
                    cell.number_format = '#,##0.########'
                if isinstance(value, str):
                    cell.data_type = 's'
                output.append(cell)
            sheet.append(output)
            count += 1
        if sheet is None:
            book.create_sheet(name).append(columns)
    operability, termination = short_wave_operability(light)
    for name, report_rows in [('短波可操作性', [operability] if operability else []), ('短波失效原因', termination)]:
        if report_rows:
            frame = pd.DataFrame(report_rows)
            write(name, list(frame.columns), frame.itertuples(index=False, name=None))
    reference = data.loc[data['績效分類'] == '缺口參考'] if '績效分類' in data else pd.DataFrame(columns=['交易ID','績效分類','模擬損益'])
    for name, frame in [('總覽', pd.DataFrame([metrics])), ('參考績效', pd.DataFrame(reference_performance_rows(metrics))),
                        ('缺口參考交易', reference), ('策略與指標', groups), ('歷史明細', data)]:
        write(name, list(frame.columns), frame.itertuples(index=False, name=None))
    event_columns = list(dict.fromkeys(['交易ID', '商品', '進場次數', '顯示訊息', '缺口偵測階段', '缺口前行情時間', '缺口後行情時間', '缺口前價', '缺口後價',
        '缺口前串流', '缺口後串流', '缺漏起序', '缺漏迄序', '缺口前序號', '缺口後序號', '缺口間隔秒數', '缺口累計量差額'] + [key for row in records for event in row.get('事件', []) for key in event]))
    write('事件', event_columns, (tuple(row['交易ID'] if key == '交易ID' else
                                str(row.get('代碼','')) + ' ' + str(row.get('名稱','')) if key == '商品' else
                                row.get('進場次數', 1) if key == '進場次數' else
                                event_message(row, event) if key == '顯示訊息' else event.get(key) for key in event_columns)
                                for row in records for item in row.get('事件', [])
                                for event in [{**item, **gap_display(row, item)}]))
    if any(row.get('原始計畫ID') for row in records):
        _, plans = plan_performance(light)
        write('原始計畫', list(plans.columns), plans.itertuples(index=False, name=None))
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def database_busy(exc):
    return (isinstance(exc, sqlite3.OperationalError)
            and (getattr(exc, 'sqlite_errorcode', 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED))


class ModelTracker:
    """One bounded writer per app process; SQLite outbox survives restart, monthly cloud scopes merge."""
    def __init__(self, path, url='', sync_seconds=30, start=True, market_open=None):
        self.path, self.url, self.sync_seconds = str(path), url, sync_seconds
        self.market_open = market_open or (lambda row: True)
        self.queue = queue.Queue(maxsize=512)
        self.status = '尚未同步' if url else '僅本機保存；尚未設定 Google Sheet'
        self.synced_at = None
        self.error = ''
        self.revision = 0
        self.closed = False
        self.stop = threading.Event()
        self.overloaded = False
        self._overload_lock = threading.Lock()
        self._overload_scope = {}
        self.last_activity = time.monotonic()
        self.last_gap_check = 0
        self.last_gap_repair = {}
        self.leases = {}
        self.primary_streams = {}
        self.source_quotes = {}
        self.entry_permissions = {}
        self.health = {'錯誤次數':0}
        self.last_sync = 0
        self.month_versions = {}
        self.sync_positions = {}
        self._sent_digests = {}
        self.hydrated = not bool(url)
        self.history_months = frozenset()
        self.history_range = None
        self.loaded_days = {}
        self.archive_requests = frozenset()
        self.write_lock = threading.RLock()
        self._db_attempts = threading.local()
        self._last_wal_checkpoint = time.monotonic()
        with self._observe_db_lock('journal_mode'), closing(self.db()) as db:
            db.execute('PRAGMA journal_mode=WAL')
        with self.write_db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS trades (id TEXT PRIMARY KEY, month TEXT, slot TEXT, state TEXT, body TEXT, dirty INTEGER)')
            db.execute('CREATE INDEX IF NOT EXISTS trades_month ON trades(month)')
            db.execute('CREATE INDEX IF NOT EXISTS trades_state ON trades(state,slot)')
            db.execute('CREATE INDEX IF NOT EXISTS trades_slot ON trades(slot)')
            db.execute("CREATE INDEX IF NOT EXISTS trades_plan ON trades(json_extract(body,'$.原始計畫ID'))")
            db.execute('CREATE TABLE IF NOT EXISTS model_plans (id TEXT PRIMARY KEY, trade_id TEXT, ordinal INTEGER, scope TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS model_plans_scope ON model_plans(scope)')
            db.execute('CREATE TABLE IF NOT EXISTS model_candidate_events (id TEXT PRIMARY KEY, day TEXT, scope TEXT, body TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS model_candidate_events_day ON model_candidate_events(day,scope)')
            db.execute('CREATE TABLE IF NOT EXISTS missed_entries (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS model_diagnostics (day TEXT, scope TEXT, body TEXT, PRIMARY KEY(day,scope))')
            db.execute("CREATE INDEX IF NOT EXISTS trades_replan ON trades(json_extract(body,'$.重新觸發來源ID'))")
            db.execute('CREATE TABLE IF NOT EXISTS model_event_archives (id TEXT PRIMARY KEY, sha TEXT, body TEXT)')
            # Private to this SQLite ledger. Never sync watchdog clocks to Sheets.
            db.execute('CREATE TABLE IF NOT EXISTS index_monitors (trade_id TEXT PRIMARY KEY, expires REAL NOT NULL)')
            db.execute('DELETE FROM index_monitors WHERE expires<=?', (time.time(),))
            db.execute('''CREATE TABLE IF NOT EXISTS stock_gap_recovery (
                id TEXT PRIMARY KEY, day TEXT NOT NULL, checkpoint TEXT NOT NULL, first TEXT NOT NULL,
                last TEXT, attempts INTEGER NOT NULL DEFAULT 0, tried REAL NOT NULL DEFAULT 0, status TEXT)''')
            db.execute('DELETE FROM stock_gap_recovery WHERE day<?', ((datetime.now(TZ)-timedelta(days=7)).date().isoformat(),))
            for raw in db.execute("SELECT body FROM trades WHERE state IN ('等待進場','模擬持倉')").fetchall():
                row = json.loads(raw[0])
                if self._index_monitored(db, row):
                    continue
                previous_time = row['來源時間']
                self._stock_gap_checkpoint(db, row)
                row['資料缺口'] = True
                event(row, '監控中斷', datetime.now(TZ).isoformat(), '服務重新啟動；未確認區間不回填')
                row['來源時間'] = previous_time
                self.store(db, row)
        self.thread = None
        self.sync_thread = None
        if start:
            self.thread = threading.Thread(target=self.run, name='model-tracker', daemon=True)
            self.thread.start()
            if self.url:
                self.sync_thread = threading.Thread(target=self.run_sync, name='model-sync', daemon=True)
                self.sync_thread.start()

    def db(self):
        conn = sqlite3.connect(self.path, timeout=5)
        conn.execute('PRAGMA synchronous=NORMAL')
        conn.execute('PRAGMA wal_autocheckpoint=400')
        return conn

    @contextmanager
    def write_db(self):
        # Only short local transactions share this lock; HTTP and UI reads never hold it.
        with self.write_lock, self._observe_db_lock('write_db'), closing(self.db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    @contextmanager
    def _observe_db_lock(self, operation):
        try:
            yield
        except sqlite3.OperationalError as exc:
            if database_busy(exc):
                attempt = getattr(self._db_attempts, 'count', 0) + 1
                self._db_attempts.count = attempt
                waiter = threading.current_thread().name
                self.health['最近 SQLite 鎖定'] = {
                    '時間': datetime.now(TZ).isoformat(), '等候端': waiter,
                    '操作': operation, '持鎖者': 'SQLite 未提供', '連續失敗次數': attempt,
                }
                if attempt == 1 or attempt & (attempt - 1) == 0:
                    logger.warning('SQLite lock at %s, operation=%s waiter=%s holder=unknown attempt=%d (%s)',
                                   self.health['最近 SQLite 鎖定']['時間'], operation, waiter, attempt,
                                   getattr(exc, 'sqlite_errorname', 'UNKNOWN'))
            raise
        else:
            self._db_attempts.count = 0

    def submit_confirmed(self, signals, quotes):
        """Return a receipt completed only after the local evidence transaction commits.

        A full queue is backpressure for this producer: the retained source ticks are
        retried from the committed cursor. If they have rolled out of the buffer,
        the existing sequence/epoch checks identify the affected trade's real gap.
        """
        receipt = Future()
        if self.closed or not self.submit(signals, quotes, receipt=receipt):
            return None
        return receipt

    def submit(self, signals, quotes, *, receipt=None):
        signals = _deduplicate_futures_batch(signals)
        batch = (signals, quotes) if receipt is None else (signals, quotes, receipt)
        if not signals and quotes and all(quote.get('盤前評估') for quote in quotes.values()):
            try:
                self.queue.put_nowait(batch)
                return True
            except queue.Full:
                return False
        self.last_activity = time.monotonic()
        for key, quote in quotes.items():
            lease = (self.last_activity, max(30, float(quote.get('更新秒數',5)) * 3))
            if '僅追蹤持倉' in quote:
                for trade_id in quote['僅追蹤持倉']:
                    self.leases[(key, trade_id)] = lease
            else:
                self.leases[key] = lease
        try:
            self.queue.put_nowait(batch)
            return True
        except queue.Full:
            if receipt is not None:
                return False
            # Legacy producers without acknowledged replay can lose a batch;
            # mark only the products/positions actually in that rejected batch.
            rejected = {(key, trade_id) for key, quote in quotes.items()
                        for trade_id in quote.get('僅追蹤持倉', (None,))}
            rejected.update((f"{signal['市場']}|{signal['商品鍵']}", None) for signal in signals
                            if signal.get('市場') and signal.get('商品鍵'))
            with self._overload_lock:
                self._overload_scope.update(dict.fromkeys(rejected, object()))
                self.overloaded = bool(self._overload_scope)
            self.error = '記錄佇列已滿；保留資料缺口，不阻塞行情'
            return False

    def records(self, start=None, end=None, details=True):
        with closing(self.db()) as db, db:
            projection = 'body' if details else "json_set(json_remove(body,'$.事件'),'$.事件數',COALESCE(json_extract(body,'$.事件數'),json_array_length(body,'$.事件'),0))"
            rows = db.execute(f'SELECT {projection} FROM trades WHERE month >= ? AND month <= ? ORDER BY month,id',
                              (start or '000000', end or '999999')).fetchall()
        result = [json.loads(r[0]) for r in rows]
        for row in result:
            row.update(plan_labels(row))
        return result

    def details(self, ids):
        ids = list(dict.fromkeys(ids))
        result = []
        with closing(self.db()) as db:
            for offset in range(0, len(ids), 200):
                chunk = ids[offset:offset+200]
                result += [json.loads(row[0]) for row in db.execute(
                    'SELECT body FROM trades WHERE id IN (' + ','.join('?' for _ in chunk) + ')', chunk)]
            for row in result:
                reference = row.get('事件封存')
                if reference:
                    saved = db.execute('SELECT body FROM model_event_archives WHERE id=? AND sha=?', (row['交易ID'], reference['sha'])).fetchone()
                    if saved is None:
                        raise ValueError('完整原始事件尚在載入，請稍後再匯出')
                    combined = {event['事件ID']: event for event in json.loads(saved[0])}
                    combined.update({event['事件ID']: event for event in row.get('事件', [])})
                    row['事件'] = sorted(combined.values(), key=lambda event: event['時間'])
        return result

    def events_ready(self, ids, request=False):
        ids = list(dict.fromkeys(ids))
        missing = set()
        with closing(self.db()) as db:
            for offset in range(0, len(ids), 200):
                chunk = ids[offset:offset+200]
                rows = db.execute("SELECT id,json_extract(body,'$.事件封存') FROM trades WHERE id IN (" + ','.join('?' for _ in chunk) + ')', chunk)
                for key, raw in rows:
                    if not raw:
                        continue
                    reference = json.loads(raw)
                    if not db.execute('SELECT 1 FROM model_event_archives WHERE id=? AND sha=?', (key, reference['sha'])).fetchone():
                        missing.add(reference['scope'])
        if request and missing:
            self.archive_requests = self.archive_requests | missing
            self.last_activity = time.monotonic()
        return not missing

    def load_event_archive(self, scope):
        data = self.remote_get(scope)
        if data.get('model_event_archive') != 1 or not isinstance(data.get('records'), list):
            raise ValueError('原始事件封存格式無效；保留資料')
        for record in data['records']:
            text = record.get('events_json', '')
            if hashlib.sha256(text.encode()).hexdigest() != record.get('sha') or not isinstance(json.loads(text), list):
                raise ValueError('原始事件封存校驗不一致；保留資料')
        for offset in range(0, len(data['records']), 20):
            with self.write_db() as db:
                for record in data['records'][offset:offset+20]:
                    db.execute('INSERT OR REPLACE INTO model_event_archives VALUES (?,?,?)', (record['交易ID'], record['sha'], record['events_json']))
        self.archive_requests = self.archive_requests - {scope}
        self.revision += 1

    def events(self, ids, limit=500):
        ids = list(dict.fromkeys(ids))[:100]
        if not ids:
            return []
        if not self.events_ready(ids, request=True):
            return []
        with closing(self.db()) as db:
            query = ','.join('?' for _ in ids)
            archived = db.execute('SELECT a.id,e.value FROM model_event_archives a,json_each(a.body) e WHERE a.id IN (' + query + ') LIMIT ?', [*ids, limit]).fetchall()
            rows = archived
            if len(rows) < limit:
                known = {json.loads(body)['事件ID'] for _, body in rows}
                live = db.execute("SELECT t.id,e.value FROM trades t,json_each(t.body,'$.事件') e WHERE t.id IN (" + query + ') LIMIT ?', [*ids, limit]).fetchall()
                rows += [(key, body) for key, body in live if json.loads(body)['事件ID'] not in known][:limit-len(rows)]
        return [{**json.loads(body), '交易ID': key} for key, body in rows]

    def request_history(self, start, end):
        self.history_range = (pd.Timestamp(start).strftime('%Y%m%d'), pd.Timestamp(end).strftime('%Y%m%d'))
        self.history_months = frozenset(period.strftime('%Y%m') for period in pd.period_range(start, end, freq='M'))
        self.last_activity = time.monotonic()

    def plan_records(self, ids, end):
        ids = list(dict.fromkeys(ids))
        result = []
        with closing(self.db()) as db:
            for offset in range(0, len(ids), 100):
                chunk = ids[offset:offset+100]
                query = "SELECT json_remove(body,'$.事件') FROM trades WHERE json_extract(body,'$.原始計畫ID') IN (" + ','.join('?' for _ in chunk) + ") AND json_extract(body,'$.交易日')<=?"
                result += [json.loads(row[0]) for row in db.execute(query, [*chunk, str(end)])]
        known = {row['交易ID'] for row in result}
        missing = {row['前次執行月份'] for row in result if row.get('前次執行月份') and row.get('前次執行ID') not in known}
        self.history_months = self.history_months | missing
        return result

    def sync_days(self, catalog, month):
        # Futures night sessions carry the next exchange date, including long holidays.
        days = catalog.get('model_days', {}).get(month)
        if days is None:
            return None
        selected = self.history_range
        yesterday = (datetime.now(TZ) - pd.Timedelta(days=1)).strftime('%Y%m%d')
        if not isinstance(days, dict) or not days:
            raise ValueError('交易日索引不完整')
        result = set()
        for day, active in days.items():
            if not re.fullmatch(month + r'\d{2}', day) or not isinstance(active, bool):
                raise ValueError('交易日索引無效')
            if (active or day >= yesterday or (selected and selected[0] <= day <= selected[1])
                    or (month in self.history_months and (not selected or not selected[0][:6] <= month <= selected[1][:6]))):
                result.add(day)
        return frozenset(result)

    def sync_months(self, catalog, pending):
        if catalog.get('model_history') != 1:
            return sorted(set(pending + catalog.get('model_months', [])))
        if catalog.get('model_daily') == 1:
            available = catalog.get('model_months', [])
            needed = [m for m in available if self.sync_days(catalog, m) != frozenset()
                      and (m in catalog.get('model_days', {}) or m in self.history_months
                           or catalog.get('model_active_months', {}).get(m, True)
                           or m >= (datetime.now(TZ) - pd.Timedelta(days=1)).strftime('%Y%m'))]
            # Unconverted active months still require a legacy read.
            return list(dict.fromkeys(sorted(pending, reverse=True) + sorted(needed, reverse=True)))
        cutoff = (datetime.now(TZ) - pd.Timedelta(days=90)).strftime('%Y%m')
        active = {month for month, value in catalog.get('model_active_months', {}).items() if value}
        return sorted(set(pending) | (set(self.history_months) & set(catalog.get('model_months', []))) | active |
                      {month for month in catalog.get('model_months', []) if month >= cutoff})

    def active_plans(self, source, day):
        month = day[:7].replace('-', '')
        with closing(self.db()) as db, db:
            rows = db.execute("SELECT body FROM trades WHERE month=? AND state IN ('等待進場','模擬持倉','監控中斷','資料不足') AND json_extract(body,'$.計畫來源')=? AND json_extract(body,'$.交易日')=?", (month, source, day)).fetchall()
        return [row for raw in rows if (row := json.loads(raw[0])).get('計畫來源') == source and row.get('交易日') == day]

    def open_stock_positions(self, codes, day):
        positions = {}
        with closing(self.db()) as db:
            for code in codes:
                prefix = code + '|股票|'
                for trade_id, mode, stream, seq, source in db.execute("""SELECT id,json_extract(body,'$.策略'),
                    json_extract(body,'$.串流識別'),json_extract(body,'$.最後序號'),json_extract(body,'$.來源時間')
                    FROM trades WHERE slot>=? AND slot<? AND state IN ('模擬持倉','監控中斷','資料不足')
                    AND json_extract(body,'$.模擬進場價') IS NOT NULL
                    AND json_extract(body,'$.模擬出場價') IS NULL
                    AND (json_extract(body,'$.策略')='波段' OR json_extract(body,'$.交易日')=?)
                    """, (prefix, prefix + '\uffff', day)):
                    positions[trade_id] = {'商品鍵': code, '策略': mode, '市場': '股票', '交易日': day,
                                           '串流識別': stream, '最後序號': seq, '來源時間': source}
        return positions

    def open_futures_positions(self, day):
        with closing(self.db()) as db:
            return [json.loads(body) for body, in db.execute("""
                SELECT json_remove(body,'$.事件') FROM trades
                WHERE state IN ('模擬持倉','監控中斷','資料不足')
                AND json_extract(body,'$.計畫來源')='股期戰略室'
                AND json_extract(body,'$.市場')='期貨'
                AND json_extract(body,'$.模擬進場價') IS NOT NULL
                AND json_extract(body,'$.模擬出場價') IS NULL
                AND (json_extract(body,'$.策略')='波段' OR json_extract(body,'$.交易日')=?)
                AND NOT COALESCE(json_extract(body,'$.到期未確認'),0)""", (day,))]

    def still_held(self, ids):
        if not ids:
            return set()
        with closing(self.db()) as db:
            return {trade_id for (trade_id,) in db.execute("""SELECT id FROM trades
                WHERE id IN (SELECT value FROM json_each(?))
                AND state IN ('模擬持倉','監控中斷','資料不足')
                AND json_extract(body,'$.模擬進場價') IS NOT NULL
                AND json_extract(body,'$.模擬出場價') IS NULL
                AND NOT COALESCE(json_extract(body,'$.到期未確認'),0)""", (json.dumps(list(ids)),))}

    def stock_close_candidates(self, through):
        """Only already-entered stock day trades still missing an exit."""
        with closing(self.db()) as db:
            rows = db.execute("""SELECT DISTINCT json_extract(body,'$.交易日'), json_extract(body,'$.商品鍵')
                FROM trades WHERE state IN ('模擬持倉','監控中斷','資料不足')
                AND json_extract(body,'$.市場')='股票' AND json_extract(body,'$.策略')='當沖'
                AND json_extract(body,'$.交易日')<=? AND json_extract(body,'$.進場時間') IS NOT NULL
                AND json_extract(body,'$.模擬進場價')>0 AND json_extract(body,'$.模擬出場價') IS NULL
                ORDER BY 1 DESC""", (through,)).fetchall()
        days = {}
        for day, code in rows:
            if code and stamp(day) is not None:
                days.setdefault(day, set()).add(code)
        return days

    def settle_stock_closes(self, day, official_closes, broker_closes=None):
        """Show the closing print provisionally, then book the exchange-confirmed result."""
        broker_closes = broker_closes or {}
        if not official_closes and not broker_closes:
            return 0
        month = day[:7].replace('-', '')
        close_time = f'{day}T13:30:00+08:00'
        cutoff = stamp(close_time)
        count = 0
        with self.write_db() as db:
            rows = db.execute("""SELECT body FROM trades WHERE month=?
                AND state IN ('模擬持倉','監控中斷','資料不足')
                AND json_extract(body,'$.市場')='股票' AND json_extract(body,'$.策略')='當沖'
                AND json_extract(body,'$.交易日')=?""", (month, day)).fetchall()
            for raw, in rows:
                row = json.loads(raw)
                code = row.get('商品鍵')
                close = number(official_closes.get(code))
                entry = number(row.get('模擬進場價'))
                entered = stamp(row.get('進場時間'))
                if (entry is None or entry <= 0 or entered is None or entered >= cutoff
                        or entered.date().isoformat() != day or row.get('模擬出場價') is not None):
                    continue
                last = stamp(row.get('來源時間'))
                prior = row.get('暫定收盤') or {}
                broker = broker_closes.get(code) or {}
                observed = stamp(broker.get('time'))
                price = number(broker.get('price'))
                if (observed is not None and cutoff <= observed < cutoff + timedelta(minutes=4)
                        and price is not None and price > 0):
                    seq = broker.get('sequence')
                    last_seq = row.get('最後序號')
                    volumes = broker.get('volumes')
                    total = number(row.get('前次累計成交量'))
                    volume_ok = True
                    if volumes and total is not None:
                        volume_ok = (len(volumes) == 2 and None not in volumes and volumes[1] - volumes[0] == total)
                    continuous = (row['狀態'] == '模擬持倉' and not row.get('資料缺口')
                                  and seq is not None and last_seq is not None and last is not None
                                  and bool(broker.get('stream')) and broker.get('stream') == row.get('串流識別')
                                  and ((seq == last_seq and observed == last)
                                       or (seq == last_seq + 1 and volume_ok and (
                                           0 <= (observed-last).total_seconds() <= 30
                                           or stock_day.auction_bridge(last, observed)))))
                    preview = {**trade_pnl(row, price), '模擬出場價': price,
                               '結案時間': observed.isoformat(), '連續證據': continuous}
                    if not prior or preview['結案時間'] > prior['結案時間']:
                        prior = preview
                if close is None or close <= 0:
                    if prior and prior != row.get('暫定收盤'):
                        row['暫定收盤'] = prior
                        event(row, row['狀態'], prior['結案時間'], '已收到永豐收盤成交，待官方核對')
                        if last is not None:
                            row['來源時間'] = last.isoformat()
                        self.store(db, row)
                        self.revision += 1
                        count += 1
                    continue
                row.pop('暫定收盤', None)
                if row.pop('到期未確認', False):
                    row['資料缺口'] = True
                verified = ((row['狀態'] == '模擬持倉' and last == cutoff and row.get('最後序號') is not None
                             and number(row.get('最新價')) == close)
                            or (prior.get('連續證據') and prior.get('模擬出場價') == close))
                if not verified:
                    row['資料缺口'] = True
                    causes = row.setdefault('資料缺口原因', [])
                    reason = '收盤價已核對；收盤前逐筆行情未完整確認'
                    if reason not in causes:
                        causes.append(reason)
                risk = abs(entry - row['停損價'])
                sign = 1 if row['方向'] in ('多頭', '偏多') else -1
                settled_at = prior.get('結案時間', close_time)
                row.update({**trade_pnl(row, close), '模擬出場價': close, '最新價': close,
                            '結案時間': settled_at, '出場原因': '收盤',
                            '結果(R)': round(sign * (close - entry) / risk, 4) if risk else None})
                reason = '依交易所同日正式收盤價結算'
                if prior and prior['模擬出場價'] != close:
                    reason += f"；永豐暫估 {prior['模擬出場價']:g}，已更正為 {close:g}"
                event(row, '已平倉', settled_at, reason)
                if last is not None and last > stamp(settled_at):
                    row['來源時間'] = last.isoformat()
                if self.url:
                    row['同步確認'] = False
                self.store(db, row)
                self.revision += 1
                count += 1
        return count

    def short_wave_summary(self, key, day):
        """Single index-range read, reused by the UI for each tracker revision."""
        prefix = key + '|期貨|當沖|'
        with closing(self.db()) as db:
            rows = [json.loads(body) for body, in db.execute(
                """SELECT json_remove(body,'$.事件') FROM trades WHERE slot>=? AND slot<? AND json_extract(body,'$.交易日')=?
                ORDER BY COALESCE(json_extract(body,'$.結案時間'), json_extract(body,'$.訊號失效時間'),
                                  json_extract(body,'$.進場時間'), json_extract(body,'$.建立時間')) DESC""",
                (prefix, prefix + '\\uffff', day))]
        entered = [row for row in rows if row.get('模擬進場價') is not None]
        complete = [row for row in entered if row['狀態'] == '已平倉'
                    and not row.get('資料缺口') and number(row.get('模擬損益')) is not None]
        pending_sync = sum(row.get('識別版本') == 2 and not row.get('同步確認') for row in complete)
        entered_gaps = sum(bool(row.get('資料缺口')) for row in entered)
        unentered_gaps = sum(bool(row.get('資料缺口')) for row in rows if row.get('模擬進場價') is None)
        return {
            **wave4.streak(entered),
            'confirmed': len(entered),
            'valid': len(complete) - pending_sync,
            'open': sum(row['狀態'] in ACTIVE for row in entered),
            'gaps': entered_gaps + unentered_gaps,
            'entered_gaps': entered_gaps,
            'unentered_gaps': unentered_gaps,
            'pending_sync': pending_sync,
            'recent': entered[:3],
            'recent_events': [row for row in rows if row.get('提醒觸發時間') or row['狀態'] == '訊號失效'][:3],
            'current': next((row for row in rows if row['狀態'] in ACTIVE and row.get('模擬進場價') is not None),
                            next((row for row in rows if row['狀態'] in ACTIVE), rows[0] if rows else None)),

        }

    def index_recent_trades(self, keys, day, limit=5):
        """Newest entered index-plan trades across the 5/15/60 minute models for one trading day."""
        if not keys or not day:
            return []
        rows = []
        with closing(self.db()) as db:
            for key in keys:
                prefix = key + '|期貨|當沖|'
                rows.extend(json.loads(body) for body, in db.execute(
                    """SELECT json_remove(body,'$.事件') FROM trades WHERE slot>=? AND slot<?
                    AND json_extract(body,'$.交易日')=? AND json_extract(body,'$.計畫來源')='指數操作計畫'
                    AND json_extract(body,'$.模擬進場價') IS NOT NULL""",
                    (prefix, prefix + '\uffff', day)))
        rows.sort(key=lambda row: str(row.get('結案時間') or row.get('訊號失效時間')
                                      or row.get('進場時間') or row.get('建立時間') or ''), reverse=True)
        return rows[:limit]

    def index_timeframe_history(self, key, day):
        """Newest-first trades for one index timeframe lane (all directions) on one trading day."""
        if not key or not day:
            return []
        prefix = key + '|期貨|當沖|'
        with closing(self.db()) as db:
            rows = [json.loads(body) for body, in db.execute(
                """SELECT json_remove(body,'$.事件') FROM trades WHERE slot>=? AND slot<?
                AND json_extract(body,'$.交易日')=? AND json_extract(body,'$.計畫來源')='指數操作計畫'""",
                (prefix, prefix + '\uffff', day))]
        rows.sort(key=lambda row: str(row.get('結案時間') or row.get('訊號失效時間')
                                      or row.get('進場時間') or row.get('建立時間') or ''), reverse=True)
        return rows

    def protection_plans(self, market, keys, mode, day, source=None, display_day=None):
        """Bounded current-plan reads by indexed instrument, without loading performance history."""
        result = {}
        previous_fields = ('交易ID','狀態','方向','進場次數','出場原因','結案時間','模擬進場價','模擬損益','資料缺口','識別版本','同步確認','原始計畫ID')
        previous_paths = ','.join("'$." + field + "'" for field in previous_fields)
        with closing(self.db()) as db:
            for key in keys:
                prefix = f'{key}|{market}|{mode}|'
                raw = db.execute(f"""SELECT t.body,json_extract(p.body,{previous_paths}) FROM trades t LEFT JOIN trades p ON p.id=json_extract(t.body,'$.前次執行ID')
                    WHERE t.slot>=? AND t.slot<?
                    AND json_extract(t.body, '$.保利規則')=?
                    AND (json_extract(t.body, '$.計畫來源')=? OR (?='股期戰略室' AND json_extract(t.body, '$.計畫來源') IS NULL))
                    AND ((?='波段' AND (t.state IN ('等待進場','模擬持倉','監控中斷','資料不足')
                        OR date(json_extract(t.body,'$.結案時間'),'+8 hours')=?)) OR json_extract(t.body, '$.交易日')=?)
                    ORDER BY (t.state IN ('模擬持倉','監控中斷','資料不足') AND json_extract(t.body, '$.模擬進場價') IS NOT NULL) DESC,
                    julianday(replace(COALESCE(NULLIF(json_extract(t.body,'$.結案時間'),''),
                        NULLIF(json_extract(t.body,'$.訊號失效時間'),''),NULLIF(json_extract(t.body,'$.進場時間'),''),
                        NULLIF(json_extract(t.body,'$.建立時間'),''),json_extract(t.body,'$.來源時間')),'/','-')) DESC,
                    COALESCE(json_extract(t.body,'$.進場次數'),1) DESC,t.rowid DESC LIMIT 1""", (prefix, prefix + '\uffff', PROTECTION_POLICY, source or '股期戰略室', source or '股期戰略室', mode, display_day or day, day)).fetchone()
                if raw:
                    result[str(key)] = json.loads(raw[0])
                    if raw[1]:
                        previous = dict(zip(previous_fields,json.loads(raw[1])))
                        if previous['原始計畫ID'] == result[str(key)].get('原始計畫ID'):
                            result[str(key)]['_前次出場'] = previous
        return result

    def store(self, db, row, dirty=1):
        row.update(plan_labels(row))
        db.execute('INSERT INTO trades VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,body=excluded.body,dirty=MAX(trades.dirty,excluded.dirty)',
                   (row['交易ID'], row['交易日'][:7].replace('-', '').replace('/', ''),
                    trade_slot(row),
                    row['狀態'], json.dumps(row, ensure_ascii=False), dirty))
        if row.get('識別版本') == 2:
            db.execute('''INSERT INTO model_plans VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE
                SET trade_id=excluded.trade_id,ordinal=excluded.ordinal,scope=excluded.scope
                WHERE excluded.ordinal>model_plans.ordinal OR excluded.trade_id=model_plans.trade_id''',
                (row['原始計畫ID'], row['交易ID'], row['進場次數'], plan_scope(row)))

    @staticmethod
    def _replacement(db, row, signal):
        # The existing plan-v2 digest includes the actual entry deadline. Never mutate the parent.
        last = db.execute('''SELECT state,coalesce(json_extract(body,'$.訊號失效時間'),json_extract(body,'$.結案時間')),
                   json_extract(body,'$.訊號失效原因'),json_extract(body,'$.到期時間'),json_extract(body,'$.資料缺口')
            FROM trades
            WHERE slot=? AND json_extract(body,'$.交易日')=?
            ORDER BY json_extract(body,'$.建立時間') DESC LIMIT 1''',
            (trade_slot(row), row['交易日'])).fetchone()
        end = stamp(row['條件快照'].get('結構時間'))
        if not last or end is None or stamp(last[1]) is None:
            return None
        # An expired entry window may only restart after another completed bar and a verified exit.
        if last[0] != '訊號失效' and not (last[0] == '已平倉' and not last[4]
                and stamp(last[3]) is not None and stamp(last[3]) <= end):
            return None
        minutes = 15 if row['計畫類型'] == index_policy.KINDS[1] else 60
        deadline = end + pd.Timedelta(minutes=minutes)
        rolled = last[2] == '重擬計畫到期，等待新完成棒' and stamp(last[3]) == end
        if not ((rolled or stamp(last[1]) < end) and end <= stamp(row['來源時間']) < deadline):
            return None
        if not row.get('進場許可') or entry_economics(row, row['進場價'])['未建立原因']:
            return None
        return new_trade(dict(signal, 到期時間=deadline.isoformat(), 重擬有效期=True))

    @staticmethod
    def _failure_guard(db, row):
        recent = db.execute('''SELECT json_extract(body,'$.結案時間'),json_extract(body,'$.出場原因'),
                json_extract(body,'$.進場價'),json_extract(body,'$.資料缺口') FROM trades
            WHERE slot=? AND state='已平倉' AND json_extract(body,'$.交易日')=?
            ORDER BY 1 DESC LIMIT 2''', (trade_slot(row), row['交易日'])).fetchall()
        cfg = index_policy.short_rules(row)
        if cfg and recent:
            ts, reason, level, gap = recent[0]
            closed, planned = stamp(ts), stamp(row['來源時間'])
            radius = cfg['retry_radius_r'] * abs(row['進場價'] - row['停損價'])
            if (not gap and reason in ('停損', '即時硬停損', '突破失敗') and closed and planned
                    and 0 < (planned - closed).total_seconds() <= cfg['retry_seconds']
                    and number(level) is not None and abs(level - row['進場價']) <= radius):
                # Reuse the normal breakout/retest guard; do not extend the two-loss window.
                row['連敗截止'] = (closed + pd.Timedelta(seconds=cfg['retry_seconds'])).isoformat()
                row['連敗重驗'] = (1 if row['方向'] == '偏多' else -1) * (level - row['進場價'])
        if len(recent) != 2 or any(gap or reason not in ('停損', '即時硬停損', '突破失敗') or stamp(ts) is None
                                   for ts, reason, _, gap in recent):
            return
        sign = 1 if row['方向'] == '偏多' else -1
        deadline = stamp(recent[-1][0]) + pd.Timedelta(seconds=index_policy.policy(row)['failure_window'])
        if not stamp(recent[0][0]) < stamp(row['來源時間']) <= deadline:
            return
        row['連敗截止'] = deadline.isoformat()
        row['連敗重驗'] = max(sign*(level-row['進場價']) for _, _, level, _ in recent)

    def process(self, signals, quotes):
        preopen = {key: quote for key, quote in quotes.items() if quote.get('盤前評估')}
        if preopen:
            quotes = {key: quote for key, quote in quotes.items() if key not in preopen}
            if not signals and not quotes:
                with self.write_db() as db:
                    self.record_diagnostics(db, [], preopen)
                return
        from monitoring import enabled
        track_misses = enabled('missed')
        selected = {}
        now = time.monotonic()
        for key, quote in quotes.items():
            stream = quote.get('串流識別')
            if not stream:
                selected[key] = quote
                continue
            sources = self.source_quotes.setdefault(key, {})
            sources[stream] = (now, quote)
            for old in list(sources):
                if now - sources[old][0] > 120:
                    sources.pop(old)
            primary = self.primary_streams.get(key, stream)
            if primary.split(':')[0] == stream.split(':')[0] and primary != stream:
                primary = stream  # Same connection has a new transport/buffer epoch.
            holding_only = '僅追蹤持倉' in quote
            chosen = sources.get(primary)
            if not holding_only and chosen and '僅追蹤持倉' in chosen[1]:
                primary, chosen = stream, sources[stream]
            if chosen is None or not chosen[1].get('有效') or now - chosen[0] > 30:
                candidates = [(name, value) for name, value in sources.items() if value[1].get('有效')
                              and now-value[0] <= 30 and (holding_only or '僅追蹤持倉' not in value[1])]
                if candidates:
                    primary, chosen = max(candidates, key=lambda item: str(item[1][1].get('來源時間','')))
            self.primary_streams[key] = primary
            if holding_only and chosen and chosen[1] is not quote:
                continue  # A hidden producer cannot replay another producer's entry permissions.
            selected[key] = chosen[1] if chosen else quote
        applied_source = all(selected.get(key) is quote for key, quote in quotes.items())
        quotes = selected
        with self._overload_lock:
            rejected = dict(self._overload_scope)
        with self.write_db() as db:
            if rejected:
                for raw in db.execute("SELECT body FROM trades WHERE state IN ('等待進場','模擬持倉','監控中斷','資料不足')").fetchall():
                    row = json.loads(raw[0])
                    key = row['市場'] + '|' + row['商品鍵']
                    if (key, None) not in rejected and (key, row['交易ID']) not in rejected:
                        continue
                    row['資料缺口'] = True
                    event(row, '監控中斷', datetime.now(TZ).isoformat(), '記錄佇列滿載，成交證據未確認')
                    self.store(db, row)
                    self.revision += 1
            for signal in _deduplicate_futures_batch(signals):
                row = new_trade(signal)
                if row.get('失效重觸規則') == 'executable-reset-v1':
                    quality = entry_economics(row, row['進場價'])
                    if quality['未建立原因'] or (quality.get('原始RR') or 0) + 1e-9 < stock_plan_rr(row):
                        continue
                    row.update(quality)
                if row.get('識別版本') == 2 and not self.url:
                    row['同步確認'] = True
                existing = db.execute('SELECT body FROM trades WHERE id=?', (row['交易ID'],)).fetchone()
                # One active simulation per instrument/mode/direction/version; a changing plan is not a new fill.
                slot = trade_slot(row)
                open_rows = db.execute("SELECT body FROM trades WHERE slot=? AND state IN ('等待進場','模擬持倉','監控中斷','資料不足')", (slot,)).fetchall()
                same_open = any(r.get('狀態') in ACTIVE and (row['策略'] != '當沖' or r.get('交易日') == row['交易日']) and all(r.get(k) == row.get(k) for k in ('商品鍵', '市場', '策略', '策略版本', '方向'))
                                for r in (json.loads(x[0]) for x in open_rows))
                if not same_open and _is_cross_room_futures_signal(row):
                    futures_prefix = row['商品鍵'] + '|期貨|' + row['策略'] + '|'
                    if row['策略'] == '當沖':
                        same_open = db.execute("""SELECT 1 FROM trades WHERE slot>=? AND slot<?
                            AND state IN ('等待進場','模擬持倉','監控中斷','資料不足')
                            AND json_extract(body,'$.交易日')=? LIMIT 1""",
                            (futures_prefix, futures_prefix + '\uffff', row['交易日'])).fetchone() is not None
                    else:
                        same_open = db.execute("""SELECT 1 FROM trades WHERE slot>=? AND slot<?
                            AND state IN ('等待進場','模擬持倉','監控中斷','資料不足') LIMIT 1""",
                            (futures_prefix, futures_prefix + '\uffff')).fetchone() is not None
                if not same_open and row.get('進場型態識別'):
                    prefix = row['商品鍵'] + '|股票|當沖|'
                    same_open = db.execute("""SELECT 1 FROM trades WHERE slot>=? AND slot<?
                        AND state IN ('模擬持倉','監控中斷','資料不足')
                        AND json_extract(body,'$.交易日')=?
                        AND json_extract(body,'$.模擬進場價') IS NOT NULL LIMIT 1""",
                        (prefix, prefix + '\\uffff', row['交易日'])).fetchone() is not None
                if not same_open and (row.get('短波鎖定') or index_policy.policy(row)):
                    prefix = row['商品鍵'] + '|期貨|當沖|'
                    same_open = db.execute("""SELECT 1 FROM trades WHERE slot>=? AND slot<?
                        AND state IN ('等待進場','模擬持倉','監控中斷','資料不足')
                        AND json_extract(body,'$.交易日')=? LIMIT 1""",
                        (prefix, prefix + '\\uffff', row['交易日'])).fetchone() is not None
                if (existing and not same_open and index_policy.adaptive(row) and not row.get('短波鎖定')
                        and json.loads(existing[0])['狀態'] == '訊號失效'):
                    q = quotes.get(row['市場'] + '|' + row['商品鍵'])
                    if q is not None and (not q.get('有效') or q.get('休市') or q.get('暫停記錄新交易')):
                        continue
                    row = self._replacement(db, row, signal)
                    if row is None or db.execute('SELECT 1 FROM trades WHERE id=?', (row['交易ID'],)).fetchone():
                        continue
                    row['同步確認'] = not bool(self.url)
                    existing = None
                if not existing and not same_open and wave4.enabled(row):
                    if index_policy.policy(row):
                        last = db.execute('''SELECT json_remove(body,'$.事件') FROM trades
                            WHERE slot>=? AND slot<? AND state='訊號失效' AND json_extract(body,'$.交易日')=?
                            ORDER BY json_extract(body,'$.訊號失效時間') DESC LIMIT 1''',
                            (prefix, prefix + chr(65535), row['交易日'])).fetchone()
                        if last and index_policy.duplicate(json.loads(last[0]), row):
                            continue
                    # Another session may have closed a trade since this producer last read the ledger.
                    latest = [dict(狀態='已平倉', 結案時間=end, 出場原因=reason, 方向=side) for end, reason, side in db.execute(
                        """SELECT json_extract(body,'$.結案時間'),json_extract(body,'$.出場原因'),json_extract(body,'$.方向')
                           FROM trades WHERE slot>=? AND slot<? AND state='已平倉'
                           AND json_extract(body,'$.交易日')=? ORDER BY 1 DESC LIMIT 3""",
                        (prefix, prefix + chr(65535), row['交易日']))]
                    published = stamp(row.get('計畫發布時間'))
                    if (published is None or (latest and (not latest[0]['結案時間'] or published <= stamp(latest[0]['結案時間'])))
                            or wave4.cooldown(wave4.streak(latest), published, row)):
                        continue
                if not existing and not same_open:
                    rt_cfg = index_policy.rt_rules(row)
                    if rt_cfg:
                        prefix_rt = row['商品鍵'] + '|期貨|當沖|'
                        hist_rows = [json.loads(body) for body, in db.execute(
                            """SELECT json_remove(body,'$.事件') FROM trades WHERE slot>=? AND slot<?
                            AND json_extract(body,'$.交易日')=? AND json_extract(body,'$.計畫來源')='指數操作計畫'""",
                            (prefix_rt, prefix_rt + '\uffff', row['交易日']))]
                        hist_rows.sort(key=lambda r: str(r.get('結案時間') or r.get('訊號失效時間')
                                                         or r.get('進場時間') or r.get('建立時間') or ''), reverse=True)
                        b_start = row.get('基準K棒時間') or row.get('來源時間')
                        b_end = row.get('窗口到期時間') or row.get('到期時間')
                        if not b_end:
                            _, b_end = index_rt.current_bar_bounds(b_start, row.get('計畫類型'))
                        cd_bars = int(rt_cfg['rt_15m_cooldown_bars'] if row['計畫類型'] == '日線／15分K' else rt_cfg['rt_60m_cooldown_bars'])
                        if b_start and b_end and index_rt.cooldown_and_same_bar_block(
                                hist_rows, b_start, b_end, row['計畫類型'], cd_bars)['blocked']:
                            continue
                    if index_policy.adaptive(row) and row.get('短波鎖定'):
                        sign = 1 if row['方向'] == '偏多' else -1
                        lo, hi = 0, int(index_policy.short_chase_distance(row) / row['跳動點'])
                        while lo < hi:
                            mid = (lo + hi + 1)//2
                            if entry_quality_reason(row, row['進場價'] + sign*mid*row['跳動點']):
                                hi = mid - 1
                            else:
                                lo = mid
                        row['追價界線'] = row['進場價'] + sign*lo*row['跳動點']
                    if index_policy.adaptive(row) and not rt_cfg:
                        self._failure_guard(db, row)
                    self.store(db, row)
                    self.revision += 1
            entry_quotes = {key: quote for key, quote in quotes.items() if '僅追蹤持倉' not in quote}
            diagnostics = self.record_diagnostics(db, signals, {**entry_quotes, **preopen}) or {}
            active_rows = []
            for key in quotes:
                market, product = key.split('|', 1)
                prefix = product + '|' + market + '|'
                active_rows.extend(db.execute("SELECT body FROM trades WHERE slot>=? AND slot<? AND state IN ('等待進場','模擬持倉','監控中斷','資料不足')", (prefix, prefix + '\uffff')).fetchall())
            active_models = [json.loads(raw[0]) for raw in active_rows]
            if len(active_models) > 1:
                from monitoring import enabled
                if enabled('evidence'):
                    for duplicate, kept_id in overlapping_positions(active_models):
                        duplicate['重複持倉隔離'] = kept_id
                        event(duplicate, '訊號失效', duplicate['來源時間'],
                              '重複持倉已隔離，保留原成交證據，另追蹤 ' + kept_id[:10])
                        self.store(db, duplicate)
                        self.revision += 1
                        self.health['重複持倉隔離'] = self.health.get('重複持倉隔離', 0) + 1
            occupied = {(r['商品鍵'], r['交易日']) for r in active_models
                        if r.get('短波鎖定') and r.get('模擬進場價') is not None}
            # A remote sync can restore another pending ID. Keep the earliest publication only.
            first = {}
            for item in active_models:
                if item.get('短波鎖定') and item.get('模擬進場價') is None:
                    key = (item['商品鍵'], item['交易日'])
                    order = (item.get('計畫發布時間') or item['來源時間'], item['交易ID'])
                    first[key] = min(first.get(key, order), order)
            for row in active_models:
                quote = quotes.get(row['市場'] + '|' + row['商品鍵'])
                if (quote is None or (quote.get('休市') and not quote.get('收盤確認') and not quote.get('短波撤銷原因'))
                        or row['狀態'] not in ACTIVE):
                    continue
                if (row.get('計畫來源') == '指數操作計畫' and row.get('模擬進場價') is None
                        and quote.get('指數版本') and quote.get('有效')
                        and (index_policy.policy(row) or {}).get('tag') != quote['指數版本']
                        and quote['來源時間'] >= row['來源時間']):
                    event(row, '訊號失效', quote['來源時間'], '策略升版，舊待進場計畫已取消')
                    self.store(db, row)
                    self.revision += 1
                    continue
                lane = (row['商品鍵'], row['交易日'])
                if (row.get('短波鎖定') and row.get('模擬進場價') is None
                        and (lane in occupied or first[lane][1] != row['交易ID'])):
                    event(row, '訊號失效', max(row['來源時間'], quote['來源時間']),
                          '同契約已有短波持倉' if lane in occupied else '同契約已有較早發布的短波計畫')
                    self.store(db, row)
                    self.revision += 1
                    continue
                held_ids = quote.get('僅追蹤持倉')
                if held_ids is not None and (row['交易ID'] not in held_ids or row.get('模擬進場價') is None):
                    continue
                if quote.get('策略') and quote['策略'] != row['策略'] and row.get('模擬進場價') is None:
                    continue
                stock_room = row.get('計畫來源') == '股期戰略室'
                owner_key = row['市場'] + '|' + row['商品鍵']
                owner = self.leases.get((owner_key, row['交易ID']) if held_ids is not None else owner_key)
                live_owner = (stock_room and owner and time.monotonic() - owner[0] <= owner[1]
                              and quote.get('串流識別') and quote.get('序號') is not None)
                if ((row.get('計畫來源') == '指數操作計畫' or live_owner)
                        and (quote.get('有效') or (live_owner and quote.get('等待新成交')))
                        and quote.get('交易日') == row['交易日']):
                    # Commit alongside the observed trade, with no new polling or cloud writes.
                    expires = time.time() + (owner[1] - (time.monotonic() - owner[0]) if live_owner
                                             else max(30, float(quote.get('更新秒數', 5)) * 3))
                    db.execute('''INSERT INTO index_monitors VALUES (?,?)
                                  ON CONFLICT(trade_id) DO UPDATE SET expires=excluded.expires
                                  WHERE index_monitors.expires < excluded.expires''', (row['交易ID'], expires))
                if (quote.get('暖機等待') and row.get('最後序號') is None and row.get('模擬進場價') is None
                        and (not row.get('到期時間') or stamp(quote['來源時間']) < stamp(row['到期時間']))):
                    if row['狀態'] != '資料不足':
                        event(row, '資料不足', row['來源時間'], '等待第一組串流成交證據，尚未確認進場')
                        self.store(db, row)
                        self.revision += 1
                    continue
                updated = row
                observe = (track_misses and row.get('計畫來源') == '股期戰略室' and row.get('策略') == '當沖'
                           and row.get('模擬進場價') is None and not row.get('資料缺口')
                           and row.get('交易日') == quote.get('交易日') and quote.get('有效')
                           and not quote.get('暫停記錄新交易') and not quote.get('休市'))
                if observe:
                    try:
                        raw_watch = db.execute('SELECT body FROM missed_entries WHERE id=?', (row['交易ID'],)).fetchone()
                        watch = json.loads(raw_watch[0]) if raw_watch else {}
                        before = watch.copy()
                    except (sqlite3.Error, ValueError, AttributeError):
                        observe = False
                        self.health['觀察異常'] = True
                evidence = quote.get('成交證據', [])
                quote = dict(quote)
                prior_time, prior_price = row.get('來源時間'), row.get('最新價', row.get('訊號價'))
                # Stream timestamps normally match verbatim; parse only cross-format bridges.
                quote['銜接確認'] = any(t.get('來源時間') == prior_time and t.get('價格') == prior_price for t in evidence)
                if not quote['銜接確認']:
                    prior_stamp = stamp(prior_time)
                    quote['銜接確認'] = any(t.get('價格') == prior_price and stamp(t.get('來源時間')) == prior_stamp for t in evidence)
                permission = self.entry_permissions.get((row['市場'] + '|' + row['商品鍵'], row['策略']), {})
                permission_time = stamp(permission.get('進場品質時間'))
                current_time = stamp(quote.get('進場品質時間'))
                continuous = (permission.get('有效') and permission.get('交易日') == quote.get('交易日')
                              and permission.get('串流識別') == quote.get('串流識別')
                              and permission_time is not None and current_time is not None
                              and 0 <= (current_time - permission_time).total_seconds() <= max(30, float(quote.get('更新秒數', 5)) * 3))
                for tick in evidence:
                    if str(tick.get('來源時間', '')) < str(updated['來源時間']):
                        seq = tick.get('序號')
                        if (tick.get('串流識別') == updated.get('串流識別') and seq is not None
                                and updated.get('最後序號') is not None and seq > updated['最後序號']):
                            updated = self._advance_with_gap_capture(db, updated, {**quote, **tick})
                            self.health['時間倒序筆數'] = self.health.get('時間倒序筆數',0)+1
                        else:
                            self.health['重播略過筆數'] = self.health.get('重播略過筆數',0)+1
                        continue
                    if (tick.get('串流識別') == updated.get('串流識別') and tick.get('序號') is not None
                            and updated.get('最後序號') is not None and tick['序號']>updated['最後序號']+1):
                        self.health['記錄缺序次數'] = self.health.get('記錄缺序次數',0)+1
                    sample = {**quote, **tick}
                    # A new decision applies from its publication time, never to earlier observed fills.
                    tick_time = stamp(tick.get('來源時間')) if continuous and (updated.get('模擬進場價') is None or stock_day.adaptive_exit(updated) or futures_day.enabled(updated)) else None
                    if tick_time is not None and permission_time <= tick_time < current_time:
                        sample.update({field: permission.get(field) for field in ('進場缺項', '進場品質許可', '進場品質方向', '進場品質時間', '進場型態識別', '指標快照', '進場型態版本')})
                        if stock_day.adaptive_exit(updated) or futures_day.enabled(updated):
                            sample['市場環境'] = permission.get('市場環境')
                    previous = updated
                    updated = self._advance_with_gap_capture(db, updated, sample)
                    if observe:
                        observe_miss(watch, previous, updated, sample)
                if not evidence or not quote.get('有效') or quote.get('短波撤銷原因'):
                    previous = updated
                    updated = self._advance_with_gap_capture(db, updated, quote)
                    if observe:
                        observe_miss(watch, previous, updated, quote)
                if observe and watch != before and updated.get('模擬進場價') is None:
                    try:
                        updated = {**updated, '接近未進場摘要': dict(watch)}
                        db.execute('INSERT OR REPLACE INTO missed_entries VALUES (?,?)',
                                   (row['交易ID'], json.dumps(watch, ensure_ascii=False)))
                    except sqlite3.Error:
                        self.health['觀察異常'] = True
                snapshot = diagnostics.get(owner_key)
                if (stock_room and snapshot and snapshot['交易日'] == row['交易日']
                        and snapshot.get('策略版本') == row.get('策略版本')
                        and snapshot.get('計畫類型') == row.get('計畫類型')):
                    updated = {**updated, '盤中診斷摘要': snapshot}
                if updated != row:
                    if updated.get('短波鎖定') and updated.get('模擬進場價') is not None:
                        occupied.add(lane)
                    self.store(db, updated)
                    self.revision += 1
            self.reenter(db, entry_quotes)
            self.replan(db, entry_quotes)
        if rejected:
            with self._overload_lock:
                for identity, marker in rejected.items():
                    if self._overload_scope.get(identity) is marker:
                        self._overload_scope.pop(identity, None)
                self.overloaded = bool(self._overload_scope)
        for key, quote in entry_quotes.items():
            if quote.get('策略') and quote.get('進場品質時間'):
                identity = (key, quote['策略'])
                previous_time = stamp(self.entry_permissions.get(identity, {}).get('進場品質時間'))
                current_time = stamp(quote['進場品質時間'])
                if current_time is not None and (previous_time is None or current_time >= previous_time):
                    self.entry_permissions[identity] = {
                        field: quote.get(field) for field in ('進場缺項', '進場品質許可', '進場品質方向', '進場品質時間', '進場型態識別', '指標快照', '進場型態版本',
                                                           '有效', '交易日', '串流識別', '候選已重估', '候選計畫', '市場環境', '條件快照', '觸發條件')}
        return applied_source

    def reenter(self, db, quotes):
        seed_fields = ('加碼規則', '交易日', '市場', '商品鍵', '代碼', '名稱', '交易時段', '策略', '策略版本', '方向',
                       '進場價', '停損價', '目標價', '觸發條件', '訊號狀態', '指標快照', '條件快照',
                       '跳動點', '乘數', '期交稅率', '成本設定', '進場品質檢查', '保利規則', '市場環境',
                       '計畫來源', '計畫類型', '策略類型', '策略情境', '進場型態識別', '觸發商品', '商品類型', '選擇權腿', '到期時間', '限定風險寬度',
                       '失效重觸規則', '重新觸發來源ID', '重新觸發解除證據', '原始RR', '淨RR', '計畫可執行性', '可執行進場區間')
        for key, quote in quotes.items():
            if quote.get('短波管理') or not str(quote.get('策略版本', '')).startswith('V1.2'):
                continue
            market, product = key.split('|', 1)
            scope = plan_scope({**quote, '市場': market, '商品鍵': product})
            plans = db.execute("SELECT t.body FROM model_plans p JOIN trades t ON t.id=p.trade_id WHERE p.scope=? AND t.state='已平倉'", (scope,)).fetchall()
            fresh = quote.get('再入規則') == 'fresh-plan-v1' and quote.get('計畫來源') == '股期戰略室'
            if fresh:
                # One revalidated candidate per direction; never restart an older closed chain.
                latest = {}
                for raw, in plans:
                    item = json.loads(raw)
                    if item['方向'] not in latest or item['結案時間'] > json.loads(latest[item['方向']])['結案時間']:
                        latest[item['方向']] = raw
                plans = [(raw,) for raw in latest.values()]
            permission = self.entry_permissions.get((key, quote.get('策略')), {})
            before, current = stamp(permission.get('進場品質時間')), stamp(quote.get('進場品質時間'))
            permit_bridge = (permission.get('有效') and before is not None and current is not None
                             and permission.get('串流識別') == quote.get('串流識別')
                             and 0 <= (current-before).total_seconds() <= max(30, float(quote.get('更新秒數', 5)) * 3))
            for raw, in plans:
                row = json.loads(raw)
                if index_policy.rt_rules(row):
                    continue
                # Historical repair changes evidence classification, not live re-entry eligibility.
                interrupted = bool(row.get('資料缺口') or row.get('成交缺口回補'))
                stop_with_gap = (interrupted and fresh and row['策略'] == '當沖'
                                 and row.get('出場原因') == '停損' and row.get('模擬進場價') is not None)
                if index_policy.adaptive(row) and row.get('重擬有效期') and stamp(quote.get('來源時間')) is not None and stamp(quote['來源時間']) >= stamp(row['到期時間']):
                    continue
                if index_policy.adaptive(row) and db.execute(
                        "SELECT 1 FROM trades WHERE slot>=? AND slot<? AND state IN ('等待進場','模擬持倉','監控中斷','資料不足') AND json_extract(body,'$.交易日')=? LIMIT 1",
                        (product+'|期貨|當沖|', product+'|期貨|當沖|'+chr(65535), row['交易日'])).fetchone():
                    continue
                if '指數版本' in quote and (not quote['指數版本'] or (index_policy.policy(row) or {}).get('tag') != quote['指數版本']):
                    continue
                if (row['狀態'] != '已平倉' or (interrupted and not stop_with_gap)
                        or (row['策略'] == '當沖' and row['交易日'] != quote.get('交易日'))):
                    continue
                if quote.get('休市') or not quote.get('有效'):
                    if row.get('重入解除'):
                        row['重入解除'] = None
                        row['重入等待原因'] = '行情或時段不足；等待新鮮條件重新解除及成立'
                        self.store(db, row)
                        self.revision += 1
                    continue
                original = json.loads(raw)
                closed_time = stamp(row['結案時間'])
                cursor_time = stamp(row.get('重入來源時間') or row['結案時間'])
                cursor_seq = row.get('重入最後序號', row.get('最後序號'))
                cursor_stream = row.get('重入串流識別', row.get('串流識別'))
                cursor_total = number(row.get('重入前次累計成交量', row.get('前次累計成交量')))
                gap_limit = max(30, float(quote.get('更新秒數', 5)) * 3)
                cleared = row.get('重入解除')
                for tick in quote.get('成交證據', []):
                    sample = {**quote, **tick}
                    ts = stamp(sample.get('來源時間'))
                    seq, stream = sample.get('序號'), sample.get('串流識別')
                    if ts is None or ts <= closed_time or (cursor_time is not None and ts < cursor_time):
                        continue
                    if stream == cursor_stream and seq is not None and cursor_seq is not None and seq <= cursor_seq:
                        continue
                    if permit_bridge and before <= ts < current:
                        sample.update({field: permission.get(field) for field in (
                            '進場品質許可', '進場品質方向', '進場品質時間', '進場型態識別', '指標快照', '進場型態版本',
                            '候選已重估', '候選計畫', '市場環境', '條件快照', '觸發條件')})
                    sequential = bool(stream == cursor_stream and seq is not None and cursor_seq is not None and seq == cursor_seq + 1)
                    volume_delta = None
                    if row.get('市場') == '股票':
                        previous_total = cursor_total
                        cursor_total = None
                        volumes = sample.get('股票成交量')
                        if isinstance(volumes, (list, tuple)) and len(volumes) == 2:
                            tick_volume, current_total = map(number, volumes)
                            if tick_volume is not None and current_total is not None and 0 <= tick_volume <= current_total and current_total > 0:
                                cursor_total = current_total
                                if sequential and previous_total is not None and cursor_time is not None and cursor_time.date() == ts.date():
                                    volume_delta = current_total - previous_total - tick_volume
                    elapsed = (ts - cursor_time).total_seconds() if cursor_time is not None else None
                    quiet_stock = bool(row.get('市場') == '股票' and sequential and volume_delta == 0
                                       and cursor_time is not None and cursor_time.date() == ts.date()
                                       and elapsed is not None and elapsed >= 0)
                    continuous = bool(cursor_time is not None and sequential
                                      and (volume_delta is None or volume_delta <= 0)
                                      and (0 <= elapsed <= gap_limit or quiet_stock))
                    if not continuous or not sample.get('有效'):
                        row.pop('再入守價', None)
                        cleared = None
                    cursor_time, cursor_seq, cursor_stream = ts, seq, stream
                    if row['狀態'] != '已平倉':
                        row = self._advance_with_gap_capture(db, row, sample)
                        if row['狀態'] == '已平倉':
                            self.store(db, row)
                            closed_time, cleared = stamp(row['結案時間']), None
                            cursor_total = number(row.get('前次累計成交量'))
                        continue
                    row.update({'重入來源時間': ts.isoformat(), '重入最後序號': seq, '重入串流識別': stream})
                    if row.get('市場') == '股票':
                        if cursor_total is not None:
                            row['重入前次累計成交量'] = cursor_total
                        else:
                            row.pop('重入前次累計成交量', None)
                    if sample.get('暫停記錄新交易'):
                        cleared = None
                        continue
                    if row.get('到期時間') and ts >= stamp(row['到期時間']):
                        row['重入解除'] = None
                        row['重入等待原因'] = '重擬計畫到期，等新完成棒' if row.get('重擬有效期') else '原契約已到期，不能重新進場'
                        break
                    price = number(sample.get('價格'))
                    if price is None or not sample.get('有效'):
                        row['重入解除'] = None
                        continue
                    direction = sample.get('進場品質方向') or sample.get('許可方向')
                    allowed = sample.get('進場許可', True) and sample.get('進場品質許可', True) and (not direction or direction == row['方向'])
                    current_candidate = sample.get('候選計畫') if fresh else None
                    if fresh:
                        evaluated = stamp(sample.get('進場品質時間'))
                        candidate_time = stamp(current_candidate.get('來源時間')) if current_candidate else None
                        ready = (sample.get('候選已重估') and current_candidate and evaluated is not None
                                 and candidate_time == evaluated and closed_time < evaluated <= ts
                                 and plan_scope(current_candidate) == scope and current_candidate['方向'] == row['方向'])
                        if not ready:
                            row['重入等待原因'] = '等待平倉後原策略與即時盤面重新驗證'
                            continue
                        active = db.execute("SELECT 1 FROM trades WHERE slot=? AND state IN ('等待進場','模擬持倉','監控中斷','資料不足') LIMIT 1", (trade_slot(row),)).fetchone()
                        if active:
                            continue
                        if stock_day.enabled(row):
                            extra = {}
                            if callable(getattr(stock_day, 'sd9', None)) and stock_day.sd9(row):
                                slot_prefix = f"{row.get('商品鍵', '')}|股票|{row.get('策略', '')}|"
                                filled_today = db.execute(
                                    "SELECT COUNT(*) FROM trades WHERE state='已平倉' "
                                    "AND slot>=? AND slot<? "
                                    "AND json_extract(body,'$.交易日')=? "
                                    "AND json_extract(body,'$.模擬進場價') IS NOT NULL",
                                    (slot_prefix, slot_prefix + '\uffff', row.get('交易日')),
                                ).fetchone()[0]
                                extra['daily_reentries'] = max(0, filled_today - 1)
                            reason = stock_day.retry_reason(row, current_candidate, sample.get('指標快照') or {},
                                                            (evaluated - closed_time).total_seconds(), **extra)
                            if reason:
                                row['重入等待原因'] = reason
                                continue
                        elif futures_day.enabled(row):
                            reason = futures_day.retry_reason(row, current_candidate, sample.get('指標快照') or {},
                                                              (evaluated - closed_time).total_seconds())
                            if reason:
                                row['重入等待原因'] = reason
                                continue
                        cleared = {'來源時間': evaluated.isoformat(), '型態':'策略重驗',
                                   '序號':seq, '串流識別':stream, '價格':price}
                    reference_entry = current_candidate['進場價'] if fresh else row['進場價']
                    hit = price >= reference_entry if row['方向'] in ('多頭', '偏多') else price <= reference_entry
                    permit_time = stamp(sample.get('進場許可時間'))
                    if (sample.get('進場許可識別') and sample['進場許可識別'] != row.get('進場許可識別')
                            and permit_time is not None and closed_time < permit_time <= ts):
                        cleared = {'來源時間': permit_time.isoformat(), '許可識別': sample['進場許可識別'], '型態': '新許可'}
                    guard = index_policy.policy(row)
                    if guard:
                        if not continuous or not allowed:
                            row.pop('再入守價', None)
                        sign = 1 if row['方向'] == '偏多' else -1
                        delta = sign * (price - reference_entry)
                        ctx = sample.get('條件快照') or {}
                        same_bar = ctx.get('結構時間') == row['條件快照'].get('結構時間')
                        if (not hit and not cleared and same_bar and ctx.get('逆勢')
                                and delta > -guard['reset_r'] * row['初始風險']):
                            continue
                        if allowed and continuous and cleared and not hit:
                            state = {'條件快照': sample.get('條件快照') or row['條件快照'],
                                     '計畫來源': row['計畫來源'], '計畫類型': row['計畫類型']}
                            if row.get('再入守價'):
                                state['逆勢確認'] = row['再入守價']
                            reason = index_policy.confirm(state, sample, ts, delta, row['跳動點'])
                            row['再入守價'] = state.get('逆勢確認')
                            if reason:
                                row['重入等待原因'] = reason
                                continue
                    if not allowed or not hit:
                        if cleared is None:
                            cleared = {'來源時間': ts.isoformat(), '序號': seq, '串流識別': stream, '價格': price}
                        row['重入等待原因'] = '原進場條件已解除，等待重新成立'
                    elif cleared and continuous and (ts > stamp(cleared['來源時間']) or cleared.get('型態') in ('新許可','策略重驗')):
                        seed = {field: row[field] for field in seed_fields if field in row}
                        if fresh:
                            seed.update({field:current_candidate[field] for field in seed_fields if field in current_candidate
                                         and field not in ('重新觸發來源ID','重新觸發解除證據')})
                        if stop_with_gap:
                            cleared = {**cleared, '前次停損行情缺口': True}
                        seed.update({'來源時間': ts.isoformat(), '訊號價': price, '前次執行ID': row['交易ID'],
                                     '前次執行月份': row['交易日'][:7].replace('-', ''),
                                     '進場次數': row['進場次數'] + 1, '交易日': quote['交易日'],
                                     '成本設定': quote.get('成本設定', seed['成本設定']), '重入解除證據': cleared})
                        for field in ('指標快照', '條件快照', '市場環境', '觸發條件'):
                            if sample.get(field) is not None:
                                seed[field] = sample[field]
                        if guard:
                            seed['條件快照'] = sample.get('條件快照') or seed['條件快照']
                        if seed.get('失效重觸規則') == 'executable-reset-v1':
                            quality = entry_economics(seed,seed['進場價'])
                            seed.update(quality)
                            if quality['未建立原因']:
                                row['重入等待原因'] = quality['未建立原因']
                                row['重入解除'] = cleared
                                continue
                        if stock_day.sd7(row):
                            seed['連續停損'] = row.get('連續停損', 0) + 1 if row.get('出場原因') in stock_day.FAILED_EXITS else 0
                        elif stock_day.enabled(row) or futures_day.enabled(row):
                            seed['連續停損'] = row.get('連續停損', 0) + 1 if row.get('出場原因') == '停損' else 0
                        candidate = new_trade(seed)
                        if index_policy.adaptive(candidate):
                            if row.get('重擬有效期'):
                                candidate['重擬有效期'] = True
                            self._failure_guard(db, candidate)
                        if guard and row.get('再入守價'):
                            candidate['逆勢確認'] = dict(row['再入守價'])
                        candidate = self._advance_with_gap_capture(db, candidate, sample)
                        if guard and candidate.get('逆勢確認'):
                            row['再入守價'] = candidate['逆勢確認']
                        if candidate.get('模擬進場價') is not None and not candidate.get('資料缺口'):
                            candidate['同步確認'] = not bool(self.url)
                            row['重入解除'] = cleared
                            self.store(db, row)
                            self.store(db, candidate)
                            self.revision += 1
                            row, cleared = candidate, None
                            continue
                        row['重入等待原因'] = candidate.get('最後進場等待原因') or candidate.get('異常原因') or '等待完整新成交證據'
                    else:
                        row['重入等待原因'] = '等待原進場條件先解除，不因持續觸價重複建倉'
                    row['重入解除'] = cleared
                if row != original:
                    self.store(db, row)
                    self.revision += 1

    def replan(self, db, quotes):
        """Only new stock/futures rules may replace an unfilled invalid plan after a verified reset."""
        for key, quote in quotes.items():
            if quote.get('短波管理') or not quote.get('候選診斷') or not quote.get('候選已重估'):
                continue
            market, product = key.split('|', 1)
            scope = plan_scope({**quote, '市場':market, '商品鍵':product})
            rows = db.execute("""SELECT t.body FROM model_plans p JOIN trades t ON p.trade_id=t.id
                WHERE p.scope=? AND t.state='訊號失效' AND json_extract(t.body,'$.交易日')=?
                AND json_extract(t.body,'$.失效重觸規則')='executable-reset-v1'
                AND NOT EXISTS (SELECT 1 FROM trades c WHERE json_extract(c.body,'$.重新觸發來源ID')=t.id)""",
                (scope, quote.get('交易日'))).fetchall()
            if not rows:
                continue
            previous = self.entry_permissions.get((key, quote.get('策略')), {})
            before = stamp(previous.get('進場品質時間'))
            published = stamp(quote.get('進場品質時間'))
            published_seq = quote.get('序號')
            gap_limit = max(30, float(quote.get('更新秒數', 5)) * 3)
            bridge = (previous.get('有效') and previous.get('交易日') == quote.get('交易日')
                      and previous.get('串流識別') == quote.get('串流識別')
                      and before is not None and published is not None
                      and 0 <= (published - before).total_seconds() <= gap_limit)
            evidence = quote.get('成交證據', []) if quote.get('有效') and not quote.get('休市') else []
            for raw, in rows:
                row = json.loads(raw)
                if row.get('短波鎖定') or row.get('模擬進場價') is not None or row.get('資料缺口'):
                    continue
                original = json.loads(raw)
                invalidated = stamp(row['訊號失效時間'])
                cursor_time = stamp(row.get('新計畫來源時間', row['訊號失效時間']))
                cursor_seq = row.get('新計畫最後序號', row.get('最後序號'))
                stream = row.get('新計畫串流識別', row.get('串流識別'))
                cursor_total = number(row.get('新計畫前次累計成交量', row.get('前次累計成交量')))
                cleared = row.get('新計畫解除')
                if quote.get('休市') or not quote.get('有效'):
                    cleared = None
                for index, tick in enumerate(evidence):
                    ts, seq = stamp(tick.get('來源時間')), tick.get('序號')
                    if ts is None or invalidated is None or ts <= invalidated or (cursor_time is not None and ts < cursor_time):
                        continue
                    if tick.get('串流識別') == stream and seq is not None and cursor_seq is not None and seq <= cursor_seq:
                        continue
                    sequential = bool(stream == tick.get('串流識別') and seq is not None and cursor_seq is not None and seq == cursor_seq + 1)
                    volume_delta = None
                    if row.get('市場') == '股票':
                        previous_total = cursor_total
                        cursor_total = None
                        volumes = tick.get('股票成交量')
                        if isinstance(volumes, (list, tuple)) and len(volumes) == 2:
                            tick_volume, current_total = map(number, volumes)
                            if tick_volume is not None and current_total is not None and 0 <= tick_volume <= current_total and current_total > 0:
                                cursor_total = current_total
                                if sequential and previous_total is not None and cursor_time is not None and cursor_time.date() == ts.date():
                                    volume_delta = current_total - previous_total - tick_volume
                    elapsed = (ts - cursor_time).total_seconds() if cursor_time is not None else None
                    quiet_stock = bool(row.get('市場') == '股票' and sequential and volume_delta == 0
                                       and cursor_time is not None and cursor_time.date() == ts.date()
                                       and elapsed is not None and elapsed >= 0)
                    continuous = bool(cursor_time is not None and sequential
                                      and (volume_delta is None or volume_delta <= 0)
                                      and (0 <= elapsed <= gap_limit or quiet_stock))
                    if not continuous or not tick.get('有效'):
                        cleared = None
                    cursor_time, cursor_seq, stream = ts, seq, tick.get('串流識別')
                    row.update({'新計畫來源時間':ts.isoformat(), '新計畫最後序號':seq, '新計畫串流識別':stream})
                    if row.get('市場') == '股票':
                        if cursor_total is not None:
                            row['新計畫前次累計成交量'] = cursor_total
                        else:
                            row.pop('新計畫前次累計成交量', None)
                    price = number(tick.get('價格'))
                    if not tick.get('有效') or price is None or price <= 0 or stream != quote.get('串流識別'):
                        continue
                    # Each tick can use only the decision already in effect at its time.
                    permission, permission_time = {}, None
                    if published is not None and (published < ts or (
                        published == ts and (published_seq is None or seq is not None and seq >= published_seq)
                    )):
                        permission, permission_time = quote, published
                    elif bridge and before <= ts:
                        permission, permission_time = previous, before
                    allowed = (bool(permission.get('進場品質許可') and permission.get('進場品質方向') == row['方向'])
                               if permission_time is not None else None)
                    old_hit = price >= row['進場價'] if row['方向'] in ('多頭','偏多') else price <= row['進場價']
                    new_shape = (permission.get('進場型態識別')
                                 and permission['進場型態識別'] != row.get('進場型態識別', '突破'))
                    expired = (stock_day.sd4(row) or futures_day.enabled(row)) and row.get('訊號失效原因') == '等待滿12分鐘，重新評估'
                    if expired and allowed and continuous and cleared is None and permission_time > invalidated:
                        cleared = {'來源時間': ts.isoformat(), '序號': seq, '串流識別': stream, '型態': '逾時重估'}
                        row['新訊號觸發狀態'] = '已解除'
                    elif new_shape and allowed and cleared is None:
                        cleared = {**{k:tick.get(k) for k in ('來源時間','序號','串流識別','價格')}, '型態': '新型態'}
                        row['新訊號觸發狀態'] = '已解除'
                    elif allowed is False or (not old_hit and not new_shape):
                        if cleared is None:
                            cleared = {**{k:tick.get(k) for k in ('來源時間','序號','串流識別','價格')}, '進場許可':allowed}
                        row['新訊號觸發狀態'] = '已解除'
                    elif allowed and cleared and continuous and ts > stamp(cleared['來源時間']):
                        candidate = permission.get('候選計畫')
                        if (not permission.get('候選已重估') or not candidate or candidate['方向'] != row['方向']
                                or plan_scope(candidate) != scope or candidate.get('交易日') != quote.get('交易日')
                                or not invalidated < permission_time or stamp(candidate.get('來源時間')) != permission_time):
                            continue
                        seed = {**candidate, '來源時間':ts.isoformat(), '訊號價':price, '重新觸發來源ID':row['交易ID'],
                                '重新觸發解除證據':cleared, '新訊號觸發狀態':'再次成立', '進場次數':1}
                        seed.pop('前次執行ID', None)
                        quality = entry_economics(seed, seed['進場價'])
                        if quality['未建立原因'] or (quality.get('原始RR') or 0) + 1e-9 < stock_plan_rr(seed):
                            continue
                        seed.update(quality)
                        sample = {**quote, **tick, '進場品質許可': allowed,
                                  '進場品質方向': row['方向'], '進場品質時間': permission_time.isoformat(),
                                  '進場型態識別': permission.get('進場型態識別'),
                                  '進場型態版本': permission.get('進場型態版本'), '指標快照': permission.get('指標快照')}
                        current = self._advance_with_gap_capture(db, new_trade(seed), sample)
                        active = db.execute("SELECT 1 FROM trades WHERE slot=? AND state IN ('等待進場','模擬持倉','監控中斷','資料不足') LIMIT 1",(trade_slot(current),)).fetchone()
                        if current.get('模擬進場價') is not None and not current.get('資料缺口') and not active:
                            current['同步確認'] = not bool(self.url)
                            for later in evidence[index + 1:]:
                                if current['狀態'] not in ACTIVE:
                                    break
                                current = self._advance_with_gap_capture(db, current, {**quote, **later})
                            self.store(db, current)
                            row['新訊號觸發狀態'] = '再次成立'
                            self.revision += 1
                            break
                    else:
                        row['新訊號觸發狀態'] = '已解除' if cleared else '等待解除'
                row['新計畫解除'] = cleared
                row.setdefault('新訊號觸發狀態', '等待解除')
                if row != original:
                    self.store(db, row)
                    self.revision += 1

    def record_diagnostics(self, db, signals, quotes):
        changed = {}
        for key, quote in quotes.items():
            diagnostic = quote.get('候選診斷')
            if not diagnostic:
                continue
            scope = plan_scope({**quote, '市場':key.split('|',1)[0], '商品鍵':key.split('|',1)[1]})
            day = quote['交易日']
            if quote.get('盤前評估'):
                scope += '|盤前參考'
                for verified_day, high, low in quote.get('盤前核對日K', ()):
                    if verified_day >= day:
                        continue
                    prior = db.execute('SELECT body FROM model_diagnostics WHERE day=? AND scope=?', (verified_day, scope)).fetchone()
                    if prior:
                        record = json.loads(prior[0])
                        if record.get('進場價') is not None and record.get('進場點位觸及') is None:
                            record['進場點位觸及'] = low <= record['進場價'] <= high
                            record['停利點位觸及'] = low <= record['目標價'] <= high
                            db.execute('UPDATE model_diagnostics SET body=? WHERE day=? AND scope=?',
                                       (json.dumps(record, ensure_ascii=False), verified_day, scope))
            elif diagnostic.get('策略類型'):
                scope += '|' + diagnostic.get('評估階段', '盤中') + '|' + diagnostic['策略類型']
            raw = db.execute('SELECT body FROM model_diagnostics WHERE day=? AND scope=?',(day,scope)).fetchone()
            old = json.loads(raw[0]) if raw else {}
            status = [diagnostic.get('方向'), diagnostic.get('計畫可執行性'), diagnostic.get('未建立原因')]
            if quote.get('盤前評估'):
                # A day has one forecast per stock and version, even when two rooms show it.
                if old.get('來源時間', '') > quote['來源時間']:
                    continue
                status.append(hashlib.sha256(json.dumps(diagnostic, sort_keys=True, ensure_ascii=False).encode()).hexdigest())
            if old.get('狀態識別') == status:
                continue
            counts = old.get('狀態變更次數', {})
            reason = diagnostic.get('未建立原因') or '候選通過'
            counts[reason] = counts.get(reason,0)+1
            row = {**diagnostic, '交易日':day, '策略版本':quote.get('策略版本'), '計畫來源':quote.get('計畫來源'),
                   '計畫類型':quote.get('計畫類型'), '診斷範圍':scope, '進場許可':'有效' if quote.get('進場品質許可') else '未放行',
                   '來源時間':quote['來源時間'], '狀態識別':status, '狀態變更次數':counts,
                   '候選計畫數':old.get('候選計畫數',0)+bool(diagnostic.get('候選'))}
            if not quote.get('盤前評估'):
                if row.get('計畫來源') == '股期戰略室':
                    changed[key] = row
                evidence = {**diagnostic, '交易日':day, '來源時間':quote['來源時間'],
                            '策略版本':quote.get('策略版本'), '進場許可':row['進場許可']}
                event_id = hashlib.sha256((day+'|'+scope+'|'+quote['來源時間']+'|'+json.dumps(status,ensure_ascii=False)).encode()).hexdigest()
                db.execute('INSERT OR IGNORE INTO model_candidate_events VALUES (?,?,?,?)',
                           (event_id,day,scope,json.dumps(evidence,ensure_ascii=False)))
            db.execute('INSERT INTO model_diagnostics VALUES (?,?,?) ON CONFLICT(day,scope) DO UPDATE SET body=excluded.body',
                       (day,scope,json.dumps(row,ensure_ascii=False)))
        if quotes and all(quote.get('盤前評估') for quote in quotes.values()):
            return
        previous = self.health.get('檢查單調時間')
        now = time.monotonic()
        self.health.update({'檢查單調時間':now, '實際更新間隔':now-previous if previous else None,
                            '成交緩衝筆數':sum(len(q.get('成交證據',[])) for q in quotes.values()),
                            '記錄佇列批次':self.queue.qsize(), '檢查時間':datetime.now(TZ).isoformat()})

        return changed

    def diagnostics(self, start, end):
        with closing(self.db()) as db:
            return [json.loads(raw[0]) for raw in db.execute('SELECT body FROM model_diagnostics WHERE day>=? AND day<=?',(start,end))]

    def missed_entries(self, records):
        # Only requested by the opt-in report. Never scan unrelated historical events.
        chosen = {r['交易ID']: r for r in records if r.get('模擬進場價') is None
                  and r.get('計畫來源') == '股期戰略室' and r.get('策略') == '當沖'}
        ids = list(chosen)
        details = []
        with closing(self.db()) as db:
            for start in range(0, len(ids), 400):
                batch = ids[start:start+400]
                query = 'SELECT id,body FROM missed_entries WHERE id IN (' + ','.join('?' * len(batch)) + ')'
                local = dict(db.execute(query, batch))
                for key in batch:
                    r = chosen[key]
                    w = json.loads(local[key]) if key in local else r.get('接近未進場摘要')
                    if not isinstance(w, dict) or not w.get('接近時間'):
                        continue
                    outcome = w.get('結果', '尚無結論')
                    if r.get('資料缺口') or r.get('狀態') in ('監控中斷','資料不足'):
                        outcome = '缺口未確認'
                    details.append({'交易日': r['交易日'], '商品': str(r['商品鍵'])+' '+str(r.get('名稱','')),
                                    '方向': r['方向'], '接近時間': w['接近時間'], '觸價時間': w.get('觸價時間'),
                                    '主要缺項': w['主要缺項'], '後續觀察': outcome, '結果時間': w.get('結果時間'),
                                    '進': r['進場價'], '目': r['目標價'], '停': r['停損價'], '策略版本': r['策略版本']})
        return sorted(details, key=lambda item: item['接近時間'], reverse=True)

    def diagnostic_events(self, start, end, scopes):
        if not scopes:
            return []
        with closing(self.db()) as db:
            rows = db.execute('SELECT body FROM model_candidate_events WHERE day>=? AND day<=? AND scope IN ('+
                ','.join('?' for _ in scopes)+') ORDER BY rowid DESC LIMIT 500',(start,end,*scopes)).fetchall()
        return [json.loads(raw[0]) for raw in rows]

    @staticmethod
    def _index_monitored(db, row):
        # Another tracker may still be consuming this ID, even during cache recreation.
        return row.get('計畫來源') in ('指數操作計畫', '股期戰略室') and db.execute(
            'SELECT 1 FROM index_monitors WHERE trade_id=? AND expires>?',
            (row['交易ID'], time.time())).fetchone() is not None

    def mark_gaps(self):
        if not self.queue.empty():
            return  # Drain already observed evidence before declaring the producer inactive.
        now = time.monotonic()
        with self.write_db() as db:
            db.execute('DELETE FROM index_monitors WHERE expires<=?', (time.time(),))
            for raw in db.execute("SELECT body FROM trades WHERE state IN ('等待進場','模擬持倉')").fetchall():
                row = json.loads(raw[0])
                if row.get('暫定收盤') or (row['策略'] == '波段' and not self.market_open(row)):
                    continue
                key = row['市場'] + '|' + row['商品鍵']
                leases = (self.leases.get(key), self.leases.get((key, row['交易ID'])))
                if any(lease is not None and now - lease[0] <= lease[1] for lease in leases):
                    continue
                if self._index_monitored(db, row):
                    continue
                if stock_day.awaiting_auction(row, stamp(row.get('來源時間')), datetime.now(TZ)):
                    continue
                self._stock_gap_checkpoint(db, row)
                row['資料缺口'] = True
                # A watchdog event is not a market print. Preserve the evidence cursor.
                source = row.get('來源時間')
                is_index = row.get('計畫來源') == '指數操作計畫'
                reason = '監控逾時，未收到有效行情更新' if is_index else '股期監控逾時，未收到更新'
                evidence = None
                if is_index:
                    evidence = {'前次序號': row.get('最後序號'), '前次累計成交量': row.get('前次累計成交量'),
                                '前次串流識別': row.get('串流識別'), '最近提交秒差': min(
                                    (round(now - lease[0], 2) for lease in leases if lease), default=None)}
                event(row, '監控中斷', datetime.now(TZ).isoformat(), reason + '；未確認區間不回填', evidence)
                if source:
                    row['來源時間'] = source
                self.store(db,row)
                self.revision += 1

        for key, lease in list(self.leases.items()):
            max_age = lease[1] if isinstance(key, tuple) else max(lease[1] * 4, 3600)
            if now - lease[0] > max_age and self.leases.get(key) == lease:
                self.leases.pop(key, None)
        for cache_name in ('entry_permissions', 'source_quotes', 'primary_streams'):
            cache = getattr(self, cache_name, None)
            if isinstance(cache, dict) and len(cache) > 256:
                for old_key in list(cache)[:-256]:
                    cache.pop(old_key, None)

    def _advance_with_gap_capture(self, db, row, quote):
        result = advance(row, quote)
        if result.get('資料缺口'):
            if not row.get('資料缺口'):
                self._stock_gap_checkpoint(db, row)
            if row.get('狀態') != '已平倉' and result.get('狀態') == '已平倉':
                self._stock_gap_terminal(db, result, quote)
        return result

    @staticmethod
    def _stock_gap_checkpoint(db, row):
        if (row.get('市場') not in ('股票','期貨') or row.get('策略') != '當沖'
                or row.get('狀態') != '模擬持倉' or row.get('選擇權腿') or row.get('暫定收盤')
                or row.get('資料缺口') or not row.get('模擬進場價') or not row.get('串流識別')):
            return
        from stock_gap_recovery import first_anchor
        first = first_anchor(row)
        if first is not None:
            checkpoint = {k: v for k, v in row.items() if k not in ('事件', '事件封存')}
            db.execute('INSERT OR IGNORE INTO stock_gap_recovery(id,day,checkpoint,first) VALUES (?,?,?,?)',
                       (row['交易ID'], row['交易日'], json.dumps(checkpoint), json.dumps(first)))

    @staticmethod
    def _stock_gap_terminal(db, row, quote):
        from stock_gap_recovery import anchor, futures_anchor
        if row.get('市場') == '期貨' and not row.get('選擇權腿'):
            last = futures_anchor(quote)
        elif row.get('市場') == '股票' and anchor(quote):
            last = {k: quote[k] for k in ('來源時間','價格','有效','股票成交量')}
        else:
            last = None
        if last and stamp(last['來源時間']) == stamp(row.get('結案時間')):
            last['來源時間'] = stamp(last['來源時間']).isoformat()
            if row.get('計畫來源') == '指數操作計畫' and quote.get('成交證據'):
                from stock_gap_recovery import buffered_prints
                pair = db.execute('SELECT checkpoint,first FROM stock_gap_recovery WHERE id=? AND last IS NULL',
                                  (row['交易ID'],)).fetchone()
                if pair:
                    points = buffered_prints(json.loads(pair[0]), json.loads(pair[1]), last, quote['成交證據'])
                    if points:
                        last['延遲逐筆'] = points
            db.execute('UPDATE stock_gap_recovery SET last=? WHERE id=? AND last IS NULL',
                       (json.dumps(last), row['交易ID']))

    def schedule_stock_gap_repair(self, fetch):
        self._schedule_gap_repair(fetch, '股票')

    def schedule_futures_gap_repair(self, fetch):
        self._schedule_gap_repair(fetch, '期貨')

    def _schedule_gap_repair(self, fetch, market):
        now = time.monotonic()
        if now - self.last_gap_repair.get(market, 0) < 60 or self.closed:
            return
        from stock_gap_recovery import schedule
        if schedule(self._repair_one_stock_gap, fetch, market):
            self.last_gap_repair[market] = now

    def _repair_one_stock_gap(self, fetch, market='股票'):
        from stock_gap_recovery import confirmed_same_close, replay, interval
        now = datetime.now(TZ)
        day = now.date().isoformat()
        floor = day if market == '股票' else (now - timedelta(days=1)).date().isoformat()
        ceiling = day if market == '股票' else (now + timedelta(days=7)).date().isoformat()
        with closing(self.db()) as db:
            if db.execute('SELECT COALESCE(SUM(attempts),0) FROM stock_gap_recovery WHERE tried>=?',
                          (now.replace(hour=0,minute=0,second=0,microsecond=0).timestamp(),)).fetchone()[0] >= 10:
                return
            work = db.execute('''SELECT g.id,g.checkpoint,g.first,g.last,t.body
                FROM stock_gap_recovery g JOIN trades t ON g.id=t.id
                WHERE g.day BETWEEN ? AND ? AND t.state='已平倉' AND g.last IS NOT NULL AND g.attempts<2
                    AND g.tried<? AND g.status IS NULL AND json_extract(g.checkpoint,'$.市場')=?
                    ORDER BY g.tried LIMIT 1''', (floor,ceiling,time.time()-90,market)).fetchone()
        if not work:
            return
        trade_id, checkpoint, first, last, original = work
        saved, first, last, actual = map(json.loads, (checkpoint,first,last,original))
        bounds = interval(first,last)
        with self.write_db() as db:
            if not bounds or (now - bounds[1][0]).total_seconds() > 24 * 3600:
                # A permanently invalid interval should not consume the limited request budget.
                db.execute("UPDATE stock_gap_recovery SET status='invalid-interval' WHERE id=?", (trade_id,))
                return
            began, ended = bounds
            if now < ended[0]:
                db.execute('UPDATE stock_gap_recovery SET tried=? WHERE id=?', (time.time(),trade_id))
                return
            if not db.execute('''UPDATE stock_gap_recovery SET attempts=attempts+1,tried=?
                    WHERE id=? AND status IS NULL AND tried<? AND attempts<2''',
                    (time.time(),trade_id,time.time()-90)).rowcount:
                return
        source = 'Shioaji歷史逐筆'
        try:
            result = None
            points = last.pop('延遲逐筆', None)
            if points and market == '期貨':
                from types import SimpleNamespace
                ts, prices, lots = zip(*points)
                result = replay(saved, first, last, SimpleNamespace(ts=ts, close=prices, volume=lots))
                source = 'Shioaji串流逐筆'
            if result is None:
                source = 'Shioaji歷史逐筆'
                payload = fetch(first['歷史逐筆契約'] if market == '期貨' else actual['商品鍵'], began[0], ended[0])
                result = replay(saved, first, last, payload)
        except Exception:
            return  # Bounded retry; existing record remains unchanged.
        verified = confirmed_same_close(actual,result)
        with self.write_db() as db:
            latest = db.execute('SELECT body FROM trades WHERE id=?', (trade_id,)).fetchone()
            if not latest or latest[0] != original:
                return
            if verified:
                actual['資料缺口'] = False
                actual['成交缺口回補'] = {'來源':source, '起':began[0].isoformat(), '迄':ended[0].isoformat()}
                self.store(db,actual)
                self.revision += 1
            # Unverified returns can become complete later in the session; retry at most once.
            if result is not None or verified:
                db.execute('UPDATE stock_gap_recovery SET status=? WHERE id=?',
                           ('verified' if verified else 'outcome-mismatch',trade_id))

    def remote_get(self, scope, trade_ids=None, *, days=None):
        for attempt in range(3):
            try:
                params = {'scope': scope, 'model_sync': '1', '_ts': time.time_ns()}
                if days is not None:
                    params['days'] = ','.join(sorted(days))
                if trade_ids is not None:
                    params['trade_ids'] = ','.join(trade_ids)
                response = requests.get(self.url, params=params,
                                        headers={'Cache-Control': 'no-cache, no-store, max-age=0', 'Pragma': 'no-cache'},
                                        timeout=(5, 35))
                response.raise_for_status()
                payload = response.json()
            except requests.RequestException as exc:
                self._sync_transport_error(exc)
                if not sheet_transport_is_retryable(exc):
                    raise
                reason = f'HTTP {exc.response.status_code}' if exc.response is not None else type(exc).__name__
            else:
                if not isinstance(payload, dict):
                    raise ValueError('Google Sheet 儲存格式不符，保留待同步')
                if payload.get('error_code') != 'busy':
                    break
                reason = '服務忙碌'
            if attempt == 2:
                raise RuntimeError(f'Google Sheet 暫時無法讀取（{scope}／{reason}，已嘗試 3 次）；保留待同步並自動重試')
            time.sleep(2 ** attempt)
        if payload.get('success') is not True:
            raise ValueError(payload.get('error', 'Google Sheet 讀取失敗'))
        if 'data' in payload and payload['data'] is None:
            return {}
        data = payload.get('data')
        if not isinstance(data, dict):
            raise ValueError('Google Sheet 儲存格式不符，保留待同步')
        return data

    def remote_save(self, scope, data, delta=False):
        ids = [r['交易ID'] for r in data['model_trades']] if delta else None
        try:
            response = requests.post(self.url, json={'scope': scope, 'data': json.dumps(data, ensure_ascii=False),
                                                    'updated_at': datetime.now(TZ).isoformat()}, timeout=(12, 35))
            response.raise_for_status()
        except requests.RequestException as exc:
            self._sync_transport_error(exc)
            if not sheet_transport_is_retryable(exc):
                raise
            # The server may have committed before the connection dropped. Let sync verify the evidence.
            payload = None
        else:
            payload = response.json()
            if not isinstance(payload, dict) or payload.get('success') is not True:
                raise ValueError(payload.get('error', 'Google Sheet 寫入失敗') if isinstance(payload, dict)
                                 else 'Google Sheet 寫入回應格式無效')
        actual = self.remote_get(scope, ids) if delta else self.remote_get(scope)
        if actual.get('model_schema') != 1:
            raise ValueError('Apps Script 尚未部署策略追蹤原子合併 V1.0；資料保留待同步')
        if delta:
            read_version = str(actual.get('model_version', ''))
            if payload is None:
                # The month can be written before its catalog. Require both before clearing dirty rows.
                catalog = self.remote_get('strategy_signals')
                month = scope.split(':', 1)[1]
                versions = catalog.get('model_versions', {})
                indexed = str(versions.get(month, '')) if isinstance(versions, dict) else ''
                if (catalog.get('model_schema') != 1 or month not in catalog.get('model_months', [])
                        or not indexed.isdigit() or not read_version.isdigit() or int(indexed) < int(read_version)):
                    raise ValueError('Google Sheet 寫入逾時，月份索引尚未確認；保留待同步')
                actual['_committed_version'], actual['_previous_version'] = read_version, None
            else:
                version = str(payload.get('model_version', ''))
                previous = str(payload.get('model_previous_version', ''))
                if not version.isdigit() or not read_version.isdigit() or int(read_version) < int(version) or (previous and not previous.isdigit()):
                    raise ValueError('交易同步版本回讀無效；保留待同步')
                actual['_committed_version'], actual['_previous_version'] = version, previous
        return actual

    def sync(self):
        if not self.url:
            return
        started = time.monotonic()
        self.health['同步開始'] = started
        try:
            self._sync_once()
        except Exception as exc:
            if '回讀' in str(exc) or '驗證失敗' in str(exc):
                self.health['回讀差異'] = self.health.get('回讀差異', 0) + 1
            raise
        finally:
            self.health['同步耗時'] = time.monotonic() - started
            self.health.pop('同步開始', None)

    def _sync_transport_error(self, exc):
        if isinstance(exc, (requests.Timeout, TimeoutError)) or 'timed out' in str(exc).lower():
            self.health['同步逾時'] = self.health.get('同步逾時', 0) + 1

    def _sync_once(self):
        catalog = self.remote_get('strategy_signals')
        if catalog.get('model_schema') != 1:
            raise ValueError('Apps Script 尚未部署策略追蹤原子合併 V1.0；資料保留待同步')
        with closing(self.db()) as db, db:
            pending = [r[0] for r in db.execute('SELECT DISTINCT month FROM trades WHERE dirty=1')]
        versions = catalog.get('model_versions', {})
        if not isinstance(versions, dict) or not isinstance(catalog.get('model_months', []), list) or any(not isinstance(m,str) or len(m) != 6 or not m.isdigit() or not 1 <= int(m[4:]) <= 12 for m in catalog.get('model_months', [])):
            raise ValueError('Google Sheet 月份索引無效；保留待同步')
        if catalog.get('model_history') == 1 and not isinstance(catalog.get('model_active_months'), dict):
            raise ValueError('Google Sheet 活動月份索引無效；保留待同步')
        if catalog.get('model_sync') == 2:
            return self.sync_delta(catalog, pending)
        if catalog.get('model_replan') != 1:
            with closing(self.db()) as db:
                if db.execute("SELECT 1 FROM trades WHERE dirty=1 AND json_extract(body,'$.重新觸發來源ID') IS NOT NULL LIMIT 1").fetchone():
                    raise ValueError('Apps Script 尚未支援失效重新觸發；新紀錄保留本機待同步')
        if catalog.get('model_reentry') != 1:
            with closing(self.db()) as db:
                if db.execute("SELECT 1 FROM trades WHERE dirty=1 AND json_extract(body,'$.識別版本')=2 LIMIT 1").fetchone():
                    raise ValueError('Apps Script 尚未支援 V1.2 執行鏈；新紀錄保留本機待同步')
        months = sorted(set(pending + [m for m in catalog.get('model_months', [])
                                      if not self.hydrated or versions.get(m) != self.month_versions.get(m)]))
        for month in months:
            scope = 'strategy_signals:' + month
            remote = self.remote_get(scope).get('model_trades', [])
            if not isinstance(remote,list):
                raise ValueError('Google Sheet 交易紀錄格式無效')
            for row in remote:
                if not isinstance(row,dict) or new_trade(row)['交易ID'] != row.get('交易ID') or row.get('狀態') not in ACTIVE | {'已平倉','訊號失效'}:
                    raise ValueError('Google Sheet 交易ID或狀態無效；保留待同步')
            local = self.records(month, month)
            local_versions = {r['交易ID']: r for r in local}
            merged = merge_trades(remote, local)
            if month in pending:
                actual = self.remote_save(scope, {'model_schema': 1, 'model_trades': merged})
                saved_rows = actual.get('model_trades', [])
                # Apps Script collation can order identical ISO event times differently.
                saved = {r['交易ID']: r for r in merge_trades(saved_rows, saved_rows)}
                if any(r['交易ID'] not in saved or merge_trades([saved[r['交易ID']]], [r])[0] != saved[r['交易ID']] for r in merged):
                    raise ValueError('交易事件回讀不一致；保留待同步並重試')
                catalog_check = self.remote_get('strategy_signals')
                if month not in catalog_check.get('model_months', []):
                    raise ValueError('月份索引回讀不一致；保留待同步')
                merged = list(saved.values())
            self.merge_synced_rows(merged, local_versions if month in pending else {})
            self.month_versions[month] = versions.get(month)
        self.hydrated = True
        self.synced_at = datetime.now(TZ).strftime('%Y/%m/%d %H:%M:%S')
        with closing(self.db()) as db:
            remaining = db.execute('SELECT COUNT(*) FROM trades WHERE dirty=1').fetchone()[0]
        self.status, self.error = (f'已回讀驗證；尚有 {remaining} 筆待同步' if remaining else '已回讀驗證'), ''

    def merge_synced_rows(self, rows, sent=None, *, indexed=False):
        sent = sent or {}
        for row in rows:
            if not isinstance(row, dict) or new_trade(row)['交易ID'] != row.get('交易ID') or row.get('狀態') not in ACTIVE | {'已平倉','訊號失效'}:
                raise ValueError('Google Sheet 交易ID或狀態無效；保留待同步')
        # Migration can meet old local events still waiting to upload; read cold data outside the write lock.
        required = set()
        with closing(self.db()) as db:
            for row in rows:
                reference = row.get('事件封存')
                if reference and db.execute("SELECT 1 FROM trades WHERE id=? AND json_extract(body,'$.事件封存') IS NULL", (row['交易ID'],)).fetchone():
                    if not db.execute('SELECT 1 FROM model_event_archives WHERE id=? AND sha=?', (row['交易ID'], reference['sha'])).fetchone():
                        required.add(reference['scope'])
        for scope in sorted(required):
            self.load_event_archive(scope)
        for offset in range(0, len(rows), 20):
            with self.write_db() as db:
                for row in rows[offset:offset + 20]:
                    raw = db.execute('SELECT body,dirty FROM trades WHERE id=?', (row['交易ID'],)).fetchone()
                    current = json.loads(raw[0]) if raw else None
                    if current and row.get('事件封存') and not current.get('事件封存'):
                        reference = row['事件封存']
                        cached = db.execute('SELECT body FROM model_event_archives WHERE id=? AND sha=?', (row['交易ID'], reference['sha'])).fetchone()
                        if cached is None:
                            self.archive_requests = self.archive_requests | {reference['scope']}
                            raise ValueError('封存核對待重試；保留本機待同步')
                        original = {e['事件ID']: e for e in json.loads(cached[0])}
                        hot = {e['事件ID']: e for e in row['事件']}
                        for value in current.get('事件', []):
                            if value['事件ID'] not in original:
                                hot[value['事件ID']] = value
                            elif original[value['事件ID']] != value:
                                raise ValueError('舊事件與封存證據不一致；保留本機待同步')
                        current.update({'事件封存': reference, '事件格式': 2, '事件': list(hot.values())})
                    merged = merge_trades([row], [current] if current else [])[0]
                    # A full refresh can prove a timed-out POST succeeded. Compare
                    # against the in-transaction local copy, never a stale sent image.
                    # Labels/counts reconstructed from the same events are local views.
                    identical = current == row and merged == row
                    if not identical:
                        remote_events = {e['事件ID']: e for e in row.get('事件', []) if e.get('事件ID')}
                        changed_events = current is not None and any(
                            remote_events.get(e.get('事件ID')) != e for e in merged.get('事件', []))
                        self.store(db, merged, dirty=int(changed_events))
                        summary = merged.get('盤中診斷摘要')
                        if (isinstance(summary, dict) and summary.get('交易日') == merged.get('交易日')
                                and summary.get('診斷範圍') and summary.get('來源時間')):
                            db.execute("""INSERT INTO model_diagnostics VALUES (?,?,?)
                                        ON CONFLICT(day,scope) DO UPDATE SET body=excluded.body
                                        WHERE json_extract(model_diagnostics.body,'$.來源時間') < ?""",
                                       (summary['交易日'], summary['診斷範圍'], json.dumps(summary, ensure_ascii=False),
                                        summary['來源時間']))
                    if identical and indexed and raw[1]:
                        self.health['免重送'] = self.health.get('免重送', 0) + 1
                    if (identical and indexed and raw[1]) or (row['交易ID'] in sent and current == sent[row['交易ID']] and merged == row):
                        db.execute('UPDATE trades SET dirty=0 WHERE id=?', (row['交易ID'],))
            self.revision += 1

    def _fetch_month_change(self, scope, month, catalog, days=None):
        version = str(catalog.get('model_versions', {}).get(month, ''))
        changes = catalog.get('model_last_changes')
        change = changes.get(month) if isinstance(changes, dict) else None
        expanded = days is not None and not days.issubset(self.loaded_days.get(month, ()))
        if not expanded and self.hydrated and catalog.get('model_delta_reads') == 1 and isinstance(change, dict):
            previous = str(self.month_versions.get(month) or '')
            ids = change.get('ids')
            if (previous.isdigit() and version.isdigit() and int(version) > int(previous)
                    and change.get('from') == previous
                    and change.get('to') == version and isinstance(ids, list) and len(ids) <= 20
                    and all(isinstance(key, str) and re.fullmatch('[a-f0-9]{64}', key) for key in ids)
                    and len(set(ids)) == len(ids)):
                if not ids:
                    return {'model_version': version, 'model_trades': []}
                data = self.remote_get(scope, trade_ids=ids)
                rows = data.get('model_trades')
                if (str(data.get('model_version')) == version and isinstance(rows, list)
                        and len(rows) == len(ids) and all(isinstance(row, dict) for row in rows)
                        and all(isinstance(row.get('交易ID'), str) for row in rows)
                        and {row['交易ID'] for row in rows} == set(ids)):
                    return data
        if days:
            data = self.remote_get(scope, days=days)
            records = data.get('model_trades')
            if (data.get('model_selected_days') != sorted(days) or not isinstance(records, list)
                    or any(not isinstance(r, dict) for r in records)
                    or {str(r.get('交易日')).replace('-', '') for r in records} != set(days)):
                raise ValueError('交易日回讀不完整；保留待同步')
            return data
        return self.remote_get(scope)

    def sync_delta(self, catalog, pending):
        versions = catalog.get('model_versions', {})
        blocked = False
        for month in self.sync_months(catalog, pending):
            scope = 'strategy_signals:' + month
            days = self.sync_days(catalog, month) if catalog.get('model_daily') == 1 else None
            if days is not None and month in pending:
                with closing(self.db()) as db:
                    dirty_days = {r[0].replace('-', '') for r in db.execute(
                        "SELECT DISTINCT json_extract(body,'$.交易日') FROM trades WHERE dirty=1 AND month=?", (month,))}
                days = days | (dirty_days & set(catalog['model_days'][month]))
            expanded = days is not None and not days.issubset(self.loaded_days.get(month, ()))
            if not self.hydrated or expanded or versions.get(month) != self.month_versions.get(month):
                remote = self._fetch_month_change(scope, month, catalog, days)
                expected = str(versions.get(month) or '')
                known = str(self.month_versions.get(month) or '')
                received = str(remote.get('model_version') or '')
                if ((expected or known) and (not received.isdigit()
                        or not isinstance(remote.get('model_trades'), list)
                        or any(v and (not v.isdigit() or int(received) < int(v)) for v in (expected, known)))):
                    raise ValueError('月份版本倒退或資料不完整；保留待同步')
                if not isinstance(remote.get('model_trades', []), list):
                    raise ValueError('Google Sheet 交易紀錄格式無效')
                version = str(remote.get('model_version', ''))
                indexed = (month in catalog.get('model_months', []) and version.isdigit()
                           and version == str(versions.get(month, '')))
                self.merge_synced_rows(remote.get('model_trades', []), indexed=indexed)
                self.month_versions[month] = received
                # A partial read must never certify unseen dates at a newer version.
                self.loaded_days[month] = days or frozenset()
            with closing(self.db()) as db, db:
                # Rotate across dirty rows so frequently changing positions cannot starve later trades.
                rows = db.execute('SELECT rowid,body FROM trades WHERE month=? AND dirty=1 ORDER BY (rowid<=?),rowid LIMIT 20',
                                  (month, self.sync_positions.get(month, 0))).fetchall()
            batch, size = [], 0
            for rowid, body in rows:
                record = json.loads(body)
                stop_gap_reentry = (record.get('重入解除證據') or {}).get('前次停損行情缺口')
                if ((record.get('識別版本') == 2 and catalog.get('model_reentry') != 1)
                        or (record.get('重新觸發來源ID') and catalog.get('model_replan') != 1)
                        or (stop_gap_reentry and catalog.get('model_stop_gap_reentry') != 1)):
                    blocked = True
                    continue
                parent_id = record.get('前次執行ID') if stop_gap_reentry else record.get('重新觸發來源ID')
                if parent_id and all(r['交易ID'] != parent_id for _,r in batch):
                    with closing(self.db()) as db:
                        parent = db.execute('SELECT rowid,body FROM trades WHERE id=? AND month=? AND dirty=1',(parent_id,month)).fetchone()
                    if parent:
                        parent_size = len(parent[1].encode('utf8'))
                        if batch and (len(batch)>=20 or size+parent_size>256_000):
                            break
                        batch.append((parent[0],json.loads(parent[1])))
                        size += parent_size
                if len(batch)>=20 or (size and size+len(body.encode('utf8'))>256_000):
                    break
                if any(r['交易ID'] == record['交易ID'] for _,r in batch):
                    continue
                length = len(body.encode('utf-8'))
                if batch and size + length > 256_000:
                    break
                batch.append((rowid, record))
                size += length
            if not batch:
                continue
            sent = {row['交易ID']: row for _, row in batch}
            # Bounded, process-local diagnostics. Never suppress a POST based on a digest.
            for key, record in sent.items():
                digest = hashlib.sha256(json.dumps(record, sort_keys=True, ensure_ascii=False).encode()).digest()
                if self._sent_digests.pop(key, None) == digest:
                    self.health['同內容重送'] = self.health.get('同內容重送', 0) + 1
                self._sent_digests[key] = digest
                if len(self._sent_digests) > 512:
                    self._sent_digests.pop(next(iter(self._sent_digests)))
            payload = {'model_schema': 1, 'model_trades': list(sent.values())}
            if catalog.get('model_daily') == 1:
                payload['daily_write'] = 1
            actual = self.remote_save(scope, payload, delta=True)
            saved = actual.get('model_trades', [])
            if not isinstance(saved, list):
                raise ValueError('Google Sheet 交易紀錄格式無效；保留待同步')
            saved = {r['交易ID']: r for r in merge_trades(saved, saved)}
            if any(key not in saved or merge_trades([saved[key]], [row])[0] != saved[key] for key, row in sent.items()):
                raise ValueError('交易事件回讀不一致；保留待同步並重試')
            self.merge_synced_rows(list(saved.values()), sent)
            # A concurrent device may have written between our read and POST; fetch it next cycle.
            if actual['_previous_version'] == (self.month_versions.get(month) or ''):
                self.month_versions[month] = actual['_committed_version']
            self.sync_positions[month] = batch[-1][0]
        self.hydrated = True
        self.synced_at = datetime.now(TZ).strftime('%Y/%m/%d %H:%M:%S')
        with closing(self.db()) as db, db:
            remaining = db.execute('SELECT COUNT(*) FROM trades WHERE dirty=1').fetchone()[0]
        self.status, self.error = (f'已回讀驗證；尚有 {remaining} 筆待同步' if remaining else '已回讀驗證'), ('Apps Script 尚未支援此交易的執行鏈規則；新紀錄保留本機待同步' if blocked else '')

    def run(self):
        pending = None
        busy_message = '本機資料庫忙碌；保留原批次並自動重試'
        while not self.closed:
            try:
                if pending is None:
                    pending = self.queue.get(timeout=.25)
                started = time.monotonic()
                applied_source = self.process(*pending[:2])
                if applied_source is not False and pending[1]:
                    self.health.update(最後寫入時間=datetime.now(TZ).strftime('%H:%M:%S'),
                                       最後提交時鐘=time.monotonic(), 寫入異常=False)
                if len(pending) == 3:
                    pending[2].set_result(applied_source is not False)
                self.health['記錄耗時'] = time.monotonic()-started
                pending = None
                if self.error == busy_message or (self.error == '記錄佇列已滿；保留資料缺口，不阻塞行情' and self.queue.empty()):
                    self.error = ''
            except queue.Empty:
                pass
            except Exception as exc:
                self.health['寫入異常'] = True
                if database_busy(exc):
                    self.error = busy_message
                    self.stop.wait(.25)
                    continue
                if pending is not None and len(pending) == 3:
                    pending[2].set_result(False)
                pending = None
                self.health['錯誤次數'] += 1
                self.error = '本機記錄失敗：' + type(exc).__name__
            if time.monotonic() - self.last_gap_check >= 5:
                self.last_gap_check = time.monotonic()
                try:
                    self.mark_gaps()
                except Exception as exc:
                    self.error = '資料缺口記錄待重試：' + type(exc).__name__

    def run_sync(self):
        from monitoring import enabled
        # Slow HTTP/retries must never stop the ordered local evidence writer.
        failures = 0
        while not self.stop.is_set():
            delay = max(self.sync_seconds, min(300, self.sync_seconds * 2 ** failures))
            if time.monotonic() - self.last_sync >= delay:
                self.last_sync = time.monotonic()
                try:
                    with closing(self.db()) as db, db:
                        pending = db.execute('SELECT 1 FROM trades WHERE dirty=1 LIMIT 1').fetchone()
                    if pending or time.monotonic() - self.last_activity < 120:
                        self.sync()
                    if self.archive_requests:
                        self.load_event_archive(sorted(self.archive_requests)[0])
                    if time.monotonic() - getattr(self, '_last_wal_checkpoint', 0) >= 600:
                        self._last_wal_checkpoint = time.monotonic()
                        try:
                            with closing(self.db()) as db:
                                db.execute('PRAGMA wal_checkpoint(PASSIVE)')
                        except sqlite3.Error:
                            pass
                    failures = 0
                except Exception as exc:
                    failures = min(6, failures + 1) if enabled('health') else 0
                    self.error = '本機資料庫忙碌；保留待同步並自動重試' if database_busy(exc) else str(exc)
                    self.status = '待同步／本機保留'
                    try:
                        with closing(self.db()) as db:
                            count = db.execute('SELECT COUNT(*) FROM trades WHERE dirty=1').fetchone()[0]
                        self.status += f'；尚有 {count} 筆待同步'
                    except sqlite3.Error:
                        pass
                finally:
                    self.last_sync = time.monotonic()
            self.stop.wait(.25)

    def close(self):
        self.closed = True
        self.stop.set()
        for thread in (self.thread, self.sync_thread):
            if thread:
                thread.join(timeout=1)
