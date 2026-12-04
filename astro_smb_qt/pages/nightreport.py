"""一夜观测总结(夜报):把一晚上的结果压成一张**可直接发朋友圈的卡**。

数据全部来自设备侧的真实文件,口径与仪表盘一致:

* 目标 / 计划帧数 / 曝光 / 起止时间 ← Autorun 日志摘要(`LogStore.summaries`);
* 导星 RMS ← PHD2 段统计;
* 主图与 FWHM ← 当前目录里最新的一帧(降采样 + 自动拉伸 + 中心星点统计);
* 月面 / 地点 ← 恒星时推算与站点设置。

**导出图片是重新画一张 1080×1350 的卡**,不是把屏幕上的小卡放大 ——
放大屏幕抓图在 4:5 下会糊,而这张图是要发出去的。
"""
from __future__ import annotations

import math
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QFileDialog, QWidget

from astro_smb import astro
from astro_smb.fitshdr import parse_fits_header
from astro_smb.fitsimage import (
    StretchParams, debayer_superpixel, decode_pixels, geometry_from_header,
    normalize_bayer, stretch, unit_scale_for,
)
from astro_smb.i18n import N_, gettext as _
from astro_smb.stars import detect_stars, green_superpixel
from astro_smb.util import human_size
from astro_smb_app import settings
from astro_smb_app.logstore import load_site


def load_mount_name() -> str | None:
    return settings.get(settings.KEY_MOUNT_NAME)
from astro_smb_app.livemon import parse_guide_tail, read_head, read_tail
from astro_smb_qt import widgets as W
from astro_smb_qt.pages.base import Page, PageHeader, page_layout
from astro_smb_qt.workers import CancelToken, with_client

#: 主图缩略图最长边(卡上 968×544,2 倍余量即可)
THUMB_PX = 1100
#: 读帧上限。超过就只用日志数据出卡,不为了发一张图去下 200MB
FRAME_MAX = 160 * 1024 * 1024
#: 星点统计的中心裁切
CROP_PX = 1024


