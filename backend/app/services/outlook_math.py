"""Deterministic daily observation rules, not calibrated probabilities."""
from math import isfinite, prod
from statistics import mean, correlation

VERSION = 'outlook-v1'


def swing(rows):
    # Rows must cover 25 consecutive completed sessions in chronological order.
    if len(rows) != 25:
        return None
    try:
        close, high, low, tv, rates = ([float(r[k]) for r in rows] for k in ('close','high','low','tv','rate'))
    except (TypeError, ValueError, KeyError):
        return None
    if not all(isfinite(x) for a in (close,high,low,tv,rates) for x in a):
        return None
    if any(c <= 0 or l <= 0 or not l <= c <= h or t <= 0 or r <= -100 or abs(r)>35
           for c,h,l,t,r in zip(close,high,low,tv,rates)):
        return None
    base = mean(tv[:20]); ratio = mean(tv[-5:])/base
    if base < 500_000_000:
        return None
    ret = 100*(prod(1+r/100 for r in rates[-5:])-1)
    high20 = max(high[-21:-1]); low5 = min(low[-5:]); price=close[-1]
    # Exclude inconsistent price/rate series (splits, missing data, rights issues etc.).
    if any(abs((close[i]/close[i-1]-1)*100-rates[i])>0.5 for i in range(1,25)):
        return None
    score = (30 if ret>=3 else 15 if ret>0 else 0)+(30 if ratio>=1.5 else 15 if ratio>=1.15 else 0)+(25 if price>=high20 else 15 if price>=.97*high20 else 0)+(15 if price>mean(close[-20:]) else 0)
    return {'score':score,'return_5d':round(ret,2),'tv_ratio':round(ratio,2),'close':price,
            'breakout':high20,'invalid':low5,'above_ma20':price>mean(close[-20:]),'rates':rates[-20:]}


def groups(items, memberships):
    """Complete-link greedy clusters; avoid correlation chaining and existing-theme duplicates."""
    eligible=sorted((x for x in items if x['return_5d']>=3 and x['tv_ratio']>=1.5),key=lambda x:(-x['score'],x['code']))[:80]
    clusters=[]
    def corr(a,b):
        try: return correlation(a['rates'],b['rates'])
        except (ValueError,ZeroDivisionError): return -1
    for x in eligible:
        for c in clusters:
            if len(c)<15 and all(corr(x,y)>=.65 for y in c):
                c.append(x); break
        else: clusters.append([x])
    out=[]
    for c in clusters:
        codes={x['code'] for x in c}
        if len(c)<3 or any(len(codes & set(m))>=len(codes)/2 for m in memberships.values()): continue
        out.append({'members':[{'code':x['code'],'name':x['name']} for x in c],
                    'mean_corr':round(mean(corr(a,b) for i,a in enumerate(c) for b in c[i+1:]),3)})
    return out[:10]


RISK_WORDS=('거래정지','매매정지','관리종목','불성실공시','상장폐지','상장적격성','감사의견','회생절차','파산','소송','횡령','배임','부도')


def event_kind(title):
    # Headline type only; no directional claim from title alone.
    # 위험 사건을 먼저 본다: '주권매매거래정지(단일판매·공급계약 ...)'처럼 사유에 계약 단어가 들어가도 거래정지가 핵심이다.
    t=title.replace(' ','')
    if any(x in t for x in ('정지해제','거래재개')): return '거래 재개'
    if any(x in t for x in RISK_WORDS): return '위험 사건'
    if any(x in title for x in ('정정','철회','취소')): return '정정·철회 검토'
    for words,label in [(('단일판매','공급계약','수주'),'계약·수주'),(('유상증자','전환사채','신주인수권'),'자금조달'),(('잠정실적','영업실적','손익구조'),'실적'),(('합병','인수','영업양수'),'기업 재편')]:
        if any(x in title for x in words): return label
    return '기타 공시'


def impact_checks(kind):
    return {
        '계약·수주':'계약금액의 매출 대비 비중, 수익성, 계약기간·해지조건 확인',
        '자금조달':'희석 규모, 발행 조건, 자금 사용처와 재무 효과 확인',
        '실적':'시장 기대치 대비 차이, 일회성 손익, 다음 분기 지속성 확인',
        '기업 재편':'거래 조건, 승인·자금 조달, 시너지 및 통합 비용 확인',
        '위험 사건':'사건 규모, 거래정지 여부, 법적·재무 영향 확인',
        '정정·철회 검토':'원 공시와 정정 내용 및 철회 이유를 비교',
        '거래 재개':'정지 사유 해소 여부와 재개 조건 확인',
    }.get(kind,'공시 본문과 선반영 여부 확인')
