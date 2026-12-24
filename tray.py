# -*- coding: utf-8 -*-
"""系统托盘图标与气泡即时告警（纯 ctypes，无第三方依赖）。"""
from __future__ import annotations

import ctypes
import os
import struct
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

WM_USER = 0x0400
WM_TRAYICON = WM_USER + 1
WM_DESTROY = 0x0002
WM_RBUTTONUP = 0x0205
WM_LBUTTONDBLCLK = 0x0203
WM_LBUTTONUP = 0x0202
WM_COMMAND = 0x0111
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NIIF_WARNING = 0x00000002
NIIF_ERROR = 0x00000003
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
SW_HIDE = 0
MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_LEFTALIGN = 0x0000
TPM_RETURNCMD = 0x0100
CS_HREDRAW = 0x0002
CS_VREDRAW = 0x0001
IDI_APPLICATION = 32512

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HCURSOR),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
]
user32.DefWindowProcW.restype = LRESULT
user32.LoadImageW.argtypes = [
    wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
user32.LoadImageW.restype = wintypes.HANDLE
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wintypes.HICON
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.TrackPopupMenuEx.argtypes = [
    wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, ctypes.c_void_p,
]
user32.TrackPopupMenuEx.restype = wintypes.BOOL
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


def make_ico(path: str):
    """生成一个 32x32 蓝底盾牌样式的 ICO 图标。"""
    size = 32
    pixels = bytearray(size * size * 4)  # BGRA, 自下而上
    for y in range(size):
        for x in range(size):
            # 圆角矩形背景
            cx, cy = abs(x - 15.5), abs(y - 15.5)
            inside = (cx <= 12.5 and cy <= 15.5) or (cy <= 12.5 and cx <= 15.5)
            r, g, b, a = 0, 0, 0, 0
            if inside:
                r, g, b, a = 32, 108, 210, 255
                # 盾牌轮廓（白色描边 + 浅蓝填充）
                sy = y - 5
                half = 10.0 * (1.0 - max(0, sy - 10) / 13.0)
                if 0 <= sy <= 23 and abs(x - 15.5) <= half:
                    edge = abs(x - 15.5) >= half - 1.8 or sy >= 21 or sy <= 1
                    if edge:
                        r, g, b = 245, 250, 255
                    else:
                        r, g, b = 88, 165, 245
                # 中心小圆点（监控指示灯）
                if (x - 15.5) ** 2 + (y - 13.5) ** 2 <= 9:
                    r, g, b = 255, 255, 255
            row = size - 1 - y
            idx = (row * size + x) * 4
            pixels[idx:idx + 4] = bytes((b, g, r, a))
    and_mask = bytes(size * 4)  # 全部不透明
    bmp_header = struct.pack(
        "<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(pixels) + len(and_mask), 0, 0, 0, 0
    )
    image = bmp_header + bytes(pixels) + and_mask
    ico = struct.pack("<HHH", 0, 1, 1)
    ico += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(image), 22)
    ico += image
    with open(path, "wb") as f:
        f.write(ico)


class TrayIcon:
    """常驻系统托盘，支持气泡告警与右键菜单。"""

    CLASS_NAME = "FileGuardTrayWndClass"

    def __init__(self, on_show, on_toggle, on_quit, icon_path=None):
        self.on_show = on_show
        self.on_toggle = on_toggle
        self.on_quit = on_quit
        self.icon_path = icon_path
        self.hwnd = None
        self.hicon = None
        self.lock = threading.RLock()
        self._ready = threading.Event()
        self._stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="TrayIcon")

    def start(self):
        self.thread.start()
        self._ready.wait(timeout=3.0)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAYICON:
            low = lparam & 0xFFFF
            if low == WM_RBUTTONUP:
                self._show_menu()
            elif low in (WM_LBUTTONDBLCLK, WM_LBUTTONUP):
                if self.on_show:
                    self.on_show()
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self):
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        user32.AppendMenuW(menu, MF_STRING, 1, "显示主窗口")
        user32.AppendMenuW(menu, MF_STRING, 2, "暂停 / 继续监控")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, 3, "退出")
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenuEx(
            menu, TPM_LEFTALIGN | TPM_RETURNCMD, pt.x, pt.y, self.hwnd, None
        )
        user32.DestroyMenu(menu)
        if cmd == 1 and self.on_show:
            self.on_show()
        elif cmd == 2 and self.on_toggle:
            self.on_toggle()
        elif cmd == 3 and self.on_quit:
            self.on_quit()

    def _run(self):
        wndproc_ref = WNDPROC(self._wndproc)
        cls = WNDCLASSW()
        cls.style = CS_HREDRAW | CS_VREDRAW
        cls.lpfnWndProc = wndproc_ref
        cls.hInstance = kernel32_hinstance()
        cls.hIcon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        cls.lpszClassName = self.CLASS_NAME
        user32.RegisterClassW(ctypes.byref(cls))
        hwnd = user32.CreateWindowExW(
            0, self.CLASS_NAME, "FileGuardTray", 0, 0, 0, 0, 0, None, None, cls.hInstance, None
        )
        self.hwnd = hwnd
        if self.icon_path and os.path.exists(self.icon_path):
            self.hicon = user32.LoadImageW(
                None, self.icon_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE
            )
        if not self.hicon:
            self.hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        self._add_icon("FileGuard 文件变动监控")
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._stopped.set()

    def _add_icon(self, tip: str):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_ICON | NIF_TIP | NIF_MESSAGE
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self.hicon
        nid.szTip = tip[:127]
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def update_tooltip(self, tip: str):
        with self.lock:
            if not self.hwnd:
                return
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = NIF_TIP
            nid.szTip = tip[:127]
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def notify(self, title: str, message: str, level: str = "warning"):
        """弹出系统托盘气泡通知。"""
        with self.lock:
            if not self.hwnd:
                return
            flags = {"info": NIIF_INFO, "warning": NIIF_WARNING, "error": NIIF_ERROR}
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = NIF_INFO
            nid.szInfoTitle = title[:63]
            nid.szInfo = message[:255]
            nid.dwInfoFlags = flags.get(level, NIIF_WARNING)
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def stop(self):
        with self.lock:
            if self.hwnd:
                nid = NOTIFYICONDATAW()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                nid.hWnd = self.hwnd
                nid.uID = 1
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                user32.PostMessageW(self.hwnd, WM_DESTROY, 0, 0)
        self._stopped.wait(timeout=2.0)
        if self.hicon:
            user32.DestroyIcon(self.hicon)


def kernel32_hinstance():
    return ctypes.windll.kernel32.GetModuleHandleW(None)
