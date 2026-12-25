"""Automated tests for AutoCAD R2018 DXF Block Export (1 Layer = 1 Block + Override Colors) & Swiss CAD Precision UI."""

from __future__ import annotations

from pathlib import Path

import ezdxf
from ezdxf import colors as dxf_colors
import pymupdf as fitz

from pdf_overlay.dxf_exporter import export_overlay_dxf
from pdf_overlay.models import DimensionItem, LayerModel, PT_PER_MM, TextNoteItem
from pdf_overlay.pdf_engine import PDFDocumentManager


def _make_vector_pdf(path: Path, lines: list, texts: list | None = None) -> None:
    doc = fitz.open()
    page = doc.new_page(width=200.0 * PT_PER_MM, height=150.0 * PT_PER_MM)
    shape = page.new_shape()
    for (x0_mm, y0_mm, x1_mm, y1_mm, rgb) in lines:
        shape.draw_line(
            fitz.Point(x0_mm * PT_PER_MM, y0_mm * PT_PER_MM),
            fitz.Point(x1_mm * PT_PER_MM, y1_mm * PT_PER_MM),
        )
        shape.finish(color=rgb, width=1.0)
    shape.commit()
    for (tx_mm, ty_mm, txt, rgb) in (texts or []):
        page.insert_text(
            fitz.Point(tx_mm * PT_PER_MM, ty_mm * PT_PER_MM),
            txt,
            fontsize=10.0,
            color=rgb,
        )
    doc.save(str(path))
    doc.close()


def test_export_overlay_dxf_one_block_per_layer_override_colors_and_xclip(tmp_path: Path) -> None:
    pdf_ref = tmp_path / "arch_ref.pdf"
    pdf_mep = tmp_path / "mep_overlay.pdf"
    pdf_orig = tmp_path / "orig_color.pdf"

    # Layer 1 (REF, 1:100, Red override #e52521): 80mm line -> 8000mm real in DXF!
    _make_vector_pdf(
        pdf_ref,
        lines=[(20.0, 20.0, 100.0, 20.0, (0.0, 0.0, 0.0))],
        texts=[(25.0, 35.0, "GRID A1", (0.0, 0.0, 0.0))],
    )
    # Layer 2 (Active, 1:50 -> 0.5x, Blue override #0066ff, XCLIP keeps x <= 90mm, omits titleblock at x=160mm)
    _make_vector_pdf(
        pdf_mep,
        lines=[
            (20.0, 40.0, 80.0, 40.0, (0.0, 0.0, 0.0)),   # inside XCLIP -> kept
            (150.0, 120.0, 185.0, 120.0, (0.0, 0.0, 0.0)),  # outside XCLIP -> omitted!
        ],
    )
    # Layer 3 (keep_original_color=True): original green stroke (0, 166, 81) preserved!
    _make_vector_pdf(
        pdf_orig,
        lines=[(30.0, 60.0, 90.0, 60.0, (0.0, 166.0 / 255.0, 81.0 / 255.0))],
    )

    mgr = PDFDocumentManager()
    try:
        l_ref = LayerModel(
            id="L1",
            file_path=str(pdf_ref),
            base_name="arch_ref",
            layer_name="ARCH_PLAN",
            page_num=0,
            page_count=1,
            page_width_pt=200.0 * PT_PER_MM,
            page_height_pt=150.0 * PT_PER_MM,
            is_reference=True,
            color="#e52521",
            keep_original_color=False,
            drawing_scale=100.0,
        )
        l_mep = LayerModel(
            id="L2",
            file_path=str(pdf_mep),
            base_name="mep_overlay",
            layer_name="MEP_DUCT",
            page_num=0,
            page_count=1,
            page_width_pt=200.0 * PT_PER_MM,
            page_height_pt=150.0 * PT_PER_MM,
            is_reference=False,
            color="#0066ff",
            keep_original_color=False,
            drawing_scale=50.0,
            clip_polygon=[
                (0.0, 0.0),
                (90.0 * PT_PER_MM, 0.0),
                (90.0 * PT_PER_MM, 100.0 * PT_PER_MM),
                (0.0, 100.0 * PT_PER_MM),
            ],
            clip_is_rect=True,
        )
        l_orig = LayerModel(
            id="L3",
            file_path=str(pdf_orig),
            base_name="orig_color",
            layer_name="ORIG_SITE",
            page_num=0,
            page_count=1,
            page_width_pt=200.0 * PT_PER_MM,
            page_height_pt=150.0 * PT_PER_MM,
            is_reference=False,
            color="#ff8800",
            keep_original_color=True,
            drawing_scale=100.0,
        )

        dim = DimensionItem(
            id="D1",
            kind="distance",
            points=[(20.0 * PT_PER_MM, 20.0 * PT_PER_MM), (100.0 * PT_PER_MM, 20.0 * PT_PER_MM)],
            offset_pt=12.0,
            color="#d90429",
        )
        note = TextNoteItem(
            id="N1",
            x_pt=40.0 * PT_PER_MM,
            y_pt=50.0 * PT_PER_MM,
            text="Check Beam Clearance",
            text_color="#1d4ed8",
        )

        out_dxf = tmp_path / "overlay_blocks.dxf"
        summary = export_overlay_dxf(
            output_path=str(out_dxf),
            layers=[l_ref, l_mep, l_orig],
            doc_manager=mgr,
            dimensions=[dim],
            text_notes=[note],
            export_dimensions=True,
        )
    finally:
        mgr.close_all()

    assert out_dxf.is_file()
    assert summary["blocks"] == 3
    assert summary["dims"] == 1
    assert summary["notes"] == 1

    # Reload with ezdxf and verify Blocks, TrueColor overrides, 1:1 mm scale & XCLIP filtering
    dxf = ezdxf.readfile(str(out_dxf))
    assert dxf.header["$INSUNITS"] == 4  # Millimeters

    msp = dxf.modelspace()
    inserts = list(msp.query("INSERT"))
    assert len(inserts) == 3
    insert_names = {ins.dxf.name for ins in inserts}
    assert insert_names == {"ARCH_PLAN", "MEP_DUCT", "ORIG_SITE"}

    # Verify exact override TrueColor on CAD layers & BYBLOCK inside recolored blocks
    red_tc = dxf_colors.rgb2int((0xE5, 0x25, 0x21))
    blue_tc = dxf_colors.rgb2int((0x00, 0x66, 0xFF))
    green_tc = dxf_colors.rgb2int((0x00, 0xA6, 0x51))

    assert dxf.layers.get("ARCH_PLAN").dxf.true_color == red_tc
    assert dxf.layers.get("MEP_DUCT").dxf.true_color == blue_tc

    blk_arch = dxf.blocks.get("ARCH_PLAN")
    arch_lines = list(blk_arch.query("LINE"))
    assert len(arch_lines) == 1
    # Entity inside override block uses layer "0" + color 0 (BYBLOCK) so it inherits CAD Layer TrueColor cleanly
    assert arch_lines[0].dxf.layer == "0"
    assert arch_lines[0].dxf.color == 0
    # 80mm on 1:100 sheet == 8000.0 mm in 1:1 AutoCAD Modelspace!
    seg_len_mm = (arch_lines[0].dxf.end - arch_lines[0].dxf.start).magnitude
    assert abs(seg_len_mm - 8000.0) < 0.5
    assert len(list(blk_arch.query("MTEXT"))) == 1

    # MEP_DUCT had 2 lines (1 inside XCLIP, 1 outside) -> only 1 line survives!
    blk_mep = dxf.blocks.get("MEP_DUCT")
    mep_lines = list(blk_mep.query("LINE"))
    assert len(mep_lines) == 1
    # 60mm on 1:50 PDF -> 0.5x on 1:100 sheet = 30mm paper = 3000.0 mm real in 1:1 AutoCAD!
    mep_len_mm = (mep_lines[0].dxf.end - mep_lines[0].dxf.start).magnitude
    assert abs(mep_len_mm - 3000.0) < 0.5

    # ORIG_SITE has keep_original_color=True -> original green TrueColor preserved on entity!
    blk_orig = dxf.blocks.get("ORIG_SITE")
    orig_lines = list(blk_orig.query("LINE"))
    assert len(orig_lines) == 1
    assert orig_lines[0].dxf.true_color == green_tc

    # Dimensions & Notes layers present
    assert "OVERLAY_DIMENSIONS" in dxf.layers
    assert "OVERLAY_NOTES" in dxf.layers


