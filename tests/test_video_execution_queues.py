"""Render a small complete chapter through production frame/audio/MP4 code.

Model services are excluded: narration and illustrations are fixtures. A local
queue adapter runs the same CPU task payloads so ffmpeg output can be inspected.
"""
import ast
import contextlib
from decimal import Decimal
from glob import glob
import itertools
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import traceback
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock
import wave

from bs4 import BeautifulSoup, Tag
from PIL import Image
import pytest

import cpu_queue
import gpu_tasks
from task_queue import VIDEO_QUEUE, RENDER_QUEUE, enqueue_task, task_provider

ROOT = Path(__file__).parents[1]


@pytest.fixture(autouse=True)
def isolated_library(tmp_path, monkeypatch):
    from artifact_editor.library import storage
    active, stored, shelf = tmp_path / 'active', tmp_path / 'storage', tmp_path / 'shelf'
    active.mkdir()
    stored.mkdir()
    shelf.mkdir()
    for author, title in [("Author", "Title"), ("Aesop", "Fables")]:
        (active / author / title).mkdir(parents=True)
    monkeypatch.setattr(storage, "location_roots", lambda: {"active": active, "storage": stored, "shelf": shelf})
    monkeypatch.setattr(storage, 'roots', lambda: (active, stored))
    monkeypatch.delenv('LIBRARY_LOCK_DIR', raising=False)


def load_functions(relative, names, namespace):
    path = ROOT / relative
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    for node in nodes:
        if isinstance(node, ast.FunctionDef):
            node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), namespace)
    return namespace


