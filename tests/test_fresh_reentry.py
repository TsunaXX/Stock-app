"""Stock/futures reentry revalidates a fresh plan without changing a closed fill."""
import ast
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from model_tracking import ModelTracker, PROTECTION_POLICY, entry_economics, merge_trades
from test_model_tracking import signal, quote, real_stock_adapter, stock_rows_with_evidence


def seed(market='股票',mode='當沖',short=False,**changes):
    result=signal(市場=market,策略=mode,策略版本='V1.2-exec2-test',計畫來源='股期戰略室',計畫類型=market+mode,
                  方向='空頭' if short else '多頭',進場價=100.,停損價=105. if short else 95.,
                  目標價=90. if short else 110.,乘數=50 if market=='期貨' else 1,期交稅率=.00002,
                  跳動點=.5,進場品質檢查=True,保利規則=PROTECTION_POLICY)
    if mode=='當沖':
        result['失效重觸規則']='executable-reset-v1'
    result.update(changes)
    return result


def sample(candidate,price,second,**changes):
    tick=quote(price,second,序號=second+1,串流識別='desktop:0')
    result={**tick,'成交證據':[tick],'策略':candidate['策略'],'策略版本':candidate['策略版本'],
            '計畫來源':'股期戰略室','計畫類型':candidate['計畫類型'],'進場品質許可':True,
            '進場品質方向':candidate['方向'],'進場品質時間':tick['來源時間'],
            '候選已重估':True,'再入規則':'fresh-plan-v1',
            '候選計畫':{**candidate,'來源時間':tick['來源時間']}}
    result.update(changes)
    return result


@pytest.mark.parametrize('market',['股票','期貨'])
@pytest.mark.parametrize('mode',['當沖','波段'])
@pytest.mark.parametrize('short',[False,True])
@pytest.mark.parametrize('loss',[False,True])
def test_exit_then_new_levels_costs_and_protection_without_old_price_reset(tmp_path,market,mode,short,loss):
    first=seed(market,mode,short)
    key=market+'|2330'
    tracker=ModelTracker(tmp_path/'fresh.sqlite',start=False)
    tracker.process([first],{key:sample(first,100,0)})
    exit_price=(106 if loss else 89) if short else (94 if loss else 111)
    tracker.process([],{key:sample(first,exit_price,1)})
    old=copy.deepcopy(tracker.records()[0])
    assert old['狀態']=='已平倉' and old['出場原因']==('停損' if loss else '停利')
    entry=exit_price
    current=seed(market,mode,short,進場價=entry,停損價=entry+5 if short else entry-5,
                 目標價=entry-12 if short else entry+12,
                 成本設定={**first['成本設定'],'futures_fee':18},指標快照={'VWAP':entry-1})
    latest=sample(current,entry,2)
    tracker.process([current],{key:latest})
    rows=sorted(tracker.records(),key=lambda r:r['進場次數'])
    assert len(rows)==2
    before,new=rows
    for field,value in old.items():
        assert before[field]==value
    assert new['狀態']=='模擬持倉' and new['進場次數']==2
    assert new['前次執行ID']==old['交易ID'] and new['原始計畫ID']==old['原始計畫ID']
    assert new['進場價']==entry and new['停損價']==current['停損價'] and new['目標價']==current['目標價']
    assert new['成本設定']['futures_fee']==18 and new['指標快照']=={'VWAP':entry-1}
    assert new['保利狀態']=='未啟動' and new.get('保利價') is None and new['保利最大浮盈']==0
    snapshot=json.dumps(rows,sort_keys=True)
    tracker.process([current],{key:latest})
    assert json.dumps(sorted(tracker.records(),key=lambda r:r['進場次數']),sort_keys=True)==snapshot
    second=ModelTracker(tmp_path/'phone.sqlite',start=False)
    with second.write_db() as db:
        second.store(db,old)
    second.process([current],{key:latest})
    assert {r['交易ID'] for r in second.records()}=={r['交易ID'] for r in rows}
    assert len(merge_trades(rows,second.records()))==2


