"""3D view, second pass: struts, haunches, joint plates, purlin cleats and stairs.

`engine/positions.py` places the columns, rafters, beams and purlins. This module hangs the smaller
steel on them: a strut where the roof plan draws it beside its label, a haunch under every counted
rafter end, a plate at the joint its detail callout ("DETAIL 'A'") points to, a tread at every step
number on the floor plan. What has no such support in the drawings is not placed.

Extra keys on a member: `u` = direction of the section depth (plates: of the thickness), `k` = shape
that differs from the section ("haunch" tapers to nothing).
"""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from typing import Any, Callable

Point = tuple[float, float, float]
# one set per column, however many rafters meet there
PER_COLUMN = {"Column Stiffener", "Doubler Plate"}


def _add(p: Point, d: Point, k: float) -> Point:
    return (p[0] + d[0] * k, p[1] + d[1] * k, p[2] + d[2] * k)


def _unit(a: Point, b: Point) -> Point:
    n = math.dist(a, b) or 1.0
    return ((b[0] - a[0]) / n, (b[1] - a[1]) / n, (b[2] - a[2]) / n)


def find_joints(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ends of the frame rafters and of the wall beams, with the column each one meets."""
    cols = [m for m in members if m["type"] == "Column"]
    out = []
    for m in members:
        if "frame" not in m and "wall" not in m:
            continue
        for e, o in ((m["a"], m["b"]), (m["b"], m["a"])):
            flat = _unit((e[0], 0.0, e[2]), (o[0], 0.0, o[2]))
            col = min(cols, key=lambda c: math.dist((c["a"][0], c["a"][2]), (e[0], e[2])), default=None)
            if col is not None and math.dist((col["a"][0], col["a"][2]), (e[0], e[2])) > 0.8:
                col = None
            out.append({"p": e, "d": _unit(e, o), "flat": flat, "side": (-flat[2], 0.0, flat[0]), "h": m["h"], "col": col, "plane": m.get("frame", m.get("wall")), "wall": "wall" in m})
    return out


def callout_joints(
    ctxs: list[dict[str, Any]],
    grid: dict[str, Any],
    joints: list[dict[str, Any]],
    levels: Callable[[dict[str, Any]], list[float]],
    grid_rows: Callable[..., list[tuple[float, float, float]]],
    title_grids: Callable[[str], list[str]],
) -> dict[str, list[dict[str, Any]]]:
    """Detail letter -> the joints its callouts on the elevations point to (nearest joint, 4 m at most)."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in ctxs:
        if c["role"] != "ELEVATION":
            continue
        u = c["unit_to_m"]
        zeros = levels(c)
        titles = [(q[1] * u, q[2]) for q in c["texts"] if "@" in q[2] and title_grids(q[2])]
        for tx, ty, t in c["texts"]:
            m = re.fullmatch(r"\s*DET(?:AIL|\.)?\s*[-:]?\s*['\"‘’`]?([A-Z])['\"‘’`]?\s*", t.upper())
            under = [z for z in zeros if z <= ty * u]
            if not m or not under:
                continue
            below = [q for q in titles if q[0] <= max(under) + 1.0]
            if not below:
                continue
            names = title_grids(max(below)[1])
            wall = not all(n in grid["num"] for n in names)
            along, across = (grid["let"], grid["num"]) if wall else (grid["num"], grid["let"])
            rows = grid_rows(c, across, 0) if across else []
            if not rows:
                continue
            _, off, sign = min(rows, key=lambda b: abs(b[0] - ty * u))
            at = sign * tx * u + off
            for n in names:
                if n not in along:
                    continue
                near = [j for j in joints if j["wall"] == wall and abs(j["plane"] - along[n]) < 0.01]
                best = min(near, key=lambda j: abs(j["p"][2 if wall else 0] - at), default=None)
                if best and abs(best["p"][2 if wall else 0] - at) <= 4.0 and best not in out[m.group(1)]:
                    out[m.group(1)].append(best)
    return out


def _plate_size(profile: str) -> tuple[float, float]:
    nums = [float(v) / 1000.0 for v in re.findall(r"\d+(?:\.\d+)?", profile)]
    return (nums[0], nums[1]) if len(nums) > 1 else (0.01, 0.15)


def joint_plates(role: str, profile: str, length: float, per: int, j: dict[str, Any], haunch: float) -> list[tuple[Point, Point, Point]]:
    """(from, to, thickness direction) of the `per` plates of one kind at one joint."""
    t, w = _plate_size(profile)
    p, up = j["p"], (0.0, 1.0, 0.0)
    top = p[1] + j["h"] / 2.0
    out = []
    for k in range(per):
        sgn = 1.0 if k % 2 == 0 else -1.0
        if role in ("End Plate", "Cleat Plate"):
            q = _add((p[0], 0.0, p[2]), j["flat"], t * (0.5 + k))
            y = top + 0.03 if length > j["h"] else p[1] + length / 2.0
            out.append(((q[0], y, q[2]), (q[0], y - length, q[2]), j["flat"]))
        elif role == "Stiffener":  # both sides of the rafter web where the haunch ends
            c = _add(_add(p, j["d"], haunch + 0.05 * (k // 2)), j["side"], sgn * (w / 2.0 + 0.006))
            out.append(((c[0], c[1] + length / 2.0, c[2]), (c[0], c[1] - length / 2.0, c[2]), j["flat"]))
        elif j["col"] is None:
            return []
        elif role == "Column Stiffener":  # across the column, level with the flanges of the joint
            cx, cz = j["col"]["a"][0], j["col"]["a"][2]
            y = min(top - 0.02, j["col"]["b"][1] - 0.02) if k < 2 else p[1] - j["h"] / 2.0 - (0.0 if j["wall"] else 0.28)
            c = _add((cx, y, cz), j["side"], sgn * (w / 2.0 + 0.008))
            out.append((_add(c, j["flat"], -length / 2.0), _add(c, j["flat"], length / 2.0), up))
        elif role == "Doubler Plate":  # on the column web
            c = _add((j["col"]["a"][0], 0.0, j["col"]["a"][2]), j["side"], sgn * (t / 2.0 + 0.008))
            y = j["col"]["b"][1] - 0.03
            out.append(((c[0], y, c[2]), (c[0], y - length, c[2]), j["side"]))
        else:
            return []
    return out


def drawn_struts(ctx: dict[str, Any], profile: str, depth: float) -> list[tuple[float, float, float, float]]:
    """Centre lines of the members drawn as two parallel lines beside each label of this section."""
    u = ctx["unit_to_m"]
    size = re.findall(r"\d+(?:\.\d+)?", profile)
    labels = [q for q in ctx["texts"] if len(q[2]) <= 30 and re.findall(r"\d+(?:\.\d+)?", q[2])[: len(size)] == size]
    pairs = []
    for k in (0, 1):  # k = coordinate that stays the same
        segs = sorted((s for s in ctx.get("struct_segs", []) if abs(s[k] - s[k + 2]) * u < 0.01 and abs(s[1 - k] - s[3 - k]) * u >= 2.0), key=lambda s: s[k])
        for i, s in enumerate(segs):
            lo, hi = sorted((s[1 - k], s[3 - k]))
            for q in segs[i + 1:]:
                gap = (q[k] - s[k]) * u
                if gap > 1.15 * depth:
                    break
                l2, h2 = sorted((q[1 - k], q[3 - k]))
                if gap >= 0.5 * depth and abs(l2 - lo) * u < 0.3 and abs(h2 - hi) * u < 0.3:
                    c = (s[k] + q[k]) / 2.0
                    pairs.append((c, (lo + l2) / 2.0, c, (hi + h2) / 2.0) if k == 0 else ((lo + l2) / 2.0, c, (hi + h2) / 2.0, c))
    out: list[tuple[float, float, float, float]] = []
    for x, y, _ in labels:
        def far(s: tuple[float, float, float, float]) -> float:
            dx, dy = s[2] - s[0], s[3] - s[1]
            f = min(1.0, max(0.0, ((x - s[0]) * dx + (y - s[1]) * dy) / (dx * dx + dy * dy)))
            return math.hypot(s[0] + f * dx - x, s[1] + f * dy - y) * u

        for s in sorted((p for p in pairs if far(p) <= 2.0), key=far):
            if s not in out:
                out.append(s)
                break
    return out


# --- stairs ---------------------------------------------------------------------------------------


def step_chains(points: list[tuple[int, float, float]]) -> list[list[tuple[int, float, float]]]:
    """Step numbers 1, 2, 3 ... that follow each other within 1.8 m, one chain per stair."""
    chains = []
    for first in (p for p in points if p[0] == 1):
        ch = [first]
        while True:
            nxt = [p for p in points if p[0] == ch[-1][0] + 1 and math.dist(p[1:], ch[-1][1:]) <= 1.8]
            if not nxt:
                break
            ch.append(min(nxt, key=lambda p: math.dist(p[1:], ch[-1][1:])))
        if len(ch) >= 8:
            chains.append(ch)
    return chains


def stair_flights(chain: list[tuple[int, float, float]], lines: list[tuple[float, float, float, float]]) -> list[dict[str, Any]]:
    """Straight runs of a stair in plan (metres, x / z): direction, steps, going and the drawn tread width."""
    gaps = [math.dist(a[1:], b[1:]) for a, b in zip(chain, chain[1:])]
    going = statistics.median(gaps)
    runs: list[list[tuple[int, float, float]]] = []
    way = None
    for a, b, gap in zip(chain, chain[1:], gaps):
        d = (round((b[1] - a[1]) / gap), round((b[2] - a[2]) / gap))
        if gap > 1.4 * going:  # a landing between two flights
            way = None
        elif d == way:
            runs[-1].append(b)
        else:
            runs.append([a, b] if not runs or a is not runs[-1][-1] else [b])
            way = d
    out = []
    for run in runs:
        ref = [p for p in chain if p[0] in (run[0][0] - 1, run[0][0], run[-1][0])]
        a, b = (run[0], run[-1]) if len(run) > 1 else (ref[0], run[-1])
        k = 0 if abs(b[1] - a[1]) > abs(b[2] - a[2]) else 1  # travels along x or z
        sgn = 1.0 if b[1 + k] > a[1 + k] else -1.0
        near = []
        for x0, z0, x1, z1 in lines:
            s = (x0, z0, x1, z1)
            if abs(s[k] - s[k + 2]) > 0.02 or not 0.7 <= abs(s[1 - k] - s[3 - k]) <= 2.6:
                continue
            lo, hi = sorted((s[1 - k], s[3 - k]))
            for p in run:
                if abs(s[k] - p[1 + k]) <= going and lo - 0.4 <= p[2 - k] <= hi + 0.4:
                    near.append((sgn * (p[1 + k] - s[k]), lo, hi))
        if not near:
            continue
        width = max(near, key=lambda q: q[2] - q[1])
        back = [q[0] for q in near if q[0] >= -0.02]
        out.append({"steps": [p[0] for p in run], "at": [p[1 + k] - sgn * (min(back) if back else 0.0) for p in run], "k": k, "sgn": sgn, "going": going, "lo": width[1], "hi": width[2]})
    return out


def place_stair(flights: list[dict[str, Any]], total: int, ground: float, floor: float, want: list[tuple[int, str, float, float, int]]) -> list[tuple[int, Point, Point, Point]]:
    """Members of one stair. `want` = (row, type, depth, length, pieces); result = (row, from, to, depth direction)."""
    up = (0.0, 1.0, 0.0)
    rise = (floor - ground) / total

    def pt(f: dict[str, Any], along: float, across: float, y: float) -> Point:
        return (along, y, across) if f["k"] == 0 else (across, y, along)

    out: list[tuple[int, Point, Point, Point]] = []
    treads = []
    for f in flights:
        for n, at in zip(f["steps"], f["at"]):
            treads.append((f, at + f["sgn"] * f["going"] / 2.0, ground + n * rise))
    # landings: the space between the end of one flight and the start of the next one in the same line
    landings = []
    for f, g in zip(flights, flights[1:]):
        if f["k"] == g["k"] and abs(g["at"][0] - f["at"][-1]) > 1.4 * f["going"]:
            landings.append((f, f["at"][-1], g["at"][0], ground + f["steps"][-1] * rise))
    by_size = sorted((f for f in flights if len(f["steps"]) >= 3), key=lambda f: (-f["steps"][-1], -len(f["steps"])))
    slots = [(f, side) for f in by_size for side in ("lo", "hi")]
    edges = [(f, at, y) for f, a, b, y in landings for at in (a, b)]
    posts = [(f, (a + b) / 2.0, y) for f, a, b, y in landings]
    main = max((w[2] for w in want if w[1] == "Stringer" and w[4] >= 2), default=0.0)
    for row, kind, h, length, n in want:
        if kind == "Tread Plate":
            out += [(row, pt(f, at, f["lo"], y), pt(f, at, f["hi"], y), up) for f, at, y in treads[:n]]
        elif kind == "Tread Clip":
            ends = [(f, at, side, y) for f, at, y in treads for side in ("lo", "hi")]
            for f, at, side, y in ends[:n]:
                x = f[side] + (0.03 if side == "lo" else -0.03)
                out.append((row, pt(f, at - length / 2.0, x, y - 0.03), pt(f, at + length / 2.0, x, y - 0.03), up))
        elif kind == "Stringer" and n == 1 and posts:  # the single I-section is the post under the landing
            f, at, y = posts[0]
            c = (f["lo"] + f["hi"]) / 2.0
            out.append((row, pt(f, at, c, ground), pt(f, at, c, y - 0.05), (1.0, 0.0, 0.0)))
        elif kind == "Stringer":
            # the deepest section carries the flights, two per flight, upper flight first; what is left
            # over and the lighter section frame the landings
            use = min(n, 2 * (n // 2), len(slots)) if h >= main else 0
            taken = slots[:use]
            for f, side in taken:
                x = f[side]
                y0, y1 = (ground + s * rise - h / 2.0 for s in (f["steps"][0] - 1, f["steps"][-1]))
                out.append((row, pt(f, f["at"][0], x, y0), pt(f, f["at"][-1] + f["sgn"] * f["going"], x, y1), up))
            slots = slots[use:]
            edges += [(f, f["at"][0], ground + (f["steps"][0] - 1) * rise) for f, side in taken if side == "lo" and f["steps"][0] > 1]
            for _ in range(n - use):
                if edges:
                    f, at, y = edges.pop(0 if h < main else -1)
                    out.append((row, pt(f, at, f["lo"], y - h / 2.0), pt(f, at, f["hi"], y - h / 2.0), up))
        elif kind == "Handrail" and by_size:
            for side in ("lo", "hi")[:n]:
                f = by_size[0]
                y0, y1 = (ground + s * rise + 0.9 for s in (f["steps"][0], f["steps"][-1]))
                out.append((row, pt(f, f["at"][0], f[side], y0), pt(f, f["at"][-1], f[side], y1), up))
        elif kind == "Base Plate" and posts:
            f, at, _ = posts[0]
            c = (f["lo"] + f["hi"]) / 2.0
            out.append((row, pt(f, at, c - length / 2.0, ground), pt(f, at, c + length / 2.0, ground), up))
    return out
