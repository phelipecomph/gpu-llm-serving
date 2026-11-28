#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27", "pyyaml>=6", "matplotlib>=3.9"]
# ///
"""Run a project experiment: deploy each variant, evaluate it, collect metrics.

For every variant listed in <experiment>/experiment.yaml:
  1. `kubectl apply -k <variant>` and wait until the gateway serves /v1/extract
     (only the pieces that changed roll: a pipeline change restarts the app,
     a model change restarts vLLM).
  2. Mark the run window in Grafana (annotation tagged `experiment`).
  3. Run the offline evaluation (project/eval/run_eval.py) through the gateway:
     task quality against ground truth + client-side latency.
  4. Pull the system side of the same window from Prometheus: GPU utilization,
     power, memory (DCGM), vLLM TTFT / tokens/s / KV cache.
  5. Derive efficiency: GPU energy per document, $ per 1k documents.
  6. Push everything to the Pushgateway (`experiment_result{experiment,variant,metric}`)
     and write <experiment>/results/<variant>/{eval,summary}.json.
Finally render <experiment>/results/REPORT.md + comparison chart.

    experiments/lib/run_experiment.py experiments/project/01-model-swap [--variants a,b] [--skip-deploy]
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "observability" / "tools"))
from promql import window_avg, window_max  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from production_runs import model_id  # noqa: E402

KUBECONFIG = os.environ.get("KUBECONFIG", "/etc/rancher/k3s/k3s.yaml")
K = ["kubectl", "--kubeconfig", KUBECONFIG, "-n", "llm-serving"]
GATEWAY = os.environ.get("GATEWAY_URL", "http://localhost:8088")
PUSHGATEWAY = os.environ.get("PUSHGATEWAY_URL", "http://localhost:30091")
GRAFANA = os.environ.get("GRAFANA_URL", "http://localhost:3000")
GRAFANA_AUTH = ("admin", os.environ.get("GRAFANA_ADMIN_PASSWORD", "admin"))
# GCP g2-standard-4 (1x NVIDIA L4), us-central1 on-demand, checked 2026-11-28. Cost is derived from
# measured throughput, so `--report-only` re-prices every variant without rerunning it.
GPU_USD_PER_HOUR = float(os.environ.get("GPU_USD_PER_HOUR", "0.7068"))


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, capture_output=True, **kw).stdout


def api_key():
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("GATEWAY_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("GATEWAY_API_KEY missing in .env")


def set_gpu_sharing(mode: str):
    """exclusive = 1 schedulable GPU; timeslice = 2 units on the same GPU."""
    want = {"exclusive": "1", "timeslice": "2"}[mode]
    kc = ["kubectl", "--kubeconfig", KUBECONFIG]
    if sh(kc + ["get", "nodes", "-o", "jsonpath={.items[0].status.allocatable.nvidia\\.com/gpu}"]).strip() == want:
        return
    print(f"  gpu sharing -> {mode}", flush=True)
    # Free the GPU units first so the plugin restart doesn't strand running pods.
    subprocess.run(K + ["scale", "deploy/vllm", "--replicas=0"], capture_output=True)
    sh(kc + ["label", "node", "--all", f"nvidia.com/device-plugin.config={mode}", "--overwrite"])
    deadline = time.time() + 180
    while time.time() < deadline:
        if sh(kc + ["get", "nodes", "-o", "jsonpath={.items[0].status.allocatable.nvidia\\.com/gpu}"]).strip() == want:
            return
        time.sleep(3)
    raise SystemExit(f"device plugin did not switch to {mode}")


PROBE_PNG = "iVBORw0KGgoAAAANSUhEUgAAADgAAAA4CAAAAACN7WTCAAAAJElEQVR4nO3LMQ0AAAwDoPo33VpYdsNP+hRRFEVRFEVRFMWbASLRNHVuuBRQAAAAAElFTkSuQmCC"  # 56x56 white


def deploy(variant_dir: Path, key: str, gpu_sharing: str = "exclusive"):
    print(f"  deploy {variant_dir.relative_to(ROOT)}", flush=True)
    set_gpu_sharing(gpu_sharing)
    rendered = sh(["kubectl", "kustomize", str(variant_dir)])
    # Jobs are immutable: recreate the prefetch Job when the model changes.
    subprocess.run(K + ["delete", "job", "model-prefetch", "--ignore-not-found"], capture_output=True)
    sh(["kubectl", "--kubeconfig", KUBECONFIG, "apply", "-f", "-"], input=rendered)
    sh(K + ["wait", "--for=condition=complete", "job/model-prefetch", "--timeout=20m"])
    sh(K + ["rollout", "status", "deploy/vllm", "--timeout=15m"])
    sh(K + ["rollout", "status", "deploy/doc-extractor", "--timeout=5m"])
    # Ready is not routable yet (gateway re-resolves DNS every few seconds).
    # A tiny white PNG keeps the probe valid for the image input modes too.
    probe = {"document_id": "probe", "text": "TOTAL 1.000", "image": PROBE_PNG}
    deadline = time.time() + 300
    while time.time() < deadline:
        try:
            r = httpx.post(f"{GATEWAY}/v1/extract", json=probe, timeout=60,
                           headers={"Authorization": f"Bearer {key}"})
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(3)
    raise SystemExit("variant never became routable")


def annotate(exp, variant, t0, t1, text):
    try:
        httpx.post(f"{GRAFANA}/api/annotations", auth=GRAFANA_AUTH, timeout=10, json={
            "time": int(t0 * 1000), "timeEnd": int(t1 * 1000),
            "tags": ["experiment", exp, variant], "text": text})
    except httpx.HTTPError as e:
        print(f"  (grafana annotation skipped: {e})")


def system_metrics(t0, t1):
    ns = 'namespace="llm-serving"'
    return {
        "gpu_util_avg_pct": window_avg("avg(DCGM_FI_DEV_GPU_UTIL)", t0, t1),
        "gpu_power_avg_w": window_avg("sum(DCGM_FI_DEV_POWER_USAGE)", t0, t1),
        "gpu_mem_used_max_mib": window_max("sum(DCGM_FI_DEV_FB_USED)", t0, t1),
        "gpu_temp_max_c": window_max("max(DCGM_FI_DEV_GPU_TEMP)", t0, t1),
        "kv_cache_usage_max": window_max(f"max(vllm:kv_cache_usage_perc{{{ns}}})", t0, t1),
        "vllm_ttft_p95_s": window_avg(
            f"histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket{{{ns}}}[30s])))",
            t0, t1),
        "vllm_output_tok_s_avg": window_avg(f"sum(rate(vllm:generation_tokens_total{{{ns}}}[30s]))", t0, t1),
    }


def push(exp, variant, metrics: dict):
    lines = ["# TYPE experiment_result gauge"]
    for k, v in metrics.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v:  # skip None / NaN / dicts
            lines.append(f'experiment_result{{metric="{k}"}} {v}')
    url = (f"{PUSHGATEWAY}/metrics/job/experiments/experiment/{urllib.parse.quote(exp, safe='')}"
           f"/variant/{urllib.parse.quote(variant, safe='')}")
    try:
        httpx.put(url, content="\n".join(lines) + "\n", timeout=10).raise_for_status()
    except httpx.HTTPError as e:
        print(f"  (pushgateway skipped: {e})")


def run_variant(exp_dir: Path, spec: dict, v: dict, key: str, skip_deploy: bool):
    exp, name = spec["name"], v["name"]
    out = exp_dir / "results" / name
    out.mkdir(parents=True, exist_ok=True)
    print(f"[{exp}] variant {name}: {v.get('description', '')}", flush=True)
    if not skip_deploy:
        deploy(exp_dir / v["kustomize"], key, v.get("gpu_sharing", "exclusive"))

    ev = spec.get("eval", {})
    img = ["--with-image"] if v.get("image", ev.get("image", False)) else []
    # Warm-up (CUDA graphs, prefix cache, connection pools) outside the window.
    sh([str(ROOT / "project/eval/run_eval.py"), "--split", "validation", "--limit", "8",
        "--concurrency", "8", "--out", str(out / "warmup.json"), *img], env={**os.environ, "GATEWAY_API_KEY": key})
    time.sleep(5)
    t0 = time.time()
    print(sh([str(ROOT / "project/eval/run_eval.py"), "--split", ev.get("split", "all"),
              "--concurrency", str(ev.get("concurrency", 16)), "--out", str(out / "eval.json"), *img],
             env={**os.environ, "GATEWAY_API_KEY": key}).strip(), flush=True)
    t1 = time.time()
    time.sleep(10)  # let the last scrape land
    annotate(exp, name, t0, t1, f"{exp} / {name}")
    (out / "warmup.json").unlink(missing_ok=True)

    e = json.loads((out / "eval.json").read_text())
    q, p = e["quality"], e["performance"]
    sysm = system_metrics(t0, t1)
    docs = q["documents"]
    gpu_s_per_doc = p["wall_s"] / docs
    summary = {
        "experiment": exp, "variant": name, "description": v.get("description", ""),
        "pipeline": e["pipeline"], "window": {"start_unix": t0, "end_unix": t1},
        **{k: q[k] for k in ("documents", "DES", "EMS", "ESS", "SSS", "json_valid_rate",
                             "schema_valid_rate", "items_precision", "items_recall")},
        "by_field": q["by_field"],
        "docs_per_s": p["docs_per_s"],
        "output_tok_s_client": p["docs_per_s"] * p["completion_tokens_mean"], "latency_p50_s": p["latency_p50_s"], "latency_p95_s": p["latency_p95_s"],
        "prompt_tokens_per_doc": p["prompt_tokens_mean"], "output_tokens_per_doc": p["completion_tokens_mean"],
        "errors": p["errors"],
        **sysm,
        "energy_j_per_doc": None if sysm["gpu_power_avg_w"] is None else sysm["gpu_power_avg_w"] * gpu_s_per_doc,
        "usd_per_1k_docs": GPU_USD_PER_HOUR / 3600 * gpu_s_per_doc * 1000,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1))
    push(exp, name, summary)
    return summary


FMT = {
    "DES": ("**DES** (consolidated)", "{:.3f}"), "EMS": ("EMS (exact fields)", "{:.3f}"),
    "ESS": ("ESS (entities, Levenshtein)", "{:.3f}"), "SSS": ("SSS (free text, embeddings)", "{:.3f}"),
    "json_valid_rate": ("Valid JSON", "{:.0%}"), "latency_p50_s": ("Latency p50 (s)", "{:.2f}"),
    "latency_p95_s": ("Latency p95 (s)", "{:.2f}"), "docs_per_s": ("Docs/s", "{:.2f}"),
    "prompt_tokens_per_doc": ("Prompt tok/doc", "{:.0f}"), "output_tokens_per_doc": ("Output tok/doc", "{:.0f}"),
    "gpu_util_avg_pct": ("GPU util avg (%)", "{:.0f}"), "gpu_power_avg_w": ("GPU power avg (W)", "{:.0f}"),
    "gpu_mem_used_max_mib": ("GPU mem max (MiB)", "{:.0f}"), "kv_cache_usage_max": ("KV cache max", "{:.0%}"),
    "energy_j_per_doc": ("Energy/doc (J)", "{:.0f}"), "usd_per_1k_docs": ("$/1k docs (est.)", "{:.3f}"),
}


def report(exp_dir: Path, spec: dict):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = []
    for v in spec["variants"]:
        f = exp_dir / "results" / v["name"] / "summary.json"
        if f.exists():
            rows.append(json.loads(f.read_text()))
    if not rows:
        return
    md = [f"# {spec['name']}", "", f"**Question:** {spec.get('question', '')}", "",
          f"**What changes:** {spec.get('changes', '')}", "",
          "Generated by `experiments/lib/run_experiment.py`. Evaluation: invoice set (katanaml, OCR by RapidOCR) "
          f"({rows[0]['documents']} invoices), through the gateway, concurrency "
          f"{spec.get('eval', {}).get('concurrency', 16)}. System metrics are averaged over the same window "
          "(DCGM + vLLM via Prometheus). Cost = GPU-seconds per document × "
          f"${GPU_USD_PER_HOUR}/h (GCP g2-standard-4, 1× L4, on-demand) — an estimate, see the main README.", "",
          "| metric | " + " | ".join(r["variant"] for r in rows) + " |",
          "|---|" + "---|" * len(rows)]
    by_name = {v["name"]: v for v in spec["variants"]}
    md.append("| Model (exact id) | " + " | ".join(
        f"`{model_id(exp_dir / by_name[r['variant']]['kustomize']) or 'n/a'}`" for r in rows) + " |")
    for k, (label, fmt) in FMT.items():
        vals = [fmt.format(r[k]) if r.get(k) is not None else "n/a" for r in rows]
        md.append(f"| {label} | " + " | ".join(vals) + " |")
    md += ["", "Variants:", *[f"- **{r['variant']}**: {r['description']} (pipeline {r['pipeline']})" for r in rows]]
    if any(r["errors"] for r in rows):
        md += ["", "Errors: " + "; ".join(f"{r['variant']}: {r['errors']}" for r in rows if r["errors"])]

    panels = [("DES", "DES (consolidated)"), ("EMS", "EMS exact"), ("ESS", "ESS entities"),
              ("SSS", "SSS free text"), ("docs_per_s", "Throughput (docs/s)"),
              ("latency_p95_s", "Latency p95 (s)"), ("usd_per_1k_docs", "$ / 1k docs (est.)")]
    fig, axes = plt.subplots(1, len(panels), figsize=(3 * len(panels), 3))
    colors = ["#94a3b8", "#2563eb", "#f97316", "#16a34a", "#9333ea", "#dc2626", "#0891b2"]
    for ax, (k, title) in zip(axes, panels, strict=True):
        vals = [r.get(k) or 0 for r in rows]
        ax.bar(range(len(rows)), vals, color=[colors[i % len(colors)] for i in range(len(rows))])
        ax.set_xticks(range(len(rows)), [r["variant"] for r in rows], rotation=20, ha="right", fontsize=7)
        ax.set_title(title, fontsize=9)
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle(f"{spec['name']}: quality vs system cost", fontsize=10)
    fig.tight_layout()
    fig.savefig(exp_dir / "results" / "comparison.png", dpi=130)
    md += ["", "![comparison](comparison.png)", ""]

    # Throughput vs quality frontier: the trade-off the experiment is about.
    fig, ax = plt.subplots(figsize=(6.5, 4.2))
    for i, r in enumerate(rows):
        ax.scatter(r["docs_per_s"], r["DES"], s=70, color=colors[i % len(colors)], zorder=3)
        ax.annotate(r["variant"], (r["docs_per_s"], r["DES"]), textcoords="offset points", xytext=(6, 4),
                    fontsize=8)
        for k, mk in (("EMS", "s"), ("ESS", "^"), ("SSS", "D")):
            ax.scatter(r["docs_per_s"], r[k], s=18, marker=mk, color=colors[i % len(colors)], alpha=0.45)
    # Axes from zero: run-to-run throughput noise is ~5-10%, zoomed axes would exaggerate it.
    ax.set_xlim(0, max(r["docs_per_s"] for r in rows) * 1.25)
    ax.set_ylim(0, 1)
    ax.set(xlabel="throughput (documents/s, same concurrency)", ylabel="score",
           title=f"{spec['name']}: throughput vs quality  (● DES  ■ EMS  ▲ ESS  ◆ SSS)")
    ax.grid(alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(exp_dir / "results" / "frontier.png", dpi=130)
    md += ["![frontier](frontier.png)", ""]
    base = rows[0]
    md += ["Relative to the first variant (" + base["variant"] + "):", ""]
    for r in rows[1:]:
        md.append(f"- **{r['variant']}**: throughput {r['docs_per_s'] / base['docs_per_s']:.2f}×, "
                  f"DES {r['DES'] - base['DES']:+.3f} (EMS {r['EMS'] - base['EMS']:+.3f}, "
                  f"ESS {r['ESS'] - base['ESS']:+.3f}, SSS {r['SSS'] - base['SSS']:+.3f}), "
                  f"cost/1k docs {r['usd_per_1k_docs'] / base['usd_per_1k_docs']:.2f}×")
    md += ["", "Per-field breakdown (exact = share correct, entity = mean Levenshtein similarity):", "",
           "| field | " + " | ".join(r["variant"] for r in rows) + " |", "|---|" + "---|" * len(rows)]
    for f in rows[0]["by_field"]:
        md.append(f"| {f} | " + " | ".join(f"{r['by_field'].get(f, 0):.3f}" for r in rows) + " |")
    (exp_dir / "results" / "REPORT.md").write_text("\n".join(md) + "\n")
    print(f"wrote {exp_dir / 'results' / 'REPORT.md'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("experiment", type=Path)
    ap.add_argument("--variants", help="comma-separated subset")
    ap.add_argument("--skip-deploy", action="store_true", help="evaluate whatever is deployed now")
    ap.add_argument("--report-only", action="store_true")
    a = ap.parse_args()
    exp_dir = a.experiment.resolve()
    spec = yaml.safe_load((exp_dir / "experiment.yaml").read_text())
    if not a.report_only:
        key = api_key()
        wanted = set(a.variants.split(",")) if a.variants else None
        for v in spec["variants"]:
            if wanted is None or v["name"] in wanted:
                run_variant(exp_dir, spec, v, key, a.skip_deploy)
    else:
        reprice(exp_dir, spec)
    report(exp_dir, spec)


def reprice(exp_dir: Path, spec: dict):
    """Re-derive cost per document from the measured throughput at the current GPU price and
    re-publish the variant to the Pushgateway (the Project dashboard reads it from there)."""
    for v in spec["variants"]:
        f = exp_dir / "results" / v["name"] / "summary.json"
        if not f.exists():
            continue
        s = json.loads(f.read_text())
        s["usd_per_1k_docs"] = GPU_USD_PER_HOUR / 3600 / s["docs_per_s"] * 1000
        f.write_text(json.dumps(s, indent=1))
        push(spec["name"], v["name"], s)


if __name__ == "__main__":
    main()
