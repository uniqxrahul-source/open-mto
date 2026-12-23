---
name: steel-mto-takeoff
description: Structural steel material take-off (MTO) for PEB and hot-rolled steel buildings from DXF or PDF drawings, using the open-mto engine plus a visual review of the sheets. Use when the user gives steel structure drawings and asks for an MTO, steel tonnage, bill of materials, member schedule or take-off, or asks to check one.
---

# Steel MTO take-off (open-mto)

You are doing a structural steel take-off with the open-mto engine (`mto.py`) as your measuring
tool. The engine is fast and exact with weights, but it misses things a person sees at a glance.
**Your job is to look at the drawings, fix what the engine missed, and report honestly.**

Read `docs/RULES.md` before you start. Those are the estimator's rules; they win over your habits.

## Modes - ask which one if the user did not say

- **light** (default, for free / limited AI plans): look at one overview image per sheet, plus
  close-ups only where the inspect step shows a problem. Aim for at most ~10 images in total.
- **full**: look at every overview and every close-up tile, check every sheet.

## Asking the user - always multiple choice

Whenever you need a decision, ask it as a **multiple-choice question**, not as open text:
- Use your tool's pop-up question feature if it has one (Claude Code: `AskUserQuestion`; other agents:
  their own equivalent). If there is none, write numbered options in the chat so the user can answer
  with one number.
- Give 2 to 4 short options, your recommended one first and marked "(Recommended)". The user must
  always be able to type another answer.
- Say in the question what you found, on which sheet, both values, and the likely effect on the steel.
- Group related questions (up to 4 at a time). Do not ask what the drawings or `docs/RULES.md` already
  answer.
- **Before measuring**, compare the drawings as `docs/RULES.md` says ("Before the take-off"). If a column
  position, level or roof slope disagrees, ask and wait for the answer.
- Smaller doubts do not stop the work: assume, mark the row CHECK or ASSUMED, and list it in the report.

## Workflow

1. **Set up and collect.** If `pip install -r requirements.txt` has not been run, set up a virtual
   environment in the repo (`python -m venv .venv`, install into it) and use that Python for
   `mto.py`. Put the drawings in one folder (DXF preferred; PDF and SHX PDF work). Do not upload the
   drawings to any other site or service. If the user says they are confidential, remind them that
   the images you open go to the AI provider, and ask before the review step.
2. **Inspect:** `python mto.py inspect <folder>` - read the sheet list, roles, frame views (with
   frame counts), grids, section labels, and the UNREADABLE labels.
3. **Render:** `python mto.py render <folder> --out review --mode light` (or `--mode full`).
   DXF files give `*_sheets.txt` (every text with its position) instead of images.
