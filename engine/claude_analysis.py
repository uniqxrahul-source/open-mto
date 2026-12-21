"""Claude drawing analysis ("Analyse Drawing" button).

Claude (Opus 5.5) reads the whole drawing set before the take-off and returns a fixed-format
JSON analysis: sheets, frame views with frame counts, every member it can see (profile, qty,
length, basis), notes and open questions. The user reviews / edits it on the website, then
the deterministic take-off engine runs and the two results are compared profile by profile.

Inputs sent to Claude
- PDF pages: one overview image per page + close-up tiles at ~150 dpi (A0 SHX text is
  unreadable when a whole sheet is squeezed into one image), plus the page text the engine
  already has (native PDF text, or OCR lines for SHX pages).
- DXF: per sheet (PaperSpace viewport) title, role and every text with its position in
  metres - exact and far smaller than images of a 50 MB drawing.

Credentials: the Anthropic client reads ANTHROPIC_API_KEY, or the `ant auth login` sign-in on
this machine. They stay on the server; the browser never sees them.
"""

from __future__ import annotations

import base64
import inspect
import io
import json
import os
import re
from typing import Any, Callable

MODEL = "claude-opus-5-5"
# Opus 5.5 list price, USD per million tokens (input / output) - used for the cost shown to the user
PRICE_IN_PER_M = 4.0
PRICE_OUT_PER_M = 20.0

MEMBER_TYPES = [
    "Column", "Portal Column", "Rafter", "Haunch", "Beam", "Portal Beam", "Joist", "Purlin", "Girt",
    "Sag Rod", "Bracing Rod", "Strut", "Tie Beam", "Flange Brace", "Base Plate", "End Plate",
    "Stiffener", "Doubler Plate", "Cleat", "Plate", "Stair Member", "Tread", "Handrail", "Deck", "Other",
]

ANALYSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["project_summary", "sheets", "frame_views", "members", "rules_and_notes", "questions"],
    "properties": {
        "project_summary": {"type": "string"},
        "sheets": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["sheet", "title", "kind", "scale", "summary"],
                "properties": {
                    "sheet": {"type": "string"},
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": ["plan", "roof plan", "anchor plan", "elevation", "frame elevation", "section", "detail", "schedule", "notes", "other"]},
                    "scale": {"type": "string"},
                    "summary": {"type": "string"},
                },
            },
        },
        "frame_views": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "grid_lines", "frame_count", "span_m", "notes"],
                "properties": {
                    "title": {"type": "string"},
                    "grid_lines": {"type": "array", "items": {"type": "string"}},
                    "frame_count": {"type": "integer"},
                    "span_m": {"type": "number"},
                    "notes": {"type": "string"},
                },
            },
        },
        "members": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["member_type", "profile", "qty", "length_m", "location", "basis", "source", "confidence"],
                "properties": {
                    "member_type": {"type": "string", "enum": MEMBER_TYPES},
                    "profile": {"type": "string"},
                    "qty": {"type": "integer"},
                    "length_m": {"type": "number"},
                    "location": {"type": "string"},
                    "basis": {"type": "string"},
                    "source": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                },
            },
        },
        "rules_and_notes": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
}

