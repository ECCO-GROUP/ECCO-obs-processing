"""Add the listing's name, modified time, and size to granule.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("granule", schema=None) as batch_op:
        batch_op.add_column(sa.Column("name", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("modified", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("size", sa.Integer(), nullable=True))
    # Until a move is recorded, a Granule is listed under its own id.
    op.execute("UPDATE granule SET name = id")
    with op.batch_alter_table("granule", schema=None) as batch_op:
        batch_op.alter_column("name", existing_type=sa.String(), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("granule", schema=None) as batch_op:
        batch_op.drop_column("size")
        batch_op.drop_column("modified")
        batch_op.drop_column("name")
