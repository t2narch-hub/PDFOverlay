from __future__ import annotations

import os
import sys
import tempfile

import pymupdf as fitz
import numpy as np

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from pdf_overlay.models import DimensionItem, LayerModel, PT_PER_MM
from pdf_overlay.pdf_engine import PDFDocumentManager
from pdf_overlay.pdf_exporter import export_layered_pdf
from pdf_overlay.vector_snap import PageVectorIndex, find_snap_across_layers


def create_cad_pdf_with_source_ocgs(
    path: str,
    width_mm: float,
    height_mm: float,
    grid_x_mm: list[float],
    grid_y_mm: list[float],
    source_layer_names: list[str],
    extra_pages: int = 0,
) -> None:
    """Create a realistic architectural CAD PDF containing multiple source OCG layers."""
    doc = fitz.open()
    w_pt = width_mm * PT_PER_MM
    h_pt = height_mm * PT_PER_MM

    ocgs = [doc.add_ocg(name, on=True) for name in source_layer_names]

    page = doc.new_page(width=w_pt, height=h_pt)
    # Draw grid lines on first source OCG
    sh_grid = page.new_shape()
    for gx in grid_x_mm:
        x = gx * PT_PER_MM
        sh_grid.draw_line(fitz.Point(x, 15 * PT_PER_MM), fitz.Point(x, (height_mm - 15) * PT_PER_MM))
    for gy in grid_y_mm:
        y = gy * PT_PER_MM
        sh_grid.draw_line(fitz.Point(15 * PT_PER_MM, y), fitz.Point((width_mm - 15) * PT_PER_MM, y))
    sh_grid.finish(color=(0, 0, 0), width=1.2, oc=ocgs[0])
    sh_grid.commit()

    # Draw architectural box / walls on second source OCG
    sh_wall = page.new_shape()
    r = fitz.Rect(
        grid_x_mm[0] * PT_PER_MM,
        grid_y_mm[0] * PT_PER_MM,
        grid_x_mm[-1] * PT_PER_MM,
        grid_y_mm[-1] * PT_PER_MM,
    )
    sh_wall.draw_rect(r)
    sh_wall.finish(color=(0.1, 0.1, 0.1), width=2.4, oc=ocgs[-1])
    sh_wall.commit()

    for idx in range(extra_pages):
        p2 = doc.new_page(width=w_pt, height=h_pt)
        p2.insert_text(fitz.Point(40, 40), f"Extra sheet {idx + 2}", fontsize=14)

    doc.save(path)
    doc.close()


def test_full_pipeline() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p_arch = os.path.join(tmp, "Arch_1_100.pdf")
        p_struct = os.path.join(tmp, "Struct_1_50.pdf")
        p_mep = os.path.join(tmp, "MEP_1_200.pdf")

        # 1. Arch Reference at 1:100 on A3 (420 x 297 mm): Grid at X=60, 120, 180 mm; Y=50, 110 mm
        create_cad_pdf_with_source_ocgs(
            p_arch, 420, 297, [60, 120, 180], [50, 110], ["A-GRID", "A-WALL", "A-DOOR"]
        )
        # 2. Struct at 1:50 (2x larger on paper!): Grid at X=140, 260, 380 mm; Y=120, 240 mm
        #    When scaled by 50/100 = 0.5x, grid sits at X=70, 130, 190 mm; Y=60, 120 mm -> offset by (+10, +10) mm!
        create_cad_pdf_with_source_ocgs(
            p_struct, 420, 297, [140, 260, 380], [120, 240], ["S-GRID", "S-COL", "S-BEAM"], extra_pages=2
        )
        # 3. MEP at 1:200 (0.5x smaller on paper!): Grid at X=25, 55, 85 mm; Y=20, 50 mm
        #    When scaled by 200/100 = 2.0x, grid sits at X=50, 110, 170 mm; Y=40, 100 mm -> offset by (-10, -10) mm!
        create_cad_pdf_with_source_ocgs(
            p_mep, 420, 297, [25, 55, 85], [20, 50], ["M-DUCT", "M-PIPE"]
        )

        mgr = PDFDocumentManager()
        try:
            w_a, h_a = mgr.get_page_size(p_arch, 0)
            w_s, h_s = mgr.get_page_size(p_struct, 0)
            w_m, h_m = mgr.get_page_size(p_mep, 0)

            l_arch = LayerModel(
                id="L1", file_path=p_arch, base_name="Arch_1_100.pdf", layer_name="Arch_1_100",
                page_num=0, page_count=1, page_width_pt=w_a, page_height_pt=h_a,
                visible=True, is_reference=True, color="#e52521", drawing_scale=100.0
            )
            l_struct = LayerModel(
                id="L2", file_path=p_struct, base_name="Struct_1_50.pdf", layer_name="Struct_1_50",
                page_num=0, page_count=3, page_width_pt=w_s, page_height_pt=h_s,
                visible=True, is_reference=False, color="#0066ff", drawing_scale=50.0,
                dx_mm=-10.0, dy_mm=-10.0
            )
            l_mep = LayerModel(
                id="L3", file_path=p_mep, base_name="MEP_1_200.pdf", layer_name="MEP_1_200",
                page_num=0, page_count=1, page_width_pt=w_m, page_height_pt=h_m,
                visible=True, is_reference=False, color="#00a651", drawing_scale=200.0,
                dx_mm=10.0, dy_mm=10.0
            )
            layers = [l_arch, l_struct, l_mep]

            # Verify effective scales
            assert abs(l_arch.effective_scale(100.0) - 1.0) < 1e-6
            assert abs(l_struct.effective_scale(100.0) - 0.5) < 1e-6
            assert abs(l_mep.effective_scale(100.0) - 2.0) < 1e-6

            # Build vector snap indices & verify exact Grid Intersection OSNAP!
            for l in layers:
                vidx = mgr.get_vector_index(l.file_path, l.page_num)
                assert len(vidx.segments) >= 8, f"Expected vector segments in {l.layer_name}"

            # Query near (60mm, 50mm) on Arch -> must snap to INT at exact (60mm, 50mm)!
            snap_arch = find_snap_across_layers(
                60.4 * PT_PER_MM, 49.7 * PT_PER_MM, 8.0, [l_arch], mgr.vector_indices, 100.0
            )
            assert snap_arch is not None and snap_arch.kind == "INT"
            assert abs(snap_arch.sheet_x / PT_PER_MM - 60.0) < 0.01
            assert abs(snap_arch.sheet_y / PT_PER_MM - 50.0) < 0.01

            # Query near (60mm, 50mm) on Struct (1:50 scaled 0.5x + shifted -10,-10) -> must also snap to exact (60mm, 50mm)!
            snap_struct = find_snap_across_layers(
                60.2 * PT_PER_MM, 50.2 * PT_PER_MM, 8.0, [l_struct], mgr.vector_indices, 100.0
            )
            assert snap_struct is not None and snap_struct.kind == "INT"
            assert abs(snap_struct.sheet_x / PT_PER_MM - 60.0) < 0.01
            assert abs(snap_struct.sheet_y / PT_PER_MM - 50.0) < 0.01

            # Query vertical axis orientation for Axis-to-Axis align
            snap_axis = find_snap_across_layers(
                120.3 * PT_PER_MM, 80.0 * PT_PER_MM, 8.0, [l_arch], mgr.vector_indices, 100.0, axis_only=True
            )
            assert snap_axis is not None and snap_axis.axis_orientation == "V"

            # Add PDF-XChange style Dimensions
            dims = [
                DimensionItem(
                    id="D1", kind="distance",
                    points=[(60 * PT_PER_MM, 50 * PT_PER_MM), (180 * PT_PER_MM, 50 * PT_PER_MM)],
                    offset_pt=-22.0, unit="mm", precision=0, tick_style="tick"
                ),
                DimensionItem(
                    id="D2", kind="area",
                    points=[
                        (60 * PT_PER_MM, 50 * PT_PER_MM),
                        (180 * PT_PER_MM, 50 * PT_PER_MM),
                        (180 * PT_PER_MM, 110 * PT_PER_MM),
                        (60 * PT_PER_MM, 110 * PT_PER_MM),
                    ],
                    unit="m", precision=2
                ),
            ]
            # 120mm paper * 100 scale = 12000 mm (clean CAD format without confusing comma)
            assert dims[0].format_value(100.0) == "12000 mm", f"Got {dims[0].format_value(100.0)}"
            # 12m * 6m = 72.00 m²
            assert dims[1].format_value(100.0) == "72.00 m²", f"Got {dims[1].format_value(100.0)}"

            # Verify per-measurement custom scale override (e.g. 15mm paper -> 1500 mm at 1:100, 750 mm at 1:50, 3000 mm at 1:200)
            d_scale = DimensionItem(
                id="DS", kind="distance",
                points=[(0.0, 0.0), (15.0 * PT_PER_MM, 0.0)],
                unit="mm", precision=0, scale_denom=100.0
            )
            assert d_scale.format_value(1.0) == "1500 mm", f"Got {d_scale.format_value(1.0)}"
            d_scale.scale_denom = 50.0
            assert d_scale.format_value(1.0) == "750 mm", f"Got {d_scale.format_value(1.0)}"
            d_scale.scale_denom = 200.0
            assert d_scale.format_value(1.0) == "3000 mm", f"Got {d_scale.format_value(1.0)}"

            # --- TEST 1: Raster OCG Export (300 DPI, Multiply) ---
            out_raster = os.path.join(tmp, "out_raster_ocg.pdf")
            cnt, w_mm, h_mm = export_layered_pdf(
                out_raster, layers, dims, mgr,
                export_mode="raster_ocg", dpi=300, blend_mode="multiply", enhance_thin_lines=True
            )
            assert cnt == 3
            assert abs(w_mm - 420.0) < 0.2 and abs(h_mm - 297.0) < 0.2
            raster_kb = os.path.getsize(out_raster) / 1024.0
            print(f"Lightweight 300 DPI Raster OCG (3 A3 layers + Dims) size: {raster_kb:.1f} KB")

            _verify_exported_ocg_pdf(out_raster, expected_layers=["Arch_1_100", "Struct_1_50", "MEP_1_200", "Dimensions"])

            # --- TEST 2: Vector OCG Export (Preserve Vectors, Strip Source OCGs) ---
            out_vector = os.path.join(tmp, "out_vector_ocg.pdf")
            cnt_v, w_mm_v, h_mm_v = export_layered_pdf(
                out_vector, layers, dims, mgr,
                export_mode="vector_ocg", dpi=300, blend_mode="multiply", enhance_thin_lines=True
            )
            assert cnt_v == 3
            assert abs(w_mm_v - 420.0) < 0.2 and abs(h_mm_v - 297.0) < 0.2

            _verify_exported_ocg_pdf(out_vector, expected_layers=["Arch_1_100", "Struct_1_50", "MEP_1_200", "Dimensions"])

            # Verify Vector OCG actually retains vector paths!
            vdoc = fitz.open(out_vector)
            vdrawings = vdoc[0].get_drawings()
            vdoc.close()
            assert len(vdrawings) >= 10, f"Expected preserved vectors, got {len(vdrawings)}"

            print("ALL CORE ENGINE, OSNAP, SCALE, DIM, RASTER-OCG & VECTOR-OCG TESTS PASSED!")
        finally:
            mgr.close_all()


