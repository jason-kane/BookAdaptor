"""StoryBuilder pages. Every action answers with HTML: the panel it was sent from,
plus whichever other parts of the page the change touched.
"""
import logging
from pathlib import Path
import re
from urllib.parse import unquote

from flask import Blueprint, make_response, redirect, render_template, request, url_for
from markupsafe import Markup

from artifact_editor.genres import GENRES

from . import (books, catalog, drafting, estimate, jobs, phrase_sync, render, replace, script, script_import, script_repair,
               store)
from .models import JOB_KINDS

log = logging.getLogger(__name__)
bp = Blueprint('story_builder', __name__, template_folder=str(Path(__file__).parent / 'pages'))
CHANGED = 'This changed while you were editing. Your words are still here; save again to use them.'


@bp.errorhandler(store.NotFound)
def not_found(_error):
    return render_template('404.html'), 404


@bp.errorhandler(catalog.TemplateError)
def bad_template(error):
    return render_template('story_builder/problem.html', message=str(error), story=None, section='story_builder'), 500


def _wants_fragment():
    return request.headers.get('HX-Request') == 'true'


def _whole_number(name):
    try:
        return int(float(request.form.get(name, '')))
    except (ValueError, OverflowError):
        return None


def _page(story_id):
    return redirect(url_for('story_builder.build', story_id=story_id), code=303)


def _announce(story_id):
    """Refresh other open pages. The change is already saved, so a failure here is harmless."""
    client = jobs.redis_connection()
    try:
        jobs.announce(client, story_id)
    finally:
        client.close()


def _ai():
    client = jobs.redis_connection()
    try:
        return jobs.ai_help(client)
    finally:
        client.close()


def _fragments(story, ai, link=None):
    """The parts of the page the request came from: a script, or the story's own page.

    A script names its episode in a header, because a chapter page can show it too.
    """
    number = request.headers.get('X-Story-Script', '')
    if not re.fullmatch(r'\d{1,4}', number, re.ASCII):
        found = re.search(rf'/{story.id}/scripts/(\d+)', request.headers.get('HX-Current-URL', ''))
        number = found and found[1]
    return render.script_fragments(story, ai, int(number)) if number else render.fragments(story, ai, link)


def _change(story_id, action, *, main='', close=False, show_question=False, sync_key=None):
    """Run ``action`` on the locked story and return the parts of the page it changed.

    ``main`` answers the element that sent the request. ``show_question`` puts the
    next question there. ``close`` tells the page the editor is finished with.
    """
    ai = _ai()
    with store.changing(story_id) as story:
        before = _fragments(story, ai)
        changed = action(story)
        number = catalog.of(story).passage[sync_key].beat.chapter if sync_key and changed else None
        if number is not None and not store.chapter(story, number).book_text_hash:
            number = None
        after = _fragments(story, ai) if number is None else None
    confirm = False
    if number is not None:
        # The edit is already committed. A busy book, a warning, or a disk
        # error must leave the user's new draft saved in StoryBuilder.
        with store.changing(story_id) as story:
            notice = ''
            try:
                confirm = replace.sync(story, number)
            except (replace.Refused, books.BookError) as error:
                confirm, notice = True, str(error)
            except OSError:
                log.exception('Could not sync the StoryBuilder edit to the book')
                confirm, notice = True, 'The book could not be updated. Try again after checking its files.'
            if confirm:
                main = _replace_content(story, number, notice=notice, updating=True)
                close = False
                heading = f'{catalog.of(story).word} {number}'
                scripted = bool(script.settings(story))
            after = _fragments(story, ai)
    _announce(story_id)
    if not _wants_fragment():
        if number is not None and confirm:
            if scripted:
                return script_page(story_id, number, editor=main, heading=heading)
            return _editor_page(story_id, main, heading)
        return _page(story_id)
    return _parts(before, after, main=main, close=close, show_question=show_question, in_book=number is not None and not confirm)


def _parts(before, after, *, main='', close=False, show_question=False, in_book=False):
    """``in_book`` tells a chapter page that its timeline and text have changed too."""
    skip = ('story-question',) if show_question else ()
    if show_question:
        main = after['story-question'][1]
    response = make_response(main + render.out_of_band(render.differences(before, after, skip=skip)))
    if close:
        response.headers['HX-Trigger-After-Settle'] = 'story-editor-close'
    if in_book:
        response.headers['HX-Trigger'] = 'story-book-changed'
    return response


# Pages

@bp.get('/')
def index():
    return render_template('story_builder/list.html', stories=store.recent_stories(), section='story_builder',
                           names=_Names())


class _Names(dict):
    """Template names by key, looked up as the list needs them."""
    def __missing__(self, key):
        try:
            return self.setdefault(key, catalog.load(key).name)
        except catalog.TemplateError:
            return key


