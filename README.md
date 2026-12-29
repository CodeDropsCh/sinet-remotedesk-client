# SiNet RemoteDesk Client (Open Source)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6.svg)](#building-the-executable)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](#requirements)

**SiNet RemoteDesk Client** is an open-source, lightweight remote desktop and technical support client for Windows, developed and maintained by **Tiago de Mello Britto** ([CodeDropsCh](https://github.com/CodeDropsCh)).

It provides fast WebSocket screen streaming, bidirectional clipboard synchronization, file transfer, optional Windows Service elevation for UAC prompts, and UI accessibility inspection — distributed as a standalone Windows executable (`RemoteDesk_Cliente.exe`).

---

## Features

- **Low-latency screen streaming** with keyframe & delta updates over WebSocket (`ws://` / `wss://`).
- **Keyboard & mouse remote control** using native Win32 APIs with fallback support.
- **Bidirectional clipboard sync** (`win_clipboard_sync.py`) for text, images, and files.
- **Optional elevated Windows Service mode** (`win_service_uac.py`) enabling technicians to assist through Windows UAC dialogs with explicit user consent.
- **UI Accessibility Inspector** (`ai_ui_inspector.py`) for low-bandwidth structured diagnostics.
- **Per-session random access ID and password** + configurable relay server via `REMOTEDESK_SERVER` environment variable or `config.json`.
- **System tray integration** (`pystray`) with clean start/stop controls and user visibility at all times.

---

## Project Structure

```text
RemoteDeskClient/
├── src/
│   ├── client_app.py            # Main remote desktop client GUI & WebSocket engine
│   ├── win_service_uac.py       # Optional Windows Service & Win32 input helpers
│   ├── win_clipboard_sync.py    # Bidirectional Windows clipboard synchronization
│   ├── ai_ui_inspector.py       # Windows UI Automation tree inspector
│   ├── RemoteDesk_Cliente.spec  # PyInstaller build specification
│   ├── version_info.txt         # Windows PE version metadata
│   └── rd_icon.ico              # Application icon
├── build_client_exe.bat         # Windows build script (PyInstaller)
├── requirements.txt             # Python dependencies
├── LICENSE                      # MIT License
└── README.md
```

---

## Requirements

- Windows 10 / Windows 11 (64-bit)
- Python 3.12+

Install dependencies:

```powershell
pip install -r requirements.txt
```

---

## Running from Source

```powershell
set REMOTEDESK_SERVER=wss://your-relay-server.example.com/ws
python src\client_app.py
```

---

## Building the Executable

```powershell
build_client_exe.bat
```

The standalone binary is generated at `src\dist\RemoteDesk_Cliente.exe`.

---

## Security & Privacy

- All connections require explicit machine ID and session password (generated locally on the client).
- Elevated service installation is strictly opt-in and requires explicit Windows UAC consent from the local administrator.
- Relay server address is configurable via `REMOTEDESK_SERVER` environment variable or local user configuration.

---

## Maintainer & License

Maintained by **Tiago de Mello Britto** (`CodeDropsCh`).  
Released under the [MIT License](LICENSE).
