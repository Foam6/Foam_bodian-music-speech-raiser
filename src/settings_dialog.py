# -*- coding: utf-8 -*-
"""设置窗口：字体、颜色、透明度、延迟……全部实时生效"""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout,
)

from config import THEMES

# 不用 QFontComboBox：它会枚举系统全部字体，把大量字体文件载入内存（实测常驻 +40MB）。
# 这里只列常用中文字体，同时允许手动输入任意已安装字体名。
COMMON_FONTS = [
    "Microsoft YaHei UI", "Microsoft YaHei", "微软雅黑", "SimHei", "黑体",
    "SimSun", "宋体", "KaiTi", "楷体", "FangSong", "仿宋", "DengXian", "等线",
    "Noto Sans SC", "Source Han Sans SC", "Segoe UI", "Arial",
]

DIALOG_QSS = """
QDialog { background-color: #15171D; }
QLabel { color: #C7CFDB; font-family: 'Microsoft YaHei UI'; font-size: 13px; background: transparent; }
QLabel#sectionTitle { color: #8C97AA; font-size: 12px; font-weight: 600; }
QLabel#hint { color: #6F7A8D; font-size: 11px; }
QFrame#section { background-color: #1B1E26; border: 1px solid #262B36; border-radius: 14px; }
QComboBox { background:#232733; color:#E8ECF3; border:1px solid #303647; border-radius:8px; padding:6px 10px; min-height: 22px; font-size: 13px; }
QComboBox:hover { border-color:#4A5468; }
QComboBox::drop-down { border:none; width: 26px; }
QComboBox QAbstractItemView { background:#1F2330; color:#E8ECF3; selection-background-color:#2E3850; border:1px solid #303647; outline: none; }
QCheckBox { color:#C7CFDB; spacing: 8px; font-size: 13px; }
QCheckBox::indicator { width:16px; height:16px; border-radius:5px; border:1px solid #3A4254; background:#20242E; }
QCheckBox::indicator:checked { background:#5B8CFF; border-color:#5B8CFF; }
QSlider { min-height: 22px; }
QSlider::groove:horizontal { height: 4px; background:#2A2F3D; border-radius:2px; }
QSlider::sub-page:horizontal { background:#5B8CFF; border-radius:2px; }
QSlider::handle:horizontal { width:14px; height:14px; margin:-5px 0; border-radius:7px; background:#FFFFFF; border: 2px solid #5B8CFF; }
QPushButton { background:#242938; color:#DCE3EF; border:1px solid #333A4B; border-radius:9px; padding:6px 14px; font-size:13px; }
QPushButton:hover { background:#2B3144; border-color:#46506A; }
QPushButton#primary { background:#4F7DFF; border:none; color:white; font-weight:600; padding:8px 26px; }
QPushButton#primary:hover { background:#6390FF; }
QPushButton#ghost { background:transparent; border:1px solid #333A4B; color:#9AA6BA; padding:8px 16px; }
QPushButton#ghost:hover { background:#222736; }
"""


def _contrast_text(hex_color: str) -> str:
    try:
        c = QColor(hex_color)
        lum = 0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF()
        return "#111418" if lum > 0.62 else "#FFFFFF"
    except Exception:
        return "#FFFFFF"


