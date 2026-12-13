"""데이터 이용 권한 판단. allowed/conditional 만 허용하고 unverified/denied 는 차단한다."""

from __future__ import annotations

from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import DataLicense

Scope = Literal["ai_transfer", "public_web", "third_party"]
OK_VALUES = ("allowed", "conditional")
SCOPE_LABEL = {"ai_transfer": "외부 AI 전달", "public_web": "공개 웹사이트 제공", "third_party": "제3자 서비스 전송"}


def license_status(session: Session, datasets: list[str], scope: Scope) -> dict[str, str]:
    """{'provider/dataset': 상태}. DB 에 없는 데이터셋은 'unverified'."""
    out = {}
    for ds in datasets:
        provider, _, name = ds.partition("/")
        row = session.scalar(select(DataLicense).where(DataLicense.provider_code == provider,
                                                       DataLicense.dataset == name))
        out[ds] = getattr(row, scope) if row else "unverified"
    return out


def blocked(session: Session, datasets: list[str], scope: Scope) -> list[str]:
    return [ds for ds, st in license_status(session, datasets, scope).items() if st not in OK_VALUES]


def allowed(session: Session, datasets: list[str], scope: Scope) -> bool:
    return not blocked(session, datasets, scope)


class LicenseBlockedError(ValueError):
    def __init__(self, scope: Scope, datasets: list[str]):
        self.scope, self.datasets = scope, datasets
        super().__init__(f"데이터 이용 권한 미확인으로 {SCOPE_LABEL[scope]} 차단: {', '.join(datasets)} "
                         "(관리자 → 데이터 이용 권한에서 약관 확인 후 변경)")
