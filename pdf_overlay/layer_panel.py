from __future__ import annotations

from typing import Dict, List, Optional

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QColorDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .models import LayerModel, MM_PER_PT, STANDARD_SCALES
from .ui_widgets import CenteredVectorButton, FlowLayout, FluentComboBox

_CAD_NUM_FIELD_QSS = (
    "#CadNumField { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 5px; }"
    "#CadNumField:hover { border-color: #94a3b8; }"
)
_NO_BTN_SPIN_QSS = (
    "QDoubleSpinBox, QSpinBox { border: none; background: transparent; padding: 0 2px 0 2px; "
    "height: 20px; font-size: 12px; color: #0f172a; }"
    "QDoubleSpinBox:focus, QSpinBox:focus { border: none; background: transparent; }"
    "QDoubleSpinBox:disabled, QSpinBox:disabled { color: #94a3b8; background: transparent; }"
)
_OPACITY_SLIDER_QSS = (
    "QSlider::groove:horizontal { height: 4px; background: #cbd5e1; border-radius: 2px; }"
    "QSlider::sub-page:horizontal { background: #2563eb; border-radius: 2px; }"
    "QSlider::handle:horizontal { background: #ffffff; border: 2px solid #2563eb; width: 10px; height: 10px; "
    "margin: -5px 0; border-radius: 7px; }"
    "QSlider::handle:horizontal:hover { background: #eff6ff; border-color: #1d4ed8; }"
)


def _parse_scale_text(text: str) -> Optional[float]:
    s = text.strip().replace(" ", "")
    if ":" in s:
        parts = s.split(":")
        if len(parts) == 2:
            try:
                num = float(parts[0])
                den = float(parts[1])
                if num > 0 and den > 0:
                    return den / num
            except ValueError:
                return None
    try:
        val = float(s)
        return val if val > 0 else None
    except ValueError:
        return None


def _format_scale(denom: float) -> str:
    if abs(denom - round(denom)) < 1e-3:
        return f"1:{int(round(denom))}"
    return f"1:{denom:.2f}"