class SettingsDialog(QDialog):
    def __init__(self, controller):
        super().__init__(None, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.ctl = controller
        self._loading = False
        self.setWindowTitle("波点桌面歌词 · 设置")
        self.setModal(False)
        # 设置窗口关闭即销毁：释放 QFontComboBox 枚举出来的字体列表等内存
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMinimumWidth(568)
        self.setStyleSheet(DIALOG_QSS)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 12, 22, 10)
        root.setSpacing(8)

        # ---------- 主题 ----------
        sec, lay = self._section("主题预设")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.theme_btns: dict[str, QPushButton] = {}
        for name, colors in THEMES:
            b = QPushButton(name)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(34)
            b.clicked.connect(lambda _=False, n=name: self._on_theme(n))
            self.theme_btns[name] = b
            row.addWidget(b, 1)
        lay.addLayout(row)
        root.addWidget(sec)

        # ---------- 字体 ----------
        sec, lay = self._section("字体")
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl = QLabel("字体")
        lbl.setFixedWidth(64)
        row.addWidget(lbl)
        self.font_combo = QComboBox()
        self.font_combo.setEditable(True)
        self.font_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.font_combo.addItems(COMMON_FONTS)
        self.font_combo.setMaxVisibleItems(16)
        self.font_combo.activated.connect(self._on_font_chosen)
        try:
            self.font_combo.lineEdit().editingFinished.connect(self._on_font_edited)
        except Exception:
            pass
        row.addWidget(self.font_combo, 1)
        lay.addLayout(row)

        row = QHBoxLayout()
        row.setSpacing(10)
        lbl = QLabel("字号")
        lbl.setFixedWidth(64)
        row.addWidget(lbl)
        self.sl_font = QSlider(Qt.Orientation.Horizontal)
        self.sl_font.setRange(16, 76)
        self.sl_font.valueChanged.connect(self._on_font_size)
        row.addWidget(self.sl_font, 1)
        self.lb_font = QLabel("38")
        self.lb_font.setFixedWidth(40)
        self.lb_font.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.lb_font)
        self.cb_bold = QCheckBox("粗体")
        self.cb_bold.toggled.connect(lambda v: self._set(bold=bool(v)))
        row.addWidget(self.cb_bold)
        lay.addLayout(row)
        root.addWidget(sec)

        # ---------- 颜色 ----------
        sec, lay = self._section("颜色")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        self.swatches: dict[str, QPushButton] = {}
        color_items = [
            ("hl_color", "已唱高亮色"),
            ("text_color", "未唱文字色"),
            ("bg_color", "卡片背景色"),
        ]
        for col, (key, title) in enumerate(color_items):
            lb = QLabel(title)
            lb.setStyleSheet("color:#8C97AA; font-size:12px;")
            grid.addWidget(lb, 0, col)
            b = QPushButton("#000000")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(34)
            b.clicked.connect(lambda _=False, k=key, t=title: self._pick_color(k, t))
            self.swatches[key] = b
            grid.addWidget(b, 1, col)
        lay.addLayout(grid)
        root.addWidget(sec)

        # ---------- 透明度与尺寸 ----------
        sec, lay = self._section("外观")
        self.sl_bg, self.lb_bg = self._slider_row(lay, "背景不透明度", 0, 100, "%",
                                                 lambda v: self._set(bg_alpha=int(v)))
        self.sl_win, self.lb_win = self._slider_row(lay, "窗口不透明度", 30, 100, "%",
                                                    lambda v: self._set(window_opacity=int(v)))
        self.sl_width, self.lb_width = self._slider_row(lay, "卡片宽度", 420, 1500, " px", step=10,
                                                         on_change=lambda v: self._set(width=int(v)))
        self.sl_trans, self.lb_trans = self._slider_row(lay, "切句时长", 50, 1000, " ms", step=10,
                                                         on_change=lambda v: self._set(transition_ms=int(v)))
        row = QHBoxLayout()
        row.setSpacing(18)
        self.cb_next = QCheckBox("显示下一句")
        self.cb_next.toggled.connect(lambda v: self._set(show_next=bool(v)))
        self.cb_bar = QCheckBox("显示底部进度条")
        self.cb_bar.toggled.connect(lambda v: self._set(show_progress=bool(v)))
        self.cb_auto = QCheckBox("无音乐时自动隐藏")
        self.cb_auto.toggled.connect(lambda v: self._set(auto_hide_idle=bool(v)))
        row.addWidget(self.cb_next)
        row.addWidget(self.cb_bar)
        row.addWidget(self.cb_auto)
        row.addStretch(1)
        lay.addLayout(row)
        hint_bg = QLabel("背景不透明度调到 0% 就是「纯文字模式」：卡片底板、投影、进度条全部透明，桌面上只剩歌词。")
        hint_bg.setObjectName("hint")
        hint_bg.setWordWrap(True)
        lay.addWidget(hint_bg)
        hint_trans = QLabel("切句时长控制普通语速下的上下句切换动画（默认 300 ms）；快歌或紧接句仍会自动缩短，最短 90 ms。")
        hint_trans.setObjectName("hint")
        hint_trans.setWordWrap(True)
        lay.addWidget(hint_trans)
        root.addWidget(sec)

        # ---------- 歌词同步 ----------
        sec, lay = self._section("歌词同步")
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl = QLabel("歌词延迟")
        lbl.setFixedWidth(64)
        row.addWidget(lbl)
        self.sl_delay = QSlider(Qt.Orientation.Horizontal)
        self.sl_delay.setRange(-20, 20)
        self.sl_delay.valueChanged.connect(self._on_delay)
        row.addWidget(self.sl_delay, 1)
        self.lb_delay = QLabel("+0.0 s")
        self.lb_delay.setFixedWidth(58)
        self.lb_delay.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.lb_delay)
        btn_zero = QPushButton("归零")
        btn_zero.setObjectName("ghost")
        btn_zero.clicked.connect(self._zero_delay)
        row.addWidget(btn_zero)
        lay.addLayout(row)
        hint = QLabel("歌词延迟：正数让歌词整体晚出现。歌词比声音快（跑在前面）→ 往右调大；歌词比声音慢（落后）→ 往左调小。快捷键 Ctrl+Alt+← / →。使用蓝牙耳机/音箱时会自动额外补偿约 0.22 秒无线延迟。")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        lbl_line = QLabel("本句延迟")
        lbl_line.setFixedWidth(64)
        row.addWidget(lbl_line)
        self.btn_line_minus = QPushButton("− 0.1s")
        self.btn_line_minus.setFixedHeight(30)
        self.btn_line_minus.clicked.connect(lambda: self.ctl.adjust_line_delay(-0.1))
        row.addWidget(self.btn_line_minus)
        self.lb_line_delay = QLabel("+0.0 s")
        self.lb_line_delay.setFixedWidth(58)
        self.lb_line_delay.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.lb_line_delay)
        self.btn_line_plus = QPushButton("+ 0.1s")
        self.btn_line_plus.setFixedHeight(30)
        self.btn_line_plus.clicked.connect(lambda: self.ctl.adjust_line_delay(0.1))
        row.addWidget(self.btn_line_plus)
        self.btn_line_zero = QPushButton("归零")
        self.btn_line_zero.setObjectName("ghost")
        self.btn_line_zero.setFixedHeight(30)
        self.btn_line_zero.clicked.connect(self.ctl.reset_line_delay)
        row.addWidget(self.btn_line_zero)
        row.addStretch(1)
        lay.addLayout(row)
        self.lb_line_text = QLabel("当前没有正在显示的歌词句")
        self.lb_line_text.setObjectName("hint")
        self.lb_line_text.setWordWrap(True)
        lay.addWidget(self.lb_line_text)
        hint_line = QLabel("只调整正在显示的这一句（正数=这句晚出现，负数=提前），按歌曲自动保存；快捷键 Ctrl+Alt+Shift+← / →。")
        hint_line.setObjectName("hint")
        hint_line.setWordWrap(True)
        lay.addWidget(hint_line)
        root.addWidget(sec)

        # ---------- 窗口 ----------
        sec, lay = self._section("窗口")
        row = QHBoxLayout()
        self.cb_lock = QCheckBox("锁定歌词（鼠标穿透，不能拖动/右键）")
        self.cb_lock.toggled.connect(lambda v: self.ctl.set_locked(bool(v), from_dialog=True))
        row.addWidget(self.cb_lock, 1)
        btn_pos = QPushButton("重置位置")
        btn_pos.setObjectName("ghost")
        btn_pos.clicked.connect(self._reset_pos)
        row.addWidget(btn_pos)
        lay.addLayout(row)
        hint2 = QLabel("快捷键：Ctrl+Alt+Shift+L 显示/隐藏　Ctrl+Alt+Shift+O 设置　Ctrl+Alt+↑/↓ 字号　Ctrl+Alt+Shift+←/→ 本句延迟")
        hint2.setObjectName("hint")
        hint2.setWordWrap(True)
        lay.addWidget(hint2)
        root.addWidget(sec)

        # ---------- 启动 ----------
        sec, lay = self._section("启动")
        self.cb_boot = QCheckBox("开机自动启动「波点桌面歌词」")
        self.cb_boot.toggled.connect(self._on_boot_toggled)
        lay.addWidget(self.cb_boot)
        self.cb_bodian = QCheckBox("启动时自动打开波点音乐")
        self.cb_bodian.toggled.connect(self._on_bodian_toggled)
        lay.addWidget(self.cb_bodian)
        self.cb_follow = QCheckBox("打开波点音乐时启动，关闭时自动退出")
        self.cb_follow.toggled.connect(self._on_follow_toggled)
        lay.addWidget(self.cb_follow)
        hint3 = QLabel(
            "「打开波点音乐时启动，关闭时自动退出」由后台的「波点歌词守护.exe」完成："
            "登录后静默待命，波点启动就打开歌词，波点退出就关闭歌词；取消勾选会停用守护。\n"
            "勾选“启动时自动打开波点音乐”会同时开启开机自启。"
        )
        hint3.setObjectName("hint")
        hint3.setWordWrap(True)
        lay.addWidget(hint3)
        root.addWidget(sec)

        # ---------- 底部按钮 ----------
        footer = QHBoxLayout()
        btn_reset = QPushButton("恢复默认")
        btn_reset.setObjectName("ghost")
        btn_reset.clicked.connect(self._reset_all)
        footer.addWidget(btn_reset)
        footer.addStretch(1)
        btn_close = QPushButton("完成")
        btn_close.setObjectName("primary")
        btn_close.clicked.connect(self.close)
        footer.addWidget(btn_close)
        root.addLayout(footer)

        self.refresh()

    # ---------------- 构建辅助 ----------------
    def _section(self, title: str):
        box = QFrame()
        box.setObjectName("section")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(16, 8, 16, 8)
        lay.setSpacing(7)
        lbl = QLabel(title)
        lbl.setObjectName("sectionTitle")
        lay.addWidget(lbl)
        return box, lay

    def _slider_row(self, parent_lay, title: str, lo: int, hi: int, suffix: str,
                    on_change, step: int = 1):
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl = QLabel(title)
        lbl.setFixedWidth(96)
        row.addWidget(lbl)
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setRange(lo, hi)
        sl.setSingleStep(step)
        sl.setPageStep(step * 5)
        val_lb = QLabel("")
        val_lb.setFixedWidth(58)
        val_lb.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def _changed(v):
            val_lb.setText(f"{int(v)}{suffix}")
            if not self._loading:
                on_change(v)
        sl.valueChanged.connect(_changed)
        row.addWidget(sl, 1)
        row.addWidget(val_lb)
        parent_lay.addLayout(row)
        return sl, val_lb

    # ---------------- 事件 ----------------
    def _set(self, **kw):
        if self._loading:
            return
        self.ctl.update_config(**kw)

    def _apply_font_family(self, family: str):
        if self._loading:
            return
        family = (family or "").strip()
        if not family or family == self.ctl.cfg.get("font_family"):
            return
        self._set(font_family=family, theme="")

    def _on_font_chosen(self, _index: int):
        self._apply_font_family(self.font_combo.currentText())

    def _on_font_edited(self):
        self._apply_font_family(self.font_combo.currentText())

    def _on_font_size(self, v: int):
        self.lb_font.setText(str(int(v)))
        self._set(font_size=int(v))

    def _on_delay(self, v: int):
        self.lb_delay.setText(f"{v / 10.0:+.1f} s")
        self._set(delay=round(v / 10.0, 1))

    def _zero_delay(self):
        self.sl_delay.setValue(0)

    def _on_theme(self, name: str):
        self.ctl.set_theme(name)
        self.refresh()

    def _pick_color(self, key: str, title: str):
        cur = QColor(self.ctl.cfg.get(key, "#FFFFFF"))
        col = QColorDialog.getColor(cur, self, f"选择{title}")
        if col is None or not col.isValid():
            return
        self._set(**{key: col.name().upper(), "theme": ""})
        self.refresh()

    def _reset_pos(self):
        self.ctl.reset_position()

    def _reset_all(self):
        self.ctl.reset_config()
        self.refresh()

    def _on_boot_toggled(self, v: bool):
        if self._loading:
            return
        self.ctl.set_autostart(bool(v))

    def _on_bodian_toggled(self, v: bool):
        if self._loading:
            return
        self.ctl.set_launch_bodian(bool(v))

    def _on_follow_toggled(self, v: bool):
        if self._loading:
            return
        self.ctl.set_follow_bodian(bool(v))

    # ---------------- 同步状态 ----------------
    def refresh(self) -> None:
        cfg = self.ctl.cfg
        self._loading = True
        try:
            # 主题
            active_theme = cfg.get("theme") or ""
            for name, colors in THEMES:
                btn = self.theme_btns[name]
                is_active = (
                    active_theme == name
                    and cfg.get("bg_color") == colors["bg_color"]
                    and cfg.get("hl_color") == colors["hl_color"]
                )
                border = colors["hl_color"] if is_active else "#333A4B"
                btn.setStyleSheet(
                    "QPushButton {"
                    f" background-color: {colors['bg_color']}; color: {colors['hl_color']};"
                    f" border: {'2px' if is_active else '1px'} solid {border};"
                    " border-radius: 10px; padding: 6px 4px; font-weight: 600; font-size: 13px; }"
                    "QPushButton:hover { border: 2px solid " + colors["hl_color"] + "; }"
                )

            # 字体
            fam = str(cfg.get("font_family", "Microsoft YaHei UI"))
            if self.font_combo.findText(fam) < 0:
                self.font_combo.addItem(fam)
            self.font_combo.setCurrentText(fam)
            self.sl_font.setValue(int(cfg.get("font_size", 38)))
            self.lb_font.setText(str(int(cfg.get("font_size", 38))))
            self.cb_bold.setChecked(bool(cfg.get("bold", True)))

            # 颜色
            for key, btn in self.swatches.items():
                hexv = str(cfg.get(key, "#FFFFFF")).upper()
                btn.setText(hexv)
                btn.setStyleSheet(
                    "QPushButton {"
                    f" background-color: {hexv}; color: {_contrast_text(hexv)};"
                    " border: 1px solid #3A4152; border-radius: 8px; font-family: Consolas;"
                    " font-size: 12px; padding: 6px 8px; }"
                    "QPushButton:hover { border: 1px solid #7F8CA6; }"
                )

            # 外观
            self.sl_bg.setValue(int(cfg.get("bg_alpha", 0)))
            self.lb_bg.setText(f"{int(cfg.get('bg_alpha', 0))}%")
            self.sl_win.setValue(int(cfg.get("window_opacity", 100)))
            self.lb_win.setText(f"{int(cfg.get('window_opacity', 100))}%")
            self.sl_width.setValue(int(cfg.get("width", 780)))
            self.lb_width.setText(f"{int(cfg.get('width', 780))} px")
            self.sl_trans.setValue(int(cfg.get("transition_ms", 300)))
            self.lb_trans.setText(f"{int(cfg.get('transition_ms', 300))} ms")
            self.cb_next.setChecked(bool(cfg.get("show_next", True)))
            self.cb_bar.setChecked(bool(cfg.get("show_progress", True)))
            self.cb_auto.setChecked(bool(cfg.get("auto_hide_idle", False)))

            # 同步
            self.sl_delay.setValue(int(round(float(cfg.get("delay", 0.0)) * 10)))
            self.lb_delay.setText(f"{float(cfg.get('delay', 0.0)):+.1f} s")

            # 窗口
            self.cb_lock.setChecked(bool(cfg.get("locked", False)))

            # 启动
            self.cb_boot.setChecked(bool(cfg.get("autostart", False)))
            self.cb_bodian.setChecked(bool(cfg.get("launch_bodian", False)))
            self.cb_follow.setChecked(bool(cfg.get("follow_bodian", True)))
        finally:
            self._loading = False
        self.refresh_line_delay()

    def refresh_line_delay(self) -> None:
        """刷新“本句延迟”的数值和当前歌词句（由主循环在切句时调用）。"""
        try:
            info = self.ctl.current_line_delay_info()
        except Exception:
            info = {"available": False, "text": "", "delay": 0.0}
        avail = bool(info.get("available"))
        try:
            delay = float(info.get("delay", 0.0))
        except (TypeError, ValueError):
            delay = 0.0
        self.lb_line_delay.setText(f"{delay:+.1f} s")
        txt = str(info.get("text") or "")
        if avail and txt:
            shown = txt if len(txt) <= 22 else txt[:22] + "…"
            self.lb_line_text.setText(f"当前句：{shown}")
        else:
            self.lb_line_text.setText("当前没有正在显示的歌词句")
        for b in (self.btn_line_minus, self.btn_line_plus, self.btn_line_zero):
            b.setEnabled(avail)

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)