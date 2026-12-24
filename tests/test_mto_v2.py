"""Unit and engineering-rule tests for open-mto (engine, CLI, agent review)."""

from __future__ import annotations

import math
import io
import os
import sys

import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.calculator import compute_steel_rows
from engine.catalog import load_catalog, lookup_profile
from engine.excel_exporter import build_clean_mto_excel
from engine.geometry import (
    compute_end_deduction_mm,
    compute_net_cut_length_m,
    compute_net_deck_area,
    expand_bay_by_bay_members,
)
from engine.validator import run_mto_verification_loop, verify_exported_workbook_sanitized


def test_catalog_and_parametric_resolution():
    cat = load_catalog()
    assert len(cat.profile_choices) > 1500
    assert lookup_profile(cat.records, "HEA 360")["unit_wt"] > 100.0
    assert lookup_profile(cat.records, "Z 300x80x20x2.0")["unit_wt"] > 7.5
    assert lookup_profile(cat.records, "BU W250/650x14 - F300x25")["unit_wt"] > 160.0
    assert lookup_profile(cat.records, "PL 150x150x16")["unit_wt"] > 18.0
    assert lookup_profile(cat.records, "1000mm Dia") == {}


def test_connection_cut_lengths_and_shs_outer_edge():
    cat = load_catalog()
    he360 = lookup_profile(cat.records, "HE 360 A")
    shs200 = lookup_profile(cat.records, "SHS 200x200x6")

    # Flange-to-flange on HE 360 A (H = 350mm -> 175mm each side -> 8.00 - 0.35 = 7.65m)
    d1 = compute_end_deduction_mm(he360, "COL_FLANGE")
    d2 = compute_end_deduction_mm(he360, "COL_FLANGE")
    assert d1 == he360["H_mm"] / 2.0
    assert compute_net_cut_length_m(8.00, d1, d2) == round(8.0 - he360["H_mm"] / 1000.0, 4)

    # Web connection -> 0 deduction
    assert compute_end_deduction_mm(he360, "COL_WEB") == 0.0
    assert compute_end_deduction_mm(he360, "ON_TOP") == 0.0

    # SHS outer edge -> -100mm per side
    assert compute_end_deduction_mm(shs200, "SHS_DEPTH") == 100.0
    assert compute_net_cut_length_m(6.00, 100.0, 100.0) == 5.8


def test_bay_by_bay_with_explicit_voids():
    rows = expand_bay_by_bay_members(
        drawing_ref="MEZZ (S-12)",
        member_role="MB1",
        profile="UB 610x229x125",
        grade="S355",
        grid_lines=["X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8"],
        bay_labels=["Y1-Y2", "Y2-Y3", "Y3-Y4"],
        bay_spans_m=[9.25, 8.30, 9.25],
        void_cells={("X7", "Y3-Y4"), ("X8", "Y3-Y4")},
    )
    total_qty = sum(r["qty"] for r in rows)
    assert total_qty == 22


def test_net_deck_area_void_deduction():
    res = compute_net_deck_area(
        56.90,
        26.80,
        openings=[{"label": "X7-X8/Y3-Y4 Void", "length_m": 9.30, "width_m": 9.25, "qty": 1}],
    )
    assert res["net_sqm"] == 1438.895


def test_verification_loop_blocks_civil_and_zero_weight():
    cat = load_catalog()
    bad_rows = [
        {"drawing_ref": "FDN", "member_mark": "Bored Pile", "profile": "1000mm Dia", "qty": 4, "length_m": 10.0},
        {"drawing_ref": "S-12", "member_mark": "Unknown", "profile": "FAKE 999", "qty": 2, "length_m": 5.0},
    ]
    comp = compute_steel_rows(bad_rows, cat.records)
    rep = run_mto_verification_loop(comp, raw_rows=bad_rows)
    assert rep.passed is False
    assert len(rep.errors) >= 3


def test_clean_generic_excel_has_no_company_fingerprints():
    cat = load_catalog()
    steel_rows = [
        {
            "drawing_ref": "FRAMING PLAN",
            "member_mark": "Main Beam",
            "profile": "HE 360 A",
            "grade": "S355",
            "qty": 6,
            "length_m": 7.65,
            "remarks": "Flange-to-flange cut",
        },
        {
            "drawing_ref": "ROOF PLAN",
            "member_mark": "Z-Purlin",
            "profile": "Z 300x80x20x2.0",
            "grade": "G450",
            "qty": 16,
            "length_m": 12.0,
            "remarks": "Net bay length",
        },
    ]
    deck_rows = [{"drawing_ref": "S-12", "ref": "Net Composite Decking", "thk_mm": 0.75, "rib_factor": 1.35, "area_sqm": 1438.90}]
    ab_rows = [{"drawing_ref": "FDN", "ref": "M20 Anchor Bolt", "dia_mm": 20, "length_mm": 650, "nut_washer_kg": 0.22, "qty": 120}]

    xlsx_bytes = build_clean_mto_excel(
        raw_steel=steel_rows,
        db_records=cat.records,
        raw_deck=deck_rows,
        raw_ab=ab_rows,
        conn_plate_pct=0.0,
    )
    san = verify_exported_workbook_sanitized(xlsx_bytes)
    assert san.passed, san.errors

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert wb.sheetnames == ["MTO", "Deck & Anchor Bolts"]
    ws = wb["MTO"]
    hdr_vals = [ws.cell(3, c).value for c in range(1, 18)]
    assert "SUB SORT" not in hdr_vals
    assert "MRF Wt" not in hdr_vals
    assert "Scrap Sale" not in hdr_vals
    assert "Category" in hdr_vals
    assert "Total S. Area (m²)" in hdr_vals
    assert ws.cell(1, 1).value == "STRUCTURAL STEEL MATERIAL TAKE-OFF"
    # Verify yellow parametric unit weight formula on Z-Purlin (row 5, col 12)
    assert str(ws.cell(5, 12).value).startswith("=")
    wb.close()


def test_parametric_slash_purlin_symbols_and_concrete_rejection():
    cat = load_catalog()
    zp = lookup_profile(cat.records, "Z PURLINS 250/2.5")
    assert zp["profile"] == "Z 250x75x2.5"  # user rule: 75 mm flanges, no lip
    assert round(zp["unit_wt"], 3) == 7.85

    r12 = lookup_profile(cat.records, "∅12mm")
    assert round(r12["unit_wt"], 3) == round(144.0 / 162.0, 3)

    ch260 = lookup_profile(cat.records, "CH 260x90x35")
    assert ch260["unit_wt"] > 30.0
    ch260_25 = lookup_profile(cat.records, "CH 260x90x25")
    assert ch260_25["unit_wt"] == 25.0

    ang = lookup_profile(cat.records, "L-50x50x3")
    assert ang["unit_wt"] > 2.0
    ea_cut = lookup_profile(cat.records, "EA100x100x10 x 200")
    assert ea_cut["profile"] == "L 100X100X10" and ea_cut["default_length_m"] == 0.2

    pl = lookup_profile(cat.records, "700x400x25MM")
    assert pl["profile"] == "PL 25x400" and pl["default_length_m"] == 0.7
    pl_mid = lookup_profile(cat.records, "200x20x460")
    assert pl_mid["profile"] == "PL 20x200" and pl_mid["default_length_m"] == 0.46
    tub = lookup_profile(cat.records, "TUB 120x120x8")
    assert tub["unit_wt"] > 20.0

    assert lookup_profile(cat.records, "C20/50") == {}
    assert lookup_profile(cat.records, "C 20 x 60") == {}


def test_dxf_mixed_viewport_units_and_dedup():
    import ezdxf
    from engine.parsers import run_auto_takeoff

    cat = load_catalog()
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 0
    msp = doc.modelspace()

    # Framing Plan window in Meters near (20, 20)
    msp.add_line((10, 20), (19.25, 20))
    msp.add_text("ROOF FRAMING PLAN", dxfattribs={"insert": (12, 32)})
    msp.add_text("UB 457x191x74", dxfattribs={"insert": (14, 20.5)})
    msp.add_text("Z PURLINS 250/2.5", dxfattribs={"insert": (14, 24)})
    msp.add_text("∅12mm SAG ROD", dxfattribs={"insert": (14, 26)})
    msp.add_text("C 20 x 60 CONCRETE", dxfattribs={"insert": (14, 28)})
    msp.add_text("Ø10 @ 150 REBAR", dxfattribs={"insert": (14, 29)})

    # Detail window near (200, 20) repeating UB 457x191x74 + base plate
    msp.add_text("TYPICAL CONNECTION DETAILS", dxfattribs={"insert": (200, 32)})
    msp.add_text("UB 457x191x74", dxfattribs={"insert": (200, 20)})
    msp.add_text("700x400x25mm", dxfattribs={"insert": (205, 18)})

    lay_plan = doc.layouts.new("Plan_Sheet")
    lay_plan.add_viewport(center=(150, 100), size=(280, 200), view_center_point=(15, 22), view_height=30)
    lay_det = doc.layouts.new("Detail_Sheet")
    lay_det.add_viewport(center=(150, 100), size=(280, 200), view_center_point=(205, 22), view_height=30)

    s_buf = io.StringIO()
    doc.write(s_buf)
    res = run_auto_takeoff([("sample_peb.dxf", s_buf.getvalue().encode("utf-8"))], cat.records)

    profs = {r["profile"]: r for r in res["steel_rows"]}
    assert "C 20 X 60" not in profs
    assert "10mm Dia" not in profs
    assert "Z 250x75x2.5" in profs
    assert "12mm Dia" in profs
    assert profs["PL 25x400"]["length_m"] == 0.7
    assert profs["UB 457X191X74"]["qty"] == 1
    assert profs["UB 457X191X74"]["length_m"] == 9.25


def test_clipped_and_unprefixed_i_sections_resolve_to_catalog():
    from engine.catalog import load_catalog, lookup_profile

    cat = load_catalog()
    cases = {
        "457x152x52": "UB 457X152X52",      # missing UB prefix -> was PL 52x152
        "610X229X140": "UB 610X229X140",
        "UB 610x29x140": "UB 610X229X140",  # one digit dropped in width
        "UC 203X 03X46": "UC 203X203X46",
        "20 X203X46": "UC 203X203X46",
        "UC203X203X4": "UC 203X203X46",     # was 4.0 kg/m via parametric fallback
    }
    for raw, want in cases.items():
        rec = lookup_profile(cat.records, raw)
        assert rec.get("profile") == want, (raw, rec.get("profile"))
        assert rec["unit_wt"] > 40
    # Weight digits gone (610x229x1 -> 101/113/125/140 all possible): rejected, never a 1 mm plate
    assert lookup_profile(cat.records, "610x229x1") == {}
    assert lookup_profile(cat.records, "PL 1x229") == {}
    # Genuine plates still parse
    assert lookup_profile(cat.records, "200x20x460")["profile"] == "PL 20x200"


def test_profile_scanner_reports_rejected_clipped_tokens():
    from engine.catalog import load_catalog
    from engine.parsers import _extract_profile_tokens

    cat = load_catalog()
    rejected: list[str] = []
    toks = _extract_profile_tokens("CUT OF 610x229x1  UB 457x152x52", cat.records, rejected=rejected)
    assert [c for _, c, _ in toks] == ["UB 457X152X52"]
    assert rejected == ["610X229X1"]


