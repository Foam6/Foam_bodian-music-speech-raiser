# -*- coding: utf-8 -*-
"""歌词获取与解析：酷我歌词接口（与波点音乐同源）+ lrclib 备用 + 本地缓存"""
from __future__ import annotations

import base64
import bisect
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request

from config import LYRIC_CACHE_DIR, ensure_dirs

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_TS_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_OFFSET_RE = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]", re.I)
# 酷我 lrcx=1 的逐字时间标签：<a,b> 或 <a,b,c>（时间由行首 [kuwo:xxx] 给出换算系数）
_KW_TAG_RE = re.compile(r"<(-?\d+)\s*,\s*(-?\d+)(?:\s*,\s*-?\d+)?>")
_KUWO_HDR_RE = re.compile(r"(?m)^[ \t]*\[kuwo:[ \t]*([0-7]+)")


class LyricLine:
    __slots__ = ("t", "text", "sub", "end", "marks", "offset")

    def __init__(self, t: float, text: str, sub: str = ""):
        self.t = float(t)
        self.text = text          # 主行（原文；中外双语时是外语）
        self.sub = sub or ""      # 副行（中外双语时的中文翻译，显示在原文下方、字号更小）
        self.end = self.t + 1.0
        # 逐字/逐词时间轴：[(起始字符下标, 结束字符下标, 开始秒, 结束秒)]，相对本句开始时间
        # 无逐字时间轴的歌词（lxclib/普通 LRC）为 None，按原来的匀速扫光兜底
        self.marks: list[tuple[int, int, float, float]] | None = None
        self.offset: float = 0.0  # 本句手动延迟修正（秒，正数=这一句晚出现）

    @property
    def start(self) -> float:
        """本句实际出现时间（含本句延迟修正）。"""
        return self.t + self.offset

    def sweep_at(self, pos: float) -> float:
        """按实际逐字时间计算扫光比例（0..1）；没有逐字时间轴时退回匀速估算"""
        rel = pos - self.start
        marks = self.marks
        if marks and self.text:
            total = float(len(self.text))
            filled = 0.0
            for cs, ce, st, en in marks:
                if rel >= en:
                    filled = float(ce)
                    continue
                if rel <= st:
                    break
                span = en - st
                frac = (rel - st) / span if span > 0 else 1.0
                frac = max(0.0, min(1.0, frac))
                filled = cs + (ce - cs) * frac
                break
            return max(0.0, min(1.0, filled / total))
        span = max(0.3, self.end - self.t)
        return max(0.0, min(1.0, rel / span))


def line_key_for(lines: list["LyricLine"], idx: int) -> str:
    """为某一句生成稳定的配置键：同句文本的第几次出现 + 文本本身。

    用出现次数而不是行号，歌词源增删行或重复副歌时也能把修正对回正确的那一句。
    """
    if not lines or idx < 0 or idx >= len(lines):
        return ""
    txt = (lines[idx].text or "").strip()
    occ = 0
    for j in range(idx):
        if (lines[j].text or "").strip() == txt:
            occ += 1
    return f"{occ}|{txt}"


class Lyrics:
    """解析后的歌词及时间轴"""

    def __init__(self, lines: list[LyricLine], source: str = ""):
        self.lines = lines
        self.source = source
        self.times = [ln.start for ln in lines]

    def __len__(self) -> int:
        return len(self.lines)

    def index_at(self, pos: float) -> int:
        """返回当前位置对应的歌词行号；早于第一句返回 -1"""
        return bisect.bisect_right(self.times, pos) - 1

    def apply_offsets(self, offsets: dict | None, limit: float = 2.0) -> None:
        """应用按句保存的延迟修正（秒；正数把该句往后推）。

        保持每句的出现时间单调递增（至少间隔 0.05 秒），避免两句被调得互相重叠。
        """
        offs = offsets if isinstance(offsets, dict) else {}
        prev_eff = None
        for i, ln in enumerate(self.lines):
            key = line_key_for(self.lines, i)
            try:
                off = float(offs.get(key, 0.0) or 0.0)
            except (TypeError, ValueError):
                off = 0.0
            off = max(-limit, min(limit, round(off, 2)))
            eff = max(0.0, ln.t + off)
            if prev_eff is not None and eff < prev_eff + 0.05:
                eff = prev_eff + 0.05
            old_off = ln.offset
            new_off = eff - ln.t
            ln.end = max(ln.t + 0.3, ln.end + (new_off - old_off))
            ln.offset = new_off
            self.times[i] = eff
            prev_eff = eff


