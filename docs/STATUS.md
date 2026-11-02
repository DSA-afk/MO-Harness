# MO-Harness 状态读取入口

本文件是稳定兼容入口，不保存会随开发变化的当前版本、阶段、状态或下一步，也不在日常进度变化时更新。

版本设计与阶段计划分别见[文档索引](README.md)和[阶段索引](stages/README.md)；未来版本规划不代表当前已经进入该版本。

项目采用[追加式进度记录](progress/README.md)：只在小功能、模块或阶段达到有意义的项目里程碑时，在 `docs/progress/` 创建一个新文件；代码交付、少量文件修改和普通检查不单独记录。忽略 `README.md` 和 `TEMPLATE.md` 后，文件名编号最大的记录就是当前状态。

PowerShell 读取当前状态：

```powershell
$latest = Get-ChildItem -LiteralPath 'D:\My\MO-Harness\docs\progress' -File |
    Where-Object { $_.Name -match '^\d{4}-\d{4}-\d{2}-\d{2}-.+\.md$' } |
    Sort-Object Name |
    Select-Object -Last 1

if ($null -eq $latest) {
    throw '没有找到进度记录。'
}

Get-Content -Raw -LiteralPath $latest.FullName
```

旧的可变状态内容已迁移到进度编号 `0001`，迁移决定见 [ADR-0002](decisions/ADR-0002-append-only-progress-records.md)。不得因为本文件内容稳定不变而推断项目没有进展。
