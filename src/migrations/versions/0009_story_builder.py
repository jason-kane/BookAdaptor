"""Add the StoryBuilder tables. Existing tables are neither changed nor referenced.

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = '0009'
down_revision = '0008'
branch_labels = depends_on = None


def upgrade():
    op.create_table('stories',
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('working_title', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('intake_text', sa.Text(), nullable=False),
        sa.Column('book_author', sa.Text(), nullable=False),
        sa.Column('book_title', sa.Text(), nullable=False),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_stories')))

    op.create_table('story_beats',
        sa.Column('story_id', UUID(), nullable=False),
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('chapter', sa.Integer(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('target_words', sa.Integer(), nullable=False),
        sa.Column('book_text_hash', sa.Text(), nullable=True),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('value', sa.Text(), server_default='', nullable=False),
        sa.Column('state', sa.Text(), server_default='missing', nullable=False),
        sa.Column('origin', sa.Text(), nullable=True),
        sa.Column('evidence', sa.Text(), nullable=True),
        sa.Column('revision', sa.Integer(), server_default='0', nullable=False),
        sa.CheckConstraint("origin IN ('person', 'ai') OR origin IS NULL", name=op.f('ck_story_beats_origin')),
        sa.CheckConstraint("state IN ('missing', 'suggested', 'yours')", name=op.f('ck_story_beats_state')),
        sa.CheckConstraint('chapter BETWEEN 1 AND 3', name=op.f('ck_story_beats_chapter')),
        sa.CheckConstraint('target_words > 0', name=op.f('ck_story_beats_target_words_positive')),
        sa.ForeignKeyConstraint(['story_id'], ['stories.id'], name=op.f('fk_story_beats_story_id_stories'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_beats')),
        sa.UniqueConstraint('story_id', 'key', name=op.f('uq_story_beats_story_id_key')))
    op.create_index(op.f('ix_story_beats_story_id'), 'story_beats', ['story_id'], unique=False)

    op.create_table('story_chapters',
        sa.Column('story_id', UUID(), nullable=False),
        sa.Column('number', sa.Integer(), nullable=False),
        sa.Column('book_text_hash', sa.Text(), nullable=True),
        sa.Column('book_text_seen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('number BETWEEN 1 AND 3', name=op.f('ck_story_chapters_number')),
        sa.ForeignKeyConstraint(['story_id'], ['stories.id'], name=op.f('fk_story_chapters_story_id_stories'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_chapters')),
        sa.UniqueConstraint('story_id', 'number', name=op.f('uq_story_chapters_story_id_number')))
    op.create_index(op.f('ix_story_chapters_story_id'), 'story_chapters', ['story_id'], unique=False)

    op.create_table('story_entries',
        sa.Column('story_id', UUID(), nullable=False),
        sa.Column('section', sa.Text(), nullable=False),
        sa.Column('slot', sa.Text(), nullable=True),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('name', sa.Text(), server_default='', nullable=False),
        sa.Column('name_state', sa.Text(), server_default='missing', nullable=False),
        sa.Column('name_origin', sa.Text(), nullable=True),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('value', sa.Text(), server_default='', nullable=False),
        sa.Column('state', sa.Text(), server_default='missing', nullable=False),
        sa.Column('origin', sa.Text(), nullable=True),
        sa.Column('evidence', sa.Text(), nullable=True),
        sa.Column('revision', sa.Integer(), server_default='0', nullable=False),
        sa.CheckConstraint("name_origin IN ('person', 'ai') OR name_origin IS NULL", name=op.f('ck_story_entries_name_origin')),
        sa.CheckConstraint("name_state IN ('missing', 'suggested', 'yours')", name=op.f('ck_story_entries_name_state')),
        sa.CheckConstraint("origin IN ('person', 'ai') OR origin IS NULL", name=op.f('ck_story_entries_origin')),
        sa.CheckConstraint("section IN ('story', 'character', 'world', 'thread')", name=op.f('ck_story_entries_section')),
        sa.CheckConstraint("state IN ('missing', 'suggested', 'yours')", name=op.f('ck_story_entries_state')),
        sa.ForeignKeyConstraint(['story_id'], ['stories.id'], name=op.f('fk_story_entries_story_id_stories'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_entries')),
        sa.UniqueConstraint('story_id', 'slot', name=op.f('uq_story_entries_story_id_slot')))
    op.create_index(op.f('ix_story_entries_story_id'), 'story_entries', ['story_id'], unique=False)

    op.create_table('story_jobs',
        sa.Column('story_id', UUID(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('target', sa.Text(), server_default='', nullable=False),
        sa.Column('state', sa.Text(), server_default='queued', nullable=False),
        sa.Column('revisions', JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('message', sa.Text(), server_default='', nullable=False),
        sa.Column('worker', sa.Text(), nullable=True),
        sa.Column('deadline', sa.DateTime(timezone=True), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("kind IN ('sort_intake', 'suggest')", name=op.f('ck_story_jobs_kind')),
        sa.CheckConstraint("state IN ('queued', 'running', 'complete', 'failed', 'cancelled', 'discarded')", name=op.f('ck_story_jobs_state')),
        sa.ForeignKeyConstraint(['story_id'], ['stories.id'], name=op.f('fk_story_jobs_story_id_stories'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_jobs')))
    op.create_index(op.f('ix_story_jobs_story_id'), 'story_jobs', ['story_id'], unique=False)
    op.create_index('uq_story_jobs_active', 'story_jobs', ['story_id', 'kind', 'target'], unique=True, postgresql_where=sa.text("state IN ('queued', 'running')"))

    op.create_table('story_questions',
        sa.Column('story_id', UUID(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('target', sa.Text(), nullable=False),
        sa.Column('prompt', sa.Text(), server_default='', nullable=False),
        sa.Column('outcome', sa.Text(), nullable=True),
        sa.Column('answer', sa.Text(), nullable=True),
        sa.Column('proposal', sa.Text(), nullable=True),
        sa.Column('evidence', sa.Text(), nullable=True),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("kind IN ('gap', 'mirror', 'contradiction')", name=op.f('ck_story_questions_kind')),
        sa.CheckConstraint("outcome IN ('answered', 'skipped', 'handed_over') OR outcome IS NULL", name=op.f('ck_story_questions_outcome')),
        sa.ForeignKeyConstraint(['story_id'], ['stories.id'], name=op.f('fk_story_questions_story_id_stories'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_questions')),
        sa.UniqueConstraint('story_id', 'position', name=op.f('uq_story_questions_story_id_position')))
    op.create_index(op.f('ix_story_questions_story_id'), 'story_questions', ['story_id'], unique=False)

    op.create_table('story_beat_entries',
        sa.Column('beat_id', UUID(), nullable=False),
        sa.Column('entry_id', UUID(), nullable=False),
        sa.ForeignKeyConstraint(['beat_id'], ['story_beats.id'], name=op.f('fk_story_beat_entries_beat_id_story_beats'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['entry_id'], ['story_entries.id'], name=op.f('fk_story_beat_entries_entry_id_story_entries'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('beat_id', 'entry_id', name=op.f('pk_story_beat_entries')))
    op.create_index(op.f('ix_story_beat_entries_entry_id'), 'story_beat_entries', ['entry_id'], unique=False)


def downgrade():
    for table in ('story_beat_entries', 'story_questions', 'story_jobs', 'story_entries',
                  'story_chapters', 'story_beats', 'stories'):
        op.drop_table(table)
