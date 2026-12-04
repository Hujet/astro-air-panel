"""历史曲线页:把**跨夜积累**的读数画成时间轴,看趋势不看单点。

数据全部来自 ``LogStore.summaries``(缓存优先,零额外读盘):

* 导星 RMS —— 每个 PHD2 段一个点,整夜/整月的变化一眼可见;
* 极轴误差 —— ASIAIR 自己报告的对齐结果(各会话最后一条);
* 对焦位置 —— 每个目标块的最后一次 AutoFocus 落点;
* 每夜总曝光 —— 各夜已拍帧 × 曝光的合计。

曲线上每根柱/每个点都可悬停读数;数据不够时明说,不画空轴。
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPen
from PySide6.QtWidgets import QWidget

from astro_smb.i18n import N_, gettext as _
from astro_smb_qt import theme
from astro_smb_qt import widgets as W
from astro_smb_qt.pages.base import Page, PageHeader, page_layout
from astro_smb_qt.widgets import _dash
from astro_smb_qt.workers import CancelToken, with_client


class HistoryCurve(W.Canvas):
    """带悬停读数的折线时间轴。x 是等距样本,调用方把标签传进来。"""

    def __init__(self, height: int = 130, parent=None):
        super().__init__(0, parent)
        self.setMinimumHeight(height)
        self.setSizePolicy(W.QSizePolicy.Policy.Expanding,
                           W.QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self._values: list[float] = []
        self._labels: list[str] = []
        self._unit = ""
        self._hover: int | None = None
        self._limit: float | None = None

    def set_series(self, values, labels, *, unit: str = "",
                   limit: float | None = None) -> None:
        self._values = [float(v) for v in (values or ()) if v is not None]
        self._labels = [str(s) for s in (labels or ())][:len(self._values)]
        self._unit = unit
        self._limit = limit
        self.update()

    def leaveEvent(self, ev):  # noqa: N802 - Qt 命名
        self._hover = None
        self.update()
        super().leaveEvent(ev)

    def mouseMoveEvent(self, ev):  # noqa: N802 - Qt 命名
        if not self._values:
            return
        n = len(self._values)
        w = float(self.width())
        idx = int((ev.position().x() - 30.0) / max(1.0, w - 40.0) * n)
        idx = max(0, min(n - 1, idx))
        if idx != self._hover:
            self._hover = idx
            self.update()

    def paint(self, p, w, h) -> None:
        self.fill_bg(p, w, h, 0)
        if not self._values:
            self.text_at(p, 6.0, h / 2.0 - 6.0, _("日志里还没有数据"),
                         color=theme.Q.TEXT_FAINT)
            return
        vals = self._values[-120:]
        lo, hi = min(vals), max(vals)
        if self._limit is not None:
            hi = max(hi, self._limit)
        span = max(1e-9, hi - lo)
        pad_l, pad_r, pad_t, pad_b = 34.0, 8.0, 12.0, 18.0
        n = len(vals)
        step = (w - pad_l - pad_r) / max(1, n - 1)

        def xy(i: int, v: float):
            return (pad_l + i * step,
                    pad_t + (1.0 - (v - lo) / span) * (h - pad_t - pad_b))

        # 达标参考线
        if self._limit is not None:
            p.setPen(_dash(theme.Q.ACCENT_DIM))   # _dash 返回现成的 QPen
            _ix, y = xy(0, self._limit)
            p.drawLine(QPointF(pad_l, y), QPointF(w - pad_r, y))
        # 折线 + 采样点
        p.setPen(QPen(theme.Q.CHART_A, 1.4, Qt.SolidLine, Qt.RoundCap))
        prev = None
        for i, v in enumerate(vals):
            pt = QPointF(*xy(i, v))
            if prev is not None:
                p.drawLine(prev, pt)
            prev = pt
        p.setPen(Qt.NoPen)
        for i, v in enumerate(vals):
            p.setBrush(theme.Q.CHART_A if i != self._hover else theme.Q.ACCENT)
            pt = QPointF(*xy(i, v))
            p.drawEllipse(pt, 2.2, 2.2)
        # 悬停读数
        i = self._hover if self._hover is not None and self._hover < n \
            else n - 1
        label = self._labels[i] if i < len(self._labels) else f"#{i + 1}"
        self.text_at(p, pad_l, 0.0, label, color=theme.Q.TEXT_DIM,
                     size=theme.Font.TINY, maxw=w - pad_l - pad_r)
        self.text_at(p, w - pad_r, 0.0,
                     _("{v:.2f}{u}").format(v=vals[i], u=self._unit),
                     color=theme.Q.TEXT, size=theme.Font.TINY,
                     bold=(i == self._hover), align_right=True)
        # y 范围角标
        self.text_at(p, pad_l, h - 14.0, _("{v:.2f}{u}").format(
            v=lo, u=self._unit), color=theme.Q.TEXT_FAINT,
            size=theme.Font.TINY)
        self.text_at(p, w - pad_r, h - 14.0, _("{v:.2f}{u}").format(
            v=hi, u=self._unit), color=theme.Q.TEXT_FAINT,
            size=theme.Font.TINY, align_right=True)


class HistoryPage(Page):
    TITLE = N_("历史曲线")
    SUBTITLE = N_("导星 RMS · 极轴 · 对焦 · 每夜曝光,跨夜看趋势")

    def __init__(self, shell):
        super().__init__(shell)
        self._busy = False
        self._data = None
        self._cancel = CancelToken()
        self._build()

    def _build(self) -> None:
        root = page_layout(self)
        self.header = PageHeader(_(self.TITLE), _(self.SUBTITLE))
        self.header.add_action(W.button(_("刷新"), icon="refresh",
                                        on_click=self.refresh))
        root.addWidget(self.header)

        self._body = QWidget()
        col = W.vbox(self._body, gap="card")
        cards = (
            (_("导星 RMS · 每段"), "rms", _("″"), 1.20),
            (_("极轴误差 · 每次对齐"), "polar", _("′"), None),
            (_("对焦位置 · 每目标块"), "af", _("格"), None),
            (_("每夜总曝光"), "night", _("分"), None),
        )
        self._curves: dict[str, HistoryCurve] = {}
        row = None
        for i, (title, key, unit, limit) in enumerate(cards):
            if i % 2 == 0:
                row = W.hbox(gap="card")
                col.addLayout(row, 1)
            card = W.Card(title)
            curve = HistoryCurve(height=150)
            card.add(curve, 1)
            self._curves[key] = curve
            row.addWidget(card, 1)
        root.addWidget(self._body, 1)

        self._empty = W.EmptyState(
            _("未连接任何设备"),
            _("连上设备后,这里会把跨夜的日志读数画成趋势曲线。"),
            action=_("扫描本网段"), on_action=lambda: self.shell.select_page("scan"))
        root.addWidget(self._empty, 1)
        W.show_if(self._empty, False)
        W.show_if(self._body, False)

    def on_theme(self) -> None:
        """切配色:曲线颜色都是 paint 时现取的,update() 一遍就够。"""
        for curve in self._curves.values():
            curve.update()

    def on_show(self) -> None:
        self.refresh()

    def on_connected(self, shares: list[str]) -> None:
        self.refresh()

    def _connected(self) -> bool:
        conn = self.shell.conn
        return bool(conn.get("host")) and conn.get("kind") != ""

    def refresh(self) -> None:
        factory = self.shell.client_factory
        if self._busy or factory is None or not self._connected():
            W.show_if(self._body, self._connected())
            W.show_if(self._empty, not self._connected())
            return
        self._busy = True
        share = (self.shell.shares or [""])[0]
        if not share:
            self._busy = False
            return
        cancel = self._cancel

        def work():
            def probe(c):
                return self.shell.logstore.summaries(
                    c, cancel.event, parse_missing=False)
            return with_client(factory, probe)

        self.shell.bg.run(work, on_done=self._apply, on_error=self._fail)

    def _apply(self, summary) -> None:
        self._busy = False
        self._data = summary
        W.show_if(self._body, True)
        W.show_if(self._empty, False)
        sections = list(getattr(summary, "phd2_sections", None) or [])
        plans = list(getattr(summary, "plan_summaries", None) or [])
        nights = list(getattr(summary, "nights", None) or [])
        # -- 导星 RMS:每段一点,时间做标签 -------------------------
        vals, labels = [], []
        for sec in sections:
            tot = (sec.get("rms") or {}).get("rms_total")
            if tot is not None:
                vals.append(float(tot))
                labels.append(str(sec.get("begins") or "")[5:16])
        self._curves["rms"].set_series(vals, labels, unit="″", limit=1.20)
        # -- 极轴:每个 Autorun 日志会话的最后一条对齐记录 ------------
        vals, labels = [], []
        for ps in plans:
            pa = getattr(ps, "polar", None) or {}
            if pa.get("total_arcmin") is not None:
                vals.append(float(pa["total_arcmin"]))
                labels.append(str(pa.get("time") or "")[5:16])
        self._curves["polar"].set_series(vals, labels, unit="′")
        # -- 对焦位置:每个目标块的最后一次 AutoFocus -----------------
        vals, labels = [], []
        for ps in plans:
            for b in getattr(ps, "blocks", None) or []:
                pos = getattr(b, "af_position", None)
                if pos is not None:
                    vals.append(float(pos))
                    labels.append(str(getattr(b, "begin", "") or "")[5:16])
        self._curves["af"].set_series(vals, labels)
        # -- 每夜总曝光:目标块的 已拍帧 × 曝光 求和 ----------------------
        from astro_smb.autorunlog import parse_exposure_seconds
        vals, labels = [], []
        for night in nights:
            total = 0.0
            for run in getattr(night, "runs", None) or []:
                for b in getattr(run, "blocks", None) or []:
                    # 目标块的曝光在 light 组上;帧数是全组合计
                    done = int(getattr(b, "total_frames", 0) or 0)
                    ex = 0.0
                    for g in getattr(b, "groups", None) or []:
                        if (g.frame_type or "light") == "light" and g.exposure:
                            sec = parse_exposure_seconds(g.exposure)
                            if sec:
                                ex = sec
                                break
                    if ex > 0 and done:
                        total += ex * done
            if total > 0:
                vals.append(total / 60.0)
                labels.append(str(getattr(night, "date", "")))
        self._curves["night"].set_series(vals, labels, unit="min")

    def _fail(self, exc: BaseException) -> None:
        self._busy = False
        # 失败也要把内容区亮出来:停在"未连接"空态等于页面卡死(审计实证)
        W.show_if(self._body, True)
        W.show_if(self._empty, False)
        self.shell.notice(_("历史曲线读取失败: {0}").format(exc))
