# -*- coding: utf-8 -*-
"""基于 ETW Kernel-File 的进程溯源模块。

ReadDirectoryChangesW 不提供操作进程信息，本模块实时消费
Microsoft-Windows-Kernel-File 的文件名事件（携带发起进程 PID），
在回调当场解析进程名并缓存「路径 -> 进程」映射，供主监控事件关联。
需要管理员权限（或 Performance Log Users 组）。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from collections import deque
from ctypes import wintypes

from watch_core import to_long_path

advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
WNODE_FLAG_TRACED_GUID = 0x00020000
EVENT_TRACE_REAL_TIME_MODE = 0x00000100
EVENT_CONTROL_CODE_ENABLE_PROVIDER = 1
TRACE_LEVEL_INFORMATION = 4
# Microsoft-Windows-Kernel-File: Kernel_File_Keyword_Filename (仅文件名创建/删除事件)
KERNEL_FILE_KEYWORD_FILENAME = 0x10
PROCESS_TRACE_MODE_REAL_TIME = 0x00000100
PROCESS_TRACE_MODE_EVENT_RECORD = 0x10000000
INVALID_PROCESSTRACE_HANDLE = 0xFFFFFFFFFFFFFFFF


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


KERNEL_FILE_GUID = GUID(
    0xEDD08927, 0x9CC4, 0x4E65,
    (ctypes.c_ubyte * 8)(0xB9, 0x70, 0xC2, 0x56, 0x0F, 0xB5, 0xC2, 0x89),
)


class WNODE_HEADER(ctypes.Structure):
    _fields_ = [("BufferSize", wintypes.ULONG), ("Version", wintypes.ULONG),
                ("ProviderId", wintypes.ULONG), ("TimeStamp", ctypes.c_int64),
                ("Guid", GUID), ("ClientContext", wintypes.ULONG),
                ("Flags", wintypes.ULONG)]


class EVENT_TRACE_PROPERTIES(ctypes.Structure):
    _fields_ = [("Wnode", WNODE_HEADER), ("BufferSize", wintypes.ULONG),
                ("MinimumBuffers", wintypes.ULONG), ("MaximumBuffers", wintypes.ULONG),
                ("MaximumFileSize", wintypes.ULONG), ("LogFileMode", wintypes.ULONG),
                ("FlushTimer", wintypes.ULONG), ("EnableFlags", wintypes.ULONG),
                ("AgeLimit", wintypes.LONG), ("NumberOfBuffers", wintypes.ULONG),
                ("FreeBuffers", wintypes.ULONG), ("EventsLost", wintypes.ULONG),
                ("BuffersWritten", wintypes.ULONG), ("LogBuffersLost", wintypes.ULONG),
                ("RealTimeBuffersLost", wintypes.ULONG), ("LoggerThreadId", wintypes.HANDLE),
                ("LogFileNameOffset", wintypes.ULONG), ("LoggerNameOffset", wintypes.ULONG)]


class EVENT_TRACE_HEADER(ctypes.Structure):
    _fields_ = [("Size", wintypes.USHORT), ("FieldTypeFlags", wintypes.USHORT),
                ("Version", wintypes.ULONG), ("ThreadId", wintypes.ULONG),
                ("ProcessId", wintypes.ULONG), ("TimeStamp", ctypes.c_int64),
                ("Guid", GUID), ("ProcessorTime", ctypes.c_uint64)]


class EVENT_TRACE(ctypes.Structure):
    _fields_ = [("Header", EVENT_TRACE_HEADER), ("InstanceId", wintypes.ULONG),
                ("ParentInstanceId", wintypes.ULONG), ("ParentGuid", GUID),
                ("MofData", ctypes.c_void_p), ("MofLength", wintypes.ULONG),
                ("ClientContext", wintypes.ULONG)]


class SYSTEMTIME(ctypes.Structure):
    _fields_ = [("wYear", wintypes.WORD), ("wMonth", wintypes.WORD),
                ("wDayOfWeek", wintypes.WORD), ("wDay", wintypes.WORD),
                ("wHour", wintypes.WORD), ("wMinute", wintypes.WORD),
                ("wSecond", wintypes.WORD), ("wMilliseconds", wintypes.WORD)]


class TIME_ZONE_INFORMATION(ctypes.Structure):
    _fields_ = [("Bias", wintypes.LONG), ("StandardName", wintypes.WCHAR * 32),
                ("StandardDate", SYSTEMTIME), ("StandardBias", wintypes.LONG),
                ("DaylightName", wintypes.WCHAR * 32), ("DaylightDate", SYSTEMTIME),
                ("DaylightBias", wintypes.LONG)]


class TRACE_LOGFILE_HEADER(ctypes.Structure):
    _fields_ = [("BufferSize", wintypes.ULONG), ("Version", wintypes.ULONG),
                ("ProviderVersion", wintypes.ULONG), ("NumberOfProcessors", wintypes.ULONG),
                ("EndTime", ctypes.c_int64), ("TimerResolution", wintypes.ULONG),
                ("MaximumFileSize", wintypes.ULONG), ("LogFileMode", wintypes.ULONG),
                ("BuffersWritten", wintypes.ULONG), ("LogInstanceGuid", GUID),
                ("LoggerName", wintypes.LPWSTR), ("LogFileName", wintypes.LPWSTR),
                ("TimeZone", TIME_ZONE_INFORMATION), ("BootTime", ctypes.c_int64),
                ("PerfFreq", ctypes.c_int64), ("StartTime", ctypes.c_int64),
                ("ReservedFlags", wintypes.ULONG), ("BuffersLost", wintypes.ULONG)]


class EVENT_DESCRIPTOR(ctypes.Structure):
    _fields_ = [("Id", wintypes.USHORT), ("Version", ctypes.c_ubyte),
                ("Channel", ctypes.c_ubyte), ("Level", ctypes.c_ubyte),
                ("Opcode", ctypes.c_ubyte), ("Task", wintypes.USHORT),
                ("Keyword", ctypes.c_uint64)]


class EVENT_HEADER(ctypes.Structure):
    _fields_ = [("Size", wintypes.USHORT), ("HeaderType", wintypes.USHORT),
                ("Flags", wintypes.USHORT), ("EventProperty", wintypes.USHORT),
                ("ThreadId", wintypes.ULONG), ("ProcessId", wintypes.ULONG),
                ("TimeStamp", ctypes.c_int64), ("ProviderId", GUID),
                ("EventDescriptor", EVENT_DESCRIPTOR), ("ProcessorTime", ctypes.c_uint64),
                ("ActivityId", GUID)]


class ETW_BUFFER_CONTEXT(ctypes.Structure):
    _fields_ = [("ProcessorNumber", ctypes.c_ubyte), ("Alignment", ctypes.c_ubyte),
                ("LoggerId", wintypes.USHORT)]


class EVENT_RECORD(ctypes.Structure):
    _fields_ = [("EventHeader", EVENT_HEADER), ("BufferContext", ETW_BUFFER_CONTEXT),
                ("ExtendedDataCount", wintypes.USHORT), ("UserDataLength", wintypes.USHORT),
                ("ExtendedData", ctypes.c_void_p), ("UserData", ctypes.c_void_p),
                ("UserContext", ctypes.c_void_p)]


EVENT_RECORD_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.POINTER(EVENT_RECORD))


class EVENT_TRACE_LOGFILEW(ctypes.Structure):
    _fields_ = [("LogFileName", wintypes.LPWSTR), ("LoggerName", wintypes.LPWSTR),
                ("CurrentTime", ctypes.c_int64), ("BuffersRead", wintypes.ULONG),
                ("ProcessTraceMode", wintypes.ULONG), ("CurrentEvent", EVENT_TRACE),
                ("LogfileHeader", TRACE_LOGFILE_HEADER),
                ("BufferCallback", ctypes.c_void_p),
                ("BufferSize", wintypes.ULONG), ("Filled", wintypes.ULONG),
                ("EventsLost", wintypes.ULONG),
                ("EventRecordCallback", EVENT_RECORD_CALLBACK),
                ("IsKernelTrace", wintypes.ULONG), ("Context", ctypes.c_void_p)]


advapi32.StartTraceW.argtypes = [ctypes.POINTER(ctypes.c_uint64), wintypes.LPCWSTR, ctypes.c_void_p]
advapi32.StartTraceW.restype = wintypes.ULONG
advapi32.EnableTraceEx2.argtypes = [
    ctypes.c_uint64, ctypes.POINTER(GUID), wintypes.ULONG, wintypes.ULONG,
    ctypes.c_uint64, ctypes.c_uint64, wintypes.ULONG, ctypes.c_void_p,
]
advapi32.EnableTraceEx2.restype = wintypes.ULONG
advapi32.OpenTraceW.argtypes = [ctypes.POINTER(EVENT_TRACE_LOGFILEW)]
advapi32.OpenTraceW.restype = ctypes.c_uint64
advapi32.ProcessTrace.argtypes = [
    ctypes.POINTER(ctypes.c_uint64), wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p,
]
advapi32.ProcessTrace.restype = wintypes.ULONG
advapi32.CloseTrace.argtypes = [ctypes.c_uint64]
advapi32.CloseTrace.restype = wintypes.ULONG
advapi32.StopTraceW.argtypes = [ctypes.c_uint64, wintypes.LPCWSTR, ctypes.c_void_p]
advapi32.StopTraceW.restype = wintypes.ULONG

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.QueryDosDeviceW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
kernel32.QueryDosDeviceW.restype = wintypes.DWORD


def query_process_name(pid: int):
    """按 PID 查询可执行文件路径，返回 (进程名, 完整路径)。"""
    if not pid or pid == 4:
        return ("System", "System") if pid == 4 else ("", "")
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ("", "")
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(32768)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            full = buf.value
            return (os.path.basename(full), full)
    finally:
        kernel32.CloseHandle(h)
    return ("", "")


def build_device_map():
    """构建 NT 设备路径 -> 盘符映射，如 \\Device\\HarddiskVolume3 -> C:。"""
    mapping = {}
    buf = ctypes.create_unicode_buffer(1024)
    for i in range(26):
        drive = f"{chr(ord('A') + i)}:"
        n = kernel32.QueryDosDeviceW(drive, buf, 1024)
        if n and n < 1024:
            mapping[buf.value.lower()] = drive
    return mapping


class EtwProcessTracker:
    """ETW 进程溯源：维护短时间窗口内的「文件路径 -> 操作进程」索引。"""

    MAX_INDEX = 20000
    MAX_PROC_CACHE = 8192
    INDEX_TTL = 12.0
    MATCH_TOLERANCE = 3.0

    def __init__(self, on_status=None):
        self.on_status = on_status
        self.available = False
        self.error = ""
        self.devices = build_device_map()
        self.proc_cache = {}
        self.path_index = deque()
        self.index_lock = threading.RLock()
        self.session_handle = ctypes.c_uint64()
        self.trace_handle = None
        self.prop_buf = None
        self.session_name = f"FileGuardProc_{os.getpid()}"
        self._cb_ref = None
        self._thread = None
        self._stopped = threading.Event()

    def _status(self, state: str, message: str):
        if self.on_status:
            try:
                self.on_status(state, message)
            except Exception:
                pass

    def _dev_path_to_win(self, raw: str) -> str:
        low = raw.lower().replace("/", "\\")
        if low.startswith("\\??\\"):
            low = low[4:]
        for dev, drive in self.devices.items():
            if low.startswith(dev + "\\"):
                return drive + low[len(dev):]
            if low == dev:
                return drive + "\\"
        return raw

    def _on_event(self, rec_ptr):
        try:
            rec = rec_ptr.contents
            eid = rec.EventHeader.EventDescriptor.Id
            pid = rec.EventHeader.ProcessId
            length = rec.UserDataLength
            if eid not in (10, 11) or not length or not rec.UserData:
                return
            data = ctypes.string_at(rec.UserData, length)
            if len(data) < 10:
                return
            # FileIo_Name 负载: 8 字节文件对象信息 + WCHAR Name[]
            name = data[8:].decode("utf-16-le", errors="ignore").split("\0", 1)[0]
            if not name or "RtBackup\\EtwRTFileGuard" in name:
                return
            path = self._dev_path_to_win(name)
            path = to_long_path(path)
            # 必须在回调当场解析进程，短命进程随后可能已退出
            proc = self.proc_cache.get(pid)
            if proc is None:
                proc = query_process_name(pid)
                if len(self.proc_cache) >= self.MAX_PROC_CACHE:
                    for k in list(self.proc_cache)[:self.MAX_PROC_CACHE // 2]:
                        self.proc_cache.pop(k, None)
                self.proc_cache[pid] = proc
            ft = rec.EventHeader.TimeStamp
            etw_ts = (ft / 1e7 - 11644473600.0) if ft > 0 else time.time()
            now = time.time()
            with self.index_lock:
                self.path_index.append((etw_ts, path.lower(), pid, proc[0], proc[1]))
                while self.path_index and now - self.path_index[0][0] > self.INDEX_TTL:
                    self.path_index.popleft()
                while len(self.path_index) > self.MAX_INDEX:
                    self.path_index.popleft()
        except Exception:
            pass

    def start(self):
        if self.available:
            return True
        try:
            buf_size = 1024
            self.prop_buf = ctypes.create_string_buffer(buf_size)
            prop = ctypes.cast(self.prop_buf, ctypes.POINTER(EVENT_TRACE_PROPERTIES)).contents
            prop.Wnode.BufferSize = buf_size
            prop.Wnode.Flags = WNODE_FLAG_TRACED_GUID
            prop.BufferSize = 64
            prop.MinimumBuffers = 8
            prop.MaximumBuffers = 32
            prop.FlushTimer = 1
            prop.LogFileMode = EVENT_TRACE_REAL_TIME_MODE
            prop.LoggerNameOffset = ctypes.sizeof(EVENT_TRACE_PROPERTIES)
            name_bytes = (self.session_name + "\0").encode("utf-16-le")
            ctypes.memmove(
                ctypes.addressof(self.prop_buf) + prop.LoggerNameOffset,
                name_bytes, len(name_bytes),
            )
            err = advapi32.StartTraceW(
                ctypes.byref(self.session_handle), self.session_name, ctypes.byref(prop)
            )
            if err not in (0, 53):  # 0=NO_ERROR, 53=ERROR_ALREADY_EXISTS
                self.error = f"StartTraceW 失败 (Win32 {err})"
                self._status("error", "进程溯源不可用：" + self.error)
                return False
            err = advapi32.EnableTraceEx2(
                self.session_handle.value, ctypes.byref(KERNEL_FILE_GUID),
                EVENT_CONTROL_CODE_ENABLE_PROVIDER, TRACE_LEVEL_INFORMATION,
                KERNEL_FILE_KEYWORD_FILENAME, 0, 0, None,
            )
            if err != 0:
                self.error = f"EnableTraceEx2 失败 (Win32 {err})"
                self._status("error", "进程溯源不可用：" + self.error)
                advapi32.StopTraceW(self.session_handle.value, self.session_name, self.prop_buf)
                return False

            self._cb_ref = EVENT_RECORD_CALLBACK(self._on_event)
            lf = EVENT_TRACE_LOGFILEW()
            lf.LoggerName = self.session_name
            lf.ProcessTraceMode = PROCESS_TRACE_MODE_REAL_TIME | PROCESS_TRACE_MODE_EVENT_RECORD
            lf.EventRecordCallback = self._cb_ref
            th = advapi32.OpenTraceW(ctypes.byref(lf))
            if th == INVALID_PROCESSTRACE_HANDLE:
                self.error = f"OpenTraceW 失败 (Win32 {ctypes.get_last_error()})"
                self._status("error", "进程溯源不可用：" + self.error)
                advapi32.StopTraceW(self.session_handle.value, self.session_name, self.prop_buf)
                return False
            self.trace_handle = th
            self.available = True
            self._stopped.clear()
            self._thread = threading.Thread(target=self._consume, daemon=True, name="EtwProcessTrace")
            self._thread.start()
            self._status("running", "ETW 进程溯源已启用")
            return True
        except Exception as e:
            self.error = str(e)
            self._status("error", "进程溯源启动失败：" + self.error)
            return False

    def _consume(self):
        try:
            handles = (ctypes.c_uint64 * 1)(self.trace_handle)
            advapi32.ProcessTrace(handles, 1, None, None)
        except Exception:
            pass
        finally:
            if self.available and not self._stopped.is_set():
                self._status("error", "ETW 事件流中断")

    def lookup(self, path: str, ts: float = None):
        """按文件路径查找最近的操作进程，返回 (pid, 进程名, 进程路径)。"""
        if not self.available:
            return (0, "", "")
        key = (path or "").lower().replace("/", "\\")
        now = time.time()
        with self.index_lock:
            for item in reversed(self.path_index):
                if now - item[0] > self.INDEX_TTL:
                    break
                if item[1] == key and (ts is None or abs(item[0] - ts) <= self.MATCH_TOLERANCE):
                    return (item[2], item[3], item[4])
        return (0, "", "")

    def stop(self):
        if not self.available and not self.trace_handle:
            return
        self._stopped.set()
        self.available = False
        if self.trace_handle is not None:
            advapi32.CloseTrace(self.trace_handle)
            self.trace_handle = None
        if self.session_handle.value:
            advapi32.StopTraceW(self.session_handle.value, self.session_name, self.prop_buf)
            self.session_handle = ctypes.c_uint64()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._status("stopped", "ETW 进程溯源已停止")