def test_ocr_json_with_control_characters_is_parsed():
    from engine.ocr_fallback import _map_back, _parse_ocr_json

    raw = '[{"path":"t.png","ox":0,"oy":0,"lines":[{"idx":0,"text":"UB 457x152x52\x01","words":[{"t":"UB\x02","x":1,"y":2,"w":3,"h":4}]}]}]'
    tiles = _parse_ocr_json(raw)
    assert tiles and tiles[0]["lines"][0]["words"][0]["x"] == 1
    # rotated-tile coordinates map back onto the upright tile
    assert _map_back(90, 100, 50, 10, 20) == (80, 10)
    assert _map_back(270, 100, 50, 10, 20) == (20, 40)


def test_pdf_segments_merge_into_full_member_lines():
    from engine.pdf_contexts import _merge_collinear

    pieces = [(0, 0, 10, 0, 10, "PDF"), (11, 0, 30, 0, 19, "PDF"), (0, 50, 0, 80, 30, "PDF")]
    merged = sorted(round(s[4]) for s in _merge_collinear(pieces))
    assert merged == [30, 30]


def test_vector_pdf_set_runs_7_step_workflow_with_title_below_views():
    import pymupdf as fitz

    from engine.catalog import load_catalog
    from engine.parsers import run_auto_takeoff

    cat = load_catalog()
    files = []
    sheets = [
        # (title, labels) - view titles are placed UNDER each view, as on CAD sheets
        ("ROOF FLOOR FRAMING LAYOUT", [(300, 300, "UB 457x191x74")]),
        ("CONNECTIONS DETAILS LAYOUT", [(300, 300, "PL 20x200")]),
        (None, []),
    ]
    for i, (title, labels) in enumerate(sheets):
        doc = fitz.open()
        page = doc.new_page(width=1684, height=1191)
        page.insert_text((1300, 1150), "SCALE 1:100", fontsize=8)
        if title:
            page.insert_text((200, 600), title, fontsize=10)
        for x, y, t in labels:
            page.insert_text((x, y), t, fontsize=8)
        if title is None:
            # Two stacked frame elevations: labels of the lower view sit closer to the upper title
            page.insert_text((200, 420), "RIGID FRAME ELEVATION @ GL. 2,3", fontsize=10)
            page.insert_text((200, 300), "UC 356X368X153", fontsize=8)
            page.draw_line((210, 310), (210, 400))      # 90 pt * 35 mm/pt ~ 3.2 m column
            page.insert_text((200, 470), "UC 254X254X89", fontsize=8)
            page.draw_line((210, 480), (210, 560))
            page.insert_text((200, 590), "RIGID FRAME ELEVATION @ GL. 15", fontsize=10)
        files.append((f"sheet{i}.pdf", doc.tobytes()))
        doc.close()

    res = run_auto_takeoff(files, cat.records)
    assert any("7-Step" in str(r.get("type")) for r in res["file_reports"])
    rows = {(r["drawing_ref"].split(" [")[0], r["profile"]): r for r in res["steel_rows"]}
    gl23 = rows[("RIGID FRAME ELEVATION @ GL. 2,3", "UC 356X368X153")]
    assert gl23["qty"] == 2  # 1 label x 2 frames
    assert ("RIGID FRAME ELEVATION @ GL. 15", "UC 254X254X89") in rows


# ---- round 2: geometric purlin runs, schedule marks, compound column marks ----

def _grid_ctx(extra_texts=(), segs=()):
    # 4 frames (grids 1-4, horizontal lines at y = 0, -8, -16, -24 m) and grids A-C at x = 0, 6, 12 m
    texts = [(-3.0, -8.0 * i, str(i + 1)) for i in range(4)] + [(6.0 * i, 4.0, "ABC"[i]) for i in range(3)]
    texts += list(extra_texts)
    return {"layout": "L1", "display_title": "PLAN", "unit_to_m": 1.0, "texts": texts, "struct_segs": list(segs), "vw": 40, "vh": 40}


def test_purlin_lines_are_counted_bay_by_bay():
    from engine.grid_geometry import count_runs_across_frames, detect_grids

    # 9 purlin lines 1.5 m apart, running from 0.5 m beyond grid 1 to grid 4 (24.5 m)
    segs = [(0.0 + 1.5 * k, 0.5, 0.0 + 1.5 * k, -24.0, 24.5, "PURLIN") for k in range(9)]
    # a grid line that runs out to the bubbles must be ignored
    segs.append((6.0, 4.0, 6.0, -26.0, 30.0, "column"))
    ctx = _grid_ctx(segs=segs)
    grids = detect_grids(ctx)
    assert grids["num_axis"] == "y" and len(grids["num"]) == 4 and len(grids["let"]) == 3
    res = count_runs_across_frames(ctx, grids, ctx["struct_segs"])
    assert res["lines"] == 9 and res["pieces"] == 27  # 9 lines x 3 bays
    first = res["bays"][0]
    assert first[0] == "GL1-GL2" and first[2] == 8.5  # end bay runs to the line end (0.5 m overhang)


def test_schedule_marks_counted_one_label_one_member():
    from engine.cad_workflow import _count_schedule_marks
    from engine.catalog import load_catalog

    cat = load_catalog()
    labels = [(3.0, -4.0 - 1.2 * r, "SJ1") for r in range(3)] + [(9.0, -4.0 - 1.2 * r, "SJ1") for r in range(3)]
    joists = [(0.0, -4.0 - 1.2 * r + 0.2, 12.0, -4.0 - 1.2 * r + 0.2, 12.0, "BEAM") for r in range(3)]
    ctx = _grid_ctx(extra_texts=labels, segs=joists)
    sched = {"beam_marks": {"SJ1": "UB 406x178x74"}, "sched_boxes": []}
    rows, used = _count_schedule_marks(ctx, sched, cat.records)
    assert sum(r["qty"] for r in rows) == 6
    assert {r["length_m"] for r in rows} == {6.0}  # grid A-B and B-C c/c
    assert rows[0]["profile"] == "UB 406X178X74"


def test_compound_column_mark_counts_every_listed_section():
    from engine.cad_workflow import _compute_anchor_plan_members
    from engine.catalog import load_catalog

    cat = load_catalog()
    texts = [(0.0, 0.0, "ST2"), (8.0, 0.0, "ST2"), (0.3, 0.5, "B"), (8.3, 0.5, "B")]
    vp = {"layout": "AP", "unit_to_m": 1.0, "display_title": "ANCHOR BOLT LAYOUT", "texts": texts}
    sched = {"mark_to_profiles": {"ST2": ["UB 457X191X74", "UC 356X368X153"]}, "bp_specs": {}, "ab_specs": {}, "sched_boxes": []}
    rows, _, cols = _compute_anchor_plan_members([vp], sched, {"UC 356X368X153": [7.6]}, cat.records, {})
    got = {r["profile"]: (r["qty"], r["length_m"]) for r in rows if r["member_mark"] == "Column"}
    assert got == {"UB 457X191X74": (2, 7.6), "UC 356X368X153": (2, 7.6)}  # portal col takes main col height


def test_each_column_takes_the_length_drawn_at_its_own_grid():
    from engine.cad_workflow import _compute_anchor_plan_members
    from engine.positions import column_length_finder

    # sloping roof: 6.0 m columns at grids A and C, 6.5 m at B; the average (6.167) belongs to none of them
    plan = [(60.0 + 10.0 * i, 105.0, t) for i, t in enumerate("ABC")] + [(55.0, 100.0 - 8.0 * i, str(i + 1)) for i in range(3)]
    plan += [(60.4 + 10.0 * i, 99.6 - 8.0 * j, "ST1") for i in range(3) for j in range(3)]
    elev = [(10.0 * i, 208.0, t) for i, t in enumerate("ABC")] + [(25.0, 206.0, "EAVE LEVEL (+6.00M.)"), (25.0, 204.0, "FLOOR (+4.00 M.)")]
    ctxs = [
        {"unit_to_m": 1.0, "layout": "P", "role": "ANCHOR_PLAN", "display_title": "ANCHOR BOLT LAYOUT", "texts": plan},
        {"unit_to_m": 1.0, "layout": "E", "role": "ELEVATION", "display_title": "FRAME @ GRID 1", "texts": elev},
    ]
    sec = "UC 203X203X46"
    lines = {sec: [("E", (10.0 * i, 199.7, 10.0 * i, 199.7 + h)) for i, h in enumerate((6.0, 6.5, 6.0))]}
    sched = {"mark_to_profiles": {"ST1": [sec]}, "bp_specs": {}, "ab_specs": {}, "sched_boxes": []}
    records = load_catalog().records

    def rows(find):
        got, _, counts = _compute_anchor_plan_members(ctxs[:1], sched, {sec: [6.0, 6.5, 6.0]}, records, {}, find)
        assert counts == {sec: 9}
        return [(r["qty"], r["length_m"], "average" in r["remarks"]) for r in got if r["member_mark"] == "Column"]

    assert rows(column_length_finder(ctxs, lines)) == [(6, 6.0, False), (3, 6.5, False)]
    # nothing drawn that can be tied to a grid: the average, and the remark says so
    assert rows(column_length_finder(ctxs, {})) == [(9, 6.167, True)]


def test_wall_only_hollow_sections_are_counted_and_marked_check():
    import pymupdf as fitz

    from engine.catalog import load_catalog
    from engine.parsers import run_auto_takeoff

    cat = load_catalog()

    def _pdf(lines):
        doc = fitz.open()
        page = doc.new_page(width=1684, height=1191)
        page.insert_text((1300, 1150), "SCALE 1:100", fontsize=8)
        for x, y, t in lines:
            page.insert_text((x, y), t, fontsize=8)
        page.draw_line((210, 310), (210, 400))
        b = doc.tobytes()
        doc.close()
        return b

    files = [
        ("p1.pdf", _pdf([(200, 600, "ROOF FLOOR FRAMING LAYOUT"), (300, 300, "TUB 120X120X8")])),
        ("p2.pdf", _pdf([(200, 600, "CONNECTIONS DETAILS LAYOUT"), (300, 300, "PL 20x200")])),
        ("p3.pdf", _pdf([(200, 420, "SIDE WALL ELEVATION @ GL. A"), (200, 300, "TUB 120X120X6"), (500, 300, "TUB 120X120X8")])),
    ]
    res = run_auto_takeoff(files, cat.records)
    (wall,) = [r for r in res["steel_rows"] if r["profile"] == "SHS 120X120X6"]
    assert "CHECK: seen only on the wall elevation" in wall["remarks"]
    assert not any("CHECK: seen only" in r["remarks"] for r in res["steel_rows"] if r["profile"] == "SHS 120X120X8")
    off = run_auto_takeoff(files, cat.records, assumptions={"include_wall_only_hollow": False})
    assert "SHS 120X120X6" not in {r["profile"] for r in off["steel_rows"]}
    assert any("wall-only hollow" in n for n in off["notes"])


