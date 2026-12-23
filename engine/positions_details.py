"""3D view, second pass: struts, haunches, joint plates, purlin cleats and stairs.

`engine/positions.py` places the columns, rafters, beams and purlins. This module hangs the smaller
steel on them: a strut where the roof plan draws it beside its label, a haunch under every counted
rafter end, a plate at the joint its detail callout ("DETAIL 'A'") points to, a tread at every step
number on the floor plan. What has no such support in the drawings is not placed.

Extra keys on a member: `u` = direction of the section depth (plates: of the thickness), `k` = shape
that differs from the section ("haunch" tapers to nothing, "plumb" has upright ends, "foot:..." is also
cut level on the floor, "tread" is a plate bent up at the back).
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
    """Straight runs of a stair in plan (metres, x / z): direction, steps, going, drawn width and the
    riser line of every step. The last step of a run is the landing (or floor) the run arrives at."""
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
        hits: dict[tuple[float, float], dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
        for s in lines:
            if abs(s[k] - s[k + 2]) > 0.02 or not 0.7 <= abs(s[1 - k] - s[3 - k]) <= 2.6:
                continue
            lo, hi = sorted((s[1 - k], s[3 - k]))
            for p in run:
                if abs(s[k] - p[1 + k]) <= going and lo - 0.4 <= p[2 - k] <= hi + 0.4:
                    hits[(round(lo, 1), round(hi, 1))][p[0]].append(sgn * (p[1 + k] - s[k]))
                    hits[(round(lo, 1), round(hi, 1))][-1] = [lo, hi]
        if not hits:
            continue
        # riser lines repeat step after step; a single line of another length (a beam) does not
        best = max(hits.values(), key=lambda h: (len(h), h[-1][1] - h[-1][0]))
        lo, hi = best.pop(-1)
        back = {n: min(q for q in v if q >= -0.02) for n, v in best.items() if any(q >= -0.02 for q in v)}
        usual = statistics.median(back.values()) if back else 0.0
        at = [p[1 + k] - sgn * back.get(p[0], usual) for p in run]
        out.append({"steps": [p[0] for p in run], "at": at, "k": k, "sgn": sgn, "going": going, "lo": lo, "hi": hi})
    return out


def stair_landings(flights: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The landing after each flight but the last: "straight" (the next flight goes on), "corner" (it leaves
    sideways) or "turn" (it comes back). `a`/`b` = near and far edge along the flight, `lo`/`hi` across it."""
    out = []
    for f, g in zip(flights, flights[1:]):
        q = {"f": f, "g": g, "a": f["at"][-1], "lo": f["lo"], "hi": f["hi"], "step": f["steps"][-1]}
        if f["k"] != g["k"]:
            q.update(kind="corner", b=g["hi"] if f["sgn"] > 0 else g["lo"])
        elif f["sgn"] == g["sgn"]:
            q.update(kind="straight", b=g["at"][0])
        else:  # depth not known from the steps: as deep as the flight is wide
            q.update(kind="turn", b=q["a"] + f["sgn"] * (f["hi"] - f["lo"]), lo=min(f["lo"], g["lo"]), hi=max(f["hi"], g["hi"]))
        if f["sgn"] * (q["b"] - q["a"]) > 0.4:
            out.append(q)
    return out


