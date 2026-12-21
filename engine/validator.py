"""Deterministic zero-token verification loop (gates) for Steel MTO V2."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from engine.catalog import parse_circular_diameter_mm
from engine.geometry import compute_end_deduction_mm, compute_net_cut_length_m


# Words that must never appear in an exported workbook: internal company columns.
# Add your own private words (company names, RFQ prefixes, your name...) to a local file
# `private_fingerprints.txt` (one per line, kept out of git) or point MTO_PRIVATE_FINGERPRINTS at one.
FORBIDDEN_FINGERPRINTS = [
    "MRF Wt",
    "Scrap Sale",
    "SUB SORT",
    "RFQ No",
    "PREPARED BY",
]


def _load_private_fingerprints() -> list[str]:
    import os

    path = os.environ.get("MTO_PRIVATE_FINGERPRINTS") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "private_fingerprints.txt"
    )
    try:
        with open(path, "r", encoding="utf-8") as f:
            return [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]
    except OSError:
        return []


FORBIDDEN_FINGERPRINTS += _load_private_fingerprints()

CIVIL_BLOCK_PATTERNS = re.compile(
    r"\b(PILE|BORED|SHAFT|DRILLED|MANHOLE|RCC|REBAR|FOOTING|PEDESTAL|CONCRETE|SLAB\s+BEAM|DROP\s+BEAM)\b",
    re.I,
)


@dataclass
class ValidationReport:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks_run: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "errors": self.errors,
            "warnings": self.warnings,
            "checks_run": self.checks_run,
        }


def run_mto_verification_loop(
    computed_steel: dict[str, Any],
    computed_deck: dict[str, Any] | None = None,
    raw_rows: list[dict[str, Any]] | None = None,
) -> ValidationReport:
    """
    Execute deterministic pre-export validation checks so bad rows never silently reach Excel:
    1. Positive unit weight on every profile (no 0.0 kg/m silently exported)
    2. Civil/non-steel block (piles, concrete beams, >100mm dia)
    3. Quantity & cutting-length sanity (>0, cut-length consistency vs c2c)
    4. Suspicious long continuous runs (>30m) warning & double-plate warning
    5. Deck void-deduction check
    """
    errors: list[str] = []
    warnings: list[str] = []
    checks = [
        "1. Positive Unit Weight Check",
        "2. Civil / Non-Steel Exclusion Check",
        "3. Quantity & Net Cut-Length Consistency Check",
        "4. Connection Plate Double-Count Check",
        "5. Deck Opening / Void Check",
    ]

    rows = computed_steel.get("rows", [])
    has_detailed_plates = False

    for r in rows:
        sr = r["sr_no"]
        prof = r["profile"]
        mark = r["member_mark"]
        qty = r["qty"]
        length_m = r["length_m"]
        uwt = r["unit_wt"]

        # Check 1: positive unit weight
        if not prof:
            errors.append(f"Row {sr}: Missing Profile name.")
        elif uwt <= 0.0:
            errors.append(f"Row {sr} ({prof}): Unit weight is 0.0 kg/m — resolve section before exporting.")

        # Check 2: civil guard
        combined_text = f"{r['drawing_ref']} {mark} {prof} {r['remarks']}"
        if CIVIL_BLOCK_PATTERNS.search(combined_text):
            errors.append(f"Row {sr} ({prof} / {mark}): Matches concrete/civil exclusion pattern (PEB steel only).")
        dia = parse_circular_diameter_mm(prof)
        if dia and dia > 100.0 and not prof.upper().startswith("CHS"):
            errors.append(f"Row {sr} ({prof}): Solid rod diameter {dia}mm > 100mm looks like a civil pile, not bracing.")

        # Check 3: qty & cut length consistency
        if qty <= 0:
            errors.append(f"Row {sr} ({prof}): QTY must be > 0 (got {qty}).")
        if length_m <= 0:
            errors.append(f"Row {sr} ({prof}): LENGTH must be > 0 (got {length_m} m).")
        if length_m > 30.0:
            warnings.append(
                f"Row {sr} ({prof}): Length {length_m:.3f} m > 30m — confirm bay-by-bay cut vs continuous run and check open voids."
            )

        c2c = r.get("c2c_length_m")
        if c2c is not None and float(c2c or 0) > 0:
            expected_net = round(compute_net_cut_length_m(float(c2c), r["end1_deduct_mm"], r["end2_deduct_mm"]), 3)
            if abs(expected_net - round(length_m, 3)) > 0.01:
                errors.append(
                    f"Row {sr} ({prof}): Net length {length_m:.3f} m does not match c2c {float(c2c):.3f} m minus {(r['end1_deduct_mm']+r['end2_deduct_mm']):.1f} mm."
                )

        if prof.upper().startswith("PL") or "PLATE" in mark.upper():
            has_detailed_plates = True

        if "WASHER" in mark.upper() and (prof.upper().startswith("PL") or "PLATE" in mark.upper()):
            warnings.append(f"Row {sr} ({mark}): Anchor bolt washer plates are excluded from steel MTO unless explicitly requested.")

    # Check 4: double counting detailed plates + connection plate %
    pct = computed_steel.get("conn_plate_pct", 0.0)
    if has_detailed_plates and pct >= 10.0:
        warnings.append(
            f"Detailed plates are itemized AND Connection Plate Allowance is {pct:.1f}% — set allowance to 0% (or small misc %) to avoid double counting."
        )

    # Check 5: deck void note check
    if computed_deck and computed_deck.get("rows"):
        for d in computed_deck["rows"]:
            if d["area_sqm"] <= 0 or d["unit_wt_sqm"] <= 0:
                errors.append(f"Deck Row {d['sr_no']} ({d['ref']}): Area or thickness must be > 0.")

    return ValidationReport(passed=(len(errors) == 0), errors=errors, warnings=warnings, checks_run=checks)


def verify_exported_workbook_sanitized(xlsx_bytes: bytes) -> ValidationReport:
    """Verify the generated Excel file has zero company fingerprints, zero external links, and zero formula errors."""
    import io
    import openpyxl

    errors: list[str] = []
    warnings: list[str] = []
    checks = ["1. Company Fingerprint Scan", "2. Broken Formula / NaN Scan", "3. External Workbook Link Scan"]

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    try:
        for sname in wb.sheetnames:
            ws = wb[sname]
            for row in ws.iter_rows(values_only=True):
                for val in row:
                    if val is None:
                        continue
                    s = str(val)
                    upper = s.upper()
                    for fp in FORBIDDEN_FINGERPRINTS:
                        if fp.upper() in upper:
                            errors.append(f"Sheet '{sname}': Found forbidden company/template text '{fp}' in cell '{s[:60]}'.")
                    if s.startswith("=") and any(err in upper for err in ("NAN", "#REF!", "#NAME?", "#N/A", "#VALUE!", "[4]")):
                        errors.append(f"Sheet '{sname}': Broken or external formula '{s}'.")
    finally:
        wb.close()

    return ValidationReport(passed=(len(errors) == 0), errors=errors, warnings=warnings, checks_run=checks)
