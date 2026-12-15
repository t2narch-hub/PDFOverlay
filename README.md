# PDF Architectural Drawing Overlay Tool (Windows Portable Desktop App)

Ứng dụng desktop Windows portable (`.exe`) dùng để chồng bản vẽ kiến trúc / kết cấu / MEP từ nhiều file PDF (3+ file), căn chỉnh trục chính xác bằng bắt điểm vector (OSNAP), quy đổi tỉ lệ giữa các bản vẽ khác tỉ lệ, đo Dim kiểu PDF-XChange Editor và xuất ra file PDF có **Layer (OCG) bật/tắt độc lập** mở được trên mọi phần mềm đọc PDF (PDF-XChange Editor, Adobe Acrobat, Foxit, Bluebeam...).

---

## Chạy nhanh (Portable EXE)

Chạy trực tiếp file:
`dist\PDFOverlayTool.exe`

Không cần cài Python hay thư viện bổ sung — có thể copy file `.exe` sang bất kỳ máy Windows 64-bit nào để dùng ngay.

---

## Tính năng chính

1. **Chồng nhiều bản vẽ PDF (Multi-Layer Overlay) + Chọn trang Thumbnail**:
   - Hỗ trợ kéo-thả hoặc chọn nhiều file PDF cùng lúc.
   - PDF nhiều trang sẽ tự mở hộp thoại **Thumbnail Page Picker** (hiển thị sẵn kích thước khổ giấy `mm` / `A1/A3...`, chọn 1 trang, giữ `Ctrl`/`Shift` chọn nhiều trang, double-click để chọn nhanh).
   - Đổi màu từng layer (`Recolor` hoặc giữ màu gốc `Orig`), chỉnh độ mờ (`Opacity`), chế độ hòa trộn **Multiply / Darken**, và **Enhance thin lines** (làm rõ nét mảnh CAD).

2. **Quy đổi tỉ lệ từng Layer (`Drawing Scale 1:N`)**:
   - Chọn 1 bản vẽ làm **Reference Sheet (`REF`)** (quyết định khổ giấy xuất và tỉ lệ gốc, ví dụ `1:100`).
   - Chọn tỉ lệ bản vẽ cho từng layer nhập vào (`1:10`, `1:20`, `1:25`, `1:50`, `1:75`, `1:100`, `1:150`, `1:200`, `1:500`, `1:1000` hoặc nhập tự do) — phần mềm tự quy đổi tỉ lệ về khớp với bản vẽ gốc (ví dụ `1:50` chồng lên `1:100` tự nhân `0.500×`; `1:200` lên `1:100` tự nhân `2.000×`).
   - Hỗ trợ tinh chỉnh `Fine %` (cho trường hợp in Fit-to-Page hoặc A3↔A1) và xoay `∠ (°)`.

3. **Bắt điểm Vector (OSNAP) & Công cụ Align nhanh**:
   - Tự động đọc hình học vector từ PDF để bắt điểm chính xác: **Giao điểm (`INT`)**, **Đầu mút (`END`)**, **Trung điểm (`MID`)**, **Đường trục (`AXIS`)**.
   - **1-Point Align (`1`)**: Chọn 1 điểm trên layer đang chọn → chọn điểm đích trên bản vẽ gốc.
   - **Axis-to-Axis Align (`X` / `Y`)**: Click trực tiếp lên đường trục đứng/ngang trên layer đang chọn → click đường trục tương ứng trên bản vẽ gốc để khớp trục X hoặc Y tức thì.
   - **2-Point Align (`2`)**: Chọn 2 điểm trên layer đang chọn → 2 điểm trên bản vẽ gốc để tự động khớp **Vị trí + Tỉ lệ (`Scale`) + Xoay (`Rot` tùy chọn)**.
   - **Di chuyển & tinh chỉnh**: Kéo trực tiếp (`M` hoặc `Alt+Kéo`), hoặc dùng phím mũi tên (`0.5 mm`, `Ctrl+Mũi tên = 0.1 mm`, `Shift+Mũi tên = 5 mm`), có **Undo/Redo (`Ctrl+Z` / `Ctrl+Y`)**.

