# Build a single-file Windows executable for MK87 Pro Configurator
$ErrorActionPreference = "Stop"

.\.venv\Scripts\pyinstaller.exe `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "MK87Pro-Configurator" `
    --exclude-module PySide6.QtWebEngineCore `
    --exclude-module PySide6.QtWebEngineWidgets `
    --exclude-module PySide6.QtWebEngineQuick `
    --exclude-module PySide6.Qt3DCore `
    --exclude-module PySide6.Qt3DRender `
    --exclude-module PySide6.QtQuick `
    --exclude-module PySide6.QtQml `
    --exclude-module PySide6.QtPdf `
    --exclude-module PySide6.QtMultimedia `
    --exclude-module PySide6.QtSql `
    app.py

Write-Host "Built: dist\MK87Pro-Configurator.exe"
