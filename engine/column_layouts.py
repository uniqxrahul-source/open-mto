"""Columns from a COLUMN LAYOUT sheet: marks (SC1, SC2 ...) on the grid and a COLUMN SCHEDULE table on the same sheet.

One mark inside the grid is one column. Its height is read, in this order, from
1. a section of the same building that shows the mark at the same grid. The section's scale comes from its own grid
   bubbles, because sections are often drawn at another scale than the sheet;
2. the written roof or floor level (marked ASSUMED);
3. nothing: a default, marked NOT FOUND so that the user is asked.
"""
from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from typing import Any, Callable

DEFAULT_HEIGHT = 7.6
_LEVEL = re.compile(r"\+\s*(\d{1,2}\.\d{1,3})")


def building_of(layout: str) -> str:
    """Drawing file a sheet comes from: one file is one building."""
    return re.sub(r"\s+P\d+$", "", layout)


def _mark_in(t: str, marks: dict[str, str]) -> str | None:
    """The steel mark in a label: "SC1", "(UC1)", or "(UC1/C1)" where C1 is the concrete column beside it."""
    t = t.strip().upper()
    if not re.fullmatch(r"\(?\s*[A-Z]{1,3}\d{1,2}(?:\s*/\s*[A-Z]{1,3}\d{1,2})*\s*\)?", t):
        return None
    hits = [q for q in re.findall(r"[A-Z]{1,3}\d{1,2}", t) if q in marks]
    return hits[0] if len(hits) == 1 else None


def _grid_name(t: str) -> str:
    t = t.strip().upper()
    return str(int(t)) if t.isdigit() else t


def _bubble_rows(texts: list[tuple[float, float, str]], known: dict[str, float], u: float) -> list[list[tuple[float, float, str]]]:
    """Rows of grid bubbles across a sheet (same height, different names)."""
    rows: list[list[tuple[float, float, str]]] = []
    for x, y, t in sorted(((x, y, _grid_name(t)) for x, y, t in texts if _grid_name(t) in known), key=lambda k: -k[1]):
        for r in rows:
            if abs(r[0][1] - y) * u <= 0.4:
                r.append((x, y, t))
                break
        else:
            rows.append([(x, y, t)])
    return [r for r in rows if len({t for _, _, t in r}) >= 2 and len({t for _, _, t in r}) == len(r)]


def _fit(row: list[tuple[float, float, str]], known: dict[str, float]) -> tuple[float, float] | None:
    """metres on the plan = a + b * x on the section; None when the bubbles do not agree with the plan's grid."""
    pts = sorted((x, known[t]) for x, _, t in row)
    if pts[-1][0] - pts[0][0] <= 0:
        return None
    b = (pts[-1][1] - pts[0][1]) / (pts[-1][0] - pts[0][0])
    a = pts[0][1] - b * pts[0][0]
    return (a, b) if b and all(abs(a + b * x - m) <= 0.3 for x, m in pts) else None


def section_heights(ctx: dict[str, Any], families: list[dict[str, float]], marks: set[str]) -> list[dict[str, Any]]:
    """Columns drawn on the sections of one sheet: mark, place along the section (m on the plan), height (m)."""
    u, out = ctx["unit_to_m"], []
    ups = [s for s in ctx["struct_segs"] if abs(s[2] - s[0]) <= 0.01 * abs(s[3] - s[1])]
    for fam, known in enumerate(families):
        rows = _bubble_rows(ctx["texts"], known, u)
        for row in rows:
            fit = _fit(row, known)
            if not fit:
                continue
            a, b = fit
            k, top = abs(b), row[0][1]
            x0, x1 = min(p[0] for p in row) - 3.0 / k, max(p[0] for p in row) + 3.0 / k
            floor = max((r[0][1] for r in rows if r[0][1] < top - 1.0 / k and any(x0 <= p[0] <= x1 for p in r)), default=float("-inf"))
            inside = lambda x, y: x0 <= x <= x1 and floor < y < top
            levels = [(y, float(m.group(1))) for x, y, t in ctx["texts"] if floor < y < top and x0 - 6.0 / k <= x <= x1 + 6.0 / k for m in [_LEVEL.search(t)] if m]
            title = next((t for x, y, t in sorted(ctx["texts"], key=lambda q: -q[1]) if inside(x, y) and re.search(r"\bSECTION\b.*\bGRID\s*\w+", t, re.I)), "")
            m_g = re.search(r"\bGRID\s*(\w+)", title, re.I)
            lines = [((s[0] + s[2]) / 2.0, min(s[1], s[3]), max(s[1], s[3])) for s in ups if abs(s[3] - s[1]) * k >= 1.5 and inside(s[0], max(s[1], s[3]))]
            for tx, ty, raw in ctx["texts"]:
                mk = raw.strip().upper()
                if mk not in marks or not inside(tx, ty):
                    continue
                best = None
                near = [q for q in lines if abs(q[0] - tx) * k <= 1.3 and q[1] - 0.5 / k <= ty <= q[2] + 0.5 / k]
                for i, p in enumerate(near):
                    for q in near[i + 1:]:  # the two outer lines of one column: as long as each other, one section depth apart
                        if 0.1 <= abs(p[0] - q[0]) * k <= 0.45 and abs(p[1] - q[1]) * k <= 0.1 and abs(p[2] - q[2]) * k <= 0.1:
                            d = abs((p[0] + q[0]) / 2.0 - tx)
                            if best is None or d < best[0]:
                                best = (d, (p[0] + q[0]) / 2.0, min(p[1], q[1]), max(p[2], q[2]))
                if not best:
                    continue
                _, cx, foot, head = best
                height, how = (head - foot) * k, "drawn on the section"
                if levels:
                    ly, lv = min(levels, key=lambda q: abs(q[0] - head))
                    if lv + (foot - ly) * k > 0.6:  # the column is cut off below: count from 0.00 to its top
                        height, how = lv + (head - ly) * k, "from 0.00 to its top at the written level"
                if height >= 1.5:
                    out.append({"mark": mk, "fam": fam, "at": a + b * cx, "h": round(height, 3), "how": how, "grid": _grid_name(m_g.group(1)) if m_g else ""})
    return out


