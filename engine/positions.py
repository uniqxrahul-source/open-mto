"""Where each member stands in the building, for the 3D view (`mto.py view3d`).

The take-off steps leave the drawn lines / points they counted on each row (`row["at"]`, drawing
units). This module moves them into one building system, in metres:

    x = across the building (lettered grids), y = height, z = along the building (numbered grids)

Sheets are tied together by their grid bubbles, heights by the levels written on the elevations
("EAVE LEVEL (+8.00M.)"). Nothing is invented: a member whose position cannot be read is simply
not placed, and `view3d` lists it. A position that rests on a rule is marked `approx`.
It never changes a quantity, a length or a weight.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from typing import Any

from engine.catalog import lookup_profile
from engine.grid_geometry import detect_grids
from engine.positions_details import PER_COLUMN, callout_joints, drawn_struts, find_joints, joint_plates, place_stair, stair_flights, step_chains
from engine.surroundings import read_surroundings, slab_thickness

Point = tuple[float, float, float]


def _grid_lines(ctx: dict[str, Any], coord: int, across: float, at: dict[str, float]) -> dict[str, float]:
    """The drawn grid line of each bubble in a row (`at`: label -> text position, `across`: where the row
    lies). Bubble text starts beside its line, always by about the same distance. {} when not drawn."""
    u = ctx["unit_to_m"]
    segs = [tuple(q[:4]) for q in ctx.get("struct_segs", [])] + [tuple(q[:4]) for q in ctx.get("long_segs", [])]
    found: list[tuple[float, str]] = []
    for q in segs:
        a, b = sorted((q[1 - coord] * u, q[3 - coord] * u))
        # a grid line is long and starts at its bubble
        if b - a < 3.0 or abs(q[coord] - q[coord + 2]) * u > 0.02 or min(abs(a - across), abs(b - across)) > 2.5:
            continue
        found += [(q[coord] * u - x, t) for t, x in at.items() if abs(q[coord] * u - x) <= 0.9]
    best: tuple[int, float, dict[str, float]] = (0, 0.0, {})
    for d, _ in found:
        near: dict[str, float] = {}
        for e, t in found:
            if abs(e - d) <= 0.2 and abs(e - d) < abs(near.get(t, 9.0) - d):
                near[t] = e
        spread = -sum(abs(e - d) for e in near.values())
        if (len(near), spread) > best[:2]:
            best = (len(near), spread, near)
    if best[0] < max(3, 0.6 * len(at)):
        return {}
    return {t: at[t] + e for t, e in best[2].items()}


def _on_lines(ctx: dict[str, Any], coord: int, across: float, at: dict[str, float]) -> dict[str, float]:
    """`at` moved from the bubble text to the grid lines (unchanged when no lines are drawn)."""
    ln = _grid_lines(ctx, coord, across, at)
    shift = statistics.median(ln[t] - at[t] for t in ln) if ln else 0.0
    return {t: ln.get(t, x + shift) for t, x in at.items()}


def _master_grid(ctxs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The plan sheet with the most complete, evenly readable grid sets the building axes."""
    best, best_n = None, 0
    for c in ctxs:
        if c["role"] in ("ELEVATION", "DETAIL", "STAIRCASE"):
            continue
        g = detect_grids(c)
        if not g or len(g["num"]) < 3:
            continue
        u = c["unit_to_m"]
        steps = [(b[1] - a[1]) * u for a, b in zip(g["num"], g["num"][1:])]
        # real bays all run the same way and are metres long (stair step numbers are not)
        if min(abs(s) for s in steps) < 1.0 or len({s > 0 for s in steps}) != 1:
            continue
        n = len(g["num"]) + 2 * len(g["let"])
        if n > best_n:
            sign = 1.0 if steps[0] > 0 else -1.0
            best_n = n
            num_c = 1 if g["num_axis"] == "y" else 0

            def lined(pairs: list[tuple[Any, float]], coord: int, ctx: dict[str, Any] = c, m: float = u) -> dict[str, float]:
                pos = {str(k): p * m for k, p in pairs}
                row = [q[1 - coord] * m for q in ctx["texts"] for k, p in pairs if q[2].strip().upper().lstrip("0") == str(k) and abs(q[coord] - p) * m < 0.05]
                return _on_lines(ctx, coord, statistics.median(row), pos) if row else pos

            num, let = lined([(g.get("prefix", "") + str(k), p) for k, p in g["num"]], num_c), lined(g["let"], 1 - num_c)
            n0, l0 = next(iter(num.values())), next(iter(let.values()), 0.0)
            best = {
                "num": {k: round((p - n0) * sign, 3) for k, p in num.items()},
                "let": {k: round(p - l0, 3) for k, p in let.items()},
                "sheet": c["layout"],
                "axis": num_c,
                "zero": (n0, sign),
            }
    return best


