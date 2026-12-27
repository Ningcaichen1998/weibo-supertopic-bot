# -*- coding: utf-8 -*-
"""微博 HTTP 客户端（Cookie 登录 / 登录态校验 / 超话信息 / 接口发帖）。

===========================================================================
这里的方法全部经过真机验证（2026-11 实测），结论如下：
===========================================================================
1. 登录态校验
   首页 HTML 里带 "uid":"<数字>" → 说明 Cookie 有效；
   再用 /ajax/profile/info?uid=<uid> 拿到昵称，双保险。
   （未登录时 /ajax/profile/info 返回 {"ok":-100,"url":".../login.php"}）

2. 超话身份校验
   GET https://weibo.com/page/<containerid> 的 <meta name="description">
   里直接写着「XXX超话，阅读数…帖子数…粉丝数…」——用它确认 ID 没拿错。

3. 发帖（重点）
   新版 PC 端发帖走 POST /ajax/statuses/update，而且在 axios 拦截器里会给
   这个请求挂一个 `fp` 参数 —— 由 passport.sinaimg.cn/js/fp/*.umd.js
   （window.wbBotDetector）生成的浏览器指纹 rid，纯脚本伪造不了。
   响应还可能带 data.verify，要求过易盾（yidun）滑块。

   ⇒ 所以 requests 发帖属于「能成算赚到」，被拦是常态；
     真正稳定的路径是 playwright_poster.py（真实浏览器里跑同样的 JS）。
     下面的 post_status() 会先试接口，遇到 verify/fp 拦截抛出 NeedVerify，
     由上层自动切浏览器。
===========================================================================
"""
from __future__ import annotations

import base64
import json
import logging
import mimetypes
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import requests


# ---------------------------------------------------------------------------
# 接口地址（接口变更时优先改这里）
# ---------------------------------------------------------------------------
HOME = "https://weibo.com/"
PROFILE_API = "https://weibo.com/ajax/profile/info"
PAGE_DETAIL = "https://weibo.com/page/{cid}"          # 超话新版 H5 入口，meta 里有名字
MY_TOPICS_API = "https://weibo.com/ajax_proxy/chaohua/pcmain/objs"  # 经常访问的超话
FOLLOWED_TOPICS_API = "https://weibo.com/ajax/profile/topicContent"  # 关注的超话（翻页）
FOLLOWED_TABID = "231093_-_chaohua"
CHECKIN_API = "https://weibo.com/p/aj/general/button"  # 老版 ajax 代理（超话签到）
CHECKIN_INNER_API = "http://i.huati.weibo.com/aj/super/checkin"  # 真实签到接口
DM_CONTACTS_API = "https://api.weibo.com/webim/2/direct_messages/contacts.json"  # 私信联系人
DM_SEND_API = "https://api.weibo.com/webim/2/direct_messages/new.json"            # 发私信
DM_REFERER = "https://api.weibo.com/chat/"
FOLLOWINGS_API = "https://weibo.com/ajax/friendships/friends"  # 关注/粉丝列表（relate 参数区分）
UNFOLLOW_API = "https://weibo.com/aj/f/unfollow"               # 取消关注（老版 aj 接口，实测可用）
DESTROY_FOLLOWERS_API = "https://weibo.com/ajax/profile/destroyFollowers"  # 移除粉丝
UPDATE_API = "https://weibo.com/ajax/statuses/update"  # 新版发帖
LEGACY_PROXY = "https://weibo.com/p/aj/proxy"          # 老版超话 ajax 代理
LEGACY_API_CODE = "http://i.huati.weibo.com/aj/super/create"
PIC_UPLOAD_API = "https://picupload.weibo.com/interface/pic_upload.php"
MYMBLOG_API = "https://weibo.com/ajax/statuses/mymblog"  # 官方微博时间线（抓图用）

LEGACY_SUCCESS_CODES = {"100000"}
LOGIN_HINTS = ("未登录", "请先登录", "登录已", "login", "passport", "cookie")

# ---------------------------------------------------------------------------
# 常量（避免魔术数字散落各处）
# ---------------------------------------------------------------------------
MAX_IMAGE_SIZE = 20 * 1024 * 1024   # 图片上传大小上限 20MB
UPLOAD_TIMEOUT = 90                  # 图片上传超时（秒），原图可能很大
POST_TIMEOUT = 30                   # 发帖接口超时（秒）
SNOWFLAKE_EPOCH = 515483463         # 微博雪花 ID 的起始 epoch（2010-01-01 毫秒级）
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Cookie 日志脱敏：只保留前后各 4 位
_COOKIE_SENSITIVE_KEYS = ("SUB", "SUBP", "XSRF-TOKEN", "WBPSESS", "SSOLGV",
                          "ALF", "SCF", "_T_WM")


