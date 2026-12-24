"""Grid-line detection and bay-by-bay counting of members drawn as continuous lines.

Works on a sheet context (DXF viewport or PDF page) from the 7-step workflow:
texts (x, y, text) and segments (x1, y1, x2, y2, raw_len, layer), with
`unit_to_m` converting drawing units to metres.

Rule followed (user's locked rule 1 + 3): count every member per bay, grid by grid;
members sitting ON TOP of frames (purlins on rafters) run frame centre-line to
centre-line with no deduction, and the end bays run to the end of the drawn line
(outer edge / overhang).
"""

from __future__ import annotations

from collections import defaultdict
import math
import re
import statistics
from typing import Any


def _xy_grids(ctx: dict[str, Any]) -> dict[str, Any] | None:
    """Grids named X1, X2 ... across Y1, Y2 ...: the longer family is numbered, the other one takes the place of the
    letters. "prefix" is the letter of the numbered family, so that its names can be written in full."""
    tol = 1.5 / max(ctx["unit_to_m"], 1e-6)
    lines: dict[str, tuple[int, dict[int, float]]] = {}
    for name in "XY":
        spots = [(x, y, int(m.group(1))) for x, y, t in ctx["texts"] for m in [re.fullmatch(name + r"\s?-?(\d{1,2})", t.strip().upper())] if m]
        best: tuple[int, dict[int, float]] = (0, {})
        for coord in (0, 1):  # the row of bubbles runs along this coordinate
            for ref in spots:
                row: dict[int, float] = {}
                for q in sorted(spots, key=lambda q: abs(q[1 - coord] - ref[1 - coord])):
                    if abs(q[1 - coord] - ref[1 - coord]) <= tol:
                        row.setdefault(q[2], q[coord])
                if len(row) > len(best[1]):
                    best = (coord, row)
        at = [p for _, p in sorted(best[1].items())]
        steps = {b > a for a, b in zip(at, at[1:])}
        if len(at) < 2 or len(steps) != 1:  # grid numbers only go up or only go down
            return None
        lines[name] = best
    num, let = ("X", "Y") if len(lines["X"][1]) >= len(lines["Y"][1]) else ("Y", "X")
    if len(lines[num][1]) < 3 or lines[num][0] == lines[let][0]:
        return None
    return {
        "num_axis": "x" if lines[num][0] == 0 else "y",
        "num": sorted(lines[num][1].items()),
        "let": sorted(((f"{let}{n}", p) for n, p in lines[let][1].items()), key=lambda k: k[1]),
        "prefix": num,
    }


