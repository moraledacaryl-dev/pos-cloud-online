"""Add preparation-only breakfast drink tasks."""
from alembic import op
import sqlalchemy as sa

revision='0017_breakfast_drink_task'
down_revision='0016_breakfast_reservation'
branch_labels=None
depends_on=None

def upgrade():
    op.create_table('breakfast_drink_tasks',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('order_id',sa.Integer(),sa.ForeignKey('pos_orders.id'),nullable=False),
        sa.Column('meal_line_id',sa.Integer(),sa.ForeignKey('pos_order_lines.id'),nullable=False,unique=True),
        sa.Column('guest_slot',sa.Integer(),nullable=False),
        sa.Column('drink_choice',sa.String(30),nullable=False),
        sa.Column('station',sa.String(30),nullable=False),
        sa.Column('status',sa.String(20),nullable=False),
        sa.Column('updated_by',sa.Integer(),sa.ForeignKey('users.id')),
        sa.Column('created_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column('updated_at',sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.UniqueConstraint('order_id','guest_slot',name='uq_breakfast_drink_slot'))
    op.create_index('ix_breakfast_drink_tasks_order_id','breakfast_drink_tasks',['order_id'])

def downgrade():
    if op.get_bind().execute(sa.text('SELECT COUNT(*) FROM breakfast_drink_tasks')).scalar_one():
        raise RuntimeError('Breakfast drink evidence exists; use a corrective forward migration.')
    op.drop_table('breakfast_drink_tasks')
