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


def test_scale_2pt_ortho_dialog_exact_math_pivot_and_sidebar_sync(tmp_path: Path) -> None:
    """End-to-end test of CADFlow-style Scale by 2 Points (C) in PDFOverlay."""
    from PySide6.QtWidgets import QApplication

    from pdf_overlay.canvas_view import _apply_ortho_hv
    from pdf_overlay.main_window import CalibrateScaleDialog, MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # 1. Pure AutoCAD H/V Ortho Lock preserves snapped coordinate on free axis
    pt_h, ax_h = _apply_ortho_hv((100.0, 200.0), (260.0, 240.0))
    assert ax_h == "H" and pt_h == (260.0, 200.0)
    pt_v, ax_v = _apply_ortho_hv((100.0, 200.0), (130.0, 390.0))
    assert ax_v == "V" and pt_v == (100.0, 390.0)

    # 2. Dialog math: SK-159 native 78.06 mm span representing 6322 mm real, REF=1:200, Active=1:50 (0.25x)
    dist_local_pt = 78.06 / MM_PER_PT
    dist_sheet_pt = dist_local_pt * (50.0 / 200.0)
    dlg = CalibrateScaleDialog(
        measured_paper_mm=78.06,
        ref_scale=200.0,
        active_layer_name="SK-159 PUDO",
        is_active_ref=False,
        dist_sheet_pt=dist_sheet_pt,
        dist_local_pt=dist_local_pt,
        active_scale=50.0,
    )
    # Defaults to Active Layer (not Reference!)
    assert dlg.rad_layer.isChecked() is True
    assert dlg.rad_ref.isChecked() is False

    # Enter 6322 mm -> Exact 1:80.9890, nearest standard 1:75
    dlg.spn_real_mm.setValue(6322.0)
    expected_exact = (6322.0 / dist_local_pt) / MM_PER_PT
    assert abs(dlg._exact_scale() - expected_exact) < 1e-9
    assert dlg._nearest_std == 75.0
    assert "Use 1:75" in dlg.btn_nearest.text()

    # Switch unit mm -> m (6.322 m) keeps identical exact scale!
    dlg.cmb_unit.setCurrentText("m")
    assert abs(dlg.spn_real_mm.value() - 6.322) < 1e-4
    assert abs(dlg._exact_scale() - expected_exact) < 1e-6

    # Apply Exact preserves full float64 precision
    dlg._on_apply_exact()
    assert dlg.selected_scale is not None
    assert abs(dlg.selected_scale - expected_exact) < 1e-6
    assert dlg.update_ref is False

    # Re-pick sets repick_requested flag
    dlg2 = CalibrateScaleDialog(
        measured_paper_mm=78.06,
        ref_scale=200.0,
        active_layer_name="SK-159 PUDO",
        is_active_ref=False,
        dist_sheet_pt=dist_sheet_pt,
        dist_local_pt=dist_local_pt,
        active_scale=50.0,
    )
    dlg2._on_repick()
    assert dlg2.repick_requested is True
    dlg.close()
    dlg2.close()

    # 3. Full MainWindow integration: native 1:1 calibration, Point-1 anchor pivot, sidebar sync, REF change & Undo
    pdf_ref = tmp_path / "ref_200.pdf"
    pdf_act = tmp_path / "sk159.pdf"
    for p in (pdf_ref, pdf_act):
        d = fitz.open()
        d.new_page(width=842.0, height=595.0)
        d.save(str(p))
        d.close()

    win = MainWindow()
    try:
        win.load_pdf_files([str(pdf_ref), str(pdf_act)])
        assert len(win.layers) == 2
        ref_layer = win.layers[0]
        act_layer = win.layers[1]
        ref_layer.drawing_scale = 200.0
        act_layer.drawing_scale = 50.0
        act_layer.dx_mm = 30.0
        act_layer.dy_mm = 20.0
        win.active_layer_id = act_layer.id
        win.canvas.active_layer_id = act_layer.id
        win.layer_panel.rebuild(win.layers, win.active_layer_id)

        p1_loc = (120.0, 180.0)
        p2_loc = (120.0 + dist_local_pt, 180.0)
        p1_sheet_before = act_layer.local_to_sheet(*p1_loc, ref_layer.drawing_scale)
        p2_sheet_before = act_layer.local_to_sheet(*p2_loc, ref_layer.drawing_scale)

        # Exercise Scale 2-Pt preview & screen-space HUD pill paint path
        win.canvas.set_calib_preview(p1_sheet_before, p2_sheet_before)
        _ = win.canvas.grab()
        win.canvas.set_calib_preview(None, None)

        ok = win.apply_calibrated_scale(
            act_layer,
            expected_exact,
            update_ref=False,
            pivot_local=p1_loc,
            source_label="Scale 2-Pt",
        )
        assert ok is True
        assert abs(act_layer.drawing_scale - expected_exact) < 1e-9
        assert act_layer.manual_scale_pct == 100.0

        # Point 1 stays pinned at the exact same sheet position!
        p1_sheet_after = act_layer.local_to_sheet(*p1_loc, ref_layer.drawing_scale)
        assert math.hypot(p1_sheet_after[0] - p1_sheet_before[0], p1_sheet_after[1] - p1_sheet_before[1]) < 1e-4

        # Measuring P1 <-> P2 on sheet yields exact 6322.000 mm at REF 1:200!
        p2_sheet_after = act_layer.local_to_sheet(*p2_loc, ref_layer.drawing_scale)
        dim = DimensionItem(
            id="D_check",
            kind="distance",
            points=[p1_sheet_after, p2_sheet_after],
            unit="mm",
            precision=3,
        )
        assert dim.format_value(ref_layer.drawing_scale) == "6322.000 mm"

        # Sidebar Scale combobox & effective badge synced immediately!
        card_act = win.layer_panel._cards[act_layer.id]
        assert card_act.cmb_scale.currentText() == "1:80.99"
        assert card_act.lbl_eff.text() == f"{expected_exact / 200.0:.3f}×"

        # Changing REF scale later in sidebar (1:200 -> 1:100) keeps 1:1 real-world match automatically!
        ref_layer.drawing_scale = 100.0
        win._on_layer_changed(ref_layer.id, False)
        p1_s2 = act_layer.local_to_sheet(*p1_loc, ref_layer.drawing_scale)
        p2_s2 = act_layer.local_to_sheet(*p2_loc, ref_layer.drawing_scale)
        dim2 = DimensionItem(id="D_check2", kind="distance", points=[p1_s2, p2_s2], unit="mm", precision=3)
        assert dim2.format_value(ref_layer.drawing_scale) == "6322.000 mm"
        assert card_act.lbl_eff.text() == f"{expected_exact / 100.0:.3f}×"

        # Undo restores SK-159 back to 1:50 & syncs sidebar back to 1:50!
        win.undo()
        assert abs(act_layer.drawing_scale - 50.0) < 1e-6
        assert card_act.cmb_scale.currentText() == "1:50"
    finally:
        for t in win._tabs:
            t.is_modified = False
        win.close()
        app.processEvents()


