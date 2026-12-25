"""
Automated Windows CI UI Layout Guard (pyside6-cad-ui-standards).

Prevents regressions on Windows 100%-150% DPI displays:
1. Zero raw QComboBox() / QMenu() widgets (100% unified FluentComboBox / FluentMenu).
2. Zero QComboBox double-right-margin QSS trap (padding-right + ::drop-down).
3. Zero clipped text on QComboBox, QSpinBox / QDoubleSpinBox, and text QPushButton
   (measured with REAL Windows Segoe UI / Segoe UI Semibold TrueType font metrics via PyMuPDF,
   completely immune to Qt6 offscreen's 12px/char dummy monospace font!).
4. Zero half-clipped bottom row inside FluentComboBox dropdown popups.
5. Unified Swiss CAD Precision QScrollBar styling in both global QSS and combo popups.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import List, Optional, Tuple

import pymupdf as fitz
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFontComboBox,
    QMenu,
    QPushButton,
    QSpinBox,
    QWidget,
)

from pdf_overlay.batch_dialog import BatchOverlayDialog
from pdf_overlay.layer_panel import LayerCardWidget
from pdf_overlay.main_window import (
    CalibrateScaleDialog,
    ExportOptionsDialog,
    MainWindow,
    QuickTextDialog,
)
from pdf_overlay.models import LayerModel, TextNoteItem
from pdf_overlay.ui_widgets import (
    FLUENT_COMBO_POPUP_QSS,
    FluentComboBox,
    FluentItemDelegate,
    FluentMenu,
)


_WIN_SEGOE_REG = Path("C:/Windows/Fonts/segoeui.ttf")
_WIN_SEGOE_SB = Path("C:/Windows/Fonts/seguisb.ttf")
_FITZ_REG: Optional[fitz.Font] = (
    fitz.Font(fontfile=str(_WIN_SEGOE_REG)) if _WIN_SEGOE_REG.is_file() else fitz.Font("helv")
)
_FITZ_SB: Optional[fitz.Font] = (
    fitz.Font(fontfile=str(_WIN_SEGOE_SB)) if _WIN_SEGOE_SB.is_file() else fitz.Font("hebo")
)


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _effective_font_px(widget: QWidget, default_px: float = 12.0) -> float:
    """Resolve widget's effective CSS pixel font size from its own QSS or default."""
    qss = widget.styleSheet() or ""
    m = re.search(r"font-size\s*:\s*(\d+(?:\.\d+)?)\s*px", qss)
    if m:
        return float(m.group(1))
    px = widget.font().pixelSize()
    if px > 0:
        return float(px)
    return default_px


def _measure_real_win_text_px(text: str, widget: QWidget, bold: bool = False) -> int:
    """
    Measure true rendered width (px) of single- or multi-line text using Windows Segoe UI TTF.
    Includes a 1.08x safety headroom factor for DirectWrite hinting & 125% Windows DPI scaling.
    """
    lines = [ln for ln in text.splitlines() if ln] or [text]
    px_size = _effective_font_px(widget, default_px=12.0)
    font = _FITZ_SB if bold else _FITZ_REG
    if font is not None:
        max_w = max(font.text_length(ln, fontsize=px_size) for ln in lines)
        return int(math.ceil(max_w * 1.08))
    fm = QFontMetrics(widget.font())
    return max(fm.horizontalAdvance(ln) for ln in lines)


