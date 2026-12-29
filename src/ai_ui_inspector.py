"""
Ultra-lightweight, zero-dependency Windows UI Inspector & Remote AI Primitives
for RemoteDesk Client (pure ctypes + stdlib — no comtypes/pywinauto bloat!).

Provides:
- Pure ctypes IUIAutomation COM tree inspection (WinForms, WPF, Chrome, Edge,
  Electron, Explorer, UWP, Win32) with automatic Win32 EnumChildWindows fallback
- Compact token-saving text representation of windows & controls with @(cx,cy)
- Native Win32 clipboard read/write
- Safe, UTF-8, timeout-protected PowerShell/CMD runner with output truncation
- Compact remote text/log file reader (head/tail/grep)
"""
import ctypes
import os
import re
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

ole32 = ctypes.windll.ole32
oleaut32 = ctypes.windll.oleaut32
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _make_guid(s: str) -> _GUID:
    g = _GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
    return g


_CLSID_CUIAUTOMATION = _make_guid("{FF48DBA4-60EF-4201-AA87-54103EEF594E}")
_IID_IUIAUTOMATION = _make_guid("{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}")
_IID_IVALUEPATTERN = _make_guid("{A94CD8B1-0844-4CD6-9D2D-640537AB39E9}")
_UIA_VALUE_PATTERN_ID = 10002

# Short token-saving control type labels
_CONTROL_TYPES = {
    50000: "Btn",
    50001: "Cal",
    50002: "Chk",
    50003: "Combo",
    50004: "Edit",
    50005: "Link",
    50006: "Img",
    50007: "Item",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "Prog",
    50013: "Radio",
    50014: "Scroll",
    50015: "Slider",
    50016: "Spin",
    50017: "Status",
    50018: "Tab",
    50019: "TabItem",
    50020: "Txt",
    50021: "Toolbar",
    50022: "Tip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "Grid",
    50029: "Row",
    50030: "Doc",
    50031: "SplitBtn",
    50032: "Win",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Sep",
}

_INTERACTIVE_TYPES = {
    "Btn", "Chk", "Combo", "Edit", "Link", "Item",
    "MenuItem", "Radio", "Slider", "Spin", "TabItem",
    "TreeItem", "SplitBtn", "Row", "HeaderItem",
}

_VALUE_CANDIDATE_TYPES = {"Edit", "Combo", "Doc", "Spin", "Slider", "Custom"}

_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_SMTO_ABORTIFHUNG = 0x0002


def _com_call(ptr: ctypes.c_void_p, idx: int, restype, argtypes, *args):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn_addr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[idx]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)
    return fn(ptr, *args)


def _com_release(ptr: ctypes.c_void_p):
    if ptr and ptr.value:
        try:
            _com_call(ptr, 2, ctypes.c_ulong, [])
        except Exception:
            pass


def _bstr_to_str(bstr_ptr: ctypes.c_void_p) -> str:
    if not bstr_ptr or not bstr_ptr.value:
        return ""
    try:
        return ctypes.wstring_at(bstr_ptr.value)
    finally:
        try:
            oleaut32.SysFreeString(bstr_ptr)
        except Exception:
            pass


def _clean_text(s: str, max_len: int = 120) -> str:
    if not s:
        return ""
    s = re.sub(r"[\r\n\t]+", " ", str(s)).strip()
    s = re.sub(r"\s{2,}", " ", s)
    if len(s) > max_len:
        return s[: max_len - 1] + "…"
    return s


def get_window_title(hwnd: int) -> str:
    try:
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    except Exception:
        return ""


def get_window_rect(hwnd: int) -> dict | None:
    try:
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return None
        return {"x": rect.left, "y": rect.top, "width": w, "height": h}
    except Exception:
        return None


def find_window_hwnd(query: str = "") -> tuple[int, str, dict | None]:
    """Finds a visible top-level window by substring query, or returns the foreground window."""
    q = (query or "").strip().lower()
    if not q:
        fg = user32.GetForegroundWindow()
        if fg:
            return int(fg), get_window_title(fg), get_window_rect(fg)

    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        title = get_window_title(hwnd)
        if not title:
            return True
        rect = get_window_rect(hwnd)
        if not rect or rect["width"] < 20 or rect["height"] < 20:
            return True
        if not q:
            found.append((int(hwnd), title, rect))
            return False
        if q in title.lower():
            found.append((int(hwnd), title, rect))
            return False
        return True

    user32.EnumWindows(enum_proc, 0)
    if found:
        return found[0]
    return 0, "", None


