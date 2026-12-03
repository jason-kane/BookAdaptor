"""Use installed MFA models without contacting the remote model catalogue."""
from pathlib import Path
import subprocess


def ensure_models(output, *, model_paths=None, run=None):
    if model_paths is None:
        from montreal_forced_aligner.models import AcousticModel, DictionaryModel, G2PModel
        model_paths = {kind: cls.get_pretrained_path('english_us_arpa', enforce_existence=False)
                       for kind, cls in (('acoustic', AcousticModel), ('dictionary', DictionaryModel),
                                         ('g2p', G2PModel))}
    if run is None:
        run = subprocess.run
    for kind, path in model_paths.items():
        path = Path(path)
        if path.is_file() and path.stat().st_size:
            print(f'Using installed MFA {kind} model: {path}', file=output, flush=True)
            continue
        print(f'Installing missing MFA {kind} model…', file=output, flush=True)
        try:
            run(['mfa', 'model', 'download', kind, 'english_us_arpa'], check=True,
                stdout=output, stderr=subprocess.STDOUT)
        except subprocess.CalledProcessError as error:
            raise RuntimeError(f'Could not download the missing MFA {kind} model. '
                               'See the processing log for details.') from error
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f'MFA {kind} model is still missing after download. '
                               'See the processing log for details.')
