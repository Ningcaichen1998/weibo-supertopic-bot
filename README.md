# 微博超话自动发帖脚本

Cookie 登录 · 指定超话 · 文案随机 · **配图只从官方微博抓** · 随机延迟 · 每日限额 · 完整日志 · 本地 Web 控制台

> ⚠️ 微博用户协议不鼓励自动化发布。本脚本请只用于**你自己的账号、你已加入的超话**。
> 频率过高、同一 IP 大量操作会触发风控（轻则发帖失败，重则账号被限），风险自负。

---

## 一、如何获取 Cookie

1. Chrome 打开 https://weibo.com ，确认**已登录**（右上角能看到头像）
2. `F12` → **Network** → 刷新页面（F5）
3. 点任意一条 `weibo.com` 域名下的请求（第一条 `weibo.com/` 文档请求最省事）
4. 右侧 **Headers → Request Headers**，找到 `Cookie:`，**整行值复制**
5. 粘到 `.env` 的 `WEIBO_COOKIE=`（不加引号、不换行）

| 字段 | 作用 | 缺了会怎样 |
|---|---|---|
| `SUB` | 核心登录态 | 直接未登录 |
| `SUBP` | 会话辅助 | 大概率掉登录 |
| `XSRF-TOKEN` | 写操作防伪 | 发帖被 403 |

有效期一般几天到几周。改密码、退出登录、换城市 IP、长时间无操作都会失效。
脚本遇到失效会**立即停止并提示**，不会白白消耗当天额度。

---

## 二、如何获取超话 ID

超话主页地址长这样：

```
https://weibo.com/p/100808c70ee2f1b8fb49a51721ec1c1a01aefc
                       └─── 这一段就是容器 ID ───┘
```

**最省事的做法**：把地址栏 URL 整条贴进 `.env` 的 `SUPER_TOPIC_URL`，脚本自己抠 ID。
也可以只把 `100808…` 那 48 个字符填进 `SUPER_TOPIC_CONTAINER_ID`。

脚本会用超话页 `<meta name="description">` 反查超话名字并打印出来，
**你一眼就能确认 ID 有没有拿错**（例如打印出「鞠婧祎杨采薇」，说明不是你要的那个超话）。

找 ID 的另一个办法（不用猜、不用抓包）：

```bash
python main.py --my-topics        # 列出本账号「经常访问的超话」及其 ID
```

前提：该账号已关注/加入这个超话，且满足超话发帖等级（部分超话要求 3 级以上）。

---

## 三、安装

```bash
cd weibo-supertopic-bot
pip install -r requirements.txt
playwright install chromium        # 首次需要下载浏览器内核

cp .env.example .env               # Windows: copy .env.example .env
# 编辑 .env：填 WEIBO_COOKIE 和 SUPER_TOPIC_URL
```

---

## 四、运行

### 方式 A：Web 控制台（推荐）

双击工作区根目录的 **`启动-微博超话控制台.bat`** 即可（自动装缺失依赖、启动并打开浏览器）。

或手动：

```bash
python webui.py                    # 自动打开 http://127.0.0.1:5000
python webui.py --port 8080        # 换端口
python webui.py --no-browser       # 不自动开浏览器
```

界面上能做全套：看登录态 / 超话 / 今日额度、抓配图（带缩略图墙）、改文案、
**改每日上限**、设条数与延迟、选引擎、一键发帖、随时停止、实时日志。

只监听 `127.0.0.1`，不对外暴露——因为进程里握着你的 Cookie。

### 每日上限改哪里

三个入口，改的是同一个 `DAILY_LIMIT`：

| 入口 | 操作 | 生效 |
|---|---|---|
| 界面（推荐） | 左栏「每日上限」填数字 → 点**保存** | 立刻生效，同时写回 `.env` |
| 命令行 | `python main.py --set-limit 5` | 立刻生效（写 `.env` 后退出） |
| 手改 | `.env` 第 18 行 `DAILY_LIMIT=3` | 下次启动生效 |

范围 1~50。改大只是放宽**上限**，今日已发条数不清零——比如今天发了 3 条，
把上限从 3 调到 5，就变成「3/5，还剩 2 条」。想重置当天计数（通常没必要，
也容易踩风控）：

