"""7-Step Agent-Style Structural CAD Take-Off Engine (DXF Geometry + Schedules + Details)."""

from __future__ import annotations

from collections import Counter, defaultdict
import logging
import math
import os
import re
import statistics
import tempfile
from typing import Any, Callable

import ezdxf

from engine.column_layouts import column_layout_rows
from engine.catalog import lookup_profile
from engine.plan_members import grid_run, measure_marks
from engine.positions import column_length_finder
from engine.parsers import (
    PROFILE_PATTERN,
    _clean_cad_text,
    _classify_sheet_role,
    _detect_viewport_unit_to_m,
    _dxf_seg_endpoints,
    _extract_dxf_viewports,
    _extract_profile_tokens,
    _flatten_dxf_space,
    _pt_to_seg_dist,
)


ROLE_ORDER = [
    "Column",
    "Portal Column",
    "Beam",
    "Portal Beam",
    "Rafter",
    "Haunch",
    "Purlin",
    "Sag Rod",
    "Bracing Rod",
    "Strut",
    "Stringer",
    "Landing Beam",
    "Handrail",
    "Base Plate",
    "End Plate",
    "Stiffener",
    "Column Stiffener",
    "Doubler Plate",
    "Flange Plate",
    "Shear Plate",
    "Cleat Angle",
    "Cleat Plate",
    "Tread Plate",
    "Tread Clip",
    "Floor Plate",
    "Steel Member",
]


def default_assumptions() -> dict[str, Any]:
    return {
        "deck_thk_mm": 0.75,
        "deck_rib_factor": 1.35,
        "ab_embed_mm": 550.0,
        "purlin_lap_m": 0.0,
        "apply_conn_deductions": True,
        "exclude_conditional": True,
        # Hollow sections drawn ONLY on a side/end wall elevation (wall sub-framing that no
        # plan, schedule or frame elevation shows) are counted and marked CHECK (see docs/RULES.md, Scope).
        # False leaves them out and lists them in the notes.
        "include_wall_only_hollow": True,
    }


def _infer_member_role(canon: str, ctx: str, sheet_role: str = "") -> str:
    cu = canon.upper()
    t = f"{cu} {ctx.upper()}"
    if cu.startswith("1/2 ") or "HAUNCH" in t or re.search(r"\bCUT\s*-?\s*O(?:F{1,2})?\b|\bCUTO\b", t):
        return "Haunch"
    if "BASE PLATE" in t or "BASEPLATE" in t:
        return "Base Plate"
    if "DOUBLER" in t:
        return "Doubler Plate"
    if "END PLATE" in t:
        return "End Plate"
    if "STIFFENER" in t:
        return "Stiffener"
    if "SHEAR PLATE" in t:
        return "Shear Plate"
    if "FLANGE PLATE" in t:
        return "Flange Plate"
    if "TREAD CLIP" in t:
        return "Tread Clip"
    if "TREAD" in t or "BENT PLATE" in t:
        return "Tread Plate"
    if "TOE PLATE" in t:
        return "Floor Plate"
    if "FLOOR PLATE" in t or "LANDING FLOOR" in t:
        return "Floor Plate"
    if "ATTACHED PLATE" in t or "GUSSET" in t or "CLEAT PLATE" in t or "PURLIN CONN" in t or "BRACKET" in t:
        return "Cleat Plate"
    if "CLEAT" in t or cu.startswith("L "):
        return "Cleat Angle"
    if "PL " in cu:
        return "Cleat Plate"
    if "STRINGER" in t:
        return "Stringer"
    if "LANDING" in t:
        return "Landing Beam"
    if "HAND RAIL" in t or "HANDRAIL" in t:
        return "Handrail"
    if "PORTAL BEAM" in t:
        return "Portal Beam"
    if "PORTAL COL" in t:
        return "Portal Column"
    if "RAFTER" in t or "UB 686" in cu:
        return "Rafter"
    if "SAG" in t and "DIA" in cu:
        return "Sag Rod"
    if "BRACING" in t or ("DIA" in cu and "20" in cu):
        return "Bracing Rod"
    if "PURLIN" in t or re.match(r"^[ZC]\s*\d", cu):
        return "Purlin"
    if "STRUT" in t or cu.startswith(("SHS ", "RHS ", "TUB ")):
        if "SHS 40" in cu or "20X20" in cu or "40X20" in cu or sheet_role == "STAIRCASE":
            return "Handrail"
        return "Strut" if sheet_role in ("ROOF", "PLAN") else "Column"
    if cu.startswith(("UC ", "UKC ")):
        return "Column"
    if cu.startswith(("UB ", "UKB ", "IPE ", "HE")):
        return "Beam"
    if cu.startswith(("PFC ", "UPN ", "CH ")):
        return "Landing Beam" if sheet_role == "STAIRCASE" else "Beam"
    return "Steel Member"


def _classify_structural_sheet(label: str, text: str) -> str:
    u = f"{label.upper()}\n{text.upper()[:18000]}"
    if re.search(r"\b(?:SHORING|SOLDIER\s*PILE|SHEET\s*PILE|TEMP\.?\s*SUPPORT|EXCAVATION)\b", u):
        return "SHORING_EXCLUDED"
    if re.search(r"\b(?:ANCHOR\s+BOLT\s+(?:LAYOUT|PLAN|SETTING))\b", u):
        return "ANCHOR_PLAN"
    if re.search(r"\b(?:STAIRCASE|STIRE\s*CASE)\b", u):
        return "STAIRCASE"
    if re.search(r"\b(?:ROOF\s+CONNECTIONS?|CONNECTIONS?\s+DETAILS?|SPLICE\s+DETAILS?|BASE\s+PLATE\s+DETAILS?)\b", u):
        return "DETAIL"
    if re.search(r"\b(?:RIGID\s+FRAME\s+ELEVATION|SIDE\s+WALL\s+ELEVATION|END\s+WALL\s+ELEVATION|FRAME\s+ELEVATION|GABLE\s+ELEVATION)\b", u):
        return "ELEVATION"
    if re.search(r"\b(?:ROOF\s+FLOOR\s+FRAMING|ROOF\s+(?:FRAMING|PLAN|SLOPE)|LOADS\s+CONSIDERED\s*:?\s*\(ROOF\))\b", u):
        return "ROOF"
    if re.search(r"\b(?:MEZZANINE\s+FLOOR\s+FRAMING|MEZZANINE\s+(?:FRAMING|BEAMS?|LAYOUT|PLAN)|SCHEDULE\s+OF\s+MEZZANINE)\b", u):
        return "MEZZANINE"
    if re.search(r"\b(?:FOUNDATION\s+(?:PLAN|LAYOUT)|FOOTING|PILE\s+CAP|TIE\s+BEAM\s+LAYOUT|GRADE\s+BEAM|SUBSTRUCTURE|GROUND\s+SLAB)\b", u):
        return "RCC_EXCLUDED"
    return _classify_sheet_role(label, text)


def _clean_layout_display_name(layout: str, role: str, texts: list[tuple[float, float, str]]) -> str:
    joined = [t[2].strip() for t in texts if len(t[2].strip()) >= 6]
    priority_pats = (
        r"(?:ANCHOR\s+BOLT\s+LAYOUT|MEZZANINE\s+FLOOR\s+FRAMING\s+LAYOUT|ROOF\s+FLOOR\s+FRAMING\s+LAYOUT|"
        r"RIGID\s+FRAME\s+ELEVATION\s*@\s*GL\.[^|]+|SIDE\s+WALL\s+ELEVATION\s*@\s*GL\.[^|]+|"
        r"ROOF\s+CONNECTIONS\s+LAYOUT|CONNECTIONS\s+DETAILS\s+LAYOUT|STAIRCASE\s+DETAILS\s+LAYOUT|STIRE\s*CASE\s+DETAILS\s+LAYOUT)"
    )
    for txt in joined:
        m = re.search(priority_pats, txt, re.I)
        if m:
            found = re.sub(r"\s+", " ", m.group(0).strip().upper())
            found = found.replace("STIRE CASE", "STAIRCASE")
            return f"{found} [{layout}]" if layout.lower() != "model" else found
    return f"{layout} ({role})" if layout.lower() != "model" else role


def _extract_grid_frame_multiplier(texts: list[tuple[float, float, str]]) -> tuple[int, str]:
    """Parse '@ GL. 4,5,6,7,13' or '@ GL. 2,3' -> (5, 'GL. 4,5,6,7,13')."""
    best_cnt = 1
    best_lbl = ""
    for _, _, raw in texts:
        m = re.search(r"@\s*(?:GL\.?|GRIDS?)\s*\(?\s*([0-9,\-\s]+(?:\s*(?:TO|-)\s*\d+)?)", raw, re.I)
        if m:
            body = re.sub(r"\s*(?:TO|-)\s*", "-", m.group(1).strip().rstrip(".").upper())
            nums: list[str] = []
            for part in re.split(r"[,&\s]+", body):
                part = part.strip()
                if not part:
                    continue
                mr = re.match(r"^(\d+)\s*-\s*(\d+)$", part)
                if mr:
                    a, b = int(mr.group(1)), int(mr.group(2))
                    if b >= a and (b - a) <= 20:
                        nums.extend(str(k) for k in range(a, b + 1))
                elif part.isdigit():
                    nums.append(part)
            if len(nums) > best_cnt:
                best_cnt = len(nums)
                best_lbl = f"GL. {','.join(nums)}"
    return best_cnt, best_lbl


def _extract_stair_multiplier(texts: list[tuple[float, float, str]]) -> int:
    for _, _, raw in texts:
        if re.search(r"STAIRCASE\s*2\s*[-:]?\s*SAME\s+AS\s+STAIRCASE\s*1", raw, re.I):
            return 2
    return 1


def _type_first(t: str) -> str:
    """"150x150x6SHS" in a table is SHS150x150x6."""
    m = re.fullmatch(r"\s*(\d{2,4}(?:\s*[xX]\s*\d{1,4}(?:\.\d+)?){1,2})\s*(SHS|RHS|CHS|UB|UC|UPN|PFC|IPE|HEA|HEB)\s*", t)
    return m.group(2) + m.group(1) if m else t


def _framing_schedule(vp: dict[str, Any], db_records: dict[str, dict[str, Any]], heading: str = r"\bFRAMING\s+SCHEDULE\b|\b(?:TABLE|SCHEDULE|LIST)\s+OF\s+STEEL\s+SECTIONS?\b") -> tuple[dict[str, str], list[tuple[str, float, float, float, float]]]:
    """A "FRAMING SCHEDULE" table on a plan (Type Mark | Type: SB1 | UC 203x203x46). The marks belong to this sheet
    only: SB1 is another section in another building. Returns the marks and the box around the table."""
    txts, vw, vh = vp["texts"], vp["vw"], vp["vh"]
    marks: dict[str, str] = {}
    boxes: list[tuple[str, float, float, float, float]] = []
    for hx, hy, ht in txts:
        if not re.search(heading, ht, re.I):
            continue
        sub = [(x, y, t) for x, y, t in txts if hx - 0.08 * vw <= x <= hx + 0.16 * vw and hy - 0.25 * vh <= y < hy]
        profs = [(x, y, canon) for x, y, t in sub for _, canon, rec in _extract_profile_tokens(_type_first(t), db_records) if rec]
        pts = [(hx, hy)]
        names = [(x, y) for x, y, t in sub if re.fullmatch(r"[A-Z]{1,3}\d{1,2}", t.strip().upper())]
        for mx, my, mt in sub:
            mk = mt.strip().upper()
            # two tables side by side (MB1 | size | SB1 | size): a size belongs to the mark just left of it
            end = min((x for x, y in names if x > mx + 1e-6 and abs(y - my) <= 0.008 * vh), default=float("inf"))
            row = [(abs(y - my), x, y, c) for x, y, c in profs if mx < x < end and abs(y - my) <= 0.008 * vh]
            if (mx, my) in names and row:
                _, px, py, canon = min(row)
                marks.setdefault(mk, canon)
                pts += [(mx, my), (px, py)]
        if len(pts) > 1:
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            boxes.append((vp["layout"], min(xs) - 0.03 * vw, min(ys) - 0.008 * vh, max(xs) + 0.06 * vw, max(ys) + 0.008 * vh))
    return marks, boxes


