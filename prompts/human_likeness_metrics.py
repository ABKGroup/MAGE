"""
Human-Likeness Metrics for Macro Placement Evaluation (paper-exact)
===================================================================

Implements the four human-likeness metrics EXACTLY as defined in Section
"Human-Likeness Metrics" of the MAGE paper (paper.tex, sec:human_likeliness_metrics).

All metrics are normalized to [0, 1], where 1 denotes the most human-like
outcome. Notation follows the paper: M is the set of placed macros, C the
core region, and c_w the minimum channel width between macros (fixed before
evaluation; c_w = 20 um for NG45, 10 um for GF12).

  1. Notch score
     A notch is a concave step in the collective macro silhouette. We scan
     the leftmost, rightmost, topmost, and bottommost macro extents along
     each axis. A step change larger than c_w between consecutive scan
     positions is counted as a notch.
         S_notch = max(0, 1 - (sum_i d_i * l_i) / (L_total * 2 * c_w))
     where d_i is the perpendicular depth of the i-th notch, l_i is the
     length over which the notch persists along the scanned silhouette, and
     L_total is the total scanned silhouette length.

  2. Whitespace score
     Area-weighted rectangularity of free-space regions. The core is
     rasterized at resolution c_w/4; connected free-space regions are found
     with 4-connectivity (regions are connected only if they share a
     horizontal or vertical edge). For each significant region with area
     A_j >= 4*c_w^2, rectangularity is q_j = A_j / (W_j_bb * H_j_bb).
         S_ws = (sum_{j: A_j >= 4c_w^2} q_j * A_j) / (sum_{j: A_j >= 4c_w^2} A_j)

  3. Pocket score
     A pocket is a free-space subregion whose minimum cross-sectional width
     is less than 2*c_w, or whose area is below the minimum significant
     free-space threshold 4*c_w^2.
         S_pocket = 1 - A_pocket / A_free

  4. Alignment score
         S_align = w1*S_snap + w2*S_edge + w3*S_corner + w4*S_stack
     with w1=0.3, w2=0.2, w3=0.2, w4=0.3 and geometric tolerance
     tau = c_w/2 for all coordinate-level comparisons.
       - S_snap:   fraction of macros with at least one edge within tau of
                   the core boundary.
       - S_edge:   fraction of macro edges aligned with another macro edge
                   within tau.
       - S_corner: fraction of convex core-boundary corners occupied by a
                   macro within tau (one macro edge within tau of each
                   incident boundary segment).
       - S_stack:  fraction of abutted macro pairs that are valid. Two
                   macros are abutted if their gap along one axis is less
                   than tau and their projections overlap along the
                   orthogonal axis. valid(m_i, m_j) holds if vertically
                   abutted macros have matching widths within tau, or
                   horizontally abutted macros have matching heights within
                   tau. If the set of abutted pairs is EMPTY, S_stack is
                   OMITTED and the remaining alignment weights are
                   renormalized (this avoids rewarding placements that avoid
                   stacking entirely).

  Overall:  S_HM = (S_notch + S_ws + S_pocket + S_align) / 4

Inputs:
  - macros: list of dicts with keys {name, x, y, w, h} (lower-left corner)
  - core: rectangular core (core_x, core_y, core_w, core_h)
  - channel_width: c_w, the minimum routing channel width (constant)

The rasterization resolution is fixed at c_w/4 per the paper and is not a
tunable parameter.
"""

import numpy as np
from typing import List, Dict, Tuple
import math
import csv
import os
import glob
import json
import argparse

try:
    # ndimage.sum_labels requires scipy >= 1.6; older releases expose the
    # same computation as ndimage.sum.
    from scipy import ndimage as _ndimage
    if not hasattr(_ndimage, 'sum_labels'):
        _ndimage.sum_labels = _ndimage.sum
except ImportError:
    pass  # scipy-dependent metrics will raise on use


# =============================================================================
# Utility: rasterized grid representation (resolution = c_w / 4, per paper)
# =============================================================================

