#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27"]
# ///
"""Kill the vLLM pod under steady load and measure what users see.

N closed-loop workers send streaming chat completions through the gateway.
At --kill-at seconds the vLLM pod is deleted (graceful: normal SIGTERM path
with preStop + drain; force: --grace-period=0, i.e. a crash). Every request
is logged; the summary reports failed requests, the client-visible outage
window and the pod's time back to Ready.

    experiments/serving/bench/resilience.py --out experiments/serving/results/resilience/graceful --kill-mode graceful
"""

import argparse
import asyncio
import csv
import json
import os
import random
import subprocess
import time
from pathlib import Path

import httpx

KUBECTL = ["kubectl", "--kubeconfig", os.environ.get("KUBECONFIG", "/etc/rancher/k3s/k3s.yaml"),
           "-n", "llm-serving"]


def load_prompts(path, n=500, seed=0):
    data = json.load(open(path))
    rnd = random.Random(seed)
    rnd.shuffle(data)
    out = []
    for conv in data:
        turns = conv.get("conversations") or []
        if turns and turns[0].get("from") == "human" and 20 < len(turns[0]["value"]) < 2000:
            out.append(turns[0]["value"])
        if len(out) >= n:
            break
    return out


def vllm_pod():
    r = subprocess.run(KUBECTL + ["get", "pod", "-l", "app.kubernetes.io/name=vllm",
                                  "-o", "jsonpath={.items[*].metadata.name}"],
                       capture_output=True, text=True, check=True)
    return r.stdout.split()


def ready_pods():
    r = subprocess.run(KUBECTL + ["get", "pod", "-l", "app.kubernetes.io/name=vllm", "-o",
                                  "jsonpath={range .items[*]}{.metadata.name} "
                                  "{.status.conditions[?(@.type=='Ready')].status} "
                                  "{.metadata.deletionTimestamp}{'\\n'}{end}"],
                       capture_output=True, text=True)
    pods = []
    for line in r.stdout.strip().splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "True" and len(parts) == 2:
            pods.append(parts[0])
    return pods


async def worker(wid, client, args, prompts, t0, rows, stop):
    rnd = random.Random(wid)
    while not stop.is_set():
        prompt = rnd.choice(prompts)
        body = {"model": args.model, "stream": True, "max_tokens": args.max_tokens,
                "messages": [{"role": "user", "content": prompt}]}
        rec = {"worker": wid, "t_start": time.time() - t0, "t_first_token": "", "t_end": "",
               "status": "", "error": "", "out_chunks": 0}
        try:
            async with client.stream("POST", "/v1/chat/completions", json=body) as r:
                rec["status"] = r.status_code
                if r.status_code != 200:
                    await r.aread()
                    rec["error"] = f"http_{r.status_code}"
                else:
                    finished = False
                    async for line in r.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        if line == "data: [DONE]":
                            finished = True
                            break
                        if rec["t_first_token"] == "":
                            rec["t_first_token"] = time.time() - t0
                        rec["out_chunks"] += 1
                    if not finished:
                        rec["error"] = "stream_truncated"
        except Exception as e:  # connection reset, timeout, protocol error
            rec["error"] = type(e).__name__
        rec["t_end"] = time.time() - t0
        rec["ok"] = rec["error"] == ""
        rows.append(rec)
        if not rec["ok"]:
            await asyncio.sleep(args.retry_backoff)   # client-side backoff, like a real SDK


async def watch_ready(t0, events, stop):
    seen = None
    while not stop.is_set():
        pods = await asyncio.to_thread(ready_pods)
        state = ",".join(sorted(pods))
        if state != seen:
            events.append({"t": time.time() - t0, "event": "ready_pods", "value": state})
            seen = state
        await asyncio.sleep(1)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8088")
    ap.add_argument("--model", default="qwen2.5-3b-instruct")
    ap.add_argument("--dataset", default="data/ShareGPT_V3_unfiltered_cleaned_split.json")
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--duration", type=float, default=240)
    ap.add_argument("--kill-at", type=float, default=60)
    ap.add_argument("--kill-mode", choices=["graceful", "force"], default="graceful")
    ap.add_argument("--retry-backoff", type=float, default=0.5)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    api_key = os.environ["GATEWAY_API_KEY"]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    prompts = load_prompts(args.dataset)

    rows, events = [], []
    stop = asyncio.Event()
    limits = httpx.Limits(max_connections=args.concurrency * 2)
    timeout = httpx.Timeout(120.0, connect=5.0)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=timeout, limits=limits,
                                 headers={"Authorization": f"Bearer {api_key}"}) as client:
        t0 = time.time()
        tasks = [asyncio.create_task(worker(i, client, args, prompts, t0, rows, stop))
                 for i in range(args.concurrency)]
        tasks.append(asyncio.create_task(watch_ready(t0, events, stop)))

        await asyncio.sleep(args.kill_at)
        victim = vllm_pod()[0]
        cmd = KUBECTL + ["delete", "pod", victim, "--wait=false"]
        if args.kill_mode == "force":
            cmd += ["--grace-period=0", "--force"]
        events.append({"t": time.time() - t0, "event": "kill", "value": f"{args.kill_mode} {victim}"})
        subprocess.run(cmd, capture_output=True, check=True)

        await asyncio.sleep(max(0, args.duration - (time.time() - t0)))
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)

    rows.sort(key=lambda r: r["t_start"])
    fields = ["worker", "t_start", "t_first_token", "t_end", "status", "ok", "error", "out_chunks"]
    with open(out / "requests.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    with open(out / "events.json", "w") as f:
        json.dump(events, f, indent=1)

    kill_t = next(e["t"] for e in events if e["event"] == "kill")
    failed = [r for r in rows if not r["ok"]]
    after = [r for r in rows if r["t_end"] >= kill_t]
    first_fail = min((r["t_end"] for r in failed), default=None)
    # Anchor on when the last failing request *started*: a request sent just after the
    # kill can hang until the gateway timeout and must not stretch the outage window.
    last_fail = max((r["t_start"] for r in failed), default=None)
    restored = min((r["t_end"] for r in rows if r["ok"] and last_fail is not None
                    and r["t_start"] > last_fail), default=None)
    back_ready = [e["t"] for e in events if e["event"] == "ready_pods" and e["value"]
                  and e["t"] > kill_t]
    errors = {}
    for r in failed:
        errors[r["error"]] = errors.get(r["error"], 0) + 1
    inflight_at_kill = [r for r in rows if r["t_start"] < kill_t < r["t_end"]]
    summary = {
        "kill_mode": args.kill_mode,
        "concurrency": args.concurrency,
        "kill_at_s": round(kill_t, 2),
        "requests_total": len(rows),
        "requests_ok": len(rows) - len(failed),
        "requests_failed": len(failed),  # attempts: clients retry every 0.5 s while down
        "failed_by_error": errors,
        "inflight_at_kill": len(inflight_at_kill),
        "inflight_at_kill_failed": sum(1 for r in inflight_at_kill if not r["ok"]),
        "first_failure_s_after_kill": None if first_fail is None else round(first_fail - kill_t, 2),
        "last_failed_request_sent_s_after_kill": None if last_fail is None else round(last_fail - kill_t, 2),
        "traffic_restored_s_after_kill": None if restored is None else round(restored - kill_t, 2),
        "client_outage_s": None if restored is None else round(restored - first_fail, 2),
        "pod_ready_again_s_after_kill": None if not back_ready else round(back_ready[0] - kill_t, 2),
        "requests_after_kill": len(after),
    }
    with open(out / "summary.json", "w") as f:
        json.dump(summary, f, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
