"""2D measuring view: one offline HTML file with every PDF sheet, its own scale and snap (`mto.py view2d`).

The sheets are kept as drawn (vector). The scale comes from the written dimensions (`engine/sheet_scale.py`);
lengths are measured on the lines of the drawing. It only reads: the take-off never changes.
"""

from __future__ import annotations

import base64
import gzip
import json
import math
import os
import re
from typing import Any

from engine.sheet_scale import PT_MM, page_lines, sheet_scales


def _pack(data: bytes) -> str:
    return base64.b64encode(gzip.compress(data, 6)).decode("ascii")


def _ints(lines: list[tuple[float, ...]]) -> str:
    from array import array

    return _pack(array("i", [round(v * 100) for s in lines for v in s[:4]]).tobytes())


def page_words(page: Any) -> tuple[list[tuple[Any, ...]], list[tuple[float, float, str]], bool]:
    """Words and text lines as you see them on the page; text drawn as lines or scanned is read by OCR."""
    from engine.ocr_fallback import normalize_ocr_steel_text, run_page_ocr
    from engine.vector_scale import count_non_titleblock_words

    m = page.rotation_matrix

    def seen(r: Any) -> tuple[float, float, float, float]:
        xs = [r[i] * m.a + r[j] * m.c + m.e for i, j in ((0, 1), (2, 3))]
        ys = [r[i] * m.b + r[j] * m.d + m.f for i, j in ((0, 1), (2, 3))]
        return min(xs), min(ys), max(xs), max(ys)

    words = [(*seen(w), w[4]) for w in page.get_text("words")]
    texts = []
    for b in page.get_text("dict").get("blocks", []):
        for ln in b.get("lines", []):
            r = seen(ln["bbox"])
            texts.append(((r[0] + r[2]) / 2.0, (r[1] + r[3]) / 2.0, " ".join(s["text"] for s in ln["spans"]).strip()))
    if count_non_titleblock_words(page) >= 12:
        return words, texts, False
    for ln in run_page_ocr(page):
        words += [tuple(w[:5]) for w in ln["words"]]
        texts.append(((ln["x0"] + ln["x1"]) / 2.0, (ln["y0"] + ln["y1"]) / 2.0, normalize_ocr_steel_text(ln["text"])))
    return words, texts, True


MEASURED = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(?:sq\s*)?(mm|m)\b")


def measured_in_pdf(page: Any, remove: bool = False) -> list[dict[str, Any]]:
    """Distances someone measured in a PDF reader (kept in the file as notes): {"a", "b", "m"}. With `remove` these
    notes are taken off the page in memory (never in the file), so they are not read as text of the drawing."""
    import pymupdf

    out, notes = [], []
    for a in page.annots() or []:
        t = MEASURED.match(a.info.get("content") or "")
        if not t:
            continue
        notes.append(a.xref)
        v = a.vertices or []
        if len(v) == 2:
            p, q = (pymupdf.Point(*c) * page.rotation_matrix for c in v)
            out.append({"a": [round(p.x, 2), round(p.y, 2)], "b": [round(q.x, 2), round(q.y, 2)], "m": float(t.group(1)) / (1000.0 if t.group(2) == "mm" else 1.0)})
    if remove:
        for x in notes:
            page.delete_annot(page.load_annot(x))
    return out


def written_scales(texts: list[tuple[float, float, str]]) -> list[int]:
    """Scales noted on the sheet: 1:50 gives 50."""
    known = (5, 10, 15, 20, 25, 30, 40, 50, 60, 75, 80, 100, 125, 150, 200, 250, 300, 400, 500)
    found = {int(m) for t in texts for g in re.findall(r"\b1\s*:\s*(\d{1,3})\b|SCALE\W*1\s*[-/]\s*(\d{1,3})\b", t[2].upper()) for m in g if m}
    return sorted(found & set(known))


def written_dimensions(words: list[tuple[Any, ...]]) -> list[list[float]]:
    """Figures on the sheet that look like dimensions in mm, longest first, each value once: [x, y, mm]. For a page
    without a scale: the user measures one of them to set it."""
    found: dict[int, list[float]] = {}
    for x0, y0, x1, y1, t in (w[:5] for w in words):
        t = str(t).strip()
        if re.fullmatch(r"[1-9]\d{2,4}|[1-9]\d?,\d{3}", t) and int(t.replace(",", "")) >= 300:
            v = int(t.replace(",", ""))
            found.setdefault(v, [round((x0 + x1) / 2.0, 1), round((y0 + y1) / 2.0, 1), v])
    return [found[v] for v in sorted(found, reverse=True)]


