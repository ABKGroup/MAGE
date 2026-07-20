#!/usr/bin/env python3
"""
Generic Macro Placement Analysis: CMP (Reference) vs Target.
Works for any design with hierarchical macro names (ariane, bsg_chip, tabla, etc.).
Follows ANALYSIS_V1.md steps 1-6.
"""
import argparse
import csv
import math
import os
import re
import sys
import time
from collections import defaultdict, deque
from itertools import combinations

import numpy as np

# =========================================================================
# CLI
# =========================================================================

def parse_args():
    p = argparse.ArgumentParser(description="Generic macro placement analysis: CMP vs Target")
    p.add_argument("--design", required=True, help="Design name (e.g., ariane, bsg_chip)")
    p.add_argument("--target-dir", required=True, help="Target run directory")
    p.add_argument("--ref-dir", required=True, help="Reference (CMP) run directory")
    p.add_argument("--output-dir", required=True, help="Output directory for analysis_suggestion.md")
    p.add_argument("--group-depth", type=int, default=None, help="Override: hierarchy depth for group level")
    p.add_argument("--subgroup-depth", type=int, default=None, help="Override: hierarchy depth for sub-group level")
    p.add_argument("--subsubgroup-depth", type=int, default=None, help="Override: hierarchy depth for sub-sub-group level")
    p.add_argument("--k-neighbors", type=int, default=8, help="K for KNN neighbor analysis (default: 8)")
    return p.parse_args()

# =========================================================================
# Data Loading
# =========================================================================

