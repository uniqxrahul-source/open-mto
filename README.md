# open-mto

**Free, open-source structural steel material take-off (MTO) for PEB and hot-rolled steel buildings.**
Drop DXF or PDF drawings in, get an Excel MTO out: members, sections, quantities, lengths,
unit weights (with formulas), tonnage, plates, anchor bolts and deck.

No account, no subscription, no cloud. It runs on your own PC, and your drawings never leave it.

> **Status: early.** On the two real jobs it was developed on it reached 87-98% of a
> professional estimator's tonnage. On new drawings it can be much lower (30-40% on hard,
> unusual drawings) until the agent review below is used. Always review the CHECK / ASSUMED
> rows before you use a result.

## Three ways to use it

| Way | Cost | Accuracy |
|---|---|---|
| **1. Engine only** (website or `mto.py takeoff`) | free | good on clean, well-labelled DXF; weaker on new styles and SHX PDFs |
| **2. With your AI coding tool** (Claude Code, Antigravity, Cursor, ...) following `skills/steel-mto/SKILL.md` | your own AI plan | much better: the AI looks at the sheets and fixes what the engine missed |
| **3. Website "Analyse Drawing" button** with your own Claude API key | your own API usage | same idea, built into the website |

Way 2 has a **light** mode (few images, for free / limited AI plans) and a **full** mode.

## What the engine does
- Reads DXF (PaperSpace sheets) and vector or SHX PDFs (Windows OCR for stroked text).
- Finds the scale per sheet (grid dimensions, dimension chains, title block).
- Recognises frame views and how many frames each stands for (`FRAME @ GRID (3 to 8)` = 6).
- Counts purlins and bracing from the drawn lines bay by bay, sag rods and purlin cleats.
- Decodes column / beam schedules and mark labels (ST1, SJ1, ...), compound column marks.
- Connection plates per joint from detail callouts x frames.
- Built-up / tapered sections, cold-formed Z / C, plates, rods, hollow sections.
- The estimator's measuring rules: h/2 at flange connections, c/c at web connections, no
  deduction for members on top, outer faces at boundaries (`docs/RULES.md`).
- Excel output with formulas for sections not in the database, deck and anchor bolt sheet.

## Install (Windows, macOS, Linux)
```
git clone <this repo>
cd open-mto
pip install -r requirements.txt
```
SHX PDF OCR uses the built-in Windows OCR; on other systems those pages are skipped.

## Use
**Website:** `python server.py`, open http://127.0.0.1:8502, drop drawings, *Start Material Take-Off*.
(Windows: double-click `Launch_MTO.bat`.)

**Command line:**
```
python mto.py inspect  drawings/                 # what the engine sees per sheet
python mto.py render   drawings/ --out review/   # sheet images for an AI agent
python mto.py takeoff  drawings/ --out mto.xlsx  # the take-off
python mto.py compare  mto.json finished_mto.xlsx
```

**With an AI coding agent:** open this folder in Claude Code / Antigravity / Cursor and ask:
*"Do the steel MTO for the drawings in `drawings/` (light mode)."* The agent follows `AGENTS.md`
and `skills/steel-mto/SKILL.md`.

## Section database
`data/sections_catalog.json` holds dimensions and unit weights for about 1,900 standard sections
(UB, UC, HE, IPE, PFC, angles, SHS, RHS, CHS, ...). Sections not in it get a parametric weight
with an Excel formula.

## Contributing
Estimators, engineers and AI researchers are welcome - see `CONTRIBUTING.md`. The plan is to
grow from steel into other trades (civil / building take-off) as trade modules: `docs/ROADMAP.md`.

## Licence
MIT - see `LICENSE`.
