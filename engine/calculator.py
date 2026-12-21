"""Deterministic structural steel, metal deck, and anchor bolt calculation engine."""

from __future__ import annotations

import math
from typing import Any

from engine.catalog import classify_profile, lookup_profile


def safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        f = float(val)
        return default if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return default


def safe_int(val: Any, default: int = 0) -> int:
    return int(round(safe_float(val, float(default))))


def compute_steel_rows(
    raw_rows: list[dict[str, Any]],
    db_records: dict[str, dict[str, Any]],
    conn_plate_pct: float = 0.0,
) -> dict[str, Any]:
    """Compute per-member lengths, dimensions, surface areas, unit weights, and profile/category summaries."""
    computed: list[dict[str, Any]] = []
    by_profile: dict[str, dict[str, Any]] = {}
    by_category: dict[str, dict[str, Any]] = {}

    total_length_m = 0.0
    total_steel_kg = 0.0
    total_sa_sqm = 0.0

    for i, r in enumerate(raw_rows or [], 1):
        prof_in = str(r.get("profile", "") or "").strip()
        if not prof_in and safe_float(r.get("qty")) == 0 and safe_float(r.get("length_m")) == 0:
            continue

        rec = lookup_profile(db_records, prof_in)
        canon = rec.get("profile", prof_in) if rec else prof_in
        unit_wt = safe_float(r.get("unit_wt_override"), 0.0)
        if unit_wt <= 0.0:
            unit_wt = safe_float(rec.get("unit_wt"), 0.0) if rec else 0.0

        qty = safe_float(r.get("qty"), 0.0)
        length_m = safe_float(r.get("length_m"), 0.0)
        tlen = round(qty * length_m, 3)
        pc_wt = round(unit_wt * length_m, 3)
        tot_wt = round(pc_wt * qty, 2)

        h_mm = safe_float(rec.get("H_mm"), 0.0) if rec else 0.0
        w_mm = safe_float(rec.get("W_mm"), 0.0) if rec else 0.0
        cat_default, _, atype_default = classify_profile(canon, unit_wt)
        category = str(rec.get("category") or cat_default) if rec else cat_default
        atype = str(rec.get("atype") or atype_default) if rec else atype_default

        sa_per_m = safe_float(rec.get("sa_per_m"), 0.0) if rec else 0.0
        if sa_per_m <= 0.0 and (h_mm > 0 or w_mm > 0):
            if atype == "I":
                sa_per_m = ((2.0 * h_mm) + (4.0 * w_mm)) / 1000.0
            elif atype in ("CIRC",):
                sa_per_m = (math.pi * h_mm) / 1000.0
            elif atype == "PLATE_FACE":
                sa_per_m = (2.0 * w_mm) / 1000.0
            else:
                sa_per_m = ((2.0 * h_mm) + (2.0 * w_mm)) / 1000.0
        sa_per_m = round(sa_per_m, 6)
        pc_sa = round(sa_per_m * length_m, 3)
        tot_sa = round(pc_sa * qty, 2)

        total_length_m += tlen
        total_steel_kg += tot_wt
        total_sa_sqm += tot_sa

        item = {
            "sr_no": i,
            "drawing_ref": str(r.get("drawing_ref", "") or "").strip(),
            "member_mark": str(r.get("member_mark", "") or "").strip(),
            "profile": canon,
            "profile_input": prof_in,
            "category": category,
            "atype": atype,
            "grade": str(r.get("grade", "S355") or "S355").strip(),
            "qty": qty,
            "H_mm": round(h_mm, 2),
            "W_mm": round(w_mm, 2),
            "length_m": round(length_m, 3),
            "total_length_m": tlen,
            "unit_wt": round(unit_wt, 4),
            "unit_wt_formula": rec.get("unit_wt_formula") if rec else None,
            "piece_wt": pc_wt,
            "total_wt": tot_wt,
            "sa_per_m": sa_per_m,
            "surface_area_sqm": pc_sa,
            "total_sa_sqm": tot_sa,
            "c2c_length_m": r.get("c2c_length_m"),
            "end1_rule": r.get("end1_rule", "CENTERLINE"),
            "end2_rule": r.get("end2_rule", "CENTERLINE"),
            "end1_deduct_mm": safe_float(r.get("end1_deduct_mm"), 0.0),
            "end2_deduct_mm": safe_float(r.get("end2_deduct_mm"), 0.0),
            "remarks": str(r.get("remarks", "") or "").strip(),
            "resolved": bool(rec and unit_wt > 0.0),
        }
        computed.append(item)

        ps = by_profile.setdefault(
            canon,
            {
                "profile": canon,
                "category": category,
                "qty": 0.0,
                "total_length_m": 0.0,
                "unit_wt": round(unit_wt, 4),
                "total_wt": 0.0,
                "total_sa_sqm": 0.0,
            },
        )
        ps["qty"] += qty
        ps["total_length_m"] = round(ps["total_length_m"] + tlen, 3)
        ps["total_wt"] = round(ps["total_wt"] + tot_wt, 2)
        ps["total_sa_sqm"] = round(ps["total_sa_sqm"] + tot_sa, 2)

        cs = by_category.setdefault(
            category,
            {"category": category, "qty": 0.0, "total_length_m": 0.0, "total_wt": 0.0, "total_sa_sqm": 0.0},
        )
        cs["qty"] += qty
        cs["total_length_m"] = round(cs["total_length_m"] + tlen, 3)
        cs["total_wt"] = round(cs["total_wt"] + tot_wt, 2)
        cs["total_sa_sqm"] = round(cs["total_sa_sqm"] + tot_sa, 2)

    pct = max(0.0, safe_float(conn_plate_pct, 0.0))
    conn_kg = round(total_steel_kg * (pct / 100.0), 2)
    grand_kg = round(total_steel_kg + conn_kg, 2)

    return {
        "rows": computed,
        "summary_by_profile": sorted(by_profile.values(), key=lambda x: x["total_wt"], reverse=True),
        "summary_by_category": sorted(by_category.values(), key=lambda x: x["total_wt"], reverse=True),
        "total_length_m": round(total_length_m, 3),
        "total_sa_sqm": round(total_sa_sqm, 2),
        "net_steel_kg": round(total_steel_kg, 2),
        "conn_plate_pct": pct,
        "conn_plate_kg": conn_kg,
        "grand_steel_kg": grand_kg,
        "grand_steel_mt": round(grand_kg / 1000.0, 3),
    }


