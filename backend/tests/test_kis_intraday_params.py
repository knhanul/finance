from app.providers.kis import KisProvider


def test_intraday_minutes_sends_all_required_kis_fields():
    """KIS FHKST03010200 은 FID_ETC_CLS_CODE 가 없으면 OPSQ2001 로 거부한다."""
    seen = {}

    class Res:
        body = {'output2': [{'stck_cntg_hour': '100000'}]}

    p = KisProvider.__new__(KisProvider)

    def fake_get(path, tr, params, **kw):
        seen.update(path=path, tr=tr, params=params, kw=kw)
        return Res()

    p.get = fake_get
    rows = p.get_intraday_minutes('005930', '100000')
    assert rows == [{'stck_cntg_hour': '100000'}]
    assert seen['tr'] == 'FHKST03010200'
    assert seen['params'] == {'FID_COND_MRKT_DIV_CODE': 'J', 'FID_INPUT_ISCD': '005930',
                              'FID_INPUT_HOUR_1': '100000', 'FID_PW_DATA_INCU_YN': 'N', 'FID_ETC_CLS_CODE': ''}
    assert seen['kw'] == {'use_cache': False}
