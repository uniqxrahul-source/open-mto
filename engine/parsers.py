"""CAD (DXF) and Vector/SHX PDF inspection & automated take-off extractor."""

from __future__ import annotations

from collections import Counter, defaultdict
import logging
import math
import os
import statistics
import re
import tempfile
from typing import Any

import ezdxf
import pymupdf as fitz

from engine.catalog import lookup_profile, parse_circular_diameter_mm, repair_i_section_designation
from engine.ocr_fallback import extract_ocr_page_words, normalize_ocr_steel_text
from engine.parametric import normalize_cad_symbols
from engine.vector_scale import auto_calibrate_and_measure_page, boxes_seen, count_non_titleblock_words, count_pdf_primitives, drop_measurements


PROFILE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])("
    r"(?:HEA|HEB|HEM|HE)\s*\d{2,4}(?:\s*[ABM]{1,2})?|"
    r"IPE\s*\d{2,3}(?:\s*[AORV])?|"
    r"(?:1/2\s+)?(?:UKB|UKC|UBP|UB|UC|RSJ|RSC)\s*\d{3}\s*[xX×*]\s*\d{2,3}\s*[xX×*]\s*\d+(?:\.\d+)?|"
    r"W\s*\d{1,2}\s*[xX×*]\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?)?|"
    r"(?:SHS|RHS|SHHF|SH|CHS|TUB)\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?){1,2}(?:\s*mm)?|"
    r"(?:UPN|PFC|CH)\s*\d{2,3}(?:\s*[xX×*]\s*\d+\s*[xX×*]\s*\d+(?:\.\d+)?)?|"
    r"(?:L\s*-?|EA|UA)\s*\d{2,3}\s*[xX×*]\s*\d{2,3}\s*[xX×*]\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?)?(?:\s*mm)?|"
    r"[ZC]\s*(?:PURLINS?|GIRTS?|EAVE\s*BEAMS?)?\s*-?\s*(?:7[5-9]|[89]\d|[1-9]\d{2})\s*/\s*\d+(?:\.\d+)?(?:\s*mm)?|"
    r"[ZC]\s*-?\s*(?:7[5-9]|[89]\d|[1-9]\d{2})\s*[xX×*]\s*\d{2,3}(?:\s*[xX×*]\s*\d{1,3}(?:\.\d+)?)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?)?(?:\s*mm)?|"
    r"(?:RD|DIA)\s*\d+(?:\.\d+)?(?:\s*mm?)?|"
    r"(?:ROD\s*:?\s*)?Ø\s*\d+(?:\.\d+)?(?:\s*mm?)?|"
    r"\d+(?:\.\d+)?\s*mm?\s*Dia|"
    r"U\d{2,4}\s+\d{2,4}\s*[xX×*]\s*\d{2,4}\s*[xX×*]\s*\d{2,4}\s*[xX×*]\s*\d+(?:\.\d+)?(?:\s*mm)?|"
    r"\d{3,4}\s*[xX×*]\s*\d{3,4}\s*[xX×*]\s*\d{3,4}\s*[xX×*]\s*\d+(?:\.\d+)?\s*mm|"
    r"\d{2,4}(?:\.\d+)?\s*[xX×*]\s*\d{2,4}(?:\.\d+)?\s*[xX×*]\s*\d+(?:\.\d+)?(?:\s*mm)?|"
    r"(?:PL|MS)\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?){0,2}\s*(?:mm)?|"
    r"BU\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?){3}|"
    r"BU\s*W\s*\d+(?:\s*[/\-]\s*\d+)?\s*[xX×*]\s*\d+\s*(?:-|/|[xX])?\s*F\s*\d+\s*[xX×*]\s*\d+|"
    r"CR\s*\d{2,3}|"
    r"GRT\s*\d+(?:\.\d+)?(?:\s*[xX×*]\s*\d+(?:\.\d+)?){1,2}\s*(?:mm)?"
    r")(?![A-Za-z0-9])",
    re.I,
)

_NO_LENGTH_LAYER_RE = re.compile(r"(?:BORDER|TITLE|FRAME|HATCH|DEFPOINTS|VIEWPORT|DIM|GRID|AXIS|ANNO|TEXT)", re.I)


