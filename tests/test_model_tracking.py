"""Behavior checks for verified fills, cross-device merging, restart, export and UI."""
import ast
import io
import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

import pandas as pd
import numpy as np
from decimal import Decimal, ROUND_HALF_UP
import pytest
from openpyxl import load_workbook
from model_tracking import DEFAULT_COSTS, ModelTracker, advance, new_trade, merge_trades, performance, excel_report, normalize_costs

ROOT = Path(__file__).parents[1]


def signal(**changes):
    return {'交易日':'2026-10-08', '市場':'股票', '商品鍵':'2330', '代碼':'2330', '名稱':'台積電',
            '策略':'當沖', '策略版本':'V1.0', '方向':'多頭', '進場價':100., '停損價':95., '目標價':110.,
            '來源時間':'2026-10-08T09:30:00+08:00', '訊號價':100., '跳動點':.5, '乘數':1,
            '成本設定':dict(DEFAULT_COSTS), '指標快照':{'VWAP':99.,'均線':98.}, '市場環境':'偏多', **changes}


def quote(price, second=0, **kw):
    return {'價格':price, '來源時間':f'2026-10-08T09:30:{second:02d}+08:00', '交易日':'2026-10-08',
            '有效':True, '更新秒數':5, **kw}


def test_verified_fills_costs_loss_first_and_ambiguity():
    waiting = new_trade(signal())
    holding = advance(waiting, quote(100))
    assert holding['狀態'] == '模擬持倉' and holding['模擬進場價'] == 100.5
    won = advance(holding, quote(111, 1))
    assert won['狀態'] == '已平倉' and won['模擬出場價'] == 110.5
    assert won['交易成本'] > 0 and 0 < won['模擬損益'] < won['毛損益']
    stopped = advance(holding, quote(94, 1))
    assert stopped['模擬損益'] < 0
    assert advance(stopped, quote(111, 2)) == stopped  # Later target cannot turn a stop into a win.
    ambiguous = advance(holding, quote(111, 1, 最高=111, 最低=94))
    assert ambiguous['資料缺口'] and ambiguous['狀態'] == '監控中斷'
    assert performance([ambiguous])[0]['有效交易數'] == 0
    expired = advance(waiting, quote(94, 1))
    assert expired['狀態'] == '訊號失效'
    not_entered = advance(waiting, quote(99, 1))
    assert not_entered['狀態'] == '等待進場'


@pytest.mark.parametrize(('volume', 'sequence', 'stream', 'gap'), [
    ((2, 102), 2, 'api:0:1', False),
    ((2, 105), 2, 'api:0:1', True),
    (None, 2, 'api:0:1', True),
    ((2, 102), 4, 'api:0:1', True),
    ((2, 102), 1, 'api:1:1', True),
])
def test_stock_gap_uses_broker_volume_and_keeps_missing_sequences(volume, sequence, stream, gap):
    trade = advance(new_trade(signal()), quote(100, 序號=1, 串流識別='api:0:1', 股票成交量=(1, 100)))
    result = advance(trade, quote(111, 40, 序號=sequence, 串流識別=stream, 股票成交量=volume))
    assert result['狀態'] == '已平倉' and result['資料缺口'] is gap
    if sequence == 2 and gap:
        evidence = next(e['缺漏證據'] for e in result['事件'] if e['狀態'] == '監控中斷')
        assert evidence['間隔秒數'] == 40 and evidence['前次序號'] == 1 and evidence['目前序號'] == 2
        if volume:
            assert evidence['累計量差額'] == 3


def test_short_futures_gaps_invalid_data_and_same_timestamp_ticks():
    base = signal(市場='期貨', 商品鍵='TX:202610', 方向='偏空', 進場價=100, 停損價=105, 目標價=90,
                  跳動點=1, 乘數=200, 期交稅率=.00002)
    holding = advance(new_trade(base), quote(100, 序號=1))
    closed = advance(holding, quote(89, 序號=2))
    assert closed['狀態'] == '已平倉' and closed['模擬損益'] > 0
    missing = advance(holding, quote(99, 1, 有效=False))
    assert missing['資料缺口'] and missing['狀態'] == '資料不足'
    resumed = advance(missing, quote(89, 2))
    assert resumed['狀態'] == '已平倉' and performance([resumed])[0]['有效交易數'] == 0
    gap = advance(holding, quote(89, 40))
    assert gap['資料缺口'] and performance([gap])[0]['有效交易數'] == 0
    overflow = advance(holding, quote(89, 1, 序號=4))
    assert overflow['資料缺口']


def test_idempotent_devices_restart_and_original_plan(tmp_path):
    path = tmp_path / 'model.sqlite'
    tracker = ModelTracker(path, start=False)
    s = signal()
    tracker.process([s, signal(進場價=100)], {'股票|2330':quote(100)})
    assert len(tracker.records()) == 1
    tracker.process([signal(進場價=101, 目標價=112)], {'股票|2330':quote(101, 1)})
    assert len(tracker.records()) == 1
    restart = ModelTracker(path, start=False)
    restart.process([s], {'股票|2330':quote(111, 2)})
    records = restart.records()
    assert len(records) == 1 and records[0]['狀態'] == '已平倉'
    assert records[0]['進場價'] == 100 and records[0]['成本設定'] == DEFAULT_COSTS
    assert records[0]['資料缺口'] and performance(records)[0]['有效交易數']==0
    restart.process([s], {'股票|2330':quote(111, 3)})
    assert len(restart.records()) == 1


def test_merge_keeps_distinct_events_terminal_and_gap():
    initial = new_trade(signal())
    holding = advance(initial, quote(100))
    closed = advance(holding, quote(111, 1))
    other = new_trade(signal(商品鍵='2408'))
    merged = merge_trades([closed, other], [holding, initial])
    assert len(merged) == 2 and merged[0]['狀態'] == '已平倉'
    assert len(merged[0]['事件']) == 3
    invalid = {**holding, '資料缺口':True}
    assert not merge_trades([closed], [invalid])[0]['資料缺口']  # The connected device proves the whole completed path.
    conflict = {**closed, '模擬進場價':101.5}
    assert merge_trades([closed], [conflict])[0]['資料缺口']


def test_failed_sync_retry_remote_device_restores_and_no_overwrite(tmp_path):
    remote = {'strategy_signals':{'model_schema':1,'model_months':[], 'model_versions':{},
                                  'strategy_signal_log':[{'dedupe_key':'legacy'}]}}
    lock = threading.RLock()
    fail = [False]
    def read(scope):
        with lock:
            return json.loads(json.dumps(remote.get(scope, {})))
    def write(scope, data):
        with lock:
            if fail[0]:
                raise ConnectionError('offline')
            prior = remote.get(scope, {})
            remote[scope] = {**data, 'model_trades':merge_trades(prior.get('model_trades', []), data.get('model_trades', []))}
            month = scope.split(':')[1]
            remote['strategy_signals']['model_months'] = sorted(set(remote['strategy_signals']['model_months'] + [month]))
            remote['strategy_signals']['model_versions'][month] = str(len(remote[scope]['model_trades']))
            return read(scope)
    desktop = ModelTracker(tmp_path/'desktop.sqlite', 'fake', start=False)
    phone = ModelTracker(tmp_path/'phone.sqlite', 'fake', start=False)
    for t in (desktop, phone):
        t.remote_get, t.remote_save = read, write
    desktop.process([signal()], {'股票|2330':quote(100)})
    phone.process([signal(),signal(商品鍵='2408')], {'股票|2330':quote(100)})
    fail[0] = True
    with pytest.raises(ConnectionError):
        desktop.sync()
    with desktop.db() as db:
        assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 1
    fail[0] = False
    # Stale device writes interleave; server merge must retain both instruments.
    desktop.sync(); phone.sync(); desktop.sync()
    assert len(desktop.records()) == len(phone.records()) == 2
    assert remote['strategy_signals']['strategy_signal_log'] == [{'dedupe_key':'legacy'}]
    later = ModelTracker(tmp_path/'later.sqlite', 'fake', start=False)
    later.remote_get, later.remote_save = read, write
    later.sync()
    assert len(later.records()) == 2 and later.synced_at


def test_excel_real_numeric_values_filters_and_performance():
    a = advance(advance(new_trade(signal()), quote(100)), quote(111, 1))
    b = advance(advance(new_trade(signal(商品鍵='2408')), quote(100)), quote(94, 2))
    invalid = {**a, '交易ID':'invalid', '資料缺口':True}
    metrics, groups, _ = performance([a,b,invalid])
    assert metrics['有效交易數'] == 2 and metrics['勝率(%)'] == 50
    assert metrics['最大回撤'] == -b['模擬損益']
    assert metrics['累積模擬損益'] == a['模擬損益'] + b['模擬損益']
    assert not groups.empty
    a['名稱'] = '=1+1'
    workbook = load_workbook(io.BytesIO(excel_report([a,b])))
    assert workbook.sheetnames == ['總覽','參考績效','缺口參考交易','策略與指標','歷史明細','事件']
    sheet = workbook['歷史明細']
    headers = {c.value:c.column for c in sheet[1]}
    assert sheet.cell(2, headers['模擬損益']).data_type == 'n'
    assert sheet.cell(2, headers['名稱']).data_type == 's'
    assert sheet.freeze_panes == 'A2'


