# -*- coding: utf-8 -*-
"""波点音乐播放状态跟踪。

两条数据通道：
1) 日志（bdlog/log_x.log）：换歌、歌曲信息（id/歌手/时长）、mpv 播放/暂停事件
2) Windows UI Automation：进度滑块百分比、播放/暂停按钮、当前歌曲标题
   波点音乐的进度滑块是整数百分比（四舍五入），每当百分比跨过边界就能得到一个
   绝对时间锚点，用来校准本地时钟，从而平滑地推算当前播放位置。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import datetime
import os
import re
import threading
import time

import uiautomation as auto

from config import BODIAN_LOG_DIR
from procutil import is_running as _proc_is_running

auto.SetGlobalSearchTimeout(0.6)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
try:
    _user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    _user32.FindWindowW.restype = wt.HWND
    _user32.IsWindowVisible.argtypes = [wt.HWND]
    _user32.IsWindowVisible.restype = wt.BOOL
    _user32.IsIconic.argtypes = [wt.HWND]
    _user32.IsIconic.restype = wt.BOOL
except Exception:
    pass

# ---------------- 日志正则 ----------------
_LINE_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})")
NEW_SONG_RE = re.compile(
    r"play old song info id:(\d+) name:(.*?) position:(\d+), new song info id:(\d+) name:(.*)$"
)
META_ID_RE = re.compile(r"歌曲的完整参数信息:\{id: (\d+), name: ")
META_NAME_RE = re.compile(r"歌曲的完整参数信息:\{id: \d+, name: (.*?), albumId: ")
META_ARTIST_RE = re.compile(r", artist: (.*?), artistId: ")
META_DUR_RE = re.compile(r", duration: (\d+), releaseDate: ")
META_PIC_RE = re.compile(r", albumPic: (\S+?), albumPic120: ")
PLAYING_RE = re.compile(r"mpv playing event=(true|false)\s*$")
COMPLETED_RE = re.compile(r"mpv completed event=(true|false) ")


class Tracker:
    """线程安全的播放状态模型"""

    def __init__(self):
        self.lock = threading.RLock()
        self.track: dict | None = None      # {name, rid, artist, duration, album_pic}
        self.serial = 0                      # 每次切换/更新歌曲信息 +1（UI 据此触发歌词加载）
        self.playing = False
        self.anchor_pos = 0.0                # 锚点：anchor_wall 时刻的播放位置
        self.anchor_wall = time.monotonic()
        self.pct: int | None = None          # 最近一次 UI 滑块百分比 0-100
        self._last_uia_wall = 0.0            # 上一次有效 UIA 采样时刻（用于估算百分比跨边界时刻）
        self._last_pct_change_wall = 0.0     # 最近一次百分比变化的时刻
        self.app_alive = False               # 波点音乐窗口是否可访问
        self.app_last_seen = 0.0
        self.need_rescan = False             # 请求 UIA 重新扫描（换歌后刷新标题）
        self.completed_serial = 0            # 每收到一次 mpv completed 事件 +1
        self.last_completed_at = 0.0         # 最近一次完成事件对应的 monotonic 时刻
        self.last_completed_key: tuple | None = None   # 完成事件属于哪首歌 (rid, 歌名)

    # ---------------- 位置推算 ----------------
    def position(self, now: float | None = None) -> float:
        with self.lock:
            now = time.monotonic() if now is None else now
            if self.playing:
                pos = self.anchor_pos + (now - self.anchor_wall)
            else:
                pos = self.anchor_pos
            t = self.track
            if t and t.get("duration"):
                pos = min(pos, t["duration"] + 0.4)
            return max(0.0, pos)

    def _reanchor(self, pos: float, wall: float | None = None) -> None:
        self.anchor_pos = max(0.0, float(pos))
        self.anchor_wall = time.monotonic() if wall is None else wall

    def _set_playing(self, playing: bool, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if self.playing == playing:
            return
        if playing:
            self.anchor_wall = now
        else:
            self.anchor_pos = self.position(now)
        self.playing = playing

    def _switch_track(self, name: str, rid=None, artist: str = "", duration: float = 0.0,
                      album_pic: str = "", start_wall: float | None = None) -> None:
        name = (name or "").strip()
        if not name:
            return
        cur = self.track
        if cur and cur["name"] == name and not (rid and cur.get("rid") and int(rid) != int(cur["rid"])):
            # 同一首歌：补全信息
            changed = False
            if rid and not cur.get("rid"):
                cur["rid"] = int(rid)
                changed = True
            if artist and not cur.get("artist"):
                cur["artist"] = artist
                changed = True
            if album_pic and not cur.get("album_pic"):
                cur["album_pic"] = album_pic
                changed = True
            if duration and not cur.get("duration"):
                cur["duration"] = float(duration)
                changed = True
                if self.pct is not None and self._last_uia_wall > 0:
                    wall0 = self._last_uia_wall
                    self._reanchor(self.pct / 100.0 * cur["duration"], wall0)
            if changed:
                self.serial += 1
                self.need_rescan = True
            return
        self.track = {
            "name": name,
            "rid": int(rid) if rid else None,
            "artist": artist or "",
            "duration": float(duration or 0),
            "album_pic": album_pic or "",
        }
        self.serial += 1
        self.pct = None
        self._last_uia_wall = 0.0
        self._last_pct_change_wall = 0.0
        wall = self.anchor_wall if start_wall is None else start_wall
        self._reanchor(0.0, wall)
        self.need_rescan = True

    # ---------------- 日志事件 ----------------
    def on_log_new_song(self, rid: int, name: str, age: float = 0.0) -> None:
        with self.lock:
            wall = time.monotonic() - max(0.0, float(age))
            cur = self.track
            same = cur is not None and cur["name"] == name and cur.get("rid") in (None, int(rid))
            if same:
                # 同一首歌重播（单曲循环 / 拉到开头）：位置归零
                self.pct = None
                self._last_uia_wall = 0.0
                self._last_pct_change_wall = 0.0
                self._reanchor(0.0, wall)
                self.need_rescan = True
            else:
                self._switch_track(name, rid=rid, start_wall=wall)

    def on_log_meta(self, rid: int, name: str, artist: str, duration: float, album_pic: str,
                    age: float = 0.0) -> None:
        with self.lock:
            wall = time.monotonic() - max(0.0, float(age))
            self._switch_track(name, rid=rid, artist=artist, duration=duration,
                               album_pic=album_pic, start_wall=wall)

    def on_log_playing(self, playing: bool, age: float = 0.0) -> None:
        with self.lock:
            wall = time.monotonic() - max(0.0, float(age))
            self._set_playing(playing, wall)

    def on_log_completed(self, age: float = 0.0) -> None:
        with self.lock:
            wall = time.monotonic() - max(0.0, float(age))
            cur = self.track
            self.last_completed_key = (
                (cur.get("rid"), str(cur.get("name") or "").strip()) if cur else None
            )
            self.completed_serial += 1
            self.last_completed_at = wall
            self._set_playing(False, wall)

    # ---------------- UIA 采样 ----------------
    def on_uia(self, title: str | None, artist: str | None, btn: str | None,
               pct: int | None, interval: float = 0.25, live: bool = True) -> None:
        """接收 UIA 采样。

        live=False 表示波点窗口当前最小化/隐藏：此时 Flutter 的 UI Automation
        数值会冻结在隐藏前的旧值，不能拿来校准进度，也不能用来判断播放/暂停；
        只标记“程序还在运行”，播放位置继续由日志时钟平滑推算。
        """
        now = time.monotonic()
        with self.lock:
            self.app_alive = True
            self.app_last_seen = now
            if not live:
                return
            if title and self.track is None:
                # 日志没拿到歌曲信息时的兜底
                self._switch_track(title, artist=artist or "")
            if btn in ("播放", "暂停"):
                self._set_playing(btn == "暂停", now)
            if pct is None:
                return
            t = self.track
            if not t or not t.get("duration"):
                return
            dur = float(t["duration"])
            p = max(0, min(100, int(pct)))
            prev = self.pct
            prev_wall = self._last_uia_wall
            self._last_uia_wall = now
            if prev is None:
                self.pct = p
                self._last_pct_change_wall = now
                if self.playing:
                    self._reanchor(p / 100.0 * dur, now - interval / 2.0)
                else:
                    self._reanchor(p / 100.0 * dur, now)
                return
            if p == prev:
                # 数值没变化：什么都不做。绝不按旧百分比往回“软校正”，
                # 否则最小化/采样卡住时位置会来回跳、歌词反复重播卡顿。
                return
            self.pct = p
            self._last_pct_change_wall = now
            if not self.playing:
                # 暂停状态下拖动进度条
                self._reanchor(p / 100.0 * dur, now)
                return
            step = p - prev
            # 百分比是四舍五入的整数：跨过 p 表示真实进度到了 (p-0.5)%
            # 用相邻两次采样的中点估算跨边界时刻（而不是固定 0.22/2）
            dt_sample = (now - prev_wall) if prev_wall > 0 else interval
            if step in (1, -1) and 0.0 < dt_sample <= 3.0:
                boundary = (p - 0.5) / 100.0 * dur if step == 1 else (p + 0.5) / 100.0 * dur
                boundary_wall = now - dt_sample / 2.0
                est_now = self.position(now)
                new_now = boundary + (now - boundary_wall)
                # 小幅修正直接吸收；轻微超前（>0.35s）或明显回退（>0.8s，如拖动进度条）
                # 才重锚，避免边界附近来回跳句导致动画反复重播
                diff = new_now - est_now
                if diff > 0.35 or diff < -0.8:
                    self._reanchor(boundary, boundary_wall)
                return
            # 大跨度（用户拖动进度条 / 从最小化恢复 / UIA 跳过若干步）
            lo = (p - 0.5) / 100.0 * dur
            hi = (p + 0.5) / 100.0 * dur
            est = self.position(now)
            if lo - 0.5 <= est <= hi + 0.5:
                # 本地时钟本来就在滑块对应的区间里：保持平滑，不要突然跳一下
                return
            self._reanchor(p / 100.0 * dur, now)

    def on_app_seen(self) -> None:
        """波点音乐进程仍在运行（即使当前页面拿不到进度滑块也视为“在播放”）"""
        with self.lock:
            self.app_alive = True
            self.app_last_seen = time.monotonic()

    def on_app_dead(self) -> None:
        with self.lock:
            if self.playing:
                self.anchor_pos = self.position()
            self.playing = False
            self.app_alive = False
            self.pct = None


class LogWatcher(threading.Thread):
    """跟踪最新的波点音乐日志文件，增量解析播放事件"""

    def __init__(self, tracker: Tracker, log_dir: str = BODIAN_LOG_DIR):
        super().__init__(daemon=True, name="LogWatcher")
        self.tracker = tracker
        self.log_dir = log_dir
        self._stop_evt_evt = threading.Event()
        self.path: str | None = None
        self.offset = 0
        self._buf = b""
        self._first = True

    @staticmethod
    def _line_age(line: str) -> float:
        """日志行时间戳距现在的秒数（用于启动时补算歌曲已播放时长）"""
        m = _LINE_TS_RE.match(line)
        if not m:
            return 0.0
        try:
            dt = datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S.%f")
            age = time.time() - dt.timestamp()
            return max(0.0, min(7200.0, age))
        except Exception:
            return 0.0

    def stop(self) -> None:
        self._stop_evt_evt.set()

    def _latest_log(self) -> str | None:
        try:
            files = [
                os.path.join(self.log_dir, f)
                for f in os.listdir(self.log_dir)
                if f.lower().endswith(".log")
            ]
            if not files:
                return None
            return max(files, key=lambda p: os.path.getmtime(p))
        except Exception:
            return None

    def _read_new_lines(self) -> list[str]:
        p = self._latest_log()
        if not p:
            return []
        try:
            size = os.path.getsize(p)
        except OSError:
            return []
        if p != self.path:
            # 切到新日志文件（首次启动或日志轮转）
            self.path = p
            self._buf = b""
            start = 0
            # 首次启动回读足够长的一段日志，确保即使波点窗口最小化也能拿到最近一次
            # 换歌 / 播放 / 暂停事件及它们的时间戳，从而算准当前播放位置
            tail_bytes = 1_500_000
            if self._first and size > tail_bytes:
                start = size - tail_bytes
            self.offset = start
        if size < self.offset:
            self.offset = 0
            self._buf = b""
        if size == self.offset:
            return []
        try:
            with open(p, "rb") as f:
                f.seek(self.offset)
                data = f.read(size - self.offset)
            self.offset = size
        except OSError:
            return []
        data = self._buf + data
        parts = data.split(b"\n")
        self._buf = parts.pop() if parts else b""
        out: list[str] = []
        for b in parts:
            try:
                out.append(b.decode("utf-8", "ignore").rstrip("\r"))
            except Exception:
                pass
        return out

    def _process_line(self, line: str) -> None:
        tr = self.tracker
        try:
            if "play old song info" in line and "new song info" in line:
                m = NEW_SONG_RE.search(line)
                if m:
                    tr.on_log_new_song(int(m.group(4)), m.group(5).strip(),
                                       age=self._line_age(line))
                return
            if "歌曲的完整参数信息" in line:
                mid = META_ID_RE.search(line)
                mname = META_NAME_RE.search(line)
                if mid and mname:
                    ma = META_ARTIST_RE.search(line)
                    md = META_DUR_RE.search(line)
                    mp = META_PIC_RE.search(line)
                    tr.on_log_meta(
                        int(mid.group(1)),
                        mname.group(1).strip(),
                        ma.group(1).strip() if ma else "",
                        float(md.group(1)) if md else 0.0,
                        mp.group(1).strip() if mp else "",
                        age=self._line_age(line),
                    )
                return
            if "mpv playing event=" in line:
                m = PLAYING_RE.search(line)
                if m:
                    tr.on_log_playing(m.group(1) == "true", age=self._line_age(line))
                return
            if "mpv completed event=true" in line and COMPLETED_RE.search(line):
                tr.on_log_completed(age=self._line_age(line))
        except Exception:
            pass

    def run(self) -> None:
        while not self._stop_evt_evt.is_set():
            lines = self._read_new_lines()
            self._first = False
            for ln in lines:
                self._process_line(ln)
            self._stop_evt_evt.wait(0.15)


class UiaWatcher(threading.Thread):
    """通过 UI Automation 读取波点音乐窗口的进度百分比/播放状态/标题"""

    WINDOW_CLASS = "BODIAN_FLUTTER_WIN32_WINDOW"

    def __init__(self, tracker: Tracker):
        super().__init__(daemon=True, name="UiaWatcher")
        self.tracker = tracker
        self._stop_evt = threading.Event()
        self._slider = None
        self._btn = None
        self._texts: list[str] = []
        self._links: list[str] = []
        self._last_scan = 0.0
        self._next_scan_try = 0.0
        self._uia_init = None
        self._inited = False

    def stop(self) -> None:
        self._stop_evt.set()

    @staticmethod
    def _bodian_running() -> bool:
        try:
            return _proc_is_running("bodian_pc.exe")
        except Exception:
            return False

    @staticmethod
    def _window_live() -> bool:
        """波点窗口当前是否处于正常显示状态。

        实测波点（Flutter）窗口最小化或被隐藏到托盘后，UIA 的进度滑块/播放按钮
        数值会冻结在隐藏前的旧值，但音乐仍在继续播放。此时必须停用 UIA 校准，
        否则会把播放位置反复拉回旧值，导致歌词对不上、来回跳句和动画卡顿。
        """
        try:
            hwnd = _user32.FindWindowW(UiaWatcher.WINDOW_CLASS, None)
            if not hwnd:
                return False
            if _user32.IsIconic(hwnd):
                return False
            if not _user32.IsWindowVisible(hwnd):
                return False
            return True
        except Exception:
            return True

    def _collect(self, ctrl, out: dict, depth: int = 0) -> None:
        if depth > 16:
            return
        try:
            kids = ctrl.GetChildren()
        except Exception:
            return
        for c in kids:
            try:
                t = c.ControlTypeName
                nm = c.Name
                if t == "SliderControl" and out["slider"] is None:
                    out["slider"] = c
                elif t == "ImageControl" and nm in ("播放", "暂停") and out["btn"] is None:
                    out["btn"] = c
                elif t == "TextControl" and nm and len(out["texts"]) < 12:
                    out["texts"].append(nm)
                elif t == "HyperlinkControl" and nm and len(out["links"]) < 6:
                    out["links"].append(nm)
            except Exception:
                pass
            # 每次 UIA 读取都会短暂占用 GIL；主动让出时间片，避免歌词动画掉帧
            time.sleep(0.001)
            self._collect(c, out, depth + 1)

    def _scan(self) -> bool:
        """扫描窗口控件。只在“窗口存在且找得到进度滑块/播放按钮”时返回 True。"""
        try:
            win = auto.WindowControl(searchDepth=1, ClassName=self.WINDOW_CLASS)
            if not win.Exists(0.20, 0.05):
                return False
            out = {"slider": None, "btn": None, "texts": [], "links": []}
            self._collect(win, out)
            if out["slider"] is None or out["btn"] is None:
                return False
            self._slider = out["slider"]
            self._btn = out["btn"]
            self._texts = out["texts"]
            self._links = out["links"]
            self._last_scan = time.monotonic()
            return True
        except Exception:
            return False

    def _sample(self):
        now = time.monotonic()
        need_scan = (
            self._slider is None
            or self._btn is None
            or (now - self._last_scan) > 12.0
        )
        if need_scan:
            # 扫描较重（上百个控件），失败后隔 2 秒再试，避免频繁卡界面
            if now < self._next_scan_try:
                return None
            self._next_scan_try = now + 2.0
            self.tracker.need_rescan = False
            if not self._scan():
                return None
        try:
            raw = self._slider.GetValuePattern().Value or ""
            pct = int(raw.rstrip("%").strip())
            btn = self._btn.Name
        except Exception:
            self._slider = None
            self._btn = None
            return None
        title = self._texts[0] if self._texts else None
        artist = self._links[0] if self._links else None
        return title, artist, btn, pct

    def run(self) -> None:
        try:
            # 必须保留这个对象：一旦被垃圾回收会立刻 CoUninitialize，导致本线程所有 UIA 调用失败
            self._uia_init = auto.UIAutomationInitializerInThread()
            self._inited = True
        except Exception:
            pass
        while not self._stop_evt.is_set():
            if not self._bodian_running():
                self._slider = None
                self._btn = None
                self._texts = []
                self._links = []
                self._last_scan = 0.0
                self._next_scan_try = 0.0
                self.tracker.on_app_dead()
                self._stop_evt.wait(1.0)
                continue
            # 进程在运行就先标记为“在播放”，UIA 拿不到进度只影响歌词对齐精度，不再误报“未在播放”
            self.tracker.on_app_seen()
            if not self._window_live():
                # 窗口最小化/隐藏：UIA 数值冻结，不能用来同步或判断播放状态；
                # 播放位置继续由日志时钟平滑推进。保留已有控件句柄，恢复窗口后可继续用。
                self._last_scan = time.monotonic()
                self.tracker.on_uia(None, None, None, None, live=False)
                self._stop_evt.wait(0.35)
                continue
            try:
                sample = self._sample()
            except Exception:
                sample = None
            if sample:
                try:
                    title, artist, btn, pct = sample
                    self.tracker.on_uia(title, artist, btn, pct, interval=0.22, live=True)
                except Exception:
                    pass
                self._stop_evt.wait(0.22)
            else:
                self._stop_evt.wait(0.35)