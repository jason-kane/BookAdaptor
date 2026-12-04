"""Consolidate and enforce book-owned character identities.

Revision ID: 0008
Revises: 0007
"""
from alembic import op
import json
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'
branch_labels = depends_on = None


def _consolidate(connection):
    """Merge duplicate tags before adding the final unique constraint."""
    groups = connection.execute(sa.text("""
        SELECT book_id, tag
        FROM characters
        GROUP BY book_id, tag
        HAVING count(*) > 1
        ORDER BY book_id, tag
    """)).all()
    for book_id, tag in groups:
        rows = connection.execute(sa.text("""
            SELECT c.id, c.chapter_id, c.name, c.description, c.aliases, c.age, c.gender,
                   c.reference_asset_id, c.attributes, c.pronunciation_filter, c.tts_engine,
                   c.created_at, ch.number AS chapter_number
            FROM characters c
            LEFT JOIN chapters ch ON ch.id = c.chapter_id
            WHERE c.book_id = :book_id AND c.tag = :tag
            ORDER BY (c.chapter_id IS NOT NULL), ch.number NULLS FIRST, c.created_at, c.id
            FOR UPDATE OF c
        """), {"book_id": book_id, "tag": tag}).mappings().all()
        survivor = rows[0]
        survivor_id = survivor["id"]
        conflicts = {}
        for field in ("name", "description", "age", "gender", "pronunciation_filter",
                      "reference_asset_id", "tts_engine"):
            values = []
            for row in rows:
                value = row[field]
                if value not in (None, "", 2000 if field == "pronunciation_filter" else object()) and value not in values:
                    values.append(value)
            if len(values) > 1:
                conflicts[field] = [str(value) if field == "reference_asset_id" else value for value in values]
            if field == "reference_asset_id":
                chosen = survivor[field] or next((row[field] for row in rows[1:] if row[field]), None)
            elif field == "pronunciation_filter":
                chosen = survivor[field] if survivor[field] not in (None, 2000) else next(
                    (row[field] for row in rows[1:] if row[field] not in (None, 2000)), survivor[field])
            else:
                chosen = survivor[field] or next((row[field] for row in rows[1:] if row[field]), survivor[field])
            if chosen is not None:
                connection.execute(sa.text(f"UPDATE characters SET {field} = :value WHERE id = :id"),
                                   {"value": chosen, "id": survivor_id})
        aliases = []
        attributes = {}
        for row in rows:
            row_aliases = row["aliases"] or (row["attributes"] or {}).get("alias", [])
            if isinstance(row_aliases, str):
                row_aliases = [row_aliases]
            for value in row_aliases:
                if value not in aliases:
                    aliases.append(value)
        for row in reversed(rows):
            attributes.update(row["attributes"] or {})
        connection.execute(sa.text("""UPDATE characters SET aliases = CAST(:aliases AS jsonb),
            attributes = CAST(:attributes AS jsonb) WHERE id = :id"""),
            {"aliases": json.dumps(aliases),
             "attributes": json.dumps(attributes), "id": survivor_id})
        for row in rows[1:]:
            source_id = row["id"]
            connection.execute(sa.text("UPDATE phrases SET speaker_id = :target WHERE speaker_id = :source"),
                               {"target": survivor_id, "source": source_id})
            # Preserve non-overlapping image reference metadata. Overlapping
            # values stay with the surviving association and are captured as a conflict.
            connection.execute(sa.text("""DELETE FROM image_characters src USING image_characters dst
                WHERE src.character_id = :source AND dst.character_id = :target
                  AND src.image_id = dst.image_id"""), {"source": source_id, "target": survivor_id})
            connection.execute(sa.text("UPDATE image_characters SET character_id = :target WHERE character_id = :source"),
                               {"target": survivor_id, "source": source_id})
            # A duplicate's normalized voice config is used only when the
            # survivor has no corresponding configuration.
            for table in ("character_kokoro_configs", "character_elevenlabs_configs"):
                target_config = connection.execute(sa.text(f"SELECT * FROM {table} WHERE character_id = :id"),
                                                   {"id": survivor_id}).mappings().first()
                source_config = connection.execute(sa.text(f"SELECT * FROM {table} WHERE character_id = :id"),
                                                   {"id": source_id}).mappings().first()
                if target_config and source_config:
                    target_value = {key: value for key, value in target_config.items() if key != "character_id"}
                    source_value = {key: value for key, value in source_config.items() if key != "character_id"}
                    if target_value != source_value:
                        conflicts.setdefault(table, [target_value]).append(source_value)
                connection.execute(sa.text(f"""UPDATE {table} SET character_id = :target
                    WHERE character_id = :source AND NOT EXISTS
                    (SELECT 1 FROM {table} WHERE character_id = :target)"""),
                    {"target": survivor_id, "source": source_id})
            connection.execute(sa.text("DELETE FROM characters WHERE id = :id"), {"id": source_id})
        if conflicts:
            connection.execute(sa.text("""UPDATE characters SET attributes = attributes ||
                jsonb_build_object('character_merge_conflicts', CAST(:conflicts AS jsonb)) WHERE id = :id"""),
                {"conflicts": json.dumps(conflicts, default=str), "id": survivor_id})


def upgrade():
    connection = op.get_bind()
    _consolidate(connection)
    connection.execute(sa.text("""UPDATE characters SET attributes =
        attributes - 'is_global' - 'chapter_id' - 'alias'"""))
    connection.execute(sa.text("UPDATE characters SET chapter_id = NULL WHERE chapter_id IS NOT NULL"))
    op.drop_table('chapter_characters')
    op.drop_index('uq_characters_chapter_tag', table_name='characters', postgresql_where=sa.text('chapter_id IS NOT NULL'))
    op.drop_index('uq_characters_book_tag', table_name='characters', postgresql_where=sa.text('chapter_id IS NULL'))
    op.drop_index('ix_characters_chapter_id', table_name='characters')
    op.drop_constraint('fk_characters_chapter_id_chapters', 'characters', type_='foreignkey')
    op.drop_column('characters', 'chapter_id')
    op.create_unique_constraint('uq_characters_book_tag', 'characters', ['book_id', 'tag'])


def downgrade():
    op.drop_constraint('uq_characters_book_tag', 'characters', type_='unique')
    op.add_column('characters', sa.Column('chapter_id', sa.Uuid(), nullable=True))
    op.create_foreign_key('fk_characters_chapter_id_chapters', 'characters', 'chapters', ['chapter_id'], ['id'], ondelete='CASCADE')
    op.create_index('ix_characters_chapter_id', 'characters', ['chapter_id'], unique=False)
    op.create_index('uq_characters_book_tag', 'characters', ['book_id', 'tag'], unique=True, postgresql_where=sa.text('chapter_id IS NULL'))
    op.create_index('uq_characters_chapter_tag', 'characters', ['chapter_id', 'tag'], unique=True, postgresql_where=sa.text('chapter_id IS NOT NULL'))
    op.create_table('chapter_characters',
        sa.Column('chapter_id', sa.Uuid(), nullable=False),
        sa.Column('character_id', sa.Uuid(), nullable=False),
        sa.Column('overrides', sa.JSON(), nullable=False, server_default='{}'),
        sa.ForeignKeyConstraint(['chapter_id'], ['chapters.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['character_id'], ['characters.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('chapter_id', 'character_id'))
