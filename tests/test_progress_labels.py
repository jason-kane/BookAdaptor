"""Prefixed task labels keep their [step/max] counter in front."""
import pytest
from progress_labels import prefix_label


@pytest.mark.parametrize('label, expected', [
    ('[3/12] Preparing metadata', '[3/12] LLM · Preparing metadata'),
    ('[1,500/3,000] Training', '[1,500/3,000] LLM · Training'),
    ('Choosing pose', 'LLM · Choosing pose'),
    ('', 'LLM · '),
])
def test_prefix_keeps_counter_first(label, expected):
    assert prefix_label('LLM', label) == expected
