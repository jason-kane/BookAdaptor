"""The saved state of a Six Shooter or Score run: Director passes followed by a complete video."""
import json
from pathlib import Path
from types import SimpleNamespace
import uuid


def path(chapter):
    import const
    return Path(const.LIBRARY_DIR) / chapter.get_chapterdir() / chapter.language / 'six-shooter.json'


def read(chapter):
    try:
        return json.loads(path(chapter).read_text())
    except FileNotFoundError:
        return {}


def save(chapter, state):
    target = path(chapter)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.{target.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2))
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def run(chapter, task, add_assets, progress):
    """Make the whole video. The steps are in ``artifact_editor.directors``; which director takes them is the chapter's."""
    from artifact_editor import directors
    directors.of(chapter).score(task, add_assets, progress, SimpleNamespace(path=path, read=read, save=save))
