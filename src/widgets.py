# -*- coding: utf-8 -*-
"""桌面歌词悬浮窗：无边框、圆角、半透明、卡拉OK式高亮"""
from __future__ import annotations

import math
import time

from PyQt6.QtCore import (
    Qt, QRectF, QPointF, QVariantAnimation, QEasingCurve, QPropertyAnimation, QPoint,
)
from PyQt6.QtGui import (
    QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QBrush, QLinearGradient,
    QPixmap, QAction,
)
from PyQt6.QtWidgets import QWidget, QMenu

SHADOW = 18          # 阴影留白（也是圆角外透明边距）
RADIUS = 24
PAD_X = 40
PAD_TOP = 16
PAD_BOTTOM = 14
GAP = 6
BAR_SPACE = 10       # 底部进度条预留
MIN_PX = 14
SUB_GAP = 4          # 当前句：外语主行与中文副行的间距
NEXT_SUB_GAP = 2     # 下一句预览：外语主行与中文副行的间距
SUB_RATIO = 0.64     # 当前句：中文副行字号 = 外语主行 × 0.64
NEXT_SUB_RATIO = 0.78  # 下一句：中文副行 = 下一句主行 × 0.78


def _alpha_color(hex_str: str, alpha: int) -> QColor:
    c = QColor(hex_str)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


