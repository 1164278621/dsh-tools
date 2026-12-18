"""给 Edge 的 dl2 扩展弹窗做原生圆角裁剪。

扩展 action popup 是 Chromium 创建的直角原生窗口，页面 CSS 透明裁不到宿主窗口。
后台每 120ms 找一次标题为“下载”、宽约 392px 的 Edge Chrome_WidgetWin 顶层窗口，
用 GDI SetWindowRgn 把它的 HWND 真正裁成 14px 圆角。窗口高度变化时自动重设。
"""
import ctypes
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
user32.SetWindowRgn.restype = ctypes.c_int
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

WINFUNCTYPE = ctypes.WINFUNCTYPE
LPARAM = ctypes.c_void_p


def _proc_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(len(buf))
        return buf.value.lower() if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        kernel32.CloseHandle(h)


def _find_popup():
    found = []
    cbtype = WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, LPARAM)

    def cb(h, _l):
        try:
            if not user32.IsWindowVisible(h):
                return True
            cls = ctypes.create_unicode_buffer(128)
            if not user32.GetClassNameW(h, cls, 128) or cls.value != "Chrome_WidgetWin_1":
                return True
            r = wintypes.RECT()
            if not user32.GetWindowRect(h, ctypes.byref(r)):
                return True
            w, hh = r.right - r.left, r.bottom - r.top
            if not (360 <= w <= 480 and 70 <= hh <= 950):
                return True
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(h, title, 256)
            if title.value.strip() not in ("", "下载"):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if not _proc_name(pid.value).endswith("msedge.exe"):
                return True
            found.append((int(h), w, hh))
        except Exception:
            pass
        return True

    user32.EnumWindows(cbtype(cb), None)
    return found


def start_popup_rounder(radius=14, interval=0.05):
    shaped = {}

    def loop():
        while True:
            try:
                seen = set()
                for hwnd, w, h in _find_popup():
                    seen.add(hwnd)
                    key = (w, h)
                    # 右/下各加 1：GDI 区域右下边界不包含在区域内。
                    # Chromium 会在重绘/滚动时重置区域，所以每轮都重申一次。
                    rgn = gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, radius * 2, radius * 2)
                    if not rgn:
                        continue
                    if user32.SetWindowRgn(hwnd, rgn, True):
                        shaped[hwnd] = key
                    else:
                        gdi32.DeleteObject(rgn)
                for old in list(shaped):
                    if old not in seen:
                        shaped.pop(old, None)
            except Exception:
                pass
            time.sleep(interval)

    t = threading.Thread(target=loop, name="dl2-edge-popup-rounder", daemon=True)
    t.start()
    return t
