from __future__ import annotations

from collections import defaultdict
import math
from typing import Dict, Iterable, List, Optional, Set, Tuple

import pymupdf as fitz  # PyMuPDF

from .models import LayerModel, SnapResult

Segment = Tuple[float, float, float, float]


def _seg_intersect(
    x1: float, y1: float, x2: float, y2: float,
    x3: float, y3: float, x4: float, y4: float,
    eps: float = 1e-6,
) -> Optional[Tuple[float, float]]:
    """Compute intersection of two line segments (including touching endpoints)."""
    dx1 = x2 - x1
    dy1 = y2 - y1
    dx2 = x4 - x3
    dy2 = y4 - y3
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) < eps:
        return None
    t = ((x3 - x1) * dy2 - (y3 - y1) * dx2) / denom
    u = ((x3 - x1) * dy1 - (y3 - y1) * dx1) / denom
    if -1e-4 <= t <= 1.0 + 1e-4 and -1e-4 <= u <= 1.0 + 1e-4:
        return (x1 + t * dx1, y1 + t * dy1)
    return None


def _closest_point_on_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> Tuple[float, float, float]:
    """Return (cx, cy, dist) of closest point on segment to (px, py)."""
    dx = x2 - x1
    dy = y2 - y1
    len2 = dx * dx + dy * dy
    if len2 < 1e-12:
        return (x1, y1, math.hypot(px - x1, py - y1))
    t = ((px - x1) * dx + (py - y1) * dy) / len2
    t = max(0.0, min(1.0, t))
    cx = x1 + t * dx
    cy = y1 + t * dy
    return (cx, cy, math.hypot(px - cx, py - cy))


