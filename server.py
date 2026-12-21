"""Starlette HTTP/JSON API & HTML/JS web server for Steel MTO V2."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
import uvicorn

from engine.calculator import compute_ab_rows, compute_deck_rows, compute_steel_rows
from engine.catalog import load_catalog, lookup_profile
from engine.excel_exporter import build_clean_mto_excel
from engine.geometry import (
    CONNECTION_RULES,
    compute_end_deduction_mm,
    compute_net_cut_length_m,
    compute_net_deck_area,
    expand_bay_by_bay_members,
)
from engine.parsers import inspect_dxf_bytes, inspect_pdf_bytes, run_auto_takeoff
from engine.validator import run_mto_verification_loop, verify_exported_workbook_sanitized


ROOT_DIR = Path(__file__).resolve().parent
WEB_DIR = ROOT_DIR / "web"

CATALOG = load_catalog()


async def api_health(_request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "profile_count": len(CATALOG.profile_choices),
            "connection_rules": CONNECTION_RULES,
        }
    )


async def api_profiles(request: Request) -> JSONResponse:
    q = (request.query_params.get("q") or "").strip().upper()
    choices = CATALOG.profile_choices
    if q:
        matches = [p for p in choices if q in p.upper()][:60]
    else:
        matches = choices[:100]
    exact_info = None
    if q:
        rec = lookup_profile(CATALOG.records, q)
        if rec:
            exact_info = {
                "profile": rec.get("profile"),
                "H_mm": rec.get("H_mm", 0.0),
                "W_mm": rec.get("W_mm", 0.0),
                "unit_wt": rec.get("unit_wt", 0.0),
                "source": rec.get("source", "Parametric"),
            }
    return JSONResponse({"matches": matches, "lookup": exact_info})


async def api_cut_length(request: Request) -> JSONResponse:
    body: dict[str, Any] = await request.json()
    c2c_m = float(body.get("c2c_length_m", 0.0) or 0.0)
    sup1 = lookup_profile(CATALOG.records, str(body.get("support1_profile", "") or ""))
    sup2 = lookup_profile(CATALOG.records, str(body.get("support2_profile", "") or ""))
    r1 = str(body.get("end1_rule", "CENTERLINE"))
    r2 = str(body.get("end2_rule", "CENTERLINE"))
    gap = float(body.get("extra_clearance_mm", 0.0) or 0.0)

    d1 = compute_end_deduction_mm(sup1, r1, gap)
    d2 = compute_end_deduction_mm(sup2, r2, gap)
    net_m = compute_net_cut_length_m(c2c_m, d1, d2)
    return JSONResponse(
        {
            "c2c_length_m": round(c2c_m, 4),
            "end1_deduct_mm": d1,
            "end2_deduct_mm": d2,
            "net_length_m": net_m,
            "support1_dims": {"H_mm": sup1.get("H_mm", 0.0), "W_mm": sup1.get("W_mm", 0.0)} if sup1 else None,
            "support2_dims": {"H_mm": sup2.get("H_mm", 0.0), "W_mm": sup2.get("W_mm", 0.0)} if sup2 else None,
        }
    )


async def api_expand_grid(request: Request) -> JSONResponse:
    body: dict[str, Any] = await request.json()
    sup1 = lookup_profile(CATALOG.records, str(body.get("support1_profile", "") or ""))
    sup2 = lookup_profile(CATALOG.records, str(body.get("support2_profile", "") or ""))
    void_pairs = {(str(v[0]), str(v[1])) for v in (body.get("void_cells") or []) if len(v) == 2}

    rows = expand_bay_by_bay_members(
        drawing_ref=str(body.get("drawing_ref", "FRAMING") or "FRAMING"),
        member_role=str(body.get("member_role", "Beam") or "Beam"),
        profile=str(body.get("profile", "") or ""),
        grade=str(body.get("grade", "S355") or "S355"),
        grid_lines=[str(x) for x in (body.get("grid_lines") or [])],
        bay_labels=[str(b) for b in (body.get("bay_labels") or [])],
        bay_spans_m=[float(s) for s in (body.get("bay_spans_m") or [])],
        void_cells=void_pairs,
        support_profile_end1=sup1 or None,
        support_profile_end2=sup2 or None,
        end1_rule=str(body.get("end1_rule", "CENTERLINE")),
        end2_rule=str(body.get("end2_rule", "CENTERLINE")),
        extra_clearance_mm=float(body.get("extra_clearance_mm", 0.0) or 0.0),
        slope_factor=float(body.get("slope_factor", 1.0) or 1.0),
        group_by_grid_line=bool(body.get("group_by_grid_line", True)),
    )
    return JSONResponse({"rows": rows})


async def api_deck_area(request: Request) -> JSONResponse:
    body: dict[str, Any] = await request.json()
    res = compute_net_deck_area(
        gross_length_m=float(body.get("gross_length_m", 0.0) or 0.0),
        gross_width_m=float(body.get("gross_width_m", 0.0) or 0.0),
        openings=body.get("openings") or [],
    )
    return JSONResponse(res)


async def api_validate_and_compute(request: Request) -> JSONResponse:
    body: dict[str, Any] = await request.json()
    steel_res = compute_steel_rows(
        body.get("steel_rows") or [],
        CATALOG.records,
        conn_plate_pct=float(body.get("conn_plate_pct", 0.0) or 0.0),
    )
    deck_res = compute_deck_rows(body.get("deck_rows") or [])
    ab_res = compute_ab_rows(body.get("ab_rows") or [])
    v_report = run_mto_verification_loop(steel_res, deck_res, body.get("steel_rows") or [])
    return JSONResponse(
        {
            "steel": steel_res,
            "deck": deck_res,
            "ab": ab_res,
            "validation": v_report.to_dict(),
        }
    )


async def api_export_excel(request: Request) -> Response:
    body: dict[str, Any] = await request.json()
    steel_rows = body.get("steel_rows") or []
    deck_rows = body.get("deck_rows") or []
    ab_rows = body.get("ab_rows") or []
    conn_pct = float(body.get("conn_plate_pct", 0.0) or 0.0)
    proj_title = str(body.get("project_title", "STRUCTURAL STEEL MATERIAL TAKE-OFF") or "STRUCTURAL STEEL MATERIAL TAKE-OFF")
    dwg_ref = str(body.get("drawing_ref", "") or "")

    steel_res = compute_steel_rows(steel_rows, CATALOG.records, conn_plate_pct=conn_pct)
    deck_res = compute_deck_rows(deck_rows)
    v_report = run_mto_verification_loop(steel_res, deck_res, steel_rows)
    if not v_report.passed and not body.get("force_export", False):
        return JSONResponse({"error": "Verification failed", "validation": v_report.to_dict()}, status_code=400)

    xlsx_bytes = build_clean_mto_excel(
        raw_steel=steel_rows,
        db_records=CATALOG.records,
        raw_deck=deck_rows,
        raw_ab=ab_rows,
        project_title=proj_title,
        drawing_ref=dwg_ref,
        conn_plate_pct=conn_pct,
    )
    sanitize_check = verify_exported_workbook_sanitized(xlsx_bytes)
    if not sanitize_check.passed:
        return JSONResponse({"error": "Workbook sanitization check failed", "validation": sanitize_check.to_dict()}, status_code=500)

    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="Clean_Steel_MTO.xlsx"'},
    )


async def api_inspect_drawing(request: Request) -> JSONResponse:
    form = await request.form()
    up = form.get("file")
    if not up:
        return JSONResponse({"error": "No file uploaded"}, status_code=400)
    fname = getattr(up, "filename", "drawing")
    fbytes = await up.read()
    lower = fname.lower()
    if lower.endswith(".dxf"):
        return JSONResponse(inspect_dxf_bytes(fbytes, fname, CATALOG.records))
    if lower.endswith(".pdf"):
        return JSONResponse(inspect_pdf_bytes(fbytes, fname, CATALOG.records))
    return JSONResponse({"error": "Please upload a .dxf or .pdf file."}, status_code=400)


MAX_FILE_BYTES = 500 * 1024 * 1024  # per drawing file


async def _load_uploads(uploads: list[Any]) -> tuple[list[tuple[str, bytes]], JSONResponse | None]:
    """Read uploaded .pdf / .dxf files (and .zip files of them)."""
    loaded: list[tuple[str, bytes]] = []
    for up in uploads:
        fname = getattr(up, "filename", "drawing")
        lower = fname.lower()
        if lower.endswith(".zip"):
            import io as _io
            import zipfile as _zip

            try:
                with _zip.ZipFile(_io.BytesIO(await up.read())) as zf:
                    for info in zf.infolist():
                        inner = info.filename.replace("\\", "/").split("/")[-1]
                        if info.is_dir() or not inner.lower().endswith((".pdf", ".dxf")):
                            continue
                        if info.file_size > MAX_FILE_BYTES:
                            return [], JSONResponse({"error": f"'{inner}' inside '{fname}' is over {MAX_FILE_BYTES // 1048576} MB."}, status_code=413)
                        loaded.append((inner, zf.read(info)))
            except _zip.BadZipFile:
                return [], JSONResponse({"error": f"'{fname}' is not a valid .zip file."}, status_code=400)
            continue
        if not (lower.endswith(".pdf") or lower.endswith(".dxf")):
            return [], JSONResponse({"error": f"Unsupported file '{fname}'. Upload .pdf, .dxf or .zip files only."}, status_code=400)
        data = await up.read()
        if len(data) > MAX_FILE_BYTES:
            return [], JSONResponse({"error": f"'{fname}' is over {MAX_FILE_BYTES // 1048576} MB."}, status_code=413)
        loaded.append((fname, data))
    if not loaded:
        return [], JSONResponse({"error": "No .pdf or .dxf drawings found in the upload."}, status_code=400)

    return loaded, None


async def api_auto_takeoff(request: Request) -> JSONResponse:
    # Uploaded files spool to disk; max_part_size only limits the small text fields
    form = await request.form(max_files=200, max_part_size=8 * 1024 * 1024)
    uploads = form.getlist("files")
    if not uploads:
        single = form.get("file")
        if single:
            uploads = [single]
    if not uploads:
        return JSONResponse({"error": "Drop or select at least one .pdf or .dxf drawing."}, status_code=400)

    loaded, err = await _load_uploads(uploads)
    if err is not None:
        return err

    conn_pct = float(form.get("conn_plate_pct") or 0.0)
    assump_raw = form.get("assumptions")
    assumptions: dict[str, Any] | None = None
    if assump_raw:
        import json as _json

        try:
            assumptions = _json.loads(str(assump_raw))
        except Exception:
            assumptions = None

    extracted = run_auto_takeoff(loaded, CATALOG.records, assumptions=assumptions)
    steel_rows = extracted.get("steel_rows") or []

    # Reviewed Claude analysis (from the "Analyse Drawing" step): compare, optionally fill gaps
    claude_compare: list[dict[str, Any]] = []
    analysis_raw = form.get("claude_analysis")
    if analysis_raw:
        import json as _json

        from engine.claude_analysis import claude_gap_rows, compare_with_engine, validate_analysis

        try:
            analysis = validate_analysis(_json.loads(str(analysis_raw)))
        except Exception as exc:
            return JSONResponse({"error": f"Claude analysis could not be read: {exc}"}, status_code=400)
        if str(form.get("fill_from_claude") or "") == "1":
            gap = claude_gap_rows(steel_rows, analysis, CATALOG.records)
            if gap:
                steel_rows = steel_rows + gap
                extracted.setdefault("notes", []).append(
                    f"Added {len(gap)} row(s) for sections Claude found but the engine did not - marked 'From Claude analysis', check them."
                )
        claude_compare = compare_with_engine(steel_rows, analysis, CATALOG.records)
        extracted["steel_rows"] = steel_rows
    deck_rows = extracted.get("deck_rows") or []
    ab_rows = extracted.get("ab_rows") or []

    steel_res = compute_steel_rows(steel_rows, CATALOG.records, conn_plate_pct=conn_pct)
    deck_res = compute_deck_rows(deck_rows)
    ab_res = compute_ab_rows(ab_rows)
    v_report = run_mto_verification_loop(steel_res, deck_res, steel_rows)
    return JSONResponse(
        {
            "steel_rows": steel_rows,
            "deck_rows": deck_rows,
            "ab_rows": ab_rows,
            "workflow_steps": extracted.get("workflow_steps", []),
            "discrepancies": extracted.get("discrepancies", []),
            "assumptions": extracted.get("assumptions", {}),
            "file_reports": extracted["file_reports"],
            "notes": extracted["notes"],
            "steel": steel_res,
            "deck": deck_res,
            "ab": ab_res,
            "validation": v_report.to_dict(),
            "claude_compare": claude_compare,
        }
    )


# ---- Claude "Analyse Drawing" jobs (run in a background thread; the page polls for progress) ----
import threading as _threading
import uuid as _uuid

_ANALYSIS_JOBS: dict[str, dict[str, Any]] = {}


def _run_analysis_job(job_id: str, files: list[tuple[str, bytes]], effort: str) -> None:
    from engine.claude_analysis import analyse_drawings

    job = _ANALYSIS_JOBS[job_id]

    def _progress(msg: str) -> None:
        job["progress"] = msg

    try:
        job["result"] = analyse_drawings(files, effort=effort, progress=_progress)
        job["status"] = "done"
    except Exception as exc:  # shown to the user on the page
        name = type(exc).__name__
        msg = str(exc)
        low = (name + " " + msg).lower()
        if "authentication" in low or "api_key" in low or "credentials" in low or "auth_token" in low:
            msg = (
                "Claude is not connected on this PC. Sign in with 'ant auth login' (or set ANTHROPIC_API_KEY), "
                "then restart the website. Details: " + msg[:200]
            )
        job["status"] = "error"
        job["error"] = f"{name}: {msg}"[:700]


async def api_analyse_drawing(request: Request) -> JSONResponse:
    form = await request.form(max_files=200, max_part_size=8 * 1024 * 1024)
    uploads = form.getlist("files")
    if not uploads:
        return JSONResponse({"error": "Drop or select at least one .pdf or .dxf drawing."}, status_code=400)
    loaded, err = await _load_uploads(uploads)
    if err is not None:
        return err
    effort = str(form.get("effort") or "high")
    if effort not in ("low", "medium", "high", "xhigh", "max"):
        effort = "high"
    job_id = _uuid.uuid4().hex[:12]
    _ANALYSIS_JOBS[job_id] = {"status": "running", "progress": "Starting...", "result": None, "error": None}
    _threading.Thread(target=_run_analysis_job, args=(job_id, loaded, effort), daemon=True).start()
    return JSONResponse({"job_id": job_id})


async def api_analyse_status(request: Request) -> JSONResponse:
    job = _ANALYSIS_JOBS.get(request.path_params["job_id"])
    if not job:
        return JSONResponse({"error": "Unknown analysis job."}, status_code=404)
    return JSONResponse({k: job[k] for k in ("status", "progress", "result", "error")})


async def index_page(_request: Request) -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


app = Starlette(
    routes=[
        Route("/", index_page),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/profiles", api_profiles, methods=["GET"]),
        Route("/api/cut-length", api_cut_length, methods=["POST"]),
        Route("/api/expand-grid", api_expand_grid, methods=["POST"]),
        Route("/api/deck-area", api_deck_area, methods=["POST"]),
        Route("/api/validate", api_validate_and_compute, methods=["POST"]),
        Route("/api/export-excel", api_export_excel, methods=["POST"]),
        Route("/api/inspect-drawing", api_inspect_drawing, methods=["POST"]),
        Route("/api/auto-takeoff", api_auto_takeoff, methods=["POST"]),
        Route("/api/analyse-drawing", api_analyse_drawing, methods=["POST"]),
        Route("/api/analyse-drawing/{job_id}", api_analyse_status, methods=["GET"]),
        Mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static"),
    ]
)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8502")))
