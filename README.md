<div align="center">
  <img src="assets/app_icon.png" alt="PDFOverlay Logo" width="88" height="88" />
  <h1>PDF Architectural Drawing Overlay Tool</h1>
  <p>
    <strong>Windows Portable Desktop App (<code>.exe</code>) for CAD / Architectural / Structural / MEP PDF Comparison &amp; Batch Overlay</strong>
  </p>
  <p>
    <a href="#tiếng-việt">🇻🇳 Tiếng Việt</a> &nbsp;|&nbsp;
    <a href="#english">🇬🇧 English</a> &nbsp;|&nbsp;
    <a href="https://github.com/t2narch-hub/PDFOverlay/releases/tag/latest">⬇️ Download Latest Windows EXE</a>
  </p>
</div>

---

<a id="tiếng-việt"></a>
## 🇻🇳 Tiếng Việt

Ứng dụng desktop Windows portable (`.exe`) dùng để **chồng bản vẽ kiến trúc / kết cấu / MEP** từ nhiều file PDF, căn chỉnh trục chính xác bằng bắt điểm vector (**OSNAP**), quy đổi tỉ lệ giữa các bản vẽ khác tỉ lệ, đo **Dim liên kết theo layer**, **Batch Overlay hàng loạt 1.000+ cặp bản vẽ**, và xuất ra file PDF có **Layer (OCG) bật/tắt độc lập** mở chuẩn trên PDF-XChange Editor, Adobe Acrobat, Foxit, Bluebeam...

