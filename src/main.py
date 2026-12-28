# -*- coding: utf-8 -*-
"""波点桌面歌词 —— 主程序

- 悬浮歌词窗（无边框 / 置顶 / 半透明 / 卡拉OK高亮）
- 托盘图标 + 全局快捷键 + 设置窗口
- 通过 波点音乐日志 + Windows UI Automation 双通道同步播放状态
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import gc
import logging
import os
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from PyQt6.QtCore import QTimer, QAbstractNativeEventFilter, QPoint, QLocale
from PyQt6.QtGui import QIcon, QGuiApplication, QPixmapCache
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QMenu

from config import (
    APP_TITLE, APP_LOG_PATH, ensure_dirs, load_config, save_config,
    apply_theme, reset_defaults, _clamp, LIMITS, LINE_DELAY_LIMIT,
)
from lyrics import (
    fetch_lyrics, FetchResult, Lyrics, clear_lyric_cache, delete_cached_lyrics,
    line_key_for,
)
from procutil import (
    find_pids as find_proc_pids, is_running as proc_running,
    process_image_path, terminate_pids,
)
from tracker import Tracker, LogWatcher, UiaWatcher
from audiodev import is_bluetooth_output
from widgets import LyricWindow, SHADOW, PAD_TOP, PAD_BOTTOM, BAR_SPACE
from settings_dialog import SettingsDialog

SERVER_NAME = "BodianDesktopLyrics_v1"
BT_OUTPUT_DELAY = 0.22   # 秒：蓝牙 A2DP 输出延迟自动补偿

logger = logging.getLogger("bodianlyrics")

# ---------------- 全局快捷键 ----------------
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

HOTKEY_TOGGLE = 1
HOTKEY_SETTINGS = 2
HOTKEY_FONT_UP = 3
HOTKEY_FONT_DOWN = 4
HOTKEY_DELAY_DOWN = 5
HOTKEY_DELAY_UP = 6
HOTKEY_LINE_DELAY_DOWN = 7
HOTKEY_LINE_DELAY_UP = 8

HOTKEYS = {
    HOTKEY_TOGGLE: (MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x4C),      # Ctrl+Alt+Shift+L
    HOTKEY_SETTINGS: (MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x4F),    # Ctrl+Alt+Shift+O
    HOTKEY_FONT_UP: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x26),                 # Ctrl+Alt+↑
    HOTKEY_FONT_DOWN: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x28),               # Ctrl+Alt+↓
    HOTKEY_DELAY_DOWN: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x25),              # Ctrl+Alt+←
    HOTKEY_DELAY_UP: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x27),                # Ctrl+Alt+→
    HOTKEY_LINE_DELAY_DOWN: (MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x25),  # Ctrl+Alt+Shift+←
    HOTKEY_LINE_DELAY_UP: (MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, 0x27),    # Ctrl+Alt+Shift+→
}

user32 = ctypes.WinDLL("user32", use_last_error=True)
try:
    user32.SetWindowPos.argtypes = [
        wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT,
    ]
    user32.SetWindowPos.restype = wt.BOOL
except Exception:
    pass


def raise_topmost(widget) -> None:
    """把无边框歌词窗重新放到置顶窗口带的最上面（拖到任务栏区域时也能盖住任务栏、可继续拖动）"""
    try:
        hwnd = int(widget.winId())
        user32.SetWindowPos(
            wt.HWND(hwnd), wt.HWND(-1), 0, 0, 0, 0,
            0x0001 | 0x0002 | 0x0010,   # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
        )
    except Exception:
        pass


def resource_path(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


# ---------------- 开机自启 & 自动打开波点音乐 ----------------
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "BodianDesktopLyrics"
WATCHDOG_RUN_VALUE = "BodianLyricsWatch"
BODIAN_PROCESS = "bodian_pc.exe"
WATCHDOG_PROCESS = "波点歌词守护.exe"


def _startup_command() -> str:
    """注册表 Run 里写入的命令行（打包后是 exe 本身；源码运行时是 pythonw + main.py）"""
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}"'
    return f'"{os.path.abspath(sys.executable)}" "{os.path.abspath(__file__)}"'


def _write_autostart_registry(enabled: bool) -> bool:
    """开/关 当前用户的开机自启（HKCU\\...\\Run\\BodianDesktopLyrics）"""
    try:
        import winreg
    except Exception:
        return False
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ, _startup_command())
            else:
                try:
                    winreg.DeleteValue(k, RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        logger.exception("autostart registry failed")
        return False


def watchdog_exe_path() -> str:
    """守护程序与歌词程序放在同一目录"""
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(os.path.abspath(sys.executable)), WATCHDOG_PROCESS)
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), WATCHDOG_PROCESS)


def _write_watchdog_registry(enabled: bool) -> bool:
    """开/关 波点歌词守护 的登录自启（HKCU\\...\\Run\\BodianLyricsWatch）"""
    try:
        import winreg
    except Exception:
        return False
    exe = watchdog_exe_path()
    if enabled and not os.path.exists(exe):
        logger.warning("watchdog exe missing, skip registry: %s", exe)
        return False
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as k:
            if enabled:
                winreg.SetValueEx(k, WATCHDOG_RUN_VALUE, 0, winreg.REG_SZ, f'"{exe}"')
            else:
                try:
                    winreg.DeleteValue(k, WATCHDOG_RUN_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        logger.exception("watchdog registry failed")
        return False


def _watchdog_pids() -> list[int]:
    try:
        return find_proc_pids(WATCHDOG_PROCESS)
    except Exception:
        return []


def _iter_bodian_procs():
    try:
        for pid in find_proc_pids(BODIAN_PROCESS):
            exe = process_image_path(pid)
            if exe:
                yield exe
    except Exception:
        return


def is_bodian_running() -> bool:
    try:
        return proc_running(BODIAN_PROCESS)
    except Exception:
        return False


def find_bodian_exe(cfg: dict | None = None) -> str | None:
    """找波点音乐的可执行文件：正在运行的进程 → 配置缓存 → 常见路径 → 卸载注册表"""
    for exe in _iter_bodian_procs():
        if exe and os.path.exists(exe):
            return exe
    cands = []
    if cfg and isinstance(cfg.get("bodian_exe"), str) and cfg["bodian_exe"]:
        cands.append(cfg["bodian_exe"])
    cands.append(r"F:\bodian\bodian_pc.exe")
    for c in cands:
        if c and os.path.exists(c):
            return c
    # 注册表卸载项里找 DisplayName 含“波点”的安装位置
    try:
        import winreg
        base = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(root, base) as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        try:
                            with winreg.OpenKey(k, winreg.EnumKey(k, i)) as sk:
                                try:
                                    dn = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                                except Exception:
                                    continue
                                if "波点" not in dn and "bodian" not in dn.lower():
                                    continue
                                for vn in ("DisplayIcon", "InstallLocation", "UninstallString"):
                                    try:
                                        v = str(winreg.QueryValueEx(sk, vn)[0]).strip()
                                    except Exception:
                                        continue
                                    p = v.split(",")[0].strip().strip('"')
                                    if os.path.isdir(p):
                                        p = os.path.join(p, BODIAN_PROCESS)
                                    if os.path.isfile(p) and p.lower().endswith(".exe") \
                                            and os.path.basename(p).lower() == BODIAN_PROCESS:
                                        return p
                        except Exception:
                            continue
            except Exception:
                continue
    except Exception:
        pass
    return None


def launch_bodian_process(exe: str) -> bool:
    """独立启动波点音乐（不随本程序退出）"""
    try:
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([exe], cwd=os.path.dirname(exe) or None, close_fds=True,
                         creationflags=flags)
        return True
    except Exception:
        logger.exception("launch bodian failed")
        return False


def setup_logging() -> None:
    try:
        ensure_dirs()
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        h = RotatingFileHandler(APP_LOG_PATH, maxBytes=400_000, backupCount=1, encoding="utf-8")
        h.setFormatter(fmt)
        logger.addHandler(h)
        logger.setLevel(logging.INFO)
    except Exception:
        pass


class HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def nativeEventFilter(self, eventType, message):
        try:
            et = bytes(eventType)
            if et in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = wt.MSG.from_address(int(message))
                if msg.message == 0x0312:  # WM_HOTKEY
                    hid = int(msg.wParam)
                    QTimer.singleShot(0, lambda h=hid: self.callback(h))
        except Exception:
            pass
        return False, 0


class Controller:
    def __init__(self, app: QApplication):
        self.app = app
        self.cfg = load_config()
        # 缓存只给当前正在播放的歌用；每次启动先清掉上次崩溃/强杀残留的缓存
        clear_lyric_cache()
        self.tracker = Tracker()

        # ---- 窗口 ----
        self.window = LyricWindow(self)
        _p = self._default_position()
        self.window.move(_p)
        if self.cfg.get("pos") and [int(_p.x()), int(_p.y())] != list(self.cfg["pos"]):
            self.cfg["pos"] = [int(_p.x()), int(_p.y())]   # 超出屏幕的旧位置收回后写回
            save_config(self.cfg)
        self.user_visible = True
        self._osd_text: str | None = None
        self._osd_until = 0.0

        # ---- 歌词状态 ----
        self._last_serial = -1
        self._lyric_state = "none"     # none | loading | ok | fail
        self._lyrics: Lyrics | None = None
        self._lyric_key: tuple | None = None      # (rid, 歌名)：换歌元数据补全时不重复加载同一首
        self._line_idx: int | None = None         # 当前显示的歌词句下标（每句延迟修正用）
        self._last_settings_line_idx: int | None = -2
        # 后台取歌词结果只保留一份，用锁交接，避免历史结果/旧歌词常驻内存
        self._pending_lock = threading.Lock()
        self._pending_lyric: tuple[tuple, FetchResult, dict] | None = None
        # 当前歌曲的磁盘缓存与写盘许可：切歌/放完/退出时 clear 事件并删文件
        self._active_cache_event: threading.Event | None = None
        self._song_cache_track: dict | None = None
        self._cache_deleted_key: tuple | None = None
        self._cache_live_seen = False
        self._last_completed = 0

        # ---- 设置窗口 ----
        self.settings_dialog: SettingsDialog | None = None

        # ---- 托盘 ----
        self._tray = self._create_tray()

        # ---- 快捷键 ----
        self._hotkey_filter = HotkeyFilter(self.on_hotkey)
        self.app.installNativeEventFilter(self._hotkey_filter)
        self._registered: list[int] = []
        self._register_hotkeys()

        # ---- 单实例服务：再次启动 = 显示/隐藏切换 ----
        self._server = QLocalServer()
        try:
            QLocalServer.removeServer(SERVER_NAME)
            self._server.listen(SERVER_NAME)
            self._server.newConnection.connect(self._on_ipc)
        except Exception:
            logger.exception("local server failed")

        # ---- 后台线程 ----
        self.log_watcher = LogWatcher(self.tracker)
        self.uia_watcher = UiaWatcher(self.tracker)
        self.log_watcher.start()
        self.uia_watcher.start()

        # ---- 定时刷新 ----
        self.timer = QTimer(self.app)
        self.timer.timeout.connect(self.tick)
        self.timer.start(33)
        self._quitting = False

        # ---- 开机自启 / 自动打开波点音乐 / 跟随波点音乐启停 ----
        if self.cfg.get("autostart"):
            _write_autostart_registry(True)   # 每次启动刷新一次路径（exe 被挪动也能对上）
        if self.cfg.get("launch_bodian"):
            QTimer.singleShot(700, self._maybe_launch_bodian)
        self._sync_watchdog()

        # 首次显示
        self._show_initial()

    # ---------------- 位置 ----------------
    def _vertical_content_insets(self) -> tuple[int, int]:
        """歌词内容上下到窗口边缘的距离（不含透明阴影留白）"""
        top = SHADOW + PAD_TOP
        bottom = SHADOW + PAD_BOTTOM
        if self.cfg.get("show_progress", True) and int(self.cfg.get("bg_alpha", 0)) >= 2:
            bottom = max(0, bottom - BAR_SPACE)
        return top, bottom

    def _fit_point_to_screen(self, x: int, y: int) -> QPoint:
        """允许把歌词放到屏幕任意位置（包括上下左右最边上和任务栏区域）。

        · 横向：窗口中心可以贴到屏幕左右边缘，歌词能一直拖到左右最边上；
        · 纵向：只把“文字内容”限制在屏幕上下边缘内，窗口的透明留白可以伸到屏幕外，
          这样文字本身能贴住屏幕上/下最边上，又不会把文字整块拖丢；
        · 始终以窗口中心所在的屏幕为准，多屏时也能跨屏放置。
        """
        w, h = self.window.width(), self.window.height()
        screens = QGuiApplication.screens()
        if not screens:
            return QPoint(int(x), int(y))

        cx = x + w / 2.0
        cy = y + h / 2.0
        target = None
        for s in screens:
            if s.geometry().contains(int(round(cx)), int(round(cy))):
                target = s
                break
        if target is None:
            def _dist(sg):
                dx = max(sg.left() - cx, 0.0, cx - sg.right())
                dy = max(sg.top() - cy, 0.0, cy - sg.bottom())
                return dx * dx + dy * dy
            target = min(screens, key=lambda s: _dist(s.geometry()))

        sg = target.geometry()          # 整块屏幕（不是 availableGeometry，底部任务栏区域也能放）
        top_inset, bottom_inset = self._vertical_content_insets()
        min_x = sg.left() - w / 2.0
        max_x = sg.right() - w / 2.0
        min_y = sg.top() - top_inset
        max_y = sg.bottom() - h + bottom_inset
        if max_y < min_y:
            max_y = min_y
        nx = int(round(max(min_x, min(float(x), max_x))))
        ny = int(round(max(min_y, min(float(y), max_y))))
        return QPoint(nx, ny)

    def _default_position(self) -> QPoint:
        w = max(self.window.width(), int(self.cfg.get("width", 780)))
        h = self.window.height()
        pos = self.cfg.get("pos")
        if pos:
            return self._fit_point_to_screen(int(pos[0]), int(pos[1]))
        sg = QGuiApplication.primaryScreen().availableGeometry()
        return QPoint(sg.x() + (sg.width() - w) // 2, sg.y() + sg.height() - h - 48)

    def _clamp_position(self) -> None:
        p = self.window.pos()
        q = self._fit_point_to_screen(p.x(), p.y())
        if q != p:
            self.window.move(q)
        raise_topmost(self.window)

    def on_window_moved(self, pos: QPoint) -> None:
        p = self._fit_point_to_screen(int(pos.x()), int(pos.y()))
        if p != pos:
            self.window.move(p)
        raise_topmost(self.window)      # 贴近/压到任务栏边时仍保持在最上层，方便再次拖动
        self.cfg["pos"] = [int(p.x()), int(p.y())]
        save_config(self.cfg)

    def reset_position(self) -> None:
        self.cfg["pos"] = None
        save_config(self.cfg)
        self.window.move(self._default_position())
        self.window.raise_()

    # ---------------- 显示 / 隐藏 ----------------
    def _show_initial(self) -> None:
        if self.user_visible:
            self.window.setWindowOpacity(0.0)
            self.window.show()
            self.window.raise_()
            raise_topmost(self.window)
            self.window._fade_to(self.window._opacity_target, then_hide=False)

    def _set_window_visible(self, visible: bool) -> None:
        self.user_visible = bool(visible)
        if self.user_visible:
            if not self.window.isVisible():
                self.window.setWindowOpacity(0.0)
                self.window.show()
            self.window.raise_()
            raise_topmost(self.window)
            self.window._fade_to(self.window._opacity_target, then_hide=False)
        else:
            self.window._fade_to(0.0, then_hide=True)
        self._sync_tray_text()

    def toggle_visible(self) -> None:
        self._set_window_visible(not self.user_visible)

    # ---------------- 配置 ----------------
    def update_config(self, **kw) -> None:
        self.cfg.update(kw)
        _clamp(self.cfg)
        save_config(self.cfg)
        self._apply_config()

    def _apply_config(self) -> None:
        self.window._relayout()
        self.window._apply_opacity()
        self._clamp_position()
        self.window.update()

    def set_theme(self, name: str) -> None:
        apply_theme(self.cfg, name)
        save_config(self.cfg)
        self._apply_config()

    def adjust_font(self, delta: int) -> None:
        lo, hi = LIMITS["font_size"]
        v = max(lo, min(hi, int(self.cfg.get("font_size", 38)) + int(delta)))
        if v != self.cfg.get("font_size"):
            self.update_config(font_size=v)
            self._show_osd(f"字号 {v}")
            if self._settings_visible():
                self.settings_dialog.refresh()

    def adjust_delay(self, delta: float) -> None:
        """全局歌词延迟：正数 = 歌词整体晚出现，负数 = 歌词整体提前。"""
        lo, hi = LIMITS["delay"]
        v = round(max(lo, min(hi, float(self.cfg.get("delay", 0.0)) + float(delta))), 1)
        self.update_config(delay=v)
        self._show_osd(f"歌词延迟 {v:+.1f} s")
        if self._settings_visible():
            self.settings_dialog.refresh()

    # ---------------- 单句延迟修正（按歌曲保存） ----------------
    def _song_delay_key(self, track: dict | None) -> str | None:
        if not track:
            return None
        rid = track.get("rid")
        if rid:
            try:
                return f"rid:{int(rid)}"
            except (TypeError, ValueError):
                pass
        name = str(track.get("name") or "").strip().lower()
        artist = str(track.get("artist") or "").strip().lower()
        if not name:
            return None
        return f"meta:{name}|{artist}"

    def _song_line_delay_map(self, song_key: str | None) -> dict:
        if not song_key:
            return {}
        maps = self.cfg.get("line_delays")
        if not isinstance(maps, dict):
            return {}
        m = maps.get(song_key)
        return m if isinstance(m, dict) else {}

    def _apply_song_line_delays(self, song_key: str | None = None) -> None:
        lyr = self._lyrics
        if lyr is None:
            return
        if song_key is None:
            song_key = self._song_delay_key(self.tracker.track)
        try:
            lyr.apply_offsets(self._song_line_delay_map(song_key), limit=LINE_DELAY_LIMIT)
        except Exception:
            logger.exception("apply line delays failed")

    def current_line_delay_info(self) -> dict:
        """返回当前显示歌词句的文本与单句延迟（供设置窗口显示）。"""
        lyr = self._lyrics
        idx = self._line_idx
        track = self.tracker.track
        if lyr is None or idx is None or idx < 0 or idx >= len(lyr.lines) or not track:
            return {"available": False, "text": "", "delay": 0.0}
        ln = lyr.lines[idx]
        lkey = line_key_for(lyr.lines, idx)
        smap = self._song_line_delay_map(self._song_delay_key(track))
        try:
            delay = float(smap.get(lkey, ln.offset) or 0.0)
        except (TypeError, ValueError):
            delay = 0.0
        return {"available": True, "text": ln.text, "delay": round(delay, 2)}

    def _refresh_line_delay_settings(self) -> None:
        dlg = self.settings_dialog
        if dlg is None:
            return
        try:
            if dlg.isVisible():
                dlg.refresh_line_delay()
        except RuntimeError:
            self.settings_dialog = None
        except Exception:
            pass

    def adjust_line_delay(self, delta: float) -> None:
        """微调当前显示的这一句歌词延迟（正数=本句晚出现），按歌曲自动保存。"""
        lyr = self._lyrics
        idx = self._line_idx
        track = self.tracker.track
        if lyr is None or idx is None or idx < 0 or idx >= len(lyr.lines) or not track:
            self._show_osd("当前没有可调的歌词句")
            self._refresh_line_delay_settings()
            return
        song_key = self._song_delay_key(track)
        if not song_key:
            self._show_osd("当前没有可调的歌词句")
            return
        lines = lyr.lines
        ln = lines[idx]
        lkey = line_key_for(lines, idx)
        maps = self.cfg.get("line_delays")
        if not isinstance(maps, dict):
            maps = {}
            self.cfg["line_delays"] = maps
        smap = maps.get(song_key)
        if not isinstance(smap, dict):
            smap = {}
        try:
            cur = float(smap.get(lkey, 0.0) or 0.0)
        except (TypeError, ValueError):
            cur = 0.0
        new_off = max(-LINE_DELAY_LIMIT, min(LINE_DELAY_LIMIT, round(cur + float(delta), 2)))
        new_eff = ln.t + new_off
        # 不越过相邻句，保证按顺序翻句
        if idx > 0:
            prev_eff = lines[idx - 1].start
            if new_eff < prev_eff + 0.05:
                new_eff = prev_eff + 0.05
        if idx + 1 < len(lines):
            next_eff = lines[idx + 1].start
            if new_eff > next_eff - 0.05:
                new_eff = next_eff - 0.05
        new_off = round(max(-LINE_DELAY_LIMIT, min(LINE_DELAY_LIMIT, new_eff - ln.t)), 2)
        if abs(new_off) < 0.005:
            new_off = 0.0
        if abs(new_off - cur) > 1e-6:
            if new_off == 0.0:
                smap.pop(lkey, None)
            else:
                smap[lkey] = new_off
            if smap:
                maps[song_key] = smap
            else:
                maps.pop(song_key, None)
            save_config(self.cfg)
            self._apply_song_line_delays(song_key)
        self._show_osd(f"本句延迟 {new_off:+.1f} s")
        self._refresh_line_delay_settings()

    def reset_line_delay(self) -> None:
        """把当前句的手动延迟修正恢复为 0。"""
        lyr = self._lyrics
        idx = self._line_idx
        track = self.tracker.track
        if lyr is None or idx is None or idx < 0 or idx >= len(lyr.lines) or not track:
            self._show_osd("当前没有可调的歌词句")
            self._refresh_line_delay_settings()
            return
        song_key = self._song_delay_key(track)
        lkey = line_key_for(lyr.lines, idx)
        maps = self.cfg.get("line_delays")
        if isinstance(maps, dict):
            smap = maps.get(song_key) if song_key else None
            if isinstance(smap, dict) and smap.pop(lkey, None) is not None:
                if not smap:
                    maps.pop(song_key, None)
                save_config(self.cfg)
                self._apply_song_line_delays(song_key)
        self._show_osd("本句延迟 +0.0 s")
        self._refresh_line_delay_settings()

    def _show_osd(self, text: str) -> None:
        self._osd_text = text
        self._osd_until = time.monotonic() + 1.4

    def set_locked(self, locked: bool, from_dialog: bool = False) -> None:
        self.cfg["locked"] = bool(locked)
        save_config(self.cfg)
        self.window.apply_lock(bool(locked))
        if not from_dialog and self._settings_visible():
            self.settings_dialog.refresh()
        if locked:
            self._show_osd("已锁定歌词（鼠标穿透）\nCtrl+Alt+Shift+L 可隐藏，托盘菜单可解锁")

    def reset_config(self) -> None:
        reset_defaults(self.cfg)
        self.cfg["pos"] = None
        save_config(self.cfg)
        self.window.apply_lock(bool(self.cfg.get("locked")))
        self._apply_config()
        self.window.move(self._default_position())
        self.window.raise_()
        self._sync_autostart_registry()
        self._sync_watchdog()
        self._apply_song_line_delays()
        self._refresh_settings()

    # ---------------- 开机自启、启动时打开波点、跟随波点启停 ----------------
    def _settings_visible(self) -> bool:
        dlg = self.settings_dialog
        if dlg is None:
            return False
        try:
            return dlg.isVisible()
        except RuntimeError:
            self.settings_dialog = None
            return False

    def _refresh_settings(self) -> None:
        try:
            dlg = self.settings_dialog
            if dlg is not None and dlg.isVisible():
                dlg.refresh()
        except Exception:
            pass

    def _sync_autostart_registry(self) -> None:
        _write_autostart_registry(bool(self.cfg.get("autostart")))

    def set_autostart(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if bool(self.cfg.get("autostart")) == enabled:
            return
        self.cfg["autostart"] = enabled
        save_config(self.cfg)
        self._sync_autostart_registry()
        self._refresh_settings()

    def set_launch_bodian(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.cfg["launch_bodian"] = enabled
        auto_boot = False
        if enabled and not self.cfg.get("autostart"):
            # 想“开机自动打开波点音乐”，歌词程序本身也得开机自启
            self.cfg["autostart"] = True
            auto_boot = True
        save_config(self.cfg)
        if auto_boot:
            self._sync_autostart_registry()
        self._refresh_settings()

    # ---- 跟随波点音乐启停（由后台“波点歌词守护.exe”检测进程） ----
    def _sync_watchdog(self) -> None:
        enabled = bool(self.cfg.get("follow_bodian", True))
        _write_watchdog_registry(enabled)
        if enabled:
            self._ensure_watchdog_running()
        else:
            self._stop_watchdog()

    def _ensure_watchdog_running(self) -> bool:
        try:
            if _watchdog_pids():
                return True
            exe = watchdog_exe_path()
            if not os.path.exists(exe):
                logger.warning("watchdog exe not found: %s", exe)
                return False
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            subprocess.Popen([exe], cwd=os.path.dirname(exe), close_fds=True, creationflags=flags)
            logger.info("started watchdog: %s", exe)
            return True
        except Exception:
            logger.exception("start watchdog failed")
            return False

    def _stop_watchdog(self) -> None:
        try:
            pids = _watchdog_pids()
            if pids:
                terminate_pids(pids)
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    left = _watchdog_pids()
                    if not left:
                        break
                    time.sleep(0.05)
                left = _watchdog_pids()
                if left:
                    terminate_pids(left)
            logger.info("stopped watchdog (%d procs)", len(pids))
        except Exception:
            logger.exception("stop watchdog failed")

    def set_follow_bodian(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if bool(self.cfg.get("follow_bodian", True)) == enabled:
            # 状态没变也刷新一次（比如守护 exe 换了位置/被关掉了）
            self._sync_watchdog()
            return
        self.cfg["follow_bodian"] = enabled
        save_config(self.cfg)
        self._sync_watchdog()
        self._show_osd("已开启：跟随波点音乐启停" if enabled else "已关闭：跟随波点音乐启停")
        self._refresh_settings()

    def _maybe_launch_bodian(self) -> None:
        if not self.cfg.get("launch_bodian"):
            return
        try:
            self.launch_bodian()
        except Exception:
            logger.exception("maybe launch bodian failed")

    def launch_bodian(self, force: bool = False) -> bool:
        """波点音乐没在运行就把它打开（force=True 时忽略“已在运行”判断）"""
        if not force and is_bodian_running():
            return False
        exe = find_bodian_exe(self.cfg)
        if not exe:
            logger.warning("bodian exe not found, skip auto launch")
            return False
        if self.cfg.get("bodian_exe") != exe:
            self.cfg["bodian_exe"] = exe
            save_config(self.cfg)
        ok = launch_bodian_process(exe)
        if ok:
            logger.info("auto launched bodian: %s", exe)
        return ok

    # ---------------- 设置窗口 ----------------
    def _on_settings_destroyed(self, *_args) -> None:
        self.settings_dialog = None
        try:
            gc.collect()   # 设置窗口关闭后回收字体枚举/控件产生的 Python 对象
        except Exception:
            pass

    def open_settings(self) -> None:
        dlg = self.settings_dialog
        if dlg is None:
            dlg = SettingsDialog(self)
            self.settings_dialog = dlg
            dlg.destroyed.connect(self._on_settings_destroyed)
        try:
            dlg.refresh()
            sg = QGuiApplication.primaryScreen().availableGeometry()
            dlg.adjustSize()
            dlg.move(sg.x() + (sg.width() - dlg.width()) // 2, sg.y() + max(30, (sg.height() - dlg.height()) // 2 - 20))
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        except RuntimeError:
            self.settings_dialog = None
            self.open_settings()

    # ---------------- 托盘 ----------------
    def _create_tray(self) -> QSystemTrayIcon:
        icon_path = resource_path(os.path.join("assets", "icon.ico"))
        tray = QSystemTrayIcon(QIcon(icon_path) if os.path.exists(icon_path) else QIcon(), self.app)
        self.tray = tray
        tray.setToolTip(APP_TITLE)
        menu = QMenu()
        menu.setStyleSheet(
            "QMenu { background: #1B1D24; color: #E6EAF2; border: 1px solid #2C313D;"
            " padding: 6px; font-family: 'Microsoft YaHei UI'; font-size: 13px; }"
            "QMenu::item { padding: 7px 26px 7px 16px; border-radius: 6px; }"
            "QMenu::item:selected { background: #2E3546; }"
            "QMenu::separator { height: 1px; background: #2C313D; margin: 6px 10px; }"
        )
        self.act_toggle = menu.addAction("隐藏歌词")
        self.act_toggle.triggered.connect(self.toggle_visible)
        act_settings = menu.addAction("设置…")
        act_settings.triggered.connect(self.open_settings)
        self.act_lock = menu.addAction("锁定歌词（鼠标穿透）")
        self.act_lock.setCheckable(True)
        self.act_lock.triggered.connect(lambda checked: self.set_locked(bool(checked)))
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self.quit_app)
        menu.aboutToShow.connect(self._sync_tray_text)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_menu = menu
        return tray

    def _sync_tray_text(self) -> None:
        try:
            self.act_toggle.setText("隐藏歌词" if self.user_visible else "显示歌词")
            self.act_lock.setChecked(bool(self.cfg.get("locked")))
        except Exception:
            pass

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.toggle_visible()

    # ---------------- 快捷键 ----------------
    def _register_hotkeys(self) -> None:
        for hid, (mods, vk) in HOTKEYS.items():
            try:
                ok = user32.RegisterHotKey(None, hid, mods, vk)
                if ok:
                    self._registered.append(hid)
                else:
                    logger.warning("RegisterHotKey failed id=%s err=%s", hid, ctypes.get_last_error())
            except Exception:
                logger.exception("hotkey register error")

    def _unregister_hotkeys(self) -> None:
        for hid in self._registered:
            try:
                user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
        self._registered.clear()

    def on_hotkey(self, hid: int) -> None:
        if hid == HOTKEY_TOGGLE:
            self.toggle_visible()
        elif hid == HOTKEY_SETTINGS:
            self.open_settings()
        elif hid == HOTKEY_FONT_UP:
            self.adjust_font(2)
        elif hid == HOTKEY_FONT_DOWN:
            self.adjust_font(-2)
        elif hid == HOTKEY_DELAY_DOWN:
            self.adjust_delay(-0.1)
        elif hid == HOTKEY_DELAY_UP:
            self.adjust_delay(0.1)
        elif hid == HOTKEY_LINE_DELAY_DOWN:
            self.adjust_line_delay(-0.1)
        elif hid == HOTKEY_LINE_DELAY_UP:
            self.adjust_line_delay(0.1)

    # ---------------- 单实例 IPC ----------------
    def _on_ipc(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            try:
                sock.waitForReadyRead(150)
                data = bytes(sock.readAll())
                if b"quit" in data:
                    # 守护程序在波点音乐关闭后发来 quit → 优雅退出
                    QTimer.singleShot(0, self.quit_app)
                elif b"toggle" in data:
                    self.toggle_visible()
            except Exception:
                pass
            finally:
                try:
                    sock.disconnectFromServer()
                except Exception:
                    pass

    # ---------------- 歌词加载 / 缓存清理 ----------------
    def _cancel_cache_write(self) -> None:
        ev = self._active_cache_event
        if ev is not None:
            ev.clear()

    def _drop_song_cache(self, track: dict | None = None) -> None:
        t = track if track is not None else self._song_cache_track
        if t:
            delete_cached_lyrics(
                t.get("rid"), str(t.get("name") or ""), str(t.get("artist") or ""),
            )

    def _finish_song_cache(self, key: tuple | None) -> None:
        """歌曲放完/波点音乐退出：停掉写盘许可并删掉当前歌曲缓存"""
        self._cancel_cache_write()
        self._drop_song_cache()
        self._cache_deleted_key = key

    def _take_pending_lyric(self) -> FetchResult | None:
        stale_track = None
        res = None
        with self._pending_lock:
            pending = self._pending_lyric
            self._pending_lyric = None
            if pending is not None:
                pkey, pres, ptrack = pending
                if pkey == self._lyric_key and self._lyric_state == "loading":
                    res = pres
                else:
                    stale_track = ptrack
        if stale_track is not None:
            delete_cached_lyrics(
                stale_track.get("rid"),
                str(stale_track.get("name") or ""),
                str(stale_track.get("artist") or ""),
            )
        return res

    def _start_lyric_fetch(self, key: tuple, track: dict) -> None:
        evt = threading.Event()
        evt.set()
        self._active_cache_event = evt

        def work():
            try:
                res = fetch_lyrics(
                    track.get("rid"),
                    track.get("name", ""),
                    track.get("artist", ""),
                    float(track.get("duration") or 0),
                    cache_ok=evt.is_set,
                )
            except Exception:
                logger.exception("fetch lyrics failed")
                res = FetchResult("none")
            stale = None
            with self._pending_lock:
                if self._lyric_key == key:
                    self._pending_lyric = (key, res, dict(track))
                else:
                    stale = dict(track)
            if stale is not None:
                # 结果回来时已经切歌/退出了：不保留，也别留下旧歌缓存
                delete_cached_lyrics(
                    stale.get("rid"),
                    str(stale.get("name") or ""),
                    str(stale.get("artist") or ""),
                )

        threading.Thread(target=work, daemon=True, name="LyricFetch").start()

    # ---------------- 主循环 ----------------
    def tick(self) -> None:
        try:
            self._tick()
        except Exception:
            logger.exception("tick error")

    def _tick(self) -> None:
        tr = self.tracker
        serial = tr.serial
        track = tr.track
        alive = tr.app_alive
        key = None
        if track and track.get("name"):
            key = (track.get("rid"), str(track.get("name") or "").strip())
        if serial != self._last_serial:
            self._last_serial = serial
            if key != self._lyric_key:
                # 切歌：先停掉旧歌的缓存写盘许可并删除旧缓存，再异步加载新歌；
                # 同一首歌的元数据补全（换歌日志先到、歌手/时长后到）不重复请求
                self._cancel_cache_write()
                self._drop_song_cache()
                try:
                    self.window.clear_caches()
                except Exception:
                    pass
                with self._pending_lock:
                    self._lyric_key = key
                    self._pending_lyric = None
                self._lyrics = None
                self._line_idx = None
                self._last_settings_line_idx = -2
                self._cache_deleted_key = None
                self._cache_live_seen = False
                if key is not None:
                    self._lyric_state = "loading"
                    self._song_cache_track = dict(track)
                    self._start_lyric_fetch(key, dict(track))
                else:
                    self._lyric_state = "none"
                    self._song_cache_track = None
            elif track is not None:
                # 同一首歌信息补全：更新用于删缓存的歌名/歌手/rid
                self._song_cache_track = dict(track)

        res = self._take_pending_lyric()
        if res is not None:
            if res.status == "ok" and res.lyrics is not None:
                self._lyrics = res.lyrics
                self._lyric_state = "ok"
                # 应用这首歌之前保存的单句延迟修正
                self._apply_song_line_delays(self._song_delay_key(track))
            else:
                self._lyric_state = "fail"

        raw_pos = tr.position()
        delay = float(self.cfg.get("delay", 0.0))
        # 蓝牙耳机/音箱（A2DP）从电脑到耳朵还有约 0.22s 无线输出延迟，自动补偿；
        # 检测到换回有线/内置扬声器时自动取消补偿。
        bt_delay = BT_OUTPUT_DELAY if is_bluetooth_output() else 0.0
        # 正数 delay = 歌词整体晚出现（把歌词时间线整体后移）
        lyric_pos = raw_pos - delay - bt_delay

        # 缓存清理：放完当前歌（或波点关闭）立即删除该歌缓存
        if key is not None:
            if alive:
                self._cache_live_seen = True
            if tr.completed_serial != self._last_completed:
                self._last_completed = tr.completed_serial
                if tr.last_completed_key == key and (time.monotonic() - tr.last_completed_at) <= 5.0:
                    self._finish_song_cache(key)
            if key != self._cache_deleted_key:
                dur = float(track.get("duration") or 0)
                ended = dur > 0 and raw_pos >= max(0.0, dur - 0.2) and not tr.playing
                if ended or (not alive and self._cache_live_seen):
                    self._finish_song_cache(key)
        else:
            self._last_completed = tr.completed_serial

        cur = ""
        nxt = ""
        cur_sub = ""      # 中外双语时：当前句的中文翻译（显示在下方、字号更小）
        nxt_sub = ""      # 下一句的中文翻译
        sweep = None
        cur_marks = None
        cur_line_pos = None
        cur_line_span = None       # 当前句到下一句之间的实际停留秒数（用于快节奏缩短切换动画）
        song_prog = None
        line_idx: int | None = None

        if not alive:
            cur = "波点音乐未在播放"
            nxt = "打开波点音乐，歌词会自动显示在这里"
        elif track is None:
            cur = "♪"
            nxt = "正在等待歌曲…"
        elif self._lyric_state == "loading":
            cur = track.get("name", "")
            nxt = "歌词加载中…"
        elif self._lyric_state != "ok" or self._lyrics is None:
            cur = "♪ " + track.get("name", "")
            artist = track.get("artist") or ""
            nxt = (artist + " · " if artist else "") + "暂无歌词"
        else:
            lyr = self._lyrics
            idx = lyr.index_at(lyric_pos)
            if idx < 0:
                cur = "♪"
                first = lyr.lines[0]
                nxt = first.text
                nxt_sub = first.sub
            else:
                line_idx = idx
                ln = lyr.lines[idx]
                cur = ln.text
                cur_sub = ln.sub
                if idx + 1 < len(lyr.lines):
                    nx = lyr.lines[idx + 1]
                    nxt = nx.text
                    nxt_sub = nx.sub
                    span = max(0.3, nx.start - ln.start)
                else:
                    nxt = ""
                    nxt_sub = ""
                    span = max(0.3, ln.end - ln.start)
                if span and span > 0.08:
                    cur_line_span = float(span)
                sweep = ln.sweep_at(lyric_pos)
                if ln.marks:
                    cur_marks = ln.marks
                    cur_line_pos = max(0.0, lyric_pos - ln.start)
            dur = float(track.get("duration") or 0)
            song_prog = max(0.0, min(1.0, raw_pos / dur)) if dur > 0 else 0.0
        self._line_idx = line_idx

        if self._osd_text and time.monotonic() < self._osd_until:
            nxt = self._osd_text
            nxt_sub = ""
        elif self._osd_text:
            self._osd_text = None

        if song_prog is None and alive and track:
            dur = float(track.get("duration") or 0)
            if dur > 0:
                song_prog = max(0.0, min(1.0, raw_pos / dur))

        # 当前显示的歌词句变化时，刷新设置窗口里的“本句延迟”
        if self._line_idx != self._last_settings_line_idx:
            self._last_settings_line_idx = self._line_idx
            self._refresh_line_delay_settings()

        # 自动隐藏逻辑
        want_visible = self.user_visible and (alive or not self.cfg.get("auto_hide_idle", False))
        if want_visible and not self.window.isVisible():
            self.window.setWindowOpacity(0.0)
            self.window.show()
            self.window.raise_()
            raise_topmost(self.window)
            self.window._fade_to(self.window._opacity_target, then_hide=False)
        elif not want_visible and self.window.isVisible():
            self.window._fade_to(0.0, then_hide=True)

        self.window.set_content(cur, nxt, sweep, song_prog, cur_sub=cur_sub, nxt_sub=nxt_sub,
                                cur_marks=cur_marks, cur_line_pos=cur_line_pos,
                                line_span=cur_line_span)

    # ---------------- 退出 ----------------
    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        try:
            self.timer.stop()
            self.log_watcher.stop()
            self.uia_watcher.stop()
            # 关闭应用：停掉缓存写盘并删除所有歌词缓存、释放内存里的歌词/字体缓存
            self._cancel_cache_write()
            with self._pending_lock:
                self._pending_lyric = None
                self._lyric_key = None
            self._lyrics = None
            clear_lyric_cache()
            try:
                self.window.clear_caches()
            except Exception:
                pass
            self._unregister_hotkeys()
            try:
                self._server.close()
            except Exception:
                pass
            if self._tray is not None:
                self._tray.hide()
            self.window.hide()
            save_config(self.cfg)
        finally:
            self.app.quit()


def main() -> int:
    setup_logging()

    def _excepthook(et, ev, tb):
        logger.error("UNCAUGHT EXCEPTION", exc_info=(et, ev, tb))

    sys.excepthook = _excepthook
    try:
        os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
    except Exception:
        pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setQuitOnLastWindowClosed(False)
    QPixmapCache.setCacheLimit(1024)   # 限制 Qt 图标/图片缓存，默认 10MB → 1MB
    QLocale.setDefault(QLocale(QLocale.Language.Chinese, QLocale.Country.China))

    # 已有实例在运行 → 发送 toggle 后退出（桌面快捷方式即“开/关”键）
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if sock.waitForConnected(250):
        try:
            sock.write(b"toggle")
            sock.flush()
            sock.waitForBytesWritten(400)
        except Exception:
            pass
        return 0

    controller = Controller(app)

    def on_quit():
        try:
            controller.quit_app()
        except Exception:
            pass
    app.aboutToQuit.connect(on_quit)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())