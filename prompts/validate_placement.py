#!/usr/bin/env python3
"""
Design-agnostic macro placement validation script.
Implements all 26 checklist items (macro_completeness + 25 placement
checks) from MACRO_VALIDATION.md.

Usage:
    python3 validate_placement.py <design_dir> <run_dir> <channel_width> [iteration]

    design_dir:    path containing <design>_macro.csv, _floorplan.csv, etc.
    run_dir:       path containing temp/phase5_placement.json and macro_place/
    channel_width: channel spacing in microns (e.g., 20)
    iteration:     optional iteration number (e.g., 1, 2, 3). When provided,
                   output files are prefixed with NN_ (e.g., 01_validation_audit.json)
                   and unprefixed copies are maintained for backward compatibility.

Outputs:
    <run_dir>/macro_place/[NN_]validation_audit.json
    <run_dir>/macro_place/[NN_]audit_placement.png
    <run_dir>/macro_place/[NN_]audit_whitespace.png
    <run_dir>/macro_place/[NN_]whitespace_feedback.md
    <run_dir>/macro_place/placement_history.json (appended each iteration)
"""

import csv
import json
import math
import os
import shutil
import sys
import time
from collections import defaultdict

import numpy as np

try:
    from scipy.ndimage import label as _scipy_label
except ImportError:
    _scipy_label = None

# ============================================================
# ARGUMENT PARSING
# ============================================================
# Positional: <design_dir> <run_dir> <channel_width> [iteration]
# Optional flags (anywhere): --no-viz  (skip diagnostic PNG generation)
NO_VIZ = False
_argv = []
for a in sys.argv[1:]:
    if a == "--no-viz":
        NO_VIZ = True
    else:
        _argv.append(a)

if len(_argv) < 3:
    print("Usage: python3 validate_placement.py <design_dir> "
          "<run_dir> <channel_width> [iteration] [--no-viz]")
    sys.exit(1)

DESIGN_DIR = _argv[0]
RUN_DIR = _argv[1]
CHANNEL_WIDTH = float(_argv[2])
ITERATION = int(_argv[3]) if len(_argv) > 3 else None

# Max number of macros allowed in a single vertical stack (same-x, same-width,
# y-adjacent chain). Tall stacks hurt routing channel width and power grid,
# so we flag anything taller than this as a violation.
MAX_VSTACK_HEIGHT = 4

# Per-check timing accumulator; emitted to report JSON and stdout at end.
timings = {}
t_total_start = time.perf_counter()


def iter_fname(base, iteration=ITERATION):
    """Return 'NN_base' if iteration is set, else 'base'."""
    if iteration is not None:
        return f"{iteration:02d}_{base}"
    return base

# ============================================================
# AUTO-DISCOVER DESIGN NAME FROM CSV FILES
# ============================================================
design_name = None
for f in os.listdir(DESIGN_DIR):
    if f.endswith("_floorplan.csv"):
        design_name = f.replace("_floorplan.csv", "")
        break
if not design_name:
    # Fallback: try _macro.csv
    for f in os.listdir(DESIGN_DIR):
        if f.endswith("_macro.csv"):
            design_name = f.replace("_macro.csv", "")
            break
if not design_name:
    print("ERROR: Cannot detect design name from CSV files in "
          f"{DESIGN_DIR}")
    sys.exit(1)

print(f"Design: {design_name}")
print(f"Design Dir: {DESIGN_DIR}")
print(f"Run Dir: {RUN_DIR}")
print(f"Channel Width: {CHANNEL_WIDTH} um")
print("=" * 70)

# ============================================================
# LOAD DATA
# ============================================================

# --- Floorplan (core boundary, dead zones) ---
core_rects = []  # list of sub-rectangle dicts for rectilinear cores
fp_path = os.path.join(DESIGN_DIR, f"{design_name}_floorplan.csv")
with open(fp_path) as f:
    for row in csv.DictReader(f):
        t = row["Type"].strip()
        if t.startswith("core"):
            core_rects.append({
                "llx": float(row["llx"]), "lly": float(row["lly"]),
                "urx": float(row["urx"]), "ury": float(row["ury"]),
            })

if not core_rects:
    print("ERROR: No core boundary found in floorplan CSV")
    sys.exit(1)

is_rectilinear = len(core_rects) > 1

# Bounding box of union of all core sub-rectangles
CORE_LLX = min(r["llx"] for r in core_rects)
CORE_LLY = min(r["lly"] for r in core_rects)
CORE_URX = max(r["urx"] for r in core_rects)
CORE_URY = max(r["ury"] for r in core_rects)
CORE_W = CORE_URX - CORE_LLX
CORE_H = CORE_URY - CORE_LLY

# Actual area = sum of sub-rectangle areas (not bbox area)
core_actual_area = sum(
    (r["urx"] - r["llx"]) * (r["ury"] - r["lly"]) for r in core_rects)

# Backward compat: single dict with bounding box
core = {
    "llx": CORE_LLX, "lly": CORE_LLY,
    "urx": CORE_URX, "ury": CORE_URY,
}

print(f"Core: ({CORE_LLX}, {CORE_LLY}) -> ({CORE_URX}, {CORE_URY})")
if is_rectilinear:
    print(f"  Rectilinear core: {len(core_rects)} sub-rectangles, "
          f"actual_area={core_actual_area:.0f}um² "
          f"(bbox_area={CORE_W * CORE_H:.0f}um²)")

# --- Master dimensions ---
masters = {}
master_path = os.path.join(DESIGN_DIR, f"{design_name}_master.csv")
with open(master_path) as f:
    for row in csv.DictReader(f):
        masters[row["Master"].strip()] = {
            "width": float(row["Width"]),
            "height": float(row["Height"]),
        }

# --- Master pins (relative to origin in R0) ---
master_pins = defaultdict(list)
pin_path = os.path.join(DESIGN_DIR, f"{design_name}_master_pin.csv")
with open(pin_path) as f:
    for row in csv.DictReader(f):
        master_pins[row["Master"].strip()].append({
            "pin": row["Pin"].strip(),
            "x": float(row["X"]),
            "y": float(row["Y"]),
        })

# --- Macro instances (for master lookup) ---
macro_info = {}
macro_path = os.path.join(DESIGN_DIR, f"{design_name}_macro.csv")
with open(macro_path) as f:
    for row in csv.DictReader(f):
        name = row["Name"].strip()
        master = row["Master"].strip()
        macro_info[name] = {
            "master": master,
            "width": float(row["Width"]),
            "height": float(row["Height"]),
        }

# --- IO positions ---
ios = []
io_path = os.path.join(DESIGN_DIR, f"{design_name}_io.csv")
with open(io_path) as f:
    for row in csv.DictReader(f):
        ios.append({
            "name": row["Name"].strip(),
            "x": float(row["X"]),
            "y": float(row["Y"]),
        })

# --- Placement (phase5_placement.json) ---
placement_path = os.path.join(RUN_DIR, "temp", "phase5_placement.json")
with open(placement_path) as f:
    raw_placement = json.load(f)

# Accept both shapes the pipeline emits:
#   flat   : {macro_name: {llx, lly, orient, ...}, ...}
#   nested : {"macros": {macro_name: {...}, ...}, "groups": {...}}
# Detect nested only when "macros" is itself a dict-of-dicts (every
# value is a dict). A flat JSON whose macro happens to be named
# "macros" would have a dict value but with float fields like "llx"
# at the first level; the dict-of-dicts guard rejects that case.
if (isinstance(raw_placement, dict)
        and "macros" in raw_placement
        and isinstance(raw_placement["macros"], dict)
        and all(isinstance(v, dict)
                for v in raw_placement["macros"].values())):
    raw_placement = raw_placement["macros"]

# Build placed macro rectangles with dimensions from macro_info
macros = {}
unmatched = []
for name, d in raw_placement.items():
    if name in macro_info:
        w = macro_info[name]["width"]
        h = macro_info[name]["height"]
    else:
        # Try matching by suffix (placement may use shortened names)
        matched = None
        for full_name in macro_info:
            if full_name.endswith(name) or name.endswith(full_name):
                matched = full_name
                break
        if matched:
            w = macro_info[matched]["width"]
            h = macro_info[matched]["height"]
        else:
            unmatched.append(name)
            continue

    llx, lly = d["llx"], d["lly"]
    orient = d["orient"]
    macros[name] = {
        "llx": llx, "lly": lly,
        "urx": llx + w, "ury": lly + h,
        "width": w, "height": h,
        "orient": orient,
        "master": macro_info.get(name, {}).get("master", ""),
    }

if unmatched:
    print(f"WARNING: {len(unmatched)} macros not matched to master: "
          f"{unmatched[:5]}...")

print(f"Loaded: {len(macros)} macros, {len(ios)} IOs, "
      f"{len(masters)} masters")
print("=" * 70)

names = sorted(macros.keys())

# --- Pre-build NumPy arrays for vectorized checks ---
N = len(names)
if N > 0:
    m_llx = np.array([macros[n]["llx"] for n in names], dtype=float)
    m_lly = np.array([macros[n]["lly"] for n in names], dtype=float)
    m_urx = np.array([macros[n]["urx"] for n in names], dtype=float)
    m_ury = np.array([macros[n]["ury"] for n in names], dtype=float)
    m_w   = np.array([macros[n]["width"]  for n in names], dtype=float)
    m_h   = np.array([macros[n]["height"] for n in names], dtype=float)
else:
    m_llx = m_lly = m_urx = m_ury = m_w = m_h = np.array([], dtype=float)

M = len(ios)
if M > 0:
    io_x = np.array([io["x"] for io in ios], dtype=float)
    io_y = np.array([io["y"] for io in ios], dtype=float)
else:
    io_x = io_y = np.array([], dtype=float)

# ============================================================
# RECTILINEAR CORE HELPERS
# ============================================================


def compute_dead_zones(rects, bbox_llx, bbox_lly, bbox_urx, bbox_ury):
    """Find bbox regions outside the union of sub-rectangles.

    Uses Y-slab sweep: slice the bbox at every unique Y coordinate from
    the sub-rectangles, then within each slab find X intervals not covered.
    Returns list of (llx, lly, urx, ury) tuples.
    """
    if len(rects) <= 1:
        return []

    # Collect unique Y breakpoints
    ys = sorted(set(
        [bbox_lly, bbox_ury] +
        [r["lly"] for r in rects] + [r["ury"] for r in rects]))

    dead = []
    for k in range(len(ys) - 1):
        slab_lly = ys[k]
        slab_ury = ys[k + 1]
        if slab_ury - slab_lly < 1e-6:
            continue
        # Find X intervals covered by rects in this slab
        covered = []
        for r in rects:
            if r["lly"] <= slab_lly + 1e-6 and r["ury"] >= slab_ury - 1e-6:
                covered.append((r["llx"], r["urx"]))
        covered.sort()
        # Merge overlapping intervals
        merged = []
        for s, e in covered:
            if merged and s <= merged[-1][1] + 1e-6:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        # Gaps between bbox_llx..bbox_urx not in merged = dead zones
        pos = bbox_llx
        for s, e in merged:
            if s > pos + 1e-6:
                dead.append((pos, slab_lly, s, slab_ury))
            pos = max(pos, e)
        if pos < bbox_urx - 1e-6:
            dead.append((pos, slab_lly, bbox_urx, slab_ury))

    # Merge adjacent dead zones with same X extents
    if dead:
        merged_dead = [dead[0]]
        for dz in dead[1:]:
            prev = merged_dead[-1]
            if (abs(dz[0] - prev[0]) < 1e-6 and
                    abs(dz[2] - prev[2]) < 1e-6 and
                    abs(dz[1] - prev[3]) < 1e-6):
                merged_dead[-1] = (prev[0], prev[1], prev[2], dz[3])
            else:
                merged_dead.append(dz)
        dead = merged_dead

    return dead


def find_polygon_edges(rects):
    """Find outer boundary segments of the union of rectangles.

    Returns list of (x1, y1, x2, y2, orient) where orient is 'H' or 'V'.
    Segments are oriented so that the interior is to the left when walking
    from (x1,y1) to (x2,y2).
    """
    if len(rects) <= 1 and rects:
        r = rects[0]
        return [
            (r["llx"], r["lly"], r["urx"], r["lly"], "H"),  # bottom
            (r["urx"], r["lly"], r["urx"], r["ury"], "V"),  # right
            (r["urx"], r["ury"], r["llx"], r["ury"], "H"),  # top
            (r["llx"], r["ury"], r["llx"], r["lly"], "V"),  # left
        ]

    # Sweep-based approach: collect all horizontal and vertical segments,
    # count contributions, keep segments on the boundary (odd count = boundary)
    from collections import Counter

    h_segments = Counter()  # (y, xmin, xmax, direction) - direction: +1=bottom, -1=top
    v_segments = Counter()  # (x, ymin, ymax, direction)

    for r in rects:
        llx, lly, urx, ury = r["llx"], r["lly"], r["urx"], r["ury"]
        # Bottom edge: interior above
        h_segments[(lly, llx, urx, 1)] += 1
        # Top edge: interior below
        h_segments[(ury, llx, urx, -1)] += 1
        # Left edge: interior right
        v_segments[(llx, lly, ury, 1)] += 1
        # Right edge: interior left
        v_segments[(urx, lly, ury, -1)] += 1

    edges = []

    # Horizontal edges: keep those with count == 1 (boundary)
    # Need to handle overlapping edges by sweeping along each Y level
    h_by_y = defaultdict(list)
    for (y, xmin, xmax, d), cnt in h_segments.items():
        h_by_y[y].append((xmin, xmax, d, cnt))

    for y, segs in h_by_y.items():
        # Build event-based sweep for this Y level
        events = []
        for xmin, xmax, d, cnt in segs:
            events.append((xmin, 'start', d, cnt))
            events.append((xmax, 'end', d, cnt))
        events.sort(key=lambda e: (e[0], 0 if e[1] == 'start' else 1))

        # Track net count per direction
        active = defaultdict(int)  # direction -> count
        prev_x = None
        for x, typ, d, cnt in events:
            if prev_x is not None and prev_x < x - 1e-6:
                # Check net direction: both odd means shared internal edge
                net_pos = active[1] % 2 == 1
                net_neg = active[-1] % 2 == 1
                if net_pos and not net_neg:
                    edges.append((prev_x, y, x, y, "H"))  # bottom edge, left to right
                elif net_neg and not net_pos:
                    edges.append((x, y, prev_x, y, "H"))  # top edge, right to left
                # Both odd → shared internal edge → skip
            if typ == 'start':
                active[d] += cnt
            else:
                active[d] -= cnt
            prev_x = x

    # Vertical edges: same approach
    v_by_x = defaultdict(list)
    for (x, ymin, ymax, d), cnt in v_segments.items():
        v_by_x[x].append((ymin, ymax, d, cnt))

    for x, segs in v_by_x.items():
        events = []
        for ymin, ymax, d, cnt in segs:
            events.append((ymin, 'start', d, cnt))
            events.append((ymax, 'end', d, cnt))
        events.sort(key=lambda e: (e[0], 0 if e[1] == 'start' else 1))

        active = defaultdict(int)
        prev_y = None
        for y_val, typ, d, cnt in events:
            if prev_y is not None and prev_y < y_val - 1e-6:
                net_pos = active[1] % 2 == 1
                net_neg = active[-1] % 2 == 1
                if net_pos and not net_neg:
                    edges.append((x, prev_y, x, y_val, "V"))  # left edge, bottom to top
                elif net_neg and not net_pos:
                    edges.append((x, y_val, x, prev_y, "V"))  # right edge, top to bottom
                # Both odd → shared internal edge → skip
            if typ == 'start':
                active[d] += cnt
            else:
                active[d] -= cnt
            prev_y = y_val

    return edges