def build_occupancy_grid(macros: List[Dict], core_x: float, core_y: float,
                         core_w: float, core_h: float,
                         resolution: float) -> np.ndarray:
    """
    Build a 2D binary grid where 1 = occupied by macro, 0 = free space.
    Macro edges are snapped to the nearest grid line to minimize
    rasterization bias.
    """
    nx = int(round(core_w / resolution))
    ny = int(round(core_h / resolution))
    grid = np.zeros((ny, nx), dtype=np.int8)

    for m in macros:
        gx0 = max(0, min(nx, int(round((m['x'] - core_x) / resolution))))
        gy0 = max(0, min(ny, int(round((m['y'] - core_y) / resolution))))
        gx1 = max(0, min(nx, int(round((m['x'] + m['w'] - core_x) / resolution))))
        gy1 = max(0, min(ny, int(round((m['y'] + m['h'] - core_y) / resolution))))
        grid[gy0:gy1, gx0:gx1] = 1

    return grid


def find_free_regions(grid: np.ndarray) -> Tuple[np.ndarray, int]:
    """
    Connected-component labeling of free space (grid == 0).

    Per the paper, two free-space regions are considered connected only if
    they share a horizontal or vertical edge (4-connectivity); diagonal
    adjacency does not count. scipy's default structure is 4-connected.
    """
    from scipy import ndimage
    free_mask = (grid == 0)
    structure = ndimage.generate_binary_structure(2, 1)  # 4-connectivity
    labeled, num_regions = ndimage.label(free_mask, structure=structure)
    return labeled, num_regions


# =============================================================================
# Metric 1: Notch score
# =============================================================================

def _silhouette_runs(macros: List[Dict], lo: float, hi: float,
                     axis: str, side: str) -> List[List[Tuple[float, float]]]:
    """
    Compute the macro silhouette profile as exact constant-value runs.

    axis='y': scan along y in [lo, hi]; profile value at each y is the
              leftmost (side='min', over macro x) or rightmost (side='max',
              over macro x+w) macro extent among macros spanning that y.
    axis='x': scan along x; profile value is the bottommost (side='min') or
              topmost (side='max') macro extent.

    Returns a list of contiguous VALID segments (positions where at least
    one macro spans); each segment is a list of (run_length, value) runs
    with consecutive equal-valued intervals merged.
    """
    eps = 1e-9

    if axis == 'y':
        intervals = [(max(m['y'], lo), min(m['y'] + m['h'], hi),
                      m['x'] if side == 'min' else m['x'] + m['w'])
                     for m in macros]
    else:
        intervals = [(max(m['x'], lo), min(m['x'] + m['w'], hi),
                      m['y'] if side == 'min' else m['y'] + m['h'])
                     for m in macros]

    intervals = [(a, b, v) for (a, b, v) in intervals if b - a > eps]
    if not intervals:
        return []

    # Breakpoints where the set of spanning macros can change.
    breaks = sorted({lo, hi} | {a for a, _, _ in intervals}
                    | {b for _, b, _ in intervals})

    segments = []
    current_segment = []
    for k in range(len(breaks) - 1):
        a, b = breaks[k], breaks[k + 1]
        if b - a <= eps:
            continue
        mid = 0.5 * (a + b)
        vals = [v for (ia, ib, v) in intervals if ia <= mid <= ib]
        if not vals:
            # Invalid position (no macro spans): close the current segment.
            if current_segment:
                segments.append(current_segment)
                current_segment = []
            continue
        value = min(vals) if side == 'min' else max(vals)
        length = b - a
        if current_segment and abs(current_segment[-1][1] - value) <= eps:
            current_segment[-1] = (current_segment[-1][0] + length, value)
        else:
            current_segment.append((length, value))
    if current_segment:
        segments.append(current_segment)

    return segments


