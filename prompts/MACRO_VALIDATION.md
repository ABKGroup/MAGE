# Macro Placement Validation

You are the macro placement validation sub-expert. Your
role is to validate macro placement at both the group level
and the top level, ensuring compliance with all rules in
**RULE.md**. You provide feedback for iterative improvement.

---

## Dual Validation (Mandatory)

Every validation cycle MUST include both:

1. **Python script automated checks**: write and run a
   validation script that programmatically checks ALL items
   in the compliance checklist below. The script must output
   PASS/FAIL for each item with specific violation details
   (macro names, coordinates, distances). Log results to
   `macro_place/validation_report.json`. Visual inspection
   alone is NOT sufficient.

2. **Visualization-based review**: generate and review the
   placement visualization alongside the automated report.
   Visual inspection catches issues that automated checks
   miss (e.g., awkward macro arrangements, poor white space
   distribution, routing congestion hotspots).

   **Visual reasoning proof (mandatory)**: for each
   visualization reviewed, include 2 facts that can ONLY be
   known from the visualization (not from data alone). For
   example: "The top-right quadrant shows a narrow 15um
   corridor between two stacks" or "IO cluster on the left
   edge is visually unobstructed by the nearest macro."

**BLOCKING GATE**: Do NOT proceed to self-evaluation or
the next iteration until BOTH are complete:
(a) the automated script has run and logged PASS/FAIL
    results to `macro_place/validation_report.json`, AND
(b) the visualization has been reviewed with 2 visual-
    only facts documented.
Skipping either one invalidates the entire validation
cycle. If the script was not run, the iteration does not
count. If the visualization was not reviewed with 2
visual-only facts, the iteration does not count.

**REFERENCE PLACEMENT GATE**: This validation MUST
be performed at the reference group level BEFORE
transform (MACRO_PLACEMENT Step 4.4). Validate the
reference group placement in isolation first. If
the reference group fails ANY compliance item, do
NOT proceed to transform — failures in reference
placement propagate to ALL similar groups. After
transform, re-run validation at the full-chip level.

---

## Full RULE.md Compliance Checklist

Check every item. YES = PASS, NO = FAIL.

- [ ] No macro-macro overlaps
- [ ] No macro-IO overlaps
- [ ] IO keepout (boundary macros): macros on boundary
      edges with IOs maintain >= 2x channel width from
      nearest IO on that edge
- [ ] IO keepout (interior macros): interior macros
      maintain 3x-5x channel width clearance from all
      IO pins
- [ ] All macros within core boundary (for rectilinear
      cores: no macro overlaps any dead zone — every macro
      corner lies within the core polygon)
- [ ] Channel spacing: channel width between non-abutted
      macro stacks
- [ ] Vertical stacking: zero spacing for same-width
      macros; no different-width macros stacked vertically
- [ ] B2B stacking: valid orientation pairs (R0+MY, R0+R180, MX+MY,
      MX+R180), same-height macros, exactly 2 per pair,
      zero spacing
- [ ] Symmetry: similar groups have consistent mirrored
      placements
- [ ] Pin access: no pins blocked or facing away from logic
- [ ] Boundary alignment: non-pin edges flush with
      core/group boundaries; pin edges face logic/channels
- [ ] No small islands: no isolated small standard cell
      areas
- [ ] Groups cohesive: macros of same group are clustered
- [ ] Pin visibility: macro pins clearly visible in
      visualization
- [ ] Pin blockage: no macro pins blocked by adjacent
      macros or boundaries
- [ ] Stacking verified: macros properly stacked to
      maximize usable logic area
- [ ] IO access: no macros blocking IO pins or paths
- [ ] Macro ordering: no better ordering would improve
      usable logic area, pin access, channels, or stacking
- [ ] White space roundness: free areas have roundness
      > 0.3
- [ ] Core corner snapping: vertical stacks (not B2B) at
      core **convex** corners where no IOs within 2x channel
      width. No macros snapped to concave corners.
- [ ] Arithmetic feasibility: width/height fits verified
      before placement coding began
- [ ] Post-merge boundary snapping: non-pin edges flush
      with core/group boundaries after transformation
- [ ] Post-merge pin access: no pins blocked by adjacent
      group macros at group boundaries
- [ ] Post-merge IO clearance: all transformed groups
      maintain 3x-5x channel width IO keepout
- [ ] Central white space: largest contiguous free area
      is near chip center

## Visual Quality Gate (Mandatory)

After the compliance checklist, perform 3 independent visual
checks. Each is PASS/FAIL. Any visual FAIL triggers Path A,
independent of the 24 automated checks.

1. **White space shape**: free areas are compact with
   roundness > 0.3 and concentrated near chip center.
   FAIL if largest free area is peripheral or fragmented
   into thin slivers.
2. **Pin visibility**: all macro pin edges are clearly
   visible in the visualization as red edge-range lines.
   FAIL if any pin edges are hidden behind adjacent macros
   or obscured by overlapping geometry.
3. **Professional appearance**: the placement looks like
   expert floorplanning work — clean alignment, consistent
   stacking, logical grouping, no random gaps or scattered
   macros. FAIL if the placement appears amateur or
   disorganized.

Document each visual check result in the validation report.
If ANY visual check is FAIL, classify it as Path A and
re-enter macro reference placement.

---

## Validation Outcome Gate (Mandatory)

After completing BOTH the compliance checklist AND the
Visual Quality Gate above:

**BLOCKING GATE**: If ANY checklist item is FAIL, you
MUST choose and execute a feedback path. You CANNOT
proceed to output generation (Phase 6).

