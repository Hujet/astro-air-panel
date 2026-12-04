"""设备参数页:把 ASIAIR 侧能**从文件里读出**的设置聚成一页。

**口径只有一个:每条读数标注来源。** SMB 侧拿不到 ASIAIR 的系统设置界面,
这里聚合的是三类真实文件:

* 最新一帧的 FITS 头 —— 相机、增益、bin、温度、焦距、像元;
* PHD2 日志头 —— 导星相机、导星增益、像元尺度、导星曝光、赤道仪与速率;
* Autorun 日志的最近会话 —— 计划号、各目标的曝光/帧数/滤镜。

拿不到就写 "—",并在来源列说明"没在日志里"。**不编数**:用户要拿这一页
对参数,一个看起来很正常的错数字比缺一个数字危险得多。
"""
from __future__ import annotations

import time
from datetime import datetime

from PySide6.QtWidgets import QWidget

from astro_smb.i18n import N_, gettext as _
from astro_smb_app import settings
from astro_smb_app.livemon import read_head, read_tail
from astro_smb_qt import widgets as W
from astro_smb_qt.pages.base import Page, PageHeader, page_layout
from astro_smb_qt.workers import CancelToken, with_client

#: 读头用:2 个 2880 字节的 FITS 块足够放下全部卡片
_HEADER_BYTES = 2880 * 3


