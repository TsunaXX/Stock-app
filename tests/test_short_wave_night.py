import pytest
import short_wave_v4 as wave
from model_tracking import advance, new_trade
from test_short_wave_v4 import at, draft, step
from test_core_calculations import load_app_symbols


def pending(sign=1,aligned=True):
    spec = draft(sign,aligned)
    spec['策略版本'] = 'V1.2-test-短波鎖定5'
    return new_trade(spec)


@pytest.mark.parametrize('sign',[1,-1])
def test_next_print_required_and_net_floor(sign):
    first = step(pending(sign),1,40000+sign)
    assert not first.get('提醒觸發時間') and first['狀態']=='等待進場'
    dropped = step(first,2,40000)
    assert not step(dropped,3,40000+sign*2).get('進場時間')
    assert not step(first,7,40000+sign*2).get('進場時間')
    assert not step(first,2,40000+sign*30).get('進場時間')
    held = step(first,2,40000+sign*2)
    assert held['提醒觸發時間']==held['進場時間']
    fill=held['模擬進場價']
    held=step(held,3,fill+sign*50)
    assert held.get('保利價') is None
    held=step(held,4,fill+sign*51)
    floor=held['保利價']
    assert sign*(floor-fill)>0 and held['保利狀態']=='保利中'
    out=step(held,5,floor)
    assert out['出場原因']=='保利' and out['模擬損益']>0
    raised=step(held,5,fill+sign*105)
    assert sign*(raised['保利價']-floor)>0
    gap=step(held,6,fill-sign*130)
    assert gap['出場原因']=='停損' and gap['模擬損益']<0


def test_retest_and_interruption():
    row=pending(1,False)
    for sec,delta in enumerate([1,2,0,1],1):
        row=step(row,sec,40000+delta)
        assert not row.get('進場時間')
    assert step(row,5,40002)['進場時間']
    assert not step(row,5,40002,暫停記錄新交易=True).get('進場時間')
    interrupted = advance(row,dict(來源時間=at(5),交易日=at(0)[:10],價格=40002,有效=False))
    assert not interrupted.get('進場時間') and interrupted['資料缺口']


def test_night_version_only_for_new_micro_plans():
    prepare=load_app_symbols('prepare_short_wave_spec','_safe_number')['prepare_short_wave_spec']
    snap=dict(fresh=True,live_price=40000,live_snapshot={'contract_code':'TMFJ6'},
              short_wave_direction='偏多',short_wave={'ema_fast':40000})
    plan=dict(計畫類型='短波5分K',進場許可=True,進場價=40000,停損價=39990,目標價=40020,策略版本='V1.2')
    for clock,version in [('14:59',4),('15:00',5),('04:59',5),('05:00',4),('09:30',4)]:
        snap['decision_time']='2026-12-14T'+clock+':00+08:00'
        assert prepare([plan],[],snap,{},True)['策略版本'].endswith('短波鎖定'+str(version))
    snap['decision_time']='2026-12-14T21:00:00+08:00'
    old=new_trade(draft())
    assert prepare([plan],[old],snap,{},True)['策略版本']==old['策略版本']


def test_night_failed_breakouts_cool_down():
    end='2026-12-14T21:00:00+08:00'
    history=wave.streak([dict(結案時間=end,狀態='已平倉',出場原因=r) for r in ['突破失敗','升破EMA5','停損']])
    assert wave.cooldown(history,'2026-12-14T21:04:00+08:00',{})
    assert not wave.cooldown(history,'2026-12-14T21:05:01+08:00',dict(短波共振=True,短波完成K='2026-12-14T21:05:00+08:00'))
    assert not wave.cooldown(history,'2026-12-15T09:05:01+08:00',{})


@pytest.mark.parametrize('sign', [1, -1])
def test_night_does_not_publish_already_invalid_levels(sign):
    prepare = load_app_symbols('prepare_short_wave_spec', '_safe_number')['prepare_short_wave_spec']
    direction = '偏多' if sign == 1 else '偏空'
    snap = dict(fresh=True, live_snapshot={'contract_code': 'TMFL6'},
                short_wave_direction=direction, short_wave={'ema_fast': 37243},
                decision_time='2026-12-14T22:05:21+08:00')
    plan = dict(計畫類型='短波5分K', 方向=direction, 進場許可=True, 進場價=37242,
                停損價=37242-sign*22, 目標價=37242+sign*124, 策略版本='V1.2')
    for offset, reason in [(-53, '停損'), (-22, '停損'), (124, '目標'), (125, '目標')]:
        snap['live_price'] = 37242 + sign * offset
        assert prepare([plan], [], snap, {}, True) is None
        assert reason in snap['short_wave_permission']
        held = dict(plan, 代碼='TMFL6', 短波鎖定=True, 模擬進場價=37242)
        assert not prepare([plan], [held], snap, {}, True)['新訊號']
    snap['live_price'] = 37242 - sign * 21
    assert prepare([plan], [], snap, {}, True)['策略版本'].endswith('短波鎖定5')
    snap.update(live_price=37242-sign*53, decision_time='2026-12-14T10:05:21+08:00')
    assert prepare([plan], [], snap, {}, True)['策略版本'].endswith('短波鎖定4')