def _eff_len(text: str) -> float:
    """有效字数：中文按 1，英文按 0.45，空白不计"""
    n = 0.0
    for ch in text:
        if ch.isspace():
            continue
        if ord(ch) < 0x2E80:
            n += 0.45
        else:
            n += 1.0
    return max(1.0, n)


# ---- 中外双语判定 ----
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_HANGUL_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7af]")
_PAIR_SPLIT_RE = re.compile(r"\s+/\s+")


def _looks_chinese(text: str) -> bool:
    """是否中文行：含汉字、不含假名/谚文，且汉字占字母类字符 ≥ 25%（允许夹一点英文）"""
    s = (text or "").strip()
    if not s or _KANA_HANGUL_RE.search(s):
        return False
    han = len(_HAN_RE.findall(s))
    if han == 0:
        return False
    alpha = sum(1 for ch in s if ch.isalpha())
    return alpha == 0 or han / alpha >= 0.25


def split_bilingual(text: str) -> tuple[str, str]:
    """把“外语  /  中文”拆成（外语主行, 中文副行）；不是中外双语则原样返回"""
    parts = [p.strip() for p in _PAIR_SPLIT_RE.split((text or "").strip()) if p.strip()]
    if len(parts) == 2:
        a, b = parts
        ca, cb = _looks_chinese(a), _looks_chinese(b)
        if ca != cb:
            return (b, a) if ca else (a, b)
    return text, ""


# ---- 歌词开头的制作信息（词：xxx / 曲：xxx / 编曲：xxx …）过滤 ----
_CREDIT_LINE_RE = re.compile(r"^(.{1,48}?)\s*[:：]\s*\S")
_CREDIT_WORDS = (
    "作词", "作曲", "词", "曲", "编曲", "制作", "监制", "监唱", "监棚", "出品", "发行",
    "混音", "母带", "录音", "和声", "吉他", "贝斯", "鼓", "弦乐", "二胡", "笛子", "古筝",
    "琵琶", "箫", "念白", "原唱", "翻唱", "演唱", "策划", "统筹", "宣传", "营销", "封面",
    "设计", "后期", "企划", "企宣", "宣发", "人声", "配唱", "配音", "配器", "声乐", "版权",
    "钢琴", "小提琴", "大提琴", "口琴", "乐谱", "鸣谢", "指导", "视觉", "插画", "题字",
    "书法", "厂牌", "Rap", "OP", "SP", "ISRC", "出品人", "总监制", "总策划", "音乐总监",
    "词曲", "曲词", "Vocals", "Producer", "Mixing", "Mastering", "Lyrics", "Composer",
    "Arranger", "Guitar", "Bass", "Drums",
    "Written", "Composed", "Lyricist", "Produced", "Arranged", "Recorded", "Engineered",
    "Mixed", "Mastered", "Performed", "Performer", "Publisher", "Copyright", "Songwriter",
    "翻译", "译制", "译配", "Translator", "Translated", "Translation",
    # 常见但之前漏掉的制作名单写法
    "推广", "协力", "运营", "商务", "经纪", "支持", "特别支持", "联合出品", "独家发行",
    "录音室", "录音棚", "录音师", "工程师", "制作人", "配唱制作人", "和声编写", "伴唱", "和音",
    "弦乐编写", "人声编辑", "音频编辑", "后期制作", "混音助理", "母带助理", "视觉设计",
    "封面设计", "项目统筹", "总监", "总编", "监制人", "发行人", "出版", "厂牌",
    "Backing", "Vocal", "Coordinator", "Coordinat", "Publicity", "Distribution", "Artwork",
    "Design", "Supervisor", "Executive", "Engineer", "Producer", "Promotion", "Marketing",
    "Special Thanks", "Thanks", "A&R", "Management", "Label",
    "服装", "造型", "视频", "编导", "导演", "摄影", "剪辑", "美术", "化妆", "发型",
    "舞美", "灯光", "键盘", "提琴", "Keyboards", "Keyboard", "Strings", "Violin", "Cello",
)
_SHORT_CREDIT_WORDS = {"词", "曲", "鼓", "箫"}
_PROMO_RE = re.compile(r"听歌就在|星曜计划|酷狗音乐|酷我音乐|QQ音乐|网易云音乐|云音乐.*计划")


