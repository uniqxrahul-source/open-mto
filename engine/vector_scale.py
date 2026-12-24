"""Automatic PDF vector scale calibration and structural segment measurement engine."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import math
import re
from typing import Any


PT_TO_MM = 25.4 / 72.0
STANDARD_CAD_SCALES = (10, 20, 25, 50, 75, 100, 125, 150, 200, 250, 300, 500)


@dataclass
class AutoScaleResult:
    page_label: str
    mm_per_pt: float | None
    equivalent_ratio: str
    confidence: str
    evidence: list[str] = field(default_factory=list)
    tag_lengths_m: dict[str, list[float]] = field(default_factory=dict)


def _extract_dimension_words_mm(
    words: list[tuple[Any, ...]],
    w_pt: float | None = None,
    h_pt: float | None = None,
) -> list[tuple[float, float, float, bool, str]]:
    dims: list[tuple[float, float, float, bool, str]] = []
    # Identify non-dimension label words (JOB NO, PLOT NO, TEL, FAX, DATE, REV, etc.) to ignore nearby IDs
    label_anchors: list[tuple[float, float]] = []
    for w in words:
        x0, y0, x1, y1, raw = w[:5]
        u = str(raw).strip().upper().rstrip(":.")
        if u in {"JOB", "PLOT", "SECTOR", "TEL", "FAX", "DATE", "DWG", "DRG", "SHEET", "REF", "REV", "SCALE", "PROJECT"}:
            label_anchors.append((float(x1), (float(y0) + float(y1)) / 2.0))

    for w in words:
        x0, y0, x1, y1, raw = w[:5]
        txt = str(raw).strip()
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0

        # Skip title block bottom-right corner on landscape CAD sheets
        if w_pt and h_pt and cx > 0.78 * w_pt and cy > 0.58 * h_pt:
            continue
        # Skip numeric identifiers printed next to JOB / PLOT / SHEET labels
        if any(abs(cy - ly) <= 14.0 and -10.0 <= (x0 - lx) <= 130.0 for lx, ly in label_anchors):
            continue

        m_meter = re.match(r"^(\d{1,2}\.\d{1,3})\s*m?$", txt, re.IGNORECASE)
        if m_meter:
            val_m = float(m_meter.group(1))
            if 0.8 <= val_m <= 60.0 and ("m" in txt.lower() or len(m_meter.group(1).split(".")[1]) >= 2):
                dims.append((cx, cy, val_m * 1000.0, True, txt))
            continue

        cleaned = txt.replace(",", "")
        if cleaned.isdigit():
            val_mm = int(cleaned)
            if 500 <= val_mm <= 40000 and not (2020 <= val_mm <= 2035):
                dims.append((cx, cy, float(val_mm), False, txt))
    return dims


def page_size(page: Any) -> tuple[float, float]:
    """Width and height of the page as you see it."""
    mb = getattr(page, "mediabox", None) or page.rect
    w, h = float(mb.width), float(mb.height)
    return (h, w) if getattr(page, "rotation", 0) in (90, 270) else (w, h)


def seen_from(page: Any) -> Any:
    """Function that turns two points (x0, y0, x1, y1) of the page the way you see it. PyMuPDF gives text and lines
    before the page rotation, but the page size, images and OCR after it; mixed, labels and lines of a turned sheet
    do not meet."""
    if not getattr(page, "rotation", 0):
        return lambda x0, y0, x1, y1: (x0, y0, x1, y1)
    a, b, c, d, e, f = tuple(page.rotation_matrix)
    return lambda x0, y0, x1, y1: (x0 * a + y0 * c + e, x0 * b + y0 * d + f, x1 * a + y1 * c + e, x1 * b + y1 * d + f)


def boxes_seen(page: Any, boxes: Any) -> list[tuple[float, float, float, float]]:
    """Boxes of the page turned the way you see it, corners in order."""
    turn = seen_from(page)
    out = []
    for box in boxes:
        a, b, c, d = turn(*(float(v) for v in tuple(box)[:4]))
        out.append((min(a, c), min(b, d), max(a, c), max(b, d)))
    return out


_MEASURE_NOTE = re.compile(r"\s*\d+(?:[.,]\d+)?\s*(?:sq\s*)?(?:mm|cm|m|ft|in)\b", re.I)


def drop_measurements(doc: Any) -> int:
    """Take the measuring marks a person left in a PDF reader off the open document (in memory, never in the file), so
    that their lines and lengths are not read as part of the drawing. Other notes stay: CAD programs store text as notes."""
    n = 0
    for page in doc:
        marks = [
            a.xref for a in page.annots() or []
            if a.type[1] in ("Line", "PolyLine", "Polygon")
            and ("MEASUREMENT" in (a.info.get("subject") or "").upper() or _MEASURE_NOTE.match(a.info.get("content") or ""))
        ]
        for x in marks:
            page.delete_annot(page.load_annot(x))
        n += len(marks)
    return n


def page_words_seen(page: Any) -> list[tuple[Any, ...]]:
    """`page.get_text("words")` with the boxes as you see them."""
    words = page.get_text("words") or []
    return [(*b, *w[4:]) for b, w in zip(boxes_seen(page, words), words)]


def count_pdf_primitives(page: Any) -> int:
    """Count total vector path items across all PyMuPDF drawing groups on a page."""
    return sum(len(d.get("items", [])) for d in page.get_drawings())


def count_non_titleblock_words(page: Any) -> int:
    """Count native PDF words inside the drawing canvas (excluding border title-block & footer strips)."""
    w_pt, h_pt = page_size(page)
    words = page_words_seen(page)
    cnt = 0
    for w in words:
        x0, y0, x1, y1, raw = w[:5]
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        # Exclude right-side title block strip and bottom/top margin stamps on CAD sheets
        if w_pt > h_pt and cx > 0.74 * w_pt:
            continue
        if cy > 0.94 * h_pt or cy < 0.03 * h_pt:
            continue
        txt = str(raw).strip()
        if len(txt) >= 2:
            cnt += 1
    return cnt


def _extract_page_segments(page: Any, min_pt: float = 15.0) -> list[dict[str, Any]]:
    w_pt, h_pt = page_size(page)
    max_h_pt = 0.82 * w_pt
    max_v_pt = 0.82 * h_pt
    max_border_pt = 0.86 * max(w_pt, h_pt)

    turn = seen_from(page)
    raw_segs: list[dict[str, Any]] = []
    for d in page.get_drawings():
        for it in d.get("items", []):
            kind = it[0]
            if kind == "l":
                p1, p2 = it[1], it[2]
                x1, y1, x2, y2 = turn(float(p1.x), float(p1.y), float(p2.x), float(p2.y))
                length_pt = math.hypot(x2 - x1, y2 - y1)
                if min_pt <= length_pt <= max_border_pt:
                    ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180.0
                    orient = "H" if (ang < 5.0 or ang > 175.0) else ("V" if 85.0 < ang < 95.0 else "Diag")
                    if orient == "H" and length_pt > max_h_pt:
                        continue
                    if orient == "V" and length_pt > max_v_pt:
                        continue
                    raw_segs.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "len_pt": length_pt, "orient": orient})
            elif kind == "re":
                rc = it[1]
                ax, ay, bx, by = turn(float(rc.x0), float(rc.y0), float(rc.x1), float(rc.y1))
                rx0, ry0, rx1, ry1 = min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)
                rw, rh = abs(rx1 - rx0), abs(ry1 - ry0)
                if min(rw, rh) <= 12.0 and min_pt <= max(rw, rh) <= max_border_pt:
                    if rw >= rh and rw <= max_h_pt:
                        ym = (ry0 + ry1) / 2.0
                        raw_segs.append({"x1": rx0, "y1": ym, "x2": rx1, "y2": ym, "len_pt": rw, "orient": "H"})
                    elif rh > rw and rh <= max_v_pt:
                        xm = (rx0 + rx1) / 2.0
                        raw_segs.append({"x1": xm, "y1": ry0, "x2": xm, "y2": ry1, "len_pt": rh, "orient": "V"})
    return raw_segs


def _point_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _parse_title_block_scales(txt: str) -> list[int]:
    s1 = [int(m) for m in re.findall(r"(?i)(?:scale|ech|echelle)?\s*:?\s*1\s*[:/]\s*(\d{1,4})\b", txt or "") if 5 <= int(m) <= 1000]
    s2 = [int(m) for m in re.findall(r"(?i)(?:scale|ech|echelle)\s*[:=\-]?\s*1\s*-\s*(\d{1,4})\b", txt or "") if 5 <= int(m) <= 1000]
    return s1 + s2


def auto_calibrate_and_measure_page(
    page: Any,
    page_label: str,
    profile_matches: list[tuple[str, str, tuple[float, float]]] | None = None,
    txt_override: str | None = None,
    words_override: list[tuple[Any, ...]] | None = None,
) -> AutoScaleResult:
    txt = txt_override if txt_override is not None else page.get_text()
    words = words_override if words_override is not None else page_words_seen(page)
    w_pt, h_pt = page_size(page)
    segs = _extract_page_segments(page, min_pt=18.0)
    dims = _extract_dimension_words_mm(words, w_pt=w_pt, h_pt=h_pt)
    title_scales = _parse_title_block_scales(txt)
    title_ratios = {round(PT_TO_MM * n, 3): n for n in title_scales}

    candidates: list[tuple[float, float, float, str]] = []
    for cx, cy, val_mm, _, raw_txt in dims:
        for s in segs:
            if s["len_pt"] < 25.0:
                continue
            if s["orient"] == "H":
                x_min, x_max = min(s["x1"], s["x2"]), max(s["x1"], s["x2"])
                if x_min - 8.0 <= cx <= x_max + 8.0 and abs(cy - s["y1"]) <= 22.0:
                    ratio = val_mm / s["len_pt"]
                    if 1.0 <= ratio <= 500.0:
                        candidates.append((ratio, val_mm, s["len_pt"], f"{raw_txt} -> {ratio:.2f} mm/pt"))
            elif s["orient"] == "V":
                y_min, y_max = min(s["y1"], s["y2"]), max(s["y1"], s["y2"])
                if y_min - 8.0 <= cy <= y_max + 8.0 and abs(cx - s["x1"]) <= 22.0:
                    ratio = val_mm / s["len_pt"]
                    if 1.0 <= ratio <= 500.0:
                        candidates.append((ratio, val_mm, s["len_pt"], f"{raw_txt} -> {ratio:.2f} mm/pt"))

    mm_per_pt: float | None = None
    confidence = "Uncalibrated"
    evidence: list[str] = []

    if candidates:
        clusters: list[list[tuple[float, float, float, str]]] = []
        for cand in sorted(candidates, key=lambda x: x[0]):
            placed = False
            for cl in clusters:
                mean_r = sum(c[0] for c in cl) / len(cl)
                if abs(cand[0] - mean_r) / max(mean_r, 1e-6) <= 0.025:
                    cl.append(cand)
                    placed = True
                    break
            if not placed:
                clusters.append([cand])

        def _score(cl: list[tuple[float, float, float, str]]) -> tuple[int, int, int, float]:
            distinct_dims = len({round(c[1]) for c in cl})
            mean_r = sum(c[0] for c in cl) / len(cl)
            matches_title = int(any(abs(mean_r - tr) / tr <= 0.03 for tr in title_ratios))
            avg_seg = sum(c[2] for c in cl) / len(cl)
            return (distinct_dims, matches_title, len(cl), avg_seg)

        best_cl = max(clusters, key=_score)
        raw_r = sum(c[0] for c in best_cl) / len(best_cl)
        distinct_dims = len({round(c[1]) for c in best_cl})
        if (
            distinct_dims == 1
            and len(best_cl) < 3
            and title_ratios
            and not any(abs(raw_r - tr) / tr <= 0.65 for tr in title_ratios)
        ):
            dom = max(set(title_scales), key=title_scales.count)
            mm_per_pt = PT_TO_MM * dom
            confidence = f"Estimated (Title Block 1:{dom})"
            evidence = [f"1:{dom} text match (rejected noisy single match {round(raw_r, 2)})"]
        else:
            snapped = raw_r
            for n in STANDARD_CAD_SCALES:
                std_r = PT_TO_MM * n
                if abs(raw_r - std_r) / std_r <= 0.01:
                    snapped = std_r
                    break
            mm_per_pt = snapped
            confidence = "High (Vector Dim Consensus)" if distinct_dims >= 2 else "Medium (Single Vector Dim)"
            evidence = list(dict.fromkeys(c[3] for c in best_cl))[:4]
    elif title_scales:
        dom = max(set(title_scales), key=title_scales.count)
        mm_per_pt = PT_TO_MM * dom
        confidence = f"Estimated (Title Block 1:{dom})"
        evidence = [f"1:{dom} text match"]

    if mm_per_pt is None:
        return AutoScaleResult(page_label=page_label, mm_per_pt=None, equivalent_ratio="Unscaled / Raster", confidence="Needs Review")

    approx = round(mm_per_pt / PT_TO_MM)
    eq_ratio = f"1:{approx}" if approx >= 1 else "Custom"

    tag_lengths_m: dict[str, list[float]] = defaultdict(list)
    if profile_matches:
        for _, canon, (cx, cy) in profile_matches:
            best_score: tuple[int, float] | None = None
            best_len: float | None = None
            for s in segs:
                l_m = (s["len_pt"] * mm_per_pt) / 1000.0
                if not (0.8 <= l_m <= 30.0):
                    continue
                dist = _point_to_seg_dist(cx, cy, s["x1"], s["y1"], s["x2"], s["y2"])
                if dist < 32.0:
                    tier = 0 if l_m >= 3.0 else 1
                    score = (tier, round(dist, 2))
                    if best_score is None or score < best_score:
                        best_score = score
                        best_len = round(l_m, 3)
            if best_len is not None:
                tag_lengths_m[canon].append(best_len)

    return AutoScaleResult(
        page_label=page_label,
        mm_per_pt=round(mm_per_pt, 5),
        equivalent_ratio=eq_ratio,
        confidence=confidence,
        evidence=evidence,
        tag_lengths_m=dict(tag_lengths_m),
    )
