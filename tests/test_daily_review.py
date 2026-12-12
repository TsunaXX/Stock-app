from daily_review import review, alignment
from streamlit.testing.v1 import AppTest


DAY = '2026-12-14'


def trade(**change):
    base = dict(交易日=DAY, 市場='期貨', 方向='偏空', 市場環境='偏多', 進場次數=1,
                狀態='已平倉', 識別版本=2, 同步確認=True, 模擬進場價=100,
                進場時間='2026-12-11T19:30:00+08:00', 結案時間='2026-12-11T19:35:00+08:00',
                模擬損益=-12, 毛損益=-10, 交易成本=2, 出場原因='停損')
    base.update({'MFE(R)':1.1, '結果(R)':-1})
    return {**base, **change}


def test_review_night_session_gaps_and_pending_are_not_profit():
    win = trade(進場次數=2, 結案時間='2026-12-11T19:31:00+08:00', 毛損益=40, 模擬損益=38, 出場原因='停利')
    rows = [trade(), trade(資料缺口=True), trade(同步確認=False), win, trade(交易日='2026-12-11'),
            trade(狀態='訊號失效', 重複持倉隔離='abc'), trade(結案時間='2026-12-11T19:38:00+08:00')]
    r = review(rows, DAY)
    assert (r['count'],r['wins'],r['entered'],r['gaps'],r['pending'],r['isolated']) == (3,1,5,1,1,1)
    assert (r['net'],r['gross'],r['fees'],r['ratio']) == (14,20,6,10)
    assert (r['drawdown'],r['streak'],r['lost'],r['minutes']) == (24,2,2,5)
    assert {d['項目'] for d in r['details']} >= {'19:00','逆勢','首次','再次'}
    assert alignment(trade(方向='多頭')) == '順勢'
    assert alignment(trade(方向='空頭')) == '逆勢'
    assert alignment(trade(計畫來源='指數操作計畫')) == '未提供'
    assert alignment(trade(計畫來源='指數操作計畫', 短波共振=False)) == '短波未共振'


def test_review_expander_is_lazy_and_handles_empty_sample():
    app = AppTest.from_string("""
import streamlit as st
from daily_review import render_review
render_review(st, """ + repr([trade(),trade(交易日='2026-12-10',資料缺口=True)]) + """)
""").run()
    assert not app.exception and not app.selectbox
    app.session_state['daily_model_review'] = True
    app.run()
    assert not app.exception and app.selectbox and len(app.dataframe) == 1
    assert '-12.00' in app.markdown[0].value
    # AppTest does not send expander state with the selectbox widget event.
    app.session_state['daily_model_review'] = True
    app.selectbox[0].select('2026-12-10').run()
    assert not app.exception and not app.dataframe
    assert '尚無完整驗證' in app.caption[-1].value


def test_hot_reload_with_previous_model_module(monkeypatch):
    import model_tracking
    monkeypatch.delattr(model_tracking, 'verified_close')
    r = review([trade(), trade(同步確認=False), trade(資料缺口=True)], DAY)
    assert r['count'] == 1 and r['net'] == -12
