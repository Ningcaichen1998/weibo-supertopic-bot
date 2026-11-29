# 微博超话自动发帖脚本

Cookie 登录 · 自动拉取关注超话 · 超话签到 · 文案随机生成/网上拉取 · 官方配图 · 随机延迟 · 每日限额 · 本地 Web 控制台

> ⚠️ 微博用户协议不鼓励自动化发布。本脚本请只用于**你自己的账号、你已加入的超话**。
> 频率过高、同一 IP 大量操作会触发风控（轻则发帖失败，重则账号被限），风险自负。

---

## 功能一览

| 模块 | 说明 |
|---|---|
| 账号管理 | Cookie 登录校验、控制台一键退出/换号登录 |
| 超话 | 自动拉取**关注的全部超话**、切换发帖目标、**一键签到所有关注超话** |
| 文案 | 手动编辑 / 本地随机生成（含花体英文）/ 从网上免费接口拉取 |
| 配图 | 只从指定官方微博抓取，三重归属校验 + 上传前压缩 |
| 发帖 | requests 接口优先，被风控自动切真实浏览器；随机延迟、每日上限 |
| 控制台 | 本地 Web 界面，实时日志 + 历史日志查看，随时停止 |

---

## 快速开始

### 1. 获取 Cookie

1. Chrome 打开 https://weibo.com ，确认**已登录**
2. `F12` → **Network** → 刷新页面（F5）
3. 点任意一条 `weibo.com` 请求 → **Request Headers** 里的 `Cookie:`，整行复制
4. 粘到 `.env` 的 `WEIBO_COOKIE=`（不加引号、不换行）

关键是 `SUB`（核心登录态）、`SUBP`、`XSRF-TOKEN`（写操作防伪）。有效期几天到几周，
失效后脚本会立即停止并提示，不会白白消耗当天额度。

### 2. 获取超话 ID

两种方式任选：

- **控制台里一键拉取**（推荐）：登录后点「拉取我的超话」，从关注列表里选目标。
- **手动填**：把超话主页完整 URL 贴进 `.env` 的 `SUPER_TOPIC_URL`（形如
  `https://weibo.com/p/100808c70ee2f1b8fb49a51721ec1c1a01aefc`），脚本自己抠 ID。

脚本会用超话页 `<meta name="description">` 反查超话名并打印，一眼确认 ID 没拿错。

### 3. 安装

```bash
cd weibo-supertopic-bot
pip install -r requirements.txt
playwright install chromium        # 首次需要下载浏览器内核

cp .env.example .env               # Windows: copy .env.example .env
# 编辑 .env：填 WEIBO_COOKIE 和 SUPER_TOPIC_URL
```

### 4. 运行

**方式 A：Web 控制台（推荐）** —— 双击 `启动-微博超话控制台.bat`，自动装依赖、启动并打开浏览器；
或手动 `python webui.py`（`--port 8080` 换端口，`--no-browser` 不开浏览器）。

**方式 B：命令行**

```bash
python main.py --check                    # 体检（只读，强烈建议先跑）
python main.py --dry-run                  # 演练：选文案选图等待，但不发布
python main.py --count 3                  # 发 3 条
python main.py --engine playwright        # 强制走真实浏览器
```

退出码：`0` 正常 / `1` 配置或接口问题 / `2` Cookie 失效 / `3` 今日额度用尽

---

## 常用配置

### 每日上限（DAILY_LIMIT）

三个入口改同一个值：控制台左栏「每日上限」点保存（立刻生效）、
`python main.py --set-limit 5`、或直接改 `.env`。范围 1~50。改大只放宽上限，
**今日已发条数不清零**；想重置计数删 `state.json`。

### User-Agent（UA_PRESET）

内置 5 个预设：`pc_chrome`（默认）、`pc_edge`、`mac_safari`、`iphone`、`android_chrome`。

两个必须知道的实测事实：

1. **UA 改不了「来自 XXX」**——帖子来源由服务端按调用方 appkey 写死，网页接口永远是「微博网页版」。
2. **手机 UA 会让整条链路瘫掉**——手机 UA 访问 `weibo.com` 会被 302 到访客页，接口全废。
   配置校验会拒绝手机 UA 并提示原因，这是故意的，不是 bug。

### 图库来源（OFFICIAL_SCREEN_NAME / OFFICIAL_UID）

控制台「配图来源账号」里填昵称 + uid（可选），保存即改，旧图库自动清空。
抓图后每张图都登记原微博链接，可溯源。

---

## 配图只从官方微博来

`image_source.py` 负责：`screen_name` 反查 uid → 翻该账号微博 → 取原图下载 →
登记进 `images/_official_manifest.json`。

**三重归属校验**：跳过转发帖（`retweeted_status`）、pid 前 8 位须等于本人头像 pid 前缀
（微博图床 pid 前 8 位是上传者标识，最硬的溯源证据）、尺寸/文件头须是真实图片。

**上传前压缩**：原图 2~5MB 会等比缩到 1600px 重编码（实测 5.31MB → 0.97MB），缓存到 `images/_upload/`。

**传图接口要点**：走 `picupload.weibo.com/interface/pic_upload.php`，必须用
`data=1` + **原始二进制放 body**（成功码 `A00006`）；老的 base64 表单写法已失效。

---

## 目录结构

```
weibo-supertopic-bot/
├── config.py              # 配置（读 .env），含容器 ID 解析与校验
├── .env.example           # 配置模板
├── logger_setup.py        # 日志（控制台 + 文件轮转）
├── state.py               # 每日计数持久化
├── weibo_client.py        # HTTP 层：登录校验 / 超话 / 签到 / 传图 / 发帖
├── image_source.py        # 官方配图抓取 + 归属校验 + 压缩
├── text_generator.py      # 文案本地随机生成（中英文句对 + 花体转换）
├── text_fetcher.py        # 文案网上拉取（一言 Hitokoto）
├── poster.py              # 业务层：选文案选图 → 延迟 → 发布 → 记账
├── playwright_poster.py   # 浏览器引擎：真实 UI 点按
├── main.py                # 命令行入口
├── webui.py               # 本地 Web 控制台（Flask）
├── templates/index.html   # 界面骨架
├── static/                # 前端样式与逻辑
├── texts.txt              # 文案库，一行一条
├── images/                # 配图（带 manifest 溯源）
└── logs/                  # 日志（按天 + 大小轮转）
```

---

## 故障排查

| 现象 | 处理 |
|---|---|
| `Cookie 缺少 SUB 字段` | 重新复制整行 Cookie |
| `未登录（ok=-100）` | Cookie 过期，更新 `.env` |
| 打印出的超话名不对 | ID 拿错（同名角色超话很多），换正确 URL |
| `接口要求人机验证` / `操作频繁` | 用 `HEADLESS=false` 手动过一次滑块；或停一天、调高延迟 |
| 图库一直 0 张 | 该账号最近没发带图微博，或翻页太少 |
| 界面按钮点了没反应 | 别的任务在跑（单任务互斥），等它结束或点「停止」 |

### 接口变了怎么办

`weibo_client.py` 顶部集中了所有 URL（`UPDATE_API` / `LEGACY_PROXY` 等）。改版时：
`python main.py --count 1 -v` 看原始响应 → 浏览器 F12 手动发一条对照 → 替换字段；
实在不行就 `ENGINE=playwright`，UI 层不受接口变更影响。

---

## 作者

[GitHub · Ningcaichen1998](https://github.com/Ningcaichen1998)
