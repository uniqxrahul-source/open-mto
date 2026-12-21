"""Programmatic, brand-neutral clean 693-style Excel MTO exporter (zero company headers or private columns)."""

from __future__ import annotations

import io
from typing import Any

import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from engine.calculator import compute_ab_rows, compute_deck_rows, compute_steel_rows


THIN_SIDE = Side(style="thin", color="CBD5E1")
MED_NAVY = Side(style="medium", color="1E293B")
BORDER_CELL = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
BORDER_TOTAL = Border(left=THIN_SIDE, right=THIN_SIDE, top=MED_NAVY, bottom=MED_NAVY)

FILL_TITLE = PatternFill("solid", fgColor="1E293B")
FILL_HEADER = PatternFill("solid", fgColor="334155")
FILL_ZEBRA = PatternFill("solid", fgColor="F8FAFC")
FILL_SUBTOTAL = PatternFill("solid", fgColor="E2E8F0")
FILL_TOTAL = PatternFill("solid", fgColor="DBEAFE")
FILL_PARAM = PatternFill("solid", fgColor="FFF2CC")

FONT_TITLE = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
FONT_META = Font(name="Calibri", size=10, color="334155")
FONT_HEADER = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
FONT_BODY = Font(name="Calibri", size=10, color="0F172A")
FONT_BOLD = Font(name="Calibri", size=10, bold=True, color="0F172A")


def _surface_area_formula(row_idx: int, row_data: dict[str, Any]) -> Any:
    h = float(row_data.get("H_mm", 0.0) or 0.0)
    w = float(row_data.get("W_mm", 0.0) or 0.0)
    atype = str(row_data.get("atype", "I") or "I")
    if h <= 0.0 and w <= 0.0:
        return round(float(row_data.get("surface_area_sqm", 0.0) or 0.0), 3)
    if atype == "I":
        return f"=((2*H{row_idx})+(4*I{row_idx}))*J{row_idx}/1000"
    if atype == "CIRC":
        return f"=PI()*H{row_idx}*J{row_idx}/1000"
    if atype == "PLATE_FACE":
        return f"=(2*I{row_idx})*J{row_idx}/1000"
    return f"=((2*H{row_idx})+(2*I{row_idx}))*J{row_idx}/1000"


