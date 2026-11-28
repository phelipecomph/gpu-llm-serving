from doc_extractor.preprocess import layout, raw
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