def mask_cookie(key: str, value: str) -> str:
    """脱敏 Cookie 值：长度 > 12 时只显示前后各 4 位，否则全显示 ***。"""
    if not value:
        return ""
    if len(value) <= 12:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def mask_sensitive_data(text: str) -> str:
    """脱敏文本中的敏感 Cookie / Token 片段。

    匹配 key=value 形式，value 中可能含分号/空格以外的一切字符。
    长度 > 12 的值只保留前后各 4 位，否则替换为 ***。
    """
    masked = text
    for key in _COOKIE_SENSITIVE_KEYS:
        # 匹配 key=value 直到遇到分号、空格、换行或字符串结尾
        pattern = re.compile(
            rf"({re.escape(key)}=)([^;\s\n]+)",
            re.I,
        )
        def _mask_val(m: re.Match) -> str:
            prefix, val = m.group(1), m.group(2)
            if len(val) <= 12:
                return f"{prefix}***"
            return f"{prefix}{val[:4]}...{val[-4:]}"
        masked = pattern.sub(_mask_val, masked)
    return masked


class CookieExpired(Exception):
    """Cookie 失效 / 被踢下线。遇到就整体停止，不要继续消耗额度。"""


class NeedVerify(Exception):
    """接口要求浏览器指纹或人机验证 —— 该换 Playwright 了。"""


