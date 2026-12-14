from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.api.deps import get_db
from app.ai.licenses import blocked
from app.services.radar import DS, dashboard, permitted

router=APIRouter(prefix='/api/public',tags=['radar'])

@router.get('/radar')
def get_radar(db: Session=Depends(get_db)):
    if blocked(db,[DS],'public_web') or not permitted(db):
        return {'blocked':True,'message':'관리자에서 KIS 시세의 개인 이용·가공·장기 저장·웹 공개 권한을 확인해 주세요. 조건부 권한은 수집에 사용하지 않습니다.'}
    return {'blocked':False,**dashboard(db)}
