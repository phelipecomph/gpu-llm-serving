# project/ — the product: invoice field extraction

What the platform serves. A document-processing service turns OCR output of an
invoice into validated JSON, using an LLM hosted on vLLM. Everything that
defines *the project* lives here: which model, which pipeline, which data,
and how quality is measured.

```
project/
  model/<name>/       Kustomize Components: one per model choice (vLLM config + model id)
  pipeline/<name>/    Kustomize Components: pipeline knobs (preprocessing, guided decoding)
  app/                doc-extractor service (FastAPI): OCR words -> text -> LLM -> JSON
  deploy/             app manifests + overlays that compose platform + model + pipeline
  data/               dataset preparation (download + OCR, cached under data/)
  eval/               offline evaluation against ground truth (EMS/ESS/SSS/DES)
```

## Pipeline

```
invoice image ──OCR──▶ words + boxes ──preprocess──▶ text ──LLM (vLLM)──▶ JSON ──validate──▶ fields
               (RapidOCR,           (raw | layout)          (guided by         (pydantic
                cached)                                      JSON schema)       schema)
```

- **OCR** runs once in `data/prepare_invoices.py` (RapidOCR, ONNX on CPU) and is cached, so
  serving experiments measure the LLM stage. Its real errors stay in the data on purpose
  (glued words like `9879ElizabethCommon`, `Rl` for `RI`).
- **Preprocessing** (`app/src/doc_extractor/preprocess.py`): `raw` is a flat token stream in
  reading order; `layout` rebuilds visual lines from the word boxes and marks column gaps with
  ` | ` so an item and its amounts stay on one line; `columns` additionally emits side-by-side
  blocks (the Seller | Client header) column by column, because row-wise text interleaves the
  two parties and the model mixes them up.
- **Decoding**: with `GUIDED_DECODING=true` the request carries the JSON schema and vLLM
  constrains generation to it (structured outputs); otherwise JSON is parsed from free text.
- **Validation**: pydantic schema; blank strings are normalized to null.

The service exports online quality proxies (no ground truth in production): valid-output
rate, null-field rates, items per document, tokens per document, latency per stage.

## Data

[katanaml-org/invoices-donut-data-v1](https://huggingface.co/datasets/katanaml-org/invoices-donut-data-v1)
(MIT): 501 rendered invoices with ground-truth JSON. A few source labels are malformed (flat
layout, missing blocks, a tax id where the client should be) and are excluded, not guessed.
`make project-data` downloads and OCRs everything into `data/` (gitignored).

## Quality metrics — one family per field kind

| Score | Fields | Metric | Why |
|---|---|---|---|
| **EMS** — Exact Match Score | invoice no., date, tax ids, IBAN, quantities, prices, VAT, totals | character-exact match (whitespace ignored) | a wrong digit is a wrong invoice |
| **ESS** — Entity Similarity Score | seller/client name, seller/client address | normalized Levenshtein similarity | near-closed values; an OCR slip should cost a little, not everything |
| **SSS** — Semantic Similarity Score | item descriptions (free text) | cosine similarity of `BAAI/bge-small-en-v1.5` embeddings | wording may differ legitimately (re-joined wrapped lines); meaning must not |
| **DES** — Document Extraction Score | all | `0.60·EMS + 0.25·ESS + 0.15·SSS` | exact fields drive money and matching downstream, so they weigh most |

Every ground-truth field counts; a missing prediction scores 0. Predicted items are aligned to
ground-truth items by description similarity; unmatched items score 0 on all their fields.
Implementation and tests: `eval/scoring.py`, `eval/tests/`.

## Run

```bash
make project-data     # once: dataset + OCR
make project-build    # tests (local + in the image), build, push to the local registry
make project-deploy   # platform + app with the production model/pipeline
make smoke            # one extraction through the gateway
GATEWAY_API_KEY=... project/eval/run_eval.py --out /tmp/eval.json   # full offline evaluation
```

Production choice (`deploy/overlays/local`): **Qwen2.5-3B-Instruct-AWQ**, `columns` preprocessing,
guided decoding. The experiments in `experiments/project/` are what justify (or overturn) it.
