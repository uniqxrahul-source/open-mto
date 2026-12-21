"""Supplemental BS/EN/ASTM structural sections loader (SteelUK_Sections_Reference.xlsx)."""

from __future__ import annotations

import os
import re
from typing import Any

import openpyxl


def _fmt_num(val: float) -> str:
    return str(int(val)) if val.is_integer() else f"{val:g}"


def default_steeluk_path() -> str:
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root_dir, "data", "SteelUK_Sections_Reference.xlsx")


def _parse_sheet_row(sname: str, row: tuple[Any, ...]) -> tuple[str, float, float, float] | None:
    if not row or row[0] is None or not isinstance(row[0], (int, float)):
        return None
    try:
        if sname in {"UB", "UC", "UBP", "RSJ", "RSC", "PFC", "IPE", "HE", "ASTM"}:
            des = str(row[3] or "").strip().upper()
            if not des or row[4] is None:
                return None
            wt = float(row[4])
            h = float(row[5] or 0.0)
            w = float(row[6] or 0.0)
            prof = f"{sname} {des}" if sname in {"UB", "UC", "UBP", "RSJ", "RSC", "PFC"} else re.sub(r"\s+", " ", des)
            return prof, h, w, wt

        if sname == "EAngle":
            des = str(row[3] or "").strip().upper()
            if not des or row[6] is None:
                return None
            h = float(row[4] or 0.0)
            return f"L {des}", h, h, float(row[6])

        if sname == "UEAngle":
            des = str(row[3] or "").strip().upper()
            if not des or row[7] is None:
                return None
            return f"L {des}", float(row[4] or 0.0), float(row[5] or 0.0), float(row[7])

        if sname in {"CHShf", "CHScf"}:
            t_idx, m_idx = (5, 6) if sname == "CHShf" else (4, 5)
            if row[3] is None or row[t_idx] is None or row[m_idx] is None:
                return None
            d, _, wt = float(row[3]), float(row[t_idx]), float(row[m_idx])
            return f"CHS {_fmt_num(d)}X{_fmt_num(float(row[t_idx]))}", d, 0.0, wt

        if sname == "SHSjumbo":
            if row[3] is None or row[4] is None or row[7] is None:
                return None
            b, t, wt = float(row[3]), float(row[4]), float(row[7])
            return f"SHS {_fmt_num(b)}X{_fmt_num(b)}X{_fmt_num(t)}", b, b, wt

        if sname == "ASB":
            des = re.sub(r"\s+", " ", str(row[3] or "").strip().upper())
            if not des or row[4] is None:
                return None
            return des, float(row[5] or 0.0), float(row[7] or row[6] or 0.0), float(row[4])

        if sname == "SFB":
            des = re.sub(r"\s+", " ", str(row[3] or "").strip().upper())
            if not des or row[5] is None:
                return None
            return des, float(row[8] or 0.0), float(row[9] or 0.0), float(row[5])
    except (TypeError, ValueError):
        return None
    return None


def load_steeluk_supplemental(
    records: dict[str, dict[str, Any]],
    profile_list: list[str],
    classify_fn: Any,
    alias_fn: Any,
    steeluk_path: str | None = None,
) -> int:
    path = steeluk_path or default_steeluk_path()
    if not path or not os.path.exists(path):
        return 0

    target_sheets = (
        "UB", "UC", "UBP", "RSJ", "RSC", "PFC", "EAngle", "UEAngle",
        "CHShf", "CHScf", "SHSjumbo", "IPE", "HE", "ASTM", "ASB", "SFB",
    )
    added = 0
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for sname in target_sheets:
            if sname not in wb.sheetnames:
                continue
            ws = wb[sname]
            for row in ws.iter_rows(min_row=8, max_col=12, values_only=True):
                parsed = _parse_sheet_row(sname, row)
                if not parsed:
                    continue
                prof_clean, h_val, w_val, wt_val = parsed
                if wt_val <= 0:
                    continue
                exact_key = re.sub(r"\s+", "", prof_clean.upper()).replace("×", "X")
                if exact_key in records:
                    continue
                cat, sub, atype = classify_fn(prof_clean, wt_val)
                rec = {
                    "profile": prof_clean,
                    "db_row": None,
                    "H_mm": round(h_val, 3),
                    "W_mm": round(w_val, 3),
                    "unit_wt": round(wt_val, 4),
                    "category": cat,
                    "sub_sort": sub,
                    "atype": atype,
                    "source": f"SteelUK:{sname}",
                }
                records[exact_key] = rec
                for alias in alias_fn(prof_clean):
                    records.setdefault(alias, rec)
                profile_list.append(prof_clean)
                added += 1
    finally:
        wb.close()
    return added