```bash
rm state.json          # 删掉当日计数
```

### User-Agent 改哪里

同样三个入口，改的是 `UA_PRESETS` 里的一个名字或一整串自定义 UA：

| 入口 | 操作 |
|---|---|
| 界面 | 左栏「User-Agent」下拉选预设 → 点**应用**（选 custom 会冒出输入框） |
| 命令行 | `python main.py --ua iphone` / `python main.py --ua "完整的UA字符串"` |
| 查预设 | `python main.py --ua-list` |
| 手改 | `.env` 的 `UA_PRESET=` 与 `USER_AGENT=` |

内置 5 个预设：

| key | 说明 | 可用性 |
|---|---|---|
| `pc_chrome` | Chrome 131 · Windows | ✅ 默认 |
| `pc_edge` | Edge 131 · Windows | ✅ 已实测 |
| `mac_safari` | Safari 17 · macOS | ✅ 已实测 |
| `iphone` | Safari · iPhone 17.4 | ⚠ 会让接口全部失效 |
| `android_chrome` | Chrome 131 · Android 14 | ⚠ 同上 |

⚠️ **两个必须知道的事实**（都实测过）：

1. **UA 改不了「来自 XXX」**。帖子的来源是服务端按调用方的 appkey 写死的，`weibo.com/ajax/*`
   永远记为「微博网页版」。你换了 UA，帖子照样显示「微博网页版」。
2. **手机 UA 会让整条链路瘫掉**。拿手机 UA 打 `weibo.com`，会被 302 到
   `visitor.passport.weibo.cn` 访客页，Cookie 校验直接失败；而且本套 Cookie 是 `.weibo.com`
   域的，`m.weibo.cn` 那边不认，实测 `login=False`。
   所以配置校验会把手机 UA 判为错误、**拒绝发帖**，并直接告诉你原因——这是故意的，
   不是 bug。手机 UA 只适合拿来做接口对照实验。

真正能改来源的只有一条路：用微博开放平台的应用（appkey + 签名）或官方客户端发。
那属于另一套东西，不在这个脚本范围内。

### 方式 B：命令行

```bash
python main.py --check                                   # 体检（只读，强烈建议先跑）
python main.py --dry-run                                 # 演练：选文案选图等待，但不发布
python main.py                                           # 发 1 条
python main.py --count 3                                 # 发 3 条
python main.py --engine playwright                       # 强制走真实浏览器

python main.py --official-info                           # 看官方图源账号（uid / 认证 / 粉丝）
python main.py --fetch-images --pages 3 --limit 30       # 抓配图
python main.py --check --topic-url "https://weibo.com/p/100808xxxx"   # 临时换超话
python main.py --set-limit 5                            # 改每日上限（写回 .env）
python main.py --ua iphone                              # 切 UA 预设（写回 .env）
python main.py --ua-list                                # 看全部 UA 预设
```

退出码：`0` 正常 / `1` 配置或接口问题 / `2` Cookie 失效 / `3` 今日额度用尽

---

## 五、为什么有两套引擎（实测结论，别跳过）

**2026-11-22 实测更新：纯 requests 直接发帖成功，不需要 `fp`。**

我扒过 PC 端 JS 包（`h5.sinaimg.cn/m/weibo-pro-next/...`），里面确实有：发帖接口是
`POST /ajax/statuses/update`，前端 axios 拦截器会给发帖请求挂 `fp`
（`passport.sinaimg.cn/js/fp/*.umd.js` 算出的浏览器指纹），页面还预加载易盾滑块。

但实际打接口时，微博**并没有强制校验 `fp`**——只用 Cookie + `XSRF-TOKEN` 就返回了
`ok=1`，帖子正常进超话。所以指纹是「前端会带、服务端未强校验」，不是硬门槛。
原先「纯 requests 做不到」的判断偏保守，已纠正。

这不代表可以掉以轻心：风控是按账号行为动态开的。同一天连发、新注册号、机房 IP、
或账号近期有异常，都可能突然改判并返回 `data.verify`（要滑块）或「操作频繁」。
所以两套引擎都保留，`ENGINE` 策略是：

