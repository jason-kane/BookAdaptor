"""Keep a scene's film script with its draft.

One new column on StoryBuilder's own table. It is empty for prose, and a
service still running the previous code never sees it.

Revision ID: 0016
Revises: 0015
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0016'
down_revision = '0015'
branch_labels = depends_on = None


def upgrade():
    op.add_column('story_drafts', sa.Column('script', postgresql.JSONB(none_as_null=True), nullable=True))


def downgrade():
    op.drop_column('story_drafts', 'script')
