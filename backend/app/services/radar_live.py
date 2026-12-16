"""Opt-in live worker. Latest snapshots only; REST remains canonical for bars."""
import json, os, logging, time as clock
from datetime import time, timedelta
from sqlalchemy import text, select
from app.core.timeutil import now_kst
from app.core.config import get_settings
from app.db.session import _factory, get_engine
from app.db.models import MarketCalendar, Stock, User, WatchlistItem, TelegramDelivery, DataLicense, IntradaySnapshot
from app.services.provider_runtime import build_provider, provider_enabled
from app.services.radar import permitted, universe, DS
from app.services.radar_live_math import parse_frame, pressure, parse_estimate
from app.ai.licenses import license_status
from app.services import telegram, personal
from sqlalchemy.dialects.postgresql import insert

log=logging.getLogger(__name__)

def enabled(key): return os.getenv(key,'false').lower()=='true'

def session_open(db, now):
    c=db.get(MarketCalendar,(now.date(),'KRX'))
    return bool(c and c.is_open and time(9)<=now.time()<time(15,30))

def strict(db, scope): return license_status(db,[DS],scope).get(DS)=='allowed'

def estimates_public(db):
    # 필드명을 실제 응답으로 확인하기 전에는 화면에 내지 않는다(별도 스위치, 기본 꺼짐).
    if not enabled('RADAR_LIVE_ESTIMATES_PUBLIC'): return False
    lic=license_status(db,['kis/investor_flows'],'public_web').get('kis/investor_flows')
    return lic=='allowed'

def live_allowed(db):
    return permitted(db) and provider_enabled(db,'kis')

def save(db, code, kind, at, data):
    db.execute(text('''INSERT INTO radar_live_latest(code,kind,at,payload) VALUES (:code,:kind,:at,CAST(:payload AS jsonb))
    ON CONFLICT(code,kind) DO UPDATE SET at=excluded.at,payload=excluded.payload WHERE radar_live_latest.at<=excluded.at'''),dict(code=code,kind=kind,at=at,payload=json.dumps(data,allow_nan=False)))

RECONNECT_SECONDS=1
# WebSocket 접속키는 세션마다 새로 받지 않고 재사용한다(KIS 접속키 유효기간 안). 거부·접속 실패 시 버린다.
_APPROVAL={}

def approval_key(provider, now=None):
    import hashlib
    key,secret=provider._credentials()
    fp=hashlib.sha256((provider.base_url+key).encode()).hexdigest()
    ttl=max(1,min(23,int(os.getenv('RADAR_WS_APPROVAL_TTL_HOURS','12'))))*3600
    t=clock.monotonic() if now is None else now
    if _APPROVAL.get('fp')==fp and t-_APPROVAL.get('at',-1e18)<ttl:
        return _APPROVAL['key']
    response=provider.client.post(provider.base_url+'/oauth2/Approval',json={'grant_type':'client_credentials','appkey':key,'secretkey':secret})
    response.raise_for_status(); approval=response.json()['approval_key']
    _APPROVAL.clear(); _APPROVAL.update(fp=fp,at=t,key=approval)
    return approval

def rank_codes(provider):
    res=provider.get('/uapi/domestic-stock/v1/quotations/volume-rank','FHPST01710000',{
        'FID_COND_MRKT_DIV_CODE':'J','FID_COND_SCR_DIV_CODE':'20171','FID_INPUT_ISCD':'0000','FID_DIV_CLS_CODE':'1',
        'FID_BLNG_CLS_CODE':'3','FID_TRGT_CLS_CODE':'111111111','FID_TRGT_EXLS_CLS_CODE':'0000000000',
        'FID_INPUT_PRICE_1':'','FID_INPUT_PRICE_2':'','FID_VOL_CNT':'','FID_INPUT_DATE_1':''},use_cache=False)
    return list(dict.fromkeys(str(r.get('mksc_shrn_iscd','')) for r in res.body.get('output',[]) if isinstance(r,dict) and len(str(r.get('mksc_shrn_iscd','')))==6 and str(r.get('mksc_shrn_iscd','')).isdigit()))

def choose(db, now, ranked):
    cap=max(1,min(20,int(os.getenv('RADAR_WS_MAX_CODES','10'))))
    manual=[x.strip() for x in os.getenv('RADAR_CODES','').split(',') if x.strip()]
    base=[s.short_code for s in universe(db,now)]
    ordered=list(dict.fromkeys(manual+ranked+base))
    valid=set(db.scalars(select(Stock.short_code).where(Stock.short_code.in_(ordered),Stock.status=='listed',Stock.security_type=='stock',Stock.is_suspended.is_not(True),Stock.is_administrative.is_not(True),Stock.market.in_(['KOSPI','KOSDAQ']))))
    return [c for c in ordered if c in valid][:cap]