def _artist_tokens(artist: str) -> list[str]:
    """歌手的各种写法：全名、去掉括号的主名、括号里的别名、斜杠拆开的每位歌手"""
    a = (artist or "").strip().lower()
    if not a:
        return []
    s = (a.replace("（", "(").replace("）", ")").replace("／", "/").replace("、", "/")
         .replace("&", "/").replace("，", "/").replace(",", "/"))
    toks: set[str] = {a}
    base = re.sub(r"\([^)]*\)", "", s).strip()
    if base:
        toks.add(base)
    for m in re.finditer(r"\(([^)]*)\)", s):
        inner = m.group(1).strip()
        if inner:
            toks.add(inner)
    for part in re.split(r"[/]", s):
        p = re.sub(r"\([^)]*\)", "", part).strip()
        if p:
            toks.add(p)
    return [t for t in toks if t]


def _is_title_or_credit(text: str, name: str, artist: str) -> bool:
    t = text.strip()
    low = t.lower()
    n = (name or "").strip().lower()
    a = (artist or "").strip().lower()
    if "未经著作权人" in t:
        return True
    if "翻译作品" in t and ("著作权" in t or "版权" in t):
        return True
    if low.startswith("tme") and ("翻译" in t or "著作" in t or "版权" in t):
        return True
    if t.startswith(("【", "「", "（", "(")) and any(
        k in t for k in ("未经", "不得翻唱", "不得翻录", "禁止翻唱", "未经授权")
    ):
        return True
    # 注意：不要过滤“整行恰好等于歌名”的歌词。很多歌的副歌/短句就是歌名本身
    # （例如《董小姐》里反复单独出现的“董小姐”），之前这里误当标题过滤导致短句消失。
    # 真正的标题信息行通常是“歌名 - 歌手 …”，由下面带连字符的判断处理。
    if n and a and (low == f"{n} - {a}" or low == f"{a} - {n}"):
        return True
    # “歌名 - 歌手 (英文名/别名)” 之类的标题行
    if n and low.startswith(n):
        rest = low[len(n):].lstrip()
        if rest[:1] in ("-", "–", "—", "－") and len(rest) <= len(n) + 40:
            if any(tok in rest for tok in _artist_tokens(artist)):
                return True
            if not a and len(rest) <= len(n) + 14:
                return True
    if len(t) <= 40 and _PROMO_RE.search(t):
        return True
    m = _CREDIT_LINE_RE.match(t)
    if m:
        label = m.group(1).strip()
        low = label.lower()
        first_tok = re.split(r"[\s/、,，&]+", label)[0].strip().lower() if label else ""
        if first_tok in _SHORT_CREDIT_WORDS:
            return True
        for w in _CREDIT_WORDS:
            if w.lower() in low:
                return True
    return False


def _clean_plain(rest: str) -> str:
    """去掉逐字标签并按原规则整理空白（无逐字时间轴时使用）"""
    txt = _KW_TAG_RE.sub("", rest)
    txt = txt.replace("\u3000", " ").strip()
    return re.sub(r"[ \t]{2,}", " ", txt)


