"""Tycho-2 星表的**惰性加载与视场查询**(给构图/星图叠加用)。

星表本身由 :mod:`astro_smb.catalog` 管理(35.6 MB 打包格式、按需下载)。
这里只做两件事:

* **不在 UI 线程解析**:第一次查询前用 :func:`warm` 在工作线程里打开,
  打开后 :meth:`Catalog.cone` 的 2.5° 查询约 0.5 ms,可以直接在 UI 线程调;
* **单位统一**:对外一律 ``(ra_deg, dec_deg, vmag)``,ICRS/J2000,
  与 :mod:`astro_smb.astro` 一致;视场换算留给调用方(它知道 FOV 与旋转)。
"""
from __future__ import annotations

import logging
import threading

from astro_smb.catalog import Catalog, catalog_available

log = logging.getLogger(__name__)

_lock = threading.Lock()
_cat: Catalog | None = None
_tried = False
_loading = False


def available() -> bool:
    """磁盘上有没有星表文件(不代表已经加载)。"""
    return catalog_available()


def loaded() -> bool:
    return _cat is not None


def warm() -> None:
    """在工作线程里打开星表。重复调用无副作用。"""
    global _cat, _tried, _loading
    with _lock:
        if _cat is not None or _tried or _loading:
            return
        _loading = True

    def run():
        global _cat, _tried, _loading
        cat = None
        try:
            cat = Catalog.open()
        except Exception:                # noqa: BLE001 - 缺失/损坏都当没有
            log.debug("星表打开失败", exc_info=True)
        finally:
            with _lock:
                _cat, _tried, _loading = cat, True, False

    threading.Thread(target=run, name="tycho-load", daemon=True).start()


def reset() -> None:
    """星表下载完成后调用,让下一次 warm 重新打开。"""
    global _cat, _tried, _loading
    with _lock:
        _cat, _tried, _loading = None, False, False


def stars_near(ra_deg: float, dec_deg: float, radius_deg: float, *,
               max_mag: float = 11.0, limit: int = 900):
    """视场内的 Tycho 星:``[(ra_deg, dec_deg, vmag)]``;星表未加载返回 None。"""
    cat = _cat
    if cat is None:
        return None
    try:
        idx = cat.cone(ra_deg, dec_deg, radius_deg, max_mag=max_mag,
                       limit=limit)
        if idx.size == 0:
            return []
        ra = cat.ra[idx]
        dec = cat.dec[idx]
        vmag = cat.vmag[idx]
    except Exception:                    # noqa: BLE001 - 查询失败不该毁构图
        log.debug("星表查询失败", exc_info=True)
        return None
    return [(float(a), float(d), float(m)) for a, d, m in zip(ra, dec, vmag)]
