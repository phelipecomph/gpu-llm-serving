"""Turn OCR words (text + quad) into the text the LLM sees.

`raw`    — reading order by top edge, one flat token stream. What a naive
           OCR export gives you: line structure is lost, so an item name and
           its price are no longer adjacent in a reliable way.
`layout` — rebuild visual lines: cluster words whose vertical centres are
           close (relative to the median glyph height), sort each line left
           to right, and mark large horizontal gaps (column breaks such as
           "name ..... price") with a ` | ` separator.
"""

from statistics import median

from .schema import Word


def _box(w: Word) -> tuple[float, float, float, float]:
    xs = [w.quad[k] for k in ("x1", "x2", "x3", "x4")]
    ys = [w.quad[k] for k in ("y1", "y2", "y3", "y4")]
    return min(xs), min(ys), max(xs), max(ys)


def raw(words: list[Word]) -> str:
    ordered = sorted(words, key=lambda w: (_box(w)[1], _box(w)[0]))
    return " ".join(w.text for w in ordered)


def layout(words: list[Word], line_tol: float = 0.5, gap_factor: float = 2.5) -> str:
    if not words:
        return ""
    boxes = [(w, *_box(w)) for w in words]
    heights = [y1 - y0 for _, _, y0, _, y1 in boxes if y1 > y0]
    h = median(heights) if heights else 1.0
    # Average character width, used to detect column gaps.
    char_w = median([(x1 - x0) / max(1, len(w.text)) for w, x0, _, x1, _ in boxes]) or 1.0

    lines: list[list[tuple]] = []
    for b in sorted(boxes, key=lambda b: (b[2] + b[4]) / 2):
        cy = (b[2] + b[4]) / 2
        if lines:
            last = lines[-1]
            line_cy = sum((x[2] + x[4]) / 2 for x in last) / len(last)
            if abs(cy - line_cy) <= line_tol * h:
                last.append(b)
                continue
        lines.append([b])

    out = []
    for line in lines:
        line.sort(key=lambda b: b[1])
        parts = [line[0][0].text]
        for prev, cur in zip(line, line[1:], strict=False):
            gap = cur[1] - prev[3]
            parts.append(" | " if gap > gap_factor * char_w else " ")
            parts.append(cur[0].text)
        out.append("".join(parts))
    return "\n".join(out)


PREPROCESSORS = {"raw": raw, "layout": layout}