| 值 | 行为 |
|---|---|
| `auto`（默认） | 先试接口；一旦返回 `verify` / 判定机器 / 接口报错，自动切真实浏览器，后续都走浏览器 |
| `requests` | 只走接口，失败就失败（快，适合验证接口是否还通） |
| `playwright` | 只走真实浏览器（抗风控最强，慢） |

浏览器引擎做的事和真人一致：打开超话 → 点「发帖」→ 逐字输入 → 传图 → 点「发送」→ 等结果。
`HEADLESS=false` 时窗口可见，万一弹滑块你可以自己拖一下，脚本会等你（`POST_WAIT`）。

### 首次真发记录（2026-11-22 16:16:32）

| 项目 | 结果 |
|---|---|
| 引擎 | `requests`（未触发 Playwright 兜底） |
| 接口 | `POST /ajax/statuses/update` → `ok=1` |
| 耗时 | 约 1 秒 |
| 帖子 | 测试账号时间线（URL 已脱敏） |
| 超话归属 | `url_title=鞠婧祎超话`、`short_url=#鞠婧祎[超话]#`、`name=【超话】鞠婧祎` |
| 可见性 | `visible.type=0`（公开）；**匿名无 Cookie** 访问 `ok=1`，`source=鞠婧祎超话` |

三条独立证据（账号时间线 / 帖子 url_struct / 匿名访问）互相印证，确认是**真进了超话的真公开帖**，
不是接口假成功。

---

## 六、配图只从官方微博来

这是 `image_source.py` 的全部职责。**发帖用的图必须来源可追溯**，不然容易混进别人的图或二改图。

### 怎么抓

```bash
python main.py --fetch-images --pages 3 --limit 30
```

流程：`screen_name=鞠婧祎` 反查 uid → 翻她的微博（`/ajax/statuses/mymblog`）→
取 `pic_infos[pid].largest.url`（约 2048px 原图）→ 下载到 `images/<pid>.jpg` →
把来源信息登记进 `images/_official_manifest.json`。

实测账号：**鞠婧祎 uid `3669102477`**（红V「歌手、演员」，3476 万粉丝），
图片 pid 前缀 `0040jbad`。

### 三重归属校验

| 校验 | 怎么判 | 拦住什么 |
|---|---|---|
| 只取她自己发的帖 | `retweeted_status` 存在即跳过 | 转发别人微博里的图 |
| 图片 pid 前缀 = 头像 pid 前缀 | `pid[:8] == 0040jbad` | 混进来的非本人上传图 |
| 尺寸 + 字节头 | 短边 ≥ `IMAGE_MIN_SIDE`、文件头是 JPEG/PNG/GIF/WebP | 小图、错误页、非图片 |

微博图床 pid 前 8 位是**上传者标识**——这是最硬的溯源证据，比看水印可靠。

### 发帖时怎么用

`IMAGE_REQUIRE_OFFICIAL=true`（默认）时，`poster.py` 只认 manifest 里登记过、
且文件确实存在的图。**手工丢进 `images/` 的图不会被发出去**——这是刻意设计。

图库为空且 `IMAGE_AUTO_FETCH=true` 时，发帖前会自动抓一轮，避免「配图概率 100% 却永远发不出图」。

### 上传前压缩

原图 2~5MB，转 base64 后更大，传得慢还容易超时。`prepare_for_upload()` 会等比缩到
`IMAGE_MAX_UPLOAD_WIDTH`（默认 1600）并重编码，缓存在 `images/_upload/`。
实测：**5.31MB → 0.97MB**，肉眼无损。原图保持不动，溯源用。

### 传图接口的坑（2026-11-22 实测）

传图走 `picupload.weibo.com/interface/pic_upload.php`，但**老的 base64 写法已经失效**：

| 写法 | 结果 |
|---|---|
| `data=base64` + 表单字段 `b64_data`（网上教程常见的写法） | `{"code":"A20001","pics":{"pic_1":{"ret":-4}}}` —— 失败 |
| `data=1` + **原始二进制放 body**，去掉 `X-Requested-With` | `{"code":"A00006",...}` → 拿到 pid —— 成功 |