def last_snapshot_at(db, now):
    """장외 시간에 보여줄 마지막 체결·호가 수신 시각(없으면 None)."""
    if not enabled('RADAR_WS_ENABLED') or not live_allowed(db) or not strict(db,'public_web') or session_open(db,now): return None
    return db.scalar(text("SELECT max(at) FROM radar_live_latest WHERE at<=:now AND kind IN ('trade','quote')"),{'now':now})


NAME_RANK={'listed':0,'unconfirmed':1}

def stock_names(db, codes):
    """종목코드 → 종목명. 상장 행을 먼저 쓰고, 없으면 다른 상태의 행, 그래도 없으면 장중 스냅샷(최신·직전 거래일)의 이름을 쓴다.
    이전에는 상장(listed) 행만 찾아서, 마스터 상태가 다르면 실시간 카드에 종목코드만 보였다."""
    codes=[c for c in dict.fromkeys(codes) if c]
    if not codes: return {}
    best={}
    for code,name,status in db.execute(select(Stock.short_code,Stock.name,Stock.status).where(Stock.short_code.in_(codes))).all():
        n=(name or '').strip()
        if not n or n==code: continue
        r=NAME_RANK.get(status,2)
        if code not in best or r<best[code][0]: best[code]=(r,n)
    out={c:n for c,(_,n) in best.items()}
    if len(out)<len(codes):
        for payload in db.scalars(select(IntradaySnapshot.payload).where(IntradaySnapshot.id.in_([1,2])).order_by(IntradaySnapshot.id)):
            for key in ('top_volume','top_gainers','top_losers'):
                for row in (payload or {}).get(key) or []:
                    if not isinstance(row,dict): continue
                    c=str(row.get('code') or ''); n=str(row.get('name') or '').strip()
                    if c in codes and c not in out and n and n!=c: out[c]=n
    return out


def dashboard(db, now, at=None):
    """최근 30초 체결·호가 관찰. at 을 주면(장외) 그 시각까지의 마지막 30초를 보여준다."""
    if not enabled('RADAR_WS_ENABLED') or not live_allowed(db) or not strict(db,'public_web'): return []
    if at is None and not session_open(db,now): return []
    now=at or now
    rows=db.execute(text("SELECT code,kind,at,payload FROM radar_live_latest WHERE at>=:since AND at<=:now AND kind IN ('trade','quote')"),{'since':now-timedelta(seconds=30),'now':now}).all()
    grouped={}
    for code,kind,at,payload in rows: grouped.setdefault(code,{})[kind]=(at,payload)
    # 추정 수급은 세션 시작 때(약 5분 간격) 조회하므로 10분 이내 값만 붙인다. 투자자별 수급 권한도 확인한다.
    estimates={}
    if estimates_public(db):
        for code,at,payload in db.execute(text("SELECT code,at,payload FROM radar_live_latest WHERE kind='estimate' AND at>=:since AND at<=:now AND code = ANY(:codes)"),{'since':now-timedelta(minutes=10),'now':now,'codes':list(grouped)}).all():
            e=parse_estimate(payload)
            if e: estimates[code]={**e,'at':at.isoformat()}
    names=stock_names(db,list(grouped))
    result=[]
    for code,g in grouped.items():
        if 'trade' not in g or 'quote' not in g or abs((g['trade'][0]-g['quote'][0]).total_seconds())>10: continue
        p=pressure(g['trade'][1],g['quote'][1])
        if p: result.append({'code':code,'name':names.get(code),'at':min(g['trade'][0],g['quote'][0]).isoformat(),'price':g['trade'][1]['price'],**p,'estimate':estimates.get(code)})
    return sorted(result,key=lambda x:(not x['watch'],-x['strength'],x['code']))

