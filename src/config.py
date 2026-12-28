# -*- coding: utf-8 -*-
"""配置与主题：读写 %APPDATA%\\BodianLyrics\\config.json"""
from __future__ import annotations

import copy
import json
import os

APP_NAME = "BodianLyrics"
APP_TITLE = "波点桌面歌词"

CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LYRIC_CACHE_DIR = os.path.join(CONFIG_DIR, "lyrics")
APP_LOG_PATH = os.path.join(CONFIG_DIR, "app.log")

# 波点音乐日志目录（换歌、播放/暂停、歌曲时长等信息写在这里）
BODIAN_LOG_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "cn.wenyu.bodian", "bodian_pc", "bdlog"
)

# 主题预设：名称 -> 配色（只换文字/高亮/卡片色，不改“背景不透明度”，透明设置由用户自己控制）
THEMES: list[tuple[str, dict]] = [
    ("霜白", {"hl_color": "#FFFFFF", "text_color": "#A9B4C4", "bg_color": "#101318"}),
    ("鎏金", {"hl_color": "#FFD98A", "text_color": "#C4AE8C", "bg_color": "#17130D"}),
    ("樱粉", {"hl_color": "#FF9EC4", "text_color": "#CBA8B8", "bg_color": "#1A1116"}),
    ("极光", {"hl_color": "#6FF2FF", "text_color": "#8FB6C2", "bg_color": "#0C1519"}),
    ("薄荷", {"hl_color": "#8CF5B6", "text_color": "#8FB8A3", "bg_color": "#0D1712"}),
    ("暮紫", {"hl_color": "#C7A6FF", "text_color": "#ACA0C4", "bg_color": "#130F1A"}),
    ("落日", {"hl_color": "#FFA36B", "text_color": "#C2A28C", "bg_color": "#1A120D"}),
]

DEFAULT_CONFIG: dict = {
    "theme": "霜白",
    "font_family": "Microsoft YaHei UI",
    "font_size": 38,
    "bold": True,
    "hl_color": "#FFFFFF",
    "text_color": "#A9B4C4",
    "bg_color": "#101318",
    "bg_alpha": 0,          # 0 = 纯文字模式：卡片底板/投影/进度条全部透明，只显示歌词
    "window_opacity": 100,
    "width": 780,
    "transition_ms": 300,   # 上下句切换动画时长（普通语速；快节奏句仍会自动缩短）
    "show_next": True,
    "show_progress": True,
    "delay": 0.0,           # 全局歌词延迟（秒，正数=歌词整体晚出现；负数=整体提前）
    "line_delays": {},      # 按歌曲、按句保存的手动延迟修正（秒，正数=该句晚出现）
    "auto_hide_idle": False,
    "locked": False,
    "autostart": False,      # 开机自动启动「波点桌面歌词」（写入注册表 Run）
    "launch_bodian": False,  # 启动歌词程序时自动打开波点音乐
    "follow_bodian": True,   # 跟随波点音乐启停：打开波点音乐时启动歌词，关闭时自动退出
    "bodian_exe": "",        # 自动探测到的波点音乐路径（缓存）
    "pos": None,  # [x, y]
}

# 限制范围
LIMITS = {
    "font_size": (16, 76),
    "bg_alpha": (0, 100),
    "window_opacity": (30, 100),
    "width": (420, 1500),
    "transition_ms": (50, 1000),
    "delay": (-2.0, 2.0),
}

LINE_DELAY_LIMIT = 2.0   # 单句延迟修正范围 ±2.0 秒


def ensure_dirs() -> None:
    """只保证配置目录存在；歌词缓存目录由写入缓存时按需创建（平时不存在，省空间）"""
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
    except OSError:
        pass


def _clamp(cfg: dict) -> dict:
    for k, (lo, hi) in LIMITS.items():
        try:
            v = cfg.get(k, DEFAULT_CONFIG[k])
            v = float(v)
            v = max(lo, min(hi, v))
            if isinstance(DEFAULT_CONFIG[k], int):
                v = int(round(v))
            else:
                v = round(v, 2)
            cfg[k] = v
        except Exception:
            cfg[k] = DEFAULT_CONFIG[k]
    # 颜色合法性
    for k in ("hl_color", "text_color", "bg_color"):
        v = cfg.get(k)
        if not (isinstance(v, str) and len(v) == 7 and v.startswith("#")):
            cfg[k] = DEFAULT_CONFIG[k]
    for k in ("bold", "show_next", "show_progress", "auto_hide_idle", "locked",
              "autostart", "launch_bodian", "follow_bodian"):
        cfg[k] = bool(cfg.get(k, DEFAULT_CONFIG[k]))
    if not isinstance(cfg.get("bodian_exe"), str):
        cfg["bodian_exe"] = ""
    if not isinstance(cfg.get("font_family"), str) or not cfg["font_family"].strip():
        cfg["font_family"] = DEFAULT_CONFIG["font_family"]
    pos = cfg.get("pos")
    if not (isinstance(pos, (list, tuple)) and len(pos) == 2 and all(isinstance(x, (int, float)) for x in pos)):
        cfg["pos"] = None
    else:
        cfg["pos"] = [int(pos[0]), int(pos[1])]
    # 单句延迟修正：{歌曲键: {句键: 秒}}；清理无效项与 0 值，避免配置膨胀
    raw_ld = cfg.get("line_delays")
    clean_ld: dict = {}
    if isinstance(raw_ld, dict):
        for song_key, line_map in raw_ld.items():
            if not isinstance(song_key, str) or not isinstance(line_map, dict):
                continue
            clean_lines: dict = {}
            for line_key, val in line_map.items():
                try:
                    v = float(val)
                except (TypeError, ValueError):
                    continue
                v = round(max(-LINE_DELAY_LIMIT, min(LINE_DELAY_LIMIT, v)), 2)
                if abs(v) >= 0.01:
                    clean_lines[str(line_key)[:160]] = v
            if clean_lines:
                clean_ld[song_key[:200]] = clean_lines
    cfg["line_delays"] = clean_ld
    return cfg


def load_config() -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k in DEFAULT_CONFIG:
                if k in data:
                    cfg[k] = data[k]
    except Exception:
        pass
    return _clamp(cfg)


def save_config(cfg: dict) -> None:
    ensure_dirs()
    try:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:
        pass


def apply_theme(cfg: dict, theme_name: str) -> None:
    for name, colors in THEMES:
        if name == theme_name:
            cfg.update(colors)
            cfg["theme"] = name
            return


def reset_defaults(cfg: dict) -> None:
    pos = cfg.get("pos")
    cfg.clear()
    cfg.update(copy.deepcopy(DEFAULT_CONFIG))
    cfg["pos"] = pos