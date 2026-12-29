"""
Suporte nativo Windows 64-bit (pure ctypes, sem pywin32) para:
- Serviço do Windows (LocalSystem / NT AUTHORITY\\SYSTEM) estilo AnyDesk/TeamViewer
- TokenUIAccess = 1 + PYINSTALLER_RESET_ENVIRONMENT=1 no processo da sessão ativa
- Captura GDI 64-bit e interação com UAC ("Sim / Não" - Secure Desktop Winlogon) e janelas Admin
- Teclado e Mouse via Win32 SendInput + SetCursorPos (Windows, Ctrl, Shift, Alt, Ctrl+Alt+Del)
"""
import os
import sys
import json
import time
import ctypes
import shutil
import threading
import subprocess
from ctypes import wintypes
from pathlib import Path
from PIL import Image

SERVICE_NAME = "SiNetRemoteDeskService"
SERVICE_DISPLAY = "SiNet RemoteDesk - Suporte Remoto"
SERVICE_DESC = "Agente de acesso remoto SiNet RemoteDesk com suporte a janelas Administrador e UAC."

SERVICE_INSTALL_DIR = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "SiNetRemoteDesk"
SERVICE_EXE = SERVICE_INSTALL_DIR / "RemoteDesk_Cliente.exe"
SHARED_CONFIG_DIR = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "SiNetRemoteDesk"
SHARED_CONFIG_FILE = SHARED_CONFIG_DIR / "config.json"
SERVICE_LOG_FILE = SHARED_CONFIG_DIR / "service.log"

_TLS_DESKTOP = threading.local()

# --- Win32 constants ---
SC_MANAGER_ALL_ACCESS = 0xF003F
SC_MANAGER_CONNECT = 0x0001
SERVICE_ALL_ACCESS = 0xF01FF
SERVICE_QUERY_STATUS = 0x0004
SERVICE_WIN32_OWN_PROCESS = 0x00000010
SERVICE_AUTO_START = 0x00000002
SERVICE_ERROR_NORMAL = 0x00000001

SERVICE_STOPPED = 0x00000001
SERVICE_START_PENDING = 0x00000002
SERVICE_STOP_PENDING = 0x00000003
SERVICE_RUNNING = 0x00000004

SERVICE_ACCEPT_STOP = 0x00000001
SERVICE_ACCEPT_SHUTDOWN = 0x00000004
SERVICE_CONTROL_STOP = 0x00000001
SERVICE_CONTROL_SHUTDOWN = 0x00000005
SERVICE_CONTROL_INTERROGATE = 0x00000004

SERVICE_CONFIG_DESCRIPTION = 1
SERVICE_CONFIG_FAILURE_ACTIONS = 2
SC_ACTION_RESTART = 1

DESKTOP_ACCESS = 0x01FF
UOI_NAME = 2
TOKEN_SESSION_ID = 12
TOKEN_UI_ACCESS = 26
CREATE_UNICODE_ENVIRONMENT = 0x00000400

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0

# --- Declaracoes 64-bit obrigatorias (impede truncamento de HANDLE/HDC/HBITMAP em Python 64-bit!) ---
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)

_kernel32.GetCurrentProcess.argtypes = []
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.OpenMutexW.restype = wintypes.HANDLE
_kernel32.WTSGetActiveConsoleSessionId.argtypes = []
_kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
_kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_kernel32.GetExitCodeProcess.restype = wintypes.BOOL
_kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.TerminateProcess.restype = wintypes.BOOL
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD

_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int
_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.SetCursorPos.restype = wintypes.BOOL
_user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_user32.OpenInputDesktop.restype = wintypes.HANDLE
_user32.OpenDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_user32.OpenDesktopW.restype = wintypes.HANDLE
_user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
_user32.SetThreadDesktop.restype = wintypes.BOOL
_user32.CloseDesktop.argtypes = [wintypes.HANDLE]
_user32.CloseDesktop.restype = wintypes.BOOL
_user32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_user32.GetUserObjectInformationW.restype = wintypes.BOOL
_user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
_user32.MapVirtualKeyW.restype = wintypes.UINT
_user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
_user32.VkKeyScanW.restype = ctypes.c_short

_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
_gdi32.BitBlt.restype = wintypes.BOOL
_gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
_gdi32.GetDIBits.restype = ctypes.c_int
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL


def svc_log(msg: str):
    """Registra eventos do Servico/UAC em C:\\ProgramData\\SiNetRemoteDesk\\service.log (max 200 KB)."""
    try:
        SHARED_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if SERVICE_LOG_FILE.exists() and SERVICE_LOG_FILE.stat().st_size > 200 * 1024:
            SERVICE_LOG_FILE.write_text("", encoding="utf-8")
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(SERVICE_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] [pid={os.getpid()}] {msg}\n")
    except Exception:
        pass


