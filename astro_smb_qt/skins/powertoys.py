"""PowerToys / Fluent 2 皮肤。

**它是什么**:一份纯 token 覆盖 —— 只改 ``theme.PALETTES`` 里的颜色和
``Space / Radius / Metrics / Font`` 里的度量,不出一个 QSS 选择器。
PowerToys 的样子本来就不是"一套特别的控件",而是 Fluent 2 的默认值:
中性灰的表面层次 + 4px 圆角 + 1px 发丝描边 + 系统强调色 + 24px 页边距。

**它不是什么**:不是把 Windows 的 Mica 材质搬过来(Qt 里没有,也不该有),
也不是抄 PowerToys 的模块图标。抄的是**版式与取值**,不是资产。

三处刻意的例外,原因写在各自的常量旁边:

1. 红光档**一个值都不改** —— 那是天文刚需,PowerToys 的配色里没有对应物;
2. ``Font.BODY`` 只从 12 提到 13,而不是 WinUI 的 14。这一层的卡片是
   236~330px 的定宽图表格,14px 正文会把导星/空间那几页的数值列挤掉。
   13 是"看得出是 Fluent、但还塞得下"的那一档;
3. ``Radius.CHIP`` 不动。胶囊靠足够大的值自己收成半圆,写死会在大字号下
   退化成圆角矩形。

数值出处:Windows App SDK / WinUI 3 的 Fluent 2 默认资源
(``CardBackgroundFillColorDefault``、``TextFillColorPrimary/Secondary/
Tertiary``、``AccentFillColorDefault`` 等)在深/浅两套主题下的取值。
"""
from __future__ import annotations

import dataclasses
import sys

from astro_smb_qt import theme

NAME = "powertoys"


# ------------------------------------------------------------------ 颜色

#: 常规(深色)。PowerToys 的深色不是"蓝黑",是**中性灰**:
#: 窗口 #202020 → 卡片 #2C2C2C → 内嵌块 #383838,层次全靠明度差。
#: 原来的 #0B0E13 / #151A22 偏冷偏深,和 WinUI 并排会立刻显出"不是原生"。
_NORMAL = dict(
    BG="#202020",
    BG_ALT="#1A1A1A",
    SURFACE="#2C2C2C",
    SURFACE_HI="#383838",
    BORDER="#3D3D3D",
    BORDER_HI="#4D4D4D",
    # Fluent 深色档的强调色是**浅蓝**,底上的字必须是深色(ON_ACCENT),
    # 这一点和原来那套"深底浅字"的强调色正好相反 —— 抄漏了就会白字压浅蓝。
    ACCENT="#60CDFF",
    ACCENT_DIM="#2F8FC4",
    ACCENT_SOFT="#1D3A47",
    ON_ACCENT="#06232E",
    ON_BAND="#FFFFFF",
    TEXT="#FFFFFF",
    TEXT_DIM="#C5C5C5",
    TEXT_FAINT="#8C8C8C",
    OK="#6CCB5F",
    WARN="#FCE100",
    BAD="#FF99A4",
    CHART_A="#60CDFF",
    CHART_B="#F0B429",
    CHART_C="#6CCB5F",
    CHART_GRID="#2E2E2E",
    CHART_AXIS="#4A4A4A",
    CHART_BG="#262626",
)

#: 白天。Fluent 浅色档:窗口 #F3F3F3,卡片纯白,描边 #E3E3E3,
#: 文字 #1A1A1A / #5C5C5C / #8A8A8A —— 三个灰度都是"黑的不同不透明度",
#: 不是三种不同的颜色。
_LIGHT = dict(
    BG="#F3F3F3",
    BG_ALT="#EAEAEA",
    SURFACE="#FFFFFF",
    SURFACE_HI="#F5F5F5",
    BORDER="#E3E3E3",
    BORDER_HI="#CCCCCC",
    ACCENT="#005FB8",
    ACCENT_DIM="#0A6EBA",
    ACCENT_SOFT="#E5F1FB",
    ON_ACCENT="#FFFFFF",
    ON_BAND="#FFFFFF",
    TEXT="#1A1A1A",
    TEXT_DIM="#5C5C5C",
    TEXT_FAINT="#8A8A8A",
    OK="#0F7B0F",
    WARN="#9D5D00",
    BAD="#C42B1C",
    CHART_A="#005FB8",
    CHART_B="#C46A00",
    CHART_C="#107C10",
    CHART_GRID="#EAEAEA",
    CHART_AXIS="#C0C0C0",
    CHART_BG="#FBFBFB",
)

