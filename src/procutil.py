# -*- coding: utf-8 -*-
"""轻量进程探测：ctypes + Toolhelp 快照，不依赖 psutil。

主程序只需要按 exe 名查进程、取路径、结束进程，用系统 API 比引入 psutil
更省内存，也能让打包体积更小。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


try:
    kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wt.BOOL
    kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    kernel32.TerminateProcess.restype = wt.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
except Exception:
    pass


def find_pids(exe_name: str) -> list[int]:
    """返回进程名匹配的全部 PID（同名多进程，如 PyInstaller onefile 的父子进程）"""
    target = (exe_name or "").lower()
    if not target:
        return []
    pids: list[int] = []
    h = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not h or h == INVALID_HANDLE_VALUE:
        return pids
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(h, ctypes.byref(entry))
        while ok:
            if (entry.szExeFile or "").lower() == target:
                pids.append(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(h, ctypes.byref(entry))
    except Exception:
        pass
    finally:
        try:
            kernel32.CloseHandle(h)
        except Exception:
            pass
    return pids


def is_running(exe_name: str) -> bool:
    """是否有指定 exe 在运行（逐个快照，找到即返回）"""
    target = (exe_name or "").lower()
    if not target:
        return False
    h = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not h or h == INVALID_HANDLE_VALUE:
        return False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(h, ctypes.byref(entry))
        while ok:
            if (entry.szExeFile or "").lower() == target:
                return True
            ok = kernel32.Process32NextW(h, ctypes.byref(entry))
    except Exception:
        pass
    finally:
        try:
            kernel32.CloseHandle(h)
        except Exception:
            pass
    return False


def process_image_path(pid: int) -> str:
    """查询 PID 对应的完整 exe 路径；权限不足/进程已退出时返回空串"""
    h = None
    try:
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
    except Exception:
        pass
    finally:
        if h:
            try:
                kernel32.CloseHandle(h)
            except Exception:
                pass
    return ""


def terminate_pids(pids) -> int:
    """结束给定 PID 列表，返回成功结束的数量"""
    count = 0
    for pid in pids:
        h = None
        try:
            h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if h and kernel32.TerminateProcess(h, 1):
                count += 1
        except Exception:
            pass
        finally:
            if h:
                try:
                    kernel32.CloseHandle(h)
                except Exception:
                    pass
    return count