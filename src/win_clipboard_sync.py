"""
Sincronizacao bidirecional da Area de Transferencia do Windows (Arquivos + Imagens + Texto)
estilo AnyDesk / TeamViewer — 100% pure ctypes Win32 (64-bit safe, sem dependencias extras):
  - Janela proprietaria persistente (HWND vivo com message pump) para Explorer aceitar CF_HDROP sempre
  - Suporte completo a CF_HDROP + Preferred DropEffect (COPY), CF_UNICODETEXT e CF_DIB (prints/imagens)
  - Upload/Download HTTP em streaming por blocos (ate 250 MB, 0-bytes suportado, zero pico de RAM)
  - Barreira anti-corrida no Ctrl+V (segura o Ctrl+V ate o download concluir e confirma via clipboard_ack)
  - ACL automatica para Users em modo Servico SYSTEM (C:\\ProgramData\\SiNetRemoteDesk\\clip_cache)
"""
import os
import re
import ssl
import time
import json
import uuid
import queue
import shutil
import struct
import ctypes
import zipfile
import hashlib
import tempfile
import threading
import subprocess
import http.client
import urllib.parse
from ctypes import wintypes
from pathlib import Path

CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040
DROPEFFECT_COPY = 1
PM_REMOVE = 0x0001

MAX_CLIP_TEXT_LEN = 1024 * 1024
MAX_CLIP_IMAGE_BYTES = 25 * 1024 * 1024     # 25 MB para print/imagem CF_DIB
MAX_CLIP_FILE_BYTES = 250 * 1024 * 1024     # 250 MB por arquivo
MAX_CLIP_BATCH_BYTES = 300 * 1024 * 1024    # 300 MB por lote de Ctrl+C
MAX_CLIP_FILES = 30

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)

_user32.GetClipboardSequenceNumber.argtypes = []
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
_user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = ctypes.c_void_p
_user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
_user32.SetClipboardData.restype = ctypes.c_void_p
_user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterClipboardFormatW.restype = wintypes.UINT
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
_user32.PeekMessageW.restype = wintypes.BOOL
_user32.TranslateMessage.argtypes = [ctypes.c_void_p]
_user32.TranslateMessage.restype = wintypes.BOOL
_user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
_user32.DispatchMessageW.restype = ctypes.c_ssize_t

_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = ctypes.c_void_p
_kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
_kernel32.GlobalSize.restype = ctypes.c_size_t
_kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
_kernel32.GlobalFree.restype = ctypes.c_void_p

_shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
_shell32.DragQueryFileW.restype = wintypes.UINT

CF_PREFERRED_DROPEFFECT = int(_user32.RegisterClipboardFormatW("Preferred DropEffect") or 0)

_CLIP_LOCK = threading.Lock()
_ACL_DONE_DIRS = set()


class _WIN_MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", wintypes.DWORD),
        ("pt_x", ctypes.c_long),
        ("pt_y", ctypes.c_long),
    ]


def ws_url_to_http_base(ws_url: str) -> str:
    """Converte ws://host:8090/ws (ou wss://host/remote/ws) em http://host:8090 (ou https://host/remote)."""
    u = str(ws_url or "").strip()
    if u.startswith("wss://"):
        u = "https://" + u[6:]
    elif u.startswith("ws://"):
        u = "http://" + u[5:]
    u = re.sub(r"/ws/?$", "", u, flags=re.IGNORECASE)
    return u.rstrip("/")


def _make_ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def get_clipboard_seq() -> int:
    try:
        return int(_user32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def _create_owner_hwnd():
    """Cria uma janela oculta para ser dona valida do OpenClipboard/EmptyClipboard/SetClipboardData."""
    try:
        hwnd = _user32.CreateWindowExW(0, "STATIC", "SiNetRDClipOwner", 0, 0, 0, 0, 0, None, None, None, None)
        return hwnd or None
    except Exception:
        return None


def _destroy_owner_hwnd(hwnd):
    if hwnd:
        try:
            _user32.DestroyWindow(hwnd)
        except Exception:
            pass


def _pump_owner_messages(hwnd):
    if not hwnd:
        return
    try:
        msg = _WIN_MSG()
        for _ in range(16):
            if not _user32.PeekMessageW(ctypes.byref(msg), hwnd, 0, 0, PM_REMOVE):
                break
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
    except Exception:
        pass


def _open_clipboard_retry(hwnd=None, retries: int = 12, delay: float = 0.03) -> bool:
    for _ in range(retries):
        if _user32.OpenClipboard(hwnd):
            return True
        time.sleep(delay)
    if hwnd is not None:
        for _ in range(4):
            if _user32.OpenClipboard(None):
                return True
            time.sleep(delay)
    return False


def _set_global_clipboard_data(fmt: int, raw_bytes: bytes) -> bool:
    h_mem = _kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, max(1, len(raw_bytes)))
    if not h_mem:
        return False
    ptr = _kernel32.GlobalLock(h_mem)
    if not ptr:
        _kernel32.GlobalFree(h_mem)
        return False
    if raw_bytes:
        ctypes.memmove(ptr, raw_bytes, len(raw_bytes))
    _kernel32.GlobalUnlock(h_mem)
    if not _user32.SetClipboardData(fmt, h_mem):
        _kernel32.GlobalFree(h_mem)
        return False
    return True


