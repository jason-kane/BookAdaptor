"""Character mappings must be safe for Director checkpoint JSON."""
import json
from uuid import uuid4

import pytest

pytest.importorskip('sqlalchemy')

from artifact_editor.db.models import Character


@pytest.mark.parametrize('asset_id', [None, uuid4()])
def test_character_reference_asset_serializes_without_changing_model_id(asset_id):
    character = Character(id=uuid4(), book_id=uuid4(), tag='Hero', name='Hero',
                          reference_asset_id=asset_id, attributes={})
    record = json.loads(json.dumps(dict(character)))
    assert record['reference_asset_id'] == (str(asset_id) if asset_id is not None else None)
    assert character.reference_asset_id == asset_id