def is_running_as_admin() -> bool:
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_running_as_system() -> bool:
    """
    Detecta se o processo esta rodando como LocalSystem (NT AUTHORITY\\SYSTEM / AUTORIDADE NT\\SISTEMA).
    Usa SID bem conhecido S-1-5-18 (WinLocalSystemSid=22), 100% independente do idioma do Windows!
    """
    if "--agent-session" in sys.argv:
        return True
    try:
        WinLocalSystemSid = 22
        sid_buf = ctypes.create_string_buffer(68)
        sid_sz = wintypes.DWORD(len(sid_buf))
        _advapi32.CreateWellKnownSid.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        _advapi32.CreateWellKnownSid.restype = wintypes.BOOL
        _advapi32.CheckTokenMembership.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL)]
        _advapi32.CheckTokenMembership.restype = wintypes.BOOL
        if _advapi32.CreateWellKnownSid(WinLocalSystemSid, None, sid_buf, ctypes.byref(sid_sz)):
            is_member = wintypes.BOOL(0)
            if _advapi32.CheckTokenMembership(None, sid_buf, ctypes.byref(is_member)) and is_member.value:
                return True
    except Exception:
        pass
    try:
        _advapi32.GetUserNameW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        _advapi32.GetUserNameW.restype = wintypes.BOOL
        buf = ctypes.create_unicode_buffer(256)
        sz = wintypes.DWORD(256)
        if _advapi32.GetUserNameW(buf, ctypes.byref(sz)):
            u = buf.value.strip().upper()
            if u in ("SYSTEM", "SISTEMA", "NT AUTHORITY\\SYSTEM", "AUTORIDADE NT\\SISTEMA") or u.endswith("$"):
                return True
    except Exception:
        pass
    try:
        eu = os.environ.get("USERNAME", "").strip().upper()
        if eu in ("SYSTEM", "SISTEMA", "LOCAL SERVICE") or eu.endswith("$"):
            return True
    except Exception:
        pass
    return False


def get_active_user_profile_dir() -> Path:
    """
    Retorna a pasta de perfil real do usuario interativo logado (ex.: C:\\Users\\Bruna),
    mesmo quando o agente esta rodando como Servico SYSTEM (onde Path.home() seria systemprofile!).
    """
    if not is_running_as_system():
        return Path.home()
    try:
        sid = _kernel32.WTSGetActiveConsoleSessionId()
        if sid != 0xFFFFFFFF:
            wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
            userenv = ctypes.WinDLL("userenv", use_last_error=True)
            wtsapi32.WTSQueryUserToken.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            wtsapi32.WTSQueryUserToken.restype = wintypes.BOOL
            userenv.GetUserProfileDirectoryW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
            userenv.GetUserProfileDirectoryW.restype = wintypes.BOOL

            h_tok = wintypes.HANDLE()
            if wtsapi32.WTSQueryUserToken(sid, ctypes.byref(h_tok)):
                try:
                    cch = wintypes.DWORD(512)
                    buf = ctypes.create_unicode_buffer(512)
                    if userenv.GetUserProfileDirectoryW(h_tok, buf, ctypes.byref(cch)):
                        p = Path(buf.value)
                        if p.exists() and p.is_dir():
                            return p
                finally:
                    _kernel32.CloseHandle(h_tok)
    except Exception:
        pass
    # Fallback: primeiro perfil de usuario real em C:\Users com Desktop existente
    try:
        users_root = Path(os.environ.get("SystemDrive", "C:") + "\\Users")
        skip = {"public", "default", "default user", "all users", "defaultapppool"}
        if users_root.exists():
            candidates = []
            for d in users_root.iterdir():
                if d.is_dir() and d.name.lower() not in skip and (d / "Desktop").exists():
                    try:
                        candidates.append((d.stat().st_mtime, d))
                    except Exception:
                        candidates.append((0, d))
            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                return candidates[0][1]
    except Exception:
        pass
    return Path.home()


def grant_users_access(target_path: Path):
    """Garante permissao de leitura/gravacao para Users quando arquivos/pastas sao criados pelo Servico SYSTEM."""
    if not is_running_as_system():
        return
    try:
        p = Path(target_path)
        if not p.exists():
            return
        perm = "*S-1-5-32-545:(OI)(CI)M" if p.is_dir() else "*S-1-5-32-545:M"
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        subprocess.run(
            ["icacls", str(p), "/grant", perm, "/Q"],
            startupinfo=si,
            timeout=8,
            capture_output=True,
        )
    except Exception:
        pass


def list_windows_drives() -> list:
    """Lista discos disponiveis no Windows (C:\\, D:\\, etc.)."""
    drives = []
    try:
        mask = int(_kernel32.GetLogicalDrives())
        for i in range(26):
            if mask & (1 << i):
                letter = chr(65 + i)
                root = f"{letter}:\\"
                if os.path.exists(root):
                    drives.append(root)
    except Exception:
        if os.path.exists("C:\\"):
            drives.append("C:\\")
    return drives


def get_privilege_level() -> str:
    if is_running_as_system():
        return "system"
    if is_running_as_admin():
        return "admin"
    return "user"


def is_service_agent_active() -> bool:
    """Verifica se o agente SYSTEM do servico ja esta rodando na sessao ativa."""
    try:
        SYNCHRONIZE = 0x00100000
        h = _kernel32.OpenMutexW(SYNCHRONIZE, False, "Global\\SiNetRemoteDesk_ServiceAgent")
        if h:
            _kernel32.CloseHandle(h)
            return True
        # Se o mutex pertence ao SYSTEM e o usuario comum recebeu ACCESS_DENIED (5), o agente SYSTEM ESTA ativo!
        if ctypes.get_last_error() == 5:
            return True
    except Exception:
        pass
    return False