成功码是 `A00006`（不是 `ok=1` 那套）。`upload_image()` 现在主用二进制、失败回落 base64。
另外微博会把图再压到宽 1080，所以上传前不必盲目传原图。

---

## 七、日志与状态

| 文件 | 内容 |
|---|---|
| `logs/weibo_YYYYMMDD.log` | 全量日志：每条成功/失败、错误原因、等待进度、接口原始响应（`-v`） |
| `state.json` | 当天已发/尝试/失败计数、上次成功时间，跨日期归零 |
| `images/_official_manifest.json` | 每张配图的 pid / 原微博链接 / 发布时间 / 尺寸 / 字节数 |
| `logs/fail_*.png` | 浏览器方案失败时的现场截图 |

---

## 八、目录结构

```
weibo-supertopic-bot/
├── config.py              # 配置（读 .env），含容器 ID 解析与校验
├── .env.example           # 配置模板
├── logger_setup.py        # 日志（控制台 + 文件轮转，支持外部挂 handler）
├── state.py               # 每日计数持久化
├── weibo_client.py        # HTTP 层：Cookie 校验 / 超话信息 / 传图 / 接口发帖
├── image_source.py        # 官方微博配图抓取 + 归属校验 + 上传前压缩
├── poster.py              # 业务层：选文案选图 → 延迟 → 发布 → 记账；引擎自动切换
├── playwright_poster.py   # 浏览器引擎：真实 UI 点按，处理指纹与滑块
├── main.py                # 命令行入口
├── webui.py               # 本地 Web 控制台（Flask）
├── templates/index.html   # 界面骨架
├── static/style.css       # 样式
├── static/app.js          # 前端逻辑（轮询日志、图库、任务控制）
├── texts.txt              # 文案库，一行一条
├── images/                # 配图（由 image_source.py 抓取，带 manifest 溯源）
│   ├── _official_manifest.json
│   ├── _thumbs/           # 界面缩略图缓存
│   └── _upload/           # 上传前压缩缓存
└── logs/
```

---

## 九、故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `Cookie 缺少 SUB 字段` | 没复制全 | 重新复制整行 Cookie |
| `未登录（ok=-100）` | Cookie 过期 / 异地登录 | 更新 `.env` |
| `拿不到超话信息` | ID 错了或超话不存在 | 用浏览器打开超话，贴完整 URL |
| 打印出的超话名不对 | ID 拿错（同名角色超话很多） | 换正确的 URL |
| `接口要求人机验证` | 触发了易盾 | 用 `HEADLESS=false` 跑，手动过一次滑块 |
| `账号还没关注这个超话` | 未加入 | 先在微博里关注该超话 |
| 浏览器点不到「发帖」 | 前端改版 | 改 `playwright_poster.py` 里的选择器列表 |
| `验证码`/`操作频繁` | 风控 | 停一天；`DELAY_MIN` 调到 90+，`DAILY_LIMIT` 降到 1~2 |
| 图库一直 0 张 | 她最近没发带图的微博 / 翻页太少 | 加大 `--pages`；或看日志里「跳过」计数 |
| 日志里出现「前缀不符」 | 有图片不是她本人上传的 | 正常，属于被拦下的可疑图 |
| 界面按钮点了没反应 | 别的任务在跑（单任务互斥） | 等它结束，或点「停止」 |

### 接口变了怎么办

`weibo_client.py` 顶部集中了所有 URL：`UPDATE_API`（新版）、`LEGACY_PROXY`（老版）、
`PAGE_DETAIL`；`image_source.py` 顶部是 `PROFILE_API` / `MYMBLOG_API`。改版时按这个顺序处理：

1. `python main.py --count 1 -v` 看日志里的原始响应；
2. 浏览器 F12 → Network → 手动发一条帖 → 找到那条 POST，抄 URL 和 Form Data；
3. 对照替换 `_post_modern()` 里的字段；
4. 实在不行就 `ENGINE=playwright`，UI 层不受接口变更影响。
