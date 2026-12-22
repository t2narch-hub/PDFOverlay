from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Dict, List, Optional, Tuple

PT_PER_MM: float = 72.0 / 25.4
MM_PER_PT: float = 25.4 / 72.0

DEFAULT_COLORS: List[str] = [
    "#e52521",  # Red
    "#0066ff",  # Blue
    "#00a651",  # Green
    "#ff8800",  # Orange
    "#9b26af",  # Purple
    "#00acc1",  # Cyan
    "#e91e63",  # Magenta
    "#795548",  # Brown
    "#222222",  # Dark Gray
]

STANDARD_SCALES: List[float] = [
    1, 5, 10, 20, 25, 30, 50, 75, 100, 125, 150, 200, 250, 300, 400, 500, 750, 1000, 2000, 5000
]


def hex_to_rgb_tuple(hex_color: str) -> Tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return (229, 37, 33)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def hex_to_rgb_norm(hex_color: str) -> Tuple[float, float, float]:
    r, g, b = hex_to_rgb_tuple(hex_color)
    return (r / 255.0, g / 255.0, b / 255.0)


@dataclass
class LayerModel:
    id: str
    file_path: str
    base_name: str
    layer_name: str
    page_num: int  # 0-based index
    page_count: int
    page_width_pt: float
    page_height_pt: float
    visible: bool = True
    dim_visible: bool = True
    locked: bool = False
    is_reference: bool = False
    color: str = "#e52521"
    keep_original_color: bool = False
    opacity: int = 100  # 10..100
    drawing_scale: float = 100.0  # denominator N for 1:N
    manual_scale_pct: float = 100.0  # fine scale adjustment (%)
    rotation_deg: float = 0.0  # clockwise degrees
    flip_h: bool = False  # mirror horizontally (left <-> right)
    flip_v: bool = False  # mirror vertically (top <-> bottom)
    dx_mm: float = 0.0
    dy_mm: float = 0.0
    # XCLIP non-destructive crop boundary in local PDF page coordinates [(px, py), ...] (empty = unclipped)
    clip_polygon: List[Tuple[float, float]] = field(default_factory=list)
    clip_is_rect: bool = False

    def has_clip(self) -> bool:
        return len(self.clip_polygon) >= 3

    def point_in_clip_local(self, px: float, py: float, margin: float = 0.5) -> bool:
        """Return True if layer has no clip OR (px, py) lies inside/on clip_polygon (ray-casting)."""
        poly = self.clip_polygon
        n = len(poly)
        if n < 3:
            return True
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        if px < min(xs) - margin or px > max(xs) + margin or py < min(ys) - margin or py > max(ys) + margin:
            return False
        # Edge proximity tolerance so points lying directly on clip border remain snappable
        m2 = margin * margin
        inside = False
        j = n - 1
        for i in range(n):
            xi, yi = poly[i]
            xj, yj = poly[j]
            dx = xj - xi
            dy = yj - yi
            seg_len2 = dx * dx + dy * dy
            if seg_len2 > 1e-12:
                t = max(0.0, min(1.0, ((px - xi) * dx + (py - yi) * dy) / seg_len2))
                cx = xi + t * dx
                cy = yi + t * dy
                if (px - cx) ** 2 + (py - cy) ** 2 <= m2:
                    return True
            if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi + 1e-18) + xi):
                inside = not inside
            j = i
        return inside

    def clip_sheet_polygon(self, ref_drawing_scale: float) -> List[Tuple[float, float]]:
        return [self.local_to_sheet(px, py, ref_drawing_scale) for px, py in self.clip_polygon]

    def clip_snapshot(self) -> Dict[str, Any]:
        return {
            "clip_polygon": [(float(x), float(y)) for x, y in self.clip_polygon],
            "clip_is_rect": bool(self.clip_is_rect),
        }

    def restore_clip(self, snap: Dict[str, Any]) -> None:
        self.clip_polygon = [(float(p[0]), float(p[1])) for p in snap.get("clip_polygon", [])]
        self.clip_is_rect = bool(snap.get("clip_is_rect", False))

    def effective_scale(self, ref_drawing_scale: float) -> float:
        """
        Compute scale factor of this layer on the reference sheet.
        Example: Ref is 1:100, this layer is 1:50 -> drawn 2x larger on paper,
        so scale by 50 / 100 = 0.50 to match Ref 1:100.
        """
        ref_s = max(1e-6, float(ref_drawing_scale))
        layer_s = max(1e-6, float(self.drawing_scale))
        return (layer_s / ref_s) * (max(0.01, float(self.manual_scale_pct)) / 100.0)

    def local_to_sheet(self, px: float, py: float, ref_drawing_scale: float) -> Tuple[float, float]:
        lx = (self.page_width_pt - px) if self.flip_h else px
        ly = (self.page_height_pt - py) if self.flip_v else py
        s = self.effective_scale(ref_drawing_scale)
        rad = math.radians(self.rotation_deg)
        c = math.cos(rad)
        sn = math.sin(rad)
        sx = s * (c * lx - sn * ly) + self.dx_mm * PT_PER_MM
        sy = s * (sn * lx + c * ly) + self.dy_mm * PT_PER_MM
        return (sx, sy)

    def sheet_to_local(self, sx: float, sy: float, ref_drawing_scale: float) -> Tuple[float, float]:
        s = max(1e-9, self.effective_scale(ref_drawing_scale))
        rx = (sx - self.dx_mm * PT_PER_MM) / s
        ry = (sy - self.dy_mm * PT_PER_MM) / s
        rad = math.radians(self.rotation_deg)
        c = math.cos(rad)
        sn = math.sin(rad)
        lx = c * rx + sn * ry
        ly = -sn * rx + c * ry
        px = (self.page_width_pt - lx) if self.flip_h else lx
        py = (self.page_height_pt - ly) if self.flip_v else ly
        return (px, py)

    def sheet_bbox(self, ref_drawing_scale: float) -> Tuple[float, float, float, float]:
        corners = [
            self.local_to_sheet(0.0, 0.0, ref_drawing_scale),
            self.local_to_sheet(self.page_width_pt, 0.0, ref_drawing_scale),
            self.local_to_sheet(self.page_width_pt, self.page_height_pt, ref_drawing_scale),
            self.local_to_sheet(0.0, self.page_height_pt, ref_drawing_scale),
        ]
        xs = [p[0] for p in corners]
        ys = [p[1] for p in corners]
        return (min(xs), min(ys), max(xs), max(ys))

    def transform_snapshot(self) -> Dict[str, Any]:
        return {
            "drawing_scale": self.drawing_scale,
            "manual_scale_pct": self.manual_scale_pct,
            "rotation_deg": self.rotation_deg,
            "flip_h": self.flip_h,
            "flip_v": self.flip_v,
            "dx_mm": self.dx_mm,
            "dy_mm": self.dy_mm,
        }

    def restore_transform(self, snap: Dict[str, Any]) -> None:
        self.drawing_scale = float(snap["drawing_scale"])
        self.manual_scale_pct = float(snap["manual_scale_pct"])
        self.rotation_deg = float(snap["rotation_deg"])
        self.flip_h = bool(snap.get("flip_h", False))
        self.flip_v = bool(snap.get("flip_v", False))
        self.dx_mm = float(snap["dx_mm"])
        self.dy_mm = float(snap["dy_mm"])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "file_path": self.file_path,
            "base_name": self.base_name,
            "layer_name": self.layer_name,
            "page_num": self.page_num,
            "page_count": self.page_count,
            "page_width_pt": self.page_width_pt,
            "page_height_pt": self.page_height_pt,
            "visible": self.visible,
            "dim_visible": self.dim_visible,
            "locked": self.locked,
            "is_reference": self.is_reference,
            "color": self.color,
            "keep_original_color": self.keep_original_color,
            "opacity": self.opacity,
            "drawing_scale": self.drawing_scale,
            "manual_scale_pct": self.manual_scale_pct,
            "rotation_deg": self.rotation_deg,
            "flip_h": self.flip_h,
            "flip_v": self.flip_v,
            "dx_mm": self.dx_mm,
            "dy_mm": self.dy_mm,
            "clip_polygon": [[float(x), float(y)] for x, y in self.clip_polygon],
            "clip_is_rect": bool(self.clip_is_rect),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LayerModel":
        raw_clip = data.get("clip_polygon", [])
        clip_pts = [(float(p[0]), float(p[1])) for p in raw_clip if isinstance(p, (list, tuple)) and len(p) >= 2]
        return cls(
            id=str(data["id"]),
            file_path=str(data["file_path"]),
            base_name=str(data["base_name"]),
            layer_name=str(data["layer_name"]),
            page_num=int(data["page_num"]),
            page_count=int(data["page_count"]),
            page_width_pt=float(data["page_width_pt"]),
            page_height_pt=float(data["page_height_pt"]),
            visible=bool(data.get("visible", True)),
            dim_visible=bool(data.get("dim_visible", True)),
            locked=bool(data.get("locked", False)),
            is_reference=bool(data.get("is_reference", False)),
            color=str(data.get("color", "#e52521")),
            keep_original_color=bool(data.get("keep_original_color", False)),
            opacity=int(data.get("opacity", 100)),
            drawing_scale=float(data.get("drawing_scale", 100.0)),
            manual_scale_pct=float(data.get("manual_scale_pct", 100.0)),
            rotation_deg=float(data.get("rotation_deg", 0.0)),
            flip_h=bool(data.get("flip_h", False)),
            flip_v=bool(data.get("flip_v", False)),
            dx_mm=float(data.get("dx_mm", 0.0)),
            dy_mm=float(data.get("dy_mm", 0.0)),
            clip_polygon=clip_pts,
            clip_is_rect=bool(data.get("clip_is_rect", False)),
        )


