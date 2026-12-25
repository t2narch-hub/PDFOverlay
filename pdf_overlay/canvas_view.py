from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple
import uuid

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QWheelEvent,
    qRgb,
)
from PySide6.QtWidgets import QApplication, QWidget

from .models import DimensionItem, LayerModel, MM_PER_PT, PT_PER_MM, SnapResult, TextNoteItem, hex_to_rgb_tuple
from .pdf_engine import PDFDocumentManager, recolor_rgb_on_white
from .vector_snap import find_snap_across_layers


def _apply_ortho(p1: Tuple[float, float], p2: Tuple[float, float]) -> Tuple[float, float]:
    """Project p2 relative to p1 orthogonally onto the nearest 45-degree axis (0, 45, 90, ...)."""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    if math.hypot(dx, dy) < 1e-6:
        return p2
    ang = math.atan2(dy, dx)
    snapped_ang = round(ang / (math.pi / 4.0)) * (math.pi / 4.0)
    ux = math.cos(snapped_ang)
    uy = math.sin(snapped_ang)
    # Orthogonal projection preserves exact X (for 0°/180°) and exact Y (for ±90°) of snapped p2!
    proj = dx * ux + dy * uy
    return (p1[0] + proj * ux, p1[1] + proj * uy)


def _apply_ortho_hv(
    p1: Tuple[float, float], p2: Tuple[float, float]
) -> Tuple[Tuple[float, float], str]:
    """Pure AutoCAD H/V Ortho Lock: preserves snapped coordinate on the free axis."""
    if abs(p2[0] - p1[0]) >= abs(p2[1] - p1[1]):
        return (p2[0], p1[1]), "H"
    return (p1[0], p2[1]), "V"


