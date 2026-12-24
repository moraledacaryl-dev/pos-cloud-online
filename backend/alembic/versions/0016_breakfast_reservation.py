"""Immutable canonical breakfast reservation identity."""
import sqlalchemy as sa
from alembic import op

revision='0016_breakfast_reservation'
down_revision='0015_order_create_idempotency'
branch_labels=None
depends_on=None

def upgrade():
    op.add_column('pos_orders',sa.Column('breakfast_reservation_id',sa.String(36),nullable=True))
    op.add_column('pos_orders',sa.Column('breakfast_booking_key',sa.String(120),nullable=True))
    op.create_index('uq_pos_breakfast_reservation','pos_orders',['breakfast_reservation_id'],unique=True)

def downgrade():
    if op.get_bind().execute(sa.text("SELECT COUNT(*) FROM pos_orders WHERE breakfast_reservation_id IS NOT NULL")).scalar_one():
        raise RuntimeError('Preserve breakfast reservation evidence; use a corrective forward migration.')
    op.drop_index('uq_pos_breakfast_reservation',table_name='pos_orders')
    op.drop_column('pos_orders','breakfast_booking_key')
    op.drop_column('pos_orders','breakfast_reservation_id')
