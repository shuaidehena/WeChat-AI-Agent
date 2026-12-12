import {
  $,
  e,
  icon,
  button,
  heading,
  number,
  ms,
  time,
  badge,
  avatar,
  options,
  empty,
  post,
  api,
  bind,
  toast,
  copy,
  list,
  confirm,
} from "../api.js";

const stages = [
  ["检测未读", "search", /detect|scan|unread|检测/],
  ["消息读取", "file", /ocr|parse|解析/i],
  ["并行上下文", "book", /context|memory|上下文/],
  ["模型生成", "bolt", /llm|generat|model|生成/],
  ["安全守卫", "shield", /guard|safety|守卫/],
  ["发送确认", "send", /send|confirm|发送/],
];
export default async function dashboard(root, ctx) {
  const result = await ctx.request("/api/inbox?status=all");
  let recent = (result.items || [])
    .slice()
    .sort((a, b) =>
      String(b.created_at || b.time || "").localeCompare(
        String(a.created_at || a.time || ""),
      ),
    )
    .slice(0, 5);
  const goal = ctx.state.agent.goal || {};
  root.innerHTML =
    heading(
      "YOUR PERSONAL AI WORKSPACE",
      "让每一次回复，都恰到好处。",
      "消息、记忆与行动，在这里有序发生。",
      `<div class="date-chip">${icon("clock", 14)}${e(new Date().toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "long" }))}</div>`,
    ) +
    `<section id="metrics" class="metrics" aria-label="运行概览"></section><div class="dashboard-grid"><div class="stack"><section class="card"><div class="card-header"><div><h2>${icon("activity", 17)} 实时回复流水线</h2><p class="card-subtitle">从一条未读，到一句合适的回应</p></div><span class="badge slate" id="listen-status">已停止</span></div><div id="pipeline" class="pipeline"></div><div class="pipeline-footer"><span id="pipeline-caption">等待下一条消息</span><span>端到端 · 本机执行</span></div></section><section class="card"><div class="card-header"><div><h2>最近回复与待办</h2><p class="card-subtitle">及时跟进需要你判断的对话</p></div>${button("全部收件箱", "inbox", "ghost tiny", "arrow")}</div><div class="spacer"></div><div id="recent"></div></section></div><div class="stack"><section class="card"><div class="card-header"><div><h2>启动前检查</h2><p class="card-subtitle">确认连接，让助手安心工作</p></div>${icon("shield", 19)}</div><div id="health-card" class="card-body"></div></section><section class="card"><div class="card-header"><div><h2>给对话一个小目标</h2><p class="card-subtitle">运行中也可随时调整</p></div>${icon("chat", 19)}</div><form id="goal-form" class="card-body"><label class="field"><span>目标联系人</span><select name="friend_id">${options(ctx.state.contacts, goal.friend_id, "不指定联系人 / 清除目标")}</select></label><label class="field"><span>这次想聊什么？</span><textarea name="goal" rows="3" placeholder="例如：自然地约一个周末见面的时间">${e(goal.text || "")}</textarea></label><div class="between"><label class="check-label"><input name="once" type="checkbox" ${goal.once !== false ? "checked" : ""}>仅下一条</label><button class="btn primary" type="submit">更新目标 ${icon("arrow", 14)}</button></div></form></section><div class="small muted row">${icon("info", 14)}预览只生成草稿；发送始终经过安全校验。</div></div></div>`;
  function paintMetrics() {
    const a = ctx.state.agent;
    $("#metrics", root).innerHTML =
      `<div class="card metric"><div class="metric-label">助手运行状态 ${icon("activity")}</div><div class="metric-value" style="font-size:25px">${a.running && a.state === "STARTING" ? "正在启动" : a.running && a.scan_status === "warning" && a.state !== "PAUSED" ? "监听受阻" : a.running ? (/pause|暂停/i.test(a.state) ? "已暂停" : a.auto_send ? "自动发送中" : "预览监听中") : "准备就绪"}</div><div class="metric-foot"><i class="dot ${a.running ? (a.scan_status === "warning" ? "warn" : "good") : ""}"></i>已轮询 ${e(number(a.scan_cycles || 0))} 次</div></div><div class="card metric"><div class="metric-label">收到 / 已回复 ${icon("chat")}</div><div class="metric-value">${e(number(a.received || 0))}<small> / </small>${e(number(a.replied || 0))}</div><div class="metric-foot">本次运行的消息统计</div></div><button class="card metric metric-link" data-action="inbox"><div class="metric-label">等待你的判断 ${icon("inbox")}</div><div class="metric-value">${e(number(ctx.state.inboxCount))}<small> 条</small></div><div class="metric-foot"><span class="amber-text">待审核回复</span>${icon("arrow", 12)}</div></button><div class="card metric"><div class="metric-label">平均回复延迟 ${icon("clock")}</div><div class="metric-value">${a.avg_latency_ms == null ? "—" : e(number(Math.round(a.avg_latency_ms)))}<small> ms</small></div><div class="metric-foot">从检测未读到回复完成</div></div>`;
  }
  function paintPipeline() {
    const pipeline = ctx.state.pipeline.length
      ? ctx.state.pipeline
      : list(ctx.state.agent.last_pipeline?.stages);
    const max = Math.max(
      1,
      ...pipeline.map((p) =>
        Number(p.elapsed_ms ?? p.latency_ms ?? p.ms ?? (p.seconds || 0) * 1000),
      ),
    );
    $("#pipeline", root).innerHTML = stages
      .map(([label, glyph, pattern]) => {
        const entry = pipeline.find((p) =>
          pattern.test(p.stage || p.name || p.key || ""),
        );
        const duration = entry
          ? (entry.elapsed_ms ??
            entry.latency_ms ??
            entry.ms ??
            (entry.seconds != null ? entry.seconds * 1000 : null))
          : null;
        const done = entry && (duration != null || entry.status === "done");
        return `<div class="pipeline-step ${done ? "done" : entry ? "active" : ""}"><span class="step-icon">${icon(done ? "check" : glyph, 17)}</span><div class="step-name">${label}</div><div class="step-time">${duration == null ? (entry ? "进行中" : "等待") : e(ms(duration))}</div><div class="bar-track"><i style="width:${duration == null ? 0 : Math.max(2, Math.min(100, (Number(duration) / max) * 100))}%"></i></div></div>`;
      })
      .join("");
    const a = ctx.state.agent;
    const caption = $("#pipeline-caption", root);
    const indicator = $("#listen-status", root);
    const age = Date.now() / 1000 - (a.heartbeat_at || Date.parse(a.started_at) / 1000);
    const delayed = a.running && a.state !== "PAUSED" && age > Math.max(12, Number(a.interval || 2) * 2 + 4);
    indicator.textContent = !a.running ? "已停止" : a.state === "PAUSED" ? "已暂停" :
      delayed ? `${Math.floor(age)} 秒未更新` : a.state === "STARTING" ? "启动中" :
        a.scan_status === "warning" ? "读取受阻" : "运行中";
    indicator.className = "badge " + (!a.running || a.state === "PAUSED" ? "slate" :
      delayed || a.scan_status === "warning" ? "amber" : "jade");
    caption.setAttribute("role", "status");
    const last = a.last_scan_at ? new Date(a.last_scan_at * 1000).toLocaleTimeString("zh-CN") : "";
    const activity = a.scan_status === "warning" || !last ? [] :
      [a.active_contact, a.source, `可见 ${a.visible_count} 条`, `未读会话 ${a.unread_count}`];
    caption.textContent = !a.running ? a.scan_text || "等待启动监听" :
      a.state === "PAUSED" ? "监听已暂停" :
      [...activity, a.scan_text || "正在连接微信", last && `最近读取 ${last}`].filter(Boolean).join(" · ");
  }
  function paintHealth() {
    const h = ctx.state.health,
      w = h.wechat || {},
      c = w.calibration || h.calibration || {};
    $("#health-card", root).innerHTML =
      `<div class="health-row"><div class="row"><span class="health-icon">${icon("chat", 16)}</span><div>微信窗口<p class="small muted">${e(w.title || w.error || "等待连接")}</p></div></div>${badge(w.running ? "sent" : "needs_context", w.running ? "已连接" : "未就绪")}</div><div class="health-row"><div class="row"><span class="health-icon">${icon("grid", 16)}</span><div>聊天区域<p class="small muted">${c.region_valid === false ? "请只框选右侧消息气泡，排除侧栏、标题和输入框" : c.exists ? (c.size_matches ? "校准尺寸匹配" : "窗口尺寸变化，请校准") : "尚未完成区域校准"}</p></div></div>${button("校准", "calibrate", "tiny")}</div>${[
        ["chat", "聊天回复"],
        ["memory", "记忆提取"],
        ["profile", "好友画像"],
      ]
        .map(
          ([task, label]) =>
            `<div class="health-row"><div class="row"><span class="health-icon">${icon("bolt", 16)}</span><div>${label}<p class="small muted">${e(h.models?.[task]?.model || "尚未配置模型")}</p></div></div><button class="btn tiny" data-action="ping" data-task="${task}">测试连接</button></div>`,
        )
        .join("")}`;
  }
  function paintRecent() {
    $("#recent", root).innerHTML = recent.length
      ? recent
          .map(
            (item, i) =>
              `<div class="activity-row">${avatar(item.friend_name || item.name || item.friend_id)}<div class="grow"><div class="between"><span class="activity-name">${e(item.friend_name || item.name || item.friend_id)}</span>${badge(item.handled ? "handled" : item.status)}</div><p class="activity-message ellipsis">${e(item.reply || item.clarification || item.incoming || "等待生成回复")}</p><span class="activity-time">${e(time(item.created_at || item.time || item.ts))}</span></div><button class="icon-btn" data-action="copy" data-index="${i}" aria-label="复制回复">${icon("copy", 16)}</button>${item.reply && item.status !== "sent" ? `<button class="icon-btn jade-text" data-action="send-recent" data-index="${i}" aria-label="发送此回复">${icon("send", 16)}</button>` : ""}<button class="icon-btn" data-action="review" data-index="${i}" aria-label="打开并审核发送">${icon("arrow", 16)}</button></div>`,
          )
          .join("")
      : empty("收件箱清清爽爽", "启动预览，新的回复草稿将在这里出现。");
  }
  bind(root, {
    inbox: () => ctx.navigate("inbox"),
    calibrate: async () => {
      await post("/api/calibrate");
      toast("已打开区域校准，请在桌面微信窗口中框选区域");
    },
    ping: async (b) => {
      const r = await post("/api/health/test-llm", { task: b.dataset.task });
      toast(`${r.model || b.dataset.task} · ${ms(r.latency_ms)}`);
    },
    copy: (b) => copy(recent[Number(b.dataset.index)].reply || ""),
    review: (b) =>
      ctx.navigate("inbox", { id: recent[Number(b.dataset.index)].id }),
    "send-recent": async (b) => {
      const item = recent[Number(b.dataset.index)];
      if (
        !(await confirm(
          "发送到微信",
          `发送给 ${item.friend_name || item.friend_id}：\n\n${item.reply}`,
          { label: "确认发送" },
        ))
      )
        return;
      await post(`/api/inbox/${encodeURIComponent(item.id)}/send`, {
        text: item.reply,
      });
      toast("回复已发送");
      await refreshRecent();
      ctx.refresh().catch(() => {});
    },
  });
  $("#goal-form", root).onsubmit = async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const text = String(data.get("goal")).trim();
    if (text && !data.get("friend_id")) {
      toast("请为聊天目标选择联系人", "error");
      return;
    }
    const b = $("button", form);
    b.disabled = true;
    try {
      await post("/api/agent/goal", {
        friend_id: data.get("friend_id"),
        goal: text,
        once: data.has("once"),
      });
      ctx.state.agent.goal = {
        friend_id: data.get("friend_id"),
        text,
        once: data.has("once"),
      };
      toast("聊天目标已更新");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      b.disabled = false;
    }
  };
  let refreshing = false;
  const refreshRecent = async () => {
    if (refreshing) return;
    refreshing = true;
    try {
      const r = await ctx.request("/api/inbox?status=all");
      if (ctx.alive()) {
        recent = (r.items || [])
          .slice()
          .sort((a, b) =>
            String(b.created_at || b.time || "").localeCompare(
              String(a.created_at || a.time || ""),
            ),
          )
          .slice(0, 5);
        paintRecent();
      }
    } catch {
      /* next event retries */
    } finally {
      refreshing = false;
    }
  };
  ctx.on("shared", () => {
    paintMetrics();
    paintPipeline();
    paintHealth();
  });
  ctx.on("agent_state", () => {
    paintMetrics();
    paintPipeline();
  });
  ctx.on("heartbeat", () => { paintMetrics(); paintPipeline(); });
  const checkAge = setInterval(() => {
    if (ctx.state.agent.running) paintPipeline();
  }, 2000);
  ctx.signal.addEventListener("abort", () => clearInterval(checkAge));
  ctx.on("stage", paintPipeline);
  ctx.on("pipeline_stage", paintPipeline);
  ctx.on("inbox_updated", refreshRecent);
  ctx.on("reply_preview", refreshRecent);
  paintMetrics();
  paintPipeline();
  paintHealth();
  paintRecent();
}