### 1. Chạy nhanh (Windows Portable EXE)
- Tải file **`PDFOverlayTool.exe`** mới nhất tại trang [**Releases (latest)**](https://github.com/t2narch-hub/PDFOverlay/releases/tag/latest) và chạy trực tiếp.
- Không cần cài Python hay thư viện bổ sung — chạy độc lập trên Windows 64-bit.

### 2. Tính năng chính

1. **Chồng nhiều bản vẽ PDF (Multi-Layer Overlay) + Chọn trang Thumbnail**:
   - Hỗ trợ kéo-thả nhiều PDF hoặc mở nhiều dự án cùng lúc trên giao diện **đa Tab** (kiểu Chrome).
   - PDF nhiều trang tự mở **Thumbnail Page Picker** (hiển thị khổ giấy `mm` / `A1/A3...`, chọn nhiều trang bằng `Ctrl`/`Shift`).
   - Đổi màu từng layer (`Recolor` hoặc giữ màu gốc `Orig`), độ mờ (`Opacity`), hòa trộn **Multiply / Darken**, làm rõ nét mảnh **Enhance thin lines**, xoay `90°`, lật ngang/dọc (`Flip H / Flip V`).

2. **Batch Overlay hàng loạt (1.000+ cặp bản vẽ PDF — chạy nền đa nhân)**:
   - Mở bằng nút **Batch Overlay** trên thanh công cụ (`Ctrl+Shift+B`), hỗ trợ **quét thư mục chạy nền + RAM cache** giúp đổi quy tắc khớp tức thì kể cả trên kho dự án 40.000+ file (Autodesk Desktop Connector / OneDrive).
   - Hỗ trợ **3 chế độ ghép cặp**:
     - **1 Folder (`_A / _B`)**: ghép theo hậu tố tùy chỉnh (mặc định `_A` / `_B`, ví dụ `A101_A.pdf` + `A101_B.pdf` → `A101_overlay.pdf`).
     - **2 Folders (Smart Match)** với **4 quy tắc khớp tên (`Match Rule`)**:
       - **Smart Recognize Revision (mặc định)**: tự nhận diện và xếp thứ tự hậu tố revision AEC / Aconex / ACC / BIM360 / ISO 19650 (`_-`, `_0.._99`, `_A.._Z`, `_R01`, `-RevA`, `[2]`, `(Rev2)`, `_C01`...), tự chọn bản mới nhất nếu 1 folder có nhiều revision và chống ghép nhầm.
       - **Cut Before Delimiter**: cắt lấy mã bản vẽ trước ký tự phân tách (ví dụ `_` hoặc ` - `).
       - **First N Characters**: khớp theo `N` ký tự đầu cố định của mã bản vẽ.
       - **Exact Filename**: khớp tên giống hệt 100%.
       - Kèm tùy chọn **Ignore subfolder paths** (khớp xuyên thư mục con) và nút **`⇄ Swap`**.
     - **Revision History (Auto Compare)**: quét **1 folder dự án tổng** (hoặc gộp thêm **Extra Folder** chứa các đợt cập nhật), tự gom chuỗi lịch sử revision của từng bản vẽ (ví dụ `_-`, `_A`, `_B`, `_C`, `_D`, `_E`) và tự xuất:
       - **Latest 2 Revisions** (`filename_D_vs_E_overlay.pdf`, `filename3_B_vs_E_overlay.pdf`)
       - **First vs Latest Revision** (`filename_-_vs_E_overlay.pdf`)
       - Hoặc **Both** — xuất cùng lúc cả 2 bộ vào 2 thư mục con `01_Latest_2_Revs/` và `02_First_vs_Latest/`, tự lọc trùng cùng revision ở nhiều folder `CN` khác nhau (ưu tiên bản mới hơn).
   - Hỗ trợ **PDF nhiều trang** (ghép từng trang vào 1 file đa trang dùng chung 2 OCG), tự động **Fit Page-to-Page**, chạy nền đa nhân CPU, có **Skip/Resume**, hiển thị **Floating Progress Card** (Elapsed, ETA, Cancel), và tự xuất báo cáo **`batch_overlay_report.txt`**.

3. **Quy đổi tỉ lệ (`Drawing Scale 1:N`) & Bắt điểm Vector (OSNAP)**:
   - Chọn 1 bản vẽ làm **Reference Sheet (`REF`)**; tự quy đổi tỉ lệ giữa `1:10` – `1:1000`, hỗ trợ `Fine %` và xoay `∠ (°)`.
   - Bắt điểm trực tiếp lên hình học vector PDF: **Giao điểm (`INT`)**, **Đầu mút (`END`)**, **Trung điểm (`MID`)**, **Đường trục (`AXIS`)**.
   - Căn chỉnh siêu nhanh: **1-Point Align (`1`)**, **Axis X / Y (`X` / `Y`)**, **2-Point Align (`2`)**, kéo trực tiếp (`M` / `Alt+Kéo`), dịch từng bước bằng phím mũi tên (`0.5 mm`, `Ctrl` = `0.1 mm`, `Shift` = `5 mm`), hỗ trợ **Undo / Redo (`Ctrl+Z` / `Ctrl+Y`)**.

4. **Đo Dim liên kết theo Layer & Quick Text**:
   - **Distance (`D`)**, **Perimeter (`P`)**, **Area (`A`)**, **Quick Text (`T`)**, **Calibrate Scale (`C`)**.
   - **Associative Dim**: đường Dim bắt điểm trên Layer PDF nào sẽ **tự di chuyển và ẩn/hiện theo đúng Layer đó**, đồng thời tạo **layer con (`<Tên Layer> - Dim`)** ngay dưới Layer PDF ở thanh bên trái và trong cấu trúc OCG khi xuất PDF.
   - Khóa thao tác kéo trượt nhầm cả khối Dim (chỉ trượt vuông góc offset hoặc kéo handle đầu mút).

5. **Xuất PDF chuẩn Layer (OCG) sạch sẽ & Thẻ tiến trình nổi**:
   - Xóa sạch toàn bộ layer CAD cũ, gom mỗi PDF thành **đúng 1 OCG bật/tắt độc lập** (chọn **Vector OCG** hoặc **Raster OCG 200–450 DPI** siêu nhẹ).
   - **Floating Progress Card**: hiển thị tiến trình, thời gian đã chạy (`Elapsed`), ước tính thời gian còn lại (`Est.`), và nút `Cancel` khi mở file, xuất PDF hoặc chạy Batch Overlay.
   - Lưu/Mở lại dự án dạng **`.pdfovl`**.

---

<a id="english"></a>
## 🇬🇧 English

A standalone portable Windows desktop application (`.exe`) for **architectural, structural, and MEP PDF drawing overlay & comparison**. Features vector **OSNAP** alignment, multi-scale normalization, **layer-linked associative dimensions**, **multi-core Batch Overlay for 1,000+ drawing pairs**, and clean toggleable **PDF Layers (OCG)** compatible with PDF-XChange Editor, Adobe Acrobat, Foxit, and Bluebeam.

### 1. Quick Start (Portable Windows EXE)
- Download the latest **`PDFOverlayTool.exe`** from [**Releases (latest)**](https://github.com/t2narch-hub/PDFOverlay/releases/tag/latest) and double-click to run.
- Zero external dependencies — no Python installation required on Windows 64-bit.

### 2. Key Features

1. **Multi-Layer PDF Overlay & Multi-Tab Workspace**:
   - Drag-and-drop multiple PDFs or work on multiple overlay projects simultaneously in Chrome-style tabs.
   - Multi-page PDFs open a **Thumbnail Page Picker** showing sheet dimensions (`mm` / `A1`, `A3`, etc.) with `Ctrl`/`Shift` multi-select.
   - Per-layer tinting (`Recolor`) or preserve original colors (`Orig`), opacity, **Multiply / Darken** blending, **Enhance thin lines**, `90°` rotation, and horizontal/vertical flip (`Flip H / Flip V`).

2. **Multi-Core Batch Overlay (1,000+ PDF Drawing Pairs)**:
   - Launch from the **Batch Overlay** toolbar button (`Ctrl+Shift+B`), featuring **non-blocking background scanning + RAM caching** for instant re-matching across 40,000+ file project trees (Autodesk Desktop Connector / OneDrive).
   - Supports **3 pairing modes**:
     - **1 Folder (`_A / _B`)**: pairs files by custom suffixes (default `_A` / `_B`, e.g., `A101_A.pdf` + `A101_B.pdf` → `A101_overlay.pdf`).
     - **2 Folders (Smart Match)** with **4 configurable `Match Rules`**:
       - **Smart Recognize Revision (Default)**: detects and naturally orders AEC/Aconex/ACC/ISO 19650 revisions (`_-`, `_0.._99`, `_A.._Z`, `_R01`, `-RevA`, `[2]`, `(Rev2)`, `_C01`), auto-selecting the newest revision when duplicates exist with same-folder distinct-sheet protection.
       - **Cut Before Delimiter**: extracts the drawing number before a custom delimiter (e.g., `_` or ` - `).
       - **First N Characters**: matches fixed-length drawing numbers.
       - **Exact Filename**: strict 100% identical filename match.
       - Includes **Ignore subfolder paths** and one-click **`⇄ Swap`**.
     - **Revision History (Auto Compare)**: scans **1 project root folder** (or combines a **Baseline + Extra Updates folder**), builds each drawing's revision timeline (`_- → _A → _B → ... → _E`), deduplicates repeated copies across CN folders (keeping newer folder/mtime), and automatically exports:
       - **Latest 2 Revisions** (`filename_D_vs_E_overlay.pdf`, `filename3_B_vs_E_overlay.pdf`)
       - **First vs Latest Revision** (`filename_-_vs_E_overlay.pdf`)
       - Or **Both** in a single run into `01_Latest_2_Revs/` and `02_First_vs_Latest/`.
   - Supports **multi-page PDFs** (paired page-by-page into 1 multi-page PDF with 2 shared OCGs), auto **Fit Page-to-Page**, background multi-core `ProcessPoolExecutor`, default **Skip / Resume**, live **Floating Progress Card** (Elapsed / ETA / Cancel), and automatic **`batch_overlay_report.txt`**.

3. **Drawing Scale Normalization (`1:N`) & Vector OSNAP Alignment**:
   - Designate any sheet as the **Reference Sheet (`REF`)**; normalize mismatched scales (`1:10` – `1:1000`), `Fine %` scaling, and rotation.
   - Vector geometry snapping: **Intersection (`INT`)**, **Endpoint (`END`)**, **Midpoint (`MID`)**, and **Axis (`AXIS`)**.
   - Fast alignment tools: **1-Point (`1`)**, **Axis X / Y (`X` / `Y`)**, **2-Point (`2`)**, direct drag (`M` / `Alt+Drag`), keyboard nudging (`0.5 mm`, `Ctrl` = `0.1 mm`, `Shift` = `5 mm`), and full **Undo / Redo (`Ctrl+Z` / `Ctrl+Y`)**.

4. **Layer-Linked Associative Dimensions & Quick Text**:
   - **Distance (`D`)**, **Perimeter (`P`)**, **Area (`A`)**, **Quick Text (`T`)**, and **2-Point Scale Calibration (`C`)**.
   - Dimensions snapped to a PDF layer **move and toggle visibility automatically with that layer**, appearing as a nested child **`<Layer> - Dim`** sub-layer in both the sidebar and exported PDF OCG hierarchy.
   - Locked accidental dim body dragging (distance dims slide cleanly along their perpendicular offset; edit endpoints via square handles).

5. **Clean Layered PDF Export (OCG) & Floating Progress Card**:
   - Strips all messy source CAD layers and merges each source PDF into **1 clean toggleable OCG layer** in **Vector OCG** or lightweight **Raster OCG (200–450 DPI, 16-shade Indexed PNG)**.
   - Non-blocking **Floating Progress Card** showing progress %, Elapsed time, smoothed ETA, and cooperative cancellation.
   - Save and reopen overlay workspaces as **`.pdfovl`** project files.

---

### Keyboard Shortcuts / Phím tắt nhanh

| Shortcut | Action (EN) | Chức năng (VI) |
|---|---|---|
| `Ctrl+O` | Add PDF files | Thêm file PDF |
| `Ctrl+E` | Export Layered PDF | Xuất file PDF nhiều Layer (OCG) |
| `Ctrl+Shift+B` | Open Batch Overlay | Mở công cụ Batch Overlay hàng loạt |
| `Ctrl+S` / `Ctrl+Shift+O` | Save / Open `.pdfovl` project | Lưu / Mở dự án `.pdfovl` |
| `Ctrl+T` / `Ctrl+W` | New / Close project tab | Mở tab mới / Đóng tab |
| `V` / `M` | Select & Pan / Move active layer | Chọn & Di chuyển khung / Di chuyển layer |
| `1` / `X` / `Y` / `2` | 1-Pt / Axis X / Axis Y / 2-Pt Align | Căn chỉnh 1 điểm / Trục X / Trục Y / 2 điểm |
| `D` / `P` / `A` / `T` / `C` | Dim / Perimeter / Area / Text / Calibrate | Đo khoảng cách / Chu vi / Diện tích / Chữ / Hiệu chuẩn tỉ lệ |
| `F` / `Ctrl+1` | Zoom Fit / Zoom 100% | Phóng vừa khung giấy / 100% |
| `Arrows` (`Ctrl` / `Shift`) | Nudge active layer (`0.5` / `0.1` / `5 mm`) | Dịch chuyển tinh layer đang chọn |
| `Ctrl+Z` / `Ctrl+Y` | Undo / Redo | Hoàn tác / Làm lại |

---

### Run & Build from Source / Chạy & Đóng gói từ mã nguồn

```bash
# Install dependencies (Python 3.12+)
pip install -r requirements.txt

# Run the desktop app
python main.py

# Run automated test suite
pytest -v

# Build standalone Windows portable EXE (Windows)
build_exe.bat
```

### Repository Structure / Cấu trúc mã nguồn

```text
PDFOverlay/
├── main.py                       # Application entry point & freeze_support()
├── requirements.txt              # Python dependencies (PySide6, PyMuPDF, NumPy, Pillow)
├── build_exe.bat                 # Local Windows PyInstaller build script
├── assets/                       # App icon (.ico/.png) & UI assets
├── pdf_overlay/
│   ├── models.py                 # LayerModel, DimensionItem, TextNoteItem, transform math
│   ├── vector_snap.py            # PDF vector extraction & spatial hash OSNAP
│   ├── pdf_engine.py             # Rendering, NumPy recoloring, thin-line boost
│   ├── pdf_exporter.py           # Vector/Raster OCG export, nested Dim OCG, multi-page pair export
│   ├── batch_engine.py           # Batch pairing (1-folder suffix & 2-folder Smart Match) + report
│   ├── batch_dialog.py           # Batch Overlay dialog & multi-core ProcessPoolExecutor worker
│   ├── page_picker_dialog.py     # Multi-page PDF thumbnail picker
│   ├── layer_panel.py            # Left sidebar layer tree & nested Dim sub-layers
│   ├── canvas_view.py            # Interactive canvas (Zoom/Pan/Blend/Align/OSNAP/Dim)
│   ├── ui_widgets.py             # FloatingProgressCard, ChromeTabBar, Fluent widgets
│   └── main_window.py            # MainWindow, toolbars, tabs, Undo/Redo, export & batch orchestration
└── tests/
    └── test_engine.py            # Automated tests (OSNAP, nested OCG, Batch Overlay, GUI)
```

---

## License

This project is licensed under the [MIT License](LICENSE).
