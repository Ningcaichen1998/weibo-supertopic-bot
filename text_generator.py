# -*- coding: utf-8 -*-
"""文案随机生成器。

按超话应援文案的固定格式，随机拼装「中文句 + 花体英文句」：
    #鞠婧祎[超话]#   jjy#鞠婧祎#   jjy#鞠婧祎姜黎非#   "中文."  "花体英文."@鞠婧祎

中文句与英文句成对出现（同一句的两种写法），英文通过数学花体（Mathematical
Script）Unicode 映射在运行时转换，词库本身存普通文本、便于维护。
"""

from __future__ import annotations

import random

# ---------------------------------------------------------------------------
# 模板
# ---------------------------------------------------------------------------
# 话题前缀：超话话题 + 明星名话题 + 角色名话题（按实际目标改这里）
TOPIC_HASHTAGS = "#鞠婧祎[超话]#   jjy#鞠婧祎#   jjy#鞠婧祎姜黎非#"
MENTION = "@鞠婧祎"


# ---------------------------------------------------------------------------
# 数学花体映射（普通英文字母 → 𝒜𝒷𝒸𝒹 花体）
# ---------------------------------------------------------------------------
_SCRIPT_UPPER = {
    "A": "\U0001d49c", "B": "\u212c", "C": "\U0001d49e", "D": "\U0001d49f",
    "E": "\u2130", "F": "\u2131", "G": "\U0001d4a2", "H": "\u210b",
    "I": "\u2110", "J": "\U0001d4a5", "K": "\U0001d4a6", "L": "\u2112",
    "M": "\u2133", "N": "\U0001d4a9", "O": "\U0001d4aa", "P": "\U0001d4ab",
    "Q": "\U0001d4ac", "R": "\u211b", "S": "\U0001d4ae", "T": "\U0001d4af",
    "U": "\U0001d4b0", "V": "\U0001d4b1", "W": "\U0001d4b2", "X": "\U0001d4b3",
    "Y": "\U0001d4b4", "Z": "\U0001d4b5",
}
_SCRIPT_LOWER = {
    "a": "\U0001d4b6", "b": "\U0001d4b7", "c": "\U0001d4b8", "d": "\U0001d4b9",
    "e": "\u212f", "f": "\U0001d4bb", "g": "\u210a", "h": "\U0001d4bd",
    "i": "\U0001d4be", "j": "\U0001d4bf", "k": "\U0001d4c0", "l": "\U0001d4c1",
    "m": "\U0001d4c2", "n": "\U0001d4c3", "o": "\u2134", "p": "\U0001d4c5",
    "q": "\U0001d4c6", "r": "\U0001d4c7", "s": "\U0001d4c8", "t": "\U0001d4c9",
    "u": "\U0001d4ca", "v": "\U0001d4cb", "w": "\U0001d4cc", "x": "\U0001d4cd",
    "y": "\U0001d4ce", "z": "\U0001d4cf",
}
SCRIPT_MAP = {**_SCRIPT_UPPER, **_SCRIPT_LOWER}


def to_script(text: str) -> str:
    """把普通英文转成数学花体（非字母字符原样保留）。"""
    return "".join(SCRIPT_MAP.get(ch, ch) for ch in text)


# ---------------------------------------------------------------------------
# 词库：中文句 ↔ 英文句（成对）
# ---------------------------------------------------------------------------
SENTENCE_PAIRS: list[tuple[str, str]] = [
    ("你是我不期而遇的温暖", "You are my unexpected warmth"),
    ("所有的心动都藏在你的眼睛里", "All the heartbeats hide in your eyes"),
    ("愿你被这个世界温柔以待", "May the world be gentle to you"),
    ("有你的日子，每天都是小确幸", "Every day with you is a little joy"),
    ("风雨兼程，也要奔向你", "Through storms, I am still coming to you"),
    ("星光不问赶路人，时光不负有心人", "Time rewards the devoted"),
    ("你是我宇宙里最亮的星", "You are the brightest star in my universe"),
    ("一眼万年，从此人间值得", "A glance lasts forever and the world is worth it"),
    ("把喜欢写进风里，吹向你", "Write my love in the wind, blowing to you"),
    ("山野万里，你是我藏在微风里的欢喜", "Across the mountains, you are the joy in the breeze"),
    ("你一笑，我的世界就亮了", "When you smile, my world lights up"),
    ("喜欢是藏不住的，风会告诉整座城", "Love cannot be hidden, the wind tells the whole city"),
    ("月亮不会奔你而来，我会", "The moon will not come to you, but I will"),
    ("追光的人，自己也发着光", "Those who chase the light also shine"),
    ("因为有你，平凡的日子也闪闪发光", "With you, ordinary days shine too"),
    ("未来可期，与你同行", "The future is bright, walking with you"),
    ("你是落在我世界里的一束光", "You are a beam of light in my world"),
    ("我的喜欢，始于初见，止于永远", "My love begins at first sight and never ends"),
]


def _ensure_period(s: str) -> str:
    """句子末尾补句号（已以常见标点结尾就不再补）。"""
    s = (s or "").strip()
    if s and s[-1] in "。！？…!?.,，；;":
        return s
    return s + "."


def _build(zh: str, en: str) -> str:
    return f'{TOPIC_HASHTAGS}   "{_ensure_period(zh)}"  "{to_script(_ensure_period(en))}"{MENTION}'


def build_from_zh(zh: str) -> str:
    """只拼中文句（用于网上拉取的句子，没有对应英文花体）。"""
    return f'{TOPIC_HASHTAGS}   "{_ensure_period(zh)}"{MENTION}'


def generate_texts(count: int = 1) -> list[str]:
    """随机生成 count 条文案（count 不超过词库大小时保证互不重复）。"""
    count = max(1, min(int(count), len(SENTENCE_PAIRS) * 2))
    pairs = list(SENTENCE_PAIRS)
    if count <= len(pairs):
        chosen = random.sample(pairs, count)
    else:
        chosen = random.sample(pairs, len(pairs)) + \
            [random.choice(pairs) for _ in range(count - len(pairs))]
    return [_build(zh, en) for zh, en in chosen]
