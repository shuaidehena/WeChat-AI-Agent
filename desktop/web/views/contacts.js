import {
  $,
  $$,
  e,
  api,
  post,
  put,
  pathId,
  heading,
  button,
  badge,
  avatar,
  field,
  time,
  number,
  empty,
  bind,
  toast,
  dialog,
  prose,
  asText,
  list,
  copy,
  confirm,
  run,
  watchProfile,
} from "../api.js";

const tabs = [
  ["history", "聊天记录"],
  ["meta", "关系与资料"],
  ["profile", "好友画像与证据"],
  ["memories", "向量记忆"],
  ["policy", "回复策略"],
  ["lab", "试写实验室"],
];
const modes = {
  inherit: "跟随全局",
  auto: "自动发送",
  draft: "仅生成草稿",
  ignore: "忽略不回",
};
export default async function contacts(root, ctx) {
  let all = ctx.state.contacts,
    selected = ctx.params.get("id") || all[0]?.id || "",
    tab = ctx.params.get("tab") || "history",
    page = 0,
    sequence = 0;
  let history = [],
    profile = {},
    memories = [];
  const filter = { keyword: "", sender: "全部", start: "", end: "" };
  root.innerHTML =
    heading(
      "PEOPLE & MEMORY",
      "联系人与记忆",
      "管理本地聊天记录，补充你们的关系，核对好友画像。",
      button("聊天记录回收站", "trash", "", "refresh"),
    ) +
    `<div class="card split contacts-split"><aside class="master"><div class="master-tools"><input id="contact-search" type="search" placeholder="搜索姓名、微信 ID…" aria-label="搜索联系人"><select id="contact-sort" aria-label="联系人排序"><option value="count">按消息数</option><option value="latest">按最近活跃</option><option value="name">按名称</option></select></div><div id="contact-list" class="master-list"></div></aside><section id="contact-detail"></section></div>`;
  const progress = watchProfile(root, ctx, "friend_profile", () => selected);
  const current = () => all.find((c) => String(c.id) === String(selected));
  const base = () => `/api/contacts/${pathId(selected)}`;
  function master() {
    const q = $("#contact-search", root).value.toLowerCase(),
      sort = $("#contact-sort", root).value;
    const filtered = all
      .filter((c) => `${c.name} ${c.id} ${c.wxid}`.toLowerCase().includes(q))
      .sort((a, b) =>
        sort === "count"
          ? (Number(b.count) || 0) - (Number(a.count) || 0)
          : sort === "latest"
            ? String(b.latest).localeCompare(String(a.latest))
            : String(a.name).localeCompare(String(b.name), "zh-CN"),
      );
    $("#contact-list", root).innerHTML = filtered.length
      ? filtered
          .map(
            (c) =>
              `<button class="list-item ${String(c.id) === String(selected) ? "active" : ""}" data-action="contact" data-id="${e(c.id)}">${avatar(c.name)}<span class="grow"><span class="between"><b class="ellipsis">${e(c.name)}</b>${c.duplicates?.length ? '<span class="badge amber">同一微信</span>' : ""}<span class="dot ${c.has_profile ? "good" : ""}" title="${c.has_profile ? "已有画像" : "尚无画像"}"></span></span><span class="between small muted" style="margin-top:7px"><span>${e(number(c.count))} 条消息</span>${badge(c.policy_mode, { auto: "自动", draft: "草稿", ignore: "忽略" }[c.policy_mode] || "跟随全局")}${c.pending_count ? '<i class="dot warn" title="有待处理回复"></i>' : ""}</span></span></button>`,
          )
          .join("")
      : empty("暂无联系人", "先提取一段聊天，建立你的联系人空间。", "users");
  }
  function shell() {
    const c = current();
    if (!c) {
      $("#contact-detail", root).innerHTML =
        empty("从一段对话开始", "在聊天提取页导入本机已有记录。", "users") +
        `<div class="actions end" style="padding:20px">${button("前往聊天提取", "extract", "primary", "download")}</div>`;
      return;
    }
    $("#contact-detail", root).innerHTML =
      `<div class="contact-title">${avatar(c.name)}<div class="grow"><h2>${e(c.name)}</h2><p>${e(c.relation || "联系人")} · ${e(number(c.count))} 条消息 · 最近活跃 ${e(c.latest || "—")}</p></div>${c.pending_count ? `<button class="btn tiny" data-action="inbox">${e(c.pending_count)} 条待办</button>` : ""}</div><nav class="tabs" aria-label="联系人工作区">${tabs.map(([key, label]) => `<button class="tab ${tab === key ? "active" : ""}" data-action="tab" data-tab="${key}" aria-current="${tab === key ? "page" : "false"}">${label}</button>`).join("")}</nav><div id="contact-body" class="tab-body"></div>`;
  }
  async function render() {
    const token = ++sequence;
    if (!current()) {
      shell();
      return;
    }
    shell();
    const body = $("#contact-body", root);
    body.innerHTML = '<div class="skeleton" style="height:260px"></div>';
    const url = base();
    let result;
    try {
      if (tab === "history")
        result = await ctx.request(
          `${url}/history?${new URLSearchParams({ ...filter, page: String(page), size: "100" })}`,
        );
      if (tab === "profile") result = await ctx.request(`${url}/profile`);
      if (tab === "memories")
        result = await ctx.request(`${url}/memories?q=&limit=50`);
      if (tab === "meta" || tab === "policy") result = await ctx.request(`${url}/${tab}`);
      if (token !== sequence || !ctx.alive()) return;
      if (tab === "history") paintHistory(body, result);
      if (tab === "profile") paintProfile(body, result);
      if (tab === "memories") paintMemories(body, result);
      if (tab === "meta") paintMeta(body, result);
      if (tab === "policy") paintPolicy(body, result);
      if (tab === "lab") paintLab(body);
    } catch (error) {
      if (token !== sequence || !ctx.alive()) return;
      body.innerHTML =
        empty("读取失败", error.message, "info") + button("重试", "reload");
    }
  }
  function paintHistory(body, data) {
    history = data.rows || [];
    const contact = current();
    const duplicates = contact.duplicates || [];
    body.innerHTML = `<div class="between wrap" style="margin-bottom:14px"><span class="small muted">本地记录 · ${e(contact.id)}${contact.wxid ? ` · ${e(contact.wxid)}` : ""}</span>${button("删除聊天记录", "delete-history", "tiny danger-ghost")}</div>
      ${duplicates.length ? `<div class="banner">以下记录的微信内部 ID 与当前联系人相同，可能是改备注前的副本。请先比较消息条数和最新时间。${duplicates.map(d=>`<div class="between wrap" style="margin-top:10px"><span>${e(d.name)} · ${e(d.count)} 条 · ${e(d.latest)}</span><button class="btn tiny" data-action="contact" data-id="${e(d.id)}">查看这份记录</button></div>`).join("")}</div>` : ""}
      <form id="history-filter" class="history-filter"><input name="keyword" placeholder="搜索消息内容" aria-label="搜索消息" value="${e(filter.keyword)}"><select name="sender" aria-label="发送方">${["全部", "我", "对方"].map((s) => `<option ${filter.sender === s ? "selected" : ""}>${s}</option>`).join("")}</select><input name="start" type="date" aria-label="起始日期" value="${e(filter.start)}"><input name="end" type="date" aria-label="结束日期" value="${e(filter.end)}"><button class="btn" type="submit">筛选</button></form><div class="between small muted" style="margin-bottom:14px"><span>按时间倒序 · 点击对方消息可回放对比</span><span>${e(number(data.total))} 条${data.invalid ? ` · ${e(data.invalid)} 条无效记录` : ""}</span></div><div class="timeline">${history.length ? history.map((r, i) => `<div class="message ${["me", "我"].includes(r.sender) ? "me" : ""}"><div class="message-meta">${e(r.sender)} · ${e(r.time)}</div>${["me", "我"].includes(r.sender) ? `<div class="bubble">${e(r.text)}</div>` : `<button class="bubble" data-action="replay" data-index="${i}" title="历史回放对比">${e(r.text)}</button>`}</div>`).join("") : empty("未找到匹配消息", "调整日期或关键词后重试。", "chat")}</div><div class="pagination"><button class="btn tiny" data-action="previous" ${page === 0 ? "disabled" : ""}>上一页</button><span>第 ${page + 1} / ${Math.max(1, Number(data.total_pages) || 1)} 页</span><button class="btn tiny" data-action="next" ${page + 1 >= Number(data.total_pages || 1) ? "disabled" : ""}>下一页</button></div>`;
    $("#history-filter", body).onsubmit = (event) => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(event.currentTarget));
      if (values.start && values.end && values.start > values.end) {
        toast("开始日期不能晚于结束日期", "error");
        return;
      }
      Object.assign(filter, values);
      page = 0;
      render();
    };
  }
  function claimEntries(p) {
    return Array.isArray(p.claims)
      ? p.claims
      : Object.entries(p.claims || {}).map(([statement, value]) =>
          typeof value === "object"
            ? { statement, ...value }
            : { statement, evidence: value },
        );
  }
  function evidenceFor(claim) {
    return list(claim.evidence || claim.sources || claim.evidence_ids)
      .map((ref) =>
        typeof ref === "object"
          ? ref
          : list(profile.evidence).find(
              (ev) => ev.id === ref || ev.source_id === ref,
            ),
      )
      .filter(Boolean);
  }
  function paintProfile(body, data) {
    profile = data;
    const c = current();
    const claims = claimEntries(data);
    body.innerHTML = `<div class="between wrap"><div><span class="badge indigo">画像 v${e(data.version || c.profile_version || "—")}</span><span class="badge amber" style="margin-left:6px">较画像新增 +${e(c.history_delta || 0)} 条</span><p class="small muted" style="margin-top:8px">更新于 ${e(data.updated_time || c.profile_updated || "尚未生成")}</p></div>${button(data.exists ? "重新分析全部记录" : "生成好友画像", "generate", "primary", "bolt")}</div><p class="small muted" style="margin-top:12px">将该联系人的全部有效聊天文本分批交给画像模型。可在「关系与资料」补充背景，生成后逐项核对证据。</p><div data-profile-progress role="status"></div><div class="divider"></div>${data.exists ? `<div class="profile-text">${prose(data.rendered || data.raw)}</div>` : empty("还没有这位好友的画像", "从已有历史生成画像，逐项核对结论与证据。", "user")}<div class="divider"></div><h3>证据核对与纠正</h3><p class="small muted">引用有出处，不代表每个推断都准确。你的纠正会用于后续回复。</p>${
      claims.length
        ? claims
            .map((claim, i) => {
              const statement =
                typeof claim === "string"
                  ? claim
                  : claim.statement || claim.text || claim.claim;
              const evidence =
                typeof claim === "object" ? evidenceFor(claim) : [];
              return `<details class="claim"><summary>${e(statement)}</summary>${evidence.length ? evidence.map((source, j) => `<div class="evidence"><span class="small muted">${e(source.sender || "")} · ${e(source.time || "")}</span><p>${e(source.quote || source.text || asText(source))}</p><button class="btn tiny" style="margin-top:8px" data-action="context" data-index="${i}" data-source-index="${j}">查看原话上下文</button></div>`).join("") : '<div class="evidence">暂无可定位的引用信息</div>'}<label class="field" style="margin-top:12px"><span>纠正说明（可选）</span><input data-claim-note="${i}" placeholder="补充准确的信息或当前情况" value="${e(data.reviews?.[statement]?.note || "")}"></label><div class="actions">${[
                ["认可", "认可"],
                ["不准确", "不准确"],
                ["已过时", "已过时"],
              ]
                .map(
                  ([status, label]) =>
                    `<button class="btn tiny" data-action="review" data-status="${status}" data-index="${i}">${label}</button>`,
                )
                .join(
                  "",
                )}<span class="small muted" data-review-status="${i}">${e(data.reviews?.[statement]?.status || claim.review_status || "")}</span></div></details>`;
            })
            .join("")
        : '<p class="muted small" style="margin-top:16px">暂无可核对的结论。</p>'
    }`;
    progress();
  }
  function memoryCards(body) {
    $("#memory-results", body).innerHTML = memories.length
      ? memories
          .map(
            (m, i) =>
              `<article class="memory-card"><div class="between"><div class="chips">${badge("draft", m.metadata?.type || "记忆")}${badge("handled", `重要性 ${m.metadata?.importance ?? "—"}`)}</div><button class="icon-btn" data-action="delete-memory" data-index="${i}" aria-label="删除记忆">${buttonIcon()}</button></div><p>${e(m.text)}</p><span class="small muted">${m.score != null ? `相关度 ${e(Number(m.score).toFixed(3))}` : e(m.metadata?.time || m.id)}</span></article>`,
          )
          .join("")
      : empty("没有匹配的长期记忆", "可输入关键词进行语义检索。", "book");
  }
  function buttonIcon() {
    return '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15"/></svg>';
  }
  function paintMemories(body, data) {
    memories = data.memories || [];
    body.innerHTML = `<form id="memory-search" class="row"><input name="q" placeholder="语义搜索：最近的计划、喜欢的事…" aria-label="语义搜索记忆"><button class="btn" type="submit">检索</button></form><div id="memory-results"></div>`;
    memoryCards(body);
    $("#memory-search", body).onsubmit = (event) => {
      event.preventDefault();
      run($("button", event.currentTarget), async () => {
        const q = new FormData(event.currentTarget).get("q");
        const id = selected;
        const r = await ctx.request(
          `${base()}/memories?${new URLSearchParams({ q, limit: "50" })}`,
        );
        if (id !== selected || tab !== "memories") return;
        memories = r.memories || [];
        memoryCards(body);
      });
    };
  }
  function paintMeta(body, meta) {
    const c = current(), endpoint = base();
    const notes = Array.isArray(meta.notes) ? meta.notes.join("\n") : meta.notes || "";
    body.innerHTML = `<form id="friend-meta">
      <h3>我和${e(c.name)}的关系</h3>
      <p class="small muted" style="margin:8px 0 20px">你填写的资料优先于模型推测。保存后会用于这位好友的后续回复、试写和下次画像分析，不会修改微信备注。</p>
      ${field("我们是什么关系", "relation", meta.relation || "", "text", 'maxlength="200" placeholder="例如 大学室友、同事、家人"')}
      ${field("标签（逗号分隔）", "tags", list(meta.tags).join("，"), "text", 'placeholder="例如 摄影、跑步、喜欢简短回复"')}
      <label class="field"><span>补充信息与相处边界</span>
        <textarea name="notes" rows="8" maxlength="10000" placeholder="可以写下称呼、重要经历、喜好和需要避开的话题。每行一条。">${e(notes)}</textarea>
      </label>
      <button class="btn primary" type="submit">保存关系与资料</button></form>`;
    $("#friend-meta", body).onsubmit = (event) => {
      event.preventDefault();
      const form = event.currentTarget, values = Object.fromEntries(new FormData(form));
      run($("button", form), async () => {
        const saved = await put(`${endpoint}/meta`, {
          relation: values.relation.trim(),
          tags: values.tags.split(/[,，]/).map((v) => v.trim()).filter(Boolean),
          notes: values.notes.split(/\r?\n/).map((v) => v.trim()).filter(Boolean),
        });
        if (current()?.id === c.id) {
          current().relation = saved.relation || "";
          const header = $(".contact-title p", root);
          if (header) header.textContent = `${saved.relation || "联系人"} · ${number(c.count)} 条消息 · 最近活跃 ${c.latest || "—"}`;
        }
        toast("关系与资料已保存");
        await ctx.refresh();
      });
    };
  }
  function paintPolicy(body, policy) {
    body.innerHTML = `<form id="contact-policy"><h3>这段对话，如何回应？</h3><div class="spacer"></div><div class="segmented">${Object.entries(
      modes,
    )
      .map(
        ([value, label]) =>
          `<label><input type="radio" name="mode" value="${value}" ${(policy.mode || "inherit") === value ? "checked" : ""}><span>${label}</span></label>`,
      )
      .join(
        "",
      )}</div><div class="field-grid">${field("回复冷却时间（秒）", "cooldown_seconds", policy.cooldown_seconds ?? 0, "number", 'min="0" step="1"')}</div><label class="field"><span>回复策略说明</span><textarea name="policy_notes" rows="2">${e(policy.notes || "")}</textarea></label><button class="btn primary" type="submit">保存回复策略</button></form>`;
    $("#contact-policy", body).onsubmit = (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const values = Object.fromEntries(new FormData(form));
      run($("button", form), async () => {
        const endpoint = base();
        await put(`${endpoint}/policy`, {
          mode: values.mode,
          cooldown_seconds: Number(values.cooldown_seconds),
          notes: values.policy_notes,
        });
        if (endpoint === base() && current()) current().policy_mode = values.mode;
        master();
        toast("回复策略已保存");
      });
    };
  }
  function paintLab(body) {
    body.innerHTML = `<div class="badge indigo">DRAFT LAB · 只生成，不发送</div><div class="spacer"></div><form id="draft-lab"><label class="field"><span>假设对方发来一条消息</span><textarea name="incoming" rows="4" required placeholder="例如：这周末有空吗？想找你聊聊。"></textarea></label>${field("这次聊天的目标（可选）", "goal", "")}<button class="btn primary" type="submit">生成试写回复</button></form><div id="lab-result"></div>`;
    $("#draft-lab", body).onsubmit = (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      run($("button", form), async () => {
        const r = await post(
          `${base()}/try-draft`,
          Object.fromEntries(new FormData(form)),
        );
        const d = r.draft || {};
        $("#lab-result", body).innerHTML =
          `<div class="divider"></div>${d.clarification ? `<div class="banner">待补充：${e(d.clarification)}</div>` : ""}<h3>推荐回复</h3><div class="incoming" style="margin-top:10px">${e(typeof d === "string" ? d : d.reply || "暂无推荐回复")}</div>${d.alternative ? `<div class="evidence">备选回复\n${e(d.alternative)}</div>` : ""}<div class="actions" style="margin-top:14px">${button("复制推荐", "copy-lab", "", "copy")}${r.inbox_item ? button("到收件箱继续编辑", "open-lab", "ghost", "arrow") : ""}</div>`;
        const reply = typeof d === "string" ? d : d.reply || "";
        $('[data-action="copy-lab"]', body).onclick = () => copy(reply);
        if (r.inbox_item)
          $('[data-action="open-lab"]', body).onclick = () =>
            ctx.navigate("inbox", { id: r.inbox_item.id });
      });
    };
  }
  async function reloadHistory(preferred = "") {
    await ctx.refresh();
    if (!ctx.alive()) return;
    selected = all.find((c) => c.id === preferred)?.id || all[0]?.id || "";
    tab = "history";
    page = 0;
    Object.assign(filter, { keyword: "", sender: "全部", start: "", end: "" });
    $("#contact-search", root).value = "";
    master();
    await render();
  }
  bind(root, {
    "delete-history": async () => {
      const c = current(), endpoint = base();
      if (!c || !(await confirm("将这份聊天记录移入回收站？",
        `将移走「${c.name}」的整份本地记录（${c.id}，最近消息 ${c.latest || "时间未知"}），包括筛选以外的消息。微信原始聊天、其他副本、已有画像、好友资料和记忆都会保留。可从回收站恢复。`,
        { danger: true, label: "移入回收站" }))) return;
      await api(`${endpoint}/history`, {method:"DELETE", body:{confirm_id:c.id, version:c.history_version}});
      toast("本地聊天记录已移入回收站");
      await reloadHistory(c.duplicates?.[0]?.id);
    },
    trash: async () => {
      const {items} = await ctx.request("/api/history-trash");
      const node = dialog("聊天记录回收站", items?.length ?
        `<p class="small muted">恢复会重新加入本地历史和后续画像分析。已有同名文件时不会覆盖。</p>` +
        items.map((item, i) => `<div class="recycled-history between wrap"><div><h3>${e(item.display_name)}</h3>
        <p class="small muted">${e(item.friend_id)} · ${item.message_count == null ? "条数未知" : e(number(item.message_count)) + " 条"} · ${e(time(item.deleted_at))}</p></div>
        <button class="btn tiny" data-action="restore-record" data-index="${i}">恢复记录</button></div>`).join("") :
        empty("回收站为空", "删除的本地聊天记录会保留在这里。"), {drawer:true});
      bind(node, {"restore-record": async (b) => {
        const item = items[Number(b.dataset.index)];
        await post(`/api/history-trash/${pathId(item.trash_id)}/restore`);
        node.close();
        toast("聊天记录已恢复");
        await reloadHistory(item.friend_id);
      }});
    },
    contact: async (b) => {
      selected = b.dataset.id;
      page = 0;
      master();
      await render();
    },
    tab: async (b) => {
      tab = b.dataset.tab;
      await render();
    },
    extract: () => ctx.navigate("extract"),
    inbox: () => ctx.navigate("inbox", { friend_id: selected }),
    reload: render,
    previous: async () => {
      page = Math.max(0, page - 1);
      await render();
    },
    next: async () => {
      page++;
      await render();
    },
    generate: async () => {
      await post(`${base()}/profile/generate`);
      toast("好友画像生成已启动");
      ctx.refresh().catch(() => {});
    },
    review: async (b) => {
      const claim = claimEntries(profile)[Number(b.dataset.index)];
      const statement =
        typeof claim === "string"
          ? claim
          : claim.statement || claim.text || claim.claim;
      await post(`${base()}/evidence/review`, {
        statement,
        status: b.dataset.status,
        note: $(`[data-claim-note="${Number(b.dataset.index)}"]`, root).value,
      });
      $(`[data-review-status="${Number(b.dataset.index)}"]`, root).textContent =
        `已记录：${b.textContent}`;
      toast("证据核对已保存");
    },
    context: async (b) => {
      const claim = claimEntries(profile)[Number(b.dataset.index)];
      const refs = list(claim.evidence || claim.sources || claim.evidence_ids);
      const records = refs
        .map((ref) =>
          typeof ref === "object"
            ? ref
            : list(profile.evidence).find(
                (ev) => ev.id === ref || ev.source_id === ref,
              ),
        )
        .filter(Boolean);
      const evidence = records[Number(b.dataset.sourceIndex) || 0] || claim;
      const d = await ctx.request(
        `${base()}/evidence/context?${new URLSearchParams({ source_id: evidence.source_id || "", time: evidence.time || "", quote: evidence.quote || evidence.text || "", sender: evidence.sender || "" })}`,
      );
      dialog(
        "原话与上下文",
        d.found
          ? list(d.context)
              .map(
                (r) =>
                  `<div class="evidence ${r.highlight ? "highlight" : ""}"><div class="small muted">${e(r.sender)} · ${e(r.time)}</div>${e(r.text)}</div>`,
              )
              .join("")
          : empty("未找到可核对的上下文", "此条证据可能缺少来源标识。"),
        { drawer: true },
      );
    },
    "delete-memory": async (b) => {
      const m = memories[Number(b.dataset.index)];
      if (
        await confirm("删除这条长期记忆？", m.text, {
          danger: true,
          label: "删除",
        })
      ) {
        await api(`${base()}/memories/${pathId(m.id)}`, { method: "DELETE" });
        memories = memories.filter((v) => v.id !== m.id);
        memoryCards($("#contact-body", root));
        toast("记忆已删除");
      }
    },
    replay: async (b) => {
      const row = history[Number(b.dataset.index)];
      const endpoint = base();
      const node = dialog(
        "历史回放对比",
        `<p class="small muted">两版画像分别生成草稿，并对照其后第一条本人消息。</p><div class="evidence">${e(row.text)}</div><div class="actions">${button("开始回放对比", "run-replay", "primary", "bolt")}</div><div id="replay-result"></div>`,
        { drawer: true },
      );
      bind(node, {
        "run-replay": async () => {
          const r = await post(`${endpoint}/replay`, {
            time: row.time,
            text: row.text,
          });
          $("#replay-result", node).innerHTML =
            `<div class="spacer"></div>${Object.entries(r.drafts || {})
              .map(
                ([version, draft]) =>
                  `<div class="result-card"><h3>${e(version)}</h3>${prose(draft.reply || draft.clarification || draft)}</div>`,
              )
              .join(
                "",
              )}<div class="result-card"><h3>实际回复</h3>${prose(r.actual?.text || r.actual || "未找到其后的本人回复")}</div>`;
        },
      });
    },
  });
  $("#contact-search", root).oninput = master;
  $("#contact-sort", root).onchange = master;
  ctx.on("shared", () => {
    all = ctx.state.contacts;
    master();
    if (!current() && all.length) {
      selected = all[0].id;
      render();
    }
  });
  ctx.on("task_updated", ({data}) => {
    const task = data.task;
    if (task?.operation === "friend_profile" && task.friend_id === selected &&
        task.status === "completed" && tab === "profile") render();
  });
  await render();
  master();
}
