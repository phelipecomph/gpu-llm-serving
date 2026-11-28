"""HTTP service: POST /v1/extract turns OCR words into validated invoice JSON."""

import logging
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import ValidationError

from . import metrics as m
from .preprocess import PREPROCESSORS
from .prompt import SYSTEMS, parse_json, user_content
from .schema import GUIDED_JSON_SCHEMA, ExtractRequest, ExtractResponse, Invoice

log = logging.getLogger("doc_extractor")


class Settings:
    def __init__(self) -> None:
        self.llm_base_url = os.environ.get("LLM_BASE_URL", "http://vllm:8000/v1")
        self.llm_model = os.environ.get("LLM_MODEL", "")  # empty: discover from /v1/models
        self.preprocess = os.environ.get("PREPROCESS", "layout")
        self.guided = os.environ.get("GUIDED_DECODING", "true").lower() == "true"
        self.max_tokens = int(os.environ.get("MAX_TOKENS", "2048"))
        self.timeout_s = float(os.environ.get("LLM_TIMEOUT_S", "120"))
        # text: OCR words only; image: page image only (VLM); image+text: both.
        self.input_mode = os.environ.get("INPUT_MODE", "text")
        if self.input_mode not in SYSTEMS:
            raise ValueError(f"INPUT_MODE must be one of {list(SYSTEMS)}")
        if self.preprocess not in PREPROCESSORS:
            raise ValueError(f"PREPROCESS must be one of {list(PREPROCESSORS)}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = Settings()
    app.state.settings = s
    app.state.client = httpx.AsyncClient(base_url=s.llm_base_url, timeout=s.timeout_s)
    yield
    await app.state.client.aclose()


app = FastAPI(title="doc-extractor", lifespan=lifespan)


async def _model(app: FastAPI) -> str:
    s: Settings = app.state.settings
    if not s.llm_model:
        r = await app.state.client.get("/models")
        r.raise_for_status()
        s.llm_model = r.json()["data"][0]["id"]
        m.PIPELINE.info(
            {
                "model": s.llm_model,
                "preprocess": s.preprocess,
                "guided": str(s.guided).lower(),
                "input": s.input_mode,
            }
        )
    return s.llm_model


def _blank_to_none(v):
    """Guided decoding tends to emit "" for absent fields; the contract is null."""
    if isinstance(v, dict):
        return {k: _blank_to_none(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_blank_to_none(x) for x in v]
    if isinstance(v, str) and not v.strip():
        return None
    return v


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    # Ready only when the model server answers: the app is useless without it.
    try:
        return {"model": await _model(app)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"llm not ready: {type(e).__name__}") from e


@app.get("/metrics")
async def prom_metrics():
    return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/v1/extract", response_model=ExtractResponse)
async def extract(req: ExtractRequest) -> ExtractResponse:
    s: Settings = app.state.settings
    t0 = time.perf_counter()
    mode = s.input_mode
    text = None
    if mode != "image":
        if req.text is not None:
            text = req.text
        elif req.words is not None:
            text = PREPROCESSORS[s.preprocess](req.words)
        else:
            raise HTTPException(422, "provide `words` or `text`")
        m.INPUT_CHARS.observe(len(text))
    if mode != "text" and not req.image:
        raise HTTPException(422, f"input mode {mode} needs `image`")
    t1 = time.perf_counter()

    body = {
        "model": await _model(app),
        "temperature": 0,
        "max_tokens": s.max_tokens,
        "messages": [
            {"role": "system", "content": SYSTEMS[mode]},
            {"role": "user", "content": user_content(mode, text, req.image)},
        ],
    }
    if s.guided:
        # vLLM structured outputs: decoding is constrained to the JSON schema.
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "invoice", "schema": GUIDED_JSON_SCHEMA},
        }
    pipeline = {
        "model": body["model"],
        "preprocess": s.preprocess if mode != "image" else "none",
        "guided": str(s.guided).lower(),
        "input": mode,
    }
    try:
        r = await app.state.client.post("/chat/completions", json=body)
        r.raise_for_status()
    except httpx.HTTPError as e:
        m.REQUESTS.labels("llm_error").inc()
        raise HTTPException(502, f"llm error: {type(e).__name__}") from e
    t2 = time.perf_counter()

    data = r.json()
    usage = {k: v for k, v in data.get("usage", {}).items() if isinstance(v, int)}
    m.TOKENS.labels("prompt").inc(usage.get("prompt_tokens", 0))
    m.TOKENS.labels("completion").inc(usage.get("completion_tokens", 0))
    timings = {"preprocess_ms": (t1 - t0) * 1e3, "llm_ms": (t2 - t1) * 1e3, "total_ms": (t2 - t0) * 1e3}
    m.DURATION.labels("preprocess").observe(t1 - t0)
    m.DURATION.labels("llm").observe(t2 - t1)
    m.DURATION.labels("total").observe(t2 - t0)

    choice = data["choices"][0]
    raw = parse_json(choice["message"]["content"] or "")
    if raw is None:
        # Distinguish a cut-off generation (token budget) from a malformed one.
        outcome = "truncated" if choice.get("finish_reason") == "length" else "invalid_json"
        m.REQUESTS.labels(outcome).inc()
        return ExtractResponse(
            document_id=req.document_id,
            fields=None,
            valid_json=False,
            schema_valid=False,
            error=outcome,
            usage=usage,
            timings_ms=timings,
            pipeline=pipeline,
        )
    try:
        invoice = Invoice.model_validate(_blank_to_none(raw))
    except ValidationError as e:
        m.REQUESTS.labels("schema_error").inc()
        return ExtractResponse(
            document_id=req.document_id,
            fields=None,
            valid_json=True,
            schema_valid=False,
            error=f"schema_error: {e.error_count()} errors",
            usage=usage,
            timings_ms=timings,
            pipeline=pipeline,
        )

    if (
        not invoice.items
        and not any(invoice.header.model_dump().values())
        and not any(invoice.summary.model_dump().values())
    ):
        # Valid against the schema (every field is optional) but says nothing: guided decoding
        # lets a model close the object at once. Counted apart so a dashboard sees it.
        m.REQUESTS.labels("empty").inc()
        return ExtractResponse(
            document_id=req.document_id,
            fields=invoice,
            valid_json=True,
            schema_valid=True,
            error="empty",
            usage=usage,
            timings_ms=timings,
            pipeline=pipeline,
        )
    m.REQUESTS.labels("ok").inc()
    m.ITEMS.observe(len(invoice.items))
    for f in ("invoice_no", "invoice_date", "seller_name", "client_name"):
        if getattr(invoice.header, f) is None:
            m.NULL_FIELDS.labels(f).inc()
    if invoice.summary.total_gross_worth is None:
        m.NULL_FIELDS.labels("total_gross_worth").inc()
    return ExtractResponse(
        document_id=req.document_id,
        fields=invoice,
        valid_json=True,
        schema_valid=True,
        usage=usage,
        timings_ms=timings,
        pipeline=pipeline,
    )
