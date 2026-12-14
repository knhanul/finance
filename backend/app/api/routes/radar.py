from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.api.deps import get_db
from app.ai.licenses import blocked
from app.services.radar import DS, dashboard, permitted
from app.services.radar_live import dashboard as live_dashboard, last_snapshot_at
from app.core.timeutil import now_kst

router=APIRouter(prefix='/api/public',tags=['radar'])

@router.get('/radar')
def get_radar(db: Session=Depends(get_db)):
    if blocked(db,[DS],'public_web') or not permitted(db):
        return {'blocked':True,'message':'관리자에서 KIS 시세의 개인 이용·가공·장기 저장·웹 공개 권한을 확인해 주세요. 조건부 권한은 수집에 사용하지 않습니다.'}
    now=now_kst()
    out=dashboard(db,now)
    # 장외에는 마지막으로 받은 체결·호가(최근 30초 구간)를 그대로 보여주고 그 시각을 함께 준다.
    live_at=last_snapshot_at(db,now)
    return {'blocked':False,**out,'live':live_dashboard(db,now,at=live_at),'live_at':live_at.isoformat() if live_at else None}

@router.get('/outlook')
def get_outlook(db: Session=Depends(get_db)):
    from app.services.outlook import dashboard as outlook_dashboard
    return outlook_dashboard(db,now_kst())