def _sizes():
    return {name: _whole_number(name) for name in catalog.SIZES if request.form.get(name, '').strip()}


def _new_page(**values):
    templates, broken = catalog.available()
    return render_template('story_builder/new.html', **{
        'notes': '', 'title': '', 'error': '', 'author': books.default_author(), 'ai': _ai(),
        'section': 'story_builder', 'templates': templates, 'broken': broken, 'chosen': catalog.DEFAULT, 'sizes': {},
        'genre_options': GENRES, 'genres': [],
        **values})


@bp.get('/new')
def new():
    return _new_page()


@bp.post('/new')
def create():
    notes, title = request.form.get('notes', ''), request.form.get('title', '')
    template = request.form.get('template', catalog.DEFAULT)
    sizes, genres = _sizes(), request.form.getlist('genres')
    try:
        if 'provider' in request.form:
            store.set_provider(request.form['provider'])
        story_id = store.create(notes, title, template, sizes, genres=genres)
    except (store.Invalid, books.BookError) as error:
        return _new_page(notes=notes, title=title, chosen=template, sizes=sizes, genres=genres, error=str(error)), 400
    client = jobs.redis_connection()
    try:
        jobs.submit(client, story_id, 'sort_intake', expected=request.form.get('provider'))
    except (jobs.NotReady, store.Invalid):
        pass  # The build page says so and offers the button.
    finally:
        client.close()
    return _page(story_id)


@bp.get('/<uuid:story_id>/')
def build(story_id, editor='', heading=''):
    client = jobs.redis_connection()
    try:
        try:
            jobs.recover_interrupted(client)
        except Exception:
            log.warning('Could not check for interrupted StoryBuilder jobs', exc_info=True)
        ai = jobs.ai_help(client)
    finally:
        client.close()
    with store.changing(story_id) as story:
        link = books.find_book(story.id, story.book_author, story.book_title)
        if link.state == 'linked' and (link.author, link.title) != (story.book_author, story.book_title):
            story.book_author, story.book_title = link.author, link.title
        parts = {name: html for name, (_, html) in render.fragments(story, ai, link).items()}
        prompts, problem = _prompts(story)
        return render_template('story_builder/build.html', story=story, parts=parts, shape=catalog.of(story),
                               template_name=render.template_name(story), prompts=prompts, template_problem=problem,
                               card_id=render.element_id, editor=editor, heading=heading,
                               base=f'{render.ROOT}/{story.id}', section='story_builder')


def _prompts(story):
    try:
        return list(catalog.load(story.template).prompts.values()), ''
    except catalog.TemplateError as error:
        return [], str(error)


def _editor_page(story_id, body, heading, status=200):
    """Send the editor alone to htmx, or the whole page with the editor open to a direct visit."""
    if _wants_fragment():
        return str(body)
    return build(story_id, editor=Markup(body), heading=heading), status


def _form(template, **values):
    return Markup(render.ENV.get_template(f"story_builder/{template}").render(**{'error': '', **values}))


# One beat or entry

@bp.get('/<uuid:story_id>/items/<ref>')
def edit_item(story_id, ref):
    with store.reading(story_id) as story:
        body, heading = render.editor(story, ref, _ai()), render.label(story, store.find_item(story, ref))
    return _editor_page(story_id, body, heading)


DETAILS = ('payoff', 'planted_in', 'pays_off_in')


def _always():
    """Whether a joke was made a rule, or None if the form didn't ask. A box that isn't ticked sends nothing itself."""
    return '1' in request.form.getlist('always') if 'always' in request.form else None


def _details():
    """What was typed about a setup, or None if the form had no such fields."""
    if 'payoff' not in request.form:
        return None
    return {'payoff': request.form['payoff'], **{name: _whole_number(name) for name in DETAILS[1:]},
            'always': _always()}


def _jokes():
    """What was chosen for each joke in a scene's form, by the joke's id, or None if the form had none."""
    form = request.form
    if 'jokes_shown' not in form:
        return None
    chosen = {name: (form.get(f'joke_{name}_part', '').replace('none', ''), form.get(f'joke_{name}_how', ''))
              for name in form.getlist('jokes_shown') if name}
    if form.get('joke_new') and form.get('joke_new_part'):
        chosen[form['joke_new']] = (form['joke_new_part'], form.get('joke_new_how', ''))
    return chosen


