import {
  $,
  $$,
  e,
  api,
  post,
  pathId,
  heading,
  button,
  badge,
  avatar,
  options,
  time,
  empty,
  bind,
  toast,
  copy,
  confirm,
  asText,
  timings,
} from "../api.js";

export default async function inbox(root, ctx) {
  let status = "all",
    friend = ctx.params.get("friend_id") || "",
    items = [],
    counts = {},
    selected = ctx.params.get("id") || "",
    dirty = false,
    version = 0;
  root.innerHTML =
    heading("REPLY STUDIO", "回复收件箱", "把判断留给你，把起草交给助手。") +
    `<div class="toolbar"><div id="inbox-filters" class="pills"></div><div class="row"><select id="inbox-contact" aria-label="按联系人筛选">${options(ctx.state.contacts, "", "所有联系人")}</select>${button("清理已处理", "clear", "ghost", "trash")}</div></div><div class="card split"><aside class="master"><div id="inbox-list" class="master-list"></div></aside><section id="inbox-detail" class="detail"></section></div>`;
  const current = () => items.find((i) => String(i.id) === String(selected));
  function filters() {
    $("#inbox-filters", root).innerHTML = [
      ["all", "全部"],
      ["pending", "待处理"],
      ["needs_context", "待补充"],
      ["blocked", "已拦截"],
      ["sent", "已发送"],
      ["handled", "已处理"],
    ]
      .map(
        ([key, label]) =>
          `<button class="pill ${status === key ? "active" : ""}" data-action="filter" data-status="${key}" aria-pressed="${status === key}">${label}<small>${e(counts[key] ?? (key === "all" ? items.length : 0))}</small></button>`,
      )
      .join("");
  }
  function master() {
    $("#inbox-list", root).innerHTML = items.length
      ? items
          .map(
            (item) =>
              `<button class="list-item ${String(item.id) === String(selected) ? "active" : ""}" data-action="select" data-id="${e(item.id)}" aria-pressed="${String(item.id) === String(selected)}">${avatar(item.friend_name || item.name || item.friend_id)}<span class="grow"><span class="between"><b class="ellipsis">${e(item.friend_name || item.name || item.friend_id || "联系人")}</b>${badge(item.handled ? "handled" : item.status)}</span><span class="small muted">${e(time(item.created_at || item.time || item.ts))}</span><span class="preview">${e(item.incoming || item.message || "试写草稿")}</span></span></button>`,
          )
          .join("")
      : empty("暂无这类回复", "试试其他筛选条件，或启动预览监听。");
  }
  function detail() {
    const item = current();
    dirty = false;
    if (!item) {
      $("#inbox-detail", root).innerHTML = empty(
        "选择一条回复",
        "原消息、草稿和回复依据，会在这里展开。",
        "chat",
      );
      return;
    }
    const p = item.provenance || item;
    const t =
      item.timings_ms || item.timings || item.performance || p.timings || {};
    $("#inbox-detail", root).innerHTML =
      `<div class="detail-header"><div class="row">${avatar(item.friend_name || item.friend_id)}<div><h2>${e(item.friend_name || item.name || item.friend_id)}</h2><p class="small muted">${e(time(item.created_at || item.time))}</p></div></div>${badge(item.handled ? "handled" : item.status)}</div><div class="message-label">收到的消息</div><div class="incoming">${e(item.incoming || item.message || "未提供原始消息")}</div>${item.needs_context || item.status === "needs_context" ? `<div class="banner"><b>需要你补充上下文</b><br>${e(item.clarification || "请填写下方指导，再重新生成。")}</div>` : ""}${["blocked", "error"].includes(item.status) ? `<div class="banner rose"><b>本条回复未发送</b><br>${e(item.guard_reason || item.block_reason || item.reason || item.error || "安全守卫已拦截，请核对内容与策略。")}</div>` : ""}<div class="spacer"></div><label class="field" style="margin-bottom:0"><span class="between">回复草稿 <small id="save-hint">可直接编辑后发送</small></span><textarea id="reply-text" class="reply-editor" rows="5" placeholder="在这里写下你的回复…">${e(item.reply || "")}</textarea></label><div id="reply-count" class="counter"></div>${item.alternative ? `<button class="alternative" data-action="alternative"><span>采用备选回复 ↗</span><p>${e(item.alternative)}</p></button>` : ""}<div class="actions">${button(item.status === "sent" ? "已发送到微信" : "一键发送到微信", "send", "primary", "send")}${button("复制回复", "copy", "", "copy")}${button("保存草稿", "save", "ghost")}${button("标为已处理", "handled", "ghost", "check")}${button("删除", "delete", "ghost danger-ghost", "trash")}</div><div class="divider"></div><label class="field"><span>给重新生成一点指导 <small>可留空</small></span><input id="regenerate-note" placeholder="例如：更简短一些，语气轻松一点" value=""></label><div class="between">${button("重新生成", "regenerate", "", "refresh")}<span class="small muted">原消息和已有上下文会保留</span></div><details class="details"><summary>回复依据与性能面板</summary><dl class="provenance">${[
        ["长期记忆", p.memories_used],
        ["知识片段", p.knowledge_used],
        ["策略动作", p.policy_action],
        ["使用模型", p.model_used],
      ]
        .map(
          ([label, value]) =>
            `<dt>${label}</dt><dd>${e(asText(value ?? "未提供"))}</dd>`,
        )
        .join(
          "",
        )}</dl>${timings({ prompt_ms: t.prompt_ms ?? item.prompt_ms, llm_ms: t.llm_ms ?? item.llm_ms, send_ms: t.send_ms ?? item.send_ms })}</details>`;
    if (item.status === "sent") $('[data-action="send"]', root).disabled = true;
    $("#reply-text", root).addEventListener("input", () => {
      dirty = true;
      $("#save-hint", root).textContent = "尚未保存";
      counter();
    });
    counter();
  }
  function counter() {
    const value = $("#reply-text", root)?.value || "";
    const count = [...value].length;
    const node = $("#reply-count", root);
    if (node) {
      node.textContent = `${count} / 120`;
      node.classList.toggle("rose-text", count > 120);
    }
  }
  async function mayLeave() {
    return (
      !dirty ||
      (await confirm(
        "离开未保存的草稿？",
        "这条回复有尚未保存的修改。继续切换将放弃这些修改。",
        { label: "放弃修改" },
      ))
    );
  }
  async function load(preserve = false) {
    const previousItem = current();
    const previousSelection = selected;
    const token = ++version;
    const data = await ctx.request(
      `/api/inbox?${new URLSearchParams({ status, friend_id: friend })}`,
    );
    if (!ctx.alive() || token !== version) return;
    items = (data.items || [])
      .slice()
      .sort((a, b) =>
        String(b.created_at || b.time || "").localeCompare(
          String(a.created_at || a.time || ""),
        ),
      );
    counts = data.counts || {};
    if (preserve && previousItem && !current()) {
      items.unshift(previousItem);
      selected = previousSelection;
    }
    if (!current()) selected = String(items[0]?.id || "");
    filters();
    master();
    if (!preserve) detail();
    // Counts here may be contact-filtered. The global badge is owned by bootstrap.
  }
  const endpoint = () => `/api/inbox/${pathId(current().id)}`;
  const refresh = async () => {
    dirty = false;
    await load();
    ctx.refresh().catch(() => {});
  };
  async function patch(body) {
    await api(endpoint(), { method: "PATCH", body });
    Object.assign(current(), body);
    dirty = false;
    master();
    detail();
    ctx.refresh().catch(() => {});
  }
  bind(root, {
    filter: async (b) => {
      if (await mayLeave()) {
        status = b.dataset.status;
        selected = "";
        dirty = false;
        await load();
      }
    },
    select: async (b) => {
      if (String(selected) !== b.dataset.id && (await mayLeave())) {
        selected = b.dataset.id;
        master();
        detail();
      }
    },
    clear: async () => {
      if (
        !(await confirm(
          "清理已处理回复？",
          "将删除已处理的收件箱条目。聊天历史不受影响。",
          { danger: true, label: "清理" },
        ))
      )
        return;
      await post("/api/inbox/clear-handled");
      await refresh();
      toast("已清理已处理回复");
    },
    alternative: () => {
      const editor = $("#reply-text", root);
      editor.value = current().alternative;
      editor.dispatchEvent(new Event("input"));
      editor.focus();
    },
    copy: () => copy($("#reply-text", root).value),
    save: async () => {
      await patch({ reply: $("#reply-text", root).value });
      toast("草稿已保存");
    },
    handled: async () => {
      await patch({
        handled: true,
        status: "handled",
        reply: $("#reply-text", root).value,
      });
      await refresh();
      toast("已标为处理完成");
    },
    delete: async () => {
      if (
        await confirm("删除这条回复？", "删除后无法在收件箱恢复。", {
          danger: true,
          label: "删除",
        })
      ) {
        await api(endpoint(), { method: "DELETE" });
        await refresh();
      }
    },
    send: async () => {
      const text = $("#reply-text", root).value.trim();
      if (!text) throw new Error("请先填写回复");
      if (
        !(await confirm(
          "发送到微信",
          `发送给 ${current().friend_name || current().friend_id}：\n\n${text}`,
          { label: "确认发送" },
        ))
      )
        return;
      await post(`${endpoint()}/send`, { text });
      await refresh();
      toast("回复已发送");
    },
    regenerate: async () => {
      const note = $("#regenerate-note", root).value;
      const result = await post(`${endpoint()}/regenerate`, { note });
      if (result.item) Object.assign(current(), result.item);
      await refresh();
      toast("已重新生成回复");
    },
  });
  $("#inbox-contact", root).onchange = async (event) => {
    const value = event.target.value;
    if (!(await mayLeave())) {
      event.target.value = friend;
      return;
    }
    friend = value;
    dirty = false;
    try {
      await load();
    } catch (error) {
      toast(error.message, "error");
    }
  };
  let timer;
  ctx.on("inbox_updated", () => {
    clearTimeout(timer);
    timer = setTimeout(
      () =>
        load(dirty || root.contains(document.activeElement)).catch(() => {}),
      200,
    );
  });
  ctx.signal.addEventListener("abort", () => clearTimeout(timer));
  $("#inbox-contact", root).value = friend;
  await load();
}
