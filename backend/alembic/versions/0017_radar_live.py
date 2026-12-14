"""Latest live quote snapshots and intraday ranking/estimate snapshots."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='0017'
down_revision='0016'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('radar_live_latest',sa.Column('code',sa.String(6),primary_key=True),sa.Column('kind',sa.String(16),primary_key=True),sa.Column('at',sa.DateTime(timezone=True),nullable=False),sa.Column('payload',JSONB,nullable=False))

def downgrade():
    op.drop_table('radar_live_latest')