@pytest.mark.parametrize('damage', [None, 'missing', 'changed'])
def test_sync_accepts_apps_script_event_order_but_retries_missing_or_changed_events(tmp_path, damage):
    if not shutil.which('node'):
        pytest.skip('Node unavailable')
    tracker = ModelTracker(tmp_path/'readback.sqlite', 'fake', start=False)
    tracker.process([signal()], {'股票|2330': quote(100, 來源時間='2026-10-08T09:30:00.001+08:00')})
    original = tracker.records()
    remote = {'strategy_signals': {'model_schema': 1, 'model_months': [], 'model_versions': {}}}
    tracker.remote_get = lambda scope: json.loads(json.dumps(remote.get(scope, {})))
    program = '''
const fs=require('fs'),vm=require('vm');
vm.runInThisContext(fs.readFileSync('google_apps_script.gs','utf8'));
process.stdout.write(JSON.stringify(mergeSignalPayload_({},JSON.parse(fs.readFileSync(0,'utf8')))));
'''
    def write(scope, data):
        result = subprocess.run(['node', '-e', program], input=json.dumps(data),
                                cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
        assert result.returncode == 0, result.stderr
        remote[scope] = json.loads(result.stdout)
        remote['strategy_signals']['model_months'] = ['202610']
        actual = tracker.remote_get(scope)
        if damage == 'missing':
            actual['model_trades'][0]['事件'].pop()
        elif damage == 'changed':
            actual['model_trades'][0]['事件'][0]['原因'] = 'altered'
        return actual
    tracker.remote_save = write
    if damage:
        with pytest.raises(ValueError, match='交易事件回讀不一致'):
            tracker.sync()
        assert tracker.records() == original
        with tracker.db() as db:
            assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 1
        damage = None
    tracker.sync()
    assert tracker.records() == merge_trades(original, original)
    with tracker.db() as db:
        assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 0


def test_sync_preserves_events_and_new_trades_created_during_network_write(tmp_path):
    tracker = ModelTracker(tmp_path/'concurrent-write.sqlite', 'fake', start=False)
    tracker.process([signal()], {'股票|2330': quote(100)})
    remote = {'strategy_signals': {'model_schema': 1, 'model_months': [], 'model_versions': {}}}
    tracker.remote_get = lambda scope: json.loads(json.dumps(remote.get(scope, {})))
    def write(scope, data):
        remote[scope] = json.loads(json.dumps(data))
        remote['strategy_signals']['model_months'] = ['202610']
        tracker.process([], {'股票|2330': quote(111, 1)})
        tracker.process([signal(商品鍵='2408')], {})
        return tracker.remote_get(scope)
    tracker.remote_save = write
    tracker.sync()
    records = {r['商品鍵']: r for r in tracker.records()}
    assert records['2330']['狀態'] == '已平倉' and '2408' in records
    with tracker.db() as db:
        assert db.execute('SELECT COUNT(*) FROM trades WHERE dirty=1').fetchone()[0] == 2
    tracker.remote_save = lambda scope, data: remote.update({scope: data}) or data
    tracker.sync()
    with tracker.db() as db:
        assert db.execute('SELECT COUNT(*) FROM trades WHERE dirty=1').fetchone()[0] == 0


@pytest.mark.parametrize('fail_first', [False, True])
def test_slow_cloud_does_not_block_ordered_local_evidence_or_retry(tmp_path, fail_first):
    entered, release = threading.Event(), threading.Event()
    remote = {'strategy_signals': {'model_schema': 1, 'model_months': [], 'model_versions': {}}}
    calls = []
    tracker = ModelTracker(tmp_path/'slow-cloud.sqlite', 'fake', sync_seconds=.05, start=False)

    def read(scope):
        calls.append(scope)
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
            if fail_first:
                raise ConnectionError('offline')
        return json.loads(json.dumps(remote.get(scope, {})))

    def write(scope, data):
        remote[scope] = json.loads(json.dumps(data))
        remote['strategy_signals']['model_months'] = ['202610']
        return read(scope)

    def wait_for(predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.01)
        assert predicate()

    tracker.remote_get, tracker.remote_save = read, write
    tracker.thread = threading.Thread(target=tracker.run, daemon=True)
    tracker.sync_thread = threading.Thread(target=tracker.run_sync, daemon=True)
    tracker.thread.start()
    tracker.sync_thread.start()
    try:
        assert entered.wait(2)
        # More than the queue capacity while the first cloud request is still blocked.
        for batch in range(6):
            for sequence in range(batch*100+1, batch*100+101):
                assert tracker.submit([signal()], {'股票|2330': quote(100, 序號=sequence)})
            wait_for(lambda: tracker.records() and tracker.records()[0].get('最後序號') == (batch+1)*100)
        assert tracker.submit([], {'股票|2330': quote(111, 1, 序號=601)})
        wait_for(lambda: tracker.records()[0]['狀態'] == '已平倉')
        rows = tracker.records()
        assert len(rows) == 1 and not rows[0]['資料缺口'] and not tracker.overloaded
        assert performance(rows)[0]['有效交易數'] == 1
        assert not tracker.synced_at
        with tracker.db() as db:
            assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 1
        release.set()
        wait_for(lambda: bool(tracker.synced_at))
        assert len(calls) >= (5 if fail_first else 4)
        assert remote['strategy_signals:202610']['model_trades'] == tracker.records()
        with tracker.db() as db:
            assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 0
    finally:
        release.set()
        tracker.close()
    assert not tracker.thread.is_alive() and not tracker.sync_thread.is_alive()


def test_real_queue_overflow_recovers_warning_but_keeps_gap(tmp_path):
    import queue
    tracker = ModelTracker(tmp_path/'overflow.sqlite', start=False)
    tracker.process([signal()], {'股票|2330': quote(100)})
    tracker.queue = queue.Queue(maxsize=2)
    assert tracker.submit([], {'股票|2330': quote(100, 1)})
    assert tracker.submit([], {'股票|2330': quote(100, 2)})
    assert not tracker.submit([], {'股票|2330': quote(111, 3)})
    assert '佇列已滿' in tracker.error
    tracker.thread = threading.Thread(target=tracker.run, daemon=True)
    tracker.thread.start()
    try:
        deadline = time.monotonic() + 3
        while tracker.error and time.monotonic() < deadline:
            time.sleep(.01)
        assert not tracker.error and not tracker.overloaded
        assert tracker.records()[0]['資料缺口']
        assert performance(tracker.records())[0]['有效交易數'] == 0
    finally:
        tracker.close()


def test_apps_script_merge_runs_under_real_javascript():
    if not shutil.which('node'):
        pytest.skip('Node unavailable')
    program = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('google_apps_script.gs','utf8');
vm.runInThisContext(source);
const a={'交易ID':'A','建立時間':'09:00','來源時間':'09:00','狀態':'等待進場','成本設定':{fee:50,slip:1},'事件':[{'事件ID':'1','時間':'09:00'}]};
const b={'交易ID':'B','建立時間':'09:00','來源時間':'09:00','狀態':'等待進場'};
const closed={...a,'來源時間':'10:00','狀態':'已平倉','事件':[{'事件ID':'2','時間':'10:00'}]};
let data=mergeSignalPayload_({strategy_signal_log:[{dedupe_key:'manual','最後更新':'10:00'}],model_trades:[a]}, {model_trades:[b,closed]});
data=mergeSignalPayload_(data, {model_trades:[a]});
assert.equal(data.model_trades.length,2);
assert.equal(data.model_trades[0]['狀態'],'已平倉');
assert.equal(data.model_trades[0]['事件'].length,2);
const holding={...a,'狀態':'模擬持倉','最後序號':1,'事件':[...a['事件'],{'事件ID':'3','時間':'09:00'}]};
const nextTick={...holding,'最後序號':2};
assert.equal(mergeModelTrades_([a],[holding])[0]['狀態'],'模擬持倉');
assert.equal(mergeModelTrades_([holding],[a])[0]['狀態'],'模擬持倉');
assert.equal(mergeModelTrades_([nextTick],[holding])[0]['最後序號'],2);
assert.equal(mergeModelTrades_([holding],[nextTick])[0]['最後序號'],2);
assert(!mergeModelTrades_([closed],[{...closed,'成本設定':{slip:1,fee:50}}])[0]['資料缺口']);
assert.equal(data.strategy_signal_log[0].dedupe_key,'manual');
assert.equal(normalizeScope_('strategy_signals:202610'),'strategy_signals:202610');
assert.equal(normalizeScope_('strategy_signals:anything'),'');
assert(source.includes('lock.waitLock(30000)'));
console.log('Apps Script merge verified');
'''
    result = subprocess.run(['node','-e',program], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_new_home_tab_lazy_ui_and_excel(tmp_path):
    from streamlit.testing.v1 import AppTest
    source = (ROOT/'app.py').read_text(encoding='utf-8')
    functions = {'render_model_tracking_room','cached_model_performance','model_performance_state', '_model_column_config',
                 '_model_market_version_key','_model_version_first_date','model_version_display_labels',
                 '_model_time_text','_model_display_value','_model_display_frame',
                  '_model_number_text','_model_history_overview','_model_metric_card_html','_model_notice_amount_text','set_model_period_today','adjust_to_next_market_day'}
    defs = '\n'.join(ast.unparse(n) for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name in functions)
    tracker = ModelTracker(tmp_path/'ui.sqlite',start=False)
    script = '''
import streamlit as st
import pandas as pd, numpy as np, json, pytz, threading, time, html
from decimal import Decimal, ROUND_HALF_UP
from datetime import date,datetime,timedelta
from model_tracking import ModelTracker,DEFAULT_COSTS,VERSION as MODEL_VERSION,performance,plan_performance,short_wave_operability,excel_report,event_message,normalize_costs
class ModelFixtureDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        fixed = pytz.timezone('Asia/Taipei').localize(cls(2026,10,12,16))
        return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)
