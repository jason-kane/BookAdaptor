import json
from types import SimpleNamespace

import pytest
from PIL import Image


def test_original_frame_returns_recorded_animation_frame(tmp_path, monkeypatch):
    import const
    from artifact_editor.library import storage
    from artifact_editor.chapter.thumbnail import original_frame
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    monkeypatch.setattr(storage, 'location_roots', lambda: {'active': tmp_path})
    chapter = SimpleNamespace(chapterdir='Writer/Book/chapter/0001',
                              author=SimpleNamespace(name='Writer'), title='Book',
                              get_aspect=lambda: 'widescreen')
    root = tmp_path / chapter.chapterdir
    image = root / 'paragraphs/000002/animation/image_000003_00/000015.png'
    image.parent.mkdir(parents=True)
    Image.new('RGB', (32, 24), 'red').save(image)
    record = root / 'frames/widescreen/frame_000125.json'
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'image_path': str(image)}))
    result = original_frame(chapter, 125)
    assert result.size == (32, 24)
    assert result.getpixel((0, 0)) == (255, 0, 0)
    record.write_text(json.dumps({'image_path': str(tmp_path / 'outside.png')}))
    with pytest.raises(ValueError):
        original_frame(chapter, 125)
    with pytest.raises(FileNotFoundError):
        original_frame(chapter, 126)