class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


def query_service_state() -> tuple:
    """Retorna (instalado: bool, rodando: bool)."""
    _advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    _advapi32.OpenSCManagerW.restype = wintypes.HANDLE
    _advapi32.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    _advapi32.OpenServiceW.restype = wintypes.HANDLE
    _advapi32.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
    _advapi32.QueryServiceStatus.restype = wintypes.BOOL
    _advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    _advapi32.CloseServiceHandle.restype = wintypes.BOOL

    scm = _advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        return False, False
    try:
        svc = _advapi32.OpenServiceW(scm, SERVICE_NAME, SERVICE_QUERY_STATUS)
        if not svc:
            return False, False
        try:
            st = _SERVICE_STATUS()
            if _advapi32.QueryServiceStatus(svc, ctypes.byref(st)):
                return True, st.dwCurrentState in (SERVICE_RUNNING, SERVICE_START_PENDING)
            return True, False
        finally:
            _advapi32.CloseServiceHandle(svc)
    finally:
        _advapi32.CloseServiceHandle(scm)


def is_service_installed() -> bool:
    return query_service_state()[0]


def is_service_running() -> bool:
    return query_service_state()[1]


def request_uac_relaunch(extra_args: list) -> bool:
    """Abre o proprio aplicativo solicitando elevacao UAC (Administrador) via ShellExecuteW('runas')."""
    try:
        if getattr(sys, "frozen", False):
            exe = str(Path(sys.executable).resolve())
            params = " ".join(f'"{a}"' if " " in a else a for a in extra_args)
            cwd = str(Path(exe).parent)
        else:
            exe = str(Path(sys.executable).resolve())
            script = os.path.abspath(sys.argv[0])
            all_args = [script] + list(extra_args)
            params = " ".join(f'"{a}"' if " " in a else a for a in all_args)
            cwd = os.path.dirname(script)
        _shell32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
        _shell32.ShellExecuteW.restype = wintypes.HINSTANCE
        rc = _shell32.ShellExecuteW(None, "runas", exe, params, cwd, 1)
        return int(rc) > 32
    except Exception:
        return False


def _ensure_shared_config_permissions():
    """Permite que o usuario comum (UI da bandeja) leia e salve senha em C:\\ProgramData\\SiNetRemoteDesk."""
    try:
        SHARED_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        subprocess.run(
            ["icacls", str(SHARED_CONFIG_DIR), "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/Q"],
            startupinfo=si,
            timeout=10,
            capture_output=True,
        )
    except Exception:
        pass


class _SC_ACTION(ctypes.Structure):
    _fields_ = [("Type", wintypes.DWORD), ("Delay", wintypes.DWORD)]


class _SERVICE_FAILURE_ACTIONSW(ctypes.Structure):
    _fields_ = [
        ("dwResetPeriod", wintypes.DWORD),
        ("lpRebootMsg", wintypes.LPWSTR),
        ("lpCommand", wintypes.LPWSTR),
        ("cActions", wintypes.DWORD),
        ("lpsaActions", ctypes.POINTER(_SC_ACTION)),
    ]


class _SERVICE_DESCRIPTIONW(ctypes.Structure):
    _fields_ = [("lpDescription", wintypes.LPWSTR)]


