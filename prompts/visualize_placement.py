#!/usr/bin/env python3
"""
Standardized macro placement visualization script.

Usage:
    python3 visualize_placement.py <design_dir> <run_dir> <channel_width> \
        [--iteration N] [--mode full|reference|comparison] \
        [--ref-group NAME] [--output PATH] [--final]

Modes:
    full       — All groups, hierarchy coloring, all 7 elements (default)
    reference  — Single reference group with sub-hierarchy shading
    comparison — Side-by-side: previous iteration (raster) vs current

Inputs:
    <run_dir>/temp/phase5_placement.json  — enriched or flat placement data
    <design_dir>/<design>_*.csv           — design data files

Outputs:
    <run_dir>/macro_place/[NN_]macro.png  — visualization image
"""

import argparse
import colorsys
import csv
import json
import math
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.collections import PatchCollection, LineCollection
import numpy as np


# ============================================================
# ARGUMENT PARSING
# ============================================================
parser = argparse.ArgumentParser(
    description="Standardized macro placement visualization")
parser.add_argument("design_dir", help="Path to design CSV files")
parser.add_argument("run_dir", help="Path to run directory")
parser.add_argument("channel_width", type=float,
                    help="Channel spacing in microns")
parser.add_argument("--iteration", "-n", type=int, default=None,
                    help="Iteration number for output naming")
parser.add_argument("--mode", choices=["full", "reference", "comparison"],
                    default="full", help="Visualization mode")
parser.add_argument("--ref-group", default=None,
                    help="Reference group name (for reference mode)")
parser.add_argument("--output", default=None,
                    help="Custom output path for PNG")
parser.add_argument("--final", action="store_true",
                    help="Use higher DPI (150 vs 100)")
args = parser.parse_args()

DESIGN_DIR = args.design_dir
RUN_DIR = args.run_dir
CHANNEL_WIDTH = args.channel_width
ITERATION = args.iteration
MODE = args.mode
REF_GROUP = args.ref_group
DPI = 150 if args.final else 100


def iter_fname(base):
    """Return 'NN_base' if iteration is set, else 'base'."""
    if ITERATION is not None:
        return f"{ITERATION:02d}_{base}"
    return base


# ============================================================
# AUTO-DISCOVER DESIGN NAME
# ============================================================
design_name = None
for f in os.listdir(DESIGN_DIR):
    if f.endswith("_floorplan.csv"):
        design_name = f.replace("_floorplan.csv", "")
        break
if not design_name:
    for f in os.listdir(DESIGN_DIR):
        if f.endswith("_macro.csv"):
            design_name = f.replace("_macro.csv", "")
            break
if not design_name:
    print(f"ERROR: Cannot detect design name from {DESIGN_DIR}")
    sys.exit(1)


# ============================================================
# FIXED COLOR PALETTE FOR GROUPS
# ============================================================
GROUP_PALETTE = [
    "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728",
    "#9467bd", "#8c564b", "#e377c2", "#7f7f7f",
    "#bcbd22", "#17becf", "#aec7e8", "#ffbb78",
    "#98df8a", "#ff9896", "#c5b0d5", "#c49c94",
]


def get_group_color(group_name, group_colors, group_index):
    """Get color for a group, using JSON-specified or palette."""
    if group_name in group_colors:
        return group_colors[group_name]
    return GROUP_PALETTE[group_index % len(GROUP_PALETTE)]


def sub_group_color(parent_hex, sub_idx, total_subs):
    """Vary saturation/value of parent color for sub-group shading."""
    parent_hex = parent_hex.lstrip("#")
    r, g, b = (int(parent_hex[i:i+2], 16) / 255.0 for i in (0, 2, 4))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    # Spread saturation and value across sub-groups
    if total_subs <= 1:
        return f"#{parent_hex}"
    frac = sub_idx / max(1, total_subs - 1)
    new_s = max(0.2, min(1.0, s * (0.5 + 0.5 * frac)))
    new_v = max(0.4, min(1.0, v * (0.7 + 0.3 * (1 - frac))))
    nr, ng, nb = colorsys.hsv_to_rgb(h, new_s, new_v)
    return f"#{int(nr*255):02x}{int(ng*255):02x}{int(nb*255):02x}"


# ============================================================
# LOAD FLOORPLAN DATA
# ============================================================
core_rects = []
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
    print("ERROR: No core boundary in floorplan CSV")
    sys.exit(1)

