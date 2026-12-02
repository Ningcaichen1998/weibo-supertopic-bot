/* 微博超话发帖控制台 —— 前端逻辑 */
(function () {
  "use strict";

  var state = {
    since: 0,
    images: [],
    status: null,
    autoscroll: true,
    wasRunning: false,
    viewingFile: "",
    followList: [],
    followSelected: {},
    targets: [],
    levelOf: {}
  };

  var $ = function (id) { return document.getElementById(id); };

  /* ---------------- 界面偏好：记住上一次设置（localStorage） ---------------- */
  var PREFS_KEY = "wb_prefs_v1";
  var PREFS_FIELDS = [
    "in-count", "in-dmin", "in-dmax", "in-engine",
    "in-dry", "in-nodelay",
    "in-gen-count", "in-fetch-count", "in-fetch-cat",
    "in-pages", "in-limit"
  ];
  var prefs = {};
  try { prefs = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}"); } catch (e) { prefs = {}; }

  function applyPrefsToForm() {
    PREFS_FIELDS.forEach(function (id) {
      var el = $(id);
      if (!el || prefs[id] == null) return;
      if (el.type === "checkbox") el.checked = !!prefs[id];
      else el.value = prefs[id];
    });
  }

  function persistPrefs() {
    PREFS_FIELDS.forEach(function (id) {
      var el = $(id);
      if (!el) return;
      prefs[id] = el.type === "checkbox" ? el.checked : el.value;
    });
    try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch (e) { /* 忽略 */ }
  }

  /* ---------------- 小工具 ---------------- */
  function toast(msg, kind) {
    var box = $("toasts");
    var el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(function () {
      el.style.transition = "opacity .3s, transform .3s";
      el.style.opacity = "0";
      el.style.transform = "translateY(6px)";
      setTimeout(function () { el.remove(); }, 320);
    }, kind === "err" ? 6000 : 3200);
  }

  function api(path, opts) {
    return fetch(path, opts || {}).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) {
          throw new Error(data.error || ("HTTP " + r.status));
        }
        return data;
      });
    });
  }

  function postJSON(path, body) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    });
  }

  function setBusy(busy, title) {
    $("btn-post").disabled = busy;
    $("btn-fetch").disabled = busy;
    $("btn-save-ua").disabled = busy;
    $("btn-checkin").disabled = busy;
    $("btn-fire").disabled = busy;
    $("btn-stop").disabled = !busy;
    var pill = $("pill-job");
    if (busy) {
      pill.className = "pill warn";
      pill.innerHTML = '<span class="dot"></span>' + (title || "任务运行中…");
      $("log-live").classList.add("on");
      $("log-title").textContent = (title || "运行日志");
    } else {
      pill.className = "pill mute";
      pill.innerHTML = '<span class="dot"></span>空闲';
      $("log-live").classList.remove("on");
      $("log-title").textContent = "运行日志";
    }
  }

  /* ---------------- 状态 ---------------- */
  function renderStatus(d) {
    state.status = d;

    var c = d.cookie || {};
    var pill = $("pill-cookie");
    if (c.ok) {
      pill.className = "pill ok";
      pill.innerHTML = '<span class="dot"></span>已登录';
      $("st-user").textContent = c.user || "（当前账号）";
      $("st-user-sub").textContent = c.message || "";
      $("acct-name").textContent = c.user || "（当前账号）";
      $("acct-note").textContent = "";
    } else {
      pill.className = "pill err";
      pill.innerHTML = '<span class="dot"></span>Cookie 失效';
      $("st-user").textContent = "未登录";
      $("st-user-sub").textContent = c.message || "请更新 Cookie";
      $("acct-name").textContent = "未登录";
      $("acct-note").textContent = "点击下方「退出登录」旁可重新登录";
    }

    var t = d.topic || {};
    var tPill = $("pill-topic");
    if (t.name) {
      tPill.className = "pill ok";
      tPill.innerHTML = '<span class="dot"></span>' + t.name + "超话";
      $("brand-sub").textContent = t.name + "超话";
    } else {
      tPill.className = "pill warn";
      tPill.innerHTML = '<span class="dot"></span>超话未确认';
    }
    $("st-topic").textContent = t.name ? (t.name + "超话") : "—";
    $("st-topic-sub").textContent = t.id ? ("ID " + t.id) : "未配置超话 ID";
    $("topic-note").textContent = t.id ? "" : "未配置";
    var sel = $("sel-topic");
    if (t.id && sel.options.length && document.activeElement !== sel) {
      sel.value = t.id;
    }

    var s = d.state || {};
    var limit = s.limit || 1;
    var posted = s.posted || 0;
    $("st-posted").textContent = posted + " / " + limit;
    $("st-meter").style.width = Math.min(100, (posted / limit) * 100) + "%";
    $("st-posted-sub").textContent = "上次成功：" + (s.last_post_at || "无");
    $("quota-note").textContent = "今日 " + posted + "/" + limit;
    if (!document.activeElement || document.activeElement.id !== "in-daily") {
      $("in-daily").value = limit;
    }

    var im = d.images || {};
    $("st-images").textContent = (im.verified || 0) + " 张";
    var off = d.official || {};
    $("st-images-sub").textContent = off.screen_name
      ? ("来源：" + off.screen_name + " 官方微博" + (off.uid ? "（uid " + off.uid + "）" : ""))
      : "来源：鞠婧祎官方微博";
    $("off-now").textContent = "当前：" + (off.screen_name || off.uid || "—");

    var cfg = d.config || {};
    if (!document.activeElement || document.activeElement.tagName !== "INPUT") {
      $("in-dmin").value = prefs["in-dmin"] != null ? prefs["in-dmin"] : cfg.delay_min;
      $("in-dmax").value = prefs["in-dmax"] != null ? prefs["in-dmax"] : cfg.delay_max;
      $("in-engine").value = prefs["in-engine"] != null ? prefs["in-engine"] : (cfg.engine || "auto");
    }
    $("engine-hint").textContent = cfg.engine || "auto";
    renderUA(cfg);
    $("gallery-hint").textContent = cfg.require_official
      ? "只从官方微博抓取 · 概率 " + Math.round((cfg.image_probability || 0) * 100) + "%"
      : "任意图片";

    if (d.job && d.job.running) {
      setBusy(true, d.job.title);
    } else if (state.wasRunning) {
      setBusy(false);
    }

    if (d.problems && d.problems.length) {
      $("st-user-sub").textContent = d.problems[0];
    }
  }

  function loadStatus() {
    return api("/api/status").then(renderStatus).catch(function (e) {
      console.warn("状态获取失败", e);
    });
  }

  function refreshStatus() { return loadStatus(); }

  /* ---------------- 图库 ---------------- */
  function renderImages(d) {
    state.images = d.items || [];
    var grid = $("gallery");
    if (!state.images.length) {
      grid.innerHTML =
        '<div class="empty" style="grid-column:1/-1">' +
        "<b>图库还是空的</b>" +
        "点右上角「抓取配图」，脚本会翻她的微博、把图存下来<br>" +
        "每张图都会记录原微博链接，可溯源</div>";
      return;
    }
    var html = state.images.map(function (it) {
      var cap = (it.caption || "").replace(/</g, "&lt;");
      var date = (it.created_at || "").slice(4, 16);
      return (
        '<div class="tile" title="' + cap + '">' +
        '<img loading="lazy" src="/api/thumb/' + it.pid + '" alt="">' +
        '<span class="badge">官方</span>' +
        '<button class="del" data-pid="' + it.pid + '" title="从图库移除">×</button>' +
        '<div class="meta">' +
        '<div class="cap">' + (cap || "（无配文）") + "</div>" +
        '<div class="src">' + date + " · " + it.w + "×" + it.h + " · " + it.kb + "KB</div>" +
        "</div></div>"
      );
    });
    grid.innerHTML = html.join("");

    Array.prototype.forEach.call(grid.querySelectorAll(".del"), function (btn) {
      btn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        var pid = btn.getAttribute("data-pid");
        if (!confirm("从图库移除这张图？原文件会删掉。")) return;
        api("/api/images/" + pid, { method: "DELETE" }).then(function () {
          toast("已移除");
          loadImages();
          loadStatus();
        }).catch(function (e) { toast("移除失败：" + e.message, "err"); });
      });
    });
  }

  function loadImages() {
    return api("/api/images").then(renderImages).catch(function (e) {
      console.warn("图库获取失败", e);
    });
  }

  /* ---------------- 文案 ---------------- */
  function loadTexts() {
    return api("/api/texts").then(function (d) {
      $("ta-texts").value = (d.lines || []).join("\n");
      $("text-count").textContent = (d.lines || []).length + " 条";
    }).catch(function (e) { console.warn(e); });
  }

  function saveTexts() {
    var lines = $("ta-texts").value.split("\n").map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
    if (!lines.length) { toast("至少保留一条文案", "err"); return; }
    postJSON("/api/texts", { lines: lines }).then(function (d) {
      $("text-count").textContent = d.total + " 条";
      toast("文案已保存（" + d.total + " 条）", "ok");
    }).catch(function (e) { toast("保存失败：" + e.message, "err"); });
  }

  function generateTexts() {
    var count = parseInt($("in-gen-count").value, 10) || 3;
    var btn = $("btn-gen-texts");
    btn.disabled = true;
    btn.textContent = "生成中…";
    postJSON("/api/texts/generate", { count: count }).then(function (d) {
      loadTexts();
      if (d.added_count > 0) {
        toast("已新增 " + d.added_count + " 条文案" + (d.skipped ? "（跳过重复 " + d.skipped + " 条）" : ""), "ok");
      } else {
        toast("生成的全部与现有重复，未新增", "err");
      }
    }).catch(function (e) {
      toast("生成失败：" + e.message, "err");
    }).finally(function () {
      btn.disabled = false;
      btn.textContent = "生成并添加";
    });
  }

  function fetchTexts() {
    var count = parseInt($("in-fetch-count").value, 10) || 3;
    var category = $("in-fetch-cat").value;
    var btn = $("btn-fetch-texts");
    btn.disabled = true;
    btn.textContent = "拉取中…";
    postJSON("/api/texts/fetch", { count: count, category: category }).then(function (d) {
      loadTexts();
      if (d.added_count > 0) {
        toast("网上拉取成功，新增 " + d.added_count + " 条" + (d.skipped ? "（跳过重复 " + d.skipped + " 条）" : ""), "ok");
      } else {
        toast("拉到的全部与现有重复，未新增", "err");
      }
    }).catch(function (e) {
      toast("拉取失败：" + e.message, "err");
    }).finally(function () {
      btn.disabled = false;
      btn.textContent = "网上拉取";
    });
  }

  /* ---------------- 日志 ---------------- */
  function classify(level, msg) {
    if (level === "ERROR" || level === "CRIT" || msg.indexOf("❌") >= 0) return "err";
    if (level === "WARN") return "warn";
    if (level === "DEBUG") return "debug";
    if (msg.indexOf("✅") >= 0) return "ok";
    return "info";
  }

  function pushLogs(lines) {
    if (!lines || !lines.length) return;
    var body = $("log-body");
    var frag = document.createDocumentFragment();
    lines.forEach(function (l) {
      var div = document.createElement("div");
      div.className = "ln " + classify(l.level, l.msg);
      var t = document.createElement("span");
      t.className = "t";
      t.textContent = l.t;
      var m = document.createElement("span");
      m.className = "m";
      m.textContent = l.msg;
      div.appendChild(t);
      div.appendChild(m);
      frag.appendChild(div);
      state.since = Math.max(state.since, l.seq);
    });
    body.appendChild(frag);
    while (body.childNodes.length > 1200) body.removeChild(body.firstChild);
    if (state.autoscroll) body.scrollTop = body.scrollHeight;
  }

  function pollLogs() {
    api("/api/logs?since=" + state.since).then(function (d) {
      if (!state.viewingFile) {
        pushLogs(d.lines);
      }
      var running = d.job && d.job.running;
      if (running && !state.wasRunning) {
        setBusy(true, d.job.title);
      }
      if (!running && state.wasRunning) {
        state.wasRunning = false;
        setBusy(false);
        var code = d.job.exit_code;
        if (code === 0) toast("任务完成", "ok");
        else if (code === 2) toast("Cookie 失效，任务中止", "err");
        else if (code === 3) toast("今日额度已用完", "err");
        else if (code !== null && code !== undefined) toast("任务结束，退出码 " + code, "err");
        loadStatus();
        loadImages();
      }
      if (running) state.wasRunning = true;
    }).catch(function () { /* 忽略瞬时失败 */ });
  }

  /* ---------------- 历史日志（持久化存储查看） ---------------- */
  function renderLogFileLines(lines, title) {
    var body = $("log-body");
    body.innerHTML = "";
    var frag = document.createDocumentFragment();
    (lines || []).forEach(function (raw) {
      var div = document.createElement("div");
      // 文件行格式：2026-11-29 17:57:53 | INFO    | weibo.poster | msg
      var m = raw.match(/^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (\w+)\s*\| (\S+)\s*\| (.*)$/);
      if (m) {
        var time = m[1].slice(11);
        var level = m[2];
        var msg = m[4];
        div.className = "ln " + classify(level, msg);
        var t = document.createElement("span");
        t.className = "t";
        t.textContent = time;
        var mm = document.createElement("span");
        mm.className = "m";
        mm.textContent = msg;
        div.appendChild(t);
        div.appendChild(mm);
      } else {
        div.className = "ln info";
        var mm2 = document.createElement("span");
        mm2.className = "m";
        mm2.textContent = raw;
        div.appendChild(mm2);
      }
      frag.appendChild(div);
    });
    body.appendChild(frag);
    body.scrollTop = body.scrollHeight;
    $("log-title").textContent = title || "历史日志";
  }

  function loadLogFiles() {
    api("/api/logs/files").then(function (d) {
      var sel = $("sel-log-file");
      var cur = state.viewingFile;
      sel.innerHTML = '<option value="">实时日志</option>';
      (d.files || []).forEach(function (f) {
        var o = document.createElement("option");
        o.value = f.name;
        o.textContent = f.name + "（" + f.kb + "KB）";
        sel.appendChild(o);
      });
      if (cur && Array.prototype.some.call(sel.options, function (o) { return o.value === cur; })) {
        sel.value = cur;
      }
    }).catch(function () { /* 忽略 */ });
  }

  function viewLogFile(name) {
    if (!name) {
      state.viewingFile = "";
      $("log-title").textContent = "运行日志";
      $("log-body").innerHTML = "";
      state.since = 0;
      return;
    }
    state.viewingFile = name;
    api("/api/logs/file?name=" + encodeURIComponent(name)).then(function (d) {
      renderLogFileLines(d.lines, name + "（共 " + d.total + " 行，显示尾部 " + d.showing + " 行）");
    }).catch(function (e) {
      toast("读取历史日志失败：" + e.message, "err");
    });
  }

  /* ---------------- 完全日志（调试） ---------------- */
  var fullLogEnabled = false;

  function renderFullLogBtn() {
    var btn = $("btn-full-log");
    btn.textContent = "完全日志：" + (fullLogEnabled ? "开" : "关");
    btn.style.color = fullLogEnabled ? "#38d996" : "";
    btn.style.borderColor = fullLogEnabled ? "#2c5d49" : "";
  }

  function recordAction(action, detail) {
    if (!fullLogEnabled) return;
    postJSON("/api/debug/action", { action: action, detail: detail }).catch(function () {});
  }

  function toggleFullLog() {
    var target = !fullLogEnabled;
    postJSON("/api/debug/full_log", { enabled: target }).then(function (d) {
      fullLogEnabled = !!d.enabled;
      renderFullLogBtn();
      toast("完全日志已" + (fullLogEnabled ? "开启" : "关闭"), fullLogEnabled ? "ok" : "");
    }).catch(function (e) {
      toast(e.message, "err");
    });
  }

  function loadFullLogState() {
    api("/api/debug/full_log").then(function (d) {
      fullLogEnabled = !!d.enabled;
      renderFullLogBtn();
    }).catch(function () { /* 忽略 */ });
  }

  // 用户操作监听：点击 / 输入（change）都上报
  document.addEventListener("click", function (e) {
    if (!fullLogEnabled) return;
    var el = e.target;
    if (!el || !el.tagName) return;
    var id = el.id || "";
    var text = (el.textContent || "").trim().slice(0, 40).replace(/\s+/g, " ");
    recordAction("click", el.tagName + (id ? "#" + id : "") + " " + text);
  });
  document.addEventListener("change", function (e) {
    if (!fullLogEnabled) return;
    var el = e.target;
    if (!el || !el.tagName) return;
    var id = el.id || "";
    var val = "";
    if (el.type === "checkbox") val = el.checked ? "勾选" : "取消";
    else if (el.tagName === "SELECT") val = el.value || "";
    else val = String(el.value || "").slice(0, 40);
    recordAction("change", el.tagName + "#" + id + " = " + val);
  });

  /* ---------------- User-Agent ---------------- */
  function renderUA(cfg) {
    var sel = $("in-ua");
    if (!sel.dataset.ready && cfg.ua_presets) {
      cfg.ua_presets.forEach(function (p) {
        var o = document.createElement("option");
        o.value = p.key;
        o.textContent = p.label + (p.mobile ? "  ⚠ 移动端" : "");
        sel.appendChild(o);
      });
      var c = document.createElement("option");
      c.value = "custom";
      c.textContent = "custom — 自定义";
      sel.appendChild(c);
      sel.dataset.ready = "1";
    }
    if (document.activeElement !== sel) {
      sel.value = cfg.ua_preset || "pc_chrome";
    }
    var isCustom = sel.value === "custom";
    $("in-ua-custom").hidden = !isCustom;
    if (isCustom && document.activeElement !== $("in-ua-custom")) {
      $("in-ua-custom").value = cfg.ua_preset === "custom"
        ? (cfg.ua_custom || "")
        : (cfg.ua_current || "");
    }
    $("ua-note").textContent = cfg.ua_label
      + (cfg.ua_mobile ? " · 会导致接口失效" : "");
    $("ua-now").textContent = cfg.ua_current || "";
    $("ua-now").classList.toggle("warn", !!cfg.ua_mobile);
  }

  function saveUA() {
    var preset = $("in-ua").value;
    var custom = $("in-ua-custom").value.trim();
    if (preset === "custom" && !custom) {
      toast("选了自定义就必须填 UA", "err");
      return;
    }
    $("btn-save-ua").disabled = true;
    postJSON("/api/settings", { ua_preset: preset, ua_custom: custom })
      .then(function (d) {
        $("btn-save-ua").disabled = false;
        toast(d.message, "ok");
        refreshStatus();
      }).catch(function (e) {
        $("btn-save-ua").disabled = false;
        toast(e.message, "err");
      });
  }

  function saveDailyLimit() {
    var v = parseInt($("in-daily").value, 10);
    if (!(v >= 1)) {
      toast("每日上限至少为 1", "err");
      return;
    }
    $("btn-save-daily").disabled = true;
    postJSON("/api/settings", { daily_limit: v }).then(function (d) {
      $("btn-save-daily").disabled = false;
      $("in-daily").value = d.daily_limit;
      toast(d.message, "ok");
      refreshStatus();
    }).catch(function (e) {
      $("btn-save-daily").disabled = false;
      toast(e.message, "err");
    });
  }

  /* ---------------- 账号 / 超话 / 图源 ---------------- */
  function loadTopics() {
    var btn = $("btn-load-topics");
    btn.disabled = true;
    btn.textContent = "拉取中…";
    api("/api/topics").then(function (d) {
      var sel = $("sel-topic");
      sel.innerHTML = "";
      (d.items || []).forEach(function (it) {
        var o = document.createElement("option");
        o.value = it.id;
        o.textContent = it.name + (it.desc ? " · " + it.desc : "");
        sel.appendChild(o);
      });
      if (!(d.items || []).length) {
        var e = document.createElement("option");
        e.value = "";
        e.textContent = "— 未拉到，可手动粘贴链接 —";
        sel.appendChild(e);
        toast("没拉到超话列表，请确认已关注/访问过超话", "err");
      } else {
        sel.value = d.current_id || d.items[0].id;
        toast("已拉取 " + d.items.length + " 个超话");
      }
    }).catch(function (e) {
      toast("拉取失败：" + e.message, "err");
    }).finally(function () {
      btn.disabled = false;
      btn.textContent = "拉取我的超话";
    });
  }

  function applyTopic() {
    var id = $("sel-topic").value;
    var url = $("in-topic-url").value.trim();
    var body = {};
    if (id) body.id = id;
    if (url) body.url = url;
    if (!id && !url) {
      toast("先选择超话或粘贴主页链接", "err");
      return;
    }
    var btn = $("btn-apply-topic");
    btn.disabled = true;
    postJSON("/api/topics/select", body).then(function (d) {
      toast("目标超话：" + d.topic.name + "超话", "ok");
      $("in-topic-url").value = "";
      refreshStatus();
    }).catch(function (e) {
      toast("切换失败：" + e.message, "err");
    }).finally(function () { btn.disabled = false; });
  }

  function logoutAccount() {
    if (!confirm("退出登录会清空 .env 里的 Cookie。确定退出？")) return;
    postJSON("/api/account/logout", {}).then(function () {
      toast("已退出登录", "ok");
      $("cookie-field").hidden = false;
      $("ta-cookie").value = "";
      refreshStatus();
    }).catch(function (e) { toast(e.message, "err"); });
  }

  function saveCookie() {
    var cookie = $("ta-cookie").value.trim();
    if (!cookie) { toast("先粘贴 Cookie", "err"); return; }
    var btn = $("btn-save-cookie");
    btn.disabled = true;
    btn.textContent = "校验中…";
    postJSON("/api/account/cookie", { cookie: cookie }).then(function (d) {
      toast("登录成功：" + (d.user || ""), "ok");
      $("ta-cookie").value = "";
      $("cookie-field").hidden = true;
      refreshStatus();
    }).catch(function (e) {
      toast("登录失败：" + e.message, "err");
    }).finally(function () {
      btn.disabled = false;
      btn.textContent = "保存并校验";
    });
  }

  function saveSource() {
    var name = $("in-off-name").value.trim();
    var uid = $("in-off-uid").value.trim();
    if (!name && !uid) { toast("昵称或 uid 至少填一个", "err"); return; }
    if (name && !confirm("图源改为「" + name + "」会清空现有图库（旧来源的图不能复用）。继续？")) {
      return;
    }
    var btn = $("btn-save-off");
    btn.disabled = true;
    postJSON("/api/settings", { official_screen_name: name, official_uid: uid })
      .then(function (d) {
        toast(d.message, "ok");
        $("in-off-name").value = "";
        $("in-off-uid").value = "";
        refreshStatus();
        loadImages();
      }).catch(function (e) {
        toast(e.message, "err");
      }).finally(function () { btn.disabled = false; });
  }

  /* ---------------- 超话签到 ---------------- */
  function renderCheckin(d) {
    var list = $("checkin-list");
    var total = d.total || 0;
    var done = d.done || 0;
    var success = d.success || 0;
    var already = d.already || 0;

    $("btn-checkin-stop").disabled = !d.running;
    $("btn-checkin").disabled = d.running || $("btn-post").disabled;

    if (d.running) {
      $("checkin-hint").textContent = "签到中 " + done + "/" + total;
    } else if (d.finished) {
      $("checkin-hint").textContent = "新签 " + success + " · 已签 " + already + " / " + (done || total);
    } else {
      $("checkin-hint").textContent = total ? ("共 " + total + " 个") : "—";
    }

    var items = d.items || [];
    if (!items.length && !d.running && !d.error) {
      list.innerHTML = '<div class="empty">还没有签到记录<br>点「开始签到」自动拉取关注的全部超话并逐个签到</div>';
      return;
    }
    if (d.error && !items.length) {
      list.innerHTML = '<div class="empty"><b>签到中断</b>' + d.error + "</div>";
      return;
    }

    var html = "";
    items.forEach(function (it) {
      var flag, flagCls, msgCls;
      if (it.success) { flag = "✓"; flagCls = "ok"; msgCls = ""; }
      else if (it.already) { flag = "✓"; flagCls = "dup"; msgCls = ""; }
      else { flag = "✕"; flagCls = "bad"; msgCls = "bad"; }
      html +=
        '<div class="ck-item">' +
        '<span class="ck-flag ' + flagCls + '">' + flag + "</span>" +
        '<div class="ck-info">' +
        '<div class="ck-name">' + it.name + "</div>" +
        '<div class="ck-msg ' + msgCls + '">' + (it.message || "") + "</div>" +
        "</div></div>";
    });
    if (d.error) {
      html += '<div class="ck-err">' + d.error + "</div>";
    }
    list.innerHTML = html;
    list.scrollTop = list.scrollHeight;
  }

  function pollCheckin() {
    api("/api/checkin/result").then(renderCheckin).catch(function () { /* 忽略 */ });
  }

  function startCheckin() {
    $("btn-checkin").disabled = true;
    postJSON("/api/checkin", {}).then(function () {
      state.wasRunning = true;
      setBusy(true, "超话签到");
      toast("开始签到…", "ok");
    }).catch(function (e) {
      $("btn-checkin").disabled = false;
      toast(e.message, "err");
    });
  }

  /* ---------------- 私信续火 ---------------- */
  function updateFollowCount() {
    var total = state.followList.length;
    var sel = Object.keys(state.followSelected).length;
    $("follow-count").textContent = total ? ("已拉取 " + total + " 个") : "未拉取";
    $("follow-sel").textContent = sel ? ("已勾选 " + sel + " 个") : "勾选后点下方添加";
  }

  function renderFollowList() {
    var box = $("follow-list");
    var kw = ($("in-follow-search").value || "").trim().toLowerCase();
    var list = state.followList.filter(function (c) {
      if (!kw) return true;
      return (c.name || "").toLowerCase().indexOf(kw) >= 0 ||
             (c.uid || "").indexOf(kw) >= 0;
    });
    if (!list.length) {
      box.innerHTML = '<div class="empty">' +
        (state.followList.length ? "没有匹配的关注" : "点「拉取关注」加载关注列表") + "</div>";
      updateFollowCount();
      return;
    }
    var html = "";
    list.forEach(function (c) {
      var checked = state.followSelected[c.uid] ? "checked" : "";
      html +=
        '<label class="fire-item">' +
        '<input type="checkbox" data-uid="' + c.uid + '" ' + checked + '>' +
        '<span class="nm">' + c.name + "</span>" +
        '<span class="lt">' + c.uid + "</span>" +
        "</label>";
    });
    box.innerHTML = html;
    updateFollowCount();
  }

  function updateFireSource() {
    var source = $("in-fire-source").value;
    var isContacts = source === "contacts";
    $("in-follow-max").disabled = isContacts;
    $("in-follow-max").placeholder = isContacts ? "联系人固定 20 个" : "最多(仅关注)";
  }

  function loadFollows() {
    var source = $("in-fire-source").value;
    var max = parseInt($("in-follow-max").value, 10) || 200;
    var btn = $("btn-load-follows");
    var label = source === "contacts" ? "私信联系人" : "关注";
    btn.disabled = true;
    btn.textContent = "拉取中…";
    var url = source === "contacts" ? "/api/dm/contacts" : ("/api/followings?max=" + max);
    api(url).then(function (d) {
      var items;
      if (source === "contacts") {
        items = (d.contacts || []).map(function (c) { return { uid: c.uid, name: c.name }; });
      } else {
        items = d.items || [];
      }
      state.followList = items;
      state.followSelected = {};
      renderFollowList();
      var excluded = d.excluded || 0;
      toast("已拉取 " + items.length + " 个" + label +
            (excluded ? "（已排除 " + excluded + " 个续火目标）" : ""));
    }).catch(function (e) {
      toast("拉取失败：" + e.message, "err");
    }).finally(function () {
      btn.disabled = false;
      btn.textContent = "拉取";
    });
  }

  function addSelectedToTargets() {
    var items = state.followList.filter(function (c) {
      return state.followSelected[c.uid];
    });
    if (!items.length) { toast("先勾选要添加的关注", "err"); return; }
    postJSON("/api/dm/targets", { items: items }).then(function (d) {
      state.targets = d.targets || [];
      renderTargets();
      state.followSelected = {};
      renderFollowList();
      toast("已添加 " + (d.added || []).length + " 个续火目标", "ok");
    }).catch(function (e) { toast(e.message, "err"); });
  }

  function clearFollowSelection() {
    state.followSelected = {};
    renderFollowList();
  }

  function addUidTarget() {
    var uid = $("in-fire-uid").value.trim();
    if (!uid) { toast("先填 uid", "err"); return; }
    if (!/^\d+$/.test(uid)) { toast("uid 必须是数字", "err"); return; }
    postJSON("/api/dm/targets", { uid: uid, name: "" }).then(function (d) {
      state.targets = d.targets || [];
      renderTargets();
      $("in-fire-uid").value = "";
      toast("已添加 uid " + uid, "ok");
    }).catch(function (e) { toast(e.message, "err"); });
  }

  function renderTargets() {
    var box = $("target-list");
    $("target-count").textContent = state.targets.length + " 个";
    if (!state.targets.length) {
      box.innerHTML = '<div class="empty">还没有续火目标<br>从上方关注列表勾选添加，或手动填 uid</div>';
      return;
    }
    var html = "";
    state.targets.forEach(function (t) {
      html +=
        '<div class="fire-item">' +
        '<span class="nm">' + (t.name || ("uid " + t.uid)) + "</span>" +
        '<span class="lt">' + t.uid + "</span>" +
        '<button class="fire-del" data-uid="' + t.uid + '" title="移除">×</button>' +
        "</div>";
    });
    box.innerHTML = html;
  }

  function removeTarget(uid) {
    api("/api/dm/targets/" + uid, { method: "DELETE" }).then(function (d) {
      state.targets = d.targets || [];
      renderTargets();
      toast("已移除", "ok");
    }).catch(function (e) { toast(e.message, "err"); });
  }

  function loadTargets() {
    api("/api/dm/targets").then(function (d) {
      state.targets = d.targets || [];
      renderTargets();
      var texts = d.fire_text || [];
      if (texts.length && !$("ta-fire-text").value.trim()) {
        $("ta-fire-text").value = texts.join("\n");
      }
    }).catch(function () { /* 忽略 */ });
  }

  function fireDM() {
    var uids = state.targets.map(function (t) { return t.uid; });
    if (!uids.length) { toast("先添加续火目标", "err"); return; }
    var texts = $("ta-fire-text").value.split("\n").map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length > 0; });
    if (!texts.length) { toast("续火文案不能为空", "err"); return; }
    $("btn-fire").disabled = true;
    postJSON("/api/dm/fire", { uids: uids, texts: texts }).then(function () {
      state.wasRunning = true;
      setBusy(true, "私信续火（" + uids.length + " 人）");
      toast("开始续火…", "ok");
    }).catch(function (e) {
      $("btn-fire").disabled = false;
      toast(e.message, "err");
    });
  }

  function renderFireResult(d) {
    var box = $("fire-result");
    var total = d.total || 0;
    var done = d.done || 0;
    var success = d.success || 0;

    $("btn-fire-stop").disabled = !d.running;
    $("btn-fire").disabled = d.running || $("btn-post").disabled;

    if (d.running) {
      $("fire-hint").textContent = "续火中 " + done + "/" + total;
    } else if (d.finished) {
      $("fire-hint").textContent = "成功 " + success + "/" + (done || total);
    } else {
      $("fire-hint").textContent = "—";
    }

    var items = d.items || [];
    if (!items.length && !d.running && !d.error) {
      box.innerHTML = '<div class="empty">还没有续火记录</div>';
      return;
    }
    if (d.error && !items.length) {
      box.innerHTML = '<div class="empty"><b>续火中断</b>' + d.error + "</div>";
      return;
    }
    var html = "";
    items.forEach(function (it) {
      var ok = it.success;
      var name = state.targets.filter(function (t) { return t.uid === it.uid; })
        .map(function (t) { return t.name; })[0] || ("uid " + it.uid);
      html +=
        '<div class="ck-item">' +
        '<span class="ck-flag ' + (ok ? "ok" : "bad") + '">' + (ok ? "✓" : "✕") + "</span>" +
        '<div class="ck-info">' +
        '<div class="ck-name">' + name + "</div>" +
        '<div class="ck-msg ' + (ok ? "" : "bad") + '">' + (it.message || "") + "</div>" +
        "</div></div>";
    });
    if (d.error) html += '<div class="ck-err">' + d.error + "</div>";
    box.innerHTML = html;
  }

  function pollFire() {
    api("/api/dm/fire/result").then(renderFireResult).catch(function () { /* 忽略 */ });
  }

  /* ---------------- 动作 ---------------- */
  function startPost() {
    var body = {
      count: parseInt($("in-count").value, 10) || 1,
      delay_min: parseInt($("in-dmin").value, 10) || 0,
      delay_max: parseInt($("in-dmax").value, 10) || 0,
      engine: $("in-engine").value,
      dry_run: $("in-dry").checked,
      no_delay: $("in-nodelay").checked
    };
    $("btn-post").disabled = true;
    postJSON("/api/post", body).then(function (d) {
      state.wasRunning = true;
      setBusy(true, (d.dry_run ? "演练 " : "发帖 ") + d.count + " 条");
      toast(d.dry_run ? "演练开始" : "开始发帖（" + d.count + " 条）", "ok");
    }).catch(function (e) {
      $("btn-post").disabled = false;
      toast(e.message, "err");
    });
  }

  function stopJob() {
    api("/api/stop", { method: "POST" }).then(function () {
      toast("已请求停止，当前步骤收尾后结束");
    }).catch(function (e) { toast(e.message, "err"); });
  }

  function shutdownApp() {
    if (!confirm("确定要执行「进程自杀」吗？\n服务会立即停止，需要重新双击「启动-微博超话控制台.bat」才能再打开。")) {
      return;
    }
    postJSON("/api/shutdown", {}).then(function () {
      toast("进程退出中…", "ok");
    }).catch(function (e) {
      toast("退出失败：" + e.message, "err");
    });
  }

  function fetchImages() {
    var body = {
      pages: parseInt($("in-pages").value, 10) || 3,
      limit: parseInt($("in-limit").value, 10) || 0
    };
    $("btn-fetch").disabled = true;
    postJSON("/api/fetch-images", body).then(function () {
      state.wasRunning = true;
      setBusy(true, "抓取配图（" + body.pages + " 页）");
      toast("开始抓取配图…", "ok");
    }).catch(function (e) {
      $("btn-fetch").disabled = false;
      toast(e.message, "err");
    });
  }

  /* ---------------- 绑定 ---------------- */
  $("btn-post").addEventListener("click", startPost);
  $("btn-save-daily").addEventListener("click", saveDailyLimit);
  $("btn-save-ua").addEventListener("click", saveUA);
  $("in-ua").addEventListener("change", function () {
    $("in-ua-custom").hidden = this.value !== "custom";
    if (this.value === "custom" && !$("in-ua-custom").value) {
      $("in-ua-custom").value = $("ua-now").textContent || "";
    }
  });
  $("btn-stop").addEventListener("click", stopJob);
  $("btn-shutdown").addEventListener("click", shutdownApp);
  $("btn-fetch").addEventListener("click", fetchImages);
  $("btn-refresh-images").addEventListener("click", function () {
    loadImages();
    loadStatus();
  });
  $("btn-save-texts").addEventListener("click", saveTexts);
  $("btn-gen-texts").addEventListener("click", generateTexts);
  $("btn-fetch-texts").addEventListener("click", fetchTexts);
  $("btn-load-topics").addEventListener("click", loadTopics);
  $("btn-apply-topic").addEventListener("click", applyTopic);
  $("sel-topic").addEventListener("change", applyTopic);
  $("btn-logout").addEventListener("click", logoutAccount);
  $("btn-cancel-cookie").addEventListener("click", function () {
    $("cookie-field").hidden = true;
  });
  $("btn-save-cookie").addEventListener("click", saveCookie);
  $("btn-save-off").addEventListener("click", saveSource);
  $("btn-checkin").addEventListener("click", startCheckin);
  $("btn-checkin-stop").addEventListener("click", stopJob);
  $("btn-refresh-checkin").addEventListener("click", pollCheckin);
  $("btn-load-follows").addEventListener("click", loadFollows);
  $("in-fire-source").addEventListener("change", function () {
    updateFireSource();
    state.followList = [];
    state.followSelected = {};
    renderFollowList();
  });
  $("btn-add-selected").addEventListener("click", addSelectedToTargets);
  $("btn-clear-follow").addEventListener("click", clearFollowSelection);
  $("btn-add-uid").addEventListener("click", addUidTarget);
  $("btn-fire").addEventListener("click", fireDM);
  $("btn-fire-stop").addEventListener("click", stopJob);
  $("in-follow-search").addEventListener("input", renderFollowList);
  $("follow-list").addEventListener("change", function (e) {
    if (e.target && e.target.type === "checkbox") {
      var uid = e.target.getAttribute("data-uid");
      if (e.target.checked) state.followSelected[uid] = true;
      else delete state.followSelected[uid];
      updateFollowCount();
    }
  });
  $("target-list").addEventListener("click", function (e) {
    var btn = e.target.closest ? e.target.closest(".fire-del") : null;
    if (btn) {
      e.stopPropagation();
      removeTarget(btn.getAttribute("data-uid"));
    }
  });
  $("btn-clear-log").addEventListener("click", function () {
    $("log-body").innerHTML = "";
  });
  $("btn-scroll-log").addEventListener("click", function () {
    state.autoscroll = !state.autoscroll;
    this.textContent = "自动滚动：" + (state.autoscroll ? "开" : "关");
  });
  $("sel-log-file").addEventListener("change", function () {
    viewLogFile(this.value);
    if (this.value) {
      toast("已切换到历史日志：" + this.value);
    } else {
      $("log-title").textContent = "运行日志";
    }
  });
  $("btn-full-log").addEventListener("click", toggleFullLog);

  /* 记住上一次设置：输入变化即保存到 localStorage */
  PREFS_FIELDS.forEach(function (id) {
    var el = $(id);
    if (!el) return;
    el.addEventListener("change", persistPrefs);
    if (el.tagName === "INPUT" && el.type !== "checkbox") {
      el.addEventListener("input", persistPrefs);
    }
  });

  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") startPost();
  });

  /* ---------------- 启动 ---------------- */
  applyPrefsToForm();
  loadStatus();
  loadImages();
  loadTexts();
  pollLogs();
  pollCheckin();
  loadLogFiles();
  loadTargets();
  pollFire();
  loadFullLogState();
  setInterval(pollLogs, 1000);
  setInterval(loadStatus, 8000);
  setInterval(pollCheckin, 1500);
  setInterval(loadLogFiles, 30000);
  setInterval(pollFire, 1500);
})();
