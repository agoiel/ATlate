@echo off
cd /d "%~dp0"
rem Build the program into an exe. Result: dist\ATlate\ATlate.exe

if exist ".venv\installed.ok" goto build
echo Run run.bat once first: it installs everything needed.
pause
exit /b 1

:build
echo Installing PyInstaller...
".venv\Scripts\python.exe" -m pip install -r requirements-build.txt
if errorlevel 1 goto fail

rem FriBiDi: proper Arabic and Thai text layout in Studio. Needs MSYS2 (https://www.msys2.org);
rem without it the build still works, Studio then uses simple text layout.
if not exist "libs\libfribidi-0.dll" if exist "C:\msys64\usr\bin\bash.exe" powershell -NoProfile -ExecutionPolicy Bypass -File tools\get_fribidi.ps1

rem TinyASR (Telegram): fast offline speech recognition in Voice to chat. Needs Rust (https://rustup.rs);
rem without it the build still works, Voice to chat then uses Whisper.
if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
if not exist "libs\tinyasr.dll" (
    where cargo >nul 2>nul && powershell -NoProfile -ExecutionPolicy Bypass -File tools\get_tinyasr.ps1
)

set LIBS=
if exist "libs\*.dll" set LIBS=--add-data "libs;libs"
if not exist "libs\libfribidi-0.dll" echo Note: FriBiDi not found - Arabic and Thai text in Studio will use simple layout.
if not exist "libs\tinyasr.dll" echo Note: TinyASR not found - needs Rust/cargo; Voice to chat will use Whisper only.

echo.
echo Building exe, this takes 1-3 minutes...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --name ATlate --icon icon.ico --add-data "icon.png;." %LIBS% --collect-all winrt --collect-data pyphen --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 --hidden-import segno --collect-data faster_whisper --collect-binaries ctranslate2 --collect-binaries onnxruntime --exclude-module av --exclude-module hf_xet --exclude-module pandas --exclude-module torch --exclude-module torchvision --exclude-module easyocr main.py
if errorlevel 1 goto fail

xcopy /E /I /Y "glossaries" "dist\ATlate\glossaries" >nul
if exist "fonts" xcopy /E /I /Y "fonts" "dist\ATlate\fonts" >nul

echo.
echo DONE. The program is in the folder dist\ATlate
echo Run ATlate.exe. You can move or copy this whole folder anywhere.
explorer "dist\ATlate"
pause
exit /b 0

:fail
echo.
echo ERROR: build failed. Copy the messages above and send them.
pause
exit /b 1