4. **Look and check** - on the images, for each sheet:
   - **Frame views**: every view title and how many frames it stands for. Compare with inspect;
     the engine misses titles (bold, underlined, low on the sheet).
   - **Unreadable sizes**: read every label inspect marked UNREADABLE, and labels it shows
     clipped (e.g. `610x229x1`, `PURLINS x 2.0`).
   - **Symmetric members**: columns / rafters labelled on one side only - count both sides.
   - **Typical labels and notes**: purlins, girts, sag rods, bracing ("TYP.", "@1470 MAX
     SPACING", "2 x 20 DOUBLE ROD", "BOTH SIDES") - these change quantities.
   - **Connection details**: each detail letter, which joints it applies to (callouts on the
     elevations), plates per joint.
   - **Members the engine has no rule for**: tie beams, flange braces, girts, gable posts, stair
     members, base plates per column mark.
   - **Exclusions**: RCC, "if required", wall-only hollow sections.
   - **Scale sanity**: check one known dimension (a grid bay) against the engine's lengths.
5. **Write the review file** `review.json` in the format of `python mto.py schema`
   (see `docs/REVIEW_FORMAT.md`). List every member group for the **whole building**: qty = total
   pieces, length_m = one piece. Put every assumption in `rules_and_notes` and every doubt in
   `questions`. Use the profile name forms in `docs/REVIEW_FORMAT.md`.
6. **Take-off:** `python mto.py takeoff <folder> --analysis review.json --fill-from-analysis --out mto.xlsx`
7. **Cross-check** the "Engine vs agent review" table it prints:
   - `agree` (within 10 %): fine.
   - `close` / `differ`: look at that member again on the images and decide who is right. Fix
     your review file, or note why the engine is wrong.
   - `engine only` / `review only`: one side missed it; check.
   Re-run step 6 after fixing the review file.
8. **Report** to the user: total tonnage, the main sections, every row marked CHECK / ASSUMED,
   your open questions, and what you could not read. Never claim an exact match; say what you
   checked and what you did not.

## Optional: compare with a finished MTO

This is **optional**. The take-off is complete without it.
- Do not ask for a finished MTO before or during the take-off, and never wait for one.
- After the report you may offer it **once**, as a multiple-choice question: "No, finish here
  (Recommended)" / "Yes, compare with my finished MTO". If the user says no or does not answer, stop there.
- If yes: `python mto.py compare mto.json their_mto.xlsx`. It runs on the user's PC.
- If the user gives a finished MTO early, do not open it until your own Excel is done; otherwise the
  comparison proves nothing.

## Optional: 3D checking view

Do this when the user asks for a 3D view. After the report you may offer it once (multiple choice).
1. `python mto.py view3d mto.json --out model.html` - one HTML file that opens offline in any browser.
   It shows the members the engine could locate and lists, with tonnes, what it could not.
   The result must come from `takeoff` of this version (older `mto.json` files hold no positions).
   Struts, haunches, joint plates and stairs are placed by rule from their labels, detail callouts and step
   numbers, once the frames are known; look at a few joints up close.
2. Read the "Not shown" list. For the heavy items, find their position **on the drawings** and write
   `placements.json` (format: `python mto.py view3d --example`), then run again with
   `--placements placements.json`.
   - A point is `[across, height, along]`: a lettered grid or metres, metres above 0.00, a numbered grid
     or metres. `"B+1.5"` is 1.5 m past grid B. `"frames": "3-8"` repeats a member on those grids;
     `"count"` with `"step"` repeats it at a spacing.
   - Use the same member type and profile as the MTO row, so it is matched with that row.
   - `"replace_engine": ["Rafter"]` drops the engine's own rafters when you place them all yourself.
   - PDFs, especially scanned or SHX ones, often give few engine positions: expect to place the frames.
   - Optional `"surroundings"` (ground, walls, openings, slabs): only levels, thicknesses and openings written
     or drawn on the sheets. They are for appearance, have no weight and never enter the MTO. Place the
     columns first: the walls follow them.
   - Parts marked as extra (often stairs) are drawn but have no MTO row, or more pieces than it counts. Report
     them to the user; do not add them to the MTO without asking.
3. **Never invent a position** to make the model look complete. If the drawing shows the member but not
   its exact place, set `"approx": true`. If you do not know, leave it in the "not shown" list.
4. Look at the model (or its numbers) for gaps, members on top of each other, wrong levels, and the
   `CHECK: ... in 3D, ... in the MTO` lines. Fix the review file and the take-off, not only the picture.
5. Tell the user how many tonnes are shown, how many are not, and what is approximate. The view never
   changes the MTO, and it is a checking model, not a fabrication model.

## Optional: 2D measuring view (PDF)

Do this when the user wants to check lengths on the drawing, or when you doubt a scale.
1. `python mto.py view2d drawing.pdf --mto mto.json --out sheets.html` - one offline HTML file.
   `--measured other.pdf` compares distances measured in a PDF reader on the same sheets.
2. Read the printed scale of every page. It comes from the written dimensions, not from the title block. Tell
   the user which pages or details have no scale; there one known length has to be typed in the view.
3. A length marked "not confirmed" may be in a view with its own scale. Never use it in the MTO before a
   written dimension in that view confirms the scale.
4. A line with the length of an MTO row is a hint, not proof that it is that member.

## Do not
- Do not merge different members into long runs or multiply frames x bays when bays differ.
- Do not invent members without evidence on the drawings; mark estimates as such.
- Do not change `docs/RULES.md` or the engine's defaults without the user's OK; when the user gives
  a new rule, suggest adding it to `docs/RULES.md`.
