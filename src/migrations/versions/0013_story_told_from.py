"""Let a scene say whose perspective it is told from. Only StoryBuilder's own tables change.

Columns are added with defaults, so a service still running the previous code
can go on reading and adding scenes. Seasons already started get the new field
too: the only change to their saved shape is the setting that shows it.

Revision ID: 0013
Revises: 0012
"""
from alembic import op
import sqlalchemy as sa

revision = '0013'
down_revision = '0012'
branch_labels = depends_on = None


def upgrade():
    op.add_column('story_beats', sa.Column('told_from', sa.Text(), server_default='', nullable=False))
    op.add_column('story_beats', sa.Column('told_from_state', sa.Text(), server_default='missing', nullable=False))
    op.add_column('story_beats', sa.Column('told_from_origin', sa.Text(), nullable=True))
    op.create_check_constraint(op.f('ck_story_beats_told_from_state'), 'story_beats',
                               "told_from_state IN ('missing', 'suggested', 'yours')")
    op.create_check_constraint(op.f('ck_story_beats_told_from_origin'), 'story_beats',
                               "told_from_origin IN ('person', 'ai') OR told_from_origin IS NULL")
    op.execute("UPDATE stories SET structure = jsonb_set(structure, '{scene,told_from}', 'true'), template_version = 2 "
               "WHERE template = 'episodes' AND template_version = 1 AND structure ? 'scene'")


def downgrade():
    op.execute("UPDATE stories SET structure = structure #- '{scene,told_from}', template_version = 1 "
               "WHERE template = 'episodes' AND template_version = 2 AND structure ? 'scene'")
    op.drop_constraint(op.f('ck_story_beats_told_from_origin'), 'story_beats', type_='check')
    op.drop_constraint(op.f('ck_story_beats_told_from_state'), 'story_beats', type_='check')
    for column in ('told_from_origin', 'told_from_state', 'told_from'):
        op.drop_column('story_beats', column)
