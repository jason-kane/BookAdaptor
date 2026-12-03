"""Add the character pronunciation year filter.

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = depends_on = None


def upgrade():
    op.add_column('characters', sa.Column('pronunciation_filter', sa.Integer(), nullable=True,
                                        server_default='2000'))
    op.execute("""UPDATE characters
        SET pronunciation_filter = NULLIF(attributes->>'pronunciation_filter', '')::integer
        WHERE attributes ? 'pronunciation_filter'""")
    op.execute("UPDATE characters SET attributes = attributes - 'pronunciation_filter'")


def downgrade():
    op.execute("""UPDATE characters SET attributes = attributes ||
        jsonb_build_object('pronunciation_filter', pronunciation_filter)""")
    op.drop_column('characters', 'pronunciation_filter')
