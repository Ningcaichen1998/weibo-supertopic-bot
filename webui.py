# -*- coding: utf-8 -*-
"""本地 Web 控制台（Flask）。

    python webui.py            # 自动打开 http://127.0.0.1:5000
    python webui.py --port 8080 --no-browser

只监听 127.0.0.1，不对外暴露——因为进程里握着你的 Cookie。
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import random
import re
import shutil
import sys
import threading
import time
import webbrowser
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from flask import Flask, jsonify, request, send_file, render_template, g

import config
import main as cli
from image_source import (load_manifest, load_official_images, active_image_dir,
                          KNOWN_OFFICIAL, OfficialImageSource)
from logger_setup import register_extra_handler, setup_logging
from state import DailyState
from weibo_client import CookieExpired, WeiboAPIError, WeiboClient

app = Flask(__name__, static_folder="static", template_folder="templates")
if getattr(sys, "frozen", False):
    # 打包成 exe 后：模板与静态资源在 PyInstaller 的临时解压目录里
    _base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    app = Flask(__name__, static_folder=str(_base / "static"),
                template_folder=str(_base / "templates"))
try:
    app.json.ensure_ascii = False          # Flask 2.3+
except Exception:                          # noqa: BLE001 - 老版本走配置项
    app.config["JSON_AS_ASCII"] = False


@app.before_request
def _before_full_log():
    """完全日志开启时，记录请求起止信息。"""
    if not _full_log["enabled"]:
        return None
    g._fl_start = time.time()
    g._fl_body = request.get_data(as_text=True)[:2000]
    return None


@app.after_request
def _after_full_log(resp):
    """完全日志开启时，记录每个请求的完整信息（路径/参数/body/状态码/耗时）。"""
    if _full_log["enabled"]:
        start = getattr(g, "_fl_start", time.time())
        elapsed = time.time() - start
        body = getattr(g, "_fl_body", "")[:1000]
        _full_log_write(
            f"HTTP {request.method} {request.path} "
            f"params={request.args.to_dict()} body={body!r} "
            f"-> {resp.status_code} ({elapsed:.3f}s)")
    return resp


LOG_LEVEL_ORDER = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
SHORT_LEVEL = {"WARNING": "WARN", "CRITICAL": "CRIT"}


# ---------------------------------------------------------------------------
# 日志缓冲（给前端轮询）
# ---------------------------------------------------------------------------
class BufferHandler(logging.Handler):
    def __init__(self, maxlen: int = 4000):
        super().__init__()
        self._buf: collections.deque = collections.deque(maxlen=maxlen)
        self._seq = 0
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:                      # noqa: BLE001
            return
        with self._lock:
            self._seq += 1
            self._buf.append({
                "seq": self._seq,
                "t": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                "level": SHORT_LEVEL.get(record.levelname, record.levelname),
                "name": record.name.replace("weibo.", ""),
                "msg": msg,
            })

    def since(self, seq: int) -> list[dict]:
        with self._lock:
            return [x for x in self._buf if x["seq"] > seq]

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()


LOG_BUFFER = BufferHandler()
register_extra_handler(LOG_BUFFER)


# ---------------------------------------------------------------------------
# 单任务调度（发帖 / 抓图互斥）
# ---------------------------------------------------------------------------
_job = {"kind": None, "title": "", "running": False,
        "started": "", "exit_code": None, "done": 0}
_job_lock = threading.Lock()

# 超话签到进度（结构化，给前端渲染结果列表）
_checkin = {"running": False, "finished": False, "total": 0, "done": 0,
            "success": 0, "already": 0, "error": "", "items": []}
_checkin_lock = threading.Lock()

# 私信续火进度（结构化）
_dm_fire = {"running": False, "finished": False, "total": 0, "done": 0,
            "success": 0, "error": "", "items": []}
_dm_fire_lock = threading.Lock()

# 完全日志（调试功能）：开启后记录所有 HTTP 请求 + 用户操作 + DEBUG 程序日志
_full_log = {"enabled": False}
_full_log_lock = threading.Lock()
_full_log_handler: logging.Handler | None = None


def _full_log_write(message: str, level: str = "INFO") -> None:
    """完全日志：通过 logging 输出到前端实时日志 + 完全日志文件。

    使用 RotatingFileHandler（5MB 轮转、保留 3 份），避免每次 open/close 文件。
    """
    if not _full_log["enabled"]:
        return
    lvl = getattr(logging, str(level).upper(), logging.INFO)
    logging.getLogger("weibo.full").log(lvl, message)


def _ensure_full_log_handler() -> None:
    """惰性创建完全日志的 RotatingFileHandler（只创建一次）。"""
    global _full_log_handler
    if _full_log_handler is not None:
        return
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = config.LOG_DIR / f"full_{datetime.now():%Y%m%d}.log"
    fh = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024,
                             backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter(
        "%(asctime)s.%(msecs)03d | %(levelname)-5s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"))
    _full_log_handler = fh
    logging.getLogger("weibo.full").addHandler(fh)


def _start_job(kind: str, title: str, target) -> tuple[bool, str]:
    with _job_lock:
        if _job["running"]:
            return False, f"「{_job['title']}」正在运行，等它结束再操作"
        _job.update(kind=kind, title=title, running=True, exit_code=None,
                    started=datetime.now().strftime("%H:%M:%S"))
    config.STOP_REQUESTED = False
    LOG_BUFFER.clear()

    def runner() -> None:
        code = 1
        try:
            code = int(target() or 0)
        except SystemExit as exc:
            code = int(exc.code or 0)
        except Exception as exc:               # noqa: BLE001 - 兜住所有异常，别让线程静默死
            logging.getLogger("weibo.ui").exception("任务异常中止：%s", exc)
            code = 1
        finally:
            with _job_lock:
                _job.update(running=False, exit_code=code)
            config.STOP_REQUESTED = False

    threading.Thread(target=runner, daemon=True, name=f"job-{kind}").start()
    return True, ""


# ---------------------------------------------------------------------------
# 缓存（避免每次刷新都去打微博接口）
# ---------------------------------------------------------------------------
_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def _cached(key: str, ttl: float, producer):
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    # 生产数据放在锁外执行，避免慢请求阻塞其他接口读缓存
    value = producer()
    with _cache_lock:
        _cache[key] = (time.time(), value)
    return value


def _cache_clear() -> None:
    with _cache_lock:
        _cache.clear()


def _cache_pop(key: str) -> None:
    with _cache_lock:
        _cache.pop(key, None)


def _client(debug: bool = False) -> WeiboClient:
    return WeiboClient(cookie=config.COOKIE, timeout=config.REQUEST_TIMEOUT,
                       user_agent=config.USER_AGENT, debug_raw=debug)


def _texts() -> list[str]:
    return config.load_texts()


def _append_text_lines(new_lines: list[str]) -> None:
    """把新文案追加到 texts.txt（保留文件头部的注释说明）。"""
    path = Path(config.TEXTS_FILE)
    header = []
    if path.exists():
        for raw in path.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if s.startswith("# ") or s.startswith("##") or s.startswith("//"):
                header.append(raw)
            elif s:
                break
    body = "\n".join(_texts() + new_lines)
    path.write_text(("\n".join(header) + "\n\n" + body + "\n") if header else body + "\n",
                    encoding="utf-8")


def _official_manifest() -> dict:
    return load_manifest(config)


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------
@app.get("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# 状态
# ---------------------------------------------------------------------------
@app.get("/api/status")
def api_status():
    state = DailyState(config.STATE_FILE)
    state_snap = state.snapshot()
    manifest = _official_manifest()
    account = manifest.get("account") or {}

    payload = {
        "cookie": {"ok": False, "message": "未检查", "user": ""},
        "topic": {"id": config.get_container_id(), "name": ""},
        "official": {
            "screen_name": account.get("screen_name") or config.OFFICIAL_SCREEN_NAME,
            "uid": account.get("uid") or config.OFFICIAL_UID or "",
            "verified_reason": account.get("verified_reason") or "",
            "followers": account.get("followers") or 0,
            "home": account.get("home") or "",
            "pid_prefix": account.get("pid_prefix") or "",
        },
        "state": {
            "posted": state.posted,
            "attempts": int(state_snap.get("attempts", 0)),
            "failed": int(state_snap.get("failed", 0)),
            "last_post_at": state_snap.get("last_post_at") or "",
            "limit": config.DAILY_LIMIT,
            "date": state_snap.get("date") or "",
        },
        "images": {"total": len(manifest.get("images") or {}),
                   "verified": len(load_official_images(config))},
        "texts": {"total": len(_texts()), "file": str(config.TEXTS_FILE)},
        "config": {
            "engine": config.ENGINE,
            "delay_min": config.DELAY_MIN,
            "delay_max": config.DELAY_MAX,
            "daily_limit": config.DAILY_LIMIT,
            "image_probability": config.IMAGE_PROBABILITY,
            "require_official": config.IMAGE_REQUIRE_OFFICIAL,
            "auto_fetch": config.IMAGE_AUTO_FETCH,
            "headless": config.HEADLESS,
            "ua_preset": config.UA_PRESET,
            "ua_label": config.ua_label(config.UA_PRESET),
            "ua_current": config.USER_AGENT,
            "ua_mobile": config.ua_is_mobile(config.UA_PRESET),
            "ua_presets": [{"key": k, "label": v["label"], "ua": v["ua"],
                            "mobile": bool(v.get("mobile"))}
                           for k, v in config.UA_PRESETS.items()],
        },
        "job": dict(_job),
        "problems": config.validate() if config.COOKIE else ["WEIBO_COOKIE 未配置"],
    }

    # Cookie / 超话：缓存 30 秒，刷新页面不狂打接口
    if config.COOKIE:
        try:
            def probe():
                client = _client()
                ok, message = client.validate_cookie()
                name = ""
                if ok:
                    try:
                        uid = client.get_uid()
                        info = client.session.get(
                            "https://weibo.com/ajax/profile/info",
                            params={"uid": uid}, timeout=client.timeout,
                            headers=client._headers(referer="https://weibo.com/"),
                        ).json()
                        name = ((info.get("data") or {}).get("user") or {}).get("screen_name") or ""
                    except Exception:           # noqa: BLE001 - 拿不到昵称不影响结论
                        name = ""
                return {"ok": ok, "message": message, "user": name}
            payload["cookie"] = _cached("probe", 30, probe)
        except CookieExpired as exc:
            payload["cookie"] = {"ok": False, "message": str(exc), "user": ""}
        except Exception as exc:               # noqa: BLE001
            payload["cookie"] = {"ok": False, "message": f"检查失败：{exc}", "user": ""}

        try:
            topic = _cached("topic", 300,
                            lambda: _client().fetch_topic(config.get_container_id()))
            payload["topic"] = {"id": topic["id"], "name": topic.get("name", "")}
        except Exception:                      # noqa: BLE001
            pass

    return jsonify(payload)


@app.get("/api/logs")
def api_logs():
    since = int(request.args.get("since", 0))
    return jsonify({"lines": LOG_BUFFER.since(since), "last": LOG_BUFFER.last_seq,
                    "job": dict(_job)})


@app.get("/api/logs/files")
def api_logs_files():
    """列出日志文件（.log），按修改时间倒序。"""
    log_dir = Path(config.LOG_DIR)
    files = []
    if log_dir.is_dir():
        for f in sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime,
                        reverse=True):
            files.append({
                "name": f.name,
                "size": f.stat().st_size,
                "kb": round(f.stat().st_size / 1024),
                "mtime": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
    return jsonify({"files": files, "dir": str(log_dir)})


@app.get("/api/logs/file")
def api_logs_file():
    """读取指定日志文件的尾部内容（默认 500 行，用于历史日志查看）。"""
    name = str(request.args.get("name") or "")
    if not name or not name.endswith(".log") or \
            "/" in name or "\\" in name or ".." in name:
        return jsonify({"ok": False, "error": "非法文件名"}), 400
    try:
        limit = max(50, min(2000, int(request.args.get("lines") or 500)))
    except (TypeError, ValueError):
        limit = 500

    path = Path(config.LOG_DIR) / name
    if not path.is_file():
        return jsonify({"ok": False, "error": "文件不存在"}), 404

    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return jsonify({"ok": False, "error": f"读取失败：{exc}"}), 500

    lines = text.splitlines()
    total = len(lines)
    tail = lines[-limit:] if total > limit else lines
    return jsonify({"ok": True, "name": name, "lines": tail, "total": total,
                    "showing": len(tail)})


# ---------------------------------------------------------------------------
# 文案
# ---------------------------------------------------------------------------
@app.get("/api/texts")
def api_texts_get():
    return jsonify({"lines": _texts(), "file": str(config.TEXTS_FILE)})


@app.post("/api/texts")
def api_texts_save():
    payload = request.get_json(silent=True) or {}
    lines = [str(x).strip() for x in (payload.get("lines") or []) if str(x).strip()]
    if not lines:
        return jsonify({"ok": False, "error": "至少保留一条文案"}), 400

    path = Path(config.TEXTS_FILE)
    header = []
    if path.exists():
        for raw in path.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if s.startswith("# ") or s.startswith("##") or s.startswith("//"):
                header.append(raw)
            elif s:
                break

    body = "\n".join(lines)
    path.write_text(("\n".join(header) + "\n\n" + body + "\n") if header else body + "\n",
                    encoding="utf-8")
    return jsonify({"ok": True, "total": len(lines)})


@app.post("/api/texts/generate")
def api_texts_generate():
    """随机生成 count 条文案并追加到文案库（与现有内容去重）。"""
    payload = request.get_json(silent=True) or {}
    try:
        count = int(payload.get("count") or 1)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "数量必须是整数"}), 400
    count = max(1, min(50, count))

    from text_generator import generate_texts
    existing = set(_texts())
    generated = generate_texts(count)
    added = [t for t in generated if t not in existing]
    if added:
        _append_text_lines(added)

    skipped = len(generated) - len(added)
    logging.getLogger("weibo.ui").info(
        "随机生成 %d 条文案，新增 %d 条（跳过重复 %d 条）", len(generated), len(added), skipped)
    return jsonify({"ok": True, "generated": generated, "added": added,
                    "added_count": len(added), "skipped": skipped,
                    "total": len(_texts())})


@app.post("/api/texts/fetch")
def api_texts_fetch():
    """从网上（一言 Hitokoto）拉 count 条文案并追加到文案库。"""
    payload = request.get_json(silent=True) or {}
    try:
        count = int(payload.get("count") or 3)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "数量必须是整数"}), 400
    count = max(1, min(20, count))

    from text_fetcher import CATEGORIES, fetch_texts
    category = str(payload.get("category") or "d").strip()
    if category not in CATEGORIES:
        category = "d"

    fetched = fetch_texts(count, category)
    if not fetched:
        return jsonify({"ok": False,
                        "error": "拉取失败：接口多次无响应，稍后再试"}), 502

    existing = set(_texts())
    added = [t for t in fetched if t not in existing]
    if added:
        _append_text_lines(added)

    skipped = len(fetched) - len(added)
    logging.getLogger("weibo.ui").info(
        "网上拉取 %d 条文案（%s），新增 %d 条（跳过重复 %d 条）",
        len(fetched), CATEGORIES.get(category, category), len(added), skipped)
    return jsonify({"ok": True, "fetched": fetched, "added": added,
                    "added_count": len(added), "skipped": skipped,
                    "total": len(_texts()),
                    "categories": CATEGORIES})


# ---------------------------------------------------------------------------
# 图库
# ---------------------------------------------------------------------------
@app.get("/api/images")
def api_images():
    manifest = _official_manifest()
    account = manifest.get("account") or {}
    items = []
    for pid, meta in (manifest.get("images") or {}).items():
        f = active_image_dir(config) / (meta.get("file") or f"{pid}.jpg")
        if not f.is_file():
            continue
        items.append({
            "pid": pid,
            "file": f.name,
            "w": meta.get("width") or 0,
            "h": meta.get("height") or 0,
            "kb": round((meta.get("bytes") or f.stat().st_size) / 1024),
            "created_at": meta.get("created_at") or "",
            "post_url": meta.get("post_url") or "",
            "caption": meta.get("caption") or "",
        })
    items.sort(key=lambda x: x["created_at"], reverse=True)
    return jsonify({"items": items, "total": len(items), "account": account,
                    "dir": str(active_image_dir(config))})


@app.get("/api/media/<pid>")
def api_media(pid: str):
    if not pid.replace("_", "").isalnum():
        return jsonify({"ok": False, "error": "非法文件名"}), 400
    manifest = _official_manifest()
    meta = (manifest.get("images") or {}).get(pid) or {}
    path = active_image_dir(config) / (meta.get("file") or f"{pid}.jpg")
    if not path.is_file():
        return jsonify({"ok": False, "error": "文件不存在"}), 404
    return send_file(path, max_age=3600)


@app.get("/api/thumb/<pid>")
def api_thumb(pid: str):
    if not pid.replace("_", "").isalnum():
        return jsonify({"ok": False, "error": "非法文件名"}), 400
    manifest = _official_manifest()
    meta = (manifest.get("images") or {}).get(pid) or {}
    src = active_image_dir(config) / (meta.get("file") or f"{pid}.jpg")
    if not src.is_file():
        return jsonify({"ok": False, "error": "文件不存在"}), 404

    thumb_dir = active_image_dir(config) / "_thumbs"
    thumb = thumb_dir / f"{src.stem}_360.jpg"
    if not thumb.exists() or thumb.stat().st_mtime < src.stat().st_mtime:
        try:
            from PIL import Image
            thumb_dir.mkdir(parents=True, exist_ok=True)
            with Image.open(src) as raw_img:
                rgb_img = raw_img.convert("RGB")
                ratio = 360 / float(rgb_img.width) if rgb_img.width > 360 else 1.0
                if ratio < 1.0:
                    resized = rgb_img.resize(
                        (360, max(1, int(rgb_img.height * ratio))), Image.LANCZOS)
                else:
                    resized = rgb_img
                resized.save(thumb, "JPEG", quality=80, optimize=True)
                resized.close()
                rgb_img.close()
        except Exception:                      # noqa: BLE001 - 缩略图失败就回落到原图
            return send_file(src, max_age=600)
    return send_file(thumb, max_age=3600)


@app.post("/api/fetch-images")
def api_fetch_images():
    payload = request.get_json(silent=True) or {}
    pages = max(1, min(20, int(payload.get("pages") or config.IMAGE_FETCH_PAGES)))
    limit = max(0, min(200, int(payload.get("limit") or config.IMAGE_FETCH_LIMIT)))

    if not config.COOKIE:
        return jsonify({"ok": False, "error": "WEIBO_COOKIE 未配置"}), 400

    ok, err = _start_job("fetch", f"抓取配图（{pages} 页）",
                         lambda: cli.main(["--fetch-images", "--pages", str(pages),
                                           "--limit", str(limit)]))
    if not ok:
        return jsonify({"ok": False, "error": err}), 409
    return jsonify({"ok": True, "pages": pages, "limit": limit})


@app.delete("/api/images/<pid>")
def api_delete_image(pid: str):
    from image_source import load_manifest, save_manifest
    manifest = load_manifest(config)
    meta = (manifest.get("images") or {}).pop(pid, None)
    if not meta:
        return jsonify({"ok": False, "error": "manifest 里没有这张"}), 404
    save_manifest(manifest, config)
    f = active_image_dir(config) / (meta.get("file") or f"{pid}.jpg")
    f.unlink(missing_ok=True)
    return jsonify({"ok": True, "total": len(manifest.get("images") or {})})


# ---------------------------------------------------------------------------
# 发帖
# ---------------------------------------------------------------------------
@app.post("/api/post")
def api_post():
    payload = request.get_json(silent=True) or {}
    count = max(1, min(50, int(payload.get("count") or 1)))
    dry_run = bool(payload.get("dry_run"))
    no_delay = bool(payload.get("no_delay"))
    engine = str(payload.get("engine") or config.ENGINE).lower()
    if engine not in ("auto", "requests", "playwright"):
        engine = "auto"

    dmin = int(payload.get("delay_min") or config.DELAY_MIN)
    dmax = int(payload.get("delay_max") or config.DELAY_MAX)
    dmin, dmax = max(0, dmin), max(dmin, dmax)
    if dmax < 15 and not no_delay:
        dmax = 15

    if not config.COOKIE:
        return jsonify({"ok": False, "error": "WEIBO_COOKIE 未配置"}), 400
    problems = config.validate()
    if problems:
        return jsonify({"ok": False, "error": "配置有问题：" + "；".join(problems)}), 400
    if not dry_run:
        state = DailyState(config.STATE_FILE)
        remaining = config.DAILY_LIMIT - state.posted
        if remaining <= 0:
            return jsonify({"ok": False,
                            "error": f"今日额度已用完（{state.posted}/{config.DAILY_LIMIT}）"}), 409
        if count > remaining:
            logging.getLogger("weibo.ui").warning(
                "本次请求 %d 条超出今日剩余额度，自动压到 %d 条", count, remaining)
            count = remaining

    argv = ["--count", str(count), "--engine", engine]
    if dry_run:
        argv.append("--dry-run")
    if no_delay:
        argv.append("--no-delay")

    def target() -> int:
        # 环境里的 ENGINE / 延迟区间覆盖，交给 poster 通过 cfg 读取
        config.DELAY_MIN, config.DELAY_MAX = dmin, dmax
        return cli.main(argv)

    title = f"{'演练' if dry_run else '发帖'} {count} 条"
    ok, err = _start_job("post", title, target)
    if not ok:
        return jsonify({"ok": False, "error": err}), 409
    return jsonify({"ok": True, "count": count, "dry_run": dry_run,
                    "delay_min": dmin, "delay_max": dmax, "engine": engine})


# ---------------------------------------------------------------------------
# 设置（每日上限等）
# ---------------------------------------------------------------------------
def _write_env_value(key: str, value: str) -> None:
    """把 .env 里的某个键改掉；没有就追加。保留其它内容与注释。"""
    config.write_env_value(key, value)


@app.get("/api/settings")
def api_settings_get():
    state = DailyState(config.STATE_FILE)
    return jsonify({
        "ok": True,
        "daily_limit": config.DAILY_LIMIT,
        "posted": state.posted,
        "remaining": max(0, config.DAILY_LIMIT - state.posted),
        "ua_preset": config.UA_PRESET,
        "ua_label": config.ua_label(config.UA_PRESET),
        "ua_mobile": config.ua_is_mobile(config.UA_PRESET),
        "ua_custom": config.UA_CUSTOM,
        "ua_current": config.USER_AGENT,
        "ua_presets": [{"key": k, "label": v["label"], "ua": v["ua"],
                        "mobile": bool(v.get("mobile"))}
                       for k, v in config.UA_PRESETS.items()],
        "fire_uid": config.fire_uid_list(),
        "fire_text": config.fire_text_list(),
    })


@app.post("/api/settings")
def api_settings_set():
    payload = request.get_json(silent=True) or {}
    allowed = {"daily_limit", "ua_preset", "ua_custom",
               "official_screen_name", "official_uid",
               "fire_uid", "fire_text"}
    if not allowed & set(payload):
        return jsonify({"ok": False, "error": "没有要修改的项"}), 400

    state = DailyState(config.STATE_FILE)
    messages: list[str] = []

    # --- 每日上限 ---
    if "daily_limit" in payload:
        try:
            limit = int(payload["daily_limit"])
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "每日上限必须是整数"}), 400
        if not 1 <= limit <= 50:
            return jsonify({"ok": False, "error": "每日上限需在 1~50 之间"}), 400

        old = config.DAILY_LIMIT
        config.DAILY_LIMIT = limit                 # 立即生效，不用重启
        _write_env_value("DAILY_LIMIT", str(limit))   # 并落盘，下次启动仍是新值
        remaining = max(0, limit - state.posted)
        messages.append(f"每日上限 {old} → {limit}，今日还剩 {remaining} 条")

    # --- UA 预设 / 自定义 ---
    if "ua_preset" in payload or "ua_custom" in payload:
        preset = str(payload.get("ua_preset") or config.UA_PRESET).strip().lower()
        custom = payload.get("ua_custom")
        custom = config.UA_CUSTOM if custom is None else str(custom)
        try:
            config.apply_user_agent(preset, custom)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        messages.append(f"UA 已切到「{config.ua_label(config.UA_PRESET)}」")

    # --- 图库来源（官方账号昵称 / uid） ---
    if "official_screen_name" in payload or "official_uid" in payload:
        new_name = str(payload.get("official_screen_name")
                       if payload.get("official_screen_name") is not None
                       else config.OFFICIAL_SCREEN_NAME or "").strip()
        new_uid = str(payload.get("official_uid") or "").strip()
        if not new_name and not new_uid:
            return jsonify({"ok": False, "error": "图库来源：昵称或 uid 至少填一个"}), 400

        # uid 留空时自动反查：先查已知映射，再走接口。这样只填昵称也能
        # 对齐到 images/<uid>/ 目录，不会因 uid 缺失而让旧图库"消失"。
        if new_name and not new_uid:
            new_uid = KNOWN_OFFICIAL.get(new_name, "")
            if not new_uid and config.COOKIE:
                try:
                    acct = OfficialImageSource(_client(), config).resolve_account(new_name)
                    new_uid = str(acct.get("uid") or "")
                except (CookieExpired, WeiboAPIError):
                    new_uid = ""

        changed = (new_name != (config.OFFICIAL_SCREEN_NAME or "")) or \
                  (new_uid != (config.OFFICIAL_UID or ""))
        if changed:
            config.OFFICIAL_SCREEN_NAME = new_name
            config.OFFICIAL_UID = new_uid
            config.write_env_value("OFFICIAL_SCREEN_NAME", new_name)
            config.write_env_value("OFFICIAL_UID", new_uid)
            # 不清空旧图库：每个博主一个文件夹，切换后直接复用，下次切回来还在
            _cache_clear()
            label = new_name or f"uid {new_uid}"
            if new_name and new_uid:
                messages.append(f"图库来源已改为「{label}」（uid {new_uid}），各博主图库独立保存、互不清空")
            else:
                messages.append(f"图库来源已改为「{label}」" +
                                ("" if new_uid else "（未解析到 uid，将按昵称目录保存）"))
        else:
            messages.append("图库来源没有变化")

    # --- 私信续火（好友 uid 列表 / 内容） ---
    if "fire_uid" in payload or "fire_text" in payload:
        if "fire_uid" in payload:
            raw = str(payload["fire_uid"] or "").strip()
            uids = [u for u in re.split(r"[,\s]+", raw) if u]
            config.FIRE_UID = ",".join(uids)
            config.write_env_value("FIRE_UID", config.FIRE_UID)
            config.save_fire_targets([{"uid": u, "name": ""} for u in uids])
            messages.append(f"续火好友已更新（{len(uids)} 个）")
        if "fire_text" in payload:
            ft = str(payload["fire_text"] or "").strip()
            if not ft:
                return jsonify({"ok": False, "error": "续火文案不能为空"}), 400
            config.FIRE_TEXT = ft.replace("\n", "\\n")
            config.write_env_value("FIRE_TEXT", config.FIRE_TEXT)
            messages.append(f"续火文案已更新（{len(config.fire_text_list())} 条）")

    logging.getLogger("weibo.ui").info("设置已更新：%s", "；".join(messages))
    return jsonify({
        "ok": True,
        "message": "；".join(messages),
        "daily_limit": config.DAILY_LIMIT,
        "posted": state.posted,
        "remaining": max(0, config.DAILY_LIMIT - state.posted),
        "ua_preset": config.UA_PRESET,
        "ua_label": config.ua_label(config.UA_PRESET),
        "ua_current": config.USER_AGENT,
    })


@app.post("/api/stop")
def api_stop():
    if not _job["running"]:
        return jsonify({"ok": False, "error": "当前没有在跑的任务"}), 409
    config.STOP_REQUESTED = True
    logging.getLogger("weibo.ui").warning("已请求停止，等待当前步骤收尾…")
    return jsonify({"ok": True})


@app.post("/api/shutdown")
def api_shutdown():
    """调试功能：让 Web 控制台进程自杀退出。

    用 os._exit 强制立即终止整个进程（不清理线程/句柄），
    延迟 0.6s 是为了先把响应发回前端再退出。
    """
    logging.getLogger("weibo.ui").warning("收到退出指令，Web 控制台进程即将退出")

    def _exit() -> None:
        time.sleep(0.6)
        os._exit(0)

    threading.Thread(target=_exit, daemon=True).start()
    return jsonify({"ok": True, "message": "进程即将退出"})


@app.post("/api/cache/clear")
def api_cache_clear():
    _cache_clear()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# 完全日志（调试功能）
# ---------------------------------------------------------------------------
@app.get("/api/debug/full_log")
def api_debug_full_log_status():
    return jsonify({"enabled": _full_log["enabled"]})


@app.post("/api/debug/full_log")
def api_debug_full_log_toggle():
    payload = request.get_json(silent=True) or {}
    enabled = bool(payload.get("enabled"))
    with _full_log_lock:
        _full_log["enabled"] = enabled
        if enabled:
            _ensure_full_log_handler()
    # 开启时降到 DEBUG 记录更详细程序日志，关闭恢复 INFO
    logging.getLogger("weibo").setLevel(logging.DEBUG if enabled else logging.INFO)
    logging.getLogger("weibo.ui").warning("完全日志已%s", "开启" if enabled else "关闭")
    _full_log_write(f"完全日志{'开启' if enabled else '关闭'}")
    return jsonify({"ok": True, "enabled": enabled})


@app.post("/api/debug/action")
def api_debug_action():
    """前端上报用户操作，完全日志开启时记录。"""
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "")
    detail = str(payload.get("detail") or "")
    if _full_log["enabled"] and action:
        _full_log_write(f"用户操作 | {action} | {detail}")
    return jsonify({"ok": True, "recorded": _full_log["enabled"] and bool(action)})


# ---------------------------------------------------------------------------
# 账号：退出登录 / 重新登录（换 Cookie）
# ---------------------------------------------------------------------------
@app.post("/api/account/logout")
def api_account_logout():
    config.COOKIE = ""
    config.write_env_value("WEIBO_COOKIE", "")
    _cache_clear()
    logging.getLogger("weibo.ui").warning("已退出登录：WEIBO_COOKIE 已从 .env 清除")
    return jsonify({"ok": True, "message": "已退出登录，Cookie 已清除"})


@app.post("/api/account/cookie")
def api_account_cookie():
    payload = request.get_json(silent=True) or {}
    cookie = str(payload.get("cookie") or "").strip()
    if not cookie:
        return jsonify({"ok": False, "error": "Cookie 不能为空"}), 400
    if "SUB=" not in cookie:
        return jsonify({"ok": False, "error": "Cookie 里没有 SUB 字段，请完整复制"}), 400

    try:
        probe = WeiboClient(cookie=cookie, timeout=config.REQUEST_TIMEOUT,
                            user_agent=config.USER_AGENT)
        ok, message = probe.validate_cookie()
    except (CookieExpired, WeiboAPIError) as exc:
        return jsonify({"ok": False, "error": f"校验失败：{exc}"}), 400
    if not ok:
        return jsonify({"ok": False, "error": "Cookie 校验未通过：" + message}), 400

    user = ""
    try:
        uid = probe.get_uid()
        info = probe.session.get(
            probe.ep.profile_api, params={"uid": uid},
            timeout=probe.timeout, headers=probe._headers(referer="https://weibo.com/"),
        ).json()
        user = ((info.get("data") or {}).get("user") or {}).get("screen_name") or ""
    except Exception:                        # noqa: BLE001 - 拿昵称失败不影响登录
        user = ""

    config.COOKIE = cookie
    config.write_env_value("WEIBO_COOKIE", cookie)
    _cache_clear()
    logging.getLogger("weibo.ui").info("已登录新账号：%s", user or "（昵称未知）")
    return jsonify({"ok": True, "user": user, "message": message})


# ---------------------------------------------------------------------------
# 超话：拉取我的超话 / 选择目标
# ---------------------------------------------------------------------------
def _list_all_followed_topics(client: WeiboClient) -> list[dict]:
    """翻页拉取「关注的全部超话」，去重后返回统一结构。

    优先用 topicContent（关注的全部），翻页直到 items 为空；
    拿不到就回退 pcmain/objs（经常访问，≤10）。
    """
    seen: dict[str, dict] = {}
    page = 1
    try:
        while page <= 100:
            data = client.list_followed_topics(page)
            items = data.get("items") or []
            if not items:
                break
            for it in items:
                key = it.get("id") or it.get("name") or it.get("link")
                if key and key not in seen:
                    seen[key] = it
            if not (data.get("total_number") or 0) or len(items) < 20:
                # 总数为 0 或一页不足 20，多半已经是最后一页
                break
            page += 1
    except (CookieExpired, WeiboAPIError):
        if not seen:
            raise
        # 已经拉到部分，就用已有的（接口中断不致命）
        logging.getLogger("weibo.ui").warning(
            "关注超话翻页中断，已拉到 %d 个，用已有数据", len(seen))

    result = list(seen.values())
    if not result:
        # 回退：经常访问的超话
        for it in client.list_my_topics(10):
            if it.get("id") and it["id"] not in seen:
                result.append(it)
    return result


@app.get("/api/topics")
def api_topics():
    if not config.COOKIE:
        return jsonify({"ok": False, "error": "未登录，先填写 Cookie"}), 400
    try:
        client = _client()
        ok, message = client.validate_cookie()
        if not ok:
            return jsonify({"ok": False, "error": "Cookie 校验失败：" + message}), 401
        items = _list_all_followed_topics(client)
    except CookieExpired as exc:
        return jsonify({"ok": False, "error": f"Cookie 失效：{exc}"}), 401
    except WeiboAPIError as exc:
        return jsonify({"ok": False, "error": f"拉取失败：{exc}"}), 400

    return jsonify({"ok": True, "items": items,
                    "current_id": config.get_container_id()})


@app.post("/api/topics/select")
def api_topic_select():
    payload = request.get_json(silent=True) or {}
    cid = str(payload.get("id") or "").strip().lower()
    url = str(payload.get("url") or "").strip()
    if not cid and url:
        cid = config.container_id_from_url(url)
    if not cid:
        return jsonify({"ok": False, "error": "请选择超话，或粘贴超话主页链接"}), 400
    if not re.fullmatch(r"100808[0-9a-f]{32}", cid):
        return jsonify({"ok": False, "error": "超话 ID 无效（应为 100808 + 32 位十六进制）"}), 400
    if not config.COOKIE:
        return jsonify({"ok": False, "error": "未登录，先填写 Cookie"}), 400

    try:
        topic = _client().fetch_topic(cid)
    except CookieExpired as exc:
        return jsonify({"ok": False, "error": f"Cookie 失效：{exc}"}), 401
    except WeiboAPIError as exc:
        return jsonify({"ok": False, "error": f"校验超话失败：{exc}"}), 400

    home = f"https://weibo.com/p/{cid}"
    config.SUPER_TOPIC_CONTAINER_ID = cid
    config.SUPER_TOPIC_URL = home
    config.write_env_value("SUPER_TOPIC_CONTAINER_ID", cid)
    config.write_env_value("SUPER_TOPIC_URL", home)
    _cache_pop("topic")
    logging.getLogger("weibo.ui").info("目标超话已切换为：%s", topic.get("name", cid))
    return jsonify({"ok": True,
                    "topic": {"id": cid, "name": topic.get("name", "")}})


# ---------------------------------------------------------------------------
# 超话签到（参考 48tools）
# ---------------------------------------------------------------------------
def _run_checkin() -> int:
    """批量签到所有关注的超话，实时更新 _checkin 进度。"""
    log = logging.getLogger("weibo.ui")
    with _checkin_lock:
        _checkin.update(running=True, finished=False, total=0, done=0,
                        success=0, already=0, error="", items=[])

    try:
        client = _client()
        try:
            topics = _list_all_followed_topics(client)
        except CookieExpired as exc:
            with _checkin_lock:
                _checkin["error"] = f"Cookie 失效：{exc}"
            log.error("签到中断：Cookie 失效（%s）", exc)
            return 2
        except WeiboAPIError as exc:
            with _checkin_lock:
                _checkin["error"] = f"拉取超话失败：{exc}"
            log.error("签到中断：拉取超话失败（%s）", exc)
            return 1
        with _checkin_lock:
            _checkin["total"] = len(topics)
        if not topics:
            with _checkin_lock:
                _checkin["error"] = "没有拉到关注的超话"
            log.warning("没有拉到关注的超话，签到结束")
            return 0

        log.info("开始签到：共 %d 个关注超话", len(topics))
        for idx, t in enumerate(topics, 1):
            if config.STOP_REQUESTED:
                log.warning("收到停止指令，签到中断（已完成 %d/%d）", idx - 1, len(topics))
                break
            try:
                res = client.checkin_topic(t["id"])
                item = {"name": t["name"], "id": t["id"], "success": res["success"],
                        "already": bool(res.get("already")),
                        "message": res["message"], "code": res["code"]}
            except CookieExpired as exc:
                with _checkin_lock:
                    _checkin["error"] = f"Cookie 失效：{exc}"
                log.error("签到中断：Cookie 失效（%s）", exc)
                return 2
            except WeiboAPIError as exc:
                item = {"name": t["name"], "id": t["id"], "success": False,
                        "already": False, "message": f"接口错误：{exc}", "code": -1}
                log.warning("签到失败 %s：%s", t["name"], exc)

            with _checkin_lock:
                _checkin["items"].append(item)
                _checkin["done"] = idx
                if item["success"]:
                    _checkin["success"] += 1
                elif item.get("already"):
                    _checkin["already"] += 1

            if item["success"]:
                log.info("✅ [%d/%d] %s：%s", idx, len(topics), t["name"], item["message"])
            elif item.get("already"):
                log.info("·  [%d/%d] %s：%s", idx, len(topics), t["name"], item["message"])
            else:
                log.info("⚠ [%d/%d] %s：%s", idx, len(topics), t["name"], item["message"])

            if idx < len(topics):
                time.sleep(1.3)          # 每次签到间留间隔，降低风控概率

        done, total = _checkin["done"], _checkin["total"]
        log.info("签到结束：新签 %d · 已签 %d / 处理 %d",
                 _checkin["success"], _checkin["already"], done or total)
        return 0
    finally:
        with _checkin_lock:
            _checkin["running"] = False
            _checkin["finished"] = True


@app.post("/api/checkin")
def api_checkin():
    if not config.COOKIE:
        return jsonify({"ok": False, "error": "未登录，先填写 Cookie"}), 400
    try:
        client = _client()
        ok, message = client.validate_cookie()
        if not ok:
            return jsonify({"ok": False, "error": "Cookie 校验失败：" + message}), 401
    except CookieExpired as exc:
        return jsonify({"ok": False, "error": f"Cookie 失效：{exc}"}), 401
    except WeiboAPIError as exc:
        return jsonify({"ok": False, "error": f"校验失败：{exc}"}), 400

    ok, err = _start_job("checkin", "超话签到", _run_checkin)
    if not ok:
        return jsonify({"ok": False, "error": err}), 409
    return jsonify({"ok": True})


@app.get("/api/checkin/result")
def api_checkin_result():
    with _checkin_lock:
        return jsonify(dict(_checkin))


# ---------------------------------------------------------------------------
# 私信续火
# ---------------------------------------------------------------------------
def _fire_log_path() -> Path:
    return config.LOG_DIR / f"fire_{datetime.now():%Y%m%d}.log"


def _fire_history_path() -> Path:
    return config.LOG_DIR / "fire_history.json"


def _record_fire(uid: str, name: str, text: str, success: bool, detail: str) -> None:
    """完整记录一次续火：追加到专门日志文件 + 结构化历史 JSON（保留 500 条）。"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 1) 专门续火日志文件：logs/fire_YYYYMMDD.log
    try:
        line = (f"{ts} | {'OK  ' if success else 'FAIL'} | "
                f"uid={uid} | {name or '?'} | text={text!r} | {detail}\n")
        with open(_fire_log_path(), "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass

    # 2) 结构化历史：logs/fire_history.json
    item = {"ts": ts, "uid": uid, "name": name, "text": text,
            "success": success, "detail": detail}
    try:
        hist: list = []
        hp = _fire_history_path()
        if hp.exists():
            hist = json.loads(hp.read_text(encoding="utf-8")).get("items") or []
        hist.append(item)
        hist = hist[-500:]
        hp.write_text(json.dumps({"items": hist}, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    except (OSError, ValueError):
        pass


def _record_fetch(source: str, fetched: int, excluded: int, elapsed: float) -> None:
    """记录一次拉取操作到专门日志文件 logs/fetch_YYYYMMDD.log。"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        line = (f"{ts} | {source} | fetched={fetched} | "
                f"excluded={excluded} | {elapsed:.2f}s\n")
        with open(config.LOG_DIR / f"fetch_{datetime.now():%Y%m%d}.log",
                  "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def _run_dm_fire(targets: list[dict], texts: list[str]) -> int:
    """给一组好友逐个发续火私信（文案随机选 1），完整记录每次结果。"""
    log = logging.getLogger("weibo.ui")
    with _dm_fire_lock:
        _dm_fire.update(running=True, finished=False, total=len(targets), done=0,
                        success=0, error="", items=[])

    try:
        client = _client()
        for idx, t in enumerate(targets, 1):
            uid = str(t.get("uid") or "")
            name = str(t.get("name") or "")
            if config.STOP_REQUESTED:
                log.warning("收到停止指令，续火中断（已完成 %d/%d）", idx - 1, len(targets))
                break
            text = random.choice(texts)      # 每个好友随机选一条文案
            try:
                res = client.send_direct_message(uid, text)
                item = {"uid": uid, "name": name, "text": text,
                        "success": res["success"], "message": res["message"]}
            except CookieExpired as exc:
                with _dm_fire_lock:
                    _dm_fire["error"] = f"Cookie 失效：{exc}"
                log.error("续火中断：Cookie 失效（%s）", exc)
                return 2
            except WeiboAPIError as exc:
                item = {"uid": uid, "name": name, "text": text, "success": False,
                        "message": f"接口错误：{exc}"}
                log.warning("续火失败 %s：%s", uid, exc)

            # 完整日志：专门文件 + 结构化历史
            _record_fire(uid, name, text, item["success"], item["message"])

            with _dm_fire_lock:
                _dm_fire["items"].append(item)
                _dm_fire["done"] = idx
                if item["success"]:
                    _dm_fire["success"] += 1

            if item["success"]:
                log.info("✅ [%d/%d] %s(uid=%s) 文案=%r",
                         idx, len(targets), name or uid, uid, text)
            else:
                log.info("⚠ [%d/%d] %s(uid=%s)：%s",
                         idx, len(targets), name or uid, uid, item["message"])

            if idx < len(targets):
                time.sleep(1.0)

        log.info("续火结束：成功 %d / 处理 %d", _dm_fire["success"],
                 _dm_fire["done"] or len(targets))
        return 0
    finally:
        with _dm_fire_lock:
            _dm_fire["running"] = False
            _dm_fire["finished"] = True


@app.get("/api/dm/contacts")
def api_dm_contacts():
    if not config.COOKIE:
        return jsonify({"ok": False, "error": "未登录，先填写 Cookie"}), 400
    t0 = time.time()
    try:
        contacts = _client().list_contacts()
    except CookieExpired as exc:
        return jsonify({"ok": False, "error": f"Cookie 失效：{exc}"}), 401
    except WeiboAPIError as exc:
        return jsonify({"ok": False, "error": f"拉取失败：{exc}"}), 400

    # 排除已经是续火目标的联系人，避免重复添加
    target_uids = {t["uid"] for t in config.load_fire_targets()}
    excluded = sum(1 for c in contacts if c["uid"] in target_uids)
    contacts = [c for c in contacts if c["uid"] not in target_uids]

    elapsed = time.time() - t0
    _record_fetch("私信联系人", len(contacts), excluded, elapsed)
    logging.getLogger("weibo.ui").info(
        "拉取私信联系人：%d 个（排除续火目标 %d 个），耗时 %.2fs",
        len(contacts), excluded, elapsed)

    return jsonify({"ok": True, "contacts": contacts, "excluded": excluded,
                    "targets": config.load_fire_targets(),
                    "fire_text": config.fire_text_list()})


@app.get("/api/followings")
def api_followings():
    """翻页拉关注列表，max 限制每次最大拉取数量（每页 20，默认 200）。"""
    if not config.COOKIE:
        return jsonify({"ok": False, "error": "未登录，先填写 Cookie"}), 400
    try:
        max_count = int(request.args.get("max") or 200)
    except (TypeError, ValueError):
        max_count = 200
    max_count = max(20, min(1000, max_count))

    t0 = time.time()
    try:
        client = _client()
        result: list[dict] = []
        total_number = 0
        page = 1
        while len(result) < max_count and page <= 60:
            items, total_number = client.list_followings(page)
            if not items:
                break
            result.extend(items)
            logging.getLogger("weibo.ui").debug(
                "  [关注翻页] 第 %d 页：%d 个（累计 %d / 总 %d）",
                page, len(items), len(result), total_number)
            page += 1
        result = result[:max_count]
    except CookieExpired as exc:
        return jsonify({"ok": False, "error": f"Cookie 失效：{exc}"}), 401
    except WeiboAPIError as exc:
        return jsonify({"ok": False, "error": f"拉取失败：{exc}"}), 400

    # 排除已经是续火目标的关注，避免重复添加
    target_uids = {t["uid"] for t in config.load_fire_targets()}
    excluded = sum(1 for x in result if x["uid"] in target_uids)
    result = [x for x in result if x["uid"] not in target_uids]

    elapsed = time.time() - t0
    _record_fetch(f"关注列表(上限{max_count})", len(result), excluded, elapsed)
    logging.getLogger("weibo.ui").info(
        "拉取关注列表：%d 个（总 %d，排除续火目标 %d 个），耗时 %.2fs",
        len(result), total_number, excluded, elapsed)

    return jsonify({"ok": True, "items": result, "total": len(result),
                    "total_number": total_number, "excluded": excluded,
                    "targets": config.load_fire_targets()})


@app.get("/api/dm/targets")
def api_dm_targets_get():
    return jsonify({"ok": True, "targets": config.load_fire_targets(),
                    "fire_text": config.fire_text_list()})


@app.post("/api/dm/targets")
def api_dm_targets_add():
    payload = request.get_json(silent=True) or {}
    items = payload.get("items") or []
    if not items and payload.get("uid"):
        items = [{"uid": payload["uid"], "name": payload.get("name") or ""}]

    targets = config.load_fire_targets()
    existing = {t["uid"] for t in targets}
    added: list[dict] = []
    for it in items:
        uid = str(it.get("uid") or "").strip()
        if not uid or not uid.isdigit() or uid in existing:
            continue
        entry = {"uid": uid, "name": str(it.get("name") or "").strip()}
        targets.append(entry)
        existing.add(uid)
        added.append(entry)

    if added:
        config.save_fire_targets(targets)
    return jsonify({"ok": True, "targets": targets, "added": added})


@app.delete("/api/dm/targets/<uid>")
def api_dm_targets_del(uid: str):
    targets = [t for t in config.load_fire_targets() if t["uid"] != str(uid)]
    config.save_fire_targets(targets)
    return jsonify({"ok": True, "targets": targets})


@app.post("/api/dm/fire")
def api_dm_fire():
    payload = request.get_json(silent=True) or {}
    uids = [str(u).strip() for u in (payload.get("uids") or []) if str(u).strip()]
    texts = [str(t).strip() for t in (payload.get("texts") or []) if str(t).strip()]
    if not texts:
        texts = config.fire_text_list()
    if not uids:
        uids = config.fire_uid_list()
    if not uids:
        return jsonify({"ok": False,
                        "error": "没有要续火的好友，请先添加续火目标"}), 400
    if not texts:
        return jsonify({"ok": False, "error": "续火文案不能为空"}), 400
    if not config.COOKIE:
        return jsonify({"ok": False, "error": "未登录，先填写 Cookie"}), 400

    # 从续火目标里补昵称
    name_map = {t["uid"]: t.get("name") or "" for t in config.load_fire_targets()}
    targets = [{"uid": u, "name": name_map.get(u, "")} for u in uids]

    ok, err = _start_job("fire", f"私信续火（{len(uids)} 人）",
                         lambda: _run_dm_fire(targets, texts))
    if not ok:
        return jsonify({"ok": False, "error": err}), 409
    return jsonify({"ok": True, "count": len(uids)})


@app.get("/api/dm/fire/result")
def api_dm_fire_result():
    with _dm_fire_lock:
        return jsonify(dict(_dm_fire))


@app.get("/api/dm/fire/history")
def api_dm_fire_history():
    """续火历史记录（持久化在 logs/fire_history.json，最近 500 条）。"""
    try:
        hist = json.loads(_fire_history_path().read_text(encoding="utf-8")).get("items") or []
    except (OSError, ValueError):
        hist = []
    return jsonify({"ok": True, "items": hist, "total": len(hist)})


# ---------------------------------------------------------------------------
# 图库：清空当前博主的图库（手动清空用；切换图源不再调用）
# ---------------------------------------------------------------------------
def _clear_image_library() -> None:
    from image_source import manifest_path, active_image_dir
    manifest_path(config).unlink(missing_ok=True)
    image_dir = active_image_dir(config)
    for sub in ("_thumbs", "_upload"):
        shutil.rmtree(image_dir / sub, ignore_errors=True)
    for f in image_dir.glob("*"):
        if f.is_file() and f.name != ".gitkeep":
            try:
                f.unlink()
            except OSError:                  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
def main_entry() -> int:
    parser = argparse.ArgumentParser(description="微博超话助手 - 本地 Web 控制台")
    parser.add_argument("--port", type=int, default=5000, help="端口（默认 5000）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    setup_logging(config.LOG_DIR)
    url = f"http://127.0.0.1:{args.port}"
    print(f"\n  微博超话助手 → {url}\n  （只监听本机，Ctrl+C 退出）\n")

    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    app.run(host="127.0.0.1", port=args.port, debug=False,
            threaded=True, use_reloader=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main_entry())