def test_osnap_extracts_filled_cad_geometry_and_deduplicates(tmp_path: Path) -> None:
    """Fill-only Revit/AutoCAD walls, columns, thin filled lines & polygons must snap cleanly,
    while white background masks are ignored and duplicate overlapping strokes are deduplicated."""
    pdf_path = tmp_path / "filled_cad_plan.pdf"
    doc = fitz.open()
    page = doc.new_page(width=800, height=600)

    sh = page.new_shape()
    # 1. Pure white full-page background fill -> MUST be ignored (no spurious extra segments)
    sh.draw_rect(fitz.Rect(0, 0, 800, 600))
    sh.finish(fill=(1.0, 1.0, 1.0), color=None)

    # 2. Fill-only structural column rectangle (no stroke!) at (100, 100) .. (140, 160)
    sh.draw_rect(fitz.Rect(100.0, 100.0, 140.0, 160.0))
    sh.finish(fill=(0.85, 0.2, 0.2), color=None)

    # 3. Thin fill-only line plotted as 1.0pt thick rect -> centerline at y = 250.0
    sh.draw_rect(fitz.Rect(100.0, 249.5, 320.0, 250.5))
    sh.finish(fill=(0.1, 0.1, 0.1), color=None)

    # 4. Multi-item fill-only L-shaped wall polygon (no stroke!)
    l_wall = [
        fitz.Point(400.0, 100.0),
        fitz.Point(520.0, 100.0),
        fitz.Point(520.0, 120.0),
        fitz.Point(420.0, 120.0),
        fitz.Point(420.0, 240.0),
        fitz.Point(400.0, 240.0),
        fitz.Point(400.0, 100.0),
    ]
    sh.draw_polyline(l_wall)
    sh.finish(fill=(0.7, 0.7, 0.7), color=None)

    # 5. 50 identical overlapping stroked lines -> must deduplicate to 1 segment!
    for _ in range(50):
        sh.draw_line(fitz.Point(50.0, 400.0), fitz.Point(250.0, 400.0))
    sh.finish(color=(0, 0, 0), width=0.5)
    sh.commit()

    doc.save(str(pdf_path))
    doc.close()

    doc2 = fitz.open(str(pdf_path))
    try:
        vidx = PageVectorIndex.from_pdf_page(doc2[0])
    finally:
        doc2.close()

    # Deduplication check: 4 sheet borders + 4 col edges + 1 thin centerline + 6 L-wall edges + 1 deduped line = 16
    assert len(vidx.segments) <= 20, f"Expected deduplicated segments <= 20, got {len(vidx.segments)}"

    # Corner of fill-only column snaps accurately as INT/END
    res_col = vidx.find_snap_local_ex(101.2, 100.8, radius_local=8.0)
    assert res_col is not None
    assert res_col[2] in ("INT", "END")
    assert math.hypot(res_col[0] - 100.0, res_col[1] - 100.0) < 0.2

    # Centerline endpoint of thin fill-only line snaps to (320.0, 250.0)
    res_thin = vidx.find_snap_local_ex(319.0, 251.0, radius_local=8.0)
    assert res_thin is not None
    assert math.hypot(res_thin[0] - 320.0, res_thin[1] - 250.0) < 0.2

    # Inner corner of multi-item fill-only L-wall snaps to (420.0, 120.0)
    res_wall = vidx.find_snap_local_ex(421.0, 119.0, radius_local=8.0)
    assert res_wall is not None
    assert res_wall[2] in ("INT", "END")
    assert math.hypot(res_wall[0] - 420.0, res_wall[1] - 120.0) < 0.2