def _levels(sheets: list[dict[str, Any]]) -> tuple[float | None, float | None]:
    """Written roof level and the highest floor level below it."""
    roof, floors = [], []
    for c in sheets:
        for _, _, t in c["texts"]:
            m = _LEVEL.search(t)
            if not m:
                continue
            v = float(m.group(1))
            if re.search(r"\bROOF\b", t, re.I):
                roof.append(v)
            elif v >= 2.0 and not re.search(r"CANOPY|PARAPET", t, re.I):
                floors.append(v)
    top = max(roof, default=None)
    floors += [v for v in roof if top and v < 0.75 * top]
    return top, max((v for v in floors if top is None or v < 0.75 * top), default=None)


def column_layout_rows(contexts: list[dict[str, Any]], read_table: Callable[..., Any], records: dict[str, Any], weight: Callable[[str], float], sizes: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """`sizes` = mark -> section given by the user or read from the picture, for tables that hold no readable text."""
    from engine.grid_geometry import detect_grids

    rows: list[dict[str, Any]] = []
    notes: list[str] = []
    counted: dict[tuple[str, tuple[str, ...]], list[tuple[str, float, float]]] = defaultdict(list)
    for ctx in contexts:
        if ctx["role"] == "ANCHOR_PLAN" or not any(re.search(r"\bCOLUMNS?\s+LAYOUT\b", t[2], re.I) for t in ctx["texts"]):
            continue
        marks, tables = read_table(ctx, records, r"\bCOLUMN\s+SCHEDULE\b")
        if not marks:  # no table here: marks named on another sheet of the file ("UC1 254X254X73" on a base detail)
            named = ctx.get("named_marks") or {}
            marks = {k: v for k, v in named.items() if any(_mark_in(t[2], {k: v}) for t in ctx["texts"])}
        steel = {q for t in ctx["texts"] for q in re.findall(r"\b(?:UC|UB|SC)\d{1,2}\b", t[2].upper()) if _mark_in(t[2], {q: ""})}
        marks = {**marks, **{k: v for k, v in (sizes or {}).items() if any(_mark_in(t[2], {k: v}) for t in ctx["texts"])}}
        if not marks and not steel:
            continue
        marks = {**{k: "" for k in steel}, **marks}  # "" = a steel column whose size is not readable text
        u, lay = ctx["unit_to_m"], ctx["layout"]
        grids = detect_grids({**ctx, "texts": [t for t in ctx["texts"] if not _mark_in(t[2], marks)]})
        if not grids or not grids["let"]:
            notes.append(f"{ctx['display_title']}: column schedule read, but no grid found - count the columns by hand.")
            continue
        num, let = [(grids.get("prefix", "") + str(n), p) for n, p in grids["num"]], [(str(n), p) for n, p in grids["let"]]
        across, up = (let, num) if grids["num_axis"] == "y" else (num, let)  # grids by their x, grids by their y
        m = 3.0 / u  # small columns (stairs, canopies) stand a little outside the last grid
        box = (min(p for _, p in across) - m, min(p for _, p in up) - m, max(p for _, p in across) + m, max(p for _, p in up) + m)
        places: list[tuple[float, float, str]] = []
        for x, y, t in ctx["texts"]:
            mk = _mark_in(t, marks)
            if not mk or any(q[1] <= x <= q[3] and q[2] <= y <= q[4] for q in tables):
                continue
            if box[0] <= x <= box[2] and box[1] <= y <= box[3] and not any(k == mk and abs(x - a) * u < 0.3 and abs(y - b) * u < 0.3 for a, b, k in places):
                places.append((x, y, mk))
        # the ground floor and the upper floor layout show the same column: count it on the first one
        x00, y00 = min(p for _, p in across), min(p for _, p in up)
        before = counted[(building_of(lay), tuple(sorted(n for n, _ in [*across, *up])))]
        here_again = [p for p in places if any(k == p[2] and abs((p[0] - x00) * u - a) < 1.0 and abs((p[1] - y00) * u - b) < 1.0 for k, a, b in before)]
        if here_again:
            notes.append(f"{ctx['display_title']}: {len(here_again)} columns are the ones counted on an earlier column layout - not counted again.")
            places = [p for p in places if p not in here_again]
        before.extend((k, (x - x00) * u, (y - y00) * u) for x, y, k in places)
        unsized = Counter(k for _, _, k in places if not marks[k])
        if unsized:
            lst = ", ".join(f"{k} x{n}" for k, n in sorted(unsized.items()))
            example = ", ".join(f'"{k}": "<section>"' for k in sorted(unsized))
            notes.append(
                f"{ctx['display_title']}: COLUMNS NOT IN THE TOTAL - {lst} counted, but no readable text gives their size. Look at the column and base details, "
                f'then run again with --assumptions holding {{"mark_sizes": {{{example}}}}}.'
            )
            places = [p for p in places if marks[p[2]]]
        if not places:
            continue
        others = [c for c in contexts if c is not ctx and building_of(c["layout"]) == building_of(lay)]
        families = [{n: p * u for n, p in across}, {n: p * u for n, p in up}]
        seen = [h for c in others for h in section_heights(c, families, set(marks))]
        roof, floor = _levels(others)
        on_roof = {t[2].strip().upper() for c in others if c["role"] == "ROOF" for t in c["texts"]}
        heaviest = max(weight(p) for p in marks.values() if p)

        def height(x: float, y: float, mk: str) -> tuple[float, str]:
            here = (x * u, y * u)
            hits = [h for h in seen if h["mark"] == mk and abs(h["at"] - here[h["fam"]]) <= 0.7]
            if hits:
                # the nearest section: how far its grid line is from this column, then how far along it
                def far(h: dict[str, Any]) -> tuple[float, float]:
                    line = families[1 - h["fam"]].get(h["grid"])
                    return (round(abs(line - here[1 - h["fam"]]), 1) if line is not None else 1e3, abs(h["at"] - here[h["fam"]]))

                h = min(hits, key=far)
                return h["h"], f"height {h['how']}" + (f" at grid {h['grid']}" if h["grid"] else "")
            same = [h["h"] for h in seen if h["mark"] == mk]
            if same:
                return round(statistics.median(same), 3), "height of this mark on another grid's section, ASSUMED"
            low = mk not in on_roof and weight(marks[mk]) < heaviest
            if low and floor:
                return floor, f"height ASSUMED to the floor level +{floor:.2f} (mark not shown at the roof), check"
            if roof and not low:
                return roof, f"height ASSUMED to the written roof level +{roof:.2f}, check"
            return DEFAULT_HEIGHT, f"height NOT FOUND on the drawings - default {DEFAULT_HEIGHT} m ASSUMED, ask the user"

        groups: dict[tuple[str, float, str], list[tuple[float, float]]] = defaultdict(list)
        for x, y, mk in places:
            h, how = height(x, y, mk)
            key = next((q for q in groups if q[0] == mk and q[2] == how and abs(q[1] - h) <= 0.03), (mk, h, how))
            groups[key].append((x, y))
        for (mk, h, how), pts in sorted(groups.items()):
            rows.append(
                {
                    "drawing_ref": ctx["display_title"], "member_mark": "Column", "profile": marks[mk], "grade": "S355",
                    "qty": len(pts), "length_m": h, "remarks": f"Mark {mk} x{len(pts)} counted on the column layout; {how}",
                    "at": {"sheet": lay, "on": "ground", "pts": pts},
                }
            )
        count = Counter(k for _, _, k in places)
        notes.append(f"{ctx['display_title']}: {len(places)} columns counted from marks (" + ", ".join(f"{k}={marks[k]} x{count[k]}" for k in sorted(count)) + ").")
    return rows, notes
