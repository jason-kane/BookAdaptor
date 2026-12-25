"""Let a season be a comedy: running jokes, the part a scene has in them, its visual gag, and lines a character might say.

Only StoryBuilder's own tables change. Columns are added with defaults, so a
service still running the previous code can go on reading and adding. Seasons
already started get the new, empty parts; nothing in them is altered. Their
saved shape asks for a worker that knows about jokes, so an older one never
writes a scene without them.

Revision ID: 0014
Revises: 0013
"""
import json

from alembic import op
import sqlalchemy as sa

revision = '0014'
down_revision = '0013'
branch_labels = depends_on = None

SLOT = {'key': 'comedy', 'label': 'How the comedy works', 'section': 'story', 'asked': False,
        'question': 'If this is a comedy, how do its jokes work?',
        'hint': 'Leave it empty if it isn’t one. Otherwise say what a joke here needs, and how much of the story has to '
                'serve one.'}
SECTION = {'title': 'Running jokes', 'label': 'Running joke', 'add': 'a joke', 'role': 'joke',
           'sort': 'a joke meant to come back through the season'}
STARTED = ("SELECT id, structure FROM stories WHERE template = 'episodes' AND template_version = {} "
           "AND structure ? 'slots' FOR UPDATE")


def _save(db, story, structure, version):
    db.execute(sa.text('UPDATE stories SET structure = CAST(:structure AS jsonb), template_version = :version '
                       'WHERE id = :id'), {'structure': json.dumps(structure), 'version': version, 'id': story})


def _setups_tab(structure):
    return next(tab for tab in structure['tabs'] if 'setup' in tab.get('sections', ()))


def upgrade():
    op.add_column('story_entries', sa.Column('lines', sa.Text(), server_default='', nullable=False))
    op.add_column('story_entries', sa.Column('always', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    op.add_column('story_beats', sa.Column('gag', sa.Text(), server_default='', nullable=False))
    op.add_column('story_beats', sa.Column('gag_state', sa.Text(), server_default='missing', nullable=False))
    op.add_column('story_beats', sa.Column('gag_origin', sa.Text(), nullable=True))
    op.create_check_constraint(op.f('ck_story_beats_gag_state'), 'story_beats',
                               "gag_state IN ('missing', 'suggested', 'yours')")
    op.create_check_constraint(op.f('ck_story_beats_gag_origin'), 'story_beats',
                               "gag_origin IN ('person', 'ai') OR gag_origin IS NULL")
    op.add_column('story_beat_entries', sa.Column('part', sa.Text(), nullable=True))
    op.add_column('story_beat_entries', sa.Column('note', sa.Text(), server_default='', nullable=False))
    op.add_column('story_beat_entries', sa.Column('state', sa.Text(), server_default='yours', nullable=False))
    op.create_check_constraint(op.f('ck_story_beat_entries_part'), 'story_beat_entries',
                               "part IN ('setup', 'whole', 'delivery', 'callback') OR part IS NULL")
    op.create_check_constraint(op.f('ck_story_beat_entries_state'), 'story_beat_entries',
                               "state IN ('suggested', 'yours')")
    db = op.get_bind()
    for story, structure in db.execute(sa.text(STARTED.format(2))).all():
        structure['scene'].update(comedy='entry:comedy', lines='character')
        structure['slots'].append(SLOT)
        structure['sections']['joke'] = SECTION
        tab = _setups_tab(structure)
        tab['sections'], tab['title'] = ['joke', *tab['sections']], 'Jokes, setups, and open questions'
        structure['worker'] = 3
        _save(db, story, structure, 3)
        db.execute(sa.text(
            "INSERT INTO story_entries (id, story_id, section, slot, position) SELECT gen_random_uuid(), :id, 'story', "
            "'comedy', coalesce(max(position), -1) + 1 FROM story_entries WHERE story_id = :id"), {'id': story})


def downgrade():
    db = op.get_bind()
    for story, structure in db.execute(sa.text(STARTED.format(3))).all():
        structure['scene'].pop('comedy', None)
        structure['scene'].pop('lines', None)
        structure['slots'] = [slot for slot in structure['slots'] if slot['key'] != 'comedy']
        structure['sections'].pop('joke', None)
        tab = _setups_tab(structure)
        tab['sections'], tab['title'] = [name for name in tab['sections'] if name != 'joke'], 'Setups and open questions'
        structure['worker'] = 2
        _save(db, story, structure, 2)
        db.execute(sa.text("DELETE FROM story_entries WHERE story_id = :id AND (slot = 'comedy' OR section = 'joke')"),
                   {'id': story})
    for name, table in (('state', 'story_beat_entries'), ('part', 'story_beat_entries'), ('gag_origin', 'story_beats'),
                        ('gag_state', 'story_beats')):
        op.drop_constraint(op.f(f'ck_{table}_{name}'), table, type_='check')
    for table, columns in (('story_entries', ('always', 'lines')), ('story_beat_entries', ('state', 'note', 'part')),
                           ('story_beats', ('gag_origin', 'gag_state', 'gag'))):
        for column in columns:
            op.drop_column(table, column)
