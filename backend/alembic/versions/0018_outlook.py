"""Persist forward outlook snapshots and disclosure observations."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='0018'
down_revision='0017'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('outlook_snapshots',sa.Column('target_date',sa.Date(),primary_key=True),sa.Column('phase',sa.String(12),primary_key=True),sa.Column('generated_at',sa.DateTime(timezone=True),nullable=False),sa.Column('price_date',sa.Date(),nullable=False),sa.Column('payload',JSONB,nullable=False),sa.Column('datasets',JSONB,nullable=False))
    op.create_table('outlook_disclosures',sa.Column('receipt',sa.String(20),primary_key=True),sa.Column('received_date',sa.Date(),nullable=False),sa.Column('observed_at',sa.DateTime(timezone=True),nullable=False),sa.Column('payload',JSONB,nullable=False))
    op.create_table('outlook_news',sa.Column('id',sa.Integer(),primary_key=True),sa.Column('published_at',sa.DateTime(timezone=True),nullable=False),sa.Column('observed_at',sa.DateTime(timezone=True),nullable=False),sa.Column('created_by',sa.String(100),nullable=False),sa.Column('payload',JSONB,nullable=False))
    op.create_index('ix_outlook_disclosures_date','outlook_disclosures',['received_date'])

def downgrade():
    op.drop_table('outlook_news')
    op.drop_table('outlook_disclosures')
    op.drop_table('outlook_snapshots')
