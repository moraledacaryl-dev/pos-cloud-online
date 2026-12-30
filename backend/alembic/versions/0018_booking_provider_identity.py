"""Store server-derived booking mirror provenance on existing snapshots."""
from alembic import op
import sqlalchemy as sa

revision = '0018_booking_provider_identity'
down_revision = '0017_breakfast_drink_task'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('in_house_booking_snapshots', sa.Column('provider_identity_json', sa.Text(), nullable=True))
    op.add_column('in_house_booking_snapshots', sa.Column('provider_accounting_booking_id', sa.Integer(), nullable=True))
    op.create_index('ix_in_house_booking_snapshots_provider_accounting_booking_id',
                    'in_house_booking_snapshots', ['provider_accounting_booking_id'])


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT COUNT(*) FROM in_house_booking_snapshots WHERE provider_identity_json IS NOT NULL '
        'OR provider_accounting_booking_id IS NOT NULL'
    )).scalar_one():
        raise RuntimeError('Booking provenance exists; use a corrective forward migration.')
    op.drop_index('ix_in_house_booking_snapshots_provider_accounting_booking_id', table_name='in_house_booking_snapshots')
    op.drop_column('in_house_booking_snapshots', 'provider_accounting_booking_id')
    op.drop_column('in_house_booking_snapshots', 'provider_identity_json')
