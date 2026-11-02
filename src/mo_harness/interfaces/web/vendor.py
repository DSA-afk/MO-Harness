"""一次性获取代码查看器（Monaco），使面板可以在无网络时工作。

解包前，用 npm 注册表针对这一确切版本公布的 SHA-512 校验压缩包
（下方固定，原版记录读取日期为 2026-09-20）。仅保留 ``min/vs``。
这些文件不提交到仓库，保存在用户的数据目录，由面板从本地提供，
并从其内容安全策略中移除 CDN。
"""

from __future__ import annotations

import base64
import hashlib
import io
import shutil
import tarfile
from pathlib import Path

import httpx

MONACO_VERSION = "0.56.0"
TARBALL = f"https://registry.npmjs.org/monaco-editor/-/monaco-editor-{MONACO_VERSION}.tgz"
SHA512 = "sXboRm3BeBeLm938eaiyLMe0OxzfXIlZvbv4ir/jVgQy1zDhWjgmny0WoN45fuDKhCCQsYMbBJrv/A6jd8aCUg=="
PREFIX = "package/min/vs/"


class VendorError(Exception):
    pass


def monaco_dir() -> Path:
    # 保留冻结原版的用户数据目录，不随 Python 包名一起改名。
    share = Path.home() / ".local" / "share" / "agentforge-harness" / "vendor"
    return share / f"monaco-{MONACO_VERSION}"


def monaco_ready(root: Path | None = None) -> bool:
    # Web 服务通过 loader.js 是否存在判断 Monaco 资源是否就绪。
    return ((root or monaco_dir()) / "vs" / "loader.js").is_file()


def unpack(blob: bytes, root: Path) -> int:
    """先校验，再将 ``min/vs`` 解包到 ``root/vs``，返回写入文件数。"""
    # npm 的完整性摘要使用 SHA-512 摘要的 Base64 编码。
    # 校验发生在清理暂存目录和写入文件之前。
    digest = base64.b64encode(hashlib.sha512(blob).digest()).decode()
    if digest != SHA512:
        raise VendorError(
            f"monaco-editor {MONACO_VERSION} 的 sha512 不匹配：未解包任何内容"
        )

    # 先写入同级 .partial 目录，完成检查后再替换正式目录。
    staging = root.with_name(root.name + ".partial")
    shutil.rmtree(staging, ignore_errors=True)
    count = 0

    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for member in archive:
            # 只保留指定前缀下的普通文件，跳过目录和链接等条目。
            if not member.isfile() or not member.name.startswith(PREFIX):
                continue

            # 去掉包内前缀，再拒绝绝对路径和包含 .. 的路径。
            relative = Path(member.name[len(PREFIX) :])
            if relative.is_absolute() or ".." in relative.parts:
                raise VendorError(f"压缩包中存在不安全路径：{member.name}")

            target = staging / "vs" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                continue

            target.write_bytes(source.read())
            count += 1

    # 必需入口缺失时丢弃暂存目录，正式目录尚未替换。
    if not (staging / "vs" / "loader.js").is_file():
        shutil.rmtree(staging, ignore_errors=True)
        raise VendorError("压缩包中缺少 min/vs/loader.js")

    # 保留原版的删除后重命名顺序，不增加回滚或新的异常处理。
    shutil.rmtree(root, ignore_errors=True)
    staging.rename(root)
    return count


def vendor_monaco(root: Path | None = None) -> tuple[Path, int]:
    # root 可由调用方指定；未传入时使用固定版本对应的默认目录。
    root = root or monaco_dir()
    root.parent.mkdir(parents=True, exist_ok=True)

    try:
        # 保留同步下载、跟随重定向和 120 秒超时参数。
        response = httpx.get(TARBALL, follow_redirects=True, timeout=120.0)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        # HTTP 异常统一转换为 VendorError，并保留原异常链。
        raise VendorError(f"下载失败：{exc}") from exc

    # 解包异常继续按原边界传播，成功返回目录和文件数量。
    return root, unpack(response.content, root)


