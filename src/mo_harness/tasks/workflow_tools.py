"""成对运行的文件阶段只处理提交方声明的文件，实际读写仍调用内置工具。"""

from pathlib import Path
import stat

from mo_harness.runtime.file_checkpoints import FileCheckpointError, _path
from mo_harness.tools.files import Read, Write


class _StagePaths:
    def __init__(self, allowed, permissions):
        # 配置允许两种目录分隔符，实际工具按当前平台解释原始参数；比较同一组实际文件。
        self.allowed = {Path(ref).as_posix() for ref in allowed}
        self.permissions = permissions

    def check(self, tool_input):
        problem = super().check(tool_input)
        if problem:
            return problem
        raw = tool_input.get("file_path")
        if not isinstance(raw, str) or Path(raw).as_posix() not in self.allowed:
            return "并行工作流阶段只允许访问当前阶段声明的文件"
        try:
            path = _path(raw, self.permissions)
            try:
                info = path.stat()
            except FileNotFoundError:
                return None  # 新输出由 Write 创建；Read 自行返回文件不存在。
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return "工作流只允许访问没有硬链接的普通文件"
        except (FileCheckpointError, OSError):
            return "工作流文件超出受控工作区或经过链接"
        return None


class StageRead(_StagePaths, Read):
    pass


class StageWrite(_StagePaths, Write):
    pass
