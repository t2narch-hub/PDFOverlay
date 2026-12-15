@echo off
setlocal
set VENV_PY=C:\Users\tutha\.venvs\pdf_overlay\Scripts\python.exe
set PROJECT_DIR=%~dp0
set WORK_DIR=%TEMP%\pdf_overlay_build

if not exist "%VENV_PY%" (
    echo Virtual environment not found at %VENV_PY%
    echo Creating venv and installing requirements...
    python -m venv "C:\Users\tutha\.venvs\pdf_overlay"
    "C:\Users\tutha\.venvs\pdf_overlay\Scripts\pip.exe" install -r "%PROJECT_DIR%requirements.txt"
)

echo Building standalone portable PDFOverlayTool.exe...
"%VENV_PY%" -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --windowed ^
    --name "PDFOverlayTool" ^
    --icon "%PROJECT_DIR%assets\app_icon.ico" ^
    --add-data "%PROJECT_DIR%assets;assets" ^
    --distpath "%PROJECT_DIR%dist" ^
    --workpath "%WORK_DIR%\build" ^
    --specpath "%WORK_DIR%" ^
    --exclude-module PySide6.QtWebEngineCore ^
    --exclude-module PySide6.QtWebEngineWidgets ^
    --exclude-module PySide6.QtWebEngineQuick ^
    --exclude-module PySide6.QtQuick ^
    --exclude-module PySide6.QtQuickWidgets ^
    --exclude-module PySide6.QtQml ^
    --exclude-module PySide6.Qt3DCore ^
    --exclude-module PySide6.Qt3DRender ^
    --exclude-module PySide6.Qt3DInput ^
    --exclude-module PySide6.Qt3DLogic ^
    --exclude-module PySide6.Qt3DExtras ^
    --exclude-module PySide6.QtMultimedia ^
    --exclude-module PySide6.QtMultimediaWidgets ^
    --exclude-module PySide6.QtPdf ^
    --exclude-module PySide6.QtPdfWidgets ^
    --exclude-module PySide6.QtSql ^
    --exclude-module PySide6.QtCharts ^
    --exclude-module PySide6.QtDataVisualization ^
    --exclude-module PySide6.QtBluetooth ^
    --exclude-module PySide6.QtNfc ^
    --exclude-module PySide6.QtPositioning ^
    --exclude-module PySide6.QtSensors ^
    --exclude-module PySide6.QtSerialPort ^
    --exclude-module PySide6.QtWebSockets ^
    --exclude-module PySide6.QtTest ^
    --exclude-module onnxruntime ^
    --exclude-module networkx ^
    --exclude-module pymupdf_layout ^
    --exclude-module pymupdf4llm ^
    --exclude-module tkinter ^
    "%PROJECT_DIR%main.py"

if %ERRORLEVEL% NEQ 0 (
    echo Build FAILED!
    exit /b %ERRORLEVEL%
)
"%VENV_PY%" -c "import ctypes; s = ctypes.windll.shell32; s.SHChangeNotify(0x00002000, 0x0005, r'%PROJECT_DIR%dist\PDFOverlayTool.exe', None); s.SHChangeNotify(0x08000000, 0x0000, None, None)"
echo.
echo Build SUCCESS! Portable EXE saved at:
echo %PROJECT_DIR%dist\PDFOverlayTool.exe
endlocal
