"""Deterministic connection cut-length geometry, bay-by-bay expansion, deck voids, and scale calibration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


CONNECTION_RULES: dict[str, str] = {
    "CENTERLINE": "None / Centerline (0 deduct)",
    "COL_FLANGE": "I/H Column Flange (-H_col / 2)",
    "COL_WEB": "I/H Column Web (0 deduct)",
    "ON_TOP": "Resting On Top of Beam (0 deduct)",
    "SHS_DEPTH": "SHS/RHS Outer Depth (-H_sup / 2)",
    "SHS_WIDTH": "SHS/RHS Outer Width (-W_sup / 2)",
}


@dataclass
class ScaleCalibration:
    known_real_m: float
    measured_drawing_units: float
    unit_label: str = "cm"

    @property
    def factor_m_per_unit(self) -> float:
        if self.measured_drawing_units <= 0 or self.known_real_m <= 0:
            raise ValueError("Calibration lengths must be positive.")
        return self.known_real_m / self.measured_drawing_units

    def to_real_length_m(self, measured_units: float) -> float:
        if measured_units < 0:
            raise ValueError("measured_units cannot be negative.")
        return round(float(measured_units) * self.factor_m_per_unit, 4)


def compute_end_deduction_mm(
    support_record: dict[str, Any] | None,
    conn_rule: str,
    extra_clearance_mm: float = 0.0,
) -> float:
    """
    Compute end cut-back deduction in mm from center-to-center span:
    - COL_FLANGE / SHS_DEPTH -> H_mm / 2
    - SHS_WIDTH              -> W_mm / 2
    - COL_WEB / ON_TOP / CENTERLINE -> 0.0
    """
    rec = support_record or {}
    h_mm = float(rec.get("H_mm", 0.0) or 0.0)
    w_mm = float(rec.get("W_mm", 0.0) or 0.0)
    rule = str(conn_rule or "CENTERLINE").upper().strip()

    base_deduct = 0.0
    if rule in {"COL_FLANGE", "SHS_DEPTH"} or "FLANGE" in rule or "DEPTH" in rule:
        base_deduct = h_mm / 2.0
    elif rule in {"SHS_WIDTH"} or "WIDTH" in rule:
        base_deduct = w_mm / 2.0
    elif rule in {"COL_WEB", "ON_TOP", "CENTERLINE"} or "WEB" in rule or "TOP" in rule or "NONE" in rule:
        base_deduct = 0.0

    return round(max(0.0, base_deduct + max(0.0, float(extra_clearance_mm or 0.0))), 2)


def compute_net_cut_length_m(
    c2c_length_m: float,
    end1_deduct_mm: float = 0.0,
    end2_deduct_mm: float = 0.0,
) -> float:
    total_deduct_m = (float(end1_deduct_mm or 0.0) + float(end2_deduct_mm or 0.0)) / 1000.0
    return round(max(0.0, float(c2c_length_m or 0.0) - total_deduct_m), 4)


def expand_bay_by_bay_members(
    drawing_ref: str,
    member_role: str,
    profile: str,
    grade: str,
    grid_lines: list[str],
    bay_labels: list[str],
    bay_spans_m: list[float],
    void_cells: set[tuple[str, str]] | None = None,
    support_profile_end1: dict[str, Any] | None = None,
    support_profile_end2: dict[str, Any] | None = None,
    end1_rule: str = "CENTERLINE",
    end2_rule: str = "CENTERLINE",
    extra_clearance_mm: float = 0.0,
    slope_factor: float = 1.0,
    group_by_grid_line: bool = True,
) -> list[dict[str, Any]]:
    """
    Count members explicitly grid-line-by-grid-line and bay-by-bay (never `frames * bays`),
    skipping any `(grid_line, bay_label)` listed in `void_cells`.
    """
    if len(bay_labels) != len(bay_spans_m):
        raise ValueError("bay_labels and bay_spans_m must have the same length.")

    voids = {(g.strip(), b.strip()) for (g, b) in (void_cells or set())}
    d1_mm = compute_end_deduction_mm(support_profile_end1, end1_rule, extra_clearance_mm)
    d2_mm = compute_end_deduction_mm(support_profile_end2, end2_rule, extra_clearance_mm)

    rows: list[dict[str, Any]] = []
    if group_by_grid_line:
        for g in grid_lines:
            g_clean = g.strip()
            active_bays: list[tuple[str, float]] = []
            skipped_bays: list[str] = []
            for b_lbl, span in zip(bay_labels, bay_spans_m):
                b_clean = b_lbl.strip()
                if (g_clean, b_clean) in voids:
                    skipped_bays.append(b_clean)
                else:
                    sloped = float(span) * float(slope_factor or 1.0)
                    net_m = compute_net_cut_length_m(sloped, d1_mm, d2_mm)
                    active_bays.append((b_clean, net_m))
            # Emit individual distinct-length rows per grid line so lengths stay exact per bay
            by_len: dict[float, list[str]] = {}
            for b_clean, net_m in active_bays:
                by_len.setdefault(round(net_m, 3), []).append(b_clean)
            for net_len, b_list in by_len.items():
                void_note = f" (void excluded: {', '.join(skipped_bays)})" if skipped_bays else ""
                rows.append(
                    {
                        "drawing_ref": f"{drawing_ref} @ {g_clean}",
                        "member_mark": f"{member_role} ({', '.join(b_list)})",
                        "profile": profile,
                        "grade": grade,
                        "qty": len(b_list),
                        "length_m": net_len,
                        "c2c_length_m": round(net_len + (d1_mm + d2_mm) / 1000.0, 3),
                        "end1_rule": end1_rule,
                        "end2_rule": end2_rule,
                        "end1_deduct_mm": d1_mm,
                        "end2_deduct_mm": d2_mm,
                        "remarks": f"{g_clean} bays [{', '.join(b_list)}]{void_note}",
                    }
                )
    else:
        for g in grid_lines:
            g_clean = g.strip()
            for b_lbl, span in zip(bay_labels, bay_spans_m):
                b_clean = b_lbl.strip()
                if (g_clean, b_clean) in voids:
                    continue
                sloped = float(span) * float(slope_factor or 1.0)
                net_m = compute_net_cut_length_m(sloped, d1_mm, d2_mm)
                rows.append(
                    {
                        "drawing_ref": f"{drawing_ref} @ {g_clean}",
                        "member_mark": f"{member_role} [{b_clean}]",
                        "profile": profile,
                        "grade": grade,
                        "qty": 1,
                        "length_m": round(net_m, 3),
                        "c2c_length_m": round(sloped, 3),
                        "end1_rule": end1_rule,
                        "end2_rule": end2_rule,
                        "end1_deduct_mm": d1_mm,
                        "end2_deduct_mm": d2_mm,
                        "remarks": f"Grid {g_clean}, Bay {b_clean}",
                    }
                )
    return rows


def compute_net_deck_area(
    gross_length_m: float,
    gross_width_m: float,
    openings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Whole outer rectangle minus explicit clear openings/voids.
    Each opening: {"label": str, "length_m": float, "width_m": float, "qty": int}
    """
    g_len = max(0.0, float(gross_length_m or 0.0))
    g_wid = max(0.0, float(gross_width_m or 0.0))
    gross_sqm = round(g_len * g_wid, 4)

    deductions: list[dict[str, Any]] = []
    total_void_sqm = 0.0
    for op in openings or []:
        lbl = str(op.get("label", "Opening") or "Opening")
        ol = max(0.0, float(op.get("length_m", 0.0) or 0.0))
        ow = max(0.0, float(op.get("width_m", 0.0) or 0.0))
        oq = max(1, int(op.get("qty", 1) or 1))
        area = round(ol * ow * oq, 4)
        total_void_sqm += area
        deductions.append({"label": lbl, "length_m": ol, "width_m": ow, "qty": oq, "area_sqm": area})

    net_sqm = round(max(0.0, gross_sqm - total_void_sqm), 4)
    return {
        "gross_length_m": g_len,
        "gross_width_m": g_wid,
        "gross_sqm": gross_sqm,
        "void_sqm": round(total_void_sqm, 4),
        "net_sqm": net_sqm,
        "openings": deductions,
    }
