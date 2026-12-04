"""轻量天文计算(纯标准库, 精度面向可视化, 非天体测量级)。

- ASIAIR 日志坐标字符串解析: '17h22m35s' / '-36°7'40"'
- 儒略日 / 格林尼治恒星时(GMST) / 本地恒星时(LST)
- 赤道坐标 → 地平坐标(alt/az), 供天球图绘制
- 站点经度反推: LST = RA + HA, 已知 UTC 时刻的 GMST 即得经度
  (HA 来自 PHD2 段头 'Hour angle = ... hr', RA 用同时刻拍摄目标的 RA 近似)

时间约定: 日志/文件名里的时间是设备本地时间(naive datetime)。本模块用
``datetime.timestamp()`` 把 naive 当作**本机时区**换算 UTC —— 前提是运行本
客户端的 PC 与 ASIAIR 处于同一时区(实际部署即如此)。

月亮与太阳的一天 (``moon_events`` / ``sun_path`` / ``daylight_events``) 是
**几何近似**: 只用地心坐标下的高度角,不考虑地形遮挡、折射随高度的变化,
也不做视差/光行差修正。内部事件时刻虽二分到 ≤10 s,模型本身的误差在
分钟级 —— 画轨迹、看"今晚什么时候有月亮"够用,不要当作**精确**时刻。
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta

__all__ = [
    "SUNRISE_ALT",
    "TWILIGHT_ALT",
    "altaz",
    "astro_twilight",
    "daylight_events",
    "dec_str_to_deg",
    "estimate_longitude",
    "format_dec",
    "format_ra",
    "galactic_from_radec",
    "gmst_deg",
    "hours_visible",
    "lst_deg",
    "moon_altaz",
    "moon_events",
    "moon_phase",
    "moon_radec",
    "ra_str_to_deg",
    "radec_from_altaz",
    "radec_from_galactic",
    "sun_alt",
    "sun_path",
    "sun_radec",
    "unix_from_local",
]

_RE_RA = re.compile(r"^\s*(\d+)h\s*(\d+)m\s*([\d.]+)s?\s*$")
_RE_DEC = re.compile(r"^\s*([+-]?)(\d+)[°d]\s*(\d+)['m]\s*([\d.]+)[\"s]?\s*$")


def ra_str_to_deg(s: str | None) -> float | None:
    """'17h22m35s' → 度(0~360)。解析失败返回 None。"""
    if not s:
        return None
    m = _RE_RA.match(s)
    if not m:
        return None
    h = int(m.group(1)) + int(m.group(2)) / 60.0 + float(m.group(3)) / 3600.0
    return (h % 24.0) * 15.0


def dec_str_to_deg(s: str | None) -> float | None:
    """'-36°7'40"' → 度(-90~+90)。解析失败返回 None。"""
    if not s:
        return None
    m = _RE_DEC.match(s)
    if not m:
        return None
    v = int(m.group(2)) + int(m.group(3)) / 60.0 + float(m.group(4)) / 3600.0
    if m.group(1) == "-":
        v = -v
    return max(-90.0, min(90.0, v))


def format_ra(deg: float) -> str:
    h = (deg / 15.0) % 24.0
    hh = int(h)
    mm = int((h - hh) * 60)
    ss = round(((h - hh) * 60 - mm) * 60)
    if ss == 60:
        ss = 0
        mm += 1
    if mm == 60:
        mm = 0
        hh = (hh + 1) % 24
    return f"{hh:02d}h{mm:02d}m{ss:02d}s"


def format_dec(deg: float) -> str:
    sign = "-" if deg < 0 else "+"
    v = abs(deg)
    dd = int(v)
    mm = int((v - dd) * 60)
    ss = round(((v - dd) * 60 - mm) * 60)
    if ss == 60:
        ss = 0
        mm += 1
    if mm == 60:
        mm = 0
        dd += 1
    return f"{sign}{dd:02d}°{mm:02d}'{ss:02d}\""


def unix_from_local(dt: datetime) -> float:
    """naive 本地时间 → unix 秒(按本机时区)。"""
    return dt.timestamp()