def test_osnap_mode_toggles_and_cross_layer_intersection(tmp_path: Path) -> None:
    """Verify independent CEN/PER/NEA toggles and cross-layer X-INT snapping across 2 overlaid layers."""
    pdf_a = tmp_path / "layer_a.pdf"
    pdf_b = tmp_path / "layer_b.pdf"

    doc_a = fitz.open()
    pa = doc_a.new_page(width=600, height=400)
    sha = pa.new_shape()
    sha.draw_line(fitz.Point(50.0, 200.0), fitz.Point(550.0, 200.0))  # Horizontal line y=200
    sha.draw_circle(fitz.Point(150.0, 100.0), 20.0)                  # Circle centered at (150, 100)
    sha.finish(color=(0, 0, 0), width=0.6)
    sha.commit()
    doc_a.save(str(pdf_a))
    doc_a.close()

    doc_b = fitz.open()
    pb = doc_b.new_page(width=600, height=400)
    shb = pb.new_shape()
    shb.draw_line(fitz.Point(300.0, 50.0), fitz.Point(300.0, 350.0))  # Vertical line x=300
    shb.finish(color=(0, 0, 0), width=0.6)
    shb.commit()
    doc_b.save(str(pdf_b))
    doc_b.close()

    da = fitz.open(str(pdf_a))
    db = fitz.open(str(pdf_b))
    try:
        vidx_a = PageVectorIndex.from_pdf_page(da[0])
        vidx_b = PageVectorIndex.from_pdf_page(db[0])
    finally:
        da.close()
        db.close()

    # 1. Independent CEN toggle
    res_cen_on = vidx_a.find_snap_local_ex(151.0, 100.5, radius_local=10.0, enable_cen=True, enable_nea=False)
    assert res_cen_on is not None and res_cen_on[2] == "CEN"
    res_cen_off = vidx_a.find_snap_local_ex(151.0, 100.5, radius_local=10.0, enable_cen=False, enable_nea=False)
    assert res_cen_off is None

    # 2. Independent NEA toggle on open middle of segment (away from END and MID=300)
    res_nea_on = vidx_a.find_snap_local_ex(180.0, 202.0, radius_local=10.0, enable_nea=True)
    assert res_nea_on is not None and res_nea_on[2] == "NEA"
    res_nea_off = vidx_a.find_snap_local_ex(180.0, 202.0, radius_local=10.0, enable_nea=False)
    assert res_nea_off is None

    # 3. Independent PER toggle from ref_pt (180, 120) onto y=200 line
    res_per_on = vidx_a.find_snap_local_ex(
        181.0, 201.0, radius_local=10.0, ref_pt_local=(180.0, 120.0), enable_per=True, enable_nea=False
    )
    assert res_per_on is not None and res_per_on[2] == "PER"
    assert abs(res_per_on[0] - 180.0) < 0.2 and abs(res_per_on[1] - 200.0) < 0.2
    res_per_off = vidx_a.find_snap_local_ex(
        181.0, 201.0, radius_local=10.0, ref_pt_local=(180.0, 120.0), enable_per=False, enable_nea=False
    )
    assert res_per_off is None

    # 4. Cross-layer X-INT at (300.0, 200.0) between Layer A (y=200) and Layer B (x=300)
    layer_a = LayerModel(id="la", file_path=str(pdf_a), base_name="a.pdf", layer_name="A", page_num=0, page_count=1, page_width_pt=600, page_height_pt=400, is_reference=True)
    layer_b = LayerModel(id="lb", file_path=str(pdf_b), base_name="b.pdf", layer_name="B", page_num=0, page_count=1, page_width_pt=600, page_height_pt=400)
    vindices = {(str(pdf_a), 0): vidx_a, (str(pdf_b), 0): vidx_b}
    xsnap = find_snap_across_layers(
        sheet_x=301.5,
        sheet_y=198.5,
        radius_sheet_pt=12.0,
        layers=[layer_a, layer_b],
        vector_indices=vindices,
        ref_drawing_scale=100.0,
        enable_int=True,
        enable_end=False,
        enable_mid=False,
        enable_axis=False,
        enable_cen=False,
        enable_per=False,
        enable_nea=False,
    )
    assert xsnap is not None
    assert xsnap.kind == "INT"
    assert xsnap.label == "X-INT"
    assert math.hypot(xsnap.sheet_x - 300.0, xsnap.sheet_y - 200.0) < 0.2


