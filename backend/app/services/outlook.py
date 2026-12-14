"""Prospective snapshots based on completed daily bars and observed public disclosure metadata."""
from collections import defaultdict
from datetime import datetime, timedelta, time
import re
from sqlalchemy import select, func
from sqlalchemy.dialects.postgresql import insert
from app.core.timeutil import now_kst
from app.db.models import (Stock, StockPriceDaily, MarketCalendar, DataLicense, Theme, ThemeStock,
                           CompanyRelationship, OutlookSnapshot, OutlookDisclosure, OutlookNews, AiStory, AiJob)
from app.services.outlook_math import swing, groups, event_kind, impact_checks, VERSION
from app.services.market import DS_PRICES
from app.services.business_reports import DS_DOCUMENT
from app.services.provider_runtime import build_provider, provider_enabled
from app.core.config import get_settings

DS_DART='dart/disclosure_list'
DS_NEWS='manual_news/metadata'
BASE_SCOPES=('personal_use','processing','long_term_storage')

def allowed(db, dataset, *extra):
    p,_,d=dataset.partition('/')
    r=db.scalar(select(DataLicense).where(DataLicense.provider_code==p,DataLicense.dataset==d))
    return bool(r and all(getattr(r,k)=='allowed' for k in (*BASE_SCOPES,*extra)))


def sessions(db, day, before=False):
    cond=MarketCalendar.trade_date<day if before else MarketCalendar.trade_date<=day
    return list(reversed(db.scalars(select(MarketCalendar.trade_date).where(MarketCalendar.market=='KRX',MarketCalendar.is_open.is_(True),cond).order_by(MarketCalendar.trade_date.desc()).limit(25)).all()))


def target_for(db, now):
    today=db.get(MarketCalendar,(now.date(),'KRX'))
    if not today or not today.is_open: return None
    if time(6)<=now.time()<time(9): return now.date(),'pre',True
    if now.time()>=time(18):
        nxt=db.scalar(select(func.min(MarketCalendar.trade_date)).where(MarketCalendar.market=='KRX',MarketCalendar.is_open.is_(True),MarketCalendar.trade_date>now.date()))
        if nxt: return nxt,'post',False
    return None


def collect_disclosures(db, now, sf):
    if not allowed(db,DS_DART) or not provider_enabled(db,'dart'): return
    p=build_provider('dart',get_settings(),sf,archive=False)
    try:
        rows=p.disclosures(now.date()-timedelta(days=2),now.date(),corp_cls='Y')+p.disclosures(now.date()-timedelta(days=2),now.date(),corp_cls='K')
        for r in rows:
            try:
                receipt=str(r['rcept_no']); code=str(r['stock_code']); title=str(r['report_nm'])[:300]
                day=datetime.strptime(r['rcept_dt'],'%Y%m%d').date()
                if not re.fullmatch(r'\d{14}',receipt) or not re.fullmatch(r'[0-9A-Z]{6}',code) or day>now.date(): continue
                payload={'code':code,'name':str(r.get('corp_name') or '')[:100] or None,'title':title,'kind':event_kind(title),'url':'https://dart.fss.or.kr/dsaf001/main.do?rcpNo='+receipt,'received_date':day.isoformat(),'impact':'미확정 — '+impact_checks(event_kind(title))}
                db.execute(insert(OutlookDisclosure).values(receipt=receipt,received_date=day,observed_at=now_kst(),payload=payload).on_conflict_do_nothing())
            except (KeyError,TypeError,ValueError): continue
        db.commit()
    finally: p.client.close()


def events(db, now):
    if not allowed(db,DS_DART): return []
    rows=db.scalars(select(OutlookDisclosure).where(OutlookDisclosure.received_date>=now.date()-timedelta(days=3),OutlookDisclosure.observed_at<=now).order_by(OutlookDisclosure.received_date.desc(),OutlookDisclosure.receipt.desc()).limit(80)).all()
    names=stock_names(db,{r.payload.get('code') for r in rows})
    out=[]
    for r in rows:
        p=dict(r.payload)
        # 분류 규칙 개선을 이미 저장된 공시에도 적용(제목은 그대로, 분류·확인 항목만 다시 계산)
        p['kind']=event_kind(p.get('title',''))
        p['impact']='미확정 — '+impact_checks(p['kind'])
        p['name']=names.get(p.get('code')) or p.get('name')
        out.append({**p,'observed_at':r.observed_at.isoformat()})
    return out


def stock_names(db, codes):
    """종목코드 → 종목명. 같은 코드가 여럿이면 상장 종목을 우선한다."""
    codes=[c for c in codes if c]
    if not codes: return {}
    out={}
    for code,name,status in db.execute(select(Stock.short_code,Stock.name,Stock.status).where(Stock.short_code.in_(codes)).order_by((Stock.status=='listed').asc(),Stock.id)):
        out[code]=name  # listed 가 마지막에 와서 우선
    return out


