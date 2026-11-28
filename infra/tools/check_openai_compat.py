#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["openai>=1.50"]
# ///
"""Check that the gateway speaks the OpenAI API, using the official `openai` SDK.

    GATEWAY_API_KEY=... infra/tools/check_openai_compat.py [--base-url http://localhost:8088/v1]

Covers what clients rely on: model listing, chat completions, SSE streaming, structured
outputs (`response_format: json_schema`), legacy completions and API-key rejection.
`/v1/extract` is the product endpoint and is not part of the OpenAI surface.
"""
import argparse
import json
import os
import sys

from openai import AuthenticationError, OpenAI


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8088/v1")
    a = ap.parse_args()
    c = OpenAI(base_url=a.base_url, api_key=os.environ["GATEWAY_API_KEY"])
    checks = []

    m = c.models.list().data[0].id
    checks.append(("models.list", bool(m), m))
    r = c.chat.completions.create(model=m, messages=[{"role": "user", "content": "Say hi"}], max_tokens=5)
    checks.append(("chat.completions", bool(r.choices[0].message.content) and r.usage.total_tokens > 0,
                   repr(r.choices[0].message.content)))
    s = c.chat.completions.create(model=m, messages=[{"role": "user", "content": "Count to 5"}], max_tokens=12,
                                  stream=True)
    streamed = "".join(ch.choices[0].delta.content or "" for ch in s if ch.choices)
    checks.append(("chat.completions stream (SSE)", bool(streamed), repr(streamed)))
    schema = {"type": "object", "properties": {"invoice_no": {"type": "string"}}, "required": ["invoice_no"]}
    r = c.chat.completions.create(
        model=m, messages=[{"role": "user", "content": "Invoice no 42, total $ 9,00"}], max_tokens=60,
        response_format={"type": "json_schema", "json_schema": {"name": "inv", "schema": schema}})
    content = r.choices[0].message.content
    checks.append(("structured outputs (json_schema)", "invoice_no" in json.loads(content), content))
    t = c.completions.create(model=m, prompt="1, 2, 3,", max_tokens=4).choices[0].text
    checks.append(("completions", bool(t), repr(t)))
    try:
        OpenAI(base_url=a.base_url, api_key="wrong").models.list()
        checks.append(("wrong API key rejected", False, "accepted"))
    except AuthenticationError as e:
        checks.append(("wrong API key rejected", e.status_code == 401, str(e.status_code)))

    for name, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name:34} {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
