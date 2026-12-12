"""테마 테스트용 **가짜** 시세 데이터(실제 시장 데이터 아님).

- KOSPI 30종목(600000~), KOSDAQ 10종목(700000~), 45거래일.
- 600000~600003 은 공통 요인으로 함께 움직이고, 마지막 5일에 크게 오르며 거래대금이 3배가 된다(동반 상승 묶음).
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal

from app.db.models import Stock, StockPriceDaily


def bdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = bdays(date(2026, 9, 1), 45)
LAST = DAYS[-1]
CLUSTER = ["600000", "600001", "600002", "600003"]


def seed_prices(sf, *, surge_days: int = 5, cluster: list[str] = CLUSTER) -> dict[str, int]:
    rng = random.Random(7)
    factor = [rng.gauss(0, 2.0) for _ in DAYS]
    ids = {}
    with sf() as s:
        for market, base, n in (("KOSPI", 600000, 30), ("KOSDAQ", 700000, 10)):
            for i in range(n):
                code = f"{base + i:06d}"
                st = Stock(isin=f"KRF{code}000", short_code=code, name=f"가짜테마{code}", market=market,
                           security_type="stock", status="listed")
                s.add(st)
                s.flush()
                ids[code] = st.id
                close = 10_000.0
                for k, d in enumerate(DAYS):
                    surge = k >= len(DAYS) - surge_days
                    if code in cluster:
                        r = factor[k] + rng.gauss(0, 0.3) + (3.0 if surge else 0.0)
                        tv = 6_000_000_000 if surge else 2_000_000_000
                    else:
                        r = rng.gauss(0, 1.0)
                        tv = 2_000_000_000
                    r = round(r, 2)
                    close *= 1 + r / 100
                    s.add(StockPriceDaily(stock_id=st.id, trade_date=d, provider_code="public_data", adjusted=False,
                                          close=Decimal(str(round(close, 2))), change_rate=Decimal(str(r)),
                                          trading_value=tv, market_cap=int(close * 10_000_000)))
        s.commit()
    return ids
