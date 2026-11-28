from doc_extractor.preprocess import columns, layout, raw
from doc_extractor.schema import Word


def w(text, x0, y0, x1, y1):
    return Word(
        text=text, quad={"x1": x0, "y1": y0, "x2": x1, "y2": y0, "x3": x1, "y3": y1, "x4": x0, "y4": y1}
    )


# Two printed lines: "ICE TEA ........ 12.000" and "TOTAL ........ 12.000",
# with slight vertical jitter, delivered out of order by the OCR engine.
WORDS = [
    w("12.000", 400, 102, 460, 120),
    w("TEA", 60, 100, 90, 118),
    w("ICE", 20, 101, 50, 119),
    w("TOTAL", 20, 150, 70, 168),
    w("12.000", 400, 149, 460, 167),
]


def test_layout_rebuilds_lines_and_marks_column_gaps():
    assert layout(WORDS) == "ICE TEA | 12.000\nTOTAL | 12.000"


def test_raw_is_a_flat_stream():
    out = raw(WORDS)
    assert "\n" not in out
    assert out.split() == ["TEA", "ICE", "12.000", "12.000", "TOTAL"]


def test_layout_empty():
    assert layout([]) == ""


# A Seller | Client block (two aligned columns) under a lone title line.
BLOCK = [
    w("INVOICE", 20, 10, 120, 28),
    w("Seller:", 20, 100, 80, 118),
    w("Client:", 400, 100, 460, 118),
    w("ACME", 20, 130, 70, 148),
    w("Globex", 400, 130, 460, 148),
    w("Springfield", 20, 160, 120, 178),
    w("Shelbyville", 400, 160, 500, 178),
]


def test_columns_unweaves_two_column_blocks():
    assert layout(BLOCK).splitlines()[1:] == [
        "Seller: | Client:",
        "ACME | Globex",
        "Springfield | Shelbyville",
    ]
    assert columns(BLOCK) == "INVOICE\nSeller:\nACME\nSpringfield\n\nClient:\nGlobex\nShelbyville"


TABLE = [
    w("Desc", 20, 100, 80, 118),
    w("Qty", 300, 100, 340, 118),
    w("Price", 500, 100, 560, 118),
    w("Chair", 20, 130, 80, 148),
    w("2,00", 300, 130, 340, 148),
    w("9,50", 500, 130, 560, 148),
]


def test_columns_keeps_tables_row_wise():
    assert columns(TABLE) == layout(TABLE) == "Desc | Qty | Price\nChair | 2,00 | 9,50"
