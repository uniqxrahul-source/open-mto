#!/usr/bin/env python3
"""open-mto command line - steel material take-off from DXF / PDF drawings.

Made for people and for AI coding agents (Claude Code, Antigravity, Cursor, ...):

  python mto.py inspect  drawings/                 what sheets, scales, frames and labels the engine sees
  python mto.py render   drawings/ --out review/   sheet images (+ close-ups in full mode) for the agent to LOOK at
  python mto.py takeoff  drawings/ --out mto.xlsx  the take-off (engine), optional --analysis review.json
  python mto.py compare  mto.json reference.xlsx   compare a result with a finished MTO (per profile)
  python mto.py view3d   mto.json --out model.html  3D checking model (one offline HTML file)
  python mto.py view2d   drawing.pdf --out sheets.html  2D sheets with auto scale and snap measuring (one offline HTML file)
  python mto.py schema                             the JSON format of an agent review file

No AI and no internet are needed for any command. See SKILL.md / AGENTS.md for the agent workflow.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from typing import Any

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)


def _collect(paths: list[str]) -> list[tuple[str, bytes]]:
    """Read .dxf / .pdf files from files, folders (recursive) and .zip archives."""
    import io
    import zipfile

    out: list[tuple[str, bytes]] = []
    for p in paths:
        if os.path.isdir(p):
            for dirpath, _, names in os.walk(p):
                for n in sorted(names):
                    if n.lower().endswith((".dxf", ".pdf", ".zip")):
                        out.extend(_collect([os.path.join(dirpath, n)]))
        elif p.lower().endswith(".zip"):
            with zipfile.ZipFile(p) as zf:
                for info in zf.infolist():
                    inner = info.filename.replace("\\", "/").split("/")[-1]
                    if not info.is_dir() and inner.lower().endswith((".pdf", ".dxf")):
                        out.append((inner, zf.read(info)))
        elif p.lower().endswith((".dxf", ".pdf")):
            with open(p, "rb") as f:
                out.append((os.path.basename(p), f.read()))
        else:
            print(f"skipped (not .dxf/.pdf/.zip): {p}", file=sys.stderr)
    if not out:
        sys.exit("No .dxf or .pdf drawings found.")
    return out


def _contexts(files: list[tuple[str, bytes]]) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]], list[str]]:
    from engine.cad_workflow import _build_dxf_contexts
    from engine.pdf_contexts import build_pdf_contexts

    ctxs: list[dict[str, Any]] = []
    excluded: list[str] = []
    reports: list[dict[str, Any]] = []
    notes: list[str] = []
    for name, data in files:
        built = _build_dxf_contexts(name, data) if name.lower().endswith(".dxf") else build_pdf_contexts(name, data, notes)
        if not built:
            notes.append(f"{name}: no sheets found")
            continue
        c, e, r = built
        ctxs += c
        excluded += e
        reports.append(r)
    return ctxs, excluded, reports, notes


# ---------------------------------------------------------------------------------------------


def cmd_inspect(a: argparse.Namespace) -> None:
    from engine.cad_workflow import _view_headings
    from engine.catalog import load_catalog
    from engine.grid_geometry import detect_grids
    from engine.parsers import _extract_profile_tokens

    cat = load_catalog()
    files = _collect(a.paths)
    ctxs, excluded, reports, notes = _contexts(files)
    sheets = []
    for c in ctxs:
        labels: Counter[str] = Counter()
        unresolved: Counter[str] = Counter()
        for _, _, t in c["texts"]:
            for raw, canon, rec in _extract_profile_tokens(t, cat.records):
                (labels if rec else unresolved)[canon if rec else raw] += 1
        grids = detect_grids(c)
        sheets.append(
            {
                "sheet": c["display_title"],
                "role": c["role"],
                "scale_m_per_unit": round(c["unit_to_m"], 6),
                "texts": len(c["texts"]),
                "frame_views": [{"title": h[2], "frames": h[3]} for h in _view_headings(c)],
                "grids": {"numbered": [n for n, _ in grids["num"]], "lettered": [lt for lt, _ in grids["let"]]} if grids else None,
                "section_labels": dict(labels.most_common()),
                "unresolved_labels": dict(unresolved.most_common(20)),
            }
        )
    out = {"files": reports, "sheets": sheets, "excluded_sheets": excluded, "notes": notes}
    if a.json:
        print(json.dumps(out, indent=1, default=str))
        return
    for s in sheets:
        print(f"\n== {s['sheet']}  [{s['role']}]  texts={s['texts']}  1 unit = {s['scale_m_per_unit']} m")
        for fv in s["frame_views"]:
            print(f"   frame view: {fv['title']}  -> x{fv['frames']} frames")
        if s["grids"]:
            print(f"   grids: {s['grids']['numbered'][:30]} / {s['grids']['lettered'][:20]}")
        if s["section_labels"]:
            print("   sections: " + ", ".join(f"{k} x{v}" for k, v in list(s["section_labels"].items())[:20]))
        if s["unresolved_labels"]:
            print("   UNREADABLE / not in database: " + ", ".join(s["unresolved_labels"]))
    if excluded:
        print("\nExcluded (RCC / shoring): " + ", ".join(excluded))
    for n in notes:
        print("note:", n)


def cmd_render(a: argparse.Namespace) -> None:
    """Sheet images for an AI agent to look at (light: overview per page; full: + close-up tiles)."""
    import pymupdf as fitz

    from engine.vector_scale import drop_measurements

    from engine.review import dxf_sheet_text

    os.makedirs(a.out, exist_ok=True)
    written: list[str] = []
    for name, data in _collect(a.paths):
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(name)[0])
        if name.lower().endswith(".dxf"):
            path = os.path.join(a.out, f"{stem}_sheets.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write(dxf_sheet_text(name, data))
            written.append(path)
            continue
        doc = fitz.open(stream=data, filetype="pdf")
        drop_measurements(doc)
        for i, page in enumerate(doc):
            w, h = page.rect.width, page.rect.height
            ov_dpi = max(36, int(a.max_px / (max(w, h) / 72.0)))
            p = os.path.join(a.out, f"{stem}_p{i + 1}_overview.png")
            page.get_pixmap(dpi=ov_dpi).save(p)
            written.append(p)
            if a.mode == "full":
                tile_pt = a.max_px / float(a.dpi) * 72.0
                nx = max(1, int(-(-w // (tile_pt * 0.92))))
                ny = max(1, int(-(-h // (tile_pt * 0.92))))
                for iy in range(ny):
                    for ix in range(nx):
                        x0 = ix * ((w - tile_pt) / (nx - 1)) if nx > 1 else 0.0
                        y0 = iy * ((h - tile_pt) / (ny - 1)) if ny > 1 else 0.0
                        clip = fitz.Rect(x0, y0, min(w, x0 + tile_pt), min(h, y0 + tile_pt))
                        p = os.path.join(a.out, f"{stem}_p{i + 1}_tile_r{iy + 1}c{ix + 1}.png")
                        page.get_pixmap(dpi=a.dpi, clip=clip).save(p)
                        written.append(p)
    print("\n".join(written))
    print(f"\n{len(written)} file(s) in {a.out}  (mode: {a.mode})")


def cmd_takeoff(a: argparse.Namespace) -> None:
    from engine.calculator import compute_steel_rows
    from engine.catalog import load_catalog
    from engine.review import compare_with_engine, review_gap_rows, validate_review
    from engine.excel_exporter import build_clean_mto_excel
    from engine.parsers import run_auto_takeoff

    cat = load_catalog()
    assumptions = json.load(open(a.assumptions, encoding="utf-8")) if a.assumptions else None
    res = run_auto_takeoff(_collect(a.paths), cat.records, assumptions=assumptions)
    rows = res["steel_rows"]
    compare: list[dict[str, Any]] = []
    if a.analysis:
        analysis = validate_review(json.load(open(a.analysis, encoding="utf-8")))
        if a.fill_from_analysis:
            gap = review_gap_rows(rows, analysis, cat.records)
            rows = rows + gap
            res["notes"].append(f"Added {len(gap)} row(s) from the agent review for sections the engine missed.")
        compare = compare_with_engine(rows, analysis, cat.records)
    comp = compute_steel_rows(rows, cat.records)
    xlsx = build_clean_mto_excel(raw_steel=rows, db_records=cat.records, raw_deck=res.get("deck_rows", []), raw_ab=res.get("ab_rows", []))
    with open(a.out, "wb") as f:
        f.write(xlsx)
    side = os.path.splitext(a.out)[0] + ".json"
    with open(side, "w", encoding="utf-8") as f:
        json.dump({"steel_rows": rows, "deck_rows": res.get("deck_rows", []), "ab_rows": res.get("ab_rows", []),
                   "notes": res["notes"], "workflow_steps": res.get("workflow_steps", []), "compare": compare,
                   "net_steel_kg": comp["net_steel_kg"], "model": res.get("model")}, f, indent=1, default=str)
    print(f"Excel: {a.out}\nRows + notes (for agents): {side}")
    print(f"{len(rows)} rows, net steel {comp['net_steel_kg'] / 1000:.2f} t")
    by: dict[str, float] = defaultdict(float)
    for r in comp["rows"]:
        by[r["profile"]] += r["total_wt"]
    for p, kg in sorted(by.items(), key=lambda k: -k[1])[:15]:
        print(f"  {p:32s} {kg / 1000:8.2f} t")
    checks = [r for r in rows if re.search(r"CHECK|ASSUMED|default", str(r.get("remarks", "")), re.I)]
    print(f"\n{len(checks)} row(s) marked CHECK / ASSUMED - review these.")
    for n in res["notes"]:
        print("note:", n)
    if compare:
        print("\nEngine vs agent review:")
        for c in compare[:25]:
            print(f"  {c['profile']:32s} engine {c['engine_kg'] / 1000:7.2f} t | review {c['review_kg'] / 1000:7.2f} t  {c['status']}")


def _read_mto_xlsx(path: str) -> list[tuple[str, float, float, float]]:
    """(profile, qty, length, unit weight) rows from an MTO workbook; unit weight is 0 when the
    sheet has none (or an uncalculated formula). Finds the header row containing PROFILE / QTY / LENGTH (first sheet named MTO, else the first sheet). .xls needs xlrd."""
    rows: list[list[Any]] = []
    if path.lower().endswith(".xls"):
        import xlrd

        wb = xlrd.open_workbook(path)
        sh = wb.sheet_by_name("MTO") if "MTO" in wb.sheet_names() else wb.sheet_by_index(0)
        used, names = sh.name, wb.sheet_names()
        rows = [[sh.cell_value(r, c) for c in range(sh.ncols)] for r in range(sh.nrows)]
    else:
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb["MTO"] if "MTO" in wb.sheetnames else wb.worksheets[0]
        used, names = ws.title, wb.sheetnames
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    others = [n for n in names if n != used and "MTO" in n.upper()]
    if others:
        print(f"WARNING: {os.path.basename(path)} has more MTO sheets; only '{used}' is compared, not: {', '.join(others)}. The totals below leave those out.")
    hdr_i, cols = None, {}
    for i, r in enumerate(rows[:40]):
        cells = [str(c or "").strip().upper() for c in r]
        if any(c == "PROFILE" for c in cells) and any(c.startswith("QTY") or c == "QTY" for c in cells):
            cols = {
                "p": next(j for j, c in enumerate(cells) if c == "PROFILE"),
                "q": next(j for j, c in enumerate(cells) if c.startswith("QTY")),
                "l": next(j for j, c in enumerate(cells) if c.startswith("LENGTH")),
                "u": next((j for j, c in enumerate(cells) if c.startswith("UNIT W")), None),
            }
            hdr_i = i
            break
    if hdr_i is None:
        sys.exit(f"{path}: no header row with PROFILE / QTY / LENGTH found")
    out = []
    for r in rows[hdr_i + 1:]:
        try:
            p, q, ln = r[cols["p"]], float(r[cols["q"]]), float(r[cols["l"]])
        except (TypeError, ValueError, IndexError):
            continue
        if p and q > 0 and ln > 0:
            try:
                uw = float(r[cols["u"]]) if cols["u"] is not None else 0.0
            except (TypeError, ValueError, IndexError):
                uw = 0.0
            out.append((str(p), q, ln, uw))
    return out


def _section_name(p: str, records: dict[str, Any]) -> str:
    """Compact name of a section, the same for "Z 200x60x20x2" and "Z 200x60x20x2.0"."""
    from engine.catalog import lookup_profile

    name = re.sub(r"\s+", "", (lookup_profile(records, p).get("profile") or p).upper())
    return re.sub(r"(\d+)\.(\d*?)0+(?!\d)", lambda m: m.group(1) + (f".{m.group(2)}" if m.group(2) else ""), name)


def _compare_name(p: str, records: dict[str, Any]) -> str:
    """Name used for matching: a half UB / UC counts under its full section."""
    half = re.match(r"^\s*(?:1/2|\u00bd)\s*((?:UK?B|UK?C)\s*\d.*)$", p, re.I)
    return _section_name(half.group(1) if half else p, records)


def _plate_size(name: str) -> tuple[str, bool] | None:
    """(thickness, has a width) of a compact plate name, None when it is not a plate."""
    m = re.match(r"^(?:PL|PLATE)(\d+(?:\.\d+)?)(X\d.*|(?:MM)?(?:THK)?)$", name)
    if m:
        return m.group(1), m.group(2).startswith("X")
    m = re.match(r"^(\d+(?:\.\d+)?)MM(?:THK)?(?:MS)?(?:PL|PLATE)$", name)
    return (m.group(1), False) if m else None


def _typing_slip(name: str, unit_wt: float, records: dict[str, Any]) -> str | None:
    """The one database section that `name` is probably a typing slip of, else None: same family,
    same kg/m, and a single dimension 1-2 mm away. Only a hint, it never changes the matching."""
    from engine.catalog import lookup_profile, profile_lookup_candidates

    shape = re.compile(r"^([A-Z]+)(\d+(?:\.\d+)?(?:X\d+(?:\.\d+)?)*)$")
    m = shape.match(name)
    if not m or _plate_size(name) or any(c in records for c in profile_lookup_candidates(name)):
        return None
    dims = [float(v) for v in m.group(2).split("X")]
    # these families carry the kg/m as the last figure of the name
    named_weight = m.group(1) in ("UB", "UC", "UBP", "PFC") and len(dims) == 3
    found = set()
    for key in records:
        k = shape.match(key)
        if not k or k.group(1) != m.group(1):
            continue
        other = [float(v) for v in k.group(2).split("X")]
        off = [i for i, (a, b) in enumerate(zip(dims, other)) if a != b] if len(other) == len(dims) else []
        if len(off) != 1 or not 1.0 <= abs(dims[off[0]] - other[off[0]]) <= 2.0:
            continue
        if named_weight:
            same_weight = off[0] != 2
        else:
            uw = float(records[key].get("unit_wt", 0) or 0)
            same_weight = unit_wt > 0 and abs(uw - unit_wt) <= 0.01 * unit_wt
        if same_weight:
            found.add(_section_name(str(lookup_profile(records, key).get("profile") or key), records))
    return found.pop() if len(found) == 1 else None


def compare_rows(
    result: list[tuple[str, float, float, float]],
    reference: list[tuple[str, float, float, float]],
    records: dict[str, Any],
) -> dict[str, Any]:
    """Compare two lists of (profile, qty, length, own unit weight or 0) section by section.
    Only the names are matched here: every row keeps its own weight, so the totals never move."""
    from engine.catalog import lookup_profile

    sides: list[list[tuple[str, str, float, float]]] = []  # (name as written, match name, kg/m, kg)
    for src in (result, reference):
        rows = []
        for p, q, ln, own_uw in src:
            # the workbook's own kg/m wins: "PL 30mm" without a width cannot be looked up safely
            uw = own_uw or float(lookup_profile(records, p).get("unit_wt", 0) or 0)
            rows.append((p, _compare_name(p, records), uw, uw * q * ln))
        sides.append(rows)
    # a thickness without a width on either side: compare all plates of that thickness together
    no_width = {pl[0] for rows in sides for _, n, _, _ in rows if (pl := _plate_size(n)) and not pl[1]}
    totals: list[dict[str, float]] = [defaultdict(float), defaultdict(float)]
    written: dict[str, dict[str, str]] = defaultdict(dict)  # group -> {old match name: as written}
    slips: dict[str, dict[str, Any]] = {}
    for side, rows in enumerate(sides):
        for p, name, uw, kg in rows:
            pl = _plate_size(name)
            group = f"PL {pl[0]} (all widths)" if pl and pl[0] in no_width else name
            totals[side][group] += kg
            plain = re.sub(r"\s+", "", (lookup_profile(records, p).get("profile") or p).upper())
            written[group].setdefault(plain, p.strip())
            if name not in slips:
                slips[name] = {"meant": _typing_slip(name, uw, records), "kg": [0.0, 0.0]}
            slips[name]["kg"][side] += kg
    mine, ref = totals
    return {
        "result": dict(mine),
        "reference": dict(ref),
        "matched_kg": sum(min(mine.get(k, 0.0), v) for k, v in ref.items()),
        "grouped": {g: sorted(names.values()) for g, names in written.items() if len(names) > 1},
        "slips": [{"name": n, "meant": s["meant"], "result_kg": s["kg"][0], "reference_kg": s["kg"][1]} for n, s in slips.items() if s["meant"]],
    }


def cmd_compare(a: argparse.Namespace) -> None:
    from engine.catalog import load_catalog

    def load(path: str) -> list[tuple[str, float, float, float]]:
        if path.lower().endswith(".json"):
            d = json.load(open(path, encoding="utf-8"))
            return [(r["profile"], float(r["qty"]), float(r["length_m"]), 0.0) for r in d["steel_rows"]]
        return _read_mto_xlsx(path)

    c = compare_rows(load(a.result), load(a.reference), load_catalog().records)
    mine, ref, matched = c["result"], c["reference"], c["matched_kg"]
    tot_m, tot_r = sum(mine.values()), sum(ref.values())
    print(f"result {tot_m / 1000:.2f} t | reference {tot_r / 1000:.2f} t | {100 * tot_m / max(tot_r, 1):.1f}% of total | "
          f"{100 * matched / max(tot_r, 1):.1f}% matched by profile")
    print(f"missed {(tot_r - matched) / 1000:.2f} t | over-counted {(tot_m - matched) / 1000:.2f} t  (read all of these together)")
    for k in sorted(set(mine) | set(ref), key=lambda k: -max(mine.get(k, 0), ref.get(k, 0)))[: a.top]:
        m, r = mine.get(k, 0.0), ref.get(k, 0.0)
        print(f"  {k:30s} result {m / 1000:8.2f} t | reference {r / 1000:8.2f} t | diff {(m - r) / 1000:+8.2f}")
    if c["grouped"]:
        print("\nNames compared as one section (please check):")
        for g, names in sorted(c["grouped"].items()):
            print(f"  {g}: " + ", ".join(names))
    for s in c["slips"]:
        print(f"possible typing slip: {s['name']}, did you mean {s['meant']}? "
              f"(result {s['result_kg'] / 1000:.2f} t | reference {s['reference_kg'] / 1000:.2f} t; not merged)")


def cmd_view3d(a: argparse.Namespace) -> None:
    from engine.catalog import load_catalog
    from engine.view3d import PLACEMENTS_EXAMPLE, build_view, write_html

    if a.example:
        print(json.dumps(PLACEMENTS_EXAMPLE, indent=1))
        return
    if not a.result:
        sys.exit("Give the mto.json of a take-off (or --example for the placements format).")
    result = json.load(open(a.result, encoding="utf-8"))
    placements = json.load(open(a.placements, encoding="utf-8")) if a.placements else None
    try:
        view = build_view(result, load_catalog().records, placements)
    except ValueError as e:
        sys.exit(str(e))
    write_html(view, a.out)
    print(f"3D view: {a.out}  (open it in a browser; no internet needed)")
    print(f"{len(view['members'])} members shown = {view['shown_kg'] / 1000:.2f} t of {view['total_kg'] / 1000:.2f} t in the MTO")
    if not result.get("model"):
        print("note: this result has no member positions - run `takeoff` again with this version, or give --placements.")
    if view["missing"]:
        print("Not shown (no position known):")
        for m in view["missing"][:25]:
            print(f"  {m['type']:18s} {m['profile']:32s} {m['qty']:5d} of {m['of']:<5d} {m['kg'] / 1000:8.2f} t")
    for m in view["over"]:
        print(f"CHECK: {m['type']} {m['profile']}: {m['n']} in 3D, {m['of']} in the MTO")


def cmd_view2d(a: argparse.Namespace) -> None:
    from engine.catalog import load_catalog
    from engine.sheet_scale import PT_MM
    from engine.view2d import build_sheets, confirmed_at, scale_at, write_html

    if not a.pdf.lower().endswith(".pdf"):
        sys.exit("view2d reads PDF drawings for now. Print the DXF / DWG layouts to PDF first.")
    with open(a.pdf, "rb") as f:
        data = f.read()
    measured = None
    if a.measured:
        with open(a.measured, "rb") as f:
            measured = f.read()
    result = json.load(open(a.mto, encoding="utf-8")) if a.mto else None
    sheets = build_sheets(os.path.basename(a.pdf), data, load_catalog().records, result, measured)
    write_html(sheets, a.out, os.path.splitext(os.path.basename(a.pdf))[0])
    print(f"2D sheets: {a.out}  (open it in a browser; no internet needed)")
    for s in sheets:
        main_scale = next((q for q in s["scales"] if q["box"] is None), None)
        boxes = [q for q in s["scales"] if q["box"]]
        line = f"1:{main_scale['k'] / PT_MM:.1f} from {main_scale['dims']} dimensions (spread {main_scale['spread']}%)" if main_scale else "no scale for the whole sheet - " + (f"{len(s['dims'])} written dimension(s) read: measure one in the view to set it" if s["dims"] else "no dimension read: set the ratio in the view")
        print(f"  {s['name']}: {line}" + (f"; {len(boxes)} detail box(es) with their own scale" if boxes else "") + (f"; written on sheet {', '.join(s['written'])}" if s["written"] else ""))
        for m in s["theirs"]:
            k = scale_at(s["scales"], *m["a"])
            if k:
                here = k * ((m["a"][0] - m["b"][0]) ** 2 + (m["a"][1] - m["b"][1]) ** 2) ** 0.5 / 1000.0
                print(f"      measured in PDF {m['m']:.2f} m, here {here:.3f} m, difference {(here - m['m']) * 1000:+.0f} mm" + ("" if confirmed_at(s["scales"], s["w"], s["h"], m["a"], m["b"]) else "  (scale NOT confirmed there)"))


def cmd_schema(_a: argparse.Namespace) -> None:
    from engine.review import REVIEW_SCHEMA

    print(json.dumps(REVIEW_SCHEMA, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser(prog="mto", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("inspect", help="what the engine reads on each sheet")
    s.add_argument("paths", nargs="+")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_inspect)
    s = sub.add_parser("render", help="sheet images for an AI agent to look at")
    s.add_argument("paths", nargs="+")
    s.add_argument("--out", default="review")
    s.add_argument("--mode", choices=["light", "full"], default="light")
    s.add_argument("--dpi", type=int, default=150, help="close-up resolution (full mode)")
    s.add_argument("--max-px", type=int, default=2400, help="longest image edge")
    s.set_defaults(fn=cmd_render)
    s = sub.add_parser("takeoff", help="run the take-off and write the Excel")
    s.add_argument("paths", nargs="+")
    s.add_argument("--out", default="mto.xlsx")
    s.add_argument("--analysis", help="agent review JSON (see `mto.py schema`)")
    s.add_argument("--fill-from-analysis", action="store_true", help="add rows for sections only the review found")
    s.add_argument("--assumptions", help="JSON with assumption overrides")
    s.set_defaults(fn=cmd_takeoff)
    s = sub.add_parser("compare", help="compare a result (.json/.xlsx) with a reference MTO (.xlsx/.xls)")
    s.add_argument("result")
    s.add_argument("reference")
    s.add_argument("--top", type=int, default=20)
    s.set_defaults(fn=cmd_compare)
    s = sub.add_parser("view2d", help="2D sheets with auto scale and snap measuring (HTML) from a PDF")
    s.add_argument("pdf")
    s.add_argument("--mto", help="mto.json of the take-off, to compare a clicked line with its rows")
    s.add_argument("--measured", help="the same PDF with distances measured in a PDF reader, to compare them")
    s.add_argument("--out", default="sheets.html")
    s.set_defaults(fn=cmd_view2d)
    s = sub.add_parser("view3d", help="3D checking model (HTML) from a take-off result")
    s.add_argument("result", nargs="?", help="mto.json written by takeoff")
    s.add_argument("--placements", help="JSON with members the agent placed (see --example)")
    s.add_argument("--out", default="model.html")
    s.add_argument("--example", action="store_true", help="print an example placements file")
    s.set_defaults(fn=cmd_view3d)
    s = sub.add_parser("schema", help="agent review JSON format")
    s.set_defaults(fn=cmd_schema)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
