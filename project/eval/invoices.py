"""Invoice evaluation set: OCR words (from project/data/prepare_invoices.py) +
ground truth normalized to the service schema, with each field tagged by kind.

The dataset stores seller/client as one "name + address" string; it is split
at the first address token (house number or military-address prefix), which
matches how the invoice prints them (name on its own line).
"""

import json
import re
from pathlib import Path

OCR = Path(__file__).resolve().parents[2] / "data" / "invoices" / "ocr.jsonl"
IMAGES = OCR.parent / "images"  # project/data/export_images.py

# Field kinds -> scoring family.
EXACT_HEADER = ("invoice_no", "invoice_date", "seller_tax_id", "client_tax_id", "iban")
ENTITY_HEADER = ("seller_name", "seller_address", "client_name", "client_address")
EXACT_ITEM = ("quantity", "net_price", "net_worth", "vat", "gross_worth")
TEXT_ITEM = ("description",)
EXACT_SUMMARY = ("total_net_worth", "total_vat", "total_gross_worth")

_ADDR_START = re.compile(r"\s(?=(\d|USNS |USNV |USS |USCGC |PSC |Unit \d))")


def split_party(s: str | None) -> tuple[str | None, str | None]:
    if not s:
        return None, None
    m = _ADDR_START.search(s)
    if not m:
        return s.strip(), None
    return s[: m.start()].strip(), s[m.end():].strip()


def ground_truth(gt_parse: dict) -> dict:
    h = gt_parse.get("header", {})
    sn, sa = split_party(h.get("seller"))
    cn, ca = split_party(h.get("client"))
    items = gt_parse.get("items") or []
    if isinstance(items, dict):
        items = [items]
    s = gt_parse.get("summary", {})
    return {
        "header": {"invoice_no": h.get("invoice_no"), "invoice_date": h.get("invoice_date"),
                   "seller_name": sn, "seller_address": sa, "seller_tax_id": h.get("seller_tax_id"),
                   "client_name": cn, "client_address": ca, "client_tax_id": h.get("client_tax_id"),
                   "iban": h.get("iban")},
        "items": [{"description": it.get("item_desc"), "quantity": it.get("item_qty"),
                   "net_price": it.get("item_net_price"), "net_worth": it.get("item_net_worth"),
                   "vat": it.get("item_vat"), "gross_worth": it.get("item_gross_worth")} for it in items],
        "summary": {k: s.get(k) for k in EXACT_SUMMARY},
    }


def well_formed(gt_parse: dict) -> bool:
    """A handful of source labels are malformed (flat layout, missing blocks,
    a tax id where the client should be); they are excluded, not guessed."""
    if not all(isinstance(gt_parse.get(k), (dict, list)) for k in ("header", "items", "summary")):
        return False
    h = gt_parse["header"]
    for party in ("seller", "client"):
        name, addr = split_party(h.get(party))
        if not name or addr is None or any(c.isdigit() for c in name):
            return False
    return True


def load(split: str = "all", limit: int | None = None) -> list[dict]:
    docs = []
    for line in OCR.open():
        d = json.loads(line)
        if split != "all" and d["split"] != split:
            continue
        if not well_formed(d["gt"]):
            continue
        docs.append({"document_id": d["document_id"],
                     "words": [{"text": w["text"], "quad": w["quad"]} for w in d["words"]],
                     "gt": ground_truth(d["gt"])})
    return docs[:limit]
