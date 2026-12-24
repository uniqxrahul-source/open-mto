"""Turn vector / SHX PDF pages into sheet contexts for the 7-step take-off workflow.

Each PDF page becomes one context with the same shape the DXF builder produces:
texts as (x, y, text) with y pointing UP (like CAD), segments as
(x1, y1, x2, y2, raw_len, layer), and `unit_to_m` = metres per PDF point at the
page's calibrated drawing scale. Coordinates stay in PDF points so every
"metres / unit_to_m" box size in the workflow keeps working.
"""

from __future__ import annotations

import math
import os
import re
from collections import defaultdict
from typing import Any

import pymupdf as fitz

from engine.ocr_fallback import normalize_ocr_steel_text, ocr_region, run_page_ocr
from engine.sheet_scale import page_lines, sheet_scales
from engine.vector_scale import (
    PT_TO_MM,
    _parse_title_block_scales,
    _extract_page_segments,
    auto_calibrate_and_measure_page,
    boxes_seen,
    count_non_titleblock_words,
    drop_measurements,
    page_words_seen,
    seen_from,
    count_pdf_primitives,
)

DEFAULT_SCALE = 100


def _title_strip_left(page: Any, w_pt: float, h_pt: float) -> float:
    """Left edge of the right-hand title strip: the long upright line drawn there, else 82% of the width."""
    from engine.sheet_scale import _straight, page_lines

    if w_pt <= h_pt:
        return w_pt
    edges = [x for x, _, _ in _straight(page_lines(page), 0.85 * h_pt)[1] if 0.78 * w_pt <= x <= 0.95 * w_pt]
    return max(edges, default=0.82 * w_pt)


def _is_title_block(cx: float, cy: float, w_pt: float, h_pt: float, strip: float) -> bool:
    """Right-hand title strip on landscape sheets and the top / bottom margins (PDF y-down)."""
    if w_pt > h_pt and cx > strip:
        return True
    # only the outermost margin strips; view titles often sit low on the sheet
    return cy > 0.975 * h_pt or cy < 0.02 * h_pt


def _label_boxes(page: Any, h_pt: float) -> list[tuple[float, float, float, float, str, float, float]]:
    """Short texts (marks) with their box and writing direction, y up: a mark is written along its member."""
    turn = seen_from(page)
    found = []
    for blk in (page.get_text("dict") or {}).get("blocks", []):
        for ln in blk.get("lines", []) or []:
            txt = " ".join(str(sp.get("text", "")) for sp in ln.get("spans", []) or []).strip()
            if txt and len(txt) <= 6:
                x, y = ln.get("dir", (1.0, 0.0))
                a, b, c, d = turn(0.0, 0.0, x, y)
                found.append((ln.get("bbox", (0, 0, 0, 0)), txt, c - a, b - d))
    boxes = boxes_seen(page, [f[0] for f in found])
    return [(b[0], h_pt - b[3], b[2], h_pt - b[1], txt, dx, dy) for b, (_, txt, dx, dy) in zip(boxes, found)]


def _native_lines(page: Any) -> list[tuple[float, float, float, float, str]]:
    found: list[tuple[Any, str]] = []
    data = page.get_text("dict") or {}
    for blk in data.get("blocks", []):
        for ln in blk.get("lines", []) or []:
            txt = " ".join(str(sp.get("text", "")) for sp in ln.get("spans", []) or []).strip()
            txt = re.sub(r"\s+", " ", txt)
            if txt:
                found.append((ln.get("bbox", (0, 0, 0, 0)), txt))
    return [(*b, txt) for b, (_, txt) in zip(boxes_seen(page, [f[0] for f in found]), found)]