def _parse_kuwo_timed(rest: str, off: int, off2: int) -> tuple[str, list[tuple[int, int, float, float]] | None]:
    """解析酷我 lrcx=1 的逐字/逐词时间标签。

    格式（与酷我 PC 客户端一致）：每行开头 [kuwo:xyz]，xyz 按八进制读成整数 v 后，
    十位为 off、个位为 off2。每个标签 <a,b> 覆盖其后的文本：
        开始(ms) = |(a + b) / (2 * off)|
        结束(ms) = |(a - b) / (2 * off2)| + 开始
    返回清理后的整行文本 + [(字符起, 字符止, 开始秒, 结束秒)]，时间相对本句开始。
    """
    matches = list(_KW_TAG_RE.finditer(rest))
    if not matches:
        return _clean_plain(rest), None
    # 标签之前若有未计时的正文，格式异常，退回普通解析更稳妥
    if rest[:matches[0].start()].strip():
        return _clean_plain(rest), None

    segs: list[tuple[str, float, float]] = []
    for idx, m in enumerate(matches):
        endpos = matches[idx + 1].start() if idx + 1 < len(matches) else len(rest)
        seg = rest[m.end():endpos]
        if not seg:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        st = abs((a + b) / (2.0 * off)) / 1000.0
        en = abs((a - b) / (2.0 * off2)) / 1000.0 + st
        if st != st or en != en:
            continue
        segs.append((seg, max(0.0, st), max(st, en)))
    if not segs:
        return _clean_plain(rest), None

    # 把每个字符绑定到所属词的开始/结束时间，同时沿用原来的空白整理规则
    chars: list[str] = []
    times: list[tuple[float, float]] = []
    prev_space = False
    for seg, st, en in segs:
        for ch in seg.replace("\u3000", " "):
            if ch in (" ", "\t"):
                if prev_space:
                    continue
                ch = " "
                prev_space = True
            else:
                prev_space = False
            chars.append(ch)
            times.append((st, en))
    lo, hi = 0, len(chars)
    while lo < hi and chars[lo] == " ":
        lo += 1
    while hi > lo and chars[hi - 1] == " ":
        hi -= 1
    chars = chars[lo:hi]
    times = times[lo:hi]
    txt = "".join(chars)
    if not txt:
        return "", None

    marks: list[list] = []
    i = 0
    while i < len(chars):
        j = i + 1
        st, en = times[i]
        while j < len(chars) and times[j] == (st, en):
            j += 1
        marks.append([i, j, max(0.0, st), max(st, en)])
        i = j
    # 相邻标签时间轻微重叠时，把前一个词的结束时间收到后一个词开始处
    for k in range(1, len(marks)):
        prev, cur = marks[k - 1], marks[k]
        if cur[2] < prev[3]:
            prev[3] = max(prev[2], cur[2])
    if not any(m[3] > m[2] + 0.001 for m in marks):
        return txt, None
    if marks[-1][3] > 600.0:
        return txt, None
    return txt, [(m[0], m[1], m[2], m[3]) for m in marks]


def _validated_marks(marks, text_len: int):
    """检查逐字时间轴是否覆盖整行且有效"""
    if not marks or text_len <= 0:
        return None
    out: list[tuple[int, int, float, float]] = []
    for m in marks:
        if len(m) != 4:
            continue
        cs, ce, st, en = m
        try:
            cs = max(0, min(text_len, int(cs)))
            ce = max(cs, min(text_len, int(ce)))
            st = max(0.0, float(st))
            en = max(st, float(en))
        except Exception:
            continue
        if ce <= cs:
            continue
        out.append((cs, ce, st, en))
    if not out or out[0][0] != 0 or out[-1][1] != text_len:
        return None
    if not any(en > st + 0.001 for _, _, st, en in out):
        return None
    return out