def wav(path, value, duration=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        output.writeframes(struct.pack('<h', value) * round(16000 * duration))


def audio_helpers():
    return load_functions('src/artifact_editor/phrases/phrases.py',
                          {'assemble', 'get_first_file', 'get_wav_duration'},
                          dict(os=os, wave=wave, contextlib=contextlib, decimal=__import__('decimal'), log=Mock()))


@pytest.fixture
def isolated_segment_helpers(monkeypatch):
    # Load geometry without importing application/GPU dependencies.
    import sys
    functions = load_functions('src/artifact_editor/typography/page_segment.py',
                               {'segment_tops'}, {'SEGMENT_HEIGHT': 2048})
    monkeypatch.setitem(sys.modules, 'artifact_editor.typography.page_segment',
                        SimpleNamespace(segment_tops=functions['segment_tops']))


def test_render_commands_leave_gpu_worker_available_for_dependencies():
    for task in [dict(action='textoviva_rerender', job_id='one'),
                 dict(action='textoviva_regenerate_animation', job_id='two'),
                 dict(action='chapter_missing_images', job_id='images'),
                 dict(action='chapter_missing_animations', job_id='animations'),
                 dict(action='timeline_redraw_extensions', job_id='extensions'),
                 dict(action='chapter_director_rebuild', job_id='director-rebuild'),
                 dict(job_id='three', aspect='widescreen')]:
        client = Mock()
        enqueue_task(client, VIDEO_QUEUE, task)
        queue, payload = client.lpush.call_args.args
        assert queue == RENDER_QUEUE
        assert json.loads(payload)['provider'] == 'none'
    assert task_provider(dict(action='gpu_workflow', provider='comfyui')) == 'comfyui'


@pytest.mark.parametrize('action', ['chapter_missing_images', 'chapter_missing_animations',
                                  'textoviva_rerender', 'timeline_redraw_extensions', 'gpu_workflow'])
def test_retry_routes_coordinators_away_from_gpu_consumer(action, monkeypatch):
    import worker_startup
    from task_queue import PRIORITY_QUEUE, TAG_QUEUE, IDLE_QUEUE, RENDER_ACTIONS
    startup = Mock()
    monkeypatch.setattr(worker_startup, 'ensure_worker_services', startup)
    task = dict(job_id='retry-me', action=action, author='Aesop', title='Fables',
                chapter_number=27, language='english', arguments={'input': 'same'})
    client = Mock()
    client.get.return_value = None
    client.lrange.return_value = []
    client.set.return_value = True
    ns = load_functions('src/websocket/server.py', {'retry_failed_task'}, dict(
        json=json, log=Mock(), recent_failures=lambda _: [dict(task, state='failed')],
        recent_completions=lambda _: [], enqueue_task=enqueue_task,
        PRIORITY_QUEUE=PRIORITY_QUEUE, VIDEO_QUEUE=VIDEO_QUEUE, TAG_QUEUE=TAG_QUEUE,
        IDLE_QUEUE=IDLE_QUEUE, styler_queue_entry=lambda item, priority: dict(item, job_type=action)))
    result = ns['retry_failed_task'](client, task['job_id'])
    assert result['state'] == 'retry_queued'
    queue, payload = client.lpush.call_args.args
    retried = json.loads(payload)
    assert retried['arguments'] == task['arguments']
    assert retried['job_id'] == task['job_id']
    assert queue == (RENDER_QUEUE if action in RENDER_ACTIONS else PRIORITY_QUEUE)
    assert startup.call_count == (1 if action in RENDER_ACTIONS else 0)


@pytest.mark.parametrize("action", ["textoviva_rerender", "textoviva_time_align", "chapter_director_rebuild"])
def test_render_is_durable_before_worker_startup_can_disconnect_request(monkeypatch, action):
    import re
    import worker_startup
    from task_queue import VIDEO_EVENTS
    from uuid import UUID
    client, socket = MagicMock(), Mock()
    client.eval.return_value = 1
    task = dict(job_id='b' * 32, action=action, author='Aesop',
                title='Fables', chapter_number=25, language='english')
    if action == 'chapter_director_rebuild':
        task['balance_revision'] = 'c' * 64
    socket.receive.return_value = json.dumps(task)
    monkeypatch.setattr(worker_startup, 'ensure_worker_services',
                        Mock(side_effect=SystemExit('startup replaced caller')))
    namespace = dict(json=json, re=re, uuid=SimpleNamespace(UUID=UUID), VIDEO_QUEUE=VIDEO_QUEUE,
                     VIDEO_EVENTS=VIDEO_EVENTS, enqueue_task=enqueue_task,
                     redis_connection=lambda: client, progress_html=lambda status: "queued")
    load_functions('src/websocket/server.py', {'handle_websocket'}, namespace)
    from flask import Flask
    with Flask(__name__).test_request_context('/'), pytest.raises(SystemExit, match='replaced caller'):
        namespace['handle_websocket'](socket)
    args = client.eval.call_args.args
    assert args[3] == RENDER_QUEUE
    assert json.loads(args[5])['title'] == 'Fables'
    if action == 'chapter_director_rebuild':
        assert json.loads(args[5])['balance_revision'] == task['balance_revision']
    socket.send.assert_called_once_with('queued')
    status = json.loads(args[6])
    assert status['state'] == 'queued'
    assert status['chapter_number'] == 25
    assert status['author'] == 'Aesop'
    assert status['execution_queue'] == 'render'


def test_queued_video_is_visible_before_any_frame_task_exists():
    client = Mock()
    task = dict(job_id='render', title='Fables', chapter_number=25, action='textoviva_rerender')
    client.get.side_effect = lambda key: json.dumps({'workers': 24}) if key == cpu_queue.POOL else None
    client.hvals.return_value = []
    client.hgetall.return_value = {'state': 'queued', 'message': 'Queued for video generation'}
    client.llen.side_effect = lambda key: 1 if key == RENDER_QUEUE else 0
    client.lrange.side_effect = lambda key, *_: [json.dumps(task)] if key == RENDER_QUEUE else []
    plan = cpu_queue.snapshot(client)
    assert plan['render_count'] == 1
    assert plan['queued_count'] == 0
    assert plan['renders'][0]['state'] == 'queued'


def test_failed_render_queue_snapshot_keeps_traceback():
    client = Mock()
    task = dict(job_id='failed-render', action='textoviva_one_shot',
                state='failed', message='Animation failed',
                debug_details='Traceback (most recent call last): animation error')
    client.get.side_effect = lambda key: json.dumps({'workers': 24}) if key == cpu_queue.POOL else None
    client.hvals.side_effect = lambda key: [json.dumps(task)] if key == cpu_queue.FAILED_TASKS else []
    client.hgetall.return_value = {}
    client.llen.return_value = 0
    client.lrange.side_effect = lambda key, *_: [json.dumps(task)] if key == 'chapter_render:recent' else []
    plan = cpu_queue.snapshot(client)
    assert plan['renders'] == []
    assert plan['failed'][0]['state'] == 'failed'
    assert plan['failed'][0]['debug_details'].startswith('Traceback')


def test_gpu_queue_exposes_parent_identity_for_dependency_connectors():
    namespace = load_functions('src/websocket/server.py', {'styler_queue_entry'}, {})
    entry = namespace['styler_queue_entry']({
        'job_id': 'gpu-child', 'parent_job_id': 'cpu-render', 'action': 'gpu_workflow',
        'arguments': {'workflow': {'private_prompt': 'omitted'}}, 'provider': 'comfyui',
    })
    assert entry['parent_job_id'] == 'cpu-render'
    assert 'arguments' not in entry


def test_audio_assembly_ignores_textless_noise_even_with_a_cached_audio_source(tmp_path):
    ns = load_functions('src/artifact_editor/chapter/timeline.py', {'chapter_audio_tracks', 'phrase_requires_audio'}, {'Path': Path})
    soup = BeautifulSoup('<chapter><paragraph index="0"><phrase index="0" src="first.wav">'
        'First</phrase><phrase index="1" src="empty-noise.wav"/>'
        '<phrase index="2" src="punctuation-noise.wav">. —</phrase></paragraph></chapter>', 'xml')
    wav(tmp_path / '0' / 'first.wav', 1000)
    chapter = SimpleNamespace(get_xml=lambda: soup, get_paragraph_dir=lambda index: str(index))
    assert ns['chapter_audio_tracks'](chapter, str(tmp_path), Mock()) == [str(tmp_path / '0/first.wav')]


def test_missing_phrase_audio_fails_instead_of_silently_shortening_chapter(tmp_path):
    ns = load_functions('src/artifact_editor/chapter/timeline.py', {'chapter_audio_tracks', 'phrase_requires_audio'},
                        {'Path': Path})
    soup = BeautifulSoup('<chapter><paragraph index="0"><phrase index="0" src="first.wav">'
                         'First</phrase><phrase index="1">Last words</phrase></paragraph></chapter>', 'xml')
    wav(tmp_path / '0' / 'first.wav', 1000)
    chapter = SimpleNamespace(get_xml=lambda: soup, get_paragraph_dir=lambda index: str(index))
    with pytest.raises(ValueError, match='Phrase 1'):
        ns['chapter_audio_tracks'](chapter, str(tmp_path), Mock())
    audio = audio_helpers()
    with pytest.raises(FileNotFoundError):
        audio['assemble']([str(tmp_path / '0/first.wav'), str(tmp_path / 'absent.wav')], str(tmp_path / 'all.wav'))


def test_xml_image_starts_after_preceding_narration(tmp_path):
    ns = dict(os=os, json=json, Tag=Tag, Chapter=object, log=Mock(),
              const=SimpleNamespace(FPS=4, LIBRARY_DIR=str(tmp_path)),
              as_int=int, as_float=float, as_str=str, tags_to_dict=lambda _: {})
    load_functions('src/artifact_editor/masterplan/masterplan.py',
                   {'ImagePlan', 'WordPlan', 'Plan', 'Masterplan', 'generate_masterplan', 'frame_to_image'}, ns)
    soup = BeautifulSoup('<chapter><paragraph index="0"><phrase index="0" frames="4" duration="1">Intro</phrase>'
                         '<image index="3" src="red.png"/><phrase index="1" frames="8" duration="2">'
                         'Middle</phrase><image index="8" src="blue.png"/><phrase index="2" frames="4" duration="1">'
                         'Last</phrase></paragraph></chapter>', 'xml')
    chapter = SimpleNamespace(chapterdir='chapter', get_xml=lambda: soup, paragraphs=lambda: soup.find_all('paragraph'),
                              get_paragraph_dir=lambda _: 'chapter/0', save_timing=Mock(), save_phrase=Mock(), save_images=Mock(), save_timeline=Mock(), save_image=Mock())
    plan = ns['generate_masterplan'](chapter, force=True)
    assert [(image.index, image.start_frame, image.end_frame) for image in plan.images] == [(3, 4, 11), (8, 12, 15)]
    assert ns['frame_to_image'](plan, 0) is None
    assert ns['frame_to_image'](plan, 4).index == 3
    assert ns['frame_to_image'](plan, 15).index == 8


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='ffmpeg required')
def test_cpu_frames_encode_all_phrases_and_change_images_at_xml_boundary(tmp_path, monkeypatch, isolated_segment_helpers):
    geometry = {'SIZE': (32, 32), 'HSIZE': 32, 'VSIZE': 32}
    const = SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=4, GEOMETRY={'widescreen': geometry})
    audio = audio_helpers()
    ns = dict(os=os, json=json, subprocess=subprocess, Path=Path, log=Mock())
    encode = load_functions('src/artifact_editor/tools.py', {'assemble_mp4'}, ns)['assemble_mp4']
    frame_ns = dict(os=os, glob=glob, itertools=itertools, traceback=traceback, Image=Image,
                    const=const, log=Mock(), frame_is_current=lambda *args: False,
                    tools=SimpleNamespace(expand_dir=lambda pattern, reverse=False: sorted(glob(pattern), reverse=reverse)),
                    invalidate_frame_metadata=Mock(), save_frame_metadata=Mock(), publish_frame_completion=Mock())
    draw = load_functions('src/artifact_editor/frames/frames.py', {'draw_frame'}, frame_ns)['draw_frame']
    tracks = []
    for index, value in enumerate((1000, 2000, 3000)):
        track = tmp_path / 'chapter/0' / f'phrase{index}.wav'
        wav(track, value)
        tracks.append(str(track))
    for name, color in [('red', 'red'), ('blue', 'blue')]:
        Image.new('RGB', (32, 32), color).save(tmp_path / 'chapter/0' / f'{name}.png')
    words = [SimpleNamespace(id=str(i), start_frame=i * 4, end_frame=i * 4 + 3,
                             paragraph_index=0, index=i, fullscreen=True, paragraph_tags={}) for i in range(3)]
    def image(index, start, end, name):
        data = dict(index=index, start_frame=start, end_frame=end, image=name + '.png',
                    paragraph_dir='chapter/0', fullscreen=True, mode='scale')
        return SimpleNamespace(start_frame=start, as_dict=lambda: dict(data))
    plan = SimpleNamespace(words=words, images=[image(0, 0, 7, 'red'), image(1, 8, 11, 'blue')])
    output = str(tmp_path / 'chapter/video.mp4')
    chapter = SimpleNamespace(chapterdir='chapter', author=SimpleNamespace(name='Author'), title='Title',
                              number=1, language='english', get_aspect=lambda: 'widescreen',
                              get_masterplan=lambda **_: plan, get_all_audio_tracks=lambda: tracks,
                              build_frame_to_camera=Mock(), get_video_filename=lambda: output, safe_title=lambda: "video")
    submitted = []
    class LocalBatch:
        def __init__(self, **kwargs):
            self.tasks = []
            self.client = Mock()
            self.key = 'batch'
        def submit(self, action, arguments, label):
            self.tasks.append((action, arguments))
            submitted.append((action, arguments))
        def wait(self, progress=None):
            for count, (action, args) in enumerate(self.tasks, 1):
                if action == 'draw_frame':
                    draw(chapter, animate_lock=None, **args)
                else:
                    encode(**args)
                if progress:
                    progress(count)
    monkeypatch.setattr(cpu_queue, 'Batch', LocalBatch)
    ns = dict(os=os, const=const, phrases=SimpleNamespace(**{key: audio[key] for key in ('assemble', 'get_wav_duration')}),
              camera=SimpleNamespace(frame_to_camera=lambda _: None))
    render = load_functions('src/artifact_editor/video/video.py', {'book_to_video'}, ns)['book_to_video']
    render(chapter)
    assert [action for action, _ in submitted].count('draw_frame') == 12
    assert submitted[-1][0] == 'encode_video'
    probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', output]))
    streams = {stream['codec_type']: stream for stream in probe['streams']}
    assert int(streams['video']['nb_frames']) == 12
    assert float(streams['audio']['duration']) >= 3 - 0.04
    decoded = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', output, '-an', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
    assert decoded[:3][0] > 240 and decoded[:3][2] < 10
    assert decoded[8 * 32 * 32 * 3 + 2] > 240
    # Every source sample, including the last phrase, reached assembled narration.
    with wave.open(str(tmp_path / 'chapter/audio.wav'), 'rb') as track:
        samples = struct.unpack('<' + 'h' * track.getnframes(), track.readframes(track.getnframes()))
    assert samples == (1000,) * 16000 + (2000,) * 16000 + (3000,) * 16000
    # Re-rendering failure preserves the previous playable output.
    before = Path(output).read_bytes()
    (tmp_path / 'absent').mkdir()
    with pytest.raises(subprocess.CalledProcessError):
        encode(4, str(tmp_path / 'absent'), None, output)
    assert Path(output).read_bytes() == before


