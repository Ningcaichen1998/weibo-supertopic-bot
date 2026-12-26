# 微博超话助手

微博超话自动发帖工具：Cookie 登录、官方图源配图（带溯源校验）、随机延迟、每日上限、Flask 本地 Web 控制台。

> 同时支持：自动拉取关注超话 · 一键签到 · 文案随机生成/网上拉取 · 私信续火 · 按博主隔离图库 · 完全日志调试。

> ⚠️ 微博用户协议不鼓励自动化发布。本脚本请只用于**你自己的账号、你已加入的超话**。
> 频率过高、同一 IP 大量操作会触发风控（轻则发帖失败，重则账号被限），风险自负。

---

## 功能一览

| 模块 | 说明 |
|---|---|
| 账号管理 | Cookie 登录校验、控制台一键退出/换号登录 |
| 超话 | 自动拉取**关注的全部超话**、切换发帖目标、**一键签到所有关注超话** |
| 文案 | 手动编辑 / 本地随机生成（含花体英文）/ 从网上免费接口拉取 |
| 配图 | 只从指定官方微博抓取，三重归属校验 + 上传前压缩；**按博主分文件夹保存，切换图源不清空旧图库** |
| 发帖 | requests 接口优先，被风控自动切真实浏览器；随机延迟、每日上限 |
| 私信续火 | 拉关注列表/私信联系人 → 搜索勾选/手动填 uid → 目标管理 → 多行文案随机 → 一键群发，自动排除已添加目标 |
| 关注/粉丝清理 | 批量取消关注 / 移除粉丝，可按「无 V 认证」过滤，断点续传 + 随机延时防风控 |
| 调试 | 进程自杀、日志持久化 + 历史日志回看、完全日志（记录所有请求/操作/程序日志） |
| 控制台 | 本地 Web 界面，实时日志 + 历史日志查看，随时停止 |

---

## 快速开始

### 1. 获取 Cookie

**方法一（推荐）：浏览器扩展 Cookie-Editor**

1. 在 Chrome / Edge 应用商店安装扩展 **Cookie-Editor**
2. 打开 https://weibo.com 并登录
3. 点工具栏上的 Cookie-Editor 图标 → 点底部的 **Export（导出）**
4. 导出格式选 **Header String**（头部字符串）
5. 复制整串（形如 `SUB=_2A25...; SUBP=0033Wr...; XSRF-TOKEN=abc123...`）
6. 粘到 `.env` 的 `WEIBO_COOKIE=`（不加引号、不换行）

**方法二：F12 手动复制**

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

**方式 A：发行包（免安装，推荐给普通用户）**