def install_windows_service(current_cfg: dict, startup_lnk: Path = None, desktop_lnk: Path = None, create_shortcut_fn=None) -> tuple:
    """Instala e inicia o servico SiNetRemoteDeskService (LocalSystem) — requer ja estar elevado como Admin."""
    if not is_running_as_admin():
        return False, "Permissão de Administrador necessária para instalar o Serviço."

    try:
        SHARED_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        SHARED_CONFIG_FILE.write_text(json.dumps(current_cfg, indent=2), encoding="utf-8")
        _ensure_shared_config_permissions()
        svc_log(f"Instalando servico para ID={current_cfg.get('id')}")

        _advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        _advapi32.OpenSCManagerW.restype = wintypes.HANDLE
        _advapi32.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
        _advapi32.OpenServiceW.restype = wintypes.HANDLE
        _advapi32.ControlService.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(_SERVICE_STATUS)]
        _advapi32.ControlService.restype = wintypes.BOOL
        _advapi32.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
        _advapi32.QueryServiceStatus.restype = wintypes.BOOL
        _advapi32.CreateServiceW.argtypes = [
            wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
            wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD), wintypes.LPCWSTR,
            wintypes.LPCWSTR, wintypes.LPCWSTR,
        ]
        _advapi32.CreateServiceW.restype = wintypes.HANDLE
        _advapi32.ChangeServiceConfigW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD),
            wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
        ]
        _advapi32.ChangeServiceConfigW.restype = wintypes.BOOL
        _advapi32.ChangeServiceConfig2W.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
        _advapi32.ChangeServiceConfig2W.restype = wintypes.BOOL
        _advapi32.StartServiceW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
        _advapi32.StartServiceW.restype = wintypes.BOOL
        _advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
        _advapi32.CloseServiceHandle.restype = wintypes.BOOL

        scm = _advapi32.OpenSCManagerW(None, None, SC_MANAGER_ALL_ACCESS)
        if not scm:
            return False, f"Falha ao abrir SCM (err={ctypes.get_last_error()})."

        try:
            existing = _advapi32.OpenServiceW(scm, SERVICE_NAME, SERVICE_ALL_ACCESS)
            if existing:
                st = _SERVICE_STATUS()
                _advapi32.ControlService(existing, SERVICE_CONTROL_STOP, ctypes.byref(st))
                for _ in range(30):
                    time.sleep(0.2)
                    if _advapi32.QueryServiceStatus(existing, ctypes.byref(st)) and st.dwCurrentState == SERVICE_STOPPED:
                        break
                _advapi32.CloseServiceHandle(existing)

            if getattr(sys, "frozen", False):
                SERVICE_INSTALL_DIR.mkdir(parents=True, exist_ok=True)
                cur_exe = Path(sys.executable).resolve()
                dest_exe = SERVICE_EXE.resolve()
                if cur_exe != dest_exe:
                    try:
                        if dest_exe.exists():
                            old_f = dest_exe.with_name(dest_exe.name + ".old")
                            try:
                                if old_f.exists():
                                    old_f.unlink()
                            except Exception:
                                pass
                            try:
                                os.replace(str(dest_exe), str(old_f))
                            except Exception:
                                pass
                        shutil.copy2(str(cur_exe), str(dest_exe))
                    except Exception as copy_err:
                        return False, f"Erro ao copiar executável para Program Files: {copy_err}"
                bin_cmd = f'"{dest_exe}" --service'
                shortcut_target = str(dest_exe)
                shortcut_dir = str(SERVICE_INSTALL_DIR)
            else:
                py_exe = str(Path(sys.executable).resolve())
                script = os.path.abspath(sys.argv[0])
                bin_cmd = f'"{py_exe}" "{script}" --service'
                shortcut_target = py_exe
                shortcut_dir = os.path.dirname(script)

            svc = _advapi32.OpenServiceW(scm, SERVICE_NAME, SERVICE_ALL_ACCESS)
            if svc:
                _advapi32.ChangeServiceConfigW(
                    svc, SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START, SERVICE_ERROR_NORMAL,
                    bin_cmd, None, None, None, "LocalSystem", "", SERVICE_DISPLAY,
                )
            else:
                svc = _advapi32.CreateServiceW(
                    scm, SERVICE_NAME, SERVICE_DISPLAY, SERVICE_ALL_ACCESS,
                    SERVICE_WIN32_OWN_PROCESS, SERVICE_AUTO_START, SERVICE_ERROR_NORMAL,
                    bin_cmd, None, None, None, "LocalSystem", "",
                )
            if not svc:
                err = ctypes.get_last_error()
                return False, f"Erro ao registrar serviço no Windows (código {err})."

            try:
                desc = _SERVICE_DESCRIPTIONW(SERVICE_DESC)
                _advapi32.ChangeServiceConfig2W(svc, SERVICE_CONFIG_DESCRIPTION, ctypes.byref(desc))

                actions = (_SC_ACTION * 3)(
                    _SC_ACTION(SC_ACTION_RESTART, 3000),
                    _SC_ACTION(SC_ACTION_RESTART, 5000),
                    _SC_ACTION(SC_ACTION_RESTART, 10000),
                )
                fa = _SERVICE_FAILURE_ACTIONSW(86400, None, None, 3, actions)
                _advapi32.ChangeServiceConfig2W(svc, SERVICE_CONFIG_FAILURE_ACTIONS, ctypes.byref(fa))

                started = _advapi32.StartServiceW(svc, 0, None)
                if not started:
                    err = ctypes.get_last_error()
                    if err != 1056:  # ERROR_SERVICE_ALREADY_RUNNING
                        svc_log(f"StartServiceW falhou err={err}")
                        return False, f"Serviço instalado, mas falhou ao iniciar (código {err})."

                # Aguarda ate 6s para confirmar que o agente SYSTEM subiu na sessao ativa!
                for _ in range(20):
                    time.sleep(0.3)
                    if is_service_agent_active():
                        break
                svc_log(f"Servico iniciado. agent_active={is_service_agent_active()}")
            finally:
                _advapi32.CloseServiceHandle(svc)
        finally:
            _advapi32.CloseServiceHandle(scm)

        try:
            if startup_lnk and startup_lnk.exists():
                startup_lnk.unlink()
        except Exception:
            pass
        try:
            if create_shortcut_fn and desktop_lnk and desktop_lnk.parent.exists():
                create_shortcut_fn(
                    desktop_lnk,
                    shortcut_target,
                    arguments="",
                    working_dir=shortcut_dir,
                    description="SiNet RemoteDesk — Suporte Remoto (Serviço Completo UAC/Admin)",
                )
        except Exception:
            pass

        return True, (
            "Serviço Completo instalado e iniciado com sucesso (modo AnyDesk/TeamViewer)!\n\n"
            "• O suporte agora vê e clica no 'Sim / Não' (UAC) do Windows.\n"
            "• Interage normalmente com janelas de Administrador e Tela de Login.\n"
            "• Inicia automaticamente com o Windows e faz Auto-Update diário."
        )
    except Exception as e:
        svc_log(f"Excecao install_windows_service: {e}")
        return False, f"Erro ao instalar Serviço: {e}"


