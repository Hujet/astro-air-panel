"""astro_smb_app.processing 的离线单测。

全部使用合成数据:不联网、不读真实 FITS、不碰用户目录。覆盖对齐、叠加、
背景、曲线、降噪、读帧这些最容易"错了也不报错、只是图看着不对"的路径。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from astro_smb_app import processing as P


# ------------------------------------------------------------------ 合成工具

def _card(key: str, value) -> bytes:
    """一张 80 字节 FITS 卡片。"""
    if isinstance(value, bool):
        v = "T" if value else "F"
    elif isinstance(value, str):
        v = "'%s'" % value.ljust(8)
    else:
        v = str(value)
    return f"{key:<8}= {v:>20}".ljust(80)[:80].encode("ascii")


def make_fits(width: int, height: int, data, extra=None) -> bytes:
    """造一份 BITPIX=16 + BZERO=32768 的合成 FITS(ASIAIR 主路径)。"""
    cards = [("SIMPLE", True), ("BITPIX", 16), ("NAXIS", 2),
             ("NAXIS1", width), ("NAXIS2", height)]
    cards.extend(extra or [])
    buf = b"".join(_card(k, v) for k, v in cards)
    buf += b"END" + b" " * 77
    buf += b" " * ((-len(buf)) % 2880)
    stored = (np.asarray(data).astype(np.int32) - 32768).astype(">i2")
    return buf + stored.tobytes()


def _star_field(h: int = 160, w: int = 160, seed: int = 0) -> np.ndarray:
    """固定位置的 Gaussian 星场 + 少量噪声(给对齐测试用)。"""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.zeros((h, w), dtype=np.float32)
    for cy, cx in [(30, 40), (80, 90), (120, 60), (50, 130),
                   (110, 120), (20, 110), (140, 20)]:
        img += 1000.0 * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * 2.0 ** 2))
    img += rng.normal(0.0, 3.0, (h, w)).astype(np.float32)
    return img


def _shift(a: np.ndarray, dy: int, dx: int) -> np.ndarray:
    """返回 img,满足 ``img(y, x) = a(y - dy, x - dx)``(边界补 0)。"""
    h, w = a.shape
    out = np.zeros_like(a)
    ys0, yd0, n = max(0, dy), max(0, -dy), h - abs(dy)
    xs0, xd0, m = max(0, dx), max(0, -dx), w - abs(dx)
    out[ys0:ys0 + n, xs0:xs0 + m] = a[yd0:yd0 + n, xd0:xd0 + m]
    return out


# ------------------------------------------------------------------ 对齐

def test_phase_shift_recovers_integer_shift_and_warp_aligns():
    ref = _star_field()
    dy_true, dx_true = -5, 7
    img = _shift(ref, dy_true, dx_true)

    dy, dx, score = P.phase_shift(ref, img)
    assert abs(dy - dy_true) < 0.5, (dy, dy_true)
    assert abs(dx - dx_true) < 0.5, (dx, dx_true)
    assert 0.0 <= score <= 1.0
    assert score > 0.9

    # img → ref 的正向平移 = (-dx, -dy);warp 内部会求逆交给 PIL。
    M = np.array([[1.0, 0.0, -dx_true],
                  [0.0, 1.0, -dy_true],
                  [0.0, 0.0, 1.0]])
    aligned = P.warp(img, M)
    h, w = ref.shape
    c = slice(h // 4, 3 * h // 4)
    residual = float(np.mean(np.abs(aligned[c, c] - ref[c, c])))
    dynamic = float(ref.max() - ref.min())
    assert residual / dynamic < 0.01, residual / dynamic


def test_similarity_from_stars_recovers_translation_rotation_scale():
    rng = np.random.default_rng(3)
    mov = rng.uniform(20.0, 480.0, size=(60, 2))
    theta = np.radians(2.0)
    s = 1.03
    R = np.array([[np.cos(theta), -np.sin(theta)],
                  [np.sin(theta), np.cos(theta)]])
    t = np.array([10.0, -6.0])
    ref = mov @ (s * R).T + t

    M, ok = P.similarity_from_stars(ref, mov)
    assert ok is True
    truth = np.eye(3)
    truth[:2, :2] = s * R
    truth[:2, 2] = t
    assert np.allclose(M, truth, atol=1e-6)

    # 星点太少 → 明确不可信,但返回的仍是单位阵而不是随机矩阵。
    M2, ok2 = P.similarity_from_stars(ref[:2], mov[:2])
    assert ok2 is False
    assert np.allclose(M2, np.eye(3))


# ------------------------------------------------------------------ 叠加

def test_stack_sigma_rejects_hot_pixel_while_mean_does_not():
    h = w = 64
    yy, xx = np.mgrid[0:h, 0:w]
    base = (100.0 + 0.05 * xx + 0.08 * yy).astype(np.float32)
    frames = [base.copy() for _ in range(6)]
    hot = base.copy()
    hot[30, 30] = 10000.0
    frames.append(hot)

    sig = P.stack(frames, mode="sigma")
    neigh = float(np.median(sig[27:34, 27:34]))
    val = float(sig[30, 30])
    assert abs(val - neigh) / neigh < 0.05, (val, neigh)

    mean = P.stack(frames, mode="mean")
    mval = float(mean[30, 30])
    mneigh = float(np.median(mean[27:34, 27:34]))
    assert abs(mval - mneigh) / mneigh > 0.5  # 均值会被热像素明显拉高

    med = P.stack(frames, mode="median")
    assert abs(float(med[30, 30]) - float(np.median(med[27:34, 27:34]))) < 1e-3


def test_stack_reports_progress_and_handles_color():
    h = w = 40
    base = np.full((h, w, 3), 10.0, dtype=np.float32)
    frames = [base + i for i in range(4)]
    calls: list[tuple[int, int]] = []
    out = P.stack(frames, mode="mean", chunk_rows=16,
                  progress=lambda done, total: calls.append((done, total)))
    assert out.shape == (h, w, 3)
    assert calls and calls[-1] == (h, h)
    assert np.allclose(out, np.mean(frames, axis=0))


# ------------------------------------------------------------------ 背景

def test_background_rbf_removes_linear_gradient():
    h = w = 128
    yy, xx = np.mgrid[0:h, 0:w]
    img = (100.0 + 0.05 * xx + 0.08 * yy).astype(np.float32)

    corrected, model = P.background_rbf(img, (0, 0, w, h), grid=12)
    assert corrected.shape == img.shape
    assert model.shape == img.shape
    # 模型应当几乎精确复现平面(块中位落在线性面上)。
    assert float(np.max(np.abs(model - img))) < 0.01

    corners = np.array([
        np.median(corrected[:10, :10]),
        np.median(corrected[:10, -10:]),
        np.median(corrected[-10:, :10]),
        np.median(corrected[-10:, -10:]),
    ])
    # 四角残差相对背景均值 < 2%。
    assert (corners.max() - corners.min()) / float(np.mean(img)) < 0.02


def test_background_rbf_rejects_tiny_box():
    img = np.zeros((32, 32), dtype=np.float32)
    with pytest.raises(ValueError):
        P.background_rbf(img, (0, 0, 2, 2))


# ------------------------------------------------------------------ 曲线

def test_curves_lut_is_monotonic_with_correct_endpoints():
    pts = [(0.0, 0.0), (0.25, 0.1), (0.5, 0.5), (0.75, 0.9), (1.0, 1.0)]
    lut = P.curves_lut(pts)
    assert lut.dtype == np.float32
    assert lut.shape == (4096,)
    assert np.all(np.diff(lut) >= -1e-6)
    assert lut[0] == pytest.approx(0.0, abs=1e-6)
    assert lut[-1] == pytest.approx(1.0, abs=1e-6)

    # 显式端点可以覆盖 (0,0)/(1,1)。
    lut2 = P.curves_lut([(0.0, 0.1), (0.5, 0.5), (1.0, 0.95)])
    assert lut2[0] == pytest.approx(0.1, abs=1e-6)
    assert lut2[-1] == pytest.approx(0.95, abs=1e-6)
    assert np.all(np.diff(lut2) >= -1e-6)

    # 单调 y 是硬要求:下降曲线会制造反转,必须拒绝。
    with pytest.raises(ValueError):
        P.curves_lut([(0.0, 0.0), (0.5, 0.8), (1.0, 0.2)])


def test_apply_lut_returns_unit_range():
    rng = np.random.default_rng(2)
    img = (rng.random((32, 48)) * 1000.0 - 200.0).astype(np.float32)
    lut = P.curves_lut([(0.0, 0.0), (0.5, 0.5), (1.0, 1.0)])
    out = P.apply_lut(img, lut)
    assert out.dtype == np.float32
    assert out.shape == img.shape
    assert float(out.min()) >= 0.0
    assert float(out.max()) <= 1.0
    # min/max 归一 + 端点 LUT:最暗恰为 0、最亮恰为 1。
    assert float(out.min()) == pytest.approx(0.0, abs=1e-6)
    assert float(out.max()) == pytest.approx(1.0, abs=1e-6)


# ------------------------------------------------------------------ 降噪

def test_denoise_reduces_noise_and_keeps_star_peak():
    rng = np.random.default_rng(0)
    h = w = 128
    img = (100.0 + 50.0 * rng.normal(size=(h, w))).astype(np.float32)
    yy, xx = np.mgrid[0:h, 0:w]
    peak = 3000.0 * np.exp(-((xx - 64) ** 2 + (yy - 64) ** 2) / (2 * 2.0 ** 2))
    img += peak.astype(np.float32)

    out = P.denoise(img, strength=1.0)
    assert out.shape == img.shape
    assert out.dtype == np.float32

    before = float(np.std(img[5:30, 5:30]))
    after = float(np.std(out[5:30, 5:30]))
    assert after <= 0.7 * before, (before, after)          # 噪声 σ 降 ≥ 30%
    assert float(out[64, 64]) >= 0.8 * float(img[64, 64])  # 亮星峰值保留 ≥ 80%


# ------------------------------------------------------------------ 读帧

def test_read_frame_mono_fits(tmp_path: Path):
    data = np.arange(64, dtype=np.uint16).reshape(8, 8) * 100 + 1000
    blob = make_fits(8, 8, data, [("BZERO", 32768), ("BSCALE", 1),
                                   ("ROWORDER", "TOP-DOWN")])
    path = tmp_path / "mono.fits"
    path.write_bytes(blob)

    frame = P.read_frame(path)
    assert frame.data.shape == (8, 8)
    assert frame.data.dtype == np.float32
    assert frame.name == "mono.fits"
    assert np.array_equal(frame.data, data.astype(np.float32))
    assert frame.header.get("NAXIS1") == "8"


def test_read_frame_bayer_superpixel(tmp_path: Path):
    cfa = np.zeros((8, 8), dtype=np.uint16)
    for r in range(8):
        for c in range(8):
            if r % 2 == 0 and c % 2 == 0:
                cfa[r, c] = 1000
            elif r % 2 == 1 and c % 2 == 1:
                cfa[r, c] = 3000
            else:
                cfa[r, c] = 2000
    blob = make_fits(8, 8, cfa, [("BZERO", 32768), ("BSCALE", 1),
                                    ("ROWORDER", "TOP-DOWN"),
                                    ("BAYERPAT", "RGGB")])
    path = tmp_path / "color.fits"
    path.write_bytes(blob)

    frame = P.read_frame(path)
    assert frame.data.shape == (4, 4, 3)
    assert frame.data.dtype == np.float32
    assert np.allclose(frame.data[:, :, 0], 1000.0)
    assert np.allclose(frame.data[:, :, 1], 2000.0)
    assert np.allclose(frame.data[:, :, 2], 3000.0)
    assert frame.header.get("BAYERPAT") == "RGGB"


def test_read_frame_missing_file(tmp_path: Path):
    with pytest.raises(ValueError):
        P.read_frame(tmp_path / "nope.fits")
