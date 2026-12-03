import io
import subprocess

import pytest

from artifact_editor.tts.mfa_models import ensure_models


def test_installed_models_never_run_download_command(tmp_path):
    paths = {kind: tmp_path / kind for kind in ('acoustic', 'dictionary', 'g2p')}
    for path in paths.values():
        path.write_bytes(b'installed')
    def unexpected(*args, **kwargs):
        pytest.fail('Installed models must not contact the model catalogue')
    ensure_models(io.StringIO(), model_paths=paths, run=unexpected)


def test_only_missing_models_are_downloaded_and_output_is_logged(tmp_path):
    paths = {kind: tmp_path / kind for kind in ('acoustic', 'dictionary', 'g2p')}
    paths['acoustic'].write_bytes(b'installed')
    paths['dictionary'].write_bytes(b'installed')
    paths['g2p'].touch()
    calls = []
    output = io.StringIO()
    def download(command, **kwargs):
        calls.append(command)
        assert kwargs['stdout'] is output and kwargs['stderr'] is subprocess.STDOUT
        paths['g2p'].write_bytes(b'installed')
    ensure_models(output, model_paths=paths, run=download)
    assert calls == [['mfa', 'model', 'download', 'g2p', 'english_us_arpa']]


def test_failed_download_reports_the_model_and_preserves_underlying_log(tmp_path):
    output = io.StringIO()
    def download(command, **kwargs):
        kwargs['stdout'].write('GitHub API rate limit exceeded\n')
        raise subprocess.CalledProcessError(1, command)
    with pytest.raises(RuntimeError, match='missing MFA acoustic model'):
        ensure_models(output, model_paths={'acoustic': tmp_path / 'missing'}, run=download)
    assert 'GitHub API rate limit exceeded' in output.getvalue()


def test_successful_command_must_actually_install_the_model(tmp_path):
    with pytest.raises(RuntimeError, match='still missing'):
        ensure_models(io.StringIO(), model_paths={'acoustic': tmp_path / 'missing'},
                      run=lambda *args, **kwargs: None)
