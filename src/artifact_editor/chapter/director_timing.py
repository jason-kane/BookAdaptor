"""Read existing query evidence for step ETA; retain completed loop timings."""
from datetime import datetime, timezone
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import time
import uuid

from filelock import FileLock


def _seconds(stamp):
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except (ValueError, TypeError):
        return None


@lru_cache(maxsize=8192)
def _query(path, modified, size):
    try:
        record = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    request = record.get('request', {})
    return dict(label=record.get('label', ''), status=record.get('status'),
                job_id=record.get('job_id'), cached=record.get('cached', False),
                start=_seconds(record.get('created_at')), end=_seconds(record.get('updated_at')),
                model=request.get('model'), tokens=request.get('max_tokens'))


def step_eta(chapter, progress, *, now=None):
    if not progress or not progress.get('current') or progress.get('complete'):
        return None
    if not any(step.get('status') == 'running' for step in progress.get('steps', [])):
        return None
    from .director_loop import read
    loop = read(chapter)
    if loop.get('status') in {'paused', 'failed', 'complete', 'stopped'}:
        return None
    job_id = (loop.get('worker_job_id') or loop.get('id')) if loop.get('status') in {'queued', 'running', 'stopping'} else None
    import const
    folder = Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'query-sandbox'
    files = []
    for path in folder.glob('*.json'):
        try:
            stat = path.stat()
            files.append((stat.st_mtime_ns, stat.st_size, path))
        except OSError:
            continue
    rows = [_query(str(path), modified, size) for modified, size, path in sorted(files, reverse=True)[:128]]
    rows = [row for row in rows if row and row['start'] is not None]
    running = [row for row in rows if row['status'] == 'running' and (not job_id or row['job_id'] == job_id)]
    if not running:
        return None
    active = max(running, key=lambda row: row['start'])
    family = lambda row: (re.sub(r'\d+', '#', row['label']), row['model'], row['tokens'])
    samples = [row['end'] - row['start'] for row in rows
               if row['status'] == 'passed' and not row['cached'] and row['end'] is not None
               and row['end'] > row['start'] and family(row) == family(active)]
    elapsed = max(0, (time.time() if now is None else now) - active['start'])
    average = sum(samples) / len(samples) if samples else None
    surviving = [duration for duration in samples if duration > elapsed]
    estimate = average if average is not None and elapsed < average else (
        sum(surviving) / len(surviving) if surviving else None)
    return dict(label=active['label'], started_at=active['start'],
                estimated_seconds=estimate, samples=len(samples), overrun=bool(samples and estimate is None))




def preparation_queries(chapter):
    """Read the same operation records used by Current step ETA."""
    import const
    folder = Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'query-sandbox'
    rows = []
    for path in folder.glob('*.json'):
        try:
            stat = path.stat()
            row = _query(str(path), stat.st_mtime_ns, stat.st_size)
        except OSError:
            continue
        if row and row['start'] is not None:
            rows.append(row)
    return sorted(rows, key=lambda row: row['start'])


