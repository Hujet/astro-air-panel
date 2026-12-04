"""SMB 侧实时监控的读取与轻量解析 —— 仪表盘新卡的数据源。

与 ``logstore`` 的分工:logstore 管"收工后的完整归档"(全量下载 + 缓存),
本模块管"**正在写**的日志尾巴":

* PHD2 日志逐行实时追加 → 每次只读文件末尾几十 KB(``read_bytes`` 区间读),
  解析出当前导星段的逐帧误差曲线。
* Autorun 日志**会话结束时一次性落盘**(见 ``autorunlog`` 模块文档),
  所以"运行中的计划"不从这里来 —— 那是帧文件计数(watch + listdir)的事;
  本模块只把**已完结会话**的 AutorunLog 摘成目标块列表(给多任务进度列表)。

所有函数都是纯数据进出、可在工作线程调用;返回值全是可跨线程传递的
简单类型(dataclass / dict / list)。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from astro_smb.autorunlog import AutorunLog, parse_exposure_seconds

#: 尾读窗口。PHD2 约 2s 一帧、每帧约 100 字节 → 96KB ≈ 半小时,
#: 覆盖"刚进入本页"之前的曲线历史;再大只是白读。
TAIL_BYTES = 96 * 1024

# PHD2 设备行(每文件一次):导星相机、增益、赤道仪与两轴导星速率。
# 速率原样透传不标单位 —— PHD2 这两列的含义随版本变,标错了就是编数据。
_RE_EQUIP = re.compile(
    r"^Camera = ([^,]*), gain = (\d+),.*$")
_RE_MOUNT_RATE = re.compile(
    r"^Mount = ([^,]*), xAngle = ([\d.eE+-]+), xRate = ([\d.eE+-]+), "
    r"yAngle = ([\d.eE+-]+), yRate = ([\d.eE+-]+)")

# 段头(每段一次)
_RE_GUIDE_BEGIN = re.compile(
    r"Guiding Begins at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_RE_GUIDE_END = re.compile(
    r"^Guiding Ends at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_RE_PIXEL_SCALE = re.compile(
    r"Pixel scale = ([\d.]+) arc-sec/px")
_RE_EXPOSURE_MS = re.compile(
    r"^Exposure = (\d+) ms")
_RE_DEC_HA = re.compile(
    r"^Dec = ([\d.eE+-]+)(?: deg)?, Hour angle = ([\d.eE+-]+)(?: hr)?, "
    r"Pier side = ([A-Za-z]+)")
#: 帧列头(行首)。数据行以帧号开头,所以要先见过列头才认数据行 ——
#: 与 phd2log 同一判定法。
_FRAME_HEADER_PFX = "Frame,Time,mount"

# 帧行:18 列 CSV,列头 FRAME_HEADER 见 phd2log。逐列下标:
#   1 Time  3 dx  4 dy  5 RARawDistance  6 DECRawDistance  15 SNR  17 ErrorCode
_FRAME_COLS = 18


@dataclass
class GuideTick:
    """一帧导星读数。``ra`` / ``dec`` 单位:有像素尺度时是角秒,否则像素。"""
    t_s: float              # 相对本段 begins 的秒
    ra: float
    dec: float
    snr: float
    lost: bool
    ra_ms: int = 0          # RA 修正脉冲(RADuration,ms;0 = 未发)
    dec_ms: int = 0         # DEC 修正脉冲(DECDuration,ms)
    mass: float = 0.0       # StarMass(星点质量原始值,趋势用)
    ra_g: float = 0.0       # RAGuideDistance(修正后位移,与 raw 同单位)
    dec_g: float = 0.0      # DECGuideDistance(修正后位移)
    hfd: float = 0.0        # 星点 HFD(px,来自 Lock position 行的最近值)


@dataclass
class GuideTail:
    """PHD2 日志尾部解析结果:**当前(最后一段)导星段**。"""
    begins: datetime | None = None
    ended: bool = False             # 尾部看到了 Guiding Ends → 段已收工
    pixel_scale: float | None = None
    exposure_ms: int | None = None
    dec_deg: float | None = None
    hour_angle_hr: float | None = None
    pier_side: str | None = None
    guide_camera: str | None = None
    guide_gain: int | None = None
    mount: str | None = None        # PHD2 设备行的赤道仪名
    x_rate: float | None = None
    y_rate: float | None = None
    hfd: float = 0.0            # 星点 HFD(px,"Lock position" 行最近值)
    frames: list[GuideTick] = field(default_factory=list)

    @property
    def unit(self) -> str:
        return "arcsec" if self.pixel_scale else "px"

    def rms(self) -> tuple[float, float, float] | None:
        """末尾 ``frames`` 的 RA/DEC/总体 RMS(与 phd2log.compute_rms 同口径:
        逐帧位移的均方根)。帧不足两条时 None。"""
        pts = [f for f in self.frames if not f.lost]
        if len(pts) < 2:
            return None
        ra2 = sum(f.ra * f.ra for f in pts) / len(pts)
        dec2 = sum(f.dec * f.dec for f in pts) / len(pts)
        return ra2 ** 0.5, dec2 ** 0.5, (ra2 + dec2) ** 0.5


def read_tail(client, share: str, path: str, size: int,
              limit: int = TAIL_BYTES) -> str:
    """读文件末尾 ``limit`` 字节并按 UTF-8(容错)解码成行列表友好的文本。

    ``size`` 是调用方从 listdir 拿到的文件大小(免得再发一次查询)。
    """
    return _read_range(client, share, path, size, limit, from_end=True)


def read_head(client, share: str, path: str, size: int,
              limit: int = 16 * 1024) -> str:
    """读文件开头 ``limit`` 字节。设备行(相机/赤道仪/像素尺度)只在文件头
    出现一次,尾读窗口盖不到它 —— 仪表盘任务要两段各读一次再合并。
    """
    return _read_range(client, share, path, size, limit, from_end=False)


def _read_range(client, share: str, path: str, size: int, limit: int,
                *, from_end: bool) -> str:
    offset = max(0, int(size) - limit) if from_end else 0
    length = min(limit, int(size)) if from_end else min(limit, int(size))
    if int(size) <= 0:
        return ""
    raw = client.read_bytes(share, path, offset, length)
    text = raw.decode("utf-8-sig", errors="replace")
    if from_end and offset > 0:
        # 掐头:第一行几乎一定被从中间截断,只保 COMPLETELY 完整的行
        nl = text.find("\n")
        if nl >= 0:
            text = text[nl + 1:]
        else:
            text = ""
    return text


def parse_guide_tail(text: str, head_text: str = "") -> GuideTail:
    """从日志**尾部**解析当前导星段。永不抛异常。

    与 ``phd2log.parse_phd2_log`` 的区别:输入可能从文件中间开始
    (看不到 Log enabled / 设备行都可能),所以全部按"最后见到的一行"取状态,
    帧行自解析;段切换("Guiding Begins")时清空帧列表,只留当前段。

    ``head_text``:文件开头一小段(可选)。只从里面取**元数据**
    (设备行/像素尺度/最后一次 Guiding Begins),不取帧 —— 这样段头落在
    尾读窗口之外时,像素尺度与段起点仍有真实出处。
    """
    tail = GuideTail()
    if head_text:
        head = _parse_lines(head_text, GuideTail(), want_frames=False)
        for attr in ("begins", "pixel_scale", "exposure_ms", "dec_deg",
                     "hour_angle_hr", "pier_side", "guide_camera",
                     "guide_gain", "mount", "x_rate", "y_rate"):
            setattr(tail, attr, getattr(head, attr))
    return _parse_lines(text, tail, want_frames=True)


_RE_HFD = re.compile(r"HFD = ([\d.]+) px")


def _parse_lines(text: str, tail: GuideTail, *,
                 want_frames: bool) -> GuideTail:
    for raw in text.splitlines():
        line = raw.strip().rstrip()
        if not line:
            continue
        if (m := _RE_EQUIP.match(line)):
            tail.guide_camera = m.group(1).strip() or None
            try:
                tail.guide_gain = int(m.group(2))
            except ValueError:
                pass
            continue
        if (m := _RE_MOUNT_RATE.match(line)):
            tail.mount = m.group(1).strip() or None
            try:
                tail.x_rate = float(m.group(3))
                tail.y_rate = float(m.group(5))
            except ValueError:
                pass
            continue
        if (m := _RE_PIXEL_SCALE.search(line)):
            try:
                tail.pixel_scale = float(m.group(1))
            except ValueError:
                pass
            continue
        if (m := _RE_DEC_HA.match(line)):
            try:
                tail.dec_deg = float(m.group(1))
                tail.hour_angle_hr = float(m.group(2))
            except ValueError:
                pass
            tail.pier_side = m.group(3)
            continue
        if (m := _RE_EXPOSURE_MS.match(line)):
            try:
                tail.exposure_ms = int(m.group(1))
            except ValueError:
                pass
            continue
        if (m := _RE_GUIDE_BEGIN.search(line)):
            tail.begins = _naive(m.group(1))
            tail.frames = []            # 新段:曲线只看当前段
            tail.ended = False
            continue
        if _RE_GUIDE_END.match(line):
            tail.ended = True
            continue
        if (m := re.search(r"HFD = ([\d.]+) px", line)):
            try:
                tail.hfd = float(m.group(1))   # 最近一次 HFD(帧间更新)
            except ValueError:
                pass
        if line.startswith(_FRAME_HEADER_PFX):
            continue            # 列头行
        if line[:1].isdigit() and len(line.split(",")) >= _FRAME_COLS:
            # **不要求"先见过列头"**:尾读窗口只有几十 KB,而一段导星
            # 可以写几十 MB,列头几乎一定在窗口之外。18 列数字行在本日志
            # 里只有导星帧一种(标定行以方向词开头,INFO 行以 INFO: 开头)。
            if not want_frames:
                continue
            tick = _parse_frame(line, tail.hfd)
            if tick is not None:
                tail.frames.append(tick)
    return tail


def _parse_frame(line: str, hfd: float = 0.0) -> GuideTick | None:
    cols = line.split(",")
    if len(cols) < _FRAME_COLS:
        return None
    try:
        t = float(cols[1])
    except ValueError:
        return None

    def _f(i: int) -> float:
        s = cols[i].strip()
        try:
            return float(s)
        except ValueError:
            return 0.0

    err = cols[17].strip()
    snr = _f(16)
    lost = (err != "0" and err != "") or snr <= 0.0

    def _i(i: int) -> int:
        s = cols[i].strip()
        try:
            return int(float(s))
        except ValueError:
            return 0

    return GuideTick(t_s=t, ra=_f(5), dec=_f(6), snr=snr, lost=lost,
                     ra_ms=_i(9), dec_ms=_i(11), mass=_f(15),
                     ra_g=_f(7), dec_g=_f(8), hfd=hfd)


def _naive(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 计划摘要

@dataclass
class GroupSummary:
    """一个目标块里的一类帧(light / dark / flat / bias)的计数。"""
    frame_type: str                 # light | dark | flat | bias | (未知)
    planned: int | None
    done: int
    exposure_s: float | None

    def as_dict(self) -> dict:
        return dict(frame_type=self.frame_type, planned=self.planned,
                    done=self.done, exposure_s=self.exposure_s)


@dataclass
class BlockSummary:
    """一个目标块的摘要(给多任务进度列表;全部可序列化)。"""
    target: str
    begin: str                      # ISO 文本,跨线程传递免 datetime 依赖
    finished: bool
    manual_stop: bool
    planned: int | None             # light 组的 planned 求和(没有 light 组则 None)
    done: int                       # total_frames
    exposure_s: float | None        # light 组曝光(秒)
    ra: str | None                  # 原文 '22h31m5s'
    dec: str | None
    solve_stars: int | None         # AutoCenter 板解析星数(最后一次)
    solve_angle: float | None       # 板解算的相机旋转角(度,构图模拟用)
    af_ok: bool | None              # 最后一次 AutoFocus 是否成功
    af_position: int | None
    af_temperature: float | None
    end: str | None = None          # 块结束时刻(ISO;仍开放为 None)
    #: 按帧类型分的明细 —— 平场/暗场/偏置各拍了多少
    groups: list[GroupSummary] = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(target=self.target, begin=self.begin,
                    finished=self.finished, manual_stop=self.manual_stop,
                    planned=self.planned, done=self.done,
                    exposure_s=self.exposure_s, ra=self.ra, dec=self.dec,
                    solve_stars=self.solve_stars, solve_angle=self.solve_angle,
                    af_ok=self.af_ok, af_position=self.af_position,
                    af_temperature=self.af_temperature, end=self.end,
                    groups=[g.as_dict() for g in self.groups])


@dataclass
class PlanSummary:
    """一个 Autorun 日志文件最后一个会话的摘要。"""
    source: str
    plan_no: int | None
    session_end: str | None         # Log disabled 时间(空 = 会话仍开放/截断)
    blocks: list[BlockSummary] = field(default_factory=list)
    flips: list[str] = field(default_factory=list)
    #: ASIAIR 自己报告的极轴对齐结果(最后一次):{"time": str, "total_arcmin": float|None, "raw": str}
    polar: dict | None = None


def plan_summary(log: AutorunLog) -> PlanSummary | None:
    """取最后一个会话,摘要成目标块列表。没有会话时 None。"""
    if not log.sessions:
        return None
    s = log.sessions[-1]
    blocks: list[BlockSummary] = []
    for b in s.blocks:
        lights = [g for g in b.groups if g.frame_type == "light"]
        planned = None
        exposure = None
        if lights:
            vals = [g.planned for g in lights if g.planned]
            planned = sum(vals) if vals else None
            for g in lights:
                if g.exposure:
                    exposure = parse_exposure_seconds(g.exposure)
                    if exposure is not None:
                        break
        solve = angle = None
        for ac in reversed(b.autocenter):
            if solve is None and ac.solve_stars is not None:
                solve = ac.solve_stars
            if angle is None and ac.solve_angle is not None:
                angle = ac.solve_angle
            if solve is not None and angle is not None:
                break
        af_ok = af_pos = af_temp = None
        if b.autofocus:
            af = b.autofocus[-1]
            af_ok, af_pos, af_temp = af.success, af.focused_position, \
                af.temperature
        # 按帧类型分组的明细:亮场/暗场/平场/偏置各拍了几张、计划几张
        groups: list[GroupSummary] = []
        for g in b.groups:
            groups.append(GroupSummary(
                frame_type=(g.frame_type or "light"),
                planned=g.planned, done=g.actual,
                exposure_s=parse_exposure_seconds(g.exposure)))
        blocks.append(BlockSummary(
            target=b.target,
            begin=b.begin_time.isoformat(timespec="seconds"),
            finished=b.end_mode == "Finish",
            manual_stop=b.manual_stop,
            planned=planned, done=b.total_frames,
            exposure_s=exposure, ra=b.ra, dec=b.dec,
            solve_stars=solve, solve_angle=angle, af_ok=af_ok,
            af_position=af_pos, af_temperature=af_temp,
            end=(b.end_time.isoformat(timespec="seconds")
                 if b.end_time else None),
            groups=groups))
    flips = [ln for ln in s.unparsed_lines if _RE_FLIP.search(ln)]
    # LogEvent 的字段是 ``event``(审计抓到 .text 让整个摘要任务失败)
    flips += [ev.event for ev in s.misc_events if _RE_FLIP.search(ev.event)]
    polar = None
    for rec in reversed(getattr(s, "polar", ()) or ()):
        polar = {"time": rec.time.isoformat(timespec="seconds"),
                 "total_arcmin": rec.total_arcmin, "raw": rec.raw}
        break
    return PlanSummary(source=log.source, plan_no=s.plan_no,
                       session_end=(s.disabled_at.isoformat(timespec="seconds")
                                    if s.disabled_at else None),
                       blocks=blocks, flips=flips, polar=polar)


_RE_FLIP = re.compile(r"flip", re.IGNORECASE)
