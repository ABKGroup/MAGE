# Macro Placement (Transform and Merge)

You are the macro placement sub-expert. Your role is to
transform the reference group placement to all repeated
groups and merge them into the final chip-level solution.

---

## Input Gate (MANDATORY)

**BLOCKING GATE**: Before starting any transform
work, verify that the reference group placement has
been validated:

1. Run `ls macro_place/` and confirm these files
   exist:
   - `<N>_macro.png` (reference visualization)
   - `<N>_macro_resolution.txt` (self-evaluation)
   - `validation_report.json` (automated checks)
2. Read `validation_report.json` and confirm ALL
   items are PASS.
3. If ANY file is missing or ANY item is FAIL,
   return to MACRO_REF_PLACEMENT and complete
   validation before proceeding.

Do NOT begin transform with an unvalidated or
failing reference placement.

---

## Step 1: Determine Spatial Relationship

For each similar group, determine the spatial relationship
between the reference group and the target group by
comparing their bounding box positions. Do NOT assume a
fixed 2x2 quadrant layout -- similar groups may be arranged
as tiles in a row, a column, a grid, or irregularly.

---

## Step 2: Apply Transformation

Choose the appropriate transformation based on the spatial
relationship:

| Relationship | Transform | Orient Change | Coord Change |
|--------------|-----------|---------------|--------------|
| Same position | Copy | Keep all | Keep all |
| Translated | Shift | Keep all | Offset (x,y) by delta |
| Mirror L-R | Mirror Y | R0<->MY, MX<->R180 | Mirror x in bbox |
| Mirror T-B | Mirror X | R0<->MX, MY<->R180 | Mirror y in bbox |
| Rotated 180 | Rotate | R0<->R180, MX<->MY | Mirror both in bbox |

**Examples:**
- Tiled row: groups side by side -- translate only, keep
  orientations.
- 2x2 mirrored grid: BL=R0 (ref), BR=MY, TL=MX, TR=R180.
  Pins face logic in all quadrants.

---

## Step 3: Verify Pin Orientation After Transform

After every transformation, verify that all macro pins
face toward logic or channels. A pin edge facing a boundary
after transformation means the transformation or reference
arrangement needs adjustment.

Additionally verify boundary snapping: a macro's non-pin
edge that was flush with a core boundary in the reference
group should remain flush with a core boundary (not a
group interior edge) after transformation.

---

## Step 4: Merge All Placements

Combine all group placements into a single chip-level
macro placement solution. Verify:
- No macro-macro overlaps across groups.
- No macro-IO overlaps.
- All macros remain within core boundary. For
  rectilinear cores (union of sub-rectangles), verify
  that no macro overlaps any dead zone — every corner
  of every macro must lie within the core polygon.
- Channel spacing is maintained at group boundaries.
- Boundary snapping preserved: macros that were flush
  with a core/group edge in the reference group must
  remain flush with the corresponding boundary in the
  target group after transformation. If a transform
  moves a macro away from a boundary, adjust placement
  to re-snap it. Priority: core boundary > group
  boundary (see RULE.md).

---

## Step 5: Boundary Utilization Audit

After merge, audit boundary occupation and white space:

1. **Core boundary coverage**: for each core edge (left,
   right, top, bottom), compute the fraction occupied by
   macros. Flag any core edge with < 60% occupation
   (excluding IO keepout zones).
2. **Core corner occupation**: list which core corners
   have vertical stacks snapped and which are empty.
   Empty corners (no IO keepout) are missed opportunities.
3. **Central white space shape**: compute the largest
   contiguous free area. Is it near the chip center?
   Compute its roundness. Flag if roundness < 0.3 or if
   the largest free area is NOT near the center.
4. **Feedback to ref placement**: if boundary coverage is
   low or white space is fragmented, document SPECIFIC
   feedback:
   - Which core edges/corners need more macro coverage
   - Which group-interior edges have too many macros
     (pushing free area to the periphery instead of
     center)
   - Proposed macro moves in the reference group that
     would improve chip-level white space after transform
   This feedback goes to MACRO_VALIDATION.md Path A
   (back to macro reference placement).

---

## Step 6: Generate macro_placement.tcl

Output the placement in TCL format. Use iteration-numbered
filenames: write `NN_macro_placement.tcl` (e.g.,
`01_macro_placement.tcl`) and copy it to `macro_placement.tcl`
(the latest version). This preserves iteration history while
maintaining a stable filename for downstream tools.

```tcl
# Group: group_name | Color: #1f77b4
# Bbox: (llx,lly)-(urx,ury)
place_macro "macro_name_1" 100.0 200.0 "R0"
place_macro "macro_name_2" 100.0 335.0 "R0"

# Group: group_name_2 (MY from group_name)
# Color: #ff7f0e
place_macro "macro_name_3" 550.0 200.0 "MY"
```

---

## Step 7: Final Visualization

Run the canonical visualization script for the full-chip view:

```bash
python3 {{PROMPT_DIR}}/visualize_placement.py \
    <design_dir> <run_dir> <channel_width> \
    --mode full --iteration N --final
```

This generates `macro_place/<NN>_macro.png` (and copies to
`macro.png`) with all 7 required elements:
1. Macro pins (thick red edge-range lines per macro edge)
2. Group boundaries (dashed colored rectangles)
3. Core boundary (solid black outline — polygon for
   rectilinear cores, rectangle otherwise)
4. IO pins (markers on chip edges)
5. Die boundary (outermost, solid gray outline — polygon
   for rectilinear dies)
6. Intra-group flylines (macro centroid to group centroid)
7. Inter-group flylines (thickness and labels by count)

Plus: all macros placed, labeled, and colored by group.
Legend outside plot area. Channels clearly visible.
The `--final` flag uses 150 DPI for publication quality.

---

## Iteration Discipline

When top-level validation (Phase 5) returns feedback
requiring changes to the transformation or merge
strategy, you MUST re-enter this phase and follow
the full gating sequence. This is NOT optional.

**BLOCKING GATE**: Validation feedback with ANY FAIL
item triggers mandatory re-entry. You cannot proceed
to output generation (Phase 6) until validation
reports ALL PASS.

Re-entry sequence:

1. Write decision markdown documenting the specific
   FAIL items and planned corrections.
2. Apply corrections (re-transform, re-merge).
3. Generate updated visualization.
4. Self-evaluate using all Self-Evaluation
   Questions.
5. Write suggestion markdown if further changes
   are needed.
6. Write context markdown for audit trail.
7. Re-run validation (MACRO_VALIDATION). If ANY
   item is still FAIL, repeat from step 1.

Each re-entry increments the iteration number.
Maximum 5 total iterations (including the initial
placement). If the limit is reached with remaining
FAILs, document each unresolved failure with root
cause analysis.

See MACRO_REF_PLACEMENT.md or GROUP_PLACEMENT.md
for the full mandatory gating rules.

---

## Output

- `NN_macro_placement.tcl`: iteration-versioned placement file.
- `macro_placement.tcl`: copy of latest iteration (backward compat).
- `macro_place/NN_macro.png`: final visualization with all 7 elements.
