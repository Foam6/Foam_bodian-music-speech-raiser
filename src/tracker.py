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
AUDIO_DUR_RE = re.compile(r"xduration=(\d+)")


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
        self._pct_hist: list[tuple[int, float]] = []   # 连续百分点边界 (p, 边界时刻)，用于校准真实时长
        self._seek_refine = False            # 刚按百分比粗定位，等下一个整数百分点边界精修
        self._pct_timing_ready = False       # 是否已有可比较的相邻百分点变化间隔
        self._startup_lag_est = 0.45         # 换歌 mpv 事件到实际出声的启动延迟估计（秒）
        self._song_start_wall = 0.0          # 当前歌曲日志起点时刻
        self._song_lead = 0.0                # 当前歌曲采用的启动延迟（可被 UIA 边界校准）
        self._pending_start = False          # 歌曲刚切歌，尚未真正开始出声
        self._lead_measurable = True         # 尚未暂停/拖动，可从边界观测启动延迟
        self._lead_calibrated = False        # 当前歌曲是否已校准过启动延迟
        self._lead_residuals: list[float] = []  # 边界观测到的时钟误差（中位数去抖）
        self._log_driven = False             # 是否已有波点日志提供播放状态（日志优先于 UIA 按钮）
        self._has_log_start = False          # 当前歌曲是否有日志换歌起点（优先于 UIA 百分比）
        self._duration_exact = False         # 是否拿到了播放 URL 的真实时长（xduration）
        self._duration_estimated = False     # 时长是否来自百分点间隔估算
        self.app_alive = False               # 波点音乐窗口是否可访问
        self.app_last_seen = 0.0
        self.need_rescan = False             # 请求 UIA 重新扫描（换歌后刷新标题）
        self.completed_serial = 0            # 每收到一次 mpv completed 事件 +1
        self.last_completed_at = 0.0         # 最近一次完成事件对应的 monotonic 时刻
        self.last_completed_key: tuple | None = None   # 完成事件属于哪首歌 (rid, 歌名)

    # ---------------- 位置推算 ----------------
    def position(self, now: float | None = None) -> float:
        """播放位置由日志事件 + 单调时钟推算，速度严格为 1x。

        不按元数据时长截断（元数据偶发偏差会让末尾歌词提前卡住），
        结束/暂停由日志里的 mpv 事件负责。
        """
        with self.lock:
            now = time.monotonic() if now is None else now
            if self.playing:
                pos = self.anchor_pos + (now - self.anchor_wall)
            else:
                pos = self.anchor_pos
            return max(0.0, pos)

    def _reanchor(self, pos: float, wall: float | None = None) -> None:
        self.anchor_pos = max(0.0, float(pos))
        self.anchor_wall = time.monotonic() if wall is None else wall

    def _set_playing(self, playing: bool, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if self.playing == playing:
            return
        if playing:
            if self._pending_start:
                # 切歌后的 playing 事件通常比真正的音频起点早 0.3~0.7 秒（缓冲/解码），
                # 先按估计的启动延迟把时钟对齐到实际出声时刻；开头的 true/false/true
                # 抖动都发生在启动延迟之内，不会重复叠加。
                start_at = self._song_start_wall + self._song_lead
                self.anchor_pos = 0.0
                self.anchor_wall = max(now, start_at)
                if now >= start_at + 0.5:
                    self._pending_start = False
                    self._lead_measurable = False
            else:
                self.anchor_wall = now
        else:
            if self._pending_start and now >= self._song_start_wall + self._song_lead + 0.3:
                self._pending_start = False
                self._lead_measurable = False
            elif not self._pending_start:
                self._lead_measurable = False
            self.anchor_pos = self.position(now)
        self.playing = playing
        self._pct_hist.clear()
        self._last_pct_change_wall = 0.0
        self._pct_timing_ready = False

    def _duration_trusted(self) -> bool:
        """当前 duration 是否可信到能用来纠正日志时钟。

        日志时钟本身严格 1x：只有拿到 xduration（真实音频时长）时才允许按整数
        百分点边界纠正；元数据时长可能差几秒，用它算边界会让歌词周期性跳动。
        纯 UIA 兜底模式没有日志时钟，按估算/元数据时长推进。
        """
        if self._duration_exact:
            return True
        if self._has_log_start:
            return False
        if self._duration_estimated:
            hist = self._pct_hist
            return len(hist) >= 2 and (hist[-1][0] - hist[0][0]) >= 6
        return True

    def _note_pct_boundary(self, p: int, boundary_wall: float) -> None:
        """记录连续百分点跨边界时刻；纯 UIA 模式下若时长不准则用间隔估算。"""
        t = self.track
        if not t:
            return
        hist = self._pct_hist
        if hist:
            lp, lt = hist[-1]
            if p <= lp or (boundary_wall - lt) > 30.0:
                hist.clear()
        hist.append((p, boundary_wall))
        if len(hist) > 80:
            del hist[:-80]
        if self._duration_exact or self._has_log_start:
            return
        # 纯 UIA 模式：最小二乘拟合边界间隔估算时长
        if len(hist) < 4:
            return
        span = hist[-1][0] - hist[0][0]
        if span < 4 or (hist[-1][1] - hist[0][1]) < 4.0:
            return
        n = len(hist)
        xs = [x for x, _ in hist]
        ys = [y for _, y in hist]
        mx = sum(xs) / n
        my = sum(ys) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx <= 0:
            return
        slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
        obs = slope * 100.0
        if not (10.0 <= obs <= 3600.0):
            return
        cur = float(t.get("duration") or 0.0)
        if cur <= 0 or abs(obs - cur) > max(3.0, cur * 0.03):
            t["duration"] = round(obs, 1)
            self._duration_estimated = True

    def _reset_pct_state(self) -> None:
        self.pct = None
        self._last_uia_wall = 0.0
        self._last_pct_change_wall = 0.0
        self._pct_hist.clear()
        self._seek_refine = False
        self._pct_timing_ready = False
        self._lead_residuals.clear()

    def _begin_song_start(self, wall: float) -> None:
        """记录一首新歌的日志起点，并按估计的启动延迟推迟实际出声时刻。"""
        self._song_start_wall = wall
        self._song_lead = max(0.0, min(1.5, float(self._startup_lag_est)))
        self._pending_start = True
        self._lead_measurable = True
        self._lead_calibrated = False
        self._lead_residuals.clear()
        self.anchor_pos = 0.0
        self.anchor_wall = wall + self._song_lead

    def _switch_track(self, name: str, rid=None, artist: str = "", duration: float = 0.0,
                      album_pic: str = "", start_wall: float | None = None,
                      reset_playing: bool = False) -> None:
        name = (name or "").strip()
        if not name:
            return
        cur = self.track
        if cur and cur["name"] == name and not (rid and cur.get("rid") and int(rid) != int(cur["rid"])):
            # 同一首歌：只补全信息，绝不用整数百分比重新锚定进度（会造成 1% 时长的跳变）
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
        self._reset_pct_state()
        self._duration_exact = False
        self._duration_estimated = False
        wall = self.anchor_wall if start_wall is None else start_wall
        self._reanchor(0.0, wall)
        self._song_start_wall = wall
        self._song_lead = 0.0
        self._pending_start = False
        self._lead_measurable = False
        self._lead_calibrated = False
        self._lead_residuals.clear()
        if reset_playing:
            self.playing = False
        self.need_rescan = True

    # ---------------- 日志事件 ----------------
    def on_log_new_song(self, rid: int, name: str, age: float = 0.0) -> None:
        with self.lock:
            self._log_driven = True
            self._has_log_start = True
            wall = time.monotonic() - max(0.0, float(age))
            cur = self.track
            same = cur is not None and cur["name"] == name and cur.get("rid") in (None, int(rid))
            if same:
                # 同一首歌重播（单曲循环 / 拉到开头）：位置归零，重新计启动延迟
                self._reset_pct_state()
                self.playing = False
                self._begin_song_start(wall)
                self.need_rescan = True
            else:
                self._switch_track(name, rid=rid, start_wall=wall, reset_playing=True)
                self._begin_song_start(wall)

    def on_log_meta(self, rid: int, name: str, artist: str, duration: float, album_pic: str,
                    age: float = 0.0) -> None:
        with self.lock:
            self._log_driven = True
            wall = time.monotonic() - max(0.0, float(age))
            self._switch_track(name, rid=rid, artist=artist, duration=duration,
                               album_pic=album_pic, start_wall=wall)

    def on_log_playing(self, playing: bool, age: float = 0.0) -> None:
        with self.lock:
            self._log_driven = True
            wall = time.monotonic() - max(0.0, float(age))
            self._set_playing(playing, wall)

    def on_log_completed(self, age: float = 0.0) -> None:
        with self.lock:
            self._log_driven = True
            wall = time.monotonic() - max(0.0, float(age))
            cur = self.track
            self.last_completed_key = (
                (cur.get("rid"), str(cur.get("name") or "").strip()) if cur else None
            )
            self.completed_serial += 1
            self.last_completed_at = wall
            self._set_playing(False, wall)

    def on_log_duration(self, duration: float) -> None:
        """从 _playSongInPlayer 播放 URL 的 xduration 拿到真实音频时长（秒）。"""
        with self.lock:
            t = self.track
            if not t or not (10.0 <= duration <= 7200.0):
                return
            t["duration"] = float(duration)
            self._duration_exact = True
            self._duration_estimated = False
            self._pct_hist.clear()
            self._pct_timing_ready = False

    # ---------------- UIA 采样 ----------------
    def on_uia(self, title: str | None, artist: str | None, btn: str | None,
               pct: int | None, interval: float = 0.25, live: bool = True) -> None:
        """接收 UIA 采样。

        播放速度以日志时间戳 + 单调时钟为准（严格 1x）；UIA 整数百分比只用于：
        1) 用户拖动进度条/回退时粗定位（下一个整数百分比边界再精确对齐）；
        2) 本地时钟与滑块偏差很大时纠正（例如漏了暂停事件）。
        最小化/隐藏时 Flutter UIA 数值冻结，live=False 直接忽略，不再拿旧值乱校准。
        """
        now = time.monotonic()
        with self.lock:
            self.app_alive = True
            self.app_last_seen = now
            if not live:
                return
            if title and self.track is None:
                # 日志没拿到歌曲信息时的兜底
                self._log_driven = False
                self._has_log_start = False
                self._switch_track(title, artist=artist or "")
            if btn in ("播放", "暂停") and not self._log_driven:
                # 有波点日志时以 mpv playing 事件为准，避免 Flutter 按钮瞬时旧值冻结时钟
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
                self._last_pct_change_wall = 0.0
                self._pct_hist.clear()
                self._pct_timing_ready = False
                if not (self._log_driven and self._has_log_start):
                    self._seek_refine = False
                if not self._has_log_start:
                    # 完全没拿到日志起点（例如中途启动只认出标题）：才用 UIA 粗定位
                    self._reanchor(p / 100.0 * dur, now)
                    self._seek_refine = self.playing
                return
            if p == prev:
                # 数值没变化：什么都不做。绝不按旧百分比往回“软校正”。
                return
            self.pct = p
            prev_change_wall = self._last_pct_change_wall
            self._last_pct_change_wall = now
            if not self.playing:
                # 暂停状态下拖动进度条：粗定位；恢复播放后的第一个百分点边界再精修
                self._pending_start = False
                self._lead_measurable = False
                self._reanchor(p / 100.0 * dur, now)
                self._pct_hist.clear()
                self._lead_residuals.clear()
                self._seek_refine = True
                self._pct_timing_ready = False
                return

            step = p - prev
            dt_sample = (now - prev_wall) if prev_wall > 0 else float(interval)
            dt_change = (now - prev_change_wall) if prev_change_wall > 0 else 0.0
            est = self.position(now)
            est_pct = (est / dur * 100.0) if dur > 0 else 0.0
            accurate_sample = 0.04 <= dt_sample <= 0.8
            expected = (dur / 100.0) if dur > 0 else 0.0
            timing_ok = True
            timing_fast = False
            if expected > 0 and dt_change > 0:
                lo_t = max(0.15, 0.8 * expected - 0.5)
                hi_t = 1.8 * expected + 0.8
                timing_ok = lo_t <= dt_change <= hi_t
                timing_fast = dt_change < lo_t

            if self._log_driven and self._has_log_start:
                # 以日志时间戳 + 单调时钟为声音基准（mpv 事件与真实音频只差几十毫秒）。
                # UIA 进度条是四舍五入的整数百分比，只做两件事：
                # 1) 用户拖动/回退时粗定位，再用下一个 1% 边界精修；
                # 2) 用跨边界时刻校准“切歌后缓冲启动延迟”，只平移一次时钟，不逐边界跳。
                tol = max(1.8, 0.8 / dur * 100.0) if dur > 0 else 1.8
                consistent = abs(est_pct - p) <= tol
                if step == 1 and self._seek_refine:
                    if accurate_sample:
                        boundary_wall = now - dt_sample / 2.0
                        boundary = (p - 0.5) / 100.0 * dur
                        self._reanchor(boundary, boundary_wall)
                        self._seek_refine = False
                        self._pct_timing_ready = True
                        self._pending_start = False
                        self._lead_residuals.clear()
                    return
                if step == 1 and consistent and (timing_ok or not self._pct_timing_ready):
                    if accurate_sample:
                        self._pct_timing_ready = True
                        self._pending_start = False
                        boundary_wall = now - dt_sample / 2.0
                        boundary = (p - 0.5) / 100.0 * dur
                        pred_wall = self.anchor_wall + (boundary - self.anchor_pos)
                        err = pred_wall - boundary_wall
                        self._lead_residuals.append(err)
                        if len(self._lead_residuals) > 5:
                            del self._lead_residuals[:-5]
                        recent = sorted(self._lead_residuals)
                        med = recent[len(recent) // 2]
                        if self._lead_measurable and not self._lead_calibrated:
                            limit = 0.16
                        elif self._lead_measurable:
                            limit = 0.30
                        else:
                            limit = 0.40
                        if abs(med) > limit:
                            self.anchor_wall -= med
                            self._song_lead = max(0.0, min(1.5, self._song_lead - med))
                            self._lead_residuals.clear()
                            if self._lead_measurable:
                                if not self._lead_calibrated and abs(med) <= 0.6:
                                    self._startup_lag_est = min(1.5, max(0.05,
                                        0.6 * self._startup_lag_est + 0.4 * self._song_lead))
                                elif abs(med) > 1.2:
                                    # 大跳变更像拖动进度条而不是启动延迟，不污染启动估计
                                    self._lead_measurable = False
                                self._lead_calibrated = True
                    return
                if step > 0 and consistent and not timing_fast:
                    # 采样抖动/从最小化恢复跳过若干百分点：日志时钟仍准确，保持平滑
                    self._pct_hist.clear()
                    self._pct_timing_ready = False
                    return
                # 拖动进度条 / 回退 / 明显不一致：按当前百分比粗定位，下一个边界精修
                self._pct_hist.clear()
                self._pending_start = False
                self._lead_measurable = False
                self._lead_residuals.clear()
                self._reanchor(p / 100.0 * dur, now)
                self._seek_refine = True
                self._pct_timing_ready = False
                return

            # ---------- 纯 UIA 兜底模式（完全没拿到波点日志起点时） ----------
            consistent = abs(est_pct - p) <= 1.35
            step_is_boundary = step == 1 and consistent
            if step_is_boundary and (self._seek_refine or not self._pct_timing_ready or timing_ok):
                boundary_wall = now - dt_sample / 2.0
                if accurate_sample:
                    self._note_pct_boundary(p, boundary_wall)
                    dur = float(t.get("duration") or dur)
                    boundary = (p - 0.5) / 100.0 * dur
                    new_now = boundary + (now - boundary_wall)
                    diff = new_now - est
                    if self._seek_refine:
                        self._reanchor(boundary, boundary_wall)
                        self._seek_refine = False
                        self._pct_timing_ready = True
                    elif not self._pct_timing_ready:
                        self._pct_timing_ready = True
                    elif abs(diff) > 1.0 and self._duration_trusted():
                        self._reanchor(boundary, boundary_wall)
                return

            if step > 0 and consistent and not timing_fast:
                self._pct_hist.clear()
                self._pct_timing_ready = False
                return

            self._pct_hist.clear()
            self._reanchor(p / 100.0 * dur, now)
            self._seek_refine = True
            self._pct_timing_ready = False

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
            if "_playSongInPlayer" in line and "xduration=" in line:
                mdur = AUDIO_DUR_RE.search(line)
                if mdur:
                    ms = int(mdur.group(1))
                    if 10_000 <= ms <= 7_200_000:
                        tr.on_log_duration(ms / 1000.0)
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
        self._was_live = False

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
            or self.tracker.need_rescan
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
                self._was_live = False
                self.tracker.on_uia(None, None, None, None, live=False)
                self._stop_evt.wait(0.35)
                continue
            if not self._was_live:
                # 从最小化/隐藏恢复：重新扫描一次，拿到最新的歌曲标题/控件
                self.tracker.need_rescan = True
                self._was_live = True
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