import ast
import numpy as np
import pandas as pd
from test_core_calculations import APP_PATH, load_app_symbols


def test_offline_mixed_rows_missing_points():
    source = APP_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source)
    loop = next(n for n in ast.walk(tree) if isinstance(n, ast.For) and
                ast.unparse(n.target) == '(i, row)' and 'ma5_val' in ast.unparse(n))
    frame = pd.DataFrame([{'收盤價':100, '漲跌幅':0, '_points':[{'tag':'多','val':98}]},
                          {'收盤價':90, '漲跌幅':0, '_ma5':np.nan},
                          {'收盤價':80, '漲跌幅':0, '_points':None}])
    symbols=load_app_symbols('price_change_amount', '_safe_number')
    symbols['df_display']=frame
    exec(compile(ast.Module(body=[loop],type_ignores=[]),str(APP_PATH),'exec'),symbols)
    assert frame.at[0,'5日線價差']==2
    assert pd.isna(frame.at[1,'5日線價差'])
    filter_points=load_app_symbols('filter_strategy_note_points','calculate_limits','get_tick_size')['filter_strategy_note_points']
    for points in (None,np.nan,[],[None]):
        assert filter_points(points,100)==[]


def test_prediction_name_highlight():
    check=load_app_symbols('has_trade_prediction_signal','parse_trade_plan_numbers')['has_trade_prediction_signal']
    for text in ('多｜進 100｜停 98｜目 104','觸價｜空｜進 100｜停 102｜目 96',
                 '多·已進場｜進 100｜停 98｜保 101｜目 104','多·停損｜進 100｜停 98｜目 104'):
        assert check(text)
    for text in (None,np.nan,'命中','昨高 100','等待｜進 100｜停 98｜目 104',
                 '行情待確認｜進 100｜停 98｜目 104','計畫待調整｜扣成本風報比不足'):
        assert not check(text)
    for prefix in ('多·突破·待進場', '距進 0.5｜多·待進場', '缺量｜空·區間·待進場2次'):
        assert check(prefix + '｜進 100｜目 104｜停 98')
    for prefix in ('多·觀望·沿用', '空·已出場', '取消進場', '多·開盤參考·候選'):
        assert not check(prefix + '｜進 100｜目 104｜停 98')


def test_model_highlight_in_all_rooms():
    from types import SimpleNamespace
    from model_tracking import trade_display
    ns = load_app_symbols('apply_model_protection', 'parse_trade_plan_numbers', 'has_trade_prediction_signal')
    records = {}
    ns.update(st=SimpleNamespace(session_state={'sj_logged_in': True}, caption=lambda *a, **kw: None),
              trade_display=trade_display, fmt_price=str, get_app_secret=lambda key: '',
              get_futures_trading_date=lambda day: day,
              get_model_tracker=lambda url: SimpleNamespace(protection_plans=lambda *a: records))
    check = ns['has_trade_prediction_signal']
    for stock, room in ((True, 'stock'), (True, 'stock_independent'), (False, 'futures'), (False, 'futures_independent')):
        column = '進出場預判' if stock else '進出場點位'
        rows = []
        for i, (state, entered, gap, retained) in enumerate([
            ('等待進場', False, False, False), ('模擬持倉', True, True, True),
            ('已平倉', True, False, False), ('訊號失效', False, False, False),
            ('等待進場', False, False, True), ('等待進場', False, True, False),
        ]):
            records[str(i)] = {'狀態': state, '模擬進場價': 100 if entered else None, '資料缺口': gap,
                               '進場價': 100, '停損價': 98, '目標價': 104, '方向': '偏多', '策略情境': '突破'}
            rows.append({'代號': str(i), '契約鍵': str(i), column: '觀望', '_預判僅追蹤': retained})
        frame = pd.DataFrame(rows)
        ns['apply_model_protection'](frame, stock, '當沖', room)
        assert [check('不同摘要', row) for _, row in frame.iterrows()] == [True, True, False, False, False, False]
    assert not check('進 100｜目 104｜停 98', {'_預判階段': 'plan', '資料狀態': '🔴 資料過期'})
    assert check('已進場⚠', {'_預判階段': 'holding', '資料狀態': '🔴 資料過期'})
    for state in ('✅ 已觸發', '🟡 接近觸發', '⚪ 等待'):
        assert check('摘要', {'進出場點位': '摘要', '訊號狀態': state})
    for state in ('⚪ 等待分 K', '⛔ 已過目標', '⚪ 開盤參考·候選'):
        assert not check('進 100｜目 104｜停 98', {'訊號狀態': state})


def test_stock_and_futures_styler_signal_and_limit_priority():
    tree=ast.parse(APP_PATH.read_text(encoding='utf-8'))
    symbols=load_app_symbols('has_trade_prediction_signal','parse_trade_plan_numbers','_safe_number')
    symbols['strategy_row_limit_state']=lambda row,stock=True: row.get('_limit','')
    for name,column in [('style_tab1_df','進出場預判'),('style_futures_row','進出場點位')]:
        function=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name==name)
        exec(compile(ast.Module(body=[function],type_ignores=[]),str(APP_PATH),'exec'),symbols)
        frame=pd.DataFrame([{'名稱':'備援股票','狀態':'命中',column:'等待'},
                            {'名稱':'訊號股票',column:'多·已進場｜進 100｜停 98｜目 104'},
                            {'名稱':'漲停股票',column:'多｜進 100｜停 98｜目 104','_limit':'up'},
                            {'名稱':'計畫',column:'缺量｜多·突破·待進場','_預判階段':'plan'},
                            {'名稱':'參考',column:'進 100｜目 104｜停 98','_預判階段':'reference'},
                            {'名稱':'跌停',column:'已進場','_預判階段':'holding','_limit':'down'}]).fillna('')
        display=frame[['名稱']]
        styled=display.style.apply(symbols[name],axis=1,source_frame=frame)
        styled._compute()
        assert ('background-color','#ffeb3b') not in styled.ctx.get((0,0),[])
        assert ('background-color','#ffeb3b') in styled.ctx[(1,0)]
        assert ('background-color','#ff4b4b') in styled.ctx[(2,0)]
        assert ('background-color','#ffeb3b') in styled.ctx[(3,0)]
        assert ('background-color','#ffeb3b') not in styled.ctx.get((4,0),[])
        assert ('background-color','#00e676') in styled.ctx[(5,0)]
