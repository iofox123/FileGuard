# -*- coding: utf-8 -*-
"""Win32 全盘文件增删监控核心。

基于 ReadDirectoryChangesW，对卷根目录执行递归监控，零第三方依赖。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import fnmatch
import os
import struct
import threading
import time

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# Win32 常量
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OVERLAPPED = 0x40000000
FILE_NOTIFY_CHANGE_FILE_NAME = 0x00000001
FILE_NOTIFY_CHANGE_DIR_NAME = 0x00000002
FILE_NOTIFY_CHANGE_ATTRIBUTES = 0x00000004
FILE_NOTIFY_CHANGE_SIZE = 0x00000008
FILE_NOTIFY_CHANGE_LAST_WRITE = 0x00000010
FILE_NOTIFY_CHANGE_SECURITY = 0x00000100
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
WAIT_FAILED = 0xFFFFFFFF
ERROR_OPERATION_ABORTED = 995
ERROR_NOTIFY_ENUM_DIR = 1022
DRIVE_FIXED = 3
DRIVE_REMOVABLE = 2
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
    ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
kernel32.CreateFileW.restype = wintypes.HANDLE

kernel32.CreateEventW.argtypes = [
    ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR,
]
kernel32.CreateEventW.restype = wintypes.HANDLE

kernel32.ReadDirectoryChangesW.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL,
    wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
]
kernel32.ReadDirectoryChangesW.restype = wintypes.BOOL

kernel32.GetOverlappedResult.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
]
kernel32.GetOverlappedResult.restype = wintypes.BOOL

kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
kernel32.CancelIoEx.restype = wintypes.BOOL

kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

kernel32.GetLogicalDrives.argtypes = []
kernel32.GetLogicalDrives.restype = wintypes.DWORD

kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
kernel32.GetDriveTypeW.restype = wintypes.UINT

kernel32.GetVolumeInformationW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD,
]
kernel32.GetVolumeInformationW.restype = wintypes.BOOL

kernel32.GetLongPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
kernel32.GetLongPathNameW.restype = wintypes.DWORD


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]


ACTION_NAMES = {
    1: "created",
    2: "deleted",
    3: "modified",
    4: "renamed_from",
    5: "renamed_to",
}

DEFAULT_EXCLUDES = [
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData\Microsoft",
    "$Recycle.Bin",
    "System Volume Information",
    "AppData\\Local\\Temp",
    "AppData\\Local\\Microsoft\\Windows\\INetCache",
    "AppData\\Local\\Microsoft\\Windows\\Explorer",
    "AppData\\Local\\Packages",
    "AppData\\Roaming\\Microsoft\\Windows\\Recent",
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "*.tmp",
    "~$*",
]


def list_fixed_drives(include_removable: bool = False):
    """返回 [(盘符, 卷标, 类型描述), ...]。"""
    mask = kernel32.GetLogicalDrives()
    results = []
    for i in range(26):
        if not (mask & (1 << i)):
            continue
        letter = chr(ord("A") + i)
        root = f"{letter}:\\"
        dtype = kernel32.GetDriveTypeW(root)
        if dtype == DRIVE_FIXED:
            kind = "本地磁盘"
        elif dtype == DRIVE_REMOVABLE and include_removable:
            kind = "可移动磁盘"
        else:
            continue
        label_buf = ctypes.create_unicode_buffer(256)
        kernel32.GetVolumeInformationW(
            root, label_buf, 256, None, None, None, None, 0
        )
        results.append((f"{letter}:", label_buf.value or "本地磁盘", kind))
    return results


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class ExcludeMatcher:
    r"""路径排除规则匹配器。

    规则形式：
      - 含 `*`/`?`：通配符，匹配完整路径或文件名（不区分大小写）
      - 含 `:`（如 C:\\Windows）：路径前缀
      - 含 `\` 但不带盘符（如 AppData\Local\Temp）：匹配任意位置的连续目录段
      - 其他（如 $Recycle.Bin、pagefile.sys）：匹配任意同名目录段或文件名
    """

    def __init__(self, patterns):
        self.rules = []
        for raw in patterns or []:
            p = str(raw).strip().lower().replace("/", "\\")
            if not p or p.startswith("#"):
                continue
            if "*" in p or "?" in p:
                self.rules.append(("glob", p.rstrip("\\")))
            elif ":" in p:
                self.rules.append(("prefix", p.rstrip("\\") + "\\"))
            elif "\\" in p:
                # 多段相对目录，如 AppData\Local\Temp：匹配路径中任意连续目录段
                self.rules.append(("subpath", p.strip("\\")))
            else:
                self.rules.append(("segment", p.rstrip("\\")))

    def is_excluded(self, path: str) -> bool:
        low = path.lower().replace("/", "\\")
        base = low.rsplit("\\", 1)[-1]
        segments = low.split("\\")
        wrapped = "\\" + low + "\\"
        for kind, pat in self.rules:
            if kind == "glob":
                if fnmatch.fnmatchcase(low, pat) or fnmatch.fnmatchcase(base, pat):
                    return True
            elif kind == "prefix":
                if low.startswith(pat):
                    return True
            elif kind == "subpath":
                if ("\\" + pat + "\\") in wrapped:
                    return True
            elif kind == "segment":
                if pat in segments or pat == base:
                    return True
        return False


def to_long_path(path: str) -> str:
    """把 Windows 8.3 短路径还原为长路径；文件已删除时回退转换其存在的祖先目录。"""
    buf = ctypes.create_unicode_buffer(32768)
    n = kernel32.GetLongPathNameW(path, buf, 32768)
    if n and n < 32768:
        return buf.value
    tail = []
    cur = path
    while True:
        if os.path.exists(cur):
            n = kernel32.GetLongPathNameW(cur, buf, 32768)
            prefix = buf.value if (n and n < 32768) else cur
            return prefix + ("\\" + "\\".join(reversed(tail)) if tail else "")
        parent, name = os.path.split(cur.rstrip("\\"))
        if not parent or parent == cur:
            return path
        tail.append(name)
        cur = parent


def _parse_buffer(raw: bytes, root: str):
    """解析 FILE_NOTIFY_INFORMATION 链表，返回原始 (action, path) 列表。"""
    entries = []
    offset = 0
    total = len(raw)
    base = root.rstrip("\\") + "\\"
    while offset + 12 <= total:
        next_offset, action, name_len = struct.unpack_from("<III", raw, offset)
        start = offset + 12
        if name_len > total - start:
            break
        name = raw[start:start + name_len].decode("utf-16-le", errors="replace")
        if name:
            entries.append((action, base + name))
        if next_offset == 0 or next_offset + offset >= total:
            break
        offset += next_offset
    return entries


def _pair_renames(raw_entries):
    """把 RENAMED_OLD_NAME / RENAMED_NEW_NAME 配对为一条 renamed 事件。"""
    events = []
    i = 0
    n = len(raw_entries)
    while i < n:
        action, path = raw_entries[i]
        if action == 4:  # RENAMED_OLD_NAME
            if i + 1 < n and raw_entries[i + 1][0] == 5:
                events.append(("renamed", path, raw_entries[i + 1][1]))
                i += 2
                continue
            events.append(("deleted", path, ""))
        elif action == 5:
            events.append(("created", path, ""))
        else:
            kind = ACTION_NAMES.get(action)
            if kind in ("created", "deleted", "modified"):
                events.append((kind, path, ""))
        i += 1
    return events


class DriveWatcher(threading.Thread):
    """单个卷的监控线程。"""

    def __init__(self, drive: str, matcher: ExcludeMatcher, on_event, on_status,
                 buffer_size: int = 262144, watch_modify: bool = False,
                 stop_event: threading.Event = None):
        super().__init__(daemon=True, name=f"Watch-{drive}")
        self.drive = drive
        self.root = drive.rstrip("\\") + "\\"
        self.matcher = matcher
        self.on_event = on_event
        self.on_status = on_status
        self.buffer_size = max(16384, min(1048576, int(buffer_size)))
        self.watch_modify = watch_modify
        self.stop_event = stop_event or threading.Event()
        self._handle = None

    def _notify_status(self, state: str, message: str):
        if self.on_status:
            try:
                self.on_status(self.drive, state, message)
            except Exception:
                pass

    def run(self):
        flags = FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_DIR_NAME
        if self.watch_modify:
            flags |= FILE_NOTIFY_CHANGE_SIZE | FILE_NOTIFY_CHANGE_LAST_WRITE

        h_dir = kernel32.CreateFileW(
            self.root, GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None, OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED,
            None,
        )
        if h_dir is None or h_dir == INVALID_HANDLE_VALUE or h_dir == 0xFFFFFFFF:
            err = ctypes.get_last_error()
            self._notify_status("error", f"无法打开卷句柄 (Win32 错误 {err})，请以管理员身份运行")
            return
        self._handle = h_dir
        self._notify_status("running", "监控中")

        try:
            while not self.stop_event.is_set():
                ov = OVERLAPPED()
                ov.hEvent = kernel32.CreateEventW(None, True, False, None)
                if not ov.hEvent:
                    time.sleep(0.5)
                    continue
                buf = ctypes.create_string_buffer(self.buffer_size)
                ok = kernel32.ReadDirectoryChangesW(
                    h_dir, buf, self.buffer_size, True, flags,
                    None, ctypes.byref(ov), None,
                )
                if not ok:
                    err = ctypes.get_last_error()
                    kernel32.CloseHandle(ov.hEvent)
                    if err == ERROR_OPERATION_ABORTED:
                        continue
                    self._notify_status("error", f"ReadDirectoryChangesW 失败 (错误 {err})")
                    time.sleep(1.0)
                    continue

                wait_res = kernel32.WaitForSingleObject(ov.hEvent, 250)
                if wait_res == WAIT_TIMEOUT:
                    kernel32.CancelIoEx(h_dir, ctypes.byref(ov))
                    kernel32.CloseHandle(ov.hEvent)
                    continue
                if wait_res != WAIT_OBJECT_0:
                    kernel32.CancelIoEx(h_dir, ctypes.byref(ov))
                    kernel32.CloseHandle(ov.hEvent)
                    time.sleep(0.5)
                    continue

                returned = wintypes.DWORD()
                got = kernel32.GetOverlappedResult(
                    h_dir, ctypes.byref(ov), ctypes.byref(returned), False
                )
                err = ctypes.get_last_error()
                kernel32.CloseHandle(ov.hEvent)
                if self.stop_event.is_set():
                    break
                if not got:
                    if err == ERROR_OPERATION_ABORTED:
                        continue
                    if err == ERROR_NOTIFY_ENUM_DIR:
                        self._notify_status("overflow", "事件缓冲溢出，部分变动可能丢失，可增大缓冲区或缩小排除范围")
                        continue
                    self._notify_status("error", f"读取变动失败 (错误 {err})")
                    time.sleep(0.3)
                    continue
                if returned.value == 0:
                    self._notify_status("overflow", "事件缓冲溢出，部分变动可能丢失")
                    continue

                raw = buf.raw[:returned.value]
                for kind, path, new_path in _pair_renames(_parse_buffer(raw, self.root)):
                    path = to_long_path(path)
                    if new_path:
                        new_path = to_long_path(new_path)
                    if self.matcher.is_excluded(path) or (new_path and self.matcher.is_excluded(new_path)):
                        continue
                    try:
                        self.on_event(kind, path, new_path, self.drive)
                    except Exception:
                        pass
        finally:
            self._notify_status("stopped", "已停止")
            if self._handle:
                kernel32.CloseHandle(self._handle)
                self._handle = None

    def stop(self, timeout: float = 3.0):
        self.stop_event.set()
        if self._handle:
            kernel32.CancelIoEx(self._handle, None)
        self.join(timeout=timeout)


class MonitorEngine:
    """管理多个卷的监控线程。"""

    def __init__(self, drives, excludes, on_event, on_status,
                 buffer_size=262144, watch_modify=False):
        self.drives = list(drives)
        self.matcher = ExcludeMatcher(excludes)
        self.on_event = on_event
        self.on_status = on_status
        self.buffer_size = buffer_size
        self.watch_modify = watch_modify
        self.stop_event = threading.Event()
        self.workers = []
        self.running = False

    def start(self):
        if self.running:
            return
        self.stop_event.clear()
        self.workers = [
            DriveWatcher(
                drive, self.matcher, self.on_event, self.on_status,
                self.buffer_size, self.watch_modify, self.stop_event,
            )
            for drive in self.drives
        ]
        self.running = True
        for w in self.workers:
            w.start()

    def stop(self):
        if not self.running:
            return
        self.running = False
        self.stop_event.set()
        for w in self.workers:
            if w._handle:
                kernel32.CancelIoEx(w._handle, None)
        for w in self.workers:
            w.join(timeout=2.0)
        self.workers = []
