"""Phrase-aligned camera motion for the scrolling text layer."""

import numpy as np


def scroll_offsets(frames, keyframes, fps):
    """Smooth turns without delaying the camera behind the spoken phrase."""
    times, offsets = zip(*keyframes)
    targets = np.interp(frames, times, offsets)
    radius = min(round(fps), len(targets) - 1)
    if radius < 1:
        return targets

    # Look one second either side. Odd reflection continues the slope at
    # each boundary so even short clips keep their first and last positions.
    weights = np.hanning(2 * radius + 3)[1:-1]
    padded = np.pad(targets, radius, mode="reflect", reflect_type="odd")
    return np.convolve(padded, weights / weights.sum(), mode="valid").clip(
        targets.min(), targets.max()
    )
