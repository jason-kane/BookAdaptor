import json
import sys
from types import SimpleNamespace

from artifact_editor.book.lora_live import training_output


def test_training_output_tracks_latest_submitted_run_for_character(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, 'const', SimpleNamespace(LIBRARY_DIR=str(tmp_path)))
    chapter = SimpleNamespace(bookdir='author/book')
    root = tmp_path / chapter.bookdir / 'lora_training'

    def draft(identity, tag, queued, log=None):
        folder = root / identity
        folder.mkdir(parents=True)
        (folder / 'draft.json').write_text(json.dumps({
            'id': identity, 'character_tag': tag, 'queued_at': queued, 'status': 'training'
        }))
        if log is not None:
            (folder / 'training.log').write_text(log)

    assert training_output(chapter, 'Visitor')['state'] == 'idle'
    draft('old', 'Visitor', 1, 'old output')
    draft('new', 'Visitor', 2, '\x1b[32mstep 2\x1b[0m\rstep 3')
    draft('other', 'White', 3, 'other output')
    result = training_output(chapter, 'Visitor')
    assert result['id'] == 'new'
    assert result['output'] == 'step 2\nstep 3'
