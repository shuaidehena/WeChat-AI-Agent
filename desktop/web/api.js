/** Shared UI primitives. Never interpolate untrusted values without escapeHtml. */
export const escapeHtml = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
export const e = escapeHtml;
export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [
  ...root.querySelectorAll(selector),
];
export const pathId = (value) => encodeURIComponent(String(value));
export const asText = (value) =>
  typeof value === "object" && value !== null
    ? JSON.stringify(value, null, 2)
    : String(value ?? "");
export const list = (value) =>
  Array.isArray(value)
    ? value
    : value && typeof value === "object"
      ? Object.values(value)
      : [];
export const number = (value) =>
  Number.isFinite(Number(value)) ? Number(value).toLocaleString("zh-CN") : "—";
export const ms = (value) =>
  value == null ? "—" : `${number(Math.round(Number(value)))} ms`;
export const time = (value) => {
  if (!value) return "—";
  const date = new Date(
    typeof value === "number" && value < 1e12 ? value * 1000 : value,
  );
  return Number.isNaN(date.valueOf())
    ? String(value)
    : date.toLocaleString("zh-CN", { hour12: false });
};
export const taskLabel = (task) =>
  task.label ||
  task.task ||
  {
    agent: "微信回复监听",
    extract: "提取聊天记录",
    batch_extract: "批量提取会话",
    friend_profile: "生成好友画像",
    personal_profile: "生成个人风格",
    calibrate: "校准聊天区域",
    knowledge_import: "重建知识库索引",
    test_llm: "测试模型连接",
    try_draft: "试写回复",
    retry_draft: "重新生成回复",
    replay_draft: "历史回放对比",
    send_draft: "发送审核后的回复",
  }[task.operation] ||
  "后台任务";
