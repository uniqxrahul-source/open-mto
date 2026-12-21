"""Parametric section property calculators for steel sections outside fixed catalog tables."""

from __future__ import annotations

import math
import re
from typing import Any


STEEL_DENSITY_KG_PER_M3 = 7850.0


def _fmt_num(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{val:g}"


def normalize_cad_symbols(text: str) -> str:
    """Normalize CAD font control codes and Unicode diameter/multiplication symbols."""
    s = str(text or "")
    s = re.sub(r"%%c", "Ø", s, flags=re.IGNORECASE)
    s = re.sub(r"%%[uo]", "", s, flags=re.IGNORECASE)
    s = s.replace("∅", "Ø")
    s = re.sub(r"[Φφɸ]\s*(?=\d)", "Ø", s)
    return s


# Z/C purlin shorthand "Z <depth>/<thk>" -> (flange, lip) as used in the user's own MTO sheets.
# House defaults (docs/RULES.md): 202 -> Z 202x65x20x2.0; 250 -> Z 250x75x2.5 (lips not added).
# Any other depth: 75 mm flanges, no lip, flagged ASSUMED.
USER_ZC_SECTIONS: dict[int, tuple[float, float]] = {202: (65.0, 20.0), 250: (75.0, 0.0)}


def resolve_parametric_profile(
    prof: str,
    db_records: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """
    Compute dimensions and unit weight (kg/m) for non-catalog designations:
    - Cold-formed Z / C purlins & girts: Z 200x60x20x1.5, Z 250/2.5, C 200/2.0
    - Flat / Custom Plates: PL 20x160, PL 150x150x16, 353x353x20mm
    - Round Diameter Rods: 16mm Dia, 20mm Dia, Ø12mm, DIA 20, RD 20mm (capped <= 100mm)
    - Bent U-Brackets / Channels: U230 500x350x300x15, 500x450x350x15
    - Split Structural Tees: 1/2 UC 203x203x86
    - Welded & Tapered Built-Up I-sections: BU 600x250x8x12, BU W250/650x14 - F300x25
    - Hollow Sections: SHS HxWxT, RHS HxWxT, CHS ODxT
    """
    p_raw = normalize_cad_symbols(str(prof or "").strip())
    if not p_raw:
        return None
    p = re.sub(r"\s+", " ", p_raw.upper()).replace("×", "X").replace("*", "X")

    # Block civil non-steel reinforcement/pile/concrete-grade callouts
    if any(kw in p for kw in ("PILE", "BORED", "SHAFT", "DRILLED", "MANHOLE", "RCC", "REBAR", "FOOTING", "CONCRETE")):
        return None
    if re.match(r"^C\s*\d{1,2}\s*[/X]\s*\d{2}$", p):
        return None

    # 1. Cold-formed Z or C section: Z 200x60x20x1.5 or Z 200x60x2 (require h >= 75mm, thk <= 10mm)
    m_zc = re.match(
        r"^([ZC])\s*-?\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)(?:\s*X\s*(\d+(?:\.\d+)?))?\s*(?:MM)?$",
        p,
    )
    if m_zc:
        h = float(m_zc.group(2))
        b = float(m_zc.group(3))
        if m_zc.group(5) is not None:
            lip = float(m_zc.group(4))
            thk = float(m_zc.group(5))
            girth_mm = h + (2.0 * b) + (2.0 * lip)
        else:
            thk = float(m_zc.group(4))
            girth_mm = h + (2.0 * b)
        if h >= 75.0 and b >= 20.0 and 0.5 <= thk <= 10.0:
            unit_wt = (girth_mm / 1000.0) * thk * 7.85
            fml = (
                f"=({_fmt_num(h)}+2*{_fmt_num(b)}+2*{_fmt_num(float(m_zc.group(4)))})*{_fmt_num(thk)}*7.85/1000"
                if m_zc.group(5) is not None
                else f"=({_fmt_num(h)}+2*{_fmt_num(b)})*{_fmt_num(thk)}*7.85/1000"
            )
            return {
                "profile": p_raw.strip(),
                "H_mm": h,
                "W_mm": b,
                "unit_wt": round(unit_wt, 6),
                "unit_wt_formula": fml,
                "sa_per_m": round((girth_mm / 1000.0) * 2.0, 6),
                "category": "Cold formed",
                "sub_sort": 8.0,
                "atype": "CF_STRIP",
                "is_parametric": True,
            }
        return None

    # 1a. Cold-formed slash shorthand: "Z 250/2.5", "Z PURLINS 250/2.5", "C 200/2.0"
    m_zc_slash = re.match(
        r"^([ZC])\s*(?:PURLINS?|GIRTS?|EAVE\s*BEAMS?)?\s*-?\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*(?:MM)?$",
        p,
    )
    if m_zc_slash:
        kind = m_zc_slash.group(1)
        h = float(m_zc_slash.group(2))
        thk = float(m_zc_slash.group(3))
        if h >= 75.0 and 0.5 <= thk <= 8.0:
            # User's own sections (see USER_ZC_SECTIONS); else 75 mm flanges, no lip.
            b, lip = USER_ZC_SECTIONS.get(int(round(h)), (75.0, 0.0))
            girth_mm = h + (2.0 * b) + (2.0 * lip)
            unit_wt = (girth_mm / 1000.0) * thk * 7.85
            h_lbl = _fmt_num(h)
            t_lbl = f"{thk:.1f}" if float(thk).is_integer() else _fmt_num(thk)  # "2.0", as written on drawings
            b_lbl, lip_lbl = _fmt_num(b), _fmt_num(lip)
            return {
                "profile": f"{kind} {h_lbl}x{b_lbl}x{lip_lbl}x{t_lbl}" if lip else f"{kind} {h_lbl}x{b_lbl}x{t_lbl}",
                "H_mm": h,
                "W_mm": b,
                "unit_wt": round(unit_wt, 6),
                "unit_wt_formula": f"=({h_lbl}+2*{b_lbl}+2*{lip_lbl})*{t_lbl}*7.85/1000" if lip else f"=({h_lbl}+2*{b_lbl})*{t_lbl}*7.85/1000",
                "sa_per_m": round((girth_mm / 1000.0) * 2.0, 6),
                "category": "Cold formed",
                "sub_sort": 8.0,
                "atype": "CF_STRIP",
                "is_parametric": True,
                "remark": (f"User section {h_lbl}x{b_lbl}" + (f"x{lip_lbl}" if lip else "") + f" from '{p_raw.strip()}'") if int(round(h)) in USER_ZC_SECTIONS else f"75mm flanges, no lip ASSUMED from '{p_raw.strip()}'",
            }
        return None

    # 2. Diameter Round Rod (guard > 100mm)
    m_dia = re.match(
        r"^(?:(\d+(?:\.\d+)?)\s*MM?\s*DIA|(?:DIA|RD|ROD\s*:?\s*Ø|Ø)\s*(\d+(?:\.\d+)?)\s*(?:MM?)?(?:\s*(?:DIA|SAG\s*RO[DG]|ROD))?)$",
        p,
    )
    if m_dia:
        d = float(m_dia.group(1) or m_dia.group(2))
        if d <= 0 or d > 100.0:
            return None
        unit_wt = (d * d) / 162.0
        return {
            "profile": f"{_fmt_num(d)}mm Dia",
            "H_mm": d,
            "W_mm": 0.0,
            "unit_wt": round(unit_wt, 6),
            "unit_wt_formula": f"=PI()/4*{_fmt_num(d)}^2*7.85/1000",
            "sa_per_m": round((math.pi * d) / 1000.0, 6),
            "category": "Sag Rods" if d <= 16.0 else ("Light" if unit_wt <= 15 else "Medium"),
            "sub_sort": 5.0,
            "atype": "CIRC",
            "is_parametric": True,
        }

    # 3. Plate: PL Thk x W or MS Thk x W
    m_pl2 = re.match(r"^(?:PL|MS)\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*(?:MM)?$", p)
    if m_pl2:
        thk = float(m_pl2.group(1))
        width = float(m_pl2.group(2))
        if thk < 3.0 or width < thk:
            return None
        unit_wt = (thk * width * 7.85) / 1000.0
        return {
            "profile": f"PL {_fmt_num(thk)}x{_fmt_num(width)}",
            "H_mm": thk,
            "W_mm": width,
            "unit_wt": round(unit_wt, 6),
            "unit_wt_formula": f"={_fmt_num(thk)}*{_fmt_num(width)}*7.85/1000",
            "sa_per_m": round((2.0 * width) / 1000.0, 6),
            "category": "Plates",
            "sub_sort": 6.0,
            "atype": "PLATE_FACE",
            "is_parametric": True,
        }

    # 3a. Plate 3D: LxWxThk, WxThkxL (connection notes), PL/MS ThkxWxL
    m_pl3 = re.match(r"^((?:PL|MS)\s*)?(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*(?:MM)?$", p)
    if m_pl3:
        has_pfx = bool(m_pl3.group(1))
        pfx_u = (m_pl3.group(1) or "").strip().upper()
        v1, v2, v3 = float(m_pl3.group(2)), float(m_pl3.group(3)), float(m_pl3.group(4))
        if pfx_u == "PL" and v1 <= 80.0 and v1 < v3 and v2 >= v1:
            thk, dim_b, dim_a = v1, v2, v3
        elif v2 <= 65.0 and v1 >= 45.0 and v3 >= 45.0 and v2 < min(v1, v3):
            # Middle-thickness notation: 200x20x460 (W x Thk x L), 140x12x275, 70x16x110
            dim_b, thk, dim_a = v1, v2, v3
        else:
            dim_a, dim_b, thk = v1, v2, v3

        # Unprefixed equal small shapes like "80x80x8" check Angle catalog first
        if not has_pfx and dim_a == dim_b and dim_a < 100.0 and db_records:
            from engine.catalog import profile_lookup_candidates

            ang_str = f"L {_fmt_num(dim_a)}X{_fmt_num(dim_b)}X{_fmt_num(thk)}"
            for cand in profile_lookup_candidates(ang_str):
                if cand in db_records:
                    ang_rec = dict(db_records[cand])
                    ang_rec["profile"] = p_raw.strip()
                    ang_rec["sub_sort"] = 3.0
                    return ang_rec

        # Plates thinner than 3 mm are OCR-clipped section text ('610x229x1'), never real plates
        if 3.0 <= thk <= 80.0 and dim_a >= max(thk, 30.0) and dim_b >= max(thk, 25.0):
            unit_wt = (thk * dim_b * 7.85) / 1000.0
            return {
                "profile": f"PL {_fmt_num(thk)}x{_fmt_num(dim_b)}",
                "H_mm": thk,
                "W_mm": dim_b,
                "default_length_m": round(dim_a / 1000.0, 4),
                "unit_wt": round(unit_wt, 6),
                "unit_wt_formula": f"={_fmt_num(thk)}*{_fmt_num(dim_b)}*7.85/1000",
                "sa_per_m": round((2.0 * dim_b) / 1000.0, 6),
                "category": "Plates",
                "sub_sort": 6.0,
                "atype": "PLATE_FACE",
                "is_parametric": True,
            }

    # 3b. Bent U-Bracket
    m_ubrk = re.match(
        r"^(?:U\s*(\d+(?:\.\d+)?)\s+)?(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*(?:MM)?$",
        p,
    )
    if m_ubrk:
        u_num = float(m_ubrk.group(1)) if m_ubrk.group(1) else None
        d1, d2, d3, thk = float(m_ubrk.group(2)), float(m_ubrk.group(3)), float(m_ubrk.group(4)), float(m_ubrk.group(5))
        if min(d1, d2, d3) >= 50.0 and 3.0 <= thk <= 50.0:
            if u_num is not None and u_num > max(d2, d3):
                len_mm = d3 if d1 > d2 else d1
                girth_mm = u_num + (2.0 * d2)
            elif u_num is not None:
                len_mm = d1
                girth_mm = min(d2, d3) + (2.0 * max(d2, d3))
            else:
                len_mm = d1
                girth_mm = d2 + (2.0 * d3)
            unit_wt = (girth_mm / 1000.0) * thk * 7.85
            return {
                "profile": p_raw.strip(),
                "H_mm": d1,
                "W_mm": d2,
                "default_length_m": round(len_mm / 1000.0, 4),
                "unit_wt": round(unit_wt, 6),
                "sa_per_m": round((girth_mm / 1000.0) * 2.0, 6),
                "category": "Built-up",
                "sub_sort": 7.0,
                "atype": "CF_STRIP",
                "is_parametric": True,
            }

    # 4. Split Structural Tee: "1/2 UC 203x203x86"
    m_half = re.match(r"^1/2\s+(.+)$", p)
    if m_half and db_records:
        from engine.catalog import profile_lookup_candidates

        for cand in profile_lookup_candidates(m_half.group(1)):
            if cand in db_records:
                base_rec = db_records[cand]
                h_tee = float(base_rec.get("H_mm", 0.0) or 0.0) / 2.0
                w_tee = float(base_rec.get("W_mm", 0.0) or 0.0)
                uwt_tee = float(base_rec.get("unit_wt", 0.0) or 0.0) / 2.0
                return {
                    "profile": p_raw.strip(),
                    "H_mm": round(h_tee, 2),
                    "W_mm": round(w_tee, 2),
                    "unit_wt": round(uwt_tee, 6),
                    "sa_per_m": round(((2.0 * h_tee) + (2.0 * w_tee)) / 1000.0, 6),
                    "category": "Built-up",
                    "sub_sort": 7.0,
                    "atype": "BOX",
                    "is_parametric": True,
                }

    # 5. Built-up Welded I-section: "BU 600x250x8x12"
    m_bu = re.match(
        r"^(?:BU|I)\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)$",
        p,
    )
    if m_bu:
        h, w, d3, d4 = float(m_bu.group(1)), float(m_bu.group(2)), float(m_bu.group(3)), float(m_bu.group(4))
        if min(d3, d4) <= 60.0 and h > 2.0 * max(d3, d4):
            tw, tf = min(d3, d4), max(d3, d4)
            hw = h - 2.0 * tf
            area_mm2 = (2.0 * w * tf) + (hw * tw)
            unit_wt = (area_mm2 * 7.85) / 1000.0
            perim_mm = (2.0 * h) + (4.0 * w) - (2.0 * tw)
            return {
                "profile": p_raw.strip(),
                "H_mm": h,
                "W_mm": w,
                "unit_wt": round(unit_wt, 6),
                "sa_per_m": round(perim_mm / 1000.0, 6),
                "category": "Built-up",
                "sub_sort": 7.0,
                "atype": "I",
                "is_parametric": True,
            }

    # 5a. Tapered Built-Up Web/Flange notation: "BU W250/650x14 - F300x25"
    m_bu_tap = re.match(
        r"^BU\s*W\s*(\d+(?:\.\d+)?)(?:\s*[/\-]\s*(\d+(?:\.\d+)?))?\s*X\s*(\d+(?:\.\d+)?)\s*(?:-|/|X)?\s*F\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)$",
        p,
    )
    if m_bu_tap:
        w1 = float(m_bu_tap.group(1))
        w2 = float(m_bu_tap.group(2)) if m_bu_tap.group(2) else w1
        tw, bf, tf = float(m_bu_tap.group(3)), float(m_bu_tap.group(4)), float(m_bu_tap.group(5))
        if tw <= 60.0 and tf <= 80.0 and w1 > 0 and bf > 0:
            avg_h = (w1 + w2) / 2.0
            area_mm2 = (avg_h * tw) + (2.0 * bf * tf)
            unit_wt = (area_mm2 * 7.85) / 1000.0
            perim_mm = (2.0 * avg_h) + (4.0 * bf) - (2.0 * tw)
            return {
                "profile": p_raw.strip(),
                "H_mm": round(avg_h, 2),
                "W_mm": bf,
                "unit_wt": round(unit_wt, 6),
                "sa_per_m": round(perim_mm / 1000.0, 6),
                "category": "Built-up",
                "sub_sort": 7.0,
                "atype": "I",
                "is_parametric": True,
            }

    # 5b. Parametric UB/UC with embedded mass: UB/UC/UKB/UKC HxWxWt
    m_ub = re.match(r"^(?:UKB|UKC|UB|UC)\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)$", p)
    if m_ub:
        h, w, wt = float(m_ub.group(1)), float(m_ub.group(2)), float(m_ub.group(3))
        # A real rolled I-section of this H x W can never weigh less than ~ H*W/7000 kg/m
        # (UC 203x203 -> >= 5.9; UB 127x76 -> >= 1.4), and never under 8 kg/m.
        # This blocks OCR-clipped weights like 'UC203X203X4' resolving to 4 kg/m.
        if db_records:
            from engine.catalog import repair_i_section_designation

            _, ib_status = repair_i_section_designation(p, db_records)
            if ib_status in ("ib_family", "ambiguous"):
                return None
        if h > 50 and w >= max(70.0, h * 0.18) and wt >= max(8.0, (h * w) / 7000.0):
            cat = "Light" if wt <= 15 else ("Medium" if wt <= 65 else ("Heavy" if wt <= 150 else "X-Heavy"))
            return {
                "profile": p_raw.strip().upper().replace("*", "X").replace("×", "X"),
                "H_mm": h,
                "W_mm": w,
                "unit_wt": round(wt, 6),
                "sa_per_m": round(((2.0 * h) + (4.0 * w)) / 1000.0, 6),
                "category": cat,
                "sub_sort": 1.0,
                "atype": "I",
                "is_parametric": True,
            }

    # 6. Hollow Sections: SHS / RHS / CHS / TUB
    m_shs = re.match(r"^(SHS|RHS|SHHF|SH|TUB)\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)(?:\s*X\s*(\d+(?:\.\d+)?))?\s*(?:MM)?$", p)
    if m_shs:
        kind = m_shs.group(1)
        h = float(m_shs.group(2))
        if m_shs.group(4) is not None:
            w, t = float(m_shs.group(3)), float(m_shs.group(4))
        elif kind in {"SHS", "SHHF", "SH", "TUB"}:
            w, t = h, float(m_shs.group(3))
        else:
            w, t = 0.0, 0.0
        if t > 0 and h > 2 * t and w > 2 * t:
            area_mm2 = 2.0 * (h + w) * t - 4.0 * (t * t)
            unit_wt = (area_mm2 * 7.85) / 1000.0
            out_kind = "SHS" if kind in {"SHHF", "SH", "TUB"} and h == w else ("RHS" if kind == "TUB" else kind)
            return {
                "profile": f"{out_kind} {_fmt_num(h)}x{_fmt_num(w)}x{_fmt_num(t)}",
                "H_mm": h,
                "W_mm": w,
                "unit_wt": round(unit_wt, 6),
                "unit_wt_formula": f"=(2*({_fmt_num(h)}+{_fmt_num(w)})-4*{_fmt_num(t)})*{_fmt_num(t)}*7.85/1000",
                "sa_per_m": round((2.0 * (h + w)) / 1000.0, 6),
                "category": "Light" if unit_wt <= 15 else ("Medium" if unit_wt <= 65 else "Heavy"),
                "sub_sort": 4.1,
                "atype": "BOX",
                "is_parametric": True,
            }

    m_chs = re.match(r"^CHS\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*(?:MM)?$", p)
    if m_chs:
        od, t = float(m_chs.group(1)), float(m_chs.group(2))
        if t > 0 and od > 2 * t:
            area_mm2 = math.pi * t * (od - t)
            unit_wt = (area_mm2 * 7.85) / 1000.0
            return {
                "profile": f"CHS {_fmt_num(od)}x{_fmt_num(t)}",
                "H_mm": od,
                "W_mm": 0.0,
                "unit_wt": round(unit_wt, 6),
                "unit_wt_formula": f"=PI()*({_fmt_num(od)}-{_fmt_num(t)})*{_fmt_num(t)}*7.85/1000",
                "sa_per_m": round((math.pi * od) / 1000.0, 6),
                "category": "Light" if unit_wt <= 15 else ("Medium" if unit_wt <= 65 else "Heavy"),
                "sub_sort": 4.1,
                "atype": "CIRC",
                "is_parametric": True,
            }

    # 7. Parametric Angle fallback: L-50x50x3, L 50x50x3, EA100x100x10 (with optional cut-length x 200)
    m_ang = re.match(
        r"^(?:L\s*-?|EA|UA)\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)(?:\s*X\s*(\d+(?:\.\d+)?))?\s*(?:MM)?$",
        p,
    )
    if m_ang:
        leg1, leg2, t = float(m_ang.group(1)), float(m_ang.group(2)), float(m_ang.group(3))
        cut_mm = float(m_ang.group(4)) if m_ang.group(4) else None
        if min(leg1, leg2) >= 20.0 and 1.5 <= t <= 35.0 and t < min(leg1, leg2) * 0.4:
            area_mm2 = t * (leg1 + leg2 - t)
            unit_wt = (area_mm2 * 7.85) / 1000.0
            perim_mm = 2.0 * (leg1 + leg2)
            rec_ang: dict[str, Any] = {
                "profile": f"L {_fmt_num(leg1)}x{_fmt_num(leg2)}x{_fmt_num(t)}",
                "H_mm": max(leg1, leg2),
                "W_mm": min(leg1, leg2),
                "unit_wt": round(unit_wt, 6),
                "unit_wt_formula": f"=({_fmt_num(leg1)}+{_fmt_num(leg2)}-{_fmt_num(t)})*{_fmt_num(t)}*7.85/1000",
                "sa_per_m": round(perim_mm / 1000.0, 6),
                "category": "Light" if unit_wt <= 15 else ("Medium" if unit_wt <= 65 else "Heavy"),
                "sub_sort": 3.0,
                "atype": "ANGLE",
                "is_parametric": True,
            }
            if cut_mm and cut_mm >= 30.0:
                rec_ang["default_length_m"] = round(cut_mm / 1000.0, 4)
            return rec_ang

    # 8. Parametric Channel fallback with embedded nominal kg/m: PFC / CH HxBxWt
    m_ch = re.match(r"^(?:PFC|CH)\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)$", p)
    if m_ch:
        h, b, wt = float(m_ch.group(1)), float(m_ch.group(2)), float(m_ch.group(3))
        if h >= 75.0 and b >= 35.0 and 4.0 <= wt <= 120.0:
            return {
                "profile": p_raw.strip().upper(),
                "H_mm": h,
                "W_mm": b,
                "unit_wt": round(wt, 6),
                "sa_per_m": round(((2.0 * h) + (4.0 * b)) / 1000.0, 6),
                "category": "Light" if wt <= 15 else ("Medium" if wt <= 65 else "Heavy"),
                "sub_sort": 2.0,
                "atype": "C",
                "is_parametric": True,
                "remark": f"Embedded nominal mass {wt} kg/m",
            }

    return None