def test_watchdog_preserves_held_market_clock_and_real_gaps(tmp_path):
    from model_tracking import ModelTracker, verified_close

    tracker = ModelTracker(tmp_path / 'clock.sqlite', start=False)
    held = step(step(pending(), 1, 40001), 2, 40002)
    with tracker.write_db() as db:
        tracker.store(db, held)
    tracker.mark_gaps()
    interrupted = tracker.records()[0]
    assert interrupted['狀態'] == '監控中斷' and interrupted['資料缺口']
    assert interrupted['來源時間'] == at(2)
    assert interrupted['事件'][-1]['時間'] != at(2)
    # Later sequence numbers with genuinely earlier timestamps must still fail.
    late = step(interrupted, 1.5, 39800)
    assert '成交時間倒序；觸價先後未確認' in late['資料缺口原因']
    assert not late.get('結案時間')
    # Buffered prices after the last print must be processed in order, even
    # when both were received before the watchdog reported the interruption.
    ticks = [dict(來源時間=at(sec), 交易日=at(0)[:10], 有效=True, 串流識別='stream',
                  序號=sec, 價格=price) for sec, price in [(3, 39900), (4, 40301)]]
    tracker.process([], {'期貨|' + held['商品鍵']: {**ticks[-1], '成交證據': ticks}})
    closed = tracker.records()[0]
    assert closed['出場原因'] == '停損' and closed['結案時間'] == at(3)
    assert closed['模擬損益'] < 0 and closed['資料缺口']
    assert not verified_close(dict(closed, 同步確認=True))
    assert not tracker.health.get('時間倒序筆數')


@pytest.mark.parametrize('count', [1, 2, 3])
def test_night_stop_30_seconds_and_structure(count):
    history = dict(stops=count, last_stop='2026-12-15T23:59:40+08:00')
    aligned = dict(短波完成K='2026-12-16T00:00:00+08:00', 短波共振=True)
    assert wave.cooldown(history, '2026-12-16T00:00:09+08:00', aligned) == '停損冷卻 30 秒'
    assert not wave.cooldown(history, '2026-12-16T00:00:10+08:00', aligned)
    assert bool(wave.cooldown(history, '2026-12-16T00:00:10+08:00', {})) == (count == 3)


def test_shared_index_monitor_expiry_and_pending_cursor(tmp_path, monkeypatch):
    from model_tracking import ModelTracker
    path = tmp_path / 'shared.sqlite'
    writer = ModelTracker(path, start=False)
    observer = ModelTracker(path, start=False)
    row = pending()
    with writer.write_db() as db:
        writer.store(db, row)
    quote = dict(來源時間=at(1), 交易日=at(0)[:10], 有效=True, 串流識別='stream',
                 序號=1, 價格=39999, 進場許可=True, 更新秒數=2, 短波許可計畫ID=row['原始計畫ID'])
    key = '期貨|' + row['商品鍵']
    clock = [1000]
    monkeypatch.setattr('model_tracking.time.time', lambda: clock[0])
    writer.process([], {key: dict(quote, 成交證據=[quote])})
    for peer in [observer, ModelTracker(path, start=False)]:
        peer.mark_gaps()
        current = peer.records()[0]
        assert current['狀態'] == '等待進場' and not current['資料缺口']
    clock[0] += 25
    second = dict(quote, 來源時間=at(2), 序號=2)
    writer.process([], {key: dict(second, 成交證據=[second])})
    clock[0] += 29
    observer.mark_gaps()
    assert not observer.records()[0]['資料缺口']
    clock[0] += 2
    observer.mark_gaps()
    gap = observer.records()[0]
    assert gap['資料缺口'] and gap['狀態'] == '監控中斷'
    assert gap['來源時間'] == at(2)
    assert '監控逾時' in str(gap['資料缺口原因']) and '頁面離開' not in str(gap['資料缺口原因'])


