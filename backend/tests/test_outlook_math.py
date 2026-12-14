from app.services.outlook_math import swing, groups, event_kind, impact_checks


def series():
    price=10000; rows=[]
    for i in range(25):
        r=.1 if i<20 else 1.5
        price*=1+r/100
        rows.append({'close':price,'high':price*1.001,'low':price*.99,'tv':1e9 if i<20 else 2e9,'rate':r})
    return rows


def test_swing_strong_and_levels():
    f=swing(series())
    assert f['score']==100 and f['tv_ratio']==2 and f['return_5d']>7
    assert f['invalid']<f['close'] and f['breakout']<f['close']


def test_missing_or_corporate_action():
    r=series(); assert swing(r[:-1]) is None
    r[10]['close']*=.5; r[10]['low']*=.5
    assert swing(r) is None


def test_nonfinite_and_illiquid():
    r=series(); r[0]['tv']=float('nan'); assert swing(r) is None
    r=series();
    for x in r: x['tv']/=10
    assert swing(r) is None


def test_emerging_not_duplicate_known_theme():
    f=swing(series()); items=[dict(f,code=str(i),name=str(i)) for i in range(3)]
    assert len(groups(items,{}))==1
    assert groups(items,{'known':{'0','1'}})==[]
    assert groups(items[:2],{})==[]


def test_disclosure_headline_is_not_direction():
    assert event_kind('단일판매 공급계약')=='계약·수주'
    assert event_kind('[정정] 공급계약')=='정정·철회 검토'
    assert '희석' in impact_checks(event_kind('유상증자결정'))
    assert event_kind('기타')=='기타 공시'