def _decode_schedules(
    vp_infos: list[dict[str, Any]],
    db_records: dict[str, dict[str, Any]],
    discrepancies: list[str],
) -> dict[str, Any]:
    """
    Step 2: Parse tabular schedules spatially across sheets:
    - Column mark schedule (ST1 -> UC 356x368x153, etc.)
    - Anchor bolt schedule & Base Plate Details A..F
    - RCC Concrete Beam Schedule (marks B1, B2 with SIZE cm & STIRRUPS -> excluded from steel)
    - Multi-line HAUNCH CUT OFF FROM + UB section pairings
    """
    mark_to_profiles: dict[str, list[str]] = {}
    ab_specs: dict[str, dict[str, Any]] = {}
    bp_specs: dict[str, dict[str, Any]] = {}
    rcc_marks: set[str] = set()
    haunch_profiles: dict[str, list[str]] = defaultdict(list)
    haunch_sites: list[tuple[str, float, float]] = []
    beam_marks: dict[str, str] = {}
    sched_boxes: list[tuple[str, float, float, float, float]] = []
    sheet_marks: dict[str, dict[str, str]] = {}

    for vp in vp_infos:
        lay = vp["layout"]
        fr_marks, fr_boxes = _framing_schedule(vp, db_records)
        if fr_marks:
            sheet_marks[lay] = fr_marks
            sched_boxes.extend(fr_boxes)
        txts = vp["texts"]
        u_m = vp["unit_to_m"]
        tol_y = 1.6 / max(u_m, 1e-4)

        # 1. RCC Schedules (Reinforcement / Stirrups / Size, cm.)
        for hx, hy, ht in txts:
            hu = ht.upper()
            if "SCHEDULE OF ROOF BEAMS" in hu or "SCHEDULE OF MEZZANINE BEAMS" in hu or "REINFORCEMENT" in hu:
                sub = [(x, y, t) for x, y, t in txts if abs(x - hx) <= 35.0 / u_m and -30.0 / u_m <= (y - hy) <= 3.0 / u_m]
                if any("STIRRUP" in t.upper() or "REINFORCEMENT" in t.upper() for _, _, t in sub):
                    sched_boxes.append((lay, hx - 20.0 / u_m, hy - 25.0 / u_m, hx + 45.0 / u_m, hy + 4.0 / u_m))
                    for sx, sy, st in sub:
                        if re.match(r"^(?:B|RB|MB|GB)\d+$", st.strip().upper()):
                            # Check same row for cm size or rebar
                            row_t = " ".join(rt.upper() for rx, ry, rt in sub if abs(ry - sy) <= tol_y)
                            if "T16" in row_t or "T12" in row_t or "T8@" in row_t or re.search(r"\b20\s*[xX]\s*[567]0\b", row_t):
                                rcc_marks.add(st.strip().upper())

        # 2. Steel Column Schedule
        for hx, hy, ht in txts:
            if "SCHEDULE OF STEEL COLUMN" in ht.upper() or "COLUMN SCHEDULE" in ht.upper():
                bx0, by0, bx1, by1 = hx - 12.0 / u_m, hy - 35.0 / u_m, hx + 35.0 / u_m, hy + 3.0 / u_m
                sched_boxes.append((lay, bx0, by0, bx1, by1))
                sub = [(x, y, t) for x, y, t in txts if bx0 <= x <= bx1 and by0 <= y <= by1]
                marks_in_tab = [(x, y, t.strip().upper()) for x, y, t in sub if re.match(r"^(?:ST\d+|C\d+|PC\d+|GP\d+)$", t.strip().upper())]
                profs_in_tab: list[tuple[float, float, str]] = []
                for px, py, pt in sub:
                    for _, canon, rec in _extract_profile_tokens(pt, db_records):
                        if rec:
                            profs_in_tab.append((px, py, canon))
                for mx, my, mk in marks_in_tab:
                    near_p = [canon for px, py, canon in sorted(profs_in_tab, key=lambda p: abs(p[1] - my)) if abs(py - my) <= 0.85 * tol_y and px >= mx - 2.0 / u_m]
                    if near_p:
                        uniq_p = list(dict.fromkeys(near_p))
                        mark_to_profiles[mk] = uniq_p
                        if len(uniq_p) > 1:
                            discrepancies.append(f"Column Schedule '{mk}' lists multiple sections ({' + '.join(uniq_p)}) — review Plan vs Portal.")

        # 2b. Steel Beam Schedule (MARK -> DESIGNATION, e.g. SJ1 -> UB 406x178x74, MB1, CH)
        for hx, hy, ht in txts:
            hu = ht.upper()
            if re.search(r"SCHEDULE\s+OF\s+STEEL\s+BEAMS?|STEEL\s+BEAM\s+SCHEDULE", hu):
                bx0, by0, bx1, by1 = hx - 6.0 / u_m, hy - 25.0 / u_m, hx + 30.0 / u_m, hy + 2.0 / u_m
                # stop the box at the next schedule heading below this one (e.g. an RCC table)
                below = [y for x, y, t in txts if y < hy - 0.5 / u_m and bx0 - 10.0 / u_m <= x <= bx1 and "SCHEDULE" in t.upper()]
                if below:
                    by0 = max(by0, max(below) + 0.5 / u_m)
                sub = [(x, y, t) for x, y, t in txts if bx0 <= x <= bx1 and by0 <= y <= by1]
                if any("STIRRUP" in t.upper() or "REINFORCEMENT" in t.upper() for _, _, t in sub):
                    continue  # RCC beam schedule, not steel
                sched_boxes.append((lay, bx0, by0, bx1, by1))
                marks = [(x, y, t.strip().upper()) for x, y, t in sub if re.fullmatch(r"[A-Z]{1,3}\d{0,2}", t.strip().upper()) and t.strip().upper() not in ("MARK",)]
                for mx, my, mk in marks:
                    # designation on the same table row: nearest in height, then nearest to the right
                    row = sorted(
                        ((abs(py - my), px, canon) for px, py, pt in sub if abs(py - my) <= 0.85 * tol_y and px > mx for _, canon, rec in _extract_profile_tokens(pt, db_records) if rec),
                    )
                    if row:
                        beam_marks[mk] = row[0][2]

        # 3. Anchor Bolt Schedule
        for hx, hy, ht in txts:
            if "ANCHOR BOLT SCHEDULE" in ht.upper():
                bx0, by0, bx1, by1 = hx - 12.0 / u_m, hy - 25.0 / u_m, hx + 35.0 / u_m, hy + 3.0 / u_m
                sched_boxes.append((lay, bx0, by0, bx1, by1))
                sub = [(x, y, t) for x, y, t in txts if bx0 <= x <= bx1 and by0 <= y <= by1]
                # Cluster into horizontal rows by y
                rows_y: list[list[tuple[float, float, str]]] = []
                for item in sorted(sub, key=lambda k: (-k[1], k[0])):
                    placed = False
                    for rg in rows_y:
                        if abs(item[1] - rg[0][1]) <= 0.65 * tol_y:
                            rg.append(item)
                            placed = True
                            break
                    if not placed:
                        rows_y.append([item])
                for rg in rows_y:
                    rg_sorted = sorted(rg, key=lambda k: k[0])
                    vals = [t.strip() for _, _, t in rg_sorted]
                    if len(vals) >= 4 and vals[-1].upper() in {"A", "B", "C", "D", "E", "F", "G"} and vals[0].isdigit():
                        pm = vals[-1].upper()
                        nums = [float(v) for v in vals[:-1] if re.match(r"^\d+(?:\.\d+)?$", v)]
                        if len(nums) >= 3:
                            ab_specs[pm] = {
                                "qty_per_bp": int(nums[0]),
                                "dia_mm": float(nums[1]),
                                "length_mm": float(nums[2]),
                                "source": "AB Schedule",
                            }

        # 4. Base Plate Details "A" .. "F" (tight local box per detail)
        for hx, hy, ht in txts:
            m_bp = re.search(r'BASE\s+PLATE\s+DETAIL\s*["\']?([A-F])["\']?', ht, re.I)
            if m_bp:
                pm = m_bp.group(1).upper()
                near = [t for x, y, t in txts if abs(x - hx) <= 6.5 / u_m and -7.5 / u_m <= (y - hy) <= 2.5 / u_m]
                for nt in near:
                    for _, canon, rec in _extract_profile_tokens(nt, db_records):
                        if rec.get("category") == "Plates":
                            bp_specs[pm] = {"profile": canon, "length_m": float(rec.get("default_length_m", 0.4))}
                    m_bolt = re.search(r"(\d+)\s*[-xX]?\s*M\s*(12|16|20|24|30)", nt, re.I)
                    if m_bolt:
                        b_qty = int(m_bolt.group(1))
                        b_dia = float(m_bolt.group(2))
                        prev = ab_specs.get(pm, {})
                        if prev and (prev.get("dia_mm") != b_dia or prev.get("qty_per_bp") != b_qty):
                            discrepancies.append(
                                f"Base Plate '{pm}': Schedule says {prev.get('qty_per_bp')}xM{int(prev['dia_mm'])}, while Detail '{pm}' notes {b_qty}xM{int(b_dia)} (using Detail '{pm}')."
                            )
                        ab_specs[pm] = {
                            "qty_per_bp": b_qty,
                            "dia_mm": b_dia,
                            "length_mm": prev.get("length_mm", 550.0 if b_dia >= 20 else 150.0),
                            "source": f"Base Plate Detail {pm}",
                        }

        # 4b. Base plate details whose plate size is written further from the title: give each
        # still-missing detail the nearest plate label within 15 m that no other detail uses
        bp_re = re.compile(r'BASE\s+PLATE\s+DETAIL\s*["\']?([A-F])["\']?', re.I)
        bp_titles = [(hx, hy, bp_re.search(ht).group(1).upper()) for hx, hy, ht in txts if bp_re.search(ht)]
        used_pl = {v["profile"] + str(v["length_m"]) for v in bp_specs.values()}
        for hx, hy, pm in bp_titles:
            if pm in bp_specs:
                continue
            best = None
            for x, y, t in txts:
                d = math.hypot(x - hx, y - hy) * u_m
                if d > 15.0:
                    continue
                for _, canon, rec in _extract_profile_tokens(t, db_records):
                    if rec.get("category") == "Plates" and rec.get("default_length_m"):
                        k = canon + str(float(rec["default_length_m"]))
                        if k in used_pl:
                            continue
                        if best is None or d < best[0]:
                            best = (d, canon, float(rec["default_length_m"]))
            if best:
                bp_specs[pm] = {"profile": best[1], "length_m": best[2]}
                used_pl.add(best[1] + str(best[2]))

        # 5. Split Multi-line Haunch Callouts ("HAUNCH CUT OFF FROM" + "UB 610x229x125")
        for hx, hy, ht in txts:
            if "HAUNCH CUT OFF FROM" in ht.upper():
                haunch_sites.append((lay, hx, hy))
                # The parent section is on the same text line or the nearest line below it
                cands: list[tuple[float, str]] = []
                for nx, ny, nt in txts:
                    if abs(nx - hx) <= 8.0 / u_m and abs(ny - hy) <= 3.0 / u_m:
                        for _, canon, rec in _extract_profile_tokens(nt, db_records):
                            if canon.upper().startswith(("UB ", "UKB ", "UC ", "HE", "IPE")):
                                dist = 0.0 if (nx, ny, nt) == (hx, hy, ht) else math.hypot(nx - hx, (ny - hy) * (1.0 if ny < hy else 3.0))
                                cands.append((dist, canon))
                if cands:
                    half_rec = lookup_profile(db_records, f"1/2 {min(cands)[1]}")
                    if half_rec:
                        haunch_profiles[lay].append(half_rec["profile"])

    return {
        "mark_to_profiles": mark_to_profiles,
        "ab_specs": ab_specs,
        "bp_specs": bp_specs,
        "rcc_marks": rcc_marks,
        "beam_marks": beam_marks,
        "sheet_marks": sheet_marks,
        "haunch_profiles": dict(haunch_profiles),
        "haunch_sites": haunch_sites,
        "sched_boxes": sched_boxes,
    }


_CALLOUT_RE = re.compile(r"^(?:TYP(?:ICAL)?\.?\s+)?(?:JOINT\s+)?DET(?:AIL)?\.?\s*['\"]?\s*([A-Z])\s*['\"]?$", re.I)
_DETAIL_TITLE_RE = re.compile(r"^(?:TYP(?:ICAL)?\.?\s+)?(?:JOINT\s+)?DETAIL\s*['\"]\s*([A-Z])\s*['\"]", re.I)


def _view_headings(ctx: dict[str, Any]) -> list[tuple[float, float, str, int]]:
    """Frame / wall elevation view titles on a sheet: (x, y, title, frame multiplier)."""
    out = []
    for sx, sy, stxt in ctx["texts"]:
        m_sub = re.search(
            r"(?:RIGID\s+FRAME|SIDE\s+WALL|END\s+WALL|GABLE\s+FRAME)\s+ELEVATION\s*@\s*GL\.?\s*[A-Z0-9,\-\s.]+|FRAME\s*@\s*GRIDS?\s*\(?\s*[A-Z0-9,\-\s.]+(?:TO\s*[A-Z]?\d+)?\s*\)?", stxt, re.I
        )
        if m_sub:
            stitle = re.sub(r"\s+", " ", m_sub.group(0).strip().upper()).rstrip(".")
            mult, _ = _extract_grid_frame_multiplier([(sx, sy, stitle)])
            out.append((sx, sy, stitle, max(1, mult)))
    return out


def _title_below(items: list[tuple[float, float, Any, Any]], tx: float, ty: float, half_w: float):
    """CAD view titles sit under their view: closest title below the point, else nearest."""
    below = [h for h in items if h[1] < ty and abs(tx - h[0]) <= half_w]
    if below:
        return min(below, key=lambda h: (ty - h[1]) + 0.25 * abs(tx - h[0]))
    return min(items, key=lambda h: math.hypot(tx - h[0], ty - h[1])) if items else None


def _count_detail_joints(vp_contexts: list[dict[str, Any]]) -> tuple[Counter[str], Counter[str], dict[str, list[str]]]:
    """
    Joints per connection detail letter, from the DETAIL 'X' callouts drawn at the joints on
    frame elevations and plans. A callout on a frame elevation counts once per frame of that
    view (e.g. 'RIGID FRAME ELEVATION @ GL. 4,5,6,7,13' = 5 frames).
    joints[X] = callouts x frames (one per member end, e.g. each rafter end).
    sites[X]  = callout groups at one column (two callouts within 6 m = both rafters meeting
                at one apex column) x frames - used for column items (doublers, column stiffeners).
    """
    joints: Counter[str] = Counter()
    sites: Counter[str] = Counter()
    where: dict[str, list[str]] = defaultdict(list)
    for ctx in vp_contexts:
        if ctx["role"] not in ("ELEVATION", "ROOF", "MEZZANINE", "PLAN", "ANCHOR_PLAN"):
            continue
        u_m = ctx["unit_to_m"]
        heads = _view_headings(ctx) if ctx["role"] == "ELEVATION" else []
        per_view: dict[tuple[str, int, str], list[tuple[float, float]]] = defaultdict(list)
        for tx, ty, raw in ctx["texts"]:
            m = _CALLOUT_RE.match(raw.strip())
            if not m or _DETAIL_TITLE_RE.match(raw.strip()) and "TYPICAL" in raw.upper():
                continue  # 'TYPICAL JOINT DETAIL' titles are the detail itself, not a joint callout
            h = _title_below(heads, tx, ty, 0.5 * ctx["vw"]) if heads else None
            title, mult = (h[2], h[3]) if h else (ctx["display_title"], 1)
            per_view[(title, mult, m.group(1).upper())].append((tx, ty))
        for (title, mult, letter), pts in per_view.items():
            groups: list[list[tuple[float, float]]] = []
            for p in pts:
                for g in groups:
                    if any(math.hypot(p[0] - q[0], p[1] - q[1]) * u_m <= 6.0 for q in g):
                        g.append(p)
                        break
                else:
                    groups.append([p])
            joints[letter] += len(pts) * mult
            sites[letter] += len(groups) * mult
            where[letter].append(f"{title} ({len(pts)} x {mult})")
    return joints, sites, dict(where)


