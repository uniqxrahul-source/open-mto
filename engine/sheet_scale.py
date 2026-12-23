"""Scale of a PDF sheet from its own dimensions: every written dimension is measured on its dimension line.

The scale in the title block is wrong as soon as a sheet is plotted on another paper size, so it is only used
to compare. A dimension "5890" votes for a scale when it stands in the middle of a piece of dimension line
between two cross lines; the scale most dimensions agree on is the scale of the sheet. Details drawn at
another scale form their own group and get their own area.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

PT_MM = 25.4 / 72.0
Seg = tuple[float, float, float, float]
SAME = 0.006  # votes within 0.6 % are the same scale


def dimension_figures(words: list[tuple[Any, ...]], smallest: float = 100.0) -> list[tuple[float, float, float, float, bool]]:
    """(value in mm, x, y, height, upright) of every plain number of 2 to 6 digits, from `smallest` up; 4.21 is metres."""
    out = []
    for w in words:
        t = str(w[4]).strip().strip("()[]=:;,.'")
        metres = re.fullmatch(r"\d{1,3}\.\d{2,3}", t) is not None
        if not metres and not re.fullmatch(r"\d{1,3},\d{3}|\d{2,6}", t):
            continue
        v = round(float(t) * 1000.0, 1) if metres else float(t.replace(",", ""))
        wide, tall = w[2] - w[0], w[3] - w[1]
        if (t[0] != "0" or metres) and v >= smallest:
            out.append((v, (w[0] + w[2]) / 2.0, (w[1] + w[3]) / 2.0, min(wide, tall), tall > wide))
    return out


def dimension_votes(figures: list[tuple[float, float, float, float, bool]], lines: list[Seg]) -> list[dict[str, Any]]:
    """For each figure the pieces of dimension line it can belong to: {"n" figure, "mm", "k" mm per point, "a", "b"}."""
    cell = 40.0
    grid: dict[tuple[int, int], set[int]] = defaultdict(set)
    for i, (x0, y0, x1, y1) in enumerate(lines):
        n = int(math.hypot(x1 - x0, y1 - y0) / (cell / 2.0)) + 1
        for j in range(n + 1):
            grid[(int((x0 + (x1 - x0) * j / n) // cell), int((y0 + (y1 - y0) * j / n) // cell))].add(i)

    def near(x: float, y: float) -> set[int]:
        cx, cy = int(x // cell), int(y // cell)
        return set().union(*(grid.get((cx + a, cy + b), set()) for a in (-1, 0, 1) for b in (-1, 0, 1)))

    cuts: dict[int, tuple[float, float, float, list[float]]] = {}

    def breaks(i: int) -> tuple[float, float, float, list[float]]:
        """Direction, length and the places where other lines cross line i."""
        if i not in cuts:
            x0, y0, x1, y1 = lines[i]
            n = math.hypot(x1 - x0, y1 - y0)
            ux, uy = (x1 - x0) / n, (y1 - y0) / n
            at = [0.0, n]
            others: set[int] = set()
            for j in range(int(n / cell) + 2):
                others |= near(x0 + ux * min(n, j * cell), y0 + uy * min(n, j * cell))
            for o in others - {i}:
                a0, b0, a1, b1 = lines[o]
                p, q = (a0 - x0) * -uy + (b0 - y0) * ux, (a1 - x0) * -uy + (b1 - y0) * ux
                m = math.hypot(a1 - a0, b1 - b0)
                if m < 1.0 or abs(p - q) / m < 0.4 or min(p, q) > 1.0 or max(p, q) < -1.0:
                    continue
                f = min(1.0, max(0.0, p / (p - q)))
                t = (a0 + f * (a1 - a0) - x0) * ux + (b0 + f * (b1 - b0) - y0) * uy
                if -1.0 <= t <= n + 1.0:
                    at.append(t)
            at.sort()
            keep = [at[0]]
            keep += [b for a, b in zip(at, at[1:]) if b - a > 0.4]
            cuts[i] = (ux, uy, n, keep)
        return cuts[i]

    votes = []
    for n, (mm, x, y, h, upright) in enumerate(figures):
        found = []
        for i in near(x, y):
            x0, y0, x1, y1 = lines[i]
            if math.hypot(x1 - x0, y1 - y0) < 3.0 * h:
                continue
            if (abs(y1 - y0) if upright else abs(x1 - x0)) < 0.97 * math.hypot(x1 - x0, y1 - y0):
                continue
            ux, uy, length, at = breaks(i)
            off, t = abs((x - x0) * -uy + (y - y0) * ux), (x - x0) * ux + (y - y0) * uy
            if off <= 2.2 * h and 0 < t < length:
                found.append((off, i, t))
        for off, i, t in sorted(found)[:3]:
            ux, uy, _, at = breaks(i)
            left, right = [v for v in at if v < t][-12:], [v for v in at if v > t][:12]
            for a in left:
                for b in right:
                    if abs((a + b) / 2.0 - t) <= max(0.35 * h, 0.03 * (b - a)) and b - a > 1.5 * h:
                        x0, y0 = lines[i][:2]
                        votes.append({"n": n, "mm": mm, "k": mm / (b - a), "a": (x0 + ux * a, y0 + uy * a), "b": (x0 + ux * b, y0 + uy * b)})
    return votes


def scale_groups(figures: list[tuple[float, float, float, float, bool]], lines: list[Seg]) -> list[dict[str, Any]]:
    """Scales the figures agree on, most used first: {"k" mm per point, "dims" number of dimensions that agree,
    "span" longest of them in mm, "at" their pieces of line, "box" area they stand in}."""
    votes = dimension_votes(figures, lines)
    out: list[dict[str, Any]] = []
    while votes:
        votes.sort(key=lambda v: v["k"])
        best: list[dict[str, Any]] = []
        score = 0.0
        j = 0
        for i, v in enumerate(votes):
            while v["k"] > votes[j]["k"] * (1 + SAME):
                j += 1
            group = votes[j : i + 1]
            # long dimensions say more: a tick 0.5 pt off matters less on them. Different figures say much more than
            # one figure repeated: in a row of equal pieces every figure is also the middle of three of them.
            weight: dict[float, float] = {}
            count: dict[float, set[int]] = defaultdict(set)
            for q in group:
                weight[q["mm"]] = max(weight.get(q["mm"], 0.0), min(1.0, math.dist(q["a"], q["b"]) / 60.0))
                count[q["mm"]].add(q["n"])
            s = sum(w * (1.0 + 0.2 * math.log(len(count[mm]))) for mm, w in weight.items())
            if s > score:
                best, score = group, s
        if len({q["n"] for q in best}) < 2:
            break
        # one piece per figure, then a mean weighted by length
        one: dict[int, dict[str, Any]] = {}
        mid = sorted(q["k"] for q in best)[len(best) // 2]
        for q in best:
            if q["n"] not in one or abs(q["k"] - mid) < abs(one[q["n"]]["k"] - mid):
                one[q["n"]] = q
        best = list(one.values())
        k = sum(q["mm"] for q in best) / sum(math.dist(q["a"], q["b"]) for q in best)
        xs, ys = [p[0] for q in best for p in (q["a"], q["b"])], [p[1] for q in best for p in (q["a"], q["b"])]
        out.append({"k": k, "dims": len(best), "score": round(score, 1), "values": len({q["mm"] for q in best}), "span": max(q["mm"] for q in best), "at": best, "box": (min(xs), min(ys), max(xs), max(ys))})
        votes = [v for v in votes if v["n"] not in one]
    return out


def _straight(lines: list[Seg], least: float = 60.0) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Level and upright lines with their pieces joined: (y, x0, x1) and (x, y0, y1), at least `least` long."""
    out = []
    for k in (1, 0):
        rows: dict[int, list[tuple[float, float, float]]] = defaultdict(list)
        for s in lines:
            if abs(s[k] - s[k + 2]) < 0.15:
                rows[round(s[k] * 2)].append((min(s[1 - k], s[3 - k]), max(s[1 - k], s[3 - k]), s[k]))
        joined = []
        for ps in rows.values():
            ps.sort()
            a, b, c = ps[0]
            for a2, b2, _ in ps[1:]:
                if a2 <= b + 1.0:
                    b = max(b, b2)
                else:
                    joined.append((c, a, b))
                    a, b = a2, b2
            joined.append((c, a, b))
        out.append(sorted(j for j in joined if j[2] - j[1] >= least))
    return out[0], out[1]