class NightReportPage(Page):
    TITLE = N_("一夜观测总结")
    SUBTITLE = N_("一张图讲完:拍了什么 · 拍了多久 · 导得多稳 · 星点多实")

    def __init__(self, shell):
        super().__init__(shell)
        self._data: dict = {}
        self._busy = False
        self._end: str | None = None
        self._cancel = CancelToken()
        self._build()

    # ------------------------------------------------------------ 界面

    def _build(self) -> None:
        root = page_layout(self)
        self.header = PageHeader(_(self.TITLE), _(self.SUBTITLE))
        self.header.add_action(W.button(_("刷新"), icon="refresh",
                                        on_click=self.refresh))
        root.addWidget(self.header)

        body = QWidget()
        row = W.hbox(body, gap="card")
        # 左:分享卡本体(16:9,与导出图同一套版式),垂直居中
        self.card = W.NightCard(880, 495)
        wrap = QWidget()
        wcol = W.vbox(wrap, gap="none")
        wcol.addStretch(1)
        wcol.addWidget(self.card, 0)
        wcol.addStretch(1)
        row.addWidget(wrap, 0)

        # 右:一列操作与出处 —— 只留结论,解释性长句全部删掉
        side = W.Card(_("导出"))
        side.add(W.button(_("导出 PNG · 2560 × 1440"), kind="primary",
                          on_click=self._export_image))
        side.add(W.label(_("16:9,长边 2560"), role="faint"))
        side.add(W.Divider())
        self.f_target = W.MetricRow(_("目标"), "—")
        self.f_span = W.MetricRow(_("时段"), "—")
        self.f_frames = W.MetricRow(_("帧数"), "—")
        self.f_guide = W.MetricRow(_("导星"), "—", mono=True)
        self.f_polar = W.MetricRow(_("极轴误差"), "—", mono=True)
        self.f_camera = W.MetricRow(_("主相机"), "—")
        self.f_mount = W.MetricRow(_("赤道仪"), "—")
        self.f_image = W.MetricRow(_("主图"), "—")
        for r in (self.f_target, self.f_span, self.f_frames,
                  self.f_guide, self.f_polar, self.f_camera, self.f_mount,
                  self.f_image):
            side.add(r)
        side.add_stretch(1)
        side.add(W.label(_("数据:Autorun 日志 · PHD2 日志 · 最新一帧"),
                         role="faint", wrap=True))
        row.addWidget(side, 1)
        root.addWidget(body, 1)

        self._empty = W.EmptyState(
            _("未连接任何设备"),
            _("连上设备后,这里会用当晚的日志与最新一帧生成总结卡。"),
            action=_("扫描本网段"), on_action=lambda: self.shell.select_page("scan"))
        root.addWidget(self._empty, 1)
        W.show_if(self._empty, False)
        W.show_if(body, False)
        self._body = body
        self._apply_live()

    def on_show(self) -> None:
        self.refresh()

    def on_connected(self, shares: list[str]) -> None:
        self.refresh()

    # ------------------------------------------------------------ 取数

    def refresh(self) -> None:
        factory = self.shell.client_factory
        if self._busy or factory is None or not self._connected():
            self._apply_live()
            return
        self._busy = True
        share = (self.shell.shares or [""])[0]
        if not share:
            self._busy = False
            return
        cancel = self._cancel

        def work():
            def probe(c):
                out: dict = {"summary": None, "frame": None, "tail": None}
                try:
                    out["summary"] = self.shell.logstore.summaries(
                        c, cancel.event, parse_missing=False)
                except Exception:            # noqa: BLE001 - 没有日志也能出卡
                    out["summary"] = None
                try:
                    logs = [e for e in c.listdir(share, "log")
                            if e.name.startswith("PHD2_GuideLog_")
                            and "_CHN" not in e.name and not e.is_dir]
                except Exception:            # noqa: BLE001
                    logs = []
                if logs:
                    e = max(logs, key=lambda x: x.mtime)
                    path = f"log\\{e.name}"
                    out["tail"] = parse_guide_tail(
                        read_tail(c, share, path, e.size),
                        read_head(c, share, path, e.size))
                out["frame"] = _read_latest(c, share)
                return out
            return with_client(factory, probe)

        self.shell.bg.run(work, on_done=self._apply,
                          on_error=self._fail)

    def _apply(self, data: dict) -> None:
        self._busy = False
        self._data = data or {}
        self.card.set_data(self._card_data())
        self._apply_live()
        self._write_facts()

    def _fail(self, exc: BaseException) -> None:
        # self.summary 这个控件不存在(审计抓到):点刷新遇到错误就
        # AttributeError,页面从此卡死。改走标准通知 + 状态复位。
        self._busy = False
        self.shell.notice(_("一夜总结读取失败:{0}").format(exc))
        self._apply_live()

    def _connected(self) -> bool:
        conn = self.shell.conn
        return bool(conn.get("host")) and conn.get("kind") != ""

    def _apply_live(self) -> None:
        conn = self._connected()
        W.show_if(self._empty, not conn)
        W.show_if(self._body, conn)

    # ------------------------------------------------------------ 组卡

    def _card_data(self) -> dict:
        summary = (self._data or {}).get("summary")
        frame = (self._data or {}).get("frame") or {}
        blocks: list = []
        sections: list = []
        for ps in getattr(summary, "plan_summaries", None) or []:
            blocks.extend(ps.blocks)
            self._end = ps.session_end
        for sec in getattr(summary, "phd2_sections", None) or []:
            sections.append(sec)
        target = ""
        for b in reversed(blocks):
            if b.target:
                target = b.target
                break
        if not target and frame.get("target"):
            target = str(frame["target"])
        # -- 总曝光 / 帧数:计划块已拍帧 × 曝光,拿不到就用帧目录计数 --
        total_s = 0.0
        done = planned = 0
        begin = ""
        for b in blocks:
            if b.exposure_s and b.done:
                total_s += float(b.exposure_s) * int(b.done)
            done += int(b.done or 0)
            planned += int(b.planned or 0)
            if b.begin and not begin:
                try:
                    begin = datetime.fromisoformat(str(b.begin)).strftime("%H:%M")
                except ValueError:
                    begin = str(b.begin)[11:16]
        if not total_s and frame.get("exposure") and frame.get("count"):
            total_s = float(frame["exposure"]) * int(frame["count"])
            done = int(frame["count"])
            planned = planned or 0
        # -- 导星:最后一段(或最好的一段)-----------------------
        rms_txt = "—"
        for sec in reversed(sections):
            r = sec.get("rms") or {}
            if r.get("rms_total") is not None:
                rms_txt = f"{float(r['rms_total']):.2f}″"
                break
        tail = (self._data or {}).get("tail")
        # -- 极轴:优先 ASIAIR 自己报告的对齐结果,退化到导星漂移反解 ----
        polar_txt = "—"
        polar_lbl = _("极轴误差")
        for ps in getattr(summary, "plan_summaries", None) or []:
            pa = getattr(ps, "polar", None) or {}
            if pa.get("total_arcmin") is not None:
                polar_txt = _arcmin_dms(float(pa["total_arcmin"]))
                break
        if polar_txt == "—":
            arcmin = _polar_arcmin(tail)
            if arcmin is not None:
                polar_txt = _arcmin_dms(arcmin)
                polar_lbl = _("极轴误差(反解)")
        illum, age = astro.moon_phase(time.time())
        fwhm = frame.get("fwhm")
        kpis = [
            (_("总曝光"), _hm(total_s) if total_s > 0 else "—"),
            (_("导星 RMS"), rms_txt),
            (polar_lbl, polar_txt),
            (_("帧数"), f"{done}/{planned}" if planned else str(done)),
            (_("最佳 FWHM"), f"{fwhm:.2f} px" if fwhm else "—"),
            (_("相机温度"),
             _("{:.1f} °C").format(float(frame["temp"]))
             if frame.get("temp") is not None else "—"),
        ]
        site = load_site()
        lat, lon = site.get("lat"), site.get("lon")
        meta_bits = []
        device = self.shell.conn.get("server_name") or self.shell.conn.get("host")
        if device:
            meta_bits.append(str(device))
        # 主相机 / 导星赤道仪(用户验收:总结卡要报设备)
        if frame.get("camera"):
            meta_bits.append(str(frame["camera"]))
        gm = (str(load_mount_name() or "").strip()
              or (getattr(tail, "mount", None) if tail else None))
        if gm:
            meta_bits.append(_("赤道仪 {m}").format(m=str(gm)))
        if lat is not None and lon is not None:
            meta_bits.append(_("站点 {lat:.2f}°, {lon:.2f}°").format(
                lat=float(lat), lon=float(lon)))
        meta_bits.append(_("月面 {:.0f}%").format(illum * 100))
        sub_bits = []
        if frame.get("date"):
            sub_bits.append(str(frame["date"]))
        span = _span(begin, getattr(self, "_end", None))
        if span:
            sub_bits.append(span)
        if frame.get("camera"):
            sub_bits.append(str(frame["camera"]))
        # -- 天体坐标 / 视场 / 旋转(帧头优先)-----------------------
        ra = frame.get("ra")
        dec = frame.get("dec")
        coords = ""
        if ra is not None and dec is not None:
            coords = "RA {} · DEC {}".format(astro.format_ra(float(ra)),
                                            astro.format_dec(float(dec)))
        angle = frame.get("angle")
        for b in reversed(blocks):
            if b.solve_angle is not None:
                angle = b.solve_angle
                break
        # 拍摄参数(单张/增益/温度/滤镜)—— 简短一行,不抢图表
        shoot_bits = []
        if frame.get("exposure"):
            shoot_bits.append(_("{:g}s").format(float(frame["exposure"])))
        if frame.get("gain") is not None:
            shoot_bits.append(_("Gain {:.0f}").format(float(frame["gain"])))
        if frame.get("temp") is not None:
            shoot_bits.append(_("{:.1f} °C").format(float(frame["temp"])))
        if frame.get("filter"):
            shoot_bits.append(str(frame["filter"]))
        if frame.get("focal"):
            shoot_bits.append(_("{:.0f}mm").format(float(frame["focal"])))
        fov_bits = []
        fov = frame.get("fov")
        if fov:
            fov_bits.append(_("视场 {:.2f}°×{:.2f}°").format(
                float(fov[0]), float(fov[1])))
        scale = frame.get("scale")
        if scale:
            fov_bits.append(_("{:.2f}″/px").format(float(scale)))
        if angle is not None:
            fov_bits.append(_("旋转 {:.1f}°").format(float(angle)))
        # -- 导星 / 导星星点(HFD)小曲线 ----------------------------
        series = _series((self._data or {}).get("tail"))
        return {
            "target": target or _("未选择目标"),
            "sub": " · ".join(sub_bits),
            "image": frame.get("image"),
            "kpis": kpis,
            "meta": " · ".join(meta_bits),
            "coords": coords,
            "fov": " · ".join(fov_bits),
            "shoot": " · ".join(shoot_bits),
            "series": series,
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }

    def _write_facts(self) -> None:
        card = self._card_data()
        kpis = dict(card.get("kpis") or [])
        frame = (self._data or {}).get("frame") or {}
        tail = (self._data or {}).get("tail")
        self.f_target.set_value(card.get("target") or "—")
        self.f_span.set_value(card.get("sub") or "—")
        self.f_frames.set_value(kpis.get(_("帧数"), "—"))
        self.f_guide.set_value(kpis.get(_("导星 RMS"), "—"))
        self.f_polar.set_value(kpis.get(_("极轴误差(反解)"),
                                         kpis.get(_("极轴误差"), "—")))
        name = frame.get("name")
        self.f_image.set_value(
            _("{name} · {size}").format(
                name=name, size=human_size(frame.get("size") or 0))
            if name else "—")
        self.f_camera.set_value(str(frame.get("camera") or "—"))
        self.f_mount.set_value(
            str(getattr(tail, "mount", None) or "—") if tail else "—")

    # ------------------------------------------------------------ 导出

    def _export_image(self) -> None:
        default = str(Path.home() / "Pictures" /
                      f"astro-night-{datetime.now():%Y%m%d-%H%M}.png")
        path, _sel = QFileDialog.getSaveFileName(
            self, _("导出夜报图片"), default, _("PNG 图片 (*.png)"))
        if not path:
            return
        # 2560×1440(标准 2K):导出是**重新绘制**,不是放大页内预览
        card = W.NightCard(2560, 1440)
        card.set_data(self._card_data())
        image = QImage(2560, 1440, QImage.Format.Format_RGB32)
        image.fill(0)
        card.render(image)          # QPaintDevice 重载:按 card 自身尺寸画到 0,0
        ok = image.save(path, "PNG")
        card.deleteLater()
        self.shell.notice(
            _("已导出 {}").format(path) if ok else _("导出失败"))


