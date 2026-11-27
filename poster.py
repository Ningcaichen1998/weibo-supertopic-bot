# -*- coding: utf-8 -*-
"""发帖业务层：选文案 → 选图 → 随机延迟 → 发布 → 记账。

引擎策略（engine）：
  requests    只走接口，快；被要求浏览器指纹/验证码时判失败
  playwright  只走真实浏览器，慢但稳
  auto        先试接口，一旦 NeedVerify 或接口失败，自动切浏览器并粘住

这一层不关心 HTTP / 浏览器细节，也不关心配置从哪来（cfg 传进来）。
"""
from __future__ import annotations

import logging
import random
from pathlib import Path

import config
from state import DailyState
from weibo_client import (
    CookieExpired,
    NeedVerify,
    WeiboAPIError,
    WeiboClient,
    human_sleep,
)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


class Poster:
    def __init__(self, client: WeiboClient, state: DailyState, topic: dict, cfg=config):
        self.log = logging.getLogger("weibo.poster")
        self.client = client
        self.state = state
        self.topic = topic                      # {"id","name","desc"}
        self.cfg = cfg
        self.texts = self._load_texts()
        self.images = self._collect_images()
        self._browser = None                    # playwright 引擎惰性启动
        self._engine_locked = (cfg.ENGINE or "auto").lower()

    # ------------------------------------------------------------------
    # 素材
    # ------------------------------------------------------------------
    def _load_texts(self) -> list[str]:
        path: Path = self.cfg.TEXTS_FILE
        if not path.exists():
            raise SystemExit(f"[poster] 文案文件不存在：{path}")

        lines: list[str] = []
        for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip()
            if not line:
                continue
            # 注释行：以 "# "（井号+空格）、"##" 或 "//" 开头
            # 真实超话文案是 "#鞠婧祎[超话]#…"（井号紧跟文字），不会被误伤
            if line.startswith("# ") or line.startswith("##") or line.startswith("//"):
                continue
            if len(line) > self.cfg.MAX_TEXT_LEN:
                self.log.warning("texts.txt 第 %d 行超长（%d 字 > %d），已截断",
                                 line_no, len(line), self.cfg.MAX_TEXT_LEN)
                line = line[: self.cfg.MAX_TEXT_LEN]
            lines.append(line)

        if not lines:
            raise SystemExit(f"[poster] 文案文件里没有可用内容：{path}")
        self.log.info("载入文案 %d 条", len(lines))
        return lines

    def _collect_images(self) -> list[Path]:
        """配图只认「官方微博」抓来的图。

        IMAGE_REQUIRE_OFFICIAL=True（默认）时，只返回 manifest 里登记过、
        且文件确实在盘上的图——手工丢进 images/ 的图不会被拿去发。
        """
        if getattr(self.cfg, "IMAGE_REQUIRE_OFFICIAL", True):
            from image_source import load_official_images
            found = load_official_images(self.cfg)
            self.log.info("图库（鞠婧祎官方微博）：%d 张", len(found))

            if not found and getattr(self.cfg, "IMAGE_AUTO_FETCH", True):
                found = self._auto_fetch_images()
            if not found:
                self.log.warning("图库为空：本次发帖不带图。"
                                 "跑 `python main.py --fetch-images` 或点 UI 上的「抓取配图」")
            return found

        # 兼容老行为：扫目录
        path: Path = self.cfg.IMAGE_PATH
        if path.is_file():
            found = [path]
        elif path.is_dir():
            found = sorted(p for p in path.iterdir()
                           if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
                           and not p.name.startswith("_"))
        else:
            found = []
        self.log.info("可用图片 %d 张（%s）", len(found), path)
        return found

    def _auto_fetch_images(self) -> list[Path]:
        """图库空了就现场抓一轮，避免「配图概率 100% 却永远发不出图」。"""
        try:
            from image_source import OfficialImageSource, load_official_images
            self.log.info("图库为空，自动去官方微博抓图（%d 页）…",
                          self.cfg.IMAGE_FETCH_PAGES)
            src = OfficialImageSource(self.client, self.cfg)
            src.sync(pages=self.cfg.IMAGE_FETCH_PAGES,
                     limit=self.cfg.IMAGE_FETCH_LIMIT)
            return load_official_images(self.cfg)
        except Exception as exc:                   # noqa: BLE001 - 抓图失败不该阻断发帖
            self.log.warning("自动抓图失败：%s（本次不带图）", exc)
            return []

    def pick_text(self) -> str:
        return random.choice(self.texts)

    def pick_image(self) -> Path | None:
        if not self.images or random.random() > self.cfg.IMAGE_PROBABILITY:
            return None
        return random.choice(self.images)

    # ------------------------------------------------------------------
    # 引擎
    # ------------------------------------------------------------------
    def _ensure_browser(self):
        if self._browser is None:
            from playwright_poster import BrowserPoster
            self._browser = BrowserPoster(self.topic["id"], self.topic.get("name", ""),
                                          cfg=self.cfg)
            self._browser.start()
        return self._browser

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None

    def _stop_requested(self) -> bool:
        """Web UI 点「停止」时会把 cfg.STOP_REQUESTED 置 True。"""
        return bool(getattr(self.cfg, "STOP_REQUESTED", False))

    def _publish(self, text: str, image: Path | None) -> None:
        """发一条；失败抛异常。engine 可能在这里被自动切换。"""
        upload_image = image
        if image is not None:
            from image_source import prepare_for_upload
            upload_image = prepare_for_upload(image, self.cfg)
            if upload_image != image:
                self.log.info("配图已压缩：%.1f MB → %.1f MB",
                              image.stat().st_size / 1024 / 1024,
                              upload_image.stat().st_size / 1024 / 1024)

        if self._engine_locked == "playwright":
            self._ensure_browser().post(text, upload_image)
            return

        try:
            pic_id = self.client.upload_image(upload_image) if upload_image else None
            self.client.post_status(text, self.topic["id"], pic_id=pic_id)
            return
        except NeedVerify as exc:
            if self._engine_locked == "requests":
                raise WeiboAPIError(f"接口要求人机验证，改用 ENGINE=playwright 或 auto：{exc}")
            self.log.warning("接口要求验证（%s），切换到真实浏览器", exc)
        except WeiboAPIError as exc:
            if self._engine_locked == "requests":
                raise
            self.log.warning("接口发帖失败（%s），切换到真实浏览器", exc)

        self._engine_locked = "playwright"
        self._ensure_browser().post(text, upload_image)

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    def run(self, iterations: int = 1, dry_run: bool = False,
            use_delay: bool = True) -> int:
        """返回 0=正常 / 1=接口或环境问题 / 2=Cookie 失效 / 3=额度用尽"""
        limit = self.cfg.DAILY_LIMIT
        name = self.topic.get("name") or self.topic["id"]

        self.log.info("=" * 70)
        self.log.info("目标超话：%s（%s）", name, self.topic["id"])
        self.log.info("引擎：%s | %s", self._engine_locked, self.state.describe(limit))
        self.log.info("延迟：%s~%s 秒 | 本次计划 %d 条", self.cfg.DELAY_MIN,
                      self.cfg.DELAY_MAX, iterations)
        self.log.info("=" * 70)

        consecutive_failures = 0
        done = 0

        try:
            for i in range(1, iterations + 1):
                if self._stop_requested():
                    self.log.warning("⏹ 手动停止，任务结束")
                    return 0
                if not self.state.can_post(limit):
                    self.log.warning("今日额度已用完（%d/%d），提前结束",
                                     self.state.posted, limit)
                    return 3

                text = self.pick_text()
                image = self.pick_image()
                self.log.info("—— 第 %d/%d 条 ——", i, iterations)
                self.log.info("文案：%s", text if len(text) <= 70 else text[:70] + "…")
                self.log.info("配图：%s", image.name if image else "无")

                if dry_run:
                    self.log.info("[dry-run] 只走流程，不真正发布")
                    done += 1
                    continue

                if use_delay and (i > 1 or self.cfg.DELAY_BEFORE_FIRST):
                    human_sleep(random.uniform(self.cfg.DELAY_MIN, self.cfg.DELAY_MAX),
                                self.log, reason="模拟人工间隔",
                                should_stop=self._stop_requested)
                    if self._stop_requested():
                        self.log.warning("⏹ 手动停止，任务结束")
                        return 0
                elif use_delay:
                    self.log.info("首条不等待（DELAY_BEFORE_FIRST=false）")

                self.state.record_attempt()

                try:
                    self._publish(text, image)
                except CookieExpired as exc:
                    self.state.record_failure()
                    self.log.error("❌ Cookie 已失效：%s", exc)
                    self.log.error("👉 重新登录 weibo.com 复制 Cookie 到 .env 后重试。"
                                   "任务已停止，今日计数仍为 %d/%d。", self.state.posted, limit)
                    return 2
                except PermissionError as exc:
                    self.state.record_failure()
                    self.log.error("❌ %s", exc)
                    self.log.error("👉 更新 .env 里的 WEIBO_COOKIE 后重试")
                    return 2
                except Exception as exc:            # noqa: BLE001 - 单条失败不该中断整体
                    consecutive_failures += 1
                    self.state.record_failure()
                    self.log.error("❌ 第 %d 条失败：%s", i, exc)
                    if consecutive_failures >= self.cfg.MAX_CONSECUTIVE_FAILURES:
                        self.log.error("连续失败 %d 次，停止本次任务", consecutive_failures)
                        return 1
                    continue

                consecutive_failures = 0
                self.state.record_success()
                done += 1
                self.log.info("✅ 第 %d 条发布成功 | %s", i, self.state.describe(limit))

            self.log.info("=" * 70)
            self.log.info("任务结束：成功 %d 条 | %s", done, self.state.describe(limit))
            self.log.info("=" * 70)
            return 0
        finally:
            self.close()
