"""StoryBuilder against a disposable PostgreSQL schema, a temporary Library, and a fake model."""
from contextlib import contextmanager
import json
import os
import re
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

pytest.importorskip('sqlalchemy')
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from artifact_editor.db import Base, models  # noqa: F401  Registers the application tables.
from story_builder import (books, catalog, comedy, drafting, estimate, fullness, jobs, live, providers, render, replace, steps, store, usage,
                           worker, writing)
from story_builder.models import DraftRun, ModelCall, StoryJob

ROOT = Path(__file__).resolve().parents[1]
STORY_TABLES = {'stories', 'story_entries', 'story_beats', 'story_beat_entries', 'story_chapters',
                'story_questions', 'story_jobs', 'story_settings', 'story_model_calls', 'story_drafts',
                'story_draft_runs', 'story_plot_beats'}
CLASSIC = catalog.structure('classic')
NOTES = 'Mara keeps the lighthouse. She is too proud to ask for help. The sea takes the lamp.'


@pytest.fixture(autouse=True)
def prose(monkeypatch):
    """Every template is written as prose here, as it is without a ``script.toml``. Scripts have their own tests."""
    monkeypatch.setattr(catalog, '_script', lambda key: None)
    monkeypatch.setattr(catalog, '_loaded', {})


def migrate(engine, action, revision=''):
    config = Config(str(ROOT / 'src/alembic.ini'))
    with engine.begin() as connection:
        config.attributes['connection'] = connection
        getattr(command, action)(*(config, revision) if revision else (config,))


@pytest.fixture(scope='module')
def engine():
    url = os.environ.get('BOOKADAPTOR_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Set BOOKADAPTOR_TEST_DATABASE_URL for PostgreSQL integration tests')
    url = url.replace('postgresql://', 'postgresql+psycopg://', 1)
    schema = 'test_story_' + uuid4().hex
    admin = create_engine(url, isolation_level='AUTOCOMMIT', poolclass=NullPool)
    with admin.connect() as connection:
        connection.execute(CreateSchema(schema))
    engine = create_engine(url, poolclass=NullPool, connect_args={'options': f'-csearch_path={schema}'})
    try:
        # Start from the application's tables as they were just before StoryBuilder.
        Base.metadata.create_all(engine, tables=[table for name, table in Base.metadata.tables.items()
                                                 if name not in STORY_TABLES])
        migrate(engine, 'stamp', '0008')
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        admin.dispose()


def test_migration_adds_only_story_tables_and_comes_off_cleanly(engine):
    before = set(inspect(engine).get_table_names())
    migrate(engine, 'upgrade', 'head')
    added = set(inspect(engine).get_table_names()) - before
    assert added == STORY_TABLES
    for table in added:
        assert {key['referred_table'] for key in inspect(engine).get_foreign_keys(table)} <= STORY_TABLES
    migrate(engine, 'check')
    migrate(engine, 'downgrade', '0009')
    # A worker still running the previous code adds and reads jobs without knowing the new column.
    with engine.begin() as db:
        story, job = uuid4(), uuid4()
        db.execute(text("INSERT INTO stories (id, title, intake_text, book_author, book_title) "
                        "VALUES (:id, 'Old', 'Old', 'A', 'B')"), {'id': story})
        db.execute(text("INSERT INTO story_jobs (id, story_id, kind, deadline) VALUES (:id, :story, 'sort_intake', now())"),
                   {'id': job, 'story': story})
    migrate(engine, 'upgrade', 'head')
    with engine.begin() as db:
        assert db.scalar(text('SELECT provider FROM story_jobs')) == 'local'
        db.execute(text("UPDATE story_jobs SET state = 'complete'"))
        db.execute(text('DELETE FROM stories'))
    migrate(engine, 'downgrade', '0011')
    # So does a service from before templates, whose stories become short stories.
    with engine.begin() as db:
        db.execute(text("INSERT INTO stories (id, title, intake_text, book_author, book_title) "
                        "VALUES (:id, 'Old', 'Old', 'A', 'B')"), {'id': uuid4()})
    migrate(engine, 'upgrade', 'head')
    with engine.begin() as db:
        assert tuple(db.execute(text('SELECT template, template_version, structure FROM stories')).one()) == ('classic', 1, None)
        db.execute(text('DELETE FROM stories'))
    # A season started earlier gets what scenes can say now, and loses only that on the way back.
    migrate(engine, 'downgrade', '0012')
    shape, season = before_comedy(), uuid4()
    with engine.begin() as db:
        db.execute(text("INSERT INTO stories (id, title, intake_text, book_author, book_title, template, structure) "
                        "VALUES (:id, 'Season', 'Old', 'A', 'B', 'episodes', CAST(:shape AS jsonb))"),
                   {'id': season, 'shape': json.dumps(shape)})
        db.execute(text("INSERT INTO story_entries (id, story_id, section, position, value) VALUES (:id, :story, 'fact', 7, 'F')"),
                   {'id': uuid4(), 'story': season})
    found, rows = (text('SELECT template_version, structure FROM stories'),
                   text('SELECT section, slot, position, value, state FROM story_entries ORDER BY position'))
    for _ in range(2):
        migrate(engine, 'upgrade', 'head')
        with engine.connect() as db:
            version, structure = db.execute(found).one()
            assert [tuple(row) for row in db.execute(rows)] == [
                ('fact', None, 7, 'F', 'missing'), ('story', 'comedy', 8, '', 'missing')]
        now = catalog.sized(catalog.load('episodes'))
        assert version == catalog.load('episodes').version == 3
        assert {slot['key']: slot for slot in structure.pop('slots')} == {slot['key']: slot for slot in now.pop('slots')}
        assert structure == now  # An old season ends up with the shape a new one starts with.
        migrate(engine, 'downgrade', '0012')
        with engine.connect() as db:
            assert tuple(db.execute(found).one()) == (1, shape)
            assert [tuple(row) for row in db.execute(rows)] == [('fact', None, 7, 'F', 'missing')]
    with engine.begin() as db:
        db.execute(text('DELETE FROM stories'))
    migrate(engine, 'downgrade', '0008')
    assert set(inspect(engine).get_table_names()) == before
    migrate(engine, 'upgrade', 'head')


def before_comedy():
    """The episodes shape as a season saved it before scenes had "Told from", jokes, or sample lines."""
    shape = catalog.sized(catalog.load('episodes'))
    for name in ('told_from', 'comedy', 'lines'):
        del shape['scene'][name]
    del shape['sections']['joke']
    shape['slots'] = [slot for slot in shape['slots'] if slot['key'] != 'comedy']
    tab = next(tab for tab in shape['tabs'] if tab['name'] == 'setups')
    tab['title'], tab['sections'] = 'Setups and open questions', ['setup', 'open']
    return {**shape, 'worker': 2}


class FakeRedis:
    def __init__(self):
        self.values, self.lists, self.published = {}, {}, []

    def get(self, key): return self.values.get(key)
    def mget(self, *keys): return [self.values.get(key) for key in keys]
    def set(self, key, value, **_): self.values[key] = value
    def exists(self, key): return key in self.values
    def delete(self, *keys): [self.values.pop(key, None) for key in keys]
    def lpush(self, key, value): self.lists.setdefault(key, []).insert(0, value)
    def lrange(self, key, *_): return list(self.lists.get(key, []))
    def lrem(self, key, _, value): self.lists[key] = [item for item in self.lists.get(key, []) if item != value]
    def hvals(self, key): return []
    def scan_iter(self, *_, **__): return iter(())
    def publish(self, channel, value): self.published.append((channel, json.loads(value)))
    def close(self): pass


@pytest.fixture
def library(engine, tmp_path, monkeypatch):
    import const
    migrate(engine, 'upgrade', 'head')

    @contextmanager
    def scope(**_):
        with Session(engine, expire_on_commit=False) as session, session.begin():
            yield session
    for module in (store, jobs, usage):
        monkeypatch.setattr(module, 'session_scope', scope)
    monkeypatch.setattr('artifact_editor.db.session_scope', scope)
    monkeypatch.setattr('artifact_editor.db.session.get_engine', lambda *_: engine)
    for name in ('LIBRARY_DIR', 'SHELF_DIR', 'STORAGE_DIR'):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(const, name, str(tmp_path / name))
    locks = tmp_path / 'locks'
    locks.mkdir()
    monkeypatch.setenv('LIBRARY_LOCK_DIR', str(locks))
    return tmp_path / 'LIBRARY_DIR' / 'Jason Kane'


@pytest.fixture
def client(monkeypatch):
    fake = FakeRedis()
    fake.values.update({jobs.INSTANCE_KEY: 'one', jobs.READY_KEY: 'one', jobs.DRAFTS_KEY: 'one',
                        jobs.VERSION_KEY: f'one:{jobs.VERSION}'})
    monkeypatch.setattr(jobs, 'redis_connection', lambda: fake)
    monkeypatch.setattr(jobs, 'remove_queued_job', lambda *_: {'state': 'queue_removed'})
    monkeypatch.setattr('styler.queue_history.publish_queue_event',
                        lambda client, channel, event: client.publish(channel, json.dumps(event)))
    return fake


@pytest.fixture
def story(library):
    store.set_provider('local')
    return store.create(NOTES, 'Test Lamp')


def item(story_id, ref):
    with store.reading(story_id) as story:
        found = store.find_item(story, ref)
        return found.value, found.state, found.origin


def state_of(engine, job_id):
    with Session(engine) as db:
        return db.scalar(select(StoryJob.state).where(StoryJob.id == job_id))


# The book

def test_a_story_gets_an_empty_book_and_keeps_its_words(story, library):
    assert json.loads((library / 'Test Lamp/config.json').read_text()) == {'story_id': str(story)}
    assert [path.name for path in (library / 'Test Lamp').iterdir()] == ['config.json']
    with store.reading(story) as found:
        assert (found.intake_text, found.working_title) == (NOTES, False)
        assert (len(found.beats), len(found.chapters)) == (15, 3)


def test_a_taken_title_is_refused_in_any_case_and_untitled_stories_get_numbers(story, library):
    with pytest.raises(books.BookError):
        store.create('Another', 'test lamp')
    assert len(list(library.iterdir())) == 1
    store.create('One'), store.create('Two')
    assert {path.name for path in library.iterdir()} == {'Test Lamp', 'Untitled story', 'Untitled story 2'}


def test_a_failed_save_leaves_no_folder(library, monkeypatch):
    monkeypatch.setattr(store, 'session_scope', lambda: (_ for _ in ()).throw(RuntimeError('down')))
    with pytest.raises(RuntimeError):
        store.create('An idea', 'Never')
    assert not (library / 'Never').exists()


def test_the_book_is_found_after_a_rename_and_missed_after_deletion(story, library):
    (library / 'Test Lamp').rename(library / 'Moved')
    assert books.find_book(story, 'Jason Kane', 'Test Lamp') == books.BookLink('linked', 'Jason Kane', 'Moved')
    (library / 'Moved/config.json').unlink()
    assert books.find_book(story, 'Jason Kane', 'Moved').state == 'missing'


def test_changing_the_title_renames_only_an_empty_book(story, library):
    link = books.find_book(story, 'Jason Kane', 'Test Lamp')
    with store.changing(story) as found:
        store.rename(found, 'Second Lamp', link)
    assert (library / 'Second Lamp').is_dir() and not (library / 'Test Lamp').exists()
    (library / 'Second Lamp/chapter').mkdir()
    with store.changing(story) as found:
        store.rename(found, 'Third Lamp', books.find_book(story, 'Jason Kane', 'Second Lamp'))
        assert (found.title, found.book_title) == ('Third Lamp', 'Second Lamp')


def test_the_book_shows_the_whole_title(library):
    whole = 'Lamp: Keeper of Light, Finder of Boats'
    story = store.create('An idea', whole)
    folder = library / 'Lamp: Keeper of Light Finder of Boats'
    shown = lambda: json.loads((folder / 'config.json').read_text()).get('pretty_title')
    link = books.find_book(story, 'Jason Kane', folder.name)
    assert (link.state, shown()) == ('linked', whole)
    (folder / 'chapter').mkdir()

    def rename(title):
        with store.changing(story) as found:
            store.rename(found, title, link)
            assert (found.title, found.book_title) == (title, folder.name)
    with books.storage.book_lock('Jason Kane', folder.name):  # As a running job holds it.
        rename('Lamp, Relit')
    assert shown() == 'Lamp, Relit'
    rename(folder.name)
    assert shown() is None
    config = json.loads((folder / 'config.json').read_text())
    (folder / 'config.json').write_text(json.dumps(config | {'pretty_title': 'My own', 'kept': 1}))
    rename('Lamp, Again')
    assert shown() == 'My own' and json.loads((folder / 'config.json').read_text())['kept'] == 1


def test_deleting_a_story_keeps_its_book(story, library):
    store.delete(story)
    assert json.loads((library / 'Test Lamp/config.json').read_text()) == {}
    with pytest.raises(store.NotFound), store.reading(story):
        pass


# Ownership

def test_keeping_a_suggestion_keeps_its_origin_and_editing_changes_it(story):
    with store.changing(story) as found:
        store.apply_result(found, 'beat:catalyst', 'A storm breaks the lamp')
    assert item(story, 'beat:catalyst') == ('A storm breaks the lamp', 'suggested', 'ai')
    with store.changing(story) as found:
        store.keep(found, 'beat:catalyst')
    assert item(story, 'beat:catalyst')[1:] == ('yours', 'ai')
    with store.changing(story) as found:
        store.save_item(found, 'beat:catalyst', 'A storm breaks the glass')
    assert item(story, 'beat:catalyst')[1:] == ('yours', 'person')
    with store.changing(story) as found:
        store.save_item(found, 'beat:catalyst', '  ')
    assert item(story, 'beat:catalyst') == ('', 'missing', None)


