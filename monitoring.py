"""Process-local safeguards. Read switches once on startup, no network or UI dependencies."""

import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo


_DISABLED = frozenset(value.strip() for value in os.getenv('STOCK_APP_DISABLE', '').split(','))


def enabled(feature):
    return feature not in _DISABLED


def job_health(worker, now):
    if worker is None or getattr(worker, 'closed', True):
        return []
    if not worker.lock.acquire(blocking=False):
        return ['背景檢查中']
    try:
        if hasattr(worker, 'recover_timer'):
            worker.recover_timer()
        issues = []
        for key, job in worker.jobs.items():
            label = ('股票' if key.startswith('stock') else '期貨' if key.startswith('futures')
                     else '指數' if key.startswith('index') else '持倉')
            if job.get('running') and now - job.get('started', now) > max(30, job['seconds'] * 3):
                issues.append(label + '工作延遲')
            elif (job.get('result') or {}).get('error'):
                issues.append(label + '重試中')
            elif not job.get('running') and job.get('next') and now - job['next'] > 5:
                worker.wake.set()
                issues.append(label + '排程延遲')
        return list(dict.fromkeys(issues))
    finally:
        worker.lock.release()


def snapshot(state, worker, tracker, market_open, now=None):
    """Bounded, non-blocking reads. Do not instantiate a tracker or touch SQLite here."""
    now = now or datetime.now(ZoneInfo('Asia/Taipei'))
    clock = time.monotonic()
    lines = []
    if state is not None:
        if not state['lock'].acquire(blocking=False):
            lines.append('行情檢查中')
        else:
            try:
                down = any(state.get(k) for k in ('connection_down','auth_error','retired'))
                groups = {}
                for scope, codes in state.get('strategy_stream_scopes', {}).items():
                    label = {'stock':'股票','futures':'期貨','index':'指數','options':'選擇權',
                             'model':'持倉'}.get(scope.split('_')[0], '其他')
                    groups.setdefault(label, set()).update(codes)
                subscriptions = state.get('subscriptions', {})
                entries = []
                for code in set().union(*groups.values()):
                    sub = subscriptions.get(code, {})
                    alias = state.get('aliases', {}).get(code, code)
                    buffer = state.get('model_tick_buffers', {}).get(alias)
                    last = buffer[-1]['來源時間'] if buffer else None
                    quote = state.get('quotes', {}).get(alias, {})
                    if not last and quote.get('source') == 'stream':
                        last = quote.get('updated_at')
                    entries.append((code, sub.get('contract'), sub.get('status'), last))
                raw_diag = state.get('stock_history_diagnostics')
                diag = (dict(raw_diag, issues=dict(raw_diag.get('issues') or {}))
                        if isinstance(raw_diag, dict) else None)
            finally:
                state['lock'].release()
            failed, slow, quiet, opened = [], [], [], 0
            newest = None
            for code, contract, status, last in entries:
                if status in ('error', 'reconnect', 'capacity') or contract is None:
                    failed.append(code)
                    continue
                if not market_open(contract, now):
                    continue
                opened += 1
                if not last or status != 'active':
                    quiet.append(code)
                    continue
                dt = datetime.fromisoformat(last) if isinstance(last, str) else last
                dt = dt.astimezone(now.tzinfo) if dt.tzinfo else dt.replace(tzinfo=now.tzinfo)
                age = (now - dt).total_seconds()
                if age >= -2 and (newest is None or dt > newest):
                    newest = dt
                if not -2 <= age <= 30:
                    slow.append(code)
            if down:
                lines.append('🔴 行情中斷')
            elif failed:
                lines.append('🔴 訂閱異常 ' + '、'.join(sorted(failed)[:3]))
            elif slow:
                lines.append('🟠 逾30秒無新成交 ' + '、'.join(sorted(slow)[:3]))
            elif quiet:
                lines.append('🟡 等待成交 ' + '、'.join(sorted(quiet)[:3]))
            elif opened:
                lines.append('🟢 行情正常')
            else:
                lines.append('⚪ 休市待機' if entries else '⚪ 無監控標的')
            if newest:
                lines.append(f'最近行情 {newest:%H:%M:%S}')
            if groups:
                lines.append('｜'.join(f'{k} {len(v)}' for k, v in sorted(groups.items()) if v))
            if diag:
                submitted = int(diag.get('repairs_submitted') or 0)
                completed = int(diag.get('repairs_completed') or 0)
                failed_rep = int(diag.get('repairs_failed') or 0)
                acc_rec = int(diag.get('acc_recoveries') or 0)
                quiet_ok = int(diag.get('quiet_confirmed') or 0)
                issue_map = diag.get('issues') or {}
                if submitted or acc_rec or quiet_ok or issue_map:
                    part = f'分K診斷 補抓 {completed}/{submitted}'
                    if failed_rep:
                        part += f'(敗{failed_rep})'
                    part += f'｜本機補 {acc_rec}｜靜止確認 {quiet_ok}'
                    max_wait = float(diag.get('repair_wait_max_ms') or 0)
                    if max_wait > 0:
                        part += f'｜最長 {max_wait:.0f}ms'
                    top_issues = sorted(issue_map.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
                    if top_issues:
                        part += '｜' + '、'.join(f'{k} {v}' for k, v in top_issues)
                    lines.append(part)
    issues = job_health(worker, clock)
    if issues:
        lines.append('🟠 ' + '、'.join(issues))
    if tracker is not None:
        health = getattr(tracker, 'health', {})
        last = health.get('最後寫入時間')
        pending = tracker.queue.qsize()
        if tracker.closed or (tracker.thread and not tracker.thread.is_alive()):
            label = '🔴 模型停止'
        elif tracker.overloaded or health.get('寫入異常') or (
                pending and clock - health.get('最後提交時鐘', tracker.last_activity) > 30):
            label = '🟠 模型寫入延遲'
        else:
            label = '模型已寫入' if last else '模型待命'
        lines.append(f"{label} {last or ''}｜排隊 {pending}")
        if health.get('重複持倉隔離'):
            lines.append(f"🟠 已隔離重複持倉 {health['重複持倉隔離']} 筆")
        cloud = str(tracker.status)
        if tracker.synced_at:
            cloud += '（' + str(tracker.synced_at)[-8:] + '）'
        started = health.get('同步開始')
        if started is not None:
            cloud += f"｜同步中 {max(0, time.monotonic()-started):.0f}s"
        elif '同步耗時' in health:
            if cloud.startswith('已回讀驗證') and '待同步' not in cloud:
                cloud += '｜待同步 0'
            cloud += f"｜{health['同步耗時']:.1f}s"
        for field, label in (('同內容重送','重送'), ('免重送','免重送'), ('回讀差異','差異'), ('同步逾時','逾時')):
            if health.get(field):
                cloud += f"｜{label} {health[field]}"
        if health.get('觀察異常'):
            cloud += '｜未進場觀察異常'
        lines.append('雲端 ' + cloud)
    return lines


def repair_subscriptions(state, api, schedule, subscribe, session):
    """Only confirmed transport failures or silent liquid benchmarks for still-owned contracts."""
    import re
    now = time.monotonic()
    if not state['lock'].acquire(blocking=False):
        return
    try:
        if any(state.get(k) for k in ('connection_down', 'auth_error', 'retired')):
            return
        codes = set().union(*state.get('strategy_stream_scopes', {}).values())
        retry = [(code, sub) for code, sub in state.get('subscriptions', {}).items()
                 if code in codes and sub.get('status') in ('reconnect', 'error')
                 and sub.get('contract') is not None and now >= sub.get('retry_after', 0)]
        last_activity = state.get('last_stream_activity', 0)
        silent = [(code, sub) for code, sub in state.get('subscriptions', {}).items()
                  if code in codes and sub.get('status') == 'active'
                  and sub.get('contract') is not None and sub.get('subscribed_at') is not None
                  and re.fullmatch(r'(?:TXF|MXF|TMF)[A-L]\d|IX0001', str(code))
                  and now - max(sub['subscribed_at'], last_activity) >= 60]
    finally:
        state['lock'].release()
    for code, sub in retry[:2]:
        if not session(sub['contract'], datetime.now(ZoneInfo('Asia/Taipei'))):
            continue
        def repair(code=code, sub=sub):
            with state['lock']:
                if (state.get('subscriptions', {}).get(code) is not sub or
                        sub.get('status') not in ('reconnect', 'error') or not any(
                            code in owned for owned in state.get('strategy_stream_scopes', {}).values())):
                    return
            subscribe(api, sub['contract'])
        schedule().poll(('stream-repair', id(api), code), repair, interval=30)
    for code, sub in silent[:2]:
        if not session(sub['contract'], datetime.now(ZoneInfo('Asia/Taipei'))):
            continue
        def repair_silent(code=code, sub=sub):
            with state['lock']:
                check_now = time.monotonic()
                if (state.get('subscriptions', {}).get(code) is not sub or
                        sub.get('status') != 'active' or not any(
                            code in owned for owned in state.get('strategy_stream_scopes', {}).values())
                        or check_now - max(sub['subscribed_at'], state.get('last_stream_activity', 0)) < 60):
                    return
                sub['status'] = 'reconnect'
            subscribe(api, sub['contract'])
        schedule().poll(('stream-silent-repair', id(api), code), repair_silent, interval=60)


def ready(cursors):
    pending = cursors.get('_index_evidence_pending')
    if pending is None:
        return True
    receipt, committed = pending
    if not receipt.done():
        return False
    cursors.pop('_index_evidence_pending')
    if not receipt.cancelled() and receipt.exception() is None and receipt.result():
        cursors.update(committed)
    return True


def submit_batch(tracker, signals, quotes, cursors, committed, *, index=False):
    """Only acknowledge locally committed evidence. Never wait on the writer thread."""
    confirm = getattr(tracker, 'submit_confirmed', None) if index or enabled('evidence') else None
    if confirm is None:
        if tracker.submit(signals, quotes):
            cursors.update(committed)
        return
    receipt = confirm(signals, quotes)
    if receipt is not None:
        cursors['_index_evidence_pending'] = (receipt, committed)
        ready(cursors)


def entry_hint(row, plan, levels, stock):
    """Return display text and an alert state. Never grant execution permission."""
    state = str(row.get('訊號狀態', ''))
    if not str(row.get('資料狀態', '')).startswith('🟢') or any(
            word in plan for word in ('已進場','已出場','取消','失效','保利中','開盤參考','沿用','不追價','已過','追蹤','待確認')):
        return '', ''
    if row.get('_預判僅追蹤', False) or state.startswith(('⛔', '⚪ 資料', '⚪ 待')) or str(row.get('可交易性', '')).startswith(('⛔','🔴')):
        return '', ''
    missing = row.get('_進場缺項') if stock else ''
    missing = missing if isinstance(missing, str) else ''
    if state in ('✅ 已觸發', '🔵 回測確認'):
        if row.get('_附加可記錄', row.get('_indep_eligible', False)) and not missing:
            return '', state
        return missing or '待確認', ''
    if any(levels.get(k) is None for k in ('entry','stop','target')):
        return missing, ''
    entry, stop, target = levels['entry'], levels['stop'], levels['target']
    try:
        price = float(str(row.get('收盤價')).replace(',', ''))
    except (ValueError, TypeError):
        return missing, ''
    side = 1 if stop < entry < target else -1 if target < entry < stop else 0
    distance = side * (entry - price)
    if not 0 < distance <= abs(entry - stop) * .5:
        return missing, ''
    label = f"距進 {distance:,.4f}".rstrip('0').rstrip('.')
    if missing:
        label += '·' + missing
    return label, '🟡 接近觸發'