def uninstall_windows_service() -> tuple:
    if not is_running_as_admin():
        return False, "Permissão de Administrador necessária para remover o Serviço."
    _advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    _advapi32.OpenSCManagerW.restype = wintypes.HANDLE
    _advapi32.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    _advapi32.OpenServiceW.restype = wintypes.HANDLE
    _advapi32.ControlService.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(_SERVICE_STATUS)]
    _advapi32.ControlService.restype = wintypes.BOOL
    _advapi32.QueryServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
    _advapi32.QueryServiceStatus.restype = wintypes.BOOL
    _advapi32.DeleteService.argtypes = [wintypes.HANDLE]
    _advapi32.DeleteService.restype = wintypes.BOOL
    _advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    _advapi32.CloseServiceHandle.restype = wintypes.BOOL

    scm = _advapi32.OpenSCManagerW(None, None, SC_MANAGER_ALL_ACCESS)
    if not scm:
        return False, "Falha ao abrir o Gerenciador de Serviços."
    try:
        svc = _advapi32.OpenServiceW(scm, SERVICE_NAME, SERVICE_ALL_ACCESS)
        if not svc:
            return True, "Serviço já não estava instalado."
        try:
            st = _SERVICE_STATUS()
            _advapi32.ControlService(svc, SERVICE_CONTROL_STOP, ctypes.byref(st))
            for _ in range(25):
                time.sleep(0.2)
                if _advapi32.QueryServiceStatus(svc, ctypes.byref(st)) and st.dwCurrentState == SERVICE_STOPPED:
                    break
            _advapi32.DeleteService(svc)
            return True, "Serviço do Windows removido com sucesso."
        finally:
            _advapi32.CloseServiceHandle(svc)
    finally:
        _advapi32.CloseServiceHandle(scm)


# --- Native Windows Service Runner (Session 0 -> spawns SYSTEM+UIAccess agent inside active Console Session) ---
class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _build_clean_unicode_env_block():
    """Constroi bloco Unicode para CreateProcessAsUserW com PYINSTALLER_RESET_ENVIRONMENT=1 (critico p/ --onefile!)."""
    env = dict(os.environ)
    for k in ("_MEIPASS2", "_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL", "_PYI_ARCHIVE_FILE"):
        env.pop(k, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    items = [f"{k}={v}" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper()) if "=" not in k]
    block_str = "\0".join(items) + "\0\0"
    return ctypes.create_unicode_buffer(block_str)


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _LUID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Luid", _LUID), ("Attributes", wintypes.DWORD)]


class _TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", _LUID_AND_ATTRIBUTES * 1)]


def _enable_token_privilege(h_token, priv_name: str):
    try:
        SE_PRIVILEGE_ENABLED = 0x00000002
        _advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(_LUID)]
        _advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
        _advapi32.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_TOKEN_PRIVILEGES), wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
        _advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL
        luid = _LUID()
        if not _advapi32.LookupPrivilegeValueW(None, priv_name, ctypes.byref(luid)):
            return False
        tp = _TOKEN_PRIVILEGES(1, (_LUID_AND_ATTRIBUTES * 1)(_LUID_AND_ATTRIBUTES(luid, SE_PRIVILEGE_ENABLED)))
        return bool(_advapi32.AdjustTokenPrivileges(h_token, False, ctypes.byref(tp), ctypes.sizeof(tp), None, None))
    except Exception:
        return False