从 [Releases](https://github.com/Ningcaichen1998/weibo-supertopic-bot/releases) 下载
`weibo-supertopic-bot-win64.zip`，解压后（无需安装 Python 或任何依赖，浏览器内核已内置）：

1. 把 `.env.example` 复制为 `.env`，填入 Cookie（见上文「获取 Cookie」）
2. 双击 `weibo-supertopic-bot.exe` 启动 Web 控制台
3. 或用命令行：
   ```bash
   weibo-bot.exe --check                                # 发帖体检
   clean-follows.exe --mode unfollow --dry-run          # 关注清理预览
   clean-follows.exe --mode unfollow --inactive-days 30 --dry-run   # 按不活跃筛选
   ```

**方式 B：Web 控制台（源码运行）** —— 双击 `启动-微博超话控制台.bat`，自动装依赖、启动并打开浏览器；
或手动 `python webui.py`（`--port 8080` 换端口，`--no-browser` 不开浏览器）。

**方式 C：命令行（源码运行）**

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

控制台「配图来源账号」里填昵称 + uid（可选），保存即改。
图库**按博主分文件夹**存在 `images/<uid>/`（无 uid 时用昵称），切换图源**不会清空**旧博主的图，
下次切回来直接复用；旧版根目录图库会在首次启动时自动迁移到对应博主文件夹。
抓图后每张图都登记原微博链接，可溯源。

---

## 配图只从官方微博来

`image_source.py` 负责：`screen_name` 反查 uid → 翻该账号微博 → 取原图下载 →
登记进当前博主目录下的 `_official_manifest.json`。

**三重归属校验**：跳过转发帖（`retweeted_status`）、pid 前 8 位须等于本人头像 pid 前缀
（微博图床 pid 前 8 位是上传者标识，最硬的溯源证据）、尺寸/文件头须是真实图片。

**上传前压缩**：原图 2~5MB 会等比缩到 1600px 重编码（实测 5.31MB → 0.97MB），缓存到当前博主目录下的 `_upload/`。

**传图接口要点**：走 `picupload.weibo.com/interface/pic_upload.php`，必须用
`data=1` + **原始二进制放 body**（成功码 `A00006`）；老的 base64 表单写法已失效。

---

## 私信自动续火

控制台「私信续火」卡片完成全流程，无需命令行：

1. **选数据源**：切换「关注列表 / 私信联系人」。关注列表按页翻到上限（默认 200，可调 20~1000），
   实测可拉全部 448 个关注；私信联系人走 `webim` 接口。
2. **搜索 + 勾选**：输入昵称/uid 过滤，勾选要加的好友，点「添加选中到续火」；也可直接按 uid 手动添加。
   每次拉取都会**自动排除已是续火目标**的人，避免重复添加。
3. **管理目标**：续火目标列表可单个删除，持久化在 `fire_targets.json`。
4. **续火文案**：多行填写，发送时**随机选 1 条**；默认 `🔥` / `🔥🔥` / `🔥🔥🔥` / `续火`。
   也可在 `.env` 的 `FIRE_TEXT` 里用 `\n` 分隔配置。
5. **一键续火**：点按钮后台群发，实时显示进度与结果；历史记录持久化在 `logs/fire_history.json`（最近 500 条）。

> 提示：给**自己**或**从未互发私信**的用户发私信会触发留言限制，续火请选真实互动过的好友。

---

## 关注/粉丝清理

`clean_follows.py` 批量取消关注或移除粉丝，可按「是否有 V 认证」过滤：

| 参数 | 说明 |
|---|---|
| `--mode unfollow` | 取消关注（我的关注） |
| `--mode remove-fans` | 移除粉丝（我的粉丝） |
| `--all` | 处理所有用户；不加则只处理无 V 认证的 |
| `--dry-run` | 只预览不执行（强烈建议先跑） |
| `--yes` | 跳过交互确认 |
| `--limit N` | 最多处理 N 个（先小批量试水） |
| `--inactive-days N` | 只处理最近 N 天从未发过微博的用户（按最新微博 id 反推时间） |
| `--delay-min / --delay-max` | 操作间隔秒数（防风控，默认 2~5） |

示例：

```bash
python clean_follows.py --mode unfollow --dry-run      # 预览要取关的无 V 关注
python clean_follows.py --mode unfollow --yes          # 执行取关
python clean_follows.py --mode remove-fans --all --yes # 移除所有粉丝（含 V）
```

要点：

- 移除粉丝是「软移除」：对方从你的粉丝列表消失、仍关注你、收不到通知（不是拉黑）。
- 已处理 uid 写入 `clean_unfollow.json` / `clean_removefans.json`（已加入 .gitignore），中断重跑自动跳过。
- 接口实测（2026-12）：取关走 `aj/f/unfollow`（成功码 `code=100000`），移除粉丝走
  `ajax/profile/destroyFollowers`（成功 `ok=1`）；旧接口 `aj/f/removeFan` 已废弃（一直「系统繁忙」）。

---

## 调试功能

控制台顶栏右侧提供三个调试开关，均不影响发帖主流程：

| 功能 | 位置 | 说明 |
|---|---|---|
| 进程自杀 | 顶栏「进程自杀」 | 立即终止 Web 控制台进程（`os._exit`），用于卡死时强退 |
| 日志持久化 + 历史回看 | 日志区下拉框 | 日志按天写入 `logs/`，下拉切换查看历史日志文件 |
| 完全日志 | 日志区「完全日志：关/开」 | 开启后把**所有请求、用户操作、程序 DEBUG 日志**同时写入 `logs/full_YYYYMMDD.log` 并输出到前端实时日志，便于排障；关闭恢复 INFO 级别 |

---

## 目录结构

```
weibo-supertopic-bot/
├── config.py              # 配置（读 .env），含容器 ID 解析、UA 校验、续火目标读写
├── .env.example           # 配置模板
├── logger_setup.py        # 日志（控制台 + 文件轮转）
├── state.py               # 每日计数持久化
├── weibo_client.py        # HTTP 层：登录校验 / 超话 / 签到 / 传图 / 发帖 / 私信续火 / 关注粉丝清理
├── clean_follows.py       # 关注/粉丝批量清理（取消关注 / 移除粉丝）
├── image_source.py        # 官方配图抓取 + 归属校验 + 压缩 + 按博主分目录
├── text_generator.py      # 文案本地随机生成（中英文句对 + 花体转换）
├── text_fetcher.py        # 文案网上拉取（一言 Hitokoto）
├── poster.py              # 业务层：选文案选图 → 延迟 → 发布 → 记账
├── playwright_poster.py   # 浏览器引擎：真实 UI 点按
├── main.py                # 命令行入口
├── webui.py               # 本地 Web 控制台（Flask）
├── templates/index.html   # 界面骨架
├── static/                # 前端样式与逻辑
├── texts.txt              # 文案库，一行一条
├── fire_targets.json      # 私信续火目标（uid + 昵称）
├── images/                # 配图：images/<uid>/ 按博主分目录（含 manifest 溯源 + _upload 压缩缓存）
└── logs/                  # 日志：按天 + 大小轮转；full_*.log 完全日志；fire_history.json 续火记录
```

---

## 故障排查

| 现象 | 处理 |
|---|---|
| `Cookie 缺少 SUB 字段` | 重新复制整行 Cookie |
| `未登录（ok=-100）` | Cookie 过期，更新 `.env` |
| 打印出的超话名不对 | ID 拿错（同名角色超话很多），换正确 URL |
| `接口要求人机验证` / `操作频繁` | 用 `HEADLESS=false` 手动过一次滑块；或停一天、调高延迟 |
| 图库一直 0 张 | 该账号最近没发带图微博，或翻页太少；确认图源博主 uid 填对 |
| 界面按钮点了没反应 | 别的任务在跑（单任务互斥），等它结束或点「停止」 |
| 私信提示留言限制 | 对方不是互动好友，换真实续火好友 |
| 关注列表拉不全 | 调高「最大拉取」上限（默认 200，可到 1000）；查看完全日志里的逐页详情 |

### 接口变了怎么办

`weibo_client.py` 顶部集中了所有 URL（`UPDATE_API` / `LEGACY_PROXY` / `DM_*` 等）。改版时：
`python main.py --count 1 -v` 看原始响应 → 浏览器 F12 手动发一条对照 → 替换字段；
实在不行就 `ENGINE=playwright`，UI 层不受接口变更影响。排查不清时打开「完全日志」看逐页/逐请求详情。

---

## 作者

[GitHub · Ningcaichen1998](https://github.com/Ningcaichen1998)
