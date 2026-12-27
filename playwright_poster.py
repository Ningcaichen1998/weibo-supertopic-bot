# -*- coding: utf-8 -*-
"""Playwright 发帖引擎（推荐 / 稳定路径）。

为什么要用它：
  微博新版 PC 端发帖时，前端会给请求挂一个 `fp` 参数——由
  passport.sinaimg.cn/js/fp/*.umd.js（window.wbBotDetector）算出的浏览器指纹，
  纯脚本伪造不了；被判定机器行为时还会弹易盾（yidun）滑块。
  真实浏览器里这些 JS 会自己跑起来，所以「用人手一样的操作点 UI」是唯一稳的办法。

流程（和真人完全一致）：
  打开 https://weibo.com/p/<容器ID> → 点「发帖」→ 输入正文 → 传图 → 点「发送」
  → 等结果（若弹滑块，可见模式下你可以自己拖一下，脚本会等你）

准备：
  pip install playwright && playwright install chromium
"""
from __future__ import annotations

import logging
import os
import random
import sys
import time
from pathlib import Path

import config
from weibo_client import parse_cookie_string

# frozen（打包成 exe）时：浏览器内核随包放在 exe 同目录的 browsers/ 下，
# 用 PLAYWRIGHT_BROWSERS_PATH 告诉 playwright 去哪里找，否则它只会找默认的
# %LOCALAPPDATA%\ms-playwright（换台机器可能没有）。用户自己设的环境变量优先。
if getattr(sys, "frozen", False):
    _bundled = Path(sys.executable).resolve().parent / "browsers"
    if _bundled.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(_bundled))

# Cookie 属性名，注入浏览器时要剔除
COOKIE_ATTRS = {"path", "domain", "expires", "max-age", "httponly",
                "secure", "samesite", "priority", "size"}

CHALLENGE_HINTS = ("验证码", "滑块", "拖动滑块", "安全验证", "操作频繁",
                   "帐号异常", "账号异常", "内容为空", "关注超话后才能发帖")


