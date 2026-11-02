# 0042：V1-09 命令入口与资源打包配置源码对照完成

- 日期：2026-10-30；上一条：[0041](0041-2026-10-30-V1-09-dashscope-launcher-complete.md)。V1-00～08 已完成；V1-09 的推理评测、用例、模型与 DashScope 配置、Windows 启动入口及启动说明已完成对应源码对照，本轮完成工程配置映射；V2/V3 未启动。
- 经用户明确授权，AI 在 D:/My/MO-Harness 的现有 pyproject.toml 中补齐三个 project.scripts 和三组 package-data，并添加中文说明。命令分别映射 interfaces.cli、extensions.jev、evaluation.reason_eval 的 main；资源映射 interfaces/web/static、extensions/playbooks 与 extensions/builtin_agents。现有依赖、src 布局及不引用 LICENSE/NOTICE 的约定保持原样。
- 按 manifest 核对冻结 pyproject.toml，应用既定项目身份、目录、命令名及许可证文件例外后，完整 TOML 数据一致；三个 main 均通过只读 AST 定位，六份非 Python 资源与冻结覆盖范围一致。源码对照一致（未运行测试）；未导入目标模块、安装、构建或启动，安装后的命令与资源可用性未验证。项目未初始化 Git。
- V1-09 尚待根 README.md 和正式源码/资源覆盖收尾复核。已发现 extensions/jev.py 的 argparse.prog 仍使用 agentforge-jev；本轮仅注册 mo-harness-jev 命令，未修改该业务模块，帮助名称留待收尾处理。其他已记录的原版限制继续保留。
- 唯一下一步：完善根 README.md，准确说明源码布局、入口、配置、资源与未验证范围，随后进行 V1-09 收尾源码对照。