@bp.post('/<uuid:story_id>/items/<ref>')
def save_item(story_id, ref):
    form = request.form
    links, jokes = form.getlist('links') if 'links_shown' in form else None, _jokes()

    def save(story):
        store.save_item(story, ref, form.get('value', ''), form.get('name'), _whole_number('revision'), _details(),
                        form.get('told_from'), form.get('gag'), form.get('lines'))
        if 'target_words' in form:
            store.set_target(story, ref.partition(':')[2], _whole_number('target_words'))
        if links is not None:
            store.set_links(story, ref.partition(':')[2], links)
        if jokes is not None:
            store.set_jokes(story, ref.partition(':')[2], jokes)
    try:
        return _change(story_id, save, close=True)
    except (store.Changed, store.Invalid) as error:
        draft = {name: form[name] for name in ('value', 'name', 'target_words', 'told_from', 'gag', 'lines', *DETAILS) if name in form}
        if _always() is not None:
            draft['always'] = _always()
        if jokes is not None:
            draft['jokes'] = jokes
        message = CHANGED if isinstance(error, store.Changed) else str(error)
        with store.reading(story_id) as story:
            body = render.editor(story, ref, _ai(), error=message, draft=draft)
            heading = render.label(story, store.find_item(story, ref))
        return _editor_page(story_id, body, heading, 409 if isinstance(error, store.Changed) else 400)


@bp.post('/<uuid:story_id>/items/<ref>/keep')
def keep_item(story_id, ref):
    try:
        return _change(story_id, lambda story: store.keep(story, ref, _whole_number('revision')), close=True)
    except store.Changed:
        with store.reading(story_id) as story:
            return _editor_page(story_id, render.editor(story, ref, _ai(), error='This suggestion changed. '
                                                        'Read it again before you keep it.'), ref, 409)


@bp.post('/<uuid:story_id>/items/<ref>/ask')
def ask_item(story_id, ref):
    return _change(story_id, lambda story: store.take_back(story, ref), close=True)


@bp.post('/<uuid:story_id>/items/<ref>/suggest')
def suggest_item(story_id, ref):
    return _submit(story_id, 'suggest', [ref], close=True)


@bp.post('/<uuid:story_id>/items/<ref>/delete')
def delete_item(story_id, ref):
    try:
        return _change(story_id, lambda story: store.delete_entry(story, ref), close=True)
    except store.Invalid as error:
        with store.reading(story_id) as story:
            return _editor_page(story_id, render.editor(story, ref, _ai(), error=str(error)), ref, 400)


@bp.get('/<uuid:story_id>/entries/new')
def new_entry(story_id, error='', status=200):
    with store.reading(story_id) as story:
        shape = catalog.of(story)
        section = shape.free.get(request.values.get('section', ''))
        if section is None:
            raise store.NotFound('No such section')
        body = _form('_new_entry.html', base=f'{render.ROOT}/{story_id}', section=section.key, label=section.add,
                     error=error, setup=section.role == 'setup', joke=section.role == 'joke', word=shape.word.lower(), count=len(shape.parts),
                     always=_always(), **{name: request.form.get(name, '') for name in ('name', 'value', *DETAILS)})
    return _editor_page(story_id, body, f'Add {section.add}', status)


@bp.post('/<uuid:story_id>/entries')
def add_entry(story_id):
    form = request.form
    try:
        return _change(story_id, lambda story: store.add_entry(
            story, form.get('section', ''), form.get('name', ''), form.get('value', ''), _details()), close=True)
    except store.Invalid as error:
        return new_entry(story_id, str(error), 400)


# Plot beats, which measure how full an episode is

@bp.get('/<uuid:story_id>/plot/<key>')
@bp.get('/<uuid:story_id>/plot/<key>/<uuid:identity>')
def edit_plot(story_id, key, identity=None, status=200, **values):
    with store.reading(story_id) as story:
        body = render.plot_editor(story, key, identity, **values)
    return _editor_page(story_id, body, 'Plot beat', status)


@bp.post('/<uuid:story_id>/plot/<key>')
@bp.post('/<uuid:story_id>/plot/<key>/<uuid:identity>')
def save_plot(story_id, key, identity=None):
    draft = {name: request.form.get(name, '') for name in ('value', 'kind', 'size')}

    def save(story):
        if identity:
            store.save_plot(story, key, identity, *draft.values(), _whole_number('revision'))
        else:
            store.add_plot(story, key, *draft.values())
    try:
        return _change(story_id, save, close=True)
    except (store.Changed, store.Invalid) as error:
        changed = isinstance(error, store.Changed)
        return edit_plot(story_id, key, identity, 409 if changed else 400, error=CHANGED if changed else str(error), draft=draft)


@bp.post('/<uuid:story_id>/plot/<key>/<uuid:identity>/delete')
def delete_plot(story_id, key, identity):
    return _change(story_id, lambda story: store.delete_plot(story, key, identity), close=True)


@bp.post('/<uuid:story_id>/plot/<key>/fits')
def plot_fits(story_id, key):
    return _change(story_id, lambda story: store.plot_still_fits(story, key))


