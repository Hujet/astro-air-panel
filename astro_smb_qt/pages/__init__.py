"""十页。**加一页 = 加一个模块 + 在这里注册**,外壳零改动。

顺序与 tag 和另外两套前端一致(用户的肌肉记忆在导航那一列上)。
Dashboard 置顶:它是"此刻",不是某一类对象 —— 但 tag 排在最后注册
不影响导航顺序(顺序由 ``shell.NAV_GROUPS`` 决定)。
"""
from __future__ import annotations

from astro_smb_qt.pages.browser import BrowserPage
from astro_smb_qt.pages.dashboard import DashboardPage
from astro_smb_qt.pages.devices import DevicesPage
from astro_smb_qt.pages.guiding import GuidingPage
from astro_smb_qt.pages.history import HistoryPage
from astro_smb_qt.pages.nightreport import NightReportPage
from astro_smb_qt.pages.process import ProcessPage
from astro_smb_qt.pages.records import RecordsPage
from astro_smb_qt.pages.scan import ScanPage
from astro_smb_qt.pages.setup import SetupPage
from astro_smb_qt.pages.space import SpacePage
from astro_smb_qt.pages.fitsview import FitsViewPage
from astro_smb_qt.pages.sky3d import Sky3DPage
from astro_smb_qt.pages.transfers import TransfersPage

PAGE_CLASSES = {
    "dashboard": DashboardPage,
    "night": NightReportPage,
    "browse": BrowserPage,
    "records": RecordsPage,
    "guiding": GuidingPage,
    "sky": Sky3DPage,
    "fits": FitsViewPage,
    "process": ProcessPage,
    "space": SpacePage,
    "devices": DevicesPage,
    "scan": ScanPage,
    "setup": SetupPage,
    "history": HistoryPage,
    "transfers": TransfersPage,
}


def build_pages(shell) -> dict:
    return {tag: cls(shell) for tag, cls in PAGE_CLASSES.items()}


__all__ = ["PAGE_CLASSES", "build_pages"]
