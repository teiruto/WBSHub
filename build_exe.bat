@echo off
setlocal
pushd "%~dp0" || exit /b 1

rem PyInstaller is only needed when building the Windows executable.
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo Install PyInstaller with: python -m pip install pyinstaller
    popd
    exit /b 1
)

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name WBSHub --version-file windows_version_info.txt --add-data "wbshub/schema.sql;wbshub" --add-data "LICENSE;." WBSHub.pyw
set "BUILD_EXIT=%ERRORLEVEL%"

popd
exit /b %BUILD_EXIT%