def _verify_exported_ocg_pdf(pdf_path: str, expected_layers: list[str]) -> None:
    doc = fitz.open(pdf_path)
    try:
        ocgs = doc.get_ocgs()
        ocg_names = [info["name"] for info in ocgs.values()]
        print(f"Verified {os.path.basename(pdf_path)} OCGs: {ocg_names}")

        # 1. Exactly the expected clean layers, ZERO leftover CAD source layers!
        for forbidden in ("A-GRID", "A-WALL", "A-DOOR", "S-GRID", "S-COL", "S-BEAM", "M-DUCT", "M-PIPE"):
            assert forbidden not in ocg_names, f"Source CAD OCG '{forbidden}' leaked into output!"
        assert ocg_names == expected_layers, f"Expected OCGs {expected_layers}, got {ocg_names}"

        # 2. Verify toggling individual OCG layers via PDF UI Layer configs works cleanly!
        ui_cfgs = doc.layer_ui_configs()
        ui_names = [c["text"] for c in ui_cfgs]
        assert ui_names == expected_layers, f"UI Layer Panel mismatch: {ui_names}"

        pix_all = doc[0].get_pixmap(dpi=72, alpha=False)
        arr_all = np.frombuffer(pix_all.samples, dtype=np.uint8).reshape((pix_all.height, pix_all.width, 3)).copy()

        # Turn ALL OCGs OFF (action=2) -> page must become pure white!
        for cfg in ui_cfgs:
            doc.set_layer_ui_config(cfg["number"], 2)
        pix_none = doc[0].get_pixmap(dpi=72, alpha=False)
        arr_none = np.frombuffer(pix_none.samples, dtype=np.uint8).reshape((pix_none.height, pix_none.width, 3)).copy()
        assert int(arr_none.min()) >= 253, f"Expected pure white when all layers off, min={arr_none.min()}"

        def render_single_layer(target_name: str) -> np.ndarray:
            for cfg in ui_cfgs:
                doc.set_layer_ui_config(cfg["number"], 0 if cfg["text"] == target_name else 2)
            p = doc[0].get_pixmap(dpi=72, alpha=False)
            return np.frombuffer(p.samples, dtype=np.uint8).reshape((p.height, p.width, 3)).copy()

        # Turn ONLY Arch_1_100 ON -> must have red ink!
        arr_arch = render_single_layer("Arch_1_100")
        non_white = arr_arch[arr_arch.min(axis=2) < 240]
        assert len(non_white) > 50, "Arch layer appears blank when turned ON!"
        assert non_white[:, 0].mean() > non_white[:, 2].mean() + 30, "Arch layer not colored red!"

        # Turn ONLY Struct_1_50 ON -> must have blue ink!
        arr_struct = render_single_layer("Struct_1_50")
        non_white_s = arr_struct[arr_struct.min(axis=2) < 240]
        assert len(non_white_s) > 50, "Struct layer appears blank when turned ON!"
        assert non_white_s[:, 2].mean() > non_white_s[:, 0].mean() + 30, "Struct layer not colored blue!"

        # Verify EXACT grid alignment at (60 mm, 50 mm) across Arch (1:100), Struct (1:50), and MEP (1:200)!
        arr_mep = render_single_layer("MEP_1_200")
        gx = int(round(60.0 * PT_PER_MM))
        gy = int(round(50.0 * PT_PER_MM))
        patch_a = arr_arch[gy - 2 : gy + 3, gx - 2 : gx + 3]
        patch_s = arr_struct[gy - 2 : gy + 3, gx - 2 : gx + 3]
        patch_m = arr_mep[gy - 2 : gy + 3, gx - 2 : gx + 3]
        assert patch_a.min() < 200, "Arch grid intersection missing at (60,50) mm!"
        assert patch_s.min() < 200, "Struct 1:50 aligned grid intersection missing at (60,50) mm!"
        assert patch_m.min() < 200, "MEP 1:200 aligned grid intersection missing at (60,50) mm!"

        # Verify Dimensions layer has visible content when toggled ON alone!
        arr_dim = render_single_layer("Dimensions")
        assert (arr_dim.min(axis=2) < 240).sum() > 50, "Dimensions layer appears blank!"

        # With all ON, combined image has more dark ink (Multiply works!)
        assert arr_all.mean() < arr_arch.mean() and arr_all.mean() < arr_struct.mean()
    finally:
        doc.close()


