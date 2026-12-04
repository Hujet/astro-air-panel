"""16×16 线性图标:**只有几何,没有颜色**。

这一层替代的是侧边栏原来那九个 BMP 几何字符(``▣▤◈◉◍▦◫⌕⇅``)。那些符号的
问题不是丑,是**不成套**:每个符号的墨占比与步进宽各不相同,于是列成一行就是
九个大小不一的小点,下面的文字也永远差几个像素对不齐。``glyph_px()`` 能按
墨迹反算字号补救前两条,补不了"字形族不是一套"。

## 三条硬规矩

1. **这个模块不 import theme。** 颜色是**参数**。页面/控件只传
   ``theme.Q.TEXT_DIM`` 之类的值进来 —— 于是"页面不写色值"与"红光模式真的红"
   两条同时成立,切主题只要 ``update()``,不需要任何按模式准备的图标资源。
   (反过来做的话,图标模块一旦拿到主题,页面就能借口"图标里配好色了"绕开门禁。)
2. **一次 ``drawPath``。** 每个图标的所有笔画先累积进一个 :class:`QPainterPath`,
   最后描一遍。逐笔画逐次 ``drawLine`` 在 16px 上会出现接缝处的半像素灰点。
3. **线宽 1.5 是逻辑单位。** 位图按 2 倍画再 ``setDevicePixelRatio(2)``,
   高 DPI 不糊;任何 DPI 下视觉粗细一致。

## 设计语言(见 ``.tmp/design/01-visual.md`` §5)

* 画布 16×16,**安全区 12×12**(所有笔画落在 ``2..14``)—— 这是唯一让不同
  图标"看起来一样大"的机制;
* 圆头端点 + 圆角连接:与"软机身 + 硬读数"的气质一致,方头在小尺寸上出锯齿;
* 相邻笔画之间留 ≥1.5px,小于它就并成一条;
* **禁止**双色、渐变、投影、内嵌文字、emoji;"填充"只有激活态一种用法
  (闭合主形状填强调色 18%),否则图标会开始兼职"状态色",和 ``OK/WARN/BAD``
  抢语义。

## 缓存

一屏几十个图标,**每次重绘都重新描一遍路径会掉帧**。按
``(name, px, color.rgba())`` 缓存 ``QPixmap``(与 ``widgets._GLYPH_PX``
同一个理由)。缓存的键里带颜色,所以切主题只会多几条缓存,不会串色。
"""
from __future__ import annotations

import functools
from collections.abc import Iterable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap)

#: 图标栅格边长。与 ``theme.Metrics.ICON_BOX`` / ``theme.Font.ICON`` 一致 ——
#: 这里写字面值而不是 import theme,见模块文档第 1 条。
GRID = 16.0
#: 描边宽度(逻辑单位)。<1.5 在高 DPI 上会灰掉;>1.8 在 16px 上会糊成一团。
STROKE = 1.15

# ------------------------------------------------------------------ 几何数据
#
# op 一律是"数据描述",渲染在 :func:`_build_path` 里统一解释。这样几何表可以
# 被静态读出来核对(没有一条绘制逻辑藏在 if 里)。
#
#   ("line", x1, y1, x2, y2)
#   ("poly", ((x, y), ...))               开口折线
#   ("poly", ((x, y), ...), True)         闭合多边形(第三项 = 闭合)
#   ("circle", cx, cy, r)                 空心圆
#   ("rect", x, y, w, h, radius)          圆角矩形
#   ("arc", cx, cy, rx, ry, start, sweep) 圆弧/椭圆弧(Qt 角度:0°=3 点方向,
#                                         正角度逆时针;顺时针用负 sweep)
#   ("dot", cx, cy, r)                    **实心**圆(只用于中心核 / 旋钮 / 指示灯)
#   ("chev", tipx, tipy, dx, dy, size)    箭头:从 tip 沿 -dir 两边张开