def classify_corners(edges):
    """Classify vertices where polygon edges meet as convex or concave.

    Returns (convex_corners, concave_corners) as lists of (x, y) tuples.
    Convex: 1 of 4 diagonal quadrants is inside.
    Concave: 3 of 4 diagonal quadrants is inside.
    """
    # Collect vertices (endpoints of edges)
    from collections import defaultdict as dd
    vertex_edges = dd(list)
    for e in edges:
        vertex_edges[(round(e[0], 6), round(e[1], 6))].append(e)
        vertex_edges[(round(e[2], 6), round(e[3], 6))].append(e)

    eps = 0.1  # small offset for diagonal test
    convex = []
    concave = []
    seen = set()
    for (vx, vy) in vertex_edges:
        key = (round(vx, 3), round(vy, 3))
        if key in seen:
            continue
        seen.add(key)
        # Test 4 diagonal quadrants
        inside_count = sum(
            1 for dx, dy in [(-eps, -eps), (-eps, eps),
                             (eps, -eps), (eps, eps)]
            if point_in_core(vx + dx, vy + dy))
        if inside_count == 1:
            convex.append((vx, vy))
        elif inside_count == 3:
            concave.append((vx, vy))
        # inside_count == 2 means edge vertex (not a corner), skip

    return convex, concave


def point_in_core(x, y):
    """True if point is inside ANY core sub-rectangle."""
    for r in core_rects:
        if (r["llx"] - TOL <= x <= r["urx"] + TOL and
                r["lly"] - TOL <= y <= r["ury"] + TOL):
            return True
    return False


def macro_in_core(m):
    """Check if macro is fully inside the rectilinear core.

    All 4 corners must be in some sub-rectangle AND no dead zone overlap.
    """
    corners = [
        (m["llx"], m["lly"]), (m["urx"], m["lly"]),
        (m["llx"], m["ury"]), (m["urx"], m["ury"]),
    ]
    for cx, cy in corners:
        if not point_in_core(cx, cy):
            return False
    # Check dead zone overlap
    for dz in dead_zones:
        dz_r = {"llx": dz[0], "lly": dz[1], "urx": dz[2], "ury": dz[3]}
        if rect_overlap(m, dz_r):
            return False
    return True


def macro_on_boundary(m):
    """Check if macro has at least one edge flush with a polygon boundary edge."""
    for e in polygon_edges:
        x1, y1, x2, y2, orient = e
        if orient == "H":
            edge_y = y1
            edge_xmin = min(x1, x2)
            edge_xmax = max(x1, x2)
            # Macro bottom or top flush with this horizontal edge?
            if abs(m["lly"] - edge_y) < 1:
                if m["llx"] < edge_xmax - TOL and m["urx"] > edge_xmin + TOL:
                    return True
            if abs(m["ury"] - edge_y) < 1:
                if m["llx"] < edge_xmax - TOL and m["urx"] > edge_xmin + TOL:
                    return True
        else:  # V
            edge_x = x1
            edge_ymin = min(y1, y2)
            edge_ymax = max(y1, y2)
            # Macro left or right flush with this vertical edge?
            if abs(m["llx"] - edge_x) < 1:
                if m["lly"] < edge_ymax - TOL and m["ury"] > edge_ymin + TOL:
                    return True
            if abs(m["urx"] - edge_x) < 1:
                if m["lly"] < edge_ymax - TOL and m["ury"] > edge_ymin + TOL:
                    return True
    return False


def point_on_polygon_boundary(x, y):
    """Check if point lies on any outer polygon edge."""
    for e in polygon_edges:
        x1, y1, x2, y2, orient = e
        if orient == "H":
            edge_y = y1
            edge_xmin = min(x1, x2)
            edge_xmax = max(x1, x2)
            if abs(y - edge_y) < TOL and edge_xmin - TOL <= x <= edge_xmax + TOL:
                return True
        else:
            edge_x = x1
            edge_ymin = min(y1, y2)
            edge_ymax = max(y1, y2)
            if abs(x - edge_x) < TOL and edge_ymin - TOL <= y <= edge_ymax + TOL:
                return True
    return False


def min_dist_point_to_polygon_edge(x, y):
    """Minimum distance from a point to any polygon boundary edge."""
    min_d = float("inf")
    for e in polygon_edges:
        x1, y1, x2, y2, orient = e
        if orient == "H":
            edge_y = y1
            edge_xmin = min(x1, x2)
            edge_xmax = max(x1, x2)
            # Distance from point to horizontal segment
            cx = max(edge_xmin, min(x, edge_xmax))
            d = math.sqrt((x - cx) ** 2 + (y - edge_y) ** 2)
        else:
            edge_x = x1
            edge_ymin = min(y1, y2)
            edge_ymax = max(y1, y2)
            cy = max(edge_ymin, min(y, edge_ymax))
            d = math.sqrt((x - edge_x) ** 2 + (y - cy) ** 2)
        min_d = min(min_d, d)
    return min_d


# Compute rectilinear geometry right after loading
dead_zones = compute_dead_zones(core_rects, CORE_LLX, CORE_LLY,
                                CORE_URX, CORE_URY)
polygon_edges = find_polygon_edges(core_rects)

if is_rectilinear:
    print(f"  Dead zones: {len(dead_zones)}")
    for dz in dead_zones:
        print(f"    ({dz[0]:.2f},{dz[1]:.2f})->({dz[2]:.2f},{dz[3]:.2f})")
    print(f"  Polygon edges: {len(polygon_edges)}")

TOL = 0.01  # tolerance for floating point comparisons

# Classify corners (needs point_in_core which needs core_rects and TOL)
convex_corners, concave_corners = classify_corners(polygon_edges)
if is_rectilinear:
    print(f"  Convex corners: {len(convex_corners)}, "
          f"Concave corners: {len(concave_corners)}")


# ============================================================
# BOUNDARY GAP UTILITY FUNCTIONS
# ============================================================

def find_polygon_edge_gaps(poly_edges, macros_dict):
    """Find uncovered segments along each polygon boundary edge."""
    gap_info = []  # list of (edge_tuple, gaps)
    for pe in poly_edges:
        px1, py1, px2, py2, porient = pe
        if porient == "H":
            edge_y = py1
            edge_min = min(px1, px2)
            edge_max = max(px1, px2)
            # Find macros flush with this horizontal edge
            covered = sorted(
                [(m["llx"], m["urx"])
                 for m in macros_dict.values()
                 if ((abs(m["lly"] - edge_y) < 1 or
                      abs(m["ury"] - edge_y) < 1) and
                     m["llx"] < edge_max - TOL and
                     m["urx"] > edge_min + TOL)])
        else:  # V
            edge_x = px1
            edge_min = min(py1, py2)
            edge_max = max(py1, py2)
            covered = sorted(
                [(m["lly"], m["ury"])
                 for m in macros_dict.values()
                 if ((abs(m["llx"] - edge_x) < 1 or
                      abs(m["urx"] - edge_x) < 1) and
                     m["lly"] < edge_max - TOL and
                     m["ury"] > edge_min + TOL)])
        # Compute gaps
        gaps = []
        pos = edge_min
        for s, e in covered:
            cs = max(s, edge_min)
            ce = min(e, edge_max)
            if cs > pos + TOL:
                gaps.append((pos, cs))
            pos = max(pos, ce)
        if pos < edge_max - TOL:
            gaps.append((pos, edge_max))
        if gaps:
            gap_info.append((pe, gaps))
    return gap_info


def compute_io_keepout_on_edge(pe, io_list, radius):
    """Return sorted list of (start, end) keepout intervals on edge."""
    px1, py1, px2, py2, porient = pe
    intervals = []
    if porient == "H":
        edge_y = py1
        edge_min = min(px1, px2)
        edge_max = max(px1, px2)
        for io in io_list:
            # IO is near this horizontal edge?
            if abs(io["y"] - edge_y) < radius:
                lo = max(edge_min, io["x"] - radius)
                hi = min(edge_max, io["x"] + radius)
                if hi > lo:
                    intervals.append((lo, hi))
    else:  # V
        edge_x = px1
        edge_min = min(py1, py2)
        edge_max = max(py1, py2)
        for io in io_list:
            if abs(io["x"] - edge_x) < radius:
                lo = max(edge_min, io["y"] - radius)
                hi = min(edge_max, io["y"] + radius)
                if hi > lo:
                    intervals.append((lo, hi))
    # Merge overlapping intervals
    intervals.sort()
    merged = []
    for s, e in intervals:
        if merged and s <= merged[-1][1] + TOL:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def subtract_intervals(gap_start, gap_end, keepouts):
    """Subtract keepout intervals from a gap, return remaining segments."""
    remaining = [(gap_start, gap_end)]
    for ks, ke in keepouts:
        new_remaining = []
        for rs, re in remaining:
            if ke <= rs + TOL or ks >= re - TOL:
                new_remaining.append((rs, re))
            else:
                if ks > rs + TOL:
                    new_remaining.append((rs, ks))
                if ke < re - TOL:
                    new_remaining.append((ke, re))
        remaining = new_remaining
    return remaining


# ============================================================
# HELPER FUNCTIONS
# ============================================================

def rect_overlap(a, b):
    """Check if two macro dicts overlap (with tolerance)."""
    return not (a["urx"] <= b["llx"] + TOL or
                b["urx"] <= a["llx"] + TOL or
                a["ury"] <= b["lly"] + TOL or
                b["ury"] <= a["lly"] + TOL)


def point_in_rect(px, py, r):
    """Check if point is inside macro rectangle."""
    return (r["llx"] - TOL <= px <= r["urx"] + TOL and
            r["lly"] - TOL <= py <= r["ury"] + TOL)


def min_dist_point_to_rect(px, py, r):
    """Minimum distance from point to rectangle boundary."""
    dx = max(r["llx"] - px, 0, px - r["urx"])
    dy = max(r["lly"] - py, 0, py - r["ury"])
    return math.sqrt(dx * dx + dy * dy)


def get_pin_side(master_name, orient):
    """Determine which side(s) pins are on after orientation.

    Analyzes master pin positions to find the dominant pin edge.
    Returns: 'LEFT', 'RIGHT', 'TOP', 'BOTTOM', or 'MULTI'
    """
    pins = master_pins.get(master_name, [])
    if not pins:
        return "UNKNOWN"

    mw = masters.get(master_name, {}).get("width", 1)
    mh = masters.get(master_name, {}).get("height", 1)

    # Count pins near each edge (in R0 orientation)
    edge_tol = min(mw, mh) * 0.1
    left = sum(1 for p in pins if p["x"] < edge_tol)
    right = sum(1 for p in pins if p["x"] > mw - edge_tol)
    bottom = sum(1 for p in pins if p["y"] < edge_tol)
    top = sum(1 for p in pins if p["y"] > mh - edge_tol)

    # Dominant edge in R0
    counts = {"LEFT": left, "RIGHT": right,
              "BOTTOM": bottom, "TOP": top}
    r0_side = max(counts, key=counts.get)

    if counts[r0_side] == 0:
        return "UNKNOWN"

    # Transform pin side based on orientation
    orient_map = {
        "R0": {"LEFT": "LEFT", "RIGHT": "RIGHT",
               "TOP": "TOP", "BOTTOM": "BOTTOM"},
        "MY": {"LEFT": "RIGHT", "RIGHT": "LEFT",
               "TOP": "TOP", "BOTTOM": "BOTTOM"},
        "MX": {"LEFT": "LEFT", "RIGHT": "RIGHT",
               "TOP": "BOTTOM", "BOTTOM": "TOP"},
        "R180": {"LEFT": "RIGHT", "RIGHT": "LEFT",
                 "TOP": "BOTTOM", "BOTTOM": "TOP"},
    }
    return orient_map.get(orient, orient_map["R0"]).get(r0_side, r0_side)


def get_transformed_pins(name):
    """Get absolute pin positions for a placed macro."""
    m = macros[name]
    master = m["master"]
    if not master:
        # Try to get master from macro_info
        master = macro_info.get(name, {}).get("master", "")
    pins = master_pins.get(master, [])
    mw = masters.get(master, {}).get("width", m["width"])
    mh = masters.get(master, {}).get("height", m["height"])
    orient = m["orient"]
    result = []
    for p in pins:
        px, py = p["x"], p["y"]
        # Apply orientation transform
        if orient == "R0":
            tx, ty = px, py
        elif orient == "MY":
            tx, ty = mw - px, py
        elif orient == "MX":
            tx, ty = px, mh - py
        elif orient == "R180":
            tx, ty = mw - px, mh - py
        else:
            tx, ty = px, py
        # Translate to global coordinates
        result.append((m["llx"] + tx, m["lly"] + ty, p["pin"]))
    return result


def compute_whitespace_grid():
    """Build occupancy grid and return grid metadata + occupied array.

    Returns (nx, ny, cell_w, cell_h, occupied) where occupied[i, j]
    is True if the cell is covered by a macro.
    """
    grid_size = max(CORE_W, CORE_H) / 100  # ~100x100 grid
    nx = max(1, int(CORE_W / grid_size))
    ny = max(1, int(CORE_H / grid_size))
    cell_w = CORE_W / nx
    cell_h = CORE_H / ny

    occupied = np.zeros((nx, ny), dtype=bool)
    for m in macros.values():
        x0 = max(0, int((m["llx"] - CORE_LLX) / cell_w))
        x1 = min(nx, int(math.ceil((m["urx"] - CORE_LLX) / cell_w)))
        y0 = max(0, int((m["lly"] - CORE_LLY) / cell_h))
        y1 = min(ny, int(math.ceil((m["ury"] - CORE_LLY) / cell_h)))
        occupied[x0:x1, y0:y1] = True

    # Mark dead zone cells as occupied (not usable free space)
    for dz in dead_zones:
        x0 = max(0, int((dz[0] - CORE_LLX) / cell_w))
        x1 = min(nx, int(math.ceil((dz[2] - CORE_LLX) / cell_w)))
        y0 = max(0, int((dz[1] - CORE_LLY) / cell_h))
        y1 = min(ny, int(math.ceil((dz[3] - CORE_LLY) / cell_h)))
        occupied[x0:x1, y0:y1] = True

    return nx, ny, cell_w, cell_h, occupied