def _grid_rows(ctx: dict[str, Any], labels: dict[str, float], coord: int, min_labels: int = 3) -> list[tuple[float, float, float]]:
    """Rows of grid bubbles running along `coord` (0 = x, 1 = y) that fit the building grid.
    Returns (position of the row across, offset, sign): building = sign * drawing_m + offset."""
    u = ctx["unit_to_m"]
    pts = []
    for q in ctx["texts"]:
        t = q[2].strip().upper()
        t = t.lstrip("0") or t
        if t in labels:
            pts.append((q[coord] * u, q[1 - coord] * u, t))
    lines: list[list[tuple[float, float, str]]] = []
    for p in sorted(pts, key=lambda k: k[1]):
        if lines and p[1] - lines[-1][-1][1] <= 0.5:
            lines[-1].append(p)
        else:
            lines.append([p])
    out = []
    for ln in lines:
        best: tuple[int, float, float] = (0, 0.0, 1.0)
        for sign in (1.0, -1.0):
            offs = [(labels[t] - sign * along, t) for along, _, t in ln]
            for o, _ in offs:
                fit = [(v, t) for v, t in offs if abs(v - o) <= 0.45]
                n = len({t for _, t in fit})
                if n > best[0]:
                    best = (n, statistics.median(v for v, _ in fit), sign)
        if best[0] >= min(min_labels, len(labels)):
            _, off, sign = best
            across = statistics.median(p[1] for p in ln)
            at = {t: along for along, _, t in ln if abs(labels[t] - sign * along - off) <= 0.45}
            lined = _grid_lines(ctx, coord, across, at)
            if lined:
                off = statistics.median(labels[t] - sign * x for t, x in lined.items())
            out.append((across, off, sign))
    return out


def _levels(ctx: dict[str, Any]) -> list[float]:
    """Heights of the +/-0.00 line of every view on an elevation sheet (drawing metres), from the
    written levels. One view gives several agreeing figures; a single stray figure is not used. A level
    note repeated along the sheet may stand beside its line, so different levels that agree count first.
    The text stands above the line it belongs to: where three or more different levels point at lines that
    give one and the same 0.00, those lines are used instead of the text."""
    u = ctx["unit_to_m"]
    zero = []
    flat = [(min(s[0], s[2]) * u, max(s[0], s[2]) * u, s[1] * u) for s in ctx.get("struct_segs", []) if abs(s[1] - s[3]) * u < 0.01]
    lines: list[tuple[float, str]] = []  # 0.00 according to each level line near a note, and the level it says
    for x, y, t in ctx["texts"]:
        if len(t) > 60:
            continue
        for m in re.finditer(r"\(?\s*\+\s*(\d{1,2}\.\d{1,3})\s*M?\b", t.upper()):
            v = float(m.group(1))
            zero.append((y * u - v, m.group(1)))
            lines += [(ly - v, m.group(1)) for x0, x1, ly in flat if x0 - 3.0 <= x * u <= x1 + 3.0 and -1.2 <= ly - y * u <= 0.1]
    out: list[float] = []
    zero.sort()
    while zero:
        grp = [z for z in zero if z[0] - zero[0][0] <= 0.5]
        if len(grp) >= 2:
            agree = max(([q for q in grp if abs(q[0] - z[0]) <= 0.05] for z in grp), key=lambda k: (len({q[1] for q in k}), len(k)))
            z0 = statistics.median(q[0] for q in (agree if len({q[1] for q in agree}) >= 2 else grp))
            near = [q for q in lines if -1.2 <= q[0] - z0 <= 0.1]
            votes = sorted(((len({q[1] for q in near if abs(q[0] - c) <= 0.015}), c) for c in {round(q[0], 3) for q in near}), reverse=True)
            best = [c for n, c in votes if n == votes[0][0]]
            if votes and votes[0][0] >= 3 and max(best) - min(best) <= 0.05:
                z0 = statistics.median(best)
            out.append(z0)
        zero = zero[len(grp):]
    return out


def _zero_below(zeros: list[float], ys: list[float]) -> float | None:
    """The +/-0.00 line of the view that holds a line drawn at these heights."""
    under = [z for z in zeros if z <= min(ys) + 1.0]
    return max(under) if under and max(ys) - max(under) <= 40.0 else None


def _title_grids(title: str) -> list[str]:
    """Grid names in a view title: 'FRAME @ GRID (3 TO 8)' -> 3..8, '@ GL. 4,5,13' -> 4, 5, 13, '@ GL. G' -> G."""
    m = re.search(r"@\s*(?:GL\.?|GRIDS?)\s*\(?\s*([A-Z0-9,&\-\s.]+)", title.split("[")[0].upper())
    if not m:
        return []
    out: list[str] = []
    for part in re.split(r"[,&\s]+", re.sub(r"\s*(?:\bTO\b|-)\s*", "-", m.group(1).strip(" ."))):
        r = re.match(r"^(\d+)-(\d+)$", part)
        if r:
            out += [str(n) for n in range(int(r.group(1)), int(r.group(2)) + 1)]
        elif re.fullmatch(r"\d{1,2}|[A-Z]\d?", part):
            out.append(part)
    return out


def _depth(profile: str, records: dict[str, Any]) -> float:
    """Section depth in metres."""
    from engine.view3d import _shape

    return float(_shape(profile, lookup_profile(records, profile))["h"])


