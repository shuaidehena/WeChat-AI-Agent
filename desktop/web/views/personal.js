import {
  $,
  e,
  post,
  put,
  heading,
  button,
  field,
  number,
  time,
  prose,
  empty,
  bind,
  toast,
  dialog,
  run,
  confirm,
  watchProfile,
} from "../api.js";

export default async function personal(root, ctx) {
  let data = await ctx.request("/api/personal");
  const identity = data.identity || {};
  root.innerHTML =
    heading(
      "YOUR VOICE, BEAUTIFULLY YOURS",
      "我的画像",
      "从本机已提取的全部聊天中分析你的表达习惯。未导入、已移入回收站的记录不参与新分析。",
    ) +
    `<div class="grid-2"><section class="card"><div class="card-header"><div><h2>我是谁</h2><p class="card-subtitle">给回复一个真实、清晰的身份</p></div><span class="badge jade">个人身份</span></div><form id="identity-form" class="card-body">${field("姓名 / 称呼", "name", identity.name || "")}${field("身份 / 当前状态", "current_status", identity.current_status || "")}${field("爱好（逗号分隔）", "hobbies", Array.isArray(identity.hobbies) ? identity.hobbies.join("，") : identity.hobbies || "")}<div class="actions"><button class="btn primary" type="submit">保存身份资料</button>${button("预览实际注入的 Prompt", "prompt", "ghost", "file")}</div><p class="small muted" style="margin-top:16px">身份资料保存后，重新启动助手生效。聊天风格会在回复时读取。</p></form></section><section class="card"><div class="card-header"><div><h2>全量分析</h2><p class="card-subtitle">使用所有已提取会话中的本人有效消息</p></div><span class="badge indigo">分批归纳</span></div><div class="card-body"><div id="personal-style"></div><p class="small muted">点击生成会分批向已配置的画像模型发送聊天文本，并消耗 API 额度。长对话需要多次请求。仅刷新统计在本机执行。</p><div data-profile-progress role="status"></div><div class="divider"></div><div class="actions">${button("生成完整画像", "generate", "primary", "bolt")}${button("仅刷新本地统计", "local", "", "refresh")}<button class="btn ghost" data-action="restore" ${data.has_previous ? "" : "disabled"}>恢复上一版</button></div></div></section></div>
     <section class="card" style="margin-top:20px"><div class="card-body profile-paper">
       <div class="between wrap"><h2>详细画像与依据</h2><span id="profile-extent" class="badge slate"></span></div>
       <div class="divider"></div><div id="profile-body"></div>
     </div></section>`;
  const progress = watchProfile(root, ctx, "personal_profile");
  function paint() {
    const style = data.style || {};
    const coverage = style.analysis_coverage || {};
    const contacts = coverage.contacts ?? Object.keys(style.sources || {}).length;
    $("#personal-style", root).innerHTML =
      `<div class="stat-strip"><div><b>${e(number(style.message_count ?? 0))}</b><small>本人消息数</small></div><div><b>${e(number(contacts))}</b><small>覆盖联系人</small></div><div><b class="date-value">${e(time(style.updated_time))}</b><small>最近更新</small></div></div>`;
    $("#profile-extent", root).textContent = coverage.batches ?
      `模型分析 ${number(coverage.messages)} 条 · ${number(coverage.batches)} 批` :
      "尚无全量分析记录";
    $("#profile-body", root).innerHTML = data.style_text ? prose(data.style_text) :
      empty("尚无个人画像", "先提取聊天记录，再生成完整画像。", "user");
    progress();
    const restore = $('[data-action="restore"]', root);
    if (restore) restore.disabled = !data.has_previous;
  }
  $("#identity-form", root).onsubmit = (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    run($('[type="submit"]', form), async () => {
      const payload = Object.fromEntries(new FormData(form));
      await put("/api/personal/identity", payload);
      data.identity = payload;
      toast("身份资料已保存，重启助手后生效");
    });
  };
  async function generate(use_llm) {
    await post("/api/personal/style/generate", { use_llm });
    toast(use_llm ? "个人风格生成任务已启动" : "本地统计刷新任务已启动");
    ctx.refresh().catch(() => {});
  }
  bind(root, {
    prompt: async () => {
      const r = await ctx.request("/api/personal");
      dialog(
        "回复时实际注入的 Prompt",
        `<p class="small muted">以下预览基于已保存的身份与风格资料。</p><div class="divider"></div>${prose(r.prompt_preview || "尚无预览内容")}`,
        { drawer: true },
      );
    },
    generate: () => generate(true),
    local: () => generate(false),
    restore: async () => {
      if (
        !(await confirm(
          "恢复上一版个人风格？",
          "当前风格将替换为上一版保存的画像。",
          { label: "恢复上一版" },
        ))
      )
        return;
      await post("/api/personal/style/restore");
      data = await ctx.request("/api/personal");
      paint();
      toast("已恢复上一版");
    },
  });
  ctx.on("task_updated", async ({ data: update }) => {
    if (update.task?.operation !== "personal_profile" || update.task.status !== "completed") return;
    try {
      data = await ctx.request("/api/personal");
      if (ctx.alive()) paint();
    } catch {
      /* keep current view */
    }
  });
  paint();
}