def place_stair(
    flights: list[dict[str, Any]],
    total: int,
    ground: float,
    floor: float,
    want: list[tuple[int, str, float, float, int]],
    walls: tuple[list[float], list[float]] = ([], []),
    rail: float = 1.1,
) -> list[dict[str, Any]]:
    """Every part of one stair, complete, whatever number the take-off has. `want` = (row, type, depth,
    length, pieces per stair) says which row each part belongs to; `walls` = x and z of the outer walls (no
    handrail there); `rail` = handrail height. Parts: {"row" (None = no such row), "a", "b", "u", ...}.

    Stringers follow the line through the step edges with the treads between them; each landing has
    side beams, end beams, a floor plate and two posts."""
    up = (0.0, 1.0, 0.0)
    rise = (floor - ground) / total
    out: list[dict[str, Any]] = []
    rows = {kind: [w for w in want if w[1] == kind] for kind in {w[1] for w in want}}
    beams = sorted((w for w in rows.get("Stringer", []) if w[4] >= 2), key=lambda w: -w[2]) or rows.get("Stringer", [])[:1]
    main, light = (beams[0], beams[-1]) if beams else (None, None)
    single = next((w for w in rows.get("Stringer", []) if w[4] == 1), main)  # the one section shown once is the post
    half = 0.045  # half a stringer flange: treads fit between the two webs

    def level(n: int) -> float:
        return ground + n * rise

    def pt(f: dict[str, Any], along: float, across: float, y: float) -> Point:
        return (along, y, across) if f["k"] == 0 else (across, y, along)

    def axis(f: dict[str, Any], along: float, across: float) -> Point:
        return pt(f, along, across, 0.0)

    def part(w: Any, a: Point, b: Point, u: Point = up, face: Point | None = None, **more: Any) -> None:
        """`face` = where the open side of the section looks (away from a channel's web)."""
        if face:
            d = _unit(a, b)
            x = (u[1] * d[2] - u[2] * d[1], u[2] * d[0] - u[0] * d[2], u[0] * d[1] - u[1] * d[0])
            if sum(p * q for p, q in zip(x, face)) < 0:
                a, b = b, a
        out.append({"row": w[0] if w else None, "a": a, "b": b, "u": u, **more})

    landings = stair_landings(flights)

    # flights: two stringers each, longest flight first
    for f in sorted(flights, key=lambda f: -len(f["at"])) if main else []:
        run = abs(f["at"][-1] - f["at"][0])
        if run < 0.1:
            continue
        slope = (level(f["steps"][-1]) - level(f["steps"][0])) / run
        tilt = math.hypot(1.0, slope)
        down = (main[2] / 2.0 - 0.025) * tilt  # section centre: the top edge stands 25 mm outside the step edges
        for side, out_way in (("lo", -1.0), ("hi", 1.0)):
            y0, y1 = level(f["steps"][0]) - down, level(f["steps"][-1]) - down
            # the web is on the tread side: turn the section over where it would be on the other side
            a, b = pt(f, f["at"][0], f[side], y0), pt(f, f["at"][-1], f[side], y1)
            d = _unit(a, b)
            s = 1.0 if (d[2] * axis(f, 0.0, out_way)[0] - d[0] * axis(f, 0.0, out_way)[2]) > 0 else -1.0
            low = ground - (y0 - main[2] / 2.0 * tilt)  # how far the lower edge would be in the floor
            foot = f["steps"][0] == 1 and low > 0
            part(main, a, b, (0.0, s, 0.0), k=f"foot:{low / slope / run:.4f}:{low / tilt:.4f}:{s:g}" if foot else "plumb")
            if f is flights[-1]:  # runs on level to the floor beam
                e = pt(f, f["at"][-1] + f["sgn"] * f["going"], f[side], y1)
                part(main, b, e, face=axis(f, 0.0, out_way))

    # landings: beams under the edges, a plate on top, two posts
    tread = next(iter(rows.get("Tread Plate", [])), None)
    posts: list[dict[str, Any]] = []
    for q in landings:
        f, y, straight = q["f"], level(q["step"]), q["kind"] == "straight"
        w = light if straight else main
        if w:
            c = y - 0.005 - w[2] / 2.0
            for side, out_way in (("lo", -1.0), ("hi", 1.0)):
                part(w, pt(f, q["a"], q[side], c), pt(f, q["b"], q[side], c), face=axis(f, 0.0, out_way))
            for end in ("a", "b") if straight else ("b",):
                inward = f["sgn"] * (1.0 if end == "a" else -1.0)
                part(w, pt(f, q[end] + inward * half, q["lo"] + half, c), pt(f, q[end] + inward * half, q["hi"] - half, c), face=axis(f, inward, 0.0))
            p = single if straight else main
            for side, inward in (("lo", 1.0), ("hi", -1.0)):
                along = (q["a"] + q["b"]) / 2.0 if q["kind"] != "corner" else q["a"] + f["sgn"] * p[2] / 2.0
                across = q[side] + (inward * 0.08 if straight else 0.0)
                part(p, pt(f, along, across, ground), pt(f, along, across, y - 0.005 - w[2]), axis(f, 1.0, 0.0), post=True)
                posts.append(out[-1])
        start = q["a"] + f["sgn"] * f["going"]  # the first strip is the landing's own numbered tread
        wide = q["hi"] - q["lo"] - 2 * half
        mid = (q["lo"] + q["hi"]) / 2.0
        if tread:
            out.append({"row": None, "type": "Landing Plate", "profile": f"PL {tread[2] * 1000:g}x{wide * 1000:.0f}", "a": pt(f, start, mid, y - tread[2] / 2.0), "b": pt(f, q["b"], mid, y - tread[2] / 2.0), "u": up})

    for f in flights:
        for n, at in zip(f["steps"], f["at"]):
            y, m = level(n), at + f["sgn"] * f["going"] / 2.0
            if tread:
                part(tread, pt(f, m, f["lo"] + half, y), pt(f, m, f["hi"] - half, y), face=axis(f, -f["sgn"], 0.0), k="tread")
            for w in rows.get("Tread Clip", [])[:1]:
                for side, inward in (("lo", 1.0), ("hi", -1.0)):
                    x, e = f[side] + inward * (half + 0.025), min(w[3], f["going"] - 0.04) / 2.0
                    part(w, pt(f, m - e, x, y - 0.08), pt(f, m + e, x, y - 0.08), (0.0, -1.0, 0.0), face=axis(f, 0.0, inward))

    # plates under the first flight and cleats at the floor beam
    if main and flights:
        f, g = flights[0], flights[-1]
        for w, side in zip((rows.get("Base Plate", []) * 2)[:2], ("lo", "hi")):
            dirs = (1.0, 0.0) if w[3] >= 0.2 else (0.0, 1.0)  # the long side follows the flight
            c, e = f["at"][0] + f["sgn"] * 0.15, w[3] / 2.0
            part(w, pt(f, c - e * dirs[0], f[side] - e * dirs[1], ground + 0.006), pt(f, c + e * dirs[0], f[side] + e * dirs[1], ground + 0.006))
        for w in rows.get("Cleat Angle", [])[:1]:
            for side, inward in (("lo", 1.0), ("hi", -1.0)):
                x, y = g[side] + inward * (half + 0.035), level(g["steps"][-1])
                along = g["at"][-1] + g["sgn"] * (g["going"] - 0.035)
                part(w, pt(g, along, x, y - 0.27), pt(g, along, x, y - 0.07), axis(g, g["sgn"], 0.0))

    # handrail on every open edge: a rail along it and a post at each end and change of slope
    for w in rows.get("Handrail", [])[:1]:
        edges: list[tuple[Point, Point]] = []
        for f in flights:
            y0, y1 = level(f["steps"][0]), level(f["steps"][-1])
            edges += [(pt(f, f["at"][0], f[s], y0), pt(f, f["at"][-1], f[s], y1)) for s in ("lo", "hi") if not _at_wall(f[s], walls[f["k"] ^ 1])]
        for q in landings:
            f, g, y = q["f"], q["g"], level(q["step"])
            for s in ("lo", "hi"):
                leaves = q["kind"] == "corner" and abs(g["at"][0] - q[s]) < 0.3
                if not leaves and not _at_wall(q[s], walls[f["k"] ^ 1]):
                    edges.append((pt(f, q["a"], q[s], y), pt(f, q["b"], q[s], y)))
            if q["kind"] != "straight" and not _at_wall(q["b"], walls[f["k"]]):
                edges.append((pt(f, q["b"], q["lo"], y), pt(f, q["b"], q["hi"], y)))
        ends: dict[tuple[float, float], list[float]] = defaultdict(list)
        for a, b in edges:
            if math.dist(a, b) < 0.1:
                continue
            part(w, (a[0], a[1] + rail, a[2]), (b[0], b[1] + rail, b[2]))
            for e in (a, b):
                spot = next((s for s in ends if math.dist(s, (e[0], e[2])) < 0.12), (e[0], e[2]))
                ends[spot].append(e[1])
        for (x, z), ys in ends.items():
            part(w, (x, min(ys) - 0.01, z), (x, max(ys) + rail, z), (1.0, 0.0, 0.0))
    return out


def _at_wall(v: float, walls: list[float]) -> bool:
    return any(abs(v - w) < 0.6 for w in walls)
