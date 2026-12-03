"""Add age and gender to characters.

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    # Existing character rows have no values for these new attributes. Empty
    # defaults keep them valid and allow older insert paths to keep working.
    op.add_column(
        "characters",
        sa.Column("age", sa.Text(), server_default="", nullable=False),
    )
    op.add_column(
        "characters",
        sa.Column("gender", sa.Text(), server_default="", nullable=False),
    )


def downgrade():
    op.drop_column("characters", "gender")
    op.drop_column("characters", "age")