# Items per joint (house defaults, see docs/RULES.md); editable via assumptions['per_joint_qty'].
DEFAULT_PER_JOINT = {
    "End Plate": 1,
    "Stiffener": 2,
    "Column Stiffener": 4,
    "Doubler Plate": 1,
    "Flange Plate": 2,
    "Shear Plate": 1,
    "Cleat Plate": 1,
    "Cleat Angle": 2,
    "Haunch": 1,
}
COLUMN_ITEMS = ("Column Stiffener", "Doubler Plate")


def _frame_rafter_runs(
    view_texts: list[tuple[float, float, str]],
    labels: dict[tuple[str, str], list[tuple[float, float]]],
    cols: list[tuple[float, float, str, float, float]],
    u_m: float,
) -> dict[str, list[tuple[float, int, str]]]:
    """
    Rafter pieces of one frame view from its bay dimension chain (5870 5890 5890 ... 6200),
    for drawings where the rafter lines cannot be traced (SHX / hatched PDFs).
    - chain points = grid lines; column positions = chain points within 2.5 m of the
      heaviest column labels (the main frame columns), plus both chain ends;
    - each span between neighbouring columns: >= 20 m is a gabled span (one rafter run per
      half), shorter is a mono / lean-to run;
    - run = half span (or span) minus h/2 of each column it frames into (user rule: flange
      connection deducts h/2); split at a splice dimension (6-13 m figure off the chain).
    labels: {(profile, role): [(x, y)]} for rafter-family labels in the view.
    cols:   [(x, y, profile, unit_wt, depth_m)] column labels in the view.
    Returns {profile: [(piece_length_m, pieces, note)]}; {} when there is no usable chain.
    """
    raw_dims = []
    for x, y, t in view_texts:
        tt = t.strip().replace(",", "")
        if re.fullmatch(r"\d{4,5}", tt) and 1000 <= int(tt) <= 80000:
            raw_dims.append((x, y, tt))
    # a figure also read reversed at the same spot ("9000" / "0006") is vertical text: a height
    def _rot180(t: str) -> str:
        return t[::-1].translate(str.maketrans("69", "96"))

    vertical = {
        (x, y)
        for x, y, tt in raw_dims
        for x2, y2, t2 in raw_dims
        if t2 != tt and t2 in (tt[::-1], _rot180(tt)) and abs(x - x2) < 6 and abs(y - y2) < 6
    }
    dims = [(x, y, float(tt) / 1000.0) for x, y, tt in raw_dims if (x, y) not in vertical and not tt.startswith("0")]
    rows: list[list[tuple[float, float, float]]] = []
    for d in sorted(dims, key=lambda q: q[1]):
        for r in rows:
            if abs(r[0][1] - d[1]) <= 6.0:
                r.append(d)
                break
        else:
            rows.append([d])
    chain = max((sorted(r) for r in rows), key=len, default=[])
    if len(chain) < 4 or not cols:
        return {}
    pts = [chain[0][0] - chain[0][2] / u_m / 2.0]
    for x, y, v in chain:
        pts.append(pts[-1] + v / u_m)
    heavy = max(c[3] for c in cols)
    main_cols = [c for c in cols if c[3] >= 0.8 * heavy]
    col_pts: dict[int, float] = {}
    for cx, cy, cp, cw, cd in main_cols:
        i = min(range(len(pts)), key=lambda k: abs(pts[k] - cx))
        if abs(pts[i] - cx) * u_m <= 2.5:
            col_pts[i] = max(col_pts.get(i, 0.0), cd)
    end_depth = min((c[4] for c in cols), default=0.2)
    for i in (0, len(pts) - 1):
        col_pts.setdefault(i, end_depth)
    idx = sorted(col_pts)
    splices = [v for x, y, v in dims if 6.0 <= v <= 13.0 and (x, y, v) not in chain]
    chain_vals = {round(v, 3) for _, _, v in chain}
    splice = max(set(splices), key=splices.count) if splices else None
    out: dict[str, list[tuple[float, int, str]]] = defaultdict(list)
    for (prof, role), pts_lab in labels.items():
        for a, b in zip(idx, idx[1:]):
            x0, x1 = pts[a], pts[b]
            mine = [p for p in pts_lab if x0 <= p[0] <= x1]
            if not mine:
                continue
            span = (x1 - x0) * u_m
            if span >= 20.0:
                run = span / 2.0 - col_pts[a] / 2.0 if True else 0.0
                n_runs, kind = 2, "gabled span, one run per side"
            else:
                run = span - col_pts[a] / 2.0 - col_pts[b] / 2.0
                n_runs, kind = 1, "mono / lean-to span"
            note = f"{kind}: span {span:.2f} m from dimension chain, less h/2 at column"
            if splice and splice < run - 1.0:
                out[prof].append((round(splice, 3), n_runs, note + f", splice at {splice:g} m"))
                out[prof].append((round(run - splice, 3), n_runs, note + f", remainder after {splice:g} m splice"))
            else:
                out[prof].append((round(run, 3), n_runs, note))
    return dict(out)


def _chain_figures(view_texts: list[tuple[float, float, str]]) -> set[tuple[float, float]]:
    """Positions of the figures in the longest dimension row (bay chain) of a view."""
    dims = [(x, y) for x, y, t in view_texts if re.fullmatch(r"\d{4,5}", t.strip())]
    rows: list[list[tuple[float, float]]] = []
    for d in sorted(dims, key=lambda q: q[1]):
        for r in rows:
            if abs(r[0][1] - d[1]) <= 6.0:
                r.append(d)
                break
        else:
            rows.append([d])
    best = max(rows, key=len, default=[])
    return set(best) if len(best) >= 4 else set()