@pytest.mark.parametrize('blocked',['not_recalculated','not_allowed','old_permission','no_candidate','gap','reconnect','stale','cost','version','day'])
def test_new_entry_keeps_strategy_freshness_and_evidence_checks(tmp_path,blocked):
    first=seed(); tracker=ModelTracker(tmp_path/'blocked.sqlite',start=False)
    tracker.process([first],{'股票|2330':sample(first,100,0)})
    tracker.process([],{'股票|2330':sample(first,111,1)})
    current=seed(進場價=112.,停損價=107.,目標價=124.)
    latest=sample(current,112,2)
    if blocked=='not_recalculated': latest['候選已重估']=False
    elif blocked=='not_allowed': latest['進場品質許可']=False
    elif blocked=='old_permission': latest['進場品質時間']=quote(0,1)['來源時間']
    elif blocked=='no_candidate': latest.pop('候選計畫')
    elif blocked=='gap': latest['成交證據'][0]['序號']=20
    elif blocked=='reconnect': latest['成交證據'][0]['串流識別']='desktop:1'
    elif blocked=='stale': latest['有效']=False
    elif blocked=='cost': latest['候選計畫'].update(停損價=111.9,目標價=112.2)
    elif blocked=='version': latest['候選計畫']['策略版本']='V1.2-exec2-other'
    elif blocked=='day': latest['交易日']='2026-10-09'
    tracker.process([],{'股票|2330':latest})
    assert len(tracker.records())==1


@pytest.mark.parametrize(('market', 'mode', 'exit_price', 'can_reenter'), [
    ('股票', '當沖', 94, True),
    ('期貨', '當沖', 94, True),
    ('股票', '波段', 94, False),
    ('股票', '當沖', 111, False),
])
def test_stop_with_gap_requires_fresh_daytrade_and_keeps_both_results(tmp_path, market, mode, exit_price, can_reenter):
    first = seed(market, mode)
    key = market + '|2330'
    tracker = ModelTracker(tmp_path / 'stop-gap.sqlite', start=False)
    tracker.process([first], {key: sample(first, 100, 0)})
    tracker.process([], {key: sample(first, exit_price, 2)})  # Missing sequence before the exit.
    old = tracker.records()[0]
    assert old['狀態'] == '已平倉' and old['資料缺口']
    current = seed(market, mode, 進場價=97., 停損價=92., 目標價=109.)
    tracker.process([], {key: sample(current, 97, 3, 候選已重估=False)})
    assert len(tracker.records()) == 1
    tracker.process([current], {key: sample(current, 97, 4)})
    tracker.process([], {key: sample(current, 110, 5)})
    records = sorted(tracker.records(), key=lambda row: row['進場次數'])
    assert len(records) == (2 if can_reenter else 1)
    assert records[0]['資料缺口'] and records[0]['模擬損益'] == old['模擬損益']
    if can_reenter:
        child = records[1]
        assert child['進場次數'] == 2 and child['前次執行ID'] == old['交易ID']
        assert child['原始計畫ID'] == old['原始計畫ID']
        assert child['重入解除證據']['前次停損行情缺口']
        assert not child['資料缺口'] and child['模擬損益'] > 0
        validate_apps_script_execution_chain(records)


def validate_apps_script_execution_chain(records):
    import shutil, subprocess
    node = shutil.which('node')
    if not node:
        pytest.skip('Node required for Apps Script validation')
    js = '''const crypto=require('node:crypto');
global.Utilities={DigestAlgorithm:{SHA_256:'sha256'},Charset:{UTF_8:'utf8'},computeDigest:(a,t)=>Array.from(crypto.createHash(a).update(t).digest())};
'''
    js += Path('google_apps_script.gs').read_text(encoding='utf-8')
    js += '\nconst rows=' + json.dumps(records, ensure_ascii=False) + ';validateModelExecutions_(rows,rows);'
    result = subprocess.run([node], input=js, text=True, encoding='utf-8', capture_output=True)
    assert result.returncode == 0, result.stderr


def test_adapter_new_version_rechecks_old_ui_text_and_publishes_candidate():
    ns=real_stock_adapter(); rows,config=stock_rows_with_evidence(ns,1)
    config['rules_version']='V1.2-exec2-test'
    config['costs']['slippage_ticks']=0
    rows['進出場預判']='多·停利｜進 90｜停 85｜目 100'
    signals,quotes=ns['model_tracking_samples'](rows,True,'當沖','多',config,5,object())
    assert signals and signals[0]['進場價']!=90
    assert quotes['股票|2330']['候選已重估'] and quotes['股票|2330']['再入規則']=='fresh-plan-v1'
    assert quotes['股票|2330']['候選計畫']==signals[0]