def detect_grids(ctx: dict[str, Any]) -> dict[str, Any] | None:
    """
    Find the grid bubbles: numbered grids (1, 2, 3 ...) and lettered grids (A, B, C ...).
    Returns {"num_axis": "y"|"x", "num": [(value, pos)], "let": [(letter, pos)]} where
    num_axis "y" means numbered grid LINES are horizontal (bubbles stacked in a column),
    so numbered positions are y values and lettered positions are x values.
    """
    xy = _xy_grids(ctx)
    if xy:
        return xy
    u_m = ctx["unit_to_m"]
    tol = 1.5 / max(u_m, 1e-6)
    nums = [(x, y, int(t.strip())) for x, y, t in ctx["texts"] if re.fullmatch(r"\d{1,2}", t.strip()) and 0 < int(t.strip()) <= 60]
    lets = [(x, y, t.strip().upper()) for x, y, t in ctx["texts"] if re.fullmatch(r"[A-Z]{1,2}\d{0,2}", t.strip().upper()) and t.strip().upper() not in ("X", "Y")]

    def _best_line(items: list[tuple[float, float, Any]], coord: int) -> list[tuple[float, float, Any]]:
        # largest group of distinct labels sharing (nearly) the same x (coord=0) or y (coord=1)
        best: list[tuple[float, float, Any]] = []
        for it in items:
            # nearest first: a view number beside the bubbles must not take the place of the bubble "1"
            grp = sorted((o for o in items if abs(o[coord] - it[coord]) <= tol), key=lambda o: round(abs(o[coord] - it[coord]) * u_m, 1))
            uniq: dict[Any, tuple[float, float, Any]] = {}
            for o in grp:
                uniq.setdefault(o[2], o)
            if len(uniq) > len(best):
                best = list(uniq.values())
        return best

    def _full_line(items: list[tuple[float, float, Any]], coord: int) -> list[tuple[float, float, Any]]:
        # every bubble on the best line (duplicates kept: OCR reads '17' as '1')
        best = _best_line(items, coord)
        if not best:
            return best
        ref = statistics.median(b[coord] for b in best)
        line = sorted({(o[0], o[1], o[2]) for o in items if abs(o[coord] - ref) <= tol}, key=lambda o: o[1 - coord])
        vals = [o[2] for o in line]
        # renumber when most readings follow 1, 2, 3 ... in drawing order
        start = vals[0]
        seq_ok = sum(1 for i, v in enumerate(vals) if v == start + i)
        if len(line) >= 4 and seq_ok >= 0.7 * len(line):
            line = [(o[0], o[1], start + i) for i, o in enumerate(line)]
        else:
            uniq: dict[Any, tuple[float, float, Any]] = {}
            for o in sorted(line, key=lambda o: round(abs(o[coord] - ref) * u_m, 1)):  # nearest to the row first
                uniq.setdefault(o[2], o)
            line = sorted(uniq.values(), key=lambda o: o[1 - coord])
        return line

    num_col, num_row = _full_line(nums, 0), _full_line(nums, 1)
    if max(len(num_col), len(num_row)) < 3:
        return None
    if len(num_col) >= len(num_row):
        num_axis, num = "y", sorted(((n, y) for _, y, n in num_col), key=lambda k: k[0])
        let_items = _best_line(lets, 1)
        let = sorted(((t, x) for x, _, t in let_items), key=lambda k: k[1])
    else:
        num_axis, num = "x", sorted(((n, x) for x, _, n in num_row), key=lambda k: k[0])
        let_items = _best_line(lets, 0)
        let = sorted(((t, y) for _, y, t in let_items), key=lambda k: k[1])
    # Lettered bubbles are optional (OCR often misses letters inside circles); counting then
    # falls back to frame-based rules.
    if len(let) < 2:
        let = []
    return {"num_axis": num_axis, "num": num, "let": let}


