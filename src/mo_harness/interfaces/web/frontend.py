"""为 Web 服务和桌面窗口定位同一份前端发布资源。"""

from importlib.metadata import distribution
from pathlib import Path


def frontend_directory() -> Path:
    # 源码检出和可编辑安装直接读取顶层 frontend，开发时保存即可生效。
    source = Path(__file__).resolve()
    root = source.parents[4]
    if source.parents[3].name == "src" and (root / "frontend" / "index.html").is_file():
        return root / "frontend"

    # wheel 将资源安装到 share 目录。使用安装记录兼容虚拟环境与用户级安装。
    for entry in distribution("mo-harness").files or ():
        if entry.parts[-4:] == ("share", "mo-harness", "frontend", "index.html"):
            return Path(entry.locate()).parent
    raise FileNotFoundError("找不到 MO-Harness 工作台前端资源 frontend/index.html")