ICONS: dict[str, tuple] = {
    # 1 浏览 —— 层级树(老 UI 的 ▣ 在这里是"目录树",不是"相机")
    "browse": (
        ("rect", 4.0, 2.0, 8.0, 3.5, 1.0),
        ("line", 8.0, 5.5, 8.0, 7.5),
        ("line", 3.0, 7.5, 13.0, 7.5),
        ("line", 3.0, 7.5, 3.0, 9.5),
        ("line", 13.0, 7.5, 13.0, 9.5),
        ("rect", 2.0, 9.5, 5.0, 3.5, 1.0),
        ("rect", 9.0, 9.5, 5.0, 3.5, 1.0),
    ),
    # 2 拍摄记录 —— 相机:机身 + 取景凸起 + 中心镜片
    "records": (
        ("rect", 2.0, 5.0, 12.0, 8.0, 1.5),
        ("poly", ((6.0, 5.0), (6.6, 3.0), (9.4, 3.0), (10.0, 5.0))),
        ("circle", 8.0, 9.0, 2.0),
    ),
    # 3 导星分析 —— 靶心:中心星点 + 同心环 + 四条准线
    "analyze-guide": (
        ("dot", 8.0, 8.0, 0.9),
        ("circle", 8.0, 8.0, 3.2),
        ("line", 8.0, 2.0, 8.0, 3.8),
        ("line", 8.0, 12.2, 8.0, 14.0),
        ("line", 2.0, 8.0, 3.8, 8.0),
        ("line", 12.2, 8.0, 14.0, 8.0),
    ),
    # 4 3D 天球 —— 球 + 经纬两条椭圆
    "sky": (
        ("circle", 8.0, 8.0, 5.5),
        ("arc", 8.0, 8.0, 5.5, 2.0, 0.0, 360.0),
        ("arc", 8.0, 8.0, 2.0, 5.5, 0.0, 360.0),
    ),
    # 5 影像查看 —— 画幅 + 折线(那张图的曲线)
    "fits-view": (
        ("rect", 2.0, 3.0, 12.0, 10.0, 1.5),
        ("poly", ((4.0, 10.0), (6.0, 6.0), (8.5, 9.0), (11.0, 4.5))),
    ),
    # 6 空间分析 —— 三块 treemap
    "space": (
        ("rect", 2.0, 2.0, 12.0, 12.0, 1.5),
        ("line", 8.0, 2.0, 8.0, 14.0),
        ("line", 8.0, 8.0, 14.0, 8.0),
    ),
    # 7 设备管理 —— 两块机架单元 + 各自一颗指示灯
    "devices": (
        ("rect", 2.0, 3.0, 12.0, 4.0, 1.0),
        ("rect", 2.0, 9.0, 12.0, 4.0, 1.0),
        ("dot", 4.6, 5.0, 0.7),
        ("dot", 4.6, 11.0, 0.7),
    ),
    # 7b 一夜总结 —— 弦月(与「拍摄记录」的相机区分;圆月糊,弦月有缺口)
    "night": (
        ("arc", 8.0, 8.0, 6.0, 6.0, 40.0, 260.0),
        ("arc", 10.6, 8.0, 3.4, 4.6, 260.0, 200.0),
    ),
    # 7c 叠加处理 —— 三层叠片(与「影像查看」的单幅画框区分)
    "stack": (
        ("poly", ((8.0, 2.0), (14.0, 5.0), (8.0, 8.0), (2.0, 5.0)), True),
        ("poly", ((2.4, 8.2), (8.0, 11.0), (13.6, 8.2))),
        ("poly", ((2.4, 11.0), (8.0, 13.8), (13.6, 11.0))),
    ),
    # 7d 历史曲线 —— 折线 + 采样点(趋势,不是单个波形)
    "history": (
        ("poly", ((2.0, 11.5), (5.5, 8.0), (8.0, 9.5), (11.0, 4.5), (14.0, 6.0))),
        ("dot", 5.5, 8.0, 0.9),
        ("dot", 11.0, 4.5, 0.9),
    ),
    # 8 扫描设备 —— 雷达弧 + 径线(**不是放大镜**:这个动作是扫网段,不是搜索)
    "scan": (
        ("arc", 8.0, 8.0, 3.2, 3.2, 200.0, 140.0),
        ("arc", 8.0, 8.0, 6.0, 6.0, 200.0, 140.0),
        ("line", 8.0, 8.0, 3.1, 11.6),
    ),
    # 9 传输 —— 上行 + 下行两支箭头
    "transfers": (
        ("line", 5.5, 14.0, 5.5, 3.0),
        ("poly", ((4.0, 4.5), (5.5, 3.0), (7.0, 4.5))),
        ("line", 10.5, 3.0, 10.5, 14.0),
        ("poly", ((9.0, 12.5), (10.5, 14.0), (12.0, 12.5))),
    ),
    # 10 仪表盘 —— 半圆表 + 指针 + 中心核
    "dashboard": (
        ("arc", 8.0, 10.5, 6.0, 6.0, 180.0, -180.0),
        ("line", 8.0, 10.5, 11.2, 6.2),
        ("dot", 8.0, 10.5, 1.1),
    ),
    # 11 设置 —— **三条滑杆,不是齿轮**(16px 上的齿轮糊成一圈脏点)
    "settings": (
        ("line", 2.0, 4.0, 14.0, 4.0),
        ("line", 2.0, 8.0, 14.0, 8.0),
        ("line", 2.0, 12.0, 14.0, 12.0),
        ("dot", 6.0, 4.0, 1.7),
        ("dot", 10.0, 8.0, 1.7),
        ("dot", 7.0, 12.0, 1.7),
    ),
    # 12 刷新 —— 缺口在右上,箭头顺时针
    "refresh": (
        ("arc", 8.0, 8.0, 5.0, 5.0, 30.0, -300.0),
        ("chev", 8.0, 3.0, 1.0, 0.0, 1.6),
    ),
    # 13 连接 —— 斜线 + 两端两个环
    "connect": (
        ("line", 5.9, 10.1, 10.1, 5.9),
        ("circle", 4.5, 11.5, 2.0),
        ("circle", 11.5, 4.5, 2.0),
    ),
    # 14 断开 —— 同一根斜线,中段留缺口,缺口处一个 ✕
    "disconnect": (
        ("line", 5.9, 10.1, 7.4, 8.6),
        ("line", 8.6, 7.4, 10.1, 5.9),
        ("line", 7.3, 7.3, 8.7, 8.7),
        ("line", 8.7, 7.3, 7.3, 8.7),
        ("circle", 4.5, 11.5, 2.0),
        ("circle", 11.5, 4.5, 2.0),
    ),
    # 15 下载 —— 竖线 + V 形箭头 + 底线
    "download": (
        ("line", 8.0, 2.0, 8.0, 9.5),
        ("poly", ((5.5, 7.0), (8.0, 9.8), (10.5, 7.0))),
        ("line", 3.0, 13.0, 13.0, 13.0),
    ),
    # 16 上传 —— 竖线 + Λ 形箭头 + 顶线
    "upload": (
        ("line", 8.0, 14.0, 8.0, 6.5),
        ("poly", ((5.5, 9.0), (8.0, 6.2), (10.5, 9.0))),
        ("line", 3.0, 3.0, 13.0, 3.0),
    ),
    # 17 取消 —— 一个叉
    "cancel": (
        ("line", 4.5, 4.5, 11.5, 11.5),
        ("line", 11.5, 4.5, 4.5, 11.5),
    ),
    # 18 暂停 —— 两根竖条
    "pause": (
        ("rect", 4.0, 3.0, 3.0, 10.0, 1.5),
        ("rect", 9.0, 3.0, 3.0, 10.0, 1.5),
    ),
    # 19 播放 —— 三角形(圆角连接)
    "play": (
        ("poly", ((5.5, 3.5), (12.0, 8.0), (5.5, 12.5)), True),
    ),
    # 20 文件夹 —— 一刀画完的轮廓(标签 + 主体),不是两个矩形
    "folder": (
        ("poly", ((2.0, 4.5), (6.0, 4.5), (7.5, 6.5), (14.0, 6.5),
                  (14.0, 13.5), (2.0, 13.5)), True),
    ),
    # 21 FITS 文件 —— 页形 + 折角 + 三条内容线
    "file-fits": (
        ("poly", ((3.0, 2.0), (10.5, 2.0), (13.0, 4.5), (13.0, 14.0),
                  (3.0, 14.0)), True),
        ("poly", ((10.5, 2.0), (10.5, 4.5), (13.0, 4.5))),
        ("line", 5.5, 7.5, 10.5, 7.5),
        ("line", 5.5, 9.5, 10.5, 9.5),
        ("line", 5.5, 11.5, 10.5, 11.5),
    ),
    # 22 电源 —— 圆环顶部 60° 缺口 + 竖线
    "power": (
        ("arc", 8.0, 8.0, 5.0, 5.0, 120.0, 300.0),
        ("line", 8.0, 2.0, 8.0, 7.0),
    ),
    # 23 温度 —— 导管 + 实心底球(温度计)
    "temperature": (
        ("rect", 6.7, 2.0, 2.6, 8.0, 1.3),
        ("dot", 8.0, 11.4, 2.4),
    ),
    # 24 存储 —— 圆柱:顶椭圆 + 两侧竖线 + 底半弧
    "storage": (
        ("arc", 8.0, 4.0, 5.0, 1.7, 0.0, 360.0),
        ("line", 3.0, 4.0, 3.0, 12.0),
        ("line", 13.0, 4.0, 13.0, 12.0),
        ("arc", 8.0, 12.0, 5.0, 1.7, 180.0, 180.0),
    ),
    # 25 RMS —— 波形 + 上下两条极短界标
    "rms": (
        ("poly", ((2.0, 9.5), (5.0, 5.5), (8.0, 10.5), (11.0, 4.5),
                  (14.0, 8.5))),
        ("line", 7.0, 2.5, 9.0, 2.5),
        ("line", 7.0, 13.5, 9.0, 13.5),
    ),
    # 26 星点 —— 四角星(菱形顶点,闭合)
    "star": (
        ("poly", ((8.0, 2.0), (9.6, 6.4), (14.0, 8.0), (9.6, 9.6),
                  (8.0, 14.0), (6.4, 9.6), (2.0, 8.0), (6.4, 6.4)), True),
    ),
}


