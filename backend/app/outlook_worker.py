"""Opt-in scheduler: periodic disclosure refresh and one snapshot/job per phase."""
import logging
import os
import time
from datetime import timedelta
from sqlalchemy import text, select
from app.core.timeutil import now_kst
from app.db.session import _factory
from app.db.models import OutlookSnapshot, AiJob
from app.services.outlook import collect_disclosures, target_for, build_snapshot
from app.ai.jobs import create_ai_job

log=logging.getLogger(__name__)

def enabled(key): return os.getenv(key,'false').lower()=='true'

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
                if not target: return last
                day,phase,before=target
                row=db.get(OutlookSnapshot,(day,phase))
                if row is None: row=build_snapshot(db,now,day,phase,before)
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
        if enabled('OUTLOOK_ENABLED'):
            try: last=cycle(_factory(),last)
            except Exception as e: log.error('outlook cycle: %s',type(e).__name__)
        time.sleep(60)