class LayerCardWidget(QFrame):
    """Responsive PDF Layer card with full-width name, FlowLayout Scale/flags, no-arrow X/Y/∠ inputs, and Opacity slider + numeric box."""

    selected = Signal(str)
    changed = Signal(str, bool)  # (layer_id, needs_recolor)
    dim_visibility_changed = Signal(str, bool)  # (layer_id, dim_visible)
    clear_layer_dims_requested = Signal(str)  # (layer_id)
    remove_requested = Signal(str)
    repick_requested = Signal(str)
    set_ref_requested = Signal(str)
    fit_sheet_requested = Signal(str)
    reset_clip_requested = Signal(str)
    move_order_requested = Signal(str, int)  # (layer_id, delta -1 or +1)

    def __init__(
        self,
        layer: LayerModel,
        ref_scale: float,
        is_active: bool,
        index: int,
        total: int,
        dim_count: int = 0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.layer = layer
        self.ref_scale = ref_scale
        self._dim_count = int(dim_count)
        self._updating = False

        # Throttle rapid opacity slider drags so heavy keep-original-color sheets stay silky smooth
        self._op_emit_timer = QTimer(self)
        self._op_emit_timer.setSingleShot(True)
        self._op_emit_timer.setInterval(35)
        self._op_emit_timer.timeout.connect(self._flush_op_emit)

        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setObjectName("LayerCard")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self._apply_card_style(is_active, layer.is_reference)

        root = QVBoxLayout(self)
        root.setContentsMargins(7, 7, 7, 7)
        root.setSpacing(6)

        # --- Row 1: Visibility, Color, Full-Width Editable Layer Name, REF, Up/Down, Remove ---
        r1 = QHBoxLayout()
        r1.setSpacing(4)

        self.chk_vis = QCheckBox()
        self.chk_vis.setChecked(layer.visible)
        self.chk_vis.setToolTip("Show / Hide layer (also selects layer for 'Fit Checked' & PDF OCG visibility)")
        self.chk_vis.toggled.connect(self._on_vis_changed)
        r1.addWidget(self.chk_vis)

        self.btn_color = QPushButton()
        self.btn_color.setFixedSize(20, 20)
        self.btn_color.setToolTip("Choose recolor tint for this PDF layer")
        self._update_color_button()
        self.btn_color.clicked.connect(self._pick_color)
        r1.addWidget(self.btn_color)

        self.edit_name = QLineEdit(layer.layer_name)
        self.edit_name.setMinimumWidth(40)
        self.edit_name.setToolTip(
            f"PDF Layer (OCG) Name — exported to PDF Layers panel\nFile: {layer.file_path}\n"
            f"Sheet: {layer.page_width_pt * MM_PER_PT:.0f} × {layer.page_height_pt * MM_PER_PT:.0f} mm"
        )
        self.edit_name.setStyleSheet(
            "QLineEdit { font-size: 12px; font-weight: 600; color: #111827; border: 1px solid transparent; background: transparent; padding: 1px 3px; }"
            "QLineEdit:focus { border: 1px solid #3b82f6; background: #ffffff; color: #111827; border-radius: 4px; }"
        )
        self.edit_name.editingFinished.connect(self._on_name_edited)
        r1.addWidget(self.edit_name, 1)

        self.btn_ref = QPushButton("REF" if layer.is_reference else "Ref")
        self.btn_ref.setFixedHeight(21)
        self.btn_ref.setMinimumWidth(34)
        self.btn_ref.setToolTip("Set as Reference Sheet (defines output paper size & base drawing scale)")
        if layer.is_reference:
            self.btn_ref.setStyleSheet(
                "QPushButton { font-size: 10px; font-weight: 700; padding: 0 6px; background: #1d4ed8; color: white; border: none; border-radius: 4px; }"
            )
        else:
            self.btn_ref.setStyleSheet(
                "QPushButton { font-size: 10px; padding: 0 6px; background: #f3f4f6; color: #4b5563; border: 1px solid #cbd5e1; border-radius: 4px; }"
                "QPushButton:hover { background: #dbeafe; color: #1d4ed8; }"
            )
        self.btn_ref.clicked.connect(lambda: self.set_ref_requested.emit(self.layer.id))
        r1.addWidget(self.btn_ref)

        btn_up = CenteredVectorButton(
            kind="up",
            size=19,
            radius=4,
            bg="#dbe3ef",
            border="#b8c4d6",
            fg="#1e293b",
            hover_bg="#c4d1e5",
            hover_border="#94a3b8",
            hover_fg="#0f172a",
            stroke=1.55,
        )
        btn_up.setEnabled(index > 0)
        btn_up.setToolTip("Move layer up")
        btn_up.clicked.connect(lambda: self.move_order_requested.emit(self.layer.id, -1))
        r1.addWidget(btn_up)

        btn_dn = CenteredVectorButton(
            kind="down",
            size=19,
            radius=4,
            bg="#dbe3ef",
            border="#b8c4d6",
            fg="#1e293b",
            hover_bg="#c4d1e5",
            hover_border="#94a3b8",
            hover_fg="#0f172a",
            stroke=1.55,
        )
        btn_dn.setEnabled(index < total - 1)
        btn_dn.setToolTip("Move layer down")
        btn_dn.clicked.connect(lambda: self.move_order_requested.emit(self.layer.id, 1))
        r1.addWidget(btn_dn)

        btn_del = CenteredVectorButton(
            kind="close",
            size=19,
            radius=4,
            bg="#dbe3ef",
            border="#b8c4d6",
            fg="#1e293b",
            hover_bg="#fee2e2",
            hover_border="#f87171",
            hover_fg="#dc2626",
            pressed_bg="#fecaca",
            pressed_border="#ef4444",
            pressed_fg="#b91c1c",
            stroke=1.55,
        )
        btn_del.setToolTip("Remove layer")
        btn_del.clicked.connect(lambda: self.remove_requested.emit(self.layer.id))
        r1.addWidget(btn_del)
        root.addLayout(r1)

        # --- Row 2 (Responsive FlowLayout): Scale + Eff Badge, Orig/Lock toggles, Fit to Ref, Page Pick ---
        r2 = FlowLayout(h_spacing=5, v_spacing=5)

        scale_group = QWidget()
        scale_group.setStyleSheet("background: transparent;")
        scale_lay = QHBoxLayout(scale_group)
        scale_lay.setContentsMargins(0, 0, 0, 0)
        scale_lay.setSpacing(4)

        lbl_scale = QLabel("Scale")
        lbl_scale.setStyleSheet("font-size: 11px; font-weight: 500; color: #475569; background: transparent;")
        scale_lay.addWidget(lbl_scale)

        self.cmb_scale = FluentComboBox()
        self.cmb_scale.setEditable(True)
        self.cmb_scale.setFixedWidth(92)
        self.cmb_scale.setFixedHeight(23)
        self.cmb_scale.setToolTip(
            "Drawing scale of this PDF (e.g. 1:50, 1:100, 1:200).\n"
            "Automatically normalizes this layer to match the Reference layer's scale."
        )
        for s in STANDARD_SCALES:
            self.cmb_scale.addItem(_format_scale(s), s)
        self.cmb_scale.setCurrentText(_format_scale(layer.drawing_scale))
        self._update_scale_tooltip()
        self.cmb_scale.currentTextChanged.connect(self._on_scale_changed)
        scale_lay.addWidget(self.cmb_scale)

        self.lbl_eff = QLabel()
        self.lbl_eff.setStyleSheet(
            "font-size: 11px; font-weight: 600; color: #0369a1; background: #e0f2fe; padding: 2px 6px; border-radius: 4px;"
        )
        self._update_eff_label()
        scale_lay.addWidget(self.lbl_eff)
        r2.addWidget(scale_group)

        flags_group = QWidget()
        flags_group.setStyleSheet("background: transparent;")
        flags_lay = QHBoxLayout(flags_group)
        flags_lay.setContentsMargins(0, 0, 0, 0)
        flags_lay.setSpacing(4)

        self.btn_orig = QPushButton("Orig")
        self.btn_orig.setCheckable(True)
        self.btn_orig.setChecked(layer.keep_original_color)
        self.btn_orig.setFixedHeight(22)
        self.btn_orig.setMinimumWidth(38)
        self.btn_orig.setToolTip("Keep original PDF colors instead of recoloring")
        self.btn_orig.setStyleSheet(
            "QPushButton { font-size: 10px; padding: 0 6px; color: #1f2937; border: 1px solid #cbd5e1; border-radius: 4px; background: #ffffff; }"
            "QPushButton:hover { background: #f1f5f9; }"
            "QPushButton:checked { background: #fef3c7; border-color: #f59e0b; color: #92400e; font-weight: 600; }"
        )
        self.btn_orig.toggled.connect(self._on_orig_color_toggled)
        flags_lay.addWidget(self.btn_orig)

        self.btn_lock = QPushButton("Locked" if layer.locked else "Lock")
        self.btn_lock.setCheckable(True)
        self.btn_lock.setChecked(layer.locked)
        self.btn_lock.setFixedHeight(22)
        self.btn_lock.setMinimumWidth(48)
        self.btn_lock.setToolTip("Lock layer position, scale & rotation to prevent accidental moves")
        self.btn_lock.setStyleSheet(
            "QPushButton { font-size: 10px; padding: 0 6px; color: #475569; border: 1px solid #cbd5e1; border-radius: 4px; background: #ffffff; }"
            "QPushButton:hover { background: #f1f5f9; }"
            "QPushButton:checked { background: #fee2e2; border-color: #ef4444; color: #b91c1c; font-weight: 700; }"
        )
        self.btn_lock.toggled.connect(self._on_lock_toggled)
        flags_lay.addWidget(self.btn_lock)
        r2.addWidget(flags_group)

        self.btn_fit_card: Optional[QPushButton] = None
        if not layer.is_reference:
            self.btn_fit_card = QPushButton("Fit to Ref")
            self.btn_fit_card.setFixedHeight(22)
            self.btn_fit_card.setToolTip("One-click: Align & scale this sheet to match the Reference sheet boundaries (X=0, Y=0)")
            self.btn_fit_card.setStyleSheet(
                "QPushButton { font-size: 10px; font-weight: 600; padding: 0 7px; background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0; border-radius: 4px; }"
                "QPushButton:hover { background: #d1fae5; }"
                "QPushButton:disabled { background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0; }"
            )
            self.btn_fit_card.clicked.connect(lambda: self.fit_sheet_requested.emit(self.layer.id))
            r2.addWidget(self.btn_fit_card)

        if layer.page_count > 1:
            btn_pick = QPushButton(f"P.{layer.page_num + 1}/{layer.page_count}")
            btn_pick.setFixedHeight(22)
            btn_pick.setToolTip("Pick another page from this multi-page PDF")
            btn_pick.setStyleSheet(
                "QPushButton { font-size: 10.5px; padding: 0 6px; background: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; border-radius: 4px; }"
                "QPushButton:hover { background: #dbeafe; }"
            )
            btn_pick.clicked.connect(lambda: self.repick_requested.emit(self.layer.id))
            r2.addWidget(btn_pick)

        root.addLayout(r2)

        # --- Row 3 (Responsive FlowLayout): Simplified X, Y, ∠ (no arrows) + Opacity Slider & Numeric Input ---
        r3 = FlowLayout(h_spacing=5, v_spacing=5)

        def _make_num_pill(label_text: str, spin: QAbstractSpinBox, tooltip: str) -> QFrame:
            pill = QFrame()
            pill.setObjectName("CadNumField")
            pill.setFixedHeight(24)
            pill.setStyleSheet(_CAD_NUM_FIELD_QSS)
            pill.setToolTip(tooltip)
            lay = QHBoxLayout(pill)
            lay.setContentsMargins(5, 1, 3, 1)
            lay.setSpacing(3)
            lbl = QLabel(label_text)
            lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #64748b; background: transparent;")
            lay.addWidget(lbl)
            spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            spin.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            spin.setStyleSheet(_NO_BTN_SPIN_QSS)
            spin.setToolTip(tooltip)
            lay.addWidget(spin)
            return pill

        self.spn_dx = QDoubleSpinBox()
        self.spn_dx.setRange(-10000.0, 10000.0)
        self.spn_dx.setDecimals(2)
        self.spn_dx.setSingleStep(0.5)
        self.spn_dx.setValue(layer.dx_mm)
        self.spn_dx.setFixedWidth(48)
        self.spn_dx.valueChanged.connect(self._on_dx_changed)
        r3.addWidget(_make_num_pill("X", self.spn_dx, "Horizontal position X in mm (type value or scroll mouse wheel)"))

        self.spn_dy = QDoubleSpinBox()
        self.spn_dy.setRange(-10000.0, 10000.0)
        self.spn_dy.setDecimals(2)
        self.spn_dy.setSingleStep(0.5)
        self.spn_dy.setValue(layer.dy_mm)
        self.spn_dy.setFixedWidth(48)
        self.spn_dy.valueChanged.connect(self._on_dy_changed)
        r3.addWidget(_make_num_pill("Y", self.spn_dy, "Vertical position Y in mm (type value or scroll mouse wheel)"))

        self.spn_rot = QDoubleSpinBox()
        self.spn_rot.setRange(-360.0, 360.0)
        self.spn_rot.setDecimals(1)
        self.spn_rot.setSingleStep(90.0)
        self.spn_rot.setSuffix("°")
        self.spn_rot.setValue(layer.rotation_deg)
        self.spn_rot.setFixedWidth(50)
        self.spn_rot.valueChanged.connect(self._on_rot_changed)
        r3.addWidget(_make_num_pill("∠", self.spn_rot, "Rotation angle in degrees clockwise (type value or scroll wheel)"))

        # Opacity pill: slider + direct numeric % input (expands cleanly to fill row!)
        op_pill = QFrame()
        op_pill.setObjectName("OpacityPill")
        op_pill.setFixedHeight(24)
        op_pill.setMinimumWidth(132)
        op_pill.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        op_pill.setStyleSheet(
            "#OpacityPill { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 5px; }"
        )
        op_pill.setToolTip("Layer opacity (drag slider or type 10–100%)")
        op_lay = QHBoxLayout(op_pill)
        op_lay.setContentsMargins(6, 1, 4, 1)
        op_lay.setSpacing(5)

        lbl_op = QLabel("Op")
        lbl_op.setStyleSheet("font-size: 11px; font-weight: 600; color: #64748b; background: transparent;")
        op_lay.addWidget(lbl_op)

        self.sld_op = QSlider(Qt.Orientation.Horizontal)
        self.sld_op.setRange(10, 100)
        self.sld_op.setSingleStep(5)
        self.sld_op.setPageStep(10)
        self.sld_op.setValue(layer.opacity)
        self.sld_op.setMinimumWidth(46)
        self.sld_op.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sld_op.setStyleSheet(_OPACITY_SLIDER_QSS)
        self.sld_op.valueChanged.connect(self._on_op_slider_changed)
        self.sld_op.sliderReleased.connect(self._flush_op_emit)
        op_lay.addWidget(self.sld_op, 1)

        self.spn_op = QSpinBox()
        self.spn_op.setRange(10, 100)
        self.spn_op.setSingleStep(5)
        self.spn_op.setSuffix("%")
        self.spn_op.setValue(layer.opacity)
        self.spn_op.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spn_op.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.spn_op.setFixedWidth(44)
        self.spn_op.setFixedHeight(19)
        self.spn_op.setStyleSheet(
            "QSpinBox { border: 1px solid #cbd5e1; border-radius: 4px; background: #ffffff; "
            "padding: 0 3px 0 3px; font-size: 11px; font-weight: 500; color: #0f172a; }"
            "QSpinBox:focus { border: 1px solid #2563eb; }"
        )
        self.spn_op.valueChanged.connect(self._on_op_changed)
        op_lay.addWidget(self.spn_op)

        r3.addWidget(op_pill)
        root.addLayout(r3)

        # --- Row 3b (XCLIP Badge): Shown only when layer has an active non-destructive crop boundary ---
        self.clip_sub_wrap = QWidget()
        self.clip_sub_wrap.setStyleSheet("background: transparent;")
        clip_outer = QHBoxLayout(self.clip_sub_wrap)
        clip_outer.setContentsMargins(14, 1, 0, 0)
        clip_outer.setSpacing(0)

        self.clip_sub_frame = QFrame()
        self.clip_sub_frame.setObjectName("ClipSubLayer")
        self.clip_sub_frame.setStyleSheet(
            "#ClipSubLayer { background: #ecfeff; border: 1px solid #a5f3fc; "
            "border-left: 3px solid #0891b2; border-radius: 5px; }"
        )
        clip_row = QHBoxLayout(self.clip_sub_frame)
        clip_row.setContentsMargins(6, 2, 5, 2)
        clip_row.setSpacing(5)

        self.lbl_clip_sub = QLabel()
        self.lbl_clip_sub.setStyleSheet("font-size: 11px; font-weight: 600; color: #0e7490; background: transparent;")
        clip_row.addWidget(self.lbl_clip_sub, 1)

        self.btn_reset_clip = QPushButton("Reset Clip")
        self.btn_reset_clip.setFixedHeight(20)
        self.btn_reset_clip.setToolTip(
            "Remove XCLIP crop boundary and restore the full sheet for this layer (Undoable with Ctrl+Z)"
        )
        self.btn_reset_clip.setStyleSheet(
            "QPushButton { font-size: 10px; font-weight: 600; padding: 0 7px; "
            "background: #ffffff; color: #0e7490; border: 1px solid #67e8f9; border-radius: 4px; }"
            "QPushButton:hover { background: #fee2e2; color: #b91c1c; border-color: #f87171; }"
            "QPushButton:disabled { background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0; }"
        )
        self.btn_reset_clip.clicked.connect(lambda: self.reset_clip_requested.emit(self.layer.id))
        clip_row.addWidget(self.btn_reset_clip)

        clip_outer.addWidget(self.clip_sub_frame, 1)
        root.addWidget(self.clip_sub_wrap)

        # --- Row 4 (Child Sub-Layer): Dimensions attached to this PDF layer (shown only when dim_count > 0) ---
        self.dim_sub_wrap = QWidget()
        self.dim_sub_wrap.setStyleSheet("background: transparent;")
        sub_outer = QHBoxLayout(self.dim_sub_wrap)
        sub_outer.setContentsMargins(14, 2, 0, 0)
        sub_outer.setSpacing(0)

        self.dim_sub_frame = QFrame()
        self.dim_sub_frame.setObjectName("DimSubLayer")
        self.dim_sub_frame.setStyleSheet(
            "#DimSubLayer { background: #f8fafc; border: 1px solid #e2e8f0; "
            "border-left: 3px solid #ef4444; border-radius: 5px; }"
        )
        sub_row = QHBoxLayout(self.dim_sub_frame)
        sub_row.setContentsMargins(6, 3, 5, 3)
        sub_row.setSpacing(5)

        lbl_tree = QLabel("↳")
        lbl_tree.setStyleSheet("font-size: 12px; font-weight: 700; color: #64748b; background: transparent;")
        sub_row.addWidget(lbl_tree)

        self.chk_dim_vis = QCheckBox()
        self.chk_dim_vis.setChecked(layer.dim_visible)
        self.chk_dim_vis.setToolTip(
            "Show / Hide child Dimensions layer for this PDF (also hides automatically when parent PDF layer is hidden)"
        )
        self.chk_dim_vis.toggled.connect(self._on_dim_vis_changed)
        sub_row.addWidget(self.chk_dim_vis)

        self.lbl_dim_sub = QLabel()
        self.lbl_dim_sub.setStyleSheet("font-size: 11px; font-weight: 600; color: #334155; background: transparent;")
        sub_row.addWidget(self.lbl_dim_sub, 1)

        btn_clear_dims = CenteredVectorButton(
            kind="close",
            size=18,
            radius=4,
            bg="#e2e8f0",
            border="#cbd5e1",
            fg="#334155",
            hover_bg="#fee2e2",
            hover_border="#f87171",
            hover_fg="#dc2626",
            pressed_bg="#fecaca",
            pressed_border="#ef4444",
            pressed_fg="#b91c1c",
            stroke=1.45,
        )
        btn_clear_dims.setToolTip("Delete all dimensions attached to this PDF layer")
        btn_clear_dims.clicked.connect(lambda: self.clear_layer_dims_requested.emit(self.layer.id))
        sub_row.addWidget(btn_clear_dims)

        sub_outer.addWidget(self.dim_sub_frame, 1)
        root.addWidget(self.dim_sub_wrap)

        self._update_clip_badge()
        self._update_dim_sub_layer()
        self._apply_lock_state()

    def _update_clip_badge(self) -> None:
        clipped = self.layer.has_clip()
        self.clip_sub_wrap.setVisible(clipped)
        if not clipped:
            return
        if self.layer.clip_is_rect:
            self.lbl_clip_sub.setText("✂ XCLIP Active (Rect)")
        else:
            self.lbl_clip_sub.setText(f"✂ XCLIP Active ({len(self.layer.clip_polygon)} pts)")
        self.lbl_clip_sub.setToolTip(
            f"Non-destructive XCLIP active on '{self.layer.layer_name}'.\n"
            "Click its dashed cyan border in Select (V) mode to drag corner grips or press Del to clear."
        )

    def _update_dim_sub_layer(self) -> None:
        has_dims = self._dim_count > 0
        self.dim_sub_wrap.setVisible(has_dims)
        if not has_dims:
            return
        self.chk_dim_vis.setChecked(self.layer.dim_visible)
        self.chk_dim_vis.setEnabled(self.layer.visible)
        suffix = "" if self.layer.visible else " (Parent Hidden)"
        self.lbl_dim_sub.setText(f"Dim ({self._dim_count}){suffix}")
        self.lbl_dim_sub.setToolTip(
            f"Child Dimensions layer inside '{self.layer.layer_name}' ({self._dim_count} measurement(s)).\n"
            "Follows layer move/rotate/scale/flip and exports as a nested PDF sub-layer."
        )
        text_col = "#334155" if (self.layer.visible and self.layer.dim_visible) else "#94a3b8"
        self.lbl_dim_sub.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {text_col}; background: transparent;")

    def _apply_lock_state(self) -> None:
        unlocked = not self.layer.locked
        self.btn_lock.setText("Locked" if self.layer.locked else "Lock")
        self.cmb_scale.setEnabled(unlocked)
        self.spn_dx.setEnabled(unlocked)
        self.spn_dy.setEnabled(unlocked)
        self.spn_rot.setEnabled(unlocked)
        self.btn_reset_clip.setEnabled(unlocked)
        if self.btn_fit_card is not None:
            self.btn_fit_card.setEnabled(unlocked)

    def _apply_card_style(self, is_active: bool, is_ref: bool) -> None:
        if is_active:
            self.setStyleSheet(
                "#LayerCard { background: #eff6ff; border: 2px solid #2563eb; border-radius: 7px; }"
            )
        elif is_ref:
            self.setStyleSheet(
                "#LayerCard { background: #f8fafc; border: 1.5px solid #93c5fd; border-radius: 7px; }"
            )
        else:
            self.setStyleSheet(
                "#LayerCard { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 7px; }"
            )

    def _update_color_button(self) -> None:
        if self.layer.keep_original_color:
            self.btn_color.setStyleSheet(
                "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #ef4444, stop:0.5 #22c55e, stop:1 #3b82f6); "
                "border: 1px solid #9ca3af; border-radius: 4px; }"
            )
        else:
            self.btn_color.setStyleSheet(
                f"QPushButton {{ background: {self.layer.color}; border: 1px solid #6b7280; border-radius: 4px; }}"
            )

    def _update_scale_tooltip(self) -> None:
        base_tip = (
            "Drawing scale of this PDF (e.g. 1:50, 1:100, 1:200).\n"
            "Automatically normalizes this layer to match the Reference layer's scale."
        )
        if abs(self.layer.drawing_scale - round(self.layer.drawing_scale)) > 1e-4:
            self.cmb_scale.setToolTip(
                f"Exact calibrated scale: 1 : {self.layer.drawing_scale:.6f}\n{base_tip}"
            )
        else:
            self.cmb_scale.setToolTip(base_tip)

    def _update_eff_label(self) -> None:
        eff = self.layer.effective_scale(self.ref_scale)
        self.lbl_eff.setText(f"{eff:.3f}×")
        self.lbl_eff.setToolTip(
            f"Effective scale on Reference sheet (Ref is {_format_scale(self.ref_scale)}): {eff:.4f}×"
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.selected.emit(self.layer.id)
        super().mousePressEvent(event)

    def sync_from_model(
        self,
        ref_scale: float,
        is_active: bool,
        dim_count: Optional[int] = None,
    ) -> None:
        self._updating = True
        try:
            self.ref_scale = ref_scale
            if dim_count is not None:
                self._dim_count = int(dim_count)
            self._apply_card_style(is_active, self.layer.is_reference)
            self.chk_vis.setChecked(self.layer.visible)
            self.btn_lock.setChecked(self.layer.locked)
            self._apply_lock_state()
            self.btn_orig.setChecked(self.layer.keep_original_color)
            self._update_color_button()
            if self.edit_name.text() != self.layer.layer_name:
                self.edit_name.setText(self.layer.layer_name)
            formatted_scale = _format_scale(self.layer.drawing_scale)
            if self.cmb_scale.currentText() != formatted_scale:
                self.cmb_scale.setCurrentText(formatted_scale)
            self._update_scale_tooltip()
            if abs(self.spn_dx.value() - self.layer.dx_mm) > 1e-4:
                self.spn_dx.setValue(self.layer.dx_mm)
            if abs(self.spn_dy.value() - self.layer.dy_mm) > 1e-4:
                self.spn_dy.setValue(self.layer.dy_mm)
            if abs(self.spn_rot.value() - self.layer.rotation_deg) > 1e-4:
                self.spn_rot.setValue(self.layer.rotation_deg)
            if self.spn_op.value() != self.layer.opacity:
                self.spn_op.setValue(self.layer.opacity)
            if self.sld_op.value() != self.layer.opacity:
                self.sld_op.setValue(self.layer.opacity)
            self._update_eff_label()
            self._update_clip_badge()
            self._update_dim_sub_layer()
        finally:
            self._updating = False

    def _pick_color(self) -> None:
        self.selected.emit(self.layer.id)
        col = QColorDialog.getColor(QColor(self.layer.color), self, "Select Layer Color")
        if col.isValid():
            self.layer.color = col.name()
            self.layer.keep_original_color = False
            self._updating = True
            self.btn_orig.setChecked(False)
            self._updating = False
            self._update_color_button()
            self.changed.emit(self.layer.id, True)

    def _on_vis_changed(self, checked: bool) -> None:
        if self._updating:
            return
        self.layer.visible = checked
        self._update_dim_sub_layer()
        self.changed.emit(self.layer.id, False)

    def _on_dim_vis_changed(self, checked: bool) -> None:
        if self._updating:
            return
        self.layer.dim_visible = checked
        self._update_dim_sub_layer()
        self.dim_visibility_changed.emit(self.layer.id, checked)

    def _on_lock_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self.layer.locked = checked
        self._apply_lock_state()
        self.changed.emit(self.layer.id, False)

    def _on_orig_color_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self.layer.keep_original_color = checked
        self._update_color_button()
        self.changed.emit(self.layer.id, True)

    def _on_name_edited(self) -> None:
        if self._updating:
            return
        name = self.edit_name.text().strip()
        if name:
            self.layer.layer_name = name

    def _on_scale_changed(self, text: str) -> None:
        if self._updating:
            return
        if text.strip() == _format_scale(self.layer.drawing_scale):
            return
        val = _parse_scale_text(text)
        if val is not None and val > 0:
            self.layer.drawing_scale = val
            self.layer.manual_scale_pct = 100.0
            self._update_scale_tooltip()
            self._update_eff_label()
            self.changed.emit(self.layer.id, False)

    def _on_dx_changed(self, val: float) -> None:
        if self._updating:
            return
        self.layer.dx_mm = val
        self.changed.emit(self.layer.id, False)

    def _on_dy_changed(self, val: float) -> None:
        if self._updating:
            return
        self.layer.dy_mm = val
        self.changed.emit(self.layer.id, False)

    def _on_rot_changed(self, val: float) -> None:
        if self._updating:
            return
        self.layer.rotation_deg = val
        self.changed.emit(self.layer.id, False)

    def _on_op_slider_changed(self, val: int) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            if self.spn_op.value() != val:
                self.spn_op.setValue(val)
        finally:
            self._updating = False
        self.layer.opacity = val
        self._op_emit_timer.start()

    def _flush_op_emit(self) -> None:
        if self._op_emit_timer.isActive():
            self._op_emit_timer.stop()
        self.changed.emit(self.layer.id, True)

    def _on_op_changed(self, val: int) -> None:
        if self._updating:
            return
        self._updating = True
        try:
            if self.sld_op.value() != val:
                self.sld_op.setValue(val)
        finally:
            self._updating = False
        if self._op_emit_timer.isActive():
            self._op_emit_timer.stop()
        self.layer.opacity = val
        self.changed.emit(self.layer.id, True)


class LayerPanel(QWidget):
    """Left sidebar holding all PDF layer cards (with child Dim sub-layers) and one-click Fit Checked to Ref action."""

    layer_selected = Signal(str)
    layer_changed = Signal(str, bool)
    layer_dim_visibility_changed = Signal(str, bool)
    layer_dims_cleared = Signal(str)
    layer_removed = Signal(str)
    layer_repick = Signal(str)
    layer_set_ref = Signal(str)
    layer_fit_sheet = Signal(str)
    layer_reset_clip = Signal(str)
    fit_all_checked_requested = Signal()
    layer_reordered = Signal(str, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(240)
        self.setMaximumWidth(540)
        self._cards: dict[str, LayerCardWidget] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        hdr_row = FlowLayout(h_spacing=6, v_spacing=4)
        hdr = QLabel("<b>PDF Layers</b>")
        hdr.setToolTip("PDF Layers (1 File = 1 OCG)")
        hdr.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        hdr.setStyleSheet("font-size: 13px; color: #111827;")
        hdr_row.addWidget(hdr)

        self.btn_fit_checked = QPushButton("Fit Checked to Ref")
        self.btn_fit_checked.setFixedHeight(23)
        self.btn_fit_checked.setToolTip(
            "One-click: Align & scale ALL checked layers to fit the Reference sheet boundaries (resets accidental moves)"
        )
        self.btn_fit_checked.setStyleSheet(
            "QPushButton { font-size: 11px; font-weight: 600; padding: 0 8px; background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0; border-radius: 5px; }"
            "QPushButton:hover { background: #d1fae5; }"
        )
        self.btn_fit_checked.clicked.connect(self.fit_all_checked_requested)
        hdr_row.addWidget(self.btn_fit_checked)
        layout.addLayout(hdr_row)

        tip = QLabel(
            "Click a card to set the <b>Active Layer</b> (Move / Align / XCLIP). "
            "Type or drag sliders for <b>X, Y, ∠, Op</b>."
        )
        tip.setWordWrap(True)
        tip.setMinimumWidth(0)
        tip.setStyleSheet("font-size: 11px; color: #4b5563; background: #ffffff; border: 1px solid #e2e8f0; padding: 6px; border-radius: 6px;")
        layout.addWidget(tip)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet("QScrollArea { background: #f3f4f6; border: none; }")
        self.scroll.viewport().installEventFilter(self)

        self.container = QWidget()
        self.container.setStyleSheet("background: #f3f4f6;")
        self.cards_layout = QVBoxLayout(self.container)
        self.cards_layout.setContentsMargins(2, 2, 4, 2)
        self.cards_layout.setSpacing(7)
        self.cards_layout.addStretch()

        self.scroll.setWidget(self.container)
        layout.addWidget(self.scroll, 1)

    def _sync_scroll_container_width(self) -> None:
        """Keep scroll content strictly matched to viewport width so the 2px active blue card border is never cropped."""
        vw = self.scroll.viewport().width()
        if vw > 0:
            self.container.setFixedWidth(vw)
            for card in self._cards.values():
                card.updateGeometry()
            self.cards_layout.invalidate()
            self.cards_layout.activate()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_scroll_container_width()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._sync_scroll_container_width()
        return super().eventFilter(obj, event)

    def rebuild(
        self,
        layers: List[LayerModel],
        active_layer_id: Optional[str],
        dim_counts: Optional[Dict[str, int]] = None,
    ) -> None:
        while self.cards_layout.count() > 0:
            item = self.cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._cards.clear()

        ref_layer = next((l for l in layers if l.is_reference), layers[0] if layers else None)
        ref_scale = ref_layer.drawing_scale if ref_layer else 100.0
        counts = dim_counts or {}

        self.btn_fit_checked.setEnabled(len(layers) >= 2)

        if not layers:
            empty = QLabel("No PDF files loaded yet.\nClick '+ Add PDFs' to import architectural drawings.")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #9ca3af; font-size: 12px; padding: 28px 12px;")
            self.cards_layout.addWidget(empty)
        else:
            for idx, layer in enumerate(layers):
                card = LayerCardWidget(
                    layer=layer,
                    ref_scale=ref_scale,
                    is_active=(layer.id == active_layer_id),
                    index=idx,
                    total=len(layers),
                    dim_count=counts.get(layer.id, 0),
                )
                card.selected.connect(self.layer_selected)
                card.changed.connect(self.layer_changed)
                card.dim_visibility_changed.connect(self.layer_dim_visibility_changed)
                card.clear_layer_dims_requested.connect(self.layer_dims_cleared)
                card.remove_requested.connect(self.layer_removed)
                card.repick_requested.connect(self.layer_repick)
                card.set_ref_requested.connect(self.layer_set_ref)
                card.fit_sheet_requested.connect(self.layer_fit_sheet)
                card.reset_clip_requested.connect(self.layer_reset_clip)
                card.move_order_requested.connect(self.layer_reordered)
                self.cards_layout.addWidget(card)
                self._cards[layer.id] = card

        self.cards_layout.addStretch()
        self._sync_scroll_container_width()

    def sync_values(
        self,
        layers: List[LayerModel],
        active_layer_id: Optional[str],
        dim_counts: Optional[Dict[str, int]] = None,
    ) -> None:
        ref_layer = next((l for l in layers if l.is_reference), layers[0] if layers else None)
        ref_scale = ref_layer.drawing_scale if ref_layer else 100.0
        for layer in layers:
            card = self._cards.get(layer.id)
            if card is not None:
                dc = dim_counts.get(layer.id, 0) if dim_counts is not None else None
                card.sync_from_model(ref_scale, layer.id == active_layer_id, dim_count=dc)