def names() -> tuple[str, ...]:
    """全部图标键(排序)。迁移期间要和 ``shell.NAV_GROUPS`` 对得上。"""
    return tuple(sorted(ICONS))


# ------------------------------------------------------------------ 渲染

def _ellipse_rect(cx: float, cy: float, rx: float, ry: float) -> QRectF:
    return QRectF(cx - rx, cy - ry, rx * 2.0, ry * 2.0)


def _chev(path: QPainterPath, tipx: float, tipy: float,
          dx: float, dy: float, size: float) -> None:
    """箭头:从 tip 沿 ``-dir`` 方向退 ``size``,再向两侧张开。"""
    length = (dx * dx + dy * dy) ** 0.5 or 1.0
    ux, uy = dx / length, dy / length
    px, py = -uy, ux                      # 法向
    back_x, back_y = tipx - ux * size, tipy - uy * size
    spread = size * 0.85
    path.moveTo(QPointF(back_x + px * spread, back_y + py * spread))
    path.lineTo(QPointF(tipx, tipy))
    path.lineTo(QPointF(back_x - px * spread, back_y - py * spread))


def _build_path(ops: Iterable[tuple]) -> tuple[QPainterPath, QPainterPath]:
    """几何数据 → ``(描边路径, 填充路径)``。

    填充路径只收 ``dot``(中心核 / 旋钮 / 指示灯)。这是设计语言里唯一的
    "实心"用法 —— 别的形状一律只有描边,否则图标会开始兼职状态色。
    """
    stroke = QPainterPath()
    fill = QPainterPath()
    for op in ops:
        kind = op[0]
        if kind == "line":
            _k, x1, y1, x2, y2 = op
            stroke.moveTo(QPointF(x1, y1))
            stroke.lineTo(QPointF(x2, y2))
        elif kind == "poly":
            pts = op[1]
            stroke.moveTo(QPointF(*pts[0]))
            for pt in pts[1:]:
                stroke.lineTo(QPointF(*pt))
            if len(op) > 2 and op[2]:
                stroke.closeSubpath()
        elif kind == "circle":
            _k, cx, cy, r = op
            stroke.addEllipse(QPointF(cx, cy), r, r)
        elif kind == "rect":
            _k, x, y, w, h, rad = op
            stroke.addRoundedRect(QRectF(x, y, w, h), rad, rad)
        elif kind == "arc":
            _k, cx, cy, rx, ry, start, sweep = op
            rect = _ellipse_rect(cx, cy, rx, ry)
            stroke.arcMoveTo(rect, start)
            stroke.arcTo(rect, start, sweep)
        elif kind == "dot":
            _k, cx, cy, r = op
            fill.addEllipse(QPointF(cx, cy), r, r)
        elif kind == "chev":
            _k, tipx, tipy, dx, dy, size = op
            _chev(stroke, tipx, tipy, dx, dy, size)
        else:                              # pragma: no cover - 几何表写错才会到这
            raise ValueError(f"不认识的图标操作: {kind!r}")
    return stroke, fill