def frame_around(x: float, y: float, level: list[tuple[float, float, float]], upright: list[tuple[float, float, float]]) -> tuple[float, float, float, float] | None:
    """The smallest closed frame of lines around a point (the box a detail is drawn in)."""
    tol = 2.0
    tops = sorted((q for q in level if q[0] < y and q[1] <= x <= q[2]), key=lambda q: -q[0])[:25]
    lows = sorted((q for q in level if q[0] > y and q[1] <= x <= q[2]), key=lambda q: q[0])[:25]
    left = sorted((q for q in upright if q[0] < x and q[1] <= y <= q[2]), key=lambda q: -q[0])[:25]
    right = sorted((q for q in upright if q[0] > x and q[1] <= y <= q[2]), key=lambda q: q[0])[:25]
    best = None
    for a in left:
        for b in right:
            ts = [t for t in tops if t[1] <= a[0] + tol and t[2] >= b[0] - tol and a[1] <= t[0] + tol and b[1] <= t[0] + tol]
            for t in ts:
                for u in lows:
                    if u[1] <= a[0] + tol and u[2] >= b[0] - tol and a[2] >= u[0] - tol and b[2] >= u[0] - tol:
                        size = (b[0] - a[0]) * (u[0] - t[0])
                        if min(b[0] - a[0], u[0] - t[0]) >= 60.0 and (best is None or size < best[0]):
                            best = (size, (a[0], t[0], b[0], u[0]))
    return best[1] if best else None


