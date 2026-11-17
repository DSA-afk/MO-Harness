# 后台运行工作区整合与聊天错误保留

- 日期：2026-11-17；目录：D:/My/MO-Harness；HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；本次未提交。
- 用户要求将原“任务”模块直接改为工作台内部的“后台运行”，继续采用已选 B 版组件与原配色；另要求收窄输入组件，并修正聊天错误在后续回复中消失。
- 业务源码仅修改 `static/index.html` 与 `static/background.html`。后台模块直接挂载同一 DOM，局部 ID 与状态隔离；旧地址只兼容转回同源工作台。原会话任务／计划／结果节点隐藏保留数据绑定。没有 iframe、跳转链接入口或第二套 API 实现。
- 编辑区最大 800px，本次 1440px 窗口正文实际宽 754px；数字输入分别 88／128／96px并显示相邻单位。API、审批、提交／启动／取消处理和原任务本地引用键保留；源码片段比较确认审批及提交／启动／取消函数保持原样。
- 聊天错误原由实时 Notice 显示，State 历史不包含它，loadState 清空 DOM 后丢失。本次仅用当前浏览器标签 sessionStorage 保存已经收到的主会话错误，按转录会话 ID 和完整提问前缀放回原轮次；空历史和关闭会话清理对应缓存。它不是服务端转录，不能恢复此前已丢失或本标签未收到的错误。
- 工作台热重载另接后台模块保护：写请求、待审批或未提交表单编辑时暂不刷新，避免整合后丢失草稿或打断操作。此条件仅源码复核，未为它追加模型运行。

## 实际验证

复用现有 `tests/v2/background_browser_fixture.py`，在新目录 `.local/test-tmp/background-integrated-20261117-a` 启动实际 FastAPI／WebSocket 和独立 Supervisor／Worker；本机受控 HTTP/SSE Provider，不接真实远程 Provider／MCP。没有修改测试夹具或安装依赖。

```powershell
& ./.venv/Scripts/python.exe -B -m tests.v2.background_browser_fixture --root D:/My/MO-Harness/.local/test-tmp/background-integrated-20261117-a
```

实际服务 `http://127.0.0.1:49937`；普通沙箱写入临时目录被拒绝后，经自动审批启动同一夹具。

1. 侧栏直接显示“后台运行”，点击后原窗口进入模块，只有一个页面、零 iframe，旧任务／计划／结果标签不再显示。新建草稿切换文件再返回仍保持。
2. 实际提交任务 `5aabe8a3c7414e6eb8567ea6c5f4c786`，明确启动前模型请求为 0。夹具预置另一条 queued 种子任务，本次目标只提交一份。明确启动后进入实际工具审批；轮询保留允许按钮焦点，切换模块及刷新保持原任务／审批身份。允许后 Write 保存 `独立进程已保存的正文\n`，结果“独立后台轮次结束”、状态 paused、两次模型请求；“业务尚未验收”保留。页面 27 条事件与 API 的 27 条一致。
3. 普通聊天让本机受控 Provider 阻塞并真实返回 HTTP 504，再发送下一条正常提问。旧错误在成功回复后、重复 State 后及页面 reload 后均为 1 条，原文相同，位于第一条提问与第二条提问之间。修复前亦复现了错误条数由 1 变 0。测试中的人工 Notice 注入仅用于前置复现；最终错误保留证据来自实际受控 Provider 504。
4. 旧 `/background#token=...` 地址回到工作台内部模块，未增加任务或模型请求。模拟 context 404 验证“后台运行尚未启用”、原因和重试入口，隐藏不可操作的灰色表单；解除模拟后重试恢复原任务。未启用的原因另已从 CLI／server 源码确认：必须显式传入已初始化的 `--task-db`。没有更改用户正在运行的服务参数或数据库。
5. 紧凑表单以 2／8192／45 提交，摘要额度一致；排队任务 `c4d0f152e3084e76b71e2806ef6222b7` 取消完成，模型请求仍为 4（后台两次、普通聊天两次）。浅色 1440×950、深色 900×800及现有 480px 布局无横向溢出；没有新增手机版功能。
6. 相关 Diff 检查通过。最终审查为 ship；新增热重载保护经同一 reviewer 窄复核为 resolved／ship。文档者仅同步 DESIGN.md 一处旧导航名称，未变更侧车或全局主题。PRODUCT／DESIGN／阶段入口按用户已确认的新模块同步；不新建进度里程碑。

## 截图

- [紧凑编辑区](../../.playwright-mcp/background-integrated-compact-draft.png)
- [浅色完成页](../../.playwright-mcp/background-integrated-final-light.png)
- [深色完成页](../../.playwright-mcp/background-integrated-final-dark.png)
- [后台未启用](../../.playwright-mcp/background-integrated-unavailable.png)
- [后续成功回复仍保留前轮错误](../../.playwright-mcp/chat-error-retained.png)

## 边界与收尾

未运行全量测试或无关检测。原工作台 `vendor/design/three.min.js` 404 保留，未扩大修复；context 404 和模型 504 为受控验证，停止服务后出现的连接失败不作为界面运行异常。

测试 stop 接口返回 200 后夹具未正常退出，出现 Windows Proactor ConnectionResetError。已确认并结束命令行精确匹配本次临时目录的自有夹具 launcher／Python（PID 9692／26096），会话最终退出 1；不宣称干净退出。浏览器已关闭，用户实际服务未操作。该夹具收尾问题未扩展为本次后端修复。
