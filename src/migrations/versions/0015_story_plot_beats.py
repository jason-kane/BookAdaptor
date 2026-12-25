"""List the plot beats in each scene, to measure how full an episode is.

One new table that belongs to StoryBuilder. Nothing that exists is changed, so
a service still running the previous code is not affected.

Revision ID: 0015
Revises: 0014
"""
from alembic import op
import sqlalchemy as sa

revision = '0015'
down_revision = '0014'
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        'story_plot_beats',
        sa.Column('beat_id', sa.UUID(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('size', sa.Text(), nullable=False),
        sa.Column('outline_hash', sa.Text(), nullable=False),
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('value', sa.Text(), server_default='', nullable=False),
        sa.Column('state', sa.Text(), server_default='missing', nullable=False),
        sa.Column('origin', sa.Text(), nullable=True),
        sa.Column('evidence', sa.Text(), nullable=True),
        sa.Column('revision', sa.Integer(), server_default='0', nullable=False),
        sa.CheckConstraint("kind IN ('season', 'episode', 'both')", name=op.f('ck_story_plot_beats_kind')),
        sa.CheckConstraint("size IN ('small', 'medium', 'large')", name=op.f('ck_story_plot_beats_size')),
        sa.CheckConstraint("state IN ('missing', 'suggested', 'yours')", name=op.f('ck_story_plot_beats_state')),
        sa.CheckConstraint("origin IN ('person', 'ai') OR origin IS NULL", name=op.f('ck_story_plot_beats_origin')),
        sa.ForeignKeyConstraint(['beat_id'], ['story_beats.id'], name=op.f('fk_story_plot_beats_beat_id_story_beats'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_plot_beats')))
    op.create_index(op.f('ix_story_plot_beats_beat_id'), 'story_plot_beats', ['beat_id'])


def downgrade():
    op.drop_table('story_plot_beats')
