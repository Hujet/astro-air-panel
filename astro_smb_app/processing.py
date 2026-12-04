"""本地天文图像处理核心(对齐 / 叠加 / 背景 / 曲线 / 降噪 / 导出)。

设计边界
--------
* **只依赖 numpy + Pillow + 标准库**,不引入 scipy/skimage/cv2
  (目标机器上没有,也不希望为几个函数拖一个科学计算栈进来)。
* 全部是**纯函数**:不读写全局状态、不缓存中间结果、不猜工作目录。
  每次调用拿到的输入和输出一一对应,方便在工作线程里跑、也方便单测。
* 失败一律抛 ``ValueError``(消息用中文说清楚是哪一步、哪个参数不合理),
  调用方(界面)只需要把消息显示出来,不用理解内部实现。

坐标与矩阵约定(很重要,别搞反)
--------------------------------
* 影像数组一律 numpy 惯例 ``(H, W)`` / ``(H, W, C)``,``x`` 是列、``y`` 是行。
* :func:`phase_shift` 返回的 ``(dy, dx)`` 表示 **img 相对 ref 的位移**,
  即 ``img(y, x) ≈ ref(y - dy, x - dx)``。
* :func:`similarity_from_stars` / :func:`phase_shift` 的配套矩阵都是
  **正向(源→目标)** 映射:``[x_target, y_target, 1]^T = M @ [x_src, y_src, 1]^T``。
* :func:`warp` 接收的就是这种**正向矩阵**,内部替调用方求逆(PIL 的
  ``Image.transform`` 要的是"目标坐标→源坐标")。所以把
  :func:`similarity_from_stars` 的结果直接丢给 :func:`warp` 就能把移动帧
  对齐到参考帧,不需要调用方自己 ``np.linalg.inv``。这是最容易踩的坑,
  因此在这里写死。
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from astro_smb.fitshdr import (
    BLOCK,
    MAX_HEADER_BLOCKS,
    header_read_hint,
    parse_fits_header,
)
from astro_smb.fitsimage import (
    FitsImageError,
    StretchParams,
    debayer_superpixel,
    decode_pixels,
    geometry_from_header,
    stretch,
)
from astro_smb.stars import StarList, detect_stars

__all__ = [
    "Frame",
    "read_frame",
    "phase_shift",
    "detect",
    "similarity_from_stars",
    "warp",
    "stack",
    "background_rbf",
    "curves_lut",
    "apply_lut",
    "denoise",
    "save_tiff",
    "save_png",
]


# ======================================================================= 常量

#: 相位相关做全分辨率 FFT 的像素上限;超过就分箱求粗位移,再全分辨率局部精修。
#: 26MP 全幅直接 rfft2 会同时活着两三份复数频谱(每份几百 MB),这里主动降级。
_MAX_FFT_PIXELS = 4_000_000

#: 读帧时统计/抽样上限,避免为了一帧中位数扫 2600 万像素。
_SAMPLE_CAP = 200_000

#: 1.4826 = 正态分布下 MAD → σ 的换算系数(median absolute deviation)。
_MAD_TO_SIGMA = 1.4826


# ======================================================================= 帧

@dataclass
class Frame:
    """一张已解码的 FITS 帧。

    ``data`` 是 ``float32`` 的 ``(H, W)``(单色)或 ``(H, W, 3)``(Bayer
    去马赛克后 / 彩色立方体)。**统一转 float32** 是为了后续对齐、叠加、
    背景拟合都走同一条数值路径;代价是 26MP 单色约 100MB,调用方如果要
    同时持有几十帧,应该改用路径并且一次只读一帧。
    """

    data: np.ndarray
    header: dict
    name: str


def _read_fits_header(path: Path):
    """按块增量读 FITS 头,避免把 52MB 文件整份读进内存。

    只读到 ``END`` 卡片为止;ASIAIR 的头通常一块 2880 字节就结束,
    个别带大量 HISTORY 的也不超过 ``MAX_HEADER_BLOCKS`` 块。
    """
    with open(path, "rb") as fh:
        probe = fh.read(BLOCK)
        while True:
            hdr = parse_fits_header(probe)
            if hdr.complete:
                return hdr
            if not probe.startswith(b"SIMPLE"):
                raise ValueError(f"不是 FITS 文件(缺少 SIMPLE 卡): {path.name}")
            need = header_read_hint(probe)
            if need <= 0:
                raise ValueError(f"FITS 头不完整(没读到 END 卡): {path.name}")
            if len(probe) >= BLOCK * MAX_HEADER_BLOCKS:
                raise ValueError(f"FITS 头超过 {MAX_HEADER_BLOCKS} 块仍未结束: {path.name}")
            chunk = fh.read(need)
            if not chunk:
                raise ValueError(f"FITS 头被截断: {path.name}")
            probe += chunk


def read_frame(path) -> Frame:
    """读一张 FITS → :class:`Frame`。

    * 有 ``BAYERPAT`` 且是单平面时用 **superpixel 去马赛克**(2×2 → 1 像素),
      输出 ``(H//2, W//2, 3)``。superpixel 不做插值,所以没有假色,也不会
      把 2600 万像素膨胀成三份——代价是分辨率减半(星点质心仍在单元中心)。
    * 已经是 ``NAXIS3 == 3`` 的彩色立方体直接使用,不再去马赛克。
    * 其他平面数(2、4、5...)没有统一定义,直接报错而不是猜。

    异常统一包装成中文 ``ValueError``:界面层不需要认识 ``FitsImageError``。
    """
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"找不到文件: {p}")
    try:
        hdr = _read_fits_header(p)
        geom = geometry_from_header(hdr)
        arr = decode_pixels(p, geom)
    except FitsImageError as exc:
        raise ValueError(f"读取 FITS 失败({p.name}): {exc}") from exc

    if geom.planes == 1:
        pattern = geom.bayer_effective
        if pattern is not None:
            try:
                arr = debayer_superpixel(arr, pattern)
            except FitsImageError as exc:
                raise ValueError(f"去马赛克失败({p.name}): {exc}") from exc
        data = np.asarray(arr, dtype=np.float32)
    elif geom.planes == 3:
        data = np.asarray(arr, dtype=np.float32)
    else:
        raise ValueError(
            f"不支持的平面数 NAXIS3={geom.planes}(只支持 1 或 3): {p.name}"
        )

    if data.ndim not in (2, 3) or (data.ndim == 3 and data.shape[2] != 3):
        raise ValueError(f"解码结果形状异常 {data.shape}: {p.name}")
    return Frame(data=np.ascontiguousarray(data, dtype=np.float32),
                 header=dict(hdr.cards), name=p.name)


# =================================================================== 平移对齐

def _as_plane2d(a, name: str) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float32)
    if arr.ndim != 2:
        raise ValueError(f"{name} 必须是二维平面,收到形状 {arr.shape}")
    if arr.size == 0:
        raise ValueError(f"{name} 为空数组")
    return arr


def _mean_subtract(a: np.ndarray) -> np.ndarray:
    """减均值。均值用 float64 累加,避免大面积亮背景时 float32 精度不足。"""
    mean = float(np.mean(a, dtype=np.float64))
    return (a - np.float32(mean)).astype(np.float32, copy=False)


def _hann2d(h: int, w: int) -> np.ndarray:
    """可分离的二维 Hann 窗。

    互相关走 FFT 时是**循环**相关,图像左右/上下边缘会"绕回来"互相干扰。
    Hann 把边缘压到 0,能显著压掉这种伪峰;对几十像素的小位移几乎没有偏置。
    """
    wy = np.hanning(h).astype(np.float32)
    wx = np.hanning(w).astype(np.float32)
    return wy[:, None] * wx[None, :]


def _parabolic_offset(corr: np.ndarray, iy: int, ix: int, axis: int) -> float:
    """在整数峰两侧做三点抛物线插值,求亚像素偏移。

    ``corr`` 是循环相关的原始数组,邻点用取模索引(峰值在 0 附近时左右
    会绕到 h-1/w-1)。分母接近 0(几乎平坦)时不插值,返回 0。
    """
    h, w = corr.shape
    if axis == 0:
        im, ip = (iy - 1) % h, (iy + 1) % h
        a, b, c = corr[im, ix], corr[iy, ix], corr[ip, ix]
    else:
        im, ip = (ix - 1) % w, (ix + 1) % w
        a, b, c = corr[iy, im], corr[iy, ix], corr[iy, ip]
    den = float(a) - 2.0 * float(b) + float(c)
    if abs(den) < 1e-20:
        return 0.0
    off = 0.5 * (float(a) - float(c)) / den
    # 抛物线顶点不应离中心超过半个格点;超过说明三点的不是同一座峰。
    return float(np.clip(off, -0.5, 0.5))


def _fft_peak(ref: np.ndarray, img: np.ndarray, max_shift: int):
    """全图(或分箱后)FFT 互相关,返回带亚像素的 (dy, dx) 与相关面。

    约定 ``img(y,x) ≈ ref(y-dy, x-dx)``。用 ``rfft2(img)·conj(rfft2(ref))``:
    ``ifft`` 后的峰值正好落在 +d,不需要再猜符号(单测钉死)。
    """
    h, w = ref.shape
    win = _hann2d(h, w)
    F = np.fft.rfft2(img * win)
    G = np.fft.rfft2(ref * win)
    corr = np.fft.irfft2(F * np.conj(G), s=(h, w)).astype(np.float32, copy=False)

    # fftshift 后零位移落在 (h//2, w//2)(奇偶尺寸都一样)。
    shifted = np.fft.fftshift(corr)
    cy, cx = h // 2, w // 2
    m = int(max(1, min(max_shift, min(h, w) // 2 - 1)))
    sub = shifted[cy - m:cy + m + 1, cx - m:cx + m + 1]
    iy0, ix0 = np.unravel_index(int(np.argmax(sub)), sub.shape)
    # 这里拿到的是 **fftshift 后** 的下标,先换成"相对零位移"的有符号位移,
    # 再映射回原始相关面的下标做抛物线(原始面的 0 下标才是零位移)。
    sy_int = int(iy0) - m
    sx_int = int(ix0) - m
    iy_raw = sy_int % h
    ix_raw = sx_int % w

    sy = float(sy_int) + _parabolic_offset(corr, iy_raw, ix_raw, axis=0)
    sx = float(sx_int) + _parabolic_offset(corr, iy_raw, ix_raw, axis=1)
    return sy, sx, corr


def _region_pearson(ref: np.ndarray, img: np.ndarray,
                    r0: int, r1: int, c0: int, c1: int,
                    dy: int, dx: int) -> float:
    """在 ref 的矩形区域内、按整数位移 (dy,dx) 计算皮尔逊相关系数。

    ref 的像素 (y,x) 对应 img 的 (y+dy, x+dx);只统计两边都落在图内的区域。
    这比用 FFT 相关面的峰值当"置信度"更直观:纯平移时它接近 1。
    """
    h, w = ref.shape
    ry0 = max(int(r0), -int(dy), 0)
    ry1 = min(int(r1), h - int(dy))
    rx0 = max(int(c0), -int(dx), 0)
    rx1 = min(int(c1), w - int(dx))
    if ry1 - ry0 < 4 or rx1 - rx0 < 4:
        return 0.0
    a = ref[ry0:ry1, rx0:rx1].astype(np.float64, copy=False)
    b = img[ry0 + dy:ry1 + dy, rx0 + dx:rx1 + dx].astype(np.float64, copy=False)
    a = a - a.mean()
    b = b - b.mean()
    denom = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    if denom <= 0.0:
        return 0.0
    return float((a * b).sum() / denom)


def _bin_factor(h: int, w: int) -> int:
    n = h * w
    if n <= _MAX_FFT_PIXELS:
        return 1
    return int(math.ceil(math.sqrt(n / float(_MAX_FFT_PIXELS))))


def _bin_mean(a: np.ndarray, factor: int) -> np.ndarray:
    """整数倍分箱平均(只用来求粗位移,不影响最终精度)。"""
    if factor <= 1:
        return a
    h, w = a.shape
    h2, w2 = h // factor, w // factor
    if h2 < 8 or w2 < 8:
        return a
    block = a[:h2 * factor, :w2 * factor]
    return block.reshape(h2, factor, w2, factor).mean(axis=(1, 3), dtype=np.float32)


def _refine_shift(ref: np.ndarray, img: np.ndarray,
                  est_y: float, est_x: float) -> tuple[float, float]:
    """分箱粗位移 → 全分辨率局部精修(±2 像素网格 + 抛物线)。

    分箱会把亚像素质心压扁,乘回去能到 1 像素以内;再用原图在中心区域
    做 5×5 的皮尔逊相关搜索,最后抛物线插值。中心区域最多 200 万像素,
    26MP 全幅也只扫一小块,内存和耗时都可控。
    """
    h, w = ref.shape
    n = h * w
    shrink = math.sqrt(n / 2_000_000.0) if n > 2_000_000 else 1.0
    hh = max(16, int(h / shrink))
    ww = max(16, int(w / shrink))
    r0 = (h - hh) // 2
    c0 = (w - ww) // 2
    r1, c1 = r0 + hh, c0 + ww

    by, bx = int(round(est_y)), int(round(est_x))
    grid: dict[tuple[int, int], float] = {}
    best = (by, bx, -2.0)
    for oy in range(by - 2, by + 3):
        for ox in range(bx - 2, bx + 3):
            s = _region_pearson(ref, img, r0, r1, c0, c1, oy, ox)
            grid[(oy, ox)] = s
            if s > best[2]:
                best = (oy, ox, s)
    byy, bxx, _ = best

    def vertex(center: int, axis: int) -> float:
        if axis == 0:
            key = lambda v: (v, bxx)
        else:
            key = lambda v: (byy, v)
        a = grid.get(key(center - 1))
        b = grid.get(key(center))
        c = grid.get(key(center + 1))
        if a is None or b is None or c is None:
            return 0.0
        den = a - 2.0 * b + c
        if abs(den) < 1e-20:
            return 0.0
        return float(np.clip(0.5 * (a - c) / den, -0.5, 0.5))

    return float(byy) + vertex(byy, 0), float(bxx) + vertex(bxx, 1)


def phase_shift(ref, img, *, max_shift: int | None = None):
    """用 FFT 互相关估计 ``img`` 相对 ``ref`` 的平移 ``(dy, dx, score)``。

    参数
    ----
    ref, img
        同尺寸二维平面。函数内部会**自己减均值**,调用方不必预处理;
        传进来已减均值也不会出错(均值≈0)。
    max_shift
        只在 ±max_shift 范围内找峰,默认半幅不到一点。限制搜索范围既能
        避免远处伪峰,也能让真实的小位移更稳。

    返回
    ----
    ``(dy, dx, score)``:位移为浮点亚像素;``score`` 是整数峰处两图的
    皮尔逊相关系数并截到 ``[0, 1]``,可作为"这次对齐能不能信"的门槛。

    精度与代价
    ----------
    * 小图(≤400 万像素)全分辨率 FFT + 三点抛物线,亚像素误差通常 < 0.1 px;
    * 大图先整数分箱求粗位移,再在原图中心区域做 5×5 局部相关精修,
      峰值内存与图像的几倍成比例,而不是几十份频谱。
    """
    ref2 = _as_plane2d(ref, "ref")
    img2 = _as_plane2d(img, "img")
    if ref2.shape != img2.shape:
        raise ValueError(f"ref 与 img 尺寸不一致: {ref2.shape} vs {img2.shape}")
    h, w = ref2.shape
    if h < 8 or w < 8:
        raise ValueError(f"图像太小,无法做平移估计: {ref2.shape}")

    m = min(h, w) // 2 - 1
    if max_shift is None:
        max_shift = m
    max_shift = int(max_shift)
    if max_shift < 1:
        raise ValueError(f"max_shift 必须 ≥ 1,收到 {max_shift}")
    max_shift = min(max_shift, m)

    r = _mean_subtract(ref2)
    i = _mean_subtract(img2)
    factor = _bin_factor(h, w)
    if factor == 1:
        dy, dx, _ = _fft_peak(r, i, max_shift)
    else:
        rb = _mean_subtract(_bin_mean(r, factor))
        ib = _mean_subtract(_bin_mean(i, factor))
        coarse_max = max(1, min(max_shift, min(rb.shape) // 2 - 1))
        dy_c, dx_c, _ = _fft_peak(rb, ib, coarse_max)
        dy, dx = _refine_shift(r, i, dy_c * factor, dx_c * factor)

    score = _region_pearson(r, i, 0, h, 0, w, int(round(dy)), int(round(dx)))
    return float(dy), float(dx), float(np.clip(score, 0.0, 1.0))


# =================================================================== 星点检测

def detect(plane, *, box: int = 64, max_stars: int = 800,
           threshold: float = 5.0, **kwargs) -> StarList:
    """对单色平面做星点检测,返回 :class:`~astro_smb.stars.StarList`。

    薄封装 :func:`astro_smb.stars.detect_stars`:
    背景块默认 64 像素(和板解算、形状统计的默认口径一致),
    只保留最亮的 800 颗(对齐/解算都用不到更多,早截断省内存)。

    彩色帧请先取绿通道或灰度平面再调用——在原始 CFA 上直接提星会把
    R/G/B 灵敏度差当成大量伪峰(详见 ``astro_smb.stars`` 模块说明)。
    """
    a = np.asarray(plane)
    if a.ndim != 2:
        raise ValueError(f"detect 需要二维单色平面,收到形状 {a.shape}")
    if a.size == 0:
        raise ValueError("detect 收到空平面")
    try:
        return detect_stars(a, box=int(box), max_stars=int(max_stars),
                            threshold=float(threshold), **kwargs)
    except ValueError:
        raise
    except Exception as exc:  # 防御:把底层意外异常也变成中文 ValueError
        raise ValueError(f"星点检测失败: {exc}") from exc


# =============================================================== 相似变换对齐

def _positions(stars) -> np.ndarray:
    """StarList → (N,2) 的 (x,y);也接受裸 (N,2) 数组,方便单测/自定义源。"""
    if isinstance(stars, StarList):
        arr = stars.positions
    else:
        arr = np.asarray(stars, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] != 2:
            raise ValueError(f"星点坐标必须是 (N,2) 数组,收到 {arr.shape}")
    arr = np.asarray(arr, dtype=np.float64)
    if arr.size == 0:
        return np.zeros((0, 2), dtype=np.float64)
    if not np.all(np.isfinite(arr)):
        keep = np.all(np.isfinite(arr), axis=1)
        arr = arr[keep]
    return arr


def _candidate_pairs(ref_xy: np.ndarray, mov_xy: np.ndarray,
                     ratio: float) -> list[tuple[int, int]]:
    """最近邻比例检验(Lowe ratio)+ 互为最近邻,先砍掉明显不对的配对。

    为什么不一上来就暴力全排列:800×800 的全排列模型组合是组合爆炸,
    而且绝大多数配对从几何上一眼就是错的。取每个移动星点的最近两个参考
    星点,只有 ``d1/d2 <= ratio`` 且互为最近邻时才留作候选;真正的异常
    交给后面的 RANSAC 处理。
    """
    m, r = len(mov_xy), len(ref_xy)
    if m < 1 or r < 2:
        return []
    # (M, R) 的平方距离;两三千颗星也就几 MB,一次性算完比逐点循环快得多。
    d2 = ((mov_xy[:, None, :] - ref_xy[None, :, :]) ** 2).sum(axis=2)
    nearest = np.argmin(d2, axis=1)
    nearest_of_ref = np.argmin(d2, axis=0)
    if r >= 2:
        # partition 只要最小的两个,不用整行排序。
        two = np.partition(d2, 1, axis=1)[:, :2]
        d1 = np.sqrt(two[:, 0])
        d2s = np.sqrt(two[:, 1])
    else:
        d1 = np.sqrt(d2[:, 0])
        d2s = d1 * 2.0

    mutual = nearest_of_ref[nearest] == np.arange(m)
    with np.errstate(divide="ignore", invalid="ignore"):
        ok = (d2s > 0) & (d1 <= ratio * d2s) & mutual
    pairs = [(int(i), int(nearest[i])) for i in np.flatnonzero(ok)]
    if len(pairs) < 3:
        # 互为最近邻在旋转/缩放稍大时可能太严格;退回只做比例检验。
        with np.errstate(divide="ignore", invalid="ignore"):
            ok2 = (d2s > 0) & (d1 <= ratio * d2s)
        pairs = [(int(i), int(nearest[i])) for i in np.flatnonzero(ok2)]
    return pairs


def _fit_similarity(src: np.ndarray, dst: np.ndarray):
    """最小二乘拟合相似变换 ``dst = s·R·src + t``(Umeyama,禁止镜像)。

    ``src`` / ``dst`` 是 (N,2) 行向量。返回 3×3 正向矩阵,退化时返回 None。
    """
    n = len(src)
    if n < 2:
        return None
    mu_s = src.mean(axis=0)
    mu_d = dst.mean(axis=0)
    sc = src - mu_s
    dc = dst - mu_d
    var_s = float((sc * sc).sum())
    if not np.isfinite(var_s) or var_s <= 1e-12:
        return None  # 源点全部重合,旋转/尺度无从定义
    # H = Σ src_c · dst_c^T(2×2);SVD 给出最优旋转。
    H = sc.T @ dc
    try:
        U, S, Vt = np.linalg.svd(H)
    except np.linalg.LinAlgError:
        return None
    D = np.eye(2)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        D[1, 1] = -1.0  # 反射解不是相似变换,强制换成旋转
    R = Vt.T @ D @ U.T
    scale = float((S * np.array([D[0, 0], D[1, 1]])).sum() / var_s)
    if not np.isfinite(scale) or scale <= 0:
        return None
    t = mu_d - scale * (R @ mu_s)
    M = np.eye(3, dtype=np.float64)
    M[:2, :2] = scale * R
    M[:2, 2] = t
    if not np.all(np.isfinite(M)):
        return None
    return M


def _transform_points(M: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return pts @ M[:2, :2].T + M[:2, 2]


def similarity_from_stars(ref_stars, mov_stars, *,
                          ratio: float = 0.8,
                          threshold: float = 2.0,
                          iterations: int = 500,
                          seed: int = 0):
    """用星点坐标求 **平移 + 旋转 + 缩放** 的相似变换。

    返回 ``(matrix3x3, ok)``:

    * ``matrix`` 是正向矩阵 ``ref = M · mov``(直接喂给 :func:`warp`);
    * ``ok`` 只有在**候选对 ≥ 3 且最终内点 ≥ 6** 时才为 ``True``。
      不满足时仍返回当前最好的估计(可能是单位阵),由调用方决定是否采用。

    流程(为什么这样排)
    ------------------
    1. **最近邻比例筛选**:先砍掉明显错误的配对,避免全排列组合爆炸;
    2. **RANSAC(3 点采样)**:3 个点提供 6 个方程,足以稳健地拟合 4 个
       自由度(尺度/旋转/两个平移),又能容忍少量误配对;
    3. **最小二乘精化**:用全部内点重新拟合 2~3 轮,把采样带来的噪声抹平。

    ``threshold`` 是内点残差门限(像素)。星点质心通常好于 1 像素,2 像素
    在不损失鲁棒性的前提下能容忍轻微非刚性(视场旋转/大气折射)。
    """
    ref_xy = _positions(ref_stars)
    mov_xy = _positions(mov_stars)
    identity = np.eye(3, dtype=np.float64)
    if len(ref_xy) < 2 or len(mov_xy) < 2:
        return identity, False
    if not (0.0 < float(ratio) < 1.0):
        raise ValueError(f"ratio 必须在 (0,1) 内,收到 {ratio}")
    if not math.isfinite(threshold) or threshold <= 0:
        raise ValueError(f"threshold 必须为正有限数,收到 {threshold}")

    pairs = _candidate_pairs(ref_xy, mov_xy, float(ratio))
    n_pairs = len(pairs)
    if n_pairs < 3:
        return identity, False

    src = np.array([mov_xy[i] for i, _ in pairs], dtype=np.float64)
    dst = np.array([ref_xy[j] for _, j in pairs], dtype=np.float64)

    rng = np.random.default_rng(int(seed))
    best_mask = None
    best_count = 0
    max_iter = max(1, int(iterations))
    for _ in range(max_iter):
        idx = rng.choice(n_pairs, size=3, replace=False)
        M = _fit_similarity(src[idx], dst[idx])
        if M is None:
            continue
        pred = _transform_points(M, src)
        res = np.linalg.norm(pred - dst, axis=1)
        inl = res < float(threshold)
        count = int(inl.sum())
        if count > best_count:
            best_count = count
            best_mask = inl
            if count == n_pairs:
                break  # 全部点都是内点,没必要继续抽样

    if best_mask is None:
        # RANSAC 一个模型都没拟合出来,用全部候选做一次最小二乘兜底。
        best_mask = np.ones(n_pairs, dtype=bool)
        best_count = n_pairs

    # 用内点做最小二乘精化;迭代到内点集合稳定(最多 4 轮)。
    for _ in range(4):
        if int(best_mask.sum()) < 3:
            break
        M = _fit_similarity(src[best_mask], dst[best_mask])
        if M is None:
            break
        pred = _transform_points(M, src)
        res = np.linalg.norm(pred - dst, axis=1)
        new_mask = res < float(threshold)
        new_count = int(new_mask.sum())
        if new_count == best_count and np.array_equal(new_mask, best_mask):
            best_mask = new_mask
            best_count = new_count
            break
        best_mask = new_mask
        best_count = new_count

    M = _fit_similarity(src[best_mask], dst[best_mask]) if best_mask.sum() >= 3 else None
    if M is None:
        return identity, False
    return M, bool(best_count >= 6)


# =================================================================== 重采样

def _warp_plane(plane: np.ndarray, coeff) -> np.ndarray:
    """单通道 float32 的仿射重采样(PIL mode "F",双线性,边界填 0)。"""
    from PIL import Image

    im = Image.fromarray(np.ascontiguousarray(plane, dtype=np.float32))
    out = im.transform(
        im.size,
        Image.Transform.AFFINE,
        tuple(float(c) for c in coeff),
        resample=Image.Resampling.BILINEAR,
        fill=0.0,
    )
    return np.asarray(out, dtype=np.float32)


def warp(img, matrix) -> np.ndarray:
    """按 **正向** 3×3 矩阵把图像双线性重采样到目标坐标系。

    ``matrix`` 把源坐标映射到目标坐标(与 :func:`similarity_from_stars`
    的返回值一致);内部取逆后交给 PIL —— 因为 ``Image.transform`` 的
    AFFINE 矩阵定义是"目标像素 → 源像素"。

    * ``float32`` 用 PIL 的 ``"F"`` 模式;彩色按通道分别变换再拼回;
    * 输出与输入同尺寸,落在源图外的区域填 **0**;
    * 双线性插值对旋转/缩放会有轻微高频损失(没有 Lanczos),但速度快、
      不会出现振铃,适合叠加前的帧对齐。
    """
    a = np.asarray(img, dtype=np.float32)
    if a.ndim not in (2, 3):
        raise ValueError(f"warp 只支持 (H,W) 或 (H,W,C),收到 {a.shape}")
    M = np.asarray(matrix, dtype=np.float64)
    if M.shape == (2, 3):
        M = np.vstack([M, np.array([0.0, 0.0, 1.0])])
    if M.shape != (3, 3):
        raise ValueError(f"变换矩阵必须是 3×3 或 2×3,收到 {M.shape}")
    if not np.all(np.isfinite(M)):
        raise ValueError("变换矩阵含 NaN/Inf")
    try:
        inv = np.linalg.inv(M)
    except np.linalg.LinAlgError as exc:
        raise ValueError(f"变换矩阵不可逆: {M.tolist()}") from exc
    coeff = (inv[0, 0], inv[0, 1], inv[0, 2],
             inv[1, 0], inv[1, 1], inv[1, 2])

    if a.ndim == 2:
        return _warp_plane(a, coeff)
    out = np.empty_like(a, dtype=np.float32)
    for c in range(a.shape[2]):
        out[:, :, c] = _warp_plane(a[:, :, c], coeff)
    return out


# ======================================================================= 叠加

def _median_sample(a: np.ndarray) -> float:
    """等距抽样后的中位数(确定性抽样,同一个数组永远给同一个值)。"""
    flat = np.asarray(a, dtype=np.float32).reshape(-1)
    if flat.size > _SAMPLE_CAP:
        step = int(math.ceil(flat.size / _SAMPLE_CAP))
        flat = flat[::step]
    flat = flat[np.isfinite(flat)]
    if flat.size == 0:
        return 0.0
    return float(np.median(flat))


def _combine_chunk(stack: np.ndarray, mode: str, sigma: float) -> np.ndarray:
    """对一块 ``(rows, W, N)`` 的栈做合成。

    sigma 模式的内存顺序经过安排:中位与偏差各只算一次(偏差数组就地取
    绝对值),野值判定后**就地**改写栈、清零被剔除的帧,再求和。除了
    ``median`` 内部必须的排序副本外,不再额外复制与栈同大的数组。
    """
    if mode == "mean":
        return stack.mean(axis=2)
    if mode == "median":
        return np.median(stack, axis=2)

    med = np.median(stack, axis=2)
    dev = stack - med[:, :, None]
    np.abs(dev, out=dev)
    mad = np.median(dev, axis=2)
    thr = np.float32(sigma * _MAD_TO_SIGMA) * mad
    mask = dev > thr[:, :, None]      # True = 野值,要剔除
    del dev
    np.logical_not(mask, out=mask)    # 翻成 True = 保留
    count = mask.sum(axis=2).astype(np.float32)
    stack *= mask                      # 野值就地清零
    total = stack.sum(axis=2)
    mean = np.divide(total, np.maximum(count, np.float32(1.0)),
                     out=total, dtype=np.float32)
    # 剔除后不足 2 帧时,中位数比"只剩 1 帧的均值"更稳。
    out = np.where(count >= 2.0, mean, med)
    return out.astype(np.float32, copy=False)


def stack(frames, mode: str = "sigma", sigma: float = 3.0,
          chunk_rows: int = 256, progress=None, normalize: bool = True) -> np.ndarray:
    """把多帧线性影像叠加成一张。

    参数
    ----
    frames
        帧的序列。元素可以是 numpy 数组、:class:`Frame` 或 FITS 路径;
        所有帧尺寸/通道数必须一致。
    mode
        ``"mean"`` 直接平均(内存最省,对热像素/宇宙线最敏感);
        ``"median"`` 中位数(最稳但需要排序副本);
        ``"sigma"`` 先做 σ-clip 再取均值(默认,兼顾信噪与剔除野值)。
    sigma
        sigma-clip 门限,单位是 MAD 换算后的 σ。
    chunk_rows
        **分块行数**。一次只构造 ``chunk_rows × W × N``(彩色再乘通道数)
        的栈,26MP×50 帧不会整幅进内存;默认 256 行对应约 320MB 的 float32
        临时栈(单通道),是内存与循环次数的折中。
    progress
        可选回调 ``progress(done_rows, total_rows)``,每完成一批行调用一次;
        界面据此更新进度条。回调里抛异常会原样传播。
    normalize
        每帧先除以**各自的中位数**再叠加,消除透明度/薄云造成的整体亮度漂移。
        叠加完成后乘回"各帧中位数的中位数",因此输出大致仍在原始 ADU 量级。

    返回
    ----
    ``float32`` 的 ``(H, W)`` 或 ``(H, W, C)`` 数组,形状与输入帧一致。
    """
    if mode not in ("mean", "median", "sigma"):
        raise ValueError(f"不支持的叠加模式 {mode!r}(可选 mean/median/sigma)")
    if mode == "sigma" and (not math.isfinite(float(sigma)) or float(sigma) <= 0):
        raise ValueError(f"sigma 必须为正有限数,收到 {sigma}")
    chunk_rows = int(chunk_rows)
    if chunk_rows < 1:
        raise ValueError(f"chunk_rows 必须 ≥ 1,收到 {chunk_rows}")

    seq = list(frames)
    if not seq:
        raise ValueError("没有可叠加的帧")

    arrs: list[np.ndarray] = []
    shape = None
    for k, f in enumerate(seq):
        if isinstance(f, Frame):
            a = f.data
        elif isinstance(f, (str, os.PathLike)):
            a = read_frame(f).data
        else:
            a = np.asarray(f, dtype=np.float32)
        if a.ndim not in (2, 3):
            raise ValueError(f"第 {k + 1} 帧形状 {a.shape} 不是二维或三通道影像")
        if shape is None:
            shape = a.shape
        elif a.shape != shape:
            raise ValueError(f"第 {k + 1} 帧尺寸 {a.shape} 与首帧 {shape} 不一致")
        arrs.append(a)

    h, w = int(shape[0]), int(shape[1])
    color = len(shape) == 3
    nch = int(shape[2]) if color else 1
    n = len(arrs)

    scales = np.ones(n, dtype=np.float64)
    if normalize:
        for i, a in enumerate(arrs):
            med = _median_sample(a)
            scales[i] = med if (math.isfinite(med) and abs(med) > 1e-12) else 1.0
    global_scale = np.float32(float(np.median(scales)))

    out = np.empty((h, w, nch) if color else (h, w), dtype=np.float32)
    step = chunk_rows
    for y0 in range(0, h, step):
        y1 = min(h, y0 + step)
        rows = y1 - y0
        for c in range(nch):
            # (rows, W, N) —— 这就是整个函数唯一的"大数组"。
            st = np.empty((rows, w, n), dtype=np.float32)
            for i, a in enumerate(arrs):
                block = a[y0:y1] if not color else a[y0:y1, :, c]
                np.divide(block, np.float32(scales[i]),
                          out=st[:, :, i], dtype=np.float32)
            res = _combine_chunk(st, mode, float(sigma))
            res *= global_scale
            if color:
                out[y0:y1, :, c] = res
            else:
                out[y0:y1] = res
        if progress is not None:
            progress(y1, h)
    return out


# =============================================================== RBF 背景提取

def background_rbf(img, box, grid: int = 12, smooth: float = 1.0,
                   sigma: float | None = None,
                   min_samples: int = 6):
    """只用用户框选区域采样,拟合全幅 RBF + 一次多项式背景。

    参数
    ----
    img
        二维单色影像。
    box
        ``(x0, y0, x1, y1)``,闭开区间(与 numpy 切片一致,``x1``/``y1`` 不含)。
        界面里"画框做背景提取"传的就是这个;只在这个框内取采样点,框外
        没有星/星云干扰,背景模型才不会被信号拉歪。
    grid
        每个方向划分的块数(默认 12 → 最多 144 个采样点)。块内取**中位**,
        对残留星点/热像素不敏感。
    smooth
        核宽缩放。1.0 时核宽默认是块间距的 1.5 倍,保证相邻采样点有重叠;
        >1 更平滑,<1 更贴近局部起伏。
    sigma
        可选,**像素单位**的核宽;不传则按 ``1.5 × 块间距 × smooth`` 自动定。
    min_samples
        至少需要多少个有效采样点;框太小/全是 NaN 时提前报错。

    模型
    ----
    ``B(x,y) = Σ w_i · exp(-||p - c_i||² / 2σ²) + a0 + a1·u + a2·v``
    (u,v 是以框为基准归一化的坐标)。RBF 负责局部起伏,一次多项式兜住
    大尺度梯度;两者一起解一个 ``(N+3)×(N+3)`` 的线性方程组。
    坐标做了归一化、并对核矩阵对角线加极小 ridge,避免 144 个点挤在一起
    时病态;如果条件数仍然过大或解出现 NaN,直接抛 ``ValueError``,
    而不是把一张"看起来扣过头"的图交给用户。

    返回 ``(corrected, model)``:都覆盖全幅,``corrected = img - model``。
    框外像素同样会被校正(模型是全局的),这是背景提取的常规语义。
    """
    a = np.asarray(img, dtype=np.float32)
    if a.ndim != 2:
        raise ValueError(f"background_rbf 需要二维单色影像,收到形状 {a.shape}")
    h, w = a.shape
    try:
        x0, y0, x1, y1 = (int(round(float(v))) for v in box)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"box 必须是 (x0, y0, x1, y1),收到 {box!r}") from exc
    x0, x1 = sorted((max(0, min(w, x0)), max(0, min(w, x1))))
    y0, y1 = sorted((max(0, min(h, y0)), max(0, min(h, y1))))
    if x1 - x0 < 4 or y1 - y0 < 4:
        raise ValueError(f"背景采样框太小: {(x0, y0, x1, y1)}")

    grid = int(grid)
    if grid < 2:
        raise ValueError(f"grid 必须 ≥ 2,收到 {grid}")
    if not math.isfinite(float(smooth)) or float(smooth) <= 0:
        raise ValueError(f"smooth 必须为正有限数,收到 {smooth}")

    # 以最长的边归一化,保持 x/y 方向等距(否则椭圆核会把各向异性引入背景)。
    span = float(max(x1 - x0, y1 - y0))
    cu0 = ((x0 + x1) * 0.5 - x0) / span
    cv0 = ((y0 + y1) * 0.5 - y0) / span

    gx = np.linspace(x0, x1, grid + 1).astype(np.int64)
    gy = np.linspace(y0, y1, grid + 1).astype(np.int64)
    centres: list[tuple[float, float, float]] = []
    for i in range(grid):
        ya, yb = int(gy[i]), int(gy[i + 1])
        if yb <= ya:
            continue
        for j in range(grid):
            xa, xb = int(gx[j]), int(gx[j + 1])
            if xb <= xa:
                continue
            block = a[ya:yb, xa:xb]
            vals = block[np.isfinite(block)]
            if vals.size == 0:
                continue
            cx = (xa + xb - 1) * 0.5
            cy = (ya + yb - 1) * 0.5
            centres.append(((cx - x0) / span, (cy - y0) / span,
                            float(np.median(vals))))

    n = len(centres)
    if n < int(min_samples):
        raise ValueError(
            f"背景采样点不足:只有 {n} 个(需要 ≥ {min_samples});请扩大采样框或减小 grid"
        )

    cu = np.array([p[0] for p in centres], dtype=np.float64)
    cv = np.array([p[1] for p in centres], dtype=np.float64)
    vals = np.array([p[2] for p in centres], dtype=np.float64)

    spacing = 1.0 / float(grid)  # 归一化坐标下的典型块间距
    sigma_n = (float(sigma) / span if sigma is not None else 1.5 * spacing)
    sigma_n *= float(smooth)
    if not math.isfinite(sigma_n) or sigma_n <= 0:
        raise ValueError(f"RBF 核宽非法: {sigma_n}")

    # 高斯核 K 与一次多项式 P 拼成带约束的对称系统。
    du = cu[:, None] - cu[None, :]
    dv = cv[:, None] - cv[None, :]
    K = np.exp(-0.5 * (du * du + dv * dv) / (sigma_n * sigma_n))
    ridge = 1e-8 * max(float(np.trace(K)) / n, 1e-12)
    K[np.diag_indices(n)] += ridge
    P = np.column_stack([np.ones(n), cu - cu0, cv - cv0])

    A = np.zeros((n + 3, n + 3), dtype=np.float64)
    A[:n, :n] = K
    A[:n, n:] = P
    A[n:, :n] = P.T
    rhs = np.concatenate([vals, np.zeros(3, dtype=np.float64)])

    cond = np.linalg.cond(A)
    if not math.isfinite(float(cond)) or float(cond) > 1e12:
        raise ValueError(
            f"RBF 背景方程组病态(cond={cond:.3g});请增大 sigma 或减小 grid"
        )
    try:
        weights = np.linalg.solve(A, rhs)
    except np.linalg.LinAlgError as exc:
        raise ValueError("RBF 背景方程组无法求解(矩阵奇异)") from exc
    if not np.all(np.isfinite(weights)):
        raise ValueError("RBF 背景求解结果含 NaN/Inf,请检查采样框/核宽")
    rbf_w = weights[:n]
    poly = weights[n:]

    model = np.empty((h, w), dtype=np.float32)
    u_full = (np.arange(w, dtype=np.float64) - x0) / span
    # 逐行求值:每行只展开 (W, N) 的核矩阵,26MP 全幅也不会出现
    # rows×W×N 的三维临时数组(那会是几个 GB)。
    for r in range(h):
        v = (r - y0) / span
        du = u_full[:, None] - cu[None, :]          # (W, N)
        dv = v - cv                                  # (N,)
        k_row = np.exp(-0.5 * (du * du + dv[None, :] * dv[None, :])
                       / (sigma_n * sigma_n))
        poly_row = (poly[0]
                    + poly[1] * (u_full - cu0)
                    + poly[2] * (v - cv0))
        model[r] = k_row @ rbf_w + poly_row
    corrected = a - model
    return corrected.astype(np.float32, copy=False), model


# ======================================================================= 曲线

def _pchip_edge_slope(h0: float, h1: float, d0: float, d1: float) -> float:
    """PCHIP 端点斜率(scipy 同款单边公式),再按保形条件裁剪。"""
    d = ((2.0 * h0 + h1) * d0 - h0 * d1) / (h0 + h1)
    if d * d0 <= 0.0:
        return 0.0
    if d0 * d1 < 0.0 and abs(d) > 3.0 * abs(d0):
        return 3.0 * d0
    return d


def _pchip_slopes(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Fritsch–Carlson 单调三次插值的节点导数。

    与普通 Catmull-Rom 不同,这里在每段内部用"斜率同号才取调和平均、
    异号置 0"的规则,保证插值结果不会在数据单调时冲出上下界
    —— 图像曲线最忌讳的就是曲线自己制造过冲/反转。
    """
    n = len(x)
    h = np.diff(x)
    delta = np.diff(y) / h
    d = np.zeros(n, dtype=np.float64)
    if n == 2:
        d[:] = delta[0]
        return d
    for i in range(1, n - 1):
        if delta[i - 1] * delta[i] <= 0.0:
            d[i] = 0.0
        else:
            w1 = 2.0 * h[i] + h[i - 1]
            w2 = h[i] + 2.0 * h[i - 1]
            d[i] = (w1 + w2) / (w1 / delta[i - 1] + w2 / delta[i])
    d[0] = _pchip_edge_slope(h[0], h[1], delta[0], delta[1])
    d[-1] = _pchip_edge_slope(h[-1], h[-2], delta[-1], delta[-2])
    return d


def curves_lut(points, n: int = 4096) -> np.ndarray:
    """把一条单调曲线 ``[(x, y), ...]`` 采样成 ``n`` 点 LUT。

    * ``x`` 必须严格递增且在 ``[0, 1]``;``y`` 必须单调不减(允许相等),
      否则曲线会自己制造反转,直接报错而不是悄悄"修"成别的形状。
    * 缺少 ``x=0`` / ``x=1`` 时自动补 ``(0, 0)`` / ``(1, 1)``;
      **如果用户显式给了端点,则以用户为准**(端点可被覆盖)。
    * 返回 ``float32``、长度为 ``n``、范围 ``[0, 1]``,``lut[0]`` 对应输入 0、
      ``lut[-1]`` 对应输入 1。

    插值用 PCHIP(单调分段三次 Hermite):比线性平滑,又不像普通三次样条
    那样在控制点附近过冲。实现只用 numpy,没有 scipy 依赖。
    """
    n = int(n)
    if n < 2:
        raise ValueError(f"LUT 点数至少 2,收到 {n}")
    try:
        pts = [(float(x), float(y)) for x, y in points]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"points 必须是 [(x, y), ...],收到 {points!r}") from exc
    if not pts:
        raise ValueError("points 不能为空")

    pts.sort(key=lambda p: p[0])
    # 合并重复 x(保留最后给出的 y),避免除零。
    merged: list[tuple[float, float]] = []
    for x, y in pts:
        if merged and abs(x - merged[-1][0]) <= 1e-12:
            merged[-1] = (merged[-1][0], y)
        else:
            merged.append((x, y))
    pts = merged

    for x, y in pts:
        if not (0.0 <= x <= 1.0) or not (0.0 <= y <= 1.0):
            raise ValueError(f"曲线点必须落在 [0,1]×[0,1],收到 ({x}, {y})")
    if pts[0][0] > 0.0:
        pts.insert(0, (0.0, 0.0))
    if pts[-1][0] < 1.0:
        pts.append((1.0, 1.0))
    if len(pts) < 2:
        raise ValueError("曲线至少需要两个不同的 x 点")

    x = np.array([p[0] for p in pts], dtype=np.float64)
    y = np.array([p[1] for p in pts], dtype=np.float64)
    if np.any(np.diff(x) <= 0.0):
        raise ValueError("曲线点的 x 必须严格递增(重复点已尝试合并)")
    if np.any(np.diff(y) < -1e-12):
        raise ValueError("曲线点的 y 必须单调不减,否则 LUT 会反转")

    h = np.diff(x)
    d = _pchip_slopes(x, y)

    grid = np.linspace(0.0, 1.0, n, dtype=np.float64)
    idx = np.searchsorted(x, grid, side="right") - 1
    idx = np.clip(idx, 0, len(x) - 2)
    t = (grid - x[idx]) / h[idx]
    t2 = t * t
    t3 = t2 * t
    out = ((2.0 * t3 - 3.0 * t2 + 1.0) * y[idx]
           + (t3 - 2.0 * t2 + t) * h[idx] * d[idx]
           + (-2.0 * t3 + 3.0 * t2) * y[idx + 1]
           + (t3 - t2) * h[idx] * d[idx + 1])
    return np.clip(out, 0.0, 1.0).astype(np.float32)


