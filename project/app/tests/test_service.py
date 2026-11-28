import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

BASE = "http://llm.test/v1"
DOC = {
    "document_id": "d1",
    "words": [
        {
            "text": "TOTAL",
            "quad": {"x1": 0, "y1": 0, "x2": 50, "y2": 0, "x3": 50, "y3": 10, "x4": 0, "y4": 10},
        },
        {
            "text": "9.000",
            "quad": {"x1": 200, "y1": 0, "x2": 240, "y2": 0, "x3": 240, "y3": 10, "x4": 200, "y4": 10},
        },
    ],
}


def completion(content):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
        },
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", BASE)
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("PREPROCESS", "layout")
    monkeypatch.setenv("GUIDED_DECODING", "true")
    from doc_extractor.service import app

    with TestClient(app) as c:
        yield c


@respx.mock
def test_extract_ok_and_guided_request(client):
    route = respx.post(f"{BASE}/chat/completions").mock(
        return_value=completion(
            '{"header": {"invoice_no": "42"}, "items": [], "summary": {"total_gross_worth": "$ 9,00"}}'
        )
    )
    r = client.post("/v1/extract", json=DOC)
    assert r.status_code == 200
    body = r.json()
    assert body["schema_valid"] and body["fields"]["summary"]["total_gross_worth"] == "$ 9,00"
    sent = json.loads(route.calls[0].request.content)
    assert sent["response_format"]["type"] == "json_schema"
    schema = sent["response_format"]["json_schema"]["schema"]
    assert schema["required"] == ["header", "items", "summary"]  # `{}` must not be a valid answer
    assert "TOTAL | 9.000" in sent["messages"][1]["content"]
    assert body["pipeline"] == {
        "model": "test-model",
        "preprocess": "layout",
        "guided": "true",
        "input": "text",
    }


@respx.mock
def test_extract_invalid_json(client):
    respx.post(f"{BASE}/chat/completions").mock(return_value=completion("I cannot read this"))
    body = client.post("/v1/extract", json=DOC).json()
    assert body["valid_json"] is False and body["error"] == "invalid_json"


@respx.mock
def test_extract_schema_error(client):
    respx.post(f"{BASE}/chat/completions").mock(return_value=completion('{"items": "none", "header": 5}'))
    body = client.post("/v1/extract", json=DOC).json()
    assert body["valid_json"] is True and body["schema_valid"] is False


@respx.mock
def test_llm_down_is_502(client):
    respx.post(f"{BASE}/chat/completions").mock(side_effect=httpx.ConnectError("boom"))
    assert client.post("/v1/extract", json=DOC).status_code == 502


def test_metrics_exposed(client):
    text = client.get("/metrics").text
    assert "extract_requests_total" in text and "extract_duration_seconds" in text


def test_requires_input(client):
    assert client.post("/v1/extract", json={"document_id": "x"}).status_code == 422


@respx.mock
def test_blank_strings_become_null(client):
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=completion('{"header": {"invoice_no": "", "iban": " "}, "items": [], "summary": {}}')
    )
    body = client.post("/v1/extract", json=DOC).json()
    assert body["fields"]["header"]["invoice_no"] is None and body["fields"]["header"]["iban"] is None


@respx.mock
def test_truncated_generation_is_reported(client):
    resp = httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": '{"header": {"invoice_no": "4'}, "finish_reason": "length"}],
            "usage": {},
        },
    )
    respx.post(f"{BASE}/chat/completions").mock(return_value=resp)
    body = client.post("/v1/extract", json=DOC).json()
    assert body["error"] == "truncated" and body["valid_json"] is False


@pytest.fixture
def vision_client(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", BASE)
    monkeypatch.setenv("LLM_MODEL", "test-vlm")
    monkeypatch.setenv("PREPROCESS", "columns")
    monkeypatch.setenv("INPUT_MODE", "image+text")
    from doc_extractor.service import app

    with TestClient(app) as c:
        yield c


@respx.mock
def test_image_plus_text_sends_image_part(vision_client):
    route = respx.post(f"{BASE}/chat/completions").mock(return_value=completion('{"header": {}}'))
    r = vision_client.post("/v1/extract", json={**DOC, "image": "/9j/4AAQ"})
    assert r.status_code == 200
    content = json.loads(route.calls[0].request.content)["messages"][1]["content"]
    assert content[0]["image_url"]["url"] == "data:image/jpeg;base64,/9j/4AAQ"
    assert "TOTAL | 9.000" in content[1]["text"]
    assert r.json()["pipeline"]["input"] == "image+text"


def test_image_mode_requires_image(vision_client):
    assert vision_client.post("/v1/extract", json=DOC).status_code == 422


@respx.mock
def test_empty_object_is_flagged(client):
    respx.post(f"{BASE}/chat/completions").mock(return_value=completion("{}"))
    body = client.post("/v1/extract", json=DOC).json()
    assert body["schema_valid"] and body["error"] == "empty"