def _point_to_seg_dist(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _point_in_polygon(px: float, py: float, pts: List[Tuple[float, float]]) -> bool:
    inside = False
    n = len(pts)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _distance_dim_geometry(dim: DimensionItem) -> Optional[Tuple[Tuple[float, float], Tuple[float, float], Tuple[float, float], Tuple[float, float]]]:
    """Return (d1, d2, (ux, uy), (nx, ny)) for a distance dimension."""
    if len(dim.points) < 2:
        return None
    p1, p2 = dim.points[0], dim.points[1]
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    length = math.hypot(dx, dy)
    if length < 1e-5:
        return None
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    d1 = (p1[0] + nx * dim.offset_pt, p1[1] + ny * dim.offset_pt)
    d2 = (p2[0] + nx * dim.offset_pt, p2[1] + ny * dim.offset_pt)
    return (d1, d2, (ux, uy), (nx, ny))


class OverlayCanvasView(QWidget):
    """
    Interactive architectural PDF overlay canvas:
    - Smooth cursor-centered zoom & pan
    - Live Multiply / Darken compositing
    - Vector OSNAP (INT, END, MID, AXIS)
    - Fast Align tools (1-Pt, Axis X, Axis Y, 2-Pt Scale+Rotate, Move Layer)
    - PDF-XChange-style Measurement tools (Distance, Perimeter, Area, Calibrate)
      with selectable scale, crisp 1pt+ text & line width, drag-to-move, vertex handles, and Delete key
    """

    status_message = Signal(str)
    layer_transformed = Signal(str, dict)  # (layer_id, old_transform_snapshot)
    layer_live_moved = Signal(str)
    dimensions_changed = Signal()
    dim_added = Signal(dict)  # dim_dict
    dim_edited = Signal(str, dict, dict)  # (dim_id, before_dict, after_dict)
    dim_deleted = Signal(dict)  # dim_dict
    dim_selection_changed = Signal(object)  # DimensionItem or None
    text_place_requested = Signal(float, float)  # (sheet_x, sheet_y)
    text_edit_requested = Signal(str)  # note_id
    calibration_picked = Signal(float, float, float, float)  # (p1_sx, p1_sy, p2_sx, p2_sy) in sheet pt
    tool_reset_requested = Signal()
    layer_clip_committed = Signal(str, dict, dict)  # (layer_id, old_clip_snap, new_clip_snap)
    clip_layer_selected = Signal(str)  # layer_id

    def __init__(self, doc_manager: PDFDocumentManager, parent=None) -> None:
        super().__init__(parent)
        self.doc_manager = doc_manager
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.layers: List[LayerModel] = []
        self.dimensions: List[DimensionItem] = []
        self.text_notes: List[TextNoteItem] = []
        self.active_layer_id: Optional[str] = None
        self.selected_dim_id: Optional[str] = None
        self.selected_note_id: Optional[str] = None
        self.selected_clip_layer_id: Optional[str] = None

        # Rendering settings
        self.preview_dpi: int = 200
        self.blend_mode: str = "multiply"
        self.enhance_thin_lines: bool = True

        self._layer_images: Dict[str, Tuple[QImage, np.ndarray, int, str, int]] = {}

        # Viewport camera (sheet pt -> screen px: screen = sheet * zoom + pan)
        self.zoom: float = 1.0
        self.pan_x: float = 40.0
        self.pan_y: float = 40.0

        # Active tool state
        self.tool: str = "pan"
        self.align_2pt_scale: bool = False
        self.align_2pt_rotate: bool = True

        # OSNAP flags
        self.osnap_enabled: bool = True
        self.snap_int: bool = True
        self.snap_end: bool = True
        self.snap_mid: bool = True
        self.snap_cen: bool = True
        self.snap_per: bool = True
        self.snap_axis: bool = True
        self.snap_nea: bool = True

        # Default Dimension styling (sharp CAD defaults, supports down to 1pt!)
        self.dim_color: str = "#d90429"
        self.dim_unit: str = "mm"
        self.dim_precision: int = 0
        self.dim_tick_style: str = "tick"  # "tick" or "arrow"
        self.dim_font_size: float = 4.0
        self.dim_line_width: float = 0.5
        self.dim_scale_denom: Optional[float] = None  # None = Auto (Ref sheet scale)

        # Interaction tracking
        self._panning: bool = False
        self._dragging_layer: bool = False
        self._drag_layer_old_snap: Optional[dict] = None
        self._drag_start_screen: QPointF = QPointF()
        self._drag_start_dx_mm: float = 0.0
        self._drag_start_dy_mm: float = 0.0

        # Measurement drag/edit tracking (whole-dim free move is locked):
        # _dim_drag_mode: "", "offset", "vertex"
        self._dim_drag_mode: str = ""
        self._dim_drag_vertex_idx: int = -1
        self._dim_drag_start_sheet: Tuple[float, float] = (0.0, 0.0)
        self._dim_drag_start_screen: QPointF = QPointF()
        self._dim_drag_started: bool = False
        self._dim_drag_before_state: Optional[Dict[str, Any]] = None
        self._dim_drag_orig_points: List[Tuple[float, float]] = []
        self._dragging_note: bool = False
        self._note_drag_orig_xy: Tuple[float, float] = (0.0, 0.0)

        # XCLIP (Layer Crop) interaction tracking
        self._crop_rect_start_sheet: Optional[Tuple[float, float]] = None
        self._crop_rect_cur_sheet: Optional[Tuple[float, float]] = None
        self._crop_poly_pts: List[Tuple[float, float]] = []
        self._dragging_clip_layer_id: Optional[str] = None
        self._dragging_clip_vertex_idx: int = -1
        self._dragging_clip_orig_snap: Optional[Dict[str, Any]] = None

        self._cursor_sheet: Tuple[float, float] = (0.0, 0.0)
        self._current_snap: Optional[SnapResult] = None
        self._grid_overlay: Optional[Tuple[Any, LayerModel]] = None  # (GridDetectionResult, LayerModel)
        self._calib_preview_pts: Optional[Tuple[Tuple[float, float], Tuple[float, float]]] = None

        # Multi-step tool buffers
        self._align_points: List[Tuple[float, float]] = []
        self._dim_points: List[Tuple[float, float]] = []
        self._dim_anchors: List[Optional[Dict[str, Any]]] = []
        self._dim_placing_offset: bool = False
        self._dim_preview_offset: float = 14.0

    def set_grid_overlay(self, result: Any, layer: Optional[LayerModel] = None) -> None:
        self._grid_overlay = (result, layer) if (result is not None and layer is not None) else None
        self.update()

    def set_calib_preview(
        self,
        p1: Optional[Tuple[float, float]] = None,
        p2: Optional[Tuple[float, float]] = None,
    ) -> None:
        self._calib_preview_pts = (p1, p2) if (p1 is not None and p2 is not None) else None
        self.update()

    # --- Reference sheet helpers ---

    def get_ref_layer(self) -> Optional[LayerModel]:
        if not self.layers:
            return None
        return next((l for l in self.layers if l.is_reference), self.layers[0])

    def get_ref_scale(self) -> float:
        ref = self.get_ref_layer()
        return ref.drawing_scale if ref else 100.0

    def get_sheet_size(self) -> Tuple[float, float]:
        ref = self.get_ref_layer()
        if ref is None:
            return (841.89, 595.28)
        return (ref.page_width_pt, ref.page_height_pt)

    def get_active_layer(self) -> Optional[LayerModel]:
        if not self.layers:
            return None
        for l in self.layers:
            if l.id == self.active_layer_id:
                return l
        return self.layers[-1]

    def layers_by_id(self) -> Dict[str, LayerModel]:
        return {l.id: l for l in self.layers}

    def sync_anchored_dimensions(self) -> None:
        """Keep all layer-anchored dimension vertices synced with their owning layers' transforms."""
        if not self.dimensions or not self.layers:
            return
        by_id = self.layers_by_id()
        ref_scale = self.get_ref_scale()
        for dim in self.dimensions:
            dim.sync_from_layers(by_id, ref_scale)

    def is_dim_visible(self, dim: DimensionItem, layers_map: Optional[Dict[str, LayerModel]] = None) -> bool:
        by_id = layers_map if layers_map is not None else self.layers_by_id()
        return dim.is_visible_for_layers(by_id)

    def _make_anchor_for_point(
        self, pt: Tuple[float, float], snap: Optional[SnapResult]
    ) -> Optional[Dict[str, Any]]:
        """
        Build a per-vertex layer anchor when snapped to a PDF layer.
        Unsnapped points (empty space) return None so they stay fixed on the sheet.
        """
        if snap is None:
            return None
        if math.hypot(pt[0] - snap.sheet_x, pt[1] - snap.sheet_y) < 1e-4:
            return {"layer_id": snap.layer_id, "lx": float(snap.local_x), "ly": float(snap.local_y)}
        layer = self.layers_by_id().get(snap.layer_id)
        if layer is None:
            return None
        lx, ly = layer.sheet_to_local(pt[0], pt[1], self.get_ref_scale())
        return {"layer_id": snap.layer_id, "lx": float(lx), "ly": float(ly)}

    def get_selected_dim(self) -> Optional[DimensionItem]:
        if not self.selected_dim_id:
            return None
        return next((d for d in self.dimensions if d.id == self.selected_dim_id), None)

    def get_selected_note(self) -> Optional[TextNoteItem]:
        if not self.selected_note_id:
            return None
        return next((n for n in self.text_notes if n.id == self.selected_note_id), None)

    def _set_selected_dim(self, dim_id: Optional[str]) -> None:
        changed = self.selected_dim_id != dim_id
        self.selected_dim_id = dim_id
        if dim_id is not None:
            self.selected_note_id = None
            self.selected_clip_layer_id = None
        if changed:
            self.dim_selection_changed.emit(self.get_selected_dim())
            self.update()

    def _set_selected_note(self, note_id: Optional[str]) -> None:
        self.selected_note_id = note_id
        if note_id is not None:
            self.selected_clip_layer_id = None
            if self.selected_dim_id is not None:
                self.selected_dim_id = None
                self.dim_selection_changed.emit(None)
        self.update()

    def _set_selected_clip(self, layer_id: Optional[str]) -> None:
        self.selected_clip_layer_id = layer_id
        if layer_id is not None:
            self.selected_note_id = None
            if self.selected_dim_id is not None:
                self.selected_dim_id = None
                self.dim_selection_changed.emit(None)
        self.update()

    def _compute_text_note_rect(self, note: TextNoteItem) -> QRectF:
        fs = max(1.0, float(note.font_size))
        hi = 10.0
        font = QFont(note.font_family or "Arial")
        font.setPointSizeF(fs * hi)
        font.setBold(note.bold)
        font.setItalic(note.italic)
        fm = QFontMetricsF(font)
        lines = note.text.splitlines() or [""]
        max_w = max((fm.horizontalAdvance(ln) / hi for ln in lines), default=fs * 2.0)
        line_h = fs * 1.28
        total_h = line_h * len(lines)
        pad_x = max(1.5, fs * 0.45)
        pad_y = max(1.0, fs * 0.30)
        return QRectF(note.x_pt, note.y_pt, max_w + pad_x * 2, total_h + pad_y * 2)

    def _hit_test_text_note(self, sx: float, sy: float) -> Optional[str]:
        tol = 4.0 / max(0.05, self.zoom)
        for note in reversed(self.text_notes):
            r = self._compute_text_note_rect(note).adjusted(-tol, -tol, tol, tol)
            if r.contains(sx, sy):
                return note.id
        return None

    # --- Coordinate conversions ---

    def sheet_to_screen(self, sx: float, sy: float) -> QPointF:
        return QPointF(sx * self.zoom + self.pan_x, sy * self.zoom + self.pan_y)

    def screen_to_sheet(self, pos: QPointF) -> Tuple[float, float]:
        z = max(1e-6, self.zoom)
        return ((pos.x() - self.pan_x) / z, (pos.y() - self.pan_y) / z)

    # --- Layer image cache management ---

    @staticmethod
    def _build_color_table(hex_color: str, opacity_pct: int, enhance_thin_lines: bool) -> List[int]:
        """Build 256-entry QRgb color table in ~0.05ms for zero-lag Format_Indexed8 recoloring."""
        cr, cg, cb = hex_to_rgb_tuple(hex_color)
        boost = 1.65 if enhance_thin_lines else 1.0
        op = max(0.05, min(1.0, opacity_pct / 100.0))
        dr = 1.0 - cr / 255.0
        dg = 1.0 - cg / 255.0
        db = 1.0 - cb / 255.0
        table: List[int] = []
        for i in range(256):
            ink = (1.0 - i / 255.0) * boost
            if ink > 1.0:
                ink = 1.0
            ink *= op
            r = int(round(255.0 * (1.0 - ink * dr)))
            g = int(round(255.0 * (1.0 - ink * dg)))
            b = int(round(255.0 * (1.0 - ink * db)))
            table.append(qRgb(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))))
        return table

    def _smart_preview_dpi(self, layer: LayerModel) -> int:
        """Balance crisp preview sharpness with snappy speed & low RAM on huge A0 drawings."""
        max_dim_pt = max(1.0, layer.page_width_pt, layer.page_height_pt)
        px_caps = {150: 4800, 200: 6800, 300: 9600}
        max_px = px_caps.get(self.preview_dpi, 6800)
        cap_dpi = max(100, int((max_px * 72.0) / max_dim_pt))
        return min(self.preview_dpi, cap_dpi)

    def rebuild_layer_image(self, layer: LayerModel) -> None:
        try:
            safe_dpi = self._smart_preview_dpi(layer)
            existing = self._layer_images.get(layer.id)

            if not layer.keep_original_color:
                # Instant <0.2ms palette swap if grayscale Format_Indexed8 buffer for same file/page/DPI exists!
                if (
                    existing is not None
                    and len(existing) >= 5
                    and existing[2] == safe_dpi
                    and existing[3] == layer.file_path
                    and existing[4] == layer.page_num
                    and existing[0].format() == QImage.Format.Format_Indexed8
                ):
                    existing[0].setColorTable(
                        self._build_color_table(layer.color, layer.opacity, self.enhance_thin_lines)
                    )
                    if (layer.file_path, layer.page_num) not in self.doc_manager.vector_indices:
                        self.doc_manager.get_vector_index(layer.file_path, layer.page_num)
                    return

                gray = self.doc_manager.render_page_gray_array(
                    layer.file_path, layer.page_num, dpi=safe_dpi, use_cache=True
                )
                gray = np.ascontiguousarray(gray)
                h, w = gray.shape
                qimg = QImage(gray.data, w, h, w, QImage.Format.Format_Indexed8)
                qimg.setColorTable(
                    self._build_color_table(layer.color, layer.opacity, self.enhance_thin_lines)
                )
                self._layer_images[layer.id] = (qimg, gray, safe_dpi, layer.file_path, layer.page_num)
            else:
                rgb = self.doc_manager.render_page_rgb_array(
                    layer.file_path, layer.page_num, dpi=safe_dpi, use_cache=True
                )
                recolored = recolor_rgb_on_white(
                    rgb,
                    hex_color=layer.color,
                    opacity_pct=layer.opacity,
                    enhance_thin_lines=self.enhance_thin_lines,
                    keep_original_color=True,
                )
                recolored = np.ascontiguousarray(recolored)
                h, w, _ = recolored.shape
                qimg = QImage(recolored.data, w, h, w * 3, QImage.Format.Format_RGB888)
                self._layer_images[layer.id] = (qimg, recolored, safe_dpi, layer.file_path, layer.page_num)

            self.doc_manager.get_vector_index(layer.file_path, layer.page_num)
        except Exception as exc:
            self.status_message.emit(f"Preview render error ({layer.layer_name}): {exc}")

    def update_thin_lines_fast(self) -> None:
        """Instant (<1ms) Thin Lines toggle using Format_Indexed8 palette update."""
        for layer in self.layers:
            if not layer.visible:
                continue
            self.rebuild_layer_image(layer)
        self.update()

    def rebuild_all_layer_images(self, visible_only: bool = True) -> None:
        self._layer_images.clear()
        for layer in self.layers:
            if visible_only and not layer.visible:
                continue
            self.rebuild_layer_image(layer)
        self.update()

    def remove_layer_image(self, layer_id: str) -> None:
        self._layer_images.pop(layer_id, None)
        if self.selected_clip_layer_id == layer_id:
            self.selected_clip_layer_id = None
        self.update()

    # --- Camera controls ---

    def fit_to_sheet(self) -> None:
        sw, sh = self.get_sheet_size()
        vw = max(100, self.width())
        vh = max(100, self.height())
        margin = 48.0
        self.zoom = min((vw - margin) / max(1.0, sw), (vh - margin) / max(1.0, sh))
        self.pan_x = (vw - sw * self.zoom) * 0.5
        self.pan_y = (vh - sh * self.zoom) * 0.5
        self.update()

    def reset_zoom_100(self) -> None:
        sw, sh = self.get_sheet_size()
        self.zoom = 1.0
        self.pan_x = (self.width() - sw) * 0.5
        self.pan_y = (self.height() - sh) * 0.5
        self.update()

    # --- Tool management ---

    def set_tool(self, tool_name: str) -> None:
        self.tool = tool_name
        self._align_points.clear()
        self._dim_points.clear()
        self._dim_anchors.clear()
        self._dim_placing_offset = False
        self._dim_drag_mode = ""
        self._dim_drag_started = False
        self._dim_drag_before_state = None
        self._crop_rect_start_sheet = None
        self._crop_rect_cur_sheet = None
        self._crop_poly_pts.clear()
        self._dragging_clip_layer_id = None
        self._dragging_clip_vertex_idx = -1
        self._dragging_clip_orig_snap = None
        self._current_snap = None
        if tool_name == "pan":
            self.setCursor(Qt.CursorShape.ArrowCursor)
        elif tool_name == "drag_layer":
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()

    def cancel_current_action(self) -> None:
        self._align_points.clear()
        self._dim_points.clear()
        self._dim_anchors.clear()
        self._dim_placing_offset = False
        self._dim_drag_mode = ""
        self._dim_drag_started = False
        self._dim_drag_before_state = None
        self._crop_rect_start_sheet = None
        self._crop_rect_cur_sheet = None
        self._crop_poly_pts.clear()
        self._dragging_clip_layer_id = None
        self._dragging_clip_vertex_idx = -1
        self._dragging_clip_orig_snap = None
        self.update()

    def _get_tool_instruction(self) -> str:
        active = self.get_active_layer()
        aname = active.layer_name if active else "None"
        lock_warn = " [LOCKED — Unlock in sidebar to edit]" if (active is not None and active.locked) else ""

        if self.tool == "drag_layer":
            return f"[Move Layer] Drag mouse to move '{aname}'{lock_warn} • Arrow keys to nudge • Esc to return"
        if self.tool == "align_1pt":
            if len(self._align_points) == 0:
                return f"[1-Point Align] Step 1/2: Click SOURCE point on active layer '{aname}'{lock_warn}"
            return f"[1-Point Align] Step 2/2: Click TARGET point on reference/other layer"
        if self.tool == "align_axis_x":
            if len(self._align_points) == 0:
                return f"[Align Axis X] Step 1/2: Click vertical grid line on active layer '{aname}'{lock_warn}"
            return f"[Align Axis X] Step 2/2: Click matching vertical grid line on target layer"
        if self.tool == "align_axis_y":
            if len(self._align_points) == 0:
                return f"[Align Axis Y] Step 1/2: Click horizontal grid line on active layer '{aname}'{lock_warn}"
            return f"[Align Axis Y] Step 2/2: Click matching horizontal grid line on target layer"
        if self.tool == "align_2pt":
            step = len(self._align_points) + 1
            opts = []
            if self.align_2pt_scale:
                opts.append("Scale")
            if self.align_2pt_rotate:
                opts.append("Rotate")
            opt_str = "+".join(opts) if opts else "Move Only"
            if step == 1:
                return f"[2-Point Align ({opt_str})] Step 1/4: Click Source Point 1 on '{aname}'"
            if step == 2:
                return f"[2-Point Align ({opt_str})] Step 2/4: Click Source Point 2 on '{aname}'"
            if step == 3:
                return f"[2-Point Align ({opt_str})] Step 3/4: Click Target Point 1 on reference layer"
            return f"[2-Point Align ({opt_str})] Step 4/4: Click Target Point 2 on reference layer"
        if self.tool == "crop_rect":
            return f"[Crop Rect (XCLIP)] Drag rectangle to KEEP on '{aname}'{lock_warn} • Esc to cancel"
        if self.tool == "crop_poly":
            return f"[Crop Poly (XCLIP)] Click boundary vertices on '{aname}' (Shift=Ortho){lock_warn} • Right-Click / Double-Click / Enter to close"
        if self.tool == "dim_distance":
            if not self._dim_points:
                return "[Distance Dim] Click 1st point (OSNAP active) • Esc to cancel"
            if not self._dim_placing_offset:
                return "[Distance Dim] Click 2nd point (Hold Shift for Ortho 0°/45°/90°)"
            return "[Distance Dim] Move mouse perpendicular to set offset, then Click to place"
        if self.tool == "dim_perimeter":
            return "[Perimeter] Click vertices (Hold Shift for Ortho) • Right-Click / Double-Click / Enter to finish"
        if self.tool == "dim_area":
            return "[Area] Click polygon vertices (Hold Shift for Ortho) • Right-Click / Double-Click / Enter to close"
        if self.tool == "calibrate_scale":
            if not self._dim_points:
                return f"[Scale 2-Pt] '{aname}' — Pick Point 1 (OSNAP active · Middle-drag Pan · Esc to cancel)"
            return f"[Scale 2-Pt] '{aname}' — Pick Point 2 (Hold Shift for Ortho H/V · Middle-drag Pan · Esc to cancel)"
        if self.tool == "add_text":
            return "[Quick Text] Click anywhere on the drawing to place a text note • Esc to return"
        return ""

    # --- Snap querying ---

    def _compute_snap(self, sheet_x: float, sheet_y: float) -> Optional[SnapResult]:
        if not self.osnap_enabled or not self.layers:
            return None
        if self.tool == "drag_layer":
            return None
        if self.tool == "dim_distance" and self._dim_placing_offset:
            return None
        if self.tool == "pan" and self._dim_drag_mode != "vertex" and not self._dragging_clip_layer_id:
            return None

        radius_sheet_pt = 14.0 / max(0.05, self.zoom)
        active = self.get_active_layer()

        target_layers: List[LayerModel] = self.layers
        axis_only = False
        preferred_layer_id: Optional[str] = active.id if active is not None else None

        if self.tool == "align_1pt":
            if len(self._align_points) == 0 and active is not None:
                target_layers = [active]
            elif len(self._align_points) == 1 and active is not None:
                others = [l for l in self.layers if l.id != active.id and l.visible]
                target_layers = others if others else self.layers
                preferred_layer_id = None

        elif self.tool in ("align_axis_x", "align_axis_y"):
            axis_only = True
            if len(self._align_points) == 0 and active is not None:
                target_layers = [active]
            elif len(self._align_points) == 1 and active is not None:
                others = [l for l in self.layers if l.id != active.id and l.visible]
                target_layers = others if others else self.layers
                preferred_layer_id = None

        elif self.tool == "align_2pt":
            if len(self._align_points) < 2 and active is not None:
                target_layers = [active]
            elif len(self._align_points) >= 2 and active is not None:
                others = [l for l in self.layers if l.id != active.id and l.visible]
                target_layers = others if others else self.layers
                preferred_layer_id = None

        ref_pt_sheet: Optional[Tuple[float, float]] = None
        if (
            self.tool in ("dim_distance", "dim_perimeter", "dim_area", "calibrate_scale")
            and self._dim_points
            and not self._dim_placing_offset
        ):
            ref_pt_sheet = self._dim_points[-1]
        elif self.tool == "crop_poly" and self._crop_poly_pts:
            ref_pt_sheet = self._crop_poly_pts[-1]

        # Guarantee every visible target layer has a vector snap index (even after page repick/project reload)
        for layer in target_layers:
            if layer.visible and (layer.file_path, layer.page_num) not in self.doc_manager.vector_indices:
                try:
                    self.doc_manager.get_vector_index(layer.file_path, layer.page_num)
                except Exception:
                    pass

        return find_snap_across_layers(
            sheet_x=sheet_x,
            sheet_y=sheet_y,
            radius_sheet_pt=radius_sheet_pt,
            layers=target_layers,
            vector_indices=self.doc_manager.vector_indices,
            ref_drawing_scale=self.get_ref_scale(),
            enable_int=self.snap_int,
            enable_end=self.snap_end,
            enable_mid=self.snap_mid,
            enable_axis=self.snap_axis,
            axis_only=axis_only,
            preferred_layer_id=preferred_layer_id,
            ref_pt_sheet=ref_pt_sheet,
            enable_cen=self.snap_cen,
            enable_per=self.snap_per,
            enable_nea=self.snap_nea,
        )

    def _effective_cursor_point(self, modifiers: Qt.KeyboardModifier) -> Tuple[float, float]:
        if self._current_snap is not None:
            pt = (self._current_snap.sheet_x, self._current_snap.sheet_y)
        else:
            pt = self._cursor_sheet

        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            if self.tool == "calibrate_scale" and self._dim_points:
                pt, _ = _apply_ortho_hv(self._dim_points[-1], pt)
            elif (
                self.tool in ("dim_distance", "dim_perimeter", "dim_area")
                and self._dim_points
                and not self._dim_placing_offset
            ):
                pt = _apply_ortho(self._dim_points[-1], pt)
            elif self.tool == "crop_poly" and self._crop_poly_pts:
                pt = _apply_ortho(self._crop_poly_pts[-1], pt)
        return pt

    # --- Measurement Hit-testing & Handles ---

    def _hit_test_selected_dim_handle(self, screen_pos: QPointF) -> Tuple[str, int]:
        """
        Test handles on currently selected visible dimension in screen pixels.
        Returns (mode, vertex_idx): ("vertex", i), ("offset", -1), or ("", -1).
        """
        dim = self.get_selected_dim()
        if dim is None or not self.is_dim_visible(dim):
            return ("", -1)
        tol_px = 9.0

        # 1. Vertex handles
        for idx, (vx, vy) in enumerate(dim.points):
            sp = self.sheet_to_screen(vx, vy)
            if math.hypot(screen_pos.x() - sp.x(), screen_pos.y() - sp.y()) <= tol_px:
                return ("vertex", idx)

        # 2. Distance dim offset handle at midpoint of dim line
        if dim.kind == "distance":
            geom = _distance_dim_geometry(dim)
            if geom is not None:
                d1, d2, _, _ = geom
                mid_s = self.sheet_to_screen((d1[0] + d2[0]) * 0.5, (d1[1] + d2[1]) * 0.5)
                if math.hypot(screen_pos.x() - mid_s.x(), screen_pos.y() - mid_s.y()) <= tol_px + 3.0:
                    return ("offset", -1)
        return ("", -1)

    def _hit_test_dimension(self, sx: float, sy: float) -> Tuple[Optional[str], str]:
        """
        Hit test visible dimensions. Whole-dim free dragging is locked:
        - Distance dim line / label -> 'offset' (slide perpendicular only)
        - Extension lines / perimeter / area -> 'select' (select only; edit via square vertex handles)
        """
        tol = 9.0 / max(0.05, self.zoom)
        by_id = self.layers_by_id()
        for dim in reversed(self.dimensions):
            if not dim.is_visible_for_layers(by_id):
                continue
            if dim.kind == "distance" and len(dim.points) >= 2:
                geom = _distance_dim_geometry(dim)
                if geom is not None:
                    d1, d2, _, (nx, ny) = geom
                    # Hit label area -> slide offset perpendicularly only
                    fs = max(1.0, dim.font_size)
                    lbl_x = (d1[0] + d2[0]) * 0.5 + nx * (fs * 0.85)
                    lbl_y = (d1[1] + d2[1]) * 0.5 + ny * (fs * 0.85)
                    if math.hypot(sx - lbl_x, sy - lbl_y) <= max(tol * 1.4, fs * 1.8):
                        return (dim.id, "offset")
                    # Hit dim line -> slide offset perpendicularly only
                    if _point_to_seg_dist(sx, sy, d1[0], d1[1], d2[0], d2[1]) <= tol:
                        return (dim.id, "offset")
                    # Hit extension lines -> select only (never move anchor points)
                    p1, p2 = dim.points[0], dim.points[1]
                    if (
                        _point_to_seg_dist(sx, sy, p1[0], p1[1], d1[0], d1[1]) <= tol
                        or _point_to_seg_dist(sx, sy, p2[0], p2[1], d2[0], d2[1]) <= tol
                    ):
                        return (dim.id, "select")
            elif dim.kind == "perimeter" and len(dim.points) >= 2:
                pts = dim.points
                for i in range(len(pts) - 1):
                    a, b = pts[i], pts[i + 1]
                    if _point_to_seg_dist(sx, sy, a[0], a[1], b[0], b[1]) <= tol:
                        return (dim.id, "select")
                # Check near total label
                last = pts[-1]
                if math.hypot(sx - (last[0] + 10), sy - (last[1] - 8)) <= max(tol * 2.0, dim.font_size * 2.5):
                    return (dim.id, "select")
            elif dim.kind == "area" and len(dim.points) >= 3:
                pts = dim.points
                if _point_in_polygon(sx, sy, pts):
                    return (dim.id, "select")
                n = len(pts)
                for i in range(n):
                    a, b = pts[i], pts[(i + 1) % n]
                    if _point_to_seg_dist(sx, sy, a[0], a[1], b[0], b[1]) <= tol:
                        return (dim.id, "select")
        return (None, "")

    def _hit_test_selected_clip_handle(self, screen_pos: QPointF) -> int:
        """Return vertex index of selected XCLIP boundary within 9px screen radius, or -1."""
        if not self.selected_clip_layer_id:
            return -1
        layer = self.layers_by_id().get(self.selected_clip_layer_id)
        if layer is None or not layer.visible or not layer.has_clip():
            return -1
        ref_scale = self.get_ref_scale()
        for idx, (vx, vy) in enumerate(layer.clip_sheet_polygon(ref_scale)):
            sp = self.sheet_to_screen(vx, vy)
            if math.hypot(screen_pos.x() - sp.x(), screen_pos.y() - sp.y()) <= 9.0:
                return idx
        return -1

    def _hit_test_clip_edge(self, screen_pos: QPointF) -> Optional[str]:
        """Return layer_id if screen_pos is within 7px of any visible clipped layer's boundary edge."""
        ref_scale = self.get_ref_scale()
        tol_px = 7.0
        for layer in reversed(self.layers):
            if not layer.visible or not layer.has_clip():
                continue
            s_poly = layer.clip_sheet_polygon(ref_scale)
            n = len(s_poly)
            if n < 3:
                continue
            pts_scr = [self.sheet_to_screen(vx, vy) for vx, vy in s_poly]
            for i in range(n):
                a = pts_scr[i]
                b = pts_scr[(i + 1) % n]
                if _point_to_seg_dist(screen_pos.x(), screen_pos.y(), a.x(), a.y(), b.x(), b.y()) <= tol_px:
                    return layer.id
        return None

    def _commit_crop_rect(self, p1_sheet: Tuple[float, float], p2_sheet: Tuple[float, float]) -> None:
        active = self.get_active_layer()
        if active is None:
            return
        if math.hypot(p2_sheet[0] - p1_sheet[0], p2_sheet[1] - p1_sheet[1]) < 4.0:
            self._crop_rect_start_sheet = None
            self._crop_rect_cur_sheet = None
            self.update()
            return
        ref_scale = self.get_ref_scale()
        rx0, rx1 = min(p1_sheet[0], p2_sheet[0]), max(p1_sheet[0], p2_sheet[0])
        ry0, ry1 = min(p1_sheet[1], p2_sheet[1]), max(p1_sheet[1], p2_sheet[1])
        sheet_corners = [(rx0, ry0), (rx1, ry0), (rx1, ry1), (rx0, ry1)]
        local_corners = [active.sheet_to_local(x, y, ref_scale) for x, y in sheet_corners]
        old_snap = active.clip_snapshot()

        if abs(active.rotation_deg % 90.0) < 1e-4:
            lxs = [p[0] for p in local_corners]
            lys = [p[1] for p in local_corners]
            lx0 = max(0.0, min(active.page_width_pt, min(lxs)))
            lx1 = max(0.0, min(active.page_width_pt, max(lxs)))
            ly0 = max(0.0, min(active.page_height_pt, min(lys)))
            ly1 = max(0.0, min(active.page_height_pt, max(lys)))
            if (lx1 - lx0) < 2.0 or (ly1 - ly0) < 2.0:
                self.status_message.emit("Crop region is outside the active layer or too small.")
                self._crop_rect_start_sheet = None
                self._crop_rect_cur_sheet = None
                self.update()
                return
            active.clip_polygon = [(lx0, ly0), (lx1, ly0), (lx1, ly1), (lx0, ly1)]
            active.clip_is_rect = True
        else:
            active.clip_polygon = local_corners
            active.clip_is_rect = False

        self._crop_rect_start_sheet = None
        self._crop_rect_cur_sheet = None
        self._set_selected_clip(active.id)
        self.layer_clip_committed.emit(active.id, old_snap, active.clip_snapshot())
        self.status_message.emit(
            f"Cropped '{active.layer_name}' (XCLIP). Drag corner grips to adjust, press Delete or 'Reset Clip' to restore."
        )
        self.set_tool("pan")
        self.tool_reset_requested.emit()

    def _finish_crop_poly(self) -> None:
        active = self.get_active_layer()
        if active is None or len(self._crop_poly_pts) < 3:
            self._crop_poly_pts.clear()
            self.update()
            return
        ref_scale = self.get_ref_scale()
        old_snap = active.clip_snapshot()
        local_pts = [active.sheet_to_local(x, y, ref_scale) for x, y in self._crop_poly_pts]
        active.clip_polygon = local_pts
        active.clip_is_rect = False
        self._crop_poly_pts.clear()
        self._set_selected_clip(active.id)
        self.layer_clip_committed.emit(active.id, old_snap, active.clip_snapshot())
        self.status_message.emit(
            f"Polygon Cropped '{active.layer_name}' ({len(local_pts)} vertices). Drag grips to edit, press Delete or 'Reset Clip' to restore."
        )
        self.set_tool("pan")
        self.tool_reset_requested.emit()

    def delete_selected_clip(self) -> None:
        if not self.selected_clip_layer_id:
            return
        layer = self.layers_by_id().get(self.selected_clip_layer_id)
        if layer is None or not layer.has_clip():
            self._set_selected_clip(None)
            return
        if layer.locked:
            self.status_message.emit(f"Layer '{layer.layer_name}' is LOCKED — unlock it to reset XCLIP.")
            return
        old_snap = layer.clip_snapshot()
        layer.clip_polygon = []
        layer.clip_is_rect = False
        self._set_selected_clip(None)
        self.layer_clip_committed.emit(layer.id, old_snap, layer.clip_snapshot())
        self.status_message.emit(f"Reset XCLIP crop on '{layer.layer_name}' (full sheet restored).")
        self.update()

    # --- Mouse & Keyboard events ---

    def wheelEvent(self, event: QWheelEvent) -> None:
        pos = event.position()
        sx, sy = self.screen_to_sheet(pos)
        delta = event.angleDelta().y()
        factor = 1.18 if delta > 0 else (1.0 / 1.18)
        self.zoom = max(0.05, min(35.0, self.zoom * factor))
        self.pan_x = pos.x() - sx * self.zoom
        self.pan_y = pos.y() - sy * self.zoom
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        pos = event.position()
        sx, sy = self.screen_to_sheet(pos)
        self._cursor_sheet = (sx, sy)

        # Middle button always pans
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._drag_start_screen = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        # Right button finishes polyline/area dims or crop polygon, or cancels current action
        if event.button() == Qt.MouseButton.RightButton:
            if self.tool in ("dim_perimeter", "dim_area") and len(self._dim_points) >= 2:
                self._finish_multi_dim()
            elif self.tool == "crop_poly" and len(self._crop_poly_pts) >= 3:
                self._finish_crop_poly()
            else:
                self.cancel_current_action()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        # Alt + Left-drag in Pan mode moves active layer directly (blocked if layer is locked)
        if self.tool == "drag_layer" or (
            self.tool == "pan" and (event.modifiers() & Qt.KeyboardModifier.AltModifier)
        ):
            active = self.get_active_layer()
            if active is not None:
                if active.locked:
                    self.status_message.emit(f"Layer '{active.layer_name}' is LOCKED. Click 'Locked' in sidebar to unlock.")
                    return
                self._dragging_layer = True
                self._drag_layer_old_snap = active.transform_snapshot()
                self._drag_start_screen = pos
                self._drag_start_dx_mm = active.dx_mm
                self._drag_start_dy_mm = active.dy_mm
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        if self.tool == "pan":
            # 1. Check draggable handles on currently selected measurement first
            h_mode, v_idx = self._hit_test_selected_dim_handle(pos)
            if h_mode:
                dim = self.get_selected_dim()
                if dim is not None:
                    self._dim_drag_mode = h_mode
                    self._dim_drag_vertex_idx = v_idx
                    self._dim_drag_start_sheet = (sx, sy)
                    self._dim_drag_start_screen = pos
                    self._dim_drag_started = False
                    self._dim_drag_before_state = dim.to_dict()
                    self._dim_drag_orig_points = list(dim.points)
                    self.setCursor(
                        Qt.CursorShape.CrossCursor if h_mode == "vertex" else Qt.CursorShape.SizeVerCursor
                    )
                    return

            # 1b. Check draggable vertex grips on currently selected XCLIP boundary
            clip_v_idx = self._hit_test_selected_clip_handle(pos)
            if clip_v_idx >= 0 and self.selected_clip_layer_id:
                c_layer = self.layers_by_id().get(self.selected_clip_layer_id)
                if c_layer is not None:
                    if c_layer.locked:
                        self.status_message.emit(f"Layer '{c_layer.layer_name}' is LOCKED. Unlock to edit crop.")
                        return
                    self._dragging_clip_layer_id = c_layer.id
                    self._dragging_clip_vertex_idx = clip_v_idx
                    self._dragging_clip_orig_snap = c_layer.clip_snapshot()
                    self.setCursor(Qt.CursorShape.CrossCursor)
                    return

            # 2. Check clicking on a Quick Text note -> select & drag-move!
            hit_note = self._hit_test_text_note(sx, sy)
            if hit_note is not None:
                self._set_selected_note(hit_note)
                note = self.get_selected_note()
                if note is not None:
                    self._dragging_note = True
                    self._dim_drag_start_sheet = (sx, sy)
                    self._note_drag_orig_xy = (note.x_pt, note.y_pt)
                    self.setCursor(Qt.CursorShape.SizeAllCursor)
                    self.status_message.emit(
                        "Selected Quick Text — Drag to move, Double-click to edit, press Delete to remove."
                    )
                return

            # 3. Check clicking on any visible measurement object -> select (and slide offset if Distance dim line)
            hit_id, hit_kind = self._hit_test_dimension(sx, sy)
            if hit_id is not None:
                self._set_selected_dim(hit_id)
                dim = self.get_selected_dim()
                if dim is not None:
                    if hit_kind == "offset":
                        self._dim_drag_mode = "offset"
                        self._dim_drag_vertex_idx = -1
                        self._dim_drag_start_sheet = (sx, sy)
                        self._dim_drag_start_screen = pos
                        self._dim_drag_started = False
                        self._dim_drag_before_state = dim.to_dict()
                        self._dim_drag_orig_points = list(dim.points)
                        self.setCursor(Qt.CursorShape.SizeVerCursor)
                        self.status_message.emit(
                            f"Selected Distance ({dim.format_value(self.get_ref_scale())}) — "
                            "Drag perpendicular to adjust offset, drag square handles to edit endpoints, press Delete to remove."
                        )
                    else:
                        self._dim_drag_mode = ""
                        self._dim_drag_vertex_idx = -1
                        self._dim_drag_started = False
                        self._dim_drag_before_state = None
                        self.setCursor(Qt.CursorShape.ArrowCursor)
                        self.status_message.emit(
                            f"Selected {dim.kind.title()} ({dim.format_value(self.get_ref_scale())}) — "
                            "Drag square handles to edit endpoints, press Delete to remove."
                        )
                return

            # 3b. Check clicking on a visible layer's XCLIP boundary edge -> select for grip editing / Delete
            hit_clip_id = self._hit_test_clip_edge(pos)
            if hit_clip_id is not None:
                self._set_selected_clip(hit_clip_id)
                self.clip_layer_selected.emit(hit_clip_id)
                c_layer = self.layers_by_id().get(hit_clip_id)
                lname = c_layer.layer_name if c_layer else ""
                self.status_message.emit(
                    f"Selected XCLIP boundary ('{lname}') — Drag corner grips to reshape, or press Delete to restore full sheet."
                )
                return

            # 4. Empty canvas -> deselect and pan view
            self._set_selected_dim(None)
            self._set_selected_note(None)
            self._set_selected_clip(None)
            self._panning = True
            self._drag_start_screen = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        # Quick Text tool -> click to place text note
        if self.tool == "add_text":
            self.text_place_requested.emit(sx, sy)
            return

        # Compute fresh snap and effective point for Align / Dim / Crop tools
        self._current_snap = self._compute_snap(sx, sy)
        pt = self._effective_cursor_point(event.modifiers())

        if self.tool == "crop_rect":
            active = self.get_active_layer()
            if active is None:
                return
            if active.locked:
                self.status_message.emit(f"Layer '{active.layer_name}' is LOCKED. Unlock to crop.")
                return
            self._crop_rect_start_sheet = pt
            self._crop_rect_cur_sheet = pt
            self.update()
            return

        if self.tool == "crop_poly":
            active = self.get_active_layer()
            if active is None:
                return
            if active.locked:
                self.status_message.emit(f"Layer '{active.layer_name}' is LOCKED. Unlock to crop.")
                return
            self._crop_poly_pts.append(pt)
            self.update()
            return

        if self.tool == "align_1pt":
            self._handle_align_1pt_click(pt)
        elif self.tool in ("align_axis_x", "align_axis_y"):
            self._handle_align_axis_click(pt)
        elif self.tool == "align_2pt":
            self._handle_align_2pt_click(pt)
        elif self.tool == "dim_distance":
            self._handle_dim_distance_click(pt, self._current_snap)
        elif self.tool in ("dim_perimeter", "dim_area"):
            self._dim_points.append(pt)
            self._dim_anchors.append(self._make_anchor_for_point(pt, self._current_snap))
            self.update()
        elif self.tool == "calibrate_scale":
            self._handle_calibrate_click(pt)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self.tool in ("dim_perimeter", "dim_area") and len(self._dim_points) >= 2:
                self._finish_multi_dim()
                return
            if self.tool == "crop_poly" and len(self._crop_poly_pts) >= 3:
                self._finish_crop_poly()
                return
            if self.tool == "pan":
                sx, sy = self.screen_to_sheet(event.position())
                hit_note = self._hit_test_text_note(sx, sy)
                if hit_note is not None:
                    self._dragging_note = False
                    self._set_selected_note(hit_note)
                    self.text_edit_requested.emit(hit_note)
                    return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        sx, sy = self.screen_to_sheet(pos)
        self._cursor_sheet = (sx, sy)

        if self._panning:
            dx = pos.x() - self._drag_start_screen.x()
            dy = pos.y() - self._drag_start_screen.y()
            self._drag_start_screen = pos
            self.pan_x += dx
            self.pan_y += dy
            self.update()
            return

        if self._dragging_layer:
            active = self.get_active_layer()
            if active is not None:
                dx_pt = (pos.x() - self._drag_start_screen.x()) / max(1e-6, self.zoom)
                dy_pt = (pos.y() - self._drag_start_screen.y()) / max(1e-6, self.zoom)
                active.dx_mm = round(self._drag_start_dx_mm + dx_pt * MM_PER_PT, 2)
                active.dy_mm = round(self._drag_start_dy_mm + dy_pt * MM_PER_PT, 2)
                self.sync_anchored_dimensions()
                self.layer_live_moved.emit(active.id)
                self.update()
            return

        if self._dragging_clip_layer_id and self._dragging_clip_vertex_idx >= 0:
            c_layer = self.layers_by_id().get(self._dragging_clip_layer_id)
            if c_layer is not None and 0 <= self._dragging_clip_vertex_idx < len(c_layer.clip_polygon):
                self._current_snap = self._compute_snap(sx, sy)
                nx_pt, ny_pt = (
                    (self._current_snap.sheet_x, self._current_snap.sheet_y)
                    if self._current_snap is not None
                    else (sx, sy)
                )
                ref_scale = self.get_ref_scale()
                lx, ly = c_layer.sheet_to_local(nx_pt, ny_pt, ref_scale)
                lx = max(0.0, min(c_layer.page_width_pt, lx))
                ly = max(0.0, min(c_layer.page_height_pt, ly))
                poly = list(c_layer.clip_polygon)
                vi = self._dragging_clip_vertex_idx
                if c_layer.clip_is_rect and len(poly) == 4:
                    # Keep opposite corner fixed so rectangular XCLIP stays axis-aligned in local space
                    poly[vi] = (lx, ly)
                    if vi == 0:
                        poly[1] = (poly[1][0], ly)
                        poly[3] = (lx, poly[3][1])
                    elif vi == 1:
                        poly[0] = (poly[0][0], ly)
                        poly[2] = (lx, poly[2][1])
                    elif vi == 2:
                        poly[3] = (poly[3][0], ly)
                        poly[1] = (lx, poly[1][1])
                    elif vi == 3:
                        poly[2] = (poly[2][0], ly)
                        poly[0] = (lx, poly[0][1])
                else:
                    poly[vi] = (lx, ly)
                c_layer.clip_polygon = poly
                self.update()
            return

        if self._dragging_note:
            note = self.get_selected_note()
            if note is not None:
                note.x_pt = self._note_drag_orig_xy[0] + (sx - self._dim_drag_start_sheet[0])
                note.y_pt = self._note_drag_orig_xy[1] + (sy - self._dim_drag_start_sheet[1])
                self.update()
            return

        # Live rubberband rectangle during Crop Rect drag
        if self.tool == "crop_rect" and self._crop_rect_start_sheet is not None:
            self._current_snap = self._compute_snap(sx, sy)
            self._crop_rect_cur_sheet = self._effective_cursor_point(event.modifiers())
            self.update()
            return

        # Editing a selected measurement: only perpendicular offset OR individual vertex handle (with 4px threshold)
        if self._dim_drag_mode:
            dim = self.get_selected_dim()
            if dim is not None:
                if not self._dim_drag_started:
                    if math.hypot(pos.x() - self._dim_drag_start_screen.x(), pos.y() - self._dim_drag_start_screen.y()) < 4.0:
                        return
                    self._dim_drag_started = True
                if self._dim_drag_mode == "offset" and dim.kind == "distance" and len(dim.points) >= 2:
                    p1, p2 = dim.points[0], dim.points[1]
                    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
                    length = math.hypot(dx, dy)
                    if length > 1e-6:
                        nx, ny = -dy / length, dx / length
                        dim.offset_pt = (sx - p1[0]) * nx + (sy - p1[1]) * ny
                elif self._dim_drag_mode == "vertex" and 0 <= self._dim_drag_vertex_idx < len(dim.points):
                    self._current_snap = self._compute_snap(sx, sy)
                    nx_pt, ny_pt = (
                        (self._current_snap.sheet_x, self._current_snap.sheet_y)
                        if self._current_snap is not None
                        else (sx, sy)
                    )
                    pts = list(dim.points)
                    pts[self._dim_drag_vertex_idx] = (nx_pt, ny_pt)
                    dim.points = pts
                    dim._ensure_anchors_aligned()
                    dim.point_anchors[self._dim_drag_vertex_idx] = self._make_anchor_for_point(
                        (nx_pt, ny_pt), self._current_snap
                    )
                self.update()
            return

        # Hover cursor feedback over measurements, XCLIP handles/edges, & text notes in Select/Pan mode
        if self.tool == "pan":
            h_mode, _ = self._hit_test_selected_dim_handle(pos)
            if h_mode == "vertex" or self._hit_test_selected_clip_handle(pos) >= 0:
                self.setCursor(Qt.CursorShape.CrossCursor)
            elif h_mode == "offset":
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            elif self._hit_test_text_note(sx, sy):
                self.setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                hit_id, hit_kind = self._hit_test_dimension(sx, sy)
                if hit_id and hit_kind == "offset":
                    self.setCursor(Qt.CursorShape.SizeVerCursor)
                elif hit_id or self._hit_test_clip_edge(pos) is not None:
                    self.setCursor(Qt.CursorShape.PointingHandCursor)
                else:
                    self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            return

        # Live offset preview for Distance Dimension step 3
        if self.tool == "dim_distance" and self._dim_placing_offset and len(self._dim_points) == 2:
            p1, p2 = self._dim_points[0], self._dim_points[1]
            dx, dy = p2[0] - p1[0], p2[1] - p1[1]
            length = math.hypot(dx, dy)
            if length > 1e-6:
                nx, ny = -dy / length, dx / length
                self._dim_preview_offset = (sx - p1[0]) * nx + (sy - p1[1]) * ny
            self._current_snap = None
            self.update()
            return

        self._current_snap = self._compute_snap(sx, sy)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._panning and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor if self.tool == "pan" else Qt.CursorShape.CrossCursor)
            return

        if self._dragging_layer and event.button() == Qt.MouseButton.LeftButton:
            self._dragging_layer = False
            active = self.get_active_layer()
            if active is not None and self._drag_layer_old_snap is not None:
                self.sync_anchored_dimensions()
                self.layer_transformed.emit(active.id, self._drag_layer_old_snap)
            self._drag_layer_old_snap = None
            self.setCursor(Qt.CursorShape.SizeAllCursor if self.tool == "drag_layer" else Qt.CursorShape.ArrowCursor)
            return

        if self._dragging_clip_layer_id and event.button() == Qt.MouseButton.LeftButton:
            cid = self._dragging_clip_layer_id
            orig_snap = self._dragging_clip_orig_snap
            self._dragging_clip_layer_id = None
            self._dragging_clip_vertex_idx = -1
            self._dragging_clip_orig_snap = None
            self._current_snap = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            c_layer = self.layers_by_id().get(cid)
            if c_layer is not None and orig_snap is not None:
                if c_layer.clip_is_rect and len(c_layer.clip_polygon) == 4:
                    xs = [p[0] for p in c_layer.clip_polygon]
                    ys = [p[1] for p in c_layer.clip_polygon]
                    c_layer.clip_polygon = [
                        (min(xs), min(ys)),
                        (max(xs), min(ys)),
                        (max(xs), max(ys)),
                        (min(xs), max(ys)),
                    ]
                new_snap = c_layer.clip_snapshot()
                if new_snap != orig_snap:
                    self.layer_clip_committed.emit(cid, orig_snap, new_snap)
            self.update()
            return

        if self.tool == "crop_rect" and self._crop_rect_start_sheet is not None and event.button() == Qt.MouseButton.LeftButton:
            p1 = self._crop_rect_start_sheet
            p2 = self._crop_rect_cur_sheet if self._crop_rect_cur_sheet is not None else self._cursor_sheet
            self._commit_crop_rect(p1, p2)
            return

        if self._dragging_note and event.button() == Qt.MouseButton.LeftButton:
            self._dragging_note = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            return

        if self._dim_drag_mode and event.button() == Qt.MouseButton.LeftButton:
            was_edited = self._dim_drag_started
            before_state = self._dim_drag_before_state
            dim = self.get_selected_dim()
            self._dim_drag_mode = ""
            self._dim_drag_vertex_idx = -1
            self._dim_drag_started = False
            self._dim_drag_before_state = None
            self._current_snap = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if was_edited and dim is not None:
                if before_state is not None:
                    self.dim_edited.emit(dim.id, before_state, dim.to_dict())
                self.dimensions_changed.emit()
            self.update()
            return

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            if self._align_points or self._dim_points or self._crop_poly_pts or self._crop_rect_start_sheet is not None:
                self.cancel_current_action()
            elif self.selected_dim_id:
                self._set_selected_dim(None)
            elif self.selected_clip_layer_id:
                self._set_selected_clip(None)
            else:
                self.set_tool("pan")
                self.tool_reset_requested.emit()
            return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.tool in ("dim_perimeter", "dim_area") and len(self._dim_points) >= 2:
                self._finish_multi_dim()
                return
            if self.tool == "crop_poly" and len(self._crop_poly_pts) >= 3:
                self._finish_crop_poly()
                return
            if self.tool == "dim_distance" and self._dim_placing_offset and len(self._dim_points) == 2:
                self._commit_distance_dim(0.0)
                return

        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.selected_dim_id:
                self.delete_selected_dimension()
                return
            if self.selected_note_id:
                self.delete_selected_note()
                return
            if self.selected_clip_layer_id:
                self.delete_selected_clip()
                return

        # Arrow key micro-nudging of active layer (blocked if locked)
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            active = self.get_active_layer()
            if active is not None:
                if active.locked:
                    self.status_message.emit(f"Layer '{active.layer_name}' is LOCKED. Unlock to nudge.")
                    return
                step = 0.5
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    step = 5.0
                elif event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    step = 0.1
                old_snap = active.transform_snapshot()
                if key == Qt.Key.Key_Left:
                    active.dx_mm = round(active.dx_mm - step, 3)
                elif key == Qt.Key.Key_Right:
                    active.dx_mm = round(active.dx_mm + step, 3)
                elif key == Qt.Key.Key_Up:
                    active.dy_mm = round(active.dy_mm - step, 3)
                elif key == Qt.Key.Key_Down:
                    active.dy_mm = round(active.dy_mm + step, 3)
                self.sync_anchored_dimensions()
                self.layer_transformed.emit(active.id, old_snap)
                self.update()
                return

        if key == Qt.Key.Key_Shift and (
            self._dim_points or self._crop_poly_pts or self.tool == "calibrate_scale"
        ):
            self.update()

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Shift and (
            self._dim_points or self._crop_poly_pts or self.tool == "calibrate_scale"
        ):
            self.update()
        super().keyReleaseEvent(event)

    # --- Alignment handlers ---

    def _handle_align_1pt_click(self, pt: Tuple[float, float]) -> None:
        active = self.get_active_layer()
        if active is None:
            return
        if active.locked:
            self.status_message.emit(f"Layer '{active.layer_name}' is LOCKED. Unlock to align.")
            return
        if len(self._align_points) == 0:
            self._align_points.append(pt)
            self.update()
        else:
            src = self._align_points[0]
            tgt = pt
            old_snap = active.transform_snapshot()
            ddx_mm = (tgt[0] - src[0]) * MM_PER_PT
            ddy_mm = (tgt[1] - src[1]) * MM_PER_PT
            active.dx_mm = round(active.dx_mm + ddx_mm, 3)
            active.dy_mm = round(active.dy_mm + ddy_mm, 3)
            self._align_points.clear()
            self.sync_anchored_dimensions()
            self.layer_transformed.emit(active.id, old_snap)
            self.status_message.emit(
                f"1-Point Aligned '{active.layer_name}': dX={active.dx_mm:.2f} mm, dY={active.dy_mm:.2f} mm"
            )
            self.update()

    def _handle_align_axis_click(self, pt: Tuple[float, float]) -> None:
        active = self.get_active_layer()
        if active is None:
            return
        if active.locked:
            self.status_message.emit(f"Layer '{active.layer_name}' is LOCKED. Unlock to align.")
            return
        if len(self._align_points) == 0:
            self._align_points.append(pt)
            self.update()
        else:
            src = self._align_points[0]
            tgt = pt
            old_snap = active.transform_snapshot()
            if self.tool == "align_axis_x":
                ddx_mm = (tgt[0] - src[0]) * MM_PER_PT
                active.dx_mm = round(active.dx_mm + ddx_mm, 3)
                msg = f"Aligned Axis X of '{active.layer_name}': dX={active.dx_mm:.2f} mm"
            else:
                ddy_mm = (tgt[1] - src[1]) * MM_PER_PT
                active.dy_mm = round(active.dy_mm + ddy_mm, 3)
                msg = f"Aligned Axis Y of '{active.layer_name}': dY={active.dy_mm:.2f} mm"
            self._align_points.clear()
            self.sync_anchored_dimensions()
            self.layer_transformed.emit(active.id, old_snap)
            self.status_message.emit(msg)
            self.update()

    def _handle_align_2pt_click(self, pt: Tuple[float, float]) -> None:
        active = self.get_active_layer()
        if active is None:
            return
        if active.locked:
            self.status_message.emit(f"Layer '{active.layer_name}' is LOCKED. Unlock to align.")
            return
        ref_scale = self.get_ref_scale()
        if len(self._align_points) < 2:
            local_pt = active.sheet_to_local(pt[0], pt[1], ref_scale)
            self._align_points.append(local_pt)
            self.update()
            return

        self._align_points.append(pt)
        if len(self._align_points) < 4:
            self.update()
            return

        a_l, b_l, a_s, b_s = self._align_points
        self._align_points.clear()

        # Note: convert a_l, b_l through flip into pre-rotation/scale coordinates
        lx1 = (active.page_width_pt - a_l[0]) if active.flip_h else a_l[0]
        ly1 = (active.page_height_pt - a_l[1]) if active.flip_v else a_l[1]
        lx2 = (active.page_width_pt - b_l[0]) if active.flip_h else b_l[0]
        ly2 = (active.page_height_pt - b_l[1]) if active.flip_v else b_l[1]

        v_lx, v_ly = lx2 - lx1, ly2 - ly1
        v_sx, v_sy = b_s[0] - a_s[0], b_s[1] - a_s[1]
        len_l = math.hypot(v_lx, v_ly)
        len_s = math.hypot(v_sx, v_sy)
        if len_l < 1e-4 or len_s < 1e-4:
            self.status_message.emit("2-Point Align cancelled: points are too close together.")
            self.update()
            return

        old_snap = active.transform_snapshot()
        cur_eff_scale = active.effective_scale(ref_scale)
        new_eff_scale = (len_s / len_l) if self.align_2pt_scale else cur_eff_scale

        if self.align_2pt_rotate:
            ang_l = math.atan2(v_ly, v_lx)
            ang_s = math.atan2(v_sy, v_sx)
            new_rot_deg = math.degrees(ang_s - ang_l)
            while new_rot_deg > 180.0:
                new_rot_deg -= 360.0
            while new_rot_deg < -180.0:
                new_rot_deg += 360.0
            for ortho in (0.0, 90.0, -90.0, 180.0, -180.0):
                if abs(new_rot_deg - ortho) < 0.08:
                    new_rot_deg = 0.0 if abs(ortho) == 0.0 else ortho
                    break
        else:
            new_rot_deg = active.rotation_deg

        base_ratio = max(1e-9, active.drawing_scale / max(1e-9, ref_scale))
        active.manual_scale_pct = (new_eff_scale / base_ratio) * 100.0
        active.rotation_deg = new_rot_deg

        rad = math.radians(active.rotation_deg)
        c, sn = math.cos(rad), math.sin(rad)
        eff = active.effective_scale(ref_scale)
        dx_pt = a_s[0] - eff * (c * lx1 - sn * ly1)
        dy_pt = a_s[1] - eff * (sn * lx1 + c * ly1)
        active.dx_mm = dx_pt * MM_PER_PT
        active.dy_mm = dy_pt * MM_PER_PT

        self.sync_anchored_dimensions()
        self.layer_transformed.emit(active.id, old_snap)
        self.status_message.emit(
            f"2-Point Aligned '{active.layer_name}': Scale={eff:.4f}×, Rot={active.rotation_deg:.2f}°, "
            f"dX={active.dx_mm:.2f} mm, dY={active.dy_mm:.2f} mm"
        )
        self.update()

    # --- Dimension handlers ---

    def _handle_dim_distance_click(
        self, pt: Tuple[float, float], snap: Optional[SnapResult] = None
    ) -> None:
        if not self._dim_points:
            self._dim_points = [pt]
            self._dim_anchors = [self._make_anchor_for_point(pt, snap)]
            self._dim_placing_offset = False
            self.update()
        elif not self._dim_placing_offset:
            if math.hypot(pt[0] - self._dim_points[0][0], pt[1] - self._dim_points[0][1]) < 0.5:
                return
            self._dim_points.append(pt)
            self._dim_anchors.append(self._make_anchor_for_point(pt, snap))
            self._dim_placing_offset = True
            self._dim_preview_offset = max(6.0, self.dim_font_size * 2.5)
            self._current_snap = None
            self.update()
        else:
            self._commit_distance_dim(self._dim_preview_offset)

    def _commit_distance_dim(self, offset_pt: float) -> None:
        dim = DimensionItem(
            id="D_" + uuid.uuid4().hex[:8],
            kind="distance",
            points=list(self._dim_points),
            offset_pt=offset_pt,
            color=self.dim_color,
            line_width=self.dim_line_width,
            font_size=self.dim_font_size,
            tick_style=self.dim_tick_style,
            unit=self.dim_unit,
            precision=self.dim_precision,
            scale_denom=self.dim_scale_denom,
            point_anchors=list(self._dim_anchors),
        )
        self.dimensions.append(dim)
        self._dim_points.clear()
        self._dim_anchors.clear()
        self._dim_placing_offset = False
        self._set_selected_dim(dim.id)
        self.dim_added.emit(dim.to_dict())
        self.dimensions_changed.emit()
        owner_id = dim.owner_layer_id()
        owner = self.layers_by_id().get(owner_id) if owner_id else None
        owner_suffix = f" [Linked to {owner.layer_name}]" if owner is not None else ""
        self.status_message.emit(f"Added Dimension: {dim.format_value(self.get_ref_scale())}{owner_suffix}")
        self.update()

    def _finish_multi_dim(self) -> None:
        min_pts = 3 if self.tool == "dim_area" else 2
        if len(self._dim_points) < min_pts:
            self._dim_points.clear()
            self._dim_anchors.clear()
            self.update()
            return
        kind = "area" if self.tool == "dim_area" else "perimeter"
        dim = DimensionItem(
            id="D_" + uuid.uuid4().hex[:8],
            kind=kind,
            points=list(self._dim_points),
            color=self.dim_color,
            line_width=self.dim_line_width,
            font_size=self.dim_font_size,
            tick_style=self.dim_tick_style,
            unit=self.dim_unit,
            precision=self.dim_precision,
            scale_denom=self.dim_scale_denom,
            point_anchors=list(self._dim_anchors),
        )
        self.dimensions.append(dim)
        self._dim_points.clear()
        self._dim_anchors.clear()
        self._set_selected_dim(dim.id)
        self.dim_added.emit(dim.to_dict())
        self.dimensions_changed.emit()
        owner_id = dim.owner_layer_id()
        owner = self.layers_by_id().get(owner_id) if owner_id else None
        owner_suffix = f" [Linked to {owner.layer_name}]" if owner is not None else ""
        self.status_message.emit(f"Added {kind.title()}: {dim.format_value(self.get_ref_scale())}{owner_suffix}")
        self.update()

    def _handle_calibrate_click(self, pt: Tuple[float, float]) -> None:
        if not self._dim_points:
            self._dim_points = [pt]
            active = self.get_active_layer() or self.get_ref_layer()
            aname = active.layer_name if active else "layer"
            self.status_message.emit(
                f"Scale 2-Pt ('{aname}'): Point 1 picked — Pick Point 2 (Hold Shift for Ortho H/V · Esc to cancel)."
            )
            self.update()
        else:
            p1 = self._dim_points[0]
            dist_pt = math.hypot(pt[0] - p1[0], pt[1] - p1[1])
            self._dim_points.clear()
            self.update()
            if dist_pt > 0.5:
                self.calibration_picked.emit(p1[0], p1[1], pt[0], pt[1])
            else:
                self.status_message.emit("Scale 2-Pt cancelled: points are too close together.")

    def delete_selected_dimension(self) -> None:
        if not self.selected_dim_id:
            return
        target = self.get_selected_dim()
        if target is None:
            return
        deleted_dict = target.to_dict()
        self.dimensions[:] = [d for d in self.dimensions if d.id != self.selected_dim_id]
        self._set_selected_dim(None)
        self.dim_deleted.emit(deleted_dict)
        self.dimensions_changed.emit()
        self.status_message.emit("Deleted selected measurement.")
        self.update()

    def delete_selected_note(self) -> None:
        if not self.selected_note_id:
            return
        self.text_notes[:] = [n for n in self.text_notes if n.id != self.selected_note_id]
        self._set_selected_note(None)
        self.status_message.emit("Deleted selected text note.")
        self.update()

    # --- Painting ---

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        painter.fillRect(self.rect(), QColor("#cbd5e1"))

        if not self.layers:
            painter.setPen(QColor("#475569"))
            painter.setFont(QFont("Segoe UI", 12))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "Add 2 or more PDF drawings to start overlaying\n"
                "(Scroll to Zoom • Drag to Pan • Use Align & Measurement tools on toolbar)",
            )
            return

        sw, sh = self.get_sheet_size()
        ref_scale = self.get_ref_scale()
        by_id = self.layers_by_id()
        # Ensure all layer-anchored dims reflect any latest transform (<0.3ms for 200 dims)
        for dim in self.dimensions:
            dim.sync_from_layers(by_id, ref_scale)

        painter.save()
        painter.translate(self.pan_x, self.pan_y)
        painter.scale(self.zoom, self.zoom)

        # Drop shadow & white Reference Sheet paper
        shadow_off = 5.0 / max(0.2, self.zoom)
        painter.fillRect(QRectF(shadow_off, shadow_off, sw, sh), QColor(0, 0, 0, 45))
        painter.fillRect(QRectF(0, 0, sw, sh), Qt.GlobalColor.white)

        # Composite visible PDF layers with Multiply or Darken
        comp_mode = (
            QPainter.CompositionMode.CompositionMode_Multiply
            if self.blend_mode == "multiply"
            else QPainter.CompositionMode.CompositionMode_Darken
        )
        painter.setCompositionMode(comp_mode)

        for layer in self.layers:
            if not layer.visible:
                continue
            cached = self._layer_images.get(layer.id)
            if cached is None:
                continue
            qimg = cached[0]
            eff = layer.effective_scale(ref_scale)
            painter.save()
            painter.translate(layer.dx_mm * PT_PER_MM, layer.dy_mm * PT_PER_MM)
            painter.rotate(layer.rotation_deg)
            painter.scale(eff, eff)
            if layer.flip_h:
                painter.translate(layer.page_width_pt, 0.0)
                painter.scale(-1.0, 1.0)
            if layer.flip_v:
                painter.translate(0.0, layer.page_height_pt)
                painter.scale(1.0, -1.0)
            if layer.has_clip():
                cpath = QPainterPath()
                cpath.moveTo(layer.clip_polygon[0][0], layer.clip_polygon[0][1])
                for cpx, cpy in layer.clip_polygon[1:]:
                    cpath.lineTo(cpx, cpy)
                cpath.closeSubpath()
                painter.setClipPath(cpath, Qt.ClipOperation.IntersectClip)
            # Map rendered pixmap directly to exact PDF page rect to eliminate fractional pixel drift vs OSNAP
            painter.drawImage(QRectF(0.0, 0.0, layer.page_width_pt, layer.page_height_pt), qimg)
            painter.restore()

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        # Sheet border outline
        border_pen = QPen(QColor("#64748b"), 1.0 / max(0.05, self.zoom))
        painter.setPen(border_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(0, 0, sw, sh))

        # Subtle dashed XCLIP boundary frame for active or selected clipped layers (screen-only, never exported)
        inv_z_clip = 1.0 / max(0.05, self.zoom)
        for layer in self.layers:
            if not layer.visible or not layer.has_clip():
                continue
            is_sel_clip = (layer.id == self.selected_clip_layer_id)
            is_act_clip = (layer.id == self.active_layer_id)
            if not (is_sel_clip or is_act_clip):
                continue
            s_poly = layer.clip_sheet_polygon(ref_scale)
            if len(s_poly) >= 3:
                qpoly = QPolygonF([QPointF(px, py) for px, py in s_poly])
                c_col = QColor("#0284c7") if is_sel_clip else QColor(2, 132, 199, 150)
                c_pen = QPen(c_col, (1.6 if is_sel_clip else 1.1) * inv_z_clip, Qt.PenStyle.DashLine)
                painter.setPen(c_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(qpoly)

        # Active layer subtle dashed frame during Align / Move / Crop
        active = self.get_active_layer()
        if active is not None and active.visible and self.tool != "pan":
            painter.save()
            painter.translate(active.dx_mm * PT_PER_MM, active.dy_mm * PT_PER_MM)
            painter.rotate(active.rotation_deg)
            eff = active.effective_scale(ref_scale)
            pen_box = QPen(QColor("#2563eb"), 1.1 / max(0.05, self.zoom), Qt.PenStyle.DashLine)
            painter.setPen(pen_box)
            painter.drawRect(QRectF(0, 0, active.page_width_pt * eff, active.page_height_pt * eff))
            painter.restore()

        # Draw visible committed Dimensions (dims anchored to hidden layers or hidden child Dim layers are hidden)
        for dim in self.dimensions:
            if not dim.is_visible_for_layers(by_id):
                continue
            self._paint_dimension(painter, dim, ref_scale, is_selected=(dim.id == self.selected_dim_id))

        # Draw committed Quick Text Notes
        for note in self.text_notes:
            self._paint_text_note(painter, note, is_selected=(note.id == self.selected_note_id))

        # Draw active tool overlays
        self._paint_active_tool_overlay(painter, ref_scale)

        painter.restore()

        # Draw crisp screen-space handles for selected measurement & selected XCLIP boundary
        self._paint_selected_dim_handles(painter)
        self._paint_selected_clip_handles(painter)

        # Draw Construction Grid detection preview overlay when Auto-Grid dialog is open
        if self._grid_overlay is not None:
            self._paint_grid_overlay(painter, ref_scale)

        # Draw crisp screen-space Scale 2-Pt measurement & Ortho H/V badge
        self._paint_scale_2pt_hud(painter, ref_scale)

        # Draw crisp OSNAP marker
        self._paint_snap_marker(painter)

        # Draw HUD
        self._paint_hud(painter, sw, sh, ref_scale)

    def _paint_dimension(
        self,
        painter: QPainter,
        dim: DimensionItem,
        ref_scale: float,
        is_selected: bool = False,
        is_preview: bool = False,
    ) -> None:
        col = QColor("#2563eb") if is_selected else QColor(dim.color)
        if is_preview:
            col.setAlpha(210)

        lw = max(0.15, float(dim.line_width))
        pen = QPen(col, lw * (1.15 if is_selected else 1.0))
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        if is_preview:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)

        fs = max(1.0, float(dim.font_size))
        font = QFont("Segoe UI")
        font.setPointSizeF(fs)
        font.setBold(True)
        font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
        painter.setFont(font)
        label = dim.format_value(ref_scale)

        if dim.kind == "distance" and len(dim.points) >= 2:
            geom = _distance_dim_geometry(dim)
            if geom is None:
                return
            d1_t, d2_t, (ux, uy), (nx, ny) = geom
            p1, p2 = dim.points[0], dim.points[1]
            d1 = QPointF(*d1_t)
            d2 = QPointF(*d2_t)

            off = dim.offset_pt
            sign = 1.0 if off >= 0 else -1.0
            gap = min(3.0, max(0.5, fs * 0.4)) * sign
            over = min(4.0, max(0.8, fs * 0.55)) * sign

            # Extension lines
            if abs(off) > abs(gap) + 0.4:
                ext_pen = QPen(col, lw * 0.75)
                ext_pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setPen(ext_pen)
                painter.drawLine(
                    QPointF(p1[0] + nx * gap, p1[1] + ny * gap),
                    QPointF(d1.x() + nx * over, d1.y() + ny * over),
                )
                painter.drawLine(
                    QPointF(p2[0] + nx * gap, p2[1] + ny * gap),
                    QPointF(d2.x() + nx * over, d2.y() + ny * over),
                )

            # Subtle origin dots at exact snapped anchor points p1, p2
            if abs(off) > 0.5:
                dot_r = max(0.4, lw * 0.95)
                painter.setBrush(QBrush(col))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(p1[0], p1[1]), dot_r, dot_r)
                painter.drawEllipse(QPointF(p2[0], p2[1]), dot_r, dot_r)
                painter.setBrush(Qt.BrushStyle.NoBrush)

            # Dimension line
            painter.setPen(pen)
            painter.drawLine(d1, d2)

            # Ticks or Arrows scaled proportionally to BOTH font_size and line_width!
            tick_sz = max(0.8, fs * 0.42, lw * 3.0)
            if dim.tick_style == "arrow":
                aw = max(tick_sz * 1.45, lw * 5.2)
                ah = max(tick_sz * 0.45, lw * 1.9)
                painter.setBrush(QBrush(col))
                painter.setPen(Qt.PenStyle.NoPen)
                a1 = QPolygonF([
                    d1,
                    QPointF(d1.x() + ux * aw + nx * ah, d1.y() + uy * aw + ny * ah),
                    QPointF(d1.x() + ux * aw - nx * ah, d1.y() + uy * aw - ny * ah),
                ])
                a2 = QPolygonF([
                    d2,
                    QPointF(d2.x() - ux * aw + nx * ah, d2.y() - uy * aw + ny * ah),
                    QPointF(d2.x() - ux * aw - nx * ah, d2.y() - uy * aw - ny * ah),
                ])
                painter.drawPolygon(a1)
                painter.drawPolygon(a2)
                painter.setBrush(Qt.BrushStyle.NoBrush)
            else:
                tx = (ux + nx) * 0.7071 * tick_sz
                ty = (uy + ny) * 0.7071 * tick_sz
                tick_pen = QPen(col, lw * 1.3)
                painter.setPen(tick_pen)
                painter.drawLine(QPointF(d1.x() - tx, d1.y() - ty), QPointF(d1.x() + tx, d1.y() + ty))
                painter.drawLine(QPointF(d2.x() - tx, d2.y() - ty), QPointF(d2.x() + tx, d2.y() + ty))

            mid_x = (d1.x() + d2.x()) * 0.5 + nx * (fs * 0.75)
            mid_y = (d1.y() + d2.y()) * 0.5 + ny * (fs * 0.75)
            self._draw_label_pill(painter, mid_x, mid_y, label, col, font, fs)

        elif dim.kind == "perimeter" and len(dim.points) >= 2:
            path = QPainterPath()
            path.moveTo(dim.points[0][0], dim.points[0][1])
            for px, py in dim.points[1:]:
                path.lineTo(px, py)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

            painter.setBrush(QBrush(col))
            r = max(0.5, lw * 1.4)
            for px, py in dim.points:
                painter.drawEllipse(QPointF(px, py), r, r)

            small_fs = max(1.0, fs * 0.85)
            small_font = QFont(font)
            small_font.setPointSizeF(small_fs)
            small_font.setBold(False)
            for i in range(len(dim.points) - 1):
                a, b = dim.points[i], dim.points[i + 1]
                if math.hypot(b[0] - a[0], b[1] - a[1]) * self.zoom > 42:
                    seg_lbl = dim.format_segment(a, b, ref_scale)
                    self._draw_label_pill(painter, (a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5, seg_lbl, col, small_font, small_fs)

            last = dim.points[-1]
            self._draw_label_pill(painter, last[0] + fs * 1.5, last[1] - fs, f"P = {label}", col, font, fs, border=True)

        elif dim.kind == "area" and len(dim.points) >= 3:
            poly = QPolygonF([QPointF(px, py) for px, py in dim.points])
            fill_col = QColor(col)
            fill_col.setAlpha(38)
            painter.setBrush(QBrush(fill_col))
            painter.drawPolygon(poly)

            cx = sum(p[0] for p in dim.points) / len(dim.points)
            cy = sum(p[1] for p in dim.points) / len(dim.points)
            self._draw_label_pill(painter, cx, cy, f"A = {label}", col, font, fs, border=True)

    def _draw_label_pill(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        text: str,
        color: QColor,
        font: QFont,
        fs: float,
        border: bool = False,
    ) -> None:
        painter.save()
        # Render text via 10x oversampled font scaled down by 0.1 so even 1.0pt-3.0pt text is razor-sharp!
        hi_scale = 10.0
        hi_font = QFont(font)
        hi_font.setPointSizeF(fs * hi_scale)
        fm = QFontMetricsF(hi_font)
        tw = fm.horizontalAdvance(text) / hi_scale
        th = fm.height() / hi_scale
        pad_x = max(0.5, fs * 0.35)
        pad_y = max(0.3, fs * 0.18)
        rect = QRectF(cx - tw * 0.5 - pad_x, cy - th * 0.5 - pad_y, tw + pad_x * 2, th + pad_y * 2)
        painter.setBrush(QColor(255, 255, 255, 232))
        painter.setPen(QPen(color, max(0.15, fs * 0.06)) if border else Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, max(0.4, fs * 0.2), max(0.4, fs * 0.2))

        painter.translate(cx, cy)
        painter.scale(1.0 / hi_scale, 1.0 / hi_scale)
        painter.setFont(hi_font)
        painter.setPen(color)
        hi_rect = QRectF(-tw * hi_scale * 0.5, -th * hi_scale * 0.5, tw * hi_scale, th * hi_scale)
        painter.drawText(hi_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def _paint_text_note(self, painter: QPainter, note: TextNoteItem, is_selected: bool = False) -> None:
        fs = max(1.0, float(note.font_size))
        rect = self._compute_text_note_rect(note)
        pad_x = max(1.5, fs * 0.45)
        pad_y = max(1.0, fs * 0.30)
        line_h = fs * 1.28

        painter.save()
        if note.fill_background:
            bg = QColor(note.bg_color)
            bg.setAlpha(int(round(max(10, min(100, note.bg_opacity)) * 2.55)))
            painter.setBrush(QBrush(bg))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)

        if note.show_border:
            pen = QPen(QColor(note.border_color), max(0.15, float(note.border_width)))
            painter.setPen(pen)
        else:
            painter.setPen(Qt.PenStyle.NoPen)

        if note.fill_background or note.show_border:
            painter.drawRect(rect)

        # Render multi-line text with 10x oversampling so even 1pt-4pt text is razor sharp
        hi = 10.0
        font = QFont(note.font_family or "Arial")
        font.setPointSizeF(fs * hi)
        font.setBold(note.bold)
        font.setItalic(note.italic)
        font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)

        painter.setPen(QColor(note.text_color))
        painter.setFont(font)
        lines = note.text.splitlines() or [""]
        painter.translate(note.x_pt + pad_x, note.y_pt + pad_y)
        painter.scale(1.0 / hi, 1.0 / hi)
        for li, ln in enumerate(lines):
            if not ln:
                continue
            y_pos = (li * line_h) * hi
            painter.drawText(QRectF(0, y_pos, (rect.width() - pad_x * 2 + fs) * hi, line_h * hi), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, ln)
        painter.restore()

        if is_selected:
            painter.save()
            sel_pen = QPen(QColor("#2563eb"), 1.2 / max(0.05, self.zoom), Qt.PenStyle.DashLine)
            painter.setPen(sel_pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            pad_sel = 2.0 / max(0.05, self.zoom)
            painter.drawRect(rect.adjusted(-pad_sel, -pad_sel, pad_sel, pad_sel))
            painter.restore()

    def _paint_selected_dim_handles(self, painter: QPainter) -> None:
        dim = self.get_selected_dim()
        if dim is None or self.tool != "pan" or not self.is_dim_visible(dim):
            return

        r = 4.0
        painter.setPen(QPen(QColor("#2563eb"), 1.6))
        painter.setBrush(QBrush(Qt.GlobalColor.white))
        for vx, vy in dim.points:
            sp = self.sheet_to_screen(vx, vy)
            painter.drawRect(QRectF(sp.x() - r, sp.y() - r, r * 2, r * 2))

        # Offset drag handle on midpoint of distance dimension line (diamond)
        if dim.kind == "distance":
            geom = _distance_dim_geometry(dim)
            if geom is not None:
                d1, d2, _, _ = geom
                mid_s = self.sheet_to_screen((d1[0] + d2[0]) * 0.5, (d1[1] + d2[1]) * 0.5)
                painter.setBrush(QBrush(QColor("#2563eb")))
                dia = QPolygonF([
                    QPointF(mid_s.x(), mid_s.y() - 5),
                    QPointF(mid_s.x() + 5, mid_s.y()),
                    QPointF(mid_s.x(), mid_s.y() + 5),
                    QPointF(mid_s.x() - 5, mid_s.y()),
                ])
                painter.drawPolygon(dia)

    def _paint_selected_clip_handles(self, painter: QPainter) -> None:
        if not self.selected_clip_layer_id:
            return
        layer = self.layers_by_id().get(self.selected_clip_layer_id)
        if layer is None or not layer.visible or not layer.has_clip():
            return
        ref_scale = self.get_ref_scale()
        s_poly = layer.clip_sheet_polygon(ref_scale)
        painter.setPen(QPen(QColor("#0284c7"), 1.6))
        painter.setBrush(QBrush(QColor("#ffffff")))
        for vx, vy in s_poly:
            sp = self.sheet_to_screen(vx, vy)
            painter.drawRect(QRectF(sp.x() - 4.0, sp.y() - 4.0, 8.0, 8.0))

    def _paint_active_tool_overlay(self, painter: QPainter, ref_scale: float) -> None:
        inv_z = 1.0 / max(0.05, self.zoom)
        cur_pt = self._effective_cursor_point(QApplication.keyboardModifiers())

        if self.tool == "crop_rect" and self._crop_rect_start_sheet is not None:
            p1 = self._crop_rect_start_sheet
            p2 = self._crop_rect_cur_sheet if self._crop_rect_cur_sheet is not None else cur_pt
            rx0, rx1 = min(p1[0], p2[0]), max(p1[0], p2[0])
            ry0, ry1 = min(p1[1], p2[1]), max(p1[1], p2[1])
            painter.setPen(QPen(QColor("#0284c7"), 1.8 * inv_z, Qt.PenStyle.DashLine))
            painter.setBrush(QBrush(QColor(14, 165, 233, 35)))
            painter.drawRect(QRectF(rx0, ry0, rx1 - rx0, ry1 - ry0))
            return

        if self.tool == "crop_poly" and self._crop_poly_pts:
            pts = list(self._crop_poly_pts) + [cur_pt]
            qpoly = QPolygonF([QPointF(px, py) for px, py in pts])
            painter.setPen(QPen(QColor("#0284c7"), 1.8 * inv_z, Qt.PenStyle.DashLine))
            painter.setBrush(QBrush(QColor(14, 165, 233, 35)))
            if len(pts) >= 3:
                painter.drawPolygon(qpoly)
            else:
                painter.drawPolyline(qpoly)
            for px, py in self._crop_poly_pts:
                self._draw_cross_pin(painter, px, py, QColor("#0284c7"), inv_z)
            return

        if self.tool == "align_1pt" and len(self._align_points) == 1:
            p1 = self._align_points[0]
            painter.setPen(QPen(QColor("#16a34a"), 1.6 * inv_z, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(p1[0], p1[1]), QPointF(cur_pt[0], cur_pt[1]))
            self._draw_cross_pin(painter, p1[0], p1[1], QColor("#16a34a"), inv_z)

        elif self.tool in ("align_axis_x", "align_axis_y") and len(self._align_points) == 1:
            p1 = self._align_points[0]
            sw, sh = self.get_sheet_size()
            painter.setPen(QPen(QColor("#d946ef"), 1.6 * inv_z, Qt.PenStyle.DashLine))
            if self.tool == "align_axis_x":
                painter.drawLine(QPointF(p1[0], -100), QPointF(p1[0], sh + 100))
                painter.setPen(QPen(QColor("#2563eb"), 1.6 * inv_z, Qt.PenStyle.DotLine))
                painter.drawLine(QPointF(cur_pt[0], -100), QPointF(cur_pt[0], sh + 100))
            else:
                painter.drawLine(QPointF(-100, p1[1]), QPointF(sw + 100, p1[1]))
                painter.setPen(QPen(QColor("#2563eb"), 1.6 * inv_z, Qt.PenStyle.DotLine))
                painter.drawLine(QPointF(-100, cur_pt[1]), QPointF(sw + 100, cur_pt[1]))

        elif self.tool == "align_2pt" and self._align_points:
            active = self.get_active_layer()
            if active is not None:
                s_pts = [active.local_to_sheet(p[0], p[1], ref_scale) for p in self._align_points[:2]]
                for p in s_pts:
                    self._draw_cross_pin(painter, p[0], p[1], QColor("#e11d48"), inv_z)
                if len(s_pts) == 2:
                    painter.setPen(QPen(QColor("#e11d48"), 1.5 * inv_z, Qt.PenStyle.DashLine))
                    painter.drawLine(QPointF(*s_pts[0]), QPointF(*s_pts[1]))
                if len(self._align_points) == 3:
                    t1 = self._align_points[2]
                    self._draw_cross_pin(painter, t1[0], t1[1], QColor("#16a34a"), inv_z)
                    painter.setPen(QPen(QColor("#16a34a"), 1.5 * inv_z, Qt.PenStyle.DashLine))
                    painter.drawLine(QPointF(*t1), QPointF(*cur_pt))

        elif self.tool == "dim_distance" and self._dim_points:
            pts = [self._dim_points[0], cur_pt] if not self._dim_placing_offset else list(self._dim_points)
            off = 0.0 if not self._dim_placing_offset else self._dim_preview_offset
            temp = DimensionItem(
                id="preview",
                kind="distance",
                points=pts,
                offset_pt=off,
                color=self.dim_color,
                line_width=self.dim_line_width,
                font_size=self.dim_font_size,
                tick_style=self.dim_tick_style,
                unit=self.dim_unit,
                precision=self.dim_precision,
                scale_denom=self.dim_scale_denom,
            )
            self._paint_dimension(painter, temp, ref_scale, is_preview=True)

        elif self.tool in ("dim_perimeter", "dim_area") and self._dim_points:
            pts = list(self._dim_points) + [cur_pt]
            temp = DimensionItem(
                id="preview",
                kind="area" if self.tool == "dim_area" else "perimeter",
                points=pts,
                color=self.dim_color,
                line_width=self.dim_line_width,
                font_size=self.dim_font_size,
                tick_style=self.dim_tick_style,
                unit=self.dim_unit,
                precision=self.dim_precision,
                scale_denom=self.dim_scale_denom,
            )
            self._paint_dimension(painter, temp, ref_scale, is_preview=True)

        elif self.tool == "calibrate_scale" and len(self._dim_points) == 1:
            p1 = self._dim_points[0]
            mods = QApplication.keyboardModifiers()
            shift_held = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            line_col = QColor("#f59e0b") if shift_held else QColor("#0284c7")
            if shift_held:
                # Subtle infinite Ortho H/V guide line through Point 1
                sw, sh = self.get_sheet_size()
                guide_pen = QPen(QColor(245, 158, 11, 120), 1.0 * inv_z, Qt.PenStyle.DotLine)
                painter.setPen(guide_pen)
                if abs(cur_pt[0] - p1[0]) >= abs(cur_pt[1] - p1[1]):
                    painter.drawLine(QPointF(-200.0, p1[1]), QPointF(sw + 200.0, p1[1]))
                else:
                    painter.drawLine(QPointF(p1[0], -200.0), QPointF(p1[0], sh + 200.0))
            painter.setPen(QPen(line_col, 2.0 * inv_z, Qt.PenStyle.SolidLine if shift_held else Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(*p1), QPointF(*cur_pt))
            self._draw_cross_pin(painter, p1[0], p1[1], QColor("#0284c7"), inv_z)
            self._draw_cross_pin(painter, cur_pt[0], cur_pt[1], line_col, inv_z)

        elif self._calib_preview_pts is not None:
            p1, p2 = self._calib_preview_pts
            painter.setPen(QPen(QColor("#0284c7"), 2.2 * inv_z, Qt.PenStyle.SolidLine))
            painter.drawLine(QPointF(*p1), QPointF(*p2))
            self._draw_cross_pin(painter, p1[0], p1[1], QColor("#0284c7"), inv_z)
            self._draw_cross_pin(painter, p2[0], p2[1], QColor("#10b981"), inv_z)

    def _draw_cross_pin(self, painter: QPainter, x: float, y: float, color: QColor, inv_z: float) -> None:
        r = 6.0 * inv_z
        painter.setPen(QPen(color, 1.8 * inv_z))
        painter.drawLine(QPointF(x - r, y), QPointF(x + r, y))
        painter.drawLine(QPointF(x, y - r), QPointF(x, y + r))
        painter.drawEllipse(QPointF(x, y), r * 0.65, r * 0.65)

    def _paint_scale_2pt_hud(self, painter: QPainter, ref_scale: float) -> None:
        """Screen-space pill displaying live native paper mm & ORTHO H/V badge during Scale 2-Pt."""
        p1: Optional[Tuple[float, float]] = None
        p2: Optional[Tuple[float, float]] = None
        ortho_axis: Optional[str] = None

        if self._calib_preview_pts is not None:
            p1, p2 = self._calib_preview_pts
        elif self.tool == "calibrate_scale" and len(self._dim_points) == 1:
            p1 = self._dim_points[0]
            mods = QApplication.keyboardModifiers()
            raw_pt = (
                (self._current_snap.sheet_x, self._current_snap.sheet_y)
                if self._current_snap is not None
                else self._cursor_sheet
            )
            if mods & Qt.KeyboardModifier.ShiftModifier:
                p2, ortho_axis = _apply_ortho_hv(p1, raw_pt)
            else:
                p2 = raw_pt
        else:
            return

        if p1 is None or p2 is None:
            return

        target = self.get_active_layer() or self.get_ref_layer()
        if target is not None:
            lp1 = target.sheet_to_local(p1[0], p1[1], ref_scale)
            lp2 = target.sheet_to_local(p2[0], p2[1], ref_scale)
            paper_mm = math.hypot(lp2[0] - lp1[0], lp2[1] - lp1[1]) * MM_PER_PT
        else:
            paper_mm = math.hypot(p2[0] - p1[0], p2[1] - p1[1]) * MM_PER_PT

        sp1 = self.sheet_to_screen(p1[0], p1[1])
        sp2 = self.sheet_to_screen(p2[0], p2[1])
        mx = (sp1.x() + sp2.x()) * 0.5
        my = (sp1.y() + sp2.y()) * 0.5 - 20.0

        label = f"{paper_mm:.2f} mm"
        if ortho_axis:
            label = f"{label}  ·  ORTHO {ortho_axis}"

        painter.save()
        font = QFont("Consolas", 9, QFont.Weight.Bold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(label) + 16
        th = fm.height() + 8
        pill = QRectF(mx - tw * 0.5, my - th * 0.5, tw, th)
        border_col = QColor("#f59e0b") if ortho_axis else QColor("#38bdf8")
        painter.setBrush(QColor(15, 23, 42, 230))
        painter.setPen(QPen(border_col, 1.3))
        painter.drawRoundedRect(pill, 6, 6)
        painter.setPen(QColor("#fef3c7") if ortho_axis else QColor("#e0f2fe"))
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()

    def _paint_grid_overlay(self, painter: QPainter, ref_scale: float) -> None:
        if self._grid_overlay is None:
            return
        result, layer = self._grid_overlay
        if not result.grids:
            return
        painter.save()
        grid_pen = QPen(QColor(16, 185, 129, 190), 1.4, Qt.PenStyle.DashDotLine)
        bay_pen = QPen(QColor(34, 197, 94, 230), 2.2, Qt.PenStyle.SolidLine)
        painter.setFont(QFont("Consolas", 8, QFont.Weight.Bold))

        for g in result.grids:
            painter.setPen(grid_pen)
            if g.orientation == "V":
                p0s = layer.local_to_sheet(g.coord_pt, g.span_min_pt, ref_scale)
                p1s = layer.local_to_sheet(g.coord_pt, g.span_max_pt, ref_scale)
            else:
                p0s = layer.local_to_sheet(g.span_min_pt, g.coord_pt, ref_scale)
                p1s = layer.local_to_sheet(g.span_max_pt, g.coord_pt, ref_scale)
            sp0 = self.sheet_to_screen(*p0s)
            sp1 = self.sheet_to_screen(*p1s)
            painter.drawLine(sp0, sp1)

            if g.bubble_center is not None:
                bs = layer.local_to_sheet(g.bubble_center[0], g.bubble_center[1], ref_scale)
                bp = self.sheet_to_screen(*bs)
            else:
                bp = sp0
            pill_w = max(28.0, len(g.label) * 7.5 + 12.0)
            pill = QRectF(bp.x() - pill_w * 0.5, bp.y() - 10.0, pill_w, 19.0)
            painter.setBrush(QColor(15, 36, 30, 225))
            painter.setPen(QPen(QColor("#10b981"), 1.2))
            painter.drawRoundedRect(pill, 6, 6)
            painter.setPen(QColor("#6ee7b7"))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, g.label)

        for bay in result.bays:
            painter.setPen(bay_pen)
            if bay.orientation == "V":
                y_w = bay.dim_pos_pt[1]
                a_s = layer.local_to_sheet(bay.coord_a_pt, y_w, ref_scale)
                b_s = layer.local_to_sheet(bay.coord_b_pt, y_w, ref_scale)
            else:
                x_w = bay.dim_pos_pt[0]
                a_s = layer.local_to_sheet(x_w, bay.coord_a_pt, ref_scale)
                b_s = layer.local_to_sheet(x_w, bay.coord_b_pt, ref_scale)
            sa = self.sheet_to_screen(*a_s)
            sb = self.sheet_to_screen(*b_s)
            painter.drawLine(sa, sb)
            painter.setBrush(QColor("#22c55e"))
            painter.setPen(QPen(Qt.GlobalColor.white, 1.2))
            painter.drawEllipse(sa, 3.8, 3.8)
            painter.drawEllipse(sb, 3.8, 3.8)

            mx = 0.5 * (sa.x() + sb.x())
            my = 0.5 * (sa.y() + sb.y())
            tag = f"{bay.grid_a}↔{bay.grid_b}: {bay.raw_text}"
            tw = max(76.0, len(tag) * 6.5 + 14.0)
            rect = QRectF(mx - tw * 0.5, my - 22.0, tw, 18.0)
            painter.setBrush(QColor(20, 42, 30, 235))
            painter.setPen(QPen(QColor("#22c55e"), 1.2))
            painter.drawRoundedRect(rect, 6, 6)
            painter.setPen(QColor("#86efac"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, tag)
        painter.restore()

    def _paint_snap_marker(self, painter: QPainter) -> None:
        snap = self._current_snap
        if snap is None:
            return
        if self.tool == "drag_layer" or (
            self.tool == "pan" and self._dim_drag_mode != "vertex" and not self._dragging_clip_layer_id
        ):
            return

        if snap.axis_segment_sheet is not None and self.tool in ("align_axis_x", "align_axis_y"):
            p1 = self.sheet_to_screen(*snap.axis_segment_sheet[0])
            p2 = self.sheet_to_screen(*snap.axis_segment_sheet[1])
            painter.setPen(QPen(QColor("#d946ef"), 2.2))
            painter.drawLine(p1, p2)

        sp = self.sheet_to_screen(snap.sheet_x, snap.sheet_y)
        cx, cy = sp.x(), sp.y()

        colors = {
            "INT": QColor("#16a34a"),
            "END": QColor("#ea580c"),
            "QUA": QColor("#16a34a"),
            "CEN": QColor("#16a34a"),
            "MID": QColor("#0891b2"),
            "PER": QColor("#22c55e"),
            "GRID": QColor("#10b981"),
            "AXIS": QColor("#d946ef"),
            "NEA": QColor("#7c3aed"),
        }
        col = colors.get(snap.kind, QColor("#16a34a"))
        painter.setPen(QPen(col, 1.9))
        painter.setBrush(Qt.BrushStyle.NoBrush)

        s = 6.5
        if snap.kind == "INT":
            painter.drawLine(QPointF(cx - s, cy - s), QPointF(cx + s, cy + s))
            painter.drawLine(QPointF(cx - s, cy + s), QPointF(cx + s, cy - s))
        elif snap.kind == "END":
            painter.drawRect(QRectF(cx - s, cy - s, s * 2, s * 2))
        elif snap.kind == "MID":
            tri = QPolygonF([QPointF(cx, cy - s), QPointF(cx - s, cy + s), QPointF(cx + s, cy + s)])
            painter.drawPolygon(tri)
        elif snap.kind == "QUA":
            dia = QPolygonF([QPointF(cx, cy - s - 1), QPointF(cx + s + 1, cy), QPointF(cx, cy + s + 1), QPointF(cx - s - 1, cy)])
            painter.drawPolygon(dia)
        elif snap.kind == "CEN":
            painter.drawEllipse(QPointF(cx, cy), s, s)
            painter.setBrush(col)
            painter.drawEllipse(QPointF(cx, cy), 1.8, 1.8)
            painter.setBrush(Qt.BrushStyle.NoBrush)
        elif snap.kind == "PER":
            painter.drawLine(QPointF(cx - s, cy - s), QPointF(cx - s, cy + s))
            painter.drawLine(QPointF(cx - s, cy + s), QPointF(cx + s, cy + s))
            painter.drawLine(QPointF(cx - s, cy), QPointF(cx, cy))
            painter.drawLine(QPointF(cx, cy), QPointF(cx, cy + s))
        elif snap.kind == "GRID":
            dia = QPolygonF([QPointF(cx, cy - s), QPointF(cx + s, cy), QPointF(cx, cy + s), QPointF(cx - s, cy)])
            painter.drawPolygon(dia)
            painter.drawRect(QRectF(cx - 2.3, cy - 2.3, 4.6, 4.6))
        else:
            dia = QPolygonF([QPointF(cx, cy - s), QPointF(cx + s, cy), QPointF(cx, cy + s), QPointF(cx - s, cy)])
            painter.drawPolygon(dia)

        if snap.kind == "GRID" and snap.label:
            tag = f"GRID: {snap.label}"
        elif snap.label:
            tag = f"{snap.kind} · {snap.label}"
        else:
            tag = snap.kind
        font = QFont("Segoe UI", 8, QFont.Weight.Bold)
        painter.setFont(font)
        fm = QFontMetricsF(font)
        tw = max(44.0, fm.horizontalAdvance(tag) + 12.0)
        rect = QRectF(cx + 10, cy - 16, tw, 17)
        painter.fillRect(rect, QColor(17, 24, 39, 215))
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, tag)

    def _paint_hud(self, painter: QPainter, sw: float, sh: float, ref_scale: float) -> None:
        instr = self._get_tool_instruction()
        if instr:
            font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = QFontMetricsF(font)
            tw = fm.horizontalAdvance(instr) + 24
            banner = QRectF((self.width() - tw) * 0.5, 10, tw, 28)
            painter.setBrush(QColor(15, 23, 42, 220))
            painter.setPen(QPen(QColor("#38bdf8"), 1.0))
            painter.drawRoundedRect(banner, 6, 6)
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(banner, Qt.AlignmentFlag.AlignCenter, instr)

        cx_mm = self._cursor_sheet[0] * MM_PER_PT
        cy_mm = self._cursor_sheet[1] * MM_PER_PT
        dim_sc_str = f"1:{self.dim_scale_denom:g}" if self.dim_scale_denom else f"Auto (1:{ref_scale:g})"
        if self._current_snap:
            snap_layer = self.layers_by_id().get(self._current_snap.layer_id)
            lname = f" [{snap_layer.layer_name}]" if snap_layer is not None else ""
            snap_str = f" | OSNAP: {self._current_snap.kind}{lname}"
        else:
            snap_str = " | OSNAP: ON" if self.osnap_enabled else " | OSNAP: OFF"
        hud = (
            f"Sheet: {sw * MM_PER_PT:.0f}×{sh * MM_PER_PT:.0f} mm (Ref 1:{ref_scale:g}) | "
            f"Dim Scale: {dim_sc_str} | Zoom: {self.zoom * 100:.0f}% | "
            f"Cursor: {cx_mm:.1f}, {cy_mm:.1f} mm{snap_str}"
        )
        font2 = QFont("Segoe UI", 8)
        painter.setFont(font2)
        fm2 = QFontMetricsF(font2)
        hw = fm2.horizontalAdvance(hud) + 18
        pill = QRectF(self.width() - hw - 10, self.height() - 30, hw, 22)
        painter.setBrush(QColor(15, 23, 42, 195))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(pill, 4, 4)
        painter.setPen(Qt.GlobalColor.white)
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, hud)
