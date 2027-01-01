"""Use the Windows move/size loop while keeping the HTML title bar."""
import ctypes as ct
from ctypes import wintypes as wt
import threading
import time

from backend import core

GWL_STYLE = -16
WS_POPUP = 0x80000000
WS_OVERLAPPEDWINDOW = 0x00CF0000
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCDESTROY = 0x0082
WM_NCLBUTTONDOWN = 0x00A1
WM_SYSCOMMAND = 0x0112
WM_STYLECHANGING = 0x007C
SWP_FRAMECHANGED = 0x0020
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_KEEP_BOUNDS = 0x0001 | 0x0002 | 0x0004 | 0x0010
VK_LBUTTON = 0x01
VK_ESCAPE = 0x1B
RESIZE_POLL = 0.008
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17
RESIZE_EDGE_MAP = {
    "w": HTLEFT,
    "e": HTRIGHT,
    "n": HTTOP,
    "nw": HTTOPLEFT,
    "ne": HTTOPRIGHT,
    "s": HTBOTTOM,
    "sw": HTBOTTOMLEFT,
    "se": HTBOTTOMRIGHT,
}
RESIZE_BORDER = 6


class MonitorInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("monitor", wt.RECT),
                ("work", wt.RECT), ("flags", wt.DWORD)]


class WindowPlacement(ct.Structure):
    _fields_ = [("length", wt.UINT), ("flags", wt.UINT),
                ("showCmd", wt.UINT), ("ptMinPosition", wt.POINT),
                ("ptMaxPosition", wt.POINT), ("rcNormalPosition", wt.RECT)]


user = ct.WinDLL("user32", use_last_error=True)
controls = ct.WinDLL("comctl32", use_last_error=True)
SubclassProc = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
                             ct.c_size_t, ct.c_size_t)
controls.SetWindowSubclass.argtypes = [wt.HWND, SubclassProc, ct.c_size_t, ct.c_size_t]
controls.RemoveWindowSubclass.argtypes = [wt.HWND, SubclassProc, ct.c_size_t]
controls.DefSubclassProc.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
controls.DefSubclassProc.restype = ct.c_ssize_t
user.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
user.GetWindowLongW.restype = wt.DWORD
user.SetWindowLongW.argtypes = [wt.HWND, ct.c_int, wt.DWORD]
user.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT]
user.IsZoomed.argtypes = [wt.HWND]
user.IsIconic.argtypes = [wt.HWND]
user.ShowWindowAsync.argtypes = [wt.HWND, ct.c_int]
user.MonitorFromRect.argtypes = [ct.POINTER(wt.RECT), wt.DWORD]
user.MonitorFromRect.restype = wt.HANDLE
user.GetMonitorInfoW.argtypes = [wt.HANDLE, ct.POINTER(MonitorInfo)]
user.GetWindowRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
user.GetWindowPlacement.argtypes = [wt.HWND, ct.POINTER(WindowPlacement)]
user.GetWindowPlacement.restype = wt.BOOL
user.GetCursorPos.argtypes = [ct.POINTER(wt.POINT)]
user.GetAsyncKeyState.argtypes = [ct.c_int]
user.GetAsyncKeyState.restype = ct.c_short
user.ReleaseCapture.argtypes = []
user.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user.PostMessageW.restype = wt.BOOL


@SubclassProc
def _frame(hwnd, message, wparam, lparam, subclass_id, data):
    if message == WM_STYLECHANGING and ct.c_int(wparam).value == GWL_STYLE:
        # WinForms recreates the frameless style on show and DPI changes.
        styles = (wt.DWORD * 2).from_address(lparam)
        styles[1] = (styles[1] & ~WS_POPUP) | WS_OVERLAPPEDWINDOW
        return 0
    if message == WM_NCCALCSIZE and lparam:
        # Both forms of WM_NCCALCSIZE start with the proposed window RECT.
        # Give WebView2 the whole window, excluding the offscreen resize
        # margins of a maximized window and the taskbar on this monitor.
        if user.IsZoomed(hwnd):
            rect = wt.RECT.from_address(lparam)
            monitor = user.MonitorFromRect(ct.byref(rect), 2)
            info = MonitorInfo(ct.sizeof(MonitorInfo))
            if user.GetMonitorInfoW(monitor, ct.byref(info)):
                ct.memmove(lparam, ct.byref(info.work), ct.sizeof(wt.RECT))
        return 0
    if message == WM_NCHITTEST and not user.IsZoomed(hwnd):
        x = ct.c_short(lparam & 0xFFFF).value
        y = ct.c_short((lparam >> 16) & 0xFFFF).value
        rect = wt.RECT()
        if user.GetWindowRect(hwnd, ct.byref(rect)):
            left = x < rect.left + RESIZE_BORDER
            right = x >= rect.right - RESIZE_BORDER
            top = y < rect.top + RESIZE_BORDER
            bottom = y >= rect.bottom - RESIZE_BORDER
            if top and left:
                return HTTOPLEFT
            if top and right:
                return HTTOPRIGHT
            if bottom and left:
                return HTBOTTOMLEFT
            if bottom and right:
                return HTBOTTOMRIGHT
            if left:
                return HTLEFT
            if right:
                return HTRIGHT
            if top:
                return HTTOP
            if bottom:
                return HTBOTTOM
    if message == WM_NCDESTROY:
        controls.RemoveWindowSubclass(hwnd, _frame, subclass_id)
    return controls.DefSubclassProc(hwnd, message, wparam, lparam)


