"""Bounded REST polling radar. No orders, no fabricated data, no AI price targets."""
from datetime import datetime, timedelta, time
from math import isfinite
from statistics import mean
import logging
import os
from sqlalchemy import select, text, func
from sqlalchemy.dialects.postgresql import insert
from app.core.timeutil import now_kst, KST
from app.db.models import DataLicense, Stock, RadarBar, RadarSignal, RadarResult, Theme, ThemeStock, MarketCalendar, StockPriceDaily
from app.services.radar_rotation import rotation
from app.services.radar_math import detect, outcome, VERSION, HORIZONS
from app.services.prediction_math import episodes
from app.services.provider_runtime import build_provider, provider_enabled
from app.core.config import get_settings
from app.db.session import _factory

DS='kis/domestic_quotes'
log=logging.getLogger(__name__)

def permitted(db):
    r=db.scalar(select(DataLicense).where(DataLicense.provider_code=='kis',DataLicense.dataset=='domestic_quotes'))
    return bool(r and all(getattr(r,k)=='allowed' for k in ('personal_use','processing','long_term_storage')))


def normalize(rows, now):
    result={}
    for r in rows:
        try:
            at=datetime.strptime(r['stck_bsop_date']+r['stck_cntg_hour'],'%Y%m%d%H%M%S').replace(tzinfo=KST,second=0)
            if at.date()!=now.date() or not time(9)<=at.time()<time(15,30) or at+timedelta(minutes=1)>now:
                continue
            b=dict(zip(('open','high','low','close','volume'),[float(r[k]) for k in ('stck_oprc','stck_hgpr','stck_lwpr','stck_prpr','cntg_vol')]))
            if not all(isfinite(v) for v in b.values()) or min(b[k] for k in ('open','high','low','close'))<=0 or b['volume']<0 or b['high']<max(b['open'],b['close']) or b['low']>min(b['open'],b['close']):
                continue
            result[at]={'at':at,**b}
        except (KeyError,TypeError,ValueError):
            continue
    return list(result.values())


def as_bar(r):
    return {k:getattr(r,k) for k in ('at','open','high','low','close','volume')}


def scan_stock(db, stock, rows, now, requested_at=None):
    for b in normalize(rows,requested_at or now):
        db.execute(insert(RadarBar).values(stock_id=stock.id,collected_at=now,**b).on_conflict_do_nothing())
    start=now.replace(hour=9,minute=0,second=0,microsecond=0)
    bars=list(db.scalars(select(RadarBar).where(RadarBar.stock_id==stock.id,RadarBar.at>=start).order_by(RadarBar.at)))
    if not bars or now-bars[-1].at>timedelta(minutes=3):
        return
    last=bars[-1].at.astimezone(KST)
    old=list(db.scalars(select(RadarBar).where(RadarBar.stock_id==stock.id,RadarBar.at>=start-timedelta(days=30),RadarBar.at<start)))
    groups={}
    for b in old:
        t=b.at.astimezone(KST)
        if last.hour*60+last.minute-4<=t.hour*60+t.minute<=last.hour*60+last.minute:
            groups.setdefault(t.date(),[]).append(b.volume)
    f=detect([as_bar(b) for b in bars],[sum(v) for v in groups.values() if len(v)==5])
    if now.time()>=time(15,30) or f is None:
        return
    from app.services.prediction import config
    from app.services.prediction_math import weighted
    cfg=config(db)
    if cfg['version']!='radar-1.0':
        f['score']=weighted(f['components'],cfg['weights'],f['relative_volume'])
        f['execution_config']=cfg
    if f['score']<cfg['threshold']: return
    # Record at actual detection time; evaluation enters at next complete minute, not historical close.
    at=now.replace(second=0,microsecond=0)
    # 점수가 기준 이상인 동안 매분 새 신호를 쌓지 않는다(같은 상승 구간 중복 평가 방지).
    from app.services.prediction_math import EPISODE_MINUTES
    if db.scalar(select(RadarSignal.id).where(RadarSignal.stock_id==stock.id,RadarSignal.version==cfg['version'],RadarSignal.at>at-timedelta(minutes=EPISODE_MINUTES),RadarSignal.at<=at).limit(1)) is not None:
        return
    db.execute(insert(RadarSignal).values(stock_id=stock.id,at=at,created_at=now,version=cfg['version'],score=f['score'],features={**f,'bar_at':last.isoformat()}).on_conflict_do_nothing())


