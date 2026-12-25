"""AutoCAD-grade spatial vector Osnap engine for PDFOverlay.

Upgraded with CADFlow v1.5+ optimizations:
  - Full-page stroke extraction (no premature 80k cutoff that dropped late A0 Grid/Dim layers)
  - Skips fill-only solid hatch polygons (except thin filled line-rects)
  - Fits circles from both cubic Bézier chains (2/3/4/8 arcs) and closed polylines (10–128 facets)
  - Supports INT (all-angle seg×seg with gap tolerance, seg×circle, grid×seg), END, QUA, CEN,
    MID, PER (perpendicular from reference point), continuous GRID axis (even in dash gaps),
    AXIS (including continuous grid axes for Axis-to-Axis Align), and NEA
  - Always injects the 4 exact paper sheet boundary edges & corners for raster/scanned PDFs
"""

from __future__ import annotations

from collections import defaultdict
import math
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import pymupdf as fitz  # PyMuPDF

from .grid_detector import (
    Circle2D,
    GridAxis2D,
    GridDetectionResult,
    Point2D,
    detect_grids_from_page_geometry,
)
from .models import LayerModel, SnapResult

Segment = Tuple[float, float, float, float]

_GRID_LAYER_KEYWORDS = ("grid", "axis", "truc", "luoi", "s-grid", "a-grid", "gl-", "gr-")


def _sample_cubic_bezier(
    p0: Point2D, p1: Point2D, p2: Point2D, p3: Point2D, steps: int = 4
) -> List[Point2D]:
    pts: List[Point2D] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        mt2 = mt * mt
        t2 = t * t
        x = (
            mt2 * mt * p0[0]
            + 3.0 * mt2 * t * p1[0]
            + 3.0 * mt * t2 * p2[0]
            + t2 * t * p3[0]
        )
        y = (
            mt2 * mt * p0[1]
            + 3.0 * mt2 * t * p1[1]
            + 3.0 * mt * t2 * p2[1]
            + t2 * t * p3[1]
        )
        pts.append((x, y))
    return pts


def try_fit_circle_from_beziers(
    beziers: Sequence[Tuple[Point2D, Point2D, Point2D, Point2D]],
    rel_tol: float = 0.015,
) -> Optional[Circle2D]:
    """Detect if 4 connected cubic Bézier curves form a true circle."""
    if len(beziers) != 4:
        return None
    for i in range(4):
        end_pt = beziers[i][3]
        next_start = beziers[(i + 1) % 4][0]
        if math.hypot(end_pt[0] - next_start[0], end_pt[1] - next_start[1]) > 1e-2:
            return None

    anchors = [b[0] for b in beziers]
    cx = sum(p[0] for p in anchors) / 4.0
    cy = sum(p[1] for p in anchors) / 4.0
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in anchors]
    r_avg = sum(radii) / 4.0
    if r_avg < 1.0:
        return None
    for r in radii:
        if abs(r - r_avg) > r_avg * rel_tol:
            return None
    for p0, p1, p2, p3 in beziers:
        mx = 0.125 * (p0[0] + 3.0 * p1[0] + 3.0 * p2[0] + p3[0])
        my = 0.125 * (p0[1] + 3.0 * p1[1] + 3.0 * p2[1] + p3[1])
        if abs(math.hypot(mx - cx, my - cy) - r_avg) > r_avg * rel_tol:
            return None
    return (cx, cy, r_avg)


def try_fit_circle_from_polyline(
    points: Sequence[Point2D],
    rel_tol: float = 0.04,
    min_vertices: int = 10,
    min_radius: float = 1.5,
) -> Optional[Circle2D]:
    """Detect if a closed polyline (e.g. 16–64 facet Revit/AutoCAD circle) forms a true circle."""
    if len(points) < min_vertices:
        return None
    pts = list(points)
    if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 0.5:
        pts.pop()
    if len(pts) < min_vertices:
        return None

    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    bw = x1 - x0
    bh = y1 - y0
    if bw < min_radius * 2.0 or bh < min_radius * 2.0:
        return None
    if not (0.93 <= (bw / max(bh, 1e-6)) <= 1.07):
        return None

    cx = 0.5 * (x0 + x1)
    cy = 0.5 * (y0 + y1)
    r_est = 0.25 * (bw + bh)
    if r_est < min_radius:
        return None

    max_err = max(r_est * rel_tol, 0.25)
    quad_mask = 0
    for px, py in pts:
        dx = px - cx
        dy = py - cy
        if abs(math.hypot(dx, dy) - r_est) > max_err:
            return None
        if dx >= 0.0 and dy >= 0.0:
            quad_mask |= 1
        elif dx < 0.0 and dy >= 0.0:
            quad_mask |= 2
        elif dx < 0.0 and dy < 0.0:
            quad_mask |= 4
        else:
            quad_mask |= 8
    if quad_mask != 0xF:
        return None
    return (cx, cy, r_est)


def _seg_intersect(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    x3: float,
    y3: float,
    x4: float,
    y4: float,
    tol_pt: float = 0.45,
) -> Optional[Tuple[float, float]]:
    """Compute exact intersection of two 2D segments with small endpoint gap tolerance."""
    if (
        max(x1, x2) + tol_pt < min(x3, x4)
        or max(x3, x4) + tol_pt < min(x1, x2)
        or max(y1, y2) + tol_pt < min(y3, y4)
        or max(y3, y4) + tol_pt < min(y1, y2)
    ):
        return None

    dx1 = x2 - x1
    dy1 = y2 - y1
    dx2 = x4 - x3
    dy2 = y4 - y3
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) < 1e-9:
        return None

    len1 = math.hypot(dx1, dy1)
    len2 = math.hypot(dx2, dy2)
    if len1 < 1e-6 or len2 < 1e-6:
        return None
    if abs(denom) / (len1 * len2) < 0.025:
        return None

    rx = x3 - x1
    ry = y3 - y1
    t = (rx * dy2 - ry * dx2) / denom
    u = (rx * dy1 - ry * dx1) / denom
    et = tol_pt / len1
    eu = tol_pt / len2
    if -et <= t <= 1.0 + et and -eu <= u <= 1.0 + eu:
        return (x1 + t * dx1, y1 + t * dy1)
    return None


