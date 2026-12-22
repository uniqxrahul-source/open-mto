# open-mto

**Free, open-source structural steel material take-off (MTO) for PEB and hot-rolled steel buildings,
made to be run by your AI coding agent** (Claude Code, Antigravity, Cursor, Codex, Gemini CLI, ...).

Put DXF or PDF drawings in a folder and ask your agent for the take-off. The agent uses this repo's
**engine** for the exact counting and weights, **looks at the drawings itself** to fix what the engine
missed, and writes an Excel MTO: members, sections, quantities, lengths, unit weights (with formulas),
tonnage, plates, anchor bolts and deck.

No website, no account, no extra service. Everything runs on your own PC with the AI plan you
already have; your drawings stay on your PC.

> **Status: early.** On the two real jobs it was developed on, it reached 87-98% of a professional
> estimator's tonnage. On new drawings the engine alone can be much lower (30-40% on hard, unusual
> drawings); the agent review step is what closes that gap. Always check the rows marked
> CHECK / ASSUMED before you use a result.

## Set up (once)
```
git clone https://github.com/uniqxrahul-source/open-mto.git
cd open-mto
python -m venv .venv
.venv\Scripts\activate          # Windows   (macOS / Linux: source .venv/bin/activate)
pip install -r requirements.txt
```
Python 3.10 or newer. SHX (stroked-text) PDFs use the built-in Windows OCR; on other systems those
pages give less text.

## Use it with your AI agent
Open the `open-mto` folder in your agent, put the drawings in `drawings/`, and ask:

> *Do the steel MTO for the drawings in `drawings/`, light mode.*

The agent follows `AGENTS.md` and `skills/steel-mto/SKILL.md`:
1. `python mto.py inspect drawings/` - what the engine reads on each sheet
2. `python mto.py render drawings/ --out review --mode light` - sheet images to look at
3. it looks at the sheets: frame counts, unreadable sizes, members labelled on one side, notes
   like "@1470 max spacing", connection details, exclusions, scale
4. it writes `review.json` (format: `docs/REVIEW_FORMAT.md`)
5. `python mto.py takeoff drawings/ --analysis review.json --fill-from-analysis --out mto.xlsx`
6. it cross-checks engine vs review, fixes, re-runs, and reports honestly

**light** mode looks at few images (good for free / limited AI plans); **full** mode looks at every
sheet and close-up.

If you have your own finished MTO for the same job, ask the agent to compare:
`python mto.py compare mto.json your_mto.xlsx`.

## The command-line tool on its own
```
python mto.py inspect  drawings/                 # sheets, scale, frames, grids, labels
python mto.py render   drawings/ --out review/   # images (light / full) and DXF sheet texts
python mto.py takeoff  drawings/ --out mto.xlsx  # engine take-off (+ mto.json)
python mto.py compare  mto.json finished_mto.xlsx
python mto.py schema                             # review.json format
```

## What the engine does
- Reads DXF (PaperSpace sheets) and vector or SHX PDFs (OCR for stroked text).
- Finds the scale per sheet (grid dimensions, dimension chains, title block).
- Recognises frame views and how many frames each stands for (`FRAME @ GRID (3 to 8)` = 6).
- Counts purlins and bracing from the drawn lines bay by bay, sag rods and purlin cleats.
- Decodes column / beam schedules and mark labels (ST1, SJ1, ...), compound column marks.
- Connection plates per joint from detail callouts x frames.
- Built-up / tapered sections, cold-formed Z / C, plates, rods, hollow sections.
- The estimator's measuring rules: h/2 at flange connections, c/c at web connections, no deduction
  for members on top, outer faces at boundaries (`docs/RULES.md`).
- Excel output with formulas for sections not in the database, deck and anchor bolt sheet.

## Section database
`data/sections_catalog.json`: dimensions and unit weights for about 1,900 standard sections
(UB, UC, HE, IPE, PFC, angles, SHS, RHS, CHS, ...). Sections not in it get a parametric weight with an
Excel formula.

## Contributing
Estimators, engineers and AI researchers are welcome - see `CONTRIBUTING.md`. The plan is to grow
from steel into other trades (civil / building take-off) as trade modules: `docs/ROADMAP.md`.

## Licence
MIT - see `LICENSE`.