def is_maximized(window):
    return bool(user.IsZoomed(window.native.Handle.ToInt64()))


def clamp_window_rect(bounds, work_rect, min_size=(900, 600), intersects=True):
    """Clamp saved (x, y, width, height) so it fits inside a visible monitor work area."""
    wl, wt_, wr, wb = work_rect
    work_w = max(1, wr - wl)
    work_h = max(1, wb - wt_)
    min_w = min(max(1, int(min_size[0])), work_w)
    min_h = min(max(1, int(min_size[1])), work_h)
    width = min(max(int(bounds["width"]), min_w), work_w)
    height = min(max(int(bounds["height"]), min_h), work_h)
    x = int(bounds["x"])
    y = int(bounds["y"])
    if not intersects:
        x = wl + (work_w - width) // 2
        y = wt_ + (work_h - height) // 2
    else:
        x = min(max(x, wl), wr - width)
        y = min(max(y, wt_), wb - height)
    return x, y, width, height


def get_window_bounds(window):
    """Return physical normal bounds plus maximized state from Win32 WINDOWPLACEMENT."""
    try:
        hwnd = window.native.Handle.ToInt64()
        if not hwnd:
            return None
        maximized = bool(user.IsZoomed(hwnd))
        placement = WindowPlacement()
        placement.length = ct.sizeof(WindowPlacement)
        if user.GetWindowPlacement(hwnd, ct.byref(placement)):
            rect = placement.rcNormalPosition
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width > 0 and height > 0:
                return {
                    "x": int(rect.left),
                    "y": int(rect.top),
                    "width": int(width),
                    "height": int(height),
                    "maximized": maximized,
                }
        rect = wt.RECT()
        if user.GetWindowRect(hwnd, ct.byref(rect)):
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width > 0 and height > 0:
                return {
                    "x": int(rect.left),
                    "y": int(rect.top),
                    "width": int(width),
                    "height": int(height),
                    "maximized": maximized,
                }
    except Exception as exc:
        core.log_error("чтение положения окна", exc)
    return None


def apply_window_bounds(window, bounds):
    """Apply saved normal bounds to the HWND before it is shown."""
    if not isinstance(bounds, dict):
        return False
    try:
        hwnd = window.native.Handle.ToInt64()
        if not hwnd:
            return False
        rect = wt.RECT(
            int(bounds["x"]),
            int(bounds["y"]),
            int(bounds["x"]) + int(bounds["width"]),
            int(bounds["y"]) + int(bounds["height"]),
        )
        # MONITOR_DEFAULTTONULL (0) tells us if the saved position is completely off-screen.
        monitor = user.MonitorFromRect(ct.byref(rect), 0)
        intersects = bool(monitor)
        if not monitor:
            monitor = user.MonitorFromRect(ct.byref(rect), 2)  # MONITOR_DEFAULTTONEAREST
        info = MonitorInfo(ct.sizeof(MonitorInfo))
        if not monitor or not user.GetMonitorInfoW(monitor, ct.byref(info)):
            return False
        scale = float(getattr(window.native, "_scale", 1.0) or 1.0)
        min_w, min_h = getattr(window, "min_size", (900, 600)) or (900, 600)
        scaled_min = (max(1, round(min_w * scale)), max(1, round(min_h * scale)))
        work = info.work
        x, y, w, h = clamp_window_rect(
            bounds,
            (work.left, work.top, work.right, work.bottom),
            min_size=scaled_min,
            intersects=intersects,
        )
        return bool(user.SetWindowPos(hwnd, None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE))
    except Exception as exc:
        core.log_error("восстановление положения окна", exc)
        return False