def _remap_marks(marks, src_len: int, dst_len: int):
    """把一种语言（如中文原唱）的逐字时间按比例映射到另一种语言的行文本上。
    用于“中文原句带逐字时间、外语译文不带”的少见双语排布，保证扫光节奏仍按实际演唱速度走。
    """
    if not marks or src_len <= 0 or dst_len <= 0:
        return None
    out: list[list] = []
    for cs, ce, st, en in marks:
        a = int(round(cs * dst_len / src_len))
        b = int(round(ce * dst_len / src_len))
        a = max(0, min(dst_len, a))
        b = max(a, min(dst_len, b))
        if b > a:
            out.append([a, b, st, en])
    if not out:
        return None
    if marks[0][0] == 0:
        out[0][0] = 0
    if marks[-1][1] >= src_len:
        out[-1][1] = dst_len
    return _validated_marks(out, dst_len)


def parse_lrc(text: str, source: str = "", name: str = "", artist: str = "") -> Lyrics | None:
    """解析 LRC 文本（兼容 [mm:ss.xx] / [mm:ss:xx] / 多时间戳 / 酷我逐字时间标签）"""
    if not text or "[" not in text:
        return None
    entries: list[tuple[float, str, list[tuple[int, int, float, float]] | None]] = []
    offset = 0.0
    kuwo_off = kuwo_off2 = 0
    mh = _KUWO_HDR_RE.search(text)
    if mh:
        try:
            v = int(mh.group(1), 8)
            kuwo_off, kuwo_off2 = v // 10, v % 10
        except Exception:
            kuwo_off = kuwo_off2 = 0
    for raw in text.splitlines():
        raw = raw.replace("\ufeff", "").strip()
        if not raw:
            continue
        mo = _OFFSET_RE.match(raw)
        if mo:
            try:
                offset = int(mo.group(1)) / 1000.0
            except ValueError:
                pass
            continue
        times: list[float] = []
        rest = raw
        while True:
            m = _TS_RE.match(rest)
            if not m:
                break
            mm, ss, frac = m.group(1), m.group(2), m.group(3)
            t = int(mm) * 60.0 + int(ss)
            if frac:
                t += int(frac) / (10 ** len(frac))
            times.append(t)
            rest = rest[m.end():]
        if not times:
            continue
        marks = None
        if kuwo_off > 0 and kuwo_off2 > 0 and _KW_TAG_RE.search(rest):
            txt, marks = _parse_kuwo_timed(rest, kuwo_off, kuwo_off2)
        else:
            txt = _clean_plain(rest)
        if not txt:
            continue
        if name and _is_title_or_credit(txt, name, artist):
            continue
        marks = _validated_marks(marks, len(txt)) if marks else None
        for t in times:
            entries.append((t + offset, txt, marks))
    if not entries:
        return None
    entries.sort(key=lambda x: x[0])

    # ---- 双语配对：外语原句 + 中文翻译 ----
    # 酷我歌词的翻译行有两种排布：
    #   ① 与原文同一时间戳（原文在前、译文在后；极少数是中文原句在上、外语译文在下）；
    #   ② 译文另起一行，时间戳等于下一句原文的开始时间。
    # 统一整理成（外语主行, 中文副行），原文保留自己的时间戳，避免把“上一句的译文”
    # 错配到“下一句的原文”上导致每句错位、重复。
    # 逐字时间轴通常只在外语原句（或中文原句）上，译文行标签全为 <0,0>；
    # 若原句在中文、译文在外语，则把中文的逐字节奏映射到外语主行的字符上。
    paired: list[list] = []   # [t, 主行, 副行, 主行逐字时间轴]
    n = len(entries)
    i = 0
    while i < n:
        t, txt, mk = entries[i]
        han = _looks_chinese(txt)
        if i + 1 < n:
            nt, ntxt, nmk = entries[i + 1]
            nxt_han = _looks_chinese(ntxt)
            same_as_prev = abs(nt - t) <= 0.05
            if han != nxt_han and same_as_prev:
                # 同一时刻的一对：外语在上、中文在下（无论原始顺序如何）
                if han:
                    main, sub = ntxt, txt
                    marks = nmk if nmk else _remap_marks(mk, len(txt), len(ntxt))
                else:
                    main, sub = txt, ntxt
                    marks = mk if mk else _remap_marks(nmk, len(ntxt), len(txt))
                paired.append([t, main, sub, marks])
                i += 2
                continue
            if (not han) and nxt_han and nt >= t - 0.05:
                # 译文时间戳 = 下一句原文的开始时间：只在该时间点确实有下一句外语原文时才配对
                next_is_foreign = (
                    i + 2 < n
                    and abs(entries[i + 2][0] - nt) <= 0.05
                    and not _looks_chinese(entries[i + 2][1])
                )
                if next_is_foreign or i + 2 >= n:
                    marks = mk if mk else _remap_marks(nmk, len(ntxt), len(txt))
                    paired.append([t, txt, ntxt, marks])
                    i += 2
                    continue
        paired.append([t, txt, "", mk])
        i += 1

    merged: list[list] = []
    for t, main, sub, marks in paired:
        if merged and abs(merged[-1][0] - t) < 0.03:
            prev = merged[-1]
            if prev[2] and sub:
                # 同一时刻的两条双语行（如合唱）：主行、副行分别合并
                if main not in prev[1]:
                    prev[1] = prev[1] + "  /  " + main
                    prev[3] = None
                if sub not in prev[2]:
                    prev[2] = prev[2] + "  /  " + sub
                continue
            if prev[2] and not sub:
                if main not in prev[1]:
                    prev[1] = prev[1] + "  /  " + main
                    prev[3] = None
                continue
            if not prev[2] and not sub:
                if main not in prev[1]:
                    prev[1] = prev[1] + "  /  " + main
                    prev[3] = None
                continue
        merged.append([t, main, sub, marks])

    # 兜底：若某行仍是“外语  /  中文”写在一起（没有走上面的配对），也拆成主行 + 副行
    for row in merged:
        if not row[2]:
            m, s = split_bilingual(row[1])
            if s:
                row[1], row[2] = m, s
                row[3] = None

    lines: list[LyricLine] = []
    for i, (t, main, sub, marks) in enumerate(merged):
        if t < 0:
            t = 0.0
        ln = LyricLine(t, main, sub)
        nxt = merged[i + 1][0] if i + 1 < len(merged) else None
        gap = (nxt - t) if nxt is not None else 8.0
        gap = max(0.25, gap)
        marks = _validated_marks(marks, len(main)) if marks else None
        if marks:
            dur = max(en for _, _, _, en in marks)
            # 逐字时间明显越过下一句开始时间，说明这行数据异常，退回匀速估算
            if dur <= 0.05 or dur > (gap + 1.0 if nxt is not None else 30.0):
                marks = None
        if marks:
            ln.marks = marks
            ln.end = t + max(0.3, min(dur, gap))
        else:
            # 无逐字时间轴：按字数估算这一句“唱完”的时间；离下一句很久（间奏）时不拖太慢
            est = 0.5 * _eff_len(main) + 0.5
            ln.end = t + max(0.6, min(gap, est))
        lines.append(ln)
    # 过滤掉开头时间为 0 的重复/空行
    lines = [ln for ln in lines if ln.text]
    if not lines:
        return None
    return Lyrics(lines, source)