datetime = ModelFixtureDatetime
is_market_closed_func=lambda day: day.weekday() >= 5 or day.day == 13
'''+f"tracker=ModelTracker({str(tmp_path/'ui.sqlite')!r},start=False)\n"+'''
get_model_tracker=lambda *a: tracker
get_app_secret=lambda *a: None
check_model_stock_closes=lambda tracker: None
_model_test_config={}
load_config=lambda: _model_test_config
CONFIG_FILE='test-config.json'
_write_json_atomic=lambda *a: None
CATHAY_FEE_SCHEDULE_VERSION='20261012'
CATHAY_FEE_DEFAULTS={'futures_tx_fee':38,'futures_mtx_fee':18,'futures_tmf_fee':10,
 'futures_stock_fee':18,'futures_small_stock_fee':10,'futures_etf_fee':18,
 'option_monthly_fee':12,'option_wednesday_fee':18,'option_friday_fee':12}
_RUNTIME_FILE_LOCK=threading.RLock()
load_model_tracking_costs=lambda: {**normalize_costs({}),**CATHAY_FEE_DEFAULTS}
get_futures_trading_date=lambda value: value + timedelta(days=1)
render_strategy_validation_room=lambda: st.info('legacy')
'''+defs+'''
model_version_display_labels=lambda records:{('stock','V1.0'):'V1.0-stock-20261001'}
outer,other=st.tabs(['交易損益室','其他'],key='main',on_change='rerun')
with outer:
    first,second=st.tabs(['模型勝率追蹤','當沖損益室'],default='模型勝率追蹤',key='profit',on_change='rerun')
    with first:
        if outer.open and first.open:
            render_model_tracking_room()
