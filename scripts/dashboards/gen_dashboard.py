#!/usr/bin/env python3
"""Generate the Grafana dashboard JSON for the vLLM serving stack.

Kept as code so panels stay consistent and reviewable; the generated JSON is
committed at deploy/k8s/monitoring/dashboards/vllm-serving.json and loaded by
the Grafana sidecar (ConfigMap labeled grafana_dashboard=1).

    python3 scripts/dashboards/gen_dashboard.py
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "deploy/k8s/monitoring/dashboards/vllm-serving.json"
DS = {"type": "prometheus", "uid": "${datasource}"}
SEL = 'model_name=~"$model"'
W = "[30s]"

_id = 0


def _next_id():
    global _id
    _id += 1
    return _id


def target(expr, legend, ref="A"):
    return {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref, "range": True}


def timeseries(title, targets, x, y, w=12, h=8, unit="short", desc="", stack=False, maxv=None):
    defaults = {
        "unit": unit,
        "custom": {"lineWidth": 2, "fillOpacity": 10, "showPoints": "never",
                   "stacking": {"mode": "normal" if stack else "none"}},
    }
    if maxv is not None:
        defaults["max"] = maxv
        defaults["min"] = 0
    return {
        "id": _next_id(), "type": "timeseries", "title": title, "description": desc,
        "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(e, l, chr(65 + i)) for i, (e, l) in enumerate(targets)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


def stat(title, expr, x, y, unit="short", w=4, h=4, decimals=1, thresholds=None, desc=""):
    steps = thresholds or [{"color": "text", "value": None}]
    return {
        "id": _next_id(), "type": "stat", "title": title, "description": desc,
        "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(expr, title)],
        "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals,
                                     "thresholds": {"mode": "absolute", "steps": steps}},
                        "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value",
                    "graphMode": "area", "textMode": "value"},
    }


def row(title, y):
    return {"id": _next_id(), "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def q(quantile, metric):
    return f"histogram_quantile({quantile}, sum by (le) (rate({metric}_bucket{{{SEL}}}{W})))"


def build():
    p = []
    y = 0
    p.append(row("Overview", y)); y += 1
    p += [
        stat("Requests/s", f"sum(rate(vllm:request_success_total{{{SEL}}}{W}))", 0, y, "reqps"),
        stat("Output tokens/s", f"sum(rate(vllm:generation_tokens_total{{{SEL}}}{W}))", 4, y, "short", decimals=0),
        stat("Running", f"sum(vllm:num_requests_running{{{SEL}}})", 8, y, decimals=0),
        stat("Waiting (queue)", f"sum(vllm:num_requests_waiting{{{SEL}}})", 12, y, decimals=0,
             thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1},
                         {"color": "red", "value": 10}],
             desc="Autoscaling signal: requests admitted but not yet scheduled."),
        stat("KV cache used", f"max(vllm:kv_cache_usage_perc{{{SEL}}})", 16, y, "percentunit",
             thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 0.8},
                         {"color": "red", "value": 0.95}]),
        stat("vLLM replicas ready",
             'sum(kube_deployment_status_replicas_available{namespace="llm-serving",deployment=~"vllm.*"})',
             20, y, decimals=0),
    ]
    y += 4

    p.append(row("Latency", y)); y += 1
    p += [
        timeseries("Time to first token (TTFT)", [
            (q(0.50, "vllm:time_to_first_token_seconds"), "p50"),
            (q(0.95, "vllm:time_to_first_token_seconds"), "p95"),
            (q(0.99, "vllm:time_to_first_token_seconds"), "p99"),
        ], 0, y, w=8, unit="s", desc="Queue time + prefill. Grows first when the server saturates."),
        timeseries("Inter-token latency (ITL)", [
            (q(0.50, "vllm:inter_token_latency_seconds"), "p50"),
            (q(0.95, "vllm:inter_token_latency_seconds"), "p95"),
        ], 8, y, w=8, unit="s", desc="Decode step time seen by a streaming client."),
        timeseries("End-to-end request latency", [
            (q(0.50, "vllm:e2e_request_latency_seconds"), "p50"),
            (q(0.95, "vllm:e2e_request_latency_seconds"), "p95"),
        ], 16, y, w=8, unit="s"),
    ]
    y += 8
    p += [
        timeseries("Queue time vs prefill time (p95)", [
            (q(0.95, "vllm:request_queue_time_seconds"), "queue p95"),
            (q(0.95, "vllm:request_prefill_time_seconds"), "prefill p95"),
        ], 0, y, w=12, unit="s", desc="Separates 'waiting for a slot' from 'computing the prompt'."),
        timeseries("Request outcomes", [
            (f"sum by (finished_reason) (rate(vllm:request_success_total{{{SEL}}}{W}))", "{{finished_reason}}"),
        ], 12, y, w=12, unit="reqps", stack=True),
    ]
    y += 8

    p.append(row("Throughput & scheduler", y)); y += 1
    p += [
        timeseries("Tokens/s", [
            (f"sum(rate(vllm:generation_tokens_total{{{SEL}}}{W}))", "output (generation)"),
            (f"sum(rate(vllm:prompt_tokens_total{{{SEL}}}{W}))", "input (prompt)"),
        ], 0, y, w=8),
        timeseries("Requests running / waiting", [
            (f"sum by (pod) (vllm:num_requests_running{{{SEL}}})", "running {{pod}}"),
            (f"sum by (pod) (vllm:num_requests_waiting{{{SEL}}})", "waiting {{pod}}"),
        ], 8, y, w=8),
        timeseries("KV cache usage", [
            (f"max by (pod) (vllm:kv_cache_usage_perc{{{SEL}}})", "KV used {{pod}}"),
        ], 16, y, w=8, unit="percentunit", maxv=1),
    ]
    y += 8
    p += [
        timeseries("Prefix cache hit rate", [
            (f"sum(rate(vllm:prefix_cache_hits_total{{{SEL}}}{W})) / "
             f"clamp_min(sum(rate(vllm:prefix_cache_queries_total{{{SEL}}}{W})), 1)", "hit rate"),
        ], 0, y, w=8, unit="percentunit", maxv=1),
        timeseries("Preemptions/s", [
            (f"sum(rate(vllm:num_preemptions_total{{{SEL}}}{W}))", "preemptions/s"),
        ], 8, y, w=8, desc="Sequences evicted from KV cache: a sign max-num-seqs is too high for the cache."),
        timeseries("Gateway / replicas", [
            ('sum(kube_deployment_status_replicas_available{namespace="llm-serving",deployment=~"vllm.*"})',
             "vLLM ready replicas"),
            ('sum(kube_deployment_spec_replicas{namespace="llm-serving",deployment=~"vllm.*"})',
             "vLLM desired replicas"),
        ], 16, y, w=8),
    ]
    y += 8

    p.append(row("GPU (DCGM)", y)); y += 1
    p += [
        timeseries("GPU utilization", [("avg by (gpu) (DCGM_FI_DEV_GPU_UTIL)", "GPU {{gpu}}")],
                   0, y, w=6, unit="percent", maxv=100),
        timeseries("GPU memory", [
            ("sum by (gpu) (DCGM_FI_DEV_FB_USED) * 1024 * 1024", "used GPU {{gpu}}"),
            ("sum by (gpu) (DCGM_FI_DEV_FB_FREE) * 1024 * 1024", "free GPU {{gpu}}"),
        ], 6, y, w=6, unit="bytes", stack=True,
            desc="Includes memory used by the Windows desktop (WSL2 host shares the GPU)."),
        timeseries("Power", [("sum by (gpu) (DCGM_FI_DEV_POWER_USAGE)", "GPU {{gpu}}")], 12, y, w=6, unit="watt"),
        timeseries("Temperature", [("max by (gpu) (DCGM_FI_DEV_GPU_TEMP)", "GPU {{gpu}}")], 18, y, w=6, unit="celsius"),
    ]

    return {
        "uid": "vllm-serving",
        "title": "vLLM serving",
        "tags": ["vllm", "gpu", "llm"],
        "timezone": "browser",
        "schemaVersion": 39,
        "refresh": "5s",
        "time": {"from": "now-30m", "to": "now"},
        "templating": {"list": [
            {"name": "datasource", "type": "datasource", "query": "prometheus", "label": "Data source"},
            {"name": "model", "type": "query", "datasource": DS, "label": "Model",
             "query": {"query": "label_values(vllm:num_requests_running, model_name)", "refId": "m"},
             "definition": "label_values(vllm:num_requests_running, model_name)",
             "includeAll": True, "multi": True, "current": {"text": "All", "value": "$__all"},
             "refresh": 2},
        ]},
        "panels": p,
    }


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), indent=2) + "\n")
    print(f"wrote {OUT}")