def alert(db, now):
    if not enabled('RADAR_LIVE_TELEGRAM') or not strict(db,'third_party'): return
    settings=get_settings()
    if not telegram.configured(settings): return
    rows=[r for r in dashboard(db,now) if r['watch']]
    if not rows: return
    # Claim before sending; at-most-once attempt per member per 15-minute bucket.
    period=now.replace(minute=now.minute//15*15,second=0,microsecond=0).isoformat()
    for user in db.scalars(select(User).where(User.telegram_chat_id.is_not(None))).all():
        if not personal.settings_of(user)['telegram'].get('alerts'): continue
        watched=set(db.scalars(select(WatchlistItem.ref).where(WatchlistItem.user_id==user.id,WatchlistItem.item_type=='stock')))
        matches=[r for r in rows if r['code'] in watched]
        if not matches: continue
        claim=db.execute(insert(TelegramDelivery).values(user_id=user.id,kind='radar_live',period=period,status='pending').on_conflict_do_nothing().returning(TelegramDelivery.id)).scalar_one_or_none()
        db.commit()
        if claim is None: continue
        status='failed'
        try:
            if live_allowed(db) and strict(db,'third_party') and strict(db,'public_web'):
                tg=telegram.TelegramClient(settings)
                try: tg.send_message(user.telegram_chat_id,'장중 관찰 신호 (매수 권유 아님)\n'+'\n'.join(f"{(r.get('name')+' ') if r.get('name') else ''}{r['code']} 체결강도 {r['strength']:.1f}, 호가 불균형 {r['imbalance']:.2f}" for r in matches[:10]))
                finally: tg._http.close()
                status='sent'
        except Exception as e: log.warning('radar alert failed: %s',type(e).__name__)
        db.execute(text('UPDATE telegram_deliveries SET status=:status WHERE id=:id'),{'status':status,'id':claim}); db.commit()

def run_session():
    from websockets.sync.client import connect
    sf=_factory(); now=now_kst()
    with get_engine().connect() as lock, sf() as db:
        if not live_allowed(db) or not session_open(db,now): return
        if not lock.scalar(text('SELECT pg_try_advisory_lock(710017)')): return
        # Hold the same connection for the session lock, separate transactions for snapshots.
        try:
            provider=build_provider('kis',get_settings(),sf,archive=False)
            try:
                ranked=[]
                if enabled('RADAR_LIVE_DISCOVERY') and provider.environment=='real':
                    try: ranked=rank_codes(provider)
                    except Exception as e: log.warning('rank unavailable: %s',type(e).__name__)
                codes=choose(db,now,ranked)
                if not codes: return
                if enabled('RADAR_LIVE_ESTIMATES') and provider.environment=='real':
                    lic=db.scalar(select(DataLicense).where(DataLicense.provider_code=='kis',DataLicense.dataset=='investor_flows'))
                    if lic and all(getattr(lic,k)=='allowed' for k in ('personal_use','processing','long_term_storage')):
                        for code in codes[:5]:
                            try:
                                r=provider.get('/uapi/domestic-stock/v1/quotations/investor-trend-estimate','HHPTJ04160200',{'MKSC_SHRN_ISCD':code},use_cache=False)
                                rows=r.body.get('output2')
                                if isinstance(rows,list) and rows: save(db,code,'estimate',now_kst(),{'rows':rows})
                            except Exception as e: log.warning('estimate unavailable: %s',type(e).__name__)
                        db.commit()
                approval=approval_key(provider)
                url='ws://ops.koreainvestment.com:'+('21000' if provider.environment=='real' else '31000')
            finally: provider.client.close()
            try:
                ws_cm=connect(url,open_timeout=15,close_timeout=3,ping_interval=None,max_size=2**20)
            except Exception:
                _APPROVAL.clear(); raise
            with ws_cm as ws:
                for code in codes:
                    for tr in ('H0STCNT0','H0STASP0'):
                        ws.send(json.dumps({'header':{'approval_key':approval,'custtype':'P','tr_type':'1','content-type':'utf-8'},'body':{'input':{'tr_id':tr,'tr_key':code}}})); clock.sleep(.15)
                pending={}; check=clock.monotonic(); flush=check; stop=check+300
                while clock.monotonic()<stop:
                    try: msg=ws.recv(timeout=1)
                    except TimeoutError: msg=''
                    if isinstance(msg,str) and msg.startswith('{'):
                        sys=json.loads(msg)
                        if sys.get('header',{}).get('tr_id')=='PINGPONG': ws.pong(msg.encode())
                        elif (sys.get('body') or {}).get('rt_cd') not in (None,'0'):
                            log.warning('KIS subscription rejected'); _APPROVAL.clear()
                    elif isinstance(msg,str):
                        for code,kind,at,payload in parse_frame(msg,now_kst()):
                            if code in codes: pending[(code,kind)]=(at,payload)
                    tick=clock.monotonic()
                    if tick-check>=5:
                        db.expire_all()
                        if not live_allowed(db) or not session_open(db,now_kst()): return
                        check=tick
                    if tick-flush>=5:
                        for (code,kind),(at,payload) in pending.items(): save(db,code,kind,at,payload)
                        db.commit(); pending.clear(); flush=tick
                        alert(db,now_kst())
            return True  # 세션을 끝까지 마쳤다 → 바로 다시 연결
        finally:
            db.rollback(); lock.execute(text('SELECT pg_advisory_unlock(710017)')); lock.commit()

def main():
    logging.basicConfig(level=logging.INFO)
    from app.services.ops_status import record
    sf=_factory()
    while True:
        completed=False
        if enabled('RADAR_WS_ENABLED'):
            try:
                completed=bool(run_session())
                record(sf,'radar-live','ok' if completed else 'idle',reason=None if completed else '장외·권한·대상 종목 없음 중 하나')
            except Exception as e:
                log.warning('live session ended: %s',type(e).__name__)
                record(sf,'radar-live','error',error=type(e).__name__)
        else:
            record(sf,'radar-live','off',reason='RADAR_WS_ENABLED=false')
        # 정상 종료한 세션은 1초 뒤 재연결(이전에는 60초 공백). 장외·오류·비활성은 60초 대기.
        clock.sleep(RECONNECT_SECONDS if completed else 60)

if __name__=='__main__': main()
