"""Hosted model jobs. Runs as the ``story_worker`` service: ``python -m story_builder.worker``.

It has its own queue and never touches the GPU or the GPU queue. Run one copy.
"""
import json
import logging
import signal
import threading
from uuid import uuid4

from . import jobs, providers

log = logging.getLogger(__name__)
BEAT = 15


def announce(client, settings, instance):
    """Say what this worker can do. Pages read this, so only the worker needs the settings."""
    client.set(jobs.HOSTED_KEY, json.dumps({
        'instance': instance, 'problem': settings.problem, 'host': settings.host, 'model': settings.model,
        'limit': settings.limit, 'drafts': True, 'version': jobs.VERSION,
        'prices': [settings.prompt_price, settings.completion_price]}), ex=BEAT * 4)


def _beat(settings, instance, stopping):
    client = jobs.redis_connection()
    while not stopping.wait(BEAT):
        try:
            announce(client, settings, instance)
        except Exception:
            log.warning('Could not report that story_worker is running', exc_info=True)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    settings, instance, stopping = providers.Settings.from_env(), uuid4().hex, threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stopping.set())
    client, started = jobs.redis_connection(), False
    if settings.problem:
        log.warning('Hosted AI is off: %s', settings.problem)
    while not stopping.is_set():
        try:
            if not started:
                jobs.recover_hosted(client, instance)
                announce(client, settings, instance)
                jobs.announce(client, None)
                threading.Thread(target=_beat, args=(settings, instance, stopping), daemon=True).start()
                started = True
                log.info('story_worker is ready: %s at %s', settings.model, settings.host)
            if settings.problem:
                stopping.wait(5)
                continue
            found = client.brpop(jobs.HOSTED_QUEUE, timeout=5)
            if found:
                jobs.run_hosted(client, found[1], settings, instance)
        except Exception:
            log.exception('story_worker will try again shortly')
            stopping.wait(5)
    try:
        client.delete(jobs.HOSTED_KEY)
        jobs.announce(client, None)
    except Exception:
        log.warning('Could not report that story_worker stopped', exc_info=True)


if __name__ == '__main__':
    main()