def compute_notch_score(macros: List[Dict], core_x: float, core_y: float,
                        core_w: float, core_h: float,
                        channel_width: float) -> Tuple[float, Dict]:
    """
    Notch score (paper definition):

        S_notch = max(0, 1 - (sum_i d_i * l_i) / (L_total * 2 * c_w))

    Notches are detected by scanning the leftmost, rightmost, topmost, and
    bottommost macro extents along each axis. A step change larger than c_w
    between consecutive scan positions is a notch with perpendicular depth
    d_i (the step magnitude) and persistence length l_i (the length of the
    recessed silhouette run adjacent to the step). L_total is the total
    scanned silhouette length over all four scans.
    """
    if not macros:
        return 1.0, {'notch_area': 0.0, 'total_silhouette_length': 0.0,
                     'num_notches': 0}

    cw = channel_width

    # (segments, recessed_direction): for min-extent profiles (left/bottom
    # silhouettes) a LARGER value is recessed into the macro region; for
    # max-extent profiles (right/top) a SMALLER value is recessed.
    scans = [
        (_silhouette_runs(macros, core_y, core_y + core_h, 'y', 'min'), +1),  # left
        (_silhouette_runs(macros, core_y, core_y + core_h, 'y', 'max'), -1),  # right
        (_silhouette_runs(macros, core_x, core_x + core_w, 'x', 'min'), +1),  # bottom
        (_silhouette_runs(macros, core_x, core_x + core_w, 'x', 'max'), -1),  # top
    ]

    notch_area = 0.0
    total_length = 0.0
    num_notches = 0

    for segments, recessed_sign in scans:
        for runs in segments:
            total_length += sum(length for length, _ in runs)
            for k in range(1, len(runs)):
                (len_prev, val_prev), (len_curr, val_curr) = runs[k - 1], runs[k]
                d = abs(val_curr - val_prev)
                if d > cw:
                    # The recessed run persists the notch.
                    if (val_curr - val_prev) * recessed_sign > 0:
                        ell = len_curr
                    else:
                        ell = len_prev
                    notch_area += d * ell
                    num_notches += 1

    if total_length <= 0:
        return 1.0, {'notch_area': 0.0, 'total_silhouette_length': 0.0,
                     'num_notches': 0}

    score = max(0.0, 1.0 - notch_area / (total_length * 2.0 * cw))
    details = {
        'notch_area': round(notch_area, 4),
        'total_silhouette_length': round(total_length, 4),
        'num_notches': num_notches,
    }
    return score, details


# =============================================================================
# Metric 2: Whitespace score
# =============================================================================

def compute_whitespace_score(macros: List[Dict], core_x: float, core_y: float,
                             core_w: float, core_h: float,
                             channel_width: float) -> Tuple[float, Dict]:
    """
    Whitespace score (paper definition): area-weighted rectangularity of
    significant free-space regions.

    The core is rasterized at resolution c_w/4. Connected free-space regions
    are found with 4-connectivity. For each significant region with area
    A_j >= 4*c_w^2, rectangularity is q_j = A_j / (W_j_bb * H_j_bb), where
    W_j_bb, H_j_bb are the region's bounding-box width and height.

        S_ws = (sum_{j: A_j >= 4c_w^2} q_j * A_j) / (sum_{j: A_j >= 4c_w^2} A_j)

    Degenerate cases (formula undefined): no free space at all -> 1.0;
    free space exists but no region reaches the significance threshold -> 0.0.
    """
    from scipy import ndimage

    resolution = channel_width / 4.0
    grid = build_occupancy_grid(macros, core_x, core_y, core_w, core_h,
                                resolution)
    labeled, num_regions = find_free_regions(grid)

    if num_regions == 0:
        return 1.0, {'num_regions': 0, 'num_significant_regions': 0}

    min_significant_area = 4.0 * channel_width * channel_width
    cell_area = resolution * resolution

    slices = ndimage.find_objects(labeled)
    weighted_sum = 0.0
    total_weight = 0.0
    num_significant = 0

    for rid, sl in enumerate(slices, start=1):
        if sl is None:
            continue
        mask = (labeled[sl] == rid)
        area = float(np.sum(mask)) * cell_area
        if area < min_significant_area:
            continue
        bbox_w = (sl[1].stop - sl[1].start) * resolution
        bbox_h = (sl[0].stop - sl[0].start) * resolution
        rectangularity = min(1.0, area / (bbox_w * bbox_h))
        weighted_sum += rectangularity * area
        total_weight += area
        num_significant += 1

    if total_weight <= 0:
        return 0.0, {'num_regions': num_regions, 'num_significant_regions': 0}

    score = max(0.0, min(1.0, weighted_sum / total_weight))
    details = {
        'num_regions': num_regions,
        'num_significant_regions': num_significant,
    }
    return score, details


# =============================================================================
# Metric 3: Pocket score
# =============================================================================

