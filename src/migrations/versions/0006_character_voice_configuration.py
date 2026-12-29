"""Normalize character voice configuration and preserve existing selections.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = '0006'
down_revision = '0005'
branch_labels = depends_on = None


def upgrade():
    op.create_table('character_kokoro_configs',
        sa.Column('character_id', UUID(), sa.ForeignKey('characters.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('gender', sa.Text(), nullable=False, server_default='all'),
        sa.Column('language', sa.Text(), nullable=False, server_default='all'),
        sa.Column('accent', sa.Text(), nullable=False, server_default='all'))
    op.create_table('character_kokoro_voices',
        sa.Column('character_id', UUID(), sa.ForeignKey('character_kokoro_configs.character_id', ondelete='CASCADE'), primary_key=True),
        sa.Column('position', sa.Integer(), primary_key=True),
        sa.Column('voice_id', sa.Text(), nullable=False),
        sa.Column('weight', sa.Numeric(), nullable=False),
        sa.UniqueConstraint('character_id', 'voice_id'),
        sa.CheckConstraint("weight >= 0 AND weight < 'Infinity'::numeric", name="valid_voice_weight"))
    op.create_table('elevenlabs_voices',
        sa.Column('voice_id', sa.Text(), primary_key=True),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_table('character_elevenlabs_configs',
        sa.Column('character_id', UUID(), sa.ForeignKey('characters.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('voice_id', sa.Text(), sa.ForeignKey('elevenlabs_voices.voice_id', ondelete='RESTRICT')),
        sa.Column('model_id', sa.Text(), nullable=False, server_default='eleven_v4'),
        sa.Column('stability', sa.Numeric(), nullable=False, server_default='.5'),
        sa.Column('similarity_boost', sa.Numeric(), nullable=False, server_default='.75'),
        sa.CheckConstraint('stability BETWEEN 0 AND 1', name='valid_stability'),
        sa.CheckConstraint('similarity_boost BETWEEN 0 AND 1', name='valid_similarity_boost'))
    # Use the same validated boundary as new writes; fail transactionally on
    # invalid legacy records rather than silently discarding a voice selection.
    from sqlalchemy.orm import Session, load_only
    from artifact_editor.db.models import Character
    from artifact_editor.db.voices import write_voice
    with Session(bind=op.get_bind(), join_transaction_mode='create_savepoint') as session, session.begin():
        for character in session.scalars(sa.select(Character).options(
                # The current model has columns that later revisions add.
                load_only(Character.attributes, Character.tts_engine))).all():
            record = dict(character.attributes or {})
            record['tts_engine'] = character.tts_engine or record.get('tts_engine') or 'kokoro'
            write_voice(character, record, session, importing=True)
        session.flush()


def downgrade():
    from sqlalchemy.orm import Session, load_only
    from artifact_editor.db.models import Character
    from artifact_editor.db.voices import read_voice
    with Session(bind=op.get_bind(), join_transaction_mode='create_savepoint') as session, session.begin():
        for character in session.scalars(sa.select(Character).options(
                # The current model has columns that later revisions add.
                load_only(Character.attributes, Character.tts_engine))).all():
            character.attributes = {**(character.attributes or {}), **read_voice(character)}
        session.flush()
    for table in ('character_elevenlabs_configs', 'elevenlabs_voices', 'character_kokoro_voices', 'character_kokoro_configs'):
        op.drop_table(table)