def build_clean_mto_excel(
    raw_steel: list[dict[str, Any]],
    db_records: dict[str, dict[str, Any]],
    raw_deck: list[dict[str, Any]] | None = None,
    raw_ab: list[dict[str, Any]] | None = None,
    project_title: str = "STRUCTURAL STEEL MATERIAL TAKE-OFF",
    drawing_ref: str = "",
    conn_plate_pct: float = 0.0,
) -> bytes:
    """
    Generate a clean, brand-neutral multi-sheet MTO workbook matching 693 estimation depth:
    - Sheet 'MTO': Drawing/Grid Item + Role + Profile + Category + Dimensions + Cut Length
                   + Unit Wt (with live parametric formulas) + Surface Area + Profile/Category summaries
    - Sheet 'Deck & Anchor Bolts': Net decking + Anchor Bolts (when present)
    Strictly omits company header rows and internal columns (`SUB SORT`, `MRF Wt`, `Scrap Sale`).
    """
    steel_res = compute_steel_rows(raw_steel, db_records, conn_plate_pct=conn_plate_pct)
    deck_res = compute_deck_rows(raw_deck or [])
    ab_res = compute_ab_rows(raw_ab or [])

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "MTO"
    ws.views.sheetView[0].showGridLines = True

    total_cols = 17
    clean_title = (project_title or "STRUCTURAL STEEL MATERIAL TAKE-OFF").strip() or "STRUCTURAL STEEL MATERIAL TAKE-OFF"
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_cols)
    c_title = ws["A1"]
    c_title.value = clean_title
    c_title.font = FONT_TITLE
    c_title.fill = FILL_TITLE
    c_title.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    if drawing_ref and drawing_ref.strip():
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=total_cols)
        ws["A2"].value = f"Reference: {drawing_ref.strip()}"
        ws["A2"].font = FONT_META
        ws.row_dimensions[2].height = 18
        header_row = 4
    else:
        header_row = 3

    headers = [
        "Sr. No.",
        "Item / Drawing Layout",
        "Ref / Role",
        "Profile",
        "Category",
        "Grade",
        "Qty (pcs)",
        "Thk / H (mm)",
        "Width (mm)",
        "Length (m)",
        "Total Length (m)",
        "Unit Wt (kg/m)",
        "Piece Wt (kg)",
        "Total Wt (kg)",
        "S. Area (m²)",
        "Total S. Area (m²)",
        "Remarks",
    ]
    ws.row_dimensions[header_row].height = 26
    for col_idx, h_text in enumerate(headers, 1):
        cell = ws.cell(header_row, col_idx, h_text)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
        cell.border = BORDER_CELL
        cell.alignment = Alignment(horizontal="center" if col_idx >= 5 or col_idx == 1 else "left", vertical="center", wrap_text=True)

    start_data_row = header_row + 1
    rows = steel_res["rows"]
    cur_row = start_data_row

    num_fmts = {
        7: "#,##0.##",
        8: "0.##",
        9: "0.##",
        10: "0.000",
        11: "#,##0.000",
        12: "0.000",
        13: "#,##0.00",
        14: "#,##0.00",
        15: "#,##0.00",
        16: "#,##0.00",
    }

    for idx, r in enumerate(rows):
        ws.row_dimensions[cur_row].height = 19
        fill = FILL_ZEBRA if idx % 2 == 1 else PatternFill(fill_type=None)
        uwt_fml = r.get("unit_wt_formula")
        uwt_val = uwt_fml if uwt_fml else r["unit_wt"]
        vals = [
            r["sr_no"],
            r["drawing_ref"],
            r["member_mark"],
            r["profile"],
            r["category"],
            r["grade"],
            r["qty"],
            r["H_mm"],
            r["W_mm"],
            r["length_m"],
            f"=G{cur_row}*J{cur_row}",
            uwt_val,
            f"=L{cur_row}*J{cur_row}",
            f"=M{cur_row}*G{cur_row}",
            _surface_area_formula(cur_row, r),
            f"=O{cur_row}*G{cur_row}",
            r["remarks"],
        ]
        for c_i, val in enumerate(vals, 1):
            cell = ws.cell(cur_row, c_i, val)
            cell.font = FONT_BODY
            cell.border = BORDER_CELL
            if c_i == 12 and uwt_fml:
                cell.fill = FILL_PARAM
                cell.comment = Comment("Calculated from parametric geometry formula", "MTO")
            elif fill.fill_type:
                cell.fill = fill
            if c_i in num_fmts:
                cell.number_format = num_fmts[c_i]
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif c_i in (1, 5, 6):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")
        cur_row += 1

    end_data_row = cur_row - 1

    # 3. Subtotal, Connection Plate Allowance, Grand Total
    if rows:
        sub_row = cur_row
        ws.row_dimensions[sub_row].height = 20
        ws.merge_cells(start_row=sub_row, start_column=1, end_row=sub_row, end_column=6)
        ws.cell(sub_row, 1, "NET STRUCTURAL STEEL SUBTOTAL")
        ws.cell(sub_row, 7, f"=SUM(G{start_data_row}:G{end_data_row})")
        ws.cell(sub_row, 11, f"=SUM(K{start_data_row}:K{end_data_row})")
        ws.cell(sub_row, 14, f"=SUM(N{start_data_row}:N{end_data_row})")
        ws.cell(sub_row, 16, f"=SUM(P{start_data_row}:P{end_data_row})")
        for c_i in range(1, total_cols + 1):
            c = ws.cell(sub_row, c_i)
            c.font = FONT_BOLD
            c.fill = FILL_SUBTOTAL
            c.border = BORDER_CELL
            if c_i == 7:
                c.number_format = "#,##0"
                c.alignment = Alignment(horizontal="right", vertical="center")
            elif c_i in (11, 14, 16):
                c.number_format = "#,##0.000" if c_i == 11 else "#,##0.00"
                c.alignment = Alignment(horizontal="right", vertical="center")
        cur_row += 1

        pct = steel_res["conn_plate_pct"]
        if pct > 0:
            conn_row = cur_row
            ws.row_dimensions[conn_row].height = 19
            ws.merge_cells(start_row=conn_row, start_column=1, end_row=conn_row, end_column=6)
            ws.cell(conn_row, 1, f"Connection Plate Allowance ({pct:g}%)")
            ws.cell(conn_row, 14, f"=N{sub_row}*({pct}/100)")
            for c_i in range(1, total_cols + 1):
                c = ws.cell(conn_row, c_i)
                c.font = FONT_BODY
                c.border = BORDER_CELL
                if c_i == 14:
                    c.number_format = "#,##0.00"
                    c.alignment = Alignment(horizontal="right", vertical="center")
            cur_row += 1
            grand_formula = f"=N{sub_row}+N{conn_row}"
        else:
            grand_formula = f"=N{sub_row}"

        grand_row = cur_row
        ws.row_dimensions[grand_row].height = 22
        ws.merge_cells(start_row=grand_row, start_column=1, end_row=grand_row, end_column=6)
        ws.cell(grand_row, 1, "GRAND TOTAL STEEL WEIGHT (kg / MT)")
        ws.cell(grand_row, 14, grand_formula)
        ws.cell(grand_row, 16, f"=P{sub_row}")
        ws.cell(grand_row, 17, f'=ROUND(N{grand_row}/1000,3)&" MT"')
        for c_i in range(1, total_cols + 1):
            c = ws.cell(grand_row, c_i)
            c.font = FONT_BOLD
            c.fill = FILL_TOTAL
            c.border = BORDER_TOTAL
            if c_i in (14, 16):
                c.number_format = "#,##0.00"
                c.alignment = Alignment(horizontal="right", vertical="center")
            elif c_i == 17:
                c.alignment = Alignment(horizontal="center", vertical="center")
        cur_row += 2

        # 4. Summary by Profile (SUMIF on Col D)
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=8)
        s_title = ws.cell(cur_row, 1, "SUMMARY BY PROFILE")
        s_title.font = FONT_HEADER
        s_title.fill = FILL_TITLE
        s_title.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[cur_row].height = 22
        cur_row += 1

        sum_headers = ["Sr. No.", "Profile", "Category", "Qty (pcs)", "Total Length (m)", "Unit Wt (kg/m)", "Total Wt (kg)", "Total S. Area (m²)"]
        ws.row_dimensions[cur_row].height = 20
        for c_i, h_t in enumerate(sum_headers, 1):
            c = ws.cell(cur_row, c_i, h_t)
            c.font = FONT_HEADER
            c.fill = FILL_HEADER
            c.border = BORDER_CELL
            c.alignment = Alignment(horizontal="center" if c_i not in (2, 3) else "left", vertical="center")
        cur_row += 1

        sum_start = cur_row
        for s_idx, ps in enumerate(steel_res["summary_by_profile"], 1):
            ws.row_dimensions[cur_row].height = 18
            s_vals = [
                s_idx,
                ps["profile"],
                ps.get("category", ""),
                f'=SUMIF($D${start_data_row}:$D${end_data_row},B{cur_row},$G${start_data_row}:$G${end_data_row})',
                f'=SUMIF($D${start_data_row}:$D${end_data_row},B{cur_row},$K${start_data_row}:$K${end_data_row})',
                ps["unit_wt"],
                f'=SUMIF($D${start_data_row}:$D${end_data_row},B{cur_row},$N${start_data_row}:$N${end_data_row})',
                f'=SUMIF($D${start_data_row}:$D${end_data_row},B{cur_row},$P${start_data_row}:$P${end_data_row})',
            ]
            for c_i, sv in enumerate(s_vals, 1):
                c = ws.cell(cur_row, c_i, sv)
                c.font = FONT_BODY
                c.border = BORDER_CELL
                if c_i in (4, 5, 6, 7, 8):
                    c.number_format = "#,##0.000" if c_i in (5, 6) else ("#,##0" if c_i == 4 else "#,##0.00")
                    c.alignment = Alignment(horizontal="right", vertical="center")
                elif c_i == 1:
                    c.alignment = Alignment(horizontal="center", vertical="center")
            cur_row += 1

        sum_end = cur_row - 1
        ws.row_dimensions[cur_row].height = 20
        ws.cell(cur_row, 2, "TOTAL (BY PROFILE)")
        ws.cell(cur_row, 4, f"=SUM(D{sum_start}:D{sum_end})")
        ws.cell(cur_row, 5, f"=SUM(E{sum_start}:E{sum_end})")
        ws.cell(cur_row, 7, f"=SUM(G{sum_start}:G{sum_end})")
        ws.cell(cur_row, 8, f"=SUM(H{sum_start}:H{sum_end})")
        for c_i in range(1, 9):
            c = ws.cell(cur_row, c_i)
            c.font = FONT_BOLD
            c.fill = FILL_TOTAL
            c.border = BORDER_TOTAL
            if c_i in (4, 5, 7, 8):
                c.number_format = "#,##0.000" if c_i == 5 else ("#,##0" if c_i == 4 else "#,##0.00")
                c.alignment = Alignment(horizontal="right", vertical="center")
        cur_row += 2

        # 5. Summary by Category (SUMIF on Col E)
        ws.merge_cells(start_row=cur_row, start_column=1, end_row=cur_row, end_column=6)
        c_title_cat = ws.cell(cur_row, 1, "SUMMARY BY CATEGORY")
        c_title_cat.font = FONT_HEADER
        c_title_cat.fill = FILL_TITLE
        c_title_cat.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[cur_row].height = 22
        cur_row += 1

        cat_headers = ["Sr. No.", "Category", "Qty (pcs)", "Total Wt (kg)", "Weight Share (%)", "Total S. Area (m²)"]
        ws.row_dimensions[cur_row].height = 20
        for c_i, h_t in enumerate(cat_headers, 1):
            c = ws.cell(cur_row, c_i, h_t)
            c.font = FONT_HEADER
            c.fill = FILL_HEADER
            c.border = BORDER_CELL
            c.alignment = Alignment(horizontal="center" if c_i != 2 else "left", vertical="center")
        cur_row += 1

        cat_start = cur_row
        for c_idx, cs in enumerate(steel_res.get("summary_by_category", []), 1):
            ws.row_dimensions[cur_row].height = 18
            c_vals = [
                c_idx,
                cs["category"],
                f'=SUMIF($E${start_data_row}:$E${end_data_row},B{cur_row},$G${start_data_row}:$G${end_data_row})',
                f'=SUMIF($E${start_data_row}:$E${end_data_row},B{cur_row},$N${start_data_row}:$N${end_data_row})',
                f'=IF($N${sub_row}>0,D{cur_row}/$N${sub_row},0)',
                f'=SUMIF($E${start_data_row}:$E${end_data_row},B{cur_row},$P${start_data_row}:$P${end_data_row})',
            ]
            for c_i, cv in enumerate(c_vals, 1):
                c = ws.cell(cur_row, c_i, cv)
                c.font = FONT_BODY
                c.border = BORDER_CELL
                if c_i in (3, 4, 5, 6):
                    c.number_format = "0.0%" if c_i == 5 else ("#,##0" if c_i == 3 else "#,##0.00")
                    c.alignment = Alignment(horizontal="right", vertical="center")
                elif c_i == 1:
                    c.alignment = Alignment(horizontal="center", vertical="center")
            cur_row += 1

        cat_end = cur_row - 1
        ws.row_dimensions[cur_row].height = 20
        ws.cell(cur_row, 2, "TOTAL (BY CATEGORY)")
        ws.cell(cur_row, 3, f"=SUM(C{cat_start}:C{cat_end})")
        ws.cell(cur_row, 4, f"=SUM(D{cat_start}:D{cat_end})")
        ws.cell(cur_row, 5, f"=SUM(E{cat_start}:E{cat_end})")
        ws.cell(cur_row, 6, f"=SUM(F{cat_start}:F{cat_end})")
        for c_i in range(1, 7):
            c = ws.cell(cur_row, c_i)
            c.font = FONT_BOLD
            c.fill = FILL_TOTAL
            c.border = BORDER_TOTAL
            if c_i in (3, 4, 5, 6):
                c.number_format = "0.0%" if c_i == 5 else ("#,##0" if c_i == 3 else "#,##0.00")
                c.alignment = Alignment(horizontal="right", vertical="center")

    col_widths = [7, 28, 18, 22, 13, 8, 9, 11, 10, 10, 14, 13, 13, 15, 12, 15, 38]
    for c_i, width in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(c_i)].width = width
    ws.freeze_panes = f"A{start_data_row}"

    # 6. Clean 'Deck & Anchor Bolts' Tab (when deck or bolt rows exist)
    if deck_res["rows"] or ab_res["rows"]:
        ws_da = wb.create_sheet("Deck & Anchor Bolts")
        ws_da.merge_cells("A1:I1")
        ws_da["A1"] = "METAL DECKING & ANCHOR BOLTS TAKE-OFF"
        ws_da["A1"].font = FONT_TITLE
        ws_da["A1"].fill = FILL_TITLE
        ws_da["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws_da.row_dimensions[1].height = 26

        ws_da["A3"] = "1. COMPOSITE METAL DECKING"
        ws_da["A3"].font = FONT_BOLD
        deck_hdrs = ["Sr. No.", "Drawing / Grid Ref", "Deck Ref / Description", "Thk (mm)", "Rib Factor", "Net Area (sqm)", "Unit Wt (kg/m²)", "Total Wt (kg)", "Remarks"]
        ws_da.row_dimensions[4].height = 22
        for c_i, h_t in enumerate(deck_hdrs, 1):
            c = ws_da.cell(4, c_i, h_t)
            c.font = FONT_HEADER
            c.fill = FILL_HEADER
            c.border = BORDER_CELL
            c.alignment = Alignment(horizontal="center" if c_i >= 4 or c_i == 1 else "left", vertical="center")

        dr = 5
        if deck_res["rows"]:
            d_start = dr
            for d in deck_res["rows"]:
                d_vals = [d["sr_no"], d["drawing_ref"], d["ref"], d["thk_mm"], d["rib_factor"], d["area_sqm"], f"=D{dr}*7.85*E{dr}", f"=G{dr}*F{dr}", d["remarks"]]
                for c_i, dv in enumerate(d_vals, 1):
                    c = ws_da.cell(dr, c_i, dv)
                    c.font = FONT_BODY
                    c.border = BORDER_CELL
                    if c_i in (4, 5, 6, 7, 8):
                        c.number_format = "#,##0.00" if c_i in (6, 8) else "0.000"
                        c.alignment = Alignment(horizontal="right", vertical="center")
                    elif c_i == 1:
                        c.alignment = Alignment(horizontal="center", vertical="center")
                dr += 1
            d_end = dr - 1
            ws_da.cell(dr, 3, "TOTAL METAL DECK").font = FONT_BOLD
            ws_da.cell(dr, 6, f"=SUM(F{d_start}:F{d_end})").number_format = "#,##0.00"
            ws_da.cell(dr, 8, f"=SUM(H{d_start}:H{d_end})").number_format = "#,##0.00"
            for c_i in range(1, 10):
                c = ws_da.cell(dr, c_i)
                c.font = FONT_BOLD
                c.fill = FILL_TOTAL
                c.border = BORDER_TOTAL
            dr += 2
        else:
            ws_da.cell(dr, 2, "No decking rows entered.")
            dr += 2

        ws_da.cell(dr, 1, "2. ANCHOR BOLTS").font = FONT_BOLD
        dr += 1
        ab_hdrs = ["Sr. No.", "Drawing / Grid Ref", "Bolt Ref", "Dia (mm)", "Length (mm)", "Nut/Washer (kg)", "Qty (pcs)", "Unit Wt (kg)", "Total Wt (kg)"]
        ws_da.row_dimensions[dr].height = 22
        for c_i, h_t in enumerate(ab_hdrs, 1):
            c = ws_da.cell(dr, c_i, h_t)
            c.font = FONT_HEADER
            c.fill = FILL_HEADER
            c.border = BORDER_CELL
            c.alignment = Alignment(horizontal="center" if c_i >= 4 or c_i == 1 else "left", vertical="center")
        dr += 1

        if ab_res["rows"]:
            a_start = dr
            for a in ab_res["rows"]:
                a_vals = [
                    a["sr_no"],
                    a["drawing_ref"],
                    a["ref"],
                    a["dia_mm"],
                    a["length_mm"],
                    a["nut_washer_kg"],
                    a["qty"],
                    f"=((D{dr}^2)/162.28)*(E{dr}/1000)+F{dr}",
                    f"=H{dr}*G{dr}",
                ]
                for c_i, av in enumerate(a_vals, 1):
                    c = ws_da.cell(dr, c_i, av)
                    c.font = FONT_BODY
                    c.border = BORDER_CELL
                    if c_i >= 4:
                        c.number_format = "#,##0" if c_i in (4, 5, 7) else ("#,##0.00" if c_i == 9 else "0.000")
                        c.alignment = Alignment(horizontal="right", vertical="center")
                    elif c_i == 1:
                        c.alignment = Alignment(horizontal="center", vertical="center")
                dr += 1
            a_end = dr - 1
            ws_da.cell(dr, 3, "TOTAL ANCHOR BOLTS").font = FONT_BOLD
            ws_da.cell(dr, 7, f"=SUM(G{a_start}:G{a_end})").number_format = "#,##0"
            ws_da.cell(dr, 9, f"=SUM(I{a_start}:I{a_end})").number_format = "#,##0.00"
            for c_i in range(1, 10):
                c = ws_da.cell(dr, c_i)
                c.font = FONT_BOLD
                c.fill = FILL_TOTAL
                c.border = BORDER_TOTAL

        da_widths = [8, 26, 36, 11, 12, 16, 15, 15, 26]
        for c_i, w_val in enumerate(da_widths, 1):
            ws_da.column_dimensions[get_column_letter(c_i)].width = w_val

    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()