@functools.lru_cache(maxsize=512)
def _render(name: str, px: int, rgba: int) -> QPixmap:
    """``(键, 尺寸, 颜色)`` → 位图。**缓存键里必须带颜色** ——
    主题一换颜色就换一整套,共用一条缓存会串色。"""
    ops = ICONS[name]
    scale = 2                              # 按 2 倍画,高 DPI 不糊
    pm = QPixmap(int(px * scale), int(px * scale))
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(float(scale))

    color = QColor.fromRgba(rgba)
    stroke, fill = _build_path(ops)

    p = QPainter(pm)
    try:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.scale(px / GRID, px / GRID)      # 16 个逻辑单位铺满 px
        # 一笔描完所有折线/弧/环,再补实心核 —— 两次 drawPath,不是逐笔画
        p.setPen(QPen(color, STROKE, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(stroke)
        if not fill.isEmpty():
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawPath(fill)
    finally:
        p.end()
    return pm


def pixmap(name: str, px: int, color: QColor) -> QPixmap:
    """按给定颜色画一张 ``px`` 见方的位图。

    ``name`` 不在 :data:`ICONS` 里时抛 :class:`KeyError` —— **静默画一个空图标**
    是这类代码最难查的失败方式(界面上只是"那里少了个东西")。
    """
    if name not in ICONS:
        raise KeyError(name)
    return _render(name, int(px), color.rgba())


def icon(name: str, px: int, color: QColor) -> QIcon:
    """同上,包成 :class:`QIcon`(给 ``setIcon`` 用)。"""
    return QIcon(pixmap(name, px, color))
