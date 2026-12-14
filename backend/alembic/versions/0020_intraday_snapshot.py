"""Latest intraday market summary snapshot (computed in background from NAS)."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "intraday_snapshots",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("trade_date", sa.Date, nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("elapsed_ms", sa.Integer, nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("state", JSONB, nullable=False),
        sa.Column("last_error", sa.Text),
        sa.Column("error_at", sa.DateTime(timezone=True)),
    )


def downgrade():
    op.drop_table("intraday_snapshots")