# Questions

QUESTION_ACTIONS = {
    'skip': store.skip,
    'mine': lambda story, key: store.settle(story, key, 'mine'),
    'proposal': lambda story, key: store.settle(story, key, 'proposal'),
}


@bp.post('/<uuid:story_id>/questions/<any(answer, skip, decide, mine, proposal):action>')
def question(story_id, action):
    form, key = request.form, request.form.get('key', '')
    handed = []

    def apply(story):
        if action == 'answer':
            store.answer(story, key, form.get('answer', ''), form.get('name'), _whole_number('revision'))
        elif action == 'decide':
            handed.append(store.hand_over(story, key))
        else:
            QUESTION_ACTIONS[action](story, key)
    try:
        response = _change(story_id, apply, show_question=True)
    except (store.Changed, store.Invalid) as error:
        message = str(error) if isinstance(error, store.Invalid) else (
            'The story changed while you were writing. Check this is still the question you want to answer.')
        with store.reading(story_id) as story:
            body = render.question(story, _ai(), message,
                                   {'answer': form.get('answer', ''), 'name': form.get('name', '')}, key)
        return str(body) if _wants_fragment() else _page(story_id)
    if handed and handed[0]:
        client = jobs.redis_connection()
        try:
            jobs.submit(client, story_id, 'suggest', handed[0], form.get('provider'))
        except (jobs.NotReady, store.Invalid):
            pass  # It stays marked as left to the AI, with a button to ask later.
        finally:
            client.close()
        # Open pages, this one included, hear about the job over the WebSocket.
    return response


# Model jobs

def _submit(story_id, kind, targets, *, close=False):
    client, message, expected = jobs.redis_connection(), '', request.form.get('provider')
    try:
        ai = jobs.ai_help(client)
        with store.reading(story_id) as story:
            before = _fragments(story, ai)
            if targets is None:
                targets = sorted(store.handed_over(story))
        try:
            for target in targets:
                jobs.submit(client, story_id, kind, target, expected)
        except (jobs.NotReady, store.Invalid) as error:
            message = str(error)
    finally:
        client.close()
    if not _wants_fragment():
        return _page(story_id)
    with store.reading(story_id) as story:
        response = _parts(before, _fragments(story, ai), close=close and not message)
    if message:
        response.set_data(Markup('<wa-callout variant="warning" size="s" role="alert">{}</wa-callout>').format(message)
                          + Markup(response.get_data(as_text=True)))
    return response


@bp.post('/<uuid:story_id>/ai')
def choose_ai(story_id):
    """Switch every story between Hosted and Local. Jobs already asked for keep their provider."""
    before_ai = _ai()
    try:
        store.set_provider(request.form.get('provider', ''))
    except store.Invalid as error:
        log.info('StoryBuilder AI choice declined: %s', error)
    _announce(None)
    if not _wants_fragment():
        return _page(story_id)
    ai = _ai()
    with store.reading(story_id) as story:
        return _parts(_fragments(story, before_ai), _fragments(story, ai))


@bp.post('/<uuid:story_id>/jobs')
def start_job(story_id):
    kind = request.form.get('kind', 'suggest')
    if kind not in JOB_KINDS:
        raise store.NotFound('No such job')
    return _submit(story_id, kind, None if kind == 'suggest' else [request.form.get('target', '')])


@bp.post('/<uuid:story_id>/jobs/<uuid:job_id>/<any(cancel, retry):action>')
def job_action(story_id, job_id, action):
    client = jobs.redis_connection()
    try:
        ai = jobs.ai_help(client)
        with store.reading(story_id) as story:
            before = _fragments(story, ai)
        try:
            if action == 'cancel':
                jobs.cancel(client, story_id, job_id)
            else:
                jobs.retry(client, story_id, job_id, request.form.get('provider'))
        except (jobs.NotReady, store.Invalid) as error:
            log.info('StoryBuilder job action declined: %s', error)
    finally:
        client.close()
    if not _wants_fragment():
        return _page(story_id)
    with store.reading(story_id) as story:
        return _parts(before, _fragments(story, ai))


# Parts of a longer story

@bp.post('/<uuid:story_id>/parts/<int:number>/scenes')
def change_scenes(story_id, number):
    """Add or remove a scene. The page is loaded again, because it gains or loses parts."""
    more = request.form.get('change') == 'more'
    try:
        with store.changing(story_id) as story:
            store.change_scenes(story, number, more)
    except store.Invalid as error:
        return _editor_page(story_id, _form('_problem.html', message=str(error)), 'Scenes')
    _announce(story_id)
    if not _wants_fragment():
        return _page(story_id)
    response = make_response('')
    response.headers['HX-Refresh'] = 'true'
    return response