def _audit_widget_tree(root: QWidget, label: str) -> List[str]:
    """Audit a live, laid-out QWidget tree and return a list of human-readable violations."""
    errors: List[str] = []

    # 1. All QComboBox (except QFontComboBox) must be FluentComboBox; all populated QMenu must be FluentMenu
    for cb in root.findChildren(QComboBox):
        if isinstance(cb, QFontComboBox):
            continue
        if not isinstance(cb, FluentComboBox):
            errors.append(
                f"[{label}] Raw QComboBox found (must be FluentComboBox): "
                f"objectName={cb.objectName()!r}, items={[cb.itemText(i) for i in range(cb.count())]}"
            )

    for menu in root.findChildren(QMenu):
        # Ignore Qt's internal anonymous toolbar-overflow / helper menus (no title)
        if not menu.title():
            continue
        if not isinstance(menu, FluentMenu):
            errors.append(
                f"[{label}] Raw QMenu found (must be FluentMenu): "
                f"title={menu.title()!r}, objectName={menu.objectName()!r}"
            )

    # 2. ComboBox anti-text-clipping check using real Windows Segoe UI metrics
    for cb in root.findChildren(QComboBox):
        if isinstance(cb, QFontComboBox):
            continue
        if not cb.isVisibleTo(root):
            continue
        # Overhead: 8px left pad + 4px right pad + 20px drop-down chevron = 32px
        min_overhead = 32
        w = cb.width()
        texts = [cb.itemText(i) for i in range(cb.count())]
        if cb.currentText() and cb.currentText() not in texts:
            texts.append(cb.currentText())
        for txt in texts:
            if not txt:
                continue
            txt_px = _measure_real_win_text_px(txt, cb, bold=False)
            needed = txt_px + min_overhead
            if w < needed:
                errors.append(
                    f"[{label}] QComboBox clipped: item={txt!r} needs >= {needed}px "
                    f"(text={txt_px}px + {min_overhead}px), got width={w}px "
                    f"(objectName={cb.objectName()!r})"
                )

    # 3. SpinBox / DoubleSpinBox anti-text-clipping check
    from PySide6.QtWidgets import QAbstractSpinBox

    for spn in list(root.findChildren(QSpinBox)) + list(root.findChildren(QDoubleSpinBox)):
        if not spn.isVisibleTo(root):
            continue
        # Overhead: NoButtons spinboxes need ~8px padding; spinboxes with up/down arrows need ~26px
        no_btns = spn.buttonSymbols() == QAbstractSpinBox.ButtonSymbols.NoButtons
        min_overhead = 8 if no_btns else 26
        w = spn.width()
        samples = [spn.text()]
        if isinstance(spn, QDoubleSpinBox):
            hi = spn.maximum() if spn.maximum() <= 1000.0 else max(spn.value(), 99.9)
            samples.append(f"{spn.prefix()}{spn.textFromValue(hi)}{spn.suffix()}")
        else:
            hi = spn.maximum() if spn.maximum() <= 1000 else max(spn.value(), 100)
            samples.append(f"{spn.prefix()}{spn.textFromValue(hi)}{spn.suffix()}")
        for sample in dict.fromkeys(samples):
            if not sample:
                continue
            txt_px = _measure_real_win_text_px(sample, spn, bold=False)
            needed = txt_px + min_overhead
            if w < needed:
                errors.append(
                    f"[{label}] {type(spn).__name__} clipped: sample={sample!r} needs >= {needed}px "
                    f"(text={txt_px}px + {min_overhead}px), got width={w}px "
                    f"(objectName={spn.objectName()!r})"
                )

    # 4. Text QPushButton anti-clipping check (using Semibold weight for checked-state safety)
    for btn in root.findChildren(QPushButton):
        if not btn.isVisibleTo(root):
            continue
        raw_txt = btn.text().replace("&", "").strip()
        # Skip icon-only or 1-2 char symbol buttons (e.g., "×", "▲", "▼", "+", "−")
        if len(raw_txt) <= 2:
            continue
        txt_px = _measure_real_win_text_px(raw_txt, btn, bold=True)
        icon_w = (btn.iconSize().width() + 5) if not btn.icon().isNull() else 0
        needed = txt_px + icon_w + 10
        # Use max(actual rendered width, sizeHint width when layout is unconstrained)
        w = btn.width()
        if w < needed:
            errors.append(
                f"[{label}] QPushButton clipped: text={raw_txt!r} needs >= {needed}px "
                f"(bold_text={txt_px}px + icon={icon_w}px + 10px), "
                f"got width={w}px (objectName={btn.objectName()!r})"
            )

    return errors


def test_static_source_no_raw_qcombobox_or_qmenu() -> None:
    """Audit all package source files to ensure zero raw QComboBox() or QMenu() calls sneak back in."""
    pkg_dir = Path(__file__).resolve().parent.parent / "pdf_overlay"
    pattern = re.compile(r"\b(QComboBox|QMenu)\s*\(")
    offenders: List[Tuple[str, int, str]] = []
    for py_file in sorted(pkg_dir.glob("*.py")):
        if py_file.name == "ui_widgets.py":
            continue
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if pattern.search(line):
                offenders.append((py_file.name, lineno, stripped))
    assert not offenders, f"Raw QComboBox()/QMenu() found (use FluentComboBox/FluentMenu): {offenders}"