def _get_win32_control_text(hwnd: int) -> str:
    txt = get_window_title(hwnd)
    if txt:
        return txt
    try:
        res_len = ctypes.c_size_t(0)
        ok = user32.SendMessageTimeoutW(
            hwnd, _WM_GETTEXTLENGTH, 0, 0, _SMTO_ABORTIFHUNG, 80, ctypes.byref(res_len)
        )
        if not ok or res_len.value <= 0:
            return ""
        n = min(int(res_len.value), 256)
        buf = ctypes.create_unicode_buffer(n + 1)
        res_got = ctypes.c_size_t(0)
        ok2 = user32.SendMessageTimeoutW(
            hwnd, _WM_GETTEXT, n + 1, ctypes.byref(buf), _SMTO_ABORTIFHUNG, 80, ctypes.byref(res_got)
        )
        if ok2 and buf.value:
            return buf.value.strip()
    except Exception:
        pass
    return ""


def _win32_class_to_short(cls_name: str) -> str:
    c = cls_name.lower()
    if "button" in c:
        return "Btn"
    if "edit" in c or "richedit" in c:
        return "Edit"
    if "static" in c or "label" in c:
        return "Txt"
    if "combo" in c:
        return "Combo"
    if "list" in c:
        return "List"
    if "tree" in c:
        return "Tree"
    if "tab" in c:
        return "Tab"
    return cls_name[:14] or "Ctrl"


def _inspect_win32_children(
    hwnd: int,
    max_nodes: int = 120,
    only_interactive: bool = False,
    text_filter: str = "",
) -> list[dict]:
    elements = []
    flt = (text_filter or "").strip().lower()
    cls_buf = ctypes.create_unicode_buffer(128)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def child_proc(ch, _lp):
        if len(elements) >= max_nodes:
            return False
        if not user32.IsWindowVisible(ch):
            return True
        rect = get_window_rect(ch)
        if not rect or rect["width"] < 4 or rect["height"] < 4:
            return True
        user32.GetClassNameW(ch, cls_buf, 128)
        ctype = _win32_class_to_short(cls_buf.value)
        if only_interactive and ctype not in _INTERACTIVE_TYPES:
            return True
        txt = _clean_text(_get_win32_control_text(ch), 120)
        if not txt and ctype not in ("Edit", "Combo", "Btn"):
            return True
        if flt and flt not in txt.lower() and flt not in ctype.lower():
            return True
        cx = rect["x"] + rect["width"] // 2
        cy = rect["y"] + rect["height"] // 2
        item = {
            "type": ctype,
            "name": txt,
            "cx": cx,
            "cy": cy,
            "rect": [rect["x"], rect["y"], rect["width"], rect["height"]],
            "enabled": bool(user32.IsWindowEnabled(ch)),
        }
        elements.append(item)
        return True

    try:
        user32.EnumChildWindows(hwnd, child_proc, 0)
    except Exception:
        pass
    return elements