@bp.post('/<uuid:story_id>/chapters/<int:number>/checked')
def checked(story_id, number):
    try:
        return _change(story_id, lambda story: drafting.mark_checked(story, number))
    except store.Invalid as error:
        log.info('StoryBuilder check declined: %s', error)
        return _page(story_id) if not _wants_fragment() else ''


# Prose

@bp.get('/<uuid:story_id>/drafts/estimate')
def estimate_draft(story_id):
    """Say what a part or a range will take before any of it is asked for."""
    scope, first, last = (request.args.get(name, '') for name in ('scope', 'first', 'last'))
    ai = _ai()
    with store.reading(story_id) as story:
        try:
            found = estimate.of(story, scope or f'parts:{first}-{last}', ai)
        except store.NotFound:
            shape = catalog.of(story)
            body = _form('_problem.html', message=f'Choose {shape.word.lower()}s from 1 to {len(shape.parts)}, '
                                                  'with the first before the last.')
            return _editor_page(story_id, body, 'Draft')
        body = render.cost(story, found, ai)
    return _editor_page(story_id, body, 'Draft')


@bp.post('/<uuid:story_id>/drafts')
def start_draft(story_id):
    """Draft one passage, a part, a range, or everything. Prose that exists is kept, unless it is asked for again."""
    client, message = jobs.redis_connection(), ''
    scope, agreed = request.form.get('scope', ''), 'agreed' in request.form
    try:
        ai = jobs.ai_help(client)
        with store.reading(story_id) as story:
            before = _fragments(story, ai)
        try:
            drafting.submit(client, story_id, scope, request.form.get('provider'), agreed)
        except (jobs.NotReady, store.Invalid) as error:
            message = str(error)
    finally:
        client.close()
    if not _wants_fragment():
        return _page(story_id)
    with store.reading(story_id) as story:
        if message and agreed:
            return str(_form('_problem.html', message=message))
        if message and scope.startswith('beat:'):
            return str(render.draft_editor(story, scope.partition(':')[2], ai, error=message))
        return _parts(before, _fragments(story, ai), close=agreed or scope.startswith('beat:'))


@bp.post('/<uuid:story_id>/drafts/runs/<uuid:run_id>/cancel')
def cancel_draft(story_id, run_id):
    client = jobs.redis_connection()
    try:
        ai = jobs.ai_help(client)
        with store.reading(story_id) as story:
            before = _fragments(story, ai)
        drafting.cancel(client, story_id, run_id)
    finally:
        client.close()
    if not _wants_fragment():
        return _page(story_id)
    with store.reading(story_id) as story:
        return _parts(before, _fragments(story, ai))


@bp.get('/<uuid:story_id>/drafts/<key>')
def edit_draft(story_id, key):
    with store.reading(story_id) as story:
        body, heading = render.draft_editor(story, key, _ai()), catalog.of(story).beat[key].label
    return _editor_page(story_id, body, heading)


@bp.post('/<uuid:story_id>/drafts/<key>')
def save_draft(story_id, key):
    form = request.form
    version, number = _whole_number('version'), _whole_number('number')

    def save(story):
        if number is None:
            return drafting.save(story, key, form.get('text', ''), version)
        return drafting.bring_back(story, key, number, version)
    try:
        return _change(story_id, save, close=True, sync_key=key)
    except (store.Changed, store.Invalid) as error:
        message = CHANGED if isinstance(error, store.Changed) else str(error)
        with store.reading(story_id) as story:
            body = render.draft_editor(story, key, _ai(), error=message, text=form.get('text'))
            heading = catalog.of(story).beat[key].label
        return _editor_page(story_id, body, heading, 409 if isinstance(error, store.Changed) else 400)


# Film scripts

@bp.get('/<uuid:story_id>/scripts/<int:number>')
def script_page(story_id, number, editor='', heading=''):
    ai = _ai()
    with store.reading(story_id) as story:
        shape, parts = catalog.of(story), {name: html for name, (_, html) in render.script_fragments(story, ai, number).items()}
        scenes = [f'story-script-{passage.key}' for passage in shape.in_part(number)]
        return render_template('story_builder/script.html', story=story, shape=shape, number=number, parts=parts, scenes=scenes, editor=editor,
                               heading=heading, heading_text=f'{shape.word} {number} script', base=f'{render.ROOT}/{story.id}',
                               section='story_builder')


def _part(value):
    return value if value == 'scene' else int(value) if value.isdecimal() and len(value) < 5 else -1


def _script_page(story_id, key, body, status=200):
    """The editor alone for htmx, or the script page with it open for a direct visit."""
    if _wants_fragment():
        return str(body)
    with store.reading(story_id) as story:
        number, heading = catalog.of(story).beat[key].chapter, render.beat_label(catalog.of(story), key)
    return script_page(story_id, number, Markup(body), heading), status


