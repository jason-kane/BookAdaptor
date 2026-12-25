"""Let StoryBuilder jobs use a hosted text service, and record what it costs.

Only StoryBuilder's own tables are touched. The new column has a default, so a
worker still running older code can go on reading and updating its jobs.

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = '0010'
down_revision = '0009'
branch_labels = depends_on = None


def upgrade():
    op.add_column('story_jobs', sa.Column('provider', sa.Text(), server_default='local', nullable=False))
    op.create_check_constraint(op.f('ck_story_jobs_provider'), 'story_jobs', "provider IN ('local', 'hosted')")

    op.create_table('story_settings',
        sa.Column('key', sa.Text(), nullable=False),
        sa.Column('value', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('key', name=op.f('pk_story_settings')))

    # No foreign key: deleting a story must not lower the month's total.
    op.create_table('story_model_calls',
        sa.Column('job_id', UUID(), nullable=False),
        sa.Column('model', sa.Text(), nullable=False),
        sa.Column('prompt_tokens', sa.Integer(), nullable=True),
        sa.Column('completion_tokens', sa.Integer(), nullable=True),
        sa.Column('cost_usd', sa.Numeric(precision=14, scale=8), nullable=False),
        sa.Column('basis', sa.Text(), nullable=False),
        sa.Column('id', UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("basis IN ('reserved', 'estimated', 'reported')", name=op.f('ck_story_model_calls_basis')),
        sa.CheckConstraint('cost_usd >= 0', name=op.f('ck_story_model_calls_cost_not_negative')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_story_model_calls')))
    op.create_index(op.f('ix_story_model_calls_job_id'), 'story_model_calls', ['job_id'], unique=False)
    op.create_index('ix_story_model_calls_created_at', 'story_model_calls', ['created_at'], unique=False)


def downgrade():
    op.drop_table('story_model_calls')
    op.drop_table('story_settings')
    op.drop_constraint(op.f('ck_story_jobs_provider'), 'story_jobs', type_='check')
    op.drop_column('story_jobs', 'provider')