def test_closed_projection_releases_both_tables_for_new_plan_apptest():
    tree=ast.parse(Path('app.py').read_text(encoding='utf-8'))
    function=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='apply_model_protection')
    script="""import streamlit as st
import html, re
from model_tracking import trade_display
import pandas as pd, pytz
from datetime import datetime
from types import SimpleNamespace
st.session_state['sj_logged_in']=True
fmt_price=lambda value:str(value)
get_app_secret=lambda key:''
get_futures_trading_date=lambda value:value
get_model_tracker=lambda url:SimpleNamespace(protection_plans=lambda *args:{'2330':{'模擬進場價':100,'狀態':'已平倉'}})
parse_trade_plan_numbers=lambda text:{'entry':112,'stop':107,'target':124}
"""+ast.unparse(function)+"""
for stock in (True,False):
    frame=pd.DataFrame([{'代號':'2330','契約鍵':'2330','進出場預判':'多｜進 112｜停 107｜目 124','進出場點位':'多｜進 112｜停 107｜目 124'}])
    apply_model_protection(frame,stock,'當沖')
    st.dataframe(frame)
"""
    app=AppTest.from_string(script).run()
    assert not app.exception
    assert '進 112' in app.dataframe[0].value.iloc[0]['進出場預判'] and '保 —' in app.dataframe[0].value.iloc[0]['進出場預判']
    assert '進 112' in app.dataframe[1].value.iloc[0]['進出場點位']


def test_third_entry_and_apps_script_accepts_new_levels_on_same_execution_chain(tmp_path):
    tracker=ModelTracker(tmp_path/'cycles.sqlite',start=False)
    first=seed()
    for second,price,candidate in ((0,100,first),(1,111,first),
            (2,111,seed(進場價=111.,停損價=106.,目標價=123.)),
            (3,124,seed(進場價=111.,停損價=106.,目標價=123.)),
            (4,124,seed(進場價=124.,停損價=119.,目標價=136.))):
        tracker.process([candidate],{'股票|2330':sample(candidate,price,second)})
    records=sorted(tracker.records(),key=lambda r:r['進場次數'])
    assert len(records)==3 and [r['進場價'] for r in records]==[100,111,124]
    assert records[-1]['狀態']=='模擬持倉' and records[-1]['進場次數']==3
    validate_apps_script_execution_chain(records)


@pytest.mark.parametrize('stock',[True,False])
def test_published_plan_worker_revalidates_cached_live_metrics(stock):
    from test_core_calculations import load_app_symbols
    ns=real_stock_adapter()
    ns.update(load_app_symbols('record_model_table', 'schedule_stock_gap_repair'))
    rows,config=stock_rows_with_evidence(ns,1)
    rows['契約鍵']='2330';rows['期貨代碼']='CCF';rows['契約月份']='202611'
    rows['進出場預判']=rows['進出場點位']='進 100｜停 95｜目 112'
    config['rules_version']='V1.2-exec2-test'
    captured={};observed=[];refreshes=[]
    class Worker:
        def configure(self,room,signature,seed,seconds,update,ready,release,resource=None):
            captured.update(update=update,seed=seed)
        def remove(self,room): pass
    api=object();worker=Worker()
    def refresh(frame,*args,**kw):
        assert kw['stream_only'] is True
        refreshes.append(stock)
        result=frame.copy();result['收盤價']=112
        return (result,0,1) if stock else (result,1)
    ns.update(weakref=__import__('weakref'),data_version=lambda x:str(x),
              st=SimpleNamespace(session_state={'sj_api':api,'sj_logged_in':True}),
              get_intraday_background=lambda:worker,check_shioaji_connection=lambda a:True,
              model_tracking_config=lambda *a:(config,'多'),get_app_secret=lambda k:'',
              get_model_tracker=lambda u:SimpleNamespace(submit=lambda *args:None),
              intraday_auto_settings=lambda room:(False,5,None,None),
              get_shioaji_stock_contract=lambda *a:SimpleNamespace(code='2330'),
              resolve_shioaji_futures_contract=lambda *a:SimpleNamespace(code='2330'),
              sync_strategy_stream_scope=lambda *a:None,fresh_strategy_stream_quote=lambda q:False,
              get_stream_quotes=lambda *a,**kw:[],refresh_daytrade_metrics_for_codes=refresh,update_futures_live_rows=refresh,
              model_tracking_samples=lambda frame,*a,**kw:(observed.append(frame.iloc[0]['收盤價']) or [],{}))
    ns['record_model_table'].__globals__.update(ns)
    ns['record_model_table']('stock' if stock else 'futures',rows,stock,'當沖')
    captured['update'](captured['seed'])
    assert refreshes==[stock] and observed[-1]==112