CORE_LLX = min(r["llx"] for r in core_rects)
CORE_LLY = min(r["lly"] for r in core_rects)
CORE_URX = max(r["urx"] for r in core_rects)
CORE_URY = max(r["ury"] for r in core_rects)


def _core_boundary_segments(rects):
    """Return outer boundary line segments for a union of rectangles.

    Shared edges between adjacent sub-rectangles are excluded.
    Returns list of ((x1,y1),(x2,y2)) suitable for LineCollection.
    """
    from collections import defaultdict, Counter
    if len(rects) <= 1 and rects:
        r = rects[0]
        return [
            ((r["llx"], r["lly"]), (r["urx"], r["lly"])),
            ((r["urx"], r["lly"]), (r["urx"], r["ury"])),
            ((r["urx"], r["ury"]), (r["llx"], r["ury"])),
            ((r["llx"], r["ury"]), (r["llx"], r["lly"])),
        ]
    h_segments = Counter()
    v_segments = Counter()
    for r in rects:
        llx, lly, urx, ury = r["llx"], r["lly"], r["urx"], r["ury"]
        h_segments[(lly, llx, urx, 1)] += 1
        h_segments[(ury, llx, urx, -1)] += 1
        v_segments[(llx, lly, ury, 1)] += 1
        v_segments[(urx, lly, ury, -1)] += 1
    segs_out = []
    # Horizontal
    h_by_y = defaultdict(list)
    for (y, xmin, xmax, d), cnt in h_segments.items():
        h_by_y[y].append((xmin, xmax, d, cnt))
    for y, segs in h_by_y.items():
        events = []
        for xmin, xmax, d, cnt in segs:
            events.append((xmin, 'start', d, cnt))
            events.append((xmax, 'end', d, cnt))
        events.sort(key=lambda e: (e[0], 0 if e[1] == 'start' else 1))
        active = defaultdict(int)
        prev_x = None
        for x, typ, d, cnt in events:
            if prev_x is not None and prev_x < x - 1e-6:
                net_pos = active[1] % 2 == 1
                net_neg = active[-1] % 2 == 1
                if net_pos and not net_neg:
                    segs_out.append(((prev_x, y), (x, y)))
                elif net_neg and not net_pos:
                    segs_out.append(((x, y), (prev_x, y)))
            if typ == 'start':
                active[d] += cnt
            else:
                active[d] -= cnt
            prev_x = x
    # Vertical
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
                    segs_out.append(((x, prev_y), (x, y_val)))
                elif net_neg and not net_pos:
                    segs_out.append(((x, y_val), (x, prev_y)))
            if typ == 'start':
                active[d] += cnt
            else:
                active[d] -= cnt
            prev_y = y_val
    return segs_out


core_boundary_segs = _core_boundary_segments(core_rects)

# Die boundary (if present)
die_rect = None
with open(fp_path) as f:
    for row in csv.DictReader(f):
        if row["Type"].strip() == "die":
            die_rect = {
                "llx": float(row["llx"]), "lly": float(row["lly"]),
                "urx": float(row["urx"]), "ury": float(row["ury"]),
            }
            break


# ============================================================
# LOAD IO DATA
# ============================================================
ios = []
io_path = os.path.join(DESIGN_DIR, f"{design_name}_io.csv")
if os.path.exists(io_path):
    with open(io_path) as f:
        for row in csv.DictReader(f):
            ios.append({
                "name": row.get("Name", row.get("name", "")),
                "x": float(row.get("x", row.get("X", 0))),
                "y": float(row.get("y", row.get("Y", 0))),
            })


# ============================================================
# LOAD MASTER DATA (dimensions)
# ============================================================
master_dims = {}
master_path = os.path.join(DESIGN_DIR, f"{design_name}_master.csv")
if os.path.exists(master_path):
    with open(master_path) as f:
        for row in csv.DictReader(f):
            name = row.get("Master", row.get("master", ""))
            master_dims[name] = {
                "width": float(row.get("Width", row.get("width", 0))),
                "height": float(row.get("Height", row.get("height", 0))),
            }


# ============================================================
# LOAD MASTER PIN DATA (for pin edge highlighting)
# ============================================================
master_pins = {}  # master_name -> list of {x, y, name}
pin_path = os.path.join(DESIGN_DIR, f"{design_name}_master_pin.csv")
if os.path.exists(pin_path):
    with open(pin_path) as f:
        for row in csv.DictReader(f):
            mname = row.get("Master", row.get("master", ""))
            if mname not in master_pins:
                master_pins[mname] = []
            master_pins[mname].append({
                "x": float(row.get("x", row.get("X", 0))),
                "y": float(row.get("y", row.get("Y", 0))),
                "name": row.get("Pin", row.get("pin", "")),
            })

