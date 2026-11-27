#!/usr/bin/env python3
"""Drop bulky per-request fields (generated text, per-token ITL lists) from a
`vllm bench serve --save-detailed` result, keeping summary metrics and lean
per-request arrays (ttft, input/output lengths, errors, start times)."""
import json
import sys

DROP = {"generated_texts", "itls"}

for path in sys.argv[1:]:
    with open(path) as f:
        d = json.load(f)
    if "errors" in d:
        d["errors"] = [e[:200] if e else "" for e in d["errors"]]
    for k in DROP:
        d.pop(k, None)
    with open(path, "w") as f:
        json.dump(d, f, separators=(",", ":"))