def sheet_scales(words: list[tuple[Any, ...]], lines: list[Seg], width: float, height: float, written: tuple[float, ...] = ()) -> list[dict[str, Any]]:
    """[{"box" or None for the whole sheet, "k" mm per point, "dims", "spread" % between them,
    "near" where those dimensions stand: away from there another scale is possible}]. A detail counts only
    with its own dimensions; where nothing agrees there is no scale, and the user has to set it. `written` are the
    scales noted on the sheet (50 for 1:50): never used alone, but one that agrees with the dimensions confirms them."""

    def answer(g: dict[str, Any], box: tuple[float, float, float, float] | None) -> dict[str, Any]:
        off = [abs(q["mm"] / math.dist(q["a"], q["b"]) / g["k"] - 1.0) for q in g["at"]]
        return {"box": box, "k": g["k"], "dims": g["dims"], "spread": round(100.0 * sum(off) / len(off), 2), "near": [round(v, 1) for v in g["box"]]}

    def noted(g: dict[str, Any]) -> bool:
        return any(abs(g["k"] / (w * PT_MM) - 1.0) < 0.01 for w in written)

    def apart(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
        return a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1]

    figures = dimension_figures(words)
    out = []
    used: list[tuple[float, float]] = []
    groups = [g for g in scale_groups(figures, lines) if g["dims"] >= 3]
    # a wide group before a detail; one that the sheet also states before one that it does not
    main = next((g for g in groups if noted(g) and g["score"] >= 0.6 * groups[0]["score"]), groups[0] if groups else None)
    if main:
        wide = max((main["box"][2] - main["box"][0]) / width, (main["box"][3] - main["box"][1]) / height)
        rival = any(g is not main and g["values"] >= 3 and g["score"] > 0.6 * main["score"] and not apart(g["box"], main["box"]) for g in groups)
        if (main["dims"] >= 5 and wide >= 0.25 if noted(main) else main["dims"] >= 5 and main["values"] >= 3 and wide >= 0.4) and not rival:
            out.append(answer(main, None))
            used = [((q["a"][0] + q["b"][0]) / 2.0, (q["a"][1] + q["b"][1]) / 2.0) for q in main["at"]]
    level, upright = _straight(lines)
    boxes: dict[tuple[float, float, float, float], list[Any]] = defaultdict(list)
    for f in dimension_figures(words, 30.0):
        box = frame_around(f[1], f[2], level, upright)
        if box and (box[2] - box[0]) * (box[3] - box[1]) < 0.4 * width * height and not any(box[0] <= x <= box[2] and box[1] <= y <= box[3] for x, y in used):
            boxes[box].append(f)
    for box, fs in boxes.items():
        g = next(iter(scale_groups(fs, lines)), None)
        # two equal figures can agree by chance on a wrong pair of lines
        if g and (g["values"] >= 2 and g["dims"] >= 3 or g["dims"] >= 4):
            out.append(answer(g, tuple(round(v, 1) for v in box)))
    if used and main:
        # a detail without a frame, standing clear of the rest: its dimensions and a margin around them
        for g in groups:
            b = g["box"]
            if g is main or g["dims"] < 4 or g["values"] < 3 or not apart(b, main["box"]):
                continue
            if any(s["box"] and not apart(b, s["box"]) for s in out):
                continue
            pad = 0.25 * max(b[2] - b[0], b[3] - b[1])
            box = [max(0.0, b[0] - pad), max(0.0, b[1] - pad), min(width, b[2] + pad), min(height, b[3] + pad)]
            m = main["box"]
            if b[0] > m[2]:
                box[0] = max(box[0], (b[0] + m[2]) / 2.0)
            elif b[2] < m[0]:
                box[2] = min(box[2], (b[2] + m[0]) / 2.0)
            elif b[1] > m[3]:
                box[1] = max(box[1], (b[1] + m[3]) / 2.0)
            else:
                box[3] = min(box[3], (b[3] + m[1]) / 2.0)
            out.append(answer(g, tuple(round(v, 1) for v in box)))
    return out


def page_lines(page: Any, shortest: float = 0.8) -> list[Seg]:
    """All straight lines of a PDF page as you see it (page rotation applied), in points."""
    m = page.rotation_matrix
    out: list[Seg] = []
    seen: set[tuple[int, int, int, int]] = set()

    def put(p: Any, q: Any) -> None:
        x0, y0 = p[0] * m.a + p[1] * m.c + m.e, p[0] * m.b + p[1] * m.d + m.f
        x1, y1 = q[0] * m.a + q[1] * m.c + m.e, q[0] * m.b + q[1] * m.d + m.f
        if math.hypot(x1 - x0, y1 - y0) < shortest:
            return
        key = (round(x0 * 20), round(y0 * 20), round(x1 * 20), round(y1 * 20))
        if key not in seen and (key[2], key[3], key[0], key[1]) not in seen:
            seen.add(key)
            out.append((x0, y0, x1, y1))

    for d in page.get_cdrawings():
        for it in d.get("items", []):
            if it[0] == "l":
                put(it[1], it[2])
            elif it[0] == "re":
                x0, y0, x1, y1 = it[1][:4]
                for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
                    put(a, b)
            elif it[0] == "qu":
                ul, ur, ll, lr = it[1]
                for a, b in ((ul, ur), (ur, lr), (lr, ll), (ll, ul)):
                    put(a, b)
    return out
