# Steel take-off rules (PEB and hot-rolled steel)

These are the measuring and counting rules the engine and the agent workflow follow. They come
from a practising steel estimator's own take-offs and corrections. When a case is not covered
here, **propose a basis and ask the user** - never guess silently.

## Before the take-off: check the drawings against each other
Compare the plans, frame sections, elevations and written dimensions **before measuring**. If they
disagree on a **column position, a level or a roof slope**, stop and **ask the user which one to
use**. Start the MTO only after the answer, and write the choice in the remarks. Show both values
and the likely effect on the steel with each question.
*Decided by the estimator, Dec 2026: these conflicts change many members at once, so a CHECK remark
after the take-off is too late.*

## 1. Scope
- Steel (PEB / hot-rolled / built-up / cold-formed) members only. Leave out all concrete:
  RCC columns, beams, slabs, footings, piles, rebar, RC steps. Keep RCC notes out of the remarks.
  Where a drawing shows steel members but a note says RC, keep the steel.
- Members marked **"IF REQD." / "if required by design"** are left out and listed as excluded.
- **Hollow sections that appear only on a side / end wall elevation**, and on no plan, schedule or
  frame elevation, are counted and marked CHECK: ask if they are in scope (switch:
  `include_wall_only_hollow`; off leaves them out and lists them in the notes).
- **Measuring marks** that a person left in a PDF are not part of the drawing: they are ignored.

## 2. Counting
- Count every member **bay by bay, grid by grid**. Never multiply frames × bays blindly when bays
  differ. List voids / open bays first and deduct them (members, purlins, sag rods, deck).
- A view titled for several grids counts once per grid: `FRAME @ GRID (3 to 8)` = 6 frames,
  `RIGID FRAME ELEVATION @ GL. 4,5,6,7,13` = 5 frames.
- A compound column mark (e.g. ST2 = UC main column + UB portal column) is **two columns** at each
  mark position; the portal column takes the main column's height.
- When the plan tag disagrees with the elevation plus connection detail, **use the elevation /
  detail size**.
- Each staircase is its own complete set (Staircase 1, Staircase 2 ...), never "2 x" in one row.

## 3. Lengths
1. Check member and column orientation on the plan and the connection details before measuring.
2. Beam into a column **flange** (I/H): deduct the column centre line to outer flange face (h/2) at
   that end.
3. Beam into a column **web**: keep the centre-line length, no deduction.
4. Members **sitting on top** of supports (purlins on rafters, joists on beams): no deduction at the
   supports, centre to centre; end bays run to the end of the member / outer face.
5. Secondary beam coped into a main beam's **web** (angle cleats): keep the main-beam c/c length.
6. Hollow sections (SHS / RHS / CHS): measure face to face where they connect.
7. Deck and perimeter areas: to the outer faces of perimeter columns and edge beams; deduct clear
   openings (voids, shafts, stairs).
8. Columns in frame elevations: from the column base to the rafter connection.
9. Rafters: along the slope, split at the splice dimensions shown (e.g. 12000).
10. No scale label, or only partly dimensioned: calibrate from a known dimension (grid dimensions
    are best), then measure.

## 4. Connection items (per joint)
**Count connections by joint, never by percentage.** Do not add a percentage allowance (such as
"connection plates 12 %") to the steel weight. Take every plate, stiffener, rib and cleat from the
connection details, times the number of joints. If a size or thickness is not on the drawing, scale
or assume it and mark the row **CHECK** or **ASSUMED**.
*Decided by the estimator, Dec 2026: a percentage is only a quick human assumption, and it counts
plates twice when the end plates are already listed.*

Number of joints: from the detail callouts on the elevations / plans, times the frames each view
represents.
House defaults when the detail gives no quantity:

| Item | Per joint |
|---|---|
| End plate | 1 per member end |
| Stiffener (beam / rafter) | 2 |
| Column stiffener | 4 (once per column at an apex joint) |
| Web doubler | 1 per column |
| Flange plate | 2 |
| Shear / cleat plate | 1 |
| Cleat angle | 2 per end |

- Purlin cleats: one per purlin per frame it sits on. Size 150 x 250 unless the detail says
  otherwise (ASSUMED - check).
- Sag rods: one line per bay at mid-span unless drawn; one rod per purlin gap, length = gap + 0.10 m.
- "2 x 20 mm DOUBLE ROD": two rods on every drawn diagonal.

## 5. Sections and weights
- Unit weight comes from the section database. A section **not** in the database gets its unit
  weight as an **Excel formula**, never a typed number (steel 7.85):
  plate `t*w*7.85/1000`; rod `PI()/4*d^2*7.85/1000`; SHS / RHS `(2(b+h)-4t)*t*7.85/1000`;
  CHS `PI()*(D-t)*t*7.85/1000`; angle `(a+b-t)*t*7.85/1000`; Z / C `(h+2b+2lip)*t*7.85/1000`;
  half section `= full section / 2`.
- Z purlin shorthand `Z depth/thk` uses house sections: 202 -> 65 flange + 20 lip; 250 -> 75 flange,
  no lip; any other depth -> 75 flange, no lip (ASSUMED).
- Built-up / tapered: `BU W250/650x14 - F300x25` = web depth start/end x web thk - flange width x thk.

## 6. Output
- Every row names its source drawing title. Rows are ordered by member type:
  Column -> Portal Column -> Beam -> Portal Beam -> Rafter -> Haunch -> Purlin -> Sag Rod ->
  Bracing Rod -> Strut -> stair members -> Base Plate -> other plates / cleats.
- A steel-framed floor (joists on beams) always gets a metal deck row (default 0.75 mm, rib factor
  1.35), even without a deck note.
- Anchor bolts and deck go on their own sheet.
- No company headers or internal columns in the exported sheet.
- Every row that rests on an assumption says **CHECK** or **ASSUMED** in the remarks.