def test_the_model_cannot_change_yours_and_disagreement_is_asked_once(story):
    with store.changing(story) as found:
        store.save_item(found, 'entry:setting', 'An island')
        for _ in range(2):
            store.apply_result(found, 'entry:setting', 'A desert', replace=True)
        assert [question.proposal for question in store.open_questions(found)[:2]] == ['A desert', '']
    assert item(story, 'entry:setting') == ('An island', 'yours', 'person')
    with store.changing(story) as found:
        store.settle(found, store.open_questions(found)[0].key, 'mine')
        store.apply_result(found, 'entry:setting', 'a  desert')
        assert store.open_questions(found)[0].proposal == ''
    assert item(story, 'entry:setting')[0] == 'An island'


def test_an_edit_from_an_old_copy_is_refused(story):
    with store.changing(story) as found:
        store.save_item(found, 'entry:want', 'Keep the light', revision=0)
    with pytest.raises(store.Changed), store.changing(story) as found:
        store.save_item(found, 'entry:want', 'Leave', revision=0)
    assert item(story, 'entry:want')[0] == 'Keep the light'


def test_answer_skip_and_hand_over(story):
    with store.changing(story) as found:
        first = store.open_questions(found)[0]
        store.answer(found, first.key, 'The keeper', name='Mara')
        want = store.open_questions(found)[0]
        assert want.target == 'entry:want'
        store.skip(found, want.key)
        flaw = store.open_questions(found)[0]
        assert store.hand_over(found, flaw.key) == 'entry:flaw'
        assert store.handed_over(found) == {'entry:flaw'}
        assert store.open_questions(found)[-1].key == want.key
        assert [row.outcome for row in found.questions] == ['answered', 'skipped', 'handed_over']


# Model jobs

SORTED = {
    'items': [
        {'target': 'entry:main_character', 'name': 'Mara', 'value': 'A keeper', 'quote': 'mara keeps the lighthouse'},
        {'target': 'entry:flaw', 'name': '', 'value': 'Pride', 'quote': 'She is too proud to ask for help'},
        {'target': 'entry:opposition', 'name': 'Captain Voss', 'value': 'A smuggler', 'quote': 'Voss the smuggler'},
        {'target': 'new:thread', 'name': '', 'value': 'The lost lamp', 'quote': 'The sea takes the lamp'},
    ],
    'contradictions': [],
}


def run(client, job_id, answer, calls=None):
    task = json.loads(next(raw for raw in client.lists[jobs.PRIORITY_QUEUE] if str(job_id) in raw))

    def model(_client, prompt, **options):
        if calls is not None:
            calls.append((prompt, options))
        found = answer() if callable(answer) else answer
        return found if isinstance(found, str) else json.dumps(found)
    jobs.run_job(client, task, complete=model)
    return task


def test_sorting_marks_quoted_words_yours_and_invented_ones_suggested(engine, story, client):
    calls = []
    job_id = jobs.submit(client, story, 'sort_intake')
    task = run(client, job_id, SORTED, calls)
    assert task['provider'] == 'llama_context' and task['priority'] and NOTES not in json.dumps(task)
    assert calls[0][1]['service'] == 'llama_context'
    assert item(story, 'entry:main_character') == ('Mara keeps the lighthouse', 'yours', 'person')
    assert item(story, 'entry:opposition') == ('A smuggler', 'suggested', 'ai')
    with store.reading(story) as found:
        assert store.find_item(found, 'entry:main_character').name_state == 'yours'
        assert store.find_item(found, 'entry:opposition').name_state == 'suggested'
        assert found.intake_text == NOTES
        assert [entry.value for entry in found.entries if entry.section == 'thread'] == ['The sea takes the lamp']
    # Delivered again, it does nothing.
    run(client, job_id, SORTED, calls)
    assert len(calls) == 1 and state_of(engine, job_id) == 'complete'


def test_asking_twice_returns_the_same_job(story, client):
    assert jobs.submit(client, story, 'suggest', 'entry:want') == jobs.submit(client, story, 'suggest', 'entry:want')
    assert len(client.lists[jobs.PRIORITY_QUEUE]) == 1


@pytest.mark.parametrize('when', ['before', 'during'])
def test_a_result_is_dropped_if_the_person_got_there_first(engine, story, client, when):
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')

    def edit():
        with store.changing(story) as found:
            store.save_item(found, 'entry:want', 'Mine')
        return {'name': '', 'value': 'Theirs'}
    if when == 'before':
        edit()
    run(client, job_id, edit)
    assert item(story, 'entry:want') == ('Mine', 'yours', 'person')
    assert state_of(engine, job_id) == 'discarded'


def test_a_cancelled_job_never_reaches_the_model(engine, story, client):
    job_id, calls = jobs.submit(client, story, 'suggest', 'entry:want'), []
    jobs.cancel(client, story, job_id)
    run(client, job_id, {'name': '', 'value': 'x'}, calls)
    assert calls == [] and state_of(engine, job_id) == 'cancelled' and item(story, 'entry:want')[1] == 'missing'


def test_an_unreadable_answer_is_asked_again_once_then_fails_and_can_be_retried(engine, story, client):
    job_id, calls = jobs.submit(client, story, 'suggest', 'entry:want'), []
    run(client, job_id, 'nonsense', calls)
    assert len(calls) == 2 and state_of(engine, job_id) == 'failed'
    again = jobs.retry(client, story, job_id)
    run(client, again, {'name': '', 'value': 'To be needed'})
    assert item(story, 'entry:want') == ('To be needed', 'suggested', 'ai')


def test_nothing_is_queued_until_this_worker_says_it_is_ready(story, client):
    client.values[jobs.INSTANCE_KEY] = 'restarted'
    with pytest.raises(jobs.NotReady):
        jobs.submit(client, story, 'sort_intake')
    assert client.lists == {}


def test_a_restarted_worker_settles_the_job_it_lost(engine, story, client):
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')
    with Session(engine) as db, db.begin():
        job = db.get(StoryJob, job_id)
        job.state, job.worker = 'running', 'one'
    client.values[jobs.INSTANCE_KEY] = 'two'
    jobs.announce_worker(client)
    assert state_of(engine, job_id) == 'failed' and jobs.ready(client)


# Hosted jobs

def settings(**values):
    return providers.Settings(**{'key': 'sk-stand-in', 'base_url': 'https://openrouter.ai/api/v1', 'model': 'test/model',
                                 'limit': 5.0, 'timeout': 5.0, 'reasoning': 'low', 'prompt_price': 0.5,
                                 'completion_price': 2.0, **values})


def reply(value, cost=0.0012, **choice):
    content = value if isinstance(value, str) else json.dumps(value)
    return httpx.Response(200, json={
        'choices': [{'message': {'content': content}, 'finish_reason': 'stop', **choice}],
        'usage': {'prompt_tokens': 900, 'completion_tokens': 40, 'cost': cost}})


GOOD = {'name': '', 'value': 'To be needed'}


@pytest.fixture
def hosted(engine, story, client):
    """A running story_worker with a key, and a service that answers from a list."""
    with Session(engine) as db, db.begin():
        db.query(ModelCall).delete()
    store.set_provider('hosted')
    worker.announce(client, settings(), 'worker-1')

    class Service:
        sent, waits = [], []

        def run(self, job_id, *answers, **changes):
            left = list(answers)

            def handle(request):
                self.sent.append(request)
                found = left.pop(0)
                if callable(found):
                    found = found()
                if isinstance(found, Exception):
                    raise found
                return found
            jobs.run_hosted(client, str(job_id), settings(**changes), 'worker-1', sleep=self.waits.append,
                            http=httpx.Client(transport=httpx.MockTransport(handle)))
    service = Service()
    service.sent, service.waits = [], []
    return service


def calls_of(engine, job_id):
    with Session(engine) as db:
        return [(call.basis, float(call.cost_usd)) for call in db.scalars(
            select(ModelCall).where(ModelCall.job_id == job_id).order_by(ModelCall.created_at))]


def message_of(engine, job_id):
    with Session(engine) as db:
        return db.scalar(select(StoryJob.message).where(StoryJob.id == job_id))


def test_a_hosted_job_uses_its_own_queue_and_records_its_cost(engine, story, client, hosted):
    client.values.pop(jobs.READY_KEY)  # The GPU worker being away makes no difference.
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')
    assert client.lists == {jobs.HOSTED_QUEUE: [str(job_id)]}
    hosted.run(job_id, reply(GOOD))
    assert item(story, 'entry:want') == ('To be needed', 'suggested', 'ai')
    body = json.loads(hosted.sent[0].content)
    assert str(hosted.sent[0].url) == 'https://openrouter.ai/api/v1/chat/completions'
    assert body['provider']['data_collection'] == 'deny' and body['provider']['require_parameters'] is True
    assert body['response_format']['type'] == 'json_schema' and body['response_format']['json_schema']['strict'] is True
    assert 'maxLength' not in json.dumps(body)
    assert calls_of(engine, job_id) == [('reported', 0.0012)]
    # Delivered twice, it is not paid for twice.
    hosted.run(job_id)
    assert len(hosted.sent) == 1
    store.delete(story)
    assert float(usage.month_total()) == 0.0012
    assert client.lists == {jobs.HOSTED_QUEUE: [str(job_id)]}


def test_openrouter_options_are_not_sent_to_other_services():
    body = providers.request_body(settings(base_url='https://text.example/v1'), '', '', {}, 'x', 5)
    assert 'provider' not in body and 'reasoning' not in body


@pytest.mark.parametrize('code, words, tries, charged', [
    (401, 'rejected the key', 1, 0), (402, 'out of credit', 1, 0), (404, 'no provider', 1, 0),
    (429, 'busy', 3, 0), (500, 'isn’t working', 3, 0), (504, 'isn’t working', 3, 3)])
def test_service_errors_are_explained_and_retried_only_when_useful(engine, story, client, hosted, code, words, tries, charged):
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')
    hosted.run(job_id, *[httpx.Response(code, json={'error': {'code': code, 'message': 'SECRET STORY'}})] * tries)
    assert len(hosted.sent) == tries and state_of(engine, job_id) == 'failed'
    assert words in message_of(engine, job_id) and 'SECRET' not in message_of(engine, job_id)
    # Only a request that may have been carried out stays counted.
    assert [basis for basis, _ in calls_of(engine, job_id)] == ['reserved'] * charged


def test_a_busy_service_is_waited_for_and_then_answers(engine, story, client, hosted):
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')
    busy = httpx.Response(429, headers={'Retry-After': '7'}, json={})
    inside = httpx.Response(200, json={'error': {'code': 502, 'message': 'x'}, 'choices': []})
    hosted.run(job_id, busy, inside, reply(GOOD))
    assert hosted.waits == [7.0, 4.0] and state_of(engine, job_id) == 'complete'
    job_id = jobs.submit(client, story, 'suggest', 'entry:flaw')
    hosted.run(job_id, httpx.Response(429, headers={'Retry-After': '3600'}, json={}))
    assert 'busy' in message_of(engine, job_id)


def test_timeouts_and_refused_connections(engine, story, client, hosted):
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')
    hosted.run(job_id, *[httpx.ReadTimeout('slow')] * 3)
    assert 'too long' in message_of(engine, job_id)
    assert [basis for basis, _ in calls_of(engine, job_id)] == ['reserved'] * 3
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')
    hosted.run(job_id, *[httpx.ConnectError('down')] * 3)
    assert calls_of(engine, job_id) == [] and state_of(engine, job_id) == 'failed'


@pytest.mark.parametrize('bad', [
    lambda: reply('nonsense'), lambda: reply({'value': 4}), lambda: reply(''), lambda: reply(GOOD, finish_reason='length'),
    lambda: httpx.Response(200, text='<html>'), lambda: httpx.Response(200, json={'choices': []})])
def test_a_malformed_answer_is_asked_again_once(engine, story, client, hosted, bad):
    job_id = jobs.submit(client, story, 'suggest', 'entry:want')
    hosted.run(job_id, bad, bad)
    assert len(hosted.sent) == 2 and 'couldn’t be read' in message_of(engine, job_id)
    assert len(calls_of(engine, job_id)) == 2
    hosted.run(jobs.submit(client, story, 'suggest', 'entry:want'), bad, reply(GOOD))
    assert item(story, 'entry:want')[0] == 'To be needed'


def test_the_monthly_limit_stops_work_before_anything_is_sent(engine, story, client, hosted):
    first = jobs.submit(client, story, 'suggest', 'entry:want')
    hosted.run(first, limit=0.001)
    assert hosted.sent == [] and '$0.00 doesn’t leave room' in message_of(engine, first)
    hosted.run(jobs.submit(client, story, 'suggest', 'entry:want'), reply(GOOD, cost=5))
    with pytest.raises(jobs.NotReady, match='limit of \\$5.00'):
        jobs.submit(client, story, 'suggest', 'entry:flaw')
    with Session(engine) as db, db.begin():
        db.execute(text("UPDATE story_model_calls SET created_at = created_at - interval '32 days'"))
    assert usage.month_total() == 0 and jobs.ai_help(client).ready


def test_without_a_key_or_a_worker_nothing_is_queued_and_nothing_moves_to_local(story, client, hosted, web, monkeypatch):
    monkeypatch.delenv(providers.KEY_NAME, raising=False)
    worker.announce(client, providers.Settings.from_env(), 'worker-1')
    url = f'/story-builder/{story}/items/entry:want/suggest'
    assert providers.KEY_NAME in web.post(url, headers=HTMX, data={'provider': 'hosted'}).get_data(as_text=True)
    client.values.pop(jobs.HOSTED_KEY)
    assert 'story_worker' in web.post(url, headers=HTMX, data={'provider': 'hosted'}).get_data(as_text=True)
    assert client.lists == {}


def test_a_page_showing_local_cannot_send_a_story_outside(story, client, hosted, web):
    html = web.post(f'/story-builder/{story}/items/entry:want/suggest', headers=HTMX,
                    data={'provider': 'local'}).get_data(as_text=True)
    assert 'switched to Hosted' in html and client.lists == {}


