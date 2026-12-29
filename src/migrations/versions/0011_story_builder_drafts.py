"""Add StoryBuilder's drafted prose. New tables only; no existing table is changed.

Revision ID: 0011
Revises: 0010
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = '0011'
down_revision = '0010'
branch_labels = depends_on = None


def upgrade():
    op.create_table('story_drafts',
        sa.Column('beat_id', UUID(), nullable=False),
        sa.Column('number', sa.Integer(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('origin', sa.Text(), nullable=False),
        sa.Column('invented', JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column('plan_revision', sa.Integer(), nullable=False),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("origin IN ('person', 'ai')", name=op.f('ck_story_drafts_origin')),
        sa.ForeignKeyConstraint(['beat_id'], ['story_beats.id'], name=op.f('fk_story_drafts_beat_id_story_beats'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_drafts')),
        sa.UniqueConstraint('beat_id', 'number', name=op.f('uq_story_drafts_beat_id_number')))

    op.create_table('story_draft_runs',
        sa.Column('story_id', UUID(), nullable=False),
        sa.Column('scope', sa.Text(), nullable=False),
        sa.Column('provider', sa.Text(), nullable=False),
        sa.Column('state', sa.Text(), server_default='queued', nullable=False),
        sa.Column('current', sa.Text(), server_default='', nullable=False),
        sa.Column('message', sa.Text(), server_default='', nullable=False),
        sa.Column('worker', sa.Text(), nullable=True),
        sa.Column('deadline', sa.DateTime(timezone=True), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("provider IN ('local', 'hosted')", name=op.f('ck_story_draft_runs_provider')),
        sa.CheckConstraint("state IN ('queued', 'running', 'complete', 'failed', 'cancelled')", name=op.f('ck_story_draft_runs_state')),
        sa.ForeignKeyConstraint(['story_id'], ['stories.id'], name=op.f('fk_story_draft_runs_story_id_stories'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_draft_runs')))
    op.create_index(op.f('ix_story_draft_runs_story_id'), 'story_draft_runs', ['story_id'], unique=False)
    op.create_index('uq_story_draft_runs_active', 'story_draft_runs', ['story_id'], unique=True,
                    postgresql_where=sa.text("state IN ('queued', 'running')"))


def downgrade():
    op.drop_table('story_draft_runs')
    op.drop_table('story_drafts')