def restore_if_minimized(window):
    hwnd = window.native.Handle.ToInt64()
    if user.IsIconic(hwnd):
        user.ShowWindowAsync(hwnd, 9)  # SW_RESTORE also restores maximized windows.


def begin_resize(window, edge):
    """Resize the frameless window from any edge or corner while the button is held."""
    edge = str(edge or "").strip().lower()
    if not edge or any(ch not in "nsew" for ch in edge):
        return False
    hwnd = window.native.Handle.ToInt64()
    if user.IsZoomed(hwnd) or user.IsIconic(hwnd):
        return False
    rect = wt.RECT()
    if not user.GetWindowRect(hwnd, ct.byref(rect)):
        return False
    point = wt.POINT()
    if not user.GetCursorPos(ct.byref(point)):
        return False
    scale = window.native._scale
    minimum = tuple(max(1, round(v * scale)) for v in window.min_size)
    threading.Thread(
        target=_track_resize,
        args=(hwnd, edge, rect, (point.x, point.y), minimum),
        daemon=True,
    ).start()
    return True


def _track_resize(hwnd, edge, start, origin, minimum):
    """Follow the cursor until the left button is released; Escape cancels."""
    point = wt.POINT()
    offsets = {
        "w": start.left - origin[0],
        "e": start.right - origin[0],
        "n": start.top - origin[1],
        "s": start.bottom - origin[1],
    }
    current = (start.left, start.top, start.right, start.bottom)
    while user.GetAsyncKeyState(VK_LBUTTON) & 0x8000:
        if user.GetAsyncKeyState(VK_ESCAPE) & 0x8000:
            user.SetWindowPos(
                hwnd, None, start.left, start.top,
                start.right - start.left, start.bottom - start.top,
                SWP_NOZORDER | SWP_NOACTIVATE,
            )
            return
        if not user.GetCursorPos(ct.byref(point)):
            return
        left, top, right, bottom = start.left, start.top, start.right, start.bottom
        if "w" in edge:
            left = min(right - minimum[0], point.x + offsets["w"])
        if "e" in edge:
            right = max(left + minimum[0], point.x + offsets["e"])
        if "n" in edge:
            top = min(bottom - minimum[1], point.y + offsets["n"])
        if "s" in edge:
            bottom = max(top + minimum[1], point.y + offsets["s"])
        target = (left, top, right, bottom)
        if target != current:
            current = target
            user.SetWindowPos(
                hwnd, None, left, top, right - left, bottom - top,
                SWP_NOZORDER | SWP_NOACTIVATE,
            )
        time.sleep(RESIZE_POLL)


def _enable_drag(sender, args):
    if args.IsSuccess:
        try:
            sender.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
        except Exception as exc:
            # Older WebView2 runtimes still have pywebview's JS drag regions.
            core.log_error("перетаскивание WebView2", exc)


def install(window, api):
    def before_show():
        # This event runs synchronously on the owning WinForms thread.
        form = window.native
        form.webview.CoreWebView2InitializationCompleted += _enable_drag
        hwnd = form.Handle.ToInt64()
        if not controls.SetWindowSubclass(hwnd, _frame, 1, 0):
            raise ct.WinError(ct.get_last_error())
        style = user.GetWindowLongW(hwnd, GWL_STYLE)
        user.SetWindowLongW(hwnd, GWL_STYLE, (style & ~WS_POPUP) | WS_OVERLAPPEDWINDOW)
        if not user.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FRAMECHANGED | SWP_KEEP_BOUNDS):
            raise ct.WinError(ct.get_last_error())
        saved = api._get_saved_window_bounds()
        if saved:
            apply_window_bounds(window, saved)

    def on_shown():
        saved = api._get_saved_window_bounds()
        if saved and saved.get("maximized"):
            try:
                window.maximize()
            except Exception:
                pass
        api._capture_window_bounds()

    window.events.before_show += before_show
    window.events.shown += on_shown
    window.events.moved += api._capture_window_bounds
    window.events.resized += api._capture_window_bounds
    window.events.maximized += api._sync_window_state
    window.events.restored += api._sync_window_state
    window.events.loaded += api._sync_window_state
