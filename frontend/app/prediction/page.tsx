"use client";
import {useEffect,useState} from 'react';
import {PublicShell} from '@/components/public';
import {publicApi} from '@/lib/public';
import {ScoreTable,type Row} from '@/components/prediction-table';
export default function Prediction(){const [data,setData]=useState<{report:Row[];note:string;as_of:string|null;stale:boolean}|null>(null);const [error,setError]=useState('');useEffect(()=>{publicApi<{report:Row[];note:string;as_of:string|null;stale:boolean}>('/api/public/prediction').then(setData).catch(e=>setError(String(e)))},[]);return <PublicShell active="/prediction"><div className="mx-auto max-w-5xl space-y-5 p-5"><h1 className="text-2xl font-semibold">예측 성적표</h1><p>발생 당시 기록된 관찰 신호를 이후 가격으로 검증합니다. 미평가 신호는 성공률 분모에서 제외하며, 개별 신호는 포트폴리오 수익률이 아닙니다.</p>{error&&<p role="alert">{error}</p>}{data?<><p className="text-sm text-muted">{data.note}</p><p className="text-xs text-muted">{data.as_of?`집계 ${new Date(data.as_of).toLocaleString('ko-KR',{timeZone:'Asia/Seoul'})}`:'아직 집계되지 않음'}{data.stale?' · 갱신 필요':''}</p><ScoreTable rows={data.report}/></>:!error&&<p>불러오는 중…</p>}</div></PublicShell>}
