"""프롬프트 버전 관리. 저장소의 prompts/*.md 를 v1 로 등록하고, 이후 수정은 관리자 화면에서 새 버전으로 저장."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import AiPromptVersion

PROMPT_DIR = Path(__file__).resolve().parents[2] / "prompts"
COMMON = "common"


def _file_for(job_type: str) -> Path:
    return PROMPT_DIR / ("common/finance_skill.md" if job_type == COMMON else f"tasks/{job_type}.md")


def seed_prompts(session: Session, job_types: list[str]) -> int:
    added = 0
    for jt in [COMMON, *job_types]:
        exists = session.scalar(select(AiPromptVersion.id).where(AiPromptVersion.job_type == jt).limit(1))
        path = _file_for(jt)
        if exists is None and path.exists():
            session.add(AiPromptVersion(job_type=jt, version=1, content=path.read_text("utf-8"), active=True,
                                        note=f"저장소 {path.relative_to(PROMPT_DIR.parent)} 초기본", created_by="seed"))
            added += 1
    session.commit()
    return added


def active_prompt(session: Session, job_type: str) -> AiPromptVersion | None:
    return session.scalar(select(AiPromptVersion).where(AiPromptVersion.job_type == job_type,
                                                        AiPromptVersion.active.is_(True))
                          .order_by(AiPromptVersion.version.desc()).limit(1))


def save_new_version(session: Session, job_type: str, content: str, *, actor: str, note: str | None = None,
                     activate: bool = True) -> AiPromptVersion:
    if not content.strip():
        raise ValueError("프롬프트 내용이 비어 있습니다")
    last = session.scalar(select(func.max(AiPromptVersion.version)).where(AiPromptVersion.job_type == job_type))
    row = AiPromptVersion(job_type=job_type, version=(last or 0) + 1, content=content, active=False,
                          note=note, created_by=actor)
    session.add(row)
    session.flush()
    if activate:
        activate_version(session, row)
    session.commit()
    return row


def activate_version(session: Session, row: AiPromptVersion) -> None:
    session.execute(update(AiPromptVersion).where(AiPromptVersion.job_type == row.job_type)
                    .values(active=False))
    row.active = True
    session.flush()