def compute_pocket_score(macros: List[Dict], core_x: float, core_y: float,
                         core_w: float, core_h: float,
                         channel_width: float
                         ) -> Tuple[float, Dict, np.ndarray]:
    """
    Pocket score (paper definition):

        S_pocket = 1 - A_pocket / A_free

    A free-space SUBREGION is a pocket if:
      (a) its minimum cross-sectional width is less than 2*c_w, or
      (b) its area is below the minimum significant free-space threshold
          4*c_w^2.

    Criterion (a) is implemented via morphological opening of the free-space
    mask with a square structuring element of side 2*c_w: the cells removed
    by the opening belong to subregions narrower than 2*c_w. Criterion (b)
    is then applied to the connected components of the remaining (wide)
    free space.

    Returns (score, details, pocket_mask) where pocket_mask is a boolean
    grid of cells classified as pockets (for visualization).
    """
    from scipy import ndimage

    resolution = channel_width / 4.0
    grid = build_occupancy_grid(macros, core_x, core_y, core_w, core_h,
                                resolution)
    free_mask = (grid == 0)
    total_free_cells = int(np.sum(free_mask))
    cell_area = resolution * resolution

    if total_free_cells == 0:
        return 1.0, {'pocket_area': 0.0, 'free_area': 0.0}, \
            np.zeros_like(free_mask, dtype=bool)

    # (a) Subregions with min cross-sectional width < 2*c_w: removed by
    # morphological opening with a square of side 2*c_w.
    struct_size = max(1, int(round(2.0 * channel_width / resolution)))
    structure = np.ones((struct_size, struct_size), dtype=bool)
    opened = ndimage.binary_opening(free_mask, structure=structure)
    wide_mask = opened & free_mask
    narrow_pocket_mask = free_mask & ~wide_mask

    # (b) Remaining wide subregions with area < 4*c_w^2 are also pockets.
    min_significant_area = 4.0 * channel_width * channel_width
    structure_4conn = ndimage.generate_binary_structure(2, 1)
    labeled, num_regions = ndimage.label(wide_mask, structure=structure_4conn)
    small_pocket_mask = np.zeros_like(free_mask, dtype=bool)
    if num_regions > 0:
        region_cells = ndimage.sum_labels(wide_mask, labeled,
                                          index=np.arange(1, num_regions + 1))
        for rid, cells in enumerate(region_cells, start=1):
            if cells * cell_area < min_significant_area:
                small_pocket_mask |= (labeled == rid)

    pocket_mask = narrow_pocket_mask | small_pocket_mask
    pocket_area = float(np.sum(pocket_mask)) * cell_area
    free_area = total_free_cells * cell_area

    score = max(0.0, min(1.0, 1.0 - pocket_area / free_area))
    details = {
        'pocket_area': round(pocket_area, 4),
        'free_area': round(free_area, 4),
        'narrow_pocket_area': round(float(np.sum(narrow_pocket_mask)) * cell_area, 4),
        'small_pocket_area': round(float(np.sum(small_pocket_mask)) * cell_area, 4),
    }
    return score, details, pocket_mask


# =============================================================================
# Metric 4: Alignment score
# =============================================================================

def find_abutted_pairs(macros: List[Dict],
                       channel_width: float) -> List[Tuple[int, int, str]]:
    """
    Find all abutted macro pairs (paper definition): two macros are abutted
    if their gap along one axis is less than tau = c_w/2 and their
    projections overlap along the orthogonal axis.

    Returns list of (i, j, direction) where direction is:
      'vertical'   - abutted along y (stacked vertically; facing horizontal
                     edges within tau, x-projections overlap)
      'horizontal' - abutted along x (side-by-side; facing vertical edges
                     within tau, y-projections overlap)
    """
    tau = channel_width / 2.0
    pairs = []
    n = len(macros)

    for i in range(n):
        mi = macros[i]
        mi_x0, mi_y0 = mi['x'], mi['y']
        mi_x1, mi_y1 = mi_x0 + mi['w'], mi_y0 + mi['h']

        for j in range(i + 1, n):
            mj = macros[j]
            mj_x0, mj_y0 = mj['x'], mj['y']
            mj_x1, mj_y1 = mj_x0 + mj['w'], mj_y0 + mj['h']

            x_overlap = min(mi_x1, mj_x1) - max(mi_x0, mj_x0)
            y_overlap = min(mi_y1, mj_y1) - max(mi_y0, mj_y0)

            # Vertical abutment: gap along y < tau, x-projections overlap.
            if x_overlap > 0:
                gap_y = min(abs(mi_y1 - mj_y0), abs(mj_y1 - mi_y0))
                if gap_y < tau:
                    pairs.append((i, j, 'vertical'))
                    continue

            # Horizontal abutment: gap along x < tau, y-projections overlap.
            if y_overlap > 0:
                gap_x = min(abs(mi_x1 - mj_x0), abs(mj_x1 - mi_x0))
                if gap_x < tau:
                    pairs.append((i, j, 'horizontal'))
                    continue

    return pairs


