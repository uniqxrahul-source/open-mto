"""Members marked on a framing plan (SB1, SB2 ...): one mark is one piece, its length is the drawn line beside it.

- The mark is written along its member, so only lines running the same way as the text count.
- One line can run through several columns with a mark in every bay: it is cut at the grid line between two marks.
- An end within `SNAP` m of a grid line is taken to the grid line (centre to centre).
- A mark with no line beside it stands at a leader: it belongs to the nearest member that has no mark of its own.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

BESIDE, SNAP, REACH = 1.0, 0.35, 2.6  # metres


def measure_marks(ctx: dict[str, Any], marks: dict[str, str], area: tuple[float, float, float, float], skip: Any, grids: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per mark inside `area`: {"mark", "len" (m) or None, "seg", "bay"}. `skip(x, y)`: the schedule table."""
    u = ctx["unit_to_m"]
    ps, ls = [(grids.get("prefix", "") + str(n), p * u) for n, p in grids["num"]], [(str(n), p * u) for n, p in grids["let"]]
    gx, gy = (ls, ps) if grids["num_axis"] == "y" else (ps, ls)
    labels: list[dict[str, Any]] = []
    for x0, y0, x1, y1, txt, dx, dy in ctx["label_boxes"]:
        mk, cx, cy = txt.strip().upper(), (x0 + x1) / 2.0, (y0 + y1) / 2.0
        if mk not in marks or skip(cx, cy) or not (area[0] <= cx <= area[2] and area[1] <= cy <= area[3]):
            continue
        if any(q["mark"] == mk and math.hypot(q["x"] - cx * u, q["y"] - cy * u) < 0.3 for q in labels):
            continue
        labels.append({"mark": mk, "x": cx * u, "y": cy * u, "d": (dx, dy), "line": None})

    lines = [tuple(v * u for v in s[:4]) for s in sorted({*ctx["struct_segs"], *ctx.get("long_segs", []), *ctx.get("tiny_segs", [])})]
    lines = [s for s in lines if math.hypot(s[2] - s[0], s[3] - s[1]) >= 0.5 and not _is_grid_line(s, gx, gy)]

    lines = _without_dashes(lines, gx, gy)

    def along(s: tuple[float, ...], q: dict[str, Any]) -> tuple[float, float, float] | None:
        """(distance across, start, end) of a line seen from a label, both measured along the text."""
        dx, dy = q["d"]
        w, h = s[2] - s[0], s[3] - s[1]
        if abs(w * dy - h * dx) > 0.14 * math.hypot(w, h):  # more than 8 degrees off
            return None
        a, b = sorted(((s[0] - q["x"]) * dx + (s[1] - q["y"]) * dy, (s[2] - q["x"]) * dx + (s[3] - q["y"]) * dy))
        across = abs((s[0] - q["x"]) * h - (s[1] - q["y"]) * w) / math.hypot(w, h)
        return across, a, b

    for q in labels:
        best = None
        for s in lines:
            r = along(s, q)
            if r and r[0] <= BESIDE and r[1] <= 0.0 <= r[2] and (best is None or r[0] < best[0]):
                best = (r[0], s)
        q["line"] = best[1] if best else None

    taken = [q["line"] for q in labels if q["line"]]
    for q in labels:
        if q["line"]:
            continue
        free = [(_gap(q["x"], q["y"], s), s) for s in lines if _gap(q["x"], q["y"], s) <= REACH and not any(_same_member(s, t) for t in taken)]
        if free:
            q["line"] = min(free)[1]
            q["leader"] = True
            taken.append(q["line"])

    out = []
    for q in labels:
        s = q["line"]
        if not s:
            out.append({"mark": q["mark"], "len": None, "seg": None, "bay": "", "at": (q["x"] / u, q["y"] / u)})
            continue
        n = math.hypot(s[2] - s[0], s[3] - s[1])
        ux, uy = (s[2] - s[0]) / n, (s[3] - s[1]) / n
        a, b = 0.0, n
        level = abs(uy) < 0.02
        axis = gx if level else gy if abs(ux) < 0.02 else []
        o, sg = (s[0], ux) if level else (s[1], uy)
        stops = sorted((((p - o) * sg), name) for name, p in axis)
        if not q.get("leader"):
            me = (q["x"] - s[0]) * ux + (q["y"] - s[1]) * uy
            for k in labels:
                if k is q or not k["line"] or k.get("leader") or not _same_line(k["line"], s):
                    continue
                other = (k["x"] - s[0]) * ux + (k["y"] - s[1]) * uy
                if abs(other - me) < 1.0 or not 0.0 <= other <= n:  # the same place, or a separate piece in the same row
                    continue
                mid = (me + other) / 2.0
                between = [p for p, _ in stops if min(me, other) < p < max(me, other)]
                cut = min(between, key=lambda p: abs(p - me)) if between else mid
                if other > me:
                    b = min(b, cut)
                else:
                    a = max(a, cut)
        names = ["", ""]
        for i, end in enumerate((a, b)):
            near = min(stops, key=lambda k: abs(k[0] - end), default=None)
            if near and abs(near[0] - end) <= SNAP:
                names[i] = near[1]
                if i:
                    b = near[0]
                else:
                    a = near[0]
        if b - a < 0.3:  # both ends fell on one grid line
            a, b, names = 0.0, n, ["", ""]
        seg = tuple(v / u for v in (s[0] + ux * a, s[1] + uy * a, s[0] + ux * b, s[1] + uy * b))
        if sg < 0:
            names.reverse()
        out.append({"mark": q["mark"], "len": round(b - a, 3), "seg": seg, "bay": "-".join(names) if all(names) else ""})
    return out