def read_clipboard_snapshot():
    """Le arquivos (CF_HDROP), texto (CF_UNICODETEXT) ou imagem/print (CF_DIB) da Area de Transferencia."""
    with _CLIP_LOCK:
        seq = get_clipboard_seq()
        if not _open_clipboard_retry(None):
            return seq, None
        try:
            # Prioridade 1: Arquivos copiados no Windows Explorer (Ctrl+C em arquivos/pastas)
            if _user32.IsClipboardFormatAvailable(CF_HDROP):
                h_drop = _user32.GetClipboardData(CF_HDROP)
                if h_drop:
                    count = int(_shell32.DragQueryFileW(h_drop, 0xFFFFFFFF, None, 0))
                    paths = []
                    for i in range(min(count, MAX_CLIP_FILES)):
                        nlen = int(_shell32.DragQueryFileW(h_drop, i, None, 0))
                        if nlen <= 0:
                            continue
                        buf = ctypes.create_unicode_buffer(nlen + 2)
                        _shell32.DragQueryFileW(h_drop, i, buf, nlen + 2)
                        p = buf.value
                        if p and os.path.exists(p):
                            paths.append(p)
                    if paths:
                        return seq, {"kind": "files", "paths": paths}

            # Prioridade 2: Texto Unicode
            if _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                h_mem = _user32.GetClipboardData(CF_UNICODETEXT)
                if h_mem:
                    ptr = _kernel32.GlobalLock(h_mem)
                    if ptr:
                        try:
                            txt = ctypes.wstring_at(ptr)
                        finally:
                            _kernel32.GlobalUnlock(h_mem)
                        if txt is not None and len(txt) <= MAX_CLIP_TEXT_LEN:
                            return seq, {"kind": "text", "text": txt}

            # Prioridade 3: Print / Imagem copiada (Win+Shift+S / PrintScreen / Copiar Imagem)
            if _user32.IsClipboardFormatAvailable(CF_DIB):
                h_dib = _user32.GetClipboardData(CF_DIB)
                if h_dib:
                    sz = int(_kernel32.GlobalSize(h_dib))
                    if 40 < sz <= MAX_CLIP_IMAGE_BYTES:
                        ptr = _kernel32.GlobalLock(h_dib)
                        if ptr:
                            try:
                                raw_dib = ctypes.string_at(ptr, sz)
                            finally:
                                _kernel32.GlobalUnlock(h_dib)
                            if raw_dib:
                                return seq, {"kind": "image", "dib": raw_dib}

            return seq, None
        finally:
            _user32.CloseClipboard()


def write_clipboard_text(text: str, owner_hwnd=None) -> int:
    """Grava texto Unicode na Area de Transferencia e retorna o novo SequenceNumber."""
    data = (str(text or "")).encode("utf-16-le") + b"\x00\x00"
    with _CLIP_LOCK:
        temp_hwnd = None
        hwnd = owner_hwnd
        if not hwnd:
            temp_hwnd = _create_owner_hwnd()
            hwnd = temp_hwnd
        try:
            if not _open_clipboard_retry(hwnd):
                return get_clipboard_seq()
            try:
                _user32.EmptyClipboard()
                _set_global_clipboard_data(CF_UNICODETEXT, data)
            finally:
                _user32.CloseClipboard()
            return get_clipboard_seq()
        finally:
            if temp_hwnd:
                _destroy_owner_hwnd(temp_hwnd)


def write_clipboard_dib(dib_bytes: bytes, owner_hwnd=None) -> int:
    """Grava imagem/print (CF_DIB) na Area de Transferencia e retorna o novo SequenceNumber."""
    if not dib_bytes or len(dib_bytes) <= 40:
        return get_clipboard_seq()
    with _CLIP_LOCK:
        temp_hwnd = None
        hwnd = owner_hwnd
        if not hwnd:
            temp_hwnd = _create_owner_hwnd()
            hwnd = temp_hwnd
        try:
            if not _open_clipboard_retry(hwnd):
                return get_clipboard_seq()
            try:
                _user32.EmptyClipboard()
                _set_global_clipboard_data(CF_DIB, dib_bytes)
            finally:
                _user32.CloseClipboard()
            return get_clipboard_seq()
        finally:
            if temp_hwnd:
                _destroy_owner_hwnd(temp_hwnd)


