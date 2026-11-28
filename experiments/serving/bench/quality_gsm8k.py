#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "pyarrow>=17"]
# ///
"""Quick quality check for the quantization comparison: GSM8K exact match.

Greedy decoding, same prompt and sample for every model, answer = last number
in the completion. Not a leaderboard number: a same-conditions A/B signal.

    experiments/serving/bench/quality_gsm8k.py --model qwen2.5-1.5b-instruct --n 250 --out out.json
"""
import argparse
import asyncio
import json
import os
import re

import httpx
import pyarrow.parquet as pq

PROMPT = ("Solve the following math problem step by step. "
          "End your reply with a final line of the form 'Answer: <number>'.\n\n{q}")
NUM = re.compile(r"-?\d[\d,]*\.?\d*")


def last_number(text):
    m = re.search(r"Answer:\s*\$?(-?[\d,]*\.?\d+)", text)
    s = m.group(1) if m else (NUM.findall(text) or [""])[-1]
    s = s.replace(",", "").rstrip(".")
    try:
        return float(s)
    except ValueError:
        return None


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8088")
    ap.add_argument("--model", required=True)
    ap.add_argument("--n", type=int, default=250)
    ap.add_argument("--concurrency", type=int, default=32)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    t = pq.read_table("data/gsm8k/main/test-00000-of-00001.parquet").to_pylist()[: a.n]
    sem = asyncio.Semaphore(a.concurrency)
    headers = {"Authorization": f"Bearer {os.environ['GATEWAY_API_KEY']}"}

    async with httpx.AsyncClient(base_url=a.base_url, headers=headers, timeout=180) as c:
        async def one(i, row):
            gold = float(row["answer"].split("####")[-1].strip().replace(",", ""))
            async with sem:
                r = await c.post("/v1/chat/completions", json={
                    "model": a.model, "temperature": 0, "max_tokens": 512, "seed": 0,
                    "messages": [{"role": "user", "content": PROMPT.format(q=row["question"])}]})
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"]
            pred = last_number(text)
            return {"i": i, "gold": gold, "pred": pred, "correct": pred is not None and abs(pred - gold) < 1e-6}

        res = await asyncio.gather(*(one(i, row) for i, row in enumerate(t)))

    acc = sum(r["correct"] for r in res) / len(res)
    out = {"model": a.model, "n": len(res), "accuracy": round(acc, 4), "items": res}
    json.dump(out, open(a.out, "w"), indent=1)
    print(f"{a.model}: GSM8K exact match {acc:.1%} on {len(res)} questions")


if __name__ == "__main__":
    asyncio.run(main())