# Load net data to filter signal pins only
net_pins = set()  # set of (macro_instance, pin_name) that have connections
net_path = os.path.join(DESIGN_DIR, f"{design_name}_net.csv")
if os.path.exists(net_path):
    with open(net_path) as f:
        for row in csv.DictReader(f):
            inst = row.get("Instance", row.get("instance", ""))
            pin = row.get("Pin", row.get("pin", ""))
            if inst and pin:
                net_pins.add((inst, pin))


# ============================================================
# LOAD MACRO DATA
# ============================================================
macro_info = {}  # name -> {master, ...}
macro_path = os.path.join(DESIGN_DIR, f"{design_name}_macro.csv")
if os.path.exists(macro_path):
    with open(macro_path) as f:
        for row in csv.DictReader(f):
            name = row.get("Name", row.get("name", ""))
            master = row.get("Master", row.get("master", ""))
            macro_info[name] = {"master": master}


# ============================================================
# LOAD PLACEMENT JSON
# ============================================================
placement_path = os.path.join(RUN_DIR, "temp", "phase5_placement.json")
with open(placement_path) as f:
    placement_data = json.load(f)

# Support both enriched and flat formats
if "macros" in placement_data:
    macros = placement_data["macros"]
    groups_info = placement_data.get("groups", {})
else:
    # Flat format: {name: {llx, lly, orient}}
    macros = {}
    for name, data in placement_data.items():
        if isinstance(data, dict) and "llx" in data:
            master = macro_info.get(name, {}).get("master", "")
            dims = master_dims.get(master, {"width": 0, "height": 0})
            macros[name] = {
                "llx": data["llx"], "lly": data["lly"],
                "orient": data.get("orient", "R0"),
                "width": dims["width"], "height": dims["height"],
                "master": master,
                "group": "",
                "sub_group": "",
            }
    groups_info = {}

# Ensure all macros have required fields
for name, m in macros.items():
    if "width" not in m or m.get("width", 0) == 0:
        master = m.get("master", macro_info.get(name, {}).get("master", ""))
        dims = master_dims.get(master, {"width": 0, "height": 0})
        m["width"] = dims["width"]
        m["height"] = dims["height"]
        m["master"] = master
    m.setdefault("group", "")
    m.setdefault("sub_group", "")
    m.setdefault("orient", "R0")

# Build group assignments if not from enriched format
all_groups = sorted(set(m["group"] for m in macros.values() if m["group"]))
if not all_groups:
    # Try to infer groups from hierarchy
    for name, m in macros.items():
        parts = name.split("/")
        if len(parts) > 1:
            m["group"] = parts[0]
        else:
            m["group"] = "ungrouped"
    all_groups = sorted(set(m["group"] for m in macros.values()))

# Build group color map
group_colors = {}
for gname, ginfo in groups_info.items():
    if "color" in ginfo:
        group_colors[gname] = ginfo["color"]

group_color_map = {}
for idx, gname in enumerate(all_groups):
    group_color_map[gname] = get_group_color(gname, group_colors, idx)


# ============================================================
# PIN EDGE COMPUTATION
# ============================================================
def compute_pin_edges(macro_name, m):
    """
    For a placed macro, determine which edges have signal pins and
    compute min-max span on each edge. Returns list of line segments:
    [(x1, y1, x2, y2), ...] in absolute coordinates.
    """
    master = m.get("master", macro_info.get(macro_name, {}).get("master", ""))
    pins = master_pins.get(master, [])
    if not pins:
        return []

    w = m["width"]
    h = m["height"]
    orient = m.get("orient", "R0")
    llx = m["llx"]
    lly = m["lly"]

    # Collect pin positions in R0 frame, then transform
    edge_pins = {"left": [], "right": [], "bottom": [], "top": []}
    tol = 0.5  # tolerance for edge detection

    for p in pins:
        px, py = p["x"], p["y"]

        # Transform pin to oriented frame
        if orient == "R0":
            tx, ty = px, py
        elif orient == "MY":
            tx, ty = w - px, py
        elif orient == "MX":
            tx, ty = px, h - py
        elif orient == "R180":
            tx, ty = w - px, h - py
        else:
            tx, ty = px, py

        # Classify to edge
        if tx < tol:
            edge_pins["left"].append(ty)
        elif tx > w - tol:
            edge_pins["right"].append(ty)
        if ty < tol:
            edge_pins["bottom"].append(tx)
        elif ty > h - tol:
            edge_pins["top"].append(tx)

    segments = []
    for edge, coords in edge_pins.items():
        if not coords:
            continue
        lo, hi = min(coords), max(coords)
        if edge == "left":
            segments.append((llx, lly + lo, llx, lly + hi))
        elif edge == "right":
            segments.append((llx + w, lly + lo, llx + w, lly + hi))
        elif edge == "bottom":
            segments.append((llx + lo, lly, llx + hi, lly))
        elif edge == "top":
            segments.append((llx + lo, lly + h, llx + hi, lly + h))

    return segments