def _inspect_uia_tree(
    hwnd: int,
    max_nodes: int = 120,
    max_depth: int = 7,
    only_interactive: bool = False,
    text_filter: str = "",
    time_budget_sec: float = 2.2,
) -> list[dict]:
    """Walks the Windows UI Automation ControlView tree via pure ctypes COM."""
    deadline = time.perf_counter() + max(0.4, min(6.0, time_budget_sec))
    flt = (text_filter or "").strip().lower()
    elements = []
    seen = set()

    hr_init = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    should_uninit = hr_init in (0, 1)
    uia = ctypes.c_void_p()
    walker = ctypes.c_void_p()
    root = ctypes.c_void_p()

    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_CUIAUTOMATION),
            None,
            1,  # CLSCTX_INPROC_SERVER
            ctypes.byref(_IID_IUIAUTOMATION),
            ctypes.byref(uia),
        )
        if hr != 0 or not uia.value:
            return []

        hr_el = _com_call(
            uia, 6, ctypes.c_long,
            [wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)],
            hwnd, ctypes.byref(root),
        )
        if hr_el != 0 or not root.value:
            return []

        hr_w = _com_call(
            uia, 14, ctypes.c_long,
            [ctypes.POINTER(ctypes.c_void_p)],
            ctypes.byref(walker),
        )
        if hr_w != 0 or not walker.value:
            return []

        def read_value(elem_ptr: ctypes.c_void_p) -> str:
            pat = ctypes.c_void_p()
            hr_p = _com_call(
                elem_ptr, 14, ctypes.c_long,
                [ctypes.c_int, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                _UIA_VALUE_PATTERN_ID, ctypes.byref(_IID_IVALUEPATTERN), ctypes.byref(pat),
            )
            if hr_p != 0 or not pat.value:
                return ""
            try:
                bval = ctypes.c_void_p()
                if _com_call(pat, 4, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(bval)) == 0:
                    return _clean_text(_bstr_to_str(bval), 120)
            except Exception:
                return ""
            finally:
                _com_release(pat)
            return ""

        visited_nodes = [0]
        max_visits = max(600, max_nodes * 12)

        def walk(elem_ptr: ctypes.c_void_p, depth: int):
            if len(elements) >= max_nodes or visited_nodes[0] >= max_visits or time.perf_counter() > deadline:
                return
            visited_nodes[0] += 1

            # Skip offscreen subtrees early
            offscreen = wintypes.BOOL(0)
            if _com_call(elem_ptr, 38, ctypes.c_long, [ctypes.POINTER(wintypes.BOOL)], ctypes.byref(offscreen)) == 0:
                if offscreen.value and depth > 0:
                    return

            ct_id = ctypes.c_int(0)
            _com_call(elem_ptr, 21, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(ct_id))
            ctype = _CONTROL_TYPES.get(ct_id.value, f"C{ct_id.value}")

            bname = ctypes.c_void_p()
            _com_call(elem_ptr, 23, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(bname))
            name = _clean_text(_bstr_to_str(bname), 120)

            rc = wintypes.RECT()
            _com_call(elem_ptr, 43, ctypes.c_long, [ctypes.POINTER(wintypes.RECT)], ctypes.byref(rc))
            w = rc.right - rc.left
            h = rc.bottom - rc.top

            val = ""
            if ctype in _VALUE_CANDIDATE_TYPES and w > 4 and h > 4:
                val = read_value(elem_ptr)

            is_interesting = (
                depth > 0
                and w > 4
                and h > 4
                and (
                    (not only_interactive and (bool(name) or bool(val) or ctype in ("Edit", "Combo")))
                    or (only_interactive and ctype in _INTERACTIVE_TYPES and (bool(name) or bool(val) or ctype in ("Edit", "Combo")))
                )
            )
            if ctype in ("Pane", "Group", "Custom", "TitleBar", "Sep", "Scroll", "Thumb") and not val:
                if only_interactive or not name:
                    is_interesting = False

            if is_interesting:
                if flt:
                    hay = f"{name} {val} {ctype}".lower()
                    if flt not in hay:
                        is_interesting = False

            if is_interesting:
                cx = rc.left + w // 2
                cy = rc.top + h // 2
                dedup_key = (ctype, name, val, cx // 4, cy // 4)
                if dedup_key not in seen:
                    seen.add(dedup_key)
                    en = wintypes.BOOL(1)
                    _com_call(elem_ptr, 28, ctypes.c_long, [ctypes.POINTER(wintypes.BOOL)], ctypes.byref(en))
                    item = {
                        "type": ctype,
                        "name": name,
                        "cx": cx,
                        "cy": cy,
                        "rect": [rc.left, rc.top, w, h],
                        "enabled": bool(en.value),
                    }
                    if val and val != name:
                        item["val"] = val
                    elements.append(item)

            if depth >= max_depth:
                return

            child = ctypes.c_void_p()
            hr_c = _com_call(
                walker, 4, ctypes.c_long,
                [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                elem_ptr, ctypes.byref(child),
            )
            if hr_c != 0 or not child.value:
                return

            cur = child
            while cur.value and len(elements) < max_nodes and visited_nodes[0] < max_visits and time.perf_counter() <= deadline:
                walk(cur, depth + 1)
                nxt = ctypes.c_void_p()
                hr_n = _com_call(
                    walker, 6, ctypes.c_long,
                    [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                    cur, ctypes.byref(nxt),
                )
                _com_release(cur)
                if hr_n != 0 or not nxt.value:
                    break
                cur = nxt

        walk(root, 0)
    except Exception:
        pass
    finally:
        _com_release(root)
        _com_release(walker)
        _com_release(uia)
        if should_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass

    return elements


def format_ui_compact(window_title: str, window_rect: dict | None, elements: list[dict]) -> str:
    """Formats UI elements into a minimal-token table with exact click centers."""
    lines = []
    if window_rect:
        lines.append(
            f'WIN: "{window_title}" [{window_rect["x"]},{window_rect["y"]},{window_rect["width"]},{window_rect["height"]}]'
        )
    else:
        lines.append(f'WIN: "{window_title}"')
    for i, el in enumerate(elements):
        parts = [f'#{i} [{el["type"]}]']
        if el.get("name"):
            parts.append(f'"{el["name"]}"')
        if el.get("val"):
            parts.append(f'val="{el["val"]}"')
        if not el.get("enabled", True):
            parts.append("(disabled)")
        parts.append(f'@({el["cx"]},{el["cy"]})')
        lines.append(" ".join(parts))
    return "\n".join(lines)


def inspect_ui_tree(
    window_query: str = "",
    max_nodes: int = 100,
    max_depth: int = 7,
    only_interactive: bool = False,
    text_filter: str = "",
) -> dict:
    """Inspects active or named window using UIA (with automatic Win32 fallback)."""
    t0 = time.perf_counter()
    max_nodes = max(10, min(300, int(max_nodes or 100)))
    max_depth = max(2, min(12, int(max_depth or 7)))

    hwnd, title, rect = find_window_hwnd(window_query)
    if not hwnd:
        return {
            "ok": False,
            "error": f"Janela não encontrada: {window_query or '(janela ativa)'}",
            "elements": [],
            "compact": "",
        }

    source = "uia"
    elements = _inspect_uia_tree(
        hwnd,
        max_nodes=max_nodes,
        max_depth=max_depth,
        only_interactive=only_interactive,
        text_filter=text_filter,
    )
    if len(elements) < 3:
        w32 = _inspect_win32_children(
            hwnd,
            max_nodes=max_nodes,
            only_interactive=only_interactive,
            text_filter=text_filter,
        )
        if len(w32) > len(elements):
            elements = w32
            source = "win32"

    for i, el in enumerate(elements):
        el["i"] = i

    return {
        "ok": True,
        "source": source,
        "window": title,
        "window_rect": rect,
        "count": len(elements),
        "ms": int((time.perf_counter() - t0) * 1000),
        "elements": elements,
        "compact": format_ui_compact(title, rect, elements),
    }


def find_element_by_text(
    query: str,
    window_query: str = "",
    control_type: str = "",
    index: int = 0,
    only_interactive: bool = False,
) -> dict | None:
    """Finds a UI control matching text/name/value and returns its element dict with (cx, cy)."""
    q = (query or "").strip().lower()
    if not q:
        return None
    ct = (control_type or "").strip().lower()
    res = inspect_ui_tree(
        window_query=window_query,
        max_nodes=220,
        max_depth=8,
        only_interactive=only_interactive,
        text_filter="",
    )
    if not res.get("ok"):
        return None

    exact = []
    partial = []
    for el in res["elements"]:
        if ct and ct not in el["type"].lower():
            continue
        name_l = (el.get("name") or "").lower()
        val_l = (el.get("val") or "").lower()
        if name_l == q or val_l == q:
            exact.append(el)
        elif q in name_l or q in val_l:
            partial.append(el)

    matches = exact + partial
    if not matches:
        return None
    idx = max(0, min(int(index or 0), len(matches) - 1))
    return matches[idx]


def read_clipboard_text(max_chars: int = 6000) -> str:
    """Reads Unicode text from the Windows clipboard using pure ctypes."""
    try:
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        if not user32.OpenClipboard(None):
            return ""
        try:
            hmem = user32.GetClipboardData(13)  # CF_UNICODETEXT
            if not hmem:
                return ""
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                return ""
            try:
                txt = ctypes.wstring_at(ptr)
                if max_chars > 0 and len(txt) > max_chars:
                    return txt[:max_chars] + f"\n... [+{len(txt) - max_chars} chars truncados]"
                return txt
            finally:
                kernel32.GlobalUnlock(hmem)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


def set_clipboard_text(text: str) -> bool:
    """Writes Unicode text to the Windows clipboard using pure ctypes."""
    try:
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        data = str(text).encode("utf-16-le") + b"\x00\x00"
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            hmem = kernel32.GlobalAlloc(0x0002, len(data))
            if not hmem:
                return False
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                return False
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(hmem)
            user32.SetClipboardData(13, hmem)
            return True
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


def _truncate_text(s: str, max_chars: int) -> tuple[str, bool]:
    if max_chars <= 0 or len(s) <= max_chars:
        return s, False
    head = max_chars // 3
    tail = max_chars - head
    omitted = len(s) - max_chars
    return f"{s[:head]}\n... [{omitted} chars omitidos] ...\n{s[-tail:]}", True


def run_shell_command(
    command: str,
    shell: str = "powershell",
    timeout: float = 25.0,
    max_chars: int = 6000,
    cwd: str = "",
) -> dict:
    """Runs a hidden PowerShell or CMD command with UTF-8 output & token-safe truncation."""
    cmd_str = str(command or "").strip()
    if not cmd_str:
        return {"ok": False, "exit_code": -1, "stdout": "", "stderr": "Comando vazio."}

    timeout = max(2.0, min(120.0, float(timeout or 25.0)))
    max_chars = max(500, min(40000, int(max_chars or 6000)))
    sh = str(shell or "powershell").lower()

    if sh == "cmd":
        args = ["cmd.exe", "/d", "/c", f"chcp 65001 >nul & {cmd_str}"]
    else:
        ps_wrapped = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$OutputEncoding = [System.Text.Encoding]::UTF8; "
            + cmd_str
        )
        args = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-Command", ps_wrapped,
        ]

    run_cwd = cwd if (cwd and os.path.isdir(cwd)) else None
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=run_cwd,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
        stdout, trunc_out = _truncate_text(proc.stdout.strip(), max_chars)
        stderr, trunc_err = _truncate_text(proc.stderr.strip(), min(max_chars, 2500))
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "truncated": trunc_out or trunc_err,
            "ms": int((time.perf_counter() - t0) * 1000),
        }
    except subprocess.TimeoutExpired as e:
        out_s = (e.stdout or "") if isinstance(e.stdout, str) else ""
        err_s = (e.stderr or "") if isinstance(e.stderr, str) else ""
        stdout, _ = _truncate_text(out_s.strip(), max_chars)
        return {
            "ok": False,
            "exit_code": -2,
            "stdout": stdout,
            "stderr": f"Timeout após {timeout:.0f}s. {err_s[:500]}".strip(),
            "ms": int((time.perf_counter() - t0) * 1000),
        }
    except Exception as e:
        return {
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": str(e),
            "ms": int((time.perf_counter() - t0) * 1000),
        }


def read_text_file_compact(
    path: str,
    tail_lines: int = 80,
    head_lines: int = 0,
    grep: str = "",
    max_chars: int = 6000,
) -> dict:
    """Reads a text/log file remotely using tail/head/grep so huge logs cost tiny tokens."""
    p = Path(str(path or "").strip())
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": f"Arquivo não encontrado: {p}"}
    try:
        size = p.stat().st_size
        # Read at most last 2 MB if tailing a huge log file
        if size > 2 * 1024 * 1024 and not head_lines:
            with open(p, "rb") as f:
                f.seek(-2 * 1024 * 1024, os.SEEK_END)
                raw = f.read()
        else:
            raw = p.read_bytes()[: 2 * 1024 * 1024]

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1", errors="replace")

        lines = text.splitlines()
        total_lines = len(lines)
        if grep:
            g = grep.lower()
            lines = [ln for ln in lines if g in ln.lower()]

        if head_lines and int(head_lines) > 0:
            lines = lines[: int(head_lines)]
        elif tail_lines and int(tail_lines) > 0:
            lines = lines[-int(tail_lines) :]

        content, trunc = _truncate_text("\n".join(lines), max(500, min(30000, int(max_chars or 6000))))
        return {
            "ok": True,
            "path": str(p),
            "size": size,
            "total_lines": total_lines,
            "returned_lines": len(lines),
            "truncated": trunc,
            "content": content,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
