"""Prediction research audit and observation history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='0019'
down_revision='0018'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('prediction_observations',sa.Column('kind',sa.String(24),primary_key=True),sa.Column('at',sa.DateTime(timezone=True),primary_key=True),sa.Column('key',sa.String(100),primary_key=True),sa.Column('payload',JSONB,nullable=False))
    op.create_table('prediction_runs',sa.Column('id',sa.BigInteger,primary_key=True),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('actor',sa.String(100),nullable=False),sa.Column('payload',JSONB,nullable=False))

def downgrade():
    op.drop_table('prediction_runs'); op.drop_table('prediction_observations')