def count_runs_across_frames(
    ctx: dict[str, Any],
    grids: dict[str, Any],
    segs: list[tuple[float, float, float, float, float, str]],
    min_overlap_m: float = 1.0,
    spacing_range_m: tuple[float, float] = (0.6, 3.5),
) -> dict[str, Any] | None:
    """
    Count purlin-type members: long straight lines parallel to the LETTERED grids
    (i.e. crossing the numbered frames), lying between the outer lettered grids.
    Each line is split at every numbered frame it crosses -> one piece per bay.

    Excluded automatically:
    - grid lines themselves (they run out to the grid bubbles),
    - beam/column outlines (two parallel lines closer than 0.3 m),
    - lines on grid / centre / defpoint layers.
    Returns {"bays": [(label, qty, avg_len_m, total_len_m)], "lines": n, "pieces": n, "spacing_m": s}.
    """
    u_m = ctx["unit_to_m"]
    num_axis = grids["num_axis"]
    frames = sorted(p for _, p in grids["num"])
    frame_lbl = {round(p, 3): n for n, p in grids["num"]}
    let_pos = [p for _, p in grids["let"]]
    lo_let, hi_let = (min(let_pos), max(let_pos)) if let_pos else (-math.inf, math.inf)
    if len(frames) < 2:
        return None
    bubble_num_axis = statistics.median(p for p in (_bubble_coord(ctx, grids))) if grids["let"] else math.inf
    min_len = 2.0 / u_m
    typ_bay_raw = statistics.median(frames[i + 1] - frames[i] for i in range(len(frames) - 1))

    # Lines parallel to lettered grids: if numbered frames are horizontal (num_axis y),
    # purlins are vertical (constant x).
    cands: list[tuple[float, float, float, str]] = []  # (across_pos, start, end, layer)
    for x1, y1, x2, y2, l_raw, layer in segs:
        if l_raw < min_len or re.search(r"GRID|AXIS|CENT|DEFPOINT|DIM|TEXT|TABLE", str(layer), re.I):
            continue
        if num_axis == "y":
            if abs(x1 - x2) > 0.01 * l_raw:
                continue
            across, a, b = (x1 + x2) / 2.0, min(y1, y2), max(y1, y2)
        else:
            if abs(y1 - y2) > 0.01 * l_raw:
                continue
            across, a, b = (y1 + y2) / 2.0, min(x1, x2), max(x1, x2)
        margin = 0.6 / u_m
        if not (lo_let - margin <= across <= hi_let + margin):
            continue
        # grid lines run out to the lettered bubbles; members stop near the outer frames
        if min(abs(a - bubble_num_axis), abs(b - bubble_num_axis)) <= min(1.5 / u_m, 0.3 * typ_bay_raw):
            continue
        # grid lines also run well past the outer frames (out to their bubbles): purlins stop
        # within about a cantilever of the last frame they sit on
        if a < frames[0] - 0.45 * typ_bay_raw or b > frames[-1] + 0.45 * typ_bay_raw:
            continue
        # must cross at least one frame by min_overlap on both sides (a real run over frames)
        if sum(1 for f in frames if a + min_overlap_m / u_m < f < b - min_overlap_m / u_m) < 1:
            continue
        cands.append((across, a, b, str(layer)))
    if not cands:
        return None

    # Merge duplicates (same line drawn twice) and drop outline pairs (< 0.3 m apart)
    cands.sort(key=lambda c: c[0])
    clusters: list[list[tuple[float, float, float, str]]] = []
    for c in cands:
        if clusters and c[0] - clusters[-1][-1][0] <= 0.3 / u_m:
            clusters[-1].append(c)
        else:
            clusters.append([c])
    lines: list[tuple[float, float, float]] = []
    for cl in clusters:
        distinct = sorted({round(c[0] * u_m, 1) for c in cl})
        if len(distinct) >= 2 and (max(c[0] for c in cl) - min(c[0] for c in cl)) * u_m >= 0.08:
            continue  # two faces of a beam / column, not a purlin
        # PDF exports break one purlin into pieces: join pieces with gaps up to 1.5 m
        spans = sorted((c[1], c[2]) for c in cl)
        merged: list[list[float]] = []
        for a, b in spans:
            if merged and a <= merged[-1][1] + 1.5 / u_m:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        a, b = max(merged, key=lambda m: m[1] - m[0])
        if len(merged) > 1:
            a, b = merged[0][0], merged[-1][1]
        lines.append((statistics.mean(c[0] for c in cl), a, b))
    if len(lines) < 3:
        return None

    # The member family must be regularly spaced (purlin spacing)
    gaps = [(lines[i + 1][0] - lines[i][0]) * u_m for i in range(len(lines) - 1)]
    typ_gap = statistics.median(gaps)
    # Spacing checked against the bay length too, so a wrong page scale (fit-to-page PDFs)
    # does not hide a regular purlin family; the piece COUNT does not depend on scale.
    typ_bay = statistics.median(frames[i + 1] - frames[i] for i in range(len(frames) - 1)) * u_m
    in_abs = spacing_range_m[0] <= typ_gap <= spacing_range_m[1]
    in_rel = typ_bay > 0 and 0.06 <= typ_gap / typ_bay <= 0.60
    if not (in_abs or in_rel):
        return None

    bays: dict[tuple[int, int], list[float]] = defaultdict(list)
    bay_across: dict[tuple[int, int], list[float]] = defaultdict(list)
    drawn: dict[str, list[tuple[float, ...]]] = defaultdict(list)  # piece end points in drawing units, per bay
    for acr, a, b in lines:
        for i in range(len(frames) - 1):
            f0, f1 = frames[i], frames[i + 1]
            ov0, ov1 = max(a, f0), min(b, f1)
            if (ov1 - ov0) * u_m < min_overlap_m:
                continue
            # end bays run to the end of the drawn line (overhang past the outer frame)
            if i == 0 and a < f0:
                ov0 = a
            if i == len(frames) - 2 and b > f1:
                ov1 = b
            n0, n1 = frame_lbl.get(round(f0, 3), i + 1), frame_lbl.get(round(f1, 3), i + 2)
            bays[(min(n0, n1), max(n0, n1))].append((ov1 - ov0) * u_m)
            bay_across[(min(n0, n1), max(n0, n1))].append(acr)
            drawn[f"GL{min(n0, n1)}-GL{max(n0, n1)}"].append((acr, ov0, acr, ov1) if num_axis == "y" else (ov0, acr, ov1, acr))

    out = []
    widths: dict[str, float] = {}
    for (n0, n1), lens in sorted(bays.items()):
        out.append((f"GL{n0}-GL{n1}", len(lens), round(statistics.mean(lens), 3), round(sum(lens), 3)))
        acc = bay_across[(n0, n1)]
        widths[f"GL{n0}-GL{n1}"] = round((max(acc) - min(acc)) * u_m, 3) if len(acc) >= 2 else 0.0
    # Purlin cleats: one at every frame the line sits on, plus one at the far end when the
    # line stops on a support that is not a grid frame (e.g. a V-shaped gable rafter).
    cleats = 0
    for _, a, b in lines:
        on = [f for f in frames if a - 0.3 / u_m <= f <= b + 0.3 / u_m]
        cleats += len(on)
        for end in (a, b):
            if not any(abs(end - f) * u_m <= 1.0 for f in frames) and not (frames[0] - 1.5 / u_m <= end <= frames[0] or frames[-1] <= end <= frames[-1] + 1.5 / u_m):
                if frames[0] < end < frames[-1]:
                    cleats += 1
    gaps_m = [round((lines[i + 1][0] - lines[i][0]) * u_m, 3) for i in range(len(lines) - 1)]
    return {
        "bays": out,
        "lines": len(lines),
        "pieces": sum(b[1] for b in out),
        "spacing_m": round(typ_gap, 3),
        "gaps_m": gaps_m,
        "n_bays": len(out),
        "cleats": cleats,
        "bay_width_m": widths,
        "drawn": dict(drawn),
    }