def test_gui_smoke() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication
    from main import apply_crisp_light_palette
    from pdf_overlay.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    apply_crisp_light_palette(app)
    app.setFont(QFont("Segoe UI", 9))

    win = MainWindow()
    with tempfile.TemporaryDirectory() as tmp:
        p1 = os.path.join(tmp, "A-101_Plan.pdf")
        p2 = os.path.join(tmp, "S-101_Struct.pdf")
        create_cad_pdf_with_source_ocgs(p1, 420, 297, [60, 180], [50, 150], ["A-WALL"])
        create_cad_pdf_with_source_ocgs(p2, 420, 297, [60, 180], [50, 150], ["S-COL"])
        win.load_pdf_files([p1, p2])
        assert len(win.layers) == 2
        assert "Untitled 1 *" in win.windowTitle()

        # Verify opening a second tab isolates layers and updates window title
        win.create_new_tab(switch_to=True)
        assert len(win._tabs) == 2
        assert len(win.layers) == 0
        assert "Untitled 2" in win.windowTitle()

        # Switch back to Tab 0 -> layers restored
        win.tab_bar.setCurrentIndex(0)
        assert len(win.layers) == 2
        assert "Untitled 1 *" in win.windowTitle()

        # Verify child Dim sub-layer UI appears when a dim is anchored to Layer 0, and whole-dim drag is locked
        l0 = win.layers[0]
        card0 = win.layer_panel._cards[l0.id]
        assert not card0.dim_sub_wrap.isVisibleTo(card0)

        p_a = l0.local_to_sheet(60 * PT_PER_MM, 50 * PT_PER_MM, win.canvas.get_ref_scale())
        p_b = l0.local_to_sheet(180 * PT_PER_MM, 50 * PT_PER_MM, win.canvas.get_ref_scale())
        dim0 = DimensionItem(
            id="D_GUI_1",
            kind="distance",
            points=[p_a, p_b],
            offset_pt=-18.0,
            point_anchors=[
                {"layer_id": l0.id, "lx": 60 * PT_PER_MM, "ly": 50 * PT_PER_MM},
                {"layer_id": l0.id, "lx": 180 * PT_PER_MM, "ly": 50 * PT_PER_MM},
            ],
        )
        win.dimensions.append(dim0)
        win._on_dim_added(dim0.to_dict())
        win._on_dimensions_changed()
        assert card0.dim_sub_wrap.isVisibleTo(card0)
        assert "Dim (1)" in card0.lbl_dim_sub.text()

        # Hit-testing a Distance dim line returns 'offset' (never 'move')
        hit_id, hit_kind = win.canvas._hit_test_dimension((p_a[0] + p_b[0]) * 0.5, p_a[1] - 18.0)
        assert hit_id == "D_GUI_1" and hit_kind == "offset", f"Got {(hit_id, hit_kind)}"

        # Moving l0 shifts anchored dim automatically
        l0.dx_mm = 25.0
        l0.dy_mm = 10.0
        win.canvas.sync_anchored_dimensions()
        assert abs(dim0.points[0][0] / PT_PER_MM - 85.0) < 0.02
        assert abs(dim0.points[0][1] / PT_PER_MM - 60.0) < 0.02

        # Hiding l0 hides anchored dim & disables hit-testing
        l0.visible = False
        assert not win.canvas.is_dim_visible(dim0)
        assert win.canvas._hit_test_dimension((dim0.points[0][0] + dim0.points[1][0]) * 0.5, dim0.points[0][1] - 18.0) == (None, "")
        l0.visible = True
        assert win.canvas.is_dim_visible(dim0)

        # Undo dim add -> removes dim and hides child Dim sub-layer; Redo -> restores it
        win.undo()
        assert len(win.dimensions) == 0
        assert not card0.dim_sub_wrap.isVisibleTo(card0)
        win.redo()
        assert len(win.dimensions) == 1
        assert card0.dim_sub_wrap.isVisibleTo(card0)

        win.resize(1420, 820)
        win.show()
        app.processEvents()
        pix = win.grab()
        assert pix.width() == 1420 and pix.height() == 820
        snap_path = os.path.join(tmp, "ui_verify.png")
        pix.save(snap_path)
        assert os.path.exists(snap_path)
        for t in win._tabs:
            t.is_modified = False
        win.close()
    print("GUI SMOKE TEST PASSED! Screenshot saved.")


def test_ortho_projection_and_snap_priority() -> None:
    from pdf_overlay.canvas_view import _apply_ortho

    # Orthogonal projection must preserve exact snapped X on horizontal lock (NOT hypotenuse length!)
    px, py = _apply_ortho((10.0, 20.0), (110.0, 40.0))
    assert abs(px - 110.0) < 1e-6 and abs(py - 20.0) < 1e-6, f"Expected (110, 20), got {(px, py)}"
    # Vertical lock preserves exact snapped Y
    vx, vy = _apply_ortho((10.0, 20.0), (25.0, 120.0))
    assert abs(vx - 10.0) < 1e-6 and abs(vy - 120.0) < 1e-6, f"Expected (10, 120), got {(vx, vy)}"

    # Distance-weighted OSNAP: an END directly under cursor (0.3pt) beats a distant INT (11pt away)
    segs = [
        (0.0, 0.0, 10.0, 0.0),     # END at (10, 0)
        (21.0, -5.0, 21.0, 5.0),   # vertical line crossing at (21, 0) -> INT 11pt away
        (16.0, 0.0, 26.0, 0.0),    # horizontal line crossing at (21, 0)
    ]
    vidx = PageVectorIndex(segs)
    res = vidx.find_snap_local(10.3, 0.0, radius_local=14.0)
    assert res is not None and res[2] == "END" and abs(res[0] - 10.0) < 1e-5, f"Got {res}"

    # When cursor is near the actual INT at (21, 0), INT wins cleanly
    res_int = vidx.find_snap_local(21.2, 0.1, radius_local=14.0)
    assert res_int is not None and res_int[2] == "INT" and abs(res_int[0] - 21.0) < 1e-5, f"Got {res_int}"


