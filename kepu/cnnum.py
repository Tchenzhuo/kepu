"""Numbers in Chinese narration, compared by VALUE (module 6.2: a misread number fails the line).

    十九 == 19      两千零二十六 == 2026      一八五零年 == 1850年 == 1850      百分之三十 == 30% == 0.30
    千分之三 == 0.003      零下十五 == 负十五 == -15      零点零零三 == 0.003      两块 -> 2
    十几 / 几十 / 二十多: approximate amounts -> compared as (base, marker), e.g. 十几 == 10几

A bare "一" (一个 一层 一起 之一 ...) is not treated as a number: it is everywhere in Chinese, as an article or
inside words, and ASR spells it inconsistently. Value 1 is therefore ignored on both sides.
"""
from __future__ import annotations

import re
import unicodedata

DIG = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
UNIT = {"十": 10, "百": 100, "千": 1000}
BIG = {"万": 10 ** 4, "亿": 10 ** 8}
APPROX = "几多余来"
CN_CHARS = "".join(DIG) + "".join(UNIT) + "".join(BIG) + "点"
_CN_RUN = re.compile(rf"(零下|负)?(?:([百千万])分之)?([{CN_CHARS}]+)([{APPROX}])?")
_AR_RUN = re.compile(r"(零下|负)?([-−])?(\d+(?:\.\d+)?)\s*([万亿])?\s*([%‰])?(几|多|余)?")
# clock times (V2 6.3): 3:50 / 3：50 / 3点50(分) / 三点五十(分) / 三点半 / 十点整 -> ("t", hour, minute). A Chinese
# 点 phrase is a time only when its minute part could not be decimal digits (contains 十, ends in 分, or 半/整).
_AR_TIME = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})|(\d{1,2})点(\d{1,2})分?")
_CN_TIME = re.compile(r"([零〇一二两三四五六七八九十]+)点(半|整|[零〇一二三四五六七八九十]*十[零〇一二三四五六七八九]?分?|[零〇一二三四五六七八九]+分)")


def cn_int(s: str) -> int:
    """Chinese integer with units (两千零二十六) or digit-by-digit (一八五零)."""
    if s and all(c in DIG for c in s):
        return int("".join(str(DIG[c]) for c in s)) if len(s) > 1 else DIG[s]
    total = section = num = 0
    for c in s:
        if c in DIG:
            num = DIG[c]
        elif c in UNIT:
            section += (num or 1) * UNIT[c]
            num = 0
        elif c in BIG:
            total += (section + num) * BIG[c]
            section = num = 0
    return total + section + num


def cn_value(s: str) -> float:
    if "点" in s:
        i, f = s.split("点", 1)
        ip = cn_int(i) if i else 0
        fd = "".join(str(DIG[c]) for c in f if c in DIG)
        return float(f"{ip}.{fd}") if fd else float(ip)
    return float(cn_int(s))


def numbers(text: str) -> list:
    """Numbers in reading order: floats, or ("~", base, marker) for approximate amounts. Value 1 dropped."""
    return [v for _, _, v in number_spans(text) if not (isinstance(v, float) and abs(v) == 1.0)]


def strip_numbers(text: str) -> str:
    """The text with every number removed (numbers are compared by value separately)."""
    t = unicodedata.normalize("NFKC", text)
    for a, b, _ in sorted(number_spans(text), reverse=True):
        t = t[:a] + t[b:]
    return t


def number_spans(text: str) -> list:
    """(start, end, value) on the NFKC text, in reading order (bare 一 excluded, value 1 kept here)."""
    t = unicodedata.normalize("NFKC", text)
    out, spans = [], []
    for m in _AR_TIME.finditer(t):
        hh, mm = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        out.append((m.start(), m.end(), ("t", float(int(hh)), float(int(mm)))))
        spans.append((m.start(), m.end()))
    for m in _CN_TIME.finditer(t):
        if any(a <= m.start() < b for a, b in spans):
            continue
        mp = m.group(2)
        minute = 30 if mp == "半" else 0 if mp == "整" else cn_int(mp.rstrip("分"))
        out.append((m.start(), m.end(), ("t", float(cn_int(m.group(1))), float(minute))))
        spans.append((m.start(), m.end()))
    for m in _AR_RUN.finditer(t):
        if any(a <= m.start() < b for a, b in spans):
            continue
        neg = bool(m.group(1) or m.group(2))
        v = float(m.group(3)) * (-1 if neg else 1)
        if m.group(4):                                          # 1.9万 = 19000 (V2 6.3 magnitude equivalence)
            v *= BIG[m.group(4)]
        if m.group(5) == "%":
            v /= 100
        elif m.group(5) == "‰":
            v /= 1000
        out.append((m.start(), m.end(), ("~", v, "几") if m.group(6) else v))
        spans.append((m.start(), m.end()))
    for m in _CN_RUN.finditer(t):
        if any(a <= m.start() < b for a, b in spans):
            continue
        body = m.group(3)
        if body in ("点",) or set(body) <= {"点"}:
            continue
        if body == "一" and not m.group(2) and not m.group(4):
            continue                                            # bare 一: article / inside words
        try:
            v = cn_value(body.strip("点"))
        except (KeyError, ValueError):
            continue
        if m.group(2):                                          # 百分之 / 千分之 / 万分之
            v = v / {"百": 100, "千": 1000, "万": 10000}[m.group(2)]
        if m.group(1):
            v = -v
        out.append((m.start(), m.end(), ("~", v, "几") if m.group(4) else v))
    out.sort(key=lambda p: p[0])
    return out


def same_numbers(expected: str, got: str) -> tuple[bool, list, list]:
    """Do two texts contain the same numbers (as a multiset, by value)?"""
    a, b = numbers(expected), numbers(got)
    key = lambda v: (1, str(v[0]), round(float(v[1]), 9), str(v[2])) if isinstance(v, tuple) else (0, "", round(v, 9), "")
    return sorted(map(key, a)) == sorted(map(key, b)), a, b
