"""Require a personal password after new staff accounts or temporary resets."""
import sqlalchemy as sa
from alembic import op

revision = "0014_staff_password_change"
down_revision = "0013_generic_selling_rules"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("must_change_password", sa.Boolean(), nullable=False,
                                    server_default=sa.false()))


def downgrade():
    pending = op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM users WHERE must_change_password)"
    )).scalar_one()
    if pending:
        raise RuntimeError("Cannot remove required password changes while staff have temporary passwords.")
    op.drop_column("users", "must_change_password")
