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

If the user has a finished MTO for the same job: `python mto.py compare mto.json their_mto.xlsx`.

## Do not
- Do not merge different members into long runs or multiply frames x bays when bays differ.
- Do not invent members without evidence on the drawings; mark estimates as such.
- Do not change `docs/RULES.md` or the engine's defaults without the user's OK; when the user gives
  a new rule, suggest adding it to `docs/RULES.md`.
