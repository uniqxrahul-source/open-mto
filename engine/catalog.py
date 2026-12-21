"""Section catalog loader, normalization, and profile lookup."""

from __future__ import annotations

from dataclasses import dataclass, field
import io
import json
import os
import re
from typing import Any

import openpyxl


@dataclass
class CatalogData:
    records: dict[str, dict[str, Any]]
    profile_choices: list[str]
    max_row: int
    duplicates: list[str] = field(default_factory=list)


def default_db_path() -> str:
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    json_path = os.path.join(root_dir, "data", "sections_catalog.json")
    if os.path.exists(json_path):
        return json_path
    return os.path.join(root_dir, "data", "MTO DATABASE.xlsx")


def normalize_profile_key(text: str) -> str:
    s = re.sub(r"\s+", "", str(text or "").upper()).replace("×", "X").replace("*", "X")
    m = re.match(r"^(HE)([ABM]+)(\d+)$", s)
    if m:
        s = f"HE{m.group(3)}{m.group(2)}"
    s = re.sub(r"^UKB", "UB", s)
    s = re.sub(r"^UKC", "UC", s)
    return s


def profile_lookup_candidates(text: str) -> list[str]:
    raw_compact = re.sub(r"\s+", "", str(text or "").upper()).replace("×", "X").replace("*", "X")
    primary = normalize_profile_key(text)
    candidates: list[str] = []
    for k in (raw_compact, primary):
        if k and k not in candidates:
            candidates.append(k)

    m_num_sfx = re.match(r"^HE(\d+)([ABM]+)$", raw_compact)
    if m_num_sfx:
        alt = f"HE{m_num_sfx.group(2)}{m_num_sfx.group(1)}"
        if alt not in candidates:
            candidates.append(alt)

    if raw_compact.startswith("SH") and not raw_compact.startswith(("SHS", "SHHF")):
        alt = "SHS" + raw_compact[2:]
        if alt not in candidates:
            candidates.append(alt)
    if raw_compact.startswith("SHHF"):
        alt = "SHS" + raw_compact[4:]
        if alt not in candidates:
            candidates.append(alt)
    if raw_compact.startswith("CH") and not raw_compact.startswith("CHS"):
        for pfx in ("PFC", "UPN"):
            alt = pfx + raw_compact[2:]
            if alt not in candidates:
                candidates.append(alt)
    if raw_compact.startswith("TUB"):
        for pfx in ("SHS", "RHS"):
            alt = pfx + raw_compact[3:]
            if alt not in candidates:
                candidates.append(alt)
    m_ang_pfx = re.match(r"^(?:L-|EA|UA)(\d+(?:\.\d+)?X\d+(?:\.\d+)?X\d+(?:\.\d+)?)(?:X\d+(?:\.\d+)?)?$", raw_compact)
    if m_ang_pfx:
        alt = "L" + m_ang_pfx.group(1)
        if alt not in candidates:
            candidates.append(alt)

    return candidates


_IB_FAMILIES = ("UB", "UC")
_IB_INDEX_CACHE: dict[int, list[tuple[str, str, str, str, str]]] = {}
_IB_RAW_RE = re.compile(r"^(UKB|UKC|UB|UC|B|C)?(\d{1,4})X(\d{1,4})X(\d{1,4}(?:\.\d+)?)$")


def _ib_index(db_records: dict[str, dict[str, Any]]) -> list[tuple[str, str, str, str, str]]:
    """(family, H, W, Wt, key) for every catalog UB/UC section, e.g. ('UB', '457', '152', '52', 'UB457X152X52')."""
    cache_key = id(db_records)
    if cache_key in _IB_INDEX_CACHE:
        return _IB_INDEX_CACHE[cache_key]
    out: list[tuple[str, str, str, str, str]] = []
    seen: set[str] = set()
    for key in db_records:
        m = re.match(r"^(UB|UC)(\d{2,4})X(\d{2,4})X(\d{1,4}(?:\.\d+)?)$", key)
        if m and key not in seen:
            seen.add(key)
            out.append((m.group(1), m.group(2), m.group(3), m.group(4), key))
    _IB_INDEX_CACHE[cache_key] = out
    return out


def _is_clipped(obs: str, true: str) -> bool:
    """True when OCR dropped exactly one digit from `true` to give `obs` ('03' from '203', '4' from '46')."""
    if len(obs) != len(true) - 1 or not obs:
        return False
    return any(true[:i] + true[i + 1 :] == obs for i in range(len(true)))


