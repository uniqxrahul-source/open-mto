---
name: steel-mto-takeoff
description: Structural steel material take-off (MTO) for PEB and hot-rolled steel buildings from DXF or PDF drawings, using the open-mto engine plus a visual review of the sheets. Use when the user gives steel structure drawings and asks for an MTO, steel tonnage, bill of materials, member schedule or take-off, or asks to check one.
---

# Steel MTO take-off (open-mto)

You are doing a structural steel take-off with the open-mto engine (`mto.py`) as your measuring
tool. The engine is fast and exact with weights, but it misses things a person sees at a glance.
**Your job is to look at the drawings, fix what the engine missed, and report honestly.**

The order is always: **1. make the MTO** (first priority), **2. let the user check it** with the 3D view and the 2D
measuring view, **3. ask for the errors they found and fix them**.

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
- **Everything unclear, missing or contradictory: list it, sort it into categories, then ask.** Do not decide
  silently, and do not ask one by one while you work. Leave out empty categories:

  | Category | Examples |
  |---|---|
  | A. Drawings disagree | position, level, slope or size differs between two sheets (ask **before** measuring) |
  | B. Size or section | label unreadable, cut off or missing |
  | C. Quantity | number of frames, "TYP.", both sides, spacing notes |
  | D. Length or scale | no dimension, no scale, unclear end of a member |
  | E. Connections | plates, bolts, base plates, which joints a detail is for |
  | F. Scope | in or out: "by others", existing steel, a member the rules do not cover |

  First show the list: category, number of items, sheets, likely effect in tonnes. Then ask category by category,
  A first, then the one with the most steel. Put items with the same cause into one question ("6 beams on the roof
  plan have no size"). Small items are asked too, together in one question for their category.
  1. Say what you found and ask if the user has the explanation or the solution.
  2. In the same question write: "If you do not have it, I can assume one of these", and give your assumptions as
     the options, each with its effect on the steel (pieces, metres or tonnes). Example options: "I know it, I will
     explain", "Assume UB 457x152x52 like the frame beside it, about 1.2 t (Recommended)", "Leave it out and list it".
  3. Use the answer. Mark an assumed row ASSUMED with the reason, and an explained row with "per user".
  Categories B to F are asked before the final Excel.
- **Errors in the drawings themselves: note them, never correct them silently.** The user often cannot get the
  drawings changed, so every error becomes a question with your assumption. Check each set for:
  - a mark on a plan, section or detail that is not in the schedule, or a mark in the schedule that no plan shows
  - one mark with two sizes on different sheets (use each sheet's own schedule and say so)
  - written dimensions that do not add up, do not match the levels or cannot be true (a few mm is rounding: no question)
  - a detail and its section that differ in bolts, plates or welds
  - a member type without its own base plate or connection detail; no steel or bolt grade
  - a height, level or scale that is written nowhere; a sheet that is missing from the set
  Look at the sheet before you call it an error. Something your tool could not read is not a drawing error: say
  "I could not read this" instead. Keep the list in one table: number, category, sheet, what the drawing shows,
  question, assumption, effect on the steel, the user's answer. Give it to the user together with the MTO.
- If the user does not answer, take your recommended assumption, mark it ASSUMED and say so in the report.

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
   - **Column heights**: rows that say "height ASSUMED" or "NOT FOUND" are heavy; look for the height on the
     sections, else ask (category D). One mark can have several heights (roof, platform).
   - **Marked members**: open the sheet for rows that say "longer than one bar" or "length NOT FOUND": the mark may
     belong to only a part of the line. Count parts of a line that have no mark of their own.
   - **Exclusions**: RCC, "if required".
   - **Wall-only hollow sections** are counted and marked CHECK: ask the user if they are in scope.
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
   your open questions, and what you could not read. Never claim an exact match or an accuracy
   percentage; say what you checked and what you did not.
9. **Ask the user to check it** (multiple choice): "Make the 3D and the 2D view (Recommended)" / "Only 3D" /
   "Only 2D" / "No, finish here". The 3D view shows what was counted and what could not be placed; the 2D view
   (PDF only) is for measuring lengths on the sheet. Make them as described below and tell the user what to look
   at first: the heaviest rows, the ASSUMED rows and the "Not shown" list.
10. **Ask what is wrong and fix it.** Ask the user to tell you every error with the sheet, the member and what it
    should be. For each one: look at the drawing again, correct `review.json`, re-run step 6 and the views, look
    for the **same mistake in other places**, and show the row before and after with the change in tonnes. If the
    drawing says something else than the user, show where and ask. Go on until the user is satisfied.

## Optional: compare with a finished MTO

This is **optional**. The take-off is complete without it.
- Do not ask for a finished MTO before or during the take-off, and never wait for one.
- After the report you may offer it **once**, as a multiple-choice question: "No, finish here
  (Recommended)" / "Yes, compare with my finished MTO". If the user says no or does not answer, stop there.
- If yes: `python mto.py compare mto.json their_mto.xlsx`. It runs on the user's PC.
- If the user gives a finished MTO early, do not open it until your own Excel is done; otherwise the
  comparison proves nothing.

## 3D checking view

For step 9, or whenever the user asks for a 3D view.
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

## 2D measuring view (PDF)

For step 9, when the user wants to check lengths on the drawing, or when you doubt a scale.
1. `python mto.py view2d drawing.pdf --mto mto.json --out sheets.html` - one offline HTML file.
   `--measured other.pdf` compares distances measured in a PDF reader on the same sheets.
2. Read the printed scale of every page. It comes from the written dimensions, not from the title block. Tell
   the user which pages have no scale. There the view lists the written dimensions it can read: the user clicks
   one, measures it, and the page gets its scale. On a page without any dimension the user sets the ratio; ask
   which ratio is right (multiple choice, with the one written on the sheet) and treat those lengths as unconfirmed.
3. A length marked "not confirmed" may be in a view with its own scale. Never use it in the MTO before a
   written dimension in that view confirms the scale.
4. A line with the length of an MTO row is a hint, not proof that it is that member.

## Do not
- Do not share the user's data. Drawings, finished MTOs, results, job names and client names stay on their PC: never
  commit, upload, publish or paste them into an issue, a pull request, an example or a test.
- Do not merge different members into long runs or multiply frames x bays when bays differ.
- Do not invent members without evidence on the drawings; mark estimates as such.
- Do not change `docs/RULES.md` or the engine's defaults without the user's OK; when the user gives
  a new rule, suggest adding it to `docs/RULES.md`.
