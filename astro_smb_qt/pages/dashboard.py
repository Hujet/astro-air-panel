"""实时仪表盘(首页):一屏回答"现在还能不能继续拍"。

三条铁律(违反任何一条,这一页就失去了存在的意义):

1. **只认真实数据。** 每个数字都能追到一个具体来源(``shell.conn`` /
   ``shell.watch`` / ``shell.transfers.jobs`` / ``LogStore.summaries`` /
   ``client.volume_info`` / 最新一帧的 FITS 头与像素 / PHD2 日志尾读);
   没有就说"——",**不许拿 0 或空串顶替**。派生值(剩余可拍张数、
   中心区星点统计、距中天倒计时)必须带"(派生)"。
2. **单一口径判"在拍"。** 会话是否在跑只有 ``RunWatcher`` 一个裁判
   (帧 mtime 心跳);本页对 ``age_s`` 只做"帧延迟"提示,
   **永远不判 BAD** —— 判"停了"是 watcher 的事,越权会在
   换目标 / Dither / 对焦期间谎报"已停止拍摄"。
3. **慢源只影响自己那一格。** 日志解析、容量查询、FITS 像素全部在后台线程
   (各自的世代),失败写进那一格的错误态;**绝不整页转圈**。

数据来源的分工(与 ``livemon`` 模块文档一致):

* **运行中的计划**只有帧文件心跳(watch)与目录计数 —— Autorun 日志是
  会话结束时一次性落盘的,运行中根本看不到;
* **PHD2 导星日志逐行实时追加** → 尾读几十 KB 就有逐帧误差曲线;
* **已完结会话**的目标列表/AutoFocus/板解析星数/中天翻转事件来自
  ``LogStore.summaries``(缓存命中时零读盘)。
"""
from __future__ import annotations

import logging
import math
import re
import time
from collections import deque
from datetime import datetime, timedelta

import numpy as np
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtCore import QMimeData
from PySide6.QtGui import QDrag, QImage
from PySide6.QtWidgets import (QFileDialog, QLabel, QProgressBar, QSlider,
                               QSplitter, QWidget)

from astro_smb import astro
from astro_smb import dso
from astro_smb_app import report as session_report
from astro_smb_app import settings
from astro_smb_app import skycatalog
from astro_smb_app.livemon import (
    GuideTail, parse_guide_tail, read_head, read_tail,
)
from astro_smb.fitshdr import parse_fits_header
from astro_smb.fitsimage import (
    StretchParams, debayer_superpixel, decode_pixels, geometry_from_header,
    normalize_bayer, stretch, unit_scale_for,
)
from astro_smb.i18n import N_, gettext as _
from astro_smb.stars import detect_stars, green_superpixel
from astro_smb.util import human_size
from astro_smb_app import transfers as xfer
from astro_smb_app.logstore import load_site
from astro_smb_app.watcher import IDLE_GRACE_S
from astro_smb_qt import notify
from astro_smb_qt import theme
from astro_smb_qt import widgets as W
from astro_smb_qt.pages.base import Page, PageHeader, page_layout
from astro_smb_qt.workers import CancelToken, with_client

log = logging.getLogger(__name__)

#: 容量读数的刷新节奏。它是最慢的一类读数(SMB 卷信息),太勤没有意义
REFRESH_VOLUME_S = 60
#: 导星尾读 + 帧目录计数的节奏。PHD2 约 2s 一帧,10s 足够"实时"
REFRESH_LIVE_S = 10
#: 链路延迟折线保留的样本数(心跳 4s 一次 → 约 4 分钟窗口)
RTT_POINTS = 60
#: 帧延迟判定的下限。**与 watcher 的"会话还在跑"容差取同一个值**:
#: 本页若用更小的阈值,会出现"左边说正在拍摄、右边说帧断了"——
#: 同一个问题只能有一个裁判。
FRAME_LATE_S = IDLE_GRACE_S
#: 相机温度曲线保留的采样数(每帧一个采样)
TEMP_POINTS = 30
#: 导星 RMS 达标线(与导星分析页同一口径)
GUIDE_LIMIT_AS = 1.20
#: 预览缩略图最长边(逻辑像素)。用户验收"图形为主"后放大一档 ——
#: 多出来的带宽只在一帧的变化量上,不随刷新频率翻倍
PREVIEW_MAX_PX = 520
#: 星点统计的取样区边长(全幅中央)。全幅跑背景估计太贵,
#: 而判断"星点有没有变大"只需要视场中心
STAR_CROP_PX = 1024
#: 预览像素读取的上限。超过直接放弃(不是缩参,是不读):
#: 100MB 在 WiFi SMB 上要好几秒,卡住的是下一帧的预览
PREVIEW_MAX_BYTES = 200 * 1024 * 1024
#: 帧轮询节奏:空闲 12s;正在拍摄时 5s —— 新帧落盘后预览最迟 5s 跟上
#: (用户验收:SMB 要能实时读到最新数据)。
_FRAME_POLL_IDLE_MS = 12000
_FRAME_POLL_SHOOTING_MS = 5000
#: 同一帧连续读失败的容忍次数:超过就记 key 跳过并明说,避免无限空转
_FRAME_MAX_FAILS = 2

# ---- 构图模拟的配置(用户选择,不是读数)---------------------------
# 常见 ASI 相机的传感器(宽 px, 高 px, 像元 µm)。FOV = 2·atan(边长/2f)。
FRAME_CAMERAS = (
    ("ASI2600/571", 6248, 4176, 3.76),
    ("ASI533", 3008, 3008, 3.76),
    ("ASI585", 3840, 2160, 2.90),
    ("ASI6200", 9576, 6388, 3.76),
    ("ASI174", 1936, 1216, 5.86),
)
FRAME_FOCALS = (135, 180, 250, 300, 400, 500, 600, 750, 800, 1000, 1350)
FRAME_MOSAICS = ((1, 1), (2, 1), (1, 2), (2, 2), (3, 2), (2, 3), (3, 3))
#: 马赛克相邻两帧的重叠率(行业惯例 15%~20%,取 15% 保守值)
FRAME_OVERLAP = 0.15
#: 背景亮度趋势保留的采样数(每帧一个)
BG_POINTS = 40