def write_clipboard_files(file_paths: list, owner_hwnd=None) -> tuple:
    """
    Coloca arquivos reais no formato nativo CF_HDROP (DROPFILES) + Preferred DropEffect (COPY)
    na Area de Transferencia do Windows com janela proprietaria persistente (estilo AnyDesk/TeamViewer).
    Retorna (new_seq: int, verified_ok: bool).
    """
    valid = [os.path.abspath(str(p)) for p in (file_paths or []) if p and os.path.exists(str(p))]
    if not valid:
        return get_clipboard_seq(), False

    # DROPFILES struct (20 bytes): pFiles=20, pt.x=0, pt.y=0, fNC=0, fWide=1 (UTF-16LE)
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    body = ("\0".join(valid) + "\0\0").encode("utf-16-le")
    payload = header + body
    drop_effect = struct.pack("<I", DROPEFFECT_COPY)

    with _CLIP_LOCK:
        temp_hwnd = None
        hwnd = owner_hwnd
        if not hwnd:
            temp_hwnd = _create_owner_hwnd()
            hwnd = temp_hwnd
        try:
            ok_set = False
            for attempt in range(2):
                if not _open_clipboard_retry(hwnd):
                    time.sleep(0.05)
                    continue
                try:
                    _user32.EmptyClipboard()
                    ok_drop = _set_global_clipboard_data(CF_HDROP, payload)
                    if ok_drop and CF_PREFERRED_DROPEFFECT:
                        _set_global_clipboard_data(CF_PREFERRED_DROPEFFECT, drop_effect)
                    ok_set = bool(ok_drop)
                finally:
                    _user32.CloseClipboard()
                if ok_set and _user32.IsClipboardFormatAvailable(CF_HDROP):
                    break
                time.sleep(0.06)
            return get_clipboard_seq(), bool(ok_set and _user32.IsClipboardFormatAvailable(CF_HDROP))
        finally:
            if temp_hwnd:
                _destroy_owner_hwnd(temp_hwnd)


def _grant_users_acl(target: Path, recursive: bool = False):
    """Garante permissao de leitura/modificacao para Users quando criado pelo servico SYSTEM."""
    try:
        p = Path(target)
        if not p.exists():
            return
        perm = "*S-1-5-32-545:(OI)(CI)M" if p.is_dir() else "*S-1-5-32-545:M"
        cmd = ["icacls", str(p), "/grant", perm, "/Q"]
        if recursive and p.is_dir():
            cmd.insert(-1, "/T")
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        subprocess.run(cmd, startupinfo=si, timeout=8, capture_output=True)
    except Exception:
        pass


def get_clip_cache_dir(is_system: bool = False) -> Path:
    """
    Pasta de staging para arquivos recebidos via Ctrl+C remoto.
    Em modo Servico SYSTEM usa C:\\ProgramData\\SiNetRemoteDesk\\clip_cache com ACL aberta a Users,
    permitindo que o Windows Explorer do usuario cole o arquivo sem Acesso Negado!
    """
    if is_system:
        base = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "SiNetRemoteDesk" / "clip_cache"
    else:
        base = Path(tempfile.gettempdir()) / "SiNetRemoteDesk_Clip"
    base.mkdir(parents=True, exist_ok=True)
    key = str(base).lower()
    if is_system and key not in _ACL_DONE_DIRS:
        _ACL_DONE_DIRS.add(key)
        _grant_users_acl(base, recursive=True)
    return base


def cleanup_old_clip_cache(cache_dir: Path, max_age_sec: int = 7200):
    try:
        if not cache_dir.exists():
            return
        now = time.time()
        for item in cache_dir.iterdir():
            try:
                if now - item.stat().st_mtime > max_age_sec:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


def _snapshot_signature(snap: dict) -> str:
    if not snap:
        return ""
    kind = snap.get("kind")
    if kind == "text":
        txt = snap.get("text", "")
        return f"text:{len(txt)}:{hashlib.md5(txt.encode('utf-8', 'ignore')).hexdigest()}" if txt else ""
    if kind == "image":
        dib = snap.get("dib") or b""
        return f"image:{len(dib)}:{hashlib.md5(dib[:65536] + dib[-4096:]).hexdigest()}" if dib else ""
    if kind == "files":
        paths = snap.get("paths") or []
        parts = []
        for p in paths:
            try:
                st = os.stat(p)
                parts.append(f"{p}|{st.st_size}|{int(st.st_mtime)}")
            except Exception:
                parts.append(str(p))
        return ("files:" + ";".join(parts)) if parts else ""
    return ""


def _prepare_upload_items(paths: list, temp_dir: Path) -> tuple:
    """Prepara lista de (nome, caminho_arquivo, tamanho) para upload; compacta pastas em .zip."""
    items = []
    temp_zips = []
    total = 0

    for raw in paths[:MAX_CLIP_FILES]:
        p = Path(raw)
        if not p.exists():
            continue
        if p.is_file():
            sz = p.stat().st_size
            if sz < 0 or sz > MAX_CLIP_FILE_BYTES:
                continue
            if total + sz > MAX_CLIP_BATCH_BYTES:
                break
            items.append((p.name, p, sz))
            total += sz
        elif p.is_dir():
            try:
                dir_size = 0
                file_list = []
                for root, _dirs, files in os.walk(p):
                    for fn in files:
                        fp = Path(root) / fn
                        try:
                            fsz = fp.stat().st_size
                        except Exception:
                            continue
                        dir_size += fsz
                        if dir_size > 150 * 1024 * 1024:
                            break
                        file_list.append(fp)
                    if dir_size > 150 * 1024 * 1024:
                        break
                if dir_size > 150 * 1024 * 1024:
                    continue
                zname = f"{p.name}.zip"
                zpath = temp_dir / f"zip_{uuid.uuid4().hex[:8]}_{zname}"
                with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if file_list:
                        for fp in file_list:
                            zf.write(fp, arcname=str(fp.relative_to(p.parent)))
                    else:
                        zf.writestr(f"{p.name}/", b"")
                zsz = zpath.stat().st_size
                if zsz >= 0 and zsz <= MAX_CLIP_FILE_BYTES and total + zsz <= MAX_CLIP_BATCH_BYTES:
                    items.append((zname, zpath, zsz))
                    temp_zips.append(zpath)
                    total += zsz
            except Exception:
                pass
    return items, temp_zips


