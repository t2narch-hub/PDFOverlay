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


if __name__ == "__main__":
    test_full_pipeline()
    test_gui_smoke()