# ============================================================
# CONNECTIVITY DATA (for flylines)
# ============================================================
def load_connectivity():
    """Load net connectivity for flyline computation."""
    net_path_local = os.path.join(DESIGN_DIR, f"{design_name}_net.csv")
    if not os.path.exists(net_path_local):
        return {}, {}

    # net -> list of macro instances
    net_macros = {}
    with open(net_path_local) as f:
        for row in csv.DictReader(f):
            net = row.get("Net", row.get("net", ""))
            inst = row.get("Instance", row.get("instance", ""))
            if net and inst and inst in macros:
                net_macros.setdefault(net, set()).add(inst)

    # Compute macro-to-macro connections
    macro_connections = {}  # (m1, m2) -> count
    for net, insts in net_macros.items():
        insts = list(insts)
        for i in range(len(insts)):
            for j in range(i + 1, len(insts)):
                key = tuple(sorted([insts[i], insts[j]]))
                macro_connections[key] = macro_connections.get(key, 0) + 1

    return net_macros, macro_connections


# ============================================================
# RENDERING
# ============================================================
def get_macro_centroid(m):
    return (m["llx"] + m["width"] / 2, m["lly"] + m["height"] / 2)


def render_full(ax):
    """Render full-chip placement with all 7 elements."""

    # 1. Draw die boundary
    if die_rect:
        ax.add_patch(mpatches.Rectangle(
            (die_rect["llx"], die_rect["lly"]),
            die_rect["urx"] - die_rect["llx"],
            die_rect["ury"] - die_rect["lly"],
            fill=False, edgecolor="gray", linewidth=1.5,
            linestyle="-", label="Die boundary"))

    # 2. Draw core boundary (rectilinear-aware, no shared internal edges)
    if core_boundary_segs:
        lc = LineCollection(core_boundary_segs, colors="black", linewidths=2.0,
                            label="Core boundary")
        ax.add_collection(lc)

    # 3. Draw group boundaries (dashed)
    for gname, ginfo in groups_info.items():
        color = group_color_map.get(gname, "#999999")
        ax.add_patch(mpatches.Rectangle(
            (ginfo["llx"], ginfo["lly"]),
            ginfo["urx"] - ginfo["llx"],
            ginfo["ury"] - ginfo["lly"],
            fill=False, edgecolor=color, linewidth=1.5,
            linestyle="--", label=f"Group: {gname}"))

    # 4. Draw macros using PatchCollection for speed
    patches = []
    facecolors = []
    edgecolors = []
    for name, m in macros.items():
        color = group_color_map.get(m["group"], "#cccccc")
        rect = mpatches.Rectangle(
            (m["llx"], m["lly"]), m["width"], m["height"])
        patches.append(rect)
        facecolors.append(color + "80")  # alpha via hex
        edgecolors.append(color)

    if patches:
        pc = PatchCollection(patches, match_original=False)
        pc.set_facecolor(facecolors)
        pc.set_edgecolor(edgecolors)
        pc.set_linewidth(0.8)
        ax.add_collection(pc)

    # 5. Pin edge highlighting using LineCollection
    pin_segments = []
    for name, m in macros.items():
        segs = compute_pin_edges(name, m)
        for s in segs:
            pin_segments.append([(s[0], s[1]), (s[2], s[3])])

    if pin_segments:
        lc = LineCollection(pin_segments, colors="red",
                            linewidths=2.0, label="Pin edges")
        ax.add_collection(lc)

    # 6. IO pins (edge markers)
    if ios:
        io_x = [p["x"] for p in ios]
        io_y = [p["y"] for p in ios]
        ax.scatter(io_x, io_y, c="green", s=3, marker="|",
                   alpha=0.6, label=f"IO pins ({len(ios)})", zorder=5)

    # 7. Macro labels (only if not too many)
    if len(macros) <= 500:
        for name, m in macros.items():
            cx, cy = get_macro_centroid(m)
            short = name.split("/")[-1][:15]
            ax.text(cx, cy, short, fontsize=3, ha="center", va="center",
                    alpha=0.7)

    # 8. Flylines
    _, macro_connections = load_connectivity()

    # Intra-group flylines (thin, colored)
    intra_segs = []
    intra_colors = []
    inter_segs = []
    inter_widths = []
    inter_labels = []

    for (m1, m2), count in macro_connections.items():
        if m1 not in macros or m2 not in macros:
            continue
        c1 = get_macro_centroid(macros[m1])
        c2 = get_macro_centroid(macros[m2])
        g1 = macros[m1]["group"]
        g2 = macros[m2]["group"]

        if g1 == g2:
            intra_segs.append([c1, c2])
            intra_colors.append(
                group_color_map.get(g1, "#cccccc") + "30")
        else:
            inter_segs.append([c1, c2])
            inter_widths.append(min(3.0, 0.5 + count * 0.1))

    if intra_segs:
        lc_intra = LineCollection(intra_segs, colors=intra_colors,
                                  linewidths=0.3, zorder=1)
        ax.add_collection(lc_intra)

    if inter_segs:
        lc_inter = LineCollection(inter_segs, colors="#ff000030",
                                  linewidths=inter_widths, zorder=1)
        ax.add_collection(lc_inter)

    # Channel shading (light gray between macro stacks)
    # Skipped for speed — channels are visible as gaps between macros


