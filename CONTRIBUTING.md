# Contributing to open-mto

Thank you! This project needs two kinds of people:
- **Estimators / engineers** - who know how a take-off must be measured and counted.
- **Developers / AI researchers** - who can turn that knowledge into code and agent workflows.

## Ground rules
1. **Never commit client data.** No real drawings, no finished client MTOs, no company or person
   names, no job numbers. Tests use small made-up drawings built in code (see `tests/`).
   Put your own private words in `private_fingerprints.txt` (not committed) and the exporter will
   refuse to write them into an Excel file.
2. **Rules before code.** A new measuring or counting rule goes into `docs/RULES.md` (or the trade
   module's rules file) first, in plain words, with who decided it and why. Then the code.
3. **Every rule gets a test** with a tiny synthetic drawing that shows the case.
4. **Measure accuracy honestly.** Improvements are judged on real jobs the contributor keeps on
   their own PC:
   ```
   python mto.py takeoff private_jobs/JOB1/ --out out/job1.xlsx
   python mto.py compare out/job1.json private_jobs/JOB1/finished_mto.xlsx
   ```
   Report the "% matched by profile" before and after, per job. Keep some jobs aside that you
   never tune on, and report those separately - that is the real accuracy on unseen drawings.
5. **No silent guesses.** Anything assumed must say CHECK or ASSUMED in the remarks.

## Good first contributions
- A drawing style the engine misreads (title format, label format, schedule layout): add a
  synthetic test that fails, then fix it.
- Missing sections in `data/sections_catalog.json` (with the source of the data).
- Better OCR on Linux / macOS (only Windows OCR is used today).
- Agent skill improvements: what should the AI check on each kind of sheet?

## Code layout
- `engine/parsers.py` - entry point `run_auto_takeoff`, profile-label scanner.
- `engine/cad_workflow.py` - the sheet-by-sheet workflow (schedules, anchor plan, frames, roof,
  mezzanine, stairs, details).
- `engine/column_layouts.py` - columns from marks on a column layout, heights from sections and levels.
- `engine/plan_members.py` - length of each marked member from the line drawn beside its mark (PDF sheets).
- `engine/pdf_contexts.py`, `engine/ocr_fallback.py`, `engine/vector_scale.py` - PDF / OCR / scale.
- `engine/grid_geometry.py` - grids, bay-by-bay runs, bracing, dimension-chain scale.
- `engine/catalog.py`, `engine/parametric.py` - section lookup and parametric weights.
- `engine/positions.py`, `engine/view3d.py`, `engine/viewer/` - member positions and the 3D checking view.
- `engine/review.py` - agent review-file format (`review.json`), engine vs review comparison.
- `mto.py` - the command-line tool agents run. There is no website: the AI agent is the interface.

## Pull requests
Small and focused, tests passing (`python -m pytest -q`), with the accuracy numbers if behaviour
on real jobs changed.
