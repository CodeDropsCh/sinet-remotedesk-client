@echo off
title Build RemoteDesk_Cliente.exe (Open Source)
cd /d "%~dp0src"
python -m pip install -r ..\requirements.txt
pyinstaller --noconfirm --clean --noupx --onefile --windowed --version-file version_info.txt --exclude-module comtypes --exclude-module pywinauto --exclude-module psutil --hidden-import pystray._win32 --name "RemoteDesk_Cliente" client_app.py
echo.
echo Executable generated at: %~dp0src\dist\RemoteDesk_Cliente.exe
pause