def _join_dashes(segs: list[tuple[Any, ...]], gap: float, dash: float) -> list[tuple[Any, ...]]:
    """Slanting dash-dot lines as whole lines: pieces on one line with at most `gap` between them become one when a
    piece shorter than `dash` is among them. Longer pieces that only meet end to end are separate rods."""
    lines: dict[int, list[list[Any]]] = defaultdict(list)  # by whole degree
    for x1, y1, x2, y2, ln, layer in sorted(segs, key=lambda s: -s[4]):
        ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180.0
        for d in (0, -1, 1, -2, 2):
            hit = next((q for q in lines[(int(ang) + d) % 180] if abs((x1 - q[0]) * q[3] - (y1 - q[1]) * q[2]) <= 0.4 * gap and abs((x2 - q[0]) * q[3] - (y2 - q[1]) * q[2]) <= 0.4 * gap), None)
            if hit:
                break
        else:
            hit = [x1, y1, (x2 - x1) / ln, (y2 - y1) / ln, layer, []]
            lines[int(ang)].append(hit)
        hit[5].append((*sorted((x - hit[0]) * hit[2] + (y - hit[1]) * hit[3] for x, y in ((x1, y1), (x2, y2))), (x1, y1, x2, y2, ln, layer)))
    out = []
    for x0, y0, ux, uy, layer, spans in (q for group in lines.values() for q in group):
        runs: list[list[Any]] = []
        for a, b, seg in sorted(spans):
            if runs and a <= runs[-1][1] + gap:
                runs[-1][1] = max(runs[-1][1], b)
                runs[-1][2].append(seg)
            else:
                runs.append([a, b, [seg]])
        for a, b, parts in runs:
            if len(parts) > 1 and min(q[4] for q in parts) < dash:
                out.append((x0 + a * ux, y0 + a * uy, x0 + b * ux, y0 + b * uy, b - a, layer))
            else:
                out.extend(parts)
    return out