# 指挥中心界面：three.js 场景和设计使用的三套字体。
# 各压缩包使用 npm 公布的 SHA-512，原版记录读取日期为 2026-10-06。
# 只提取映射左侧的包内成员，并使用右侧名称保存。
DESIGN_VERSION = "1"
DESIGN_PACKAGES = (
    (
        "https://registry.npmjs.org/three/-/three-0.149.0.tgz",
        "tohpUxPDht0qExRLDTM8sjRLc5d9STURNrdnK3w9A+V4pxaTBfKWWT/IqtiLfg23Vfc3Z+ImNfvRw1/0CtxrkQ==",
        {"package/build/three.min.js": "three.min.js", "package/LICENSE": "LICENSE-three"},
    ),
    (
        "https://registry.npmjs.org/@fontsource-variable/bricolage-grotesque/-/bricolage-grotesque-5.3.0.tgz",
        "TLi9Q4hJjS2UvoTMRSS2nHu6c4R56lAw60NR9QYtVRCHn0XtsFpiEhNffZ8Glsoxu6wEEwLKBP8lb94J52PNBA==",
        {
            "package/files/bricolage-grotesque-latin-wght-normal.woff2": "bricolage.woff2",
            "package/LICENSE": "LICENSE-bricolage",
        },
    ),
    (
        "https://registry.npmjs.org/@fontsource/jetbrains-mono/-/jetbrains-mono-5.3.0.tgz",
        "fqDfB5I9f1p1TV486aUgB9t8zP84P0O1FtQR5Ol9vjwPy+S+EIGlVYm1cvj2W5shcZMTg2nZFdVMoH5wFu8a1A==",
        {
            "package/files/jetbrains-mono-latin-400-normal.woff2": "jetbrains-400.woff2",
            "package/files/jetbrains-mono-latin-500-normal.woff2": "jetbrains-500.woff2",
            "package/files/jetbrains-mono-latin-600-normal.woff2": "jetbrains-600.woff2",
            "package/LICENSE": "LICENSE-jetbrains-mono",
        },
    ),
    (
        "https://registry.npmjs.org/@fontsource/newsreader/-/newsreader-5.3.0.tgz",
        "AFR6ZKY89GNL+9qBI2P2+66NhD5bhOj/v6fsLnFYLM4E0JnMB1yKb+Ro8cA64i1hwAWoBfTq5CHJGWH1toLDkw==",
        {
            "package/files/newsreader-latin-400-italic.woff2": "newsreader-400-italic.woff2",
            "package/files/newsreader-latin-500-italic.woff2": "newsreader-500-italic.woff2",
            "package/LICENSE": "LICENSE-newsreader",
        },
    ),
)


def design_dir() -> Path:
    # 设计资源和 Monaco 资源共用 vendor 父目录。
    return monaco_dir().parent / f"design-{DESIGN_VERSION}"


def design_ready(root: Path | None = None) -> bool:
    root = root or design_dir()

    # 所有映射目标文件都必须存在，包括各资源包的许可证文件。
    return all((root / name).is_file() for *_, keep in DESIGN_PACKAGES for name in keep.values())


def unpack_members(blob: bytes, sha512: str, keep: dict[str, str], target: Path) -> int:
    """校验 blob，再将 keep 指定的成员按映射名称写入 target。"""
    digest = base64.b64encode(hashlib.sha512(blob).digest()).decode()
    if digest != sha512:
        raise VendorError(
            f"{next(iter(keep.values()))} 的 sha512 不匹配：未解包任何内容"
        )

    found = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        for member in archive:
            # 包内名称必须命中固定映射，并且成员必须是普通文件。
            name = keep.get(member.name)
            source = archive.extractfile(member) if name and member.isfile() else None
            if source is None:
                continue

            # 调用方已创建 target；输出名称来自 keep 的值。
            (target / name).write_bytes(source.read())
            found += 1

    # 按原版比较提取次数与映射条目数，不增加额外的去重逻辑。
    if found != len(keep):
        raise VendorError(f"压缩包缺少文件：找到 {found} 个，应有 {len(keep)} 个")
    return found


def vendor_design(root: Path | None = None) -> tuple[Path, int]:
    root = root or design_dir()

    # 四个资源包先统一写入暂存目录，成功后一起替换正式目录。
    staging = root.with_name(root.name + ".partial")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    count = 0

    try:
        # 按固定顺序下载，每个包使用各自的哈希与成员映射。
        for url, sha512, keep in DESIGN_PACKAGES:
            try:
                response = httpx.get(url, follow_redirects=True, timeout=120.0)
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise VendorError(f"下载失败：{exc}") from exc

            count += unpack_members(response.content, sha512, keep, staging)

    except VendorError:
        # 仅对 VendorError 清理暂存目录，其他异常保持原版传播边界。
        shutil.rmtree(staging, ignore_errors=True)
        raise

    # 所有资源包处理成功后，按原顺序替换目录并返回累计文件数。
    shutil.rmtree(root, ignore_errors=True)
    staging.rename(root)
    return root, count