def compute_alignment_score(macros: List[Dict], core_x: float, core_y: float,
                            core_w: float, core_h: float,
                            channel_width: float) -> Tuple[float, Dict]:
    """
    Alignment score (paper definition):

        S_align = w1*S_snap + w2*S_edge + w3*S_corner + w4*S_stack

    with w1=0.3, w2=0.2, w3=0.2, w4=0.3 and tolerance tau = c_w/2 for all
    coordinate-level comparisons. If the set of abutted pairs is empty,
    S_stack is omitted and the remaining weights are renormalized.
    """
    if not macros:
        return 1.0, {}

    tau = channel_width / 2.0
    core_left = core_x
    core_right = core_x + core_w
    core_bottom = core_y
    core_top = core_y + core_h

    # --- S_snap: fraction of macros with at least one edge within tau of
    # the core boundary ---
    snapped_count = 0
    for m in macros:
        mx0, my0 = m['x'], m['y']
        mx1, my1 = mx0 + m['w'], my0 + m['h']
        snapped = (abs(mx0 - core_left) <= tau or
                   abs(mx1 - core_right) <= tau or
                   abs(my0 - core_bottom) <= tau or
                   abs(my1 - core_top) <= tau)
        if snapped:
            snapped_count += 1
    s_snap = snapped_count / len(macros)

    # --- S_edge: fraction of macro edges aligned with another macro edge
    # within tau (direct pairwise comparison, same orientation) ---
    n = len(macros)
    x_coords = [(m['x'], m['x'] + m['w']) for m in macros]
    y_coords = [(m['y'], m['y'] + m['h']) for m in macros]

    aligned_edges = 0
    for i in range(n):
        for coords, all_coords in ((x_coords[i], x_coords),
                                   (y_coords[i], y_coords)):
            for e in coords:  # the macro's two edges of this orientation
                aligned = any(
                    j != i and (abs(e - all_coords[j][0]) <= tau or
                                abs(e - all_coords[j][1]) <= tau)
                    for j in range(n))
                if aligned:
                    aligned_edges += 1
    s_edge = aligned_edges / (4 * n)

    # --- S_corner: fraction of convex core-boundary corners occupied by a
    # macro within tau. For a rectangular core all four corners are convex
    # (interior angle 90 degrees). A corner is occupied when one macro edge
    # lies within tau of each incident boundary segment. ---
    convex_corners = [
        (core_left, core_bottom),
        (core_right, core_bottom),
        (core_left, core_top),
        (core_right, core_top),
    ]
    corners_occupied = 0
    for cx, cy in convex_corners:
        for m in macros:
            mx0, my0 = m['x'], m['y']
            mx1, my1 = mx0 + m['w'], my0 + m['h']
            near_vertical_seg = (abs(mx0 - cx) <= tau or abs(mx1 - cx) <= tau)
            near_horizontal_seg = (abs(my0 - cy) <= tau or abs(my1 - cy) <= tau)
            if near_vertical_seg and near_horizontal_seg:
                corners_occupied += 1
                break
    s_corner = corners_occupied / len(convex_corners)

    # --- S_stack: fraction of abutted pairs that are valid ---
    abutted_pairs = find_abutted_pairs(macros, channel_width)

    def pair_valid(i, j, direction):
        mi, mj = macros[i], macros[j]
        if direction == 'vertical':
            return abs(mi['w'] - mj['w']) <= tau
        return abs(mi['h'] - mj['h']) <= tau

    if abutted_pairs:
        valid_count = sum(1 for i, j, d in abutted_pairs if pair_valid(i, j, d))
        s_stack = valid_count / len(abutted_pairs)
    else:
        valid_count = 0
        s_stack = None  # omitted; weights renormalized below

    # --- Weighted combination ---
    w1, w2, w3, w4 = 0.3, 0.2, 0.2, 0.3
    if s_stack is not None:
        score = w1 * s_snap + w2 * s_edge + w3 * s_corner + w4 * s_stack
    else:
        # No abutted pairs: omit S_stack and renormalize remaining weights.
        score = (w1 * s_snap + w2 * s_edge + w3 * s_corner) / (w1 + w2 + w3)

    details = {
        'boundary_snap': round(s_snap, 4),
        'edge_align': round(s_edge, 4),
        'corner_occ': round(s_corner, 4),
        'stack_regularity': None if s_stack is None else round(s_stack, 4),
        'stack_omitted': s_stack is None,
        'num_abutted_pairs': len(abutted_pairs),
        'num_valid_pairs': valid_count,
    }
    return min(1.0, max(0.0, score)), details


