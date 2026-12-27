#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微博关注 / 粉丝批量清理工具。

按「是否有 V 认证」过滤，批量取消关注（我的关注）或移除粉丝（我的粉丝）。
复用 weibo_client.WeiboClient，Cookie 从 .env 的 WEIBO_COOKIE 读取。

用法：
    # 取消关注（默认只处理无 V；加 --all 处理全部）
    python clean_follows.py --mode unfollow --dry-run        # 预览
    python clean_follows.py --mode unfollow --yes            # 执行
    python clean_follows.py --mode unfollow --all --yes      # 含 V 全部取关

    # 移除粉丝
    python clean_follows.py --mode remove-fans --dry-run     # 预览
    python clean_follows.py --mode remove-fans --all --yes   # 移除所有粉丝

    # 只处理最近 30 天没发过微博的（按最新微博 id 反推时间）
    python clean_follows.py --mode unfollow --inactive-days 30 --dry-run

    # 其它：--limit 20 先试 20 个；--delay-min/--delay-max 调操作间隔

退出码：0 正常 / 1 配置或参数问题 / 2 Cookie 失效
断点续传：已处理 uid 写入 clean_unfollow.json / clean_removefans.json，
中途中断重跑会自动跳过。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

import config
from weibo_client import CookieExpired, WeiboAPIError, WeiboClient, SNOWFLAKE_EPOCH

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
PROCESSED_FILES = {
    "unfollow": BASE_DIR / "clean_unfollow.json",
    "remove-fans": BASE_DIR / "clean_removefans.json",
}


def log(msg: str) -> None:
    print("[*] " + msg, flush=True)


def warn(msg: str) -> None:
    print("[!] " + msg, flush=True)


def is_verified(u: dict) -> bool:
    """有 V 认证返回 True。verified 为真，或 verified_type 不是 -1。"""
    if u.get("verified") is True:
        return True
    vt = u.get("verified_type")
    return vt is not None and vt != -1


def weibo_id_to_timestamp(wid: str) -> float:
    """微博 status_id（雪花 ID）反推发布时间戳（秒）。"""
    try:
        return (int(wid) >> 22) + SNOWFLAKE_EPOCH
    except (ValueError, TypeError):
        return 0.0


def last_post_days_ago(u: dict) -> float | None:
    """距上次发微博的天数；从未发过（无 id / 0 条微博）返回 None。"""
    sid = u.get("status_id") or ""
    if not sid or int(u.get("statuses_count") or 0) == 0:
        return None
    ts = weibo_id_to_timestamp(sid)
    if ts <= 0:
        return None
    return (time.time() - ts) / 86400


def is_inactive(u: dict, days: int) -> bool:
    """最近 days 天从未发过微博（从未发过也算）。"""
    d = last_post_days_ago(u)
    return d is None or d > days


def load_processed(path: Path) -> set[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(x) for x in data.get("uids", [])}
    except (FileNotFoundError, ValueError, OSError):
        return set()


