import {
  $,
  $$,
  e,
  api,
  post,
  icon,
  button,
  toast,
  run,
  bind,
  confirm,
  dialog,
  empty,
  connectEvents,
  list,
  asText,
  taskLabel,
} from "./api.js";
import dashboard from "./views/dashboard.js";
import inbox from "./views/inbox.js";
import contacts from "./views/contacts.js";
import extract from "./views/extract.js";
import personal from "./views/personal.js";
import knowledge from "./views/knowledge.js";
import settings from "./views/settings.js";

const pages = [
  ["dashboard", "总控台", "grid", dashboard],
  ["inbox", "回复收件箱", "inbox", inbox],
  ["contacts", "联系人与记忆", "users", contacts],
  ["extract", "聊天提取", "download", extract],
  ["personal", "我的画像", "user", personal],
  ["knowledge", "个人知识库", "book", knowledge],
  ["settings", "设置与日志", "settings", settings],
];
export const state = {
  agent: { running: false, state: "stopped" },
  health: {},
  contacts: [],
  tasks: [],
  active: [],
  logs: [],
  pipeline: [],
  inboxCount: 0,
  preferences: {},
  policy: {},
  connected: false,
  extractResult: null,
  contactChoices: {},
};
const bus = new EventTarget();
let controller,
  currentPage = "dashboard",
  lastRoute = "",
  booted = false,
  sharedTimer;
const emit = (type, data) =>
  bus.dispatchEvent(new CustomEvent(type, { detail: data }));
