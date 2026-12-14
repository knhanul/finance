import logging
import os
import time
from app.db.session import _factory
from app.services.ops_status import record
from app.services.radar import cycle

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    sf=_factory()
    while True:
        try:
            st=cycle() or {'state':'ok'}
            record(sf,'radar',st.get('state','ok'),reason=st.get('reason'),detail=st.get('detail'))
        except Exception as e:
            logging.error('radar cycle failed: %s',type(e).__name__)
            record(sf,'radar','error',error=e)
        time.sleep(max(60,int(os.getenv('RADAR_INTERVAL_SECONDS','60'))))