def _line_circle_intersections(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    cx: float,
    cy: float,
    r: float,
    tol_pt: float = 0.45,
) -> List[Point2D]:
    dx = x2 - x1
    dy = y2 - y1
    a = dx * dx + dy * dy
    if a < 1e-9:
        return []
    fx = x1 - cx
    fy = y1 - cy
    b = 2.0 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - r * r
    disc = b * b - 4.0 * a * c
    if disc < -1e-6:
        t_closest = max(0.0, min(1.0, -(fx * dx + fy * dy) / a))
        px = x1 + t_closest * dx
        py = y1 + t_closest * dy
        dist = math.hypot(px - cx, py - cy)
        if abs(dist - r) <= tol_pt and dist > 1e-6:
            sc = r / dist
            return [(cx + (px - cx) * sc, cy + (py - cy) * sc)]
        return []

    disc = max(disc, 0.0)
    sqrt_d = math.sqrt(disc)
    inv_2a = 0.5 / a
    et = tol_pt / math.sqrt(a)
    out: List[Point2D] = []
    for t in ((-b - sqrt_d) * inv_2a, (-b + sqrt_d) * inv_2a):
        if -et <= t <= 1.0 + et:
            out.append((x1 + t * dx, y1 + t * dy))
    return out


def _closest_point_on_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> Tuple[float, float, float, float]:
    """Return (cx, cy, dist, unclamped_t) of closest point on segment to (px, py)."""
    dx = x2 - x1
    dy = y2 - y1
    len2 = dx * dx + dy * dy
    if len2 < 1e-12:
        return (x1, y1, math.hypot(px - x1, py - y1), 0.0)
    t_raw = ((px - x1) * dx + (py - y1) * dy) / len2
    t = 0.0 if t_raw < 0.0 else (1.0 if t_raw > 1.0 else t_raw)
    cx = x1 + t * dx
    cy = y1 + t * dy
    return (cx, cy, math.hypot(px - cx, py - cy), t_raw)


def _is_white_or_empty_fill(fill_raw, fill_opacity) -> bool:
    if fill_raw is None:
        return True
    if fill_opacity is not None and float(fill_opacity) <= 0.01:
        return True
    if isinstance(fill_raw, (int, float)):
        return float(fill_raw) >= 0.97
    if isinstance(fill_raw, (tuple, list)) and len(fill_raw) >= 3:
        return min(float(fill_raw[0]), float(fill_raw[1]), float(fill_raw[2])) >= 0.97
    return False


