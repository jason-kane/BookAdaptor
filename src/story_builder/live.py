"""Push changed parts of an open story page over the shared WebSocket service."""
import json

VERSION = 4  # The page compares this with the version its template needs.


def stream(ws, client, story_id):
    """Send the whole page state on connect, then only what changes.

    Nothing is read on a timer: the database is queried only when a StoryBuilder
    change is announced.
    """
    from simple_websocket import ConnectionClosed
    from flask import has_request_context, request
    from . import jobs, render, store
    script = request.args.get('script', type=int) if has_request_context() else None  # The number of the episode whose script page this is, if it is one.
    pubsub, sent = client.pubsub(), {}

    def push(kind):
        nonlocal sent
        with store.reading(story_id) as story:
            ai = jobs.ai_help(client)
            current = render.script_fragments(story, ai, script) if script else render.fragments(story, ai)
        changed = [{'id': name, 'version': version, 'html': str(html)}
                   for name, (version, html) in current.items() if sent.get(name) != version]
        sent = {name: version for name, (version, _) in current.items()}
        if changed or kind == 'snapshot':
            ws.send(json.dumps({'type': kind, 'version': VERSION, 'items': changed}))

    try:
        # Subscribe before reading, so a change made in between is not missed.
        pubsub.subscribe(jobs.EVENTS)
        push('snapshot')
        while True:
            ws.receive(timeout=0)  # Raises once the page has gone.
            event = pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
            if not event or event.get('type') != 'message':
                continue
            try:
                changed = json.loads(event['data']).get('story_id')
            except (ValueError, TypeError, AttributeError):
                continue
            if changed in (None, str(story_id)):
                push('update')
    except ConnectionClosed:
        pass
    except store.NotFound:
        ws.send(json.dumps({'type': 'gone'}))
    finally:
        pubsub.close()
        client.close()