def _top_face(ctx: dict[str, Any], s: tuple[float, ...], depth: float) -> float | None:
    """How far (metres) the member's top face lies above the drawn line `s`. A member is drawn as two
    parallel lines and its label sits near either one; None when it is drawn as a single line."""
    u = ctx["unit_to_m"]
    dx = s[2] - s[0]
    if abs(dx) < 1e-6:
        return None
    slope, mid = (s[3] - s[1]) / dx, (s[0] + s[2]) / 2.0
    gaps = []
    for q in ctx.get("struct_segs", []):
        qx = q[2] - q[0]
        if abs(qx) * u < 1.0 or not min(q[0], q[2]) <= mid <= max(q[0], q[2]) or abs((q[3] - q[1]) / qx - slope) > 0.01:
            continue
        gap = (q[1] + (mid - q[0]) * (q[3] - q[1]) / qx - (s[1] + (mid - s[0]) * slope)) * u
        if 0.5 * depth <= abs(gap) <= 1.15 * depth:
            gaps.append(gap)
    if not gaps:
        return None
    return max(0.0, min(gaps, key=abs))  # other face above: that is the top; below: the line itself is


def _height_on(segs: list[tuple[Point, Point]], x: float) -> float | None:
    """Highest rafter line above x in one frame."""
    best = None
    for a, b in segs:
        lo, hi = (a, b) if a[0] <= b[0] else (b, a)
        if lo[0] - 0.6 <= x <= hi[0] + 0.6 and hi[0] - lo[0] > 0.5:
            f = min(1.0, max(0.0, (x - lo[0]) / (hi[0] - lo[0])))
            y = lo[1] + f * (hi[1] - lo[1])
            best = y if best is None or y > best else best
    return best


class ColumnLines:
    """The column lines measured on the frame elevations, by section and place across the building."""

    def __init__(self, ctxs: list[dict[str, Any]], grid: dict[str, Any], column_lines: dict[str, list[tuple[str, tuple[float, ...]]]] | None) -> None:
        by_sheet = {c["layout"]: c for c in ctxs}
        self.lines: dict[str, list[tuple[float | None, float, float]]] = defaultdict(list)  # profile -> (x, foot, top)
        cache: dict[str, tuple[list[float], list[tuple[float, float, float]]]] = {}
        for prof, drawn in (column_lines or {}).items():
            for sheet, s in drawn:
                c = by_sheet[sheet]
                u = c["unit_to_m"]
                if sheet not in cache:
                    cache[sheet] = (_levels(c), _grid_rows(c, grid["let"], 0) if grid["let"] else [])
                zeros, rows_x = cache[sheet]
                ys = sorted((s[1] * u, s[3] * u))
                base = _zero_below(zeros, ys)
                if base is None or not -1.5 <= ys[0] - base <= 1.5:
                    continue
                x = None
                if rows_x:
                    _, off, sign = min(rows_x, key=lambda b: abs(b[0] - statistics.mean(ys)))
                    x = sign * (s[0] + s[2]) / 2.0 * u + off
                self.lines[prof].append((x, ys[0] - base, ys[1] - base))
        feet = [q[1] for v in self.lines.values() for q in v]
        self.foot = statistics.median(feet) if feet else 0.0
        self.tall = [q for v in self.lines.values() for q in v if q[0] is not None and q[2] - q[1] >= 5.0]

    def at(self, profile: str, x: float, length: float) -> tuple[float, float] | None:
        """(foot, top) of the line drawn for this section at x. A column without its own line takes that
        of a full-height column beside it. `length` is the section's average, so 20 % either way is allowed."""
        own = [q for q in self.lines.get(profile, []) if q[0] is not None]
        for src in (own, self.tall):
            pool = [q for q in src if abs(q[0] - x) <= 1.2 and abs(q[2] - q[1] - length) <= 0.2 * length]
            if pool:
                near = min(abs(q[0] - x) for q in pool)
                same = [q for q in pool if abs(q[0] - x) <= near + 0.3]
                return statistics.median(q[1] for q in same), statistics.median(q[2] for q in same)
        return None


def column_length_finder(ctxs: list[dict[str, Any]], column_lines: dict[str, list[tuple[str, tuple[float, ...]]]]):
    """f(sheet, mark point, profile, average length) -> length drawn for the column at that place, or
    None when it cannot be told (no readable lettered grids, no line there)."""
    grid = _master_grid(ctxs) if column_lines else None
    if not grid or not grid["let"]:
        return lambda sheet, pt, profile, average: None
    drawn = ColumnLines(ctxs, grid, column_lines)
    by_sheet = {c["layout"]: c for c in ctxs}
    axes: dict[str, tuple[int, float, float] | None] = {}

    def find(sheet: str, pt: tuple[float, float], profile: str, average: float) -> float | None:
        if sheet not in axes:
            axes[sheet] = None
            for k in (0, 1):
                rows = _grid_rows(by_sheet[sheet], grid["let"], k)
                if rows:
                    axes[sheet] = (k, rows[0][1], rows[0][2])
                    break
        if axes[sheet] is None:
            return None
        k, off, sign = axes[sheet]
        x = sign * pt[k] * by_sheet[sheet]["unit_to_m"] + off
        gx = min(grid["let"].values(), key=lambda g: abs(g - x))  # the mark is written beside its column
        ft = drawn.at(profile, gx if abs(gx - x) <= 1.6 else x, average)
        return round(ft[1] - ft[0], 3) if ft else None

    return find


