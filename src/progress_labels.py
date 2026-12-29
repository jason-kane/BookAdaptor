"""Formatting shared by progress messages and task labels."""
import re


def prefix_label(prefix, label):
    """Prefix a task label while keeping a leading [step/max] counter in front."""
    counter, text = re.match(r'(\[[^\]\s]+/[^\]\s]+\] )?(.*)', label, re.DOTALL).groups()
    return f'{counter or ""}{prefix} · {text}'
