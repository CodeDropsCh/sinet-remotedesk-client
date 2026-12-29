import os
import io
import sys
import json
import time
import ctypes

# CRITICO: Ativar Per-Monitor DPI Awareness V2 ANTES de importar mss/pyautogui/tkinter!
# Impede que o Windows com zoom 125%/150%/175% corte a parte direita/inferior da tela capturada!
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
import base64
import ssl
import struct
import random
import string
import socket
import getpass
import hashlib
import asyncio
import platform
import shutil
import tempfile
import subprocess
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import messagebox
from pathlib import Path

import aiohttp
import mss
import pyautogui
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageGrab, ImageTk
import win_service_uac as wsu
import win_clipboard_sync as wcs
import ai_ui_inspector as aui

CLIENT_VERSION = "1.6.2"
AUTO_UPDATE_HOURS = 24
DELTA_MAGIC = 0xFFFFFFFF
_THREAD_LOCAL = threading.local()
_SINGLE_MUTEX_HANDLE = None

try:
    import pystray
except ImportError:
    pystray = None

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0

CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / "RemoteDeskClient"
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = CONFIG_DIR / "config.json"

INSTALL_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SiNetRemoteDesk"
INSTALL_EXE = INSTALL_DIR / "RemoteDesk_Cliente.exe"
STARTUP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
STARTUP_LNK = STARTUP_DIR / "SiNet RemoteDesk.lnk"
DESKTOP_LNK = Path.home() / "Desktop" / "SiNet RemoteDesk.lnk"

DEFAULT_SERVER_URL = os.environ.get("REMOTEDESK_SERVER", "ws://sinet.net.br:8090/ws")


def create_windows_shortcut(lnk_path: Path, target_path: str, arguments: str = "", working_dir: str = "", description: str = ""):
    """Cria atalho .lnk oficial do Windows via shell32 (sem Registro, sem PowerShell e sem pedir Administrador)."""
    import ctypes

    target = os.path.abspath(target_path)
    workdir = working_dir or os.path.dirname(target)

    shell32 = ctypes.windll.shell32
    shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILGetSize.argtypes = [ctypes.c_void_p]
    shell32.ILGetSize.restype = ctypes.c_uint
    shell32.ILFree.argtypes = [ctypes.c_void_p]

    pidl = shell32.ILCreateFromPathW(target)
    if not pidl:
        raise OSError(f"Caminho invalido: {target}")
    try:
        pidl_size = shell32.ILGetSize(pidl)
        pidl_bytes = ctypes.string_at(pidl, pidl_size)
    finally:
        shell32.ILFree(pidl)

    idlist_block = struct.pack("<H", len(pidl_bytes)) + pidl_bytes
    flags = 0x01 | 0x10 | 0x40 | 0x80
    if description:
        flags |= 0x04
    if arguments:
        flags |= 0x20

    clsid = bytes.fromhex("0114020000000000c000000000000046")
    header = struct.pack(
        "<I16sIIQQQIIIHHII",
        0x4C, clsid, flags, 0x20,
        0, 0, 0,
        0, 0, 1,
        0, 0, 0, 0,
    )

    def pack_str(s: str) -> bytes:
        return struct.pack("<H", len(s)) + s.encode("utf-16-le")

    str_data = b""
    if description:
        str_data += pack_str(description)
    str_data += pack_str(workdir)
    if arguments:
        str_data += pack_str(arguments)
    str_data += pack_str(target)

    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    lnk_path.write_bytes(header + idlist_block + str_data + struct.pack("<I", 0))


def is_user_autostart_enabled() -> bool:
    return STARTUP_LNK.exists()


def install_user_autostart() -> tuple:
    """Instala na pasta do usuario (%LOCALAPPDATA%) e cria atalho no Inicializar do Windows (sem pedir Admin)."""
    try:
        if getattr(sys, "frozen", False):
            INSTALL_DIR.mkdir(parents=True, exist_ok=True)
            cur_exe = Path(sys.executable).resolve()
            dest_exe = INSTALL_EXE.resolve()
            if cur_exe != dest_exe:
                shutil.copy2(str(cur_exe), str(dest_exe))
            target = str(dest_exe)
            args_bg = "--background"
            args_fg = ""
            workdir = str(INSTALL_DIR)
        else:
            pyw = Path(sys.executable).with_name("pythonw.exe")
            target = str(pyw if pyw.exists() else Path(sys.executable))
            script = os.path.abspath(__file__)
            args_bg = f'"{script}" --background'
            args_fg = f'"{script}"'
            workdir = os.path.dirname(script)

        create_windows_shortcut(
            STARTUP_LNK,
            target,
            arguments=args_bg,
            working_dir=workdir,
            description="SiNet RemoteDesk — Suporte Remoto (Segundo Plano)",
        )
        try:
            if DESKTOP_LNK.parent.exists():
                create_windows_shortcut(
                    DESKTOP_LNK,
                    target,
                    arguments=args_fg,
                    working_dir=workdir,
                    description="SiNet RemoteDesk — Suporte Remoto",
                )
        except Exception:
            pass
        return True, "Instalado! Agora inicia automaticamente na bandeja com o Windows."
    except Exception as e:
        return False, f"Erro ao instalar: {e}"


def remove_user_autostart() -> tuple:
    try:
        if STARTUP_LNK.exists():
            STARTUP_LNK.unlink()
        return True, "Inicialização automática com o Windows desativada."
    except Exception as e:
        return False, f"Erro ao remover: {e}"


def gen_id() -> str:
    return "".join(str(random.randint(1, 9)) if i == 0 else str(random.randint(0, 9)) for i in range(9))


def gen_password() -> str:
    chars = "23456789abcdefghjkmnpqrstuvwxyz"
    return "".join(random.choice(chars) for _ in range(6))


def format_id(raw: str) -> str:
    digits = "".join(c for c in raw if c.isdigit())[:9]
    return " ".join(digits[i : i + 3] for i in range(0, len(digits), 3))


def _active_config_file() -> Path:
    if wsu.is_running_as_system() or wsu.SHARED_CONFIG_FILE.exists():
        try:
            wsu.SHARED_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            return wsu.SHARED_CONFIG_FILE
        except Exception:
            pass
    return CONFIG_FILE


def load_config() -> dict:
    for candidate in (_active_config_file(), wsu.SHARED_CONFIG_FILE, CONFIG_FILE):
        if candidate.exists():
            try:
                cfg = json.loads(candidate.read_text(encoding="utf-8"))
                if cfg.get("id") and cfg.get("server_url"):
                    if getattr(sys, "frozen", False) and cfg.get("server_url", "").strip().lower() in (
                        "ws://localhost:8090/ws",
                        "ws://127.0.0.1:8090/ws",
                    ):
                        cfg["server_url"] = DEFAULT_SERVER_URL
                        save_config(cfg)
                    return cfg
            except Exception:
                pass
    cfg = {
        "id": gen_id(),
        "password": gen_password(),
        "server_url": DEFAULT_SERVER_URL,
        "allow_ai": True,
        "autostart": False,
        "auto_update": True,
    }
    save_config(cfg)
    return cfg


def save_config(cfg: dict):
    data = json.dumps(cfg, indent=2)
    target = _active_config_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(data, encoding="utf-8")
    except Exception:
        pass
    if target != CONFIG_FILE and not wsu.is_running_as_system():
        try:
            CONFIG_FILE.write_text(data, encoding="utf-8")
        except Exception:
            pass


SINET_INFO_FILENAME = "sinet_client_info.json"