def grid_run(nums: list[tuple[int, float]]) -> list[tuple[int, float]]:
    """Grid numbers count up; "44" and "46" in the same row are dimensions of a detail. Keep the longest steady run."""
    runs: list[list[tuple[int, float]]] = []
    for n, p in sorted(nums, key=lambda k: k[1]):
        if runs and abs(n - runs[-1][-1][0]) <= 3:
            runs[-1].append((n, p))
        else:
            runs.append([(n, p)])
    return sorted(max(runs, key=len)) if runs else nums


def _is_grid_line(s: tuple[float, ...], gx: list[tuple[str, float]], gy: list[tuple[str, float]]) -> bool:
    """A line that lies on a grid and runs past all the grids across it."""
    for axis, cross, i, j in ((gx, gy, 0, 1), (gy, gx, 1, 0)):
        if abs(s[i] - s[i + 2]) > 0.05 or len(cross) < 2:
            continue
        lo, hi = min(p for _, p in cross), max(p for _, p in cross)
        a, b = sorted((s[j], s[j + 2]))
        if a <= lo + 0.2 and b >= hi - 0.2 and b - a >= hi - lo + 0.8 and any(abs(p - s[i]) <= SNAP for _, p in axis):
            return True
    return False


def _without_dashes(lines: list[tuple[float, ...]], gx: list[tuple[str, float]], gy: list[tuple[str, float]]) -> list[tuple[float, ...]]:
    """Leave out the dashes of dash-dot grid lines: four or more short lines of one length in a row on a grid."""
    rows: dict[tuple[int, int, int], list[tuple[float, ...]]] = defaultdict(list)
    for s in lines:
        n = math.hypot(s[2] - s[0], s[3] - s[1])
        for i, axis in ((0, gx), (1, gy)):
            if n <= 2.5 and abs(s[i] - s[i + 2]) <= 0.02 and any(abs(p - s[i]) <= 0.12 for _, p in axis):
                rows[(i, round(s[i] / 0.05), round(n / 0.05))].append(s)
    dashes = {s for r in rows.values() if len(set(r)) >= 4 for s in r}
    return [s for s in lines if s not in dashes]


def _gap(x: float, y: float, s: tuple[float, ...]) -> float:
    w, h = s[2] - s[0], s[3] - s[1]
    t = max(0.0, min(1.0, ((x - s[0]) * w + (y - s[1]) * h) / (w * w + h * h)))
    return math.hypot(x - s[0] - t * w, y - s[1] - t * h)


def _apart(s: tuple[float, ...], t: tuple[float, ...]) -> float | None:
    """Distance between two parallel lines, None when they are not parallel."""
    w, h, w2, h2 = s[2] - s[0], s[3] - s[1], t[2] - t[0], t[3] - t[1]
    n = math.hypot(w, h)
    if abs(w * h2 - h * w2) > 0.05 * n * math.hypot(w2, h2):
        return None
    return abs(((t[0] + t[2]) / 2.0 - s[0]) * h - ((t[1] + t[3]) / 2.0 - s[1]) * w) / n


def _same_line(s: tuple[float, ...], t: tuple[float, ...]) -> bool:
    d = _apart(s, t)
    return d is not None and d <= 0.25


def _same_member(s: tuple[float, ...], t: tuple[float, ...]) -> bool:
    """Two of the parallel lines that draw one member (its flanges and web)."""
    if (d := _apart(s, t)) is None or d > 0.4:
        return False
    n = math.hypot(t[2] - t[0], t[3] - t[1])
    ux, uy = (t[2] - t[0]) / n, (t[3] - t[1]) / n
    a, b = sorted(((s[0] - t[0]) * ux + (s[1] - t[1]) * uy, (s[2] - t[0]) * ux + (s[3] - t[1]) * uy))
    return min(b, n) - max(a, 0.0) > 0.3
