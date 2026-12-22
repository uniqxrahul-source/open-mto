"""Agent review file (`review.json`): format, clean-up, and comparison with the engine.

The AI coding agent (Claude Code, Antigravity, ...) looks at the drawings itself and writes a
review file in this format. `mto.py takeoff --analysis review.json` then compares it with the
engine section by section and, with --fill-from-analysis, adds rows for sections only the
review found. Nothing here calls any AI service.
"""

from __future__ import annotations

import re
from typing import Any

MEMBER_TYPES = [
    "Column", "Portal Column", "Rafter", "Haunch", "Beam", "Portal Beam", "Joist", "Purlin", "Girt",
    "Sag Rod", "Bracing Rod", "Strut", "Tie Beam", "Flange Brace", "Base Plate", "End Plate",
    "Stiffener", "Doubler Plate", "Cleat", "Plate", "Stair Member", "Tread", "Handrail", "Deck", "Other",
]

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["project_summary", "sheets", "frame_views", "members", "rules_and_notes", "questions"],
    "properties": {
        "project_summary": {"type": "string"},
        "sheets": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["sheet", "title", "kind", "scale", "summary"],
                "properties": {
                    "sheet": {"type": "string"},
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": ["plan", "roof plan", "anchor plan", "elevation", "frame elevation", "section", "detail", "schedule", "notes", "other"]},
                    "scale": {"type": "string"},
                    "summary": {"type": "string"},
                },
            },
        },
        "frame_views": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "grid_lines", "frame_count", "span_m", "notes"],
                "properties": {
                    "title": {"type": "string"},
                    "grid_lines": {"type": "array", "items": {"type": "string"}},
                    "frame_count": {"type": "integer"},
                    "span_m": {"type": "number"},
                    "notes": {"type": "string"},
                },
            },
        },
        "members": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["member_type", "profile", "qty", "length_m", "location", "basis", "source", "confidence"],
                "properties": {
                    "member_type": {"type": "string", "enum": MEMBER_TYPES},
                    "profile": {"type": "string"},
                    "qty": {"type": "integer"},
                    "length_m": {"type": "number"},
                    "location": {"type": "string"},
                    "basis": {"type": "string"},
                    "source": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
            },
        },
        "rules_and_notes": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
}


def _num(v: Any, default: float) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


def validate_review(a: Any) -> dict[str, Any]:
    """Clean up a review file (agent-written or hand-edited) into the expected shape."""
    if not isinstance(a, dict):
        raise ValueError("The review file must hold one JSON object.")
    out: dict[str, Any] = {
        "project_summary": str(a.get("project_summary", "")),
        "sheets": [],
        "frame_views": [],
        "members": [],
        "rules_and_notes": [str(x) for x in a.get("rules_and_notes", []) or []],
        "questions": [str(x) for x in a.get("questions", []) or []],
    }
    for s in a.get("sheets", []) or []:
        if isinstance(s, dict):
            out["sheets"].append({k: str(s.get(k, "")) for k in ("sheet", "title", "kind", "scale", "summary")})
    for f in a.get("frame_views", []) or []:
        if isinstance(f, dict):
            out["frame_views"].append(
                {
                    "title": str(f.get("title", "")),
                    "grid_lines": [str(g) for g in f.get("grid_lines", []) or []],
                    "frame_count": max(0, int(_num(f.get("frame_count"), 0))),
                    "span_m": max(0.0, _num(f.get("span_m"), 0.0)),
                    "notes": str(f.get("notes", "")),
                }
            )
    for m in a.get("members", []) or []:
        if not isinstance(m, dict) or not str(m.get("profile", "")).strip():
            continue
        qty = int(_num(m.get("qty"), 0))
        if qty <= 0:
            continue
        conf = str(m.get("confidence", "medium"))
        out["members"].append(
            {
                "member_type": str(m.get("member_type", "Other")),
                "profile": str(m.get("profile", "")).strip(),
                "qty": qty,
                "length_m": max(0.0, _num(m.get("length_m"), 0.0)),
                "location": str(m.get("location", "")),
                "basis": str(m.get("basis", "")),
                "source": str(m.get("source", "")),
                "confidence": conf if conf in ("high", "medium", "low") else "medium",
                "include": bool(m.get("include", True)),
            }
        )
    return out


def _profile_key(prof: str, db_records: dict[str, dict[str, Any]]) -> tuple[str, float]:
    from engine.catalog import lookup_profile

    rec = lookup_profile(db_records, prof)
    name = (rec.get("profile") or prof).upper()
    return re.sub(r"\s+", "", name), float(rec.get("unit_wt", 0) or 0)