_PALETTES = {
    theme.MODE_NORMAL: _NORMAL,
    theme.MODE_LIGHT: _LIGHT,
    theme.MODE_RED: {},          # 红光档:一个值都不动,理由见模块头
}

#: treemap / 夜次徽章这类**分类色**也要跟着走中性化,否则深灰底上会浮着
#: 一片高饱和的蓝绿。只覆盖常规档 —— 红光档的分类色是它自己的语义。
_TREEMAP_NORMAL = (
    "#5A6B7A", "#4F6D58", "#7A6440", "#6B4F6B",
    "#7A4F53", "#476A70", "#6B6840", "#555B66",
)
_NIGHT_NORMAL = (
    ("#1F3D57", "#A8CBEA"), ("#1E4331", "#9AD8B1"),
    ("#4A3820", "#EFC08A"), ("#38294E", "#C6A8E4"),
    ("#4A2429", "#EFA0A4"), ("#1E4348", "#92D5D9"),
    ("#3E3A1C", "#DBD492"), ("#2F323B", "#B6BAC4"),
)


# ------------------------------------------------------------------ 度量

#: 圆角。Fluent 的控件圆角是 4,卡片也是 4 —— 原来 10/7 的圆角更接近
#: macOS 那一挂,和 Windows 原生并排时"哪里不对"就出在这里。
_RADIUS = dict(CARD=4, CTL=4, BAR=2)

#: 间距。只动**版式级**的四个值,``XS/SM/MD`` 不动 —— 它们被上百处布局
#: 当作 gap 用,一改是全盘重排,和"换风格"不是一回事。
_SPACE = dict(CARD_PAD=16, CARD_GAP=8, PAGE_PAD=24, NAV_PAD=8)

#: 控件高度。PowerToys 的标准控件是 32px(输入框/按钮),列表行 30~32,
#: 标题栏 48。原来是 26/24/44 —— 26px 的按钮在 Win11 上明显偏小。
_METRICS = dict(CTL_H=32, ROW_H=30, BAR_H=48)

#: 字号。TITLE 是页标题(20 = Fluent Subtitle),H2 是导航项(14 = Body),
#: BODY 是正文(13,取舍见模块头),SMALL 是副标题(12 = Caption)。
_FONT = dict(TITLE=20, H2=14, BODY=13, SMALL=12, TINY=11)


# ------------------------------------------------------------------ 字体

def _patch_family() -> None:
    """把界面字体换到 **Segoe UI Variable**(Win11 的 Fluent 字体)。

    只在它**真的存在**时才换:``font-family`` 里写一个不存在的族名,Qt 会
    去遍历整个字体库建别名表,启动时白花约 200ms(``theme.ui_family`` 的
    注释里踩过这个坑)。Win10 上没有 Variable 版,那就继续用 Segoe UI。
    """
    if sys.platform != "win32":
        return
    try:
        from PySide6.QtGui import QFontDatabase
    except ImportError:          # 不该发生:皮肤只在有 Qt 时才装
        return
    families = set(QFontDatabase.families())
    first = next((n for n in ("Segoe UI Variable Text", "Segoe UI Variable") if n in families), None)
    if first is None:
        return
    original = theme.ui_family
    theme.ui_family = lambda: f'"{first}", ' + original()


# ------------------------------------------------------------------ 安装

def apply() -> None:
    """装上。**幂等** —— 重复调用不会叠加,值只会被再写一遍。

    顺序无所谓:这里改的都是模块级的值,而 QSS 在 ``theme.apply(app)``
    那一刻才拼。
    """
    for mode, patch in _PALETTES.items():
        if not patch:
            continue
        base = theme.PALETTES[mode]
        extra = {}
        if mode == theme.MODE_NORMAL:
            extra = {"TREEMAP": _TREEMAP_NORMAL, "NIGHT": _NIGHT_NORMAL}
        theme.PALETTES[mode] = dataclasses.replace(base, **patch, **extra)

    for cls, values in ((theme.Radius, _RADIUS),
                        (theme.Space, _SPACE),
                        (theme.Metrics, _METRICS),
                        (theme.Font, _FONT)):
        for key, value in values.items():
            setattr(cls, key, value)

    _patch_family()
