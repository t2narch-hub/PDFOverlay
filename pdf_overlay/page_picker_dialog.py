from __future__ import annotations

import os
from typing import List, Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from .models import MM_PER_PT
from .pdf_engine import PDFDocumentManager


def _guess_iso_paper(w_mm: float, h_mm: float) -> str:
    lo, hi = sorted([w_mm, h_mm])
    sizes = [
        ("A4", 210, 297),
        ("A3", 297, 420),
        ("A2", 420, 594),
        ("A1", 594, 841),
        ("A0", 841, 1189),
    ]
    for name, sw, sh in sizes:
        if abs(lo - sw) <= 12 and abs(hi - sh) <= 15:
            return f" ({name})"
    return ""


class PagePickerDialog(QDialog):
    """
    Multi-page PDF thumbnail selection dialog.
    Supports single selection, Ctrl+Click / Shift+Click multi-selection, and double-click confirm.
    Thumbnails render incrementally so large architectural PDF sets open smoothly without freezing.
    """

    def __init__(
        self,
        doc_manager: PDFDocumentManager,
        file_path: str,
        single_select: bool = False,
        initial_page: int = 0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.doc_manager = doc_manager
        self.file_path = file_path
        self.single_select = single_select
        self.selected_pages: List[int] = []

        doc = doc_manager.open_document(file_path)
        self.page_count = len(doc)
        fname = os.path.basename(file_path)

        self.setWindowTitle(f"Select Page(s) — {fname} ({self.page_count} pages)")
        self.resize(980, 680)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        title = QLabel(f"<b>{fname}</b> ({self.page_count} pages)")
        title.setStyleSheet("font-size: 14px; color: #111827;")
        sub_text = (
            "Click a page to select it, or double-click to apply immediately."
            if single_select
            else "Click to select 1 page, hold Ctrl / Shift + Click for multiple pages, or double-click to confirm immediately."
        )
        sub = QLabel(sub_text)
        sub.setStyleSheet("font-size: 12px; color: #6b7280;")
        layout.addWidget(title)
        layout.addWidget(sub)

        self.list_widget = QListWidget()
        self.list_widget.setViewMode(QListWidget.ViewMode.IconMode)
        self.list_widget.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list_widget.setMovement(QListWidget.Movement.Static)
        self.list_widget.setIconSize(QSize(190, 140))
        self.list_widget.setGridSize(QSize(214, 186))
        self.list_widget.setSpacing(8)
        self.list_widget.setWordWrap(True)
        self.list_widget.setUniformItemSizes(True)
        if single_select:
            self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        else:
            self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        self.list_widget.setStyleSheet(
            """
            QListWidget {
                background: #f3f4f6;
                border: 1px solid #d1d5db;
                border-radius: 6px;
                padding: 6px;
            }
            QListWidget::item {
                background: #ffffff;
                border: 2px solid #e5e7eb;
                border-radius: 6px;
                padding: 4px;
                color: #1f2937;
            }
            QListWidget::item:hover {
                border-color: #93c5fd;
            }
            QListWidget::item:selected {
                border-color: #2563eb;
                background: #eff6ff;
                color: #1e3a8a;
            }
            """
        )

        # Placeholder icon
        placeholder = QPixmap(190, 140)
        placeholder.fill(Qt.GlobalColor.white)
        placeholder_icon = QIcon(placeholder)

        for p in range(self.page_count):
            rect = doc[p].rect
            w_mm = rect.width * MM_PER_PT
            h_mm = rect.height * MM_PER_PT
            iso = _guess_iso_paper(w_mm, h_mm)
            label = f"Page {p + 1}\n{w_mm:.0f} × {h_mm:.0f} mm{iso}"
            item = QListWidgetItem(placeholder_icon, label)
            item.setData(Qt.ItemDataRole.UserRole, p)
            item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
            self.list_widget.addItem(item)

        if 0 <= initial_page < self.page_count:
            self.list_widget.item(initial_page).setSelected(True)
            self.list_widget.setCurrentRow(initial_page)

        self.list_widget.itemSelectionChanged.connect(self._update_info)
        self.list_widget.itemDoubleClicked.connect(self._on_double_click)
        layout.addWidget(self.list_widget, 1)

        footer = QHBoxLayout()
        self.info_label = QLabel("1 page selected")
        self.info_label.setStyleSheet("font-size: 13px; color: #374151;")
        footer.addWidget(self.info_label)
        footer.addStretch()

        if not single_select:
            btn_all = QPushButton("Select All")
            btn_all.clicked.connect(self.list_widget.selectAll)
            footer.addWidget(btn_all)

        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(self.reject)
        footer.addWidget(btn_cancel)

        self.btn_confirm = QPushButton("Confirm Selection")
        self.btn_confirm.setStyleSheet(
            "QPushButton { background: #2563eb; color: white; border: none; padding: 7px 16px; border-radius: 5px; font-weight: 600; }"
            "QPushButton:hover { background: #1d4ed8; }"
            "QPushButton:disabled { background: #93c5fd; }"
        )
        self.btn_confirm.clicked.connect(self._confirm)
        footer.addWidget(self.btn_confirm)
        layout.addLayout(footer)

        self._update_info()

        # Incremental thumbnail rendering timer
        self._next_render_idx = 0
        self._timer = QTimer(self)
        self._timer.setInterval(8)
        self._timer.timeout.connect(self._render_next_thumbnail)
        self._timer.start()

    def _render_next_thumbnail(self) -> None:
        if self._next_render_idx >= self.page_count:
            self._timer.stop()
            return
        p = self._next_render_idx
        self._next_render_idx += 1
        try:
            samples, w, h = self.doc_manager.render_thumbnail_rgb(self.file_path, p, max_w=190, max_h=140)
            qimg = QImage(samples, w, h, w * 3, QImage.Format.Format_RGB888).copy()
            pix = QPixmap.fromImage(qimg)
            item = self.list_widget.item(p)
            if item is not None:
                item.setIcon(QIcon(pix))
        except Exception:
            pass

    def _get_selected_indices(self) -> List[int]:
        pages = [item.data(Qt.ItemDataRole.UserRole) for item in self.list_widget.selectedItems()]
        pages.sort()
        return pages

    def _update_info(self) -> None:
        pages = self._get_selected_indices()
        if not pages:
            self.info_label.setText("0 page(s) selected")
            self.btn_confirm.setEnabled(False)
        else:
            shown = ", ".join(str(p + 1) for p in pages[:12])
            if len(pages) > 12:
                shown += f" ... (+{len(pages) - 12} more)"
            self.info_label.setText(f"Selected ({len(pages)}): Page {shown}")
            self.btn_confirm.setEnabled(True)

    def _on_double_click(self, item: QListWidgetItem) -> None:
        self.selected_pages = [int(item.data(Qt.ItemDataRole.UserRole))]
        self._timer.stop()
        self.accept()

    def _confirm(self) -> None:
        pages = self._get_selected_indices()
        if not pages:
            return
        self.selected_pages = pages
        self._timer.stop()
        self.accept()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


def pick_pdf_pages(
    doc_manager: PDFDocumentManager,
    file_path: str,
    single_select: bool = False,
    initial_page: int = 0,
    parent=None,
) -> Optional[List[int]]:
    dlg = PagePickerDialog(
        doc_manager=doc_manager,
        file_path=file_path,
        single_select=single_select,
        initial_page=initial_page,
        parent=parent,
    )
    if dlg.exec() == QDialog.DialogCode.Accepted:
        return dlg.selected_pages
    return None