def test_new_valid_stock_plan_is_not_prefixed_with_previous_stop():
    from test_core_calculations import load_app_symbols
    ns=load_app_symbols('build_guarded_stock_trade_plan','_safe_number','parse_trade_plan_numbers','fmt_price')
    ns['st']=SimpleNamespace(session_state={'_stock_last_intraday_plans':{'2330':{
        'session':'2026-11-02','stop':100,'direction':'多頭','summary':'進 105｜停 100｜目 115'}}})
    ns['build_trade_plan']=lambda *a:{'valid':True,'summary':'進 99｜停 94｜目 111'}
    result=ns['build_guarded_stock_trade_plan']({'代號':'2330','_daytrade_data_time':'2026-11-02',
        '_daytrade_close':99},'多頭',True,{})
    assert result['valid'] and '失效' not in result['summary'] and '進 99' in result['summary']


def test_fresh_reentry_triggers_on_bridged_intra_batch_tick(tmp_path):
    first = seed('股票', '當沖', 進場價=89.1, 停損價=88.1, 目標價=91.5, 跳動點=0.1)
    key = '股票|2330'
    tracker = ModelTracker(tmp_path / 'bridge-reentry.sqlite', start=False)
    tracker.process([first], {key: sample(first, 89.2, 0)})
    tracker.process([], {key: sample(first, 88.0, 1)})
    assert tracker.records()[0]['狀態'] == '已平倉'

    # Refresh 1: revalidated candidate (進 90.6) is published while price is still 90.4.
    candidate = seed('股票', '當沖', 進場價=90.6, 停損價=89.6, 目標價=93.0, 跳動點=0.1,
                     指標快照={'VWAP': 90.0}, 條件快照={'VWAP同向': True, '均線同向': True},
                     觸發條件='觸發：舊批次確認', 市場環境='多方強勢')
    tracker.process([candidate], {key: sample(candidate, 90.4, 2)})
    assert len(tracker.records()) == 1

    # Refresh 2 (5s batch): intermediate tick touches 90.6 while batch quote timestamp is tick3 (90.4).
    t1 = quote(90.5, 3, 序號=4, 串流識別='desktop:0')
    t2 = quote(90.6, 4, 序號=5, 串流識別='desktop:0')
    t3 = quote(90.4, 5, 序號=6, 串流識別='desktop:0')
    batch = {
        **t3,
        '成交證據': [t1, t2, t3],
        '策略': candidate['策略'],
        '策略版本': candidate['策略版本'],
        '計畫來源': '股期戰略室',
        '計畫類型': candidate['計畫類型'],
        '進場品質許可': True,
        '進場品質方向': candidate['方向'],
        '進場品質時間': t3['來源時間'],
        '候選已重估': True,
        '再入規則': 'fresh-plan-v1',
        '指標快照': {'VWAP': 90.2},
        '條件快照': {'VWAP同向': False, '均線同向': False},
        '觸發條件': '觀察：尾端新狀態',
        '市場環境': '多方震盪',
        '候選計畫': {**candidate, '來源時間': t3['來源時間']},
    }
    tracker.process([candidate], {key: batch})
    rows = sorted(tracker.records(), key=lambda r: r['進場次數'])
    assert len(rows) == 2
    child = rows[1]
    assert child['狀態'] == '模擬持倉' and child['進場次數'] == 2
    assert child['進場價'] == 90.6 and child['訊號價'] == 90.6
    assert child['指標快照'] == {'VWAP': 90.0} and child['市場環境'] == '多方強勢'
    assert child['條件快照'] == {'VWAP同向': True, '均線同向': True}
    assert child['觸發條件'] == '觸發：舊批次確認'
    validate_apps_script_execution_chain(rows)