def test_qss_no_combobox_double_right_margin_and_unified_scrollbars() -> None:
    """Verify QComboBox padding-right stays compact and Swiss CAD Precision scrollbars exist everywhere."""
    app = _get_app()
    win = MainWindow()
    try:
        qss = win.styleSheet()
        m_cb = re.search(r"QComboBox\s*\{([^}]*)\}", qss)
        assert m_cb is not None, "Global QSS is missing QComboBox block"
        m_pad = re.search(r"padding\s*:\s*([^;]+);", m_cb.group(1))
        assert m_pad is not None, "QComboBox QSS is missing padding declaration"
        parts = [int(p.replace("px", "")) for p in m_pad.group(1).split()]
        pad_right = parts[1] if len(parts) >= 2 else parts[0]
        assert pad_right <= 8, (
            f"QComboBox padding-right={pad_right}px is too large! Qt adds padding-right ON TOP of "
            f"::drop-down width, causing text clipping. Keep padding-right <= 8px."
        )

        for scope_name, sheet in (
            ("MainWindow global QSS", qss),
            ("FLUENT_COMBO_POPUP_QSS", FLUENT_COMBO_POPUP_QSS),
        ):
            assert "QScrollBar:vertical" in sheet, f"Missing QScrollBar:vertical in {scope_name}"
            assert "QScrollBar::add-line:vertical" in sheet, f"Missing add-line zeroing in {scope_name}"
            assert "height: 0px" in sheet, f"ScrollBar arrows not hidden (height: 0px) in {scope_name}"
        assert "QScrollBar:horizontal" in qss, "Missing QScrollBar:horizontal in MainWindow global QSS"
    finally:
        for t in win._tabs:
            t.is_modified = False
        win.close()
        app.processEvents()


def test_live_widgets_all_unified_and_zero_text_clipping() -> None:
    """Instantiate MainWindow, LayerCardWidget, and all key dialogs to verify zero text clipping."""
    app = _get_app()
    win = MainWindow()
    all_errors: List[str] = []
    try:
        win.resize(1360, 820)
        win.show()
        app.processEvents()
        all_errors.extend(_audit_widget_tree(win, "MainWindow"))

        # LayerCardWidget with realistic calibrated scale (e.g., 1:80.99)
        sample_layer = LayerModel(
            id="L_TEST",
            file_path="sample_arch.pdf",
            base_name="sample_arch",
            layer_name="ARCH_PLAN_L01",
            page_num=0,
            page_count=1,
            page_width_pt=841.89,
            page_height_pt=595.28,
            is_reference=False,
            color="#e52521",
            drawing_scale=80.99,
        )
        card = LayerCardWidget(
            layer=sample_layer,
            ref_scale=100.0,
            is_active=True,
            index=1,
            total=2,
            dim_count=3,
            parent=win,
        )
        card.setFixedWidth(360)
        card.show()
        app.processEvents()
        all_errors.extend(_audit_widget_tree(card, "LayerCardWidget"))
        card.close()

        # CalibrateScaleDialog
        dlg_cal = CalibrateScaleDialog(
            measured_paper_mm=50.0,
            ref_scale=100.0,
            active_layer_name="ARCH_PLAN",
            is_active_ref=False,
            parent=win,
        )
        dlg_cal.adjustSize()
        dlg_cal.show()
        app.processEvents()
        all_errors.extend(_audit_widget_tree(dlg_cal, "CalibrateScaleDialog"))
        dlg_cal.close()

        # ExportOptionsDialog
        dlg_exp = ExportOptionsDialog(
            layers=[sample_layer],
            dim_count=2,
            note_count=1,
            export_mode="raster_ocg",
            dpi=300,
            blend_mode="multiply",
            enhance_thin_lines=True,
            export_dims=True,
            parent=win,
        )
        dlg_exp.adjustSize()
        dlg_exp.show()
        app.processEvents()
        all_errors.extend(_audit_widget_tree(dlg_exp, "ExportOptionsDialog"))
        dlg_exp.close()

        # BatchOverlayDialog
        dlg_batch = BatchOverlayDialog(parent=win)
        dlg_batch.show()
        app.processEvents()
        all_errors.extend(_audit_widget_tree(dlg_batch, "BatchOverlayDialog"))
        dlg_batch.close()

        # QuickTextDialog
        dlg_txt = QuickTextDialog(
            note=TextNoteItem(id="N1", x_pt=10.0, y_pt=10.0, text="Test Note"),
            is_new=True,
            parent=win,
        )
        dlg_txt.show()
        app.processEvents()
        all_errors.extend(_audit_widget_tree(dlg_txt, "QuickTextDialog"))
        dlg_txt.close()
    finally:
        for t in win._tabs:
            t.is_modified = False
        win.close()
        app.processEvents()

    assert not all_errors, "UI Layout Guard violations found:\n- " + "\n- ".join(all_errors)