function listen(type, handler, signal) {
  bus.addEventListener(type, (event) => handler(event.detail), { signal });
}
function theme(value) {
  document.documentElement.dataset.theme = value;
  try {
    localStorage.setItem("wechat-studio-theme", value);
  } catch {
    /* private browser storage */
  }
  const target = $('[data-action="theme"]');
  if (target) {
    target.innerHTML = icon(value === "dark" ? "sun" : "moon");
    target.setAttribute(
      "aria-label",
      value === "dark" ? "切换浅色模式" : "切换深色模式",
    );
  }
}
try {
  theme(
    localStorage.getItem("wechat-studio-theme") === "dark" ? "dark" : "light",
  );
} catch {
  theme("light");
}
export function navigate(page, params = {}) {
  const query = new URLSearchParams(params).toString();
  const hash = `#/${page}${query ? "?" + query : ""}`;
  if (location.hash === hash) route();
  else location.hash = hash;
}
function sidebar() {
  $("#sidebar").innerHTML =
    `<div class="brand"><span class="brand-mark">${icon("chat", 23)}</span><div class="brand-copy"><div class="brand-name">微信 AI 控制台</div><div class="brand-caption">JADE STUDIO <span class="version">WEB</span></div></div></div><div class="nav-label">个人工作空间</div><nav class="nav">${pages.map(([id, label, glyph], i) => `<a href="#/${id}" class="nav-link" data-page="${id}" title="${e(label)} · Alt+${i + 1}">${icon(glyph, 19)}<span class="nav-text">${e(label)}</span>${id === "inbox" ? '<span id="inbox-badge" class="nav-count" hidden></span>' : ""}</a>`).join("")}</nav><div class="sidebar-footer"><div id="background-job"></div><div class="local-note">${icon("shield", 13)}<span>本地存储 · 由你掌控</span></div></div>`;
  $("#sidebar").addEventListener("click", (event) => {
    if (event.target.closest("a")) $("#sidebar").classList.remove("open");
  });
}
function agentPresentation() {
  const a = state.agent;
  const paused = /pause|暂停/i.test(a.state || "");
  return {
    paused,
    label: a.running && a.state === "STARTING" ? "正在启动" : a.running && !paused && a.scan_status === "warning" ? "监听受阻" : paused
      ? "已暂停"
      : a.running
        ? a.auto_send
          ? "自动发送中"
          : "预览监听中"
        : "已停止",
    tone: paused || a.scan_status === "warning"
      ? "paused"
      : a.running
        ? a.auto_send
          ? "running"
          : "preview"
        : "",
  };
}
function topbar() {
  const a = state.agent,
    { paused, label, tone } = agentPresentation();
  const health = state.health,
    wechat = health.wechat || {},
    cal = wechat.calibration || health.calibration || {};
  $("#topbar").innerHTML =
    `<div class="top-left"><span class="top-title">${e(pages.find((p) => p[0] === currentPage)?.[1])}</span><div class="health-dots">${[
      ["微信", wechat.running],
      ["校准", cal.exists && cal.size_matches && cal.region_valid !== false],
      [
        "模型",
        health.models?.chat?.has_key ||
          health.models?.chat?.configured ||
          health.models?.chat?.api_key_set ||
          health.models?.chat?.has_api_key,
      ],
    ]
      .map(
        ([name, ok]) =>
          `<button class="health-dot" data-action="health" title="查看${name}连接状态"><i class="dot ${ok ? "good" : "warn"}"></i>${name}</button>`,
      )
      .join(
        "",
      )}</div></div><div class="top-actions"><button class="icon-btn mobile-menu" data-action="menu" aria-label="展开导航" aria-expanded="${$("#sidebar").classList.contains("open")}">${icon("menu")}</button><span class="status-pill ${tone}"><i class="dot ${a.running ? "pulse" : ""}"></i>${label}</span><span class="latency-chip">${a.avg_latency_ms != null ? (Number(a.avg_latency_ms) / 1000).toFixed(1) + "s" : "—"}</span><span id="agent-controls" class="actions">${a.running ? `${button(paused ? "恢复" : "暂停", paused ? "resume" : "pause", "", paused ? "play" : "pause")}${button("停止", "stop", "ghost")}${button("紧急停止", "force-stop", "danger", "stop")}` : `${button("启动预览", "preview", "", "play")}${button("自动发送", "auto", "primary", "bolt")}`}</span><button class="command-trigger" data-action="command" title="快速跳转 · Ctrl+K" aria-label="快速跳转">${icon("search", 16)}<kbd>Ctrl K</kbd></button><button class="icon-btn" data-action="theme" aria-label="切换主题">${icon(document.documentElement.dataset.theme === "dark" ? "sun" : "moon")}</button></div>`;
}
function chrome() {
  // Avoid replacing controls on every heartbeat; retains keyboard focus and pending actions.
  const signature = JSON.stringify([
    currentPage,
    state.agent.running,
    state.agent.state,
    state.agent.scan_status,
    state.agent.auto_send,
    state.agent.avg_latency_ms,
    state.health,
  ]);
  if (chrome.signature !== signature && !$("#topbar .busy")) {
    topbar();
    chrome.signature = signature;
  }
  $$(".nav-link").forEach((a) => {
    a.classList.toggle("active", a.dataset.page === currentPage);
    a.setAttribute(
      "aria-current",
      a.dataset.page === currentPage ? "page" : "false",
    );
  });
  const badge = $("#inbox-badge");
  badge.textContent = state.inboxCount;
  badge.hidden = !state.inboxCount;
  const active =
    list(state.active).find((t) => t?.slot === "job") ||
    list(state.active).find((t) => t && typeof t === "object") ||
    state.tasks.find((t) => /运行|running|pending/.test(t.status || ""));
  $("#background-job").innerHTML = active
    ? `<div class="job-mini"><div class="between"><span class="ellipsis">${e(taskLabel(active))}</span><i class="dot good"></i></div><div class="muted small ellipsis">${e(active.stage_text || active.stage || "正在执行，可继续浏览")}</div><div class="bar-track indeterminate"><i></i></div></div>`
    : "";
}
let taskRevision = 0;
async function refreshShared() {
  const revision = ++taskRevision;
  const results = await Promise.allSettled([
    api("/api/bootstrap"),
    api("/api/contacts"),
    api("/api/tasks"),
  ]);
  if (results[0].status === "fulfilled") {
    const b = results[0].value;
    Object.assign(state, {
      agent: b.agent || state.agent,
      health: b.health || state.health,
      preferences: b.preferences || {},
      policy: b.policy || {},
      inboxCount:
        typeof b.pending_inbox === "number"
          ? b.pending_inbox
          : Number(b.pending_inbox?.total ?? b.pending_inbox?.pending ?? 0),
    });
  }
  if (results[1].status === "fulfilled")
    state.contacts = results[1].value.contacts || [];
  // A response requested before a newer stage event can erase live progress.
  if (results[2].status === "fulfilled" && revision === taskRevision) {
    const t = results[2].value,
      previous = state.tasks;
    state.contactChoices = t.contact_choices || {};
    state.tasks = list(t.tasks).map((task) => ({
      ...task,
      stages: task.stages?.length
        ? task.stages
        : previous.find((p) => p.id === task.id)?.stages || [],
    }));
    state.active = list(t.active)
      .filter(Boolean)
      .map((task) => ({
        ...task,
        stages:
          state.tasks.find((p) => p.id === task.id)?.stages ||
          task.stages ||
          [],
      }));
    if (!booted)
      state.logs = list(t.logs)
        .slice(-1000)
        .map((v) => (typeof v === "string" ? { text: v } : v));
  }
  chrome();
  emit("shared", state);
  if (results[0].status === "rejected") throw results[0].reason;
}
function scheduleRefresh() {
  clearTimeout(sharedTimer);
  sharedTimer = setTimeout(() => refreshShared().catch(() => {}), 350);
}
async function route() {
  controller?.abort();
  controller = new AbortController();
  const signal = controller.signal;
  const raw = location.hash.replace(/^#\/?/, "") || "dashboard",
    [name, query = ""] = raw.split("?");
  const page = pages.find((p) => p[0] === name) || pages[0];
  currentPage = page[0];
  lastRoute = raw;
  chrome();
  document.title = `${page[1]} · 微信 AI 控制台`;
  const host = $("#view");
  host.innerHTML =
    '<div class="skeleton skeleton-row"></div><div class="skeleton" style="height:360px"></div>';
  // Each navigation gets its own element and signal; stale HTTP responses cannot paint over another view.
  const root = document.createElement("div");
  const ctx = {
    state,
    navigate,
    params: new URLSearchParams(query),
    signal,
    on: (type, fn) => listen(type, fn, signal),
    refresh: refreshShared,
    request: (url, opts = {}) => api(url, { ...opts, signal }),
    alive: () => !signal.aborted,
  };
  try {
    await page[3](root, ctx);
    if (signal.aborted) return;
    host.replaceChildren(root);
    host.focus({ preventScroll: true });
  } catch (error) {
    if (signal.aborted) return;
    host.innerHTML = `${empty("暂时无法加载", error.message, "info")}<div class="actions end">${button("重新加载", "retry", "", "refresh")}</div>`;
    $('[data-action="retry"]', host).onclick = route;
  }
}
async function agentAction(action) {
  if (
    action === "auto" &&
    !(await confirm(
      "启用自动发送？",
      "助手将监听微信，并按回复策略向联系人发送生成的内容。请确认微信窗口与聊天区域已经校准。",
      { label: "确认启用自动发送" },
    ))
  )
    return;
  if (action === "preview" || action === "auto") {
    const goal = state.agent.goal || {};
    await post("/api/agent/start", {
      send: action === "auto",
      interval: Number(state.preferences.interval || 2),
      goal: goal.text || "",
      goal_friend_id: goal.friend_id || "",
      goal_once: goal.once ?? true,
    });
  } else await post(`/api/agent/${action}`);
  state.agent = await api("/api/agent/state");
  chrome();
  emit("agent_state", state.agent);
  toast(
    action === "force-stop"
      ? "已请求紧急停止"
      : action === "stop"
        ? "已请求停止"
        : "运行状态已更新",
  );
}
function commandPalette() {
  if ($("dialog.palette")) return;
  const node = dialog(
    "快速跳转",
    `<div class="palette-search"><input placeholder="搜索页面或联系人…" aria-label="搜索页面或联系人" autocomplete="off" role="combobox" aria-expanded="true" aria-controls="palette-results"></div><div id="palette-results" class="palette-list" role="listbox"></div><div class="palette-foot"><kbd>↑</kbd> <kbd>↓</kbd> 选择　<kbd>Enter</kbd> 打开　<kbd>Esc</kbd> 关闭</div>`,
  );
  node.classList.add("palette");
  const input = $("input", node),
    results = $(".palette-list", node);
  let selection = 0,
    items = [];
  const paint = () => {
    const q = input.value.toLocaleLowerCase();
    items = [
      ...pages.map(([id, name, glyph]) => ({ id, name, glyph, page: id })),
      ...state.contacts.map((c) => ({
        ...c,
        glyph: "user",
        page: "contacts",
        contact: true,
      })),
    ]
      .filter((i) => `${i.name} ${i.id}`.toLocaleLowerCase().includes(q))
      .slice(0, 40);
    selection = Math.min(selection, Math.max(0, items.length - 1));
    results.innerHTML =
      items
        .map(
          (item, i) =>
            `<button id="jump-${i}" class="palette-result ${i === selection ? "selected" : ""}" role="option" aria-selected="${i === selection}" data-index="${i}">${icon(item.glyph)}<span class="grow">${e(item.name)}</span><span class="small muted">${item.contact ? "联系人" : "页面"}</span></button>`,
        )
        .join("") || empty("没有匹配结果");
    input.setAttribute(
      "aria-activedescendant",
      items.length ? `jump-${selection}` : "",
    );
  };
  const choose = (index) => {
    const item = items[index];
    if (item) {
      node.close();
      navigate(item.page, item.contact ? { id: item.id } : {});
    }
  };
  input.addEventListener("input", () => {
    selection = 0;
    paint();
  });
  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (["ArrowDown", "ArrowUp", "Enter"].includes(event.key)) {
      event.preventDefault();
      if (event.key === "Enter") choose(selection);
      else {
        selection = Math.max(
          0,
          Math.min(
            items.length - 1,
            selection + (event.key === "ArrowDown" ? 1 : -1),
          ),
        );
        paint();
        $(".selected", results)?.scrollIntoView({ block: "nearest" });
      }
    }
  });
  results.onclick = (event) => {
    const target = event.target.closest("[data-index]");
    if (target) choose(Number(target.dataset.index));
  };
  paint();
  input.focus();
}
function onEvent(event) {
  const { type, slot, ts } = event,
    d = event.data ?? {};
  if (type === "agent_state") state.agent = { ...state.agent, ...d };
  if (type === "heartbeat") {
    if (d.scan_status === "starting" && !d.scan_cycles) d.scan_text = "正在进行首次扫描";
    if (d.scan_status === "warning" && d.scan_text !== state.agent.scan_text)
      toast(d.scan_text, "error");
    if (d.received > (state.agent.received || 0))
      toast(`收到 ${d.received - (state.agent.received || 0)} 条新消息`);
    state.agent = { ...state.agent, ...(d.agent || d) };
    const agent = list(state.active).find((t) => t?.slot === "agent");
    if (agent && d.scan_text) agent.stage_text = d.scan_text;
  }
  if (type === "stage" && slot === "agent") state.agent.scan_text = d.text;
  if (type === "extract_result" && (d.batch || d.message_count != null))
    toast(d.batch ? `批量提取完成，成功 ${d.success} 个会话` : `提取完成，已保存 ${d.message_count} 条消息`);
  if (type === "reply_preview" && d.status === "generated")
    toast("回复草稿已生成，可在收件箱查看");
  if (type === "pipeline_stage") {
    const key = d.stage || d.name || d.key;
    if (
      d.reset ||
      (/detect|unread|检测/.test(key) && !d.seconds && !d.elapsed_ms) ||
      (key === "ocr" && !state.pipeline.some((p) => p.stage === "detect"))
    )
      state.pipeline = [];
    const index = state.pipeline.findIndex(
      (p) => (p.stage || p.name || p.key) === key,
    );
    if (index >= 0 && index < state.pipeline.length)
      state.pipeline[index] = { ...state.pipeline[index], ...d };
    else state.pipeline.push(d);
    state.pipeline = state.pipeline.slice(-12);
    state.agent.last_pipeline = d;
  }
  if (type === "log" || type === "error") {
    state.logs.push(
      typeof d === "string"
        ? { text: d, ts, slot, level: type === "error" ? "error" : "info" }
        : {
            ...d,
            ts: d.ts || ts,
            slot,
            level: d.level || (type === "error" ? "error" : "info"),
          },
    );
    state.logs = state.logs.slice(-1500);
  }
  if (
    type === "extract_result" &&
    (d.message_count != null || Array.isArray(d.results))
  )
    state.extractResult = d;
  if (type === "task_updated" && d.task) {
    taskRevision++;
    const task = d.task,
      previous = state.tasks.find((t) => t.id === task.id);
    if (task.status === "completed" && previous?.status !== "completed" &&
        ["personal_profile","friend_profile"].includes(task.operation)) {
      toast(task.operation === "friend_profile" ? "好友画像已更新" :
        task.use_llm === false ? "个人统计已更新" : "我的画像已更新");
    }
    const merged = {
      ...previous,
      ...task,
      stages:
        d.result?.stages ||
        (task.stages?.length ? task.stages : previous?.stages || []),
    };
    state.tasks = [
      ...state.tasks.filter((t) => t.id !== task.id),
      merged,
    ].slice(-200);
    state.active = list(state.active).filter((t) => t && t.slot !== slot);
    if (/running|stopping|运行/.test(task.status || ""))
      state.active.push(merged);
  }
  if (type === "stage" || type === "stage_done") {
    taskRevision++;
    const active = list(state.active).filter(Boolean);
    let task = active.find((t) => t.slot === slot);
    if (!task) {
      task = { slot, task: d.task || "后台任务", stages: [] };
      active.push(task);
      state.active = active;
    }
    task.stage_text = d.text || d.stage;
    const record = state.tasks.find((t) => t.id === task.id);
    if (record && record !== task) record.stage_text = task.stage_text;
    if (type === "stage") task.stage_started_at = ts;
    if (type === "stage_done") {
      task.stages = [...(task.stages || []), d];
      if (record && record !== task) record.stages = task.stages;
    }
  }
  if (type === "error" && slot === "job") {
    const job = list(state.active).find((t) => t?.slot === slot);
    if (job?.id && d.candidates) state.contactChoices = { [job.id]: d.candidates };
  }
  if (type === "error")
    toast(
      typeof d === "string"
        ? d
        : d.error || d.text || d.message || "任务执行失败",
      "error",
    );
  if (
    [
      "inbox_updated",
      "task_updated",
      "extract_result",
      "reply_preview",
    ].includes(type)
  )
    scheduleRefresh();
  chrome();
  emit(type, { ...event, data: d });
}
sidebar();
chrome();
bind($("#topbar"), {
  menu: () => {
    $("#sidebar").classList.toggle("open");
    $('[data-action="menu"]').setAttribute(
      "aria-expanded",
      $("#sidebar").classList.contains("open"),
    );
  },
  health: () => navigate("settings"),
  command: commandPalette,
  theme: () =>
    theme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"),
  ...Object.fromEntries(
    ["preview", "auto", "pause", "resume", "stop", "force-stop"].map(
      (action) => [
        action,
        async () => {
          try {
            await agentAction(action);
          } finally {
            requestAnimationFrame(chrome);
          }
        },
      ],
    ),
  ),
});
window.addEventListener("hashchange", route);
document.addEventListener("keydown", (event) => {
  if (event.isComposing) return;
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    commandPalette();
  }
  if (event.altKey && /^[1-7]$/.test(event.key) && !$("dialog[open]")) {
    event.preventDefault();
    navigate(pages[Number(event.key) - 1][0]);
  }
  if (event.key === "Escape") $("#sidebar").classList.remove("open");
});
document.addEventListener("click", (event) => {
  if (
    innerWidth <= 720 &&
    !event.target.closest('#sidebar,[data-action="menu"]')
  )
    $("#sidebar").classList.remove("open");
});
refreshShared()
  .catch((error) => toast(error.message, "error"))
  .finally(() => {
    booted = true;
    if (!lastRoute) route();
  });
connectEvents(onEvent, (connected) => {
  const reconnect = connected && !state.connected;
  state.connected = connected;
  const banner = $("#connection");
  banner.hidden = connected;
  banner.textContent = "实时连接中断，正在重新连接… 当前显示上次状态。";
  if (reconnect && booted) refreshShared().catch(() => {});
});
