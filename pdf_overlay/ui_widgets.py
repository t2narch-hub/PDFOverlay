from __future__ import annotations

import ctypes
import sys
import time
from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QListView,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

_POPUP_EFFECTS_DISABLED = False
# Use 0.996 (alpha 254/255 = visually 100% solid) as fade target so Qt on Windows
# never strips WS_EX_LAYERED at animation end (which causes a 1-frame DWM blink).
_SMOOTH_POPUP_END_OPACITY = 0.996
_SMOOTH_POPUP_DURATION_MS = 95


def _disable_qt_legacy_popup_effects() -> None:
    """Disable Qt's legacy Windows GDI QRollEffect/QAlphaWidget popup animations that cause a 1-frame flash."""
    global _POPUP_EFFECTS_DISABLED
    if _POPUP_EFFECTS_DISABLED:
        return
    app = QApplication.instance()
    if app is None:
        return
    for eff in (
        Qt.UIEffect.UI_AnimateCombo,
        Qt.UIEffect.UI_AnimateMenu,
        Qt.UIEffect.UI_FadeMenu,
    ):
        app.setEffectEnabled(eff, False)
    _POPUP_EFFECTS_DISABLED = True


def _apply_win11_rounded_corners(widget: QWidget) -> None:
    """
    Use Windows 11 native DWM hardware rounded corners (DWMWA_WINDOW_CORNER_PREFERENCE = 33).
    Cached per native HWND so DWM never re-composites/flashes on repeated opens.
    """
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        if widget.property("_win11_rounded_hwnd") == hwnd:
            return
        dwmwa_corner = 33
        dwmwcp_round = ctypes.c_int(2)  # DWMWCP_ROUND (8px native Win11 rounded corners + shadow)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(dwmwa_corner),
            ctypes.byref(dwmwcp_round),
            ctypes.sizeof(dwmwcp_round),
        )
        widget.setProperty("_win11_rounded_hwnd", hwnd)
    except Exception:
        pass


FLUENT_MENU_QSS = """
QMenu {
    background-color: #ffffff;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    padding: 4px;
    font-size: 12px;
}
QMenu::item {
    background-color: transparent;
    color: #1e293b;
    padding: 6px 26px 6px 10px;
    margin: 1px 0px;
    border-radius: 5px;
    font-weight: 500;
}
QMenu::item:selected {
    background-color: #eff6ff;
    color: #1d4ed8;
}
QMenu::item:disabled {
    color: #94a3b8;
}
QMenu::separator {
    height: 1px;
    background: #e2e8f0;
    margin: 4px 6px;
}
QMenu::indicator {
    width: 14px;
    height: 14px;
    margin-left: 6px;
}
"""

FLUENT_COMBO_POPUP_QSS = """
QListView {
    background-color: #ffffff;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    padding: 4px;
    outline: none;
    font-size: 12px;
}
QListView::item {
    background-color: transparent;
    color: #1e293b;
    padding: 0px 8px 0px 24px;
    border-radius: 5px;
}
QListView::item:hover {
    background-color: #f1f5f9;
    color: #0f172a;
}
QListView::item:selected {
    background-color: #eff6ff;
    color: #1d4ed8;
    font-weight: 600;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 3px 1px 3px 0px;
    border: none;
}
QScrollBar::handle:vertical {
    background: #cbd5e1;
    min-height: 28px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover {
    background: #94a3b8;
}
QScrollBar::handle:vertical:pressed {
    background: #64748b;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
    width: 0px;
    border: none;
    background: none;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
"""


