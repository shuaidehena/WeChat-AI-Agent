import {
  $,
  e,
  post,
  heading,
  button,
  icon,
  number,
  empty,
  bind,
  toast,
  run,
} from "../api.js";

export default async function extract(root, ctx) {
  let result = ctx.state.extractResult,
    stages = [],
    active = null,
    taskId = "",
    failure = "",
    candidates = [],
    started = 0,
    busy = false;
  root.innerHTML =
    heading(
      "BRING YOUR CONVERSATIONS HOME",
      "从一段真实的对话开始。",
      "从已配置的本机聊天归档读取记录。",
    ) +
    `<div class="grid-2"><section class="card"><div class="card-body"><div class="extract-icon">${icon("user", 24)}</div><h2>提取一位联系人</h2><p class="card-subtitle">可输入备注、昵称或微信号。名称不完整或有重名时，请从候选人中确认。</p><div class="spacer"></div><form id="extract-form"><div class="segmented"><label><input type="radio" name="mode" value="name" checked><span>备注 / 昵称</span></label><label><input type="radio" name="mode" value="wxid"><span>微信内部 ID</span></label><label><input type="radio" name="mode" value="current"><span>当前聊天</span></label></div><label id="extract-value-field" class="field"><span id="extract-label">完整备注 / 昵称</span><input name="value" required placeholder="例如：张三"></label><p id="current-hint" class="small muted" hidden>请在微信中打开目标对话。优先读取窗口标题，无法读取时会尝试截图识别。</p><div class="actions" style="margin-top:20px"><button class="btn primary" type="submit">${icon("download", 16)}开始提取</button>${button("停止提取", "stop", "ghost")}</div></form></div></section><section class="card"><div class="card-body"><div class="extract-icon" style="color:var(--indigo);background:color-mix(in srgb,var(--indigo) 8%,transparent)">${icon("users", 24)}</div><h2>批量提取侧边栏会话</h2><p class="card-subtitle">一次整理微信侧边栏中可见的会话。</p><div class="divider"></div><div class="stack small muted"><p>01　读取侧边栏会话，逐个识别联系人</p><p>02　从本机归档读取聊天记录</p><p>03　保存后即可浏览、生成画像与学习风格</p></div><div class="actions" style="margin-top:25px">${button("开始批量提取", "batch", "", "users")}</div></div></section></div><div class="spacer"></div><section class="card"><div class="card-header"><div><h2>提取进度与结果</h2><p class="card-subtitle">后台进行，随时可以切换到其他工作区</p></div><span id="extract-elapsed" class="badge slate">尚未开始</span></div><div class="card-body"><div id="extract-result"></div><div id="extract-progress"></div></div></section><p class="small muted" style="margin-top:18px">请在设置中选择与微信 3.x 数据格式兼容的归档目录。仅导入本机已有记录，提取本身不调用模型。</p>`;
  function paintStages() {
    $('[data-action="stop"]', root).disabled = !busy;
    $('[type="submit"]', root).disabled = busy;
    $('[data-action="batch"]', root).disabled = busy;
    const progress = $("#extract-progress", root);
    const expanded = $("details", progress)?.open;
    const done = (s) => `<div class="stage-row"><span class="stage-number">${icon("check", 13)}</span><span>${e(s.text || s.stage)}</span><small>${Number(s.seconds ?? 0).toFixed(2)} s</small></div>`;
    progress.innerHTML = (active ? `<div class="bar-track indeterminate"><i style="width:40%"></i></div>
      <div class="stage-row" role="status"><span class="stage-number">${stages.length + 1}</span><span>${e(active.text || active.stage)}</span><small id="active-stage-time">进行中</small></div>` : "")
      + stages.slice(-2).reverse().map(done).join("")
      + (stages.length > 2 ? `<details ${expanded ? "open" : ""}><summary class="muted small">查看此前 ${stages.length - 2} 个阶段</summary>${stages.slice(0, -2).map(done).join("")}</details>` : "");
  }
  function paintResult() {
    const target = $("#extract-result", root);
    if (failure) {
      target.innerHTML = `<div class="result-card" role="alert"><h3>${e(failure)}</h3>
        ${candidates.map((c, i) => `<div class="between wrap" style="margin-top:12px"><span>${e(c.display_name)} <small class="muted">${e(c.wxid)}</small></span>
          <button class="btn" data-action="choose" data-index="${i}">提取此联系人</button></div>`).join("")}</div>`;
      return;
    }
    if (result?.batch) {
      target.innerHTML = `<div class="result-card">已提取 ${e(result.success)} 个会话，跳过 ${e(result.skipped)} 个，失败 ${e(result.failed)} 个</div>`;
      return;
    }
    if (!result) {
      target.innerHTML = busy ? "" : empty(
        "还没有提取结果",
        "从左侧选择联系人，或直接提取当前聊天。",
        "download",
      );
      return;
    }
    const rows = Array.isArray(result)
      ? result
      : Array.isArray(result.results)
        ? result.results
        : [result];
    target.innerHTML = rows
      .map(
        (r, i) =>
          `<div class="result-card"><div class="between wrap"><div><h3>${e(r.display_name || r.name || r.friend_id || "提取结果")}</h3><p class="small muted">${e(r.wxid || "")}</p></div><span class="badge jade">${e(number(r.message_count ?? r.count))} 条消息</span></div><div class="divider"></div><div class="field-grid small muted"><p>起始　${e(r.time_start || "—")}</p><p>最新　${e(r.time_end || "—")}</p></div><p class="small muted" style="margin-top:12px">${e(r.path || r.error || r.message || "记录已保存到本机")}</p>${r.friend_id ? `<div class="actions" style="margin-top:16px"><button class="btn primary" data-action="open" data-index="${i}">查看联系人 ${icon("arrow", 14)}</button><button class="btn" data-action="profile" data-index="${i}">生成好友画像</button></div><p class="small muted">生成画像会分批发送该好友的有效聊天文本给画像模型，并消耗 API 额度。</p>` : ""}</div>`,
      )
      .join("");
  }
  function begin() {
    started = Date.now();
    taskId = "";
    failure = "";
    candidates = [];
    busy = true;
    $("#extract-elapsed", root).textContent = "正在启动";
    result = null;
    stages = [];
    active = { text: "准备提取", started: Date.now() };
    paintStages();
    paintResult();
  }
  async function startExtraction(url, values = {}) {
    if (busy) throw new Error("已有提取任务正在运行，请等待完成或停止任务");
    const previous = result;
    const previousChoices = candidates;
    // Subscribe visually before POST resolves: workers may emit stages immediately.
    begin();
    try {
      const reply = await post(url, values);
      taskId = reply.task_id || taskId;
      return reply;
    } catch (error) {
      busy = false;
      active = null;
      result = previous;
      failure = error.message;
      candidates = previousChoices;
      paintStages();
      paintResult();
      $("#extract-elapsed", root).textContent = "未能启动";
      throw error;
    }
  }
  const rows = () =>
    Array.isArray(result)
      ? result
      : Array.isArray(result?.results)
        ? result.results
        : [result];
  $("#extract-form", root).addEventListener("change", (event) => {
    if (event.target.name !== "mode") return;
    const current = event.target.value === "current";
    $("#extract-value-field", root).hidden = current;
    $("#current-hint", root).hidden = !current;
    const input = $('[name="value"]', root);
    input.required = !current;
    $("#extract-label", root).textContent =
      event.target.value === "wxid" ? "微信内部 ID" : "完整备注 / 昵称";
    input.placeholder =
      event.target.value === "wxid" ? "wxid_xxxx" : "例如：张三";
  });
  $("#extract-form", root).onsubmit = (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    run($('[type="submit"]', form), async () => {
      const values = Object.fromEntries(new FormData(form));
      const r = await startExtraction("/api/extract", values);
      if (r.friend_id) {
        result = r;
        busy = false;
        active = null;
        paintResult();
      }
      if (busy) toast("提取任务已启动");
      ctx.refresh().catch(() => {});
    });
  };
  bind(root, {
    choose: async (b) => {
      const selected = candidates[Number(b.dataset.index)];
      await startExtraction("/api/extract", { mode: "wxid", value: selected.wxid });
      toast("已按所选微信内部 ID 开始提取");
      ctx.refresh().catch(() => {});
    },
    batch: async () => {
      await startExtraction("/api/extract/batch");
      toast("批量提取任务已启动");
      ctx.refresh().catch(() => {});
    },
    stop: async () => {
      if (!busy) return;
      await post("/api/tasks/stop", { slot: "job" });
      toast("已请求停止当前提取任务");
    },
    open: (b) =>
      ctx.navigate("contacts", {
        id: rows()[Number(b.dataset.index)].friend_id,
      }),
    profile: async (b) => {
      const id = rows()[Number(b.dataset.index)].friend_id;
      await post(`/api/contacts/${encodeURIComponent(id)}/profile/generate`);
      toast("画像生成任务已启动");
      await ctx.refresh();
      if (ctx.alive()) ctx.navigate("contacts", { id, tab: "profile" });
    },
  });
  const isExtraction = (event) =>
    /extract|提取/.test(event.slot || "") ||
    (busy && (!event.slot || event.slot === "job")) ||
    /extract|提取/.test(event.data?.operation || event.data?.task || "");
  ctx.on("stage", (event) => {
    if (!isExtraction(event)) return;
    active = { ...event.data, started: Date.now() };
    paintStages();
  });
  ctx.on("stage_done", (event) => {
    if (!isExtraction(event)) return;
    stages = [...stages, event.data].slice(-100);
    active = null;
    paintStages();
  });
  ctx.on("extract_result", (event) => {
    if (
      !busy &&
      event.data.message_count == null &&
      !Array.isArray(event.data.results)
    )
      return;
    result = event.data;
    failure = "";
    active = null;
    busy = false;
    paintStages();
    paintResult();
    $("#extract-elapsed", root).textContent = "提取完成";
  });
  ctx.on("error", (event) => {
    if (busy && (!event.slot || event.slot === "job")) {
      busy = false;
      active = null;
      failure = event.data.text || "提取失败";
      candidates = event.data.candidates || [];
      paintStages();
      paintResult();
      $("#extract-elapsed", root).textContent = "提取失败";
    }
  });
  function restore(task) {
    if (!task || !["extract", "batch_extract"].includes(task.operation)) return;
    if (busy && taskId && task.id !== taskId) return;
    if (busy && !taskId && Date.parse(task.finished_at) < started) return;
    if (!busy && !taskId && !task.error && !task.result && task.finished_at) return;
    taskId = task.id;
    busy = ["running", "stopping"].includes(task.status);
    started = Date.parse(task.started_at) || Date.now();
    stages = [...(task.stages || [])];
    active = busy ? { text: task.stage_text || "准备提取", started: Date.parse(task.stage_started_at) || started } : null;
    failure = task.error || "";
    candidates = ctx.state.contactChoices?.[task.id] || [];
    if (!busy && task.status !== "completed") {
      const stopped = ["cancelled", "stopped", "interrupted"].includes(task.status);
      failure ||= stopped ? "本次提取已停止" : "提取失败，未记录详细原因";
      $("#extract-elapsed", root).textContent = stopped ? "已停止" : "提取失败";
    } else if (!busy) {
      $("#extract-elapsed", root).textContent = "提取完成";
    }
    result = busy || failure ? null : (task.result || ctx.state.extractResult);
    if (!busy && task.finished_at) {
      const elapsed = $("#extract-elapsed", root);
      elapsed.textContent += " · " + new Date(task.finished_at).toLocaleString("zh-CN");
    }
    paintStages();
    paintResult();
  }
  const restoreLatest = () => restore([...ctx.state.tasks].reverse().find((t) => ["extract", "batch_extract"].includes(t.operation)));
  ctx.on("shared", restoreLatest);
  ctx.on("task_updated", (event) => {
    restore(event.data?.task);
  });
  const timer = setInterval(() => {
    if (!ctx.alive()) return;
    if (busy)
      $("#extract-elapsed", root).textContent =
        `总耗时 ${((Date.now() - started) / 1000).toFixed(1)} s`;
    const t = $("#active-stage-time", root);
    if (t && active) {
      const seconds = (Date.now() - active.started) / 1000;
      t.textContent = `${seconds.toFixed(1)} s${seconds >= 15 ? " · 等待后台返回" : ""}`;
    }
  }, 500);
  ctx.signal.addEventListener("abort", () => clearInterval(timer));
  restoreLatest();
  paintStages();
  paintResult();
}
