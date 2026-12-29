"""Command used by ./bookadaptor save-book and load-book; /share is the chosen folder."""
import argparse
import os
from pathlib import Path
import sys

from sqlalchemy.exc import SQLAlchemyError

from artifact_editor.library.storage import StorageError
from .package import Saver, ShareError, load


def chapter_numbers(text):
    chosen = set()
    for part in text.split(','):
        low, _, high = part.strip().partition('-')
        if not low.isdigit() or (high and not high.isdigit()) or int(high or low) - int(low) > 10000:
            raise argparse.ArgumentTypeError('use numbers and ranges, such as 1-3,8')
        chosen.update(range(int(low), int(high or low) + 1))
    return chosen


def give_to_owner(folder):
    """The container runs as root; the saved files should belong to the person."""
    owner = os.environ.get('SHARE_OWNER')
    if owner and os.getuid() == 0:
        user, group = map(int, owner.split(':'))
        for name in ('book.json', 'data', 'files'):
            path = folder / name
            for item in [path, *(path.rglob('*') if path.is_dir() else [])]:
                if item.exists():
                    os.chown(item, user, group, follow_symlinks=False)


def main(arguments=None, folder=Path('/share')):
    parser = argparse.ArgumentParser(prog='artifact_editor.share')
    commands = parser.add_subparsers(dest='command', required=True)
    saving = commands.add_parser('save')
    saving.add_argument('author')
    saving.add_argument('title')
    saving.add_argument('--chapters', type=chapter_numbers)
    saving.add_argument('--license')
    loading = commands.add_parser('load')
    loading.add_argument('--as', dest='title')
    options = parser.parse_args(arguments)
    try:
        if options.command == 'save':
            try:
                report = Saver(options.author, options.title, folder, options.chapters, options.license).run()
            finally:
                give_to_owner(folder)
            print(f'Saved "{options.title}": {report.chapters} chapters, {report.files} files, {report.bytes / 1e6:.1f} MB.')
        else:
            author, title, report = load(folder, options.title)
            print(f'Loaded "{title}" by {author}: {report.chapters} chapters, {report.files} files.')
    except (ShareError, StorageError) as problem:
        print(problem, file=sys.stderr)
        return 1
    except (SQLAlchemyError, AttributeError, KeyError, TypeError) as problem:
        if options.command == 'save':
            raise
        print(f'This saved book is damaged, so nothing was loaded ({type(problem).__name__}).', file=sys.stderr)
        return 1
    if report.missing:
        print(f'{len(report.missing)} files that the book uses were not found, so they are not included:')
        for name in report.missing[:20]:
            print('  ' + name)
        if len(report.missing) > 20:
            print(f'  and {len(report.missing) - 20} more')
    for note in report.notes:
        print(note)
    return 0


if __name__ == '__main__':
    sys.exit(main())