def test_wall_only_rails_in_one_row_are_all_rails():
    from engine.cad_workflow import _run_workflow_on_contexts
    from engine.catalog import load_catalog

    # three rails in one row; the last label stands closer to a wall post than to its rail
    segs = [(0, 4, 6, 4, 6.0, "PDF"), (6, 4, 12, 4, 6.0, "PDF"), (12, 4, 18, 4, 6.0, "PDF"), (17.9, 0, 17.9, 9, 9.0, "PDF")]
    texts = [(3, 3.7, "TUB 120X120X6"), (9, 3.7, "TUB 120X120X6"), (17.8, 3.7, "TUB 120X120X6"), (5, -3, "SIDE WALL ELEVATION @ GL. A")]
    ctx = {
        "layout": "P1", "display_title": "P1", "role": "ELEVATION", "unit_to_m": 1.0, "vw": 30.0, "vh": 20.0,
        "x0": -5, "y0": -5, "x1": 25, "y1": 15, "texts": texts, "struct_segs": segs, "long_segs": segs,
    }
    res = _run_workflow_on_contexts([ctx], [], load_catalog().records, {}, [], [])
    assert [(r["member_mark"], r["qty"], r["length_m"]) for r in res["steel_rows"] if r["profile"] == "SHS 120X120X6"] == [("Strut", 3, 6.0)]


def test_measuring_marks_left_in_a_pdf_are_ignored():
    import pymupdf as fitz

    from engine.pdf_contexts import build_pdf_contexts

    def _pdf(marks):
        doc = fitz.open()
        page = doc.new_page(width=1684, height=1191)
        for i in range(8):
            page.insert_text((200, 300 + 30 * i), f"UB 203X133X25 BEAM {i}", fontsize=8)
        page.insert_text((1300, 1150), "SCALE 1:100", fontsize=8)
        page.draw_line((210, 310), (510, 310))
        if marks:
            a = page.add_line_annot((210, 700), (710, 700))
            a.set_info(content="9.64 m", subject="Distance Measurement")
            a.update()
        note = page.add_rect_annot((900, 700, 1000, 720))  # CAD programs keep text in notes like this one
        note.set_info(content="SB1")
        note.update()
        b = doc.tobytes()
        doc.close()
        return b

    notes = []
    clean, marked = build_pdf_contexts("a.pdf", _pdf(False))[0][0], build_pdf_contexts("a.pdf", _pdf(True), notes)[0][0]
    for k in ("texts", "struct_segs", "long_segs"):
        assert clean[k] == marked[k]
    assert any("1 measuring mark(s)" in n for n in notes)


# ---- round 3: joint multipliers, bracing, purlin cleats, sag rods ----

def test_detail_joints_counted_from_elevation_callouts_times_frames():
    from engine.cad_workflow import _count_detail_joints

    elev = {
        "role": "ELEVATION",
        "unit_to_m": 1.0,
        "vw": 60.0,
        "display_title": "E",
        "texts": [
            (20.0, 0.0, "RIGID FRAME ELEVATION @ GL. 4,5,6,7,13"),
            (2.0, 8.0, "DETAIL 'A'"), (40.0, 8.0, "DETAIL 'A'"),   # eaves at both ends: 2 joints
            (19.0, 10.0, "DETAIL 'B'"), (23.0, 10.0, "DETAIL 'B'"),  # apex: 2 rafter ends, 1 column
        ],
    }
    joints, sites, _ = _count_detail_joints([elev])
    assert joints["A"] == 10 and sites["A"] == 10   # 2 x 5 frames
    assert joints["B"] == 10 and sites["B"] == 5    # column items once per apex column


def test_bracing_diagonals_cleats_and_sag_rods_from_roof_lines():
    from engine.grid_geometry import count_bracing_diagonals, count_runs_across_frames, detect_grids

    purlins = [(1.5 * k, 0.5, 1.5 * k, -24.0, 24.5, "PURLIN") for k in range(9)]
    xbr = [(0.0, 0.0, 6.0, -8.0, 10.0, "BR"), (6.0, 0.0, 0.0, -8.0, 10.0, "BR"),
           (0.0, -16.0, 6.0, -24.0, 10.0, "BR"), (6.0, -16.0, 0.0, -24.0, 10.0, "BR"),
           (0.0, 0.0, 12.0, -24.0, 26.8, "RAFTER")]  # long line is not a bracing rod
    ctx = _grid_ctx(segs=purlins + xbr)
    g = detect_grids(ctx)
    runs = count_runs_across_frames(ctx, g, ctx["struct_segs"])
    assert runs["cleats"] == 9 * 4          # each purlin sits on 4 frames
    assert len(runs["gaps_m"]) == 8 and runs["n_bays"] == 3   # sag rods = 8 gaps x 3 bays
    br = count_bracing_diagonals(ctx, g, ctx["struct_segs"])
    assert br["rods"] == 4 and br["dropped"] == 1
    assert set(br["bays"]) == {"GL1-GL2", "GL3-GL4"}


# ---- SHX tender PDFs: frame titles, built-up labels, dimension-chain scale ----

def test_frame_at_grid_titles_give_frame_counts():
    from engine.cad_workflow import _extract_grid_frame_multiplier as mult

    assert mult([(0, 0, "FRAME @ GRID (3 to 8)")])[0] == 6
    assert mult([(0, 0, "FRAME @ GRID (10 to 17)")])[0] == 8
    assert mult([(0, 0, "FRAME @ GRID ( 18 )")])[0] == 1
    assert mult([(0, 0, "RIGID FRAME ELEVATION @ GL. 4,5,6,7,13")])[0] == 5


def test_built_up_labels_assembled_from_ocr_pieces():
    from engine.catalog import load_catalog, lookup_profile
    from engine.pdf_contexts import assemble_built_up_labels

    canvas = [
        (100.0, 500.0, "WEB 650 X 14"), (112.0, 504.0, "250"), (100.0, 493.5, "FLG 300x25"),
        (900.0, 500.0, "WEB 14"), (900.0, 493.5, "FLG 300x5"),   # clipped: takes the sheet's full reading
    ]
    out = assemble_built_up_labels(canvas)
    assert [t for _, _, t in out] == ["BU W250/650x14 - F300x25"] * 2
    assert round(lookup_profile(load_catalog().records, out[0][2])["unit_wt"], 3) == 167.205


def test_dimension_chain_scale_and_user_z_sections():
    from engine.catalog import load_catalog, lookup_profile
    from engine.grid_geometry import dimension_chain_scale

    # 5890 mm bays drawn 160 pt apart -> 0.0368 m per pt
    texts = [(80.0 + 160.0 * i, 900.0, "5890") for i in range(6)]
    m_per_pt, n = dimension_chain_scale(texts)
    assert abs(m_per_pt - 5.89 / 160.0) < 1e-6 and n >= 3
    cat = load_catalog()
    z = lookup_profile(cat.records, "Z PURLINS 202/2.0")
    assert z["profile"] == "Z 202x65x20x2.0" and round(z["unit_wt"], 4) == 5.8404


# ---- agent review file: comparison and gap rows ----

_REVIEW = {
    "project_summary": "Portal frame shed, 6 frames.",
    "sheets": [{"sheet": "p1", "title": "FRAME @ GRID (3 to 8)", "kind": "frame elevation", "scale": "1:100", "summary": "frames"}],
    "frame_views": [{"title": "FRAME @ GRID (3 to 8)", "grid_lines": ["3", "4", "5", "6", "7", "8"], "frame_count": 6, "span_m": 47.1, "notes": ""}],
    "members": [
        {"member_type": "Rafter", "profile": "UB 610x229x140", "qty": 24, "length_m": 12.0, "location": "GL3-8", "basis": "4 per frame", "source": "p1", "confidence": "high"},
        {"member_type": "Tie Beam", "profile": "CHS 140x4", "qty": 10, "length_m": 5.585, "location": "eaves", "basis": "plan", "source": "p2", "confidence": "medium"},
        {"member_type": "Other", "profile": "", "qty": 3, "length_m": 1.0, "location": "", "basis": "", "source": "", "confidence": "low"},
    ],
    "rules_and_notes": ["@1470 mm max purlin spacing"],
    "questions": ["Purlin size?"],
}


def test_review_compare_and_gap_rows():
    from engine.review import compare_with_engine, review_gap_rows, validate_review

    cat = load_catalog()
    rv = validate_review(_REVIEW)
    assert len(rv["members"]) == 2  # empty profile dropped
    engine_rows = [{"profile": "UB 610X229X140", "qty": 24, "length_m": 11.5, "member_mark": "Rafter", "drawing_ref": "x", "remarks": ""}]
    cmp = {r["profile"]: r for r in compare_with_engine(engine_rows, rv, cat.records)}
    assert cmp["UB 610X229X140"]["status"] == "agree"
    assert cmp["CHS 140x4"]["status"] == "review only"
    gap = review_gap_rows(engine_rows, rv, cat.records)
    assert [g["profile"] for g in gap] == ["CHS 140x4"] and "From agent review" in gap[0]["remarks"]


def test_review_schema_matches_member_types():
    from engine.review import MEMBER_TYPES, REVIEW_SCHEMA

    item = REVIEW_SCHEMA["properties"]["members"]["items"]
    assert item["properties"]["member_type"]["enum"] == MEMBER_TYPES
    assert set(item["required"]) == set(item["properties"])


# ---- open-mto packaging: CLI and skill files ----

def test_skill_copies_identical():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    a = open(os.path.join(root, "skills", "steel-mto", "SKILL.md"), encoding="utf-8").read()
    b = open(os.path.join(root, ".claude", "skills", "steel-mto-takeoff", "SKILL.md"), encoding="utf-8").read()
    assert a == b and a.startswith("---\nname: steel-mto-takeoff\n")


def test_cli_inspect_takeoff_compare(tmp_path):
    import json
    import subprocess
    import sys

    import pymupdf as fitz

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pdf = tmp_path / "plan.pdf"
    doc = fitz.open()
    page = doc.new_page(width=1684, height=1191)
    page.insert_text((1300, 1150), "SCALE 1:100", fontsize=8)
    page.insert_text((200, 600), "ROOF FLOOR FRAMING LAYOUT", fontsize=10)
    page.insert_text((300, 300), "UB 457x191x74", fontsize=8)
    page.draw_line((250, 310), (450, 310))
    doc.save(str(pdf))
    doc.close()
    cli = [sys.executable, os.path.join(root, "mto.py")]
    r = subprocess.run(cli + ["inspect", str(pdf), "--json"], capture_output=True, text=True, check=True)
    assert "UB 457X191X74" in json.loads(r.stdout)["sheets"][0]["section_labels"]
    out = tmp_path / "mto.xlsx"
    subprocess.run(cli + ["takeoff", str(pdf), "--out", str(out)], capture_output=True, text=True, check=True)
    assert out.exists() and (tmp_path / "mto.json").exists()
    r = subprocess.run(cli + ["compare", str(tmp_path / "mto.json"), str(tmp_path / "mto.json")], capture_output=True, text=True, check=True)
    assert "100.0% matched by profile" in r.stdout
    r = subprocess.run(cli + ["schema"], capture_output=True, text=True, check=True)
    assert json.loads(r.stdout)["required"][0] == "project_summary"