def test_gpu_workflow_wait_happens_before_acquiring_gpu_ownership(monkeypatch):
    import inspect
    from functools import wraps
    monkeypatch.setenv('RENDER_WORKER_PROCESS', '1')
    monkeypatch.delenv('VIDEO_WORKER_PROCESS', raising=False)
    submit = Mock(return_value=None)
    monkeypatch.setattr(gpu_tasks, 'submit', submit)
    class Workflow:
        def serialize(self):
            return {'nodes': []}
    ns = dict(os=os, wraps=wraps, inspect=inspect, Workflow=Workflow,
              const=SimpleNamespace(COMFYUI_JOB_TIMEOUT_SECONDS=1800))
    load_functions('src/comfy.py', {'_requires_gpu_service'}, ns)
    def run_workflow(workflow, duration_seconds=None):
        pytest.fail('The coordinator must delegate instead of executing GPU work')
    ns['_requires_gpu_service']('comfy')(run_workflow)(Workflow(), duration_seconds=2)
    assert submit.call_args.args[0] == 'gpu_workflow'
    assert submit.call_args.args[1] == {'workflow': {'nodes': []}, 'duration_seconds': 2}


def test_cpu_worker_failure_is_recorded_and_claim_acknowledged(monkeypatch):
    client = MagicMock()
    client.hget.return_value = None
    pipe = client.pipeline.return_value.__enter__.return_value
    monkeypatch.setattr(cpu_queue, 'execute', Mock(side_effect=ValueError('bad frame')))
    task = dict(job_id='frame-1', batch_id='batch-1', action='draw_frame', arguments={})
    payload = json.dumps(task)
    cpu_queue.run_task(client, payload, '1', {}, 'processing:1')
    running = json.loads(client.hset.call_args.args[2])
    assert running['pid'] == os.getpid()
    assert running['worker_id'] == '1'
    pipe.hincrby.assert_called_once_with('cpu_batch:batch-1', 'failed', 1)
    pipe.lrem.assert_called_once_with('processing:1', 1, payload)
    pipe.execute.assert_called_once()


