# V3 执行观测与报告定向验证

2026-11-30，`D:/My/MO-Harness`，Windows、项目 Python 3.12.14、psutil 7.2.2。相关实现为工作区未提交代码；没有运行全量测试，也没有调用真实模型供应商。

## 实际源码

本轮验证直接加载实际文件，未将报告候选补丁替换进内存。入口为 `Worker.run_one → Session → 工具/预算 → SQLite → TaskService.read_report → interfaces.tasks report`。

- 正常路径两次模型尝试，结算 50 Token，报告包含实际工具结果及真实 psutil 资源采样。
- 同一会话第二任务结算 120 Token，没有混入第一任务报告。CLI 查询前后 `tasks/task_events/outbox` 数量不变，错误会话归属被拒绝。
- 同步 review 三次模型尝试、45 Token，两个任务对应一份执行账本，未重复累计父子预算。
- 实际聚合函数通过缺失、重试、重复/冲突、未完成观测、缓存有效分母和未结预留用例；工具使用正确性及责任归因保留未知。

命令为项目 `.venv/Scripts/python.exe -` 执行定向验证驱动。受控 Provider 只替代外部模型；Worker、Session、工具、预算、SQLite、报告 CLI 和资源采样使用当前实现。产物：[v3-report-written-91a0d889ef5a](../../.local/test-tmp/v3-report-written-91a0d889ef5a)。

## 首题入口候选

单题入口仍是聊天中提供的待写入业务代码。候选在内存加载，使用合成源码归档与本机临时 HTTP SSE 夹具，真实启动现有 Supervisor 和 Worker 子进程。

- 允许的源码读取成功，读取控制目录被拒绝；旧用户规则中的教师标记没有进入请求。
- 协议先于请求保存，任务报告、答卷和收尾信息可读，密钥未写入协议/模型配置/报告。
- 原环境恢复；重复使用试验目录在发送额外 HTTP 请求前被拒绝。
- 越界归档和链接成员在模型启动前被拒绝。

命令为项目 `.venv/Scripts/python.exe -u -` 执行候选验证驱动；夹具结束后关闭。产物：[v3-dev001-candidate-7a8af2e28b2f](../../.local/test-tmp/v3-dev001-candidate-7a8af2e28b2f)。该验证没有导出正式输入基线，没有请求真实模型，也没有验证 DEV-001 的实际能力或得分。只读 Git 查询确认题卡固定提交对象及其 `src` 树仍存在。

另以当前 Permissions 和 Read/Glob/Grep 验证了双分隔符、根外路径、相似目录名和目录 junction 拒绝：[v3-launcher-scope-7efcc3bebd0c](../../.local/test-tmp/v3-launcher-scope-7efcc3bebd0c)。这是应用层限制，不构成 OS 隔离或并发路径替换防护证据。

## 尚未验证

真实模型首题答卷与人工评分、正式 EvalRun/Trial 存储及批次恢复、价格版本与实际费用、宿主负载、长时采样开销和跨平台运行未完成。报告是执行快照，不把任务结束状态当作题目通过，不把缺失观测当作零用量。
