# V2-04 后台 HTTP API 接线定向验证

- 日期：2026-11-17；执行目录：D:/My/MO-Harness；Windows PowerShell，项目 .venv，Python 3.12.14。
- 用户已落盘 interfaces/web/task_api.py，以及 CLI 的 task-db、Web 路由和审批／取消来源接线。AI 读取实际文件及相关 Diff，没有修改业务源码、SQL、配置、依赖或 Git。
- HEAD：e1ffc7f31d63d6141acb747b0166fba08ef246f0；相关业务修改和新增测试仍未提交。

## 证据与结果

新增 tests/v2/test_background_api.py，复用既有 Windows prepared 夹具；通过实际 create_app、ASGI HTTP 请求及同一任务库调用独立 Supervisor/Worker。普通交互 Session 只用未启动的最小替身，Provider 是本机受控 HTTP/SSE，所有配置、数据库和产物只在本次独立 tmp_path。

普通权限下 Tee-Object 写日志及 pytest 创建临时目录均被系统拒绝；pytest 的两个用例停在 setup（WinError 5），没有业务通过结论。申请提升执行权限后，执行：

~~~powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_api.py::test_http_access_scope_retry_and_queued_cancel tests/v2/test_background_api.py::test_http_detached_execution_reconnect_and_bound_approval -q -p no:cacheprovider --basetemp=.local/test-tmp/background-api-20261117-c
~~~

首次实际 **1 passed, 1 failed in 7.11s**，退出 1。[首次原始日志](2026-11-17-V2-04-background-api.txt)。凭证／归属／重试／排队取消用例通过。第二用例已完成独立执行，但测试把 PermissionRequest Hook 与人工审批同名完成事件混计，错误断言为重复审批。只修正测试，按本次人工 approval_id 精确匹配，并保留 stage、来源及唯一性断言；没有修改业务实现或削弱回答幂等断言。

只重跑该失败用例：

~~~powershell
& ./.venv/Scripts/python.exe -B -m pytest tests/v2/test_background_api.py::test_http_detached_execution_reconnect_and_bound_approval -q -p no:cacheprovider --basetemp=.local/test-tmp/background-api-20261117-d
~~~

实际 **1 passed in 4.48s**，退出 0。[重跑原始日志](2026-11-17-V2-04-background-api-retry.txt)。这是单独一次运行，不表述为一批 2 passed；已通过且未受修改影响的首个用例未重复执行。

## 关键断言

- HTTP 缺凭证、外部 Origin、错误 Host 分别拒绝；有效提交返回 201，同键同正文返回原任务及 200，同键不同正文和跨会话查询返回 409。
- 排队取消及相同请求重试只保存一组取消事件，来源为 background_web；游标补读不重放旧事件；取消后的任务拒绝启动，没有领取记录。
- HTTP start 返回 202／launch_requested；ASGI 观察客户端关闭时，真实独立 Supervisor／Worker 仍存活。重新连接能读到原工具审批；字符串 false 返回 422，审批未被回答且文件未写。
- 明确 true 的首次回答保存，重复同答幂等，相反回答返回 409；同一人工 approval_id 仅一条完成事件，stage=human_approval、source=background_web。
- 独立执行者正常退出，Write 产物正文正确，任务为 paused，原事件保存轮次正文，两次模型请求及 finished_at 保持。

## 边界与接续

本批 HTTP 为实际 FastAPI/ASGI 路由调用，没有启动真实浏览器或网络监听的 Web 服务；独立 Supervisor／Worker 及本机 Provider HTTP/SSE 是真实进程／连接。不是远程 Provider、用户 MCP、真实业务或整体后台 P0 验收。0106～0108 的竞争、强杀、取消及预算证据继续复用，没有重跑全文件或全量检测。

首次失败及重跑日志、测试临时目录保留；夹具已收回其服务、进程和句柄。下一步提供同一 API 的最小页面消费者；页面和只读 context 接口尚待用户落盘，不能将其草稿语法检查记为运行证据。
