#!/usr/bin/env python3
"""Generate the Grafana dashboards as code.

- vllm-serving.json      — system health: serving latency/throughput, scheduler,
                           KV cache, GPU (DCGM). "Is the platform healthy?"
- doc-extraction.json    — the project: online quality proxies from the app and
                           offline quality + cost per experiment (Pushgateway).
                           "Is the product good, and what does it cost?"

Both carry the experiment-window annotations written by the experiment runner,
so every chart can be read experiment by experiment. Output is committed under
observability/k8s/dashboards/ and loaded by the Grafana sidecar.

    python3 observability/dashboards/gen_dashboards.py
"""

import json
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parents[1] / "k8s" / "dashboards"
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


def bargauge(title, expr, legend, x, y, w=6, h=10, unit="short", decimals=2, maxv=None, desc=""):
    defaults = {"unit": unit, "decimals": decimals, "min": 0,
                "thresholds": {"mode": "absolute", "steps": [{"color": "blue", "value": None}]},
                "color": {"mode": "palette-classic"}}
    if maxv is not None:
        defaults["max"] = maxv
    t = target(expr, legend)
    t.update({"instant": True, "range": False, "format": "time_series"})
    return {
        "id": _next_id(), "type": "bargauge", "title": title, "description": desc,
        "datasource": DS, "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [t],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"orientation": "horizontal", "displayMode": "gradient", "showUnfilled": True,
                    "reduceOptions": {"calcs": ["lastNotNull"]}, "valueMode": "color", "namePlacement": "left"},
    }


ANNOTATIONS = {"list": [
    {"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "hide": True,
     "iconColor": "rgba(0, 211, 255, 1)", "name": "Annotations & Alerts", "type": "dashboard"},
    {"datasource": {"type": "grafana", "uid": "-- Grafana --"}, "enable": True, "iconColor": "#f97316",
     "name": "Experiment runs", "target": {"type": "tags", "tags": ["experiment"], "limit": 200,
                                          "matchAny": True}},
]}


def row(title, y):
    return {"id": _next_id(), "type": "row", "title": title, "collapsed": False,
            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}


def q(quantile, metric):
    return f"histogram_quantile({quantile}, sum by (le) (rate({metric}_bucket{{{SEL}}}{W})))"


def build_serving():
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
        "annotations": ANNOTATIONS,
        "panels": p,
    }


APP = 'namespace="llm-serving"'
EXP = 'experiment_result{experiment=~"$experiment"'


def eq(metric):
    return f'{EXP},metric="{metric}"}}'