def _join_tiny(pieces: list[tuple[float, float, float, float]], min_len: float = 12.0) -> list[tuple[float, float, float, float, float, str]]:
    """Some PDF exports draw a line as thousands of pieces shorter than a point. Pieces that follow each other in a
    straight line are one line again; what stays shorter than `min_len` points (letters, hatching) is dropped."""
    out: list[tuple[float, float, float, float, float, str]] = []
    sx = sy = ex = ey = 0.0
    n = -1.0  # length of the open line, -1 = none

    def close() -> None:
        if n >= min_len:
            out.append((sx, sy, ex, ey, n, "PDF"))

    for x1, y1, x2, y2 in pieces:
        if n >= 0.0 and math.hypot(x1 - ex, y1 - ey) <= 1.0:
            reach = math.hypot(x2 - sx, y2 - sy)
            # the old end must lie on the straight line from the start to the new end
            off = abs((ex - sx) * (y2 - sy) - (ey - sy) * (x2 - sx)) / reach if reach else 9.0
            if reach > n and off <= 0.12:
                ex, ey, n = x2, y2, reach
                continue
        close()
        sx, sy, ex, ey, n = x1, y1, x2, y2, math.hypot(x2 - x1, y2 - y1)
    close()
    return out


def _merge_collinear(segs: list[tuple[float, float, float, float, float, str]], tol: float = 1.2, gap: float = 3.0):
    """PDF exports break one CAD member line into many pieces (at cleats, hatching, dash
    gaps). Join pieces that lie on the same straight line and touch, so a rafter measures
    its full length instead of one 2-3 m piece."""
    groups: dict[tuple[int, int], list[tuple[float, float, float, float]]] = {}
    for x1, y1, x2, y2, _, _ in segs:
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180.0
        a_r = math.radians(ang)
        nx, ny = -math.sin(a_r), math.cos(a_r)
        off = x1 * nx + y1 * ny
        groups.setdefault((int(round(ang / 0.8)), int(round(off / tol))), []).append((x1, y1, x2, y2))
    out: list[tuple[float, float, float, float, float, str]] = []
    for (a_key, _), items in groups.items():
        a_r = math.radians(a_key * 0.8)
        ux, uy = math.cos(a_r), math.sin(a_r)
        spans = []
        for x1, y1, x2, y2 in items:
            t1, t2 = x1 * ux + y1 * uy, x2 * ux + y2 * uy
            spans.append((min(t1, t2), max(t1, t2), (x1, y1, x2, y2) if t1 <= t2 else (x2, y2, x1, y1)))
        spans.sort(key=lambda k: k[0])
        cur = None
        for t0, t1, pts in spans:
            if cur and t0 <= cur[1] + gap:
                if t1 > cur[1]:
                    cur = [cur[0], t1, cur[2], (pts[2], pts[3])]
            else:
                if cur:
                    out.append((cur[2][0], cur[2][1], cur[3][0], cur[3][1], cur[1] - cur[0], "PDF"))
                cur = [t0, t1, (pts[0], pts[1]), (pts[2], pts[3])]
        if cur:
            out.append((cur[2][0], cur[2][1], cur[3][0], cur[3][1], cur[1] - cur[0], "PDF"))
    return out


_WEB_RE = re.compile(r"^\W*(?:W|'|I)?EB\b|^\W*WEB\b|^\W*B\s+\d{3}\s*X", re.I)
_FLG_RE = re.compile(r"^\W*F(?:L|I)G?\.?\s*(\d{2,3})\s*[xX×*]\s*(\d{1,2})\b", re.I)