# ---------------------------------------------------------------- 数据

def _read_latest(client, share: str) -> dict:
    """当前最活跃帧目录里的最新一帧:缩略图 + 中心星点统计。"""
    dirs: list[tuple[str, float]] = []
    for root in ("Plan\\Light", "Autorun"):
        try:
            for e in client.listdir(share, root):
                if e.is_dir:
                    dirs.append((f"{root}\\{e.name}", e.mtime))
        except Exception:                # noqa: BLE001
            pass
    if not dirs:
        return {}
    dirs.sort(key=lambda p: p[1], reverse=True)
    out: dict = {}
    for sub, _mt in dirs[:2]:
        try:
            entries = [e for e in client.listdir(share, sub)
                       if not e.is_dir and e.size > 0]
        except Exception:                # noqa: BLE001
            continue
        if not entries:
            continue
        latest = max(entries, key=lambda e: e.mtime)
        out.update(count=len(entries), name=latest.name, size=latest.size,
                   date=datetime.fromtimestamp(latest.mtime).strftime("%Y-%m-%d"))
        if latest.size > FRAME_MAX:
            return out
        try:
            raw = client.read_bytes(share, f"{sub}\\{latest.name}", 0,
                                    latest.size)
            hdr = parse_fits_header(raw[:2880 * 2])
            arr = decode_pixels(raw, geometry_from_header(hdr))
        except Exception:                # noqa: BLE001 - 没图也要出卡
            return out
        cards = hdr.cards
        out["ra"] = _num(cards.get("RA"))
        out["dec"] = _num(cards.get("DEC"))
        out["angle"] = _num(cards.get("ANGLE") or cards.get("ROTATANG"))
        foc = _num(cards.get("FOCALLEN"))
        xpix = _num(cards.get("XPIXSZ"))
        binv = _num(cards.get("XBINNING")) or 1.0
        if foc and xpix:
            scale = 206.265 * xpix * binv / foc
            out["scale"] = scale
            h_px, w_px = arr.shape[:2]
            out["fov"] = (scale * w_px / 3600.0, scale * h_px / 3600.0)
        out["exposure"] = _num(cards.get("EXPTIME"))
        out["camera"] = str(hdr.cards.get("INSTRUME") or "") or None
        out["image"] = _thumb(arr, cards.get("BAYERPAT"))
        stats = _stars(arr, hdr.cards.get("BAYERPAT"))
        if stats:
            out["fwhm"] = stats[1]
        return out
    return out


