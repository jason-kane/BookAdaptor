import importlib.util
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path

from bs4 import BeautifulSoup
import pytest

spec = importlib.util.spec_from_file_location('phrase_boundaries', Path('src/artifact_editor/chapter/phrase_boundaries.py'))
boundaries = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boundaries)


def sections():
    return [{'section_type':'chapter_text','typesetting_method':'plain','ops':[
        {'insert':'[Illustration: image025]\n\n'},
        {'insert':'Red ', 'attributes':{'bold':True}},
        {'insert':'red ', 'attributes':{'italic':True}},
        {'insert':'blue.\n\nGreen green gold.\n','attributes':{'font':'Cardo'}}]}]


def chapter():
    return BeautifulSoup('<chapter><paragraph index="0"><image index="0"/>'
        '<phrase index="0" speaker="Tip" src="a.wav" pronunciation_override="old" frames="50">Red red blue.</phrase>'
        '<phrase index="1" speaker="Narrator" src="b.wav" frames="60">Green green gold.</phrase>'
        '</paragraph></chapter>', 'xml')


def test_exact_projection_tracks_repeated_words_to_original_quill_offsets():
    soup=chapter(); source=sections()
    projected,cleaned=boundaries.phrase_projection(soup,source)
    assert '[Illustration:' not in ''.join(op['insert'] for s in cleaned for op in s['ops'])
    first=projected[0]
    assert first['ops'][0]['attributes']=={'bold':True}
    assert first['ops'][1]['attributes']=={'italic':True}
    original=''.join(op['insert'] for op in source[0]['ops'])
    assert ''.join(original[r['start']:r['end']] for r in first['source_spans'])=='Red red blue.\n\n'
    assert first['character_start']==0
    assert projected[1]['character_start']==len('Redredblue.')


def test_apply_saved_number_heading_only_changes_one_phrase():
    soup = BeautifulSoup(
        '<chapter><phrase section_type="chapter_page" src="one.wav">\nChapter 1\n\n</phrase>'
        '<phrase>Without, </phrase><phrase>the night was cold.</phrase></chapter>', 'xml')
    source = [
        {'section_type': 'chapter_page', 'typesetting_method': 'plain', 'ops': [{'insert': '1\n\n'}]},
        {'section_type': 'chapter_text', 'typesetting_method': 'plain',
         'ops': [{'insert': 'Without, the night was cold.'}]},
    ]
    phrase, updated = boundaries.phrase_text_edit(soup, source)
    assert phrase is soup.phrase
    assert updated == '\n1\n\n'
    assert phrase['src'] == 'one.wav'
    phrase.string = updated
    assert boundaries.phrase_text_edit(soup, source) is None
    source[0]['ops'][0]['insert'] = '2\n\n'
    source[1]['ops'][0]['insert'] = 'Outside, the night was cold.'
    with pytest.raises(ValueError, match='one existing phrase'):
        boundaries.phrase_text_edit(soup, source)


@pytest.mark.parametrize('left,right,source', [
    ('"deck"', ', ', '"deck", '), ('"', 'most pessimum"', '"most pessimum"'),
    ('One', 'word.', 'One word.'),
])
def test_merge_uses_exact_source_spacing_around_quotes_and_commas(left, right, source):
    soup = BeautifulSoup('<chapter><paragraph><phrase index="0"/><phrase index="1"/></paragraph></chapter>', 'xml')
    soup.find('phrase', index='0').string = left
    soup.find('phrase', index='1').string = right
    sections = [{'section_type': 'chapter_text', 'typesetting_method': 'plain', 'ops': [{'insert': source}]}]
    boundaries.change_boundary(soup, sections, 1, 'merge', expected_text=right)
    assert soup.phrase.get_text() == source