def gmst_deg(unix_ts: float) -> float:
    """格林尼治平恒星时(度)。IAU 简化式, 误差 << 1', 可视化足够。"""
    jd = unix_ts / 86400.0 + 2440587.5
    t = jd - 2451545.0
    g = 280.46061837 + 360.98564736629 * t
    return g % 360.0


def lst_deg(unix_ts: float, lon_deg: float) -> float:
    """本地恒星时(度)。lon_deg 东经为正。"""
    return (gmst_deg(unix_ts) + lon_deg) % 360.0


def altaz(ra_deg: float, dec_deg: float,
          lat_deg: float, lon_deg: float,
          unix_ts: float) -> tuple[float, float]:
    """赤道坐标 → 地平坐标。返回 (alt 高度角, az 方位角, 均为度)。

    az 从正北起顺时针(N=0, E=90, S=180, W=270)。
    """
    ha = math.radians((lst_deg(unix_ts, lon_deg) - ra_deg) % 360.0)
    dec = math.radians(dec_deg)
    lat = math.radians(lat_deg)
    sin_alt = (math.sin(dec) * math.sin(lat)
               + math.cos(dec) * math.cos(lat) * math.cos(ha))
    alt = math.asin(max(-1.0, min(1.0, sin_alt)))
    az = math.atan2(
        -math.sin(ha) * math.cos(dec),
        math.sin(dec) * math.cos(lat)
        - math.cos(dec) * math.sin(lat) * math.cos(ha))
    return math.degrees(alt), math.degrees(az) % 360.0


def estimate_longitude(ra_deg: float, ha_hours: float,
                       when_local: datetime) -> float:
    """由 目标 RA + 该时刻的时角 HA 反推站点经度(度, 东经为正, [-180,180])。

    原理: LST = RA + HA; lon = LST - GMST。
    HA 取自 PHD2 导星段头(导星视场≈拍摄目标, RA 差引入的经度误差 <~1°)。
    """
    lst = (ra_deg + ha_hours * 15.0) % 360.0
    lon = (lst - gmst_deg(unix_from_local(when_local))) % 360.0
    if lon > 180.0:
        lon -= 360.0
    return lon


def radec_from_altaz(alt_deg: float, az_deg: float,
                     lat_deg: float, lon_deg: float,
                     unix_ts: float) -> tuple[float, float]:
    """altaz() 的逆变换:地平坐标 → 赤道坐标 (ra, dec, 度)。

    与 altaz() 同一旋转的镜像形式,单测做双向往返校验。
    """
    alt = math.radians(alt_deg)
    az = math.radians(az_deg)
    lat = math.radians(lat_deg)
    sin_dec = (math.sin(alt) * math.sin(lat)
               + math.cos(alt) * math.cos(lat) * math.cos(az))
    dec = math.asin(max(-1.0, min(1.0, sin_dec)))
    ha = math.atan2(
        -math.sin(az) * math.cos(alt),
        math.sin(alt) * math.cos(lat)
        - math.cos(alt) * math.sin(lat) * math.cos(az))
    ra = (lst_deg(unix_ts, lon_deg) - math.degrees(ha)) % 360.0
    return ra, math.degrees(dec)


# 银道坐标(J2000/IAU 1958 定义):北银极与银经零点常数
_GAL_NGP_RA = math.radians(192.85948)   # 北银极赤经
_GAL_NGP_DEC = math.radians(27.12825)   # 北银极赤纬
_GAL_LON_NCP = math.radians(122.93192)  # 北天极的银经


def galactic_from_radec(ra_deg: float, dec_deg: float) -> tuple[float, float]:
    """赤道 J2000 → 银道 (l, b, 度)。校验值:人马座 A* → l≈359.94, b≈-0.05。"""
    ra = math.radians(ra_deg)
    dec = math.radians(dec_deg)
    sin_b = (math.sin(dec) * math.sin(_GAL_NGP_DEC)
             + math.cos(dec) * math.cos(_GAL_NGP_DEC)
             * math.cos(ra - _GAL_NGP_RA))
    b = math.asin(max(-1.0, min(1.0, sin_b)))
    l = _GAL_LON_NCP - math.atan2(
        math.cos(dec) * math.sin(ra - _GAL_NGP_RA),
        math.sin(dec) * math.cos(_GAL_NGP_DEC)
        - math.cos(dec) * math.sin(_GAL_NGP_DEC) * math.cos(ra - _GAL_NGP_RA))
    return math.degrees(l) % 360.0, math.degrees(b)