def news(db, now):
    if not allowed(db,DS_NEWS): return []
    rows=db.scalars(select(OutlookNews).where(OutlookNews.published_at>=now-timedelta(days=3),OutlookNews.published_at<=now,OutlookNews.observed_at<=now).order_by(OutlookNews.published_at.desc(),OutlookNews.id.desc()).limit(40)).all()
    names=stock_names(db,{r.payload.get('code') for r in rows})
    return [{**r.payload,'name':names.get(r.payload.get('code')),'published_at':r.published_at.isoformat(),'observed_at':r.observed_at.isoformat()} for r in rows]


def _no(why, reason):
    if why is not None: why.append(reason)
    return None


def build_snapshot(db, now, target, phase, before, why=None):
    """why(list)를 주면 만들지 못한 이유를 남긴다(관리자 운영 상태 화면)."""
    if not allowed(db,DS_PRICES): return _no(why,'공공데이터 시세 이용 권한(개인이용·가공·장기저장) 미허용')
    days=sessions(db,now.date(),before)
    if len(days)!=25: return _no(why,f'거래일 달력 {len(days)}일 — 최근 25거래일 필요(시세 수집 시 기록)')
    expected=days[-1]
    # 공공데이터는 다음 영업일 오후에 갱신될 수 있다. 한 거래일까지만 지연 허용.
    latest=db.scalar(select(func.max(StockPriceDaily.trade_date)).where(StockPriceDaily.provider_code=='public_data',StockPriceDaily.adjusted.is_(False),StockPriceDaily.trade_date<=expected,StockPriceDaily.collected_at<=now,StockPriceDaily.updated_at<=now))
    if latest is None or latest not in days[-2:]: return _no(why,f'공공데이터 시세가 늦음 — 최신 {latest}, 필요 {days[-2]} 이후')
    lag=0 if latest==expected else 1
    if lag:
        days=sessions(db,latest)
        if len(days)!=25 or days[-1]!=latest: return _no(why,'지연 보정 후 거래일 달력 25일 부족')
    rows=db.execute(select(Stock,StockPriceDaily).join(StockPriceDaily,Stock.id==StockPriceDaily.stock_id).where(
        Stock.status=='listed',Stock.security_type=='stock',Stock.market.in_(['KOSPI','KOSDAQ']),Stock.is_suspended.is_not(True),Stock.is_administrative.is_not(True),
        StockPriceDaily.trade_date.in_(days),StockPriceDaily.provider_code=='public_data',StockPriceDaily.adjusted.is_(False),
        StockPriceDaily.collected_at<=now,StockPriceDaily.updated_at<=now,StockPriceDaily.quality_status!='mismatch').order_by(Stock.id,StockPriceDaily.trade_date)).all()
    series=defaultdict(list); info={}
    for stock,p in rows:
        info[stock.id]=stock; series[stock.id].append((p.trade_date,{'close':p.close,'high':p.high,'low':p.low,'tv':p.trading_value,'rate':p.change_rate}))
    items=[]
    for sid,rs in series.items():
        if [d for d,_ in rs]!=days: continue
        f=swing([r for _,r in rs]); st=info[sid]
        if f: items.append({'code':st.short_code,'name':st.name,'market':st.market,**f})
    if not items: return _no(why,'25거래일 시세가 모두 있는 주권 종목 없음(종목 유형 kis.master_sync·시세 누락 확인)')
    items.sort(key=lambda x:(-x['score'],-x['return_5d'],x['code']))
    by_code={x['code']:x for x in items}; memberships=defaultdict(set)
    for t,link,member in db.execute(select(Theme,ThemeStock,Stock).join(ThemeStock,Theme.id==ThemeStock.theme_id).join(Stock,Stock.id==ThemeStock.stock_id).where(Theme.status=='active',ThemeStock.status=='active',ThemeStock.relation_type.in_(['direct','indirect']),((ThemeStock.valid_until==None)|(ThemeStock.valid_until>=now.date())))):
        if member.status=='listed' and member.security_type=='stock': memberships[t.name].add(member.short_code)
    emerging=groups(items,memberships)
    follow=[]; themes=[]
    for name,codes in memberships.items():
        sample=[by_code[c] for c in sorted(codes) if c in by_code]
        if len(sample)<3 or len(sample)/len(codes)<.5: continue
        strong=[x for x in sample if x['score']>=75 and x['return_5d']>=3]
        breadth=round(100*sum(x['return_5d']>0 for x in sample)/len(sample),1)
        if strong:
            themes.append({'name':name,'breadth':breadth,'observed':len(sample),'members':len(codes),'state':'지속 관찰' if breadth>=60 else '일부 종목 강세'})
        for x in sample:
            if strong and 0<=x['return_5d']<3 and x['tv_ratio']>=1.15 and x['above_ma20']:
                lead=max(strong,key=lambda y:y['return_5d'])
                follow.append({'code':x['code'],'name':x['name'],'theme':name,'leader':lead['name'],'leader_code':lead['code'],'return_5d':x['return_5d'],'tv_ratio':x['tv_ratio'],'basis':'승인된 테마 동시 편입; 사업 수혜 미확정'})
    # Only confirmed supplier/customer ties; never assert benefit or copy report excerpts.
    datasets=[DS_PRICES]; relationships=[]
    if allowed(db,DS_DOCUMENT):
        company=defaultdict(list)
        for st in info.values():
            if st.company_id and st.short_code in by_code: company[st.company_id].append(by_code[st.short_code])
        for r in db.scalars(select(CompanyRelationship).where(CompanyRelationship.status=='active',CompanyRelationship.relation_type.in_(['supplier','customer']))):
            for a in company[r.from_company_id]:
                for b in company[r.to_company_id]:
                    if a['code']==b['code']: continue
                    for lead,lag in [(a,b),(b,a)]:
                        if lead['score']>=75 and lead['return_5d']>=3 and 0<=lag['return_5d']<3 and lag['tv_ratio']>=1.15:
                            relationships.append({'code':lag['code'],'name':lag['name'],'leader':lead['name'],'leader_code':lead['code'],'relation':r.relation_type,'relationship_id':r.id,'basis':'승인된 기업 관계; 수혜 방향·규모 미확정'})
        if relationships: datasets.append(DS_DOCUMENT)
    def clean(x): return {k:v for k,v in x.items() if k!='rates'}
    payload={'version':VERSION,'target_date':target.isoformat(),'phase':phase,'generated_at':now.isoformat(),'price_date':days[-1].isoformat(),'expected_price_date':expected.isoformat(),'lag_sessions':lag,'coverage':len(items),
             'swing':[clean(x) for x in items if x['score']>=60][:30], 'emerging':emerging,'follow':follow[:30], 'relationships':relationships[:20], 'themes':sorted(themes,key=lambda x:-x['breadth'])[:20],
             'market':{m:{'observed':len(s),'positive_5d_pct':round(100*sum(x['return_5d']>0 for x in s)/len(s),1)} for m in ('KOSPI','KOSDAQ') if (s:=[x for x in items if x['market']==m])},
             'note':'25개 연속 완료 거래일의 공공데이터 시세 관찰군. 한 거래일 지연 시 최신 시장 흐름 미반영. 점수는 확률 아님; 배당·기업행사 및 실제 체결 검증 필요.'}
    ev=events(db,now)
    if ev: payload['disclosures']=ev; datasets.append(DS_DART)
    ns=news(db,now)
    if ns: payload['news']=ns; datasets.append(DS_NEWS)
    row=OutlookSnapshot(target_date=target,phase=phase,generated_at=now,price_date=days[-1],payload=payload,datasets=datasets)
    db.add(row); db.commit(); return row


