"""Store server-derived booking mirror provenance on existing snapshots."""
from alembic import op
import sqlalchemy as sa

revision = '0018_booking_provider_identity'
down_revision = '0017_breakfast_drink_task'
branch_labels = None
depends_on = None

TABLE = 'in_house_booking_snapshots'
INDEX = 'ix_in_house_booking_snapshots_provider_accounting_booking_id'


def upgrade():
    # Historical 0001 creates tables from current metadata. Fresh test or
    # install schemas may therefore already contain the nullable additions.
    # Never silently accept a conflicting type, nullability or index shape.
    columns = {c['name']: c for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    for name, kind in (('provider_identity_json', sa.Text), ('provider_accounting_booking_id', sa.Integer)):
        if name not in columns:
            op.add_column(TABLE, sa.Column(name, kind(), nullable=True))
        elif not isinstance(columns[name]['type'], kind) or not columns[name]['nullable']:
            raise RuntimeError('Existing booking provenance column has an incompatible shape.')
    indexes = {i['name']: i for i in sa.inspect(op.get_bind()).get_indexes(TABLE)}
    if INDEX not in indexes:
        op.create_index(INDEX, TABLE, ['provider_accounting_booking_id'])
    elif indexes[INDEX]['column_names'] != ['provider_accounting_booking_id'] or indexes[INDEX]['unique']:
        raise RuntimeError('Existing booking provenance index has an incompatible shape.')


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT COUNT(*) FROM in_house_booking_snapshots WHERE provider_identity_json IS NOT NULL '
        'OR provider_accounting_booking_id IS NOT NULL'
    )).scalar_one():
        raise RuntimeError('Booking provenance exists; use a corrective forward migration.')
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, 'provider_accounting_booking_id')
    op.drop_column(TABLE, 'provider_identity_json')