def load_macros(path):
    """Load macro placement CSV -> dict {name: {master, x, y, w, h, orient, cx, cy}}."""
    macros = {}
    with open(path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = row['Name']
            x, y = float(row['X']), float(row['Y'])
            w, h = float(row['Width']), float(row['Height'])
            macros[name] = {
                'master': row['Master'], 'x': x, 'y': y,
                'w': w, 'h': h, 'orient': row['Orient'],
                'cx': x + w / 2, 'cy': y + h / 2,
            }
    return macros


def load_ios(path):
    """Load IO positions -> dict {name: {x, y}}."""
    ios = {}
    with open(path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            ios[row['Name']] = {'x': float(row['X']), 'y': float(row['Y'])}
    return ios


def load_floorplan(path):
    """Load floorplan CSV -> {llx, lly, urx, ury}."""
    with open(path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row['Type'].startswith('core'):
                return {
                    'llx': float(row['llx']), 'lly': float(row['lly']),
                    'urx': float(row['urx']), 'ury': float(row['ury']),
                }
    return None


def parse_egr(path):
    """Parse eGR.rpt -> dict of metrics."""
    data = {}
    layer_wl = {}
    layer_vias = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            m = re.search(r'([\d.]+)%\s*H\s*\+\s*([\d.]+)%\s*V', line)
            if m and 'Overflow' in line:
                data['overflow_h'] = float(m.group(1))
                data['overflow_v'] = float(m.group(2))
            if 'Total half perimeter' in line:
                m2 = re.search(r':\s*(\d+)um', line)
                if m2:
                    data['hpwl'] = int(m2.group(1))
            if 'Total length:' in line and 'number of vias:' in line:
                m3 = re.search(r'Total length:\s*(\d+)um.*number of vias:\s*(\d+)', line)
                if m3:
                    data['total_wl'] = int(m3.group(1))
                    data['total_vias'] = int(m3.group(2))
            if 'clock nets wire length:' in line:
                m4 = re.search(r'wire length:\s*(\d+)um.*number of vias:\s*(\d+)', line)
                if m4:
                    data['clock_wl'] = int(m4.group(1))
                    data['clock_vias'] = int(m4.group(2))
            m5 = re.match(r'\[NR-eGR\]\s+(metal\d+)\s+\(\d+[HV]\)\s+(\d+)\s+(\d+)', line)
            if m5:
                layer_wl[m5.group(1)] = int(m5.group(2))
                layer_vias[m5.group(1)] = int(m5.group(3))
    data['layer_wl'] = layer_wl
    data['layer_vias'] = layer_vias
    return data

# =========================================================================
# Hierarchy Auto-Discovery
# =========================================================================

def discover_hierarchy(macro_names, group_depth=None, subgroup_depth=None,
                       subsubgroup_depth=None):
    """
    Auto-discover hierarchy levels from macro names.
    Returns (lcp, branch_levels, hier_map) where hier_map maps each macro name
    to {'group': ..., 'full_group': ..., 'full_sub_group': ...}.
    """
    all_parts = [name.split('/') for name in macro_names]
    min_depth = min(len(p) for p in all_parts)

    # 1. Find LCP (longest common prefix)
    lcp = 0
    for d in range(min_depth):
        components = set(p[d] for p in all_parts)
        if len(components) == 1:
            lcp = d + 1
        else:
            break

    lcp_str = '/'.join(all_parts[0][:lcp]) + '/' if lcp > 0 else ''

    # 2. Find branching levels (levels after LCP where >1 unique component exists)
    branch_levels = []
    for d in range(lcp, min_depth):
        components = set(p[d] for p in all_parts)
        if len(components) > 1:
            branch_levels.append(d)

    # If we don't have enough branching levels, also check deeper levels
    # using partial name analysis (some macros may have different depths)
    if len(branch_levels) < 3:
        max_depth = max(len(p) for p in all_parts)
        for d in range(min_depth, max_depth):
            parts_at_depth = [p[d] for p in all_parts if len(p) > d]
            if len(parts_at_depth) > 1:
                components = set(parts_at_depth)
                if len(components) > 1:
                    branch_levels.append(d)
            if len(branch_levels) >= 3:
                break

    # Ensure we have at least one branching level
    if not branch_levels:
        # Fallback: use the first level after LCP
        branch_levels = [lcp] if lcp < min_depth else [0]

    # 3. Use user overrides if provided
    if group_depth is not None:
        bl0 = group_depth
    else:
        bl0 = branch_levels[0]

    if subgroup_depth is not None:
        bl1 = subgroup_depth
    else:
        bl1 = branch_levels[1] if len(branch_levels) > 1 else bl0

    if subsubgroup_depth is not None:
        bl2 = subsubgroup_depth
    else:
        bl2 = branch_levels[2] if len(branch_levels) > 2 else bl1

    # 4. Build hierarchy map
    hier_map = {}
    group_counts = defaultdict(int)
    subgroup_counts = defaultdict(int)
    subsubgroup_counts = defaultdict(int)

    for name in macro_names:
        parts = name.split('/')
        group = parts[bl0] if bl0 < len(parts) else parts[-1]
        full_group = '/'.join(parts[lcp:bl1 + 1]) if bl1 < len(parts) else '/'.join(parts[lcp:])
        full_sub_group = '/'.join(parts[lcp:bl2 + 1]) if bl2 < len(parts) else '/'.join(parts[lcp:])

        hier_map[name] = {
            'group': group,
            'full_group': full_group,
            'full_sub_group': full_sub_group,
            'parts': parts,
        }
        group_counts[group] += 1
        subgroup_counts[full_group] += 1
        subsubgroup_counts[full_sub_group] += 1

    # Print summary
    print(f"  Hierarchy: LCP={lcp} ({lcp_str})")
    print(f"    Group level: {bl0} -> {len(group_counts)} groups: {', '.join(sorted(group_counts.keys())[:6])}"
          f"{'...' if len(group_counts) > 6 else ''}")
    print(f"    Sub-group level: {bl1} -> {len(subgroup_counts)} sub-groups")
    print(f"    Sub-sub-group level: {bl2} -> {len(subsubgroup_counts)} sub-sub-groups")

    # Detailed group listing
    print("  Group details:")
    for g in sorted(group_counts.keys()):
        print(f"    {g}: {group_counts[g]} macros")
        # Show sub-groups within this group
        sgs = defaultdict(int)
        for name, h in hier_map.items():
            if h['group'] == g:
                sgs[h['full_group']] += 1
        for sg in sorted(sgs.keys()):
            if sg != g:  # Only show if sub-group differs
                print(f"      {sg}: {sgs[sg]} macros")

    return lcp, (bl0, bl1, bl2), hier_map

# =========================================================================
# Net Classification (streaming, optimized macro matching)
# =========================================================================

def build_macro_prefix_matcher(macro_names):
    """
    Build a sorted list of macro names for fast prefix matching.
    Returns a function that maps an instance path to its macro name (or None).
    """
    # Direct lookup is fastest when inst == macro_name exactly
    macro_set = set(macro_names)
    # For prefix matching, sort names and use binary search
    sorted_names = sorted(macro_names)

    def match(inst):
        # Fast path: exact match
        if inst in macro_set:
            return inst
        # Try truncating at each '/' from the end
        idx = len(inst)
        while True:
            idx = inst.rfind('/', 0, idx)
            if idx == -1:
                break
            prefix = inst[:idx]
            if prefix in macro_set:
                return prefix
        return None

    return match


def classify_nets_streaming(net_csv_path, macro_names, io_names):
    """
    Stream through net CSV, classify nets, build macro-net connectivity.
    Net format: comma-separated entries. First entry is net name/driver.
    Each entry is "inst_path [pin_name]".
    Returns (counts, macro_to_nets, net_info).
    """
    macro_match = build_macro_prefix_matcher(macro_names)
    io_set = set(io_names)

    counts = {'io': 0, 'macro_macro': 0, 'macro_logic': 0, 'logic_only': 0}
    macro_to_nets = defaultdict(set)
    net_info = {}  # net_id -> {macros, has_io, has_stdcell, pin_count}

    net_id = 0
    t0 = time.time()
    with open(net_csv_path) as f:
        for line_no, line in enumerate(f):
            line = line.strip()
            if not line or line.startswith('Name,') or line.startswith('#'):
                continue

            fields = line.split(',')
            # First field is the net name (driver instance)
            net_name = fields[0].strip()

            has_macro = False
            has_io = False
            has_stdcell = False
            net_macro_list = []

            for field in fields:
                field = field.strip()
                if not field:
                    continue
                # Split "inst_path pin_name" on last space
                space_idx = field.rfind(' ')
                inst = field[:space_idx] if space_idx != -1 else field

                # IO detection: in io_set, or no '/' in inst (top-level)
                if inst in io_set:
                    has_io = True
                    continue
                if '/' not in inst:
                    has_io = True
                    continue

                # Macro matching
                macro = macro_match(inst)
                if macro:
                    has_macro = True
                    if macro not in net_macro_list:
                        net_macro_list.append(macro)
                else:
                    has_stdcell = True

            # Classify
            if has_io:
                counts['io'] += 1
            elif has_macro and not has_stdcell:
                counts['macro_macro'] += 1
            elif has_macro and has_stdcell:
                counts['macro_logic'] += 1
            else:
                counts['logic_only'] += 1

            # Store macro-touching nets
            if has_macro and net_macro_list:
                net_info[net_id] = {
                    'macros': net_macro_list,
                    'has_io': has_io,
                    'has_stdcell': has_stdcell,
                    'pin_count': len(fields),
                    'name': net_name,
                }
                for m in net_macro_list:
                    macro_to_nets[m].add(net_id)

            net_id += 1

            if line_no % 200000 == 0 and line_no > 0:
                elapsed = time.time() - t0
                print(f"    Processed {line_no:,} lines ({elapsed:.1f}s)...")

    elapsed = time.time() - t0
    print(f"    Done: {net_id:,} nets in {elapsed:.1f}s")
    return counts, macro_to_nets, net_info

# =========================================================================
# Geometry Helpers
# =========================================================================

def bbox(positions):
    """Bounding box of [(x,y), ...] -> (x0, y0, x1, y1)."""
    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    return min(xs), min(ys), max(xs), max(ys)


def bbox_area(positions):
    if len(positions) < 2:
        return 0.0
    x0, y0, x1, y1 = bbox(positions)
    return max(x1 - x0, 1.0) * max(y1 - y0, 1.0)


def centroid(positions):
    n = len(positions)
    if n == 0:
        return (0.0, 0.0)
    return (sum(p[0] for p in positions) / n, sum(p[1] for p in positions) / n)


def manhattan_dist(p1, p2):
    return abs(p1[0] - p2[0]) + abs(p1[1] - p2[1])

# =========================================================================
# Grouping Helpers
# =========================================================================

def group_by_level(macros, hier_map, level_key):
    groups = defaultdict(list)
    for name in macros:
        if name in hier_map:
            groups[hier_map[name][level_key]].append(name)
    return groups


def compute_group_centroids(macros, hier_map, level_key):
    groups = defaultdict(list)
    for name, m in macros.items():
        if name in hier_map:
            groups[hier_map[name][level_key]].append((m['cx'], m['cy']))
    return {g: centroid(pts) for g, pts in groups.items()}


def compute_group_spreads(macros, hier_map, level_key):
    groups = defaultdict(list)
    for name, m in macros.items():
        if name in hier_map:
            groups[hier_map[name][level_key]].append((m['cx'], m['cy']))
    spreads = {}
    for g, pts in groups.items():
        if len(pts) >= 2:
            x0, y0, x1, y1 = bbox(pts)
            spreads[g] = {'bbox_w': x1 - x0, 'bbox_h': y1 - y0,
                          'area': (x1 - x0) * (y1 - y0), 'n': len(pts)}
        else:
            spreads[g] = {'bbox_w': 0, 'bbox_h': 0, 'area': 0, 'n': len(pts)}
    return spreads


def count_shared_nets_between_groups(net_info, hier_map, level_key):
    pair_nets = defaultdict(int)
    for nid, ni in net_info.items():
        groups_in_net = set()
        for m in ni['macros']:
            if m in hier_map:
                groups_in_net.add(hier_map[m][level_key])
        groups_list = sorted(groups_in_net)
        for i in range(len(groups_list)):
            for j in range(i + 1, len(groups_list)):
                pair_nets[(groups_list[i], groups_list[j])] += 1
    return pair_nets

# =========================================================================
# KNN (numpy-optimized)
# =========================================================================

def knn_numpy(macros, k=8):
    """Compute K nearest neighbors using numpy vectorized Manhattan distance."""
    names = list(macros.keys())
    n = len(names)
    cx = np.array([macros[name]['cx'] for name in names])
    cy = np.array([macros[name]['cy'] for name in names])

    # All-pairs Manhattan distance: |cx_i - cx_j| + |cy_i - cy_j|
    dist_x = np.abs(cx[:, None] - cx[None, :])
    dist_y = np.abs(cy[:, None] - cy[None, :])
    dist_matrix = dist_x + dist_y

    # Set diagonal to inf so a macro isn't its own neighbor
    np.fill_diagonal(dist_matrix, np.inf)

    # Get K nearest neighbor indices
    knn_indices = np.argpartition(dist_matrix, k, axis=1)[:, :k]

    neighbors = {}
    for i, name in enumerate(names):
        neighbors[name] = set(names[j] for j in knn_indices[i])
    return neighbors

# =========================================================================
# HPWL Computation (numpy-optimized for multi-macro nets)
# =========================================================================

def compute_all_net_hpwl(net_info, macros):
    """Compute HPWL for each macro-touching net using macro centroids.
    Returns dict: net_id -> hpwl (float)."""
    net_hpwl = {}
    for nid, ni in net_info.items():
        macro_list = ni['macros']
        if len(macro_list) < 2:
            net_hpwl[nid] = 0.0
            continue
        xs = [macros[m]['cx'] for m in macro_list if m in macros]
        ys = [macros[m]['cy'] for m in macro_list if m in macros]
        if len(xs) < 2:
            net_hpwl[nid] = 0.0
            continue
        net_hpwl[nid] = (max(xs) - min(xs)) + (max(ys) - min(ys))
    return net_hpwl

# =========================================================================
# Step 2a: Spatial Grouping Discovery
# =========================================================================

def spatial_clustering(macros, hier_map, grid_size):
    zones = defaultdict(list)
    for name, m in macros.items():
        gx = int(m['cx'] / grid_size)
        gy = int(m['cy'] / grid_size)
        zones[(gx, gy)].append(name)

    zone_diversity = {}
    for zone, macro_list in zones.items():
        groups = set()
        sub_groups = set()
        sub_sub_groups = set()
        for name in macro_list:
            if name in hier_map:
                h = hier_map[name]
                groups.add(h['group'])
                sub_groups.add(h['full_group'])
                sub_sub_groups.add(h['full_sub_group'])
        zone_diversity[zone] = {
            'macros': macro_list,
            'n_macros': len(macro_list),
            'n_groups': len(groups),
            'n_sub_groups': len(sub_groups),
            'n_sub_sub_groups': len(sub_sub_groups),
            'groups': groups,
            'sub_groups': sub_groups,
        }
    return zone_diversity


def zone_stats(zones):
    occupied = [z for z in zones.values() if z['n_macros'] > 0]
    if not occupied:
        return {'avg_sg': 0, 'max_sg': 0, 'multi_sg': 0, 'n_zones': 0, 'cross_group': 0}
    avg_sg = sum(z['n_sub_groups'] for z in occupied) / len(occupied)
    max_sg = max(z['n_sub_groups'] for z in occupied)
    multi_sg = sum(1 for z in occupied if z['n_sub_groups'] >= 3)
    cross_group = sum(1 for z in occupied if z['n_groups'] >= 2)
    return {'avg_sg': avg_sg, 'max_sg': max_sg, 'multi_sg': multi_sg,
            'n_zones': len(occupied), 'cross_group': cross_group}

# =========================================================================
# Step 2d: Neighbor Relationship Classification
# =========================================================================

def classify_neighbor_relationships(macros, knn_result, hier_map):
    counts = defaultdict(int)
    total = 0
    for name in macros:
        if name not in knn_result or name not in hier_map:
            continue
        h = hier_map[name]
        for nb in knn_result[name]:
            if nb not in hier_map:
                continue
            nh = hier_map[nb]
            total += 1
            if h['full_sub_group'] == nh['full_sub_group']:
                counts['same_sub_sub_group'] += 1
            elif h['full_group'] == nh['full_group']:
                counts['same_sub_group_diff_subsub'] += 1
            elif h['group'] == nh['group']:
                counts['same_group_diff_subgroup'] += 1
            else:
                counts['diff_group'] += 1
    if total == 0:
        return {}, 0
    return {k: v / total * 100 for k, v in counts.items()}, total

# =========================================================================
# Step 2e: Cross-Hierarchy Co-Location Discovery
# =========================================================================

def find_co_location_groups(ref_macros, ref_knn, ref_hier):
    """Find connected components of cross-hierarchy neighbor pairs."""
    cross_pairs = []
    for name in ref_macros:
        if name not in ref_knn or name not in ref_hier:
            continue
        h = ref_hier[name]
        for nb in ref_knn[name]:
            if nb not in ref_hier:
                continue
            nh = ref_hier[nb]
            if h['full_sub_group'] != nh['full_sub_group']:
                cross_pairs.append((name, nb))

    # BFS connected components
    adj = defaultdict(set)
    for a, b in cross_pairs:
        adj[a].add(b)
        adj[b].add(a)

    visited = set()
    components = []
    for start in adj:
        if start in visited:
            continue
        component = set()
        queue = deque([start])
        while queue:
            node = queue.popleft()
            if node in visited:
                continue
            visited.add(node)
            component.add(node)
            for nb in adj[node]:
                if nb not in visited:
                    queue.append(nb)
        if len(component) >= 2:
            components.append(component)

    components.sort(key=len, reverse=True)
    return components


def analyze_co_location_group(group, ref_macros, target_macros, ref_hier):
    """Analyze a single co-location group: branches, common attributes, bbox."""
    branches = set()
    groups_in = set()
    for m in group:
        h = ref_hier[m]
        branches.add(h['full_sub_group'])
        groups_in.add(h['group'])

    # Find common naming component at each level
    name_parts_list = [m.split('/') for m in group]
    min_depth = min(len(p) for p in name_parts_list)
    common_suffix = None
    index_patterns = defaultdict(int)
    for parts in name_parts_list:
        leaf = parts[-1] if parts else ''
        indices = re.findall(r'(\d+)', leaf)
        for idx in indices:
            index_patterns[idx] += 1
    if index_patterns:
        common_idx = max(index_patterns.items(), key=lambda x: x[1])
        if common_idx[1] > 1:
            common_suffix = f"shared_index_{common_idx[0]}"

    # Compute bbox in CMP and Target
    ref_pts = [(ref_macros[m]['cx'], ref_macros[m]['cy']) for m in group if m in ref_macros]
    tgt_pts = [(target_macros[m]['cx'], target_macros[m]['cy']) for m in group if m in target_macros]

    ref_bbox_str, ref_area = "N/A", 0
    if len(ref_pts) >= 2:
        rx0, ry0, rx1, ry1 = bbox(ref_pts)
        ref_bbox_str = f"{rx1 - rx0:.0f}x{ry1 - ry0:.0f}"
        ref_area = (rx1 - rx0) * (ry1 - ry0)

    tgt_bbox_str, tgt_area = "N/A", 0
    if len(tgt_pts) >= 2:
        tx0, ty0, tx1, ty1 = bbox(tgt_pts)
        tgt_bbox_str = f"{tx1 - tx0:.0f}x{ty1 - ty0:.0f}"
        tgt_area = (tx1 - tx0) * (ty1 - ty0)

    spread_ratio = tgt_area / ref_area if ref_area > 0 else float('inf')

    return {
        'n_macros': len(group),
        'n_branches': len(branches),
        'groups': groups_in,
        'common_attr': common_suffix or "mixed",
        'ref_bbox': ref_bbox_str,
        'tgt_bbox': tgt_bbox_str,
        'spread_ratio': spread_ratio,
        'members': group,
        'branches': branches,
    }

# =========================================================================
# Step 2f: Connectivity Validation
# =========================================================================

def pairwise_shared_nets(group_macros, macro_to_nets):
    macros = list(group_macros)
    total_shared = 0
    n_pairs = 0
    for i in range(len(macros)):
        nets_i = macro_to_nets.get(macros[i], set())
        for j in range(i + 1, len(macros)):
            nets_j = macro_to_nets.get(macros[j], set())
            total_shared += len(nets_i & nets_j)
            n_pairs += 1
    return total_shared / n_pairs if n_pairs > 0 else 0

# =========================================================================
# Step 3x: Top-Degraded Net Analysis
# =========================================================================

def top_degraded_net_analysis(target_net_info, ref_net_info, target_net_hpwl,
                               ref_net_hpwl, hier_map):
    """Compute net deltas and analyze patterns."""
    # Build a mapping from net name to net id for cross-referencing
    target_name_to_id = {}
    for nid, ni in target_net_info.items():
        target_name_to_id[ni['name']] = nid
    ref_name_to_id = {}
    for nid, ni in ref_net_info.items():
        ref_name_to_id[ni['name']] = nid

    # Match nets by name
    net_deltas = []
    for name, t_nid in target_name_to_id.items():
        if name not in ref_name_to_id:
            continue
        r_nid = ref_name_to_id[name]
        th = target_net_hpwl.get(t_nid, 0)
        rh = ref_net_hpwl.get(r_nid, 0)
        if th > 0 or rh > 0:
            net_deltas.append({
                'name': name,
                'target_hpwl': th,
                'ref_hpwl': rh,
                'delta': th - rh,
                'macros': target_net_info[t_nid]['macros'],
            })

    net_deltas.sort(key=lambda x: -x['delta'])

    n_top = max(1, len(net_deltas) // 10)
    top_nets = net_deltas[:n_top]
    total_top_delta = sum(n['delta'] for n in top_nets)

    # Macro frequency in top 10%
    macro_freq = defaultdict(lambda: {'count': 0, 'total_delta': 0})
    for n in top_nets:
        for m in n['macros']:
            macro_freq[m]['count'] += 1
            macro_freq[m]['total_delta'] += n['delta']
    macro_freq_sorted = sorted(macro_freq.items(), key=lambda x: (-x[1]['count'], -x[1]['total_delta']))

    # Discover broadcast grouping principle
    multi_macro_top = [n for n in top_nets if len(n['macros']) >= 2]
    shared_varying_patterns = defaultdict(int)
    for n in multi_macro_top:
        parts_list = [m.split('/') for m in n['macros']]
        min_depth = min(len(p) for p in parts_list)
        pattern = []
        for level in range(min_depth):
            components = set(p[level] for p in parts_list)
            if len(components) == 1:
                comp = list(components)[0][:20]
                pattern.append(f"L{level}:shared({comp})")
            else:
                pattern.append(f"L{level}:varies")
        pattern_key = ' | '.join(pattern)
        shared_varying_patterns[pattern_key] += 1

    # Broadcast net identification
    broadcast_in_top = []
    for n in top_nets:
        if len(n['macros']) >= 3:
            subsubs = set()
            for m in n['macros']:
                if m in hier_map:
                    subsubs.add(hier_map[m]['full_sub_group'])
            if len(subsubs) >= 3:
                broadcast_in_top.append(n)

    broadcast_delta = sum(n['delta'] for n in broadcast_in_top)

    # --- Leaf-component broadcast group analysis ---
    # For each multi-macro net, find the SHARED leaf component (the naming
    # component that is identical across all macros on the net while the
    # parent varies).  Group nets by that shared component and compute
    # per-group HPWL.
    leaf_broadcast_groups = defaultdict(lambda: {
        'nets': [], 'macros': set(), 'ref_hpwl': 0, 'target_hpwl': 0,
        'delta': 0, 'count': 0, 'sub_groups_spanned': set()})

    for n in net_deltas:
        if len(n['macros']) < 2:
            continue
        parts_list = [m.split('/') for m in n['macros']]
        min_depth = min(len(p) for p in parts_list)
        if min_depth == 0:
            continue
        # Find shared components (same across all macros on this net)
        shared_components = []
        for level in range(min_depth):
            components = set(p[level] for p in parts_list)
            if len(components) == 1:
                shared_components.append((level, list(components)[0]))
        # Use the DEEPEST shared component as the leaf key
        if shared_components:
            _, leaf_key = shared_components[-1]
            leaf_broadcast_groups[leaf_key]['nets'].append(n['name'])
            leaf_broadcast_groups[leaf_key]['count'] += 1
            leaf_broadcast_groups[leaf_key]['ref_hpwl'] += n['ref_hpwl']
            leaf_broadcast_groups[leaf_key]['target_hpwl'] += n['target_hpwl']
            leaf_broadcast_groups[leaf_key]['delta'] += n['delta']
            for m in n['macros']:
                leaf_broadcast_groups[leaf_key]['macros'].add(m)
                if m in hier_map:
                    leaf_broadcast_groups[leaf_key]['sub_groups_spanned'].add(
                        hier_map[m]['full_group'])

    # Filter to groups with >=2 nets and spanning >=2 sub-groups (real broadcast)
    leaf_broadcast_sorted = sorted(
        [(k, v) for k, v in leaf_broadcast_groups.items()
         if v['count'] >= 2 and len(v['sub_groups_spanned']) >= 2],
        key=lambda x: -x[1]['delta'])

    return {
        'net_deltas': net_deltas,
        'top_nets': top_nets,
        'n_top': n_top,
        'total_top_delta': total_top_delta,
        'macro_freq_sorted': macro_freq_sorted,
        'shared_varying_patterns': shared_varying_patterns,
        'broadcast_in_top': broadcast_in_top,
        'broadcast_delta': broadcast_delta,
        'leaf_broadcast_groups': leaf_broadcast_sorted,
    }

# =========================================================================
# Step 3a: Hierarchy-Level HPWL
# =========================================================================

def compute_hierarchy_hpwl(net_info, net_hpwl, hier_map):
    """Classify each multi-macro net by hierarchy level and sum HPWL."""
    level_hpwl = defaultdict(float)
    level_count = defaultdict(int)

    for nid, ni in net_info.items():
        if len(ni['macros']) < 2:
            continue
        hpwl = net_hpwl.get(nid, 0)
        if hpwl <= 0:
            continue

        groups = set()
        sub_groups = set()
        sub_sub_groups = set()
        for m in ni['macros']:
            if m in hier_map:
                h = hier_map[m]
                groups.add(h['group'])
                sub_groups.add(h['full_group'])
                sub_sub_groups.add(h['full_sub_group'])

        if len(groups) > 1:
            level = 'inter_group'
        elif len(sub_groups) > 1:
            level = 'intra_group_cross_subgroup'
        elif len(sub_sub_groups) > 1:
            level = 'intra_subgroup_cross_subsub'
        else:
            level = 'intra_sub_sub_group'

        level_hpwl[level] += hpwl
        level_count[level] += 1

    return level_hpwl, level_count

# =========================================================================
# Step 3b: Per-Discrepancy HPWL Attribution
# =========================================================================

def compute_discrepancy_hpwl(flagged_inter, flagged_spread, target_net_info,
                              target_net_hpwl, ref_net_hpwl, target_by_subgroup,
                              target_by_subsub, total_macro_hpwl_gap):
    """For each flagged discrepancy, compute its HPWL cost."""
    discrepancy_table = []

    # Inter-group proximity gaps
    for row in flagged_inter[:10]:
        pair = row['pair']
        g1_str, g2_str = pair.split(' <-> ')
        g1_macros = set(target_by_subgroup.get(g1_str, []))
        g2_macros = set(target_by_subgroup.get(g2_str, []))

        affected_nets = 0
        tgt_gap = 0
        for nid, ni in target_net_info.items():
            has_g1 = any(m in g1_macros for m in ni['macros'])
            has_g2 = any(m in g2_macros for m in ni['macros'])
            if has_g1 and has_g2 and len(ni['macros']) >= 2:
                affected_nets += 1
                tgt_h = target_net_hpwl.get(nid, 0)
                ref_h = ref_net_hpwl.get(nid, 0)
                tgt_gap += (tgt_h - ref_h)

        if affected_nets > 0:
            discrepancy_table.append({
                'desc': f"{g1_str} <-> {g2_str} too far",
                'type': 'inter-group',
                'affected_nets': affected_nets,
                'hpwl_gap': tgt_gap,
                'pct': 100 * tgt_gap / total_macro_hpwl_gap if total_macro_hpwl_gap != 0 else 0,
            })

    # Intra-group spread gaps
    for row in flagged_spread[:10]:
        if row['level'] not in ('Sub-sub-group', 'Sub-group'):
            continue
        group_name = row['group']
        group_macros = set(target_by_subsub.get(group_name, target_by_subgroup.get(group_name, [])))

        affected_nets = 0
        tgt_gap = 0
        for nid, ni in target_net_info.items():
            group_count = sum(1 for m in ni['macros'] if m in group_macros)
            if group_count >= 2:
                affected_nets += 1
                tgt_h = target_net_hpwl.get(nid, 0)
                ref_h = ref_net_hpwl.get(nid, 0)
                tgt_gap += (tgt_h - ref_h)

        if affected_nets > 0:
            discrepancy_table.append({
                'desc': f"{group_name} spread {row['ratio']:.1f}x",
                'type': 'intra-group',
                'affected_nets': affected_nets,
                'hpwl_gap': tgt_gap,
                'pct': 100 * tgt_gap / total_macro_hpwl_gap if total_macro_hpwl_gap != 0 else 0,
            })

    discrepancy_table.sort(key=lambda x: -abs(x['hpwl_gap']))
    return discrepancy_table

# =========================================================================
# Step 3c: Stdcell Pull-Away (centroid shift proxy)
# =========================================================================

def compute_pullaway_findings(target_macros, ref_macros, target_by_subgroup,
                               ref_by_subgroup):
    findings = []
    for group_name in sorted(target_by_subgroup.keys()):
        if group_name not in ref_by_subgroup:
            continue
        target_members = target_by_subgroup[group_name]
        ref_members = ref_by_subgroup[group_name]

        tgt_centroid = centroid([(target_macros[m]['cx'], target_macros[m]['cy'])
                                 for m in target_members if m in target_macros])
        ref_centroid_val = centroid([(ref_macros[m]['cx'], ref_macros[m]['cy'])
                                     for m in ref_members if m in ref_macros])

        shift = manhattan_dist(tgt_centroid, ref_centroid_val)
        if shift > 200:
            findings.append({
                'group': group_name,
                'tgt_centroid': tgt_centroid,
                'ref_centroid': ref_centroid_val,
                'shift': shift,
            })

    findings.sort(key=lambda x: -x['shift'])
    return findings

# =========================================================================
# Report Generation (Step 6)
# =========================================================================

def generate_report(design, target_dir, ref_dir, output_dir,
                    target_macros, ref_macros, target_fp,
                    target_egr, ref_egr, hier_map,
                    target_zs, ref_zs,
                    flagged_inter, inter_group_table,
                    flagged_spread, spread_table,
                    jaccard_dists, target_nr, ref_nr,
                    coloc_table, coloc_validation,
                    top_degraded, target_level_hpwl, ref_level_hpwl,
                    target_level_count, ref_level_count,
                    discrepancy_table, pullaway_findings):
    """Generate analysis_suggestion.md."""
    md = []

    # --- Header ---
    md.append(f"# Analysis & Suggestions for {design}\n")
    md.append("## References")
    md.append(f"- Reference (CMP): `{ref_dir}`")
    md.append(f"- Target: `{target_dir}`\n")

    # --- Design Summary ---
    core_w = target_fp['urx'] - target_fp['llx']
    core_h = target_fp['ury'] - target_fp['lly']
    core_area = core_w * core_h
    macro_area = sum(m['w'] * m['h'] for m in target_macros.values())
    macro_util = 100 * macro_area / core_area if core_area > 0 else 0

    md.append("## Target Design Summary")
    md.append(f"- Design: {design}")
    md.append(f"- Macros: {len(target_macros)}, Core area: {core_area:,.0f} um^2 ({core_w:.1f} x {core_h:.1f})")
    md.append(f"- Macro utilization: {macro_util:.1f}%")

    # Group counts
    group_counts = defaultdict(int)
    for h in hier_map.values():
        group_counts[h['group']] += 1
    md.append("- Groups: " + ', '.join(f"{g} ({c})" for g, c in sorted(group_counts.items())))
    md.append("")

    # --- eGR Comparison ---
    md.append("## eGR Comparison Summary\n")
    md.append("| Metric | CMP | Target | Delta |")
    md.append("|--------|-----|--------|-------|")

    metrics = [
        ('Total WL (um)', target_egr.get('total_wl', 0), ref_egr.get('total_wl', 0)),
        ('HPWL (um)', target_egr.get('hpwl', 0), ref_egr.get('hpwl', 0)),
        ('Overflow H%', target_egr.get('overflow_h', 0), ref_egr.get('overflow_h', 0)),
        ('Overflow V%', target_egr.get('overflow_v', 0), ref_egr.get('overflow_v', 0)),
        ('Total Vias', target_egr.get('total_vias', 0), ref_egr.get('total_vias', 0)),
        ('Clock WL (um)', target_egr.get('clock_wl', 0), ref_egr.get('clock_wl', 0)),
    ]

    for name, tval, rval in metrics:
        delta = tval - rval
        rbold = "**" if rval <= tval else ""
        tbold = "**" if tval <= rval else ""
        if isinstance(tval, float):
            md.append(f"| {name} | {rbold}{rval:.2f}{rbold} | {tbold}{tval:.2f}{tbold} | {delta:+.2f} |")
        else:
            md.append(f"| {name} | {rbold}{rval:,}{rbold} | {tbold}{tval:,}{tbold} | {delta:+,} |")

    # Per-layer
    md.append("\n### Per-Layer Wirelength\n")
    md.append("| Layer | CMP WL | Target WL | CMP Vias | Target Vias |")
    md.append("|-------|--------|-----------|----------|-------------|")
    for layer in sorted(ref_egr.get('layer_wl', {}).keys()):
        rw = ref_egr['layer_wl'].get(layer, 0)
        tw = target_egr.get('layer_wl', {}).get(layer, 0)
        rv = ref_egr['layer_vias'].get(layer, 0)
        tv = target_egr.get('layer_vias', {}).get(layer, 0)
        md.append(f"| {layer} | {rw:,} | {tw:,} | {rv:,} | {tv:,} |")

    hpwl_gap = target_egr.get('hpwl', 0) - ref_egr.get('hpwl', 0)
    wl_gap = target_egr.get('total_wl', 0) - ref_egr.get('total_wl', 0)
    ref_hpwl_val = ref_egr.get('hpwl', 1) or 1
    ref_wl_val = ref_egr.get('total_wl', 1) or 1
    md.append(f"\n**Summary**: Target HPWL is {hpwl_gap:,} um ({100 * hpwl_gap / ref_hpwl_val:.1f}%) "
              f"{'worse' if hpwl_gap > 0 else 'better'} than CMP. "
              f"Total routed WL gap: {wl_gap:,} um ({100 * wl_gap / ref_wl_val:.1f}%).\n")

    # --- Placement Discrepancies ---
    md.append("## Placement Discrepancies Found\n")

    # Spatial Grouping
    md.append("### Spatial Grouping Differences\n")
    md.append("| Metric | CMP | Target |")
    md.append("|--------|-----|--------|")
    md.append(f"| Occupied zones | {ref_zs['n_zones']} | {target_zs['n_zones']} |")
    md.append(f"| Avg sub-groups per zone | {ref_zs['avg_sg']:.2f} | {target_zs['avg_sg']:.2f} |")
    md.append(f"| Max sub-groups per zone | {ref_zs['max_sg']} | {target_zs['max_sg']} |")
    md.append(f"| Zones with >=3 sub-groups | {ref_zs['multi_sg']} | {target_zs['multi_sg']} |")
    md.append(f"| Zones with >=2 groups | {ref_zs['cross_group']} | {target_zs['cross_group']} |")

    if ref_zs['avg_sg'] > target_zs['avg_sg']:
        md.append(f"\n**Key finding**: CMP uses more cross-hierarchy spatial grouping "
                  f"(avg {ref_zs['avg_sg']:.2f} sub-groups/zone vs Target's {target_zs['avg_sg']:.2f}). "
                  f"This suggests CMP interleaves macros from different hierarchy branches based on connectivity.\n")
    else:
        md.append(f"\n**Key finding**: Target has similar or higher zone diversity compared to CMP.\n")

    # Inter-Group Proximity
    md.append("### Inter-Group Proximity Gaps\n")
    md.append("| Group Pair | Shared Nets | CMP Dist | Target Dist | Ratio | CMP Dir | Target Dir |")
    md.append("|------------|-------------|----------|-------------|-------|---------|------------|")
    display_inter = flagged_inter[:15] if flagged_inter else inter_group_table[:15]
    for row in display_inter:
        flag = " **FLAGGED**" if row.get('ratio', 0) and row['ratio'] > 1.5 else ""
        ref_d = f"{row['ref_dist']:.0f}" if row['ref_dist'] is not None else "N/A"
        tgt_d = f"{row['target_dist']:.0f}" if row['target_dist'] is not None else "N/A"
        ratio_s = f"{row['ratio']:.2f}x" if row.get('ratio') else "N/A"
        md.append(f"| {row['pair']} | {row['shared']} | {ref_d} | {tgt_d} | {ratio_s}{flag} | {row.get('ref_dir', 'N/A')} | {row.get('target_dir', 'N/A')} |")
    if not display_inter:
        md.append("| (none) | | | | | | |")
    md.append("")

    # Intra-Group Spread
    md.append("### Intra-Group Spread Gaps\n")
    md.append("| Level | Group | CMP Bbox | Target Bbox | Spread Ratio |")
    md.append("|-------|-------|----------|-------------|-------------|")
    display_spread = [r for r in spread_table if r['ratio'] > 1.3 or r['level'] in ('Group', 'Sub-group')]
    for row in display_spread[:20]:
        flag = " **FLAGGED**" if row['ratio'] > 1.5 else ""
        md.append(f"| {row['level']} | {row['group']} | {row['ref_bbox']} | {row['target_bbox']} | {row['ratio']:.2f}x{flag} |")
    md.append("")

    # Macro Neighbor Changes
    high_jd = [(n, d) for n, d in jaccard_dists.items() if d > 0.5]
    md.append("### Macro Neighbor Changes\n")
    md.append(f"Macros with Jaccard distance > 0.5: {len(high_jd)}/{len(jaccard_dists)}\n")
    md.append("| Neighbor Relationship | CMP % | Target % |")
    md.append("|----------------------|-------|----------|")
    for rel in ['same_sub_sub_group', 'same_sub_group_diff_subsub', 'same_group_diff_subgroup', 'diff_group']:
        md.append(f"| {rel} | {ref_nr.get(rel, 0):.1f}% | {target_nr.get(rel, 0):.1f}% |")

    if ref_nr.get('same_group_diff_subgroup', 0) > target_nr.get('same_group_diff_subgroup', 0):
        md.append(f"\n**Key finding**: CMP has {ref_nr.get('same_group_diff_subgroup', 0):.1f}% neighbors from "
                  f"different sub-groups within the same group, vs Target's "
                  f"{target_nr.get('same_group_diff_subgroup', 0):.1f}%. CMP interleaves sub-groups "
                  f"while Target segregates them.\n")
    md.append("")

    # --- Co-Location Groups ---
    if coloc_table:
        md.append("### Cross-Hierarchy Co-Location Groups\n")
        md.append("| ID | #Macros | #Branches | Common Attr | CMP Bbox | Target Bbox | Spread Ratio |")
        md.append("|----|---------|-----------|-------------|----------|-------------|-------------|")
        for i, row in enumerate(coloc_table[:10]):
            flag = " **FLAGGED**" if row['spread_ratio'] > 2.0 else ""
            md.append(f"| {i} | {row['n_macros']} | {row['n_branches']} | {row['common_attr']} | "
                      f"{row['ref_bbox']} | {row['tgt_bbox']} | {row['spread_ratio']:.2f}x{flag} |")
        md.append("")

    # --- Co-Location Validation ---
    if coloc_validation:
        md.append("### Co-Location Connectivity Validation\n")
        md.append("| ID | Common Attr | Avg Shared | Ratio A | #Broadcast | Broadcast Gap | Justified |")
        md.append("|----|-------------|-----------|---------|-----------|--------------|-----------|")
        for row in coloc_validation:
            md.append(f"| {row['id']} | {row['common_attr']} | {row['avg_shared']:.1f} | "
                      f"{row['ratio_a']:.2f} | {row['n_broadcast']} | {row['broadcast_gap']:.0f} | "
                      f"{row['justified']} |")
        md.append("")

    # --- HPWL Impact ---
    md.append("## HPWL Impact of Each Discrepancy\n")

    # Hierarchy-Level HPWL
    md.append("### Hierarchy-Level HPWL Table\n")
    md.append("| Level | CMP HPWL | #Nets | Target HPWL | #Nets | Gap | Best |")
    md.append("|-------|----------|-------|-------------|-------|-----|------|")
    total_ref_h = 0
    total_tgt_h = 0
    for level in ['intra_sub_sub_group', 'intra_subgroup_cross_subsub', 'intra_group_cross_subgroup', 'inter_group']:
        rh = ref_level_hpwl.get(level, 0)
        rc = ref_level_count.get(level, 0)
        th = target_level_hpwl.get(level, 0)
        tc = target_level_count.get(level, 0)
        gap = th - rh
        total_ref_h += rh
        total_tgt_h += th
        best = "**CMP**" if th > rh else "**Target**" if rh > th else "Tie"
        md.append(f"| {level} | {rh:,.0f} | {rc} | {th:,.0f} | {tc} | {gap:+,.0f} | {best} |")
    md.append(f"| **TOTAL** | **{total_ref_h:,.0f}** | | **{total_tgt_h:,.0f}** | | **{total_tgt_h - total_ref_h:+,.0f}** | |")
    md.append("")

    # Per-Discrepancy Attribution
    md.append("### Per-Discrepancy Attribution\n")
    md.append("| Discrepancy | Type | Affected Nets | HPWL Gap (um) | % of Total Gap |")
    md.append("|-------------|------|---------------|---------------|----------------|")
    for row in discrepancy_table[:20]:
        md.append(f"| {row['desc']} | {row['type']} | {row['affected_nets']} | "
                  f"{row['hpwl_gap']:+,.0f} | {row['pct']:+.1f}% |")
    md.append("")

    # --- Stdcell Pull-Away ---
    md.append("## Stdcell Pull-Away Findings\n")
    if pullaway_findings:
        md.append("Groups with significant centroid shifts between CMP and Target (>200 um):\n")
        for f_item in pullaway_findings[:10]:
            md.append(f"- **{f_item['group']}**: centroid shift {f_item['shift']:.0f} um "
                      f"(CMP: ({f_item['ref_centroid'][0]:.0f}, {f_item['ref_centroid'][1]:.0f}) -> "
                      f"Target: ({f_item['tgt_centroid'][0]:.0f}, {f_item['tgt_centroid'][1]:.0f}))")
    else:
        md.append("No significant centroid shifts detected.\n")
    md.append("")

    # --- Broadcast Net Impact ---
    td = top_degraded
    md.append("## Broadcast Net Impact\n")
    md.append(f"- {len(td['broadcast_in_top'])} broadcast nets identified in top-10% degraded nets "
              f"(nets touching >=3 macros from >=3 different sub-sub-groups)")
    md.append(f"- Broadcast nets account for {td['broadcast_delta']:,.0f} um "
              f"({100 * td['broadcast_delta'] / max(td['total_top_delta'], 1):.1f}%) "
              f"of top-10% HPWL delta")

    md.append("\n### Discovered Grouping Principle\n")
    md.append("Shared-vs-varying naming patterns in top multi-macro degraded nets:\n")
    for pattern, count in sorted(td['shared_varying_patterns'].items(), key=lambda x: -x[1])[:5]:
        md.append(f"- [{count}x] `{pattern}`")
    md.append("")

    # Leaf-component broadcast groups
    leaf_bcast = td.get('leaf_broadcast_groups', [])
    if leaf_bcast:
        md.append("### Leaf-Component Broadcast Groups\n")
        md.append("These are the shared naming components (e.g., `macro_mem[3].i_ram`) that connect "
                  "macros across multiple sub-groups via broadcast nets. Each row is a set of macros "
                  "sharing the same leaf name but from different sub-groups.\n")
        md.append("| Leaf Component | #Nets | #Macros | #Sub-Groups | CMP HPWL | Target HPWL | Delta |")
        md.append("|---------------|-------|---------|-------------|----------|-------------|-------|")
        for key, info in leaf_bcast[:15]:
            md.append(f"| {key} | {info['count']} | {len(info['macros'])} | "
                      f"{len(info['sub_groups_spanned'])} | {info['ref_hpwl']:,.0f} | "
                      f"{info['target_hpwl']:,.0f} | {info['delta']:+,.0f} |")
        total_leaf_delta = sum(info['delta'] for _, info in leaf_bcast)
        md.append(f"\n**Total leaf-broadcast HPWL delta**: {total_leaf_delta:,.0f} um")
        if leaf_bcast:
            worst_key, worst_info = leaf_bcast[0]
            md.append(f"\n**Worst leaf group**: `{worst_key}` — {len(worst_info['macros'])} macros across "
                      f"{len(worst_info['sub_groups_spanned'])} sub-groups, delta {worst_info['delta']:+,.0f} um. "
                      f"CMP co-locates these macros (HPWL {worst_info['ref_hpwl']:,.0f}), Target spreads them "
                      f"(HPWL {worst_info['target_hpwl']:,.0f}).\n")
    md.append("")

    # --- What Went Well/Wrong ---
    md.append("## What Went Well (Target vs CMP)\n")
    target_better = []
    for row in spread_table:
        if row['ratio'] < 0.67 and row.get('n', 0) >= 2:
            target_better.append(f"- {row['group']}: Target has tighter spread ({row['target_bbox']} vs CMP's {row['ref_bbox']})")
    if target_better:
        md.extend(target_better[:5])
    else:
        md.append("- Target has clean, well-structured placement with good alignment")
        md.append("- Intra-group macro grouping maintains hierarchy coherence")

    # Check if target has any lower overflow
    t_oh = target_egr.get('overflow_h', 0)
    r_oh = ref_egr.get('overflow_h', 0)
    t_ov = target_egr.get('overflow_v', 0)
    r_ov = ref_egr.get('overflow_v', 0)
    if t_oh + t_ov < r_oh + r_ov:
        md.append(f"- Lower routing overflow ({t_oh:.2f}%H + {t_ov:.2f}%V vs CMP {r_oh:.2f}%H + {r_ov:.2f}%V)")
    md.append("")

    md.append("## What Went Wrong (Target vs CMP)\n")
    if hpwl_gap > 0:
        md.append(f"- **HPWL is {100 * hpwl_gap / ref_hpwl_val:.1f}% worse** "
                  f"({target_egr.get('hpwl', 0):,} vs {ref_egr.get('hpwl', 0):,} um), "
                  f"a gap of {hpwl_gap:,} um")
    if wl_gap > 0:
        md.append(f"- **Total routed WL is {100 * wl_gap / ref_wl_val:.1f}% worse** "
                  f"({target_egr.get('total_wl', 0):,} vs {ref_egr.get('total_wl', 0):,} um)")

    # Identify dominant discrepancy type
    if discrepancy_table:
        top_disc = discrepancy_table[0]
        md.append(f"- **Top discrepancy**: {top_disc['desc']} ({top_disc['type']}, "
                  f"HPWL gap {top_disc['hpwl_gap']:+,.0f} um, {top_disc['pct']:+.1f}% of total)")

    if ref_zs['avg_sg'] > target_zs['avg_sg'] * 1.2:
        md.append("- **Strict hierarchy segregation**: Target separates hierarchy branches while "
                  "CMP intermixes macros that share connectivity")
    md.append("")

    # --- Improvement Suggestions ---
    md.append("## Improvement Suggestions\n")

    suggestion_num = 1
    total_gap = max(abs(hpwl_gap), 1)

    # Generate suggestions from top discrepancies
    for disc in discrepancy_table[:3]:
        if disc['hpwl_gap'] <= 0:
            continue
        md.append(f"### {suggestion_num}. Address: {disc['desc']}")
        md.append(f"- **Type**: {disc['type']}")
        md.append(f"- **HPWL gap**: {disc['hpwl_gap']:,.0f} um ({disc['pct']:.1f}% of total gap)")
        md.append(f"- **Affected nets**: {disc['affected_nets']}")
        if disc['type'] == 'inter-group':
            md.append("- **What to change**: Move the two groups closer together while maintaining "
                      "internal alignment. Place macros from both groups adjacent to each other "
                      "in well-formed columns/stacks.")
        else:
            md.append("- **What to change**: Compact the group's macros to reduce spread. "
                      "Match CMP's tighter bounding box while maintaining B2B stacking.")
        est = int(disc['hpwl_gap'] * 0.6)
        md.append(f"- **Expected improvement**: ~{est:,} um ({100 * est / total_gap:.0f}% of gap)\n")
        suggestion_num += 1

    # Co-location suggestion
    justified_colocs = [v for v in coloc_validation if v['justified'] != 'No'] if coloc_validation else []
    if justified_colocs:
        md.append(f"### {suggestion_num}. Adopt CMP's cross-hierarchy co-location grouping")
        md.append(f"- **Groups**: {len(justified_colocs)} connectivity-justified co-location groups")
        total_bcast_gap = sum(v['broadcast_gap'] for v in justified_colocs)
        md.append(f"- **Broadcast HPWL gap**: {total_bcast_gap:,.0f} um")
        md.append("- **What to change**: Instead of strict hierarchy-based placement, group macros "
                  "by connectivity patterns discovered from CMP. Place macros sharing the same "
                  "broadcast/address nets together in compact well-formed column/stack groups.")
        md.append(f"- **Expected improvement**: ~{int(total_bcast_gap * 0.5):,} um\n")
        suggestion_num += 1

    # Generic proximity suggestion if still room
    if suggestion_num <= 3 and pullaway_findings:
        pf = pullaway_findings[0]
        md.append(f"### {suggestion_num}. Reduce centroid shift for {pf['group']}")
        md.append(f"- **Centroid shift**: {pf['shift']:.0f} um between CMP and Target")
        md.append(f"- **CMP position**: ({pf['ref_centroid'][0]:.0f}, {pf['ref_centroid'][1]:.0f})")
        md.append(f"- **Target position**: ({pf['tgt_centroid'][0]:.0f}, {pf['tgt_centroid'][1]:.0f})")
        md.append("- **What to change**: Shift this group's placement to be closer to CMP's position, "
                  "reducing distance to connected logic.\n")
        suggestion_num += 1

    md.append("---\n")
    md.append("> **CRITICAL**: All suggestions maintain well-formed placement (B2B stacking, "
              "vertical alignment, clean columns). The insight from CMP is about which macros "
              "should be spatial neighbors, not about how they should be arranged internally.\n")

    return '\n'.join(md)

# =========================================================================
# Main
# =========================================================================

def main():
    args = parse_args()
    design = args.design
    target_dir = args.target_dir
    ref_dir = args.ref_dir
    output_dir = args.output_dir
    K = args.k_neighbors

    t_start = time.time()
    print("=" * 70)
    print(f"GENERIC MACRO PLACEMENT ANALYSIS: CMP vs Target")
    print(f"Design: {design}")
    print("=" * 70)

    # --- File paths ---
    def eval_path(base, filename):
        return os.path.join(base, "eval_run", "llm_eval", f"{design}_{filename}")

    # ====================================================================
    # Step 1: Load Data
    # ====================================================================
    print("\n[Step 1] Loading data...")

    # 1a: eGR
    print("  [1a] eGR reports...")
    target_egr = parse_egr(os.path.join(target_dir, "eval_run/eGR.rpt"))
    ref_egr = parse_egr(os.path.join(ref_dir, "eval_run/eGR.rpt"))
    print(f"    Target: HPWL={target_egr.get('hpwl', 0):,} um, TotalWL={target_egr.get('total_wl', 0):,} um")
    print(f"    CMP:    HPWL={ref_egr.get('hpwl', 0):,} um, TotalWL={ref_egr.get('total_wl', 0):,} um")
    hpwl_gap = target_egr.get('hpwl', 0) - ref_egr.get('hpwl', 0)
    ref_hpwl = ref_egr.get('hpwl', 1) or 1
    print(f"    HPWL gap: {hpwl_gap:,} um ({100 * hpwl_gap / ref_hpwl:.1f}%)")

    # 1b: Macros
    print("  [1b] Macro placements...")
    target_macros = load_macros(eval_path(target_dir, "macro.csv"))
    ref_macros = load_macros(eval_path(ref_dir, "macro.csv"))
    print(f"    Target: {len(target_macros)} macros, CMP: {len(ref_macros)} macros")

    # 1c: IOs
    print("  [1c] IO positions...")
    target_ios = load_ios(eval_path(target_dir, "io.csv"))
    ref_ios = load_ios(eval_path(ref_dir, "io.csv"))
    print(f"    Target IOs: {len(target_ios)}, CMP IOs: {len(ref_ios)}")

    # 1e: Floorplan
    print("  [1e] Floorplan...")
    target_fp = load_floorplan(eval_path(target_dir, "floorplan.csv"))
    if target_fp:
        core_w = target_fp['urx'] - target_fp['llx']
        core_h = target_fp['ury'] - target_fp['lly']
        macro_area = sum(m['w'] * m['h'] for m in target_macros.values())
        print(f"    Core: {core_w:.1f} x {core_h:.1f} um, Macro util: {100 * macro_area / (core_w * core_h):.1f}%")

    # 1g: Hierarchy
    print("  [1g] Discovering hierarchy...")
    macro_names = list(target_macros.keys())
    lcp, branch_levels, hier_map = discover_hierarchy(
        macro_names, args.group_depth, args.subgroup_depth, args.subsubgroup_depth)

    # Also build hierarchy for ref (same macro names, just different positions)
    ref_hier_map = hier_map  # Same netlist -> same hierarchy

    # 1d: Net classification
    print("  [1d] Net classification (streaming)...")
    print("    Processing Target nets...")
    target_net_counts, target_m2n, target_net_info = classify_nets_streaming(
        eval_path(target_dir, "net.csv"), list(target_macros.keys()), list(target_ios.keys()))
    print(f"    Target: IO={target_net_counts['io']}, M-M={target_net_counts['macro_macro']}, "
          f"M-L={target_net_counts['macro_logic']}, L={target_net_counts['logic_only']}")
    print(f"    Macro-touching nets: {len(target_net_info)}")

    print("    Processing CMP nets...")
    ref_net_counts, ref_m2n, ref_net_info = classify_nets_streaming(
        eval_path(ref_dir, "net.csv"), list(ref_macros.keys()), list(ref_ios.keys()))
    print(f"    CMP: IO={ref_net_counts['io']}, M-M={ref_net_counts['macro_macro']}, "
          f"M-L={ref_net_counts['macro_logic']}, L={ref_net_counts['logic_only']}")

    elapsed_step1 = time.time() - t_start
    print(f"\n  Step 1 complete: {elapsed_step1:.1f}s")

    # ====================================================================
    # Step 2: Discover Placement Discrepancies
    # ====================================================================
    print("\n" + "=" * 70)
    print("STEP 2: PLACEMENT DISCREPANCIES")
    print("=" * 70)

    # --- 2a: Spatial Grouping ---
    print("\n[Step 2a] Spatial grouping analysis...")
    max_dim = max(max(m['w'], m['h']) for m in target_macros.values())
    grid_size = 2 * max_dim
    print(f"  Grid cell size: {grid_size:.1f} um")

    target_zones = spatial_clustering(target_macros, hier_map, grid_size)
    ref_zones = spatial_clustering(ref_macros, hier_map, grid_size)
    target_zs = zone_stats(target_zones)
    ref_zs = zone_stats(ref_zones)

    print(f"  {'Metric':<40} {'CMP':>8} {'Target':>8}")
    print(f"  {'Occupied zones':<40} {ref_zs['n_zones']:>8} {target_zs['n_zones']:>8}")
    print(f"  {'Avg sub-groups per zone':<40} {ref_zs['avg_sg']:>8.2f} {target_zs['avg_sg']:>8.2f}")
    print(f"  {'Max sub-groups per zone':<40} {ref_zs['max_sg']:>8} {target_zs['max_sg']:>8}")
    print(f"  {'Zones with >=3 sub-groups':<40} {ref_zs['multi_sg']:>8} {target_zs['multi_sg']:>8}")
    print(f"  {'Zones with >=2 groups':<40} {ref_zs['cross_group']:>8} {target_zs['cross_group']:>8}")

    # --- 2b: Inter-Group Proximity ---
    print("\n[Step 2b] Inter-group proximity analysis...")

    # Determine analysis level: use deepest level with multiple groups sharing nets
    target_by_group = group_by_level(target_macros, hier_map, 'group')
    target_by_subgroup = group_by_level(target_macros, hier_map, 'full_group')
    target_by_subsub = group_by_level(target_macros, hier_map, 'full_sub_group')
    ref_by_subgroup = group_by_level(ref_macros, hier_map, 'full_group')
    ref_by_subsub = group_by_level(ref_macros, hier_map, 'full_sub_group')

    # Compute shared nets at sub-group level
    target_sg_shared = count_shared_nets_between_groups(target_net_info, hier_map, 'full_group')
    ref_sg_shared = count_shared_nets_between_groups(ref_net_info, hier_map, 'full_group')

    target_subgroup_centroids = compute_group_centroids(target_macros, hier_map, 'full_group')
    ref_subgroup_centroids = compute_group_centroids(ref_macros, hier_map, 'full_group')

    # Also at group level if we have multiple groups
    if len(target_by_group) > 1:
        target_group_shared = count_shared_nets_between_groups(target_net_info, hier_map, 'group')
        target_group_centroids = compute_group_centroids(target_macros, hier_map, 'group')
        ref_group_centroids = compute_group_centroids(ref_macros, hier_map, 'group')

    # Build inter-group proximity table
    all_sg_pairs = set(list(target_sg_shared.keys()) + list(ref_sg_shared.keys()))
    inter_group_table = []
    min_shared = 5 if len(target_macros) < 500 else 50

    for pair in sorted(all_sg_pairs, key=lambda p: max(target_sg_shared.get(p, 0), ref_sg_shared.get(p, 0)), reverse=True):
        g1, g2 = pair
        shared = max(target_sg_shared.get(pair, 0), ref_sg_shared.get(pair, 0))
        if shared < min_shared:
            continue

        ref_dist, target_dist = None, None
        ref_dx, ref_dy, target_dx, target_dy = 0, 0, 0, 0

        if g1 in ref_subgroup_centroids and g2 in ref_subgroup_centroids:
            rc1, rc2 = ref_subgroup_centroids[g1], ref_subgroup_centroids[g2]
            ref_dist = manhattan_dist(rc1, rc2)
            ref_dx = rc2[0] - rc1[0]
            ref_dy = rc2[1] - rc1[1]

        if g1 in target_subgroup_centroids and g2 in target_subgroup_centroids:
            tc1, tc2 = target_subgroup_centroids[g1], target_subgroup_centroids[g2]
            target_dist = manhattan_dist(tc1, tc2)
            target_dx = tc2[0] - tc1[0]
            target_dy = tc2[1] - tc1[1]

        ratio = target_dist / ref_dist if ref_dist and target_dist and ref_dist > 0 else None

        inter_group_table.append({
            'pair': f"{g1} <-> {g2}",
            'shared': shared,
            'ref_dist': ref_dist,
            'target_dist': target_dist,
            'ratio': ratio,
            'ref_dir': f"{ref_dx:.0f}R,{ref_dy:.0f}U" if ref_dist else "N/A",
            'target_dir': f"{target_dx:.0f}R,{target_dy:.0f}U" if target_dist else "N/A",
        })

    flagged_inter = [r for r in inter_group_table if r.get('ratio') and r['ratio'] > 1.5]

    print(f"  Top inter-sub-group proximity gaps (shared >= {min_shared} nets):")
    print(f"  {'Pair':<55} {'Shared':>6} {'CMP Dist':>9} {'Tgt Dist':>9} {'Ratio':>6}")
    for row in inter_group_table[:20]:
        flag = " ***" if row.get('ratio') and row['ratio'] > 1.5 else ""
        ref_d = f"{row['ref_dist']:.1f}" if row['ref_dist'] else "N/A"
        tgt_d = f"{row['target_dist']:.1f}" if row['target_dist'] else "N/A"
        ratio_s = f"{row['ratio']:.2f}" if row.get('ratio') else "N/A"
        print(f"  {row['pair']:<55} {row['shared']:>6} {ref_d:>9} {tgt_d:>9} {ratio_s:>6}{flag}")

    # --- 2c: Intra-Group Spread ---
    print("\n[Step 2c] Intra-group spread analysis...")
    spread_table = []
    for level_key, level_name in [('group', 'Group'), ('full_group', 'Sub-group'), ('full_sub_group', 'Sub-sub-group')]:
        target_spreads = compute_group_spreads(target_macros, hier_map, level_key)
        ref_spreads = compute_group_spreads(ref_macros, hier_map, level_key)

        all_groups = sorted(set(list(target_spreads.keys()) + list(ref_spreads.keys())))
        for group in all_groups:
            ts = target_spreads.get(group, {'area': 0, 'bbox_w': 0, 'bbox_h': 0, 'n': 0})
            rs = ref_spreads.get(group, {'area': 0, 'bbox_w': 0, 'bbox_h': 0, 'n': 0})
            if rs['area'] > 0:
                ratio = ts['area'] / rs['area']
            elif ts['area'] > 0:
                ratio = float('inf')
            else:
                ratio = 1.0
            spread_table.append({
                'level': level_name,
                'group': group,
                'ref_bbox': f"{rs['bbox_w']:.0f}x{rs['bbox_h']:.0f}",
                'target_bbox': f"{ts['bbox_w']:.0f}x{ts['bbox_h']:.0f}",
                'ref_area': rs['area'],
                'target_area': ts['area'],
                'ratio': ratio,
                'n': ts['n'],
            })

    flagged_spread = [r for r in spread_table if r['ratio'] > 1.5 and r['n'] >= 2]

    print(f"  {'Level':<12} {'Group':<45} {'CMP Bbox':>12} {'Tgt Bbox':>12} {'Ratio':>6}")
    for row in spread_table:
        if row['n'] < 2:
            continue
        flag = ""
        if row['ratio'] > 1.5:
            flag = " ***"
        elif row['ratio'] < 0.67:
            flag = " (Tgt better)"
        print(f"  {row['level']:<12} {row['group']:<45} {row['ref_bbox']:>12} {row['target_bbox']:>12} {row['ratio']:>6.2f}{flag}")

    # --- 2d: Macro Neighbor Discrepancies ---
    print(f"\n[Step 2d] Macro neighbor analysis (K={K})...")
    target_knn = knn_numpy(target_macros, K)
    ref_knn = knn_numpy(ref_macros, K)

    # Jaccard distance
    jaccard_dists = {}
    for name in target_macros:
        if name in ref_knn and name in target_knn:
            tn = target_knn[name]
            rn = ref_knn[name]
            intersection = len(tn & rn)
            union = len(tn | rn)
            jaccard_dists[name] = 1.0 - (intersection / union) if union > 0 else 0.0

    high_jaccard = [(n, d) for n, d in jaccard_dists.items() if d > 0.5]
    high_jaccard.sort(key=lambda x: -x[1])
    print(f"  Macros with Jaccard distance > 0.5: {len(high_jaccard)} / {len(jaccard_dists)}")

    target_nr, target_total = classify_neighbor_relationships(target_macros, target_knn, hier_map)
    ref_nr, ref_total = classify_neighbor_relationships(ref_macros, ref_knn, hier_map)

    print(f"\n  {'Neighbor Relationship':<40} {'CMP %':>8} {'Target %':>8}")
    for rel in ['same_sub_sub_group', 'same_sub_group_diff_subsub', 'same_group_diff_subgroup', 'diff_group']:
        print(f"  {rel:<40} {ref_nr.get(rel, 0):>8.1f} {target_nr.get(rel, 0):>8.1f}")

    # --- 2e: Co-Location Discovery ---
    print(f"\n[Step 2e] Cross-hierarchy co-location discovery...")
    co_location_groups = find_co_location_groups(ref_macros, ref_knn, hier_map)
    print(f"  Found {len(co_location_groups)} co-location groups")

    coloc_table = []
    for i, group in enumerate(co_location_groups[:20]):
        info = analyze_co_location_group(group, ref_macros, target_macros, hier_map)
        coloc_table.append(info)

    if coloc_table:
        print(f"\n  {'ID':>3} {'#Mac':>5} {'#Branches':>9} {'Common Attr':<20} {'CMP Bbox':>12} {'Tgt Bbox':>12} {'Spread':>7}")
        for i, row in enumerate(coloc_table[:10]):
            flag = " ***" if row['spread_ratio'] > 2.0 else ""
            print(f"  {i:>3} {row['n_macros']:>5} {row['n_branches']:>9} {row['common_attr']:<20} "
                  f"{row['ref_bbox']:>12} {row['tgt_bbox']:>12} {row['spread_ratio']:>7.2f}{flag}")

    # --- 2f: Connectivity Validation ---
    print(f"\n[Step 2f] Connectivity validation of co-location groups...")
    # Baseline: within sub-sub-group pairs
    baseline_shared = []
    for group_name, members in ref_by_subsub.items():
        if len(members) >= 2:
            avg = pairwise_shared_nets(members, ref_m2n)
            baseline_shared.append(avg)
    baseline_avg = sum(baseline_shared) / len(baseline_shared) if baseline_shared else 1.0
    print(f"  Baseline avg pairwise shared nets (within sub-sub-group): {baseline_avg:.1f}")

    coloc_validation = []
    for i, row in enumerate(coloc_table[:10]):
        avg_shared = pairwise_shared_nets(row['members'], ref_m2n)
        ratio_to_baseline = avg_shared / baseline_avg if baseline_avg > 0 else 0

        # Method B: broadcast nets
        broadcast_nets = []
        for nid, ni in ref_net_info.items():
            group_macros_in_net = [m for m in ni['macros'] if m in row['members']]
            if len(group_macros_in_net) >= 3:
                broadcast_nets.append(nid)

        ref_broadcast_hpwl = 0
        tgt_broadcast_hpwl = 0
        for nid in broadcast_nets:
            ni = ref_net_info[nid]
            ref_positions = [(ref_macros[m]['cx'], ref_macros[m]['cy']) for m in ni['macros'] if m in ref_macros]
            tgt_positions = [(target_macros[m]['cx'], target_macros[m]['cy']) for m in ni['macros'] if m in target_macros]
            if len(ref_positions) >= 2:
                x0, y0, x1, y1 = bbox(ref_positions)
                ref_broadcast_hpwl += (x1 - x0) + (y1 - y0)
            if len(tgt_positions) >= 2:
                x0, y0, x1, y1 = bbox(tgt_positions)
                tgt_broadcast_hpwl += (x1 - x0) + (y1 - y0)

        justified = "Method A" if ratio_to_baseline >= 2.0 else (
            "Method B" if (tgt_broadcast_hpwl - ref_broadcast_hpwl) > 0 else "No")

        coloc_validation.append({
            'id': i,
            'common_attr': row['common_attr'],
            'avg_shared': avg_shared,
            'ratio_a': ratio_to_baseline,
            'n_broadcast': len(broadcast_nets),
            'ref_broadcast_hpwl': ref_broadcast_hpwl,
            'tgt_broadcast_hpwl': tgt_broadcast_hpwl,
            'broadcast_gap': tgt_broadcast_hpwl - ref_broadcast_hpwl,
            'justified': justified,
        })

    if coloc_validation:
        print(f"\n  {'ID':>3} {'Attr':<20} {'Avg Shared':>10} {'RatioA':>7} {'#Bcast':>6} {'Bcast Gap':>10} {'Justified':<10}")
        for row in coloc_validation:
            print(f"  {row['id']:>3} {row['common_attr']:<20} {row['avg_shared']:>10.1f} {row['ratio_a']:>7.2f} "
                  f"{row['n_broadcast']:>6} {row['broadcast_gap']:>10.0f} {row['justified']:<10}")

    elapsed_step2 = time.time() - t_start
    print(f"\n  Step 2 complete: {elapsed_step2:.1f}s")

    # ====================================================================
    # Step 3: HPWL Analysis
    # ====================================================================
    print("\n" + "=" * 70)
    print("STEP 3: HPWL ANALYSIS")
    print("=" * 70)

    # --- 3x: Top-Degraded Net Analysis ---
    print("\n[Step 3x] Top-degraded net analysis...")
    print("  Computing net HPWL...")
    target_net_hpwl = compute_all_net_hpwl(target_net_info, target_macros)
    ref_net_hpwl = compute_all_net_hpwl(ref_net_info, ref_macros)

    top_degraded = top_degraded_net_analysis(
        target_net_info, ref_net_info, target_net_hpwl, ref_net_hpwl, hier_map)

    print(f"  Total multi-macro nets with HPWL: {len(top_degraded['net_deltas'])}")
    print(f"  Top 10% count: {top_degraded['n_top']}")
    print(f"  Total top-10% delta: {top_degraded['total_top_delta']:,.0f} um")

    print(f"\n  Top 20 nets by delta:")
    print(f"  {'Net Name (truncated)':<60} {'Tgt HPWL':>9} {'CMP HPWL':>9} {'Delta':>9} {'#Mac':>4}")
    for row in top_degraded['top_nets'][:20]:
        short_name = row['name'][-58:] if len(row['name']) > 58 else row['name']
        print(f"  {short_name:<60} {row['target_hpwl']:>9.0f} {row['ref_hpwl']:>9.0f} "
              f"{row['delta']:>9.0f} {len(row['macros']):>4}")

    print(f"\n  Top 20 macros by frequency in top-10% degraded nets:")
    for m, info in top_degraded['macro_freq_sorted'][:20]:
        short = m[-68:] if len(m) > 68 else m
        print(f"    {short:<70} count={info['count']:>3} delta={info['total_delta']:>10.0f}")

    print(f"\n  Broadcast nets in top-10%: {len(top_degraded['broadcast_in_top'])}")
    print(f"  Broadcast delta: {top_degraded['broadcast_delta']:,.0f} um "
          f"({100 * top_degraded['broadcast_delta'] / max(top_degraded['total_top_delta'], 1):.1f}% of top-10%)")

    print(f"\n  Shared-vs-varying patterns:")
    for pattern, count in sorted(top_degraded['shared_varying_patterns'].items(), key=lambda x: -x[1])[:5]:
        print(f"    [{count:>4}x] {pattern}")

    # Leaf-component broadcast groups
    leaf_bcast = top_degraded['leaf_broadcast_groups']
    if leaf_bcast:
        print(f"\n  Leaf-component broadcast groups (shared naming component across sub-groups):")
        print(f"  {'Leaf Component':<40} {'#Nets':>6} {'#Macros':>7} {'#SubGrp':>7} "
              f"{'CMP HPWL':>10} {'Tgt HPWL':>10} {'Delta':>10}")
        for key, info in leaf_bcast[:20]:
            print(f"  {key:<40} {info['count']:>6} {len(info['macros']):>7} "
                  f"{len(info['sub_groups_spanned']):>7} {info['ref_hpwl']:>10,.0f} "
                  f"{info['target_hpwl']:>10,.0f} {info['delta']:>+10,.0f}")

    # --- 3a: Hierarchy-Level HPWL ---
    print(f"\n[Step 3a] Hierarchy-level HPWL comparison...")
    target_level_hpwl, target_level_count = compute_hierarchy_hpwl(target_net_info, target_net_hpwl, hier_map)
    ref_level_hpwl, ref_level_count = compute_hierarchy_hpwl(ref_net_info, ref_net_hpwl, hier_map)

    print(f"  {'Level':<40} {'CMP HPWL':>12} {'#Nets':>6} {'Tgt HPWL':>12} {'#Nets':>6} {'Gap':>12}")
    total_ref_h = 0
    total_tgt_h = 0
    for level in ['intra_sub_sub_group', 'intra_subgroup_cross_subsub', 'intra_group_cross_subgroup', 'inter_group']:
        rh = ref_level_hpwl.get(level, 0)
        rc = ref_level_count.get(level, 0)
        th = target_level_hpwl.get(level, 0)
        tc = target_level_count.get(level, 0)
        gap = th - rh
        total_ref_h += rh
        total_tgt_h += th
        better = "CMP" if rh < th else "Target"
        print(f"  {level:<40} {rh:>12,.0f} {rc:>6} {th:>12,.0f} {tc:>6} {gap:>+12,.0f} ({better})")
    print(f"  {'TOTAL':<40} {total_ref_h:>12,.0f} {'':>6} {total_tgt_h:>12,.0f} {'':>6} {total_tgt_h - total_ref_h:>+12,.0f}")

    # --- 3b: Per-Discrepancy Attribution ---
    print(f"\n[Step 3b] Per-discrepancy HPWL attribution...")
    total_macro_hpwl_gap = total_tgt_h - total_ref_h
    discrepancy_table = compute_discrepancy_hpwl(
        flagged_inter, flagged_spread, target_net_info,
        target_net_hpwl, ref_net_hpwl, target_by_subgroup,
        target_by_subsub, total_macro_hpwl_gap)

    if discrepancy_table:
        print(f"\n  {'Discrepancy':<60} {'Type':<12} {'#Nets':>6} {'HPWL Gap':>12} {'%Gap':>6}")
        for row in discrepancy_table[:15]:
            print(f"  {row['desc']:<60} {row['type']:<12} {row['affected_nets']:>6} "
                  f"{row['hpwl_gap']:>+12,.0f} {row['pct']:>+6.1f}%")

    # --- 3c: Stdcell Pull-Away ---
    print(f"\n[Step 3c] Stdcell pull-away diagnosis...")
    pullaway_findings = compute_pullaway_findings(
        target_macros, ref_macros, target_by_subgroup, ref_by_subgroup)
    if pullaway_findings:
        print(f"  Groups with centroid shift > 200 um:")
        for f_item in pullaway_findings[:10]:
            print(f"    {f_item['group']}: shift={f_item['shift']:.0f} um")

    # ====================================================================
    # Step 4: eGR Comparison
    # ====================================================================
    print(f"\n" + "=" * 70)
    print("STEP 4: eGR COMPARISON")
    print("=" * 70)

    egr_metrics = [
        ('Total WL (um)', target_egr.get('total_wl', 0), ref_egr.get('total_wl', 0)),
        ('HPWL (um)', target_egr.get('hpwl', 0), ref_egr.get('hpwl', 0)),
        ('Overflow H%', target_egr.get('overflow_h', 0), ref_egr.get('overflow_h', 0)),
        ('Overflow V%', target_egr.get('overflow_v', 0), ref_egr.get('overflow_v', 0)),
        ('Total Vias', target_egr.get('total_vias', 0), ref_egr.get('total_vias', 0)),
        ('Clock WL (um)', target_egr.get('clock_wl', 0), ref_egr.get('clock_wl', 0)),
    ]

    print(f"\n  {'Metric':<20} {'Target':>15} {'CMP':>15} {'Best':>8}")
    for metric, tval, rval in egr_metrics:
        best = "CMP" if rval <= tval else "Target"
        if isinstance(tval, float):
            print(f"  {metric:<20} {tval:>15.2f} {rval:>15.2f} {best:>8}")
        else:
            print(f"  {metric:<20} {tval:>15,} {rval:>15,} {best:>8}")

    # Per-layer
    print(f"\n  {'Layer':<12} {'CMP WL':>12} {'Tgt WL':>12} {'CMP Vias':>12} {'Tgt Vias':>12}")
    for layer in sorted(ref_egr.get('layer_wl', {}).keys()):
        rw = ref_egr['layer_wl'].get(layer, 0)
        tw = target_egr.get('layer_wl', {}).get(layer, 0)
        rv = ref_egr['layer_vias'].get(layer, 0)
        tv = target_egr.get('layer_vias', {}).get(layer, 0)
        print(f"  {layer:<12} {rw:>12,} {tw:>12,} {rv:>12,} {tv:>12,}")

    # ====================================================================
    # Step 6: Generate Report
    # ====================================================================
    print(f"\n" + "=" * 70)
    print("STEP 6: GENERATING REPORT")
    print("=" * 70)

    report = generate_report(
        design=design, target_dir=target_dir, ref_dir=ref_dir, output_dir=output_dir,
        target_macros=target_macros, ref_macros=ref_macros, target_fp=target_fp,
        target_egr=target_egr, ref_egr=ref_egr, hier_map=hier_map,
        target_zs=target_zs, ref_zs=ref_zs,
        flagged_inter=flagged_inter, inter_group_table=inter_group_table,
        flagged_spread=flagged_spread, spread_table=spread_table,
        jaccard_dists=jaccard_dists, target_nr=target_nr, ref_nr=ref_nr,
        coloc_table=coloc_table, coloc_validation=coloc_validation,
        top_degraded=top_degraded,
        target_level_hpwl=target_level_hpwl, ref_level_hpwl=ref_level_hpwl,
        target_level_count=target_level_count, ref_level_count=ref_level_count,
        discrepancy_table=discrepancy_table, pullaway_findings=pullaway_findings)

    output_path = os.path.join(output_dir, "analysis_suggestion.md")
    os.makedirs(output_dir, exist_ok=True)
    with open(output_path, 'w') as f:
        f.write(report)

    elapsed_total = time.time() - t_start
    print(f"\n  Written to: {output_path}")
    print(f"\nAnalysis complete in {elapsed_total:.1f}s")


if __name__ == '__main__':
    main()