# =============================================================================
# Combined human-likeness score
# =============================================================================

def compute_human_likeness_metrics(macros: List[Dict],
                                   core_x: float, core_y: float,
                                   core_w: float, core_h: float,
                                   channel_width: float) -> Dict:
    """
    Compute all four human-likeness metrics and the overall score:

        S_HM = (S_notch + S_ws + S_pocket + S_align) / 4

    Args:
        macros: list of {name, x, y, w, h} dicts (lower-left corner coords)
        core_x, core_y: lower-left corner of core boundary
        core_w, core_h: width and height of core boundary
        channel_width: c_w, the minimum channel width (um); per the paper,
            20 um for NG45 and 10 um for GF12.

    Returns:
        dict with all scores and sub-score details
    """
    notch, notch_details = compute_notch_score(
        macros, core_x, core_y, core_w, core_h, channel_width)
    whitespace, ws_details = compute_whitespace_score(
        macros, core_x, core_y, core_w, core_h, channel_width)
    pocket, pocket_details, _pocket_mask = compute_pocket_score(
        macros, core_x, core_y, core_w, core_h, channel_width)
    alignment, align_details = compute_alignment_score(
        macros, core_x, core_y, core_w, core_h, channel_width)

    overall = (notch + whitespace + pocket + alignment) / 4.0

    return {
        'notch_score': round(notch, 4),
        'whitespace_score': round(whitespace, 4),
        'pocket_score': round(pocket, 4),
        'alignment_score': round(alignment, 4),
        'overall_score': round(overall, 4),
        'notch_details': notch_details,
        'whitespace_details': ws_details,
        'pocket_details': pocket_details,
        'alignment_details': align_details,
    }


# =============================================================================
# CSV parsing utilities
# =============================================================================

def find_csv(directory: str, suffix: str) -> str:
    """Find a CSV file matching *_<suffix>.csv in the given directory."""
    pattern = os.path.join(directory, f'*_{suffix}.csv')
    matches = glob.glob(pattern)
    if not matches:
        raise FileNotFoundError(f"No *_{suffix}.csv found in {directory}")
    if len(matches) > 1:
        print(f"Warning: multiple *_{suffix}.csv files found, using {matches[0]}")
    return matches[0]


