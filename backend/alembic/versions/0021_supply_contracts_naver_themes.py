"""공급계약 공시 기록 테이블 + 사업보고서 기반 규칙 분류를 내장 정기 일정에서 중지.

- supply_contract_disclosures: DART 「단일판매·공급계약체결」 공시의 계약 상대방·금액·기간
  (relations.contract_sync).
- 내장 스케줄러에 저장된 일정(system_settings.collection_schedule)에서 themes.rule_classify(theme_rule_classify),
  relations.suggest(relation_suggest)를 「중지」로 바꾼다. 작업 자체·이미 승인된 테마/관계 데이터는 그대로 둔다.
- 네이버 테마는 기존 컬럼에 그대로 담긴다: themes.origin·theme_stocks.origin 은 String(16) 이라 'naver'(5자),
  company_relationships.origin 은 String(12) 라 'contract'(8자)가 들어가므로 컬럼 변경은 없다.
"""
import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

MANUAL_ONLY = ("theme_rule_classify", "relation_suggest")


def upgrade():
    op.create_table(
        "supply_contract_disclosures",
        sa.Column("rcept_no", sa.String(20), primary_key=True),
        sa.Column("corp_code", sa.String(8)),
        sa.Column("corp_name", sa.String(200)),
        sa.Column("stock_code", sa.String(9)),
        sa.Column("company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="SET NULL")),
        sa.Column("report_name", sa.Text, nullable=False),
        sa.Column("rcept_date", sa.Date),
        sa.Column("is_correction", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("contract_name", sa.Text),
        sa.Column("counterparty_name", sa.Text),
        sa.Column("counterparty_company_id", sa.Integer, sa.ForeignKey("companies.id", ondelete="SET NULL")),
        sa.Column("amount", sa.Numeric(24, 0)),
        sa.Column("sales_ratio", sa.Numeric(12, 2)),
        sa.Column("start_date", sa.Date),
        sa.Column("end_date", sa.Date),
        sa.Column("contract_date", sa.Date),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("relationship_id", sa.Integer,
                  sa.ForeignKey("company_relationships.id", ondelete="SET NULL")),
        sa.Column("url", sa.Text),
        sa.Column("storage_object_id", sa.BigInteger),
        sa.Column("fields", JSONB, nullable=False, server_default="{}"),
        sa.Column("parser_version", sa.String(8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_supply_contract_company", "supply_contract_disclosures", ["company_id", "rcept_date"])
    op.create_index("ix_supply_contract_status", "supply_contract_disclosures", ["status"])

    # 저장된 내장 일정이 있으면 규칙 분류 두 개만 중지(관리자가 다시 켤 수 있음)
    conn = op.get_bind()
    row = conn.execute(sa.text("SELECT value FROM system_settings WHERE key = 'collection_schedule'")).first()
    if row is not None and isinstance(row[0], list):
        value = row[0]
        changed = False
        for e in value:
            if isinstance(e, dict) and e.get("id") in MANUAL_ONLY and e.get("enabled", True):
                e["enabled"] = False
                changed = True
        if changed:
            conn.execute(sa.text("UPDATE system_settings SET value = CAST(:v AS jsonb), updated_at = now() "
                                 "WHERE key = 'collection_schedule'"), {"v": json.dumps(value, ensure_ascii=False)})


def downgrade():
    # 일정 중지는 되돌리지 않는다(관리자 「작업 → 일정」에서 다시 켤 수 있음)
    op.drop_index("ix_supply_contract_status", table_name="supply_contract_disclosures")
    op.drop_index("ix_supply_contract_company", table_name="supply_contract_disclosures")
    op.drop_table("supply_contract_disclosures")