const paths = {
  grid: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  inbox: "M4 4h16l2 12v4H2v-4L4 4z M2 15h6l2 3h4l2-3h6",
  users:
    "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M16 3a4 4 0 0 1 0 8 M22 21v-2a4 4 0 0 0-3-3.87 M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  download: "M12 3v12 M7 10l5 5 5-5 M4 16v5h16v-5",
  user: "M20 21v-2a6 6 0 0 0-6-6h-4a6 6 0 0 0-6 6v2 M16 5a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  book: "M12 5v16 M12 5C9 2 4 3 2 4v16c4-2 7-1 10 1 3-2 6-3 10-1V4c-2-1-7-2-10 1",
  settings:
    "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1z",
  chat: "M21 11a9 9 0 0 1-9 9H4l-3 2 2-6a9 9 0 1 1 18-5 M8 10h.01 M12 10h.01 M16 10h.01",
  search: "M21 21l-5-5 M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0",
  play: "m8 4 12 8-12 8z",
  pause: "M8 4v16 M16 4v16",
  stop: "M5 5h14v14H5z",
  sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M12 2v2 M12 20v2 M2 12h2 M20 12h2 M5 5l1 1 M18 18l1 1 M5 19l1-1 M18 6l1-1",
  moon: "M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10",
  arrow: "M4 12h16 M14 6l6 6-6 6",
  check: "m5 12 4 4L19 6",
  close: "m6 6 12 12 M6 18 18 6",
  refresh: "M20 7a9 9 0 1 0 1 8 M20 2v6h-6",
  copy: "M9 9h12v12H9z M15 9V3H3v12h6",
  send: "m22 2-7 20-4-9-9-4 20-7z M22 2 11 13",
  trash: "M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7 M14 10v7",
  bolt: "m13 2-9 12h7l-1 8 10-12h-7z",
  clock: "M12 7v5l3 2 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0",
  shield: "m12 2 9 4v6c0 5-9 10-9 10S3 17 3 12V6l9-4z m-4 10 3 3 5-6",
  plus: "M12 4v16 M4 12h16",
  file: "M14 2H4v20h16V8l-6-6z M14 2v6h6 M8 13h8 M8 17h6",
  menu: "M4 6h16 M4 12h16 M4 18h16",
  activity: "M2 12h5l3-9 4 18 3-9h5",
  terminal: "m4 6 6 6-6 6 M13 18h7",
  chevron: "m9 5 7 7-7 7",
  info: "M12 11v6 M12 7h.01 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0",
};
export function icon(name, size = 18) {
  return `<svg width="${Number(size)}" height="${Number(size)}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name] || paths.info}"/></svg>`;
}
export function button(label, action, style = "", glyph = "") {
  return `<button type="button" class="btn ${e(style)}" data-action="${e(action)}">${glyph ? icon(glyph) : ""}${e(label)}</button>`;
}
export function empty(title, subtitle = "", glyph = "inbox") {
  return `<div class="empty"><span class="empty-icon">${icon(glyph, 28)}</span><h3>${e(title)}</h3><p>${e(subtitle)}</p></div>`;
}
export function heading(eyebrow, title, subtitle, extra = "") {
  return `<div class="page-heading"><div><div class="eyebrow">${e(eyebrow)}</div><h1>${e(title)}</h1><p>${e(subtitle)}</p></div>${extra}</div>`;
}
export const statuses = {
  all: "全部",
  pending: "待处理",
  generated: "待处理",
  needs_context: "待补充",
  blocked: "已拦截",
  error: "异常",
  sent: "已发送",
  handled: "已处理",
};
export function badge(status, label) {
  const tone =
    {
      sent: "jade",
      pending: "sky",
      generated: "sky",
      needs_context: "amber",
      blocked: "rose",
      error: "rose",
      handled: "slate",
      auto: "jade",
      draft: "indigo",
      ignore: "slate",
    }[status] || "slate";
  return `<span class="badge ${tone}">${e(label || statuses[status] || status || "待处理")}</span>`;
}
export function avatar(name) {
  return `<span class="avatar">${e([...String(name || "?")][0])}</span>`;
}
export function options(contacts, selected = "", clear = "选择联系人") {
  return (
    `<option value="">${e(clear)}</option>` +
    contacts
      .map(
        (c) =>
          `<option value="${e(c.id)}" ${String(c.id) === String(selected) ? "selected" : ""}>${e(c.name || c.id)}</option>`,
      )
      .join("")
  );
}
export function field(label, name, value = "", type = "text", attrs = "") {
  return `<label class="field"><span>${e(label)}</span><input type="${e(type)}" name="${e(name)}" value="${e(value)}" ${attrs}></label>`;
}
export function prose(value) {
  // Deliberately render model Markdown as plain text; no unsafe Markdown/HTML engine.
  return `<div class="prose">${e(asText(value))}</div>`;
}

