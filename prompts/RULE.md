# Macro Placement Rules

Shared placement rules referenced by FEASIBILITY.md,
MACRO_REF_PLACEMENT.md, and MACRO_VALIDATION.md. All macro
placement must comply with every rule below.

---

## Vertical Stacking

- Stack 2-4 macros with **same width** vertically (sharing
  a horizontal edge).
- **Same width is REQUIRED**: never vertically stack macros
  of different widths. Different widths create jagged edges
  that fragment routing channels and waste standard cell
  area.
- **Zero spacing** between macros within the same vertical
  stack.
- **Channel spacing between stacks**: when placing multiple
  vertical stacks in the same column, leave channel-width
  spacing between consecutive stacks for routing access to
  pins on top/bottom edges.
- Stacking reduces channel count and consolidates
  whitespace, increasing usable standard-cell area.

---

## Back-to-Back (Horizontal) Stacking

- Place exactly **2 macros** side-by-side with **zero
  spacing**, sharing a vertical edge. B2B is strictly a
  pair; never chain 3+ macros horizontally with zero spacing
  (the middle macro's pins would be blocked on both sides).
- **Same height is REQUIRED**: never place macros of
  different heights back-to-back.
- Valid orientation pairs: R0+MY, MX+R180. Also R0+R180,
  MX+MY when all macro pins are on the left side only in R0
  orientation. Pins face outward on both sides.
- **INVALID combinations** (will block pins): R0+R0,
  MY+MY, R0+MX, MY+R180, or any pairing where pins face the
  same direction.
- **B2B boundary constraint**: pins face outward on BOTH
  ends of a B2B pair. If either outward-facing pin edge
  would face a boundary (core or group), that placement is
  INVALID because it blocks pin access. B2B pairs can only
  be placed along a boundary when the boundary is parallel
  to the shared B2B edge (both macros' non-pin edges face
  the boundary). B2B pairs cannot be placed where the
  boundary is perpendicular to the shared edge.
- **B2B pairs CANNOT snap to corners**: a vertical stack
  with uniform orientation can snap to a corner (pins face
  away from both corner boundaries). A B2B pair cannot
  because one macro's outward-facing pins will always face
  a boundary edge.

---

## Channel Spacing

- Maintain **channel width** spacing between macro stacks
  that are NOT back-to-back or vertically abutted.
- Minimize horizontal channels: stack macros (zero spacing)
  wherever possible to reduce channel count.
- **Prefer fewer, wider horizontal channels** over many
  small ones.

---

## Boundary Alignment

- Align macro **non-pin edges** (edges without signal pins)
  flush against boundaries (core or group). This consumes
  no standard cell area and maximizes contiguous logic
  space.
- **Pin edges MUST face logic or channels**: pin edges must
  face open routing channels or standard cell logic areas.
  A pin edge facing a boundary blocks signal routing and is
  always wrong.
- When placing a macro at a boundary, check which edges
  have pins and orient the macro so pin edges face inward
  (toward logic) and non-pin edges face outward (toward
  boundary).
- **Rectilinear boundaries**: for rectilinear cores or
  groups (represented as a union of rectangles), each
  straight segment of the outer polygon perimeter is a
  valid snapping edge. Apply the same non-pin-edge-flush
  rule to each segment. A macro snapped to an edge near
  a concave corner must NOT overhang into a dead zone.

---

## Boundary Snapping Priority

**PRIMARY PLACEMENT PRINCIPLE**: boundary occupation is
NOT a post-placement snap -- it is the placement strategy.
Identify boundary slots first, assign macros to them,
then handle remaining macros in the interior. This
maximizes contiguous central white space.

Macros should be placed at boundaries, not floating in the
interior. The priority order applies to both corners and
edges:

1. **Core boundary** (highest priority): core corners
   first, then core edges. These consume no standard cell
   area.
2. **Group boundary**: group edges adjacent to other
   groups.
3. **Interior** (lowest priority): only when boundaries
   are fully occupied or IO keepout prevents boundary
   placement.

Corner-specific rules:
- Only vertical stacks can snap to corners — orient so
  pins face away from both corner boundaries (toward
  logic).
- B2B pairs CANNOT snap to corners.
- Skip corners where IOs are within 2x channel width.
- **Rectilinear corners**: only **convex** corners (outer
  corners of the polygon) are valid for corner snapping.
  **Concave** corners (inner corners at L/T notches)
  are NOT valid — a macro at a concave corner would have
  pins blocked by the inward-facing boundary edges.
  Treat concave corners as interior positions.

Edge-specific rules:
- Non-pin edges flush against the boundary.
- Pin edges face inward (toward logic/channels).
- Core edges are preferred over group edges because they
  are fixed (group edges may shift during iteration).

---

## IO Keepout

- A macro placed on a boundary edge must NOT block any IO
  pin on that edge.
- **Macros ON the boundary** (same edge as IOs): closest
  macro edge must be at least **2x channel width** from the
  nearest IO pin on that edge.
- **Macros NOT on the boundary** (interior, near IOs):
  must maintain **3x-5x channel width** clearance from all
  IO pins.

---

## No Small Islands

- Macro placement must NOT create small isolated standard
  cell areas. Place macros on edges of core or group
  boundaries to maximize contiguous logic area.

---

## White Space Roundness

- Free areas should be compact and convex, not thin slivers
  or narrow corridors.
- Metric: `roundness = area / (perimeter^2 / (4 * pi))`.
- **Flag any free area with roundness < 0.3**.

---

## Pin Accessibility

- Pins should face toward logic (interior), not be blocked
  by other macros or boundaries.
- For back-to-back stacking, pins face outward on both
  sides.

---

## Dead Zone Avoidance (Rectilinear Designs)

- For rectilinear cores or groups, **dead zones** are
  areas inside the bounding box but outside the actual
  polygon (e.g., the cutout corner of an L-shape).
- **No macro may overlap a dead zone**: every corner of
  every macro must lie within the core polygon.
- Dead zones are identified by the parser (Phase 1) and
  passed to all subsequent phases.
- For rectangular designs this rule is trivially
  satisfied (no dead zones exist).

---

## Connectivity-Aware Ordering

- Among macros of similar size, place highly connected
  macro pairs adjacent to each other.
- "Highly connected" means macros sharing many nets through
  common standard cell logic.
- Use the intra-group net count between macro pairs to
  break ties in size-based ordering.

---

## Stacking Rules Summary

| Type | Match | Max | Spacing | Orient |
|------|-------|-----|---------|--------|
| Vert | Same W | 2-4 | Zero; channel btwn | Same (R0, etc) |
| B2B | Same H | 2 | Zero | R0+MY, MX+R180, R0+R180, MX+MY |
| Adj | Any | Any | Channel width | Any (pin ok) |

- **Vert** = vertical stack. **B2B** = back-to-back.
  **Adj** = adjacent (non-abutted).
- B2B pairs CANNOT snap to corners.
