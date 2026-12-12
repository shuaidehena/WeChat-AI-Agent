# Jade & Slate Studio

零构建的本地微信 AI 控制台。由 `desktop/web_server.py` 同源提供静态文件与 `/api/*`；应用运行不需要 Node、npm、外部脚本、字体或 CDN。需要运行本地服务，不能直接用 `file://` 打开。

## 文件

- `index.html` / `styles.css`：页面壳、完整双主题、响应式布局、无障碍焦点与减弱动画支持。
- `api.js`：JSON 请求、显式超时、SSE 重连、HTML 转义、SVG 图标、通知、确认对话框和抽屉。
- `app.js`：页面路由、可取消的视图生命周期、全局状态、运行控制、快捷键、命令面板与事件分发。
- `views/`：`dashboard.js`、`inbox.js`、`contacts.js`、`extract.js`、`personal.js`、`knowledge.js`、`settings.js`。
- `tests/smoke.py`：隔离浏览器检查；全部 API 被合成数据拦截，不访问微信、不发送真实消息、不调用模型。
- `tests/check_static.py`：运行 9 个 JS 文件的 `node --check`，检查相对导入、导出与静态 DOM ID。

## 交互约定

- 默认浅色；主题保存在 `localStorage` 的 `wechat-studio-theme`。
- `Ctrl+K` / `Cmd+K` 快速搜索页面与联系人；方向键选择；Enter 打开。
- `Alt+1` 至 `Alt+7` 切换工作区；Esc 关闭原生 dialog / drawer。
- 中文输入使用浏览器原生 input / textarea。组合输入期间不执行快捷键。
- 导航时中止旧视图的 GET 与事件订阅。SSE 不会替换正在编辑的收件箱正文。
- 发送明确显示联系人与正文；自动发送单独确认；紧急停止即时发起。
- 不自动重试任何写入或发送请求。断线后只恢复 SSE 并刷新服务状态。
- 所有联系人、聊天、模型输出与日志均经 `escapeHtml` 或 `textContent` 渲染。
- 凭据只作为用户新输入发送，不回显旧值、不存入浏览器持久存储。

## 与并行后端的联调

请求路径与任务槽位已对照 Track 3 的服务实现核对。证据反馈 `status` 使用 `认可` / `不准确` / `已过时`；提取任务停止使用 `slot: "job"`；模型设置使用 `LLM_CHAT_*` 等环境字段；身份的 hobbies 使用逗号分隔字符串；回复耗时兼容 `timings_ms`。

`GET /api/knowledge` 的 `documents` 最好返回每份文档的 `filename`（也兼容 `name`、`source`、`rel_path`）及原始 `content` 字符串。当前后端的列表实现只返回元数据时，前端仍可保存访问权限，但正文编辑器保持禁用，避免空内容覆盖源文件。用户可通过“导入文档”读入原文件后编辑并保存；后端补充 `content` 后自动启用直接编辑，无需修改前端。

任务瀑布图使用服务返回的 `tasks[].stages`，同时收集当前浏览器会话的 `stage_done` 事件。历史任务没有持久化阶段数据时明确显示缺失，不合成耗时。

## 验证

```powershell
Get-ChildItem desktop/web/*.js, desktop/web/views/*.js | ForEach-Object {
  node --check $_.FullName
  if ($LASTEXITCODE -ne 0) { throw "Syntax check failed" }
}
python desktop/web/tests/check_static.py
python desktop/web/tests/smoke.py
```

浏览器检查额外需要 Python Playwright 和本机 Microsoft Edge；它们仅用于开发验证。合成数据截图及运行报告输出至 `tests/artifacts/`，不代表真实微信联调结果。
