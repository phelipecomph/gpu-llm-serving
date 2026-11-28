#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["rapidocr-onnxruntime>=1.3", "pyarrow>=17", "pillow>=10"]
# ///
"""Build the evaluation set: invoice images -> OCR words (+quads) -> JSONL.

Source: katanaml-org/invoices-donut-data-v1 (MIT): 501 rendered invoices with
ground-truth JSON. OCR runs once here (RapidOCR, ONNX on CPU) and is cached, so
serving experiments measure the LLM stage, not OCR. In production OCR is an
upstream service; its real errors (merged words, I/l confusions) stay in the
data on purpose.

    project/data/prepare_invoices.py [--workers 6]
"""
import argparse
import io
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data" / "invoices" / "data"
OUT = ROOT / "data" / "invoices" / "ocr.jsonl"
SCALE = 0.5

_ocr = None


def _work(args):
    split, idx, img_bytes, gt = args
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        # Few threads per worker, many workers: avoids oversubscribing the CPU.
        _ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    from PIL import Image
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    # Pages are rendered at ~300 dpi (2481x3508); half resolution keeps the
    # text legible to the detector and cuts OCR time several-fold.
    img = img.resize((round(img.width * SCALE), round(img.height * SCALE)), Image.LANCZOS)
    res, _ = _ocr(img)
    words = []
    for box, text, conf in res or []:
        (x1, y1), (x2, y2), (x3, y3), (x4, y4) = box
        words.append({"text": text, "conf": round(float(conf), 3),
                      "quad": {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "x3": x3, "y3": y3, "x4": x4, "y4": y4}})
    return {"document_id": f"inv-{split}-{idx:03d}", "split": split, "width": img.width, "height": img.height,
            "words": words, "gt": json.loads(gt)["gt_parse"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    jobs = []
    for f in sorted(SRC.glob("*.parquet")):
        split = f.name.split("-")[0]
        for i, r in enumerate(pq.read_table(f).to_pylist()):
            jobs.append((split, i, r["image"]["bytes"], r["ground_truth"]))
    with ProcessPoolExecutor(a.workers) as ex, OUT.open("w") as out:
        for n, doc in enumerate(ex.map(_work, jobs, chunksize=4), 1):
            out.write(json.dumps(doc) + "\n")
            if n % 50 == 0:
                print(f"{n}/{len(jobs)}", flush=True)
    print(f"wrote {OUT} ({len(jobs)} documents)")


if __name__ == "__main__":
    main()