def radec_from_galactic(l_deg: float, b_deg: float) -> tuple[float, float]:
    """银道 → 赤道 J2000 (ra, dec, 度)。与 galactic_from_radec 互逆。"""
    l = math.radians(l_deg)
    b = math.radians(b_deg)
    sin_dec = (math.sin(b) * math.sin(_GAL_NGP_DEC)
               + math.cos(b) * math.cos(_GAL_NGP_DEC)
               * math.cos(_GAL_LON_NCP - l))
    dec = math.asin(max(-1.0, min(1.0, sin_dec)))
    ra = _GAL_NGP_RA + math.atan2(
        math.cos(b) * math.sin(_GAL_LON_NCP - l),
        math.sin(b) * math.cos(_GAL_NGP_DEC)
        - math.cos(b) * math.sin(_GAL_NGP_DEC) * math.cos(_GAL_LON_NCP - l))
    return math.degrees(ra) % 360.0, math.degrees(dec)


def hours_visible(dec_deg: float, lat_deg: float,
                  min_alt_deg: float = 0.0) -> float | None:
    """目标每天高于 min_alt 的小时数; 恒显返回 24, 恒隐返回 0, 极端返回 None 不会发生。"""
    dec = math.radians(dec_deg)
    lat = math.radians(lat_deg)
    h0 = math.radians(min_alt_deg)
    cos_h = ((math.sin(h0) - math.sin(lat) * math.sin(dec))
             / max(1e-9, math.cos(lat) * math.cos(dec)))
    if cos_h <= -1.0:
        return 24.0
    if cos_h >= 1.0:
        return 0.0
    return math.degrees(math.acos(cos_h)) / 15.0 * 2.0


# ---------------------------------------------------------------- 月相 / 晨昏

def sun_radec(unix_ts: float) -> tuple[float, float]:
    """太阳赤道坐标 (ra, dec, 度)。低精度公式(Meeus 25 章),误差 <0.01°,
    对晨昏计算绰绰有余。"""
    jd = unix_ts / 86400.0 + 2440587.5
    n = jd - 2451545.0
    # 太阳平黄经 / 平近点角
    L = (280.460 + 0.9856474 * n) % 360.0
    g = math.radians((357.528 + 0.9856003 * n) % 360.0)
    lam = math.radians(L + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.0000004 * n)
    ra = math.degrees(math.atan2(math.cos(eps) * math.sin(lam),
                                 math.cos(lam))) % 360.0
    dec = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
    return ra, dec


def sun_alt(lat_deg: float, lon_deg: float, unix_ts: float) -> float:
    """太阳高度角(度)。直接复用 altaz。"""
    ra, dec = sun_radec(unix_ts)
    alt, _az = altaz(ra, dec, lat_deg, lon_deg, unix_ts)
    return alt


def _sun_crossing(lat_deg: float, lon_deg: float, target_alt: float,
                  t0: float, t1: float) -> float | None:
    """在 [t0, t1] 里找太阳高度穿越 target_alt 的时刻(下行为主,二分)。

    两端高度同侧(都高于或都低于)返回 None —— 那天这个事件不发生。
    """
    a0 = sun_alt(lat_deg, lon_deg, t0) - target_alt
    a1 = sun_alt(lat_deg, lon_deg, t1) - target_alt
    if a0 * a1 > 0:
        return None
    for _ in range(24):                      # 24 次二分,精度 << 1s
        mid = (t0 + t1) / 2.0
        am = sun_alt(lat_deg, lon_deg, mid) - target_alt
        if a0 * am <= 0:
            t1, a1 = mid, am
        else:
            t0, a0 = mid, am
    return (t0 + t1) / 2.0


#: 天文晨昏线:太阳中心 -18°(天文可观测的边界)
TWILIGHT_ALT = -18.0