def parse_floorplan_csv(path: str) -> Tuple[float, float, float, float]:
    """
    Parse a floorplan CSV and extract the core boundary. Rectangular
    floorplans use a single 'core' row; rectilinear floorplans use
    'core_0', 'core_1', ... — in that case the first sub-rectangle
    ('core_0') is returned, which only approximates the true core.
    Returns (core_x, core_y, core_w, core_h).
    """
    with open(path, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row['Type'].strip() in ('core', 'core_0'):
                return (
                    float(row['llx']),
                    float(row['lly']),
                    float(row['width']),
                    float(row['height']),
                )
    raise ValueError(f"No core or core_0 row found in {path}")


def parse_macro_csv(path: str) -> List[Dict]:
    """
    Parse a macro CSV and return list of macro dicts.
    Returns list of {'name': str, 'x': float, 'y': float, 'w': float, 'h': float}.
    """
    macros = []
    with open(path, 'r') as f:
        reader = csv.DictReader(f)
        for row in reader:
            macros.append({
                'name': row['Name'].strip(),
                'x': float(row['X']),
                'y': float(row['Y']),
                'w': float(row['Width']),
                'h': float(row['Height']),
            })
    return macros


# =============================================================================
# Debug visualization
# =============================================================================

def generate_debug_visualization(macros: List[Dict], core_x: float,
                                 core_y: float, core_w: float, core_h: float,
                                 channel_width: float, output_path: str):
    """Generate a 2-panel debug PNG: free-space regions and pockets."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    resolution = channel_width / 4.0
    grid = build_occupancy_grid(macros, core_x, core_y, core_w, core_h,
                                resolution)
    free_mask = (grid == 0)
    labeled, num_regions = find_free_regions(grid)
    _, _, pocket_mask = compute_pocket_score(macros, core_x, core_y, core_w,
                                             core_h, channel_width)

    fig, axes = plt.subplots(1, 2, figsize=(16, 8))

    # Panel 1: occupancy grid with labeled free regions
    ax = axes[0]
    display = np.zeros((*grid.shape, 3), dtype=np.float32)
    display[grid == 1] = [0.5, 0.5, 0.5]  # macros in gray
    if num_regions > 0:
        cmap = matplotlib.colormaps.get_cmap('tab20').resampled(max(num_regions, 1))
        for rid in range(1, num_regions + 1):
            display[labeled == rid] = cmap(rid % 20)[:3]
    ax.imshow(display, origin='lower', aspect='equal')
    ax.set_title(f'Free-Space Regions ({num_regions} regions)')
    ax.set_xlabel('X (cells)')
    ax.set_ylabel('Y (cells)')

    # Panel 2: pockets map (green=usable, red=pocket, gray=macro)
    ax = axes[1]
    display2 = np.zeros((*grid.shape, 3), dtype=np.float32)
    display2[grid == 1] = [0.5, 0.5, 0.5]
    display2[free_mask & ~pocket_mask] = [0.2, 0.8, 0.2]
    display2[pocket_mask] = [0.9, 0.1, 0.1]
    pocket_cells = np.sum(pocket_mask)
    free_cells = np.sum(free_mask)
    pocket_pct = 100.0 * pocket_cells / free_cells if free_cells > 0 else 0
    ax.imshow(display2, origin='lower', aspect='equal')
    ax.set_title(f'Pockets (red={pocket_pct:.1f}% of free space)')
    ax.set_xlabel('X (cells)')

    plt.tight_layout()
    plt.savefig(output_path, dpi=150, bbox_inches='tight')
    plt.close()
    print(f"Visualization saved to: {output_path}")


# =============================================================================
# CLI entry point
# =============================================================================

if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='Compute human-likeness metrics for macro placement '
                    '(paper-exact implementation)')
    parser.add_argument('design_dir', type=str,
                        help='Path to the llm_eval directory containing CSVs')
    parser.add_argument('--channel_width', type=float, default=10.0,
                        help='Minimum channel width c_w in um '
                             '(paper: 20 for NG45, 10 for GF12; default: 10.0)')
    parser.add_argument('--visualize', action='store_true',
                        help='Generate debug visualization PNG')
    args = parser.parse_args()

    design_dir = args.design_dir

    floorplan_path = find_csv(design_dir, 'floorplan')
    macro_path = find_csv(design_dir, 'macro')

    print(f"Floorplan CSV: {floorplan_path}")
    print(f"Macro CSV:     {macro_path}")

    core_x, core_y, core_w, core_h = parse_floorplan_csv(floorplan_path)
    macros = parse_macro_csv(macro_path)

    print(f"Core boundary: x={core_x}, y={core_y}, w={core_w}, h={core_h}")
    print(f"Number of macros: {len(macros)}")
    print(f"Channel width (c_w): {args.channel_width}")
    print(f"Rasterization resolution (c_w/4): {args.channel_width / 4.0}")
    print()

    results = compute_human_likeness_metrics(
        macros, core_x, core_y, core_w, core_h,
        channel_width=args.channel_width)

    print("=" * 60)
    print("Human-Likeness Metrics (paper-exact)")
    print("=" * 60)
    print(f"  Notch:      {results['notch_score']}")
    print(f"    Details:  {results['notch_details']}")
    print(f"  Whitespace: {results['whitespace_score']}")
    print(f"    Details:  {results['whitespace_details']}")
    print(f"  Pocket:     {results['pocket_score']}")
    print(f"    Details:  {results['pocket_details']}")
    print(f"  Alignment:  {results['alignment_score']}")
    print(f"    Details:  {results['alignment_details']}")
    print(f"  Overall:    {results['overall_score']}")

    output_path = os.path.join(design_dir, 'human_likeness_metrics_paper.json')
    with open(output_path, 'w') as f:
        json.dump(results, f, indent=2)
    print(f"\nResults saved to: {output_path}")

    if args.visualize:
        viz_path = os.path.join(design_dir, 'debug_visualization_paper.png')
        generate_debug_visualization(macros, core_x, core_y, core_w, core_h,
                                     args.channel_width, viz_path)