@dataclass
class DimensionItem:
    id: str
    kind: str  # "distance", "perimeter", "area"
    points: List[Tuple[float, float]]  # sheet coordinates in PDF points
    offset_pt: float = 14.0  # perpendicular offset for distance dimension line
    color: str = "#d90429"
    line_width: float = 0.5
    font_size: float = 4.0
    tick_style: str = "tick"  # "tick" (architectural slash) or "arrow"
    unit: str = "mm"  # "mm", "cm", "m"
    precision: int = 0
    scale_denom: float | None = None  # None = follow Reference sheet scale; otherwise explicit 1:N
    label_override: str = ""
    # Per-vertex associative anchor: None (fixed on sheet) or {"layer_id": str, "lx": float, "ly": float}
    point_anchors: List[Optional[Dict[str, Any]]] = field(default_factory=list)

    def _ensure_anchors_aligned(self) -> None:
        if len(self.point_anchors) < len(self.points):
            self.point_anchors.extend([None] * (len(self.points) - len(self.point_anchors)))
        elif len(self.point_anchors) > len(self.points):
            self.point_anchors = self.point_anchors[: len(self.points)]

    def anchored_layer_ids(self) -> List[str]:
        seen: List[str] = []
        for anc in self.point_anchors:
            if isinstance(anc, dict) and anc.get("layer_id"):
                lid = str(anc["layer_id"])
                if lid not in seen:
                    seen.append(lid)
        return seen

    def owner_layer_id(self) -> Optional[str]:
        """Return the owning PDF layer ID if all anchored vertices belong to a single layer."""
        ids = self.anchored_layer_ids()
        if len(ids) == 1:
            return ids[0]
        return None

    def is_visible_for_layers(self, layers_by_id: Dict[str, LayerModel]) -> bool:
        """
        Hide this dimension if any anchored layer is hidden, or if its owning
        layer's child Dim sub-layer (`dim_visible`) is toggled off.
        Unanchored sheet-level dims stay visible.
        """
        ids = self.anchored_layer_ids()
        if not ids:
            return True
        for lid in ids:
            layer = layers_by_id.get(lid)
            if layer is not None and not layer.visible:
                return False
        owner = self.owner_layer_id()
        if owner is not None:
            layer = layers_by_id.get(owner)
            if layer is not None and not layer.dim_visible:
                return False
        return True

    def sync_from_layers(self, layers_by_id: Dict[str, LayerModel], ref_drawing_scale: float) -> bool:
        """Recompute sheet coordinates for all layer-anchored vertices. Returns True if any point moved."""
        if not self.point_anchors:
            return False
        self._ensure_anchors_aligned()
        changed = False
        new_pts = list(self.points)
        for idx, anc in enumerate(self.point_anchors):
            if not isinstance(anc, dict) or not anc.get("layer_id"):
                continue
            layer = layers_by_id.get(str(anc["layer_id"]))
            if layer is None:
                continue
            sx, sy = layer.local_to_sheet(float(anc["lx"]), float(anc["ly"]), ref_drawing_scale)
            old_x, old_y = new_pts[idx]
            if abs(sx - old_x) > 1e-6 or abs(sy - old_y) > 1e-6:
                new_pts[idx] = (sx, sy)
                changed = True
        if changed:
            self.points = new_pts
        return changed

    def detach_layer(self, layer_id: str) -> None:
        """Detach any vertex anchors referencing a deleted layer, keeping their current sheet positions."""
        if not self.point_anchors:
            return
        self.point_anchors = [
            None if (isinstance(anc, dict) and anc.get("layer_id") == layer_id) else anc
            for anc in self.point_anchors
        ]

    def effective_scale(self, ref_drawing_scale: float) -> float:
        if self.scale_denom is not None and self.scale_denom > 0:
            return float(self.scale_denom)
        return max(1e-6, float(ref_drawing_scale))

    def measure_raw_pt(self) -> float:
        if self.kind == "distance" and len(self.points) >= 2:
            p1, p2 = self.points[0], self.points[1]
            return math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if self.kind == "perimeter" and len(self.points) >= 2:
            total = 0.0
            for i in range(len(self.points) - 1):
                p1, p2 = self.points[i], self.points[i + 1]
                total += math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            return total
        if self.kind == "area" and len(self.points) >= 3:
            area2 = 0.0
            n = len(self.points)
            for i in range(n):
                x1, y1 = self.points[i]
                x2, y2 = self.points[(i + 1) % n]
                area2 += x1 * y2 - x2 * y1
            return abs(area2) * 0.5
        return 0.0

    def format_value(self, ref_drawing_scale: float) -> str:
        if self.label_override:
            return self.label_override
        scale = self.effective_scale(ref_drawing_scale)
        if self.kind in ("distance", "perimeter"):
            paper_mm = self.measure_raw_pt() * MM_PER_PT
            real_mm = paper_mm * scale
            if self.unit == "m":
                val = real_mm / 1000.0
                prec = max(2, self.precision)
                return f"{val:.{prec}f} m"
            elif self.unit == "cm":
                val = real_mm / 10.0
                return f"{val:.{self.precision}f} cm"
            else:
                return f"{real_mm:.{self.precision}f} mm"
        elif self.kind == "area":
            paper_mm2 = self.measure_raw_pt() * (MM_PER_PT ** 2)
            real_mm2 = paper_mm2 * (scale ** 2)
            if self.unit == "m":
                val = real_mm2 / 1_000_000.0
                prec = max(2, self.precision)
                return f"{val:.{prec}f} m²"
            elif self.unit == "cm":
                val = real_mm2 / 100.0
                return f"{val:.{max(1, self.precision)}f} cm²"
            else:
                val_m2 = real_mm2 / 1_000_000.0
                return f"{val_m2:.2f} m²"
        return ""

    def format_segment(self, p1: Tuple[float, float], p2: Tuple[float, float], ref_drawing_scale: float) -> str:
        dist_pt = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        real_mm = dist_pt * MM_PER_PT * self.effective_scale(ref_drawing_scale)
        if self.unit == "m":
            return f"{real_mm / 1000.0:.{max(2, self.precision)}f} m"
        elif self.unit == "cm":
            return f"{real_mm / 10.0:.{self.precision}f} cm"
        return f"{real_mm:.{self.precision}f} mm"

    def to_dict(self) -> Dict[str, Any]:
        serialized_anchors: List[Optional[Dict[str, Any]]] = []
        for anc in self.point_anchors:
            if isinstance(anc, dict) and anc.get("layer_id"):
                serialized_anchors.append({
                    "layer_id": str(anc["layer_id"]),
                    "lx": float(anc["lx"]),
                    "ly": float(anc["ly"]),
                })
            else:
                serialized_anchors.append(None)
        return {
            "id": self.id,
            "kind": self.kind,
            "points": [[float(x), float(y)] for x, y in self.points],
            "offset_pt": self.offset_pt,
            "color": self.color,
            "line_width": self.line_width,
            "font_size": self.font_size,
            "tick_style": self.tick_style,
            "unit": self.unit,
            "precision": self.precision,
            "scale_denom": self.scale_denom,
            "label_override": self.label_override,
            "point_anchors": serialized_anchors,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DimensionItem":
        raw_sc = data.get("scale_denom", None)
        raw_anchors = data.get("point_anchors", [])
        parsed_anchors: List[Optional[Dict[str, Any]]] = []
        if isinstance(raw_anchors, list):
            for anc in raw_anchors:
                if isinstance(anc, dict) and anc.get("layer_id") is not None:
                    parsed_anchors.append({
                        "layer_id": str(anc["layer_id"]),
                        "lx": float(anc["lx"]),
                        "ly": float(anc["ly"]),
                    })
                else:
                    parsed_anchors.append(None)
        return cls(
            id=str(data["id"]),
            kind=str(data["kind"]),
            points=[(float(p[0]), float(p[1])) for p in data.get("points", [])],
            offset_pt=float(data.get("offset_pt", 14.0)),
            color=str(data.get("color", "#d90429")),
            line_width=float(data.get("line_width", 0.5)),
            font_size=float(data.get("font_size", 4.0)),
            tick_style=str(data.get("tick_style", "tick")),
            unit=str(data.get("unit", "mm")),
            precision=int(data.get("precision", 0)),
            scale_denom=(float(raw_sc) if raw_sc is not None else None),
            label_override=str(data.get("label_override", "")),
            point_anchors=parsed_anchors,
        )


@dataclass
class TextNoteItem:
    id: str
    x_pt: float
    y_pt: float
    text: str
    font_family: str = "Arial"
    font_size: float = 8.0
    bold: bool = False
    italic: bool = False
    text_color: str = "#d90429"
    show_border: bool = True
    border_color: str = "#d90429"
    border_width: float = 0.6
    fill_background: bool = True
    bg_color: str = "#ffffff"
    bg_opacity: int = 92  # 10..100%

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "x_pt": self.x_pt,
            "y_pt": self.y_pt,
            "text": self.text,
            "font_family": self.font_family,
            "font_size": self.font_size,
            "bold": self.bold,
            "italic": self.italic,
            "text_color": self.text_color,
            "show_border": self.show_border,
            "border_color": self.border_color,
            "border_width": self.border_width,
            "fill_background": self.fill_background,
            "bg_color": self.bg_color,
            "bg_opacity": self.bg_opacity,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TextNoteItem":
        return cls(
            id=str(data["id"]),
            x_pt=float(data["x_pt"]),
            y_pt=float(data["y_pt"]),
            text=str(data.get("text", "")),
            font_family=str(data.get("font_family", "Arial")),
            font_size=float(data.get("font_size", 8.0)),
            bold=bool(data.get("bold", False)),
            italic=bool(data.get("italic", False)),
            text_color=str(data.get("text_color", "#d90429")),
            show_border=bool(data.get("show_border", True)),
            border_color=str(data.get("border_color", "#d90429")),
            border_width=float(data.get("border_width", 0.6)),
            fill_background=bool(data.get("fill_background", True)),
            bg_color=str(data.get("bg_color", "#ffffff")),
            bg_opacity=int(data.get("bg_opacity", 92)),
        )


@dataclass
class SnapResult:
    sheet_x: float
    sheet_y: float
    local_x: float
    local_y: float
    kind: str  # "INT", "END", "QUA", "CEN", "MID", "PER", "GRID", "AXIS", "NEA"
    layer_id: str
    distance_pt: float
    axis_segment_sheet: Tuple[Tuple[float, float], Tuple[float, float]] | None = None
    axis_orientation: str = ""  # "V", "H", "ANG"
    label: str = ""  # Optional grid label (e.g. "N6" or "N6×A")


@dataclass
class ProjectTabState:
    """Isolated per-tab project workspace state for multi-project editing in one window."""

    tab_id: str
    untitled_name: str = "Untitled 1"
    project_path: str | None = None
    is_modified: bool = False

    layers: List[LayerModel] = field(default_factory=list)
    dimensions: List[DimensionItem] = field(default_factory=list)
    text_notes: List[TextNoteItem] = field(default_factory=list)

    active_layer_id: str | None = None
    selected_dim_id: str | None = None
    selected_note_id: str | None = None

    undo_stack: List[Tuple[Any, ...]] = field(default_factory=list)
    redo_stack: List[Tuple[Any, ...]] = field(default_factory=list)

    # Per-tab display & export settings
    blend_mode: str = "multiply"
    enhance_thin_lines: bool = True
    export_mode: str = "raster_ocg"
    export_dpi: int = 300
    export_dims: bool = True

    # Per-tab camera viewport
    zoom: float = 1.0
    pan_x: float = 40.0
    pan_y: float = 40.0

    # Cached preview images bound to OverlayCanvasView._layer_images while active
    layer_images: Dict[str, Any] = field(default_factory=dict)

    def is_blank_untitled(self) -> bool:
        return (
            self.project_path is None
            and not self.is_modified
            and not self.layers
            and not self.dimensions
            and not self.text_notes
        )

    def display_name(self) -> str:
        if self.project_path:
            import os

            return os.path.basename(self.project_path)
        return self.untitled_name
