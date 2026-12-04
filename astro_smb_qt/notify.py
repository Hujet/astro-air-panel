"""系统通知:Windows 托盘气泡(失败静默降级)。

仪表盘用它在**阈值被越过的那一刻**叫人:帧延迟、导星 RMS 超限、丢星、
磁盘将满。规则的克制:

* **每类事件一个冷却窗**(默认 10 分钟)。导星差 20 分钟只值得看一眼,
  不是每 10 秒弹一次;
* 托盘不可用/没有 QApplication 时静默返回 False —— 通知是锦上添花,
  绝不能因为它让主流程抛异常;
* 不自己攒历史:事件同时写进调用方的列表(界面里那份才是记录)。
"""
from __future__ import annotations

import logging
import time

from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from astro_smb_qt import icons, theme

log = logging.getLogger(__name__)

COOLDOWN_S = 600
_tray: QSystemTrayIcon | None = None
_last: dict[str, float] = {}


def _ensure_tray() -> QSystemTrayIcon | None:
    global _tray
    if _tray is not None:
        return _tray
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return None
    try:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        tray = QSystemTrayIcon(icons.icon("sky", 32, theme.Q.ACCENT), app)
        tray.setToolTip("Astro Air Panel")
        tray.show()
        _tray = tray
        return tray
    except Exception:            # noqa: BLE001 - 无桌面会话就放弃
        log.debug("托盘不可用", exc_info=True)
        return None


def notify(title: str, body: str, *, key: str = "",
           cooldown: float = COOLDOWN_S) -> bool:
    """弹一条托盘通知。冷却期内同 key 返回 False(没弹)。"""
    now = time.monotonic()
    if key:
        last = _last.get(key, 0.0)
        if now - last < cooldown:
            return False
        _last[key] = now
    tray = _ensure_tray()
    if tray is None:
        return False
    try:
        tray.showMessage(title, body, QSystemTrayIcon.MessageIcon.Information,
                         8000)
        return True
    except Exception:            # noqa: BLE001
        log.debug("通知发送失败", exc_info=True)
        return False


def reset() -> None:
    """测试用:清空冷却表。"""
    _last.clear()
