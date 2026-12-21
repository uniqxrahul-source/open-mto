# Roadmap

## Now - structural steel (PEB, hot-rolled)
- Accuracy on unseen drawings: benchmark across many finished jobs (contributors' own, kept
  private) and fix the failures that repeat.
- Agent skill: light and full modes; better checklists per sheet type.
- OCR beyond Windows (Tesseract / PaddleOCR) so SHX PDFs work everywhere.
- Revision compare: what changed between Rev 0 and Rev 1 of a drawing set.

## Next - trade modules
The engine was built around one trade. To add others, each trade becomes a module with:
1. its own **rules file** (like `docs/RULES.md`), written by practitioners of that trade;
2. its own **item database** (like the steel section database);
3. its own **counting steps** on top of the shared drawing reader (sheets, scale, grids, OCR,
   lines, labels, schedules);
4. its own **agent checklist** in a skill file;
5. its own **output sheet** format.

Candidate modules (help wanted):
- **Civil / building**: concrete (footings, columns, beams, slabs by volume), rebar from bar
  bending schedules, formwork areas, masonry and blockwork, plaster and finishes, doors and
  windows from schedules.
- **Cladding and roofing**: sheets, flashings, gutters, fasteners.
- **Miscellaneous steel**: handrails, ladders, grating, platforms.

Shared work every module benefits from: better sheet classification, scale detection, OCR,
schedule-table reading, and the agent review loop.