def compute_whitespace_roundness():
    """Compute roundness of free (non-macro) areas.

    Roundness = 4 * pi * area / perimeter^2
    For a perfect circle = 1.0, for a square = pi/4 ~ 0.785

    Fast path: scipy.ndimage.label (C-accelerated connected components).
    Fallback: pure-Python BFS if scipy is unavailable.
    """
    nx, ny, cell_w, cell_h, occupied = compute_whitespace_grid()

    # --- scipy fast path ---
    if _scipy_label is not None:
        labeled, num_features = _scipy_label(~occupied)
        padded_occ = np.pad(occupied, 1, constant_values=True)
        # Perimeter contribution per cell = number of occupied or OOB
        # neighbours among (N,S,E,W).
        neighbour_occ_sum = np.zeros_like(occupied, dtype=np.int32)
        for di, dj in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
            shifted = np.roll(np.roll(padded_occ, di, axis=0),
                              dj, axis=1)[1:-1, 1:-1]
            neighbour_occ_sum += shifted.astype(np.int32)
        components = []
        for comp_id in range(1, num_features + 1):
            cells_mask = labeled == comp_id
            num_cells = int(cells_mask.sum())
            if num_cells == 0:
                continue
            area = num_cells * cell_w * cell_h
            perimeter = int((cells_mask * neighbour_occ_sum).sum())
            perim_um = perimeter * ((cell_w + cell_h) / 2)
            roundness = (4 * math.pi * area / (perim_um ** 2)
                         if perim_um > 0 else 0)
            ci, cj = np.where(cells_mask)
            components.append({
                "area": area,
                "perimeter": perim_um,
                "roundness": round(roundness, 3),
                "cells": num_cells,
                "grid_cells": list(zip(ci.tolist(), cj.tolist())),
                "centroid_x": round(
                    CORE_LLX + float(ci.mean()) * cell_w + cell_w / 2, 1),
                "centroid_y": round(
                    CORE_LLY + float(cj.mean()) * cell_h + cell_h / 2, 1),
            })
        return sorted(components, key=lambda c: -c["area"])

    # --- pure-Python BFS fallback ---
    occupied_list = [[bool(occupied[i, j]) for j in range(ny)]
                     for i in range(nx)]
    visited = [[False] * ny for _ in range(nx)]
    components = []

    def bfs(si, sj):
        queue = [(si, sj)]
        visited[si][sj] = True
        cells = []
        perimeter = 0
        while queue:
            ci, cj = queue.pop(0)
            cells.append((ci, cj))
            for di, dj in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
                ni, nj = ci + di, cj + dj
                if 0 <= ni < nx and 0 <= nj < ny:
                    if (not occupied_list[ni][nj]
                            and not visited[ni][nj]):
                        visited[ni][nj] = True
                        queue.append((ni, nj))
                    elif occupied_list[ni][nj]:
                        perimeter += 1
                else:
                    perimeter += 1  # core boundary edge
        return cells, perimeter

    for i in range(nx):
        for j in range(ny):
            if not occupied_list[i][j] and not visited[i][j]:
                cells, perim = bfs(i, j)
                area = len(cells) * cell_w * cell_h
                perim_um = perim * ((cell_w + cell_h) / 2)
                if perim_um > 0 and area > 0:
                    roundness = 4 * math.pi * area / (perim_um ** 2)
                else:
                    roundness = 0
                components.append({
                    "area": area,
                    "perimeter": perim_um,
                    "roundness": round(roundness, 3),
                    "cells": len(cells),
                    "grid_cells": cells,  # keep for visualization
                    "centroid_x": round(
                        CORE_LLX + sum(c[0] for c in cells)
                        / len(cells) * cell_w + cell_w / 2, 1),
                    "centroid_y": round(
                        CORE_LLY + sum(c[1] for c in cells)
                        / len(cells) * cell_h + cell_h / 2, 1),
                })

    return sorted(components, key=lambda c: -c["area"])


# ============================================================
# 24 MANDATORY CHECKS
# ============================================================
results = {}

# --- Pre-compute IO-to-macro minimum distance matrix (N x M) ---
# Reused by checks 3 (io_keepout_boundary), 4 (io_keepout_interior),
# and 24 (post_merge_io_clearance). Distance is min-distance from IO
# point to macro rectangle; 0 if IO is inside the macro.
if N > 0 and M > 0:
    _dx = np.maximum(m_llx[:, None] - io_x[None, :],
                     io_x[None, :] - m_urx[:, None])
    _dx = np.maximum(_dx, 0.0)
    _dy = np.maximum(m_lly[:, None] - io_y[None, :],
                     io_y[None, :] - m_ury[:, None])
    _dy = np.maximum(_dy, 0.0)
    io_macro_dist = np.sqrt(_dx ** 2 + _dy ** 2)  # shape (N, M)
else:
    io_macro_dist = np.zeros((0, 0), dtype=float)

# ---- 0. macro_completeness ----
t0 = time.perf_counter()
print("Check  0/26: macro_completeness")
expected_names = set(macro_info.keys())
placed_names = set(macros.keys())
raw_placed_names = set(raw_placement.keys())
missing_macros = sorted(expected_names - placed_names)
extra_macros = sorted(raw_placed_names - expected_names)
completeness_issues = []
if missing_macros:
    completeness_issues.append(
        f"{len(missing_macros)} missing: {missing_macros[:5]}")
if extra_macros:
    completeness_issues.append(
        f"{len(extra_macros)} extra/unrecognized: {extra_macros[:5]}")
results["macro_completeness"] = {
    "pass": len(missing_macros) == 0 and len(extra_macros) == 0,
    "detail": f"{len(placed_names)}/{len(expected_names)} macros placed"
              + (f"; {'; '.join(completeness_issues)}"
                 if completeness_issues else ""),
}
timings["macro_completeness"] = time.perf_counter() - t0

# ---- 1. no_macro_macro_overlaps ----
t0 = time.perf_counter()
print("Check  1/26: no_macro_macro_overlaps")
overlaps = []
if N > 1:
    # Pairs overlap when each rectangle strictly contains area in common.
    # Preserve CUR's TOL-tolerant semantics: touching or sub-TOL overlap
    # is treated as non-overlapping.
    ov = ((m_llx[:, None] < m_urx[None, :] - TOL) &
          (m_urx[:, None] > m_llx[None, :] + TOL) &
          (m_lly[:, None] < m_ury[None, :] - TOL) &
          (m_ury[:, None] > m_lly[None, :] + TOL))
    np.fill_diagonal(ov, False)
    oi, oj = np.where(np.triu(ov, k=1))
    overlaps = [f"{names[i]} x {names[j]}" for i, j in zip(oi, oj)]
results["no_macro_macro_overlaps"] = {
    "pass": len(overlaps) == 0,
    "detail": f"{len(overlaps)} overlaps"
             + (f": {overlaps[:3]}" if overlaps else ""),
}
timings["no_macro_macro_overlaps"] = time.perf_counter() - t0

# ---- 2. no_macro_io_overlaps ----
t0 = time.perf_counter()
print("Check  2/26: no_macro_io_overlaps")
io_overlaps = []
if N > 0 and M > 0:
    inside = ((io_x[None, :] >= m_llx[:, None] - TOL) &
              (io_x[None, :] <= m_urx[:, None] + TOL) &
              (io_y[None, :] >= m_lly[:, None] - TOL) &
              (io_y[None, :] <= m_ury[:, None] + TOL))
    mi, ii = np.where(inside)
    io_overlaps = [f"{names[int(a)]} covers IO {ios[int(b)]['name']}"
                   for a, b in zip(mi, ii)]
results["no_macro_io_overlaps"] = {
    "pass": len(io_overlaps) == 0,
    "detail": f"{len(io_overlaps)} macro-IO overlaps"
             + (f": {io_overlaps[:3]}" if io_overlaps else ""),
}
timings["no_macro_io_overlaps"] = time.perf_counter() - t0

# ---- 3. io_keepout_boundary ----
t0 = time.perf_counter()
print("Check  3/26: io_keepout_boundary")
boundary_io_violations = []
keepout_boundary = 2 * CHANNEL_WIDTH
if N > 0 and M > 0:
    on_bnd = np.array([macro_on_boundary(macros[n]) for n in names],
                      dtype=bool)
    if on_bnd.any():
        rows = np.where(on_bnd)[0]
        dists = io_macro_dist[rows]  # (n_on_bnd, M)
        mask = (dists < keepout_boundary - TOL) & (dists > TOL)
        for ri, ii in zip(*np.where(mask)):
            gi = int(rows[ri])
            ii = int(ii)
            boundary_io_violations.append(
                f"{names[gi]} dist={dists[ri, ii]:.1f}um to "
                f"IO {ios[ii]['name']} (need>={keepout_boundary})")
results["io_keepout_boundary"] = {
    "pass": len(boundary_io_violations) == 0,
    "detail": f"{len(boundary_io_violations)} violations"
             + (f": {boundary_io_violations[:3]}"
                if boundary_io_violations else ""),
}
timings["io_keepout_boundary"] = time.perf_counter() - t0

# ---- 4. io_keepout_interior ----
t0 = time.perf_counter()
print("Check  4/26: io_keepout_interior")
interior_io_violations = []
keepout_interior = 3 * CHANNEL_WIDTH
if N > 0 and M > 0:
    # Reuse on_bnd from check 3
    interior_rows = np.where(~on_bnd)[0]
    if interior_rows.size > 0:
        dists = io_macro_dist[interior_rows]
        mask = (dists < keepout_interior - TOL) & (dists > TOL)
        for ri, ii in zip(*np.where(mask)):
            gi = int(interior_rows[ri])
            ii = int(ii)
            interior_io_violations.append(
                f"{names[gi]} dist={dists[ri, ii]:.1f}um to "
                f"IO {ios[ii]['name']} (need>={keepout_interior})")
results["io_keepout_interior"] = {
    "pass": len(interior_io_violations) == 0,
    "detail": f"{len(interior_io_violations)} violations"
             + (f": {interior_io_violations[:3]}"
                if interior_io_violations else ""),
}
timings["io_keepout_interior"] = time.perf_counter() - t0

# ---- 5. within_core ----
t0 = time.perf_counter()
print("Check  5/26: within_core")
oob = []
for name, m in macros.items():
    if is_rectilinear:
        if not macro_in_core(m):
            # Determine the reason
            corners = [
                (m["llx"], m["lly"]), (m["urx"], m["lly"]),
                (m["llx"], m["ury"]), (m["urx"], m["ury"]),
            ]
            outside_corners = [c for c in corners if not point_in_core(*c)]
            if outside_corners:
                oob.append(f"{name} ({m['llx']:.2f},{m['lly']:.2f})->"
                           f"({m['urx']:.2f},{m['ury']:.2f}) "
                           f"corners outside core")
            else:
                oob.append(f"{name} overlaps dead zone")
    else:
        if (m["llx"] < CORE_LLX - TOL or m["lly"] < CORE_LLY - TOL or
                m["urx"] > CORE_URX + TOL or m["ury"] > CORE_URY + TOL):
            oob.append(f"{name} ({m['llx']:.2f},{m['lly']:.2f})->"
                        f"({m['urx']:.2f},{m['ury']:.2f})")
results["within_core"] = {
    "pass": len(oob) == 0,
    "detail": f"{len(oob)} out of bounds"
             + (f": {oob[:3]}" if oob else ""),
}
timings["within_core"] = time.perf_counter() - t0

# ---- 6. channel_spacing ----
t0 = time.perf_counter()
print("Check  6/26: channel_spacing")
min_channel = float("inf")
channel_violations = []
if N > 1:
    upper = np.triu(np.ones((N, N), dtype=bool), k=1)
    # Horizontal gaps between y-overlapping pairs (same row)
    y_ov = ((m_ury[:, None] > m_lly[None, :] + TOL) &
            (m_ury[None, :] > m_lly[:, None] + TOL))
    x_gap_mat = np.maximum(m_llx[None, :] - m_urx[:, None],
                           m_llx[:, None] - m_urx[None, :])
    h_mask = upper & y_ov & (x_gap_mat > TOL)
    if h_mask.any():
        min_channel = min(min_channel, float(x_gap_mat[h_mask].min()))
        viol_h = h_mask & (x_gap_mat < CHANNEL_WIDTH - TOL)
        for i, j in zip(*np.where(viol_h)):
            channel_violations.append(
                f"{names[int(i)]} <-> {names[int(j)]} "
                f"x_gap={x_gap_mat[int(i), int(j)]:.2f}um")
    # Vertical gaps between x-overlapping pairs (same column)
    x_ov = ((m_urx[:, None] > m_llx[None, :] + TOL) &
            (m_urx[None, :] > m_llx[:, None] + TOL))
    y_gap_mat = np.maximum(m_lly[None, :] - m_ury[:, None],
                           m_lly[:, None] - m_ury[None, :])
    v_mask = upper & x_ov & (y_gap_mat > TOL)
    if v_mask.any():
        min_channel = min(min_channel, float(y_gap_mat[v_mask].min()))
        viol_v = v_mask & (y_gap_mat < CHANNEL_WIDTH - TOL)
        for i, j in zip(*np.where(viol_v)):
            channel_violations.append(
                f"{names[int(i)]} <-> {names[int(j)]} "
                f"y_gap={y_gap_mat[int(i), int(j)]:.2f}um")
results["channel_spacing"] = {
    "pass": len(channel_violations) == 0,
    "detail": f"min_gap={min_channel:.2f}um (need>={CHANNEL_WIDTH}), "
              f"{len(channel_violations)} violations"
             + (f": {channel_violations[:3]}"
                if channel_violations else ""),
}
timings["channel_spacing"] = time.perf_counter() - t0