def _http_get(url: str, timeout: float = 8.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# ---------------- 酷我歌词接口（波点音乐用的就是它） ----------------

def _fetch_kuwo_once(rid: int, name: str, artist: str, lrcx: int, timeout: float) -> str:
    qs = (
        f"type=lyric&req=2&lrcx={int(lrcx)}"
        f"&rid={int(rid)}"
        f"&songname={urllib.parse.quote(name or '')}"
        f"&artist={urllib.parse.quote(artist or '')}"
        "&corp=kuwo&fromchannel=bodian"
    )
    q = base64.b64encode(qs.encode("utf-8")).decode("ascii")
    url = "http://mlyric.kuwo.cn/mobi.s?f=bodian&q=" + urllib.parse.quote(q)
    try:
        raw = _http_get(url, timeout).decode("utf-8", "ignore")
        j = json.loads(raw)
        content = (j.get("data") or {}).get("content") or ""
        if not content:
            return ""
        try:
            txt = base64.b64decode(content).decode("utf-8", "ignore")
        except Exception:
            txt = content
        if "[" in txt and "]" in txt:
            return txt
    except Exception:
        pass
    return ""


def fetch_kuwo_lrc(rid: int, name: str, artist: str, timeout: float = 6.0, lrcx: int = 1) -> str:
    """优先取 lrcx=1（带逐字/逐词时间标签），失败时退回 lrcx=0 普通时间轴"""
    if not rid:
        return ""
    txt = _fetch_kuwo_once(rid, name, artist, lrcx, timeout)
    if lrcx != 0 and (not txt or not _KW_TAG_RE.search(txt)):
        # 偶发返回空/无逐字标签的旧版内容，重试一次再决定是否退回普通时间轴
        time.sleep(0.12)
        txt2 = _fetch_kuwo_once(rid, name, artist, lrcx, timeout)
        if txt2:
            txt = txt2
    if not txt and lrcx != 0:
        txt = _fetch_kuwo_once(rid, name, artist, 0, timeout)
    return txt


# ---------------- lrclib 备用 ----------------

def _clean_name(name: str) -> str:
    s = re.sub(r"\s*[\(（\[【].*?[\)）\]】]", "", name or "").strip()
    return s


def fetch_lrclib_lrc(name: str, artist: str, duration: float = 0.0, timeout: float = 8.0) -> str:
    names = []
    if name:
        names.append(name)
    c = _clean_name(name)
    if c and c != name:
        names.append(c)
    for nm in names:
        for with_artist in (True, False):
            params = {"track_name": nm}
            if with_artist and artist:
                params["artist_name"] = artist
            try:
                url = "https://lrclib.net/api/search?" + urllib.parse.urlencode(params)
                arr = json.loads(_http_get(url, timeout).decode("utf-8", "ignore"))
            except Exception:
                continue
            if not isinstance(arr, list):
                continue
            cands = [x for x in arr if isinstance(x, dict) and x.get("syncedLyrics")]
            if not cands:
                continue
            if duration and duration > 0:
                cands.sort(key=lambda x: abs(float(x.get("duration") or 0) - duration))
            else:
                cands.sort(key=lambda x: 0 if (x.get("trackName") or "").strip().lower() == nm.strip().lower() else 1)
            best = cands[0]
            if duration and duration > 0:
                d = float(best.get("duration") or 0)
                if d > 0 and abs(d - duration) > max(12.0, duration * 0.12):
                    continue  # 时长差太多，宁可不显示
            return best.get("syncedLyrics") or ""
    return ""


# ---------------- 缓存 ----------------

CACHE_VERSION = 2   # v2：酷我 lrcx=1 逐字时间轴缓存；旧 v1 缓存会尝试联网升级

# 缓存只在当前歌曲播放期间存在：换歌/放完/退出时删除，避免长期堆积。
# 读写与删除共用一把锁，防止后台取歌词线程刚好在删完后把旧歌缓存又写回来。
_cache_lock = threading.RLock()


def _cache_path(rid, name: str, artist: str) -> str:
    if rid:
        key = f"rid_{int(rid)}"
    else:
        h = hashlib.sha1(f"{(name or '').strip().lower()}|{(artist or '').strip().lower()}".encode("utf-8")).hexdigest()[:16]
        key = f"n_{h}"
    return os.path.join(LYRIC_CACHE_DIR, key + ".json")


def _cache_load(rid, name: str, artist: str) -> tuple[Lyrics | None, bool]:
    """返回 (解析后的歌词, 是否已是 v2 逐字版缓存)"""
    try:
        p = _cache_path(rid, name, artist)
        with _cache_lock:
            if not os.path.exists(p):
                return None, False
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
        lrc = data.get("lrc") or ""
        lyr = parse_lrc(lrc, data.get("source") or "cache", name=name, artist=artist)
        fresh = int(data.get("v") or 1) >= CACHE_VERSION
        return lyr, fresh
    except Exception:
        return None, False


def _cache_save(rid, name: str, artist: str, lrc: str, source: str,
                word_timed: bool = False, cache_ok=None) -> None:
    """保存当前歌曲缓存；cache_ok 返回 False（歌曲已放完/已切歌/退出）时不写盘"""
    try:
        if cache_ok is not None and not cache_ok():
            return
        ensure_dirs()
        p = _cache_path(rid, name, artist)
        with _cache_lock:
            if cache_ok is not None and not cache_ok():
                return
            os.makedirs(LYRIC_CACHE_DIR, exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({
                    "v": CACHE_VERSION,
                    "rid": rid,
                    "name": name,
                    "artist": artist,
                    "source": source,
                    "word_timed": bool(word_timed),
                    "lrc": lrc,
                }, f, ensure_ascii=False)
            os.replace(tmp, p)
    except Exception:
        pass


def _remove_empty_cache_dir() -> None:
    try:
        if os.path.isdir(LYRIC_CACHE_DIR) and not os.listdir(LYRIC_CACHE_DIR):
            os.rmdir(LYRIC_CACHE_DIR)
    except OSError:
        pass


def delete_cached_lyrics(rid, name: str = "", artist: str = "") -> None:
    """删掉某一首歌的缓存文件（放完歌曲 / 切歌时调用）"""
    with _cache_lock:
        try:
            p = _cache_path(rid, name, artist)
            if os.path.exists(p):
                os.remove(p)
            tmp = p + ".tmp"
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        _remove_empty_cache_dir()


def clear_lyric_cache() -> None:
    """清空整个歌词缓存目录（启动时清残留、退出时清干净）"""
    with _cache_lock:
        try:
            if os.path.isdir(LYRIC_CACHE_DIR):
                shutil.rmtree(LYRIC_CACHE_DIR, ignore_errors=True)
        except Exception:
            pass
        try:
            if os.path.isdir(LYRIC_CACHE_DIR):
                for entry in os.listdir(LYRIC_CACHE_DIR):
                    p = os.path.join(LYRIC_CACHE_DIR, entry)
                    try:
                        if os.path.isdir(p):
                            shutil.rmtree(p, ignore_errors=True)
                        else:
                            os.remove(p)
                    except OSError:
                        pass
                _remove_empty_cache_dir()
        except Exception:
            pass


class FetchResult:
    __slots__ = ("status", "lyrics")

    def __init__(self, status: str, lyrics: Lyrics | None = None):
        self.status = status  # "ok" | "none"
        self.lyrics = lyrics


def fetch_lyrics(rid, name: str, artist: str, duration: float = 0.0,
                 allow_network: bool = True, cache_ok=None) -> FetchResult:
    """阻塞获取歌词（应在后台线程调用）。v2 缓存直接使用；旧缓存尝试联网升级为逐字时间轴。
    cache_ok：返回 False 时不写入磁盘缓存（歌曲已播完/切歌/退出）。"""
    name = (name or "").strip()
    artist = (artist or "").strip()
    cached, cache_fresh = _cache_load(rid, name, artist)
    if cached is not None and cache_fresh:
        return FetchResult("ok", cached)
    if not allow_network or not name:
        if cached is not None:
            return FetchResult("ok", cached)
        return FetchResult("none")
    lrc = ""
    source = ""
    if rid:
        lrc = fetch_kuwo_lrc(rid, name, artist, lrcx=1)
        if lrc:
            source = "kuwo"
    if not lrc:
        lrc = fetch_lrclib_lrc(name, artist, duration)
        if lrc:
            source = "lrclib"
    if not lrc:
        if cached is not None:
            return FetchResult("ok", cached)
        return FetchResult("none")
    lyr = parse_lrc(lrc, source, name=name, artist=artist)
    if lyr is None or len(lyr) == 0:
        if cached is not None:
            return FetchResult("ok", cached)
        return FetchResult("none")
    word_timed = any(bool(ln.marks) for ln in lyr.lines)
    _cache_save(rid, name, artist, lrc, source, word_timed=word_timed, cache_ok=cache_ok)
    return FetchResult("ok", lyr)