def compare_with_engine(
    steel_rows: list[dict[str, Any]],
    review: dict[str, Any],
    db_records: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Per-profile comparison: engine qty / kg vs review qty / kg (same section database)."""
    from engine.catalog import lookup_profile

    agg: dict[str, dict[str, Any]] = {}

    def _slot(key: str, label: str) -> dict[str, Any]:
        return agg.setdefault(key, {"profile": label, "engine_qty": 0, "engine_kg": 0.0, "review_qty": 0, "review_kg": 0.0, "unit_wt": 0.0})

    for r in steel_rows:
        k, uw = _profile_key(r["profile"], db_records)
        s = _slot(k, lookup_profile(db_records, r["profile"]).get("profile") or r["profile"])
        s["engine_qty"] += int(r.get("qty", 0) or 0)
        s["engine_kg"] += uw * float(r.get("qty", 0) or 0) * float(r.get("length_m", 0) or 0)
        s["unit_wt"] = uw
    for m in review.get("members", []):
        if not m.get("include", True):
            continue
        k, uw = _profile_key(m["profile"], db_records)
        s = _slot(k, lookup_profile(db_records, m["profile"]).get("profile") or m["profile"])
        s["review_qty"] += int(m["qty"])
        s["review_kg"] += uw * m["qty"] * m["length_m"]
        s["unit_wt"] = s["unit_wt"] or uw
    out = []
    for s in agg.values():
        e, c = s["engine_kg"], s["review_kg"]
        if s["unit_wt"] <= 0:
            status = "section not in database"
        elif c == 0:
            status = "engine only"
        elif e == 0:
            status = "review only"
        else:
            ratio = e / c
            status = "agree" if 0.9 <= ratio <= 1.1 else ("close" if 0.75 <= ratio <= 1.33 else "differ")
        out.append({**s, "engine_kg": round(e, 1), "review_kg": round(c, 1), "diff_kg": round(e - c, 1), "status": status})
    return sorted(out, key=lambda r: -max(r["engine_kg"], r["review_kg"]))


def review_gap_rows(
    steel_rows: list[dict[str, Any]],
    review: dict[str, Any],
    db_records: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """MTO rows for sections the review found but the engine did not (tie beams, flange braces,
    girts, plates...). Only sections with a database weight; each row says it came from the review."""
    engine_keys = {_profile_key(r["profile"], db_records)[0] for r in steel_rows}
    rows = []
    for m in review.get("members", []):
        if not m.get("include", True) or m["length_m"] <= 0:
            continue
        k, uw = _profile_key(m["profile"], db_records)
        if uw <= 0 or k in engine_keys:
            continue
        rows.append(
            {
                "drawing_ref": m.get("source") or "Agent review",
                "member_mark": m["member_type"],
                "profile": m["profile"],
                "grade": "S355",
                "qty": m["qty"],
                "length_m": round(m["length_m"], 3),
                "remarks": f"From agent review ({m['confidence']} confidence) - engine found none: {m['basis'][:160]}",
            }
        )
    return rows


def dxf_sheet_text(fname: str, fbytes: bytes, max_lines: int = 1500) -> str:
    """Every text of every DXF sheet with its position in metres - what an agent reads for a DXF."""
    from engine.cad_workflow import _build_dxf_contexts

    built = _build_dxf_contexts(fname, fbytes)
    if not built:
        return f"=== {fname}: DXF without PaperSpace sheets - no text extracted ===\n"
    ctxs, excluded, _ = built
    parts: list[str] = []
    for c in ctxs:
        u = c["unit_to_m"]
        seen: set[tuple[int, int, str]] = set()
        lines = []
        for x, y, t in sorted(c["texts"], key=lambda k: (-k[1], k[0])):
            key = (round(x * u * 10), round(y * u * 10), t)
            if key in seen or not t.strip():
                continue
            seen.add(key)
            lines.append(f"({x * u:.2f}, {y * u:.2f}) {t.strip()}")
        body = "\n".join(lines[:max_lines]) + (f"\n... {len(lines) - max_lines} more texts" if len(lines) > max_lines else "")
        parts.append(f"=== {fname} / sheet '{c['display_title']}' (engine role: {c['role']}) - texts as (x m, y m) text ===\n{body}\n")
    if excluded:
        parts.append(f"Sheets the engine left out as RCC / shoring: {', '.join(excluded)}\n")
    return "\n".join(parts)