class DashboardPage(Page):
    TITLE = N_("实时仪表盘")
    SUBTITLE = N_("一屏读完:拍摄 · 导星 · 构图 · 指向 · 相机 · 月相晨昏")

    def __init__(self, shell):
        super().__init__(shell)
        self._watch: dict = {}
        self._rtt: deque = deque(maxlen=RTT_POINTS)
        self._volume = None            # volume_info 的 (total, free, percent)
        self._volume_err = ""
        self._summary = None           # LogSummary(只有摘要,不含逐帧)
        self._summary_busy = False
        self._header: dict = {}        # 最新一帧的 FITS 头卡片
        self._header_key = ""
        self._header_busy = False
        self._frame_busy = False       # 像素/星点派生的在途标记
        self._frame_key = ""           # 像素取的是哪一帧(路径|mtime|size)
        self._frame_mtime: float | None = None   # 最新一帧的落盘时刻
        self._frame_fails = 0          # 同一帧连续读失败计数(写一半的文件)
        self._preview_img: QImage | None = None
        self._stars: dict | None = None    # {n, fwhm_px, crop, stars, box}
        self._bg_hist: deque = deque(maxlen=BG_POINTS)   # [(unix, bg ADU)]
        #: 上一帧的原始缩略图:帧间差分只跟它比,不再多下一次盘
        self._prev_thumb = None
        self._diff_img: QImage | None = None
        self._diff_txt = ""
        #: 本次会话经手的帧质量记录(废片候选评分的数据源)
        self._frame_hist: deque = deque(maxlen=240)
        self._last_score: int | None = None
        self._auto_frame = True      # 帧头一到就自动匹配相机/焦距(用户改过就不再抢)
        # 构图卡的可选相机/焦距**不是写死的**:帧头一到,真实读数插到最上面。
        # 写死清单认不得用户的相机(用户验收:一直显示 2600MC 但接的不是),
        # 焦距也一样 —— 帧头 FOCALLEN 是多少就是多少,不往清单上凑。
        self._cam_specs: list[tuple[str, int, int, float]] = list(FRAME_CAMERAS)
        self._focal_list: list[float] = list(FRAME_FOCALS)
        self._events: list[dict] = []      # 事件记录(报告里带出去)
        self._frame_size: int | None = None   # 最新一帧字节数(剩余可拍用)
        self._temp_hist: deque = deque(maxlen=TEMP_POINTS)   # [(unix, temp)]
        self._tail: GuideTail | None = None
        self._tail_busy = False
        self._frame_dir = ""           # 帧计数目录(由尾读任务顺带回填)
        self._frame_count: int | None = None
        self._plan: list[dict] = []    # 最近已完结会话的目标块摘要
        self._plan_meta: dict = {}
        self._total_s = 0.0            # 计划卡"总曝光"(派生)
        self._to_meridian_s: float | None = None
        # 当天缓存:月升月落 / 太阳轨迹 / 晨昏(跨天自动重算)
        self._moon_day = None
        self._moon_events: dict = {}
        self._daylight_day = None
        self._daylight: dict = {}
        self._sunpath_day = None
        self._sunpath: list = []
        self._tpath: list = []
        self._tpath_key: tuple | None = None
        self._dev_seen: set[str] = set()
        self._layout_edit = False
        self._drag_from = None
        self._asiair_pa: dict | None = None
        # 实时叠加:参考帧的灰度缩略、累加缓冲与帧数
        self._ov_ref = None
        self._ov_acc = None
        self._ov_n = 0
        self._ov_auto_off = False   # 手动关过叠加后,不再自动开
        self._ov_ring: list = []    # 最近 N 帧对齐后的缩略(Σ裁切用)
        # 显示参数(仅影响预览渲染,不改读数)与最近一次原始缩略
        self._disp = StretchParams()
        self._last_thumb = None
        self._auto_stretch = True
        self._show_wcs = False
        # 最近一帧的完整像素与 Bayer 排列(显示对话框重渲染用,别下盘)
        self._last_arr = None
        self._last_pattern = None
        # 预览渲染 bin:1 = 最细;2/4 = 先合并再拉伸(拖滑杆更跟手)
        self._preview_bin = 1
        self._frame_kwargs: dict = {}
        self._lon: float | None = None
        self._twilight: tuple | None = None   # (dusk, dawn) 当夜缓存
        self._sys_tick = 0                    # 本机参数 30s 刷一次的计数
        self._cancel = CancelToken()
        self._build()

        shell.watch.connect(self._on_watch)
        shell.heartbeat.connect(self._on_heartbeat)
        shell.transfers_changed.connect(self._refresh_queue)
        shell.logs_ready.connect(self._refresh_guide)

        # **1s 一拍的本地时钟**:只重算"距上一帧多久 / 距中天多久 / 本地时刻"
        # 这类随时间流逝的读数,不发任何网络请求 —— 网络读数各有自己的节奏
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._apply_live)
        self._clock.start(1000)
        self._live_timer = QTimer(self)
        self._live_timer.timeout.connect(self._refresh_live)
        self._live_timer.start(REFRESH_LIVE_S * 1000)
        self._vol_timer = QTimer(self)
        self._vol_timer.timeout.connect(self._refresh_volume)
        self._vol_timer.start(REFRESH_VOLUME_S * 1000)
        # 预览轮询:watcher 的 seq 不动也要看一眼盘上有没有新帧。
        # 用户验收:"Live preview 一直显示放进去的测试照片" —— 旧逻辑只在
        # watcher 换目标/换帧号时才重新取,相机在 ASIAIR 外拍(或 seq 不刷新)
        # 时预览就永远停在第一次看到的那张。12s 一次 listdir 很便宜;
        # 文件没变就不会重新下载(见 _maybe_fetch_frame 的 key 判定)。
        self._frame_timer = QTimer(self)
        self._frame_timer.timeout.connect(self._maybe_fetch_frame)
        self._frame_timer.start(_FRAME_POLL_IDLE_MS)
        # 副机(第二台设备)轮询:双机同屏。独立连接、独立节奏,主机的
        # 任何轮询都不被它阻塞(每次都是 with_client 的新连接)。
        self._rig2: dict = {"host": "", "factory": None, "busy": False}
        self._rig2_timer = QTimer(self)
        self._rig2_timer.timeout.connect(self._rig2_poll)
        self._rig2_timer.start(20000)
        self._seestar_busy = False
        # Seestar 状态轮询(15s):连上后状态卡持续刷新,不是只读一次
        self._seestar_timer = QTimer(self)
        self._seestar_timer.timeout.connect(self._seestar_poll)
        self._seestar_timer.start(15000)
        # 星表已下载就在后台打开(35.6 MB,不能占 UI 线程)
        if skycatalog.available():
            skycatalog.warm()

    # ------------------------------------------------------------ 界面

    def _build(self) -> None:
        root = page_layout(self)
        self.header = PageHeader(_(self.TITLE), _(self.SUBTITLE))
        # **主时钟**:用户验收 —— 当前时间是这页最大的"现在",
        # 32px 强调色,不是角落小字。(本机 IP/电源移到底部原生状态栏。)
        self.clock_lbl = W.label("", role="clock")
        self.header.add_action(self.clock_lbl)
        self.refresh_btn = W.button(_("刷新"), icon="refresh",
                                    on_click=self._refresh_all)
        self.header.add_action(self.refresh_btn)
        self.layout_btn = W.check(_("布局"), on_change=self._toggle_layout_edit)
        self.header.add_action(self.layout_btn)
        self.header.add_action(W.button(_("板块…"), on_click=self._layout_dialog))
        self.header.add_action(W.button(_("导出报告"), icon="file-fits",
                                        on_click=self._export_report))
        root.addWidget(self.header)

        # -- A 行:三个**始终有意义**的读数(拍摄 / 导星 / 容量)---------
        # 原来是五格等宽:其中"延迟"和"传输队列"在底部状态栏里已经有了,
        # 而且九成时间它们是 10ms 和空——重复且占宽。现在改内联排版
        # (标签在数字右侧),整条高度不到原来一半。
        # 延迟/队列改成**有事才出现**:传输中冒出速度、链路变慢才显示延迟。
        kpis = QWidget()
        row = W.hbox(kpis, gap="xl")
        self.k_shoot = W.MetricTile("—", _("实时拍摄"), inline=True)
        self.k_guide = W.MetricTile("—", _("导星 RMS″"), inline=True)
        self.k_disk = W.MetricTile("—", _("可用容量"), inline=True)
        self.k_queue = W.MetricTile("—", _("传输"), inline=True)
        self.k_link = W.MetricTile("—", _("延迟 ms"), inline=True)
        for t in (self.k_shoot, self.k_guide, self.k_disk,
                  self.k_queue, self.k_link):
            row.addWidget(t, 0)
        row.addStretch(1)
        for t in (self.k_queue, self.k_link):
            W.show_if(t, False)          # 默认不占位,有数据才出现
        root.addWidget(kpis)
        root.addWidget(self._build_device_strip())

        # -- B/C 两行:**图形为主 + 卡片合并**。B 行左大图 / 右导星(整行高),
        # C 行「指向与构图」/ 计划 / 相机。行高给**最小高 + 伸展**:
        # 窗口更大时卡片一起长,不留黑边;窗口变小时由 minimumSize 兜底,
        # 不会出现 QBoxLayout 的整体等比压缩(见第三轮踩坑记录)。
        self._grid = QWidget()
        col = W.vbox(self._grid, gap="card")

        # 行/列都用 QSplitter:用户可以直接拖分隔条改大小(布局可自定义)
        row_b = QSplitter(Qt.Horizontal)
        row_b.setChildrenCollapsible(False)
        self.preview_card = self._build_preview()
        self.guide_card = self._build_guide()
        self.seestar_card = self._build_seestar_card()
        row_b.addWidget(self.preview_card)
        row_b.addWidget(self.guide_card)
        row_b.addWidget(self.seestar_card)      # Seestar 模式才显示
        self.seestar_card.hide()
        row_b.setStretchFactor(0, 6)
        row_b.setStretchFactor(1, 5)
        row_b.setMinimumHeight(300)

        row_c = QSplitter(Qt.Horizontal)
        row_c.setChildrenCollapsible(False)
        self.frame_card = self._build_frame_point()
        self.plan_card = self._build_plan()
        self.cam_card = self._build_cam()
        self.rig2_card = self._build_rig2()
        row_c.addWidget(self.frame_card)
        row_c.addWidget(self.plan_card)
        row_c.addWidget(self.cam_card)
        row_c.addWidget(self.rig2_card)
        row_c.setStretchFactor(0, 4)
        row_c.setStretchFactor(1, 3)
        row_c.setStretchFactor(2, 5)
        row_c.setStretchFactor(3, 3)
        row_c.setMinimumHeight(316)
        # 双机同屏的副机卡默认隐藏:「Panels…」里勾选才出现,不挤默认布局
        self.rig2_card.hide()

        self._row_split = QSplitter(Qt.Vertical)
        self._row_split.setChildrenCollapsible(False)
        self._row_split.addWidget(row_b)
        self._row_split.addWidget(row_c)
        # 底部时间轴/极轴条**进竖向 Splitter**:用户验收"允许调整不同板块
        # 的大小" —— 三段都能拖;最小高度在 _build_bottom_strip 里兜底
        self.bottom_card = self._build_bottom_strip()
        self._row_split.addWidget(self.bottom_card)
        self._row_split.setStretchFactor(0, 3)
        self._row_split.setStretchFactor(1, 3)
        self._row_split.setStretchFactor(2, 1)
        col.addWidget(self._row_split, 1)
        self._row_b, self._row_c = row_b, row_c
        self._card_map = {
            "preview": self.preview_card, "guide": self.guide_card,
            "frame": self.frame_card, "plan": self.plan_card,
            "cam": self.cam_card, "rig2": self.rig2_card,
        }
        self._default_order = (("preview", "guide"),
                               ("frame", "plan", "cam", "rig2"))
        for card in self._card_map.values():
            card.setAcceptDrops(True)
            card.installEventFilter(self)
        self._load_layout()

        root.addWidget(self._grid, 1)

        # -- 空态:KPI 条常在(布局不跳),下面整块换成一句解释 ------
        self._empty = W.EmptyState(
            _("未连接任何设备"),
            _("连上之后这里才有读数 —— 现在没有连接,所以没有数字可显示。\n"
              "这一页会回答:在拍什么 · 构图模拟 · 导星曲线 · 指向 · 相机 · "
              "月相晨昏。"),
            action=_("扫描本网段"), on_action=lambda: self.shell.select_page("scan"))
        root.addWidget(self._empty, 1)
        W.show_if(self._empty, False)

    def _build_device_strip(self) -> W.Card:
        """Ekos 风格的设备条:相机/传感器/主镜/导星/赤道仪/滤镜/电调焦/旋转器。

        每一项都是**从文件里读到的**:帧头给出相机、位深、bin、分辨率、焦距
        与像元;PHD2 给出导星相机与赤道仪;Autorun 的板解算给出旋转角。
        拿不到就显示"—",不写"未连接" —— SMB 侧根本不知道它连没连。
        """
        card = W.Card()
        # 48px 时"Main camera"这类标签的上半截被卡边切掉(真机截图);
        # 56 刚好容下 12px 点 + 10px 标签 + 12px 读数三层
        card.setFixedHeight(56)
        row = W.hbox(gap="lg")
        self._dev_cells: dict[str, QLabel] = {}
        for key, label, weight in (
                ("camera", _("主相机"), 3), ("sensor", _("传感器"), 3),
                ("optics", _("主镜"), 3), ("guide", _("导星相机"), 3),
                ("mount", _("赤道仪"), 3), ("filter", _("滤镜"), 1),
                ("focus", _("电调焦"), 1), ("rotator", _("旋转器"), 1)):
            box = W.vbox(gap="none")
            cap_row = W.hbox(gap="xs")
            dot = W.StatusDot(12)
            cap_row.addWidget(dot, 0, Qt.AlignVCenter)
            cap_row.addWidget(W.label(label, role="faint"), 1)
            box.addLayout(cap_row)
            if key == "mount":
                # 赤道仪型号允许用户手填(ASIAIR 内置导星只报 "ASIAIR"),
                # 所以这一格是**可点击的**:点开小对话框填 "AM3" 这类型号
                val = W.button("—", kind="ghost", on_click=self._edit_mount)
            else:
                val = W.label("—", role="mono")
            val.setToolTip("")
            box.addWidget(val)
            self._dev_cells[key] = (val, dot)
            row.addLayout(box, weight)
        card.add_layout(row)
        return card

    def _edit_mount(self) -> None:
        """赤道仪型号:ASIAIR 内置导星时 PHD2 只报 "ASIAIR" 这个通用名,
        用户在这里填真型号(如 AM3),设备条与夜报都优先显示它。"""
        dlg = W.Dialog(self, _("赤道仪型号"))
        lay = W.vbox(dlg, gap="card", pad="card")
        lay.addWidget(W.label(
            _("ASIAIR 内置导星只在日志里写 \"ASIAIR\";填了型号就优先显示。"),
            role="faint"))
        edit = W.line_edit(_("例如:AM3 / AM5 / HEQ5"),
                           text=str(settings.get(settings.KEY_MOUNT_NAME) or ""))
        lay.addWidget(edit)

        def _save() -> None:
            settings.set(settings.KEY_MOUNT_NAME, edit.text().strip())
            self.scope_view.set_names(edit.text().strip() or "AM3", "FF80")
            self._apply_device_strip()
            dlg.accept()

        edit.returnPressed.connect(_save)
        btns = W.hbox(gap="sm")
        btns.addStretch(1)
        btns.addWidget(W.button(_("取消"), on_click=dlg.reject))
        btns.addWidget(W.button(_("保存"), kind="primary", on_click=_save))
        lay.addLayout(btns)
        edit.setFocus()
        dlg.resize(420, 160)
        dlg.exec()

    def _apply_device_strip(self) -> None:
        cards = self._header or {}
        tail = self._tail

        def put(key: str, text) -> None:
            cell = self._dev_cells.get(key)
            if cell is None:
                return
            val, dot = cell
            has = text not in (None, "", "—")
            if has:
                self._dev_seen.add(key)
                dot.set_state("ok")
                dot.setToolTip(_("本帧/当前日志有数据"))
            elif key in self._dev_seen:
                dot.set_state("bad")
                dot.setToolTip(_("早前有数据,当前帧/日志里没有"))
            else:
                dot.set_state(None)
                dot.setToolTip(_("没有数据"))
            t = str(text) if has else "—"
            val.setText(t)
            if key == "mount":
                # 提示放 tooltip,不进正文(正文多一行会把设备条撑高)
                tip = _("点击填写赤道仪型号")
                val.setToolTip((t + "\n" + tip) if has else tip)
            else:
                val.setToolTip("" if not has else t)

        put("camera", cards.get("INSTRUME"))
        bits = []
        if cards.get("BITPIX"):
            bits.append(f"{cards['BITPIX']}-bit")
        if cards.get("XBINNING"):
            bits.append(f"Bin {cards['XBINNING']}")
        if cards.get("NAXIS1") and cards.get("NAXIS2"):
            bits.append(f"{cards['NAXIS1']}×{cards['NAXIS2']}")
        put("sensor", " · ".join(bits))
        foc = self._fnum(cards.get("FOCALLEN"))
        xpix = self._fnum(cards.get("XPIXSZ"))
        if foc:
            txt = f"{foc:.0f}mm"
            if xpix:
                binv = self._fnum(cards.get("XBINNING")) or 1.0
                txt += _(" · {:.2f}″/px").format(206.265 * xpix * binv / foc)
        else:
            txt = ""
        # 主镜格里写**望远镜的名字**(TELESCOP):焦距/像元尺度进 tooltip,
        # 用户改过赤道仪名之后这一格也认名字,不再是一串数字
        tele = str(cards.get("TELESCOP") or "").strip()
        put("optics", tele or (txt or None))
        if tele and txt:
            self._dev_cells["optics"][0].setToolTip(txt)
        put("guide", getattr(tail, "guide_camera", None))
        mount = (str(settings.get(settings.KEY_MOUNT_NAME) or "").strip()
                 or getattr(tail, "mount", None))
        pier = getattr(tail, "pier_side", None)
        # 中天侧缩写(N/E),改了名的赤道仪也不把格子挤成两行
        pier_abbr = str(pier or "").strip()[:1]
        put("mount", _("{m} · {p}").format(m=mount, p=pier_abbr)
            if mount and pier_abbr else mount)
        put("filter", cards.get("FILTER"))
        put("focus", self._fnum(cards.get("FOCUS") or cards.get("FOCPOS")))
        angle = None
        target = str(self._watch.get("target") or "")
        for b in reversed(self._plan):
            if str(b.get("target") or "") == target \
                    and b.get("solve_angle") is not None:
                angle = float(b["solve_angle"])
                break
        put("rotator", _("{:.1f}°").format(angle) if angle is not None else None)

    def _build_rig2(self) -> W.Card:
        """副机卡(双机同屏):独立连第二台 ASIAIR,实时读数 + 指向示意。

        **与主机完全并行**:独立的 client 工厂、独立的 20s 轮询,互不阻塞。
        默认隐藏(「Panels…」勾选显示)—— 只有一台设备的用户不该看到它。
        """
        card = W.Card(_("副机 · 第二台设备"),
                      _("独立连接的第二台 ASIAIR;读数与本机同一口径"))
        head = W.hbox(gap="sm")
        self.rig2_combo = W.combo()
        head.addWidget(self.rig2_combo, 1)
        self.rig2_btn = W.button(_("连接"), on_click=self._rig2_connect)
        head.addWidget(self.rig2_btn)
        card.add_layout(head)
        col = card.body
        self.rig2_target = W.MetricRow(_("目标"), "—")
        self.rig2_camera = W.MetricRow(_("主相机"), "—")
        self.rig2_temp = W.MetricRow(_("传感器温度"), "—", mono=True)
        self.rig2_pos = W.MetricRow(_("高度 / 方位"), "—", mono=True)
        self.rig2_rms = W.MetricRow(_("导星 RMS"), "—", mono=True)
        for r in (self.rig2_target, self.rig2_camera, self.rig2_temp,
                  self.rig2_pos, self.rig2_rms):
            col.addWidget(r)
        self.rig2_scope = W.ScopeView(190, 108)
        self.rig2_scope.set_names("AM3", "FF80")
        col.addWidget(self.rig2_scope)
        col.addStretch(1)
        return card

    def _rig2_connect(self) -> None:
        """连/断副机:与主机 connect_device 同一条 make_backend 路径,互不共享。"""
        from astro_smb_qt.shell import _backend_spec
        if self._rig2.get("factory") is not None:
            # 已连着 → 这次点击是**断开**:停轮询、清状态、按钮复位
            self._rig2.update({"host": "", "factory": None, "busy": False})
            self.rig2_btn.setText(_("连接"))
            for r in (self.rig2_target, self.rig2_camera, self.rig2_temp,
                      self.rig2_pos, self.rig2_rms):
                r.set_value("—")
            self.rig2_scope.set_pointing(None, None)
            self.shell.notice(_("副机已断开"))
            return
        idx = self.rig2_combo.currentIndex()
        hosts = getattr(self.shell, "_device_hosts", []) or []
        if not (0 <= idx < len(hosts)):
            self.shell.notice(_("先在设备下拉里选一台副机"))
            return
        host, kind = hosts[idx]
        if host == self.shell.conn.get("host"):
            self.shell.notice(_("副机不能和主机是同一台"))
            return
        kind, path = _backend_spec(host, kind)

        def factory():
            from astro_smb.backend import make_backend
            be = make_backend(kind=kind, host=host, path=path)
            be.connect()
            return be

        self._rig2["host"] = host
        self._rig2["factory"] = factory
        self.rig2_btn.setText(_("断开"))
        self.rig2_btn.setToolTip(_("点击断开副机"))
        self.shell.notice(_("副机已选 {0},开始同屏读数").format(host), tone="ok")
        self._rig2_poll()

    def _rig2_poll(self) -> None:
        factory = self._rig2.get("factory")
        if (self._rig2.get("busy") or factory is None
                or self.rig2_card.isHidden()):
            return
        self._rig2["busy"] = True
        cancel = self._cancel

        def work():
            def probe(c):
                out: dict = {"header": {}, "rms": None}
                shares = [s.name for s in c.list_shares()]
                log_share = None
                from astro_smb_app.logstore import detect_log_share
                try:
                    log_share = detect_log_share(c, shares)
                except Exception:            # noqa: BLE001
                    log_share = None
                share = shares[0] if shares else ""
                # -- 最新一帧的帧头(与主机同一套候选目录)--------------
                cands: list[str] = []
                try:
                    for e in c.listdir(share, "Autorun"):
                        if e.is_dir:
                            cands.append(f"Autorun\\{e.name}")
                except Exception:            # noqa: BLE001
                    pass
                for sub in cands:
                    try:
                        entries = [e for e in c.listdir(share, sub)
                                   if not e.is_dir and e.size > 0]
                    except Exception:        # noqa: BLE001
                        continue
                    if not entries:
                        continue
                    latest = max(entries, key=lambda e: e.mtime)
                    raw = c.read_bytes(share, f"{sub}\\{latest.name}",
                                       0, min(latest.size, 2880 * 3))
                    from astro_smb.fitshdr import parse_fits_header
                    out["header"] = dict(
                        parse_fits_header(raw).cards or {})
                    break
                # -- PHD2 尾读(窗口收窄到 64KB,别跟主机抢带宽)--------
                if log_share:
                    try:
                        logs = [e for e in c.listdir(log_share, "log")
                                if e.name.startswith("PHD2_GuideLog_")
                                and "_CHN" not in e.name and not e.is_dir]
                    except Exception:        # noqa: BLE001
                        logs = []
                    if logs:
                        e = max(logs, key=lambda x: x.mtime)
                        path = f"log\\{e.name}"
                        from astro_smb_app.livemon import (parse_guide_tail,
                                                           read_head,
                                                           read_tail)
                        tail = parse_guide_tail(
                            read_tail(c, log_share, path, e.size,
                                      limit=64 * 1024),
                            read_head(c, log_share, path, e.size))
                        rms = tail.rms()
                        out["rms"] = rms[2] if rms else None
                        out["target"] = ""
                return out
            return with_client(self._rig2["factory"], probe)

        self.shell.bg.run(work, on_done=self._rig2_apply,
                          on_error=self._rig2_fail)

    def _rig2_apply(self, data: dict) -> None:
        self._rig2["busy"] = False
        cards = (data or {}).get("header") or {}
        self.rig2_target.set_value(str(cards.get("OBJECT") or "—"))
        self.rig2_camera.set_value(str(cards.get("INSTRUME") or "—"))
        temp = self._fnum(cards.get("CCD-TEMP"))
        self.rig2_temp.set_value(_("{:.1f} °C").format(temp)
                                 if temp is not None else "—")
        ra = self._fnum(cards.get("RA"))
        dec = self._fnum(cards.get("DEC"))
        if ra is not None and dec is not None:
            lat = float(load_site().get("lat", 30.0))
            alt, az = astro.altaz(ra, dec, lat, self._lon_deg(), time.time())
            self.rig2_pos.set_value(
                _("{a:.1f}° / {z:.1f}°").format(a=alt, z=az))
            self.rig2_scope.set_pointing(alt, az)
        else:
            self.rig2_pos.set_value("—")
            self.rig2_scope.set_pointing(None, None)
        rms = (data or {}).get("rms")
        self.rig2_rms.set_value(_("{v:.2f}″").format(v=rms)
                                if rms is not None else "—")

    def _rig2_fail(self, exc: BaseException) -> None:
        self._rig2["busy"] = False
        self.rig2_rms.set_value("—")
        self.shell.notice(_("副机读取失败: {0}").format(exc))

    def _build_preview(self) -> W.Card:
        card = W.Card(_("实时预览"),
                      _("最新一帧 · 去马赛克 + STF 自动拉伸 · 星点/HFR 标注常开"))
        body = W.hbox(gap="sm")
        self.preview_view = W.PreviewCanvas()
        body.addWidget(self.preview_view, 1)
        # 右侧统计栏:一屏能放下就行 —— 大数 + 直方图 + 四个小读数 + 三个动作
        side = QWidget()
        side.setFixedWidth(150)
        col = W.vbox(side, gap="xs")
        col.addWidget(W.label(_("背景 ADU"), role="faint"))
        self.stat_bg = W.label("—", role="metric", tone="accent")
        col.addWidget(self.stat_bg)
        self.stat_hist = W.MultiHistogram([], 170, 40)
        col.addWidget(self.stat_hist)
        self._stat_vals: dict = {}
        for row_def in ((("noise", _("噪声 σ")), ("sat", _("饱和"))),
                        (("stars", _("星点")), ("fwhm", _("FWHM")))):
            row = W.hbox(gap="sm")
            for key, cap in row_def:
                box = W.vbox(gap="none")
                box.addWidget(W.label(cap, role="faint"))
                val = W.label("—", role="title")
                box.addWidget(val)
                self._stat_vals[key] = val
                row.addWidget(W.wrap(box), 1)
            col.addLayout(row)
        self.stat_corner = W.label("", role="faint")
        self.stat_corner.setToolTip("")
        col.addWidget(self.stat_corner)
        ov_row = W.hbox(gap="xs")
        self.ov_box = W.check(_("实时叠加"), on_change=self._toggle_overlay)
        ov_row.addWidget(self.ov_box, 0)
        ov_row.addWidget(W.button(_("显示…"), on_click=self._display_dialog), 0)
        col.addLayout(ov_row)
        btns = W.hbox(gap="xs")
        btns.addWidget(W.button(_("质量"), on_click=self._show_quality), 1)
        btns.addWidget(W.button(_("影像"),
                                on_click=lambda: self.shell.select_page("fits")), 1)
        col.addLayout(btns)
        col.addStretch(1)
        body.addWidget(side, 0)
        card.add_layout(body, 1)
        return card

    def _build_frame_point(self) -> W.Card:
        card = W.Card(_("指向与构图"),
                      _("目标坐标/时角 + 视场与马赛克;底图为最新一帧,"
                        "没有帧图时叠加 Tycho-2 星点"))
        self.plan_view = W.FramingPlan(height=120)
        self.plan_view.setFixedHeight(120)
        card.add(self.plan_view, 0)
        row = W.hbox(gap="sm")
        self.cam_combo = W.combo(
            [_("{0} ({1}×{2} · {3}µm)").format(n, w, h, px)
             for n, w, h, px in self._cam_specs],
            on_change=self._refresh_framing)
        self.focal_combo = W.combo(
            [f"{f:g}mm" for f in self._focal_list],
            on_change=self._refresh_framing)
        self.mosaic_combo = W.combo(
            [_("{0}×{1}").format(c, r) for c, r in FRAME_MOSAICS],
            on_change=self._refresh_framing)
        row.addWidget(self.cam_combo, 2)
        row.addWidget(self.focal_combo, 1)
        row.addWidget(self.mosaic_combo, 1)
        self.catalog_btn = W.button(_("星表"), on_click=self._download_catalog)
        self.catalog_btn.setToolTip(
            _("下载 Tycho-2 星表(约 36 MB),没有帧图时用真实星点画构图"))
        row.addWidget(self.catalog_btn, 0)
        card.add_layout(row)
        # 指向读数用一张两列表格(用户:文字太乱,改成有序排列)
        self.point_tbl = W.compact_table(
            W.DataTable(["*", "*", "*", "*"], header=["", "", "", ""]))
        # 最小 66(≈3 行)+ 拉伸:卡片矮时表内滚,不把最后一行裁在卡片边上
        self.point_tbl.setMinimumHeight(66)
        # 与「拍摄会话」同一条规则:余量给表格,别在卡片底部留白
        card.add(self.point_tbl, 1)
        return card

    def _build_plan(self) -> W.Card:
        card = W.Card(_("拍摄会话"),
                      _("进度、预计结束与中天翻转;目标列表来自最近已完结的日志"))
        # 目标名 + 状态胶囊 + 目标编辑**压成一行**:之前标题、编辑框各占一行,
        # 十几万像素高度全花在重复的"Fire"上,表格反被挤出卡片。
        self.plan_chip = W.StatusChip()
        self.plan_target = W.label("—", role="subtitle")
        head = W.hbox(gap="sm")
        head.addWidget(self.plan_target, 0)
        head.addWidget(self.plan_chip, 0)
        head.addStretch(1)
        card.add_layout(head)
        srow = W.hbox(gap="sm")
        self.session_edit = W.line_edit(
            _("会话目标(如 M31)"),
            text=str(settings.get(settings.KEY_SESSION_TARGET) or ""),
            on_return=self._set_session_target)
        srow.addWidget(self.session_edit, 1)
        srow.addWidget(W.button(_("设定"), on_click=self._set_session_target))
        card.add_layout(srow)
        # 进度条上直接画:已拍比例、预计结束、中天翻转刻度
        self.session_bar = W.SessionBar(height=28)
        card.add(self.session_bar)
        # 多目标任务:一个目标一行,行内按亮场/暗场/平场/偏置拆计数
        self.task_list = W.TaskList(height=48)
        card.add(self.task_list)
        self.session_tbl = W.compact_table(
            W.DataTable(["*", "*"], header=[_("会话"), _("数值")]))
        card.add(self.session_tbl, 1)
        return card

    def _build_guide(self) -> W.Card:
        card = W.Card(_("导星 · 实时"),
                      _("PHD2 尾读 · 原始/修正同轴 · 横纵坐标带刻度 · 人工星点"))
        self.guide_chip = card.chip
        self.guide_graphs = W.GuideGraphs(height=150)
        self.star_profile = W.StarProfile(height=150)
        # RMS 靶标:恢复自早期版本(用户指认"被删掉的图")—— 同心刻度环 +
        # 达标虚线圆 + 当前位移点与轨迹尾巴,和左边大读数互为补充
        self.guide_target = W.GuideTarget(64)
        self.guide_target.setToolTip(
            _("导星 RMS 靶标:虚线圆 = 达标线,橙点 = 最近一帧位移"))
        # 当前导星精度:整卡第一眼要看到的大读数(用户验收要求)
        head = W.hbox(gap="sm")
        head.addWidget(self.guide_target, 0)
        col = W.vbox(gap="none")
        self.guide_rms = W.label("—", role="metric")
        col.addWidget(self.guide_rms)
        self.guide_rms_sub = W.label(_("等待导星日志"), role="faint", wrap=True)
        col.addWidget(self.guide_rms_sub)
        col.addStretch(1)
        head.addLayout(col, 1)
        for text, fn in (("−", self.guide_graphs.zoom_out),
                         ("+", self.guide_graphs.zoom_in),
                         ("1:1", self.guide_graphs.reset_view)):
            btn = W.button(text, on_click=fn)
            btn.setToolTip(_("滚轮缩放 · 拖动平移 · 双击复位"))
            head.addWidget(btn)
        card.add_layout(head)
        row = W.hbox(gap="sm")
        row.addWidget(self.guide_graphs, 3)
        row.addWidget(self.star_profile, 2)
        card.add_layout(row, 1)
        # 段统计表:每段 RMS/帧数/丢星一行 —— 双击进导星分析页
        self.guide_tbl = W.DataTable(["*", "*", "*", "*"],
                                     header=[_("段开始"), _("RMS″"),
                                             _("帧"), _("丢星")])
        self.guide_tbl.setFixedHeight(58)
        self.guide_tbl.doubleClicked.connect(
            lambda _i: self.shell.select_page("guiding"))
        card.add(self.guide_tbl)
        return card

    def _build_cam(self) -> W.Card:
        """月相太阳 + 相机参数 + 三件设备动作图。

        版式(自上而下):① 月盘 + 高度曲线 | 温度大字 + 温度曲线;
        ② 晨昏读数 **2×2 对齐格**(比四行竖排省一半高度);
        ③ EFW / CAA / EAF 三件动作图一排;④ 对焦曲线 + 设定入口。
        """
        card = W.Card(_("月相 · 太阳 · 相机 · 滤镜"),
                      _("温度是相机传感器温度(CCD-TEMP),不是环境温度;"
                        "月相/太阳为几何近似"))
        top = W.hbox(gap="sm")
        # 月亮与太阳合并成一张图(用户验收:不要再各占一块)
        self.moon_sun = W.MoonSun(190, 106)
        top.addWidget(self.moon_sun, 0)
        col = W.vbox(gap="none")
        row0 = W.hbox(gap="sm")
        self.cam_temp = W.label("—", role="metric")
        row0.addWidget(self.cam_temp, 0)
        # 增益/合并就不在大字旁边再写一遍了(设备条里已有),这里只留温度
        row0.addStretch(1)
        col.addLayout(row0)
        self.temp_curve = W.TempTrend(height=38)
        self.temp_curve.setToolTip(_("相机传感器温度随帧数变化(CCD-TEMP)"))
        col.addWidget(self.temp_curve)
        # 晨昏读数 2×2 放进右栏(与月盘并排)—— 放在月盘下方会把卡片
        # 撑过一格高度,布局压缩时两块互相压字(实测算过:内容 375 > 卡 316)
        self.env_rows: dict[str, W.MetricRow] = {}
        # 标签用最短写法:2×2 格子每格只有 ~180px,长标签会把值挤折行
        env_pairs = (("rise", _("月升/月落")), ("transit", _("中天")),
                     ("twilight", _("昏影/晨光")),
                     ("sun", _("日出/日落")))
        for pair in (env_pairs[:2], env_pairs[2:]):
            row = W.hbox(gap="card")
            for key, cap in pair:
                r = W.MetricRow(cap, "—", mono=True)
                # 标签短一点(默认 84 留给详情页),给值让出宽度不折行
                r._k.setMinimumWidth(58)
                r.setToolTip(cap)
                self.env_rows[key] = r
                row.addWidget(r, 1)
            col.addLayout(row)
        col.addStretch(1)
        top.addLayout(col, 1)
        card.add_layout(top)

        # -- 三件设备的动作图:滤镜轮(换片会转)/ CAA(相机角)/ EAF -----
        bottom = W.hbox(gap="sm")
        self.wheel_view = W.FilterWheel(140, 104)
        self.wheel_view.clicked.connect(lambda *_a: self._filter_dialog())
        self.wheel_view.slot_picked.connect(self._manual_filter_picked)
        bottom.addWidget(self.wheel_view, 1)
        self.caa_view = W.CameraRotator(140, 104)
        self.caa_view.setToolTip(_("CAA 相机旋转角 · 来自板解算"))
        bottom.addWidget(self.caa_view, 1)
        self.eaf_view = W.Focuser(140, 104)
        self.eaf_view.setToolTip(_("EAF 电调焦 · 位置来自帧头/AutoFocus"))
        bottom.addWidget(self.eaf_view, 1)
        card.add_layout(bottom)
        # 对焦曲线 + 设定入口
        row = W.hbox(gap="sm")
        self.focus_view = W.FocusCurve(height=36)
        row.addWidget(self.focus_view, 1)
        row.addWidget(W.button(_("滤镜…"), on_click=self._filter_dialog))
        card.add_layout(row)
        return card

    def _filter_dialog(self) -> None:
        """滤镜轮设定:名称自由增删,格数跟着名称走(不锁 5/7)。

        用户验收:"手动滤镜不止 5 个"。预设只帮你填好常见组合,数量以
        逗号分隔的名称为准 —— 打 3 个就是 3 格,打 9 个就是 9 格。
        """
        dlg = W.Dialog(self, _("滤镜轮设定"))
        lay = W.vbox(dlg, gap="card", pad="card")
        connected = bool(str(self._header.get("FILTER") or "").strip())
        names = settings.filter_slots(connected)
        lay.addWidget(W.label(
            _("逗号分隔;名称数量就是格数,可自由增删。"), role="faint"))
        edit = W.line_edit(_("逗号分隔,如 L,R,G,B,S"), text=",".join(names))
        lay.addWidget(edit)
        presets = W.hbox(gap="sm")
        for label, preset in (
                (_("EFW 5 格"), "L,R,G,B,H"),
                (_("EFW 7 格"), "L,R,G,B,S,H,O"),
                (_("抽屉 4 格"), "L,R,G,B"),
                (_("双槽"), "L,Ha")):
            presets.addWidget(W.button(
                label, on_click=lambda _c=False, n=preset: edit.setText(n)))
        presets.addStretch(1)
        lay.addLayout(presets)
        btns = W.hbox(gap="sm")
        btns.addStretch(1)
        btns.addWidget(W.button(_("取消"), on_click=dlg.reject))
        btns.addWidget(W.button(_("保存"), kind="primary",
                                on_click=lambda: self._save_filters(
                                    dlg, edit.text())))
        lay.addLayout(btns)
        edit.returnPressed.connect(lambda: self._save_filters(
            dlg, edit.text()))
        dlg.resize(440, 190)
        dlg.exec()

    def _save_filters(self, dlg, text: str) -> None:
        # 空名丢掉;一个名字都没有就当没改 —— 不偷偷补默认值
        names = [s.strip() for s in str(text).split(",") if s.strip()][:12]
        if not names:
            dlg.reject()
            return
        settings.set_filter_slots(names)
        self._apply_filter_wheel()
        dlg.accept()

    def _apply_filter_wheel(self) -> None:
        cur = str(self._header.get("FILTER") or "").strip() or None
        names = settings.filter_slots(bool(cur))
        self.wheel_view.set_wheel(names, cur, bool(cur))

    def _manual_filter_picked(self, name: str) -> None:
        """手动抽屉点了某个槽位:界面切换 + 通知一句(没有真设备可写)。"""
        self.shell.notice(_("手动滤镜切到 {0}(本地指示)").format(name),
                          tone="ok")

    # ------------------------------------------------------------ 布局

    CARD_TITLES = {"preview": N_("实时预览"), "guide": N_("导星 · 实时"),
                   "frame": N_("指向与构图"), "plan": N_("拍摄会话"),
                   "cam": N_("月相 · 太阳 · 滤镜 · 对焦"),
                   "rig2": N_("副机 · 第二台设备")}

    def _load_layout(self) -> None:
        raw = settings.get("dashboard_layout") or {}
        try:
            hidden = set(raw.get("hidden") or ())
            sizes = raw.get("sizes") or {}
            order = raw.get("order") or {}
        except AttributeError:
            hidden, sizes, order = set(), {}, {}
        for key, card in self._card_map.items():
            W.show_if(card, key not in hidden)
        # 副机卡**默认不摆**:老布局(在它存在之前保存的)里没有它的记录,
        # 按"不在 hidden 就显示"的老规矩它会顶出来,把 row_c 挤成四列。
        # 只有布局里明确出现过 rig2(用户在 Panels 里勾过)才跟着记忆走。
        if "rig2" not in (order.get("c") or []):
            W.show_if(self.rig2_card, False)
        for row_key, splitter, default in (
                ("b", self._row_b, self._default_order[0]),
                ("c", self._row_c, self._default_order[1])):
            keys = list(order.get(row_key) or default)
            keys = [k for k in keys if k in self._card_map]
            keys += [k for k in default if k not in keys]
            for k in keys:
                card = self._card_map[k]
                if card.parent() is not splitter:
                    splitter.addWidget(card)
        self._row_split.setSizes(list(sizes.get("rows")
                                      or (300, 316, 112)))
        self._row_b.setSizes(list(sizes.get("b") or (620, 560)))
        self._row_c.setSizes(list(sizes.get("c") or (400, 300, 500)))
        for sp, key in ((self._row_split, "rows"),
                        (self._row_b, "b"), (self._row_c, "c")):
            sp.splitterMoved.connect(lambda *_a, _k=key: self._save_layout())

    def _keys_in(self, splitter) -> list[str]:
        return [k for k, c in self._card_map.items() if c.parent() is splitter]

    def _save_layout(self) -> None:
        settings.set("dashboard_layout", {
            "sizes": {"rows": self._row_split.sizes(),
                      "b": self._row_b.sizes(),
                      "c": self._row_c.sizes()},
            "hidden": [k for k, c in self._card_map.items() if c.isHidden()],
            "order": {"b": self._keys_in(self._row_b),
                      "c": self._keys_in(self._row_c)},
        })

    def _layout_dialog(self) -> None:
        """布局:显示/隐藏板块 + 恢复默认;位置用鼠标拖拽、大小拖分隔条。"""
        dlg = W.Dialog(self, _("布局"))
        lay = W.vbox(dlg, gap="sm", pad="card")
        boxes = {}
        for key, card in self._card_map.items():
            cb = W.check(_(self.CARD_TITLES[key]), on=not card.isHidden())
            lay.addWidget(cb)
            boxes[key] = cb

        def apply() -> None:
            for key, cb in boxes.items():
                W.show_if(self._card_map[key], cb.isChecked())
            self._save_layout()
            dlg.accept()

        def reset() -> None:
            for key, card in self._card_map.items():
                W.show_if(card, True)
                boxes[key].setChecked(True)
            for k in self._default_order[0]:
                self._row_b.addWidget(self._card_map[k])
            for k in self._default_order[1]:
                self._row_c.addWidget(self._card_map[k])
            self._row_split.setSizes([300, 316, 112])
            self._row_b.setSizes([620, 560])
            self._row_c.setSizes([400, 300, 500])
            self._save_layout()

        btns = W.hbox(gap="sm")
        btns.addWidget(W.button(_("恢复默认"), on_click=reset))
        btns.addStretch(1)
        btns.addWidget(W.button(_("取消"), on_click=dlg.accept))
        btns.addWidget(W.button(_("保存"), kind="primary", on_click=apply))
        lay.addLayout(btns)
        lay.addWidget(W.label(_("拖动卡片可交换位置;拖分隔条改大小"), role="faint"))
        dlg.resize(360, 330)
        dlg.exec()

    def _toggle_layout_edit(self, on: bool) -> None:
        self._layout_edit = bool(on)
        for card in self._card_map.values():
            card.setCursor(Qt.OpenHandCursor if on else Qt.ArrowCursor)
        self.shell.notice(_("布局编辑:拖动卡片交换位置;完成后取消勾选「布局」")
                          if on else _("布局已保存"))

    def _key_of(self, widget) -> str | None:
        for k, c in self._card_map.items():
            if c is widget:
                return k
        return None

    def _swap_cards(self, a: str, b: str) -> None:
        if a == b or a not in self._card_map or b not in self._card_map:
            return
        wa, wb = self._card_map[a], self._card_map[b]
        pa, pb = wa.parent(), wb.parent()
        if not isinstance(pa, QSplitter) or not isinstance(pb, QSplitter):
            return
        ia, ib = pa.indexOf(wa), pb.indexOf(wb)
        if pa is pb:
            pa.insertWidget(ia, wb)
            pa.insertWidget(ib, wa)
        else:
            pa.insertWidget(ia, wb)
            pb.insertWidget(ib, wa)
        self._save_layout()

    def eventFilter(self, obj, ev):     # noqa: N802 - Qt 命名
        if not getattr(self, "_layout_edit", False) \
                or obj not in self._card_map.values():
            return super().eventFilter(obj, ev)
        if (ev.type() == QEvent.MouseButtonPress
                and (ev.buttons() & Qt.LeftButton)):
            self._drag_from = (obj, ev.position().toPoint())
        elif ev.type() == QEvent.MouseMove and self._drag_from is not None \
                and self._drag_from[0] is obj:
            if (ev.position().toPoint() - self._drag_from[1]).manhattanLength() > 14:
                key = self._key_of(obj)
                drag = QDrag(obj)
                mime = QMimeData()
                mime.setData("application/x-aap-card", str(key).encode())
                drag.setMimeData(mime)
                drag.exec(Qt.MoveAction)
                self._drag_from = None
                return True
        elif ev.type() == QEvent.DragEnter:
            if ev.mimeData().hasFormat("application/x-aap-card"):
                ev.acceptProposedAction()
                return True
        elif ev.type() == QEvent.Drop:
            src = bytes(ev.mimeData().data("application/x-aap-card")).decode()
            dst = self._key_of(obj)
            if dst:
                self._swap_cards(src, dst)
            ev.acceptProposedAction()
            return True
        return super().eventFilter(obj, ev)

    def _build_bottom_strip(self) -> W.Card:
        """底部状态带:整夜时间条 + 极轴靶标(用户:在底下用进度条看一晚)。"""
        card = W.Card()
        card.setMinimumHeight(112)
        row = W.hbox(gap="lg")
        self.night_view = W.NightTimeline(height=86)
        self.night_view.setMinimumHeight(86)
        row.addWidget(self.night_view, 1)
        # 望远镜指向示意:AM3 + FF80 线稿,逻辑坐标系缩放,完整展现
        self.scope_view = W.ScopeView(170, 100)
        self.scope_view.set_names(
            str(settings.get(settings.KEY_MOUNT_NAME) or "AM3"), "FF80")
        row.addWidget(self.scope_view, 0)
        self.polar_view = W.PolarAlign(400, 100)
        row.addWidget(self.polar_view, 0)
        card.add_layout(row)
        return card

    # ------------------------------------------------------------ 契约

    def on_show(self) -> None:
        # 副机下拉跟着 shell 的设备记录刷新(双机同屏:第二台从这里选)
        hosts = getattr(self.shell, "_device_hosts", []) or []
        cur = self._rig2.get("host")
        self.rig2_combo.blockSignals(True)
        self.rig2_combo.clear()
        for host, _kind in hosts:
            self.rig2_combo.addItem(host)
        if cur:
            idx = self.rig2_combo.findText(cur)
            if idx >= 0:
                self.rig2_combo.setCurrentIndex(idx)
        self.rig2_combo.blockSignals(False)
        self._refresh_all()

    def on_connected(self, shares: list[str]) -> None:
        # **先按设备类型摆卡片**(Seestar ↔ ASIAIR 互相切换都要走这步,
        # 否则 Seestar 会话之后连回 ASIAIR,五张卡永远停在隐藏态);
        # Seestar(原生协议)走的是另一条数据路:文件/日志那套刷新不做
        #(它没有共享目录,做了也是空转)。
        self._apply_device_mode()
        if self.shell.conn.get("kind") == "seestar":
            self._seestar_poll()
            return
        self._volume = None
        self._summary = None
        self._lon = None
        self._refresh_volume()
        self._refresh_guide()

    def _apply_device_mode(self) -> None:
        """按设备类型摆卡片:Seestar 没有导星日志/无 EFW/CAA/EAF,
        也没有文件预览 —— 只留状态卡 + 底部条,别让整排 "—" 占屏。"""
        seestar = self.shell.conn.get("kind") == "seestar"
        for key in ("preview", "guide", "plan", "frame", "cam"):
            W.show_if(self._card_map[key], not seestar)
        W.show_if(self.seestar_card, seestar)
        if seestar:
            self._device_strip_note()

    def _device_strip_note(self) -> None:
        """Seestar 模式下设备条里 CAA/EAF/滤镜轮都不存在:写明,不写"—"。"""
        for key in ("rotator", "focus"):
            cell = self._dev_cells.get(key)
            if cell is not None:
                cell[0].setText(_("无此硬件"))
                cell[1].set_state(None)

    def _build_seestar_card(self) -> W.Card:
        """Seestar 状态卡:电池/温度/存储/滤镜/目标/堆叠进度,全部来自
        ``get_device_state`` 实时回包 —— 没有的字段写 "—",不编数。"""
        card = W.Card(_("Seestar"),
                      _("实时状态来自 TCP 4700 的 get_device_state 回包"))
        self.seestar_chip = card.chip
        top = W.hbox(gap="lg")
        # 左:关键读数
        col = W.vbox(gap="none")
        self.ss_model = W.MetricRow(_("型号"), "—")
        self.ss_battery = W.MetricRow(_("电量"), "—", mono=True)
        self.ss_temp = W.MetricRow(_("温度"), "—", mono=True)
        self.ss_filter = W.MetricRow(_("滤镜"), "—")
        self.ss_target = W.MetricRow(_("目标"), "—")
        for r in (self.ss_model, self.ss_battery, self.ss_temp,
                  self.ss_filter, self.ss_target):
            col.addWidget(r)
        top.addLayout(col, 1)
        # 右:存储 + 堆叠 + 指向示意
        col2 = W.vbox(gap="none")
        self.ss_storage = W.MetricRow(_("存储"), "—", mono=True)
        self.ss_stack = W.MetricRow(_("堆叠"), "—", mono=True)
        self.ss_pos = W.MetricRow(_("高度 / 方位"), "—", mono=True)
        for r in (self.ss_storage, self.ss_stack, self.ss_pos):
            col2.addWidget(r)
        self.ss_scope = W.ScopeView(190, 100)
        self.ss_scope.set_names("Seestar", "S50")
        col2.addWidget(self.ss_scope)
        top.addLayout(col2, 1)
        card.add_layout(top)
        self.seestar_note = W.label("", role="faint")
        card.add(self.seestar_note)
        return card

    def _seestar_poll(self) -> None:
        client = getattr(self.shell, "seestar_client", None)
        if client is None or self._seestar_busy:
            return
        if self.isHidden() or self.shell.conn.get("kind") != "seestar":
            return          # 非 Seestar 模式不轮询(状态卡都不在)
        self._seestar_busy = True

        def work():
            return client.get_device_state()

        self.shell.bg.run(work, on_done=self._seestar_apply,
                          on_error=self._seestar_fail)

    def _seestar_apply(self, state) -> None:
        self._seestar_busy = False
        self.shell.seestar_state = state
        st = state
        self.ss_model.set_value(str(st.model or "—"))
        if st.battery is not None:
            txt = _("{b}%").format(b=st.battery)
            if st.charging:
                txt += _("(充电中)")
            self.ss_battery.set_value(txt,
                                      tone="ok" if st.charging else
                                      ("bad" if st.battery < 20 else None))
        else:
            self.ss_battery.set_value("—")
        self.ss_temp.set_value(_("{t:.1f} °C").format(t=st.temp_c)
                               if st.temp_c is not None else "—")
        self.ss_filter.set_value(str(st.filter_name or "—"))
        self.ss_target.set_value(str(st.target or "—"))
        if st.storage_total_mb and st.storage_free_mb is not None:
            self.ss_storage.set_value(
                _("{free:.0f} / {total:.0f} GB 可用").format(
                    free=st.storage_free_mb / 1024.0,
                    total=st.storage_total_mb / 1024.0))
        else:
            self.ss_storage.set_value("—")
        if st.stacking == "working":
            self.ss_stack.set_value(
                _("堆叠中 · {n} 帧").format(n=st.stacked_frames or 0),
                tone="ok")
        elif st.stacking:
            self.ss_stack.set_value(str(st.stacking))
        else:
            self.ss_stack.set_value("—")
        ra, dec = st.ra_deg, st.dec_deg
        if ra is not None and dec is not None:
            lat = float(load_site().get("lat", 30.0))
            alt, az = astro.altaz(ra, dec, lat, self._lon_deg(), time.time())
            self.ss_pos.set_value(
                _("{a:.1f}° / {z:.1f}°").format(a=alt, z=az))
            self.ss_scope.set_pointing(alt, az)
        else:
            self.ss_pos.set_value("—")
            self.ss_scope.set_pointing(None, None)
        self.seestar_note.setText(
            _("固件 {fw} · 更新于 {t}").format(
                fw=st.firmware or "—",
                t=datetime.now().strftime("%H:%M:%S")))

    def _seestar_fail(self, exc: BaseException) -> None:
        self._seestar_busy = False
        self.seestar_note.setText(str(exc))

    # ------------------------------------------------------------ 数据接入

    def _on_watch(self, state: dict) -> None:
        self._watch = dict(state or {})
        self._maybe_fetch_frame()
        self._apply_live()

    def _on_heartbeat(self, info: dict) -> None:
        rtt = info.get("rtt")
        self._rtt.append(float(rtt) if isinstance(rtt, (int, float)) else None)
        self._apply_link()

    def _refresh_all(self) -> None:
        self._refresh_volume()
        self._refresh_guide()
        self._refresh_queue()
        self._refresh_live()
        self._maybe_fetch_frame()
        self._apply_link()
        self._apply_live()

    # -- 实时轮询:PHD2 尾读 + 帧目录计数(10s)--------------------

    def _refresh_live(self) -> None:
        factory = self.shell.client_factory
        if self._tail_busy or factory is None or not self._connected():
            return
        self._tail_busy = True
        share = (self.shell.shares or [""])[0]
        if not share:
            self._tail_busy = False
            return

        def work():
            def probe(c):
                out: dict = {"tail": None, "frame_dir": "", "count": None}
                # 1) PHD2 日志尾读(导星曲线/RMS/时角/翻边)
                try:
                    logs = [e for e in c.listdir(share, "log")
                            if e.name.startswith("PHD2_GuideLog_")
                            and "_CHN" not in e.name and not e.is_dir]
                except Exception:            # noqa: BLE001 - 没日志不碍事
                    logs = []
                if logs:
                    e = max(logs, key=lambda x: x.mtime)
                    path = f"log\\{e.name}"
                    tail = parse_guide_tail(
                        read_tail(c, share, path, e.size),
                        read_head(c, share, path, e.size))
                    out["tail"] = tail
                # 2) 最活跃帧目录(与 watcher 同一套候选),数一数帧
                cands: list[tuple[str, float]] = []
                try:
                    for e in c.listdir(share, "Plan\\Light"):
                        if e.is_dir:
                            cands.append((f"Plan\\Light\\{e.name}", e.mtime))
                except Exception:        # noqa: BLE001
                    pass
                try:
                    for e in c.listdir(share, "Autorun"):
                        if e.is_dir:
                            cands.append((f"Autorun\\{e.name}", e.mtime))
                except Exception:        # noqa: BLE001
                    pass
                if cands:
                    cands.sort(key=lambda p: p[1], reverse=True)
                    d, _mt = cands[0]
                    out["frame_dir"] = d
                    try:
                        out["count"] = sum(1 for x in c.listdir(share, d)
                                           if not x.is_dir)
                    except Exception:    # noqa: BLE001
                        pass
                return out
            return with_client(factory, probe)

        self.shell.bg.run(work, on_done=self._apply_live_data,
                          on_error=self._live_failed)

    def _apply_live_data(self, data: dict) -> None:
        self._tail_busy = False
        self._tail = data.get("tail")
        self._frame_dir = data.get("frame_dir") or ""
        self._frame_count = data.get("count")
        self._apply_guide_curve()
        self._apply_point()
        self._apply_live()
        # 首次拿到帧目录后,若预览还没有着落,立刻去取最新一帧
        if self._frame_dir and not self._preview_img and not self._frame_busy:
            self._maybe_fetch_frame()

    def _live_failed(self, exc: BaseException) -> None:
        self._tail_busy = False
        log.debug(_("实时尾读失败: %s"), exc)

    # -- 导星实时曲线 ------------------------------------------------

    def _apply_guide_curve(self) -> None:
        tail = self._tail
        if tail is None or not tail.frames:
            self.guide_graphs.set_data(ra=[], dec=[], pulses=[], snr=[],
                                       mass=[], lost=[])
            self.star_profile.set_data(snr=0, mass=0, hfd=0)
            self.guide_target.set_frames([], rms=None)
            self.guide_rms.setText("—")
            self.guide_rms_sub.setText(_("等待导星日志"))
            self.guide_chip.set(_("无导星日志"))
            return
        scale = tail.pixel_scale
        k = scale or 1.0
        ra = [None if f.lost else f.ra * k for f in tail.frames]
        dec = [None if f.lost else f.dec * k for f in tail.frames]
        # 修正后位移(GuideDistance):与原始同轴叠画,看"拉回来没有"
        has_corr = any((not f.lost) and (f.ra_g or f.dec_g)
                       for f in tail.frames)
        corr_ra = [None if f.lost else f.ra_g * k for f in tail.frames]
        corr_dec = [None if f.lost else f.dec_g * k for f in tail.frames]
        rms = tail.rms()
        unit = "″" if scale else "px"
        rms_txt = ""
        if rms is not None:
            rms_txt = _("{tot:.2f}{unit} RMS").format(tot=rms[2], unit=unit)
            self.k_guide.set_value(f"{rms[2]:.2f}″")
            ps_now = self._pixel_scale()
            if ps_now:
                self.k_guide.set_tone(
                    "ok" if rms[2] <= ps_now else
                    "warn" if rms[2] <= 2.0 * ps_now else "bad")
            self._maybe_notify_guide(rms[2])
            if scale:
                self.guide_rms.setText(f"{rms[2]:.2f}″")
                ps = self._pixel_scale()
                if ps:
                    ratio = rms[2] / ps
                    verdict = (_("低于像元采样") if ratio <= 1.0
                               else _("高于像元采样"))
                    self.guide_rms_sub.setText(
                        _("{tot:.2f}″ / 像元 {ps:.2f}″/px = {r:.2f} 像元 · "
                          "{v} · {n} 帧").format(
                            tot=rms[2], ps=ps, r=ratio, v=verdict,
                            n=len(tail.frames)))
                else:
                    self.guide_rms_sub.setText(
                        _("RA {ra:.2f}″ · DEC {dec:.2f}″ · {n} 帧"
                          "(像元尺度未知)").format(
                            ra=rms[0], dec=rms[1], n=len(tail.frames)))
            else:
                self.guide_rms.setText(f"{rms[2]:.2f}")
                self.guide_rms_sub.setText(
                    _("像素单位(日志无像素尺度) · RA {ra:.2f} · DEC {dec:.2f} "
                      "· {n} 帧").format(ra=rms[0], dec=rms[1],
                                        n=len(tail.frames)))
        pulses = [(f.ra_ms, f.dec_ms) for f in tail.frames]
        snr = [f.snr for f in tail.frames if not f.lost]
        mass = [f.mass for f in tail.frames if not f.lost]
        lost = [i for i, f in enumerate(tail.frames) if f.lost]
        self.guide_graphs.set_data(
            ra=ra, dec=dec, pulses=pulses, snr=snr, mass=mass, lost=lost,
            rms_txt=rms_txt, unit=unit,
            corr_ra=corr_ra if has_corr else None,
            corr_dec=corr_dec if has_corr else None,
            times=[f.t_s for f in tail.frames])
        # -- RMS 靶标:修正后位移的散点(角秒有尺度时才画,像素尺度没意义)--
        if scale:
            self.guide_target.set_limit(GUIDE_LIMIT_AS)
            self.guide_target.set_frames(
                [(f.ra_g * k, f.dec_g * k) for f in tail.frames if not f.lost],
                rms=(rms[2] if rms is not None else None), unit_txt="″")
        else:
            self.guide_target.set_frames([], rms=None)
        # -- 人工星点:最后一帧的有效读数 ----------------------------
        last = None
        for f in reversed(tail.frames):
            if not f.lost:
                last = f
                break
        if last is not None:
            self.star_profile.set_data(
                snr=last.snr, mass=last.mass,
                hfd=last.hfd or tail.hfd,
                lost=len(lost), frames=len(tail.frames))
        self._apply_polar(tail)
        if tail.ended:
            self.guide_chip.set(_("已结束"))
        else:
            self.guide_chip.set(_("进行中"), "ok")

    def _maybe_notify_guide(self, rms_total: float) -> None:
        """导星 RMS 越过达标线:一次冷却窗只提醒一回。"""
        if rms_total <= GUIDE_LIMIT_AS:
            return
        if notify.notify(
                _("导星 RMS 超限"),
                _("当前总 RMS {:.2f}″,高于 {:.2f}″ 的达标线").format(
                    rms_total, GUIDE_LIMIT_AS),
                key="guide_rms"):
            self._push_event(_("导星 RMS {:.2f}″ 超限").format(rms_total),
                             "warn")

    # -- 指向 / 跟踪 / 中天 ------------------------------------------

    def _ra_deg(self) -> float | None:
        """指向 RA(度):优先最新帧 FITS 头,退化到最近日志目标的坐标。"""
        v = self._header.get("RA")
        try:
            if v is not None and float(v) > 0:
                return float(v)
        except (TypeError, ValueError):
            pass
        for b in reversed(self._plan):
            d = astro.ra_str_to_deg(b.get("ra"))
            if d is not None:
                return d
        return None

    def _point_text(self) -> str:
        """目标坐标一行(RA/DEC)。两轴都拿不到就返回空串 —— 不画空的标注块。"""
        ra = self._ra_deg()
        dec = self._fnum(self._header.get("DEC"))
        bits = []
        if ra is not None:
            bits.append("RA " + astro.format_ra(ra))
        if dec is not None:
            bits.append("DEC " + astro.format_dec(dec))
        return " · ".join(bits)

    def _fov_text(self, w_px: int = 0, h_px: int = 0) -> str:
        """视场/像元尺度。优先用帧头(FOCALLEN/XPIXSZ/NAXIS)算,拿不到退配置。"""
        hdr = self._header
        foc = self._fnum(hdr.get("FOCALLEN"))
        xpix = self._fnum(hdr.get("XPIXSZ"))
        binv = self._fnum(hdr.get("XBINNING")) or 1.0
        if foc and xpix:
            scale = 206.265 * xpix * binv / foc
            if w_px and h_px:
                return _("FOV {:.2f}°×{:.2f}° · {:.2f}″/px(帧头)").format(
                    scale * w_px / 3600.0, scale * h_px / 3600.0, scale)
            return _("{:.2f}″/px(帧头)").format(scale)
        cam = self._cam_specs[self.cam_combo.currentIndex()]
        focal = self._focal_list[self.focal_combo.currentIndex()]
        binv = self._fnum(hdr.get("XBINNING")) or 1.0
        return _("{:.2f}″/px(按配置)").format(206.265 * cam[3] * binv / focal)

    def _pixel_scale(self) -> float | None:
        """主镜像元尺度(″/px):帧头 FOCALLEN + XPIXSZ + BINNING;拿不到 None。"""
        foc = self._fnum(self._header.get("FOCALLEN"))
        xpix = self._fnum(self._header.get("XPIXSZ"))
        if not foc or not xpix:
            return None
        binv = self._fnum(self._header.get("XBINNING")) or 1.0
        return 206.265 * xpix * binv / foc

    def _lon_deg(self) -> float | None:
        if self._lon is not None:
            return self._lon
        return float(load_site().get("lon", 120.0))

    def _apply_point(self) -> None:
        tail = self._tail
        ra = self._ra_deg()
        dec = self._fnum(self._header.get("DEC"))
        lon = self._lon_deg()
        lat = float(load_site().get("lat", 30.0))

        def row(k1, v1, t1, k2, v2, t2) -> dict:
            return {"key": str(len(rows)), "cells": [
                W.cell(str(k1)), W.cell(str(v1), tone=t1),
                W.cell(str(k2)), W.cell(str(v2), tone=t2)]}

        rows: list[dict] = []
        ra_txt = astro.format_ra(ra) if ra is not None else "—"
        dec_txt = astro.format_dec(dec) if dec is not None else "—"
        past = False
        ha_txt = mer_txt = "—"
        if ra is not None:
            ha_deg = (astro.lst_deg(time.time(), lon) - ra) % 360.0
            ha_h = ha_deg / 15.0
            east = ha_h > 12.0
            past = not east
            hh = ha_h - 24.0 if east else ha_h
            to_meridian_s = ((360.0 - ha_deg) % 360.0) / 15.0 * 3600.0
            self._to_meridian_s = to_meridian_s
            ha_txt = _("{sign}{h:02d}:{m:02d}:{s:02d}").format(
                sign="+" if hh >= 0 else "-", h=abs(int(hh)),
                m=int(abs(hh) * 60) % 60, s=int(abs(hh) * 3600) % 60)
            mer_txt = _hms(to_meridian_s)
        rows.append(row(_("赤经 α"), ra_txt, "ra", _("赤纬 δ"), dec_txt, "dec"))
        rows.append(row(_("时角 ∠"), ha_txt, None, _("距中天 ◷"), mer_txt,
                        "warn" if past else None))
        alt = az = None
        if ra is not None and dec is not None:
            alt, az = astro.altaz(ra, dec, lat, lon, time.time())
        rows.append(row(_("高度 ↥"), _("{:.1f}°").format(alt) if alt is not None else "—",
                        "warn" if (alt is not None and alt <= 15) else "ok",
                        _("方位 ↻"), _("{:.1f}°").format(az) if az is not None else "—",
                        None))
        if alt is not None and alt > 5:
            air = _("{:.2f}").format(
                1.0 / max(0.05, math.sin(math.radians(alt))))
        else:
            air = "—"
        bits = []
        tone = None
        if self._watch.get("running"):
            bits.append(_("拍摄中"))
        if tail is not None and not tail.ended and tail.frames:
            bits.append(_("导星中"))
            tone = "ok"
        # 空闲状态**不在这一行重复**:顶栏已经写着 Idle,这里只报"在做什么"
        # (同一条信息一屏说三遍,用户验收:删重复读数)
        rows.append(row(_("气量 ◍"), air, "dim", _("跟踪"),
                        " · ".join(bits) if bits else "—", tone))
        self.point_tbl.set_rows(rows)
        # 指向示意:同一套 alt/az 喂给镜筒线稿(不带坐标时保持原位)
        self.scope_view.set_pointing(alt, az)

    # -- 环境:月相 + 天文晨昏(恒星时估算,分钟级精度足够)-----------

    def _apply_env(self) -> None:
        now = time.time()
        now_dt = datetime.now()
        lat = float(load_site().get("lat", 30.0))
        lon = self._lon_deg()
        today = now_dt.date()
        illum, age = astro.moon_phase(now)
        waxing = age <= 14.77

        # -- 月升/月落/中天(中天给倒计时)--------------------------
        if self._moon_day != today:
            self._moon_events = {}
            fn = getattr(astro, "moon_events", None)
            if fn is not None:
                try:
                    self._moon_events = fn(lat, lon, now_dt) or {}
                except Exception:        # noqa: BLE001 - 算不了就不显示
                    self._moon_events = {}
            self._moon_day = today
        me = self._moon_events

        def _hm(dt):
            return dt.strftime("%H:%M") if dt else "—"

        transit = me.get("transit")
        cd_txt = "—"
        if transit:
            delta = (transit - now_dt).total_seconds()
            if delta < 0:
                delta += 86400
            # 只给**时刻**:标签已经写着"中天",值里再写"距中天/meridian in"
            # 会在窄列里折成两行(2×2 读数格实测)
            cd_txt = _hms(delta)
        # -- 天文晨昏(缓存到当天)---------------------------------
        if self._twilight is None or self._twilight[0].date() != today:
            try:
                self._twilight = astro.astro_twilight(lat, lon, now_dt)
            except Exception:            # noqa: BLE001 - 算不了就显示——
                self._twilight = (None, None)
        dusk, dawn = self._twilight

        # -- 太阳轨迹 + 日出日落(有实现才画)---------------------
        if self._daylight_day != today:
            self._daylight = {}
            dfn = getattr(astro, "daylight_events", None)
            if dfn is not None:
                try:
                    self._daylight = dfn(lat, lon, now_dt) or {}
                except Exception:        # noqa: BLE001
                    self._daylight = {}
            # 太阳轨迹本身(用户验收:太阳曲线没显示 —— 之前只取了
            # 日出日落事件,轨迹采样循环从未落盘)
            sp = getattr(astro, "sun_path", None)
            self._sunpath = []
            if sp is not None:
                try:
                    self._sunpath = sp(lat, lon, now_dt)
                except Exception:        # noqa: BLE001
                    self._sunpath = []
            self._daylight_day = today
        day = self._daylight

        def _sec(dt: datetime) -> float:
            return dt.hour * 3600 + dt.minute * 60 + dt.second

        # -- 目标高度曲线(从昏影终到晨光始)-----------------------
        target = (str(self._watch.get("target") or "")
                  or str(settings.get(settings.KEY_SESSION_TARGET) or ""))
        ra = self._ra_deg()
        dec = self._fnum(self._header.get("DEC"))
        if dec is None:
            # 帧头没有 DEC(还没拍到帧)时,退回 Autorun 日志里同名目标
            # 的坐标(用户验收:目标曲线要能提前看到)
            for b in reversed(self._plan):
                if str(b.get("target") or "") == target:
                    dec = astro.dec_str_to_deg(b.get("dec"))
                    if ra is None:
                        ra = astro.ra_str_to_deg(b.get("ra"))
                    if dec is not None:
                        break
        key = (target, ra, dec, today.isoformat())
        if self._tpath_key != key:
            self._tpath = []
            if ra is not None and dec is not None:
                start_dt = dusk or datetime.combine(
                    today, datetime.min.time()).replace(hour=18)
                end_dt = dawn if (dawn and dawn > start_dt)                     else start_dt + timedelta(hours=12)
                step = max(600, int((end_dt - start_dt).total_seconds() / 48))
                tt = start_dt
                while tt <= end_dt:
                    alt, _az = astro.altaz(ra, dec, lat, lon, tt.timestamp())
                    self._tpath.append((_sec(tt), alt))
                    tt += timedelta(seconds=step)
            self._tpath_key = key

        # -- 晨昏读数:四行对齐键值;月龄在月盘 tooltip 里 -------------
        self.moon_sun.setToolTip(
            _("月龄 {age:.1f} 天 · 月面 {p:.0f}%").format(
                age=age, p=illum * 100.0))
        self.env_rows["rise"].set_value(
            "{}–{}".format(_hm(me.get("rise")), _hm(me.get("set"))))
        self.env_rows["transit"].set_value(cd_txt)
        self.env_rows["twilight"].set_value(
            "{}–{}".format(_hm(dusk), _hm(dawn)))
        self.env_rows["sun"].set_value(
            "{}–{}".format(_hm(day.get("sunrise")), _hm(day.get("sunset"))))

        marks = {}
        for mkey, dt in (("dawn", dawn), ("dusk", dusk),
                         ("sunrise", day.get("sunrise")),
                         ("sunset", day.get("sunset"))):
            if dt:
                marks[mkey] = _sec(dt)
        self.moon_sun.set_data(
            illum=illum, waxing=waxing,
            path=[(_sec(dt), alt) for dt, alt, _az in self._sunpath],
            target_path=self._tpath,
            now=_sec(now_dt), marks=marks)

    # -- 构图模拟 ----------------------------------------------------

    def _refresh_framing(self, target: str | None = None) -> None:
        """把"相机 × 焦距 × 马赛克"的选择画进构图卡。全部是配置,非读数;
        旋转角取最近会话板解算的 Angle(真数据),没有就 0。"""
        if not target:
            target = str(settings.get(settings.KEY_SESSION_TARGET) or "")
        cam = self._cam_specs[self.cam_combo.currentIndex()]
        focal = self._focal_list[self.focal_combo.currentIndex()]
        cols, rows = FRAME_MOSAICS[self.mosaic_combo.currentIndex()]
        w_mm = cam[1] * cam[3] / 1000.0
        h_mm = cam[2] * cam[3] / 1000.0
        fov_w = math.degrees(2 * math.atan(w_mm / 2 / focal))
        fov_h = math.degrees(2 * math.atan(h_mm / 2 / focal))
        angle = 0.0
        for b in reversed(self._plan):
            if str(b.get("target") or "") == target \
                    and b.get("solve_angle") is not None:
                angle = float(b["solve_angle"])
                break
        span_w = fov_w + fov_w * (1 - FRAME_OVERLAP) * (cols - 1)
        span_h = fov_h + fov_h * (1 - FRAME_OVERLAP) * (rows - 1)
        # 像元尺度带上 binning:Bin 2 的有效像元是 2×(用户验收:角分辨率算错)
        binv = self._fnum(self._header.get("XBINNING")) or 1.0
        scale_arcsec = 206.265 * cam[3] * binv / focal
        summary = _("{0:.2f}°×{1:.2f}°/帧 · {2}×{3} 共 {4:.2f}°×{5:.2f}° · "
                    "重叠 {6:.0f}% · 旋转 {7:.1f}°").format(
            fov_w, fov_h, cols, rows, span_w, span_h,
            FRAME_OVERLAP * 100, angle)
        # -- Tycho-2 星点:真实天空背景,有帧图时也画(帧图退成淡衬底)--
        # 查询结果按 (ra, dec, 跨度) 缓存 —— _refresh_framing 每秒被时钟
        # 拉一次, cone 查询(极限 12 等、4000 颗)不能每秒都跑。
        stars = None
        center = None
        ra = self._ra_deg()
        dec = self._fnum(self._header.get("DEC"))
        if ra is not None and dec is not None and skycatalog.loaded():
            radius = max(span_w, span_h) * 0.75
            key = (round(ra, 3), round(dec, 3), round(radius, 2))
            if getattr(self, "_tycho_key", None) != key:
                pts = skycatalog.stars_near(
                    ra, dec, radius, max_mag=12.0, limit=4000) or []
                self._tycho_key = key
                self._tycho_stars = pts
            if self._tycho_stars:
                stars, center = self._tycho_stars, (ra, dec)
        # -- 深空天体:NGC/Messier 亮星表(与 ASIAIR 星图同源公开数据),
        #    宽视场才画 —— 2° 以下塞十几个椭圆只会互相盖
        dso_pts = []
        if ra is not None and dec is not None and span_w >= 2.0:
            try:
                dso_pts = dso.objects_near(ra, dec, max(span_w, span_h) * 0.75)
            except Exception:            # noqa: BLE001 - 没有星表就只画星点
                dso_pts = []
        W.show_if(self.catalog_btn, not skycatalog.loaded())
        self.plan_view.set_plan(target=target, angle_deg=angle,
                                fov_w_deg=fov_w, fov_h_deg=fov_h,
                                cols=cols, rows=rows,
                                overlap=FRAME_OVERLAP, summary=summary,
                                image=self._preview_img,
                                radec=self._point_text(),
                                scale_txt=_("{:.2f}″/px · {:.0f}mm").format(
                                    scale_arcsec, focal),
                                stars=stars, center=center, dso=dso_pts)

    def _auto_select_framing(self, cards: dict) -> None:
        """把帧头的真实相机/焦距插进构图卡并自动选中(只抢一次)。

        认不得的相机不再忽略 —— 那正是用户抱怨的"接的不是 2600 却一直显示
        2600"。NAXIS/XPIXSZ/FOCALLEN 是什么就插什么;型号匹配旧清单只是
        帧头缺分辨率时的兜底。用户手动改过 combo 之后只更新清单、不抢选中。
        """
        w = self._fnum(cards.get("NAXIS1"))
        h = self._fnum(cards.get("NAXIS2"))
        px = self._fnum(cards.get("XPIXSZ"))
        name = str(cards.get("INSTRUME") or "").strip()
        cam_idx = None
        if w and h and px:
            spec = (name or _("帧头相机"), int(w), int(h), float(px))
            label = _("{0} ({1}×{2} · {3}µm) · 帧头").format(*spec)
            cam_idx = self._upsert_combo_item(
                self.cam_combo, label, spec, self._cam_specs)
        else:
            # 兜底:帧头没给分辨率,按型号名对旧清单
            inst = name.upper()
            m = re.search(r"ASI\s*(\d{4})", inst)
            if m:
                model = m.group(1)
                for i, (n, _w2, _h2, _px2) in enumerate(self._cam_specs):
                    if model in n.replace("ASI", "").split("/"):
                        cam_idx = i
                        break
        focal = self._fnum(cards.get("FOCALLEN"))
        focal_idx = None
        if focal and focal > 0:
            focal_idx = self._upsert_combo_item(
                self.focal_combo, f"{focal:g}mm", float(focal),
                self._focal_list)
        if cam_idx is not None and self._auto_frame:
            self.cam_combo.blockSignals(True)
            self.cam_combo.setCurrentIndex(cam_idx)
            self.cam_combo.blockSignals(False)
        if focal_idx is not None and self._auto_frame:
            self.focal_combo.blockSignals(True)
            self.focal_combo.setCurrentIndex(focal_idx)
            self.focal_combo.blockSignals(False)
        if (cam_idx is not None or focal_idx is not None) and self._auto_frame:
            self._auto_frame = False
        if cam_idx is not None or focal_idx is not None:
            self._refresh_framing()

    @staticmethod
    def _upsert_combo_item(combo, label: str, value, store: list) -> int:
        """把 (标签, 值) 插到下拉最上面;值已存在就更新标签并返回原位置。

        返回值所在的下标。`store` 与下拉条目一一对应 —— `_refresh_framing`
        从这里读真实数值,不再对固定清单。
        """
        try:
            idx = store.index(value)
        except ValueError:
            store.insert(0, value)
            combo.insertItem(0, label)
            idx = 0
        combo.setItemText(idx, label)
        return idx

    def _set_session_target(self) -> None:
        text = self.session_edit.text().strip()
        settings.set(settings.KEY_SESSION_TARGET, text)
        self._refresh_framing()
        self._apply_live()
        self.shell.notice(_("会话目标: {}").format(text or _("跟随设备")))

    def _download_catalog(self) -> None:
        """按用户明确动作下载 Tycho-2 星表(约 36 MB),完成后重新加载。"""
        self.catalog_btn.setEnabled(False)
        self.catalog_btn.setText(_("下载中…"))

        def work():
            from astro_smb.catalog import ensure_catalog
            return ensure_catalog()

        self.shell.bg.run(work, on_done=self._catalog_done,
                          on_error=self._catalog_failed)

    def _catalog_done(self, _path) -> None:
        skycatalog.reset()
        skycatalog.warm()
        self.catalog_btn.setText(_("星表"))
        self.catalog_btn.setEnabled(True)
        self.shell.notice(_("Tycho-2 星表已就绪"))
        self._refresh_framing()

    def _catalog_failed(self, exc: BaseException) -> None:
        self.catalog_btn.setText(_("星表"))
        self.catalog_btn.setEnabled(True)
        self.report(exc, _("下载星表"))

    # -- 相机卡 ------------------------------------------------------

    def _apply_cam(self) -> None:
        temp = self._fnum(self._header.get("CCD-TEMP"))
        if temp is None:
            self.cam_temp.setText("—")
        else:
            self.cam_temp.setText(_("{t:.1f} °C").format(t=temp))
        if temp is not None and len(self._temp_hist) >= 2:
            d = temp - self._temp_hist[-2][1]
            # 温差作为角标注进温度大字,不单占一行
            self.cam_temp.setText(
                _("{t:.1f} °C  ({sign}{d:.1f})").format(
                    t=temp, sign="+" if d >= 0 else "-", d=abs(d)))
        elif temp is not None:
            self.cam_temp.setText(_("{t:.1f} °C").format(t=temp))
        self._apply_filter_wheel()
        self.temp_curve.set_values([v for _ts, v in self._temp_hist])
        pos = self._fnum(self._header.get("FOCUS") or self._header.get("FOCPOS"))
        best = None
        for b in reversed(self._plan):
            if b.get("af_position") is not None:
                best = float(b["af_position"])
                break
        self.focus_view.set_focus(pos, best)
        # 三件设备的动作图:滤镜轮在 _apply_filter_wheel 里喂;
        # EAF 优先帧头位置,其次最近一次 AutoFocus 落点;
        # CAA 用板解算的相机角,没有解算就画 "—"(不要编一个 0°)
        self.eaf_view.set_position(pos if pos is not None else best)
        self.caa_view.set_angle(self._solve_angle())

    @staticmethod
    def _fnum(v) -> float | None:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    # -- 预览:最新一帧像素 + 星点派生(新帧触发)--------------------

    def _maybe_fetch_frame(self) -> None:
        factory = self.shell.client_factory
        watch = self._watch
        target = str(watch.get("target") or "")
        # key 是"盘上最新一帧"的标识,由后台 listdir 算出来再比对 ——
        # 不是 watcher 的 seq:相机在计划外拍片时 seq 不动,按 seq 判重
        # 预览就永远停在旧帧(用户验收踩过的坑)。listdir 便宜,下载贵,
        # 所以这里只挡住"目录没变"的情况。
        if self._frame_busy or factory is None or not self._connected():
            return
        if self.isHidden():
            return      # 不在仪表盘就别抢 SMB 会话:ASIAIR 的并发会话很少,
                        # 浏览页正下载时再开一条会把文件传输顶掉
        self._frame_busy = True
        share = (self.shell.shares or [""])[0]

        def work():
            def probe(c):
                # 与 watcher 同一套候选目录:Plan\Light\<目标> 优先,
                # Autorun\<目录> 兜底(autorun 模式帧直接落在分类目录里)
                cands: list[str] = []
                if target:
                    cands.append(f"Plan\\Light\\{target}")
                cands.append("Plan\\Light")
                try:
                    for e in c.listdir(share, "Plan"):
                        if e.is_dir and e.name != "Light":
                            cands.append(f"Plan\\{e.name}")
                except Exception:        # noqa: BLE001 - 没有这个共享子目录
                    pass
                try:
                    for e in c.listdir(share, "Autorun"):
                        if e.is_dir:
                            cands.append(f"Autorun\\{e.name}")
                except Exception:        # noqa: BLE001 - 没有这个共享子目录
                    pass
                # **跨所有候选目录取全局最新** —— 旧逻辑"第一个有文件的目录
                # 就用",拍完平场/暗场后预览永远停在旧 Flat(真机实测)。
                best = None
                for sub in cands:
                    try:
                        entries = [e for e in c.listdir(share, sub)
                                   if not e.is_dir and e.size > 0]
                    except Exception:        # noqa: BLE001 - 换下一个候选
                        continue
                    if not entries:
                        continue
                    cand = max(entries, key=lambda e: e.mtime)
                    if best is None or cand.mtime > best[0].mtime:
                        best = (cand, sub)
                if best is None:
                    return {}
                latest, sub = best
                key = f"{sub}\\{latest.name}|{latest.mtime}|{latest.size}"
                if key == self._frame_key:
                    return {"unchanged": True}
                if latest.size > PREVIEW_MAX_BYTES:
                    self._frame_key = key
                    return {"skip": _("文件 {n} 超过预览上限").format(
                        n=latest.name)}
                path = f"{sub}\\{latest.name}"
                try:
                    # **文件多半还在写**:整读+解码都可能炸。不记 key,
                    # 交给下一个轮询周期自然重试(见 _frame_failed)。
                    raw = c.read_bytes(share, path, 0, latest.size)
                    hdr = parse_fits_header(raw[:2880 * 2])
                    arr = decode_pixels(raw, geometry_from_header(hdr))
                except Exception as exc:   # noqa: BLE001
                    return {"read_error": str(exc), "key": key,
                            "name": latest.name}
                self._frame_key = key
                # 彩机('*MC')个别固件不写 BAYERPAT:2-D CFA 没有相位
                # 就只能当单色拉平 —— 用户看到的就是黑白预览。
                # ASIAIR 在役的彩色传感器全是 RGGB,回退是有依据的。
                # 相位判定顺序:用户覆盖 → 帧头 BAYERPAT → 彩机回退 RGGB
                ov = str(settings.get(settings.KEY_DEBAYER)
                         or "").strip().upper()
                if ov == "MONO":
                    pat = None
                elif ov in ("RGGB", "GRBG", "GBRG", "BGGR"):
                    pat = ov
                else:
                    pat = hdr.cards.get("BAYERPAT")
                    instrume = str(hdr.cards.get("INSTRUME")
                                   or "").upper()
                    if not pat and arr.ndim == 2 and "MC" in instrume:
                        pat = "RGGB"
                return {"cards": hdr.cards, "arr": arr,
                        "pattern": pat,
                        "name": latest.name, "mtime": latest.mtime,
                        "size": latest.size}
                return {}
            return with_client(factory, probe)

        self.shell.bg.run(work, on_done=self._apply_frame,
                          on_error=self._frame_failed)

    def _apply_frame(self, data: dict) -> None:
        self._frame_busy = False
        err = data.get("read_error")
        if err:
            # 同一帧连错 N 次:记住 key 跳过它(多半是写坏的废帧),
            # 并把原因写在角标 —— 静默重试用户看到的就是"不更新"
            self._frame_fails += 1
            if self._frame_fails >= _FRAME_MAX_FAILS:
                self._frame_key = data.get("key") or self._frame_key
                self._frame_fails = 0
                self.stat_corner.setText(
                    _("最新帧读不出来,已跳过:{e}").format(e=err))
            else:
                self.stat_corner.setText(
                    _("最新帧还在写,马上重试 …"))
            return
        self._frame_fails = 0
        if not data or data.get("unchanged"):
            return
        if data.get("skip"):
            self.stat_corner.setText(data["skip"])
            return
        cards = data.get("cards") or {}
        arr = data.get("arr")
        self._header = dict(cards or {})
        self._frame_size = data.get("size")
        self._apply_live()               # 头参数行 + 指向卡立即用上
        self._apply_disk()               # 剩余可拍用到单帧字节数
        temp = self._fnum(cards.get("CCD-TEMP"))
        if temp is not None:
            self._temp_hist.append((time.time(), temp))
        self._auto_select_framing(cards)
        self._apply_cam()
        if arr is None:
            return
        # 留住本帧像素:显示对话框改 bin/拉伸时不用重新下盘就能重渲染
        self._last_arr = arr
        self._last_pattern = data.get("pattern")
        # 最新一帧的落盘时刻:watcher 不给 age 时,"上一帧 X 前"从这里算
        self._frame_mtime = data.get("mtime")
        bg: float | None = None
        # -- 缩略图:去马赛克 → 降采样 → 拉伸(整段在后台,这里只拼 QImage)
        try:
            self._preview_img, bg, thumb, raw_thumb = _make_preview(
                arr, data.get("pattern"))
            self._last_thumb = raw_thumb
            self._preview_img = self._render_thumb_params(raw_thumb)
            if bg is not None:
                self._bg_hist.append((time.time(), bg))
            self._apply_diff(thumb)
            self.preview_view.set_diff(self._diff_img, self._diff_txt)
        except Exception as exc:         # noqa: BLE001 - 预览失败不连座
            log.debug(_("预览解码失败: %s"), exc)
        # -- 星点统计(视场中心,派生)+ 标注层 -------------------------
        try:
            self._stars = _star_stats(arr, data.get("pattern"))
            if self._stars and self._stars.get("n"):
                stars_norm, crop = self._stars["norm"], self._stars["crop_rect"]
            else:
                stars_norm, crop = [], None
            h_px, w_px = int(arr.shape[0]), int(arr.shape[1])
            # **远程拍摄时自动开启叠加**(用户验收):同一目标连续来帧、
            # 又没手动关掉过,就自动勾上 —— 不用盯着屏幕点复选框。
            shooting_now = bool(self._watch.get("running"))
            if (shooting_now and not self.ov_box.isChecked()
                    and not self._ov_auto_off
                    and self._frame_count is not None
                    and self._frame_count >= 2):
                self.ov_box.setChecked(True)
                self.shell.notice(_("实时叠加已自动开启({n} 帧)").format(
                    n=self._frame_count), tone="ok")
            if self.ov_box.isChecked():
                stacked = self._overlay_add(raw_thumb)
                if stacked is not None:
                    shown = stacked
                    stars_norm, crop = [], None
            self._frame_kwargs = dict(
                stars=stars_norm, crop=crop,
                meta=self._preview_meta(data), angle=self._frame_angle(),
                target=str(self._watch.get("target") or ""),
                radec=self._point_text(), fov=self._fov_text(w_px, h_px),
                w_px=w_px, h_px=h_px)
            self._refresh_preview(shown)
        except Exception as exc:         # noqa: BLE001
            log.debug(_("星点统计失败: %s"), exc)
            self._stars = None
        # -- 本帧统计:背景/噪声/饱和/直方图/四角均匀性 ---------------
        try:
            self._apply_stats(_frame_stats(arr, data.get("pattern"), cards))
        except Exception as exc:         # noqa: BLE001
            log.debug(_("统计失败: %s"), exc)
        try:
            self._score_frame(data, bg)
        except Exception as exc:         # noqa: BLE001
            log.debug(_("帧质量评分失败: %s"), exc)

    def _apply_stats(self, st: dict) -> None:
        self.stat_bg.setText(_("{:.0f}").format(st["bg"]))
        self.stat_bg.setToolTip(_("本帧背景中位 {:.1f} ADU(抽样自全幅)").format(
            st["bg"]))
        self.stat_hist.set_hist([st["hist"]])
        stars = self._stars
        n = int(stars.get("n") or 0) if stars else 0
        fwhm = float(stars.get("fwhm") or 0.0) if stars else 0.0
        vals = self._stat_vals
        vals["noise"].setText(_("{:.1f}").format(st["noise"]))
        vals["sat"].setText(_("{:.2f}%").format(st["sat"] * 100.0))
        vals["stars"].setText(str(n) if stars is not None else "—")
        vals["fwhm"].setText(f"{fwhm:.2f}px" if fwhm > 0 else "—")
        c = st["corners"]
        spread = max(c) - min(c)
        depth = (f"{st['bit']}-bit" if st["bit"] else "—")
        # 只放得下 ~140px:从简写(完整四角读数在 tooltip 里)
        self.stat_corner.setText(
            _("Δ{spread:.0f} · {depth} · {dr:.1f}EV").format(
                spread=spread, depth=depth, dr=st["stops"]))
        self.stat_corner.setToolTip(
            _("四角背景 {a:.0f} / {b:.0f} / {c:.0f} / {d:.0f} ADU").format(
                a=c[0], b=c[1], c=c[2], d=c[3]))

    def _wcs_overlay(self, w_px: int, h_px: int):
        """Tycho 星点按帧头 WCS 推到图上;返回 [(nx, ny, mag, name)]。

        约定:北朝上、东朝左(ASIAIR 的 light 帧是镜像的),再按板解算旋转角
        旋转。**这是近似标注** —— 没有畸变模型,边缘会有一两个像素的偏差;
        所以默认关闭,由用户在「显示…」里打开。
        """
        if not self._show_wcs or not skycatalog.loaded():
            return ()
        ra = self._ra_deg()
        dec = self._fnum(self._header.get("DEC"))
        scale = self._pixel_scale()
        if ra is None or dec is None or not scale:
            return ()
        fov_w = scale * w_px / 3600.0
        fov_h = scale * h_px / 3600.0
        pts = skycatalog.stars_near(
            ra, dec, math.hypot(fov_w, fov_h) * 0.6,
            max_mag=8.5, limit=200)
        if not pts:
            return ()
        a = math.radians(-self._frame_angle())
        ca, sa = math.cos(a), math.sin(a)
        cosd = math.cos(math.radians(dec))
        out = []
        for sra, sdec, mag in pts:
            dx_px = -((sra - ra + 180.0) % 360.0 - 180.0) * cosd * 3600.0 / scale
            dy_px = -(sdec - dec) * 3600.0 / scale
            xr = dx_px * ca - dy_px * sa
            yr = dx_px * sa + dy_px * ca
            nx = 0.5 + xr / max(1, w_px)
            ny = 0.5 + yr / max(1, h_px)
            if -0.05 <= nx <= 1.05 and -0.05 <= ny <= 1.05:
                out.append((nx, ny, mag, ""))
        return tuple(out)

    def _refresh_preview(self, img=None) -> None:
        """用缓存的帧参数重画预览(显示参数/星表叠加变化时调用)。"""
        kw = dict(self._frame_kwargs)
        if not kw:
            return
        w_px, h_px = kw.pop("w_px", 0), kw.pop("h_px", 0)
        kw["wcs_stars"] = self._wcs_overlay(w_px, h_px)
        self.preview_view.set_frame(img or self._preview_img, **kw)

    def _render_thumb_params(self, thumb) -> QImage | None:
        """按当前显示参数把原始缩略渲染成 QImage(不重新下载、不重读盘)。"""
        if thumb is None:
            return None
        try:
            params = self._disp
            if not self._auto_stretch:
                from dataclasses import replace as _replace
                params = _replace(params, mode="percentile")
            rgb8, _st = stretch(thumb, params, unit=unit_scale_for(thumb))
            img = QImage(rgb8.tobytes(), rgb8.shape[1], rgb8.shape[0],
                         rgb8.shape[1] * 3, QImage.Format.Format_RGB888)
            return img.copy() if not img.isNull() else None
        except Exception as exc:         # noqa: BLE001
            log.debug(_("预览渲染失败: %s"), exc)
            return None

    def _set_debayer_phase(self, index: int) -> None:
        """相位覆盖:存盘 + 按新相位把留住的原始 CFA 重新解一遍(不下盘)。"""
        phase = ("", "RGGB", "GRBG", "GBRG", "BGGR", "MONO")[index]
        settings.set(settings.KEY_DEBAYER, phase)
        if self._last_arr is None:
            return
        cards = self._header or {}
        ov = phase.upper()
        if ov == "MONO":
            self._last_pattern = None
        elif ov in ("RGGB", "GRBG", "GBRG", "BGGR"):
            self._last_pattern = ov
        else:
            self._last_pattern = cards.get("BAYERPAT")
            if not self._last_pattern and self._last_arr.ndim == 2 \
                    and "MC" in str(cards.get("INSTRUME") or "").upper():
                self._last_pattern = "RGGB"
        self._rerender_preview()

    def _rerender_preview(self) -> None:
        """显示参数或 bin 变了:从留住的整帧像素重做缩略(不下盘)。"""
        if self._last_arr is None:
            self._preview_img = self._render_thumb_params(self._last_thumb)
        else:
            max_px = PREVIEW_MAX_PX * max(1, int(self._preview_bin))
            img, bg, thumb, raw_thumb = _make_preview(
                self._last_arr, self._last_pattern, max_px=max_px,
                params=self._disp if self._auto_stretch else None)
            self._last_thumb = raw_thumb
            self._preview_img = (self._render_thumb_params(raw_thumb)
                                 if not self._auto_stretch else img)
        if not self.ov_box.isChecked():
            self._refresh_preview(self._preview_img)

    def _display_dialog(self) -> None:
        """显示参数:拉伸模式(STF/asinh/对数/线性)+ 强度 + 饱和/对比 +
        预览 bin。只影响预览渲染,不改任何像素读数。"""
        import dataclasses
        dlg = W.Dialog(self, _("预览显示"))
        lay = W.vbox(dlg, gap="card", pad="card")
        # -- 拉伸模式 ------------------------------------------------
        mode_row = W.hbox(gap="sm")
        mode_row.addWidget(W.label(_("拉伸"), role="faint"), 0)
        mode_combo = W.combo(
            [_("自动 (STF)"), _("asinh"), _("对数 (Log)"), _("线性 (黑场/白场)")],
            index={stf_m: i for i, stf_m in enumerate(
                ("stf", "asinh", "log", "percentile"))}[
                self._disp.mode if not self._auto_stretch else "stf"])
        mode_row.addWidget(mode_combo, 1)
        lay.addLayout(mode_row)
        # -- 模式相关强度 ---------------------------------------------
        strength_row = W.hbox(gap="sm")
        strength_row.addWidget(W.label(_("强度"), role="faint"), 0)
        strength = QSlider(Qt.Horizontal)
        strength.setRange(10, 300)
        strength.setFixedWidth(180)
        strength_row.addWidget(strength, 1)
        lay.addLayout(strength_row)
        # -- 线性模式的黑场/白场 ---------------------------------------
        cut_rows = []
        for label, key, lo, hi, mul in ((_("黑场 %"), "lo_pct", 0, 100, 10.0),
                                        (_("白场 %"), "hi_pct", 900, 1000,
                                         10.0)):
            row = W.hbox(gap="sm")
            row.addWidget(W.label(label, role="faint"), 0)
            sl = QSlider(Qt.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(int(round(getattr(self._disp, key) * mul)))
            sl.setFixedWidth(180)
            row.addWidget(sl, 1)
            lay.addLayout(row)
            cut_rows.append((key, sl, mul))
        # -- 显示层:饱和 / 对比 ---------------------------------------
        post_rows = []
        for label, key, lo, hi, div in (
                (_("饱和度"), "saturation", 0, 200, 100.0),
                (_("对比度"), "contrast", 50, 200, 100.0)):
            row = W.hbox(gap="sm")
            row.addWidget(W.label(label, role="faint"), 0)
            sl = QSlider(Qt.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(int(round(getattr(self._disp, key) * div)))
            sl.setFixedWidth(180)
            row.addWidget(sl, 1)
            lay.addLayout(row)
            post_rows.append((key, sl, div))
        # -- 预览 bin 与开关 -------------------------------------------
        opt_row = W.hbox(gap="sm")
        opt_row.addWidget(W.label(_("预览 bin"), role="faint"), 0)
        bin_combo = W.combo(["1×", "2×", "4×"],
                            index={1: 0, 2: 1, 4: 2}.get(
                                int(self._preview_bin), 0))
        bin_combo.setToolTip(_("bin 越大预览越粗但滑杆越跟手;不改任何读数"))
        opt_row.addWidget(bin_combo, 0)
        # 去马赛克相位:彩机预览黑白时,在这里手动指定一次(固件不写
        # BAYERPAT 时自动猜的是 RGGB,个别相机要换一挡)
        phase_row = W.hbox(gap="sm")
        phase_row.addWidget(W.label(_("去马赛克"), role="faint"), 0)
        cur_phase = str(settings.get(settings.KEY_DEBAYER) or "").upper()
        phase_combo = W.combo(
            [_("自动"), "RGGB", "GRBG", "GBRG", "BGGR", _("强制单色")],
            index={"": 0, "RGGB": 1, "GRBG": 2, "GBRG": 3, "BGGR": 4,
                   "MONO": 5}.get(cur_phase, 0),
            on_change=self._set_debayer_phase)
        phase_row.addWidget(phase_combo, 0)
        phase_row.addStretch(1)
        lay.addLayout(phase_row)
        auto = W.check(_("按模式拉伸"), on=self._auto_stretch)
        auto.setToolTip(_("不勾 = 用线性黑/白场,勾了按上面选的模式自动算黑场"))
        opt_row.addWidget(auto, 0)
        wcs = W.check(_("星表叠加(Tycho,近似)"), on=self._show_wcs)
        wcs.setToolTip(_("按帧头 WCS 把 Tycho 星画到预览上;没有畸变模型,边缘有偏差"))
        opt_row.addWidget(wcs, 0)
        lay.addLayout(opt_row)

        def apply() -> None:
            mode = ("stf", "asinh", "log", "percentile")[
                mode_combo.currentIndex()]
            auto_on = auto.isChecked() and mode != "percentile"
            self._auto_stretch = auto_on if mode != "percentile" else False
            fields: dict = {"mode": mode}
            if mode == "asinh":
                fields["asinh_a"] = float(strength.value())
            elif mode == "log":
                fields["log_k"] = float(strength.value())
            for key, sl, mul in cut_rows:
                fields[key] = sl.value() / mul
            for key, sl, div in post_rows:
                fields[key] = sl.value() / div
            self._disp = dataclasses.replace(self._disp, **fields)
            self._show_wcs = wcs.isChecked()
            self._preview_bin = (1, 2, 4)[bin_combo.currentIndex()]
            self._rerender_preview()

        mode_combo.currentIndexChanged.connect(lambda _i: apply())
        strength.valueChanged.connect(lambda _v: apply())
        for _k, sl, _m in cut_rows + post_rows:
            sl.valueChanged.connect(lambda _v: apply())
        auto.stateChanged.connect(lambda _s: apply())
        wcs.stateChanged.connect(lambda _s: apply())
        bin_combo.currentIndexChanged.connect(lambda _i: apply())
        btns = W.hbox(gap="sm")
        btns.addStretch(1)
        btns.addWidget(W.button(_("完成"), on_click=dlg.accept))
        lay.addLayout(btns)
        dlg.resize(430, 360)
        dlg.exec()

    def _toggle_overlay(self, on: bool) -> None:
        # 手动关过:本会话内拍摄中也不再自动开(尊重用户决定)
        self._ov_auto_off = not on
        self._ov_ring = []
        self._ov_ref = None
        self._ov_acc = None
        self._ov_n = 0
        # 显示参数(仅影响预览渲染,不改读数)与最近一次原始缩略
        self._disp = StretchParams()
        self._last_thumb = None
        self._auto_stretch = True
        self._show_wcs = False
        self._frame_kwargs: dict = {}
        if not on:
            self.preview_view.set_frame(self._preview_img,
                                        meta=self._preview_meta({}))

    def _overlay_add(self, thumb) -> QImage | None:
        """把新帧按相位互相关对齐到参考帧并累加;返回叠加后的显示图。

        只对**缩略图**做 FFT(≤520 px),10 ms 量级,可以放在 UI 线程;
        对齐置信度太低(<0.15)就不并入,免得把一张拖线帧平均进去。
        """
        if thumb is None:
            return None
        try:
            from astro_smb_app import processing as P
            g = (thumb if thumb.ndim == 2 else thumb.mean(axis=2)).astype(
                np.float32)
            if self._ov_ref is None:
                self._ov_ref = g
                self._ov_ring = [thumb.astype(np.float32)]
                self._ov_n = 1
            else:
                dy, dx, score = P.phase_shift(self._ov_ref, g)
                if score < 0.15:
                    return None
                mat = np.array([[1.0, 0.0, -dx], [0.0, 1.0, -dy],
                                [0.0, 0.0, 1.0]], dtype=np.float64)
                self._ov_ring.append(
                    P.warp(thumb.astype(np.float32), mat))
                self._ov_n += 1
            # **Sigma 裁切平均**(环形缓冲最近 6 帧,3σ):卫星划线 /
            # 拖线帧被裁掉,不再混进叠加 —— 与叠加页 Sigma 模式同口径
            stack = self._ov_ring[-6:]
            arr = np.stack(stack)          # (n, H, W) float32
            med = np.median(arr, axis=0)
            mad = np.median(np.abs(arr - med), axis=0)
            sigma = 1.4826 * np.maximum(mad, 1e-6)
            mask = np.abs(arr - med) <= 3.0 * sigma
            cnt = np.maximum(mask.sum(axis=0), 1)
            avg = np.where(mask, arr, med).sum(axis=0) / cnt
            img = self._render_thumb_params(avg)
            self.ov_box.setText(_("叠加 {n} 帧").format(n=self._ov_n))
            return img
        except Exception as exc:         # noqa: BLE001 - 叠加失败退回单帧
            log.debug(_("实时叠加失败: %s"), exc)
            return None

    def _apply_polar(self, tail) -> None:
        """从当前导星段反解极轴误差(单目标恰定解 → 只当量级参考)。"""
        try:
            dec_deg = tail.dec_deg if tail is not None else None
            if dec_deg is None:
                dec_deg = self._fnum(self._header.get("DEC"))
            ha_hr = tail.hour_angle_hr if tail is not None else None
            ra = self._ra_deg()
            if ha_hr is None and ra is not None:
                ha_hr = (((astro.lst_deg(time.time(), self._lon_deg()) - ra
                           + 180.0) % 360.0) - 180.0) / 15.0
            pa = (self._asiair_pa or {}).get("total_arcmin")
            if (tail is None or not tail.frames or not tail.pixel_scale
                    or dec_deg is None or ha_hr is None):
                self.polar_view.set_error(0, 0, None, asiair_arcmin=pa)
                return
            pts = [f for f in tail.frames if not f.lost]
            if len(pts) < 12:
                pa = (self._asiair_pa or {}).get("total_arcmin")
                self.polar_view.set_error(0, 0, None, asiair_arcmin=pa)
                return
            t0 = pts[0].t_s
            xs = np.array([f.t_s - t0 for f in pts], dtype=np.float64)
            k = float(tail.pixel_scale)
            ra = np.array([f.ra * k for f in pts], dtype=np.float64)
            de = np.array([f.dec * k for f in pts], dtype=np.float64)
            if xs[-1] - xs[0] < 120.0:      # 不足 2 分钟,速率不可信
                pa = (self._asiair_pa or {}).get("total_arcmin")
                self.polar_view.set_error(0, 0, None, asiair_arcmin=pa)
                return
            dra = float(np.polyfit(xs, ra, 1)[0]) * 60.0
            ddec = float(np.polyfit(xs, de, 1)[0]) * 60.0
            from astro_smb.guidecheck import fit_polar_error
            lat = float(load_site().get("lat", 30.0))
            pol, rms, cond = fit_polar_error(
                [(ha_hr * 15.0, dec_deg, dra, ddec)], lat)
            note = _("单目标恰定 · 量级参考")
            if cond > 30.0:
                note = _("方位/高度分不开,只看总量")
            self.polar_view.set_error(pol.az * 60.0, pol.alt * 60.0,
                                      pol.total_arcmin, note,
                                      asiair_arcmin=pa)
        except Exception as exc:             # noqa: BLE001 - 反解失败不连座
            log.debug(_("极轴反解失败: %s"), exc)
            pa = (self._asiair_pa or {}).get("total_arcmin")
            self.polar_view.set_error(0, 0, None, asiair_arcmin=pa)

    def _apply_night_bar(self) -> None:
        dusk, dawn = self._twilight or (None, None)
        now_dt = datetime.now()
        start = dusk or datetime.combine(
            now_dt.date(), datetime.min.time()).replace(hour=18)
        end = dawn if (dawn and dawn > start) else start + timedelta(hours=12)
        blocks = []
        for b in self._plan:
            try:
                b0 = datetime.fromisoformat(str(b.get("begin"))).timestamp()
            except (TypeError, ValueError):
                continue
            ex = float(b.get("exposure_s") or 0.0)
            planned = int(b.get("planned") or 0)
            dur = (planned * ex) if (planned and ex > 0) else 0.0
            if dur <= 0:
                dur = float(b.get("done") or 0) * max(ex, 1.0)
            prog = (float(b.get("done") or 0) / planned) if planned else 0.0
            blocks.append((b0, b0 + max(60.0, dur), str(b.get("target") or ""),
                           prog))
        marks = {}
        me = self._moon_events or {}
        for key in ("rise", "set"):
            dt = me.get(key)
            if dt:
                marks["moonrise" if key == "rise" else "moonset"] = dt.timestamp()
        self.night_view.set_data(
            start=start.timestamp(), end=end.timestamp(),
            now=time.time(), blocks=blocks,
            flip=(time.time() + self._to_meridian_s
                  if self._to_meridian_s else None),
            marks=marks)

    def _preview_meta(self, data: dict) -> str:
        name = str(data.get("name") or "")
        cards = self._header or {}
        filt = cards.get("FILTER")
        seq = self._watch.get("seq")
        bits = []
        if name:
            bits.append(name)
        if seq:
            bits.append(_("第 {} 帧").format(seq))
        if filt:
            bits.append(str(filt))
        return " · ".join(bits)

    def _solve_angle(self) -> float | None:
        """板解算的相机旋转角;帧头带 ROTATANG 时也认。都没有就 None。"""
        for key in ("ROTATANG", "ROTATOR", "ANGLE"):
            v = self._fnum(self._header.get(key))
            if v is not None:
                return v
        target = str(self._watch.get("target") or "")
        for b in reversed(self._plan):
            if str(b.get("target") or "") == target \
                    and b.get("solve_angle") is not None:
                return float(b["solve_angle"])
        return None

    def _frame_angle(self) -> float:
        """相机旋转角:板解算 Angle(真数据);没有就 0(构图卡按 0 摆)。"""
        v = self._solve_angle()
        return 0.0 if v is None else v

    def _apply_diff(self, thumb) -> None:
        """帧间差分:与**上一帧的缩略图**比(不再多下一次盘)。

        异常判据用中位数+MAD(稳健):|Δ| > med + 8·MAD 的像素算"变了"。
        卫星划痕、云、对焦跑掉都会在这一下里冒出来。
        """
        prev = self._prev_thumb
        self._prev_thumb = thumb
        if prev is None or getattr(prev, "shape", None) != thumb.shape:
            self._diff_img, self._diff_txt = None, ""
            return
        d = np.abs(thumb.astype(np.int32) - prev.astype(np.int32))
        med = float(np.median(d))
        mad = float(np.median(np.abs(d - med))) or 1.0
        thr = med + 8.0 * mad
        changed = float(np.mean(d > thr) * 100.0)
        hi = float(np.percentile(d, 99.5)) or 1.0
        d8 = np.clip(d * (255.0 / hi), 0, 255).astype(np.uint8)
        img = QImage(d8.tobytes(), d8.shape[1], d8.shape[0],
                     d8.shape[1], QImage.Format.Format_Grayscale8)
        self._diff_img = img.copy()
        self._diff_txt = _("帧间差分 {:.1f}%").format(changed)

    def _score_frame(self, data: dict, bg: float | None) -> None:
        """给这一帧打"废片候选"分(0–100),并记进会话表。

        评分只用**本帧与本次会话中位数**的对比,不引入外部期望:
        FWHM 比中位数大多少 · 星数少多少。两项都拿不到就不打分 ——
        没有依据的分数比没有分数更误导。
        """
        if not self._stars:
            return
        fwhm = float(self._stars.get("fwhm") or 0.0)
        n = int(self._stars.get("n") or 0)
        if fwhm <= 0 or n <= 0:
            return
        past = list(self._frame_hist)
        med_f = float(np.median([h["fwhm"] for h in past])) if past else fwhm
        med_n = float(np.median([h["n"] for h in past])) if past else n
        score = 100.0
        score -= min(45.0, max(0.0, fwhm / med_f - 1.0) * 100.0)
        score -= min(30.0, max(0.0, 1.0 - n / med_n) * 100.0)
        score_i = int(max(0, min(100, round(score))))
        self._last_score = score_i
        self._frame_hist.append({
            "time": datetime.now().strftime("%H:%M:%S"),
            "name": str(data.get("name") or "—"),
            "fwhm": fwhm, "n": n, "bg": bg if bg is not None else 0.0,
            "score": score_i})
        # 分数进会话表,不在预览侧栏再挤一个胶囊

    def _show_quality(self) -> None:
        """废片候选:本次会话经手的帧按分数升序,双击进影像页。"""
        dlg = W.Dialog(self, _("帧质量 · 废片候选"))
        lay = W.vbox(dlg, pad="card")
        lay.addWidget(W.label(_("本次会话经手的帧(分数越低越可疑)"),
                              role="subtitle"))
        tbl = W.DataTable(["*", "*", "*", "*", "*", "*"],
                          header=[_("时间"), _("文件"), _("FWHM"),
                                  _("星数"), _("背景"), _("评分")])
        rows = []
        for i, h in enumerate(sorted(self._frame_hist,
                                     key=lambda x: x["score"])):
            rows.append({"key": str(i), "cells": [
                W.cell(h["time"]), W.cell(h["name"]), W.cell(f"{h['fwhm']:.2f}"),
                W.cell(str(h["n"])), W.cell(f"{h['bg']:.0f}"),
                W.cell(str(h["score"]),
                       tone="warn" if h["score"] < 60 else None)]})
        tbl.set_rows(rows)
        lay.addWidget(tbl, 1)
        if not rows:
            lay.addWidget(W.label(_("还没有帧质量记录 —— 等下一帧落盘"),
                                  role="faint"))
        btn = W.hbox(gap="sm")
        btn.addStretch(1)
        btn.addWidget(W.button(_("在影像页打开"), icon="fits-view",
                               on_click=lambda: (dlg.accept(),
                                                 self.shell.select_page("fits"))))
        btn.addWidget(W.button(_("关闭"), on_click=dlg.accept))
        lay.addLayout(btn)
        dlg.resize(640, 380)
        dlg.exec()

    def _frame_failed(self, exc: BaseException) -> None:
        self._frame_busy = False
        self.stat_corner.setText(_("读取最新一帧失败: {e}").format(e=exc))
        log.debug(_("读取最新一帧失败: %s"), exc)

    # -- 容量(60s)------------------------------------------------

    def _refresh_volume(self) -> None:
        factory = self.shell.client_factory
        if factory is None or not self._connected():
            return
        share = (self.shell.shares or [""])[0]
        if not share:
            return
        self.shell.bg.run(
            lambda: with_client(factory, lambda c: c.volume_info(share)),
            on_done=self._apply_volume,
            on_error=self._volume_failed)

    def _apply_volume(self, vi) -> None:
        if vi is None:
            self._volume = None
            self._volume_err = _("这台设备不报容量")
        else:
            self._volume = (float(getattr(vi, "total", 0.0)),
                            float(getattr(vi, "free", 0.0)),
                            float(getattr(vi, "percent", 0.0)))
            self._volume_err = ""
        self._apply_disk()
        self._maybe_notify_disk()

    def _volume_failed(self, exc: BaseException) -> None:
        self._volume = None
        self._volume_err = str(exc)
        self._apply_disk()

    def _apply_disk(self) -> None:
        if self._volume is None:
            self.k_disk.set_value("—")
        else:
            _total, free, _pct = self._volume
            self.k_disk.set_value(human_size(free))

    # -- 日志摘要(页面显示时 + 日志读完时)---------------------------

    def _refresh_guide(self) -> None:
        factory = self.shell.client_factory
        if self._summary_busy or factory is None or not self._connected():
            return
        self._summary_busy = True
        cancel = self._cancel
        self.shell.bg.run(
            lambda: with_client(
                factory,
                lambda c: self.shell.logstore.summaries(
                    c, cancel.event, parse_missing=False)),
            on_done=self._apply_guide,
            on_error=self._guide_failed)

    def _apply_guide(self, summary) -> None:
        self._summary_busy = False
        self._summary = summary
        if getattr(summary, "lon_estimate", None) is not None:
            self._lon = float(summary.lon_estimate)
        plans = list(getattr(summary, "plan_summaries", None) or [])
        if plans:
            ps = plans[-1]               # 最新的一份日志
            self._plan = [b.as_dict() for b in ps.blocks]
            self._plan_meta = {"source": ps.source, "plan_no": ps.plan_no,
                               "session_end": ps.session_end,
                               "flips": list(ps.flips)}
            self._asiair_pa = getattr(ps, "polar", None)
            self._apply_polar(self._tail)
            self._apply_point()
        sections = list(getattr(summary, "phd2_sections", None) or [])
        # 段统计表:最近 6 段,时间 | RMS | 帧 | 丢星
        rows = []
        for sec in sections[-6:]:
            rms = sec.get("rms") or {}
            tot = rms.get("rms_total")
            rows.append({"key": str(sec.get("begins")), "cells": [
                W.cell(str(sec.get("begins") or "—")[5:16]),
                W.cell("—" if tot is None else f"{float(tot):.2f}",
                       tone="warn" if (tot is not None
                                       and float(tot) > GUIDE_LIMIT_AS)
                       else None),
                W.cell(str(sec.get("n_frames") or 0)),
                W.cell(str(sec.get("n_lost") or 0)),
            ]})
        self.guide_tbl.set_rows(rows)
        best = None
        for sec in reversed(sections):
            if sec.get("rms"):
                best = sec
                break
        # KPI:实时 RMS 没接管时才用归档值
        if best is not None:
            total = best["rms"].get("rms_total")
            tail = self._tail
            live = (tail.rms() if tail is not None and tail.pixel_scale
                    else None)
            if live is None and total is not None:
                self.k_guide.set_value(f"{float(total):.2f}″")

    def _guide_failed(self, exc: BaseException) -> None:
        self._summary_busy = False
        self.guide_tbl.set_rows([])

    # ------------------------------------------------------------ 事件 / 报告

    def _push_event(self, text: str, tone: str | None = None) -> None:
        self._events.append({"t": datetime.now().strftime("%H:%M:%S"),
                             "text": text, "tone": tone})
        if len(self._events) > 200:
            del self._events[:100]

    def _maybe_notify_frame_late(self, age: float, exposure: float) -> None:
        if notify.notify(
                _("帧延迟"),
                _("上一帧已过去 {age},超过曝光时长的两倍 —— 检查云 / 对焦 / 导星").format(
                    age=_hms(age)),
                key="frame_late"):
            self._push_event(_("帧延迟 {}").format(_hms(age)), "warn")

    def _maybe_notify_disk(self) -> None:
        if self._volume is None:
            return
        free = self._volume[1]
        if free < 10 * 1024 ** 3 and notify.notify(
                _("磁盘将满"),
                _("{} 可用 —— 按当前单帧大小只够再拍几十张").format(
                    human_size(free)), key="disk_low"):
            self._push_event(_("磁盘仅剩 {}").format(human_size(free)), "warn")

    def _export_report(self) -> None:
        default = f"astro-session-{datetime.now():%Y%m%d-%H%M}.html"
        path, _sel = QFileDialog.getSaveFileName(
            self, _("导出会话报告"), default, _("HTML 报告 (*.html)"))
        if not path:
            return
        try:
            html = session_report.build_report(self._report_data())
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(html)
        except OSError as exc:
            W.TextDialog(self, _("导出失败"), str(exc)).exec()
            return
        self._push_event(_("已导出报告 {}").format(path))

    def _report_data(self) -> dict:
        conn = self.shell.conn
        tail = self._tail
        sections = []
        summary = self._summary
        for sec in list(getattr(summary, "phd2_sections", None) or [])[-12:]:
            rms = sec.get("rms") or {}
            sections.append({
                "begins": str(sec.get("begins") or "—")[5:19],
                "ra": rms.get("rms_ra"), "dec": rms.get("rms_dec"),
                "total": rms.get("rms_total"),
                "frames": sec.get("n_frames"), "lost": sec.get("n_lost")})
        if tail is not None and tail.frames and tail.rms() is not None:
            r = tail.rms()
            sections.append({
                "begins": (tail.begins.strftime("%m-%d %H:%M:%S")
                           if tail.begins else _("当前段")),
                "ra": r[0], "dec": r[1], "total": r[2],
                "frames": len(tail.frames),
                "lost": sum(1 for f in tail.frames if f.lost)})
        guide = {
            "summary": (_("实时段 {n} 帧 · RMS {v:.2f}″").format(
                n=len(tail.frames), v=tail.rms()[2])
                if tail is not None and tail.rms() else ""),
            "camera": tail.guide_camera if tail is not None else None,
            "scale": tail.pixel_scale if tail is not None else None,
            "sections": sections}
        illum, age = astro.moon_phase(time.time())
        vol = "—"
        if self._volume is not None:
            total, free, _pct = self._volume
            vol = _("{} 可用 / {} 总").format(human_size(free),
                                             human_size(total))
        blocks = []
        for b in self._plan:
            bits = []
            if b.get("af_ok") is True:
                bits.append(_("AF 成功"))
            elif b.get("af_ok") is False:
                bits.append(_("AF 失败"))
            if b.get("solve_stars"):
                bits.append(_("解析 {} 星").format(b["solve_stars"]))
            if b.get("finished"):
                bits.append(_("完成"))
            elif b.get("manual_stop"):
                bits.append(_("手动停止"))
            else:
                bits.append(_("中断"))
            blocks.append(dict(b, note=" · ".join(bits)))
        xstats = self.shell.transfers.stats()
        kpis = [
            (_("导星 RMS"), f"{tail.rms()[2]:.2f}″"
             if tail is not None and tail.rms() else "—"),
            (_("本次传输"), human_size(xstats.get("session_bytes") or 0)),
            (_("可用容量"), human_size(self._volume[1])
             if self._volume else "—"),
            (_("帧质量记录"), str(len(self._frame_hist))),
        ]
        return {
            "title": _("Astro Air Panel 会话报告"),
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "device": conn.get("server_name") or conn.get("host")
            or _("未命名设备"),
            "host": conn.get("host") or "—",
            "target": self._watch.get("target") or "—",
            "kpis": kpis, "blocks": blocks, "guide": guide,
            "volume": vol,
            "moon": _("{:.0f}% 照亮 · 月龄 {:.1f} 天").format(
                illum * 100, age),
            "frames": list(self._frame_hist)[-60:],
            "notes": [f"{e['t']} {e['text']}" for e in self._events[-20:]],
        }

    # -- 队列 -------------------------------------------------------

    def _refresh_queue(self) -> None:
        jobs = list(self.shell.transfers.jobs)
        running = [j for j in jobs if j.status == xfer.RUNNING]
        queued = [j for j in jobs if j.status == xfer.QUEUED]
        failed = [j for j in jobs if j.status == xfer.ERROR]
        cur = running[0] if running else None
        # **有事才占位**:没有传输时这一格不出现在顶栏
        # (底部状态栏一直有"Transfer Session"读数,不需要重复占宽)
        speed = (getattr(cur, "speed", 0.0) or 0.0) if cur is not None else 0.0
        busy = speed > 0
        W.show_if(self.k_queue, busy)
        if busy:
            self.k_queue.set_value(f"{human_size(speed)}/s")
            self.k_queue.set_tone("accent")
        else:
            self.k_queue.set_value("—")
            self.k_queue.set_tone(None)

    # ------------------------------------------------------------ 读数刷新

    def _connected(self) -> bool:
        conn = self.shell.conn
        return bool(conn.get("host")) and conn.get("kind") != ""

    def _apply_link(self) -> None:
        """连接信息并进 KPI + 头部参数条(单屏改版后不再单占一张卡)。"""
        conn = self.shell.conn
        rtt = conn.get("rtt")
        # **只在链路变慢时才占位**:10ms 和 12ms 对用户的动作没有任何
        # 影响,常态显示只是噪音;超过 RTT_WARN 才值得看一眼。
        from astro_smb_qt.shell import RTT_WARN, rtt_tone
        slow = (conn.get("kind") != "local"
                and isinstance(rtt, (int, float)) and float(rtt) > RTT_WARN)
        W.show_if(self.k_link, slow)
        if slow:
            self.k_link.set_value(f"{float(rtt):.0f}")
            self.k_link.set_tone(rtt_tone(float(rtt)))
        else:
            self.k_link.set_value("—")
            self.k_link.set_tone(None)

    def _apply_live(self) -> None:
        connected = self._connected()
        seestar = self.shell.conn.get("kind") == "seestar"
        W.show_if(self._empty, not connected)
        W.show_if(self._grid, connected)
        # Seestar 模式的卡片不属于 _card_map,跟随连接状态单独摆
        W.show_if(self.seestar_card, connected and seestar)
        self.clock_lbl.setText(_now_hms())
        # 帧轮询节奏:在拍 5s / 空闲 12s(见 _FRAME_POLL_* 常量)
        want = (_FRAME_POLL_SHOOTING_MS
                if bool(self._watch.get("running"))
                else _FRAME_POLL_IDLE_MS)
        if self._frame_timer.isActive() \
                and self._frame_timer.interval() != want:
            self._frame_timer.setInterval(want)
        self._apply_env()
        watch = self._watch
        if not connected:
            for tile in (self.k_shoot, self.k_guide, self.k_disk):
                tile.set_value("—")
            W.show_if(self.k_queue, False)
            W.show_if(self.k_link, False)
            return
        shooting = bool(watch.get("running"))
        target = str(watch.get("target") or "")
        exposure = watch.get("exposure_s")
        age = watch.get("age_s")
        if age is None and self._frame_mtime:
            # watcher 不在拍(或没给 age)时,"上一帧多久之前"从**盘上最新
            # 文件的 mtime** 算 —— 用户验收:延迟读数要实时,不能冻在
            # watcher 最后一次报告上。
            age = max(0.0, time.time() - float(self._frame_mtime))
        seq = watch.get("seq")
        # 帧延迟只做 WARN 级提示,**永不判 BAD** —— 判"会话停了"是
        # watcher 的职责,本页越权会在换目标 / Dither 期间谎报"停止拍摄"。
        late = False
        ratio = 0.0
        if isinstance(age, (int, float)):
            late = age > max(2 * (exposure or 0), FRAME_LATE_S)
            ratio = (age / exposure) if isinstance(exposure, (int, float)) \
                and exposure > 0 else 0.0
        self.k_shoot.set_value(target if shooting and target else
                               (_("拍摄中") if shooting else _("空闲")))
        self.k_shoot.set_tone("accent" if shooting else None)
        # "帧延迟"只在**在拍**时才有意义:空闲一小时不是延迟,是没在拍
        if isinstance(age, (int, float)):
            if shooting and late:
                self.plan_chip.set(_("帧延迟 {:.1f}× Sub").format(ratio),
                                   "warn")
                self._maybe_notify_frame_late(age, float(exposure or 0))
            elif shooting:
                self.plan_chip.set(_("拍摄中"), "ok")
            else:
                self.plan_chip.set(_("空闲"))
        else:
            self.plan_chip.set(_("空闲"))
        bits = []
        if seq:
            bits.append(_("第 {} 帧").format(seq))
        if isinstance(exposure, (int, float)) and exposure > 0:
            bits.append(_("曝光 {}s").format(
                exposure if exposure == int(exposure) else f"{exposure:.1f}"))
        if self._frame_count is not None:
            bits.append(_("目录 {} 帧(派生)").format(self._frame_count))
        if isinstance(age, (int, float)):
            tail_txt = _("上一帧 {} 前").format(_hms(age))
            if shooting and late:
                tail_txt += _(" · 延迟 {:.1f}×").format(ratio)
            bits.append(tail_txt)
        session = str(settings.get(settings.KEY_SESSION_TARGET) or "")
        self.plan_target.setText(target or session or "—")
        # 总曝光(计划卡):最近会话各目标 已拍帧×曝光 求和 —— **派生**
        total_s = 0.0
        for b in self._plan:
            ex = b.get("exposure_s")
            if ex and b.get("done"):
                total_s += float(ex) * int(b["done"])
        self._total_s = total_s
        self._refresh_framing(target)
        self._apply_device_strip()
        # -- 进度条:一个条只讲一个故事。优先讲"目标帧数进度"
        # (done/计划数,需要最近会话里有同名块);没有计划数时退化为
        # 帧内曝光进度(age/曝光时长)。两个都讲会互相踩。
        # watcher 没给目标(没在拍 / 还没读到尾)时,进度条按**最近计划块**
        # 的目标走 —— 否则条下永远是"未设定计划",而卡片里明明列着目标
        if not target and self._plan:
            target = str(self._plan[-1].get("target") or "")
        planned = None
        for b in reversed(self._plan):
            if str(b.get("target") or "") == target:
                planned = b.get("planned")
                break
        done = self._frame_count
        if done is None and seq:
            done = int(seq)
        # -- 会话进度:条上直接标出已拍比例、预计结束与中天翻转 --------
        now_ts = time.time()
        start_ts = None
        if self._plan:
            try:
                start_ts = datetime.fromisoformat(
                    str(self._plan[0].get("begin"))).timestamp()
            except (TypeError, ValueError):
                start_ts = None
        if start_ts is None and planned and done:
            if isinstance(exposure, (int, float)) and exposure > 0:
                start_ts = now_ts - float(done) * float(exposure)
        end_ts = None
        pct = 0.0
        if planned and done is not None:
            pct = min(1.0, float(done) / float(planned))
            if isinstance(exposure, (int, float)) and exposure > 0:
                end_ts = now_ts + max(0, int(planned) - int(done)) * float(exposure)
        elif isinstance(exposure, (int, float)) and exposure > 0                 and isinstance(age, (int, float)):
            pct = min(1.0, float(age) / float(exposure))
        flip_ts = None
        mer = getattr(self, "_to_meridian_s", None)
        if mer is not None and mer > 0:
            flip_ts = now_ts + float(mer)
        # 条下那行字:有计划帧数就报"已拍/计划",只有目标就写目标名 ——
        # 别再一律写"未设定计划":卡片里明明列着 NGC 7293,上面却说没计划
        if planned:
            bar_label = _("已拍 {d}/{p}").format(d=done or 0, p=planned)
        elif target:
            bar_label = target
        else:
            bar_label = ""
        self.session_bar.set_span(start_ts, now_ts, end_ts,
                                  flip=flip_ts, pct=pct, label=bar_label)
        self._apply_night_bar()
        # -- 会话表:把散落的数字排成两列 ----------------------------
        srows: list[dict] = []

        def sadd(key: str, value, tone=None) -> None:
            srows.append({"key": str(len(srows)),
                          "cells": [W.cell(key), W.cell(str(value), tone=tone)]})

        sadd(_("已拍"), _("{d}/{p}").format(d=done, p=planned)
             if planned else str(done or "—"))
        sadd(_("上一帧"), _("{} 前").format(_hms(age))
             if isinstance(age, (int, float)) else "—",
             tone="warn" if (shooting and late) else None)
        if self._volume is not None and self._frame_size:
            # 千位分隔:小靶面/裁切帧能算出七位数,不加分隔像个 bug
            sadd(_("剩余可拍 ▤"), _("{n} 张").format(
                n=f"{int(self._volume[1] / self._frame_size):,}"))
        else:
            sadd(_("剩余可拍 ▤"), "—")
        sadd(_("预计结束 ◷"),
             datetime.fromtimestamp(end_ts).strftime("%H:%M:%S")
             if end_ts else "—")
        if self._last_score is not None:
            sadd(_("帧质量 ★"), self._last_score,
                 tone="warn" if self._last_score < 60 else None)
        mer = getattr(self, "_to_meridian_s", None)
        sadd(_("中天翻转 ⇋"), _("距中天 {}").format(_hms(mer)) if mer else "—",
             tone="warn" if (mer and mer < 1800) else None)
        self.session_tbl.set_rows(srows)
        # 行数会变(帧质量那行有数据才出现),按实际行数定最小高 —— 定死高度
        # 要么切掉最后一行,要么留一条空表身;最小高 + 伸展两头都不吃亏。
        # 行数会变(帧质量那行有数据才出现)。给上下限而不是固定高:
        # 卡片矮时表格自己缩 + 内部滚,最后一行不会被裁在卡片边上。
        want = 22 + 20 * len(srows) + 4
        self.session_tbl.setMinimumHeight(66)
        self.session_tbl.setMaximumHeight(min(146, want))
        self.task_list.set_tasks(self._task_rows(), now=now_ts)

    def _task_rows(self) -> list[dict]:
        """把计划块整理成多目标任务行(目标 + 起止 + 各类帧计数)。"""
        now = time.time()
        out: list[dict] = []
        for b in self._plan:
            b0 = b1 = None
            try:
                b0 = datetime.fromisoformat(str(b.get("begin"))).timestamp()
            except (TypeError, ValueError):
                pass
            if b.get("end"):
                try:
                    b1 = datetime.fromisoformat(str(b["end"])).timestamp()
                except (TypeError, ValueError):
                    b1 = None
            span = ""
            if b0:
                span = datetime.fromtimestamp(b0).strftime("%H:%M")
                if b1:
                    span += "–" + datetime.fromtimestamp(b1).strftime("%H:%M")
            groups = list(b.get("groups") or ())
            if not groups:      # 老缓存没有分组明细时,退回"全部帧"一行
                groups = [{"frame_type": "light", "planned": b.get("planned"),
                           "done": b.get("done")}]
            out.append({
                "target": str(b.get("target") or "—"),
                "span": span, "done": int(b.get("done") or 0),
                "planned": b.get("planned"), "groups": groups,
                "active": bool(not b.get("finished") and b0
                               and (now - b0) < 12 * 3600.0),
            })
        return out



def to_rgb(arr: np.ndarray, pattern=None) -> np.ndarray:
    """CFA(BAYERPAT)原始阵列 → RGB。**必须先做,再降采样** ——
    先抽点会把 2×2 的 Bayer 相位打乱,彩色场出来是一张绿色棋盘。
    """
    if arr.ndim == 3:
        return arr
    try:
        pat = normalize_bayer(pattern)
    except Exception:                    # noqa: BLE001 - 没 pattern 就按单色
        pat = None
    if not pat:
        return arr
    try:
        return debayer_superpixel(arr, pat)
    except Exception:                    # noqa: BLE001 - 尺寸异常退回单色
        return arr


def _make_preview(arr: np.ndarray, pattern=None, *,
                  max_px: int = PREVIEW_MAX_PX,
                  params: StretchParams | None = None
                  ) -> tuple[QImage | None, float | None, np.ndarray]:
    """去马赛克 → 降采样 → 自动拉伸 → (QImage, 背景 ADU 中位, 缩略平面)。

    背景亮度取**缩略图的中位数**(原值 ADU)—— 单张统计要的是同一口径下的
    相对变化,缩略图足够;不做全幅统计,那要再扫一遍 50MB。
    缩略平面同时是帧间差分的输入:调用方存住它,下一帧就不用再下一次盘。
    ``params`` 传 None 用默认 STF;显示对话框里的自定义参数从这里进去。
    """
    rgb = to_rgb(arr, pattern)
    h, w = rgb.shape[:2]
    f = max(1, math.ceil(max(h, w) / max_px))
    thumb = np.ascontiguousarray(rgb[::f, ::f] if rgb.ndim == 2
                                 else rgb[::f, ::f, ::f])
    plane = thumb if thumb.ndim == 2 else thumb.mean(axis=2)
    bg = float(np.median(plane)) if plane.size else None
    rgb8, _stats = stretch(thumb, params or StretchParams(),
                           unit=unit_scale_for(thumb))
    img = QImage(rgb8.tobytes(), rgb8.shape[1], rgb8.shape[0],
                 rgb8.shape[1] * 3, QImage.Format.Format_RGB888)
    return (img.copy() if not img.isNull() else None), bg, plane, thumb


def _frame_stats(arr: np.ndarray, pattern, cards: dict) -> dict:
    """本帧的显示层统计(抽样自全幅,秒级完成)。

    口径写在这里,界面上也照原样标:背景 = 抽样中位;噪声 = 1.4826×MAD;
    饱和 = 达到满量程 99.9% 的像素占比(按 dtype 判 65535/255/1.0);
    动态范围 = log2((p99.99 − 背景) / 噪声),它是**本帧经验值**,不是传感器指标。
    """
    rgb = to_rgb(arr, pattern)
    plane = rgb if rgb.ndim == 2 else rgb.mean(axis=2)
    h, w = plane.shape[:2]
    step = max(1, int(max(h, w) / 700))
    s = np.asarray(plane[::step, ::step], dtype=np.float32)
    bg = float(np.median(s))
    mad = float(np.median(np.abs(s - bg))) or 1.0
    noise = 1.4826 * mad
    peak = float(np.percentile(s, 99.99))
    full = (65535.0 if plane.dtype == np.uint16 else
            255.0 if plane.dtype == np.uint8 else 1.0)
    sat = float(np.mean(s >= full * 0.999))
    stops = (math.log2(max(peak - bg, 1e-6) / max(noise, 1e-6))
             if peak > bg else 0.0)
    ph = max(8, min(h // 4, 256))
    pw = max(8, min(w // 4, 256))

    def med(patch) -> float:
        return float(np.median(patch[::step, ::step]))

    corners = [med(plane[:ph, :pw]), med(plane[:ph, -pw:]),
               med(plane[-ph:, :pw]), med(plane[-ph:, -pw:])]
    center = med(plane[h // 2 - ph // 2:h // 2 + ph // 2,
                      w // 2 - pw // 2:w // 2 + pw // 2])
    counts, _edges = np.histogram(np.clip(s, 0.0, full), bins=64,
                                  range=(0, full))
    logs = np.log1p(counts.astype(np.float64))
    hist = (logs / (logs.max() or 1.0)).tolist()
    try:
        bit = int(cards.get("BITPIX"))
    except (TypeError, ValueError):
        bit = None
    return {"bg": bg, "noise": noise, "peak": peak, "sat": sat,
            "stops": stops, "corners": corners, "center": center,
            "hist": hist, "bit": bit}


def _star_stats(arr: np.ndarray, pattern) -> dict | None:
    """视场中心的星点计数、FWHM 中位数与每颗星的位置(标注层用)。

    纯派生,失败抛给调用方显示"—"。``norm`` 里的坐标按**整幅宽/高归一化**,
    控件据此把框画到缩略图的对应位置 —— 检测跑在中心裁切上,坐标必须先
    加回裁切偏移,否则框会全部堆在左上角。
    """
    plane = arr
    if arr.ndim == 3:
        try:
            pat = normalize_bayer(pattern)
        except Exception:                # noqa: BLE001 - 没有拜耳pattern就均值
            pat = None
        plane = None
        if pat:
            # 头里带 BAYERPAT 但数据已是彩色立方体(某些固件/模式)时,
            # 超像素要 2-D CFA —— 降级成均值平面,别把异常抛给用户
            try:
                plane = green_superpixel(arr, pat)
            except Exception:            # noqa: BLE001 - 3-D 等非 CFA 输入
                plane = None
        if plane is None:
            plane = arr.mean(axis=2)
    ph, pw = plane.shape[:2]
    ch = min(STAR_CROP_PX, ph, pw)
    if min(ph, pw) < 256:
        # 背景估计按块(默认 64px)跑,整幅只有一个块时星点会把背景
        # 一起抬起来 —— 那时"0 颗"是仪器伪影不是事实,宁可不报
        return None
    y0 = (ph - ch) // 2
    x0 = (pw - ch) // 2
    crop = np.ascontiguousarray(plane[y0:y0 + ch, x0:x0 + ch])
    crop_rect = ((x0) / pw, (y0) / ph, (x0 + ch) / pw, (y0 + ch) / ph)
    stars = detect_stars(crop, max_stars=400)
    norm: list[tuple[float, float, float, float, float]] = []
    if len(stars):
        order = np.argsort(-np.asarray(stars.flux))[:80]
        for i in order:
            fw_i = float(stars.fwhm[i])
            if not math.isfinite(fw_i) or fw_i <= 0:
                continue
            norm.append(((float(stars.x[i]) + x0) / pw,
                         (float(stars.y[i]) + y0) / ph,
                         fw_i / pw, fw_i, float(stars.flux[i])))
    if not len(stars):
        return {"n": 0, "fwhm": 0.0, "crop": ch,
                "norm": [], "crop_rect": crop_rect}
    in_field = stars.select(~np.asarray(stars.edge))
    src = in_field if len(in_field) else stars
    fw = float(np.median(np.asarray(src.fwhm)))
    if not math.isfinite(fw):
        fw = 0.0
    return {"n": len(stars), "fwhm": fw, "crop": ch,
            "norm": norm, "crop_rect": crop_rect}


def _hms(seconds: float) -> str:
    """秒 → HH:MM:SS。仪表盘所有时间读数统一到秒。"""
    s = max(0, int(round(float(seconds))))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _now_hms() -> str:
    import datetime as _dt
    return _dt.datetime.now().strftime("%H:%M:%S")


def _now() -> float:
    return time.time()
