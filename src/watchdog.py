# -*- coding: utf-8 -*-
"""波点歌词守护 —— 跟随波点音乐启停

轻量后台程序（无窗口、仅标准库）：
  · 波点音乐启动（bodian_pc.exe 出现）→ 自动启动「波点桌面歌词」
  · 波点音乐关闭（bodian_pc.exe 退出）→ 通知「波点桌面歌词」退出，超时则兜底结束进程
  · 在 %APPDATA%\\BodianLyrics\\config.json 里 follow_bodian=false 时自行退出
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import sys
import time

APP_NAME = "BodianLyrics"
CONFIG_PATH = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME, "config.json")
LOG_PATH = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME, "watchdog.log")
LYRIC_CACHE_DIR = os.path.join(os.path.dirname(CONFIG_PATH), "lyrics")

BODIAN_PROCESS = "bodian_pc.exe"
LYRIC_PROCESS = "波点桌面歌词.exe"
IPC_PIPE = r"\\.\pipe\BodianDesktopLyrics_v1"

TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
PROCESS_TERMINATE = 0x0001
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
ERROR_ALREADY_EXISTS = 183
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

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


kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wt.BOOL
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
kernel32.CreateFileW.restype = wt.HANDLE
kernel32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                                 wt.DWORD, wt.DWORD, wt.HANDLE]
kernel32.WriteFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
                               ctypes.c_void_p]
kernel32.FlushFileBuffers.argtypes = [wt.HANDLE]


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def lyric_exe_path() -> str:
    return os.path.join(app_dir(), LYRIC_PROCESS)


def log(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 60_000:
            try:
                os.remove(LOG_PATH)
            except OSError:
                pass
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def find_pids(exe_name: str) -> list[int]:
    """用 Toolhelp 快照查指定 exe 名称的全部进程 PID（不依赖 psutil，开销很小）"""
    pids: list[int] = []
    h = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not h or h == INVALID_HANDLE_VALUE:
        return pids
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(h, ctypes.byref(entry))
        target = exe_name.lower()
        while ok:
            if (entry.szExeFile or "").lower() == target:
                pids.append(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(h, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(h)
    return pids


def is_enabled() -> bool:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return bool(data.get("follow_bodian", True))
    except Exception:
        pass
    return True


def start_lyrics() -> None:
    if find_pids(LYRIC_PROCESS):
        return
    exe = lyric_exe_path()
    if not os.path.exists(exe):
        log("lyric exe not found: %s" % exe)
        return
    try:
        subprocess.Popen(
            [exe],
            cwd=os.path.dirname(exe),
            close_fds=True,
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        )
        log("started lyrics: %s" % exe)
    except Exception as e:
        log("start lyrics failed: %r" % (e,))


def send_ipc(cmd: bytes) -> bool:
    """连接歌词程序的本地命名管道（QLocalServer）发送指令"""
    try:
        h = kernel32.CreateFileW(IPC_PIPE, GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if not h or h == INVALID_HANDLE_VALUE:
            return False
        try:
            written = wt.DWORD(0)
            ok = kernel32.WriteFile(h, cmd, len(cmd), ctypes.byref(written), None)
            try:
                kernel32.FlushFileBuffers(h)
            except Exception:
                pass
            return bool(ok)
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return False


def terminate_pids(pids: list[int]) -> None:
    for pid in pids:
        try:
            h = kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if h:
                kernel32.TerminateProcess(h, 1)
                kernel32.CloseHandle(h)
        except Exception:
            pass


def stop_lyrics() -> None:
    pids = find_pids(LYRIC_PROCESS)
    if not pids:
        return
    sent = send_ipc(b"quit")
    deadline = time.monotonic() + 2.5
    while time.monotonic() < deadline:
        if not find_pids(LYRIC_PROCESS):
            log("stopped lyrics gracefully (ipc=%s)" % sent)
            return
        time.sleep(0.1)
    left = find_pids(LYRIC_PROCESS)
    if left:
        terminate_pids(left)
        log("lyrics did not exit in time, terminated pids=%s" % left)


def cleanup_cache() -> None:
    """波点关闭/歌词退出后清掉歌词缓存（兜底：即使进程被强杀也不留缓存）"""
    try:
        if os.path.isdir(LYRIC_CACHE_DIR):
            shutil.rmtree(LYRIC_CACHE_DIR, ignore_errors=True)
    except Exception:
        pass


def main() -> int:
    # 单实例：已有守护在跑就退出
    mutex = kernel32.CreateMutexW(None, False, "BodianLyricsWatchdogMutex_v1")
    if not mutex or ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return 0

    prev = bool(find_pids(BODIAN_PROCESS))
    log("watchdog started (bodian_running=%s)" % prev)
    if prev:
        start_lyrics()
    else:
        cleanup_cache()

    while True:
        if not is_enabled():
            log("follow_bodian disabled -> watchdog exit")
            return 0
        cur = bool(find_pids(BODIAN_PROCESS))
        if cur and not prev:
            log("bodian started -> start lyrics")
            start_lyrics()
        elif prev and not cur:
            log("bodian closed -> stop lyrics")
            stop_lyrics()
            cleanup_cache()
        prev = cur
        time.sleep(0.5)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("watchdog crashed: %r" % (e,))
        sys.exit(1)