def _open_http_conn(parsed, timeout: int):
    host = parsed.hostname
    if parsed.scheme == "https":
        port = parsed.port or 443
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=_make_ssl_context())
    port = parsed.port or 80
    return http.client.HTTPConnection(host, port, timeout=timeout)


def upload_clip_file(http_base: str, filename: str, file_path: Path, timeout: int = 180, on_progress=None) -> dict:
    """Envia arquivo em streaming (blocos de 256 KB, zero pico de RAM, ate 250 MB, 0-bytes suportado)."""
    full_url = f"{http_base.rstrip('/')}/api/clip/upload"
    parsed = urllib.parse.urlparse(full_url)
    req_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    fsize = Path(file_path).stat().st_size

    conn = _open_http_conn(parsed, timeout)
    try:
        conn.putrequest("POST", req_path)
        conn.putheader("Host", parsed.netloc)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(fsize))
        conn.putheader("X-Clip-Name", urllib.parse.quote(filename, safe=""))
        conn.putheader("User-Agent", "SiNetRemoteDesk-Clip/1.6")
        conn.putheader("Connection", "close")
        conn.endheaders()

        sent = 0
        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(256 * 1024)
                if not chunk:
                    break
                conn.send(chunk)
                sent += len(chunk)
                if on_progress:
                    try:
                        on_progress(sent, fsize)
                    except Exception:
                        pass

        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(body)
        except Exception:
            raise RuntimeError(f"HTTP {resp.status}: {body[:200]}")
        if resp.status >= 400 or not data.get("ok"):
            raise RuntimeError(data.get("error") or f"Falha HTTP {resp.status} no upload")
        return data
    finally:
        try:
            conn.close()
        except Exception:
            pass


def upload_clip_bytes(http_base: str, filename: str, raw_bytes: bytes, timeout: int = 90) -> dict:
    """Envia bytes em memoria (ex.: imagem CF_DIB) para /api/clip/upload."""
    full_url = f"{http_base.rstrip('/')}/api/clip/upload"
    parsed = urllib.parse.urlparse(full_url)
    req_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    buf = raw_bytes or b""

    conn = _open_http_conn(parsed, timeout)
    try:
        conn.putrequest("POST", req_path)
        conn.putheader("Host", parsed.netloc)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(len(buf)))
        conn.putheader("X-Clip-Name", urllib.parse.quote(filename, safe=""))
        conn.putheader("User-Agent", "SiNetRemoteDesk-Clip/1.6")
        conn.putheader("Connection", "close")
        conn.endheaders()
        if buf:
            mv = memoryview(buf)
            for off in range(0, len(buf), 256 * 1024):
                conn.send(mv[off : off + 256 * 1024])
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(body)
        if resp.status >= 400 or not data.get("ok"):
            raise RuntimeError(data.get("error") or f"Falha HTTP {resp.status}")
        return data
    finally:
        try:
            conn.close()
        except Exception:
            pass


def download_clip_file(http_base: str, clip_id: str, dest_dir: Path, filename: str, timeout: int = 180, on_progress=None, is_system: bool = False) -> Path:
    """Baixa arquivo em streaming (blocos de 256 KB) de /api/clip/download/:clipId."""
    full_url = f"{http_base.rstrip('/')}/api/clip/download/{urllib.parse.quote(str(clip_id), safe='')}"
    parsed = urllib.parse.urlparse(full_url)
    req_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")

    safe_name = os.path.basename(str(filename or "arquivo.bin"))
    safe_name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", safe_name).strip() or "arquivo.bin"
    dest_dir.mkdir(parents=True, exist_ok=True)
    if is_system:
        _grant_users_acl(dest_dir, recursive=False)
    dest = dest_dir / safe_name

    conn = _open_http_conn(parsed, timeout)
    try:
        conn.request("GET", req_path, headers={"User-Agent": "SiNetRemoteDesk-Clip/1.6", "Connection": "close"})
        resp = conn.getresponse()
        if resp.status >= 400:
            err_txt = resp.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {resp.status}: {err_txt[:200]}")
        total = int(resp.getheader("Content-Length") or 0)
        got = 0
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if on_progress:
                    try:
                        on_progress(got, total)
                    except Exception:
                        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass

    if is_system:
        _grant_users_acl(dest, recursive=False)
    return dest