def count_bracing_diagonals(
    ctx: dict[str, Any],
    grids: dict[str, Any],
    segs: list[tuple[float, float, float, float, float, str]],
) -> dict[str, Any] | None:
    """
    Roof / wall X-bracing drawn as diagonal lines between grid points. Keeps diagonals
    (15-75 deg) inside the grid area whose length is within 0.6-1.6 x the typical
    diagonal (drops long rafters / chamfer lines). Length = drawn line (work point to work
    point). Grouped by the bay (pair of numbered frames) the diagonal sits in.
    """
    u_m = ctx["unit_to_m"]
    num_axis = grids["num_axis"]
    frames = sorted(p for _, p in grids["num"])
    frame_lbl = {round(p, 3): n for n, p in grids["num"]}
    lets = [p for _, p in grids["let"]] or [-math.inf, math.inf]
    m = 1.0 / u_m
    cands = []
    seen: set[tuple[int, int, int, int]] = set()
    slanting = [s for s in segs if min(abs(s[2] - s[0]), abs(s[3] - s[1])) >= 0.27 * s[4] > 0 and not re.search(r"GRID|AXIS|CENT|DEFPOINT|DIM|TEXT|TABLE|HATCH", str(s[5]), re.I)]
    for x1, y1, x2, y2, l_raw, layer in _join_dashes(slanting, 0.25 / u_m, 1.5 / u_m):
        if re.search(r"GRID|AXIS|CENT|DEFPOINT|DIM|TEXT|TABLE|HATCH", str(layer), re.I):
            continue
        dx, dy = abs(x2 - x1), abs(y2 - y1)
        if l_raw * u_m < 2.0 or dx < 0.27 * l_raw or dy < 0.27 * l_raw:
            continue
        along = ((y1 + y2) / 2.0) if num_axis == "y" else ((x1 + x2) / 2.0)
        across = ((x1 + x2) / 2.0) if num_axis == "y" else ((y1 + y2) / 2.0)
        if not (min(frames) - m <= along <= max(frames) + m and min(lets) - m <= across <= max(lets) + m):
            continue
        key = tuple(sorted([(round(x1 * u_m * 20), round(y1 * u_m * 20)), (round(x2 * u_m * 20), round(y2 * u_m * 20))]))
        key = (key[0][0], key[0][1], key[1][0], key[1][1])
        if key in seen:
            continue
        seen.add(key)
        cands.append((along, l_raw * u_m, (x1, y1, x2, y2)))
    if len(cands) < 2:
        return None
    typ = statistics.median(c[1] for c in cands)
    keep = [c for c in cands if 0.6 * typ <= c[1] <= 1.6 * typ]
    bays: dict[str, list[float]] = defaultdict(list)
    drawn: dict[str, list[tuple[float, ...]]] = defaultdict(list)
    for along, lm, seg in keep:
        lbl = "outside grid"
        for f0, f1 in zip(frames, frames[1:]):
            if f0 <= along <= f1:
                n0, n1 = frame_lbl.get(round(f0, 3)), frame_lbl.get(round(f1, 3))
                lbl = f"GL{min(n0, n1)}-GL{max(n0, n1)}"
                break
        bays[lbl].append(round(lm, 3))
        drawn[lbl].append(seg)
    def _bay_key(k: str) -> tuple[int, str]:
        mm = re.match(r"GL(\d+)", k)
        return (int(mm.group(1)) if mm else 999, k)

    return {"rods": len(keep), "dropped": len(cands) - len(keep), "bays": {k: bays[k] for k in sorted(bays, key=_bay_key)}, "drawn": dict(drawn)}


def _bubble_coord(ctx: dict[str, Any], grids: dict[str, Any]) -> list[float]:
    """Coordinate (along the numbered-frame axis) of the lettered grid bubbles."""
    u_m = ctx["unit_to_m"]
    tol = 1.5 / max(u_m, 1e-6)
    want = {t for t, _ in grids["let"]}
    out = []
    for x, y, t in ctx["texts"]:
        tt = t.strip().upper()
        if tt in want:
            pos_across = x if grids["num_axis"] == "y" else y
            if any(abs(pos_across - p) <= tol for lt, p in grids["let"] if lt == tt):
                out.append(y if grids["num_axis"] == "y" else x)
    return out or [math.inf]