@bp.get('/<uuid:story_id>/scripts/<key>/edit')
def edit_script(story_id, key):
    part, seen = _part(request.args.get('part', '')), request.args.get('seen', '')
    with store.reading(story_id) as story:
        now = render.script_token(story, key)
        if part != 'scene' and seen != now:
            body = _form('_problem.html', message='The script changed since this page was loaded. Reload the page, and choose it again.')
        else:
            body = render.script_editor(story, key, part, seen, add=request.args.get('add', ''))
    return _script_page(story_id, key, body)


def _script_values(part, kind):
    """The fields of the form for one element, or for a scene's heading."""
    form = request.form

    def lines(name):
        return [line.strip() for line in form.get(name, '').splitlines() if line.strip()]
    if part == 'scene':
        return {'heading': {name: form.get(name, '') for name in ('place', 'inside', 'time')}, 'set': form.get('set', ''),
                'light': {name: form.get(f'light_{name}', '') for name in script.LIGHT}, 'props': lines('props'),
                'wears': [{'name': name.strip(), 'clothes': clothes.strip()} for name, _, clothes in
                          (line.partition(':') for line in lines('wears'))]}
    found = {name: form[name] for name in ('see', 'text', 'delivery', 'mode', 'framing') if name in form}
    if 'seconds' in form:
        found['seconds'] = _whole_number('seconds') or 0
    if 'speaker' in form:
        found['speaker'] = unquote(form['speaker'])
    if kind == 'action':
        found['gag'] = 'gag' in form
        found['who'] = [{'name': unquote(form[name]), 'pose': form.get(f'pose_{at}', ''), 'doing': form.get(f'doing_{at}', '')}
                        for at in range(50) for name in (f'who_{at}',) if form.get(name) and f'gone_{at}' not in form]
    return found


@bp.post('/<uuid:story_id>/scripts/<key>')
def save_script(story_id, key):
    """Make one change to a scene's script: save, add, move, or delete an element, or change its heading."""
    form, action = request.form, request.form.get('action', '')
    part, kind = _part(form.get('part', '')), form.get('kind', '')
    if action not in ('save', 'add', 'scene', 'up', 'down', 'delete', 'aside') or kind and kind not in script.KINDS:
        raise store.NotFound('No such change')
    values = _script_values(part, kind) if action in ('save', 'add', 'scene') else {}
    if action == 'add':
        values['kind'] = kind

    def save(story):
        if key not in catalog.of(story).passage:
            raise store.NotFound('No such script')
        if action == 'aside':
            return drafting.start_over(story, key, form.get('seen', ''))
        return drafting.save_script(story, key, form.get('seen', ''), action, part if part != 'scene' else None, **values)
    try:
        return _change(story_id, save, close=True, sync_key=key)
    except (store.Changed, store.Invalid) as error:
        changed = isinstance(error, store.Changed)
        with store.reading(story_id) as story:
            try:
                if action not in ('save', 'add', 'scene'):
                    raise store.NotFound(str(error))
                body = render.script_editor(story, key, part, '', add=kind if action == 'add' else '', row=values,
                                            error=CHANGED if changed else str(error))
            except store.NotFound:  # What was being changed has gone.
                body = _form('_problem.html', message='The script changed since this page was loaded. Reload the page, and try again.')
        return _script_page(story_id, key, body, 409 if changed else 400)


def _preview(story, number, notice=''):
    """Show what the book would get from a script. Nothing is written until the person says so."""
    link, reason, found = _part_of(story, number), '', None
    state = drafting.chapter_state(story, number)
    try:
        drafting.ready(story, number)
        if link.state != 'linked':
            raise books.BookError(link.message)
        found = script_import.preview(replace._chapter(link, number), state.passages, catalog.of(story).words_per_minute)
    except (store.Invalid, books.BookError) as error:
        reason = str(error)
    return render.replace_work(story, number, link, '_put_in.html', preview=found, reason=reason, notice=notice,
                               draft_revision=replace.draft_revision(story, state))


@bp.get('/<uuid:story_id>/chapters/<int:number>/book')
def preview_chapter(story_id, number):
    with store.reading(story_id) as story:
        shape = catalog.of(story)
        if number not in shape.parts or not script.settings(story):
            raise store.NotFound('No such script')
        return _editor_page(story_id, _preview(story, number), f'{shape.word} {number}')


