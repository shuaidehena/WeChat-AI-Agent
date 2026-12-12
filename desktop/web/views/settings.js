import {
  $,
  $$,
  e,
  api,
  post,
  put,
  icon,
  heading,
  button,
  field,
  badge,
  ms,
  time,
  number,
  empty,
  bind,
  toast,
  run,
  confirm,
  list,
  asText,
  taskLabel,
} from "../api.js";

const routeNames = {
  chat: "聊天回复",
  memory: "记忆提取",
  profile: "好友画像",
};
export default async function settings(root, ctx) {
  let data = await ctx.request("/api/settings"),
    tab = ctx.params.get("tab") || "models",
    tasks = ctx.state.tasks,
    expanded = new Set(),
    blacklist = [...(data.policy?.blacklist || [])];
  let level = "all",
    keyword = "",
    autoscroll = true;
  root.innerHTML =
    heading(
      "CONTROL & OBSERVABILITY",
      "细节可控，运行可见。",
      "配置模型与回复边界，追踪每一次任务的实际表现。",
    ) +
    `<nav class="tabs settings-tabs">${[
      ["models", "模型与连接"],
      ["policy", "自动回复策略与微信"],
      ["tasks", "任务历史与实时日志"],
    ]
      .map(
        ([key, label]) =>
          `<button class="tab ${tab === key ? "active" : ""}" data-action="tab" data-tab="${key}">${label}</button>`,
      )
      .join("")}</nav><div id="settings-body"></div>`;
  function render() {
    $$(".settings-tabs .tab", root).forEach((b) =>
      b.classList.toggle("active", b.dataset.tab === tab),
    );
    const body = $("#settings-body", root);
    if (tab === "models") models(body);
    else if (tab === "policy") policy(body);
    else taskView(body);
  }
  function models(body) {
    const providers = Array.isArray(data.providers)
      ? data.providers
      : Object.keys(data.providers || {});
    body.innerHTML = `<div class="model-grid">${Object.entries(routeNames)
      .map(([task, label]) => {
        const m = data.models?.[task] || {};
        return `<section class="card model-card"><form class="card-body" data-model="${task}"><div class="route-heading"><div class="between"><span class="model-icon">${icon("bolt", 21)}</span><div class="chips">${badge(m.has_key ? "sent" : "needs_context", m.has_key ? "密钥已配置" : "未配置密钥")}${m.env_override ? badge("draft", "环境变量覆盖") : ""}</div></div><h2>${label}</h2><p class="card-subtitle">${task === "chat" ? "贴近本人风格的自然表达" : task === "memory" ? "从对话中提炼长期记忆" : "理解人物、关系与互动方式"}</p><div class="spacer"></div></div><label class="field"><span>服务商</span><select name="provider">${[...new Set([m.provider || "deepseek", ...providers, ...(!providers.length ? ["qwen", "deepseek", "moonshot", "glm"] : [])])].map((p) => `<option value="${e(typeof p === "string" ? p : p.id)}" ${m.provider === (typeof p === "string" ? p : p.id) ? "selected" : ""}>${e(typeof p === "string" ? p : p.name || p.id)}</option>`).join("")}</select></label>${field("模型名称", "model", m.model || "")}${field("Base URL", "base_url", m.base_url || "", "url")}${field("Temperature", "temperature", m.temperature ?? 0.7, "number", 'min="0" max="2" step="0.05"')}${field("最大输出 tokens", "max_tokens", m.max_tokens ?? 1024, "number", 'min="1" step="1"')}${task === "profile" ? field("单批超时（秒）", "timeout", m.timeout || 30, "number", 'min="1" max="300" step="1"') : ""}<label class="field"><span>新 API Key</span><input type="password" name="api_key" autocomplete="new-password" placeholder="留空保留原值"><small>旧密钥不回显；环境变量优先。</small></label><div class="route-actions"><div class="actions"><button type="submit" class="btn primary">保存配置</button><button type="button" class="btn" data-action="ping" data-task="${task}">${icon("activity", 15)}测试连接</button></div><div id="ping-${task}" class="test-result" aria-live="polite"></div></div></form></section>`;
      })
      .join(
        "",
      )}</div><p class="small muted" style="margin-top:18px">测试连接使用已保存的配置。配置变更对后续启动的任务生效。</p>`;
    $$("[data-model]", body).forEach((form) => {
      form.onsubmit = (event) => {
        event.preventDefault();
        run($('[type="submit"]', form), async () => {
          const values = Object.fromEntries(
            [...new FormData(form)].map(([k, v]) => [
              `LLM_${form.dataset.model.toUpperCase()}_${k.toUpperCase()}`,
              v,
            ]),
          );
          await put("/api/settings/models", { values });
          $('[name="api_key"]', form).value = "";
          toast("模型配置已保存");
          data = await ctx.request("/api/settings");
          ctx.refresh().catch(() => {});
        });
      };
    });
  }
  function paintBlacklist() {
    const target = $("#blacklist-chips", root);
    if (target)
      target.innerHTML =
        blacklist
          .map(
            (name, i) =>
              `<span class="chip">${e(name)}<button class="icon-btn" style="height:16px;width:16px" type="button" data-action="remove-blacklist" data-index="${i}" aria-label="移除 ${e(name)}">${icon("close", 12)}</button></span>`,
          )
          .join("") || '<span class="small muted">暂无黑名单</span>';
  }
  function policy(body) {
    const p = data.policy || {},
      quiet = p.quiet_hours || {},
      local = data.local || {};
    body.innerHTML = `<div class="grid-2"><section class="card"><div class="card-header"><h2>自动回复边界</h2>${icon("shield", 19)}</div><form id="global-policy" class="card-body">${field("发送前缀（留空为自然回复）", "outgoing_prefix", p.outgoing_prefix ?? "[自动回复]:")}${field("连发合并等待（秒）", "debounce_seconds", p.debounce_seconds ?? 0.8, "number", 'min="0" step="0.1"')}<div class="field-grid"><label class="field"><span>全局默认模式</span><select name="default_mode">${modeOptions(p.default_mode || "inherit")}</select></label><label class="field"><span>群聊默认模式</span><select name="group_default_mode">${modeOptions(p.group_default_mode || "draft")}</select></label></div><label class="check-label" style="margin-bottom:14px"><input type="checkbox" name="quiet_enabled" ${quiet.enabled ? "checked" : ""}>启用免打扰时段</label><div class="field-grid">${field("开始时间", "quiet_start", quiet.start || "23:00", "time", "required")}${field("结束时间", "quiet_end", quiet.end || "07:00", "time", "required")}</div><p class="small muted">免打扰时段内，自动发送降为草稿，等待你确认。</p><div class="divider"></div><h3>全局黑名单</h3><div id="blacklist-chips" class="chips" style="margin:12px 0"></div><div class="row"><input id="blacklist-input" placeholder="输入联系人名称或 ID" aria-label="添加黑名单">${button("添加", "add-blacklist", "", "plus")}</div><div class="spacer"></div><button class="btn primary" type="submit">保存回复策略</button></form></section><div class="stack"><section class="card"><div class="card-header"><h2>本机微信</h2>${icon("chat", 19)}</div><form id="local-settings" class="card-body">${field("微信账号目录", "account_dir", local.account_dir || "")}${field("轮询间隔（秒）", "interval", local.interval ?? 2, "number", 'min="0.2" max="3600" step="0.1" required')}<p class="small muted" style="margin-bottom:16px">多账号时指定包含 Msg/MicroMsg.db 的账号目录。</p><button class="btn" type="submit">保存本机设置</button></form></section><section class="card"><div class="card-header"><h2>聊天区域校准</h2>${icon("grid", 19)}</div><div class="card-body"><div id="calibration-state"></div><p class="small muted" style="margin:14px 0">微信窗口尺寸或缩放变化后，请重新框选聊天区域。</p><div class="actions">${button("打开区域校准", "calibrate", "primary", "grid")}${button("刷新状态", "health", "", "refresh")}</div></div></section></div></div>`;
    paintBlacklist();
    paintCalibration();
    $("#global-policy", body).onsubmit = (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      run($('[type="submit"]', form), async () => {
        const v = Object.fromEntries(new FormData(form));
        const fresh = await ctx.request("/api/settings");
        const updated = {
          ...(fresh.policy || {}),
          outgoing_prefix: v.outgoing_prefix,
          debounce_seconds: Number(v.debounce_seconds),
          default_mode: v.default_mode,
          group_default_mode: v.group_default_mode,
          quiet_hours: {
            enabled: !!v.quiet_enabled,
            start: v.quiet_start,
            end: v.quiet_end,
          },
          blacklist: [...blacklist],
        };
        await put("/api/settings/policy", { policy: updated });
        data.policy = updated;
        ctx.state.policy = updated;
        toast("回复策略已保存");
      });
    };
    $("#local-settings", body).onsubmit = (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      run($('[type="submit"]', form), async () => {
        const values = Object.fromEntries(new FormData(form));
        values.interval = Number(values.interval);
        await put("/api/settings/local", values);
        data.local = values;
        ctx.state.preferences = values;
        toast("本机设置已保存");
      });
    };
    $("#blacklist-input", body).onkeydown = (event) => {
      if (event.key === "Enter" && !event.isComposing) {
        event.preventDefault();
        addBlacklist();
      }
    };
  }
  function modeOptions(selected) {
    return [
      ["inherit", "跟随运行模式"],
      ["auto", "自动发送"],
      ["draft", "仅生成草稿"],
      ["ignore", "忽略不回"],
    ]
      .map(
        ([value, label]) =>
          `<option value="${value}" ${selected === value ? "selected" : ""}>${label}</option>`,
      )
      .join("");
  }
  function paintCalibration() {
    const target = $("#calibration-state", root);
    if (!target) return;
    const w = ctx.state.health.wechat || {},
      c = w.calibration || ctx.state.health.calibration || {};
    target.innerHTML = `<div class="health-row"><span>微信窗口</span>${badge(w.running ? "sent" : "needs_context", w.running ? "已连接" : "未连接")}</div><div class="health-row"><span>校准尺寸</span>${badge(c.exists && c.size_matches ? "sent" : "needs_context", c.exists ? (c.size_matches ? "尺寸匹配" : "需要重新校准") : "尚未校准")}</div>${w.error ? `<p class="small rose-text">${e(w.error)}</p>` : ""}<p class="small muted" style="margin-top:12px">${e(c.saved_window_size ? `已保存尺寸：${asText(c.saved_window_size)}` : "")}</p>`;
  }
  function addBlacklist() {
    const input = $("#blacklist-input", root),
      name = input.value.trim();
    if (name && !blacklist.includes(name)) {
      blacklist.push(name);
      paintBlacklist();
    }
    input.value = "";
    input.focus();
  }
  function waterfall(task) {
    const stages = list(task.stages);
    if (!stages.length)
      return '<p class="muted small">此任务尚未记录阶段耗时。</p>';
    let cursor = 0;
    const rows = stages.map((s) => {
      const duration = Math.max(
        0,
        Number(s.seconds ?? (s.elapsed_ms ?? s.duration_ms ?? 0) / 1000),
      );
      const start = Number.isFinite(Number(s.offset_seconds))
        ? Number(s.offset_seconds)
        : cursor;
      cursor = Math.max(cursor, start + duration);
      return { label: s.text || s.stage || s.name || "阶段", duration, start };
    });
    return `<div class="waterfall">${rows.map((s) => `<div class="waterfall-row"><span>${e(s.label)}</span><div class="waterfall-track"><i class="waterfall-bar" style="left:${(s.start / Math.max(cursor, 1)) * 100}%;width:${(s.duration / Math.max(cursor, 1)) * 100}%"></i></div><span class="muted">${s.duration.toFixed(2)} s</span></div>`).join("")}</div>`;
  }
  function paintTasks() {
    const target = $("#task-history", root);
    if (!target) return;
    target.innerHTML = tasks.length
      ? `<div class="table-scroll"><table class="task-table"><thead><tr><th>任务 / 开始时间</th><th>状态</th><th>总耗时</th><th>控制</th></tr></thead><tbody>${[
          ...tasks,
        ]
          .reverse()
          .map((task, i) => {
            const id = String(task.id ?? i),
              running = /running|stopping|运行/.test(task.status || "");
            const statusName =
              {
                running: "运行中",
                stopping: "正在停止",
                completed: "已完成",
                success: "已完成",
                succeeded: "已完成",
                failed: "失败",
                stopped: "已停止",
                interrupted: "已中断",
              }[task.status] || task.status;
            return `<tr class="task-row" data-action="expand-task" data-id="${e(id)}" tabindex="0" aria-expanded="${expanded.has(id)}"><td><b>${e(taskLabel(task))}</b>${task.error || running && task.stage_text ? `<div class="small ${task.error ? "amber-text" : "muted"}">${e(task.error || task.stage_text)}</div>` : ""}<div class="small muted">${e(time(task.started_at || task.time))}</div></td><td>${badge(/fail|失败/.test(task.status) ? "blocked" : running ? "pending" : "handled", statusName)}</td><td>${e(Number(task.seconds ?? task.duration_seconds ?? task.worker_seconds ?? (task.started_at && task.finished_at ? Math.max(0, (new Date(task.finished_at) - new Date(task.started_at)) / 1000) : 0)).toFixed(2))} s</td><td>${running ? `<button class="btn tiny" data-action="stop-task" data-slot="${e(task.slot || "job")}">停止</button> <button class="btn tiny danger-ghost" data-action="force-task" data-slot="${e(task.slot || "job")}">强制</button>` : "—"}</td></tr>${expanded.has(id) ? `<tr><td colspan="4">${waterfall(task)}</td></tr>` : ""}`;
          })
          .join("")}</tbody></table></div>`
      : empty(
          "还没有任务记录",
          "启动提取、画像或助手后，可以在这里查看全过程。",
          "activity",
        );
    $$(".task-row", target).forEach(
      (row) =>
        (row.onkeydown = (event) => {
          if (event.target === row && ["Enter", " "].includes(event.key)) {
            event.preventDefault();
            row.click();
          }
        }),
    );
  }
  function logEntry(entry) {
    if (typeof entry === "string") return { text: entry, level: "info" };
    const d = entry.data || entry;
    return {
      text: asText(d.text || d.message || d.error || d.line || ""),
      level: String(
        d.level || (entry.type === "error" ? "error" : "info"),
      ).toLowerCase(),
      ts: entry.ts || d.ts || d.time,
    };
  }
  function paintLogs() {
    const target = $("#live-terminal", root);
    if (!target) return;
    const scroll = target.scrollTop;
    const logs = ctx.state.logs
      .map(logEntry)
      .filter(
        (l) =>
          (level === "all" || l.level === level) &&
          l.text.toLowerCase().includes(keyword.toLowerCase()),
      );
    target.innerHTML = logs.length
      ? logs
          .map(
            (l) =>
              `<div class="log-line ${l.level === "error" ? "error" : l.level === "warning" || l.level === "warn" ? "warning" : ""}"><span class="log-time">${e(l.ts ? time(l.ts) : "")}</span><span class="log-level">${e(l.level.toUpperCase())}</span><span class="log-message">${e(l.text)}</span></div>`,
          )
          .join("")
      : '<span class="log-time">等待日志输出…</span>';
    target.scrollTop = autoscroll ? target.scrollHeight : scroll;
    $("#log-count", root).textContent = `${logs.length} 行`;
  }
  function taskView(body) {
    body.innerHTML = `<section class="card"><div class="card-header"><div><h2>任务历史</h2><p class="card-subtitle">点击任务展开阶段耗时瀑布图</p></div>${button("刷新", "refresh-tasks", "ghost tiny", "refresh")}</div><div class="spacer"></div><div id="task-history"></div></section><div class="spacer"></div><section class="terminal-card"><div class="terminal-head"><div class="row">${icon("terminal", 17)}<b>实时终端</b><span id="log-count" class="small"></span></div><div class="actions"><select id="log-level" aria-label="日志级别"><option value="all">全部级别</option><option value="info">INFO</option><option value="warning">WARNING</option><option value="error">ERROR</option><option value="debug">DEBUG</option></select><input id="log-keyword" placeholder="过滤日志…" aria-label="日志关键词"><label class="check-label"><input id="log-autoscroll" type="checkbox" ${autoscroll ? "checked" : ""}>自动滚动</label>${button("清空", "clear-logs", "tiny")}</div></div><div id="live-terminal" class="terminal" role="log" aria-label="实时运行日志" aria-live="off" tabindex="0"></div></section>`;
    $("#log-level", body).value = level;
    $("#log-keyword", body).value = keyword;
    $("#log-level", body).onchange = (event) => {
      level = event.target.value;
      paintLogs();
    };
    $("#log-keyword", body).oninput = (event) => {
      keyword = event.target.value;
      paintLogs();
    };
    $("#log-autoscroll", body).onchange = (event) => {
      autoscroll = event.target.checked;
      paintLogs();
    };
    paintTasks();
    paintLogs();
  }
  bind(root, {
    tab: (b) => {
      tab = b.dataset.tab;
      render();
    },
    ping: async (b) => {
      const out = $(`#ping-${b.dataset.task}`, root);
      out.className = "test-result muted";
      out.textContent = "正在连接已保存的模型…";
      try {
        const r = await post("/api/health/test-llm", { task: b.dataset.task });
        out.className = "test-result jade-text";
        out.textContent = `连接成功 · ${ms(r.latency_ms)} · ${r.model || ""}`;
      } catch (error) {
        out.className = "test-result rose-text";
        out.textContent = error.message;
        throw error;
      }
    },
    calibrate: async () => {
      await post("/api/calibrate");
      toast("已打开聊天区域校准");
    },
    health: async () => {
      ctx.state.health = await ctx.request("/api/health");
      paintCalibration();
    },
    "add-blacklist": addBlacklist,
    "remove-blacklist": (b) => {
      blacklist.splice(Number(b.dataset.index), 1);
      paintBlacklist();
    },
    "expand-task": (b) => {
      const id = b.dataset.id;
      if (expanded.has(id)) expanded.delete(id);
      else expanded.add(id);
      paintTasks();
    },
    "stop-task": async (b) => {
      await post("/api/tasks/stop", { slot: b.dataset.slot });
      toast("已请求停止任务");
    },
    "force-task": async (b) => {
      if (
        await confirm("强制结束任务？", "未完成的结果可能无法保存。", {
          danger: true,
          label: "强制结束",
        })
      ) {
        await post("/api/tasks/stop", { slot: b.dataset.slot, force: true });
        toast("已请求强制结束");
      }
    },
    "refresh-tasks": async () => {
      const r = await ctx.request("/api/tasks");
      tasks = list(r.tasks);
      paintTasks();
    },
    "clear-logs": () => {
      ctx.state.logs = [];
      paintLogs();
    },
  });
  ctx.on("shared", () => {
    tasks = ctx.state.tasks;
    if (tab === "tasks") paintTasks();
    if (tab === "policy") paintCalibration();
  });
  ctx.on("log", () => {
    if (tab === "tasks") paintLogs();
  });
  ctx.on("error", () => {
    if (tab === "tasks") paintLogs();
  });
  ctx.on("stage_done", () => {
    if (tab === "tasks") {
      for (const active of list(ctx.state.active)) {
        const item = tasks.find((t) => t.id === active?.id);
        if (item) Object.assign(item, active);
      }
      paintTasks();
    }
  });
  render();
}