def repair_i_section_designation(
    prof: str, db_records: dict[str, dict[str, Any]]
) -> tuple[dict[str, Any] | None, str]:
    """
    Resolve unprefixed or OCR-clipped UB/UC designations against the catalog:
    - '457x152x52'        -> UB 457x152x52 (missing prefix)
    - 'UB 610x29x140'     -> UB 610x229x140 (one digit dropped in W)
    - 'UC 203X 03X46'     -> UC 203x203x46
    - 'UC203X203X4'       -> UC 203x203x46 (clipped weight, unique in family)
    Returns (record or None, status) with status 'exact' | 'repaired' | 'ambiguous' | 'ib_family' | ''.
    'ib_family' means H x W is a real UB/UC size but the weight cannot be recovered
    ('610x229x1') - the caller must reject it instead of treating it as a plate.
    Only one of the three numbers may be clipped, so genuine plates stay plates.
    """
    compact = re.sub(r"\s+", "", str(prof or "").upper()).replace("×", "X").replace("*", "X")
    m = _IB_RAW_RE.match(compact)
    if not m:
        return None, ""
    pfx = m.group(1) or ""
    fams = {"UKB": ("UB",), "UB": ("UB",), "UKC": ("UC",), "UC": ("UC",)}.get(pfx, _IB_FAMILIES)
    obs = (m.group(2), m.group(3), m.group(4))
    obs_wt = obs[2][:-2] if obs[2].endswith(".0") else obs[2]
    obs = (obs[0], obs[1], obs_wt)

    exact: list[str] = []
    clipped: list[str] = []
    family_hit = False
    for fam, h, w, wt, key in _ib_index(db_records):
        if fam not in fams:
            continue
        true = (h, w, wt)
        n_exact = sum(1 for o, t in zip(obs, true) if o == t)
        if n_exact == 3:
            exact.append(key)
            continue
        if n_exact == 2 and all(o == t or _is_clipped(o, t) for o, t in zip(obs, true)):
            clipped.append(key)
        if obs[0] == h and obs[1] == w:
            family_hit = True
    if len(exact) == 1 or (exact and len({db_records[k]["profile"] for k in exact}) == 1):
        rec = dict(db_records[exact[0]])
        return rec, "exact"
    if len(exact) > 1:
        return None, "ambiguous"
    if len(clipped) == 1:
        rec = dict(db_records[clipped[0]])
        rec["remark"] = f"OCR/CAD text '{str(prof).strip()}' read as {rec['profile']}"
        return rec, "repaired"
    if len(clipped) > 1:
        return None, "ambiguous"
    if family_hit:
        return None, "ib_family"
    return None, ""


def lookup_profile(db_records: dict[str, dict[str, Any]], prof: str) -> dict[str, Any]:
    s_norm = re.sub(r"\s+", " ", str(prof or "").upper()).replace("×", "X").replace("*", "X").strip()
    m_ang_cut = re.match(r"^(?:L\s*-?|EA|UA)\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)\s*X\s*(\d+(?:\.\d+)?)$", s_norm)
    cut_m = round(float(m_ang_cut.group(4)) / 1000.0, 4) if m_ang_cut and float(m_ang_cut.group(4)) >= 30.0 else None

    for key in profile_lookup_candidates(prof):
        if key in db_records:
            rec = dict(db_records[key])
            if cut_m:
                rec["default_length_m"] = cut_m
            return rec

    # Unprefixed / OCR-clipped UB-UC triples must be checked BEFORE the plate rules,
    # otherwise '457x152x52' became 'PL 52x152' and 'UC203X203X4' became 4 kg/m.
    ib_rec, ib_status = repair_i_section_designation(prof, db_records)
    if ib_rec:
        return ib_rec
    if ib_status in ("ib_family", "ambiguous"):
        return {}
    from engine.parametric import resolve_parametric_profile

    parametric = resolve_parametric_profile(prof, db_records)
    return parametric if parametric else {}


def parse_circular_diameter_mm(prof: str) -> float | None:
    p = str(prof or "").upper().strip()
    m_chs = re.match(r"^CHS\s*(\d+(?:\.\d+)?)", p)
    if m_chs:
        return float(m_chs.group(1))
    m_rd = re.match(r"^(?:RD|DIA|Ø)\s*(\d+(?:\.\d+)?)", p)
    if m_rd:
        return float(m_rd.group(1))
    m_post = re.match(r"^(\d+(?:\.\d+)?)\s*MM?\s*DIA", p)
    if m_post:
        return float(m_post.group(1))
    return None


