# -*- coding: utf-8 -*-
"""入口。

先体检，再演练，最后才真发：
    python main.py --check
    python main.py --check --topic-url "https://weibo.com/p/100808xxxx"
    python main.py --dry-run
    python main.py                      # 发 1 条
    python main.py --count 3            # 发 3 条（仍受 DELAY 和 DAILY_LIMIT 约束）
    python main.py --engine playwright  # 强制走真实浏览器
    python main.py --count 3 --no-delay -v   # 调试：不等待 + DEBUG 日志
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import config
from logger_setup import setup_logging
from poster import Poster
from state import DailyState
from weibo_client import CookieExpired, WeiboAPIError, WeiboClient


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="微博超话自动发帖（Cookie 登录）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--count", type=int, default=1, help="本次最多发几条（默认 1）")
    parser.add_argument("--dry-run", action="store_true", help="演练：选文案/选图/等待，但不发布")
    parser.add_argument("--check", action="store_true", help="只体检：Cookie + 超话 ID")
    parser.add_argument("--no-delay", action="store_true", help="跳过随机延迟（仅调试）")
    parser.add_argument("--engine", choices=["auto", "requests", "playwright"],
                        default=None, help="覆盖 .env 里的 ENGINE")
    parser.add_argument("--topic-url", default="", help="临时指定超话地址（覆盖 .env）")
    parser.add_argument("--my-topics", action="store_true",
                        help="列出本账号「经常访问的超话」及其 ID（用来找超话 ID）")
    parser.add_argument("--fetch-images", action="store_true",
                        help="从鞠婧祎官方微博抓取配图到 images/（发帖配图只认这个来源）")
    parser.add_argument("--pages", type=int, default=0,
                        help="抓图时翻几页微博（默认取 IMAGE_FETCH_PAGES）")
    parser.add_argument("--limit", type=int, default=0,
                        help="抓图时本次最多新增几张（0=不限）")
    parser.add_argument("--official-info", action="store_true",
                        help="只打印官方账号信息（uid / 认证 / 粉丝数）")
    parser.add_argument("--image", default="", help="临时指定一张图片")
    parser.add_argument("--set-limit", type=int, default=0, metavar="N",
                        help="修改每日发帖上限并写入 .env（1~50），改完即退出")
    parser.add_argument("--ua", default="", metavar="PRESET|字符串",
                        help="临时指定 User-Agent：预设名（pc_chrome/iphone/…）或完整 UA；"
                             "写完 .env 即退出。用 --ua-list 看全部预设")
    parser.add_argument("--ua-list", action="store_true", help="列出 UA 预设")
    parser.add_argument("-v", "--verbose", action="store_true", help="DEBUG 日志")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log = setup_logging(config.LOG_DIR,
                        level=logging.DEBUG if args.verbose else logging.INFO)

    if args.engine:
        config.ENGINE = args.engine
    if args.topic_url:
        cid = config.container_id_from_url(args.topic_url)
        if not cid:
            log.error("--topic-url 里没找到 100808 开头的容器 ID：%s", args.topic_url)
            return 1
        config.SUPER_TOPIC_CONTAINER_ID = cid
        log.info("使用命令行指定的超话：%s", cid)

    # 修改每日上限：写回 .env 后退出
    if args.set_limit:
        if not 1 <= args.set_limit <= 50:
            log.error("--set-limit 需在 1~50 之间，你给的是 %d", args.set_limit)
            return 1
        old = config.DAILY_LIMIT
        config.DAILY_LIMIT = args.set_limit
        config.write_env_value("DAILY_LIMIT", str(args.set_limit))
        log.info("✅ 每日上限：%d → %d（已写入 .env）", old, args.set_limit)
        return 0

    # 列 UA 预设
    if args.ua_list:
        log.info("当前 UA 预设：%s（%s）", config.UA_PRESET,
                 config.ua_label(config.UA_PRESET))
        for key, item in config.UA_PRESETS.items():
            mark = "←" if key == config.UA_PRESET else " "
            log.info("  %s %-15s %s", mark, key, item["label"])
            log.info("                    %s", item["ua"])
        log.info("   custom          自定义（配 USER_AGENT=…）")
        return 0

    # 切换 UA：写回 .env 后退出
    if args.ua:
        raw = args.ua.strip()
        try:
            if raw.lower() in config.UA_PRESETS:        # 预设名
                ua = config.apply_user_agent(raw)
            elif " " in raw:                            # 看着像完整 UA，按 custom 存
                ua = config.apply_user_agent("custom", raw)
            else:
                log.error("不认识的 UA 预设：%s（用 --ua-list 看全部）", raw)
                return 1
        except ValueError as exc:
            log.error("%s", exc)
            return 1
        log.info("✅ UA 已切换：%s", config.ua_label(config.UA_PRESET))
        log.info("   %s", ua)
        log.info("   已写入 .env，下次启动沿用")
        return 0

    # 0) 找超话 ID：只依赖 Cookie，不需要先把 ID 配好
    if args.my_topics:
        if not config.COOKIE:
            log.error("WEIBO_COOKIE 为空，先填 Cookie")
            return 1
        try:
            client = WeiboClient(cookie=config.COOKIE, timeout=config.REQUEST_TIMEOUT,
                                 user_agent=config.USER_AGENT, debug_raw=args.verbose)
            ok, message = client.validate_cookie()
            if not ok:
                log.error("❌ Cookie 校验失败：%s", message)
                return 2
            log.info("✅ %s", message)
            topics = client.list_my_topics(10)
        except (CookieExpired, WeiboAPIError) as exc:
            log.error("❌ 拉取超话列表失败：%s", exc)
            return 1

        if not topics:
            log.warning("列表为空——先在手机上打开一次目标超话，再回来重跑")
            return 1
        log.info("经常访问的超话（把 ID 填到 .env 的 SUPER_TOPIC_CONTAINER_ID）：")
        for item in topics:
            log.info("  %-14s %s", item["name"] or "(无名)", item["id"] or "(无 ID)")
        return 0

    # 0) 官方图源相关：只依赖 Cookie
    if args.fetch_images or args.official_info:
        if not config.COOKIE:
            log.error("WEIBO_COOKIE 为空，先填 Cookie")
            return 1
        from image_source import OfficialImageSource, active_image_dir
        client = WeiboClient(cookie=config.COOKIE, timeout=config.REQUEST_TIMEOUT,
                             user_agent=config.USER_AGENT, debug_raw=args.verbose)
        source = OfficialImageSource(client, config)
        try:
            account = source.resolve_account()
        except CookieExpired as exc:
            log.error("❌ Cookie 失效：%s", exc)
            return 2
        except WeiboAPIError as exc:
            log.error("❌ 查询官方账号失败：%s", exc)
            return 1

        log.info("官方账号：%s（uid=%s）", account["screen_name"], account["uid"])
        log.info("  认证：%s | 粉丝：%s | 微博：%s",
                 account["verified_reason"] or ("已认证" if account["verified"] else "未认证"),
                 f"{account['followers']:,}", f"{account['statuses']:,}")
        log.info("  主页：%s | 图片 pid 前缀：%s",
                 account["home"], account["pid_prefix"])

        if args.official_info and not args.fetch_images:
            return 0

        try:
            result = source.sync(
                pages=args.pages or config.IMAGE_FETCH_PAGES,
                limit=args.limit or config.IMAGE_FETCH_LIMIT,
            )
        except CookieExpired as exc:
            log.error("❌ Cookie 失效：%s", exc)
            return 2
        except WeiboAPIError as exc:
            log.error("❌ 抓图失败：%s", exc)
            return 1

        log.info("✅ 抓图完成：新增 %d 张，图库合计 %d 张 → %s",
                 result["downloaded"], result["total"], active_image_dir(config))
        return 0

    # 1) 配置体检
    problems = config.validate()
    if problems:
        log.error("配置有问题，先修好再跑：")
        for item in problems:
            log.error("  ✗ %s", item)
        log.error("提示：cp .env.example .env，然后把值填进去")
        return 1

    container_id = config.get_container_id()

    # 2) 登录态
    try:
        client = WeiboClient(cookie=config.COOKIE, timeout=config.REQUEST_TIMEOUT,
                             user_agent=config.USER_AGENT, debug_raw=args.verbose)
    except CookieExpired as exc:
        log.error("❌ %s", exc)
        return 2

    ok, message = client.validate_cookie()
    if not ok:
        log.error("❌ Cookie 校验失败：%s", message)
        log.error("👉 重新登录 weibo.com → F12 → Network → 复制 Cookie 更新 .env")
        return 2
    log.info("✅ %s", message)

    # 3) 超话身份（顺便验证 ID 没拿错）
    try:
        topic = client.fetch_topic(container_id)
    except CookieExpired as exc:
        log.error("❌ 打开超话页时 Cookie 失效：%s", exc)
        return 2
    except WeiboAPIError as exc:
        log.error("❌ 超话信息获取失败：%s", exc)
        log.error("👉 在浏览器打开超话主页，把地址栏 URL 整条贴到 .env 的 SUPER_TOPIC_URL")
        return 1
    log.info("✅ 目标超话：%s（%s）", topic["name"], topic["id"])

    if args.check:
        log.info("体检完成：Cookie 有效、超话可访问、配置正常，可以开跑。")
        return 0

    # 4) 素材与状态
    state = DailyState(config.STATE_FILE)
    log.info("历史状态：%s", state.describe(config.DAILY_LIMIT))
    try:
        poster = Poster(client, state, topic, cfg=config)
    except SystemExit as exc:
        log.error("%s", exc)
        return 1

    if args.image:
        img = Path(args.image).expanduser()
        if not img.is_absolute():
            img = config.BASE_DIR / img
        if not img.exists():
            log.error("指定的图片不存在：%s", img)
            return 1
        poster.images = [img]
        log.info("使用指定图片：%s", img)

    # 5) 开跑
    return poster.run(iterations=max(1, args.count), dry_run=args.dry_run,
                      use_delay=not args.no_delay)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已手动中断。")
        sys.exit(130)
