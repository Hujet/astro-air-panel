"""下载/同步的本地落点规则(一处定义,浏览页与同步共用)。

默认把设备的目录结构镜像到下载根目录:

    下载\\AstroAirPanel\\<共享名>\\Plan\\Light\\M31\\M31_0012.fit

远端文件名里 Windows 不允许的字符换成 ``_``;``.``/``..`` 直接丢掉 ——
远端目录名不该有机会把文件写到根目录外面。
"""
from __future__ import annotations

from pathlib import Path

from astro_smb_app import settings

_BAD_CHARS = set('\\/:*?"<>|')


def safe_parts(remote: str) -> list[str]:
    out: list[str] = []
    for chunk in str(remote or "").replace("/", "\\").split("\\"):
        chunk = chunk.strip()
        if not chunk or chunk in (".", ".."):
            continue
        out.append("".join("_" if c in _BAD_CHARS else c for c in chunk))
    return out


def dir_for(share: str, remote_dir: str, *, root: Path | None = None) -> Path:
    base = root if root is not None else settings.download_root()
    return base.joinpath(share, *safe_parts(remote_dir))


def dest_for(share: str, remote_dir: str, name: str, *,
             root: Path | None = None) -> Path:
    return dir_for(share, remote_dir, root=root) / name