def evaluate(db, now, cost=25.0):
    signals=db.scalars(select(RadarSignal).where(RadarSignal.at>=now-timedelta(days=2))).all()
    for s in signals:
        entry_at=s.at+timedelta(minutes=1)
        for h in HORIZONS:
            end=entry_at+timedelta(minutes=h-1)
            if now<end+timedelta(minutes=3) or db.get(RadarResult,(s.id,h)) is not None:
                continue
            status='missing'; net=None; ep=None; xp=None
            if end.astimezone(KST).time()>=time(15,30) or end.astimezone(KST).date()!=s.at.astimezone(KST).date():
                status='outside_session'
            else:
                a=db.get(RadarBar,(s.stock_id,entry_at)); b=db.get(RadarBar,(s.stock_id,end))
                if a and b and a.volume>0 and b.volume>0:
                    ep=a.open; xp=b.close; cfg=s.features.get('execution_config'); net=outcome(ep,xp,cost)
                    if cfg:
                        from app.services.prediction_math import net as execution_net
                        net=execution_net(ep,xp,cfg['cost'],cfg['slip'])
                    status='evaluated'
                elif now<end+timedelta(minutes=35):
                    continue
            db.execute(insert(RadarResult).values(signal_id=s.id,horizon=h,status=status,net_return=net,entry_price=ep,exit_price=xp,cost_bps=s.features.get('execution_config',{}).get('cost',cost),evaluated_at=now).on_conflict_do_nothing())


def universe(db, now):
    """Manual watchlist plus opt-in prior-session liquidity discovery; bounded REST universe."""
    auto=os.getenv('RADAR_AUTO_DISCOVERY','false').lower()=='true'
    limit=max(1,min(100,int(os.getenv('RADAR_MAX_CODES','30' if auto else '100'))))
    manual=list(dict.fromkeys(x.strip() for x in os.getenv('RADAR_CODES','').split(',') if x.strip()))[:limit]
    eligible=(Stock.status=='listed',Stock.security_type=='stock',Stock.is_suspended.is_not(True),Stock.is_administrative.is_not(True),Stock.market.in_(['KOSPI','KOSDAQ']))
    stocks=list(db.scalars(select(Stock).where(*eligible,Stock.short_code.in_(manual)).order_by(Stock.id)))
    if not auto or len(stocks)>=limit:
        return stocks[:limit]
    # 전 종목 일봉은 공공데이터(원주가)로 수집한다. KIS 일봉은 지정 종목만 있어 자동 선정 기준으로 쓸 수 없다.
    # 공공데이터는 다음 영업일 오후에 갱신되므로 '오늘 이전 가장 최근 저장일'을 쓴다.
    day=db.scalar(select(func.max(StockPriceDaily.trade_date)).where(StockPriceDaily.provider_code=='public_data',StockPriceDaily.adjusted.is_(False),StockPriceDaily.trade_date<now.date()))
    if day is None: return stocks
    ids=[x.id for x in stocks]
    candidates=db.scalars(select(Stock).join(StockPriceDaily,StockPriceDaily.stock_id==Stock.id).where(*eligible,StockPriceDaily.trade_date==day,StockPriceDaily.provider_code=='public_data',StockPriceDaily.adjusted.is_(False),StockPriceDaily.trading_value>0,Stock.id.not_in(ids)).order_by(StockPriceDaily.trading_value.desc(),Stock.id).limit(limit-len(stocks))).all()
    return stocks+list(candidates)


