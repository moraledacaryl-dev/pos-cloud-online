"""initial schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-04-20
"""
from pathlib import Path
import sys
sys.path.append(str(Path(__file__).resolve().parents[2]))

from alembic import op
from app.models.entities import Base

revision = '0001_initial_schema'
down_revision = None
branch_labels = None
depends_on = None

# 0001 historically used the live ORM metadata.  New tables added after 0001 must
# never leak into a fresh 0001 bootstrap, otherwise their later Alembic revision
# attempts to create them a second time.  Keep post-0001 tables excluded here;
# their owning migration remains the source of truth for creation.
POST_INITIAL_TABLES = {
    'customer_display_devices',  # owned by 0009_customer_display_devices
    'breakfast_drink_tasks',  # owned by 0017_breakfast_drink_task
}

# 0001 still builds legacy tables from live ORM metadata. Columns introduced by
# later revisions must therefore be temporarily removed from that metadata during
# a fresh bootstrap, otherwise their owning migration sees duplicate columns.
POST_INITIAL_COLUMNS = {
    'pos_orders': {'creation_payload_digest', 'breakfast_reservation_id', 'breakfast_booking_key'},  # owned by 0015 and 0016
    'users': {'must_change_password'},  # owned by 0014
    'catalog_items': {'inventory_menu_item_id', 'inventory_variant_id', 'with_drink_price', 'pricing_role', 'modifier_groups_json'},  # owned by 0011/0012
}
POST_INITIAL_INDEXES = {
    'pos_orders': {'uq_pos_breakfast_reservation'},
    'catalog_items': {
        'ix_catalog_items_inventory_menu_item_id',
        'ix_catalog_items_inventory_variant_id',
    },
}


def _initial_tables():
    return [table for table in Base.metadata.sorted_tables if table.name not in POST_INITIAL_TABLES]


def upgrade():
    bind = op.get_bind()
    removed_indexes = []
    for table_name, index_names in POST_INITIAL_INDEXES.items():
        table = Base.metadata.tables.get(table_name)
        if table is None:
            continue
        for index in list(table.indexes):
            if index.name in index_names:
                table.indexes.remove(index)
                removed_indexes.append((table, index))
    removed = []
    for table_name, column_names in POST_INITIAL_COLUMNS.items():
        table = Base.metadata.tables.get(table_name)
        if table is None:
            continue
        for column_name in column_names:
            column = table.columns.get(column_name)
            if column is not None:
                table._columns.remove(column)
                removed.append((table, column))
    try:
        Base.metadata.create_all(bind=bind, tables=_initial_tables())
    finally:
        for table, column in removed:
            table.append_column(column)
        for table, index in removed_indexes:
            table.indexes.add(index)


def downgrade():
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, tables=_initial_tables())
