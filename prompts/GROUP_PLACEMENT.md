# Group Placement

### Step 1: Initial Assignment
- Assign each group a bounding box region on the floorplan.
- **Flylines MUST drive group placement decisions**: Compute
  weighted flylines between all group pairs. Minimize total
  weighted flyline length by placing heavily connected groups
  adjacent to each other.
- **Group bounding boxes must tile 100% of the core area with
  NO spacing between groups**: Every point within the core
  boundary must belong to exactly one group. No unclaimed gaps
  and no inter-group spacing -- groups share edges directly.
  Include standard cell area in group calculations -- group
  area = sum of macro areas + standard cell area + routing
  margin. Connectivity between groups must include standard
  cell-mediated connections (not just direct macro-to-macro
  wires) for accurate flyline-driven placement. (During
  sub-grouping it is okay if 100% area is not used; however,
  ensure each sub-group has area more than the total of macro
  + standard cell area.)
- **Rectilinear core handling**: when the core is rectilinear
  (multiple core sub-rectangles from the parser), groups tile
  the **actual core polygon**, NOT the bounding box. Dead
  zones (areas inside the bounding box but outside the core
  polygon) must NOT be assigned to any group.
  - A group whose region spans a concave corner of the core
    may itself be L-shaped or non-rectangular. Represent such
    groups as a union of rectangles (same format as the core).
  - Prefer splitting groups along concave edges so that most
    groups remain rectangular — only allow non-rectangular
    groups when connectivity strongly favors it.
  - For rectangular cores, this rule is trivially satisfied.
- **IO cluster analysis** (mandatory, before spatial
  assignment):
  1. **Cluster IOs by proximity**: group nearby IO pins
     into spatial clusters -- IOs within 200um of each
     other on the same edge form one cluster. This
     reveals functional IO groupings (data bus, control
     signals, clock domain).
  2. **Rank groups by IO affinity**: for each IO cluster,
     count total nets from each group to that cluster.
     Rank groups by their strongest IO cluster affinity.
  3. **Assign IO-adjacent positions first**: groups with
     the highest IO affinity MUST be placed directly
     behind their primary IO cluster. This is NOT
     optional -- IO-connected groups get position
     priority over non-IO groups.
  4. **IO congestion awareness**: edges with dense IO
     clusters will have higher routing congestion --
     allocate wider channels (2x channel width) for
     groups adjacent to dense IO clusters.
- Additional considerations:
  - Similar groups should get similar area allocations.
  - Document flyline-driven decisions with before/after
    total flyline length comparisons.

During group placement you first write `xx_group_placement.md`
to explain your group placement decisions. Then you generate the
group placement and its visualization file
(`group_place/<N>_group.png`).

### Step 2: Flyline Visualization
Generate `<N>_group.png` (in the correct directory) showing
**all 7 required elements**:
1. **Die boundary** (outermost boundary, solid gray outline)
2. **Core boundary** (solid black thick outline)
3. **Group bounding boxes** (dashed, colored by group)
4. **IO pins** (small markers on chip edges). If you cluster
   IOs, show that as well.
5. **Flylines between groups**:
   - Draw lines between group centroids
   - Line **thickness** proportional to connection count
   - **Numeric label** on each line showing connection count
6. **IO-to-group flylines**:
   - For each IO cluster, draw a line from the cluster
     centroid to the centroid of every group connected
     to that cluster
   - Line **thickness** proportional to net count
   - Use a distinct style (dashed or different color)
     to distinguish from group-to-group flylines
   - **Numeric label** showing net count
- Legend outside plot area
7. **Coverage overlay**: Shade any unclaimed core area (not
   covered by any group bounding box) in red. The goal is 100%
   core coverage -- any red areas indicate gaps that must be
   assigned to a group.
8. **Dead zone overlay** (rectilinear designs only): shade
   dead zones (areas inside bounding box but outside core
   polygon) in dark gray. No group should overlap these areas.
   For rectangular designs, skip this element.

### Answer the following self-evaluation questions

#### Visualization Quality
1. Did you visualize the group placement solution? If yes,
   provide two descriptions that align with the visualization.
2. Do you see the IOs, groups, and flylines?
3. Is there any text or label overlap that restricts you from
   analyzing the visualization correctly?
4. Is the visualization aesthetically good?

#### Placement Quality
5. Does the group placement look like expert work?
6. Are all groups within the core boundary?
7. Is all the core area covered by the groups (100% tiling)?
8. Is enough area allocated for each group?
9. Is group connectivity considered in placement?
10. Are IO-connected groups near corresponding IO regions?
11. Is total weighted flyline length minimized?
12. Is standard cell area included in group area calculations?
13. Are flyline decisions documented with comparisons?
14. Is the number of standard-cell-only groups reasonable?
15. Do you have any option to improve this solution?

### Step 3: Analysis Template
Write `<N>_group_resolution.txt`:
```
## Iteration <N> Analysis
### Visualization File: <N>_group.png
### Observations
### Issues Identified
### Changes Made
### Current State
### Self-Evaluation
Answer ALL Group Placement questions from the Self-Evaluation
Questions section.
If any answer is "no", write `xx_group_placement_suggestion.md`
to indicate how you will improve the macro placement.
### Next Steps / TODO
```

### Step 4: Iterate
- **Merge groups** if they are small and closely connected.
- **Split groups** if they are too large.
- **Rebalance areas** for similar groups.
- **Adjust positions** based on flyline analysis.
- Repeat until group placement converges.

**Convergence criteria** (stop iterating when ANY is met):
- All self-evaluation questions answered "yes"
- Improvement between consecutive iterations is < 2% on all
  metrics
- Maximum 5 iterations reached (document why convergence was
  not achieved if self-evaluation still has "no" answers)

---

### Dual Report Requirement (Mandatory)

Every group placement validation cycle MUST include both:

1. **Visualization-based report**: generate and review the
   group placement visualization. Include **2 facts that
   can ONLY be known from the visualization** (not from
   data alone). For example: "The flyline between groups A
   and B visually crosses group C's bounding box" or "The
   red uncovered area in the top-right corner is roughly
   50x30 um."

2. **Python script-based automated report**: write and run
   a script that programmatically checks core coverage,
   group overlap, flyline lengths, and area allocation.
   Output PASS/FAIL per check with specific details.

---

## Iteration Discipline (Mandatory Gating Sequence)

Every iteration MUST follow this strict sequence. Each
step BLOCKS proceeding to the next.

```
Step 1: Write decision markdown
        (xx_group_placement.md)
        ↓
Step 2: Generate visualization
        (group_place/<N>_group.png)
        ↓
Step 3: Self-evaluate using Self-Evaluation Questions
        ↓
Step 4: Write suggestion markdown
        (xx_group_placement_suggestion.md)
        ↓
Step 5: Write context markdown
        (xx_context.md)
```

**MANDATORY RULES:**
- Do NOT generate visualization until the decision
  markdown is written.
- Do NOT self-evaluate until the visualization is
  generated.
- Do NOT proceed to the next iteration until the
  suggestion markdown is written.
- Do NOT skip the context markdown — it is required
  for Refinement Mode.
- NEVER overwrite a decision markdown after the
  visualization is generated. If the visualization
  reveals problems, document them in the suggestion
  markdown and address them in the **next** iteration.
  This preserves the full decision trail.