def filtered(db,row,scope):
    if not allowed(db,DS_PRICES,scope): return None,[]
    p=dict(row.payload); ds=[DS_PRICES]
    for dataset,key in [(DS_DOCUMENT,'relationships'),(DS_DART,'disclosures'),(DS_NEWS,'news')]:
        if dataset in row.datasets and allowed(db,dataset,scope): ds.append(dataset)
        else: p.pop(key,None)
    return p,ds


def dashboard(db,now):
    rows=db.scalars(select(OutlookSnapshot).where(OutlookSnapshot.target_date>=now.date()-timedelta(days=7)).order_by(OutlookSnapshot.target_date.desc(),OutlookSnapshot.generated_at.desc()).limit(2)).all()
    result=[]
    for r in rows:
        p,_=filtered(db,r,'public_web')
        if p:
            stories=[]
            for story,job in db.execute(select(AiStory,AiJob).join(AiJob,AiStory.job_id==AiJob.id).where(AiStory.status=='published',AiStory.validation_passed.is_(True),AiStory.story_type=='outlook-'+r.phase,AiJob.dedupe_key==f'outlook-{r.phase}:{r.target_date.isoformat()}').order_by(AiStory.published_at.desc()).limit(5)):
                if all(allowed(db,ds,'public_web') for ds in story.license_scope):
                    stories.append({'id':story.id,'title':story.title,'summary':story.summary})
            result.append({**p,'expired':r.target_date<now.date(),'stories':stories})
    return {'snapshots':result,'disclosures':events(db,now) if allowed(db,DS_DART,'public_web') else [],'news':news(db,now) if allowed(db,DS_NEWS,'public_web') else [],'as_of':now.isoformat()}