def apply_lut(img, lut) -> np.ndarray:
    """把图像按自身 min/max 归一到 [0,1] 后查 ``lut``,返回 float32。

    归一化使用**整幅图的有限值最小/最大**:用户看到的曲线横轴就是
    "这张图的黑点到白点",不依赖任何全局范围,所以换一张图也不会偏色。
    NaN/Inf 会被压到 0(曲线最左端),不会在查表时变成越界下标。
    """
    a = np.asarray(img, dtype=np.float32)
    table = np.asarray(lut, dtype=np.float32).reshape(-1)
    if table.size < 2:
        raise ValueError(f"LUT 至少需要 2 个点,收到 {table.size}")
    finite = np.isfinite(a)
    if not finite.any():
        return np.zeros_like(a, dtype=np.float32)
    vals = a[finite]
    lo = float(vals.min())
    hi = float(vals.max())
    clean = a.copy()
    if np.issubdtype(a.dtype, np.inexact):
        np.nan_to_num(clean, copy=False, nan=lo, posinf=hi, neginf=lo)
    if hi <= lo:
        norm = np.zeros_like(clean, dtype=np.float32)
    else:
        norm = (clean - np.float32(lo)) * np.float32(1.0 / (hi - lo))
        np.clip(norm, 0.0, 1.0, out=norm)
    idx = np.rint(norm * np.float32(table.size - 1)).astype(np.intp)
    np.clip(idx, 0, table.size - 1, out=idx)
    return table[idx].astype(np.float32, copy=False)


