"""Let StoryBuilder stories use different templates. Only StoryBuilder's own tables change.

Every story that exists becomes the short story it already is. Columns are added
with defaults and rules are only loosened, so a service still running the
previous code can go on reading and adding short stories.

Going back is refused by the database while a story from a longer template
exists, because the earlier tables can't hold one.

Revision ID: 0012
Revises: 0011
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = '0012'
down_revision = '0011'
branch_labels = depends_on = None

NEW_KINDS = "kind IN ('sort_intake', 'suggest', 'plan_season', 'plan_part', 'summary', 'check')"


def _replace(table, name, rule):
    op.drop_constraint(op.f(f'ck_{table}_{name}'), table, type_='check')
    op.create_check_constraint(op.f(f'ck_{table}_{name}'), table, rule)


def upgrade():
    op.add_column('stories', sa.Column('template', sa.Text(), server_default='classic', nullable=False))
    op.add_column('stories', sa.Column('template_version', sa.Integer(), server_default='1', nullable=False))
    op.add_column('stories', sa.Column('structure', JSONB(), nullable=True))
    op.add_column('story_entries', sa.Column('payoff', sa.Text(), server_default='', nullable=False))
    op.add_column('story_entries', sa.Column('planted_in', sa.Integer(), nullable=True))
    op.add_column('story_entries', sa.Column('pays_off_in', sa.Integer(), nullable=True))
    op.add_column('story_chapters', sa.Column('summary_text_hash', sa.Text(), nullable=True))
    op.add_column('story_chapters', sa.Column('checked_text_hash', sa.Text(), nullable=True))
    op.add_column('story_chapters', sa.Column('checked_by', sa.Text(), nullable=True))
    op.add_column('story_chapters', sa.Column('problems', JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False))
    op.drop_constraint(op.f('ck_story_entries_section'), 'story_entries', type_='check')
    _replace('story_beats', 'chapter', 'chapter > 0')
    _replace('story_chapters', 'number', 'number > 0')
    _replace('story_jobs', 'kind', NEW_KINDS)


def downgrade():
    _replace('story_jobs', 'kind', "kind IN ('sort_intake', 'suggest')")
    _replace('story_chapters', 'number', 'number BETWEEN 1 AND 3')
    _replace('story_beats', 'chapter', 'chapter BETWEEN 1 AND 3')
    op.create_check_constraint(op.f('ck_story_entries_section'), 'story_entries',
                               "section IN ('story', 'character', 'world', 'thread')")
    for column in ('problems', 'checked_by', 'checked_text_hash', 'summary_text_hash'):
        op.drop_column('story_chapters', column)
    for column in ('pays_off_in', 'planted_in', 'payoff'):
        op.drop_column('story_entries', column)
    for column in ('structure', 'template_version', 'template'):
        op.drop_column('stories', column)