4. **Công cụ Dim giống PDF-XChange Editor**:
   - **Distance Dim (`D`)**: Click điểm 1 → điểm 2 (giữ `Shift` để khóa góc 0°/45°/90°) → kéo vuông góc để đặt đường dim (có đường gióng, gạch chéo kiến trúc `/` hoặc mũi tên `↔`, nhãn kích thước có nền trắng dễ đọc).
   - **Perimeter Dim (`P`)**: Đo chu vi đa đoạn.
   - **Area Dim (`A`)**: Đo diện tích đa giác (`m²`).
   - **Calibrate Scale (`C`)**: Click 2 điểm đã biết kích thước thật để chuẩn hóa tỉ lệ đo hoặc tỉ lệ layer.
   - Tùy chọn đơn vị (`mm`, `cm`, `m`), kiểu đầu mũi tên/tick, cỡ chữ, màu sắc.

5. **Xuất PDF chuẩn Layer (OCG) tương thích mọi phần mềm đọc PDF**:
   - **Xóa sạch toàn bộ các layer CAD/OCG cũ** nằm trong từng file PDF nhập vào.
   - Gộp mỗi file PDF thành **đúng 1 Layer (OCG) độc lập** mang tên gọn gàng (chỉnh sửa tên trực tiếp trên từng card layer).
   - Hỗ trợ 2 chế độ xuất:
     - **Raster OCG (300–450 DPI)**: Rasterize toàn bộ nét về 1 định dạng đồng nhất siêu nét trên từng layer riêng + hòa trộn Multiply/Darken chuẩn PDF.
     - **Vector OCG**: Giữ nguyên nét vector phóng to không vỡ, vẫn xóa sạch layer cũ và gom về 1 layer bật/tắt duy nhất cho mỗi PDF.
   - Toàn bộ đường **Dim** được xuất ra 1 layer riêng tên **`Dimensions`** để bật/tắt độc lập trong PDF-XChange Editor / Adobe Acrobat / Foxit / Bluebeam.

6. **Lưu & Mở lại dự án (`.pdfovl`)**:
   - Lưu lại danh sách file, tỉ lệ, tọa độ căn chỉnh, màu sắc và toàn bộ đường Dim để tiếp tục chỉnh sửa sau này.

---

## Cấu trúc mã nguồn

```text
PDF Overlay/
├── main.py                       # Entry point ứng dụng
├── requirements.txt              # Danh sách thư viện Python
├── build_exe.bat                 # Script tự động đóng gói lại file .exe portable
├── README.md                     # Tài liệu hướng dẫn
├── pdf_overlay/
│   ├── models.py                 # LayerModel, DimensionItem, toán học tọa độ/tỉ lệ
│   ├── vector_snap.py            # Trích xuất vector PDF & spatial hash OSNAP
│   ├── pdf_engine.py             # Render PDF, tô màu NumPy, tăng nét mảnh
│   ├── pdf_exporter.py           # Xuất PDF chuẩn OCG (Raster 300-450 DPI & Vector) + Dim OCG
│   ├── page_picker_dialog.py     # Hộp thoại chọn trang thumbnail cho PDF nhiều trang
│   ├── layer_panel.py            # Thanh quản lý Layer bên trái
│   ├── canvas_view.py            # Canvas tương tác Zoom/Pan/Multiply/Align/Dim/OSNAP
│   └── main_window.py            # Cửa sổ chính, Toolbar, Undo/Redo, Save/Load Project
├── tests/
│   └── test_engine.py            # Kiểm thử tự động OSNAP, tỉ lệ, OCG bật/tắt và GUI
└── dist/
    └── PDFOverlayTool.exe        # Ứng dụng Windows portable chạy độc lập
```
