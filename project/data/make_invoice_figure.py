# /// script
# requires-python = ">=3.11"
# dependencies = ["pyarrow>=17", "pillow>=10"]
# ///
"""Annotated invoice: OCR boxes colored by field kind (exact / entity / free text)."""
import io, json, re, sys
from pathlib import Path
import pyarrow.parquet as pq
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "project" / "eval"))
from invoices import ground_truth  # noqa: E402

DOC = sys.argv[1] if len(sys.argv) > 1 else None
ocr = {json.loads(l)["document_id"]: json.loads(l) for l in (ROOT / "data/invoices/ocr.jsonl").open()}
COL = {"exact": (37, 99, 235), "entity": (234, 88, 12), "text": (22, 163, 74)}

def norm(s): return re.sub(r"[^a-z0-9]", "", str(s).lower())

def pick():
    for did, d in ocr.items():
        if d["split"] == "test" and isinstance(d["gt"].get("items"), list) and len(d["gt"]["items"]) == 3:
            return did
did = DOC or pick()
d = ocr[did]
gt = ground_truth(d["gt"])
split, idx = did.split("-")[1], int(did.split("-")[2])
f = next((ROOT / "data/invoices/data").glob(f"{split}-*.parquet"))
img = Image.open(io.BytesIO(pq.read_table(f).to_pylist()[idx]["image"]["bytes"])).convert("RGB")
scale = img.width / d["width"]

fields = []
h = gt["header"]
for k in ("invoice_no", "invoice_date", "seller_tax_id", "client_tax_id", "iban"):
    fields.append(("exact", h[k]))
for k in ("seller_name", "seller_address", "client_name", "client_address"):
    fields.append(("entity", h[k]))
for it in gt["items"]:
    fields.append(("text", it["description"]))
    for k in ("quantity", "net_price", "net_worth", "vat", "gross_worth"):
        fields.append(("exact", it[k]))
for v in gt["summary"].values():
    fields.append(("exact", v))

overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
dr = ImageDraw.Draw(overlay)
labels = {"invoice", "date", "seller", "client", "taxid", "iban", "items", "summary", "no", "description", "qty",
          "um", "netprice", "networth", "vat", "gross", "worth", "total", "each", "vat"}
for w in d["words"]:
    t = norm(w["text"])
    if len(t) < 2 or t in labels:
        continue
    kind = None
    for k, v in fields:
        nv = norm(v)
        if nv and (t in nv or (len(nv) >= 4 and nv in t)):
            kind = k if kind is None or k != "exact" else kind
            if k != "exact":
                break
    if not kind:
        continue
    q = w["quad"]
    xs = [q[f"x{i}"] * scale for i in range(1, 5)]; ys = [q[f"y{i}"] * scale for i in range(1, 5)]
    box = [min(xs) - 6, min(ys) - 5, max(xs) + 6, max(ys) + 5]
    dr.rectangle(box, fill=COL[kind] + (60,), outline=COL[kind] + (255,), width=5)
out = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
# Crop to the content and squeeze empty vertical bands (logo area) to 40 px.
tops = sorted((min(w["quad"][f"y{i}"] for i in range(1, 5)) * scale,
               max(w["quad"][f"y{i}"] for i in range(1, 5)) * scale) for w in d["words"])
keep, cur = [], [tops[0][0] - 40, tops[0][1]]
for a, b in tops[1:]:
    if a - cur[1] > 160:
        keep.append(cur); cur = [a - 40, b]
    else:
        cur[1] = max(cur[1], b)
keep.append(cur)
pieces = [out.crop((120, int(max(0, a)), img.width - 160, int(b + 40))) for a, b in keep]
canvas = Image.new("RGB", (pieces[0].width, sum(p.height for p in pieces)), "white")
y = 0
for pc in pieces:
    canvas.paste(pc, (0, y)); y += pc.height
out = canvas
out.thumbnail((1400, 2000))
out.save(ROOT / "docs" / "images" / "invoice-annotated.png", optimize=True)
print(did, out.size)