def astro_twilight(lat_deg: float, lon_deg: float,
                   when_local: datetime) -> tuple[datetime | None,
                                                  datetime | None]:
    """包含 ``when_local`` 这一夜的**天文昏影终与天文晨光始**(设备本地时刻)。

    夜的定义:从 ``when_local`` 当天 12:00 到次日 12:00(本地)。太阳 -18°
    全天不达(极昼/极夜边缘)时对应项为 None —— 那是事实,不是错误。
    """
    noon = when_local.replace(hour=12, minute=0, second=0, microsecond=0)
    t0 = unix_from_local(noon)
    dusk = _sun_crossing(lat_deg, lon_deg, TWILIGHT_ALT,
                         t0, t0 + 12 * 3600.0)
    dawn = _sun_crossing(lat_deg, lon_deg, TWILIGHT_ALT,
                         t0 + 12 * 3600.0, t0 + 24 * 3600.0)
    tz = datetime.now().astimezone().tzinfo
    to_local = lambda u: datetime.fromtimestamp(u, tz).replace(tzinfo=None) \
        if u is not None else None
    return to_local(dusk), to_local(dawn)


def moon_phase(unix_ts: float) -> tuple[float, float]:
    """月相:(照亮比例 0~1, 月龄天)。

    Meeus 简化式(平均轨道,不含主摄动),照亮比例误差 ~1%、月龄误差
    <0.5 天 —— 对"今晚受月光影响多大"这一判断足够。**标"估算"**。
    """
    jd = unix_ts / 86400.0 + 2440587.5
    t = (jd - 2451545.0) / 36525.0
    # 月亮-太阳平距角(会合经度差),Meeus 47 章式 47.4 的主项
    D = (297.8501921 + 445267.1114034 * t
         - 0.0018819 * t * t) % 360.0
    m_sun = math.radians((357.5291092 + 35999.0502909 * t) % 360.0)
    m_moon = math.radians((134.9633964 + 477198.8675055 * t) % 360.0)
    # 差动改正(方程中心近似),把平距角修正到真距角,精度 ~0.3°
    elong = D + 1.274 * math.sin(2 * math.radians(D) - m_moon) \
        - 0.186 * math.sin(m_sun)
    illum = (1.0 - math.cos(math.radians(elong))) / 2.0
    age = (elong % 360.0) / 360.0 * 29.530588
    return min(1.0, max(0.0, illum)), age


def moon_radec(unix_ts: float) -> tuple[float, float, float]:
    """月亮赤道坐标与角直径:(ra 度, dec 度, 角直径 毫弧度)。

    Meeus 简化式(椭圆级数主项),坐标误差 ~0.3°、角直径误差 ~1% ——
    月相图上的标注足够,页面一律标"估算"。
    """
    jd = unix_ts / 86400.0 + 2440587.5
    t = (jd - 2451545.0) / 36525.0
    Lp = (218.3164477 + 481267.88123421 * t) % 360.0
    d = math.radians((297.8501921 + 445267.1114034 * t) % 360.0)
    m = math.radians((357.5291092 + 35999.0502909 * t) % 360.0)
    mp = math.radians((134.9633964 + 477198.8675055 * t) % 360.0)
    f = math.radians((93.2720950 + 483202.0175233 * t) % 360.0)
    lam = math.radians(Lp + 6.289 * math.sin(mp))
    beta = math.radians(5.128 * math.sin(f))
    dist_km = 385001.0 - 20905.0 * math.cos(mp)      # 地月距(公里)
    eps = math.radians(23.439 - 0.0000004 * (jd - 2451545.0))
    ra = math.degrees(math.atan2(
        math.sin(lam) * math.cos(eps) - math.tan(beta) * math.sin(eps),
        math.cos(lam))) % 360.0
    dec = math.degrees(math.asin(
        math.sin(beta) * math.cos(eps)
        + math.cos(beta) * math.sin(eps) * math.sin(lam)))
    # 角直径 = 2·arctan(月半径/距离);月亮半径 1737.4 km
    diam_rad = 2.0 * math.atan(1737.4 / dist_km)
    return ra, dec, diam_rad * 1000.0


# ------------------------------------------------------ 月亮与太阳的一天

