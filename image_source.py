# -*- coding: utf-8 -*-
"""配图来源：只从「鞠婧祎官方微博主页」抓图。

为什么单独一个模块
------------------
之前 poster 是直接扫 images/ 目录，谁往里面丢图都会被拿去发。粉丝超话配图
有讲究（不能混进别人的图、不能混进二改图），所以把「图从哪来」这件事
变成可追溯的：

    images/_official_manifest.json  记录每张图的 pid / 原微博 / 发布时间
    images/<pid>.jpg                文件本身，文件名就是微博图床 pid

发帖时只认 manifest 里登记过的文件，目录里来历不明的图一律不用。

归属校验（三重）
----------------
1. 只取她自己发的微博（跳过转发，retweeted_status 存在即跳过）
2. 图片 pid 前缀必须等于她头像的 pid 前缀（`0040jbad`）——
   微博图床 pid 前 8 位是上传者标识，这是最硬的溯源证据
3. 落盘后校验字节头确实是图片，且尺寸达标

实测接口（2026-11 验证）
------------------------
    GET /ajax/profile/info?screen_name=鞠婧祎        → uid=3669102477（红V 歌手、演员）
    GET /ajax/statuses/mymblog?uid=<uid>&page=N     → data.list[]，含 pic_ids / pic_infos
    图片直链：pic_infos[pid].largest.url（约 2048px）
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests

import config
from weibo_client import CookieExpired, WeiboAPIError, WeiboClient

MANIFEST_NAME = "_official_manifest.json"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}

# 已知官方账号（screen_name → uid），网络查不到时的兜底
KNOWN_OFFICIAL = {"鞠婧祎": "3669102477"}


@dataclass
class OfficialImage:
    pid: str
    url: str
    width: int = 0
    height: int = 0
    post_id: str = ""
    post_url: str = ""
    created_at: str = ""
    caption: str = ""

    @property
    def filename(self) -> str:
        ext = Path(urlparse(self.url).path).suffix.lower() or ".jpg"
        if ext not in IMAGE_SUFFIXES:
            ext = ".jpg"
        return f"{self.pid}{ext}"

    def to_dict(self) -> dict:
        return {
            "pid": self.pid, "url": self.url, "width": self.width,
            "height": self.height, "post_id": self.post_id,
            "post_url": self.post_url, "created_at": self.created_at,
            "caption": self.caption, "file": self.filename,
        }


# ---------------------------------------------------------------------------
# manifest 读写
# ---------------------------------------------------------------------------
def _sanitize_name(name: str) -> str:
    """把昵称转成安全的文件夹名。"""
    name = re.sub(r'[\\/:*?"<>|\s]', "_", name or "").strip("_")
    return name[:60] or "_default"


def active_image_dir(cfg=config) -> Path:
    """当前图源博主的图片目录：images/<uid>/（无 uid 时用昵称）。

    每个博主一个文件夹，切换图源时不清空旧博主的图，下次切回来直接复用。
    """
    uid = (getattr(cfg, "OFFICIAL_UID", "") or "").strip()
    name = (getattr(cfg, "OFFICIAL_SCREEN_NAME", "") or "").strip()
    # uid 丢失时，若昵称是已知账号，则回退用其 uid 目录，避免旧图库"消失"
    if not uid and name:
        uid = KNOWN_OFFICIAL.get(name, "")
    if uid:
        return Path(cfg.IMAGE_PATH) / uid
    return Path(cfg.IMAGE_PATH) / (_sanitize_name(name) if name else "_default")


def manifest_path(cfg=config) -> Path:
    return active_image_dir(cfg) / MANIFEST_NAME


_migrated = False
_migrated_lock = threading.Lock()


def migrate_legacy_library(cfg=config) -> None:
    """把旧的 images/ 根目录图库一次性迁移到按博主分文件夹的新结构。

    旧结构：images/_official_manifest.json + images/<pid>.jpg
    新结构：images/<uid 或昵称>/_official_manifest.json + images/<uid>/<pid>.jpg
    """
    global _migrated
    with _migrated_lock:
        if _migrated:
            return
        _migrated = True

    legacy_manifest = Path(cfg.IMAGE_PATH) / MANIFEST_NAME
    if not legacy_manifest.exists():
        return
    try:
        data = json.loads(legacy_manifest.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return

    account = data.get("account") or {}
    uid = str(account.get("uid") or "").strip()
    name = str(account.get("screen_name") or "").strip()
    if not uid and not name:
        return

    target_dir = Path(cfg.IMAGE_PATH) / (uid or _sanitize_name(name))
    if (target_dir / MANIFEST_NAME).exists():
        return                              # 已迁移过，跳过

    # 迁移后把 uid 写回 config，让 active_image_dir 用 uid（和迁移目标一致）
    if uid and not (getattr(cfg, "OFFICIAL_UID", "") or "").strip():
        cfg.OFFICIAL_UID = uid
        write_env = getattr(cfg, "write_env_value", None)
        if callable(write_env):
            write_env("OFFICIAL_UID", uid)

    target_dir.mkdir(parents=True, exist_ok=True)
    legacy_manifest.rename(target_dir / MANIFEST_NAME)
    for f in Path(cfg.IMAGE_PATH).glob("*"):
        if f.is_file() and f.suffix.lower() in IMAGE_SUFFIXES:
            f.rename(target_dir / f.name)
    # 缓存目录（缩略图/上传压缩）直接丢弃，可重新生成
    for sub in ("_thumbs", "_upload"):
        shutil.rmtree(Path(cfg.IMAGE_PATH) / sub, ignore_errors=True)
    logging.getLogger("weibo.images").info(
        "旧图库已迁移到按博主分文件夹：%s", target_dir)


def load_manifest(cfg=config) -> dict:
    migrate_legacy_library(cfg)
    path = manifest_path(cfg)
    if not path.exists():
        return {"account": {}, "images": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {"account": {}, "images": {}}
    data.setdefault("account", {})
    data.setdefault("images", {})
    return data


def save_manifest(data: dict, cfg=config) -> None:
    path = manifest_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# 供 poster 调用：只返回「官方来源 + 已登记 + 文件在盘上」的图
# ---------------------------------------------------------------------------
def load_official_images(cfg=config) -> list[Path]:
    image_dir = active_image_dir(cfg)
    data = load_manifest(cfg)
    verified: list[Path] = []
    for pid, meta in (data.get("images") or {}).items():
        name = meta.get("file") or f"{pid}.jpg"
        path = image_dir / name
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES:
            verified.append(path)
    return sorted(verified)


# ---------------------------------------------------------------------------
# 抓取器
# ---------------------------------------------------------------------------
class OfficialImageSource:
    def __init__(self, client: WeiboClient, cfg=config):
        self.log = logging.getLogger("weibo.images")
        self.client = client
        self.cfg = cfg
        self.account: dict = {}

    # -- 1. 定位官方账号 -------------------------------------------------
    def resolve_account(self, screen_name: str | None = None) -> dict:
        name = (screen_name or getattr(self.cfg, "OFFICIAL_SCREEN_NAME", "") or "鞠婧祎").strip()
        resp = self.client.session.get(
            self.client.ep.profile_api, params={"screen_name": name},
            timeout=self.client.timeout,
            headers=self.client._headers(referer="https://weibo.com/"),
        )
        if resp.status_code >= 400:
            raise WeiboAPIError(f"查询官方账号失败（HTTP {resp.status_code}）",
                                resp.status_code, resp.text[:400])
        data = resp.json()
        if str(data.get("ok")) != "1" or not data.get("data"):
            raise WeiboAPIError(f"查询官方账号失败：{str(data)[:200]}", resp.status_code)

        user = data["data"].get("user") or {}
        uid = str(user.get("id") or user.get("idstr") or "")
        if not uid:
            raise WeiboAPIError("接口没返回 uid")

        avatar = str(user.get("profile_image_url") or "")
        prefix = Path(urlparse(avatar).path).stem[:8] if avatar else ""

        self.account = {
            "uid": uid,
            "screen_name": user.get("screen_name") or name,
            "verified": bool(user.get("verified")),
            "verified_type": user.get("verified_type"),
            "verified_reason": user.get("verified_reason") or "",
            "followers": user.get("followers_count") or 0,
            "statuses": user.get("statuses_count") or 0,
            "avatar": avatar,
            "pid_prefix": prefix,
            "home": f"https://weibo.com/u/{uid}",
            "resolved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.log.info("官方账号：%s（uid=%s，%s，粉丝 %s）",
                      self.account["screen_name"], uid,
                      self.account["verified_reason"] or "未认证",
                      f"{self.account['followers']:,}")
        return self.account

    # -- 2. 翻页收集图片元信息 -------------------------------------------
    def collect(self, pages: int = 3, on_progress=None) -> list[OfficialImage]:
        if not self.account:
            self.resolve_account()

        uid = self.account["uid"]
        prefix = self.account.get("pid_prefix") or ""
        min_side = int(getattr(self.cfg, "IMAGE_MIN_SIDE", 600))

        found: dict[str, OfficialImage] = {}
        skipped = {"repost": 0, "small": 0, "prefix": 0, "nonpic": 0}

        for page in range(1, max(1, pages) + 1):
            try:
                resp = self.client.session.get(
                    self.client.ep.mymblog_api, params={"uid": uid, "page": page, "feature": 0},
                    timeout=self.client.timeout,
                    headers=self.client._headers(referer=self.account["home"]),
                )
            except requests.RequestException as exc:
                raise WeiboAPIError(f"拉取微博第 {page} 页失败：{exc}")

            self.client._guard_login(resp, f"微博第 {page} 页")
            if resp.status_code >= 400:
                self.log.warning("第 %d 页返回 HTTP %s，停止翻页", page, resp.status_code)
                break

            data = resp.json()
            posts = (data.get("data") or {}).get("list") or []
            if not posts:
                self.log.info("第 %d 页没有更多微博，结束", page)
                break

            for post in posts:
                # 只认她自己发的，跳过转发
                if post.get("retweeted_status"):
                    skipped["repost"] += 1
                    continue

                pic_ids = post.get("pic_ids") or []
                infos = post.get("pic_infos") or {}
                if not pic_ids:
                    continue

                mblogid = str(post.get("mblogid") or "")
                post_url = f"https://weibo.com/{uid}/{mblogid}" if mblogid else ""
                caption = re.sub(r"\s+", " ", str(post.get("text_raw") or "")).strip()[:80]

                for pid in pic_ids:
                    info = infos.get(pid) or {}
                    if info.get("type") and info["type"] != "pic":
                        skipped["nonpic"] += 1
                        continue

                    large = info.get("largest") or {}
                    url = large.get("url") or ""
                    if not url:
                        orig = info.get("original") or {}
                        url = orig.get("url") or ""
                    if not url:
                        continue

                    w = int(large.get("width") or 0)
                    h = int(large.get("height") or 0)
                    if w and h and min(w, h) < min_side:
                        skipped["small"] += 1
                        continue

                    # 归属校验：pid 前 8 位 = 上传者标识
                    if prefix and not str(pid).startswith(prefix):
                        skipped["prefix"] += 1
                        self.log.debug("跳过非本人上传的图：%s", pid)
                        continue

                    if pid in found:
                        continue
                    found[pid] = OfficialImage(
                        pid=pid, url=url, width=w, height=h,
                        post_id=mblogid, post_url=post_url,
                        created_at=str(post.get("created_at") or ""),
                        caption=caption,
                    )

            self.log.info("第 %d/%d 页：累计 %d 张（跳过 转发%d 小图%d 非图%d 前缀不符%d）",
                          page, pages, len(found), skipped["repost"], skipped["small"],
                          skipped["nonpic"], skipped["prefix"])
            if on_progress:
                on_progress(page, pages, len(found))

            if page < pages:
                time.sleep(0.8)          # 翻页间小憩，别把接口当压测

        return sorted(found.values(), key=lambda x: x.created_at, reverse=True)

    # -- 3. 下载落盘 -----------------------------------------------------
    def download(self, images: list[OfficialImage], limit: int = 0,
                 on_progress=None) -> dict:
        image_dir = active_image_dir(self.cfg)
        image_dir.mkdir(parents=True, exist_ok=True)
        data = load_manifest(self.cfg)
        data["account"] = self.account

        known = data["images"]
        todo = [it for it in images if not (image_dir / it.filename).is_file()]
        if limit and limit > 0:
            todo = todo[:limit]

        self.log.info("待下载 %d 张（已存在 %d 张）",
                      len(todo), len(images) - len(todo))

        ok = 0
        failed: list[str] = []
        for idx, item in enumerate(todo, 1):
            target = image_dir / item.filename
            try:
                resp = self.client.session.get(
                    item.url, timeout=max(self.client.timeout, 40),
                    headers={"User-Agent": self.cfg.USER_AGENT,
                             "Referer": self.account.get("home") or "https://weibo.com/"},
                )
                if resp.status_code != 200:
                    raise WeiboAPIError(f"HTTP {resp.status_code}")
                raw = resp.content
                if len(raw) < 1024:
                    raise WeiboAPIError(f"文件过小（{len(raw)} 字节），可能是错误页")
                if not _looks_like_image(raw):
                    raise WeiboAPIError("返回内容不是图片")

                tmp = target.with_suffix(target.suffix + ".part")
                tmp.write_bytes(raw)
                tmp.replace(target)
                ok += 1

                entry = item.to_dict()
                entry["bytes"] = len(raw)
                entry["downloaded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                known[item.pid] = entry

                if idx % 5 == 0 or idx == len(todo):
                    save_manifest(data, self.cfg)
                self.log.info("[%d/%d] %s（%.0f KB）", idx, len(todo),
                              item.filename, len(raw) / 1024)
            except Exception as exc:              # noqa: BLE001 - 单张失败不影响其它
                failed.append(f"{item.pid}: {exc}")
                self.log.warning("[%d/%d] 下载失败 %s：%s", idx, len(todo), item.pid, exc)

            if on_progress:
                on_progress(idx, len(todo), item.filename)
            time.sleep(0.25)                      # 图床也别打太急

        save_manifest(data, self.cfg)
        self.log.info("下载完成：成功 %d，失败 %d，图库共 %d 张",
                      ok, len(failed), len(known))
        return {
            "downloaded": ok,
            "failed": len(failed),
            "failed_items": failed[:10],
            "total": len(known),
            "account": self.account,
        }

    # -- 4. 一步到位 -----------------------------------------------------
    def sync(self, pages: int = 3, limit: int = 0,
             screen_name: str | None = None, on_progress=None) -> dict:
        self.resolve_account(screen_name)
        images = self.collect(pages=pages, on_progress=on_progress)
        return self.download(images, limit=limit, on_progress=on_progress)


def _looks_like_image(raw: bytes) -> bool:
    if raw[:2] == b"\xff\xd8":                    # jpeg
        return True
    if raw[:8] == b"\x89PNG\r\n\x1a\n":           # png
        return True
    if raw[:6] in (b"GIF87a", b"GIF89a"):         # gif
        return True
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":  # webp
        return True
    return False


# ---------------------------------------------------------------------------
# 上传前压缩
# ---------------------------------------------------------------------------
def prepare_for_upload(path: Path, cfg=config) -> Path:
    """原图动辄 3~5MB，转 base64 后更大，传得慢还容易超时。

    这里等比缩到 MAX_UPLOAD_WIDTH 以内并重编码，结果缓存在 images/_upload/，
    原图保持不动（溯源用）。压缩失败就退回原图，不阻断发帖。
    """
    max_width = int(getattr(cfg, "IMAGE_MAX_UPLOAD_WIDTH", 1600))
    quality = int(getattr(cfg, "IMAGE_JPEG_QUALITY", 88))
    path = Path(path)

    if max_width <= 0 or path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
        return path

    try:
        from PIL import Image
    except ImportError:
        return path

    cache_dir = path.parent / "_upload"
    cached = cache_dir / f"{path.stem}_{max_width}q{quality}.jpg"
    if cached.is_file() and cached.stat().st_mtime >= path.stat().st_mtime:
        return cached

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        with Image.open(path) as raw_img:
            rgb_img = raw_img.convert("RGB")
            if rgb_img.width > max_width:
                ratio = max_width / float(rgb_img.width)
                resized = rgb_img.resize(
                    (max_width, max(1, int(rgb_img.height * ratio))), Image.LANCZOS)
            else:
                resized = rgb_img
            resized.save(cached, "JPEG", quality=quality, optimize=True, progressive=True)
            resized.close()
            rgb_img.close()
        if cached.stat().st_size >= path.stat().st_size:
            cached.unlink(missing_ok=True)
            return path
        return cached
    except Exception:                              # noqa: BLE001 - 压缩失败不影响发帖
        return path



# ---------------------------------------------------------------------------
# 直接跑：python image_source.py --pages 3
# ---------------------------------------------------------------------------
def _cli() -> int:
    import argparse
    from logger_setup import setup_logging

    parser = argparse.ArgumentParser(description="从鞠婧祎官方微博抓取配图")
    parser.add_argument("--pages", type=int, default=3, help="翻几页微博（每页约 20 条）")
    parser.add_argument("--limit", type=int, default=0, help="本次最多下载几张（0=不限）")
    parser.add_argument("--name", default="", help="官方账号昵称，默认取 config")
    args = parser.parse_args()

    log = setup_logging(config.LOG_DIR)
    if not config.COOKIE:
        log.error("WEIBO_COOKIE 为空，先填 .env")
        return 1

    client = WeiboClient(cookie=config.COOKIE, timeout=config.REQUEST_TIMEOUT,
                         user_agent=config.USER_AGENT)
    try:
        result = OfficialImageSource(client, config).sync(
            pages=args.pages, limit=args.limit, screen_name=args.name or None)
    except CookieExpired as exc:
        log.error("❌ Cookie 失效：%s", exc)
        return 2
    except WeiboAPIError as exc:
        log.error("❌ 抓取失败：%s", exc)
        return 1

    log.info("完成：新增 %d 张，图库合计 %d 张 → %s",
             result["downloaded"], result["total"], active_image_dir(config))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
