"""Intraday radar, append-only signals and evaluation records."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='0016'
down_revision='0015'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('radar_bars', sa.Column('stock_id',sa.Integer,sa.ForeignKey('stocks.id'),primary_key=True),sa.Column('at',sa.DateTime(timezone=True),primary_key=True),*[sa.Column(k,sa.Float,nullable=False) for k in ('open','high','low','close','volume')],sa.Column('collected_at',sa.DateTime(timezone=True),nullable=False))
    op.create_table('radar_signals',sa.Column('id',sa.BigInteger,primary_key=True),sa.Column('stock_id',sa.Integer,sa.ForeignKey('stocks.id'),nullable=False),sa.Column('at',sa.DateTime(timezone=True),nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('version',sa.String(32),nullable=False),sa.Column('score',sa.Float,nullable=False),sa.Column('features',JSONB,nullable=False),sa.UniqueConstraint('stock_id','at','version'))
    op.create_index('ix_radar_signals_at','radar_signals',['at'])
    op.create_table('radar_results',sa.Column('signal_id',sa.BigInteger,sa.ForeignKey('radar_signals.id'),primary_key=True),sa.Column('horizon',sa.Integer,primary_key=True),sa.Column('status',sa.String(24),nullable=False),sa.Column('net_return',sa.Float),sa.Column('entry_price',sa.Float),sa.Column('exit_price',sa.Float),sa.Column('cost_bps',sa.Float,nullable=False),sa.Column('evaluated_at',sa.DateTime(timezone=True),nullable=False))

def downgrade():
    op.drop_table('radar_results'); op.drop_table('radar_signals'); op.drop_table('radar_bars')
