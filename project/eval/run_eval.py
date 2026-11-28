#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "rapidfuzz>=3.9", "fastembed>=0.4"]
# ///
"""Offline quality evaluation of the deployed extraction pipeline.

Sends every invoice (cached OCR words, plus the page image with --with-image) through the gateway (`/v1/extract`, the same path a
client uses), scores the answers against ground truth and records client-side
latency and token usage.

    project/eval/run_eval.py --out results.json [--split all] [--concurrency 16] [--with-image]
"""
import argparse
import asyncio
import base64
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import invoices  # noqa: E402
import scoring  # noqa: E402


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else None


async def run(args):
    docs = invoices.load(args.split, args.limit)
    if args.with_image:
        for d in docs:
            d["image"] = base64.b64encode((invoices.IMAGES / f"{d['document_id']}.jpg").read_bytes()).decode()
    headers = {"Authorization": f"Bearer {os.environ['GATEWAY_API_KEY']}"}
    sem = asyncio.Semaphore(args.concurrency)
    results = []

    async with httpx.AsyncClient(base_url=args.base_url, headers=headers, timeout=300) as c:
        async def one(doc):
            async with sem:
                t = time.perf_counter()
                try:
                    req = {"document_id": doc["document_id"], "words": doc["words"]}
                    if "image" in doc:
                        req["image"] = doc["image"]
                    r = await c.post("/v1/extract", json=req)
                    body = r.json() if r.status_code == 200 else {"error": f"http_{r.status_code}"}
                except httpx.HTTPError as e:
                    body = {"error": type(e).__name__}
                dt = time.perf_counter() - t
            results.append({"doc": doc, "body": body, "latency_s": dt})

        t0 = time.time()
        await asyncio.gather(*(one(d) for d in docs))
        t1 = time.time()

    results.sort(key=lambda r: r["doc"]["document_id"])
    bodies = [r["body"] for r in results]
    quality, per_doc_scores = scoring.score_documents(
        [b.get("fields") for b in bodies], [r["doc"]["gt"] for r in results],
        [bool(b.get("valid_json")) for b in bodies], [bool(b.get("schema_valid")) for b in bodies])
    lat = [r["latency_s"] for r in results]
    ptok = [b.get("usage", {}).get("prompt_tokens", 0) for b in bodies]
    ctok = [b.get("usage", {}).get("completion_tokens", 0) for b in bodies]
    errors = {}
    for b in bodies:
        if b.get("error"):
            errors[b["error"]] = errors.get(b["error"], 0) + 1
    per_doc = [{"document_id": r["doc"]["document_id"], "latency_s": round(r["latency_s"], 3),
                "error": r["body"].get("error"), "scores": {k: sc[k] for k in ("EMS", "ESS", "SSS", "DES")},
                "pred": r["body"].get("fields"), "gt": r["doc"]["gt"]}
               for r, sc in zip(results, per_doc_scores, strict=True)]
    perf = {
        "wall_s": t1 - t0, "start_unix": t0, "end_unix": t1,
        "docs_per_s": len(docs) / (t1 - t0),
        "latency_p50_s": pct(lat, 0.5), "latency_p95_s": pct(lat, 0.95),
        "prompt_tokens_mean": statistics.mean(ptok), "completion_tokens_mean": statistics.mean(ctok),
        "errors": errors,
    }
    pipeline = next((r["body"].get("pipeline") for r in results if r["body"].get("pipeline")), {})
    return {"split": args.split, "concurrency": args.concurrency, "pipeline": pipeline,
            "quality": quality, "performance": perf, "documents": per_doc}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8088")
    ap.add_argument("--split", default="all", choices=["all", "train", "validation", "test"])
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--with-image", action="store_true", help="also send the page image (vision pipelines)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = asyncio.run(run(a))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1))
    q, p = out["quality"], out["performance"]
    print(f"pipeline={out['pipeline']} docs={q['documents']} json_valid={q['json_valid_rate']:.0%} "
          f"DES={q['DES']:.3f} EMS={q['EMS']:.3f} ESS={q['ESS']:.3f} SSS={q['SSS']:.3f} "
          f"p50={p['latency_p50_s']:.2f}s p95={p['latency_p95_s']:.2f}s errors={p['errors']}")


if __name__ == "__main__":
    main()