class PageVectorIndex:
    """
    Fast spatial-hashed vector geometry index for a single PDF page (in local PDF points).
    Supports CAD OSNAP: Intersection (INT), Endpoint (END), Midpoint (MID), and Axis/Line (AXIS/NEA).
    """

    CELL_SIZE: float = 28.0  # PDF points (~10mm on paper)
    MAX_SEGMENTS: int = 80000

    def __init__(self, segments: List[Segment]):
        self.segments: List[Segment] = segments
        self.grid: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        self._build_grid()

    def _build_grid(self) -> None:
        cs = self.CELL_SIZE
        for idx, (x1, y1, x2, y2) in enumerate(self.segments):
            min_cx = int(math.floor(min(x1, x2) / cs))
            max_cx = int(math.floor(max(x1, x2) / cs))
            min_cy = int(math.floor(min(y1, y2) / cs))
            max_cy = int(math.floor(max(y1, y2) / cs))
            # Avoid blowing up huge diagonal bounding boxes on long lines: traverse along segment if wide
            if (max_cx - min_cx + 1) * (max_cy - min_cy + 1) <= 16:
                for cx in range(min_cx, max_cx + 1):
                    for cy in range(min_cy, max_cy + 1):
                        self.grid[(cx, cy)].append(idx)
            else:
                steps = max(abs(max_cx - min_cx), abs(max_cy - min_cy), 1) * 2
                steps = min(steps, 400)
                seen: Set[Tuple[int, int]] = set()
                for k in range(steps + 1):
                    t = k / steps
                    px = x1 + t * (x2 - x1)
                    py = y1 + t * (y2 - y1)
                    cell = (int(math.floor(px / cs)), int(math.floor(py / cs)))
                    if cell not in seen:
                        seen.add(cell)
                        self.grid[cell].append(idx)

    @classmethod
    def from_pdf_page(cls, page: fitz.Page) -> "PageVectorIndex":
        """
        Extract vector line segments directly from a PDF page via PyMuPDF,
        AND always inject the 4 exact paper sheet boundary edges & corners so
        even scanned/raster PDFs can be snapped at all 4 sheet corners and edges!
        """
        segments: List[Segment] = []

        # Always include the 4 exact visual sheet border edges (gives END/INT/MID/AXIS snap at all 4 corners!)
        rect = page.rect
        x0_off = float(rect.x0)
        y0_off = float(rect.y0)
        w = float(rect.width)
        h = float(rect.height)
        if w > 1.0 and h > 1.0:
            segments.extend([
                (0.0, 0.0, w, 0.0),
                (w, 0.0, w, h),
                (w, h, 0.0, h),
                (0.0, h, 0.0, 0.0),
            ])

        try:
            drawings = page.get_drawings()
        except Exception:
            return cls(segments)

        for path in drawings:
            items = path.get("items", [])
            for item in items:
                if len(segments) >= cls.MAX_SEGMENTS:
                    break
                op = item[0]
                if op == "l":
                    p1, p2 = item[1], item[2]
                    if math.hypot(p2.x - p1.x, p2.y - p1.y) > 0.25:
                        segments.append((
                            float(p1.x) - x0_off,
                            float(p1.y) - y0_off,
                            float(p2.x) - x0_off,
                            float(p2.y) - y0_off,
                        ))
                elif op == "re":
                    r = item[1]
                    if r.width > 0.25 and r.height > 0.25:
                        rx0 = float(r.x0) - x0_off
                        ry0 = float(r.y0) - y0_off
                        rx1 = float(r.x1) - x0_off
                        ry1 = float(r.y1) - y0_off
                        segments.append((rx0, ry0, rx1, ry0))
                        segments.append((rx1, ry0, rx1, ry1))
                        segments.append((rx1, ry1, rx0, ry1))
                        segments.append((rx0, ry1, rx0, ry0))
                elif op == "qu":
                    q = item[1]
                    pts = [q.ul, q.ur, q.lr, q.ll]
                    for i in range(4):
                        p1, p2 = pts[i], pts[(i + 1) % 4]
                        if math.hypot(p2.x - p1.x, p2.y - p1.y) > 0.25:
                            segments.append((
                                float(p1.x) - x0_off,
                                float(p1.y) - y0_off,
                                float(p2.x) - x0_off,
                                float(p2.y) - y0_off,
                            ))
                elif op == "c":
                    # Add chord for curve endpoints so corners/arcs remain snappable
                    p1, p4 = item[1], item[4]
                    if math.hypot(p4.x - p1.x, p4.y - p1.y) > 0.5:
                        segments.append((
                            float(p1.x) - x0_off,
                            float(p1.y) - y0_off,
                            float(p4.x) - x0_off,
                            float(p4.y) - y0_off,
                        ))
            if len(segments) >= cls.MAX_SEGMENTS:
                break

        return cls(segments)

    def _query_segment_indices(self, x: float, y: float, radius: float) -> List[int]:
        cs = self.CELL_SIZE
        min_cx = int(math.floor((x - radius) / cs))
        max_cx = int(math.floor((x + radius) / cs))
        min_cy = int(math.floor((y - radius) / cs))
        max_cy = int(math.floor((y + radius) / cs))
        seen: Set[int] = set()
        result: List[int] = []
        for cx in range(min_cx, max_cx + 1):
            for cy in range(min_cy, max_cy + 1):
                bucket = self.grid.get((cx, cy))
                if bucket:
                    for idx in bucket:
                        if idx not in seen:
                            seen.add(idx)
                            result.append(idx)
        return result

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
    ) -> Optional[Tuple[float, float, str, float, Optional[Segment]]]:
        """
        Query best snap point in local page coordinates.
        Returns (snap_lx, snap_ly, kind, dist_local, segment_or_None).
        """
        if not self.segments:
            return None

        cand_indices = self._query_segment_indices(lx, ly, radius_local)
        if not cand_indices:
            return None

        # Filter to segments actually within radius_local
        near_segs: List[Tuple[float, float, float, Segment]] = []
        for idx in cand_indices:
            seg = self.segments[idx]
            cx, cy, d = _closest_point_on_segment(lx, ly, seg[0], seg[1], seg[2], seg[3])
            if d <= radius_local:
                near_segs.append((d, cx, cy, seg))

        if not near_segs:
            return None

        near_segs.sort(key=lambda item: item[0])

        # Axis-only mode (for Axis-to-Axis Align tool): prefer longest nearby line segment
        if axis_only:
            best_axis = None
            best_score = float("inf")
            for d, cx, cy, seg in near_segs[:30]:
                seg_len = math.hypot(seg[2] - seg[0], seg[3] - seg[1])
                # Prefer longer grid/axis lines slightly when distances are close
                bonus = min(seg_len / 200.0, 1.0) * (radius_local * 0.25)
                score = d - bonus
                if score < best_score:
                    best_score = score
                    best_axis = (cx, cy, "AXIS", d, seg)
            return best_axis

        best_int = None
        best_end = None
        best_mid = None
        best_nea = None

        # 1. Intersections among top 40 closest segments (fast O(k^2) with small k)
        if enable_int and len(near_segs) >= 2:
            top = near_segs[:40]
            for i in range(len(top)):
                s1 = top[i][3]
                for j in range(i + 1, len(top)):
                    s2 = top[j][3]
                    pt = _seg_intersect(s1[0], s1[1], s1[2], s1[3], s2[0], s2[1], s2[2], s2[3])
                    if pt is not None:
                        d = math.hypot(pt[0] - lx, pt[1] - ly)
                        if d <= radius_local:
                            if best_int is None or d < best_int[3]:
                                best_int = (pt[0], pt[1], "INT", d, s1)

        # 2. Endpoints, Midpoints & Nearest on segment
        for d_line, cx, cy, seg in near_segs[:60]:
            x1, y1, x2, y2 = seg
            if enable_end:
                d1 = math.hypot(x1 - lx, y1 - ly)
                if d1 <= radius_local and (best_end is None or d1 < best_end[3]):
                    best_end = (x1, y1, "END", d1, seg)
                d2 = math.hypot(x2 - lx, y2 - ly)
                if d2 <= radius_local and (best_end is None or d2 < best_end[3]):
                    best_end = (x2, y2, "END", d2, seg)
            if enable_mid:
                mx, my = (x1 + x2) * 0.5, (y1 + y2) * 0.5
                dm = math.hypot(mx - lx, my - ly)
                if dm <= radius_local and (best_mid is None or dm < best_mid[3]):
                    best_mid = (mx, my, "MID", dm, seg)
            if enable_axis and best_nea is None:
                best_nea = (cx, cy, "NEA", d_line, seg)

        # Distance-weighted priority so a close END/MID under the cursor is not hijacked
        # by a distant INT near the edge of the snap aperture, while INT still wins on ties.
        bonuses = {
            "INT": radius_local * 0.28,
            "END": radius_local * 0.22,
            "MID": radius_local * 0.10,
            "NEA": 0.0,
        }
        best_cand = None
        best_score = float("inf")
        for cand in (best_int, best_end, best_mid, best_nea):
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
) -> Optional[SnapResult]:
    """Find the closest / highest-priority vector snap across the given layers."""
    bonuses = {
        "INT": radius_sheet_pt * 0.28,
        "END": radius_sheet_pt * 0.22,
        "MID": radius_sheet_pt * 0.10,
        "AXIS": radius_sheet_pt * 0.06,
        "NEA": 0.0,
    }
    pref_bonus = radius_sheet_pt * 0.08
    best: Optional[SnapResult] = None
    best_score = float("inf")

    for layer in layers:
        if not layer.visible:
            continue
        vidx = vector_indices.get((layer.file_path, layer.page_num))
        if vidx is None:
            continue
        eff_s = max(1e-6, layer.effective_scale(ref_drawing_scale))
        lx, ly = layer.sheet_to_local(sheet_x, sheet_y, ref_drawing_scale)
        res = vidx.find_snap_local(
            lx,
            ly,
            radius_local=radius_sheet_pt / eff_s,
            enable_int=enable_int,
            enable_end=enable_end,
            enable_mid=enable_mid,
            enable_axis=enable_axis,
            axis_only=axis_only,
        )
        if res is None:
            continue
        slx, sly, kind, d_local, seg = res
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
            )
    return best
