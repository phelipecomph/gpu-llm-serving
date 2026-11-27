#!/usr/bin/env python3
"""Export a time window of serving + GPU metrics from Prometheus to CSV.

    prom_export.py --start <unix> --end <unix> --out results/x/timeline.csv [--step 5]
"""
import argparse
import csv
import json
import urllib.parse
import urllib.request

PROM = "http://localhost:30090"
NS = 'namespace="llm-serving"'
W = "[30s]"


def hq(qtl, m):
    return f"histogram_quantile({qtl}, sum by (le) (rate({m}_bucket{{{NS}}}{W})))"


SERIES = {
    "replicas_desired": f'sum(kube_deployment_spec_replicas{{{NS},deployment="vllm"}})',
    "replicas_ready": f'sum(kube_deployment_status_replicas_available{{{NS},deployment="vllm"}})',
    "hpa_desired": f'sum(kube_horizontalpodautoscaler_status_desired_replicas{{{NS}}})',
    "requests_waiting": f"sum(vllm:num_requests_waiting{{{NS}}})",
    "requests_running": f"sum(vllm:num_requests_running{{{NS}}})",
    "kv_cache_usage_max": f"max(vllm:kv_cache_usage_perc{{{NS}}})",
    "gen_tokens_per_s": f"sum(rate(vllm:generation_tokens_total{{{NS}}}{W}))",
    "requests_per_s": f"sum(rate(vllm:request_success_total{{{NS}}}{W}))",
    "ttft_p50_s": hq(0.5, "vllm:time_to_first_token_seconds"),
    "ttft_p95_s": hq(0.95, "vllm:time_to_first_token_seconds"),
    "itl_p95_s": hq(0.95, "vllm:inter_token_latency_seconds"),
    "gpu_util_pct": "avg(DCGM_FI_DEV_GPU_UTIL)",
    "gpu_mem_used_mib": "sum(DCGM_FI_DEV_FB_USED)",
    "gpu_power_w": "sum(DCGM_FI_DEV_POWER_USAGE)",
}


def query_range(expr, start, end, step):
    qs = urllib.parse.urlencode({"query": expr, "start": start, "end": end, "step": step})
    with urllib.request.urlopen(f"{PROM}/api/v1/query_range?{qs}") as r:
        res = json.load(r)["data"]["result"]
    return {float(t): float(v) for t, v in res[0]["values"]} if res else {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=float, required=True)
    ap.add_argument("--end", type=float, required=True)
    ap.add_argument("--step", type=float, default=5)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    data = {k: query_range(e, a.start, a.end, a.step) for k, e in SERIES.items()}
    ts = sorted({t for s in data.values() for t in s})
    with open(a.out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t_s", "unix_ts", *SERIES])
        for t in ts:
            w.writerow([round(t - a.start, 1), t, *[("" if t not in data[k] else round(data[k][t], 4)) for k in SERIES]])
    print(f"wrote {a.out} ({len(ts)} rows)")


if __name__ == "__main__":
    main()