def test_associative_dim_and_nested_ocg() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p_arch = os.path.join(tmp, "Arch_Plan.pdf")
        p_mep = os.path.join(tmp, "MEP_Plan.pdf")
        create_cad_pdf_with_source_ocgs(p_arch, 420, 297, [60, 180], [50, 110], ["A-GRID", "A-WALL"])
        create_cad_pdf_with_source_ocgs(p_mep, 420, 297, [60, 180], [50, 110], ["M-GRID", "M-DUCT"])

        mgr = PDFDocumentManager()
        try:
            w_a, h_a = mgr.get_page_size(p_arch, 0)
            w_m, h_m = mgr.get_page_size(p_mep, 0)
            l_arch = LayerModel(
                id="LA", file_path=p_arch, base_name="Arch_Plan.pdf", layer_name="Arch_Plan",
                page_num=0, page_count=1, page_width_pt=w_a, page_height_pt=h_a,
                visible=True, is_reference=True, color="#e52521", drawing_scale=100.0,
            )
            l_mep = LayerModel(
                id="LM", file_path=p_mep, base_name="MEP_Plan.pdf", layer_name="MEP_Plan",
                page_num=0, page_count=1, page_width_pt=w_m, page_height_pt=h_m,
                visible=True, is_reference=False, color="#0066ff", drawing_scale=100.0,
            )
            mgr.get_vector_index(p_arch, 0)
            mgr.get_vector_index(p_mep, 0)

            # Active-layer tie-breaker: overlapping lines prefer preferred_layer_id
            s_arch = find_snap_across_layers(
                60.1 * PT_PER_MM, 50.1 * PT_PER_MM, 8.0, [l_arch, l_mep], mgr.vector_indices, 100.0,
                preferred_layer_id=l_arch.id,
            )
            s_mep = find_snap_across_layers(
                60.1 * PT_PER_MM, 50.1 * PT_PER_MM, 8.0, [l_arch, l_mep], mgr.vector_indices, 100.0,
                preferred_layer_id=l_mep.id,
            )
            assert s_arch is not None and s_arch.layer_id == l_arch.id
            assert s_mep is not None and s_mep.layer_id == l_mep.id

            # Anchored dim on Arch + free sheet dim (unsnapped)
            d_arch = DimensionItem(
                id="DA", kind="distance",
                points=[(60 * PT_PER_MM, 50 * PT_PER_MM), (180 * PT_PER_MM, 50 * PT_PER_MM)],
                offset_pt=-20.0,
                point_anchors=[
                    {"layer_id": l_arch.id, "lx": 60 * PT_PER_MM, "ly": 50 * PT_PER_MM},
                    {"layer_id": l_arch.id, "lx": 180 * PT_PER_MM, "ly": 50 * PT_PER_MM},
                ],
            )
            d_free = DimensionItem(
                id="DF", kind="distance",
                points=[(60 * PT_PER_MM, 150 * PT_PER_MM), (180 * PT_PER_MM, 150 * PT_PER_MM)],
                offset_pt=16.0,
                point_anchors=[None, None],
            )

            # Move Arch layer -> d_arch follows, d_free stays fixed!
            l_arch.dx_mm = 15.0
            l_arch.dy_mm = 5.0
            layers_map = {l_arch.id: l_arch, l_mep.id: l_mep}
            assert d_arch.sync_from_layers(layers_map, 100.0)
            assert not d_free.sync_from_layers(layers_map, 100.0)
            assert abs(d_arch.points[0][0] / PT_PER_MM - 75.0) < 0.02
            assert abs(d_arch.points[0][1] / PT_PER_MM - 55.0) < 0.02
            assert abs(d_free.points[0][0] / PT_PER_MM - 60.0) < 0.02

            # Child dim visibility & parent visibility
            l_arch.dim_visible = False
            assert not d_arch.is_visible_for_layers(layers_map)
            assert d_free.is_visible_for_layers(layers_map)
            l_arch.dim_visible = True
            l_arch.visible = False
            assert not d_arch.is_visible_for_layers(layers_map)
            l_arch.visible = True
            l_arch.dx_mm = 0.0
            l_arch.dy_mm = 0.0
            d_arch.sync_from_layers(layers_map, 100.0)

            # Export PDF -> verify nested child OCG 'Arch_Plan - Dim' under 'Arch_Plan' + top-level 'Dimensions'
            out_pdf = os.path.join(tmp, "nested_dim_ocg.pdf")
            export_layered_pdf(
                out_pdf, [l_arch, l_mep], [d_arch, d_free], mgr,
                export_mode="raster_ocg", dpi=150,
            )
            doc = fitz.open(out_pdf)
            try:
                ui = doc.layer_ui_configs()
                ui_pairs = [(c["text"], c["depth"]) for c in ui]
                assert ui_pairs == [
                    ("Arch_Plan", 0),
                    ("Arch_Plan - Dim", 1),
                    ("MEP_Plan", 0),
                    ("Dimensions", 0),
                ], f"Unexpected nested OCG UI tree: {ui_pairs}"

                # Turn OFF parent 'Arch_Plan' while keeping 'Arch_Plan - Dim' ON -> OCMD AllOn must hide child dim too!
                for c in ui:
                    if c["text"] == "Arch_Plan - Dim":
                        doc.set_layer_ui_config(c["number"], 0)  # ON
                    else:
                        doc.set_layer_ui_config(c["number"], 2)  # OFF (including parent Arch_Plan!)
                pix = doc[0].get_pixmap(dpi=72, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape((pix.height, pix.width, 3))
                assert int(arr.min()) >= 253, "Child Dim stayed visible even though parent PDF OCG was OFF!"

                # Turn ON both 'Arch_Plan' and 'Arch_Plan - Dim' -> both visible; then turn OFF only 'Arch_Plan - Dim' -> fewer dark pixels!
                for c in ui:
                    doc.set_layer_ui_config(c["number"], 0 if c["text"] in ("Arch_Plan", "Arch_Plan - Dim") else 2)
                arr_both = np.frombuffer(doc[0].get_pixmap(dpi=72, alpha=False).samples, dtype=np.uint8).reshape((pix.height, pix.width, 3)).copy()
                for c in ui:
                    doc.set_layer_ui_config(c["number"], 0 if c["text"] == "Arch_Plan" else 2)
                arr_parent_only = np.frombuffer(doc[0].get_pixmap(dpi=72, alpha=False).samples, dtype=np.uint8).reshape((pix.height, pix.width, 3)).copy()
                dark_both = int((arr_both.min(axis=2) < 240).sum())
                dark_parent = int((arr_parent_only.min(axis=2) < 240).sum())
                assert dark_both > dark_parent + 30, f"Child Dim pixels not toggled: both={dark_both}, parent_only={dark_parent}"
            finally:
                doc.close()
        finally:
            mgr.close_all()


def test_floating_progress_card_and_icon_assets() -> None:
    import time as _time
    from PIL import Image
    from PySide6.QtWidgets import QApplication, QWidget
    from pdf_overlay.pdf_exporter import ExportCancelledError
    from pdf_overlay.ui_widgets import FloatingProgressCard, format_duration

    assert format_duration(0) == "00:00"
    assert format_duration(65) == "01:05"
    assert format_duration(3661) == "1:01:01"

    # Verify new Option 1 app_icon.png (256x256 RGBA) and multi-size app_icon.ico
    png_path = os.path.join(PROJECT_DIR, "assets", "app_icon.png")
    ico_path = os.path.join(PROJECT_DIR, "assets", "app_icon.ico")
    assert os.path.exists(png_path) and os.path.exists(ico_path)
    im_png = Image.open(png_path)
    assert im_png.size == (256, 256) and im_png.mode == "RGBA"
    im_ico = Image.open(ico_path)
    assert (256, 256) in im_ico.info.get("sizes", set())

    # Verify FloatingProgressCard start/progress/ETA/cancel/finish
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.resize(900, 600)
    card = FloatingProgressCard(host)
    assert not card.isVisibleTo(host)

    card.start("Loading PDFs", total=4, detail="Step 1", cancellable=True)
    assert card.isVisibleTo(host)
    assert card.btn_cancel.isVisibleTo(card)
    assert card.estimate_remaining_seconds() is None  # calculating before step 1 completes

    _time.sleep(0.03)
    card.update_progress(1, 4, detail="Step 2")
    eta = card.estimate_remaining_seconds()
    assert eta is not None and eta > 0.0
    assert "25%" == card.lbl_pct.text()
    assert "Elapsed" in card.lbl_timing.text() and "Est." in card.lbl_timing.text()

    card.btn_cancel.click()
    assert card.is_cancelled
    elapsed = card.finish()
    assert elapsed >= 0.0
    assert not card.isVisibleTo(host)
    host.close()

    # Verify cooperative export cancellation raises ExportCancelledError cleanly
    with tempfile.TemporaryDirectory() as tmp:
        p1 = os.path.join(tmp, "CancelTest.pdf")
        create_cad_pdf_with_source_ocgs(p1, 210, 297, [50, 150], [50, 150], ["A-WALL"])
        mgr = PDFDocumentManager()
        try:
            w, h = mgr.get_page_size(p1, 0)
            layer = LayerModel(
                id="LC1", file_path=p1, base_name="CancelTest.pdf", layer_name="CancelTest",
                page_num=0, page_count=1, page_width_pt=w, page_height_pt=h,
                visible=True, is_reference=True,
            )
            raised = False
            try:
                export_layered_pdf(
                    os.path.join(tmp, "out_cancelled.pdf"),
                    [layer],
                    [],
                    mgr,
                    cancel_check=lambda: True,
                )
            except ExportCancelledError:
                raised = True
            assert raised, "Expected ExportCancelledError when cancel_check returns True!"
        finally:
            mgr.close_all()


def _create_multipage_cad_pdf(path: str, page_sizes_mm: list, color_rgb=(0.0, 0.0, 0.0)) -> None:
    doc = fitz.open()
    for idx, (w_mm, h_mm) in enumerate(page_sizes_mm):
        w_pt = w_mm * PT_PER_MM
        h_pt = h_mm * PT_PER_MM
        page = doc.new_page(width=w_pt, height=h_pt)
        ocg = doc.add_ocg(f"CAD-SRC-P{idx + 1}", on=True)
        sh = page.new_shape()
        sh.draw_line(fitz.Point(w_pt * 0.15, h_pt * 0.25), fitz.Point(w_pt * 0.85, h_pt * 0.25))
        sh.draw_line(fitz.Point(w_pt * 0.50, h_pt * 0.15), fitz.Point(w_pt * 0.50, h_pt * 0.85))
        sh.finish(color=color_rgb, width=1.6, oc=ocg)
        sh.commit()
    doc.save(path)
    doc.close()


def test_batch_overlay_engine_and_dialog() -> None:
    from PySide6.QtWidgets import QApplication
    from pdf_overlay.batch_dialog import BatchOverlayDialog
    from pdf_overlay.batch_engine import (
        BatchConfig,
        recommended_worker_count,
        run_single_pair_job,
        scan_batch_pairs,
        write_batch_report_txt,
    )
    from pdf_overlay.pdf_exporter import export_overlay_pair_pdf

    assert recommended_worker_count(1) == 1
    assert 1 <= recommended_worker_count(1000) <= 6

    with tempfile.TemporaryDirectory() as tmp:
        # --- 1. Mode 1: Single folder with _A / _B suffixes + recursive subfolder + unmatched ---
        in_single = os.path.join(tmp, "SingleIn")
        sub_dir = os.path.join(in_single, "Level2")
        out_single = os.path.join(tmp, "SingleOut")
        os.makedirs(sub_dir, exist_ok=True)

        _create_multipage_cad_pdf(os.path.join(in_single, "A101_A.pdf"), [(297, 210), (297, 210)])
        _create_multipage_cad_pdf(os.path.join(in_single, "A101_B.pdf"), [(297, 210)])  # 2 vs 1 page mismatch!
        _create_multipage_cad_pdf(os.path.join(sub_dir, "A201_a.pdf"), [(210, 297)])  # lowercase suffix
        _create_multipage_cad_pdf(os.path.join(sub_dir, "A201_b.pdf"), [(210, 297)])
        _create_multipage_cad_pdf(os.path.join(in_single, "Solo_A.pdf"), [(210, 297)])
        _create_multipage_cad_pdf(os.path.join(in_single, "Notes.pdf"), [(210, 297)])
        _create_multipage_cad_pdf(os.path.join(in_single, "Old_overlay.pdf"), [(210, 297)])  # must be ignored

        cfg1 = BatchConfig(
            mode="single_folder",
            input_dir_1=in_single,
            suffix_a="_A",
            suffix_b="_B",
            output_dir=out_single,
            recursive=True,
            overwrite=False,
            export_mode="vector_ocg",
        )
        scan1 = scan_batch_pairs(cfg1)
        assert len(scan1.pairs) == 2, f"Expected 2 pairs, got {scan1.pairs}"
        assert len(scan1.unmatched) == 2, f"Expected 2 unmatched (Solo_A + Notes), got {scan1.unmatched}"
        p_a101 = next(p for p in scan1.pairs if p.base_name == "A101")
        assert p_a101.layer1_name == "A101_A" and p_a101.layer2_name == "A101_B"
        assert p_a101.output_path == os.path.join(out_single, "A101_overlay.pdf")
        p_a201 = next(p for p in scan1.pairs if p.base_name == "A201")
        assert p_a201.output_path == os.path.join(out_single, "Level2", "A201_overlay.pdf")

        # Swap flips file order and layer names
        cfg1_swap = BatchConfig(
            mode="single_folder",
            input_dir_1=in_single,
            suffix_a="_A",
            suffix_b="_B",
            output_dir=out_single,
            recursive=True,
            swapped=True,
        )
        scan1_swap = scan_batch_pairs(cfg1_swap)
        p_a101_sw = next(p for p in scan1_swap.pairs if p.base_name == "A101")
        assert p_a101_sw.layer1_name == "A101_B" and p_a101_sw.layer2_name == "A101_A"

        # Execute multi-page vector_ocg job (2 pages vs 1 page -> 2 pages + warning + 2 clean OCGs)
        res_list = []
        for p in scan1.pairs:
            payload = {
                "base_name": p.base_name,
                "rel_output": os.path.relpath(p.output_path, out_single),
                "file1_path": p.file1_path,
                "file2_path": p.file2_path,
                "layer1_name": p.layer1_name,
                "layer2_name": p.layer2_name,
                "output_path": p.output_path,
                "overwrite": False,
                "color1": "#e52521",
                "color2": "#0066ff",
                "keep_original_color1": False,
                "keep_original_color2": False,
                "export_mode": "vector_ocg",
                "dpi": 200,
                "blend_mode": "multiply",
                "enhance_thin_lines": True,
            }
            res_list.append(run_single_pair_job(payload))

        r_a101 = next(r for r in res_list if r.base_name == "A101")
        assert r_a101.status == "ok" and r_a101.pages == 2 and r_a101.pages_1 == 2 and r_a101.pages_2 == 1
        assert "mismatch" in r_a101.warning.lower()

        doc = fitz.open(p_a101.output_path)
        try:
            assert len(doc) == 2
            ocg_names = [v["name"] for v in doc.get_ocgs().values()]
            assert ocg_names == ["A101_A", "A101_B"], f"Expected 2 clean OCGs, got {ocg_names}"
            # Verify turning OFF both OCGs produces pure white on page 0
            ui = doc.layer_ui_configs()
            for c in ui:
                doc.set_layer_ui_config(c["number"], 2)  # OFF
            pix = doc[0].get_pixmap(dpi=72, alpha=False)
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape((pix.height, pix.width, 3))
            assert int(arr.min()) >= 253, "Turning off both batch OCG layers should hide all content!"
        finally:
            doc.close()

        # Skip / Resume when overwrite=False, and re-run when overwrite=True (raster_ocg)
        skip_res = run_single_pair_job({
            "base_name": p_a101.base_name,
            "rel_output": "A101_overlay.pdf",
            "file1_path": p_a101.file1_path,
            "file2_path": p_a101.file2_path,
            "layer1_name": p_a101.layer1_name,
            "layer2_name": p_a101.layer2_name,
            "output_path": p_a101.output_path,
            "overwrite": False,
            "color1": "#e52521",
            "color2": "#0066ff",
            "export_mode": "raster_ocg",
            "dpi": 150,
            "blend_mode": "multiply",
            "enhance_thin_lines": True,
        })
        assert skip_res.status == "skipped"

        pages_r, n1_r, n2_r = export_overlay_pair_pdf(
            file1_path=p_a101.file1_path,
            file2_path=p_a101.file2_path,
            output_path=os.path.join(out_single, "A101_raster_test.pdf"),
            layer1_name="Rev_Old",
            layer2_name="Rev_New",
            export_mode="raster_ocg",
            dpi=150,
        )
        assert (pages_r, n1_r, n2_r) == (2, 2, 1)

        # Report generation
        rep_path = write_batch_report_txt(out_single, cfg1, scan1, res_list, elapsed_sec=1.5)
        assert os.path.exists(rep_path)
        rep_txt = open(rep_path, "r", encoding="utf-8").read()
        assert "Solo_A.pdf" in rep_txt and "Notes.pdf" in rep_txt
        assert "PAGE COUNT MISMATCH" in rep_txt

        # --- 2. Mode 2: Two separate folders matched by identical relative path ---
        dir_r1 = os.path.join(tmp, "Rev_1")
        dir_r2 = os.path.join(tmp, "Rev_2")
        out_two = os.path.join(tmp, "TwoOut")
        os.makedirs(os.path.join(dir_r1, "Sub"), exist_ok=True)
        os.makedirs(os.path.join(dir_r2, "Sub"), exist_ok=True)
        _create_multipage_cad_pdf(os.path.join(dir_r1, "Sub", "S101.pdf"), [(297, 210)])
        _create_multipage_cad_pdf(os.path.join(dir_r2, "Sub", "S101.pdf"), [(297, 210)])
        _create_multipage_cad_pdf(os.path.join(dir_r1, "Only1.pdf"), [(297, 210)])
        _create_multipage_cad_pdf(os.path.join(dir_r2, "Only2.pdf"), [(297, 210)])

        cfg2 = BatchConfig(
            mode="two_folders",
            input_dir_1=dir_r1,
            input_dir_2=dir_r2,
            output_dir=out_two,
            recursive=True,
        )
        scan2 = scan_batch_pairs(cfg2)
        assert len(scan2.pairs) == 1 and len(scan2.unmatched) == 2
        assert scan2.pairs[0].layer1_name == "Rev_1" and scan2.pairs[0].layer2_name == "Rev_2"

        # --- 3. Headless GUI smoke test for BatchOverlayDialog ---
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        dlg = BatchOverlayDialog(initial_config=cfg1)
        assert dlg.tbl_matched.rowCount() == 2
        assert dlg.tbl_unmatched.rowCount() == 2
        assert dlg.btn_start.isEnabled()
        # Swap button flips order and colors
        orig_c1, orig_c2 = dlg._color1, dlg._color2
        dlg.btn_swap.click()
        app.processEvents()
        assert dlg._swapped is True
        assert dlg._color1 == orig_c2 and dlg._color2 == orig_c1
        built_cfg, built_scan = dlg.get_config_and_scan()
        assert built_cfg.swapped is True and len(built_scan.pairs) == 2
        dlg.close()


def test_batch_smart_match_rules() -> None:
    from PySide6.QtWidgets import QApplication
    from pdf_overlay.batch_dialog import BatchOverlayDialog
    from pdf_overlay.batch_engine import BatchConfig, normalize_match_key, scan_batch_pairs

    # Unit checks for normalize_match_key
    assert normalize_match_key("DPA-AR-DWG-BA-1100-B1-001_6", "smart_revision") == "DPA-AR-DWG-BA-1100-B1-001"
    assert normalize_match_key("DPA-AR-DWG-BA-1100-B2-001_5", "smart_revision") == "DPA-AR-DWG-BA-1100-B2-001"
    assert normalize_match_key("DPA-AR-DWG-BA-1100-B1-001", "smart_revision") == "DPA-AR-DWG-BA-1100-B1-001"
    assert normalize_match_key("A101_R01", "smart_revision") == "A101"
    assert normalize_match_key("A101-RevA", "smart_revision") == "A101"
    assert normalize_match_key("A101 (Rev 2)", "smart_revision") == "A101"
    assert normalize_match_key("A101_C02 [AFC]", "smart_revision") == "A101"
    assert normalize_match_key("DPA-AR-001 - LEVEL 1 PLAN", "delimiter", delimiter=" - ") == "DPA-AR-001"
    assert normalize_match_key("DPA-AR-DWG-BA-1100-B1-001_6", "prefix_chars", prefix_len=25) == "DPA-AR-DWG-BA-1100-B1-001"
    assert normalize_match_key("DPA-AR-DWG-BA-1100-B1-001_6", "exact") == "DPA-AR-DWG-BA-1100-B1-001_6"

    with tempfile.TemporaryDirectory() as tmp:
        f1 = os.path.join(tmp, "260427 LLA-TRANSMIT-000925")
        f2 = os.path.join(tmp, "261120 LLA-TRANSMIT-000934")
        out_dir = os.path.join(tmp, "Out")
        os.makedirs(f1, exist_ok=True)
        os.makedirs(f2, exist_ok=True)

        # Real-world transmittal set: Folder 1 has base names, Folder 2 has _5/_6/_7
        for name in (
            "DPA-AR-DWG-BA-1100-B1-001.pdf",
            "DPA-AR-DWG-BA-1100-B2-001.pdf",
            "DPA-AR-DWG-PO-1100-01-001.pdf",
            "DPA-AR-DWG-T0-1100-06-001.pdf",  # unmatched
            "LLA-TRANSMIT-000925 - 27 APR 26.pdf",  # transmittal cover (must NOT match 000934!)
            "Sheet_01.pdf",  # collision protection test
            "Sheet_02.pdf",
        ):
            _create_multipage_cad_pdf(os.path.join(f1, name), [(210, 297)])

        for name in (
            "DPA-AR-DWG-BA-1100-B1-001_6.pdf",
            "DPA-AR-DWG-BA-1100-B2-001_5.pdf",
            "DPA-AR-DWG-PO-1100-01-001_7.pdf",
            "LLA-TRANSMIT-000934 - 20 NOV 26.pdf",
            "Sheet_01_6.pdf",  # strips _6 -> Sheet_01 (matches Sheet_01 via collision fallback!)
            "Sheet_02_6.pdf",  # strips _6 -> Sheet_02
        ):
            _create_multipage_cad_pdf(os.path.join(f2, name), [(210, 297)])

        # 1) Smart Ignore Revision -> 5 pairs (3 DPA + Sheet_01 + Sheet_02), 3 unmatched (T0-06 + 2 cover sheets)
        cfg_smart = BatchConfig(
            mode="two_folders", input_dir_1=f1, input_dir_2=f2, output_dir=out_dir, match_rule="smart_revision"
        )
        scan_smart = scan_batch_pairs(cfg_smart)
        paired_bases = sorted(p.base_name for p in scan_smart.pairs)
        assert paired_bases == [
            "DPA-AR-DWG-BA-1100-B1-001",
            "DPA-AR-DWG-BA-1100-B2-001",
            "DPA-AR-DWG-PO-1100-01-001",
            "Sheet_01",
            "Sheet_02",
        ], f"Unexpected smart pairs: {paired_bases}"
        assert len(scan_smart.unmatched) == 3, f"Expected 3 unmatched, got {scan_smart.unmatched}"

        # 2) Exact rule -> 0 pairs since Folder 2 has revision suffixes
        cfg_exact = BatchConfig(
            mode="two_folders", input_dir_1=f1, input_dir_2=f2, output_dir=out_dir, match_rule="exact"
        )
        assert len(scan_batch_pairs(cfg_exact).pairs) == 0

        # 3) First N Characters (25 chars) -> matches the 3 DPA drawings (not cover sheets!)
        cfg_pref = BatchConfig(
            mode="two_folders", input_dir_1=f1, input_dir_2=f2, output_dir=out_dir,
            match_rule="prefix_chars", match_prefix_len=25,
        )
        scan_pref = scan_batch_pairs(cfg_pref)
        dpa_pref = sorted(p.base_name for p in scan_pref.pairs if p.base_name.startswith("DPA-"))
        assert len(dpa_pref) == 3

        # 4) Ignore subfolders test: Folder 1 nested in Level1/, Folder 2 flat
        sf1 = os.path.join(tmp, "SubF1")
        sf2 = os.path.join(tmp, "SubF2")
        os.makedirs(os.path.join(sf1, "Level1"), exist_ok=True)
        os.makedirs(sf2, exist_ok=True)
        _create_multipage_cad_pdf(os.path.join(sf1, "Level1", "A101.pdf"), [(210, 297)])
        _create_multipage_cad_pdf(os.path.join(sf2, "A101_6.pdf"), [(210, 297)])
        assert len(scan_batch_pairs(BatchConfig(mode="two_folders", input_dir_1=sf1, input_dir_2=sf2, ignore_subfolders=False)).pairs) == 0
        assert len(scan_batch_pairs(BatchConfig(mode="two_folders", input_dir_1=sf1, input_dir_2=sf2, ignore_subfolders=True)).pairs) == 1

        # 5) Real-world _- (Rev -) + multiple revisions (_A & _B) in Folder 2 + no double __overlay.pdf
        m1 = os.path.join(tmp, "Combined")
        m2 = os.path.join(tmp, "20261218 Fit out package")
        m_out = os.path.join(tmp, "MBSIR_Out")
        os.makedirs(m1, exist_ok=True)
        os.makedirs(m2, exist_ok=True)
        for fn in (
            "AED_AR_BSM_CD-FO_0100_B03_-.pdf",
            "AED_AR_BSM_CD-FO_0101_B02_-.pdf",
            "AED_AR_BSM_CD-FO_0102_B02M_-.pdf",
        ):
            _create_multipage_cad_pdf(os.path.join(m1, fn), [(210, 297)])
        for fn in (
            "AED_AR_BSM_CD-FO_0100_B03_A.pdf",
            "AED_AR_BSM_CD-FO_0101_B02_A.pdf",
            "AED_AR_BSM_CD-FO_0101_B02_B.pdf",  # newer rev B supersedes A
            "AED_AR_BSM_CD-FO_0102_B02M_A.pdf",
        ):
            _create_multipage_cad_pdf(os.path.join(m2, fn), [(210, 297)])

        assert normalize_match_key("AED_AR_BSM_CD-FO_0100_B03_-", "smart_revision") == "AED_AR_BSM_CD-FO_0100_B03"
        assert normalize_match_key("AED_AR_BSM_CD-FO_0100_B03_-", "prefix_chars", prefix_len=26) == "AED_AR_BSM_CD-FO_0100_B03"

        for rule_cfg in (
            BatchConfig(mode="two_folders", input_dir_1=m1, input_dir_2=m2, output_dir=m_out, match_rule="smart_revision"),
            BatchConfig(mode="two_folders", input_dir_1=m1, input_dir_2=m2, output_dir=m_out, match_rule="prefix_chars", match_prefix_len=26),
        ):
            m_scan = scan_batch_pairs(rule_cfg)
            assert len(m_scan.pairs) == 3, f"Expected all 3 pairs for {rule_cfg.match_rule}, got {m_scan.pairs}"
            p0101 = next(p for p in m_scan.pairs if p.base_name == "AED_AR_BSM_CD-FO_0101_B02")
            assert os.path.basename(p0101.file2_path) == "AED_AR_BSM_CD-FO_0101_B02_B.pdf"
            assert all("__overlay.pdf" not in os.path.basename(p.output_path) for p in m_scan.pairs)
            assert len(m_scan.unmatched) == 1
            assert "Superseded" in m_scan.unmatched[0].reason
            assert os.path.basename(m_scan.unmatched[0].full_path) == "AED_AR_BSM_CD-FO_0101_B02_A.pdf"

        # 6) Headless BatchOverlayDialog Mode 2 Match Rule controls smoke test
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        dlg = BatchOverlayDialog(initial_config=cfg_smart)
        assert dlg.match_rule_row_widget.isVisibleTo(dlg)
        assert not dlg.edit_match_delim.isVisibleTo(dlg)
        assert not dlg.spn_match_prefix.isVisibleTo(dlg)
        assert dlg.tbl_matched.rowCount() == 5

        # Switch to delimiter -> shows delimiter input
        dlg.cmb_match_rule.setCurrentIndex(dlg.cmb_match_rule.findData("delimiter"))
        app.processEvents()
        assert dlg.edit_match_delim.isVisibleTo(dlg)
        assert not dlg.spn_match_prefix.isVisibleTo(dlg)

        # Switch to prefix_chars -> shows prefix spinbox
        dlg.cmb_match_rule.setCurrentIndex(dlg.cmb_match_rule.findData("prefix_chars"))
        app.processEvents()
        assert dlg.spn_match_prefix.isVisibleTo(dlg)
        assert not dlg.edit_match_delim.isVisibleTo(dlg)
        dlg.close()


def test_batch_revision_history_mode() -> None:
    from PySide6.QtWidgets import QApplication
    from pdf_overlay.batch_dialog import BatchOverlayDialog
    from pdf_overlay.batch_engine import BatchConfig, extract_revision_info, scan_batch_pairs

    # Verify natural revision ordering: Orig < - < 0 < 6 < A < B < E
    _, l_orig, r_orig = extract_revision_info("filename1")
    _, l_dash, r_dash = extract_revision_info("filename1_-")
    _, l_0, r_0 = extract_revision_info("filename1_0")
    _, l_6, r_6 = extract_revision_info("filename1_6")
    _, l_a, r_a = extract_revision_info("filename1_a")
    _, l_e, r_e = extract_revision_info("filename1_E")
    assert (l_orig, l_dash, l_0, l_6, l_a, l_e) == ("Orig", "-", "0", "6", "A", "E")
    assert r_orig < r_dash < r_0 < r_6 < r_a < r_e

    with tempfile.TemporaryDirectory() as tmp:
        proj_root = os.path.join(tmp, "ProjectRoot")
        baseline = os.path.join(proj_root, "00_Baseline")
        cn48 = os.path.join(proj_root, "CN-048")
        cn66 = os.path.join(proj_root, "CN-066")
        out_dir = os.path.join(tmp, "HistoryOut")
        for d in (baseline, cn48, cn66):
            os.makedirs(d, exist_ok=True)

        # Baseline (_-)
        for fn in ("filename1_-.pdf", "filename2_-.pdf", "filename3_-.pdf", "tworev_-.pdf", "solo_-.pdf"):
            _create_multipage_cad_pdf(os.path.join(baseline, fn), [(210, 297)])

        # CN-048 updates (including older duplicate filename1_A)
        for fn in (
            "filename1_A.pdf", "filename1_B.pdf", "filename1_C.pdf",
            "filename2_A.pdf", "filename2_B.pdf",
            "filename3_A.pdf", "filename3_B.pdf",
            "tworev_A.pdf",
        ):
            _create_multipage_cad_pdf(os.path.join(cn48, fn), [(210, 297)])

        # CN-066 newer updates (duplicate filename1_A here should beat CN-048 copy!)
        for fn in (
            "filename1_A.pdf", "filename1_D.pdf", "filename1_E.pdf",
            "filename2_C.pdf", "filename2_D.pdf",
            "filename3_E.pdf",  # skipped C & D!
        ):
            _create_multipage_cad_pdf(os.path.join(cn66, fn), [(210, 297)])

        # 1) Single root folder — Both mode (01_Latest_2_Revs + 02_First_vs_Latest)
        cfg_both = BatchConfig(
            mode="revision_history",
            input_dir_1=proj_root,
            output_dir=out_dir,
            history_compare_mode="both",
        )
        scan_both = scan_batch_pairs(cfg_both)
        # 4 drawings with >=2 revs x 2 comparisons = 8 pairs
        assert len(scan_both.pairs) == 8, f"Expected 8 pairs, got {[(p.rel_dir, p.base_name) for p in scan_both.pairs]}"

        pair_map = {(p.rel_dir, os.path.basename(p.output_path)): p for p in scan_both.pairs}
        # filename1: D vs E and - vs E
        assert ("01_Latest_2_Revs", "filename1_D_vs_E_overlay.pdf") in pair_map
        assert ("02_First_vs_Latest", "filename1_-_vs_E_overlay.pdf") in pair_map
        p_f1 = pair_map[("01_Latest_2_Revs", "filename1_D_vs_E_overlay.pdf")]
        assert p_f1.layer1_name == "filename1_D" and p_f1.layer2_name == "filename1_E"
        # filename2: C vs D and - vs D
        assert ("01_Latest_2_Revs", "filename2_C_vs_D_overlay.pdf") in pair_map
        assert ("02_First_vs_Latest", "filename2_-_vs_D_overlay.pdf") in pair_map
        # filename3 (skipped C/D): B vs E and - vs E
        assert ("01_Latest_2_Revs", "filename3_B_vs_E_overlay.pdf") in pair_map
        assert ("02_First_vs_Latest", "filename3_-_vs_E_overlay.pdf") in pair_map
        # tworev (only 2 revs): present in BOTH folders cleanly
        assert ("01_Latest_2_Revs", "tworev_-_vs_A_overlay.pdf") in pair_map
        assert ("02_First_vs_Latest", "tworev_-_vs_A_overlay.pdf") in pair_map

        # Unmatched should contain solo_- (Single rev) + CN-048 duplicate filename1_A (kept CN-066)
        unm_reasons = [(u.rel_path, u.side, u.reason) for u in scan_both.unmatched]
        assert len(scan_both.unmatched) == 2, f"Expected 2 unmatched (solo + duplicate), got {unm_reasons}"
        assert any("solo_-.pdf" in r[0] and "Single rev" in r[1] for r in unm_reasons)
        assert any("CN-048" in r[0] and "CN-066" in r[2] for r in unm_reasons)

        # 2) Separate 2 folders combined in Revision History mode (Target Folder nested inside parent CN pool!)
        cn_root = os.path.join(tmp, "CN_Pool")
        arch_target = os.path.join(cn_root, "CN-078", "Architural Drawings")
        cn_other = os.path.join(cn_root, "CN-001", "General")
        os.makedirs(arch_target, exist_ok=True)
        os.makedirs(cn_other, exist_ok=True)
        # Target drawing in CN-078 (Rev D) + its older history in CN-001 (Rev -, Rev B)
        _create_multipage_cad_pdf(os.path.join(arch_target, "AED_AR_6606_D.pdf"), [(210, 297)])
        _create_multipage_cad_pdf(os.path.join(cn_other, "AED_AR_6606_-.pdf"), [(210, 297)])
        _create_multipage_cad_pdf(os.path.join(cn_other, "AED_AR_6606_B.pdf"), [(210, 297)])
        # Unrelated contract docs in CN-001 (must be excluded when history_filter_to_dir1=True!)
        _create_multipage_cad_pdf(os.path.join(cn_other, "01 40_Quality Requirements_F.pdf"), [(210, 297)])
        _create_multipage_cad_pdf(os.path.join(cn_other, "01 40_Quality Requirements_G.pdf"), [(210, 297)])

        cfg_scoped = BatchConfig(
            mode="revision_history",
            input_dir_1=arch_target,
            input_dir_2=cn_root,
            output_dir=out_dir,
            history_compare_mode="both",
            history_filter_to_dir1=True,
        )
        scan_scoped = scan_batch_pairs(cfg_scoped)
        assert len(scan_scoped.pairs) == 2, f"Expected only 2 pairs for AED_AR_6606, got {scan_scoped.pairs}"
        assert len(scan_scoped.unmatched) == 0, f"Expected 0 self-duplicates, got {scan_scoped.unmatched}"
        scoped_outs = sorted((p.rel_dir, os.path.basename(p.output_path)) for p in scan_scoped.pairs)
        assert scoped_outs == [
            ("01_Latest_2_Revs", "AED_AR_6606_B_vs_D_overlay.pdf"),
            ("02_First_vs_Latest", "AED_AR_6606_-_vs_D_overlay.pdf"),
        ]

        # When history_filter_to_dir1=False -> includes Quality Requirements too (4 pairs)
        cfg_unscoped = BatchConfig(
            mode="revision_history",
            input_dir_1=arch_target,
            input_dir_2=cn_root,
            output_dir=out_dir,
            history_compare_mode="both",
            history_filter_to_dir1=False,
        )
        assert len(scan_batch_pairs(cfg_unscoped).pairs) == 4

        # Mode 2 nested folder guard: arch_target inside cn_root must NOT pair AED_AR_6606_D with itself!
        cfg_m2_nested = BatchConfig(
            mode="two_folders",
            input_dir_1=arch_target,
            input_dir_2=cn_root,
            output_dir=out_dir,
            ignore_subfolders=True,
        )
        scan_m2_nested = scan_batch_pairs(cfg_m2_nested)
        assert len(scan_m2_nested.pairs) == 1
        assert os.path.abspath(scan_m2_nested.pairs[0].file1_path) != os.path.abspath(scan_m2_nested.pairs[0].file2_path)
        assert os.path.basename(scan_m2_nested.pairs[0].file2_path) == "AED_AR_6606_B.pdf"

        # 3) Headless GUI smoke test for Revision History mode & RAM cache
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        dlg = BatchOverlayDialog(initial_config=cfg_both)
        assert dlg.btn_mode_history.isChecked()
        assert dlg.history_cmp_row_widget.isVisibleTo(dlg)
        assert dlg.chk_history_filter_dir1.isVisibleTo(dlg)
        assert dlg.chk_history_filter_dir1.isChecked()
        assert not dlg.chk_ignore_subfolders.isVisibleTo(dlg)
        assert dlg.tbl_matched.rowCount() == 8
        assert len(dlg._dir_cache) == 1

        # Switch Compare Mode to latest_two -> instant RAM re-match yields 4 pairs!
        dlg.cmb_history_cmp.setCurrentIndex(dlg.cmb_history_cmp.findData("latest_two"))
        app.processEvents()
        assert dlg.tbl_matched.rowCount() == 4
        dlg.close()


def test_layer_xclip_crop_and_export() -> None:
    """Verify non-destructive Layer XCLIP: model serialization, OSNAP filtering, vector/raster export, and GUI Reset/Undo/Redo."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from pdf_overlay.main_window import MainWindow

    with tempfile.TemporaryDirectory() as tmp:
        pdf_path = os.path.join(tmp, "Detail_With_Titleblock.pdf")
        w_mm, h_mm = 200.0, 150.0
        w_pt, h_pt = w_mm * PT_PER_MM, h_mm * PT_PER_MM

        # Create PDF with Drawing Box A (left: 20..80mm, 20..80mm) and Titleblock Box B (right: 130..190mm, 90..140mm)
        doc = fitz.open()
        page = doc.new_page(width=w_pt, height=h_pt)
        sh = page.new_shape()
        sh.draw_rect(fitz.Rect(20 * PT_PER_MM, 20 * PT_PER_MM, 80 * PT_PER_MM, 80 * PT_PER_MM))
        sh.finish(color=(0, 0, 0), fill=(0, 0, 0), width=1.5)
        sh.draw_rect(fitz.Rect(130 * PT_PER_MM, 90 * PT_PER_MM, 190 * PT_PER_MM, 140 * PT_PER_MM))
        sh.finish(color=(0, 0, 0), fill=(0, 0, 0), width=1.5)
        sh.commit()
        doc.save(pdf_path)
        doc.close()

        # 1. Model geometry & serialization round-trip
        layer = LayerModel(
            id="xclip_l1",
            file_path=pdf_path,
            base_name="Detail_With_Titleblock.pdf",
            layer_name="Detail_Plan",
            page_num=0,
            page_count=1,
            color="#2563eb",
            page_width_pt=w_pt,
            page_height_pt=h_pt,
            is_reference=True,
            dx_mm=10.0,
            dy_mm=5.0,
        )
        assert not layer.has_clip()
        clip_poly = [
            (10.0 * PT_PER_MM, 10.0 * PT_PER_MM),
            (95.0 * PT_PER_MM, 10.0 * PT_PER_MM),
            (95.0 * PT_PER_MM, 95.0 * PT_PER_MM),
            (10.0 * PT_PER_MM, 95.0 * PT_PER_MM),
        ]
        layer.clip_polygon = list(clip_poly)
        layer.clip_is_rect = True
        assert layer.has_clip()
        assert layer.point_in_clip_local(50.0 * PT_PER_MM, 50.0 * PT_PER_MM)
        assert not layer.point_in_clip_local(160.0 * PT_PER_MM, 115.0 * PT_PER_MM)

        restored = LayerModel.from_dict(layer.to_dict())
        assert restored.has_clip()
        assert restored.clip_is_rect is True
        assert len(restored.clip_polygon) == 4
        assert abs(restored.clip_polygon[2][0] - 95.0 * PT_PER_MM) < 1e-4

        # Backward compatibility when clip keys are absent
        legacy_d = layer.to_dict()
        legacy_d.pop("clip_polygon", None)
        legacy_d.pop("clip_is_rect", None)
        legacy_layer = LayerModel.from_dict(legacy_d)
        assert not legacy_layer.has_clip()

        # 2. OSNAP filtering: snaps inside clip (Box A corner), ignores outside clip (Box B corner)
        doc_mgr = PDFDocumentManager()
        try:
            doc_mgr.get_vector_index(pdf_path, 0)
            in_sx, in_sy = layer.local_to_sheet(20.0 * PT_PER_MM, 20.0 * PT_PER_MM, 100.0)
            out_sx, out_sy = layer.local_to_sheet(130.0 * PT_PER_MM, 90.0 * PT_PER_MM, 100.0)

            snap_in = find_snap_across_layers(
                in_sx + 1.0,
                in_sy + 1.0,
                radius_sheet_pt=10.0,
                layers=[layer],
                vector_indices=doc_mgr.vector_indices,
                ref_drawing_scale=100.0,
            )
            assert snap_in is not None, "Expected OSNAP hit inside XCLIP region"

            snap_out = find_snap_across_layers(
                out_sx + 1.0,
                out_sy + 1.0,
                radius_sheet_pt=10.0,
                layers=[layer],
                vector_indices=doc_mgr.vector_indices,
                ref_drawing_scale=100.0,
            )
            assert snap_out is None, f"Expected OSNAP to ignore geometry outside XCLIP, got {snap_out}"

            # 3. Export both Vector OCG and Raster OCG and inspect rendered pixels!
            for mode in ("vector_ocg", "raster_ocg"):
                out_pdf = os.path.join(tmp, f"out_{mode}.pdf")
                export_layered_pdf(
                    output_path=out_pdf,
                    layers=[layer],
                    dimensions=[],
                    doc_manager=doc_mgr,
                    export_mode=mode,
                    dpi=150,
                    blend_mode="multiply",
                )
                assert os.path.exists(out_pdf)
                rdoc = fitz.open(out_pdf)
                rpage = rdoc[0]
                mat = fitz.Matrix(2.0, 2.0)  # 144 DPI -> 2 px per pt
                pix = rpage.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)

                # Center of Box A (shifted by dx=10mm, dy=5mm -> 60mm, 55mm) MUST have blue ink
                ax_px = int(round((50.0 + 10.0) * PT_PER_MM * 2.0))
                ay_px = int(round((50.0 + 5.0) * PT_PER_MM * 2.0))
                box_a_min = int(arr[ay_px - 3 : ay_px + 4, ax_px - 3 : ax_px + 4].min())
                assert box_a_min < 180, f"{mode}: Expected inked pixels inside clip Box A, got min={box_a_min}"

                # Center of Box B (shifted by dx=10mm, dy=5mm -> 170mm, 120mm) MUST be clipped to pure white!
                bx_px = int(round((160.0 + 10.0) * PT_PER_MM * 2.0))
                by_px = int(round((115.0 + 5.0) * PT_PER_MM * 2.0))
                box_b_min = int(arr[by_px - 3 : by_px + 4, bx_px - 3 : bx_px + 4].min())
                assert box_b_min >= 252, f"{mode}: Expected pure white outside clip Box B, got min={box_b_min}"
                rdoc.close()
        finally:
            doc_mgr.close_all()

        # 4. Headless GUI test: Crop Rect -> Reset Clip badge visible -> Undo/Redo -> Reset Clip button -> Delete key
        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        win.load_pdf_files([pdf_path])
        assert len(win.layers) == 1
        gui_layer = win.layers[0]
        card = win.layer_panel._cards[gui_layer.id]
        assert not card.clip_sub_wrap.isVisibleTo(card)

        # Commit rectangular XCLIP
        win.canvas._commit_crop_rect((10.0 * PT_PER_MM, 10.0 * PT_PER_MM), (95.0 * PT_PER_MM, 95.0 * PT_PER_MM))
        app.processEvents()
        assert gui_layer.has_clip() and gui_layer.clip_is_rect
        assert card.clip_sub_wrap.isVisibleTo(card)
        assert card.btn_reset_clip.isVisibleTo(card)
        assert win.canvas.selected_clip_layer_id == gui_layer.id
        # Exercise paintEvent with clip path + selection handles
        _ = win.canvas.grab()

        # Undo restores unclipped state
        win.undo()
        app.processEvents()
        assert not gui_layer.has_clip()
        assert not card.clip_sub_wrap.isVisibleTo(card)

        # Redo re-applies clip
        win.redo()
        app.processEvents()
        assert gui_layer.has_clip()
        assert card.clip_sub_wrap.isVisibleTo(card)

        # Clicking sidebar Reset Clip button clears clip cleanly (and is undoable)
        card.btn_reset_clip.click()
        app.processEvents()
        assert not gui_layer.has_clip()
        assert not card.clip_sub_wrap.isVisibleTo(card)

        # Undo brings clip back, then Delete key helper clears it again
        win.undo()
        app.processEvents()
        assert gui_layer.has_clip()
        win.canvas._set_selected_clip(gui_layer.id)
        win.canvas.delete_selected_clip()
        app.processEvents()
        assert not gui_layer.has_clip()
        for t in win._tabs:
            t.is_modified = False
        win.close()


if __name__ == "__main__":
    test_full_pipeline()
    test_ortho_projection_and_snap_priority()
    test_associative_dim_and_nested_ocg()
    test_floating_progress_card_and_icon_assets()
    test_batch_overlay_engine_and_dialog()
    test_batch_smart_match_rules()
    test_batch_revision_history_mode()
    test_layer_xclip_crop_and_export()
    test_gui_smoke()
