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
  icon,
  badge,
  field,
  options,
  empty,
  bind,
  toast,
  confirm,
  run,
  asText,
  list,
} from "../api.js";

export default async function knowledge(root, ctx) {
  let data = await ctx.request("/api/knowledge"),
    documents = [],
    selected = "",
    isNew = false,
    dirty = false;
  const normalize = () => {
    documents = Array.isArray(data.documents)
      ? data.documents
      : Object.entries(data.documents || {}).map(([filename, value]) => ({
          filename,
          ...(typeof value === "string" ? { content: value } : value),
        }));
    documents = documents.map((d) =>
      typeof d === "string"
        ? { filename: d, content: "" }
        : { ...d, filename: d.filename || d.rel_path || d.source || d.name },
    );
  };
  normalize();
  selected = documents[0]?.filename || "";
  root.innerHTML =
    heading(
      "PERSONAL KNOWLEDGE",
      "有用的知识，只交给合适的人。",
      "管理资料、明确权限，并验证每一次检索的可见范围。",
    ) +
    `<div class="toolbar"><div class="small muted row">${icon("book", 15)}<span id="knowledge-source">${e(data.source_dir || "storage/knowledge/sources")}</span></div><div class="actions">${button("新建文档", "new", "", "plus")}<label class="btn">${icon("download", 16)}导入文档<input id="file-import" type="file" accept=".md,.txt,.json" hidden></label>${button("重建向量索引", "index", "primary", "refresh")}</div></div><div id="index-progress" class="banner" hidden></div><div class="card split knowledge-split"><aside class="master"><div class="master-tools"><input id="document-search" type="search" placeholder="搜索资料文件…" aria-label="搜索文档"></div><div id="document-list" class="master-list"></div></aside><section id="document-editor" class="detail"></section></div><div class="spacer"></div><section class="card"><div class="card-header"><div><h2>实时检索模拟器</h2><p class="card-subtitle">以指定联系人的身份，检索实际获授权的知识片段</p></div>${icon("search", 19)}</div><div class="card-body"><form id="knowledge-query" class="row wrap"><input class="grow" name="query" required placeholder="例如：我最近在做什么项目？" aria-label="检索问题"><select name="friend_id" required aria-label="模拟联系人" style="width:210px">${options(ctx.state.contacts)}</select><button class="btn primary" type="submit">模拟检索</button></form><div id="knowledge-results"></div></div></section>`;
  function permission(filename) {
    const doc = documents.find((d) => d.filename === filename);
    return {
      ...(data.policy?.files?.[filename] ||
        doc?.policy || {
          access: data.policy?.default_access || "private",
          allowed_contacts: data.policy?.default_allowed_contacts || [],
          sensitivity: "normal",
        }),
    };
  }
  function master() {
    const q = $("#document-search", root).value.toLowerCase();
    $("#document-list", root).innerHTML =
      documents
        .filter((d) => d.filename.toLowerCase().includes(q))
        .map((d) => {
          const p = permission(d.filename);
          return `<button class="list-item ${d.filename === selected ? "active" : ""}" data-action="select" data-filename="${e(d.filename)}"><span class="health-icon">${icon("file", 18)}</span><span class="grow"><b class="ellipsis" style="display:block">${e(d.filename)}</b><span class="chips" style="margin-top:6px">${badge(p.access === "all" ? "sent" : p.access === "allowlist" ? "draft" : "handled", { private: "私有", allowlist: "白名单", all: "全部" }[p.access] || "私有")}${p.sensitivity === "sensitive" ? badge("needs_context", "敏感") : ""}</span></span></button>`;
        })
        .join("") ||
      empty(
        "暂无知识文档",
        "新建或导入一份 Markdown、TXT 或 JSON 资料。",
        "book",
      );
  }
  function editor(content) {
    const doc = documents.find((d) => d.filename === selected);
    const p = permission(selected);
    const contentMissing =
      !isNew &&
      doc &&
      typeof doc.content !== "string" &&
      typeof doc.text !== "string";
    const allowed = list(p.allowed_contacts);
    const unknown = allowed.filter(
      (id) => !ctx.state.contacts.some((c) => c.id === id),
    );
    if (!doc && !isNew) {
      $("#document-editor", root).innerHTML = empty(
        "选择一份资料",
        "资料正文与联系人权限会在这里展开。",
        "file",
      );
      return;
    }
    $("#document-editor", root).innerHTML =
      `<form id="document-form"><div class="between"><h2>${isNew ? "新建知识文档" : "编辑知识文档"}</h2><span id="document-save-state" class="small muted">${isNew ? "尚未保存" : "本机资料"}</span></div><div class="spacer"></div>${field("文件名", "filename", selected, "text", `${isNew ? "" : "readonly"} required placeholder="about_me.md" pattern=".+\\.(md|txt|json)"`)}${contentMissing ? '<div class="banner">服务尚未返回此文档的正文，可先管理访问权限。编辑正文请使用上方“导入文档”读入本机原文件。</div>' : ""}<label class="field"><span>文档内容</span><textarea name="content" rows="12" class="code-editor" spellcheck="false" ${contentMissing ? "disabled" : "required"} placeholder="写下希望助手知道的内容…">${e(content ?? doc?.content ?? doc?.text ?? "")}</textarea></label><div class="permission-panel"><div class="between"><h3>访问权限</h3>${icon("shield", 18)}</div><div class="spacer"></div><div class="field-grid"><label class="field"><span>谁可以使用</span><select name="access">${[
        ["private", "私有 · 不向联系人开放"],
        ["allowlist", "白名单 · 仅指定联系人"],
        ["all", "全部联系人"],
      ]
        .map(
          ([v, l]) =>
            `<option value="${v}" ${p.access === v ? "selected" : ""}>${l}</option>`,
        )
        .join(
          "",
        )}</select></label><label class="field"><span>敏感级别</span><select name="sensitivity"><option value="normal" ${p.sensitivity !== "sensitive" ? "selected" : ""}>普通资料</option><option value="sensitive" ${p.sensitivity === "sensitive" ? "selected" : ""}>敏感资料</option></select></label></div><label class="field"><span>联系人白名单</span><input id="allowlist-search" type="search" placeholder="筛选联系人" aria-label="筛选白名单联系人"></label><div class="chips" id="allowlist-chips">${ctx.state.contacts.map((c) => `<label class="chip" data-contact-name="${e(c.name)}"><input type="checkbox" name="allowed_contacts" value="${e(c.id)}" ${allowed.includes(c.id) ? "checked" : ""}>${e(c.name)}</label>`).join("")}${unknown.map((id) => `<label class="chip" data-contact-name="${e(id)}"><input type="checkbox" name="allowed_contacts" value="${e(id)}" checked>${e(id === "*" ? "全部联系人（显式授权）" : id)}</label>`).join("")}</div><p class="small muted" style="margin-top:13px">敏感资料即使选择“全部联系人”，仍须明确命中白名单。修改资料或权限后，请重建向量索引。</p></div><div class="actions"><button class="btn primary" type="submit">保存文档与权限</button>${isNew ? "" : button("删除文档", "delete", "ghost danger-ghost", "trash")}</div></form>`;
    const form = $("#document-form", root);
    form.addEventListener("input", (event) => {
      if (event.target.id === "allowlist-search") return;
      dirty = true;
      $("#document-save-state", root).textContent = "尚未保存";
    });
    $("#allowlist-search", root).oninput = (event) => {
      $$("#allowlist-chips .chip", root).forEach(
        (chip) =>
          (chip.hidden = !chip.dataset.contactName
            .toLowerCase()
            .includes(event.target.value.toLowerCase())),
      );
    };
    form.onsubmit = (event) => {
      event.preventDefault();
      run($('[type="submit"]', form), async () => {
        const values = new FormData(form);
        const filename = String(values.get("filename")).trim();
        if (
          !/^(?!.*(?:^|\/)\.\.(?:\/|$))[^\\]+\.(md|txt|json)$/i.test(filename)
        )
          throw new Error("请使用不含路径的 .md、.txt 或 .json 文件名");
        if (
          isNew &&
          documents.some((d) => d.filename === filename) &&
          !(await confirm(
            "覆盖已有文档？",
            `${filename} 已存在，保存将替换原内容。`,
            { label: "覆盖保存" },
          ))
        )
          return;
        const content = String(values.get("content") ?? "");
        if (!contentMissing && /\.json$/i.test(filename)) {
          try {
            JSON.parse(content);
          } catch {
            throw new Error("JSON 内容格式有误，请检查后再保存");
          }
        }
        const latest = await ctx.request("/api/knowledge");
        const policy = {
          ...(latest.policy || {}),
          files: {
            ...(latest.policy?.files || {}),
            [filename]: {
              access: values.get("access"),
              sensitivity: values.get("sensitivity"),
              allowed_contacts: values.getAll("allowed_contacts"),
            },
          },
        };
        if (!contentMissing)
          await post("/api/knowledge/document", { filename, content });
        try {
          await put("/api/knowledge/policy", { policy });
        } catch (error) {
          throw new Error(`文档已保存，但权限保存失败：${error.message}`);
        }
        data = await ctx.request("/api/knowledge");
        normalize();
        selected = filename;
        isNew = false;
        dirty = false;
        master();
        editor();
        toast("文档与权限已保存，请重建向量索引");
      });
    };
  }
  async function mayLeave() {
    return (
      !dirty ||
      (await confirm("放弃未保存的修改？", "文档或权限有未保存的修改。", {
        label: "放弃修改",
      }))
    );
  }
  bind(root, {
    new: async () => {
      if (await mayLeave()) {
        selected = "";
        isNew = true;
        dirty = false;
        master();
        editor("");
      }
    },
    select: async (b) => {
      if (await mayLeave()) {
        selected = b.dataset.filename;
        isNew = false;
        dirty = false;
        master();
        editor();
      }
    },
    delete: async () => {
      if (
        !(await confirm(
          "删除知识文档？",
          `${selected} 将从本机知识资料中删除。`,
          { danger: true, label: "删除" },
        ))
      )
        return;
      await api("/api/knowledge/document", {
        method: "DELETE",
        body: { filename: selected },
      });
      data = await ctx.request("/api/knowledge");
      normalize();
      selected = documents[0]?.filename || "";
      dirty = false;
      master();
      editor();
      toast("文档已删除，请重建向量索引");
    },
    index: async () => {
      await post("/api/knowledge/import");
      const p = $("#index-progress", root);
      p.hidden = false;
      p.textContent = "正在重建向量索引… 可继续浏览其他页面。";
      toast("索引重建任务已启动");
      ctx.refresh().catch(() => {});
    },
  });
  $("#document-search", root).oninput = master;
  $("#file-import", root).onchange = async (event) => {
    const input = event.target,
      file = input.files?.[0];
    if (!file) return;
    try {
      if (!(await mayLeave())) return;
      if (!/\.(md|txt|json)$/i.test(file.name))
        throw new Error("仅支持 .md、.txt、.json 文件");
      if (file.size > 5 * 1024 * 1024)
        throw new Error("请选择小于 5 MB 的文本资料");
      const text = await file.text();
      selected = file.name;
      isNew = true;
      dirty = true;
      master();
      editor(text);
      $("#document-save-state", root).textContent = "已读入，等待保存";
    } catch (error) {
      toast(error.message, "error");
    } finally {
      input.value = "";
    }
  };
  $("#knowledge-query", root).onsubmit = (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    run($("button", form), async () => {
      const values = Object.fromEntries(new FormData(form));
      const r = await post("/api/knowledge/search", {
        ...values,
        friend_name:
          ctx.state.contacts.find((c) => c.id === values.friend_id)?.name || "",
        limit: 8,
      });
      $("#knowledge-results", root).innerHTML = list(r.results).length
        ? list(r.results)
            .map(
              (item) =>
                `<article class="result-card"><div class="between"><b>${e(item.filename || item.source || item.metadata?.source || "知识片段")}</b>${badge("sent", `相似度 ${Number(item.score ?? item.similarity ?? 0).toFixed(3)}`)}</div><p>${e(item.text || item.content || item.document || "")}</p></article>`,
            )
            .join("")
        : empty(
            "没有匹配的授权片段",
            "检查联系人权限、检索关键词，以及是否已重建向量索引。",
            "shield",
          );
    });
  };
  ctx.on("stage", (event) => {
    if (!/knowledge|知识/.test(event.data?.operation || event.data?.text || ""))
      return;
    $("#index-progress", root).hidden = false;
    $("#index-progress", root).textContent = event.data.text || "正在重建索引…";
  });
  ctx.on("task_updated", (event) => {
    const task = event.data.task || event.data;
    if (/knowledge/.test(task.operation || "")) {
      const p = $("#index-progress", root);
      p.hidden = false;
      p.textContent = `知识库索引：${task.status || "运行中"}`;
    }
  });
  master();
  editor();
}