def test_compare_uses_the_reference_sheets_own_unit_weight(tmp_path):
    import mto

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "MTO"
    ws.append(["ITEM", "Ref", "PROFILE", "QTY", "LENGTH", "UNIT WT."])
    ws.append(["Det A", "", "PL 30mm", 102, 1.18, 47.1])  # no width: must not be looked up
    ws.append(["Frame", "", "UC 203x203x46", 4, 6.43, None])  # no weight: database is used
    path = tmp_path / "ref.xlsx"
    wb.save(path)
    assert mto._read_mto_xlsx(str(path)) == [("PL 30mm", 102.0, 1.18, 47.1), ("UC 203x203x46", 4.0, 6.43, 0.0)]


# ---- mto.py compare: matching of section names (made-up rows: profile, qty, length, own kg/m) ----


def _compare(result, reference):
    import mto
    from engine.catalog import load_catalog

    return mto.compare_rows(result, reference, load_catalog().records)


def test_compare_trailing_zeros_are_the_same_section():
    c = _compare([("Z 200x60x20x2", 10, 6.0, 0)], [("Z 200x60x20x2.0", 10, 6.0, 0), ("Z 200x60x20x1.5", 10, 6.0, 0)])
    assert c["result"]["Z200X60X20X2"] == c["reference"]["Z200X60X20X2"] == c["matched_kg"]
    assert "Z200X60X20X1.5" in c["reference"] and "Z200X60X20X1.5" not in c["result"]  # 1.5 is not 2.0
    assert c["grouped"] == {"Z200X60X20X2": ["Z 200x60x20x2", "Z 200x60x20x2.0"]}


def test_compare_half_sections_count_under_the_full_section_once():
    c = _compare(
        [("UB 610x229x140", 1, 10.0, 100.0), ("1/2 UB 610x229x140", 2, 5.0, 0), ("1/2 UC 203x203x46", 1, 2.0, 20.0)],
        [("UB 610x229x140", 1, 10.0, 100.0), ("UC 203x203x46", 1, 2.0, 20.0)],
    )
    # the half section already has half the kg/m (about 70): 10 m adds about 700 kg, not 350 or 1400
    assert set(c["result"]) == {"UB610X229X140", "UC203X203X46"}
    assert abs(c["result"]["UB610X229X140"] - (1000.0 + 699.5)) < 2.0
    assert c["matched_kg"] == 1000.0 + 40.0
    assert "1/2 UB 610x229x140" in c["grouped"]["UB610X229X140"]


def test_compare_plates_without_a_width_compare_by_thickness():
    mine = [("PL 30x200", 2, 1.0, 0), ("PL 30x400", 1, 1.0, 0), ("PL 12x100", 1, 1.0, 0)]
    c = _compare(mine, [("PL 30mm", 4, 1.0, 47.1), ("PL 12x150", 1, 1.0, 0)])
    assert set(c["result"]) == {"PL 30 (all widths)", "PL12X100"}
    assert set(c["reference"]) == {"PL 30 (all widths)", "PL12X150"}  # 12 mm has widths on both sides: full size
    assert abs(c["matched_kg"] - 4 * 47.1) < 1e-6
    # the plate without a width may be on either side
    assert "PL 30 (all widths)" in _compare([("PL 30mm", 1, 1.0, 47.1)], mine)["reference"]
    # widths everywhere: nothing is grouped
    assert _compare(mine, mine)["grouped"] == {}


def test_compare_only_warns_about_a_possible_typing_slip():
    c = _compare([("UB 203x103x23", 10, 10.0, 0)], [("UB 203x102x23", 10, 10.0, 0)])
    assert c["matched_kg"] == 0 and c["grouped"] == {}  # not merged
    (slip,) = c["slips"]
    assert (slip["name"], slip["meant"], slip["reference_kg"]) == ("UB203X103X23", "UB203X102X23", 0.0)
    assert abs(slip["result_kg"] - 2300) < 20
    # a real section, another kg/m, or a bigger difference is no typing slip
    for name in ("UB 203x102x23", "UB 203x102x24", "UB 203x106x23"):
        assert _compare([(name, 1, 1.0, 23.0)], [])["slips"] == []


def test_compare_totals_do_not_change_and_notes_are_printed(tmp_path):
    import subprocess

    from engine.catalog import load_catalog, lookup_profile

    records = load_catalog().records
    rows = [
        ("Z 200x60x20x2", 7, 6.1, 0), ("Z 200x60x20x2.0", 3, 5.9, 5.5), ("1/2 UB 610x229x140", 4, 3.3, 0),
        ("UB 610x229x140", 2, 9.7, 0), ("PL 30mm", 5, 1.1, 47.1), ("PL 30x250", 6, 0.4, 0), ("UB 203x103x23", 2, 4.0, 23.1),
    ]
    want = sum((own or lookup_profile(records, p)["unit_wt"]) * q * ln for p, q, ln, own in rows)
    c = _compare(rows, rows[:4])
    assert abs(sum(c["result"].values()) - want) < 1e-6
    assert abs(sum(c["reference"].values()) - sum((o or lookup_profile(records, p)["unit_wt"]) * q * ln for p, q, ln, o in rows[:4])) < 1e-6

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "MTO"
    ws.append(["PROFILE", "QTY", "LENGTH", "UNIT WT."])
    for r in rows:
        ws.append([r[0], r[1], r[2], r[3] or None])
    path = str(tmp_path / "made_up.xlsx")
    wb.save(path)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, os.path.join(root, "mto.py"), "compare", path, path], capture_output=True, text=True, check=True)
    assert f"result {want / 1000:.2f} t | reference {want / 1000:.2f} t | 100.0% of total | 100.0% matched" in r.stdout
    assert "PL 30 (all widths): PL 30mm, PL 30x250" in r.stdout
    assert "possible typing slip: UB203X103X23, did you mean UB203X102X23?" in r.stdout


# ---- 3D checking view (made-up building: grids 1-3 at 8 m, A-C at 10 m, floor +4.00, eaves +6.00) ----


def _tiny_building():
    plan = [(60.0 + 10.0 * i, 105.0, t) for i, t in enumerate("ABC")] + [(55.0, 100.0 - 8.0 * i, str(i + 1)) for i in range(3)]
    elev = [(10.0 * i, 205.0, t) for i, t in enumerate("ABC")] + [(25.0, 206.0, "EAVE LEVEL (+6.00M.)"), (25.0, 204.0, "MEZZ. FLOOR (+4.00 M.)")]
    ctx = {"unit_to_m": 1.0}
    ctxs = [
        {**ctx, "layout": "P", "role": "ROOF", "texts": plan},
        # the rafter is drawn as two faces, 0.45 m apart; its label sits at the lower one
        {**ctx, "layout": "E", "role": "ELEVATION", "texts": elev, "struct_segs": [(0.0, 206.0, 20.0, 207.0, 20.025, "S"), (0.0, 206.45, 20.0, 207.45, 20.025, "S")]},
    ]

    def row(mark, profile, qty, length, at=None, remarks=""):
        r = {"drawing_ref": "S-1", "member_mark": mark, "profile": profile, "grade": "S355", "qty": qty, "length_m": length, "remarks": remarks}
        return {**r, "at": at} if at else r

    rows = [
        row("Column", "UC 203x203x46", 2, 6.0, {"sheet": "P", "on": "ground", "pts": [(60.5, 99.5), (80.4, 100.3)]}),
        # rafter A-C rising from 6 to 7 m, drawn once for frames 1 to 3
        row("Rafter", "UB 457x191x67", 3, 20.025, {"sheet": "E", "on": "elevation", "view": "FRAME @ GRID (1 TO 3) [E]", "segs": [(0.0, 206.0, 20.0, 207.0)]}),
        row("Beam", "UB 305x165x40", 1, 10.0, {"sheet": "P", "on": "floor", "segs": [(60.0, 92.0, 70.0, 92.0)]}),
        row("Purlin", "Z 200x60x20x2", 5, 8.0, {"sheet": "P", "on": "roof", "segs": [(60.0, 100.0, 60.0, 92.0), (80.0, 100.0, 80.0, 92.0)]}, "CHECK"),
        row("End Plate", "PL 20x200", 6, 0.4),
    ]
    return rows, ctxs


def test_positions_come_from_grids_and_written_levels():
    from engine.positions import _title_grids, locate_members

    assert _title_grids("FRAME @ GRID (3 TO 8) [P3]") == ["3", "4", "5", "6", "7", "8"]
    assert _title_grids("RIGID FRAME ELEVATION @ GL. 4,5,13 [L (1)]") == ["4", "5", "13"]
    assert _title_grids("SIDE WALL ELEVATION @ GL. G. [L (14)]") == ["G"]

    rows, ctxs = _tiny_building()
    counted = [(r["qty"], r["length_m"], r["profile"]) for r in rows]
    records = load_catalog().records
    depth = lookup_profile(records, "UB 457x191x67")["H_mm"] / 1000.0
    # column lines on the elevation: feet 0.3 m below 0.00, the one at grid C reaches higher
    model = locate_members(rows, ctxs, records, {"UC 203x203x46": [("E", (0.0, 199.7, 0.0, 205.7)), ("E", (20.0, 199.7, 20.0, 206.2))]})
    assert [(r["qty"], r["length_m"], r["profile"]) for r in rows] == counted and not any("at" in r for r in rows)
    assert model["grids"] == {"numbered": [["1", 0.0], ["2", 8.0], ["3", 16.0]], "lettered": [["A", 0.0], ["B", 10.0], ["C", 20.0]]}
    got = {i: [m for m in model["members"] if m["row"] == i] for i in range(5)}
    assert [(m["a"], m["b"]) for m in got[0]] == [([0.0, -0.3, 0.0], [0.0, 5.7, 0.0]), ([20.0, -0.3, 0.0], [20.0, 6.2, 0.0])]
    # top of the section on the drawn upper face, not its middle on the lower one
    mid = 6.45 - depth / 2.0
    assert [m["a"][2] for m in got[1]] == [0.0, 8.0, 16.0]
    assert all(abs(m["a"][1] - mid) < 0.002 and abs(m["b"][1] - mid - 1.0) < 0.002 for m in got[1])
    assert abs(got[2][0]["a"][1] - (4.0 - lookup_profile(records, "UB 305x165x40")["H_mm"] / 2000.0)) < 0.002  # top at +4.00
    # two of five purlins are drawn: all five, evenly spaced on the slope, marked approximate
    # and each sits on the rafter (half its own 200 mm depth above the top face)
    assert [m["a"][0] for m in got[3]] == [0.0, 5.0, 10.0, 15.0, 20.0]
    assert all(abs(m["a"][1] - (6.55 + m["a"][0] / 20.0)) < 0.002 for m in got[3])
    assert all(m["approx"] for m in got[3]) and not got[1][0]["approx"]
    assert got[4] == []  # no drawn position: not placed