SYSTEM_PROMPT = """You are a senior steel estimator doing a structural steel material take-off (MTO) for PEB / hot-rolled steel buildings from the attached drawings. Your analysis is reviewed by the estimator and then checked against a separate automatic take-off engine, so be specific and honest about what you can and cannot read.

What to produce (JSON, schema given):
- sheets: every sheet / view you were given, what it shows and its written scale.
- frame_views: every frame / rigid-frame / gable elevation. grid_lines = the grid lines that view covers (e.g. "FRAME @ GRID (3 to 8)" -> ["3","4","5","6","7","8"], frame_count 6). span_m = main span between frame columns if dimensioned, else 0.
- members: the full take-off for the WHOLE building. One entry per group of identical pieces (same member_type, profile and piece length). qty = total pieces in the building (multiply typical views by the frames / bays / sides they represent). length_m = length of ONE piece in metres (plates: the plate length; deck: 0).
- rules_and_notes: drawing notes that change quantities (e.g. "@1470 mm max purlin spacing", "typical both sides", "2 x 20 mm double rod", "if required"), and every assumption you made.
- questions: anything the estimator must confirm (illegible sizes, unclear counts, members shown on one side only).

Measuring rules (the estimator's own, apply them):
1. Count every member bay by bay and grid by grid; never just multiply frames x bays when bays differ. Deduct voids / open bays.
2. Beam into a column FLANGE: deduct half the column depth (h/2) at that end. Beam into a column WEB: keep centre-to-centre. Members sitting ON TOP of other members (purlins on rafters, joists on beams): no deduction, run centre-to-centre over the supports; end bays to the outer face / end of the line.
3. Hollow sections and outer boundaries (deck edges, perimeter): measure to outer faces, not centre lines.
4. Rafters: measure along the slope; split at splices shown on the drawing (e.g. a 12000 dimension).
5. Haunches cut from a section: give the section of the parent member and the haunch length.
6. Leave out all concrete / RCC / rebar / piles. Leave out members marked "if required".
7. Hollow sections that appear only on a side / end wall elevation and on no plan, schedule or frame elevation are left out (estimator's decision) - list them in rules_and_notes instead.
8. Connection plates: count per joint (end plates 1 per member end, stiffeners usually 2 per end, column stiffeners 4 per joint, doublers 1 per column) times the number of such joints in the building.

Profile names - write them exactly in these forms so the engine's section database can read them:
"UB 610x229x140", "UC 203x203x46", "IPE 300", "HE 300 A", "PFC 260x90x35", "SHS 120x120x8", "RHS 200x100x6", "CHS 140x4", "L 50x50x4",
built-up "BU W250/650x14 - F300x25" (web depth start/end x web thk - flange width x flange thk), cold-formed "Z 202x65x20x2.0" / "C 200x75x20x2.0" (depth x flange x lip x thk),
plates "PL 30x200" (thk x width; length in length_m), rods "20mm Dia".
If a size is unreadable, give your best reading, set confidence "low" and add a question.

Be concise in the text fields. Do not invent members you cannot see evidence for; when a quantity is an estimate, say so in basis and use confidence "medium" or "low"."""


# ----------------------------------------------------------------------------------------------
# Input preparation


def _jpeg_b64(pix: Any, quality: int = 82) -> str:
    from PIL import Image

    im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return base64.standard_b64encode(buf.getvalue()).decode("ascii")


def _image_block(b64: str) -> dict[str, Any]:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}


