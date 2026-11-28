from doc_extractor.prompt import parse_json


def test_parse_plain_json():
    assert parse_json('{"total": "5"}') == {"total": "5"}


def test_parse_fenced_json_with_chatter():
    assert parse_json('Sure!\n```json\n{"total": "5", "items": []}\n```\nDone') == {"total": "5", "items": []}


def test_parse_invalid():
    assert parse_json("no json here") is None
    assert parse_json('{"total": ') is None
    assert parse_json("[1, 2]") is None
