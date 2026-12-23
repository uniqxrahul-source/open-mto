# open-mto

**Free, open-source structural steel material take-off (MTO) for PEB and hot-rolled steel buildings,
made to be run by your AI coding agent** (Claude Code, Antigravity, Cursor, Codex, Gemini CLI, ...).

Put DXF or PDF drawings in a folder and ask your agent for the take-off. The agent uses this repo's
**engine** for the exact counting and weights, **looks at the drawings itself** to fix what the engine
missed, and writes an Excel MTO: members, sections, quantities, lengths, unit weights (with formulas),
tonnage, plates, anchor bolts and deck.

No website, no account, no extra service: it uses the AI plan you already have.

> **Privacy:** the engine runs entirely on your PC. In the review step, your AI agent looks at the
> sheet images and text, so those **are sent to your AI provider**. For confidential drawings, check
> that this is allowed, or run the engine alone (`python mto.py takeoff`).

## Accuracy so far (engine alone, against a professional estimator's finished MTO)

| Job | Drawings | Total tonnage | Matched by section | Missed | Over-counted |
|---|---|---|---|---|---|
| A - portal shed with mezzanine | DXF | 99.5% | **98.4%** | 3.8 t | 2.6 t |
| B - portal shed, 17 frames | SHX PDF (OCR) | 98.8% | **86.5%** | 27.7 t | 25.2 t |
| C - office building, one sheet | vector PDF | **175%** | 94.5% | 3.1 t | 44.9 t |

- A and B are the jobs the engine was **developed on**, so expect less on a new drawing.
- C was not tuned: repeated labels are counted twice, which is why the total is far too high.
- The full workflow (engine **plus** agent review) has not been measured yet. Sharing a
  `compare` result in an issue is welcome but optional - numbers only, no drawings or job names.

Always check the rows marked CHECK / ASSUMED before you use a result.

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

When the agent needs a decision, it asks you a multiple-choice question.

**Optional:** if you have your own finished MTO for the same job, you can ask the agent to compare:
`python mto.py compare mto.json your_mto.xlsx`.

## 3D checking view (optional)
Ask your agent: *"Make the 3D view of this MTO."* You get one HTML file that opens offline in any
browser. Turn it, hide member types, search a section, or click a member to see its MTO row and drawing.

- Members stand where the **drawings** show them (grids, drawn lines, written levels), not where a
  program guessed. Approximate positions are marked.
- It always says how much steel is **not** shown and lists it with its tonnes.
- DXF drawings place most of the main steel automatically. For PDFs the agent usually has to place
  the frames from the sheets.
- Struts, haunches, joint plates and stairs are hung on the main steel where the drawing has a label, a
  detail callout or a step number for them. Their exact spot follows a rule, so they are marked approximate.
- Stairs are drawn complete (stringers, treads, landings, handrail). Parts the MTO has no row for are marked
  as extra, so you can see what may be missing in the take-off.
- Ground, floors, walls, doors, windows and roof sheeting can be switched on and off. They are **for appearance
  only**: drawn from the levels and notes on the sheets, never in the MTO, never with a weight.
- It is for checking the take-off by eye, not for fabrication: sections and joints are simplified, bolts and
  welds are not shown.

## 2D measuring view (optional, PDF)
Ask your agent: *"Make the 2D view of this drawing."* You get one offline HTML file with every sheet.

- **Automatic scale:** worked out from the dimensions written on the sheet, and it tells you how many of them
  agree. The scale in the title block is only compared, because a PDF is often printed at another size.
- **Measure** between two points with snap to ends, crossings and middles, or **pick a line** to see its drawn
  length and the MTO rows of that sheet with about the same length.
- **Is the scale right?** Measure a written dimension and type its value: you get right, not sure or wrong, and
  the correct ratio. You can set ratio, units and precision yourself, for the sheet or only for one area.
- Where no written dimension confirms the scale it says **"Not confirmed here"**. Details often have their own
  scale, and a sheet without dimensions gets no automatic scale: check one length you know first.
- Undo and redo with Ctrl+Z / Ctrl+Y. The drawing file and the MTO are never changed.

## The command-line tool on its own
```
python mto.py inspect  drawings/                 # sheets, scale, frames, grids, labels
python mto.py render   drawings/ --out review/   # images (light / full) and DXF sheet texts
python mto.py takeoff  drawings/ --out mto.xlsx  # engine take-off (+ mto.json)
python mto.py compare  mto.json finished_mto.xlsx
python mto.py view3d   mto.json --out model.html # 3D checking view (offline HTML)
python mto.py view2d   drawing.pdf --mto mto.json --out sheets.html # 2D measuring view (offline HTML)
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
MIT - see `LICENSE`. The 3D view includes three.js (MIT, `engine/viewer/THREE_LICENSE.txt`).
