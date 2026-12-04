"""已连接设备的**状态推断**。

ASIAIR 的 SMB 共享只有文件,没有"设备在线"这种实时状态。这里能诚实给出的,
是**从文件里能读到的事实**:

* 主相机:``INSTRUME`` / ``CCD-TEMP`` / ``GAIN`` / ``XBINNING``(最新一帧帧头);
* 导星相机与赤道仪:PHD2 日志设备行(相机名、增益、赤道仪名、两轴速率);
* 滤镜轮:最新一帧的 ``FILTER``;
* 电调焦:帧头 ``FOCUS``/``FOCPOS``,没有就用 Autorun 日志里最后一次自动对焦位置;
* 旋转器:最近一次板解算的 Angle(``BlockSummary.solve_angle``)。

每一项都带 ``source``(帧头 / PHD2 / Autorun),界面照原样显示 —— 用户
要能分清"这是刚读到的"还是"这是上一段会话留下的"。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class DeviceStatus:
    key: str
    name: str
    value: str
    source: str
    tone: str | None = None

    def as_dict(self) -> dict:
        return dict(key=self.key, name=self.name, value=self.value,
                    source=self.source, tone=self.tone)


def _num(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _first(cards: dict, *keys):
    for k in keys:
        v = cards.get(k)
        if v not in (None, "", 0):
            return v
    return None


def infer(cards: dict | None, tail=None, summary=None) -> list[DeviceStatus]:
    """帧头 + PHD2 尾读 + Autorun 摘要 → 设备行(拿不到就 value="—")。"""
    cards = dict(cards or {})
    out: list[DeviceStatus] = []

    # -- 主相机 ------------------------------------------------------
    cam = _first(cards, "INSTRUME", "CAMERA", "CAMERAN")
    temp = _num(cards.get("CCD-TEMP"))
    gain = _num(cards.get("GAIN"))
    binf = _num(_first(cards, "XBINNING", "BINNING")) or 1
    bits = []
    if temp is not None:
        bits.append(f"{temp:.1f} °C")
    if gain is not None:
        bits.append(f"Gain {gain:.0f}")
    if cam is not None or temp is not None or gain is not None:
        bits.append(f"Bin {binf:.0f}×")
    out.append(DeviceStatus(
        "camera", str(cam or "主相机"),
        " · ".join(bits) if bits else "—",
        "帧头" if cam or temp is not None else "—",
        None if temp is None or temp <= -5 else "warn"))

    # -- 导星相机 ----------------------------------------------------
    gcam = getattr(tail, "guide_camera", None)
    ggain = getattr(tail, "guide_gain", None)
    scale = getattr(tail, "pixel_scale", None)
    gbits = []
    if ggain:
        gbits.append(f"Gain {ggain}")
    if scale:
        gbits.append(f"{float(scale):.2f}″/px")
    out.append(DeviceStatus(
        "guide", str(gcam or "导星相机"),
        " · ".join(gbits) if gbits else "—",
        "PHD2" if gcam else "—"))

    # -- 赤道仪 ------------------------------------------------------
    mount = getattr(tail, "mount", None)
    pier = getattr(tail, "pier_side", None)
    xr = getattr(tail, "x_rate", None)
    yr = getattr(tail, "y_rate", None)
    mbits = []
    if pier:
        mbits.append(_pier_text(pier))
    if xr is not None and yr is not None:
        mbits.append(f"RA {xr:g} · DEC {yr:g}")
    out.append(DeviceStatus(
        "mount", str(mount or "赤道仪"),
        " · ".join(mbits) if mbits else "—",
        "PHD2" if mount or pier else "—"))

    # -- 滤镜轮 ------------------------------------------------------
    filt = _first(cards, "FILTER", "FILTER1")
    out.append(DeviceStatus(
        "filter", "滤镜轮", str(filt) if filt else "—",
        "帧头" if filt else "—"))

    # -- 电调焦 ------------------------------------------------------
    pos = _num(_first(cards, "FOCUS", "FOCPOS", "FOCUSPOS"))
    af = None
    if summary is not None:
        for ps in getattr(summary, "plan_summaries", None) or []:
            for b in getattr(ps, "blocks", None) or []:
                if b.af_position is not None:
                    af = b
    if pos is not None:
        out.append(DeviceStatus("focus", "电调焦", f"{pos:.0f}",
                                "帧头"))
    elif af is not None:
        bits = [f"{af.af_position:.0f}"]
        if af.af_temperature is not None:
            bits.append(f"{float(af.af_temperature):.1f} °C")
        out.append(DeviceStatus("focus", "电调焦", " · ".join(bits),
                                "Autorun · 上次 AF"))
    else:
        out.append(DeviceStatus("focus", "电调焦", "—", "—"))

    # -- 旋转器 ------------------------------------------------------
    angle = None
    if summary is not None:
        for ps in getattr(summary, "plan_summaries", None) or []:
            for b in reversed(getattr(ps, "blocks", None) or []):
                if b.solve_angle is not None:
                    angle = b.solve_angle
                    break
    out.append(DeviceStatus(
        "rotator", "旋转器",
        f"{float(angle):.1f}°" if angle is not None else "—",
        "板解算" if angle is not None else "—"))
    return out


def _pier_text(pier: str) -> str:
    # PHD2 日志原样给 East/West —— 不翻译成"东垂/西垂"以外的说法
    return f"望远镜位置 {pier}"