def build_project():
    p = []
    y = 0
    p.append(row("Online — doc-extractor (no ground truth: quality proxies)", y)); y += 1
    total = f"sum(rate(extract_requests_total{{{APP}}}{W}))"
    p += [
        stat("Documents/s", total, 0, y, "reqps"),
        stat("Valid output rate", f'sum(rate(extract_requests_total{{{APP},outcome="ok"}}{W})) / {total}',
             4, y, "percentunit", thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 0.95},
                                               {"color": "green", "value": 0.99}],
             desc="JSON parsed and schema-valid. Falls first when a model or prompt change breaks the contract."),
        stat("Latency p95", f"histogram_quantile(0.95, sum by (le) (rate(extract_duration_seconds_bucket"
                            f'{{{APP},stage="total"}}{W})))', 8, y, "s"),
        stat("Items / document", f"sum(rate(extract_items_per_document_sum{{{APP}}}{W})) / "
                                 f"sum(rate(extract_items_per_document_count{{{APP}}}{W}))", 12, y),
        stat("Prompt tokens / doc", f'sum(rate(extract_llm_tokens_total{{{APP},type="prompt"}}{W})) / {total}',
             16, y, decimals=0),
        stat("Output tokens / doc", f'sum(rate(extract_llm_tokens_total{{{APP},type="completion"}}{W})) / {total}',
             20, y, decimals=0),
    ]
    y += 4
    p += [
        timeseries("Outcomes", [(f"sum by (outcome) (rate(extract_requests_total{{{APP}}}{W}))", "{{outcome}}")],
                   0, y, w=8, unit="reqps", stack=True),
        timeseries("Latency by stage (p95)", [
            (f"histogram_quantile(0.95, sum by (le, stage) (rate(extract_duration_seconds_bucket{{{APP}}}{W})))",
             "{{stage}}"),
        ], 8, y, w=8, unit="s"),
        timeseries("Null header fields per document", [
            (f"sum by (field) (rate(extract_null_fields_total{{{APP}}}{W})) / ignoring(field) group_left {total}",
             "{{field}}"),
        ], 16, y, w=8, unit="percentunit", maxv=1,
            desc="Share of documents where the field came back null. A jump = extraction regression."),
    ]
    y += 8

    p.append(row("Offline evaluation per experiment (invoices, ground truth) — pushed by experiments/", y))
    y += 1
    leg = "{{variant}}"  # variant names are unique across experiments; filter with $experiment
    p += [
        bargauge("DES — Document Extraction Score (0.60 EMS + 0.25 ESS + 0.15 SSS)", eq("DES"), leg, 0, y,
                 w=6, unit="percentunit", maxv=1),
        bargauge("EMS — exact fields (codes, dates, amounts)", eq("EMS"), leg, 6, y, unit="percentunit", maxv=1),
        bargauge("ESS — entities (names, addresses; Levenshtein)", eq("ESS"), leg, 12, y, unit="percentunit",
                 maxv=1),
        bargauge("SSS — free text (descriptions; embeddings)", eq("SSS"), leg, 18, y, unit="percentunit",
                 maxv=1),
    ]
    y += 10
    p += [
        bargauge("Valid JSON rate", eq("json_valid_rate"), leg, 0, y, unit="percentunit", maxv=1),
        bargauge("Latency p95 per document", eq("latency_p95_s"), leg, 6, y, unit="s"),
        bargauge("Output tokens/s (client)", eq("output_tok_s_client"), leg, 12, y, decimals=0),
        bargauge("GPU memory max (MiB)", eq("gpu_mem_used_max_mib"), leg, 18, y, decimals=0),
    ]
    y += 10
    p += [
        bargauge("Throughput (documents/s)", eq("docs_per_s"), leg, 0, y),
        bargauge("GPU utilization (avg during run)", eq("gpu_util_avg_pct"), leg, 6, y, unit="percent", maxv=100),
        bargauge("GPU energy per document", eq("energy_j_per_doc"), leg, 12, y, unit="joule", decimals=0),
        bargauge("Est. cost per 1k documents (L4 on-demand)", eq("usd_per_1k_docs"), leg, 18, y,
                 unit="currencyUSD", decimals=3,
                 desc="GPU-seconds per document at the measured throughput x $0.7068/h (GCP g2-standard-4, 1x L4). Estimate."),
    ]

    return {
        "uid": "doc-extraction", "title": "Project — invoice extraction (quality, cost, experiments)",
        "tags": ["project", "quality", "experiments"], "timezone": "browser", "schemaVersion": 39,
        "refresh": "10s", "time": {"from": "now-3h", "to": "now"},
        "templating": {"list": [
            {"name": "datasource", "type": "datasource", "query": "prometheus", "label": "Data source"},
            {"name": "experiment", "type": "query", "datasource": DS, "label": "Experiment",
             "query": {"query": "label_values(experiment_result, experiment)", "refId": "e"},
             "definition": "label_values(experiment_result, experiment)",
             "includeAll": True, "multi": True, "current": {"text": "All", "value": "$__all"}, "refresh": 2},
        ]},
        "annotations": ANNOTATIONS,
        "panels": p,
    }


def main():
    global _id
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, fn in (("vllm-serving", build_serving), ("doc-extraction", build_project)):
        _id = 0
        out = OUT_DIR / f"{name}.json"
        out.write_text(json.dumps(fn(), indent=2) + "\n")
        print(f"wrote {out}")


if __name__ == "__main__":
    main()
