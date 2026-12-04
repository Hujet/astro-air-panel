"""操作本机(运行 Astro Air Panel 的这台电脑)的只读参数。

仪表盘头部要显示"这台电脑"的状态 —— 与设备侧数据(volume_info 是
ASIAIR 的盘)区分开:这里全是**本机**的 IP、电源。拿不到的项返回 None,
界面显示"——",不编数。
"""
from __future__ import annotations

import ctypes
import re
import socket
import subprocess
import threading
import time


def local_ip() -> str | None:
    """本机在局域网里的 IP(UDP connect 探测,**不发包**)。

    connect 一个不可路由地址只为让协议栈选出口网卡 —— 没有任何包上线。
    多网卡时选的是"默认路由那个",与连 ASIAIR 用的通常正好是同一块。
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def battery() -> dict | None:
    """电源状态 {ac: bool, percent: int(0-100), seconds: 剩余秒|-1}。

    Windows 走 GetSystemPowerStatus(零依赖);拿不到(无电池/非 Windows)
    返回 None。
    """
    if not hasattr(ctypes, "windll"):
        return None

    class _PSP(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("Reserved0", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong)]

    ps = _PSP()
    try:
        if not ctypes.windll.kernel32.GetSystemPowerStatus(
                ctypes.byref(ps)):
            return None
    except OSError:
        return None
    pct = ps.BatteryLifePercent
    if pct > 100:            # 255 = 未知
        return None
    return {"ac": ps.ACLineStatus == 1, "percent": int(pct),
            "seconds": int(ps.BatteryLifeTime)}


#: netsh 的输出随系统语言变(中文系统是"信号/接收速率"),两种都认。
_RE_SSID = re.compile(r"^\s*SSID\s*:\s*(\S.*?)\s*$", re.MULTILINE)
_RE_SIGNAL = re.compile(r"^\s*(?:Signal|信号)\s*:\s*(\d+)%", re.MULTILINE)
_RE_RX = re.compile(r"(?:Receive rate|接收速率)[^:：]*[:：]\s*([\d.]+)")
_RE_TX = re.compile(r"(?:Transmit rate|传输速率)[^:：]*[:：]\s*([\d.]+)")


def wifi_signal() -> dict | None:
    """当前 Wi-Fi 关联:{ssid, percent, rx_mbps, tx_mbps}。拿不到返回 None。

    ``netsh wlan show interfaces`` 是 Windows 自带的只读查询;它给的是
    **链路速率**与信号百分比,不是吞吐 —— 吞吐看传输队列的实时速度,
    两者在界面上分开标,不混成一个数。

    查询放在后台线程里(30 秒缓存、过期先返回旧值):状态栏每 5 秒刷一次,
    绝不能为了读一行 SSID 让 UI 等一个子进程。
    """
    global _wifi_busy
    now = time.monotonic()
    if _wifi_cache is not None and now - _wifi_cache[0] < 30.0:
        return _wifi_cache[1]
    if not _wifi_busy:
        _wifi_busy = True
        threading.Thread(target=_wifi_refresh, daemon=True,
                         name="wifi-probe").start()
    return _wifi_cache[1] if _wifi_cache is not None else None


def _wifi_refresh() -> None:
    global _wifi_cache, _wifi_busy
    try:
        val = _wifi_query()
    finally:
        _wifi_busy = False
    _wifi_cache = (time.monotonic(), val)


_wifi_cache: tuple[float, dict | None] | None = None
_wifi_busy = False


def _wifi_query() -> dict | None:
    if not hasattr(ctypes, "windll"):
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True, timeout=4, creationflags=flags).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.decode("mbcs", errors="replace") if out else ""
    m = _RE_SSID.search(text)
    if not m:
        return None                  # 没有关联任何 Wi-Fi(有线/热点未连)
    sig = _RE_SIGNAL.search(text)
    rx = _RE_RX.search(text)
    tx = _RE_TX.search(text)

    def _f(mo) -> float | None:
        try:
            return float(mo.group(1)) if mo else None
        except ValueError:
            return None

    return {"ssid": m.group(1), "percent": int(sig.group(1)) if sig else None,
            "rx_mbps": _f(rx), "tx_mbps": _f(tx)}
