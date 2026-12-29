"""A fresh clone must not depend on one person's disks or untracked files."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = yaml.safe_load((ROOT / 'docker-compose.yaml').read_text())
SERVICES = COMPOSE['services']


def bind_sources():
    for name, service in SERVICES.items():
        for volume in service.get('volumes', []):
            source = volume['source'] if isinstance(volume, dict) else volume.split(':')[0]
            yield name, source


def test_no_service_mounts_a_personal_host_path():
    personal = [(name, source) for name, source in bind_sources()
                if source.startswith(('/home/', '/media/', '/Users/'))]
    assert personal == []


def test_library_disks_default_to_folders_in_the_checkout():
    sources = {source for _, source in bind_sources()}
    for variable, folder in (('BOOKADAPTOR_SHELF_DIR', 'shelf'), ('BOOKADAPTOR_STORAGE_DIR', 'storage')):
        assert f'${{{variable}:-./{folder}}}' in sources
        assert (ROOT / folder / '.gitkeep').is_file()


def test_home_passes_the_disk_locations_to_its_compose_launches():
    environment = SERVICES['home']['environment']
    for variable, folder in (('BOOKADAPTOR_SHELF_DIR', 'shelf'), ('BOOKADAPTOR_STORAGE_DIR', 'storage')):
        assert f'{variable}=${{{variable}:-./{folder}}}' in environment


def test_missing_disks_are_never_created_as_empty_folders():
    mounts = [volume for service in SERVICES.values() for volume in service.get('volumes', [])
              if isinstance(volume, dict) and 'BOOKADAPTOR_' in volume['source']]
    assert mounts
    assert all(volume['bind']['create_host_path'] is False for volume in mounts)


def test_local_env_files_are_optional():
    for name, service in SERVICES.items():
        for entry in service.get('env_file', []):
            assert isinstance(entry, dict) and entry['required'] is False, name