def test_cpu_workers_default_to_available_core_count(monkeypatch):
    monkeypatch.setattr(os, 'sched_getaffinity', lambda _: {0, 1, 2, 3})
    assert cpu_queue.core_count() == 4


def test_freshly_built_camera_is_usable_without_a_previous_disk_cache():
    ns = dict(_frame_loaded=False, _frame_to_camera=[], log=Mock())
    load_functions('src/artifact_editor/camera.py', {'set_frame_to_camera', 'frame_to_camera'}, ns)
    ns['set_frame_to_camera']([None, 12.5])
    assert ns['frame_to_camera'](0) is None
    assert ns['frame_to_camera'](1) == 12.5


def test_parallel_pan_frames_keep_source_immutable_and_use_resized_bounds(tmp_path):
    source = tmp_path / 'source.png'
    Image.new('RGB', (320, 80), 'red').save(source)
    ns = dict(const=SimpleNamespace(IMG_TARGET_WIDTH=32, IMG_TARGET_HEIGHT=32),
              math=__import__('math'))
    load_functions('src/artifact_editor/frames/frames.py', {'hpan'}, ns)
    with Image.open(source) as image:
        frame = ns['hpan'](str(source), image, 0, 9, 9)
    assert frame.size == (32, 32)
    assert frame.getpixel((31, 31)) == (255, 0, 0)
    with Image.open(source) as image:
        assert image.size == (320, 80)


