"""Smart Construction Grid Detector & Consensus 1:1 Auto-Scale engine for PDFOverlay.

Detects architectural / structural grid bubbles (N3–N7, A–Z, 1–99), reconstructs
continuous mathematical grid axes (even across dashed centerlines), matches bay
dimension strings (e.g. 2800, 8600, 9000 or 9.000 m), and uses multi-bay
consensus voting with full IEEE-754 float64 precision.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import pymupdf as fitz

from .models import MM_PER_PT, STANDARD_SCALES

Point2D = Tuple[float, float]
Segment2D = Tuple[float, float, float, float]
Circle2D = Tuple[float, float, float]
GridAxis2D = Tuple[str, float, float, float, str]  # (orient 'V'|'H', coord, span_min, span_max, label)

_GRID_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-/'’]{0,5}$")
_PURE_BIG_NUM_RE = re.compile(r"^\d{4,}$")
_DIM_TOKEN_RE = re.compile(r"^(\d{1,3}(?:[,\s]\d{3})+|\d+(?:\.\d{1,3})?)(mm|m)?$", re.IGNORECASE)


@dataclass(frozen=True)
class DetectedGridLine:
    """A detected vertical or horizontal construction grid axis (in local page pt)."""

    label: str
    orientation: str  # "V" (x = coord_pt) or "H" (y = coord_pt)
    coord_pt: float
    span_min_pt: float
    span_max_pt: float
    bubble_center: Optional[Point2D] = None
    bubble_radius: float = 0.0
    segment_support_pt: float = 0.0

    def to_grid_axis_2d(self) -> GridAxis2D:
        return (self.orientation, self.coord_pt, self.span_min_pt, self.span_max_pt, self.label)


@dataclass(frozen=True)
class GridBayMatch:
    """A matched dimension between two adjacent parallel grid lines."""

    grid_a: str
    grid_b: str
    orientation: str
    coord_a_pt: float
    coord_b_pt: float
    dim_pos_pt: Point2D
    paper_dist_mm: float
    dim_value_mm: float
    raw_text: str
    implied_scale: float


@dataclass
class GridDetectionResult:
    """Complete result of grid line detection & consensus auto-scale analysis."""

    grids: List[DetectedGridLine] = field(default_factory=list)
    bays: List[GridBayMatch] = field(default_factory=list)
    recommended_scale: Optional[float] = None
    recommended_pt_to_mm: Optional[float] = None
    nearest_standard_scale: Optional[float] = None
    consensus_bays: int = 0
    total_adjacent_bays: int = 0
    confidence: float = 0.0
    is_fit_to_page: bool = False

    def to_grid_axes(self) -> List[GridAxis2D]:
        return [g.to_grid_axis_2d() for g in self.grids]


def _parse_dim_value_mm(raw_text: str) -> Optional[float]:
    s = raw_text.strip()
    if not s or s[0] in ("+", "-"):
        return None
    m = _DIM_TOKEN_RE.match(s)
    if not m:
        return None
    num_str = m.group(1).replace(" ", "")
    unit = (m.group(2) or "").lower()

    if "," in num_str:
        try:
            val = float(num_str.replace(",", ""))
        except ValueError:
            return None
        if unit == "m":
            val *= 1000.0
        return val if 300.0 <= val <= 100000.0 else None

    if "." in num_str:
        try:
            val = float(num_str)
        except ValueError:
            return None
        if unit == "mm":
            return val if 300.0 <= val <= 100000.0 else None
        val_mm = val * 1000.0
        return val_mm if 300.0 <= val_mm <= 100000.0 else None

    try:
        val = float(num_str)
    except ValueError:
        return None
    if unit == "m":
        val *= 1000.0
    elif unit == "" and val < 300.0:
        return None
    return val if 300.0 <= val <= 100000.0 else None


def _deduplicate_circles(circles: Sequence[Circle2D]) -> List[Circle2D]:
    min_r = 2.0 / MM_PER_PT  # 4 mm diameter
    max_r = 12.5 / MM_PER_PT  # 25 mm diameter
    cands = [c for c in circles if min_r <= c[2] <= max_r]
    cands.sort(key=lambda c: c[2], reverse=True)
    kept: List[Circle2D] = []
    for cx, cy, r in cands:
        if any(math.hypot(cx - kx, cy - ky) <= max(2.2, kr * 0.35) for kx, ky, kr in kept):
            continue
        kept.append((cx, cy, r))
    return kept


def _extract_bubble_label(
    cx: float,
    cy: float,
    r: float,
    words: Sequence[Tuple[float, float, float, float, str]],
) -> str:
    inside: List[Tuple[float, str]] = []
    limit = r * 0.88
    for x0, y0, x1, y1, txt in words:
        wx = 0.5 * (x0 + x1)
        wy = 0.5 * (y0 + y1)
        if math.hypot(wx - cx, wy - cy) <= limit:
            if (x1 - x0) <= r * 2.3 and (y1 - y0) <= r * 2.3:
                inside.append((x0, txt.strip()))
    if not inside:
        return ""
    inside.sort(key=lambda t: t[0])
    joined = "".join(t[1] for t in inside)
    if not _GRID_LABEL_RE.match(joined) or _PURE_BIG_NUM_RE.match(joined):
        return ""
    return joined


def _collect_collinear_support(
    orient: str,
    coord: float,
    tol_pt: float,
    segs: Sequence[Segment2D],
) -> Tuple[float, float, float, float]:
    sum_w = 0.0
    sum_c = 0.0
    s_min = float("inf")
    s_max = float("-inf")
    if orient == "V":
        for x1, y1, x2, y2 in segs:
            if abs(x1 - x2) > 0.35:
                continue
            xm = 0.5 * (x1 + x2)
            if abs(xm - coord) > tol_pt:
                continue
            seg_len = abs(y2 - y1)
            if seg_len < 1.0:
                continue
            sum_w += seg_len
            sum_c += xm * seg_len
            lo = y1 if y1 < y2 else y2
            hi = y2 if y2 > y1 else y1
            if lo < s_min:
                s_min = lo
            if hi > s_max:
                s_max = hi
    else:
        for x1, y1, x2, y2 in segs:
            if abs(y1 - y2) > 0.35:
                continue
            ym = 0.5 * (y1 + y2)
            if abs(ym - coord) > tol_pt:
                continue
            seg_len = abs(x2 - x1)
            if seg_len < 1.0:
                continue
            sum_w += seg_len
            sum_c += ym * seg_len
            lo = x1 if x1 < x2 else x2
            hi = x2 if x2 > x1 else x1
            if lo < s_min:
                s_min = lo
            if hi > s_max:
                s_max = hi

    if sum_w <= 0.0:
        return coord, 0.0, 0.0, 0.0
    return sum_c / sum_w, s_min, s_max, sum_w


def _cluster_ocg_grid_axes(
    orient: str,
    grid_segs: Sequence[Segment2D],
    page_span_pt: float,
) -> List[DetectedGridLine]:
    axis_segs: List[Tuple[float, float, float, float]] = []
    for x1, y1, x2, y2 in grid_segs:
        if orient == "V" and abs(x1 - x2) <= 0.35:
            lo, hi = (y1, y2) if y1 <= y2 else (y2, y1)
            if hi - lo >= 1.5:
                axis_segs.append((0.5 * (x1 + x2), lo, hi, hi - lo))
        elif orient == "H" and abs(y1 - y2) <= 0.35:
            lo, hi = (x1, x2) if x1 <= x2 else (x2, x1)
            if hi - lo >= 1.5:
                axis_segs.append((0.5 * (y1 + y2), lo, hi, hi - lo))

    if not axis_segs:
        return []
    axis_segs.sort(key=lambda t: t[0])

    clusters: List[List[Tuple[float, float, float, float]]] = [[axis_segs[0]]]
    for item in axis_segs[1:]:
        if abs(item[0] - clusters[-1][-1][0]) <= 1.2:
            clusters[-1].append(item)
        else:
            clusters.append([item])

    out: List[DetectedGridLine] = []
    min_span = max(page_span_pt * 0.22, 60.0)
    idx = 1
    for cl in clusters:
        smin = min(t[1] for t in cl)
        smax = max(t[2] for t in cl)
        tot_len = sum(t[3] for t in cl)
        if (smax - smin) >= min_span and tot_len >= 25.0:
            w_coord = sum(t[0] * t[3] for t in cl) / tot_len
            prefix = "GV" if orient == "V" else "GH"
            out.append(
                DetectedGridLine(
                    label=f"{prefix}{idx}",
                    orientation=orient,
                    coord_pt=w_coord,
                    span_min_pt=smin,
                    span_max_pt=smax,
                    segment_support_pt=tot_len,
                )
            )
            idx += 1
    return out


def detect_grids_from_page_geometry(
    page: fitz.Page,
    segments: Sequence[Segment2D],
    circles: Sequence[Circle2D],
    grid_layer_segments: Sequence[Segment2D] = (),
) -> GridDetectionResult:
    """Detect construction grid lines & exact float64 consensus scale from an open PyMuPDF page.

    All returned coordinates are in PDFOverlay's local page frame (origin at page.rect top-left).
    """
    rect = page.rect
    x0_off = float(rect.x0)
    y0_off = float(rect.y0)
    page_w = max(float(rect.width), 1.0)
    page_h = max(float(rect.height), 1.0)

    words: List[Tuple[float, float, float, float, str]] = []
    try:
        for w in page.get_text("words"):
            txt = str(w[4]).strip()
            if txt:
                words.append(
                    (
                        float(w[0]) - x0_off,
                        float(w[1]) - y0_off,
                        float(w[2]) - x0_off,
                        float(w[3]) - y0_off,
                        txt,
                    )
                )
    except Exception:
        pass

    v_segs: List[Segment2D] = []
    h_segs: List[Segment2D] = []
    for seg in segments:
        x1, y1, x2, y2 = seg
        # Skip the 4 artificial sheet border lines (x == 0 or x == page_w, y == 0 or y == page_h)
        if abs(x1 - x2) <= 0.35 and abs(y2 - y1) >= 1.0:
            if not (x1 <= 0.5 or abs(x1 - page_w) <= 0.5):
                v_segs.append(seg)
        elif abs(y1 - y2) <= 0.35 and abs(x2 - x1) >= 1.0:
            if not (y1 <= 0.5 or abs(y1 - page_h) <= 0.5):
                h_segs.append(seg)

    dedup_circles = _deduplicate_circles(circles)
    bubbles: List[Tuple[float, float, float, str]] = []
    for cx, cy, r in dedup_circles:
        lbl = _extract_bubble_label(cx, cy, r, words)
        bubbles.append((cx, cy, r, lbl))

    def _extract_grids_from_bubbles(orient: str) -> List[DetectedGridLine]:
        aligned_idx = 1 if orient == "V" else 0
        coord_idx = 0 if orient == "V" else 1
        segs = v_segs if orient == "V" else h_segs
        page_span = page_h if orient == "V" else page_w

        ordered = sorted(bubbles, key=lambda b: b[aligned_idx])
        groups: List[List[Tuple[float, float, float, str]]] = []
        for b in ordered:
            placed = False
            for grp in groups:
                ref_pos = statistics.median(x[aligned_idx] for x in grp)
                ref_r = statistics.median(x[2] for x in grp)
                if (
                    abs(b[aligned_idx] - ref_pos) <= max(ref_r * 0.65, 4.0)
                    and 0.72 <= (b[2] / max(ref_r, 1e-4)) <= 1.38
                ):
                    grp.append(b)
                    placed = True
                    break
            if not placed:
                groups.append([b])

        raw_lines: List[DetectedGridLine] = []
        auto_idx = 1
        for grp in groups:
            if len(grp) < 2:
                continue
            grp.sort(key=lambda b: b[coord_idx])
            labeled_count = sum(1 for b in grp if b[3])
            supported: List[DetectedGridLine] = []
            for cx, cy, r, lbl in grp:
                c_raw = cx if orient == "V" else cy
                a_raw = cy if orient == "V" else cx
                tol = max(1.2, r * 0.14)
                w_coord, smin, smax, tot_len = _collect_collinear_support(
                    orient, c_raw, tol, segs
                )
                has_line = tot_len >= max(r * 1.2, 12.0) and (
                    (smax - smin) >= max(r * 2.5, 25.0)
                )
                if not has_line:
                    continue
                span_min = min(a_raw - r, smin)
                span_max = max(a_raw + r, smax)
                use_coord = w_coord if tot_len >= 12.0 else c_raw
                tag = lbl or f"{'V' if orient == 'V' else 'H'}{auto_idx}"
                if not lbl:
                    auto_idx += 1
                supported.append(
                    DetectedGridLine(
                        label=tag,
                        orientation=orient,
                        coord_pt=use_coord,
                        span_min_pt=span_min,
                        span_max_pt=span_max,
                        bubble_center=(cx, cy),
                        bubble_radius=r,
                        segment_support_pt=tot_len,
                    )
                )
            min_needed = 2 if labeled_count >= 2 else 3
            if len(supported) >= min_needed:
                max_span = max(g.span_max_pt - g.span_min_pt for g in supported)
                if max_span >= max(page_span * 0.08, 45.0):
                    raw_lines.extend(supported)

        raw_lines.sort(key=lambda g: g.coord_pt)
        merged: List[DetectedGridLine] = []
        for g in raw_lines:
            if merged and abs(g.coord_pt - merged[-1].coord_pt) <= 2.2:
                prev = merged[-1]
                w_tot = prev.segment_support_pt + g.segment_support_pt
                new_coord = (
                    (prev.coord_pt * prev.segment_support_pt + g.coord_pt * g.segment_support_pt)
                    / w_tot
                    if w_tot > 0
                    else 0.5 * (prev.coord_pt + g.coord_pt)
                )
                merged[-1] = DetectedGridLine(
                    label=prev.label if len(prev.label) <= len(g.label) else g.label,
                    orientation=orient,
                    coord_pt=new_coord,
                    span_min_pt=min(prev.span_min_pt, g.span_min_pt),
                    span_max_pt=max(prev.span_max_pt, g.span_max_pt),
                    bubble_center=prev.bubble_center or g.bubble_center,
                    bubble_radius=max(prev.bubble_radius, g.bubble_radius),
                    segment_support_pt=max(prev.segment_support_pt, g.segment_support_pt),
                )
            else:
                merged.append(g)
        return merged

    v_grids = _extract_grids_from_bubbles("V")
    h_grids = _extract_grids_from_bubbles("H")

    if len(v_grids) < 2 and grid_layer_segments:
        v_grids = _cluster_ocg_grid_axes("V", grid_layer_segments, page_h)
    if len(h_grids) < 2 and grid_layer_segments:
        h_grids = _cluster_ocg_grid_axes("H", grid_layer_segments, page_w)

    all_grids = v_grids + h_grids
    if len(v_grids) < 2 and len(h_grids) < 2:
        return GridDetectionResult(grids=all_grids)

    dim_words: List[Tuple[float, float, float, str]] = []
    for x0, y0, x1, y1, txt in words:
        val_mm = _parse_dim_value_mm(txt)
        if val_mm is None:
            continue
        wx = 0.5 * (x0 + x1)
        wy = 0.5 * (y0 + y1)
        if any(math.hypot(wx - cx, wy - cy) <= r * 0.95 for cx, cy, r, _ in bubbles):
            continue
        dim_words.append((wx, wy, val_mm, txt))

    bay_candidates: Dict[Tuple[str, int], List[GridBayMatch]] = {}
    total_adjacent_bays = 0

    def _collect_bay_candidates(orient: str, grids_sorted: Sequence[DetectedGridLine]) -> None:
        nonlocal total_adjacent_bays
        if len(grids_sorted) < 2:
            return
        for i in range(len(grids_sorted) - 1):
            ga = grids_sorted[i]
            gb = grids_sorted[i + 1]
            gap_pt = gb.coord_pt - ga.coord_pt
            paper_mm = gap_pt * MM_PER_PT
            if paper_mm < 5.0:
                continue
            total_adjacent_bays += 1
            mid_coord = 0.5 * (ga.coord_pt + gb.coord_pt)
            mid_tol = max(gap_pt * 0.26, 16.0)
            span_lo = min(ga.span_min_pt, gb.span_min_pt) - 45.0
            span_hi = max(ga.span_max_pt, gb.span_max_pt) + 45.0

            matches: List[GridBayMatch] = []
            for wx, wy, val_mm, raw_txt in dim_words:
                w_coord = wx if orient == "V" else wy
                w_perp = wy if orient == "V" else wx
                if abs(w_coord - mid_coord) > mid_tol:
                    continue
                if not (span_lo <= w_perp <= span_hi):
                    continue
                implied = val_mm / paper_mm
                if not (5.0 <= implied <= 2000.0):
                    continue
                matches.append(
                    GridBayMatch(
                        grid_a=ga.label,
                        grid_b=gb.label,
                        orientation=orient,
                        coord_a_pt=ga.coord_pt,
                        coord_b_pt=gb.coord_pt,
                        dim_pos_pt=(wx, wy),
                        paper_dist_mm=paper_mm,
                        dim_value_mm=val_mm,
                        raw_text=raw_txt,
                        implied_scale=implied,
                    )
                )
            if matches:
                bay_candidates[(orient, i)] = matches

    _collect_bay_candidates("V", v_grids)
    _collect_bay_candidates("H", h_grids)

    if not bay_candidates:
        return GridDetectionResult(grids=all_grids, total_adjacent_bays=total_adjacent_bays)

    all_cands = [m for ms in bay_candidates.values() for m in ms]
    best_cluster: List[GridBayMatch] = []
    best_score: Tuple[int, int, float] = (0, 0, -1e9)

    for seed in all_cands:
        s0 = seed.implied_scale
        picked: List[GridBayMatch] = []
        support_words = 0
        for _, ms in bay_candidates.items():
            in_tol = [m for m in ms if abs(m.implied_scale - s0) / s0 <= 0.006]
            if in_tol:
                support_words += len(in_tol)
                in_tol.sort(
                    key=lambda m: (
                        abs(m.implied_scale - s0) / s0,
                        abs(
                            (m.dim_pos_pt[0] if m.orientation == "V" else m.dim_pos_pt[1])
                            - 0.5 * (m.coord_a_pt + m.coord_b_pt)
                        ),
                    )
                )
                picked.append(in_tol[0])
        if not picked:
            continue
        med_s = statistics.median(m.implied_scale for m in picked)
        nearest_std = min(STANDARD_SCALES, key=lambda sc: abs(sc - med_s))
        std_err = abs(med_s - nearest_std) / nearest_std
        score = (len(picked), support_words, -std_err)
        if score > best_score:
            best_score = score
            best_cluster = picked

    if not best_cluster:
        return GridDetectionResult(grids=all_grids, total_adjacent_bays=total_adjacent_bays)

    total_dim_mm = sum(m.dim_value_mm for m in best_cluster)
    total_gap_pt = sum(abs(m.coord_b_pt - m.coord_a_pt) for m in best_cluster)
    if total_gap_pt > 1e-6:
        exact_pt_to_mm = total_dim_mm / total_gap_pt
        recommended = exact_pt_to_mm / MM_PER_PT
    else:
        recommended = statistics.median(m.implied_scale for m in best_cluster)
        exact_pt_to_mm = recommended * MM_PER_PT

    nearest_std = min(STANDARD_SCALES, key=lambda sc: abs(sc - recommended))
    rel_err_std = abs(recommended - nearest_std) / nearest_std
    is_fit_to_page = rel_err_std > 0.004

    n_bays = len(best_cluster)
    if n_bays >= 3:
        conf = 0.98
    elif n_bays == 2:
        conf = 0.90
    else:
        conf = 0.72 if not is_fit_to_page else 0.62

    best_cluster.sort(key=lambda m: (0 if m.orientation == "V" else 1, m.coord_a_pt))

    return GridDetectionResult(
        grids=all_grids,
        bays=best_cluster,
        recommended_scale=recommended,
        recommended_pt_to_mm=exact_pt_to_mm,
        nearest_standard_scale=nearest_std,
        consensus_bays=n_bays,
        total_adjacent_bays=total_adjacent_bays,
        confidence=conf,
        is_fit_to_page=is_fit_to_page,
    )