def _thumb(arr: np.ndarray, pattern=None) -> QImage | None:
    """CFA 必须先 debayer,再降采样 —— 顺序反了就是一格一格的绿棋盘。"""
    rgb = arr
    if arr.ndim == 2:
        try:
            pat = normalize_bayer(pattern)
        except Exception:                # noqa: BLE001
            pat = None
        if pat:
            try:
                rgb = debayer_superpixel(arr, pat)
            except Exception:            # noqa: BLE001
                rgb = arr
    h, w = rgb.shape[:2]
    f = max(1, math.ceil(max(h, w) / THUMB_PX))
    thumb = np.ascontiguousarray(rgb[::f, ::f] if rgb.ndim == 2
                                 else rgb[::f, ::f, ::f])
    rgb8, _stats = stretch(thumb, StretchParams(), unit=unit_scale_for(thumb))
    img = QImage(rgb8.tobytes(), rgb8.shape[1], rgb8.shape[0],
                 rgb8.shape[1] * 3, QImage.Format.Format_RGB888)
    return img.copy() if not img.isNull() else None


def _stars(arr: np.ndarray, pattern) -> tuple[int, float] | None:
    plane = arr
    if arr.ndim == 3:
        try:
            pat = normalize_bayer(pattern)
        except Exception:                # noqa: BLE001
            pat = None
        plane = green_superpixel(arr, pat) if pat else arr.mean(axis=2)
    ph, pw = plane.shape[:2]
    ch = min(CROP_PX, ph, pw)
    if min(ph, pw) < 256:
        return None
    y0, x0 = (ph - ch) // 2, (pw - ch) // 2
    crop = np.ascontiguousarray(plane[y0:y0 + ch, x0:x0 + ch])
    stars = detect_stars(crop, max_stars=400)
    if not len(stars):
        return (0, 0.0)
    inside = stars.select(~np.asarray(stars.edge))
    src = inside if len(inside) else stars
    fw = float(np.median(np.asarray(src.fwhm)))
    return (len(stars), fw if math.isfinite(fw) else 0.0)


