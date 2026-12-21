"""Windows OCR fallback for AutoCAD SHX-stroked and scanned PDF pages."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Any

from PIL import Image


_OCR_PS_SCRIPT = r"""
param([string]$ConfigJson, [string]$OutJson)
$cfg = Get-Content -LiteralPath $ConfigJson -Raw | ConvertFrom-Json
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $eng) { [System.IO.File]::WriteAllText($OutJson, "[]", [System.Text.Encoding]::UTF8); exit 0 }
$out = New-Object System.Collections.Generic.List[object]
foreach ($item in $cfg) {
    $sf = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($item.path)) ([Windows.Storage.StorageFile])
    $st = Await ($sf.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($st)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $sb = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($eng.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])
        $linesOut = New-Object System.Collections.Generic.List[object]
        $lineIdx = 0
        foreach ($ln in $res.Lines) {
            $wordsOut = New-Object System.Collections.Generic.List[object]
            foreach ($w in $ln.Words) {
                $r = $w.BoundingRect
                $wordsOut.Add(@{ t = $w.Text; x = [math]::Round($r.X, 1); y = [math]::Round($r.Y, 1); w = [math]::Round($r.Width, 1); h = [math]::Round($r.Height, 1) })
            }
            $linesOut.Add(@{ idx = $lineIdx; text = $ln.Text; words = $wordsOut })
            $lineIdx++
        }
        $out.Add(@{ path = $item.path; ox = $item.ox; oy = $item.oy; lines = $linesOut })
    } finally {
        $st.Dispose()
    }
}
$json = ConvertTo-Json -InputObject $out -Depth 6 -Compress
[System.IO.File]::WriteAllText($OutJson, $json, [System.Text.Encoding]::UTF8)
"""


def normalize_ocr_steel_text(text: str) -> str:
    if not text:
        return ""
    out = text
    out = re.sub(r"(?<=\d)(?=(?:THK|MM)\b)", " ", out, flags=re.IGNORECASE)
    out = re.sub(r"\bI[J]?C\s*(\d{2,3}\s*[xX×*]\s*[\d ]{2,3})", r"UC \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\b(?:I-?J?B|1-?JB|BUB)\s*(\d{2,3}\s*[xX×*]\s*[\d ]{2,3})", r"UB \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bIJPN\s*(\d{2,3})", r"UPN \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\b1PE\s*(\d{2,3})", r"IPE \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bFLG\s*(\d)\s*[0oO]{0,2}\s*[xX×*]\s*(\d{1,2})\b", lambda m: f"FLG {m.group(1)}00x{m.group(2)}", out, flags=re.IGNORECASE)
    out = re.sub(r"([xX×*]\s*\d)\s+(\d\s*[xX×*]\s*\d)", r"\1\2", out)
    return out


_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ROT_KEEP_RE = re.compile(r"\d{2,4}\s*[xX×*]\s*\d|^\d{3,5}$|\b(?:UB|UC|IPE|HE[ABM]?|SHS|RHS|CHS|PFC|UPN|PL|Z|C)\s*\d", re.I)


def _parse_ocr_json(raw_out: str) -> list[dict[str, Any]]:
    """Parse the OCR JSON leniently: Windows OCR can return raw control characters inside
    word text, which made strict json.loads fail and silently blinded whole SHX pages."""
    raw_out = (raw_out or "").lstrip("\ufeff").strip()
    if not raw_out:
        return []
    try:
        tiles = json.loads(raw_out, strict=False)
    except json.JSONDecodeError:
        try:
            tiles = json.loads(_CTRL_CHARS_RE.sub(" ", raw_out), strict=False)
        except json.JSONDecodeError:
            return []
    if isinstance(tiles, dict):
        tiles = [tiles]
    return [t for t in tiles if isinstance(t, dict)]


def _map_back(rot: int, tw: float, th: float, x: float, y: float) -> tuple[float, float]:
    """Map a point in a rotated tile back to the unrotated tile (tw x th = unrotated size)."""
    if rot == 90:  # PIL ROTATE_90 (counter-clockwise): (x, y) -> (y, tw - x)
        return tw - y, x
    if rot == 270:  # PIL ROTATE_270 (clockwise): (x, y) -> (th - y, x)
        return y, th - x
    return x, y


def run_page_ocr(
    page: Any,
    dpi: int = 300,
    tile_px: int = 2400,
    rotations: tuple[int, ...] = (0, 90, 270),
    timeout_s: int = 240,
) -> list[dict[str, Any]]:
    """
    Tiled, multi-orientation Windows OCR of one PDF page.
    Returns de-duplicated text lines in PDF point coordinates:
    {"text", "x0", "y0", "x1", "y1", "rot", "words": [(x0, y0, x1, y1, text), ...]}.
    Rotated passes (90 / 270) read vertical CAD labels that a single upright pass misses;
    they keep only lines that look like steel callouts or dimensions, so upside-down
    garbage from horizontal text is not added.
    """
    if sys.platform != "win32":
        return []

    try:
        cache_key = (hashlib.sha1(page.read_contents()).hexdigest(), round(page.rect.width), round(page.rect.height), dpi, tile_px, tuple(rotations))
    except Exception:
        cache_key = None
    if cache_key is not None and cache_key in _OCR_CACHE:
        return [dict(ln) for ln in _OCR_CACHE[cache_key]]
    lines_out = _run_page_ocr_uncached(page, dpi, tile_px, rotations, timeout_s)
    # Titles pass: large bold / underlined view titles ("FRAME @ GRID (3 to 8)") are often
    # missed at 300 dpi but read cleanly at ~100 dpi. Keep only longer worded lines from it.
    if dpi > 150:
        try:
            coarse = _run_page_ocr_uncached(page, 100, tile_px, (0,), timeout_s)
        except Exception:
            coarse = []
        for ln in coarse:
            txt = ln["text"]
            if len(txt) < 8 or sum(ch.isalpha() for ch in txt) < 4:
                continue
            key = re.sub(r"[^A-Z0-9]", "", txt.upper())
            cx, cy = (ln["x0"] + ln["x1"]) / 2.0, (ln["y0"] + ln["y1"]) / 2.0
            dup = False
            for k in lines_out:
                if k["x0"] - 4 <= cx <= k["x1"] + 4 and k["y0"] - 4 <= cy <= k["y1"] + 4:
                    kk = re.sub(r"[^A-Z0-9]", "", k["text"].upper())
                    if key == kk or key in kk:
                        dup = True
                        break
                    if kk in key and len(kk) >= 4:
                        k.update(ln)  # the coarse read is the fuller one
                        dup = True
                        break
            if not dup:
                lines_out.append(ln)
    if cache_key is not None and lines_out:
        if len(_OCR_CACHE) >= 64:
            _OCR_CACHE.pop(next(iter(_OCR_CACHE)))
        _OCR_CACHE[cache_key] = lines_out
    return [dict(ln) for ln in lines_out]


_OCR_CACHE: dict[tuple[Any, ...], list[dict[str, Any]]] = {}


def ocr_region(page: Any, rect: tuple[float, float, float, float], dpi: int = 500, timeout_s: int = 60) -> list[dict[str, Any]]:
    """Re-read one small area of the page (PDF points, y down) at high resolution."""
    if sys.platform != "win32":
        return []
    import pymupdf as fitz

    clip = fitz.Rect(*rect) & page.rect
    if clip.is_empty:
        return []
    return _run_page_ocr_uncached(page, dpi, 2400, (0,), timeout_s, clip=clip)


def _run_page_ocr_uncached(
    page: Any,
    dpi: int,
    tile_px: int,
    rotations: tuple[int, ...],
    timeout_s: int,
    clip: Any = None,
) -> list[dict[str, Any]]:
    pix = page.get_pixmap(dpi=dpi, alpha=False, clip=clip)
    clip_ox = float(clip.x0) if clip is not None else 0.0
    clip_oy = float(clip.y0) if clip is not None else 0.0
    if pix.width <= 0 or pix.height <= 0:
        return []

    im = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    w_px, h_px = im.size
    nx = max(1, (w_px + tile_px - 1) // tile_px)
    ny = max(1, (h_px + tile_px - 1) // tile_px)
    tw = max(1, (w_px + nx - 1) // nx)
    th = max(1, (h_px + ny - 1) // ny)
    overlap = 120
    px_to_pt = 72.0 / float(dpi)

    with tempfile.TemporaryDirectory(prefix="steel_mto_v2_ocr_") as tmpdir:
        ps_path = os.path.join(tmpdir, "run_ocr.ps1")
        cfg_path = os.path.join(tmpdir, "cfg.json")
        out_path = os.path.join(tmpdir, "out.json")
        with open(ps_path, "w", encoding="utf-8") as f:
            f.write(_OCR_PS_SCRIPT)

        tile_cfg: list[dict[str, Any]] = []
        idx = 0
        for iy in range(ny):
            y0 = max(0, iy * th - (overlap if iy > 0 else 0))
            y1 = min(h_px, (iy + 1) * th + (overlap if iy < ny - 1 else 0))
            for ix in range(nx):
                x0 = max(0, ix * tw - (overlap if ix > 0 else 0))
                x1 = min(w_px, (ix + 1) * tw + (overlap if ix < nx - 1 else 0))
                crop = im.crop((x0, y0, x1, y1))
                for rot in rotations:
                    tpath = os.path.join(tmpdir, f"tile_{idx}_r{rot}.png")
                    if rot == 90:
                        crop.transpose(Image.Transpose.ROTATE_90).save(tpath)
                    elif rot == 270:
                        crop.transpose(Image.Transpose.ROTATE_270).save(tpath)
                    else:
                        crop.save(tpath)
                    tile_cfg.append({"path": tpath, "ox": x0, "oy": y0, "rot": rot, "tw": x1 - x0, "th": y1 - y0})
                idx += 1

        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(tile_cfg, f)

        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path, "-ConfigJson", cfg_path, "-OutJson", out_path],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return []
        if proc.returncode != 0 or not os.path.exists(out_path):
            return []
        with open(out_path, "r", encoding="utf-8-sig", errors="replace") as f:
            tiles = _parse_ocr_json(f.read())

    cfg_by_path = {c["path"]: c for c in tile_cfg}
    lines: list[dict[str, Any]] = []
    for t_res in tiles:
        t_cfg = cfg_by_path.get(str(t_res.get("path", "")))
        if t_cfg is None:
            continue
        ox, oy = float(t_cfg["ox"]), float(t_cfg["oy"])
        rot = int(t_cfg["rot"])
        tw_px, th_px = float(t_cfg["tw"]), float(t_cfg["th"])
        for ln in t_res.get("lines", []) or []:
            l_txt = normalize_ocr_steel_text(_CTRL_CHARS_RE.sub(" ", str(ln.get("text", "") or "")).strip())
            if not l_txt:
                continue
            if rot != 0 and not _ROT_KEEP_RE.search(l_txt):
                continue
            words: list[tuple[float, float, float, float, str]] = []
            for w in ln.get("words", []) or []:
                wt = normalize_ocr_steel_text(_CTRL_CHARS_RE.sub(" ", str(w.get("t", "") or "")).strip())
                if not wt:
                    continue
                wx, wy = float(w.get("x", 0.0)), float(w.get("y", 0.0))
                ww, wh = float(w.get("w", 0.0)), float(w.get("h", 0.0))
                ax, ay = _map_back(rot, tw_px, th_px, wx, wy)
                bx, by = _map_back(rot, tw_px, th_px, wx + ww, wy + wh)
                words.append(
                    (
                        round(clip_ox + (ox + min(ax, bx)) * px_to_pt, 2),
                        round(clip_oy + (oy + min(ay, by)) * px_to_pt, 2),
                        round(clip_ox + (ox + max(ax, bx)) * px_to_pt, 2),
                        round(clip_oy + (oy + max(ay, by)) * px_to_pt, 2),
                        wt,
                    )
                )
            if not words:
                continue
            lines.append(
                {
                    "text": l_txt,
                    "x0": min(w[0] for w in words),
                    "y0": min(w[1] for w in words),
                    "x1": max(w[2] for w in words),
                    "y1": max(w[3] for w in words),
                    "rot": rot,
                    "words": words,
                }
            )

    # De-duplicate: tile overlaps and rotated passes can read the same label twice
    kept: list[dict[str, Any]] = []
    for ln in sorted(lines, key=lambda d: (d["rot"] != 0, -len(d["text"]))):
        key = re.sub(r"[^A-Z0-9]", "", ln["text"].upper())
        cx, cy = (ln["x0"] + ln["x1"]) / 2.0, (ln["y0"] + ln["y1"]) / 2.0
        dup = False
        for k in kept:
            kk = re.sub(r"[^A-Z0-9]", "", k["text"].upper())
            inside = k["x0"] - 4.0 <= cx <= k["x1"] + 4.0 and k["y0"] - 4.0 <= cy <= k["y1"] + 4.0
            if inside and (key == kk or (len(key) >= 4 and key in kk)):
                dup = True
                break
        if not dup:
            kept.append(ln)
    kept.sort(key=lambda d: (round(d["y0"] / 6.0), d["x0"]))
    return kept


def extract_ocr_page_words(page: Any, dpi: int = 300, timeout_s: int = 240) -> tuple[str, list[tuple[Any, ...]]]:
    """Backward-compatible wrapper: (joined text, PyMuPDF-style word tuples in PDF points)."""
    lines = run_page_ocr(page, dpi=dpi, timeout_s=timeout_s)
    words_out: list[tuple[Any, ...]] = []
    for l_idx, ln in enumerate(lines):
        for b_idx, w in enumerate(ln["words"]):
            words_out.append((w[0], w[1], w[2], w[3], w[4], 0, l_idx, b_idx))
    return "\n".join(ln["text"] for ln in lines), words_out
