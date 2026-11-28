#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyarrow>=17", "pillow>=10"]
# ///
"""Export the invoice page images for the vision pipelines.

Same documents and ids as ocr.jsonl (inv-<split>-<idx>), at the same half
resolution the OCR ran on (1240x1754), JPEG q90 (~150-250 KB): small enough for
a JSON request through the gateway, sharp enough for 7 pt print.

    project/data/export_images.py   ->  data/invoices/images/<document_id>.jpg
"""
import io
from pathlib import Path

import pyarrow.parquet as pq
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "data" / "invoices" / "data"
OUT = ROOT / "data" / "invoices" / "images"
SCALE = 0.5


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in sorted(SRC.glob("*.parquet")):
        split = f.name.split("-")[0]
        for i, r in enumerate(pq.read_table(f, columns=["image"]).to_pylist()):
            img = Image.open(io.BytesIO(r["image"]["bytes"])).convert("RGB")
            img = img.resize((round(img.width * SCALE), round(img.height * SCALE)), Image.LANCZOS)
            img.save(OUT / f"inv-{split}-{i:03d}.jpg", quality=90)
            n += 1
    print(f"wrote {n} images to {OUT}")


if __name__ == "__main__":
    main()