def test_switching_back_to_local_uses_the_gpu_queue(story, client, hosted, web):
    html = web.post(f'/story-builder/{story}/ai', headers=HTMX, data={'provider': 'local'}).get_data(as_text=True)
    assert 'value="local"' in html and store.provider() == 'local'
    assert (jobs.EVENTS, {'story_id': None}) in client.published
    jobs.submit(client, story, 'suggest', 'entry:want', 'local')
    assert list(client.lists) == [jobs.PRIORITY_QUEUE]
    web.post(f'/story-builder/{story}/ai', headers=HTMX, data={'provider': 'elsewhere'})
    assert store.provider() == 'local'


def test_each_provider_recovers_only_its_own_jobs(engine, story, client, hosted):
    running = jobs.submit(client, story, 'suggest', 'entry:want')
    with Session(engine) as db, db.begin():
        job = db.get(StoryJob, running)
        job.state, job.worker, job.started_at = 'running', 'worker-1', jobs._now()
    waiting = jobs.submit(client, story, 'suggest', 'entry:flaw')
    client.values[jobs.INSTANCE_KEY] = 'restarted'
    jobs.announce_worker(client)
    assert state_of(engine, running) == 'running'
    store.set_provider('local')
    gpu = jobs.submit(client, story, 'suggest', 'entry:setting')
    with Session(engine) as db, db.begin():
        job = db.get(StoryJob, gpu)
        job.state, job.worker = 'running', 'restarted'
    client.lists.clear()  # Even if Redis lost the list, the waiting job is found.
    jobs.recover_hosted(client, 'worker-2')
    assert [state_of(engine, one) for one in (running, waiting, gpu)] == ['failed', 'queued', 'running']
    assert client.lists == {jobs.HOSTED_QUEUE: [str(waiting)]}
    jobs.cancel(client, story, waiting)
    assert client.lists[jobs.HOSTED_QUEUE] == []


def test_settings_never_show_the_key_and_refuse_a_plain_connection(monkeypatch):
    monkeypatch.setenv(providers.KEY_NAME, 'sk-very-secret')
    found = providers.Settings.from_env()
    assert not found.problem and 'very-secret' not in repr(found) and found.limit == 5
    monkeypatch.setenv('STORY_HOSTED_BASE_URL', 'http://text.example/v1')
    assert 'https' in providers.Settings.from_env().problem
    monkeypatch.setenv('STORY_HOSTED_MONTHLY_LIMIT_USD', 'nan')
    assert 'LIMIT' in providers.Settings.from_env().problem


# Pages

@pytest.fixture
def web(library, client):
    from flask import Flask
    from jinja2 import FileSystemLoader
    from artifact_editor.websocket_url import websocket_url
    from story_builder.views import bp
    app = Flask('artifact_editor', root_path=str(ROOT / 'src/artifact_editor'))
    # The shared navigation bar also shows a panel that belongs to Styler.
    app.jinja_loader = FileSystemLoader([ROOT / 'src/artifact_editor/templates', ROOT / 'src/styler/templates'])
    app.jinja_env.globals['websocket_url'] = websocket_url
    app.register_blueprint(bp, url_prefix='/story-builder')
    app.config['PROPAGATE_EXCEPTIONS'] = True  # Show a test what broke, not a page saying something did.
    return app.test_client()


HTMX = {'HX-Request': 'true'}
NASTY = '<script>alert(1)</script>" hx-get="/x'


def test_pages_open_directly_and_escape_everything(web, client):
    client.values.clear()
    response = web.post('/story-builder/new', data={'notes': NASTY, 'title': 'Test <b>'})
    assert response.status_code == 303
    url = response.location
    web.post(f'{url}questions/answer', data={'key': 'gap:entry:main_character', 'answer': NASTY, 'name': NASTY})
    web.post(f'{url}entries', data={'section': 'thread', 'name': NASTY, 'value': NASTY})
    for path in (url, f'{url}items/entry:main_character', f'{url}title', f'{url}entries/new?section=world',
                 '/story-builder/', '/story-builder/new'):
        page = web.get(path)
        assert page.status_code == 200, path
        html = page.get_data(as_text=True)
        assert '<!DOCTYPE html>' in html
        assert '<script>alert' not in html and '" hx-get="/x' not in html and 'Test <b>' not in html
    assert web.get(f'/story-builder/{uuid4()}/').status_code == 404


def test_new_story_saves_genres_for_the_linked_book(web, library):
    from types import SimpleNamespace

    from artifact_editor.genres import load_book_genres, prompt_guidance

    url = '/story-builder/new'
    data = {'title': 'Extra Innings', 'genres': ['drama', 'litrpg', 'baseball', 'drama']}
    incomplete = web.post(url, data=data)
    assert incomplete.status_code == 400
    assert '<wa-option value="baseball" selected>Baseball</wa-option>' in incomplete.get_data(as_text=True)
    assert '<wa-option value="litrpg" selected>LitRPG</wa-option>' in incomplete.get_data(as_text=True)
    invalid = web.post(url, data={**data, 'notes': NOTES, 'genres': ['unknown']})
    assert invalid.status_code == 400
    assert not library.exists()

    response = web.post(url, data={**data, 'notes': NOTES})
    assert response.status_code == 303
    book = SimpleNamespace(bookdir=f'{library.name}/Extra Innings')
    selected = load_book_genres(book)
    assert selected == ['baseball', 'drama', 'litrpg']
    assert 'Baseball context' in prompt_guidance(selected)


def test_an_answer_returns_the_next_question_and_only_the_changed_parts(web, story, client):
    html = web.post(f'/story-builder/{story}/questions/answer', headers=HTMX, data={
        'key': 'gap:entry:main_character', 'answer': 'A keeper', 'name': 'Mara', 'revision': '0'}).get_data(as_text=True)
    assert 'What does the main character want?' in html
    assert 'id="story-section-character"' in html and 'id="story-progress"' in html
    assert 'story-card-beat-midpoint' not in html and '<html' not in html
    # The question panel is the reply itself, so it must not also be sent out of band.
    assert html.count('id="story-question"') == 1


def test_a_clash_keeps_what_was_typed(web, story, client):
    url = f'/story-builder/{story}/items/entry:want'
    web.post(url, headers=HTMX, data={'value': 'First', 'revision': '0'})
    html = web.post(url, headers=HTMX, data={'value': 'Second', 'revision': '0'}).get_data(as_text=True)
    assert 'value="Second"' in html and 'First' in html
    assert item(story, 'entry:want')[0] == 'First'


def test_a_reconnecting_page_gets_a_full_snapshot_then_only_changes(story, client):
    from simple_websocket import ConnectionClosed
    sent, events = [], []

    class Socket:
        def receive(self, timeout=None):
            if len(sent) == 2:
                raise ConnectionClosed()
        def send(self, text): sent.append(json.loads(text))

    class PubSub:
        def subscribe(self, *_): pass
        def close(self): pass
        def get_message(self, **_):
            with store.changing(story) as found:
                store.save_item(found, 'beat:midpoint', 'The lamp returns')
            return {'type': 'message', 'data': json.dumps({'story_id': str(story)})}
    client.pubsub = PubSub
    live.stream(Socket(), client, story)
    with store.reading(story) as found:
        assert {part['id'] for part in sent[0]['items']} == set(render.fragments(found, jobs.ai_help(client)))
    assert {part['id'] for part in sent[1]['items']} == {'story-card-beat-midpoint', 'story-progress'}


# Prose

def run_of(engine, run_id):
    with Session(engine) as db:
        run = db.get(DraftRun, run_id)
        return run.state, run.current, run.message


def versions(story_id, key):
    with store.reading(story_id) as story:
        return [(draft.number, draft.origin, draft.text) for draft in store.find_item(story, f'beat:{key}').drafts]


class Writer:
    """Stands in for the model: plans and drafts by passage, and can break or be interrupted."""
    def __init__(self, breaks=None):
        self.asked, self.breaks = [], breaks or {}

    def __call__(self, _client, prompt, **options):
        asked = json.loads(prompt)
        if 'write_now' not in asked:
            self.asked.append(('plan', asked['fill_in']['part'], asked))
            return json.dumps({'name': '', 'value': f"Plan for {asked['fill_in']['part']}"})
        part = asked['write_now']['parts'][-1]['part']
        self.asked.append(('draft', part, asked))
        action = self.breaks.pop(part, None)
        if action:
            found = action()
            if found is not None:
                return found
        return json.dumps({'prose': f'# {part}\n\nProse for {part}.', 'invented': [f'A gull in {part}']})

    def drafted(self):
        return [part for kind, part, _ in self.asked if kind == 'draft']


def draft(client, story, scope, writer=None):
    run_id = drafting.submit(client, story, scope)
    writer = writer or Writer()
    task = json.loads(next(raw for raw in client.lists[jobs.PRIORITY_QUEUE] if str(run_id) in raw))
    jobs.run_job(client, task, complete=writer)
    return run_id, writer


def test_a_chapter_is_drafted_in_order_from_the_plan(engine, story, client):
    with store.changing(story) as found:
        store.save_item(found, 'beat:catalyst', 'The lamp goes out')
        store.save_item(found, 'entry:want', 'To be left alone')
    run_id, writer = draft(client, story, 'chapter:1')
    assert run_of(engine, run_id)[0] == 'complete'
    labels = [passage.beat.label for passage in CLASSIC.in_part(1)]
    assert writer.drafted() == labels
    # Only empty beats get a plan, and it stays a suggestion.
    planned = [part for kind, part, _ in writer.asked if kind == 'plan']
    assert CLASSIC.beat['catalyst'].label not in planned and CLASSIC.beat['theme_stated'].label in planned
    assert item(story, 'beat:catalyst') == ('The lamp goes out', 'yours', 'person')
    assert item(story, 'beat:debate')[1:] == ('suggested', 'ai')
    # Earlier prose, settled facts, and open questions all travel with the request.
    last = writer.asked[-1][2]
    assert last['story_so_far'].startswith(f'Prose for {labels[0]}.') and '#' not in last['story_so_far']
    assert {'part': CLASSIC.beat['catalyst'].label, 'name': '', 'text': 'The lamp goes out', 'decided': True} in last['plan']
    assert any('setting' in line.lower() for line in last['left_open'])
    assert last['made_up_earlier'] == [f'A gull in {label}' for label in labels[:-1]]
    assert item(story, 'entry:setting') == ('', 'missing', None)
    total = sum(asked['write_now']['words'] for kind, _, asked in writer.asked if kind == 'draft')
    assert total == 1500


def test_a_failed_run_carries_on_from_the_first_unfinished_passage(engine, story, client):
    labels = [passage.beat.label for passage in CLASSIC.in_part(1)]

    def broken():
        raise RuntimeError('model fell over')
    run_id, first = draft(client, story, 'all', Writer({labels[2]: broken}))
    assert run_of(engine, run_id)[0] == 'failed' and first.drafted() == labels[:3]
    before = versions(story, CLASSIC.passages[0].key)
    _, second = draft(client, story, 'all')
    assert second.drafted() == [passage.beat.label for passage in CLASSIC.passages][2:]
    assert versions(story, CLASSIC.passages[0].key) == before
    with pytest.raises(store.Invalid, match='already drafted'):
        drafting.submit(client, story, 'all')


def test_cancelling_keeps_finished_passages_and_drops_the_one_being_written(engine, story, client):
    keys = [passage.key for passage in CLASSIC.in_part(2)]

    def stop():
        with store.reading(story) as found:
            run_id = drafting.active_run(found).id
        drafting.cancel(client, story, run_id)
    run_id, _ = draft(client, story, 'chapter:2', Writer({CLASSIC.beat[keys[1]].label: stop}))
    assert run_of(engine, run_id)[0] == 'cancelled'
    assert len(versions(story, keys[0])) == 1 and not versions(story, keys[1])


def test_the_ai_never_changes_prose_the_person_wrote(story, client):
    key = CLASSIC.passages[0].key
    draft(client, story, f'beat:{key}')
    draft(client, story, f'beat:{key}')
    assert [number for number, _, _ in versions(story, key)] == [1, 2]
    with store.changing(story) as found:
        with pytest.raises(store.Changed):
            drafting.save(found, key, 'Late', 1)
        drafting.save(found, key, 'My own words.', 2)
    with pytest.raises(store.Invalid, match='You wrote or edited'):
        drafting.submit(client, story, f'beat:{key}')
    _, writer = draft(client, story, 'chapter:1')
    assert CLASSIC.beat[key].label not in writer.drafted()
    assert versions(story, key)[-1] == (3, 'person', 'My own words.')

    # Words typed while the model was writing win as well.
    other = CLASSIC.in_part(3)[0].key

    def typed():
        with store.changing(story) as found:
            drafting.save(found, other, 'Typed meanwhile.', 0)
    draft(client, story, f'beat:{other}', Writer({CLASSIC.beat[other].label: typed}))
    assert versions(story, other) == [(1, 'person', 'Typed meanwhile.')]
    with store.changing(story) as found:
        drafting.bring_back(found, key, 1, 3)
    assert versions(story, key)[-1][:2] == (4, 'ai') and len(versions(story, key)) == 4


def test_drafting_waits_for_a_worker_that_knows_how(story, client, hosted):
    client.values[jobs.HOSTED_KEY] = json.dumps({**json.loads(client.values[jobs.HOSTED_KEY]), 'drafts': False})
    with pytest.raises(jobs.NotReady, match='story_worker is restarted'):
        drafting.submit(client, story, 'all')
    store.set_provider('local')
    client.values.pop(jobs.DRAFTS_KEY)
    with pytest.raises(jobs.NotReady, match='video_worker is restarted'):
        drafting.submit(client, story, 'all')
    assert not client.lists


def test_a_hosted_draft_is_paid_for_and_recovered_by_its_own_worker(engine, story, client, hosted):
    key = CLASSIC.passages[0].key
    run_id = drafting.submit(client, story, f'beat:{key}')
    assert client.lists == {jobs.HOSTED_QUEUE: [f'draft:{run_id}']}
    client.lists.clear()
    jobs.recover_hosted(client, 'worker-1')
    assert client.lists == {jobs.HOSTED_QUEUE: [f'draft:{run_id}']}
    hosted.run(f'draft:{run_id}', reply({'name': '', 'value': 'A lamp'}), reply({'prose': 'It was dark.', 'invented': []}))
    assert versions(story, key) == [(1, 'ai', 'It was dark.')]
    assert len(calls_of(engine, run_id)) == 2
    hosted.run(f'draft:{run_id}')
    assert len(hosted.sent) == 2