@pytest.mark.parametrize('options, animate', [
    ({}, False), ({'force': True}, False),
    ({'regenerate_image_index': 0}, True),
    ({'regenerate_image_indices': [1]}, True),
    ({'regenerate_insufficient': True}, True),
])
def test_generate_video_accepts_stills_and_reuses_existing_animation(tmp_path, monkeypatch, options, animate):
    import artifact_editor
    from artifact_editor.images import animation_quality
    monkeypatch.setattr(animation_quality, 'prepare_animation_source', Mock(return_value=(32, 32)))
    monkeypatch.setattr(animation_quality, 'upscale_animation', Mock())
    paragraph_dir = tmp_path / 'chapter/0'
    paragraph_dir.mkdir(parents=True)
    audio = paragraph_dir / 'phrase.wav'
    wav(audio, 1000)
    soup = BeautifulSoup('<chapter><paragraph index="0"><image index="0" src="still.png"/>'
                         '<phrase index="0" speaker="Narrator" speaker_source="manual">First</phrase><image index="1" src="clip.png"/>'
                         '<phrase index="1" speaker="Narrator" speaker_source="manual">Last</phrase></paragraph></chapter>', 'xml')
    for name in ('still.png', 'clip.png'):
        Image.new('RGB', (32, 32), 'red').save(paragraph_dir / name)
    existing_clip = paragraph_dir / 'clip.mp4'
    existing_clip.touch()
    chapter = SimpleNamespace(
        get_video_filename=lambda: str(tmp_path / 'output.mp4'),
        get_xml=lambda: soup, phrases=lambda: [SimpleNamespace(phrase_xml=p, index=p['index']) for p in soup.find_all('phrase')],
        images=lambda: iter(soup.find_all('image')), save_timing=Mock(), save_phrase=Mock(), save_images=Mock(), save_timeline=Mock(), save_image=Mock(),
        get_paragraph_dir=lambda _: 'chapter/0', get_aspect=lambda: 'widescreen',
        build_frame_to_camera=Mock(), get_masterplan=Mock())
    def extract_fixture_frames(source, destination):
        folder = Path(destination)
        folder.mkdir(parents=True, exist_ok=True)
        Image.new('RGB', (32, 32), 'red').save(folder / 'frame_000000.png')
    tools = SimpleNamespace(extract_frames=Mock(side_effect=extract_fixture_frames))
    monkeypatch.setattr(artifact_editor, 'tools', tools, raising=False)
    render = Mock()
    namespace = dict(Chapter=object, Tag=Tag, os=os, glob=SimpleNamespace(glob=glob), shutil=shutil, log=Mock(),
        const=SimpleNamespace(FPS=4, LIBRARY_DIR=str(tmp_path)), redis=SimpleNamespace(Redis=Mock()),
        images=SimpleNamespace(generate_metadata_from_text=Mock()),
        directors=SimpleNamespace(of=lambda chapter: SimpleNamespace(complete=Mock())),
        phrases=SimpleNamespace(get_wavfile_filename=lambda *_: str(audio),
                                wav_pad_to_frame=Mock(), get_wav_duration=lambda _: 1),
        video=SimpleNamespace(render_masterplan_widescreen=render))
    cls = load_functions('src/artifact_editor/textoviva/textoviva.py', {'Textoviva'}, namespace)['Textoviva']
    instance = cls(chapter)
    instance.generate_missing_images = Mock()
    instance.generate_missing_animations = Mock()
    instance.create_video(**options)
    assert instance.generate_missing_animations.called is animate
    render.assert_called_once()
    # Mixed still/animated chapters expand only the existing clip.
    tools.extract_frames.assert_called_once_with(str(existing_clip), str(paragraph_dir / 'animation/image_000001_00'))
    assert (paragraph_dir / 'still.png').is_file()