@pytest.mark.parametrize(('volumes', 'should_enter'), [
    ((5, 1005), True),   # Quiet gap (> 30s) with zero missing volume -> continuous
    ((5, 1020), False),  # Missing 15 shares between ticks -> must stay blocked
])
def test_fresh_reentry_quiet_stock_gap_checks_cumulative_volume(tmp_path, volumes, should_enter):
    first = seed('股票', '當沖', 進場價=89.1, 停損價=88.1, 目標價=91.5, 跳動點=0.1)
    key = '股票|2330'
    tracker = ModelTracker(tmp_path / 'quiet-gap.sqlite', start=False)
    t0 = quote(89.2, 0, 序號=1, 串流識別='desktop:0', 股票成交量=(10, 990))
    tracker.process([first], {key: {**sample(first, 89.2, 0), **t0, '成交證據': [t0]}})
    t1 = quote(88.0, 1, 序號=2, 串流識別='desktop:0', 股票成交量=(10, 1000))
    tracker.process([], {key: {**sample(first, 88.0, 1), **t1, '成交證據': [t1]}})
    old = tracker.records()[0]
    assert old['狀態'] == '已平倉' and old['前次累計成交量'] == 1000

    # Next sequential tick arrives 45s later (> 30s default gap limit) touching 90.6.
    candidate = seed('股票', '當沖', 進場價=90.6, 停損價=89.6, 目標價=93.0, 跳動點=0.1)
    t2 = quote(90.6, 46, 序號=3, 串流識別='desktop:0', 股票成交量=volumes)
    latest = {
        **t2,
        '成交證據': [t2],
        '策略': candidate['策略'],
        '策略版本': candidate['策略版本'],
        '計畫來源': '股期戰略室',
        '計畫類型': candidate['計畫類型'],
        '進場品質許可': True,
        '進場品質方向': candidate['方向'],
        '進場品質時間': t2['來源時間'],
        '候選已重估': True,
        '再入規則': 'fresh-plan-v1',
        '候選計畫': {**candidate, '來源時間': t2['來源時間']},
    }
    tracker.process([candidate], {key: latest})
    rows = sorted(tracker.records(), key=lambda r: r['進場次數'])
    assert len(rows) == (2 if should_enter else 1)
    if should_enter:
        assert rows[1]['狀態'] == '模擬持倉' and rows[1]['進場價'] == 90.6
        validate_apps_script_execution_chain(rows)


@pytest.mark.parametrize(('volumes', 'should_replan'), [
    ((5, 1006), True),   # Quiet gap (> 30s) with zero missing volume keeps cleared state
    ((5, 1020), False),  # Missing shares resets cleared state and blocks replan
])
def test_replan_quiet_stock_gap_checks_cumulative_volume(tmp_path, volumes, should_replan):
    first = seed('股票', '當沖', 進場價=89.1, 停損價=88.1, 目標價=91.5, 跳動點=0.1)
    key = '股票|2330'
    tracker = ModelTracker(tmp_path / 'replan-quiet-gap.sqlite', start=False)
    # Create unfilled waiting plan, then invalidate via stop hit.
    t0 = quote(88.8, 0, 序號=1, 串流識別='desktop:0', 股票成交量=(10, 990))
    tracker.process([first], {key: {**sample(first, 88.8, 0), **t0, '成交證據': [t0]}})
    t1 = quote(88.0, 1, 序號=2, 串流識別='desktop:0', 股票成交量=(10, 1000))
    tracker.process([], {key: {**sample(first, 88.0, 1), **t1, '成交證據': [t1]}})
    inv = tracker.records()[0]
    assert inv['狀態'] == '訊號失效' and inv['前次累計成交量'] == 1000

    # Tick 2 (10s later) clears the invalidated plan while price is still below old entry.
    t2 = quote(88.5, 11, 序號=3, 串流識別='desktop:0', 股票成交量=(1, 1001))
    tracker.process([], {key: {**sample(first, 88.5, 11, allowed=False, 候選診斷={'方向': first['方向']}), **t2, '成交證據': [t2]}})
    cleared_row = tracker.records()[0]
    assert cleared_row.get('新計畫解除') is not None and cleared_row.get('新計畫前次累計成交量') == 1001

    # Tick 3 arrives 45s later (> 30s default gap limit) with a fresh revalidated candidate.
    candidate = seed('股票', '當沖', 進場價=90.6, 停損價=89.6, 目標價=93.0, 跳動點=0.1)
    t3 = quote(90.6, 56, 序號=4, 串流識別='desktop:0', 股票成交量=volumes)
    replan_quote = {
        **t3,
        '成交證據': [t3],
        '策略': candidate['策略'],
        '策略版本': candidate['策略版本'],
        '計畫來源': '股期戰略室',
        '計畫類型': candidate['計畫類型'],
        '進場品質許可': True,
        '進場品質方向': candidate['方向'],
        '進場品質時間': t3['來源時間'],
        '候選已重估': True,
        '候選診斷': {'方向': candidate['方向']},
        '再入規則': 'fresh-plan-v1',
        '候選計畫': {**candidate, '來源時間': t3['來源時間']},
    }
    tracker.process([candidate], {key: replan_quote})
    rows = tracker.records()
    assert len(rows) == (2 if should_replan else 1)
    if should_replan:
        new_row = next(r for r in rows if r['狀態'] == '模擬持倉')
        assert new_row['進場價'] == 90.6 and new_row['重新觸發來源ID'] == inv['交易ID']
    else:
        assert rows[0].get('新計畫解除') is None


