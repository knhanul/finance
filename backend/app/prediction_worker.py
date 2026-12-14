"""Build public scorecard at bounded intervals, rather than on each anonymous request."""
import logging
import os
import time
from app.core.timeutil import now_kst
from app.db.session import _factory
from app.services.ops_status import record
from app.services.prediction import refresh_public

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    sf=_factory()
    while True:
        if os.getenv('PREDICTION_REPORT_ENABLED','false').lower()=='true':
            try:
                with sf() as db: done=refresh_public(db,now_kst())
                record(sf,'prediction','ok' if done else 'idle',reason=None if done else '다른 갱신 실행 중')
            except Exception as exc:
                logging.error('prediction report: %s',type(exc).__name__)
                record(sf,'prediction','error',error=type(exc).__name__)
        else:
            record(sf,'prediction','off',reason='PREDICTION_REPORT_ENABLED=false')
        time.sleep(600)