def _iter_sinet_info_candidates() -> list:
    paths = [
        wsu.SHARED_CONFIG_DIR / SINET_INFO_FILENAME,
        INSTALL_DIR / SINET_INFO_FILENAME,
        CONFIG_DIR / SINET_INFO_FILENAME,
    ]
    if wsu.is_running_as_system():
        try:
            users_root = Path(os.environ.get("SystemDrive", "C:") + "\\") / "Users"
            if users_root.exists():
                skip = {"public", "default", "default user", "all users"}
                for udir in users_root.iterdir():
                    if not udir.is_dir() or udir.name.lower() in skip:
                        continue
                    paths.append(udir / "AppData" / "Local" / "SiNetRemoteDesk" / SINET_INFO_FILENAME)
                    paths.append(udir / "AppData" / "Roaming" / "RemoteDeskClient" / SINET_INFO_FILENAME)
        except Exception:
            pass
    seen = set()
    unique = []
    for p in paths:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _clean_ident_text(raw: str, max_len: int) -> str:
    txt = " ".join(str(raw or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").split())
    return txt[:max_len].strip()


def load_sinet_client_info() -> dict:
    """Le a identificacao da empresa gravada pelo Silverlight (SiVarejo/SiAdm/SiNFe)."""
    best_mtime = -1.0
    best_data = None
    for cand in _iter_sinet_info_candidates():
        try:
            if not cand.exists() or not cand.is_file():
                continue
            st = cand.stat()
            if st.st_size <= 2 or st.st_size > 65536:
                continue
            raw_bytes = cand.read_bytes()
            text = None
            for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
                try:
                    text = raw_bytes.decode(enc)
                    break
                except Exception:
                    continue
            if not text:
                continue
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                continue
            comp = _clean_ident_text(parsed.get("company", ""), 100)
            if not comp or comp.lower() == "geral":
                continue
            if st.st_mtime >= best_mtime:
                best_mtime = st.st_mtime
                best_data = parsed
        except Exception:
            continue

    if not best_data:
        return {"company": "", "suggestedAlias": "", "module": "", "pdv": ""}

    company = _clean_ident_text(best_data.get("company", ""), 100)
    pdv = _clean_ident_text(best_data.get("pdv", ""), 40)
    module = _clean_ident_text(best_data.get("module", ""), 30)
    explicit_alias = _clean_ident_text(best_data.get("suggestedAlias", ""), 120)
    if explicit_alias:
        suggested = explicit_alias
    else:
        host = _clean_ident_text(socket.gethostname(), 50)
        suffix = pdv if (pdv and pdv.lower() != company.lower()) else host
        if suffix and suffix.lower() not in company.lower():
            suggested = f"{company} - {suffix}"[:120]
        else:
            suggested = company[:120]
    return {
        "company": company,
        "suggestedAlias": suggested,
        "module": module,
        "pdv": pdv,
    }


def _ws_url_to_http_base(ws_url: str) -> str:
    u = str(ws_url or DEFAULT_SERVER_URL).strip()
    if u.lower().startswith("wss://"):
        u = "https://" + u[6:]
    elif u.lower().startswith("ws://"):
        u = "http://" + u[5:]
    elif not u.lower().startswith(("http://", "https://")):
        u = "http://" + u
    u = u.rstrip("/")
    if u.lower().endswith("/ws"):
        u = u[:-3]
    return u.rstrip("/")


def _parse_semver(v: str) -> tuple:
    nums = []
    for part in str(v or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:4])


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(131072)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _make_ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _cleanup_old_update_files():
    """Remove restos .old/.new deixados por uma auto-atualizacao concluida."""
    candidates = []
    if getattr(sys, "frozen", False):
        cur = Path(sys.executable)
        candidates.extend([cur.with_name(cur.name + ".old"), cur.with_name(cur.name + ".new")])
    candidates.extend([
        INSTALL_DIR / "RemoteDesk_Cliente.exe.old",
        INSTALL_DIR / "RemoteDesk_Cliente.exe.new",
    ])
    for p in candidates:
        try:
            if p.exists():
                p.unlink()
        except Exception:
            pass


def _release_single_instance_mutex():
    global _SINGLE_MUTEX_HANDLE
    if _SINGLE_MUTEX_HANDLE and _SINGLE_MUTEX_HANDLE is not True:
        try:
            ctypes.windll.kernel32.CloseHandle(_SINGLE_MUTEX_HANDLE)
        except Exception:
            pass
    _SINGLE_MUTEX_HANDLE = None


def check_and_apply_client_update(
    exe_path: Path,
    ws_url: str,
    current_version: str = CLIENT_VERSION,
    is_busy_fn=None,
    on_status_fn=None,
    restart_fn=None,
    min_exe_bytes: int = 5 * 1024 * 1024,
) -> tuple:
    """
    Verifica /api/client-update/info e aplica atualizacao atomica via rename nativo do Windows
    (zero CMD/PowerShell/.bat — limpo para antivirus).
    Retorna (status_code, mensagem):
      'updated'   -> atualizou e disparou reinicio
      'uptodate'  -> ja esta na versao mais recente
      'busy'      -> sessao remota ativa, adiado
      'unavailable' -> servidor sem arquivo de update
      'error'     -> falha de rede/validacao/permissao
    """
    exe_path = Path(exe_path).resolve()
    base = _ws_url_to_http_base(ws_url)
    info_url = f"{base}/api/client-update/info"
    ssl_ctx = _make_ssl_context() if base.startswith("https://") else None

    try:
        req = urllib.request.Request(info_url, headers={"User-Agent": f"SiNetRemoteDesk/{current_version}"})
        with urllib.request.urlopen(req, timeout=15, context=ssl_ctx) as resp:
            meta = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return "error", f"Não foi possível consultar atualização: {type(e).__name__}"

    if not meta.get("available"):
        return "unavailable", "Nenhuma atualização publicada no servidor."

    remote_sha = str(meta.get("sha256") or "").strip().lower()
    remote_size = int(meta.get("size") or 0)
    remote_ver = str(meta.get("version") or "").strip()
    remote_mtime_ms = float(meta.get("mtimeMs") or 0)
    dl_path = str(meta.get("downloadUrl") or "/api/client-update/download").strip()
    dl_url = dl_path if dl_path.startswith(("http://", "https://")) else f"{base}{dl_path if dl_path.startswith('/') else '/' + dl_path}"

    if len(remote_sha) != 64 or remote_size < min_exe_bytes:
        return "unavailable", "Pacote de atualização indisponível."

    if not exe_path.exists():
        return "error", "Executável local não encontrado."

    try:
        local_sha = _sha256_file(exe_path).lower()
        local_mtime_ms = exe_path.stat().st_mtime * 1000.0
    except Exception as e:
        return "error", f"Erro ao ler executável local: {e}"

    if local_sha == remote_sha:
        return "uptodate", f"Você já está na versão mais recente (v{current_version})."

    # Protecao contra downgrade acidental
    if remote_ver:
        rv = _parse_semver(remote_ver)
        lv = _parse_semver(current_version)
        if rv < lv:
            return "uptodate", f"Versão local (v{current_version}) já é mais recente que a do servidor (v{remote_ver})."
        if rv == lv and remote_mtime_ms > 0 and remote_mtime_ms <= local_mtime_ms + 60_000:
            return "uptodate", f"Você já está na versão mais recente (v{current_version})."
    else:
        if remote_mtime_ms > 0 and remote_mtime_ms <= local_mtime_ms + 60_000:
            return "uptodate", f"Você já está na versão mais recente (v{current_version})."

    # Nunca interrompe um suporte remoto em andamento!
    if is_busy_fn and is_busy_fn():
        return "busy", "Atualização disponível — aguardando fim do acesso remoto."

    if on_status_fn:
        try:
            ver_txt = f" v{remote_ver}" if remote_ver else ""
            on_status_fn("connecting", f"Baixando atualização{ver_txt}...")
        except Exception:
            pass

    # Baixa primeiro em %TEMP% (sempre gravavel mesmo se o .exe estiver em C:\Program Files!)
    tmp_new = Path(tempfile.gettempdir()) / f"rd_client_upd_{os.getpid()}_{int(time.time())}.new"
    old_path = exe_path.with_name(exe_path.name + ".old")
    try:
        if tmp_new.exists():
            tmp_new.unlink()
        h = hashlib.sha256()
        total = 0
        first_two = b""
        dl_req = urllib.request.Request(dl_url, headers={"User-Agent": f"SiNetRemoteDesk/{current_version}"})
        with urllib.request.urlopen(dl_req, timeout=180, context=ssl_ctx) as resp, open(tmp_new, "wb") as out_f:
            while True:
                chunk = resp.read(131072)
                if not chunk:
                    break
                if len(first_two) < 2:
                    first_two = (first_two + chunk)[:2]
                h.update(chunk)
                out_f.write(chunk)
                total += len(chunk)

        if total != remote_size or h.hexdigest().lower() != remote_sha or first_two != b"MZ":
            try:
                tmp_new.unlink()
            except Exception:
                pass
            return "error", "Falha na verificação de integridade (SHA-256) da atualização."

        # Confere novamente se um operador entrou durante o download
        if is_busy_fn and is_busy_fn():
            try:
                tmp_new.unlink()
            except Exception:
                pass
            return "busy", "Atualização adiada (sessão remota iniciada)."

        # Troca atomica nativa do Windows: renomeia o .exe atual em execucao para .old e coloca o novo no lugar
        try:
            if old_path.exists():
                old_path.unlink()
        except Exception:
            pass

        swapped_old = False
        try:
            os.replace(str(exe_path), str(old_path))
            swapped_old = True
            shutil.move(str(tmp_new), str(exe_path))
        except PermissionError:
            if swapped_old and old_path.exists() and not exe_path.exists():
                try:
                    os.replace(str(old_path), str(exe_path))
                except Exception:
                    pass
            try:
                if tmp_new.exists():
                    tmp_new.unlink()
            except Exception:
                pass
            return "need_elevation", "Permissão de Administrador necessária para substituir o executável em Program Files."
        except Exception as swap_err:
            if swapped_old and old_path.exists() and not exe_path.exists():
                try:
                    os.replace(str(old_path), str(exe_path))
                except Exception:
                    pass
            try:
                if tmp_new.exists():
                    tmp_new.unlink()
            except Exception:
                pass
            return "error", f"Sem permissão para atualizar nesta pasta: {swap_err}"

        # Se estiver rodando fora de %LOCALAPPDATA%\SiNetRemoteDesk mas ja existe copia instalada la, atualiza tambem
        try:
            if INSTALL_EXE.exists() and INSTALL_EXE.resolve() != exe_path:
                shutil.copy2(str(exe_path), str(INSTALL_EXE))
        except Exception:
            pass

        if restart_fn:
            restart_fn(exe_path)
        return "updated", f"Atualizado para v{remote_ver or current_version}! Reiniciando..."
    except Exception as e:
        try:
            if tmp_new.exists():
                tmp_new.unlink()
        except Exception:
            pass
        return "error", f"Erro ao baixar atualização: {type(e).__name__}"


def get_monitors_info() -> list:
    try:
        with mss.mss() as sct:
            mons = []
            for idx, m in enumerate(sct.monitors[1:], start=1):
                mons.append({
                    "index": idx,
                    "left": m["left"],
                    "top": m["top"],
                    "width": m["width"],
                    "height": m["height"],
                })
            if mons:
                return mons
    except Exception:
        pass
    w, h = pyautogui.size()
    return [{"index": 1, "left": 0, "top": 0, "width": w, "height": h}]


def set_clipboard_and_paste(text: str):
    """Types Unicode/Portuguese text reliably via native Win32 clipboard + Ctrl+V (sem subprocess)."""
    try:
        if text.isascii() and len(text) == 1:
            pyautogui.write(text, interval=0)
            return
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        data = text.encode("utf-16-le") + b"\x00\x00"
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                hmem = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
                if hmem:
                    ptr = kernel32.GlobalLock(hmem)
                    if ptr:
                        ctypes.memmove(ptr, data, len(data))
                        kernel32.GlobalUnlock(hmem)
                        user32.SetClipboardData(13, hmem)  # CF_UNICODETEXT
            finally:
                user32.CloseClipboard()
        pyautogui.hotkey("ctrl", "v")
    except Exception:
        try:
            pyautogui.write(text, interval=0)
        except Exception:
            pass


def _attach_desktop():
    """Quando rodando como Servico SYSTEM, fecha qualquer handle mss aberto e vincula a thread ao Input Desktop ativo (Default ou UAC Winlogon)."""
    if not wsu.is_running_as_system():
        return False
    # Fecha mss antes de SetThreadDesktop para evitar ERROR_BUSY (170) no Windows!
    sct = getattr(_THREAD_LOCAL, "sct", None)
    if sct is not None:
        try:
            sct.close()
        except Exception:
            pass
        _THREAD_LOCAL.sct = None
    return wsu.attach_to_input_desktop()


def list_open_windows() -> list:
    """Lists visible top-level windows with titles and rectangles (fast for AI context)."""
    _attach_desktop()
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        results = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def enum_proc(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w, h = rect.right - rect.left, rect.bottom - rect.top
            if w > 10 and h > 10:
                results.append({
                    "title": title,
                    "x": rect.left,
                    "y": rect.top,
                    "width": w,
                    "height": h,
                    "is_active": hwnd == user32.GetForegroundWindow(),
                })
            return True

        user32.EnumWindows(enum_proc, 0)
        return results
    except Exception:
        return []


def focus_window_by_title(query: str) -> str:
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        q = query.lower()
        found = [None]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def enum_proc(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if q in title.lower():
                found[0] = (hwnd, title)
                return False
            return True

        user32.EnumWindows(enum_proc, 0)
        if not found[0]:
            return f"Janela não encontrada: {query}"
        hwnd, title = found[0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return f"Focado: {title}"
    except Exception as e:
        return f"Erro ao focar janela: {e}"


class RemoteDeskAgent:
    def __init__(self, cfg: dict, on_status):
        self.cfg = cfg
        self.on_status = on_status
        self.running = True
        self.viewer_count = 0
        self.quality = 66
        self.scale = 1.0
        self.max_width = 1920
        self.fps = 18
        self.monitor_idx = 1
        self.monitors = get_monitors_info()
        self.ws = None
        self.loop = None
        self._last_hash = None
        self._force_frame = True
        self._prev_img = None
        self._supports_delta = False
        self._last_keyframe_ts = 0.0
        self._slow_net_until = 0.0
        self._last_motion_ts = 0.0
        self._idle_refined = True
        self._held_modifiers = set()
        self._is_service_session = "--agent-session" in sys.argv
        # Threads dedicadas limpas (1 para captura, 1 para input) — garante SetThreadDesktop(Default <-> Winlogon UAC) sem ERROR_BUSY!
        self._cap_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rd_cap")
        self._inp_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rd_inp")
        # Sincronizacao bidirecional da Area de Transferencia (Texto + Arquivos Ctrl+C/Ctrl+V estilo AnyDesk/TeamViewer!)
        self.clip_sync = wcs.ClipboardSyncController(
            get_ws_url_fn=lambda: self.cfg.get("server_url", DEFAULT_SERVER_URL),
            is_active_fn=lambda: bool(self.running and self.ws and not self.ws.closed and self.viewer_count > 0),
            send_ws_json_fn=self._send_ws_json_threadsafe,
            is_system=wsu.is_running_as_system(),
            attach_desktop_fn=wsu.attach_to_input_desktop if wsu.is_running_as_system() else None,
            on_notice_fn=lambda m: wsu.svc_log(f"clip: {m}") if self._is_service_session else None,
            on_auto_paste_fn=self._trigger_remote_ctrl_v,
        )

    def _send_ws_json_threadsafe(self, payload: dict):
        if self.loop and self.ws and not self.ws.closed:
            try:
                asyncio.run_coroutine_threadsafe(self.ws.send_json(payload), self.loop)
            except Exception:
                pass

    def _trigger_remote_ctrl_v(self):
        if self.loop:
            try:
                def _do_paste():
                    _attach_desktop()
                    self._release_held_modifiers()
                    wsu.win32_hotkey(["ctrl", "v"])
                self.loop.run_in_executor(self._inp_exec, _do_paste)
            except Exception:
                pass

    def _release_held_modifiers(self):
        if not self._held_modifiers:
            return
        for k in list(self._held_modifiers):
            try:
                wsu.win32_key_event(k, False)
            except Exception:
                pass
        self._held_modifiers.clear()

    def set_allow_ai(self, enabled: bool):
        self.cfg["allow_ai"] = bool(enabled)
        save_config(self.cfg)

    def set_auto_update(self, enabled: bool):
        self.cfg["auto_update"] = bool(enabled)
        save_config(self.cfg)

    def _restart_after_update(self, exe_path: Path):
        self.running = False
        if self._is_service_session:
            # Em modo Servico Windows, basta encerrar o processo filho que o Servico pai relanca o novo .exe em 1.5s!
            os._exit(0)
        _release_single_instance_mutex()
        env = os.environ.copy()
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        for k in ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL"):
            env.pop(k, None)
        args = [str(exe_path), "--restarted"]
        if "--background" in sys.argv or "--minimized" in sys.argv:
            args.append("--background")
        try:
            subprocess.Popen(args, cwd=str(exe_path.parent), env=env, close_fds=True)
        except Exception:
            return
        os._exit(0)

    def check_update_now(self, on_result=None):
        """Dispara verificacao manual de atualizacao em segundo plano."""
        def _worker():
            if not getattr(sys, "frozen", False):
                code, msg = "uptodate", f"Modo desenvolvimento (v{CLIENT_VERSION}). Auto-update atua no executável (.exe)."
            else:
                code, msg = check_and_apply_client_update(
                    Path(sys.executable),
                    self.cfg.get("server_url", DEFAULT_SERVER_URL),
                    current_version=CLIENT_VERSION,
                    is_busy_fn=lambda: self.viewer_count > 0,
                    on_status_fn=self.on_status,
                    restart_fn=self._restart_after_update,
                )
            if on_result:
                on_result(code, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _auto_update_loop(self):
        # Somente quando rodando como executavel compilado (.exe)
        if not getattr(sys, "frozen", False):
            return
        # Primeira verificacao 60s apos iniciar (boot instantaneo)
        initial_wait = 60
        waited = 0
        while self.running and waited < initial_wait:
            time.sleep(2)
            waited += 2

        interval_sec = max(3600, int(self.cfg.get("auto_update_hours", AUTO_UPDATE_HOURS)) * 3600)
        while self.running:
            if self.cfg.get("auto_update", True):
                code, _msg = check_and_apply_client_update(
                    Path(sys.executable),
                    self.cfg.get("server_url", DEFAULT_SERVER_URL),
                    current_version=CLIENT_VERSION,
                    is_busy_fn=lambda: self.viewer_count > 0,
                    on_status_fn=self.on_status,
                    restart_fn=self._restart_after_update,
                )
                if code == "busy":
                    # Sessao remota em andamento: tenta novamente em 60s apos o termino
                    for _ in range(30):
                        if not self.running:
                            return
                        time.sleep(2)
                    continue
            # Dorme ate a proxima verificacao diaria (24h)
            slept = 0
            while self.running and slept < interval_sec:
                time.sleep(5)
                slept += 5

    def _capture_ai_screenshot(
        self,
        monitor: int = 1,
        quality: int = 62,
        max_width: int = 1024,
        window: str = "",
        crop=None,
        grayscale: bool = False,
    ) -> dict:
        _attach_desktop()
        prev_mon = self.monitor_idx
        self.monitor_idx = monitor
        mon = self._get_active_monitor()
        self.monitor_idx = prev_mon

        img = None
        last_err = None
        for fn in (
            lambda: (
                lambda raw: Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            )(mss.mss().grab(mon)),
            lambda: ImageGrab.grab(),
            lambda: pyautogui.screenshot(),
        ):
            try:
                img = fn()
                if img is not None:
                    break
            except Exception as e:
                last_err = e
        if img is None:
            raise RuntimeError(f"Falha ao capturar tela: {last_err}")

        orig_w, orig_h = img.size
        ox, oy = mon.get("left", 0), mon.get("top", 0)
        crop_origin = [ox, oy]

        # Optional crop to a specific window title (saves huge vision tokens!)
        win_title = ""
        if window:
            hwnd, wtitle, wrect = aui.find_window_hwnd(str(window))
            if hwnd and wrect:
                win_title = wtitle
                crop = [wrect["x"] - ox, wrect["y"] - oy, wrect["width"], wrect["height"]]

        if crop and isinstance(crop, (list, tuple)) and len(crop) == 4:
            cx, cy, cw, ch = [int(v) for v in crop]
            x1 = max(0, min(orig_w - 1, cx))
            y1 = max(0, min(orig_h - 1, cy))
            x2 = max(x1 + 1, min(orig_w, cx + max(1, cw)))
            y2 = max(y1 + 1, min(orig_h, cy + max(1, ch)))
            img = img.crop((x1, y1, x2, y2))
            crop_origin = [ox + x1, oy + y1]

        cropped_w, cropped_h = img.size
        sent_w, sent_h = cropped_w, cropped_h
        if max_width > 0 and cropped_w > max_width:
            ratio = max_width / float(cropped_w)
            sent_w = max_width
            sent_h = max(1, int(cropped_h * ratio))
            img = img.resize((sent_w, sent_h), Image.Resampling.LANCZOS)

        if grayscale:
            img = img.convert("L")

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=max(25, min(95, quality)), optimize=True)
        jpg_bytes = buf.getvalue()
        img_hash = hashlib.sha256(jpg_bytes).hexdigest()[:16]
        out = {
            "screenshot_b64": base64.b64encode(jpg_bytes).decode("ascii"),
            "mime": "image/jpeg",
            "bytes": len(jpg_bytes),
            "image_hash": img_hash,
            "screen_width": orig_w,
            "screen_height": orig_h,
            "cropped_width": cropped_w,
            "cropped_height": cropped_h,
            "crop_origin": crop_origin,
            "image_width": sent_w,
            "image_height": sent_h,
        }
        if win_title:
            out["window"] = win_title
        return out

    def _build_ai_state(
        self,
        window: str = "",
        max_nodes: int = 100,
        max_depth: int = 7,
        only_interactive: bool = False,
        text_filter: str = "",
        include_windows: bool = True,
        include_clipboard: bool = False,
    ) -> dict:
        _attach_desktop()
        ui = aui.inspect_ui_tree(
            window_query=str(window or ""),
            max_nodes=int(max_nodes or 100),
            max_depth=int(max_depth or 7),
            only_interactive=bool(only_interactive),
            text_filter=str(text_filter or ""),
        )
        state = {
            "ok": True,
            "active_window": ui.get("window", ""),
            "window_rect": ui.get("window_rect"),
            "ui_source": ui.get("source", ""),
            "ui_count": ui.get("count", 0),
            "ui_ms": ui.get("ms", 0),
            "compact": ui.get("compact", ""),
            "elements": ui.get("elements", []),
        }
        if include_windows:
            wins = list_open_windows()
            state["windows"] = [
                {
                    "title": w["title"],
                    "active": bool(w.get("is_active")),
                    "rect": [w["x"], w["y"], w["width"], w["height"]],
                }
                for w in wins[:30]
            ]
        if include_clipboard:
            state["clipboard"] = aui.read_clipboard_text(max_chars=4000)
        return state

    def _execute_ai_request_sync(self, msg: dict) -> dict:
        req_id = msg.get("reqId")
        op = msg.get("op")
        if op not in ("fs_list", "fs_download", "fs_upload", "fs_pull", "fs_push") and not self.cfg.get("allow_ai", True):
            return {"type": "ai_response", "reqId": req_id, "ok": False, "error": "Controle por Agente de IA está desativado neste cliente."}

        if op in ("fs_list", "fs_download", "fs_upload", "fs_pull", "fs_push"):
            self.on_status("active", "📁 Transferência de arquivos em andamento...")
        else:
            self.on_status("active", f"🤖 Agente de IA executando ({op})...")
        try:
            if op == "screenshot":
                shot = self._capture_ai_screenshot(
                    monitor=int(msg.get("monitor", 1)),
                    quality=int(msg.get("quality", 62)),
                    max_width=int(msg.get("maxWidth", 1024)),
                    window=str(msg.get("window", "") or ""),
                    crop=msg.get("crop"),
                    grayscale=bool(msg.get("grayscale", False)),
                )
                return {"type": "ai_response", "reqId": req_id, "ok": True, **shot}

            if op == "windows":
                return {
                    "type": "ai_response",
                    "reqId": req_id,
                    "ok": True,
                    "windows": list_open_windows(),
                    "screens": get_monitors_info(),
                }

            if op == "ui_tree":
                _attach_desktop()
                ui = aui.inspect_ui_tree(
                    window_query=str(msg.get("window", "") or ""),
                    max_nodes=int(msg.get("maxNodes", 100)),
                    max_depth=int(msg.get("maxDepth", 7)),
                    only_interactive=bool(msg.get("onlyInteractive", False)),
                    text_filter=str(msg.get("filter", "") or ""),
                )
                return {"type": "ai_response", "reqId": req_id, **ui}

            if op == "state":
                st = self._build_ai_state(
                    window=str(msg.get("window", "") or ""),
                    max_nodes=int(msg.get("maxNodes", 100)),
                    max_depth=int(msg.get("maxDepth", 7)),
                    only_interactive=bool(msg.get("onlyInteractive", False)),
                    text_filter=str(msg.get("filter", "") or ""),
                    include_windows=bool(msg.get("includeWindows", True)),
                    include_clipboard=bool(msg.get("includeClipboard", False)),
                )
                return {"type": "ai_response", "reqId": req_id, **st}

            if op == "shell":
                sh_res = aui.run_shell_command(
                    command=str(msg.get("command", "")),
                    shell=str(msg.get("shell", "powershell")),
                    timeout=float(msg.get("timeout", 25.0)),
                    max_chars=int(msg.get("maxChars", 6000)),
                    cwd=str(msg.get("cwd", "") or ""),
                )
                return {"type": "ai_response", "reqId": req_id, **sh_res}

            if op == "file_read":
                fr = aui.read_text_file_compact(
                    path=str(msg.get("path", "")),
                    tail_lines=int(msg.get("tailLines", 80)),
                    head_lines=int(msg.get("headLines", 0)),
                    grep=str(msg.get("grep", "") or ""),
                    max_chars=int(msg.get("maxChars", 6000)),
                )
                return {"type": "ai_response", "reqId": req_id, **fr}

            if op == "clipboard_read":
                _attach_desktop()
                txt = aui.read_clipboard_text(max_chars=int(msg.get("maxChars", 6000)))
                return {"type": "ai_response", "reqId": req_id, "ok": True, "text": txt, "chars": len(txt)}

            if op == "fs_list":
                req_path = str(msg.get("path", "")).strip()
                home = wsu.get_active_user_profile_dir()
                shortcuts = []
                for sc_name, sc_sub in (("Área de Trabalho", "Desktop"), ("Downloads", "Downloads"), ("Documentos", "Documents")):
                    sc_p = home / sc_sub
                    if sc_p.exists():
                        shortcuts.append({"name": sc_name, "path": str(sc_p)})
                for drv in wsu.list_windows_drives():
                    shortcuts.append({"name": f"Disco {drv}", "path": drv})
                if not req_path:
                    req_path = str(home / "Desktop") if (home / "Desktop").exists() else str(home)
                target = Path(req_path)
                if not target.exists() or not target.is_dir():
                    return {"type": "ai_response", "reqId": req_id, "ok": False, "error": f"Pasta não encontrada: {req_path}"}
                entries = []
                for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                    try:
                        st = item.stat()
                        entries.append({
                            "name": item.name,
                            "path": str(item),
                            "is_dir": item.is_dir(),
                            "size": 0 if item.is_dir() else st.st_size,
                            "mtime": int(st.st_mtime),
                        })
                    except Exception:
                        continue
                parent = str(target.parent) if target.parent != target else ""
                return {
                    "type": "ai_response",
                    "reqId": req_id,
                    "ok": True,
                    "path": str(target),
                    "parent": parent,
                    "shortcuts": shortcuts,
                    "entries": entries[:500],
                }

            if op == "fs_pull":
                clip_id = str(msg.get("clipId", "")).strip()
                if not clip_id:
                    return {"type": "ai_response", "reqId": req_id, "ok": False, "error": "clipId ausente."}
                home = wsu.get_active_user_profile_dir()
                default_dir = home / "Desktop" if (home / "Desktop").exists() else home
                dest_dir = Path(str(msg.get("dir", "")).strip() or str(default_dir))
                fname = os.path.basename(str(msg.get("name", "arquivo.bin")))
                http_base = wcs.ws_url_to_http_base(self.cfg.get("server_url", DEFAULT_SERVER_URL))
                saved_file = wcs.download_clip_file(
                    http_base,
                    clip_id,
                    dest_dir,
                    fname,
                    timeout=180,
                    is_system=wsu.is_running_as_system(),
                )
                wsu.grant_users_access(saved_file)
                return {
                    "type": "ai_response",
                    "reqId": req_id,
                    "ok": True,
                    "saved_path": str(saved_file),
                    "size": saved_file.stat().st_size,
                }

            if op == "fs_push":
                fpath = Path(str(msg.get("path", "")))
                if not fpath.exists() or not fpath.is_file():
                    return {"type": "ai_response", "reqId": req_id, "ok": False, "error": "Arquivo não encontrado."}
                size = fpath.stat().st_size
                if size > 250 * 1024 * 1024:
                    return {"type": "ai_response", "reqId": req_id, "ok": False, "error": "Arquivo excede o limite de 250 MB."}
                http_base = wcs.ws_url_to_http_base(self.cfg.get("server_url", DEFAULT_SERVER_URL))
                res = wcs.upload_clip_file(http_base, fpath.name, fpath, timeout=180)
                return {
                    "type": "ai_response",
                    "reqId": req_id,
                    "ok": True,
                    "clipId": res["clipId"],
                    "name": fpath.name,
                    "size": size,
                }

            if op == "fs_download":
                fpath = Path(str(msg.get("path", "")))
                if not fpath.exists() or not fpath.is_file():
                    return {"type": "ai_response", "reqId": req_id, "ok": False, "error": "Arquivo não encontrado."}
                size = fpath.stat().st_size
                if size > 45 * 1024 * 1024:
                    return {"type": "ai_response", "reqId": req_id, "ok": False, "error": "Arquivo excede o limite legado de 45 MB."}
                data_b64 = base64.b64encode(fpath.read_bytes()).decode("ascii")
                return {
                    "type": "ai_response",
                    "reqId": req_id,
                    "ok": True,
                    "name": fpath.name,
                    "size": size,
                    "data_b64": data_b64,
                }

            if op == "fs_upload":
                home = wsu.get_active_user_profile_dir()
                default_dir = home / "Desktop" if (home / "Desktop").exists() else home
                dest_dir = Path(str(msg.get("dir", "")).strip() or str(default_dir))
                fname = os.path.basename(str(msg.get("name", "arquivo.bin")))
                data_b64 = str(msg.get("data_b64", ""))
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_file = dest_dir / fname
                raw_bytes = base64.b64decode(data_b64) if data_b64 else b""
                dest_file.write_bytes(raw_bytes)
                wsu.grant_users_access(dest_file)
                return {
                    "type": "ai_response",
                    "reqId": req_id,
                    "ok": True,
                    "saved_path": str(dest_file),
                    "size": len(raw_bytes),
                }

            if op == "exec_batch":
                _attach_desktop()
                actions = msg.get("actions", [])
                results = []
                mon = self._get_active_monitor()
                ox, oy = mon.get("left", 0), mon.get("top", 0)

                for idx, act in enumerate(actions):
                    kind = str(act.get("action", "")).lower()
                    try:
                        if kind == "focus_window":
                            res_txt = focus_window_by_title(str(act.get("title", "")))
                            results.append({"step": idx, "action": kind, "ok": True, "detail": res_txt})
                        elif kind == "click":
                            x = ox + int(act["x"])
                            y = oy + int(act["y"])
                            btn = str(act.get("button", "left"))
                            clicks = int(act.get("clicks", 1))
                            pyautogui.click(x=x, y=y, clicks=clicks, button=btn, interval=0.08, _pause=False)
                            results.append({"step": idx, "action": kind, "ok": True, "detail": f"{clicks}x {btn} @ ({x},{y})"})
                        elif kind == "move":
                            x = ox + int(act["x"])
                            y = oy + int(act["y"])
                            pyautogui.moveTo(x, y, _pause=False)
                            results.append({"step": idx, "action": kind, "ok": True})
                        elif kind == "scroll":
                            pyautogui.scroll(int(act.get("delta", -3)) * 120, _pause=False)
                            results.append({"step": idx, "action": kind, "ok": True})
                        elif kind == "type":
                            txt = str(act.get("text", ""))
                            set_clipboard_and_paste(txt)
                            if act.get("press_enter"):
                                pyautogui.press("enter", _pause=False)
                            results.append({"step": idx, "action": kind, "ok": True, "chars": len(txt)})
                        elif kind == "hotkey":
                            keys = act.get("keys", [])
                            if keys:
                                pyautogui.hotkey(*keys, _pause=False)
                            results.append({"step": idx, "action": kind, "ok": True, "keys": keys})
                        elif kind == "key":
                            pyautogui.press(str(act.get("key", "")), _pause=False)
                            results.append({"step": idx, "action": kind, "ok": True})
                        elif kind == "wait":
                            secs = min(15.0, max(0.05, float(act.get("seconds", 0.5))))
                            time.sleep(secs)
                            results.append({"step": idx, "action": kind, "ok": True, "seconds": secs})
                        elif kind in ("powershell", "cmd"):
                            sh_res = aui.run_shell_command(
                                command=str(act.get("command", "")),
                                shell=kind,
                                timeout=float(act.get("timeout", 25.0)),
                                max_chars=int(act.get("max_chars", act.get("maxChars", 6000))),
                                cwd=str(act.get("cwd", "") or ""),
                            )
                            results.append({"step": idx, "action": kind, **sh_res})
                        elif kind == "click_text":
                            query = str(act.get("text", ""))
                            win_q = str(act.get("window", "") or "")
                            ctype = str(act.get("control_type", "") or "")
                            match_idx = int(act.get("index", 0))
                            el = aui.find_element_by_text(
                                query=query,
                                window_query=win_q,
                                control_type=ctype,
                                index=match_idx,
                                only_interactive=bool(act.get("only_interactive", False)),
                            )
                            if not el:
                                results.append({"step": idx, "action": kind, "ok": False, "error": f'Elemento não encontrado: "{query}"'})
                            else:
                                btn = str(act.get("button", "left"))
                                clicks = int(act.get("clicks", 1))
                                pyautogui.click(x=el["cx"], y=el["cy"], clicks=clicks, button=btn, interval=0.08, _pause=False)
                                results.append({
                                    "step": idx,
                                    "action": kind,
                                    "ok": True,
                                    "matched": f'[{el["type"]}] "{el["name"]}" @({el["cx"]},{el["cy"]})',
                                })
                        elif kind == "type_into":
                            query = str(act.get("text", act.get("field", "")))
                            val = str(act.get("value", ""))
                            win_q = str(act.get("window", "") or "")
                            el = aui.find_element_by_text(query=query, window_query=win_q, index=int(act.get("index", 0)))
                            if not el:
                                results.append({"step": idx, "action": kind, "ok": False, "error": f'Campo não encontrado: "{query}"'})
                            else:
                                pyautogui.click(x=el["cx"], y=el["cy"], clicks=1, button="left", _pause=False)
                                time.sleep(0.08)
                                if act.get("clear", True):
                                    pyautogui.hotkey("ctrl", "a", _pause=False)
                                    time.sleep(0.04)
                                set_clipboard_and_paste(val)
                                if act.get("press_enter"):
                                    time.sleep(0.05)
                                    pyautogui.press("enter", _pause=False)
                                results.append({
                                    "step": idx,
                                    "action": kind,
                                    "ok": True,
                                    "matched": f'[{el["type"]}] "{el["name"]}" @({el["cx"]},{el["cy"]})',
                                    "chars": len(val),
                                })
                        elif kind == "wait_window":
                            title_q = str(act.get("title", ""))
                            t_limit = min(30.0, max(0.5, float(act.get("timeout", 8.0))))
                            deadline = time.perf_counter() + t_limit
                            found_title = ""
                            while time.perf_counter() < deadline:
                                hwnd, wt, _ = aui.find_window_hwnd(title_q)
                                if hwnd and wt:
                                    found_title = wt
                                    if act.get("focus", True):
                                        focus_window_by_title(title_q)
                                    break
                                time.sleep(0.25)
                            if found_title:
                                results.append({"step": idx, "action": kind, "ok": True, "window": found_title})
                            else:
                                results.append({"step": idx, "action": kind, "ok": False, "error": f'Timeout esperando janela "{title_q}"'})
                        elif kind == "wait_text":
                            text_q = str(act.get("text", ""))
                            win_q = str(act.get("window", "") or "")
                            t_limit = min(30.0, max(0.5, float(act.get("timeout", 8.0))))
                            deadline = time.perf_counter() + t_limit
                            found_el = None
                            while time.perf_counter() < deadline:
                                found_el = aui.find_element_by_text(query=text_q, window_query=win_q)
                                if found_el:
                                    break
                                time.sleep(0.3)
                            if found_el:
                                results.append({"step": idx, "action": kind, "ok": True, "element": found_el})
                            else:
                                results.append({"step": idx, "action": kind, "ok": False, "error": f'Timeout esperando texto "{text_q}"'})
                        elif kind == "read_clipboard":
                            txt = aui.read_clipboard_text(max_chars=int(act.get("max_chars", 6000)))
                            results.append({"step": idx, "action": kind, "ok": True, "text": txt, "chars": len(txt)})
                        elif kind == "set_clipboard":
                            ok_c = aui.set_clipboard_text(str(act.get("text", "")))
                            results.append({"step": idx, "action": kind, "ok": ok_c})
                        elif kind == "read_file":
                            fr = aui.read_text_file_compact(
                                path=str(act.get("path", "")),
                                tail_lines=int(act.get("tail_lines", 80)),
                                head_lines=int(act.get("head_lines", 0)),
                                grep=str(act.get("grep", "") or ""),
                                max_chars=int(act.get("max_chars", 6000)),
                            )
                            results.append({"step": idx, "action": kind, **fr})
                        elif kind == "write_file":
                            fp = Path(str(act.get("path", "")))
                            fp.parent.mkdir(parents=True, exist_ok=True)
                            mode = "a" if act.get("append") else "w"
                            with open(fp, mode, encoding="utf-8") as f:
                                f.write(str(act.get("content", "")))
                            results.append({"step": idx, "action": kind, "ok": True, "path": str(fp)})
                        elif kind == "drag":
                            x1, y1 = ox + int(act["x1"]), oy + int(act["y1"])
                            x2, y2 = ox + int(act["x2"]), oy + int(act["y2"])
                            dur = min(2.0, max(0.05, float(act.get("duration", 0.25))))
                            pyautogui.moveTo(x1, y1, _pause=False)
                            pyautogui.dragTo(x2, y2, duration=dur, button=str(act.get("button", "left")), _pause=False)
                            results.append({"step": idx, "action": kind, "ok": True, "detail": f"({x1},{y1})->({x2},{y2})"})
                        else:
                            results.append({"step": idx, "action": kind, "ok": False, "error": f"Ação não habilitada no cliente: {kind}"})
                    except Exception as e:
                        results.append({"step": idx, "action": kind, "ok": False, "error": str(e)})

                resp = {"type": "ai_response", "reqId": req_id, "ok": True, "results": results}
                if msg.get("stateAfter"):
                    resp["state"] = self._build_ai_state(
                        window=str(msg.get("window", "") or ""),
                        max_nodes=int(msg.get("maxNodes", 100)),
                        only_interactive=bool(msg.get("onlyInteractive", False)),
                        include_windows=True,
                        include_clipboard=bool(msg.get("includeClipboard", False)),
                    )
                if msg.get("screenshotAfter"):
                    resp.update(
                        self._capture_ai_screenshot(
                            quality=int(msg.get("quality", 62)),
                            max_width=int(msg.get("maxWidth", 1024)),
                            window=str(msg.get("window", "") or ""),
                            crop=msg.get("crop"),
                            grayscale=bool(msg.get("grayscale", False)),
                        )
                    )
                return resp

            return {"type": "ai_response", "reqId": req_id, "ok": False, "error": f"Operação AI desconhecida: {op}"}
        finally:
            if self.viewer_count > 0:
                self.on_status("active", f"Em acesso remoto ({self.viewer_count} conectado)")
            else:
                self.on_status("online", "Online — Pronto para acesso remoto")

    def _watch_shared_config_loop(self):
        last_mtime = 0.0
        upd_trigger = wsu.SHARED_CONFIG_DIR / "check_update.now"
        upd_result = wsu.SHARED_CONFIG_DIR / "update_result.json"
        try:
            if wsu.SHARED_CONFIG_FILE.exists():
                last_mtime = wsu.SHARED_CONFIG_FILE.stat().st_mtime
        except Exception:
            pass
        while self.running:
            time.sleep(2)
            try:
                # Permite que a janela do usuario comum peca ao Servico SYSTEM para atualizar em Program Files sem UAC/PermissionError!
                if upd_trigger.exists():
                    try:
                        upd_trigger.unlink()
                    except Exception:
                        pass
                    if getattr(sys, "frozen", False):
                        code, msg = check_and_apply_client_update(
                            Path(sys.executable),
                            self.cfg.get("server_url", DEFAULT_SERVER_URL),
                            current_version=CLIENT_VERSION,
                            is_busy_fn=lambda: False,
                            on_status_fn=self.on_status,
                            restart_fn=None,
                        )
                    else:
                        code, msg = "uptodate", f"Modo desenvolvimento (v{CLIENT_VERSION})."
                    try:
                        upd_result.write_text(
                            json.dumps({"code": code, "msg": msg, "ts": time.time()}, ensure_ascii=False),
                            encoding="utf-8",
                        )
                    except Exception:
                        pass
                    if code == "updated":
                        time.sleep(0.6)
                        self._restart_after_update(Path(sys.executable))

                if not wsu.SHARED_CONFIG_FILE.exists():
                    continue
                mt = wsu.SHARED_CONFIG_FILE.stat().st_mtime
                if mt > last_mtime:
                    last_mtime = mt
                    new_cfg = json.loads(wsu.SHARED_CONFIG_FILE.read_text(encoding="utf-8"))
                    if new_cfg.get("password") and new_cfg["password"] != self.cfg.get("password"):
                        self.cfg["password"] = new_cfg["password"]
                        if self.loop and self.ws and not self.ws.closed:
                            asyncio.run_coroutine_threadsafe(
                                self.ws.send_json({"type": "update_host", "password": self.cfg["password"]}),
                                self.loop,
                            )
                    if new_cfg.get("server_url") and new_cfg["server_url"] != self.cfg.get("server_url"):
                        self.cfg["server_url"] = new_cfg["server_url"]
                        if self.loop and self.ws and not self.ws.closed:
                            asyncio.run_coroutine_threadsafe(self.ws.close(), self.loop)
                    if "allow_ai" in new_cfg:
                        self.cfg["allow_ai"] = bool(new_cfg["allow_ai"])
                    if "auto_update" in new_cfg:
                        self.cfg["auto_update"] = bool(new_cfg["auto_update"])
            except Exception:
                pass

    def start(self):
        t = threading.Thread(target=self._run_thread, daemon=True)
        t.start()
        tu = threading.Thread(target=self._auto_update_loop, daemon=True)
        tu.start()
        self.clip_sync.start()
        if self._is_service_session:
            tw = threading.Thread(target=self._watch_shared_config_loop, daemon=True)
            tw.start()

    def stop(self):
        self.running = False
        self.clip_sync.stop()
        if self.loop and self.ws:
            try:
                asyncio.run_coroutine_threadsafe(self.ws.close(), self.loop)
            except Exception:
                pass

    def update_password(self, new_pass: str):
        self.cfg["password"] = new_pass
        save_config(self.cfg)
        if self.loop and self.ws and not self.ws.closed:
            asyncio.run_coroutine_threadsafe(
                self.ws.send_json({"type": "update_host", "password": new_pass}),
                self.loop,
            )

    def update_server(self, new_url: str):
        self.cfg["server_url"] = new_url.strip()
        save_config(self.cfg)
        if self.loop and self.ws and not self.ws.closed:
            asyncio.run_coroutine_threadsafe(self.ws.close(), self.loop)

    def _run_thread(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main_loop())

    def _get_active_monitor(self):
        for m in self.monitors:
            if m["index"] == self.monitor_idx:
                return m
        return self.monitors[0]

    def _handle_control(self, msg: dict):
        _attach_desktop()
        mtype = msg.get("type")
        mon = self._get_active_monitor()
        ox, oy = mon.get("left", 0), mon.get("top", 0)

        try:
            if mtype == "mouse_move":
                wsu.win32_mouse_move(ox + int(msg["x"]), oy + int(msg["y"]))
            elif mtype == "mouse_down":
                wsu.win32_mouse_btn(ox + int(msg["x"]), oy + int(msg["y"]), msg.get("button", "left"), True)
            elif mtype == "mouse_up":
                wsu.win32_mouse_btn(ox + int(msg["x"]), oy + int(msg["y"]), msg.get("button", "left"), False)
            elif mtype == "mouse_wheel":
                wsu.win32_mouse_wheel(int(msg.get("delta", 0)))
            elif mtype == "key_down":
                k = str(msg.get("key", "")).strip().lower()
                if k:
                    self._held_modifiers.add(k)
                    if not wsu.win32_key_event(k, True):
                        pyautogui.keyDown(k, _pause=False)
            elif mtype == "key_up":
                k = str(msg.get("key", "")).strip().lower()
                if k:
                    self._held_modifiers.discard(k)
                    if not wsu.win32_key_event(k, False):
                        pyautogui.keyUp(k, _pause=False)
            elif mtype == "release_modifiers":
                self._release_held_modifiers()
            elif mtype == "key_press":
                k = str(msg.get("key", "")).strip().lower()
                if k and not wsu.win32_key_press(k):
                    pyautogui.press(k, _pause=False)
            elif mtype == "hotkey":
                keys = msg.get("keys", [])
                norm_k = {str(k).strip().lower() for k in (keys or [])}
                # Barreira anti-corrida estilo AnyDesk: se Ctrl+V chegar enquanto arquivos do clipboard
                # ainda estao baixando do servidor, segura o Ctrl+V e dispara logo apos SetClipboardData!
                if ("ctrl" in norm_k or "control" in norm_k) and "v" in norm_k and "alt" not in norm_k and "shift" not in norm_k and "win" not in norm_k:
                    if self.clip_sync.defer_paste_if_receiving():
                        self._release_held_modifiers()
                        return
                if keys and not wsu.win32_hotkey(keys):
                    pyautogui.hotkey(*keys, _pause=False)
                if ("ctrl" in norm_k or "control" in norm_k) and ("c" in norm_k or "x" in norm_k):
                    self.clip_sync.nudge_check()
            elif mtype == "type_text":
                txt = str(msg.get("text", ""))
                if not txt:
                    return
                if len(txt) <= 16 or wsu.is_running_as_system():
                    wsu.win32_type_unicode(txt)
                else:
                    set_clipboard_and_paste(txt)
            elif mtype == "cad":
                if not wsu.win32_send_cad():
                    wsu.win32_hotkey(["ctrl", "shift", "esc"])
            elif mtype == "request_elevation":
                if not wsu.is_running_as_system():
                    mode = str(msg.get("mode", "service")).lower()
                    save_config(self.cfg)
                    cfg_src = str(_active_config_file())
                    args = ["--install-service", "--config-file", cfg_src] if mode == "service" else ["--restarted"]
                    if "--background" in sys.argv or "--minimized" in sys.argv:
                        args.append("--background")
                    if wsu.request_uac_relaunch(args):
                        _release_single_instance_mutex()
                        self.running = False
                        os._exit(0)
            elif mtype == "set_quality":
                self.quality = max(18, min(92, int(msg.get("quality", 66))))
                self.scale = max(0.35, min(1.0, float(msg.get("scale", 1.0))))
                if "maxWidth" in msg and msg.get("maxWidth") is not None:
                    self.max_width = max(0, min(3840, int(msg.get("maxWidth", 1920))))
                else:
                    self.max_width = 1024 if self.quality <= 42 else (1366 if self.quality <= 56 else 1920)
                self.fps = max(4, min(30, int(msg.get("fps", 18))))
                if "supportsDelta" in msg:
                    self._supports_delta = bool(msg.get("supportsDelta"))
                self._prev_img = None
                self._force_frame = True
                self._idle_refined = False
            elif mtype == "request_keyframe":
                self._prev_img = None
                self._force_frame = True
                self._idle_refined = False
            elif mtype == "select_monitor":
                self.monitor_idx = int(msg.get("monitor", 1))
                self._prev_img = None
                self._force_frame = True
                self._idle_refined = False
        except Exception:
            pass

    def _grab_with_cached_mss(self, mon: dict):
        sct = getattr(_THREAD_LOCAL, "sct", None)
        if sct is None:
            sct = mss.mss()
            _THREAD_LOCAL.sct = sct
        try:
            raw = sct.grab(mon)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            try:
                sct.close()
            except Exception:
                pass
            _THREAD_LOCAL.sct = None
            raise

    def _capture_frame(self):
        switched = _attach_desktop()
        if switched:
            self._prev_img = None
            self._force_frame = True
        mon = self._get_active_monitor()
        img = None
        last_err = None
        capture_fns = (
            (
                lambda: wsu.capture_active_desktop_gdi(mon),
                lambda: self._grab_with_cached_mss(mon),
                lambda: ImageGrab.grab(),
            )
            if wsu.is_running_as_system()
            else (
                lambda: self._grab_with_cached_mss(mon),
                lambda: wsu.capture_active_desktop_gdi(mon),
                lambda: ImageGrab.grab(),
                lambda: pyautogui.screenshot(),
            )
        )
        for fn in capture_fns:
            try:
                img = fn()
                if img is not None:
                    break
            except Exception as e:
                last_err = e
        if img is None:
            raise RuntimeError(f"Falha ao capturar tela: {last_err}")

        orig_w, orig_h = img.size
        eff_scale = self.scale
        if self.max_width > 0 and orig_w * eff_scale > self.max_width:
            eff_scale = self.max_width / float(orig_w)

        if eff_scale < 0.99:
            new_w = max(320, int(orig_w * eff_scale))
            new_h = max(240, int(orig_h * eff_scale))
            img = img.resize((new_w, new_h), Image.Resampling.BICUBIC)

        now = time.perf_counter()
        # Qualidade adaptativa suave: se a internet oscilou, reduz levemente a qualidade por 3s para evitar travadas
        eff_q = max(24, self.quality - 10) if now < self._slow_net_until else self.quality
        # Chroma subsampling inteligente: 4:4:4 (0) para texto/UI nitido no Normal/HD, 4:2:2 (1) no Leve, 4:2:0 (2) no Ultra Leve
        eff_sub = 0 if eff_q >= 58 else (1 if eff_q >= 46 else 2)

        # Motor Delta Dirty-Rect estilo AnyDesk: envia APENAS a área que mudou (10x a 90x menos banda!)
        if (
            self._supports_delta
            and not self._force_frame
            and self._prev_img is not None
            and self._prev_img.size == img.size
        ):
            diff = ImageChops.difference(img, self._prev_img)
            bbox = diff.getbbox()
            if bbox is None:
                # Refinamento progressivo (Idle Crisp): apos ~0.42s parada, envia 1 unico frame 4:4:4 nitido sem custo continuo de banda
                if not self._idle_refined and (now - self._last_motion_ts) >= 0.42 and now >= self._slow_net_until:
                    self._idle_refined = True
                    self._last_keyframe_ts = now
                    crisp_q = min(88, max(self.quality + 16, 72))
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=crisp_q, subsampling=0, optimize=True)
                    header = struct.pack(">II", orig_w, orig_h)
                    return header + buf.getvalue()
                return None

            self._last_motion_ts = now
            self._idle_refined = False

            sw, sh = img.size
            x1 = max(0, (bbox[0] - 8) & ~7)
            y1 = max(0, (bbox[1] - 8) & ~7)
            x2 = min(sw, ((bbox[2] + 15) & ~7))
            y2 = min(sh, ((bbox[3] + 15) & ~7))
            pw, ph = x2 - x1, y2 - y1
            dirty_ratio = (pw * ph) / float(max(1, sw * sh))

            # Envia keyframe completo a cada 4s (mantém gravação MP4 nítida e limpa) ou se mudou >= 48% da tela
            need_keyframe = (now - self._last_keyframe_ts) >= 4.0 or dirty_ratio >= 0.48
            if not need_keyframe and pw > 0 and ph > 0:
                patch = img.crop((x1, y1, x2, y2))
                buf = io.BytesIO()
                patch_q = min(84, eff_q + 6)
                patch_sub = 0 if patch_q >= 54 else (1 if patch_q >= 44 else 2)
                patch.save(
                    buf,
                    format="JPEG",
                    quality=patch_q,
                    subsampling=patch_sub,
                    optimize=(pw * ph <= 400000),
                )
                self._prev_img = img
                header = struct.pack(">IIIHHHHHH", DELTA_MAGIC, orig_w, orig_h, x1, y1, pw, ph, sw, sh)
                return header + buf.getvalue()
        else:
            # Fallback para clientes antigos sem delta: skip se thumbnail igual
            thumb = img.resize((64, 36), Image.Resampling.NEAREST).tobytes()
            h = hashlib.md5(thumb).digest()
            if not self._force_frame and h == self._last_hash:
                if not self._idle_refined and (now - self._last_motion_ts) >= 0.42 and now >= self._slow_net_until:
                    self._idle_refined = True
                    self._last_keyframe_ts = now
                    crisp_q = min(88, max(self.quality + 16, 72))
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=crisp_q, subsampling=0, optimize=True)
                    header = struct.pack(">II", orig_w, orig_h)
                    return header + buf.getvalue()
                return None
            self._last_hash = h
            self._last_motion_ts = now

        self._prev_img = img
        self._force_frame = False
        self._last_keyframe_ts = now
        self._last_motion_ts = now
        self._idle_refined = (eff_q >= 82 and eff_sub == 0)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=eff_q, subsampling=eff_sub, optimize=True)
        header = struct.pack(">II", orig_w, orig_h)
        return header + buf.getvalue()

    async def _stream_loop(self, ws):
        while self.running and not ws.closed:
            if self.viewer_count <= 0:
                self._prev_img = None
                await asyncio.sleep(0.2)
                continue

            t0 = time.perf_counter()
            send_dt = 0.0
            try:
                frame_bytes = await self.loop.run_in_executor(self._cap_exec, self._capture_frame)
                if frame_bytes is not None:
                    ts_send = time.perf_counter()
                    await ws.send_bytes(frame_bytes)
                    send_dt = time.perf_counter() - ts_send
                    if send_dt > 0.14:
                        self._slow_net_until = time.perf_counter() + 3.0
            except Exception:
                await asyncio.sleep(0.25)

            eff_fps = max(6, int(self.fps * 0.7)) if time.perf_counter() < self._slow_net_until else self.fps
            target_dt = 1.0 / max(1, eff_fps)
            elapsed = time.perf_counter() - t0
            extra_wait = min(0.14, send_dt * 0.45) if send_dt > 0.08 else 0.0
            await asyncio.sleep(max(0.005, target_dt - elapsed + extra_wait))

    async def _watch_sinet_info_loop(self, ws, initial_info: dict):
        last_key = (
            str((initial_info or {}).get("company") or ""),
            str((initial_info or {}).get("suggestedAlias") or ""),
        )
        while self.running and not ws.closed:
            await asyncio.sleep(5)
            try:
                info = load_sinet_client_info()
                cur_key = (info.get("company", ""), info.get("suggestedAlias", ""))
                if (cur_key[0] or cur_key[1]) and cur_key != last_key:
                    await ws.send_json({
                        "type": "update_host",
                        "company": cur_key[0],
                        "suggestedAlias": cur_key[1],
                    })
                    last_key = cur_key
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def _main_loop(self):
        while self.running:
            url = self.cfg["server_url"]
            self.on_status("connecting", f"Conectando a {url}...")
            try:
                timeout = aiohttp.ClientTimeout(total=None, sock_connect=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.ws_connect(url, heartbeat=20, max_msg_size=64 * 1024 * 1024) as ws:
                        self.ws = ws
                        self.monitors = get_monitors_info()
                        sinet_info = load_sinet_client_info()
                        await ws.send_json({
                            "type": "register_host",
                            "id": self.cfg["id"],
                            "password": self.cfg["password"],
                            "hostname": socket.gethostname(),
                            "windowsUser": getpass.getuser(),
                            "os": f"{platform.system()} {platform.release()}",
                            "clientVersion": CLIENT_VERSION,
                            "privilegeLevel": wsu.get_privilege_level(),
                            "screens": self.monitors,
                            "company": sinet_info.get("company", ""),
                            "suggestedAlias": sinet_info.get("suggestedAlias", ""),
                        })

                        stream_task = asyncio.create_task(self._stream_loop(ws))
                        sinet_watch_task = asyncio.create_task(self._watch_sinet_info_loop(ws, sinet_info))
                        try:
                            async for ws_msg in ws:
                                if ws_msg.type == aiohttp.WSMsgType.TEXT:
                                    data = json.loads(ws_msg.data)
                                    mtype = data.get("type")
                                    if mtype == "registered":
                                        self.on_status("online", "Online — Pronto para acesso remoto")
                                    elif mtype == "viewer_joined":
                                        self.viewer_count = int(data.get("viewerCount", 1))
                                        self.quality = max(18, min(92, int(data.get("quality", 66))))
                                        self.scale = max(0.35, min(1.0, float(data.get("scale", 1.0))))
                                        if "maxWidth" in data and data.get("maxWidth") is not None:
                                            self.max_width = max(0, min(3840, int(data.get("maxWidth", 1920))))
                                        else:
                                            self.max_width = 1024 if self.quality <= 42 else (1366 if self.quality <= 56 else 1920)
                                        self.fps = max(4, min(30, int(data.get("fps", 18))))
                                        self._supports_delta = bool(data.get("supportsDelta", False))
                                        self._prev_img = None
                                        self._force_frame = True
                                        self._idle_refined = False
                                        self.clip_sync.reset_baseline()
                                        self.on_status(
                                            "active",
                                            f"Em acesso remoto ({self.viewer_count} conectado)",
                                        )
                                    elif mtype == "viewer_left":
                                        self.viewer_count = int(data.get("viewerCount", 0))
                                        if self.viewer_count <= 0:
                                            self._release_held_modifiers()
                                            self.on_status("online", "Online — Pronto para acesso remoto")
                                        else:
                                            self.on_status(
                                                "active",
                                                f"Em acesso remoto ({self.viewer_count} conectado)",
                                            )
                                    elif mtype == "clipboard_sync":
                                        self.clip_sync.apply_remote_clipboard(data)
                                    elif mtype == "ai_request":
                                        async def _run_ai(req_msg):
                                            try:
                                                ai_resp = await asyncio.to_thread(self._execute_ai_request_sync, req_msg)
                                            except Exception as exc:
                                                ai_resp = {
                                                    "type": "ai_response",
                                                    "reqId": req_msg.get("reqId"),
                                                    "ok": False,
                                                    "error": str(exc),
                                                }
                                            if not ws.closed:
                                                await ws.send_json(ai_resp)
                                        asyncio.create_task(_run_ai(data))
                                    else:
                                        await self.loop.run_in_executor(self._inp_exec, self._handle_control, data)
                                elif ws_msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                    break
                        finally:
                            self.viewer_count = 0
                            stream_task.cancel()
                            sinet_watch_task.cancel()
                            self.ws = None
                            close_code = getattr(ws, "close_code", None)
                        if close_code == 4001 and self.running:
                            # Outra sessao do mesmo ID assumiu; aguarda mais para evitar loop
                            await asyncio.sleep(12)
                            continue
            except Exception as e:
                self.on_status("offline", f"Reconectando... ({type(e).__name__})")

            if self.running:
                await asyncio.sleep(3)


class RemoteDeskUI:
    def __init__(self, start_background: bool = False):
        # Ativa suporte High-DPI no Windows 10/11 para fonte e controles nítidos sem ficar espremido
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

        self.cfg = load_config()
        # Nao escreve no Registro automaticamente ao abrir (evita falso-positivo em antivirus)

        self.root = tk.Tk()
        self.root.title("RemoteDesk — Cliente de Suporte")
        self.root.configure(bg="#0b1120")
        self.root.resizable(True, True)
        # Escala proporcional ao DPI real do Windows (100%, 125%, 150%, 200%...)
        try:
            dpi = float(self.root.winfo_fpixels("1i"))
            scale = max(1.0, dpi / 96.0)
        except Exception:
            scale = 1.0
        self._scale = scale
        s = lambda px: max(1, int(round(px * scale)))

        # Variáveis das configurações técnicas (ficam dentro do modal ⚙ Configurações)
        self.srv_var = tk.StringVar(value=self.cfg["server_url"])
        self.allow_ai_var = tk.BooleanVar(value=bool(self.cfg.get("allow_ai", True)))
        self.auto_update_var = tk.BooleanVar(value=bool(self.cfg.get("auto_update", True)))
        self._settings_win = None

        # Header amplo e moderno
        hdr = tk.Frame(self.root, bg="#1e293b", padx=s(24), pady=s(16))
        hdr.pack(fill="x")

        brand_left = tk.Frame(hdr, bg="#1e293b")
        brand_left.pack(side="left")
        badge = tk.Label(
            brand_left, text="RD", font=("Segoe UI", 14, "bold"),
            fg="#ffffff", bg="#ef4444", width=3, pady=s(3)
        )
        badge.pack(side="left", padx=(0, s(12)))
        title_col = tk.Frame(brand_left, bg="#1e293b")
        title_col.pack(side="left")
        tk.Label(
            title_col, text=f"RemoteDesk  v{CLIENT_VERSION}", font=("Segoe UI", 16, "bold"),
            fg="#f8fafc", bg="#1e293b"
        ).pack(anchor="w")
        tk.Label(
            title_col, text=f"Computador: {socket.gethostname()} • Usuário: {getpass.getuser()}",
            font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w")

        # Lado direito do cabeçalho: badge de status + botão discreto de configurações
        hdr_right = tk.Frame(hdr, bg="#1e293b")
        hdr_right.pack(side="right", padx=(s(16), 0))

        tk.Button(
            hdr_right,
            text="⚙",
            command=self.open_settings,
            bg="#0f172a",
            fg="#94a3b8",
            activebackground="#334155",
            activeforeground="#ffffff",
            font=("Segoe UI", 12),
            relief="flat",
            padx=s(10),
            pady=s(4),
            highlightbackground="#334155",
            highlightthickness=1,
            cursor="hand2",
        ).pack(side="right", padx=(s(8), 0))

        pill = tk.Frame(hdr_right, bg="#0f172a", padx=s(12), pady=s(6), highlightbackground="#334155", highlightthickness=1)
        pill.pack(side="right")
        self.hdr_dot = tk.Label(pill, text="●", font=("Segoe UI", 10), fg="#f59e0b", bg="#0f172a")
        self.hdr_dot.pack(side="left", padx=(0, s(6)))
        self.hdr_state = tk.Label(pill, text="Conectando", font=("Segoe UI", 9, "bold"), fg="#e2e8f0", bg="#0f172a")
        self.hdr_state.pack(side="left")

        # Corpo principal limpo (somente ID, Senha, Status e Ações)
        body = tk.Frame(self.root, bg="#0b1120", padx=s(26), pady=s(22))
        body.pack(fill="both", expand=True)

        # --- CARD 1: IDENTIFICADOR ---
        id_card = tk.Frame(body, bg="#1e293b", highlightbackground="#334155", highlightthickness=1, padx=s(22), pady=s(18))
        id_card.pack(fill="x", pady=(0, s(16)))
        tk.Label(
            id_card, text="SEU IDENTIFICADOR DE ACESSO (INFORME AO SUPORTE)",
            font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w", pady=(0, s(10)))

        id_row = tk.Frame(id_card, bg="#1e293b")
        id_row.pack(fill="x")
        self.lbl_id = tk.Label(
            id_row,
            text=format_id(self.cfg["id"]),
            font=("Segoe UI", 28, "bold"),
            fg="#f87171",
            bg="#1e293b",
        )
        self.lbl_id.pack(side="left", padx=(0, s(18)))

        tk.Button(
            id_row,
            text="📋 Copiar ID",
            command=self.copy_id,
            bg="#334155",
            fg="#f8fafc",
            activebackground="#475569",
            activeforeground="#ffffff",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=s(16),
            pady=s(9),
            cursor="hand2",
        ).pack(side="right", pady=s(2))

        # --- CARD 2: SENHA DE ACESSO ---
        pass_card = tk.Frame(body, bg="#1e293b", highlightbackground="#334155", highlightthickness=1, padx=s(22), pady=s(16))
        pass_card.pack(fill="x", pady=(0, s(16)))
        tk.Label(
            pass_card, text="SENHA DE ACESSO",
            font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b"
        ).pack(anchor="w", pady=(0, s(10)))

        pass_row = tk.Frame(pass_card, bg="#1e293b")
        pass_row.pack(fill="x")
        self.pass_var = tk.StringVar(value=self.cfg["password"])
        self.entry_pass = tk.Entry(
            pass_row,
            textvariable=self.pass_var,
            font=("Segoe UI", 15, "bold"),
            bg="#0f172a",
            fg="#f8fafc",
            insertbackground="#f8fafc",
            relief="flat",
            highlightbackground="#334155",
            highlightthickness=1,
            width=14,
        )
        self.entry_pass.pack(side="left", fill="x", expand=True, ipady=s(7), padx=(0, s(10)))

        tk.Button(
            pass_row, text="Salvar", command=self.save_pass,
            bg="#2563eb", fg="white", activebackground="#1d4ed8", activeforeground="white",
            font=("Segoe UI", 10, "bold"), relief="flat", padx=s(16), pady=s(8), cursor="hand2"
        ).pack(side="left", padx=(0, s(8)))
        tk.Button(
            pass_row, text="🔄 Nova", command=self.regen_pass,
            bg="#334155", fg="white", activebackground="#475569", activeforeground="white",
            font=("Segoe UI", 10), relief="flat", padx=s(14), pady=s(8), cursor="hand2"
        ).pack(side="left")

        # --- BARRA DE STATUS ---
        status_frame = tk.Frame(body, bg="#111827", highlightbackground="#334155", highlightthickness=1, padx=s(16), pady=s(12))
        status_frame.pack(fill="x", pady=(0, s(14)))

        self.dot = tk.Label(status_frame, text="●", font=("Segoe UI", 12), fg="#f59e0b", bg="#111827")
        self.dot.pack(side="left", padx=(0, s(10)))
        self.lbl_status = tk.Label(status_frame, text="Iniciando conexão...", font=("Segoe UI", 10), fg="#e2e8f0", bg="#111827")
        self.lbl_status.pack(side="left")

        # Banners de instalacao (Servico Completo UAC/Admin estilo AnyDesk + Instalacao Rapida sem Admin)
        self.autostart_var = tk.BooleanVar(value=is_user_autostart_enabled())
        self._service_mode = wsu.is_service_agent_active() or wsu.is_service_running()
        self.install_banner = None
        self.service_banner = None
        if not self._service_mode:
            self.service_banner = tk.Button(
                body,
                text="🛡️ Instalar Serviço Completo (Permite UAC Sim/Não e Admin — igual AnyDesk)",
                command=self.install_service_click,
                bg="#15803d",
                fg="#ffffff",
                activebackground="#166534",
                activeforeground="#ffffff",
                relief="flat",
                padx=s(16),
                pady=s(10),
                cursor="hand2",
                font=("Segoe UI", 10, "bold"),
            )
            self.service_banner.pack(fill="x", pady=(0, s(8)))
            if not self.autostart_var.get():
                self.install_banner = tk.Button(
                    body,
                    text="📌 Instalar Rápido (sem Admin — iniciar na bandeja)",
                    command=self.install_on_pc,
                    bg="#1d4ed8",
                    fg="#ffffff",
                    activebackground="#1e40af",
                    activeforeground="#ffffff",
                    relief="flat",
                    padx=s(16),
                    pady=s(9),
                    cursor="hand2",
                    font=("Segoe UI", 9, "bold"),
                )
                self.install_banner.pack(fill="x", pady=(0, s(12)))
        elif getattr(sys, "frozen", False):
            # Se o servico ja esta rodando, mas o usuario abriu uma versao mais nova do .exe, oferece atualizar o servico em 1 clique!
            try:
                cur_p = Path(sys.executable).resolve()
                svc_p = wsu.SERVICE_EXE.resolve()
                if cur_p != svc_p and (not svc_p.exists() or _sha256_file(cur_p) != _sha256_file(svc_p)):
                    self.service_banner = tk.Button(
                        body,
                        text=f"🔄 Atualizar Serviço Instalado para v{CLIENT_VERSION} (Corrige UAC Sim/Não)",
                        command=self.install_service_click,
                        bg="#d97706",
                        fg="#ffffff",
                        activebackground="#b45309",
                        activeforeground="#ffffff",
                        relief="flat",
                        padx=s(16),
                        pady=s(10),
                        cursor="hand2",
                        font=("Segoe UI", 10, "bold"),
                    )
                    self.service_banner.pack(fill="x", pady=(0, s(10)))
            except Exception:
                pass

        # --- RODAPÉ COM AÇÕES ---
        footer = tk.Frame(body, bg="#0b1120")
        footer.pack(fill="x", side="bottom")
        tk.Button(
            footer,
            text="Ocultar p/ Bandeja (Tray)",
            command=self.minimize_bg,
            bg="#334155", fg="#f8fafc", activebackground="#475569", activeforeground="#ffffff",
            relief="flat", padx=s(16), pady=s(9), cursor="hand2", font=("Segoe UI", 10),
        ).pack(side="left")
        tk.Button(
            footer,
            text="Encerrar Agente",
            command=self.force_exit,
            bg="#7f1d1d", fg="#fecaca", activebackground="#991b1b", activeforeground="#ffffff",
            relief="flat", padx=s(16), pady=s(9), cursor="hand2", font=("Segoe UI", 10, "bold"),
        ).pack(side="right")

        # Ícone próprio RD (vermelho) na janela e na bandeja do Windows (System Tray)
        self._tray_icon = None
        self._tray_img = self._create_rd_icon()
        try:
            self._tk_icon = ImageTk.PhotoImage(self._tray_img)
            self.root.iconphoto(True, self._tk_icon)
        except Exception:
            pass
        self._start_tray()

        # Calcula o tamanho exato após montar os widgets (garante zero corte em qualquer DPI: 100% a 250%)
        self.root.update_idletasks()
        scr_w = self.root.winfo_screenwidth()
        scr_h = self.root.winfo_screenheight()
        req_w = self.root.winfo_reqwidth()
        req_h = self.root.winfo_reqheight()
        win_w = min(scr_w - s(60), max(s(580), req_w + s(48)))
        win_h = min(scr_h - s(90), max(s(440), req_h + s(28)))
        pos_x = max(20, (scr_w - win_w) // 2)
        pos_y = max(20, (scr_h - win_h) // 2)
        self.root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        self.root.minsize(min(win_w, req_w + s(20)), min(win_h, req_h + s(16)))

        self._is_hidden = False
        if start_background:
            self.minimize_bg()

        if self._service_mode:
            # O Servico SYSTEM ja esta conectado e servindo este ID (nao abre WebSocket duplicado!)
            self.agent = None
            self.set_status("online", "🛡️ Serviço Ativo — UAC (Sim/Não) e Admin liberados")
        else:
            self.agent = RemoteDeskAgent(self.cfg, self.set_status)
            self.agent.start()

        # Ao clicar em Fechar (X) ou Minimizar (_), esconde da barra de tarefas e fica só no Tray perto do relógio
        self.root.protocol("WM_DELETE_WINDOW", self.minimize_bg)
        self.root.bind("<Unmap>", self._on_unmap)

    @staticmethod
    def _create_rd_icon() -> Image.Image:
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([2, 2, 62, 62], radius=14, fill=(239, 68, 68, 255))
        try:
            font = ImageFont.truetype("segoeuib.ttf", 28)
        except Exception:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), "RD", font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        draw.text(((64 - tw) / 2 - bbox[0], (64 - th) / 2 - bbox[1] - 1), "RD", fill=(255, 255, 255, 255), font=font)
        return img

    def _start_tray(self):
        if pystray is None:
            return
        try:
            menu = pystray.Menu(
                pystray.MenuItem("Abrir RemoteDesk", lambda icon, item: self.root.after(0, self.restore_window), default=True),
                pystray.MenuItem(f"Copiar ID ({format_id(self.cfg['id'])})", lambda icon, item: self.root.after(0, self.copy_id)),
                pystray.MenuItem("Verificar atualização", lambda icon, item: self.root.after(0, self.manual_check_update)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Encerrar Agente", lambda icon, item: self.root.after(0, self.force_exit)),
            )
            self._tray_icon = pystray.Icon(
                "RemoteDeskClient",
                self._tray_img,
                f"RemoteDesk — ID {format_id(self.cfg['id'])}",
                menu,
            )
            self._tray_icon.run_detached()
        except Exception:
            self._tray_icon = None

    def _on_unmap(self, event=None):
        if event is not None and event.widget is not self.root:
            return
        if not self._is_hidden and self.root.state() == "iconic" and self._tray_icon is not None:
            self.root.after(10, self.minimize_bg)

    def restore_window(self):
        self._is_hidden = False
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def open_settings(self):
        if self._settings_win and self._settings_win.winfo_exists():
            self._settings_win.lift()
            self._settings_win.focus_force()
            return

        s = lambda px: max(1, int(round(px * self._scale)))
        win = tk.Toplevel(self.root)
        win.title("Configurações — RemoteDesk")
        win.configure(bg="#0b1120")
        win.transient(self.root)
        win.grab_set()
        win.resizable(True, False)
        self._settings_win = win

        hdr = tk.Frame(win, bg="#1e293b", padx=s(20), pady=s(14))
        hdr.pack(fill="x")
        tk.Label(hdr, text="⚙  Configurações Técnicas", font=("Segoe UI", 13, "bold"), fg="#f8fafc", bg="#1e293b").pack(anchor="w")

        box = tk.Frame(win, bg="#0b1120", padx=s(22), pady=s(18))
        box.pack(fill="both", expand=True)

        # Servidor de conexão
        srv_card = tk.Frame(box, bg="#1e293b", highlightbackground="#334155", highlightthickness=1, padx=s(18), pady=s(14))
        srv_card.pack(fill="x", pady=(0, s(14)))
        tk.Label(srv_card, text="SERVIDOR DE CONEXÃO", font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b").pack(anchor="w", pady=(0, s(8)))
        srv_row = tk.Frame(srv_card, bg="#1e293b")
        srv_row.pack(fill="x")
        tk.Entry(
            srv_row,
            textvariable=self.srv_var,
            font=("Segoe UI", 10),
            bg="#0f172a",
            fg="#cbd5e1",
            insertbackground="#f8fafc",
            relief="flat",
            highlightbackground="#334155",
            highlightthickness=1,
            width=32,
        ).pack(side="left", fill="x", expand=True, ipady=s(7), padx=(0, s(10)))
        tk.Button(
            srv_row,
            text="Aplicar",
            command=self.save_server,
            bg="#2563eb",
            fg="white",
            activebackground="#1d4ed8",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=s(16),
            pady=s(7),
            cursor="hand2",
        ).pack(side="right")

        # Preferências técnicas
        opt_card = tk.Frame(box, bg="#1e293b", highlightbackground="#334155", highlightthickness=1, padx=s(18), pady=s(14))
        opt_card.pack(fill="x", pady=(0, s(16)))
        tk.Label(opt_card, text="PREFERÊNCIAS DO AGENTE", font=("Segoe UI", 9, "bold"), fg="#94a3b8", bg="#1e293b").pack(anchor="w", pady=(0, s(8)))
        tk.Checkbutton(
            opt_card,
            text="  🤖 Permitir controle otimizado por Agente de IA",
            variable=self.allow_ai_var,
            command=self.toggle_ai,
            bg="#1e293b", fg="#f1f5f9", selectcolor="#0f172a",
            activebackground="#1e293b", activeforeground="#ffffff",
            font=("Segoe UI", 10), cursor="hand2",
        ).pack(anchor="w", pady=(0, s(6)))
        tk.Checkbutton(
            opt_card,
            text="  ⚡ Iniciar automaticamente na bandeja com o Windows",
            variable=self.autostart_var,
            command=self.toggle_autostart,
            bg="#1e293b", fg="#f1f5f9", selectcolor="#0f172a",
            activebackground="#1e293b", activeforeground="#ffffff",
            font=("Segoe UI", 10), cursor="hand2",
        ).pack(anchor="w", pady=(0, s(6)))
        tk.Checkbutton(
            opt_card,
            text="  🔄 Auto-atualizar cliente automaticamente (1× por dia)",
            variable=self.auto_update_var,
            command=self.toggle_auto_update,
            bg="#1e293b", fg="#f1f5f9", selectcolor="#0f172a",
            activebackground="#1e293b", activeforeground="#ffffff",
            font=("Segoe UI", 10), cursor="hand2",
        ).pack(anchor="w")

        # Card Servico do Windows (UAC / Admin estilo AnyDesk)
        svc_card = tk.Frame(box, bg="#1e293b", highlightbackground="#334155", highlightthickness=1, padx=s(18), pady=s(14))
        svc_card.pack(fill="x", pady=(0, s(14)))
        svc_inst, svc_run = wsu.query_service_state()
        svc_lbl = "🛡️ Serviço Completo ATIVO (UAC Sim/Não liberado)" if svc_run else ("🛡️ Serviço Instalado (parado)" if svc_inst else "MODO ADMINISTRADOR / SERVIÇO (UAC SIM/NÃO)")
        tk.Label(svc_card, text=svc_lbl, font=("Segoe UI", 9, "bold"), fg="#4ade80" if svc_run else "#94a3b8", bg="#1e293b").pack(anchor="w", pady=(0, s(8)))
        svc_row = tk.Frame(svc_card, bg="#1e293b")
        svc_row.pack(fill="x")
        tk.Button(
            svc_row, text="🛡️ Instalar/Atualizar Serviço (UAC)", command=lambda: (win.destroy(), self.install_service_click()),
            bg="#15803d", fg="white", activebackground="#166534", font=("Segoe UI", 9, "bold"), relief="flat", padx=s(12), pady=s(6), cursor="hand2"
        ).pack(side="left", padx=(0, s(8)))
        if svc_inst:
            tk.Button(
                svc_row, text="Remover Serviço", command=lambda: (win.destroy(), self.uninstall_service_click()),
                bg="#7f1d1d", fg="#fecaca", activebackground="#991b1b", font=("Segoe UI", 9), relief="flat", padx=s(10), pady=s(6), cursor="hand2"
            ).pack(side="left")
        else:
            tk.Button(
                svc_row, text="⚡ Elevar p/ Admin agora", command=lambda: (win.destroy(), self.elevate_now_click()),
                bg="#334155", fg="white", activebackground="#475569", font=("Segoe UI", 9), relief="flat", padx=s(10), pady=s(6), cursor="hand2"
            ).pack(side="left")

        foot = tk.Frame(box, bg="#0b1120")
        foot.pack(fill="x")
        tk.Button(
            foot,
            text="🔍 Verificar atualização",
            command=self.manual_check_update,
            bg="#1d4ed8",
            fg="#ffffff",
            activebackground="#1e40af",
            activeforeground="#ffffff",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=s(14),
            pady=s(8),
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            foot,
            text="Fechar",
            command=win.destroy,
            bg="#334155",
            fg="#f8fafc",
            activebackground="#475569",
            activeforeground="#ffffff",
            font=("Segoe UI", 10, "bold"),
            relief="flat",
            padx=s(18),
            pady=s(8),
            cursor="hand2",
        ).pack(side="right")

        win.update_idletasks()
        rw = max(s(520), win.winfo_reqwidth() + s(32))
        rh = win.winfo_reqheight() + s(20)
        rx = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - rw) // 2)
        ry = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - rh) // 2)
        win.geometry(f"{rw}x{rh}+{rx}+{ry}")

    def copy_id(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.cfg["id"])
        self.lbl_status.config(text="ID copiado para a área de transferência!")

    def save_pass(self):
        val = self.pass_var.get().strip()
        if not val:
            messagebox.showwarning("Aviso", "A senha não pode ficar vazia.")
            return
        if self.agent:
            self.agent.update_password(val)
        else:
            self.cfg["password"] = val
            save_config(self.cfg)
        self.lbl_status.config(text="Senha atualizada!")

    def regen_pass(self):
        new_p = gen_password()
        self.pass_var.set(new_p)
        if self.agent:
            self.agent.update_password(new_p)
        else:
            self.cfg["password"] = new_p
            save_config(self.cfg)
        self.lbl_status.config(text="Nova senha gerada!")

    def save_server(self):
        url = self.srv_var.get().strip()
        if not url.startswith(("ws://", "wss://")):
            messagebox.showwarning("Aviso", "A URL deve começar com ws:// ou wss://")
            return
        if self.agent:
            self.agent.update_server(url)
        else:
            self.cfg["server_url"] = url
            save_config(self.cfg)
            self.lbl_status.config(text="Servidor atualizado (o Serviço reconectará em instantes)!")

    def toggle_ai(self):
        enabled = self.allow_ai_var.get()
        if self.agent:
            self.agent.set_allow_ai(enabled)
        else:
            self.cfg["allow_ai"] = bool(enabled)
            save_config(self.cfg)
        self.lbl_status.config(
            text="Agente de IA autorizado!" if enabled else "Agente de IA bloqueado."
        )

    def install_service_click(self):
        if wsu.is_running_as_admin():
            save_config(self.cfg)
            ok, msg = wsu.install_windows_service(self.cfg, STARTUP_LNK, DESKTOP_LNK, create_windows_shortcut)
            if ok:
                if self.agent:
                    self.agent.stop()
                    self.agent = None
                self._service_mode = True
                for b in (self.service_banner, self.install_banner):
                    if b is not None:
                        try:
                            b.pack_forget()
                        except Exception:
                            pass
                self.set_status("online", "🛡️ Serviço Ativo — UAC (Sim/Não) e Admin liberados")
                messagebox.showinfo("Serviço RemoteDesk Instalado", msg)
            else:
                messagebox.showwarning("Serviço RemoteDesk", msg)
            return

        # Salva config atual antes de elevar e passa o caminho exato via --config-file (mantem o mesmo ID e Senha!)
        save_config(self.cfg)
        if wsu.request_uac_relaunch(["--install-service", "--config-file", str(_active_config_file())]):
            self.force_exit()
        else:
            messagebox.showwarning(
                "Permissão Cancelada",
                "A permissão de Administrador foi cancelada.\nVocê ainda pode continuar usando no modo rápido normal.",
            )

    def uninstall_service_click(self):
        if not messagebox.askyesno("Remover Serviço", "Deseja desinstalar o Serviço Completo do Windows (SiNetRemoteDeskService)?"):
            return
        if wsu.is_running_as_admin():
            ok, msg = wsu.uninstall_windows_service()
            messagebox.showinfo("Serviço RemoteDesk", msg) if ok else messagebox.showwarning("Aviso", msg)
        else:
            wsu.request_uac_relaunch(["--uninstall-service"])

    def elevate_now_click(self):
        if wsu.is_running_as_admin() or self._service_mode:
            messagebox.showinfo("Modo Administrador", "Este computador já está com permissões de Administrador/Serviço ativas!")
            return
        save_config(self.cfg)
        if wsu.request_uac_relaunch(["--restarted"]):
            self.force_exit()

    def install_on_pc(self):
        ok, msg = install_user_autostart()
        self.autostart_var.set(is_user_autostart_enabled())
        self.lbl_status.config(text=msg)
        if ok:
            if self.install_banner is not None:
                try:
                    self.install_banner.pack_forget()
                except Exception:
                    pass
                self.install_banner = None
            messagebox.showinfo(
                "RemoteDesk Instalado",
                "Instalação concluída com sucesso (sem precisar de senha de Administrador)!\n\n"
                "• O aplicativo foi salvo em seu computador.\n"
                "• Atalho criado na Área de Trabalho.\n"
                "• Agora ele iniciará automaticamente escondido na bandeja perto do relógio sempre que o Windows ligar.",
            )
        else:
            messagebox.showwarning("Aviso", msg)

    def toggle_autostart(self):
        if self.autostart_var.get():
            ok, msg = install_user_autostart()
            if ok and self.install_banner is not None:
                try:
                    self.install_banner.pack_forget()
                except Exception:
                    pass
                self.install_banner = None
        else:
            ok, msg = remove_user_autostart()
        self.autostart_var.set(is_user_autostart_enabled())
        self.lbl_status.config(text=msg)

    def minimize_bg(self):
        if self._tray_icon is not None:
            self._is_hidden = True
            self.root.withdraw()
        else:
            self.root.iconify()

    def force_exit(self):
        try:
            if self._tray_icon is not None:
                self._tray_icon.stop()
                self._tray_icon = None
        except Exception:
            pass
        if self.agent:
            self.agent.stop()
        _release_single_instance_mutex()
        self.root.destroy()

    def set_status(self, state: str, text: str):
        colors = {
            "online": "#22c55e",
            "active": "#ef4444",
            "connecting": "#f59e0b",
            "offline": "#94a3b8",
        }
        labels = {
            "online": "Online",
            "active": "Em Sessão",
            "connecting": "Conectando",
            "offline": "Offline",
        }
        color = colors.get(state, "#94a3b8")
        short = labels.get(state, "Status")
        try:
            if self._tray_icon is not None:
                self._tray_icon.title = f"RemoteDesk ({short}) — ID {format_id(self.cfg['id'])}"
        except Exception:
            pass
        try:
            self.root.after(
                0,
                lambda: (
                    self.dot.config(fg=color),
                    self.lbl_status.config(text=text),
                    self.hdr_dot.config(fg=color),
                    self.hdr_state.config(text=short),
                ),
            )
        except Exception:
            pass

    def toggle_auto_update(self):
        enabled = self.auto_update_var.get()
        if self.agent:
            self.agent.set_auto_update(enabled)
        else:
            self.cfg["auto_update"] = bool(enabled)
            save_config(self.cfg)
        self.lbl_status.config(
            text="Auto-atualização diária ativada!" if enabled else "Auto-atualização automática desativada."
        )

    def manual_check_update(self):
        self.lbl_status.config(text="Verificando atualizações no servidor...")

        def _done(code, msg):
            def _ui():
                self.lbl_status.config(text=msg)
                if code != "updated":
                    messagebox.showinfo("Atualização — RemoteDesk", msg)
            try:
                self.root.after(0, _ui)
            except Exception:
                pass

        if self.agent:
            def _agent_done(code, msg):
                if code == "need_elevation":
                    self.root.after(0, lambda: self._elevate_for_update())
                    return
                _done(code, msg)
            self.agent.check_update_now(on_result=_agent_done)
        else:
            def _svc_check():
                if not getattr(sys, "frozen", False):
                    _done("uptodate", f"Modo desenvolvimento (v{CLIENT_VERSION}).")
                    return
                # Pede primeiro ao Servico SYSTEM (que tem permissao total em Program Files — zero UAC e zero PermissionError!)
                upd_trigger = wsu.SHARED_CONFIG_DIR / "check_update.now"
                upd_result = wsu.SHARED_CONFIG_DIR / "update_result.json"
                req_ts = time.time()
                try:
                    wsu.SHARED_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                    upd_trigger.write_text(str(req_ts), encoding="utf-8")
                    for _ in range(45):
                        time.sleep(0.5)
                        if upd_result.exists():
                            try:
                                res = json.loads(upd_result.read_text(encoding="utf-8"))
                                if float(res.get("ts", 0)) >= req_ts - 1.0:
                                    _done(res.get("code", "ok"), res.get("msg", "Concluído."))
                                    return
                            except Exception:
                                pass
                except Exception:
                    pass

                # Fallback para servico antigo que ainda nao escuta check_update.now: eleva via UAC para atualizar Program Files!
                exe_t = wsu.SERVICE_EXE if wsu.SERVICE_EXE.exists() else Path(sys.executable)
                code, msg = check_and_apply_client_update(
                    exe_t,
                    self.cfg.get("server_url", DEFAULT_SERVER_URL),
                    current_version=CLIENT_VERSION,
                    is_busy_fn=lambda: False,
                )
                if code == "need_elevation":
                    self.root.after(0, lambda: self._elevate_for_update())
                    return
                _done(code, msg)
            threading.Thread(target=_svc_check, daemon=True).start()

    def _elevate_for_update(self):
        self.lbl_status.config(text="Solicitando permissão de Administrador para atualizar...")
        if wsu.request_uac_relaunch(["--apply-update"]):
            self.lbl_status.config(text="Atualização em andamento com privilégios de Administrador...")
        else:
            self.lbl_status.config(text="Atualização cancelada pelo usuário.")
            messagebox.showwarning("Atualização — RemoteDesk", "Permissão de Administrador necessária para atualizar em Program Files.")

    def run(self):
        self.root.mainloop()


def _ensure_single_instance(bg_mode: bool, restarted: bool = False):
    """Impede duas copias do RemoteDesk_Cliente abertas juntas no mesmo PC (causa de 'Host reconectado')."""
    global _SINGLE_MUTEX_HANDLE
    try:
        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        attempts = 18 if restarted else 1
        for i in range(attempts):
            mutex = kernel32.CreateMutexW(None, False, "Local\\SiNetRemoteDeskClient_SingleInstance")
            if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                try:
                    kernel32.CloseHandle(mutex)
                except Exception:
                    pass
                if i + 1 < attempts:
                    time.sleep(0.3)
                    continue
                if not bg_mode:
                    hwnd = (
                        user32.FindWindowW(None, "RemoteDesk — Cliente de Suporte")
                        or user32.FindWindowW(None, "RemoteDesk — Cliente")
                    )
                    if hwnd:
                        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                        user32.SetForegroundWindow(hwnd)
                return None
            _SINGLE_MUTEX_HANDLE = mutex
            return mutex
        return None
    except Exception:
        _SINGLE_MUTEX_HANDLE = True
        return True


def _run_service_agent_session():
    """Roda headless dentro da sessao ativa do usuario como NT AUTHORITY\\SYSTEM (suporte total UAC/Winlogon)."""
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, "Global\\SiNetRemoteDesk_ServiceAgent")
    if kernel32.GetLastError() == 183:
        wsu.svc_log("agent-session: outra copia ja esta ativa, encerrando.")
        return
    try:
        cfg = load_config()
        wsu.svc_log(f"agent-session iniciado: ID={cfg.get('id')} priv={wsu.get_privilege_level()} srv={cfg.get('server_url')}")
        agent = RemoteDeskAgent(cfg, lambda st, tx: wsu.svc_log(f"status[{st}]: {tx}"))
        agent.start()
        while agent.running:
            time.sleep(1.0)
    except Exception as exc:
        wsu.svc_log(f"agent-session erro fatal: {exc}")
    finally:
        if mutex:
            try:
                kernel32.CloseHandle(mutex)
            except Exception:
                pass


def _load_config_from_cli_arg() -> dict:
    if "--config-file" in sys.argv:
        try:
            idx = sys.argv.index("--config-file")
            if idx + 1 < len(sys.argv):
                p = Path(sys.argv[idx + 1])
                if p.exists():
                    cfg = json.loads(p.read_text(encoding="utf-8"))
                    if cfg.get("id") and cfg.get("server_url"):
                        return cfg
        except Exception:
            pass
    return load_config()


if __name__ == "__main__":
    _cleanup_old_update_files()
    if "--service" in sys.argv:
        wsu.run_windows_service()
        sys.exit(0)
    if "--agent-session" in sys.argv:
        _run_service_agent_session()
        sys.exit(0)
    if "--install-service" in sys.argv:
        cfg = _load_config_from_cli_arg()
        ok, msg = wsu.install_windows_service(cfg, STARTUP_LNK, DESKTOP_LNK, create_windows_shortcut)
        try:
            r = tk.Tk(); r.withdraw()
            messagebox.showinfo("Serviço RemoteDesk", msg) if ok else messagebox.showerror("Erro ao Instalar Serviço", msg)
            r.destroy()
        except Exception:
            pass
        if ok:
            time.sleep(1.0)
            RemoteDeskUI(start_background=False).run()
        sys.exit(0)
    if "--uninstall-service" in sys.argv:
        ok, msg = wsu.uninstall_windows_service()
        try:
            r = tk.Tk(); r.withdraw()
            messagebox.showinfo("Serviço RemoteDesk", msg) if ok else messagebox.showwarning("Serviço RemoteDesk", msg)
            r.destroy()
        except Exception:
            pass
        sys.exit(0)
    if "--apply-update" in sys.argv:
        cfg = load_config()
        exe_t = wsu.SERVICE_EXE if wsu.SERVICE_EXE.exists() else Path(sys.executable)
        code, msg = check_and_apply_client_update(
            exe_t,
            cfg.get("server_url", DEFAULT_SERVER_URL),
            current_version=CLIENT_VERSION,
            is_busy_fn=lambda: False,
            restart_fn=None,
        )
        if code == "updated" and wsu.is_service_installed():
            wsu.install_windows_service(cfg, STARTUP_LNK, DESKTOP_LNK, create_windows_shortcut)
            msg = "Atualização concluída e Serviço reiniciado com sucesso!"
        try:
            r = tk.Tk(); r.withdraw()
            messagebox.showinfo("Atualização — RemoteDesk", msg)
            r.destroy()
        except Exception:
            pass
        sys.exit(0)

    bg_mode = "--background" in sys.argv or "--minimized" in sys.argv
    restarted = "--restarted" in sys.argv
    _single_mutex = _ensure_single_instance(bg_mode, restarted=restarted)
    if _single_mutex is None:
        sys.exit(0)
    RemoteDeskUI(start_background=bg_mode).run()