def render_reference(ax):
    """Render reference group with sub-hierarchy shading."""
    if not REF_GROUP:
        print("ERROR: --ref-group required for reference mode")
        sys.exit(1)

    # Filter macros to reference group
    ref_macros = {n: m for n, m in macros.items()
                  if m["group"] == REF_GROUP}

    if not ref_macros:
        print(f"ERROR: No macros found in group '{REF_GROUP}'")
        sys.exit(1)

    # Get sub-groups within reference
    sub_groups = sorted(set(m["sub_group"] for m in ref_macros.values()
                            if m["sub_group"]))
    if not sub_groups:
        sub_groups = [REF_GROUP]
        for m in ref_macros.values():
            m["sub_group"] = REF_GROUP

    parent_color = group_color_map.get(REF_GROUP, GROUP_PALETTE[0])
    sg_colors = {}
    for idx, sg in enumerate(sub_groups):
        sg_colors[sg] = sub_group_color(parent_color, idx, len(sub_groups))

    # Draw group boundary
    if REF_GROUP in groups_info:
        gi = groups_info[REF_GROUP]
        ax.add_patch(mpatches.Rectangle(
            (gi["llx"], gi["lly"]),
            gi["urx"] - gi["llx"], gi["ury"] - gi["lly"],
            fill=False, edgecolor="black", linewidth=2.0,
            linestyle="--", label=f"Group: {REF_GROUP}"))

    # Core boundary (rectilinear-aware, no shared internal edges)
    if core_boundary_segs:
        lc = LineCollection(core_boundary_segs, colors="black", linewidths=1.5,
                            alpha=0.3)
        ax.add_collection(lc)

    # Macros with sub-group coloring
    patches = []
    facecolors = []
    edgecolors = []
    for name, m in ref_macros.items():
        sg = m["sub_group"]
        color = sg_colors.get(sg, parent_color)
        rect = mpatches.Rectangle(
            (m["llx"], m["lly"]), m["width"], m["height"])
        patches.append(rect)
        facecolors.append(color + "90")
        edgecolors.append(color)

    if patches:
        pc = PatchCollection(patches, match_original=False)
        pc.set_facecolor(facecolors)
        pc.set_edgecolor(edgecolors)
        pc.set_linewidth(0.8)
        ax.add_collection(pc)

    # Pin edges
    pin_segments = []
    for name, m in ref_macros.items():
        segs = compute_pin_edges(name, m)
        for s in segs:
            pin_segments.append([(s[0], s[1]), (s[2], s[3])])

    if pin_segments:
        lc = LineCollection(pin_segments, colors="red",
                            linewidths=2.0, label="Pin edges")
        ax.add_collection(lc)

    # Labels
    for name, m in ref_macros.items():
        cx, cy = get_macro_centroid(m)
        short = name.split("/")[-1][:15]
        ax.text(cx, cy, short, fontsize=4, ha="center", va="center",
                alpha=0.7)

    # Legend for sub-groups
    for sg in sub_groups:
        ax.plot([], [], color=sg_colors[sg], linewidth=5,
                label=sg.split("/")[-1])


