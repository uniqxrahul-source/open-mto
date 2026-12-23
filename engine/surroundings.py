"""Basic surroundings of the steel for the 3D view: floors, walls with doors and windows, roof sheeting.

For appearance only. Nothing here is steel in the take-off and nothing here ever gets a weight.
`read_surroundings` takes what the drawings say (levels, thicknesses, doors, windows, slab outlines);
`build_surroundings` turns that into surfaces around the placed steel. What the drawings do not say is
left out, except the exact line of the walls, which follows the outer columns.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from typing import Any

Point = tuple[float, float]
CELL = 0.05  # metres per cell when looking for closed slab outlines


# ------------------------------------------------------------------ reading
def _written(ctxs: list[dict[str, Any]], pattern: str) -> float | None:
    got = [float(m.group(1)) for c in ctxs for q in c["texts"] for m in [re.search(pattern, q[2].upper())] if m]
    return statistics.mode(got) if got else None


def slab_thickness(ctxs: list[dict[str, Any]]) -> float | None:
    cm = _written(ctxs, r"SLAB TH\w*\s*=?\s*(\d{1,2})\s*CM")
    return cm / 100.0 if cm else None


def drawn_openings(ctx: dict[str, Any], levels: list[float], grid: dict[str, Any], grid_rows: Any, title_grids: Any) -> list[dict[str, Any]]:
    """Doors and windows on the wall elevations of a sheet: outlines on a door or window layer."""
    u = ctx["unit_to_m"]
    kinds = {"door": r"\bDOORS?\b|SHUTTER", "window": r"\bWIN(DOWS?)?\b|GLAZ"}
    titles = [(y * u, title_grids(t)) for _, y, t in ctx["texts"] if "ELEVATION" in t.upper() and title_grids(t)]
    out = []
    for kind, pat in kinds.items():
        boxes: list[list[float]] = []
        for s in ctx.get("struct_segs", []):
            if len(s) < 6 or not re.search(pat, str(s[5]).upper().replace("_", " ")):
                continue
            b = [min(s[0], s[2]) * u, min(s[1], s[3]) * u, max(s[0], s[2]) * u, max(s[1], s[3]) * u]
            for o in [o for o in boxes if b[0] <= o[2] + 0.02 and o[0] <= b[2] + 0.02 and b[1] <= o[3] + 0.02 and o[1] <= b[3] + 0.02]:
                boxes.remove(o)
                b = [min(b[0], o[0]), min(b[1], o[1]), max(b[2], o[2]), max(b[3], o[3])]
            boxes.append(b)
        for b in sorted(boxes, key=lambda b: b[1]):  # the shutter box above a door belongs to it
            for o in [o for o in boxes if o is not b and abs(o[0] - b[0]) < 0.05 and abs(o[2] - b[2]) < 0.05 and 0 <= o[1] - b[3] <= 0.6]:
                boxes.remove(o)
                b[3] = o[3]
        # a frame is drawn as an outline inside an outline: the outer one is the opening
        boxes = [b for b in boxes if not any(o is not b and o[0] <= b[0] and o[1] <= b[1] and o[2] >= b[2] and o[3] >= b[3] for o in boxes)]
        for x0, y0, x1, y1 in boxes:
            zero = max((z for z in levels if z <= y0 + 1.0), default=None)
            below = [q for q in titles if q[0] < y0]
            if zero is None or not below or not (0.4 <= x1 - x0 <= 15.0 and 0.4 <= y1 - y0 <= 10.0):
                continue
            wall = max(below)[1][0]
            across = grid["num"] if wall in grid["let"] else grid["let"] if wall in grid["num"] else None
            rows = grid_rows(ctx, across, 0) if across else []
            if not rows:
                continue
            _, off, sign = min(rows, key=lambda r: abs(r[0] - y0))
            a, b = sorted((sign * x0 + off, sign * x1 + off))
            out.append({"wall": wall, "kind": kind, "from": round(a, 3), "to": round(b, 3), "bottom": round(y0 - zero, 3), "top": round(y1 - zero, 3)})
    return out


def _simple(pts: list[Point], tol: float) -> list[Point]:
    """Fewer points for the same line (Douglas-Peucker)."""
    if len(pts) < 3:
        return pts
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    n = math.hypot(x1 - x0, y1 - y0) or 1.0
    d, k = max((abs((x1 - x0) * (y - y0) - (y1 - y0) * (x - x0)) / n, i) for i, (x, y) in enumerate(pts[1:-1], 1))
    return [pts[0], pts[-1]] if d <= tol else _simple(pts[: k + 1], tol)[:-1] + _simple(pts[k:], tol)


def slab_outlines(segs: list[tuple[float, float, float, float]], labels: list[Point]) -> list[list[Point]]:
    """Closed areas of a floor plan that hold a level note, with the small closed areas next to them (the
    floor between the same beams). `segs` and `labels` are metres (x, z). Open areas are never used."""
    if not segs or not labels:
        return []
    x0 = min(min(s[0], s[2]) for s in segs) - 0.5
    z0 = min(min(s[1], s[3]) for s in segs) - 0.5
    nx = int((max(max(s[0], s[2]) for s in segs) + 0.5 - x0) / CELL) + 1
    nz = int((max(max(s[1], s[3]) for s in segs) + 0.5 - z0) / CELL) + 1
    if nx * nz > 30_000_000:
        return []
    line = [bytearray(nx) for _ in range(nz)]
    for a, b, c, d in segs:
        size = math.hypot(c - a, d - b)
        if size < 0.02:
            continue
        ex, ez = (c - a) / size * 0.1, (d - b) / size * 0.1  # beam lines often stop just short of each other
        a, b, c, d = a - ex, b - ez, c + ex, d + ez
        n = max(1, int(max(abs(c - a), abs(d - b)) / CELL * 2))
        for k in range(n + 1):
            line[int((b + (d - b) * k / n - z0) / CELL)][int((a + (c - a) * k / n - x0) / CELL)] = 1

    # free runs of every row, joined with the runs they touch in the row before
    runs: list[tuple[int, int, int]] = []
    by_row: list[list[int]] = []
    up: list[int] = []

    def root(i: int) -> int:
        while up[i] != i:
            up[i] = up[up[i]]
            i = up[i]
        return i

    for z, row in enumerate(line):
        here = []
        for m in re.finditer(rb"\x00+", bytes(row)):
            here.append(len(runs))
            up.append(len(runs))
            runs.append((z, m.start(), m.end()))
        for i in here:
            for j in by_row[-1] if by_row else []:
                if runs[j][1] < runs[i][2] and runs[i][1] < runs[j][2]:
                    up[root(i)] = root(j)
        by_row.append(here)
    parts: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for i, r in enumerate(runs):
        parts[root(i)].append(r)
    size = {k: sum(e - s for _, s, e in v) * CELL * CELL for k, v in parts.items()}
    outside = root(0)

    def part_at(x: float, z: float) -> int | None:
        cz, cx = int((z - z0) / CELL), int((x - x0) / CELL)
        if not (0 <= cz < nz and 0 <= cx < nx):
            return None
        return next((root(i) for i in by_row[cz] if runs[i][1] <= cx < runs[i][2]), None)

    def small(k: int | None) -> bool:
        if k is None or k == outside or not 0.5 <= size[k] <= 60.0:
            return False
        rows = parts[k]
        return (max(r[0] for r in rows) - min(r[0] for r in rows)) * CELL >= 0.5 and max(e - s for _, s, e in rows) * CELL >= 0.5

    use: set[int] = set()
    todo = []
    for x, z in labels:
        k = next((k for d in (0.0, 0.3, -0.3, 0.6, -0.6) for k in [part_at(x + 0.3, z + d)] if k is not None and k != outside and 0.5 <= size[k] <= 1500.0), None)
        if k is not None:
            todo.append(k)
    reach = 0.4  # across the beam between two areas
    while todo:
        k = todo.pop()
        if k in use:
            continue
        use.add(k)
        rows = parts[k]
        for z, s, e in rows[:: max(1, int(0.5 / CELL))]:
            for x in (x0 + s * CELL - reach, x0 + e * CELL + reach):
                n = part_at(x, z0 + z * CELL)
                if small(n):
                    todo.append(n)
        za, zb = min(r[0] for r in rows), max(r[0] for r in rows)
        for z, s, e in rows:
            if z in (za, zb):
                for c in range(s, e, int(0.5 / CELL)):
                    n = part_at(x0 + c * CELL, z0 + z * CELL + (reach if z == zb else -reach))
                    if small(n):
                        todo.append(n)

    # the beams between two used areas belong to the slab too
    full: list[list[list[int]]] = [[] for _ in range(nz)]
    gap = int(reach / CELL) + 1
    for k in use:
        for z, s, e in parts[k]:
            full[z].append([s, e])
    last: dict[int, int] = {}
    for z in range(nz):
        for s, e in list(full[z]):
            for c in range(s, e):
                p = last.get(c)
                if p is not None and 1 < z - p <= gap:
                    for y in range(p + 1, z):
                        full[y].append([c, c + 1])
                last[c] = z
    pieces: list[dict[str, Any]] = []
    for z in range(nz):
        row: list[list[int]] = []
        for s, e in sorted(full[z]):
            if row and s - row[-1][1] <= gap:
                row[-1][1] = max(row[-1][1], e)
            else:
                row.append([s, e])
        for s, e in row:
            p = next((p for p in pieces if p["z"] == z - 1 and abs(p["s"] - s) <= 2 and abs(p["e"] - e) <= 2), None)
            if p is None:
                p = {"left": [], "right": []}
                pieces.append(p)
            p.update(z=z, s=s, e=e)
            p["left"].append((x0 + s * CELL, z0 + z * CELL))
            p["right"].append((x0 + e * CELL, z0 + z * CELL))
    out = []
    for p in pieces:
        if len(p["left"]) < 2:
            continue
        top = p["left"][-1][1] + CELL
        left = _simple(p["left"] + [(p["left"][-1][0], top)], 0.08)
        right = _simple(p["right"] + [(p["right"][-1][0], top)], 0.08)
        out.append([(round(x, 2), round(z, 2)) for x, z in left + right[::-1]])
    return out


def read_surroundings(ctxs: list[dict[str, Any]], grid: dict[str, Any], plan_xz: Any, floor_y: float | None, levels: Any, grid_rows: Any, title_grids: Any) -> dict[str, Any]:
    """What the drawings say about floors, walls, doors and windows (metres)."""
    out: dict[str, Any] = {}
    top = _written(ctxs, r"\bTOP LEVEL\s*\(?\s*\+\s*(\d{1,2}\.\d+)")
    thick = _written(ctxs, r"EXTERNAL WALLS?[^\d]{0,20}(\d{2})\s*CM")
    if top and thick:
        out.update(wall_top=top, wall_thickness=thick / 100.0)
    ground = _written(ctxs, r"\bGROUND\.?\s*FLOOR\s*\(?\s*\+\s*(\d?\.\d+)")
    if ground is not None:
        out["floor_top"] = ground
    openings = [o for c in ctxs if c["role"] == "ELEVATION" for o in drawn_openings(c, levels(c), grid, grid_rows, title_grids)]
    if openings:
        out["openings"] = openings
    thickness = slab_thickness(ctxs)
    for c in ctxs:
        if c["role"] != "MEZZANINE" or floor_y is None or not thickness:
            continue
        xz = plan_xz(c["layout"])
        at = [xz((x, y)) for x, y, t in c["texts"] if re.search(r"\bLEV\b[^+]{0,6}\+\s*%.2f" % floor_y, t.upper())] if xz else []
        xs, zs = list(grid["let"].values()) or [0.0], list(grid["num"].values())
        inside = [
            (*a, *b)
            for s in (c.get("struct_segs", []) if at else [])
            for a, b in [(xz(s[:2]), xz(s[2:4]))]
            if all(min(xs) - 1.5 <= p[0] <= max(xs) + 1.5 and min(zs) - 1.5 <= p[1] <= max(zs) + 1.5 for p in (a, b))
        ]
        slabs = slab_outlines(inside, at)
        if slabs:
            out["slabs"] = [{"top": floor_y, "thickness": thickness, "outline": s} for s in slabs]
            break
    return out


# ------------------------------------------------------------------ building
def building_outline(members: list[dict[str, Any]]) -> list[Point]:
    """Outer line of the building through its outermost full-height columns, corner by corner."""
    cols = [m for m in members if m["type"] == "Column"]
    if len(cols) < 4:
        return []
    high = max(max(m["a"][1], m["b"][1]) for m in cols)
    pts = [(m["a"][0], m["a"][2]) for m in cols if max(m["a"][1], m["b"][1]) >= 0.7 * high]
    mid = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2.0
    chains = []
    for sign in (1, -1):
        best: dict[float, Point] = {}
        for x, z in pts:
            if (z - mid) * sign <= 0:
                k = round(x, 1)
                if k not in best or (z - best[k][1]) * sign < 0:
                    best[k] = (x, z)
        ch = [best[k] for k in sorted(best)]
        while len(ch) > 2:  # a line of columns that stops inside the building is not its edge
            d, i = max(((ch[i][1] - (ch[i - 1][1] + (ch[i + 1][1] - ch[i - 1][1]) * (ch[i][0] - ch[i - 1][0]) / (ch[i + 1][0] - ch[i - 1][0]))) * sign, i) for i in range(1, len(ch) - 1))
            if d <= 3.0:
                break
            ch.pop(i)
        chains.append(ch)
    if min(len(c) for c in chains) < 2:
        return []
    return chains[0] + chains[1][::-1]


def _outset(poly: list[Point], d: float) -> list[Point]:
    """The outline moved outwards by d."""
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))
    s = 1.0 if area > 0 else -1.0
    out = []
    n = len(poly)
    for i in range(n):
        p, q, r = poly[i - 1], poly[i], poly[(i + 1) % n]
        n1, n2 = (((b[1] - a[1]) * s / (math.dist(a, b) or 1.0), -(b[0] - a[0]) * s / (math.dist(a, b) or 1.0)) for a, b in ((p, q), (q, r)))
        k = d / max(0.35, 1.0 + n1[0] * n2[0] + n1[1] * n2[1])
        out.append((round(q[0] + (n1[0] + n2[0]) * k, 3), round(q[1] + (n1[1] + n2[1]) * k, 3)))
    return out


def build_surroundings(facts: dict[str, Any], members: list[dict[str, Any]], grids: dict[str, Any], depth: Any) -> dict[str, Any]:
    """Surfaces for the viewer. `depth(profile)` = section depth in metres."""
    env: dict[str, Any] = {"roof": [], "floors": [], "walls": []}

    # roof sheeting lies on the purlins, from each one to the next in the same bay
    bays: dict[tuple[float, float], list[dict[str, Any]]] = defaultdict(list)
    for m in members:
        if m["type"] == "Purlin":
            a, b = sorted((m["a"], m["b"]), key=lambda p: p[2])
            u = m.get("u") or (0.0, 1.0, 0.0)
            n = math.sqrt(sum(v * v for v in u)) or 1.0
            up = [v / n * (depth(m["profile"]) / 2.0 + 0.01) for v in u]
            bays[round((a[2] + b[2]) / 6.0)].append([[round(p[i] + up[i], 3) for i in range(3)] for p in (a, b)])
    for lines in bays.values():
        lines.sort(key=lambda q: q[0][0] + q[1][0])
        for p, q in zip(lines, lines[1:]):
            if 0.05 < abs(q[0][0] - p[0][0]) <= 3.0 and min(p[1][2], q[1][2]) > max(p[0][2], q[0][2]):
                env["roof"].append([p[0], p[1], q[1], q[0]])

    line = building_outline(members)
    if line and facts.get("floor_top") is not None:
        env["floors"].append({"k": "ground", "top": facts["floor_top"], "t": 0.15, "p": _outset(line, 0.2 + (facts.get("wall_thickness") or 0.0))})
    for s in facts.get("slabs") or []:
        env["floors"].append({"k": "slab", "top": s["top"], "t": s["thickness"], "p": [list(p) for p in s["outline"]]})

    if line and facts.get("wall_top"):
        t = facts.get("wall_thickness") or 0.2
        axis = _outset(line, 0.2 + t / 2.0)
        num, let = ({str(k): float(v) for k, v in grids.get(g) or []} for g in ("numbered", "lettered"))
        for a, b in zip(axis, axis[1:] + axis[:1]):
            size = math.dist(a, b)
            if size < 0.05:
                continue
            holes = []
            for o in facts.get("openings") or []:
                w = str(o["wall"])
                i = 0 if w in let else 1  # the wall stands on this grid line, the opening is measured along the other way
                plane = let.get(w, num.get(w))
                if plane is None or max(abs(a[i] - plane), abs(b[i] - plane)) > 1.5 or abs(b[1 - i] - a[1 - i]) < 0.5:
                    continue
                s0, s1 = sorted((v - a[1 - i]) / (b[1 - i] - a[1 - i]) * size for v in (o["from"], o["to"]))
                s0, s1 = max(s0, 0.02), min(s1, size - 0.02)
                if s1 - s0 > 0.1:
                    holes.append([round(s0, 3), max(0.0, o["bottom"]), round(s1, 3), min(o["top"], facts["wall_top"] - 0.05), o["kind"]])
            env["walls"].append({"a": list(a), "b": list(b), "h": facts["wall_top"], "t": t, "holes": holes})
    return env