def _spawn_system_agent_in_session(session_id: int):
    """Lanca RemoteDesk_Cliente.exe --agent-session dentro da sessao ativa com token SYSTEM + TokenUIAccess=1!"""
    TOKEN_ALL_ACCESS = 0xF01FF
    SecurityImpersonation = 2
    TokenPrimary = 1
    CREATE_NO_WINDOW = 0x08000000
    NORMAL_PRIORITY_CLASS = 0x00000020

    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(wintypes.HANDLE),
    ]
    _advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    _advapi32.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _advapi32.SetTokenInformation.restype = wintypes.BOOL
    _advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW), ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    _advapi32.CreateProcessAsUserW.restype = wintypes.BOOL

    h_token = wintypes.HANDLE()
    h_dup = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), TOKEN_ALL_ACCESS, ctypes.byref(h_token)):
        svc_log(f"OpenProcessToken falhou err={ctypes.get_last_error()}")
        return None
    try:
        for priv in ("SeTcbPrivilege", "SeAssignPrimaryTokenPrivilege", "SeIncreaseQuotaPrivilege", "SeDebugPrivilege"):
            _enable_token_privilege(h_token, priv)
        if not _advapi32.DuplicateTokenEx(h_token, TOKEN_ALL_ACCESS, None, SecurityImpersonation, TokenPrimary, ctypes.byref(h_dup)):
            svc_log(f"DuplicateTokenEx falhou err={ctypes.get_last_error()}")
            return None
        try:
            sid = wintypes.DWORD(session_id)
            if not _advapi32.SetTokenInformation(h_dup, TOKEN_SESSION_ID, ctypes.byref(sid), ctypes.sizeof(sid)):
                svc_log(f"SetTokenInformation(SessionId={session_id}) falhou err={ctypes.get_last_error()}")
                return None

            # CRITICO: Ativa TokenUIAccess = 1 no token SYSTEM!
            # Sem isso, o Windows 10/11 UIPI pode bloquear SendInput na tela do UAC ("Sim / Nao")!
            ui_access = wintypes.DWORD(1)
            ok_ui = _advapi32.SetTokenInformation(h_dup, TOKEN_UI_ACCESS, ctypes.byref(ui_access), ctypes.sizeof(ui_access))
            if not ok_ui:
                svc_log(f"Aviso SetTokenInformation(TokenUIAccess=1) err={ctypes.get_last_error()}")

            if getattr(sys, "frozen", False):
                exe = str(Path(sys.executable).resolve())
                cmd = f'"{exe}" --agent-session'
                cwd = str(Path(exe).parent)
            else:
                exe = str(Path(sys.executable).resolve())
                script = os.path.abspath(sys.argv[0])
                cmd = f'"{exe}" "{script}" --agent-session'
                cwd = os.path.dirname(script)

            env_buf = _build_clean_unicode_env_block()
            si = _STARTUPINFOW()
            si.cb = ctypes.sizeof(_STARTUPINFOW)
            si.lpDesktop = "winsta0\\default"
            pi = _PROCESS_INFORMATION()
            cmd_buf = ctypes.create_unicode_buffer(cmd)
            ok = _advapi32.CreateProcessAsUserW(
                h_dup, None, cmd_buf, None, None, False,
                NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
                ctypes.byref(env_buf), cwd, ctypes.byref(si), ctypes.byref(pi),
            )
            if not ok:
                svc_log(f"CreateProcessAsUserW falhou err={ctypes.get_last_error()} cmd={cmd}")
                return None
            svc_log(f"Agente SYSTEM lancado na sessao {session_id}: child_pid={pi.dwProcessId} uiAccess={bool(ok_ui)}")
            _kernel32.CloseHandle(pi.hThread)
            return pi.hProcess
        finally:
            _kernel32.CloseHandle(h_dup)
    finally:
        _kernel32.CloseHandle(h_token)


def run_windows_service():
    """Ponto de entrada SCM quando iniciado pelo Windows com --service."""
    svc_log("run_windows_service iniciando...")
    stop_evt = threading.Event()
    status_handle = [None]
    svc_status = _SERVICE_STATUS(
        SERVICE_WIN32_OWN_PROCESS,
        SERVICE_START_PENDING,
        0,
        0,
        0,
        0,
        5000,
    )

    _advapi32.SetServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
    _advapi32.SetServiceStatus.restype = wintypes.BOOL

    def report_status(state, wait_hint=0):
        svc_status.dwCurrentState = state
        svc_status.dwControlsAccepted = (SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN) if state == SERVICE_RUNNING else 0
        svc_status.dwWaitHint = wait_hint
        if status_handle[0]:
            _advapi32.SetServiceStatus(status_handle[0], ctypes.byref(svc_status))

    HANDLER_EX = ctypes.WINFUNCTYPE(wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p)
    SERVICE_MAIN = ctypes.WINFUNCTYPE(None, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))

    @HANDLER_EX
    def ctrl_handler(ctrl, _ev_type, _ev_data, _ctx):
        if ctrl in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
            svc_log(f"Recebido sinal STOP/SHUTDOWN ({ctrl})")
            report_status(SERVICE_STOP_PENDING, 5000)
            stop_evt.set()
            return 0
        if ctrl == SERVICE_CONTROL_INTERROGATE:
            report_status(svc_status.dwCurrentState)
            return 0
        return 0

    @SERVICE_MAIN
    def service_main(_argc, _argv):
        _advapi32.RegisterServiceCtrlHandlerExW.argtypes = [wintypes.LPCWSTR, HANDLER_EX, ctypes.c_void_p]
        _advapi32.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE
        status_handle[0] = _advapi32.RegisterServiceCtrlHandlerExW(SERVICE_NAME, ctrl_handler, None)
        if not status_handle[0]:
            svc_log(f"RegisterServiceCtrlHandlerExW falhou err={ctypes.get_last_error()}")
            return
        report_status(SERVICE_RUNNING)
        svc_log("Servico SCM rodando (SERVICE_RUNNING)")

        child_proc = None
        child_session = None
        STILL_ACTIVE = 259

        try:
            while not stop_evt.is_set():
                active_sid = _kernel32.WTSGetActiveConsoleSessionId()
                if active_sid == 0xFFFFFFFF:
                    stop_evt.wait(1.5)
                    continue

                child_alive = False
                if child_proc:
                    exit_code = wintypes.DWORD(0)
                    if _kernel32.GetExitCodeProcess(child_proc, ctypes.byref(exit_code)) and exit_code.value == STILL_ACTIVE:
                        child_alive = True
                    else:
                        svc_log(f"Agente filho encerrou (exit={exit_code.value}); relancando...")
                        _kernel32.CloseHandle(child_proc)
                        child_proc = None
                        child_session = None

                if child_alive and child_session != active_sid:
                    svc_log(f"Sessao ativa mudou {child_session} -> {active_sid}; migrando agente...")
                    _kernel32.TerminateProcess(child_proc, 0)
                    _kernel32.WaitForSingleObject(child_proc, 2000)
                    _kernel32.CloseHandle(child_proc)
                    child_proc = None
                    child_session = None
                    child_alive = False

                if not child_alive:
                    child_proc = _spawn_system_agent_in_session(active_sid)
                    child_session = active_sid if child_proc else None

                stop_evt.wait(1.5)
        except Exception as exc:
            svc_log(f"Excecao service_main: {exc}")
        finally:
            if child_proc:
                try:
                    _kernel32.TerminateProcess(child_proc, 0)
                    _kernel32.WaitForSingleObject(child_proc, 2000)
                    _kernel32.CloseHandle(child_proc)
                except Exception:
                    pass
            report_status(SERVICE_STOPPED)
            svc_log("Servico encerrado (SERVICE_STOPPED)")

    class _SERVICE_TABLE_ENTRYW(ctypes.Structure):
        _fields_ = [("lpServiceName", wintypes.LPWSTR), ("lpServiceProc", SERVICE_MAIN)]

    table = (_SERVICE_TABLE_ENTRYW * 2)(
        _SERVICE_TABLE_ENTRYW(SERVICE_NAME, service_main),
        _SERVICE_TABLE_ENTRYW(None, SERVICE_MAIN(0)),
    )
    _advapi32.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(_SERVICE_TABLE_ENTRYW)]
    _advapi32.StartServiceCtrlDispatcherW.restype = wintypes.BOOL
    ok = _advapi32.StartServiceCtrlDispatcherW(table)
    if not ok:
        svc_log(f"StartServiceCtrlDispatcherW falhou err={ctypes.get_last_error()}")