# The book

def book_file(library, name, number=1):
    return library / 'Test Lamp' / 'chapter' / f'{number:04}' / 'english' / name


def test_a_chapter_goes_into_the_book_and_never_silently_over_other_text(web, story, client, library):
    url = f'/story-builder/{story}'
    assert 'Draft every passage' in web.post(f'{url}/chapters/1/book', headers=HTMX).get_data(as_text=True)
    assert not (library / 'Test Lamp' / 'chapter' / '0001').exists()
    draft(client, story, 'chapter:1')
    html = web.post(f'{url}/chapters/1/book', headers=HTMX).get_data(as_text=True)
    assert 'This draft is the one put in the book' in html
    first = book_file(library, 'chapter.txt').read_text()
    assert not (library / 'Test Lamp/chapter/0001/config.json').exists()  # The template names its parts, not the writer.
    assert first.startswith(f'Prose for {CLASSIC.passages[0].beat.label}.') and '\n\n' in first
    with store.reading(story) as found:
        assert found.chapters[0].book_text_hash and store.find_item(found, 'beat:catalyst').book_text_hash
        assert not found.chapters[1].book_text_hash

    # Edited in the book: the page says so, asks, and refuses an answer about older text.
    sections = json.loads(book_file(library, 'chapter.sections.json').read_text())
    sections[-1]['ops'] = [{'insert': 'Edited in the book.\n'}]
    book_file(library, 'chapter.sections.json').write_text(json.dumps(sections))
    assert 'was edited after it was put there' in web.get(f'{url}/').get_data(as_text=True)
    asked = web.post(f'{url}/chapters/1/book', headers=HTMX, data={'seen': books.text_hash('older')}).get_data(as_text=True)
    assert 'Edited in the book.' in asked and 'Replace it with this draft' in asked
    assert 'Edited in the book.' in book_file(library, 'chapter.sections.json').read_text()

    replaced = web.post(f'{url}/chapters/1/book', headers=HTMX, data={'seen': books.text_hash('Edited in the book.')})
    assert replaced.headers['HX-Trigger-After-Settle'] == 'story-editor-close'
    assert 'Edited in the book.' not in book_file(library, 'chapter.sections.json').read_text()
    kept = list(book_file(library, books.PREVIOUS).glob('*/chapter.sections.json'))
    assert len(kept) == 1 and 'Edited in the book.' in kept[0].read_text()


def test_the_draft_page_escapes_prose_and_keeps_typed_words_on_a_clash(web, story, client):
    key, url = CLASSIC.passages[0].key, f'/story-builder/{story}'
    web.post(f'{url}/drafts/{key}', headers=HTMX, data={'text': NASTY, 'version': '0'})
    for path in (f'{url}/', f'{url}/drafts/{key}'):
        html = web.get(path).get_data(as_text=True)
        assert '<script>alert' not in html and '" hx-get="/x' not in html
    clash = web.post(f'{url}/drafts/{key}', headers=HTMX, data={'text': 'Second', 'version': '0'})
    assert 'value="Second"' in clash.get_data(as_text=True) and len(versions(story, key)) == 1
    assert web.get(f'{url}/drafts/theme_stated').status_code == 404
    run = web.post(f'{url}/drafts', headers=HTMX, data={'scope': 'all', 'provider': 'local'}).get_data(as_text=True)
    assert 'waiting for the GPU' in run
    assert web.post(f'{url}/title', headers=HTMX, data={'title': 'Test Lantern'}).status_code == 200
    assert web.post(f'{url}/delete').status_code == 303
    assert client.lists[jobs.PRIORITY_QUEUE]  # The fake queue keeps it; the cancelled run is gone with its story.


# Templates

SECRET = 'The keeper lit the false light himself'


@pytest.fixture
def season(library):
    """Three episodes of two scenes. Something planted in the first pays off in the third."""
    store.set_provider('local')
    story_id = store.create('Twelve keepers share one lamp.', 'Test Season', 'episodes',
                            {'count': 3, 'minutes': 5, 'scenes': 2})
    with store.changing(story_id) as story:
        store.save_item(story, 'entry:premise', 'A lamp nobody admits to lighting')
        store.save_item(story, 'beat:part1_scene1', 'The lamp is found lit')
        store.add_entry(story, 'setup', 'The burnt match', 'A burnt match lies on the sill',
                        {'payoff': SECRET, 'planted_in': 1, 'pays_off_in': 3})
        store.add_entry(story, 'open', '', 'Whether the ferry ever comes back')
    return story_id


class Room:
    """Stands in for the model on every kind of request, and keeps what it was sent."""
    def __init__(self, **answers):
        self.asked, self.answers = [], answers

    def __call__(self, _client, prompt, **options):
        asked = json.loads(prompt)
        kind = self.kind(asked)
        self.asked.append((kind, asked))
        found = self.answers.get(kind)
        found = found(asked) if callable(found) else found
        return json.dumps(found or getattr(self, kind)(asked))

    @staticmethod
    def kind(asked):
        for key, kind in (('write_now', 'draft'), ('fill_in', 'suggest'), ('made_up', 'summary'), ('prose', 'check'),
                          ('episode', 'plan_part'), ('episodes', 'plan_season')):
            if key in asked:
                return kind

    @staticmethod
    def draft(asked):
        now = asked['write_now']
        here = f"{now['episode']}.{now['parts'][0]['part']}"
        return {'prose': f'Prose of {here}.', 'invented': [f'A gull in {here}']}

    @staticmethod
    def summary(asked):
        number = asked['episode']['number']
        return {'summary': f'Summary of {number}.', 'facts': [{'fact': f'Settled in {number}', 'provisional': False},
                                                              {'fact': f'Gull in {number}', 'provisional': True}]}

    @staticmethod
    def check(asked):
        return {'problems': []}

    @staticmethod
    def plan_part(asked):
        number = asked['episode']['number']
        return {'title': f'Title {number}', 'outline': f'Outline {number}', 'scenes': [
            {'scene': scene['scene'], 'plan': f"Plan {number}.{scene['scene']}", 'minutes': scene['scene'],
             'plot_beats': []}
            for scene in asked['episode']['scenes']]}

    @staticmethod
    def plan_season(asked):
        return {'episodes': [{'number': row['number'], 'title': f"T{row['number']}", 'purpose': f"P{row['number']}",
                              'outline': f"O{row['number']}"} for row in asked['episodes']],
                'setups': [{'name': 'The bell', 'plant': 'A silent bell', 'payoff': 'It was sold', 'planted_in': 1,
                            'pays_off_in': 2}, {'name': 'Backwards', 'plant': 'x', 'payoff': 'y', 'planted_in': 3,
                                                'pays_off_in': 1}],
                'open_questions': ['Who owns the boat?']}

    def of(self, kind, number=None):
        return [asked for found, asked in self.asked if found == kind
                and (number is None or (asked['write_now'] if kind == 'draft' else asked)['episode']
                     in (number, asked.get('episode')) and asked['episode']['number'] == number)]


def go(client, job_id, room):
    task = json.loads(next(raw for raw in client.lists[jobs.PRIORITY_QUEUE] if str(job_id) in raw))
    jobs.run_job(client, task, complete=room)


def draft_season(client, story_id, scope, room=None):
    room = room or Room()
    run_id = drafting.submit(client, story_id, scope, agreed=True)
    go(client, run_id, room)
    return run_id, room


def test_a_story_remembers_its_template_and_shape(season, story):
    with store.reading(season) as found:
        assert (found.template, found.template_version) == ('episodes', 3)
        assert found.structure['part']['scenes'] == [2, 2, 2] and len(found.beats) == 6 and len(found.chapters) == 3
    with store.reading(story) as found:
        assert found.template == 'classic' and len(found.beats) == 15
    with pytest.raises(store.Invalid):
        store.create('Notes', 'Never', 'nowhere')
    with pytest.raises(store.Invalid):
        store.create('Notes', 'Never', 'episodes', {'count': 99})


def test_a_story_from_before_templates_is_kept_exactly_as_it_was(engine, story):
    with store.changing(story) as found:
        store.save_item(found, 'beat:catalyst', 'The lamp goes out')
    with engine.begin() as db:
        db.execute(text('UPDATE stories SET structure = NULL WHERE id = :id'), {'id': story})
        before = db.scalar(text('SELECT updated_at FROM stories WHERE id = :id'), {'id': story})
    with store.changing(story):
        pass
    with store.reading(story) as found:
        assert found.structure and found.updated_at == before
        assert store.find_item(found, 'beat:catalyst').value == 'The lamp goes out'


def test_what_one_episode_establishes_reaches_the_next_and_secrets_wait(engine, season, client):
    run_id, room = draft_season(client, season, 'parts:1-3')
    assert run_of(engine, run_id)[0] == 'complete'
    assert [kind for kind, _ in room.asked] == ['plan_part', 'draft', 'draft', 'summary', 'check'] * 3
    # The first episode plants it without being told what it means.
    for asked in room.of('draft', 1):
        assert [row['name'] for row in asked['plant_here']] == ['The burnt match'] and not asked['pay_off_here']
        assert asked['earlier_episodes'] == []
    # The second carries it as a secret, and knows the first only by its summary and facts.
    for asked in (*room.of('draft', 2), *room.of('plan_part', 2)):
        assert [row['name'] for row in asked['not_yet']] == ['The burnt match'] and not asked['plant_here']
        assert asked['earlier_episodes'] == [{'episode': 1, 'title': 'Title 1', 'happened': 'Summary of 1.',
                                              'facts': ['Settled in 1', 'Provisional: Gull in 1']}]
    assert room.of('draft', 2)[0]['previous_ending'].startswith('Prose of 1.')
    for number in (1, 2):
        assert SECRET not in json.dumps([room.of(kind, number) for kind in ('plan_part', 'draft')])
        assert SECRET in json.dumps(room.of('check', number))  # So the check can recognise it.
    # The third is told, because that is where it pays off.
    assert all(asked['pay_off_here'][0]['payoff'] == SECRET for asked in room.of('draft', 3))
    third = json.dumps(room.of('draft', 3))
    assert 'Summary of 2.' in third and 'Prose of 1.' not in third
    # What is undecided travels as undecided, never as part of the plan.
    assert all('Whether the ferry ever comes back' in ' '.join(asked['left_open']) for asked in room.of('draft'))
    assert all('ferry' not in json.dumps(asked['season']) for asked in room.of('draft'))


def test_a_secret_can_wait_for_its_scene_and_a_note_can_be_held_back(web, season, client):
    with store.changing(season) as story:
        entry = store.add_entry(story, 'fact', 'Who lit it', 'The cook lit the lamp.')
        entry.pays_off_in = 3
        store.add_entry(story, 'fact', 'The cook', 'The cook is old.  The cook  lit the lamp.\n\nHe sings.')
        burnt = next(row for row in story.entries if row.name == 'The burnt match')
        store.set_links(story, 'part3_scene2', [str(entry.id), str(burnt.id)])
        ref = entry.ref
    _, room = draft_season(client, season, 'parts:1-3')

    def told(asked):
        return SECRET in json.dumps(asked), 'The cook lit the lamp' in json.dumps(asked)
    for number in (1, 2):
        for kind in ('plan_part', 'draft', 'summary'):
            assert {told(asked) for asked in room.of(kind, number)} == {(False, False)}
        assert told(room.of('check', number)[0]) == (True, True)
    # Another note that says it too loses only that sentence, and only until then.
    def cook(asked):
        return next(row['text'] for row in asked['season'] if row['name'] == 'The cook')
    assert cook(room.of('draft', 1)[0]) == 'The cook is old.  He sings.'
    assert cook(room.of('check', 1)[0]) == cook(room.of('draft', 3)[1]) == 'The cook is old.  The cook  lit the lamp.\n\nHe sings.'
    first, last = room.of('draft', 3)
    assert told(first) == (False, False) and [row['name'] for row in first['not_yet']] == ['The burnt match']
    assert told(last) == (True, True) and not last['not_yet']
    assert told(room.of('plan_part', 3)[0]) == (True, True)
    # The page says so, and saving the note's text doesn't let it out.
    assert 'Kept from the AI until episode 3' in web.get(f'/story-builder/{season}/').get_data(as_text=True)
    web.post(f'/story-builder/{season}/items/{ref}', headers=HTMX, data={'value': 'The cook lit it', 'name': 'Who'})
    with store.reading(season) as story:
        assert store.find_item(story, ref).pays_off_in == 3