def test_split_preserves_source_styles_and_words_and_invalidates_only_affected_audio():
    soup=chapter(); source=sections(); before=json.dumps(source)
    changed=boundaries.change_boundary(soup,source,0,'split',1)
    assert [p.get_text().strip() for p in soup.find_all('phrase')]==['Red','red blue.','Green green gold.']
    assert all(not p.get('src') and not p.get('pronunciation_override') for p in changed)
    assert soup.find_all('phrase')[-1]['src']=='b.wav'
    assert json.loads(changed[1]['delta'])[0]['attributes']=={'italic':True}
    assert json.loads(changed[1]['source_spans'])[0]['start']>json.loads(changed[0]['source_spans'])[0]['start']
    assert soup.image.get('animation_invalidated_ns')
    assert json.dumps(source)==before


def test_move_boundary_and_merge_do_not_rewrite_authoritative_text():
    soup=chapter(); source=sections(); before=json.dumps(source)
    boundaries.change_boundary(soup,source,0,'boundary',4)
    assert [p.get_text().strip() for p in soup.find_all('phrase')]==['Red red blue. Green','green gold.']
    assert '\n\n' in ''.join(op['insert'] for op in json.loads(soup.phrase['delta']))
    assert [p['speaker'] for p in soup.find_all('phrase')]==['Tip','Narrator']
    boundaries.change_boundary(soup,source,1,'merge')
    assert len(soup.find_all('phrase'))==1
    assert ''.join(soup.phrase.get_text().split())=='Redredblue.Greengreengold.'
    assert json.dumps(source)==before


@pytest.mark.parametrize('cut',[0,3,-1,'bogus'])
def test_invalid_split_is_atomic(cut):
    soup=chapter(); before=str(soup)
    with pytest.raises(ValueError):boundaries.change_boundary(soup,sections(),0,'split',cut)
    assert str(soup)==before


def test_cannot_move_words_across_source_media_or_silence_boundary():
    soup=chapter();soup.find('phrase',index='1').insert_before(soup.new_tag('silence',duration='1'))
    before=str(soup)
    with pytest.raises(ValueError,match='cannot cross'):
        boundaries.change_boundary(soup,sections(),0,'boundary',2)
    assert str(soup)==before


@pytest.fixture
def phrase_removal_timeline(monkeypatch):
    timeline_name = 'artifact_editor.chapter.timeline'
    timeline_spec = importlib.util.spec_from_file_location(
        timeline_name, Path('src/artifact_editor/chapter/timeline.py'))
    timeline = importlib.util.module_from_spec(timeline_spec)
    timeline_spec.loader.exec_module(timeline)
    monkeypatch.setitem(sys.modules, timeline_name, timeline)


def test_delete_phrase_removes_source_words_and_rebases_later_sound_cues(phrase_removal_timeline):
    soup = chapter()
    source = sections()
    sound = soup.new_tag('sound', index='0', anchor_word='4')
    soup.paragraph.append(sound)
    updated = boundaries.remove_phrase_words(soup, source, 0, 'Red red blue.')
    assert soup.find('phrase', index='0') is None
    assert soup.phrase['index'] == '1'
    assert soup.phrase['src'] == 'b.wav'
    assert sound['anchor_word'] == '1'
    assert soup.image.get('animation_invalidated_ns')
    text = ''.join(op['insert'] for op in updated[0]['ops'])
    assert text == '[Illustration: image025]\n\n\n\nGreen green gold.\n'
    assert 'Red ' in ''.join(op['insert'] for op in source[0]['ops'])
    assert updated[0]['ops'][-1]['attributes'] == {'font': 'Cardo'}


def test_delete_phrase_already_removed_from_text(phrase_removal_timeline):
    soup = chapter()
    source = sections()
    source[0]['ops'] = [{'insert': 'Green green gold.\n'}]
    assert boundaries.remove_phrase_words(soup, source, 0, 'Red red blue.') == source
    assert soup.phrase['index'] == '1'

    soup = chapter()
    source[0]['ops'] = [{'insert': 'Green gold.\n'}]
    before = str(soup)
    with pytest.raises(ValueError, match='Apply Text to Phrase'):
        boundaries.remove_phrase_words(soup, source, 0, 'Red red blue.')
    assert str(soup) == before