# ======================================================================= 降噪

def _robust_sigma(a: np.ndarray) -> float:
    """全图噪声 σ 的稳健估计(抽样后的 MAD × 1.4826)。

    为什么不用局部 MAD:亮星的 PSF 本身会把自己的邻域 MAD 抬高,
    「峰值 - 局部中位」反而可能小于 3×局部 MAD,导致峰值被中值替换
    (平滑星点尤其明显)。改用**全图**背景噪声作门限,亮星的正向突起
    会被稳定地判为"真信号"而保留。
    """
    flat = np.asarray(a, dtype=np.float32).reshape(-1)
    if flat.size > _SAMPLE_CAP:
        step = int(math.ceil(flat.size / _SAMPLE_CAP))
        flat = flat[::step]
    flat = flat[np.isfinite(flat)]
    if flat.size < 8:
        return 0.0
    med = float(np.median(flat))
    mad = float(np.median(np.abs(flat - np.float32(med))))
    return mad * _MAD_TO_SIGMA


def _median_filter_plane(a: np.ndarray, k: int) -> np.ndarray:
    """k×k 中值滤波(移位数组堆叠 → median),按行分块控制内存。

    额外做一层**亮峰保护**:若某像素比局部中位高出 ``3×全图噪声σ``,
    就保留原值。这样星点/热像素这类"真正的正野值"不会被中值抹平,
    而普通高斯噪声仍然按中值统计量被压下去。
    """
    from numpy.lib.stride_tricks import sliding_window_view

    h, w = a.shape
    r = k // 2
    kk = k * k
    protect = np.float32(3.0 * _robust_sigma(a))
    # 一块里最多约 600 万个采样,3×3 ≈ 24MB、5×5 ≈ 60MB(单通道)。
    step = max(1, min(256, int(6_000_000 // max(1, w * kk))))
    out = np.empty_like(a, dtype=np.float32)

    for y0 in range(0, h, step):
        y1 = min(h, y0 + step)
        rows = y1 - y0
        ya = max(0, y0 - r)
        yb = min(h, y1 + r)
        # 窗口覆盖 [y0-r, y1+r);上下超出图像的部分要补 pad_top / pad_bottom 行,
        # 使补完后的高度正好是 (rows + 2r),滑动窗口才能产出 rows 行。
        pad_top = max(0, r - y0)
        pad_bottom = max(0, y1 + r - h)
        # 两个方向里只要有一个比半径窄,就用 edge;否则用 reflection
        # (边缘更自然,不会因为复制边框产生暗边)。
        mode = "reflect" if (w > r and (yb - ya) > r) else "edge"
        block = np.pad(a[ya:yb], ((pad_top, pad_bottom), (r, r)), mode=mode)

        # (rows, w, k, k) 的窗口视图;reshape 会为最后两维复制一份,
        # 这正是本函数唯一与块大小成正比的大数组。
        win = sliding_window_view(block, (k, k))
        flat = win.reshape(rows, w, kk)
        med = np.median(flat, axis=2)
        orig = a[y0:y1]
        keep_peak = (orig - med) > protect
        out[y0:y1] = np.where(keep_peak, orig, med)
    return out


def denoise(img, strength: float = 1.0) -> np.ndarray:
    """中值降噪:``strength < 1.5`` 用 3×3,否则 5×5。

    为什么用中值而不是高斯模糊:中值对椒盐噪声/热像素几乎免疫,而且
    不会把星点能量抹开;再配合"亮峰保护",星点峰值几乎原样保留
    (普通高斯模糊会让峰值随核宽一起下降)。彩色逐通道处理。
    """
    a = np.asarray(img, dtype=np.float32)
    if a.ndim not in (2, 3):
        raise ValueError(f"denoise 只支持 (H,W) 或 (H,W,C),收到 {a.shape}")
    if a.ndim == 3 and a.shape[2] not in (1, 3):
        raise ValueError(f"denoise 只支持 1 或 3 通道,收到 {a.shape}")
    try:
        s = float(strength)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"strength 必须是数值,收到 {strength!r}") from exc
    if not math.isfinite(s) or s <= 0:
        raise ValueError(f"strength 必须为正有限数,收到 {strength}")
    k = 3 if s < 1.5 else 5

    if a.ndim == 2:
        return _median_filter_plane(a, k)
    out = np.empty_like(a, dtype=np.float32)
    for c in range(a.shape[2]):
        out[:, :, c] = _median_filter_plane(a[:, :, c], k)
    return out


# ======================================================================= 导出

def _minmax_scale(a: np.ndarray) -> tuple[float, float, float]:
    """返回 (lo, hi, 1/(hi-lo));没有有限值或常数图时给安全的退化值。"""
    flat = np.asarray(a, dtype=np.float32).reshape(-1)
    finite = flat[np.isfinite(flat)]
    if finite.size == 0:
        return 0.0, 0.0, 0.0
    lo = float(finite.min())
    hi = float(finite.max())
    if hi <= lo:
        return lo, hi, 0.0
    return lo, hi, 1.0 / (hi - lo)


def _to_uint16(a: np.ndarray) -> np.ndarray:
    lo, hi, inv = _minmax_scale(a)
    clean = np.nan_to_num(np.asarray(a, dtype=np.float32),
                          nan=lo, posinf=hi, neginf=lo)
    if inv == 0.0:
        return np.zeros(clean.shape, dtype=np.uint16)
    scaled = (clean - np.float32(lo)) * np.float32(inv) * np.float32(65535.0)
    return np.clip(np.rint(scaled), 0.0, 65535.0).astype(np.uint16)


def _to_uint8(a: np.ndarray) -> np.ndarray:
    lo, hi, inv = _minmax_scale(a)
    clean = np.nan_to_num(np.asarray(a, dtype=np.float32),
                          nan=lo, posinf=hi, neginf=lo)
    if inv == 0.0:
        return np.zeros(clean.shape, dtype=np.uint8)
    scaled = (clean - np.float32(lo)) * np.float32(inv) * np.float32(255.0)
    return np.clip(np.rint(scaled), 0.0, 255.0).astype(np.uint8)


def save_tiff(path, arr):
    """保存 16 位 TIFF;彩色 16 位无法用 PIL 直接写时退回 8 位 PNG。

    位深说明
    --------
    * Pillow 只可靠支持**单通道** 16 位 TIFF(mode ``"I;16"``)。RGB 三通道
      的 16 位 TIFF 在 Pillow 里没有对应 mode,强行编码会报错或悄悄降成 8 位。
    * 所以二维数组走 16 位 TIFF;``(H,W,3)`` 彩色数组写**8 位 PNG**
      (路径后缀自动改成 ``.png``),并在返回值里告诉调用方实际写到哪。
    * 像素值按数组自身的有限值 min/max 线性拉伸到目标位深;
      想要原始 ADU 落盘,请先自行归一化再调用。

    返回实际写入的 :class:`Path`。
    """
    from PIL import Image

    a = np.asarray(arr)
    p = Path(path)
    if a.ndim == 3 and a.shape[2] == 1:
        a = a[:, :, 0]          # 单通道仍可写 16 位 TIFF,没必要降成 PNG
    if a.ndim == 2:
        Image.fromarray(_to_uint16(a)).save(p, format="TIFF")
        return p
    if a.ndim == 3 and a.shape[2] == 3:
        u8 = _to_uint8(a)
        out_path = p.with_suffix(".png")
        Image.fromarray(u8, mode="RGB").save(out_path, format="PNG")
        return out_path
    raise ValueError(f"save_tiff 只支持 (H,W) 或 (H,W,1|3),收到 {a.shape}")


def save_png(path, arr, stretch_params: StretchParams | None = None):
    """用现有的自动拉伸 :func:`astro_smb.fitsimage.stretch` 转 8 位 PNG。

    ``stretch_params`` 不传时用 ``StretchParams()``(PixInsight 口径的 STF)。
    单色数组保持 ``"L"`` 模式(不复制成三份 RGB),彩色数组输出 ``"RGB"``。
    返回实际写入的 :class:`Path`。

    注意:PNG 固定 8 位,适合预览/分享;归档请用 :func:`save_tiff`。
    """
    from PIL import Image

    params = StretchParams() if stretch_params is None else stretch_params
    a = np.asarray(arr)
    if a.ndim not in (2, 3):
        raise ValueError(f"save_png 只支持 (H,W) 或 (H,W,C),收到 {a.shape}")
    mono = a.ndim == 2 or (a.ndim == 3 and a.shape[2] == 1)
    out, _ = stretch(a, params, mono_out=mono)
    p = Path(path)
    Image.fromarray(out).save(p, format="PNG")
    return p
