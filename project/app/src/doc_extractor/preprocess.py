"""Turn OCR words (text + quad) into the text the LLM sees.

`raw`    — reading order by top edge, one flat token stream. What a naive
           OCR export gives you: line structure is lost, so an item name and
           its price are no longer adjacent in a reliable way.
`layout` — rebuild visual lines: cluster words whose vertical centres are
           close (relative to the median glyph height), sort each line left
           to right, and mark large horizontal gaps (column breaks such as
           "name ..... price") with a ` | ` separator.
`columns` — `layout`, then un-interleave side-by-side blocks: a run of lines
           that each split into exactly two aligned segments (e.g. a Seller |
           Client address block) is emitted as the left column, then the
           right column. Tables (3+ segments per line) stay row-wise.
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


def _segmented_lines(
    words: list[Word], line_tol: float, gap_factor: float
) -> list[tuple[float, list[tuple[float, str]]]]:
    """Visual lines as (centre_y, [(x_start, text), ...]) with segments split at large gaps."""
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
        segs = [(line[0][1], [line[0][0].text])]
        for prev, cur in zip(line, line[1:], strict=False):
            if cur[1] - prev[3] > gap_factor * char_w:
                segs.append((cur[1], [cur[0].text]))
            else:
                segs[-1][1].append(cur[0].text)
        cy = sum((b[2] + b[4]) / 2 for b in line) / len(line)
        out.append((cy, [(x, " ".join(ws)) for x, ws in segs]))
    return out


def layout(words: list[Word], line_tol: float = 0.5, gap_factor: float = 2.5) -> str:
    if not words:
        return ""
    lines = _segmented_lines(words, line_tol, gap_factor)
    return "\n".join(" | ".join(t for _, t in segs) for _, segs in lines)


def columns(words: list[Word], line_tol: float = 0.5, gap_factor: float = 2.5, x_tol: float = 0.05) -> str:
    if not words:
        return ""
    rows = _segmented_lines(words, line_tol, gap_factor)
    ys = [y for y, _ in rows]
    steps = sorted(b - a for a, b in zip(ys, ys[1:], strict=False))
    pitch = steps[len(steps) // 2] if steps else 0.0  # typical line spacing
    lines = [segs for _, segs in rows]
    page_w = max(_box(w)[2] for w in words) - min(_box(w)[0] for w in words) or 1.0
    out: list[str] = []
    i = 0
    while i < len(lines):
        # Grow a run of consecutive, closely spaced 2-segment lines whose right
        # segment starts at the same x (within x_tol of the page width).
        j = i
        while (
            j < len(lines)
            and len(lines[j]) == 2
            and abs(lines[j][1][0] - lines[i][1][0]) <= x_tol * page_w
            and (j == i or ys[j] - ys[j - 1] <= 1.8 * pitch)
        ):
            j += 1
        if j - i >= 2:
            out += [segs[0][1] for segs in lines[i:j]]
            out.append("")
            out += [segs[1][1] for segs in lines[i:j]]
            out.append("")
            i = j
        else:
            out.append(" | ".join(t for _, t in lines[i]))
            i += 1
    return "\n".join(out).strip()


PREPROCESSORS = {"raw": raw, "layout": layout, "columns": columns}