def grid_dimension_scale(texts: list[tuple[float, float, str]], align_tol: float = 3.0) -> tuple[float, int] | None:
    """
    Drawing scale from the grid itself: bubbles (A, B, C... or 1, 2, 3...) lined up in a row
    or column, and the dimension figures written between neighbouring bubbles
    (e.g. '8000' between grids 1 and 2). Each match gives metres per drawing unit
    = value_mm / 1000 / bubble distance. Returns (m_per_unit, n_matches) for the best
    consensus (within 1.5 %, at least 3 matches on 2+ different values), else None.
    Works on PDFs printed "fit to page", where the written 1:100 is no longer true.
    """
    bubbles = [(x, y, t.strip().upper()) for x, y, t in texts if re.fullmatch(r"[A-Z]|\d{1,2}", t.strip().upper())]
    dims = []
    for x, y, t in texts:
        tt = t.strip().replace(",", "")
        if re.fullmatch(r"\d{3,5}", tt) and 300 <= int(tt) <= 30000:
            dims.append((x, y, float(tt)))
    if len(bubbles) < 3 or not dims:
        return None
    ratios: list[tuple[float, float]] = []
    for coord in (0, 1):  # 0: bubbles in a row (same y) spaced along x; 1: column spaced along y
        other = 1 - coord
        used: set[tuple[int, ...]] = set()
        for b in bubbles:
            row = sorted({(o[coord], o[2]) for o in bubbles if abs(o[other] - b[other]) <= align_tol}, key=lambda k: k[0])
            if len(row) < 3:
                continue
            key = tuple(round(p) for p, _ in row)
            if key in used:
                continue
            used.add(key)
            for (p0, _), (p1, _) in zip(row, row[1:]):
                gap = p1 - p0
                if gap <= 1e-6:
                    continue
                for dx, dy, val in dims:
                    along, across = (dx, dy) if coord == 0 else (dy, dx)
                    if p0 + 0.25 * gap <= along <= p1 - 0.25 * gap:
                        ratios.append((val / 1000.0 / gap, val))
    if not ratios:
        return None
    ratios.sort()
    best: list[tuple[float, float]] = []
    for r, _ in ratios:
        grp = [q for q in ratios if abs(q[0] - r) / r <= 0.015]
        if len(grp) > len(best):
            best = grp
    if len(best) < 3 or len({v for _, v in best}) < 2:
        return None
    return statistics.median(q[0] for q in best), len(best)


def dimension_chain_scale(texts: list[tuple[float, float, str]], align_tol: float = 3.0) -> tuple[float, int] | None:
    """
    Scale from a chain of dimension figures written along one line (e.g. 5870 5890 5890 ...
    over consecutive grid bays): the distance between the centres of two neighbouring
    figures equals half of each bay, so  m per unit = (v1 + v2) / 2 / 1000 / gap.
    Needs 3+ consistent neighbour pairs (within 2 %). Returns (m_per_unit, n) or None.
    """
    dims = []
    for x, y, t in texts:
        tt = t.strip().replace(",", "")
        if re.fullmatch(r"\d{4,5}", tt) and 1000 <= int(tt) <= 30000:
            dims.append((x, y, float(tt)))
    ratios: list[float] = []
    for coord in (0, 1):
        other = 1 - coord
        done: set[int] = set()
        for i, d in enumerate(dims):
            if i in done:
                continue
            row = sorted((q for q in dims if abs(q[other] - d[other]) <= align_tol), key=lambda q: q[coord])
            done.update(j for j, q in enumerate(dims) if abs(q[other] - d[other]) <= align_tol)
            if len(row) < 4:
                continue
            for a, b in zip(row, row[1:]):
                gap = b[coord] - a[coord]
                if gap > 1e-6 and 0.6 <= a[2] / b[2] <= 1.6:
                    ratios.append(((a[2] + b[2]) / 2.0) / 1000.0 / gap)
    if len(ratios) < 3:
        return None
    best: list[float] = []
    for r in ratios:
        grp = [q for q in ratios if abs(q - r) / r <= 0.02]
        if len(grp) > len(best):
            best = grp
    if len(best) < 3:
        return None
    return statistics.median(best), len(best)
