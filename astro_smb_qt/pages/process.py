"""叠加处理页:本地 FITS 帧的对齐/叠加、RBF 背景、曲线与降噪。

数据流是一条直线,页面上也照这个顺序摆:

    打开帧 → 对齐(相位互相关) → 叠加(mean/median/sigma)
           → 背景(RBF,用户画框) → 曲线 → 降噪 → 导出

**每一步都在工作线程**,UI 只拿最终 ndarray;26MP×几十帧不能压在 GUI 线程上。
所有算法在 ``astro_smb_app.processing``(纯 numpy),这一页只负责参数与预览。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QFileDialog, QSlider, QSplitter, QWidget

from astro_smb.fitsimage import StretchParams, stretch, unit_scale_for
from astro_smb.i18n import N_, gettext as _
from astro_smb_app import processing
from astro_smb_qt import widgets as W
from astro_smb_qt.pages.base import Page, PageHeader, page_layout

STACK_MODES = [("sigma", N_("Sigma 裁切")), ("median", N_("中位")),
               ("mean", N_("平均"))]


class ProcessPage(Page):
    TITLE = N_("叠加处理")
    SUBTITLE = N_("对齐 · Sigma 叠加 · RBF 背景 · 曲线 · 降噪")

    def __init__(self, shell):
        super().__init__(shell)
        self._frames: list[processing.Frame] = []
        self._base: np.ndarray | None = None
        self._bg: np.ndarray | None = None
        self._work: np.ndarray | None = None
        self._busy = False
        self._build()

    # ------------------------------------------------------------ 界面

    def _build(self) -> None:
        root = page_layout(self)
        self.header = PageHeader(_(self.TITLE), _(self.SUBTITLE))
        self.open_btn = W.button(_("打开帧…"), icon="fits-view",
                                 on_click=self._open_frames)
        self.stack_btn = W.button(_("对齐并叠加"), kind="primary",
                                  on_click=self._run_stack)
        self.export_btn = W.button(_("导出…"), icon="download",
                                   on_click=self._export)
        self.header.add_action(self.open_btn)
        self.header.add_action(self.stack_btn)
        self.header.add_action(self.export_btn)
        self.header.add_action(W.button(_("重置调整"), on_click=self._reset_edits))
        root.addWidget(self.header)

        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        left = W.Card(_("预览"), _("在图上拖一个框 → 作为 RBF 背景采样区"))
        self.view = W.BoxSelectView()
        self.view.boxSelected.connect(self._box_changed)
        left.add(self.view, 1)
        self.hint = W.label(_("先打开几张 FITS,再点「对齐并叠加」"),
                            role="faint", wrap=True)
        left.add(self.hint)
        split.addWidget(left)

        side = W.Card(_("处理"))
        self.side = W.Scroll(gap="sm")
        side.add(self.side, 1)
        body = self.side.body
        body.addWidget(self._steps_card())
        body.addWidget(self._stack_card())
        body.addWidget(self._bg_card())
        body.addWidget(self._curves_card())
        body.addWidget(self._denoise_card())
        body.addWidget(self._frames_card())
        body.addStretch(1)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setSizes([900, 330])
        root.addWidget(split, 1)
        # 引导按钮状态:没有帧时,后面几步点了也没意义 —— 灰掉比报错友好
        self.stack_btn.setEnabled(False)
        self.export_btn.setEnabled(False)

    def _steps_card(self) -> QWidget:
        """五步操作卡。用户验收:"不知道怎么用" —— 步骤写在页面上,
        每步就是页面上真实存在的一个按钮/动作,不写做不到的事。"""
        card = W.Inset()
        card.body.addWidget(W.label(_("使用步骤"), role="subtitle"))
        for i, txt in enumerate((
                _("① 打开帧:选同一目标的多张 FITS(亮场即可)"),
                _("② 点「对齐并叠加」:自动对齐 + Sigma 裁切合成"),
                _("③ 在图上拖一个框,点「提取背景」去光害梯度"),
                _("④ 曲线 / 降噪微调,右侧预览即时生效"),
                _("⑤ 「导出…」存成 TIFF 或 PNG"))):
            lab = W.label(txt, role="faint", wrap=True)
            card.body.addWidget(lab)
        return card

    def _stack_card(self) -> QWidget:
        card = W.Inset()
        card.body.addWidget(W.label(_("叠加"), role="subtitle"))
        row = W.hbox(gap="sm")
        self.mode_combo = W.combo([_(t) for _k, t in STACK_MODES])
        row.addWidget(self.mode_combo, 1)
        row.addWidget(W.label(_("σ"), role="faint"))
        self.sigma = QSlider(Qt.Horizontal)
        self.sigma.setRange(10, 60)
        self.sigma.setValue(30)
        self.sigma.setFixedWidth(110)
        row.addWidget(self.sigma)
        card.body.addLayout(row)
        self.stack_status = W.label(_("未开始"), role="faint", wrap=True)
        card.body.addWidget(self.stack_status)
        return card

    def _bg_card(self) -> QWidget:
        card = W.Inset()
        card.body.addWidget(W.label(_("背景(RBF)"), role="subtitle"))
        row = W.hbox(gap="sm")
        self.bg_box_label = W.label(_("未画框"), role="faint", wrap=True)
        row.addWidget(self.bg_box_label, 1)
        row.addWidget(W.button(_("提取背景"), on_click=self._run_background))
        card.body.addLayout(row)
        return card

    def _curves_card(self) -> QWidget:
        card = W.Inset()
        card.body.addWidget(W.label(_("曲线"), role="subtitle"))
        self._curve_sliders: list[QSlider] = []
        for label, value in ((_("阴影"), 25), (_("中间调"), 50), (_("高光"), 75)):
            row = W.hbox(gap="sm")
            row.addWidget(W.label(label, role="faint"))
            sl = QSlider(Qt.Horizontal)
            sl.setRange(0, 100)
            sl.setValue(value)
            sl.valueChanged.connect(lambda _v: self._rerender())
            row.addWidget(sl, 1)
            card.body.addLayout(row)
            self._curve_sliders.append(sl)
        return card

    def _denoise_card(self) -> QWidget:
        card = W.Inset()
        card.body.addWidget(W.label(_("降噪"), role="subtitle"))
        row = W.hbox(gap="sm")
        self.dn_slider = QSlider(Qt.Horizontal)
        self.dn_slider.setRange(0, 30)
        self.dn_slider.setValue(0)
        self.dn_slider.valueChanged.connect(lambda _v: self._rerender())
        row.addWidget(self.dn_slider, 1)
        row.addWidget(W.label(_("强度"), role="faint"))
        card.body.addLayout(row)
        return card

    def _frames_card(self) -> QWidget:
        card = W.Inset()
        card.body.addWidget(W.label(_("帧"), role="subtitle"))
        self.tbl = W.DataTable(["*", "*", "*"],
                               header=[_("文件"), _("星点"), _("位移")])
        self.tbl.setFixedHeight(120)
        card.body.addWidget(self.tbl)
        return card

    # ------------------------------------------------------------ 动作

    def _open_frames(self) -> None:
        paths, _f = QFileDialog.getOpenFileNames(
            self, _("选择 FITS 帧"), "",
            _("FITS (*.fit *.fits *.fts)"))
        if not paths:
            return
        self._busy = True
        self.hint.setText(_("正在读取 {n} 帧…").format(n=len(paths)))

        def work():
            return [processing.read_frame(p) for p in paths]

        self.bg.run(work, on_done=self._frames_loaded,
                    on_error=self._fail)

    def _frames_loaded(self, frames) -> None:
        self._busy = False
        self._frames = list(frames or ())
        self._base = self._frames[0].data if self._frames else None
        self._bg = self._base
        self.stack_btn.setEnabled(bool(self._frames))
        self.export_btn.setEnabled(self._base is not None)
        self._rerender()
        self.hint.setText(_("已读入 {n} 帧;点「对齐并叠加」开始").format(
            n=len(self._frames)))
        self._fill_table([])

    def _fill_table(self, shifts, stars=None) -> None:
        rows = []
        for i, f in enumerate(self._frames):
            shift = shifts[i] if i < len(shifts) else ""
            n = stars[i] if stars and i < len(stars) else None
            rows.append({"key": str(i), "cells": [
                W.cell(f.name),
                W.cell(str(n) if n is not None else "—"),
                W.cell(shift if shift else "—")]})
        self.tbl.set_rows(rows)

    def _run_stack(self) -> None:
        if self._busy or not self._frames:
            self.hint.setText(_("先打开帧"))
            return
        mode = STACK_MODES[self.mode_combo.currentIndex()][0]
        sigma = self.sigma.value() / 10.0
        frames = self._frames
        self._busy = True
        self.stack_status.setText(_("正在对齐…"))

        def work():
            ref = frames[0].data
            ref_plane = ref if ref.ndim == 2 else ref.mean(axis=2)
            aligned = [ref]
            shifts = ["参考"]
            stars = []
            for f in frames:
                plane = f.data if f.data.ndim == 2 else f.data.mean(axis=2)
                try:
                    stars.append(int(processing.detect(plane).x.size))
                except Exception:        # noqa: BLE001 - 数不出来就空着
                    stars.append(None)
                if f is frames[0]:
                    continue
                dy, dx, score = processing.phase_shift(ref_plane, plane)
                mat = np.array([[1.0, 0.0, -dx],
                                [0.0, 1.0, -dy],
                                [0.0, 0.0, 1.0]], dtype=np.float64)
                aligned.append(processing.warp(f.data, mat))
                shifts.append(_("Δx {dx:+.1f} Δy {dy:+.1f}({s:.2f})").format(
                    dx=dx, dy=dy, s=score))
            stacked = processing.stack(aligned, mode=mode, sigma=sigma)
            return stacked, shifts, stars

        self.bg.run(work, on_done=self._stack_done, on_error=self._fail)

    def _stack_done(self, payload) -> None:
        self._busy = False
        stacked, shifts, stars = payload
        self._base = stacked
        self._bg = stacked
        self.export_btn.setEnabled(True)
        self._rerender()
        self._fill_table(shifts, stars)
        self.stack_status.setText(
            _("{n} 帧 · {m}").format(
                n=len(self._frames),
                m=_(STACK_MODES[self.mode_combo.currentIndex()][1])))
        self.hint.setText(_("叠加完成"))

    def _box_changed(self) -> None:
        box = self.view.box()
        self.bg_box_label.setText(
            _("已画框 {:.0%}×{:.0%}").format(box[2] - box[0], box[3] - box[1])
            if box else _("未画框"))

    def _run_background(self) -> None:
        if self._base is None:
            self.hint.setText(_("先打开帧"))
            return
        box = self.view.box()
        if box is None:
            self.hint.setText(_("先在图上拖一个框(RBF 只在该区域采背景)"))
            return
        arr = self._base
        h, w = arr.shape[:2]
        px = (int(box[0] * w), int(box[1] * h),
              int(box[2] * w), int(box[3] * h))
        self._busy = True
        self.hint.setText(_("正在拟合 RBF 背景…"))

        def work():
            if arr.ndim == 2:
                out, _model = processing.background_rbf(arr, px)
                return out
            planes = []
            for c in range(arr.shape[2]):
                out, _m = processing.background_rbf(arr[:, :, c], px)
                planes.append(out)
            return np.stack(planes, axis=2)

        self.bg.run(work, on_done=self._bg_done, on_error=self._fail)

    def _bg_done(self, arr) -> None:
        self._busy = False
        self._bg = arr
        self._rerender()
        self.hint.setText(_("背景已提取"))

    def _curve_lut(self) -> np.ndarray:
        pts = [(0.0, 0.0)]
        for i, sl in enumerate(self._curve_sliders):
            x = (0.25, 0.5, 0.75)[i]
            pts.append((x, sl.value() / 100.0))
        pts.append((1.0, 1.0))
        return processing.curves_lut(pts)

    def _rerender(self) -> None:
        if self._bg is None:
            return
        arr = processing.apply_lut(self._bg, self._curve_lut())
        strength = self.dn_slider.value() / 10.0
        if strength > 0:
            arr = processing.denoise(arr, strength=strength)
        self._work = arr
        self.view.set_image(_to_qimage(arr))

    def _reset_edits(self) -> None:
        for sl in self._curve_sliders:
            sl.blockSignals(True)
            sl.setValue(50)
            sl.blockSignals(False)
        self.dn_slider.blockSignals(True)
        self.dn_slider.setValue(0)
        self.dn_slider.blockSignals(False)
        self._bg = self._base
        self.view.clear_box()
        self.bg_box_label.setText(_("未画框"))
        self._rerender()

    def _export(self) -> None:
        if self._work is None:
            self.hint.setText(_("没有可导出的结果"))
            return
        path, _f = QFileDialog.getSaveFileName(
            self, _("导出叠加结果"), str(Path.home() / "stacked.tif"),
            _("TIFF (*.tif *.tiff);;PNG (*.png)"))
        if not path:
            return
        try:
            if path.lower().endswith((".tif", ".tiff")):
                out = processing.save_tiff(path, self._work)
            else:
                out = processing.save_png(path, self._work)
            self.hint.setText(_("已导出 {}").format(out))
        except Exception as exc:         # noqa: BLE001
            self.report(exc, _("导出"))

    def _fail(self, exc: BaseException) -> None:
        self._busy = False
        self.hint.setText(str(exc))


def _to_qimage(arr: np.ndarray) -> QImage | None:
    """线性数组 → 8 位 QImage(用 STF 自动拉伸;不在这里做去马赛克)。"""
    a = np.asarray(arr)
    if a.ndim == 3 and a.shape[2] == 1:
        a = a[:, :, 0]
    rgb8, _st = stretch(a, StretchParams(), unit=unit_scale_for(a))
    if rgb8.ndim == 2:
        rgb8 = np.repeat(rgb8[:, :, None], 3, axis=2)
    img = QImage(rgb8.tobytes(), rgb8.shape[1], rgb8.shape[0],
                 rgb8.shape[1] * 3, QImage.Format.Format_RGB888)
    return img.copy() if not img.isNull() else None
