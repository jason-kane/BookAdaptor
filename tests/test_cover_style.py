"""Verify actual Krea template connections without running diffusion."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from artifact_editor.book import cover_style
from artifact_editor.characters.loras import prefix_conditioning
from artifact_editor.loras import insert_model_loras

TEMPLATES = Path(__file__).resolve().parents[1] / 'templates'


@pytest.fixture
def chapter(tmp_path, monkeypatch):
    import const
    from artifact_editor import config
    monkeypatch.setattr(const, 'LIBRARY_DIR', str(tmp_path))
    monkeypatch.setattr(const, 'COMFY_DIRS', {'artifactserver': {'INPUT_DIR': str(tmp_path / 'input')}})
    book = tmp_path / 'Writer/Book'
    book.mkdir(parents=True)
    (book / 'cover.png').write_bytes(b'cover')
    settings = {'krea2_cover_style': True}
    monkeypatch.setattr(config, 'get_config', lambda directory: {'Writer/Book': settings}[directory])
    return SimpleNamespace(bookdir='Writer/Book', settings=settings, path=book)


@pytest.mark.parametrize('pattern', ['krea2-references*', 'krea2-paragraph*', 'krea2_sampler*'])
def test_cover_preserves_prompt_and_adapters(chapter, tmp_path, pattern):
    graph = json.loads(next(TEMPLATES.glob('ui.t2i.' + pattern + '.json')).read_text())
    insert_model_loras(graph, {'actor.safetensors': .6})
    prefix_conditioning(graph, 'Alice is identity_alice.')
    cover_style.apply_cover_style(chapter, graph)
    sub = graph['definitions']['subgraphs'][0]
    nodes = {n['id']: n for n in sub['nodes']}
    links = {link['id']: link for link in sub['links']}
    assert len(nodes) == len(sub['nodes']) and len(links) == len(sub['links'])
    for identity, link in links.items():
        if link['origin_id'] != -10:
            assert identity in nodes[link['origin_id']]['outputs'][link['origin_slot']]['links']
        if link['target_id'] != -20:
            assert nodes[link['target_id']]['inputs'][link['target_slot']]['link'] == identity

    def upstream(node, field):
        port = next(p for p in node['inputs'] if p['name'] == field)
        return nodes[links[port['link']]['origin_id']]

    sampler = next(n for n in nodes.values() if n['type'] == 'KSampler')
    method = upstream(sampler, 'positive')
    assert method['type'] == cover_style.METHOD and method['widgets_values'] == ['index_timestep_zero']
    assert upstream(upstream(sampler, 'negative'), 'conditioning') == method
    encoder = upstream(method, 'conditioning')
    assert encoder['type'] == cover_style.ENCODER
    assert upstream(encoder, 'vae')['type'] == 'VAELoader'
    assert upstream(encoder, 'prompt')['widgets_values'][0] == 'Alice is identity_alice.'
    filename = upstream(encoder, 'image1')['widgets_values'][0]
    assert (tmp_path / 'input' / filename).read_bytes() == b'cover'
    actor = next(n for n in nodes.values() if n.get('widgets_values') == ['actor.safetensors', .6])
    assert upstream(actor, 'model')['widgets_values'] == [cover_style.ADAPTER, 1.0]


def test_character_style_uses_snapshot_and_skips_fallback(chapter, tmp_path):
    def fresh():
        return json.loads((TEMPLATES / 'api.t2i.krea2_character_reference.json').read_text())
    graph = fresh()
    chapter.settings.clear()
    cover_style.apply_cover_style(chapter, graph)
    assert graph == fresh()
    chapter.settings['krea2_cover_style'] = True
    cover_style.apply_cover_style(chapter, graph)
    sampler = graph['7']['inputs']
    assert graph[sampler['model'][0]]['inputs']['lora_name'] == cover_style.ADAPTER
    assert graph[sampler['positive'][0]]['inputs']['conditioning'] == ['4', 0]
    encoder = graph['4']['inputs']
    assert encoder['prompt'] == '{{PROMPT}}' and encoder['vae'] == ['3', 0]
    filename = graph[encoder['image1'][0]]['inputs']['image']
    (chapter.path / 'cover.png').write_bytes(b'changed')
    cover_style.apply_cover_style(chapter, fresh())
    assert (tmp_path / 'input' / filename).read_bytes() == b'cover'
    assert len(list((tmp_path / 'input').iterdir())) == 2
    (chapter.path / 'chapter/0001').mkdir(parents=True)
    (chapter.path / 'cover.png').rename(chapter.path / 'chapter/0001/cover.png')
    graph = fresh()
    cover_style.apply_cover_style(chapter, graph)
    assert graph == fresh()