class PageVectorIndex:
    """
    Fast spatial-hashed vector geometry index for a single PDF page (in local PDF points).
    Supports AutoCAD OSNAP: INT (seg×seg, seg×circle, grid×seg, cross-layer), END, QUA, CEN,
    MID, PER (from ref point), continuous GRID axis, AXIS, and NEA.
    """

    CELL_SIZE: float = 24.0  # PDF points (~8.5 mm on paper)
    SOFT_SEG_BUDGET: int = 500000

    def __init__(
        self,
        segments: Sequence[Segment],
        circles: Sequence[Circle2D] = (),
        extra_points: Sequence[Point2D] = (),
        grid_layer_segments: Sequence[Segment] = (),
        grid_axes: Sequence[GridAxis2D] = (),
        grid_result: Optional[GridDetectionResult] = None,
    ):
        self.segments: List[Segment] = list(segments)
        self.circles: List[Circle2D] = list(circles)
        self.extra_points: List[Point2D] = list(extra_points)
        self.grid_layer_segments: List[Segment] = list(grid_layer_segments)
        self.grid_axes: List[GridAxis2D] = list(grid_axes)
        self.grid_result: Optional[GridDetectionResult] = grid_result

        self.grid: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        self._circ_grid: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        self._pt_grid: Dict[Tuple[int, int], List[Point2D]] = defaultdict(list)
        self._build_grid()

    def _build_grid(self) -> None:
        inv = 1.0 / self.CELL_SIZE
        seg_grid = self.grid
        for idx, (x1, y1, x2, y2) in enumerate(self.segments):
            gx1 = int(math.floor(x1 * inv))
            gy1 = int(math.floor(y1 * inv))
            gx2 = int(math.floor(x2 * inv))
            gy2 = int(math.floor(y2 * inv))
            if gx1 == gx2 and gy1 == gy2:
                seg_grid[(gx1, gy1)].append(idx)
            elif gx1 == gx2:
                lo, hi = (gy1, gy2) if gy1 <= gy2 else (gy2, gy1)
                for gy in range(lo, hi + 1):
                    seg_grid[(gx1, gy)].append(idx)
            elif gy1 == gy2:
                lo, hi = (gx1, gx2) if gx1 <= gx2 else (gx2, gx1)
                for gx in range(lo, hi + 1):
                    seg_grid[(gx, gy1)].append(idx)
            else:
                steps = max(abs(gx2 - gx1), abs(gy2 - gy1))
                inv_s = 1.0 / float(steps)
                dx = x2 - x1
                dy = y2 - y1
                prev_k = None
                for k in range(steps + 1):
                    t = k * inv_s
                    cell = (int(math.floor((x1 + dx * t) * inv)), int(math.floor((y1 + dy * t) * inv)))
                    if cell != prev_k:
                        seg_grid[cell].append(idx)
                        prev_k = cell

        circ_grid = self._circ_grid
        for c_idx, (cx, cy, r) in enumerate(self.circles):
            gx0 = int(math.floor((cx - r) * inv))
            gx1 = int(math.floor((cx + r) * inv))
            gy0 = int(math.floor((cy - r) * inv))
            gy1 = int(math.floor((cy + r) * inv))
            for gx in range(gx0, gx1 + 1):
                for gy in range(gy0, gy1 + 1):
                    circ_grid[(gx, gy)].append(c_idx)

        pt_grid = self._pt_grid
        for px, py in self.extra_points:
            pt_grid[(int(math.floor(px * inv)), int(math.floor(py * inv)))].append((px, py))

    @classmethod
    def from_pdf_page(cls, page: fitz.Page) -> "PageVectorIndex":
        """
        Extract 100% of stroked CAD geometry AND structural filled CAD geometry (columns, walls,
        beams, thick plotted polylines), deduplicated with high budget (500k), plus circles,
        construction grid axes, and the 4 exact paper sheet boundary edges.
        """
        segments: List[Segment] = []
        circles: List[Circle2D] = []
        extra_points: List[Point2D] = []
        grid_layer_segments: List[Segment] = []

        seen_segs: Set[Tuple[int, int, int, int]] = set()
        seen_pts: Set[Tuple[int, int]] = set()

        def _add_extra_pt(px: float, py: float) -> None:
            k = (int(round(px * 20.0)), int(round(py * 20.0)))
            if k not in seen_pts:
                seen_pts.add(k)
                extra_points.append((px, py))

        rect = page.rect
        x0_off = float(rect.x0)
        y0_off = float(rect.y0)
        w = float(rect.width)
        h = float(rect.height)
        if w > 1.0 and h > 1.0:
            for seg in (
                (0.0, 0.0, w, 0.0),
                (w, 0.0, w, h),
                (w, h, 0.0, h),
                (0.0, h, 0.0, 0.0),
            ):
                segments.append(seg)
                q1 = (int(round(seg[0] * 20.0)), int(round(seg[1] * 20.0)))
                q2 = (int(round(seg[2] * 20.0)), int(round(seg[3] * 20.0)))
                seen_segs.add((q1[0], q1[1], q2[0], q2[1]) if q1 <= q2 else (q2[0], q2[1], q1[0], q1[1]))

        try:
            drawings = page.get_drawings()
        except Exception:
            return cls(segments)

        min_len2 = 0.45 * 0.45
        overflow_min_len2 = 1.2 * 1.2  # Gentle 1.2pt fallback only above 500k unique segments
        page_bg_w = w * 0.98
        page_bg_h = h * 0.98

        for path in drawings:
            items = path.get("items")
            if not items:
                continue

            stroke_raw = path.get("color")
            stroke_op = path.get("stroke_opacity")
            if stroke_raw is not None and stroke_op is not None and float(stroke_op) <= 0.01:
                stroke_raw = None
            layer_name = (path.get("layer") or "").lower()
            is_grid_layer = bool(layer_name) and any(kw in layer_name for kw in _GRID_LAYER_KEYWORDS)

            cur_min_len2 = (
                min_len2
                if (is_grid_layer or len(segments) < cls.SOFT_SEG_BUDGET)
                else overflow_min_len2
            )

            def _add_seg(ax: float, ay: float, bx: float, by: float) -> None:
                dx = bx - ax
                dy = by - ay
                if dx * dx + dy * dy < cur_min_len2:
                    return
                qx1 = int(round(ax * 20.0))
                qy1 = int(round(ay * 20.0))
                qx2 = int(round(bx * 20.0))
                qy2 = int(round(by * 20.0))
                key = (qx1, qy1, qx2, qy2) if (qx1, qy1) <= (qx2, qy2) else (qx2, qy2, qx1, qy1)
                if key in seen_segs:
                    return
                seen_segs.add(key)
                seg = (ax, ay, bx, by)
                segments.append(seg)
                if is_grid_layer:
                    grid_layer_segments.append(seg)

            # Handle fill-only paths (Revit/AutoCAD walls, columns, beams, ramps, thick polylines)
            # while skipping pure-white background masks, tiny glyph dots, and giant solid-hatch blobs.
            if stroke_raw is None:
                if _is_white_or_empty_fill(path.get("fill"), path.get("fill_opacity")):
                    continue
                if len(items) > 256:
                    continue
                p_rect = path.get("rect")
                if p_rect is not None:
                    prw = abs(float(p_rect.x1) - float(p_rect.x0))
                    prh = abs(float(p_rect.y1) - float(p_rect.y0))
                    if max(prw, prh) < 2.2:
                        continue
                    if prw >= page_bg_w and prh >= page_bg_h:
                        continue

                if len(items) == 1 and items[0][0] == "re":
                    r = items[0][1]
                    rx0 = float(r.x0) - x0_off
                    ry0 = float(r.y0) - y0_off
                    rx1 = float(r.x1) - x0_off
                    ry1 = float(r.y1) - y0_off
                    rw = abs(rx1 - rx0)
                    rh = abs(ry1 - ry0)
                    if max(rw, rh) < 2.2 or (rw >= page_bg_w and rh >= page_bg_h):
                        continue
                    if min(rw, rh) <= 1.8:
                        # Thin plotted line/dash rendered as filled rect -> extract exact centerline
                        if rw >= rh:
                            ym = 0.5 * (ry0 + ry1)
                            _add_seg(rx0, ym, rx1, ym)
                        else:
                            xm = 0.5 * (rx0 + rx1)
                            _add_seg(xm, ry0, xm, ry1)
                    else:
                        # Structural filled rectangle (column, wall, beam, mullion) -> 4 outer edges
                        _add_seg(rx0, ry0, rx1, ry0)
                        _add_seg(rx1, ry0, rx1, ry1)
                        _add_seg(rx1, ry1, rx0, ry1)
                        _add_seg(rx0, ry1, rx0, ry0)
                    continue

                if len(items) == 1 and items[0][0] == "qu":
                    q = items[0][1]
                    pts_q = (
                        (float(q.ul.x) - x0_off, float(q.ul.y) - y0_off),
                        (float(q.ur.x) - x0_off, float(q.ur.y) - y0_off),
                        (float(q.lr.x) - x0_off, float(q.lr.y) - y0_off),
                        (float(q.ll.x) - x0_off, float(q.ll.y) - y0_off),
                    )
                    l01 = math.hypot(pts_q[1][0] - pts_q[0][0], pts_q[1][1] - pts_q[0][1])
                    l12 = math.hypot(pts_q[2][0] - pts_q[1][0], pts_q[2][1] - pts_q[1][1])
                    if max(l01, l12) < 2.2:
                        continue
                    if min(l01, l12) <= 1.8:
                        if l01 >= l12:
                            m0 = (0.5 * (pts_q[0][0] + pts_q[3][0]), 0.5 * (pts_q[0][1] + pts_q[3][1]))
                            m1 = (0.5 * (pts_q[1][0] + pts_q[2][0]), 0.5 * (pts_q[1][1] + pts_q[2][1]))
                        else:
                            m0 = (0.5 * (pts_q[0][0] + pts_q[1][0]), 0.5 * (pts_q[0][1] + pts_q[1][1]))
                            m1 = (0.5 * (pts_q[2][0] + pts_q[3][0]), 0.5 * (pts_q[2][1] + pts_q[3][1]))
                        _add_seg(m0[0], m0[1], m1[0], m1[1])
                    else:
                        for i_q in range(4):
                            a_q = pts_q[i_q]
                            b_q = pts_q[(i_q + 1) % 4]
                            _add_seg(a_q[0], a_q[1], b_q[0], b_q[1])
                    continue

                # Fall through for multi-item filled CAD polygons (walls, L/T columns, thick rotated
                # polylines, filled circular columns/pipes) using the standard boundary extractor below!

            bezier_run: List[Tuple[Point2D, Point2D, Point2D, Point2D]] = []
            poly_pts: List[Point2D] = []
            poly_valid = True

            def _flush_beziers() -> None:
                if not bezier_run:
                    return
                fitted = try_fit_circle_from_beziers(bezier_run)
                if fitted is None and len(bezier_run) in (2, 3, 4, 6, 8):
                    sampled: List[Point2D] = [bezier_run[0][0]]
                    for b0, b1, b2, b3 in bezier_run:
                        sampled.extend(_sample_cubic_bezier(b0, b1, b2, b3, steps=4))
                    fitted = try_fit_circle_from_polyline(
                        sampled, rel_tol=0.04, min_vertices=8, min_radius=1.5
                    )
                if fitted is not None:
                    circles.append(fitted)
                    for b0, _, _, b3 in bezier_run:
                        _add_extra_pt(b0[0], b0[1])
                        _add_extra_pt(b3[0], b3[1])
                else:
                    for b0, b1, b2, b3 in bezier_run:
                        _add_extra_pt(b0[0], b0[1])
                        _add_extra_pt(b3[0], b3[1])
                        chord2 = (b3[0] - b0[0]) ** 2 + (b3[1] - b0[1]) ** 2
                        if chord2 >= 2.25:
                            pts_b = [b0] + _sample_cubic_bezier(b0, b1, b2, b3, steps=4)
                            for k_b in range(len(pts_b) - 1):
                                _add_seg(pts_b[k_b][0], pts_b[k_b][1], pts_b[k_b + 1][0], pts_b[k_b + 1][1])
                bezier_run.clear()

            for item in items:
                op = item[0]
                if op == "c":
                    poly_valid = False
                    bezier_run.append((
                        (float(item[1].x) - x0_off, float(item[1].y) - y0_off),
                        (float(item[2].x) - x0_off, float(item[2].y) - y0_off),
                        (float(item[3].x) - x0_off, float(item[3].y) - y0_off),
                        (float(item[4].x) - x0_off, float(item[4].y) - y0_off),
                    ))
                    continue

                _flush_beziers()

                if op == "l":
                    x1 = float(item[1].x) - x0_off
                    y1 = float(item[1].y) - y0_off
                    x2 = float(item[2].x) - x0_off
                    y2 = float(item[2].y) - y0_off
                    _add_seg(x1, y1, x2, y2)
                    if poly_valid and len(poly_pts) <= 130:
                        if not poly_pts:
                            poly_pts.append((x1, y1))
                            poly_pts.append((x2, y2))
                        elif abs(poly_pts[-1][0] - x1) <= 0.35 and abs(poly_pts[-1][1] - y1) <= 0.35:
                            poly_pts.append((x2, y2))
                        else:
                            poly_valid = False
                elif op == "re":
                    poly_valid = False
                    r = item[1]
                    rx0 = float(r.x0) - x0_off
                    ry0 = float(r.y0) - y0_off
                    rx1 = float(r.x1) - x0_off
                    ry1 = float(r.y1) - y0_off
                    _add_seg(rx0, ry0, rx1, ry0)
                    _add_seg(rx1, ry0, rx1, ry1)
                    _add_seg(rx1, ry1, rx0, ry1)
                    _add_seg(rx0, ry1, rx0, ry0)
                elif op == "qu":
                    poly_valid = False
                    q = item[1]
                    pts_q = (
                        (float(q.ul.x) - x0_off, float(q.ul.y) - y0_off),
                        (float(q.ur.x) - x0_off, float(q.ur.y) - y0_off),
                        (float(q.lr.x) - x0_off, float(q.lr.y) - y0_off),
                        (float(q.ll.x) - x0_off, float(q.ll.y) - y0_off),
                    )
                    for i_q in range(4):
                        a_q = pts_q[i_q]
                        b_q = pts_q[(i_q + 1) % 4]
                        _add_seg(a_q[0], a_q[1], b_q[0], b_q[1])

            _flush_beziers()

            if poly_valid and 8 <= len(poly_pts) <= 129:
                if math.hypot(poly_pts[0][0] - poly_pts[-1][0], poly_pts[0][1] - poly_pts[-1][1]) <= 0.6:
                    c_fit = try_fit_circle_from_polyline(poly_pts, min_vertices=8)
                    if c_fit is not None:
                        circles.append(c_fit)

        grid_res = detect_grids_from_page_geometry(
            page=page,
            segments=segments,
            circles=circles,
            grid_layer_segments=grid_layer_segments,
        )

        return cls(
            segments=segments,
            circles=circles,
            extra_points=extra_points,
            grid_layer_segments=grid_layer_segments,
            grid_axes=grid_res.to_grid_axes(),
            grid_result=grid_res,
        )

    def _query_segment_indices(self, x: float, y: float, radius: float) -> List[int]:
        inv = 1.0 / self.CELL_SIZE
        min_cx = int(math.floor((x - radius) * inv))
        max_cx = int(math.floor((x + radius) * inv))
        min_cy = int(math.floor((y - radius) * inv))
        max_cy = int(math.floor((y + radius) * inv))
        seen: Set[int] = set()
        result: List[int] = []
        grid = self.grid
        for cx in range(min_cx, max_cx + 1):
            for cy in range(min_cy, max_cy + 1):
                bucket = grid.get((cx, cy))
                if bucket:
                    for idx in bucket:
                        if idx not in seen:
                            seen.add(idx)
                            result.append(idx)
        return result

    def _query_circles(self, x: float, y: float, radius: float) -> List[Circle2D]:
        if not self._circ_grid:
            return []
        inv = 1.0 / self.CELL_SIZE
        min_cx = int(math.floor((x - radius) * inv))
        max_cx = int(math.floor((x + radius) * inv))
        min_cy = int(math.floor((y - radius) * inv))
        max_cy = int(math.floor((y + radius) * inv))
        seen: Set[int] = set()
        out: List[Circle2D] = []
        cgrid = self._circ_grid
        circles = self.circles
        for cx in range(min_cx, max_cx + 1):
            for cy in range(min_cy, max_cy + 1):
                bucket = cgrid.get((cx, cy))
                if not bucket:
                    continue
                for c_idx in bucket:
                    if c_idx in seen:
                        continue
                    seen.add(c_idx)
                    ccx, ccy, cr = circles[c_idx]
                    if (
                        x >= ccx - cr - radius
                        and x <= ccx + cr + radius
                        and y >= ccy - cr - radius
                        and y <= ccy + cr + radius
                    ):
                        out.append((ccx, ccy, cr))
        return out

    def find_snap_local(
        self,
        lx: float,
        ly: float,
        radius_local: float,
        enable_int: bool = True,
        enable_end: bool = True,
        enable_mid: bool = True,
        enable_axis: bool = True,
        axis_only: bool = False,
        ref_pt_local: Optional[Point2D] = None,
    ) -> Optional[Tuple[float, float, str, float, Optional[Segment]]]:
        """Backwards-compatible 5-tuple snap lookup."""
        res = self.find_snap_local_ex(
            lx,
            ly,
            radius_local,
            enable_int=enable_int,
            enable_end=enable_end,
            enable_mid=enable_mid,
            enable_axis=enable_axis,
            axis_only=axis_only,
            ref_pt_local=ref_pt_local,
        )
        if res is None:
            return None
        return (res[0], res[1], res[2], res[3], res[4])

    def query_near_segments_local(
        self, lx: float, ly: float, radius_local: float, limit: int = 24
    ) -> List[Segment]:
        """Return up to `limit` closest local segments within `radius_local` (for cross-layer INT)."""
        r = max(radius_local, 1e-4)
        cand_indices = self._query_segment_indices(lx, ly, r)
        near: List[Tuple[float, Segment]] = []
        segments = self.segments
        for idx in cand_indices:
            seg = segments[idx]
            x1, y1, x2, y2 = seg
            if (
                lx < min(x1, x2) - r
                or lx > max(x1, x2) + r
                or ly < min(y1, y2) - r
                or ly > max(y1, y2) + r
            ):
                continue
            _, _, d, _ = _closest_point_on_segment(lx, ly, x1, y1, x2, y2)
            if d <= r:
                near.append((d, seg))
        if len(near) > limit:
            near.sort(key=lambda item: item[0])
            near = near[:limit]
        return [s for _, s in near]

    def find_snap_local_ex(
        self,
        lx: float,
        ly: float,
        radius_local: float,
        enable_int: bool = True,
        enable_end: bool = True,
        enable_mid: bool = True,
        enable_axis: bool = True,
        axis_only: bool = False,
        ref_pt_local: Optional[Point2D] = None,
        enable_cen: Optional[bool] = None,
        enable_per: Optional[bool] = None,
        enable_nea: Optional[bool] = None,
    ) -> Optional[Tuple[float, float, str, float, Optional[Segment], str]]:
        """Query best AutoCAD Osnap point in local page coordinates.

        Returns (snap_lx, snap_ly, kind, dist_local, segment_or_None, label).
        """
        r = max(radius_local, 1e-4)
        use_cen = (enable_end or enable_mid) if enable_cen is None else enable_cen
        use_per = enable_axis if enable_per is None else enable_per
        use_nea = enable_axis if enable_nea is None else enable_nea

        cand_indices = self._query_segment_indices(lx, ly, r)

        near_segs: List[Tuple[float, float, float, Segment]] = []
        segments = self.segments
        for idx in cand_indices:
            seg = segments[idx]
            x1, y1, x2, y2 = seg
            if (
                lx < min(x1, x2) - r
                or lx > max(x1, x2) + r
                or ly < min(y1, y2) - r
                or ly > max(y1, y2) + r
            ):
                continue
            cx, cy, d, _ = _closest_point_on_segment(lx, ly, x1, y1, x2, y2)
            if d <= r:
                near_segs.append((d, cx, cy, seg))

        near_segs.sort(key=lambda item: item[0])
        local_circs = self._query_circles(lx, ly, r)

        # Nearby continuous construction grid axes
        local_grids: List[GridAxis2D] = []
        for g in self.grid_axes:
            orient, coord, smin, smax, glbl = g
            if orient == "V":
                if abs(lx - coord) <= r and (smin - r <= ly <= smax + r):
                    local_grids.append(g)
            else:
                if abs(ly - coord) <= r and (smin - r <= lx <= smax + r):
                    local_grids.append(g)

        # Axis-only mode (for Axis-to-Axis Align tool): prefer detected grid axes & long lines
        if axis_only:
            best_axis = None
            best_score = float("inf")
            for orient, coord, smin, smax, glbl in local_grids:
                if orient == "V":
                    py = max(smin, min(smax, ly))
                    d = abs(lx - coord)
                    seg = (coord, smin, coord, smax)
                    pt_ax = (coord, py)
                else:
                    px = max(smin, min(smax, lx))
                    d = abs(ly - coord)
                    seg = (smin, coord, smax, coord)
                    pt_ax = (px, coord)
                score = d - (r * 0.30)
                if score < best_score:
                    best_score = score
                    best_axis = (pt_ax[0], pt_ax[1], "AXIS", d, seg, glbl)

            for d, cx, cy, seg in near_segs[:36]:
                seg_len = math.hypot(seg[2] - seg[0], seg[3] - seg[1])
                bonus = min(seg_len / 200.0, 1.0) * (r * 0.25)
                score = d - bonus
                if score < best_score:
                    best_score = score
                    best_axis = (cx, cy, "AXIS", d, seg, "")
            return best_axis

        if not near_segs and not local_circs and not local_grids and not self._pt_grid:
            return None

        best_int = None
        best_end = None
        best_qua = None
        best_cen = None
        best_mid = None
        best_per = None
        best_grid = None
        best_nea = None

        # 1. Intersections: seg×seg (top 60), seg×circle, grid×grid, grid×seg
        if enable_int:
            top = near_segs[:60]
            n_top = len(top)
            for i in range(n_top):
                s1 = top[i][3]
                for j in range(i + 1, n_top):
                    s2 = top[j][3]
                    pt = _seg_intersect(s1[0], s1[1], s1[2], s1[3], s2[0], s2[1], s2[2], s2[3])
                    if pt is not None:
                        d = math.hypot(pt[0] - lx, pt[1] - ly)
                        if d <= r and (best_int is None or d < best_int[3]):
                            best_int = (pt[0], pt[1], "INT", d, s1, "")

            for ccx, ccy, cr in local_circs:
                for _, _, _, s1 in top:
                    for pt in _line_circle_intersections(s1[0], s1[1], s1[2], s1[3], ccx, ccy, cr):
                        d = math.hypot(pt[0] - lx, pt[1] - ly)
                        if d <= r and (best_int is None or d < best_int[3]):
                            best_int = (pt[0], pt[1], "INT", d, s1, "")

            if local_grids:
                v_g = [g for g in local_grids if g[0] == "V"]
                h_g = [g for g in local_grids if g[0] == "H"]
                for _, vx, vs0, vs1, vlbl in v_g:
                    for _, hy, _, _, hlbl in h_g:
                        d = math.hypot(vx - lx, hy - ly)
                        if d <= r and (best_int is None or d < best_int[3]):
                            best_int = (vx, hy, "INT", d, (vx, vs0, vx, vs1), f"{vlbl}×{hlbl}")
                for orient, coord, smin, smax, glbl in local_grids:
                    gseg = (coord, smin, coord, smax) if orient == "V" else (smin, coord, smax, coord)
                    for _, _, _, s1 in top:
                        pt = _seg_intersect(gseg[0], gseg[1], gseg[2], gseg[3], s1[0], s1[1], s1[2], s1[3])
                        if pt is not None:
                            d = math.hypot(pt[0] - lx, pt[1] - ly)
                            if d <= r and (best_int is None or d < best_int[3]):
                                best_int = (pt[0], pt[1], "INT", d, gseg, glbl)

        # 2. Endpoints, Midpoints & Nearest on segment (top 96)
        nea_max_r = r * 0.72
        for d_line, cx, cy, seg in near_segs[:96]:
            x1, y1, x2, y2 = seg
            if enable_end:
                d1 = math.hypot(x1 - lx, y1 - ly)
                if d1 <= r and (best_end is None or d1 < best_end[3]):
                    best_end = (x1, y1, "END", d1, seg, "")
                d2 = math.hypot(x2 - lx, y2 - ly)
                if d2 <= r and (best_end is None or d2 < best_end[3]):
                    best_end = (x2, y2, "END", d2, seg, "")
            if enable_mid and (x2 - x1) * (x2 - x1) + (y2 - y1) * (y2 - y1) >= 4.0:
                mx, my = (x1 + x2) * 0.5, (y1 + y2) * 0.5
                dm = math.hypot(mx - lx, my - ly)
                if dm <= r and (best_mid is None or dm < best_mid[3]):
                    best_mid = (mx, my, "MID", dm, seg, "")
            if use_nea and best_nea is None and d_line <= nea_max_r:
                best_nea = (cx, cy, "NEA", d_line, seg, "")

        # Extra Bezier anchor endpoints
        if enable_end and self._pt_grid:
            inv = 1.0 / self.CELL_SIZE
            for gx in range(int(math.floor((lx - r) * inv)), int(math.floor((lx + r) * inv)) + 1):
                for gy in range(int(math.floor((ly - r) * inv)), int(math.floor((ly + r) * inv)) + 1):
                    pts = self._pt_grid.get((gx, gy))
                    if pts:
                        for px, py in pts:
                            dp = math.hypot(px - lx, py - ly)
                            if dp <= r and (best_end is None or dp < best_end[3]):
                                best_end = (px, py, "END", dp, None, "")

        # 3. Circle Quadrants (QUA) & Centers (CEN)
        if local_circs and use_cen:
            for ccx, ccy, cr in local_circs:
                dc = math.hypot(ccx - lx, ccy - ly)
                if dc <= r and (best_cen is None or dc < best_cen[3]):
                    best_cen = (ccx, ccy, "CEN", dc, None, "")
                for qx, qy in ((ccx + cr, ccy), (ccx - cr, ccy), (ccx, ccy + cr), (ccx, ccy - cr)):
                    dq = math.hypot(qx - lx, qy - ly)
                    if dq <= r and (best_qua is None or dq < best_qua[3]):
                        best_qua = (qx, qy, "QUA", dq, None, "")

        # 4. Perpendicular from reference point (e.g. Dim/Calib Point 1 -> Point 2)
        if ref_pt_local is not None and use_per:
            rx, ry = ref_pt_local
            for _, _, _, seg in near_segs[:64]:
                qx, qy, _, t_raw = _closest_point_on_segment(rx, ry, seg[0], seg[1], seg[2], seg[3])
                if 0.0 <= t_raw <= 1.0:
                    d_cur = math.hypot(qx - lx, qy - ly)
                    if d_cur <= r and math.hypot(qx - rx, qy - ry) > 1.0:
                        if best_per is None or d_cur < best_per[3]:
                            best_per = (qx, qy, "PER", d_cur, seg, "")

            for orient, coord, smin, smax, glbl in local_grids:
                if orient == "V":
                    qpt = (coord, ry)
                    in_span = smin - r <= ry <= smax + r
                    gseg = (coord, smin, coord, smax)
                else:
                    qpt = (rx, coord)
                    in_span = smin - r <= rx <= smax + r
                    gseg = (smin, coord, smax, coord)
                if in_span:
                    d_cur = math.hypot(qpt[0] - lx, qpt[1] - ly)
                    if d_cur <= r and math.hypot(qpt[0] - rx, qpt[1] - ry) > 1.0:
                        if best_per is None or d_cur < best_per[3]:
                            best_per = (qpt[0], qpt[1], "PER", d_cur, gseg, glbl)

        # 5. Continuous Construction Grid Axis lock (works even inside dash gaps!)
        if enable_axis and local_grids:
            for orient, coord, smin, smax, glbl in local_grids:
                if orient == "V":
                    py = max(smin, min(smax, ly))
                    d = math.hypot(coord - lx, py - ly)
                    gseg = (coord, smin, coord, smax)
                    pt_g = (coord, py)
                else:
                    px = max(smin, min(smax, lx))
                    d = math.hypot(px - lx, coord - ly)
                    gseg = (smin, coord, smax, coord)
                    pt_g = (px, coord)
                if d <= r * 0.90 and (best_grid is None or d < best_grid[3]):
                    best_grid = (pt_g[0], pt_g[1], "GRID", d, gseg, glbl)

        # Distance-weighted CAD priority: close END/INT directly under cursor always wins,
        # while INT > END > QUA/CEN > MID > PER > GRID > NEA on ties.
        bonuses = {
            "INT": r * 0.28,
            "END": r * 0.22,
            "QUA": r * 0.17,
            "CEN": r * 0.16,
            "MID": r * 0.12,
            "PER": r * 0.10,
            "GRID": r * 0.08,
            "NEA": 0.0,
        }
        best_cand = None
        best_score = float("inf")
        for cand in (best_int, best_end, best_qua, best_cen, best_mid, best_per, best_grid, best_nea):
            if cand is None:
                continue
            score = cand[3] - bonuses.get(cand[2], 0.0)
            if score < best_score:
                best_score = score
                best_cand = cand
        return best_cand