class FluentItemDelegate(QStyledItemDelegate):
    """Fixed-height Swiss CAD Precision row delegate with crisp vector checkmark on the active item."""

    ROW_HEIGHT: int = 28

    def __init__(self, combo: Optional[QComboBox] = None, parent=None) -> None:
        super().__init__(parent)
        self._combo = combo

    def sizeHint(self, option, index) -> QSize:
        sz = super().sizeHint(option, index)
        return QSize(sz.width() + 34, self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        from PySide6.QtWidgets import QStyle

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect.adjusted(1, 1, -1, -1)
        is_current = self._combo is not None and index.row() == self._combo.currentIndex()
        is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        is_sel = bool(option.state & QStyle.StateFlag.State_Selected)

        if is_current or is_sel:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#eff6ff"))
            painter.drawRoundedRect(QRectF(rect), 5.0, 5.0)
        elif is_hover:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#f1f5f9"))
            painter.drawRoundedRect(QRectF(rect), 5.0, 5.0)

        if is_current:
            chk_pen = QPen(
                QColor("#2563eb"),
                1.8,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            painter.setPen(chk_pen)
            cx = rect.left() + 8.0
            cy = rect.center().y()
            painter.drawLine(QPointF(cx, cy + 0.5), QPointF(cx + 3.0, cy + 3.5))
            painter.drawLine(QPointF(cx + 3.0, cy + 3.5), QPointF(cx + 8.5, cy - 3.0))

        text_rect = rect.adjusted(22, 0, -8, 0)
        f = QFont(option.font)
        f.setWeight(QFont.Weight.DemiBold if is_current else QFont.Weight.Medium)
        painter.setFont(f)
        painter.setPen(QColor("#1d4ed8") if is_current else QColor("#1e293b"))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
        )
        painter.restore()


class FluentMenu(QMenu):
    """Windows 11 DWM hardware-rounded Swiss CAD Precision stack menu (zero flash, smooth 95ms fade-in)."""

    def __init__(self, title: str = "", parent=None) -> None:
        super().__init__(title, parent)
        _disable_qt_legacy_popup_effects()
        self.setStyleSheet(FLUENT_MENU_QSS)
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(_SMOOTH_POPUP_DURATION_MS)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def setVisible(self, visible: bool) -> None:
        if visible:
            _disable_qt_legacy_popup_effects()
            _apply_win11_rounded_corners(self)
            self._fade_anim.stop()
            app = QApplication.instance()
            use_fade = app is not None and app.platformName() != "offscreen"
            self.setWindowOpacity(0.0 if use_fade else 1.0)
            super().setVisible(True)
            if use_fade:
                self._fade_anim.setStartValue(0.0)
                self._fade_anim.setEndValue(_SMOOTH_POPUP_END_OPACITY)
                self._fade_anim.start()
        else:
            self._fade_anim.stop()
            super().setVisible(False)


class FluentComboBox(QComboBox):
    """
    Swiss CAD Precision unified dropdown:
    - Crisp vector chevron painted directly via QPainter (zero blurry PNG!).
    - Zero-flash smooth 95ms OutCubic fade-in (disables Qt's glitchy GDI QRollEffect,
      pre-locks geometry & Win11 DWM rounded corners before show, flips cleanly at screen edges).
    - Unified Stack Menu popup with fixed 28px rows, active Cobalt tint & vector checkmark.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        _disable_qt_legacy_popup_effects()
        self._popup_open = False
        view = QListView(self)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setUniformItemSizes(True)
        view.setSpacing(2)
        view.setMouseTracking(True)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setItemDelegate(FluentItemDelegate(combo=self, parent=view))
        view.setStyleSheet(FLUENT_COMBO_POPUP_QSS)
        self.setView(view)

        popup = self.view().window()
        popup.setStyleSheet("background-color: #ffffff; border: none;")
        self._fade_anim = QPropertyAnimation(popup, b"windowOpacity", self)
        self._fade_anim.setDuration(_SMOOTH_POPUP_DURATION_MS)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _compute_popup_pos(self, pop_w: int, pop_h: int) -> QPoint:
        """Position popup cleanly 3px below button, flipping above if near bottom screen edge."""
        below = self.mapToGlobal(QPoint(0, self.height() + 3))
        x, y = below.x(), below.y()
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if y + pop_h > avail.bottom() - 4:
                above_y = self.mapToGlobal(QPoint(0, -pop_h - 3)).y()
                if above_y >= avail.top() + 4:
                    y = above_y
                else:
                    y = max(avail.top() + 4, avail.bottom() - pop_h - 4)
            x = max(avail.left() + 4, min(x, avail.right() - pop_w - 4))
        return QPoint(x, y)

    def showPopup(self) -> None:
        _disable_qt_legacy_popup_effects()
        self._popup_open = True
        self.update()

        popup = self.view().window()
        self._fade_anim.stop()

        # Compute & lock final geometry + DWM rounded corners BEFORE super().showPopup()
        # so Windows never paints a 1-frame flash at Qt's default size/position.
        min_w = max(self.width(), self.view().sizeHintForColumn(0) + 46, 124)
        vis_rows = max(1, min(self.count(), self.maxVisibleItems(), 10))
        # QListView setSpacing(2) adds 2px top + 2px bottom per row -> ROW_HEIGHT + 4 per row
        target_h = vis_rows * (FluentItemDelegate.ROW_HEIGHT + 4) + 14
        target_pos = self._compute_popup_pos(min_w, target_h)

        popup.setFixedSize(min_w, target_h)
        _apply_win11_rounded_corners(popup)

        app = QApplication.instance()
        use_fade = app is not None and app.platformName() != "offscreen"
        if use_fade:
            popup.setWindowOpacity(0.0)
        else:
            popup.setWindowOpacity(1.0)

        super().showPopup()
        popup.move(target_pos)

        if use_fade:
            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(_SMOOTH_POPUP_END_OPACITY)
            self._fade_anim.start()

    def hidePopup(self) -> None:
        self._fade_anim.stop()
        self._popup_open = False
        super().hidePopup()
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        # Overlay crisp vector chevron (rotates 180 deg when open) — eliminates blurry PNG arrows!
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.width() - 12.0
        cy = self.height() * 0.5
        col = QColor("#2563eb") if self._popup_open else (QColor("#94a3b8") if not self.isEnabled() else QColor("#64748b"))
        pen = QPen(col, 1.55, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if self._popup_open:
            painter.drawLine(QPointF(cx - 3.6, cy + 1.6), QPointF(cx, cy - 2.0))
            painter.drawLine(QPointF(cx, cy - 2.0), QPointF(cx + 3.6, cy + 1.6))
        else:
            painter.drawLine(QPointF(cx - 3.6, cy - 1.6), QPointF(cx, cy + 2.0))
            painter.drawLine(QPointF(cx, cy + 2.0), QPointF(cx + 3.6, cy - 1.6))
        painter.end()


class CenteredVectorButton(QPushButton):
    """
    Square or micro icon button painted via antialiased QPainter with exact mathematical X/Y centering
    (eliminates font baseline drift on '+', '×', '▾', '▴').
    """

    def __init__(
        self,
        kind: str,
        size: int = 26,
        radius: int = 6,
        bg: str = "#ffffff",
        border: str = "#94a3b8",
        fg: str = "#1e293b",
        hover_bg: str = "#dbeafe",
        hover_border: str = "#2563eb",
        hover_fg: str = "#1d4ed8",
        pressed_bg: str = "#bfdbfe",
        pressed_border: str = "#1d4ed8",
        pressed_fg: str = "#1e3a8a",
        stroke: float = 1.75,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._kind = kind
        self._radius = float(radius)
        self._bg = bg
        self._border = border
        self._fg = fg
        self._hover_bg = hover_bg
        self._hover_border = hover_border
        self._hover_fg = hover_fg
        self._pressed_bg = pressed_bg
        self._pressed_border = pressed_border
        self._pressed_fg = pressed_fg
        self._stroke = stroke
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if not self.isEnabled():
            bg = QColor("#f1f5f9")
            bd = QColor("#e2e8f0")
            fg = QColor("#94a3b8")
        elif self.isDown():
            bg = QColor(self._pressed_bg)
            bd = QColor(self._pressed_border)
            fg = QColor(self._pressed_fg)
        elif self.underMouse():
            bg = QColor(self._hover_bg)
            bd = QColor(self._hover_border)
            fg = QColor(self._hover_fg)
        else:
            bg = QColor(self._bg)
            bd = QColor(self._border)
            fg = QColor(self._fg)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(bg)
        p.setPen(QPen(bd, 1.0))
        p.drawRoundedRect(rect, self._radius, self._radius)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        pen = QPen(fg, self._stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)

        if self._kind == "plus":
            r = self.width() * 0.185
            p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
            p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
        elif self._kind == "close":
            r = self.width() * 0.175
            p.drawLine(QPointF(cx - r, cy - r), QPointF(cx + r, cy + r))
            p.drawLine(QPointF(cx + r, cy - r), QPointF(cx - r, cy + r))
        elif self._kind == "up":
            w = self.width() * 0.18
            h = self.height() * 0.12
            path = QPainterPath()
            path.moveTo(cx - w, cy + h * 0.8)
            path.lineTo(cx, cy - h)
            path.lineTo(cx + w, cy + h * 0.8)
            p.drawPath(path)
        elif self._kind == "down":
            w = self.width() * 0.18
            h = self.height() * 0.12
            path = QPainterPath()
            path.moveTo(cx - w, cy - h * 0.8)
            path.lineTo(cx, cy + h)
            path.lineTo(cx + w, cy - h * 0.8)
            p.drawPath(path)

        p.end()


def _make_tab_doc_pixmap(color_hex: str) -> QPixmap:
    """Crisp 2x DPI mini document icon for Chrome project tabs."""
    size = 15
    dpr = 2
    px = QPixmap(size * dpr, size * dpr)
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(QPen(QColor(color_hex), 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawRoundedRect(QRectF(3.0, 2.0, 9.0, 11.0), 1.5, 1.5)
    p.drawLine(QPointF(5.0, 5.5), QPointF(10.0, 5.5))
    p.drawLine(QPointF(5.0, 8.3), QPointF(10.0, 8.3))
    p.drawLine(QPointF(5.0, 10.9), QPointF(8.3, 10.9))
    p.end()
    return px


class ChromeTabBar(QTabBar):
    """
    Google Chrome Light-style project tab bar (Option A):
    - Cool slate strip (#dde3ec) with subtle 1px vertical dividers between inactive tabs.
    - Active tab painted in pure white (#ffffff) with 9px rounded top corners and 7px flared concave
      bottom shoulders merging seamlessly into the workspace below.
    - Unified high-contrast nested micro-pill close button [×] matching ComboBox/SpinBox inner buttons.
    - Supports drag-to-reorder, middle-click close, and right-click context menu.
    """

    tab_close_requested = Signal(int)

    TAB_HEIGHT = 34
    TOP_RADIUS = 9.0
    FLARE = 7.0
    CLOSE_SIZE = 18.0

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMovable(True)
        self.setExpanding(False)
        self.setDocumentMode(True)
        self.setDrawBase(False)
        self.setUsesScrollButtons(True)
        self.setMouseTracking(True)
        self.setElideMode(Qt.TextElideMode.ElideNone)
        self.setFixedHeight(self.TAB_HEIGHT)
        self.setStyleSheet("QTabBar { background: transparent; border: none; } QTabBar::tab { border: none; }")

        self._hover_idx: int = -1
        self._hover_close_idx: int = -1
        self._pressed_close_idx: int = -1

        self._doc_icon_active = _make_tab_doc_pixmap("#2563eb")
        self._doc_icon_inactive = _make_tab_doc_pixmap("#64748b")

    def tabSizeHint(self, index: int) -> QSize:
        font = QFont("Segoe UI", 9)
        font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        text = self.tabText(index)
        text_w = fm.horizontalAdvance(text)
        # Left inset (7) + left pad (10) + icon (15) + gap (6) + text + gap (10) + close (18) + right pad (9) + right inset (1)
        w = max(134, text_w + 78)
        return QSize(w, self.TAB_HEIGHT)

    def sizeHint(self) -> QSize:
        sz = super().sizeHint()
        return QSize(sz.width() + 8, self.TAB_HEIGHT)

    def _tab_body_rect(self, index: int) -> QRectF:
        r = self.tabRect(index)
        # Leave 7px on left so Tab 0's left concave shoulder never clips at x=0
        return QRectF(r.left() + self.FLARE, 1.0, max(20.0, r.width() - self.FLARE), self.TAB_HEIGHT - 1.0)

    def _close_button_rect(self, index: int) -> QRectF:
        body = self._tab_body_rect(index)
        bx = body.right() - self.CLOSE_SIZE - 7.0
        by = body.top() + (body.height() - self.CLOSE_SIZE) / 2.0
        return QRectF(bx, by, self.CLOSE_SIZE, self.CLOSE_SIZE)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        idx = self.tabAt(event.pos())
        close_idx = -1
        if idx >= 0 and self._close_button_rect(idx).contains(pos):
            close_idx = idx
        if idx != self._hover_idx or close_idx != self._hover_close_idx:
            self._hover_idx = idx
            self._hover_close_idx = close_idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_idx != -1 or self._hover_close_idx != -1:
            self._hover_idx = -1
            self._hover_close_idx = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        idx = self.tabAt(event.pos())
        if event.button() == Qt.MouseButton.MiddleButton and idx >= 0:
            self.tab_close_requested.emit(idx)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and idx >= 0:
            if self._close_button_rect(idx).contains(event.position()):
                self._pressed_close_idx = idx
                self.update()
                event.accept()
                return
        self._pressed_close_idx = -1
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_close_idx >= 0:
            idx = self._pressed_close_idx
            self._pressed_close_idx = -1
            self.update()
            if 0 <= idx < self.count() and self._close_button_rect(idx).contains(event.position()):
                self.tab_close_requested.emit(idx)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        cur = self.currentIndex()
        count = self.count()

        # Paint bottom strip divider line across full bar (active tab will seamlessly paint over it)
        p.setPen(QPen(QColor("#c4cedd"), 1.0))
        p.drawLine(0, h - 1, w, h - 1)

        # Pass 1: Paint inactive tabs & Chrome vertical separators
        for i in range(count):
            if i == cur:
                continue
            self._paint_tab(p, i, is_active=False)

        # Pass 2: Paint active tab LAST so its flared concave shoulders sit cleanly on top
        if 0 <= cur < count:
            self._paint_tab(p, cur, is_active=True)

        p.end()

    def _paint_tab(self, p: QPainter, index: int, is_active: bool) -> None:
        body = self._tab_body_rect(index)
        x, top_y, tw, th = body.x(), body.y(), body.width(), body.height()
        h = float(self.height())
        r_top = self.TOP_RADIUS
        r_flare = self.FLARE
        is_hovered = (index == self._hover_idx) and not is_active

        if is_active:
            # Classic Google Chrome curved top + flared concave bottom shoulders
            path = QPainterPath()
            path.moveTo(x - r_flare, h)
            path.quadTo(x, h, x, h - r_flare)
            path.lineTo(x, top_y + r_top)
            path.quadTo(x, top_y, x + r_top, top_y)
            path.lineTo(x + tw - r_top, top_y)
            path.quadTo(x + tw, top_y, x + tw, top_y + r_top)
            path.lineTo(x + tw, h - r_flare)
            path.quadTo(x + tw, h, x + tw + r_flare, h)
            path.closeSubpath()
            p.setBrush(QColor("#ffffff"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPath(path)

            # Crisp top/side hairline contour merging into bottom strip border
            contour = QPainterPath()
            contour.moveTo(x - r_flare, h - 0.5)
            contour.quadTo(x, h - 0.5, x, h - r_flare)
            contour.lineTo(x, top_y + r_top)
            contour.quadTo(x, top_y + 0.5, x + r_top, top_y + 0.5)
            contour.lineTo(x + tw - r_top, top_y + 0.5)
            contour.quadTo(x + tw, top_y + 0.5, x + tw, top_y + r_top)
            contour.lineTo(x + tw, h - r_flare)
            contour.quadTo(x + tw, h - 0.5, x + tw + r_flare, h - 0.5)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor("#c4cedd"), 1.0))
            p.drawPath(contour)
        elif is_hovered:
            # Chrome rounded hover pill
            p.setBrush(QColor("#cfd8e6"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(x + 2.0, top_y + 2.0, tw - 4.0, th - 6.0), 7.0, 7.0)
        else:
            # Subtle vertical divider between adjacent inactive tabs (hidden next to active/hovered)
            nxt = index + 1
            nxt_special = (nxt == self.currentIndex()) or (nxt == self._hover_idx)
            if nxt < self.count() and not nxt_special:
                p.setPen(QPen(QColor("#b6c2d4"), 1.0))
                p.drawLine(QPointF(x + tw + 1.0, top_y + 8.0), QPointF(x + tw + 1.0, h - 9.0))

        # Mini document icon on left
        doc_px = self._doc_icon_active if is_active else self._doc_icon_inactive
        p.drawPixmap(int(x + 10.0), int(top_y + (th - 15.0) / 2.0), doc_px)

        # Tab title text
        font = QFont("Segoe UI", 9)
        font.setWeight(QFont.Weight.DemiBold if is_active else QFont.Weight.Medium)
        p.setFont(font)
        p.setPen(QColor("#0f172a" if is_active else "#334155"))
        text_rect = QRectF(x + 29.0, top_y, max(10.0, tw - 58.0), th)
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.tabText(index))

        # Unified high-contrast nested close micro-button [×]
        cr = self._close_button_rect(index)
        if index == self._pressed_close_idx:
            bg, bd, fg = QColor("#fecaca"), QColor("#ef4444"), QColor("#b91c1c")
        elif index == self._hover_close_idx:
            bg, bd, fg = QColor("#fee2e2"), QColor("#f87171"), QColor("#dc2626")
        else:
            bg, bd, fg = QColor("#dbe3ef"), QColor("#b8c4d6"), QColor("#1e293b")

        p.setBrush(bg)
        p.setPen(QPen(bd, 1.0))
        p.drawRoundedRect(cr, 4.0, 4.0)

        # Mathematically centered vector '×'
        cx, cy = cr.center().x(), cr.center().y()
        r_x = 3.1
        p.setPen(QPen(fg, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(cx - r_x, cy - r_x), QPointF(cx + r_x, cy + r_x))
        p.drawLine(QPointF(cx + r_x, cy - r_x), QPointF(cx - r_x, cy + r_x))


def format_duration(seconds: float) -> str:
    """Format duration in seconds as MM:SS (or H:MM:SS for >= 1 hour)."""
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class FloatingProgressCard(QFrame):
    """
    Sleek CADFlow-style floating progress card anchored at the bottom-center of its parent widget
    (typically OverlayCanvasView). Displays slim 8px blue progress bar, percentage, step detail,
    live Elapsed timer, EMA-smoothed Estimated Time Remaining (ETA), and optional Cancel button.
    """

    cancel_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("FloatingProgressCard")
        self.setStyleSheet(
            """
            QFrame#FloatingProgressCard {
                background-color: rgba(255, 255, 255, 246);
                border: 1px solid #cbd5e1;
                border-radius: 10px;
            }
            QProgressBar#FloatingProgressBar {
                background-color: #e2e8f0;
                border: 1px solid #cbd5e1;
                border-radius: 4px;
                min-height: 8px;
                max-height: 8px;
                text-align: center;
            }
            QProgressBar#FloatingProgressBar::chunk {
                background-color: #2563eb;
                border-radius: 3px;
            }
            QPushButton#FloatingCancelBtn {
                background-color: #ffffff;
                color: #334155;
                border: 1px solid #cbd5e1;
                border-radius: 5px;
                font-size: 11px;
                font-weight: 600;
                padding: 2px 10px;
            }
            QPushButton#FloatingCancelBtn:hover {
                background-color: #fee2e2;
                border-color: #f87171;
                color: #b91c1c;
            }
            QPushButton#FloatingCancelBtn:disabled {
                color: #94a3b8;
                background-color: #f8fafc;
            }
            """
        )

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(15, 23, 42, 46))
        self.setGraphicsEffect(shadow)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(7)

        # Row 1: Pulsing indicator + Title + Percentage
        r1 = QHBoxLayout()
        r1.setSpacing(7)

        self._dot = QLabel()
        self._dot.setFixedSize(8, 8)
        self._dot_bright = True
        self._apply_dot_style()
        r1.addWidget(self._dot)

        self.lbl_title = QLabel("Loading...")
        self.lbl_title.setStyleSheet("font-size: 12px; font-weight: 700; color: #0f172a; background: transparent;")
        r1.addWidget(self.lbl_title, 1)

        self.lbl_pct = QLabel("0%")
        self.lbl_pct.setStyleSheet(
            "font-family: Consolas, 'Courier New', monospace; font-size: 12px; font-weight: 700; "
            "color: #2563eb; background: transparent;"
        )
        r1.addWidget(self.lbl_pct)
        root.addLayout(r1)

        # Row 2: Slim 8px CADFlow-style progress bar
        self.bar = QProgressBar()
        self.bar.setObjectName("FloatingProgressBar")
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        root.addWidget(self.bar)

        # Row 3: Step detail + Elapsed / Est. remaining + Cancel
        r3 = QHBoxLayout()
        r3.setSpacing(8)

        self.lbl_detail = QLabel("")
        self.lbl_detail.setStyleSheet("font-size: 11px; color: #475569; background: transparent;")
        r3.addWidget(self.lbl_detail, 1)

        self.lbl_timing = QLabel("Elapsed 00:00  ·  Est. --:--")
        self.lbl_timing.setStyleSheet(
            "font-family: Consolas, 'Courier New', monospace; font-size: 11px; font-weight: 600; "
            "color: #334155; background: transparent;"
        )
        r3.addWidget(self.lbl_timing)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setObjectName("FloatingCancelBtn")
        self.btn_cancel.setFixedHeight(22)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        self.btn_cancel.setVisible(False)
        r3.addWidget(self.btn_cancel)
        root.addLayout(r3)

        # State tracking
        self._base_title: str = ""
        self._start_ts: float = 0.0
        self._last_step_ts: float = 0.0
        self._current: int = 0
        self._total: int = 1
        self._ema_sec_per_step: Optional[float] = None
        self._cancelled: bool = False

        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._on_tick)

        parent.installEventFilter(self)
        self.hide()

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    def _apply_dot_style(self) -> None:
        col = "#2563eb" if self._dot_bright else "#93c5fd"
        self._dot.setStyleSheet(f"background-color: {col}; border-radius: 4px;")

    def _on_cancel_clicked(self) -> None:
        self._cancelled = True
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.setText("Cancelling...")
        self.lbl_detail.setText("Cancelling operation...")
        self.cancel_requested.emit()

    def reposition(self) -> None:
        p = self.parentWidget()
        if p is None:
            return
        pw, ph = p.width(), p.height()
        card_w = max(320, min(540, pw - 48))
        self.setFixedWidth(card_w)
        self.adjustSize()
        ch = self.height()
        x = max(12, (pw - card_w) // 2)
        y = max(12, ph - ch - 44)  # Clear bottom HUD bar cleanly
        self.move(x, y)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize and self.isVisible():
            self.reposition()
        return super().eventFilter(watched, event)

    def start(
        self,
        title: str,
        total: int,
        detail: str = "",
        cancellable: bool = False,
    ) -> None:
        now = time.monotonic()
        self._base_title = title
        self._start_ts = now
        self._last_step_ts = now
        self._current = 0
        self._total = max(0, int(total))
        self._ema_sec_per_step = None
        self._cancelled = False

        self.btn_cancel.setVisible(cancellable)
        self.btn_cancel.setEnabled(True)
        self.btn_cancel.setText("Cancel")

        if self._total <= 0:
            self.bar.setRange(0, 0)
            self.lbl_pct.setText("...")
            self.lbl_title.setText(title)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(0)
            self.lbl_pct.setText("0%")
            self.lbl_title.setText(f"{title} (0/{self._total})")

        self.lbl_detail.setText(detail)
        self._refresh_timing(now)
        self.reposition()
        self.show()
        self.raise_()
        self._timer.start()

    def update_progress(
        self,
        current: int,
        total: Optional[int] = None,
        detail: Optional[str] = None,
        title: Optional[str] = None,
    ) -> None:
        now = time.monotonic()
        if title is not None:
            self._base_title = title
        if total is not None:
            self._total = max(0, int(total))

        new_cur = max(0, int(current))
        if new_cur > self._current:
            delta = new_cur - self._current
            step_dt = max(0.01, now - self._last_step_ts)
            sec_per_step = step_dt / float(delta)
            if self._ema_sec_per_step is None:
                self._ema_sec_per_step = sec_per_step
            else:
                self._ema_sec_per_step = 0.45 * sec_per_step + 0.55 * self._ema_sec_per_step
            self._last_step_ts = now
            self._current = new_cur
        elif new_cur < self._current:
            self._current = new_cur

        if detail is not None:
            self.lbl_detail.setText(detail)

        if self._total <= 0:
            self.bar.setRange(0, 0)
            self.lbl_pct.setText("...")
            self.lbl_title.setText(self._base_title)
        else:
            clamped = min(self._current, self._total)
            frac = clamped / float(self._total)
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(round(frac * 1000)))
            self.lbl_pct.setText(f"{int(round(frac * 100))}%")
            shown_step = min(clamped + (0 if clamped >= self._total else 1), self._total)
            self.lbl_title.setText(f"{self._base_title} ({shown_step}/{self._total})")

        self._refresh_timing(now)
        if self.isVisible():
            self.reposition()

    def estimate_remaining_seconds(self, now: Optional[float] = None) -> Optional[float]:
        """Compute smooth ETA in seconds using EMA step duration minus elapsed time in current step."""
        if self._total <= 0:
            return None
        if self._current >= self._total:
            return 0.0
        if self._current <= 0:
            return None
        ts = time.monotonic() if now is None else now
        rate = self._ema_sec_per_step
        if rate is None:
            elapsed = max(0.01, ts - self._start_ts)
            rate = elapsed / float(self._current)
        remaining_steps = self._total - self._current
        in_step_elapsed = max(0.0, ts - self._last_step_ts)
        # Keep ETA gently decreasing while a step runs, without dropping prematurely to 0
        raw_eta = remaining_steps * rate - min(in_step_elapsed, rate * 0.85)
        return max(0.5 if remaining_steps > 0 else 0.0, raw_eta)

    def _refresh_timing(self, now: float) -> None:
        elapsed = max(0.0, now - self._start_ts)
        eta = self.estimate_remaining_seconds(now)
        if self._total > 0 and self._current >= self._total:
            eta_str = "Finishing..."
        elif eta is None:
            eta_str = "Est. calculating..."
        else:
            eta_str = f"Est. ~{format_duration(eta)}"
        self.lbl_timing.setText(f"Elapsed {format_duration(elapsed)}  ·  {eta_str}")

    def _on_tick(self) -> None:
        self._dot_bright = not self._dot_bright
        self._apply_dot_style()
        self._refresh_timing(time.monotonic())

    def finish(self) -> float:
        """Stop timer, hide card, and return total elapsed seconds."""
        self._timer.stop()
        elapsed = max(0.0, time.monotonic() - self._start_ts) if self._start_ts > 0 else 0.0
        self.hide()
        return elapsed


class FlowLayout(QLayout):
    """
    Responsive left-to-right wrapping layout (CSS flex-wrap equivalent) for PySide6.
    - Packs child items cleanly left-to-right and wraps overflow onto new rows automatically.
    - Respects horizontal QSizePolicy.Expanding on items (e.g. Opacity slider group fills remaining row width).
    - Vertically centers all items within each row and reports accurate heightForWidth() so
      cards inside a QScrollArea never clip horizontally or leave stale vertical gaps.
    """

    def __init__(self, parent: Optional[QWidget] = None, h_spacing: int = 5, v_spacing: int = 5) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = int(h_spacing)
        self._v_space = int(v_spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def __del__(self) -> None:
        while self._items:
            self.takeAt(0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def horizontalSpacing(self) -> int:
        return self._h_space

    def verticalSpacing(self) -> int:
        return self._v_space

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, max(1, int(width)), 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        max_w = 0
        max_h = 0
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            sz = item.minimumSize()
            sh = item.sizeHint()
            iw = sz.width() if sz.width() > 0 else sh.width()
            ih = sz.height() if sz.height() > 0 else sh.height()
            max_w = max(max_w, iw)
            max_h = max(max_h, ih)
        m = self.contentsMargins()
        return QSize(max_w + m.left() + m.right(), max_h + m.top() + m.bottom())

    def _is_h_expanding(self, item: QLayoutItem) -> bool:
        w = item.widget()
        if w is not None:
            pol = w.sizePolicy().horizontalPolicy()
            return pol in (QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
        return bool(item.expandingDirections() & Qt.Orientation.Horizontal)

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        avail_w = max(1, eff.width())
        hs = self._h_space
        vs = self._v_space

        visible_items: list[QLayoutItem] = []
        for item in self._items:
            w = item.widget()
            if w is not None and w.isHidden():
                continue
            visible_items.append(item)

        if not visible_items:
            return m.top() + m.bottom()

        # Partition items into wrapped rows
        lines: list[list[tuple[QLayoutItem, int, int]]] = []
        cur_line: list[tuple[QLayoutItem, int, int]] = []
        cur_w = 0
        for item in visible_items:
            sh = item.sizeHint()
            iw = max(1, sh.width())
            ih = max(1, sh.height())
            needed = iw if not cur_line else (cur_w + hs + iw)
            if cur_line and needed > avail_w:
                lines.append(cur_line)
                cur_line = [(item, iw, ih)]
                cur_w = iw
            else:
                cur_line.append((item, iw, ih))
                cur_w = needed
        if cur_line:
            lines.append(cur_line)

        y = eff.y()
        for line in lines:
            line_h = max(ih for (_, _, ih) in line)
            base_w = sum(iw for (_, iw, _) in line) + hs * (len(line) - 1)
            extra = max(0, avail_w - base_w)
            exp_indices = [i for i, (it, _, _) in enumerate(line) if self._is_h_expanding(it)]
            per_exp = (extra // len(exp_indices)) if exp_indices else 0
            rem_exp = (extra % len(exp_indices)) if exp_indices else 0

            x = eff.x()
            for i, (item, iw, ih) in enumerate(line):
                w_final = iw
                if i in exp_indices:
                    idx_in_exp = exp_indices.index(i)
                    w_final += per_exp + (1 if idx_in_exp < rem_exp else 0)
                w_final = min(w_final, max(1, eff.right() - x + 1))
                if not test_only:
                    y_centered = y + max(0, (line_h - ih) // 2)
                    item.setGeometry(QRect(x, y_centered, w_final, ih))
                x += w_final + hs
            y += line_h + vs

        total_h = (y - vs - eff.y()) + m.top() + m.bottom()
        return max(m.top() + m.bottom(), total_h)

