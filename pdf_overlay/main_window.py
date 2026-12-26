from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Tuple
import uuid

from PySide6.QtCore import QPoint, QSettings, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QDragEnterEvent, QDropEvent, QFont, QIcon, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFontComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .batch_dialog import BatchOverlayDialog, BatchOverlayWorker
from .batch_engine import BatchConfig, BatchScanResult
from .canvas_view import OverlayCanvasView
from .dxf_exporter import export_overlay_dxf
from .icons import make_cad_icon
from .layer_panel import LayerPanel, _format_scale, _parse_scale_text
from .models import DEFAULT_COLORS, DimensionItem, LayerModel, MM_PER_PT, ProjectTabState, STANDARD_SCALES, TextNoteItem
from .page_picker_dialog import pick_pdf_pages
from .pdf_engine import PDFDocumentManager
from .pdf_exporter import ExportCancelledError, export_layered_pdf
from .resources import qss_url, resource_path
from .ui_widgets import CenteredVectorButton, ChromeTabBar, FloatingProgressCard, FluentComboBox, FluentMenu, format_duration
from .update_dialog import UpdateDialog, make_update_icon
from .updater import (
    AppUpdateController,
    ReleaseInfo,
    can_overwrite_exe,
    cleanup_old_update_artifacts,
    current_exe_path,
    current_version_label,
    launch_windows_self_update,
)


class ExportWorker(QThread):
    progress = Signal(int, int, str)
    finished_ok = Signal(int, float, float, str)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(
        self,
        output_path: str,
        layers: List[LayerModel],
        dimensions: List[DimensionItem],
        text_notes: List[TextNoteItem],
        doc_manager: PDFDocumentManager,
        export_mode: str,
        dpi: int,
        blend_mode: str,
        enhance_thin_lines: bool,
        include_hidden_layers: bool,
        export_dimensions: bool,
    ) -> None:
        super().__init__()
        self.output_path = output_path
        self.layers = layers
        self.dimensions = dimensions
        self.text_notes = text_notes
        self.doc_manager = doc_manager
        self.export_mode = export_mode
        self.dpi = dpi
        self.blend_mode = blend_mode
        self.enhance_thin_lines = enhance_thin_lines
        self.include_hidden_layers = include_hidden_layers
        self.export_dimensions = export_dimensions
        self._cancel_flag = False

    def request_cancel(self) -> None:
        self._cancel_flag = True

    def run(self) -> None:
        try:
            count, w_mm, h_mm = export_layered_pdf(
                output_path=self.output_path,
                layers=self.layers,
                dimensions=self.dimensions,
                text_notes=self.text_notes,
                doc_manager=self.doc_manager,
                export_mode=self.export_mode,
                dpi=self.dpi,
                blend_mode=self.blend_mode,
                enhance_thin_lines=self.enhance_thin_lines,
                include_hidden_layers=self.include_hidden_layers,
                export_dimensions=self.export_dimensions,
                progress_cb=lambda cur, tot, msg: self.progress.emit(cur, tot, msg),
                cancel_check=lambda: self._cancel_flag,
            )
            self.finished_ok.emit(count, w_mm, h_mm, self.output_path)
        except ExportCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class DxfExportWorker(QThread):
    progress = Signal(int, int, str)
    finished_ok = Signal(dict, str)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(
        self,
        output_path: str,
        layers: List[LayerModel],
        dimensions: List[DimensionItem],
        text_notes: List[TextNoteItem],
        doc_manager: PDFDocumentManager,
        include_hidden_layers: bool = False,
        export_dimensions: bool = True,
    ) -> None:
        super().__init__()
        self.output_path = output_path
        self.layers = layers
        self.dimensions = dimensions
        self.text_notes = text_notes
        self.doc_manager = doc_manager
        self.include_hidden_layers = include_hidden_layers
        self.export_dimensions = export_dimensions
        self._cancel_flag = False

    def request_cancel(self) -> None:
        self._cancel_flag = True

    def run(self) -> None:
        try:
            summary = export_overlay_dxf(
                output_path=self.output_path,
                layers=self.layers,
                doc_manager=self.doc_manager,
                dimensions=self.dimensions,
                text_notes=self.text_notes,
                include_hidden_layers=self.include_hidden_layers,
                export_dimensions=self.export_dimensions,
                progress_cb=lambda cur, tot, msg: self.progress.emit(cur, tot, msg),
                cancel_check=lambda: self._cancel_flag,
            )
            self.finished_ok.emit(summary, self.output_path)
        except ExportCancelledError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class QuickTextDialog(QDialog):
    """PDF-XChange-style Quick Text editor: Windows fonts (default Arial), size, boundary, background fill."""

    def __init__(self, note: TextNoteItem, is_new: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Add Quick Text" if is_new else "Edit Quick Text")
        self.setModal(True)
        self.resize(450, 395)

        self._text_color = note.text_color
        self._border_color = note.border_color
        self._bg_color = note.bg_color

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        layout.addWidget(QLabel("<b>Text Content:</b>"))
        self.txt_edit = QPlainTextEdit(note.text)
        self.txt_edit.setPlaceholderText("Enter note text (multi-line supported)...")
        self.txt_edit.setFixedHeight(78)
        self.txt_edit.setStyleSheet(
            "QPlainTextEdit { background: #ffffff; color: #111827; border: 1px solid #cbd5e1; border-radius: 5px; padding: 4px; }"
        )
        layout.addWidget(self.txt_edit)

        form = QFormLayout()
        form.setSpacing(7)

        # Font row
        font_row = QHBoxLayout()
        self.cmb_font = QFontComboBox()
        self.cmb_font.setCurrentFont(QFont(note.font_family or "Arial"))
        font_row.addWidget(self.cmb_font, 1)

        self.spn_size = QDoubleSpinBox()
        self.spn_size.setRange(1.0, 72.0)
        self.spn_size.setDecimals(1)
        self.spn_size.setSingleStep(1.0)
        self.spn_size.setSuffix(" pt")
        self.spn_size.setValue(note.font_size)
        self.spn_size.setFixedWidth(80)
        font_row.addWidget(self.spn_size)
        form.addRow("Font & Size:", font_row)

        # Style & Text Color row
        style_row = QHBoxLayout()
        self.chk_bold = QCheckBox("Bold")
        self.chk_bold.setChecked(note.bold)
        self.chk_italic = QCheckBox("Italic")
        self.chk_italic.setChecked(note.italic)
        self.btn_text_col = QPushButton("Color")
        self.btn_text_col.setFixedWidth(70)
        self.btn_text_col.clicked.connect(self._pick_text_color)
        style_row.addWidget(self.chk_bold)
        style_row.addWidget(self.chk_italic)
        style_row.addWidget(QLabel("  Text:"))
        style_row.addWidget(self.btn_text_col)
        style_row.addStretch()
        form.addRow("Style:", style_row)

        # Boundary (Border) row
        border_row = QHBoxLayout()
        self.chk_border = QCheckBox("Show Boundary")
        self.chk_border.setChecked(note.show_border)
        self.btn_border_col = QPushButton("Border")
        self.btn_border_col.setFixedWidth(70)
        self.btn_border_col.clicked.connect(self._pick_border_color)
        self.spn_border_w = QDoubleSpinBox()
        self.spn_border_w.setRange(0.2, 5.0)
        self.spn_border_w.setDecimals(1)
        self.spn_border_w.setSingleStep(0.2)
        self.spn_border_w.setSuffix(" pt")
        self.spn_border_w.setValue(note.border_width)
        self.spn_border_w.setFixedWidth(78)
        border_row.addWidget(self.chk_border)
        border_row.addWidget(self.btn_border_col)
        border_row.addWidget(self.spn_border_w)
        border_row.addStretch()
        form.addRow("Boundary:", border_row)

        # Background Fill row
        bg_row = QHBoxLayout()
        self.chk_bg = QCheckBox("Fill Background")
        self.chk_bg.setChecked(note.fill_background)
        self.btn_bg_col = QPushButton("Fill")
        self.btn_bg_col.setFixedWidth(70)
        self.btn_bg_col.clicked.connect(self._pick_bg_color)
        self.spn_bg_op = QSpinBox()
        self.spn_bg_op.setRange(10, 100)
        self.spn_bg_op.setSingleStep(10)
        self.spn_bg_op.setSuffix("%")
        self.spn_bg_op.setValue(note.bg_opacity)
        self.spn_bg_op.setFixedWidth(72)
        bg_row.addWidget(self.chk_bg)
        bg_row.addWidget(self.btn_bg_col)
        bg_row.addWidget(self.spn_bg_op)
        bg_row.addStretch()
        form.addRow("Background:", bg_row)

        layout.addLayout(form)

        # Live preview box
        self.lbl_preview = QLabel("Sample Text Preview")
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setFixedHeight(58)
        layout.addWidget(self.lbl_preview)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        # Live update connections
        self.txt_edit.textChanged.connect(self._refresh_preview)
        self.cmb_font.currentFontChanged.connect(self._refresh_preview)
        self.spn_size.valueChanged.connect(self._refresh_preview)
        self.chk_bold.toggled.connect(self._refresh_preview)
        self.chk_italic.toggled.connect(self._refresh_preview)
        self.chk_border.toggled.connect(self._refresh_preview)
        self.spn_border_w.valueChanged.connect(self._refresh_preview)
        self.chk_bg.toggled.connect(self._refresh_preview)
        self.spn_bg_op.valueChanged.connect(self._refresh_preview)

        self._refresh_swatches()
        self._refresh_preview()
        self.txt_edit.setFocus()
        self.txt_edit.selectAll()

    def _style_swatch(self, btn: QPushButton, hex_col: str) -> None:
        c = QColor(hex_col)
        luma = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
        fg = "#111827" if luma > 155 else "#ffffff"
        btn.setStyleSheet(
            f"QPushButton {{ background: {hex_col}; color: {fg}; border: 1px solid #64748b; border-radius: 4px; font-weight: 600; }}"
        )

    def _refresh_swatches(self) -> None:
        self._style_swatch(self.btn_text_col, self._text_color)
        self._style_swatch(self.btn_border_col, self._border_color)
        self._style_swatch(self.btn_bg_col, self._bg_color)

    def _pick_text_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._text_color), self, "Select Text Color")
        if c.isValid():
            self._text_color = c.name()
            self._refresh_swatches()
            self._refresh_preview()

    def _pick_border_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._border_color), self, "Select Boundary Color")
        if c.isValid():
            self._border_color = c.name()
            self._refresh_swatches()
            self._refresh_preview()

    def _pick_bg_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._bg_color), self, "Select Background Color")
        if c.isValid():
            self._bg_color = c.name()
            self._refresh_swatches()
            self._refresh_preview()

    def _refresh_preview(self) -> None:
        txt = self.txt_edit.toPlainText().strip() or "Sample Text Preview"
        self.lbl_preview.setText(txt)
        fam = self.cmb_font.currentFont().family()
        disp_pt = max(8.0, min(20.0, self.spn_size.value()))
        weight = "bold" if self.chk_bold.isChecked() else "normal"
        style = "italic" if self.chk_italic.isChecked() else "normal"
        bg_c = QColor(self._bg_color)
        bg_css = (
            f"rgba({bg_c.red()},{bg_c.green()},{bg_c.blue()},{self.spn_bg_op.value()/100.0:.2f})"
            if self.chk_bg.isChecked()
            else "transparent"
        )
        border_css = (
            f"{max(1, int(round(self.spn_border_w.value())))}px solid {self._border_color}"
            if self.chk_border.isChecked()
            else "1px dashed #cbd5e1"
        )
        self.lbl_preview.setStyleSheet(
            f"QLabel {{ font-family: '{fam}'; font-size: {disp_pt:.1f}pt; font-weight: {weight}; font-style: {style}; "
            f"color: {self._text_color}; background: {bg_css}; border: {border_css}; border-radius: 3px; padding: 4px; }}"
        )

    def _on_accept(self) -> None:
        if not self.txt_edit.toPlainText().strip():
            QMessageBox.information(self, "Quick Text", "Please enter some text.")
            return
        self.accept()

    def apply_to_note(self, note: TextNoteItem) -> None:
        note.text = self.txt_edit.toPlainText().strip()
        note.font_family = self.cmb_font.currentFont().family()
        note.font_size = float(self.spn_size.value())
        note.bold = self.chk_bold.isChecked()
        note.italic = self.chk_italic.isChecked()
        note.text_color = self._text_color
        note.show_border = self.chk_border.isChecked()
        note.border_color = self._border_color
        note.border_width = float(self.spn_border_w.value())
        note.fill_background = self.chk_bg.isChecked()
        note.bg_color = self._bg_color
        note.bg_opacity = int(self.spn_bg_op.value())


