"""Opt-in scheduler: periodic disclosure refresh and one snapshot/job per phase."""
import logging
import os
import time
from datetime import timedelta
from sqlalchemy import text, select
from app.core.timeutil import now_kst
from app.db.session import _factory
from app.db.models import OutlookSnapshot, AiJob, MarketCalendar
from app.services.ops_status import record
from app.services.outlook import collect_disclosures, target_for, build_snapshot
from app.ai.jobs import create_ai_job

log=logging.getLogger(__name__)

def enabled(key): return os.getenv(key,'false').lower()=='true'

STATUS={}

def cycle(sf, last):
    now=now_kst()
    with sf.kw['bind'].connect() as conn:
        if not conn.scalar(text('SELECT pg_try_advisory_lock(710018)')): return last
        conn.commit()
        try:
            from sqlalchemy.orm import Session
            with Session(bind=conn,expire_on_commit=False) as db:
                if enabled('OUTLOOK_DART_ENABLED') and (last is None or now-last>=timedelta(minutes=15)):
                    try:
                        collect_disclosures(db,now,sf); last=now
                    except Exception as e:
                        db.rollback(); log.warning('disclosure refresh: %s',type(e).__name__)
                target=target_for(db,now)
                if not target:
                    STATUS.update(state='idle',reason='스냅샷은 거래일 06~09시(장전)·18시 이후(다음 거래일)에만 만든다' if db.get(MarketCalendar,(now.date(),'KRX')) else '오늘 거래일 달력 없음(kis.holidays 필요) 또는 휴장일')
                    return last
                day,phase,before=target
                row=db.get(OutlookSnapshot,(day,phase))
                if row is None:
                    why=[]
                    row=build_snapshot(db,now,day,phase,before,why)
                    if row is None: STATUS.update(state='skipped',reason='전망 스냅샷 생성 안 됨: '+'; '.join(why or ['원인 미상']),detail={'target':day.isoformat(),'phase':phase})
                    else: STATUS.update(state='ok',reason=None,detail={'target':day.isoformat(),'phase':phase,'created':True})
                else:
                    STATUS.update(state='ok',reason=None,detail={'target':day.isoformat(),'phase':phase,'created':False})
                if row and enabled('OUTLOOK_AI_ENABLED') and not db.scalar(select(AiJob.id).where(AiJob.dedupe_key==f'outlook-{phase}:{day.isoformat()}').limit(1)):
                    try: create_ai_job(db,'outlook-'+phase,day,created_by='outlook-worker')
                    except (LookupError,ValueError) as e: log.info('AI outlook deferred: %s',type(e).__name__)
        finally:
            if conn.in_transaction(): conn.rollback()
            conn.execute(text('SELECT pg_advisory_unlock(710018)')); conn.commit()
    return last

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO); last=None
    while True:
        sf=_factory()
        if enabled('OUTLOOK_ENABLED'):
            STATUS.clear(); STATUS.update(state='idle',reason='다른 전망 실행 중')
            try:
                last=cycle(sf,last)
                record(sf,'outlook',STATUS.get('state','ok'),reason=STATUS.get('reason'),detail={**(STATUS.get('detail') or {}),'disclosure_refreshed_at':last.isoformat() if last else None})
            except Exception as e:
                log.error('outlook cycle: %s',type(e).__name__)
                record(sf,'outlook','error',error=type(e).__name__)
        else:
            record(sf,'outlook','off',reason='OUTLOOK_ENABLED=false')
        time.sleep(60)
