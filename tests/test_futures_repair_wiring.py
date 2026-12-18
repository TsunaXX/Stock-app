from collections import deque
from datetime import datetime
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd

from test_core_calculations import load_app_symbols


def test_futures_stream_records_only_exact_trade_backfill_anchors():
    ns = load_app_symbols('_stream_payload', '_stream_datetime', '_stream_number')
    shapes = {'TMFA7': 'FUT', 'TXFR1': 'FUT', 'TXO24000A7': 'OPT', 'TXFB7': 'FUT'}
    state = {'lock': RLock(), 'quotes': {}, 'aliases': {},
             'subscriptions': {code: {'contract': SimpleNamespace(code=code, security_type=kind)}
                               for code, kind in shapes.items()},
             'model_tick_buffers': {code: deque() for code in shapes}}
    ns['_stream_state'] = lambda _: state
    api = object()
    for code in shapes:
        payload = SimpleNamespace(code=code, close=23000, datetime=datetime(2026,12,18,9,0),
                                  volume=0 if code == 'TXFB7' else 2, total_volume=1200, simtrade=False)
        ns['_stream_payload'](api, payload, 'FOP')
    evidence = {code: buffer[0] for code, buffer in state['model_tick_buffers'].items()}
    assert evidence['TMFA7']['歷史逐筆契約'] == 'TMFA7'
    assert evidence['TMFA7']['期貨成交量'] == (2,1200)
    assert evidence['TMFA7']['微台成交量'] == (2,1200)
    assert all('期貨成交量' not in evidence[code] for code in ('TXFR1','TXO24000A7','TXFB7'))


def test_futures_repair_uses_single_trading_date_across_midnight():
    ns = load_app_symbols('fetch_futures_repair_ticks','get_futures_trading_date','schedule_stock_gap_repair')
    state = {'lock':RLock(),'subscriptions':{}}
    ns.update(SimpleNamespace=SimpleNamespace, _stream_state=lambda _:state, is_market_closed_func=lambda d: d.weekday() >= 5,
              sj=SimpleNamespace(constant=SimpleNamespace(TicksQueryType=SimpleNamespace(RangeTime='range'))))
    contract = SimpleNamespace(code='TMFA7', security_type=SimpleNamespace(value='FUT'))
    api = SimpleNamespace(contracts=SimpleNamespace(get=Mock(return_value=contract)),
                          ticks=Mock(side_effect=[SimpleNamespace(ts=[1],close=[100],volume=[2]),
                                                  SimpleNamespace(ts=[2],close=[101],volume=[3])]))
    tracker = SimpleNamespace(schedule_futures_gap_repair=Mock())
    ns['schedule_stock_gap_repair'](tracker,api,futures=True)
    fetch=tracker.schedule_futures_gap_repair.call_args.args[0]
    start=pd.Timestamp('2026-12-17 23:58:52.400+08:00')
    end=pd.Timestamp('2026-12-18 00:08:04.310+08:00')
    rows=fetch('TMFA7',start,end)
    assert rows.ts == [1,2] and rows.volume == [2,3]
    assert [(c.kwargs['date'],c.kwargs['time_start'],c.kwargs['time_end']) for c in api.ticks.call_args_list] == [
        ('2026-12-18','23:58:52','23:59:59'), ('2026-12-18','00:00:00','00:08:05')]
    assert fetch('TMFR1',start,end) is None
    assert fetch('TXFA7',start,end) is None  # Lookup returned a different physical contract.
    assert api.ticks.call_count == 2