def test_selected_animation_does_not_require_or_prompt_unselected_stills(tmp_path, monkeypatch):
    import sys
    timeline = load_functions(
        "src/artifact_editor/chapter/timeline.py", {"phrase_timings", "image_timings", "image_stream"},
        {"Decimal": Decimal, "MAX_ANIMATION_DURATION_SECONDS": Decimal("8")})
    monkeypatch.setitem(sys.modules, "artifact_editor.chapter.timeline",
                        SimpleNamespace(image_timings=timeline["image_timings"]))
    soup = BeautifulSoup('<chapter><paragraph index="0"><image index="0"/>'
                         '<image index="1"/></paragraph></chapter>', 'xml')
    still = tmp_path / 'selected.png'
    still.touch()
    chapter = SimpleNamespace(get_xml=lambda: soup, images=lambda: iter(soup.find_all('image')),
        get_image_filename=lambda image: str(still) if image['index'] == '1' else None,
        get_paragraph_dir=lambda _: '',
        get_video_filename=lambda: str(tmp_path / 'output.mp4'), save_timing=Mock(), save_phrase=Mock(), save_images=Mock(), save_timeline=Mock(), save_image=Mock())
    # Stop at the first model boundary; inspect which asset reached it.
    prompt = Mock(side_effect=RuntimeError('model boundary'))
    namespace = dict(Chapter=object, Tag=Tag, os=os, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path)),
                     directors=SimpleNamespace(of=lambda chapter: SimpleNamespace(movement=prompt)))
    cls = load_functions('src/artifact_editor/textoviva/textoviva.py', {'Textoviva'}, namespace)['Textoviva']
    with pytest.raises(RuntimeError, match='model boundary'):
        cls(chapter).generate_missing_animations(regenerate_image_index=1)
    prompt.assert_called_once_with(soup.find('image', index='1'))
    assert 'animation_prompt' not in soup.find('image', index='0').attrs