def test_positions_follow_grid_lines_a_bent_frame_and_the_column_tops():
    from engine.positions import locate_members

    records = load_catalog().records
    rows, ctxs = _tiny_building()
    plan, elev = ctxs
    # every bubble text sits beside its grid line: 0.4 m on plan and on the elevation
    plan["texts"] = [(x - 0.4, y, t) if t in "ABC" else (x, y + 0.4, t) for x, y, t in plan["texts"]]
    elev["texts"] = [(x - 0.4, y, t) if t in "ABC" else (x, y, t) for x, y, t in elev["texts"]]
    # grid lines; frame 3 is drawn bent on the roof plan (0 to 3 m off its grid line), frames 1 and 2 straight
    plan["struct_segs"] = [(60.0 + 10.0 * i, 104.0, 60.0 + 10.0 * i, 80.0, 24.0, "G") for i in range(3)]
    plan["struct_segs"] += [(56.0, 100.0 - 8.0 * i, 85.0, 100.0 - 8.0 * i, 29.0, "G") for i in range(3)]
    plan["struct_segs"] += [(60.0, 100.0, 80.0, 100.0, 20.0, "R"), (60.0, 92.0, 80.0, 92.0, 20.0, "R"), (60.0, 84.0, 80.0, 87.0, 20.2, "R")]
    elev["struct_segs"] += [(10.0 * i, 204.5, 10.0 * i, 199.7, 4.8, "G") for i in range(3)]
    # wall at grid A: beam between columns 1 and 2, top level with the column tops drawn there (+6.30)
    wall = [(8.0 * i - 0.4, 205.0, str(i + 1)) for i in range(3)] + [(25.0, 206.0, "EAVE LEVEL (+6.00M.)"), (25.0, 204.0, "FLOOR (+4.00 M.)")]
    # a level note repeated beside its line must not move the 0.00 line
    wall += [(3.0 * k, 203.7, "S.S.L.(+4.00M.)") for k in range(6)]
    beam = lookup_profile(records, "UB 305x165x40")["H_mm"] / 1000.0
    segs = [(8.0 * i, 206.3, 8.0 * i, 199.7, 6.6, "C") for i in range(3)] + [(0.5, 206.3, 7.5, 206.3, 7.0, "B"), (0.5, 206.3 - beam, 7.5, 206.3 - beam, 7.0, "B")]
    ctxs.append({"unit_to_m": 1.0, "layout": "W", "role": "ELEVATION", "texts": wall, "struct_segs": segs})
    rows.append({**rows[2], "at": {"sheet": "W", "on": "elevation", "view": "SIDE WALL ELEVATION @ GL. A [W]", "segs": [(0.5, 206.3 - beam, 7.5, 206.3 - beam)]}})

    model = locate_members(rows, ctxs, records, {"UC 203x203x46": [("E", (0.0, 199.7, 0.0, 205.7)), ("E", (20.0, 199.7, 20.0, 206.2))]})
    assert model["grids"] == {"numbered": [["1", 0.0], ["2", 8.0], ["3", 16.0]], "lettered": [["A", 0.0], ["B", 10.0], ["C", 20.0]]}
    raf = [m for m in model["members"] if m["row"] == 1]
    assert [(m["a"][0], m["a"][2], m["b"][0], m["b"][2]) for m in raf] == [(0.0, 0.0, 20.0, 0.0), (0.0, 8.0, 20.0, 8.0), (0.0, 16.0, 20.0, 13.0)]
    (w,) = [m for m in model["members"] if m["row"] == 5]
    assert (w["a"][0], w["a"][2], w["b"][2]) == (0.0, 0.5, 7.5)
    assert abs(w["a"][1] + beam / 2.0 - 5.7) < 0.002 and w["approx"]  # level with the placed column, not 0.6 m above it


def test_haunches_and_plates_hang_on_the_joint_their_callout_points_to():
    from engine.positions import locate_members

    records = load_catalog().records
    rows, ctxs = _tiny_building()
    # DETAIL 'A' is called up once, at the grid A end of the frame drawn for grids 1 to 3
    ctxs[1]["texts"] += [(1.0, 205.0, "DETAIL 'A'"), (8.0, 197.5, "FRAME @ GRID (1 TO 3)")]
    view = {"on": "haunch", "view": "FRAME @ GRID (1 TO 3) [E]"}
    rows += [
        {**rows[4], "member_mark": "Haunch", "profile": "1/2 UB 457x191x67", "qty": 6, "length_m": 1.0, "at": view},
        {**rows[4], "member_mark": "End Plate", "profile": "PL 20x200", "qty": 3, "length_m": 0.8, "at": {"on": "joint", "detail": "A"}},
        {**rows[4], "member_mark": "Column Stiffener", "profile": "PL 10x90", "qty": 4, "length_m": 0.18, "at": {"on": "joint", "detail": "A"}},
        {**rows[4], "member_mark": "End Plate", "profile": "PL 25x200", "qty": 3, "length_m": 0.8, "at": {"on": "joint", "detail": "B"}},
    ]
    model = locate_members(rows, ctxs, records)
    got = {i: [m for m in model["members"] if m["row"] == i] for i in range(5, 9)}
    raf = next(m for m in model["members"] if m["row"] == 1)
    under = raf["a"][1] - lookup_profile(records, "UB 457x191x67")["H_mm"] / 2000.0
    assert len(got[5]) == 6 and all(m["k"] == "haunch" and m["approx"] for m in got[5])
    assert abs(got[5][0]["a"][1] - under) < 0.002 and abs(got[5][0]["b"][0] - 1.0) < 0.01  # starts at the column, 1 m long
    assert [(round(m["a"][0], 2), m["a"][2]) for m in got[6]] == [(0.01, 0.0), (0.01, 8.0), (0.01, 16.0)]
    assert all(abs(m["a"][1] - m["b"][1] - 0.8) < 0.002 and m["u"] == [1.0, 0.0, 0.0] for m in got[6])
    # a stiffener needs a column: only grid 1 has one at A (4 pieces); detail B has no callout, so it is not placed
    assert len(got[7]) == 4 and {m["a"][2] > 0 for m in got[7]} == {True, False}
    assert got[8] == []


def test_struts_need_their_own_double_line_and_label():
    from engine.positions_details import drawn_struts

    segs = [(0.0, 0.0, 0.0, 8.0, 8.0, "S"), (0.1, 0.0, 0.1, 8.0, 8.0, "S"), (5.0, 0.0, 5.0, 8.0, 8.0, "S"), (5.1, 0.0, 5.1, 8.0, 8.0, "S"), (9.0, 0.0, 9.0, 8.0, 8.0, "S")]
    ctx = {"unit_to_m": 1.0, "struct_segs": segs, "texts": [(0.3, 4.0, "TUB 120X120X8"), (0.4, 6.0, "TUB 120X120X8"), (9.2, 4.0, "TUB 120X120X8"), (5.3, 4.0, "SHS 100X100X5")]}
    assert drawn_struts(ctx, "SHS 120X120X8", 0.12) == [(0.05, 0.0, 0.05, 8.0)]


def test_stairs_follow_the_numbered_steps_of_the_floor_plan():
    from engine.positions_details import place_stair, stair_flights, step_chains

    # 10 steps along +x, a landing of 1.2 m, then 6 more; a grid bubble "02" far away is not a step
    xs = [0.3 * i for i in range(10)] + [2.7 + 1.2 + 0.3 * i for i in range(6)]
    pts = [(i + 1, x + 0.05, 0.5) for i, x in enumerate(xs)] + [(2, 40.0, 40.0)]
    lines = [(x, 0.0, x, 1.5) for x in xs]
    (chain,) = step_chains(pts)
    flights = stair_flights(chain, lines)
    assert [(f["steps"][0], f["steps"][-1]) for f in flights] == [(1, 10), (11, 16)]
    want = [(0, "Tread Plate", 0.005, 1.5, 16), (1, "Stringer", 0.26, 3.0, 4), (2, "Stringer", 0.15, 1.5, 2), (3, "Stringer", 0.25, 1.5, 1)]
    got = place_stair(flights, 16, 0.0, 3.2, want)
    treads = [g for g in got if g["row"] == 0]
    assert len(treads) == 16 and abs(treads[0]["a"][1] - 0.2) < 1e-6 and abs(treads[-1]["a"][1] - 3.2) < 1e-6
    posts = [g for g in got if g.get("post")]
    assert len(posts) == 2 and all(g["row"] == 3 and abs(g["a"][0] - 3.3) < 1e-6 and g["a"][1] == 0.0 for g in posts)  # under the landing
    # a whole stair: two stringers per flight and their level ends, four landing beams, one landing plate
    assert sum(g["row"] == 1 for g in got) == 6 and sum(g["row"] == 2 for g in got) == 4 and sum(g["row"] is None for g in got) == 1


def test_a_stray_line_beside_the_steps_does_not_move_a_flight():
    from engine.positions_details import stair_flights, stair_landings

    # 6 steps along +x, then a corner and 6 more along -z; a longer beam line ends beside the last step
    chain = [(i + 1, 0.3 * i + 0.05, 0.3) for i in range(6)] + [(i + 7, 1.6, -0.05 - 0.3 * i) for i in range(6)]
    lines = [(0.3 * i, 0.0, 0.3 * i, 1.5) for i in range(6)] + [(1.5, -0.3 * i, 3.1, -0.3 * i) for i in range(6)] + [(1.5, -2.0, 1.5, 0.0)]
    flights = stair_flights(chain, lines)
    assert [(f["lo"], f["hi"]) for f in flights] == [(0.0, 1.5), (1.5, 3.1)]
    (landing,) = stair_landings(flights)
    assert landing["kind"] == "corner" and abs(landing["a"] - 1.5) < 1e-6 and abs(landing["b"] - 3.1) < 1e-6


def test_level_lines_count_before_the_text_that_stands_above_them():
    from engine.positions import _levels

    marks = [("TOP LEVEL (+8.50M.)", 8.5), ("EAVE LEVEL (+8.00M.)", 8.0), ("FLOOR (+4.00 M.)", 4.0), ("GROUND FLOOR (+0.30 M.)", 0.3)]
    texts = [(50.0, 100.0 + v + 0.5, t) for t, v in marks]
    lines = [(48.0, 100.0 + v, 56.0, 100.0 + v, 8.0, "S") for _, v in marks]
    assert abs(_levels({"unit_to_m": 1.0, "texts": texts, "struct_segs": lines})[0] - 100.0) < 0.001
    assert abs(_levels({"unit_to_m": 1.0, "texts": texts, "struct_segs": []})[0] - 100.5) < 0.001  # only the text to go by


def test_slab_outline_is_a_closed_area_with_a_level_note():
    from engine.surroundings import slab_outlines

    def box(x0, z0, x1, z1):
        return [(x0, z0, x1, z0), (x1, z0, x1, z1), (x1, z1, x0, z1), (x0, z1, x0, z0)]

    # two rooms share a beam drawn as a double line; only the first has the note. Beam ends stop 8 cm short
    segs = box(0, 0, 5, 6)[:3] + [(0, 5.92, 0, 0.08)] + box(0, 6.2, 3, 9) + [(8, 0, 8, 9), (8, 0, 20, 0)]
    slabs = slab_outlines(segs, [(2.0, 3.0), (12.0, 5.0)])  # the second note stands in an open area
    size = lambda p: abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(p, p[1:] + p[:1]))) / 2.0
    assert len(slabs) == 2 and abs(sum(size(p) for p in slabs) - (5 * 6.1 + 3 * 2.9)) < 1.0
    assert slab_outlines(segs, []) == [] and slab_outlines(segs, [(12.0, 5.0)]) == []