# ---- 7. vertical_stacking ----
t0 = time.perf_counter()
print("Check  7/26: vertical_stacking")
vstacks = []
vstack_bad = []
vstack_graph = {}
if N > 1:
    y_adj_mat = ((np.abs(m_ury[:, None] - m_lly[None, :]) < TOL) |
                 (np.abs(m_ury[None, :] - m_lly[:, None]) < TOL))
    same_x_mat = np.abs(m_llx[:, None] - m_llx[None, :]) < TOL
    pair_mask = np.triu(y_adj_mat & same_x_mat, k=1)
    if pair_mask.any():
        same_w_mat = np.abs(m_w[:, None] - m_w[None, :]) < TOL
        for i, j in zip(*np.where(pair_mask)):
            i, j = int(i), int(j)
            vstacks.append((names[i], names[j]))
            if not same_w_mat[i, j]:
                vstack_bad.append(
                    f"{names[i]}(w={m_w[i]:.1f}) + "
                    f"{names[j]}(w={m_w[j]:.1f}) DIFFERENT WIDTH")
            else:
                vstack_graph.setdefault(names[i], set()).add(names[j])
                vstack_graph.setdefault(names[j], set()).add(names[i])

# Connected-component sweep to find stacks taller than MAX_VSTACK_HEIGHT
visited_stack = set()
oversize_stacks = []
for node in vstack_graph:
    if node in visited_stack:
        continue
    component = []
    queue = [node]
    while queue:
        n = queue.pop()
        if n in visited_stack:
            continue
        visited_stack.add(n)
        component.append(n)
        for neighbor in vstack_graph.get(n, []):
            if neighbor not in visited_stack:
                queue.append(neighbor)
    if len(component) > MAX_VSTACK_HEIGHT:
        oversize_stacks.append(
            f"{len(component)}-high (max={MAX_VSTACK_HEIGHT}): "
            f"{component[:3]}...")

results["vertical_stacking"] = {
    "pass": len(vstack_bad) == 0 and len(oversize_stacks) == 0,
    "detail": f"{len(vstacks)} vertical adjacencies, "
              f"{len(vstack_bad)} width mismatches, "
              f"{len(oversize_stacks)} stacks exceed max height "
              f"{MAX_VSTACK_HEIGHT}"
             + (f": {vstack_bad[:3]}" if vstack_bad else "")
             + (f"; oversize: {oversize_stacks[:3]}"
                if oversize_stacks else ""),
}
timings["vertical_stacking"] = time.perf_counter() - t0

# ---- 8. b2b_stacking ----
t0 = time.perf_counter()
print("Check  8/26: b2b_stacking")
VALID_B2B_ORIENTS = {
    ("R0", "MY"), ("MY", "R0"),
    ("MX", "R180"), ("R180", "MX"),
    ("R0", "R180"), ("R180", "R0"),
    ("MX", "MY"), ("MY", "MX"),
}
b2b_pairs = []
b2b_bad = []
if N > 1:
    x_adj_mat = ((np.abs(m_urx[:, None] - m_llx[None, :]) < TOL) |
                 (np.abs(m_urx[None, :] - m_llx[:, None]) < TOL))
    y_ov_strict = ((m_ury[:, None] > m_lly[None, :] + TOL) &
                   (m_ury[None, :] > m_lly[:, None] + TOL))
    same_y_mat = np.abs(m_lly[:, None] - m_lly[None, :]) < TOL
    pair_mask = np.triu(x_adj_mat, k=1)
    for i, j in zip(*np.where(pair_mask)):
        i, j = int(i), int(j)
        a, b = macros[names[i]], macros[names[j]]
        if not same_y_mat[i, j] and y_ov_strict[i, j]:
            b2b_bad.append(
                f"{names[i]}+{names[j]}: "
                f"MISALIGNED_LLY({a['lly']:.1f}vs{b['lly']:.1f})")
        elif not same_y_mat[i, j]:
            continue  # different rows, no B2B relationship
        else:
            b2b_pairs.append((names[i], names[j]))
            issues = []
            if abs(a["height"] - b["height"]) > TOL:
                issues.append(
                    f"HEIGHT_MISMATCH({a['height']:.1f}vs"
                    f"{b['height']:.1f})")
            o_pair = (a["orient"], b["orient"])
            if o_pair not in VALID_B2B_ORIENTS:
                issues.append(
                    f"BAD_ORIENT({a['orient']}+{b['orient']})")
            if issues:
                b2b_bad.append(
                    f"{names[i]}+{names[j]}: {', '.join(issues)}")
results["b2b_stacking"] = {
    "pass": len(b2b_bad) == 0,
    "detail": f"{len(b2b_pairs)} B2B pairs, "
              f"{len(b2b_bad)} violations"
             + (f": {b2b_bad[:3]}" if b2b_bad else ""),
}
timings["b2b_stacking"] = time.perf_counter() - t0

# ---- 9. symmetry ----
t0 = time.perf_counter()
print("Check  9/26: symmetry")
# Group macros by master type and check if groups with same master
# have consistent placement patterns
master_groups = defaultdict(list)
for name, m in macros.items():
    master_groups[m["master"]].append(name)

symmetry_issues = []
for master, group_names in master_groups.items():
    if len(group_names) < 4:
        continue
    # Check if orientations are balanced
    orient_counts = defaultdict(int)
    for n in group_names:
        orient_counts[macros[n]["orient"]] += 1
    # For B2B designs, expect R0 and MY to be balanced
    if "R0" in orient_counts and "MY" in orient_counts:
        diff = abs(orient_counts["R0"] - orient_counts["MY"])
        if diff > 1:
            symmetry_issues.append(
                f"Master {master}: R0={orient_counts['R0']}, "
                f"MY={orient_counts['MY']} (imbalanced by {diff})")
results["symmetry"] = {
    "pass": True,
    "detail": "Visual-only check (always PASS)"
             + (f" — warnings: {symmetry_issues[:3]}"
                if symmetry_issues else ""),
    "warning": symmetry_issues if symmetry_issues else [],
}

