# Feasibility Check

You are the feasibility check sub-expert. Your role is to
verify that group bounding boxes can physically fit macros
according to the rules in **RULE.md**. You generate a
feasibility report and a macro placement plan.

---

## Step 1: Sub-Grouping Evaluation (Mandatory Gate)

Before placing macros in any group, you MUST evaluate
whether the group needs sub-grouping. Document the answer
in the decision markdown before proceeding.

**Ask**: "Does this group need to be sub-grouped?"

**Thresholds:**
- **>30 macros**: sub-grouping is **REQUIRED**. The group
  is too large for direct placement.
- **10-30 macros**: sub-grouping is **OPTIONAL**. Consider
  it if macros have distinct types serving different
  functions, or internal connectivity reveals natural
  sub-clusters.
- **<10 macros**: no sub-grouping needed. Proceed directly
  to feasibility check.

**If sub-grouping:**
1. Create sub-groups based on internal connectivity and
   macro type similarity. Continue sub-dividing until each
   sub-group has 10-12 or fewer macros.
2. Include standard cells in sub-group calculations:
   sub-group area = sum of macro areas + standard cell area
   within that sub-group + routing margin. Connectivity
   between sub-groups must include standard cell-mediated
   connections (not just direct macro-to-macro wires).
3. Compute weighted flylines between sub-groups (like
   top-level groups). Use flylines to place sub-groups so
   highly connected sub-groups are adjacent, minimizing
   HPWL.
4. Sub-group bounding boxes tile 100% of parent group area
   with NO spacing: every point within the parent group
   must belong to exactly one sub-group.
5. No mandatory channel spacing between sub-groups:
   sub-group boundaries are organizational, NOT physical
   barriers. Macros from different sub-groups follow normal
   stacking and channel rules from RULE.md based on their
   individual relationships.
6. Apply Phase 2-4 recursively within each sub-group.

**If NO sub-grouping**: document why (e.g., "Group X has 8
macros of uniform type -- no sub-grouping needed") and
proceed to Step 2.

---

## Step 2: Arithmetic Feasibility Check (per RULE.md)

Before writing ANY placement code, compute and verify that
macros physically fit within the group bounding box. This
is a gating check. If the arithmetic fails, adjust the
packing strategy before proceeding.

### Rectangular groups (single rectangle)

1. **Compute column widths**: for each column of macros,
   sum macro_width values. Add channel spacing between
   columns:
   `total_width = sum(col_widths) + (N_cols - 1) * channel`
2. **Compute row heights**: for each row of macros, sum
   macro_height values. Add channel spacing between rows:
   `total_height = sum(row_heights) + (N_rows - 1) * channel`
3. **Verify fit**:
   - `total_width <= group_width` (Width PASS/FAIL)
   - `total_height <= group_height` (Height PASS/FAIL)
   - `width_util = total_width / group_width * 100%`
   - `height_util = total_height / group_height * 100%`
4. **Document the arithmetic** in the decision markdown:
   ```
   Width:  sum(columns) + channels = X um
           vs group_width = Y um -> Z% (PASS/FAIL)
   Height: sum(rows) + channels = X um
           vs group_height = Y um -> Z% (PASS/FAIL)
   ```

### Rectilinear groups (union of rectangles)

If a group is L-shaped or otherwise non-rectangular
(represented as multiple sub-rectangles from group
placement):

1. **Partition macros across sub-rectangles**: assign each
   macro to one sub-rectangle based on connectivity and
   spatial proximity. Each macro must fit entirely within
   its assigned sub-rectangle.
2. **Run the rectangular arithmetic check independently**
   on each sub-rectangle with its assigned macros.
3. **Document the partition**:
   ```
   Group X is rectilinear (L-shaped):
     Sub-rect A (W x H): macros [...] -> PASS/FAIL
     Sub-rect B (W x H): macros [...] -> PASS/FAIL
   ```
4. **Dead zone check**: verify that no proposed macro
   position overlaps any dead zone within or adjacent to
   the group.
5. All sub-rectangles must PASS for the group to PASS.
5. Must account for:
   - Vertical stacking rules (same width, 2-4 per stack)
   - B2B constraints (same height, exactly 2 per pair)
   - IO keepout distances (2x channel on boundary,
     3-5x interior)
   - Channel spacing between non-abutted stacks
   - **IO-dense boundaries**: groups adjacent to dense IO
     clusters require **2x channel width** (see
     GROUP_PLACEMENT.md Step 1, IO congestion awareness).
     Use the doubled value in the arithmetic check for
     edges facing those clusters.

---

## Step 3: Fallback if FAIL

If the arithmetic feasibility check fails:
1. Reduce channel widths (try half the configured Channel
   Width value; keep the same units as the input data —
   never assume microns).
2. Change stacking strategy (more B2B pairs, taller
   stacks).
3. Request group resize from the group placement engine.
4. Document which fallback was applied and re-run the
   arithmetic check.

Do NOT proceed to macro placement until PASS.

---

## Output

- **Feasibility report**: PASS/FAIL per group with full
  arithmetic details.
- **Macro placement plan**: proposed column layout, stacking
  assignments, channel allocations, and IO keepout margins
  for each group that passed.