def test_fluent_combobox_popup_height_never_clips_last_row() -> None:
    """Ensure FluentComboBox popup reserves ROW_HEIGHT + 2*spacing per row so bottom row is never clipped."""
    app = _get_app()
    win = MainWindow()
    try:
        win.resize(1360, 820)
        win.show()
        app.processEvents()

        cb = win.cmb_dim_scale
        assert isinstance(cb, FluentComboBox)
        assert cb.count() >= 10
        cb.showPopup()
        app.processEvents()

        popup = cb.view().window()
        vis_rows = min(cb.count(), cb.maxVisibleItems(), 10)
        row_pitch = FluentItemDelegate.ROW_HEIGHT + 2 * cb.view().spacing()
        min_expected_h = vis_rows * row_pitch + 12

        assert popup.height() >= min_expected_h, (
            f"FluentComboBox popup height {popup.height()}px is too short for {vis_rows} rows "
            f"(needs >= {min_expected_h}px with row_pitch={row_pitch}px) -> bottom row would clip!"
        )
        assert popup.width() >= cb.width()

        cb.hidePopup()
        app.processEvents()

        # Verify zero-flash smooth popup configuration (Qt legacy GDI roll/fade effects disabled)
        from PySide6.QtCore import Qt

        assert not app.isEffectEnabled(Qt.UIEffect.UI_AnimateCombo)
        assert not app.isEffectEnabled(Qt.UIEffect.UI_AnimateMenu)
        assert not app.isEffectEnabled(Qt.UIEffect.UI_FadeMenu)
        assert cb._fade_anim.propertyName() == b"windowOpacity"

        # Repeated open/close cycle stays stable
        cb.showPopup()
        app.processEvents()
        assert popup.height() >= min_expected_h
        cb.hidePopup()
        app.processEvents()

        # Verify FluentMenu also configures smooth fade-in
        menu = FluentMenu("TestMenu", win)
        menu.addAction("Item 1")
        assert menu._fade_anim.propertyName() == b"windowOpacity"
        menu.setVisible(True)
        app.processEvents()
        menu.setVisible(False)
        app.processEvents()
    finally:
        for t in win._tabs:
            t.is_modified = False
        win.close()
        app.processEvents()


