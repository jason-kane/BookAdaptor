"""Resume failed import planning only when the prepared timeline is unchanged."""
from hashlib import sha256
import json
import os
from pathlib import Path


def _path(chapter):
    import const
    directory = getattr(chapter, 'chapterdir', None) or chapter.get_chapterdir()
    return Path(const.LIBRARY_DIR) / directory / chapter.language / 'chapter-import-prepared.json'


def _timeline_hash(chapter):
    return sha256(str(chapter.get_xml()).encode('utf-8')).hexdigest()


def remember_prepared_import(chapter, fingerprint):
    path = _path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'version': 3, 'sections_sha256': fingerprint,
                                     'timeline_sha256': _timeline_hash(chapter)}))
    os.replace(temporary, path)


def can_resume_import(chapter, fingerprint):
    try:
        data = json.loads(_path(chapter).read_text())
    except (OSError, ValueError):
        return False
    return (isinstance(data, dict) and data.get('version') == 3
            and data.get('sections_sha256') == fingerprint
            and data.get('timeline_sha256') == _timeline_hash(chapter))


def clear_prepared_import(chapter):
    _path(chapter).unlink(missing_ok=True)


def split_path(chapter):
    return _path(chapter).with_name('chapter-phrases-split.json')


def split_fingerprint(chapter):
    try:
        data = json.loads(split_path(chapter).read_text())
    except (OSError, ValueError):
        return None
    return data.get('sections_sha256') if isinstance(data, dict) and data.get('version') == 1 else None


def split_revision(chapter):
    """Identify the persisted phrase split for live timeline updates."""
    try:
        return str(split_path(chapter).stat().st_mtime_ns)
    except FileNotFoundError:
        return None


def timeline_revision(chapter):
    """Identify everything the rendered timeline shows, for live updates.

    Covers the stored timeline, the media beside each paragraph (which decides
    the missing audio, image and animation badges) and the speaker names.
    """
    import const
    from artifact_editor.characters.characters import get_book_catalog

    digest = sha256(_timeline_hash(chapter).encode())
    media = []
    try:
        paragraphs = [entry.path for entry in os.scandir(
            Path(const.LIBRARY_DIR) / chapter.chapterdir / 'paragraphs') if entry.is_dir()]
    except FileNotFoundError:
        paragraphs = []
    for directory in paragraphs:
        for entry in os.scandir(directory):
            if entry.name.lower().endswith(('.wav', '.png', '.jpg', '.jpeg', '.webp', '.mp4')):
                try:
                    media.append((os.path.basename(directory), entry.name, entry.stat().st_mtime_ns))
                except FileNotFoundError:
                    pass  # Replaced while a worker was writing it.
    speakers = sorted((tag, str(character.get('name', tag)))
                      for tag, character in get_book_catalog(chapter).items())
    digest.update(json.dumps([sorted(media), speakers]).encode())
    return digest.hexdigest()


def remember_split(chapter, fingerprint):
    path = split_path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'version': 1, 'sections_sha256': fingerprint}))
    os.replace(temporary, path)


def remove_all_phrases(chapter):
    """Reset derived phrase data and milestones, retaining the source sections."""
    from .workflow import _path as workflow_path, _save

    from .director_reset import clear_changes
    clear_changes(chapter, 'Phrases were removed. Prepare and Review again after rebuilding them.')
    for phrase in list(chapter.get_xml().find_all('phrase')):
        phrase.decompose()
    chapter.save_timeline()
    for path in (split_path(chapter), _path(chapter),
                 _path(chapter).with_name('chapter-import-state.json')):
        path.unlink(missing_ok=True)
    path = workflow_path(chapter)
    path.parent.mkdir(parents=True, exist_ok=True)
    _save(path, set())
    for pattern in ('chapter*.latex', 'chapter*.pdf', 'chapter-*.png', 'chapter.rainbow-*.png'):
        for output in path.parent.glob(pattern):
            output.unlink(missing_ok=True)
    from .media_invalidation import invalidate_chapter_video
    invalidate_chapter_video(chapter)