def preparation_query_plan(chapter, previous=None):
    rows = preparation_queries(chapter) if previous is not None else []
    previous_start = _seconds((previous or {}).get('prepared_at'))
    if previous_start is not None:
        rows = [row for row in rows if row['start'] >= previous_start]
    elif rows:
        latest_job = rows[-1]['job_id']
        rows = [row for row in rows if row['job_id'] == latest_job]
    completed = [row for row in rows if row['end'] is not None and row['status'] != 'running']
    estimates = [dict(label=row['label'], estimated_seconds=max(.001, row['end'] - row['start']))
                 for row in completed]
    # Reserve estimated operation slots for planning, image checks and retries.
    count = max(len(estimates), 16 + 2 * len(list(chapter.images())))
    typical = sorted(row['estimated_seconds'] for row in estimates)
    fallback = typical[len(typical) // 2] if typical else 20.0
    return estimates + [dict(label=f'Preparation operation {i + 1}', estimated_seconds=fallback)
                        for i in range(len(estimates), count)]


def preparation_query_snapshot(chapter, progress):
    """One terminal query fills one preallocated box, independently of phases."""
    from .director_progress import read
    record = read(chapter)
    from .director_loop import read as read_loop
    loop = read_loop(chapter)
    evidence = preparation_queries(chapter)
    job_id = loop.get('worker_job_id') or loop.get('id') or (evidence[-1]['job_id'] if evidence else None)
    starts = [_seconds(step.get('started_at')) for step in record.get('steps', [])]
    run_start = _seconds(record.get('prepared_at'))
    if run_start is None:
        run_start = min((stamp for stamp in starts if stamp is not None), default=None)
    identity = [job_id, loop.get('round'), run_start]
    import const
    target = Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'director-preparation-plan.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(target) + '.lock'):
        try:
            saved = json.loads(target.read_text())
        except (OSError, ValueError):
            saved = {}
        if saved.get('identity') != identity:
            began = run_start if run_start is not None else time.time()
            plan = record.get('query_plan') or preparation_query_plan(chapter, saved)
            updated = dict(identity=identity, began=began, plan=plan,
                           prepared_at=datetime.fromtimestamp(began, timezone.utc).isoformat())
            temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                temporary.write_text(json.dumps(updated))
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
            saved = updated
        plan = saved['plan']
        began = saved['began']
    rows = [row for row in evidence if row['start'] >= began and row['job_id'] == job_id]
    if not progress or not progress.get('current'):
        rows = []
    steps = []
    # Extremely long retries can exhaust the estimate; keep every completed
    # operation represented instead of silently losing it.
    size = max(len(plan), len(rows))
    for i in range(size):
        estimate = plan[i] if i < len(plan) else dict(label=f'Preparation operation {i + 1}', estimated_seconds=20.0)
        row = rows[i] if i < len(rows) else None
        finished = bool(row and row['status'] != 'running' and row['end'] is not None)
        steps.append(dict(key=f'query:{i}', label=row['label'] if row else estimate['label'],
                          status=('failed' if row['status'] == 'failed' else 'complete') if finished else 'pending',
                          estimated_seconds=estimate['estimated_seconds'],
                          started_at=row['start'] if row and not finished else None,
                          duration_seconds=max(.001, row['end'] - row['start']) if finished else None))
    for phase in record.get('steps', []):
        key = phase.get('key', '')
        if phase.get('status') != 'complete' or not (':' not in key or
                (key.startswith('narrative:') and key.count(':') == 1)):
            continue
        end = _seconds(phase.get('finished_at'))
        candidates = [i for i, row in enumerate(rows) if row['end'] is not None
                      and row['status'] != 'running' and end is not None and row['end'] <= end]
        if candidates:
            steps[max(candidates)].setdefault('milestones', []).append(phase.get('label', key))
    return dict(current=bool(progress and progress.get('current')), query_slots=True,
                complete=bool(progress and progress.get('complete')), steps=steps)

def preparation_progress(progress, eta=None, *, now=None):
    """Calculate saved preparation progress with step widths weighted by duration."""
    if not progress:
        return dict(percent=0.0, completed_weight=0.0, total_weight=0.0, segments=[])
    steps = progress.get('steps', []) if progress.get('current') or progress.get('query_slots') else []
    if not steps:
        return dict(percent=0.0, completed_weight=0.0, total_weight=0.0, segments=[])
    completed_weight = total_weight = remaining_seconds = 0.0
    now_seconds = time.time() if now is None else now
    segments = []
    for step in steps:
        finished = step.get('status') == 'complete' or (progress.get('query_slots') and step.get('status') == 'failed')
        weight = (step.get('duration_seconds') if finished else None) or step.get('estimated_seconds', 1.0)
        segments.append(dict(key=step.get('key', ''), label=step.get('label', step.get('key', 'Step')),
                             status=step['status'] if finished else 'pending', seconds=weight,
                             milestones=step.get('milestones', [])))
        total_weight += weight
        if finished:
            completed_weight += weight
        else:
            started = step.get('started_at')
            if isinstance(started, str):
                started = _seconds(started)
            elapsed = max(0, now_seconds - started) if started is not None else 0
            remaining_seconds += max(0, weight - elapsed)
    if progress.get('complete'):
        remaining_seconds = 0.0
    seconds = math.ceil(remaining_seconds)
    remaining_label = f'{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}'
    percent = round(100.0 * completed_weight / total_weight, 12) if total_weight else 0.0
    # Unknown later steps may still be discovered by this run. Reserve a sliver
    # until the durable checkpoint explicitly marks the whole review complete.
    for segment in segments:
        segment['percent'] = 100.0 * segment['seconds'] / total_weight if total_weight else 0.0
    return dict(percent=100.0 if progress.get('complete') else min(percent, 99.5),
                completed_weight=completed_weight, total_weight=total_weight, segments=segments,
                remaining_seconds=remaining_seconds, remaining_label=remaining_label)


def loop_times(chapter):
    """Persist round endpoints from durable comparison decisions, without restarting a live loop."""
    from .director_loop import read, _path
    loop = read(chapter)
    if not loop:
        return None
    timing_path = _path(chapter).with_name('director-loop-times.json')
    with FileLock(str(timing_path) + '.lock'):
        try:
            records = json.loads(timing_path.read_text())
        except (FileNotFoundError, ValueError):
            records = {}
        saved = records.setdefault(loop['id'], {})
        # Restore cached rounds written while the chart used inverted relevance.
        for row in saved.values():
            if 'relevance_average' in row:
                relevance = row.pop('relevance_average')
                row.setdefault('importance_average', round(100 - float(relevance), 1)
                               if relevance is not None else None)
        start = _seconds(loop.get('started_at'))
        # Older loop records predate explicit rebuild counts. Reconstruct each
        # round's own changed media from its durable approval intents.
        try:
            from .director_media import changed_media, expand_dependencies
        except ImportError:
            changed_media = expand_dependencies = None
        for item in loop.get('history', []):
            key = str(item['round'])
            try:
                changes = json.loads((_path(chapter).parent / 'director-changes' /
                                      (uuid.UUID(item['changes_id']).hex + '.json')).read_text())
            except (OSError, ValueError, KeyError):
                changes = {}
            batch = item.get('batch') or {}
            round_media = {}
            for proposal in changes.get('proposals', []) if changed_media else []:
                intent = proposal.get('apply_intent')
                if proposal.get('status') != 'approved' or not intent:
                    continue
                for index, flags in changed_media(intent['before'], intent['after']).items():
                    prior = round_media.setdefault(index, {})
                    prior['image'] = prior.get('image', False) or flags.get('image', False)
                    prior['animation'] = prior.get('animation', False) or flags.get('animation', False)
            try:
                if not expand_dependencies:
                    raise ImportError('Director media helpers are unavailable.')
                pending = expand_dependencies(chapter, round_media)
            except (ImportError, ValueError):
                pending = round_media
            pending_rebuild = item.get('pending_rebuild') or dict(
                images=sum(bool(flags.get('image')) for flags in pending.values()),
                animations=sum(bool(flags.get('animation')) for flags in pending.values()))
            saved.setdefault(key, dict(round=item['round'])).update(pending_rebuild=pending_rebuild)
            if batch.get('average') is not None:
                saved.setdefault(key, dict(round=item['round']))['importance_average'] = round(
                    float(batch['average']), 1)
            if batch.get('confidence_average') is not None:
                saved.setdefault(key, dict(round=item['round']))['confidence_average'] = batch['confidence_average']
            if key not in saved or not saved[key].get('finished_at'):
                ends = [_seconds(p.get('decided_at')) for p in changes.get('proposals', [])]
                ends = [stamp for stamp in ends if stamp is not None]
                end = max(ends) if ends else _seconds(changes.get('updated_at'))
                if start is not None and end is not None:
                    saved.setdefault(key, {}).update(round=item['round'], started_at=start,
                                                     finished_at=end, seconds=max(0, end - start))
            if key in saved:
                start = saved[key].get('finished_at', start)
        number = loop.get('round', 0)
        finished = _seconds(loop.get('finished_at'))
        if finished is not None and number and str(number) not in saved and start is not None:
            batch = loop.get('batch') or {}
            saved[str(number)] = dict(round=number, started_at=start, finished_at=finished,
                                      seconds=max(0, finished - start),
                                      importance_average=(round(float(batch['average']), 1)
                                                         if batch.get('average') is not None else None),
                                      confidence_average=batch.get('confidence_average'))
        previous = None
        try:
            previous = json.loads(timing_path.read_text())
        except (FileNotFoundError, ValueError):
            pass
        if records != previous:
            temporary = timing_path.with_name(timing_path.name + '.' + uuid.uuid4().hex + '.tmp')
            try:
                temporary.write_text(json.dumps(records, indent=2))
                temporary.replace(timing_path)
            finally:
                temporary.unlink(missing_ok=True)
        history = sorted(saved.values(), key=lambda row: row['round'])
        active = loop.get('status') in {'running', 'stopping'} and str(number) not in saved
        current_batch = loop.get('batch') or {} if loop.get('phase') == 'process' else {}
        current = None
        if active:
            try:
                from .director_media import changed_media, expand_dependencies
                comparison_path = (_path(chapter).parent / 'director-changes' /
                                   (uuid.UUID(loop['current_changes_id']).hex + '.json')) if loop.get('current_changes_id') else None
                comparison = json.loads(comparison_path.read_text()) if comparison_path and comparison_path.is_file() else {}
                round_media = {}
                for proposal in comparison.get('proposals', []):
                    intent = proposal.get('apply_intent')
                    if proposal.get('status') != 'approved' or not intent:
                        continue
                    for index, flags in changed_media(intent['before'], intent['after']).items():
                        prior = round_media.setdefault(index, {})
                        prior['image'] = prior.get('image', False) or flags.get('image', False)
                        prior['animation'] = prior.get('animation', False) or flags.get('animation', False)
                pending = expand_dependencies(chapter, round_media)
                pending_rebuild = dict(images=sum(bool(flags.get('image')) for flags in pending.values()),
                                       animations=sum(bool(flags.get('animation')) for flags in pending.values()))
            except (ImportError, OSError, ValueError):
                pending_rebuild = None
            current = dict(round=number, seconds=max(0, time.time() - start) if start is not None else 0,
                           importance_average=(round(float(current_batch['average']), 1)
                                              if current_batch.get('average') is not None else None),
                           confidence_average=current_batch.get('confidence_average'),
                           pending_rebuild=pending_rebuild, current=True)
        rows = history + ([current] if current else [])
        chart = _loop_chart(rows)
    return dict(history=history, current=current,
                current_round=current['round'] if current else None,
                started_at=start, chart=chart)


def _loop_chart(rows):
    """Map round timing and batch scores to a dual-axis SVG plotting area."""
    if not rows:
        return None
    left, right, top, bottom = 144, 1456, 24, 228
    rounds = [row['round'] for row in rows]
    low_round, high_round = min(rounds), max(rounds)
    seconds_max = max((float(row.get('seconds') or 0) for row in rows), default=0)
    step = 10 if seconds_max <= 60 else 60 if seconds_max <= 300 else 300 if seconds_max <= 1800 else 600
    time_max = max(step, math.ceil(seconds_max / step) * step)
    def x_pos(round_number):
        return (left + right) / 2 if high_round == low_round else (
            left + (round_number - low_round) / (high_round - low_round) * (right - left))
    def y_pos(value, maximum):
        return bottom - max(0, min(float(value), maximum)) / maximum * (bottom - top)
    points = []
    for row in rows:
        pending = row.get('pending_rebuild') or {}
        x = x_pos(row['round'])
        loop_width = right - left if high_round == low_round else (right - left) / (high_round - low_round)
        def squares(count, y):
            if count is None:
                return []
            count = max(0, int(count))
            if not count:
                return []
            size = min(26.0, loop_width / count)
            start = x - (size * count) / 2
            return [dict(x=round(start + index * size, 2), y=y, size=round(size, 2))
                    for index in range(count)]
        points.append(dict(round=row['round'], x=round(x, 2),
                           time_y=round(y_pos(row.get('seconds') or 0, time_max), 2),
                           time_value=round(float(row.get('seconds') or 0), 1),
                           importance_y=(round(y_pos(row['importance_average'], 100), 2)
                                        if row.get('importance_average') is not None else None),
                           importance_value=row.get('importance_average'),
                           confidence_y=(round(y_pos(row['confidence_average'], 100), 2)
                                         if row.get('confidence_average') is not None else None),
                           confidence_value=row.get('confidence_average'),
                           image_count=pending.get('images'),
                           animation_count=pending.get('animations'),
                           image_squares=squares(pending.get('images'), 245),
                           animation_squares=squares(pending.get('animations'), 271),
                           current=bool(row.get('current'))))
    round_step = max(1, math.ceil((high_round - low_round + 1) / 10))
    x_ticks = [dict(round=value, x=round(x_pos(value), 2))
               for value in range(low_round, high_round + 1, round_step)]
    if not x_ticks or x_ticks[-1]['round'] != high_round:
        x_ticks.append(dict(round=high_round, x=round(x_pos(high_round), 2)))
    axis_ticks = []
    for value in (0, 25, 50, 75, 100):
        seconds = round(time_max * value / 100)
        label = f'{seconds}s' if seconds < 60 else f'{seconds // 60}:{seconds % 60:02d}'
        axis_ticks.append(dict(metric=value, seconds=seconds, seconds_label=label,
                               y=round(y_pos(value, 100), 2)))
    def path_for(key, y_key):
        selected = [point for point in points if point[key] is not None]
        return ' '.join((('M' if index == 0 else 'L') + f" {point['x']} {point[y_key]}")
                        for index, point in enumerate(selected))
    return dict(left=left, right=right, top=top, bottom=bottom, time_max=time_max,
                x_ticks=x_ticks, axis_ticks=axis_ticks, points=points,
                time_path=path_for('time_value', 'time_y'),
                importance_path=path_for('importance_value', 'importance_y'),
                confidence_path=path_for('confidence_value', 'confidence_y'))
