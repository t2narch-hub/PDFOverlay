"""Automated tests for PDFOverlay v1.2.0 AutoCAD Vector Osnap, Grid Auto-Scale & float64 scale precision."""

from __future__ import annotations

import math
import time
from pathlib import Path

import pymupdf as fitz

from pdf_overlay.grid_detector import GridDetectionResult
from pdf_overlay.models import DimensionItem, LayerModel, MM_PER_PT, PT_PER_MM
from pdf_overlay.vector_snap import PageVectorIndex, find_snap_across_layers


def _draw_polyline_circle(
    shape: fitz.Shape, cx: float, cy: float, r: float, facets: int = 24
) -> None:
    pts = [
        fitz.Point(
            cx + r * math.cos(2.0 * math.pi * i / facets),
            cy + r * math.sin(2.0 * math.pi * i / facets),
        )
        for i in range(facets)
    ]
    pts.append(pts[0])
    shape.draw_polyline(pts)
    shape.finish(color=(0, 0, 0), width=0.6)


def _create_heavy_grid_pdf(
    pdf_path: Path,
    scale_denom: float = 100.0,
    use_meters_text: bool = False,
    polyline_bubbles: bool = False,
    add_heavy_prefix: bool = True,
) -> dict:
    doc = fitz.open()
    page = doc.new_page(width=1190 * PT_PER_MM, height=840 * PT_PER_MM)

    if add_heavy_prefix:
        sh_fill = page.new_shape()
        for i in range(550):
            x0 = 40.0 + (i % 55) * 40.0
            y0 = 400.0 + (i // 55) * 40.0
            sh_fill.draw_rect(fitz.Rect(x0, y0, x0 + 25.0, y0 + 25.0))
            sh_fill.finish(fill=(0.8, 0.8, 0.8), color=None)
        sh_fill.commit()

        sh_vec = page.new_shape()
        for i in range(20000):
            x = 100.0 + (i % 400) * 5.0
            y = 900.0 + (i // 400) * 18.0
            sh_vec.draw_line(fitz.Point(x, y), fitz.Point(x + 3.0, y + 6.0))
        sh_vec.finish(color=(0.3, 0.3, 0.3), width=0.2)
        sh_vec.commit()

    bays_mm = [2800.0, 8600.0, 9000.0, 9000.0]
    labels = ["N3", "N4", "N5", "N6", "N7"]
    x_positions: list[float] = [250.0]
    for b_mm in bays_mm:
        x_positions.append(x_positions[-1] + (b_mm / scale_denom) * PT_PER_MM)

    bubble_y = 140.0
    bubble_r = 16.0
    dim_y = 220.0
    grid_bottom_y = 1900.0

    sh = page.new_shape()
    for lbl, gx in zip(labels, x_positions):
        if polyline_bubbles:
            _draw_polyline_circle(sh, gx, bubble_y, bubble_r, facets=24)
        else:
            sh.draw_circle(fitz.Point(gx, bubble_y), bubble_r)
            sh.finish(color=(0, 0, 0), width=0.8)

        y_cur = bubble_y + bubble_r
        dash_idx = 0
        while y_cur < grid_bottom_y:
            dash_len = 48.0 if dash_idx % 2 == 0 else 8.0
            y_end = min(y_cur + dash_len, grid_bottom_y)
            sh.draw_line(fitz.Point(gx, y_cur), fitz.Point(gx, y_end))
            y_cur = y_end + 10.0
            dash_idx += 1
        sh.finish(color=(0.45, 0.45, 0.45), width=0.35)

        sh.draw_line(fitz.Point(gx - 5.0, dim_y + 5.0), fitz.Point(gx + 5.0, dim_y - 5.0))
        sh.finish(color=(0.9, 0.3, 0.0), width=0.6)

        page.insert_text(fitz.Point(gx - 8.0, bubble_y + 4.0), lbl, fontsize=11, fontname="helv")

    sh.draw_line(fitz.Point(x_positions[0] - 12.0, dim_y), fitz.Point(x_positions[-1] + 12.0, dim_y))
    sh.finish(color=(0.9, 0.3, 0.0), width=0.4)
    sh.commit()

    for i, b_mm in enumerate(bays_mm):
        mid_x = 0.5 * (x_positions[i] + x_positions[i + 1])
        txt = f"{b_mm / 1000.0:.3f}" if use_meters_text else f"{int(b_mm)}"
        page.insert_text(fitz.Point(mid_x - 14.0, dim_y - 6.0), txt, fontsize=10, fontname="helv")

    page.insert_text(fitz.Point(x_positions[0] + 20.0, 320.0), "TOW +18.160", fontsize=9, fontname="helv")
    doc.save(str(pdf_path))
    doc.close()
    return {
        "x_positions": x_positions,
        "labels": labels,
        "bubble_y": bubble_y,
        "bubble_r": bubble_r,
        "dim_y": dim_y,
    }


def test_pdfoverlay_heavy_a0_full_osnap_and_grid_detection(tmp_path: Path) -> None:
    pdf_path = tmp_path / "heavy_a0_overlay.pdf"
    meta = _create_heavy_grid_pdf(pdf_path, scale_denom=100.0, add_heavy_prefix=True)

    doc = fitz.open(str(pdf_path))
    try:
        vidx = PageVectorIndex.from_pdf_page(doc[0])
    finally:
        doc.close()

    assert len(vidx.segments) >= 20000
    assert len(vidx.circles) >= 5
    assert vidx.grid_result is not None
    assert len(vidx.grid_result.grids) == 5
    assert [g.label for g in vidx.grid_result.grids] == ["N3", "N4", "N5", "N6", "N7"]
    assert vidx.grid_result.consensus_bays == 4
    assert vidx.grid_result.recommended_scale is not None
    assert abs(vidx.grid_result.recommended_scale - 100.0) < 0.2

    layer = LayerModel(
        id="L1",
        file_path=str(pdf_path),
        base_name=pdf_path.name,
        layer_name="Arch A0",
        page_num=0,
        page_count=1,
        page_width_pt=1190 * PT_PER_MM,
        page_height_pt=840 * PT_PER_MM,
        is_reference=True,
        drawing_scale=100.0,
    )
    vmap = {(str(pdf_path), 0): vidx}

    gx_n6 = meta["x_positions"][3]
    gx_n7 = meta["x_positions"][4]
    by = meta["bubble_y"]
    br = meta["bubble_r"]
    dy = meta["dim_y"]

    # Grid-to-bubble connection snaps cleanly
    s_conn = find_snap_across_layers(gx_n6 + 0.6, by + br - 0.4, 8.0, [layer], vmap, 100.0)
    assert s_conn is not None and s_conn.kind in ("END", "INT")
    assert math.hypot(s_conn.sheet_x - gx_n6, s_conn.sheet_y - (by + br)) < 0.05

    # 45° dim tick × dim line × grid line intersection
    s_dim = find_snap_across_layers(gx_n6 - 0.5, dy + 0.5, 8.0, [layer], vmap, 100.0)
    assert s_dim is not None and s_dim.kind == "INT"
    assert math.hypot(s_dim.sheet_x - gx_n6, s_dim.sheet_y - dy) < 0.05

    # Bubble center (CEN)
    s_cen = find_snap_across_layers(gx_n6 + 0.4, by - 0.4, 6.0, [layer], vmap, 100.0)
    assert s_cen is not None and s_cen.kind == "CEN"

    # Dash gap along Grid N6 -> continuous GRID: N6 lock!
    y_gap = by + br + 48.0 + 5.0
    s_grid = find_snap_across_layers(gx_n6 + 1.2, y_gap, 4.0, [layer], vmap, 100.0)
    assert s_grid is not None and s_grid.kind == "GRID" and s_grid.label == "N6"
    assert abs(s_grid.sheet_x - gx_n6) < 0.05

    # Perpendicular from Point 1 on N6 onto Grid N7 inside dash gap
    s_per = find_snap_across_layers(
        gx_n7 + 1.0, y_gap, 6.0, [layer], vmap, 100.0, ref_pt_sheet=(gx_n6, y_gap)
    )
    assert s_per is not None and s_per.kind == "PER"
    assert abs(s_per.sheet_x - gx_n7) < 0.05

    # Speed budget check: 100 queries < 2.5 ms average
    t0 = time.perf_counter()
    for k in range(100):
        find_snap_across_layers(
            gx_n6 + (k % 5) * 0.4, dy + (k % 7) * 0.4, 10.0, [layer], vmap, 100.0, ref_pt_sheet=(gx_n6, dy)
        )
    avg_ms = ((time.perf_counter() - t0) / 100.0) * 1000.0
    assert avg_ms < 2.5


def test_pdfoverlay_fit_to_page_grid_and_exact_float64_calibration(tmp_path: Path) -> None:
    # 1. Fit-to-page 1:103.4483 with meters text & 24-facet polyline circles
    pdf_ftp = tmp_path / "ftp_overlay.pdf"
    _create_heavy_grid_pdf(
        pdf_ftp,
        scale_denom=103.4483,
        use_meters_text=True,
        polyline_bubbles=True,
        add_heavy_prefix=False,
    )
    doc = fitz.open(str(pdf_ftp))
    try:
        vidx = PageVectorIndex.from_pdf_page(doc[0])
    finally:
        doc.close()

    res = vidx.grid_result
    assert res is not None
    assert len(res.grids) == 5
    assert res.consensus_bays == 4
    assert res.recommended_scale is not None
    assert abs(res.recommended_scale - 103.4483) < 0.25
    assert res.is_fit_to_page is True

    # 2. Exact float64 2-point calibration (no 8999.999 drift!)
    gap_pt = 255.1180725097656  # float32-truncated 90mm at 1:100
    exact_ref_scale = (9000.0 / gap_pt) / MM_PER_PT
    dim = DimensionItem(
        id="D1",
        kind="distance",
        points=[(100.0, 100.0), (100.0 + gap_pt, 100.0)],
        unit="mm",
        precision=3,
    )
    assert dim.format_value(exact_ref_scale) == "9000.000 mm"


def test_pdfoverlay_grid_dialog_and_f3_smoke(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication
    from pdf_overlay.main_window import GridAutoScaleDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    pdf_std = tmp_path / "dlg_overlay.pdf"
    _create_heavy_grid_pdf(pdf_std, scale_denom=100.0, add_heavy_prefix=False)
    doc = fitz.open(str(pdf_std))
    try:
        vidx = PageVectorIndex.from_pdf_page(doc[0])
    finally:
        doc.close()

    dlg = GridAutoScaleDialog(vidx.grid_result, "Arch A0", is_target_ref=True)
    assert dlg.selected_scale is None
    dlg.close()

    dlg_empty = GridAutoScaleDialog(GridDetectionResult(), "Blank", is_target_ref=True)
    assert dlg_empty.manual_calib_requested is False
    dlg_empty.close()
