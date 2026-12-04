"""设备状态推断与星点形状分析的纯函数测试。"""
from __future__ import annotations

import numpy as np

from astro_smb_app import deviceinfo
from astro_smb_app.starinspect import inspect_stars


class _Tail:
    guide_camera = "ZWO ASI120MM Mini"
    guide_gain = 48
    mount = "EQMod ASCOM HEQ5/6"
    pixel_scale = 2.0
    pier_side = "West"
    x_rate = 0.5
    y_rate = 0.8


class _Block:
    af_position = 24510
    af_temperature = -9.5
    solve_angle = 12.4


class _Summary:
    class _PS:
        blocks = [_Block()]
    plan_summaries = [_PS()]


def test_device_rows_use_headers_and_logs():
    rows = {r.key: r for r in deviceinfo.infer(
        {"INSTRUME": "ASI2600MC Pro", "CCD-TEMP": -10.0, "GAIN": 100,
         "XBINNING": 1, "FILTER": "L"},
        _Tail(), _Summary())}
    assert rows["camera"].name == "ASI2600MC Pro"
    assert "-10.0 °C" in rows["camera"].value
    assert rows["camera"].source == "帧头"
    assert rows["guide"].name == "ZWO ASI120MM Mini"
    assert rows["mount"].name == "EQMod ASCOM HEQ5/6"
    assert rows["filter"].value == "L"
    assert rows["focus"].value.startswith("24510")
    assert rows["rotator"].value == "12.4°"


def test_device_rows_stay_honest_when_missing():
    rows = {r.key: r for r in deviceinfo.infer({}, None, None)}
    assert rows["camera"].value == "—"
    assert rows["guide"].value == "—"
    assert rows["mount"].source == "—"
    assert rows["rotator"].value == "—"


def _field(n=120, size=600):
    """均匀撒一批高斯星,给形状分析用。"""
    yy, xx = np.mgrid[0:size, 0:size]
    img = np.zeros((size, size), dtype=np.float32)
    rng = np.random.default_rng(7)
    for _ in range(n):
        cx, cy = rng.uniform(30, size - 30, 2)
        s = 1.8
        img += 800.0 * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * s * s))
    return img + 100.0


def test_inspect_finds_stars_and_reports_corners():
    res = inspect_stars(_field())
    assert res is not None
    assert res.n >= 12
    assert res.fwhm > 0
    assert set(res.corners) == {"TL", "TR", "BL", "BR"}
    assert res.verdicts


def test_inspect_rejects_tiny_frames():
    assert inspect_stars(np.zeros((64, 64), dtype=np.float32)) is None
