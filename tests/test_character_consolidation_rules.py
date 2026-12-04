from artifact_editor.characters.consolidation import merge_character_data


def test_consolidation_keeps_book_uuid_fills_missing_and_reports_conflicts():
    book = {"id": "book-id", "tag": "Ada", "chapter_id": None,
            "description": "Book description", "age": "", "aliases": ["A"],
            "reference_asset_id": "asset-1",
            "description_timeline": [{"chapter": 2, "phrase": 4, "description": "coat", "evidence": "x"}]}
    chapter = {"id": "chapter-id", "tag": "Ada", "chapter_id": "chapter-2",
               "chapter_number": 2, "description": "Chapter description", "age": "old",
               "alias": ["A", "Countess"], "reference_asset_id": "asset-2",
               "description_timeline": [{"chapter": 2, "phrase": 4, "description": "dress", "evidence": "y"}],
               "description_timeline_scanned": [1, 2]}

    merged, conflicts = merge_character_data([chapter, book])

    assert merged["id"] == "book-id"
    assert merged["age"] == "old"
    assert merged["aliases"] == ["A", "Countess"]
    assert conflicts["description"] == ["Book description", "Chapter description"]
    assert conflicts["reference_asset_id"] == ["asset-1", "asset-2"]
    assert conflicts["description_timeline.(2, 4)"][1]["description"] == "dress"
    assert merged["description_timeline_scanned"] == [1, 2]
    assert chapter["aliases"] if "aliases" in chapter else chapter["alias"] == ["A", "Countess"]


def test_chapter_survivor_is_independent_of_input_order():
    rows = [
        {"id": "later", "chapter_id": "c4", "chapter_number": 4, "tag": "Mombi"},
        {"id": "earlier", "chapter_id": "c2", "chapter_number": 2, "tag": "Mombi"},
    ]
    assert merge_character_data(rows)[0]["id"] == "earlier"
    assert merge_character_data(rows[::-1])[0]["id"] == "earlier"