def rotation_dashboard(db, now):
    stocks=universe(db,now); ids=[x.id for x in stocks]; codes={x.id:x.short_code for x in stocks}
    # fixed common completed minute, allow collection lag, never compare asynchronous latest bars
    anchor=now.replace(second=0,microsecond=0)-timedelta(minutes=3)
    result={'anchor':anchor.isoformat(),'comparable_count':0,'leaders':[],'rotation':[],'universe_count':len(ids)}
    if not time(9,15)<=anchor.time()<time(15,30): return result
    calendar=db.get(MarketCalendar,(now.date(),'KRX'))
    if not calendar or not calendar.is_open: return result
    series={}
    for b in db.scalars(select(RadarBar).where(RadarBar.stock_id.in_(ids),RadarBar.at>=anchor-timedelta(minutes=15),RadarBar.at<=anchor)):
        series.setdefault(codes[b.stock_id],[]).append(as_bar(b))
    memberships={}
    for t,link in db.execute(select(Theme,ThemeStock).join(ThemeStock,Theme.id==ThemeStock.theme_id).where(Theme.status=='active',ThemeStock.status=='active',ThemeStock.relation_type.in_(['direct','indirect']),((ThemeStock.valid_until==None)|(ThemeStock.valid_until>=now.date())))):
        if link.stock_id in codes: memberships.setdefault(t.name,set()).add(codes[link.stock_id])
    result.update(rotation(series,memberships,anchor))
    names={x.short_code:x.name for x in stocks}
    for row in result['leaders']: row['name']=names[row['code']]
    # Internal identifier map for point-in-time evaluation. Not returned publicly.
    result['_stock_ids']={x.short_code:x.id for x in stocks}
    return result


def cycle():
    now=now_kst(); sf=_factory()
    status={'state':'idle','reason':'장 시간 아님'}
    with sf() as db:
        if not permitted(db):
            return {'state':'skipped','reason':'KIS 국내 시세(kis/domestic_quotes) 이용 권한 미허용'}
        if not provider_enabled(db,'kis'):
            return {'state':'skipped','reason':'KIS 제공처 비활성 또는 키 미설정'}
        if not db.scalar(text('SELECT pg_try_advisory_xact_lock(710016)')):
            return {'state':'idle','reason':'다른 레이더 실행 중'}
        calendar=db.get(MarketCalendar,(now.date(),'KRX'))
        in_hours=now.weekday()<5 and time(9)<=now.time()<time(15,35)
        if in_hours and calendar is None:
            status={'state':'skipped','reason':'오늘 거래일 달력 없음(kis.holidays 작업 필요)'}
        elif in_hours and not calendar.is_open:
            status={'state':'idle','reason':'휴장일'}
        if calendar and calendar.is_open and in_hours:
            provider=build_provider('kis',get_settings(),sf,archive=False)
            stocks=universe(db,now); failed=0
            try:
                for stock in stocks:
                    try:
                        with db.begin_nested():
                            current=now_kst()
                            rows=provider.get_intraday_minutes(stock.short_code,min(current.strftime('%H%M%S'),'153000'))
                            scan_stock(db,stock,rows,now_kst(),current)
                    except Exception as e:
                        failed+=1
                        log.warning('radar collection failed %s: %s',stock.short_code,type(e).__name__)
            finally:
                provider.client.close()
            if not stocks:
                status={'state':'skipped','reason':universe_reason(db,now)}
            elif failed==len(stocks):
                status={'state':'error','reason':f'관찰 종목 {len(stocks)}개 분봉 조회 모두 실패','detail':{'universe':len(stocks)}}
            else:
                status={'state':'ok','detail':{'universe':len(stocks),'failed':failed}}
        from app.services.prediction import record_rotation
        current=now_kst()
        if time(9,18)<=current.time()<time(15,30):
            record_rotation(db,current,rotation_dashboard(db,current))
        evaluate(db,now_kst(),float(os.getenv('RADAR_COST_BPS','25')))
        db.commit()
    return status


def universe_reason(db, now):
    """관찰 종목이 0개인 이유(관리자 운영 상태 화면용)."""
    auto=os.getenv('RADAR_AUTO_DISCOVERY','false').lower()=='true'
    manual=[x for x in os.getenv('RADAR_CODES','').split(',') if x.strip()]
    if not manual and not auto:
        return 'RADAR_CODES 비어 있고 RADAR_AUTO_DISCOVERY=false'
    if not db.scalar(select(func.count()).select_from(Stock).where(Stock.security_type=='stock')):
        return '종목 유형(주권)이 없음 — kis.master_sync 필요'
    if auto and not db.scalar(select(func.max(StockPriceDaily.trade_date)).where(StockPriceDaily.provider_code=='public_data',StockPriceDaily.trade_date<now.date())):
        return '자동 선정에 쓸 전일 공공데이터 시세 없음'
    return '지정한 종목이 관찰 조건(상장·주권·정지/관리 아님·코스피/코스닥)에 맞지 않음'