def test_how_full_an_episode_is_comes_from_its_plot_beats_and_stays_out_of_every_request(web, season, client):
    url = f'/story-builder/{season}'
    with store.changing(season) as story:
        minutes, scenes = catalog.of(story).minutes, [beat.key for beat in story.beats if beat.chapter == 1]
        assert not fullness.parts(story, fullness.settings(story))[0].labels  # Nothing to judge yet.
        for key in scenes:
            store.suggest_plot(story, key, [('XPLOTX happens', 'both', 'medium')])
    # Adding, changing, and removing one answers with the new measure.
    page = web.post(f'{url}/plot/{scenes[0]}', headers=HTMX, data={'value': 'The lamp <goes> out', 'kind': 'season', 'size': 'large'})
    assert page.status_code == 200 and 'id="story-fullness"' in page.text and '&lt;goes&gt;' in page.text
    assert web.post(f'{url}/plot/{scenes[0]}', headers=HTMX, data={'value': ' ', 'kind': 'season', 'size': 'large'}).text.count('Say what happens.') == 1
    with store.changing(season) as story:
        sizes, part = fullness.settings(story)['minutes'], fullness.parts(story, fullness.settings(story))[0]
        half = len(scenes) * sizes['medium'] / 2
        assert (part.season, part.episode, part.empty) == (half + sizes['large'], half, 0)
        assert part.percent == round(100 * (2 * half + sizes['large']) / minutes) == part.season_percent + part.episode_percent
        scene = store.find_item(story, f'beat:{scenes[0]}')
        first, mine = [row.id for row in scene.plot]
        before = scene.revision
        # A new proposal replaces only what was proposed.
        store.suggest_plot(story, scenes[0], [('Something else', 'episode', 'small'), ('the lamp <goes> out', 'both', 'small')])
        assert [(row.value, row.state, row.size) for row in scene.plot] == [
            ('The lamp <goes> out', 'yours', 'large'), ('Something else', 'suggested', 'small')]
        assert scene.revision == before
        other = scene.plot[1].id
    saved = {'value': 'Something else', 'kind': 'season', 'size': 'small', 'revision': 0}
    assert web.post(f'{url}/plot/{scenes[0]}/{other}', headers=HTMX, data=saved).headers['HX-Trigger-After-Settle']
    assert 'This changed while you were editing' in web.post(f'{url}/plot/{scenes[0]}/{other}', headers=HTMX, data=saved).text
    assert web.get(f'{url}/plot/{scenes[1]}/{other}', headers=HTMX).status_code == 404
    # A changed outline says so until the person has looked.
    web.post(f'{url}/items/beat:{scenes[0]}', headers=HTMX, data={'value': 'A new outline'})
    assert 'The outline has changed' in web.get(f'{url}/').text
    web.post(f'{url}/plot/{scenes[0]}/fits', headers=HTMX)
    assert 'The outline has changed' not in web.get(f'{url}/').text
    web.post(f'{url}/plot/{scenes[0]}/{other}/delete', headers=HTMX)
    with store.reading(season) as story:
        (row,) = store.find_item(story, f'beat:{scenes[0]}').plot
        assert (row.state, row.origin) == ('yours', 'person')
    _, room = draft_season(client, season, 'parts:1-2')
    asked = json.dumps([room.of(kind, number) for kind in ('plan_part', 'draft', 'summary', 'check') for number in (1, 2)])
    assert len(asked) > 1000
    assert 'XPLOTX' not in asked and 'goes> out' not in asked


def test_thin_overstuffed_and_lopsided_come_from_the_limits():
    limits = {'thin': 75, 'overstuffed': 110, 'lopsided': 25}
    def labels(season, episode):
        return fullness.Part(1, season, episode, 20, (), limits).labels
    assert labels(8, 7) == labels(11, 11) == ('Comfortable',)
    assert labels(7, 7) == ('Thin',) and labels(12, 11) == ('Overstuffed',)
    assert labels(3, 13) == ('Lopsided: little season plot',) and labels(12, 1) == ('Thin', 'Lopsided: little episode plot')
    assert catalog.plot('classic') is None


def test_planning_fills_what_is_empty_and_never_changes_yours(season, client):
    room = Room()
    go(client, jobs.submit(client, season, 'plan_season'), room)
    with store.changing(season) as found:
        store.save_item(found, 'entry:part2_purpose', 'The keeper is seen')
        assert store.find_item(found, 'entry:part1_purpose').state == 'suggested'
        setups = [(row.name, row.state) for row in found.entries if row.section == 'setup']
        assert setups == [('The burnt match', 'yours'), ('The bell', 'suggested')]  # The backwards one was dropped.
        assert [row.value for row in found.entries if row.section == 'open'][-1] == 'Who owns the boat?'
    go(client, jobs.submit(client, season, 'plan_season'), room)
    assert item(season, 'entry:part2_purpose') == ('The keeper is seen', 'yours', 'person')
    go(client, jobs.submit(client, season, 'plan_part', '1'), room)
    assert item(season, 'beat:part1_scene1') == ('The lamp is found lit', 'yours', 'person')
    assert item(season, 'beat:part1_scene2') == ('Plan 1.2', 'suggested', 'ai')
    with store.reading(season) as found:
        assert sum(row.section == 'setup' for row in found.entries) == 2
        words = [beat.target_words for beat in found.beats if beat.chapter == 1]
        assert sum(words) == 750 and words[0] == 375
    go(client, jobs.submit(client, season, 'plan_part', '2'), room)
    with store.reading(season) as found:
        assert [beat.target_words for beat in found.beats if beat.chapter == 2] == [250, 500]  # Minutes 1 and 2 of 3.


def test_plan_the_scenes_suggests_plot_beats_from_episode_context(engine, web, season, client):
    url = f'/story-builder/{season}'
    first, second = 'part1_scene1', 'part1_scene2'
    mine = 'The keeper counts the steps.'
    event = {'text': 'The lamp is found lit.', 'kind': 'season', 'size': 'small'}
    with store.changing(season) as story:
        store.save_item(story, 'entry:arc', 'The keeper learns what the signals mean.')
        store.add_plot(story, first, mine, 'episode', 'small')
        store.suggest_plot(story, first, [('Previous suggestion', 'episode', 'medium')])

    def answer(asked):
        assert asked['notes'] == 'Twelve keepers share one lamp.'
        assert 'The keeper learns what the signals mean.' in json.dumps(asked['season'])
        assert asked['plant_here'][0]['plant'] == 'A burnt match lies on the sill'
        assert SECRET not in json.dumps(asked)
        assert asked['plot_beat_minutes']['small'] == 1
        assert mine not in json.dumps(asked)
        result = Room.plan_part(asked)
        result['scenes'][0].update(plan=asked['episode']['scenes'][0]['plan'], plot_beats=[event, event])
        result['scenes'][1].update(plan='The keeper follows the signal.', plot_beats=[
            {'text': 'The keeper follows the signal.', 'kind': 'both', 'size': 'medium'}])
        return result

    response = web.post(f'{url}/jobs', headers=HTMX, data={'kind': 'plan_part', 'target': '1', 'provider': 'local'})
    assert response.status_code in (200, 204)
    with store.reading(season) as story:
        job, = story.jobs
        job_id = job.id
    go(client, job_id, Room(plan_part=answer))
    assert state_of(engine, job_id) == 'complete'
    with store.reading(season) as story:
        opening, next_scene = [store.find_item(story, f'beat:{key}') for key in (first, second)]
        assert [(row.value, row.state) for row in opening.plot] == [(mine, 'yours'), (event['text'], 'suggested')]
        suggested, = next_scene.plot
        assert (suggested.kind, suggested.size, suggested.outline_hash) == ('both', 'medium', fullness.outline_hash(next_scene))
        assert not fullness.parts(story, fullness.settings(story))[0].outdated
    assert event['text'] in web.get(f'{url}/').text

    def edit_while_planning(asked):
        result = answer(asked)
        with store.changing(season) as story:
            opening = store.find_item(story, f'beat:{first}')
            store.delete_plot(story, first, opening.plot[-1].id)
            store.save_item(story, f'beat:{second}', 'The keeper ignores the signal.')
        return result

    go(client, jobs.submit(client, season, 'plan_part', '1'), Room(plan_part=edit_while_planning))
    with store.reading(season) as story:
        assert [row.value for row in store.find_item(story, f'beat:{first}').plot] == [mine]
        next_scene = store.find_item(story, f'beat:{second}')
        assert next_scene.value == 'The keeper ignores the signal.'
        assert next_scene.plot[0].outline_hash != fullness.outline_hash(next_scene)


def test_an_episode_is_checked_before_it_goes_in_the_book(web, season, client, library):
    problem = {'kind': 'early_reveal', 'quote': 'Prose of 1', 'problem': 'Gives away the match'}
    draft_season(client, season, 'chapter:1', Room(check={'problems': [problem]}))
    url = f'/story-builder/{season}'
    assert 'Gives away the match' in web.get(f'{url}/').get_data(as_text=True)
    with store.changing(season) as found:
        drafting.save(found, 'part1_scene1', 'My own opening.', 1)
        with pytest.raises(store.Invalid, match='Check the continuity'):
            drafting.put_in_book(found, 1)
    web.post(f'{url}/chapters/1/checked', headers=HTMX)
    html = web.post(f'{url}/chapters/1/book', headers=HTMX).get_data(as_text=True)
    assert 'This draft is the one put in the book' in html
    saved = library / 'Test Season/chapter/0001/english/chapter.txt'
    assert saved.read_text().startswith('My own opening.')
    # The changed episode is summed up again before the next one is written.
    _, room = draft_season(client, season, 'chapter:2')
    assert room.asked[0][0] == 'summary' and 'My own opening.' in room.asked[0][1]['prose']


def test_an_episode_takes_its_title_into_the_book(web, season, client, library):
    def put():
        with store.changing(season) as found:
            link = books.find_book(found.id, found.book_author, found.book_title)
            with books.chapter_open(link, 1) as chapter:
                seen = books.text_hash(books.chapter_text(chapter))
            drafting.put_in_book(found, 1, seen)
            return books.chapter_title(link, 1, drafting.part_title(found, 1))

    def call_it(title):
        with store.changing(season) as found:
            store.save_item(found, 'entry:part1_title', title)

    draft_season(client, season, 'chapter:1')
    with store.changing(season) as found:
        assert drafting.part_title(found, 1) is not None
    folder = library / 'Test Season/chapter/0001'
    call_it('')
    assert put().current == 'Chapter 1' and not (folder / 'config.json').exists()

    call_it('The  Lamp & the Match')
    assert 'Putting it in the book again updates the title' in web.get(f'/story-builder/{season}/').get_data(as_text=True)
    assert put().current == 'The Lamp & the Match'
    config = json.loads((folder / 'config.json').read_text())
    assert config == {'chapter_title': 'The Lamp & the Match', 'story_chapter_title': 'The Lamp & the Match'}
    pages = [''.join(op['insert'] for op in part['ops']) for part in
             json.loads((folder / 'english/chapter.sections.json').read_text()) if part['section_type'] == 'chapter_page']
    assert pages == ['Chapter 1\nThe Lamp & the Match\n']
    call_it('Lit')
    assert put().current == 'Lit'

    config['chapter_title'] = 'My own name'  # As the title box on the chapter page does.
    (folder / 'config.json').write_text(json.dumps(config))
    assert put().current == 'My own name'
    page = web.get(f'/story-builder/{season}/').get_data(as_text=True)
    assert 'The book calls it “My own name”. Here it’s “Lit”' in page and 'keeps the book’s title' in page
    call_it('My own name')
    put()
    call_it('Lit again')  # Once the two agree, the story's title is followed again.
    assert put().current == 'Lit again'


def test_your_own_summary_is_kept_and_used(season, client):
    draft_season(client, season, 'chapter:1')
    with store.changing(season) as found:
        store.save_item(found, 'entry:part1_summary', 'What really happened')
        drafting.save(found, 'part1_scene1', 'Changed since.', 1)
    _, room = draft_season(client, season, 'chapter:2')
    assert not any(asked['episode']['number'] == 1 for asked in room.of('summary'))
    assert room.of('draft', 2)[0]['earlier_episodes'][0]['happened'] == 'What really happened'


def test_a_summary_of_text_that_changed_meanwhile_is_dropped(engine, season, client):
    draft_season(client, season, 'chapter:1')
    job_id = jobs.submit(client, season, 'summary', '1')

    def meanwhile(asked):
        with store.changing(season) as found:
            drafting.save(found, 'part1_scene1', 'New words.', 1)
        return {'summary': 'Out of date', 'facts': []}
    go(client, job_id, Room(summary=meanwhile))
    assert state_of(engine, job_id) == 'discarded' and item(season, 'entry:part1_summary')[0] == 'Summary of 1.'


def test_the_cost_is_shown_before_a_season_is_drafted(web, season, client, hosted):
    store.set_provider('hosted')
    url = f'/story-builder/{season}'
    with pytest.raises(store.Invalid, match='what this will take'):
        drafting.submit(client, season, 'parts:1-2')
    with pytest.raises(store.Invalid, match='or a range'):
        drafting.submit(client, season, 'all', agreed=True)
    page = web.get(f'{url}/drafts/estimate?first=1&last=2', headers=HTMX).get_data(as_text=True)
    assert '4 scenes to write' in page and '10 requests' in page and 'left of this month’s limit' in page
    assert not client.lists
    with store.reading(season) as found:
        one, two = (estimate.of(found, scope, jobs.ai_help(client)) for scope in ('chapter:1', 'parts:1-2'))
        assert 0 < one.usual < two.usual < two.most and one.most > one.usual and not two.short
        client.values[jobs.HOSTED_KEY] = json.dumps({**json.loads(client.values[jobs.HOSTED_KEY]), 'limit': 0.001})
        assert estimate.of(found, 'chapter:1', jobs.ai_help(client)).short
    assert 'from 1 to 3' in web.get(f'{url}/drafts/estimate?first=3&last=9', headers=HTMX).get_data(as_text=True)


def test_the_estimate_covers_what_the_run_then_sends(season, client):
    with store.reading(season) as found:
        expected = estimate.of(found, 'parts:1-3', jobs.ai_help(client))
    _, room = draft_season(client, season, 'parts:1-3')
    assert expected.requests == len(room.asked) and expected.usual is None


def test_a_worker_from_before_templates_still_serves_short_stories(season, story, client, hosted):
    old = {key: value for key, value in json.loads(client.values[jobs.HOSTED_KEY]).items() if key not in ('version', 'prices')}
    client.values[jobs.HOSTED_KEY] = json.dumps(old)
    assert jobs.submit(client, story, 'suggest', 'entry:want') and drafting.submit(client, story, 'chapter:1')
    for refused in (lambda: jobs.submit(client, season, 'suggest', 'entry:want'),
                    lambda: jobs.submit(client, season, 'plan_season'),
                    lambda: drafting.submit(client, season, 'chapter:1', agreed=True)):
        with pytest.raises(jobs.NotReady, match='story_worker is restarted'):
            refused()
    store.set_provider('local')
    client.values.pop(jobs.VERSION_KEY)
    assert jobs.submit(client, story, 'suggest', 'entry:flaw')
    with pytest.raises(jobs.NotReady, match='video_worker is restarted'):
        jobs.submit(client, season, 'plan_part', '1')