def scale_at(scales: list[dict[str, Any]], x: float, y: float) -> float | None:
    """mm per point at a place on the sheet: the detail box around it, else the scale of the sheet."""
    for s in sorted(scales, key=lambda s: s["box"] is None):
        b = s["box"]
        if b is None or (b[0] <= x <= b[2] and b[1] <= y <= b[3]):
            return s["k"]
    return None


def confirmed_at(scales: list[dict[str, Any]], width: float, height: float, *points: list[float]) -> bool:
    """False where the scale of the sheet is only assumed: no dimension with that scale stands around the points."""
    for x, y in points:
        s = next((q for q in sorted(scales, key=lambda q: q["box"] is None) if q["box"] is None or (q["box"][0] <= x <= q["box"][2] and q["box"][1] <= y <= q["box"][3])), None)
        if s is None:
            return False
        a, b, c, d = s["near"]
        if s["box"] is None and not (a - 0.06 * width <= x <= c + 0.06 * width and b - 0.06 * height <= y <= d + 0.06 * height):
            return False
    return True


def build_sheets(name: str, data: bytes, records: dict[str, Any], result: dict[str, Any] | None = None, measured: bytes | None = None) -> list[dict[str, Any]]:
    import pymupdf

    from engine.parsers import _extract_profile_tokens
    from engine.pdf_contexts import _merge_collinear

    doc = pymupdf.open(stream=data, filetype="pdf")
    other = pymupdf.open(stream=measured, filetype="pdf") if measured else None
    stem = os.path.splitext(os.path.basename(name))[0]
    rows = (result or {}).get("steel_rows") or []
    sheets = []
    for i, page in enumerate(doc):
        w, h = float(page.rect.width), float(page.rect.height)
        own = measured_in_pdf(page, remove=True)
        lines = page_lines(page)
        words, texts, ocr = page_words(page)
        written = written_scales(texts)
        scales = sheet_scales(words, lines, w, h, tuple(written))
        labels = []
        for x, y, t in texts:
            for _, canon, rec in _extract_profile_tokens(t, records):
                if rec:
                    labels.append([round(x, 1), round(y, 1), canon])
        whole = [s for s in _merge_collinear([(*s, math.dist(s[:2], s[2:]), "") for s in lines if math.dist(s[:2], s[2:]) >= 2.0], tol=0.4, gap=0.6) if s[4] >= 8.0]
        tag = re.compile(rf"\bP{i + 1}\b") if len(doc) > 1 else None
        mine = [
            {"n": n + 1, "t": r["member_mark"], "p": r["profile"], "q": r["qty"], "l": r["length_m"]}
            for n, r in enumerate(rows)
            if stem in r["drawing_ref"] and (tag is None or tag.search(r["drawing_ref"].split(stem)[-1]))
        ]
        theirs = own
        if other is not None and i < len(other) and abs(other[i].rect.width - w) < 1 and abs(other[i].rect.height - h) < 1:
            theirs = measured_in_pdf(other[i])
        sheets.append(
            {
                "name": f"Page {i + 1}", "w": w, "h": h, "ocr": ocr,
                "svg": _pack(page.get_svg_image(text_as_path=True).encode("utf-8")),
                "lines": _ints([s for s in lines if math.dist(s[:2], s[2:]) >= 2.0]),
                "whole": _ints(whole),
                "scales": [{**s, "k": round(s["k"], 6)} for s in scales], "written": [f"1:{v}" for v in written],
                "labels": labels, "rows": mine, "dims": written_dimensions(words)[:40] if not any(s["box"] is None for s in scales) else [],
                "theirs": theirs,
            }
        )
    return sheets


def write_html(sheets: list[dict[str, Any]], path: str, title: str = "Sheets") -> None:
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "viewer")
    with open(os.path.join(here, "sheets.html"), encoding="utf-8") as f:
        page = f.read()
    data = json.dumps({"title": title, "ptmm": PT_MM, "sheets": sheets}, separators=(",", ":")).replace("<", "\\u003c")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page.replace("/*DATA*/null", data))