def _num(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _hm(seconds: float) -> str:
    s = max(0, int(round(float(seconds))))
    h, m = s // 3600, s % 3600 // 60
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _span(begin: str, end: str | None) -> str:
    try:
        if not end:
            return str(begin)
        e = datetime.fromisoformat(str(end))
        return f"{begin}–{e.strftime('%H:%M')}"
    except (TypeError, ValueError):
        return str(begin or "")


def _arcmin_dms(arcmin: float) -> str:
    """角分 → DD°MM′SS″(与仪表盘极轴靶标同一写法)。"""
    a = abs(float(arcmin))
    d = int(a // 60)
    m = int(a % 60)
    s = (a * 60.0) % 60.0
    return f"{d}°{m:02d}′{s:04.1f}″"


def _polar_arcmin(tail) -> float | None:
    """从导星段反解极轴总误差(角分)。口径与仪表盘极轴靶标一致:
    漂移速率 → `fit_polar_error` 单目标恰定解;数据不够返回 None。"""
    if tail is None or not tail.frames or not tail.pixel_scale \
            or tail.dec_deg is None:
        return None
    pts = [f for f in tail.frames if not f.lost]
    if len(pts) < 12:
        return None
    t0 = pts[0].t_s
    xs = np.array([f.t_s - t0 for f in pts], dtype=np.float64)
    if xs[-1] - xs[0] < 120.0:          # 不足 2 分钟,速率不可信
        return None
    k = float(tail.pixel_scale)
    ra = np.array([f.ra * k for f in pts], dtype=np.float64)
    de = np.array([f.dec * k for f in pts], dtype=np.float64)
    dra = float(np.polyfit(xs, ra, 1)[0]) * 60.0
    ddec = float(np.polyfit(xs, de, 1)[0]) * 60.0
    try:
        from astro_smb.guidecheck import fit_polar_error
    except Exception:                    # noqa: BLE001
        return None
    # 时角:PHD2 头里带 hour_angle;没有就解不出(没有 RA 可反推),
    # 宁可缺 —— 不假装给一个量级。
    ha_hr = tail.hour_angle_hr
    if ha_hr is None:
        return None
    lat = float(load_site().get("lat", 30.0))
    try:
        pol, _rms, _cond = fit_polar_error(
            [(ha_hr * 15.0, float(tail.dec_deg), dra, ddec)], lat)
    except Exception:                    # noqa: BLE001 - 解不出来就别硬给数
        return None
    return float(pol.total_arcmin)


def _series(tail) -> dict:
    """PHD2 尾读 → 分享卡上的两条小曲线(导星 RA/DEC 与导星 HFD)。"""
    if tail is None or not tail.frames:
        return {}
    fr = [f for f in tail.frames if not f.lost]
    if not fr:
        return {}
    step = max(1, len(fr) // 140)
    sample = fr[::step]
    if len(sample) > 140:
        sample = sample[-140:]
    k = tail.pixel_scale or 1.0
    guide = {
        "ra": [f.ra * k for f in sample],
        "dec": [f.dec * k for f in sample],
        "scale": tail.pixel_scale,
        "n": len(tail.frames),
        "t0": tail.begins.strftime("%H:%M") if tail.begins else "",
    }
    rms = tail.rms()
    if rms is not None:
        guide["rms"] = rms[2]
    out = {"guide": guide}
    hfds = [f.hfd for f in sample if f.hfd > 0]
    if hfds:
        out["hfd"] = {"v": hfds, "last": hfds[-1]}
    return out