// Use the backend task snapshot on reload, and live stage events between snapshots.
export function watchProfile(root, ctx, operation, currentId = () => null) {
  function paint() {
    const area = $("[data-profile-progress]", root);
    if (!area) return;
    const id = currentId();
    const task = [...ctx.state.tasks].reverse().find(
      (t) => t.operation === operation && (!id || t.friend_id === id),
    );
    const busy = task && ["running", "stopping"].includes(task.status);
    for (const control of root.querySelectorAll("[data-action=generate],[data-action=local]"))
      control.disabled = Boolean(busy);
    if (!task) {
      area.innerHTML = "";
      return;
    }
    if (busy) {
      const start = Date.parse(task.started_at);
        const elapsed = Number.isFinite(start) ? Math.max(0, Math.floor((Date.now() - start) / 1000)) : 0;
      const text = task.status === "stopping" ? "正在停止" : (task.stage_text || "准备读取聊天记录");
      area.innerHTML = `<div class="profile-progress"><div class="between wrap"><b>${e(text)}</b>
          <span class="small muted" data-elapsed-start="${start}">已用 ${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒</span></div>
        <div class="bar-track indeterminate"><i style="width:40%"></i></div>
        <div class="between wrap"><span class="small muted">可切换页面，完成后会通知你。</span>
        ${task.status === "running" ? button("停止生成", "stop-profile", "tiny ghost") : ""}</div></div>`;
    } else if (task.error || ["cancelled","interrupted","failed"].includes(task.status)) {
      area.innerHTML = `<div class="banner" role="alert">${e(task.error || "上次画像生成已停止")} · ${e(time(task.finished_at))}</div>`;
    } else {
      area.innerHTML = "";
    }
  }
  bind(root, {"stop-profile": async () => {
    const job = list(ctx.state.active).find((t) => t?.slot === "job");
    if (job?.operation !== operation || (currentId() && job.friend_id !== currentId())) return;
    await post("/api/tasks/stop", {slot:"job",task_id:job.id});
    await ctx.refresh();
  }});
  for (const type of ["shared", "stage", "task_updated"]) ctx.on(type, paint);
  const timer = setInterval(() => {
      const clock = $("[data-elapsed-start]", root);
      if (!clock) return;
      const elapsed = Math.max(0, Math.floor((Date.now() - Number(clock.dataset.elapsedStart)) / 1000));
      if (Number.isFinite(elapsed)) clock.textContent = `已用 ${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒`;
  }, 1000);
  ctx.signal.addEventListener("abort", () => clearInterval(timer));
  return paint;
}
export function timings(values = {}) {
  const entries = Object.entries(values).filter(
    ([, v]) => Number.isFinite(Number(v)) && Number(v) >= 0,
  );
  const max = Math.max(1, ...entries.map(([, v]) => Number(v)));
  return entries.length
    ? `<div class="timings">${entries.map(([k, v]) => `<div class="timing"><span>${e(k)}</span><div class="bar-track"><i style="width:${Math.max(1, (Number(v) / max) * 100)}%"></i></div><b>${e(ms(v))}</b></div>`).join("")}</div>`
    : '<p class="muted">暂无耗时数据</p>';
}
export async function api(
  url,
  { method = "GET", body, signal, timeout = 45000 } = {},
) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, timeout);
  try {
    const response = await fetch(url, {
      method,
      credentials: "same-origin",
      cache: "no-store",
      signal: controller.signal,
      headers:
        body === undefined
          ? { Accept: "application/json" }
          : { Accept: "application/json", "Content-Type": "application/json" },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const text = await response.text();
    let data;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      throw new Error(`服务返回非 JSON 响应（${response.status}）`);
    }
    if (!response.ok || data.ok === false)
      throw new Error(
        asText(data.error || data.detail || `请求失败（${response.status}）`),
      );
    return data;
  } catch (error) {
    if (error.name === "AbortError" && !signal?.aborted)
      throw new Error("请求超时，请检查任务状态后再操作");
    if (error instanceof TypeError)
      throw new Error("无法连接本地服务，请确认服务已启动");
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}
export const post = (url, body = {}) =>
  api(url, { method: "POST", body, timeout: 120000 });
export const put = (url, body) => api(url, { method: "PUT", body });
export function toast(message, tone = "success") {
  const node = document.createElement("div");
  node.className = `toast ${tone === "error" ? "error" : ""}`;
  node.setAttribute("role", tone === "error" ? "alert" : "status");
  node.innerHTML = `${icon(tone === "error" ? "info" : "check")}<span>${e(message)}</span><button class="icon-btn" aria-label="关闭提示">${icon("close", 16)}</button>`;
  const stack = $("#toasts");
  stack.append(node);
  while (stack.children.length > (innerWidth < 720 ? 2 : 3))
    stack.firstElementChild.remove();
  $("button", node).onclick = () => node.remove();
  setTimeout(() => node.remove(), tone === "error" ? 12000 : 5000);
}
export async function run(buttonElement, operation, message) {
  if (buttonElement?.disabled) return;
  if (buttonElement) {
    buttonElement.disabled = true;
    buttonElement.classList.add("busy");
  }
  try {
    const result = await operation();
    if (message) toast(message);
    return result;
  } catch (error) {
    if (error.name !== "AbortError") toast(error.message, "error");
  } finally {
    if (buttonElement) {
      buttonElement.disabled = false;
      buttonElement.classList.remove("busy");
    }
  }
}
export function bind(root, handlers) {
  const listener = (event) => {
    const target = event.target.closest("[data-action]");
    if (target && root.contains(target) && handlers[target.dataset.action]) {
      event.preventDefault();
      run(target, () => handlers[target.dataset.action](target, event));
    }
  };
  root.addEventListener("click", listener);
  return () => root.removeEventListener("click", listener);
}
export function dialog(title, html, { drawer = false } = {}) {
  const previous = document.activeElement;
  const node = document.createElement("dialog");
  node.className = drawer ? "dialog drawer" : "dialog";
  node.innerHTML = `<div class="dialog-head"><h2>${e(title)}</h2><button class="icon-btn" data-close aria-label="关闭">${icon("close")}</button></div><div class="dialog-body">${html}</div>`;
  document.body.append(node);
  $("[data-close]", node).onclick = () => node.close();
  node.addEventListener("click", (event) => {
    if (
      event.target === node &&
      (event.clientX < node.getBoundingClientRect().left ||
        event.clientX > node.getBoundingClientRect().right ||
        event.clientY < node.getBoundingClientRect().top ||
        event.clientY > node.getBoundingClientRect().bottom)
    )
      node.close();
  });
  node.addEventListener(
    "close",
    () => {
      node.remove();
      if (previous?.isConnected) previous.focus();
    },
    { once: true },
  );
  node.showModal();
  return node;
}
export function confirm(
  title,
  message,
  { danger = false, label = "确认" } = {},
) {
  return new Promise((resolve) => {
    const node = dialog(
      title,
      `<p class="confirm-copy">${e(message)}</p><div class="actions end">${button("取消", "cancel")}${button(label, "confirm", danger ? "danger" : "primary")}</div>`,
    );
    let accepted = false;
    $('[data-action="cancel"]', node).onclick = () => node.close();
    $('[data-action="confirm"]', node).onclick = () => {
      accepted = true;
      node.close();
    };
    node.addEventListener("close", () => resolve(accepted), { once: true });
    $('[data-action="cancel"]', node).focus();
  });
}
export async function copy(text) {
  try {
    await navigator.clipboard.writeText(String(text));
    toast("已复制到剪贴板");
  } catch {
    const node = dialog(
      "复制回复",
      `<p class="muted">请按 Ctrl+A、Ctrl+C 复制。</p><textarea rows="8">${e(text)}</textarea>`,
    );
    $("textarea", node).select();
  }
}
/** Explicit reconnect with backoff. Mutations are never replayed after disconnect. */
export function connectEvents(onEvent, onConnection) {
  let source,
    timer,
    closed = false,
    attempts = 0;
  const open = () => {
    if (closed) return;
    source = new EventSource("/api/events");
    source.onopen = () => {
      attempts = 0;
      onConnection(true);
    };
    const receive = (event) => {
      try {
        const payload = JSON.parse(event.data);
        if (!payload.type && event.type !== "message")
          payload.type = event.type;
        onEvent(payload);
      } catch {
        /* ignore malformed frames, keep stream alive */
      }
    };
    source.onmessage = receive;
    for (const type of [
      "log",
      "stage",
      "stage_done",
      "agent_state",
      "heartbeat",
      "pipeline_stage",
      "reply_preview",
      "inbox_updated",
      "task_updated",
      "extract_result",
      "error",
    ])
      source.addEventListener(type, (event) => {
        if (event.data) receive(event);
      });
    source.onerror = () => {
      source.close();
      onConnection(false);
      timer = setTimeout(
        open,
        Math.min(15000, 1000 * 2 ** Math.min(attempts++, 4)),
      );
    };
  };
  open();
  return () => {
    closed = true;
    clearTimeout(timer);
    source?.close();
  };
}