# ---- 10. pin_access ----
timings["symmetry"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 10/26: pin_access")
pin_access_violations = []
# Pre-compute pin sides for every macro (once)
pin_sides = []
for name in names:
    m = macros[name]
    master = m["master"]
    if master:
        pin_sides.append(get_pin_side(master, m["orient"]))
    else:
        pin_sides.append("UNKNOWN")

if N > 1:
    # Vectorized adjacency masks (pairwise): mac i is blocked on a side
    # by any mac j with j adjacent on that side AND overlapping in the
    # orthogonal extent.
    y_ov_open = ~((m_ury[None, :] < m_lly[:, None]) |
                  (m_ury[:, None] < m_lly[None, :]))
    x_ov_open = ~((m_urx[None, :] < m_llx[:, None]) |
                  (m_urx[:, None] < m_llx[None, :]))
    left_adj  = (np.abs(m_urx[None, :] - m_llx[:, None]) < TOL) & y_ov_open
    right_adj = (np.abs(m_llx[None, :] - m_urx[:, None]) < TOL) & y_ov_open
    bot_adj   = (np.abs(m_ury[None, :] - m_lly[:, None]) < TOL) & x_ov_open
    top_adj   = (np.abs(m_lly[None, :] - m_ury[:, None]) < TOL) & x_ov_open
    # mask out self-diagonal
    np.fill_diagonal(left_adj, False)
    np.fill_diagonal(right_adj, False)
    np.fill_diagonal(bot_adj, False)
    np.fill_diagonal(top_adj, False)

    for idx_n, name in enumerate(names):
        ps = pin_sides[idx_n]
        if ps == "LEFT":
            js = np.where(left_adj[idx_n])[0]
            if js.size:
                pin_access_violations.append(
                    f"{name} pins(LEFT) blocked by {names[int(js[0])]}")
        elif ps == "RIGHT":
            js = np.where(right_adj[idx_n])[0]
            if js.size:
                pin_access_violations.append(
                    f"{name} pins(RIGHT) blocked by {names[int(js[0])]}")
        elif ps == "BOTTOM":
            js = np.where(bot_adj[idx_n])[0]
            if js.size:
                pin_access_violations.append(
                    f"{name} pins(BOTTOM) blocked by {names[int(js[0])]}")
        elif ps == "TOP":
            js = np.where(top_adj[idx_n])[0]
            if js.size:
                pin_access_violations.append(
                    f"{name} pins(TOP) blocked by {names[int(js[0])]}")

for idx_n, name in enumerate(names):
    m = macros[name]
    pin_side = pin_sides[idx_n]
    if pin_side == "UNKNOWN":
        continue

    # Check if pin edge is too close to a core boundary edge
    # (perimeter of the union of core_rects). Violation if gap < CHANNEL_WIDTH.
    if pin_side == "LEFT":
        y_mid = (m["lly"] + m["ury"]) / 2
        for r in core_rects:
            if r["lly"] - TOL <= y_mid <= r["ury"] + TOL:
                if r["llx"] - TOL <= m["llx"] <= r["llx"] + CHANNEL_WIDTH:
                    if not point_in_core(r["llx"] - 1.0, y_mid):
                        pin_access_violations.append(
                            f"{name} pins(LEFT) {m['llx'] - r['llx']:.1f}um "
                            f"from core boundary at x={r['llx']:.1f}")
                        break
    elif pin_side == "RIGHT":
        y_mid = (m["lly"] + m["ury"]) / 2
        for r in core_rects:
            if r["lly"] - TOL <= y_mid <= r["ury"] + TOL:
                if r["urx"] - CHANNEL_WIDTH <= m["urx"] <= r["urx"] + TOL:
                    if not point_in_core(r["urx"] + 1.0, y_mid):
                        pin_access_violations.append(
                            f"{name} pins(RIGHT) {r['urx'] - m['urx']:.1f}um "
                            f"from core boundary at x={r['urx']:.1f}")
                        break
    elif pin_side == "BOTTOM":
        x_mid = (m["llx"] + m["urx"]) / 2
        for r in core_rects:
            if r["llx"] - TOL <= x_mid <= r["urx"] + TOL:
                if r["lly"] - TOL <= m["lly"] <= r["lly"] + CHANNEL_WIDTH:
                    if not point_in_core(x_mid, r["lly"] - 1.0):
                        pin_access_violations.append(
                            f"{name} pins(BOTTOM) {m['lly'] - r['lly']:.1f}um "
                            f"from core boundary at y={r['lly']:.1f}")
                        break
    elif pin_side == "TOP":
        x_mid = (m["llx"] + m["urx"]) / 2
        for r in core_rects:
            if r["llx"] - TOL <= x_mid <= r["urx"] + TOL:
                if r["ury"] - CHANNEL_WIDTH <= m["ury"] <= r["ury"] + TOL:
                    if not point_in_core(x_mid, r["ury"] + 1.0):
                        pin_access_violations.append(
                            f"{name} pins(TOP) {r['ury'] - m['ury']:.1f}um "
                            f"from core boundary at y={r['ury']:.1f}")
                        break

results["pin_access"] = {
    "pass": len(pin_access_violations) == 0,
    "detail": f"{len(pin_access_violations)} pin access violations"
             + (f": {pin_access_violations[:5]}"
                if pin_access_violations else ""),
}

# ---- 11. boundary_alignment ----
timings["pin_access"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 11/26: boundary_alignment")
# Check non-pin edges: they should be flush with core or group boundaries
boundary_aligned = 0
boundary_total = 0
if N > 0:
    # Pre-compute "any other macro flush on this edge" masks (vectorized)
    if N > 1:
        flush_left_mat  = np.abs(m_urx[None, :] - m_llx[:, None]) < TOL
        flush_right_mat = np.abs(m_llx[None, :] - m_urx[:, None]) < TOL
        flush_bot_mat   = np.abs(m_ury[None, :] - m_lly[:, None]) < TOL
        flush_top_mat   = np.abs(m_lly[None, :] - m_ury[:, None]) < TOL
        np.fill_diagonal(flush_left_mat, False)
        np.fill_diagonal(flush_right_mat, False)
        np.fill_diagonal(flush_bot_mat, False)
        np.fill_diagonal(flush_top_mat, False)
        any_flush = {
            "LEFT":   flush_left_mat.any(axis=1),
            "RIGHT":  flush_right_mat.any(axis=1),
            "BOTTOM": flush_bot_mat.any(axis=1),
            "TOP":    flush_top_mat.any(axis=1),
        }
    else:
        any_flush = {k: np.zeros(N, dtype=bool)
                     for k in ("LEFT", "RIGHT", "BOTTOM", "TOP")}

    for idx_n, name in enumerate(names):
        m = macros[name]
        pin_side = pin_sides[idx_n]
        edges = {
            "LEFT": m["llx"], "RIGHT": m["urx"],
            "BOTTOM": m["lly"], "TOP": m["ury"],
        }
        for edge_name, edge_val in edges.items():
            if edge_name == pin_side:
                continue
            boundary_total += 1
            flush_with_core = False
            if is_rectilinear:
                for pe in polygon_edges:
                    px1, py1, px2, py2, porient = pe
                    if edge_name in ("LEFT", "RIGHT") and porient == "V":
                        if abs(edge_val - px1) < 1.0:
                            ymin, ymax = min(py1, py2), max(py1, py2)
                            if (m["lly"] < ymax - TOL and
                                    m["ury"] > ymin + TOL):
                                flush_with_core = True
                                break
                    elif edge_name in ("BOTTOM", "TOP") and porient == "H":
                        if abs(edge_val - py1) < 1.0:
                            xmin, xmax = min(px1, px2), max(px1, px2)
                            if (m["llx"] < xmax - TOL and
                                    m["urx"] > xmin + TOL):
                                flush_with_core = True
                                break
            else:
                core_edges = {
                    "LEFT": CORE_LLX, "RIGHT": CORE_URX,
                    "BOTTOM": CORE_LLY, "TOP": CORE_URY,
                }
                flush_with_core = abs(edge_val -
                                      core_edges[edge_name]) < 1.0
            if flush_with_core or bool(any_flush[edge_name][idx_n]):
                boundary_aligned += 1
# This is a soft check — report percentage
align_pct = (boundary_aligned / boundary_total * 100
             if boundary_total > 0 else 100)
results["boundary_alignment"] = {
    "pass": align_pct >= 50,  # at least 50% of non-pin edges aligned
    "detail": f"{boundary_aligned}/{boundary_total} non-pin edges "
              f"aligned ({align_pct:.0f}%)",
}

# ---- 12. no_small_islands ----
timings["boundary_alignment"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 12/26: no_small_islands")
ws_components = compute_whitespace_roundness()
# Small island = free area component smaller than
# 4 * min_macro_area and not touching a boundary
min_macro_area = min(m["width"] * m["height"]
                     for m in macros.values()) if macros else 0
small_islands = []
for comp in ws_components:
    if comp["area"] < 4 * min_macro_area:
        # Check if it touches core/polygon boundary
        cx, cy = comp["centroid_x"], comp["centroid_y"]
        if is_rectilinear:
            near_boundary = (
                min_dist_point_to_polygon_edge(cx, cy) <
                max(CORE_W, CORE_H) * 0.05)
        else:
            near_boundary = (
                abs(cx - CORE_LLX) < CORE_W * 0.05 or
                abs(cx - CORE_URX) < CORE_W * 0.05 or
                abs(cy - CORE_LLY) < CORE_H * 0.05 or
                abs(cy - CORE_URY) < CORE_H * 0.05
            )
        if not near_boundary:
            small_islands.append(
                f"area={comp['area']:.0f}um² at "
                f"({comp['centroid_x']:.0f},{comp['centroid_y']:.0f})")
results["no_small_islands"] = {
    "pass": len(small_islands) == 0,
    "detail": f"{len(small_islands)} small isolated areas"
             + (f": {small_islands[:3]}" if small_islands else ""),
}

# ---- 13. groups_cohesive ----
timings["no_small_islands"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 13/26: groups_cohesive")
# Group by hierarchy prefix (2 levels deep)
hier_groups = defaultdict(list)
for name in names:
    parts = name.split("/")
    prefix = "/".join(parts[:min(3, len(parts))])
    hier_groups[prefix].append(name)

cohesion_issues = []
for prefix, group_names in hier_groups.items():
    if len(group_names) < 2:
        continue
    # Compute bounding box of the group
    xs = [macros[n]["llx"] for n in group_names] + \
         [macros[n]["urx"] for n in group_names]
    ys = [macros[n]["lly"] for n in group_names] + \
         [macros[n]["ury"] for n in group_names]
    bbox_area = (max(xs) - min(xs)) * (max(ys) - min(ys))
    macro_area = sum(macros[n]["width"] * macros[n]["height"]
                     for n in group_names)
    if bbox_area > 0 and macro_area / bbox_area < 0.1:
        cohesion_issues.append(
            f"{prefix}: {len(group_names)} macros, "
            f"fill={macro_area/bbox_area:.1%}")
if cohesion_issues:
    print(f"  WARNING: {len(cohesion_issues)} scattered groups detected "
          f"(may be acceptable if justified by connectivity analysis)")
    for issue in cohesion_issues[:5]:
        print(f"    - {issue}")
results["groups_cohesive"] = {
    "pass": True,
    "detail": f"{len(cohesion_issues)} scattered groups (warning only)"
             + (f": {cohesion_issues[:3]}" if cohesion_issues else ""),
}

# ---- 14. pin_visibility ----
timings["groups_cohesive"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 14/26: pin_visibility")
# Verify that pin edges have at least channel_width clearance
# for routing access (not fully blocked by adjacent macros)
pin_vis_issues = []
if N > 1:
    # y-overlap between every pair (same row)
    y_ov_open2 = ~((m_ury[None, :] < m_lly[:, None]) |
                   (m_ury[:, None] < m_lly[None, :]))
    # gap matrices for LEFT/RIGHT clearance
    # LEFT: other j is strictly left of i (m_urx[j] <= m_llx[i] + TOL)
    left_of = (m_urx[None, :] <= m_llx[:, None] + TOL)
    gap_left = m_llx[:, None] - m_urx[None, :]
    left_candidates = left_of & y_ov_open2 & (gap_left >= 0)
    np.fill_diagonal(left_candidates, False)
    # RIGHT: other j is strictly right of i
    right_of = (m_llx[None, :] >= m_urx[:, None] - TOL)
    gap_right = m_llx[None, :] - m_urx[:, None]
    right_candidates = right_of & y_ov_open2 & (gap_right >= 0)
    np.fill_diagonal(right_candidates, False)

    for idx_n, name in enumerate(names):
        pin_side = pin_sides[idx_n]
        if pin_side not in ("LEFT", "RIGHT"):
            continue
        if pin_side == "LEFT":
            mask = left_candidates[idx_n]
            if mask.any():
                min_clearance = float(gap_left[idx_n, mask].min())
            else:
                continue
        else:
            mask = right_candidates[idx_n]
            if mask.any():
                min_clearance = float(gap_right[idx_n, mask].min())
            else:
                continue
        if min_clearance < CHANNEL_WIDTH * 0.5:
            pin_vis_issues.append(
                f"{name} pin_side={pin_side} "
                f"clearance={min_clearance:.1f}um")
results["pin_visibility"] = {
    "pass": len(pin_vis_issues) == 0,
    "detail": f"{len(pin_vis_issues)} low-clearance pin sides"
             + (f": {pin_vis_issues[:5]}" if pin_vis_issues else ""),
}

# ---- 15. pin_blockage ----
timings["pin_visibility"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 15/26: pin_blockage")
# Check actual pin coordinates against other macros
pin_blocked = []
if N > 0:
    # Collect all transformed pins into flat arrays
    all_pin_data = []  # (macro_idx, px, py, pin_name, macro_name)
    for idx_n, name in enumerate(names):
        for px, py, pname in get_transformed_pins(name):
            all_pin_data.append((idx_n, px, py, pname, name))

    if all_pin_data:
        pin_macro_idx = np.array([p[0] for p in all_pin_data],
                                 dtype=np.int64)
        pin_x = np.array([p[1] for p in all_pin_data], dtype=float)
        pin_y = np.array([p[2] for p in all_pin_data], dtype=float)
        P = len(all_pin_data)

        # Chunked P x N containment (cap memory)
        CHUNK = 5000
        blocker_for_pin = {}
        for start in range(0, P, CHUNK):
            end = min(start + CHUNK, P)
            px_chunk = pin_x[start:end]
            py_chunk = pin_y[start:end]
            idx_chunk = pin_macro_idx[start:end]
            inside = ((px_chunk[:, None] >= m_llx[None, :] - TOL) &
                      (px_chunk[:, None] <= m_urx[None, :] + TOL) &
                      (py_chunk[:, None] >= m_lly[None, :] - TOL) &
                      (py_chunk[:, None] <= m_ury[None, :] + TOL))
            # Mask self
            inside[np.arange(end - start), idx_chunk] = False
            # First blocker per pin
            hit = inside.any(axis=1)
            first_hit_col = np.argmax(inside, axis=1)
            for local_i in np.where(hit)[0]:
                pi = start + int(local_i)
                blocker_for_pin[pi] = int(first_hit_col[local_i])

        for pi, bi in blocker_for_pin.items():
            idx_n, px, py, pname, mname = all_pin_data[pi]
            pin_blocked.append(
                f"{mname}.{pname} at ({px:.1f},{py:.1f}) "
                f"inside {names[bi]}")
            if len(pin_blocked) >= 100:
                break
results["pin_blockage"] = {
    "pass": len(pin_blocked) == 0,
    "detail": f"{len(pin_blocked)} blocked pins"
             + (f": {pin_blocked[:5]}" if pin_blocked else ""),
}

# ---- 16. stacking_verified ----
timings["pin_blockage"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 16/26: stacking_verified")
# Verify all stacking (vertical + B2B) uses zero spacing
stacking_issues = []
for n1, n2 in vstacks:
    a, b = macros[n1], macros[n2]
    gap = abs(min(a["ury"] - b["lly"], b["ury"] - a["lly"]))
    if gap > TOL:
        stacking_issues.append(
            f"VSTACK {n1}+{n2} gap={gap:.3f}um")
for n1, n2 in b2b_pairs:
    a, b = macros[n1], macros[n2]
    gap = abs(min(abs(a["urx"] - b["llx"]), abs(b["urx"] - a["llx"])))
    if gap > TOL:
        stacking_issues.append(
            f"B2B {n1}+{n2} gap={gap:.3f}um")
results["stacking_verified"] = {
    "pass": len(stacking_issues) == 0,
    "detail": f"{len(stacking_issues)} non-zero-gap stacks"
             + (f": {stacking_issues[:3]}" if stacking_issues else ""),
}

# ---- 17. io_access ----
timings["stacking_verified"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 17/26: io_access")
# Verify no macro completely blocks the path from an IO to the
# chip interior (IO should have a clear corridor)
io_blocked = []
if N > 0 and M > 0:
    # Reuse containment matrix pattern from check 2
    inside = ((io_x[None, :] >= m_llx[:, None] - TOL) &
              (io_x[None, :] <= m_urx[:, None] + TOL) &
              (io_y[None, :] >= m_lly[:, None] - TOL) &
              (io_y[None, :] <= m_ury[:, None] + TOL))
    for mi, ii in zip(*np.where(inside)):
        mi, ii = int(mi), int(ii)
        io_blocked.append(
            f"IO {ios[ii]['name']} at ({ios[ii]['x']:.1f},"
            f"{ios[ii]['y']:.1f}) covered by {names[mi]}")
results["io_access"] = {
    "pass": len(io_blocked) == 0,
    "detail": f"{len(io_blocked)} blocked IOs"
             + (f": {io_blocked[:3]}" if io_blocked else ""),
}

# ---- 18. macro_ordering ----
timings["io_access"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 18/26: macro_ordering")
# Heuristic: within each hierarchical group, check if macros
# with consecutive indices are placed near each other
ordering_issues = []
for prefix, group_names in hier_groups.items():
    if len(group_names) < 3:
        continue
    # Sort by index if present in name
    indexed = []
    for n in group_names:
        # Extract last bracket index
        idx = None
        for part in reversed(n.split("/")):
            if "[" in part and "]" in part:
                try:
                    idx = int(part.split("[")[1].split("]")[0])
                except ValueError:
                    pass
                break
        if idx is not None:
            cx = (macros[n]["llx"] + macros[n]["urx"]) / 2
            cy = (macros[n]["lly"] + macros[n]["ury"]) / 2
            indexed.append((idx, cx, cy, n))
    if len(indexed) < 3:
        continue
    indexed.sort(key=lambda x: x[0])
    # Check if spatial order roughly follows index order
    # Large jumps between consecutive indices = poor ordering
    max_jump = 0
    for k in range(len(indexed) - 1):
        dist = math.sqrt(
            (indexed[k+1][1] - indexed[k][1]) ** 2 +
            (indexed[k+1][2] - indexed[k][2]) ** 2)
        max_jump = max(max_jump, dist)
    if max_jump > CORE_W * 0.8:
        ordering_issues.append(
            f"{prefix}: max_jump={max_jump:.0f}um between consecutive")
results["macro_ordering"] = {
    "pass": True,
    "detail": f"{len(ordering_issues)} ordering issues (warning only)"
             + (f": {ordering_issues[:3]}" if ordering_issues else ""),
    "warning": ordering_issues if ordering_issues else [],
}

# ---- 19. whitespace_roundness ----
timings["macro_ordering"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 19/26: whitespace_roundness")
if ws_components:
    largest = ws_components[0]
    min_roundness = min(c["roundness"] for c in ws_components
                        if c["area"] > min_macro_area)
    is_low_roundness = min_roundness < 0.3
    results["whitespace_roundness"] = {
        "pass": True,  # soft warning — visual agent judges adequacy
        "detail": f"{'WARNING: ' if is_low_roundness else ''}"
                  f"largest_area={largest['area']:.0f}um², "
                  f"roundness={largest['roundness']:.3f}, "
                  f"min_roundness={min_roundness:.3f}"
                  f"{' (below 0.3 — visual agent: assess if central whitespace is adequate for standard cells)' if is_low_roundness else ''}"
                  f", {len(ws_components)} components",
    }
else:
    results["whitespace_roundness"] = {
        "pass": True,  # soft warning — visual agent judges adequacy
        "detail": "WARNING: No free-space components found "
                  "(visual agent: assess if central whitespace "
                  "is adequate for standard cells)",
    }

# ---- 20. core_corner_snapping ----
timings["whitespace_roundness"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 20/26: core_corner_snapping")
if is_rectilinear:
    # Use convex/concave corners from polygon analysis
    snapped_convex = []
    snapped_concave = []
    for cx, cy in convex_corners:
        for name, m in macros.items():
            at_x = (abs(m["llx"] - cx) < 1 or abs(m["urx"] - cx) < 1)
            at_y = (abs(m["lly"] - cy) < 1 or abs(m["ury"] - cy) < 1)
            if at_x and at_y:
                snapped_convex.append((round(cx, 1), round(cy, 1)))
                break
    for cx, cy in concave_corners:
        for name, m in macros.items():
            at_x = (abs(m["llx"] - cx) < 1 or abs(m["urx"] - cx) < 1)
            at_y = (abs(m["lly"] - cy) < 1 or abs(m["ury"] - cy) < 1)
            if at_x and at_y:
                snapped_concave.append((round(cx, 1), round(cy, 1)))
                break
    total_convex = len(convex_corners)
    corner_warnings = []
    if len(snapped_convex) < min(2, total_convex):
        corner_warnings.append(
            f"Only {len(snapped_convex)}/{total_convex} convex "
            f"corners occupied")
    if snapped_concave:
        corner_warnings.append(
            f"{len(snapped_concave)} macros at concave corners: "
            f"{snapped_concave[:3]}")
    results["core_corner_snapping"] = {
        "pass": True,  # soft check -- warning only
        "detail": (f"{len(snapped_convex)}/{total_convex} convex corners "
                   f"occupied, {len(snapped_concave)} concave corner snaps "
                   f"(warning only)"
                   + (f": {corner_warnings}" if corner_warnings else "")),
        "warning": corner_warnings,
    }
else:
    corners = {
        "BL": (CORE_LLX, CORE_LLY),
        "BR": (CORE_URX, CORE_LLY),
        "TL": (CORE_LLX, CORE_URY),
        "TR": (CORE_URX, CORE_URY),
    }
    snapped_corners = []
    for corner_name, (cx, cy) in corners.items():
        for name, m in macros.items():
            at_x = (abs(m["llx"] - cx) < 1 or abs(m["urx"] - cx) < 1)
            at_y = (abs(m["lly"] - cy) < 1 or abs(m["ury"] - cy) < 1)
            if at_x and at_y:
                snapped_corners.append(corner_name)
                break
    corner_warnings = []
    if len(snapped_corners) < 2:
        corner_warnings.append(
            f"Only {len(snapped_corners)}/4 corners occupied: "
            f"{snapped_corners}")
    results["core_corner_snapping"] = {
        "pass": True,  # soft check -- warning only
        "detail": f"{len(snapped_corners)}/4 corners occupied: "
                  f"{snapped_corners} (warning only)",
        "warning": corner_warnings,
    }

# ---- 21. arithmetic_feasibility ----
timings["core_corner_snapping"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 21/26: arithmetic_feasibility")
total_macro_area = sum(m["width"] * m["height"] for m in macros.values())
core_area = core_actual_area  # use actual area (not bbox) for rectilinear
macro_util = total_macro_area / core_area * 100 if core_area > 0 else 0
stdcell_area = core_area - total_macro_area
results["arithmetic_feasibility"] = {
    "pass": macro_util < 90 and stdcell_area > 0,
    "detail": f"macro_area={total_macro_area:.0f}um², "
              f"core_area={core_area:.0f}um²"
              + (f" (actual, bbox={CORE_W * CORE_H:.0f})"
                 if is_rectilinear else "")
              + f", macro_util={macro_util:.1f}%, "
                f"stdcell_area={stdcell_area:.0f}um²",
}

# ---- 22. post_merge_boundary_snap ----
timings["arithmetic_feasibility"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 22/26: post_merge_boundary_snap")
if is_rectilinear:
    # Count snaps to any polygon boundary edge
    total_snapped = 0
    snap_details = []
    for name, m in macros.items():
        if macro_on_boundary(m):
            total_snapped += 1
    # Also compute per-edge-orientation breakdown
    h_snaps = 0
    v_snaps = 0
    for name, m in macros.items():
        for pe in polygon_edges:
            px1, py1, px2, py2, porient = pe
            if porient == "H":
                edge_y = py1
                edge_xmin = min(px1, px2)
                edge_xmax = max(px1, px2)
                if ((abs(m["lly"] - edge_y) < 1 or
                     abs(m["ury"] - edge_y) < 1) and
                        m["llx"] < edge_xmax - TOL and
                        m["urx"] > edge_xmin + TOL):
                    h_snaps += 1
                    break
            else:
                edge_x = px1
                edge_ymin = min(py1, py2)
                edge_ymax = max(py1, py2)
                if ((abs(m["llx"] - edge_x) < 1 or
                     abs(m["urx"] - edge_x) < 1) and
                        m["lly"] < edge_ymax - TOL and
                        m["ury"] > edge_ymin + TOL):
                    v_snaps += 1
                    break
    results["post_merge_boundary_snap"] = {
        "pass": total_snapped > 0,
        "detail": f"{total_snapped} macros on polygon boundary "
                  f"(H_edge={h_snaps}, V_edge={v_snaps})",
    }
else:
    edge_snap_count = {"LEFT": 0, "RIGHT": 0, "TOP": 0, "BOTTOM": 0}
    for name, m in macros.items():
        if abs(m["llx"] - CORE_LLX) < 1:
            edge_snap_count["LEFT"] += 1
        if abs(m["urx"] - CORE_URX) < 1:
            edge_snap_count["RIGHT"] += 1
        if abs(m["lly"] - CORE_LLY) < 1:
            edge_snap_count["BOTTOM"] += 1
        if abs(m["ury"] - CORE_URY) < 1:
            edge_snap_count["TOP"] += 1
    total_snapped = sum(edge_snap_count.values())
    results["post_merge_boundary_snap"] = {
        "pass": total_snapped > 0,
        "detail": (f"L={edge_snap_count['LEFT']}, "
                   f"R={edge_snap_count['RIGHT']}, "
                   f"B={edge_snap_count['BOTTOM']}, "
                   f"T={edge_snap_count['TOP']} "
                   f"(total={total_snapped})"),
    }

# ---- 23. post_merge_pin_access ----
timings["post_merge_boundary_snap"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 23/26: post_merge_pin_access")
# Reuse pin_access results — at top level, this IS the post-merge check
results["post_merge_pin_access"] = {
    "pass": results["pin_access"]["pass"],
    "detail": "Same as pin_access (top-level = post-merge): "
              + results["pin_access"]["detail"],
}

# ---- 24. post_merge_io_clearance ----
timings["post_merge_pin_access"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 24/26: post_merge_io_clearance")
# Verify all macros maintain IO clearance after full merge
min_io_dist = float("inf")
io_clearance_violations = []
if N > 0 and M > 0:
    # Reuse io_macro_dist from pre-compute; filter IO-inside-macro (0s)
    valid = io_macro_dist > TOL
    if valid.any():
        min_io_dist = float(io_macro_dist[valid].min())
    viol_mask = valid & (io_macro_dist < 2 * CHANNEL_WIDTH - TOL)
    for ni, ii in zip(*np.where(viol_mask)):
        ni, ii = int(ni), int(ii)
        io_clearance_violations.append(
            f"{names[ni]} dist={io_macro_dist[ni, ii]:.1f}um to "
            f"{ios[ii]['name']}")
results["post_merge_io_clearance"] = {
    "pass": len(io_clearance_violations) == 0,
    "detail": f"min_dist={min_io_dist:.1f}um "
              f"(need>={2*CHANNEL_WIDTH}), "
              f"{len(io_clearance_violations)} violations"
             + (f": {io_clearance_violations[:3]}"
                if io_clearance_violations else ""),
}

# ---- 25. boundary_occupancy ----
timings["post_merge_io_clearance"] = time.perf_counter() - t0
t0 = time.perf_counter()
print("Check 25/26: boundary_occupancy")
# Compute boundary occupancy: fraction of core perimeter covered by macros,
# excluding IO keepout zones from the denominator.
io_keepout_radius = 2 * CHANNEL_WIDTH

if is_rectilinear:
    total_perimeter = sum(
        abs(px2-px1) + abs(py2-py1) for px1,py1,px2,py2,_ in polygon_edges)
    poly_gap_data = find_polygon_edge_gaps(polygon_edges, macros)
    total_gap = 0.0
    total_io_keepout = 0.0
    for pe, gaps in poly_gap_data:
        keepouts = compute_io_keepout_on_edge(pe, ios, io_keepout_radius)
        for g_start, g_end in gaps:
            genuine = subtract_intervals(g_start, g_end, keepouts)
            total_gap += sum(e - s for s, e in genuine)
            io_portion = (g_end - g_start) - sum(e - s for s, e in genuine)
            total_io_keepout += io_portion
    # Also add IO keepout from fully-covered edges (no gaps there)
    edges_with_gaps = set(id(pe) for pe, _ in poly_gap_data)
    for pe in polygon_edges:
        if id(pe) not in edges_with_gaps:
            keepouts = compute_io_keepout_on_edge(pe, ios, io_keepout_radius)
            total_io_keepout += sum(e - s for s, e in keepouts)
    effective_perimeter = total_perimeter - total_io_keepout
    covered = effective_perimeter - total_gap
else:
    total_perimeter = 2 * (CORE_W + CORE_H)
    # Build gaps for rectangular core (4 edges as polygon edges)
    rect_edges = [
        (CORE_LLX, CORE_LLY, CORE_URX, CORE_LLY, "H"),  # bottom
        (CORE_URX, CORE_LLY, CORE_URX, CORE_URY, "V"),  # right
        (CORE_URX, CORE_URY, CORE_LLX, CORE_URY, "H"),  # top
        (CORE_LLX, CORE_URY, CORE_LLX, CORE_LLY, "V"),  # left
    ]
    poly_gap_data = find_polygon_edge_gaps(rect_edges, macros)
    total_gap = 0.0
    total_io_keepout = 0.0
    for pe, gaps in poly_gap_data:
        keepouts = compute_io_keepout_on_edge(pe, ios, io_keepout_radius)
        for g_start, g_end in gaps:
            genuine = subtract_intervals(g_start, g_end, keepouts)
            total_gap += sum(e - s for s, e in genuine)
            io_portion = (g_end - g_start) - sum(e - s for s, e in genuine)
            total_io_keepout += io_portion
    edges_with_gaps = set(id(pe) for pe, _ in poly_gap_data)
    for pe in rect_edges:
        if id(pe) not in edges_with_gaps:
            keepouts = compute_io_keepout_on_edge(pe, ios, io_keepout_radius)
            total_io_keepout += sum(e - s for s, e in keepouts)
    effective_perimeter = total_perimeter - total_io_keepout
    covered = effective_perimeter - total_gap

occupancy_pct = (covered / effective_perimeter * 100) if effective_perimeter > 0 else 100
occ_warnings = []
if occupancy_pct < 30:
    occ_warnings.append(
        f"Only {occupancy_pct:.1f}% boundary occupied — "
        f"try improving boundary snapping of macro non-pin edges")
results["boundary_occupancy"] = {
    "pass": True,
    "detail": f"{occupancy_pct:.1f}% core boundary occupied "
              f"(excl IO keepout, {effective_perimeter:.0f}um effective perimeter) "
              f"(warning only)"
              + (f": {occ_warnings}" if occ_warnings else ""),
    "warning": occ_warnings,
}
timings["boundary_occupancy"] = time.perf_counter() - t0

# ============================================================
# COVERAGE AUDIT
# ============================================================
REQUIRED_KEYS = [
    "macro_completeness",
    "no_macro_macro_overlaps", "no_macro_io_overlaps",
    "io_keepout_boundary", "io_keepout_interior", "within_core",
    "channel_spacing", "vertical_stacking", "b2b_stacking",
    "symmetry", "pin_access", "boundary_alignment",
    "no_small_islands", "groups_cohesive", "pin_visibility",
    "pin_blockage", "stacking_verified", "io_access",
    "macro_ordering", "whitespace_roundness",
    "core_corner_snapping", "arithmetic_feasibility",
    "post_merge_boundary_snap", "post_merge_pin_access",
    "post_merge_io_clearance", "boundary_occupancy",
]
missing_keys = [k for k in REQUIRED_KEYS if k not in results]
passed_count = sum(1 for r in results.values() if r["pass"])
failed_count = sum(1 for r in results.values() if not r["pass"])

# ============================================================
# SUMMARY
# ============================================================
print("\n" + "=" * 70)
print(f"VALIDATION AUDIT SUMMARY")
print("=" * 70)
for key in REQUIRED_KEYS:
    if key in results:
        status = "PASS" if results[key]["pass"] else "FAIL"
        print(f"  [{status}] {key}: {results[key]['detail']}")
    else:
        print(f"  [MISS] {key}: NOT COMPUTED")
print("=" * 70)
print(f"TOTAL: {passed_count} PASS, {failed_count} FAIL, "
      f"{len(missing_keys)} MISSING")
print(f"ALL PASS: {passed_count == 26 and len(missing_keys) == 0}")
print("=" * 70)

# ============================================================
# SAVE REPORT
# ============================================================
report = {
    "design": design_name,
    "run_dir": RUN_DIR,
    "channel_width": CHANNEL_WIDTH,
    "core": core,
    "core_rects": core_rects,
    "is_rectilinear": is_rectilinear,
    "dead_zones": dead_zones,
    "core_actual_area": core_actual_area,
    "total_macros": len(macros),
    "total_ios": len(ios),
    "total_checks": 26,
    "passed": passed_count,
    "failed": failed_count,
    "all_pass": passed_count == 26 and len(missing_keys) == 0,
    "checks": results,
    "coverage_audit": {
        "expected_checks": 26,
        "actual_checks": len(results),
        "missing_keys": missing_keys,
    },
    "timings_ms": {k: round(v * 1000, 1) for k, v in timings.items()},
}

os.makedirs(os.path.join(RUN_DIR, "macro_place"), exist_ok=True)
out_path = os.path.join(RUN_DIR, "macro_place",
                        iter_fname("validation_audit.json"))
with open(out_path, "w") as f:
    json.dump(report, f, indent=2)
# Backward compat: always write unprefixed copy
if ITERATION is not None:
    compat_path = os.path.join(RUN_DIR, "macro_place",
                               "validation_audit.json")
    shutil.copy2(out_path, compat_path)

print(f"\nAudit saved: {out_path}")

# ============================================================
# DIAGNOSTIC VISUALIZATIONS
# ============================================================
t0_viz = time.perf_counter()
if NO_VIZ:
    print("\n--no-viz: skipping diagnostic visualizations")
try:
    if NO_VIZ:
        raise StopIteration  # jumps to the outer except, skipping viz
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.patches as mpatches
    from matplotlib.collections import PatchCollection, LineCollection
    from matplotlib.colors import LinearSegmentedColormap

    # --- Visualization 1: Macro placement with pin sides ---
    print("\nGenerating audit visualization...")
    fig, ax = plt.subplots(1, 1, figsize=(16, 16))

    # Core boundary — draw each sub-rectangle + dead zones
    for idx_r, cr in enumerate(core_rects):
        cr_w = cr["urx"] - cr["llx"]
        cr_h = cr["ury"] - cr["lly"]
        cr_rect = mpatches.Rectangle(
            (cr["llx"], cr["lly"]), cr_w, cr_h,
            linewidth=2, edgecolor="black", facecolor="lightyellow",
            label="Core boundary" if idx_r == 0 else None)
        ax.add_patch(cr_rect)
    for dz in dead_zones:
        dz_w = dz[2] - dz[0]
        dz_h = dz[3] - dz[1]
        dz_rect = mpatches.Rectangle(
            (dz[0], dz[1]), dz_w, dz_h,
            linewidth=1, edgecolor="gray", facecolor="darkgray",
            alpha=0.5, hatch="///",
            label="Dead zone" if dz == dead_zones[0] else None)
        ax.add_patch(dz_rect)

    # Group macros by hierarchy (2 levels) for coloring
    group_colors = {}
    color_cycle = plt.cm.Set3.colors + plt.cm.Paired.colors
    color_idx = 0
    for name in names:
        parts = name.split("/")
        prefix = "/".join(parts[:min(3, len(parts))])
        if prefix not in group_colors:
            group_colors[prefix] = color_cycle[
                color_idx % len(color_cycle)]
            color_idx += 1

    # Draw macros — batched via PatchCollection + LineCollection.
    macro_patches = []
    macro_facecolors = []
    pin_segments = []
    for name in names:
        m = macros[name]
        parts = name.split("/")
        prefix = "/".join(parts[:min(3, len(parts))])
        color = group_colors[prefix]
        macro_patches.append(mpatches.Rectangle(
            (m["llx"], m["lly"]), m["width"], m["height"]))
        macro_facecolors.append((*color, 0.6))
        master = m.get("master", "")
        if master:
            pin_side = get_pin_side(master, m["orient"])
            if pin_side == "LEFT":
                pin_segments.append(
                    [(m["llx"], m["lly"]), (m["llx"], m["ury"])])
            elif pin_side == "RIGHT":
                pin_segments.append(
                    [(m["urx"], m["lly"]), (m["urx"], m["ury"])])
            elif pin_side == "BOTTOM":
                pin_segments.append(
                    [(m["llx"], m["lly"]), (m["urx"], m["lly"])])
            elif pin_side == "TOP":
                pin_segments.append(
                    [(m["llx"], m["ury"]), (m["urx"], m["ury"])])
    if macro_patches:
        pc = PatchCollection(macro_patches, match_original=False,
                             edgecolors="black", linewidths=0.8)
        pc.set_facecolor(macro_facecolors)
        ax.add_collection(pc)
    if pin_segments:
        lc = LineCollection(pin_segments, colors="red",
                            linewidths=3, zorder=3)
        ax.add_collection(lc)

    # IO pins
    io_xs = [io["x"] for io in ios]
    io_ys = [io["y"] for io in ios]
    ax.scatter(io_xs, io_ys, c="red", s=8, zorder=5,
               label=f"IO pins ({len(ios)})", marker=".")

    # Highlight FAIL macros with red border
    fail_macros = set()
    for check_name, check_result in results.items():
        if not check_result["pass"]:
            detail = check_result["detail"]
            for name in names:
                # Extract short name for matching in detail strings
                short = name.split("/")[-1]
                if name in detail or short in detail:
                    fail_macros.add(name)
    fail_patches = [
        mpatches.Rectangle(
            (macros[n]["llx"] - 1, macros[n]["lly"] - 1),
            macros[n]["width"] + 2, macros[n]["height"] + 2)
        for n in fail_macros]
    if fail_patches:
        fpc = PatchCollection(fail_patches, match_original=False,
                              edgecolors="red", facecolors="none",
                              linewidths=2.5, linestyles="--")
        ax.add_collection(fpc)

    # Legend
    legend_patches = [
        mpatches.Patch(color="red", label="Pin edge"),
        mpatches.Patch(edgecolor="red", facecolor="none",
                       linestyle="--", label="FAIL macro"),
    ]
    # Add top-3 group colors to legend
    for prefix, color in list(group_colors.items())[:5]:
        short_prefix = prefix.split("/")[-1][:20]
        legend_patches.append(
            mpatches.Patch(color=color, alpha=0.6,
                           label=short_prefix))
    ax.legend(handles=legend_patches, loc="upper left",
              fontsize=8, bbox_to_anchor=(1.01, 1))

    ax.set_xlim(CORE_LLX - 20, CORE_URX + 20)
    ax.set_ylim(CORE_LLY - 20, CORE_URY + 20)
    ax.set_aspect("equal")
    ax.set_title(f"{design_name} — Validation Audit: "
                 f"{passed_count}/{24} PASS", fontsize=14)
    ax.set_xlabel("X (um)")
    ax.set_ylabel("Y (um)")
    ax.grid(True, alpha=0.15)
    plt.tight_layout()

    viz1_path = os.path.join(RUN_DIR, "macro_place",
                              iter_fname("audit_placement.png"))
    plt.savefig(viz1_path, dpi=150, bbox_inches="tight")
    plt.close()
    if ITERATION is not None:
        shutil.copy2(viz1_path,
                     os.path.join(RUN_DIR, "macro_place",
                                  "audit_placement.png"))
    print(f"  Placement viz saved: {viz1_path}")

    # --- Visualization 2: White space heatmap ---
    print("Generating white space diagnostic...")
    nx, ny, cell_w, cell_h, occupied = compute_whitespace_grid()

    fig, axes = plt.subplots(1, 3, figsize=(24, 8))

    # Panel A: White space regions colored by component ID
    # Recompute components with grid_cells
    ws_comps = ws_components  # already computed
    comp_grid = [[-1] * ny for _ in range(nx)]
    for comp_idx, comp in enumerate(ws_comps):
        for ci, cj in comp.get("grid_cells", []):
            comp_grid[ci][cj] = comp_idx

    import numpy as np
    ws_image = np.full((ny, nx, 3), 0.2)  # dark gray = macros

    # Pre-compute dead zone grid for visualization
    dz_grid = [[False] * ny for _ in range(nx)]
    for dz in dead_zones:
        dx0 = max(0, int((dz[0] - CORE_LLX) / cell_w))
        dx1 = min(nx, int(math.ceil((dz[2] - CORE_LLX) / cell_w)))
        dy0 = max(0, int((dz[1] - CORE_LLY) / cell_h))
        dy1 = min(ny, int(math.ceil((dz[3] - CORE_LLY) / cell_h)))
        for di in range(dx0, dx1):
            for dj in range(dy0, dy1):
                dz_grid[di][dj] = True

    # Assign colors to white space components
    ws_colors = [
        (0.3, 0.8, 0.3),   # green = healthy (roundness >= 0.3)
        (1.0, 0.8, 0.2),   # yellow = marginal
        (1.0, 0.3, 0.3),   # red = bad (thin sliver)
    ]
    for i in range(nx):
        for j in range(ny):
            if dz_grid[i][j]:
                ws_image[j][i] = (0.15, 0.15, 0.15)  # dead zone = dark
            elif not occupied[i][j]:
                cid = comp_grid[i][j]
                if cid >= 0 and cid < len(ws_comps):
                    r = ws_comps[cid]["roundness"]
                    if r >= 0.3:
                        ws_image[j][i] = ws_colors[0]
                    elif r >= 0.15:
                        ws_image[j][i] = ws_colors[1]
                    else:
                        ws_image[j][i] = ws_colors[2]
                else:
                    ws_image[j][i] = (0.9, 0.9, 0.9)  # unknown free

    axes[0].imshow(ws_image, origin="lower",
                   extent=[CORE_LLX, CORE_URX, CORE_LLY, CORE_URY],
                   aspect="equal")
    # Annotate components with roundness values
    for idx, comp in enumerate(ws_comps[:8]):
        axes[0].annotate(
            f"R={comp['roundness']:.2f}\n"
            f"A={comp['area']:.0f}",
            (comp["centroid_x"], comp["centroid_y"]),
            fontsize=7, ha="center", va="center",
            color="black", fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.2",
                      facecolor="white", alpha=0.8))
    axes[0].set_title("White Space Roundness Map\n"
                      "Green>=0.3  Yellow>=0.15  Red<0.15",
                      fontsize=10)
    axes[0].set_xlabel("X (um)")
    axes[0].set_ylabel("Y (um)")

    # Panel B: Distance-to-center heatmap
    center_x = (CORE_LLX + CORE_URX) / 2
    center_y = (CORE_LLY + CORE_URY) / 2
    dist_image = np.zeros((ny, nx))
    for i in range(nx):
        for j in range(ny):
            px = CORE_LLX + (i + 0.5) * cell_w
            py = CORE_LLY + (j + 0.5) * cell_h
            dist_image[j][i] = math.sqrt(
                (px - center_x) ** 2 + (py - center_y) ** 2)
    # Mask occupied cells
    for i in range(nx):
        for j in range(ny):
            if occupied[i][j]:
                dist_image[j][i] = float("nan")

    im = axes[1].imshow(
        dist_image, origin="lower",
        extent=[CORE_LLX, CORE_URX, CORE_LLY, CORE_URY],
        aspect="equal", cmap="RdYlGn_r")
    axes[1].plot(center_x, center_y, "k+", markersize=15, mew=2)
    axes[1].set_title("Free Space: Distance to Center\n"
                      "Green=near center (good), "
                      "Red=peripheral (bad)", fontsize=10)
    axes[1].set_xlabel("X (um)")
    axes[1].set_ylabel("Y (um)")
    plt.colorbar(im, ax=axes[1], shrink=0.6, label="Distance (um)")

    # Panel C: Boundary macro density + gap analysis
    # Show which core edges have macros and where gaps exist (batched).
    edge_margin = max(CORE_W, CORE_H) * 0.02
    panelc_patches = []
    panelc_facecolors = []
    for name, m in macros.items():
        parts = name.split("/")
        prefix = "/".join(parts[:min(3, len(parts))])
        color = group_colors.get(prefix, (0.5, 0.5, 0.5))
        panelc_patches.append(mpatches.Rectangle(
            (m["llx"], m["lly"]), m["width"], m["height"]))
        panelc_facecolors.append((*color, 0.4))
    if panelc_patches:
        pcc = PatchCollection(panelc_patches, match_original=False,
                              edgecolors="gray", linewidths=0.5)
        pcc.set_facecolor(panelc_facecolors)
        axes[2].add_collection(pcc)

    # Core boundary — draw sub-rectangles + dead zones
    for cr in core_rects:
        cr_w = cr["urx"] - cr["llx"]
        cr_h = cr["ury"] - cr["lly"]
        cr_outline = mpatches.Rectangle(
            (cr["llx"], cr["lly"]), cr_w, cr_h,
            linewidth=2, edgecolor="black", facecolor="none")
        axes[2].add_patch(cr_outline)
    for dz in dead_zones:
        dz_w = dz[2] - dz[0]
        dz_h = dz[3] - dz[1]
        dz_rect = mpatches.Rectangle(
            (dz[0], dz[1]), dz_w, dz_h,
            linewidth=1, edgecolor="gray", facecolor="darkgray",
            alpha=0.4, hatch="///")
        axes[2].add_patch(dz_rect)

    # Mark boundary gaps — iterate polygon edges
    poly_gap_info = find_polygon_edge_gaps(polygon_edges, macros)

    # Also build edge_gap_info for feedback compatibility
    edge_gap_info = {}
    if not is_rectilinear:
        edge_gap_info = {"BOTTOM": [], "TOP": [], "LEFT": [], "RIGHT": []}
        for pe, gaps in poly_gap_info:
            px1, py1, px2, py2, porient = pe
            if porient == "H":
                if abs(py1 - CORE_LLY) < 1:
                    edge_gap_info["BOTTOM"] = gaps
                elif abs(py1 - CORE_URY) < 1:
                    edge_gap_info["TOP"] = gaps
            else:
                if abs(px1 - CORE_LLX) < 1:
                    edge_gap_info["LEFT"] = gaps
                elif abs(px1 - CORE_URX) < 1:
                    edge_gap_info["RIGHT"] = gaps

    # IO keepout intervals along each edge (2x channel width radius)
    io_keepout_radius = 2 * CHANNEL_WIDTH

    # Draw gap annotations for all polygon edges, distinguishing
    # IO keepout gaps (gray) from genuine uncovered gaps (red)
    for pe, gaps in poly_gap_info:
        px1, py1, px2, py2, porient = pe
        keepouts = compute_io_keepout_on_edge(pe, ios, io_keepout_radius)
        for g_start, g_end in gaps:
            g_len = g_end - g_start
            # Split this gap into genuine (red) and IO keepout (gray)
            genuine_segs = subtract_intervals(g_start, g_end, keepouts)
            # Keepout portions = original gap minus genuine portions
            keepout_segs = subtract_intervals(
                g_start, g_end,
                genuine_segs if genuine_segs else [(g_end, g_end)])

            if porient == "H":
                edge_y = py1
                label_offset = (-8 if edge_y < (CORE_LLY + CORE_URY) / 2
                                else 5)
                # Draw IO keepout portions in gray
                for ks, ke in keepout_segs:
                    axes[2].plot([ks, ke], [edge_y, edge_y],
                                color="gray", linewidth=4, alpha=0.5)
                # Draw genuine gaps in red
                for rs, re in genuine_segs:
                    seg_len = re - rs
                    axes[2].plot([rs, re], [edge_y, edge_y],
                                color="red", linewidth=4, alpha=0.7)
                    axes[2].annotate(
                        f"{seg_len:.0f}um",
                        ((rs + re) / 2, edge_y + label_offset),
                        fontsize=6, ha="center", color="red")
                # Label full gap length if entirely keepout (no red)
                if not genuine_segs and keepout_segs:
                    axes[2].annotate(
                        f"{g_len:.0f}um (IO)",
                        ((g_start + g_end) / 2, edge_y + label_offset),
                        fontsize=5, ha="center", color="gray")
            else:
                edge_x = px1
                label_offset = (-15 if edge_x < (CORE_LLX + CORE_URX) / 2
                                else 5)
                ha = "right" if label_offset < 0 else "left"
                for ks, ke in keepout_segs:
                    axes[2].plot([edge_x, edge_x], [ks, ke],
                                color="gray", linewidth=4, alpha=0.5)
                for rs, re in genuine_segs:
                    seg_len = re - rs
                    axes[2].plot([edge_x, edge_x], [rs, re],
                                color="red", linewidth=4, alpha=0.7)
                    axes[2].annotate(
                        f"{seg_len:.0f}um",
                        (edge_x + label_offset, (rs + re) / 2),
                        fontsize=6, ha=ha, color="red", rotation=90)
                if not genuine_segs and keepout_segs:
                    axes[2].annotate(
                        f"{g_len:.0f}um (IO)",
                        (edge_x + label_offset, (g_start + g_end) / 2),
                        fontsize=5, ha=ha, color="gray", rotation=90)

    axes[2].set_xlim(CORE_LLX - 30, CORE_URX + 30)
    axes[2].set_ylim(CORE_LLY - 30, CORE_URY + 30)
    axes[2].set_aspect("equal")
    axes[2].set_title("Boundary Coverage & Gaps\n"
                      "Red = uncovered, Gray = IO keepout (expected)",
                      fontsize=10)
    axes[2].set_xlabel("X (um)")
    axes[2].set_ylabel("Y (um)")

    plt.suptitle(f"{design_name} — White Space & Boundary Diagnostic",
                 fontsize=14, fontweight="bold")
    plt.tight_layout()

    viz2_path = os.path.join(RUN_DIR, "macro_place",
                              iter_fname("audit_whitespace.png"))
    plt.savefig(viz2_path, dpi=150, bbox_inches="tight")
    plt.close()
    if ITERATION is not None:
        shutil.copy2(viz2_path,
                     os.path.join(RUN_DIR, "macro_place",
                                  "audit_whitespace.png"))
    print(f"  White space viz saved: {viz2_path}")

    # ============================================================
    # WHITE SPACE FEEDBACK (actionable suggestions)
    # ============================================================
    print("\nGenerating white space feedback...")

    feedback_lines = []
    feedback_lines.append(
        "# White Space & Boundary Diagnostic Feedback\n")
    feedback_lines.append(
        f"Design: {design_name}  |  Run: {RUN_DIR}\n")
    feedback_lines.append("---\n")

    # A. Roundness analysis
    feedback_lines.append("## A. White Space Roundness\n")
    for idx, comp in enumerate(ws_comps[:5]):
        status = "GOOD" if comp["roundness"] >= 0.3 else (
            "MARGINAL" if comp["roundness"] >= 0.15 else "BAD")
        near_center = (
            abs(comp["centroid_x"] - center_x) < CORE_W * 0.25 and
            abs(comp["centroid_y"] - center_y) < CORE_H * 0.25)
        feedback_lines.append(
            f"- Component {idx+1}: area={comp['area']:.0f}um², "
            f"roundness={comp['roundness']:.3f} [{status}], "
            f"centroid=({comp['centroid_x']:.0f}, "
            f"{comp['centroid_y']:.0f}) "
            f"{'(NEAR CENTER)' if near_center else '(PERIPHERAL)'}\n")
    feedback_lines.append("\n")

    # B. Fragmentation diagnosis
    feedback_lines.append("## B. Fragmentation Diagnosis\n")
    large_comps = [c for c in ws_comps if c["area"] > 1000]
    if len(large_comps) > 3:
        feedback_lines.append(
            f"**FRAGMENTED**: {len(large_comps)} significant free "
            f"regions (>1000um²). Target: 1-2 contiguous regions.\n")
        feedback_lines.append(
            "**Root cause**: macros are splitting free space into "
            "disconnected strips. Look for macros that span the "
            "full width/height creating barriers.\n")
    elif len(large_comps) == 1 and large_comps[0]["roundness"] >= 0.3:
        feedback_lines.append(
            "**GOOD**: Single dominant free region with healthy "
            "roundness.\n")
    else:
        feedback_lines.append(
            f"{len(large_comps)} significant regions. Consider "
            f"consolidation.\n")
    feedback_lines.append("\n")

    # C. Central white space check
    feedback_lines.append("## C. Central White Space\n")
    if ws_comps:
        largest = ws_comps[0]
        near_center = (
            abs(largest["centroid_x"] - center_x) < CORE_W * 0.25 and
            abs(largest["centroid_y"] - center_y) < CORE_H * 0.25)
        if near_center:
            feedback_lines.append(
                "**GOOD**: Largest free area is near chip center.\n")
        else:
            feedback_lines.append(
                f"**BAD**: Largest free area centroid "
                f"({largest['centroid_x']:.0f}, "
                f"{largest['centroid_y']:.0f}) is NOT near "
                f"chip center ({center_x:.0f}, {center_y:.0f}).\n")
            # Identify which groups are pushing free space away
            feedback_lines.append(
                "**Suggestion**: Identify macro groups between the "
                "largest free area and chip center. Shift those "
                "groups toward core edges to move free space "
                "toward center.\n")
    feedback_lines.append("\n")

    # D. Boundary gap analysis
    feedback_lines.append("## D. Boundary Coverage\n")
    if is_rectilinear:
        # Per-polygon-edge coverage stats
        for pe, gaps in poly_gap_info:
            px1, py1, px2, py2, porient = pe
            if porient == "H":
                edge_len = abs(px2 - px1)
                label = (f"H-edge y={py1:.1f} "
                         f"[{min(px1,px2):.1f}-{max(px1,px2):.1f}]")
            else:
                edge_len = abs(py2 - py1)
                label = (f"V-edge x={px1:.1f} "
                         f"[{min(py1,py2):.1f}-{max(py1,py2):.1f}]")
            total_gap = sum(g[1] - g[0] for g in gaps)
            coverage_pct = ((1 - total_gap / edge_len) * 100
                            if edge_len > 0 else 100)
            feedback_lines.append(
                f"- **{label}**: {coverage_pct:.0f}% covered, "
                f"{len(gaps)} gaps totaling {total_gap:.0f}um\n")
            if coverage_pct < 60:
                feedback_lines.append(
                    f"  **ACTION**: Shift macros toward this edge.\n")
            for g_start, g_end in gaps:
                g_len = g_end - g_start
                if g_len > CHANNEL_WIDTH * 5:
                    feedback_lines.append(
                        f"  - Gap [{g_start:.0f}-{g_end:.0f}] = "
                        f"{g_len:.0f}um — candidate for macro "
                        f"relocation\n")
        # Also report edges with zero gaps
        edges_with_gaps = set(id(pe) for pe, _ in poly_gap_info)
        fully_covered = sum(1 for pe in polygon_edges
                            if id(pe) not in edges_with_gaps)
        feedback_lines.append(
            f"\n{fully_covered}/{len(polygon_edges)} polygon edges "
            f"fully covered by macros.\n")
    else:
        for edge_name, gaps in edge_gap_info.items():
            total_gap = sum(g[1] - g[0] for g in gaps)
            edge_len = (CORE_W if edge_name in ("TOP", "BOTTOM")
                        else CORE_H)
            coverage_pct = (1 - total_gap / edge_len) * 100
            feedback_lines.append(
                f"- **{edge_name}**: {coverage_pct:.0f}% covered, "
                f"{len(gaps)} gaps totaling {total_gap:.0f}um\n")
            if coverage_pct < 60:
                feedback_lines.append(
                    f"  **ACTION**: Shift sub-group macros toward "
                    f"{edge_name} edge. Move non-pin edges flush "
                    f"with core boundary.\n")
            for g_start, g_end in gaps:
                g_len = g_end - g_start
                if g_len > CHANNEL_WIDTH * 5:
                    feedback_lines.append(
                        f"  - Gap [{g_start:.0f}-{g_end:.0f}] = "
                        f"{g_len:.0f}um — candidate for macro "
                        f"relocation\n")
    feedback_lines.append("\n")

    # E. Sub-group rearrangement suggestions
    feedback_lines.append("## E. Sub-Group Rearrangement Suggestions\n")

    # Find groups that contribute most to fragmentation
    # (groups whose bounding box crosses between white space components)
    group_bboxes = {}
    for prefix in group_colors:
        gnames = [n for n in names
                  if "/".join(n.split("/")[:min(3, len(n.split("/")))])
                  == prefix]
        if gnames:
            xs = [macros[n]["llx"] for n in gnames] + \
                 [macros[n]["urx"] for n in gnames]
            ys = [macros[n]["lly"] for n in gnames] + \
                 [macros[n]["ury"] for n in gnames]
            group_bboxes[prefix] = {
                "llx": min(xs), "lly": min(ys),
                "urx": max(xs), "ury": max(ys),
                "count": len(gnames),
            }

    # Identify groups that span full core width or height
    # (these create barriers that fragment white space)
    barriers = []
    for prefix, bbox in group_bboxes.items():
        spans_width = (bbox["urx"] - bbox["llx"]) > CORE_W * 0.7
        spans_height = (bbox["ury"] - bbox["lly"]) > CORE_H * 0.7
        if spans_width or spans_height:
            barriers.append((prefix, bbox, spans_width, spans_height))

    if barriers:
        feedback_lines.append(
            "**Barrier groups** (span >70% of core, "
            "fragmenting white space):\n")
        for prefix, bbox, sw, sh in barriers:
            short = prefix.split("/")[-1][:30]
            direction = "horizontally" if sw else "vertically"
            feedback_lines.append(
                f"- **{short}** ({bbox['count']} macros): "
                f"spans {direction} from "
                f"({bbox['llx']:.0f},{bbox['lly']:.0f}) to "
                f"({bbox['urx']:.0f},{bbox['ury']:.0f})\n")
            if sw:
                feedback_lines.append(
                    f"  **Suggestion**: Compact this group "
                    f"toward LEFT or RIGHT edge to open a "
                    f"vertical corridor for central white space. "
                    f"Or split into two sub-groups placed at "
                    f"opposite edges.\n")
            if sh:
                feedback_lines.append(
                    f"  **Suggestion**: Compact this group "
                    f"toward TOP or BOTTOM edge to open a "
                    f"horizontal corridor for central white "
                    f"space.\n")
    else:
        feedback_lines.append(
            "No single group spans >70% of core. "
            "Fragmentation (if any) is from inter-group "
            "layout, not intra-group spread.\n")

    # Identify groups far from center that could swap
    # positions with peripheral groups
    feedback_lines.append("\n**Group centroid positions** "
                          "(sorted by distance to center):\n")
    group_dists = []
    for prefix, bbox in group_bboxes.items():
        cx = (bbox["llx"] + bbox["urx"]) / 2
        cy = (bbox["lly"] + bbox["ury"]) / 2
        dist = math.sqrt((cx - center_x)**2 + (cy - center_y)**2)
        group_dists.append((prefix, cx, cy, dist, bbox["count"]))
    group_dists.sort(key=lambda x: x[3])
    for prefix, cx, cy, dist, cnt in group_dists:
        short = prefix.split("/")[-1][:25]
        loc = "CENTER" if dist < CORE_W * 0.2 else (
            "MID" if dist < CORE_W * 0.35 else "EDGE")
        feedback_lines.append(
            f"- {short} ({cnt} macros): centroid=({cx:.0f},"
            f"{cy:.0f}), dist={dist:.0f}um [{loc}]\n")
    feedback_lines.append("\n")

    # Write feedback markdown
    feedback_path = os.path.join(
        RUN_DIR, "macro_place", iter_fname("whitespace_feedback.md"))
    with open(feedback_path, "w") as f:
        f.writelines(feedback_lines)
    if ITERATION is not None:
        shutil.copy2(feedback_path,
                     os.path.join(RUN_DIR, "macro_place",
                                  "whitespace_feedback.md"))
    print(f"  Feedback saved: {feedback_path}")

    # Add visualization paths and feedback to the report
    report["visualizations"] = {
        "audit_placement": viz1_path,
        "audit_whitespace": viz2_path,
    }
    report["whitespace_feedback_path"] = feedback_path
    report["whitespace_summary"] = {
        "num_components": len(ws_comps),
        "largest_area": ws_comps[0]["area"] if ws_comps else 0,
        "largest_roundness": ws_comps[0]["roundness"]
            if ws_comps else 0,
        "largest_near_center": (
            abs(ws_comps[0]["centroid_x"] - center_x) < CORE_W * 0.25
            and abs(ws_comps[0]["centroid_y"] - center_y) < CORE_H * 0.25
        ) if ws_comps else False,
        "num_fragments_gt_1000um2": len(large_comps),
        "barrier_groups": [b[0].split("/")[-1] for b in barriers],
        "edge_coverage": (
            {edge: round(
                (1 - sum(g[1]-g[0] for g in gaps) /
                 (CORE_W if edge in ("TOP","BOTTOM") else CORE_H))
                * 100, 1)
             for edge, gaps in edge_gap_info.items()}
            if not is_rectilinear else
            {f"edge_{idx}": round(
                (1 - sum(g[1]-g[0] for g in gaps) /
                 max(1e-6, abs(pe[2]-pe[0]) if pe[4]=="H"
                     else abs(pe[3]-pe[1])))
                * 100, 1)
             for idx, (pe, gaps) in enumerate(poly_gap_info)}
        ),
    }

    # Re-save report with visualization data
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2)
    if ITERATION is not None:
        shutil.copy2(out_path,
                     os.path.join(RUN_DIR, "macro_place",
                                  "validation_audit.json"))
    print(f"  Updated audit report with viz data: {out_path}")

except StopIteration:
    pass  # --no-viz path, silently skip
except ImportError as e:
    print(f"\nWARNING: Could not generate visualizations: {e}")
    print("Install matplotlib and numpy: pip install matplotlib numpy")
except Exception as e:
    print(f"\nWARNING: Visualization generation failed: {e}")
    import traceback
    traceback.print_exc()
timings["visualization"] = time.perf_counter() - t0_viz

# End-of-run timing summary
timings["total"] = time.perf_counter() - t_total_start
print("\nTIMING BREAKDOWN")
print("=" * 70)
for tname, elapsed in sorted(timings.items(), key=lambda x: -x[1]):
    if tname != "total":
        print(f"  {tname:40s} {elapsed*1000:8.1f} ms")
print(f"  {'TOTAL':40s} {timings['total']*1000:8.1f} ms")
print("=" * 70)

# Re-save report with updated timings (viz + total now populated)
report["timings_ms"] = {k: round(v * 1000, 1) for k, v in timings.items()}
with open(out_path, "w") as f:
    json.dump(report, f, indent=2)
if ITERATION is not None:
    shutil.copy2(out_path, compat_path)

# ============================================================
# PLACEMENT HISTORY TRACKING
# ============================================================
if ITERATION is not None:
    history_path = os.path.join(RUN_DIR, "macro_place",
                                "placement_history.json")
    history = []
    if os.path.exists(history_path):
        with open(history_path) as f:
            history = json.load(f)

    # Gather metrics for this iteration
    ws_summary = report.get("whitespace_summary", {})
    entry = {
        "iteration": ITERATION,
        "passed": report.get("passed", 0),
        "failed": report.get("failed", 0),
        "all_pass": report.get("all_pass", False),
        "whitespace_roundness": ws_summary.get("largest_roundness", None),
        "edge_coverage": ws_summary.get("edge_coverage", {}),
        "overlap_count": report.get("checks", {}).get(
            "no_macro_macro_overlaps", {}).get("detail", ""),
        "largest_ws_near_center": ws_summary.get(
            "largest_near_center", None),
    }
    history.append(entry)

    with open(history_path, "w") as f:
        json.dump(history, f, indent=2)
    print(f"\nPlacement history updated: {history_path} "
          f"({len(history)} entries)")

    # Regression guard: compare with previous iteration
    if len(history) >= 2:
        prev = history[-2]
        curr = history[-1]
        warnings = []
        # Check roundness regression
        if (prev.get("whitespace_roundness") is not None
                and curr.get("whitespace_roundness") is not None
                and curr["whitespace_roundness"]
                < prev["whitespace_roundness"] - 0.02):
            warnings.append(
                f"  REGRESSION: whitespace roundness dropped "
                f"{prev['whitespace_roundness']:.3f} -> "
                f"{curr['whitespace_roundness']:.3f}")
        # Check edge coverage regression
        prev_cov = prev.get("edge_coverage", {})
        curr_cov = curr.get("edge_coverage", {})
        for edge in prev_cov:
            if edge in curr_cov:
                if curr_cov[edge] < prev_cov[edge] - 2.0:
                    warnings.append(
                        f"  REGRESSION: {edge} coverage dropped "
                        f"{prev_cov[edge]:.1f}% -> {curr_cov[edge]:.1f}%")
        # Check pass count regression
        if curr.get("passed", 0) < prev.get("passed", 0):
            warnings.append(
                f"  REGRESSION: pass count dropped "
                f"{prev['passed']} -> {curr['passed']}")
        if warnings:
            print("\n*** REGRESSION WARNINGS ***")
            for w in warnings:
                print(w)
            # Also save warnings to report
            report["regression_warnings"] = warnings
            with open(out_path, "w") as f:
                json.dump(report, f, indent=2)
            if ITERATION is not None:
                shutil.copy2(out_path,
                             os.path.join(RUN_DIR, "macro_place",
                                          "validation_audit.json"))
        else:
            print("  No regressions detected vs previous iteration.")
