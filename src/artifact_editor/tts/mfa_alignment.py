"""Run MFA without exposing library names to Kaldi's path specification parser."""

from collections.abc import Callable, Sequence
from pathlib import Path
import shutil
import tempfile


def align_corpus(
    corpus: Path,
    output: Path,
    run: Callable[[Sequence[str | Path]], None],
    *,
    mfa: str = 'mfa',
    threads: int = 4,
) -> None:
    """Align a staged corpus and copy successful exports to their durable location.

    Kaldi embeds filenames in comma-separated ark/scp specifications. Shell
    quoting cannot protect commas in book or narrator names from that parser.
    Use a fixed scratch root rather than TMPDIR, which may also contain such
    names, and copy audio instead of symlinking it back to an unsafe path.
    Failed alignment leaves existing durable results untouched.
    """
    with tempfile.TemporaryDirectory(prefix='source-mfa-', dir='/tmp') as directory:
        scratch = Path(directory)
        staged = scratch / 'corpus'
        aligned = scratch / 'aligned'
        shutil.copytree(corpus, staged, symlinks=False)
        run([mfa, 'align', staged, 'english_us_arpa', 'english_us_arpa', aligned,
             '--output_format', 'json', '--clean', '--single_speaker',
             '--num_jobs', str(min(threads, 4)), '--use_threading',
             '--g2p_model_path', 'english_us_arpa',
             '--temporary_directory', scratch / 'mfa-temp'])
        shutil.copytree(aligned, output, dirs_exist_ok=True)