class LyricWindow(QWidget):
    def __init__(self, controller):
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        if controller.cfg.get("locked"):
            flags |= Qt.WindowType.WindowTransparentForInput
        super().__init__(None, flags)
        self.ctl = controller
        self.cfg = controller.cfg

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle("波点桌面歌词")

        self.cur_text = ""
        self.next_text = ""
        self.cur_sub = ""                        # 当前句的中文副行（中外双语时）
        self.next_sub = ""                       # 下一句的中文副行
        self.sweep: float | None = None          # None=非歌词状态（整句普通色）
        self.cur_marks = None                    # 当前主行的逐字/逐词时间轴（None=退回匀速扫光）
        self.cur_line_pos: float | None = None   # 当前句内已唱秒数
        self.song_progress: float | None = None  # 0..1 或 None
        self._anim = 1.0
        self._anim_obj: QVariantAnimation | None = None
        self._anim_ms = self.TRANSITION_MS
        self._last_change_t: float | None = None   # 上一句歌词开始切换的时刻（估算快节奏间隔）
        self._old_cur = ""                       # 切换动画：上一句当前歌词
        self._old_cur_sub = ""
        self._old_next = ""
        self._old_next_sub = ""
        self._old_sweep: float | None = None
        self._old_marks = None
        self._old_line_pos: float | None = None
        self._fade: QPropertyAnimation | None = None
        self._fit_cache: dict = {}
        self._path_cache: dict = {}
        self._outline_cache: dict = {}
        self._drag_offset: QPoint | None = None
        self._dragging = False
        self._opacity_target = self.cfg.get("window_opacity", 100) / 100.0

        self._apply_opacity()
        self._relayout()

    # ---------------- 几何与透明度 ----------------
    def _cur_px(self) -> int:
        return int(self.cfg.get("font_size", 38))

    def _next_px(self) -> int:
        return max(12, int(round(self._cur_px() * 0.50)))

    def _cur_sub_px(self) -> int:
        """当前句中文副行字号（比外语主行小一点）"""
        return max(12, int(round(self._cur_px() * SUB_RATIO)))

    def _next_sub_px(self) -> int:
        """下一句中文副行字号"""
        return max(11, int(round(self._next_px() * NEXT_SUB_RATIO)))

    def _make_font(self, px: int) -> QFont:
        f = QFont(self.cfg.get("font_family", "Microsoft YaHei UI"))
        f.setPixelSize(max(8, int(px)))
        f.setWeight(QFont.Weight.Bold if self.cfg.get("bold", True) else QFont.Weight.Normal)
        f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        return f

    def _text_max_w(self) -> float:
        return max(80.0, self.width() - 2 * (SHADOW + PAD_X))

    def _block_h(self, main_px: int, sub_px: int, has_sub: bool, sub_gap: float) -> float:
        h = QFontMetricsF(self._make_font(main_px)).height()
        if has_sub:
            h += sub_gap + QFontMetricsF(self._make_font(sub_px)).height()
        return h

    def _calc_height(self, cur_has_sub: bool, next_has_sub: bool) -> float:
        h = 2 * SHADOW + PAD_TOP
        h += self._block_h(self._cur_px(), self._cur_sub_px(), cur_has_sub, SUB_GAP)
        h += PAD_BOTTOM
        if self.cfg.get("show_next", True):
            h += GAP + self._block_h(self._next_px(), self._next_sub_px(), next_has_sub, NEXT_SUB_GAP)
        if self.cfg.get("show_progress", True) and int(self.cfg.get("bg_alpha", 0)) >= 2:
            h += BAR_SPACE
        return h

    def _is_animating(self) -> bool:
        return self._anim < 0.999 and bool(self._old_cur)

    def _relayout(self) -> None:
        """根据配置与当前内容（是否带中文副行）重算窗口高度"""
        w = int(self.cfg.get("width", 780))
        h = self._calc_height(bool(self.cur_sub), bool(self.next_sub))
        if self._is_animating():
            # 切句动画期间同时容纳旧的一屏与新的一屏（背景全透明，多出来的空白看不见）
            h = max(h, self._calc_height(bool(self._old_cur_sub), bool(self._old_next_sub)))
        h = int(round(h))
        if self.width() != w or self.height() != h:
            self.setFixedSize(w, h)
        self.update()

    def _apply_opacity(self) -> None:
        op = max(0.3, min(1.0, self.cfg.get("window_opacity", 100) / 100.0))
        self._opacity_target = op
        if not self._fade or self._fade.state() != QPropertyAnimation.State.Running:
            self.setWindowOpacity(op)

    # ---------------- 内容 ----------------
    def set_content(self, cur: str, nxt: str, sweep: float | None,
                    song_progress: float | None,
                    cur_sub: str = "", nxt_sub: str = "",
                    cur_marks=None, cur_line_pos: float | None = None,
                    line_span: float | None = None) -> None:
        cur = cur or ""
        nxt = nxt or ""
        cur_sub = (cur_sub or "") if cur else ""
        nxt_sub = (nxt_sub or "") if nxt else ""
        if sweep is not None:
            sweep = max(0.0, min(1.0, float(sweep)))
            line_pos = float(cur_line_pos) if cur_line_pos is not None else None
            marks = cur_marks if (cur_marks and line_pos is not None) else None
        else:
            sweep = None
            marks = None
            line_pos = None
        old_sig = (bool(self.cur_sub), bool(self.next_sub) if self.next_text else False)
        changed = False
        cur_changed = False
        if cur != self.cur_text:
            first = self.cur_text == "" and not self.isVisible()
            if not first and cur and self.cur_text:
                # 记下切换前的一屏，用来做“上滑切换”动画
                self._old_cur = self.cur_text
                self._old_cur_sub = self.cur_sub
                self._old_next = self.next_text
                self._old_next_sub = self.next_sub
                self._old_sweep = self.sweep
                self._old_marks = self.cur_marks
                self._old_line_pos = self.cur_line_pos
                now = time.monotonic()
                dur = self._choose_transition_ms(now, line_span)
                self._last_change_t = now
                self._play_line_anim(dur)
            self.cur_text = cur
            self.cur_sub = cur_sub
            changed = True
            cur_changed = True
        elif cur_sub != self.cur_sub:
            self.cur_sub = cur_sub
            changed = True
        if marks is not self.cur_marks:
            self.cur_marks = marks
            changed = True
        if line_pos != self.cur_line_pos:
            self.cur_line_pos = line_pos
            changed = True
        if nxt != self.next_text:
            self.next_text = nxt
            self.next_sub = nxt_sub
            changed = True
        elif nxt_sub != self.next_sub:
            self.next_sub = nxt_sub
            changed = True
        if sweep != self.sweep:
            self.sweep = sweep
            changed = True
        if song_progress != self.song_progress:
            self.song_progress = song_progress
            changed = True
        if changed:
            new_sig = (bool(self.cur_sub), bool(self.next_sub) if self.next_text else False)
            # 每帧扫光/进度变化只需重绘；只有在单/双语切换导致窗口高度变化时才重新布局，
            # 避免每帧清空字体缓存、重算度量造成动画卡顿
            if cur_changed or new_sig != old_sig:
                self._relayout()
            else:
                self.update()

    TRANSITION_MS = 300          # 默认切句动画时长（可在设置页调整）
    MIN_TRANSITION_MS = 90       # 快节奏时的最短动画，保证迅速切句不拖影
    FAST_RATIO = 0.40            # 快节奏时动画最多占该句停留时间的比例
    MIN_SETTING_MS = 50
    MAX_SETTING_MS = 1000

    def _base_transition_ms(self) -> int:
        """读取用户设置的切句基础时长（50~1000ms，默认 300ms）。"""
        try:
            v = int(round(float(self.cfg.get("transition_ms", self.TRANSITION_MS))))
        except (TypeError, ValueError):
            v = self.TRANSITION_MS
        return max(self.MIN_SETTING_MS, min(self.MAX_SETTING_MS, v))

    def _choose_transition_ms(self, now: float, line_span: float | None) -> int:
        """按当前句的停留时间自适应切换速度：句间越快，动画越短。

        基础时长由用户在设置页「切句时长」中调整（50~1000ms，默认 300ms）；
        若这一句只停留几百毫秒（快歌/Rap/紧接句），把动画缩短到该句时长的约 40%，
        最短 90ms（用户设置小于 90ms 时按下限设置值），保证下一句到来前动画已经结束。
        另外若上一段动画还没播完下一句就来了，或者相邻两次切句间隔很短，也会强制加速。
        """
        base = self._base_transition_ms()
        min_dur = float(min(self.MIN_TRANSITION_MS, base))
        dur = float(base)
        if line_span is not None and line_span > 0.08:
            dur = min(dur, line_span * 1000.0 * self.FAST_RATIO)

        a = self._anim_obj
        in_flight = (
            a is not None
            and a.state() == QVariantAnimation.State.Running
            and self._anim < 0.985
        )
        if self._last_change_t is not None:
            gap = now - self._last_change_t
            if 0.03 < gap < 0.6:          # 实际切句间隔也很短
                dur = min(dur, gap * 1000.0 * self.FAST_RATIO)
        if in_flight:                      # 上一句动画被新一句打断：进一步压缩
            dur = min(dur, max(min_dur, dur * 0.8))
        return int(round(max(min_dur, min(float(base), dur))))

    def _play_line_anim(self, duration_ms: int | None = None) -> None:
        base = self._base_transition_ms()
        dur = base if duration_ms is None else int(duration_ms)
        dur = max(1, dur)
        a = self._anim_obj
        if a is None:
            # 只建一个动画对象反复复用，避免快节奏切句时频繁创建/销毁对象造成卡顿
            a = QVariantAnimation(self)
            a.setStartValue(0.0)
            a.setEndValue(1.0)
            a.setEasingCurve(QEasingCurve.Type.Linear)   # 缓动在绘制时用 smoothstep 计算
            a.valueChanged.connect(self._on_anim)
            a.finished.connect(self._on_anim_finished)
            self._anim_obj = a
        if a.state() == QVariantAnimation.State.Running:
            try:
                a.stop()   # stop() 不会触发 finished；复用它从 0 重新开始
            except Exception:
                pass
        a.setDuration(dur)
        try:
            a.setCurrentTime(0)
        except Exception:
            pass
        self._anim_ms = dur
        self._anim = 0.0
        a.start()

    def _on_anim_finished(self) -> None:
        self._anim = 1.0
        self._relayout()          # 动画结束：窗口高度收回新内容所需的大小

    def _on_anim(self, v) -> None:
        try:
            self._anim = float(v)
            self.update()
        except Exception:
            pass

    # ---------------- 字体自适应 ----------------
    def _fit(self, text: str, px: int, max_w: float) -> tuple[QFont, str]:
        key = (text, px, int(max_w), bool(self.cfg.get("bold", True)),
               str(self.cfg.get("font_family", "Microsoft YaHei UI")))
        hit = self._fit_cache.get(key)
        if hit is not None:
            self._fit_cache.pop(key, None)
            self._fit_cache[key] = hit       # 命中移到队尾（LRU），避免切句时反复重建
            return hit
        f = self._make_font(px)
        fm = QFontMetricsF(f)
        w = fm.horizontalAdvance(text)
        npx = px
        out_text = text
        while w > max_w and npx > MIN_PX:
            npx = max(MIN_PX, int(npx * 0.92))
            f = self._make_font(npx)
            fm = QFontMetricsF(f)
            w = fm.horizontalAdvance(text)
        if w > max_w:
            out_text = fm.elidedText(text, Qt.TextElideMode.ElideRight, max_w)
        if len(self._fit_cache) >= 48:
            self._fit_cache.pop(next(iter(self._fit_cache)), None)
        self._fit_cache[key] = (f, out_text)
        return f, out_text

    def clear_caches(self) -> None:
        """换歌/退出时释放字体度量缓存和上一句动画残留文本"""
        self._fit_cache.clear()
        self._path_cache.clear()
        self._outline_cache.clear()
        self._old_cur = ""
        self._old_cur_sub = ""
        self._old_next = ""
        self._old_next_sub = ""
        self._old_marks = None
        self._old_line_pos = None
        self._last_change_t = None
        if self._anim_obj is not None:
            try:
                self._anim_obj.stop()
            except Exception:
                pass
        self._anim = 1.0

    def _fit_path(self, text: str, px: int, max_w: float):
        """缓存文字排版路径：扫光/动画每帧只需要平移绘制，不重复构建字形路径"""
        key = (text, px, int(max_w), bool(self.cfg.get("bold", True)),
               str(self.cfg.get("font_family", "Microsoft YaHei UI")))
        hit = self._path_cache.get(key)
        if hit is not None:
            self._path_cache.pop(key, None)
            self._path_cache[key] = hit
            return hit
        font, out_text = self._fit(text, px, max_w)
        fm = QFontMetricsF(font)
        w = fm.horizontalAdvance(out_text)
        x = (self.width() - w) / 2.0
        path = QPainterPath()
        path.addText(x, 0.0, font, out_text)   # 以基线为 y=0 建路径，绘制时平移
        res = (font, out_text, fm, w, x, path)
        if len(self._path_cache) >= 12:
            self._path_cache.pop(next(iter(self._path_cache)), None)
        self._path_cache[key] = res
        return res

    def _outline_layer(self, text: str, px: int, max_w: float, font: QFont, path: QPainterPath):
        """缓存文字描边层（深色描边画成透明底 QPixmap，只生成一次，动画/扫光每帧直接贴图）。

        直接对中文复杂字形路径做抗锯齿描边每帧要 ~20ms；缓存后每帧只要 1ms 左右，
        既保留平滑描边，又不会在快节奏切句时掉帧卡顿。描边强弱通过绘制时不透明度调节。
        """
        try:
            dpr = float(self.devicePixelRatioF() or 1.0)
        except Exception:
            dpr = 1.0
        key = (text, px, int(max_w), round(dpr, 2), bool(self.cfg.get("bold", True)),
               str(self.cfg.get("font_family", "Microsoft YaHei UI")))
        hit = self._outline_cache.get(key)
        if hit is not None:
            self._outline_cache.pop(key, None)
            self._outline_cache[key] = hit
            return hit
        bounds = path.boundingRect()
        pw = max(1.8, font.pixelSize() * 0.10)
        pad = pw / 2.0 + 2.0
        left = math.floor(bounds.left() - pad)
        top = math.floor(bounds.top() - pad)
        right = math.ceil(bounds.right() + pad)
        bottom = math.ceil(bounds.bottom() + pad)
        w = max(1, right - left)
        h = max(1, bottom - top)
        pm = QPixmap(max(1, int(math.ceil(w * dpr))), max(1, int(math.ceil(h * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        qp = QPainter(pm)
        try:
            qp.setRenderHints(
                QPainter.RenderHint.Antialiasing
                | QPainter.RenderHint.TextAntialiasing
                | QPainter.RenderHint.SmoothPixmapTransform
            )
            qp.translate(-left, -top)       # 路径以基线为 y=0，换算到缓存图内坐标
            pen = QPen(QColor(5, 7, 11, 230))
            pen.setWidthF(pw)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            qp.strokePath(path, pen)
        finally:
            qp.end()
        res = (pm, left, top)
        if len(self._outline_cache) >= 8:
            self._outline_cache.pop(next(iter(self._outline_cache)), None)
        self._outline_cache[key] = res
        return res

    def _timed_hl_width(self, fm: QFontMetricsF, text: str, marks, line_pos: float,
                        total_w: float) -> float:
        """按逐字/逐词时间轴计算已唱部分的像素宽度（字边界精确对齐，句内按真实语速推进）"""
        n = len(text)
        if n <= 0 or not marks:
            return 0.0
        hl = 0.0
        for m in marks:
            try:
                cs, ce, st, en = int(m[0]), int(m[1]), float(m[2]), float(m[3])
            except Exception:
                continue
            cs = max(0, min(n, cs))
            ce = max(cs, min(n, ce))
            if ce <= cs:
                continue
            if line_pos >= en:
                hl = fm.horizontalAdvance(text[:ce])
                continue
            if line_pos <= st:
                break
            w0 = fm.horizontalAdvance(text[:cs])
            w1 = fm.horizontalAdvance(text[:ce])
            span = en - st
            frac = (line_pos - st) / span if span > 0 else 1.0
            frac = max(0.0, min(1.0, frac))
            hl = w0 + (w1 - w0) * frac
            break
        return max(0.0, min(total_w, hl))

    def _draw_line(self, painter: QPainter, text: str, px: int, top: float,
                   base_color: QColor, hl_color: QColor, sweep: float | None,
                   alpha_mul: float = 1.0, outline_strength: float = 1.0,
                   marks=None, line_pos: float | None = None,
                   scale: float = 1.0) -> None:
        if not text:
            return
        max_w = self._text_max_w()
        font, out_text, fm, w, x, path = self._fit_path(text, px, max_w)
        s = max(0.05, float(scale))
        if abs(s - 1.0) > 1e-3:
            # 缩放过渡复用目标字号的字形/描边缓存，避免每帧为中间字号重建描边位图
            baseline = top + fm.ascent() * s
        else:
            baseline = top + fm.ascent()
        top_rel = -fm.ascent()

        # 低背景不透明度时加描边，保证任何壁纸上都清晰
        bg_a = self.cfg.get("bg_alpha", 0) / 100.0
        outline_alpha = int(max(0.0, (1.0 - bg_a)) * 230 * outline_strength)
        base_op = max(0.0, min(1.0, alpha_mul))
        painter.save()
        if alpha_mul < 1.0:
            painter.setOpacity(base_op)
        if abs(s - 1.0) > 1e-3:
            cx = self.width() / 2.0
            painter.translate(cx, baseline)
            painter.scale(s, s)
            painter.translate(-cx, 0.0)
        else:
            painter.translate(0.0, baseline)
        if outline_alpha > 4:
            # 描边层走缓存位图（只首次生成），透明度按 outline_strength 等比缩放
            pm, left, top_l = self._outline_layer(text, px, max_w, font, path)
            painter.setOpacity(base_op * max(0.0, min(1.0, (1.0 - bg_a) * outline_strength)))
            painter.drawPixmap(QPointF(left, top_l), pm)
            painter.setOpacity(base_op)

        # 底色（未唱部分 / 普通状态）
        painter.fillPath(path, QBrush(base_color))
        # 已唱部分（卡拉OK 裁切：有逐字时间轴时按实际演唱进度，否则按 sweep 匀速）
        if sweep is not None:
            if marks and line_pos is not None and out_text == text:
                hl_w = self._timed_hl_width(fm, text, marks, line_pos, w)
            else:
                hl_w = w * max(0.0, min(1.0, sweep))
            if hl_w > 0.5:
                painter.save()
                clip = QRectF(x - 4, top_rel - 4, hl_w + 4, fm.height() + 8)
                painter.setClipRect(clip)
                grad = QLinearGradient(0, top_rel, 0, top_rel + fm.height())
                top_c = QColor(hl_color)
                top_c = top_c.lighter(118)
                top_c.setAlpha(hl_color.alpha())
                grad.setColorAt(0.0, top_c)
                grad.setColorAt(0.55, hl_color)
                grad.setColorAt(1.0, hl_color)
                painter.fillPath(path, QBrush(grad))
                painter.restore()
        painter.restore()

    # ---------------- 绘制 ----------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        W, H = self.width(), self.height()
        card = QRectF(SHADOW, SHADOW, W - 2 * SHADOW, H - 2 * SHADOW)
        r = RADIUS

        bg_a = int(max(0, min(100, self.cfg.get("bg_alpha", 0))) / 100.0 * 255)

        # ---- 柔和投影（多层低透明度圆角矩形叠加）----
        if bg_a > 2:
            layers = 14
            for i in range(layers, 0, -1):
                t = i / layers
                a = int(26 * (1.0 - t) ** 2.2 * (bg_a / 255.0 + 0.3))
                if a <= 0:
                    continue
                rr = QRectF(card.left() - i * 0.9, card.top() - i * 0.9 + 3,
                            card.width() + i * 1.8, card.height() + i * 1.8)
                path = QPainterPath()
                path.addRoundedRect(rr, r + i * 0.7, r + i * 0.7)
                p.fillPath(path, QColor(0, 0, 0, min(255, a)))

        # ---- 卡片背景 ----
        if bg_a > 0:
            card_path = QPainterPath()
            card_path.addRoundedRect(card, r, r)
            p.fillPath(card_path, _alpha_color(self.cfg.get("bg_color", "#101318"), bg_a))
            # 顶部玻璃高光
            sheen = QLinearGradient(0, card.top(), 0, card.top() + card.height() * 0.55)
            sheen.setColorAt(0.0, QColor(255, 255, 255, 20))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillPath(card_path, QBrush(sheen))
            # 细描边
            pen = QPen(QColor(255, 255, 255, 30), 1.0)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(card_path)

        # ---- 文本布局 ----
        hl = QColor(self.cfg.get("hl_color", "#FFFFFF"))
        txt = QColor(self.cfg.get("text_color", "#A9B4C4"))

        cur_px = self._cur_px()
        cur_sub_px = self._cur_sub_px()
        next_px = self._next_px()
        next_sub_px = self._next_sub_px()
        cur_mh = QFontMetricsF(self._make_font(cur_px)).height()
        cur_sub_h = QFontMetricsF(self._make_font(cur_sub_px)).height()
        next_mh = QFontMetricsF(self._make_font(next_px)).height()
        next_sub_h = QFontMetricsF(self._make_font(next_sub_px)).height()
        top = card.top() + PAD_TOP
        show_next = bool(self.cfg.get("show_next", True))

        # 当前句块高度：只有外语一行时 = 行高；中外双语时 = 外语行 + 间距 + 中文小字行
        cur_block_h = cur_mh + (SUB_GAP + cur_sub_h if self.cur_sub else 0.0)
        nxt_top = top + cur_block_h + GAP

        def cur_colors(sweep_val):
            """当前句主/副行的底色与高亮色"""
            if sweep_val is None:
                base = QColor(hl)
                base.setAlpha(200)
            else:
                base = QColor(txt)
                base.setAlpha(225)
            return base, QColor(hl)

        nxt_color = QColor(txt)
        nxt_color.setAlpha(150)

        def draw_cur(px: int, y: float, alpha_mul: float = 1.0, outline: float = 1.0) -> None:
            base, hlc = cur_colors(self.sweep)
            self._draw_line(p, self.cur_text, px, y, base, hlc, self.sweep,
                            alpha_mul=alpha_mul, outline_strength=outline,
                            marks=self.cur_marks, line_pos=self.cur_line_pos)
            if self.cur_sub:
                # 中文翻译：排在下方，字号更小
                self._draw_line(p, self.cur_sub, cur_sub_px, y + cur_mh + SUB_GAP,
                                base, hlc, self.sweep, alpha_mul=alpha_mul,
                                outline_strength=outline * 0.88)

        def draw_next(alpha_mul: float = 1.0, dy: float = 0.0,
                      base_top: float | None = None) -> None:
            if not show_next or not self.next_text:
                return
            ny = (nxt_top if base_top is None else base_top) + dy
            self._draw_line(p, self.next_text, next_px, ny, nxt_color, nxt_color, None,
                            alpha_mul=alpha_mul, outline_strength=0.55)
            if self.next_sub:
                self._draw_line(p, self.next_sub, next_sub_px, ny + next_mh + NEXT_SUB_GAP,
                                nxt_color, nxt_color, None, alpha_mul=alpha_mul,
                                outline_strength=0.55 * 0.88)

        anim = self._anim
        if anim < 0.999 and self._old_cur:
            # ---- 切句动画：旧句上滑淡出 → 下一句上滑并放大成新当前句 → 新下一句淡入上滑 ----
            t = max(0.0, min(1.0, anim))
            e = t * t * (3.0 - 2.0 * t)            # smoothstep：缓入缓出
            old_block_h = cur_mh + (SUB_GAP + cur_sub_h if self._old_cur_sub else 0.0)
            slide_up = old_block_h * 0.55 + GAP     # 旧句向上滑出的距离
            old_nxt_top = top + old_block_h + GAP

            # 1) 旧当前句（连同它的中文副行）：向上滑 + 淡出（保留它切走那一刻的扫光进度）
            old_base, old_hl = cur_colors(self._old_sweep)
            oy = top - slide_up * e
            oa = max(0.0, 1.0 - e) ** 1.3
            self._draw_line(p, self._old_cur, cur_px, oy, old_base, old_hl, self._old_sweep,
                            alpha_mul=oa, marks=self._old_marks, line_pos=self._old_line_pos)
            if self._old_cur_sub:
                self._draw_line(p, self._old_cur_sub, cur_sub_px, oy + cur_mh + SUB_GAP,
                                old_base, old_hl, self._old_sweep, alpha_mul=oa,
                                outline_strength=0.88)

            # 2) 新当前句
            base_c, hl_c = cur_colors(self.sweep)
            nxt_base = nxt_top
            from_next = (self._old_next and self._old_next == self.cur_text
                         and self._old_next_sub == self.cur_sub)
            if from_next:
                # 原本就是“下一句”：从下一句的位置一路滑上来，同时小字 → 大字
                # 用目标字号缓存 + 绘制缩放做放大，避免中间字号每帧重建路径/描边缓存
                s_main = (next_px + (cur_px - next_px) * e) / max(1.0, float(cur_px))
                y_mid = old_nxt_top + (top - old_nxt_top) * e
                a = 0.62 + 0.38 * e
                ol = 0.6 + 0.4 * e
                self._draw_line(p, self.cur_text, cur_px, y_mid, base_c, hl_c, self.sweep,
                                alpha_mul=a, outline_strength=ol,
                                marks=self.cur_marks, line_pos=self.cur_line_pos,
                                scale=s_main)
                if self.cur_sub:
                    # 中文副行跟着一起上移并放大
                    s_sub = (next_sub_px + (cur_sub_px - next_sub_px) * e) / max(1.0, float(cur_sub_px))
                    old_sub_top = old_nxt_top + next_mh + NEXT_SUB_GAP
                    new_sub_top = top + cur_mh + SUB_GAP
                    sy = old_sub_top + (new_sub_top - old_sub_top) * e
                    self._draw_line(p, self.cur_sub, cur_sub_px, sy, base_c, hl_c, self.sweep,
                                    alpha_mul=a, outline_strength=ol * 0.88,
                                    scale=s_sub)
            else:
                # 不是从下一句变来的（例如换歌 / “加载中…” → 歌词）：整块淡入淡出 + 轻微上移
                y_in = top + cur_block_h * 0.10 * (1.0 - e)
                a = 0.18 + 0.82 * (e ** 0.85)
                self._draw_line(p, self.cur_text, cur_px, y_in, base_c, hl_c, self.sweep,
                                alpha_mul=a, marks=self.cur_marks, line_pos=self.cur_line_pos)
                if self.cur_sub:
                    self._draw_line(p, self.cur_sub, cur_sub_px, y_in + cur_mh + SUB_GAP,
                                    base_c, hl_c, self.sweep, alpha_mul=a, outline_strength=0.88)
                nxt_base = y_in + cur_block_h + GAP

            # 3) 新下一句：等前面走一小段再淡入上滑
            if show_next and self.next_text:
                e3 = max(0.0, min(1.0, (e - 0.18) / 0.82))
                e3 = e3 * e3 * (3.0 - 2.0 * e3)
                draw_next(alpha_mul=e3, dy=(1.0 - e3) * 10.0, base_top=nxt_base)
        else:
            draw_cur(cur_px, top, 1.0)
            draw_next(1.0)

        # ---- 底部播放进度条 ----
        if self.cfg.get("show_progress", True) and self.song_progress is not None and bg_a > 2:
            bx = card.left() + 30
            bw = card.width() - 60
            by = card.bottom() - 10
            bh = 3.0
            track = QPainterPath()
            track.addRoundedRect(QRectF(bx, by, bw, bh), bh / 2, bh / 2)
            p.fillPath(track, QColor(255, 255, 255, 34))
            fw = bw * max(0.0, min(1.0, self.song_progress))
            if fw > 0.5:
                fill = QPainterPath()
                fill.addRoundedRect(QRectF(bx, by, max(bh, fw), bh), bh / 2, bh / 2)
                g = QLinearGradient(bx, 0, bx + bw, 0)
                c1 = QColor(hl)
                c2 = QColor(hl)
                c2 = c2.lighter(125)
                g.setColorAt(0.0, c2)
                g.setColorAt(1.0, c1)
                p.fillPath(fill, QBrush(g))

        p.end()

    # ---------------- 锁定（鼠标穿透） ----------------
    def apply_lock(self, locked: bool) -> None:
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, bool(locked))
        if was_visible:
            self.show()
            self.raise_()
        self.update()

    # ---------------- 显示 / 隐藏（带淡入淡出） ----------------
    def fade_show(self) -> None:
        self.show()
        self.raise_()
        self._fade_to(self._opacity_target, then_hide=False)

    def fade_hide(self) -> None:
        self._fade_to(0.0, then_hide=True)

    def _fade_to(self, target: float, then_hide: bool) -> None:
        if self._fade is not None:
            try:
                self._fade.stop()
            except Exception:
                pass
        if not self.isVisible():
            if then_hide:
                return
            self.show()
        cur = self.windowOpacity()
        if abs(cur - target) < 0.01:
            if then_hide:
                self.hide()
            return
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setStartValue(cur)
        anim.setEndValue(target)
        anim.setDuration(150)

        def _finished():
            if then_hide:
                self.hide()
        anim.finished.connect(_finished)
        self._fade = anim
        anim.start()

    # ---------------- 鼠标交互 ----------------
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._dragging = False
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_menu(event.globalPosition().toPoint())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            gp = event.globalPosition().toPoint()
            self.move(gp - self._drag_offset)
            self._dragging = True
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            if self._dragging:
                self._dragging = False
                self.ctl.on_window_moved(self.pos())
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.ctl.open_settings()
            event.accept()

    def wheelEvent(self, event) -> None:
        dy = event.angleDelta().y()
        if dy > 0:
            self.ctl.adjust_font(2)
        elif dy < 0:
            self.ctl.adjust_font(-2)
        event.accept()

    def _show_menu(self, gp: QPoint) -> None:
        menu = self._build_menu(self)
        menu.exec(gp)

    def build_context_menu(self):
        return self._build_menu(self)

    def _build_menu(self, parent) -> QMenu:
        c = self.ctl
        menu = QMenu(parent)
        menu.setStyleSheet(
            "QMenu { background: #1B1D24; color: #E6EAF2; border: 1px solid #2C313D;"
            " padding: 6px; border-radius: 10px; font-family: 'Microsoft YaHei UI'; font-size: 13px; }"
            "QMenu::item { padding: 7px 26px 7px 16px; border-radius: 6px; }"
            "QMenu::item:selected { background: #2E3546; }"
            "QMenu::item:disabled { color: #6B7280; }"
            "QMenu::separator { height: 1px; background: #2C313D; margin: 6px 10px; }"
            "QMenu::indicator { width: 14px; height: 14px; }"
        )
        def add(text: str, shortcut: str, slot, checkable: bool = False) -> QAction:
            label = f"{text}\t{shortcut}" if shortcut else text
            a = QAction(label, menu)
            a.setCheckable(checkable)
            if checkable:
                a.setChecked(bool(self.cfg.get("locked")))
            a.triggered.connect(slot)
            menu.addAction(a)
            return a

        add("设置…", "Ctrl+Alt+Shift+O", c.open_settings)
        add("锁定歌词（鼠标穿透）", "", lambda checked: c.set_locked(bool(checked)), checkable=True)
        menu.addSeparator()
        add("字号 + 2", "Ctrl+Alt+↑", lambda: c.adjust_font(2))
        add("字号 − 2", "Ctrl+Alt+↓", lambda: c.adjust_font(-2))
        add("歌词延迟 − 0.1s", "Ctrl+Alt+←", lambda: c.adjust_delay(-0.1))
        add("歌词延迟 + 0.1s", "Ctrl+Alt+→", lambda: c.adjust_delay(0.1))
        add("本句延迟 − 0.1s", "Ctrl+Alt+Shift+←", lambda: c.adjust_line_delay(-0.1))
        add("本句延迟 + 0.1s", "Ctrl+Alt+Shift+→", lambda: c.adjust_line_delay(0.1))
        add("重置本句延迟", "", c.reset_line_delay)
        menu.addSeparator()
        add("隐藏歌词", "Ctrl+Alt+Shift+L", c.toggle_visible)
        add("退出波点桌面歌词", "", c.quit_app)
        return menu