def classify_profile(prof: str, unit_wt: float) -> tuple[str, float, str]:
    p = str(prof or "").upper().strip()
    if (
        p.startswith(("HE ", "HEA", "HEB", "HEM", "IPE", "UB ", "UC ", "UKB", "UKC", "UBP", "RSJ"))
        or re.match(r"^(?:HE|IPE|UBP|UB|UC|UKB|UKC|RSJ)\d", p)
        or re.match(r"^W\s*\d+\s*[xX×*]\s*\d+", p)
        or re.search(r"\b(?:ASB|SFB)\b", p)
    ):
        sub, atype = 1.0, "I"
    elif p.startswith("I ") or re.match(r"^I\s*\d", p):
        sub, atype = 7.0, "I"
    elif p.startswith("CR ") or re.match(r"^CR\d", p):
        sub, atype = 1.0, "I"
    elif p.startswith("CHS"):
        sub, atype = 4.1, "CIRC"
    elif p.startswith(("UPN", "PFC", "RSC", "U ", "CH")):
        sub, atype = 2.0, "BOX"
    elif p.startswith("L ") or re.match(r"^L\d", p):
        sub, atype = 3.0, "BOX"
    elif p.startswith(("SHS", "RHS", "SHHF", "SH ")) or re.match(r"^SH\d", p):
        sub, atype = 4.1, "BOX"
    elif "DIA" in p or p.startswith(("RD ", "Ø")) or re.match(r"^RD\d", p):
        sub, atype = 5.0, "CIRC"
    elif p.startswith("PL ") or re.match(r"^PL\d", p):
        sub, atype = 6.0, "PLATE"
    elif p.startswith("GRT"):
        sub, atype = 7.0, "GRT"
    elif p.startswith(("Z ", "C ")) or re.match(r"^[ZC]\d", p):
        sub, atype = 8.0, "BOX"
    else:
        sub, atype = 1.0, "I"

    if sub == 6.0:
        cat = "Plates"
    elif sub == 7.0 and not p.startswith("GRT"):
        cat = "Built-up"
    elif unit_wt <= 15.0:
        cat = "Light" if sub != 8.0 else "Cold formed"
    elif unit_wt <= 65.0:
        cat = "Medium"
    elif unit_wt <= 150.0:
        cat = "Heavy"
    else:
        cat = "X-Heavy"

    if p.startswith("GRT"):
        cat = "Light"
    return cat, sub, atype


def load_catalog(db_source: str | bytes | bytearray | None = None, steeluk_path: str | None = None) -> CatalogData:
    src = db_source or default_db_path()
    if isinstance(src, str) and src.lower().endswith(".json"):
        with open(src, "r", encoding="utf-8") as f:
            payload = json.load(f)
        records: dict[str, dict[str, Any]] = {}
        profile_list: list[str] = []
        for item in payload.get("sections", []):
            prof_clean = str(item["profile"]).strip()
            rec = dict(item)
            exact_key = re.sub(r"\s+", "", prof_clean.upper()).replace("×", "X")
            if exact_key not in records:
                records[exact_key] = rec
            for alias in profile_lookup_candidates(prof_clean):
                records.setdefault(alias, rec)
            profile_list.append(prof_clean)
        return CatalogData(records=records, profile_choices=sorted(set(profile_list)), max_row=len(profile_list))

    if isinstance(src, (bytes, bytearray)):
        wb = openpyxl.load_workbook(io.BytesIO(src), data_only=True)
    else:
        wb = openpyxl.load_workbook(src, data_only=True)

    try:
        if "Sheet1" not in wb.sheetnames:
            raise ValueError(f"Database must contain 'Sheet1' (found: {', '.join(wb.sheetnames)}).")
        ws = wb["Sheet1"]
        records: dict[str, dict[str, Any]] = {}
        profile_list: list[str] = []
        duplicates: list[str] = []

        for r in range(10, ws.max_row + 1):
            prof = ws.cell(r, 3).value
            if not prof or not isinstance(prof, str):
                continue
            prof_clean = prof.strip()
            if not prof_clean:
                continue

            def _num(col_idx: int) -> float:
                v = ws.cell(r, col_idx).value
                try:
                    return float(v) if v is not None else 0.0
                except (TypeError, ValueError):
                    return 0.0

            h_val, w_val, wt_val = _num(8), _num(9), _num(12)
            if prof_clean.upper().startswith("GRT"):
                wt_val, h_val, w_val = 30.0, 1000.0, 0.0

            cat, sub, atype = classify_profile(prof_clean, wt_val)
            rec = {
                "profile": prof_clean,
                "db_row": r,
                "H_mm": h_val,
                "W_mm": w_val,
                "unit_wt": wt_val,
                "category": cat,
                "sub_sort": sub,
                "atype": atype,
                "source": "MTO_DATABASE",
            }
            exact_key = re.sub(r"\s+", "", prof_clean.upper()).replace("×", "X")
            if exact_key in records:
                duplicates.append(f"Row {r}: duplicate '{prof_clean}' (kept row {records[exact_key]['db_row']})")
            else:
                records[exact_key] = rec
            for alias in profile_lookup_candidates(prof_clean):
                records.setdefault(alias, rec)
            profile_list.append(prof_clean)

        from engine.steeluk import load_steeluk_supplemental

        load_steeluk_supplemental(records, profile_list, classify_profile, profile_lookup_candidates, steeluk_path)

        return CatalogData(
            records=records,
            profile_choices=sorted(set(profile_list)),
            max_row=ws.max_row,
            duplicates=duplicates,
        )
    finally:
        wb.close()
