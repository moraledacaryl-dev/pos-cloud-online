"""Persist immutable creation request digest for safe retries."""
import sqlalchemy as sa
from alembic import op

revision = "0015_order_create_idempotency"
down_revision = "0014_staff_password_change"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pos_orders", sa.Column("creation_payload_digest", sa.String(64), nullable=True))


def downgrade():
    existing = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM pos_orders WHERE creation_payload_digest IS NOT NULL)"
    )).scalar_one()
    if existing:
        raise RuntimeError("Cannot remove active order creation retry identities.")
    op.drop_column("pos_orders", "creation_payload_digest")