def compute_deck_rows(raw_deck: list[dict[str, Any]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    tot_area = 0.0
    tot_kg = 0.0
    for i, d in enumerate(raw_deck or [], 1):
        ref = str(d.get("ref", "") or "").strip()
        thk = safe_float(d.get("thk_mm"), 0.0)
        rib = safe_float(d.get("rib_factor"), 1.0)
        area = safe_float(d.get("area_sqm"), 0.0)
        if not ref and area == 0.0:
            continue
        uwt = round(thk * 7.85 * rib, 3)
        wt = round(uwt * area, 2)
        tot_area += area
        tot_kg += wt
        rows.append(
            {
                "sr_no": i,
                "drawing_ref": str(d.get("drawing_ref", "") or "").strip(),
                "ref": ref,
                "thk_mm": thk,
                "rib_factor": rib,
                "area_sqm": round(area, 2),
                "unit_wt_sqm": uwt,
                "total_wt": wt,
                "remarks": str(d.get("remarks", "") or "").strip(),
            }
        )
    return {"rows": rows, "total_area_sqm": round(tot_area, 2), "total_wt_kg": round(tot_kg, 2)}


def compute_ab_rows(raw_ab: list[dict[str, Any]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    tot_qty = 0
    tot_kg = 0.0
    for i, a in enumerate(raw_ab or [], 1):
        ref = str(a.get("ref", "") or "").strip()
        dia = safe_float(a.get("dia_mm"), 0.0)
        length_mm = safe_float(a.get("length_mm"), 0.0)
        nut_kg = safe_float(a.get("nut_washer_kg"), 0.0)
        qty = safe_int(a.get("qty"), 0)
        if not ref and dia == 0.0:
            continue
        uwt = round(((dia ** 2) / 162.28) * (length_mm / 1000.0) + nut_kg, 3) if (dia > 0 and length_mm > 0) else 0.0
        wt = round(uwt * qty, 2)
        tot_qty += qty
        tot_kg += wt
        rows.append(
            {
                "sr_no": i,
                "drawing_ref": str(a.get("drawing_ref", "") or "").strip(),
                "ref": ref,
                "dia_mm": dia,
                "length_mm": length_mm,
                "nut_washer_kg": nut_kg,
                "qty": qty,
                "unit_wt": uwt,
                "total_wt": wt,
                "remarks": str(a.get("remarks", "") or "").strip(),
            }
        )
    return {"rows": rows, "total_qty": tot_qty, "total_wt_kg": round(tot_kg, 2)}
