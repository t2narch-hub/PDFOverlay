"""Swiss CAD Precision — 100% Vector HiDPI QPainter Icon Factory for PDFOverlay.

Every icon is rendered natively at 1×, 1.5×, and 2× devicePixelRatio directly into a
multi-resolution QIcon so strokes stay razor-sharp with zero blurry edges on Windows
100% / 125% / 150% / 200% DPI displays.
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

_ICON_CACHE: Dict[Tuple[str, str, str, int], QIcon] = {}


def _draw_glyph(p: QPainter, name: str, color: QColor, size: float) -> None:
    """Draw a crisp CAD vector glyph in normalized 0..20 coordinates scaled to `size`."""
    p.save()
    # Slight scale boost (1.06x) inside logical canvas so 20px icon fills button cleanly (~120% vs 16px)
    scale = size / 20.0
    p.scale(scale, scale)

    base_w = 1.65
    pen = QPen(color, base_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    pen.setCosmetic(False)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    fill_soft = QColor(color)
    fill_soft.setAlpha(46)

    if name == "add":
        pen.setWidthF(2.1)
        p.setPen(pen)
        p.drawLine(QPointF(10.0, 3.5), QPointF(10.0, 16.5))
        p.drawLine(QPointF(3.5, 10.0), QPointF(16.5, 10.0))

    elif name == "open":
        path = QPainterPath()
        path.moveTo(2.2, 5.2)
        path.lineTo(7.5, 5.2)
        path.lineTo(9.4, 7.3)
        path.lineTo(17.8, 7.3)
        path.lineTo(17.8, 15.6)
        path.quadTo(17.8, 16.8, 16.6, 16.8)
        path.lineTo(3.4, 16.8)
        path.quadTo(2.2, 16.8, 2.2, 15.6)
        path.closeSubpath()
        p.drawPath(path)

    elif name == "save":
        path = QPainterPath()
        path.moveTo(3.2, 3.2)
        path.lineTo(13.6, 3.2)
        path.lineTo(16.8, 6.4)
        path.lineTo(16.8, 16.8)
        path.lineTo(3.2, 16.8)
        path.closeSubpath()
        p.drawPath(path)
        p.drawRect(QRectF(6.2, 3.2, 6.8, 4.6))
        p.drawRect(QRectF(6.0, 11.4, 8.0, 5.4))

    elif name == "trash":
        p.drawLine(QPointF(3.0, 5.4), QPointF(17.0, 5.4))
        p.drawRoundedRect(QRectF(7.4, 2.8, 5.2, 2.6), 0.8, 0.8)
        poly = QPolygonF([QPointF(5.0, 5.4), QPointF(5.9, 16.8), QPointF(14.1, 16.8), QPointF(15.0, 5.4)])
        p.drawPolyline(poly)
        p.drawLine(QPointF(8.4, 8.6), QPointF(8.6, 14.0))
        p.drawLine(QPointF(11.6, 8.6), QPointF(11.4, 14.0))

    elif name == "thin_lines":
        for y, w in ((5.5, 2.5), (10.0, 1.45), (14.5, 0.9)):
            lp = QPen(color, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(lp)
            p.drawLine(QPointF(2.8, y), QPointF(17.2, y))

    elif name == "export_dims":
        p.drawLine(QPointF(2.8, 14.8), QPointF(17.2, 14.8))
        p.drawLine(QPointF(3.5, 11.6), QPointF(3.5, 17.2))
        p.drawLine(QPointF(16.5, 11.6), QPointF(16.5, 17.2))
        p.drawLine(QPointF(10.0, 2.8), QPointF(10.0, 10.6))
        p.drawPolyline(QPolygonF([QPointF(7.2, 7.8), QPointF(10.0, 10.6), QPointF(12.8, 7.8)]))

    elif name == "zoom_fit":
        # 4 corner brackets + centered sheet rect
        p.drawPolyline(QPolygonF([QPointF(3.0, 7.0), QPointF(3.0, 3.0), QPointF(7.0, 3.0)]))
        p.drawPolyline(QPolygonF([QPointF(13.0, 3.0), QPointF(17.0, 3.0), QPointF(17.0, 7.0)]))
        p.drawPolyline(QPolygonF([QPointF(17.0, 13.0), QPointF(17.0, 17.0), QPointF(13.0, 17.0)]))
        p.drawPolyline(QPolygonF([QPointF(7.0, 17.0), QPointF(3.0, 17.0), QPointF(3.0, 13.0)]))
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(6.6, 6.6, 6.8, 6.8), 1.0, 1.0)

    elif name == "export_pdf":
        pen.setWidthF(1.85)
        p.setPen(pen)
        p.drawLine(QPointF(10.0, 3.0), QPointF(10.0, 12.6))
        p.drawPolyline(QPolygonF([QPointF(6.2, 9.0), QPointF(10.0, 12.8), QPointF(13.8, 9.0)]))
        p.drawPolyline(QPolygonF([QPointF(3.2, 13.6), QPointF(3.2, 16.5), QPointF(16.8, 16.5), QPointF(16.8, 13.6)]))

    elif name == "export_dxf":
        # Crisp CAD isometric drafting block + export arrow
        pen.setWidthF(1.65)
        p.setPen(pen)
        p.drawPolygon(QPolygonF([QPointF(10.0, 2.6), QPointF(16.8, 6.2), QPointF(10.0, 9.8), QPointF(3.2, 6.2)]))
        p.drawPolyline(QPolygonF([QPointF(3.2, 6.2), QPointF(3.2, 13.8), QPointF(10.0, 17.4), QPointF(16.8, 13.8), QPointF(16.8, 6.2)]))
        p.drawLine(QPointF(10.0, 9.8), QPointF(10.0, 17.4))

    elif name == "batch":
        pen.setWidthF(1.65)
        p.setPen(pen)
        p.drawPolygon(QPolygonF([QPointF(10.0, 2.8), QPointF(17.2, 6.6), QPointF(10.0, 10.4), QPointF(2.8, 6.6)]))
        p.drawPolyline(QPolygonF([QPointF(2.8, 10.4), QPointF(10.0, 14.2), QPointF(17.2, 10.4)]))
        p.drawPolyline(QPolygonF([QPointF(2.8, 13.8), QPointF(10.0, 17.4), QPointF(17.2, 13.8)]))

    elif name == "osnap":
        pen.setWidthF(1.85)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(5.6, 3.6)
        path.lineTo(5.6, 10.2)
        path.arcTo(QRectF(5.6, 5.8, 8.8, 8.8), 180.0, 180.0)
        path.lineTo(14.4, 3.6)
        p.drawPath(path)
        p.drawLine(QPointF(4.0, 3.6), QPointF(7.2, 3.6))
        p.drawLine(QPointF(12.8, 3.6), QPointF(16.0, 3.6))

    elif name == "snap_int":
        pen.setWidthF(1.9)
        p.setPen(pen)
        p.drawLine(QPointF(4.2, 4.2), QPointF(15.8, 15.8))
        p.drawLine(QPointF(15.8, 4.2), QPointF(4.2, 15.8))

    elif name == "snap_end":
        pen.setWidthF(1.85)
        p.setPen(pen)
        p.setBrush(QBrush(fill_soft))
        p.drawRoundedRect(QRectF(4.2, 4.2, 11.6, 11.6), 1.2, 1.2)

    elif name == "snap_mid":
        pen.setWidthF(1.85)
        p.setPen(pen)
        p.setBrush(QBrush(fill_soft))
        p.drawPolygon(QPolygonF([QPointF(10.0, 3.6), QPointF(16.4, 15.8), QPointF(3.6, 15.8)]))

    elif name == "snap_axis":
        dash_pen = QPen(color, 1.65, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.drawLine(QPointF(10.0, 2.4), QPointF(10.0, 17.6))
        p.drawLine(QPointF(2.4, 10.0), QPointF(17.6, 10.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(color))
        p.drawEllipse(QPointF(10.0, 10.0), 2.3, 2.3)

    elif name == "snap_cen":
        pen.setWidthF(1.8)
        p.setPen(pen)
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QPointF(10.0, 10.0), 5.8, 5.8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(color))
        p.drawEllipse(QPointF(10.0, 10.0), 1.9, 1.9)

    elif name == "snap_per":
        pen.setWidthF(1.85)
        p.setPen(pen)
        p.drawLine(QPointF(3.8, 16.0), QPointF(16.2, 16.0))
        p.drawLine(QPointF(3.8, 3.8), QPointF(3.8, 16.0))
        p.drawLine(QPointF(3.8, 10.2), QPointF(9.6, 10.2))
        p.drawLine(QPointF(9.6, 10.2), QPointF(9.6, 16.0))

    elif name == "snap_nea":
        pen.setWidthF(1.75)
        p.setPen(pen)
        p.setBrush(QBrush(fill_soft))
        p.drawPolygon(
            QPolygonF(
                [
                    QPointF(4.2, 4.0),
                    QPointF(15.8, 4.0),
                    QPointF(10.0, 10.0),
                    QPointF(15.8, 16.0),
                    QPointF(4.2, 16.0),
                    QPointF(10.0, 10.0),
                ]
            )
        )

    elif name == "select":
        p.setBrush(QBrush(fill_soft))
        p.drawPolygon(
            QPolygonF(
                [
                    QPointF(4.4, 2.8),
                    QPointF(15.6, 10.6),
                    QPointF(10.6, 11.4),
                    QPointF(13.0, 16.4),
                    QPointF(10.8, 17.4),
                    QPointF(8.4, 12.4),
                    QPointF(4.4, 15.6),
                ]
            )
        )

    elif name == "move":
        p.drawLine(QPointF(10.0, 2.4), QPointF(10.0, 17.6))
        p.drawLine(QPointF(2.4, 10.0), QPointF(17.6, 10.0))
        p.drawPolyline(QPolygonF([QPointF(7.4, 5.0), QPointF(10.0, 2.4), QPointF(12.6, 5.0)]))
        p.drawPolyline(QPolygonF([QPointF(7.4, 15.0), QPointF(10.0, 17.6), QPointF(12.6, 15.0)]))
        p.drawPolyline(QPolygonF([QPointF(5.0, 7.4), QPointF(2.4, 10.0), QPointF(5.0, 12.6)]))
        p.drawPolyline(QPolygonF([QPointF(15.0, 7.4), QPointF(17.6, 10.0), QPointF(15.0, 12.6)]))

    elif name == "align_1pt":
        p.drawEllipse(QPointF(5.2, 14.8), 2.4, 2.4)
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QPointF(14.8, 5.2), 2.4, 2.4)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(7.2, 12.8), QPointF(12.6, 7.4))
        p.drawPolyline(QPolygonF([QPointF(9.6, 7.4), QPointF(12.6, 7.4), QPointF(12.6, 10.4)]))

    elif name == "align_axis_x":
        dash_pen = QPen(color, 1.65, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.drawLine(QPointF(4.5, 2.6), QPointF(4.5, 17.4))
        p.setPen(pen)
        p.drawLine(QPointF(15.5, 2.6), QPointF(15.5, 17.4))
        p.drawLine(QPointF(7.2, 10.0), QPointF(12.8, 10.0))
        p.drawPolyline(QPolygonF([QPointF(10.5, 7.6), QPointF(12.9, 10.0), QPointF(10.5, 12.4)]))

    elif name == "align_axis_y":
        dash_pen = QPen(color, 1.65, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.drawLine(QPointF(2.6, 4.5), QPointF(17.4, 4.5))
        p.setPen(pen)
        p.drawLine(QPointF(2.6, 15.5), QPointF(17.4, 15.5))
        p.drawLine(QPointF(10.0, 7.2), QPointF(10.0, 12.8))
        p.drawPolyline(QPolygonF([QPointF(7.6, 10.5), QPointF(10.0, 12.9), QPointF(12.4, 10.5)]))

    elif name == "align_2pt":
        p.drawEllipse(QPointF(4.2, 14.2), 2.1, 2.1)
        p.drawEllipse(QPointF(14.2, 15.8), 2.1, 2.1)
        dash_pen = QPen(color, 1.4, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.drawLine(QPointF(6.3, 14.5), QPointF(12.1, 15.5))
        p.setPen(pen)
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QPointF(5.2, 5.0), 2.1, 2.1)
        p.drawEllipse(QPointF(15.8, 5.0), 2.1, 2.1)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(7.3, 5.0), QPointF(13.7, 5.0))
        path = QPainterPath()
        path.moveTo(15.0, 13.0)
        path.quadTo(16.6, 10.5, 15.6, 7.8)
        p.drawPath(path)

    elif name == "rot_ccw":
        pen.setWidthF(1.75)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(7.6, 6.4), QPointF(3.6, 6.4), QPointF(3.6, 2.6)]))
        path = QPainterPath()
        path.arcMoveTo(QRectF(3.6, 3.6, 13.0, 13.0), 152.0)
        path.arcTo(QRectF(3.6, 3.6, 13.0, 13.0), 152.0, -295.0)
        p.drawPath(path)

    elif name == "rot_cw":
        pen.setWidthF(1.75)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(12.4, 6.4), QPointF(16.4, 6.4), QPointF(16.4, 2.6)]))
        path = QPainterPath()
        path.arcMoveTo(QRectF(3.4, 3.6, 13.0, 13.0), 28.0)
        path.arcTo(QRectF(3.4, 3.6, 13.0, 13.0), 28.0, 295.0)
        p.drawPath(path)

    elif name == "flip_h":
        dash_pen = QPen(color, 1.4, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.drawLine(QPointF(10.0, 2.6), QPointF(10.0, 17.4))
        p.setPen(pen)
        p.setBrush(QBrush(fill_soft))
        p.drawPolygon(QPolygonF([QPointF(7.4, 4.8), QPointF(2.6, 15.2), QPointF(7.4, 15.2)]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(QPolygonF([QPointF(12.6, 4.8), QPointF(17.4, 15.2), QPointF(12.6, 15.2)]))

    elif name == "flip_v":
        dash_pen = QPen(color, 1.4, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.drawLine(QPointF(2.6, 10.0), QPointF(17.4, 10.0))
        p.setPen(pen)
        p.setBrush(QBrush(fill_soft))
        p.drawPolygon(QPolygonF([QPointF(4.8, 7.4), QPointF(15.2, 7.4), QPointF(10.0, 2.6)]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(QPolygonF([QPointF(4.8, 12.6), QPointF(15.2, 12.6), QPointF(10.0, 17.4)]))

    elif name == "crop_rect":
        pen.setWidthF(1.75)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(5.4, 2.4), QPointF(5.4, 14.6), QPointF(17.6, 14.6)]))
        p.drawPolyline(QPolygonF([QPointF(2.4, 5.4), QPointF(14.6, 5.4), QPointF(14.6, 17.6)]))

    elif name == "crop_poly":
        dash_pen = QPen(color, 1.6, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(dash_pen)
        p.setBrush(QBrush(fill_soft))
        p.drawPolygon(
            QPolygonF(
                [
                    QPointF(3.5, 3.5),
                    QPointF(16.5, 3.5),
                    QPointF(16.5, 11.4),
                    QPointF(11.2, 11.4),
                    QPointF(11.2, 16.5),
                    QPointF(3.5, 16.5),
                ]
            )
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(color))
        for vx, vy in ((3.5, 3.5), (16.5, 3.5), (11.2, 16.5)):
            p.drawEllipse(QPointF(vx, vy), 1.6, 1.6)

    elif name == "dim_distance":
        p.drawLine(QPointF(2.8, 10.0), QPointF(17.2, 10.0))
        p.drawLine(QPointF(4.4, 5.0), QPointF(4.4, 15.0))
        p.drawLine(QPointF(15.6, 5.0), QPointF(15.6, 15.0))
        tick_pen = QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(tick_pen)
        p.drawLine(QPointF(2.6, 12.2), QPointF(6.2, 7.8))
        p.drawLine(QPointF(13.8, 12.2), QPointF(17.4, 7.8))

    elif name == "dim_perimeter":
        pts = [QPointF(3.0, 15.0), QPointF(7.4, 5.6), QPointF(13.0, 12.6), QPointF(17.0, 4.8)]
        p.drawPolyline(QPolygonF(pts))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(color))
        for pt in pts:
            p.drawEllipse(pt, 1.7, 1.7)

    elif name == "dim_area":
        p.setBrush(QBrush(fill_soft))
        p.drawPolygon(QPolygonF([QPointF(3.4, 5.8), QPointF(15.8, 3.6), QPointF(16.8, 14.8), QPointF(5.6, 16.4)]))
        hatch_pen = QPen(color, 1.15, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(hatch_pen)
        p.drawLine(QPointF(7.0, 11.8), QPointF(13.0, 5.8))
        p.drawLine(QPointF(8.6, 14.4), QPointF(15.4, 7.6))

    elif name == "text_note":
        pen.setWidthF(1.9)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(4.0, 5.8), QPointF(4.0, 3.6), QPointF(16.0, 3.6), QPointF(16.0, 5.8)]))
        p.drawLine(QPointF(10.0, 3.6), QPointF(10.0, 16.6))
        p.drawLine(QPointF(7.2, 16.6), QPointF(12.8, 16.6))

    elif name == "scale_2pt":
        pen.setWidthF(1.75)
        p.setPen(pen)
        p.drawLine(QPointF(4.6, 15.4), QPointF(15.4, 4.6))
        p.drawPolyline(QPolygonF([QPointF(10.6, 3.4), QPointF(16.6, 3.4), QPointF(16.6, 9.4)]))
        p.setBrush(QBrush(fill_soft))
        p.drawEllipse(QPointF(4.4, 15.6), 2.3, 2.3)
        p.drawEllipse(QPointF(15.6, 4.4), 2.3, 2.3)

    elif name == "auto_grid":
        p.drawEllipse(QPointF(5.2, 4.8), 2.4, 2.4)
        p.drawEllipse(QPointF(14.8, 4.8), 2.4, 2.4)
        dash_pen = QPen(color, 1.5, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        p.setPen(dash_pen)
        p.drawLine(QPointF(5.2, 7.4), QPointF(5.2, 17.4))
        p.drawLine(QPointF(14.8, 7.4), QPointF(14.8, 17.4))
        p.setPen(pen)
        p.drawLine(QPointF(5.4, 12.8), QPointF(14.6, 12.8))
        p.drawPolyline(QPolygonF([QPointF(7.4, 11.0), QPointF(5.4, 12.8), QPointF(7.4, 14.6)]))
        p.drawPolyline(QPolygonF([QPointF(12.6, 11.0), QPointF(14.6, 12.8), QPointF(12.6, 14.6)]))

    elif name == "text_size_a":
        pen.setWidthF(1.9)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(4.2, 16.4), QPointF(10.0, 3.6), QPointF(15.8, 16.4)]))
        p.drawLine(QPointF(6.5, 11.8), QPointF(13.5, 11.8))

    elif name == "line_weight":
        for y, w in ((5.5, 1.1), (10.0, 2.0), (14.8, 3.0)):
            lp = QPen(color, w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(lp)
            p.drawLine(QPointF(2.8, y), QPointF(17.2, y))

    p.restore()


def render_vector_pixmap(name: str, color_hex: str, size: int = 20, dpr: float = 2.0) -> QPixmap:
    """Render a HiDPI QPixmap for `name` at logical `size` × `dpr`."""
    px = max(1, int(round(size * dpr)))
    pm = QPixmap(px, px)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    _draw_glyph(painter, name, QColor(color_hex), float(size))
    painter.end()
    return pm


def make_cad_icon(
    name: str,
    color_idle: str = "#334155",
    color_active: Optional[str] = None,
    size: int = 20,
) -> QIcon:
    """Build a cached multi-DPI QIcon (crisp at 100%, 150%, 200% Windows scaling)."""
    act_hex = color_active or color_idle
    key = (name, color_idle.lower(), act_hex.lower(), int(size))
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    icon = QIcon()
    for dpr in (1.0, 1.5, 2.0):
        pm_idle = render_vector_pixmap(name, color_idle, size=size, dpr=dpr)
        icon.addPixmap(pm_idle, QIcon.Mode.Normal, QIcon.State.Off)
        if color_active is not None:
            pm_act = render_vector_pixmap(name, act_hex, size=size, dpr=dpr)
            icon.addPixmap(pm_act, QIcon.Mode.Normal, QIcon.State.On)
            icon.addPixmap(pm_act, QIcon.Mode.Active, QIcon.State.On)
            icon.addPixmap(pm_act, QIcon.Mode.Selected, QIcon.State.On)
        pm_dis = render_vector_pixmap(name, "#94a3b8", size=size, dpr=dpr)
        icon.addPixmap(pm_dis, QIcon.Mode.Disabled, QIcon.State.Off)
        icon.addPixmap(pm_dis, QIcon.Mode.Disabled, QIcon.State.On)

    _ICON_CACHE[key] = icon
    return icon