def test_scenes_can_be_added_and_only_an_empty_last_one_removed(season, client):
    with store.changing(season) as found:
        store.change_scenes(found, 1, True)
    with store.reading(season) as found:
        assert [beat.key for beat in found.beats][:4] == ['part1_scene1', 'part1_scene2', 'part1_scene3', 'part2_scene1']
        assert found.structure['part']['scenes'] == [3, 2, 2]
    with store.changing(season) as found:
        store.save_item(found, 'beat:part1_scene3', 'A third')
    with pytest.raises(store.Invalid, match='isn’t empty'), store.changing(season) as found:
        store.change_scenes(found, 1, False)
    with store.changing(season) as found:
        store.save_item(found, 'beat:part1_scene3', '')
        store.change_scenes(found, 1, False)
        store.change_scenes(found, 1, False)
        with pytest.raises(store.Invalid):  # The first scene is the person's, and one has to stay.
            store.change_scenes(found, 1, False)


def test_a_scene_is_told_from_the_chosen_perspective(web, season, story):
    def scene_of(key):
        with store.reading(season) as found:
            scene = store.find_item(found, f'beat:{key}')
            return scene.value, scene.revision, scene.state, (scene.told_from, scene.told_from_state, scene.told_from_origin)

    def asked(key):
        with store.reading(season) as found:
            shape = catalog.of(found)
            return json.loads(writing.request(found, shape.passage[key], {}, []))
    assert 'told_from' not in json.dumps(asked('part1_scene1'))  # An empty one is not sent.
    with store.changing(season) as found:
        assert store.suggest_told_from(found, 'part1_scene1', 'Mara')
        assert store.suggest_told_from(found, 'part1_scene2', 'The ferryman')
    assert asked('part1_scene1')['write_now']['told_from'] == 'Mara'
    assert asked('part1_scene1')['write_now']['told_from_decided'] is False
    assert [scene['told_from'] for scene in asked('part1_scene1')['episode']['scenes']] == ['Mara', 'The ferryman']

    with store.reading(season) as found:
        assert 'in first person, "I" is that character' in catalog.prompt('episodes', 'draft', catalog.of(found))
    with store.reading(story) as found:
        assert 'told_from' not in catalog.prompt('classic', 'draft', catalog.of(found))

    page = f'/story-builder/{season}/items/beat:part1_scene1'
    assert 'name="told_from"' in web.get(page).text and 'Told from Mara (suggested)' in web.get(f'/story-builder/{season}/').text
    value, revision, *_ = scene_of('part1_scene1')
    web.post(page, data={'value': value, 'told_from': '<b>Tom</b>', 'revision': revision})
    assert scene_of('part1_scene1')[3] == ('<b>Tom</b>', 'yours', 'person')
    assert '<b>Tom' not in web.get(f'/story-builder/{season}/').text
    with store.changing(season) as found:
        assert not store.suggest_told_from(found, 'part1_scene1', 'Mara')  # The person chose.
        store.keep(found, 'beat:part1_scene2')
    assert scene_of('part1_scene2')[2:] == ('missing', ('The ferryman', 'yours', 'ai'))

    assert 'name="told_from"' not in web.get(f'/story-builder/{story}/items/beat:opening_image').text
    with store.changing(story) as found, pytest.raises(store.Invalid):
        store.suggest_told_from(found, found.beats[0].key, 'Mara')


def test_a_setup_pays_off_after_it_is_planted(web, season):
    url = f'/story-builder/{season}/entries'
    typed = {'section': 'setup', 'name': NASTY, 'value': 'x', 'payoff': NASTY, 'planted_in': '3', 'pays_off_in': '1'}
    page = web.post(url, headers=HTMX, data=typed).get_data(as_text=True)
    assert 'before it’s planted' in page and '<script>alert' not in page
    web.post(url, headers=HTMX, data={**typed, 'planted_in': '1', 'pays_off_in': '3'})
    page = web.get(f'/story-builder/{season}/').get_data(as_text=True)
    assert 'Planted in episode 1, pays off in episode 3' in page and '<script>alert' not in page


def test_season_pages_open_and_live_updates_match_them(web, season, client):
    draft_season(client, season, 'chapter:1')
    page = web.get(f'/story-builder/{season}/').get_data(as_text=True)
    assert '12x22 Episodes' in page and 'story_templates/episodes/prompts/draft.md' in page
    with store.reading(season) as found:
        parts = render.fragments(found, jobs.ai_help(client))
    assert all(f'id="{name}"' in page for name in parts if not name.startswith('story-draft-book'))
    new = web.get('/story-builder/new').get_data(as_text=True)
    assert 'Classic Short Story' in new and '12x22 Episodes' in new and 'name="scenes"' in new
    made = web.post('/story-builder/new', data={'notes': 'n', 'title': 'Small', 'template': 'episodes', 'count': '2'})
    assert made.status_code == 303
    assert '12x22 Episodes' in web.get('/story-builder/').get_data(as_text=True)
    assert web.post('/story-builder/new', data={'notes': 'n', 'title': 'Big', 'template': 'episodes', 'count': '900'}).status_code == 400


def test_a_check_only_quotes_the_prose_and_unknown_kinds_are_refused(season, client):
    draft_season(client, season, 'chapter:1')
    with store.reading(season) as found:
        asked = steps.request(found, 'check', '1')
        assert writing.part_text(found, 1) in json.loads(asked.prompt)['prose']
    made_up = asked.read(json.dumps({'problems': [{'kind': 'contradiction', 'quote': 'Never written', 'problem': 'P'}]}))
    assert made_up[0]['quote'] == ''
    with pytest.raises(ValueError):
        asked.read(json.dumps({'problems': [{'kind': 'style', 'quote': '', 'problem': 'P'}]}))


# Comedy

RULE = 'Ha. It needs a setup.'


def asked_for(story_id, key, waiting=()):
    with store.reading(story_id) as found:
        shape = catalog.of(found)
        return json.loads(writing.request(found, shape.passage[key], drafting.without(writing.texts(found), waiting), []))


def add_joke(story_id, name='The kettle', **scenes):
    """A joke with its part in each scene, such as part1_scene1='setup'."""
    with store.changing(story_id) as found:
        joke = store.add_entry(found, 'joke', name, f'{name} is on', {'payoff': f'{name} explodes'})
        for key, part in scenes.items():
            assert store.suggest_comedy(found, key, uses=[(name.upper(), part, f'{part} in {key}')])
        return str(joke.id)


def test_a_season_that_is_no_comedy_is_asked_for_as_before(web, season, story):
    with store.reading(season) as found:
        shape = catalog.of(found)
        for kind, target in (('plan_season', ''), ('plan_part', '1'), ('check', '1'), ('summary', '1')):
            asked = steps.request(found, kind, target)
            assert 'comedy' not in asked.system and 'joke' not in asked.system + asked.prompt + json.dumps(asked.schema)
            assert 'comedy' not in asked.prompt.casefold() and 'visual_gag' not in asked.prompt
    assert not {'jokes', 'visual_gag', 'sample_lines'} & set(asked_for(season, 'part1_scene1')['write_now'])
    assert 'name="gag"' not in web.get(f'/story-builder/{season}/items/beat:part1_scene1').text
    assert 'No joke yet' not in web.get(f'/story-builder/{season}/').text
    with store.changing(story) as found, pytest.raises(store.Invalid):
        store.suggest_comedy(found, found.beats[0].key, 'A gag')
    assert 'joke' not in web.get(f'/story-builder/{story}/').text.casefold()


def test_what_the_person_says_about_the_comedy_reaches_every_request(season):
    with store.changing(season) as found:
        store.save_item(found, 'entry:comedy', RULE)
    with store.reading(season) as found:
        for kind, target in (('plan_season', ''), ('plan_part', '1'), ('check', '1'), ('summary', '1')):
            asked = steps.request(found, kind, target)
            assert {'part': 'How the comedy works', 'name': '', 'text': RULE, 'decided': True} in json.loads(asked.prompt)['season']
            assert 'This season is a comedy' in asked.system
        assert 'This season is a comedy' in comedy.instructions(found, catalog.of(found), 'draft')
    assert RULE in json.dumps(asked_for(season, 'part1_scene1')['season'])


def test_a_joke_is_set_up_quietly_delivered_and_brought_back(season):
    add_joke(season, part1_scene1='setup', part1_scene2='delivery', part2_scene1='callback')
    with store.changing(season) as found:
        store.suggest_comedy(found, 'part1_scene1', 'A cat in a sink')
    first, second, later = (asked_for(season, key)['write_now'] for key in ('part1_scene1', 'part1_scene2', 'part2_scene1'))
    assert first['visual_gag'] == 'A cat in a sink'
    assert first['jokes'] == [{'name': 'The kettle', 'setup': 'The kettle is on', 'decided': True, 'part': 'setup',
                               'how': 'setup in part1_scene1', 'used_before': []}]  # Not what becomes of it.
    assert second['jokes'][0]['delivery'] == 'The kettle explodes'
    assert [(use['episode'], use['scene'], use['part']) for use in later['jokes'][0]['used_before']] == [
        (1, 1, 'setup'), (1, 2, 'delivery')]
    with store.reading(season) as found:
        shape = catalog.of(found)
        kinds = {(kind, number) for kind, number, text in comedy.gaps(found, shape) if kind != 'no_joke'}
        assert not kinds and len(comedy.gaps(found, shape)) == len(shape.passages) - 3
        until = json.loads(steps.request(found, 'plan_part', '1').prompt)['jokes'][0]
        assert len(until['uses']) == 2 and len(json.loads(steps.request(found, 'check', '1').prompt)['jokes'][0]['uses']) == 3


def test_gaps_in_the_jokes_are_found_and_added_to_the_check(web, season, client):
    draft_season(client, season, 'chapter:1')
    add_joke(season, 'Unset', part1_scene1='callback')
    add_joke(season, 'Unpaid', part1_scene2='setup')
    add_joke(season, 'Unused')
    add_joke(season, 'Once', part2_scene1='whole')
    with store.changing(season) as found:
        shape = catalog.of(found)
        assert {(kind, number) for kind, number, _ in comedy.gaps(found, shape) if kind != 'no_joke'} == {
            ('joke_unset', 1), ('joke_unpaid', 1), ('joke_unpaid', None), ('joke_once', 2)}
        asked = steps.request(found, 'check', '1')
        assert 'joke_explained' in json.dumps(asked.schema)
        asked.apply(found, asked.read(json.dumps({'problems': [{'kind': 'joke_explained', 'quote': '', 'problem': NASTY}]})))
        kinds = [problem['kind'] for problem in store.chapter(found, 1).problems]
        assert kinds[0] == 'joke_explained' and {'joke_unset', 'joke_unpaid'} <= set(kinds) and 'joke_once' not in kinds
    page = web.get(f'/story-builder/{season}/').text
    assert 'Gives a joke away' in page and 'Still missing' in page and 'Never comes back' not in page and '<script>alert' not in page


def test_planning_a_comedy_proposes_jokes_and_leaves_yours(season):
    with store.changing(season) as found:
        store.save_item(found, 'entry:comedy', RULE)
        asked = steps.request(found, 'plan_season')
        episodes = [{'number': number, 'title': 'T', 'purpose': 'P', 'outline': 'O'} for number in catalog.of(found).parts]
        use = {'episode': 1, 'scene': 1, 'part': 'setup', 'how': 'It is on'}
        result = asked.read(json.dumps({'episodes': episodes, 'setups': [], 'open_questions': [], 'jokes': [
            {'name': 'Kettle', 'setup': 'S', 'delivery': 'D', 'uses': [
                use, {**use, 'scene': 99}, {**use, 'scene': '2'}, {**use, 'part': 'wink'}]}]}))
        asked.apply(found, result)
        joke = next(entry for entry in found.entries if entry.section == 'joke')
        assert (joke.state, joke.payoff) == ('suggested', 'D') and len(comedy.uses(found, catalog.of(found))) == 1
    with store.changing(season) as found:
        store.save_item(found, 'beat:part1_scene2', 'Mine', gag='My gag')
        store.set_jokes(found, 'part1_scene2', {str(joke.id): ('setup', 'My way')})
        asked = steps.request(found, 'plan_part', '1')
        count = len(catalog.of(found).in_part(1))
        scene = {'plan': 'New', 'minutes': 2, 'visual_gag': 'Their gag', 'plot_beats': [],
                 'jokes': [{'name': 'kettle', 'part': 'whole', 'how': 'H'}, {'name': 'Nobody’s', 'part': 'whole', 'how': 'H'}]}
        asked.apply(found, asked.read(json.dumps({'title': 'T', 'outline': 'O', 'scenes': [
            {'scene': number, **scene} for number in range(1, count + 1)]})))
        scenes = {beat.key: (beat.gag, beat.gag_state, [(link.part, link.note, link.state) for link in beat.links])
                  for beat in found.beats}
        assert scenes['part1_scene1'] == ('Their gag', 'suggested', [('whole', 'H', 'suggested')])
        assert scenes['part1_scene2'] == ('My gag', 'yours', [('setup', 'My way', 'yours')])


def test_jokes_and_gags_are_edited_with_their_scene(web, season):
    joke, other = add_joke(season, NASTY, part1_scene1='setup'), add_joke(season, 'Other')
    url, seen = f'/story-builder/{season}/items/beat:part1_scene1', lambda: store.reading(season)
    with store.changing(season) as found:
        store.suggest_comedy(found, 'part1_scene1', NASTY)
    page = web.get(url).text
    assert 'name="gag"' in page and 'Keep the suggestion' in page and '<script>alert' not in page
    assert '<script>alert' not in web.get(f'/story-builder/{season}/').text
    web.post(f'{url}/keep', headers=HTMX, data={})
    with seen() as found:
        beat = store.find_item(found, 'beat:part1_scene1')
        assert (beat.gag_state, beat.gag_origin, beat.links[0].state) == ('yours', 'ai', 'yours')
        fact = next(entry for entry in found.entries if entry.slot == 'opposition')
        revision, linked = beat.revision, str(fact.id)
    form = {'value': 'V', 'gag': 'G', 'revision': revision, 'links_shown': '1', 'links': linked, 'jokes_shown': ['', joke],
            f'joke_{joke}_part': 'none', 'joke_new': other, 'joke_new_part': 'whole', 'joke_new_how': 'H'}
    assert web.post(url, headers=HTMX, data={**form, 'revision': 0}).text.count('This changed while') == 1
    web.post(url, headers=HTMX, data=form)
    with seen() as found:
        beat = store.find_item(found, 'beat:part1_scene1')
        assert beat.gag == 'G' and {(str(link.entry_id), link.part, link.note) for link in beat.links} == {
            (linked, None, ''), (other, 'whole', 'H')}
        revision = beat.revision
    web.post(url, headers=HTMX, data={'value': 'V', 'revision': revision, 'links_shown': '1'})
    with seen() as found:  # Choosing nobody leaves the jokes alone.
        assert [link.part for link in store.find_item(found, 'beat:part1_scene1').links] == ['whole']
    web.post(f'/story-builder/{season}/items/entry:{other}/delete', headers=HTMX)
    with seen() as found:
        assert not store.find_item(found, 'beat:part1_scene1').links