#: 找月亮升落时的采样步长(秒)。10 分钟足以圈住一次升/落,
#: 之后二分只负责把区间收窄 —— 粗采样不用很准,只要不漏掉变号。
_MOON_STEP_SEC = 600.0
#: 事件时刻的细化容差(秒)。10 s ≪ 模型误差,再细下去没有意义。
_EVENT_TOL_SEC = 10.0

#: 太阳中心在地平线以下的几何高度阈值:含大气折射(约 34')与
#: 日面半径(约 16'),即"日面边缘刚触地平线"的常用判据。
SUNRISE_ALT = -0.833


def _unix_to_local(u: float | None) -> datetime | None:
    """unix 秒 → 本机时区的**朴素**本地 datetime;None 透传。

    用 ``datetime.fromtimestamp`` 而不是固定偏移,跨夏令时也得到真实的
    本地钟面时间,和 ``unix_from_local`` 互逆。
    """
    if u is None:
        return None
    return datetime.fromtimestamp(u)


def _day_bounds(when_local: datetime) -> tuple[float, float]:
    """``when_local`` 所在**本地日**的 [0 点, 次日 0 点) unix 区间。"""
    midnight = when_local.replace(hour=0, minute=0, second=0, microsecond=0)
    t0 = unix_from_local(midnight)
    return t0, t0 + 86400.0


def _bisect_crossing(fn, target: float, t0: float, t1: float,
                     tol: float = _EVENT_TOL_SEC) -> float | None:
    """在 [t0, t1] 内找 ``fn(t) == target`` 的时刻(二分细化)。

    两端同侧(都高于或都低于 target)说明这一段里没有穿越,返回 None ——
    那天这个事件不发生,不能拿 0 或区间端点冒充。
    """
    f0 = fn(t0) - target
    f1 = fn(t1) - target
    if f0 == 0.0:
        return t0
    if f1 == 0.0:
        return t1
    if f0 * f1 > 0.0:
        return None
    while t1 - t0 > tol:
        mid = (t0 + t1) / 2.0
        fm = fn(mid) - target
        if fm == 0.0:
            return mid
        if f0 * fm <= 0.0:
            t1, f1 = mid, fm
        else:
            t0, f0 = mid, fm
    return (t0 + t1) / 2.0


def _golden_max(fn, t0: float, t1: float,
                tol: float = _EVENT_TOL_SEC) -> float:
    """[t0, t1] 上单峰函数的最大值时刻(黄金分割搜索)。

    只在中天附近 ±10 分钟的窗口里调用,那里高度角曲线局部单峰,
    黄金分割比抛物线顶点更不怕三点共线时的数值噪声。
    """
    invphi = (math.sqrt(5.0) - 1.0) / 2.0
    c = t1 - invphi * (t1 - t0)
    d = t0 + invphi * (t1 - t0)
    fc, fd = fn(c), fn(d)
    while t1 - t0 > tol:
        if fc > fd:
            t1, d, fd = d, c, fc
            c = t1 - invphi * (t1 - t0)
            fc = fn(c)
        else:
            t0, c, fc = c, d, fd
            d = t0 + invphi * (t1 - t0)
            fd = fn(d)
    return (t0 + t1) / 2.0


def moon_altaz(unix_ts: float, lat_deg: float,
               lon_deg: float) -> tuple[float, float]:
    """月亮地平坐标 (alt, az, 度);直接复用 moon_radec + altaz。"""
    ra, dec, _diam = moon_radec(unix_ts)
    return altaz(ra, dec, lat_deg, lon_deg, unix_ts)


