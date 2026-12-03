"""Do not wait for an unload API belonging to a stopped GPU container."""
from pathlib import Path
import sys
from unittest.mock import Mock, patch

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / 'src'))
import gpu_service


@pytest.mark.parametrize('previous,running', [('llama', ['comfyui']), ('comfy', ['llama']), ('llama', [])])
def test_stopped_sibling_does_not_probe_dns_sleep_or_require_free_vram(previous, running):
    with patch.object(gpu_service, '_home_provider_status', return_value={'running_providers': running}), \
         patch.object(gpu_service.httpx, 'Client') as probe, \
         patch.object(gpu_service.time, 'sleep') as sleep, \
         patch.object(gpu_service, '_gpu_free_vram_gib') as memory:
        gpu_service._release_sibling_vram(previous)
    probe.assert_not_called()
    sleep.assert_not_called()
    memory.assert_not_called()  # The target may already be using the GPU.


def test_running_llama_still_must_release_memory():
    response = Mock()
    response.json.return_value = {'is_sleeping': True}
    with patch.object(gpu_service, '_home_provider_status', return_value={'running_providers': ['llama']}), \
         patch.object(gpu_service.httpx, 'Client') as client, \
         patch.object(gpu_service, '_gpu_free_vram_gib', return_value=10):
        client.return_value.__enter__.return_value.get.return_value = response
        gpu_service._release_sibling_vram('llama')
    client.return_value.__enter__.return_value.get.assert_called_once()
    response.raise_for_status.assert_called_once()


def test_dns_error_only_skips_wait_when_home_confirms_shutdown():
    with patch.object(gpu_service, '_home_provider_status', side_effect=[{'running_providers': ['llama']}, {'running_providers': []}]), \
         patch.object(gpu_service.httpx, 'Client') as client, \
         patch.object(gpu_service.time, 'sleep') as sleep:
        client.return_value.__enter__.return_value.get.side_effect = httpx.ConnectError('DNS lookup failed')
        gpu_service._release_sibling_vram('llama')
    sleep.assert_not_called()


@pytest.mark.parametrize('state', [{}, {'running_providers': None}, {'running_providers': 'llama'}, {'running_providers': [None]}])
def test_missing_or_malformed_inventory_is_not_proof_of_shutdown(state):
    with patch.object(gpu_service, '_home_provider_status', return_value=state):
        assert not gpu_service._sibling_is_stopped('llama')


def test_home_connection_failure_is_not_proof_of_shutdown():
    with patch.object(gpu_service, '_home_provider_status', side_effect=httpx.ConnectError('Home unavailable')):
        assert not gpu_service._sibling_is_stopped('llama')