class ExportOptionsDialog(QDialog):
    """Export options modal: Raster + Layers (lightweight flattened) vs Vector + Layers."""

    def __init__(
        self,
        layers: List[LayerModel],
        dim_count: int,
        note_count: int,
        export_mode: str,
        dpi: int,
        blend_mode: str,
        enhance_thin_lines: bool,
        export_dims: bool,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export Overlay PDF — Options")
        self.setModal(True)
        self.resize(510, 350)

        visible_layers = [l for l in layers if l.visible]
        ref = next((l for l in layers if l.is_reference), layers[0])
        w_mm = ref.page_width_pt * MM_PER_PT
        h_mm = ref.page_height_pt * MM_PER_PT

        extras = []
        if dim_count:
            extras.append(f"{dim_count} measurement(s)")
        if note_count:
            extras.append(f"{note_count} text note(s)")
        extra_str = (" + " + ", ".join(extras)) if extras else ""

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        summary = QLabel(
            f"<b>Sheet Size:</b> {w_mm:.1f} × {h_mm:.1f} mm  |  "
            f"<b>Visible Layers:</b> {len(visible_layers)} PDF layer(s){extra_str}"
            "<br><span style='color:#4b5563;font-size:11px;'>"
            "All original CAD layers inside imported PDFs will be stripped and replaced with "
            "1 clean toggleable PDF Layer (OCG) per file.</span>"
        )
        summary.setWordWrap(True)
        summary.setStyleSheet(
            "background: #eff6ff; border: 1px solid #bfdbfe; padding: 8px; border-radius: 6px; color: #1e3a8a;"
        )
        layout.addWidget(summary)

        layout.addWidget(QLabel("<b>Select Export Mode:</b>"))

        self.rad_raster = QRadioButton(
            "Raster + Layers (Flattened Lines, Keep OCG Layers — Lightweight)"
        )
        self.rad_raster.setStyleSheet("font-weight: 600; color: #111827;")
        desc_r = QLabel(
            "   • Rasterizes & flattens all lines into 1 uniform lightweight image per PDF (16-shade Indexed PNG).\n"
            "   • Keeps 1 toggleable PDF Layer per file in PDF-XChange Editor / Acrobat with much smaller file size."
        )
        desc_r.setStyleSheet("color: #4b5563; font-size: 11px;")

        self.rad_vector = QRadioButton(
            "Vector + Layers (Preserve Vector Lines + Keep OCG Layers)"
        )
        self.rad_vector.setStyleSheet("font-weight: 600; color: #111827;")
        desc_v = QLabel(
            "   • Preserves infinite-zoom vector CAD geometry while stripping source CAD layers into 1 OCG per file.\n"
            "   • Automatically normalizes rotated pages (90°/180°/270°) to match preview orientation."
        )
        desc_v.setStyleSheet("color: #4b5563; font-size: 11px;")

        if export_mode == "vector_ocg":
            self.rad_vector.setChecked(True)
        else:
            self.rad_raster.setChecked(True)

        layout.addWidget(self.rad_raster)
        layout.addWidget(desc_r)
        layout.addWidget(self.rad_vector)
        layout.addWidget(desc_v)

        form = QFormLayout()
        self.cmb_dpi = FluentComboBox()
        for d in (200, 300, 350, 400, 450):
            self.cmb_dpi.addItem(f"{d} DPI" + (" (Recommended)" if d == 300 else ""), d)
        idx_d = self.cmb_dpi.findData(dpi)
        self.cmb_dpi.setCurrentIndex(idx_d if idx_d >= 0 else 1)
        form.addRow("Raster DPI:", self.cmb_dpi)

        self.cmb_blend = FluentComboBox()
        self.cmb_blend.addItem("Multiply (Recommended for Overlays)", "multiply")
        self.cmb_blend.addItem("Darken", "darken")
        idx_b = self.cmb_blend.findData(blend_mode)
        self.cmb_blend.setCurrentIndex(idx_b if idx_b >= 0 else 0)
        form.addRow("Blend Mode:", self.cmb_blend)
        layout.addLayout(form)

        self.chk_boost = QCheckBox("Enhance thin CAD lines")
        self.chk_boost.setChecked(enhance_thin_lines)
        layout.addWidget(self.chk_boost)

        self.chk_dims = QCheckBox("Export Dimensions & Text Notes on separate toggleable PDF Layers")
        self.chk_dims.setChecked(export_dims)
        layout.addWidget(self.chk_dims)

        self.rad_raster.toggled.connect(lambda checked: self.cmb_dpi.setEnabled(checked))
        self.cmb_dpi.setEnabled(self.rad_raster.isChecked())

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("Choose File & Export PDF...")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def get_settings(self) -> Tuple[str, int, str, bool, bool]:
        mode = "raster_ocg" if self.rad_raster.isChecked() else "vector_ocg"
        return (
            mode,
            int(self.cmb_dpi.currentData()),
            str(self.cmb_blend.currentData()),
            self.chk_boost.isChecked(),
            self.chk_dims.isChecked(),
        )


class CalibrateScaleDialog(QDialog):
    """CADFlow-style 2-Point Scale (Calibrate 1:1) dialog with full float64 precision, mm/m units & Re-pick."""

    def __init__(
        self,
        measured_paper_mm: float,
        ref_scale: float,
        active_layer_name: str,
        is_active_ref: bool,
        parent=None,
        *,
        dist_sheet_pt: Optional[float] = None,
        dist_local_pt: Optional[float] = None,
        active_scale: Optional[float] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Scale by 2 Points — Calibrate 1:1")
        self.setModal(True)
        self.setMinimumWidth(520)

        self._dist_sheet_pt = (
            float(dist_sheet_pt)
            if (dist_sheet_pt is not None and dist_sheet_pt > 1e-6)
            else max(float(measured_paper_mm) / MM_PER_PT, 1e-6)
        )
        self._dist_local_pt = (
            float(dist_local_pt)
            if (dist_local_pt is not None and dist_local_pt > 1e-6)
            else self._dist_sheet_pt
        )
        self._ref_scale = max(1e-6, float(ref_scale))
        self._active_scale = max(1e-6, float(active_scale if active_scale is not None else ref_scale))
        self._active_layer_name = active_layer_name
        self._is_active_ref = bool(is_active_ref)
        self._unit: str = "mm"
        self._nearest_std: float = 100.0

        self.selected_scale: Optional[float] = None
        self.update_ref: bool = is_active_ref
        self.repick_requested: bool = False

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 14, 16, 14)

        self.lbl_info = QLabel()
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setStyleSheet(
            "background: #f3f4f6; padding: 8px 10px; border-radius: 6px; font-size: 12px; color: #1e293b;"
        )
        layout.addWidget(self.lbl_info)

        # Real-world distance input + mm / m unit selector
        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        lbl_real = QLabel("Known real-world distance:")
        lbl_real.setStyleSheet("font-weight: 600; color: #111827;")
        input_row.addWidget(lbl_real)

        self.spn_real_mm = QDoubleSpinBox()
        self.spn_real_mm.setRange(0.001, 10_000_000.0)
        self.spn_real_mm.setDecimals(1)
        self.spn_real_mm.setMinimumWidth(145)
        self.spn_real_mm.setStyleSheet("font-family: Consolas, monospace; font-size: 13px; font-weight: 600;")
        input_row.addWidget(self.spn_real_mm, 1)

        self.cmb_unit = FluentComboBox()
        self.cmb_unit.addItems(["mm", "m"])
        self.cmb_unit.setFixedWidth(68)
        self.cmb_unit.currentTextChanged.connect(self._on_unit_changed)
        input_row.addWidget(self.cmb_unit)
        layout.addLayout(input_row)

        # Live exact 1:1 scale preview card
        self.lbl_preview = QLabel()
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet(
            "font-family: Consolas, monospace; font-size: 11px; "
            "background: #eff6ff; color: #1e3a8a; border: 1px solid #bfdbfe; "
            "padding: 8px 10px; border-radius: 6px;"
        )
        layout.addWidget(self.lbl_preview)

        # Target radio buttons (default = Active Layer when active != REF, matching Auto-Grid!)
        self.rad_ref = QRadioButton("Apply to Reference Drawing Scale (1:N)")
        self.rad_layer = QRadioButton(f"Apply to Active Layer Scale ('{active_layer_name}')")
        if is_active_ref:
            self.rad_ref.setChecked(True)
            self.rad_layer.setEnabled(False)
        else:
            self.rad_layer.setChecked(True)
        self.rad_ref.toggled.connect(self._on_target_changed)
        layout.addWidget(self.rad_ref)
        layout.addWidget(self.rad_layer)

        # Action row: Re-pick | Cancel | Use 1:<nearest> | Apply Exact (1:N)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.btn_repick = QPushButton("Re-pick 2 Points")
        self.btn_repick.clicked.connect(self._on_repick)
        btn_row.addWidget(self.btn_repick)

        btn_row.addStretch()

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_nearest = QPushButton("Use 1:100")
        self.btn_nearest.clicked.connect(self._on_apply_nearest)
        btn_row.addWidget(self.btn_nearest)

        self.btn_exact = QPushButton("Apply Exact")
        self.btn_exact.setDefault(True)
        self.btn_exact.setMinimumWidth(165)
        self.btn_exact.setStyleSheet(
            "QPushButton { background: #1d4ed8; color: white; font-weight: 600; padding: 5px 12px; border-radius: 5px; border: none; }"
            "QPushButton:hover { background: #1e40af; }"
        )
        self.btn_exact.clicked.connect(self._on_apply_exact)
        btn_row.addWidget(self.btn_exact)
        layout.addLayout(btn_row)

        # Initialize value from active target's current scale
        init_paper_mm = self._target_paper_pt() * MM_PER_PT
        init_scale = self._ref_scale if self.rad_ref.isChecked() else self._active_scale
        self.spn_real_mm.setValue(max(1.0, round(init_paper_mm * init_scale, 0)))
        self.spn_real_mm.valueChanged.connect(self._update_preview)
        self._update_preview()

        # Select spinbox text on open so user can immediately type real dimension & press Enter
        self.spn_real_mm.setFocus()
        self.spn_real_mm.selectAll()

    def _target_paper_pt(self) -> float:
        return self._dist_sheet_pt if self.rad_ref.isChecked() else self._dist_local_pt

    def _real_mm(self) -> float:
        val = float(self.spn_real_mm.value())
        return val * 1000.0 if self._unit == "m" else val

    def _exact_scale(self) -> float:
        pt = max(1e-6, self._target_paper_pt())
        return max(1e-4, (self._real_mm() / pt) / MM_PER_PT)

    def _on_unit_changed(self, new_unit: str) -> None:
        if new_unit == self._unit:
            return
        real_mm = self._real_mm()
        self._unit = new_unit
        self.spn_real_mm.blockSignals(True)
        if new_unit == "m":
            self.spn_real_mm.setDecimals(3)
            self.spn_real_mm.setValue(max(0.001, round(real_mm / 1000.0, 3)))
        else:
            self.spn_real_mm.setDecimals(1)
            self.spn_real_mm.setValue(max(0.1, round(real_mm, 1)))
        self.spn_real_mm.blockSignals(False)
        self._update_preview()

    def _on_target_changed(self) -> None:
        self._update_preview()

    def _update_preview(self) -> None:
        is_ref = self.rad_ref.isChecked()
        paper_mm = self._target_paper_pt() * MM_PER_PT
        cur_scale = self._ref_scale if is_ref else self._active_scale
        target_label = "Reference sheet" if is_ref else f"Active PDF '{self._active_layer_name}' (native paper)"
        self.lbl_info.setText(
            f"Measured on {target_label}: <b>{paper_mm:.4f} mm</b><br>"
            f"At current scale ({_format_scale(cur_scale)}): <b>{paper_mm * cur_scale:.1f} mm</b>"
        )

        exact = self._exact_scale()
        nearest = float(min(STANDARD_SCALES, key=lambda s: abs(s - exact)))
        self._nearest_std = nearest

        if is_ref:
            line2 = f"Reference sheet & all calibrated layers will sync to 1 : {exact:.4f}"
        else:
            eff = exact / self._ref_scale
            line2 = (
                f"Overlay on REF ({_format_scale(self._ref_scale)}): {eff:.4f}×  →  "
                f"1:1 real-world match (Dim reads {self._real_mm():.1f} mm)"
            )
        self.lbl_preview.setText(
            f"Exact 1:1 scale:  1 : {exact:.4f}   |   Nearest standard: 1:{int(round(nearest))}\n{line2}"
        )
        self.btn_nearest.setText(f"Use 1:{int(round(nearest))}")
        self.btn_exact.setText(f"Apply Exact (1:{exact:.4f})")

    def _on_repick(self) -> None:
        self.repick_requested = True
        self.reject()

    def _on_apply_nearest(self) -> None:
        self.selected_scale = float(self._nearest_std)
        self.update_ref = self.rad_ref.isChecked()
        self.accept()

    def _on_apply_exact(self) -> None:
        self.selected_scale = float(self._exact_scale())
        self.update_ref = self.rad_ref.isChecked()
        self.accept()

    def get_result(self) -> Tuple[float, bool]:
        return (self._real_mm(), self.rad_ref.isChecked())


class GridAutoScaleDialog(QDialog):
    """Confirmation dialog for 1-click Construction Grid detection & exact float64 scale calibration."""

    def __init__(
        self,
        result,
        layer_name: str,
        is_target_ref: bool,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Auto-Scale by Construction Grid")
        self.setModal(True)
        self.setMinimumWidth(460)
        self.selected_scale: Optional[float] = None
        self.update_ref: bool = True
        self.manual_calib_requested: bool = False

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        has_scale = result.recommended_scale is not None and result.consensus_bays > 0
        if has_scale:
            ratio = float(result.recommended_scale)
            nearest = float(result.nearest_standard_scale or ratio)
            hdr = QLabel(
                f"<b>{layer_name}</b> — Detected <b>{len(result.grids)}</b> grid axes · "
                f"<b>{result.consensus_bays}/{max(result.total_adjacent_bays, result.consensus_bays)}</b> "
                f"bays matched consensus scale"
            )
            hdr.setWordWrap(True)
            lay.addWidget(hdr)

            lines: List[str] = []
            for bay in result.bays[:6]:
                lines.append(
                    f"  {bay.grid_a} ↔ {bay.grid_b}   |   {bay.raw_text} ({bay.dim_value_mm:.0f} mm)"
                    f"   |   {bay.paper_dist_mm:.2f} mm  →  1 : {bay.implied_scale:.4f}"
                )
            if len(result.bays) > 6:
                lines.append(f"  … +{len(result.bays) - 6} more")
            box = QLabel("\n".join(lines))
            box.setStyleSheet(
                "font-family: Consolas, monospace; font-size: 11px; "
                "background: #f3f4f6; padding: 8px 10px; border-radius: 6px;"
            )
            lay.addWidget(box)

            note = QLabel(
                "Detected slight Fit-to-Page / PDF coordinate drift — Apply Exact preserves full float64 precision."
                if (result.is_fit_to_page or abs(ratio - nearest) > 1e-4)
                else f"Matches standard metric scale 1:{int(round(nearest))} (confidence {int(round(result.confidence * 100))}%)."
            )
            note.setWordWrap(True)
            note.setStyleSheet("color: #475569; font-size: 11px;")
            lay.addWidget(note)

            self.rad_ref = QRadioButton("Apply to Reference Drawing Scale (1:N)")
            self.rad_layer = QRadioButton(f"Apply to Active Layer Scale ('{layer_name}')")
            if is_target_ref:
                self.rad_ref.setChecked(True)
                self.rad_layer.setEnabled(False)
            else:
                self.rad_layer.setChecked(True)
            lay.addWidget(self.rad_ref)
            lay.addWidget(self.rad_layer)

            row = QHBoxLayout()
            btn_calib = QPushButton("Scale 2-Pt (C)")
            btn_calib.clicked.connect(self._on_manual)
            row.addWidget(btn_calib)
            row.addStretch()

            btn_std = QPushButton(f"Use 1:{int(round(nearest))}")
            btn_std.clicked.connect(lambda: self._accept_scale(nearest))
            btn_exact = QPushButton(f"Apply Exact (1:{ratio:.4f})")
            btn_exact.clicked.connect(lambda: self._accept_scale(ratio))
            if result.is_fit_to_page or abs(ratio - nearest) > 1e-4:
                btn_exact.setDefault(True)
                row.addWidget(btn_std)
                row.addWidget(btn_exact)
            else:
                btn_std.setDefault(True)
                row.addWidget(btn_exact)
                row.addWidget(btn_std)
            lay.addLayout(row)
        else:
            msg = (
                f"Detected <b>{len(result.grids)}</b> grid axes on '{layer_name}', "
                "but no matching bay dimension numbers were found."
                if result.grids
                else f"No standard grid bubbles or grid layers were detected on '{layer_name}'."
            )
            lbl = QLabel(msg)
            lbl.setWordWrap(True)
            lay.addWidget(lbl)

            tip = QLabel("Use Scale 2-Pt (C) to pick 2 known points (grid line, bubble intersection, or dim tick) and calibrate 1:1.")
            tip.setWordWrap(True)
            tip.setStyleSheet("color: #475569; font-size: 11px;")
            lay.addWidget(tip)

            row = QHBoxLayout()
            row.addStretch()
            btn_cancel = QPushButton("Cancel")
            btn_cancel.clicked.connect(self.reject)
            btn_calib = QPushButton("Scale 2-Pt (C)")
            btn_calib.setDefault(True)
            btn_calib.clicked.connect(self._on_manual)
            row.addWidget(btn_cancel)
            row.addWidget(btn_calib)
            lay.addLayout(row)

    def _accept_scale(self, scale: float) -> None:
        self.selected_scale = float(scale)
        self.update_ref = self.rad_ref.isChecked()
        self.accept()

    def _on_manual(self) -> None:
        self.manual_calib_requested = True
        self.reject()


class _TabStripWidget(QWidget):
    """Google Chrome Light tab strip hosting ChromeTabBar + square centered '+' button."""

    empty_double_clicked = Signal()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#dde3ec"))
        # Draw crisp bottom hairline across strip; active Chrome tab paints over it seamlessly
        p.setPen(QPen(QColor("#c4cedd"), 1.0))
        p.drawLine(0, h - 1, w, h - 1)
        p.end()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.empty_double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self._app_base_title = f"PDF Architectural Drawing Overlay Tool v{__version__}"
        self.setWindowTitle(self._app_base_title)
        self.resize(1460, 880)
        self.setAcceptDrops(True)

        for rel in (os.path.join("assets", "app_icon.ico"), os.path.join("assets", "app_icon.png")):
            p = resource_path(rel)
            if os.path.exists(p):
                self.setWindowIcon(QIcon(p))
                break

        self.doc_manager = PDFDocumentManager()
        self._tabs: List[ProjectTabState] = []
        self._active_tab_idx: int = -1
        self._untitled_counter: int = 0
        self._syncing_tab_ui: bool = False

        self.layers: List[LayerModel] = []
        self.dimensions: List[DimensionItem] = []
        self.text_notes: List[TextNoteItem] = []
        self.active_layer_id: Optional[str] = None
        self._syncing_dim_ui: bool = False

        # Remember last Quick Text settings for fast consecutive annotations
        self._last_note_template = TextNoteItem(id="tpl", x_pt=0.0, y_pt=0.0, text="")

        self._undo_stack: List[Tuple[Any, ...]] = []
        self._redo_stack: List[Tuple[Any, ...]] = []

        self._export_worker: Optional[ExportWorker] = None
        self._dxf_worker: Optional[DxfExportWorker] = None
        self._batch_worker: Optional[BatchOverlayWorker] = None
        self._last_batch_config: Optional[BatchConfig] = None
        self._progress_dlg: Optional[QProgressDialog] = None

        self._ui_settings = QSettings("PDFOverlayTool", "PDFOverlay")
        cleanup_old_update_artifacts()
        self._manual_update_check = False
        self._is_restarting_for_update = False
        self.updater = AppUpdateController(parent=self)
        self.updater.update_available.connect(self._on_update_available)
        self.updater.up_to_date.connect(self._on_up_to_date)
        self.updater.check_failed.connect(self._on_update_check_failed)

        self._toolbar_mode: str = "compact"
        self._build_ui()
        self._build_menus()
        self._build_primary_toolbar()
        self._build_cad_toolbar()
        self._build_full_ribbon()
        self._apply_global_style()
        saved_tb_mode = str(self._ui_settings.value("ui/toolbar_mode", "compact", type=str) or "compact")
        self.set_toolbar_mode(saved_tb_mode, persist=False)

        # Start with 1 clean workspace tab
        self.create_new_tab(switch_to=True)
        self.set_status("Ready. Click '+ Add PDFs', open project(s) (.pdfovl), or drag & drop files here.")

        if self._ui_settings.value("updates/auto_check", True, type=bool):
            QTimer.singleShot(2500, lambda: self.updater.check_async(manual=False))

    @property
    def active_tab(self) -> Optional[ProjectTabState]:
        if 0 <= self._active_tab_idx < len(self._tabs):
            return self._tabs[self._active_tab_idx]
        return None

    @property
    def current_project_path(self) -> Optional[str]:
        tab = self.active_tab
        return tab.project_path if tab is not None else None

    @current_project_path.setter
    def current_project_path(self, value: Optional[str]) -> None:
        tab = self.active_tab
        if tab is not None:
            tab.project_path = value
            self._sync_tab_header(self._active_tab_idx)
            self._update_window_title()

    # --- UI Construction ---

    def _build_ui(self) -> None:
        self.layer_panel = LayerPanel()
        self.canvas = OverlayCanvasView(self.doc_manager)
        self.canvas.layers = self.layers
        self.canvas.dimensions = self.dimensions
        self.canvas.text_notes = self.text_notes

        self.progress_card = FloatingProgressCard(self.canvas)
        self.progress_card.cancel_requested.connect(self._on_progress_cancel_requested)

        # Multi-project Google Chrome Light Tab Bar Strip (Option A)
        self.tab_strip = _TabStripWidget()
        self.tab_strip.setObjectName("ProjectTabStrip")
        self.tab_strip.setFixedHeight(40)
        self.tab_strip.empty_double_clicked.connect(lambda: self.create_new_tab(switch_to=True))
        tab_strip_lay = QHBoxLayout(self.tab_strip)
        tab_strip_lay.setContentsMargins(4, 6, 8, 0)
        tab_strip_lay.setSpacing(4)

        self.tab_bar = ChromeTabBar()
        self.tab_bar.setObjectName("ProjectTabBar")
        self.tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tab_bar.currentChanged.connect(self._on_tab_current_changed)
        self.tab_bar.tabMoved.connect(self._on_tab_moved)
        self.tab_bar.tab_close_requested.connect(self.close_tab)
        self.tab_bar.customContextMenuRequested.connect(self._on_tab_context_menu)
        tab_strip_lay.addWidget(self.tab_bar, 0, Qt.AlignmentFlag.AlignBottom)

        self.btn_new_tab = CenteredVectorButton(
            kind="plus",
            size=26,
            radius=6,
            bg="#ffffff",
            border="#94a3b8",
            fg="#1e293b",
            hover_bg="#dbeafe",
            hover_border="#2563eb",
            hover_fg="#1d4ed8",
            pressed_bg="#bfdbfe",
            pressed_border="#1d4ed8",
            pressed_fg="#1e3a8a",
            stroke=1.75,
        )
        self.btn_new_tab.setObjectName("NewTabBtn")
        self.btn_new_tab.setToolTip("New Project Tab (Ctrl+T)")
        self.btn_new_tab.clicked.connect(lambda: self.create_new_tab(switch_to=True))
        tab_strip_lay.addWidget(self.btn_new_tab, 0, Qt.AlignmentFlag.AlignVCenter)
        tab_strip_lay.addStretch(1)

        # Non-intrusive tonal Update Available pill (hidden until a newer build is detected)
        self.btn_update = QPushButton("Update")
        self.btn_update.setObjectName("UpdatePillBtn")
        self.btn_update.setFixedHeight(26)
        self.btn_update.setIconSize(QSize(14, 14))
        self.btn_update.setIcon(make_update_icon("#1d4ed8", size=14))
        self.btn_update.setStyleSheet(
            "QPushButton#UpdatePillBtn { background-color: #dbeafe; color: #1d4ed8; "
            "border: 1px solid #93c5fd; border-radius: 13px; padding: 0 11px 0 8px; "
            "font-size: 12px; font-weight: 600; }"
            "QPushButton#UpdatePillBtn:hover { background-color: #bfdbfe; }"
        )
        self.btn_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update.setVisible(False)
        self.btn_update.clicked.connect(self._open_update_dialog)
        tab_strip_lay.addWidget(self.btn_update, 0, Qt.AlignmentFlag.AlignVCenter)

        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.addWidget(self.layer_panel)
        self.main_splitter.addWidget(self.canvas)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([310, 1150])

        central = QWidget()
        self._central_lay = QVBoxLayout(central)
        self._central_lay.setContentsMargins(0, 0, 0, 0)
        self._central_lay.setSpacing(0)
        self._central_lay.addWidget(self.tab_strip, 0)
        self._central_lay.addWidget(self.main_splitter, 1)
        self.setCentralWidget(central)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        self.layer_panel.layer_selected.connect(self._on_layer_selected)
        self.layer_panel.layer_changed.connect(self._on_layer_changed)
        self.layer_panel.layer_dim_visibility_changed.connect(self._on_layer_dim_visibility_changed)
        self.layer_panel.layer_dims_cleared.connect(self._on_layer_dims_cleared)
        self.layer_panel.layer_removed.connect(self._on_layer_removed)
        self.layer_panel.layer_repick.connect(self._on_layer_repick)
        self.layer_panel.layer_set_ref.connect(self._on_layer_set_ref)
        self.layer_panel.layer_fit_sheet.connect(self._on_layer_fit_sheet)
        self.layer_panel.layer_reset_clip.connect(self._on_layer_reset_clip)
        self.layer_panel.fit_all_checked_requested.connect(self.fit_all_checked_layers_to_ref)
        self.layer_panel.layer_reordered.connect(self._on_layer_reordered)

        self.canvas.status_message.connect(self.set_status)
        self.canvas.layer_transformed.connect(self._on_canvas_layer_transformed)
        self.canvas.layer_live_moved.connect(self._on_canvas_layer_live_moved)
        self.canvas.layer_clip_committed.connect(self._on_layer_clip_committed)
        self.canvas.clip_layer_selected.connect(self._on_layer_selected)
        self.canvas.dimensions_changed.connect(self._on_dimensions_changed)
        self.canvas.dim_added.connect(self._on_dim_added)
        self.canvas.dim_edited.connect(self._on_dim_edited)
        self.canvas.dim_deleted.connect(self._on_dim_deleted)
        self.canvas.dim_selection_changed.connect(self._on_dim_selection_changed)
        self.canvas.text_place_requested.connect(self._on_text_place_requested)
        self.canvas.text_edit_requested.connect(self._on_text_edit_requested)
        self.canvas.calibration_picked.connect(self._on_calibration_picked)
        self.canvas.tool_reset_requested.connect(self._select_pan_action)

        self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())

    # --- Multi-Project Tab Management ---

    def _update_window_title(self) -> None:
        tab = self.active_tab
        if tab is None:
            self.setWindowTitle(self._app_base_title)
            return
        name = tab.display_name()
        mod = " *" if tab.is_modified else ""
        self.setWindowTitle(f"{name}{mod} — {self._app_base_title}")

    def _sync_tab_header(self, idx: int) -> None:
        if not (0 <= idx < len(self._tabs)) or idx >= self.tab_bar.count():
            return
        tab = self._tabs[idx]
        name = tab.display_name()
        shown = (name[:29] + "…") if len(name) > 32 else name
        mod = " •" if tab.is_modified else ""
        self.tab_bar.setTabText(idx, f"{shown}{mod}")
        if tab.project_path:
            tip = f"{tab.project_path}\n({len(tab.layers)} layers, {len(tab.dimensions)} dims, {len(tab.text_notes)} notes)"
        else:
            tip = f"{tab.untitled_name} (Unsaved project)"
        self.tab_bar.setTabToolTip(idx, tip)

    def _mark_modified(self, modified: bool = True) -> None:
        if self._syncing_tab_ui:
            return
        tab = self.active_tab
        if tab is None:
            return
        changed = tab.is_modified != modified
        tab.is_modified = modified
        if changed or modified:
            self._sync_tab_header(self._active_tab_idx)
            self._update_window_title()

    def _find_tab_index(self, tab_id: str) -> int:
        for i, t in enumerate(self._tabs):
            if t.tab_id == tab_id:
                return i
        return -1

    def _save_ui_to_active_tab(self) -> None:
        tab = self.active_tab
        if tab is None:
            return
        self.canvas.cancel_current_action()
        tab.active_layer_id = self.active_layer_id
        tab.selected_dim_id = self.canvas.selected_dim_id
        tab.selected_note_id = self.canvas.selected_note_id
        tab.zoom = self.canvas.zoom
        tab.pan_x = self.canvas.pan_x
        tab.pan_y = self.canvas.pan_y
        if hasattr(self, "cmb_blend"):
            tab.blend_mode = str(self.cmb_blend.currentData())
            tab.enhance_thin_lines = self.chk_boost.isChecked()
            tab.export_mode = str(self.cmb_export_mode.currentData())
            tab.export_dpi = int(self.cmb_dpi.currentData())
            tab.export_dims = self.chk_export_dims.isChecked()

    def _bind_tab(self, idx: int) -> None:
        if not (0 <= idx < len(self._tabs)):
            return
        self._active_tab_idx = idx
        tab = self._tabs[idx]

        self.layers = tab.layers
        self.dimensions = tab.dimensions
        self.text_notes = tab.text_notes
        self.active_layer_id = tab.active_layer_id
        self._undo_stack = tab.undo_stack
        self._redo_stack = tab.redo_stack

        self.canvas.layers = tab.layers
        self.canvas.dimensions = tab.dimensions
        self.canvas.text_notes = tab.text_notes
        self.canvas._layer_images = tab.layer_images
        self.canvas.active_layer_id = tab.active_layer_id
        self.canvas.selected_dim_id = tab.selected_dim_id
        self.canvas.selected_note_id = tab.selected_note_id
        self.canvas.selected_clip_layer_id = None
        self.canvas.blend_mode = tab.blend_mode
        self.canvas.enhance_thin_lines = tab.enhance_thin_lines
        self.canvas.zoom = tab.zoom
        self.canvas.pan_x = tab.pan_x
        self.canvas.pan_y = tab.pan_y

        self._syncing_tab_ui = True
        try:
            if hasattr(self, "cmb_blend"):
                idx_b = self.cmb_blend.findData(tab.blend_mode)
                if idx_b >= 0:
                    self.cmb_blend.setCurrentIndex(idx_b)
                idx_m = self.cmb_export_mode.findData(tab.export_mode)
                if idx_m >= 0:
                    self.cmb_export_mode.setCurrentIndex(idx_m)
                self.cmb_dpi.setEnabled(tab.export_mode == "raster_ocg")
                idx_d = self.cmb_dpi.findData(tab.export_dpi)
                if idx_d >= 0:
                    self.cmb_dpi.setCurrentIndex(idx_d)
                self.chk_boost.setChecked(tab.enhance_thin_lines)
                self.chk_export_dims.setChecked(tab.export_dims)
            if hasattr(self, "btn_flip_h"):
                self._sync_flip_buttons()
            if hasattr(self, "act_undo"):
                self._update_undo_actions()
            self._on_dim_selection_changed(self.canvas.get_selected_dim())
        finally:
            self._syncing_tab_ui = False

        # Lazily rebuild preview images for visible layers if cleared (e.g. after Preview DPI change)
        to_rebuild = [l for l in self.layers if l.visible and l.id not in self.canvas._layer_images]
        if to_rebuild:
            self.progress_card.start(
                f"Rendering {self.canvas.preview_dpi} DPI Preview",
                total=len(to_rebuild),
                detail=f"Preparing {to_rebuild[0].layer_name}...",
                cancellable=False,
            )
            try:
                for i, layer in enumerate(to_rebuild):
                    self.progress_card.update_progress(
                        i, len(to_rebuild), detail=f"Rendering preview: {layer.layer_name}"
                    )
                    QApplication.processEvents()
                    self.canvas.rebuild_layer_image(layer)
                    self.progress_card.update_progress(
                        i + 1, len(to_rebuild), detail=f"Rendered: {layer.layer_name}"
                    )
                    QApplication.processEvents()
            finally:
                self.progress_card.finish()

        self.canvas.sync_anchored_dimensions()
        self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._sync_tab_header(idx)
        self._update_window_title()

    def create_new_tab(self, switch_to: bool = True) -> ProjectTabState:
        if self._active_tab_idx >= 0 and switch_to:
            self._save_ui_to_active_tab()

        self._untitled_counter += 1
        tab = ProjectTabState(
            tab_id="TAB_" + uuid.uuid4().hex[:8],
            untitled_name=f"Untitled {self._untitled_counter}",
        )
        self._tabs.append(tab)

        self.tab_bar.blockSignals(True)
        new_idx = self.tab_bar.addTab(tab.display_name())
        self._sync_tab_header(new_idx)
        if switch_to:
            self.tab_bar.setCurrentIndex(new_idx)
        self.tab_bar.blockSignals(False)

        if switch_to:
            self._bind_tab(new_idx)
            self.set_status(f"New project tab '{tab.display_name()}' ready.")
        return tab

    def _on_tab_current_changed(self, new_idx: int) -> None:
        if new_idx < 0 or new_idx >= len(self._tabs) or new_idx == self._active_tab_idx:
            return
        self._save_ui_to_active_tab()
        self._bind_tab(new_idx)
        tab = self._tabs[new_idx]
        self.set_status(
            f"Switched to '{tab.display_name()}' ({len(tab.layers)} layers, "
            f"{len(tab.dimensions)} dims, {len(tab.text_notes)} notes)."
        )

    def _on_tab_moved(self, from_idx: int, to_idx: int) -> None:
        if not (0 <= from_idx < len(self._tabs)) or not (0 <= to_idx < len(self._tabs)):
            return
        moved = self._tabs.pop(from_idx)
        self._tabs.insert(to_idx, moved)
        self._active_tab_idx = self.tab_bar.currentIndex()

    def _switch_next_tab(self, delta: int = 1) -> None:
        if len(self._tabs) <= 1:
            return
        nxt = (self._active_tab_idx + delta) % len(self._tabs)
        self.tab_bar.setCurrentIndex(nxt)

    def _close_tab_by_id(self, tab_id: str) -> None:
        idx = self._find_tab_index(tab_id)
        if idx >= 0:
            self.close_tab(idx)

    def _confirm_close_tab(self, idx: int) -> bool:
        if not (0 <= idx < len(self._tabs)):
            return True
        tab = self._tabs[idx]
        if not (tab.is_modified and (tab.layers or tab.dimensions or tab.text_notes)):
            return True
        if idx != self._active_tab_idx:
            self.tab_bar.setCurrentIndex(idx)
        box = QMessageBox(self)
        box.setWindowTitle("Unsaved Project Changes")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"Save changes to <b>{tab.display_name()}</b> before closing?")
        box.setStandardButtons(
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        res = box.exec()
        if res == QMessageBox.StandardButton.Save:
            return self.save_project(force_dialog=False)
        if res == QMessageBox.StandardButton.Discard:
            return True
        return False

    def close_tab(self, idx: Optional[int] = None) -> bool:
        if idx is None:
            idx = self._active_tab_idx
        if not (0 <= idx < len(self._tabs)):
            return True
        if not self._confirm_close_tab(idx):
            return False

        if len(self._tabs) == 1:
            # Keep 1 clean workspace tab open
            tab = self._tabs[0]
            tab.layers.clear()
            tab.dimensions.clear()
            tab.text_notes.clear()
            tab.layer_images.clear()
            tab.undo_stack.clear()
            tab.redo_stack.clear()
            tab.active_layer_id = None
            tab.selected_dim_id = None
            tab.selected_note_id = None
            tab.project_path = None
            tab.is_modified = False
            self._untitled_counter = 1
            tab.untitled_name = "Untitled 1"
            tab.zoom = 1.0
            tab.pan_x = 40.0
            tab.pan_y = 40.0
            self._bind_tab(0)
            self._cleanup_unused_docs()
            self.set_status("Closed project. Ready on fresh tab 'Untitled 1'.")
            return True

        closing_active = (idx == self._active_tab_idx)
        if closing_active:
            self.canvas.cancel_current_action()
        else:
            self._save_ui_to_active_tab()

        removed = self._tabs.pop(idx)
        removed.layer_images.clear()

        if closing_active:
            new_active = min(idx, len(self._tabs) - 1)
        elif idx < self._active_tab_idx:
            new_active = self._active_tab_idx - 1
        else:
            new_active = self._active_tab_idx

        self.tab_bar.blockSignals(True)
        self.tab_bar.removeTab(idx)
        self.tab_bar.setCurrentIndex(new_active)
        self.tab_bar.blockSignals(False)

        self._bind_tab(new_active)
        self._cleanup_unused_docs()
        self.set_status(f"Closed '{removed.display_name()}'.")
        return True

    def close_other_tabs(self, keep_idx: int) -> None:
        if not (0 <= keep_idx < len(self._tabs)):
            return
        keep_id = self._tabs[keep_idx].tab_id
        other_ids = [t.tab_id for t in self._tabs if t.tab_id != keep_id]
        for tid in other_ids:
            idx = self._find_tab_index(tid)
            if idx >= 0:
                if not self.close_tab(idx):
                    break

    def _on_tab_context_menu(self, pos: QPoint) -> None:
        idx = self.tab_bar.tabAt(pos)
        menu = FluentMenu(self)
        act_new = menu.addAction("New Project Tab\tCtrl+T")
        act_new.triggered.connect(lambda: self.create_new_tab(switch_to=True))
        if idx >= 0:
            menu.addSeparator()
            act_save = menu.addAction("Save Project\tCtrl+S")
            act_save.triggered.connect(lambda: (self.tab_bar.setCurrentIndex(idx), self.save_project(False)))
            act_save_as = menu.addAction("Save Project As...")
            act_save_as.triggered.connect(lambda: (self.tab_bar.setCurrentIndex(idx), self.save_project(True)))
            menu.addSeparator()
            act_close = menu.addAction("Close Tab\tCtrl+W")
            act_close.triggered.connect(lambda: self.close_tab(idx))
            if len(self._tabs) > 1:
                act_close_others = menu.addAction("Close Other Tabs")
                act_close_others.triggered.connect(lambda: self.close_other_tabs(idx))
        menu.exec(self.tab_bar.mapToGlobal(pos))

    def _cleanup_unused_docs(self) -> None:
        active_files = {l.file_path for t in self._tabs for l in t.layers}
        self.doc_manager.close_unused(active_files)

    def _build_menus(self) -> None:
        mb = self.menuBar()

        # File Menu (Fluent rounded popup)
        m_file = FluentMenu("&File", self)
        mb.addMenu(m_file)
        act_new_tab = QAction("New Project Tab", self)
        act_new_tab.setShortcut(QKeySequence("Ctrl+T"))
        act_new_tab.triggered.connect(lambda: self.create_new_tab(switch_to=True))
        m_file.addAction(act_new_tab)

        act_add = QAction("Add PDF Files to Current Tab...", self)
        act_add.setShortcut(QKeySequence("Ctrl+O"))
        act_add.triggered.connect(self.add_pdfs_dialog)
        m_file.addAction(act_add)

        m_file.addSeparator()
        act_open_proj = QAction("Open Project(s) (.pdfovl)...", self)
        act_open_proj.setShortcut(QKeySequence("Ctrl+Shift+O"))
        act_open_proj.triggered.connect(self.open_project_dialog)
        m_file.addAction(act_open_proj)

        act_save_proj = QAction("Save Project", self)
        act_save_proj.setShortcut(QKeySequence("Ctrl+S"))
        act_save_proj.triggered.connect(lambda: self.save_project(force_dialog=False))
        m_file.addAction(act_save_proj)

        act_save_as = QAction("Save Project As (.pdfovl)...", self)
        act_save_as.setShortcut(QKeySequence("Ctrl+Shift+S"))
        act_save_as.triggered.connect(lambda: self.save_project(force_dialog=True))
        m_file.addAction(act_save_as)

        m_file.addSeparator()
        act_export = QAction("Export Layered PDF...", self)
        act_export.setShortcut(QKeySequence("Ctrl+E"))
        act_export.triggered.connect(self.export_pdf_dialog)
        m_file.addAction(act_export)

        act_export_dxf = QAction("Export AutoCAD DXF (1 Layer = 1 Block)...", self)
        act_export_dxf.setShortcut(QKeySequence("Ctrl+Shift+D"))
        act_export_dxf.triggered.connect(self.export_dxf_dialog)
        m_file.addAction(act_export_dxf)

        act_batch = QAction("Batch Overlay (Pairs)...", self)
        act_batch.setShortcut(QKeySequence("Ctrl+Shift+B"))
        act_batch.triggered.connect(self.open_batch_overlay_dialog)
        m_file.addAction(act_batch)

        m_file.addSeparator()
        act_clear = QAction("Clear Current Tab", self)
        act_clear.triggered.connect(self.clear_all)
        m_file.addAction(act_clear)

        act_close_tab = QAction("Close Current Tab", self)
        act_close_tab.setShortcut(QKeySequence("Ctrl+W"))
        act_close_tab.triggered.connect(lambda: self.close_tab())
        m_file.addAction(act_close_tab)

        act_next_tab = QAction("Next Project Tab", self)
        act_next_tab.setShortcut(QKeySequence("Ctrl+Tab"))
        act_next_tab.triggered.connect(lambda: self._switch_next_tab(1))
        self.addAction(act_next_tab)

        act_prev_tab = QAction("Previous Project Tab", self)
        act_prev_tab.setShortcut(QKeySequence("Ctrl+Shift+Tab"))
        act_prev_tab.triggered.connect(lambda: self._switch_next_tab(-1))
        self.addAction(act_prev_tab)

        act_exit = QAction("Exit", self)
        act_exit.triggered.connect(self.close)
        m_file.addAction(act_exit)

        # Edit Menu
        m_edit = FluentMenu("&Edit", self)
        mb.addMenu(m_edit)
        self.act_undo = QAction("Undo", self)
        self.act_undo.setShortcut(QKeySequence.StandardKey.Undo)
        self.act_undo.setEnabled(False)
        self.act_undo.triggered.connect(self.undo)
        m_edit.addAction(self.act_undo)

        self.act_redo = QAction("Redo", self)
        self.act_redo.setShortcut(QKeySequence.StandardKey.Redo)
        self.act_redo.setEnabled(False)
        self.act_redo.triggered.connect(self.redo)
        m_edit.addAction(self.act_redo)

        m_edit.addSeparator()
        act_del_item = QAction("Delete Selected Measurement / Text", self)
        act_del_item.setShortcut(QKeySequence.StandardKey.Delete)
        act_del_item.triggered.connect(self._on_delete_key_action)
        m_edit.addAction(act_del_item)

        m_edit.addSeparator()
        act_fit_checked = QAction("Scale-to-Fit All Checked Layers to Ref Sheet", self)
        act_fit_checked.triggered.connect(self.fit_all_checked_layers_to_ref)
        m_edit.addAction(act_fit_checked)

        act_reset_pos = QAction("Reset Active Layer Position (dX=0, dY=0, Rot=0)", self)
        act_reset_pos.triggered.connect(self.reset_active_layer_transform)
        m_edit.addAction(act_reset_pos)

        # View Menu
        m_view = FluentMenu("&View", self)
        mb.addMenu(m_view)
        act_fit = QAction("Fit Sheet to Window", self)
        act_fit.setShortcut(QKeySequence("F"))
        act_fit.triggered.connect(self.canvas.fit_to_sheet)
        m_view.addAction(act_fit)

        act_100 = QAction("Zoom 100%", self)
        act_100.setShortcut(QKeySequence("Ctrl+1"))
        act_100.triggered.connect(self.canvas.reset_zoom_100)
        m_view.addAction(act_100)

        m_view.addSeparator()
        tb_mode_group = QActionGroup(self)
        tb_mode_group.setExclusive(True)

        self.act_mode_ribbon = QAction("Show Full Ribbon (Hiển thị đầy đủ)", self)
        self.act_mode_ribbon.setCheckable(True)
        self.act_mode_ribbon.triggered.connect(lambda _c=False: self.set_toolbar_mode("ribbon"))
        tb_mode_group.addAction(self.act_mode_ribbon)
        m_view.addAction(self.act_mode_ribbon)

        self.act_mode_compact = QAction("Minimize to Panel Buttons (Thu gọn thành nút nhóm lệnh)", self)
        self.act_mode_compact.setCheckable(True)
        self.act_mode_compact.setChecked(True)
        self.act_mode_compact.triggered.connect(lambda _c=False: self.set_toolbar_mode("compact"))
        tb_mode_group.addAction(self.act_mode_compact)
        m_view.addAction(self.act_mode_compact)

        m_view.addSeparator()
        prev_group = QActionGroup(self)
        prev_group.setExclusive(True)
        for dpi_val in (150, 200, 300):
            act_prev = QAction(f"Preview Quality: {dpi_val} DPI", self)
            act_prev.setCheckable(True)
            act_prev.setChecked(dpi_val == self.canvas.preview_dpi)
            act_prev.triggered.connect(lambda checked=False, d=dpi_val: self._set_preview_dpi(d))
            prev_group.addAction(act_prev)
            m_view.addAction(act_prev)

        # Help Menu
        m_help = FluentMenu("&Help", self)
        mb.addMenu(m_help)
        act_shortcuts = QAction("Shortcuts && Workflow Guide", self)
        act_shortcuts.triggered.connect(self.show_help_dialog)
        m_help.addAction(act_shortcuts)

        m_help.addSeparator()
        act_check_upd = QAction("Check for Updates...", self)
        act_check_upd.triggered.connect(self._check_for_updates_manual)
        m_help.addAction(act_check_upd)

        act_auto_upd = QAction("Check for Updates on Startup", self)
        act_auto_upd.setCheckable(True)
        act_auto_upd.setChecked(self._ui_settings.value("updates/auto_check", True, type=bool))
        act_auto_upd.toggled.connect(
            lambda checked: self._ui_settings.setValue("updates/auto_check", bool(checked))
        )
        m_help.addAction(act_auto_upd)

        m_help.addSeparator()
        act_about = QAction("About PDF Overlay Tool...", self)
        act_about.triggered.connect(self.show_about_dialog)
        m_help.addAction(act_about)

        # Quick 1-click Ribbon / Compact switcher on right side of MenuBar
        self.btn_ribbon_toggle = QToolButton(self)
        self.btn_ribbon_toggle.setObjectName("RibbonModeToggleBtn")
        self.btn_ribbon_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ribbon_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_ribbon_toggle.setFixedHeight(22)
        self.btn_ribbon_toggle.setText("Show Full Ribbon ▾")
        self.btn_ribbon_toggle.setToolTip(
            self._cad_tip(
                "Switch Toolbar Layout",
                "",
                "Toggle between Show Full Ribbon (3-row labeled panels) and Minimize to Panel Buttons (compact icon bar).",
            )
        )
        self.btn_ribbon_toggle.clicked.connect(
            lambda: self.set_toolbar_mode("compact" if self._toolbar_mode == "ribbon" else "ribbon")
        )
        mb.setCornerWidget(self.btn_ribbon_toggle, Qt.Corner.TopRightCorner)

    @staticmethod
    def _cad_tip(title: str, shortcut: str, desc: str) -> str:
        kbd = (
            f" <span style='color:#38bdf8;font-family:Consolas,monospace;font-weight:700;'>[{shortcut}]</span>"
            if shortcut
            else ""
        )
        return f"<b>{title}</b>{kbd}<br><span style='color:#cbd5e1;'>{desc}</span>"

    def _make_tool_tray(self, *widgets: QWidget) -> QFrame:
        tray = QFrame()
        tray.setObjectName("ToolTray")
        lay = QHBoxLayout(tray)
        lay.setContentsMargins(3, 2, 3, 2)
        lay.setSpacing(2)
        for w in widgets:
            lay.addWidget(w)
        return tray

    def _make_icon_btn(
        self,
        icon_name: str,
        tip: str,
        slot,
        *,
        checkable: bool = False,
        checked: bool = False,
        obj_name: str = "IconBtn",
        color_idle: str = "#334155",
        color_active: str = "#1d4ed8",
        btn_size: int = 28,
        icon_size: int = 20,
    ) -> QPushButton:
        """Crisp square CAD vector button (20px glyph = 120% scale inside unchanged 28px button)."""
        btn = QPushButton()
        btn.setObjectName(obj_name)
        btn.setFixedSize(btn_size, btn_size)
        btn.setIcon(make_cad_icon(icon_name, color_idle=color_idle, color_active=color_active, size=icon_size))
        btn.setIconSize(QSize(icon_size, icon_size))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tip)
        if checkable:
            btn.setCheckable(True)
            btn.setChecked(checked)
            btn.toggled.connect(slot)
        else:
            btn.clicked.connect(slot)
        return btn

    def _make_toggle_pill(
        self, text: str, checked: bool, tip: str, slot, obj_name: str = "TogglePill", icon_name: Optional[str] = None
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName(obj_name)
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tip)
        if icon_name:
            act_col = "#047857" if obj_name == "OsnapPill" else "#1d4ed8"
            btn.setIcon(make_cad_icon(icon_name, color_idle="#475569", color_active=act_col, size=18))
            btn.setIconSize(QSize(18, 18))
        btn.toggled.connect(slot)
        return btn

    def _build_primary_toolbar(self) -> None:
        tb = QToolBar("Main Toolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        self._tb_primary = tb

        btn_add = QPushButton("Add PDFs")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.setIcon(make_cad_icon("add", color_idle="#ffffff", size=19))
        btn_add.setIconSize(QSize(19, 19))
        btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_add.setToolTip(self._cad_tip("Add PDF Drawings", "Ctrl+O", "Add one or more architectural PDF files to the current tab."))
        btn_add.clicked.connect(self.add_pdfs_dialog)
        tb.addWidget(btn_add)

        btn_open_proj = self._make_icon_btn(
            "open",
            self._cad_tip("Open Overlay Project", "Ctrl+Shift+O", "Open saved Overlay Project(s) (.pdfovl) in tabs."),
            self.open_project_dialog,
        )
        btn_save_proj = self._make_icon_btn(
            "save",
            self._cad_tip("Save Overlay Project", "Ctrl+S", "Save current layers, alignment, XCLIP & measurements (.pdfovl)."),
            lambda: self.save_project(force_dialog=False),
        )
        btn_clear = self._make_icon_btn(
            "trash",
            self._cad_tip("Clear Current Tab", "", "Remove all PDF layers, measurements, and text notes in the current tab."),
            self.clear_all,
            obj_name="IconBtnDanger",
        )
        tb.addWidget(self._make_tool_tray(btn_open_proj, btn_save_proj, btn_clear))

        tb.addSeparator()

        self.cmb_export_mode = FluentComboBox()
        self.cmb_export_mode.addItem("Vector + Layers", "vector_ocg")
        self.cmb_export_mode.addItem("Raster (Light)", "raster_ocg")
        self.cmb_export_mode.setFixedWidth(150)
        self.cmb_export_mode.setFixedHeight(28)
        self.cmb_export_mode.setToolTip(
            self._cad_tip(
                "PDF Export Engine",
                "",
                "Vector + Layers preserves infinite-zoom CAD lines; Raster (Light) produces lightweight 16-shade Indexed PNG layers.",
            )
        )
        self.cmb_export_mode.currentIndexChanged.connect(self._on_export_mode_changed)

        self.cmb_dpi = FluentComboBox()
        for d in (200, 300, 350, 400, 450):
            self.cmb_dpi.addItem(f"{d} DPI", d)
        self.cmb_dpi.setCurrentIndex(1)
        self.cmb_dpi.setFixedWidth(96)
        self.cmb_dpi.setFixedHeight(28)
        self.cmb_dpi.setToolTip(self._cad_tip("Raster Render DPI", "", "Resolution used when exporting Raster (Light) mode."))

        self.cmb_blend = FluentComboBox()
        self.cmb_blend.addItem("Multiply", "multiply")
        self.cmb_blend.addItem("Darken", "darken")
        self.cmb_blend.setFixedWidth(104)
        self.cmb_blend.setFixedHeight(28)
        self.cmb_blend.setToolTip(self._cad_tip("Overlay Blend Mode", "", "How overlapping PDF layer inks composite on screen & export."))
        self.cmb_blend.currentIndexChanged.connect(self._on_blend_changed)

        export_combo_host = QWidget()
        export_combo_host.setStyleSheet("background: transparent;")
        self._compact_export_combo_lay = QHBoxLayout(export_combo_host)
        self._compact_export_combo_lay.setContentsMargins(0, 0, 0, 0)
        self._compact_export_combo_lay.setSpacing(4)
        self._compact_export_combo_lay.addWidget(self.cmb_export_mode)
        self._compact_export_combo_lay.addWidget(self.cmb_dpi)
        self._compact_export_combo_lay.addWidget(self.cmb_blend)
        tb.addWidget(export_combo_host)

        self.chk_boost = self._make_icon_btn(
            "thin_lines",
            self._cad_tip("Thin Lines Enhancement", "", "Boost visibility of ultra-thin CAD lines on screen (On/Off)."),
            self._on_boost_changed,
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        self.chk_export_dims = self._make_icon_btn(
            "export_dims",
            self._cad_tip("Export Dimensions & Notes", "", "Include measurements & text notes as separate layers when exporting PDF/DXF."),
            lambda _v: None,
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        btn_fit = self._make_icon_btn(
            "zoom_fit",
            self._cad_tip("Zoom Fit Sheet", "F", "Fit the Reference drawing sheet cleanly into the viewport."),
            self.canvas.fit_to_sheet,
        )
        tb.addWidget(self._make_tool_tray(self.chk_boost, self.chk_export_dims, btn_fit))

        tb.addSeparator()

        self.chk_osnap = self._make_toggle_pill(
            "OSNAP",
            True,
            self._cad_tip("Master OSNAP", "F3", "Toggle Vector, Grid & 4-Corner Sheet Object Snap (On/Off)."),
            lambda v: setattr(self.canvas, "osnap_enabled", v),
            obj_name="OsnapPill",
            icon_name="osnap",
        )
        sc_f3 = QShortcut(QKeySequence("F3"), self)
        sc_f3.activated.connect(self.chk_osnap.toggle)

        self.chk_snap_int = self._make_icon_btn(
            "snap_int",
            self._cad_tip("OSNAP: Intersection (INT)", "", "Snap to vector line & grid intersections."),
            lambda v: setattr(self.canvas, "snap_int", v),
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        self.chk_snap_end = self._make_icon_btn(
            "snap_end",
            self._cad_tip("OSNAP: Endpoint (END)", "", "Snap to line endpoints and 4 sheet corners."),
            lambda v: setattr(self.canvas, "snap_end", v),
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        self.chk_snap_mid = self._make_icon_btn(
            "snap_mid",
            self._cad_tip("OSNAP: Midpoint (MID)", "", "Snap to vector segment midpoints."),
            lambda v: setattr(self.canvas, "snap_mid", v),
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        self.chk_snap_cen = self._make_icon_btn(
            "snap_cen",
            self._cad_tip("OSNAP: Center & Quadrant (CEN/QUA)", "", "Snap to circle centers and 4 quadrant points (grid bubbles, columns, pipes)."),
            lambda v: setattr(self.canvas, "snap_cen", v),
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        self.chk_snap_per = self._make_icon_btn(
            "snap_per",
            self._cad_tip("OSNAP: Perpendicular (PER)", "", "Snap perpendicular from the previous picked point onto any line or grid axis."),
            lambda v: setattr(self.canvas, "snap_per", v),
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        self.chk_snap_axis = self._make_icon_btn(
            "snap_axis",
            self._cad_tip("OSNAP: Grid Axis (GRID/AXIS)", "", "Snap along continuous construction grid axes (even across dash gaps)."),
            lambda v: setattr(self.canvas, "snap_axis", v),
            checkable=True,
            checked=True,
            obj_name="IconToggleBlue",
        )
        tb.addWidget(
            self._make_tool_tray(
                self.chk_osnap,
                self.chk_snap_int,
                self.chk_snap_end,
                self.chk_snap_mid,
                self.chk_snap_cen,
                self.chk_snap_per,
                self.chk_snap_axis,
            )
        )

        tb.addSeparator()

        self.btn_export = QPushButton("Export PDF")
        self.btn_export.setObjectName("SuccessBtn")
        self.btn_export.setIcon(make_cad_icon("export_pdf", color_idle="#ffffff", size=19))
        self.btn_export.setIconSize(QSize(19, 19))
        self.btn_export.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export.setToolTip(self._cad_tip("Export Layered PDF", "Ctrl+E", "Export aligned overlay into a multi-layer OCG PDF."))
        self.btn_export.clicked.connect(self.export_pdf_dialog)
        tb.addWidget(self.btn_export)

        self.btn_export_dxf = QPushButton("Export DXF")
        self.btn_export_dxf.setObjectName("DxfBtn")
        self.btn_export_dxf.setIcon(make_cad_icon("export_dxf", color_idle="#ffffff", size=19))
        self.btn_export_dxf.setIconSize(QSize(19, 19))
        self.btn_export_dxf.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_dxf.setToolTip(
            self._cad_tip(
                "Export AutoCAD DXF (1:1 Blocks)",
                "Ctrl+Shift+D",
                "Export 1:1 AutoCAD R2018 .DXF where each PDF layer becomes 1 named Block preserving its override color & XCLIP.",
            )
        )
        self.btn_export_dxf.clicked.connect(self.export_dxf_dialog)
        tb.addWidget(self.btn_export_dxf)

        self.btn_batch_overlay = QPushButton("Batch")
        self.btn_batch_overlay.setObjectName("BatchBtn")
        self.btn_batch_overlay.setIcon(make_cad_icon("batch", color_idle="#ffffff", size=19))
        self.btn_batch_overlay.setIconSize(QSize(19, 19))
        self.btn_batch_overlay.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_batch_overlay.setToolTip(
            self._cad_tip("Batch Overlay (1,000+ Pairs)", "Ctrl+Shift+B", "Overlay hundreds or thousands of drawing pairs automatically in the background.")
        )
        self.btn_batch_overlay.clicked.connect(self.open_batch_overlay_dialog)
        tb.addWidget(self.btn_batch_overlay)

    def _build_cad_toolbar(self) -> None:
        self.addToolBarBreak(Qt.ToolBarArea.TopToolBarArea)
        tb = QToolBar("Align & Measurement Toolbar")
        tb.setMovable(False)
        tb.setFloatable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        self._tb_cad = tb

        self.tool_group = QActionGroup(self)
        self.tool_group.setExclusive(True)
        self._tool_actions: Dict[str, QAction] = {}

        def make_tool_btn(
            key: str,
            icon_name: str,
            title: str,
            shortcut: str,
            desc: str,
            *,
            accent: str = "blue",
            checked: bool = False,
        ) -> QToolButton:
            accent_colors = {
                "blue": ("#1d4ed8", "ToolBtnBlue"),
                "cyan": ("#0369a1", "ToolBtnCyan"),
                "red": ("#b91c1c", "ToolBtnRed"),
                "emerald": ("#047857", "ToolBtnEmerald"),
            }
            act_hex, obj_name = accent_colors.get(accent, ("#1d4ed8", "ToolBtnBlue"))
            act = QAction(make_cad_icon(icon_name, color_idle="#334155", color_active=act_hex, size=20), title, self)
            act.setCheckable(True)
            act.setChecked(checked)
            if shortcut:
                act.setShortcut(QKeySequence(shortcut))
            act.setToolTip(self._cad_tip(title, shortcut, desc))
            act.triggered.connect(lambda _c=False, k=key: self._activate_tool(k))
            self.tool_group.addAction(act)
            self.addAction(act)
            self._tool_actions[key] = act

            btn = QToolButton()
            btn.setObjectName(obj_name)
            btn.setDefaultAction(act)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            btn.setFixedSize(28, 28)
            btn.setIconSize(QSize(20, 20))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            return btn

        # Group 1: Navigate & Move
        tb.addWidget(
            self._make_tool_tray(
                make_tool_btn(
                    "pan",
                    "select",
                    "Select / Pan",
                    "V",
                    "Pan canvas, select & edit dimensions, text notes or XCLIP grips (Alt+Drag moves layer).",
                    checked=True,
                ),
                make_tool_btn(
                    "drag_layer",
                    "move",
                    "Move Active Layer",
                    "M",
                    "Drag the active PDF layer freely with mouse or nudge with Arrow keys.",
                ),
            )
        )

        # Group 2: Align
        tb.addWidget(
            self._make_tool_tray(
                make_tool_btn("align_1pt", "align_1pt", "1-Point Align", "1", "Click 1 point on active layer → target point on reference."),
                make_tool_btn("align_axis_x", "align_axis_x", "Align Vertical Axis (dX)", "X", "Match two vertical axes — horizontal shift dX only."),
                make_tool_btn("align_axis_y", "align_axis_y", "Align Horizontal Axis (dY)", "Y", "Match two horizontal axes — vertical shift dY only."),
                make_tool_btn("align_2pt", "align_2pt", "2-Point Align", "2", "Click 2 source points → 2 target points (aligns Position + Rotation)."),
            )
        )

        # Group 3: Transform (Rotate & Flip)
        btn_rot_ccw = self._make_icon_btn(
            "rot_ccw",
            self._cad_tip("Rotate 90° Counter-Clockwise", "", "Rotate active layer 90° CCW around its visual center."),
            lambda: self.rotate_active_layer_90(-90.0),
        )
        btn_rot_cw = self._make_icon_btn(
            "rot_cw",
            self._cad_tip("Rotate 90° Clockwise", "", "Rotate active layer 90° CW around its visual center."),
            lambda: self.rotate_active_layer_90(90.0),
        )
        self.btn_flip_h = self._make_icon_btn(
            "flip_h",
            self._cad_tip("Flip Horizontal", "", "Mirror active layer Left ↔ Right."),
            self.toggle_active_layer_flip_h,
            checkable=False,
            obj_name="IconToggleBlue",
        )
        self.btn_flip_h.setCheckable(True)
        self.btn_flip_v = self._make_icon_btn(
            "flip_v",
            self._cad_tip("Flip Vertical", "", "Mirror active layer Top ↕ Bottom."),
            self.toggle_active_layer_flip_v,
            checkable=False,
            obj_name="IconToggleBlue",
        )
        self.btn_flip_v.setCheckable(True)
        tb.addWidget(self._make_tool_tray(btn_rot_ccw, btn_rot_cw, self.btn_flip_h, self.btn_flip_v))

        # Group 4: XCLIP Crop
        tb.addWidget(
            self._make_tool_tray(
                make_tool_btn(
                    "crop_rect",
                    "crop_rect",
                    "Crop Rectangle (XCLIP)",
                    "K",
                    "Drag a rectangle on the active layer to KEEP inside (non-destructively hides titleblock/borders).",
                    accent="cyan",
                ),
                make_tool_btn(
                    "crop_poly",
                    "crop_poly",
                    "Crop Polygon (XCLIP)",
                    "G",
                    "Click polygon corners to KEEP inside (Shift=Ortho, Right-Click / Enter to close).",
                    accent="cyan",
                ),
            )
        )

        # Group 5: Measure & Markup
        tb.addWidget(
            self._make_tool_tray(
                make_tool_btn("dim_distance", "dim_distance", "Distance Dimension", "D", "Click P1 → P2 (Shift=Ortho) → Drag offset to place dimension.", accent="red"),
                make_tool_btn("dim_perimeter", "dim_perimeter", "Perimeter Polyline", "P", "Click vertices along a path, Right-Click / Enter to finish.", accent="red"),
                make_tool_btn("dim_area", "dim_area", "Polygon Area", "A", "Click corners of an area, Right-Click / Enter to close.", accent="red"),
                make_tool_btn("add_text", "text_note", "Quick Text Note", "T", "Click anywhere on the drawing to place an editable text note.", accent="red"),
            )
        )

        # Group 6: Scale 1:1 Calibration
        btn_scale_2pt = make_tool_btn(
            "calibrate_scale",
            "scale_2pt",
            "Scale by 2 Points (1:1)",
            "C",
            "Pick 2 known points (Shift=Ortho H/V) and enter real-world distance (mm/m) to calibrate exact 1:1 scale.",
            accent="emerald",
        )
        self.btn_auto_grid = self._make_icon_btn(
            "auto_grid",
            self._cad_tip(
                "Auto-Scale by Construction Grid",
                "",
                "Automatically detect grid bubbles & bay dimensions (e.g. P7↔P6 = 6322) to calibrate exact 1:N scale.",
            ),
            self.run_auto_scale_by_grid,
            color_idle="#047857",
            color_active="#047857",
        )
        tb.addWidget(self._make_tool_tray(btn_scale_2pt, self.btn_auto_grid))

        tb.addSeparator()

        self.cmb_dim_scale = FluentComboBox()
        self.cmb_dim_scale.setEditable(True)
        self.cmb_dim_scale.setFixedWidth(96)
        self.cmb_dim_scale.setFixedHeight(24)
        self.cmb_dim_scale.setToolTip(
            self._cad_tip("Dimension Scale", "", "Scale used for Distance, Perimeter & Area measurements (Auto follows REF scale).")
        )
        self.cmb_dim_scale.addItem("Auto", None)
        for s in STANDARD_SCALES:
            self.cmb_dim_scale.addItem(_format_scale(s), s)
        self.cmb_dim_scale.setCurrentIndex(0)
        self.cmb_dim_scale.currentTextChanged.connect(self._on_dim_scale_changed)

        self.cmb_dim_unit = FluentComboBox()
        self.cmb_dim_unit.addItems(["mm", "cm", "m"])
        self.cmb_dim_unit.setFixedWidth(68)
        self.cmb_dim_unit.setFixedHeight(24)
        self.cmb_dim_unit.setToolTip(self._cad_tip("Measurement Unit", "", "Display unit for dimensions (mm / cm / m)."))
        self.cmb_dim_unit.currentTextChanged.connect(self._on_dim_style_changed)

        self.cmb_dim_tick = FluentComboBox()
        self.cmb_dim_tick.addItem("Tick /", "tick")
        self.cmb_dim_tick.addItem("Arrow ↔", "arrow")
        self.cmb_dim_tick.setFixedWidth(96)
        self.cmb_dim_tick.setFixedHeight(24)
        self.cmb_dim_tick.setToolTip(self._cad_tip("Dimension Endpoint Style", "", "Switch between architectural 45° tick and CAD arrow."))
        self.cmb_dim_tick.currentIndexChanged.connect(self._on_dim_style_changed)

        lbl_fs_ico = QLabel()
        lbl_fs_ico.setPixmap(make_cad_icon("text_size_a", color_idle="#475569", size=15).pixmap(15, 15))
        lbl_fs_ico.setToolTip(self._cad_tip("Dimension Text Size", "", "Text height in points (1.0 pt – 36.0 pt)."))

        self.spn_dim_fs = QDoubleSpinBox()
        self.spn_dim_fs.setRange(1.0, 36.0)
        self.spn_dim_fs.setDecimals(1)
        self.spn_dim_fs.setSingleStep(0.5)
        self.spn_dim_fs.setValue(4.0)
        self.spn_dim_fs.setSuffix("pt")
        self.spn_dim_fs.setFixedWidth(76)
        self.spn_dim_fs.setFixedHeight(24)
        self.spn_dim_fs.setToolTip(self._cad_tip("Dimension Text Size", "", "Measurement text size (1.0 pt – 36.0 pt)."))
        self.spn_dim_fs.valueChanged.connect(self._on_dim_style_changed)

        lbl_lw_ico = QLabel()
        lbl_lw_ico.setPixmap(make_cad_icon("line_weight", color_idle="#475569", size=15).pixmap(15, 15))
        lbl_lw_ico.setToolTip(self._cad_tip("Dimension Line Weight", "", "Stroke weight in points (0.2 pt – 5.0 pt)."))

        self.spn_dim_lw = QDoubleSpinBox()
        self.spn_dim_lw.setRange(0.2, 5.0)
        self.spn_dim_lw.setDecimals(1)
        self.spn_dim_lw.setSingleStep(0.2)
        self.spn_dim_lw.setValue(0.5)
        self.spn_dim_lw.setSuffix("pt")
        self.spn_dim_lw.setFixedWidth(76)
        self.spn_dim_lw.setFixedHeight(24)
        self.spn_dim_lw.setToolTip(self._cad_tip("Dimension Line Weight", "", "Measurement line weight (0.2 pt – 5.0 pt)."))
        self.spn_dim_lw.valueChanged.connect(self._on_dim_style_changed)

        self.btn_dim_color = QPushButton()
        self.btn_dim_color.setFixedSize(24, 24)
        self.btn_dim_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_dim_color.setToolTip(self._cad_tip("Dimension Color", "", "Pick stroke & text color for measurements."))
        self._update_dim_color_btn()
        self.btn_dim_color.clicked.connect(self._pick_dim_color)

        btn_clr_dims = self._make_icon_btn(
            "trash",
            self._cad_tip("Clear All Measurements", "", "Delete all dimensions and text notes (press Delete key to remove selected item)."),
            self.clear_annotations,
            obj_name="IconBtnDanger",
            btn_size=24,
            icon_size=17,
        )

        self._dim_fs_ico = lbl_fs_ico
        self._dim_lw_ico = lbl_lw_ico
        self._btn_clr_dims = btn_clr_dims

        dim_tray = QFrame()
        dim_tray.setObjectName("ToolTray")
        dim_lay = QHBoxLayout(dim_tray)
        dim_lay.setContentsMargins(5, 3, 5, 3)
        dim_lay.setSpacing(5)
        for w in (
            self.cmb_dim_scale,
            self.cmb_dim_unit,
            self.cmb_dim_tick,
            self._dim_fs_ico,
            self.spn_dim_fs,
            self._dim_lw_ico,
            self.spn_dim_lw,
            self.btn_dim_color,
            self._btn_clr_dims,
        ):
            dim_lay.addWidget(w)
        self._compact_dim_lay = dim_lay
        tb.addWidget(dim_tray)

    def _build_full_ribbon(self) -> None:
        """Build the optional Single-Row Unified CAD Ribbon (7 strict 3-row groups separated by 1px vertical lines)."""
        scroll = QScrollArea(self)
        scroll.setObjectName("FullRibbonScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setFixedHeight(106)

        strip = QFrame()
        strip.setObjectName("FullRibbonStrip")
        strip_lay = QHBoxLayout(strip)
        strip_lay.setContentsMargins(0, 0, 0, 0)
        strip_lay.setSpacing(0)

        def _make_section(title: str, stretch_tail: bool = False) -> Tuple[QFrame, QHBoxLayout]:
            sec = QFrame()
            sec.setObjectName("RibbonSectionLast" if stretch_tail else "RibbonSection")
            sec_lay = QVBoxLayout(sec)
            sec_lay.setContentsMargins(0, 0, 0, 0)
            sec_lay.setSpacing(0)

            body = QWidget()
            body.setObjectName("RibbonBody")
            body.setFixedHeight(85)
            body_lay = QHBoxLayout(body)
            body_lay.setContentsMargins(5, 4, 5, 4)
            body_lay.setSpacing(3)
            sec_lay.addWidget(body, 0)

            footer = QLabel(title)
            footer.setObjectName("RibbonFooter")
            footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
            footer.setFixedHeight(20)
            sec_lay.addWidget(footer, 0)

            strip_lay.addWidget(sec, 1 if stretch_tail else 0)
            return sec, body_lay

        def _make_3row_grid() -> Tuple[QWidget, QGridLayout]:
            host = QWidget()
            host.setObjectName("RibbonGridHost")
            g = QGridLayout(host)
            g.setContentsMargins(0, 0, 0, 0)
            g.setHorizontalSpacing(3)
            g.setVerticalSpacing(2)
            for r in range(3):
                g.setRowMinimumHeight(r, 24)
            return host, g

        def _hero_btn(
            icon_name: str,
            label: str,
            tip: str,
            slot=None,
            *,
            obj_name: str = "RibbonHeroBtn",
            icon_color: str = "#334155",
            active_color: str = "#1d4ed8",
            checkable: bool = False,
            checked: bool = False,
            min_w: int = 52,
        ) -> QToolButton:
            btn = QToolButton()
            btn.setObjectName(obj_name)
            btn.setText(label)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setIcon(make_cad_icon(icon_name, color_idle=icon_color, color_active=active_color, size=22))
            btn.setIconSize(QSize(22, 22))
            btn.setFixedHeight(76)
            btn.setMinimumWidth(min_w)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.setCheckable(checkable)
            if checkable:
                btn.setChecked(checked)
            if slot is not None:
                if checkable:
                    btn.toggled.connect(slot)
                else:
                    btn.clicked.connect(slot)
            return btn

        def _cell_btn(
            icon_name: str,
            label: str,
            tip: str,
            slot=None,
            *,
            obj_name: str = "RibbonCellBtn",
            icon_color: str = "#334155",
            active_color: str = "#1d4ed8",
            checkable: bool = False,
            checked: bool = False,
        ) -> QToolButton:
            btn = QToolButton()
            btn.setObjectName(obj_name)
            btn.setText(label)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.setIcon(make_cad_icon(icon_name, color_idle=icon_color, color_active=active_color, size=15))
            btn.setIconSize(QSize(15, 15))
            btn.setFixedHeight(24)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.setCheckable(checkable)
            if checkable:
                btn.setChecked(checked)
            if slot is not None:
                if checkable:
                    btn.toggled.connect(slot)
                else:
                    btn.clicked.connect(slot)
            return btn

        def _bind_tool_action(btn: QToolButton, key: str) -> QToolButton:
            act = self._tool_actions[key]
            btn.setCheckable(True)
            btn.setChecked(act.isChecked())
            btn.setToolTip(act.toolTip())
            btn.clicked.connect(act.trigger)
            act.toggled.connect(btn.setChecked)
            return btn

        def _sync_pair(compact_btn: QToolButton, ribbon_btn: QToolButton, *, by_click: bool = False) -> None:
            ribbon_btn.setCheckable(True)
            ribbon_btn.setChecked(compact_btn.isChecked())
            if by_click:
                ribbon_btn.clicked.connect(compact_btn.click)
                compact_btn.toggled.connect(ribbon_btn.setChecked)
            else:
                def _c_to_r(val: bool) -> None:
                    if ribbon_btn.isChecked() != val:
                        ribbon_btn.blockSignals(True)
                        ribbon_btn.setChecked(val)
                        ribbon_btn.blockSignals(False)

                def _r_to_c(val: bool) -> None:
                    if compact_btn.isChecked() != val:
                        compact_btn.setChecked(val)

                compact_btn.toggled.connect(_c_to_r)
                ribbon_btn.toggled.connect(_r_to_c)

        # --- 1. PROJECT (Hero Add PDF + 1 col x 3 rows) ---
        _, b_proj = _make_section("Project")
        b_proj.addWidget(
            _hero_btn(
                "add",
                "Add PDF",
                self._cad_tip("Add PDF Drawings", "Ctrl+O", "Add one or more architectural PDF files to the current tab."),
                self.add_pdfs_dialog,
                obj_name="RibbonHeroPrimary",
                icon_color="#ffffff",
                active_color="#ffffff",
                min_w=66,
            )
        )
        proj_host, proj_g = _make_3row_grid()
        proj_g.addWidget(
            _cell_btn("open", "Open", self._cad_tip("Open Overlay Project", "Ctrl+Shift+O", "Open saved Overlay Project(s) (.pdfovl) in tabs."), self.open_project_dialog),
            0, 0,
        )
        proj_g.addWidget(
            _cell_btn("save", "Save", self._cad_tip("Save Overlay Project", "Ctrl+S", "Save current layers, alignment, XCLIP & measurements (.pdfovl)."), lambda: self.save_project(force_dialog=False)),
            1, 0,
        )
        proj_g.addWidget(
            _cell_btn("trash", "Clear", self._cad_tip("Clear Current Tab", "", "Remove all PDF layers, measurements, and text notes in the current tab."), self.clear_all, obj_name="RibbonCellBtnDanger", icon_color="#dc2626", active_color="#b91c1c"),
            2, 0,
        )
        b_proj.addWidget(proj_host)

        # --- 2. VIEW (1 col x 3 rows) ---
        _, b_view = _make_section("View")
        view_host, view_g = _make_3row_grid()
        view_g.addWidget(
            _cell_btn("zoom_fit", "Fit View", self._cad_tip("Zoom Fit Sheet", "F", "Fit the Reference drawing sheet cleanly into the viewport."), self.canvas.fit_to_sheet),
            0, 0,
        )
        view_g.addWidget(
            _cell_btn("zoom_fit", "Zoom 100%", self._cad_tip("Zoom 100%", "Ctrl+1", "Reset canvas zoom to exact 100%."), self.canvas.reset_zoom_100),
            1, 0,
        )
        r_thin = _cell_btn("thin_lines", "Thin Lines", self.chk_boost.toolTip(), checkable=True, checked=self.chk_boost.isChecked())
        _sync_pair(self.chk_boost, r_thin)
        view_g.addWidget(r_thin, 2, 0)
        b_view.addWidget(view_host)

        # --- 3. ALIGN (2 cols x 3 rows) ---
        _, b_align = _make_section("Align")
        align_host, align_g = _make_3row_grid()
        align_g.addWidget(_bind_tool_action(_cell_btn("select", "Select", ""), "pan"), 0, 0)
        align_g.addWidget(_bind_tool_action(_cell_btn("move", "Move", ""), "drag_layer"), 1, 0)
        align_g.addWidget(_bind_tool_action(_cell_btn("align_1pt", "1-Pt Align", ""), "align_1pt"), 2, 0)
        align_g.addWidget(_bind_tool_action(_cell_btn("align_axis_x", "Axis X", ""), "align_axis_x"), 0, 1)
        align_g.addWidget(_bind_tool_action(_cell_btn("align_axis_y", "Axis Y", ""), "align_axis_y"), 1, 1)
        align_g.addWidget(_bind_tool_action(_cell_btn("align_2pt", "2-Pt Align", ""), "align_2pt"), 2, 1)
        b_align.addWidget(align_host)

        # --- 4. TRANSFORM & CLIP (Row 0: Rotate | Row 1: Flip | Row 2: Crop) ---
        _, b_trans = _make_section("Transform & Clip")
        trans_host, trans_g = _make_3row_grid()
        trans_g.addWidget(
            _cell_btn("rot_ccw", "Rot CCW", self._cad_tip("Rotate 90° Counter-Clockwise", "", "Rotate active layer 90° CCW around its visual center."), lambda: self.rotate_active_layer_90(-90.0)),
            0, 0,
        )
        trans_g.addWidget(
            _cell_btn("rot_cw", "Rot CW", self._cad_tip("Rotate 90° Clockwise", "", "Rotate active layer 90° CW around its visual center."), lambda: self.rotate_active_layer_90(90.0)),
            0, 1,
        )
        r_fliph = _cell_btn("flip_h", "Flip H", self.btn_flip_h.toolTip())
        _sync_pair(self.btn_flip_h, r_fliph, by_click=True)
        trans_g.addWidget(r_fliph, 1, 0)

        r_flipv = _cell_btn("flip_v", "Flip V", self.btn_flip_v.toolTip())
        _sync_pair(self.btn_flip_v, r_flipv, by_click=True)
        trans_g.addWidget(r_flipv, 1, 1)
        trans_g.addWidget(
            _bind_tool_action(_cell_btn("crop_rect", "Crop Rect", "", obj_name="RibbonCellBtnCyan", icon_color="#0e7490", active_color="#0369a1"), "crop_rect"),
            2, 0,
        )
        trans_g.addWidget(
            _bind_tool_action(_cell_btn("crop_poly", "Crop Poly", "", obj_name="RibbonCellBtnCyan", icon_color="#0e7490", active_color="#0369a1"), "crop_poly"),
            2, 1,
        )
        b_trans.addWidget(trans_host)

        # --- 5. MEASURE & SCALE (Hero Dim + 4 cols x 3 rows) ---
        _, b_meas = _make_section("Measure & Scale")
        b_meas.addWidget(
            _bind_tool_action(
                _hero_btn("dim_distance", "Dim", "", obj_name="RibbonHeroRed", icon_color="#dc2626", active_color="#b91c1c", min_w=50),
                "dim_distance",
            )
        )
        meas_host, meas_g = _make_3row_grid()
        meas_g.addWidget(_bind_tool_action(_cell_btn("dim_perimeter", "Perim", "", obj_name="RibbonCellBtnRed", icon_color="#dc2626", active_color="#b91c1c"), "dim_perimeter"), 0, 0)
        meas_g.addWidget(_bind_tool_action(_cell_btn("dim_area", "Area", "", obj_name="RibbonCellBtnRed", icon_color="#dc2626", active_color="#b91c1c"), "dim_area"), 1, 0)
        meas_g.addWidget(_bind_tool_action(_cell_btn("text_note", "Text", "", obj_name="RibbonCellBtnRed", icon_color="#dc2626", active_color="#b91c1c"), "add_text"), 2, 0)

        meas_g.addWidget(_bind_tool_action(_cell_btn("scale_2pt", "Scale 2-Pt", "", obj_name="RibbonCellBtnEmerald", icon_color="#047857", active_color="#047857"), "calibrate_scale"), 0, 1)
        meas_g.addWidget(
            _cell_btn("auto_grid", "Auto Grid", self.btn_auto_grid.toolTip(), self.run_auto_scale_by_grid, obj_name="RibbonCellBtnEmerald", icon_color="#047857", active_color="#047857"),
            1, 1,
        )
        meas_g.addWidget(
            _cell_btn("zoom_fit", "Fit to Ref", self._cad_tip("Scale-to-Fit All Checked Layers", "", "Scale and fit all checked layers cleanly onto the Reference sheet."), self.fit_all_checked_layers_to_ref, obj_name="RibbonCellBtnEmerald", icon_color="#047857", active_color="#047857"),
            2, 1,
        )

        # Reparentable slots for shared Dim Style combos/spinboxes (Col 2 & Col 3)
        self._ribbon_dim_scale_slot = QHBoxLayout()
        self._ribbon_dim_scale_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_dim_tick_slot = QHBoxLayout()
        self._ribbon_dim_tick_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_dim_unit_slot = QHBoxLayout()
        self._ribbon_dim_unit_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_dim_fs_slot = QHBoxLayout()
        self._ribbon_dim_fs_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_dim_fs_slot.setSpacing(3)
        self._ribbon_dim_lw_slot = QHBoxLayout()
        self._ribbon_dim_lw_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_dim_lw_slot.setSpacing(3)
        self._ribbon_dim_color_slot = QHBoxLayout()
        self._ribbon_dim_color_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_dim_color_slot.setSpacing(4)

        meas_g.addLayout(self._ribbon_dim_scale_slot, 0, 2)
        meas_g.addLayout(self._ribbon_dim_tick_slot, 1, 2)
        meas_g.addLayout(self._ribbon_dim_unit_slot, 2, 2)
        meas_g.addLayout(self._ribbon_dim_fs_slot, 0, 3)
        meas_g.addLayout(self._ribbon_dim_lw_slot, 1, 3)
        meas_g.addLayout(self._ribbon_dim_color_slot, 2, 3)
        b_meas.addWidget(meas_host)

        # --- 6. OSNAP (Hero OSNAP + 2 cols x 3 rows) ---
        _, b_snap = _make_section("OSNAP")
        r_osnap = _hero_btn(
            "osnap",
            "OSNAP",
            self.chk_osnap.toolTip(),
            obj_name="RibbonHeroOsnap",
            icon_color="#334155",
            active_color="#1d4ed8",
            checkable=True,
            checked=self.chk_osnap.isChecked(),
            min_w=60,
        )
        _sync_pair(self.chk_osnap, r_osnap)
        b_snap.addWidget(r_osnap)

        snap_host, snap_g = _make_3row_grid()
        for (row, col, ico, lbl, compact_chk) in (
            (0, 0, "snap_int", "INT", self.chk_snap_int),
            (1, 0, "snap_end", "END", self.chk_snap_end),
            (2, 0, "snap_mid", "MID", self.chk_snap_mid),
            (0, 1, "snap_cen", "CEN", self.chk_snap_cen),
            (1, 1, "snap_per", "PER", self.chk_snap_per),
            (2, 1, "snap_axis", "AXIS", self.chk_snap_axis),
        ):
            rb = _cell_btn(ico, lbl, compact_chk.toolTip(), checkable=True, checked=compact_chk.isChecked())
            _sync_pair(compact_chk, rb)
            snap_g.addWidget(rb, row, col)
        b_snap.addWidget(snap_host)

        # --- 7. EXPORT (Hero Export PDF + 2 cols x 3 rows) ---
        _, b_exp = _make_section("Export", stretch_tail=True)
        b_exp.addWidget(
            _hero_btn(
                "export_pdf",
                "Export PDF",
                self.btn_export.toolTip(),
                self.export_pdf_dialog,
                obj_name="RibbonHeroSuccess",
                icon_color="#ffffff",
                active_color="#ffffff",
                min_w=80,
            )
        )
        exp_host, exp_g = _make_3row_grid()
        exp_g.addWidget(
            _cell_btn("export_dxf", "Export DXF", self.btn_export_dxf.toolTip(), self.export_dxf_dialog, icon_color="#b45309", active_color="#b45309"),
            0, 0,
        )
        exp_g.addWidget(
            _cell_btn("batch", "Batch", self.btn_batch_overlay.toolTip(), self.open_batch_overlay_dialog, icon_color="#6d28d9", active_color="#6d28d9"),
            1, 0,
        )
        r_exp_dims = _cell_btn("export_dims", "Export Dims", self.chk_export_dims.toolTip(), checkable=True, checked=self.chk_export_dims.isChecked())
        _sync_pair(self.chk_export_dims, r_exp_dims)
        exp_g.addWidget(r_exp_dims, 2, 0)

        self._ribbon_exp_mode_slot = QHBoxLayout()
        self._ribbon_exp_mode_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_exp_dpi_slot = QHBoxLayout()
        self._ribbon_exp_dpi_slot.setContentsMargins(0, 0, 0, 0)
        self._ribbon_exp_blend_slot = QHBoxLayout()
        self._ribbon_exp_blend_slot.setContentsMargins(0, 0, 0, 0)
        exp_g.addLayout(self._ribbon_exp_mode_slot, 0, 1)
        exp_g.addLayout(self._ribbon_exp_dpi_slot, 1, 1)
        exp_g.addLayout(self._ribbon_exp_blend_slot, 2, 1)
        b_exp.addWidget(exp_host)
        b_exp.addStretch(1)

        scroll.setWidget(strip)
        scroll.setVisible(False)
        self._full_ribbon_strip = strip
        def _sync_ribbon_scroll_height(*_args) -> None:
            hbar = scroll.horizontalScrollBar()
            need_h = 117 if hbar.maximum() > 0 else 106
            if scroll.height() != need_h:
                scroll.setFixedHeight(need_h)
        scroll.horizontalScrollBar().rangeChanged.connect(_sync_ribbon_scroll_height)
        self._sync_ribbon_scroll_height = _sync_ribbon_scroll_height
        self._full_ribbon_scroll = scroll
        self._central_lay.insertWidget(0, scroll, 0)

    def set_toolbar_mode(self, mode: str, *, persist: bool = True) -> None:
        """Switch atomically (zero-flicker) between 'ribbon' (Show Full Ribbon) and 'compact' (Minimize to Panel Buttons)."""
        mode = "ribbon" if str(mode).lower() == "ribbon" else "compact"
        is_ribbon = mode == "ribbon"
        self._toolbar_mode = mode

        self.setUpdatesEnabled(False)
        self.canvas.setUpdatesEnabled(False)
        try:
            # Clear any leftover stretch spacer in _ribbon_dim_color_slot so repeated switches stay clean
            for idx in range(self._ribbon_dim_color_slot.count() - 1, -1, -1):
                item = self._ribbon_dim_color_slot.itemAt(idx)
                if item is not None and item.widget() is None:
                    self._ribbon_dim_color_slot.takeAt(idx)

            if is_ribbon:
                # Move shared Export combos into Full Ribbon Col 2 (uniform 150px x 24px)
                for cb, slot in (
                    (self.cmb_export_mode, self._ribbon_exp_mode_slot),
                    (self.cmb_dpi, self._ribbon_exp_dpi_slot),
                    (self.cmb_blend, self._ribbon_exp_blend_slot),
                ):
                    cb.setFixedWidth(150)
                    cb.setFixedHeight(24)
                    slot.addWidget(cb)

                # Move shared Dim Style controls into Full Ribbon Measure & Scale Col 3 & Col 4
                self.cmb_dim_scale.setFixedWidth(96)
                self.cmb_dim_tick.setFixedWidth(96)
                self.cmb_dim_unit.setFixedWidth(96)
                self._ribbon_dim_scale_slot.addWidget(self.cmb_dim_scale)
                self._ribbon_dim_tick_slot.addWidget(self.cmb_dim_tick)
                self._ribbon_dim_unit_slot.addWidget(self.cmb_dim_unit)

                self._dim_fs_ico.setFixedWidth(18)
                self._dim_fs_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._dim_lw_ico.setFixedWidth(18)
                self._dim_lw_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._btn_clr_dims.setFixedSize(18, 24)
                self._btn_clr_dims.setIconSize(QSize(15, 15))
                self._btn_clr_dims.setStyleSheet(
                    "QToolButton { background: transparent; border: none; border-radius: 4px; padding: 0; }"
                    "QToolButton:hover { background: #fee2e2; }"
                )

                self._ribbon_dim_fs_slot.addWidget(self._dim_fs_ico)
                self._ribbon_dim_fs_slot.addWidget(self.spn_dim_fs)
                self._ribbon_dim_lw_slot.addWidget(self._dim_lw_ico)
                self._ribbon_dim_lw_slot.addWidget(self.spn_dim_lw)
                self._ribbon_dim_color_slot.setSpacing(3)
                self._ribbon_dim_color_slot.addWidget(self._btn_clr_dims)
                self._ribbon_dim_color_slot.addWidget(self.btn_dim_color)

                # Pre-size ribbon height before showing to avoid a secondary 106px -> 117px bounce
                strip_w = self._full_ribbon_strip.sizeHint().width()
                win_w = max(1, self.width())
                self._full_ribbon_scroll.setFixedHeight(117 if strip_w > win_w else 106)
            else:
                # Restore shared Export combos into Compact Primary Toolbar
                self.cmb_export_mode.setFixedWidth(150)
                self.cmb_export_mode.setFixedHeight(28)
                self.cmb_dpi.setFixedWidth(96)
                self.cmb_dpi.setFixedHeight(28)
                self.cmb_blend.setFixedWidth(104)
                self.cmb_blend.setFixedHeight(28)
                self._compact_export_combo_lay.addWidget(self.cmb_export_mode)
                self._compact_export_combo_lay.addWidget(self.cmb_dpi)
                self._compact_export_combo_lay.addWidget(self.cmb_blend)

                # Restore shared Dim Style controls into Compact CAD Toolbar
                self._dim_fs_ico.setFixedWidth(16)
                self._dim_lw_ico.setFixedWidth(16)
                self._btn_clr_dims.setFixedSize(24, 24)
                self._btn_clr_dims.setIconSize(QSize(17, 17))
                self._btn_clr_dims.setStyleSheet("")
                self.cmb_dim_scale.setFixedWidth(96)
                self.cmb_dim_unit.setFixedWidth(68)
                self.cmb_dim_tick.setFixedWidth(96)
                for w in (
                    self.cmb_dim_scale,
                    self.cmb_dim_unit,
                    self.cmb_dim_tick,
                    self._dim_fs_ico,
                    self.spn_dim_fs,
                    self._dim_lw_ico,
                    self.spn_dim_lw,
                    self.btn_dim_color,
                    self._btn_clr_dims,
                ):
                    self._compact_dim_lay.addWidget(w)

            self._update_dim_color_btn()

            self._tb_primary.setVisible(not is_ribbon)
            self._tb_cad.setVisible(not is_ribbon)
            self._full_ribbon_scroll.setVisible(is_ribbon)

            self.act_mode_ribbon.setChecked(is_ribbon)
            self.act_mode_compact.setChecked(not is_ribbon)
            self.btn_ribbon_toggle.setText("Minimize to Panel Buttons ▴" if is_ribbon else "Show Full Ribbon ▾")

            # Compute final geometry while painting is frozen so Qt renders 1 single atomic frame
            if self._full_ribbon_strip.layout() is not None:
                self._full_ribbon_strip.layout().activate()
            self._central_lay.activate()
            if self.layout() is not None:
                self.layout().activate()
        finally:
            self.canvas.setUpdatesEnabled(True)
            self.setUpdatesEnabled(True)
            self.update()

        if persist:
            self._ui_settings.setValue("ui/toolbar_mode", mode)

    def _apply_global_style(self) -> None:
        down_icon = qss_url(os.path.join("assets", "chevron_down.png"))
        up_icon = qss_url(os.path.join("assets", "chevron_up.png"))
        check_icon = qss_url(os.path.join("assets", "check_white.png"))
        self.setStyleSheet(
            f"""
            QMainWindow, QDialog {{
                background: #f3f4f6;
                color: #111827;
            }}
            QWidget {{
                color: #111827;
            }}
            QMenuBar {{
                background: #f8fafc;
                color: #0f172a;
                border-bottom: 1px solid #d8e0ea;
                padding: 2px 4px;
            }}
            QMenuBar::item {{
                background: transparent;
                color: #334155;
                padding: 4px 8px;
                border-radius: 4px;
            }}
            QMenuBar::item:selected {{
                background: #dbeafe;
                color: #1d4ed8;
            }}
            QMenu {{
                background: #ffffff;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                padding: 4px;
            }}
            QMenu::item {{
                padding: 6px 26px 6px 10px;
                margin: 1px 0px;
                border-radius: 5px;
                color: #1e293b;
            }}
            QMenu::item:selected {{
                background: #eff6ff;
                color: #1d4ed8;
            }}
            QMenu::item:disabled {{
                color: #94a3b8;
            }}
            QMenu::separator {{
                height: 1px;
                background: #e2e8f0;
                margin: 4px 6px;
            }}
            QToolTip {{
                background-color: #0f172a;
                color: #f8fafc;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 6px 9px;
                font-size: 12px;
            }}
            QToolBar {{
                background: #ffffff;
                color: #0f172a;
                border-bottom: 1px solid #d8e0ea;
                spacing: 5px;
                padding: 4px 8px;
            }}
            QToolBar::separator {{
                background: #d8e0ea;
                width: 1px;
                margin: 4px 4px;
            }}
            QFrame#ToolTray {{
                background: #f4f7fa;
                border: 1px solid #dfe6ef;
                border-radius: 7px;
            }}
            QLabel, QCheckBox, QRadioButton {{
                color: #111827;
                background: transparent;
                font-size: 12px;
            }}
            QCheckBox, QRadioButton {{
                spacing: 6px;
            }}
            QCheckBox::indicator {{
                width: 15px;
                height: 15px;
                border-radius: 3px;
                border: 1.5px solid #94a3b8;
                background: #ffffff;
            }}
            QCheckBox::indicator:hover {{
                border-color: #2563eb;
            }}
            QCheckBox::indicator:checked {{
                background: #2563eb;
                border-color: #2563eb;
                image: url("{check_icon}");
            }}
            QCheckBox::indicator:disabled {{
                background: #f1f5f9;
                border-color: #cbd5e1;
            }}
            QRadioButton::indicator {{
                width: 14px;
                height: 14px;
                border-radius: 8px;
                border: 1.5px solid #94a3b8;
                background: #ffffff;
            }}
            QRadioButton::indicator:hover {{
                border-color: #2563eb;
            }}
            QRadioButton::indicator:checked {{
                width: 8px;
                height: 8px;
                border-radius: 8px;
                border: 4.5px solid #2563eb;
                background: #ffffff;
            }}
            QScrollArea#FullRibbonScroll {{
                background: #ffffff;
                border: none;
                border-bottom: 1px solid #cbd5e1;
            }}
            QFrame#FullRibbonStrip {{
                background: #ffffff;
                border: none;
            }}
            QFrame#RibbonSection {{
                background: #ffffff;
                border: none;
                border-right: 1px solid #d5dbe3;
            }}
            QFrame#RibbonSectionLast {{
                background: #ffffff;
                border: none;
            }}
            QWidget#RibbonBody, QWidget#RibbonGridHost {{
                background: transparent;
            }}
            QLabel#RibbonFooter {{
                background: #f8fafc;
                color: #64748b;
                font-size: 11px;
                font-weight: 500;
                border-top: 1px solid #e2e8f0;
                padding: 0 6px;
            }}
            QToolButton#RibbonModeToggleBtn {{
                background: #eff6ff;
                color: #1d4ed8;
                border: 1px solid #bfdbfe;
                border-radius: 4px;
                padding: 0 9px;
                margin: 2px 6px 2px 0px;
                font-size: 11px;
                font-weight: 600;
            }}
            QToolButton#RibbonModeToggleBtn:hover {{
                background: #dbeafe;
                border-color: #60a5fa;
            }}
            QToolButton#RibbonHeroBtn, QToolButton#RibbonHeroOsnap, QToolButton#RibbonHeroRed {{
                background: transparent;
                color: #0f172a;
                border: 1px solid transparent;
                border-radius: 5px;
                padding: 4px 6px;
                font-size: 12px;
                font-weight: 500;
            }}
            QToolButton#RibbonHeroBtn:hover, QToolButton#RibbonHeroOsnap:hover {{
                background: #eff6ff;
                border-color: #bfdbfe;
            }}
            QToolButton#RibbonHeroOsnap:checked {{
                background: #dbeafe;
                color: #1d4ed8;
                border-color: #3b82f6;
                font-weight: 600;
            }}
            QToolButton#RibbonHeroRed:hover {{
                background: #fef2f2;
                border-color: #fecaca;
            }}
            QToolButton#RibbonHeroRed:checked {{
                background: #fee2e2;
                color: #b91c1c;
                border-color: #f87171;
                font-weight: 600;
            }}
            QToolButton#RibbonHeroPrimary {{
                background: #2563eb;
                color: #ffffff;
                border: 1px solid #1d4ed8;
                border-radius: 5px;
                padding: 4px 6px;
                font-size: 12px;
                font-weight: 600;
            }}
            QToolButton#RibbonHeroPrimary:hover {{
                background: #1d4ed8;
            }}
            QToolButton#RibbonHeroSuccess {{
                background: #059669;
                color: #ffffff;
                border: 1px solid #047857;
                border-radius: 5px;
                padding: 4px 6px;
                font-size: 12px;
                font-weight: 600;
            }}
            QToolButton#RibbonHeroSuccess:hover {{
                background: #047857;
            }}
            QToolButton#RibbonCellBtn, QToolButton#RibbonCellBtnCyan,
            QToolButton#RibbonCellBtnRed, QToolButton#RibbonCellBtnEmerald,
            QToolButton#RibbonCellBtnDanger {{
                background: transparent;
                color: #1e293b;
                border: 1px solid transparent;
                border-radius: 4px;
                padding: 0 6px;
                font-size: 12px;
                text-align: left;
            }}
            QToolButton#RibbonCellBtn:hover {{
                background: #f1f5f9;
                border-color: #cbd5e1;
            }}
            QToolButton#RibbonCellBtn:checked {{
                background: #dbeafe;
                color: #1d4ed8;
                border-color: #60a5fa;
                font-weight: 600;
            }}
            QToolButton#RibbonCellBtnCyan:hover {{
                background: #ecfeff;
                border-color: #a5f3fc;
            }}
            QToolButton#RibbonCellBtnCyan:checked {{
                background: #cffafe;
                color: #0e7490;
                border-color: #22d3ee;
                font-weight: 600;
            }}
            QToolButton#RibbonCellBtnRed:hover {{
                background: #fef2f2;
                border-color: #fecaca;
            }}
            QToolButton#RibbonCellBtnRed:checked {{
                background: #fee2e2;
                color: #b91c1c;
                border-color: #f87171;
                font-weight: 600;
            }}
            QToolButton#RibbonCellBtnEmerald:hover {{
                background: #ecfdf5;
                border-color: #a7f3d0;
            }}
            QToolButton#RibbonCellBtnEmerald:checked {{
                background: #d1fae5;
                color: #047857;
                border-color: #34d399;
                font-weight: 600;
            }}
            QToolButton#RibbonCellBtnDanger:hover {{
                background: #fee2e2;
                color: #b91c1c;
                border-color: #fca5a5;
            }}
            QStatusBar {{
                background: #f8fafc;
                color: #1f2937;
                border-top: 1px solid #d8e0ea;
            }}
            QScrollArea {{
                background: #eef2f6;
            }}
            QPushButton {{
                height: 26px;
                padding: 0 10px;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                background: #ffffff;
                color: #0f172a;
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton:hover {{
                background: #f1f5f9;
                border-color: #94a3b8;
            }}
            QPushButton:pressed {{
                background: #e2e8f0;
            }}
            QPushButton:disabled {{
                color: #94a3b8;
                background: #f8fafc;
                border-color: #e2e8f0;
            }}
            QPushButton#PrimaryBtn {{
                height: 28px;
                padding: 0 11px;
                background: #2563eb;
                color: #ffffff;
                border: 1px solid #1d4ed8;
                font-weight: 600;
            }}
            QPushButton#PrimaryBtn:hover {{ background: #1d4ed8; border-color: #1e40af; }}
            QPushButton#SuccessBtn {{
                height: 28px;
                padding: 0 11px;
                background: #059669;
                color: #ffffff;
                border: 1px solid #047857;
                font-weight: 600;
            }}
            QPushButton#SuccessBtn:hover {{ background: #047857; border-color: #065f46; }}
            QPushButton#DxfBtn {{
                height: 28px;
                padding: 0 11px;
                background: #0f766e;
                color: #ffffff;
                border: 1px solid #115e59;
                font-weight: 600;
            }}
            QPushButton#DxfBtn:hover {{ background: #115e59; border-color: #134e4a; }}
            QPushButton#BatchBtn {{
                height: 28px;
                padding: 0 10px;
                background: #5b21b6;
                color: #ffffff;
                border: 1px solid #4c1d95;
                font-weight: 600;
            }}
            QPushButton#BatchBtn:hover {{ background: #4c1d95; border-color: #3b0764; }}
            QPushButton#IconBtn, QPushButton#IconBtnDanger, QPushButton#IconToggleBlue {{
                padding: 0px;
                border: 1px solid transparent;
                border-radius: 5px;
                background: transparent;
            }}
            QPushButton#IconBtn:hover, QPushButton#IconToggleBlue:hover {{
                background: #e9eff7;
                border-color: #cbd5e1;
            }}
            QPushButton#IconBtnDanger:hover {{
                background: #fee2e2;
                border-color: #fca5a5;
            }}
            QPushButton#IconToggleBlue:checked {{
                background: #dbeafe;
                border: 1.5px solid #2563eb;
            }}
            QPushButton#TogglePill {{
                height: 26px;
                padding: 0 8px;
                border: 1px solid #cbd5e1;
                border-radius: 5px;
                background: #f8fafc;
                color: #64748b;
                font-size: 11.5px;
                font-weight: 600;
            }}
            QPushButton#TogglePill:hover {{
                background: #f1f5f9;
                color: #0f172a;
            }}
            QPushButton#TogglePill:checked {{
                background: #dbeafe;
                border: 1.5px solid #2563eb;
                color: #1d4ed8;
                font-weight: 600;
            }}
            QPushButton#OsnapPill {{
                height: 26px;
                padding: 0 8px;
                border: 1px solid transparent;
                border-radius: 5px;
                background: transparent;
                color: #475569;
                font-size: 11px;
                font-weight: 700;
            }}
            QPushButton#OsnapPill:hover {{
                background: #e9eff7;
                border-color: #cbd5e1;
            }}
            QPushButton#OsnapPill:checked {{
                background: #d1fae5;
                border: 1.5px solid #059669;
                color: #047857;
                font-weight: 700;
            }}
            QToolButton {{
                padding: 0px;
                border: 1px solid transparent;
                border-radius: 5px;
                background: transparent;
                color: #0f172a;
            }}
            QToolButton:hover {{
                background: #e9eff7;
                border-color: #cbd5e1;
            }}
            QToolButton#ToolBtnBlue:checked {{
                background: #dbeafe;
                border: 1.5px solid #2563eb;
            }}
            QToolButton#ToolBtnCyan:checked {{
                background: #e0f2fe;
                border: 1.5px solid #0284c7;
            }}
            QToolButton#ToolBtnRed:checked {{
                background: #fee2e2;
                border: 1.5px solid #dc2626;
            }}
            QToolButton#ToolBtnEmerald:checked {{
                background: #d1fae5;
                border: 1.5px solid #059669;
            }}
            /* Unified Swiss CAD Precision Dropdown (crisp vector chevron painted by FluentComboBox) */
            QComboBox {{
                combobox-popup: 0;
                height: 26px;
                padding: 0 4px 0 8px;
                border: 1px solid #cbd5e1;
                border-radius: 5px;
                background: #ffffff;
                color: #0f172a;
                font-size: 11.5px;
                font-weight: 600;
            }}
            QComboBox:hover {{
                background: #f8fafc;
                border-color: #94a3b8;
            }}
            QComboBox:focus, QComboBox:on {{
                border: 1.5px solid #2563eb;
                background: #eff6ff;
                color: #1d4ed8;
            }}
            QComboBox:disabled {{
                background: #f1f5f9;
                color: #94a3b8;
                border-color: #e2e8f0;
            }}
            QComboBox::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: center right;
                width: 20px;
                border: none;
                background: transparent;
            }}
            QComboBox::down-arrow {{
                image: none;
                width: 0px;
                height: 0px;
            }}
            QComboBox QAbstractItemView {{
                background: #ffffff;
                color: #0f172a;
                selection-background-color: #eff6ff;
                selection-color: #1d4ed8;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                outline: none;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 8px;
                margin: 3px 1px 3px 0px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background: #cbd5e1;
                min-height: 28px;
                border-radius: 3px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: #94a3b8;
            }}
            QScrollBar::handle:vertical:pressed {{
                background: #64748b;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
                width: 0px;
                border: none;
                background: none;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            QScrollBar:horizontal {{
                background: transparent;
                height: 8px;
                margin: 0px 3px 1px 3px;
                border: none;
            }}
            QScrollBar::handle:horizontal {{
                background: #cbd5e1;
                min-width: 28px;
                border-radius: 3px;
            }}
            QScrollBar::handle:horizontal:hover {{
                background: #94a3b8;
            }}
            QScrollBar::handle:horizontal:pressed {{
                background: #64748b;
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                height: 0px;
                width: 0px;
                border: none;
                background: none;
            }}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: transparent;
            }}
            QSpinBox, QDoubleSpinBox {{
                height: 24px;
                padding: 0 20px 0 5px;
                border: 1px solid #cbd5e1;
                border-radius: 5px;
                background: #ffffff;
                color: #111827;
                selection-background-color: #2563eb;
                selection-color: #ffffff;
                font-size: 12px;
            }}
            QSpinBox:hover, QDoubleSpinBox:hover {{
                border-color: #94a3b8;
            }}
            QSpinBox:focus, QDoubleSpinBox:focus {{
                border: 1.5px solid #2563eb;
            }}
            QSpinBox:disabled, QDoubleSpinBox:disabled {{
                background: #f1f5f9;
                color: #94a3b8;
                border-color: #e2e8f0;
            }}
            QSpinBox::up-button, QDoubleSpinBox::up-button {{
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 15px;
                margin: 2px 2px 0px 0px;
                border: 1px solid #b8c4d6;
                border-top-left-radius: 3px;
                border-top-right-radius: 3px;
                background: #dbe3ef;
            }}
            QSpinBox::down-button, QDoubleSpinBox::down-button {{
                subcontrol-origin: padding;
                subcontrol-position: bottom right;
                width: 15px;
                margin: 0px 2px 2px 0px;
                border: 1px solid #b8c4d6;
                border-bottom-left-radius: 3px;
                border-bottom-right-radius: 3px;
                background: #dbe3ef;
            }}
            QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
            QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
                background: #c4d1e5;
                border-color: #94a3b8;
            }}
            QSpinBox::up-button:pressed, QDoubleSpinBox::up-button:pressed,
            QSpinBox::down-button:pressed, QDoubleSpinBox::down-button:pressed {{
                background: #bfdbfe;
                border-color: #2563eb;
            }}
            QSpinBox::up-button:disabled, QDoubleSpinBox::up-button:disabled,
            QSpinBox::down-button:disabled, QDoubleSpinBox::down-button:disabled {{
                background: #e9eef5;
                border-color: #dce3ed;
            }}
            QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
                image: url("{up_icon}");
                width: 7px;
                height: 7px;
            }}
            QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
                image: url("{down_icon}");
                width: 7px;
                height: 7px;
            }}
            QLineEdit {{
                padding: 2px 5px;
                border: 1px solid #cbd5e1;
                border-radius: 5px;
                background: #ffffff;
                color: #111827;
                selection-background-color: #2563eb;
                selection-color: #ffffff;
                font-size: 12px;
            }}
            """
        )

    def set_status(self, msg: str) -> None:
        self.status_bar.showMessage(msg)

    # --- Drag & Drop PDFs & Projects ---

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                lo = url.toLocalFile().lower()
                if lo.endswith((".pdf", ".pdfovl")):
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        projects: List[str] = []
        pdfs: List[str] = []
        for url in event.mimeData().urls():
            fp = url.toLocalFile()
            lo = fp.lower()
            if lo.endswith(".pdfovl"):
                projects.append(fp)
            elif lo.endswith(".pdf"):
                pdfs.append(fp)
        for p in projects:
            self.open_project_file(p)
        if pdfs:
            self.load_pdf_files(pdfs)

    # --- Loading PDFs ---

    def add_pdfs_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select Architectural PDF Drawings", "", "PDF Files (*.pdf)"
        )
        if files:
            self.load_pdf_files(files)

    def load_pdf_files(self, file_paths: List[str]) -> None:
        was_empty = len(self.layers) == 0
        # Phase 1: Open documents & resolve multi-page selections before starting the progress timer
        pending_items: List[Tuple[str, int, int]] = []  # (fpath, page_count, page_idx)
        for fpath in file_paths:
            try:
                doc = self.doc_manager.open_document(fpath)
                page_count = len(doc)
                if page_count == 0:
                    continue

                pages_to_add = [0]
                if page_count > 1:
                    self.set_status(f"Select page(s) for {os.path.basename(fpath)}...")
                    picked = pick_pdf_pages(
                        self.doc_manager, fpath, single_select=False, initial_page=0, parent=self
                    )
                    if not picked:
                        continue
                    pages_to_add = picked

                for p_idx in pages_to_add:
                    pending_items.append((fpath, page_count, p_idx))
            except Exception as exc:
                QMessageBox.warning(self, "Error Opening PDF", f"Could not open:\n{fpath}\n\n{exc}")

        if not pending_items:
            return

        # Phase 2: Render preview + build vector OSNAP index with live FloatingProgressCard (Elapsed + ETA)
        added = 0
        total_items = len(pending_items)
        cancelled = False
        self.progress_card.start(
            "Loading PDFs",
            total=total_items,
            detail=f"Preparing {os.path.basename(pending_items[0][0])}...",
            cancellable=(total_items > 1),
        )
        QApplication.processEvents()
        try:
            for step_idx, (fpath, page_count, p_idx) in enumerate(pending_items):
                if self.progress_card.is_cancelled:
                    cancelled = True
                    break
                try:
                    base_name = os.path.basename(fpath)
                    stem = os.path.splitext(base_name)[0]
                    w_pt, h_pt = self.doc_manager.get_page_size(fpath, p_idx)
                    is_ref = len(self.layers) == 0
                    color = DEFAULT_COLORS[len(self.layers) % len(DEFAULT_COLORS)]
                    layer_name = f"{stem} [P.{p_idx + 1}]" if page_count > 1 else stem

                    ref_scale = self.canvas.get_ref_scale() if self.layers else 100.0
                    layer = LayerModel(
                        id="L_" + uuid.uuid4().hex[:8],
                        file_path=fpath,
                        base_name=base_name,
                        layer_name=layer_name,
                        page_num=p_idx,
                        page_count=page_count,
                        page_width_pt=w_pt,
                        page_height_pt=h_pt,
                        visible=True,
                        is_reference=is_ref,
                        color=color,
                        drawing_scale=ref_scale,
                    )
                    self.progress_card.update_progress(
                        step_idx,
                        total_items,
                        detail=f"Render & OSNAP index: {layer.layer_name}",
                    )
                    self.set_status(f"Loading & indexing vectors ({step_idx + 1}/{total_items}): {layer.layer_name}...")
                    QApplication.processEvents()
                    if self.progress_card.is_cancelled:
                        cancelled = True
                        break

                    self.layers.append(layer)
                    self.active_layer_id = layer.id
                    self.canvas.rebuild_layer_image(layer)
                    added += 1
                    self.progress_card.update_progress(
                        step_idx + 1,
                        total_items,
                        detail=f"Loaded: {layer.layer_name}",
                    )
                    QApplication.processEvents()
                except Exception as exc:
                    QMessageBox.warning(self, "Error Opening PDF", f"Could not open:\n{fpath}\n\n{exc}")
        finally:
            elapsed = self.progress_card.finish()

        if added > 0:
            self.canvas.active_layer_id = self.active_layer_id
            self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())
            if was_empty:
                self.canvas.fit_to_sheet()
            else:
                self.canvas.update()
            self._mark_modified(True)
            self._sync_tab_header(self._active_tab_idx)
            cancel_note = " (cancelled remaining)" if cancelled else ""
            self.set_status(
                f"Loaded {added} layer(s) in {elapsed:.1f}s{cancel_note}. Total: {len(self.layers)} layer(s). Vector OSNAP ready."
            )
        elif cancelled:
            self.set_status("PDF import cancelled.")

    # --- Layer panel actions ---

    def _find_layer(self, layer_id: str) -> Optional[LayerModel]:
        return next((l for l in self.layers if l.id == layer_id), None)

    def _sync_flip_buttons(self) -> None:
        active = self.canvas.get_active_layer()
        self.btn_flip_h.setChecked(bool(active and active.flip_h))
        self.btn_flip_v.setChecked(bool(active and active.flip_v))

    def _on_layer_selected(self, layer_id: str) -> None:
        self.active_layer_id = layer_id
        self.canvas.active_layer_id = layer_id
        self.layer_panel.sync_values(self.layers, self.active_layer_id)
        self._sync_flip_buttons()
        self.canvas.update()

    def rotate_active_layer_90(self, delta_deg: float) -> None:
        layer = self.canvas.get_active_layer()
        if layer is None:
            return
        if layer.locked:
            self.set_status(f"Layer '{layer.layer_name}' is LOCKED. Unlock to rotate.")
            return
        ref_scale = self.canvas.get_ref_scale()
        old_snap = layer.transform_snapshot()
        # Keep visual center fixed while rotating ±90° so drawing stays right in place!
        cx, cy = layer.local_to_sheet(layer.page_width_pt * 0.5, layer.page_height_pt * 0.5, ref_scale)
        new_rot = (layer.rotation_deg + delta_deg) % 360.0
        if new_rot > 180.0:
            new_rot -= 360.0
        layer.rotation_deg = round(new_rot, 2)
        nx, ny = layer.local_to_sheet(layer.page_width_pt * 0.5, layer.page_height_pt * 0.5, ref_scale)
        layer.dx_mm = round(layer.dx_mm + (cx - nx) * MM_PER_PT, 2)
        layer.dy_mm = round(layer.dy_mm + (cy - ny) * MM_PER_PT, 2)
        self._on_canvas_layer_transformed(layer.id, old_snap)
        self.canvas.update()
        direction = "Clockwise" if delta_deg > 0 else "Counter-Clockwise"
        self.set_status(f"Rotated '{layer.layer_name}' 90° {direction} (∠ = {layer.rotation_deg:.1f}°).")

    def toggle_active_layer_flip_h(self) -> None:
        layer = self.canvas.get_active_layer()
        if layer is None:
            self._sync_flip_buttons()
            return
        if layer.locked:
            self._sync_flip_buttons()
            self.set_status(f"Layer '{layer.layer_name}' is LOCKED. Unlock to flip.")
            return
        old_snap = layer.transform_snapshot()
        layer.flip_h = not layer.flip_h
        self._on_canvas_layer_transformed(layer.id, old_snap)
        self._sync_flip_buttons()
        self.canvas.update()
        self.set_status(f"Flipped '{layer.layer_name}' Horizontally ({'ON' if layer.flip_h else 'OFF'}).")

    def toggle_active_layer_flip_v(self) -> None:
        layer = self.canvas.get_active_layer()
        if layer is None:
            self._sync_flip_buttons()
            return
        if layer.locked:
            self._sync_flip_buttons()
            self.set_status(f"Layer '{layer.layer_name}' is LOCKED. Unlock to flip.")
            return
        old_snap = layer.transform_snapshot()
        layer.flip_v = not layer.flip_v
        self._on_canvas_layer_transformed(layer.id, old_snap)
        self._sync_flip_buttons()
        self.canvas.update()
        self.set_status(f"Flipped '{layer.layer_name}' Vertically ({'ON' if layer.flip_v else 'OFF'}).")

    def _layer_dim_counts(self) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for d in self.dimensions:
            owner = d.owner_layer_id()
            if owner is not None:
                counts[owner] = counts.get(owner, 0) + 1
        return counts

    def _on_layer_changed(self, layer_id: str, needs_recolor: bool) -> None:
        layer = self._find_layer(layer_id)
        if layer is None:
            return
        if needs_recolor or (layer.visible and layer.id not in self.canvas._layer_images):
            self.canvas.rebuild_layer_image(layer)
        self.canvas.sync_anchored_dimensions()
        sel_dim = self.canvas.get_selected_dim()
        if sel_dim is not None and not self.canvas.is_dim_visible(sel_dim):
            self.canvas._set_selected_dim(None)
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._mark_modified(True)

    def _on_layer_dim_visibility_changed(self, layer_id: str, visible: bool) -> None:
        layer = self._find_layer(layer_id)
        if layer is None:
            return
        layer.dim_visible = bool(visible)
        sel_dim = self.canvas.get_selected_dim()
        if sel_dim is not None and not self.canvas.is_dim_visible(sel_dim):
            self.canvas._set_selected_dim(None)
        self.canvas.update()
        self._mark_modified(True)
        state = "shown" if layer.dim_visible else "hidden"
        self.set_status(f"Child Dimensions layer for '{layer.layer_name}' {state}.")

    def _on_layer_dims_cleared(self, layer_id: str) -> None:
        layer = self._find_layer(layer_id)
        if layer is None:
            return
        removed = [d for d in self.dimensions if d.owner_layer_id() == layer_id]
        if not removed:
            return
        self._push_undo(("dim_batch_delete", [d.to_dict() for d in removed]))
        removed_ids = {d.id for d in removed}
        self.dimensions[:] = [d for d in self.dimensions if d.id not in removed_ids]
        if self.canvas.selected_dim_id in removed_ids:
            self.canvas._set_selected_dim(None)
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._mark_modified(True)
        self.set_status(f"Deleted {len(removed)} dimension(s) from '{layer.layer_name}'.")

    def _on_layer_removed(self, layer_id: str) -> None:
        layer = self._find_layer(layer_id)
        if layer is None:
            return
        was_ref = layer.is_reference
        self.layers[:] = [l for l in self.layers if l.id != layer_id]
        self.canvas.remove_layer_image(layer_id)
        for dim in self.dimensions:
            dim.detach_layer(layer_id)

        if was_ref and self.layers:
            self.layers[0].is_reference = True
        if self.active_layer_id == layer_id:
            self.active_layer_id = self.layers[-1].id if self.layers else None
            self.canvas.active_layer_id = self.active_layer_id

        self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._cleanup_unused_docs()
        self._mark_modified(bool(self.layers or self.dimensions or self.text_notes or self.current_project_path))
        self.set_status(f"Removed layer '{layer.layer_name}'.")

    def _on_layer_repick(self, layer_id: str) -> None:
        layer = self._find_layer(layer_id)
        if layer is None:
            return
        picked = pick_pdf_pages(
            self.doc_manager,
            layer.file_path,
            single_select=True,
            initial_page=layer.page_num,
            parent=self,
        )
        if picked:
            p_idx = picked[0]
            w_pt, h_pt = self.doc_manager.get_page_size(layer.file_path, p_idx)
            layer.page_num = p_idx
            layer.page_width_pt = w_pt
            layer.page_height_pt = h_pt
            stem = os.path.splitext(layer.base_name)[0]
            layer.layer_name = f"{stem} [P.{p_idx + 1}]"
            self.canvas._layer_images.pop(layer.id, None)
            self.canvas.rebuild_layer_image(layer)
            self.canvas.sync_anchored_dimensions()
            self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)

    def _on_layer_set_ref(self, layer_id: str) -> None:
        for l in self.layers:
            l.is_reference = (l.id == layer_id)
        self.canvas.sync_anchored_dimensions()
        self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.fit_to_sheet()
        self._mark_modified(True)
        ref = self.canvas.get_ref_layer()
        if ref:
            self.set_status(
                f"Reference sheet set to '{ref.layer_name}' "
                f"({ref.page_width_pt * MM_PER_PT:.0f}×{ref.page_height_pt * MM_PER_PT:.0f} mm, 1:{ref.drawing_scale:g})."
            )

    def _fit_single_layer_to_ref(self, layer: LayerModel, ref: LayerModel) -> None:
        """Align & scale-to-fit a single layer cleanly onto the Reference sheet."""
        if layer.id == ref.id:
            layer.dx_mm = 0.0
            layer.dy_mm = 0.0
            layer.rotation_deg = 0.0
            layer.flip_h = False
            layer.flip_v = False
            layer.manual_scale_pct = 100.0
            return

        ref_w, ref_h = ref.page_width_pt, ref.page_height_pt
        lw, lh = max(1.0, layer.page_width_pt), max(1.0, layer.page_height_pt)
        target_eff = min(ref_w / lw, ref_h / lh)

        # Back-calculate manual_scale_pct so effective_scale == target_eff cleanly
        base_ratio = max(1e-9, layer.drawing_scale / max(1e-9, ref.drawing_scale))
        layer.manual_scale_pct = round((target_eff / base_ratio) * 100.0, 4)
        layer.rotation_deg = 0.0
        layer.flip_h = False
        layer.flip_v = False
        # Center within Reference sheet (for identical aspect ratio sheets -> exact 0.00, 0.00!)
        layer.dx_mm = round(((ref_w - lw * target_eff) * 0.5) * MM_PER_PT, 2)
        layer.dy_mm = round(((ref_h - lh * target_eff) * 0.5) * MM_PER_PT, 2)

    def _on_layer_fit_sheet(self, layer_id: str) -> None:
        layer = self._find_layer(layer_id)
        ref = self.canvas.get_ref_layer()
        if layer is None or ref is None:
            return
        old_snap = layer.transform_snapshot()
        self._fit_single_layer_to_ref(layer, ref)
        self._on_canvas_layer_transformed(layer.id, old_snap)
        self.canvas.update()
        self.set_status(
            f"Scale-to-Fit '{layer.layer_name}' onto Reference sheet '{ref.layer_name}' "
            f"(dX={layer.dx_mm:.2f} mm, dY={layer.dy_mm:.2f} mm)."
        )

    def fit_all_checked_layers_to_ref(self) -> None:
        ref = self.canvas.get_ref_layer()
        if ref is None:
            return
        checked = [l for l in self.layers if l.visible]
        if not checked:
            QMessageBox.information(self, "Fit Checked Layers", "Please check at least 1 layer first.")
            return
        moved = 0
        skipped_locked = 0
        for layer in checked:
            if layer.locked:
                skipped_locked += 1
                continue
            self._fit_single_layer_to_ref(layer, ref)
            moved += 1
        self.canvas.sync_anchored_dimensions()
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.fit_to_sheet()
        if moved > 0:
            self._mark_modified(True)
        msg = f"Aligned & scaled {moved} checked layer(s) to fit Reference sheet '{ref.layer_name}'."
        if skipped_locked:
            msg += f" ({skipped_locked} locked layer(s) kept untouched.)"
        self.set_status(msg)

    def _on_layer_reordered(self, layer_id: str, delta: int) -> None:
        idx = next((i for i, l in enumerate(self.layers) if l.id == layer_id), -1)
        new_idx = idx + delta
        if idx < 0 or not (0 <= new_idx < len(self.layers)):
            return
        self.layers[idx], self.layers[new_idx] = self.layers[new_idx], self.layers[idx]
        self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._mark_modified(True)

    # --- Quick Text Handlers ---

    def _on_text_place_requested(self, sx: float, sy: float) -> None:
        tpl = self._last_note_template
        new_note = TextNoteItem(
            id="T_" + uuid.uuid4().hex[:8],
            x_pt=sx,
            y_pt=sy,
            text="",
            font_family=tpl.font_family,
            font_size=tpl.font_size,
            bold=tpl.bold,
            italic=tpl.italic,
            text_color=tpl.text_color,
            show_border=tpl.show_border,
            border_color=tpl.border_color,
            border_width=tpl.border_width,
            fill_background=tpl.fill_background,
            bg_color=tpl.bg_color,
            bg_opacity=tpl.bg_opacity,
        )
        dlg = QuickTextDialog(new_note, is_new=True, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            dlg.apply_to_note(new_note)
            # Save style as template for next Quick Text
            self._last_note_template = TextNoteItem.from_dict(new_note.to_dict())
            self.text_notes.append(new_note)
            self.canvas._set_selected_note(new_note.id)
            self._mark_modified(True)
            self.set_status(f"Added Quick Text note ({new_note.font_family} {new_note.font_size:.1f} pt).")

    def _on_text_edit_requested(self, note_id: str) -> None:
        note = next((n for n in self.text_notes if n.id == note_id), None)
        if note is None:
            return
        dlg = QuickTextDialog(note, is_new=False, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            dlg.apply_to_note(note)
            self._last_note_template = TextNoteItem.from_dict(note.to_dict())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status("Updated Quick Text note.")

    # --- Canvas callbacks & Undo/Redo ---

    def _push_undo(self, item: Tuple[Any, ...]) -> None:
        self._undo_stack.append(item)
        if len(self._undo_stack) > 80:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._update_undo_actions()

    def _update_undo_actions(self) -> None:
        self.act_undo.setEnabled(len(self._undo_stack) > 0)
        self.act_redo.setEnabled(len(self._redo_stack) > 0)

    def _on_canvas_layer_transformed(self, layer_id: str, old_snap: dict) -> None:
        layer = self._find_layer(layer_id)
        if layer is None:
            return
        new_snap = layer.transform_snapshot()
        self._push_undo(("transform", layer_id, old_snap, new_snap))
        self.canvas.sync_anchored_dimensions()
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self._mark_modified(True)

    def _on_canvas_layer_live_moved(self, layer_id: str) -> None:
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())

    def _on_layer_clip_committed(self, layer_id: str, old_snap: dict, new_snap: dict) -> None:
        self._push_undo(("clip", layer_id, old_snap, new_snap))
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._mark_modified(True)

    def _on_layer_reset_clip(self, layer_id: str) -> None:
        layer = self._find_layer(layer_id)
        if layer is None or not layer.has_clip():
            return
        if layer.locked:
            self.set_status(f"Layer '{layer.layer_name}' is LOCKED — unlock it in the sidebar before resetting XCLIP.")
            return
        old_snap = layer.clip_snapshot()
        layer.clip_polygon = []
        layer.clip_is_rect = False
        new_snap = layer.clip_snapshot()
        if self.canvas.selected_clip_layer_id == layer_id:
            self.canvas.selected_clip_layer_id = None
        self._push_undo(("clip", layer_id, old_snap, new_snap))
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._mark_modified(True)
        self.set_status(f"Reset XCLIP on '{layer.layer_name}' (restored full sheet).")

    def _on_dim_added(self, dim_dict: dict) -> None:
        self._push_undo(("dim_add", dim_dict))

    def _on_dim_edited(self, dim_id: str, before_dict: dict, after_dict: dict) -> None:
        self._push_undo(("dim_edit", dim_id, before_dict, after_dict))

    def _on_dim_deleted(self, dim_dict: dict) -> None:
        self._push_undo(("dim_delete", dim_dict))

    def _on_dimensions_changed(self) -> None:
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._mark_modified(True)

    def _on_dim_selection_changed(self, dim: Optional[DimensionItem]) -> None:
        if dim is None:
            return
        self._syncing_dim_ui = True
        try:
            if dim.scale_denom is None:
                self.cmb_dim_scale.setCurrentIndex(0)
            else:
                self.cmb_dim_scale.setCurrentText(_format_scale(dim.scale_denom))
            idx_u = self.cmb_dim_unit.findText(dim.unit)
            if idx_u >= 0:
                self.cmb_dim_unit.setCurrentIndex(idx_u)
            idx_t = self.cmb_dim_tick.findData(dim.tick_style)
            if idx_t >= 0:
                self.cmb_dim_tick.setCurrentIndex(idx_t)
            self.spn_dim_fs.setValue(dim.font_size)
            self.spn_dim_lw.setValue(dim.line_width)
            self.canvas.dim_color = dim.color
            self._update_dim_color_btn()
        finally:
            self._syncing_dim_ui = False

    def _on_delete_key_action(self) -> None:
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QAbstractSpinBox, QComboBox, QPlainTextEdit)):
            return
        if self.canvas.selected_dim_id:
            self.canvas.delete_selected_dimension()
        elif self.canvas.selected_note_id:
            self.canvas.delete_selected_note()
        elif self.canvas.selected_clip_layer_id:
            self.canvas.delete_selected_clip()

    def _replace_dim_from_dict(self, dim_id: str, state_dict: dict) -> None:
        restored = DimensionItem.from_dict(state_dict)
        for i, d in enumerate(self.dimensions):
            if d.id == dim_id:
                self.dimensions[i] = restored
                return
        self.dimensions.append(restored)

    def undo(self) -> None:
        if not self._undo_stack:
            return
        item = self._undo_stack.pop()
        kind = item[0]
        if kind == "transform":
            _, layer_id, old_snap, _new_snap = item
            layer = self._find_layer(layer_id)
            if layer is not None:
                layer.restore_transform(old_snap)
                self.canvas.sync_anchored_dimensions()
                self._redo_stack.append(item)
                self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
                self._sync_flip_buttons()
                self.canvas.update()
                self._mark_modified(True)
                self.set_status(f"Undid transform on '{layer.layer_name}'.")
        elif kind == "clip":
            _, layer_id, old_snap, _new_snap = item
            layer = self._find_layer(layer_id)
            if layer is not None:
                layer.restore_clip(old_snap)
                if not layer.has_clip() and self.canvas.selected_clip_layer_id == layer_id:
                    self.canvas.selected_clip_layer_id = None
                self._redo_stack.append(item)
                self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
                self.canvas.update()
                self._mark_modified(True)
                self.set_status(f"Undid XCLIP on '{layer.layer_name}'.")
        elif kind == "dim_add":
            _, dim_dict = item
            dim_id = dim_dict["id"]
            self.dimensions[:] = [d for d in self.dimensions if d.id != dim_id]
            if self.canvas.selected_dim_id == dim_id:
                self.canvas._set_selected_dim(None)
            self._redo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status("Undid add dimension.")
        elif kind == "dim_edit":
            _, dim_id, before_dict, _after_dict = item
            self._replace_dim_from_dict(dim_id, before_dict)
            self.canvas.sync_anchored_dimensions()
            self._redo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status("Undid dimension edit.")
        elif kind == "dim_delete":
            _, dim_dict = item
            restored = DimensionItem.from_dict(dim_dict)
            if not any(d.id == restored.id for d in self.dimensions):
                self.dimensions.append(restored)
            self.canvas.sync_anchored_dimensions()
            self._redo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status("Undid delete dimension.")
        elif kind == "dim_batch_delete":
            _, dim_dicts = item
            existing_ids = {d.id for d in self.dimensions}
            for dd in dim_dicts:
                if dd["id"] not in existing_ids:
                    self.dimensions.append(DimensionItem.from_dict(dd))
            self.canvas.sync_anchored_dimensions()
            self._redo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status(f"Restored {len(dim_dicts)} deleted dimension(s).")
        self._update_undo_actions()

    def redo(self) -> None:
        if not self._redo_stack:
            return
        item = self._redo_stack.pop()
        kind = item[0]
        if kind == "transform":
            _, layer_id, _old_snap, new_snap = item
            layer = self._find_layer(layer_id)
            if layer is not None:
                layer.restore_transform(new_snap)
                self.canvas.sync_anchored_dimensions()
                self._undo_stack.append(item)
                self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
                self._sync_flip_buttons()
                self.canvas.update()
                self._mark_modified(True)
                self.set_status(f"Redid transform on '{layer.layer_name}'.")
        elif kind == "clip":
            _, layer_id, _old_snap, new_snap = item
            layer = self._find_layer(layer_id)
            if layer is not None:
                layer.restore_clip(new_snap)
                if not layer.has_clip() and self.canvas.selected_clip_layer_id == layer_id:
                    self.canvas.selected_clip_layer_id = None
                self._undo_stack.append(item)
                self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
                self.canvas.update()
                self._mark_modified(True)
                self.set_status(f"Redid XCLIP on '{layer.layer_name}'.")
        elif kind == "dim_add":
            _, dim_dict = item
            restored = DimensionItem.from_dict(dim_dict)
            if not any(d.id == restored.id for d in self.dimensions):
                self.dimensions.append(restored)
            self.canvas.sync_anchored_dimensions()
            self._undo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status("Redid add dimension.")
        elif kind == "dim_edit":
            _, dim_id, _before_dict, after_dict = item
            self._replace_dim_from_dict(dim_id, after_dict)
            self.canvas.sync_anchored_dimensions()
            self._undo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status("Redid dimension edit.")
        elif kind == "dim_delete":
            _, dim_dict = item
            dim_id = dim_dict["id"]
            self.dimensions[:] = [d for d in self.dimensions if d.id != dim_id]
            if self.canvas.selected_dim_id == dim_id:
                self.canvas._set_selected_dim(None)
            self._undo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status("Redid delete dimension.")
        elif kind == "dim_batch_delete":
            _, dim_dicts = item
            drop_ids = {dd["id"] for dd in dim_dicts}
            self.dimensions[:] = [d for d in self.dimensions if d.id not in drop_ids]
            if self.canvas.selected_dim_id in drop_ids:
                self.canvas._set_selected_dim(None)
            self._undo_stack.append(item)
            self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
            self.canvas.update()
            self._mark_modified(True)
            self.set_status(f"Redid delete of {len(dim_dicts)} dimension(s).")
        self._update_undo_actions()

    def reset_active_layer_transform(self) -> None:
        layer = self.canvas.get_active_layer()
        if layer is None:
            return
        old_snap = layer.transform_snapshot()
        layer.dx_mm = 0.0
        layer.dy_mm = 0.0
        layer.rotation_deg = 0.0
        layer.flip_h = False
        layer.flip_v = False
        layer.manual_scale_pct = 100.0
        self._on_canvas_layer_transformed(layer.id, old_snap)
        self._sync_flip_buttons()
        self.canvas.update()
        self.set_status(f"Reset transform for '{layer.layer_name}'.")

    # --- Tool & Style Handlers ---

    def _activate_tool(self, tool_key: str) -> None:
        self.canvas.set_tool(tool_key)
        self.set_status(f"Active tool: {tool_key}")

    def _select_pan_action(self) -> None:
        act = self._tool_actions.get("pan")
        if act is not None:
            act.setChecked(True)

    def _on_export_mode_changed(self) -> None:
        is_raster = self.cmb_export_mode.currentData() == "raster_ocg"
        self.cmb_dpi.setEnabled(is_raster)
        if not self._syncing_tab_ui and self.layers:
            self._mark_modified(True)

    def _on_blend_changed(self) -> None:
        self.canvas.blend_mode = self.cmb_blend.currentData()
        self.canvas.update()
        if not self._syncing_tab_ui and self.layers:
            self._mark_modified(True)

    def _on_boost_changed(self, checked: bool) -> None:
        self.canvas.enhance_thin_lines = checked
        if not self.layers:
            return
        if not self._syncing_tab_ui:
            self.canvas.update_thin_lines_fast()
            self._mark_modified(True)
            self.set_status(f"Thin Lines enhancement {'ON' if checked else 'OFF'}.")

    def _set_preview_dpi(self, dpi: int) -> None:
        if self.canvas.preview_dpi == dpi:
            return
        self.canvas.preview_dpi = dpi
        self.doc_manager.clear_preview_cache()
        for tab in self._tabs:
            tab.layer_images.clear()
        if not self.layers:
            self.set_status(f"Canvas preview resolution set to {dpi} DPI.")
            return
        visible_layers = [l for l in self.layers if l.visible]
        if not visible_layers:
            self.set_status(f"Canvas preview resolution set to {dpi} DPI.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.progress_card.start(
            f"Rendering {dpi} DPI Preview",
            total=len(visible_layers),
            detail=f"Preparing {visible_layers[0].layer_name}...",
            cancellable=False,
        )
        QApplication.processEvents()
        elapsed = 0.0
        try:
            for idx, layer in enumerate(visible_layers):
                self.progress_card.update_progress(
                    idx, len(visible_layers), detail=f"Rendering {dpi} DPI: {layer.layer_name}"
                )
                self.set_status(f"Rendering {dpi} DPI preview ({idx + 1}/{len(visible_layers)}): {layer.layer_name}...")
                QApplication.processEvents()
                self.canvas.rebuild_layer_image(layer)
                self.progress_card.update_progress(
                    idx + 1, len(visible_layers), detail=f"Rendered: {layer.layer_name}"
                )
                QApplication.processEvents()
            self.canvas.update()
        finally:
            elapsed = self.progress_card.finish()
            QApplication.restoreOverrideCursor()
        self.set_status(f"Canvas preview resolution set to {dpi} DPI ({elapsed:.1f}s).")

    def _on_dim_scale_changed(self, text: str) -> None:
        if self._syncing_dim_ui:
            return
        t = text.strip().lower()
        if not t or t.startswith("auto"):
            scale_val: Optional[float] = None
        else:
            parsed = _parse_scale_text(text)
            if parsed is None or parsed <= 0:
                return
            scale_val = parsed

        self.canvas.dim_scale_denom = scale_val
        sel = self.canvas.get_selected_dim()
        if sel is not None:
            sel.scale_denom = scale_val
            self._mark_modified(True)
        self.canvas.update()

    def _on_dim_style_changed(self) -> None:
        if self._syncing_dim_ui:
            return
        self.canvas.dim_unit = self.cmb_dim_unit.currentText()
        self.canvas.dim_tick_style = self.cmb_dim_tick.currentData()
        self.canvas.dim_font_size = float(self.spn_dim_fs.value())
        self.canvas.dim_line_width = float(self.spn_dim_lw.value())
        sel = self.canvas.get_selected_dim()
        if sel is not None:
            sel.unit = self.canvas.dim_unit
            sel.tick_style = self.canvas.dim_tick_style
            sel.font_size = self.canvas.dim_font_size
            sel.line_width = self.canvas.dim_line_width
            self._mark_modified(True)
        self.canvas.update()

    def _update_dim_color_btn(self) -> None:
        if getattr(self, "_toolbar_mode", "compact") == "ribbon":
            pm = QPixmap(12, 12)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(QColor(self.canvas.dim_color))
            p.setPen(QPen(QColor(15, 23, 42, 70), 1.0))
            p.drawRoundedRect(1, 1, 10, 10, 2.5, 2.5)
            p.end()
            self.btn_dim_color.setIcon(QIcon(pm))
            self.btn_dim_color.setIconSize(QSize(12, 12))
            self.btn_dim_color.setText("Color")
            self.btn_dim_color.setFixedSize(76, 24)
            self.btn_dim_color.setStyleSheet(
                "QPushButton { background: #ffffff; color: #0f172a; border: 1px solid #cbd5e1; "
                "border-radius: 5px; padding: 0 6px; font-size: 12px; font-weight: 500; text-align: left; }"
                "QPushButton:hover { background: #f8fafc; border-color: #94a3b8; }"
            )
        else:
            self.btn_dim_color.setIcon(QIcon())
            self.btn_dim_color.setText("")
            self.btn_dim_color.setFixedSize(24, 24)
            self.btn_dim_color.setStyleSheet(
                f"QPushButton {{ background: {self.canvas.dim_color}; border: 1px solid #475569; border-radius: 5px; padding: 0; }}"
            )

    def _pick_dim_color(self) -> None:
        col = QColorDialog.getColor(QColor(self.canvas.dim_color), self, "Select Measurement Color")
        if col.isValid():
            self.canvas.dim_color = col.name()
            self._update_dim_color_btn()
            sel = self.canvas.get_selected_dim()
            if sel is not None:
                sel.color = col.name()
                self._mark_modified(True)
            self.canvas.update()

    def clear_annotations(self) -> None:
        if not self.dimensions and not self.text_notes:
            return
        if self.dimensions:
            self._push_undo(("dim_batch_delete", [d.to_dict() for d in self.dimensions]))
        self.dimensions.clear()
        self.text_notes.clear()
        self.canvas.selected_dim_id = None
        self.canvas.selected_note_id = None
        self.layer_panel.sync_values(self.layers, self.active_layer_id, self._layer_dim_counts())
        self.canvas.update()
        self._mark_modified(True)
        self.set_status("Cleared all measurements and text notes.")

    def apply_calibrated_scale(
        self,
        target: LayerModel,
        new_scale: float,
        *,
        update_ref: bool,
        pivot_local: Optional[Tuple[float, float]] = None,
        source_label: str = "Scale 2-Pt",
    ) -> bool:
        """Apply calibrated 1:N scale to either Reference or Active layer with full float64 precision & Undo."""
        ref = self.canvas.get_ref_layer()
        if ref is None or new_scale <= 0:
            return False

        is_ref_target = update_ref or (target.id == ref.id)
        layer_to_edit = ref if is_ref_target else target
        if layer_to_edit.locked:
            self.set_status(
                f"Layer '{layer_to_edit.layer_name}' is LOCKED — unlock it in the sidebar to change scale."
            )
            return False

        old_snap = layer_to_edit.transform_snapshot()
        if is_ref_target:
            ref.drawing_scale = float(new_scale)
            ref.manual_scale_pct = 100.0
            self._on_canvas_layer_transformed(ref.id, old_snap)
            self.canvas.update()
            self.set_status(
                f"{source_label}: Reference Scale calibrated to Exact 1:{ref.drawing_scale:.4f} "
                f"(all layers & dimensions synced 1:1)."
            )
            return True

        p1_sheet_before: Optional[Tuple[float, float]] = None
        if pivot_local is not None:
            p1_sheet_before = target.local_to_sheet(pivot_local[0], pivot_local[1], ref.drawing_scale)

        target.drawing_scale = float(new_scale)
        target.manual_scale_pct = 100.0

        if pivot_local is not None and p1_sheet_before is not None:
            p1_sheet_after = target.local_to_sheet(pivot_local[0], pivot_local[1], ref.drawing_scale)
            target.dx_mm += (p1_sheet_before[0] - p1_sheet_after[0]) * MM_PER_PT
            target.dy_mm += (p1_sheet_before[1] - p1_sheet_after[1]) * MM_PER_PT

        self._on_canvas_layer_transformed(target.id, old_snap)
        self.canvas.update()
        eff = target.effective_scale(ref.drawing_scale)
        self.set_status(
            f"{source_label}: '{target.layer_name}' calibrated to Exact 1:{target.drawing_scale:.4f} "
            f"({eff:.4f}× vs REF {_format_scale(ref.drawing_scale)} — 1:1 real-world match)."
        )
        return True

    def _on_calibration_picked(
        self, p1_sx: float, p1_sy: float, p2_sx: float, p2_sy: float
    ) -> None:
        ref = self.canvas.get_ref_layer()
        active = self.canvas.get_active_layer() or ref
        if ref is None or active is None:
            return

        dist_sheet_pt = math.hypot(p2_sx - p1_sx, p2_sy - p1_sy)
        if dist_sheet_pt <= 1e-6:
            return

        p1_loc = active.sheet_to_local(p1_sx, p1_sy, ref.drawing_scale)
        p2_loc = active.sheet_to_local(p2_sx, p2_sy, ref.drawing_scale)
        dist_local_pt = math.hypot(p2_loc[0] - p1_loc[0], p2_loc[1] - p1_loc[1])

        self.canvas.set_calib_preview((p1_sx, p1_sy), (p2_sx, p2_sy))
        try:
            dlg = CalibrateScaleDialog(
                measured_paper_mm=dist_local_pt * MM_PER_PT,
                ref_scale=ref.drawing_scale,
                active_layer_name=active.layer_name,
                is_active_ref=(active.id == ref.id),
                dist_sheet_pt=dist_sheet_pt,
                dist_local_pt=dist_local_pt,
                active_scale=active.drawing_scale,
                parent=self,
            )
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
        finally:
            self.canvas.set_calib_preview(None, None)

        if dlg.repick_requested:
            self.set_active_tool("calibrate_scale")
            self.set_status(
                f"Scale 2-Pt ('{active.layer_name}'): Re-pick Point 1 (Hold Shift for Ortho H/V · Esc to cancel)."
            )
            return

        if accepted and dlg.selected_scale is not None and dlg.selected_scale > 0:
            applied = self.apply_calibrated_scale(
                active,
                float(dlg.selected_scale),
                update_ref=bool(dlg.update_ref),
                pivot_local=p1_loc,
                source_label="Scale 2-Pt",
            )
            if applied:
                self.set_active_tool("pan")

    def run_auto_scale_by_grid(self) -> None:
        """Detect construction grid lines & bay dimensions on active/ref layer for 1-click Exact scale."""
        ref = self.canvas.get_ref_layer()
        target = self.canvas.get_active_layer() or ref
        if ref is None or target is None:
            return
        vidx = self.doc_manager.get_vector_index(target.file_path, target.page_num)
        from .grid_detector import GridDetectionResult

        result = vidx.grid_result if vidx.grid_result is not None else GridDetectionResult()
        self.canvas.set_grid_overlay(result if result.grids else None, target)
        dlg = GridAutoScaleDialog(
            result=result,
            layer_name=target.layer_name,
            is_target_ref=(target.id == ref.id),
            parent=self,
        )
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        self.canvas.set_grid_overlay(None, None)

        if accepted and dlg.selected_scale and dlg.selected_scale > 0:
            self.apply_calibrated_scale(
                target,
                float(dlg.selected_scale),
                update_ref=bool(dlg.update_ref or target.id == ref.id),
                pivot_local=None,
                source_label="Auto-Grid",
            )
        elif dlg.manual_calib_requested:
            self.set_active_tool("calibrate_scale")

    # --- Project Save / Load (.pdfovl) ---

    def save_project_dialog(self) -> bool:
        return self.save_project(force_dialog=False)

    def save_project(self, force_dialog: bool = False) -> bool:
        if not self.layers:
            QMessageBox.information(self, "Save Project", "Add at least 1 PDF layer first.")
            return False

        tab = self.active_tab
        path = self.current_project_path if (not force_dialog and self.current_project_path) else ""
        if not path:
            default_name = (
                self.current_project_path
                or (f"{tab.untitled_name.replace(' ', '_')}.pdfovl" if tab else "Overlay_Project.pdfovl")
            )
            path, _ = QFileDialog.getSaveFileName(
                self, "Save Overlay Project", default_name, "PDF Overlay Project (*.pdfovl);;JSON (*.json)"
            )
            if not path:
                return False
            if not path.lower().endswith((".pdfovl", ".json")):
                path += ".pdfovl"

        data: Dict[str, Any] = {
            "version": __version__,
            "blend_mode": self.cmb_blend.currentData(),
            "enhance_thin_lines": self.chk_boost.isChecked(),
            "export_mode": self.cmb_export_mode.currentData(),
            "export_dpi": self.cmb_dpi.currentData(),
            "export_dims": self.chk_export_dims.isChecked(),
            "layers": [l.to_dict() for l in self.layers],
            "dimensions": [d.to_dict() for d in self.dimensions],
            "text_notes": [n.to_dict() for n in self.text_notes],
        }
        try:
            abs_path = os.path.abspath(path)
            with open(abs_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            if tab is not None:
                tab.project_path = abs_path
                tab.is_modified = False
                self._sync_tab_header(self._active_tab_idx)
                self._update_window_title()
            self.set_status(
                f"Saved project '{os.path.basename(abs_path)}' ({len(self.layers)} layers, "
                f"{len(self.dimensions)} dims, {len(self.text_notes)} text notes)."
            )
            return True
        except Exception as exc:
            QMessageBox.critical(self, "Save Project Error", str(exc))
            return False

    def open_project_dialog(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open Overlay Project(s)", "", "PDF Overlay Project (*.pdfovl *.json)"
        )
        for path in paths:
            self.open_project_file(path)

    def open_project_file(self, path: str) -> bool:
        abs_path = os.path.abspath(path)
        norm_target = os.path.normcase(abs_path)

        # If this project is already open in a tab, switch straight to it
        for idx, existing in enumerate(self._tabs):
            if existing.project_path and os.path.normcase(os.path.abspath(existing.project_path)) == norm_target:
                self.tab_bar.setCurrentIndex(idx)
                self._update_window_title()
                self.set_status(f"Switched to already open project '{os.path.basename(abs_path)}'.")
                return True

        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            QMessageBox.critical(self, "Open Project Error", f"Could not read:\n{abs_path}\n\n{exc}")
            return False

        # Reuse active tab if it's completely blank & unsaved; otherwise open a new tab
        cur_tab = self.active_tab
        if cur_tab is None or not cur_tab.is_blank_untitled():
            cur_tab = self.create_new_tab(switch_to=True)

        try:
            self.layers.clear()
            self.dimensions.clear()
            self.text_notes.clear()
            self.canvas._layer_images.clear()
            self._undo_stack.clear()
            self._redo_stack.clear()
            self.canvas.selected_dim_id = None
            self.canvas.selected_note_id = None

            missing: List[str] = []
            raw_layers = data.get("layers", [])
            elapsed = 0.0
            if raw_layers:
                self.progress_card.start(
                    "Opening Project",
                    total=len(raw_layers),
                    detail=f"Loading {os.path.basename(abs_path)}...",
                    cancellable=False,
                )
                QApplication.processEvents()
            try:
                for idx_l, ld in enumerate(raw_layers):
                    layer = LayerModel.from_dict(ld)
                    if not os.path.exists(layer.file_path):
                        missing.append(layer.file_path)
                        if raw_layers:
                            self.progress_card.update_progress(
                                idx_l + 1, len(raw_layers), detail=f"Missing: {layer.layer_name}"
                            )
                        continue
                    if raw_layers:
                        self.progress_card.update_progress(
                            idx_l, len(raw_layers), detail=f"Restoring layer: {layer.layer_name}"
                        )
                        QApplication.processEvents()
                    self.layers.append(layer)
                    if layer.visible:
                        self.canvas.rebuild_layer_image(layer)
                    if raw_layers:
                        self.progress_card.update_progress(
                            idx_l + 1, len(raw_layers), detail=f"Restored: {layer.layer_name}"
                        )
                        QApplication.processEvents()
            finally:
                if raw_layers:
                    elapsed = self.progress_card.finish()

            for dd in data.get("dimensions", []):
                self.dimensions.append(DimensionItem.from_dict(dd))

            for nd in data.get("text_notes", []):
                self.text_notes.append(TextNoteItem.from_dict(nd))

            if self.layers:
                if not any(l.is_reference for l in self.layers):
                    self.layers[0].is_reference = True
                self.active_layer_id = self.layers[-1].id
                self.canvas.active_layer_id = self.active_layer_id
            else:
                self.active_layer_id = None
                self.canvas.active_layer_id = None

            self._syncing_tab_ui = True
            try:
                blend = data.get("blend_mode", "multiply")
                idx_b = self.cmb_blend.findData(blend)
                if idx_b >= 0:
                    self.cmb_blend.setCurrentIndex(idx_b)
                self.canvas.blend_mode = str(self.cmb_blend.currentData())

                exp_mode = data.get("export_mode", "raster_ocg")
                idx_m = self.cmb_export_mode.findData(exp_mode)
                if idx_m >= 0:
                    self.cmb_export_mode.setCurrentIndex(idx_m)
                self.cmb_dpi.setEnabled(self.cmb_export_mode.currentData() == "raster_ocg")

                exp_dpi = data.get("export_dpi", 300)
                idx_d = self.cmb_dpi.findData(exp_dpi)
                if idx_d >= 0:
                    self.cmb_dpi.setCurrentIndex(idx_d)

                boost = bool(data.get("enhance_thin_lines", True))
                self.chk_boost.setChecked(boost)
                self.canvas.enhance_thin_lines = boost

                exp_dims = bool(data.get("export_dims", True))
                self.chk_export_dims.setChecked(exp_dims)
            finally:
                self._syncing_tab_ui = False

            # Apply loaded Thin Lines setting to rendered images
            if self.layers:
                self.canvas.update_thin_lines_fast()

            self.canvas.sync_anchored_dimensions()
            self.layer_panel.rebuild(self.layers, self.active_layer_id, self._layer_dim_counts())
            self._sync_flip_buttons()
            self._update_undo_actions()
            self.canvas.fit_to_sheet()

            cur_tab.project_path = abs_path
            cur_tab.is_modified = False
            self._save_ui_to_active_tab()
            self._sync_tab_header(self._active_tab_idx)
            self._update_window_title()

            if missing:
                QMessageBox.warning(
                    self, "Missing PDF Files", "Some source PDFs were not found:\n" + "\n".join(missing)
                )
            self.set_status(
                f"Opened '{os.path.basename(abs_path)}' in {elapsed:.1f}s ({len(self.layers)} layers, "
                f"{len(self.dimensions)} dims, {len(self.text_notes)} notes)."
            )
            return True
        except Exception as exc:
            QMessageBox.critical(self, "Open Project Error", str(exc))
            return False

    def clear_all(self) -> None:
        self.layers.clear()
        self.dimensions.clear()
        self.text_notes.clear()
        self.active_layer_id = None
        self.canvas.active_layer_id = None
        self.canvas.selected_dim_id = None
        self.canvas.selected_note_id = None
        self.canvas.selected_clip_layer_id = None
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._update_undo_actions()
        self.canvas.rebuild_all_layer_images()
        self.layer_panel.rebuild(self.layers, self.active_layer_id)
        self._sync_flip_buttons()
        self._cleanup_unused_docs()
        tab = self.active_tab
        if tab is not None:
            tab.is_modified = bool(tab.project_path)
            self._sync_tab_header(self._active_tab_idx)
            self._update_window_title()
        self.set_status("Cleared all layers, measurements, and text notes in the current tab.")

    # --- Export Layered PDF ---

    def export_pdf_dialog(self) -> None:
        if self._batch_worker is not None and self._batch_worker.isRunning():
            QMessageBox.information(
                self,
                "Batch Overlay Running",
                "A Batch Overlay job is currently running in the background.\n"
                "Please wait for it to finish or cancel it before exporting.",
            )
            return
        if self._export_worker is not None and self._export_worker.isRunning():
            QMessageBox.information(self, "Export PDF", "A PDF export is already in progress.")
            return
        if not self.layers:
            QMessageBox.information(self, "Export PDF", "Please add at least 1 PDF file first.")
            return
        if not any(l.visible for l in self.layers):
            QMessageBox.warning(self, "Export PDF", "Please check at least 1 visible layer to export.")
            return

        opt_dlg = ExportOptionsDialog(
            layers=self.layers,
            dim_count=len(self.dimensions),
            note_count=len(self.text_notes),
            export_mode=self.cmb_export_mode.currentData(),
            dpi=int(self.cmb_dpi.currentData()),
            blend_mode=self.cmb_blend.currentData(),
            enhance_thin_lines=self.chk_boost.isChecked(),
            export_dims=self.chk_export_dims.isChecked(),
            parent=self,
        )
        if opt_dlg.exec() != QDialog.DialogCode.Accepted:
            return

        export_mode, dpi, blend_mode, boost, export_dims = opt_dlg.get_settings()

        idx_m = self.cmb_export_mode.findData(export_mode)
        if idx_m >= 0:
            self.cmb_export_mode.setCurrentIndex(idx_m)
        idx_d = self.cmb_dpi.findData(dpi)
        if idx_d >= 0:
            self.cmb_dpi.setCurrentIndex(idx_d)
        idx_b = self.cmb_blend.findData(blend_mode)
        if idx_b >= 0:
            self.cmb_blend.setCurrentIndex(idx_b)
        self.chk_boost.setChecked(boost)
        self.chk_export_dims.setChecked(export_dims)

        suffix = "RasterLayers" if export_mode == "raster_ocg" else "VectorLayers"
        if self.current_project_path:
            proj_dir = os.path.dirname(self.current_project_path)
            proj_stem = os.path.splitext(os.path.basename(self.current_project_path))[0]
            default_name = os.path.join(proj_dir, f"{proj_stem}_{suffix}.pdf")
        else:
            default_name = f"Overlay_{suffix}.pdf"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Save Layered Overlay PDF", default_name, "PDF Files (*.pdf)"
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".pdf"):
            out_path += ".pdf"

        self.canvas.sync_anchored_dimensions()
        layers_copy = [LayerModel.from_dict(l.to_dict()) for l in self.layers]
        dims_copy = [DimensionItem.from_dict(d.to_dict()) for d in self.dimensions]
        notes_copy = [TextNoteItem.from_dict(n.to_dict()) for n in self.text_notes]
        mode_lbl = self.cmb_export_mode.currentText()
        exported_dim_count = len(dims_copy) if export_dims else 0
        exported_note_count = len(notes_copy) if export_dims else 0

        visible_count = sum(1 for l in layers_copy if l.visible)
        self.progress_card.start(
            "Exporting Layered PDF",
            total=max(1, visible_count) + 1,
            detail="Preparing PDF layers...",
            cancellable=True,
        )

        self.btn_export.setEnabled(False)
        self.btn_export_dxf.setEnabled(False)
        self.btn_batch_overlay.setEnabled(False)

        worker_doc_mgr = PDFDocumentManager()
        self._export_worker = ExportWorker(
            output_path=out_path,
            layers=layers_copy,
            dimensions=dims_copy,
            text_notes=notes_copy,
            doc_manager=worker_doc_mgr,
            export_mode=export_mode,
            dpi=dpi,
            blend_mode=blend_mode,
            enhance_thin_lines=boost,
            include_hidden_layers=False,
            export_dimensions=export_dims,
        )
        self._export_worker.progress.connect(self._on_export_progress)
        self._export_worker.finished_ok.connect(
            lambda c, w, h, p: self._on_export_done(
                c, w, h, p, worker_doc_mgr, mode_lbl, exported_dim_count, exported_note_count
            )
        )
        self._export_worker.cancelled.connect(lambda: self._on_export_cancelled(worker_doc_mgr))
        self._export_worker.failed.connect(lambda err: self._on_export_failed(err, worker_doc_mgr))
        self._export_worker.start()

    def export_dxf_dialog(self) -> None:
        if self._batch_worker is not None and self._batch_worker.isRunning():
            QMessageBox.information(
                self,
                "Export AutoCAD DXF",
                "A Batch Overlay job is currently running in the background.\n"
                "Please wait for it to finish or cancel it before exporting.",
            )
            return
        if (self._export_worker is not None and self._export_worker.isRunning()) or (
            self._dxf_worker is not None and self._dxf_worker.isRunning()
        ):
            QMessageBox.information(self, "Export AutoCAD DXF", "An export is already in progress.")
            return
        if not self.layers:
            QMessageBox.information(self, "Export AutoCAD DXF", "Please add at least 1 PDF file first.")
            return
        if not any(l.visible for l in self.layers):
            QMessageBox.warning(self, "Export AutoCAD DXF", "Please check at least 1 visible layer to export.")
            return

        if self.current_project_path:
            proj_dir = os.path.dirname(self.current_project_path)
            proj_stem = os.path.splitext(os.path.basename(self.current_project_path))[0]
            default_name = os.path.join(proj_dir, f"{proj_stem}_Overlay_Blocks.dxf")
        else:
            default_name = "Overlay_Blocks_1to1.dxf"

        out_path, _ = QFileDialog.getSaveFileName(
            self, "Export AutoCAD DXF (1 Layer = 1 Block)", default_name, "AutoCAD DXF Files (*.dxf)"
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".dxf"):
            out_path += ".dxf"

        self.canvas.sync_anchored_dimensions()
        layers_copy = [LayerModel.from_dict(l.to_dict()) for l in self.layers]
        dims_copy = [DimensionItem.from_dict(d.to_dict()) for d in self.dimensions]
        notes_copy = [TextNoteItem.from_dict(n.to_dict()) for n in self.text_notes]
        export_dims = self.chk_export_dims.isChecked()

        visible_count = sum(1 for l in layers_copy if l.visible)
        self.progress_card.start(
            "Exporting AutoCAD DXF",
            total=max(1, visible_count) + (1 if export_dims else 0) + 1,
            detail="Building AutoCAD Blocks (1 Layer = 1 Block)...",
            cancellable=True,
        )

        self.btn_export.setEnabled(False)
        self.btn_export_dxf.setEnabled(False)
        self.btn_batch_overlay.setEnabled(False)

        worker_doc_mgr = PDFDocumentManager()
        self._dxf_worker = DxfExportWorker(
            output_path=out_path,
            layers=layers_copy,
            dimensions=dims_copy,
            text_notes=notes_copy,
            doc_manager=worker_doc_mgr,
            include_hidden_layers=False,
            export_dimensions=export_dims,
        )
        self._dxf_worker.progress.connect(self._on_export_progress)
        self._dxf_worker.finished_ok.connect(
            lambda summary, p: self._on_dxf_export_done(summary, p, worker_doc_mgr)
        )
        self._dxf_worker.cancelled.connect(lambda: self._on_dxf_export_cancelled(worker_doc_mgr))
        self._dxf_worker.failed.connect(lambda err: self._on_dxf_export_failed(err, worker_doc_mgr))
        self._dxf_worker.start()

    def _on_dxf_export_cancelled(self, worker_doc_mgr: PDFDocumentManager) -> None:
        worker_doc_mgr.close_all()
        elapsed = self.progress_card.finish()
        self.btn_export.setEnabled(True)
        self.btn_export_dxf.setEnabled(True)
        self.btn_batch_overlay.setEnabled(True)
        self._dxf_worker = None
        self.set_status(f"AutoCAD DXF export cancelled after {elapsed:.1f}s.")

    def _on_dxf_export_done(
        self, summary: dict, path: str, worker_doc_mgr: PDFDocumentManager
    ) -> None:
        worker_doc_mgr.close_all()
        elapsed = self.progress_card.finish()
        self.btn_export.setEnabled(True)
        self.btn_export_dxf.setEnabled(True)
        self.btn_batch_overlay.setEnabled(True)
        self._dxf_worker = None

        blocks = int(summary.get("blocks", 0))
        entities = int(summary.get("entities", 0))
        dims = int(summary.get("dims", 0))
        notes = int(summary.get("notes", 0))
        size_mb = os.path.getsize(path) / (1024 * 1024) if os.path.exists(path) else 0.0
        self.set_status(
            f"Exported AutoCAD DXF '{os.path.basename(path)}' in {elapsed:.1f}s "
            f"({blocks} Blocks, {entities:,} entities, {size_mb:.2f} MB)."
        )

        extra_bits = []
        if dims:
            extra_bits.append(f"{dims} dimension(s)")
        if notes:
            extra_bits.append(f"{notes} text note(s)")
        extra_str = (" + " + ", ".join(extra_bits)) if extra_bits else ""

        box = QMessageBox(self)
        box.setWindowTitle("AutoCAD DXF Export Successful")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            f"<b>Successfully exported 1:1 AutoCAD R2018 DXF!</b><br><br>"
            f"<b>File:</b> {path}<br>"
            f"<b>File Size:</b> {size_mb:.2f} MB &nbsp;•&nbsp; <b>Time:</b> {elapsed:.1f}s<br>"
            f"<b>AutoCAD Blocks:</b> {blocks} block(s) (1 PDF Layer = 1 Block + Override TrueColor){extra_str}<br>"
            f"<b>Vector & Text Entities:</b> {entities:,} (1:1 Millimeters)<br><br>"
            "Open directly in <b>AutoCAD / BricsCAD / ZWCAD / Revit</b> — each PDF layer is a clean "
            "named Block on its matching colored CAD Layer."
        )
        btn_open = box.addButton("Open DXF", QMessageBox.ButtonRole.AcceptRole)
        btn_folder = box.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        clicked = box.clickedButton()
        if clicked == btn_open:
            self._open_local_path(path)
        elif clicked == btn_folder:
            self._open_local_path(os.path.dirname(path))

    def _on_dxf_export_failed(self, err: str, worker_doc_mgr: PDFDocumentManager) -> None:
        worker_doc_mgr.close_all()
        self.progress_card.finish()
        self.btn_export.setEnabled(True)
        self.btn_export_dxf.setEnabled(True)
        self.btn_batch_overlay.setEnabled(True)
        self._dxf_worker = None
        self.set_status("AutoCAD DXF export failed.")
        QMessageBox.critical(self, "AutoCAD DXF Export Error", f"Failed to export AutoCAD DXF:\n\n{err}")

    def _on_progress_cancel_requested(self) -> None:
        if self._export_worker is not None and self._export_worker.isRunning():
            self._export_worker.request_cancel()
            self.set_status("Cancelling PDF export...")
        elif self._dxf_worker is not None and self._dxf_worker.isRunning():
            self._dxf_worker.request_cancel()
            self.set_status("Cancelling AutoCAD DXF export...")
        elif self._batch_worker is not None and self._batch_worker.isRunning():
            self._batch_worker.request_cancel()
            self.set_status("Cancelling Batch Overlay (stopping after active pairs)...")

    def _on_export_progress(self, cur: int, tot: int, msg: str) -> None:
        self.progress_card.update_progress(cur, max(1, tot), detail=msg)
        self.set_status(msg)

    def _on_export_cancelled(self, worker_doc_mgr: PDFDocumentManager) -> None:
        worker_doc_mgr.close_all()
        elapsed = self.progress_card.finish()
        self.btn_export.setEnabled(True)
        self.btn_export_dxf.setEnabled(True)
        self.btn_batch_overlay.setEnabled(True)
        self._export_worker = None
        self.set_status(f"PDF export cancelled after {elapsed:.1f}s.")

    def _on_export_done(
        self,
        count: int,
        w_mm: float,
        h_mm: float,
        path: str,
        worker_doc_mgr: PDFDocumentManager,
        mode_lbl: str = "",
        exported_dim_count: int = 0,
        exported_note_count: int = 0,
    ) -> None:
        worker_doc_mgr.close_all()
        elapsed = self.progress_card.finish()
        self.btn_export.setEnabled(True)
        self.btn_export_dxf.setEnabled(True)
        self.btn_batch_overlay.setEnabled(True)
        self._export_worker = None

        mode_lbl = mode_lbl or self.cmb_export_mode.currentText()
        size_mb = os.path.getsize(path) / (1024 * 1024)
        self.set_status(
            f"Exported '{os.path.basename(path)}' in {elapsed:.1f}s ({count} OCG layers, {w_mm:.0f}×{h_mm:.0f} mm, {size_mb:.2f} MB)."
        )

        extra_layers = []
        if exported_dim_count:
            extra_layers.append("1 Dimensions layer")
        if exported_note_count:
            extra_layers.append("1 Text Notes layer")
        extra_str = (" + " + " + ".join(extra_layers)) if extra_layers else ""

        box = QMessageBox(self)
        box.setWindowTitle("Export Successful")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            f"<b>Successfully exported layered PDF!</b><br><br>"
            f"<b>File:</b> {path}<br>"
            f"<b>File Size:</b> {size_mb:.2f} MB &nbsp;•&nbsp; <b>Time:</b> {elapsed:.1f}s<br>"
            f"<b>Sheet Size:</b> {w_mm:.1f} × {h_mm:.1f} mm<br>"
            f"<b>PDF Layers (OCG):</b> {count} drawing layer(s){extra_str}<br>"
            f"<b>Format:</b> {mode_lbl}<br><br>"
            "Open in <b>PDF-XChange Editor, Adobe Acrobat, Foxit, or Bluebeam</b> "
            "to toggle each PDF layer ON/OFF cleanly."
        )
        btn_open = box.addButton("Open PDF", QMessageBox.ButtonRole.AcceptRole)
        btn_folder = box.addButton("Open Folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        clicked = box.clickedButton()
        if clicked == btn_open:
            self._open_local_path(path)
        elif clicked == btn_folder:
            self._open_local_path(os.path.dirname(path))

    def _on_export_failed(self, err: str, worker_doc_mgr: PDFDocumentManager) -> None:
        worker_doc_mgr.close_all()
        self.progress_card.finish()
        self.btn_export.setEnabled(True)
        self.btn_export_dxf.setEnabled(True)
        self.btn_batch_overlay.setEnabled(True)
        self._export_worker = None
        self.set_status("Export failed.")
        QMessageBox.critical(self, "Export Error", f"Failed to export PDF:\n\n{err}")

    # --- Batch Overlay (Pairs) ---

    def _open_local_path(self, path: str) -> None:
        if not path or not os.path.exists(path):
            return
        if hasattr(os, "startfile"):
            os.startfile(path)
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def open_batch_overlay_dialog(self) -> None:
        if self._batch_worker is not None and self._batch_worker.isRunning():
            QMessageBox.information(
                self,
                "Batch Overlay Running",
                "A Batch Overlay job is already running in the background.\n"
                "Monitor progress in the Floating Progress Card or click Cancel to stop it.",
            )
            return
        if (self._export_worker is not None and self._export_worker.isRunning()) or (
            self._dxf_worker is not None and self._dxf_worker.isRunning()
        ):
            QMessageBox.information(
                self,
                "Export Running",
                "Please wait for the current export to finish before starting Batch Overlay.",
            )
            return

        dlg = BatchOverlayDialog(initial_config=self._last_batch_config, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        config, scan = dlg.get_config_and_scan()
        self._last_batch_config = config
        if not scan.pairs:
            return
        self._start_batch_overlay(config, scan)

    def _start_batch_overlay(self, config: BatchConfig, scan: BatchScanResult) -> None:
        total = len(scan.pairs)
        self.btn_batch_overlay.setEnabled(False)
        self.btn_export.setEnabled(False)
        self.progress_card.start(
            "Batch Overlay",
            total=max(1, total),
            detail=f"Starting multi-core workers ({total} pairs)...",
            cancellable=True,
        )
        self.set_status(f"Batch Overlay started: {total} pair(s) -> {config.output_dir}")

        self._batch_worker = BatchOverlayWorker(config=config, scan=scan, parent=self)
        self._batch_worker.progress.connect(self._on_batch_progress)
        self._batch_worker.finished_batch.connect(self._on_batch_done)
        self._batch_worker.start()

    def _on_batch_progress(self, done: int, total: int, detail: str) -> None:
        self.progress_card.update_progress(done, max(1, total), detail=detail)
        self.set_status(f"Batch Overlay ({done}/{total}): {detail}")

    def _on_batch_done(self, summary: Dict[str, Any]) -> None:
        self.progress_card.finish()
        self.btn_batch_overlay.setEnabled(True)
        self.btn_export.setEnabled(True)
        self._batch_worker = None

        total = int(summary.get("total", 0))
        ok_cnt = int(summary.get("ok", 0))
        skip_cnt = int(summary.get("skipped", 0))
        err_cnt = int(summary.get("errors", 0))
        warn_cnt = int(summary.get("warnings", 0))
        unm_cnt = int(summary.get("unmatched", 0))
        elapsed = float(summary.get("elapsed", 0.0))
        cancelled = bool(summary.get("cancelled", False))
        out_dir = str(summary.get("output_dir", ""))
        report_path = str(summary.get("report_path", ""))
        workers = int(summary.get("workers", 1))

        status_word = "Cancelled" if cancelled else "Complete"
        self.set_status(
            f"Batch Overlay {status_word} in {format_duration(elapsed)}: "
            f"{ok_cnt} created, {skip_cnt} skipped, {err_cnt} errors, {unm_cnt} unmatched."
        )

        title = "Batch Overlay Cancelled" if cancelled else "Batch Overlay Complete"
        headline = (
            "Batch Overlay was cancelled early."
            if cancelled
            else "Batch Overlay finished!"
        )
        warn_line = (
            f"<br><b>Page-Count Warnings:</b> {warn_cnt} (see report)"
            if warn_cnt
            else ""
        )
        report_line = (
            f"<br><b>Report:</b> {os.path.basename(report_path)}"
            if report_path and os.path.exists(report_path)
            else ""
        )

        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(
            QMessageBox.Icon.Warning
            if (cancelled or err_cnt > 0)
            else QMessageBox.Icon.Information
        )
        box.setText(
            f"<b>{headline}</b><br><br>"
            f"<b>Created:</b> {ok_cnt} / {total} pair(s)<br>"
            f"<b>Skipped (Existing):</b> {skip_cnt}<br>"
            f"<b>Unmatched (Skipped):</b> {unm_cnt}<br>"
            f"<b>Errors:</b> {err_cnt}"
            f"{warn_line}<br>"
            f"<b>Time:</b> {format_duration(elapsed)} ({workers} worker process(es))<br>"
            f"<b>Output Folder:</b> {out_dir}"
            f"{report_line}"
        )
        btn_folder = box.addButton("Open Output Folder", QMessageBox.ButtonRole.AcceptRole)
        btn_report = None
        if report_path and os.path.exists(report_path):
            btn_report = box.addButton("Open Report (.txt)", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
        box.exec()

        clicked = box.clickedButton()
        if clicked == btn_folder:
            self._open_local_path(out_dir)
        elif btn_report is not None and clicked == btn_report:
            self._open_local_path(report_path)

    # --- In-App Online Auto-Updater ---

    def _check_for_updates_manual(self) -> None:
        self._manual_update_check = True
        self.updater.check_async(manual=True)

    def _on_update_available(self, info: object) -> None:
        if not isinstance(info, ReleaseInfo):
            return
        self.btn_update.setText(f"Update v{info.version}")
        self.btn_update.setToolTip("New PDF Overlay Tool version available — click to update")
        self.btn_update.setVisible(True)
        if self._manual_update_check:
            self._manual_update_check = False
            self._open_update_dialog(info)

    def _on_up_to_date(self, cur_label: str) -> None:
        self._manual_update_check = False
        QMessageBox.information(
            self,
            "PDF Overlay Tool is Up to Date",
            f"You are running the latest version ({cur_label}).",
        )

    def _on_update_check_failed(self, err: str) -> None:
        self._manual_update_check = False
        QMessageBox.warning(
            self,
            "Update Check Failed",
            f"Could not check for updates right now:\n{err}",
        )

    def _open_update_dialog(self, info: object = None) -> None:
        release = info if isinstance(info, ReleaseInfo) else self.updater.latest_release
        if release is None:
            self._check_for_updates_manual()
            return
        dlg = UpdateDialog(
            release=release,
            updater=self.updater,
            on_apply_callback=self._apply_staged_update,
            parent=self,
        )
        dlg.exec()

    def _apply_staged_update(self, staged_exe_path: str) -> None:
        """Confirm unsaved tabs, verify write access, launch Windows EXE swapper, and quit cleanly."""
        exe = current_exe_path()
        if exe is not None and sys.platform == "win32" and not can_overwrite_exe(exe):
            QMessageBox.warning(
                self,
                "Folder Permission Required",
                f"Cannot overwrite '{exe.name}' directly in:\n{exe.parent}\n\n"
                "Please move PDFOverlayTool.exe to Desktop or Documents (writable folder), "
                f"or replace it manually using the verified update file:\n{staged_exe_path}",
            )
            return

        if self._batch_worker is not None and self._batch_worker.isRunning():
            self._batch_worker.request_cancel()
            self._batch_worker.wait(3000)
        if self._export_worker is not None and self._export_worker.isRunning():
            self._export_worker.request_cancel()
            self._export_worker.wait(3000)
        if self._dxf_worker is not None and self._dxf_worker.isRunning():
            self._dxf_worker.request_cancel()
            self._dxf_worker.wait(3000)
        for idx in range(len(self._tabs)):
            if not self._confirm_close_tab(idx):
                return
        self.doc_manager.close_all()
        if exe is not None and sys.platform == "win32":
            self._is_restarting_for_update = True
            self.updater.shutdown()
            launch_windows_self_update(exe, Path(staged_exe_path))
            QTimer.singleShot(50, self._quit_for_update)

    def _quit_for_update(self) -> None:
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # --- Help & About Dialogs ---

    def show_about_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("About PDF Architectural Drawing Overlay Tool")
        dlg.setModal(True)
        dlg.resize(420, 250)

        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(14)
        icon_lbl = QLabel()
        icon_path = resource_path(os.path.join("assets", "app_icon.png"))
        if os.path.exists(icon_path):
            pix = QPixmap(icon_path).scaled(
                64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            icon_lbl.setPixmap(pix)
        top.addWidget(icon_lbl)

        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        lbl_name = QLabel(f"<b>PDF Architectural Drawing Overlay Tool</b>")
        lbl_name.setStyleSheet("font-size: 14px; color: #0f172a;")
        lbl_ver = QLabel(f"Version {current_version_label()} (Windows Portable)")
        lbl_ver.setStyleSheet("font-size: 12px; color: #475569;")
        lbl_author = QLabel("<b>Author: Tu Thanh Nhan</b>")
        lbl_author.setStyleSheet("font-size: 13px; color: #1d4ed8; margin-top: 2px;")
        title_box.addWidget(lbl_name)
        title_box.addWidget(lbl_ver)
        title_box.addWidget(lbl_author)
        top.addLayout(title_box, 1)
        lay.addLayout(top)

        desc = QLabel(
            "Standalone architectural CAD/PDF overlay utility supporting multi-page thumbnail "
            "selection, per-layer recoloring, Multiply/Darken blending, vector & 4-corner OSNAP "
            "alignment, PDF-XChange-style measurements, Quick Text notes, and clean single-OCG "
            "layered PDF export (Raster & Vector)."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("font-size: 11.5px; color: #374151; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 6px; padding: 9px;")
        lay.addWidget(desc)

        footer = QHBoxLayout()
        btn_upd = QPushButton("Check for Updates")
        btn_upd.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_upd.clicked.connect(lambda: (dlg.accept(), self._check_for_updates_manual()))
        footer.addWidget(btn_upd)
        footer.addStretch()
        btn_ok = QPushButton("OK")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.clicked.connect(dlg.accept)
        footer.addWidget(btn_ok)
        lay.addLayout(footer)
        dlg.exec()

    def show_help_dialog(self) -> None:
        QMessageBox.information(
            self,
            "Workflow & Shortcuts Guide",
            "<h3>Architectural PDF Overlay Workflow</h3>"
            "<ol>"
            "<li><b>Add PDFs (Ctrl+O)</b> or drag &amp; drop 2+ architectural PDFs. Multi-page PDFs open a thumbnail picker.</li>"
            "<li><b>Set Reference &amp; Drawing Scales:</b> Click <b>Ref</b> on your base sheet (e.g. 1:100). "
            "Set each layer's scale (1:50, 1:100, 1:200...) to normalize sizes before aligning.</li>"
            "<li><b>Fast Align (Vector OSNAP):</b> Select the moving layer in the sidebar, then use:<br>"
            "• <b>1-Pt (1):</b> Snap source point → target point.<br>"
            "• <b>Axis X (X) / Axis Y (Y):</b> Snap vertical or horizontal grid line on moving layer → matching grid line on target.<br>"
            "• <b>2-Pt (2):</b> Snap 2 source points → 2 target points to match Position + Scale (+ optional Rotation).<br>"
            "• <b>Fine Nudge:</b> Arrow keys (0.5 mm), Ctrl+Arrows (0.1 mm), Shift+Arrows (5 mm), or <b>Alt+Drag</b>.</li>"
            "<li><b>Measurements &amp; Quick Text:</b> Use <b>Dim (D)</b>, <b>Perim (P)</b>, <b>Area (A)</b>, <b>Text (T)</b>, or <b>Calib (C)</b>.<br>"
            "• In <b>Select (V)</b> mode: click any measurement or text note to select, <b>drag to move</b>, "
            "<b>double-click text to edit</b>, drag square handles to edit vertices/offset, or press <b>Delete</b> to remove.</li>"
            "<li><b>Save Overlay PDF (Ctrl+E):</b> Strips all original CAD layers and creates "
            "<b>1 clean toggleable PDF Layer (OCG) per PDF</b> (+ Dimensions / Text Notes layers).</li>"
            "</ol>",
        )

    def closeEvent(self, event) -> None:
        self.updater.shutdown()
        if self._is_restarting_for_update:
            self.doc_manager.close_all()
            super().closeEvent(event)
            return

        running_batch = self._batch_worker is not None and self._batch_worker.isRunning()
        running_export = (self._export_worker is not None and self._export_worker.isRunning()) or (
            self._dxf_worker is not None and self._dxf_worker.isRunning()
        )
        if running_batch or running_export:
            reply = QMessageBox.question(
                self,
                "Background Job Running",
                "An export / Batch Overlay job is still running in the background.\n\n"
                "Cancel the job and exit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if running_batch and self._batch_worker is not None:
                self._batch_worker.request_cancel()
                self._batch_worker.wait(3000)
            if self._export_worker is not None and self._export_worker.isRunning():
                self._export_worker.request_cancel()
                self._export_worker.wait(3000)
            if self._dxf_worker is not None and self._dxf_worker.isRunning():
                self._dxf_worker.request_cancel()
                self._dxf_worker.wait(3000)

        for idx in range(len(self._tabs)):
            if not self._confirm_close_tab(idx):
                event.ignore()
                return
        self.doc_manager.close_all()
        super().closeEvent(event)