class SetupPage(Page):
    TITLE = N_("设备参数")
    SUBTITLE = N_("从 FITS 头 · PHD2 日志 · Autorun 日志聚合;每条标注来源")

    def __init__(self, shell):
        super().__init__(shell)
        self._busy = False
        self._data: dict = {}
        self._cancel = CancelToken()
        self._build()

    # ------------------------------------------------------------ 界面

    def _build(self) -> None:
        root = page_layout(self)
        self.header = PageHeader(_(self.TITLE), _(self.SUBTITLE))
        self.header.add_action(W.button(_("刷新"), icon="refresh",
                                        on_click=self.refresh))
        root.addWidget(self.header)

        row = W.hbox(body := QWidget(), gap="card")
        self.cards: list[W.Card] = [
            self._cam_card(), self._guide_card(), self._shoot_card()]
        for i, card in enumerate(self.cards):
            row.addWidget(card, 1)
        root.addWidget(body, 1)

        self._empty = W.EmptyState(
            _("未连接任何设备"),
            _("连上设备后,这里会从帧头与日志把当前的拍摄参数聚成一页。"),
            action=_("扫描本网段"), on_action=lambda: self.shell.select_page("scan"))
        root.addWidget(self._empty, 1)
        W.show_if(self._empty, False)
        self._body = body
        W.show_if(body, False)

    def _cam_card(self) -> W.Card:
        card = W.Card(_("主相机"), _("来源:最新一帧的 FITS 头"))
        col = card.body
        self.c_camera = W.MetricRow(_("相机"), "—")
        self.c_sensor = W.MetricRow(_("传感器"), "—")
        self.c_gain = W.MetricRow(_("增益 / Bin"), "—", mono=True)
        self.c_temp = W.MetricRow(_("传感器温度"), "—", mono=True)
        self.c_optics = W.MetricRow(_("焦距 / 像元"), "—", mono=True)
        self.c_frame = W.MetricRow(_("参数帧"), "—")
        for r in (self.c_camera, self.c_sensor, self.c_gain, self.c_temp,
                  self.c_optics, self.c_frame):
            col.addWidget(r)
        col.addStretch(1)
        return card

    def _guide_card(self) -> W.Card:
        card = W.Card(_("导星"), _("来源:PHD2 日志头(设备行)"))
        col = card.body
        self.g_cam = W.MetricRow(_("导星相机"), "—")
        self.g_gain = W.MetricRow(_("导星增益"), "—", mono=True)
        self.g_scale = W.MetricRow(_("像元尺度"), "—", mono=True)
        self.g_exp = W.MetricRow(_("导星曝光"), "—", mono=True)
        self.g_mount = W.MetricRow(_("赤道仪"), "—")
        self.g_rate = W.MetricRow(_("导星速率"), "—", mono=True)
        for r in (self.g_cam, self.g_gain, self.g_scale, self.g_exp,
                  self.g_mount, self.g_rate):
            col.addWidget(r)
        col.addStretch(1)
        return card

    def _shoot_card(self) -> W.Card:
        card = W.Card(_("拍摄计划"), _("来源:Autorun 日志的最近会话"))
        col = card.body
        self.s_plan = W.MetricRow(_("计划号"), "—", mono=True)
        col.addWidget(self.s_plan)
        self.s_tbl = W.DataTable(["*", "*", "*"],
                                 header=[_("目标"), _("曝光"), _("已拍/计划")])
        col.addWidget(self.s_tbl, 1)
        self.s_time = W.label("", role="faint", wrap=True)
        col.addWidget(self.s_time)
        return card

    # ------------------------------------------------------------ 取数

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
                out: dict = {"header": {}, "tail_head": "", "blocks": [],
                             "plan_no": None}
                # -- 最新一帧的帧头:与仪表盘同一套候选目录 ----------------
                cands: list[str] = []
                target = str(settings.get(settings.KEY_SESSION_TARGET) or "")
                if target:
                    cands.append(f"Plan\\Light\\{target}")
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
                    need = min(latest.size, _HEADER_BYTES)
                    raw = c.read_bytes(share, f"{sub}\\{latest.name}",
                                       0, need)
                    from astro_smb.fitshdr import parse_fits_header
                    hdr = parse_fits_header(raw)
                    out["header"] = dict(hdr.cards or {})
                    out["frame_name"] = latest.name
                    out["frame_time"] = latest.mtime
                    break
                # -- PHD2 头(设备行都在文件开头)-------------------------
                try:
                    logs = [e for e in c.listdir(share, "log")
                            if e.name.startswith("PHD2_GuideLog_")
                            and "_CHN" not in e.name and not e.is_dir]
                except Exception:            # noqa: BLE001
                    logs = []
                if logs:
                    e = max(logs, key=lambda x: x.mtime)
                    out["tail_head"] = read_head(c, share, f"log\\{e.name}",
                                                 e.size)
                # -- Autorun 最近会话的目标块 -----------------------------
                try:
                    auts = [e for e in c.listdir(share, "log")
                            if e.name.startswith("Autorun_Log_")
                            and not e.is_dir]
                except Exception:            # noqa: BLE001
                    auts = []
                if auts:
                    e = max(auts, key=lambda x: x.mtime)
                    from astro_smb.autorunlog import parse_autorun_log
                    from astro_smb_app.livemon import plan_summary
                    text = read_tail(c, share, f"log\\{e.name}", e.size,
                                     limit=256 * 1024)
                    log = parse_autorun_log(text, e.name)
                    ps = plan_summary(log)
                    if ps is not None:
                        out["blocks"] = [b.as_dict() for b in ps.blocks]
                        out["plan_no"] = ps.plan_no
                return out
            return with_client(factory, probe)

        self.shell.bg.run(work, on_done=self._apply, on_error=self._fail)

    # ------------------------------------------------------------ 应用

    @staticmethod
    def _fnum(v) -> float | None:
        try:
            return float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def _apply(self, data: dict) -> None:
        # **数据到了必须把内容区亮出来** —— 之前刷新失败/成功都不切空态,
        # 页面永远停在"未连接任何设备"(审计实证,与 history.py 同病)
        self._busy = False
        self._data = data or {}
        W.show_if(self._body, True)
        W.show_if(self._empty, False)
        cards = self._data.get("header") or {}
        # -- 主相机 ---------------------------------------------------
        self.c_camera.set_value(str(cards.get("INSTRUME") or "—"))
        bits = []
        if cards.get("BITPIX"):
            bits.append(f"{cards['BITPIX']}-bit")
        if cards.get("XBINNING"):
            bits.append(f"Bin {cards['XBINNING']}×")
        if cards.get("NAXIS1") and cards.get("NAXIS2"):
            bits.append(f"{cards['NAXIS1']}×{cards['NAXIS2']}")
        self.c_sensor.set_value(" · ".join(bits) or "—")
        g = self._fnum(cards.get("GAIN"))
        self.c_gain.set_value(
            _("Gain {g} · Bin {b}×").format(
                g=g if g is not None else "—",
                b=cards.get("XBINNING") or "—") if (g is not None or
                                                    cards.get("XBINNING"))
            else "—")
        temp = self._fnum(cards.get("CCD-TEMP"))
        self.c_temp.set_value(_("{:.1f} °C").format(temp)
                              if temp is not None else "—")
        foc = self._fnum(cards.get("FOCALLEN"))
        px = self._fnum(cards.get("XPIXSZ"))
        self.c_optics.set_value(
            _("{f:.0f}mm · {x:.2f}µm").format(f=foc, x=px)
            if foc and px else "—")
        name = self._data.get("frame_name")
        self.c_frame.set_value(str(name) if name else "—")
        # -- 导星(PHD2 头)-------------------------------------------
        head = self._data.get("tail_head") or ""
        import re
        m = re.search(r"^Camera = ([^,]*), gain = (\d+)", head, re.M)
        self.g_cam.set_value(m.group(1).strip() if m else "—")
        self.g_gain.set_value(m.group(2) if m else "—")
        m = re.search(r"Pixel scale = ([\d.]+) arc-sec/px", head)
        self.g_scale.set_value(_("{v}″/px").format(v=m.group(1)) if m else "—")
        m = re.search(r"^Exposure = (\d+) ms", head, re.M)
        self.g_exp.set_value(_("{v} ms").format(v=m.group(1)) if m else "—")
        mount = (str(settings.get(settings.KEY_MOUNT_NAME) or "").strip()
                 or None)
        m = re.search(
            r"^Mount = ([^,]*), xAngle = [\d.eE+-]+, xRate = ([\d.eE+-]+), "
            r"yAngle = [\d.eE+-]+, yRate = ([\d.eE+-]+)", head, re.M)
        if mount:
            self.g_mount.set_value(mount)
        elif m:
            self.g_mount.set_value(m.group(1).strip())
        else:
            self.g_mount.set_value("—")
        if m:
            self.g_rate.set_value(
                "RA {x:.2f} · DEC {y:.2f}".format(
                    x=float(m.group(2)), y=float(m.group(3))))
        else:
            self.g_rate.set_value("—")
        # -- 拍摄计划 --------------------------------------------------
        self.s_plan.set_value(str(self._data.get("plan_no") or "—"))
        rows = []
        for b in self._data.get("blocks") or []:
            ex = b.get("exposure_s")
            done, plan = int(b.get("done") or 0), int(b.get("planned") or 0)
            rows.append({"key": str(len(rows)), "cells": [
                W.cell(str(b.get("target") or "—")),
                W.cell(_("{:g}s").format(float(ex)) if ex else "—"),
                W.cell(f"{done}/{plan}" if plan else str(done))]})
        self.s_tbl.set_rows(rows)
        ts = self._data.get("frame_time")
        self.s_time.setText(
            _("读取于 {t}").format(
                t=datetime.now().strftime("%H:%M"))
            + (f" · 帧时刻 {datetime.fromtimestamp(float(ts)).strftime('%m-%d %H:%M')}"
               if ts else ""))

    def _fail(self, exc: BaseException) -> None:
        self._busy = False
        self.report(exc, _("读取设备参数"))