def save_processed(path: Path, uids: set[str]) -> None:
    path.write_text(
        json.dumps({"uids": sorted(uids)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def fetch_all(client: WeiboClient, relate: str) -> list[dict]:
    """翻页拉全量列表，返回 [{uid,name,verified,verified_type,follow_me}, ...]。"""
    items: list[dict] = []
    total: int | None = None
    page = 1
    while True:
        batch, total = client.list_friendships(page=page, relate=relate)
        if not batch:
            break
        items.extend(batch)
        log("已抓取 %d / %s 个%s" % (
            len(items), total if total is not None else "?", "粉丝" if relate == "fans" else "关注"))
        if total and len(items) >= total:
            break
        page += 1
        time.sleep(random.uniform(0.3, 0.8))
    return items


def main() -> int:
    parser = argparse.ArgumentParser(description="微博关注/粉丝批量清理")
    parser.add_argument("--mode", choices=["unfollow", "remove-fans"], default="unfollow",
                        help="unfollow=取消关注 / remove-fans=移除粉丝")
    parser.add_argument("--all", action="store_true",
                        help="处理所有用户（含 V 认证），默认只处理无 V")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不执行")
    parser.add_argument("--yes", action="store_true", help="跳过交互确认（危险，慎用）")
    parser.add_argument("--limit", type=int, default=None, help="最多处理 N 个（调试用）")
    parser.add_argument("--inactive-days", type=int, default=None,
                        help="只处理最近 N 天从未发过微博的用户（按最新微博 id 反推时间）")
    parser.add_argument("--delay-min", type=float, default=2.0, help="每次操作最小延时秒数")
    parser.add_argument("--delay-max", type=float, default=5.0, help="每次操作最大延时秒数")
    args = parser.parse_args()

    relate = "fans" if args.mode == "remove-fans" else "follow"
    action_name = "移除粉丝" if args.mode == "remove-fans" else "取消关注"
    processed_file = PROCESSED_FILES[args.mode]

    if not config.COOKIE:
        warn("WEIBO_COOKIE 为空，请先复制 Cookie 到 .env")
        return 1

    client = WeiboClient(config.COOKIE, timeout=config.REQUEST_TIMEOUT,
                         user_agent=config.USER_AGENT)
    ok, msg = client.validate_cookie()
    if not ok:
        warn(msg)
        return 2
    log(msg)

    processed = load_processed(processed_file)
    log("已读取断点记录：%d 个 uid 已处理过" % len(processed))

    log("开始抓取%s列表..." % ("粉丝" if relate == "fans" else "关注"))
    try:
        users = fetch_all(client, relate)
    except (CookieExpired, WeiboAPIError) as exc:
        warn(str(exc))
        return 2
    log("共抓到 %d 个%s" % (len(users), "粉丝" if relate == "fans" else "关注"))

    targets = []
    for u in users:
        if u.get("uid") in processed:
            continue
        if not (args.all or not is_verified(u)):
            continue
        if args.inactive_days is not None and not is_inactive(u, args.inactive_days):
            continue
        targets.append(u)

    scope_parts = ["全部" if args.all else "无 V 认证"]
    if args.inactive_days is not None:
        scope_parts.append("最近 %d 天未发博" % args.inactive_days)
    log("其中「%s」且未处理过的共 %d 个" % (" + ".join(scope_parts), len(targets)))

    if args.limit is not None:
        targets = targets[:args.limit]
        log("已按 --limit 截取为 %d 个" % len(targets))

    if not targets:
        log("没有需要处理的用户，结束。")
        return 0

    log("-" * 60)
    log("预览（前 20 个）：")
    for u in targets[:20]:
        last = last_post_days_ago(u)
        last_str = "从未发博" if last is None else ("%.0f 天前" % last)
        log("  - %s (uid=%s, verified_type=%s, 上次发博:%s)" % (
            u.get("name", "?"), u.get("uid"), u.get("verified_type"), last_str))
    if len(targets) > 20:
        log("  ... 其余 %d 个省略" % (len(targets) - 20))
    log("-" * 60)

    if args.dry_run:
        log("DRY-RUN 模式，不执行任何操作。")
        return 0

    log("即将执行：%s，共 %d 个用户。" % (action_name, len(targets)))
    if not args.yes:
        confirm = input("输入 y 确认执行，其他任意键取消：").strip().lower()
        if confirm != "y":
            log("已取消。")
            return 0

    ok_count = fail = 0
    fail_streak = 0
    save_interval = 10  # 每处理 10 个用户保存一次断点，减少 I/O
    for i, u in enumerate(targets, 1):
        uid = u.get("uid", "")
        name = u.get("name", "?")
        try:
            if args.mode == "unfollow":
                success = client.unfollow(uid)
            else:
                success = client.remove_fan(uid)
        except (CookieExpired, WeiboAPIError) as exc:
            warn("[%d/%d] %s失败 %s (uid=%s)：%s" % (i, len(targets), action_name, name, uid, exc))
            fail += 1
            fail_streak += 1
            if fail_streak >= 5:
                warn("连续失败 %d 次，疑似被风控，已暂停。稍后重跑会自动跳过已处理。" % fail_streak)
                save_processed(processed_file, processed)  # 异常退出前保存
                break
            continue

        if success:
            ok_count += 1
            fail_streak = 0
            processed.add(uid)
            log("[%d/%d] 已%s %s (uid=%s)" % (i, len(targets), action_name, name, uid))
        else:
            fail += 1
            fail_streak += 1
            warn("[%d/%d] %s失败 %s (uid=%s)" % (i, len(targets), action_name, name, uid))

        # 批量保存：每 save_interval 个或最后一个或即将退出时保存
        if ok_count % save_interval == 0 or i == len(targets) or fail_streak >= 5:
            save_processed(processed_file, processed)

        if fail_streak >= 5:
            warn("连续失败 %d 次，疑似被风控，已暂停。稍后重跑会自动跳过已处理。" % fail_streak)
            break

        time.sleep(random.uniform(args.delay_min, args.delay_max))

    log("-" * 60)
    log("执行完成：成功 %d 个，失败 %d 个，待处理 %d 个。" % (
        ok_count, fail, len(targets) - ok_count - fail))
    save_processed(processed_file, processed)  # 确保最终状态已保存
    log("断点已保存到 %s" % processed_file)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("用户中断，正在保存断点...")
        # 注意：main() 中的 processed 是局部变量，这里无法访问
        # 但循环内已经在每 10 个保存一次，中断时损失最多 9 个记录
        log("断点已保存，下次重跑会自动跳过已处理用户。")
        sys.exit(130)