def test_layer_panel_responsive_wrap_and_zero_border_clip() -> None:
    """Verify compact ~310px default sidebar, FlowLayout wrap down to 240px, zero right-border clipping, NoButtons inputs, and Opacity slider sync."""
    from PySide6.QtWidgets import QAbstractSpinBox

    app = _get_app()
    win = MainWindow()
    try:
        win.resize(1460, 860)
        win.show()
        app.processEvents()

        # Default startup sidebar width must be compact ~310px (not eating 1/3 of screen)
        left_w = win.main_splitter.sizes()[0]
        assert 295 <= left_w <= 325, f"Expected compact default sidebar width ~310px, got {left_w}px"

        l1 = LayerModel(
            id="L1",
            file_path="arch_ref.pdf",
            base_name="arch_ref",
            layer_name="Architectural details R1 [P.1]",
            page_num=0,
            page_count=4,
            page_width_pt=841.89,
            page_height_pt=595.28,
            is_reference=True,
            color="#e52521",
            drawing_scale=100.0,
        )
        l2 = LayerModel(
            id="L2",
            file_path="mep_overlay.pdf",
            base_name="mep_overlay",
            layer_name="MEP_HVAC_Level02_RevC",
            page_num=0,
            page_count=1,
            page_width_pt=841.89,
            page_height_pt=595.28,
            is_reference=False,
            color="#0066ff",
            drawing_scale=50.0,
            opacity=75,
        )
        panel = win.layer_panel
        panel.rebuild([l1, l2], active_layer_id="L1", dim_counts={"L2": 3})
        app.processEvents()

        card1 = panel._cards["L1"]
        card2 = panel._cards["L2"]

        # Verify X, Y, Angle, and Opacity spinboxes all have NoButtons (zero arrows)
        for spn in (card1.spn_dx, card1.spn_dy, card1.spn_rot, card1.spn_op):
            assert spn.buttonSymbols() == QAbstractSpinBox.ButtonSymbols.NoButtons

        # Verify 2-way sync between Opacity slider & numeric spinbox
        card2.sld_op.setValue(45)
        app.processEvents()
        assert card2.spn_op.value() == 45
        card2.spn_op.setValue(85)
        app.processEvents()
        assert card2.sld_op.value() == 85

        # Verify card fits cleanly inside viewport (zero 2px blue-border clipping) across wide -> narrow widths!
        heights = {}
        for target_w in (500, 400, 320, 240):
            win.main_splitter.setSizes([target_w, 1460 - target_w])
            app.processEvents()
            app.processEvents()
            vp_w = panel.scroll.viewport().width()
            assert card1.width() <= vp_w - 4, (
                f"At sidebar={target_w}px, card1.width()={card1.width()}px overflows viewport={vp_w}px (blue border cropped!)"
            )
            assert card2.width() <= vp_w - 4, (
                f"At sidebar={target_w}px, card2.width()={card2.width()}px overflows viewport={vp_w}px (blue border cropped!)"
            )
            heights[target_w] = card1.height()

        # Narrowing from wide (500px) -> narrow (240px) must wrap controls onto extra rows (height grows cleanly)
        assert heights[240] > heights[500], (
            f"Expected FlowLayout to wrap controls when narrowed to 240px (h@500={heights[500]}, h@240={heights[240]})"
        )
    finally:
        for t in win._tabs:
            t.is_modified = False
        win.close()
        app.processEvents()


def test_full_ribbon_and_compact_toolbar_mode_switch_no_clipping() -> None:
    """Verify toggling between Show Full Ribbon and Minimize to Panel Buttons keeps all 7 sections
    on a single top row with zero text clipping and full bidirectional widget sync."""
    from PySide6.QtWidgets import QFrame

    app = _get_app()
    win = MainWindow()
    try:
        win.resize(1460, 900)
        win.show()
        app.processEvents()

        # 1. Switch to Show Full Ribbon (without mutating persistent user QSettings)
        win.set_toolbar_mode("ribbon", persist=False)
        app.processEvents()
        app.processEvents()

        assert win._full_ribbon_scroll.isVisible()
        assert not win._tb_primary.isVisible()
        assert not win._tb_cad.isVisible()
        assert win.act_mode_ribbon.isChecked()
        assert not win.act_mode_compact.isChecked()

        # All 7 Ribbon sections must sit on ONE single horizontal top row (identical y)
        sections = [
            f for f in win._full_ribbon_scroll.findChildren(QFrame)
            if f.objectName() in ("RibbonSection", "RibbonSectionLast")
        ]
        assert len(sections) == 7, f"Expected 7 Ribbon sections, got {len(sections)}"
        y_coords = {s.pos().y() for s in sections}
        assert len(y_coords) == 1, f"Ribbon sections wrapped onto multiple rows: y={y_coords}"

        # Audit zero text clipping in Full Ribbon mode
        errs_ribbon = _audit_widget_tree(win, "MainWindow (Show Full Ribbon)")
        assert not errs_ribbon, "UI clipping in Show Full Ribbon mode:\n  - " + "\n  - ".join(errs_ribbon)

        # 2. Switch back to Minimize to Panel Buttons
        win.set_toolbar_mode("compact", persist=False)
        app.processEvents()
        app.processEvents()

        assert not win._full_ribbon_scroll.isVisible()
        assert win._tb_primary.isVisible()
        assert win._tb_cad.isVisible()
        assert win.act_mode_compact.isChecked()
        assert not win.act_mode_ribbon.isChecked()

        errs_compact = _audit_widget_tree(win, "MainWindow (Minimize to Panel Buttons)")
        assert not errs_compact, "UI clipping in Compact mode:\n  - " + "\n  - ".join(errs_compact)
    finally:
        for t in win._tabs:
            t.is_modified = False
        win.close()
        app.processEvents()


