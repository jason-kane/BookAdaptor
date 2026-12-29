"""Count the time LoRA training really holds the GPU, so waiting for it is not held against a request.

The trainer adds to one Redis counter while its subprocess is alive and still
writing its log. A request notes the counter when it is queued; whatever the
counter has gained since is added to that request's time limit. A crashed or
hung trainer, or a leftover training mode, stops the counter, so the normal
limits apply again.
"""
import time

KEY = "gpu:training-seconds"
# Longest silence in the training log before the trainer counts as hung.
SILENT_LIMIT_SECONDS = 900
# One count never adds more than this, however late it runs.
LONGEST_STEP_SECONDS = 30


def seconds(client):
    """Total counted training time, or 0 when it is missing or unreadable."""
    value = client.get(KEY)
    if not isinstance(value, (str, bytes)):
        return 0.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def since(client, mark):
    """Training time counted since ``mark``; 0 for requests queued without one."""
    if not isinstance(mark, (int, float)):
        return 0.0
    return max(0.0, seconds(client) - mark)


def expired(client, task):
    """Whether a queued request's caller has already given up on it."""
    deadline = task.get("deadline")
    if not isinstance(deadline, (int, float)) or time.time() < deadline:
        return False
    return time.time() >= deadline + since(client, task.get("training_mark"))


def count(client, log_path, last):
    """Add the time since ``last`` if training is advancing; return the new ``last``."""
    now = time.monotonic()
    if client is None:
        return now
    try:
        active = client.get("gpu:active-service")
        if (active in ("training", b"training")
                and time.time() - log_path.stat().st_mtime < SILENT_LIMIT_SECONDS):
            client.incrbyfloat(KEY, min(now - last, LONGEST_STEP_SECONDS))
    except Exception as error:
        # Counting must never disturb the training itself.
        print(f"Training time not counted: {error}", flush=True)
    return now