def test_sample_lines_go_with_the_characters_who_are_there(web, season, client):
    url = f'/story-builder/{season}/items/entry:main_character'
    assert 'name="lines"' in web.get(url).text
    assert 'name="lines"' not in web.get(f'/story-builder/{season}/items/entry:premise').text
    web.post(url, headers=HTMX, data={'name': 'Tom Reed', 'value': 'V', 'lines': f'{NASTY}\r\nNothing solid.'})
    with store.changing(season) as found:
        for key, plan, teller in (('part1_scene1', 'x', 'Tom'), ('part1_scene2', 'Uncle Tom waits.', 'Mara'),
                                  ('part2_scene1', 'Mara calls Tom.', 'Mara'), ('part2_scene2', 'Tomorrow.', '')):
            store.apply_result(found, f'beat:{key}', plan)
            store.suggest_told_from(found, key, teller)
    lines = [{'line': NASTY, 'used': False}, {'line': 'Nothing solid.', 'used': False}]
    assert asked_for(season, 'part1_scene1')['write_now']['sample_lines'] == [{'character': 'Tom Reed', 'lines': lines}]
    assert 'sample_lines' in asked_for(season, 'part2_scene1')['write_now']
    assert not any('sample_lines' in asked_for(season, key)['write_now'] for key in ('part1_scene2', 'part2_scene2'))
    with store.changing(season) as found:
        drafting.save(found, 'part1_scene1', 'He said, “nothing solid.” So.', 0)
    assert asked_for(season, 'part2_scene1')['write_now']['sample_lines'][0]['lines'][1]['used']
    assert not asked_for(season, 'part1_scene1')['write_now']['sample_lines'][0]['lines'][1]['used']
    with store.changing(season) as found:  # The plan saves a line for one scene by quoting it there.
        store.add_entry(found, 'joke', 'Business', 'He talks shop')
        store.suggest_comedy(found, 'part2_scene1', uses=[('Business', 'setup', 'The place for “Nothing solid.”')])
    kept = [[line.get('reserved', False) for line in asked_for(season, key)['write_now']['sample_lines'][0]['lines']]
            for key in ('part1_scene1', 'part2_scene1')]
    assert kept == [[False, True], [False, False]]


def test_a_joke_that_happens_every_time_reaches_every_scene(web, season):
    base, rule = f'/story-builder/{season}', 'When the kettle boils, a dog howls. ' + NASTY
    web.post(f'{base}/entries', headers=HTMX, data={'section': 'joke', 'name': 'Howl', 'value': rule, 'payoff': '',
                                                    'always': ['', '1']})
    with store.reading(season) as found:
        joke = next(entry for entry in found.entries if entry.section == 'joke')
        assert joke.always and 'joke_rule' in json.dumps(steps.request(found, 'check', '1').schema)
        assert json.loads(steps.request(found, 'check', '1').prompt)['jokes'][0]['rule'] == rule
    for key in ('part1_scene1', 'part3_scene2'):
        assert asked_for(season, key)['write_now']['every_time'] == [{'name': 'Howl', 'rule': rule, 'decided': True}]
    page = web.get(base + '/').text
    assert 'Happens every time' in page and '<script>alert' not in page
    url = f'{base}/items/entry:{joke.id}'
    assert ' checked' in web.get(url).text
    web.post(url, headers=HTMX, data={'name': 'Howl', 'value': rule, 'payoff': '', 'always': ''})
    assert 'every_time' not in asked_for(season, 'part1_scene1')['write_now']


# Drafting an episode again

def draft_buttons(page, label='Draft this episode'):
    """The attributes of each button on a page that drafts an episode."""
    return re.findall(rf'<wa-button([^>]*)>\s*<wa-icon[^>]*></wa-icon>{label}', page)


def redraft_buttons(page):
    """Whether each “Redraft this episode” button on a page can be used."""
    return ['disabled' not in found for found in draft_buttons(page, 'Redraft this episode')]


def test_every_episode_can_be_drafted_from_both_tabs_and_the_next_one_stands_out(web, season, client):
    page = lambda: web.get(f'/story-builder/{season}/').text
    with store.reading(season) as found:
        count, keys = len(catalog.of(found).parts), [passage.key for passage in catalog.of(found).in_part(2)]
    assert len(draft_buttons(page())) == 2 * count
    draft_season(client, season, 'chapter:1')
    found = page()
    buttons = draft_buttons(found)
    assert len(buttons) == 2 * (count - 1) and not any('disabled' in button for button in buttons)
    assert ['chapter:2"' in button for button in buttons] == ['variant="brand"' in button for button in buttons]
    assert 'Next: draft episode 2' in found and 'Episode 2 comes first' in found
    assert re.findall(r'name="(?:first|last)"[^>]* value="(\d+)"', found) == ['2', '2']
    outside = found.index('</wa-details>', found.index('id="story-part-2"'))
    assert outside < found.index('id="story-part-redraft-2"') < found.index('id="story-episode-3"')
    with store.changing(season) as story:
        drafting.save(story, keys[0], 'Mine.', 0)
    assert len(draft_buttons(page(), 'Draft the rest of this episode')) == 2
    client.values.pop(jobs.VERSION_KEY)  # A worker from before this template.
    found = page()
    assert all('disabled' in button for button in draft_buttons(found)) and 'until video_worker is restarted' in found
    client.values[jobs.VERSION_KEY] = f'one:{jobs.VERSION}'
    drafting.submit(client, season, 'chapter:2', agreed=True)
    found = page()
    assert all('disabled' in button for button in draft_buttons(found)) and 'Drafting now' in found
    assert 'Next: draft' not in found


def test_the_redraft_button_shows_on_both_tabs_and_says_why_it_is_off(web, season, client):
    page = lambda: web.get(f'/story-builder/{season}/').text
    assert redraft_buttons(page()) == []  # Nothing is drafted yet.
    draft_season(client, season, 'chapter:1')
    found = page()
    assert redraft_buttons(found) == [True, True]
    assert found.index('id="story-part-redraft-1"') > found.index('id="story-part-1"')
    client.values.pop(jobs.VERSION_KEY)  # A worker from before this template.
    found = page()
    assert redraft_buttons(found) == [False, False] and 'until video_worker is restarted' in found
    client.values[jobs.VERSION_KEY] = f'one:{jobs.VERSION}'
    drafting.submit(client, season, 'chapter:2', agreed=True)
    found = page()
    assert redraft_buttons(found) == [False, False] and 'This story is being drafted' in found


def test_the_live_service_is_new_enough_for_every_template():
    assert live.VERSION >= max(catalog.structure(template.key).live for template in catalog.available()[0])


def test_a_redraft_keeps_old_versions_and_whatever_the_person_wrote(web, season, client):
    draft_season(client, season, 'chapter:1')
    with store.reading(season) as found:
        keys = [passage.key for passage in catalog.of(found).in_part(1)]
    with store.changing(season) as found:
        drafting.save(found, keys[1], 'MY OWN WORDS', 1)
    with store.reading(season) as found:
        plan = drafting.work(found, 'again:1')
        assert [target for kind, target in plan if kind == 'draft'] == [keys[0], *keys[2:]]
        assert [kind for kind, _ in plan[-2:]] == ['summary', 'check']
    page = web.get(f'/story-builder/{season}/drafts/estimate?scope=again:1', headers=HTMX).text
    assert '1 scene you wrote or edited will stay as it is' in page and 'Start redrafting' in page
    with pytest.raises(store.Invalid, match='what this will take'):
        drafting.submit(client, season, 'again:1')
    _, room = draft_season(client, season, 'again:1')
    assert len(room.of('draft')) == len(keys) - 1 and room.of('draft')[0]['what_follows'] == 'MY OWN WORDS'
    with store.reading(season) as found:
        assert [len(store.find_item(found, f'beat:{key}').drafts) for key in keys] == [2] * len(keys)
        assert writing.texts(found)[keys[1]] == 'MY OWN WORDS'
    with store.changing(season) as found:
        drafting.save(found, keys[0], 'ALSO MINE', 2)
    assert 'nothing to draft again' in web.get(f'/story-builder/{season}/drafts/estimate?scope=again:1', headers=HTMX).text
    page = web.get(f'/story-builder/{season}/').text
    assert redraft_buttons(page) == [False, False] and 'You wrote or edited every scene here' in page


def test_a_redraft_is_written_from_new_scenes_and_carries_on_after_a_failure(engine, season, client):
    draft_season(client, season, 'chapter:1')
    with store.reading(season) as found:
        keys = [passage.key for passage in catalog.of(found).in_part(1)]
        old = writing.texts(found)

    class Again(Room):
        stop = 1

        def draft(self, asked):
            if self.stop == 0:
                self.stop = 99
                raise RuntimeError('lost')
            self.stop -= 1
            answer = Room.draft(asked)
            return {**answer, 'prose': answer['prose'].replace('Prose', 'NEW')}
    room = Again()
    draft_season(client, season, 'again:1', room)
    with store.reading(season) as found:
        now = writing.texts(found)
        assert [now[key].startswith('NEW') for key in keys] == [True] + [False] * (len(keys) - 1)
        assert drafting.replaceable(found, 'again:1') == keys[1:]
        assert render._run(found)['done'] == 1
    draft_season(client, season, 'again:1', room)
    for number, asked in enumerate(room.of('draft')):
        assert asked['what_follows'] == '' and all(old[key] not in asked['episode_so_far'] for key in keys)
    with store.reading(season) as found:
        assert all(text.startswith('NEW') for text in writing.texts(found).values())
        assert [len(store.find_item(found, f'beat:{key}').drafts) for key in keys] == [2] * len(keys)
        assert drafting.replaceable(found, 'again:1') == keys and drafting.chapter_state(found, 1).check == 'done'


# Replacing a chapter the app has already made things from

TIMELINE = """<chapter><paragraph index="0">
<phrase index="0" src="ph_0.wav" duration="1.5" frames="12" speaker="Narrator" speaker_source="quote_rule">Old words,</phrase>
<image index="0" src="img_0_a.png" animated_src="{clip}" prompt="A lamp" description="A lamp" frames="12"/>
<silence index="0" duration="0.5" frames="4"/>
<phrase index="1" src="ph_1.wav" duration="1.25" speaker="Mara" speaker_source="manual">and more.</phrase>
<sound index="0" src="thud.wav" duration="0"/><scene index="0" description="A lighthouse" src="scene_0.png"/></paragraph></chapter>"""


def snapshot(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob('*')
            if path.is_file() and not path.name.endswith('.lock')}


@pytest.fixture
def made(web, season, client, library, monkeypatch, tmp_path):
    """An episode in the book with work made from it, and a newer draft in StoryBuilder."""
    import const
    from bs4 import BeautifulSoup
    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    output = tmp_path / 'output'
    output.mkdir()
    monkeypatch.setattr(const, 'COMFY_DIRS', {'artifactserver': {'OUTPUT_DIR': str(output)}})
    monkeypatch.setattr('artifact_editor.book.lora_training.queue_entries', lambda *_, **__: [])
    closed = []
    monkeypatch.setattr('cpu_queue.finish_cancelled_render', lambda _, task: closed.append(task['job_id']))
    draft_season(client, season, 'chapter:1')
    url = f'/story-builder/{season}'
    web.post(f'{url}/chapters/1/book', headers=HTMX)
    folder = library / 'Test Season/chapter/0001'
    with store.reading(season) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
    chapter = replace._chapter(link, 1)
    media = folder / 'paragraphs/000000'
    media.mkdir(parents=True)
    chapter.get_xml()
    chapter.soup = BeautifulSoup(TIMELINE.format(clip=media / 'img_0_a.mp4'), 'xml')
    chapter.save_timeline()
    for name in ('ph_0.wav', 'ph_1.wav', 'img_0_a.png', 'img_0_a.mp4', 'fragment.xml'):
        (media / name).write_bytes(name.encode())
    (output / f'{chapter.nice}_img_0_a.png').write_bytes(b'from comfy')
    (output / 'other-book_img_0_a.png').write_bytes(b'not ours')
    for name, content in {
            'config.json': json.dumps({'title_page_delta': {'ops': [{'insert': 'Full title\n'}]}, 'genres': ['fantasy']}),
            'props.json': json.dumps({'a': {'name': 'lamp', 'description': 'A lamp'}}), 'audio_cache.json': '[]',
            'characters/Mara.png': 'portrait', 'scenes/scene_0.png': 'scene', 'props/a.png': 'prop',
            'english/chapter-phrases-split.json': '{"version": 1, "sections_sha256": "x"}', 'english/chapter.pdf': 'pages',
            'english/plot-outline.json': '{}', 'english/director-review.json': '{}',
            'english/one-shot.json': '{"status": "paused", "job_id": "one", "sections": "old"}',
            'english/six-shooter.json': '{"status": "paused", "job_id": "six", "rounds": 20, "sections": "old"}'}.items():
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text(content)
    (library / 'Test Season/chapter/0002').mkdir()
    (library / 'Test Season/chapter/0002/keep.txt').write_text('Episode two')
    client.values.update({'video_job:one': 1, 'video_job:six': 1})
    with store.changing(season) as story:
        drafting.save(story, 'part1_scene1', 'The new opening.', 1)
    web.post(f'{url}/chapters/1/checked', headers=HTMX)
    return type('Made', (), dict(url=f'{url}/chapters/1', page=f'{url}/', folder=folder, link=link, output=output,
                                 closed=closed, home=library / 'Test Season/chapter-backups'))