class BrowserPoster:
    """一个浏览器上下文，反复发多条，避免每条都重启浏览器。"""

    def __init__(self, container_id: str, topic_name: str = "", cfg=config):
        self.log = logging.getLogger("weibo.browser")
        self.cid = container_id
        self.topic_name = topic_name
        self.cfg = cfg
        self._pw = None
        self._browser = None
        self._context = None
        self.page = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError("没装 playwright：pip install playwright && playwright install chromium")

        cookies = self._cookies()
        if not cookies:
            raise RuntimeError("Cookie 解析为空，检查 .env")

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=self.cfg.HEADLESS,
            slow_mo=self.cfg.SLOW_MO,
            args=["--disable-blink-features=AutomationControlled"],
        )
        self._context = self._browser.new_context(
            viewport={"width": 1440, "height": 900},
            user_agent=self.cfg.USER_AGENT,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
        )
        self._context.add_cookies(cookies)
        self.page = self._context.new_page()
        self.log.info("浏览器已启动（headless=%s），注入 %d 个 cookie",
                      self.cfg.HEADLESS, len(cookies))

    def close(self) -> None:
        for obj, name in ((self._context, "context"), (self._browser, "browser")):
            try:
                obj and obj.close()
            except Exception:               # noqa: BLE001
                self.log.debug("关闭 %s 失败", name, exc_info=True)
        try:
            self._pw and self._pw.stop()
        except Exception:                   # noqa: BLE001
            pass

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------
    def _cookies(self) -> list[dict]:
        jar = parse_cookie_string(self.cfg.COOKIE)
        return [
            {"name": k, "value": v, "domain": ".weibo.com", "path": "/"}
            for k, v in jar.items()
            if k.lower() not in COOKIE_ATTRS and v
        ]

    def _click_first(self, selectors: list[str], timeout: int = 8000,
                     what: str = "按钮") -> str:
        last_error = None
        for selector in selectors:
            try:
                locator = self.page.locator(selector).first
                locator.wait_for(state="visible", timeout=timeout)
                locator.click()
                return selector
            except Exception as exc:         # noqa: BLE001 - 选择器失配是常态
                last_error = exc
        raise RuntimeError(f"点不到{what}，尝试过的选择器：{selectors}（{last_error}）")

    def _type_like_human(self, text: str) -> None:
        # 逐字输入，间隔 40~110ms；比 fill() 更像真人，也避免触发输入校验
        self.page.keyboard.type(text, delay=random.randint(40, 110))

    # ------------------------------------------------------------------
    # 一条帖
    # ------------------------------------------------------------------
    def post(self, text: str, image: Path | None = None) -> None:
        """发布一条。成功返回 None；失败抛异常（CookieExpired / RuntimeError）。"""
        url = f"https://weibo.com/p/{self.cid}"
        self.log.info("打开超话：%s", url)
        self.page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.NAV_TIMEOUT)
        self.page.wait_for_timeout(2500)

        if "passport.weibo.com" in self.page.url or "/login" in self.page.url:
            raise PermissionError("Cookie 已失效（被重定向到登录页）")

        # 1) 发帖入口
        clicked = self._click_first([
            "div:has-text('发帖') >> nth=-1",
            "button:has-text('发帖')",
            "[class*='banner'] :text('发帖')",
            "text=发帖",
        ], what="「发帖」入口")
        self.log.info("已点击发帖入口（%s）", clicked)
        self.page.wait_for_timeout(1800)

        # 2) 正文
        typed = False
        for selector in ("div[contenteditable='true']", "textarea"):
            locator = self.page.locator(selector).last
            try:
                locator.wait_for(state="visible", timeout=6000)
                locator.click()
                self._type_like_human(text)
                typed = True
                break
            except Exception:                # noqa: BLE001
                continue
        if not typed:
            shot = self.cfg.LOG_DIR / f"fail_no_editor_{int(time.time())}.png"
            self.page.screenshot(path=str(shot))
            raise RuntimeError(f"找不到正文输入框（前端可能改版，见 {shot}）")
        self.log.info("正文已输入（%d 字）", len(text))

        # 3) 配图
        if image:
            try:
                self.page.locator("input[type='file']").last.set_input_files(str(image))
                self.log.info("已提交图片：%s，等待上传…", image.name)
                self.page.wait_for_timeout(4500)
            except Exception as exc:         # noqa: BLE001
                self.log.warning("传图失败，改发纯文字：%s", exc)

        # 4) 发送
        self._click_first(["button:has-text('发送')", "button:has-text('发布')",
                           "text=发送"], timeout=8000, what="「发送」按钮")
        self.log.info("已点击发送，等待结果…")

        self._wait_result()

    def _wait_result(self) -> None:
        """等发布结果；若卡在验证码，可见模式下等人工处理。"""
        deadline_ms = self.cfg.POST_WAIT * 1000
        waited = 0
        while waited < deadline_ms:
            self.page.wait_for_timeout(1500)
            waited += 1500
            body = self.page.inner_text("body")

            if any(word in body for word in ("发布成功", "发送成功", "已发布")):
                self.log.info("页面提示发布成功")
                return

            challenge = next((w for w in CHALLENGE_HINTS if w in body), None)
            if challenge:
                if challenge == "关注超话后才能发帖":
                    raise RuntimeError("账号还没关注这个超话 —— 先手动关注再发帖")
                if self.cfg.HEADLESS:
                    raise RuntimeError(f"触发风控（{challenge}），headless 无法处理，"
                                       "请把 HEADLESS=false 再跑一次")
                self.log.warning("检测到「%s」，请在浏览器里手动完成后继续等待…", challenge)

            # 输入框消失 = 编辑器关闭，通常代表发送成功
            if self.page.locator("div[contenteditable='true']").count() == 0:
                self.log.info("编辑器已关闭，判定发布成功")
                return

        # 超时也不一定是失败（可能是审核中），截图留证
        shot = self.cfg.LOG_DIR / f"fail_timeout_{int(time.time())}.png"
        self.page.screenshot(path=str(shot))
        raise RuntimeError(f"等了 {self.cfg.POST_WAIT} 秒没等到成功提示，"
                           f"截图：{shot}")
