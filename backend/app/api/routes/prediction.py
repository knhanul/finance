from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from app.api.deps import get_db, require_admin
from app.core.timeutil import now_kst
from app.db.models import PredictionRun
from app.services import prediction as p
from app.services.prediction_math import DEFAULT
from app.services.outlook import allowed

router=APIRouter(tags=['prediction'])
class Settings(BaseModel):
    weights: dict[str,float]=Field(default_factory=lambda:dict(DEFAULT))
    threshold: float=Field(60,ge=0,le=100)
    cost: float=Field(25,ge=0,le=500)
    slip: float=Field(5,ge=0,le=200)
class Request(BaseModel):
    code:str=Field(pattern=r'^[0-9A-Z]{6}$')
    start:date
    end:date
    horizon:Literal[5,30]=5
    engine:Literal['none','lightgbm','xgboost']='none'
    optimize:bool=False

@router.get('/api/admin/prediction')
def admin(db:Session=Depends(get_db),actor:str=Depends(require_admin)):
    runs=[]
    if allowed(db,p.DS):
        runs=[{'id':r.id,'at':r.created_at.isoformat(),'result':r.payload} for r in db.scalars(select(PredictionRun).order_by(PredictionRun.id.desc()).limit(10))]
    return {'config':p.config(db),'runs':runs,'report':p.report(db,now_kst())}

@router.put('/api/admin/prediction/settings')
def settings(body:Settings,db:Session=Depends(get_db),actor:str=Depends(require_admin)):
    try:
        if any(v>100 for v in body.weights.values()): raise ValueError('weights must be 0–100')
        return p.save_config(db,body.model_dump(),actor)
    except ValueError as e: raise HTTPException(422,str(e)) from e

@router.post('/api/admin/prediction/research')
def research(body:Request,db:Session=Depends(get_db),actor:str=Depends(require_admin)):
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(710019)')): raise HTTPException(409,'다른 연구 실행 중')
    try: result=p.research(db,now_kst(),**body.model_dump(),cfg=p.config(db))
    except PermissionError as e: raise HTTPException(403,str(e)) from e
    except (ValueError,ImportError) as e: raise HTTPException(422,str(e)) from e
    row=PredictionRun(created_at=now_kst(),actor=actor,payload=result);db.add(row);db.commit();return result

@router.get('/api/public/prediction')
def report(db:Session=Depends(get_db)):
    return {**p.public_report(db,now_kst()),'note':'가상 관찰 성과. 레이더·스윙 최근 90일, 주도주·테마 순환 최근 30일 중 최신 5,000관측. 실제 투자 성과 아님.'}

@router.post('/api/admin/prediction/refresh')
def refresh(db:Session=Depends(get_db),actor:str=Depends(require_admin)):
    if not p.refresh_public(db,now_kst()): raise HTTPException(409,'다른 성적표 갱신 실행 중')
    return {'ok':True}