# --- Active Input Desktop Attachment (Default <-> Winlogon UAC Secure Desktop) ---
def _get_desktop_name(h_desk) -> str:
    try:
        buf = ctypes.create_unicode_buffer(128)
        needed = wintypes.DWORD(0)
        if _user32.GetUserObjectInformationW(h_desk, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value
    except Exception:
        pass
    return ""


def attach_to_input_desktop() -> bool:
    """
    Vincula a thread atual ao Input Desktop ativo (Default ou Winlogon do UAC 'Sim / Nao').
    Funciona de forma confiavel em threads dedicadas limpas (sem janelas Tkinter nem DCs abertos).
    """
    if not is_running_as_system():
        return False
    try:
        h_in = _user32.OpenInputDesktop(0, False, DESKTOP_ACCESS)
        if not h_in:
            # Fallback explicito para Winlogon se OpenInputDesktop falhar durante transicao UAC
            h_in = _user32.OpenDesktopW("Winlogon", 0, False, DESKTOP_ACCESS)
        if not h_in:
            return False

        new_name = _get_desktop_name(h_in)
        prev_name = getattr(_TLS_DESKTOP, "name", "")
        if new_name and new_name == prev_name:
            _user32.CloseDesktop(h_in)
            return False

        if _user32.SetThreadDesktop(h_in):
            old_h = getattr(_TLS_DESKTOP, "handle", None)
            _TLS_DESKTOP.handle = h_in
            _TLS_DESKTOP.name = new_name
            svc_log(f"Thread {threading.get_ident()} anexada ao desktop: {prev_name or '(inicio)'} -> {new_name}")
            if old_h:
                try:
                    _user32.CloseDesktop(old_h)
                except Exception:
                    pass
            return True
        else:
            err = ctypes.get_last_error()
            svc_log(f"SetThreadDesktop({new_name}) falhou err={err} na thread {threading.get_ident()}")
            _user32.CloseDesktop(h_in)
    except Exception as exc:
        svc_log(f"Excecao attach_to_input_desktop: {exc}")
    return False


# --- Win32 GDI Screen Capture 64-bit (stateless: zero handles vazados -> funciona no UAC Winlogon!) ---
class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def capture_active_desktop_gdi(mon: dict) -> Image.Image:
    """Captura direta via Win32 GDI 64-bit no desktop da thread atual (funciona na tela UAC Winlogon!)."""
    left = int(mon.get("left", 0))
    top = int(mon.get("top", 0))
    width = int(mon.get("width", 0)) or _user32.GetSystemMetrics(SM_CXSCREEN)
    height = int(mon.get("height", 0)) or _user32.GetSystemMetrics(SM_CYSCREEN)
    if width <= 0 or height <= 0:
        raise RuntimeError("Dimensão de monitor inválida.")

    hdc_src = _user32.GetDC(None)
    if not hdc_src:
        raise RuntimeError(f"GetDC(None) falhou (err={ctypes.get_last_error()}).")
    hdc_mem = None
    hbmp = None
    try:
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_src)
        if not hdc_mem:
            raise RuntimeError("CreateCompatibleDC falhou.")
        hbmp = _gdi32.CreateCompatibleBitmap(hdc_src, width, height)
        if not hbmp:
            raise RuntimeError("CreateCompatibleBitmap falhou.")
        old_obj = _gdi32.SelectObject(hdc_mem, hbmp)
        ok = _gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_src, left, top, SRCCOPY | CAPTUREBLT)
        if not ok:
            ok = _gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_src, left, top, SRCCOPY)
        if not ok:
            _gdi32.SelectObject(hdc_mem, old_obj)
            raise RuntimeError(f"BitBlt falhou (err={ctypes.get_last_error()}).")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        buf = ctypes.create_string_buffer(width * height * 4)
        lines = _gdi32.GetDIBits(hdc_mem, hbmp, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        _gdi32.SelectObject(hdc_mem, old_obj)
        if lines == 0:
            raise RuntimeError("GetDIBits retornou 0 linhas.")
        return Image.frombuffer("RGB", (width, height), buf, "raw", "BGRX", 0, 1).copy()
    finally:
        if hbmp:
            _gdi32.DeleteObject(hbmp)
        if hdc_mem:
            _gdi32.DeleteDC(hdc_mem)
        _user32.ReleaseDC(None, hdc_src)


# --- Native Win32 SendInput (Mouse + Teclado Completo: Win, Ctrl, Shift, Alt, Arrows, UAC Winlogon!) ---
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT

VK_MAP = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0xA0, "shiftleft": 0xA0, "shiftright": 0xA1,
    "ctrl": 0xA2, "control": 0xA2, "ctrlleft": 0xA2, "ctrlright": 0xA3,
    "alt": 0xA4, "altleft": 0xA4, "altright": 0xA5,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, " ": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "winleft": 0x5B, "meta": 0x5B, "super": 0x5B, "winright": 0x5C,
    "apps": 0x5D, "menu": 0x5D,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "numlock": 0x90, "scrolllock": 0x91,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
    0x2C, 0x2D, 0x2E,
    0x5B, 0x5C, 0x5D,
    0xA3, 0xA5,
}


