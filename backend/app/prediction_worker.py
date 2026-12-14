"""Build public scorecard at bounded intervals, rather than on each anonymous request."""
import logging
import os
import time
from app.core.timeutil import now_kst
from app.db.session import _factory
from app.services.prediction import refresh_public

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    while True:
        if os.getenv('PREDICTION_REPORT_ENABLED','false').lower()=='true':
            try:
                with _factory()() as db: refresh_public(db,now_kst())
            except Exception as exc:
                logging.error('prediction report: %s',type(exc).__name__)
        time.sleep(600)