def test_cpu_panel_reads_byte_progress_only_for_matching_transfer():
    from artifact_editor.library.storage import status_key
    client = Mock()
    task = dict(job_id='moving', action='move_book', state='running',
                chapter=dict(author='Example', title='Book'))
    client.get.side_effect = lambda key: json.dumps({'workers': 2}) if key == cpu_queue.POOL else None
    client.hvals.return_value = [json.dumps(task)]
    client.llen.return_value = 0
    client.lrange.return_value = []
    transfer = dict(job_id='moving', bytes_done='25', bytes_total='100', phase='copying', message='Copying files')
    client.hgetall.side_effect = lambda key: transfer if key == status_key('Example', 'Book') else {}
    item = cpu_queue.snapshot(client)['running'][0]
    assert item['bytes_done'] == '25'
    assert item['bytes_total'] == '100'
    assert item['message'] == 'Copying files'
    transfer['job_id'] = 'older-attempt'
    assert 'bytes_done' not in cpu_queue.snapshot(client)['running'][0]


@pytest.mark.parametrize('action,retryable', [('move_book', False), ('draw_frame', True), ('encode_video', True), ('typeset_latex', True)])
def test_cpu_panel_only_offers_supported_retries(action, retryable):
    import time
    client = Mock()
    task = dict(job_id='finished', action=action, state='complete', completed_at=time.time())
    client.get.side_effect = lambda key: json.dumps({'workers': 2}) if key == cpu_queue.POOL else None
    client.hvals.return_value = []
    client.hgetall.return_value = {}
    client.llen.return_value = 0
    client.exists.return_value = True
    client.lrange.side_effect = lambda key, *_: [json.dumps(task)] if key == cpu_queue.RECENT else []
    assert cpu_queue.snapshot(client)['completed'][0]['retryable'] is retryable