@bp.post('/<uuid:story_id>/chapters/<int:number>/book')
def chapter_to_book(story_id, number):
    ai = _ai()
    with store.reading(story_id) as story:
        shape = catalog.of(story)
        if number not in shape.parts:
            raise store.NotFound('No such chapter')
        if replace.has_work(books.find_book(story.id, story.book_author, story.book_title), number):
            return _replace_page(story_id, story, number)  # New words alone would leave the old recordings and pictures.

    def parts(story):
        return _fragments(story, ai, books.find_book(story.id, story.book_author, story.book_title))
    shown = request.form.get('draft_revision')
    try:
        with store.changing(story_id) as story:
            if shown is not None and shown != replace.draft_revision(story, drafting.chapter_state(story, number)):
                return _editor_page(story_id, _preview(story, number, 'The script changed after you opened this. Look it over again.'),
                                    f'{shape.word} {number}')
            before = parts(story)
            drafting.put_in_book(story, number, request.form.get('seen', ''))
            after = parts(story)
    except (drafting.InBook, store.Invalid, books.BookError) as error:
        with store.reading(story_id) as story:
            if isinstance(error, drafting.InBook):
                body = render.replace_in_book(story, number, error.current)
            else:
                body = _form('_problem.html', message=str(error))
        return _editor_page(story_id, body, f'{shape.word} {number}')
    _announce(story_id)
    return _parts(before, after, close=True, in_book=True) if _wants_fragment() else _page(story_id)


# Replacing a chapter that the app has already made things from

def _part_of(story, number):
    if number not in catalog.of(story).parts:
        raise store.NotFound('No such chapter')
    return books.find_book(story.id, story.book_author, story.book_title)


def _replace_content(story, number, notice='', *, updating=False):
    """Say what replacing the chapter would remove, or why it can't be done yet."""
    link, reason, patch = _part_of(story, number), '', None
    state = drafting.chapter_state(story, number)
    try:
        replace.ready(story, number, updating=updating)
    except replace.Refused as error:
        reason = str(error)
    if link.state != 'linked':
        contents, copies, edited, titled, reason = None, [], False, None, link.message
    else:
        book_hash = books.book_text_hash(link, number)
        chapter = replace._chapter(link, number) if updating or book_hash or replace.has_work(link, number) else None
        contents = replace.look(link, number, chapter) if chapter else None
        copies, title = replace.backups(link, number), drafting.part_title(story, number)
        published_hash = store.chapter(story, number).book_text_hash
        edited = (book_hash not in (None, published_hash)
                  or bool(contents and contents.sections_edited))
        titled = books.chapter_title(link, number, title) if title is not None else None
        if updating and chapter and not reason and not edited:
            patch = phrase_sync.plan(chapter, state, published_hash)
    if patch is not None:
        return render.replace_work(
            story, number, link, '_replace_phrases.html', contents=contents,
            copies=copies, patch=patch, notice=notice, draft_revision=replace.draft_revision(story, state),
            rerender_time=replace.phrase_rerender_time(contents, patch),
        )
    made = None
    if contents and not reason and script.settings(story):
        made = script_import.preview(chapter, state.passages, catalog.of(story).words_per_minute)
    return render.replace_work(
        story, number, link, made=made, contents=contents, copies=copies, edited=edited, titled=titled,
        reason=reason, notice=notice, state=state, updating=updating,
        draft_revision=replace.draft_revision(story, state) if updating else '',
        rerender_time=replace.rerender_time(link, number, contents, state.words) if contents else '',
    )


def _replace_page(story_id, story, number, notice='', status=200, *, updating=False):
    body = _replace_content(story, number, notice, updating=updating)
    return _editor_page(story_id, body, f'{catalog.of(story).word} {number}', status)


@bp.get('/<uuid:story_id>/chapters/<int:number>/replace')
def replace_chapter(story_id, number):
    with store.reading(story_id) as story:
        return _replace_page(story_id, story, number, updating=request.args.get('updating') == '1')


@bp.post('/<uuid:story_id>/chapters/<int:number>/replace')
def replace_chapter_now(story_id, number):
    updating = request.form.get('updating') == '1'
    phrases_only = request.form.get('scope') == 'phrases'
    return _swap(story_id, number, lambda story: replace.replace(
        story, number, request.form.get('seen', ''), revision=request.form.get('draft_revision', ''),
        updating=updating, phrases_only=phrases_only,
    ), 'phrases' if phrases_only else 'replaced', updating=updating or phrases_only)


@bp.post('/<uuid:story_id>/chapters/<int:number>/restore')
def restore_chapter(story_id, number):
    return _swap(story_id, number, lambda story: replace.restore(story, number, request.form.get('copy', '')), 'restored')