def download_clip_bytes(http_base: str, clip_id: str, timeout: int = 90) -> bytes:
    full_url = f"{http_base.rstrip('/')}/api/clip/download/{urllib.parse.quote(str(clip_id), safe='')}"
    parsed = urllib.parse.urlparse(full_url)
    req_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    conn = _open_http_conn(parsed, timeout)
    try:
        conn.request("GET", req_path, headers={"User-Agent": "SiNetRemoteDesk-Clip/1.6", "Connection": "close"})
        resp = conn.getresponse()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")
        return resp.read()
    finally:
        try:
            conn.close()
        except Exception:
            pass


class ClipboardSyncController:
    """
    Controlador bidirecional de Area de Transferencia (Arquivos + Imagens + Texto) estilo AnyDesk/TeamViewer.
    - Janela proprietaria persistente (HWND vivo no _apply_loop) para Explorer aceitar colagem 100% das vezes
    - Barreira anti-corrida: segura Ctrl+V remoto enquanto arquivos estao baixando e cola assim que ficar pronto
    - Sincronizacao proativa opcional no foco/ativacao (permite Botao Direito -> Colar mesmo copiando antes!)
    - Confirmacao clipboard_ack para exibir feedback real no Operador
    """

    def __init__(
        self,
        get_ws_url_fn,
        is_active_fn,
        send_ws_json_fn,
        is_system: bool = False,
        attach_desktop_fn=None,
        on_notice_fn=None,
        on_auto_paste_fn=None,
        proactive_sync_on_activate: bool = False,
    ):
        self._get_ws_url = get_ws_url_fn
        self._is_active = is_active_fn
        self._send_ws_json = send_ws_json_fn
        self._is_system = bool(is_system)
        self._attach_desktop = attach_desktop_fn
        self._on_notice = on_notice_fn
        self._on_auto_paste = on_auto_paste_fn
        self._proactive_sync = bool(proactive_sync_on_activate)

        self._cache_dir = get_clip_cache_dir(self._is_system)
        cleanup_old_clip_cache(self._cache_dir)

        self._running = False
        self._watch_thread = None
        self._apply_thread = None
        self._apply_queue = queue.Queue()
        self._last_seq = 0
        self._last_pushed_sig = ""
        self._last_applied_sig = ""
        self._ignore_until = 0.0
        self._upload_lock = threading.Lock()
        self._upload_busy = False
        self._pending_paste_after_upload = False
        self._receive_lock = threading.Lock()
        self._receiving_files = False
        self._deferred_paste = False
        self._nudge_evt = threading.Event()
        self._owner_hwnd = None

    def _notify(self, msg: str):
        if self._on_notice:
            try:
                self._on_notice(msg)
            except Exception:
                pass

    def start(self):
        if self._running:
            return
        self._running = True
        self._watch_thread = threading.Thread(target=self._watch_loop, daemon=True, name="rd_clip_watch")
        self._watch_thread.start()
        self._apply_thread = threading.Thread(target=self._apply_loop, daemon=True, name="rd_clip_apply")
        self._apply_thread.start()

    def stop(self):
        self._running = False
        self._nudge_evt.set()
        try:
            self._apply_queue.put_nowait(None)
        except Exception:
            pass

    def reset_baseline(self):
        """Sincroniza o SequenceNumber inicial. Se proactive_sync=True (Operador), tambem agenda checagem local."""
        try:
            if self._attach_desktop:
                self._attach_desktop()
            self._last_seq = get_clipboard_seq()
        except Exception:
            pass
        if self._proactive_sync:
            self.sync_local_proactive()

    def nudge_check(self):
        """Dispara checagem rapida apos Ctrl+C / Ctrl+X / foco para envio quase instantaneo."""
        def _pulse():
            for delay in (0.12, 0.38):
                if not self._running:
                    return
                time.sleep(delay)
                self._nudge_evt.set()
        threading.Thread(target=_pulse, daemon=True, name="rd_clip_nudge").start()

    def is_receiving_files(self) -> bool:
        with self._receive_lock:
            return bool(self._receiving_files)

    def defer_paste_if_receiving(self) -> bool:
        """
        Chamado pelo Cliente quando Ctrl+V chega enquanto um lote de arquivos/imagem ainda esta baixando.
        Retorna True se segurou o Ctrl+V (que sera disparado automaticamente logo apos SetClipboardData!).
        """
        with self._receive_lock:
            if self._receiving_files:
                self._deferred_paste = True
                return True
        return False

    def _is_cache_paths(self, paths: list) -> bool:
        try:
            cache_prefix = str(self._cache_dir.resolve()).lower()
            return bool(paths) and all(str(Path(p).resolve()).lower().startswith(cache_prefix) for p in paths)
        except Exception:
            return False

    def sync_local_proactive(self):
        """
        Chamado pelo Operador ao conectar ou voltar o foco para a aba remota:
        se houver arquivos/texto/imagem no clipboard local que ainda nao foram enviados a esta sessao,
        envia em segundo plano (autoPaste=False) para que ate 'Botao Direito -> Colar' funcione na hora!
        """
        def _worker():
            try:
                if not self._running or not self._is_active():
                    return
                if time.time() < self._ignore_until or self._upload_busy:
                    return
                seq, snap = read_clipboard_snapshot()
                self._last_seq = seq
                if snap:
                    self._handle_local_change(snap)
            except Exception:
                pass
        threading.Thread(target=_worker, daemon=True, name="rd_clip_proactive").start()

    def sync_local_for_paste(self) -> bool:
        """
        Chamado pelo Operador Desktop ao apertar Ctrl+V na tela remota.
        Se o clipboard local tiver arquivos/imagem/texto que ainda nao terminaram de sincronizar,
        envia com autoPaste=True e retorna True para evitar um Ctrl+V prematuro antes do arquivo chegar!
        """
        try:
            if not self._is_active():
                return False
            seq, snap = read_clipboard_snapshot()
            self._last_seq = seq
            if not snap:
                return False

            kind = snap.get("kind")
            if kind == "files" and self._is_cache_paths(snap.get("paths") or []):
                return False

            sig = _snapshot_signature(snap)
            if not sig:
                return False

            if sig == self._last_applied_sig:
                return False

            with self._upload_lock:
                if self._upload_busy and sig == self._last_pushed_sig:
                    self._pending_paste_after_upload = True
                    return True

            if sig == self._last_pushed_sig:
                return False

            if kind == "text":
                txt = snap.get("text", "")
                if not txt:
                    return False
                self._last_pushed_sig = sig
                self._send_ws_json({"type": "clipboard_sync", "kind": "text", "text": txt, "autoPaste": True})
                return True

            if kind == "image":
                dib = snap.get("dib") or b""
                if not dib:
                    return False
                self._last_pushed_sig = sig
                self._start_image_upload(dib, auto_paste=True)
                return True

            if kind == "files":
                paths = snap.get("paths") or []
                if not paths:
                    return False
                self._last_pushed_sig = sig
                self._start_file_upload(paths, auto_paste=True)
                return True
        except Exception as e:
            self._notify(f"Aviso ao sincronizar Ctrl+V: {type(e).__name__}: {e}")
        return False

    def _watch_loop(self):
        was_active = False
        while self._running:
            try:
                active = bool(self._is_active())
                if not active:
                    was_active = False
                    self._nudge_evt.wait(0.45)
                    self._nudge_evt.clear()
                    continue

                if self._attach_desktop:
                    self._attach_desktop()

                if not was_active:
                    was_active = True
                    self._last_seq = get_clipboard_seq()
                    if self._proactive_sync:
                        self.sync_local_proactive()
                    self._nudge_evt.wait(0.22)
                    self._nudge_evt.clear()
                    continue

                if time.time() < self._ignore_until or self._upload_busy:
                    self._nudge_evt.wait(0.20)
                    self._nudge_evt.clear()
                    continue

                cur_seq = get_clipboard_seq()
                if cur_seq != self._last_seq and cur_seq != 0:
                    seq, snap = read_clipboard_snapshot()
                    self._last_seq = seq
                    if snap:
                        self._handle_local_change(snap)
            except Exception as e:
                self._notify(f"Aviso watch clipboard: {type(e).__name__}: {e}")
            self._nudge_evt.wait(0.22)
            self._nudge_evt.clear()

    def _handle_local_change(self, snap: dict):
        kind = snap.get("kind")
        if kind == "text":
            txt = snap.get("text", "")
            if not txt:
                return
            sig = _snapshot_signature(snap)
            if sig == self._last_pushed_sig or sig == self._last_applied_sig:
                return
            self._last_pushed_sig = sig
            self._send_ws_json({"type": "clipboard_sync", "kind": "text", "text": txt})
            return

        if kind == "image":
            dib = snap.get("dib") or b""
            if not dib:
                return
            sig = _snapshot_signature(snap)
            if not sig or sig == self._last_pushed_sig or sig == self._last_applied_sig:
                return
            self._last_pushed_sig = sig
            self._start_image_upload(dib, auto_paste=False)
            return

        if kind == "files":
            paths = snap.get("paths") or []
            if not paths or self._is_cache_paths(paths):
                return
            sig = _snapshot_signature(snap)
            if not sig or sig == self._last_pushed_sig or sig == self._last_applied_sig:
                return
            self._last_pushed_sig = sig
            self._start_file_upload(paths, auto_paste=False)

    def _start_image_upload(self, dib_bytes: bytes, auto_paste: bool = False):
        with self._upload_lock:
            if self._upload_busy:
                if auto_paste:
                    self._pending_paste_after_upload = True
                return
            self._upload_busy = True
            self._pending_paste_after_upload = bool(auto_paste)
        threading.Thread(
            target=self._upload_and_notify_image,
            args=(dib_bytes,),
            daemon=True,
            name="rd_clip_img_up",
        ).start()

    def _upload_and_notify_image(self, dib_bytes: bytes):
        try:
            http_base = ws_url_to_http_base(self._get_ws_url())
            if not http_base:
                return
            self._notify("🖼️ Sincronizando imagem copiada...")
            res = upload_clip_bytes(http_base, "clipboard.dib", dib_bytes)
            with self._upload_lock:
                should_auto_paste = self._pending_paste_after_upload
                self._pending_paste_after_upload = False
            if res.get("clipId") and self._is_active():
                payload = {
                    "type": "clipboard_sync",
                    "kind": "image",
                    "clipId": res["clipId"],
                    "size": res.get("size", len(dib_bytes)),
                    "batchId": uuid.uuid4().hex[:10],
                }
                if should_auto_paste:
                    payload["autoPaste"] = True
                self._send_ws_json(payload)
                self._notify("🖼️ Imagem enviada ao outro PC!")
        except Exception as e:
            self._notify(f"Aviso ao sincronizar imagem: {type(e).__name__}: {e}")
        finally:
            with self._upload_lock:
                self._upload_busy = False
                self._pending_paste_after_upload = False

    def _start_file_upload(self, paths: list, auto_paste: bool = False):
        with self._upload_lock:
            if self._upload_busy:
                if auto_paste:
                    self._pending_paste_after_upload = True
                return
            self._upload_busy = True
            self._pending_paste_after_upload = bool(auto_paste)
        threading.Thread(
            target=self._upload_and_notify_files,
            args=(list(paths),),
            daemon=True,
            name="rd_clip_up",
        ).start()

    def _upload_and_notify_files(self, paths: list):
        temp_zips = []
        try:
            http_base = ws_url_to_http_base(self._get_ws_url())
            if not http_base:
                return
            items, temp_zips = _prepare_upload_items(paths, self._cache_dir)
            if not items:
                self._notify("⚠️ Arquivo(s) copiado(s) excedem 250 MB ou inacessíveis.")
                return
            self._notify(f"📋 Enviando {len(items)} arquivo(s) copiado(s)...")
            uploaded = []
            for idx, (fname, fpath, fsz) in enumerate(items, 1):
                last_pct = [-1]
                def _prog(sent, total, _fname=fname, _idx=idx):
                    if total > 512 * 1024:
                        pct = int((sent * 100) / total)
                        if pct >= last_pct[0] + 15:
                            last_pct[0] = pct
                            self._notify(f"📋 Enviando ({_idx}/{len(items)}) {_fname}: {pct}%")
                res = upload_clip_file(http_base, fname, fpath, on_progress=_prog)
                uploaded.append({
                    "clipId": res["clipId"],
                    "name": res.get("name", fname),
                    "size": res.get("size", fsz),
                })
            with self._upload_lock:
                should_auto_paste = self._pending_paste_after_upload
                self._pending_paste_after_upload = False
            if uploaded and self._is_active():
                payload = {
                    "type": "clipboard_sync",
                    "kind": "files",
                    "files": uploaded,
                    "batchId": uuid.uuid4().hex[:10],
                }
                if should_auto_paste:
                    payload["autoPaste"] = True
                self._send_ws_json(payload)
                self._notify(f"⏳ Aguardando outro PC preparar {len(uploaded)} arquivo(s)...")
        except Exception as e:
            self._notify(f"❌ Erro ao copiar arquivo remoto: {e}")
        finally:
            for zp in temp_zips:
                try:
                    zp.unlink(missing_ok=True)
                except Exception:
                    pass
            with self._upload_lock:
                self._upload_busy = False
                self._pending_paste_after_upload = False

    def apply_remote_clipboard(self, msg: dict):
        """Enfileira texto, imagem ou arquivos recebidos do outro PC para aplicacao na thread dedicada."""
        if not msg:
            return
        kind = str(msg.get("kind") or "")
        if kind in ("files", "image"):
            with self._receive_lock:
                self._receiving_files = True
        try:
            self._apply_queue.put_nowait(dict(msg))
        except Exception:
            if kind in ("files", "image"):
                with self._receive_lock:
                    self._receiving_files = False

    def _ensure_apply_owner_hwnd(self):
        """Mantem uma janela proprietaria viva na thread _apply_loop (critico p/ Explorer aceitar CF_HDROP!)."""
        if self._attach_desktop:
            # Se precisa trocar de desktop (ex.: Default <-> Winlogon), destroi owner antes de SetThreadDesktop
            if self._owner_hwnd:
                try:
                    switched = self._attach_desktop()
                    if switched:
                        _destroy_owner_hwnd(self._owner_hwnd)
                        self._owner_hwnd = None
                except Exception:
                    _destroy_owner_hwnd(self._owner_hwnd)
                    self._owner_hwnd = None
                    try:
                        self._attach_desktop()
                    except Exception:
                        pass
            else:
                try:
                    self._attach_desktop()
                except Exception:
                    pass
        if not self._owner_hwnd:
            self._owner_hwnd = _create_owner_hwnd()
        return self._owner_hwnd

    def _apply_loop(self):
        try:
            while self._running:
                _pump_owner_messages(self._owner_hwnd)
                try:
                    msg = self._apply_queue.get(timeout=0.25)
                except queue.Empty:
                    continue
                if msg is None:
                    break
                self._apply_remote_worker(msg)
        finally:
            if self._owner_hwnd:
                _destroy_owner_hwnd(self._owner_hwnd)
                self._owner_hwnd = None

    def _send_ack(self, batch_id: str, ok: bool, kind: str = "files", count: int = 0, names: str = "", error: str = ""):
        try:
            self._send_ws_json({
                "type": "clipboard_ack",
                "batchId": batch_id,
                "ok": bool(ok),
                "kind": kind,
                "count": int(count),
                "names": names,
                "error": error,
            })
        except Exception:
            pass

    def _apply_remote_worker(self, msg: dict):
        kind = str(msg.get("kind") or "")
        batch_id = str(msg.get("batchId") or "")
        try:
            hwnd = self._ensure_apply_owner_hwnd()

            if kind == "text":
                txt = str(msg.get("text") or "")
                if not txt:
                    return
                sig = _snapshot_signature({"kind": "text", "text": txt})
                self._last_applied_sig = sig
                self._last_pushed_sig = sig
                self._ignore_until = time.time() + 1.4
                self._last_seq = write_clipboard_text(txt, owner_hwnd=hwnd)
                if msg.get("autoPaste") and self._on_auto_paste:
                    time.sleep(0.08)
                    self._on_auto_paste()
                return

            if kind == "image":
                cid = msg.get("clipId")
                if not cid:
                    return
                http_base = ws_url_to_http_base(self._get_ws_url())
                if not http_base:
                    return
                dib = download_clip_bytes(http_base, cid)
                if dib:
                    sig = _snapshot_signature({"kind": "image", "dib": dib})
                    self._last_applied_sig = sig
                    self._last_pushed_sig = sig
                    self._ignore_until = time.time() + 1.6
                    self._last_seq = write_clipboard_dib(dib, owner_hwnd=hwnd)
                    self._notify("🖼️ Imagem pronta para Ctrl+V!")
                    self._send_ack(batch_id, True, kind="image", count=1, names="Imagem")
                    with self._receive_lock:
                        should_paste = bool(msg.get("autoPaste")) or self._deferred_paste
                        self._deferred_paste = False
                        if self._apply_queue.empty():
                            self._receiving_files = False
                    if should_paste and self._on_auto_paste:
                        time.sleep(0.12)
                        self._on_auto_paste()
                return

            if kind == "files":
                files = msg.get("files") or []
                if not files:
                    return
                http_base = ws_url_to_http_base(self._get_ws_url())
                if not http_base:
                    return
                batch = re.sub(r"[^a-zA-Z0-9_-]", "", str(batch_id or uuid.uuid4().hex[:10])) or uuid.uuid4().hex[:10]
                batch_dir = self._cache_dir / f"b_{int(time.time())}_{batch}"
                batch_dir.mkdir(parents=True, exist_ok=True)
                if self._is_system:
                    _grant_users_acl(batch_dir, recursive=False)
                self._notify(f"📥 Baixando {len(files)} arquivo(s) para colar (Ctrl+V)...")

                local_paths = []
                for f in files[:MAX_CLIP_FILES]:
                    cid = f.get("clipId")
                    fname = f.get("name") or "arquivo.bin"
                    if not cid:
                        continue
                    saved = download_clip_file(http_base, cid, batch_dir, fname, is_system=self._is_system)
                    local_paths.append(str(saved))

                if local_paths:
                    sig = _snapshot_signature({"kind": "files", "paths": local_paths})
                    self._last_applied_sig = sig
                    self._last_pushed_sig = sig
                    self._ignore_until = time.time() + 2.2
                    new_seq, verified = write_clipboard_files(local_paths, owner_hwnd=hwnd)
                    self._last_seq = new_seq
                    names = ", ".join(Path(p).name for p in local_paths[:3])
                    if len(local_paths) > 3:
                        names += f" (+{len(local_paths) - 3})"
                    if verified:
                        self._notify(f"✅ Pronto p/ Ctrl+V: {names}")
                        self._send_ack(batch_id, True, kind="files", count=len(local_paths), names=names)
                    else:
                        err_code = ctypes.get_last_error()
                        self._notify(f"⚠️ Clipboard CF_HDROP não confirmado (err={err_code})")
                        self._send_ack(batch_id, False, kind="files", count=len(local_paths), names=names, error=f"Win32 err={err_code}")

                    with self._receive_lock:
                        should_paste = bool(msg.get("autoPaste")) or self._deferred_paste
                        self._deferred_paste = False
                        if self._apply_queue.empty():
                            self._receiving_files = False

                    if verified and should_paste and self._on_auto_paste:
                        time.sleep(0.14)
                        self._on_auto_paste()
        except Exception as e:
            self._notify(f"❌ Erro ao receber clipboard: {e}")
            if kind in ("files", "image"):
                self._send_ack(batch_id, False, kind=kind, error=str(e))
        finally:
            if kind in ("files", "image"):
                with self._receive_lock:
                    if self._apply_queue.empty():
                        self._receiving_files = False
                        self._deferred_paste = False