class WeiboAPIError(Exception):
    """接口调用失败（限流 / 无权限 / 参数不对），可重试或跳过。"""

    def __init__(self, message: str, status_code: int | None = None, body: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def parse_cookie_string(raw: str) -> dict[str, str]:
    """把浏览器里复制的一长串 Cookie 解析成 dict（容错 "Cookie:" 前缀 / 换行）。"""
    raw = (raw or "").strip()
    if raw.lower().startswith("cookie:"):
        raw = raw[len("cookie:"):]
    jar: dict[str, str] = {}
    for part in re.split(r"[;\n]", raw):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key:
            jar[key] = value.strip()
    return jar


def extract_container_id(text: str) -> str:
    """从任意 URL / 文本里抠出 100808 容器 ID。"""
    match = re.search(r"(100808[0-9a-f]{32})", text or "", re.I)
    return match.group(1).lower() if match else ""


def _looks_mobile(ua: str) -> bool:
    ua = ua or ""
    return any(k in ua for k in ("iPhone", "iPad", "Android", "Mobile"))


def human_sleep(seconds: float, log: logging.Logger, reason: str = "",
                should_stop=None) -> None:
    """可读的等待：每 15 秒报一次进度，避免看起来像卡死。

    should_stop 是个可调用对象，返回 True 就中断等待（Web UI 的「停止」按钮用）。
    """
    if seconds <= 0:
        return
    log.info("⏳ 等待 %.0f 秒%s", seconds, f"（{reason}）" if reason else "")
    remaining = float(seconds)
    while remaining > 0:
        step = min(15.0, remaining)
        time.sleep(step)
        remaining -= step
        if should_stop is not None and should_stop():
            log.warning("⏹ 收到停止指令，中断等待")
            return
        if remaining > 0:
            log.info("   … 还需 %.0f 秒", remaining)


# ---------------------------------------------------------------------------
# 端点配置（提取为 dataclass，方便测试时注入 mock URL）
# ---------------------------------------------------------------------------


@dataclass
class Endpoints:
    """微博接口端点集合。测试时可创建实例替换 URL 做 mock。"""
    home: str = HOME
    profile_api: str = PROFILE_API
    page_detail: str = PAGE_DETAIL
    my_topics_api: str = MY_TOPICS_API
    followed_topics_api: str = FOLLOWED_TOPICS_API
    followed_tabid: str = FOLLOWED_TABID
    checkin_api: str = CHECKIN_API
    checkin_inner_api: str = CHECKIN_INNER_API
    dm_contacts_api: str = DM_CONTACTS_API
    dm_send_api: str = DM_SEND_API
    dm_referer: str = DM_REFERER
    followings_api: str = FOLLOWINGS_API
    unfollow_api: str = UNFOLLOW_API
    destroy_followers_api: str = DESTROY_FOLLOWERS_API
    update_api: str = UPDATE_API
    legacy_proxy: str = LEGACY_PROXY
    legacy_api_code: str = LEGACY_API_CODE
    pic_upload_api: str = PIC_UPLOAD_API
    mymblog_api: str = MYMBLOG_API


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------
class WeiboClient:
    def __init__(self, cookie: str, timeout: int = 20, user_agent: str = "",
                 debug_raw: bool = False, endpoints: Endpoints | None = None):
        self.log = logging.getLogger("weibo.http")
        self.timeout = timeout
        self.debug_raw = debug_raw
        self.ep = endpoints or Endpoints()

        self.cookies = parse_cookie_string(cookie)
        if not self.cookies:
            raise CookieExpired("Cookie 解析结果为空，请检查 .env 里的 WEIBO_COOKIE")

        self.xsrf = unquote(self.cookies.get("XSRF-TOKEN", ""))
        self.ua = user_agent or DEFAULT_UA

        self.session = requests.Session()
        for key, value in self.cookies.items():
            self.session.cookies.set(key, value, domain=".weibo.com", path="/")

        self._uid: str | None = None

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    def _headers(self, referer: str = "", ajax: bool = True) -> dict:
        headers = {
            "User-Agent": self.ua,
            "Referer": referer or self.ep.home,
            "Origin": "https://weibo.com",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if ajax:
            headers["Accept"] = "application/json, text/plain, */*"
            headers["X-Requested-With"] = "XMLHttpRequest"
            if self.xsrf:
                headers["X-XSRF-TOKEN"] = self.xsrf
        return headers

    def _guard_login(self, resp: requests.Response, where: str) -> None:
        url = (resp.url or "").lower()
        # 移动端 UA 会被 weibo.com 强制跳转到移动站访客页，这不是 Cookie 的问题
        if "visitor" in url and _looks_mobile(self.ua):
            raise WeiboAPIError(
                f"{where}：weibo.com 把移动端 UA 跳转到了访客页"
                f"（{(resp.url or '')[:80]}…）。网页接口只接受桌面类 UA，"
                "把 UA_PRESET 换回 pc_chrome / pc_edge / mac_safari 即可，Cookie 本身没坏")
        if "passport.weibo.com" in url or "/login" in url or "visitor" in url:
            raise CookieExpired(f"{where}：被重定向到登录/访客页（{(resp.url or '')[:120]}）")
        if resp.status_code in (401, 403):
            raise CookieExpired(f"{where}：HTTP {resp.status_code}，Cookie 已失效或无权限")

    def _json(self, resp: requests.Response, where: str) -> dict:
        self._guard_login(resp, where)
        text = resp.text or ""
        if self.debug_raw:
            self.log.debug("[%s] status=%s body=%s", where, resp.status_code,
                           mask_sensitive_data(text[:1200]))
        try:
            data = resp.json()
        except ValueError:
            if any(h in text.lower() for h in ("登录", "passport", "verify", "验证")):
                raise CookieExpired(f"{where}：返回登录/验证页面，Cookie 已失效")
            raise WeiboAPIError(f"{where}：响应不是 JSON（HTTP {resp.status_code}）",
                                resp.status_code, text[:800])
        if not isinstance(data, dict):
            raise WeiboAPIError(f"{where}：异常响应结构：{text[:300]}", resp.status_code)
        return data

    # ------------------------------------------------------------------
    # 1. 登录态
    # ------------------------------------------------------------------
    def get_uid(self) -> str:
        """首页 HTML 里 `"uid":"1234567890"` —— 登录着就一定有。"""
        if self._uid:
            return self._uid
        try:
            resp = self.session.get(self.ep.home, timeout=self.timeout,
                                    headers={"User-Agent": self.ua, "Accept": "text/html"})
        except requests.RequestException as exc:
            raise WeiboAPIError(f"打开首页失败：{exc}")

        self._guard_login(resp, "首页")
        match = re.search(r'"uid"\s*:\s*"?(\d{5,})', resp.text or "")
        if not match:
            raise CookieExpired("首页里找不到 uid，说明当前是未登录状态")
        self._uid = match.group(1)
        return self._uid

    def validate_cookie(self) -> tuple[bool, str]:
        """返回 (是否有效, 说明)。不抛异常，方便 --check 直接用。"""
        if "SUB" not in self.cookies:
            return False, "Cookie 缺少 SUB 字段（登录态核心，必须复制上）"
        if not self.xsrf:
            self.log.warning("Cookie 里没有 XSRF-TOKEN，写操作很可能被拒")

        try:
            uid = self.get_uid()
        except CookieExpired as exc:
            return False, f"未登录：{exc}"
        except WeiboAPIError as exc:
            return False, str(exc)

        # 用 uid 拉昵称，进一步确认会话可用
        try:
            resp = self.session.get(f"{self.ep.profile_api}?uid={uid}", timeout=self.timeout,
                                    headers=self._headers())
        except requests.RequestException as exc:
            return False, f"拉取用户信息失败：{exc}"

        if resp.status_code in (401, 403):
            return False, f"HTTP {resp.status_code}，会话不可用"
        try:
            data = resp.json()
        except ValueError:
            return False, "用户信息接口返回非 JSON"

        ok_flag = str(data.get("ok"))
        if ok_flag == "-100":
            return False, f"未登录（ok=-100）：{str(data.get('url') or '')[:100]}"
        if ok_flag == "1" and data.get("data"):
            user = data["data"].get("user") or {}
            name = user.get("screen_name") or "未知"
            return True, f"Cookie 有效，账号：{name}（uid={uid}）"
        msg = data.get("message") or data.get("msg") or str(data)[:150]
        return False, f"校验失败：{msg}"

    # ------------------------------------------------------------------
    # 2. 超话信息
    # ------------------------------------------------------------------
    @staticmethod
    def _meta(html: str, key: str) -> str:
        """取 <meta name="key" content="...">，不依赖属性顺序。

        微博页面是 content 在前、name 在后：
            <meta content="XXX超话，阅读数:…" name="description" />
        所以必须逐个 meta 标签解析，不能写死顺序。
        """
        for tag in re.findall(r"<meta\b[^>]*>", html, re.I):
            name = re.search(r'name\s*=\s*["\']([^"\']+)["\']', tag, re.I)
            if not name or name.group(1).strip().lower() != key.lower():
                continue
            content = re.search(r'content\s*=\s*["\']([^"\']*)["\']', tag, re.I | re.S)
            if content:
                return content.group(1)
        return ""

    def fetch_topic(self, container_id: str) -> dict:
        """返回 {"id","name","desc"}；顺便验证这个超话存在、ID 没拿错。"""
        resp = self.session.get(self.ep.page_detail.format(cid=container_id), timeout=self.timeout,
                                headers={**self._headers(ajax=False),
                                         "Accept": "text/html,application/xhtml+xml"})
        self._guard_login(resp, "超话页")
        html = resp.text or ""

        desc = self._meta(html, "description")
        keywords = self._meta(html, "keywords")

        name = ""
        # description 形如：鞠婧祎杨采薇超话，阅读数:7301.6万、帖子数:4.1万…
        match = re.match(r"([^，,]{1,30}?)超话", desc)
        if match:
            name = match.group(1).strip()
        elif keywords:
            name = keywords.split("，")[0].replace("超话", "").strip()

        if not name:
            raise WeiboAPIError(
                f"拿不到超话信息（{container_id}）。请确认 ID 正确、且该超话存在",
                resp.status_code)
        return {"id": container_id, "name": name, "desc": desc, "keywords": keywords}

    def list_my_topics(self, count: int = 10) -> list[dict]:
        """列出本次登录账号「经常访问的超话」，用来找 ID 最方便。

        注意 count 不能给太大，接口对 count>10 会返回 400 参数错误。
        """
        try:
            resp = self.session.get(self.ep.my_topics_api, params={"count": count},
                                    timeout=self.timeout, headers=self._headers())
        except requests.RequestException as exc:
            raise WeiboAPIError(f"拉取超话列表失败：{exc}")

        data = self._json(resp, "超话列表")
        items = data.get("list") or []
        if not items and isinstance(data.get("data"), dict):
            items = data["data"].get("list") or []

        result = []
        for item in items:
            cid = extract_container_id(item.get("url") or item.get("scheme") or "")
            result.append({
                "name": item.get("object_name") or item.get("name") or "",
                "id": cid,
                "desc": (item.get("desc") or "").strip().replace("\n", " ")[:60],
            })
        return result

    # ------------------------------------------------------------------
    # 2.5 关注的超话（全部）+ 超话签到
    # ------------------------------------------------------------------
    @staticmethod
    def _topic_id_from(oid: str, link: str) -> str:
        """从 oid / link 里提取超话 ID，供签到接口用。

        参考 48tools：oid 形如 "1022:100808xxx" 或 "100808xxx"，
        签到接口的 id 取冒号后的部分；没有 oid 就从 link 里抠 100808。
        """
        if oid:
            if ":" in oid:
                return oid.split(":", 1)[1]
            cid = extract_container_id(oid)
            if cid:
                return cid
            return oid
        return extract_container_id(link)

    def list_followed_topics(self, page: int = 1) -> dict:
        """拉取「关注的全部超话」（topicContent 接口，按页返回）。

        返回 {"total_number": int, "items": [{"name","id","link","pic","desc"}]}。
        这是 48tools 的列表数据源；每页 20 条左右，page 递增直到 items 为空。
        注意：未登录 / Cookie 失效时接口返回 {"ok":-100,"url":".../login.php"}。
        """
        params = {"tabid": self.ep.followed_tabid, "page": int(page)}
        try:
            resp = self.session.get(self.ep.followed_topics_api, params=params,
                                    timeout=self.timeout, headers=self._headers())
        except requests.RequestException as exc:
            raise WeiboAPIError(f"拉取关注超话失败：{exc}")

        data = self._json(resp, "关注超话列表")

        # 未登录判定：ok=-100 且带 login.php 跳转
        if str(data.get("ok")) == "-100" and "login" in str(data.get("url") or "").lower():
            raise CookieExpired("关注超话接口返回未登录（ok=-100），Cookie 已失效")

        if str(data.get("ok")) != "1":
            raise WeiboAPIError(
                f"关注超话接口异常（ok={data.get('ok')}）：{str(data.get('url') or '')[:80]}")

        body = data.get("data") or {}
        items = []
        for item in body.get("list") or []:
            oid = str(item.get("oid") or "")
            link = str(item.get("link") or "")
            items.append({
                "name": str(item.get("title") or "").strip(),
                "id": self._topic_id_from(oid, link),
                "link": link,
                "pic": str(item.get("pic") or ""),
                "desc": str(item.get("content1") or item.get("intro") or "").strip(),
            })
        return {"total_number": int(body.get("total_number") or 0),
                "items": items}

    def checkin_topic(self, topic_id: str) -> dict:
        """给单个超话签到，返回 {"code","msg","message","success","already"}。

        成功 code=100000，提示在 data.alert_title + data.alert_subtitle；
        失败看 msg。参考 48tools 的 requestTopicCheckin。
        already=True 表示「今天已签过」（幂等，非失败）。
        """
        params = {"api": self.ep.checkin_inner_api, "id": topic_id}
        try:
            resp = self.session.get(self.ep.checkin_api, params=params,
                                    timeout=self.timeout,
                                    headers=self._headers(referer=self.ep.home))
        except requests.RequestException as exc:
            raise WeiboAPIError(f"签到请求失败：{exc}")

        data = self._json(resp, f"超话签到({topic_id})")
        code = data.get("code")
        try:
            code_num = int(code)
        except (TypeError, ValueError):
            code_num = -1

        inner = data.get("data") if isinstance(data.get("data"), dict) else {}
        msg = str(data.get("msg") or "")

        success = code_num == 100000
        already = code_num == 382004

        if success:
            message = " ".join(str(x) for x in (
                inner.get("alert_title"), inner.get("alert_subtitle")) if x).strip()
            if not message:
                message = inner.get("tipMessage") or "签到成功"
        elif already:
            message = "今天已签到"
        else:
            message = msg or inner.get("alert_subtitle") or inner.get("tipMessage") or "签到失败"

        return {"code": code_num, "msg": msg, "message": message,
                "success": success, "already": already}

    # ------------------------------------------------------------------
    # 2.6 私信（续火）
    # ------------------------------------------------------------------
    def _dm_headers(self) -> dict:
        """私信接口在 api.weibo.com 域，Referer 指向私信页；
        不带 Origin / XSRF，实测这样才能成功（发帖那套 headers 不适用）。"""
        return {
            "User-Agent": self.ua,
            "Referer": self.ep.dm_referer,
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
        }

    def list_contacts(self) -> list[dict]:
        """拉私信联系人列表，返回 [{uid, name, last_text, last_at, unread}]。"""
        try:
            resp = self.session.get(self.ep.dm_contacts_api,
                                    params={"special_source": "3"},
                                    timeout=self.timeout,
                                    headers=self._dm_headers())
        except requests.RequestException as exc:
            raise WeiboAPIError(f"拉取私信联系人失败：{exc}")

        data = self._json(resp, "私信联系人")
        contacts = data.get("contacts") or []
        result = []
        for c in contacts:
            user = c.get("user") if isinstance(c.get("user"), dict) else {}
            msg = c.get("message") if isinstance(c.get("message"), dict) else {}
            uid = str(user.get("idstr") or user.get("id") or msg.get("sender_id") or "")
            name = user.get("screen_name") or msg.get("sender_screen_name") or ""
            result.append({
                "uid": uid,
                "name": name,
                "last_text": str(msg.get("text") or ""),
                "last_at": str(msg.get("created_at") or ""),
                "unread": int(c.get("unread_count") or 0),
            })
        return result

    def send_direct_message(self, uid: str, text: str) -> dict:
        """给指定 uid 发私信，返回 {success, id, message}。"""
        payload = {"uid": str(uid), "text": text,
                   "_t": str(int(time.time() * 1000))}
        try:
            resp = self.session.post(self.ep.dm_send_api, data=payload,
                                     timeout=self.timeout,
                                     headers=self._dm_headers())
        except requests.RequestException as exc:
            raise WeiboAPIError(f"发私信网络错误：{exc}")

        data = self._json(resp, f"发私信({uid})")
        msg_id = str(data.get("idstr") or data.get("id") or "")
        if msg_id:
            return {"success": True, "id": msg_id, "message": f"已发送（id {msg_id}）"}
        err = str(data.get("error") or data.get("error_msg") or data.get("msg") or "")
        if not err:
            err = f"异常返回：{str(data)[:200]}"
        return {"success": False, "id": "", "message": err}

    def list_followings(self, page: int = 1) -> tuple[list[dict], int]:
        """拉关注列表（简版，只返回 uid + name）。向后兼容的薄封装。

        新代码请直接用 list_friendships(page, relate="follow")，
        它多带回 verified / verified_type 等字段供过滤用。
        """
        items, total = self.list_friendships(page=page, relate="follow")
        # 只保留旧调用者期望的两个字段
        return [{"uid": u["uid"], "name": u["name"]} for u in items], total

    # ------------------------------------------------------------------
    # 2.7 关注 / 粉丝清理
    # ------------------------------------------------------------------
    def list_friendships(self, page: int = 1, relate: str = "follow") -> tuple[list[dict], int]:
        """拉关注（relate=follow）或粉丝（relate=fans）列表，返回 (items, total_number)。

        相比 list_followings，这里多带回 verified / verified_type / follow_me，
        供「只清理无 V 用户」过滤用。

        注意：
        - 关注列表总数在 total_number，粉丝列表总数在 followers_count（字段不一致）。
        - 粉丝列表每页数量可能少于 20（微博会过滤异常账号），不能用「少于 20 = 最后一页」
          判断翻完，要翻到 items 为空或达到总数。
        """
        params = {"uid": self.get_uid(), "page": int(page), "count": 20, "relate": relate}
        if relate == "fans":
            params["fansSortType"] = "fansCount"
        try:
            resp = self.session.get(self.ep.followings_api, params=params,
                                    timeout=self.timeout, headers=self._headers())
        except requests.RequestException as exc:
            raise WeiboAPIError(f"拉取{'粉丝' if relate == 'fans' else '关注'}列表失败：{exc}")

        data = self._json(resp, f"{'粉丝' if relate == 'fans' else '关注'}列表")
        users = data.get("users") or []
        total = int(data.get("total_number") or data.get("followers_count") or 0)
        result = []
        for u in users:
            result.append({
                "uid": str(u.get("idstr") or u.get("id") or ""),
                "name": u.get("screen_name") or u.get("name") or "",
                "verified": bool(u.get("verified")),
                "verified_type": u.get("verified_type"),
                "follow_me": u.get("follow_me") is True,
                "status_id": str(u.get("status_id") or u.get("status_idstr") or ""),
                "statuses_count": int(u.get("statuses_count") or 0),
            })
        return result, total

    def unfollow(self, uid: str) -> bool:
        """取消关注某个用户。成功返回 True。

        实测（2026-12）：新版 /ajax/friendships/destroy|destory 均已 404，
        现在走老版 /aj/f/unfollow，成功码 code=100000。
        """
        payload = {"ajwvr": "6", "uid": str(uid), "__rnd": str(int(time.time() * 1000))}
        try:
            resp = self.session.post(self.ep.unfollow_api, data=payload,
                                     timeout=self.timeout, headers=self._headers())
        except requests.RequestException as exc:
            raise WeiboAPIError(f"取消关注网络错误：{exc}")

        data = self._json(resp, f"取消关注({uid})")
        return str(data.get("code")) == "100000"

    def remove_fan(self, uid: str) -> bool:
        """移除粉丝。成功返回 True。

        实测（2026-12）：旧接口 /aj/f/removeFan 已废弃（一直「系统繁忙」），
        现在走 /ajax/profile/destroyFollowers，成功返回 ok=1。
        """
        payload = {"uid": str(uid)}
        try:
            resp = self.session.post(self.ep.destroy_followers_api, data=payload,
                                     timeout=self.timeout, headers=self._headers())
        except requests.RequestException as exc:
            raise WeiboAPIError(f"移除粉丝网络错误：{exc}")

        data = self._json(resp, f"移除粉丝({uid})")
        return data.get("ok") == 1

    # ------------------------------------------------------------------
    # 3. 图片上传（接口方案用）
    # ------------------------------------------------------------------
    def upload_image(self, image_path: Path) -> str:
        """上传图片，返回 pid（发帖时作为 pic_id）。

        实测（2026-11-22）：真实 PC 客户端是把**原始二进制**直接放 body，
        配 data=1，成功码是 A00006。
        老的 base64 表单写法（data=base64 + b64_data 字段）现在会返回
        {"code":"A20001","pics":{"pic_1":{"ret":-4}}}，所以只作为兜底。
        """
        raw = image_path.read_bytes()
        if not raw:
            raise WeiboAPIError(f"图片是空文件：{image_path}")
        if len(raw) > MAX_IMAGE_SIZE:
            raise WeiboAPIError(f"图片过大（{len(raw)/1024/1024:.1f}MB）")

        self.log.info("上传图片：%s（%.0f KB）", image_path.name, len(raw) / 1024)
        errors: list[str] = []

        # ---- 方案 1：原始二进制（当前客户端做法）----
        try:
            pid = self._upload_binary(raw)
            if pid:
                self.log.info("图片上传成功 pid=%s", pid)
                return pid
        except CookieExpired:
            raise
        except Exception as exc:                    # noqa: BLE001
            errors.append(f"二进制上传失败：{exc}")
            self.log.debug("二进制上传失败：%s", exc)

        # ---- 方案 2：老的 base64 表单（兜底）----
        try:
            pid = self._upload_base64(raw, image_path)
            if pid:
                self.log.info("图片上传成功（base64 兜底）pid=%s", pid)
                return pid
        except CookieExpired:
            raise
        except Exception as exc:                    # noqa: BLE001
            errors.append(f"base64 上传失败：{exc}")

        raise WeiboAPIError("图片上传失败 → " + "；".join(errors))

    def _upload_binary(self, raw: bytes) -> str | None:
        headers = self._headers()
        headers.pop("X-Requested-With", None)       # 真实客户端不带这个头
        headers["Content-Type"] = "multipart/form-data"
        try:
            resp = self.session.post(
                self.ep.pic_upload_api,
                params={"app": "miniblog", "s": "json", "p": "1", "data": "1"},
                data=raw, timeout=max(self.timeout, UPLOAD_TIMEOUT), headers=headers,
            )
        except requests.RequestException as exc:
            raise WeiboAPIError(f"图片上传网络错误：{exc}")

        text = resp.text or ""
        try:
            data = resp.json()
        except ValueError:
            raise WeiboAPIError(f"上传返回非 JSON：{text[:160]}", resp.status_code, text[:400])

        # 老格式：{"ret":1,"pic":{"pid":"..."}}
        if data.get("ret") and isinstance(data.get("pic"), dict):
            return str(data["pic"].get("pid") or "") or None

        code = str(data.get("code") or "")
        pics = (data.get("data") or {}).get("pics") or data.get("pics") or {}
        pid = (pics.get("pic_1") or {}).get("pid")
        if code == "A00006" and pid:
            return str(pid)

        if any(h in text.lower() for h in LOGIN_HINTS):
            raise CookieExpired(f"上传图片时提示未登录（code={code}）")
        count = (data.get("data") or {}).get("count")
        raise WeiboAPIError(f"code={code or '无'} count={count}：{text[:200]}",
                            resp.status_code, text[:400])

    def _upload_base64(self, raw: bytes, image_path: Path) -> str | None:
        mime = mimetypes.guess_type(image_path.name)[0] or "image/jpeg"
        data_uri = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")

        headers = self._headers()
        headers.pop("Content-Type", None)
        try:
            resp = self.session.post(
                self.ep.pic_upload_api,
                params={"app": "miniblog", "s": "json", "p": "1",
                        "or": "0", "data": "base64", "mime": mime},
                files={"b64_data": (None, data_uri)},
                timeout=max(self.timeout, UPLOAD_TIMEOUT - 30), headers=headers,
            )
        except requests.RequestException as exc:
            raise WeiboAPIError(f"图片上传网络错误：{exc}")

        text = resp.text or ""
        try:
            pid = resp.json().get("data", {}).get("pics", {}).get("pic_1", {}).get("pid")
            if pid:
                return str(pid)
        except ValueError:
            pass
        match = re.search(r'"pid"\s*:\s*"([^"]+)"', text)
        return match.group(1) if match else None

    # ------------------------------------------------------------------
    # 4. 接口发帖
    # ------------------------------------------------------------------
    def post_status(self, text: str, container_id: str,
                    pic_id: str | None = None) -> str:
        """先试新版接口，再试老版超话代理。成功返回 "ok"。

        抛 NeedVerify 表示「必须换浏览器」，抛 WeiboAPIError 表示接口层失败。
        """
        modern_error: Exception | None = None
        try:
            return self._post_modern(text, container_id, pic_id)
        except NeedVerify:
            raise
        except CookieExpired:
            raise
        except WeiboAPIError as exc:
            modern_error = exc
            self.log.warning("新版接口失败：%s；尝试老版超话代理…", exc)

        try:
            return self._post_legacy(text, container_id, pic_id)
        except CookieExpired:
            raise
        except NeedVerify:
            raise
        except WeiboAPIError as exc:
            raise WeiboAPIError(f"两套接口都失败。新版：{modern_error} / 老版：{exc}",
                                getattr(exc, "status_code", None),
                                getattr(exc, "body", ""))

    def _post_modern(self, text: str, container_id: str, pic_id: str | None) -> str:
        referer = f"https://weibo.com/p/{container_id}"
        payload = {
            "content": text,
            "page_id": container_id,      # 新版接口的超话参数就是 100808xxx 本身
            "visible": "0",               # 0=公开
            "publish_immediately": "1",
            "stopic": "1",                # 标记为超话帖
        }
        if pic_id:
            payload["pic_id"] = pic_id

        try:
            resp = self.session.post(
                self.ep.update_api, data=payload, timeout=max(self.timeout, POST_TIMEOUT),
                headers={**self._headers(referer=referer),
                         "Content-Type": "application/x-www-form-urlencoded",
                         "Origin": "https://weibo.com"},
            )
        except requests.RequestException as exc:
            raise WeiboAPIError(f"发帖网络错误：{exc}")

        data = self._json(resp, "发帖")

        # data.verify 出现 = 要过易盾滑块，接口走不通
        inner = data.get("data") if isinstance(data.get("data"), dict) else {}
        if inner.get("verify") or data.get("verify"):
            raise NeedVerify("接口要求人机验证（易盾滑块），需要真实浏览器")

        ok_flag = str(data.get("ok"))
        if ok_flag in ("1", "100000"):
            self.log.info("新版接口发帖成功")
            return "ok"

        msg = str(data.get("msg") or data.get("message") or "")
        if "--fp--" in msg or "验证" in msg or "频繁" in msg or "安全" in msg:
            raise NeedVerify(f"接口判定为机器行为：{msg}")
        if any(h in msg.lower() for h in LOGIN_HINTS):
            raise CookieExpired(f"发帖时提示未登录：{msg}")
        raise WeiboAPIError(f"发帖被拒绝（ok={ok_flag}）：{msg or '无返回信息'}",
                            resp.status_code, resp.text[:800])

    def _post_legacy(self, text: str, container_id: str, pic_id: str | None) -> str:
        referer = f"https://weibo.com/p/{container_id}/super_index"
        payload = {
            "api": self.ep.legacy_api_code,
            "page_id": container_id,
            "text": text,
            "title": "",
            "pic_id": pic_id or "",
            "module_id": "",
            "location": "",
            "visible": "0",
            "_t": "0",
        }
        try:
            resp = self.session.post(self.ep.legacy_proxy, params={"ajwvr": "6"}, data=payload,
                                     timeout=max(self.timeout, POST_TIMEOUT),
                                     headers=self._headers(referer=referer))
        except requests.RequestException as exc:
            raise WeiboAPIError(f"老版接口网络错误：{exc}")

        data = self._json(resp, "老版发帖")
        code = str(data.get("code", ""))
        message = str(data.get("msg") or "")
        if code in LEGACY_SUCCESS_CODES:
            self.log.info("老版接口发帖成功 code=%s", code)
            return "ok"
        if "验证" in message or "频繁" in message:
            raise NeedVerify(f"老版接口要求验证：{message}")
        raise WeiboAPIError(f"老版接口拒绝：code={code} msg={message or '无'}",
                            resp.status_code, resp.text[:800])