def render_comparison():
    """Side-by-side comparison: previous iteration (raster) vs current."""
    if ITERATION is None or ITERATION < 2:
        print("ERROR: comparison mode requires --iteration >= 2")
        sys.exit(1)

    prev_iter = ITERATION - 1
    prev_fname = f"{prev_iter:02d}_macro.png"
    prev_path = os.path.join(RUN_DIR, "macro_place", prev_fname)

    if not os.path.exists(prev_path):
        print(f"WARNING: Previous iteration image not found: {prev_path}")
        print("Falling back to full mode")
        fig, ax = plt.subplots(1, 1, figsize=(16, 14))
        render_full(ax)
        return fig

    # Load previous as raster
    prev_img = plt.imread(prev_path)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(28, 14))

    # Left: previous iteration (raster)
    ax1.imshow(prev_img)
    ax1.set_title(f"Iteration {prev_iter}", fontsize=14)
    ax1.axis("off")

    # Right: current iteration (vector)
    render_full(ax2)
    ax2.set_title(f"Iteration {ITERATION}", fontsize=14)

    # Load history for metric deltas
    history_path = os.path.join(RUN_DIR, "macro_place",
                                "placement_history.json")
    if os.path.exists(history_path):
        with open(history_path) as f:
            history = json.load(f)
        prev_entry = next((e for e in history
                           if e["iteration"] == prev_iter), None)
        curr_entry = next((e for e in history
                           if e["iteration"] == ITERATION), None)
        if prev_entry and curr_entry:
            delta_pass = (curr_entry.get("passed", 0)
                          - prev_entry.get("passed", 0))
            sign = "+" if delta_pass >= 0 else ""
            fig.suptitle(
                f"{design_name} — Iteration {prev_iter} vs {ITERATION} | "
                f"Pass delta: {sign}{delta_pass}",
                fontsize=16, fontweight="bold")
        else:
            fig.suptitle(
                f"{design_name} — Iteration {prev_iter} vs {ITERATION}",
                fontsize=16, fontweight="bold")
    else:
        fig.suptitle(
            f"{design_name} — Iteration {prev_iter} vs {ITERATION}",
            fontsize=16, fontweight="bold")

    return fig


# ============================================================
# MAIN
# ============================================================
print(f"Visualizing: {design_name}")
print(f"  Mode: {MODE}")
print(f"  Macros: {len(macros)}")
print(f"  Groups: {len(all_groups)}")
if ITERATION is not None:
    print(f"  Iteration: {ITERATION}")

os.makedirs(os.path.join(RUN_DIR, "macro_place"), exist_ok=True)

if MODE == "comparison":
    fig = render_comparison()
else:
    fig, ax = plt.subplots(1, 1, figsize=(16, 14))

    if MODE == "reference":
        render_reference(ax)
        title_mode = f"Reference: {REF_GROUP}"
    else:
        render_full(ax)
        title_mode = "Full Chip"

    # Set axis limits
    margin = max(CORE_URX - CORE_LLX, CORE_URY - CORE_LLY) * 0.03
    ax.set_xlim(CORE_LLX - margin, CORE_URX + margin)
    ax.set_ylim(CORE_LLY - margin, CORE_URY + margin)
    ax.set_aspect("equal")

    iter_str = f" (Iter {ITERATION})" if ITERATION else ""
    ax.set_title(f"{design_name} — {title_mode}{iter_str} | "
                 f"{len(macros)} macros", fontsize=14)
    ax.set_xlabel("X (um)")
    ax.set_ylabel("Y (um)")
    ax.grid(True, alpha=0.15)

    # Legend outside plot
    ax.legend(loc="upper left", fontsize=7,
              bbox_to_anchor=(1.01, 1), borderaxespad=0)

# Determine output path
if args.output:
    out_path = args.output
else:
    out_path = os.path.join(RUN_DIR, "macro_place",
                            iter_fname("macro.png"))

plt.tight_layout()
plt.savefig(out_path, dpi=DPI, bbox_inches="tight")
plt.close()

# Also save unprefixed copy for backward compat
if ITERATION is not None and not args.output:
    import shutil
    compat = os.path.join(RUN_DIR, "macro_place", "macro.png")
    shutil.copy2(out_path, compat)

print(f"Visualization saved: {out_path}")
