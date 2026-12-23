"""3D checking model: one offline HTML file from a take-off result (`mto.py view3d`).

Shows the members the engine located (`engine/positions.py`) plus any the agent placed in a
placements file, and says how much of the take-off is NOT shown. It is for checking the take-off
by eye; it is not a fabrication model, and sections are drawn with simplified shapes.
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from typing import Any

from engine.catalog import lookup_profile
from engine.surroundings import build_surroundings

PLACEMENTS_EXAMPLE: dict[str, Any] = {
    "grids": {"numbered": [["1", 0.0], ["2", 8.0], ["3", 16.0]], "lettered": [["A", 0.0], ["B", 12.0], ["C", 24.0]]},
    "replace_engine": ["Rafter"],
    "members": [
        {"type": "Rafter", "profile": "UB 457x191x67", "from": ["A", 6.0, "1"], "to": ["B", 7.2, "1"], "frames": "1-3", "source": "S-05", "approx": False},
        {"type": "Column", "profile": "UC 254x254x89", "from": ["A", 0, "1"], "to": ["A", 6.0, "1"], "frames": "1,3", "source": "S-05"},
        {"type": "Girt", "profile": "Z 200x60x20x2", "from": ["A", 1.5, "1"], "to": ["A", 1.5, "2"], "count": 3, "step": [0, 1.5, 0], "source": "S-07", "approx": True},
    ],
    "surroundings": {
        "floor_top": 0.3, "wall_top": 8.5, "wall_thickness": 0.2,
        "openings": [{"wall": "A", "kind": "door", "from": "1+1.5", "to": "1+6.5", "bottom": 0.3, "top": 4.3}],
        "slabs": [{"top": 4.0, "thickness": 0.2, "outline": [["A", "1"], ["B", "1"], ["B", "2"], ["A", "2"]]}],
    },
}


def _placed_surroundings(pl: dict[str, Any], grids: dict[str, Any]) -> dict[str, Any]:
    """The "surroundings" of a placements file with every grid name turned into metres."""
    num = {str(n).upper(): float(v) for n, v in grids["numbered"]}
    let = {str(n).upper(): float(v) for n, v in grids["lettered"]}
    out = dict(pl.get("surroundings") or {})
    try:
        if "openings" in out:
            out["openings"] = [
                {**o, "wall": str(o["wall"]).upper(), "bottom": float(o["bottom"]), "top": float(o["top"]), **{k: _coord(o[k], num if str(o["wall"]).upper() in let else let, k) for k in ("from", "to")}}
                for o in out["openings"]
            ]
        if "slabs" in out:
            out["slabs"] = [{**s, "top": float(s["top"]), "thickness": float(s.get("thickness") or 0.15), "outline": [[_coord(x, let, "outline"), _coord(z, num, "outline")] for x, z in s["outline"]]} for s in out["slabs"]]
        for k in ("floor_top", "wall_top", "wall_thickness"):
            if out.get(k) is not None:
                out[k] = float(out[k])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"placements surroundings: {e}") from None
    return out


def _coord(v: Any, grid: dict[str, float], what: str) -> float:
    """A number of metres, a grid name ("B"), or a grid name with an offset ("B+1.5", "3-0.2")."""
    if isinstance(v, bool) or v is None:
        raise ValueError(f"{what}: {v!r} is not a position")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().upper()
    if s in grid:
        return grid[s]
    m = re.match(r"^([A-Z0-9]+)\s*([+-]\s*\d+(?:\.\d+)?)$", s)
    if m and m.group(1) in grid:
        return grid[m.group(1)] + float(m.group(2).replace(" ", ""))
    raise ValueError(f"{what}: grid {v!r} is not in the grid list ({', '.join(grid) or 'empty'}); write metres as a number")


def _frame_list(spec: Any, grid: dict[str, float]) -> list[str]:
    names = list(grid)
    out: list[str] = []
    for part in spec if isinstance(spec, list) else str(spec).split(","):
        p = str(part).strip().upper()
        m = re.match(r"^([A-Z0-9]+)\s*-\s*([A-Z0-9]+)$", p)
        if m and m.group(1) in grid and m.group(2) in grid:
            i, j = sorted((names.index(m.group(1)), names.index(m.group(2))))
            out += names[i : j + 1]
        elif p in grid:
            out.append(p)
        else:
            raise ValueError(f"frames: {part!r} is not in the numbered grids")
    return out


def expand_placements(pl: dict[str, Any], engine_grids: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Placements file -> (grids, one entry per piece with metres). Raises ValueError with the member number."""
    grids = {k: (pl.get("grids") or {}).get(k) or engine_grids.get(k) or [] for k in ("numbered", "lettered")}
    num = {str(n).upper(): float(v) for n, v in grids["numbered"]}
    let = {str(n).upper(): float(v) for n, v in grids["lettered"]}
    out = []
    for i, m in enumerate(pl.get("members") or [], 1):
        try:
            for k in ("type", "profile", "from", "to"):
                if not m.get(k):
                    raise ValueError(f"'{k}' is missing")
            ends = []
            for k in ("from", "to"):
                if len(m[k]) != 3:
                    raise ValueError(f"'{k}' must be [across, height, along]")
                ends.append([_coord(m[k][0], let, k), _coord(m[k][1], {}, k), _coord(m[k][2], num, k)])
            shifts = [0.0]
            if m.get("frames"):
                shifts = [num[f] - ends[0][2] for f in _frame_list(m["frames"], num)]
            step = [float(v) for v in m.get("step") or (0, 0, 0)]
            for dz in shifts:
                for n in range(max(1, int(m.get("count") or 1))):
                    a, b = ([round(e[j] + n * step[j] + (dz if j == 2 else 0.0), 3) for j in range(3)] for e in ends)
                    out.append({"type": str(m["type"]), "profile": str(m["profile"]), "a": a, "b": b, "approx": bool(m.get("approx")), "source": str(m.get("source") or ""), "by": "agent"})
        except (ValueError, TypeError, AttributeError) as e:
            raise ValueError(f"placements member {i}: {e}") from None
    return grids, out