def test_swiss_cad_precision_icons_and_toolbar_smoke() -> None:
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QApplication, QToolButton

    from pdf_overlay.icons import make_cad_icon
    from pdf_overlay.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # Verify all vector icons render crisp non-null pixmaps at 20px (120% glyph scale)
    for name in (
        "add", "open", "save", "trash", "thin_lines", "export_dims", "zoom_fit",
        "export_pdf", "export_dxf", "batch", "osnap", "snap_int", "snap_end",
        "snap_mid", "snap_cen", "snap_per", "snap_axis", "snap_nea", "select", "move", "align_1pt", "align_axis_x",
        "align_axis_y", "align_2pt", "rot_ccw", "rot_cw", "flip_h", "flip_v",
        "crop_rect", "crop_poly", "dim_distance", "dim_perimeter", "dim_area",
        "text_note", "scale_2pt", "auto_grid", "text_size_a", "line_weight",
    ):
        ico = make_cad_icon(name, color_idle="#334155", color_active="#1d4ed8", size=20)
        assert not ico.isNull()
        assert not ico.pixmap(20, 20).isNull()

    win = MainWindow()
    try:
        assert hasattr(win, "btn_export_dxf")
        assert win.btn_export_dxf.text() == "Export DXF"
        # Verify CAD tool buttons keep compact 28x28 footprint with 20x20 (120% larger) crisp icons!
        tool_btns = [b for b in win.findChildren(QToolButton) if b.objectName().startswith("ToolBtn")]
        assert len(tool_btns) >= 12
        for b in tool_btns:
            assert b.size() == QSize(28, 28)
            assert b.iconSize() == QSize(20, 20)
        # Render full window frame including FluentComboBox vector chevrons
        _ = win.grab()
    finally:
        for t in win._tabs:
            t.is_modified = False
        win.close()
        app.processEvents()
