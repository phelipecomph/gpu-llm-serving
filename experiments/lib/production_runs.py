#!/usr/bin/env python3
"""Every run of the production configuration across project experiments, and their spread.

Experiments re-measure production as their baseline variant. A variant counts as a production run
when its kustomization composes exactly the production model and pipeline components (those of
project/deploy/overlays/local) with no override. Writes experiments/project/production-runs.json:

    experiments/lib/production_runs.py
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "experiments" / "project"
OUT = PROJECT / "production-runs.json"


def components(kustomization: Path) -> set[str]:
    """Model/pipeline/override components of a kustomization, as repo-relative names."""
    text = kustomization.read_text()
    out = set()
    for ref in re.findall(r"^\s*-\s*(\S+)\s*$", text, flags=re.M):
        path = (kustomization.parent / ref).resolve()
        if path.is_relative_to(ROOT):
            rel = path.relative_to(ROOT).as_posix()
            if rel.startswith(("project/model/", "project/pipeline/")) or path.name == "override":
                out.add(rel if path.name != "override" else "override")
    return out


def production_components() -> set[str]:
    return components(ROOT / "project" / "deploy" / "overlays" / "local" / "kustomization.yaml")


def model_id(variant_dir: Path) -> str | None:
    """Exact model id (MODEL_ID in the model component's model-spec) a variant serves."""
    for comp in components(variant_dir / "kustomization.yaml"):
        if comp.startswith("project/model/"):
            m = re.search(r"MODEL_ID=(\S+)", (ROOT / comp / "kustomization.yaml").read_text())
            if m:
                return m.group(1)
    return None


def collect() -> dict:
    prod = production_components()
    runs = []
    for k in sorted(PROJECT.glob("*/variants/*/kustomization.yaml")):
        if components(k) != prod:
            continue
        exp, variant = k.parts[-4], k.parts[-2]
        f = PROJECT / exp / "results" / variant / "summary.json"
        if not f.exists():
            continue
        s = json.loads(f.read_text())
        runs.append({"experiment": exp, "variant": variant, "start_unix": s["window"]["start_unix"],
                     "app_pipeline": s["pipeline"], "DES": s["DES"], "docs_per_s": s["docs_per_s"],
                     "usd_per_1k_docs": s["usd_per_1k_docs"],
                     "output_tokens_per_doc": s["output_tokens_per_doc"]})
    dps = [r["docs_per_s"] for r in runs]
    des = [r["DES"] for r in runs]
    mean = sum(dps) / len(dps)
    return {
        "production_components": sorted(prod),
        "runs": runs,
        "n": len(runs),
        "docs_per_s": {"min": min(dps), "max": max(dps), "mean": mean},
        # Half the range over the mean: the "±" a reader can apply to one run's throughput/cost.
        "throughput_spread_pct": (max(dps) - min(dps)) / 2 / mean * 100,
        "DES": {"min": min(des), "max": max(des)},
    }


def main():
    data = collect()
    OUT.write_text(json.dumps(data, indent=1))
    print(f"{data['n']} production runs: {data['docs_per_s']['min']:.2f}-{data['docs_per_s']['max']:.2f} docs/s "
          f"(±{data['throughput_spread_pct']:.1f}%), DES {data['DES']['min']:.3f}-{data['DES']['max']:.3f} -> {OUT}")


if __name__ == "__main__":
    main()
