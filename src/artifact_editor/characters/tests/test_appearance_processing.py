"""Bulk character appearance processing and concurrent book edits."""
import ast
from copy import deepcopy
import json
import os
from tempfile import TemporaryDirectory
from pathlib import Path
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup


def load_functions(names, namespace):
    source = Path(__file__).parents[1] / "characters.py"
    functions = [node for node in ast.parse(source.read_text()).body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), namespace)
    return namespace


class AppearanceProcessingTests(unittest.TestCase):
    def setUp(self):
        settings = patch("artifact_editor.config", SimpleNamespace(get_config=lambda _: {}), create=True)
        self.config = settings.start()
        self.addCleanup(settings.stop)

    def test_vignette_skips_historical_chapters_even_for_manual_scans(self):
        class Chapter:
            bookdir = "Fables"
            def __init__(self, author, title, number, language):
                self.author, self.title, self.number, self.language = author, title, number, language

        chapter = Chapter("Aesop", "Fables", 35, "english")
        scan = Mock()
        with TemporaryDirectory() as root:
            for number in ("0001", "0002", "0035"):
                (Path(root) / chapter.bookdir / "chapter" / number).mkdir(parents=True)
            ns = load_functions({"extract_description_timeline"}, {
                "os": os, "const": SimpleNamespace(LIBRARY_DIR=root),
                "get_book_character": lambda c, tag: {"tag": tag},
                "_extract_chapter_description_timeline": scan,
            })
            for enabled, expected in [(True, [35]), (False, [1, 2, 35])]:
                scan.reset_mock()
                self.config.get_config = lambda _, value=enabled: {"vignette_chapters": value}
                ns["extract_description_timeline"](chapter, "Sheep")
                self.assertEqual([call.args[0].number for call in scan.call_args_list], expected)

    def test_vignette_only_scans_candidates_in_this_story(self):
        catalog = {"Sheep": {}, "Bricklayer": {}, "Bird": {"description_timeline": [{"chapter": 35}]}}
        chapter = SimpleNamespace(bookdir="Fables", number=35, get_xml=lambda: BeautifulSoup(
            "<chapter><phrase>The sheep put on a hat.</phrase></chapter>", "xml"))
        processor = Mock(return_value=[])
        llm = Mock()
        llm.json_prompt.return_value = ["Sheep"]
        ns = load_functions({"extract_all_description_timelines", "_appearance_candidates"}, {
            "get_book_catalog": lambda _: catalog, "extract_description_timeline": processor,
            "json": json, "llm": llm, "log": Mock(),
        })
        with patch.object(self.config, "get_config", return_value={"vignette_chapters": True}), \
             patch("llama_inference.prompt_token_info", return_value={"prompt_tokens": 100, "context_size": 32000}):
            ns["extract_all_description_timelines"](chapter)
        llm.json_prompt.assert_called_once()
        self.assertEqual([call.args[1] for call in processor.call_args_list], ["Sheep", "Bird"])

    def test_appearance_json_prompt_retries_once_after_malformed_response(self):
        llm = Mock()
        llm.json_prompt.side_effect = [json.JSONDecodeError("bad JSON", "[", 1), []]
        progress = Mock()
        ns = load_functions({"_appearance_json_prompt"}, {
            "llm": llm,
            "json": json,
            "log": Mock(),
        })

        result = ns["_appearance_json_prompt"]("same request", "extraction", progress)

        self.assertEqual(result, [])
        self.assertEqual(llm.json_prompt.call_count, 2)
        self.assertEqual(llm.json_prompt.call_args_list[0].args, ("same request",))
        self.assertTrue(llm.json_prompt.call_args_list[0].kwargs["force"])
        self.assertEqual(llm.json_prompt.call_args_list[0].kwargs["response_schema"]["type"], "array")
        self.assertEqual(llm.json_prompt.call_args_list[1].args, ("same request",))
        self.assertTrue(llm.json_prompt.call_args_list[1].kwargs["force"])
        self.assertEqual(llm.json_prompt.call_args_list[1].kwargs["response_schema"]["type"], "array")
        progress.assert_called_once_with(0, "Retrying extraction after invalid JSON")

    def test_appearance_json_prompt_reports_second_malformed_response(self):
        error = json.JSONDecodeError("bad JSON", "[", 1)
        llm = Mock()
        llm.json_prompt.side_effect = [error, error]
        ns = load_functions({"_appearance_json_prompt"}, {
            "llm": llm,
            "json": json,
            "log": Mock(),
        })

        with self.assertRaises(json.JSONDecodeError):
            ns["_appearance_json_prompt"]("same request", "review")
        self.assertEqual(llm.json_prompt.call_count, 2)

    def test_bulk_processes_every_character_except_narrator_and_reports_progress(self):
        catalog = {"Narrator": {"name": "Narrator"}, "Tip": {"name": "Tip"},
                   "Jack": {"name": "Jack Pumpkinhead"}}
        def extract(chapter, tag, progress):
            progress(50, "Reviewing evidence")
            return [{"phrase": 4}] if tag == "Tip" else []
        processor = Mock(side_effect=extract)
        progress = Mock()
        ns = load_functions({"extract_all_description_timelines"}, {
            "get_book_catalog": lambda chapter: catalog,
            "extract_description_timeline": processor,
            "log": Mock(),
        })
        result = ns["extract_all_description_timelines"](SimpleNamespace(bookdir="Fables"), progress=progress)
        self.assertEqual([call.args[1] for call in processor.call_args_list], ["Tip", "Jack"])
        self.assertEqual(result, {"characters": 2, "changes": 1, "failures": []})
        percentages = [call.args[0] for call in progress.call_args_list]
        self.assertEqual(percentages, sorted(percentages))
        self.assertEqual(percentages[-1], 100)

    def test_bulk_retains_successes_and_reports_failed_characters(self):
        catalog = {"Tip": {"name": "Tip"}, "Jack": {"name": "Jack Pumpkinhead"}}
        processor = Mock(side_effect=[RuntimeError("Model unavailable"), [{"phrase": 4}]])
        ns = load_functions({"extract_all_description_timelines"}, {
            "get_book_catalog": lambda chapter: catalog,
            "extract_description_timeline": processor,
            "log": Mock(),
        })
        result = ns["extract_all_description_timelines"](SimpleNamespace(bookdir="Fables"))
        self.assertEqual(processor.call_count, 2)
        self.assertEqual(result["characters"], 1)
        self.assertEqual(result["changes"], 1)
        self.assertEqual(result["failures"], ["Tip: Model unavailable"])

    def test_model_results_preserve_book_edits_made_during_processing(self):
        catalog = {"Tip": {"tag": "Tip", "name": "Tip", "description": "Red shirt",
                           "description_timeline": []}}
        event = {"phrase": 4, "description": "Blue shirt", "evidence": "Tip put on a blue shirt."}
        def prompt(text, force=False, response_schema=None):
            catalog["Tip"]["description"] = "User's updated book description"
            catalog["Tip"]["voices"] = [{"id": "new-voice"}]
            return [event]
        def save(chapter, tag, changes):
            catalog[tag].update(changes["attributes"])
        ns = load_functions({"_appearance_json_prompt", "_extract_chapter_description_timeline", "character_description_at",
                             "_appearance_description"}, {
            "get_book_character": lambda chapter, tag: deepcopy(catalog[tag]),
            "update_book_character": save,
            "llm": SimpleNamespace(json_prompt=Mock(side_effect=prompt)),
            "json": json, "textwrap": textwrap,
        })
        chapter = SimpleNamespace(number=3, get_xml=lambda: BeautifulSoup(
            '<chapter><phrase index="4">Tip put on a blue shirt.</phrase></chapter>', 'xml'))
        result = ns["_extract_chapter_description_timeline"](chapter, deepcopy(catalog["Tip"]), 60)
        self.assertEqual(catalog["Tip"]["description"], "User's updated book description")
        self.assertEqual(catalog["Tip"]["voices"], [{"id": "new-voice"}])
        self.assertEqual(catalog["Tip"]["description_timeline"], result)
        self.assertEqual(result[0]["description"], "Blue shirt")
        self.assertEqual(catalog["Tip"]["description_timeline_scanned"], [3])
