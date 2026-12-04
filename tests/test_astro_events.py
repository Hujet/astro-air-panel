"""月亮/太阳的一日事件(astro.moon_events / sun_path / daylight_events)。

纯几何近似,不联网。断言只看顺序、类型和区间,不钉死具体钟点 —— 事件
之间的相对关系由同一 24 h 窗口内的几何决定,换时区也不会误报。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from astro_smb import astro

BEIJING = (39.9, 116.4)
DAY = datetime(2026, 1, 15)


class TestMoonEvents:
    def test_rise_transit_set_in_order(self):
        lat, lon = BEIJING
        ev = astro.moon_events(lat, lon, DAY)
        assert set(ev) == {"rise", "set", "transit"}
        for key in ("rise", "transit", "set"):
            assert isinstance(ev[key], datetime), key
            assert ev[key].tzinfo is None             # 与 astro_twilight 一致的朴素本地时间
        start, end = DAY, DAY + timedelta(days=1)
        assert start <= ev["rise"] < end
        assert start <= ev["set"] < end
        assert ev["rise"] < ev["transit"] < ev["set"]

    def test_polar_winter_does_not_raise(self):
        """极夜/极昼里升落可能整天不发生;允许 None,但不许抛。"""
        ev = astro.moon_events(78.0, 15.0, DAY)
        assert set(ev) == {"rise", "set", "transit"}
        for key, value in ev.items():
            assert value is None or isinstance(value, datetime), key

    def test_transit_is_the_daily_maximum(self):
        """用同一 10 分钟采样复核:transit 的高度不低过当天任何采样点。"""
        lat, lon = BEIJING
        ev = astro.moon_events(lat, lon, DAY)
        assert ev["transit"] is not None
        peak = astro.moon_altaz(
            astro.unix_from_local(ev["transit"]), lat, lon)[0]
        t0 = astro.unix_from_local(DAY)
        for i in range(24 * 6 + 1):
            alt = astro.moon_altaz(t0 + i * 600.0, lat, lon)[0]
            assert peak >= alt - 1e-9, i


class TestSunPath:
    def test_shape_bounds_and_arc(self):
        lat, lon = BEIJING
        path = astro.sun_path(lat, lon, DAY, step_min=10)
        assert len(path) == 24 * 60 // 10 + 1
        for when, alt, az in path:
            assert isinstance(when, datetime) and when.tzinfo is None
            assert -90.0 <= alt <= 90.0
            assert 0.0 <= az < 360.0
        # 第 72 个点 = 本地正午,应该明显高于 0 点(午夜)
        assert path[72][1] > path[0][1]
        # 地平线以下的点也要在(调用方自己裁),不能提前过滤
        assert min(alt for _t, alt, _az in path) < 0.0


class TestDaylightEvents:
    def test_dawn_sunrise_sunset_dusk_order(self):
        lat, lon = BEIJING
        ev = astro.daylight_events(lat, lon, DAY)
        assert set(ev) == {"dawn", "dusk", "sunrise", "sunset"}
        for key in ("dawn", "sunrise", "sunset", "dusk"):
            assert isinstance(ev[key], datetime), key
            assert ev[key].tzinfo is None
        assert ev["dawn"] < ev["sunrise"] < ev["sunset"] < ev["dusk"]