def test_surroundings_follow_the_columns_and_never_change_the_weight():
    from engine.surroundings import build_surroundings, drawn_openings
    from engine.view3d import PLACEMENTS_EXAMPLE, build_view

    # a door (with its shutter box) and a window with an inner frame on the elevation of grid B
    def box(x0, y0, x1, y1, layer):
        return [(x0, y0, x1, y0, 1.0, layer), (x1, y0, x1, y1, 1.0, layer), (x1, y1, x0, y1, 1.0, layer), (x0, y1, x0, y0, 1.0, layer)]

    segs = box(102, 50, 106, 54, "Doors") + [(102, 54.5, 106, 54.5, 1.0, "Doors")] + box(102, 55, 106, 56, "WIN") + box(102.1, 55.1, 105.9, 55.9, "WIN") + box(110, 50, 112, 52, "Beam")
    ctx = {"unit_to_m": 1.0, "struct_segs": segs, "texts": [(105.0, 45.0, "SIDE WALL ELEVATION @ GL. B")]}
    grid = {"num": {"1": 0.0, "2": 8.0, "3": 16.0}, "let": {"A": 0.0, "B": 12.0}}
    found = drawn_openings(ctx, [50.0], grid, lambda c, labels, coord: [(60.0, -100.0, 1.0)], lambda t: ["B"])
    assert [(o["kind"], o["wall"], o["from"], o["to"], o["bottom"], o["top"]) for o in found] == [("door", "B", 2.0, 6.0, 0.0, 4.5), ("window", "B", 2.0, 6.0, 5.0, 6.0)]

    cols = [{"type": "Column", "profile": "UC", "a": [x, 0.0, z], "b": [x, 7.0, z]} for x in (0.0, 12.0) for z in (0.0, 8.0, 16.0)]
    cols.append({"type": "Column", "profile": "UC", "a": [6.0, 0.0, 8.0], "b": [6.0, 7.5, 8.0]})  # inside the building
    purlins = [{"type": "Purlin", "profile": "Z", "a": [x, 7.2, 0.0], "b": [x, 7.2, 8.0]} for x in (1.0, 2.5, 4.0, 9.0)]
    grids = {"numbered": [["1", 0.0], ["2", 8.0], ["3", 16.0]], "lettered": [["A", 0.0], ["B", 12.0]]}
    env = build_surroundings({"wall_top": 8.0, "wall_thickness": 0.2, "floor_top": 0.3, "openings": found}, cols + purlins, grids, lambda p: 0.2)
    assert len(env["walls"]) == 4 and [len(w["holes"]) for w in env["walls"] if w["holes"]] == [2]
    assert len(env["roof"]) == 2 and abs(env["roof"][0][0][1] - 7.31) < 1e-6  # on top of the purlins; no sheet over the 5 m gap
    assert build_surroundings({}, cols, grids, lambda p: 0.2) == {"roof": [], "floors": [], "walls": []}  # nothing written, nothing drawn

    records = load_catalog().records
    result = {"steel_rows": [{"drawing_ref": "S-1", "member_mark": "Column", "profile": "UC 254x254x89", "grade": "S355", "qty": 4, "length_m": 6.0, "remarks": ""}], "model": {"grids": grids, "members": []}}
    bare = build_view(result, records, {"grids": PLACEMENTS_EXAMPLE["grids"]})
    full = build_view(result, records, {k: PLACEMENTS_EXAMPLE[k] for k in ("grids", "surroundings")})
    assert full["env"]["floors"] and (full["total_kg"], full["shown_kg"], full["members"]) == (bare["total_kg"], bare["shown_kg"], bare["members"])