def _shape(profile: str, rec: dict[str, Any]) -> dict[str, Any]:
    """Simplified section outline in metres: {"s": kind, "h": depth, "w": width}."""
    p = profile.upper().replace(" ", "")
    half = p.startswith("1/2")
    p = p[3:] if half else p
    nums = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", p)] or [100.0]
    h, w = float(rec.get("H_mm") or 0), float(rec.get("W_mm") or 0)
    if p.startswith("BU"):
        m = re.search(r"W(\d+)(?:/(\d+))?X[\d.]+-F(\d+)", p)
        if m:
            h, w = (float(m.group(1)) + float(m.group(2) or m.group(1))) / 2.0, float(m.group(3))
        kind = "I"
    elif re.search(r"DIA|^RD|ROD|^CHS|^M\d", p):
        kind, h = "O", h if p.startswith("CHS") and h else nums[0]
        w = h
    elif p.startswith("PL"):
        kind, h, w = "R", nums[0], nums[1] if len(nums) > 1 else 200.0
    elif p.startswith("Z"):
        kind, h, w = "Z", nums[0], nums[1] if len(nums) > 1 else 65.0
    elif p.startswith(("PFC", "UPN", "C", "RSC", "CH")):
        kind = "C"
    elif p.startswith(("L", "EA", "UA")):
        kind, h, w = "L", nums[0], nums[1] if len(nums) > 1 else nums[0]
    elif p.startswith(("SHS", "RHS", "TUB", "SH")):
        kind, h, w = "R", nums[0], nums[1] if len(nums) > 1 else nums[0]
    else:
        kind = "I"
    h, w = h or nums[0], w or (nums[1] if len(nums) > 1 else nums[0])
    if half:
        kind, h = "T", h / 2.0
    return {"s": kind, "h": round(min(h, 3000.0) / 1000.0, 4), "w": round(min(w, 3000.0) / 1000.0, 4)}


def _section(p: str, records: dict[str, Any]) -> str:
    return re.sub(r"\s+", "", (lookup_profile(records, p).get("profile") or p).upper())


