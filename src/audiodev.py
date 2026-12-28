# -*- coding: utf-8 -*-
"""探测 Windows 默认音频输出设备是否为蓝牙耳机/音箱。

蓝牙音频（A2DP）从电脑把声音送到耳机还有一段无线编码/传输延迟，桌面歌词需要
比播放器进度稍晚一点显示才能和耳朵听到的声音对上。这里用 CoreAudio 取默认输出
端点，再读端点注册表描述判断是否走蓝牙（只依赖系统自带 ctypes/winreg）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
import winreg
from uuid import UUID

_ole32 = ctypes.WinDLL("ole32", use_last_error=True)
_CoCreateInstance = _ole32.CoCreateInstance
_CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
                              ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
_CoCreateInstance.restype = ctypes.c_long
_CoTaskMemFree = _ole32.CoTaskMemFree
_CoTaskMemFree.argtypes = [ctypes.c_void_p]
_CoTaskMemFree.restype = None
_CoInitializeEx = _ole32.CoInitializeEx
_CoInitializeEx.argtypes = [ctypes.c_void_p, wt.DWORD]
_CoInitializeEx.restype = ctypes.c_long

_HRESULT = ctypes.c_long
_c_void_p_p = ctypes.POINTER(ctypes.c_void_p)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD),
                ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> _GUID:
    u = UUID(text)
    g = _GUID()
    g.Data1 = u.time_low
    g.Data2 = u.time_mid
    g.Data3 = u.time_hi_version
    for i, b in enumerate(u.bytes[8:]):
        g.Data4[i] = b
    return g


_CLSID_MMDEVICE_ENUMERATOR = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDEVICE_ENUMERATOR = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_PKEY_ENUM_DESC = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"

_com_ready = False
_last_check = 0.0
_last_value = False
_CACHE_SEC = 3.0

_RELEASE_FN = ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)
_GET_DEFAULT_FN = ctypes.WINFUNCTYPE(_HRESULT, ctypes.c_void_p, ctypes.c_int,
                                     ctypes.c_int, _c_void_p_p)
_GET_ID_FN = ctypes.WINFUNCTYPE(_HRESULT, ctypes.c_void_p, _c_void_p_p)


def _ensure_com() -> None:
    global _com_ready
    if _com_ready:
        return
    # Qt 主线程一般已经初始化过 STA；无论返回 S_OK / S_FALSE / 已初始化都继续用
    try:
        _CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    except Exception:
        pass
    _com_ready = True


def _vtable_fn(ptr: ctypes.c_void_p, index: int, proto):
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    funcs = ctypes.cast(table, ctypes.POINTER(ctypes.c_void_p))
    return proto(funcs[index])


def _release(ptr: ctypes.c_void_p) -> None:
    if not ptr:
        return
    try:
        _vtable_fn(ptr, 2, _RELEASE_FN)(ptr)
    except Exception:
        pass


def is_bluetooth_output(force: bool = False) -> bool:
    """默认播放设备是否蓝牙输出（结果缓存 2 秒，设备切换会自动更新）。"""
    global _last_check, _last_value
    now = time.monotonic()
    if not force and (now - _last_check) < _CACHE_SEC:
        return _last_value
    _last_check = now
    val = False
    enum_ptr = ctypes.c_void_p()
    dev_ptr = ctypes.c_void_p()
    id_ptr = ctypes.c_void_p()
    try:
        _ensure_com()
        hr = _CoCreateInstance(ctypes.byref(_CLSID_MMDEVICE_ENUMERATOR), None, 23,
                               ctypes.byref(_IID_IMMDEVICE_ENUMERATOR),
                               ctypes.byref(enum_ptr))
        if hr == 0 and enum_ptr:
            get_default = _vtable_fn(enum_ptr, 4, _GET_DEFAULT_FN)
            hr = get_default(enum_ptr, 0, 0, ctypes.byref(dev_ptr))
        if hr == 0 and dev_ptr:
            get_id = _vtable_fn(dev_ptr, 5, _GET_ID_FN)
            hr = get_id(dev_ptr, ctypes.byref(id_ptr))
        if hr == 0 and id_ptr.value:
            endpoint_id = ctypes.wstring_at(id_ptr.value)
            guid_part = endpoint_id.rsplit(".", 1)[-1]  # {009205ee-...}
            key_path = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices"
                        r"\Audio\Render" + "\\" + guid_part + r"\Properties")
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as k:
                desc, _ = winreg.QueryValueEx(k, _PKEY_ENUM_DESC)
            low = str(desc or "").lower()
            val = ("蓝牙" in low) or ("bluetooth" in low) or ("bth" in low)
    except Exception:
        val = False
    finally:
        if id_ptr.value:
            try:
                _CoTaskMemFree(id_ptr)
            except Exception:
                pass
        _release(dev_ptr)
        _release(enum_ptr)
    _last_value = bool(val)
    return _last_value