def moon_events(lat_deg: float, lon_deg: float,
                when_local: datetime) -> dict[str, datetime | None]:
    """``when_local`` 所在**本地日**(0 点起 24 h)的月亮升/落/中天。

    返回 ``{"rise", "set", "transit"}``,均为朴素本地 datetime。极区或
    当天不穿越地平线时 rise/set 为 None —— 那是事实,不是错误。
    ``transit`` 是当天高度角最大的时刻;月亮即使整日在地平线下也有最高点,
    所以照常给出时刻(看不看得见由调用方判断),不用 0 冒充。

    10 分钟粗采样只为圈定变号/峰值区间,再用二分/黄金分割细化到 ≤10 s。
    """
    t0, t1 = _day_bounds(when_local)
    n = int((t1 - t0) / _MOON_STEP_SEC) + 1
    ts = [t0 + i * _MOON_STEP_SEC for i in range(n)]

    def alt_at(t: float) -> float:
        return moon_altaz(t, lat_deg, lon_deg)[0]

    alts = [alt_at(t) for t in ts]

    rise: float | None = None
    set_time: float | None = None
    for i in range(n - 1):
        a, b = alts[i], alts[i + 1]
        # 只有"前一点低于 0、后一点达到/高于 0"才算上升穿越;
        # 反之算下降穿越。恰为 0 的采样点算已在地平线上,避免同一段
        # 被同时判成升和落。
        if rise is None and a < 0.0 <= b:
            rise = _bisect_crossing(alt_at, 0.0, ts[i], ts[i + 1])
        elif set_time is None and a >= 0.0 > b:
            set_time = _bisect_crossing(alt_at, 0.0, ts[i], ts[i + 1])

    i_max = max(range(n), key=lambda k: alts[k])
    if i_max == 0:
        transit = ts[0]                  # 峰值落在日界上,就是 0 点
    elif i_max == n - 1:
        transit = ts[-1]                 # 峰值落在次日 0 点边缘
    else:
        transit = _golden_max(alt_at, ts[i_max - 1], ts[i_max + 1])
    # 非单峰的兜底:细化结果若还不如粗采样峰高,就退回粗采样时刻,
    # 保证 transit 的高度确实不低于当天任何采样点。
    if alt_at(transit) + 1e-9 < alts[i_max]:
        transit = ts[i_max]

    return {
        "rise": _unix_to_local(rise),
        "set": _unix_to_local(set_time),
        "transit": _unix_to_local(transit),
    }


def sun_path(lat_deg: float, lon_deg: float, when_local: datetime,
             step_min: int = 10) -> list[tuple[datetime, float, float]]:
    """本地日 0 点到 24 点、每 ``step_min`` 分钟一个太阳轨迹点。

    返回 ``[(本地时刻, alt, az), ...]``,长度 ``24*60//step_min + 1``。
    地平线以下的点**照常返回**,由调用方自己按时段裁剪 —— 画弧线的
    组件通常还要画"地平线下"的虚线段,过滤掉就画不出来了。
    """
    if step_min <= 0:
        raise ValueError("step_min 必须为正整数分钟")
    t0, t1 = _day_bounds(when_local)
    n = 24 * 60 // step_min + 1
    out: list[tuple[datetime, float, float]] = []
    for i in range(n):
        minutes = min(i * step_min, 24 * 60)
        u = t0 + minutes * 60.0
        ra, dec = sun_radec(u)
        alt, az = altaz(ra, dec, lat_deg, lon_deg, u)
        out.append((datetime.fromtimestamp(u), alt, az))
    return out


def daylight_events(lat_deg: float, lon_deg: float,
                    when_local: datetime) -> dict[str, datetime | None]:
    """本地日的晨昏事件: ``{"dawn", "dusk", "sunrise", "sunset"}``。

    dawn/dusk 复用 ``astro_twilight`` 的 -18° 天文晨昏;但 astro_twilight
    的"夜"定义为当天正午到次日正午,所以**当天早晨的 dawn** 要从前一天
    那一夜(正午-1 天 → 当天正午)的返回值里取,否则 dawn 会跑到 dusk 之后。
    sunrise/sunset 用 -0.833°(含折射与日面半径),在本地日的前/后半段
    各找一次穿越。任何一项当天不发生就是 None,不拿近似值顶替。
    """
    t0, t1 = _day_bounds(when_local)
    noon = t0 + 12 * 3600.0
    sunrise = _sun_crossing(lat_deg, lon_deg, SUNRISE_ALT, t0, noon)
    sunset = _sun_crossing(lat_deg, lon_deg, SUNRISE_ALT, noon, t1)
    dusk, _dawn_next = astro_twilight(lat_deg, lon_deg, when_local)
    _dusk_prev, dawn = astro_twilight(
        lat_deg, lon_deg, when_local - timedelta(days=1))
    return {
        "dawn": dawn,
        "dusk": dusk,
        "sunrise": _unix_to_local(sunrise),
        "sunset": _unix_to_local(sunset),
    }