def build_view(result: dict[str, Any], records: dict[str, Any], placements: dict[str, Any] | None = None) -> dict[str, Any]:
    """Data for the viewer: grids, members, and the part of the take-off that is not shown."""
    from engine.calculator import compute_steel_rows

    rows = result["steel_rows"]
    model = result.get("model") or {"grids": {}, "members": []}
    kg_m = [float(c["unit_wt"]) for c in compute_steel_rows(rows, records)["rows"]]
    if len(kg_m) != len(rows):  # rows without weight are dropped by the calculator: look each one up instead
        kg_m = [float(lookup_profile(records, r["profile"]).get("unit_wt", 0) or 0) for r in rows]

    grids, extra = expand_placements(placements or {}, model.get("grids") or {})
    replaced = {str(t).upper() for t in (placements or {}).get("replace_engine") or []}
    members = [
        {**{k: v for k, v in m.items() if v is not None}, "profile": m.get("profile") or rows[m["row"]]["profile"], "by": "engine"}
        for m in model.get("members") or []
        if (m["row"] is None or m["row"] < len(rows)) and str(m["type"]).upper() not in replaced
    ]

    # one group = member type + section, as in the take-off
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    by_section: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for i, r in enumerate(rows):
        k = (str(r["member_mark"]), _section(r["profile"], records))
        g = groups.setdefault(k, {"type": k[0], "profile": r["profile"], "qty": 0, "m": 0.0, "kg": 0.0, "n": 0, "shown_m": 0.0, "rows": []})
        if not g["rows"]:
            by_section[k[1]].append(k)
        g["qty"] += int(r["qty"])
        g["m"] += r["qty"] * float(r["length_m"])
        g["kg"] += r["qty"] * float(r["length_m"]) * kg_m[i]
        g["rows"].append(i)
    not_in_mto: dict[tuple[str, str], int] = defaultdict(int)
    for m in members + extra:
        sec = _section(m["profile"], records)
        k = (m["type"], sec)
        if k not in groups:
            k = by_section[sec][0] if by_section.get(sec) else None
        length = sum((p - q) ** 2 for p, q in zip(m["a"], m["b"])) ** 0.5
        m["len"] = round(length, 3)
        if k is None:
            not_in_mto[(m["type"], m["profile"])] += 1
            m["status"] = "extra"
        else:
            g = groups[k]
            g["n"] += 1
            g["shown_m"] += length
            m.setdefault("row", g["rows"][0])
        if "row" in m:
            r = rows[m["row"]]
            rem = str(r.get("remarks", ""))
            m["status"] = "review" if "agent review" in rem.lower() else ("check" if re.search(r"CHECK|ASSUMED|default", rem, re.I) else "ok")
            if m.get("beyond"):  # drawn, but more pieces than the take-off has
                m["status"] = "extra"
            m["kg"] = round(kg_m[m["row"]] * (float(r["length_m"]) if m["by"] == "engine" else length), 1)

    missing, over, shown_kg, total_kg = [], [], 0.0, 0.0
    for g in groups.values():
        part = min(1.0, max(g["n"] / g["qty"] if g["qty"] else 0.0, g["shown_m"] / g["m"] if g["m"] else 0.0))
        total_kg += g["kg"]
        shown_kg += part * g["kg"]
        if part < 0.995:
            missing.append({"type": g["type"], "profile": g["profile"], "qty": max(1, round(g["qty"] * (1 - part))), "of": g["qty"], "kg": round(g["kg"] * (1 - part), 1)})
        if g["m"] and g["shown_m"] > 1.05 * g["m"] and g["n"] > g["qty"]:
            over.append({"type": g["type"], "profile": g["profile"], "n": g["n"], "of": g["qty"], "kg": round(g["kg"] * (g["shown_m"] / g["m"] - 1), 1)})
    over += [{"type": t, "profile": p, "n": n, "of": 0, "kg": 0} for (t, p), n in not_in_mto.items()]

    shapes: dict[str, Any] = {}
    out = []
    for m in members + extra:
        p = m["profile"]
        shapes.setdefault(p, _shape(p, lookup_profile(records, p)))
        r = rows[m["row"]] if "row" in m else {}
        out.append(
            {
                "t": m["type"], "p": p, "a": m["a"], "b": m["b"], "l": m["len"], "st": m["status"], "ap": int(m["approx"]), "by": m["by"],
                **{k: m[k] for k in ("u", "k") if k in m},
                "kg": m.get("kg", 0), "src": m["source"] or r.get("drawing_ref", ""), "row": m.get("row", -1) + 1, "rl": r.get("length_m"), "rq": r.get("qty"), "rem": r.get("remarks", ""),
            }
        )
    return {
        "grids": {k: [[str(n), float(v)] for n, v in grids[k]] for k in ("numbered", "lettered")},
        "members": out,
        "shapes": shapes,
        # floors, walls and roof sheeting: for appearance only, never part of any weight
        "env": build_surroundings({**(model.get("surroundings") or {}), **_placed_surroundings(placements or {}, grids)}, members + extra, grids, lambda p: shapes[p]["h"]),
        "missing": sorted(missing, key=lambda g: -g["kg"]),
        "over": over,
        "shown_kg": round(shown_kg, 1),
        "total_kg": round(total_kg, 1),
    }


def write_html(view: dict[str, Any], path: str) -> None:
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "viewer")
    with open(os.path.join(here, "viewer.html"), encoding="utf-8") as f:
        page = f.read()
    with open(os.path.join(here, "three.min.js"), encoding="utf-8") as f:
        three = f.read()
    data = json.dumps(view, separators=(",", ":"), default=str).replace("<", "\\u003c")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page.replace("/*THREE*/", three).replace("/*DATA*/null", data))
