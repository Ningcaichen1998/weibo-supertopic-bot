# -*- coding: utf-8 -*-
"""日志：同时输出到控制台和文件，文件按日期命名 + 大小轮转。"""
from __future__ import annotations

import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Web UI 之类的外部消费者可以把自己的 handler 挂进来；
# setup_logging() 每次都会清空 handlers，这里负责重新挂回去。
_EXTRA_HANDLERS: list[logging.Handler] = []


def register_extra_handler(handler: logging.Handler) -> None:
    """注册一个常驻 handler（setup_logging 会一直保留它）。"""
    if handler not in _EXTRA_HANDLERS:
        _EXTRA_HANDLERS.append(handler)
    root = logging.getLogger("weibo")
    if handler not in root.handlers:
        root.addHandler(handler)


def setup_logging(log_dir: Path, level: int = logging.INFO) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"weibo_{datetime.now():%Y%m%d}.log"

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)-12s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger("weibo")
    root.setLevel(level)
    root.handlers.clear()
    root.propagate = False

    # 文件：5MB 一个，保留 5 份
    fh = RotatingFileHandler(log_file, maxBytes=5 * 1024 * 1024,
                             backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)

    # 控制台
    ch = logging.StreamHandler(stream=sys.stdout)
    ch.setFormatter(fmt)
    root.addHandler(ch)

    # 外部注册的 handler（Web UI 的实时日志）
    for extra in _EXTRA_HANDLERS:
        if extra not in root.handlers:
            root.addHandler(extra)

    # 顺手把 requests/urllib3 的噪音压掉
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    root.info("日志文件：%s", log_file)
    return root
