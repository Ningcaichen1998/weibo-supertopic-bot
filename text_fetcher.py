# -*- coding: utf-8 -*-
"""从网上免费文案接口拉取句子，套成应援文案。

数据源：一言 Hitokoto（https://v1.hitokoto.cn/，免费、无需 key）。
拉到的句子只有中文，没有对应英文花体，所以用 build_from_zh 拼装。
"""

from __future__ import annotations

import random
import time

import requests

from text_generator import build_from_zh

HITOKOTO_API = "https://v1.hitokoto.cn/"

# 分类编码 → 名称（供前端下拉展示；空串 = 随机全部分类）
CATEGORIES: dict[str, str] = {
    "d": "文学",
    "i": "诗词",
    "j": "网易云",
    "e": "原创",
    "k": "哲学",
    "h": "影视",
    "a": "动画",
    "": "随机",
}


def fetch_one(category: str = "d", timeout: int = 15) -> str:
    """拉一句，返回句子文本；失败抛异常（requests.HTTPError / ValueError 等）。"""
    params = {"c": category} if category else {}
    resp = requests.get(HITOKOTO_API, params=params, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    text = str(data.get("hitokoto") or "").strip()
    if not text:
        raise RuntimeError("接口未返回句子（hitokoto 为空）")
    return text


def fetch_texts(count: int = 3, category: str = "d", timeout: int = 15) -> list[str]:
    """拉 count 条互不重复的文案（已套应援模板）。

    接口一次只返回一句，靠循环去重凑够 count；失败会重试，超过上限才放弃。
    返回条数可能少于 count（接口持续失败时），由上层按实际结果入库。
    """
    count = max(1, int(count))
    result: list[str] = []
    seen: set[str] = set()
    max_attempts = count * 5 + 10
    attempts = 0

    while len(result) < count and attempts < max_attempts:
        attempts += 1
        try:
            sentence = fetch_one(category, timeout=timeout)
        except Exception:                      # noqa: BLE001 - 网络抖动就重试
            time.sleep(random.uniform(0.5, 1.5))  # 退避等待，别打太急
            continue
        if sentence in seen:
            time.sleep(random.uniform(0.2, 0.5))  # 去重后也小憩
            continue
        seen.add(sentence)
        result.append(build_from_zh(sentence))

    return result
