import logging
import os
import time
from app.services.radar import cycle

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            cycle()
        except Exception as e:
            logging.error('radar cycle failed: %s',type(e).__name__)
        time.sleep(max(60,int(os.getenv('RADAR_INTERVAL_SECONDS','60'))))
