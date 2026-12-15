from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QListView,
    QMenu,
    QPushButton,
    QStyledItemDelegate,
    QTabBar,
    QWidget,
)


def _apply_win11_rounded_corners(widget: QWidget) -> None:
    """
    Use Windows 11 native DWM hardware rounded corners (DWMWA_WINDOW_CORNER_PREFERENCE = 33).
    Avoids WA_TranslucentBackground so popup menus & dropdowns NEVER flash black corners!
    """
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwmwa_corner = 33
        dwmwcp_round = ctypes.c_int(2)  # DWMWCP_ROUND (8px native Win11 rounded corners + shadow)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(dwmwa_corner),
            ctypes.byref(dwmwcp_round),
            ctypes.sizeof(dwmwcp_round),
        )
    except Exception:
        pass


FLUENT_MENU_QSS = """
QMenu {
    background-color: #ffffff;
    color: #111827;
    border: 1px solid #cbd5e1;
    padding: 5px;
    font-size: 12px;
}
QMenu::item {
    background-color: transparent;
    color: #111827;
    padding: 6px 26px 6px 12px;
    margin: 1px 0px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #eff6ff;
    color: #1d4ed8;
}
QMenu::item:disabled {
    color: #9ca3af;
}
QMenu::separator {
    height: 1px;
    background: #e5e7eb;
    margin: 4px 8px;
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
    color: #111827;
    border: 1px solid #cbd5e1;
    padding: 4px;
    outline: none;
    font-size: 12px;
}
QListView::item {
    background-color: transparent;
    color: #111827;
    padding: 0px 10px;
    border-radius: 5px;
}
QListView::item:hover {
    background-color: #f1f5f9;
    color: #111827;
}
QListView::item:selected {
    background-color: #eff6ff;
    color: #1d4ed8;
    font-weight: 600;
}
"""


class FluentItemDelegate(QStyledItemDelegate):
    """Provides explicit fixed row height so FluentComboBox popup rows NEVER overlap vertically."""

    ROW_HEIGHT: int = 28

    def sizeHint(self, option, index) -> QSize:
        sz = super().sizeHint(option, index)
        return QSize(sz.width() + 24, self.ROW_HEIGHT)


class FluentMenu(QMenu):
    """Windows 11 DWM hardware-rounded popup menu (zero black-corner flash)."""

    def __init__(self, title: str = "", parent=None) -> None:
        super().__init__(title, parent)
        self.setStyleSheet(FLUENT_MENU_QSS)

    def showEvent(self, event) -> None:
        _apply_win11_rounded_corners(self)
        super().showEvent(event)


class FluentComboBox(QComboBox):
    """
    Windows 11 Fluent-style dropdown:
    - Always opens cleanly BELOW the button (combobox-popup: 0).
    - Uses native Win11 DWM rounded corners (opaque HWND -> zero black-corner flash!).
    - Crisp fixed-height rows with zero overlap and soft rounded hover pills.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        view = QListView(self)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setUniformItemSizes(True)
        view.setSpacing(2)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setItemDelegate(FluentItemDelegate(view))
        view.setStyleSheet(FLUENT_COMBO_POPUP_QSS)
        self.setView(view)

        popup = self.view().window()
        popup.setStyleSheet("background-color: #ffffff; border: none;")

    def showPopup(self) -> None:
        popup = self.view().window()
        _apply_win11_rounded_corners(popup)
        super().showPopup()
        _apply_win11_rounded_corners(popup)
        min_w = max(self.width(), self.view().sizeHintForColumn(0) + 32, 112)
        vis_rows = min(self.count(), self.maxVisibleItems(), 10)
        target_h = vis_rows * (FluentItemDelegate.ROW_HEIGHT + 4) + 12
        popup.setFixedSize(min_w, target_h)
        below = self.mapToGlobal(QPoint(0, self.height() + 3))
        popup.move(below)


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
