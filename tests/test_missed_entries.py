import pytest
from model_tracking import ModelTracker
from test_model_tracking import signal, quote


@pytest.mark.parametrize('side', [1,-1])
@pytest.mark.parametrize('final,label', [(10,'先碰目標'),(-5,'先碰停損')])
def test_miss(tmp_path, side, final, label):
    t = ModelTracker(tmp_path/'watch.sqlite',start=False)
    plan = signal(方向='多頭' if side==1 else '空頭', 停損價=100-5*side, 目標價=100+10*side,
                  訊號價=100-3*side)
    key = '股票|2330'
    t.process([plan], {key:quote(100-3*side)})
    assert not t.missed_entries(t.records())
    samples = [quote(100+side*move,i,進場許可=False) for i,move in enumerate((-1,0,final),1)]
    t.process([], {key:{**samples[-1], '成交證據':samples}})
    rows = t.records(details=False)
    assert rows[0].get('模擬進場價') is None
    item, = t.missed_entries(rows)
    assert item['後續觀察']==label and item['主要缺項']=='策略未放行'
    assert not t.missed_entries([dict(rows[0],模擬進場價=100)])
    assert t.missed_entries([dict(rows[0],資料缺口=True)])[0]['後續觀察']=='缺口未確認'


def test_real_entry_excluded(tmp_path):
    t = ModelTracker(tmp_path/'watch.sqlite',start=False)
    t.process([signal(訊號價=97)],{'股票|2330':quote(97)})
    t.process([],{'股票|2330':quote(99,1)})
    assert t.missed_entries(t.records())[0]['主要缺項']=='未觸價'
    t.process([],{'股票|2330':quote(100,2)})
    assert not t.missed_entries(t.records())


def test_report():
    import ast
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    src = Path('app.py').read_text(encoding='utf8')
    fn = next(f for f in ast.parse(src).body if getattr(f,'name','')=='render_missed_entries')
    script = 'import pandas as pd, streamlit as st\ndef _model_display_frame(x): return x\n'+ast.unparse(fn)
    at = AppTest.from_string(script+"\nrender_missed_entries([{'主要缺項':'量、VWAP','後續觀察':'先碰目標'}])").run()
    assert not at.exception and '先碰目標 1' in at.caption[-1].value and len(at.dataframe)==1
