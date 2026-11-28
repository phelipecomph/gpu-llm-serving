"""Output contract of the extraction service (invoices).

Field kinds drive how quality is scored (project/eval/scoring.py):
  exact    — codes, dates, amounts: must match character for character
  entity   — names and addresses: closed-ish values, scored by edit distance
  text     — free-running text (item descriptions): scored by semantic similarity
"""

from pydantic import BaseModel, Field


class Header(BaseModel):
    invoice_no: str | None = Field(default=None, description="Invoice number")
    invoice_date: str | None = Field(default=None, description="Date of issue as printed")
    seller_name: str | None = Field(default=None, description="Seller company name")
    seller_address: str | None = Field(default=None, description="Seller postal address, one line")
    seller_tax_id: str | None = Field(default=None, description="Seller tax id")
    client_name: str | None = Field(default=None, description="Client company name")
    client_address: str | None = Field(default=None, description="Client postal address, one line")
    client_tax_id: str | None = Field(default=None, description="Client tax id")
    iban: str | None = Field(default=None, description="Seller IBAN")


class Item(BaseModel):
    description: str = Field(description="Full item description (may span several printed lines)")
    quantity: str | None = None
    net_price: str | None = None
    net_worth: str | None = None
    vat: str | None = Field(default=None, description="VAT rate as printed, e.g. 10%")
    gross_worth: str | None = None


class Summary(BaseModel):
    total_net_worth: str | None = None
    total_vat: str | None = None
    total_gross_worth: str | None = None


class Invoice(BaseModel):
    header: Header = Field(default_factory=Header)
    items: list[Item] = Field(default_factory=list)
    summary: Summary = Field(default_factory=Summary)


INVOICE_JSON_SCHEMA = Invoice.model_json_schema()


def _require_all_keys(schema: dict) -> dict:
    """Copy of `schema` where every object lists all its properties as required.

    Values stay nullable. For guided decoding only: with every key optional the grammar
    accepts `{}`, and the models took that exit on 29% (3B text) to 100% (VL, image only) of
    invoices (DECISIONS.md D-024). Validation of the answer stays lenient.
    """
    import copy

    out = copy.deepcopy(schema)

    def visit(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                node["required"] = list(node["properties"])
            for v in node.values():
                visit(v)
        elif isinstance(node, list):
            for v in node:
                visit(v)

    visit(out)
    return out


GUIDED_JSON_SCHEMA = _require_all_keys(INVOICE_JSON_SCHEMA)


class Word(BaseModel):
    """One OCR token with its quadrilateral (pixel coordinates)."""

    text: str
    quad: dict[str, float] = Field(description="x1,y1 .. x4,y4 corners (top-left clockwise)")


class ExtractRequest(BaseModel):
    document_id: str | None = None
    words: list[Word] | None = None
    text: str | None = Field(default=None, description="Pre-rendered OCR text (skips preprocessing)")
    image: str | None = Field(default=None, description="Page image, base64 JPEG/PNG (vision input modes)")


class ExtractResponse(BaseModel):
    document_id: str | None
    fields: Invoice | None
    valid_json: bool
    schema_valid: bool
    error: str | None = None
    usage: dict[str, int] = Field(default_factory=dict)
    timings_ms: dict[str, float] = Field(default_factory=dict)
    pipeline: dict[str, str] = Field(default_factory=dict)
