"""Task-quality metrics for invoice extraction, one family per field kind.

EMS — Exact Match Score. Codes, dates, amounts, rates: a wrong digit is a wrong
      invoice, so only a character-exact match counts (whitespace is ignored,
      since OCR spacing carries no meaning in "$ 889,20" vs "$889,20").
ESS — Entity Similarity Score. Names and addresses: near-closed values where a
      small OCR/LLM slip ("Rl" vs "RI") should cost a little, not everything.
      Normalized Levenshtein similarity in [0, 1].
SSS — Semantic Similarity Score. Free-running text (item descriptions): wording
      may legitimately differ (re-joined wrapped lines, spacing), so meaning is
      compared: cosine similarity of sentence embeddings (BAAI/bge-small-en-v1.5).
DES — Document Extraction Score: 0.60·EMS + 0.25·ESS + 0.15·SSS. Exact fields
      weigh most because they drive money and matching downstream.

Every ground-truth field counts; a missing prediction scores 0. Predicted items
are aligned to ground-truth items greedily by description similarity; unmatched
ground-truth items score 0 on all their fields.
"""

from functools import cache

from rapidfuzz.distance import Levenshtein

from invoices import ENTITY_HEADER, EXACT_HEADER, EXACT_ITEM, EXACT_SUMMARY, TEXT_ITEM

WEIGHTS = {"EMS": 0.60, "ESS": 0.25, "SSS": 0.15}
EMBED_MODEL = "BAAI/bge-small-en-v1.5"


def _exact(p, g) -> float:
    norm = lambda v: "".join(str(v).split())  # noqa: E731
    return float(p is not None and norm(p) == norm(g))


def _entity(p, g) -> float:
    if p is None:
        return 0.0
    return Levenshtein.normalized_similarity(" ".join(str(p).split()), " ".join(str(g).split()))


@cache
def _embedder():
    from fastembed import TextEmbedding

    return TextEmbedding(EMBED_MODEL)


def embed(texts: list[str]) -> dict[str, list[float]]:
    uniq = sorted(set(texts))
    vecs = list(_embedder().embed(uniq)) if uniq else []
    return {t: v for t, v in zip(uniq, vecs, strict=True)}


def _cos(a, b) -> float:
    num = sum(x * y for x, y in zip(a, b, strict=True))
    da = sum(x * x for x in a) ** 0.5
    db = sum(y * y for y in b) ** 0.5
    return float(max(0.0, num / (da * db))) if da and db else 0.0


def _align(pred_items: list[dict], gt_items: list[dict]) -> list[dict | None]:
    """Greedy one-to-one alignment on description edit similarity."""
    pairs = sorted(((_entity(p.get("description"), g.get("description") or ""), i, j)
                    for i, g in enumerate(gt_items) for j, p in enumerate(pred_items)), reverse=True)
    used_g, used_p, out = set(), set(), [None] * len(gt_items)
    for sim, i, j in pairs:
        if i in used_g or j in used_p or sim < 0.3:
            continue
        used_g.add(i)
        used_p.add(j)
        out[i] = pred_items[j]
    return out


def field_scores(pred: dict | None, gt: dict) -> dict:
    """Per-field raw scores for one document. Text pairs are returned unscored
    (embedding happens in batch across documents)."""
    pred = pred or {}
    ph, ps = pred.get("header") or {}, pred.get("summary") or {}
    gh, gs = gt["header"], gt["summary"]
    exact, entity, text = {}, {}, []
    for f in EXACT_HEADER:
        if gh.get(f) is not None:
            exact[f"header.{f}"] = _exact(ph.get(f), gh[f])
    for f in EXACT_SUMMARY:
        if gs.get(f) is not None:
            exact[f"summary.{f}"] = _exact(ps.get(f), gs[f])
    for f in ENTITY_HEADER:
        if gh.get(f) is not None:
            entity[f"header.{f}"] = _entity(ph.get(f), gh[f])
    aligned = _align(pred.get("items") or [], gt["items"])
    for n, (g, p) in enumerate(zip(gt["items"], aligned, strict=True)):
        p = p or {}
        for f in EXACT_ITEM:
            if g.get(f) is not None:
                exact[f"items[{n}].{f}"] = _exact(p.get(f), g[f])
        for f in TEXT_ITEM:
            if g.get(f):
                text.append((p.get(f), g[f]))
    return {"exact": exact, "entity": entity, "text_pairs": text,
            "items_pred": len(pred.get("items") or []), "items_gt": len(gt["items"]),
            "items_matched": sum(a is not None for a in aligned)}


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def score_documents(preds: list[dict | None], gts: list[dict], valid_json: list[bool],
                    schema_valid: list[bool]) -> tuple[dict, list[dict]]:
    raw = [field_scores(p, g) for p, g in zip(preds, gts, strict=True)]
    vecs = embed([t for r in raw for pair in r["text_pairs"] for t in pair if t])
    per_doc = []
    for r in raw:
        sss_vals = [_cos(vecs[p], vecs[g]) if p else 0.0 for p, g in r["text_pairs"]]
        d = {"EMS": _mean(list(r["exact"].values())), "ESS": _mean(list(r["entity"].values())),
             "SSS": _mean(sss_vals)}
        present = {k: v for k, v in d.items() if v is not None}
        wsum = sum(WEIGHTS[k] for k in present)
        d["DES"] = sum(WEIGHTS[k] * v for k, v in present.items()) / wsum if wsum else 0.0
        d["fields"] = {**r["exact"], **r["entity"]}
        d["items"] = {k: r[k] for k in ("items_pred", "items_gt", "items_matched")}
        per_doc.append(d)

    n = len(per_doc)
    agg = {"documents": n, "json_valid_rate": sum(valid_json) / n, "schema_valid_rate": sum(schema_valid) / n}
    for k in ("EMS", "ESS", "SSS", "DES"):
        agg[k] = _mean([d[k] for d in per_doc if d[k] is not None])
    # Per-field breakdown (items collapsed to their field name).
    by_field: dict[str, list[float]] = {}
    for d in per_doc:
        for k, v in d["fields"].items():
            key = "items." + k.split(".", 1)[1] if k.startswith("items[") else k
            by_field.setdefault(key, []).append(v)
    agg["by_field"] = {k: round(_mean(v), 4) for k, v in sorted(by_field.items())}
    gp = sum(d["items"]["items_gt"] for d in per_doc)
    pp = sum(d["items"]["items_pred"] for d in per_doc)
    mm = sum(d["items"]["items_matched"] for d in per_doc)
    agg["items_recall"] = mm / gp if gp else None
    agg["items_precision"] = mm / pp if pp else None
    return agg, per_doc