def test_view3d_reports_what_is_not_shown_and_takes_agent_placements(tmp_path):
    import json
    import subprocess

    from engine.positions import locate_members
    from engine.view3d import build_view

    records = load_catalog().records
    rows, ctxs = _tiny_building()
    result = {"steel_rows": rows, "model": locate_members(rows, ctxs, records)}
    v = build_view(result, records)
    assert [(m["type"], m["qty"], m["of"]) for m in v["missing"]] == [("End Plate", 6, 6)] and v["over"] == []
    want = sum(r["qty"] * r["length_m"] * lookup_profile(records, r["profile"])["unit_wt"] for r in rows)
    assert abs(v["total_kg"] - want) < 1.0
    assert abs(v["total_kg"] - v["shown_kg"] - v["missing"][0]["kg"]) < 0.3
    assert {m["st"] for m in v["members"] if m["t"] == "Purlin"} == {"check"}

    pl = {"members": [
        {"type": "End Plate", "profile": "PL 20x200", "from": ["A", 5.8, "1"], "to": ["A", 6.2, "1"], "frames": "1-3", "source": "S-2"},
        {"type": "Girt", "profile": "Z 250x75x2", "from": ["A+0.2", 1.5, "1"], "to": ["A+0.2", 1.5, "2"], "count": 2, "step": [0, 1.5, 0]},
    ]}
    v = build_view(result, records, pl)
    assert [(m["type"], m["qty"]) for m in v["missing"]] == [("End Plate", 3)]
    assert v["over"] == [{"type": "Girt", "profile": "Z 250x75x2", "n": 2, "of": 0, "kg": 0}]  # not in the MTO: reported
    girts = [m for m in v["members"] if m["t"] == "Girt"]
    assert [m["a"] for m in girts] == [[0.2, 1.5, 0.0], [0.2, 3.0, 0.0]] and girts[0]["st"] == "extra"
    try:
        build_view(result, records, {"members": [{"type": "Beam", "profile": "UB 305x165x40", "from": ["K", 0, "1"], "to": ["A", 0, "1"]}]})
        raise AssertionError("an unknown grid must be refused")
    except ValueError as e:
        assert "placements member 1" in str(e) and "'K'" in str(e)

    rows[0]["remarks"] = "</script><b>x"  # drawing text must not break out of the page
    (tmp_path / "mto.json").write_text(json.dumps(result), encoding="utf-8")
    cli = [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mto.py")]
    r = subprocess.run(cli + ["view3d", str(tmp_path / "mto.json"), "--out", str(tmp_path / "m.html")], capture_output=True, text=True, check=True)
    assert "End Plate" in r.stdout
    page = (tmp_path / "m.html").read_text(encoding="utf-8")
    assert "</script><b>x" not in page and "UB 457x191x67" in page and "/*DATA*/" not in page and "<script src" not in page
    r = subprocess.run(cli + ["view3d", "--example"], capture_output=True, text=True, check=True)
    assert build_view({"steel_rows": rows, "model": None}, records, json.loads(r.stdout))["members"]


def _dimensioned_sheet(k, x0=100.0, y0=100.0, bays=(6000, 6000, 5500, 7000, 4800, 6200), rot=0):
    """A made-up PDF sheet: grid lines, one dimension line and its figures, drawn at `k` mm per point."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=1000, height=700)
    x = x0
    page.draw_line((x0, y0), (x0 + sum(bays) / k, y0))
    page.draw_line((x0, y0 - 8), (x0, y0 + 420))
    for b in bays:
        page.insert_text((x + b / k / 2 - 10, y0 - 3), str(b), fontsize=9)
        x += b / k
        page.draw_line((x, y0 - 8), (x, y0 + 420))
    page.insert_text((800, 650), "SCALE 1:50", fontsize=9)
    for i in range(12):
        page.insert_text((60, 400 + 12 * i), "GENERAL NOTE ABOUT STEEL", fontsize=6)
    page.set_rotation(rot)
    return doc


def test_sheet_scale_comes_from_the_dimensions_not_from_the_written_scale():
    from engine.catalog import load_catalog
    from engine.view2d import build_sheets, scale_at

    for rot in (0, 270):
        (s,) = build_sheets("made-up.pdf", _dimensioned_sheet(47.3, rot=rot).tobytes(), load_catalog().records)
        assert s["written"] == ["1:50"] and s["scales"][0]["box"] is None and s["scales"][0]["dims"] == 6, rot
        assert abs(scale_at(s["scales"], 500, 300) / 47.3 - 1) < 0.001


def test_detail_box_has_its_own_scale_and_no_dimensions_means_no_scale():
    from engine.sheet_scale import dimension_figures, scale_groups, sheet_scales

    frame = [(300, 300, 500, 300), (500, 300, 500, 500), (500, 500, 300, 500), (300, 500, 300, 300)]
    dim = [(330, 340, 430, 340), (330, 335, 330, 345), (360, 335, 360, 345), (380, 335, 380, 345), (430, 335, 430, 345)]
    word = lambda x, y, t: (x - 6, y - 4, x + 6, y + 4, t)
    words = [word(345, 335, "150"), word(370, 335, "100"), word(405, 335, "250"), word(380, 325, "999")]
    (s,) = sheet_scales(words, frame + dim, 1000, 700)
    assert s["box"] == (300, 300, 500, 500) and abs(s["k"] - 5.0) < 0.02 and s["dims"] == 3
    assert sheet_scales([], frame + dim, 1000, 700) == []
    assert scale_groups(dimension_figures([word(345, 335, "150")]), dim) == []  # one figure alone proves nothing


def test_equal_pieces_in_a_row_do_not_give_a_third_of_the_scale():
    from engine.sheet_scale import PT_MM, dimension_figures, scale_groups

    k = 20 * PT_MM  # 1:20, a ladder of 200 mm rungs; every 200 is also the middle of three pieces
    step = 200 / k
    lines = [(100, 100, 100, 100 + 15 * step)] + [(96, 100 + i * step, 104, 100 + i * step) for i in range(16)]
    lines += [(300, 100, 300 + 3200 / k, 100), (300, 95, 300, 105), (300 + 3200 / k, 95, 300 + 3200 / k, 105), (300, 200, 300 + 850 / k, 200), (300, 195, 300, 205), (300 + 850 / k, 195, 300 + 850 / k, 205)]
    words = [(90, 100 + (i + 0.5) * step - 8, 97, 100 + (i + 0.5) * step + 8, "200") for i in range(15)]
    words += [(300 + 1600 / k - 9, 90, 300 + 1600 / k + 9, 97, "3200"), (300 + 425 / k - 8, 190, 300 + 425 / k + 8, 197, "0.85")]
    top = scale_groups(dimension_figures(words), lines)[0]
    assert abs(top["k"] / k - 1) < 0.005 and top["dims"] == 17


def test_written_scale_only_confirms_and_far_places_are_not_confirmed():
    from engine.sheet_scale import PT_MM, page_lines, sheet_scales
    from engine.view2d import confirmed_at, page_words

    page = _dimensioned_sheet(75 * PT_MM, bays=(3000,) * 6)[0]
    words, lines = page_words(page)[0], page_lines(page)
    assert sheet_scales(words, lines, 1000, 700) == []  # six times the same figure could also be another scale
    assert sheet_scales(words, lines, 1000, 700, (50.0,)) == []  # and a written scale that disagrees does not help
    (s,) = sheet_scales(words, lines, 1000, 700, (75.0,))
    assert s["box"] is None and s["dims"] == 6
    assert confirmed_at([s], 1000, 700, [200, 110]) and not confirmed_at([s], 1000, 700, [200, 600])


# ---- turned pages, framing schedules, portal columns (made-up sheets) ----


def _turned(src, rot):
    """The same sheet saved on a page with a rotation flag: it looks the same, its raw coordinates do not."""
    import pymupdf

    w, h = src[0].rect.width, src[0].rect.height
    doc = pymupdf.open()
    page = doc.new_page(width=h if rot in (90, 270) else w, height=w if rot in (90, 270) else h)
    page.show_pdf_page(page.rect, src, 0, rotate=rot)
    page.set_rotation(rot)
    return doc


def _roof_sheet():
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=1684, height=1191)
    page.draw_line((1500, 20), (1500, 1170))  # title strip edge, further right than 82% of the width
    page.insert_text((1540, 1150), "SCALE 1:100", fontsize=8)
    page.insert_text((300, 900), "ROOF FRAMING PLAN", fontsize=10)
    page.insert_text((400, 296), "UB 457x191x74", fontsize=8)
    page.draw_line((300, 300), (640, 300))
    page.draw_line((1450, 200), (1450, 700))
    page.insert_text((1440, 190), "18", fontsize=9)  # last grid, left of the strip edge
    for i in range(14):
        page.insert_text((320, 500 + 12 * i), "GENERAL NOTE ABOUT STEEL", fontsize=6)
    return doc


def test_a_turned_page_gives_the_same_texts_lines_and_rows():
    from engine.catalog import load_catalog
    from engine.parsers import run_auto_takeoff
    from engine.pdf_contexts import build_pdf_contexts

    cat, seen = load_catalog(), {}
    for rot in (0, 90, 180, 270):
        pdf = _turned(_roof_sheet(), rot).tobytes()
        ctx = build_pdf_contexts("sheet.pdf", pdf)[0][0]
        texts = sorted((round(x), round(y), t) for x, y, t in ctx["texts"])
        segs = sorted((*sorted((round(s[0]), round(s[2]))), *sorted((round(s[1]), round(s[3])))) for s in ctx["struct_segs"])
        rows = [(r["profile"], r["qty"], round(r["length_m"], 2)) for r in run_auto_takeoff([("sheet.pdf", pdf)], cat.records)["steel_rows"]]
        seen[rot] = (texts, segs, rows)
    assert any(t == "18" for _, _, t in seen[0][0])  # not lost in the title strip
    assert seen[0][1] and seen[0][2]
    assert seen[90] == seen[0] and seen[180] == seen[0] and seen[270] == seen[0]


def test_a_thin_rectangle_on_a_turned_page_is_one_member_line():
    import pymupdf

    from engine.vector_scale import _extract_page_segments

    page = pymupdf.open().new_page(width=700, height=1000)
    page.draw_rect((100, 400, 350, 404))  # lies flat before the page is turned
    for rot in (90, 270):
        page.set_rotation(rot)
        (seg,) = _extract_page_segments(page, min_pt=1.0)
        assert abs(seg["x1"] - seg["x2"]) < 0.01 and round(abs(seg["y1"] - seg["y2"])) == 250


def test_framing_schedule_is_a_list_of_marks_for_its_own_sheet():
    from engine.cad_workflow import _count_schedule_marks, _decode_schedules, _in_box
    from engine.catalog import load_catalog

    cat = load_catalog()

    def sheet(lay, section):
        labels = [(3.0, -4.0, "SB1"), (9.0, -4.0, "SB1"), (0.2, -12.0, "SB1")]
        table = [(20.0, -30.0, "FRAMING SCHEDULE"), (19.0, -31.0, "Type Mark"), (19.0, -32.0, "SB1"), (23.0, -32.0, section)]
        aside = [(30.0, -10.0, "SB1")]  # a section drawn beside the plan
        lines = [(0.0, -4.2, 12.0, -4.2, 12.0, "BEAM"), (0.0, -8.0, 0.0, -16.0, 8.0, "BEAM")]
        return {**_grid_ctx(extra_texts=labels + table + aside, segs=lines), "layout": lay}

    a, b = sheet("A", "UB 457x191x67"), sheet("B", "UC 203x203x46")
    sched = _decode_schedules([a, b], cat.records, [])
    assert sched["sheet_marks"] == {"A": {"SB1": "UB 457X191X67"}, "B": {"SB1": "UC 203X203X46"}}
    assert _in_box(23.0, -32.0, sched["sched_boxes"], "A")  # the table row is not a beam
    assert not _in_box(9.0, -4.0, sched["sched_boxes"], "A")
    for ctx, prof in ((a, "UB 457X191X67"), (b, "UC 203X203X46")):
        rows, _ = _count_schedule_marks(ctx, sched, cat.records)
        assert {r["profile"] for r in rows} == {prof}
        # two level beams in 6 m bays and one upright beam in an 8 m bay
        assert sorted((r["qty"], r["length_m"]) for r in rows) == [(1, 6.0), (1, 6.0), (1, 8.0)]


def test_tapered_column_takes_its_outer_face():
    from engine.cad_workflow import _outer_face

    inner = (0.55, 5.5, 0.9, 8.9, 3.4)
    outer = (0.3, 5.5, 0.3, 9.8, 4.3)
    others = [(0.2, 0.0, 0.2, 10.0, 10.0), (1.6, 5.5, 1.6, 9.5, 4.0), inner, outer]
    assert _outer_face(inner, "BU W250/650X14 - F300X25", others, 1.0) == outer
    assert _outer_face(inner, "UC 203X203X46", others, 1.0) == inner


def test_compare_says_when_other_mto_sheets_are_left_out(tmp_path, capsys):
    import mto

    wb = openpyxl.Workbook()
    wb.active.title = "MTO- BUILDING A"
    wb.create_sheet("MTO- BUILDING B")
    wb.create_sheet("RATES")
    wb.active.append(["PROFILE", "QTY", "LENGTH"])
    wb.active.append(["UC 203x203x46", 2, 3.0])
    wb.save(tmp_path / "ref.xlsx")
    assert len(mto._read_mto_xlsx(str(tmp_path / "ref.xlsx"))) == 1
    out = capsys.readouterr().out
    assert "MTO- BUILDING B" in out and "RATES" not in out


def test_a_page_without_scale_offers_its_written_dimensions():
    import pymupdf

    from engine.view2d import build_sheets, written_dimensions

    words = [(0, 0, 20, 10, "5500"), (0, 50, 20, 60, "12,400"), (0, 90, 20, 99, "5500"), (0, 120, 9, 130, "150"), (0, 140, 9, 150, "M20")]
    assert [d[2] for d in written_dimensions(words)] == [12400, 5500]  # longest first, once each, no plate sizes

    doc = pymupdf.open()
    page = doc.new_page(width=1000, height=700)
    page.insert_text((200, 195), "5500", fontsize=9)
    for i in range(12):
        page.insert_text((60, 400 + 12 * i), "GENERAL NOTE ABOUT STEEL", fontsize=6)
    (lonely,) = build_sheets("a.pdf", doc.tobytes(), {})
    assert not lonely["scales"] and [d[2] for d in lonely["dims"]] == [5500]
    (known,) = build_sheets("b.pdf", _dimensioned_sheet(47.3).tobytes(), {})
    assert known["scales"] and known["dims"] == []


# ---- columns from a column layout sheet (made-up building: grids 1-4 along y, A-C along x) ----


def _column_rows(*other_sheets):
    from engine.cad_workflow import _framing_schedule, lookup_profile
    from engine.catalog import load_catalog
    from engine.column_layouts import column_layout_rows

    records = load_catalog().records
    marks = [(6.0 * i + 0.4, -8.0 * j - 0.4, "SC1") for i in range(3) for j in range(4)] + [(14.2, -8.0, "SC2")]
    table = [(24.0, -30.0, "COLUMN SCHEDULE"), (23.0, -31.0, "MARK"), (23.0, -32.0, "SC1"), (27.0, -32.0, "UC 254x254x73"), (23.0, -33.0, "SC2"), (27.0, -33.0, "UC 203x203x46")]
    layout = {**_grid_ctx(extra_texts=marks + table + [(2.0, -34.0, "COLUMN LAYOUT"), (30.0, -10.0, "SC1")]), "layout": "B1 P1", "display_title": "B1 P1", "role": "DETAIL"}
    rows, notes = column_layout_rows([layout, *other_sheets], _framing_schedule, records, lambda p: lookup_profile(records, p)["unit_wt"])
    assert "13 columns" in notes[0]  # not the table and not the detail beside the plan
    return sorted((r["profile"], r["qty"], r["length_m"], r["remarks"]) for r in rows)


def _section(texts=(), foot=0.0, layout="B1 P2", k=0.5):
    """Section at grid 1 drawn at another scale than its sheet: 1 unit on it is `k` m. Columns at A (9 m), B (10 m), C (9 m)."""
    segs, words = [], [(6.0 * i / k, 30.0, "ABC"[i]) for i in range(3)]
    for i, top in enumerate((9.0, 10.0, 9.0)):
        x = 6.0 * i / k
        segs += [(x + s * 0.127 / k, foot / k, x + s * 0.127 / k, top / k, (top - foot) / k, "PDF") for s in (-1, 1)]
        words.append((x + 0.8 / k, 7.5 / k, "SC1"))
    words += [(8.0, -4.0, "SECTION ALONG GRID 1"), *texts]
    return {"layout": layout, "display_title": layout, "role": "ROOF", "unit_to_m": 1.0, "texts": words, "struct_segs": segs, "vw": 60, "vh": 60}


def test_columns_are_counted_on_the_layout_and_measured_on_the_section():
    rows = _column_rows(_section())
    assert [(p, q, h) for p, q, h, _ in rows if "254" in p] == [("UC 254X254X73", 4, 10.0), ("UC 254X254X73", 8, 9.0)]
    # no height anywhere for SC2: said openly, never silent
    assert [(q, h) for p, q, h, _ in rows if "203" in p] == [(1, 7.6)] and "NOT FOUND" in rows[0][3]


def test_a_section_cut_off_below_is_measured_from_the_written_level():
    level = [(-4.0, 20.0, "ROOF +10.000")]  # beside the top of the middle column
    rows = _column_rows(_section(level, foot=6.0))
    assert [(q, h) for p, q, h, _ in rows if "254" in p] == [(4, 10.0), (8, 9.0)]


def test_without_a_section_the_written_levels_are_assumed_for_this_building_only():
    plan = {"layout": "B1 P3", "display_title": "", "role": "ROOF", "unit_to_m": 1.0, "struct_segs": [], "vw": 60, "vh": 60,
            "texts": [(0, 0, "ROOF LEVEL +9.450"), (0, 9, "TOP OF CANOPY +10.050"), (0, 5, "MEZZANINE LEVEL +5.550"), (9, 9, "SC1")]}
    rows = _column_rows(plan)
    assert [(p[:6], q, h) for p, q, h, _ in rows] == [("UC 203", 1, 5.55), ("UC 254", 12, 9.45)]
    assert all("ASSUMED" in r[3] for r in rows)
    assert {r[2] for r in _column_rows({**plan, "layout": "B2 P3"}, _section(layout="B2 P2"))} == {7.6}  # another building


# ---- members marked on a plan are measured on their drawn line (made-up plan: grids A-C at x = 0, 6, 12; 1-4 at y = 0 ... -24) ----


def _marked(labels, segs, tiny=()):
    from engine.plan_members import measure_marks

    grids = {"num_axis": "y", "num": [(i + 1, -8.0 * i) for i in range(4)], "let": [("ABC"[i], 6.0 * i) for i in range(3)]}
    ctx = {
        "unit_to_m": 1.0,
        "label_boxes": [(x - 0.3, y - 0.2, x + 0.3, y + 0.2, t, dx, dy) for x, y, t, dx, dy in labels],
        "struct_segs": [(*s, math.dist(s[:2], s[2:]), "PDF") for s in segs],
        "tiny_segs": [(*s, math.dist(s[:2], s[2:]), "PDF") for s in tiny],
    }
    return measure_marks(ctx, {"SB1": "UB 203X133X25", "SB2": "UB 457X191X67"}, (-3, -27, 15, 3), lambda x, y: x > 13, grids)


def test_a_line_over_two_bays_with_two_marks_is_two_members():
    got = _marked([(3, 0.4, "SB2", 1, 0), (9, 0.4, "SB2", 1, 0), (14, 0.4, "SB2", 1, 0)], [(0.1, 0, 11.9, 0)])
    assert [(q["len"], q["bay"]) for q in got] == [(6.0, "A-B"), (6.0, "B-C")]  # the third mark is in the table


def test_a_member_that_ends_between_grids_has_its_drawn_length():
    # two separate pieces in one row: each keeps its own length, not the grid bay
    got = _marked([(-0.4, -4, "SB2", 0, 1), (-0.4, -15, "SB2", 0, 1)], [(0, -0.1, 0, -9.0), (0, -9.3, 0, -23.9)])
    assert [(round(q["len"], 2), q["bay"]) for q in got] == [(9.0, ""), (14.7, "")]


def test_the_text_direction_picks_the_member_and_a_leader_finds_the_free_one():
    joists = [(0.1, -2, 5.9, -2), (0.1, -3, 5.9, -3)]
    got = _marked([(3, -1.7, "SB1", 1, 0), (5.6, -1.9, "SB2", 0, 1)], [*joists, (6, -0.1, 6, -7.9)])
    assert [(q["mark"], q["len"]) for q in got] == [("SB1", 6.0), ("SB2", 8.0)]  # SB2 is nearer to the joist end
    got = _marked([(3, 0.4, "SB1", 1, 0), (8, -4.8, "SB1", 1, 0)], [(0.1, 0, 5.9, 0), (9, -2.0, 9, -3.2)])
    assert [q["len"] for q in got] == [6.0, 1.2]
    assert _marked([(3, -12, "SB1", 1, 0)], [(0.1, 0, 5.9, 0)])[0]["len"] is None  # nothing near: said openly


def test_grid_lines_and_their_dashes_are_not_members():
    dashes = [(6.0, -0.5 - 2.0 * k, 6.0, -2.0 - 2.0 * k) for k in range(10)]
    got = _marked([(5.7, -4, "SB2", 0, 1)], [(6.0, 2.0, 6.0, -26.0), *dashes, (6.1, -0.1, 6.1, -7.9)])
    assert got[0]["len"] == 8.0


def test_lines_exported_in_tiny_pieces_are_joined():
    from engine.pdf_contexts import _join_tiny

    line = [(10 + 0.4 * i, 50, 10.4 + 0.4 * i, 50) for i in range(100)]
    letter = [(0, 0, 0.5, 0), (0.5, 0, 0.5, 0.5), (0.5, 0.5, 0, 0.5)]
    (got,) = _join_tiny([*letter, *line, *letter])
    assert [round(v, 1) for v in got[:5]] == [10.0, 50.0, 50.0, 50.0, 40.0]


def test_grid_numbers_leave_out_view_numbers_and_dimensions():
    from engine.grid_geometry import detect_grids
    from engine.plan_members import grid_run

    ctx = _grid_ctx()
    ctx["texts"].insert(0, (-2.2, -30.0, "1"))  # the number of the view, near the row of bubbles
    assert dict(detect_grids(ctx)["num"])[1] == 0.0
    assert grid_run([(1, 0.0), (2, 5.0), (3, 9.0), (44, 30.0), (46, 31.0)]) == [(1, 0.0), (2, 5.0), (3, 9.0)]


def test_a_platform_sheet_is_counted_whatever_its_name(tmp_path):
    from engine.cad_workflow import _framing_schedule, _run_workflow_on_contexts
    from engine.catalog import load_catalog

    records = load_catalog().records
    words = [(3, -1.7, "SB1"), (24, -30, "FRAMING SCHEDULE"), (23, -32, "SB1"), (27, -32, "200x200x6SHS"), (2, -34, "PIPE PLATFORM LAYOUT")]
    ctx = {**_grid_ctx(extra_texts=words, segs=[(0.1, -2, 5.9, -2, 5.8, "PDF")]), "role": "SCHEDULE", "x0": -5, "y0": -40, "x1": 40, "y1": 10, "long_segs": []}
    ctx["label_boxes"] = [(x - 0.2, y - 0.2, x + 0.2, y + 0.2, t, 1.0, 0.0) for x, y, t in ctx["texts"] if len(t) <= 6]
    assert _framing_schedule(ctx, records)[0] == {"SB1": "SHS 200X200X6"}
    res = _run_workflow_on_contexts([ctx], [], records, {}, [], [])
    assert [(r["profile"], r["qty"], r["length_m"]) for r in res["steel_rows"] if "Mark SB1" in r["remarks"]] == [("SHS 200X200X6", 1, 6.0)]


def test_the_order_of_the_lines_does_not_change_a_length():
    # two lines at the same distance from the mark: always the same one is taken
    lines = [(0.5, 0.0, 5.0, 0.0), (0.5, 0.8, 4.0, 0.8)]
    a, b = (_marked([(2.5, 0.4, "SB2", 1, 0)], s) for s in (lines, lines[::-1]))
    assert a[0]["len"] == b[0]["len"]


# ---- sheets printed smaller, grids X1 / Y1, "TABLE OF STEEL SECTIONS", marks like "(UC1/C1)" (made-up sheets) ----


def _xy_ctx(texts=(), segs=(), layout="B1 P1", role="PLAN"):
    """X1-X5 every 7 m (the longer row), Y1-Y3 going down every 9 m; 1 unit = 1 m."""
    bubbles = [(7.0 * i, 3.0, f"X{i + 1}") for i in range(5)] + [(-4.0, -9.0 * j, f"Y{j + 1}") for j in range(3)]
    return {"layout": layout, "display_title": layout, "role": role, "unit_to_m": 1.0, "vw": 60, "vh": 60, "texts": [*bubbles, *texts], "struct_segs": list(segs), "long_segs": list(segs), "tiny_segs": []}


def test_grids_named_x_and_y():
    from engine.grid_geometry import detect_grids

    g = detect_grids(_xy_ctx([(1.0, -5.0, "12"), (2.0, -5.0, "A")]))
    assert g["num"] == [(i + 1, 7.0 * i) for i in range(5)] and g["num_axis"] == "x" and g["prefix"] == "X"
    assert sorted(g["let"]) == [("Y1", 0.0), ("Y2", -9.0), ("Y3", -18.0)]
    # numbered and lettered grids are read as before
    assert "prefix" not in detect_grids(_grid_ctx())


def test_a_sheet_printed_smaller_uses_its_dimensions_not_the_written_scale():
    from engine.pdf_contexts import build_pdf_contexts
    from engine.sheet_scale import PT_MM

    for rot in (0, 90):
        doc = _dimensioned_sheet(141.5 * PT_MM)
        doc[0].insert_text((60, 620), "ROOF FRAMING PLAN   SCALE 1:100", fontsize=9)
        ctxs, _, info = build_pdf_contexts("made up.pdf", (_turned(doc, rot) if rot else doc).tobytes())
        assert abs(ctxs[0]["unit_to_m"] * 1000 / PT_MM - 141.5) < 0.5


def test_table_of_steel_sections_with_two_tables_side_by_side():
    from engine.cad_workflow import _framing_schedule
    from engine.parsers import _clean_cad_text

    records = load_catalog().records
    table = [(20.0, -30.0, "TABLE OF STEEL SECTIONS"), (20.0, -31.0, "MB1"), (23.0, -31.0, "UB 406x178x60"), (27.0, -31.0, "SB1"), (29.0, -31.0, "UB 254x146x31"),
             (20.0, -32.0, "HB1"), (23.0, -32.0, "HSS 200x200x8"), (27.0, -32.0, "SB2"), (29.0, -32.0, "UB 305x165x40")]
    marks, _ = _framing_schedule(_xy_ctx(table), records)
    assert {k: v.upper().replace(" ", "") for k, v in marks.items()} == {"MB1": "UB406X178X60", "SB1": "UB254X146X31", "HB1": "SHS200X200X8", "SB2": "UB305X165X40"}
    assert "SHS" not in _clean_cad_text("HSS 10x10x0.5")  # inches


def test_purlin_codes_with_the_thickness_in_the_number():
    from engine.parsers import _extract_profile_tokens

    records = load_catalog().records
    z = _extract_profile_tokens("Z PURLIN Z25018", records)
    assert z and "250" in z[0][1] and "1.8" in z[0][1]
    assert _extract_profile_tokens("DRAWING C20020", records) == []  # a C code needs the word purlin or girt


def test_steel_marks_beside_concrete_marks_are_counted_once_over_two_floors():
    from engine.cad_workflow import _framing_schedule
    from engine.column_layouts import column_layout_rows

    records = load_catalog().records
    marks = [(7.0 * i + 0.4, -9.0 * j - 0.4, "(UC1/C1)" if j else "(UC1)") for i in range(5) for j in range(3)] + [(10.0, -4.0, "C1"), (12.0, -4.0, "(UC2")]
    ground = _xy_ctx([*marks, (2.0, -30.0, "GROUND FLOOR COLUMN LAYOUT")])
    upper = _xy_ctx([*marks[:15], (2.0, -30.0, "FIRST FLOOR COLUMN LAYOUT")], layout="B1 P2")
    weight = lambda p: lookup_profile(records, p)["unit_wt"]
    rows, notes = column_layout_rows([ground, upper], _framing_schedule, records, weight)
    assert rows == [] and "UC1 x15, UC2 x1" in notes[0] and "NOT IN THE TOTAL" in notes[0]  # never silent
    sizes = {"UC1": "UC 254X254X73", "UC2": "UC 203X203X46"}
    rows, _ = column_layout_rows([ground, upper], _framing_schedule, records, weight, sizes=sizes)
    assert sorted((r["profile"], r["qty"]) for r in rows) == [("UC 203X203X46", 1), ("UC 254X254X73", 15)]


def test_dashed_bracing_is_one_rod_not_many():
    from engine.grid_geometry import count_bracing_diagonals, detect_grids

    def dashed(x1, y1, x2, y2, n=16):
        ln = math.hypot(x2 - x1, y2 - y1)
        at = lambda f: (x1 + (x2 - x1) * f, y1 + (y2 - y1) * f)
        return [(*at((i + 0.01) / n), *at((i + 0.99) / n), 0.98 * ln / n, "PDF") for i in range(n)]

    ctx = _xy_ctx(segs=dashed(0, 0, 7, -9) + dashed(0, -9, 7, 0))
    got = count_bracing_diagonals(ctx, detect_grids(ctx), ctx["struct_segs"])
    assert got["rods"] == 2 and all(abs(v - math.hypot(7, 9)) < 0.1 for v in got["bays"]["GL1-GL2"])
    # two solid rods in one line through two bays stay two rods
    solid = [(7.0 * i, -9.0 * i, 7.0 * i + 7, -9.0 * i - 9, math.hypot(7, 9), "PDF") for i in range(2)]
    assert count_bracing_diagonals(ctx, detect_grids(ctx), solid)["rods"] == 2
