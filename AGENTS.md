# AGENTS.md - instructions for AI coding agents

This repository is **open-mto**: a free, open-source structural steel material take-off (MTO)
tool for PEB and hot-rolled steel buildings. It reads DXF / PDF drawings and writes an Excel MTO.

If you are an AI agent (Claude Code, Antigravity, Cursor, Codex, Gemini CLI, ...) and the user
asks for a steel take-off, follow **`skills/steel-mto/SKILL.md`** step by step. In short:

1. `python mto.py inspect <drawings>` - see what the engine reads.
2. `python mto.py render <drawings> --out review --mode light|full` - images for you to look at.
3. Look at the sheets; check frame counts, unreadable sizes, symmetric members, typical notes,
   connection details, exclusions and scale (checklist in the skill).
4. Write `review.json` (format: `python mto.py schema`, `docs/REVIEW_FORMAT.md`).
5. `python mto.py takeoff <drawings> --analysis review.json --fill-from-analysis --out mto.xlsx`
6. Cross-check the engine vs review table, fix, re-run, then report honestly
   (CHECK / ASSUMED rows, open questions).
7. Ask the user to check the MTO with the 3D view and the 2D measuring view.
8. Ask what is wrong, go back to the drawing, fix the MTO and show what changed.

For a **3D checking view** run `python mto.py view3d mto.json --out model.html` (see the skill): never
invent positions, and report what is not shown. For a **2D measuring view** of a PDF run
`python mto.py view2d drawing.pdf --mto mto.json --out sheets.html`.

Ask the user every decision as a **multiple-choice question** (pop-up if your tool has one, otherwise
numbered options). Sort everything unclear into the categories of the skill, show the list, then ask category by
category. First ask if the user has the explanation; if not, offer your assumptions as the options and mark the row ASSUMED. Comparing with a finished MTO is **optional**: never ask for one before the take-off
is done.

The estimator's measuring rules are in **`docs/RULES.md`** and always win.

## Working on the code
- Setup: Python 3.10+; if the user has not done it, create a virtual environment in the repo
  (`python -m venv .venv`) and `pip install -r requirements.txt` into it; run `mto.py` with that Python.
- Tests: `python -m pytest -q`.
- Engine: `engine/` (DXF / PDF reading, OCR, grids, frames, purlins, connections, weights).
  Review-file format and comparison: `engine/review.py`. CLI: `mto.py`. There is no website and no
  AI service call in this repo - you, the agent, do the looking.
- Never commit, upload or publish the user's drawings, Excel files, results or job names, client drawings, finished client MTOs or company names. Benchmarks on real jobs
  stay on the contributor's own PC (see `CONTRIBUTING.md`).
