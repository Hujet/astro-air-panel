"""星点形状分析:倾斜(tilt)与像场像差(aberration)的一份判据。

输入是一帧**线性像素**(已去拜耳,或单色平面),输出全部是**相对量**:

* 四角 FWHM 中位与差值 —— 差值大 = 焦平面/传感器倾斜;
* 偏心(eccentricity)随半径的走向 —— 边缘变扁 = 像场校正距离或后截距不对;
* 长轴方向集中度 ``theta_r`` —— 接近 1 = 全场朝一个方向拉长,那是拖线
  (跟踪/极轴),不是光学像差。

阈值都是经验值,而且**只用于"建议",不用于判废**:同一组数字在不同
焦距/像元尺度下含义不同,这里不给绝对好坏分,只给方向与差值。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from astro_smb.fitsimage import normalize_bayer
from astro_smb.stars import detect_stars, green_superpixel

#: 参与统计的星点下限(太少则四角中位没有意义)
MIN_STARS = 12
#: 倾斜判据:四角 FWHM 中位差 ≥ 此值(px)才提"倾斜"
TILT_WARN_PX = 0.35
#: 边缘偏心比中心高这么多,提示像场校正距离
ECC_WARN = 0.12


@dataclass
class CornerStats:
    fwhm: float = float("nan")
    ecc: float = float("nan")
    n: int = 0


@dataclass
class StarInspection:
    n: int = 0
    fwhm: float = float("nan")
    ecc: float = float("nan")
    theta: float = float("nan")
    theta_r: float = 0.0
    corners: dict[str, CornerStats] = field(default_factory=dict)
    tilt_px: float = float("nan")
    tilt_dir: float = float("nan")      # 图像坐标,+x 向右、+y 向下,度
    worst: str = ""
    best: str = ""
    radial: list[tuple[float, float, float, int]] = field(default_factory=list)
    verdicts: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "n": self.n, "fwhm": self.fwhm, "ecc": self.ecc,
            "theta": self.theta, "theta_r": self.theta_r,
            "corners": {k: (v.fwhm, v.ecc, v.n)
                        for k, v in self.corners.items()},
            "tilt_px": self.tilt_px, "tilt_dir": self.tilt_dir,
            "worst": self.worst, "best": self.best,
            "radial": list(self.radial), "verdicts": list(self.verdicts),
        }


def _plane(arr: np.ndarray, pattern) -> np.ndarray:
    if arr.ndim == 2:
        return arr
    try:
        pat = normalize_bayer(pattern)
    except Exception:                    # noqa: BLE001
        pat = None
    return green_superpixel(arr, pat) if pat else arr.mean(axis=2)


def inspect_stars(arr: np.ndarray, pattern=None) -> StarInspection | None:
    """整幅星点形状分析。星点太少或图画太小返回 None。"""
    plane = _plane(np.asarray(arr), pattern)
    h, w = plane.shape[:2]
    if min(h, w) < 256:
        return None
    stars = detect_stars(plane, max_stars=1200)
    if not len(stars):
        return None
    fw = np.asarray(stars.fwhm, dtype=np.float64)
    ecc = np.asarray(stars.eccentricity, dtype=np.float64)
    x = np.asarray(stars.x, dtype=np.float64)
    y = np.asarray(stars.y, dtype=np.float64)
    snr = np.asarray(stars.snr, dtype=np.float64)
    edge = np.asarray(stars.edge, dtype=bool)
    sat = np.asarray(stars.saturated, dtype=bool)
    ok = (~edge & ~sat & np.isfinite(fw) & (fw > 0.5) & (fw < 20.0)
          & np.isfinite(ecc) & (snr > 8.0))
    if int(ok.sum()) < MIN_STARS:
        return None
    fw, ecc, x, y = fw[ok], ecc[ok], x[ok], y[ok]
    theta = np.asarray(stars.theta, dtype=np.float64)[ok]

    out = StarInspection(
        n=int(fw.size), fwhm=float(np.median(fw)),
        ecc=float(np.median(ecc)))
    t2 = np.radians(2.0 * theta)
    cs, sn = float(np.mean(np.cos(t2))), float(np.mean(np.sin(t2)))
    out.theta = math.degrees(0.5 * math.atan2(sn, cs)) % 180.0
    out.theta_r = math.hypot(cs, sn)

    # -- 四角:以画面中心为原点,按符号分象限 ---------------------
    cx, cy = w / 2.0, h / 2.0
    qx, qy = x >= cx, y >= cy
    for name, mask in (("TL", ~qx & ~qy), ("TR", qx & ~qy),
                       ("BL", ~qx & qy), ("BR", qx & qy)):
        if int(mask.sum()) >= 3:
            out.corners[name] = CornerStats(
                fwhm=float(np.median(fw[mask])),
                ecc=float(np.median(ecc[mask])), n=int(mask.sum()))
        else:
            out.corners[name] = CornerStats()
    valid = {k: v for k, v in out.corners.items()
             if math.isfinite(v.fwhm)}
    if len(valid) >= 2:
        best = min(valid, key=lambda k: valid[k].fwhm)
        worst = max(valid, key=lambda k: valid[k].fwhm)
        out.best, out.worst = best, worst
        out.tilt_px = float(valid[worst].fwhm - valid[best].fwhm)

    # -- 倾斜方向:最小二乘 fwhm ≈ a·xn + b·yn + c -----------------
    xn = (x - cx) / (w / 2.0)
    yn = (y - cy) / (h / 2.0)
    try:
        a = np.stack([xn, yn, np.ones_like(xn)], axis=1)
        coef, *_ = np.linalg.lstsq(a, fw, rcond=None)
        if math.isfinite(float(coef[0])) and math.isfinite(float(coef[1])):
            out.tilt_dir = math.degrees(math.atan2(coef[1], coef[0])) % 360.0
    except np.linalg.LinAlgError:        # pragma: no cover - 退化几何
        pass

    # -- 径向:三个半径带的偏心/FWHM 中位 -------------------------
    r = np.hypot(xn, yn)
    for lo, hi in ((0.0, 0.33), (0.33, 0.66), (0.66, 99.0)):
        m = (r >= lo) & (r < hi)
        if int(m.sum()) >= 3:
            out.radial.append((float((lo + min(hi, 1.2)) / 2.0),
                               float(np.median(ecc[m])),
                               float(np.median(fw[m])), int(m.sum())))

    # -- 判读:方向与差值,不判"废片" ----------------------------
    if math.isfinite(out.tilt_px) and out.tilt_px >= TILT_WARN_PX:
        out.verdicts.append(
            "四角 FWHM 差 {:.2f} px(最差 {}) —— 传感器/调焦座有倾斜".format(
                out.tilt_px, out.worst))
    if len(out.radial) >= 2:
        inner, outer = out.radial[0], out.radial[-1]
        if outer[1] - inner[1] >= ECC_WARN:
            out.verdicts.append(
                "边缘偏心 {:+.2f}(中心 {:.2f} → 边缘 {:.2f}) —— "
                "像场校正距离/后截距可能有偏差".format(
                    outer[1] - inner[1], inner[1], outer[1]))
    if out.theta_r >= 0.6:
        out.verdicts.append(
            "星点长轴方向集中({:.0f}°,集中度 {:.2f}) —— 更像拖线:"
            "检查跟踪/极轴,而不是光学".format(out.theta, out.theta_r))
    if not out.verdicts:
        out.verdicts.append("星点形状均匀:四角差 {:.2f} px,无明显像差走向"
                            .format(out.tilt_px if math.isfinite(out.tilt_px)
                                    else 0.0))
    return out