def _send_inputs(items: list):
    if not items:
        return 0
    arr = (_INPUT * len(items))(*items)
    return _user32.SendInput(len(items), arr, ctypes.sizeof(_INPUT))


def _abs_mouse_coords(x: int, y: int) -> tuple:
    vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN) or _user32.GetSystemMetrics(SM_CXSCREEN) or 1920
    vh = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) or _user32.GetSystemMetrics(SM_CYSCREEN) or 1080
    nx = int(round((x - vx) * 65535.0 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535.0 / max(1, vh - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def win32_mouse_move(x: int, y: int):
    _user32.SetCursorPos(int(x), int(y))
    nx, ny = _abs_mouse_coords(x, y)
    inp = _INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(mi=_MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, 0)),
    )
    _send_inputs([inp])


def win32_mouse_btn(x: int, y: int, button: str, down: bool):
    _user32.SetCursorPos(int(x), int(y))
    nx, ny = _abs_mouse_coords(x, y)
    btn = str(button or "left").lower()
    if btn == "right":
        flag = MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
    elif btn == "middle":
        flag = MOUSEEVENTF_MIDDLEDOWN if down else MOUSEEVENTF_MIDDLEUP
    else:
        flag = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
    inp = _INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(mi=_MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | flag, 0, 0)),
    )
    _send_inputs([inp])


def win32_mouse_wheel(delta_notches: int):
    inp = _INPUT(
        type=INPUT_MOUSE,
        union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, int(delta_notches) * 120 & 0xFFFFFFFF, MOUSEEVENTF_WHEEL, 0, 0)),
    )
    _send_inputs([inp])


def resolve_vk(key_name: str) -> int:
    k = str(key_name or "").strip().lower()
    if k in VK_MAP:
        return VK_MAP[k]
    if len(k) == 1:
        vk_scan = _user32.VkKeyScanW(k)
        if vk_scan != -1:
            return vk_scan & 0xFF
    return 0


def win32_key_event(key_name: str, down: bool) -> bool:
    vk = resolve_vk(key_name)
    if not vk:
        return False
    scan = _user32.MapVirtualKeyW(vk, 0) & 0xFFFF
    flags = 0
    if vk in EXTENDED_VKS:
        flags |= KEYEVENTF_EXTENDEDKEY
    if not down:
        flags |= KEYEVENTF_KEYUP
    inp = _INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUT_UNION(ki=_KEYBDINPUT(vk, scan, flags, 0, 0)),
    )
    return _send_inputs([inp]) > 0


def win32_key_press(key_name: str) -> bool:
    ok1 = win32_key_event(key_name, True)
    ok2 = win32_key_event(key_name, False)
    return ok1 and ok2


def win32_hotkey(keys: list) -> bool:
    cleaned = [str(k).strip().lower() for k in (keys or []) if str(k).strip()]
    if not cleaned:
        return False
    for k in cleaned:
        win32_key_event(k, True)
        time.sleep(0.012)
    for k in reversed(cleaned):
        win32_key_event(k, False)
        time.sleep(0.008)
    return True


def win32_type_unicode(text: str):
    """Digita qualquer caractere Unicode (inclusive acentos pt-BR) via SendInput — funciona ate na Tela de Login/UAC!"""
    if not text:
        return
    inputs = []
    for ch in text:
        code = ord(ch)
        if ch == "\n":
            win32_key_press("enter")
            continue
        if ch == "\r":
            continue
        inputs.append(_INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0))))
        inputs.append(_INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))))
    if inputs:
        _send_inputs(inputs)


def win32_send_cad() -> bool:
    """Envia Ctrl+Alt+Del nativo do Windows (funciona quando rodando como Servico SYSTEM)."""
    try:
        ctypes.WinDLL("sas").SendSAS(False)
        return True
    except Exception:
        return False
