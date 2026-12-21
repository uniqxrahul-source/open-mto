# Agent review file (`review.json`)

The AI agent (or a person) writes this file after looking at the drawings. `mto.py takeoff
--analysis review.json` compares it with the engine section by section and, with
`--fill-from-analysis`, adds rows for sections only the review found.

The exact JSON schema: `python mto.py schema`. The same format is used by the website's
optional "Analyse Drawing" button.

```json
{
  "project_summary": "Portal frame shed 47.1 m span, 17 frames, lean-to on grids 9-18.",
  "sheets": [
    {"sheet": "page 3", "title": "FRAME @ GRID (3 to 8)", "kind": "frame elevation", "scale": "1:100", "summary": "6 identical frames"}
  ],
  "frame_views": [
    {"title": "FRAME @ GRID (3 to 8)", "grid_lines": ["3","4","5","6","7","8"], "frame_count": 6, "span_m": 47.1, "notes": "columns labelled on left only"}
  ],
  "members": [
    {"member_type": "Rafter", "profile": "UB 610x229x140", "qty": 24, "length_m": 12.0,
     "location": "GL 3-8, both slopes", "basis": "2 pieces per slope x 2 slopes x 6 frames, splice at 12000",
     "source": "page 3", "confidence": "high"},
    {"member_type": "Tie Beam", "profile": "CHS 140x4", "qty": 24, "length_m": 5.585,
     "location": "eaves line, bays 3-9", "basis": "4 lines x 6 bays from roof plan", "source": "page 2", "confidence": "medium"}
  ],
  "rules_and_notes": ["Roof plan note: purlins @1470 mm max spacing", "Flange braces marked 'if required' left out"],
  "questions": ["Purlin depth partly illegible - read as Z 202x2.0, please confirm"]
}
```

## Fields
- `member_type`: one of Column, Portal Column, Rafter, Haunch, Beam, Portal Beam, Joist, Purlin,
  Girt, Sag Rod, Bracing Rod, Strut, Tie Beam, Flange Brace, Base Plate, End Plate, Stiffener,
  Doubler Plate, Cleat, Plate, Stair Member, Tread, Handrail, Deck, Other.
- `qty`: total pieces in the **whole building**. `length_m`: one piece (plates: plate length).
- `confidence`: high / medium / low. Optional `include: false` keeps a row for the record but out
  of the comparison.

## Profile names (so the section database can read them)
`UB 610x229x140`, `UC 203x203x46`, `IPE 300`, `HE 300 A`, `PFC 260x90x35`, `SHS 120x120x8`,
`RHS 200x100x6`, `CHS 140x4`, `L 50x50x4`, built-up `BU W250/650x14 - F300x25`,
cold-formed `Z 202x65x20x2.0` / `C 200x75x20x2.0`, plates `PL 30x200` (thk x width),
rods `20mm Dia`.