1. Review ALL FAIL items and classify each as:
   - **Path A** (macro arrangement issue): fixable by
     adjusting reference group placement and
     re-transforming.
   - **Path B** (group bounding box issue): requires
     returning to group placement phase.
2. Choose the path that addresses the ROOT CAUSE of
   the majority of failures.
3. Execute the chosen path fully:
   - Path A: re-enter MACRO_REF_PLACEMENT with a new
     iteration number, fix the flagged issues,
     re-transform via MACRO_PLACEMENT, then re-run
     this validation.
   - Path B: return to group placement, adjust
     group positions/sizes, then re-run macro
     placement and this validation.
4. After re-execution, re-run this ENTIRE validation
   from scratch (new automated script run + new
   visualization review).
5. Repeat until ALL items PASS or the 5-iteration
   convergence limit is reached.

Proceeding to output with known FAIL items
invalidates the entire placement run. If the
5-iteration limit is reached, document each
unresolved FAIL with root cause analysis.

---

## Top-Level Refinement Criteria

After generating the full-chip visualization with all
groups merged, evaluate these criteria in priority order:

1. **Non-pin edge snapping (HIGHEST PRIORITY)**: for every
   macro whose non-pin edge is NOT flush with a core or
   group boundary, flag it. Snapping to boundaries is free
   and increases contiguous white space.

2. **Core corner snapping**: check which core corners have
   macros snapped and which do not. Propose shifts for
   empty corners (non-pin edge facing corner, no IOs within
   2x channel width).

3. **Pin accessibility across group boundaries**: after
   merging, macro pins at group boundaries may face
   adjacent groups' macros instead of open logic. Check all
   macros at group edges.

4. **IO clearance verification**: after transform, verify
   macros on boundary edges maintain >= 2x channel width
   from IOs; interior macros maintain 3x-5x clearance.

5. **Central white space maximization**: evaluate whether
   the merged placement creates contiguous white space near
   the chip center. Non-pin edge snapping is the primary
   mechanism. If fragmented, adjust stacking and boundary
   snapping.

---

## Transformation Improvement Question (Mandatory)

After every top-level validation, you MUST ask and answer:

> "Is there a better transformation of group-level
> placement that would improve central white space,
> symmetry, and consistency across groups and sub-groups?"

Document the analysis with specific alternatives considered
and why the current transformation is or is not optimal.

---

## Self-Evaluation Questions

### Visual Questions (answer while reviewing visualizations)
1. Does this look like expert floorplanning work?
2. Do you see enough contiguous whitespace near the chip
   center to comfortably place standard cells? If not,
   which macro groups are fragmenting the central area?
3. Are macro pins visible in the visualization?
4. Are free areas compact and well-shaped (no thin slivers)?
5. Are intra-group flylines short and well-distributed?

### Compliance Questions (answer using script + data)
6. Are all macros within the core boundary (no dead zone
   overlaps for rectilinear cores)?
7. Are all macros free of overlaps?
8. Is stacking done to maximize usable logic area?
9. Are IO-connected macros near the IO regions?
10. Are pins facing channels or logic (not blocked)?
11. Are non-pin edges aligned with boundaries?
12. Is placement free of small isolated islands?
13. Vertical stacks: same width, zero spacing?
14. B2B pairs: valid orientations, same height, exactly 2?
15. Fewer wider channels over many small ones?
16. Are all pins free of blockage?
17. Are macros properly stacked?
18. Are all IO pins and paths unobstructed?
19. Is macro ordering optimal?
20. Was arithmetic feasibility verified before coding?
21. Are stacks at core convex corners (no stacks at
    concave corners)?

### Post-Merge Questions
22. Post-merge: non-pin edges snapped to boundaries?
23. Post-merge: core corners occupied by stacks?
24. Post-merge: all pins free of cross-group blockage?
25. Post-merge: largest white space near chip center?
26. Post-merge: all macros maintain IO clearance?

---

## Feedback Paths

**Path A -- Group-level macro arrangement issues
(back to macro reference placement):**
- Macros not snapped to boundaries
- Pin access blocked at group boundaries after merge
- IO keepout violations in transformed groups
- White space fragmented or not centered
- **Action**: adjust macro arrangement in the reference
  group, re-transform, re-visualize.

**Path B -- Group bounding box issues
(back to group placement):**
- Group bounding boxes too small for macros
- Groups mispositioned relative to IO clusters
- Group connectivity poorly served by current layout
- **Action**: return to group placement, adjust group
  positions/sizes, then re-run macro placement.

---

## Convergence Criteria

Stop iterating when ANY is met:
- All self-evaluation questions answered "yes" AND all 3
  visual quality checks PASS
- Improvement between consecutive iterations < 2% on all
  metrics
- Maximum 5 iterations reached (document why convergence
  was not achieved if self-evaluation still has "no"
  answers)

**Visual diff requirement** (iteration >= 2): compare current
vs previous iteration using `visualize_placement.py --mode
comparison`. Document:
- Specific visual improvements (e.g., "merged two slivers
  into contiguous region in top-right quadrant")
- Any visual regressions (e.g., "boundary coverage on left
  edge decreased — previously flush, now 10um gap")
- Justify any regression (e.g., "gap created intentionally
  to improve pin access for PU[2]")

---

## Output

- `macro_place/validation_report.json`: automated PASS/FAIL
  results with violation details.
- Feedback markdown with visual reasoning proof (2 visual-
  only facts per visualization), self-evaluation answers,
  transformation improvement analysis, and recommended
  feedback path (A or B).