def assemble_built_up_labels(canvas: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    """
    Built-up I sections are often written as two stacked labels, with a tapered web as a
    small stacked fraction:   WEB 250/650 x 14
                              FLG 300 x 25
    OCR reads them as separate, partly clipped lines ('WEB 650 X 14', '250', 'FLG 300x5').
    Rebuild one 'BU W250/650x14 - F300x25' label per WEB/FLG pair (PDF point coordinates).
    Missing / clipped numbers take the most common complete reading on the same sheet.
    """
    flgs = [(x, y, m) for x, y, t in canvas for m in [_FLG_RE.match(t)] if m]
    webs = [(x, y, t) for x, y, t in canvas if _WEB_RE.match(t)]
    if not flgs or not webs:
        return []
    pairs = []
    for wx, wy, wt in webs:
        f = min(flgs, key=lambda q: abs(q[0] - wx) + 3 * abs((wy - q[1]) - 6.5))
        if abs(f[0] - wx) > 12 or not (0 < wy - f[1] < 14):
            continue
        near_nums = [int(n) for x, y, t in canvas if abs(x - wx) <= 20 and -4 <= y - wy <= 10 for n in re.findall(r"\b(\d{3,4})\b", t)]
        nums = [int(n) for n in re.findall(r"\d+", wt)]
        depths = sorted({n for n in nums + near_nums if 150 <= n <= 2000})
        tw = next((n for n in reversed(nums) if 4 <= n <= 40), None)
        bf, tf = int(f[2].group(1)), int(f[2].group(2))
        pairs.append({"x": wx, "y": wy, "depths": depths, "tw": tw, "bf": bf, "tf": tf})
    if not pairs:
        return []

    def _mode(vals):
        vals = [v for v in vals if v]
        return max(set(vals), key=vals.count) if vals else None

    full_depths = _mode([tuple(p["depths"]) for p in pairs if len(p["depths"]) >= 2]) or _mode([tuple(p["depths"]) for p in pairs if p["depths"]])
    tw_c = _mode([p["tw"] for p in pairs if p["tw"] and p["tw"] >= 6])
    bf_c = _mode([p["bf"] for p in pairs if p["bf"] >= 100])
    tf_c = _mode([p["tf"] for p in pairs if p["tf"] >= 8])
    out = []
    for p in pairs:
        d = tuple(p["depths"]) if len(p["depths"]) >= 2 else (full_depths or tuple(p["depths"]))
        tw = p["tw"] if p["tw"] and p["tw"] >= 6 else tw_c
        bf = p["bf"] if p["bf"] >= 100 else bf_c
        tf = p["tf"] if p["tf"] >= 8 else tf_c
        if not d or not tw or not bf or not tf:
            continue
        web = f"W{min(d)}/{max(d)}" if len(d) >= 2 and min(d) != max(d) else f"W{d[0]}"
        out.append((p["x"], p["y"], f"BU {web}x{tw} - F{bf}x{tf}"))
    return out


def build_pdf_contexts(
    fname: str,
    fbytes: bytes,
    notes: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    from engine.cad_workflow import _classify_structural_sheet, _clean_layout_display_name

    notes = notes if notes is not None else []
    base = os.path.splitext(os.path.basename(fname))[0]
    contexts: list[dict[str, Any]] = []
    excluded: list[str] = []
    page_reports: list[dict[str, Any]] = []
    named: dict[str, list[str]] = defaultdict(list)

    doc = fitz.open(stream=fbytes, filetype="pdf")
    try:
        n_marks = drop_measurements(doc)
        if n_marks:
            notes.append(f"{base}: {n_marks} measuring mark(s) left in the PDF by a person were ignored.")
        for p_idx in range(len(doc)):
            page = doc[p_idx]
            layout = base if len(doc) == 1 else f"{base} P{p_idx + 1}"
            w_pt, h_pt = float(page.rect.width), float(page.rect.height)
            prims = count_pdf_primitives(page)
            strip = _title_strip_left(page, w_pt, h_pt)

            lines = _native_lines(page)
            words = page_words_seen(page)
            used_ocr = False
            native_chars = sum(len(t[4]) for t in lines)
            if (native_chars < 25 or count_non_titleblock_words(page) < 12) and prims >= 50:
                ocr_lines = run_page_ocr(page)
                # Close-up re-read of member notes whose section size was lost ("G.I. PURLINS x 2.0")
                for o in ocr_lines:
                    if re.search(r"PURLIN|GIRT|BRAC|\bROD\b|RUNNER", o["text"], re.I) and not re.search(r"\d{3}", o["text"]):
                        w = o["x1"] - o["x0"]
                        hgt = o["y1"] - o["y0"]
                        again = ocr_region(page, (o["x0"] - 0.25 * w, o["y0"] - 0.8 * hgt, o["x1"] + 0.6 * w, o["y1"] + 0.8 * hgt))
                        best = max(again, key=lambda a: len(a["text"]), default=None)
                        same_line = [a for a in again if abs((a["y0"] + a["y1"]) / 2 - (o["y0"] + o["y1"]) / 2) <= hgt]
                        if same_line:
                            best = max(same_line, key=lambda a: len(a["text"]))
                        if best and re.search(r"\d{3}", best["text"]) and len(best["text"]) >= len(o["text"]) - 4:
                            o["text"] = best["text"]
                if ocr_lines:
                    used_ocr = True
                    lines = lines + [(o["x0"], o["y0"], o["x1"], o["y1"], o["text"]) for o in ocr_lines]
                    words = list(words) + [
                        (w[0], w[1], w[2], w[3], w[4], 0, li, wi)
                        for li, o in enumerate(ocr_lines)
                        for wi, w in enumerate(o["words"])
                    ]

            canvas: list[tuple[float, float, str]] = []
            title_txt: list[str] = []
            for x0, y0, x1, y1, txt in lines:
                if used_ocr:
                    txt = normalize_ocr_steel_text(txt)
                cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                if _is_title_block(cx, cy, w_pt, h_pt, strip):
                    title_txt.append(txt)
                else:
                    # CAD text insert point = bottom-left; flip PDF y-down to CAD y-up
                    canvas.append((x0, h_pt - y1, txt))

            canvas.extend(assemble_built_up_labels(canvas))
            # "G.I. PURLINS 'Z' 202 x 2.0 mm THK." -> a Z purlin callout the scanner understands
            for x, y, t in list(canvas):
                m_pz = re.search(r"(PURLINS?|GIRTS?|RUNNERS?)\b.{0,8}?\b([ZC])?\W{0,3}(\d{3})\s*[xX×*]\s*(\d(?:\.\d{1,2})?)\s*MM", t, re.I)
                if m_pz:
                    kind = (m_pz.group(2) or "Z").upper()
                    word = "GIRTS" if m_pz.group(1).upper().startswith(("GIRT", "RUNNER")) else "PURLINS"
                    canvas.append((x, y, f"{kind} {word} {m_pz.group(3)}/{m_pz.group(4)}"))
                # "2 x 20 mm. Ø DOUBLE ROD  ROOF BRACING" -> a bracing-rod callout
                m_br = re.search(r"(?:(\d)\s*[xX]\s*)?(\d{2})\s*MM\.?\s*[ØΦ]?\s*(DOUBLE\s+)?RO[DG]?", t, re.I)
                if m_br and re.search(r"BRAC|DOUBLE|\bROD", t, re.I) and not re.search(r"SAG", t, re.I):
                    dbl = " DOUBLE" if (m_br.group(1) == "2" or m_br.group(3)) else ""
                    canvas.append((x, y, f"Ø{m_br.group(2)}mm{dbl} BRACING ROD"))
            all_txt = "\n".join(t for _, _, t in canvas)
            scale = auto_calibrate_and_measure_page(
                page,
                layout,
                txt_override=("\n".join(title_txt) + "\n" + all_txt) if used_ocr else None,
                words_override=words if used_ocr else None,
            )
            # The scale written on the sheet ("SCALE : 1-100", title block "1:100") wins when the
            # dimension-text check disagrees with it: on CAD sheets the dimension check is often
            # fooled by detail views drawn at other scales.
            written = _parse_title_block_scales("\n".join(title_txt) + "\n" + all_txt)
            written_mm = PT_TO_MM * max(set(written), key=written.count) if written else None
            from engine.grid_geometry import dimension_chain_scale, grid_dimension_scale

            grid_sc = grid_dimension_scale(canvas) or dimension_chain_scale(canvas)
            own_sc = None
            if not (grid_sc and grid_sc[1] >= 3):
                own_sc = next((q for q in sheet_scales(words, page_lines(page), w_pt, h_pt, tuple(written)) if q["box"] is None), None)
            strong_dims = str(scale.confidence).startswith("High")
            if grid_sc and grid_sc[1] >= 3:
                # best evidence: grid dimension figures written between the grid bubbles
                mm_per_pt = grid_sc[0] * 1000.0
                scale_lbl = f"1:{round(mm_per_pt / PT_TO_MM)} (from {grid_sc[1]} grid dimensions)"
            elif own_sc:
                # every written dimension measured on its dimension line: right also when the sheet was printed smaller
                mm_per_pt = own_sc["k"]
                scale_lbl = f"1:{round(mm_per_pt / PT_TO_MM, 1):g} (from {own_sc['dims']} dimensions on the sheet)"
                if written_mm and abs(mm_per_pt - written_mm) / written_mm > 0.02:
                    notes.append(f"{layout}: the sheet says 1:{round(written_mm / PT_TO_MM)}, its dimensions give 1:{mm_per_pt / PT_TO_MM:.1f} (printed at another size) - using the dimensions.")
            elif scale.mm_per_pt and written_mm and not strong_dims and abs(float(scale.mm_per_pt) - written_mm) / written_mm > 0.05:
                notes.append(
                    f"{layout}: dimension check suggested {scale.equivalent_ratio} but the sheet says 1:{round(written_mm / PT_TO_MM)} - using the sheet scale."
                )
                mm_per_pt = written_mm
                scale_lbl = f"1:{round(written_mm / PT_TO_MM)} (written on sheet)"
            elif scale.mm_per_pt:
                mm_per_pt = float(scale.mm_per_pt)
                scale_lbl = f"{scale.equivalent_ratio} ({scale.confidence})"
            else:
                mm_per_pt = PT_TO_MM * DEFAULT_SCALE
                scale_lbl = f"1:{DEFAULT_SCALE} ASSUMED (no scale found)"
                notes.append(f"{layout}: drawing scale not found - lengths assume 1:{DEFAULT_SCALE}; check them.")
            u_m = mm_per_pt / 1000.0

            span = max(w_pt, h_pt)
            raw_segs, tiny = [], []
            for s in _extract_page_segments(page, min_pt=0.05):
                if s["len_pt"] < 1.0:
                    tiny.append((s["x1"], h_pt - s["y1"], s["x2"], h_pt - s["y2"]))
                    continue
                cx, cy = (s["x1"] + s["x2"]) / 2.0, (s["y1"] + s["y2"]) / 2.0
                if _is_title_block(cx, cy, w_pt, h_pt, strip):
                    continue
                raw_segs.append((s["x1"], h_pt - s["y1"], s["x2"], h_pt - s["y2"], s["len_pt"], "PDF"))
            merged = _merge_collinear(raw_segs)
            segs = [sg for sg in merged if 0.5 <= sg[4] * u_m <= 45.0 and sg[4] <= 0.78 * span]
            long_segs = [sg for sg in merged if sg[4] * u_m >= 2.0]

            ps_text = " | ".join(title_txt)
            for _, _, t in canvas:  # "UC1 254X254X73" on a detail sheet names the mark, also when that sheet is left out
                m_nm = re.search(r"\b(U[BC])(\d{1,2})\s*[:=-]?\s+(\d{3}\s*[xX×*]\s*\d{2,3}\s*[xX×*]\s*\d{2,3})\b", t)
                if m_nm:
                    named[m_nm.group(1) + m_nm.group(2)].append(f"{m_nm.group(1)} {m_nm.group(3)}")
            role = _classify_structural_sheet(layout, f"{ps_text}\n{all_txt}")
            disp = _clean_layout_display_name(layout, role, canvas)
            page_reports.append(
                {
                    "page": p_idx + 1,
                    "role": role,
                    "mode": "SHX OCR" if used_ocr else "Vector Text",
                    "scale": scale_lbl,
                    "texts": len(canvas),
                    "segments": len(segs),
                }
            )
            if role in ("RCC_EXCLUDED", "SHORING_EXCLUDED"):
                excluded.append(disp)
                continue
            if not canvas:
                continue
            contexts.append(
                {
                    "layout": layout,
                    "display_title": disp,
                    "role": role,
                    "x0": 0.0,
                    "y0": 0.0,
                    "x1": w_pt,
                    "y1": h_pt,
                    "vw": w_pt,
                    "vh": h_pt,
                    "unit_to_m": u_m,
                    "texts": canvas,
                    "label_boxes": _label_boxes(page, h_pt),
                    "struct_segs": segs,
                    "tiny_segs": [t for t in _join_tiny(tiny) if t[4] * u_m >= 0.5],
                    "long_segs": long_segs,
                    "source": "PDF",
                }
            )
    finally:
        doc.close()

    for c in contexts:
        c["named_marks"] = {k: max(set(v), key=lambda q: (v.count(q), q)) for k, v in named.items()}
    return contexts, excluded, {
        "file": fname,
        "type": "PDF (7-Step Engineering Pipeline)",
        "page_count": len(page_reports),
        "pages": page_reports,
        "layouts_processed": len(contexts),
        "layouts_excluded": len(excluded),
    }