def seen_in(html):
    return re.search(r'name="seen" value="(\w+)"', html)[1]


def test_edit_syncs_a_published_chapter_before_it_has_a_timeline(web, season, client, library, monkeypatch):
    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, season, 'chapter:1')
    base = f'/story-builder/{season}'
    web.post(f'{base}/chapters/1/book', headers=HTMX)
    text = library / 'Test Season/chapter/0001/english/chapter.txt'

    result = web.post(f'{base}/drafts/part1_scene1', headers=HTMX, data={
        'version': 1, 'text': 'An edit to the published opening.',
    })
    assert result.headers['HX-Trigger-After-Settle'] == 'story-editor-close'
    assert text.read_text().startswith('An edit to the published opening.')
    with store.reading(season) as story:
        state = drafting.chapter_state(story, 1)
        assert state.in_book == 'same' and state.check == 'needed'

    sections_path = text.with_name('chapter.sections.json')
    sections = json.loads(sections_path.read_text())
    sections[-1]['ops'] = [{'insert': 'A separate BookAdaptor edit.\n'}]
    sections_path.write_text(json.dumps(sections))
    result = web.post(f'{base}/drafts/part1_scene1', headers=HTMX, data={
        'version': 2, 'text': 'Another StoryBuilder edit.',
    })
    html = result.get_data(as_text=True)
    assert 'Those edits aren’t in this draft' in html
    assert 'No generated media to rebuild' in html
    assert json.loads(sections_path.read_text())[-1]['ops'] == sections[-1]['ops']


def test_edit_warns_with_a_rerender_estimate_before_replacing_work(web, season, made):
    base = f'/story-builder/{season}'
    saved = snapshot(made.folder)
    result = web.post(f'{base}/drafts/part1_scene1', headers=HTMX,
                      data={'version': 2, 'text': 'An edit that needs a new render.'})
    html = result.get_data(as_text=True)
    assert 'Estimated re-render time' in html and 'Roughly ' in html
    assert 'Update BookAdaptor' in html and 'HX-Trigger-After-Settle' not in result.headers
    assert snapshot(made.folder) == saved and not made.home.exists()
    form = {'seen': seen_in(html), 'updating': '1',
            'draft_revision': re.search(r'name="draft_revision" value="(\w+)"', html)[1]}

    with store.changing(season) as story:
        drafting.save(story, 'part1_scene1', 'The editor changed again.', 3)
    result = web.post(f'{made.url}/replace', headers=HTMX, data=form)
    html = result.get_data(as_text=True)
    assert 'The StoryBuilder draft changed' in html and snapshot(made.folder) == saved
    form['draft_revision'] = re.search(r'name="draft_revision" value="(\w+)"', html)[1]
    result = web.post(f'{made.url}/replace', headers=HTMX, data=form)
    assert 'nothing made from the old text is left' in result.get_data(as_text=True)
    assert (made.folder / 'english/chapter.txt').read_text().startswith('The editor changed again.')
    assert len(list(made.home.iterdir())) == 1


def test_phrase_sync_remaps_existing_sound_anchors_without_replacing_their_assets():
    from bs4 import BeautifulSoup
    from story_builder.phrase_sync import _edits

    phrases = BeautifulSoup('<chapter><phrase>The lamp went out.</phrase>'
                            '<phrase>The bell rang.</phrase></chapter>', 'xml').find_all('phrase')
    edits, anchors = _edits(phrases, 'The lamp went completely out. The bell rang.')
    assert edits == [(phrases[0], 'The lamp went completely out.')]
    assert anchors[4] == 5
    assert _edits(phrases, 'The lamp went out. A new line. The bell rang.') is None
    groups = [('The lamp went out.'.split(), 'The lamp went out.'.split()),
              ('The bell rang.'.split(), 'Then the bell rang.'.split())]
    edited, anchors = _edits(phrases, 'The lamp went out. Then the bell rang.', groups)
    assert edited == [(phrases[1], 'Then the bell rang.')]
    assert anchors[5] == 6


def test_prose_wording_edit_previews_only_the_changed_phrase(web, season, client, monkeypatch):
    from bs4 import BeautifulSoup
    from artifact_editor.book.pages import load_sections

    monkeypatch.setenv('CHAPTER_STORAGE', 'postgres')
    draft_season(client, season, 'chapter:1')
    base = f'/story-builder/{season}'
    web.post(f'{base}/chapters/1/book', headers=HTMX)
    with store.reading(season) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
        first, second = [draft.text for _, _, draft in drafting.chapter_state(story, 1).passages]
    chapter = replace._chapter(link, 1)
    chapter.get_xml()
    timeline = BeautifulSoup('<chapter><paragraph index="0"><phrase index="0" src="first.wav"/>'
                             '<image index="0" src="shot.png"/><phrase index="1" src="second.wav"/>'
                             '</paragraph></chapter>', 'xml')
    phrases = timeline.find_all('phrase')
    phrases[0].string, phrases[1].string = first, second
    # Text imported into a prose timeline also includes any spoken title pages.
    before_body = True
    for section in load_sections(chapter):
        if section.get('section_type', 'chapter_text') == 'chapter_text':
            before_body = False
            continue
        heading = timeline.new_tag('phrase')
        heading.string = ''.join(op['insert'] for op in section['ops'])
        if before_body:
            phrases[0].insert_before(heading)
        else:
            timeline.paragraph.append(heading)
    for index, phrase in enumerate(timeline.find_all('phrase')):
        phrase['index'] = str(index)
    chapter.replace_content(timeline)
    response = web.post(f'{base}/drafts/part1_scene1', headers=HTMX, data={
        'version': 1, 'text': first.replace('Prose', 'Wording', 1),
    })
    dialog = BeautifulSoup(response.get_data(as_text=True), 'html.parser').form
    assert dialog.select_one('input[name="scope"]')['value'] == 'phrases'
    assert 'will change 1 of ' in dialog.get_text(' ', strip=True)
    assert second not in [line.get_text() for line in dialog.select('del')]


def test_replacing_a_chapter_removes_the_old_work_and_a_copy_puts_it_all_back(web, season, client, made):
    page = web.get(made.page).get_data(as_text=True)
    assert page.count('Replace the book’s text with this draft') == 2
    old_files, old_rows = snapshot(made.folder), replace._database(made.link, 1)

    # Both ways in lead to the same question, and asking changes nothing.
    asked = web.get(f'{made.url}/replace', headers=HTMX).get_data(as_text=True)
    assert asked == web.post(f'{made.url}/book', headers=HTMX, data={'seen': 'x'}).get_data(as_text=True)
    for expected in ('2 phrases, 2 recordings, and 1 pause', '1 picture and 1 animation', '1 scene, 1 sound cue, and 1 prop',
                     'The plot outline and Director’s work', 'The typeset pages', 'The paused One Shot run',
                     'The paused Score run', '1 phrase has a speaker you chose', '1 sound cue you added'):
        assert expected in asked
    assert 'The text in the book was edited there' not in asked
    assert snapshot(made.folder) == old_files and not made.home.exists()
    stale = web.post(f'{made.url}/replace', headers=HTMX, data={'seen': 'old'}).get_data(as_text=True)
    assert 'changed in the book since you opened this' in stale and snapshot(made.folder) == old_files

    done = web.post(f'{made.url}/replace', headers=HTMX, data={'seen': seen_in(asked)}).get_data(as_text=True)
    assert 'nothing made from the old text is left' in done and '/library/Jason%20Kane/Test%20Season/1/english/' in done
    now = snapshot(made.folder)
    assert now['english/chapter.txt'].decode().startswith('The new opening.')
    assert set(now) == {'config.json', 'characters/Mara.png', 'english/chapter.txt', 'english/chapter.sections.json'}
    assert json.loads(now['config.json'])['genres'] == ['fantasy']
    assert json.loads(now['config.json'])['title_page_delta'] == {'ops': [{'insert': 'Full title\n'}]}
    assert not replace._chapter(made.link, 1).get_xml().find(['phrase', 'image', 'scene', 'sound', 'silence'])
    assert [path.name for path in made.output.iterdir()] == ['other-book_img_0_a.png']
    assert made.closed == ['one', 'six']
    assert (made.folder.parent / '0002/keep.txt').read_text() == 'Episode two'
    page = web.get(made.page).get_data(as_text=True)
    assert 'This draft is the one put in the book' in page and 'Replace the book’s text with this draft' not in page
    kept, = made.home.iterdir()
    assert 'Put this copy back' in (kept / 'READ ME.txt').read_text()

    # Back again: every file and row as it was, apart from what restoring says it leaves.
    (made.folder / 'characters/Mara.png').write_text('newer portrait')
    back = web.post(f'{made.url}/restore', headers=HTMX, data={'copy': kept.name}).get_data(as_text=True)
    assert 'back in the book as it was' in back
    assert snapshot(made.folder) == {**old_files, 'characters/Mara.png': b'newer portrait'}
    assert replace._database(made.link, 1) == old_rows
    assert {path.read_bytes() for path in made.output.iterdir()} == {b'from comfy', b'not ours'}
    with store.reading(season) as story:
        assert drafting.chapter_state(story, 1).in_book == 'older'
    copies = web.get(f'{made.url}/replace', headers=HTMX).get_data(as_text=True)
    assert 'Earlier copies (2)' in copies and 'before putting an earlier copy back' in copies


@pytest.mark.parametrize('broken, step', [
    ('artifact_editor.chapter.timeline.remove_all_audio', 'removing the phrases'),
    ('story_builder.replace._clear_files', 'removing the rest'), ('story_builder.books.write_chapter', 'writing the new text')])
def test_a_replacement_that_fails_partway_says_where_and_can_be_undone(web, season, client, made, monkeypatch, broken, step):
    old_files, old_rows = snapshot(made.folder), replace._database(made.link, 1)
    seen = seen_in(web.get(f'{made.url}/replace', headers=HTMX).get_data(as_text=True))

    def fail(*_, **__): raise OSError('The disk <b>went</b> away.')
    with monkeypatch.context() as patch:
        patch.setattr(broken, fail)
        html = web.post(f'{made.url}/replace', headers=HTMX, data={'seen': seen}).get_data(as_text=True)
    assert f'It stopped while {step}' in html and 'The disk &lt;b&gt;went' in html and 'Put this copy back' in html
    kept, = made.home.iterdir()
    assert json.loads((kept / 'manifest.json').read_text())['state'] == 'stopped' and not made.closed
    assert web.get(made.page).status_code == 200
    assert 'it didn’t finish' in web.get(f'{made.url}/replace', headers=HTMX).get_data(as_text=True)
    assert 'as it was' in web.post(f'{made.url}/restore', headers=HTMX, data={'copy': kept.name}).get_data(as_text=True)
    assert snapshot(made.folder) == old_files and replace._database(made.link, 1) == old_rows


def test_nothing_is_removed_without_a_good_copy_or_while_work_is_going_on(web, season, client, made, monkeypatch):
    old_files, old_rows = snapshot(made.folder), replace._database(made.link, 1)
    seen = {'seen': seen_in(web.get(f'{made.url}/replace', headers=HTMX).get_data(as_text=True))}

    def press():
        html = web.post(f'{made.url}/replace', headers=HTMX, data=seen).get_data(as_text=True)
        assert snapshot(made.folder) == old_files and replace._database(made.link, 1) == old_rows
        return html
    task = json.dumps({'job_id': 'busy', 'action': 'textoviva_rerender', 'author': 'Jason Kane', 'title': 'Test Season'})
    for queue in ('chapter_render_jobs', 'chapter_render_jobs:processing', 'video_render_jobs'):
        client.lists[queue] = [task]
        assert 'has a job waiting or running for this book' in press()
        client.lists[queue] = []
    with books.storage.book_lock('Jason Kane', 'Test Season'):
        assert 'Something is using this book right now' in press()
    with monkeypatch.context() as patch:
        patch.setattr(replace, 'SPARE', 10 ** 18)
        assert 'There isn’t room' in press()
    with monkeypatch.context() as patch:
        patch.setattr(replace.shutil, 'copy2', lambda source, target: target.write_bytes(b'garbled'))
        assert 'A complete copy couldn’t be made' in press()
    assert not list(made.home.iterdir())
    # A copy damaged later is refused too.
    assert 'nothing made from the old text' in web.post(f'{made.url}/replace', headers=HTMX, data=seen).get_data(as_text=True)
    kept, = made.home.iterdir()
    replaced = snapshot(made.folder)
    (kept / 'chapter/paragraphs/000000/ph_0.wav').write_bytes(b'garbled')
    for name, message in ((kept.name, 'damaged'), ('../0002', 'No such copy'), ('0001-20200101T000000000000Z', 'isn’t there')):
        html = web.post(f'{made.url}/restore', headers=HTMX, data={'copy': name}).get_data(as_text=True)
        assert message in html and snapshot(made.folder) == replaced


def test_replacing_waits_for_the_check_and_warns_about_text_edited_in_the_book(web, season, client, made):
    path = made.folder / 'english/chapter.sections.json'
    sections = json.loads(path.read_text())
    sections[-1]['ops'] = [{'insert': 'Edited in the book.\n'}]
    path.write_text(json.dumps(sections))
    with store.changing(season) as story:
        drafting.save(story, 'part1_scene1', 'Changed once more.', 2)
    assert 'Shows what would be removed and the estimated re-render time' in web.get(made.page).get_data(as_text=True)
    html = web.get(f'{made.url}/replace', headers=HTMX).get_data(as_text=True)
    assert 'Those edits aren’t in this draft' in html and 'Check the continuity first' in html
    assert 'Replace it with this draft' not in html
    pressed = web.post(f'{made.url}/replace', headers=HTMX, data={'seen': seen_in(html)}).get_data(as_text=True)
    assert 'Check the continuity first' in pressed and not made.home.exists()
