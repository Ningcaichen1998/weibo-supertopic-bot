# -*- coding: utf-8 -*-
"""每日发帖计数，落盘到 state.json，跨进程/重启后依然有效。

state.json 形如：
{
  "date": "2026-11-22",
  "posted": 2,
  "attempts": 4,
  "failed": 2,
  "last_post_at": "2026-11-22 16:03:11"
}
日期变了自动归零。
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path


class DailyState:
    def __init__(self, path: Path):
        self.path = path
        self.data = self._load()

    # ---------------- 内部 ----------------
    @staticmethod
    def _today() -> str:
        return date.today().isoformat()

    def _blank(self) -> dict:
        return {
            "date": self._today(),
            "posted": 0,
            "attempts": 0,
            "failed": 0,
            "last_post_at": None,
        }

    def _load(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError
        except (FileNotFoundError, ValueError, json.JSONDecodeError):
            return self._blank()

        if raw.get("date") != self._today():
            return self._blank()

        for key, default in (("posted", 0), ("attempts", 0), ("failed", 0)):
            raw.setdefault(key, default)
        raw.setdefault("last_post_at", None)
        return raw

    def save(self) -> None:
        self.path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # ---------------- 查询 ----------------
    @property
    def posted(self) -> int:
        return int(self.data.get("posted", 0))

    def remaining(self, limit: int) -> int:
        return max(0, limit - self.posted)

    def can_post(self, limit: int) -> bool:
        return self.remaining(limit) > 0

    # ---------------- 记录 ----------------
    def record_attempt(self) -> None:
        self.data["attempts"] = int(self.data.get("attempts", 0)) + 1
        self.save()

    def record_success(self) -> None:
        self.data["posted"] = self.posted + 1
        self.data["last_post_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.save()

    def record_failure(self) -> None:
        self.data["failed"] = int(self.data.get("failed", 0)) + 1
        self.save()

    def describe(self, limit: int) -> str:
        return (f"今日已发 {self.posted}/{limit}（额度剩余 {self.remaining(limit)}），"
                f"尝试 {self.data.get('attempts', 0)} 次，失败 {self.data.get('failed', 0)} 次，"
                f"上次成功：{self.data.get('last_post_at') or '无'}")