@pytest.mark.parametrize('preparation_fails', [False, True])
def test_segments_are_unique_and_all_finish_before_frames(tmp_path, monkeypatch, preparation_fails, isolated_segment_helpers):
    words = [SimpleNamespace(id='phrase', index=0, paragraph_index=0, start_frame=0,
                             end_frame=2, fullscreen=False, paragraph_tags={})]
    chapter = SimpleNamespace(chapterdir='chapter', author=SimpleNamespace(name='Author'),
                              title='Title', number=1, language='english',
                              get_aspect=lambda: 'widescreen',
                              get_masterplan=lambda **_: SimpleNamespace(words=words, images=[]),
                              get_all_audio_tracks=lambda: [], build_frame_to_camera=Mock(),
                              get_video_filename=lambda: str(tmp_path / 'video.mp4'), safe_title=lambda: 'video')
    events = []
    class LocalBatch:
        def __init__(self, **kwargs):
            self.tasks = []
            self.client = Mock()
            self.key = 'batch'
        def submit(self, action, args, label):
            self.tasks.append((action, args))
            events.append(('submit', action, args))
        def wait(self, progress=None):
            events.append(('wait', [action for action, _ in self.tasks]))
            if self.tasks and self.tasks[0][0] == 'prepare_text_segment' and preparation_fails:
                raise RuntimeError('preparation failed')
            for action, args in self.tasks:
                if action == 'draw_frame':
                    Path(args['frame_fn']).touch()
    monkeypatch.setattr(cpu_queue, 'Batch', LocalBatch)
    offsets = [0, 1500, 1600]
    ns = dict(os=os, const=SimpleNamespace(LIBRARY_DIR=str(tmp_path), FPS=1,
              GEOMETRY={'widescreen': {'SIZE': (8, 8), 'TEXT_HEIGHT': 1080}}),
              camera=SimpleNamespace(frame_to_camera=lambda i: offsets[i]),
              phrases=SimpleNamespace(assemble=Mock(), get_wav_duration=lambda _: 3))
    render = load_functions('src/artifact_editor/video/video.py', {'book_to_video'}, ns)['book_to_video']
    if preparation_fails:
        with pytest.raises(RuntimeError, match='preparation failed'):
            render(chapter)
        assert not any(e[0] == 'submit' and e[1] == 'draw_frame' for e in events)
        return
    render(chapter, force=True)
    prepared = [e[2] for e in events if e[:2] == ('submit', 'prepare_text_segment')]
    assert prepared == [dict(phrase_id='phrase', segment_top=0, force=True),
                        dict(phrase_id='phrase', segment_top=2048, force=True)]
    wait_index = next(i for i, e in enumerate(events) if e == ('wait', ['prepare_text_segment'] * 2))
    frame_index = next(i for i, e in enumerate(events) if e[:2] == ('submit', 'draw_frame'))
    assert wait_index < frame_index


def test_frame_segment_reads_never_generate_even_when_forced():
    client = Mock()
    generate = Mock(return_value=b'png')
    ns = dict(redis=SimpleNamespace(Redis=lambda **_: client),
              segment_cache_key=lambda *args: 'segment:test',
              retrieve_segment_from_book=generate, SEGMENT_HEIGHT=2048, log=Mock())
    read = load_functions('src/artifact_editor/typography/page_segment.py', {'get_segment'}, ns)['get_segment']
    client.get.return_value = b'cached'
    assert read(None, None, 0, force=True, cache_only=True) == b'cached'
    client.get.return_value = None
    with pytest.raises(RuntimeError, match='Prepare segments'):
        read(None, None, 0, force=True, cache_only=True)
    generate.assert_not_called()
    client.set.assert_not_called()
    assert read(None, None, 0) == b'png'
    client.set.assert_called_once_with('segment:test', b'png', ex=21600)
