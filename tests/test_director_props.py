"""Director prop matching requires complete, confident canonical identities."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock
import pytest

spec = importlib.util.spec_from_file_location('director_props',
    Path(__file__).parents[1] / 'src/artifact_editor/chapter/director_props.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_director_sees_descriptions_and_normalizes_every_selection():
    records = {'board-id': {'name': 'chess board', 'description': 'A game board', 'alias': ['chessboard']}}
    shots = [dict(index='4', scene_props='chessboard with pieces,board-id',
                  source='They played chess.', description='A game')]
    reviewer = Mock(return_value=dict(summary='Both refer to the board', matches=[
        dict(id='4:0', status='matched', tags=['board-id'], confidence_percent=99, reason='Same game board'),
        dict(id='4:1', status='matched', tags=['board-id'], confidence_percent=100, reason='Canonical tag')]))
    result = module.review_matches(records, shots, reviewer)
    assert result['scene_props'] == {'4': 'board-id'}
    prompt = reviewer.call_args.args[0]
    assert all(text in prompt for text in ('A game board', 'chessboard', 'They played chess.'))
    assert reviewer.call_args.kwargs['response_schema']['properties']['matches']['minItems'] == 2


@pytest.mark.parametrize('matches', [[], [dict(id='4:0', status='matched', tags=['unknown'], confidence_percent=100)],
    [dict(id='4:0', status='ambiguous', tags=[], confidence_percent=30, reason='Two similar props')],
    [dict(id='4:0', status='matched', tags=['board'], confidence_percent=89, reason='Unsure')]])
def test_incomplete_unknown_or_uncertain_matches_are_not_applied(matches):
    with pytest.raises(ValueError):
        module.review_matches({'board': {'name': 'board'}},
            [dict(index='4', scene_props='a board', source='Story', description='Scene')],
            Mock(return_value=dict(matches=matches)))