def _repair_page(story_id, story, number, notice=''):
    """Say what putting a script's timeline right would change."""
    link, reason, repair, contents = _part_of(story, number), '', None, None
    state = drafting.chapter_state(story, number)
    try:
        replace.ready(story, number, updating=True)
        if link.state != 'linked':
            raise replace.Refused(link.message)
        chapter = replace._chapter(link, number)
        repair = script_repair.plan(chapter, state, store.chapter(story, number).book_text_hash)
        contents = replace.look(link, number, chapter)
        if repair is None:
            reason = 'The script and the book don’t match line for line, so this needs the whole episode put in again.'
    except replace.Refused as error:
        reason = str(error)
    body = render.replace_work(story, number, link, '_repair.html', repair=repair, contents=contents, reason=reason,
                               notice=notice, draft_revision=replace.draft_revision(story, state))
    return _editor_page(story_id, body, f'{catalog.of(story).word} {number}')


@bp.get('/<uuid:story_id>/chapters/<int:number>/repair')
def repair_chapter(story_id, number):
    with store.reading(story_id) as story:
        return _repair_page(story_id, story, number)


@bp.post('/<uuid:story_id>/chapters/<int:number>/repair')
def repair_chapter_now(story_id, number):
    return _swap(story_id, number, lambda story: replace.replace(
        story, number, request.form.get('seen', ''), revision=request.form.get('draft_revision', ''), repair=True), 'repaired')


def _swap(story_id, number, action, done, *, updating=False):
    ai = _ai()

    def parts(story):
        return _fragments(story, ai, _part_of(story, number))
    try:
        with store.changing(story_id) as story:
            before = parts(story)
            copy = action(story)
            after, link = parts(story), _part_of(story, number)
            body = render.replace_work(story, number, link, '_replace_done.html', done=done, copy=copy,
                                       scripted=bool(script.settings(story)))
            heading = f'{catalog.of(story).word} {number}'
    except replace.Stopped as error:
        with store.reading(story_id) as story:
            body = render.replace_work(story, number, _part_of(story, number), '_replace_stopped.html', stopped=error)
            return _editor_page(story_id, body, f'{catalog.of(story).word} {number}')
    except replace.Refused as error:
        with store.reading(story_id) as story:
            if done == 'repaired':
                return _repair_page(story_id, story, number, notice=str(error))
            return _replace_page(story_id, story, number, notice=str(error), updating=updating)
    _announce(story_id)
    return _parts(before, after, main=body, in_book=True) if _wants_fragment() else _editor_page(story_id, body, heading)


# The story and its book

@bp.route('/<uuid:story_id>/title', methods=['GET', 'POST'])
def title(story_id):
    base = f'{render.ROOT}/{story_id}'
    if request.method == 'GET':
        with store.reading(story_id) as story:
            body = _form('_title_form.html', base=base, title='' if story.working_title else story.title)
        return _editor_page(story_id, body, 'Story title')
    wanted = request.form.get('title', '')

    def change(story):
        store.rename(story, wanted, books.find_book(story.id, story.book_author, story.book_title))
    try:
        response = _change(story_id, change, close=True)
    except (store.Invalid, books.BookError) as error:
        return _editor_page(story_id, _form('_title_form.html', base=base, title=wanted, error=str(error)),
                            'Story title', 400)
    if _wants_fragment():
        with store.reading(story_id) as story:
            link = books.find_book(story.id, story.book_author, story.book_title)
            response.set_data(response.get_data(as_text=True)
                              + render.out_of_band([render.fragments(story, _ai(), link)['story-book'][1]]))
    return response


@bp.post('/<uuid:story_id>/book')
def make_book(story_id):
    """Give a story whose book is gone a new empty one."""
    with store.changing(story_id) as story:
        if books.find_book(story.id, story.book_author, story.book_title).state == 'missing':
            try:
                with books.new_book(story.id, '' if story.working_title else story.title) as (link, _):
                    story.book_author, story.book_title = link.author, link.title
                    for chapter in story.chapters:
                        chapter.book_text_hash = chapter.book_text_seen_at = None
                    for beat in story.beats:
                        beat.book_text_hash = None
            except books.BookError as error:
                return render_template('story_builder/problem.html', message=str(error), story=story,
                                       section='story_builder'), 409
    return _page(story_id)


@bp.post('/<uuid:story_id>/delete')
def delete(story_id):
    """Delete the story record. The book and everything in it stay in the Library."""
    client = jobs.redis_connection()
    try:
        with store.reading(story_id) as story:
            active = [job.id for job in story.jobs if job.state in jobs.ACTIVE_JOB_STATES]
            run = drafting.active_run(story)
            running = run and run.id
        for job_id in active:
            jobs.cancel(client, story_id, job_id)
        if running:
            drafting.cancel(client, story_id, running)
    finally:
        client.close()
    try:
        store.delete(story_id)
    except books.BookError as error:
        with store.reading(story_id) as story:
            return render_template('story_builder/problem.html', message=str(error), story=story,
                                   section='story_builder'), 409
    return redirect(url_for('story_builder.index'), code=303)