def test_failed_timeline_save_restores_exact_text_file(monkeypatch, tmp_path):
    from artifact_editor.book import pages

    path = tmp_path / 'chapter.sections.json'
    original = json.dumps(sections()).encode()
    path.write_bytes(original)
    monkeypatch.setattr(pages, 'sections_path', lambda _: path)

    def fail():
        raise RuntimeError('timeline write failed')

    revision = pages.sections_revision(None)
    with pytest.raises(RuntimeError, match='timeline write failed'):
        pages.save_sections(None, sections(), revision, update_timeline=fail)
    assert path.read_bytes() == original


def test_stale_phrase_and_unimported_editor_words_are_rejected_without_mutation():
    soup=chapter();before=str(soup)
    with pytest.raises(ValueError,match='changed while editing'):
        boundaries.change_boundary(soup,sections(),0,'split',1,'Outdated text')
    source=sections();source[0]['ops'][-1]['insert']+='Added text.'
    with pytest.raises(ValueError,match='Apply Text to Phrase'):
        boundaries.change_boundary(soup,source,0,'split',1)
    assert str(soup)==before


def test_rainbow_uses_source_ranges_after_split_without_guessing_repeated_words(monkeypatch):
    name='artifact_editor.chapter.section_latex'
    spec=importlib.util.spec_from_file_location(name,Path('src/artifact_editor/chapter/section_latex.py'))
    renderer=importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules,name,renderer)
    monkeypatch.setitem(sys.modules,'artifact_editor.chapter.phrase_boundaries',boundaries)
    monkeypatch.setitem(sys.modules,'logger',SimpleNamespace(log=lambda _:Mock()))
    spec.loader.exec_module(renderer)
    monkeypatch.setattr(renderer,'font_preamble',lambda:'')
    monkeypatch.setattr(renderer,'SequenceMatcher',Mock(side_effect=AssertionError('Rainbow must use exact ranges')))
    captured=[]
    def inline(parts,attributes):
        captured.extend((color,char,dict(attributes)) for color,value in parts for char in value if not char.isspace())
        return ''.join(value for _,value in parts)
    monkeypatch.setattr(renderer,'_inline_parts',inline)
    soup=chapter();source=sections()
    boundaries.change_boundary(soup,source,0,'split',1)
    # Timeline formatting caches cannot override the section editor.
    soup.phrase['delta']='invalid obsolete formatting'
    renderer.render_chapter_xml(soup,840,sections=source)
    colored=[row for row in captured if row[0] is not None]
    color=lambda index:f'B{(10+2654435*index)%16777216:X}'
    assert [c for c,_,_ in colored[:3]]==[color(0)]*3
    assert [c for c,_,_ in colored[3:11]]==[color(1)]*8
    assert [attrs for _,_,attrs in colored[:3]]==[{'bold':True}]*3
    assert [attrs for _,_,attrs in colored[3:6]]==[{'italic':True}]*3
    assert ''.join(char for _,char,_ in colored)=='Redredblue.Greengreengold.'


def test_late_formatting_failure_cannot_mutate_the_live_timeline(monkeypatch):
    from artifact_editor.book import pages
    import ncdeltaprocess
    soup=chapter();before=str(soup)
    live=SimpleNamespace(soup=soup,save_timeline=Mock())
    live.get_xml=lambda:live.soup
    monkeypatch.setattr(pages,'load_sections',lambda _:sections())
    monkeypatch.setitem(sys.modules,'artifact_editor.chapter.timeline',SimpleNamespace(update_image_frames=Mock()))
    bad=Mock();bad.ops_to_internal_representation.side_effect=ValueError('Invalid typography')
    monkeypatch.setattr(ncdeltaprocess,'TranslatorQuillJS',lambda:bad)
    with pytest.raises(ValueError,match='Invalid typography'):
        boundaries.save_boundary_change(live,0,'split',1)
    assert live.soup is soup and str(live.soup)==before
    live.save_timeline.assert_not_called()
