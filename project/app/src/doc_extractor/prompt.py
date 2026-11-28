"""Prompt and response parsing for the extraction call."""

import json
import re

_COPY = (
    "Copy values exactly as printed: keep currency symbols, separators and date formats; "
    "do not reformat numbers. "
)
_OCR_NOTE = "In the OCR text, ' | ' marks a gap between printed columns; it is never part of a value. "
_RULES = (
    "Fix only obvious OCR spacing (e.g. words glued together) in names, addresses and descriptions. "
    "Item descriptions may wrap over several lines: join them into one string. "
    "Item quantity is the number only (e.g. 2,00), without the unit of measure (e.g. each). "
    "Summary totals are taken from the 'Total' row, including the currency symbol (e.g. $ 889,20). "
    "Use null when a field is absent. Reply with a single JSON object only, with keys "
    '"header" {invoice_no, invoice_date, seller_name, seller_address, seller_tax_id, client_name, '
    "client_address, client_tax_id, iban}, "
    '"items" [{description, quantity, net_price, net_worth, vat, gross_worth}], '
    '"summary" {total_net_worth, total_vat, total_gross_worth}.'
)

# One system prompt per input mode; the extraction rules are shared. The text prompt is
# byte-identical to the one every earlier experiment ran with: moving one sentence made the 3B
# model answer `{}` on 29% of invoices (DECISIONS.md D-024), so prompts are versioned like code.
SYSTEMS = {
    "text": "You extract structured data from the OCR text of an invoice. " + _COPY + _OCR_NOTE + _RULES,
    "image": "You extract structured data from an image of an invoice. " + _COPY + _RULES,
    "image+text": (
        "You extract structured data from an image of an invoice. Its OCR text is also given: "
        "use it to read characters exactly, and the image to see the layout. " + _COPY + _OCR_NOTE + _RULES
    ),
}
SYSTEM = SYSTEMS["text"]


def user_message(text: str) -> str:
    return f"Invoice OCR text:\n<<<\n{text}\n>>>"


def user_content(mode: str, text: str | None, image_b64: str | None) -> str | list[dict]:
    """OpenAI chat `content` for the input mode: a string, or image (+ text) parts."""
    if mode == "text":
        return user_message(text or "")
    parts: list[dict] = [{"type": "image_url", "image_url": {"url": _data_url(image_b64 or "")}}]
    parts.append(
        {"type": "text", "text": user_message(text) if mode == "image+text" else "Extract the invoice."}
    )
    return parts


def _data_url(b64: str) -> str:
    if b64.startswith("data:"):
        return b64
    mime = "image/png" if b64.startswith("iVBOR") else "image/jpeg"
    return f"data:{mime};base64,{b64}"


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def parse_json(content: str) -> dict | None:
    """Best-effort JSON extraction for free-form (unguided) generations."""
    m = _FENCE.search(content)
    candidate = m.group(1) if m else content
    start, end = candidate.find("{"), candidate.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(candidate[start : end + 1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