def in_session(db, now):
    """정규장(09:00~15:30) 중인 거래일인가."""
    calendar=db.get(MarketCalendar,(now.date(),'KRX'))
    return bool(calendar and calendar.is_open and time(9)<=now.time()<time(15,30))


def last_session(db, now):
    """장외 시간에 보여줄 마지막 거래 세션: (세션 날짜, 마지막 분봉 시각) 또는 None."""
    last=db.scalar(select(func.max(RadarBar.at)).where(RadarBar.at<=now))
    if last is None: return None
    last=last.astimezone(KST)
    return last.date(),last


def dashboard(db, now=None):
    from app.services.prediction import config
    version=config(db)['version']
    now=now or now_kst()
    # 장중에는 최근 10분, 장 마감 뒤·장 시작 전·휴장일에는 마지막 거래 세션 하루치를 보여준다(빈 화면 대신 마지막 데이터).
    mode='live'; since=now-timedelta(minutes=10); until=now; session_date=now.date(); ref=now
    if not in_session(db,now):
        last=last_session(db,now)
        if last:
            mode='last_session'; session_date,last_bar=last
            since=datetime.combine(session_date,time(9),KST); until=datetime.combine(session_date,time(15,30),KST)
            # 순환 비교는 연속 매매 마지막 분(15:19)까지만 쓴다. 15:20 이후는 종가 단일가라 분봉 거래가 없다.
            ref=min(last_bar,datetime.combine(session_date,time(15,19),KST))+timedelta(minutes=3)
    rows=db.execute(select(RadarSignal,Stock).join(Stock,Stock.id==RadarSignal.stock_id).where(RadarSignal.at>=since,RadarSignal.at<=until,RadarSignal.version==version).order_by(RadarSignal.score.desc(),RadarSignal.at.desc()).limit(1000)).all()
    items=[]; seen=set()
    for s,stock in rows:
        if stock.id in seen: continue
        seen.add(stock.id)
        items.append({'code':stock.short_code,'name':stock.name,'at':s.at.isoformat(),'score':s.score,'features':s.features})
    # Theme breadth among detected candidates only; not market-wide fund flow.
    themes={}
    for t,link in db.execute(select(Theme,ThemeStock).join(ThemeStock,Theme.id==ThemeStock.theme_id).where(Theme.status=='active',ThemeStock.status=='active',ThemeStock.stock_id.in_(seen),ThemeStock.relation_type.in_(['direct','indirect']),((ThemeStock.valid_until==None)|(ThemeStock.valid_until>=now.date())))):
        themes.setdefault(t.name,set()).add(link.stock_id)
    stats=[]
    for h in HORIZONS:
        values=db.execute(select(RadarSignal.stock_id,RadarSignal.at,RadarResult.status,RadarResult.net_return).join(RadarSignal).where(RadarResult.horizon==h,RadarSignal.version==version,RadarSignal.at>=now-timedelta(days=30))).all()
        values=[(st,n) for _,_,st,n in episodes(values,key=lambda r:r[0],at=lambda r:r[1])]
        nets=[n for st,n in values if st=='evaluated' and n is not None]
        stats.append({'horizon':h,'evaluated':len(nets),'excluded':len(values)-len(nets),'win_rate':round(100*sum(n>0 for n in nets)/len(nets),2) if nets else None,'mean_return':round(mean(nets),4) if nets else None})
    discovery=rotation_dashboard(db,ref); discovery.pop('_stock_ids',None)
    for r in discovery['rotation']: r.pop('observed_codes',None)
    latest=db.scalar(select(func.max(RadarBar.collected_at)))
    return {'as_of':now.isoformat(),'mode':mode,'session_date':session_date.isoformat(),'window':{'from':since.isoformat(),'to':min(until,now).isoformat()},'last_collection':latest.isoformat() if latest else None,'version':version,'items':items[:30],'themes':[{'name':k,'count':len(v)} for k,v in sorted(themes.items(),key=lambda kv:-len(kv[1]))][:15],'stats':stats,'configured_count':len(universe(db,now)), 'discovery':discovery}