def _clean_cad_text(raw: str) -> str:
    s = str(raw or "")
    s = s.replace("\\P", " ").replace("\\p", " ")
    s = re.sub(r"\\[fFhHwWcCtTqQaAoOlL][^;{}]*;", " ", s)
    s = re.sub(r"\\[LlOoKk]", " ", s)
    s = s.replace("{", " ").replace("}", " ")
    s = normalize_cad_symbols(s)
    # "Z30020" is a Z 300 deep and 2.0 thick; "C20020" only when the text says that it is a purlin or girt
    s = re.sub(r"(?<![A-Za-z0-9])Z\s*-?\s*([1-4]\d{2})([1-3]\d)(?![\d./xX])", lambda m: f"Z {m.group(1)}/{int(m.group(2)) / 10}", s, flags=re.I)
    if re.search(r"PURLIN|GIRT", s, re.I):
        s = re.sub(r"(?<![A-Za-z0-9])C\s*-?\s*([1-4]\d{2})([1-3]\d)(?![\d./xX])", lambda m: f"C {m.group(1)}/{int(m.group(2)) / 10}", s, flags=re.I)
    # metric "HSS 254x254x7.9" is a square or rectangular hollow section (30 mm and up: "HSS 10x10x0.5" is in inches)
    s = re.sub(r"(?<![A-Za-z0-9])HSS\s*((?:[3-9]\d|\d{3})(?:\.\d+)?)\s*[xX×*]\s*((?:[3-9]\d|\d{3})(?:\.\d+)?)\s*[xX×*]\s*(\d{1,2}(?:\.\d+)?)(?![\d./])", lambda m: f"{'SHS' if float(m.group(1)) == float(m.group(2)) else 'RHS'} {m.group(1)}x{m.group(2)}x{m.group(3)}", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


def _is_non_steel_callout(raw: str, trailing: str = "", context: str = "") -> bool:
    u = raw.upper().strip()
    if re.match(r"^C\s*\d{1,2}\s*[/X×*]\s*\d{2}\b", u):
        return True
    if any(kw in u for kw in ("PILE", "BORED", "SHAFT", "RCC", "CONCRETE", "FOOTING", "MANHOLE")):
        return True
    if "Ø" in u or "DIA" in u or u.startswith("RD"):
        if re.match(r"^\s*(?:HOLE|HOLES|SLOTTED|BOLT\s*HOLE|WASHER|WELD)", trailing, re.I):
            return True
        if re.search(r"@\s*\d+|C\s*/\s*C|STIRRUP|LINK|REBAR|REINF|MESH|DOWEL|MAIN\s*BAR|TOP\s*BAR|BOT|DISTRIBUTION|TIES|CHAIRS", context, re.I):
            if not re.search(r"SAG|TIE\s*ROD", context, re.I):
                return True
    dia = parse_circular_diameter_mm(u)
    if dia and dia > 100 and not u.startswith("CHS"):
        return True
    return False


def _extract_profile_tokens(
    text: str,
    db_records: dict[str, dict[str, Any]],
    sheet_role: str = "",
    rejected: list[str] | None = None,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Find steel callouts in one text string. Tokens that are clearly a UB/UC size whose
    weight was clipped by OCR ('610x229x1') are rejected (listed in `rejected`) rather
    than turned into fake plates or zero-weight rows."""
    cleaned = _clean_cad_text(text)
    found: list[tuple[str, str, dict[str, Any]]] = []
    for m in PROFILE_PATTERN.finditer(cleaned):
        raw = re.sub(r"\s+", " ", m.group(1).strip()).upper()
        trailing = cleaned[m.end() : m.end() + 24]
        ctx = cleaned[max(0, m.start() - 24) : m.end() + 32]
        if _is_non_steel_callout(raw, trailing, ctx):
            continue
        if sheet_role == "FOUNDATION" and parse_circular_diameter_mm(raw) and not re.search(r"SAG|TIE\s*ROD", ctx, re.I):
            continue
        rec = lookup_profile(db_records, raw)
        # Drop Z/C false positives if resolve_parametric_profile rejected them
        if not rec and re.match(r"^[ZC]\b", raw):
            continue
        if not rec:
            _, ib_status = repair_i_section_designation(raw, db_records)
            if ib_status in ("ib_family", "ambiguous"):
                if rejected is not None:
                    rejected.append(raw)
                continue
        canon = rec["profile"] if rec else raw
        if rec.get("category") == "Plates":
            canon = re.sub(r"\.0(?=[X×*M\s]|$)", "", canon)
        found.append((raw, canon, rec))
    return found


def _classify_sheet_role(label: str, text: str) -> str:
    head_tail = (text or "")[:16000].upper()
    combined = f"{label.upper()}\n{head_tail}"

    if re.search(r"\bANCHOR\s+BOLT\s+(?:LAYOUT|PLAN|SETTING)\b", combined):
        return "ANCHOR_PLAN"
    if re.search(r"\bSTAIRCASE\b", combined):
        return "PLAN"
    if re.search(
        r"\b(?:ROOF\s+CONNECTIONS?|CONNECTION\s+DETAILS?|SPLICE\s+DETAILS?|BASE\s+PLATE\s+DETAILS?|DETAILS?\s+SHEET)\b",
        combined,
    ):
        return "DETAIL"
    if re.search(
        r"\b(?:RIGID\s+FRAME\s+ELEVATION|SIDE\s+WALL\s+ELEVATION|END\s+WALL\s+ELEVATION|FRAME\s+ELEVATION|GABLE\s+(?:FRAME|ELEVATION))\b",
        combined,
    ):
        return "ELEVATION"
    if re.search(
        r"\b(?:MEZZANINE(?:\s+FLOOR)?\s+(?:FRAMING|BEAMS?|LAYOUT|PLAN)|MEZZANINE\.\s*FLOOR|ROOF\s+(?:FRAMING|PLAN|SLOPE)|LOADS\s+CONSIDERED\s*:?\s*\(ROOF\)|FRAMING\s+PLAN|FLOOR\s+PLAN)\b",
        combined,
    ):
        return "PLAN"
    if re.search(r"\b(?:TYPICAL\s+(?:CONNECTION|JOINT)\s+DETAILS?|CROSS\s+SECTION|SECTION\s+[A-Z0-9]+-[A-Z0-9]+)\b", combined):
        return "ELEVATION" if "SECTION" in combined else "DETAIL"
    if re.search(r"\b(?:FOUNDATION\s+(?:PLAN|LAYOUT)|FOOTING\s+(?:LAYOUT|DETAIL)|PEDESTAL|TIE\s+BEAM|GRADE\s+BEAM|SLAB\s+ON\s+GRADE)\b", combined):
        return "FOUNDATION"
    if re.search(r"\b(?:COLUMN\s+SCHEDULE|BEAM\s+SCHEDULE|PURLIN\s+SCHEDULE|GENERAL\s+NOTES|DESIGN\s+NOTES)\b", combined):
        return "SCHEDULE"

    lbl_u = label.upper()
    if "ANCHOR" in lbl_u:
        return "ANCHOR_PLAN"
    if "DETAIL" in lbl_u:
        return "DETAIL"
    if "ELEV" in lbl_u or "SECTION" in lbl_u or "FRAME" in lbl_u or "WALL" in lbl_u:
        return "ELEVATION"
    if "FOUND" in lbl_u or "FOOTING" in lbl_u:
        return "FOUNDATION"
    if "SCHED" in lbl_u or "NOTE" in lbl_u:
        return "SCHEDULE"
    return "PLAN"


def _pt_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _dxf_seg_endpoints(entity: Any) -> list[tuple[float, float, float, float, float]]:
    et = entity.dxftype()
    out: list[tuple[float, float, float, float, float]] = []
    if et == "LINE":
        s, e = entity.dxf.start, entity.dxf.end
        l_raw = math.hypot(e.x - s.x, e.y - s.y)
        if l_raw > 0:
            out.append((float(s.x), float(s.y), float(e.x), float(e.y), l_raw))
    elif et == "LWPOLYLINE":
        pts = list(entity.get_points("xy"))
        if len(pts) >= 2:
            for i in range(len(pts) - 1):
                x1, y1 = float(pts[i][0]), float(pts[i][1])
                x2, y2 = float(pts[i + 1][0]), float(pts[i + 1][1])
                l_raw = math.hypot(x2 - x1, y2 - y1)
                if l_raw > 0:
                    out.append((x1, y1, x2, y2, l_raw))
            if entity.closed and len(pts) > 2:
                x1, y1 = float(pts[-1][0]), float(pts[-1][1])
                x2, y2 = float(pts[0][0]), float(pts[0][1])
                l_raw = math.hypot(x2 - x1, y2 - y1)
                if l_raw > 0:
                    out.append((x1, y1, x2, y2, l_raw))
    return out


def _flatten_dxf_space(space: Any, max_depth: int = 2, max_block_ents: int = 600):
    """Yield primitives from DXF space while safely flattening non-hatch INSERT blocks and ATTRIBs."""
    stack: list[tuple[Any, int]] = [(ent, 0) for ent in space]
    while stack:
        ent, depth = stack.pop()
        et = ent.dxftype()
        if et == "INSERT":
            for att in getattr(ent, "attribs", []):
                yield att
            blk_name = str(getattr(ent.dxf, "name", ""))
            if depth < max_depth and not blk_name.startswith("*"):
                try:
                    cnt = 0
                    for ve in ent.virtual_entities():
                        stack.append((ve, depth + 1))
                        cnt += 1
                        if cnt >= max_block_ents:
                            break
                except Exception:
                    pass
        else:
            yield ent


def _extract_dxf_viewports(doc: Any) -> list[dict[str, Any]]:
    viewports: list[dict[str, Any]] = []
    for lay in doc.layouts:
        if lay.name.lower() == "model":
            continue
        ps_texts: list[str] = []
        lay_vps: list[dict[str, Any]] = []
        for ent in _flatten_dxf_space(lay, max_depth=1, max_block_ents=250):
            et = ent.dxftype()
            if et in ("TEXT", "MTEXT", "ATTRIB"):
                raw = ent.text if et == "MTEXT" else getattr(ent.dxf, "text", "")
                ct = _clean_cad_text(str(raw or ""))
                if ct:
                    ps_texts.append(ct)
            elif et == "VIEWPORT":
                vp_id = int(getattr(ent.dxf, "id", 0) or 0)
                pw = float(getattr(ent.dxf, "width", 0.0) or 0.0)
                ph = float(getattr(ent.dxf, "height", 0.0) or 0.0)
                vh = float(getattr(ent.dxf, "view_height", 0.0) or 0.0)
                if pw <= 1e-3 or ph <= 1e-3 or vh <= 1e-3:
                    continue
                tgt = getattr(ent.dxf, "view_target_point", (0.0, 0.0, 0.0))
                vc = getattr(ent.dxf, "view_center_point", (0.0, 0.0))
                ps_ctr = getattr(ent.dxf, "center", (0.0, 0.0))
                # Skip PaperSpace master editor canvas (id=1, or 1:1 height & center matching PS view)
                if vp_id == 1 or (
                    abs(vh - ph) <= 0.5
                    and abs(float(vc[0]) - float(ps_ctr[0])) <= 0.5
                    and abs(float(vc[1]) - float(ps_ctr[1])) <= 0.5
                    and abs(float(tgt[0])) < 1e-3
                    and abs(float(tgt[1])) < 1e-3
                ):
                    continue
                cx = float(tgt[0]) + float(vc[0])
                cy = float(tgt[1]) + float(vc[1])
                vw = vh * (pw / ph)
                lay_vps.append(
                    {
                        "layout": lay.name,
                        "x0": cx - vw / 2.0,
                        "y0": cy - vh / 2.0,
                        "x1": cx + vw / 2.0,
                        "y1": cy + vh / 2.0,
                        "vw": vw,
                        "vh": vh,
                        "paper_area": pw * ph,
                    }
                )
        if not lay_vps:
            continue
        ps_joined = " | ".join(ps_texts)
        sheet_codes = re.findall(r"\bS-\d{1,3}\b", ps_joined.upper())
        code_lbl = sheet_codes[0] if sheet_codes else ""
        title_cands = [
            t
            for t in ps_texts
            if any(k in t.upper() for k in ("PLAN", "ELEVATION", "SECTION", "DETAIL", "STAIRCASE", "ANCHOR", "ROOF", "MEZZANINE", "FRAME", "WALL"))
            and 4 <= len(t) <= 65
        ]
        short_title = title_cands[0] if title_cands else ""
        base_lbl = f"{code_lbl} {short_title}".strip() if (code_lbl or short_title) else lay.name
        label = f"{lay.name}: {base_lbl}" if base_lbl != lay.name else lay.name
        max_pa = max(v["paper_area"] for v in lay_vps)
        role = _classify_sheet_role(label, ps_joined)
        for idx, vp in enumerate(lay_vps):
            is_key = len(lay_vps) > 1 and vp["paper_area"] < 0.28 * max_pa
            vp["label"] = label if idx == 0 else f"{label} (View {idx + 1})"
            vp["role"] = "KEY_PLAN" if is_key else role
            vp["ps_text"] = ps_joined
            viewports.append(vp)
    return viewports


def _detect_viewport_unit_to_m(
    dims_raw: list[float],
    segs_raw: list[tuple[float, float, float, float, float, str]],
    vp_span: float,
    insunits: int,
) -> float:
    if insunits == 5:
        return 0.01
    mid_segs = [s[4] for s in segs_raw if (0.015 * vp_span) <= s[4] <= (0.72 * vp_span)]
    if vp_span <= 450.0 and (not mid_segs or statistics.median(mid_segs) < 120.0):
        return 1.0
    dims = [d for d in dims_raw if d > 0.05]
    if len(dims) >= 2:
        med = statistics.median(dims)
        if med < 120.0 and max(dims) < 350.0:
            return 1.0
        return 0.001
    if insunits == 6 and (not mid_segs or statistics.median(mid_segs) < 120.0):
        return 1.0
    return 0.001


def inspect_dxf_bytes(file_bytes: bytes, filename: str, db_records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    logging.getLogger("ezdxf").setLevel(logging.CRITICAL)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".dxf", delete=False) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name
        doc = ezdxf.readfile(tmp_path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    msp = doc.modelspace()
    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    layouts = [lay.name for lay in doc.layouts if lay.name.lower() != "model"]
    viewports = _extract_dxf_viewports(doc)

    layers: Counter[str] = Counter()
    all_segments: list[tuple[float, float, float, float, float, str]] = []
    all_dims: list[tuple[float, float, float]] = []
    all_texts: list[tuple[float, float, str, str]] = []

    for ent_idx, ent in enumerate(_flatten_dxf_space(msp)):
        et = ent.dxftype()
        layer = str(getattr(ent.dxf, "layer", "0"))
        layers[layer] += 1
        if et in ("LINE", "LWPOLYLINE"):
            for x1, y1, x2, y2, l_raw in _dxf_seg_endpoints(ent):
                all_segments.append((x1, y1, x2, y2, l_raw, layer))
        elif et == "DIMENSION":
            meas = float(getattr(ent.dxf, "actual_measurement", 0.0) or 0.0)
            dp = getattr(ent.dxf, "defpoint", None)
            tp = getattr(ent.dxf, "text_midpoint", None)
            pt = tp if tp is not None else dp
            if meas > 0 and pt is not None:
                all_dims.append((float(pt.x), float(pt.y), meas))
            ovr = str(getattr(ent.dxf, "text", "") or "")
            if ovr and ovr != "<>" and pt is not None:
                all_texts.append((float(pt.x), float(pt.y), ovr, f"dim_{ent_idx}"))
        elif et in ("TEXT", "MTEXT", "ATTRIB"):
            raw = ent.text if et == "MTEXT" else getattr(ent.dxf, "text", "")
            ins = getattr(ent.dxf, "insert", None)
            if ins is not None and raw:
                all_texts.append((float(ins.x), float(ins.y), str(raw), f"txt_{ent_idx}_{round(ins.x, 1)}_{round(ins.y, 1)}"))

    if not viewports:
        xs = [x for s in all_segments for x in (s[0], s[2])] + [t[0] for t in all_texts]
        ys = [y for s in all_segments for y in (s[1], s[3])] + [t[1] for t in all_texts]
        x0, x1 = (min(xs) - 1.0, max(xs) + 1.0) if xs else (0.0, 100.0)
        y0, y1 = (min(ys) - 1.0, max(ys) + 1.0) if ys else (0.0, 100.0)
        viewports = [
            {
                "layout": "Model",
                "label": os.path.splitext(filename)[0],
                "role": _classify_sheet_role(filename, " ".join(t[2] for t in all_texts[:60])),
                "ps_text": "",
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "vw": max(x1 - x0, 1.0),
                "vh": max(y1 - y0, 1.0),
                "paper_area": 1.0,
            }
        ]

    # Assign each ModelSpace text item to at most one primary viewport (non-key-plan & tightest box first)
    role_prio = {"PLAN": 0, "ANCHOR_PLAN": 0, "ELEVATION": 1, "DETAIL": 2, "SCHEDULE": 3, "KEY_PLAN": 9}
    vp_order = sorted(range(len(viewports)), key=lambda i: (role_prio.get(viewports[i]["role"], 4), viewports[i]["vw"] * viewports[i]["vh"]))
    vp_texts: dict[int, list[tuple[float, float, str]]] = defaultdict(list)
    seen_ent_ids: set[str] = set()

    for ix, iy, raw, eid in all_texts:
        if eid in seen_ent_ids:
            continue
        for vi in vp_order:
            vp = viewports[vi]
            if vp["role"] == "KEY_PLAN":
                continue
            if vp["x0"] <= ix <= vp["x1"] and vp["y0"] <= iy <= vp["y1"]:
                vp_texts[vi].append((ix, iy, raw))
                seen_ent_ids.add(eid)
                break

    global_hits: Counter[str] = Counter()
    global_lengths: dict[str, list[float]] = defaultdict(list)
    viewport_reports: list[dict[str, Any]] = []

    for vi, vp in enumerate(viewports):
        if vp["role"] == "KEY_PLAN":
            continue
        texts_in_vp = vp_texts.get(vi, [])
        if not texts_in_vp:
            continue

        x0, y0, x1, y1 = vp["x0"], vp["y0"], vp["x1"], vp["y1"]
        vp_span = max(vp["vw"], vp["vh"])
        vp_segs = [
            s
            for s in all_segments
            if (x0 <= s[0] <= x1 and y0 <= s[1] <= y1) or (x0 <= s[2] <= x1 and y0 <= s[3] <= y1)
        ]
        vp_dims = [d[2] for d in all_dims if x0 <= d[0] <= x1 and y0 <= d[1] <= y1]
        unit_to_m = _detect_viewport_unit_to_m(vp_dims, vp_segs, vp_span, insunits)

        max_seg_raw = 0.78 * vp_span
        struct_segs = [
            s
            for s in vp_segs
            if 0.5 <= (s[4] * unit_to_m) <= 45.0
            and s[4] <= max_seg_raw
            and not _NO_LENGTH_LAYER_RE.search(s[5])
        ]
        if not struct_segs:
            struct_segs = [s for s in vp_segs if 0.5 <= (s[4] * unit_to_m) <= 45.0 and s[4] <= max_seg_raw]

        # Update role using ModelSpace sheet text too when PaperSpace had minimal title
        ms_sample = " ".join(_clean_cad_text(t[2]) for t in texts_in_vp)
        sheet_role = _classify_sheet_role(vp["label"], f"{vp['ps_text']}\n{ms_sample}")

        sheet_hits: Counter[str] = Counter()
        sheet_lens: dict[str, list[float]] = defaultdict(list)
        max_dist_raw = max(4.0 / max(unit_to_m, 1e-4), 0.08 * min(vp["vw"], vp["vh"]))

        for ix, iy, raw in texts_in_vp:
            for _, canon, rec in _extract_profile_tokens(raw, db_records, sheet_role=sheet_role):
                sheet_hits[canon] += 1
                global_hits[canon] += 1
                if rec.get("default_length_m"):
                    dl = float(rec["default_length_m"])
                    sheet_lens[canon].append(dl)
                    global_lengths[canon].append(dl)
                    continue
                best_d, best_l = float("inf"), None
                for sx1, sy1, sx2, sy2, l_raw, _ in struct_segs:
                    d = _pt_to_seg_dist(ix, iy, sx1, sy1, sx2, sy2)
                    if d < best_d:
                        best_d, best_l = d, l_raw * unit_to_m
                if best_l is not None and best_d <= max_dist_raw and 0.5 <= best_l <= 45.0:
                    # Columns viewed in top-down plans cannot use horizontal floor slab outlines (> 12m)
                    is_col = sheet_role in ("PLAN", "ANCHOR_PLAN") and any(k in canon.upper() for k in ("UC ", "UKC ", "SHS "))
                    if is_col and best_l > 12.0:
                        continue
                    rl = round(best_l, 2)
                    sheet_lens[canon].append(rl)
                    global_lengths[canon].append(rl)

        if sheet_hits:
            viewport_reports.append(
                {
                    "label": vp["label"],
                    "layout": vp["layout"],
                    "role": sheet_role,
                    "unit_to_m": unit_to_m,
                    "unit_label": "m" if unit_to_m == 1.0 else ("cm" if unit_to_m == 0.01 else "mm"),
                    "hits": dict(sheet_hits),
                    "tag_lengths_m": {k: v for k, v in sheet_lens.items()},
                }
            )

    return {
        "file": filename,
        "type": "DXF",
        "insunits": insunits,
        "unit_to_m": viewport_reports[0]["unit_to_m"] if viewport_reports else (1.0 if insunits == 6 else 0.001),
        "layouts": layouts,
        "viewports": viewport_reports,
        "top_layers": [{"layer": k, "entities": v} for k, v in layers.most_common(12)],
        "profile_hits": [{"profile": k, "hits": v, "resolved": bool(lookup_profile(db_records, k))} for k, v in global_hits.most_common()],
        "tag_lengths_m": dict(global_lengths),
        "segment_count": len(all_segments),
    }


def _find_tag_coords(page: Any, raw_tag: str, words_override: list[tuple[Any, ...]] | None = None) -> list[tuple[float, float]]:
    if words_override is None:
        rects = boxes_seen(page, page.search_for(raw_tag))
        if rects:
            return [((r[0] + r[2]) / 2.0, (r[1] + r[3]) / 2.0) for r in rects]
        return []
    tokens = re.findall(r"[A-Z0-9]+", raw_tag.upper())
    if not tokens:
        return []
    coords: list[tuple[float, float]] = []
    seen: set[tuple[int, int]] = set()
    w_norms = [(w[0], w[1], w[2], w[3], re.sub(r"[^A-Z0-9]", "", str(w[4]).upper())) for w in words_override]
    for x0, y0, x1, y1, wn in w_norms:
        if wn == tokens[0] or (tokens[0] in wn and len(tokens) == 1):
            key = (int(round(x0 / 12.0)), int(round(y0 / 12.0)))
            if key not in seen:
                seen.add(key)
                coords.append(((x0 + x1) / 2.0, (y0 + y1) / 2.0))
    return coords


def inspect_pdf_bytes(file_bytes: bytes, filename: str, db_records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    doc = fitz.open(stream=file_bytes, filetype="pdf")
    try:
        drop_measurements(doc)
        profile_hits: Counter[str] = Counter()
        pages_info = []
        for idx in range(len(doc)):
            page = doc[idx]
            txt = page.get_text("text") or ""
            paths = count_pdf_primitives(page)
            words = len(txt.split())
            for _, canon, _ in _extract_profile_tokens(txt, db_records):
                profile_hits[canon] += 1
            pages_info.append(
                {
                    "page": idx + 1,
                    "words": words,
                    "vector_paths": paths,
                    "is_shx_or_raster": (words == 0 and paths > 100) or paths < 50,
                }
            )
        return {
            "file": filename,
            "type": "PDF",
            "page_count": len(doc),
            "pages": pages_info,
            "profile_hits": [{"profile": k, "hits": v, "resolved": bool(lookup_profile(db_records, k))} for k, v in profile_hits.most_common()],
        }
    finally:
        doc.close()


def _deduplicate_sheet_entries(
    sheet_entries: list[tuple[str, str, dict[str, Any], dict[str, Any]]],
    notes: list[str],
) -> list[dict[str, Any]]:
    """
    Prevent cross-sheet double/triple counting when Plan, Anchor Bolt, Elevation,
    Schedule, and Detail drawings coexist in the same upload batch or DXF file.
    """
    distinct_sheets = {sheet for _, sheet, _, _ in sheet_entries}
    if len(distinct_sheets) <= 1:
        return [row for _, _, row, _ in sheet_entries]

    anchor_profs: set[str] = set()
    plan_profs: set[str] = set()
    elev_profs: set[str] = set()
    elev_heights: dict[str, list[float]] = defaultdict(list)
    for role, _, row, rec in sheet_entries:
        if rec.get("category") == "Plates":
            continue
        prof = row["profile"]
        if role == "ANCHOR_PLAN":
            anchor_profs.add(prof)
        elif role == "PLAN":
            plan_profs.add(prof)
        elif role == "ELEVATION":
            elev_profs.add(prof)
            if 0.5 <= float(row["length_m"]) <= 14.0 and "default 6.0m" not in str(row.get("remarks", "")):
                elev_heights[prof].append(float(row["length_m"]))

    primary_profs = anchor_profs | plan_profs
    primary_or_elev = primary_profs | elev_profs
    suppressed: Counter[str] = Counter()
    kept_rows: list[dict[str, Any]] = []

    for role, _, row, rec in sheet_entries:
        prof = row["profile"]
        is_plate = rec.get("category") == "Plates" or bool(rec.get("default_length_m"))

        # Deduplicate column echoes across Anchor Plan & Framing Plan (keep Anchor Plan primary for UC/columns)
        if role == "PLAN" and prof in anchor_profs and any(k in prof.upper() for k in ("UC ", "UKC", "HE")):
            suppressed[f"{prof} (Framing repeat of Anchor Plan)"] += row["qty"]
            continue

        if role == "ELEVATION" and not is_plate and prof in primary_profs:
            suppressed[f"{prof} (Elevation repeat)"] += row["qty"]
            continue

        if role == "SCHEDULE" and prof in primary_or_elev:
            suppressed[f"{prof} (Schedule repeat)"] += row["qty"]
            continue

        if role == "DETAIL":
            if not is_plate and prof in primary_or_elev:
                suppressed[f"{prof} (Detail repeat)"] += row["qty"]
                continue
            row["remarks"] = f"{row['remarks']} | Detail callout — verify total building joints"

        # If a column on Plan/Anchor Plan lacked vertical length (or hit horizontal span), borrow Elevation height
        if role in ("PLAN", "ANCHOR_PLAN") and any(k in prof.upper() for k in ("UC ", "UKC", "HE ", "SHS")):
            if prof in elev_heights and ("default 6.0m" in str(row.get("remarks", "")) or float(row["length_m"]) > 12.0):
                eh = round(statistics.mean(elev_heights[prof]), 3)
                row["length_m"] = eh
                row["remarks"] = f"{row['remarks']} | Height {eh}m from Elevation"

        # Flag typical roof/girt/sag-rod callouts where CAD writes one label for a full run
        cat = str(rec.get("category", ""))
        if cat in ("Cold formed", "Sag Rods") or prof.upper().startswith("1/2 "):
            if row["qty"] <= 40:
                row["remarks"] = f"{row['remarks']} | Typical tag — verify bay/line multiplier"

        kept_rows.append(row)

    if suppressed:
        sample = ", ".join(list(suppressed.keys())[:5])
        more = f" (+{len(suppressed) - 5} more)" if len(suppressed) > 5 else ""
        notes.append(f"Deduplicated cross-sheet repeats on Elevation/Schedule/Detail sheets: {sample}{more}.")
    return kept_rows


def run_auto_takeoff(
    files: list[tuple[str, bytes]],
    db_records: dict[str, dict[str, Any]],
    assumptions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Parse dropped CAD (.dxf) and Drawing (.pdf) files into verified MTO rows:
    - Runs the 7-Step Engineering Pipeline (Schedules -> Anchor Plan -> Frame Elevations
      -> Mezzanine/Roof/Purlins/Deck -> Staircase -> Connection Details -> Verification)
      on full structural DXF files
    - Falls back cleanly for PDFs & minimal single-viewport DXFs with scale calibration + viewport OCR
    """
    from engine.cad_workflow import _extract_cad_takeoff_workflow, default_assumptions

    if files and all(f[0].lower().endswith((".dxf", ".pdf")) for f in files):
        cad_out = _extract_cad_takeoff_workflow(files, db_records, assumptions=assumptions)
        if cad_out is not None:
            return cad_out

    sheet_entries: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    file_reports: list[dict[str, Any]] = []
    notes: list[str] = []

    for fname, fbytes in files:
        lower = fname.lower()
        base = os.path.splitext(fname)[0]

        if lower.endswith(".dxf"):
            info = inspect_dxf_bytes(fbytes, fname, db_records)
            file_reports.append(info)
            vports = info.get("viewports", [])
            if vports:
                for vp in vports:
                    role = vp["role"]
                    lbl = vp["label"]
                    u_lbl = vp["unit_label"]
                    for canon, hits in vp["hits"].items():
                        rec = lookup_profile(db_records, canon)
                        lens = vp["tag_lengths_m"].get(canon, [])
                        if rec.get("default_length_m"):
                            len_m = round(float(rec["default_length_m"]), 4)
                            rem = f"DXF [{role}, {u_lbl}] plate dim ({len_m}m)"
                        elif lens:
                            len_m = round(sum(lens) / len(lens), 3)
                            rem = f"DXF [{role}, {u_lbl}], {len(lens)} measured seg(s)"
                        else:
                            len_m = 6.0
                            rem = f"DXF [{role}, {u_lbl}], default 6.0m — verify bays"
                        row = {
                            "drawing_ref": lbl,
                            "member_mark": f"{lbl} ({canon})",
                            "profile": canon,
                            "grade": "S355",
                            "qty": hits,
                            "length_m": len_m,
                            "remarks": rem,
                        }
                        sheet_entries.append((role, lbl, row, rec))
            else:
                notes.append(f"{fname}: No steel profile tags extracted from DXF viewports.")
            continue

        if lower.endswith(".pdf"):
            doc = fitz.open(stream=fbytes, filetype="pdf")
            try:
                drop_measurements(doc)
                page_summaries = []
                for p_idx in range(len(doc)):
                    page = doc[p_idx]
                    p_label = base if len(doc) == 1 else f"{base} (P{p_idx + 1})"
                    native_txt = page.get_text("text") or ""
                    prims_cnt = count_pdf_primitives(page)
                    canvas_words = count_non_titleblock_words(page)
                    used_ocr = False
                    txt_to_scan = native_txt
                    words_override = None

                    if (len(native_txt.strip()) < 25 or canvas_words < 12) and prims_cnt >= 50:
                        ocr_txt, ocr_words = extract_ocr_page_words(page)
                        if ocr_txt.strip():
                            used_ocr = True
                            txt_to_scan = normalize_ocr_steel_text(ocr_txt)
                            if canvas_words >= 12:
                                txt_to_scan = f"{native_txt}\n{txt_to_scan}"
                            words_override = ocr_words

                    role = _classify_sheet_role(p_label, txt_to_scan)
                    matches_raw: list[tuple[str, str]] = []
                    page_hits: Counter[str] = Counter()
                    canon_recs: dict[str, dict[str, Any]] = {}

                    rejected_tokens: list[str] = []
                    for raw, canon, rec in _extract_profile_tokens(txt_to_scan, db_records, sheet_role=role, rejected=rejected_tokens):
                        page_hits[canon] += 1
                        canon_recs[canon] = rec
                        matches_raw.append((raw, canon))

                    if rejected_tokens:
                        notes.append(
                            f"{p_label}: skipped {len(rejected_tokens)} unreadable section label(s) "
                            f"({', '.join(sorted(set(rejected_tokens))[:4])}) - weight digits clipped; check the drawing."
                        )
                    coord_matches: list[tuple[str, str, tuple[float, float]]] = []
                    seen_tags: set[str] = set()
                    for raw, canon in matches_raw:
                        if raw in seen_tags or canon_recs.get(canon, {}).get("default_length_m"):
                            continue
                        seen_tags.add(raw)
                        for pt in _find_tag_coords(page, raw, words_override):
                            coord_matches.append((raw, canon, pt))

                    scale_res = auto_calibrate_and_measure_page(
                        page,
                        p_label,
                        profile_matches=coord_matches,
                        txt_override=txt_to_scan if used_ocr else None,
                        words_override=words_override if used_ocr else None,
                    )
                    page_summaries.append(
                        {
                            "page": p_idx + 1,
                            "role": role,
                            "mode": "SHX OCR" if used_ocr else ("Vector Text" if prims_cnt >= 50 else "Low-Vector"),
                            "scale": scale_res.equivalent_ratio,
                            "confidence": scale_res.confidence,
                            "vector_primitives": prims_cnt,
                            "tags_found": sum(page_hits.values()),
                        }
                    )

                    for canon, hits in page_hits.most_common():
                        rec = canon_recs.get(canon) or lookup_profile(db_records, canon)
                        lens = scale_res.tag_lengths_m.get(canon, [])
                        note_src = f"P{p_idx + 1} [{role}] {scale_res.equivalent_ratio}" + (" [OCR]" if used_ocr else "")
                        if rec.get("default_length_m"):
                            len_m = round(float(rec["default_length_m"]), 4)
                            rem = f"{note_src}, plate dim ({len_m}m)"
                        elif lens:
                            len_m = round(sum(lens) / len(lens), 3)
                            rem = f"{note_src}, {len(lens)} measured"
                        else:
                            len_m = 6.0
                            rem = f"{note_src}, default 6.0m — verify bay/voids"
                        row = {
                            "drawing_ref": p_label,
                            "member_mark": f"{p_label} ({canon})",
                            "profile": canon,
                            "grade": "S355",
                            "qty": hits,
                            "length_m": len_m,
                            "remarks": rem,
                        }
                        sheet_entries.append((role, p_label, row, rec))

                file_reports.append({"file": fname, "type": "PDF", "page_count": len(doc), "pages": page_summaries})
                if not any(ps["tags_found"] > 0 for ps in page_summaries):
                    notes.append(f"{fname}: No steel profile tags extracted automatically (check drawing callouts or use Bay-by-Bay Builder).")
            finally:
                doc.close()

    steel_rows = _deduplicate_sheet_entries(sheet_entries, notes)
    steps = [
        {"step": "1. Sheet Inspection & OCR", "status": "done", "detail": f"Scanned {len(files)} file(s); ran PDF scale calibration & viewport SHX OCR where needed."},
        {"step": "2. Profile Resolution & Deduplication", "status": "done", "detail": f"Extracted {len(steel_rows)} unique sheet group(s) with zero-weight/concrete filtering."},
    ]
    return {
        "steel_rows": steel_rows,
        "deck_rows": [],
        "ab_rows": [],
        "file_reports": file_reports,
        "notes": notes,
        "workflow_steps": steps,
        "discrepancies": [],
        "assumptions": default_assumptions(),
    }
