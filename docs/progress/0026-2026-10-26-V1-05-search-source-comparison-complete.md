# 0026：V1-05 ToolSearch 源码对照完成

- 记录日期：2026-10-26。
- 当前版本：V1。
- 当前阶段：V1-05：工具契约、内置工具与注册。
- 当前模块或小功能：tools/search.py。
- 里程碑状态：已完成（ToolSearch 源码对照一致；未运行测试；V1-05 整体继续推进）。
- 上一条记录：[0025：Judge 独立模块完成验收](0025-2026-10-26-V1-05-judge-complete.md)。

## 项目进度

- V1-00 至 V1-04、V1-05 的 base/files/shell/todo/plan/web/Jev/Judge 保持历史记录中的完成范围；本轮 ToolSearch 完成冻结源码对照。V2/V3 未启动实施。
- 已读取用户实际写入的 tools/search.py。1 处导入和 7 个字符串常量按 ADR-0005 明确映射后，完整 AST 与冻结原版相同；选择、排名、切片、共享 loaded 更新、spec 与异常边界无新增实现偏差。
- 当前 tools/__init__.py 仍为空，正式注册待用户写入。聊天交付代码及内存 AST 比较不代表目标文件已实现。
- 自本轮起按 [ADR-0007](../decisions/ADR-0007-v1-source-comparison-only.md) 仅做源码对照；0025 的“search.py 尚不存在”是此前快照，其下一步定向测试计划已被最新决定替代。旧记录保留、不回写。
- 源码审查前后 82 个既有源码、测试、工程配置、基线元数据和进度文件哈希未变。本轮仅新增协作证据与本记录；项目未初始化 Git，无提交号或标签。

## 关键验证

2026-10-26，`D:/My/MO-Harness`，Windows/PowerShell、Python 3.12.14。实际命令与明确文案映射见 [ToolSearch 源码对照证据](../evidence/2026-10-26-V1-05-search-source-comparison.md)。

预期：manifest 大小/哈希匹配、明确映射后的完整 AST 一致；只读，不运行测试或业务模块。实际：

- 4 个冻结文件（search、base、tools/__init__、loop）和快照清单的大小与 SHA-256 匹配。
- 当前 search.py 为 4,613 字节，SHA-256 `e156d93ce57493f95919fd1018647b5e364ec56742a00e7ce2f143533782d7e8`；完整映射 AST SHA-256 `6452153b5633740a5a7807e5a1f933d995a7a75617e68fc27b7367622c11d090`。
- 当前 Tool.spec 与冻结方法 AST 相同；已读取冻结 Session 的延迟筛选、请求装配、独立路由、Hook/权限及异常位置。该调用点审查不代表新项目 Session 已接入。
- **源码对照一致（未运行测试）**。未运行测试、Ruff、构建、安装、导入冒烟、启动或真实服务；历史运行证据、失败与跳过未复验或改写。

## 阻塞与未完成

- 无 ToolSearch 源码偏差阻塞；正式注册尚未实现，V1-05 整体未完成。
- 其余扩展、完整 Session、默认资源、真实模型、CLI/Web/MCP 及跨平台集成仍未完成对应阶段确认。真实运行与集成未验证。
- Jev 既有说明笔误及 Windows 敏感路径、Hook os.killpg、WSL、bubblewrap 限制沿用历史记录，本轮未处理或复验。

## 下一步

完成 tools/__init__.py 正式注册：由用户写入聊天提供的完整代码，再核对实际文件的 11 个工具名称与顺序、公开导出、web_allow_private 传递及 ToolSearch 不进入 default_tools。仍只做冻结源码对照，不运行测试。
