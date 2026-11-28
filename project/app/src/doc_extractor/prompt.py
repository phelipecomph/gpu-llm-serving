"""Prompt and response parsing for the extraction call."""

import json
import re

SYSTEM = (
    "You extract structured data from the OCR text of an invoice. "
    "Copy values exactly as printed: keep currency symbols, separators and date formats; "
    "do not reformat numbers. "
    "In the OCR text, ' | ' marks a gap between printed columns; it is never part of a value. "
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


def user_message(text: str) -> str:
    return f"Invoice OCR text:\n<<<\n{text}\n>>>"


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
