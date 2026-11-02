"""Windows 盘符、大小写和 UNC 的纯路径归属；不访问任何共享或网络。"""

from pathlib import PureWindowsPath

import pytest

from mo_harness.security.paths import is_within


@pytest.mark.parametrize("target,root,expected", [
    ("D:/project", "D:/project", True),
    ("d:/PROJECT/sub/file.txt", "D:/project", True),
    ("D:/project-copy/file.txt", "D:/project", False),
    ("C:/project/file.txt", "D:/project", False),
    ("D:relative.txt", "D:/project", False),
    ("//server/share/project/a.txt", "//server/share/project", True),
    ("//SERVER/SHARE/PROJECT/a.txt", "//server/share/project", True),
    ("//other/share/project/a.txt", "//server/share/project", False),
    ("//server/other/project/a.txt", "//server/share/project", False),
    ("//server/share/project-copy/a.txt", "//server/share/project", False),
])
def test_windows_path_ownership_without_io(target, root, expected):
    assert is_within(PureWindowsPath(target), PureWindowsPath(root)) is expected