def classify_segment_orientation(
    p1: Tuple[float, float], p2: Tuple[float, float], tol_deg: float = 5.0
) -> str:
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    if math.hypot(dx, dy) < 1e-6:
        return "ANG"
    angle = abs(math.degrees(math.atan2(dy, dx))) % 180.0
    if angle <= tol_deg or abs(angle - 180.0) <= tol_deg:
        return "H"
    if abs(angle - 90.0) <= tol_deg:
        return "V"
    return "ANG"


def find_snap_across_layers(
    sheet_x: float,
    sheet_y: float,
    radius_sheet_pt: float,
    layers: Iterable[LayerModel],
    vector_indices: Dict[Tuple[str, int], PageVectorIndex],
    ref_drawing_scale: float,
    enable_int: bool = True,
    enable_end: bool = True,
    enable_mid: bool = True,
    enable_axis: bool = True,
    axis_only: bool = False,
    preferred_layer_id: Optional[str] = None,
    ref_pt_sheet: Optional[Tuple[float, float]] = None,
    enable_cen: Optional[bool] = None,
    enable_per: Optional[bool] = None,
    enable_nea: Optional[bool] = None,
) -> Optional[SnapResult]:
    """Find the closest / highest-priority vector snap across the given layers (including cross-layer INT)."""
    bonuses = {
        "INT": radius_sheet_pt * 0.28,
        "END": radius_sheet_pt * 0.22,
        "QUA": radius_sheet_pt * 0.17,
        "CEN": radius_sheet_pt * 0.16,
        "MID": radius_sheet_pt * 0.12,
        "PER": radius_sheet_pt * 0.10,
        "GRID": radius_sheet_pt * 0.08,
        "AXIS": radius_sheet_pt * 0.06,
        "NEA": 0.0,
    }
    pref_bonus = radius_sheet_pt * 0.08
    best: Optional[SnapResult] = None
    best_score = float("inf")
    active_layers: List[Tuple[LayerModel, PageVectorIndex, float]] = []

    for layer in layers:
        if not layer.visible:
            continue
        vidx = vector_indices.get((layer.file_path, layer.page_num))
        if vidx is None:
            continue
        eff_s = max(1e-6, layer.effective_scale(ref_drawing_scale))
        active_layers.append((layer, vidx, eff_s))
        lx, ly = layer.sheet_to_local(sheet_x, sheet_y, ref_drawing_scale)
        ref_local = (
            layer.sheet_to_local(ref_pt_sheet[0], ref_pt_sheet[1], ref_drawing_scale)
            if ref_pt_sheet is not None
            else None
        )
        res = vidx.find_snap_local_ex(
            lx,
            ly,
            radius_local=radius_sheet_pt / eff_s,
            enable_int=enable_int,
            enable_end=enable_end,
            enable_mid=enable_mid,
            enable_axis=enable_axis,
            axis_only=axis_only,
            ref_pt_local=ref_local,
            enable_cen=enable_cen,
            enable_per=enable_per,
            enable_nea=enable_nea,
        )
        if res is None:
            continue
        slx, sly, kind, d_local, seg, label = res
        if layer.has_clip() and not layer.point_in_clip_local(slx, sly, margin=1.0):
            continue
        sx, sy = layer.local_to_sheet(slx, sly, ref_drawing_scale)
        d_sheet = math.hypot(sx - sheet_x, sy - sheet_y)

        axis_seg_sheet = None
        orient = ""
        if seg is not None:
            p1s = layer.local_to_sheet(seg[0], seg[1], ref_drawing_scale)
            p2s = layer.local_to_sheet(seg[2], seg[3], ref_drawing_scale)
            axis_seg_sheet = (p1s, p2s)
            orient = classify_segment_orientation(p1s, p2s)

        score = d_sheet - bonuses.get(kind, 0.0)
        if preferred_layer_id is not None and layer.id == preferred_layer_id:
            score -= pref_bonus
        if score < best_score:
            best_score = score
            best = SnapResult(
                sheet_x=sx,
                sheet_y=sy,
                local_x=slx,
                local_y=sly,
                kind=kind,
                layer_id=layer.id,
                distance_pt=d_sheet,
                axis_segment_sheet=axis_seg_sheet,
                axis_orientation=orient,
                label=label,
            )

    # Cross-layer segment × segment intersection (e.g. Arch wall × Struct grid across overlaid PDFs)
    if enable_int and not axis_only and len(active_layers) >= 2:
        layer_sheet_segs: List[Tuple[LayerModel, List[Segment]]] = []
        for layer, vidx, eff_s in active_layers:
            lx, ly = layer.sheet_to_local(sheet_x, sheet_y, ref_drawing_scale)
            local_segs = vidx.query_near_segments_local(lx, ly, radius_sheet_pt / eff_s, limit=24)
            if not local_segs:
                continue
            s_segs: List[Segment] = []
            for seg in local_segs:
                p1s = layer.local_to_sheet(seg[0], seg[1], ref_drawing_scale)
                p2s = layer.local_to_sheet(seg[2], seg[3], ref_drawing_scale)
                s_segs.append((p1s[0], p1s[1], p2s[0], p2s[1]))
            layer_sheet_segs.append((layer, s_segs))

        n_ls = len(layer_sheet_segs)
        if n_ls >= 2:
            int_bonus = bonuses["INT"]
            for i in range(n_ls):
                layer_a, segs_a = layer_sheet_segs[i]
                for j in range(i + 1, n_ls):
                    layer_b, segs_b = layer_sheet_segs[j]
                    for sa in segs_a:
                        for sb in segs_b:
                            pt = _seg_intersect(sa[0], sa[1], sa[2], sa[3], sb[0], sb[1], sb[2], sb[3])
                            if pt is None:
                                continue
                            d_sheet = math.hypot(pt[0] - sheet_x, pt[1] - sheet_y)
                            if d_sheet > radius_sheet_pt:
                                continue
                            la_x, la_y = layer_a.sheet_to_local(pt[0], pt[1], ref_drawing_scale)
                            if layer_a.has_clip() and not layer_a.point_in_clip_local(la_x, la_y, margin=1.0):
                                continue
                            lb_x, lb_y = layer_b.sheet_to_local(pt[0], pt[1], ref_drawing_scale)
                            if layer_b.has_clip() and not layer_b.point_in_clip_local(lb_x, lb_y, margin=1.0):
                                continue
                            score = d_sheet - int_bonus
                            if preferred_layer_id in (layer_a.id, layer_b.id):
                                score -= pref_bonus
                            if score < best_score:
                                best_score = score
                                anchor_layer = layer_a if preferred_layer_id != layer_b.id else layer_b
                                alx, aly = (la_x, la_y) if anchor_layer.id == layer_a.id else (lb_x, lb_y)
                                best = SnapResult(
                                    sheet_x=pt[0],
                                    sheet_y=pt[1],
                                    local_x=alx,
                                    local_y=aly,
                                    kind="INT",
                                    layer_id=anchor_layer.id,
                                    distance_pt=d_sheet,
                                    axis_segment_sheet=((sa[0], sa[1]), (sa[2], sa[3])),
                                    axis_orientation=classify_segment_orientation((sa[0], sa[1]), (sa[2], sa[3])),
                                    label="X-INT",
                                )
    return best