def _pdf_page_blocks(page: Any, label: str, tile_dpi: int, max_edge: int = 2400) -> list[dict[str, Any]]:
    """Overview image + close-up tiles (each <= max_edge px) for one PDF page."""
    import pymupdf as fitz

    w_pt, h_pt = float(page.rect.width), float(page.rect.height)
    blocks: list[dict[str, Any]] = [{"type": "text", "text": f"=== {label}: whole sheet overview ==="}]
    ov_dpi = max(36, int(max_edge / (max(w_pt, h_pt) / 72.0)))
    blocks.append(_image_block(_jpeg_b64(page.get_pixmap(dpi=ov_dpi, alpha=False))))
    tile_pt = max_edge / float(tile_dpi) * 72.0
    nx = max(1, int(-(-w_pt // (tile_pt * 0.92))))
    ny = max(1, int(-(-h_pt // (tile_pt * 0.92))))
    if nx * ny == 1 and ov_dpi >= tile_dpi:
        return blocks
    step_x = (w_pt - tile_pt) / max(1, nx - 1) if nx > 1 else 0.0
    step_y = (h_pt - tile_pt) / max(1, ny - 1) if ny > 1 else 0.0
    for iy in range(ny):
        for ix in range(nx):
            x0, y0 = ix * step_x, iy * step_y
            clip = fitz.Rect(x0, y0, min(w_pt, x0 + tile_pt), min(h_pt, y0 + tile_pt))
            row = "top" if iy == 0 else ("bottom" if iy == ny - 1 else "middle")
            col = "left" if ix == 0 else ("right" if ix == nx - 1 else "centre")
            blocks.append({"type": "text", "text": f"--- {label}: close-up {iy * nx + ix + 1}/{nx * ny} ({row}-{col}) ---"})
            blocks.append(_image_block(_jpeg_b64(page.get_pixmap(dpi=tile_dpi, alpha=False, clip=clip))))
    return blocks


def _page_text(page: Any, use_ocr: bool) -> str:
    txt = (page.get_text("text") or "").strip()
    if len(txt) >= 25 or not use_ocr:
        return txt
    from engine.ocr_fallback import run_page_ocr

    return "\n".join(ln["text"] for ln in run_page_ocr(page))


def _dxf_sheet_blocks(fname: str, fbytes: bytes, max_lines: int = 1500) -> list[dict[str, Any]]:
    from engine.cad_workflow import _build_dxf_contexts

    built = _build_dxf_contexts(fname, fbytes)
    if not built:
        return [{"type": "text", "text": f"=== {fname}: DXF without PaperSpace sheets - no text extracted ==="}]
    ctxs, excluded, _ = built
    out: list[dict[str, Any]] = []
    for c in ctxs:
        u = c["unit_to_m"]
        seen: set[tuple[int, int, str]] = set()
        lines = []
        for x, y, t in sorted(c["texts"], key=lambda k: (-k[1], k[0])):
            key = (round(x * u * 10), round(y * u * 10), t)
            if key in seen or not t.strip():
                continue
            seen.add(key)
            lines.append(f"({x * u:.2f}, {y * u:.2f}) {t.strip()}")
        body = "\n".join(lines[:max_lines]) + (f"\n... {len(lines) - max_lines} more texts" if len(lines) > max_lines else "")
        out.append(
            {
                "type": "text",
                "text": f"=== {fname} / sheet '{c['display_title']}' (detected role: {c['role']}) - all texts as (x m, y m) text ===\n{body}",
            }
        )
    if excluded:
        out.append({"type": "text", "text": f"Sheets the engine excluded as RCC / shoring: {', '.join(excluded)}"})
    return out


def build_inputs(
    files: list[tuple[str, bytes]],
    tile_dpi: int = 150,
    max_images: int = 60,
    use_ocr: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Content blocks for the Claude request + a small report of what was sent."""
    import pymupdf as fitz

    blocks: list[dict[str, Any]] = []
    report: dict[str, Any] = {"files": [], "images": 0}
    pdf_pages = []
    for fname, fbytes in files:
        if fname.lower().endswith(".pdf"):
            doc = fitz.open(stream=fbytes, filetype="pdf")
            pdf_pages.extend((fname, doc, i) for i in range(len(doc)))
    # Lower tile resolution when a big set would exceed the image budget
    dpi = tile_dpi
    while pdf_pages and dpi > 90:
        est = 0
        for _, doc, i in pdf_pages:
            pg = doc[i]
            tile_pt = 2400 / float(dpi) * 72.0
            est += 1 + max(1, int(-(-pg.rect.width // (tile_pt * 0.92)))) * max(1, int(-(-pg.rect.height // (tile_pt * 0.92))))
        if est <= max_images:
            break
        dpi -= 15
    report["tile_dpi"] = dpi

    for fname, fbytes in files:
        lower = fname.lower()
        if lower.endswith(".dxf"):
            sheet_blocks = _dxf_sheet_blocks(fname, fbytes)
            blocks.extend(sheet_blocks)
            report["files"].append({"file": fname, "type": "DXF", "sheets": len(sheet_blocks)})
    for fname, doc, i in pdf_pages:
        page = doc[i]
        label = f"{os.path.basename(fname)} page {i + 1}"
        img_blocks = _pdf_page_blocks(page, label, dpi)
        blocks.extend(img_blocks)
        report["images"] += sum(1 for b in img_blocks if b["type"] == "image")
        txt = _page_text(page, use_ocr)
        if txt:
            blocks.append({"type": "text", "text": f"--- {label}: text read from the page (may contain OCR errors) ---\n{txt[:20000]}"})
    report["files"].extend({"file": f, "type": "PDF"} for f in sorted({p[0] for p in pdf_pages}))
    return blocks, report


# ----------------------------------------------------------------------------------------------
# Claude call


def _make_client() -> Any:
    import anthropic

    return anthropic.Anthropic()


def _supports(fn: Any, name: str) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def analyse_drawings(
    files: list[tuple[str, bytes]],
    client: Any = None,
    model: str = MODEL,
    effort: str = "high",
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run the Claude analysis. Returns {"analysis": {...}, "usage": {...}, "inputs": {...}}."""
    say = progress or (lambda _m: None)
    say("Preparing drawing images and text for Claude...")
    blocks, report = build_inputs(files)
    blocks.append(
        {
            "type": "text",
            "text": "Analyse this drawing set and return the full structural steel take-off as specified. "
            "Use the close-up images for small text; the extracted text helps but may contain OCR errors.",
        }
    )
    client = client or _make_client()
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": 64000,
        "system": SYSTEM_PROMPT,
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": ANALYSIS_SCHEMA}},
        "messages": [{"role": "user", "content": blocks}],
    }
    say(f"Claude is reading {report['images']} image(s) and the sheet text...")
    # Server-side fallback model if the request is declined (needs a recent SDK)
    beta_stream = getattr(getattr(client, "beta", None), "messages", None)
    use_beta = beta_stream is not None and _supports(beta_stream.stream, "fallbacks")
    if use_beta:
        with beta_stream.stream(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params) as stream:
            message = stream.get_final_message()
    else:
        with client.messages.stream(**params) as stream:
            message = stream.get_final_message()

    if message.stop_reason == "refusal":
        cat = getattr(getattr(message, "stop_details", None), "category", None)
        raise RuntimeError(f"Claude declined to analyse these drawings (category: {cat}).")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("Claude's answer was cut off at the output limit - try fewer sheets per run.")
    text = next((b.text for b in message.content if getattr(b, "type", "") == "text"), "")
    try:
        analysis = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Claude returned an unreadable answer: {exc}") from exc
    analysis = validate_analysis(analysis)

    u = message.usage
    in_tok = int(getattr(u, "input_tokens", 0) or 0) + int(getattr(u, "cache_creation_input_tokens", 0) or 0) + int(getattr(u, "cache_read_input_tokens", 0) or 0)
    out_tok = int(getattr(u, "output_tokens", 0) or 0)
    usage = {
        "model": getattr(message, "model", model),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "est_cost_usd": round(in_tok * PRICE_IN_PER_M / 1e6 + out_tok * PRICE_OUT_PER_M / 1e6, 3),
    }
    say("Claude analysis done.")
    return {"analysis": analysis, "usage": usage, "inputs": report}


def validate_analysis(a: Any) -> dict[str, Any]:
    """Defensive clean-up of the analysis (also used for user-edited copies sent back)."""
    if not isinstance(a, dict):
        raise RuntimeError("Analysis is not a JSON object.")
    out: dict[str, Any] = {
        "project_summary": str(a.get("project_summary", "")),
        "sheets": [],
        "frame_views": [],
        "members": [],
        "rules_and_notes": [str(x) for x in a.get("rules_and_notes", []) or []],
        "questions": [str(x) for x in a.get("questions", []) or []],
    }
    for s in a.get("sheets", []) or []:
        if isinstance(s, dict):
            out["sheets"].append({k: str(s.get(k, "")) for k in ("sheet", "title", "kind", "scale", "summary")})
    for f in a.get("frame_views", []) or []:
        if isinstance(f, dict):
            out["frame_views"].append(
                {
                    "title": str(f.get("title", "")),
                    "grid_lines": [str(g) for g in f.get("grid_lines", []) or []],
                    "frame_count": max(0, int(_num(f.get("frame_count"), 0))),
                    "span_m": max(0.0, _num(f.get("span_m"), 0.0)),
                    "notes": str(f.get("notes", "")),
                }
            )
    for m in a.get("members", []) or []:
        if not isinstance(m, dict) or not str(m.get("profile", "")).strip():
            continue
        qty = int(_num(m.get("qty"), 0))
        if qty <= 0:
            continue
        out["members"].append(
            {
                "member_type": str(m.get("member_type", "Other")),
                "profile": str(m.get("profile", "")).strip(),
                "qty": qty,
                "length_m": max(0.0, _num(m.get("length_m"), 0.0)),
                "location": str(m.get("location", "")),
                "basis": str(m.get("basis", "")),
                "source": str(m.get("source", "")),
                "confidence": str(m.get("confidence", "medium")) if str(m.get("confidence")) in ("high", "medium", "low") else "medium",
                "include": bool(m.get("include", True)),
            }
        )
    return out


def _num(v: Any, default: float) -> float:
    try:
        f = float(v)
        return f if f == f else default
    except (TypeError, ValueError):
        return default


# ----------------------------------------------------------------------------------------------
# Using the analysis in the take-off


def _profile_key(prof: str, db_records: dict[str, dict[str, Any]]) -> tuple[str, float]:
    from engine.catalog import lookup_profile

    rec = lookup_profile(db_records, prof)
    name = (rec.get("profile") or prof).upper()
    return re.sub(r"\s+", "", name), float(rec.get("unit_wt", 0) or 0)


def compare_with_engine(
    steel_rows: list[dict[str, Any]],
    analysis: dict[str, Any],
    db_records: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Per-profile comparison: engine qty / kg vs Claude qty / kg (same section database)."""
    from engine.catalog import lookup_profile

    agg: dict[str, dict[str, Any]] = {}

    def _slot(key: str, label: str) -> dict[str, Any]:
        return agg.setdefault(key, {"profile": label, "engine_qty": 0, "engine_kg": 0.0, "claude_qty": 0, "claude_kg": 0.0, "unit_wt": 0.0})

    for r in steel_rows:
        k, uw = _profile_key(r["profile"], db_records)
        s = _slot(k, lookup_profile(db_records, r["profile"]).get("profile") or r["profile"])
        s["engine_qty"] += int(r.get("qty", 0) or 0)
        s["engine_kg"] += uw * float(r.get("qty", 0) or 0) * float(r.get("length_m", 0) or 0)
        s["unit_wt"] = uw
    for m in analysis.get("members", []):
        if not m.get("include", True):
            continue
        k, uw = _profile_key(m["profile"], db_records)
        s = _slot(k, lookup_profile(db_records, m["profile"]).get("profile") or m["profile"])
        s["claude_qty"] += int(m["qty"])
        s["claude_kg"] += uw * m["qty"] * m["length_m"]
        s["unit_wt"] = s["unit_wt"] or uw
    out = []
    for s in agg.values():
        e, c = s["engine_kg"], s["claude_kg"]
        if s["unit_wt"] <= 0:
            status = "section not in database"
        elif c == 0:
            status = "engine only"
        elif e == 0:
            status = "Claude only"
        else:
            ratio = e / c
            status = "agree" if 0.9 <= ratio <= 1.1 else ("close" if 0.75 <= ratio <= 1.33 else "differ")
        out.append({**s, "engine_kg": round(e, 1), "claude_kg": round(c, 1), "diff_kg": round(e - c, 1), "status": status})
    return sorted(out, key=lambda r: -max(r["engine_kg"], r["claude_kg"]))


def claude_gap_rows(
    steel_rows: list[dict[str, Any]],
    analysis: dict[str, Any],
    db_records: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """MTO rows for sections Claude found but the engine did not (tie beams, flange braces,
    girts, plates...). Only sections with a database weight; each row says it came from Claude."""
    engine_keys = {_profile_key(r["profile"], db_records)[0] for r in steel_rows}
    rows = []
    for m in analysis.get("members", []):
        if not m.get("include", True) or m["length_m"] <= 0:
            continue
        k, uw = _profile_key(m["profile"], db_records)
        if uw <= 0 or k in engine_keys:
            continue
        rows.append(
            {
                "drawing_ref": m.get("source") or "Claude analysis",
                "member_mark": m["member_type"],
                "profile": m["profile"],
                "grade": "S355",
                "qty": m["qty"],
                "length_m": round(m["length_m"], 3),
                "remarks": f"From Claude analysis ({m['confidence']} confidence) - engine found none: {m['basis'][:160]}",
            }
        )
    return rows