@pytest.mark.parametrize('direction', ['偏多', '偏空'])
def test_night_reversal_after_three_losses_in_neutral_hour(direction):
    ns = load_app_symbols('prepare_short_wave_spec', 'short_wave_reversal',
                          'SHORT_WAVE_REVERSAL_ATR', '_safe_number')
    history = wave.streak([dict(結案時間='2026-12-15T19:31:24+08:00', 狀態='已平倉', 出場原因=r)
                           for r in ('突破失敗', '突破失敗', '停損')])
    sign = 1 if direction == '偏多' else -1
    day = '2026-12-16'
    cursors = {'_short_wave_direction': dict(history, contract='TMFL6', day=day,
                                            direction='偏空' if sign > 0 else '偏多')}
    plan = dict(計畫類型='短波5分K', 方向=direction, 進場許可=True, 進場價=36000,
                停損價=36000-sign*30, 目標價=36000+sign*80, 策略版本='V1.2')
    snap = dict(decision_time='2026-12-15T19:35:02+08:00', short_wave_trading_day=day,
                live_snapshot={'contract_code':'TMFL6'}, fresh=True, live_price=36000+sign*5,
                short_wave_direction=direction, hourly={'direction':'盤整'},
                short_wave=dict(ema_fast=36000, ema_slow=36000-sign, atr=20, previous_high=36004,
                                previous_low=35996, completed_bar_end='2026-12-15T19:30:00+08:00'),
                intraday_state=dict(is_up_bar=sign>0, is_down_bar=sign<0))

    def publish():
        return ns['prepare_short_wave_spec']([plan], [], snap, cursors, True)

    assert publish() is None and '新 5 分' in snap['short_wave_permission']
    snap['short_wave']['completed_bar_end'] = '2026-12-15T19:35:00+08:00'
    spec = publish()
    assert spec['短波雙週期同向'] and not spec['短波共振'] and '-r2-' in spec['策略版本']
    assert not wave.cooldown(history, snap['decision_time'], spec)
    snap['hourly'] = None
    assert publish() is None and '完整 60' in snap['short_wave_permission']
    snap['hourly'] = {'direction': '偏空' if sign>0 else '偏多'}
    assert publish() is None and '逆向' in snap['short_wave_permission']
    snap['hourly'] = {'direction':'盤整'}
    snap['live_price'] = 36000
    assert publish() is None and '反向突破' in snap['short_wave_permission']
    snap['intraday_state'] = {}
    assert publish() is None and '15 分' in snap['short_wave_permission']


@pytest.mark.parametrize('sign', [1, -1])
def test_ig3_session_parity(sign):
    from datetime import datetime, timedelta
    import index_policy
    ns = load_app_symbols('prepare_short_wave_spec', '_safe_number', 'index_plan_protection_card', 'model_protection_text')
    prepare = ns['prepare_short_wave_spec']
    direction = '偏多' if sign == 1 else '偏空'
    cfg = dict(index_policy.current(), revision=3, night_start_r=0.75, night_trail_r=0.55)
    versions = set()
    for hour in (10, 19, 2):
        now = datetime.fromisoformat(f'2026-12-18T{hour:02}:05:00+08:00')
        def time_at(s):
            return (now + timedelta(seconds=s)).isoformat()
        plan = dict(draft(sign), 進場許可=True, 策略版本='V1.2-'+cfg['tag'],
                    計畫發布時間=time_at(0), 來源時間=time_at(0), 條件快照={})
        snap = dict(fresh=True, live_price=40000, live_snapshot={'contract_code':plan['代碼']},
                    decision_time=time_at(0), short_wave_direction=direction, short_wave_trading_day=plan['交易日'],
                    hourly={'direction':direction}, intraday_state=dict(is_up_bar=sign>0, is_down_bar=sign<0),
                    short_wave=dict(ema_fast=40000, ema_slow=40000-sign, completed_bar_end=time_at(0)))
        index_policy.attach([plan], snap, cfg)
        for count in (1, 2, 3):
            prev = dict(contract=plan['代碼'], day=plan['交易日'], direction=direction,
                        stops=count, last_stop=time_at(-29))
            cursors = {'_short_wave_direction':prev}
            assert prepare([plan], [], snap, cursors, True) is None
            assert snap['short_wave_permission'] == '停損冷卻 30 秒'
            prev['last_stop'] = time_at(-30)
            spec = prepare([plan], [], snap, cursors, True)
            assert not wave.cooldown(prev, time_at(0), spec)
        versions.add(spec['策略版本'])
        assert wave.night(spec)
        assert prepare([plan], [], dict(snap, live_price=plan['目標價']), {}, True) is None
        row = new_trade(spec)
        for i, distance in enumerate([1, 2, 78, 80], 1):
            row = advance(row, dict(來源時間=time_at(i), 交易日=plan['交易日'], 有效=True,
                價格=40000+sign*distance, 串流識別='tmf', 序號=i, 進場許可=True,
                短波共振=True, 短波許可計畫ID=row['原始計畫ID']))
            if i == 1:
                assert not row.get('進場時間')
            elif i == 2:
                assert row['進場時間'] == time_at(2)
                assert '0.75R' in ns['index_plan_protection_card'](row)['detail']
            elif i == 3:
                assert not row.get('保利價')
            else:
                assert sign*(row['保利價']-row['模擬進場價']) > 0
    assert len(versions) == 1