def _drawn_bend(a: Point, b: Point, plan: list[tuple[float, float, float, float]], others: list[float]) -> tuple[float, float] | None:
    """An elevation shows a frame straight even when it is bent on plan. If the roof plan draws this
    rafter (same ends across the building) off its grid line, return its two positions along the building."""
    lo, hi = sorted((a[0], b[0]))
    fits = []
    for x0, z0, x1, z1 in plan:
        if x0 > x1:
            x0, z0, x1, z1 = x1, z1, x0, z0
        if abs(x0 - lo) <= 0.35 and abs(x1 - hi) <= 0.35:
            fits.append((z0, z1))
    if any(abs(z0 - a[2]) <= 0.5 and abs(z1 - a[2]) <= 0.5 for z0, z1 in fits):
        return None  # drawn on its grid line
    fits = [f for f in fits if abs(sum(f) / 2.0 - a[2]) <= 8.0 and not any(abs(f[0] - o) <= 0.5 and abs(f[1] - o) <= 0.5 for o in others)]
    if not fits:
        return None
    first = min(fits, key=lambda f: abs(sum(f) / 2.0 - a[2]))
    pair = [f for f in fits if abs(f[0] - first[0]) <= 0.5 and abs(f[1] - first[1]) <= 0.5]  # both flange edges
    z = (statistics.mean({round(f[0], 3) for f in pair}), statistics.mean({round(f[1], 3) for f in pair}))
    return z if a[0] <= b[0] else (z[1], z[0])


def _z_at(seg: tuple[Point, Point], x: float) -> float:
    """Position along the building of a rafter at x (it changes with x on a bent frame)."""
    a, b = seg
    f = min(1.0, max(0.0, (x - a[0]) / (b[0] - a[0]))) if abs(b[0] - a[0]) > 0.01 else 0.0
    return a[2] + f * (b[2] - a[2])


class _Roof:
    """Rafter height at any point, from the rafters already placed on the frames."""

    def __init__(self, members: list[dict[str, Any]], column_lengths: list[float]) -> None:
        self.frames: dict[Any, list[tuple[Point, Point]]] = defaultdict(list)  # top faces
        self.depth = statistics.median([m["h"] for m in members if m["type"] == "Rafter"] or [0.0])
        for m in members:
            if m["type"] in ("Rafter", "Beam") and m["on"] == "elevation" and m.get("frame") is not None and max(m["a"][1], m["b"][1]) > 0:
                top = [(e[0], e[1] + m["h"] / 2.0, e[2]) for e in (m["a"], m["b"])]
                self.frames[m["frame"]].append((top[0], top[1]))
        tops = [max(m["a"][1], m["b"][1]) for m in members if m["type"] == "Column"]
        # no column placed: the typical counted column gives an approximate flat roof
        self.flat = statistics.median(tops) if tops else (statistics.median(column_lengths) if column_lengths else None)

    def at(self, x: float, z: float) -> tuple[float, bool] | None:
        """(height of the rafter top, approx) or None when nothing is known about the roof."""
        best = None
        for segs in self.frames.values():
            y = _height_on(segs, x)
            if y is not None:
                gap = min(abs(_z_at(s, x) - z) for s in segs if min(s[0][0], s[1][0]) - 0.6 <= x <= max(s[0][0], s[1][0]) + 0.6)
                if best is None or gap < best[0]:
                    best = (gap, y)
        if best:
            return best[1], best[0] > 0.5
        return (self.flat, True) if self.flat is not None else None


