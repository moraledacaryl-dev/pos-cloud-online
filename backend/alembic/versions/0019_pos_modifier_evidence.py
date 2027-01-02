"""Preserve original POS choices without reconstructing historical orders."""
from alembic import op
import sqlalchemy as sa

revision = '0019_pos_modifier_evidence'
down_revision = '0018_booking_provider_identity'
branch_labels = None
depends_on = None

FIELDS = (('pos_orders', 'creation_modifier_presence'),
          ('pos_order_lines', 'modifier_evidence_json'))


def upgrade():
    # 0001 creates tables from current metadata on fresh installations.
    for table, name in FIELDS:
        columns = {c['name']: c for c in sa.inspect(op.get_bind()).get_columns(table)}
        if name not in columns:
            op.add_column(table, sa.Column(name, sa.Text(), nullable=True))
        elif not columns[name]['nullable'] or not isinstance(columns[name]['type'], sa.Text):
            raise RuntimeError(f'Unexpected existing {table}.{name} definition')


def downgrade():
    # Check both fields before dropping either; original transaction evidence is
    # not reconstructible after a populated downgrade.
    bind = op.get_bind()
    for table, name in FIELDS:
        if bind.execute(sa.text(f'SELECT 1 FROM {table} WHERE {name} IS NOT NULL LIMIT 1')).first():
            raise RuntimeError('Original POS modifier evidence exists; preserve schema during rollback')
    for table, name in reversed(FIELDS):
        op.drop_column(table, name)
