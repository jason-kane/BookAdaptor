"""Turn a story into HTML fragments, the same way for page loads and live updates.

This uses its own Jinja environment so the WebSocket service can render without
the Flask app. Everything is escaped: story and model text is never markup.
"""
import hashlib
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup

from . import books, catalog, comedy, drafting, estimate as estimates, fullness, intake, script, steps, store, writing

ROOT = '/story-builder'
ENV = Environment(loader=FileSystemLoader(Path(__file__).parent / 'pages'), autoescape=True,
                  undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
STATE_LABELS = {'missing': 'Empty', 'suggested': 'Suggested', 'yours': 'Yours'}
STATE_VARIANTS = {'missing': 'neutral', 'suggested': 'warning', 'yours': 'success'}


def label(story, item):
    return intake.label(catalog.of(story), item)


def element_id(ref):
    return 'story-card-' + ref.replace(':', '-')


def _card(story, item, waiting, used, funny):
    shape, state = catalog.of(story), store.asked_state(item)
    scene = item.ref.startswith('beat:')
    here = [use for use in used if (use.key == item.key if scene else use.joke is item)]
    fixed = shape.definition(item.ref)
    inside = getattr(fixed, 'inside', None)
    origin = item.origin if item.state != 'missing' else getattr(item, 'name_origin', None)
    return {'ref': item.ref, 'id': element_id(item.ref), 'label': getattr(fixed, 'short', '') or label(story, item), 'name': getattr(item, 'name', ''),
            'value': item.value, 'state': state, 'state_label': STATE_LABELS[state],
            'variant': STATE_VARIANTS[state], 'by_ai': state == 'yours' and origin == 'ai',
            'waiting': item.ref in waiting, 'words': getattr(item, 'target_words', None),
            'inside': shape.beat[inside].label if inside else '', 'due': _due(shape, item),
            'linked': _linked(story, item), 'told_from': getattr(item, 'told_from', ''),
            'told_from_state': getattr(item, 'told_from_state', 'missing'),
            'gag': getattr(item, 'gag', ''), 'gag_state': getattr(item, 'gag_state', 'missing'),
            'jokes': [(use.joke.name or use.joke.value, comedy.PARTS[use.part].lower()) for use in here] if scene else [],
            'jokes_state': 'suggested' if scene and any(use.state == 'suggested' for use in here) else '',
            'always': getattr(item, 'always', False),
            'used': comedy.summary(here) if not scene else '', 'no_joke': funny and scene and not here}


def _linked(story, item):
    chosen = {link.entry_id for link in getattr(item, 'links', ())}
    return [entry.name or label(story, entry) for entry in story.entries
            if entry.id in chosen and entry.section != catalog.of(story).joke_section]


def _due(shape, item):
    """Where a setup is planted and paid off, in words."""
    if getattr(item, 'section', '') not in shape.sections or shape.sections[item.section].role != 'setup':
        held = getattr(item, 'pays_off_in', None)
        return f'Kept from the AI until {shape.word.lower()} {held}' if held else ''
    word = shape.word.lower()
    planted = f'Planted in {word} {item.planted_in}' if item.planted_in else 'Not planted yet'
    return planted + (f', pays off in {word} {item.pays_off_in}' if item.pays_off_in else ', payoff undecided')


def context(story, ai):
    waiting, shape = store.handed_over(story), catalog.of(story)
    used, funny = comedy.uses(story, shape), bool(comedy.listed(story, shape))

    def minutes(words):
        return f'{words / shape.words_per_minute:.1f}'.removesuffix('.0')

    def runs(state):
        """Minutes an episode's scripts run, silence included."""
        return f'{sum(_seconds(shape, draft) for _, _, draft in state.passages if draft) / 60:.1f}'.removesuffix('.0')
    return {'base': f'{ROOT}/{story.id}', 'story': story, 'minutes': minutes, 'runs': runs, 'clock': clock, 'on_script': False, 'shape': shape, 'ai': ai.within(shape),
            'cards': {item.ref: _card(story, item, waiting, used, funny) for item in (*story.entries, *story.beats)}}


def _seconds(shape, draft):
    return script.timing(draft.script, shape.words_per_minute)[0] if draft.script is not None else 0


def clock(seconds):
    return f'{round(seconds) // 60}:{round(seconds) % 60:02}'


def part_name(story, number):
    shape = catalog.of(story)
    return shape.parts[number] or store.find_item(story, shape.part_ref(number, 'title')).value


def _latest_jobs(story):
    latest = {}
    for job in sorted(story.jobs, key=lambda job: job.created_at):
        latest[job.kind, job.target] = job
    shown = []
    for job in latest.values():
        if job.state in ('queued', 'running', 'failed', 'discarded'):
            shown.append({'id': job.id, 'name': _job_name(story, job), 'state': job.state, 'message': job.message,
                          'hosted': job.provider == 'hosted'})
    return shown


def _hosted_use(story):
    """Tokens and cost of this story's hosted jobs, newest first."""
    shown = []
    for job in sorted((*story.jobs, *story.runs), key=lambda job: job.created_at, reverse=True):
        if job.provider == 'hosted' and job.calls:
            shown.append({'name': _job_name(story, job), 'model': job.calls[-1].model,
                          'tokens': sum((call.prompt_tokens or 0) + (call.completion_tokens or 0) for call in job.calls),
                          'cost': sum(call.cost_usd for call in job.calls),
                          'exact': all(call.basis == 'reported' for call in job.calls)})
    return shown


def _job_name(story, job):
    shape = catalog.of(story)
    return drafts_name(shape, job.scope) if hasattr(job, 'scope') else steps.name(shape, job.kind, job.target)


def drafts_name(shape, scope):
    kind, _, name = scope.partition(':')
    if scope == 'all':
        return shape.draft['all']
    if kind == 'beat':
        return f'{"Script" if shape.script else "Draft"}: {shape.beat[name].label}'
    first, _, last = name.partition('-')
    word = shape.word.lower()
    if kind == 'again':
        return f'Write {word} {first}’s script again' if shape.script else f'Redraft {word} {first}'
    verb = 'Write the script of' if shape.script else 'Draft'
    return f'{verb} {word}s {first} to {last}' if last and last != first else f'{verb} {word} {first}'


def _doing(shape, current):
    """What a run is working on now, as a label and as a sentence."""
    kind, _, number = current.partition(':')
    if not current:
        return '', 'starting'
    if not number:
        return shape.beat[current].label, f'writing {shape.beat[current].label}'
    word = shape.word.lower()
    return f'{word} {number}', {'plan_part': f'planning the scenes of {word} {number}',
                                'summary': f'summing up {word} {number}',
                                'check': f'checking the continuity of {word} {number}'}[kind]


def _run(story):
    run = drafting.last_run(story)
    if run is None:
        return None
    shape, drafted = catalog.of(story), writing.texts(story)
    if drafting.is_again(run.scope):
        drafted = drafting.without(drafted, drafting.replaceable(story, run.scope))
    passages = drafting.in_scope(shape, run.scope)
    current, doing = _doing(shape, run.current)
    return {'id': run.id, 'scope': run.scope, 'name': drafts_name(shape, run.scope), 'state': run.state,
            'message': run.message, 'hosted': run.provider == 'hosted', 'single': run.scope.startswith('beat:'),
            'current': current, 'doing': doing, 'done': sum(passage.key in drafted for passage in passages),
            'total': len(passages)}


def _passages(story, state):
    shape = catalog.of(story)
    if shape.script:
        return [{'key': passage.key, 'label': passage.beat.short or passage.beat.label, 'person': bool(draft) and draft.origin == 'person',
                 'script': bool(draft), 'seconds': _seconds(shape, draft) if draft else 0, 'wanted': script.seconds_wanted(story, passage),
                 'slug': script.slug(draft.script) if draft else '', 'prose': _prose(beat).text if not draft and _prose(beat) else '',
                 'plan_changed': bool(draft) and draft.plan_revision != beat.revision}
                for passage, beat, draft in state.passages]
    return [{'key': passage.key, 'label': ' and '.join(beat.short or beat.label for beat in passage.beats),
             'text': draft.text if draft else '', 'words': writing.count_words(draft.text) if draft else 0,
             'target': writing.target_words(story, passage), 'person': bool(draft) and draft.origin == 'person',
             'invented': draft.invented if draft else [],
             'plan_changed': bool(draft) and draft.plan_revision != beat.revision}
            for passage, beat, draft in state.passages]


def _prose(beat):
    """The last prose a scene had, from before it was written as a script."""
    return next((draft for draft in reversed(beat.drafts) if draft.text and draft.script is None), None)


def script_fragments(story, ai, number):
    """The same for one episode's script page. Raises NotFound if it has none."""
    shared, shape = {**context(story, ai), 'on_script': True}, catalog.of(story)
    if not shape.script or number not in shape.parts:
        raise store.NotFound('No such script')
    state, run, found, looks = drafting.chapter_state(story, number), _run(story), {}, 0
    busy = bool(run) and run['state'] in ('queued', 'running')
    for passage, beat, draft in state.passages:
        written, values = draft.script if draft else None, {}
        if draft:
            wrong, marks = script.problems(story, passage, written), [[] for _ in written['elements']]
            looks += len(wrong)
            general = []
            for problem in wrong:
                if problem['at'] is not None and problem['at'] < len(marks):
                    marks[problem['at']].append(problem['text'])
                else:
                    general.append(problem)
            total, silent = script.timing(written, shape.words_per_minute)
            light = {name: script.words_of(value) for name, value in written['light'].items()}
            values = {'general': general, 'marks': marks, 'total': total, 'silent': round(100 * silent / total) if total else 0,
                      'slug': script.slug(written), 'light': f"{light['quality']} {light['source']} light, {light['direction']}.".capitalize(),
                      'changed_plan': draft.plan_revision != beat.revision}
        _fragment(found, f'story-script-{passage.key}', '_script_scene.html', shared, key=passage.key, label=passage.beat.label, draft=draft,
                  script=written, seen=script.token(draft), wanted=script.seconds_wanted(story, passage), plan=beat.value, prose=_prose(beat),
                  versions=any(old.text for old in beat.drafts), modes=script.MODES, **values)
    active = {(job.kind, job.target) for job in story.jobs if job.state in ('queued', 'running')}
    link = books.find_book(story.id, story.book_author, story.book_title)
    _fragment(found, 'story-script-head', '_script_head.html', shared, state=state, name=part_name(story, number), run=run, busy=busy, looks=looks,
              link=link, passages=_passages(story, state), outdated=state.in_book != 'no' and _outdated(link, number),
              planned=sum(writing.target_words(story, passage) for passage, _, _ in state.passages))
    if state.check in ('needed', 'done'):
        _fragment(found, 'story-script-check', '_check.html', shared, state=state, busy=busy, kinds=steps.PROBLEMS,
                  summing=('summary', str(number)) in active, checking=('check', str(number)) in active)
    else:
        found['story-script-check'] = '', Markup('<div id="story-script-check" class="story-fragment" data-version=""></div>')
    return found


def _outdated(link, number):
    """The chapter was made from its script by an earlier converter, which left some things out."""
    from . import script_import
    layout = books.script_layout(link, number)
    return layout is not None and layout < script_import.LAYOUT


def script_editor(story, key, part, seen, *, add='', error='', row=None):
    """One element of a scene's script, or its heading, ready to change. ``part`` is 'scene' or a position."""
    beat, shape = store.find_item(story, f'beat:{key}'), catalog.of(story)
    if not shape.script or key not in shape.passage:
        raise store.NotFound('No such script')
    draft = script.current(story, beat)
    written, now = draft.script if draft else script.blank(), ''
    rows, known = written['elements'], script.people(story)
    if part != 'scene' and not 0 <= part < len(rows) + bool(add) or add and add not in script.KINDS:
        raise store.NotFound('No such part of the script')
    saved = written if part == 'scene' else rows[part] if not add else {
        'kind': add, 'see': '', 'who': [], 'framing': 'medium_shot', 'seconds': 0 if add == 'action' else 1, 'gag': False,
        'speaker': known[0], 'mode': 'on_screen', 'delivery': '', 'text': ''}
    if error and row and not add and part != 'scene' and row != saved:
        now = script.readable_element(saved)
    inside = [name for one in rows for name in ([one['speaker']] if one['kind'] == 'line' else [who['name'] for who in one.get('who', ())])]
    title = beat_label(shape, key) if part == 'scene' else f'{"Add: " if add else ""}{script.KINDS[saved["kind"]]}'
    return Markup(ENV.get_template('story_builder/_script_editor.html').render(
        base=f'{ROOT}/{story.id}', key=key, part=part, add=add, seen=script.token(draft), error=error, row={'kind': '', **saved, **(row or {})}, now=now,
        title=title, people=list(dict.fromkeys([*known, *inside])), kinds=script.KINDS, modes=script.MODES, places=script.PLACES,
        times=script.TIMES, lights=script.LIGHT, framings=script.FRAMINGS, poses=script.POSES))


def script_token(story, key):
    return script.token(script.current(story, store.find_item(story, f'beat:{key}')))


def beat_label(shape, key):
    return shape.beat[key].label


def _fragment(found, identity, template, shared, **values):
    body = ENV.get_template(f'story_builder/{template}').render(**shared, **values)
    version = hashlib.sha256(body.encode()).hexdigest()[:16]
    found[identity] = (version, Markup('<div id="{}" class="story-fragment" data-version="{}">{}</div>').format(
        identity, version, Markup(body)))


def fragments(story, ai, link=None):
    """Return ``{element id: (version, html)}`` for every part of the page that can change."""
    shared, shape = context(story, ai), catalog.of(story)
    ai, opened = shared['ai'], store.open_questions(story)
    cards, found = shared['cards'], {}

    def add(identity, template, **values):
        _fragment(found, identity, template, shared, **values)

    asked = [item for item in (*story.entries, *story.beats) if getattr(shape.definition(item.ref), 'asked', False)]
    add('story-question', '_question.html', question=opened[0] if opened else None, error='', draft=None,
        target=_target(story, opened), named=_named(shape, opened))
    add('story-progress', '_progress.html', total=len(asked), open_count=len(opened),
        filled=sum(store.asked_state(item) != 'missing' for item in asked),
        suggested=sum(card['state'] == 'suggested' for card in cards.values()))
    add('story-ai', '_ai.html', used=_hosted_use(story))
    add('story-jobs', '_jobs.html', jobs=_latest_jobs(story), waiting=len(store.handed_over(story)),
        sorted_before=any(job.kind == 'sort_intake' and job.state == 'complete' for job in story.jobs))
    active = {(job.kind, job.target) for job in story.jobs if job.state in ('queued', 'running')}
    totals = shape.part_words({beat.key: beat.target_words for beat in story.beats})
    names = {number: part_name(story, number) for number in shape.parts}
    if shape.has('plan_season'):
        add('story-season', '_season.html', busy=('plan_season', '') in active,
            planned=sum(card['state'] != 'missing' for ref, card in cards.items() if ref.endswith('_purpose')))
    for number, name in names.items():
        add(f'story-chapter-{number}', '_chapter.html', number=number, name=name, words=totals[number])
        if shape.repeats:
            add(f'story-part-{number}', '_part.html', number=number, busy=('plan_part', str(number)) in active,
                slots=[cards[f'entry:{slot.key}'] for slot in shape.part_slots(number)],
                scenes=[cards[f'beat:{passage.key}'] for passage in shape.in_part(number)],
                due=[entry for entry in steps.setups(story, shape) if number in (entry.planted_in, entry.pays_off_in)])
    measure = fullness.settings(story)
    if measure:
        measured, about = fullness.parts(story, measure), {'measure': measure, 'kinds': fullness.KINDS, 'sizes': fullness.SIZES, 'mins': mins}
        add('story-fullness', '_fullness.html', measured=measured, names=names, scale=fullness.scale(measured), **about)
        for part in measured:
            add(f'story-plot-{part.number}', '_plot.html', part=part, **about)
    for item in story.beats:
        if not shape.repeats:
            add(element_id(item.ref), '_card.html', card=cards[item.ref])
    for section in shape.sections.values():
        add(f'story-section-{section.key}', '_section.html', section=section,
            entries=[cards[entry.ref] for entry in story.entries if entry.section == section.key],
            gaps=[text for _, _, text in comedy.gaps(story, shape)] if section.role == 'joke' else [])
    states, run = [drafting.chapter_state(story, number) for number in shape.parts], _run(story)
    add('story-draft', '_draft.html', run=run, done=sum(state.done for state in states), total=len(shape.passages))
    busy = bool(run) and run['state'] in ('queued', 'running')
    for state in states:
        number = state.number
        add(f'story-draft-{number}', '_draft_chapter.html', state=state, passages=_passages(story, state),
            name=names[number], busy=busy, kinds=steps.PROBLEMS, summing=('summary', str(number)) in active,
            checking=('check', str(number)) in active)
        if shape.repeats:
            add(f'story-draft-head-{number}', '_draft_head.html', state=state, name=names[number])
            for tab in ('part', 'draft'):  # Outside the closed episode, so it can be seen without opening it.
                add(f'story-{tab}-redraft-{number}', '_redraft.html', state=state, passages=_passages(story, state), busy=busy)
    add('story-title', '_title.html', template_name=template_name(story))
    if link is not None:
        add('story-book', '_book.html', link=link)
        for state in states:
            saved = store.chapter(story, state.number).book_text_hash
            now, title = books.book_text_hash(link, state.number), drafting.part_title(story, state.number)
            add(f'story-draft-book-{state.number}', '_draft_book.html', link=link, state=state,
                there=now is not None, edited=now is not None and now != saved,
                titled=books.chapter_title(link, state.number, title) if now is not None and title is not None else None)
    return found


def template_name(story):
    try:
        return catalog.load(story.template).name
    except catalog.TemplateError:
        return story.template


def _named(shape, opened):
    return bool(opened) and getattr(shape.definition(opened[0].target), 'named', False)


def _target(story, opened):
    return store.find_item(story, opened[0].target) if opened else None


def question(story, ai, error='', draft=None, key=None):
    """Render just the question panel, keeping what the person typed after an error."""
    opened = store.open_questions(story)
    current = next((item for item in opened if item.key == key), opened[0] if opened else None)
    body = ENV.get_template('story_builder/_question.html').render(
        **context(story, ai), question=current, error=error, draft=draft,
        named=_named(catalog.of(story), [current] if current else []),
        target=store.find_item(story, current.target) if current else None)
    return Markup('<div id="story-question" class="story-fragment" data-version="">{}</div>').format(Markup(body))


def editor(story, ref, ai, *, error='', draft=None):
    item, shared = store.find_item(story, ref), context(story, ai)
    fixed, sections = shared['shape'].definition(ref), shared['shape'].sections
    role = '' if fixed else sections[item.section].role
    chosen = {link.entry_id for link in getattr(item, 'links', ())}
    jokes, picks = [], (draft or {}).get('jokes')
    if item in story.beats and comedy.on(story, shared['shape']):
        links = {link.entry_id: (link.part, link.note) for link in item.links if link.part}
        jokes = [(entry, *(picks.get(str(entry.id), ('', '')) if picks is not None else links.get(entry.id, ('', ''))))
                 for entry in comedy.listed(story, shared['shape'])]
    return Markup(ENV.get_template('story_builder/_editor.html').render(
        **shared, jokes=jokes, joke_parts=comedy.PARTS, speaks=getattr(item, 'section', '') == shared['shape'].lines != '', joke=role == 'joke', funny=comedy.on(story, shared['shape']), card=shared['cards'][ref], heading=label(story, item), item=item, fixed=fixed, error=error,
        draft=draft or {}, named=getattr(fixed, 'named', fixed is None), free=fixed is None, setup=role == 'setup',
        can_suggest=bool(fixed) and not getattr(fixed, 'after_draft', False), is_beat=ref.startswith('beat:'),
        choices=[(entry, shared['cards'][entry.ref], entry.id in chosen) for entry in story.entries
                 if entry.section not in ('story', 'part', shared['shape'].joke_section) and store.asked_state(entry) != 'missing']))


def mins(minutes):
    return f'{minutes:.1f}'.removesuffix('.0')


def plot_editor(story, key, identity=None, *, error='', draft=None):
    """One plot beat of a scene, or a new one."""
    scene, measure = store.find_item(story, f'beat:{key}'), fullness.settings(story)
    if measure is None:
        raise store.NotFound('This story’s template doesn’t measure plot')
    row = store.find_plot(story, key, identity) if identity else None
    values = {'value': row.value, 'kind': row.kind, 'size': row.size} if row else {'value': '', 'kind': 'episode', 'size': 'small'}
    return Markup(ENV.get_template('story_builder/_plot_editor.html').render(
        base=f'{ROOT}/{story.id}', key=key, row=row, heading=f'Plot beat: {label(story, scene)}', outline=scene.value,
        word=catalog.of(story).word, error=error, minutes=measure['minutes'], mins=mins, **{**values, **(draft or {})}))


def draft_editor(story, key, ai, *, error='', text=None):
    """One passage, ready to edit, with its earlier versions."""
    beat, shape = store.find_item(story, f'beat:{key}'), catalog.of(story)
    passage = shape.passage.get(key)
    if passage is None:
        raise store.NotFound('No such passage')
    draft = script.current(story, beat)
    if shape.script:
        cost = estimates.of(story, f'beat:{key}', ai).usual if not ai.within(shape).draft_reason and not (draft and draft.origin == 'person') else None
        return Markup(ENV.get_template('story_builder/_script_versions.html').render(
            base=f'{ROOT}/{story.id}', key=key, label=passage.beat.label, ai=ai.within(shape), error=error, draft=draft, seen=script.token(draft),
            version=beat.drafts[-1].number if beat.drafts else 0, busy=drafting.active_run(story) is not None, cost=cost,
            earlier=[old for old in reversed(beat.drafts) if old.text and old is not draft]))
    return Markup(ENV.get_template('story_builder/_draft_editor.html').render(
        base=f'{ROOT}/{story.id}', key=key, label=passage.beat.label, ai=ai.within(shape), error=error, draft=draft,
        text=text if text is not None else draft.text if draft else '',
        version=beat.drafts[-1].number if beat.drafts else 0, busy=drafting.active_run(story) is not None,
        earlier=[old for old in reversed(beat.drafts[:-1]) if old.text], count=writing.count_words))


def cost(story, estimate, ai):
    """What drafting a part or a range will take, with the button that starts it."""
    shape = catalog.of(story)
    return Markup(ENV.get_template('story_builder/_estimate.html').render(
        base=f'{ROOT}/{story.id}', ai=ai.within(shape), estimate=estimate, name=drafts_name(shape, estimate.scope), word=shape.word.lower(),
        script=bool(shape.script), minutes=round(estimate.words / shape.words_per_minute)))


def replace_in_book(story, number, current):
    """Show the text a chapter has in the book and ask before replacing it."""
    return Markup(ENV.get_template('story_builder/_replace.html').render(
        base=f'{ROOT}/{story.id}', number=number, word=catalog.of(story).word.lower(), current=current, seen=books.text_hash(current),
        edited=books.text_hash(current) != store.chapter(story, number).book_text_hash, count=writing.count_words))


def replace_work(story, number, link, template='_replace_all.html', **values):
    """The dialog for replacing a chapter the app has made things from, or for the copies kept of it."""
    shape = catalog.of(story)
    return Markup(ENV.get_template(f'story_builder/{template}').render(
        base=f'{ROOT}/{story.id}', number=number, name=part_name(story, number), word=shape.word.lower(), link=link, **values))


def out_of_band(changed):
    """Mark fragments so htmx replaces the matching elements wherever they are."""
    return Markup('').join(html.replace('class="story-fragment"', Markup('class="story-fragment" hx-swap-oob="true"'), 1)
                           for html in changed)


def differences(before, after, *, skip=()):
    return [html for identity, (version, html) in after.items()
            if identity not in skip and before.get(identity, ('',))[0] != version]