def locate_members(
    rows: list[dict[str, Any]],
    ctxs: list[dict[str, Any]],
    records: dict[str, Any],
    column_lines: dict[str, list[tuple[str, tuple[float, ...]]]] | None = None,
) -> dict[str, Any]:
    """Place every row member whose position is drawn. Returns {"grids", "members"}; a member is
    {"row": index in rows, "type", "a": [x, y, z], "b": [x, y, z], "approx": bool, "source"}."""
    raw = [(i, r, r.pop("at", None)) for i, r in enumerate(rows)]
    grid = _master_grid(ctxs)
    if not grid:
        return {"grids": {"numbered": [], "lettered": []}, "members": []}
    by_sheet = {c["layout"]: c for c in ctxs}
    members: list[dict[str, Any]] = []
    depth = [_depth(r["profile"], records) for r in rows]

    def add(i: int, r: dict[str, Any], on: str, a: Point, b: Point, approx: bool = False, **shape: Any) -> None:
        members.append({**shape, "row": i, "type": r["member_mark"], "on": on, "h": depth[i] if i is not None else 0.0, "a": a, "b": b, "approx": approx, "source": r["drawing_ref"]})

    # --- plan sheets: drawing point -> (x, z)
    plans: dict[str, Any] = {}

    def plan_xz(sheet: str):
        if sheet not in plans:
            c = by_sheet[sheet]
            u = c["unit_to_m"]
            plans[sheet] = None
            for num_c, let_c in ((1, 0), (0, 1)):
                nr = _grid_rows(c, grid["num"], num_c)
                lr = _grid_rows(c, grid["let"], let_c) if grid["let"] else []
                if nr and lr:
                    (_, zo, zs), (_, xo, xs) = nr[0], lr[0]
                    plans[sheet] = lambda p, n=num_c, k=let_c: (xs * p[k] * u + xo, zs * p[n] * u + zo)
                    break
                if not grid["let"] and sheet == grid["sheet"] and num_c == grid["axis"]:
                    # no readable letters: the roof's own left edge is x = 0 (only this sheet can be placed)
                    z0, zs = grid["zero"]
                    all_x = [s[let_c] * u for _, _, at in raw if at and at.get("sheet") == sheet for s in at.get("segs", [])]
                    x0 = min(all_x) if all_x else 0.0
                    plans[sheet] = lambda p, n=num_c, k=let_c: (p[k] * u - x0, zs * (p[n] * u - z0))
                    break
        return plans[sheet]

    # --- elevations first: columns and rafters give the heights for the roof
    floor: list[float] = []
    for c in ctxs:
        for _, _, t in c["texts"]:
            m = re.search(r"\+\s*(\d{1,2}\.\d+)\s*M", t.upper())
            if m and len(t) <= 60 and re.search(r"MEZZ|S\.S\.L|LEV\.", t.upper()) and float(m.group(1)) >= 1.5:
                floor.append(float(m.group(1)))
    floor_y = statistics.mode(floor) if floor else None

    # rafters as drawn on the roof plans, and the grid lines that have a frame of their own
    roof_plan: list[tuple[float, float, float, float]] = []
    for c in ctxs:
        xz = plan_xz(c["layout"]) if c["role"] == "ROOF" else None
        if xz:
            roof_plan += [(*xz(q[:2]), *xz(q[2:4])) for q in c.get("struct_segs", []) if math.dist(q[:2], q[2:4]) * c["unit_to_m"] >= 5.0]
    framed = sorted({grid["num"][f] for _, _, at in raw if at and at["on"] == "elevation" for f in _title_grids(at["view"]) if f in grid["num"]})

    for i, r, at in raw:
        if not at or at["on"] != "elevation" or not at["segs"]:
            continue
        c = by_sheet[at["sheet"]]
        u = c["unit_to_m"]
        frames = _title_grids(at["view"])
        across, along = (grid["let"], grid["num"]) if all(f in grid["num"] for f in frames) else (grid["num"], grid["let"])
        planes = [along[f] for f in frames if f in along]
        bubbles = _grid_rows(c, across, 0) if across else []
        zeros = _levels(c)
        if not planes or not bubbles or not zeros:
            continue
        for s in at["segs"]:
            ym = [s[1] * u, s[3] * u]
            base = _zero_below(zeros, ym)
            if base is None:
                continue
            top = _top_face(c, s, depth[i])
            if top is not None:  # the drawn line is a face: move to the middle of the section
                base -= top - depth[i] / 2.0
            _, off, sign = min(bubbles, key=lambda b: abs(b[0] - statistics.mean(ym)))
            for pl in planes:
                p = [(sign * s[k] * u + off, s[k + 1] * u - base) for k in (0, 2)]
                pts = [(h, y, pl) if across is grid["let"] else (pl, y, h) for h, y in p]
                bend = _drawn_bend(pts[0], pts[1], roof_plan, [z for z in framed if z != pl]) if across is grid["let"] else None
                if bend:
                    pts = [(*e[:2], z) for e, z in zip(pts, bend)]
                add(i, r, "elevation", pts[0], pts[1])
                members[-1]["frame" if across is grid["let"] else "wall"] = pl
                if across is not grid["let"]:
                    # drawn level with the tops of the columns beside it?
                    top_y = max(ym) if top is None else statistics.mean(ym) + top
                    members[-1]["flush"] = any(
                        abs(q[0] - q[2]) * u < 0.02 and abs(max(q[1], q[3]) * u - top_y) <= 0.06 and abs(q[3] - q[1]) * u > 2.0 and min(abs(q[0] - s[0]), abs(q[0] - s[2])) * u <= 1.0
                        for q in c.get("struct_segs", [])
                    )
    bent = [(m["a"], m["b"]) for m in members if "frame" in m and abs(m["a"][2] - m["b"][2]) > 0.05]
    walls = [m for m in members if "wall" in m]

    # --- columns and base plates on the anchor plan; their feet and tops as drawn on the elevations
    drawn_columns = ColumnLines(ctxs, grid, column_lines)
    foot_all = drawn_columns.foot
    for i, r, at in raw:
        if not at or at["on"] != "ground":
            continue
        xz = plan_xz(at["sheet"])
        if not xz:
            continue
        for q in at["pts"]:
            x, z = xz(q)
            # the mark is written beside its column: move it to the grid lines it stands near
            gx = min(grid["let"].values(), key=lambda g: abs(g - x), default=x)
            gz = min(grid["num"].values(), key=lambda g: abs(g - z))
            snap = abs(gx - x) <= 1.6 and abs(gz - z) <= 1.6
            if snap:
                x, z = gx, gz
            elif abs(gx - x) <= 1.6:  # or to the bent frame it carries
                zs = [_z_at(e, gx) for e in bent if min(e[0][0], e[1][0]) - 0.6 <= gx <= max(e[0][0], e[1][0]) + 0.6]
                near_z = min(zs, key=lambda v: abs(v - z), default=None)
                if near_z is not None and abs(near_z - z) <= 1.6:
                    x, z, snap = gx, near_z, True
            shape = {}
            if r["member_mark"] == "Column" and at.get("beside"):
                shape = {"u": (0.0, 0.0, 1.0)}  # its web runs along the wall, like the portal beam
                # the portal column of a compound mark stands along the wall, at the end of its portal beam
                ends = [(abs(w["wall"] - x), abs(e[2] - z), e[2], o[2]) for w in walls for e, o in ((w["a"], w["b"]), (w["b"], w["a"])) if abs(e[2] - z) <= 1.2]
                if ends:
                    _, _, ze, zo = min(ends)
                    z = ze - math.copysign(depth[i] / 2.0, zo - ze)
                    snap = snap and min(ends)[0] <= 0.5
                else:
                    z, snap = z + 0.45, False
            if r["member_mark"] == "Base Plate":
                half = r["length_m"] / 2.0
                add(i, r, "ground", (x - half, foot_all, z), (x + half, foot_all, z), not snap)
                continue
            length = float(r["length_m"])
            ft = drawn_columns.at(r["profile"], x, length)
            foot, top = ft or (foot_all, foot_all + length)
            add(i, r, "ground", (x, foot, z), (x, top, z), not snap or not ft, **shape)

    # a wall beam drawn level with the column tops stays level with the placed columns, also when the wall
    # elevation and the frame elevation write different column heights
    for w in walls:
        tops = [m["b"][1] for m in members if m["type"] == "Column" and abs(m["a"][0] - w["wall"]) <= 0.6 and min(abs(m["a"][2] - w["a"][2]), abs(m["a"][2] - w["b"][2])) <= 1.2]
        if w["flush"] and tops:
            y = statistics.median(tops) - w["h"] / 2.0
            w["approx"] = w["approx"] or abs(y - w["a"][1]) > 0.05
            w["a"], w["b"] = (w["a"][0], y, w["a"][2]), (w["b"][0], y, w["b"][2])

    # --- floor beams under the slab: the written floor level is the top of the slab
    under_slab = slab_thickness(ctxs) or 0.0
    for i, r, at in raw:
        if not at or at["on"] != "floor" or floor_y is None:
            continue
        xz = plan_xz(at["sheet"])
        for s in at["segs"] if xz else []:
            (x0, z0), (x1, z1) = xz(s[:2]), xz(s[2:])
            y = floor_y - under_slab - depth[i] / 2.0
            add(i, r, "floor", (x0, y, z0), (x1, y, z1))

    # --- purlins and bracing at the height of the roof
    roof = _Roof(members, [float(r["length_m"]) for r in rows if r["member_mark"] == "Column"])
    purlins: dict[tuple[float, float], list[tuple[Point, Point]]] = defaultdict(list)
    for i, r, at in raw:
        if not at or at["on"] != "roof":
            continue
        xz = plan_xz(at["sheet"])
        segs = at["segs"] if xz else []
        # purlins sit on the rafter, bracing runs at its middle
        lift = depth[i] / 2.0 if r["member_mark"] == "Purlin" else -roof.depth / 2.0
        qty = int(r["qty"])
        ends = [(xz(s[:2]), xz(s[2:])) for s in segs]
        if segs and r["member_mark"] == "Purlin":
            # the bay counting cuts purlins at the bubble text: those ends belong on the grid line
            g = detect_grids(by_sheet[at["sheet"]])
            nc = 1 if g and g["num_axis"] == "y" else 0
            tol = 0.02 / by_sheet[at["sheet"]]["unit_to_m"]
            cut = {p: grid["num"][n] for k, p in g["num"] for n in [g.get("prefix", "") + str(k)] if n in grid["num"]} if g else {}

            def on_line(p: tuple[float, float], raw_p: float) -> tuple[float, float]:
                return next(((p[0], z) for q, z in cut.items() if abs(q - raw_p) <= tol), p)

            ends = [(on_line(a, s[nc]), on_line(b, s[2 + nc])) for (a, b), s in zip(ends, segs)]
        spread = r["member_mark"] == "Purlin" and len(ends) >= 2 and qty > len(ends)
        if spread:
            # the plan draws only some of the purlins: the counted number, evenly spaced over the bay
            xs = sorted(e[0][0] for e in ends)
            (_, za), (_, zb) = ends[0]
            ends = [((x, za), (x, zb)) for x in (xs[0] + k * (xs[-1] - xs[0]) / (qty - 1) for k in range(qty))]
        done: dict[Any, int] = defaultdict(int)
        for (x0, z0), (x1, z1) in ends:
            h0, h1 = roof.at(x0, z0), roof.at(x1, z1)
            if not h0 or not h1:
                continue
            k = (round(x0, 2), round(z0, 2), round(x1, 2), round(z1, 2))
            side = 0.08 * done[k]  # double rods lie next to each other
            done[k] += 1
            a, b = (x0 + side, h0[0] + lift, z0), (x1 + side, h1[0] + lift, z1)
            shape = {}
            if r["member_mark"] == "Purlin":  # stands square to the roof slope
                s0, s1 = roof.at(x0 - 0.4, z0) or h0, roof.at(x0 + 0.4, z0) or h0
                shape = {"u": (-(s1[0] - s0[0]) / 0.8, 1.0, 0.0)}
            add(i, r, "roof", a, b, spread or h0[1] or h1[1], **shape)
            if r["member_mark"] == "Purlin":
                purlins[(round(min(z0, z1), 1), round(max(z0, z1), 1))].append((a, b))

    # --- sag rods: rule = one line at mid-bay, one rod per purlin gap
    spots = []
    for (z0, z1), ps in sorted(purlins.items()):
        mids = sorted(((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0) for a, b in ps)
        spots += [((p[0], p[1], (z0 + z1) / 2.0), (q[0], q[1], (z0 + z1) / 2.0)) for p, q in zip(mids, mids[1:])]
    for i, r, _ in raw:
        if r["member_mark"] != "Sag Rod":
            continue
        fit = [s for s in spots if abs(s[1][0] - s[0][0] + 0.10 - r["length_m"]) <= 0.12][: int(r["qty"])]
        for s in fit:
            spots.remove(s)
            add(i, r, "roof", s[0], s[1], True)

    _place_details(raw, ctxs, grid, records, members, depth, roof, plan_xz, floor_y, add)

    # never show more pieces than the take-off counted; a stair is shown whole and what is not counted says so
    seen: dict[int, int] = defaultdict(int)
    kept = []
    for m in members:
        if m["row"] is not None:
            seen[m["row"]] += 1
            if m["on"] == "stair" and seen[m["row"]] > int(rows[m["row"]]["qty"]):
                m["beyond"] = True
        if m["row"] is None or m.get("beyond") or seen[m["row"]] <= int(rows[m["row"]]["qty"]):
            for k in ("on", "h", "frame", "wall", "flush"):
                m.pop(k, None)
            if "u" in m:
                m["u"] = [round(v, 3) for v in m["u"]]
            kept.append({**m, "a": [round(v, 3) for v in m["a"]], "b": [round(v, 3) for v in m["b"]]})
    return {
        "grids": {"numbered": [[k, v] for k, v in grid["num"].items()], "lettered": [[k, v] for k, v in grid["let"].items()]},
        "members": kept,
        "surroundings": read_surroundings(ctxs, grid, plan_xz, floor_y, _levels, _grid_rows, _title_grids),
    }


def _place_details(raw, ctxs, grid, records, members, depth, roof, plan_xz, floor_y, add) -> None:
    """Struts, haunches, joint plates, purlin cleats and stairs (see `engine/positions_details.py`).
    All of it rests on a rule for the exact spot, so it is marked approximate."""
    by_sheet = {c["layout"]: c for c in ctxs}
    kinds: dict[str, list[tuple[int, dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    for i, r, at in raw:
        if at:
            kinds[at["on"]].append((i, r, at))

    for i, r, at in kinds["strut"]:
        xz = plan_xz(at["sheet"])
        for s in drawn_struts(by_sheet[at["sheet"]], r["profile"], depth[i]) if xz else []:
            (x0, z0), (x1, z1) = xz(s[:2]), xz(s[2:])
            h0, h1 = roof.at(x0, z0), roof.at(x1, z1)
            if h0 and h1:
                add(i, r, "roof", (x0, h0[0] - depth[i], z0), (x1, h1[0] - depth[i], z1), True)

    joints = find_joints(members)
    haunch: dict[int, float] = {}
    for i, r, at in kinds["haunch"]:
        planes = [grid["num"][f] for f in _title_grids(at["view"]) if f in grid["num"]]
        for j in joints:
            if j["wall"] or not any(abs(j["plane"] - p) < 0.01 for p in planes):
                continue
            length = float(r["length_m"])
            a = (j["p"][0], j["p"][1] - j["h"] / 2.0, j["p"][2])
            haunch[id(j)] = length
            add(i, r, "joint", a, tuple(a[k] + j["d"][k] * length for k in range(3)), True, k="haunch")

    if kinds["joint"]:
        spots = callout_joints(ctxs, grid, joints, _levels, _grid_rows, _title_grids)
        used: dict[tuple[str, int], int] = defaultdict(int)
        for i, r, at in kinds["joint"]:
            js = spots.get(at["detail"], [])
            if r["member_mark"] in PER_COLUMN:
                one = {}
                for j in js:
                    if j["col"] is not None:
                        one.setdefault((round(j["col"]["a"][0], 1), round(j["col"]["a"][2], 1)), j)
                js = list(one.values())
            per = max(1, round(int(r["qty"]) / len(js))) if js else 0
            for j in js:
                done = used[(r["member_mark"], id(j))]
                for a, b, u in joint_plates(r["member_mark"], r["profile"], float(r["length_m"]), done + per, j, haunch.get(id(j), 0.0))[done:]:
                    add(i, r, "joint", a, b, True, u=u)
                used[(r["member_mark"], id(j))] += per

    for i, r, _ in kinds["purlin cleat"]:
        seen = set()
        for m in [m for m in members if m["type"] == "Purlin"]:
            for e in (m["a"], m["b"]):
                on = roof.at(e[0], e[2])
                k = (round(e[0], 1), round(e[2], 1))
                if k in seen or not on or on[1]:
                    continue
                seen.add(k)
                y = e[1] - m["h"] / 2.0
                add(i, r, "joint", (e[0] + 0.01, y, e[2]), (e[0] + 0.01, y + float(r["length_m"]), e[2]), True, u=(1.0, 0.0, 0.0))

    if kinds["stair"] and floor_y is not None:
        _place_stairs(kinds["stair"], ctxs, grid, depth, plan_xz, floor_y, add, members, raw)


def _place_stairs(rows, ctxs, grid, depth, plan_xz, floor_y, add, members, raw) -> None:
    """Stairs stand where a floor plan shows their numbered steps; heights rise evenly from the ground
    floor level to the floor."""
    ground = [
        float(m.group(1))
        for c in ctxs for q in c["texts"]
        for m in [re.search(r"(?:GROUND|F\.?F\.?L)[^+]{0,20}\+\s*(0?\.\d+)", q[2].upper())]
        if m and len(q[2]) <= 60
    ]
    g0 = statistics.mode(ground) if ground else 0.0
    best: list[tuple[list[Any], list[Any]]] = []
    for c in ctxs:
        if c["role"] in ("ELEVATION", "DETAIL", "SCHEDULE", "STAIRCASE"):
            continue
        xz = plan_xz(c["layout"])
        if not xz:
            continue
        pts = [(int(t), *xz((x, y))) for x, y, t in c["texts"] if re.fullmatch(r"\d{2}", t.strip())]
        chains = step_chains(pts)
        if sum(map(len, chains)) > sum(len(b[0]) for b in best):
            lines = [(*xz(s[:2]), *xz(s[2:4])) for s in c.get("struct_segs", []) if math.dist(s[:2], s[2:4]) * c["unit_to_m"] <= 2.6]
            best = [(ch, lines) for ch in chains]
    total = max((ch[-1][0] for ch, _ in best), default=0)
    # handrail height: the posts drawn on the stair sheet
    tall = [math.dist(s[:2], s[2:4]) * c["unit_to_m"] for c in ctxs if c["role"] == "STAIRCASE" for s in c.get("struct_segs", []) if abs(s[0] - s[2]) * c["unit_to_m"] < 0.01]
    tall = [v for v in tall if 0.95 <= v <= 1.3]
    rail = round(statistics.median(tall), 2) if len(tall) >= 3 else 1.1
    posts: list[dict[str, Any]] = []
    for ch, lines in best:
        want = [(i, r["member_mark"], depth[i], float(r["length_m"]), int(r["qty"]) // max(1, at["units"])) for i, r, at in rows]
        want.sort(key=lambda w: (w[1], -w[2]))
        flights = stair_flights(ch, lines)
        if not flights:
            continue
        # the label of the top step(s) can be missing or hidden on one of the stairs
        top = flights[-1]
        while total - 2 <= top["steps"][-1] < total:
            top["steps"].append(top["steps"][-1] + 1)
            top["at"].append(top["at"][-1] + top["sgn"] * top["going"])
        walls = tuple([min(g.values()), max(g.values())] if g else [] for g in (grid["let"], grid["num"]))
        by_row = {k: r for k, r, _ in rows}
        for p in place_stair(flights, total, g0, floor_y, want, walls, rail):
            i, post = p.pop("row"), p.pop("post", False)
            r = by_row.get(i) or {"member_mark": p.pop("type"), "drawing_ref": rows[0][1]["drawing_ref"]}
            add(i, r, "stair", p.pop("a"), p.pop("b"), True, **p)
            if post:
                posts.append(members[-1])

    # base plates under the posts: the plate mark written nearest to the post on the anchor bolt plan
    marks = [
        (t.strip().upper(), *plan_xz(c["layout"])((x, y)))
        for c in ctxs if c["role"] == "ANCHOR_PLAN" and plan_xz(c["layout"])
        for x, y, t in c["texts"] if re.fullmatch(r"[A-Z]", t.strip().upper())
    ]
    plates = {m.group(1): (i, r) for i, r, _ in raw if r["member_mark"] == "Base Plate" for m in [re.search(r"Detail '([A-Z])'", r.get("remarks", ""))] if m}
    placed = {m["row"] for m in members}
    for m in posts:
        x, y, z = m["a"]
        near = min((q for q in marks if q[0] in plates and plates[q[0]][0] not in placed), key=lambda q: math.dist(q[1:], (x, z)), default=None)
        if near and math.dist(near[1:], (x, z)) <= 1.6:
            i, r = plates[near[0]]
            half, u = float(r["length_m"]) / 2.0, m["u"]
            d = (u[2], 0.0, -u[0])  # the long side of the plate follows the depth of the post
            add(i, r, "stair", (x - d[0] * half, y + 0.006, z - d[2] * half), (x + d[0] * half, y + 0.006, z + d[2] * half), True, u=(0.0, 1.0, 0.0))
