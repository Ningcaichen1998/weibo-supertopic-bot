# -*- coding: utf-8 -*-
"""集中式配置。

所有可调参数都在这里；敏感信息（Cookie）放 .env，不要把 .env 提交到 git。

优先级：.env / 环境变量  >  本文件里的默认值
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

if getattr(sys, "frozen", False):
    # 打包成 exe 后：数据文件（.env / texts.txt / images / logs）放在 exe 同目录
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _str(key: str, default: str = "") -> str:
    raw = os.getenv(key)
    return default if raw is None or raw.strip() == "" else raw.strip()


def _int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        # 不直接 SystemExit，而是返回默认值；validate() 会检查合理性
        return default


def _float(key: str, default: float) -> float:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


# --------------------------------------------------------------------------
# 1. 账号（Cookie 登录，不要用账号密码）
# --------------------------------------------------------------------------
# 形如：SUB=_2A25...; SUBP=0033Wr...; XSRF-TOKEN=abc123...
COOKIE: str = _str("WEIBO_COOKIE")

# --------------------------------------------------------------------------
# 1b. User-Agent（预设 + 自定义）
# --------------------------------------------------------------------------
# 说明：UA 决定「向服务器怎么介绍自己」，能影响接口返回的 HTML/JSON 形态、
#       Playwright 的渲染环境、以及风控对设备的一致性判断；
#       但它**不能**改变帖子显示的「来自 XXX」——那是服务端按调用方 appkey
#       写死的，网页内部接口永远是「微博网页版」。
UA_PRESETS: dict[str, dict] = {
    "pc_chrome": {
        "label": "Chrome 131 · Windows",
        "mobile": False,
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    },
    "pc_edge": {
        "label": "Edge 131 · Windows",
        "mobile": False,
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
    },
    "mac_safari": {
        "label": "Safari 17 · macOS",
        "mobile": False,
        "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    },
    "iphone": {
        "label": "Safari · iPhone (iOS 17.4)",
        "mobile": True,
        "ua": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 "
              "Mobile/15E148 Safari/604.1",
    },
    "android_chrome": {
        "label": "Chrome 131 · Android 14",
        "mobile": True,
        "ua": "Mozilla/5.0 (Linux; Android 14; ALN-AL00) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
    },
}

UA_DEFAULT_PRESET = "pc_chrome"


def ua_label(preset: str) -> str:
    return (UA_PRESETS.get(preset) or {}).get("label", "自定义")


def ua_is_mobile(preset: str) -> bool:
    return bool((UA_PRESETS.get(preset) or {}).get("mobile", False))


def resolve_user_agent(preset: str = "", custom: str = "") -> str:
    """preset=custom 或名字不认识时，用自定义串；都没有则回落到默认预设。"""
    preset = (preset or UA_DEFAULT_PRESET).strip().lower()
    custom = (custom or "").strip()
    if preset == "custom":
        return custom or UA_PRESETS[UA_DEFAULT_PRESET]["ua"]
    return (UA_PRESETS.get(preset) or {}).get("ua") or custom \
        or UA_PRESETS[UA_DEFAULT_PRESET]["ua"]


UA_PRESET: str = _str("UA_PRESET", UA_DEFAULT_PRESET).strip().lower()

# 自定义 UA：仅当 UA_PRESET=custom 时生效
UA_CUSTOM: str = _str("USER_AGENT", "").strip()

USER_AGENT: str = resolve_user_agent(UA_PRESET, UA_CUSTOM)


def apply_user_agent(preset: str, custom: str = "") -> str:
    """运行时切换 UA，并把选择写回 .env（下次启动沿用）。"""
    global UA_PRESET, UA_CUSTOM, USER_AGENT
    preset = (preset or UA_DEFAULT_PRESET).strip().lower()
    custom = (custom or "").strip()
    if preset != "custom" and preset not in UA_PRESETS:
        raise ValueError(f"未知的 UA 预设：{preset}")
    if preset == "custom" and not custom:
        raise ValueError("选了自定义 UA 就必须填内容")
    if preset != "custom" and ua_is_mobile(preset):
        raise ValueError(
            f"「{ua_label(preset)}」是移动端指纹，weibo.com 会把手机 UA 强制跳到访客页、"
            "接口全部失效；请改用 pc_chrome / pc_edge / mac_safari")

    UA_PRESET, UA_CUSTOM = preset, custom
    USER_AGENT = resolve_user_agent(preset, custom)
    write_env_value("UA_PRESET", preset)
    # 始终同步一行具体 UA，避免 .env 里残留上一次的自定义串造成误解
    write_env_value("USER_AGENT", USER_AGENT)
    return USER_AGENT

# --------------------------------------------------------------------------
# 2. 超话
# --------------------------------------------------------------------------
# 二选一：
#   SUPER_TOPIC_URL          直接贴超话主页完整地址（推荐，脚本自己抠 ID）
#   SUPER_TOPIC_CONTAINER_ID 100808 开头的那一段（32 位十六进制）
SUPER_TOPIC_URL: str = _str("SUPER_TOPIC_URL")
SUPER_TOPIC_CONTAINER_ID: str = _str("SUPER_TOPIC_CONTAINER_ID")

# 发帖引擎：auto / requests / playwright
#   auto       先试接口，遇到验证/风控自动切真实浏览器（默认）
#   requests   只用接口，快（实测 2026-11 可用，但风控会动态改判）
#   playwright 只用真实浏览器，稳但慢
ENGINE: str = _str("ENGINE", "auto").lower()

# --------------------------------------------------------------------------
# 3. 发帖节奏（风控相关，别调太激进）
# --------------------------------------------------------------------------
DELAY_MIN: int = _int("DELAY_MIN", 30)
DELAY_MAX: int = _int("DELAY_MAX", 120)
DELAY_BEFORE_FIRST: bool = _bool("DELAY_BEFORE_FIRST", False)
DAILY_LIMIT: int = _int("DAILY_LIMIT", 5)

# --------------------------------------------------------------------------
# 4. 内容
# --------------------------------------------------------------------------
TEXTS_FILE: Path = BASE_DIR / _str("TEXTS_FILE", "texts.txt")
IMAGE_PATH: Path = BASE_DIR / _str("IMAGE_PATH", "images")
IMAGE_PROBABILITY: float = _float("IMAGE_PROBABILITY", 1.0)
MAX_TEXT_LEN: int = _int("MAX_TEXT_LEN", 2000)

# --------------------------------------------------------------------------
# 4b. 配图来源（只从官方微博抓）
# --------------------------------------------------------------------------
# 官方账号昵称：用它反查 uid，再翻她的微博取图
OFFICIAL_SCREEN_NAME: str = _str("OFFICIAL_SCREEN_NAME", "鞠婧祎")
# 显式指定 uid（留空 = 每次自动按昵称查，有缓存）
OFFICIAL_UID: str = _str("OFFICIAL_UID")

# --------------------------------------------------------------------------
# 4c. 私信续火（给好友每天发一条私信保火苗）
# --------------------------------------------------------------------------
# 要续火的好友 uid，逗号分隔（兼容旧格式；新目标存 fire_targets.json）
FIRE_UID: str = _str("FIRE_UID")
# 续火私信文案：多行，一行一条，发送时随机选 1
FIRE_TEXT: str = _str("FIRE_TEXT", "🔥\\n🔥🔥\\n🔥🔥🔥\\n续火")

FIRE_TARGETS_FILE: Path = BASE_DIR / "fire_targets.json"


def fire_text_list() -> list[str]:
    """续火文案列表（多行解析，空则回落到 🔥）。

    .env 里多行用 \\n 字面量表示，这里先还原成真换行再按行拆。
    """
    raw = FIRE_TEXT.replace("\\n", "\n")
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return lines or ["🔥"]


def load_fire_targets() -> list[dict]:
    """读续火目标列表（fire_targets.json：uid + name）。

    文件不存在时兼容从 FIRE_UID 初始化（只有 uid，name 为空）。
    注意：这里直接解析 FIRE_UID 字符串，不要再调 fire_uid_list()（会递归）。
    """
    if FIRE_TARGETS_FILE.exists():
        try:
            data = json.loads(FIRE_TARGETS_FILE.read_text(encoding="utf-8"))
            targets = data.get("targets") or []
            out = [{"uid": str(t.get("uid")), "name": str(t.get("name") or "")}
                   for t in targets if t.get("uid")]
            if out:
                return out
        except (ValueError, OSError):
            pass
    return [{"uid": u.strip(), "name": ""} for u in FIRE_UID.split(",") if u.strip()]


def save_fire_targets(targets: list[dict]) -> None:
    """把续火目标列表写入 fire_targets.json。"""
    data = {"targets": [{"uid": str(t.get("uid")), "name": str(t.get("name") or "")}
                        for t in targets if t.get("uid")]}
    FIRE_TARGETS_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def fire_uid_list() -> list[str]:
    """续火目标 uid 列表（主数据源 fire_targets.json，兼容 FIRE_UID）。"""
    return [t["uid"] for t in load_fire_targets()]

# True = 只允许用官方来源、且已在 manifest 登记的图；
#        目录里手工丢进来的图一律不用（默认，符合「配图必须来自官微」的要求）
IMAGE_REQUIRE_OFFICIAL: bool = _bool("IMAGE_REQUIRE_OFFICIAL", True)

# 图库空了时，发帖前自动去抓一轮
IMAGE_AUTO_FETCH: bool = _bool("IMAGE_AUTO_FETCH", True)
IMAGE_FETCH_PAGES: int = _int("IMAGE_FETCH_PAGES", 3)      # 每页约 20 条微博
IMAGE_FETCH_LIMIT: int = _int("IMAGE_FETCH_LIMIT", 30)     # 每轮最多新增几张
IMAGE_MIN_SIDE: int = _int("IMAGE_MIN_SIDE", 600)          # 短边小于此值的图不要

# 上传前压缩（原图 3~5MB，base64 后更大）
IMAGE_MAX_UPLOAD_WIDTH: int = _int("IMAGE_MAX_UPLOAD_WIDTH", 1600)   # 0 = 不压缩
IMAGE_JPEG_QUALITY: int = _int("IMAGE_JPEG_QUALITY", 88)

# --------------------------------------------------------------------------
# 5. 网络
# --------------------------------------------------------------------------
REQUEST_TIMEOUT: int = _int("REQUEST_TIMEOUT", 20)
MAX_CONSECUTIVE_FAILURES: int = _int("MAX_CONSECUTIVE_FAILURES", 2)

# --------------------------------------------------------------------------
# 6. Playwright
# --------------------------------------------------------------------------
# False = 可见浏览器（首次调试、需要手动过滑块时用这个）
HEADLESS: bool = _bool("HEADLESS", False)
SLOW_MO: int = _int("SLOW_MO", 120)
NAV_TIMEOUT: int = _int("NAV_TIMEOUT", 45000)
POST_WAIT: int = _int("POST_WAIT", 30)

# --------------------------------------------------------------------------
# 7. 路径
# --------------------------------------------------------------------------
STATE_FILE: Path = BASE_DIR / "state.json"
LOG_DIR: Path = BASE_DIR / "logs"


# --------------------------------------------------------------------------
# 从 URL 里抠容器 ID
# --------------------------------------------------------------------------
def container_id_from_url(url: str) -> str:
    """/p/100808xxx、?containerid=100808xxx、/page/100808xxx 都能认。"""
    match = re.search(r"(100808[0-9a-f]{32})", url or "", re.I)
    return match.group(1).lower() if match else ""


def get_container_id() -> str:
    """优先用显式填的 ID，其次从 URL 解析。"""
    if SUPER_TOPIC_CONTAINER_ID:
        return SUPER_TOPIC_CONTAINER_ID
    return container_id_from_url(SUPER_TOPIC_URL)


def validate() -> list[str]:
    problems: list[str] = []

    if not COOKIE:
        problems.append("WEIBO_COOKIE 为空：请把浏览器里的 Cookie 填到 .env")
    else:
        if "SUB=" not in COOKIE:
            problems.append("Cookie 里找不到 SUB 字段，多半是没复制完整")
        if "XSRF-TOKEN=" not in COOKIE:
            problems.append("Cookie 里找不到 XSRF-TOKEN，POST 请求会被拒绝")

    cid = get_container_id()
    if not cid:
        problems.append(
            "超话 ID 没配：把超话主页地址填到 SUPER_TOPIC_URL，"
            "或者把 100808 开头那段填到 SUPER_TOPIC_CONTAINER_ID"
        )
    elif not re.fullmatch(r"100808[0-9a-f]{32}", cid):
        problems.append(f"超话容器 ID 格式不对：{cid!r}（应为 100808 + 32 位十六进制）")

    if DELAY_MIN < 0 or DELAY_MAX < DELAY_MIN:
        problems.append(f"延迟区间不合法：DELAY_MIN={DELAY_MIN}, DELAY_MAX={DELAY_MAX}"
                        f"（需为非负整数且 MIN <= MAX）")
    if DELAY_MAX < 15:
        problems.append("DELAY_MAX 小于 15 秒，极易触发风控，建议 30~180")

    if DAILY_LIMIT < 1:
        problems.append("DAILY_LIMIT 必须 >= 1")

    if ENGINE not in ("auto", "requests", "playwright"):
        problems.append(f"ENGINE={ENGINE!r} 无效，只能是 auto / requests / playwright")

    if not TEXTS_FILE.exists():
        problems.append(f"文案文件不存在：{TEXTS_FILE}")

    if IMAGE_REQUIRE_OFFICIAL and not OFFICIAL_SCREEN_NAME and not OFFICIAL_UID:
        problems.append("配图要求官方来源，但 OFFICIAL_SCREEN_NAME / OFFICIAL_UID 都没填")

    if IMAGE_PROBABILITY < 0 or IMAGE_PROBABILITY > 1:
        problems.append(f"IMAGE_PROBABILITY 必须在 0~1 之间，当前 {IMAGE_PROBABILITY}")

    if IMAGE_MIN_SIDE < 100:
        problems.append(f"IMAGE_MIN_SIDE 太小（{IMAGE_MIN_SIDE}），建议 >= 600")

    if UA_PRESET != "custom" and UA_PRESET not in UA_PRESETS:
        problems.append(
            f"UA_PRESET={UA_PRESET!r} 不认识，可选：{', '.join(UA_PRESETS)}、custom")
    if UA_PRESET == "custom" and not UA_CUSTOM:
        problems.append("UA_PRESET=custom 但 USER_AGENT 是空的")
    if ua_is_mobile(UA_PRESET):
        problems.append(
            "UA_PRESET 是移动端指纹（"
            f"{ua_label(UA_PRESET)}）——weibo.com 会把手机 UA 强制跳到 m.weibo.cn 访客页，"
            "接口会全部失效；请改用 pc_chrome / pc_edge / mac_safari")

    return problems


def write_env_value(key: str, value: str) -> Path:
    """改写 .env 里的某个键（没有就追加），其它内容与注释原样保留。"""
    path = BASE_DIR / ".env"
    line = f"{key}={value}"
    if not path.exists():
        path.write_text(line + "\n", encoding="utf-8")
        return path

    lines = path.read_text(encoding="utf-8").splitlines()
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for i, old in enumerate(lines):
        if pattern.match(old):
            lines[i] = line
            break
    else:
        lines.append(line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# 文案文件读取（webui 和 poster 共用，避免逻辑重复）
# --------------------------------------------------------------------------
def load_texts(path: Path | None = None) -> list[str]:
    """读取文案文件，跳过空行和注释行（# / // 开头）。

    超话文案形如 "#鞠婧祎[超话]#..."（井号紧跟文字），不会被误判为注释。
    """
    path = path or TEXTS_FILE
    if not path.exists():
        return []
    out: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("# ") or line.startswith("##") or line.startswith("//"):
            continue
        out.append(line)
    return out