def _measured_mark_rows(found: list[dict[str, Any]], marks: dict[str, str], ctx: dict[str, Any], db_records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows from marks measured on their drawn line; lengths within 30 mm go together."""
    groups: dict[tuple[str, str, float], list[tuple[float, ...]]] = defaultdict(list)
    count: Counter[tuple[str, str, float]] = Counter()
    for q in sorted(found, key=lambda k: (k["mark"], k["bay"], k["len"] or 0.0)):
        length = q["len"] if q["len"] is not None else 6.0
        how = "NOT FOUND" if q["len"] is None else q["bay"]
        key = next((k for k in groups if k[:2] == (q["mark"], how) and abs(k[2] - length) <= 0.03), (q["mark"], how, length))
        groups[key].extend([q["seg"]] if q["seg"] else [])
        count[key] += 1
    rows = []
    for (mk, how, length), segs in sorted(groups.items()):
        rec = lookup_profile(db_records, marks[mk]) or {}
        n = count[(mk, how, length)]
        where = (
            "no line found beside the mark, length NOT FOUND - default 6.0 m ASSUMED, ask the user" if how == "NOT FOUND"
            else f"length {'grid ' + how + ' c/c' if how else 'measured on the drawn line'} (flange connection: deduct h/2 - check)"
        )
        if length > 16.0:
            where += "; CHECK: longer than one bar, one mark stands at a line over several bays"
        rows.append(
            {
                "drawing_ref": ctx["display_title"], "member_mark": "Beam", "profile": rec.get("profile", marks[mk]), "grade": "S355",
                "qty": n, "length_m": length, "remarks": f"Mark {mk} x{n} counted on plan, {where}",
                "at": {"sheet": ctx["layout"], "on": "floor", "segs": segs},
            }
        )
    return rows


def _count_schedule_marks(
    ctx: dict[str, Any],
    schedules: dict[str, Any],
    db_records: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], set[str]]:
    """Count plan labels that are steel-beam schedule MARKS (SJ1, MB1, CH ...).
    Each label (de-duplicated within 0.3 m) is one member. Its length is the c/c
    distance of the two grid lines either side of it along the member direction
    (direction = nearest drawn line). Rows are grouped per bay."""
    from engine.grid_geometry import detect_grids

    lay = ctx["layout"]
    own = schedules.get("sheet_marks", {}).get(lay)  # this sheet's own framing schedule
    marks = own or schedules.get("beam_marks", {})
    if not marks:
        return [], set()
    u_m = ctx["unit_to_m"]
    if own:
        # member marks (SB1, SC1) are no grid names; the middle of a bubble text is where the grid line is
        spots = [((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0, b[4]) for b in ctx.get("label_boxes") or []] or ctx["texts"]
        grids = detect_grids({**ctx, "texts": [t for t in spots if t[2].strip().upper() not in marks and not re.fullmatch(r"[A-Z]{2,3}\d{1,2}", t[2].strip().upper())]})
        if grids:
            grids["num"] = grid_run(grids["num"])
    else:
        grids = detect_grids(ctx)
    area = None
    if own:
        # sections drawn beside the plan repeat the marks: only labels inside the grid lines are members
        if not grids or not grids["let"]:
            return [], set()
        ps, ls = [p for _, p in grids["num"]], [p for _, p in grids["let"]]
        xs, ys = (ls, ps) if grids["num_axis"] == "y" else (ps, ls)
        m = (3.0 if ctx.get("label_boxes") else 1.5) / max(u_m, 1e-6)  # canopies and fascias stand outside the last grid
        area = (min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m)
    if own and ctx.get("label_boxes"):
        found = measure_marks(ctx, own, area, lambda x, y: _in_box(x, y, schedules["sched_boxes"], lay), grids)
        return _measured_mark_rows(found, own, ctx, db_records), {own[q["mark"]] for q in found}
    seen: list[tuple[float, float, str]] = []
    groups: Counter[tuple[str, str, str, float]] = Counter()
    drawn: dict[tuple[str, str, str, float], list[tuple[float, ...]]] = defaultdict(list)  # for the 3D view
    used: set[str] = set()
    max_d = 2.0 / max(u_m, 1e-6)
    votes: dict[str, list[bool]] = defaultdict(list)
    pending: list[tuple[float, float, str, str, Any, float]] = []
    for tx, ty, raw in ctx["texts"]:
        mk = raw.strip().upper()
        if mk not in marks or _in_box(tx, ty, schedules["sched_boxes"], lay):
            continue
        if area and not (area[0] <= tx <= area[2] and area[1] <= ty <= area[3]):
            continue
        if any(m == mk and math.hypot(tx - x, ty - y) * u_m < 0.3 for x, y, m in seen):
            continue
        seen.append((tx, ty, mk))
        prof = marks[mk]
        # member direction from the nearest drawn line
        best_d, best = float("inf"), None
        for sg in ctx["struct_segs"]:
            if sg[4] * u_m < 1.0:
                continue
            d = _pt_to_seg_dist(tx, ty, sg[0], sg[1], sg[2], sg[3])
            if d < best_d:
                best_d, best = d, sg
        horiz = best is None or abs(best[2] - best[0]) >= abs(best[3] - best[1])
        votes[mk].append(horiz)
        pending.append((tx, ty, mk, prof, best, best_d))
    # Members of one mark run the same way: use the majority direction for every label
    for tx, ty, mk, prof, best, best_d in pending:
        horiz = sum(votes[mk]) >= len(votes[mk]) / 2.0
        if own and best is not None:  # one framing-schedule mark is used in both directions
            horiz = abs(best[2] - best[0]) >= abs(best[3] - best[1])
        length, bay = None, ""
        if grids:
            # grid family whose lines cross this member's direction
            if horiz:
                fam = grids["let"] if grids["num_axis"] == "y" else grids["num"]
                pos = tx
            else:
                fam = grids["num"] if grids["num_axis"] == "y" else grids["let"]
                pos = ty
            lines = sorted(fam, key=lambda k: k[1])
            for (l0, p0), (l1, p1) in zip(lines, lines[1:]):
                if p0 <= pos <= p1:
                    length, bay = round(abs(p1 - p0) * u_m, 3), f"{l0}-{l1}"
                    drawn[(mk, prof, bay, length)].append((p0, ty, p1, ty) if horiz else (tx, p0, tx, p1))
                    break
        if length is None and best is not None and best_d <= max_d:
            length, bay = round(best[4] * u_m, 3), "measured"
            drawn[(mk, prof, bay, length)].append(tuple(best[:4]))
        if length is None:
            length, bay = 6.0, "default 6.0m - check"
        groups[(mk, prof, bay, length)] += 1
        used.add(prof)
    rows = []
    for (mk, prof, bay, length), n in sorted(groups.items()):
        rec = lookup_profile(db_records, prof)
        rows.append(
            {
                "drawing_ref": ctx["display_title"],
                "member_mark": "Beam",
                "profile": rec.get("profile", prof),
                "grade": "S355",
                "qty": n,
                "length_m": length,
                "remarks": f"Mark {mk} x{n} counted on plan, bay {bay} (grid c/c - web connection: no deduction; flange: deduct h/2 - check)",
                "at": {"sheet": lay, "on": "floor", "segs": drawn[(mk, prof, bay, length)]},
            }
        )
    return rows, used


def _outer_face(face: tuple[Any, ...], canon: str, segs: list[tuple[Any, ...]], u_m: float) -> tuple[Any, ...]:
    """A tapered column (BU W250/650) is labelled at its sloping inner face, which ends under the haunch. Its length
    is the outer face: it starts at the same foot, one foot depth away, and is longer."""
    m = re.match(r"BU W(\d+)/(\d+)", canon.upper())
    if not m:
        return face

    def foot(s: tuple[Any, ...]) -> tuple[float, float]:
        return (s[0], s[1]) if s[1] <= s[3] else (s[2], s[3])

    depth = min(float(m.group(1)), float(m.group(2))) / 1000.0
    fx, fy = foot(face)
    best, off = face, 0.12
    for s in segs:
        x, y = foot(s)
        if abs(s[2] - s[0]) <= 0.02 * abs(s[3] - s[1]) and abs(y - fy) * u_m <= 0.05 and face[4] < s[4] <= 1.6 * face[4]:
            d = abs(abs(x - fx) * u_m - depth)
            if d < off:
                best, off = s, d
    return best


def _in_box(x: float, y: float, boxes: list[tuple[str, float, float, float, float]], lay: str) -> bool:
    for bl, x0, y0, x1, y1 in boxes:
        if bl == lay and x0 <= x <= x1 and y0 <= y <= y1:
            return True
    return False


def _measure_elevation_column_heights(
    elev_vps: list[dict[str, Any]],
    db_records: dict[str, dict[str, Any]],
    drawn: dict[str, list[tuple[str, tuple[float, ...]]]] | None = None,
) -> dict[str, list[float]]:
    """Column heights by profile. `drawn` also receives each measured line and its sheet, so that every
    column can take the length drawn at its own place (and stand there in the 3D view)."""
    heights: dict[str, list[float]] = defaultdict(list)
    for vp in elev_vps:
        u_m = vp["unit_to_m"]
        v_segs = [
            s
            for s in vp["struct_segs"]
            if 2.0 <= (s[4] * u_m) <= 13.5 and abs(s[0] - s[2]) <= 0.35 * abs(s[1] - s[3])
        ]
        if not v_segs:
            v_segs = [s for s in vp["struct_segs"] if 2.0 <= (s[4] * u_m) <= 13.5]
        max_d = max(3.5 / max(u_m, 1e-4), 0.06 * vp["vh"])
        for tx, ty, raw in vp["texts"]:
            for _, canon, rec in _extract_profile_tokens(raw, db_records, sheet_role="ELEVATION"):
                if any(k in canon.upper() for k in ("UC ", "UKC ", "SHS 120", "UB 457", "UB 254")):
                    best_d, best_l, best_s = float("inf"), None, None
                    for sx1, sy1, sx2, sy2, l_raw, _ in v_segs:
                        d = _pt_to_seg_dist(tx, ty, sx1, sy1, sx2, sy2)
                        if d < best_d:
                            best_d, best_l, best_s = d, l_raw * u_m, (sx1, sy1, sx2, sy2)
                    if best_l is not None and best_d <= max_d:
                        heights[canon].append(round(best_l, 3))
                        if drawn is not None:
                            drawn.setdefault(canon, []).append((vp["layout"], best_s))
    return dict(heights)


def _compute_anchor_plan_members(
    anchor_vps: list[dict[str, Any]],
    schedules: dict[str, Any],
    elev_heights: dict[str, list[float]],
    db_records: dict[str, dict[str, Any]],
    assumptions: dict[str, Any],
    length_at: Callable[[str, tuple[float, float], str, float], float | None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Counter[str]]:
    """
    Step 3: Count every Column Mark (ST1..ST7 / C1..) & paired Base Plate letter (A..F) on Anchor Plan.
    `length_at` gives the length drawn at a column's own place; without it the section's average is used.
    Returns (mto_rows, ab_rows, column_counts_by_profile).
    """
    mto_rows: list[dict[str, Any]] = []
    ab_rows: list[dict[str, Any]] = []
    col_counts: Counter[str] = Counter()
    mark_map = schedules["mark_to_profiles"]
    bp_specs = schedules["bp_specs"]
    ab_specs = schedules["ab_specs"]
    boxes = schedules["sched_boxes"]
    embed_mm = float(assumptions.get("ab_embed_mm", 550.0) or 550.0)

    for vp in anchor_vps:
        lay = vp["layout"]
        u_m = vp["unit_to_m"]
        dwg_title = vp["display_title"]
        grid_txts = [(x, y, t) for x, y, t in vp["texts"] if not _in_box(x, y, boxes, lay)]

        bp_pts = [(x, y, t.strip().upper()) for x, y, t in grid_txts if re.match(r"^[A-F]$", t.strip().upper())]
        mark_pts = [(x, y, t.strip().upper()) for x, y, t in grid_txts if re.match(r"^(?:ST[1-9]|C\d+)$", t.strip().upper())]

        # Spatial deduplication of identical mark within 0.6m
        seen_pos: list[tuple[float, float, str]] = []
        col_mark_groups: Counter[tuple[str, str]] = Counter()
        bp_letter_counts: Counter[str] = Counter()
        mark_xy: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)  # for the 3D view

        for mx, my, mk in mark_pts:
            if any(sm == mk and math.hypot(mx - sx, my - sy) * u_m < 0.6 for sx, sy, sm in seen_pos):
                continue
            seen_pos.append((mx, my, mk))
            # Find nearest base plate mark A..F within 2.5m
            best_bp, best_d = "", float("inf")
            for bx, by, bp in bp_pts:
                d = math.hypot(mx - bx, my - by) * u_m
                if d < best_d and d <= 2.5:
                    best_d, best_bp = d, bp
            col_mark_groups[(mk, best_bp)] += 1
            mark_xy[(mk, best_bp)].append((mx, my))
            if best_bp:
                bp_letter_counts[best_bp] += 1

        # Also extract literal column profile mentions ONLY if no marks found
        if col_mark_groups:
            prof_counts_by_bp: Counter[tuple[str, str, str]] = Counter()
            for (mk, bp), cnt in col_mark_groups.items():
                # Stair marks ST4 / ST5 belong to Staircase sheet
                if mk in ("ST4", "ST5"):
                    continue
                profs = mark_map.get(mk, [])
                if not profs:
                    continue
                # A compound mark (ST2 = UC 356 main col + UB 457 portal col) is TWO columns at
                # each position: count every section the schedule lists for that mark.
                for col_p in profs:
                    prof_counts_by_bp[(col_p, mk, bp)] += cnt

            for (prof, mk, bp), cnt in sorted(prof_counts_by_bp.items(), key=lambda x: (-x[1], x[0][0])):
                hs = elev_heights.get(prof, [])
                if not hs:
                    # portal column beside a main column: same height as the main column of that mark
                    mains = [p for p in mark_map.get(mk, []) if p != prof and elev_heights.get(p)]
                    hs = elev_heights.get(mains[0], []) if mains else []
                col_len = round(statistics.mean(hs), 3) if hs else 7.6
                col_counts[prof] += cnt
                # columns of one mark can differ in height (side and middle of a sloping roof): one row per length
                by_len: list[tuple[list[float], list[tuple[float, float]], str]] = []
                for own, pt in sorted((((length_at(lay, q, prof, col_len) if length_at and hs else None), q) for q in mark_xy[(mk, bp)]), key=lambda k: (k[0] is None, k[0] or 0.0, k[1])):
                    note = "height as drawn at its grid on the Elevation" if own is not None or (hs and max(hs) - min(hs) <= 0.03) else ("average height from Elevation" if hs else "height default 7.6m")
                    if by_len and by_len[-1][2] == note and abs((own or col_len) - by_len[-1][0][0]) <= 0.03:
                        by_len[-1][0].append(own or col_len)
                        by_len[-1][1].append(pt)
                    else:
                        by_len.append(([own or col_len], [pt], note))
                mto_rows += [
                    {
                        "drawing_ref": dwg_title,
                        "member_mark": "Column",
                        "profile": prof,
                        "grade": "S355",
                        "qty": len(pts),
                        "length_m": round(statistics.mean(lens), 3),
                        "remarks": f"Mark {mk} (Base Plate '{bp or '?'}') counted on Anchor Plan; {note}",
                        "at": {"sheet": lay, "on": "ground", "pts": pts, "beside": prof != max(mark_map.get(mk) or [prof], key=lambda q: (lookup_profile(db_records, q) or {}).get("unit_wt") or 0.0)},
                    }
                    for lens, pts, note in by_len
                ]

            # Base plates from Anchor Plan
            for bp_lbl, bp_cnt in sorted(bp_letter_counts.items()):
                bp_info = bp_specs.get(bp_lbl)
                if bp_info:
                    mto_rows.append(
                        {
                            "drawing_ref": dwg_title,
                            "member_mark": "Base Plate",
                            "profile": bp_info["profile"],
                            "grade": "S355",
                            "qty": bp_cnt,
                            "length_m": round(bp_info["length_m"], 3),
                            "remarks": f"Base Plate Detail '{bp_lbl}' x {bp_cnt} column footings",
                            "at": {"sheet": lay, "on": "ground", "pts": [q for (_, b), pp in mark_xy.items() if b == bp_lbl for q in pp]},
                        }
                    )
                ab_info = ab_specs.get(bp_lbl)
                if ab_info:
                    dia = ab_info["dia_mm"]
                    qty_bp = ab_info["qty_per_bp"]
                    l_mm = embed_mm if dia >= 20 else ab_info.get("length_mm", 150.0)
                    nut_wt = 0.32 if dia >= 24 else (0.22 if dia >= 20 else 0.05)
                    ab_rows.append(
                        {
                            "drawing_ref": dwg_title,
                            "ref": f"Base Plate {bp_lbl} ({bp_cnt} cols x {qty_bp} M{int(dia)})",
                            "dia_mm": dia,
                            "length_mm": l_mm,
                            "nut_washer_kg": nut_wt,
                            "qty": bp_cnt * qty_bp,
                            "remarks": f"Source: {ab_info.get('source', 'AB Schedule')}",
                        }
                    )

    return mto_rows, ab_rows, col_counts


def _build_dxf_contexts(
    fname: str,
    fbytes: bytes,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]] | None:
    """Read one DXF into per-viewport sheet contexts (texts, segments, unit, role)."""
    logging.getLogger("ezdxf").setLevel(logging.CRITICAL)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".dxf", delete=False) as tmp:
            tmp.write(fbytes)
            tmp_path = tmp.name
        doc = ezdxf.readfile(tmp_path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    msp = doc.modelspace()
    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    viewports = _extract_dxf_viewports(doc)
    if not viewports:
        return None

    # Flatten ModelSpace once
    all_segments: list[tuple[float, float, float, float, float, str]] = []
    all_dims: list[tuple[float, float, float]] = []
    all_texts: list[tuple[float, float, str, str]] = []
    for ent_idx, ent in enumerate(_flatten_dxf_space(msp)):
        et = ent.dxftype()
        layer = str(getattr(ent.dxf, "layer", "0"))
        if et in ("LINE", "LWPOLYLINE"):
            for s in _dxf_seg_endpoints(ent):
                all_segments.append((s[0], s[1], s[2], s[3], s[4], layer))
        elif et == "DIMENSION":
            meas = float(getattr(ent.dxf, "actual_measurement", 0.0) or 0.0)
            pt = getattr(ent.dxf, "text_midpoint", None) or getattr(ent.dxf, "defpoint", None)
            if meas > 0 and pt is not None:
                all_dims.append((float(pt.x), float(pt.y), meas))
        elif et in ("TEXT", "MTEXT", "ATTRIB"):
            raw = ent.text if et == "MTEXT" else getattr(ent.dxf, "text", "")
            ins = getattr(ent.dxf, "insert", None)
            if ins is not None and raw:
                ct = _clean_cad_text(str(raw))
                if ct:
                    all_texts.append((float(ins.x), float(ins.y), ct, f"{ent_idx}_{round(ins.x,2)}_{round(ins.y,2)}"))

    # Check whether this is a rich multi-sheet DXF vs minimal test fixture
    role_prio = {"ANCHOR_PLAN": 0, "MEZZANINE": 0, "ROOF": 0, "STAIRCASE": 0, "PLAN": 0, "ELEVATION": 1, "DETAIL": 2, "SCHEDULE": 3, "KEY_PLAN": 9}
    vp_order = sorted(range(len(viewports)), key=lambda i: (role_prio.get(viewports[i]["role"], 4), viewports[i]["vw"] * viewports[i]["vh"]))
    seen_ids: set[str] = set()
    vp_contexts: list[dict[str, Any]] = []
    excluded_names: list[str] = []

    for vi in vp_order:
        vp = viewports[vi]
        if vp["role"] == "KEY_PLAN":
            continue
        x0, y0, x1, y1 = vp["x0"], vp["y0"], vp["x1"], vp["y1"]
        t_in: list[tuple[float, float, str]] = []
        for ix, iy, ct, eid in all_texts:
            if eid in seen_ids:
                continue
            if x0 <= ix <= x1 and y0 <= iy <= y1:
                t_in.append((ix, iy, ct))
                seen_ids.add(eid)
        if not t_in:
            continue

        vp_segs = [s for s in all_segments if (x0 <= s[0] <= x1 and y0 <= s[1] <= y1) or (x0 <= s[2] <= x1 and y0 <= s[3] <= y1)]
        vp_dims = [d[2] for d in all_dims if x0 <= d[0] <= x1 and y0 <= d[1] <= y1]
        vp_span = max(vp["vw"], vp["vh"])
        u_m = _detect_viewport_unit_to_m(vp_dims, vp_segs, vp_span, insunits)
        max_seg_raw = 0.78 * vp_span
        struct_segs = [s for s in vp_segs if 0.5 <= (s[4] * u_m) <= 45.0 and s[4] <= max_seg_raw]

        ms_all = " ".join(t[2] for t in t_in)
        role = _classify_structural_sheet(vp["label"], f"{vp['ps_text']}\n{ms_all}")
        disp = _clean_layout_display_name(vp["layout"], role, t_in)

        if role in ("RCC_EXCLUDED", "SHORING_EXCLUDED"):
            excluded_names.append(disp)
            continue

        vp_contexts.append(
            {
                "layout": vp["layout"],
                "display_title": disp,
                "role": role,
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "vw": vp["vw"],
                "vh": vp["vh"],
                "unit_to_m": u_m,
                "texts": t_in,
                "struct_segs": struct_segs,
                "long_segs": [sg for sg in vp_segs if sg[4] * u_m >= 2.0],
            }
        )

    return vp_contexts, excluded_names, {
        "file": fname,
        "type": "DXF (7-Step Engineering Pipeline)",
        "insunits": insunits,
        "layouts_processed": len(vp_contexts),
        "layouts_excluded": len(excluded_names),
    }


def _run_workflow_on_contexts(
    vp_contexts: list[dict[str, Any]],
    excluded_names: list[str],
    db_records: dict[str, dict[str, Any]],
    assump: dict[str, Any],
    file_reports: list[dict[str, Any]],
    notes: list[str],
) -> dict[str, Any]:
    """Steps 1-7 over sheet contexts from any source (DXF viewports or PDF pages)."""
    all_mto_rows: list[dict[str, Any]] = []
    all_deck_rows: list[dict[str, Any]] = []
    all_ab_rows: list[dict[str, Any]] = []
    discrepancies: list[str] = []
    workflow_steps: list[dict[str, str]] = []
    workflow_steps.append(
        {
            "step": "1. Sheet Map & Exclusions",
            "status": "done",
            "detail": f"Mapped {len(vp_contexts)} structural sheets; excluded {len(excluded_names)} RCC/shoring sheet(s)"
            + (f" ({', '.join(excluded_names[:3])})." if excluded_names else "."),
        }
    )

    # Step 2: Schedules & Haunches
    schedules = _decode_schedules(vp_contexts, db_records, discrepancies)
    workflow_steps.append(
        {
            "step": "2. Schedules & Mark Decoder",
            "status": "done",
            "detail": f"Decoded {len(schedules['mark_to_profiles'])} mark mapping(s), {len(schedules['bp_specs'])} base plate detail(s), {len(schedules['ab_specs'])} AB row(s), excluded {len(schedules['rcc_marks'])} RCC mark(s).",
        }
    )

    # Step 3: Elevation Column Heights + Anchor Plan Columns & Base Plates
    elev_vps = [v for v in vp_contexts if v["role"] == "ELEVATION"]
    anchor_vps = [v for v in vp_contexts if v["role"] == "ANCHOR_PLAN"]
    column_lines: dict[str, list[tuple[str, tuple[float, ...]]]] = {}
    elev_heights = _measure_elevation_column_heights(elev_vps, db_records, column_lines)
    ap_rows, ap_ab, anchor_cols_seen = _compute_anchor_plan_members(anchor_vps, schedules, elev_heights, db_records, assump, column_length_finder(vp_contexts, column_lines))
    all_mto_rows.extend(ap_rows)
    all_ab_rows.extend(ap_ab)
    layout_rows, layout_notes = column_layout_rows(
        vp_contexts, _framing_schedule, db_records, lambda p: float((lookup_profile(db_records, p) or {}).get("unit_wt") or 0.0),
        sizes={str(k).strip().upper(): (lookup_profile(db_records, str(v)) or {}).get("profile") or str(v) for k, v in (assump.get("mark_sizes") or {}).items()},
    )
    all_mto_rows.extend(layout_rows)
    notes.extend(layout_notes)
    workflow_steps.append(
        {
            "step": "3. Anchor Plan Columns & Base Plates",
            "status": "done",
            "detail": f"Extracted {sum(anchor_cols_seen.values()) + sum(q['qty'] for q in layout_rows)} columns across grid marks, matching Base Plates & {sum(a['qty'] for a in ap_ab)} Anchor Bolts.",
        }
    )

    # Step 4: Rigid Frame Elevations & Side Walls (Sub-Frame Grid Grouping)
    elev_rows_added = 0
    roof_rafter_cnt = 0
    has_floor_plan = any(v["role"] == "MEZZANINE" for v in vp_contexts)
    haunch_sites = schedules.get("haunch_sites", [])
    all_haunch_profs = [hp for hps in schedules["haunch_profiles"].values() for hp in hps]
    haunch_prof = Counter(all_haunch_profs).most_common(1)[0][0] if all_haunch_profs else ""
    frame_cols_seen: set[str] = set()  # column profiles already counted on rigid-frame elevations
    # Profiles named anywhere other than a side/end wall elevation
    profs_off_wall: set[str] = set()
    wall_only: set[str] = set()
    for _v in vp_contexts:
        _side_sheet = _v["role"] == "ELEVATION" and re.search(r"SIDE\s+WALL|END\s+WALL", " ".join(t[2] for t in _v["texts"]).upper()) and not re.search(r"RIGID\s+FRAME", " ".join(t[2] for t in _v["texts"]).upper())
        for _x, _y, _t in _v["texts"]:
            if _side_sheet:
                continue
            for _, _c, _r in _extract_profile_tokens(_t, db_records):
                if _r:
                    profs_off_wall.add(_c)
    skipped_elev: Counter[str] = Counter()
    frame_headings_done: set[str] = set()
    frame_widths: dict[int, float] = {}

    def _seg_kind(s: tuple[float, ...]) -> str:
        dx, dy = abs(s[2] - s[0]), abs(s[3] - s[1])
        if dx <= 0.12 * dy:
            return "V"
        if dy <= 0.03 * dx:
            return "H"
        return "S"

    # Rigid-frame elevations first so side walls can recognise frame-column repeats
    elev_order = sorted(elev_vps, key=lambda v: 0 if ("RIGID" in v["display_title"].upper() or "FRAME @" in " ".join(t[2] for t in v["texts"]).upper()) else 1)
    for evp in elev_order:
        u_m = evp["unit_to_m"]
        disp = evp["display_title"]
        lay = evp["layout"]
        max_d = max(4.0 / max(u_m, 1e-4), 0.08 * min(evp["vw"], evp["vh"]))

        sub_headings: list[tuple[float, float, str, int, str]] = []
        for sx, sy, stxt in evp["texts"]:
            m_sub = re.search(
                r"(?:RIGID\s+FRAME|SIDE\s+WALL|END\s+WALL|GABLE\s+FRAME)\s+ELEVATION\s*@\s*GL\.?\s*[A-Z0-9,\-\s.]+|FRAME\s*@\s*GRIDS?\s*\(?\s*[A-Z0-9,\-\s.]+(?:TO\s*[A-Z]?\d+)?\s*\)?",
                stxt,
                re.I,
            )
            if m_sub:
                stitle = re.sub(r"\s+", " ", m_sub.group(0).strip().upper()).rstrip(".")
                smult, slbl = _extract_grid_frame_multiplier([(sx, sy, stitle)])
                sub_headings.append((sx, sy, f"{stitle} [{lay}]", smult, slbl))
        if not sub_headings:
            fm, fl = _extract_grid_frame_multiplier(evp["texts"])
            sub_headings.append((evp["x0"], evp["y0"], disp, fm, fl))

        def _heading_for(tx: float, ty: float) -> tuple[float, float, str, int, str]:
            # CAD view titles sit UNDER their view: take the closest heading below the
            # label (within ~half a sheet width), else the nearest heading.
            below = [h for h in sub_headings if h[1] < ty and abs(tx - h[0]) <= 0.5 * evp["vw"]]
            if len(sub_headings) > 1 and below:
                return min(below, key=lambda h: (ty - h[1]) + 0.25 * abs(tx - h[0]))
            return min(sub_headings, key=lambda h: math.hypot(tx - h[0], ty - h[1]))

        # Intermediate floor levels drawn on this sheet ("MEZZANINE. FLOOR (+4.00 M.)", "F.F.L. (+4.00m.)")
        floor_level_ys: list[float] = []
        for lx, ly, lt in evp["texts"]:
            lu = lt.upper()
            m_lv = re.search(r"\(\s*\+\s*(\d+(?:\.\d+)?)\s*M", lu)
            if m_lv and ("MEZZ" in lu or "F.F.L" in lu or "FLOOR" in lu) and float(m_lv.group(1)) >= 1.0:
                floor_level_ys.append(ly)

        local_counts: Counter[tuple[str, int, str, str, str]] = Counter()
        paired: dict[tuple[str, str], str] = {}
        local_lens: dict[tuple[str, str, str], list[float]] = defaultdict(list)
        sheet_lens: dict[tuple[str, str], list[float]] = defaultdict(list)
        local_segs: dict[tuple[str, str, str], list[tuple[float, ...]]] = defaultdict(list)  # for the 3D view
        lay_sites = [(hx, hy) for hl, hx, hy in haunch_sites if hl == lay]

        view_txt: dict[str, list[tuple[float, float, str]]] = defaultdict(list)
        raf_lbl: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
        col_lbl: dict[str, list[tuple[float, float, str, float, float]]] = defaultdict(list)
        hau_lbl: dict[str, list[tuple[float, float, str]]] = defaultdict(list)
        for tx, ty, raw in evp["texts"]:
            heading = _heading_for(tx, ty)
            _, _, sub_title, sub_mult, sub_lbl = heading
            view_txt[sub_title].append((tx, ty, raw))
            if re.search(r"HAUNCH|\bCUT\s*-?\s*O(?:F{1,2})?\b|\bCUTO\b", raw, re.I):
                hau_lbl[sub_title].append((tx, ty, raw))
            is_side = "SIDE WALL" in sub_title or "END WALL" in sub_title
            for _, canon, rec in _extract_profile_tokens(raw, db_records, sheet_role="ELEVATION"):
                if not rec or rec.get("category") == "Plates":
                    continue
                role = _infer_member_role(canon, raw, "ELEVATION")
                if role == "Steel Member" and canon.upper().startswith(("BU", "I ")) and ("FRAME @" in sub_title or "RIGID" in sub_title) and not re.search(r"RAFTER|BEAM", raw, re.I):
                    role = "Column"  # built-up (tapered) member labelled on a frame elevation = frame column
                if role == "Steel Member" and canon.upper().startswith(("BU", "I ")):
                    # built-up section: a column when it labels a vertical member, else a rafter/beam
                    dv_b = min((_pt_to_seg_dist(tx, ty, *sg[:4]) for sg in evp["struct_segs"] if _seg_kind(sg) == "V" and 2.0 <= sg[4] * u_m <= 14.0), default=float("inf"))
                    dh_b = min((_pt_to_seg_dist(tx, ty, *sg[:4]) for sg in evp["struct_segs"] if _seg_kind(sg) != "V" and 1.0 <= sg[4] * u_m <= 30.0), default=float("inf"))
                    role = "Column" if dv_b <= dh_b else "Beam"
                # Second line of a multi-line "HAUNCH CUT OFF FROM / UB 610x229x125" callout is
                # the haunch's parent section, not a full-length girder
                if role != "Haunch" and any(
                    abs(tx - hx) * u_m <= 8.0 and abs(ty - hy) * u_m <= 3.0 for hx, hy in lay_sites
                ):
                    skipped_elev[f"{canon} (haunch callout parent section)"] += 1
                    continue
                if role == "Haunch" and haunch_prof:
                    continue  # haunches are added per frame below from the 'HAUNCH CUT OFF FROM' section
                if role == "Column" and canon in anchor_cols_seen:
                    continue
                if canon in anchor_cols_seen and role in ("Beam", "Column"):
                    # e.g. UB 457 portal column: already counted on the anchor plan. Skip the
                    # label when it sits on a vertical member (column view), keep beams.
                    dv = min((_pt_to_seg_dist(tx, ty, *sg[:4]) for sg in evp["struct_segs"] if _seg_kind(sg) == "V" and 2.0 <= sg[4] * u_m <= 14.0), default=float("inf"))
                    dh = min((_pt_to_seg_dist(tx, ty, *sg[:4]) for sg in evp["struct_segs"] if _seg_kind(sg) != "V" and 1.0 <= sg[4] * u_m <= 30.0), default=float("inf"))
                    if dv <= max_d and dv < dh:
                        skipped_elev[f"{canon} (portal column - counted on anchor plan)"] += 1
                        continue
                if is_side and canon.upper().startswith(("SHS", "RHS", "TUB", "CHS")) and canon not in profs_off_wall:
                    if not assump.get("include_wall_only_hollow", True):
                        skipped_elev[f"{canon} (wall-only hollow section, left out by setting)"] += 1
                        continue
                    wall_only.add(canon)
                    # posts or rails: the kind of line most labels of this row stand at
                    posts = 0
                    row = [(x, y) for x, y, t in evp["texts"] if t == raw and abs(y - ty) * u_m <= 0.5]
                    for x, y in row:
                        dv = min((_pt_to_seg_dist(x, y, *sg[:4]) for sg in evp["struct_segs"] if _seg_kind(sg) == "V" and 2.0 <= sg[4] * u_m <= 14.0), default=float("inf"))
                        dh = min((_pt_to_seg_dist(x, y, *sg[:4]) for sg in evp["struct_segs"] if _seg_kind(sg) != "V" and 0.8 <= sg[4] * u_m <= 30.0), default=float("inf"))
                        posts += dv <= dh
                    role = "Column" if 2 * posts > len(row) else "Strut"
                if role == "Column" and is_side and canon in frame_cols_seen:
                    skipped_elev[f"{canon} (side-wall view of frame columns)"] += 1
                    continue

                # Columns measure on vertical members; rafters / beams on sloped or level ones
                want = ("V",) if role == "Column" else ("H", "S")
                lim = (2.0, 14.0) if role == "Column" else (0.8, 30.0)
                best_d, best_seg = float("inf"), None
                for seg in evp["struct_segs"]:
                    lm = seg[4] * u_m
                    if not (lim[0] <= lm <= lim[1]) or _seg_kind(seg) not in want:
                        continue
                    d = _pt_to_seg_dist(tx, ty, seg[0], seg[1], seg[2], seg[3])
                    if d < best_d:
                        best_d, best_seg = d, seg
                if role == "Beam" and best_seg is not None and best_d <= max_d and _seg_kind(best_seg) == "S":
                    role = "Rafter"
                at_floor = any(abs(ty - fy) * u_m <= 2.0 for fy in floor_level_ys)
                if role == "Beam" and has_floor_plan and at_floor and not is_side:
                    # Level beams in a frame elevation are the floor beams: the floor framing plan counts them
                    skipped_elev[f"{canon} (floor beam - counted on framing plan)"] += 1
                    continue
                if role == "Column" and best_seg is not None:
                    best_seg = _outer_face(best_seg, canon, evp["struct_segs"], u_m)
                if best_seg is not None and best_d <= max_d:
                    lv = round(best_seg[4] * u_m, 3)
                    local_lens[(sub_title, canon, role)].append(lv)
                    local_segs[(sub_title, canon, role)].append(tuple(best_seg[:4]))
                    sheet_lens[(canon, role)].append(lv)
                local_counts[(sub_title, sub_mult, sub_lbl, canon, role)] += 1
                if role == "Column" and not is_side:
                    frame_cols_seen.add(canon)
                if role == "Column":
                    m_bu = re.search(r"W\s*(\d+)(?:\s*/\s*(\d+))?", canon.upper()) if canon.upper().startswith("BU") else None
                    depth = (float(m_bu.group(2) or m_bu.group(1)) if m_bu else float(rec.get("H_mm", 300) or 300)) / 1000.0
                    col_lbl[sub_title].append((tx, ty, canon, float(rec.get("unit_wt", 0) or 0), depth))
                elif role in ("Beam", "Rafter") and canon.upper().startswith(("UB", "UKB", "BU", "IPE", "HE")):
                    raf_lbl[sub_title][canon].append((tx, ty))

        # One of the two column labels of a portal frame is easily missed by OCR. Another frame on this sheet
        # that shows the same built-up columns as a pair at the same places tells that there are two.
        for (sub_title, sub_mult, sub_lbl, canon, role), raw_cnt in list(local_counts.items()):
            if role != "Column" or raw_cnt != 1 or not canon.upper().startswith("BU"):
                continue
            here = [c[0] for c in col_lbl[sub_title] if c[2] == canon]
            for other, labels in col_lbl.items():
                xs = sorted(c[0] for c in labels if c[2] == canon)
                if other != sub_title and len(xs) == 2 and (xs[1] - xs[0]) * u_m > 5.0 and here and min(abs(here[0] - x) for x in xs) * u_m <= 1.5:
                    local_counts[(sub_title, sub_mult, sub_lbl, canon, role)] = 2
                    paired[(sub_title, canon)] = other
                    mine, theirs = local_lens.get((sub_title, canon, role)), local_lens.get((other, canon, role))
                    if theirs and mine and statistics.mean(mine) < 0.9 * statistics.mean(theirs):
                        local_lens[(sub_title, canon, role)] = list(theirs)  # only the short inner face was found here
                    break

        # Frame width per grid line, from each frame view's bay dimension chain
        for sub_title_w, txts_w in view_txt.items():
            if not ("FRAME @" in sub_title_w or "RIGID" in sub_title_w):
                continue
            chain_xy_w = _chain_figures(txts_w)
            width_w = sum(float(t.strip()) / 1000.0 for x, y, t in txts_w if (x, y) in chain_xy_w and re.fullmatch(r"\d{4,5}", t.strip()))
            if width_w <= 0:
                continue
            m_gl = re.search(r"@\s*(?:GL\.?|GRIDS?)\s*\(?\s*([0-9,\-\s]+(?:\s*(?:TO|-)\s*\d+)?)", sub_title_w, re.I)
            if not m_gl:
                continue
            body = re.sub(r"\s*(?:TO|-)\s*", "-", m_gl.group(1).strip().upper())
            for part in re.split(r"[,&\s]+", body):
                mr = re.match(r"^(\d+)-(\d+)$", part)
                nums_w = range(int(mr.group(1)), int(mr.group(2)) + 1) if mr else ([int(part)] if part.isdigit() else [])
                for n_w in nums_w:
                    frame_widths[n_w] = max(frame_widths.get(n_w, 0.0), round(width_w, 3))

        # Frame views with a bay dimension chain: rafters from spans, haunches from label groups
        span_rows: list[dict[str, Any]] = []
        for (sub_title, sub_mult, sub_lbl, canon, role), raw_cnt in list(local_counts.items()):
            pass
        for sub_title, by_prof in raf_lbl.items():
            if not ("FRAME @" in sub_title or "RIGID" in sub_title):
                continue
            runs = _frame_rafter_runs(view_txt[sub_title], {(cp, "Rafter"): pp for cp, pp in by_prof.items()}, col_lbl.get(sub_title, []), u_m)
            if not runs:
                continue
            mult_v = next((k[1] for k in local_counts if k[0] == sub_title), 1)
            lbl_v = next((k[2] for k in local_counts if k[0] == sub_title), "")
            for cp, pieces in runs.items():
                for k in [k for k in local_counts if k[0] == sub_title and k[3] == cp and k[4] in ("Beam", "Rafter", "Haunch")]:
                    del local_counts[k]
                for ln, n_runs, note in pieces:
                    span_rows.append(
                        {
                            "drawing_ref": sub_title,
                            "member_mark": "Rafter",
                            "profile": cp,
                            "grade": "S355",
                            "qty": n_runs * max(1, mult_v),
                            "length_m": ln,
                            "remarks": (f"{lbl_v} ({mult_v} frames x {n_runs}) - " if mult_v > 1 else f"{n_runs} per frame - ") + note,
                        }
                    )
                    roof_rafter_cnt += n_runs * max(1, mult_v)
            # haunches drawn as labels ("UB 610 + HAUNCH" / "CUT OF 610x229x140"): one per label group
            if hau_lbl.get(sub_title) and not haunch_prof:
                groups_h: list[list[tuple[float, float, str]]] = []
                for hp in hau_lbl[sub_title]:
                    for g in groups_h:
                        if any(math.hypot(hp[0] - q[0], hp[1] - q[1]) * u_m <= 6.0 for q in g):
                            g.append(hp)
                            break
                    else:
                        groups_h.append([hp])
                chain_xy = _chain_figures(view_txt[sub_title])
                hdims = [
                    (x, y, float(t.strip()) / 1000.0)
                    for x, y, t in view_txt[sub_title]
                    if re.fullmatch(r"\d{4}", t.strip()) and 1500 <= int(t.strip()) <= 6000 and (x, y) not in chain_xy
                ]
                chain_v = {round(float(t.strip()) / 1000.0, 3) for x, y, t in view_txt[sub_title] if (x, y) in chain_xy}
                hdims = [h for h in hdims if round(h[2], 3) not in chain_v]
                prof_h = next(iter(runs), "")
                for g in groups_h:
                    gx = statistics.mean(q[0] for q in g)
                    gy = statistics.mean(q[1] for q in g)
                    near = sorted((math.hypot(x - gx, (y - gy) * 0.3) * u_m, v) for x, y, v in hdims)
                    hl = near[0][1] if near and near[0][0] <= 8.0 else 1.05
                    for t_ in (q[2] for q in g):
                        for _, cpp, rr in _extract_profile_tokens(t_, db_records):
                            if rr and cpp.upper().startswith(("UB", "UKB", "BU")):
                                prof_h = cpp
                    span_rows.append(
                        {
                            "drawing_ref": sub_title,
                            "member_mark": "Haunch",
                            "profile": prof_h,
                            "grade": "S355",
                            "qty": max(1, mult_v),
                            "length_m": round(hl, 3),
                            "remarks": f"Haunch label group x {max(1, mult_v)} frame(s); length {'from ' + format(hl * 1000, '.0f') + ' dimension' if hl != 1.05 else '1.05 m ASSUMED'}",
                            "at": {"on": "haunch", "view": sub_title},
                        }
                    )
        all_mto_rows.extend(span_rows)
        elev_rows_added += len(span_rows)

        rafters_per_heading: Counter[str] = Counter()
        for (sub_title, sub_mult, sub_lbl, canon, role), raw_cnt in local_counts.items():
            lens = local_lens.get((sub_title, canon, role)) or sheet_lens.get((canon, role), [])
            avg_l = round(statistics.mean(lens), 3) if lens else 8.0
            eff_qty = raw_cnt * sub_mult if sub_mult > 1 else raw_cnt
            if role == "Rafter":
                roof_rafter_cnt += eff_qty
                rafters_per_heading[sub_title] += raw_cnt
            all_mto_rows.append(
                {
                    "drawing_ref": sub_title,
                    "member_mark": role,
                    "profile": canon,
                    "grade": "S355",
                    "qty": eff_qty,
                    "length_m": avg_l,
                    "remarks": (f"{sub_lbl} ({sub_mult} frames x {raw_cnt})" if sub_mult > 1 else f"Measured on {sub_title}")
                    + (" | lengths not measured - default 8.0m, check" if not lens else "")
                    + (" | CHECK: seen only on the wall elevation, ask if it is in scope" if canon in wall_only else "")
                    + (f" | one label read, 2 columns as on {paired[(sub_title, canon)].split(' [')[0]}" if role == "Column" and (sub_title, canon) in paired else ""),
                    "at": {"sheet": lay, "on": "elevation", "view": sub_title, "segs": local_segs[(sub_title, canon, role)]},
                }
            )
            elev_rows_added += 1

        # Haunches: every rigid frame gets 2 eaves haunches, plus 2 apex haunches when the
        # frame has a ridge (two rafter runs). Profile = the 'HAUNCH CUT OFF FROM' section.
        if haunch_prof:
            for _, _, sub_title, sub_mult, sub_lbl in sub_headings:
                if not ("RIGID" in sub_title or "FRAME @" in sub_title) or sub_title in frame_headings_done:
                    continue
                frame_headings_done.add(sub_title)
                if rafters_per_heading.get(sub_title, 0) <= 0:
                    continue
                n_frames = max(1, sub_mult)
                per_frame = 4 if rafters_per_heading[sub_title] >= 2 else 2
                all_mto_rows.append(
                    {
                        "drawing_ref": sub_title,
                        "member_mark": "Haunch",
                        "profile": haunch_prof,
                        "grade": "S355",
                        "qty": per_frame * n_frames,
                        "length_m": 1.05,
                        "remarks": f"{n_frames} frame(s) x {per_frame} haunches (2 eaves"
                        + (" + 2 apex" if per_frame == 4 else "")
                        + ") from 'HAUNCH CUT OFF FROM' callout; length 1.05m ASSUMED - measure on connection detail",
                        "at": {"on": "haunch", "view": sub_title},
                    }
                )
                elev_rows_added += 1

    if skipped_elev:
        sample = ", ".join(f"{k} x{v}" for k, v in list(skipped_elev.items())[:6])
        notes.append(f"Elevation repeats not counted again: {sample}.")

    workflow_steps.append(
        {
            "step": "4. Frame Elevations & Side Walls",
            "status": "done",
            "detail": f"Processed {len(elev_vps)} elevation sheet(s), extracted {elev_rows_added} frame/wall/haunch groups with grid multipliers.",
        }
    )

    # Step 5: Mezzanine Framing, Roof Purlins/Sag Rods/Bracing & Deck Area
    mezz_vps = [v for v in vp_contexts if v["role"] == "MEZZANINE"]
    roof_vps = [v for v in vp_contexts if v["role"] == "ROOF"]
    lap_m = float(assump.get("purlin_lap_m", 0.0) or 0.0)

    # Platforms and other floors with their own framing schedule, whatever the sheet is called
    for pvp in vp_contexts:
        if pvp["role"] in ("MEZZANINE", "ROOF") or not schedules["sheet_marks"].get(pvp["layout"]):
            continue
        if not any(re.search(r"\b(?:PLATFORM|FLOOR|FRAMING|BEAMS?|WALKWAY)\b.*\b(?:LAYOUT|PLAN)\b", t[2], re.I) for t in pvp["texts"]):
            continue
        mark_rows, _ = _count_schedule_marks(pvp, schedules, db_records)
        all_mto_rows.extend(mark_rows)
        lst = ", ".join(f"{m}={p}" for m, p in schedules["sheet_marks"][pvp["layout"]].items())
        notes.append(
            f"{pvp['display_title']}: counted {sum(q['qty'] for q in mark_rows)} platform members from the framing schedule marks ({lst})."
            if mark_rows
            else f"{pvp['display_title']}: framing schedule read ({lst}) but its marks could not be counted - count them by hand."
        )

    for mvp in mezz_vps:
        u_m = mvp["unit_to_m"]
        disp = mvp["display_title"]
        lay = mvp["layout"]
        max_d = max(4.0 / max(u_m, 1e-4), 0.08 * min(mvp["vw"], mvp["vh"]))
        mezz_counts: Counter[tuple[str, str]] = Counter()
        mezz_lens: dict[tuple[str, str], list[float]] = defaultdict(list)
        mezz_segs: dict[tuple[str, str], list[tuple[float, ...]]] = defaultdict(list)  # for the 3D view

        # Members labelled by schedule MARK (SJ1 / MB1 / CH): one label = one member
        mark_rows, mark_profiles = _count_schedule_marks(mvp, schedules, db_records)
        all_mto_rows.extend(mark_rows)
        if mark_rows:
            notes.append(
                f"{disp}: counted {sum(r['qty'] for r in mark_rows)} members from schedule marks ("
                + ", ".join(f"{m}={p}" for m, p in (schedules["sheet_marks"].get(lay) or schedules["beam_marks"]).items())
                + "); length = grid bay c/c."
            )

        for tx, ty, raw in mvp["texts"]:
            if _in_box(tx, ty, schedules["sched_boxes"], lay):
                continue
            if "IF REQD" in raw.upper() and assump.get("exclude_conditional", True):
                continue
            for _, canon, rec in _extract_profile_tokens(raw, db_records, sheet_role="MEZZANINE"):
                if not rec:
                    continue
                if canon in mark_profiles and not rec.get("default_length_m"):
                    continue  # already counted mark-by-mark
                role = _infer_member_role(canon, raw, "MEZZANINE")
                if role == "Column" and canon in anchor_cols_seen:
                    continue
                if rec.get("default_length_m"):
                    mezz_counts[(canon, role)] += 2 if "DOUBLE" in raw.upper() else 1
                    mezz_lens[(canon, role)].append(float(rec["default_length_m"]))
                    continue
                best_d, best_l, best_s = float("inf"), None, None
                for sx1, sy1, sx2, sy2, l_raw, _ in mvp["struct_segs"]:
                    d = _pt_to_seg_dist(tx, ty, sx1, sy1, sx2, sy2)
                    if d < best_d:
                        best_d, best_l, best_s = d, l_raw * u_m, (sx1, sy1, sx2, sy2)
                if best_l is not None and best_d <= max_d and 1.0 <= best_l <= 25.0:
                    mezz_lens[(canon, role)].append(round(best_l, 3))
                    mezz_segs[(canon, role)].append(best_s)
                mezz_counts[(canon, role)] += 1

        for (canon, role), cnt in mezz_counts.items():
            lens = mezz_lens.get((canon, role), [])
            avg_l = round(statistics.mean(lens), 3) if lens else 6.0
            all_mto_rows.append(
                {
                    "drawing_ref": disp,
                    "member_mark": role,
                    "profile": canon,
                    "grade": "S275" if role in ("Cleat Angle", "Cleat Plate", "Shear Plate", "Flange Plate") else "S355",
                    "qty": cnt,
                    "length_m": avg_l,
                    "remarks": f"Mezzanine {'3D plate/angle dim' if role.endswith(('Plate', 'Angle')) else 'framing'}",
                    "at": {"sheet": lay, "on": "floor", "segs": mezz_segs[(canon, role)]},
                }
            )

        # Estimate Mezzanine composite deck from mezzanine edge span x secondary joist bay depth (3.5..10m)
        slab_segs = [s for s in mvp["struct_segs"] if (s[4] * u_m) >= 3.5 and not _in_box(s[0], s[1], schedules["sched_boxes"], lay)]
        if slab_segs:
            horiz = sorted([s[4] * u_m for s in slab_segs if abs(s[1] - s[3]) <= 0.25 / u_m], reverse=True)
            joist_spans = [l for l in mezz_lens.get(("UB 406X178X74", "Beam"), []) + [s[4] * u_m for s in slab_segs if abs(s[0] - s[2]) <= 0.25 / u_m] if 3.5 <= l <= 10.5]
            if horiz and joist_spans and horiz[0] >= 10.0:
                deck_depth = round(statistics.median(joist_spans), 3)
                deck_area = round(horiz[0] * deck_depth, 2)
                all_deck_rows.append(
                    {
                        "drawing_ref": disp,
                        "ref": f"Mezzanine Composite Deck ({round(horiz[0],2)}m x {deck_depth}m framing zone — confirm overhangs/voids)",
                        "thk_mm": float(assump.get("deck_thk_mm", 0.75) or 0.75),
                        "rib_factor": float(assump.get("deck_rib_factor", 1.35) or 1.35),
                        "area_sqm": deck_area,
                        "remarks": "CAD bounding framing zone; confirm overhangs & stair openings",
                    }
                )

    for rvp in roof_vps:
        u_m = rvp["unit_to_m"]
        disp = rvp["display_title"]
        lay = rvp["layout"]
        max_d = max(4.0 / max(u_m, 1e-4), 0.08 * min(rvp["vw"], rvp["vh"]))
        roof_counts: Counter[tuple[str, str]] = Counter()
        roof_lens: dict[tuple[str, str], list[float]] = defaultdict(list)
        seen_roof_rafters = any(r["member_mark"] == "Rafter" for r in all_mto_rows)
        elev_frame_profiles = {
            r["profile"] for r in all_mto_rows if r["member_mark"] in ("Rafter", "Beam") and re.search(r"ELEVATION|FRAME @", str(r["drawing_ref"]).upper())
        }
        roof_repeats: Counter[str] = Counter()
        own_marks = schedules["sheet_marks"].get(lay)
        if own_marks:
            mark_rows, _ = _count_schedule_marks(rvp, schedules, db_records)
            mark_rows = [q for q in mark_rows if q["profile"] not in elev_frame_profiles]
            for q in mark_rows:
                q["at"]["on"] = "roof"
            all_mto_rows.extend(mark_rows)
            lst = ", ".join(f"{m}={p}" for m, p in own_marks.items())
            notes.append(
                f"{disp}: counted {sum(q['qty'] for q in mark_rows)} members from the framing schedule marks ({lst}); length = grid bay c/c, check."
                if mark_rows
                else f"{disp}: framing schedule read ({lst}) but its marks could not be counted on the plan - count them by hand."
            )

        for tx, ty, raw in rvp["texts"]:
            if _in_box(tx, ty, schedules["sched_boxes"], lay):
                continue
            if "IF REQD" in raw.upper() and assump.get("exclude_conditional", True):
                continue
            for _, canon, rec in _extract_profile_tokens(raw, db_records, sheet_role="ROOF"):
                if not rec:
                    continue
                role = _infer_member_role(canon, raw, "ROOF")
                if role == "Column" and canon in anchor_cols_seen:
                    continue
                if role == "Rafter" and seen_roof_rafters:
                    continue
                if role in ("Beam", "Rafter") and canon in elev_frame_profiles:
                    roof_repeats[canon] += 1
                    continue
                if rec.get("default_length_m"):
                    roof_counts[(canon, role)] += 1
                    roof_lens[(canon, role)].append(float(rec["default_length_m"]))
                    continue
                # Strict segment bounds per role so sag rods never grab 23m rafters
                min_l, max_l = (0.5, 3.5) if role == "Sag Rod" else ((3.0, 12.0) if role == "Purlin" else (2.0, 26.0))
                best_d, best_l = float("inf"), None
                for sx1, sy1, sx2, sy2, l_raw, _ in rvp["struct_segs"]:
                    lm = l_raw * u_m
                    if not (min_l <= lm <= max_l):
                        continue
                    d = _pt_to_seg_dist(tx, ty, sx1, sy1, sx2, sy2)
                    if d < best_d:
                        best_d, best_l = d, lm
                if best_l is not None and best_d <= max_d:
                    roof_lens[(canon, role)].append(round(best_l, 3))
                roof_counts[(canon, role)] += 1

        if roof_repeats:
            notes.append(
                f"{disp}: roof-plan labels already counted on frame elevations not added again: "
                + ", ".join(f"{k} x{v}" for k, v in roof_repeats.items())
                + "."
            )
        # Purlins: count the drawn purlin lines bay by bay instead of the "typ." label
        geo_purlin_done: set[str] = set()
        purlin_profs = [c for (c, r) in roof_counts if r == "Purlin"]
        if purlin_profs:
            from engine.grid_geometry import count_runs_across_frames, detect_grids

            grids = detect_grids(rvp)
            runs = count_runs_across_frames(rvp, grids, rvp.get("long_segs") or rvp["struct_segs"]) if grids else None
            if runs and runs["pieces"] > 0:
                prof = max(purlin_profs, key=lambda c: roof_counts[(c, "Purlin")])
                # "@ 1470 mm MAX SPACING" while the plan draws lines ~2x apart: the plan shows
                # every second purlin - put the intermediate ones back (count follows the note)
                k_fill = 1
                roof_up = " | ".join(t for _, _, t in rvp["texts"]).upper()
                m_sp = re.search(r"@\s*(\d{3,4})\s*MM\.?\s*(?:MAX\.?|MAXIMUM)?\s*SPACING", roof_up)
                if m_sp:
                    s_note = float(m_sp.group(1)) / 1000.0
                    if runs["spacing_m"] > 1.3 * s_note:
                        k_fill = max(1, round(runs["spacing_m"] / s_note))
                bays_iter = list(runs["bays"])
                if k_fill > 1 and frame_widths:
                    # plan shows only some purlins: lines per bay = frame width / noted max spacing + 1,
                    # width from the frame elevations (narrower frame of the two bounding the bay)
                    fr_sorted = sorted(grids["num"], key=lambda k: k[0])
                    bays_iter = []
                    for (n0, p0), (n1, p1) in zip(fr_sorted, fr_sorted[1:]):
                        if n0 in frame_widths and n1 in frame_widths:
                            w_b = min(frame_widths[n0], frame_widths[n1])
                            bays_iter.append((f"GL{n0}-GL{n1}", int(w_b // s_note) + 1, round(abs(p1 - p0) * u_m, 3), 0.0))
                    if not bays_iter:
                        bays_iter = list(runs["bays"])
                for bay_lbl, qty, avg_l, _ in bays_iter:
                    all_mto_rows.append(
                        {
                            "drawing_ref": disp,
                            "member_mark": "Purlin",
                            "profile": prof,
                            "grade": "S355",
                            "qty": qty,
                            "length_m": round(avg_l + lap_m, 3),
                            "remarks": f"{bay_lbl}: {qty} purlin lines (drawn @ ~{runs['spacing_m']}m"
                            + (f"; plan shows only every {k_fill}nd line - qty = frame width / note '@ {m_sp.group(1)} mm max spacing' + 1 - CHECK" if k_fill > 1 else "")
                            + "); on top of rafters, c/c frames, end bays to line end"
                            + (f" +{lap_m}m lap" if lap_m > 0 else ""),
                            "at": {"sheet": lay, "on": "roof", "segs": runs["drawn"].get(bay_lbl, [])},
                        }
                    )
                geo_purlin_done.add(prof)
                notes.append(f"{disp}: purlins counted from drawn lines - {runs['lines']} lines x bays = {runs['pieces']} pieces.")
                roof_txt = " | ".join(t for _, _, t in rvp["texts"]).upper()
                # Purlin cleats: one per purlin per frame it sits on (house rule, docs/RULES.md)
                if re.search(r"PURLIN\s+(?:CONN|CLEAT)", roof_txt):
                    m_thk = re.search(r"(\d{1,2})\s*MM\.?\s*THK\.?\s*CLEAT|CLEAT[^|]{0,20}?(\d{1,2})\s*MM", roof_txt)
                    thk = int(m_thk.group(1) or m_thk.group(2)) if m_thk else 8
                    cw, cl = assump.get("purlin_cleat_mm") or (150, 250)
                    all_mto_rows.append(
                        {
                            "drawing_ref": disp,
                            "member_mark": "Cleat Plate",
                            "profile": f"PL {thk}x{int(cw)}",
                            "grade": "S275",
                            "qty": runs["cleats"],
                            "length_m": round(float(cl) / 1000.0, 3),
                            "remarks": f"Purlin cleat {thk} mm ({'from detail' if m_thk else 'thk ASSUMED'}): {runs['lines']} purlin lines x frames = {runs['cleats']}; size {int(cw)}x{int(cl)} ASSUMED (detail has no dims) - CHECK",
                            "at": {"on": "purlin cleat"},
                        }
                    )
                # Sag rods: user rule - one sag-rod line per bay (mid-span) unless drawn; one rod per
                # purlin gap, length = gap + 0.10 m for nuts / threads
                sag_profs = [c for (c, r) in roof_counts if r == "Sag Rod"]
                if sag_profs or re.search(r"SAG\s*RO[DG]", roof_txt):
                    sag_prof = sag_profs[0] if sag_profs else "12mm Dia"
                    n_lines = int(assump.get("sag_rod_lines_per_bay", 1) or 1)
                    by_len: Counter[float] = Counter()
                    if k_fill > 1 and bays_iter:
                        # plan shows only some purlins: one rod per noted spacing gap in every bay
                        for _, q_b, _, _ in bays_iter:
                            by_len[round(s_note + 0.10, 2)] += max(0, q_b - 1) * n_lines
                    else:
                        for gp in runs["gaps_m"]:
                            by_len[round(gp + 0.10, 2)] += runs["n_bays"] * n_lines
                    for ln, q in sorted(by_len.items()):
                        all_mto_rows.append(
                            {
                                "drawing_ref": disp,
                                "member_mark": "Sag Rod",
                                "profile": sag_prof,
                                "grade": "S275",
                                "qty": q,
                                "length_m": ln,
                                "remarks": f"Sag rod per purlin gap: {runs['n_bays']} bays x {n_lines} line(s)/bay (mid-span ASSUMED - not drawn), gap + 0.10 m",
                            }
                        )
                    geo_purlin_done.add(sag_prof)
        # X-bracing rods drawn as diagonals between grid points
        brace_profs = [c for (c, r) in roof_counts if r == "Bracing Rod"]
        if brace_profs:
            from engine.grid_geometry import count_bracing_diagonals, detect_grids

            grids_b = detect_grids(rvp)
            br = count_bracing_diagonals(rvp, grids_b, [*rvp.get("long_segs", []), *rvp["struct_segs"]]) if grids_b else None
            if br and br["rods"] > 0:
                bprof = max(brace_profs, key=lambda c: roof_counts[(c, "Bracing Rod")])
                # "2 x 20 mm DOUBLE ROD": two rods on every drawn diagonal
                rod_mult = 2 if re.search(r"DOUBLE\s+(?:BRACING\s+)?ROD|\b2\s*[xX]\s*\d{2}\s*MM", " | ".join(t for _, _, t in rvp["texts"]).upper()) else 1
                for bay_lbl, lens in br["bays"].items():
                    all_mto_rows.append(
                        {
                            "drawing_ref": disp,
                            "member_mark": "Bracing Rod",
                            "profile": bprof,
                            "grade": "S275",
                            "qty": len(lens) * rod_mult,
                            "length_m": round(statistics.mean(lens), 3),
                            "remarks": f"{bay_lbl}: {len(lens)} X-bracing diagonals drawn on plan" + (" x 2 (double rod)" if rod_mult == 2 else "") + ", work point to work point",
                            "at": {"sheet": lay, "on": "roof", "segs": br["drawn"][bay_lbl] * rod_mult},
                        }
                    )
                geo_purlin_done.add(bprof)
                notes.append(f"{disp}: {br['rods']} bracing rods counted from drawn diagonals ({br['dropped']} longer/shorter diagonals ignored).")
            else:
                notes.append(f"{disp}: purlin lines could not be traced on the plan - purlin qty is from labels only; check.")

        for (canon, role), cnt in roof_counts.items():
            if role in ("Purlin", "Sag Rod", "Bracing Rod") and canon in geo_purlin_done:
                continue
            lens = roof_lens.get((canon, role), [])
            base_l = round(statistics.mean(lens), 3) if lens else (1.45 if role == "Sag Rod" else 7.2)
            if role == "Purlin" and lap_m > 0:
                base_l = round(base_l + lap_m, 3)
            rem = f"Roof plan callouts={cnt}"
            if role == "Purlin":
                rem = f"Typ. purlin callout (x{cnt} labels; verify full bay runs" + (f" +{lap_m}m lap" if lap_m > 0 else "") + ")"
            elif role == "Sag Rod":
                rem = f"Typ. sag rod callout (inter-purlin length ~{base_l}m; multiply by bays/lines)"
            all_mto_rows.append(
                {
                    "drawing_ref": disp,
                    "member_mark": role,
                    "profile": canon,
                    "grade": "S355",
                    "qty": cnt,
                    "length_m": base_l,
                    "remarks": rem,
                    **({"at": {"sheet": lay, "on": "strut"}} if role == "Strut" else {}),
                }
            )

    workflow_steps.append(
        {
            "step": "5. Mezzanine, Roof & Net Deck",
            "status": "done",
            "detail": f"Scanned {len(mezz_vps)} Mezzanine + {len(roof_vps)} Roof sheets; computed framing/bracing/purlin groups and {len(all_deck_rows)} Deck area(s).",
        }
    )

    # Step 6: Staircases & Connection Details
    stair_vps = [v for v in vp_contexts if v["role"] == "STAIRCASE"]
    det_vps = [v for v in vp_contexts if v["role"] == "DETAIL"]

    stair_items_added = 0
    for svp in stair_vps:
        u_m = svp["unit_to_m"]
        disp = svp["display_title"]
        stair_mult = _extract_stair_multiplier(svp["texts"])
        if stair_mult == 1:
            # No "STAIRCASE 2 - SAME AS STAIRCASE 1" note: count stair-post groups (ST4 / ST5)
            # on the anchor bolt layout - each separate group is one staircase.
            for avp in anchor_vps:
                pts = [
                    (x, y) for x, y, t in avp["texts"]
                    if t.strip().upper() in ("ST4", "ST5") and not _in_box(x, y, schedules["sched_boxes"], avp["layout"])
                ]
                groups_st: list[list[tuple[float, float]]] = []
                for pnt in pts:
                    for g in groups_st:
                        if any(math.hypot(pnt[0] - q[0], pnt[1] - q[1]) * avp["unit_to_m"] <= 8.0 for q in g):
                            g.append(pnt)
                            break
                    else:
                        groups_st.append([pnt])
                real = [g for g in groups_st if len(g) >= 2]  # a lone label is the schedule / legend
                if len(real) > stair_mult:
                    stair_mult = len(real)
                    notes.append(f"{svp['display_title']}: {len(real)} staircases found from stair-post groups on the anchor bolt layout - stair items x{len(real)}.")
        max_d = max(4.0 / max(u_m, 1e-4), 0.10 * min(svp["vw"], svp["vh"]))
        # Count step numbers (01..22)
        step_nums = {int(t[2].strip()) for t in svp["texts"] if re.match(r"^(?:0?[1-9]|[1-4]\d)$", t[2].strip())}
        tread_cnt = len(step_nums) if 8 <= len(step_nums) <= 45 else 0
        st_counts: Counter[tuple[str, str]] = Counter()
        st_lens: dict[tuple[str, str], list[float]] = defaultdict(list)

        for tx, ty, raw in svp["texts"]:
            near_ctx = " ".join(
                t[2] for t in svp["texts"] if abs(t[0] - tx) <= 1.2 / max(u_m, 1e-4) and abs(t[1] - ty) <= 0.8 / max(u_m, 1e-4)
            )
            for _, canon, rec in _extract_profile_tokens(raw, db_records, sheet_role="STAIRCASE"):
                if not rec:
                    continue
                role = _infer_member_role(canon, f"{raw} {near_ctx}", "STAIRCASE")
                if role == "Column" and canon in anchor_cols_seen:
                    continue
                if role == "Tread Clip" and tread_cnt > 0:
                    # 2 tread clips per tread (left/right stringers)
                    st_counts[(canon, role)] = max(st_counts[(canon, role)], tread_cnt * 2)
                    st_lens[(canon, role)].append(0.25)
                    continue
                if rec.get("default_length_m"):
                    st_counts[(canon, role)] += 1
                    st_lens[(canon, role)].append(float(rec["default_length_m"]))
                    continue
                best_d, best_l = float("inf"), None
                for sx1, sy1, sx2, sy2, l_raw, _ in svp["struct_segs"]:
                    lm = l_raw * u_m
                    if not (0.4 <= lm <= 10.0):
                        continue
                    d = _pt_to_seg_dist(tx, ty, sx1, sy1, sx2, sy2)
                    if d < best_d:
                        best_d, best_l = d, lm
                if best_l is not None and best_d <= max_d:
                    st_lens[(canon, role)].append(round(best_l, 3))
                st_counts[(canon, role)] += 1

        # Tread plates: one bent plate per numbered step (developed width ASSUMED, user rule)
        st_txt = " | ".join(t[2] for t in svp["texts"]).upper()
        m_tr = re.search(r"(\d{1,2}(?:\.\d)?)\s*MM\.?\s*THK\.?\s*(?:BENT|CHEQ|CHEC|TREAD)", st_txt)
        if tread_cnt > 0 and m_tr and not any(r == "Tread Plate" for (_, r) in st_counts):
            t_thk = float(m_tr.group(1))
            dev_w = float(assump.get("tread_dev_width_mm", 350) or 350)
            tr_pts = [(x, y) for x, y, t in svp["texts"] if re.search(r"\bTREAD\b(?!\s*CLIP)", t, re.I)]
            tr_len = assump.get("tread_length_m")
            if not tr_len:
                cands_l = []
                for tx2, ty2 in tr_pts:
                    for sx1, sy1, sx2, sy2, l_raw, _ in svp["struct_segs"]:
                        lm = l_raw * u_m
                        if 0.8 <= lm <= 2.5 and abs(sy1 - sy2) <= 0.05 * l_raw:
                            cands_l.append((_pt_to_seg_dist(tx2, ty2, sx1, sy1, sx2, sy2), lm))
                tr_len = round(min(cands_l)[1], 3) if cands_l else 1.0
            tprof = f"PL {t_thk:g}x{int(dev_w)}"
            st_counts[(tprof, "Tread Plate")] = tread_cnt
            st_lens[(tprof, "Tread Plate")] = [float(tr_len)]
        for (canon, role), cnt in st_counts.items():
            lens = st_lens.get((canon, role), [])
            avg_l = round(statistics.mean(lens), 3) if lens else 2.0
            all_mto_rows.append(
                {
                    "drawing_ref": disp,
                    "member_mark": role,
                    "profile": canon,
                    "grade": "S275" if role in ("Tread Clip", "Cleat Angle", "Base Plate", "Tread Plate") else "S355",
                    "qty": cnt * stair_mult,
                    "length_m": avg_l,
                    "remarks": f"{stair_mult} stair unit(s) x {cnt}" + (f" ({tread_cnt} numbered steps)" if role == "Tread Clip" else ""),
                    "at": {"on": "stair", "units": stair_mult},
                }
            )
            stair_items_added += 1

    det_items_added = 0
    joints, sites, joint_src = _count_detail_joints(vp_contexts)
    per_joint = dict(DEFAULT_PER_JOINT)
    per_joint.update(assump.get("per_joint_qty") or {})
    for dvp in det_vps:
        disp = dvp["display_title"]
        u_m = dvp["unit_to_m"]
        titles = [
            (x, y, m.group(1).upper(), t)
            for x, y, t in dvp["texts"]
            for m in [_DETAIL_TITLE_RE.match(t.strip())]
            if m and not re.search(r"BASE\s+PLATE", t, re.I)
        ]
        det_counts: Counter[tuple[str, str, str]] = Counter()
        det_lens: dict[tuple[str, str, str], float] = {}
        det_rem: dict[tuple[str, str, str], str] = {}
        for tx, ty, raw in dvp["texts"]:
            # what the label says, plus the line just under it ("1250X320X16 Column Stiffener" / "WEB DOUBLER PLATE")
            below_txt = " ".join(t for x, y, t in dvp["texts"] if 0 < (ty - y) * u_m <= 0.9 and abs(x - tx) * u_m <= 2.5)
            for _, canon, rec in _extract_profile_tokens(raw, db_records, sheet_role="DETAIL"):
                if not rec:
                    continue
                # On Detail sheets, skip primary hot-rolled profiles already in Plans/Elevations — keep Plates, Angles, Haunches!
                is_plate_or_angle = rec.get("category") in ("Plates", "Built-up") or canon.upper().startswith(("L ", "1/2 "))
                if not is_plate_or_angle:
                    continue
                ctx_txt = f"{raw} {below_txt}"
                if not canon.upper().startswith("1/2 "):
                    # a plate's role never comes from a neighbouring haunch note
                    ctx_txt = re.sub(r"HAUNCH[^|]*", " ", ctx_txt, flags=re.I)
                role = _infer_member_role(canon, ctx_txt, "DETAIL")
                if role == "Stiffener" and re.search(r"COLUMN\s+STIFF", ctx_txt, re.I):
                    role = "Column Stiffener"
                if role in ("Stiffener", "Column Stiffener") and "DOUBLER" in ctx_txt.upper():
                    role = "Doubler Plate"
                letter = ""
                if titles:
                    t_hit = _title_below(titles, tx, ty, 0.25 * dvp["vw"])
                    letter = t_hit[2] if t_hit else ""
                # "2 NOS" / "(4)" next to the plate label; never a bolt count ("6 NO.S M-20 ... BOLTS")
                m_qty = re.search(r"\b(\d{1,2})\s*(?:NOS?\.?|NO\.S|PCS)(?!\s*(?:OF\s*)?M\s*-?\s*\d)(?![^|]{0,20}BOLT)\b|\((\d{1,2})\)(?!\s*M\s*-?\d)", raw, re.I)
                mult = 2 if "DOUBLE" in raw.upper() else 1
                key = (letter, canon, role)
                if letter and joints.get(letter):
                    n_j = sites[letter] if role in COLUMN_ITEMS else joints[letter]
                    each = int(m_qty.group(1) or m_qty.group(2)) if m_qty else per_joint.get(role, 1)
                    # one label per detail drawing; the same plate labelled twice in one detail is one item
                    det_counts[key] = max(det_counts[key], n_j * each * mult)
                    basis = "sites (one per column)" if role in COLUMN_ITEMS else "joints"
                    det_rem[key] = (
                        f"Det. {letter}: {n_j} {basis} from callouts ({'; '.join(joint_src.get(letter, [])[:4])}) x {each * mult} per joint"
                        + ("" if m_qty else " (default - CHECK)")
                    )
                else:
                    det_counts[key] += mult
                    det_rem[key] = "Detail callout qty (no joint callouts found for this detail - multiply by joints)"
                if rec.get("default_length_m"):
                    det_lens[key] = float(rec["default_length_m"])
        # Include multi-line haunches on detail sheet too if not already added in Elevations
        for hp in schedules["haunch_profiles"].get(dvp["layout"], []):
            if not any(r["profile"] == hp for r in all_mto_rows):
                det_counts[("", hp, "Haunch")] += 1
                det_lens[("", hp, "Haunch")] = 1.05
                det_rem[("", hp, "Haunch")] = "Haunch from detail callout - check joints"
        for (letter, canon, role), cnt in det_counts.items():
            all_mto_rows.append(
                {
                    "drawing_ref": disp,
                    "member_mark": role,
                    "profile": canon,
                    "grade": "S275" if role.endswith(("Plate", "Angle", "Stiffener")) else "S355",
                    "qty": cnt,
                    "length_m": round(det_lens.get((letter, canon, role), 0.45), 3),
                    "remarks": det_rem.get((letter, canon, role), ""),
                    "at": {"on": "joint", "detail": letter},
                }
            )
            det_items_added += 1

    workflow_steps.append(
        {
            "step": "6. Staircases & Connection Details",
            "status": "done",
            "detail": f"Processed {len(stair_vps)} Staircase sheet(s) ({stair_items_added} items) & {len(det_vps)} Detail sheet(s) ({det_items_added} plate/angle/haunch groups).",
        }
    )

    # Sort cleanly by layout order + TYPE_ORDER (see docs/RULES.md, Output)
    def _sort_key(row: dict[str, Any]) -> tuple[int, int, str]:
        m_lay = re.search(r"\((\d+)\)", row["drawing_ref"])
        lay_num = int(m_lay.group(1)) if m_lay else 0
        rname = row.get("member_mark", "Steel Member")
        r_idx = ROLE_ORDER.index(rname) if rname in ROLE_ORDER else len(ROLE_ORDER)
        return (lay_num, r_idx, row["profile"])

    all_mto_rows.sort(key=_sort_key)

    workflow_steps.append(
        {
            "step": "7. Cross-Check Verification",
            "status": "done",
            "detail": f"Built {len(all_mto_rows)} structured MTO rows, {len(all_deck_rows)} Deck row(s), and {len(all_ab_rows)} Anchor Bolt group(s) with {len(discrepancies)} audit flag(s).",
        }
    )

    if discrepancies:
        notes.extend(discrepancies)
    notes.append("Review typified roof/bracing/connection-detail joint multipliers below before downloading final Excel.")

    return {
        "steel_rows": all_mto_rows,
        "deck_rows": all_deck_rows,
        "ab_rows": all_ab_rows,
        "file_reports": file_reports,
        "notes": notes,
        "workflow_steps": workflow_steps,
        "discrepancies": discrepancies,
        "assumptions": assump,
        "column_lines": column_lines,  # taken off again by _extract_cad_takeoff_workflow (3D view)
    }



def _extract_cad_takeoff_workflow(
    files: list[tuple[str, bytes]],
    db_records: dict[str, dict[str, Any]],
    assumptions: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Execute the full 7-step engineering take-off workflow on DXF files (PaperSpace viewports)
    and/or vector/SHX PDF pages (one sheet context per page, scale auto-calibrated, OCR when
    the text is stroked). All sheets of one upload are processed together so a schedule on
    one sheet can decode marks on another. Returns None when the set has no rich sheets
    (anchor plan / elevation / mezzanine / roof / staircase) or fewer than 3 sheets; the
    caller then uses the simpler tag-counting fallback.
    """
    assump = dict(default_assumptions())
    if assumptions:
        assump.update(assumptions)

    from engine.pdf_contexts import build_pdf_contexts

    vp_contexts: list[dict[str, Any]] = []
    excluded_names: list[str] = []
    file_reports: list[dict[str, Any]] = []
    notes: list[str] = []
    for fname, fbytes in files:
        lower = fname.lower()
        if lower.endswith(".dxf"):
            built = _build_dxf_contexts(fname, fbytes)
            if built is None:
                return None
        elif lower.endswith(".pdf"):
            built = build_pdf_contexts(fname, fbytes, notes)
        else:
            continue
        ctxs, excl, report = built
        vp_contexts.extend(ctxs)
        excluded_names.extend(excl)
        file_reports.append(report)

    # Fallback to parsers.py if simple drawing set without rich schedules/elevations
    has_rich = any(v["role"] in ("ANCHOR_PLAN", "ELEVATION", "MEZZANINE", "ROOF", "STAIRCASE") for v in vp_contexts)
    if not has_rich or len(vp_contexts) < 3:
        return None
    out = _run_workflow_on_contexts(vp_contexts, excluded_names, db_records, assump, file_reports, notes)
    from engine.positions import locate_members

    out["model"] = locate_members(out["steel_rows"], vp_contexts, db_records, out.pop("column_lines"))  # also takes the raw "at" data off the rows
    return out