'''
    tracker.process([
        signal(交易日='2026-10-12', 來源時間='2026-10-12T10:00:00+08:00'),
        signal(交易日='2026-10-12', 來源時間='2026-10-12T10:00:00+08:00', 市場='期貨', 商品鍵='TMF|短波5分K', 代碼='TMF', 名稱='微台', 計畫來源='指數操作計畫', 計畫類型='短波5分K'),
        signal(交易日='2026-10-12', 來源時間='2026-10-12T10:00:00+08:00', 市場='期貨', 商品鍵='TXOC@TMF', 代碼='TXOC', 名稱='單買BC', 計畫來源='選擇權操作計畫', 計畫類型='單買BC', 選擇權腿=[{'代碼':'TXOC','買賣':1}], 乘數=50, 到期時間='2026-10-28T13:30:00+08:00'),
    ], {})
    tracker.process([], {'股票|9999':{'交易日':'2026-10-12','來源時間':'2026-10-12T10:00:00+08:00',
        '策略':'當沖','策略版本':'V1.2-exec1-candidate','計畫來源':'股期戰略室','計畫類型':'股票當沖',
        '候選診斷':{'名稱':'候選測試','商品鍵':'9999','方向':'多頭','候選':True,'計畫可執行性':'待調整',
                     '原始RR':1.5,'淨RR':.8,'未建立原因':'扣成本風報比不足'}}})
    gap_signal=signal(交易日='2026-10-12',來源時間='2026-10-12T10:00:00+08:00')
    gap=advance(new_trade(gap_signal),quote(100,交易日='2026-10-12',來源時間='2026-10-12T10:00:00+08:00'))
    gap=advance(gap,quote(111,交易日='2026-10-12',來源時間='2026-10-12T10:01:00+08:00'))
    with tracker.write_db() as db:
        tracker.store(db,gap)
    app = AppTest.from_string(script, default_timeout=30).run()
    assert not app.exception and app.session_state['profit'] == '模型勝率追蹤'
    comparison=next(d.value for d in app.dataframe if '績效範圍' in d.value)
    assert comparison['績效範圍'].tolist()==['完整驗證','缺口參考','合併參考']
    assert comparison.loc[comparison['績效範圍']=='缺口參考','交易數'].iloc[0]==1
    assert any(e.label=='缺口參考交易明細' for e in app.expander)
    assert not any(e.label=='股票當沖｜攤平與加碼模擬 A1' for e in app.expander)
    assert any(e.label=='股期與指數｜攤平與加碼模擬 A2' for e in app.expander)
    assert app.number_input(key='model_gap_page').value==1
    assert str(app.date_input(key='model_period').value[-1]) == '2026-10-12'
    assert any(e.label == '候選與未進場診斷' for e in app.expander)
    assert len(app.get('download_button')) == 1
    assert any('追蹤執行紀錄數' in element.value for element in app.markdown)
    assert any('含資料缺口的執行紀錄數' in element.value for element in app.markdown)
    assert any(button.label == '今天' for button in app.button)
    app.button(key='model_period_next').click().run()
    assert not app.exception
    assert [str(d) for d in app.date_input(key='model_period').value] == ['2026-10-14'] * 2
    app.button(key='model_period_today').click().run()
    assert not app.exception
    assert [str(d) for d in app.date_input(key='model_period').value] == ['2026-10-12'] * 2
    assert app.selectbox(key='model_plan_source').options == ['全部','股期戰略室','指數操作計畫','選擇權操作計畫']
    assert '2330｜台積電' in app.selectbox(key='model_code').options
    assert '9999｜候選測試' in app.selectbox(key='model_code').options
    app.toggle(key='model_candidate_events').set_value(True).run()
    assert not app.exception
    assert any('未建立原因' in d.value.columns and '扣成本風報比不足' in str(d.value['未建立原因'].tolist()) for d in app.dataframe)

    app.selectbox(key='model_plan_source').select('選擇權操作計畫').run()
    assert not app.exception
    assert app.selectbox(key='model_code').options == ['全部商品', 'TXOC｜單買BC']
    assert app.selectbox(key='model_market').options == ['全部', '選擇權']
    app.selectbox(key='model_market').select('選擇權').run()
    assert not app.exception
    assert not any('舊版手動紀錄' in e.label for e in app.expander)
    assert not any(e.key == 'show_legacy_model_records' for e in app.checkbox)
    app.selectbox(key='model_code').select('TXOC｜單買BC').run()
    assert not app.exception
    app.selectbox(key='model_plan_source').select('指數操作計畫').run()
    assert not app.exception and app.selectbox(key='model_code').value == ''
    assert app.selectbox(key='model_code').options == ['全部商品', 'TMF｜微台']
    assert app.selectbox(key='model_market').value == '全部'
    tracker.close()


def test_model_display_frame_keeps_blank_cells_arrow_compatible():
    import pyarrow as pa

    tree = ast.parse((ROOT/'app.py').read_text(encoding='utf-8'))
    names = {'_model_display_value', '_model_display_frame', '_model_time_text', '_model_number_text', '_model_history_overview'}
    definitions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {'pd': pd, 'np': np, 'Decimal': Decimal, 'ROUND_HALF_UP': ROUND_HALF_UP, 'json': json}
    exec(compile(ast.Module(body=definitions, type_ignores=[]), str(ROOT/'app.py'), 'exec'), namespace)
    frame = namespace['_model_display_frame'](pd.DataFrame([
        {'勝率(%)': None, '平均獲利': float('nan'), '平均虧損': '', '方向': '偏多'},
        {'勝率(%)': 0.0, '平均獲利': 120.5, '平均虧損': -20.0, '方向': '偏空'},
    ]))

    rows = pa.Table.from_pandas(frame.data, preserve_index=False).to_pylist()
    assert '>None<' not in frame.to_html()
    assert rows == [
        {'勝率(%)': '—（無有效樣本）', '平均獲利': '', '平均虧損': '', '方向': '偏多'},
        {'勝率(%)': '0', '平均獲利': '120.5', '平均虧損': '-20', '方向': '偏空'},
    ]
    assert '0.000000' not in frame.to_html()

    empty_metrics = namespace['_model_display_frame'](pd.DataFrame([
        {'勝率(%)': None, '平均獲利': None, '獲利因子': None},
    ]))
    empty_table = pa.Table.from_pandas(empty_metrics.data, preserve_index=False)
    assert all(empty_table.schema.field(column).type == pa.string() for column in empty_metrics.data), [
        (column, str(empty_table.schema.field(column).type), empty_metrics.data[column].dtype,
         empty_metrics.data[column].tolist()) for column in empty_metrics.data
    ]
    assert empty_table.to_pylist() == [{'勝率(%)': '—（無有效樣本）', '平均獲利': '', '獲利因子': ''}]
    assert '>None<' not in empty_metrics.to_html()
    assert namespace['_model_number_text'](100.0000) == '100'
    assert namespace['_model_number_text'](0.001200) == '0'
    assert namespace['_model_number_text'](123456789) == '123456789'
    assert namespace['_model_number_text']('2330') == '2330'
    assert namespace['_model_number_text'](0.0) == '0'
    assert namespace['_model_number_text'](True) is True
    compact, details = namespace['_model_history_overview'](pd.DataFrame([{
        '交易ID': 'unique-id', '交易日': '2026-10-14', '代碼': '2330',
        '名稱': '台積電', '計畫來源': '股期戰略室', '方向': '偏多',
        '狀態': '已平倉', '模擬進場價': 100.5, '模擬出場價': 102.0, '模擬損益': 1000.0,
    }]))
    assert compact.columns.tolist() == [
        '交易日', '商品', '計畫來源', '方向', '狀態', '模擬進場價', '模擬出場價', '模擬損益']
    assert compact.iloc[0]['商品'] == '2330 台積電'
    assert '交易ID' not in compact and '交易ID' in details


def test_model_signal_counts_do_not_treat_missing_evidence_as_completed_trades():
    rows = [
        {'交易ID': 'waiting', '狀態': '等待進場'},
        {'交易ID': 'gap', '狀態': '已平倉', '資料缺口': True, '模擬損益': 100.0},
        {'交易ID': 'missing', '狀態': '資料不足'},
        {'交易ID': 'closed', '狀態': '已平倉', '資料缺口': False, '模擬損益': 12.0},
    ]
    stats, _, _ = performance(rows)
    assert stats['追蹤執行紀錄數'] == 4
    assert stats['含資料缺口的執行紀錄數'] == 1
    assert stats['待確認執行紀錄數'] == 2
    assert stats['有效交易數'] == 1
    assert stats['勝率(%)'] == 100


def test_invalid_settings_and_plans_fail_safely():
    assert normalize_costs({'stock_shares':-2,'stock_discount':float('nan')}) == DEFAULT_COSTS
    with pytest.raises(ValueError):
        new_trade(signal(停損價=110))


def test_shared_writer_two_live_streams_and_failover(tmp_path):
    tracker=ModelTracker(tmp_path/'shared.sqlite',start=False)
    tick1=quote(100,0,串流識別='desktop:0',序號=1)
    tracker.process([signal()], {'股票|2330':{**tick1,'成交證據':[tick1]}})
    phone1=quote(100,0,串流識別='phone:0',序號=1)
    phone2=quote(101,1,串流識別='phone:0',序號=2)
    tracker.process([signal()],{'股票|2330':{**phone2,'成交證據':[phone1,phone2]}})
    assert len(tracker.records()) == 1 and not tracker.records()[0]['資料缺口']
    down=quote(100,2,有效=False,串流識別='desktop:0')
    tracker.process([],{'股票|2330':down})
    phone3=quote(111,3,串流識別='phone:0',序號=3)
    tracker.process([],{'股票|2330':{**phone3,'成交證據':[phone1,phone2,phone3]}})
    row=tracker.records()[0]
    assert row['狀態']=='已平倉' and not row['資料缺口']
    assert performance([row])[0]['有效交易數']==1


def test_full_app_profit_home_is_lazy_and_preserves_other_tabs(tmp_path):
    from streamlit.testing.v1 import AppTest
    import requests
    source=(ROOT/'app.py').read_text(encoding='utf-8')
    anchor='tab1, tab_fibo, tab2, tab_db, tab_company, tab3 = st.tabs(['
    setup = f"CONFIG_FILE={str(tmp_path/'config.json')!r}\n_ui_tracker=ModelTracker({str(tmp_path/'model.sqlite')!r},start=False)\nget_model_tracker=lambda *a: _ui_tracker\n" + """
get_app_secret=lambda key,default=None: default
render_postclose_maintenance=lambda: None
st.session_state.setdefault('main_workspace_active_tab','💰 交易損益室 💰')
"""
    source=source.replace(anchor,setup+anchor)
    with patch('requests.get',side_effect=requests.ConnectionError('offline check')), \
         patch('requests.post',side_effect=requests.ConnectionError('offline check')), \
         patch('yfinance.download',return_value=pd.DataFrame()), \
         patch('yfinance.Ticker',return_value=SimpleNamespace(history=lambda *a,**kw:pd.DataFrame(),fast_info={},info={})):
        app=AppTest.from_string(source,default_timeout=120).run()
        assert not app.exception
        assert app.session_state['profit_room_active_tab']=='📊 模型勝率追蹤'
        assert len(app.get('download_button')) >= 1
        app.session_state['main_workspace_active_tab']='⚡ 股期戰略室 ⚡'
        app.run()
        assert not app.exception
        assert not any('資料狀態：' in c.value and '同步時間：' in c.value for c in app.caption)


def test_apps_script_full_read_write_lock_and_partial_commit_recovery():
    if not shutil.which('node'):
        pytest.skip('Node unavailable')
    program=r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const rows=[['scope','part','data','updated_at']];
let held=false,fail=false,busy=false;const reads=[],deletions=[],waits=[];
const sheet={getLastRow:()=>rows.length,getMaxRows:()=>1000,
  getRange:(start,col,count,width)=>({
    getDisplayValues:()=>{reads.push({start,col,count,width});return Array.from({length:count},(_,i)=>Array.from({length:width},(_,j)=>String((rows[start+i-1]||[])[col+j-1]||'')));},
    setNumberFormat(){return this;},
    setValues(values){assert(held); for(let i=0;i<values.length;i++) {rows[start+i-1]=values[i]; if(fail && values.length>1) {fail=false; throw Error('partial write');}} return this;}
  }),deleteRows:(r,n)=>{assert(held);deletions.push(n);rows.splice(r-1,n);},clearContents:()=>rows.splice(0)};
global.SpreadsheetApp={getActiveSpreadsheet:()=>({getSheetByName:()=>sheet}),flush:()=>{}};
global.LockService={getScriptLock:()=>({waitLock:(ms)=>{waits.push(ms);if(busy)throw Error('locked');assert(!held);held=true;},releaseLock:()=>{assert(held);held=false;}})};
global.ContentService={MimeType:{JSON:'json'},createTextOutput:(body)=>({setMimeType:()=>JSON.parse(body)})};
vm.runInThisContext(fs.readFileSync('google_apps_script.gs','utf8'));
function post(scope,data){return doPost({postData:{contents:JSON.stringify({scope,data,updated_at:new Date().toISOString()})}});}
const a={'交易ID':'a'.repeat(64),'交易日':'2026-10-08','市場':'股票','商品鍵':'2330','策略':'當沖','策略版本':'V1.0','方向':'多頭','進場價':100,'停損價':95,'目標價':110,'建立時間':'2026-10-08T09:00:00+08:00','來源時間':'2026-10-08T09:00:00+08:00','狀態':'等待進場','事件':[]};
assert(post('strategy_signals',{strategy_signal_log:[{dedupe_key:'manual'}]}).success);
assert.equal(waits.at(-1),3000);
reads.length=0;
const firstCommit=post('strategy_signals:202610',{model_trades:[a]});
assert.equal(waits.at(-1),10000);
assert.equal(reads.filter(r=>r.start===2 && r.col===1 && r.width===2).length,1);
assert(firstCommit.success && /^\d+$/.test(firstCommit.model_version));
assert.equal(firstCommit.model_previous_version,'');
const stale={model_trades:[{...a,'交易ID':'b'.repeat(64)}]};
assert(post('strategy_signals:202610',stale).success);
let read=doGet({parameter:{scope:'strategy_signals:202610'}});
assert.equal(read.data.model_trades.length,2);
reads.length=0;
let catalog=doGet({parameter:{scope:'strategy_signals'}}).data;
assert(reads.filter(r=>r.start>1 && r.col<=3 && r.col+r.width>3).every(r=>r.count===1)); // Catalog read must not load other scopes' JSON.
assert(catalog.model_months.includes('202610') && catalog.strategy_signal_log[0].dedupe_key==='manual');
assert.equal(catalog.model_sync,2);
assert.equal(JSON.parse(rows.find(r=>r[0]==='strategy_signals')[2]).model_sync,undefined);
let selected=doGet({parameter:{scope:'strategy_signals:202610',trade_ids:a['交易ID']}}).data;
assert.equal(selected.model_trades.length,1);
assert.equal(selected.model_trades[0]['交易ID'],a['交易ID']);
assert(/^\d+$/.test(selected.model_version));
assert(!doGet({parameter:{scope:'strategy_signals:202610',trade_ids:'invalid'}}).success);
assert(!doGet({parameter:{scope:'strategy_signals:202610',trade_ids:Array(21).fill(a['交易ID']).join(',')}}).success);
fail=true;
assert(!post('strategy_signals:202610',{model_trades:[{...a,'交易ID':'c'.repeat(64),'指標快照':{text:'x'.repeat(60000)}}]}).success);
read=doGet({parameter:{scope:'strategy_signals:202610'}});
assert.equal(read.data.model_trades.length,2); // Last complete generation survives partial write.
assert(post('strategy_signals:202610',{model_trades:[{...a,'交易ID':'c'.repeat(64),'指標快照':{text:'x'.repeat(60000)}}]}).success);
assert.equal(doGet({parameter:{scope:'strategy_signals:202610'}}).data.model_trades.length,3);
assert(!post('strategy_signals:202609',{model_trades:[a]}).success);
assert(!post('strategy_signals:202610',{model_trades:[{...a,'交易ID':'__proto__'}]}).success);
const big={...a,'交易ID':'d'.repeat(64),'指標快照':{text:'x'.repeat(44000*93)}};
assert(post('strategy_signals:202610',{model_trades:[big]}).success);
deletions.length=0;
assert(post('strategy_signals:202610',{model_trades:[a]}).success);
assert(deletions.some(n=>n>=93) && deletions.length<=3); // Whole generation, not 93 remote delete calls.
assert.equal(doGet({parameter:{scope:'strategy_signals:202610'}}).data.model_trades.length,4);
assert(!held);
assert(post('company_events',{title:'old'}).success);
fail=true;
assert(!post('company_events',{title:'x'.repeat(60000)}).success);
assert.equal(doGet({parameter:{scope:'company_events'}}).data.title,'old');
assert(post('company_events',{title:'new'}).success);
assert.equal(doGet({parameter:{scope:'company_events'}}).data.title,'new');
busy=true;
assert.equal(doGet({parameter:{scope:'company_events'}}).error_code,'busy');
assert.equal(waits.at(-1),3000);
assert.equal(doGet({parameter:{scope:'strategy_signals',model_sync:'1'}}).error_code,'busy');
assert.equal(waits.at(-1),10000);
assert.equal(post('company_events',{title:'lost'}).error_code,'busy');
busy=false;
assert.equal(doGet({parameter:{scope:'company_events'}}).data.title,'new');
assert(!held);
"""
    result=subprocess.run(['node','-e',program],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def real_stock_adapter():
    import importlib.util
    from collections import deque
    spec=importlib.util.spec_from_file_location('core_checks',ROOT/'tests/test_core_calculations.py')
    core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)
    names=('model_tracking_samples','_safe_number','_as_float','get_taiwan_tick_size','round_to_tick',
           'get_tick_size','move_tick','fmt_price','_format_compact_number','determine_stock_direction',
           'calculate_risk_filter_result','calculate_daytrade_filter_result','build_trade_plan',
           'classify_signal_state','parse_trade_plan_numbers','parse_strategy_data_time','build_data_health',
           'calculate_entry_confidence','calculate_market_alignment','market_risk_checked_for_row',
           'get_shioaji_stock_contract','_is_shioaji_auth_error')
    ns=core.load_app_symbols(*names)
    ns.update(deque=deque,DEFAULT_COSTS=DEFAULT_COSTS,MODEL_VERSION='V1.0',model_market_open=lambda r:True)
    return ns


def stock_rows_with_evidence(ns, count=6):
    from collections import deque
    now=ns['datetime'].now(ns['pytz'].timezone('Asia/Taipei'))
    stamp=now.isoformat()
    rows=[]
    buffers={}
    for i in range(count):
        code=str(2330+i)
        rows.append({'代號':code,'名稱':'驗證股票','收盤價':100.5,'_quote_time':stamp,'_ma5':98.,
                     '_risk_ma20':98.,'_risk_ma20_slope':.5,'_risk_atr14':4.,'_risk_close_position':80.,
                     '_risk_prev_high':99.,'_risk_prev_low':96.,'_daytrade_vwap':99.,
                     '_daytrade_or_high':100.,'_daytrade_or_low':98.,'_daytrade_close':100.5,
                     '_daytrade_confirmation':'多頭','_daytrade_volume_ratio':2.,'_daytrade_data_time':stamp,'_daytrade_phase':'開盤區間完成',
                     '當日漲停價':110.,'當日跌停價':90.})
        buffers[code]=deque([{'來源時間':stamp,'價格':100.5,'序號':1,'串流識別':'desktop:0','有效':True}],maxlen=4096)
    state={'lock':threading.RLock(),'model_tick_buffers':buffers}
    ns['_stream_state']=lambda api:state
    config={'risk':{'updated':stamp},'costs':dict(DEFAULT_COSTS),'market_bias':'偏多','min_score':75,
            'extension':2.,'block_attention':True,'rules_version':'V1.0-test'}
    return pd.DataFrame(rows), config


def test_actual_stock_strategy_adapter_records_without_quote_queries(tmp_path):
    ns=real_stock_adapter()
    rows,config=stock_rows_with_evidence(ns)
    original=rows.copy(deep=True)
    records,quotes=ns['model_tracking_samples'](rows,True,'當沖','多',config,5,object())
    assert len(records)==len(quotes)==6
    assert all(r['策略']=='當沖' and r['進場價']==100.5 and r['指標快照']['ATR']==4 for r in records)
    pd.testing.assert_frame_equal(rows,original)
    t=ModelTracker(tmp_path/'integration.sqlite',start=False)
    t.process(records,quotes)
    assert len(t.records())==6


def benchmark_tracking(path):
    import time, statistics, tracemalloc
    ns=real_stock_adapter();rows,config=stock_rows_with_evidence(ns)
    t=ModelTracker(path,start=False)
    timings={'before':[],'after':[]}
    tracemalloc.start()
    for key in ('before','after'):
        cpu=time.process_time();started=time.perf_counter()
        for _ in range(200):
            begin=time.perf_counter()
            copied=rows.copy(deep=True)
            if key=='after':
                signals,quotes=ns['model_tracking_samples'](copied,True,'當沖','多',config,5,object())
                t.submit(signals,quotes)
                t.queue.get_nowait()  # Isolate nonblocking table-side overhead; writer measured separately.
            timings[key].append(time.perf_counter()-begin)
        timings[key+'_cpu']=time.process_time()-cpu
        timings[key+'_wall']=time.perf_counter()-started
    signals,quotes=ns['model_tracking_samples'](rows,True,'當沖','多',config,5,object())
    writer_start=time.perf_counter();t.process(signals,quotes);writer=time.perf_counter()-writer_start
    _,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    base=advance(advance(new_trade(signal()),quote(100)),quote(111,1))
    with t.db() as db:
        for i in range(10000):
            r={**base,'交易ID':f'history-{i}'}
            t.store(db,r,0)
    start=time.perf_counter();t.process(signals,quotes);writer_large=time.perf_counter()-start
    start=time.perf_counter();history=t.records('202610','202610');load=time.perf_counter()-start
    start=time.perf_counter();performance(history);stats=time.perf_counter()-start
    tracemalloc.start()
    from collections import deque
    buffers=[deque(({'價格':100+i/100,'來源時間':f'2026-10-08T09:30:00.{i:06d}+08:00','序號':i+1,'串流識別':'api:0:1','有效':True} for i in range(4096)),maxlen=4096) for _ in range(11)]
    buffer_peak=tracemalloc.get_traced_memory()[1];tracemalloc.stop()
    assert len(buffers)==11
    return {'targets':6,'iterations':200,'before_table_ms':statistics.median(timings['before'])*1000,
            'after_table_ms':statistics.median(timings['after'])*1000,'writer_ms':writer*1000,
            'writer_10000_history_ms':writer_large*1000,'history_10000_load_ms':load*1000,
            'history_10000_stats_ms':stats*1000,'table_before_cpu_s':timings['before_cpu'],
            'table_after_cpu_s':timings['after_cpu'],'peak_allocated_bytes':peak,'eleven_full_tick_buffers_bytes':buffer_peak,'extra_broker_queries':0}


def test_actual_futures_adapter_uses_index_point_value_and_existing_thresholds():
    from datetime import timedelta
    from collections import deque
    import importlib.util
    spec=importlib.util.spec_from_file_location('core_checks',ROOT/'tests/test_core_calculations.py')
    core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)
    ns=core.load_app_symbols('model_tracking_samples','enrich_futures_strategy_rows','_safe_number',
                            'get_futures_tick_size','FUTURES_FIXED_TICK_SIZES','parse_strategy_data_time',
                            'build_data_health','calculate_market_alignment','parse_trade_plan_numbers','calculate_entry_confidence')
    ns.update(deque=deque,DEFAULT_COSTS=DEFAULT_COSTS,MODEL_VERSION='V1.0',model_market_open=lambda r:True)
    now=ns['datetime'].now(ns['pytz'].timezone('Asia/Taipei'));ts=now.isoformat()
    ns['get_futures_trading_date']=lambda dt:dt
    ns['futures_expiry_date']=lambda month:now.date()+timedelta(days=30)
    ns['resolve_shioaji_futures_contract']=lambda *a:SimpleNamespace(code='TX202610')
    state={'lock':threading.RLock(),'model_tick_buffers':{'TX202610':deque([{'來源時間':ts,'價格':100.,'序號':1,'有效':True}])}}
    ns['_stream_state']=lambda api:state
    rows=pd.DataFrame([{'契約鍵':'TX:202610','期貨代碼':'TX','契約月份':'202610','商品類型':'指數','乘數':1,
                        '名稱':'臺指期貨','收盤價':100.,'當日成交口數':2000,'未平倉量':500,'買價':99.,'賣價':100.,
                        '報價時間':ts,'進出場點位':'進 100｜停 95｜目 110','方向':'偏多','VWAP':99.,'ATR':4.}])
    signals,quotes=ns['model_tracking_samples'](rows,False,'當沖','自動',{'market_bias':'偏多','costs':DEFAULT_COSTS},5,object())
    assert len(signals)==1 and signals[0]['乘數']==200 and signals[0]['期交稅率']==.00002
    assert len(quotes)==1


def test_new_day_daytrade_does_not_hold_overnight_or_block_next_signal(tmp_path):
    t=ModelTracker(tmp_path/'newday.sqlite',start=False)
    t.process([signal()],{'股票|2330':quote(100)})
    nextday=signal(交易日='2026-10-09',來源時間='2026-10-09T09:30:00+08:00')
    q={**quote(100),'交易日':'2026-10-09','來源時間':nextday['來源時間']}
    t.process([nextday],{'股票|2330':q})
    records=t.records()
    assert len(records)==2
    assert next(r for r in records if r['交易日']=='2026-10-08')['狀態']=='訊號失效'
    assert performance(records)[0]['有效交易數']==0


def test_wave_continuous_stream_survives_market_rest():
    first=signal(策略='波段',來源時間='2026-10-08T13:30:00+08:00')
    r=advance(new_trade(first),{'價格':100,'來源時間':first['來源時間'],'交易日':'2026-10-08','有效':True,'序號':1,'串流識別':'api:0'})
    nextquote={'價格':111,'來源時間':'2026-10-09T09:00:00+08:00','交易日':'2026-10-09','有效':True,
               '序號':2,'串流識別':'api:0','休市銜接':True}
    closed=advance(r,nextquote)
    assert closed['狀態']=='已平倉' and not closed['資料缺口']


def test_incremental_statistics_and_remote_correction():
    a=advance(advance(new_trade(signal()),quote(100)),quote(111,1))
    b=advance(advance(new_trade(signal(商品鍵='2408')),quote(100)),quote(94,2))
    state={}
    assert performance([a],state)[0]['有效交易數']==1 and state['added']==1
    assert performance([a],state)[0]['有效交易數']==1 and state['added']==0
    assert performance([a,b],state)[0]['有效交易數']==2 and state['added']==1
    assert performance([{**a,'資料缺口':True},b],state)[0]['有效交易數']==1
    assert state['added']==1 and performance([b])[0]==performance([b],state)[0]


def test_verified_close_after_session_end_and_cost_conflict(tmp_path):
    t=ModelTracker(tmp_path/'close.sqlite',start=False)
    s=signal(來源時間='2026-10-08T13:29:59+08:00')
    q={**quote(100),'來源時間':s['來源時間']}
    t.process([s],{'股票|2330':q})
    q={**quote(101),'來源時間':'2026-10-08T13:30:00+08:00','休市':True,'收盤確認':True}
    t.process([],{'股票|2330':q})
    row=t.records()[0]
    assert row['狀態']=='已平倉' and row['出場原因']=='收盤' and not row['資料缺口']
    assert row['模擬出場價'] == 101
    other={**row,'成本設定':{**DEFAULT_COSTS,'slippage_ticks':0}}
    assert merge_trades([row],[other])[0]['資料缺口']
    invalid={**row,'資料缺口':True,'結案時間':'2026-10-08T13:29:59+08:00'}
    assert not merge_trades([invalid],[row])[0]['資料缺口']


def test_official_stock_close_settles_entered_daytrade_as_gap_reference(tmp_path):
    tracker = ModelTracker(tmp_path / 'official-close.sqlite', start=False)
    day = '2026-10-08'
    seed = signal(方向='空頭', 進場價=63.6, 停損價=66.5, 目標價=59.3, 跳動點=.1)
    entered = advance(new_trade(seed), quote(63.6, 序號=1, 串流識別='regular'))
    entered.update(狀態='監控中斷', 資料缺口=True, 到期未確認=True, 來源時間=f'{day}T13:30:32+08:00')
    waiting = new_trade(signal(商品鍵='2469'))
    with tracker.write_db() as db:
        tracker.store(db, entered)
        tracker.store(db, waiting)
    assert tracker.stock_close_candidates('2026-10-09') == {day: {'2330'}}
    assert tracker.settle_stock_closes('2026-10-09', {'2330': 66}) == 0
    assert tracker.settle_stock_closes(day, {'2330': 66, '2469': 70}) == 1
    rows = {r['商品鍵']: r for r in tracker.records()}
    row = rows['2330']
    assert row['狀態'] == '已平倉' and row['出場原因'] == '收盤'
    assert row['模擬進場價'] == 63.5 and row['模擬出場價'] == 66
    assert row['毛損益'] == -2500 and row['模擬損益'] == -2646
    assert row['資料缺口'] and performance([row])[0]['有效交易數'] == 0
    from model_tracking import gap_reference_trade
    assert gap_reference_trade(row) and not tracker.stock_close_candidates('2026-10-09')
    assert rows['2469']['狀態'] == '等待進場'
    assert tracker.settle_stock_closes(day, {'2330': 67}) == 0


def test_new_connection_requires_overlapping_original_evidence():
    first=advance(new_trade(signal()),quote(100,串流識別='before:0',序號=1))
    resumed=advance(first,quote(111,1,串流識別='after:0',序號=1))
    assert resumed['資料缺口'] and performance([resumed])[0]['有效交易數']==0


def test_concurrent_devices_same_signal_and_different_symbols(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    remote={'strategy_signals':{'model_schema':1,'model_months':[],'model_versions':{}}}
    lock=threading.RLock(); barrier=threading.Barrier(2); seen=set()
    def read(scope):
        identity=threading.get_ident()
        with lock:
            result=json.loads(json.dumps(remote.get(scope,{})))
            first=':' in scope and identity not in seen
            if first: seen.add(identity)
        if first: barrier.wait(timeout=5)
        return result
    def write(scope,data):
        with lock:
            remote[scope]={'model_schema':1,'model_trades':merge_trades(remote.get(scope,{}).get('model_trades',[]),data['model_trades'])}
            remote['strategy_signals']['model_months']=['202610']
            remote['strategy_signals']['model_versions']['202610']=str(len(remote[scope]['model_trades']))
        return read(scope)
    trackers=[ModelTracker(tmp_path/f'device-{i}.sqlite','fake',start=False) for i in range(2)]
    for i,t in enumerate(trackers):
        t.remote_get,t.remote_save=read,write
        t.process([signal(),signal(商品鍵=str(2408+i))],{'股票|2330':quote(100)})
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda t:t.sync(),trackers))
    for t in trackers:
        t.remote_get=lambda scope:json.loads(json.dumps(remote.get(scope,{})))
        t.sync()
        assert len(t.records())==3
    assert len({r['交易ID'] for r in remote['strategy_signals:202610']['model_trades']})==3



@pytest.mark.parametrize('reclaim', [False, True])
def test_opening_range_alternative_is_published_before_exact_stock_trigger(tmp_path, reclaim):
    ns = real_stock_adapter()
    ns['stock_pattern_plan'] = lambda *a, **kw: {'kind': '跳空應對型', 'label': '跳空觀察'}
    ns['stock_pattern_confirmation'] = lambda *a: False
    rows, config = stock_rows_with_evidence(ns, 1)
    row = {**rows.iloc[0].to_dict(), '收盤價': 103.9, '_daytrade_close': 103.9,
           '_stock_daily_pattern': {}, '_daytrade_open': 100, '_daytrade_open_confirmed': True,
           '_daytrade_or_high': 104, '_daytrade_or_low': 96, '_daytrade_vwap': 100,
           '_daytrade_volume_ratio': .85, '_daytrade_recent_volume_ratio': 1.2,
           '_daytrade_guard_ready': True, '_ma5': 101, '_risk_ma20': 101,
           '當日漲停價': 115, '當日跌停價': 85}
    trigger = 104.5
    scenario = '開盤區間替代'
    if reclaim:
        row.update(收盤價=101.4, _daytrade_close=101.4, _daytrade_completed_first=100.5,
                   _daytrade_completed_second=101, _daytrade_first_low=99.9,
                   _daytrade_completed_low=99.9, _daytrade_completed_high=101)
        trigger, scenario = 101.5, '盤中回測再啟動'
    config = {**config, 'rules_version': 'V1.2-exec2-test',
              'costs': {**DEFAULT_COSTS, 'slippage_ticks': 0}}
    # A fresh quote below the trigger can publish a waiting plan, but cannot fill it.
    buffer = ns['_stream_state'](None)['model_tick_buffers']['2330']
    first = {**buffer[-1], '價格': row['收盤價']}
    buffer.clear()
    buffer.append(first)
    sample = ns['model_tracking_samples']
    early = {**row, '_daytrade_close': 101, '收盤價': 101, '_daytrade_confirmation': ''}
    preview_signals, preview_quotes = sample(pd.DataFrame([early]), True, '當沖', '多', config, 5, object())
    assert not preview_signals and not preview_quotes['股票|2330']['進場品質許可']
    signals, quotes = sample(pd.DataFrame([row]), True, '當沖', '多', config, 5, object())
    assert len(signals) == 1 and signals[0]['進場價'] == trigger
    assert signals[0]['策略情境'] == scenario
    tracker = ModelTracker(tmp_path / 'opening-range.sqlite', start=False)
    tracker.process(signals, quotes)
    assert tracker.records()[0]['狀態'] == '等待進場'
    source = (pd.Timestamp(first['來源時間']) + pd.Timedelta(milliseconds=20)).isoformat()
    hit = {**first, '來源時間': source, '價格': trigger, '序號': 2}
    buffer.append(hit)
    row.update({'收盤價': trigger, '_daytrade_close': trigger, '_quote_time': source})
    # The clock needs to be beyond the new quote's timestamp.
    prior_clock = ns['datetime']
    class AfterHit(prior_clock):
        @classmethod
        def now(cls, tz=None):
            return pd.Timestamp(source).tz_convert(tz).to_pydatetime() + pd.Timedelta(milliseconds=20)
    ns['datetime'] = AfterHit
    signals, quotes = sample(pd.DataFrame([row]), True, '當沖', '多', config, 5, object())
    assert len(signals) == 1 and quotes['股票|2330']['進場品質許可']
    tracker.process(signals, quotes)
    assert tracker.records()[0]['模擬進場價'] == trigger


def test_old_backend_preserves_pending_without_writing(tmp_path):
    tracker=ModelTracker(tmp_path/'old-backend.sqlite','fake',start=False)
    tracker.process([signal()],{'股票|2330':quote(100)})
    tracker.remote_get=lambda scope: {'strategy_signal_log':[]}
    tracker.remote_save=lambda *a:pytest.fail('Old backend must not receive model writes')
    with pytest.raises(ValueError,match='尚未部署'):
        tracker.sync()
    with tracker.db() as db:
        assert db.execute('SELECT dirty FROM trades').fetchone()[0]==1


def test_stale_tick_is_not_a_fresh_snapshot_signal():
    from datetime import timedelta
    ns=real_stock_adapter();rows,config=stock_rows_with_evidence(ns,1)
    state=ns['_stream_state'](None)
    state['model_tick_buffers']['2330'][0]['來源時間']=(ns['datetime'].now(ns['pytz'].timezone('Asia/Taipei'))-timedelta(minutes=2)).isoformat()
    signals,quotes=ns['model_tracking_samples'](rows,True,'當沖','多',config,5,object())
    assert not signals and not quotes['股票|2330']['有效']


def test_cloud_readback_does_not_reuse_cached_reads_and_keeps_pending_on_timeout(tmp_path):
    import requests
    tracker = ModelTracker(tmp_path/'http.sqlite', 'https://example.test/exec', start=False)
    tracker.process([signal()], {'股票|2330':quote(100)})
    seen = []
    def read(url, **kwargs):
        params = kwargs['params']
        assert kwargs['timeout'][1] > 30  # Apps Script can wait 30 seconds for its shared lock.
        assert 'no-cache' in kwargs['headers']['Cache-Control']
        seen.append(params['_ts'])
        data = {'model_schema':1, 'model_months':[], 'model_versions':{}}
        return SimpleNamespace(raise_for_status=lambda:None, json=lambda:{'success':True, 'data':data})
    with patch('model_tracking.requests.get', side_effect=read), patch('model_tracking.time.time_ns', side_effect=[1,2]):
        tracker.remote_get('strategy_signals')
        tracker.remote_get('strategy_signals')
    assert seen == [1,2]
    def post(url, **kwargs):
        assert kwargs['timeout'][1] > 30
        raise requests.ReadTimeout('slow shared storage')
    tracker.remote_get=lambda scope:{'model_schema':1, 'model_months':[], 'model_versions':{}}
    with patch('model_tracking.requests.post', side_effect=post), pytest.raises(ValueError, match='交易事件回讀不一致'):
        tracker.sync()
    with tracker.db() as db:
        assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 1



@pytest.mark.parametrize('failure', [500, 429, 'timeout'])
def test_cloud_catalog_transient_failure_retries_with_new_nonce(tmp_path, failure):
    import requests
    tracker = ModelTracker(tmp_path/'retry.sqlite', 'https://example.test/exec', start=False)
    if failure == 'timeout':
        error = requests.ReadTimeout('temporary')
    else:
        response = requests.Response()
        response.status_code = failure
        error = requests.HTTPError('temporary', response=response)
    data = {'model_schema': 1, 'model_months': [], 'model_versions': {}}
    success = SimpleNamespace(raise_for_status=lambda: None,
                              json=lambda: {'success': True, 'data': data})
    with patch('model_tracking.requests.get', side_effect=[error, success]) as get, \
         patch('model_tracking.time.sleep') as sleep, \
         patch('model_tracking.time.time_ns', side_effect=[1, 2]):
        assert tracker.remote_get('strategy_signals') == data
    assert get.call_count == 2
    assert [c.kwargs['params']['_ts'] for c in get.call_args_list] == [1, 2]
    sleep.assert_called_once_with(1)


def test_persistent_cloud_500_keeps_pending_then_verified_retry_clears_it(tmp_path):
    import requests
    tracker = ModelTracker(tmp_path/'pending.sqlite', 'https://example.test/exec', start=False)
    tracker.process([signal()], {'股票|2330': quote(100)})
    response = requests.Response()
    response.status_code = 500
    error = requests.HTTPError('500 https://example.test/exec?private=value', response=response)
    with patch('model_tracking.requests.get', side_effect=error) as get, \
         patch('model_tracking.time.sleep') as sleep, \
         pytest.raises(RuntimeError, match='HTTP 500.*3 次') as caught:
        tracker.sync()
    assert get.call_count == 3 and sleep.call_count == 2
    assert 'https://' not in str(caught.value)
    with tracker.db() as db:
        assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 1
    before = tracker.records()
    tracker.remote_get = lambda scope: ({'model_schema': 1, 'model_months': ['202610'], 'model_versions': {}}
                                       if scope == 'strategy_signals' else {'model_trades': []})
    tracker.remote_save = lambda scope, data: data
    tracker.sync()
    assert tracker.records() == before and tracker.status == '已回讀驗證'
    with tracker.db() as db:
        assert db.execute('SELECT dirty FROM trades').fetchone()[0] == 0


def test_nontransient_cloud_http_error_does_not_repeat(tmp_path):
    import requests
    tracker = ModelTracker(tmp_path/'denied.sqlite', 'https://example.test/exec', start=False)
    response = requests.Response()
    response.status_code = 403
    with patch('model_tracking.requests.get', side_effect=requests.HTTPError(response=response)) as get, \
         patch('model_tracking.time.sleep') as sleep, pytest.raises(requests.HTTPError):
        tracker.remote_get('strategy_signals')
    assert get.call_count == 1 and not sleep.called


def test_cached_model_performance_handles_legacy_metric_dict():
    """A pre-upgrade metric cache must not crash the new summary cards."""
    tree = ast.parse((ROOT/'app.py').read_text(encoding='utf-8'))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == 'cached_model_performance')
    function.decorator_list = []
    ns = {
        'json': json,
        'model_performance_state': lambda key: ({}, threading.Lock()),
        'performance': lambda records, state: (
            {'有效交易數': 0, '勝率(%)': None},
            pd.DataFrame(), pd.DataFrame(records)),
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])),
                 str(ROOT/'app.py'), 'exec'), ns)
    sample = [
        {'狀態': '等待進場', '資料缺口': False},
        {'狀態': '資料不足', '資料缺口': False},
        {'狀態': '已平倉', '資料缺口': True},
        {'狀態': '監控中斷', '資料缺口': True},
    ]
    summary, groups, data = ns['cached_model_performance'](json.dumps(sample))
    assert summary['追蹤執行紀錄數'] == 4
    assert summary['含資料缺口的執行紀錄數'] == 2
    assert summary['有效交易數'] == 0
    assert len(data) == 4 and groups.empty


@pytest.mark.parametrize('official_price', [58.2, 58.4])
def test_broker_stock_close_is_provisional_until_official_price(tmp_path, official_price):
    from model_tracking import trade_display
    day = '2026-10-08'
    tracker = ModelTracker(tmp_path / 'provisional.sqlite', start=False)
    plan = signal(商品鍵='4526', 名稱='東台', 進場價=57.0, 停損價=55.0, 目標價=62.0, 跳動點=.1)
    held = advance(new_trade(plan), quote(57.0, 序號=1, 串流識別='regular'))
    held.update(來源時間=f'{day}T13:29:59+08:00', 最後序號=20)
    with tracker.write_db() as db:
        tracker.store(db, held)
    broker = {'4526': {'price': 58.2, 'time': f'{day}T13:30:00.123+08:00',
                       'sequence': 21, 'stream': 'regular'}}
    assert tracker.settle_stock_closes('2026-10-09', {}, broker) == 0
    assert tracker.settle_stock_closes(day, {}, broker) == 1
    pending, = tracker.records()
    assert pending['交易ID'] == held['交易ID']
    assert pending.get('模擬出場價') is None
    assert pending['暫定收盤']['連續證據']
    assert trade_display(pending)['交易狀態'] == '已收盤（待核對）'
    assert trade_display(pending)['模擬出場價'] == 58.2
    assert performance([pending])[0]['有效交易數'] == 0
    assert tracker.settle_stock_closes(day, {}, broker) == 0
    tracker.mark_gaps()
    assert not tracker.records()[0]['資料缺口']
    assert tracker.settle_stock_closes(day, {'4526': official_price}) == 1
    settled, = tracker.records()
    assert settled['出場原因'] == '收盤' and settled['模擬出場價'] == official_price
    assert '暫定收盤' not in settled
    assert settled['資料缺口'] is (official_price != 58.2)
    assert merge_trades([pending], [settled])[0]['模擬出場價'] == official_price
    assert tracker.settle_stock_closes(day, {'4526': 58.5}) == 0


@pytest.mark.parametrize('result', ['committed', 'missing_index', 'missing_trade'])
def test_write_timeout_confirms_trade_and_month_index_before_clearing_dirty(tmp_path, result):
    import requests

    tracker = ModelTracker(tmp_path/'write-timeout.sqlite', 'https://example.test/exec', start=False)
    tracker.process([signal()], {'股票|2330':quote(100)})
    record, = tracker.records()
    posted = []
    scope = 'strategy_signals:202610'

    def post(url, **kwargs):
        assert kwargs['timeout'][0] == 12
        posted.append(json.loads(kwargs['json']['data']))
        raise requests.ConnectionError('Connection aborted.', TimeoutError('The write operation timed out'))

    def get(requested, ids=None):
        if requested == 'strategy_signals':
            indexed = posted and result != 'missing_index'
            return {'model_schema':1, 'model_sync':2, 'model_months':['202610'] if indexed else [],
                    'model_versions':{'202610':'101'} if indexed else {}}
        assert requested == scope
        if posted:
            assert ids == [record['交易ID']]
            return {'model_schema':1, 'model_version':'101',
                    'model_trades':[] if result == 'missing_trade' else [record]}
        return {}

    tracker.remote_get = get
    with patch('model_tracking.requests.post', side_effect=post):
        if result == 'committed':
            tracker.sync()
        else:
            with pytest.raises(ValueError, match='保留待同步'):
                tracker.sync()
    assert len(posted) == 1 and tracker.month_versions.get('202610') != '101'
    with tracker.db() as db:
        assert db.execute('SELECT dirty FROM trades').fetchone()[0] == int(result != 'committed')


def test_scoped_sheet_read_retries_busy_and_ambiguous_write_requires_matching_data():
    import logging
    import requests
    from test_core_calculations import load_app_symbols

    cleared = []
    ns = load_app_symbols('_fetch_remote_scope', '_save_remote_scope', '_remote_scope_payload_matches')
    ns.update(requests=requests, logger=logging.getLogger(__name__), _json_safe=lambda value: dict(value),
              GOOGLE_SCOPE_FIBO='fibo_strategy', _fetch_remote_scope_cached=SimpleNamespace(clear=lambda: cleared.append(True)))
    url = 'https://example.test/exec'
    data = {'name':'test'}
    response = lambda body: SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)
    busy = response({'success':False, 'error_code':'busy'})
    good = response({'success':True, 'data':data.copy()})
    error = requests.ConnectionError('Connection aborted.', TimeoutError('The write operation timed out'))
    with patch('requests.post', side_effect=error) as post, patch('requests.get', side_effect=[busy, good]) as get:
        assert ns['_save_remote_scope'](url, 'stock_strategy', data) == (True, data)
    assert post.call_count == 1 and get.call_count == 2 and len(cleared) == 1
    assert get.call_args_list[0].kwargs['params']['_ts'] != get.call_args_list[1].kwargs['params']['_ts']
    with patch('requests.post', side_effect=error), patch('requests.get', return_value=response({'success':True, 'data':None})):
        assert ns['_save_remote_scope'](url, 'stock_strategy', data) == (False, {})
    assert len(cleared) == 1

def test_company_backup_can_retry_busy_write_before_readback():
    import requests
    from test_core_calculations import load_app_symbols

    ns = load_app_symbols('_save_remote_scope', '_remote_scope_payload_matches')
    payload = {'tickers': '2330', 'calendar_companies': []}
    ns.update(requests=requests, _json_safe=lambda value: dict(value), GOOGLE_SCOPE_FIBO='fibo_strategy',
              _fetch_remote_scope=lambda *args, **kwargs: (payload, None),
              _fetch_remote_scope_cached=SimpleNamespace(clear=lambda: None),
              time=SimpleNamespace(sleep=lambda seconds: None))
    busy = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'success': False, 'error_code': 'busy'})
    accepted = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'success': True})
    with patch('requests.post', side_effect=[busy, accepted]) as post:
        assert ns['_save_remote_scope']('https://example.test', 'company_events', payload) == (True, payload)
    assert post.call_count == 2
    assert post.call_args_list[0].kwargs['json'] == post.call_args_list[1].kwargs['json']


def test_gap_stage_and_planned_stop_comparison():
    from model_tracking import gap_display, performance
    trade = {'交易ID': 'test', '資料缺口': True, '狀態': '已平倉', '出場原因': '停損',
             '進場時間': '2026-12-03 09:10', '結案時間': '2026-12-03 09:25',
             '停損淨損益': -1000, '模擬損益': -1400}
    for clock, stage in [('09:05', '進場前'), ('09:20', '持倉中'), ('09:26', '出場後')]:
        view = gap_display(trade, {'狀態': '監控中斷', '時間': '2026-12-03 ' + clock})
        assert view['缺口偵測階段'] == stage and view['缺口前價'] is None
    assert performance([trade])[2].iloc[0]['停損淨額差異'] == -400


def test_local_volume_waiting_signal_counts_without_verified_win():
    from model_tracking import performance
    row = {'交易ID': 'new', '狀態': '等待進場', '條件快照': {'近5分放量替代': True}}
    group = performance([row])[1].iloc[0]
    assert group['已發布訊號數'] == 1 and group['有效交易數'] == 0
    assert group['勝率(%)'] is None
