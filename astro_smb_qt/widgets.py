"""复用件:每一页都只能用这些拼,不许各页自己画卡片。

和 :mod:`astro_smb_qt.theme` 一起构成"颜值一直维持"的执行机制。规矩:

* 页面**不写 QSS、不写色值**;要什么外观就来这里加一个件,或给已有件加一个变体。
* 这里的件**只管外观与通用交互**,不含任何业务 —— 业务在
  ``astro_smb`` / ``astro_smb_app.views``。

``DataTable`` 的 cell 形状刻意与 ``astro_smb_app.views.browser.row_cells``
同源(text / sub / align / weight / size),这样"哪一列是文件名"这种知识
仍然只存在于视图模型里,换一张表不用碰这里。**唯一的差别是颜色**:视图模型
给的是浅色主题的 ARGB,这边只收语义(``tone``)或色号(夜次),由主题决定实际颜色 ——
两套主题(常规/红光)才可能各自表达同一份语义。
"""
from __future__ import annotations

import logging
import math
import random
import time
from datetime import datetime

from pathlib import Path

log = logging.getLogger(__name__)

from collections.abc import Callable, Iterable, Sequence
from typing import Any

from PySide6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QObject,
                            QPointF, QRect, QRectF, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QImage, QPainter,
                           QPainterPath, QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                               QComboBox, QDialog, QFrame, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QPushButton,
                               QScrollArea, QSizePolicy, QStyle,
                               QStyledItemDelegate, QTableView, QVBoxLayout,
                               QWidget)

from astro_smb.util import human_size
from astro_smb_qt import icons, theme
from astro_smb.i18n import N_, gettext as _

# ------------------------------------------------------------------ 基础助手

_GAPS = {"none": 0, "xs": theme.Space.XS, "sm": theme.Space.SM,
         "md": theme.Space.MD, "lg": theme.Space.LG, "xl": theme.Space.XL,
         "card": theme.Space.CARD_GAP, "page": theme.Space.PAGE_PAD}

_PADS = dict(_GAPS, card=theme.Space.CARD_PAD, page=theme.Space.PAGE_PAD,
             nav=theme.Space.NAV_PAD)


def _gap(name: str | int) -> int:
    return name if isinstance(name, int) else _GAPS[name]


def _pad(name: str | int) -> int:
    return name if isinstance(name, int) else _PADS[name]


def vbox(parent: QWidget | None = None, *, gap: str | int = "md",
         pad: str | int = "none") -> QVBoxLayout:
    lay = QVBoxLayout(parent) if parent is not None else QVBoxLayout()
    lay.setSpacing(_gap(gap))
    p = _pad(pad)
    lay.setContentsMargins(p, p, p, p)
    return lay


def hbox(parent: QWidget | None = None, *, gap: str | int = "md",
         pad: str | int = "none") -> QHBoxLayout:
    lay = QHBoxLayout(parent) if parent is not None else QHBoxLayout()
    lay.setSpacing(_gap(gap))
    p = _pad(pad)
    lay.setContentsMargins(p, p, p, p)
    return lay


def restyle(root: QWidget) -> None:
    """切换配色后让整棵树重新取样式。

    Qt 的 QSS 是**在 polish 时算好存起来**的:只换 QApplication 的样式表,
    已经 polish 过的控件不会自动重算带动态属性的规则。但 ``theme.apply()``
    重新 setStyleSheet 时 Qt **本来就会 re-polish 全部控件** —— 再对每颗
    控件手动 unpolish/polish 是把同一遍工作做两次,红光切换才会"感觉卡"
    (用户验收:切换的速度)。这里只补 QSS 全局刷新覆盖不到的两种控件:
    带动态属性(kind/tone/flat)的和所有画布(update 触发重绘取新色)。
    """
    stack = [root]
    while stack:
        w = stack.pop()
        if (w.property("kind") is not None or w.property("tone") is not None
                or w.property("flat") is not None):
            st = w.style()
            st.unpolish(w)
            st.polish(w)
        w.update()
        stack.extend(w.findChildren(QWidget, options=Qt.FindDirectChildrenOnly))


def set_prop(w: QWidget, name: str, value) -> None:
    """改动态属性并立刻重新取样式(不 repolish 的话 QSS 选择器不会重算)。"""
    if w.property(name) == value:
        return
    w.setProperty(name, value)
    w.style().unpolish(w)
    w.style().polish(w)


# ------------------------------------------------------------------ 焦点来源

#: 最近一次 `FocusIn` 的 reason(见 :class:`_FocusTracker`)
_LAST_FOCUS_REASON: list = [Qt.OtherFocusReason]
_TRACKER: "_FocusTracker | None" = None


class _FocusTracker(QObject):
    """记住最近一次 `FocusIn` 的 reason。

    **为什么需要它:** `QWidget` 没有公开的 `focusReason()` —— 那个值只活在
    `QFocusEvent` 里(PySide6 里 `widget.focusReason()` 直接 `AttributeError`)。
    卡片的焦点环要区分"Tab 送进来的"和"鼠标点进来的",所以只能在应用级拦一眼。

    只读不吞(`return False`),只在 `FocusIn` 时写一个枚举,别的原样放行。
    """

    def eventFilter(self, obj, event) -> bool:      # noqa: N802 - Qt 命名
        if event.type() == QEvent.FocusIn:
            _LAST_FOCUS_REASON[0] = event.reason()
        return False


def last_focus_reason():
    """最近一次焦点变化的 ``Qt.FocusReason``。"""
    return _LAST_FOCUS_REASON[0]


def _ensure_focus_tracker(app) -> None:
    """装一次就够,所有 `Card` 共用这一枚(全局 state,不按实例复制)。"""
    global _TRACKER
    if _TRACKER is None:
        _TRACKER = _FocusTracker(app)
        app.installEventFilter(_TRACKER)


# ------------------------------------------------------------------ 文字

def label(text: str = "", *, role: str = "body", tone: str | None = None,
          wrap: bool = False, tip: str = "") -> QLabel:
    lb = QLabel(text)
    lb.setProperty("role", role)
    if tone:
        lb.setProperty("tone", theme.tone_name(tone))
    lb.setWordWrap(wrap)
    if tip:
        lb.setToolTip(tip)
    lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lb


#: 允许换行的位置(插零宽空格用)。ASIAIR 的文件名就是靠这几个符号分段的。
_BREAK_AFTER = "_-."


#: `glyph_px` 的结果缓存 —— 每次 paint 都量两遍字体度量太亏(一屏几十行)。
_GLYPH_PX: dict[tuple[str, int, str], int] = {}


def _qt_measure(ch: str, base: QFont, px: int) -> tuple[int, int]:
    """在字号 ``px`` 下量一个字的 ``(墨高, 步进宽)``。"""
    probe = QFont(base)
    probe.setPixelSize(int(px))
    fm = QFontMetrics(probe)
    return fm.tightBoundingRect(ch).height(), fm.horizontalAdvance(ch)


def glyph_px(ch: str, target_ink: int, base: QFont, max_w: int = 0,
             measure=None) -> int:
    """把符号的**墨迹**放到 ``target_ink`` 那么高,返回该用多大的字号。

    独立验收量出来:老 UI 的 `FontIcon` 墨迹 17×16 px,Qt 这边 9×9 —— 差
    约 40% 线性,看起来"明显小于文字的一个小点"。第一版的修法是把字号从
    12 抬到 16,**只修对了一半**:`▢▣▤◉◍` 这些几何符号在正文字体里的墨占比
    只有 em 的一半左右(advance 也只有半个 em),抬字号抬不动那个比例。

    所以不写死字号,**按量到的墨高反算**。这样换字体、换平台、换缩放都不用
    重新调常量 —— 而写死常量在另一台机器上就是另一个大小,还没人会发现。

    ``measure(ch, base, px) -> (墨高, 步进宽)`` 可以换掉。**这不是为了好看,
    是为了测得动**:offscreen 平台的字体库对每个字都返回"墨高 = em",于是
    放大分支永远走不到,几条断言全部空转(反向验证里活了三条才发现)。

    夹在 ``[target, 3×target]``:量不到时退回 target,不至于放成一个巨大方块。
    """
    key = (ch, int(target_ink), f"{base.family()}|{int(max_w)}")
    if measure is None:
        got = _GLYPH_PX.get(key)
        if got is not None:
            return got
        measure = _qt_measure
    target = int(target_ink)
    ink, _adv = measure(ch, base, target)
    if ink <= 0:
        out = target
    else:
        out = max(target, min(target * 3, round(target * target / ink)))
    # **放大之后还得放得下。** 列宽是硬约束:advance 超过可用宽度时
    # `elidedText` 会把整个符号换成一个省略号 —— 那比小一点糟得多。
    if max_w > 0:
        while out > target and measure(ch, base, out)[1] > max_w:
            out -= 1
    _GLYPH_PX[key] = out
    return out


def nav_glyph_icon(sym: str, color: QColor) -> "QIcon":
    """侧边栏导航的图标:**先按图标键取矢量图标,取不到再退回字符绘制**。

    原来导航项是一整串文字 `"  ▣   浏览"`,符号的墨迹只占半个 em,于是
    一列下来是九个大小不一的小点,文字也**对不齐**(每个符号的步进宽不同)。
    改成图标之后,图标列宽度由 ``setIconSize`` 钉死,文字自然对齐。

    现在是两套并存:

    * ``sym`` 是 :mod:`astro_smb_qt.icons` 里的键(``"browse"``) → 画那套
      16×16 线性图标;
    * 否则按老路把 ``sym`` 当 BMP 字符画 —— 用 :func:`glyph_px` 按墨迹反算字号。

    **签名不变**,`SideNav` 与 `shell` 的调用处一个字都不用改,符号表因此可以
    一批批往图标表上迁;迁移中途某个键拼错了,表现是"那个图标还是老样子",
    而不是空白。
    """
    box = theme.Font.ICON + 4
    if sym in icons.ICONS:
        # 图标按 16×16 栅格画,盒子给 20 → 四周各留 2px,与老符号的视觉大小一致
        return icons.icon(sym, theme.Metrics.ICON_BOX, color)
    scale = 2                      # 位图按 2 倍画,高 DPI 下不糊
    base = QFont()
    px = glyph_px(sym, theme.Font.ICON - 2, base)
    pm = QPixmap(box * scale, box * scale)
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(float(scale))
    p = QPainter(pm)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    f = QFont(base)
    f.setPixelSize(px)
    p.setFont(f)
    p.setPen(QPen(color))
    p.drawText(QRect(0, 0, box, box), Qt.AlignCenter, sym)
    p.end()
    return QIcon(pm)


def breakable(text: str) -> str:
    """在 ``_ - .`` 之后插零宽空格,让长串能换行。

    QLabel 的 ``setWordWrap`` **只在空格处断行**。ASIAIR 的文件名
    ``Light_IC 4603_300.0s_Bin1_4C_20260725-202016_276deg_0001.fit`` 只有一个
    空格,后半截 54 个字符是一个"词" —— 于是标签的最小宽度就是那 54 个字符,
    详情栏放不下,右边直接**截掉**(序号和角度正好在被截的那一段,而那是
    区分同一目标几十张 sub 的唯一信息)。老 UI 的 TextBlock 是按字符断的,
    断点恰好落在下划线上,这里用零宽空格复现同一处断法。

    代价:选中复制会带上零宽空格。文件路径请走「复制路径」按钮。
    """
    out = []
    for ch in str(text):
        out.append(ch)
        if ch in _BREAK_AFTER:
            out.append("​")
    return "".join(out)


def show_if(w: QWidget, cond) -> None:
    """按条件显示/隐藏。**绝不给无父控件调 `setVisible(True)`。**

    Qt 里**无父控件就是顶层窗口** —— 对它 `show()` 会让它带着标题栏和
    最小化/关闭按钮在屏幕上闪一帧,然后在被 `addWidget` 收进布局时消失。
    真机症状:某些操作会"迅速弹一堆在一个位置的小框框又秒级消失"
    (用户原话)。构造期就 `setVisible(bool(text))` 的件全中招 ——
    详情面板一次要建七八个徽章/胶囊,于是就闪成一片。

    加进布局之后控件本来就是可见的,压根不需要显式 show;真正需要的只有
    "隐藏",而 `setVisible(False)` 对无父控件是安全的。
    """
    if cond:
        if w.parent() is not None:
            w.setVisible(True)
    else:
        w.setVisible(False)


def wrap(layout) -> QWidget:
    """把一个布局套进一个 `QWidget` —— 这样才能整块 `show_if` 掉。

    布局本身没有可见性:`QVBoxLayout` 上没有 `setVisible`,想整块藏起来
    只能藏它的宿主控件。
    """
    host = QWidget()
    host.setLayout(layout)
    return host


def group_title(text: str) -> QLabel:
    """分组小标题(边栏那种全大写小字灰标题)。"""
    return label(text.upper(), role="group")


def pen(color, width: float = 1.0, *, dash=None) -> QPen:
    """给自绘控件用的画笔。

    **页面不许自己造 QPen/QColor** —— 自己造的颜色会绕过红光模式的映射
    (`test_page_does_not_construct_colors` 盯着这条)。要画线就来这里取。
    """
    p = QPen(QColor(color), float(width))
    if dash:
        p.setDashPattern([float(x) for x in dash])
    return p


class Divider(QFrame):
    def __init__(self, horizontal: bool = True, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Divider")
        if horizontal:
            self.setFixedHeight(1)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        else:
            self.setFixedWidth(1)
            self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)


# ------------------------------------------------------------------ 胶囊

class StatusChip(QLabel):
    """卡右上角那种状态胶囊(``3/3`` / ``不可用`` / ``SMB 3.1.1``)。"""

    def __init__(self, text: str = "", tone: str | None = None,
                 parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("Chip")
        self.setAlignment(Qt.AlignCenter)
        # 不给 Fixed 的话它会跟着行高拉伸成一根竖条(真机截图上就是那样);
        # 空文本时直接隐藏,免得留一个没有内容的小圆角块。
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        show_if(self, text)
        self.set_tone(tone)

    def set_tone(self, tone: str | None) -> None:
        set_prop(self, "tone", theme.tone_name(tone))

    def set(self, text: str, tone: str | None = None) -> None:
        self.setText(text)
        self.set_tone(tone)
        show_if(self, text)


# ------------------------------------------------------------------ 按钮

def button(text: str, *, kind: str = "default", icon: str = "",
           on_click: Callable[[], Any] | None = None,
           tip: str = "", enabled: bool = True) -> QPushButton:
    """``icon`` 是 :mod:`astro_smb_qt.icons` 里的图标键。

    颜色跟着按钮的种类走:主按钮(实心强调底)上用 ``ON_ACCENT``,
    其余用 ``TEXT_DIM`` —— 图标模块只收颜色参数,这样红光模式下
    图标自动跟着变红,不需要任何按模式准备的资源。
    """
    b = QPushButton(text)
    if icon:
        from astro_smb_qt import icons

        color = theme.Q.ON_ACCENT if kind == "primary" else theme.Q.TEXT_DIM
        b.setIcon(icons.icon(icon, theme.Metrics.ICON_BOX, color))
        b.setIconSize(QSize(theme.Metrics.ICON_BOX, theme.Metrics.ICON_BOX))
    if kind != "default":
        b.setProperty("kind", kind)
    b.setCursor(Qt.PointingHandCursor)
    b.setEnabled(enabled)
    if tip:
        b.setToolTip(tip)
    if on_click is not None:
        b.clicked.connect(lambda *_: on_click())
    return b


def line_edit(placeholder: str = "", text: str = "",
              on_return: Callable[[], Any] | None = None) -> QLineEdit:
    e = QLineEdit(text)
    e.setPlaceholderText(placeholder)
    if on_return is not None:
        e.returnPressed.connect(lambda *_: on_return())
    return e


def combo(items: Iterable[str] = (), *, index: int = 0,
          on_change: Callable[[int], Any] | None = None) -> QComboBox:
    cb = QComboBox()
    cb.addItems(list(items))
    if 0 <= index < cb.count():
        cb.setCurrentIndex(index)
    if on_change is not None:
        cb.currentIndexChanged.connect(lambda i: on_change(int(i)))
    return cb


#: 下拉箭头 + 内边距,量文字之外还得留出来
COMBO_CHROME = 34


def _iter_points(points) -> list:
    """把"一堆点"安全地摊成可迭代 —— **不对它做真值判断**。

    ``None`` 与空都给空列表;numpy 数组、列表、元组一视同仁。
    这个函数存在的唯一理由是 `points or ()` 会把 numpy 数组炸掉,
    而那正是真实调用方给的类型。
    """
    if points is None:
        return []
    try:
        return list(points)
    except TypeError:
        return []


def fit_combo(cb: QComboBox, items: Iterable[str] = ()) -> None:
    """按**真实项文字**定下拉的宽度下限。

    QComboBox 默认 ``AdjustToContentsOnFirstShow``:项是构造之后才
    ``addItems()`` 填进去的,尺寸不会跟着重算 —— 于是收起状态把内容截掉。
    夜次项形如 "2026-07-29 · 2 目标 · 59 帧",截掉的正好是帧数,
    而帧数就是加它的理由。

    **两种写死都是错的**:150px 不够;改成写死 210px 在 9pt 下要 288px 才够
    (全量测试里为此挂过一次)。字宽随字体与 DPI 变,只能拿当前字体去量。

    这个函数在共享层而不是某一页里,是因为它已经是**第二**个页面踩同一个坑了
    (3D 天球先踩,拍摄记录同款下拉照样被截)。
    """
    cb.setSizeAdjustPolicy(QComboBox.AdjustToContents)
    texts = [str(s) for s in items]
    if not texts:
        texts = [cb.itemText(i) for i in range(cb.count())]
    fm = cb.fontMetrics()
    need = max((fm.horizontalAdvance(s) for s in texts), default=0)
    cb.setMinimumWidth(need + COMBO_CHROME)


def check(text: str, *, on: bool = False,
          on_change: Callable[[bool], Any] | None = None) -> QCheckBox:
    cb = QCheckBox(text)
    cb.setChecked(on)
    if on_change is not None:
        cb.toggled.connect(lambda v: on_change(bool(v)))
    return cb


# ------------------------------------------------------------------ 卡片

class SectionTitle(QWidget):
    """标题 + 下面一行小字副标题,标题左侧一道 3px 强调色竖条。"""

    def __init__(self, title: str, subtitle: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        row = hbox(self, gap="sm")
        self._bar = QFrame()
        self._bar.setObjectName("CardHeaderBar")
        self._bar.setFixedWidth(theme.ACCENT_BAR_W)
        self._bar.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        row.addWidget(self._bar)
        col = vbox(gap="none")
        self._title = label(title, role="title")
        self._sub = label(subtitle, role="subtitle", wrap=True)
        # **副标题不再占一行**:原生桌面软件的做法是把解释藏进 tooltip
        # (用户验收:界面文字太多)—— 说明文字还在,悬停才可见。
        show_if(self._sub, False)
        self._title.setToolTip(subtitle)
        self.setToolTip(subtitle)
        col.addWidget(self._title)
        col.addWidget(self._sub)
        # **文字列吃掉剩余宽度**,不是末尾加个 stretch。加 stretch 的话
        # 带换行的副标题只拿到自己的最小宽度,一句短话会被折成两行、
        # 而且断在词中间(真机截图上"选中一个文件查看拍/摄参数")。
        row.addLayout(col, 1)

    def set_title(self, text: str) -> None:
        self._title.setText(text)

    def set_subtitle(self, text: str) -> None:
        self._sub.setText(text)
        show_if(self._sub, text)


class Card(QFrame):
    """卡片 —— 界面的基本单位。

    卡头 = 标题 + 副标题 + 右上角状态胶囊。内容加到 :attr:`body`。

    **焦点环是叠上来的,不是画在 border 上。** 卡内控件(搜索框、下拉、滑杆)
    Tab 进来时,整张卡应该有一圈 2px 的 `ACCENT` 环告诉用户"焦点在这一片里"。
    直接给 `#Card` 加 `border` 会让卡的内边距变 1px,里面所有东西跟着抖 ——
    一屏五六张卡,那一下整页都在动。所以这里放一层透明的 `#FocusRing` 子控件:
    不参与布局(几何自己跟 `resizeEvent`),鼠标穿透,平时 `hide()`,
    只在**键盘**把焦点送进卡内时显形。

    **只认键盘(Tab / Backtab / 快捷键)。** 鼠标点进卡里的输入框不该点亮
    整张卡的环 —— 那是噪音;而键盘用户恰恰只有这一条线索。
    """

    def __init__(self, title: str = "", subtitle: str = "", *,
                 chip: str = "", chip_tone: str | None = None,
                 flat: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Card")
        if flat:
            self.setProperty("flat", "true")
        outer = vbox(self, gap="card", pad="card")
        self._head = None
        self.chip = StatusChip(chip, chip_tone)
        show_if(self.chip, chip)
        if title:
            head = hbox(gap="sm")
            self._head = SectionTitle(title, subtitle)
            head.addWidget(self._head, 1)
            head.addWidget(self.chip, 0, Qt.AlignTop | Qt.AlignRight)
            outer.addLayout(head)
        self.body = vbox(gap="sm")
        outer.addLayout(self.body, 1)
        # 焦点环要建在 body 之后 —— 它是最后加的子控件,天然盖在最上层
        self._ring = QWidget(self)
        self._ring.setObjectName("FocusRing")
        self._ring.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._ring.setFocusPolicy(Qt.NoFocus)
        self._ring.hide()
        app = QApplication.instance()
        if isinstance(app, QApplication):
            _ensure_focus_tracker(app)
            # 槽是 self 的绑定方法,self 析构时 Qt 自己断 —— 不会泄漏
            app.focusChanged.connect(self._on_focus_changed)

    # -- 焦点环 -------------------------------------------------------
    def _on_focus_changed(self, _old, new) -> None:
        """焦点进出本卡。**鼠标不点亮**,但只要环已亮着,卡内换控件就保持。"""
        if new is None or not (new is self or self.isAncestorOf(new)):
            self._set_ring(False)
            return
        if last_focus_reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason,
                                   Qt.ShortcutFocusReason):
            self._set_ring(True)

    def _set_ring(self, on: bool) -> None:
        if not hasattr(self, "_ring") or on == self._ring.isVisible():
            return
        if on:
            # 内缩 1px:压在卡片自己那圈 1px `BORDER` 里面,不是盖住它
            self._ring.setGeometry(self.rect().adjusted(1, 1, -1, -1))
            self._ring.raise_()
            self._ring.show()
        else:
            self._ring.hide()

    def resizeEvent(self, event) -> None:      # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        if hasattr(self, "_ring"):
            self._ring.setGeometry(self.rect().adjusted(1, 1, -1, -1))

    # -- 便捷 ---------------------------------------------------------
    def add(self, w: QWidget, stretch: int = 0) -> QWidget:
        self.body.addWidget(w, stretch)
        return w

    def add_layout(self, lay, stretch: int = 0):
        self.body.addLayout(lay, stretch)
        return lay

    def add_stretch(self, n: int = 1) -> None:
        self.body.addStretch(n)

    def set_title(self, text: str) -> None:
        if self._head is not None:
            self._head.set_title(text)

    def set_subtitle(self, text: str) -> None:
        if self._head is not None:
            self._head.set_subtitle(text)

    def set_chip(self, text: str, tone: str | None = None) -> None:
        self.chip.set(text, tone)

    def clear_body(self) -> None:
        _clear_layout(self.body)


def _clear_layout(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())




def load_pixmap(path) -> "QPixmap | None":
    """读一张图。**读不出来而且它在我们的缓存目录里,就删掉它。**

    缓存里出现过读不出来的 PNG(并发写同一个临时文件导致的交错内容,
    已在 `skymap` / `preview` 那边修掉)。但**已经坏在盘上的那些不会自己
    好** —— 每次用到都是 libpng 往 stderr 刷一行 `IDAT: CRC error`,
    界面上那块空着,而且永远空着:代码只判 `isNull()` 然后放弃,
    从不重建。

    删掉就等于让下一次请求重新生成。只对缓存目录里的文件这么干 ——
    用户自己的图不许碰。
    """
    from PySide6.QtGui import QPixmap

    p = str(path)
    pix = QPixmap(p)
    if not pix.isNull():
        return pix
    try:
        from astro_smb_app.preview import cache_dir
        from astro_smb_app.skymap import skymap_dir

        f = Path(p).resolve()
        for root in (cache_dir(), skymap_dir()):
            if f.is_relative_to(Path(root).resolve()):
                f.unlink(missing_ok=True)
                log.warning(_("缓存图读不出来,已删除以便重建: %s"), f.name)
                break
    except (OSError, ValueError, ImportError):
        pass
    return None

def confirm(parent, title: str, message: str, *,
            ok_text: str | None = None,
            cancel_text: str | None = None) -> bool:
    """二次确认。**破坏性动作与要花钱/花流量的动作都得走它。**

    - 默认按钮是「取消」—— 一路回车不该把 8 MB 下载或一次删除点掉。
    - 按钮文案**说清楚要干什么**(「删除」而不是「确定」)。
      `QMessageBox.question` 给的是英文 Yes/No,而 "Yes" 不告诉你 Yes 什么。

    **这里是唯一一份。** 原来它只长在 `Page` 上,于是 `Shell` 里那句
    `self.confirm(...)` 直接 `AttributeError` —— 而那是**语言切换**唯一的
    出口,点一下就崩。写的时候照着页面的写法抄了调用,没查过 Shell 有没有
    这个方法;测试断言的是那个框的**文案**,压根没走到弹框这一步。
    """
    from PySide6.QtWidgets import QMessageBox

    # **默认值不能写成 `ok_text=_("确定")`** —— 函数默认值是 `def` 执行时
    # (也就是 import 时)求值的,和模块级常量一样会把翻译冻住。
    ok_text = _("确定") if ok_text is None else ok_text
    cancel_text = _("取消") if cancel_text is None else cancel_text
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(message)
    ok = box.addButton(ok_text, QMessageBox.AcceptRole)
    cancel = box.addButton(cancel_text, QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.exec()
    return box.clickedButton() is ok


class Dialog(QDialog):
    """模态层。

    大图/长内容用它而不是塞进页面 —— 页内覆盖层在 Qt 上要自己处理 z 序、
    焦点与 Esc,而这些 QDialog 都是现成的。破坏性操作的确认走
    ``QMessageBox``(真模态,用户没法无视它去点别的)。
    """

    def __init__(self, parent: QWidget | None = None, title: str = ""):
        super().__init__(parent)
        self.setObjectName("Root")
        if title:
            self.setWindowTitle(title)
        self.setModal(True)


class Inset(QFrame):
    """卡内再嵌一层的浅底块(详情分组、代码块那种)。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Inset")
        self.body = vbox(self, gap="xs", pad="sm")


# ------------------------------------------------------------------ 指标

class MetricRow(QWidget):
    """一行键值:左标签(灰)右值。详情面板里成片地用。"""

    def __init__(self, key: str, value: str = "", *, tone: str | None = None,
                 note: str = "", mono: bool = False,
                 parent: QWidget | None = None):
        super().__init__(parent)
        row = hbox(self, gap="sm")
        self._k = label(key, role="subtitle")
        self._k.setMinimumWidth(84)
        self._v = label(value, role="mono" if mono else "body", tone=tone,
                        wrap=True)
        self._n = label(note, role="faint")
        show_if(self._n, note)
        row.addWidget(self._k, 0, Qt.AlignTop)
        row.addWidget(self._v, 1)
        row.addWidget(self._n, 0, Qt.AlignTop)

    def set_value(self, text: str, tone: str | None = None) -> None:
        self._v.setText(text)
        set_prop(self._v, "tone", theme.tone_name(tone))


class VStat(QWidget):
    """上下两行的小读数:小字键 + 值。窄侧栏专用(横排的键值见 MetricRow)。

    横排 MetricRow 的键列最小 84px,放进 150px 侧栏后值只剩六十来像素,
    一句"23 颗 · FWHM 3.24px"会折成三行。竖排把这个约束去掉:
    键吃掉一行,值吃满整宽。
    """

    def __init__(self, key: str, value: str = "—", *, mono: bool = True,
                 parent: QWidget | None = None):
        super().__init__(parent)
        col = vbox(self, gap="none")
        col.addWidget(label(key, role="faint"))
        self._v = label(value, role="mono" if mono else "body", wrap=True)
        col.addWidget(self._v)

    def set_value(self, text: str, tone: str | None = None) -> None:
        self._v.setText(text)
        set_prop(self._v, "tone", theme.tone_name(tone))


class TextDialog(QDialog):
    """一段可滚动、可全选复制的等宽长文本(完整 FITS 头就是它)。

    **不做成详情面板里的一段**:一张 light 帧有几十张卡片,摊在面板里会把
    上面那几组判读整个顶出可视区(老 UI 同款,那边是折叠的)。
    """

    def __init__(self, parent, title: str, text: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(720, 560)
        col = vbox(self, gap="sm", pad="card")
        scroll = Scroll(gap="none")
        lb = label(text, role="mono", wrap=False)
        lb.setTextInteractionFlags(Qt.TextSelectableByMouse
                                   | Qt.TextSelectableByKeyboard)
        scroll.body.addWidget(lb)
        scroll.body.addStretch(1)
        col.addWidget(scroll, 1)
        row = hbox(gap="sm")
        row.addStretch(1)
        row.addWidget(button(_("关闭"), on_click=self.accept))
        col.addLayout(row)


class GroupHeader(QWidget):
    """分组标题:图标 + 名字 + 右侧一道横线。

    老 UI 的详情面板就是这么分组的(★ 目标 / ◔ 光学 / ▣ 相机 …),那道横线
    很重要 —— 没有它,四组几十行键值就是一片没有边界的文字,眼睛找不到落点。
    Qt 这边原来只有一行小灰字。

    **图标不用 Segoe MDL2 的私用区码位。** 共享层给的 glyph 是
    ``\\ue735`` 那种,Windows 上有字体、macOS/Linux 上是一个方框。
    这里把它换成 BMP 字符(:data:`SEGOE_GLYPHS`),三个平台都画得出来。

    **按 glyph 换,不按组名查。** 原来是 ``GROUP_GLYPHS[组名]`` —— 而组名是
    共享层给的**显示文本**,会被翻译;一翻,每一组的图标都退回一个点,
    不报错、也不违反任何契约。glyph 是私用区码位,与语言无关。
    页面自己写死的标题(「影像结构」这类)直接传 BMP 字符,原样用。
    """

    def __init__(self, name: str, glyph: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        row = hbox(self, gap="sm")
        glyph = SEGOE_GLYPHS.get(glyph, glyph or "·")
        self._g = label(glyph, role="group")
        self._t = label(name, role="group")
        row.addWidget(self._g)
        row.addWidget(self._t)
        row.addWidget(Divider(True), 1)


#: Segoe MDL2 私用区码位 → BMP 图标。共享层给的是前者,跨平台画不出来。
#:
#: **键是码位不是组名。** 组名会被翻译,码位不会 —— 见 `GroupHeader` 的说明。
#: 多个组共用一个码位是正常的(`_GRP_PLACE` 与 `_GRP_NET` 都是 Globe),
#: 那本来就是"同一个图标"的意思。
SEGOE_GLYPHS = {
    "": "★",   # FavoriteStarFill —— 目标 / ZWO 特征
    "": "◎",   # View —— 光学
    "": "▣",   # Camera —— 相机
    "": "◷",   # Calendar —— 时间与位置 / 记录
    "": "▤",   # Document —— 文件
    "": "▸",   # Globe —— 位置 / 网络
    "": "▥",   # 磁盘
    "": "▩",   # 容量
}

#: 页面自己写死的组标题用的 BMP 图标(共享层不产出这几组)
GLYPH_SKY = "◍"        # 全天位置
GLYPH_STRUCTURE = "▦"  # 影像结构
GLYPH_SOLVE = "✧"      # 板解算
GLYPH_STATS = "▤"      # 段统计


class TimelineRow(QWidget):
    """事件时间线的一行:``[时刻列 | 轨道列(标记+连接竖线) | 卡片列]``。

    老 UI 的详情面板就是这个形状。Qt 这边原来把 时刻/标题/副标题 用 ``·``
    串成**一行字符串**扔进一个普通 label —— 于是三样东西一起没了:

    * ``level`` 的状态色(完成绿 / 暂停琥珀 / 截断红),看不出哪一步出了事;
    * ``kind``:目标块边界在老 UI 是**方旗**、其余是圆点,分不出层级;
    * ``progress``:Shooting 组的"实拍/计划"迷你进度条,那是"这组拍够了没有"
      的唯一直观读法。

    连接竖线首行不画上半、末行不画下半 —— 否则时间线两端各挂一截断头。
    """

    #: 时刻列宽。等宽字体下 ``23:59:59`` 正好放得下,再窄就换行。
    T_COL = 62
    #: 轨道列宽(标记 9px + 两边留白)
    RAIL_COL = 14
    MARK = 9

    def __init__(self, item: dict, *, first: bool = False, last: bool = False,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._level = str(item.get("level") or "info")
        self._kind = str(item.get("kind") or "info")
        self._first, self._last = bool(first), bool(last)

        row = hbox(self, gap="sm")
        when = str(item.get("when") or "")
        when2 = str(item.get("when2") or "")
        t = label(f"{when}\n{when2}" if when2 else when, role="mono")
        t.setFixedWidth(self.T_COL)
        t.setAlignment(Qt.AlignRight | Qt.AlignTop)
        row.addWidget(t)

        # 轨道列是**自绘**的:标记要跟着卡片顶部对齐,而竖线要贯穿整行高度 ——
        # 用控件拼的话行高一变就对不齐。
        self._rail = _RailStrip(self)
        self._rail.setFixedWidth(self.RAIL_COL)
        row.addWidget(self._rail)

        card = QWidget()
        card.setObjectName("TimelineCard")
        col = vbox(card, gap="xs", pad="sm")
        col.addWidget(label(str(item.get("title") or ""), role="strong",
                            wrap=True))
        if item.get("subtitle"):
            col.addWidget(label(str(item["subtitle"]), role="subtitle",
                                wrap=True))
        prog = item.get("progress")
        if prog:
            actual, planned = prog
            frac = (min(1.0, actual / planned) if planned else 0.0)
            bar = hbox(gap="sm")
            # 拍够了绿、没拍够琥珀 —— 与老 UI 同一条判读
            g = Gauge(frac, tone="ok" if actual >= planned else "warn")
            g.setFixedWidth(120)
            bar.addWidget(g)
            bar.addWidget(label(f"{actual}/{planned}", role="faint"))
            bar.addStretch(1)
            col.addLayout(bar)
        row.addWidget(card, 1)

    def rail_geometry(self) -> tuple[str, str, bool, bool]:
        """给 :class:`_RailStrip` 用的四元组,顺带方便测试读取。"""
        return self._level, self._kind, self._first, self._last


class _RailStrip(QWidget):
    """时间线左侧那条轨道:上连接线 + 状态色标记 + 下连接线。"""

    def paintEvent(self, ev) -> None:  # noqa: N802
        row = self.parent()
        if not isinstance(row, TimelineRow):
            return
        level, kind, first, last = row.rail_geometry()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cx = self.width() / 2.0
        top = 12.0                      # 标记中心离顶部的距离,与卡片首行齐平
        m = float(TimelineRow.MARK)
        p.setPen(pen(theme.Q.BORDER, 2.0))
        if not first:
            p.drawLine(QPointF(cx, 0.0), QPointF(cx, top - m / 2.0))
        if not last:
            p.drawLine(QPointF(cx, top + m / 2.0),
                       QPointF(cx, float(self.height())))
        col = QColor(theme.tone_color(level) or theme.Q.TEXT_DIM)
        box = QRectF(cx - m / 2.0, top - m / 2.0, m, m)
        path = QPainterPath()
        if kind == "block":
            path.addRoundedRect(box, 2.0, 2.0)   # 块边界 = 方旗
        else:
            path.addEllipse(box)                 # 其余 = 圆点
        p.fillPath(path, col)


class TimelineGap(QWidget):
    """两条事件之间的"空了 N 分钟"分隔 —— 居中小字,没有卡片。

    间隙本身就是这一页要回答的问题之一(损失了多少时间),画成普通条目会
    让它看起来像"又发生了一件事"。
    """

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        row = hbox(self, gap="sm")
        row.addStretch(1)
        row.addWidget(label(f"—  {text}  —", role="faint"))
        row.addStretch(1)


#: 高度角量尺的刻度:(高度角, 图标, 说明)。
#:
#: **刻度落在语义阈值上,不是均分。** 20° 与 40° 正是
#: :func:`astro_smb_app.views.browser._alt_tone` 换色的两个界:填充停在雾号
#: 之前就是"低空",越过星号才是"通透"。均分成 30/60 好看,但那样刻度
#: 只是尺子,解释不了颜色为什么变。
ALT_TICKS: tuple[tuple[float, str, str], ...] = (
    (0.0, "horizon", N_("地平线")),
    (20.0, "haze", N_("20° 以下:大气量大,低空")),
    (40.0, "star", N_("40° 以上:通透")),
    (90.0, "zenith", N_("天顶")),
)


def alt_icon(p: QPainter, kind: str, box: QRectF, color: QColor) -> None:
    """在 ``box`` 里画一个天文线稿小图标。

    **线稿而不是字符。** 这里不能用 emoji(那是星平面字符,本仓库另有一处
    坑),而 `☀`/`★` 这类 BMP 符号在 10px 上糊成一团黑;自己画线条才在
    小尺寸下立得住,也才跟得上三档配色。
    """
    pen = QPen(color)
    pen.setWidthF(1.2)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    x, y, w, h = box.x(), box.y(), box.width(), box.height()
    cx, cy = x + w / 2.0, y + h / 2.0
    if kind == "horizon":
        # 地平线:一条基线 + 压在线上的半轮(天体正在升起/落下)
        p.drawLine(QPointF(x, y + h - 1), QPointF(x + w, y + h - 1))
        p.drawArc(QRectF(cx - w * 0.3, y + h - 1 - w * 0.3, w * 0.6, w * 0.6),
                  0, 180 * 16)
    elif kind == "haze":
        # 大气/低空:三条横纹**越往下越长** —— 贴着地平线越厚的那层浑浊。
        # 三条等长会读成菜单图标,长度必须单调变化才像"越近地平越浑"。
        for i, frac in enumerate((0.45, 0.7, 0.95)):
            yy = y + h * (0.3 + 0.24 * i)
            p.drawLine(QPointF(cx - w * frac / 2.0, yy),
                       QPointF(cx + w * frac / 2.0, yy))
    elif kind == "star":
        # 通透:四芒星(两条交叉线 + 中心点),小尺寸下比五角星干净
        p.drawLine(QPointF(cx, y + h * 0.1), QPointF(cx, y + h * 0.9))
        p.drawLine(QPointF(x + w * 0.1, cy), QPointF(x + w * 0.9, cy))
        p.drawLine(QPointF(cx - w * 0.22, cy - h * 0.22),
                   QPointF(cx + w * 0.22, cy + h * 0.22))
        p.drawLine(QPointF(cx - w * 0.22, cy + h * 0.22),
                   QPointF(cx + w * 0.22, cy - h * 0.22))
    elif kind == "zenith":
        # 天顶:圆圈 + 圆心点 + 头顶一道竖(正上方)。竖线要够长才读得出
        # "从头顶直下"这层意思 —— 太短就只剩一个准星。
        p.drawEllipse(QRectF(cx - w * 0.26, cy - w * 0.26, w * 0.52, w * 0.52))
        p.drawLine(QPointF(cx, y), QPointF(cx, cy - w * 0.34))
        p.setBrush(color)
        p.drawEllipse(QRectF(cx - 1.1, cy - 1.1, 2.2, 2.2))
        p.setBrush(Qt.NoBrush)


class Gauge(QWidget):
    """一根 0–1 的横条 + 刻度标注。高度角那条就是它。

    老 UI 里高度角是"数字 + 一条量条",量条让"35° 到底算高还是低"一眼可判;
    Qt 这边只把数字搬过来了,共享层元组里那个 ``('altbar', 35.4)`` 被丢掉。

    两种标注二选一:``lo``/``hi`` 是两端的文字(卷容量那条用),``ticks``
    是刻度 + 线稿图标(高度角那条用,见 :data:`ALT_TICKS`)。
    """

    H = 6
    #: 图标格子边长
    ICON = 11

    def __init__(self, frac: float, *, tone: str | None = None,
                 lo: str = "", hi: str = "",
                 ticks: Sequence[tuple[float, str, str]] | None = None,
                 span: float = 1.0, parent: QWidget | None = None):
        super().__init__(parent)
        self._frac = max(0.0, min(1.0, float(frac)))
        self._tone = tone
        self._ticks = tuple(ticks or ())
        self._span = float(span) or 1.0
        foot = (self.ICON + 4) if self._ticks else (12 if (lo or hi) else 0)
        self.setFixedHeight(self.H + foot)
        self.setMinimumWidth(90)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._lo, self._hi = lo, hi

    def set_frac(self, frac: float, *, tone: str | None = None) -> None:
        """就地改值。**别重建控件** —— 卷容量那条每换一次共享就要更新,
        重建会让它在布局里跳一下。"""
        self._frac = max(0.0, min(1.0, float(frac)))
        self._tone = tone
        self.update()

    def paintEvent(self, ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        track = QRectF(0, 0, w, self.H)
        path = QPainterPath()
        path.addRoundedRect(track, self.H / 2.0, self.H / 2.0)
        p.fillPath(path, QColor(theme.Q.SURFACE_HI))
        if self._frac > 0:
            fill = QPainterPath()
            fill.addRoundedRect(QRectF(0, 0, max(self.H, w * self._frac),
                                       self.H),
                                self.H / 2.0, self.H / 2.0)
            p.fillPath(fill, theme.tone_color(self._tone))
        if self._ticks:
            self._paint_ticks(p, w)
        elif self._lo or self._hi:
            f = QFont(self.font())
            f.setPixelSize(theme.Font.TINY)
            p.setFont(f)
            p.setPen(QColor(theme.Q.TEXT_FAINT))
            r = QRect(0, self.H + 1, w, 12)
            p.drawText(r, Qt.AlignLeft | Qt.AlignVCenter, self._lo)
            p.drawText(r, Qt.AlignRight | Qt.AlignVCenter, self._hi)
        p.end()

    def _paint_ticks(self, p: QPainter, w: float) -> None:
        """刻度线 + 图标。

        **已越过的刻度用语义色,未到的留淡色** —— 这样"填充停在雾号之前"
        本身就是结论,不用再去读数字。
        """
        ic = float(self.ICON)
        live = theme.tone_color(self._tone)
        faint = QColor(theme.Q.TEXT_FAINT)
        for val, kind, _tip in self._ticks:
            f = max(0.0, min(1.0, float(val) / self._span))
            # **刻度线必须落在填充的同一把尺子上**(填充是 f→w·f)。
            # 先前把刻度整体内缩了 ICON/2,于是 40° 的线和"填充刚好到 40°"
            # 差半个图标 —— 看着就是量条与刻度对不上。内缩只许作用在
            # 图标格子上,免得两端半个图标画到控件外面。
            cx = f * w
            bx = min(max(0.0, cx - ic / 2.0), max(0.0, w - ic))
            col = live if self._frac + 1e-9 >= f else faint
            # **两端不画刻度线。** 0° 和 90° 的线只能落在控件最边上,而那里
            # 放不下一个居中的图标(图标必须内缩才不被裁),于是线和图标
            # 差半格,看着就是没对齐。条子的两端本来就是 0° 和 90°,
            # 再画一道线也不多给任何信息。
            if 0.0 < f < 1.0:
                pen = QPen(faint)
                pen.setWidthF(1.0)
                p.setPen(pen)
                p.drawLine(QPointF(cx, self.H + 1), QPointF(cx, self.H + 3))
            alt_icon(p, kind, QRectF(bx, self.H + 4, ic, ic), col)

    def tick_tooltip(self) -> str:
        return " · ".join(_(t[2]) for t in self._ticks)


class MetricTile(QWidget):
    """大数字 + 一行小标签。传输页那四个统计就是这个。

    ``inline=True`` 把标签挪到数字**同一行**的右侧:数字高度不变、整条
    省掉一行文字,顶栏那一排读数因此从 ~84px 压到 ~40px —— 省下的高度
    全给下面的图(用户验收:一屏不翻滚)。
    """

    def __init__(self, value: str, caption: str, *, accent: bool = False,
                 inline: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._v = label(value, role="metric_accent" if accent else "metric")
        self._c = label(caption, role="subtitle")
        if inline:
            row = hbox(self, gap="sm")
            row.addWidget(self._v, 0, Qt.AlignBottom)
            row.addWidget(self._c, 0, Qt.AlignBottom)
            row.addStretch(1)
        else:
            col = vbox(self, gap="none")
            col.addWidget(self._v)
            col.addWidget(self._c)

    def set_value(self, text: str) -> None:
        self._v.setText(text)

    def set_tone(self, tone: str | None) -> None:
        set_prop(self._v, "tone", theme.tone_name(tone))


# ------------------------------------------------------------------ 忙态 / 空态

class Spinner(QWidget):
    """转圈。Qt 没有内置的,自己画一段弧。"""

    def __init__(self, size: int = 18, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        self._angle = (self._angle + 30) % 360
        self.update()

    def showEvent(self, ev):  # noqa: N802 - Qt 命名
        super().showEvent(ev)
        self._timer.start(90)

    def hideEvent(self, ev):  # noqa: N802
        super().hideEvent(ev)
        self._timer.stop()

    def paintEvent(self, ev):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect().adjusted(2, 2, -2, -2)
        pen = QPen(theme.Q.ACCENT, 2.0)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(r, -self._angle * 16, 110 * 16)
        p.end()


class BusyState(QWidget):
    """忙态。**每一页都要有** —— 没有它,慢操作期间界面看着像坏了。"""

    def __init__(self, text: str | None = None,
                 parent: QWidget | None = None):
        # 默认值不能直接 `_()` —— 那是 import 时求值,翻译会被冻住
        text = _("正在读取 …") if text is None else text
        super().__init__(parent)
        row = hbox(self, gap="sm", pad="card")
        row.addStretch(1)
        self._sp = Spinner()
        self._lb = label(text, role="dim")
        row.addWidget(self._sp)
        row.addWidget(self._lb)
        row.addStretch(1)

    def set_text(self, text: str) -> None:
        self._lb.setText(text)


class EmptyState(QWidget):
    """空态。

    **文案必须说清是"没有"还是"还没读"** —— 两者混在一起会让人以为设备上
    真的没数据(这是 ui-protocol.md 里点名的那条)。所以构造函数强制要
    ``note``:那一句就是用来说明"为什么空"和"接下来做什么"的。
    """

    def __init__(self, title: str, note: str, *, action: str = "",
                 on_action: Callable[[], Any] | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        col = vbox(self, gap="sm", pad="card")
        col.addStretch(1)
        t = label(title, role="title")
        t.setAlignment(Qt.AlignCenter)
        n = label(note, role="subtitle", wrap=True)
        n.setAlignment(Qt.AlignCenter)
        col.addWidget(t)
        col.addWidget(n)
        if action and on_action is not None:
            row = hbox(gap="sm")
            row.addStretch(1)
            row.addWidget(button(action, kind="primary", on_click=on_action))
            row.addStretch(1)
            col.addLayout(row)
        col.addStretch(1)


class StateStack(QWidget):
    """忙态 / 空态 / 内容 三选一的容器。

    每一页都要这三态,写三遍必然有一页忘了其中一种(真机上表现为
    "转了一下就变白板")。
    """

    def __init__(self, content: QWidget, parent: QWidget | None = None):
        super().__init__(parent)
        self._lay = vbox(self, gap="none")
        self._content = content
        self._busy = BusyState()
        self._empty: QWidget | None = None
        self._lay.addWidget(self._busy)
        self._lay.addWidget(self._content)
        self._busy.setVisible(False)

    def show_busy(self, text: str | None = None) -> None:
        self._busy.set_text(_("正在读取 …") if text is None else text)
        show_if(self._busy, True)
        self._content.setVisible(False)
        if self._empty is not None:
            self._empty.setVisible(False)

    def show_empty(self, title: str, note: str, *, action: str = "",
                   on_action: Callable[[], Any] | None = None) -> None:
        if self._empty is not None:
            self._lay.removeWidget(self._empty)
            self._empty.deleteLater()
        self._empty = EmptyState(title, note, action=action,
                                 on_action=on_action)
        self._lay.addWidget(self._empty)
        self._busy.setVisible(False)
        self._content.setVisible(False)

    def show_content(self) -> None:
        self._busy.setVisible(False)
        if self._empty is not None:
            self._empty.setVisible(False)
        show_if(self._content, True)


# ------------------------------------------------------------------ 滚动区

class Scroll(QScrollArea):
    """竖向滚动区。``.body`` 是里面那个 VBox。

    **横向必须关掉** —— 允许横滚等于用无限宽度量内容,里面的伸缩列会塌成
    0 像素(ui-protocol.md §3.2 那条,换个框架照样成立)。
    """

    def __init__(self, *, gap: str | int = "card", pad: str | int = "none",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        inner.setObjectName("ScrollBody")
        self.body = vbox(inner, gap=gap, pad=pad)
        self.setWidget(inner)
        self._inner = inner

    def clear(self) -> None:
        _clear_layout(self.body)


# ------------------------------------------------------------------ 画布

class Canvas(QWidget):
    """自绘控件基类。子类覆写 :meth:`paint`。

    图表/天球/treemap 全走这里 —— 一屏几百个图元不该是几百个控件。
    颜色一律从 ``theme.Q`` 取,所以红光模式切过去自动跟着变(只要
    ``update()`` 一下)。
    """

    clicked = Signal(float, float)
    #: 尺寸变了。**几何按实际宽度算的图必须接它** —— 显示列表是一次性算好的
    #: 像素坐标,窗口一拉宽,图还停在原来的宽度上(右边空一块)。
    resized = Signal()

    def __init__(self, width: int = 0, height: int = 0,
                 parent: QWidget | None = None):
        super().__init__(parent)
        if width:
            self.setMinimumWidth(width)
        if height:
            self.setFixedHeight(height)
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)

    def resizeEvent(self, ev):  # noqa: N802
        super().resizeEvent(ev)
        self.resized.emit()

    def paint(self, p: QPainter, w: float, h: float) -> None:  # pragma: no cover
        raise NotImplementedError

    def paintEvent(self, ev):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        try:
            self.paint(p, float(self.width()), float(self.height()))
        finally:
            p.end()

    def mousePressEvent(self, ev):  # noqa: N802
        pos = ev.position()
        self.clicked.emit(float(pos.x()), float(pos.y()))
        super().mousePressEvent(ev)

    # -- 画图常用 ------------------------------------------------------
    def fill_bg(self, p: QPainter, w: float, h: float,
                radius: float = float(theme.Radius.CTL)) -> None:
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
        p.fillPath(path, theme.Q.CHART_BG)

    def text_at(self, p: QPainter, x: float, y: float, text: str, *,
                color: QColor | None = None, size: int = theme.Font.TINY,
                bold: bool = False, align_right: bool = False,
                maxw: float = 0.0) -> None:
        """``maxw`` = 可用宽度,超了截成省略号。

        甘特条上的目标名必须**按条宽截断**:老 UI 是 `NGC 72...`,而这边
        整个 `NGC 7293` 顶出条外、和后一条的标签挤在一起(看起来像两条重叠)。
        """
        f = QFont(p.font())
        f.setPixelSize(size)
        f.setBold(bold)
        p.setFont(f)
        p.setPen(color or theme.Q.TEXT_DIM)
        fm = QFontMetrics(f)
        # **换行符要真的换行。** `drawText(QPointF, str)` 不处理它 ——
        # treemap 的叶级标签是「名字 + 换行 + 大小」两行,于是渲染成
        # `Bias1.46 GB`、`…_0022.fit49.77 MB` 这种连在一起的怪串。
        # 老 UI 在 XAML 里写的是 `&#10;`,是真的两行。
        for i, line in enumerate(str(text).splitlines() or [""]):
            if maxw > 0:
                line = fm.elidedText(line, Qt.ElideRight, int(maxw))
            lx = x - fm.horizontalAdvance(line) if align_right else x
            p.drawText(QPointF(lx, y + fm.ascent() + i * fm.height()), line)


class OpsCanvas(Canvas):
    """渲染**显示列表**(``views.skychart`` / ``views.space`` 那种 op 字典)。

    这是复用共享视图层的关键一件:天球投影、treemap 布局、甘特几何在
    ``astro_smb_app.views`` 里已经算好了,这边只负责画。**一份投影三处消费**
    (老 UI / Uno 前端 / 这里),改公式只改那一处。

    ``hits`` 是一张独立的矩形表 ``[x1, y1, x2, y2, key]``,点击时 Python 反查 ——
    900 个图元挂 900 个事件在任何框架下都不是好主意。
    """

    hit = Signal(str)
    #: 双击命中区(treemap 下钻)
    hit_activated = Signal(str)
    #: 指针进入/离开某个命中区(空串 = 离开)。**只在换了区时发** ——
    #: 每个鼠标移动事件都发一次会让上层每帧重画一整张 treemap。
    hit_hovered = Signal(str)

    def __init__(self, width: int = 0, height: int = 0,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self._ops: list[dict] = []
        self._hits: list[list] = []
        self._hover = ""
        self._bg = None
        self._bg_rect = None
        self.clicked.connect(self._on_click)
        self.setMouseTracking(True)

    def set_ops(self, ops: Iterable[dict], hits: Iterable[list] = ()) -> None:
        self._ops = list(ops or ())
        self._hits = [list(h) for h in (hits or ())]
        self.update()

    def set_background(self, path: str = "",
                       rect: tuple[float, float, float, float] | None = None
                       ) -> None:
        """画在**所有图元之下**的一张位图(天球的巡天底图)。

        `rect` 是它该占的矩形。天球那张必须给 `(cx-r, cy-r, 2r, 2r)` ——
        底图是一张"盘外透明"的圆盘,直径就是地平圈直径;拉伸到整个画布的话
        星点会与圈错位,而错位在一张星图上几乎看不出来(真机踩过"M 8 不在
        银心",那次是时刻错了,同一类症状)。
        """
        self._bg = QPixmap(path) if path else None
        self._bg_rect = rect
        self.update()

    def key_at(self, x: float, y: float) -> str:
        """命中反查。**后画的在上面,所以倒着找** —— 嵌套 treemap 里子块
        画在父块之上,正着找永远命中最外层那个大块。"""
        for x1, y1, x2, y2, key in reversed(self._hits):
            if x1 <= x <= x2 and y1 <= y <= y2:
                return str(key)
        return ""

    def _on_click(self, x: float, y: float) -> None:
        key = self.key_at(x, y)
        if key:
            self.hit.emit(key)

    def mouseDoubleClickEvent(self, ev):  # noqa: N802
        pos = ev.position()
        key = self.key_at(float(pos.x()), float(pos.y()))
        if key:
            self.hit_activated.emit(key)
        super().mouseDoubleClickEvent(ev)

    def mouseMoveEvent(self, ev):  # noqa: N802
        pos = ev.position()
        key = self.key_at(float(pos.x()), float(pos.y()))
        if key != self._hover:
            self._hover = key
            self.hit_hovered.emit(key)
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev):  # noqa: N802
        if self._hover:
            self._hover = ""
            self.hit_hovered.emit("")
        super().leaveEvent(ev)

    def paint(self, p: QPainter, w: float, h: float) -> None:
        if self._bg is not None and not self._bg.isNull():
            x, y, bw, bh = self._bg_rect or (0.0, 0.0, w, h)
            p.drawPixmap(QRectF(x, y, bw, bh), self._bg,
                         QRectF(0, 0, self._bg.width(), self._bg.height()))
        for op in self._ops:
            kind = op.get("op")
            opacity = float(op.get("opacity", 1.0))
            p.setOpacity(opacity)
            fill = op.get("fill")
            stroke = op.get("stroke")
            pen = (QPen(theme.screen_color(stroke), float(op.get("width", 1.0)))
                   if stroke else Qt.NoPen)
            if kind == "rect":
                rect = QRectF(float(op["x"]), float(op["y"]),
                              float(op["w"]), float(op["h"]))
                radius = float(op.get("radius", 0.0))
                path = QPainterPath()
                if radius:
                    path.addRoundedRect(rect, radius, radius)
                else:
                    path.addRect(rect)
                if fill:
                    p.fillPath(path, theme.screen_color(fill))
                if stroke:
                    p.setPen(pen)
                    p.drawPath(path)
            elif kind == "ellipse":
                rect = QRectF(float(op["x"]) - float(op["rx"]),
                              float(op["y"]) - float(op["ry"]),
                              float(op["rx"]) * 2, float(op["ry"]) * 2)
                p.setPen(pen)
                p.setBrush(theme.screen_color(fill) if fill else Qt.NoBrush)
                p.drawEllipse(rect)
                p.setBrush(Qt.NoBrush)
            elif kind == "line":
                lp = pen if stroke else QPen(theme.Q.CHART_AXIS, 1.0)
                dash = op.get("dash")
                if dash:
                    # 虚线是**语义**不是装饰:天球上实线=地平圈、虚线=高度圈与
                    # 十字方位线。忽略 dash 会让三种线看起来一样。
                    lp.setDashPattern([float(x) for x in dash])
                p.setPen(lp)
                p.drawLine(QPointF(float(op["x1"]), float(op["y1"])),
                           QPointF(float(op["x2"]), float(op["y2"])))
            elif kind == "text":
                self.text_at(p, float(op["x"]), float(op["y"]),
                             str(op.get("text", "")),
                             color=theme.screen_color(fill) if fill
                             else theme.Q.TEXT_DIM,
                             size=int(float(op.get("size", theme.Font.TINY))),
                             bold=op.get("weight") == "semibold",
                             maxw=float(op.get("maxw", 0.0)))
            elif kind == "poly":
                pts = list(op.get("points") or ())
                if len(pts) < 4:
                    continue
                path = QPainterPath(QPointF(pts[0], pts[1]))
                for i in range(2, len(pts) - 1, 2):
                    path.lineTo(QPointF(pts[i], pts[i + 1]))
                if op.get("closed"):
                    path.closeSubpath()
                if fill:
                    p.fillPath(path, theme.screen_color(fill))
                if stroke:
                    p.setPen(pen)
                    p.drawPath(path)
        p.setOpacity(1.0)


class UsageBar(Canvas):
    """占用条。两个圆角矩形,颜色按阈值取语义色。"""

    def __init__(self, percent: float = 0.0, width: int = 140,
                 parent: QWidget | None = None):
        super().__init__(width, 6, parent)
        self.setMinimumWidth(width)
        self._pct = percent

    def set_percent(self, pct: float) -> None:
        self._pct = max(0.0, min(100.0, float(pct)))
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        r = h / 2
        track = QPainterPath()
        track.addRoundedRect(QRectF(0, 0, w, h), r, r)
        p.fillPath(track, theme.alpha(theme.Q.TEXT_FAINT, 0.30))
        pct = max(0.0, min(100.0, self._pct))
        col = (theme.Q.OK if pct < 80 else
               theme.Q.WARN if pct < 92 else theme.Q.BAD)
        fill = QPainterPath()
        fill.addRoundedRect(QRectF(0, 0, max(2.0, w * pct / 100.0), h), r, r)
        p.fillPath(fill, col)


class MultiHistogram(Canvas):
    """多通道**半透明叠画**的直方图。

    合成单条会让重叠处不再叠色,而叠色正是这张图的读法(哪个通道饱和了)。

    **住在这里而不是页面里**:它要构造 QColor 调透明度,而页面一律不许造颜色 ——
    自己造的颜色会绕过红光模式的映射(`test_page_does_not_construct_colors`
    盯着这条,它刚刚就抓了我一次)。
    """

    _FIELDS = ("CHART_A", "CHART_B", "CHART_C")

    def __init__(self, hist, width: int = 300, height: int = 130,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self._hist = list(hist or ())

    def set_hist(self, hist) -> None:
        self._hist = list(hist or ())
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        for i, chan in enumerate(self._hist[:3]):
            if not chan:
                continue
            path = QPainterPath()
            n = max(1, len(chan) - 1)
            for x, v in enumerate(chan):
                px, py = x / n * w, h - float(v) * (h - 4)
                if x == 0:
                    path.moveTo(px, py)
                else:
                    path.lineTo(px, py)
            col = QColor(getattr(theme.Q, self._FIELDS[i % 3]))
            col.setAlpha(200)
            p.setPen(QPen(col, 1.2))
            p.drawPath(path)


class Sparkline(Canvas):
    """最近 N 个读数的折线(链路延迟、速率这类"时间序列")。

    三条刻意的克制,都是被 16px 尺寸上的图表教育出来的:

    * **不平滑、不填面积、不画点标记。** 插值是造数据;2px 的点等于噪点;
      填充会让人误以为存在量程。
    * **没有 y 轴,所以基线用 ``CHART_AXIS`` 而不是 ``CHART_GRID``** ——
      这张图里基线是唯一的读数锚点,不能用背景刻度的强度画它。
    * **没数据时不画空框**:空框会被读成"数值为 0",而真相是"还没采到",
      所以只画基线加一个破折号。
    """

    def __init__(self, width: int = 200, height: int = 40,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self._values: list[float | None] = []

    def set_values(self, values) -> None:
        self._values = list(values or ())
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        base = h - 7.0
        top = 6.0
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(2.0, base), QPointF(w - 2.0, base))
        vals = [float(v) for v in self._values if v is not None]
        if not vals:
            self.text_at(p, w / 2.0, base - 12.0, "—",
                         color=theme.Q.TEXT_FAINT)
            return
        lo, hi = min(vals), max(vals)
        if hi - lo < 1e-9:
            lo, hi = lo - 1.0, hi + 1.0        # 一条平线也要离基线有点距离
        span = hi - lo
        n = max(1, len(self._values) - 1)
        path = QPainterPath()
        started = False
        for i, v in enumerate(self._values):
            if v is None:
                started = False                # 断点处断线,不硬连
                continue
            x = 2.0 + i / n * (w - 4.0)
            y = base - (float(v) - lo) / span * (base - top)
            if not started:
                path.moveTo(x, y)
                started = True
            else:
                path.lineTo(x, y)
        p.setPen(QPen(theme.Q.CHART_A, 1.5, Qt.SolidLine, Qt.RoundCap,
                      Qt.RoundJoin))
        p.drawPath(path)


class GuideCurve(Canvas):
    """导星误差双序列(RA / DEC),横轴=帧序号,纵轴=误差幅度。

    与 Sparkline 的两个刻意的不同:

    * **纵轴以 0 居中、两轴共用同一标尺** —— 导星曲线要回答的是"往哪边漂、
      漂多少",0 线是地形图上的水平面,把它画出来;而 RA 与 DEC 各自
      独立缩放会让"DEC 明明更大"看起来像"DEC 更平"。
    * **丢星帧不参与缩放,也不画断点标记** —— 丢星读数是噪点,不是数据。

    空数据画一条基线加破折号,语义同 Sparkline:破折号是"还没采到",
    不是 0。
    """

    def __init__(self, height: int = 96, parent: QWidget | None = None):
        super().__init__(height=height, parent=parent)
        self._ra: list[float | None] = []
        self._dec: list[float | None] = []

    def set_series(self, ra, dec) -> None:
        self._ra = [None if v is None else float(v) for v in (ra or ())]
        self._dec = [None if v is None else float(v) for v in (dec or ())]
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        base = h - 8.0
        top = 8.0
        mid = (base + top) / 2.0
        # 0 线:两条序列都以它为基准
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(2.0, base), QPointF(w - 2.0, base))
        p.drawLine(QPointF(2.0, mid), QPointF(w - 2.0, mid))
        ra_pts = [v for v in self._ra if v is not None]
        dec_pts = [v for v in self._dec if v is not None]
        if not ra_pts and not dec_pts:
            self.text_at(p, w / 2.0, mid - 6.0, "—",
                         color=theme.Q.TEXT_FAINT)
            return
        # 对称标尺、两轴同尺:DEC 拖着整体标尺走是**应该的**
        peak = max((abs(v) for v in ra_pts + dec_pts), default=1.0)
        if peak < 1e-9:
            peak = 1.0
        n = max(1, max(len(self._ra), len(self._dec)) - 1)

        def path_for(values: list[float | None], color: QColor) -> None:
            path = QPainterPath()
            started = False
            for i, v in enumerate(values):
                if v is None:
                    started = False
                    continue
                x = 2.0 + i / n * (w - 4.0)
                y = mid - float(v) / peak * (mid - top)
                if not started:
                    path.moveTo(x, y)
                    started = True
                else:
                    path.lineTo(x, y)
            p.setPen(QPen(color, 1.5, Qt.SolidLine, Qt.RoundCap,
                          Qt.RoundJoin))
            p.drawPath(path)

        path_for(self._dec, theme.Q.GUIDE_DEC)
        path_for(self._ra, theme.Q.GUIDE_RA)


class FramingPlan(Canvas):
    """构图模拟:目标居中的马赛克取景框示意图。

    这是**规划图**,不是星图 —— 画的是 FOV 矩形、马赛克网格、重叠区与
    相机旋转角;不做星点渲染(那需要星表数据,导出不了诚实的小画布)。
    面板几何由调用方按"相机 + 焦距"算好传进来,本控件只管画:
    * 每格一帧,外框 ACCENT_DIM,格编号 TEXT_FAINT;
    * 目标在整体中心,十字标出;旋转角来自板解算的 Angle;
    * 左下角一行小结(FOV/旋转/重叠),右上角 N 方向箭头(随角旋转)。
    """

    def __init__(self, height: int = 220, parent: QWidget | None = None):
        super().__init__(0, parent)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._target = ""
        self._angle = 0.0
        self._fov = (1.0, 1.0)          # 单帧 (宽°, 高°)
        self._grid = (1, 1)
        self._overlap = 0.15
        self._summary = ""
        self._img: QImage | None = None
        self._radec = ""
        self._scale_txt = ""
        self._stars: list[tuple[float, float, float]] = []
        self._center: tuple[float, float] | None = None
        self._dso: list[tuple] = []

    def set_plan(self, *, target: str, angle_deg: float,
                 fov_w_deg: float, fov_h_deg: float,
                 cols: int, rows: int, overlap: float,
                 summary: str, image: QImage | None = None,
                 radec: str = "", scale_txt: str = "",
                 stars=None, center=None, dso=None) -> None:
        self._target = target or ""
        self._angle = float(angle_deg)
        self._fov = (max(0.01, float(fov_w_deg)), max(0.01, float(fov_h_deg)))
        self._grid = (max(1, int(cols)), max(1, int(rows)))
        self._overlap = min(0.5, max(0.0, float(overlap)))
        self._summary = summary
        self._img = image
        self._radec = radec or ""
        self._scale_txt = scale_txt or ""
        self._stars = list(stars or ())
        self._center = center
        self._dso = list(dso or ())
        self.update()

    def _draw_backdrop(self, p: QPainter, w: float, h: float) -> None:
        """把最新一帧当底图(压暗、等比铺满)——构图不是凭空画的框,
        而是"就在这张画面上,马赛克会落在哪"。"""
        if self._img is None or self._img.isNull():
            return
        iw, ih = float(self._img.width()), float(self._img.height())
        if iw <= 0 or ih <= 0:
            return
        s = max(w / iw, h / ih)
        sw, sh = w / s, h / s
        src = QRectF((iw - sw) / 2.0, (ih - sh) / 2.0, sw, sh)
        p.save()
        p.setOpacity(0.22)
        p.drawImage(QRectF(2, 2, w - 4, h - 4), self._img, src)
        p.restore()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        # 有 Tycho 星表时**不用**帧图当底:帧图是同一片天,放大后糊成一团大斑,
        # 叠在真星上面反而看不出"这视场里到底是什么"。帧图只在没有星表时兜底。
        if not (self._stars and self._center):
            self._draw_backdrop(p, w, h)
        pad = 14.0
        top = 18.0
        aw, ah = w - 2 * pad, h - top - pad - 14.0    # 顶部标题 + 底部小结
        # 标题行:目标 · 坐标 · 像元尺度
        head = " · ".join(b for b in (self._target, self._radec,
                                      self._scale_txt) if b)
        if head:
            self.text_at(p, 4.0, 2.0, head, color=theme.Q.TEXT_DIM,
                         maxw=w - 8.0)

        # 全马赛克总跨度 → 像素比例(按宽适配,高度随纵横比)
        cols, rows = self._grid
        fw, fh = self._fov
        step_w = fw * (1.0 - self._overlap)
        step_h = fh * (1.0 - self._overlap)
        span_w = fw + step_w * (cols - 1)
        span_h = fh + step_h * (rows - 1)
        s = min(aw / span_w, ah / span_h)
        cw, ch = fw * s, fh * s

        cx, cy = w / 2.0, top + (ah - ch * rows) / 2.0 + ch * rows / 2.0
        # -- 深空天体(NGC/Messier):星系画椭圆、星团画圈、星云画方块,
        # 尺寸按 catalog 的角尺寸;M 编号目标亮标签(用户验收:星图更详细,
        # 对齐 ASIAIR 的做法 —— 同一份公开 NGC2000 亮子集)
        for dra_deg, ddec_deg, dsize, _mag, dname, dtyp, dm in \
                getattr(self, "_dso", ()) or ():
            sx2 = cx + dra_deg * s
            sy2 = cy - ddec_deg * s
            if not (3.0 <= sx2 <= w - 3.0 and top + 3.0 <= sy2 <= h - 18.0):
                continue
            half = max(2.0, (dsize or 4.0) / 2.0 * s / 60.0)
            half = min(half, 30.0)
            col = theme.Q.CHART_B
            p.setPen(QPen(theme.alpha(col, 0.85), 1.0))
            p.setBrush(theme.alpha(col, 0.10))
            if dtyp == "g":                      # 星系:椭圆(按长轴比例)
                p.drawEllipse(QPointF(sx2, sy2), half, half * 0.55)
            elif dtyp in ("o", "b"):             # 星团:虚线圈 + 小点
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(sx2, sy2), half, half)
                p.setBrush(theme.alpha(theme.Q.TEXT, 0.6))
                p.drawEllipse(QPointF(sx2, sy2), 1.0, 1.0)
            else:                                # 星云/行星状:方块
                p.drawRect(QRectF(sx2 - half, sy2 - half * 0.7,
                                  half * 2.0, half * 1.4))
            if dm:
                self.text_at(p, sx2 + half + 2.0, sy2 - 7.0, f"M{dm}",
                             color=theme.Q.TEXT_DIM, bold=True)
        # -- Tycho 星点:真实的天空背景 -------------------------------
        # 有帧图时也画 —— 帧图只做很淡的衬底,星星才是"这时候天上有什么"。
        # 星等 → 半径/透明度,亮星加一圈淡光晕,不然整片星场糊成一样大。
        if self._stars and self._center:
            cra, cdec = self._center
            cosd = math.cos(math.radians(cdec))
            p.setPen(Qt.NoPen)
            for sra, sdec, mag in self._stars:
                dra = ((sra - cra + 180.0) % 360.0 - 180.0) * cosd
                ddec = sdec - cdec
                sx = cx + dra * s
                sy = cy - ddec * s
                if not (3.0 <= sx <= w - 3.0 and top + 3.0 <= sy <= h - 18.0):
                    continue
                r = max(0.6, (12.2 - mag) * 0.50)
                a = 0.24 + min(0.66, (12.2 - mag) * 0.10)
                if mag < 6.0:
                    p.setBrush(theme.alpha(theme.Q.TEXT, a * 0.12))
                    p.drawEllipse(QPointF(sx, sy), r * 2.2, r * 2.2)
                p.setBrush(theme.alpha(theme.Q.TEXT, a))
                p.drawEllipse(QPointF(sx, sy), r, r)
            self.text_at(p, w - 2.0, h - 32.0, "Tycho-2",
                         color=theme.Q.TEXT_FAINT, align_right=True)
        # 旋转:板解算的 Angle 是"相机转了多少",图跟着转
        p.save()
        p.translate(cx, cy)
        p.rotate(-self._angle)

        ox = (cols - 1) * (cw * (1.0 - self._overlap)) / 2.0
        oy = (rows - 1) * (ch * (1.0 - self._overlap)) / 2.0
        for r in range(rows):
            for c in range(cols):
                x = -ox + c * cw * (1.0 - self._overlap) - cw / 2.0
                y = -oy + r * ch * (1.0 - self._overlap) - ch / 2.0
                p.setPen(QPen(theme.Q.ACCENT_DIM, 1.2))
                p.setBrush(Qt.NoBrush if self._img is not None
                           else theme.Q.ACCENT_SOFT)
                p.drawRect(QRectF(x, y, cw, ch))
                if cols * rows > 1:
                    self.text_at(p, x + 4.0, y + 3.0,
                                 f"{r * cols + c + 1}",
                                 color=theme.Q.TEXT_FAINT)
        p.restore()

        # 目标十字(不随相机角旋转 —— 目标在天上的位置与相机无关)
        p.setPen(QPen(theme.Q.CHART_A, 1.2))
        p.drawLine(QPointF(cx - 7, cy), QPointF(cx + 7, cy))
        p.drawLine(QPointF(cx, cy - 7), QPointF(cx, cy + 7))
        if self._target:
            self.text_at(p, cx + 10.0, cy - 14.0, self._target,
                         color=theme.Q.TEXT_DIM)

        # N/E 方向:随旋转角转(相机转动后,屏幕上方不再是北)。
        # 两条轴**共用同一个起点** —— 各画各的会读成两个互不相干的箭头。
        p.save()
        p.translate(w - 40.0, 50.0)
        p.rotate(-self._angle)
        p.setPen(QPen(theme.Q.TEXT_DIM, 1.8))
        p.drawLine(QPointF(0, 0), QPointF(0, -16))          # N
        p.drawLine(QPointF(0, -16), QPointF(-4.0, -9.0))
        p.drawLine(QPointF(0, -16), QPointF(4.0, -9.0))
        p.drawLine(QPointF(0, 0), QPointF(16, 0))           # E
        p.drawLine(QPointF(16, 0), QPointF(9.0, -4.0))
        p.drawLine(QPointF(16, 0), QPointF(9.0, 4.0))
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.TEXT_DIM)
        p.drawEllipse(QPointF(0, 0), 2.0, 2.0)             # 共用原点
        self.text_at(p, -5.0, -38.0, "N", color=theme.Q.TEXT_DIM,
                     size=theme.Font.SMALL, bold=True)
        self.text_at(p, 20.0, -9.0, "E", color=theme.Q.TEXT_DIM,
                     size=theme.Font.SMALL, bold=True)
        p.restore()

        if self._summary:
            # 摘要压在星场上会看不清:先铺一条和背景同色的窄带再写字
            p.setPen(Qt.NoPen)
            p.setBrush(theme.alpha(theme.Q.BG, 0.86))
            p.drawRect(QRectF(0.0, h - 17.0, w, 17.0))
            self.text_at(p, 3.0, h - 15.0, self._summary,
                         color=theme.Q.TEXT_FAINT, maxw=w - 6.0)


class MoonPhase(Canvas):
    """月相图:真实明暗界线的月面 + 右侧标注列。

    画法:先铺暗面整圆,亮面用两条边界拼合 —— 亮侧外弧(半圆)与
    明暗界线(半椭圆,短轴 = r·|cos i|,i 为相位角)。k=照亮比例,
    cos i = 1-2k;盈月亮右、亏月亮左(北半球视角)。
    数据由调用方从 ``astro.moon_phase/moon_radec`` 派生后传入。
    """

    def __init__(self, width: int = 150, height: int = 210,
                 parent: QWidget | None = None):
        super().__init__(width=width, height=height, parent=parent)
        self._illum = 0.5
        self._waxing = True
        self._labels: list[str] = []

    def set_moon(self, *, illum: float, waxing: bool,
                 labels: list[str]) -> None:
        self._illum = min(1.0, max(0.0, float(illum)))
        self._waxing = bool(waxing)
        self._labels = list(labels or ())
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        r = min(w * 0.30, (h - 24.0) / 2.0)
        cx, cy = r + 12.0, h / 2.0
        k = self._illum
        cos_i = 1.0 - 2.0 * k                     # 相位角余弦(带符号)
        side = 1.0 if self._waxing else -1.0      # 盈月亮右,亏月亮左

        # 暗面整圆
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawEllipse(QPointF(cx, cy), r, r)

        # 亮面 = 亮侧外弧 + 明暗界线。界线在盘面上的投影是半椭圆:
        # 横轴半径 r·|cos i|;k>50% 时界线凸向暗侧(亮面占多数)。
        rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
        path = QPainterPath()
        if side > 0:
            start = 90.0                          # 右半圆从顶到底
        else:
            start = 270.0                         # 左半圆从顶到底
        path.arcMoveTo(rect, start)
        path.arcTo(rect, start, 180.0)
        # 界线椭圆:中心在盘心,横轴 r·|cos i|
        er = r * abs(cos_i)
        erect = QRectF(cx - er, cy - r, 2 * er, 2 * r)
        if k >= 0.5:
            # 亮面大于半:界线凸向暗侧 —— 沿椭圆的暗侧弧回
            path.arcTo(erect, start - 180.0, 180.0)
        else:
            # 亮面小于半:界线凸向亮侧
            path.arcTo(erect, start - 180.0, -180.0)
        path.closeSubpath()
        p.setPen(QPen(theme.Q.BORDER_HI, 0.8))
        p.setBrush(theme.Q.TEXT)
        p.drawPath(path)

        # 标注列(右侧):每行一条
        x = 2 * r + 22.0
        y0 = max(14.0, cy - len(self._labels) * 16.0 / 2.0)
        for i, line in enumerate(self._labels):
            self.text_at(p, x, y0 + i * 16.0, line,
                         color=theme.Q.TEXT_DIM, size=theme.Font.SMALL)


class GuideTarget(Canvas):
    """导星 RMS 靶标(用户指认"被删掉的图"):同心刻度环 + 达标线圆 + 当前点。

    复活自早期仪表盘被压缩掉的靶标图。刻度环按**角秒**标(0.5″ / 1″ / 2″),
    最大化贴着当前视场的实际尺度自动选;虚线圆是达标线(与导星分析页同一
    口径的 GUIDE_LIMIT);橙点是最近一帧的 (RA, DEC) 位移,尾巴是最近若干帧
    的轨迹 —— 看得见星点往哪个方向漂、有没有被导星拉回来。
    """

    def __init__(self, size: int = 120, parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        self.setFixedSize(size, size)
        self._frames: list[tuple[float, float]] = []   # [(ra″, dec″)]
        self._rms: float | None = None
        self._unit_txt = "″"
        self._limit: float | None = None

    def set_limit(self, limit: float | None) -> None:
        self._limit = limit
        self.update()

    def set_frames(self, frames, rms: float | None = None,
                   unit_txt: str = "″") -> None:
        """``frames`` = [(ra 位移″, dec 位移″)](修正后的导星距离)。"""
        self._frames = [(float(a), float(b)) for a, b in (frames or ())]
        self._rms = rms
        self._unit_txt = unit_txt
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        cx, cy = w / 2.0, h / 2.0
        r = min(w, h) / 2.0 - 4.0
        # 刻度环的量程:罩住 RMS 圈和最近的散点,再取整到好看的数
        span = 1.0
        if self._rms:
            span = max(1.0, self._rms * 2.4)
        if self._frames:
            peak = max(max(abs(a), abs(b)) for a, b in self._frames[-60:])
            span = max(span, peak * 1.15)
        # 圆整:0.5/1/2/5/10″ 之类
        for nice in (0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 60.0):
            if span <= nice:
                span = nice
                break
        else:
            span = math.ceil(span)
        scale = r / span
        # 刻度环:两圈 + 达标虚线
        p.setBrush(Qt.NoBrush)
        for frac, col in ((0.5, theme.Q.CHART_GRID),
                          (1.0, theme.Q.CHART_AXIS)):
            p.setPen(QPen(col, 1.0))
            p.drawEllipse(QPointF(cx, cy), r * frac, r * frac)
        # 达标线与导星分析页同一口径(1.20″)。widgets 层不 import pages
        #(架构边界),所以这里写字面值,页面调用方可用 set_limit 覆盖。
        lim = (self._limit if self._limit is not None else 1.20)
        lr = lim / span * r
        if lr < r:                      # 达标线在量程内才画
            p.setPen(_dash(theme.Q.ACCENT_DIM))
            p.drawEllipse(QPointF(cx, cy), lr, lr)
            self.text_at(p, cx + lr * 0.72, cy - lr * 0.72 - 11.0,
                         _("{v:g}″ 达标线").format(v=lim),
                         color=theme.Q.ACCENT_DIM, size=theme.Font.TINY)
        # 十字准线
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
        p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
        p.setBrush(theme.Q.TEXT_FAINT)
        p.drawEllipse(QPointF(cx, cy), 1.4, 1.4)
        # 轨迹尾巴 + 当前点
        pts = self._frames[-60:]
        if len(pts) > 1:
            p.setPen(QPen(theme.alpha(theme.Q.CHART_B, 0.75), 1.1))
            prev = None
            for a, b in pts:
                q = QPointF(cx + a * scale, cy - b * scale)
                if prev is not None:
                    p.drawLine(prev, q)
                prev = q
        if pts:
            a, b = pts[-1]
            q = QPointF(cx + a * scale, cy - b * scale)
            p.setPen(Qt.NoPen)
            p.setBrush(theme.Q.WARN)
            p.drawEllipse(q, 3.2, 3.2)
        # 读数不画在盘内:64px 的盘画两行小字会压到环。量程进 tooltip,
        # RMS 大字就在旁边(调用方布局)。
        self.setToolTip(_("靶标量程 {s:g}{u} · 虚线圆 = 达标线").format(
            s=span, u=self._unit_txt))


class GuideGraphs(Canvas):
    """导星四图同屏(2×2):曲线 | 误差散点 / 修正脉冲 | 星点质量。

    全部数据来自 PHD2 日志逐帧(``livemon.GuideTail``),没有像素 ——
    所以"星点 profile"是 SNR/StarMass 质量线(导星相机像素拿不到),
    不画不存在的剖面。四个象限共用一条 0 基线,各自独立标注。

    **原始与修正合并显示**(用户验收:PHD2 那样):Q1 里淡色细线是
    ``RARawDistance/DECRawDistance``(赤道仪看到的原始位移),实线是
    ``RAGuideDistance/DECGuideDistance``(修正之后)。两条同轴同尺,
    一眼看出"这一偏有没有被拉回来";只有原始值时自动退化成单线。
    """

    def __init__(self, height: int = 210, parent: QWidget | None = None):
        super().__init__(0, parent)
        # 高度交给布局:整卡变高时四图一起长,不是留一圈黑边
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._ra: list[float | None] = []
        self._dec: list[float | None] = []
        self._ra_c: list[float | None] = []
        self._dec_c: list[float | None] = []
        self._pulses: list[tuple[int, int]] = []   # (RA ms, DEC ms)
        self._snr: list[float] = []
        self._mass: list[float] = []
        self._lost: list[int] = []                 # 丢星帧下标
        self._rms_txt = ""
        self._unit = "″"
        self._times: list[float] = []
        # 视图:x 方向缩放与中心(PHD2 的图也能拖/滚轮放大)
        self._z = 1.0
        self._px = 0.5
        self._drag: float | None = None

    def set_data(self, *, ra, dec, pulses, snr, mass, lost,
                 rms_txt: str = "", unit: str = "″",
                 corr_ra=None, corr_dec=None, times=None) -> None:
        self._ra = list(ra or ())
        self._dec = list(dec or ())
        self._ra_c = list(corr_ra or ())
        self._dec_c = list(corr_dec or ())
        self._pulses = list(pulses or ())
        self._snr = [float(v) for v in (snr or ())]
        self._mass = [float(v) for v in (mass or ())]
        self._lost = list(lost or ())
        self._times = [float(v) for v in (times or ())]
        self._rms_txt = rms_txt
        self._unit = unit
        self.update()

    # -- 缩放 / 平移 ---------------------------------------------------
    def zoom_by(self, factor: float) -> None:
        self._z = min(12.0, max(1.0, self._z * float(factor)))
        self._clamp_pan()
        self.update()

    def zoom_in(self) -> None:
        self.zoom_by(1.4)

    def zoom_out(self) -> None:
        self.zoom_by(1 / 1.4)

    def reset_view(self) -> None:
        self._z, self._px = 1.0, 0.5
        self.update()

    def _clamp_pan(self) -> None:
        half = 0.5 / self._z
        self._px = min(1.0 - half, max(half, self._px)) if half < 0.5 else 0.5

    def _x_at(self, plot: QRectF, i: int, n: int) -> float:
        """第 i 帧在**当前缩放窗口**里的 x。窗口外也返回坐标(由 clip 裁掉)。"""
        frac = i / max(1, n - 1)
        half = 0.5 / self._z
        rel = (frac - self._px) / (2.0 * half) + 0.5
        return plot.left() + rel * plot.width()

    def wheelEvent(self, ev):          # noqa: N802 - Qt 命名
        d = ev.angleDelta().y()
        if not d:
            return
        old_half = 0.5 / self._z
        xf = ev.position().x() / max(1, self.width())
        data_f = self._px + (xf - 0.5) * 2.0 * old_half
        self.zoom_by(1.15 if d > 0 else 1 / 1.15)
        new_half = 0.5 / self._z
        self._px = data_f - (xf - 0.5) * 2.0 * new_half
        self._clamp_pan()
        self.update()
        ev.accept()

    def mousePressEvent(self, ev):     # noqa: N802
        self._drag = ev.position().x()
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):      # noqa: N802
        if self._drag is None:
            return
        dx = ev.position().x() - self._drag
        self._drag = ev.position().x()
        self._px -= dx / max(1, self.width()) * 2.0 / self._z
        self._clamp_pan()
        self.update()

    def mouseReleaseEvent(self, ev):   # noqa: N802
        self._drag = None
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev):   # noqa: N802
        self.reset_view()

    # -- 象限框架 ------------------------------------------------------
    def _cell(self, p: QPainter, ox: float, oy: float, cw: float, ch: float,
              title: str, rms_txt: str = "") -> QRectF:
        """象限标题 + 坐标轴,返回绘图区(含左侧刻度与底部时间刻度的留白)。"""
        self.text_at(p, ox, oy, title, color=theme.Q.TEXT_FAINT,
                     size=theme.Font.TINY, maxw=cw * 0.62)
        if rms_txt:
            self.text_at(p, ox + cw, oy, rms_txt, color=theme.Q.TEXT_FAINT,
                         size=theme.Font.TINY, align_right=True,
                         maxw=cw * 0.38)
        plot = QRectF(ox + 24.0, oy + 13.0, cw - 26.0, ch - 26.0)
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(plot.bottomLeft(), plot.bottomRight())
        p.drawLine(plot.topLeft(), plot.bottomLeft())
        return plot

    def _yticks(self, p: QPainter, plot: QRectF, peak: float,
                funit: str, *, symmetric: bool = True) -> None:
        fracs = (1.0, 0.0, -1.0) if symmetric else (1.0, 0.5, 0.0)
        for frac in fracs:
            y = plot.center().y() - frac * plot.height() / 2.0
            zero = abs(frac) < 1e-9
            p.setPen(QPen(theme.Q.CHART_AXIS if zero
                          else theme.Q.CHART_GRID, 1.0))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            self.text_at(p, plot.left() - 3.0, y - 6.0,
                         f"{frac * peak:+.1f}{funit}" if not zero
                         else f"0{funit}", color=theme.Q.TEXT_FAINT,
                         align_right=True)

    def _xticks(self, p: QPainter, plot: QRectF, labels: list[str]) -> None:
        spots = ((plot.left(), 0), (plot.center().x(), 1),
                 (plot.right(), 2))
        for x, i in spots:
            if i >= len(labels):
                continue
            self.text_at(p, x, plot.bottom() + 2.0, labels[i],
                         color=theme.Q.TEXT_FAINT,
                         align_right=(i == 2))

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        gap = 10.0
        cw = (w - gap) / 2.0
        ch = (h - gap) / 2.0
        n = max(1, len(self._ra))
        has_corr = any(v is not None for v in self._ra_c + self._dec_c)

        # ---- Q1 误差曲线(RA 青 / DEC 琥珀;原始/修正合并)---------
        plot = self._cell(p, 0.0, 0.0, cw, ch,
                          _("误差曲线 RA/DEC (″)"), self._rms_txt)
        vals = [v for v in self._ra + self._dec + self._ra_c + self._dec_c
                if v is not None]
        unit = "″" if self._unit == "″" else "px"
        if vals:
            peak = max(abs(v) for v in vals) or 1.0
            self._yticks(p, plot, peak, unit)

            def _line(series, color, width) -> None:
                p.save()
                p.setClipRect(plot)
                path = QPainterPath()
                started = False
                for i, v in enumerate(series):
                    if v is None:
                        started = False
                        continue
                    px = self._x_at(plot, i, n)
                    py = plot.center().y() - float(v) / peak \
                        * (plot.height() / 2.0)
                    if not started:
                        path.moveTo(px, py)
                        started = True
                    else:
                        path.lineTo(px, py)
                p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap))
                p.drawPath(path)
                p.restore()

            # 原始:淡色细线垫底;修正:实线压上 —— 同轴同尺,"拉回来没有"一眼可见
            if has_corr:
                _line(self._dec, theme.alpha(theme.Q.GUIDE_DEC, 0.38), 1.0)
                _line(self._ra, theme.alpha(theme.Q.GUIDE_RA, 0.38), 1.0)
                _line(self._dec_c, theme.Q.GUIDE_DEC, 1.6)
                _line(self._ra_c, theme.Q.GUIDE_RA, 1.6)
            else:
                _line(self._dec, theme.Q.GUIDE_DEC, 1.4)
                _line(self._ra, theme.Q.GUIDE_RA, 1.4)
            # 图例:B 端两条 —— 与 PHD2 的做法一致(线色即语义)
            lx = plot.right() - 2.0
            for text, color in (("DEC", theme.Q.GUIDE_DEC),
                                ("RA", theme.Q.GUIDE_RA)):
                self.text_at(p, lx, plot.top() + 2.0, text, color=color,
                             align_right=True)
                lx -= 26.0
            if has_corr:
                self.text_at(p, plot.left() + 3.0, plot.top() + 2.0,
                             _("淡=原始 · 实=修正"),
                             color=theme.Q.TEXT_FAINT)
        else:
            self.text_at(p, plot.center().x() - 6.0, plot.center().y() - 6.0,
                         "—", color=theme.Q.TEXT_FAINT)
        labels = self._x_labels(n)
        self._xticks(p, plot, labels)

        # ---- Q2 误差散点 + 1/2 环 --------------------------------
        plot = self._cell(p, cw + gap, 0.0, cw, ch, _("误差散点"))
        pts = [(r, dd) for r, dd in zip(self._ra, self._dec)
               if r is not None and dd is not None]
        if pts:
            peak = max(max(abs(r) for r, _ in pts),
                       max(abs(dd) for _, dd in pts), 1e-6)
            scale = min(plot.width(), plot.height()) / 2.0 / max(peak, 1e-6)
            cx, ccy = plot.center().x(), plot.center().y()
            for frac in (1.0, 2.0):
                rr = frac * scale
                if rr > min(plot.width(), plot.height()) / 2.0:
                    break                      # 环超出象限:宁缺不压
                p.setPen(QPen(theme.Q.CHART_GRID, 1.0))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(cx, ccy), rr, rr)
                self.text_at(p, cx + rr * 0.70 - 6.0, ccy - rr * 0.70 - 6.0,
                             f"{frac:.0f}″", color=theme.Q.TEXT_FAINT)
            p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
            p.drawLine(QPointF(plot.left(), ccy), QPointF(plot.right(), ccy))
            p.drawLine(QPointF(cx, plot.top()), QPointF(cx, plot.bottom()))
            for r, dd in pts:
                px = cx + float(r) / peak * (plot.width() / 2.0)
                py = ccy - float(dd) / peak * (plot.height() / 2.0)
                p.setPen(QPen(theme.Q.TEXT_DIM, 1.0))
                p.drawPoint(QPointF(px, py))
            self.text_at(p, plot.left() + 2.0, plot.top() + 2.0,
                         "DEC ″", color=theme.Q.TEXT_FAINT)
            self.text_at(p, plot.right() - 2.0, plot.bottom() - 12.0,
                         "RA ″", color=theme.Q.TEXT_FAINT, align_right=True)
        else:
            self.text_at(p, plot.center().x() - 6.0, plot.center().y() - 6.0,
                         "—", color=theme.Q.TEXT_FAINT)

        # ---- Q3 修正脉冲(RA 上 / DEC 下,ms)---------------------
        plot = self._cell(p, 0.0, ch + gap, cw, ch, _("修正脉冲 ms"))
        if self._pulses:
            peak = float(max((max(a, b) for a, b in self._pulses),
                             default=1) or 1)
            self._yticks(p, plot, peak, "")
            for series, color, sign in ((0, theme.Q.GUIDE_RA, -1.0),
                                        (1, theme.Q.GUIDE_DEC, 1.0)):
                path = QPainterPath()
                for i, pv in enumerate(self._pulses):
                    v = pv[series]
                    px = self._x_at(plot, i, len(self._pulses))
                    py = plot.center().y() + sign * (v / peak) \
                        * (plot.height() / 2.0)
                    if i == 0:
                        path.moveTo(px, py)
                    else:
                        path.lineTo(px, py)
                p.setPen(QPen(color, 1.2))
                p.drawPath(path)
            lx = plot.right() - 2.0
            for text, color in (("DEC", theme.Q.GUIDE_DEC),
                                ("RA", theme.Q.GUIDE_RA)):
                self.text_at(p, lx, plot.top() + 2.0, text, color=color,
                             align_right=True)
                lx -= 26.0
            self._xticks(p, plot, labels)
        else:
            self.text_at(p, plot.center().x() - 6.0, plot.center().y() - 6.0,
                         "—", color=theme.Q.TEXT_FAINT)

        # ---- Q4 星点质量(SNR / StarMass,各自归一)----------------
        plot = self._cell(p, cw + gap, ch + gap, cw, ch,
                          _("星点质量(各自归一)"))
        any_series = False
        for series, color in ((self._mass, theme.Q.CHART_B),
                              (self._snr, theme.Q.CHART_A)):
            if not series:
                continue
            any_series = True
            peak = max(series) or 1.0
            path = QPainterPath()
            for i, v in enumerate(series):
                px = self._x_at(plot, i, len(series))
                py = plot.bottom() - v / peak * plot.height()
                if i == 0:
                    path.moveTo(px, py)
                else:
                    path.lineTo(px, py)
            p.setPen(QPen(color, 1.2))
            p.drawPath(path)
        if not any_series:
            self.text_at(p, plot.center().x() - 6.0, plot.center().y() - 6.0,
                         "—", color=theme.Q.TEXT_FAINT)
        else:
            lx = plot.right() - 2.0
            for text, color in (("SNR", theme.Q.CHART_A),
                                ("Mass", theme.Q.CHART_B)):
                self.text_at(p, lx, plot.top() + 2.0, text, color=color,
                             align_right=True)
                lx -= 32.0
            self._xticks(p, plot, labels)
        for i in self._lost:
            px = self._x_at(plot, i, max(len(self._snr), 1))
            p.setPen(QPen(theme.Q.BAD, 1.6))
            p.drawLine(QPointF(px, plot.bottom() - 1.0),
                       QPointF(px, plot.bottom() - 7.0))
        if self._z > 1.001:
            self.text_at(p, w - 2.0, h - 12.0, f"×{self._z:.1f}",
                         color=theme.Q.TEXT_FAINT, align_right=True)

    def _x_labels(self, n: int) -> list[str]:
        times = self._times
        if times and len(times) >= 2:
            span = max(0.0, float(times[-1]) - float(times[0]))
            mid = float(times[0]) + span / 2.0
            return [f"{float(times[0]):.0f}s", f"{mid:.0f}s",
                    f"{float(times[-1]):.0f}s"]
        return ["0", f"{n // 2}", f"{n}"]


class PreviewCanvas(Canvas):
    """最新一帧 + **常开的解析标注层**(用户验收:常开无开关)。

    标注层画在图上而不是另起一块:
    * 星点框 + 亮星的 HFR 数值(坐标由调用方归一化后传入,控件不猜图像尺寸);
    * 星点统计区(中心裁切)虚线与取景四角括线,右上角旋转角;
    * 帧间差分小图(PiP)—— 这一张和上一张哪里变了;
    * 左下一条半透明带写来源(文件名/帧号/是否人工)。

    没有像素时只画"等待最新一帧" —— 空框会被读成"图像全黑"。
    """

    def __init__(self, height: int = 0, parent: QWidget | None = None):
        super().__init__(height=height, parent=parent)
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._img: QImage | None = None
        self._pix: QPixmap | None = None
        self._pix_red: QPixmap | None = None
        self._stars: list[tuple[float, float, float, float, float]] = []
        self._crop: tuple[float, float, float, float] | None = None
        self._meta = ""
        self._angle = 0.0
        self._target = ""
        self._radec = ""
        self._fov = ""
        self._diff: QImage | None = None
        self._diff_txt = ""
        self._wcs_stars: list[tuple[float, float, float, str]] = []
        # 滚轮缩放 + 拖动平移(用户验收)。缩放围绕光标;回到 1× 复位平移。
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._drag_from: QPointF | None = None
        self.setMouseTracking(True)

    #: 缩放上限。预览缩略最长边 ~520px,12× 时星点判据还能数得清
    ZOOM_MAX = 12.0

    def _fit_scale(self, iw: float, ih: float, w: float, h: float) -> float:
        return min((w - 4.0) / iw, (h - 4.0) / ih) * self._zoom

    def wheelEvent(self, ev):  # noqa: N802 - Qt 命名
        if self._img is None or self._img.isNull():
            super().wheelEvent(ev)
            return
        delta = ev.angleDelta().y()
        if delta == 0:
            super().wheelEvent(ev)
            return
        cur = ev.position()
        w, h = float(self.width()), float(self.height())
        iw, ih = float(self._img.width()), float(self._img.height())
        s0 = self._fit_scale(iw, ih, w, h)
        z1 = max(1.0, min(self.ZOOM_MAX, self._zoom * (1.2 if delta > 0 else 1 / 1.2)))
        s1 = min((w - 4.0) / iw, (h - 4.0) / ih) * z1
        # 光标下的图像点缩放前后保持在光标下(以光标为锚缩放)
        center = QPointF((w - iw * s0) / 2.0 + self._pan.x(),
                         (h - ih * s0) / 2.0 + self._pan.y())
        img_pt = (cur - center) / s0
        center1 = cur - img_pt * s1
        self._zoom = z1
        if z1 <= 1.0:
            self._pan = QPointF(0.0, 0.0)
        else:
            self._pan = QPointF(
                max(-(w), min(w, center1.x() - (w - iw * s1) / 2.0)),
                max(-(h), min(h, center1.y() - (h - ih * s1) / 2.0)))
        self.update()
        ev.accept()

    def mousePressEvent(self, ev):  # noqa: N802 - Qt 命名
        if ev.button() == Qt.LeftButton and self._zoom > 1.0:
            self._drag_from = ev.position()
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):  # noqa: N802 - Qt 命名
        if self._drag_from is not None:
            d = ev.position() - self._drag_from
            self._drag_from = ev.position()
            self._pan += d
            self.update()
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):  # noqa: N802 - Qt 命名
        self._drag_from = None
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev):  # noqa: N802 - Qt 命名
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self.update()
        ev.accept()

    def set_frame(self, img: QImage | None, *, stars=(),
                  crop: tuple[float, float, float, float] | None = None,
                  meta: str = "", angle: float = 0.0,
                  target: str = "", radec: str = "", fov: str = "",
                  wcs_stars=()) -> None:
        """``stars`` = [(nx, ny, nr, hfr, peak)];nx/ny/nr 按**图像宽**归一化。

        ``target``/``radec``/``fov``:天体标注(目标名/坐标/视场大小)。
        目标名来自 watcher,坐标来自帧头,视场由帧头焦距与像元派生 ——
        三者都拿不到时就不画那一块,不占位、不编数。
        """
        self._img = img
        self._pix = None
        self._pix_red = None
        self._stars = list(stars or ())
        self._crop = crop
        self._meta = meta
        self._angle = float(angle)
        self._target = target or ""
        self._radec = radec or ""
        self._fov = fov or ""
        self._wcs_stars = list(wcs_stars or ())
        self.update()

    def set_diff(self, img: QImage | None, text: str = "") -> None:
        self._diff = img
        self._diff_txt = text
        self.update()

    def _pixmap(self) -> QPixmap | None:
        if self._img is None or self._img.isNull():
            return None
        if theme.current_mode() == theme.MODE_RED:
            if self._pix_red is None:
                self._pix_red = QPixmap.fromImage(_red_tint(self._img))
            return self._pix_red
        if self._pix is None:
            self._pix = QPixmap.fromImage(self._img)
        return self._pix

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        pix = self._pixmap()
        if pix is None or pix.isNull():
            self.text_at(p, w / 2.0 - 26.0, h / 2.0 - 6.0,
                         _("等待最新一帧"), color=theme.Q.TEXT_FAINT,
                         size=theme.Font.SMALL)
            return
        iw, ih = float(pix.width()), float(pix.height())
        s = self._fit_scale(iw, ih, w, h)
        dw, dh = iw * s, ih * s
        dx, dy = (w - dw) / 2.0 + self._pan.x(), (h - dh) / 2.0 + self._pan.y()
        rect = QRectF(dx, dy, dw, dh)
        p.save()
        p.setClipRect(QRectF(0, 0, w, h))
        p.drawPixmap(rect, pix, QRectF(0, 0, iw, ih))
        if self._zoom > 1.0:
            self.text_at(p, rect.right() - 2.0, rect.bottom() - 34.0,
                         _("×{v:.1f} · 滚轮缩放 · 拖动平移 · 双击复位").format(
                             v=self._zoom),
                         color=theme.Q.TEXT_FAINT, align_right=True)
        # -- 天体标注:目标名 / 坐标 / 旋转(左上角,压一条半透明带)------
        bits = [b for b in (self._target, self._radec) if b]
        if bits:
            txt = " · ".join(bits)
            f = QFont(p.font())
            f.setPixelSize(theme.Font.TINY)
            fm = QFontMetrics(f)
            txt = fm.elidedText(txt, Qt.ElideRight, int(max(40.0, dw - 24.0)))
            tw = fm.horizontalAdvance(txt)
            p.fillRect(QRectF(rect.left() + 6.0, rect.top() + 4.0,
                              tw + 10.0, 15.0), theme.alpha(theme.Q.BG, 0.7))
            self.text_at(p, rect.left() + 11.0, rect.top() + 5.0, txt,
                         color=theme.Q.TEXT)
        # -- N/E 方向标(随相机旋转角转;右下角,压在来源带上方)--------
        if self._angle or self._stars:
            a = math.radians(-self._angle)
            cx, cy = rect.right() - 42.0, rect.bottom() - 48.0
            arm = 22.0
            for ang, letter in ((a, "N"), (a + math.pi / 2.0, "E")):
                dx, dy = math.sin(ang), -math.cos(ang)
                p.setPen(QPen(theme.Q.TEXT_DIM, 2.0))
                p.drawLine(QPointF(cx, cy),
                           QPointF(cx + dx * arm, cy + dy * arm))
                p.drawLine(QPointF(cx + dx * arm, cy + dy * arm),
                           QPointF(cx + dx * arm * 0.68 - dy * 5.0,
                                   cy + dy * arm * 0.68 + dx * 5.0))
                p.drawLine(QPointF(cx + dx * arm, cy + dy * arm),
                           QPointF(cx + dx * arm * 0.68 + dy * 5.0,
                                   cy + dy * arm * 0.68 - dx * 5.0))
                self.text_at(p, cx + dx * (arm + 12.0) - 5.0,
                             cy + dy * (arm + 12.0) - 9.0,
                             letter, color=theme.Q.TEXT_DIM,
                             size=theme.Font.SMALL, bold=True)
        # -- 星点统计区(中心裁切)-------------------------------------
        if self._crop is not None:
            nx0, ny0, nx1, ny1 = self._crop
            cr = QRectF(dx + nx0 * dw, dy + ny0 * dh,
                        (nx1 - nx0) * dw, (ny1 - ny0) * dh)
            p.setPen(_dash(theme.Q.BORDER_HI))
            p.setBrush(Qt.NoBrush)
            p.drawRect(cr)
            self.text_at(p, cr.x() + 3.0, cr.y() + 2.0,
                         _("星点统计区"), color=theme.Q.TEXT_FAINT)
        # -- 星点框 + HFR ---------------------------------------------
        for nx, ny, nr, _hfr, _peak in self._stars:
            cx = dx + nx * dw
            cy = dy + ny * dh
            r = max(4.0, nr * dw)
            p.setPen(QPen(theme.alpha(theme.Q.TEXT, 0.75), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(cx - r, cy - r, 2.0 * r, 2.0 * r))
        labeled = sorted(self._stars, key=lambda st: -st[4])[:6]
        for nx, ny, nr, hfr, _peak in labeled:
            if hfr <= 0:
                continue
            cx = dx + nx * dw
            cy = dy + ny * dh
            r = max(4.0, nr * dw)
            tx = min(cx + r + 3.0, dx + dw - 26.0)
            ty = max(dy + 2.0, cy - 9.0)
            p.fillRect(QRectF(tx - 1.0, ty - 1.0, 22.0, 12.0),
                       theme.alpha(theme.Q.BG, 0.68))
            self.text_at(p, tx, ty, f"{hfr:.1f}", color=theme.Q.TEXT_DIM)
        # -- 星表叠加(Tycho):按 WCS 推到图上的真实星,亮星带名字 -------
        for nx, ny, mag, name in self._wcs_stars:
            if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
                continue
            cx = dx + nx * dw
            cy = dy + ny * dh
            r = max(2.0, 4.2 - (11.0 - mag) * 0.25)
            p.setPen(QPen(theme.alpha(theme.Q.CHART_C, 0.85), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), r, r)
            if name and mag <= 7.5:
                self.text_at(p, cx + r + 2.0, cy - 7.0, name,
                             color=theme.alpha(theme.Q.CHART_C, 0.9))
        # -- 取景四角 + 旋转角 ---------------------------------------
        p.setPen(QPen(theme.Q.ACCENT_DIM, 1.4))
        arm = 14.0
        for cx, cy, sx, sy in ((rect.left(), rect.top(), 1, 1),
                               (rect.right(), rect.top(), -1, 1),
                               (rect.left(), rect.bottom(), 1, -1),
                               (rect.right(), rect.bottom(), -1, -1)):
            p.drawLine(QPointF(cx, cy), QPointF(cx + sx * arm, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy + sy * arm))
        self.text_at(p, rect.right() - 2.0, rect.top() + 3.0,
                     _("旋转 {:.1f}°").format(self._angle),
                     color=theme.Q.TEXT_FAINT, align_right=True)
        # -- 帧间差分 PiP --------------------------------------------
        if self._diff is not None and not self._diff.isNull():
            pw = min(dw * 0.32, 150.0)
            ph = pw * self._diff.height() / max(1, self._diff.width())
            pr = QRectF(rect.right() - pw - 8.0, rect.top() + 20.0, pw, ph)
            p.drawImage(pr, self._diff)
            p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRect(pr)
            if self._diff_txt:
                p.fillRect(QRectF(pr.x(), pr.bottom() - 13.0, pr.width(), 13.0),
                           theme.alpha(theme.Q.BG, 0.7))
                self.text_at(p, pr.x() + 3.0, pr.bottom() - 13.0,
                             self._diff_txt, color=theme.Q.TEXT_DIM)
        p.restore()
        # -- 来源带(文件名/帧号/滤镜 · 视场)--------------------------
        meta = " · ".join(b for b in (self._meta, self._fov) if b)
        if meta:
            p.fillRect(QRectF(rect.left(), rect.bottom() - 15.0,
                              rect.width(), 15.0),
                       theme.alpha(theme.Q.BG, 0.72))
            self.text_at(p, rect.left() + 5.0, rect.bottom() - 15.0,
                         meta, color=theme.Q.TEXT_DIM, maxw=rect.width())


class SessionTimeline(Canvas):
    """会话时间轴:开始 → 现在 → 预计结束,以及中天翻转标记。

    比"开始 22:14 · 已拍 38/120 · 预计 03:41"三行字更像一张图:
    用户一眼看到的是**进度条走到哪**、剩下多长、翻转点在不在今晚这段里。
    时间全部由调用方算好传入(unix 秒),这里不做任何猜测。
    """

    def __init__(self, height: int = 54, parent: QWidget | None = None):
        super().__init__(height=height, parent=parent)
        self._span: tuple | None = None
        self._flip: float | None = None
        self._pct = 0.0
        self._label = ""

    def set_span(self, start: float, now: float, end: float,
                 *, flip: float | None = None, pct: float = 0.0,
                 label: str = "") -> None:
        self._span = (float(start), float(now), float(end)) if end > start else None
        self._flip = float(flip) if flip else None
        self._pct = max(0.0, min(1.0, float(pct)))
        self._label = label
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        if self._span is None:
            self.text_at(p, 2.0, h / 2.0 - 8.0, self._label or _("未设定计划"),
                         color=theme.Q.TEXT_FAINT)
            return
        start, now, end = self._span
        pad = 6.0
        track_y = 14.0
        track_h = 8.0
        x0, x1 = pad, w - pad
        span = end - start

        def x_of(t: float) -> float:
            return x0 + max(0.0, min(1.0, (t - start) / span)) * (x1 - x0)

        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(x0, track_y, x1 - x0, track_h), 4.0, 4.0)
        p.setBrush(theme.Q.ACCENT)
        done_w = max(0.0, x_of(now) - x0)
        if done_w > 0.5:
            p.drawRoundedRect(QRectF(x0, track_y, done_w, track_h), 4.0, 4.0)
        # 中天翻转:在今晚这段里才画
        if self._flip is not None and start <= self._flip <= end:
            fx = x_of(self._flip)
            p.setPen(QPen(theme.Q.WARN, 1.4))
            p.drawLine(QPointF(fx, track_y - 4.0), QPointF(fx, track_y + track_h + 4.0))
            self.text_at(p, fx - 10.0, track_y + track_h + 6.0, _("翻转"),
                         color=theme.Q.WARN)
        # 现在刻度
        nx = x_of(now)
        p.setPen(QPen(theme.Q.TEXT, 2.0))
        p.drawLine(QPointF(nx, track_y - 3.0), QPointF(nx, track_y + track_h + 3.0))
        self.text_at(p, x0, track_y + track_h + 6.0,
                     datetime.fromtimestamp(start).strftime("%H:%M"),
                     color=theme.Q.TEXT_FAINT)
        self.text_at(p, x1, track_y + track_h + 6.0,
                     datetime.fromtimestamp(end).strftime("%H:%M"),
                     color=theme.Q.TEXT_FAINT, align_right=True)
        self.text_at(p, x1, 0.0, _("{:.0f}%").format(self._pct * 100.0),
                     color=theme.Q.ACCENT, align_right=True)


class SizeBreakdown(Canvas):
    """文件大小构成:一条分段横条 + 图例(大小/占比)。

    文件管理页要回答"这个目录被什么占满了",一排文件大小数字回答不了;
    按类型分段的条一眼就能看出 FITS 占了多少、日志是不是异常地大。
    """

    _FIELDS = ("CHART_A", "CHART_B", "CHART_C", "TEXT_FAINT")

    def __init__(self, height: int = 26, parent: QWidget | None = None):
        super().__init__(height=height, parent=parent)
        self._parts: list[tuple[str, int]] = []

    def set_parts(self, parts) -> None:
        self._parts = [(str(k), int(v)) for k, v in (parts or ()) if int(v) > 0]
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        total = sum(v for _k, v in self._parts)
        if total <= 0:
            self.text_at(p, 2.0, 4.0, _("目录里没有文件"), color=theme.Q.TEXT_FAINT)
            return
        bar_h = 6.0
        x = 0.0
        for i, (name, val) in enumerate(self._parts):
            seg = (w - 2.0) * val / total
            color = getattr(theme.Q, self._FIELDS[i % len(self._FIELDS)])
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawRect(QRectF(1.0 + x, h - bar_h - 2.0, max(1.0, seg), bar_h))
            x += seg
        bits = []
        for i, (name, val) in enumerate(self._parts[:4]):
            bits.append(_("{n} {s}").format(
                n=name, s=human_size(val)))
        self.text_at(p, 1.0, 0.0, " · ".join(bits),
                     color=theme.Q.TEXT_FAINT, maxw=w - 2.0)


class NightTimeline(Canvas):
    """整夜时间条:昏影终→晨光始,目标块按时间段排开,标出当前时刻与翻转点。

    比"会话表里一行预计结束"更像一张图:一晚拍到哪些目标、各自多长、
    现在走到哪、离天亮还有多少,都在同一条轴上。
    """

    _COLORS = ("CHART_A", "CHART_B", "CHART_C", "ACCENT")

    def __init__(self, height: int = 92, parent: QWidget | None = None):
        # 只定最小高:时间条随底部板块一起拖大(用户验收:板块可缩放)
        super().__init__(parent=parent)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._span: tuple[float, float] | None = None
        self._now = 0.0
        self._blocks: list[tuple[float, float, str, float]] = []
        self._flip: float | None = None
        self._marks: dict[str, float | None] = {}
        # 可视窗口(占整夜的分数)。滚轮缩放,双击复位 —— 用户验收:支持 zoom
        self._view = (0.0, 1.0)

    def set_data(self, *, start: float | None, end: float | None,
                 now: float, blocks=(), flip: float | None = None,
                 marks: dict | None = None) -> None:
        self._span = (float(start), float(end)) if start and end and end > start else None
        self._now = float(now)
        self._blocks = [(float(a), float(b), str(n), float(p))
                        for a, b, n, p in (blocks or ())]
        self._flip = float(flip) if flip else None
        self._marks = dict(marks or {})
        self.update()

    ZOOM_MIN_H = 900.0     # 缩放下限:可视窗不小于 15 分钟

    def wheelEvent(self, ev):  # noqa: N802 - Qt 命名
        if self._span is None:
            super().wheelEvent(ev)
            return
        delta = ev.angleDelta().y()
        if delta == 0:
            super().wheelEvent(ev)
            return
        v0, v1 = self._view
        width = v1 - v0
        k = 1 / 1.25 if delta > 0 else 1.25
        nv0, nv1 = v0 + width * (1 - k) / 2.0, v1 - width * (1 - k) / 2.0
        total = self._span[1] - self._span[0]
        if (nv1 - nv0) * total < self.ZOOM_MIN_H:
            return                      # 再缩就看不清了
        nv0, nv1 = max(0.0, nv0), min(1.0, nv1)
        self._view = (nv0, nv1)
        self.update()
        ev.accept()

    def mouseDoubleClickEvent(self, ev):  # noqa: N802 - Qt 命名
        self._view = (0.0, 1.0)
        self.update()
        ev.accept()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        if self._span is None:
            self.text_at(p, 2.0, h / 2.0 - 6.0, _("今晚还没有可用的时段"),
                         color=theme.Q.TEXT_FAINT)
            return
        start, end = self._span
        v0, v1 = self._view
        sv = start + (end - start) * v0        # 可视窗的实际起止
        ev_ = start + (end - start) * v1
        span = max(60.0, ev_ - sv)
        pad = 6.0
        x0, x1 = pad, w - pad
        # 五条横排:目标名 / 条 / 每段起止 / 整点刻度 / 夜长与现在
        name_y = 2.0
        bar_y = 24.0
        bar_h = 14.0
        range_y = bar_y + bar_h + 4.0
        tick_y = range_y + 14.0
        foot_y = h - 14.0

        def x_of(t: float) -> float:
            return x0 + max(0.0, min(1.0, (t - sv) / span)) * (x1 - x0)

        # -- 刻度:按可视窗密度选步长(1/2/3/6 小时),缩放后自动加密 ----
        steps = (3600.0, 7200.0, 10800.0, 21600.0)
        px_per_hour = (x1 - x0) / (span / 3600.0)
        step = next((s for s in steps if px_per_hour * s / 3600.0 >= 52.0),
                    steps[-1])
        hours: list[float] = []
        t = (math.floor(sv / step) + 1) * step
        while t <= ev_:
            hours.append(t)
            t += step
        for hh in hours:
            hx = x_of(hh)
            p.setPen(QPen(theme.alpha(theme.Q.CHART_GRID, 0.55), 1.0))
            p.drawLine(QPointF(hx, bar_y - 2.0), QPointF(hx, bar_y + bar_h + 2.0))

        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(x0, bar_y, x1 - x0, bar_h), 3.0, 3.0)
        for i, (a, b, name, prog) in enumerate(self._blocks):
            if b <= sv or a >= ev_:
                continue
            ax, bx = x_of(max(a, sv)), x_of(min(b, ev_))
            col = getattr(theme.Q, self._COLORS[i % len(self._COLORS)])
            p.setBrush(theme.alpha(col, 0.35))
            p.drawRoundedRect(QRectF(ax, bar_y, max(2.0, bx - ax), bar_h),
                              3.0, 3.0)
            done = max(0.0, min(1.0, prog))
            if done > 0:
                p.setBrush(col)
                p.drawRoundedRect(QRectF(ax, bar_y, max(1.0, (bx - ax) * done),
                                         bar_h), 3.0, 3.0)
            bwid = bx - ax
            if bwid > 34.0 and name:
                self.text_at(p, ax + 3.0, name_y, name,
                             color=theme.Q.TEXT_DIM, maxw=bwid - 4.0)
            # 这一段从几点拍到几点 —— 用户验收要的"目标几点到几点"
            if bwid > 64.0:
                self.text_at(
                    p, ax + 3.0, range_y,
                    _("{a}–{b}").format(
                        a=datetime.fromtimestamp(a).strftime("%H:%M"),
                        b=datetime.fromtimestamp(b).strftime("%H:%M")),
                    color=theme.Q.TEXT_FAINT, maxw=bwid - 4.0)
        # 当前时刻
        if sv <= self._now <= ev_:
            nx = x_of(self._now)
            p.setPen(QPen(theme.Q.TEXT, 1.6))
            p.drawLine(QPointF(nx, bar_y - 3.0), QPointF(nx, bar_y + bar_h + 3.0))
        # 中天翻转:虚线 + 顶部小三角,不占文字位
        if self._flip and sv <= self._flip <= ev_:
            fx = x_of(self._flip)
            p.setPen(QPen(theme.Q.WARN, 1.2, Qt.DashLine))
            p.drawLine(QPointF(fx, bar_y - 1.0), QPointF(fx, bar_y + bar_h + 1.0))
            p.setPen(Qt.NoPen)
            p.setBrush(theme.Q.WARN)
            p.drawPolygon(QPolygonF([QPointF(fx - 3.5, bar_y - 3.0),
                                     QPointF(fx + 3.5, bar_y - 3.0),
                                     QPointF(fx, bar_y + 1.0)]))
        # 月升月落:竖线 + 标签;标签先占位,整点数字让开
        taken: list[tuple[float, float]] = []
        for key, label in (("moonrise", _("月升")), ("moonset", _("月落"))):
            mt = self._marks.get(key)
            if not mt or not (sv <= mt <= ev_):
                continue
            mx = x_of(mt)
            p.setPen(QPen(theme.Q.CHART_C, 1.0))
            p.drawLine(QPointF(mx, bar_y + bar_h + 2.0),
                       QPointF(mx, bar_y + bar_h + 6.0))
            # 占位宽度按**标签实际宽度**算:英文 "Moonrise" 比中文"月升"
            # 宽一倍,固定 24px 会让紧挨着的整点数字压在它上面
            f = QFont(p.font())
            f.setPixelSize(theme.Font.TINY)
            lw = float(QFontMetrics(f).horizontalAdvance(label)) + 4.0
            lx = min(max(x0, mx + 2.0), x1 - lw)
            self.text_at(p, lx, tick_y, label, color=theme.Q.CHART_C)
            taken.append((lx, lx + lw))

        def _free(x: float, wd: float) -> bool:
            return all(x + wd < a - 6.0 or x > b + 6.0 for a, b in taken)

        for hh in hours:
            hx = x_of(hh)
            if not _free(hx - 2.0, 30.0):
                continue
            self.text_at(p, hx, tick_y,
                         datetime.fromtimestamp(hh).strftime("%H:%M"),
                         color=theme.Q.TEXT_FAINT)
        # 脚注:昏影终 / 现在与夜程 / 晨光始;缩放时提示可双击复位
        if v1 - v0 < 0.999:
            self.text_at(p, x1, 2.0, _("×{g:.1f} · 双击复位").format(
                             g=1.0 / (v1 - v0)),
                         color=theme.Q.TEXT_FAINT, align_right=True)
        self.text_at(p, x0, foot_y,
                     _("{t} 昏影终").format(
                         t=datetime.fromtimestamp(sv).strftime("%H:%M")),
                     color=theme.Q.TEXT_DIM)
        self.text_at(p, x1, foot_y,
                     _("{t} 晨光始").format(
                         t=datetime.fromtimestamp(ev_).strftime("%H:%M")),
                     color=theme.Q.TEXT_DIM, align_right=True)
        pct = (self._now - start) / (end - start) * 100.0
        self.text_at(p, w / 2.0 - 40.0, foot_y,
                     _("现在 {now} · 夜 {pct:.0f}%").format(
                         now=datetime.fromtimestamp(self._now).strftime("%H:%M"),
                         pct=max(0.0, min(100.0, pct))),
                     color=theme.Q.TEXT_FAINT)


def format_arcmin_dms(arcmin: float, *, sign: bool = False) -> str:
    """角分 → DD:MM:SS(度/分/秒)。极轴误差用户验收要这个写法。"""
    a = abs(float(arcmin))
    d = int(a // 60)
    m = int(a % 60)
    s = (a * 60.0) % 60.0
    prefix = ("-" if arcmin < 0 else "+") if sign else ""
    return f"{prefix}{d}°{m:02d}′{s:04.1f}″"


class TaskList(Canvas):
    """多目标任务列表:一个目标一行,行内按帧类型拆开计数。

    Autorun 日志本来就按「目标块 → 拍摄组」组织,组上带 light/dark/flat/bias,
    所以平场、暗场、偏置不是另立一项任务,而是同一个目标下面的几项小计数 ——
    一眼能看出"这目标的平场到底拍了没有"。日志里还没有目标块时明说,不画空表。
    """

    _COLORS = ("CHART_A", "CHART_B", "CHART_C", "ACCENT")
    _TYPE_LABEL = {"light": N_("亮场"), "dark": N_("暗场"),
                   "flat": N_("平场"), "bias": N_("偏置")}
    ROW_H = 42.0

    def __init__(self, height: int = 56, parent: QWidget | None = None):
        super().__init__(0, height, parent)
        self.setMinimumHeight(height)
        # 竖向下限用 Preferred 而不是 Ignored:Ignored 会让 QLayout 把
        # minimumSize 当成 0,后面的表就压在任务列表上(踩过)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Preferred)
        self._tasks: list[dict] = []
        self._now = time.time()

    def set_tasks(self, tasks, now: float | None = None) -> None:
        self._tasks = [dict(t) for t in (tasks or ())]
        self._now = float(now if now is not None else time.time())
        # 高度跟着任务数走:一个目标就一行,别留一大片空表身
        want = self.ROW_H * max(1, min(len(self._tasks), 5)) + 6.0
        self.setFixedHeight(max(self.minimumHeight(), want))
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        if not self._tasks:
            self.text_at(p, 8.0, h / 2.0 - 8.0, _("日志里还没有目标块"),
                         color=theme.Q.TEXT_FAINT)
            return
        rh = self.ROW_H
        fit = max(1, int(h // rh))
        rows = self._tasks[:fit]
        if len(self._tasks) > fit:      # 放不下就给最后一行腾位写"还有 n 个"
            rows = self._tasks[:max(1, fit - 1)]
        y = 2.0
        for i, t in enumerate(rows):
            self._row(p, w, y, rh, t, i)
            y += rh
        rest = len(self._tasks) - len(rows)
        if rest > 0:
            self.text_at(p, 8.0, min(y + 1.0, h - 14.0),
                         _("另有 {n} 个目标未显示").format(n=rest),
                         color=theme.Q.TEXT_FAINT)

    def _row(self, p: QPainter, w: float, y: float, rh: float,
             t: dict, i: int) -> None:
        col = getattr(theme.Q, self._COLORS[i % len(self._COLORS)])
        active = bool(t.get("active"))
        # 左侧色条:这条目标对应时间轴上的哪一段
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(0.0, y + 3.0, 2.0, rh - 10.0), 1.0, 1.0)
        name = str(t.get("target") or "—")
        self.text_at(p, 7.0, y,
                     name, color=theme.Q.TEXT if active else theme.Q.TEXT_DIM,
                     size=theme.Font.BODY, bold=active, maxw=w - 96.0)
        span = str(t.get("span") or "")
        if span:
            self.text_at(p, w - 3.0, y + 1.0, span,
                         color=theme.Q.TEXT_FAINT, align_right=True)
        # 帧类型计数:亮场 / 暗场 / 平场 / 偏置 各自 done/planned
        f = QFont(p.font())
        f.setPixelSize(theme.Font.TINY)
        fm = QFontMetrics(f)
        p.setFont(f)
        x = 7.0
        base_y = y + 15.0 + fm.ascent()
        for g in (t.get("groups") or ()):
            kind = str(g.get("frame_type") or "light")
            label = _(self._TYPE_LABEL.get(kind, kind))
            done = g.get("done") or 0
            plan = g.get("planned")
            txt = (f"{label} {done}/{plan}" if plan else f"{label} {done}")
            if x + fm.horizontalAdvance(txt) > w - 6.0:
                break
            if x > 7.0:
                p.setPen(theme.Q.TEXT_FAINT)
                p.drawText(QPointF(x, base_y), " · ")
                x += fm.horizontalAdvance(" · ")
                p.setFont(f)
            p.setPen(theme.Q.TEXT if kind == "light" else theme.Q.TEXT_DIM)
            p.drawText(QPointF(x, base_y), txt)
            x += fm.horizontalAdvance(txt)
        # 进度条
        done, plan = t.get("done") or 0, t.get("planned")
        bx, bw = 7.0, w - 10.0
        by = y + rh - 7.0
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(bx, by, bw, 3.0), 1.5, 1.5)
        if plan:
            frac = max(0.0, min(1.0, float(done) / float(plan)))
            p.setBrush(col)
            p.drawRoundedRect(QRectF(bx, by, max(1.0, bw * frac), 3.0),
                              1.5, 1.5)


class TempTrend(Canvas):
    """**相机传感器**温度曲线(不是环境温度)。左/右给最低/最高,右端给当前值。"""

    def __init__(self, height: int = 44, parent: QWidget | None = None):
        super().__init__(height=height, parent=parent)
        self.setMinimumWidth(140)
        self._values: list[float] = []

    def set_values(self, values) -> None:
        self._values = [float(v) for v in (values or ())
                        if v is not None]
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        if not self._values:
            self.text_at(p, 4.0, h / 2.0 - 6.0, _("传感器温度 —"),
                         color=theme.Q.TEXT_FAINT)
            return
        vals = self._values[-40:]
        lo, hi = min(vals), max(vals)
        span = hi - lo
        if span < 0.1:
            lo, hi, span = lo - 0.5, hi + 0.5, 1.0
        pad_l, pad_r = 4.0, 52.0
        top, base = 14.0, h - 4.0
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(pad_l, base), QPointF(w - pad_r, base))
        n = max(1, len(vals) - 1)
        path = QPainterPath()
        for i, v in enumerate(vals):
            x = pad_l + i / n * (w - pad_l - pad_r)
            y = base - (v - lo) / span * (base - top)
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        p.setPen(QPen(theme.Q.CHART_A, 1.4, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(path)
        self.text_at(p, pad_l, 0.0,
                     _("高 {hi:.1f}° · 低 {lo:.1f}°").format(hi=hi, lo=lo),
                     color=theme.Q.TEXT_FAINT, maxw=w - pad_r - 8.0)
        self.text_at(p, w - 2.0, base - 12.0,
                     _("{:.1f} °C").format(vals[-1]),
                     color=theme.Q.ACCENT, bold=True, align_right=True)


class PolarAlign(Canvas):
    """极轴误差靶标:带刻度的同心圆 + 偏差点 + 上下左右调整箭头。

    靶心是真极轴,点是**当前指向相对极轴的偏差**(来自导星漂移反解)。
    点在右侧 = 极轴偏东 → 方位往西调(箭头向左);点在下方 = 极轴偏低 →
    仰角抬高(箭头向上)。外圈刻度按 1′/5′/10′ 标,方便看数量级。
    """

    def __init__(self, width: int = 440, height: int = 106,
                 parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        # 最小尺寸而不是固定:放进竖向 Splitter 后,板块拖大靶标跟着长
        self.setMinimumSize(width, height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._az = 0.0
        self._alt = 0.0
        self._total = None
        self._note = ""
        self._asiair = None     # ASIAIR 自己报告的极轴误差(角分)

    def set_error(self, az_arcmin: float, alt_arcmin: float,
                  total_arcmin: float | None, note: str = "",
                  *, asiair_arcmin: float | None = None) -> None:
        self._az = float(az_arcmin)
        self._alt = float(alt_arcmin)
        self._total = total_arcmin
        self._note = note
        self._asiair = asiair_arcmin
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        # 靶标吃满画布高度:半径由高度定,不写死 —— 用户要求"标靶再放大点"
        r = max(24.0, min(h / 2.0 - 3.0, w * 0.16))
        cx, cy = r + 10.0, h / 2.0
        p.setBrush(Qt.NoBrush)
        # 同心圆刻度:10′ / 5′ / 2′
        for frac, label in ((1.0, "10′"), (0.5, "5′"), (0.2, "2′")):
            p.setPen(QPen(theme.Q.CHART_GRID if frac > 0.2 else theme.Q.CHART_AXIS,
                          1.0))
            p.drawEllipse(QPointF(cx, cy), r * frac, r * frac)
            self.text_at(p, cx + r * frac + 2.0, cy - 6.0, label,
                         color=theme.Q.TEXT_FAINT)
        # 十字
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
        p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
        # 靶心:真极轴所在的中心点(实心小圆 + 外圈),和偏差的橙色点区分开
        p.setPen(QPen(theme.Q.TEXT_FAINT, 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(cx, cy), 4.5, 4.5)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.TEXT_FAINT)
        p.drawEllipse(QPointF(cx, cy), 1.4, 1.4)
        if self._total is None:
            x = 2 * r + 26.0
            a_txt = (format_arcmin_dms(self._asiair)
                     if self._asiair is not None else _("未记录"))
            self.text_at(p, x, 10.0, _("ASIAIR 对齐 {}").format(a_txt),
                         color=theme.Q.TEXT, maxw=w - x - 2.0)
            self.text_at(p, x, 34.0, _("PHD2 反解不可用"), color=theme.Q.TEXT_FAINT)
            return
        # 偏差点:az 正=东(右),alt 正=高(上);10′ → 满半径
        scale = r / 10.0
        dx = max(-r, min(r, self._az * scale))
        dy = max(-r, min(r, -self._alt * scale))
        px, py = cx + dx, cy + dy
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.WARN)
        p.drawEllipse(QPointF(px, py), 5.0, 5.0)
        # 调整箭头(朝靶心):偏差点 → 靶心方向的箭头,按偏差量给长度
        p.setPen(QPen(theme.Q.ACCENT, 2.0))
        arrow = 12.0
        if abs(dx) > 2.0:
            sx = px - arrow if dx > 0 else px + arrow
            p.drawLine(QPointF(px, py), QPointF(sx, py))
            p.drawLine(QPointF(sx, py), QPointF(sx + (4.0 if dx > 0 else -4.0), py - 4.0))
            p.drawLine(QPointF(sx, py), QPointF(sx + (4.0 if dx > 0 else -4.0), py + 4.0))
        if abs(dy) > 2.0:
            sy = py - arrow if dy > 0 else py + arrow
            p.drawLine(QPointF(px, py), QPointF(px, sy))
            p.drawLine(QPointF(px, sy), QPointF(px - 4.0, sy + (4.0 if dy > 0 else -4.0)))
            p.drawLine(QPointF(px, sy), QPointF(px + 4.0, sy + (4.0 if dy > 0 else -4.0)))
        # 读数
        x = 2 * r + 26.0
        # 两路来源分开列:ASIAIR 对齐结果(有就用)与 PHD2 漂移反解
        asiair_txt = (format_arcmin_dms(self._asiair)
                      if self._asiair is not None else _("未记录"))
        self.text_at(p, x, 0.0,
                     _("极轴误差 {}").format(format_arcmin_dms(self._total)),
                     color=theme.Q.ACCENT, size=theme.Font.METRIC, bold=True,
                     maxw=w - x - 2.0)
        r0 = h * 0.36
        self.text_at(p, x, r0,
                     _("ASIAIR 对齐 {}  ·  PHD2 反解 {}").format(
                         asiair_txt, format_arcmin_dms(self._total)),
                     color=theme.Q.TEXT, maxw=w - x - 2.0)
        self.text_at(p, x, r0 + h * 0.20,
                     _("方位 {} · 高度 {}").format(
                         format_arcmin_dms(self._az, sign=True),
                         format_arcmin_dms(self._alt, sign=True)),
                     color=theme.Q.TEXT_DIM, maxw=w - x - 2.0)
        if self._note:
            self.text_at(p, x, r0 + h * 0.40, self._note,
                         color=theme.Q.TEXT_FAINT, maxw=w - x - 2.0)


class StatusDot(Canvas):
    """连接状态点:实心点 + 外圈。绿=有数据 / 红=曾见但当前缺失 / 灰=无数据。

    SMB 侧拿不到真正的"连接状态",所以三态必须按**文件证据**定义,
    tooltip 里写清楚:有本帧数据、只在早前日志里出现过、从未出现。
    """

    def __init__(self, size: int = 14, parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        self.setFixedSize(size, size)
        self._state: str | None = None

    def set_state(self, state: str | None) -> None:
        self._state = state
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        cx, cy = w / 2.0, h / 2.0
        color = (theme.Q.OK if self._state == "ok" else
                 theme.Q.BAD if self._state == "bad" else
                 theme.Q.TEXT_FAINT)
        p.setPen(QPen(theme.alpha(color, 0.55), 1.0))
        p.setBrush(Qt.NoBrush)
        r_ring = max(4.0, w / 2.0 - 1.0)
        p.drawEllipse(QPointF(cx, cy), r_ring, r_ring)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        r = max(1.8, w * 0.20)
        p.drawEllipse(QPointF(cx, cy), r, r)


class MoonSun(Canvas):
    """月相 + 太阳轨迹:一张图里同时给"月亮现在什么样"和"太阳走到哪"。

    左边是真实明暗界线的月盘,右边是本地一天的高度角曲线(地平线下压暗)。
    两者共用同一块底板,不再各占一张卡 —— 用户验收:"把月面和太阳合并在一起"。
    """

    def __init__(self, width: int = 250, height: int = 124,
                 parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        self.setFixedSize(width, height)
        self._illum = 0.5
        self._waxing = True
        self._path: list[tuple[float, float]] = []
        self._target: list[tuple[float, float]] = []
        self._now = 0.0
        self._marks: dict[str, float | None] = {}

    def set_data(self, *, illum: float, waxing: bool, path=None,
                 target_path=None, now: float = 0.0,
                 marks: dict | None = None) -> None:
        self._illum = min(1.0, max(0.0, float(illum)))
        self._waxing = bool(waxing)
        self._path = [(float(a), float(b)) for a, b in (path or ())]
        self._target = [(float(a), float(b)) for a, b in (target_path or ())]
        self._now = float(now)
        self._marks = dict(marks or {})
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        # -- 左:月盘 -------------------------------------------------
        r = min(34.0, (h - 24.0) / 2.0)
        cx, cy = r + 12.0, h / 2.0 - 4.0
        k = self._illum
        cos_i = 1.0 - 2.0 * k
        side = 1.0 if self._waxing else -1.0
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawEllipse(QPointF(cx, cy), r, r)
        rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
        path = QPainterPath()
        start = 90.0 if side > 0 else 270.0
        path.arcMoveTo(rect, start)
        path.arcTo(rect, start, 180.0)
        er = r * abs(cos_i)
        erect = QRectF(cx - er, cy - r, 2 * er, 2 * r)
        if k >= 0.5:
            path.arcTo(erect, start - 180.0, 180.0)
        else:
            path.arcTo(erect, start - 180.0, -180.0)
        path.closeSubpath()
        p.setPen(QPen(theme.Q.BORDER_HI, 0.8))
        p.setBrush(theme.Q.TEXT)
        p.drawPath(path)
        self.text_at(p, cx - r, h - 14.0,
                     _("{:.0f}% 照亮").format(k * 100.0),
                     color=theme.Q.TEXT_FAINT)
        # -- 右:高度角曲线(太阳 + 目标)------------------------------
        # 纵轴只取 0–90°(地平线以上才是"能不能拍")—— 之前压进 ±90° 整段,
        # 太阳的 24h 折线和目标曲线在半张卡里互相穿插,重叠得读不出来。
        x0 = cx + r + 18.0
        x1 = w - 30.0
        top = 10.0
        base = h - 26.0
        if x1 - x0 < 40.0:
            return

        def xy(t: float, alt: float, *, clamp: bool = True) -> QPointF:
            x = x0 + max(0.0, min(86400.0, t)) / 86400.0 * (x1 - x0)
            a = max(-90.0, min(90.0, alt))
            if clamp:
                a = max(0.0, a)          # 地平线以下一律压到基线
            return QPointF(x, base - a / 90.0 * (base - top))

        # 地平线(基线)+ 45°/90° 细刻度
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(x0, base), QPointF(x1, base))
        p.setPen(QPen(theme.Q.CHART_GRID, 1.0))
        for alt in (45.0, 90.0):
            yy = base - alt / 90.0 * (base - top)
            p.drawLine(QPointF(x0, yy), QPointF(x1, yy))
        self.text_at(p, x1 + 2.0, base - 5.0, "0°", color=theme.Q.TEXT_FAINT)
        self.text_at(p, x1 + 2.0, base - (base - top) * 0.5 - 5.0, "45",
                     color=theme.Q.TEXT_FAINT)
        self.text_at(p, x1 + 2.0, top - 5.0, "90", color=theme.Q.TEXT_FAINT)

        def curve(pts, pen: QPen) -> None:
            """0–90° 高度曲线:地平线下的点压到基线上。**画线不填充** ——
            沿基线走的一段就是"在地平线下"的夜弧,读得出天什么时候黑。"""
            path = QPainterPath()
            for i, (tt, alt) in enumerate(pts):
                pt = xy(tt, alt)
                if i == 0:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
            p.setBrush(Qt.NoBrush)
            p.setPen(pen)
            p.drawPath(path)

        if self._path:
            # 太阳:暖色细线;目标:强调色粗线
            curve(self._path, QPen(theme.alpha(theme.Q.WARN, 0.8), 1.1))
            if self._target:
                curve(self._target, QPen(theme.Q.ACCENT, 1.6,
                                         Qt.SolidLine, Qt.RoundCap))
            for name, color in (("sunrise", theme.Q.WARN),
                                ("sunset", theme.Q.WARN)):
                tt = self._marks.get(name)
                if tt is None:
                    continue
                p.setPen(Qt.NoPen)
                p.setBrush(color)
                p.drawEllipse(xy(tt, 0.0), 2.4, 2.4)
            # 当前时刻竖线:只在太阳数据上标
            now_t = self._now % 86400.0
            alt = min(self._path, key=lambda e: abs(e[0] - now_t))[1]
            nx = x0 + (now_t / 86400.0) * (x1 - x0)
            ny = base - max(0.0, alt) / 90.0 * (base - top)
            p.setPen(QPen(theme.Q.TEXT, 1.1))
            p.drawLine(QPointF(nx, top), QPointF(nx, base))
            p.setPen(Qt.NoPen)
            p.setBrush(theme.Q.TEXT)
            p.drawEllipse(QPointF(nx, ny), 2.4, 2.4)
        # 图例:小色点 + 单行小字,压在基线下
        lx = x0 + 2.0
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.WARN)
        p.drawEllipse(QPointF(lx, base + 12.0), 2.2, 2.2)
        self.text_at(p, lx + 6.0, base + 6.0, _("太阳"),
                     color=theme.Q.TEXT_DIM)
        if self._target:
            p.setBrush(theme.Q.ACCENT)
            p.drawEllipse(QPointF(lx + 36.0, base + 12.0), 2.2, 2.2)
            self.text_at(p, lx + 42.0, base + 6.0, _("目标"),
                         color=theme.Q.TEXT_DIM)


class SunPath(Canvas):
    """太阳轨迹:本地一天的高度角曲线,标出日出/日落/昏影/晨光与当前时刻。

    横轴是本地时刻(0–24 h),纵轴是高度角(-90°–+90°)。地平线以下压暗;
    这是**几何近似**(不含地形遮挡),分钟级就够用 —— 它回答的是
    "天什么时候黑、现在离天亮还有多久",不是授时。
    """

    def __init__(self, width: int = 110, height: int = 120,
                 parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        self.setFixedSize(width, height)
        self._path: list[tuple[float, float]] = []
        self._now: float = 0.0
        self._marks: dict[str, float | None] = {}

    def set_path(self, path, now: float, marks: dict | None = None) -> None:
        """``path`` = [(本地秒(0–86400), alt)];``marks`` = 名称→本地秒(可缺)。"""
        self._path = [(float(t), float(a)) for t, a in (path or ())]
        self._now = float(now)
        self._marks = dict(marks or {})
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        if not self._path:
            self.text_at(p, 6.0, h / 2.0 - 6.0, _("太阳轨迹 —"),
                         color=theme.Q.TEXT_FAINT)
            return
        pad = 8.0
        top = 8.0
        base = h - 16.0
        x0, x1 = pad, w - pad
        y_mid = base - (base - top) * (90.0 / 180.0)   # alt=0 的位置

        def xy(t: float, alt: float) -> QPointF:
            x = x0 + max(0.0, min(86400.0, t)) / 86400.0 * (x1 - x0)
            y = base - (max(-90.0, min(90.0, alt)) + 90.0) / 180.0 * (base - top)
            return QPointF(x, y)

        # 地平线
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(x0, y_mid), QPointF(x1, y_mid))
        # 轨迹
        path = QPainterPath()
        for i, (t, alt) in enumerate(self._path):
            pt = xy(t, alt)
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        p.setPen(QPen(theme.Q.TEXT_DIM, 1.3))
        p.drawPath(path)
        # 标记点:日出/日落/昏影/晨光
        for name, color in (("dawn", theme.Q.TEXT_FAINT),
                            ("dusk", theme.Q.TEXT_FAINT),
                            ("sunrise", theme.Q.WARN),
                            ("sunset", theme.Q.WARN)):
            t = self._marks.get(name)
            if t is None:
                continue
            pt = xy(t, 0.0)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawEllipse(pt, 2.4, 2.4)
        # 现在
        now_t = self._now % 86400.0
        alt = min(self._path, key=lambda e: abs(e[0] - now_t))[1]
        c = xy(now_t, alt)
        p.setPen(QPen(theme.Q.ACCENT, 1.4))
        p.drawLine(QPointF(c.x(), top), QPointF(c.x(), base))
        p.setBrush(theme.Q.ACCENT)
        p.drawEllipse(c, 3.0, 3.0)
        self.text_at(p, x0, h - 13.0, _("太阳轨迹"), color=theme.Q.TEXT_FAINT)
        self.text_at(p, x1, h - 13.0, _("现在 {alt:+.0f}°").format(alt=alt),
                     color=theme.Q.TEXT_FAINT, align_right=True)


#: 滤镜字母的颜色:整体压暗一档,只做"认得出是哪片"的提示,不抢黑白界面。
_FILTER_COLORS = {
    "L": "#D8DEE4", "R": "#C96A6A", "G": "#7FAF7F", "B": "#7FA0C8",
    "S": "#B07FA0", "H": "#C97A5E", "O": "#6FA8A0", "N": "#9AA4AD",
}


def filter_color(name: str) -> QColor:
    if theme.current_mode() == theme.MODE_RED:
        return theme.Q.TEXT          # 红光档不给彩色:辨认靠字母
    key = (str(name or "").strip()[:1] or "").upper()
    return QColor(_FILTER_COLORS.get(key, theme.Q.TEXT_DIM))


class AnimatedCanvas(Canvas):
    """会"动"的 Canvas:显示值从旧值缓动到新值,子类按 ``self._shown`` 画。

    换滤镜、转 CAA、调焦都是机械动作 —— 数值一跳变,看不出刚才发生了什么。
    不可见时直接跳到目标值:测试和离屏截图都不会停在半路。
    """

    ANIM_MS = 320

    def __init__(self, width: int = 0, height: int = 0,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self._shown = 0.0
        self._from = 0.0
        self._to = 0.0
        self._t0 = 0.0
        self._span_ms = self.ANIM_MS
        self._timer: QTimer | None = None

    @property
    def moving(self) -> bool:
        return self._timer is not None and self._timer.isActive()

    @staticmethod
    def _ease(k: float) -> float:
        k = 0.0 if k < 0.0 else (1.0 if k > 1.0 else k)
        return 1.0 - (1.0 - k) ** 3      # ease-out cubic

    def apply_value(self, value: float, *, animate: bool = True,
                    ms: int | None = None) -> None:
        value = float(value)
        if not animate or not self.isVisible():
            if self._timer is not None:
                self._timer.stop()
            self._shown = self._to = value
            self.update()
            return
        if abs(value - self._to) < 1e-9:
            return          # 没变化就别起定时器(每 10s 刷一次会白烧 CPU)
        self._from = self._shown
        self._to = value
        self._span_ms = max(1, int(ms if ms is not None else self.ANIM_MS))
        self._t0 = time.monotonic()
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.setInterval(16)
            self._timer.timeout.connect(self._tick)
        self._timer.start()
        self.update()

    def _tick(self) -> None:
        k = (time.monotonic() - self._t0) * 1000.0 / self._span_ms
        if k >= 1.0:
            self._shown = self._to
            if self._timer is not None:
                self._timer.stop()
            self.moved_done()
        else:
            self._shown = self._from + (self._to - self._from) * self._ease(k)
        self.update()

    def moved_done(self) -> None:
        """缓动结束(子类可覆写)。"""


class FilterWheel(AnimatedCanvas):
    """滤镜轮:**电动画圆盘(换片真转)**,手动画抽屉。

    连接状态只看帧头 ``FILTER``:有名字 → 电动轮;没有 → 手动抽屉。
    电动轮顶上有一个固定的"光轴口",选中的滤片会转到口上 ——
    所以换滤镜时盘是**转过去的**,不是换个高亮圈。
    """

    ANIM_MS = 380

    #: 手动抽屉:用户点了一个槽位(参数 = 滤镜名)。纯本地状态 ——
    #: 没有真设备可查,"选中"就是"此刻在光路里"。
    slot_picked = Signal(str)

    def __init__(self, width: int = 150, height: int = 104,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Preferred)
        self.setToolTip(_("滤镜轮 · 点击设定格数与滤镜名"))
        self._slots: list[str] = []
        self._cur: str | None = None
        self._connected = False
        self._index = 0

    def set_wheel(self, slots: list[str], current: str | None,
                  connected: bool) -> None:
        slots = [str(s) for s in (slots or ())]
        cur = (current or "").strip().upper() or None
        manual = not connected
        if manual and slots == self._slots:
            # 手动抽屉:头里没有 FILTER,`cur` 恒为 None —— 不能每帧把
            # 用户点选的槽位拍回 0 号(用户验收:点了就被弹回去)
            self._cur = current
            self._connected = False
            self.update()
            return
        idx = 0
        for i, name in enumerate(slots):
            if cur and name.strip().upper() == cur:
                idx = i
                break
        had, prev = bool(self._slots), self._index
        self._slots = slots
        self._cur = current
        self._connected = bool(connected)
        self._index = idx
        self.update()
        n = max(1, len(slots))
        if not connected or not slots:
            self.apply_value(0.0, animate=False)
            return
        if not had:
            self.apply_value(float(idx), animate=False)
            return
        if idx != prev:
            # 就近转:7 格从 6 号回 0 号走一格,不绕大半圈
            d = (idx - (self._shown % n)) % n
            if d > n / 2.0:
                d -= n
            self.apply_value(self._shown + d)

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        n = len(self._slots)
        if n < 1:
            self.text_at(p, 8.0, h / 2.0 - 6.0, _("未设定滤镜"),
                         color=theme.Q.TEXT_FAINT)
            return
        if self._connected:
            self._paint_wheel(p, w, h, n)
        else:
            self._paint_drawer(p, w, h, n)

    # -- 手动切换(用户验收:手动滤镜要能自己点选)---------------------
    def mousePressEvent(self, ev):  # noqa: N802 - Qt 命名
        if self._connected:
            super().mousePressEvent(ev)      # 电动轮:点击进设定对话框
            return
        idx = self._slot_at(ev.position())
        if idx is None:
            super().mousePressEvent(ev)      # 点在空白处:进设定对话框
            return
        self._index = idx
        self.update()
        self.slot_picked.emit(self._slots[idx])

    def _slot_at(self, pos) -> int | None:
        """抽屉模式下光标落在哪个槽位;不在任何槽上返回 None。"""
        n = len(self._slots)
        if not n or self._connected:
            return None
        w, h = float(self.width()), float(self.height())
        pad, top, dh = 15.0, h * 0.24, h * 0.42
        cw = (w - 2 * pad - 6.0) / n
        x, y = float(pos.x()), float(pos.y())
        if not (top <= y <= top + dh):
            return None
        i = int((x - pad - 3.0) // cw)
        if 0 <= i < n:
            return i
        return None

    # -- 电动轮 --------------------------------------------------------
    def _paint_wheel(self, p: QPainter, w: float, h: float, n: int) -> None:
        cx = w / 2.0
        cy = h / 2.0 - 7.0
        r = min(w * 0.32, h / 2.0 - 15.0)
        if r < 16.0:
            return
        rot = -2.0 * math.pi * (self._shown % n) / n
        # 盘体
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE)
        p.drawEllipse(QPointF(cx, cy), r, r)
        # 外圈刻线随盘转 —— 转动时看得见参照物在走
        p.setPen(QPen(theme.alpha(theme.Q.BORDER_HI, 0.9), 1.0))
        for k in range(n * 6):
            a = rot + 2.0 * math.pi * k / (n * 6)
            p.drawLine(
                QPointF(cx + math.cos(a) * r * 0.90, cy + math.sin(a) * r * 0.90),
                QPointF(cx + math.cos(a) * r * 0.98, cy + math.sin(a) * r * 0.98))
        # 滤片孔
        hr = r * (0.30 if n <= 5 else 0.235)
        f = QFont(p.font())
        f.setPixelSize(max(8, int(hr * 0.98)))
        for i, name in enumerate(self._slots):
            a = -math.pi / 2.0 + 2.0 * math.pi * (i - self._shown) / n
            mx = cx + math.cos(a) * r * 0.62
            my = cy + math.sin(a) * r * 0.62
            rel = (i - (self._shown % n)) % n
            active = rel < 0.03 or rel > n - 0.03
            col = filter_color(name)
            p.setPen(QPen(col if active else theme.Q.BORDER_HI,
                          1.5 if active else 1.0))
            p.setBrush(theme.alpha(col, 0.30) if active else theme.Q.BG_ALT)
            p.drawEllipse(QPointF(mx, my), hr, hr)
            p.setPen(QPen(col if active else theme.Q.TEXT_DIM, 1.0))
            f.setBold(active)
            p.setFont(f)
            p.drawText(QRectF(mx - hr, my - hr * 0.6, 2 * hr, hr * 1.2),
                       Qt.AlignCenter, name[:2])
            if active:
                p.setPen(QPen(col, 1.2))
                p.drawLine(QPointF(cx, cy),
                           QPointF(cx + math.cos(a) * r * 0.44,
                                   cy + math.sin(a) * r * 0.44))
        # 中心毂
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawEllipse(QPointF(cx, cy), r * 0.22, r * 0.22)
        # 电机盒:贴着盘沿、沿半径方向摆 —— 浮在圆外的方框读不出"它驱动这个盘"
        p.save()
        p.translate(cx + math.cos(math.radians(45.0)) * r * 1.02,
                    cy + math.sin(math.radians(45.0)) * r * 1.02)
        p.rotate(45.0 + 90.0)
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(-r * 0.28, -r * 0.18, r * 0.56, r * 0.36),
                          3.0, 3.0)
        p.setPen(QPen(theme.alpha(theme.Q.BORDER_HI, 0.85), 1.0))
        for frac in (-0.08, 0.0, 0.08):
            p.drawLine(QPointF(-r * 0.17, r * frac * 2.0),
                       QPointF(r * 0.17, r * frac * 2.0))
        p.restore()
        # 固定光轴口:顶上一个不随盘转的三角,指进盘里
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.ACCENT)
        p.drawPolygon(QPolygonF([
            QPointF(cx - 4.0, cy - r - 4.0), QPointF(cx + 4.0, cy - r - 4.0),
            QPointF(cx, cy - r + 2.0)]))
        self.text_at(p, 2.0, h - 12.0,
                     _("EFW {n} 格 · 当前 {cur}").format(
                         n=n, cur=self._cur or "—"),
                     color=theme.Q.TEXT_FAINT, maxw=w - 4.0)

    # -- 手动抽屉 ------------------------------------------------------
    def _paint_drawer(self, p: QPainter, w: float, h: float, n: int) -> None:
        pad = 15.0
        top = h * 0.24
        dh = h * 0.42
        # 上下滑轨
        p.setPen(QPen(theme.alpha(theme.Q.BORDER_HI, 0.8), 1.0))
        p.drawLine(QPointF(pad, top - 4.0), QPointF(w - pad, top - 4.0))
        p.drawLine(QPointF(pad, top + dh + 4.0), QPointF(w - pad, top + dh + 4.0))
        # 光轴(虚线穿过抽屉):片子推到这条线上才算在光路里
        cx = w / 2.0
        p.setPen(QPen(theme.alpha(theme.Q.ACCENT, 0.5), 1.0, Qt.DashLine))
        p.drawLine(QPointF(cx, 5.0), QPointF(cx, h - 16.0))
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.ACCENT)
        p.drawPolygon(QPolygonF([
            QPointF(cx - 3.5, 2.0), QPointF(cx + 3.5, 2.0), QPointF(cx, 8.0)]))
        # 抽屉体
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE)
        p.drawRoundedRect(QRectF(pad, top, w - 2 * pad, dh), 3.0, 3.0)
        # 抽拉手柄(左侧伸出来的把手 + 三道防滑纹)
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(1.0, top + dh * 0.20, 11.0, dh * 0.60), 2.0, 2.0)
        p.setPen(QPen(theme.alpha(theme.Q.BORDER_HI, 0.9), 1.0))
        for frac in (0.36, 0.50, 0.64):
            p.drawLine(QPointF(3.5, top + dh * frac),
                       QPointF(9.5, top + dh * frac))
        # 槽位:写**完整的滤镜名**(用户要求支持 "Askar D1" 这类长名),
        # 放不下就省略号截断 —— 字号随格数给,槽少的时候名字尽量大。
        cw = (w - 2 * pad - 6.0) / n
        f = QFont(p.font())
        f.setPixelSize(theme.Font.BODY if n <= 3 else theme.Font.SMALL)
        fm = QFontMetrics(f)
        for i, name in enumerate(self._slots):
            x = pad + 3.0 + i * cw
            cell = QRectF(x + 1.5, top + dh * 0.18, cw - 3.0, dh * 0.64)
            col = filter_color(name)
            active = (i == self._index)
            p.setPen(QPen(col if active else theme.Q.BORDER_HI,
                          1.4 if active else 1.0))
            p.setBrush(theme.alpha(col, 0.28) if active else theme.Q.BG_ALT)
            p.drawRoundedRect(cell, 2.0, 2.0)
            p.setPen(QPen(col if active else theme.Q.TEXT_DIM, 1.0))
            f.setBold(active)
            p.setFont(f)
            label = fm.elidedText(name, Qt.ElideRight,
                                  int(cell.width() - 4.0))
            p.drawText(cell, Qt.AlignCenter, label)
        # 底注:当前片名**写全**(不截成两个字母),编辑提示挪进 tooltip
        self.setToolTip(_("手动滤镜轮 · 点击槽位切换;点空白处编辑滤镜名\n{}"
                          ).format("  |  ".join(self._slots)))
        cur = ""
        if 0 <= self._index < n:
            cur = " · " + self._slots[self._index]
        self.text_at(p, 2.0, h - 12.0,
                     _("手动滤镜轮") + cur,
                     color=theme.Q.TEXT_DIM,
                     bold=bool(cur), maxw=w - 4.0)


class ScopeView(AnimatedCanvas):
    """望远镜指向示意:AM3 + FF80 + 相机的**工程侧视装配图**。

    形体全部来自官方机械图的几何特征(用户给了 Product Size / Mechanical
    图,照图说话,不自由发挥):
    * FF80:大口径**短粗**镜筒(Ø120),前端口沿 + 玻璃缘在**指向方向**;
      尾部调焦座经接口堆叠接**相机方块** —— 相机永远在筒尾;
    * AM3:底盘平板 + 倾斜云台臂 + **方形头部**,头部绕臂顶俯仰,
      前面板是鞍座横板带两颗侧向锁紧旋钮,镜筒压在鞍座上;
    * 线稿用统一的工程描边(1.2px、方角块面、无卡通圆),强调色只给
      指向虚线和罗盘针。画的是示意图,左下角一行小字标明。
    """

    ANIM_MS = 420

    def __init__(self, width: int = 200, height: int = 92,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self.setMinimumSize(width, height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self.setToolTip(_("望远镜指向示意 · 高度角来自帧头/板解算"))
        self._az = 0.0
        self._mount_name = "AM3"
        self._tube_name = "FF80"

    def set_pointing(self, alt: float | None, az: float | None) -> None:
        if alt is not None:
            self.apply_value(max(-5.0, min(90.0, float(alt))))
        if az is not None:
            self._az = float(az) % 360.0

    def set_names(self, mount: str | None, tube: str | None) -> None:
        self._mount_name = str(mount or "AM3")
        self._tube_name = str(tube or "FF80")
        self.update()

    # -- 局部几何:鞍座面上的镜筒装配(原点 = 鞍座面中点,指向 = +x)--
    # 返回物镜尖端在局部系的坐标,供指向射线对齐筒口。
    def _draw_tube_assembly(self, p, length: float):
        """FF80 + 相机一体装配(局部系:原点 = 鞍座面中点,指向 = +x)。

        几何按 FF80 工程图与用户验收修正:
        * **物镜端最大** —— 前段遮光罩/物镜室的口径是全筒最大,向后收细;
        * **筒与相机一体** —— 调焦座后直接接相机方块,中间无断开;
        * **双抱箍** —— 两道箍环把筒压在鸠尾板上,箍脚连到鞍座;
        * 方角为主(直角矩形 + 1~2px 小圆角),不圆润。
        """
        block_pen = QPen(theme.Q.BORDER_HI, 1.2)
        detail_pen = QPen(theme.Q.TEXT_FAINT, 1.0)
        # 物镜室(前端,**口径最大**):方角块,前端玻璃缘一条竖线
        p.setPen(block_pen)
        p.setBrush(theme.Q.SURFACE)
        p.drawRect(QRectF(length * 0.52, -26.0, length * 0.24, 26.0))
        p.setPen(detail_pen)
        p.drawLine(QPointF(length * 0.74, -24.5),
                   QPointF(length * 0.74, -1.5))
        # 遮光罩唇:再略宽一档的短段
        p.setPen(block_pen)
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRect(QRectF(length * 0.76, -27.0, length * 0.09, 28.0))
        # 主筒(中段,比物镜室细一档)
        p.setBrush(theme.Q.SURFACE)
        p.drawRect(QRectF(length * 0.24, -22.0, length * 0.28, 22.0))
        # 双抱箍:两道方角箍环,箍脚落在鸠尾板上
        for rx in (length * 0.10, length * 0.27):
            p.setPen(block_pen)
            p.setBrush(theme.Q.SURFACE_HI)
            p.drawRect(QRectF(rx, -24.0, length * 0.07, 30.0))
            p.setPen(detail_pen)
            p.drawLine(QPointF(rx + length * 0.035, -24.0),
                       QPointF(rx + length * 0.035, 6.0))
        # 调焦座(收细)+ **一体相机**:中间无断开
        p.setPen(block_pen)
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRect(QRectF(4.0, -18.0, 12.0, 16.0))
        p.drawRect(QRectF(-3.0, -15.0, 7.0, 10.0))
        p.setBrush(theme.Q.SURFACE)
        p.drawRect(QRectF(-16.0, -16.0, 13.0, 12.0))     # 相机机身
        p.setPen(detail_pen)
        p.drawRect(QRectF(-14.5, -14.0, 5.0, 8.0))       # 传感器窗
        p.setPen(block_pen)
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRect(QRectF(-20.0, -14.0, 4.0, 8.0))       # 后接口
        # 下挂调焦钮(调焦座下方)
        p.setPen(detail_pen)
        p.drawEllipse(QPointF(10.0, 6.0), 3.4, 3.4)
        p.setBrush(theme.Q.SURFACE)
        p.drawEllipse(QPointF(10.0, 6.0), 1.5, 1.5)
        # 全长鸠尾板(方角)
        p.setPen(block_pen)
        p.setBrush(theme.Q.SURFACE)
        p.drawRect(QRectF(-16.0, -5.0, length * 0.80 + 14.0, 5.0))
        # 物镜前端(遮光罩口)的局部坐标
        return (length * 0.85, -13.0)

    # -- AM3 头部:方形块 + 前鞍(两颗锁紧旋钮),绕臂顶俯仰 ----------
    def _draw_head(self, p) -> None:
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(-12.0, -2.0, 24.0, 17.0), 2.5, 2.5)
        # 面板四角螺丝(机械图:4×M6)
        p.setPen(QPen(theme.Q.TEXT_FAINT, 1.0))
        for sx in (-7.0, 7.0):
            for sy in (3.0, 12.0):
                p.drawEllipse(QPointF(sx, sy), 0.9, 0.9)
        # 前鞍横板 + 两颗侧向锁紧旋钮
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE)
        p.drawRect(QRectF(-16.0, -8.0, 32.0, 6.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawEllipse(QPointF(-15.0, -5.0), 2.4, 2.4)
        p.drawEllipse(QPointF(15.0, -5.0), 2.4, 2.4)

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        # **逻辑坐标系 200×118 等比缩放**:组件给多大,装配图就整体缩到
        # 多大 —— 高度角再大,物镜/相机/罗盘也不会被裁出框外
        # (用户验收:望远镜指向要能完整展现)。
        k = min(w / 200.0, h / 118.0)
        p.save()
        p.scale(k, k)
        w, h = 200.0, 118.0
        ink = theme.Q.BORDER_HI
        ground_y = h - 15.0
        base_x = 48.0
        tube_len = 76.0

        # -- 经纬调节座(**下座,固定不动**):底板 → 方位轴鼓 → 倾斜块,
        #    三层之间两条装配缝线,和上面的本体明确分开(用户验收)------
        p.setPen(QPen(ink, 1.0))
        p.drawLine(QPointF(2.0, ground_y), QPointF(w - 2.0, ground_y))
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE_HI)
        # 底板:Ø122 比头部宽 —— 重心落在基面内,画出来才"稳"
        p.drawRoundedRect(QRectF(base_x - 22.0, ground_y - 4.0, 44.0, 4.0),
                          2.0, 2.0)
        # 方位轴鼓(az 轴)+ 侧面锁紧钮
        p.setBrush(theme.Q.SURFACE)
        p.drawRoundedRect(QRectF(base_x - 13.0, ground_y - 10.0, 26.0, 6.0),
                          2.0, 2.0)
        p.setPen(QPen(theme.Q.TEXT_FAINT, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawEllipse(QPointF(base_x + 15.0, ground_y - 7.0), 2.4, 2.4)
        # 装配缝:下座与本体分界
        p.setPen(QPen(theme.Q.BORDER, 1.0))
        p.drawLine(QPointF(base_x - 13.0, ground_y - 10.0),
                   QPointF(base_x + 13.0, ground_y - 10.0))
        # 倾斜调节块:方角梯形,前低后高(机械图固定倾角),顶面即俯仰轴
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE)
        p.drawPolygon(QPolygonF([
            QPointF(base_x - 13.0, ground_y - 10.0),
            QPointF(base_x + 13.0, ground_y - 10.0),
            QPointF(base_x + 6.0, ground_y - 24.0),
            QPointF(base_x - 9.0, ground_y - 24.0)]))

        # -- 本体(**上座,随高度角旋转**):方形头 + 鞍座 + 镜筒装配 ----
        arm_top_x = base_x - 1.5
        arm_top_y = ground_y - 24.0

        # -- 方形头部 + 鞍座 + 镜筒装配:绕臂顶俯仰轴整体旋转 ----------
        p.save()
        p.translate(arm_top_x, arm_top_y)
        p.rotate(-self._shown)
        self._draw_head(p)
        # 镜筒装配压在鞍座上:筒心在鞍座面上方
        p.translate(0.0, -10.0)
        tip_lx, tip_ly = self._draw_tube_assembly(p, tube_len)
        # 抱箍:**箍住筒身**的一环,下连鞍座 —— 筒和机身的机械连接点
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRect(QRectF(12.0, -24.0, 6.0, 26.0))
        p.setPen(QPen(theme.Q.TEXT_FAINT, 1.0))
        p.drawLine(QPointF(13.0, -24.0), QPointF(13.0, 2.0))
        p.restore()

        # -- 指向射线:物镜端的旋转后坐标(与镜筒同一变换)--------------
        ang = math.radians(self._shown)
        ca, sa = math.cos(ang), math.sin(ang)
        front_x = arm_top_x + tip_lx * ca + tip_ly * sa
        front_y = arm_top_y - tip_lx * sa + tip_ly * ca
        ray_x = front_x + ca * 18.0
        ray_y = front_y - sa * 18.0
        p.setPen(_dash(theme.Q.ACCENT))
        p.drawLine(QPointF(front_x, front_y), QPointF(ray_x, ray_y))
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.ACCENT)
        p.drawEllipse(QPointF(ray_x, ray_y), 1.8, 1.8)

        # -- 方位罗盘:右下小圆,N 刻度 + 指针 --------------------------
        cr = 13.0
        ccx, ccy = w - cr - 8.0, ground_y - cr - 4.0
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(ccx, ccy), cr, cr)
        p.setPen(QPen(theme.Q.TEXT_FAINT, 1.0))
        p.drawLine(QPointF(ccx - cr, ccy), QPointF(ccx + cr, ccy))
        p.drawLine(QPointF(ccx, ccy - cr), QPointF(ccx, ccy + cr))
        p.setPen(QPen(theme.Q.TEXT_DIM, 1.2))
        p.drawLine(QPointF(ccx, ccy - cr), QPointF(ccx, ccy - cr * 0.72))
        azn = math.radians(-self._az)
        p.setPen(QPen(theme.Q.ACCENT, 1.5))
        p.drawLine(QPointF(ccx - math.sin(azn) * cr * 0.3,
                           ccy + math.cos(azn) * cr * 0.3),
                   QPointF(ccx + math.sin(azn) * cr * 0.82,
                           ccy - math.cos(azn) * cr * 0.82))
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.ACCENT)
        p.drawEllipse(QPointF(ccx + math.sin(azn) * cr * 0.82,
                              ccy - math.cos(azn) * cr * 0.82), 1.4, 1.4)
        p.restore()

        # -- 读数行:缩放外,用真实画布宽(不随缩放变小)----------------
        self.text_at(p, 2.0, h - 3.0,
                     _("{m} · {t} · 示意 {a:+.0f}° {z:.0f}°").format(
                         m=self._mount_name, t=self._tube_name,
                         a=self._shown, z=self._az),
                     color=theme.Q.TEXT_FAINT, maxw=w - 4.0)


class CameraRotator(AnimatedCanvas):
    """CAA 相机旋转器:俯视 —— 固定环 + 跟着转的相机体。

    角度是**板解算**的相机旋转角(Autorun AutoCenter 的 Angle);
    没有解算结果时只画环,数字写 "—",不编一个角度。
    """

    ANIM_MS = 520

    def __init__(self, width: int = 150, height: int = 104,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Preferred)
        self.setToolTip(_("CAA 相机旋转角 · 来自板解算"))
        self._deg: float | None = None
        self._dir = 1

    def set_angle(self, deg: float | None) -> None:
        if deg is None:
            self._deg = None
            self.apply_value(self._shown, animate=False)
            self.update()
            return
        d = float(deg)
        if self._deg is not None:
            # 就近转:没人会把相机从 350° 反向拧 340°
            delta = (d - self._shown + 180.0) % 360.0 - 180.0
            if abs(delta) > 0.01:
                self._dir = 1 if delta > 0 else -1
            d = self._shown + delta
        self._deg = float(deg)
        self.apply_value(d)

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        cx = w / 2.0
        cy = h / 2.0 - 7.0
        r = min(w * 0.42, h / 2.0 - 15.0)
        if r < 16.0:
            return
        # **没接旋转器也画完整机构,整体降到浅灰当参考样式**(用户验收):
        # 虚线空环看不出"这位置本来该是什么";浅灰实体 + 角标说明才是既
        # 不撒谎又有参考价值的画法。文字恢复全对比度。
        ref = self._deg is None
        if ref:
            p.setOpacity(0.45)
        # 固定环(CAA 本体)+ 外圈角度刻度
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE)
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setPen(QPen(theme.alpha(theme.Q.BORDER_HI, 0.9), 1.0))
        for k in range(12):
            a = 2.0 * math.pi * k / 12.0
            p.drawLine(QPointF(cx + math.cos(a) * r * 0.88, cy + math.sin(a) * r * 0.88),
                       QPointF(cx + math.cos(a) * r * 0.99, cy + math.sin(a) * r * 0.99))
        # 四个固定螺钉
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        for k in range(4):
            a = math.pi / 4.0 + math.pi / 2.0 * k
            p.drawEllipse(QPointF(cx + math.cos(a) * r * 0.72,
                                  cy + math.sin(a) * r * 0.72), 1.6, 1.6)
        # 转动部分:相机体(矩形 + 镜头圈)
        p.save()
        p.translate(cx, cy)
        p.rotate(-self._shown)
        bw, bh = r * 1.06, r * 0.82
        p.setPen(QPen(theme.Q.ACCENT_DIM, 1.2))
        p.setBrush(theme.Q.BG_ALT)
        p.drawRoundedRect(QRectF(-bw / 2, -bh / 2, bw, bh), 2.5, 2.5)
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.drawEllipse(QPointF(0, 0), r * 0.30, r * 0.30)
        # 机身顶部的把手,一眼看出转到哪
        p.setPen(QPen(theme.Q.TEXT_FAINT, 1.6))
        p.drawLine(QPointF(0, -bh / 2 - 3.0), QPointF(0, -bh / 2 + 1.0))
        p.restore()
        # 中心毂
        p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawEllipse(QPointF(cx, cy), r * 0.12, r * 0.12)
        # 方向小弧:标出上一次是往哪边转的(顺时针/逆时针)。画在环内,
        # 贴在机身外面一点 —— 放到环外会读成一个不相干的浮标
        p.setPen(QPen(theme.Q.ACCENT, 1.4))
        p.setBrush(Qt.NoBrush)
        ar = r * 0.76
        p.drawArc(QRectF(cx - ar, cy - ar, ar * 2.0, ar * 2.0),
                  int(90.0 * 16), int(-self._dir * 40.0 * 16))
        ea = math.radians(90.0 - self._dir * 40.0)
        ex = cx + math.cos(ea) * ar
        ey = cy - math.sin(ea) * ar
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.ACCENT)
        p.drawPolygon(QPolygonF([QPointF(ex - 3.0, ey - 2.0),
                                 QPointF(ex + 3.0, ey - 2.0),
                                 QPointF(ex, ey + 3.0)]))
        val = "—" if self._deg is None else _("{:.1f}°").format(self._deg)
        if ref:
            p.setOpacity(1.0)       # 角标恢复全对比度
            self.text_at(p, 2.0, h - 12.0, _("未接 CAA · 灰色为参考样式"),
                         color=theme.Q.TEXT_FAINT, maxw=w - 4.0)
        else:
            self.text_at(p, 2.0, h - 12.0, _("CAA · {v}").format(v=val),
                         color=theme.Q.TEXT_FAINT, maxw=w - 4.0)


class Focuser(AnimatedCanvas):
    """EAF 电调焦:侧面外形 —— 步进电机 + 调焦座 + 伸出量随位置变化。

    位置来自帧头 ``FOCUSPOS`` 或 Autorun 的 AutoFocus 记录。行程没有标定值,
    所以伸出量按**本次会话见过的位置区间**归一化,并把这个区间写在下面 ——
    不假装知道 EAF 的行程是多少。
    """

    ANIM_MS = 620

    def __init__(self, width: int = 150, height: int = 104,
                 parent: QWidget | None = None):
        super().__init__(width, height, parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Preferred)
        self.setToolTip(_("EAF 电调焦 · 位置来自帧头/AutoFocus"))
        self._pos: float | None = None
        self._lo: float | None = None
        self._hi: float | None = None

    def set_position(self, pos: float | None) -> None:
        if pos is None:
            self._pos = None
            self.update()
            return
        pos = float(pos)
        self._pos = pos
        self._lo = pos if self._lo is None else min(self._lo, pos)
        self._hi = pos if self._hi is None else max(self._hi, pos)
        self.apply_value(self._k())

    def _k(self) -> float:
        """伸出量 0..1(按会话内见过的区间归一化,区间太窄就居中)。"""
        if self._pos is None or self._lo is None or self._hi is None:
            return 0.5
        span = self._hi - self._lo
        if span < 20.0:
            return 0.5
        return (self._pos - self._lo) / span

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        cy = h / 2.0 - 6.0
        x0 = 8.0
        body_w = max(26.0, w * 0.24)
        # **没接电调焦也画完整机构,整体降到浅灰当参考样式**(与 CAA
        # 同一画法);角标文字恢复全对比度。
        ref = self._pos is None
        if ref:
            p.setOpacity(0.45)
        # 电机(步进电机:方块 + 前端轴)
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE_HI)
        motor = QRectF(x0, cy - 14.0, body_w, 28.0)
        p.drawRoundedRect(motor, 2.5, 2.5)
        p.setPen(QPen(theme.alpha(theme.Q.BORDER_HI, 0.8), 1.0))
        for k in range(3):
            yy = motor.top() + 5.0 + k * 7.0
            p.drawLine(QPointF(motor.left() + 3.0, yy),
                       QPointF(motor.right() - 3.0, yy))
        # 电机轴:转动时转起来
        shaft_x = motor.right() + 6.0
        ang = self._shown * 12.0
        p.setPen(QPen(theme.Q.TEXT_FAINT, 1.4))
        p.drawEllipse(QPointF(shaft_x, cy), 3.0, 3.0)
        p.drawLine(QPointF(shaft_x, cy),
                   QPointF(shaft_x + math.cos(ang) * 3.0,
                           cy + math.sin(ang) * 3.0))
        # 调焦座筒身
        tube_x = shaft_x + 8.0
        tube_w = w - tube_x - 26.0
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE)
        p.drawRect(QRectF(tube_x, cy - 10.0, max(10.0, tube_w), 20.0))
        # 刻度线
        p.setPen(QPen(theme.alpha(theme.Q.BORDER_HI, 0.7), 1.0))
        for k in range(1, 6):
            xx = tube_x + tube_w * k / 6.0
            p.drawLine(QPointF(xx, cy - 10.0), QPointF(xx, cy - 6.0))
        # 伸出部 + 相机:伸出量 = self._shown
        k = max(0.0, min(1.0, self._shown))
        ext = tube_w * (0.25 + 0.55 * k)
        draw_w = max(8.0, ext * 0.45)
        p.setPen(QPen(theme.Q.ACCENT_DIM, 1.2))
        p.setBrush(theme.Q.BG_ALT)
        p.drawRect(QRectF(tube_x + tube_w - draw_w, cy - 6.0, draw_w, 12.0))
        cam_x = tube_x + tube_w + 2.0
        p.setPen(QPen(theme.Q.BORDER_HI, 1.2))
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(cam_x, cy - 15.0, 20.0, 30.0), 2.5, 2.5)
        p.setBrush(theme.Q.SURFACE)
        p.drawEllipse(QPointF(cam_x + 10.0, cy), 5.0, 5.0)
        # 运转指示
        if self.moving:
            p.setPen(Qt.NoPen)
            p.setBrush(theme.Q.ACCENT)
            p.drawEllipse(QPointF(cam_x + 10.0, cy - 21.0), 2.0, 2.0)
        if ref:
            p.setOpacity(1.0)
            self.text_at(p, 2.0, h - 12.0,
                         _("未接 EAF · 灰色为参考样式"),
                         color=theme.Q.TEXT_FAINT, maxw=w - 4.0)
            return
        if self._hi is not None and self._lo is not None \
                and self._hi - self._lo >= 20.0:
            txt = _("EAF {pos:.0f} · 行程 {lo:.0f}–{hi:.0f}").format(
                pos=self._pos, lo=self._lo, hi=self._hi)
        else:
            txt = _("EAF {pos:.0f} · 行程未标定").format(pos=self._pos)
        self.text_at(p, 2.0, h - 12.0, txt,
                     color=theme.Q.TEXT_FAINT, maxw=w - 4.0)


class FocusCurve(Canvas):
    """对焦曲线(**示意**):V 形 HFR-位置曲线 + 当前位置与最佳点。

    ASIAIR 的日志只落最后一个对焦位置,不给整条曲线 —— 所以这里按当前位置
    画一条对称的示意 V 曲线,并在图上明写"示意",不冒充实测采样。
    """

    def __init__(self, height: int = 64, parent: QWidget | None = None):
        super().__init__(height=height, parent=parent)
        self.setMinimumWidth(180)
        self._pos: float | None = None
        self._best: float | None = None
        self._hfr: float = 0.0

    def set_focus(self, pos: float | None, best: float | None = None,
                  hfr: float = 0.0) -> None:
        self._pos = pos
        self._best = best
        self._hfr = float(hfr or 0.0)
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        if self._pos is None and self._best is None:
            self.text_at(p, 6.0, h / 2.0 - 6.0, _("无对焦记录"),
                         color=theme.Q.TEXT_FAINT)
            return
        pos = float(self._pos if self._pos is not None else self._best)
        best = float(self._best if self._best is not None else pos)
        pad = 8.0
        base = h - 14.0
        top = 8.0
        x0, x1 = pad, w - pad

        def hfr_at(x: float) -> float:
            span = max(400.0, abs(pos - best) * 4.0)
            k = 1.0 / (span * span)
            return 0.18 + 2.6 * k * (x - best) ** 2

        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.drawLine(QPointF(x0, base), QPointF(x1, base))
        span = max(400.0, abs(pos - best) * 4.0)
        path = QPainterPath()
        n = 40
        for i in range(n + 1):
            x = best - span + 2.0 * span * i / n
            px = x0 + (x - (best - span)) / (2.0 * span) * (x1 - x0)
            v = min(1.0, hfr_at(x))
            py = base - v * (base - top)
            if i == 0:
                path.moveTo(px, py)
            else:
                path.lineTo(px, py)
        p.setPen(QPen(theme.Q.TEXT_DIM, 1.4))
        p.drawPath(path)
        bx = x0 + 0.5 * (x1 - x0)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.ACCENT)
        p.drawEllipse(QPointF(bx, base - hfr_at(best) * (base - top)), 3.0, 3.0)
        px = x0 + (pos - (best - span)) / (2.0 * span) * (x1 - x0)
        p.setPen(QPen(theme.Q.TEXT, 1.2, Qt.DashLine))
        p.drawLine(QPointF(px, top), QPointF(px, base))
        self.text_at(p, 2.0, 0.0,
                     _("对焦曲线(示意) · 位置 {pos:.0f} · 最佳 {best:.0f}").format(
                         pos=pos, best=best),
                     color=theme.Q.TEXT_FAINT, maxw=w - 4.0)


class SessionBar(Canvas):
    """会话进度条:已拍/计划 + 预计结束 + 中天翻转刻度。

    比一行"已拍 38/120 · 预计 03:41"更像仪表:进度走到哪、剩下多长、
    翻转点在不在今晚这段,都从同一条刻度上读出来。
    """

    def __init__(self, height: int = 34, parent: QWidget | None = None):
        super().__init__(height=height, parent=parent)
        self._span: tuple | None = None
        self._flip: float | None = None
        self._pct = 0.0
        self._label = ""

    def set_span(self, start: float | None, now: float, end: float | None,
                 *, flip: float | None = None, pct: float = 0.0,
                 label: str = "") -> None:
        self._label = label
        self._pct = max(0.0, min(1.0, float(pct or 0.0)))
        self._flip = float(flip) if flip else None
        self._span = ((float(start), float(now), float(end))
                      if start and end and end > start else None)
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        pad = 2.0
        x0, x1 = pad, w - pad
        ty, th = 5.0, 8.0
        p.setPen(Qt.NoPen)
        p.setBrush(theme.Q.SURFACE_HI)
        p.drawRoundedRect(QRectF(x0, ty, x1 - x0, th), 4.0, 4.0)
        if self._span is None:
            p.setBrush(theme.Q.ACCENT)
            if self._pct > 0:
                p.drawRoundedRect(
                    QRectF(x0, ty, max(4.0, (x1 - x0) * self._pct), th),
                    4.0, 4.0)
            self.text_at(p, x0, ty + th + 3.0,
                         self._label or _("未设定计划"),
                         color=theme.Q.TEXT_FAINT, maxw=w - 4.0)
            return
        start, now, end = self._span
        span = end - start

        def x_of(t: float) -> float:
            return x0 + max(0.0, min(1.0, (t - start) / span)) * (x1 - x0)

        p.setBrush(theme.Q.ACCENT)
        done_w = max(0.0, x_of(now) - x0)
        if done_w > 0.5:
            p.drawRoundedRect(QRectF(x0, ty, done_w, th), 4.0, 4.0)
        if self._flip is not None and start <= self._flip <= end:
            fx = x_of(self._flip)
            p.setPen(QPen(theme.Q.WARN, 1.2))
            p.drawLine(QPointF(fx, ty - 2.0), QPointF(fx, ty + th + 2.0))
        nx = x_of(now)
        p.setPen(QPen(theme.Q.TEXT, 1.6))
        p.drawLine(QPointF(nx, ty - 2.0), QPointF(nx, ty + th + 2.0))
        y = ty + th + 2.0
        self.text_at(p, x0, y, datetime.fromtimestamp(start).strftime("%H:%M"),
                     color=theme.Q.TEXT_FAINT)
        self.text_at(p, x1, y, datetime.fromtimestamp(end).strftime("%H:%M"),
                     color=theme.Q.TEXT_FAINT, align_right=True)
        self.text_at(p, w / 2.0 - 14.0, y,
                     _("{:.0f}%").format(self._pct * 100.0),
                     color=theme.Q.ACCENT)


class TiltMap(Canvas):
    """四角星点质量图:倾斜/像差分析的**结果图**,不是星点散点。

    画的是传感器平面:四个象限各给 FWHM 中位(大字)与偏心(小字),
    最差角用 WARN 色、最好角用 OK 色;中心一条箭头指向最差角。
    底部一行给中位 FWHM / 偏心 / 长轴方向。

    数据来自 ``astro_smb_app.starinspect.inspect_stars`` 的 ``as_dict()``。
    """

    def __init__(self, width: int = 360, height: int = 360,
                 parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        self.setFixedSize(width, height)
        self._d: dict = {}

    def set_data(self, data: dict | None) -> None:
        self._d = dict(data or {})
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h)
        d = self._d
        corners = d.get("corners") or {}
        if not corners:
            self.text_at(p, 12.0, 12.0, _("还没有星点分析结果"),
                         color=theme.Q.TEXT_FAINT)
            return
        pad = 12.0
        foot = 34.0
        side = min(w - 2 * pad, h - 2 * pad - foot)
        x0 = (w - side) / 2.0
        y0 = pad
        cell = side / 2.0
        best = d.get("best") or ""
        worst = d.get("worst") or ""
        for name, cx, cy in (("TL", x0, y0), ("TR", x0 + cell, y0),
                             ("BL", x0, y0 + cell),
                             ("BR", x0 + cell, y0 + cell)):
            box = QRectF(cx, cy, cell, cell)
            fwhm, ecc, _n = corners.get(name, (float("nan"),) * 3)
            color = (theme.Q.OK if name == best else
                     theme.Q.WARN if name == worst else theme.Q.TEXT)
            p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRect(box)
            self.text_at(p, cx + 8.0, cy + 6.0, name,
                         color=theme.Q.TEXT_FAINT)
            txt = f"{fwhm:.2f}" if fwhm == fwhm else "—"
            self.text_at(p, cx + cell / 2.0 - 20.0, cy + cell * 0.42,
                         txt, color=color, size=theme.Font.METRIC, bold=True)
            if ecc == ecc:
                self.text_at(p, cx + 8.0, cy + cell - 20.0,
                             _("偏心 {:.2f}").format(ecc),
                             color=theme.Q.TEXT_FAINT)
        # 倾斜箭头:从中心指向最差角
        if worst in corners and (d.get("tilt_px") or 0) > 0:
            idx = {"TL": (-1, -1), "TR": (1, -1),
                   "BL": (-1, 1), "BR": (1, 1)}.get(worst, (0, 0))
            ccx, ccy = x0 + side / 2.0, y0 + side / 2.0
            L = side * 0.32
            ex, ey = ccx + idx[0] * L, ccy + idx[1] * L
            p.setPen(QPen(theme.Q.ACCENT, 1.6))
            p.drawLine(QPointF(ccx, ccy), QPointF(ex, ey))
            ang = math.atan2(ey - ccy, ex - ccx)
            for s in (-0.42, 0.42):
                p.drawLine(QPointF(ex, ey),
                           QPointF(ex - 9.0 * math.cos(ang + s),
                                   ey - 9.0 * math.sin(ang + s)))
        tilt = d.get("tilt_px")
        bits = []
        if tilt is not None and tilt == tilt:
            bits.append(_("四角差 {:.2f} px").format(tilt))
        if d.get("fwhm") is not None and d.get("fwhm") == d.get("fwhm"):
            bits.append(_("中位 FWHM {:.2f} px").format(d["fwhm"]))
        if d.get("ecc") is not None and d.get("ecc") == d.get("ecc"):
            bits.append(_("偏心 {:.2f}").format(d["ecc"]))
        if d.get("theta_r", 0) >= 0.6:
            bits.append(_("长轴 {:.0f}°").format(d.get("theta", 0)))
        self.text_at(p, x0, y0 + side + 10.0, " · ".join(bits),
                     color=theme.Q.TEXT_DIM, maxw=side)


class NightCard(Canvas):
    """一夜观测总结的分享卡:**16:9,按 2560×1440 设计**。

    版式是一张"观测底片"而不是仪表盘:左边是目标与四个读数,右边整块留给
    当晚最好的一帧。只有一个强调色(一道细线 + 一条竖向分隔),其余全部
    由字重与留白建立层次 —— 卡上不放小图标、不放状态胶囊,导出的图越少
    元素越像作品。

    所有尺寸按 ``w / 2560`` 缩放,所以同一套版式在 880×495 的页内预览与
    2560×1440 的导出图上是**同一个设计**,不是把预览放大。
    """

    def __init__(self, width: int = 880, height: int = 495,
                 parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        self.setFixedSize(width, height)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._data: dict = {}
        self._dots = [(random.Random(11 + i).random(),
                       random.Random(101 + i).random(),
                       random.Random(211 + i).random())
                      for i in range(70)]

    def set_data(self, data: dict) -> None:
        self._data = dict(data or {})
        self.update()

    def data(self) -> dict:
        return dict(self._data)

    def _caps(self, p: QPainter, x: float, y: float, text: str, *,
              size: float, color: QColor, bold: bool = False,
              spacing: float = 112.0, align_right: bool = False) -> None:
        f = QFont(p.font())
        f.setPixelSize(max(8, int(round(size))))
        f.setBold(bold)
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, spacing)
        p.setFont(f)
        p.setPen(color)
        fm = QFontMetrics(f)
        lx = x - fm.horizontalAdvance(text) if align_right else x
        p.drawText(QPointF(lx, y + fm.ascent()), text)

    def _micro(self, p: QPainter, x: float, y: float, w: float, h: float,
               k: float, data: dict | None, title: str, value: str, *,
               two: bool) -> None:
        """分享卡上的小曲线:导星双线(RA/DEC)或单线(HFD)。"""
        self.text_at(p, x, y, title, color=theme.Q.TEXT_FAINT,
                     size=int(24 * k), maxw=w * 0.66)
        if value:
            self.text_at(p, x + w, y, value, color=theme.Q.TEXT_DIM,
                         size=int(24 * k), align_right=True)
        top = y + 42.0 * k
        base = top + h - 34.0 * k
        p.setPen(QPen(theme.Q.BORDER, 1.0))
        p.drawLine(QPointF(x, base), QPointF(x + w, base))
        if not data:
            self.text_at(p, x + w / 2.0 - 6.0 * k, top + 24.0 * k, "—",
                         color=theme.Q.TEXT_FAINT)
            return
        span_h = base - top
        if two:
            ra = list(data.get("ra") or [])
            dec = list(data.get("dec") or [])
            vals = [abs(float(v)) for v in ra + dec] or [1.0]
            peak = max(vals) or 1.0
            mid = base - span_h / 2.0
            p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
            p.drawLine(QPointF(x, mid), QPointF(x + w, mid))
            for ser, color in ((dec, theme.Q.GUIDE_DEC),
                               (ra, theme.Q.GUIDE_RA)):
                if not ser:
                    continue
                path = QPainterPath()
                n = max(1, len(ser) - 1)
                for i, v in enumerate(ser):
                    px = x + i / n * w
                    py = mid - float(v) / peak * (span_h / 2.0 - 3.0 * k)
                    if i == 0:
                        path.moveTo(px, py)
                    else:
                        path.lineTo(px, py)
                p.setPen(QPen(color, 1.5 * k, Qt.SolidLine, Qt.RoundCap))
                p.drawPath(path)
        else:
            v = [float(a) for a in (data.get("v") or [])]
            if not v:
                return
            lo, hi = min(v), max(v)
            span = max(1e-6, hi - lo)
            path = QPainterPath()
            n = max(1, len(v) - 1)
            for i, a in enumerate(v):
                px = x + i / n * w
                py = base - (a - lo) / span * (span_h - 4.0 * k) - 2.0 * k
                if i == 0:
                    path.moveTo(px, py)
                else:
                    path.lineTo(px, py)
            p.setPen(QPen(theme.Q.CHART_C, 1.5 * k, Qt.SolidLine,
                          Qt.RoundCap))
            p.drawPath(path)

    def paint(self, p: QPainter, w: float, h: float) -> None:
        from PySide6.QtGui import QLinearGradient

        d = self._data
        k = w / 2560.0
        pad = 96.0 * k
        # -- 底:近黑渐变 + 顶部稀疏星点 -----------------------------
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0.0, theme.Q.BG_ALT)
        g.setColorAt(0.5, theme.Q.BG)
        g.setColorAt(1.0, theme.Q.BG_ALT)
        p.fillRect(QRectF(0, 0, w, h), g)
        p.setPen(Qt.NoPen)
        for fx, fy, fs in self._dots:
            p.setBrush(theme.alpha(theme.Q.TEXT, 0.04 + fs * 0.07))
            r = (0.6 + fs * 1.4) * k
            p.drawEllipse(QPointF(fx * w, fy * h * 0.7), r, r)

        # -- 顶行:品牌 / 日期 --------------------------------------
        self._caps(p, pad, pad * 0.62, "ASTRO AIR PANEL",
                   size=26 * k, color=theme.Q.TEXT_DIM, bold=True)
        gen = str(d.get("generated") or "")
        if gen:
            self._caps(p, w - pad, pad * 0.62, gen, size=24 * k,
                       color=theme.Q.TEXT_FAINT, align_right=True)

        # -- 右:主图(16:10 圆角,视觉主角)---------------------------
        left_w = 880.0 * k
        img_x = pad + left_w + 84.0 * k
        img_w = w - img_x - pad
        img_h = min(img_w * 0.64, h - pad - 150.0 * k)
        img_y = pad + 74.0 * k
        box = QRectF(img_x, img_y, img_w, img_h)
        path = QPainterPath()
        path.addRoundedRect(box, 20.0 * k, 20.0 * k)
        p.save()
        p.setClipPath(path)
        img = d.get("image")
        if img is not None and not img.isNull():
            if theme.current_mode() == theme.MODE_RED:
                img = _red_tint(img)
            iw, ih = float(img.width()), float(img.height())
            s = max(img_w / iw, img_h / ih)
            sw, sh = img_w / s, img_h / s
            src = QRectF((iw - sw) / 2.0, (ih - sh) / 2.0, sw, sh)
            p.drawImage(box, img, src)
        else:
            p.fillRect(box, theme.Q.SURFACE)
            self.text_at(p, box.center().x() - 60 * k,
                         box.center().y() - 14 * k, _("暂无影像"),
                         color=theme.Q.TEXT_FAINT, size=int(30 * k))
        p.restore()

        # -- 左:目标 / 时间 ----------------------------------------
        y = pad + 120.0 * k
        title = str(d.get("target") or _("未选择目标"))
        self.text_at(p, pad, y, title, color=theme.Q.TEXT,
                     size=int(116 * k), bold=True, maxw=left_w)
        sub = str(d.get("sub") or "")
        if sub:
            self.text_at(p, pad, y + 150.0 * k, sub, color=theme.Q.TEXT_DIM,
                         size=int(36 * k), maxw=left_w)
        p.setPen(QPen(theme.Q.ACCENT, 4.0 * k))
        p.drawLine(QPointF(pad, y + 230.0 * k),
                   QPointF(pad + 150.0 * k, y + 230.0 * k))

        # -- 四个读数:2×2,只靠字重与留白分层 ------------------------
        kpis = list(d.get("kpis") or [])[:6]
        ky = y + 280.0 * k
        cell_w = left_w / 3.0
        row_h = 170.0 * k
        for i, (label, value) in enumerate(kpis):
            col, row = i % 3, i // 3
            x = pad + col * cell_w
            yy = ky + row * row_h
            self.text_at(p, x, yy, str(value), color=theme.Q.TEXT,
                         size=int(46 * k), bold=True, maxw=cell_w - 24 * k)
            self.text_at(p, x, yy + 78.0 * k, str(label),
                         color=theme.Q.TEXT_FAINT, size=int(25 * k),
                         maxw=cell_w - 30 * k)

        # -- 两条小曲线:导星误差 / 导星 HFD(让卡不只是一堆数字)------
        series = d.get("series") or {}
        sy0 = ky + 2.0 * row_h + 14.0 * k
        ch_h = 138.0 * k
        gw = (left_w - 40.0 * k) / 2.0
        self._micro(p, pad, sy0, gw, ch_h, k, series.get("guide"),
                    _("导星 · 最近 {n} 帧").format(
                        n=(series.get("guide") or {}).get("n", 0)),
                    _("RMS {:.2f}″").format(series["guide"]["rms"])
                    if (series.get("guide") or {}).get("rms") is not None
                    else "", two=True)
        self._micro(p, pad + gw + 40.0 * k, sy0, gw, ch_h, k,
                    series.get("hfd"), _("星点 HFD · 导星相机"),
                    _("{:.2f} px").format(series["hfd"]["last"])
                    if series.get("hfd") else "", two=False)

        # -- 坐标 / 视场 --------------------------------------------
        ly = sy0 + ch_h + 18.0 * k
        if d.get("coords"):
            self.text_at(p, pad, ly, str(d["coords"]), color=theme.Q.TEXT_DIM,
                         size=int(27 * k), maxw=left_w)
        if d.get("fov"):
            self.text_at(p, pad, ly + 38.0 * k, str(d["fov"]),
                         color=theme.Q.TEXT_FAINT, size=int(24 * k),
                         maxw=left_w)
        if d.get("shoot"):
            self.text_at(p, pad, ly + 72.0 * k, str(d["shoot"]),
                         color=theme.Q.TEXT_FAINT, size=int(24 * k),
                         maxw=left_w)

        # -- 底部:一行小字 ------------------------------------------
        p.setPen(QPen(theme.Q.BORDER, 1.0))
        p.drawLine(QPointF(pad, h - pad * 1.55),
                   QPointF(w - pad, h - pad * 1.55))
        meta = str(d.get("meta") or "")
        if meta:
            self.text_at(p, pad, h - pad * 1.18, meta,
                         color=theme.Q.TEXT_FAINT, size=int(26 * k),
                         maxw=w - 2 * pad)
        # 右侧一道竖向细线分隔图文,不画框
        p.setPen(QPen(theme.Q.BORDER, 1.0))
        sep_x = pad + left_w + 42.0 * k
        p.drawLine(QPointF(sep_x, pad + 74.0 * k),
                   QPointF(sep_x, h - pad * 1.55))


class StarProfile(Canvas):
    """**人工导星点**:按 SNR / StarMass / HFD 重建的二维高斯 + 径向剖面。

    导星相机的像素拿不到(PHD2 日志只有统计量),所以这不是实测 star
    profile —— 图上小字明写"人工星点",避免被当成真实像素。
    宽度由 HFD 定(σ = HFD/2.355),径向剖面是同一个高斯的解析曲线,
    虚线为半高位置。
    """

    def __init__(self, height: int = 150, parent: QWidget | None = None):
        super().__init__(0, parent)
        self.setMinimumHeight(height)
        self.setMinimumWidth(130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._snr = 0.0
        self._mass = 0.0
        self._hfd = 0.0
        self._lost = 0
        self._frames = 0

    def set_data(self, *, snr: float, mass: float, hfd: float,
                 lost: int = 0, frames: int = 0) -> None:
        self._snr = float(snr or 0.0)
        self._mass = float(mass or 0.0)
        self._hfd = float(hfd or 0.0)
        self._lost = int(lost or 0)
        self._frames = int(frames or 0)
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        from PySide6.QtGui import QRadialGradient

        self.fill_bg(p, w, h)
        pad = 6.0
        blob = min(w * 0.42, h - 46.0)
        if blob < 24.0:
            return
        cx, cy = pad + blob / 2.0, pad + blob / 2.0
        box = QRectF(pad, pad, blob, blob)
        p.setPen(QPen(theme.Q.CHART_GRID, 1.0))
        for i in (1, 2, 3):
            gx = box.left() + box.width() * i / 4.0
            gy = box.top() + box.height() * i / 4.0
            p.drawLine(QPointF(gx, box.top()), QPointF(gx, box.bottom()))
            p.drawLine(QPointF(box.left(), gy), QPointF(box.right(), gy))
        p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRect(box)
        # 取景宽 16 px → 显示像素比例
        px_per_px = blob / 16.0
        sigma = (self._hfd / 2.355) if self._hfd > 0 else 1.5
        rr = max(2.0, sigma * 3.0 * px_per_px)
        g = QRadialGradient(QPointF(cx, cy), rr)
        top = theme.Q.CHART_A
        g.setColorAt(0.0, theme.alpha(top, 0.95))
        g.setColorAt(0.35, theme.alpha(top, 0.45))
        g.setColorAt(1.0, theme.alpha(top, 0.0))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(QPointF(cx, cy), rr, rr)
        if self._hfd > 0:
            fr = max(1.5, self._hfd / 2.0 * px_per_px)
            p.setPen(_dash(theme.Q.CHART_B))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), fr, fr)
        # -- 右侧读数 ------------------------------------------------
        x = box.right() + 8.0
        y = pad + 2.0
        for text, color in (
                (_("SNR {:.0f}").format(self._snr), theme.Q.TEXT),
                (_("Mass {:.0f}").format(self._mass), theme.Q.TEXT_DIM),
                (_("HFD {:.2f} px").format(self._hfd) if self._hfd > 0
                 else "HFD —", theme.Q.TEXT_DIM),
                (_("σ {:.2f} px").format(sigma) if self._hfd > 0
                 else _("σ {:.2f} px(示意)").format(sigma),
                 theme.Q.TEXT_FAINT),
                (_("{n} 帧 · 丢 {l}").format(n=self._frames, l=self._lost),
                 theme.Q.BAD if self._lost else theme.Q.TEXT_FAINT)):
            self.text_at(p, x, y, text, color=color, maxw=w - x - 2.0)
            y += 14.0
        # -- 径向剖面(PHD2 的 star profile 口径:半宽 = HFD/2)-------
        prof_top = pad + blob + 10.0
        prof_h = h - prof_top - 26.0
        if prof_h > 10.0:
            base = prof_top + prof_h
            x_of = lambda r: pad + (r / 16.0) * (w - 2.0 * pad)  # noqa: E731
            p.setPen(QPen(theme.Q.CHART_AXIS, 1.0))
            p.drawLine(QPointF(pad, base), QPointF(w - pad, base))
            path = QPainterPath()
            n = 48
            for i in range(n + 1):
                frac = i / n
                r_px = frac * 16.0
                v = math.exp(-(r_px * r_px) / (2.0 * sigma * sigma))
                yv = base - v * prof_h
                if i == 0:
                    path.moveTo(x_of(r_px), yv)
                else:
                    path.lineTo(x_of(r_px), yv)
            p.setPen(QPen(theme.Q.CHART_A, 1.3))
            p.drawPath(path)
            # 半高线 + 半高宽标记(与上面圆上的虚线圈同一读数)
            half_y = base - prof_h * 0.5
            p.setPen(_dash(theme.Q.CHART_GRID))
            p.drawLine(QPointF(pad, half_y), QPointF(w - pad, half_y))
            if self._hfd > 0:
                half = self._hfd / 2.0
                p.setPen(_dash(theme.Q.CHART_B))
                p.drawLine(QPointF(x_of(half), base),
                           QPointF(x_of(half), half_y))
                self.text_at(p, x_of(half) + 2.0, half_y - 12.0, "FWHM",
                             color=theme.Q.CHART_B)
            # x 轴刻度:0 / 8 / 16 px
            for r_px in (0.0, 8.0, 16.0):
                self.text_at(p, x_of(r_px), base + 1.0, f"{r_px:.0f}px",
                             color=theme.Q.TEXT_FAINT,
                             align_right=(r_px == 16.0))
        self.text_at(p, pad, h - 12.0,
                     _("人工星点 · 由 SNR/Mass/HFD 重建(非实测像素)"),
                     color=theme.Q.TEXT_FAINT, maxw=w - 2.0 * pad)


class BlockBars(Canvas):
    """目标块的进度柱:一行一块 —— 目标名 | 进度条 | 已拍/计划。"""

    ROW_H = 18

    def __init__(self, parent: QWidget | None = None):
        super().__init__(height=self.ROW_H, parent=parent)
        self._blocks: list[dict] = []

    def set_blocks(self, blocks: list[dict]) -> None:
        self._blocks = list(blocks or ())[:4]
        self.setFixedHeight(max(self.ROW_H, len(self._blocks) * self.ROW_H))
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        self.fill_bg(p, w, h, 0)
        if not self._blocks:
            self.text_at(p, 2.0, 3.0, _("最近会话没有目标块"),
                         color=theme.Q.TEXT_FAINT)
            return
        label_w = min(110.0, w * 0.34)
        num_w = 58.0
        bar_x = label_w + 6.0
        bar_w = max(20.0, w - bar_x - num_w - 4.0)
        for i, b in enumerate(self._blocks):
            y = i * self.ROW_H
            state = b.get("state") or "accent"
            color = {"ok": theme.Q.OK, "warn": theme.Q.WARN,
                     "bad": theme.Q.BAD}.get(state, theme.Q.ACCENT)
            done = int(b.get("done") or 0)
            planned = b.get("planned")
            frac = min(1.0, done / planned) if planned else 0.0
            self.text_at(p, 2.0, y + 3.0, str(b.get("target") or "—"),
                         color=theme.Q.TEXT, maxw=label_w - 4.0)
            p.setPen(Qt.NoPen)
            p.setBrush(theme.Q.SURFACE_HI)
            p.drawRoundedRect(QRectF(bar_x, y + 5.0, bar_w, 8.0), 2.0, 2.0)
            if frac > 0:
                p.setBrush(color)
                p.drawRoundedRect(QRectF(bar_x, y + 5.0,
                                         max(3.0, bar_w * frac), 8.0),
                                  2.0, 2.0)
            txt = (f"{done}/{planned}" if planned else str(done))
            self.text_at(p, w - 2.0, y + 3.0, txt, color=color,
                         align_right=True)


class SignalBars(Canvas):
    """Wi-Fi 信号四格柱。``set_level`` 收 0–100 的百分比(拿不到传 None)。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(0, 0, parent)
        self.setFixedSize(26, 18)
        self._pct: int | None = None

    def set_level(self, pct: int | None) -> None:
        self._pct = None if pct is None else max(0, min(100, int(pct)))
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        lit = 0 if self._pct is None else -(-self._pct // 25)
        color = (theme.Q.BAD if self._pct is not None and self._pct < 40
                 else theme.Q.WARN if self._pct is not None and self._pct < 65
                 else theme.Q.OK)
        for i in range(4):
            bh = 4.0 + i * 3.5
            x = 1.0 + i * 6.0
            p.setPen(Qt.NoPen)
            p.setBrush(color if i < lit
                       else theme.alpha(theme.Q.TEXT_FAINT, 0.35))
            p.drawRect(QRectF(x, h - 1.0 - bh, 4.5, bh))


def _dash(color: QColor) -> QPen:
    return QPen(color, 1.0, Qt.DashLine)


class BlockMap(Canvas):
    """aria2NG 式分块方块图。绿=完成 / 琥珀=传输中 / 灰=待传。

    几何(格距/边长/列数)沿用 ``views.transfers`` 的常量 —— 那套参数是按
    "宽而矮、一眼看出空洞在哪"调出来的,换框架没有理由重调。
    """

    def __init__(self, parent: QWidget | None = None):
        from astro_smb_app.views.transfers import BLOCK_COLS, CELL

        super().__init__(0, 0, parent)
        self._states: list[int] = []
        self._cols = BLOCK_COLS
        self._cell = CELL
        self.setFixedHeight(self._cell)

    def set_states(self, states: Sequence[int]) -> None:
        from astro_smb_app.views.transfers import CELL

        self._states = list(states or ())
        cols = min(self._cols, len(self._states)) or 1
        rows = -(-len(self._states) // cols)
        self.setFixedHeight(max(CELL, rows * CELL))
        self.update()

    def paint(self, p: QPainter, w: float, h: float) -> None:
        from astro_smb_app.views.transfers import ACTIVE, CELL, DONE, SQUARE

        if not self._states:
            return
        cols = min(self._cols, len(self._states)) or 1
        for i, st in enumerate(self._states):
            col = (theme.Q.OK if st == DONE else
                   theme.Q.WARN if st == ACTIVE else
                   theme.alpha(theme.Q.TEXT_FAINT, 0.45))
            p.fillRect(QRectF((i % cols) * CELL, (i // cols) * CELL,
                              SQUARE, SQUARE), col)


class ImageView(QLabel):
    """图片。**红光模式下会整体转成红调** —— 一张全彩缩略图足够毁掉暗适应。"""

    def __init__(self, w: int, h: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(w, h)
        self.setAlignment(Qt.AlignCenter)
        self._src: QPixmap | None = None
        self._fixed = QSize(w, h)
        # **空 QLabel 的 sizeHint 是 0**。放进空间紧张的 QVBoxLayout 时,
        # 布局会把它压扁(setFixedSize 只挡 resize,挡不住布局按 sizeHint
        # 分配) —— 于是后面的行叠上图片。仪表盘单屏改版实测踩中。
        # 给出真实的 hint,布局才会把它当一块刚性的 300×200。
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self):                      # noqa: N802 - Qt 命名
        return self._fixed

    def minimumSizeHint(self):               # noqa: N802 - Qt 命名
        return self._fixed

    def set_path(self, path: str | None) -> bool:
        if not path:
            self._src = None
            self.clear()
            return False
        pix = load_pixmap(path)
        if pix is None:
            self._src = None
            self.clear()
            return False
        self._src = pix
        self.refresh()
        return True

    def set_image(self, img: QImage | None) -> None:
        """直接喂像素(内存里解码好的 FITS 缩略图)。空图 = 显示占位破折号。"""
        self._src = QPixmap.fromImage(img) if img is not None and not img.isNull() \
            else None
        if self._src is None:
            self.clear()
            return
        self.refresh()

    def refresh(self) -> None:
        if self._src is None:
            return
        pix = self._src
        if theme.current_mode() == theme.MODE_RED:
            pix = QPixmap.fromImage(_red_tint(pix.toImage()))
        self.setPixmap(pix.scaled(self.size(), Qt.KeepAspectRatio,
                                  Qt.SmoothTransformation))


class BoxSelectView(QWidget):
    """可画框的图片视图:拖出矩形 → 归一化坐标(0..1)。

    RBF 背景提取要用户指定"只在这块区域里采背景",所以这里不做缩放/平移
    (ZoomView 的拖动是平移,冲突),只做**等比铺满 + 橡皮筋选一个框**。
    """

    boxSelected = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._img: QImage | None = None
        self._rect: QRectF = QRectF()
        self._drag_from: QPointF | None = None
        self.setMinimumSize(320, 240)
        self.setMouseTracking(True)

    def set_image(self, img: QImage | None) -> None:
        self._img = img
        self._rect = QRectF()
        self.update()

    def box(self) -> tuple[float, float, float, float] | None:
        """归一化 (x0, y0, x1, y1);没有框或框太小返回 None。"""
        img_rect = self._image_rect()
        if self._rect.isNull() or img_rect.isEmpty():
            return None
        x0 = (self._rect.left() - img_rect.left()) / image_rect_w(img_rect)
        y0 = (self._rect.top() - img_rect.top()) / image_rect_h(img_rect)
        x1 = (self._rect.right() - img_rect.left()) / image_rect_w(img_rect)
        y1 = (self._rect.bottom() - img_rect.top()) / image_rect_h(img_rect)
        if (x1 - x0) < 0.02 or (y1 - y0) < 0.02:
            return None
        return (max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1))

    def clear_box(self) -> None:
        self._rect = QRectF()
        self.update()

    def _image_rect(self) -> QRectF:
        if self._img is None or self._img.isNull():
            return QRectF()
        iw, ih = float(self._img.width()), float(self._img.height())
        s = min(self.width() / iw, self.height() / ih)
        w, h = iw * s, ih * s
        return QRectF((self.width() - w) / 2.0, (self.height() - h) / 2.0,
                      w, h)

    def paintEvent(self, ev) -> None:      # noqa: N802
        from PySide6.QtGui import QPainter
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), theme.Q.CHART_BG)
            if self._img is None or self._img.isNull():
                p.setPen(theme.Q.TEXT_FAINT)
                p.drawText(self.rect(), Qt.AlignCenter, _("还没有可处理的影像"))
                return
            rect = self._image_rect()
            p.drawImage(rect, self._img)
            p.setPen(QPen(theme.Q.BORDER_HI, 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRect(rect)
            if not self._rect.isNull():
                p.setPen(QPen(theme.Q.ACCENT, 1.2, Qt.DashLine))
                p.drawRect(self._rect)
                p.setPen(theme.Q.ACCENT)
                p.drawText(self._rect.adjusted(3, 2, -3, -2),
                           Qt.AlignLeft | Qt.AlignTop, _("背景采样区"))
        finally:
            p.end()

    def mousePressEvent(self, ev) -> None:   # noqa: N802
        rect = self._image_rect()
        if rect.contains(ev.position()):
            self._drag_from = ev.position()
            self._rect = QRectF(self._drag_from, self._drag_from)
            self.update()

    def mouseMoveEvent(self, ev) -> None:    # noqa: N802
        if self._drag_from is None:
            return
        self._rect = QRectF(self._drag_from, ev.position()).normalized()
        self.update()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if self._drag_from is None:
            return
        self._drag_from = None
        rect = self._image_rect()
        self._rect = self._rect.intersected(rect)
        self.update()
        if self.box() is not None:
            self.boxSelected.emit()


def image_rect_w(rect: QRectF) -> float:
    return max(1.0, rect.width())


def image_rect_h(rect: QRectF) -> float:
    return max(1.0, rect.height())


class ZoomView(QWidget):
    """可缩放、可拖动平移的图片视图,带**像素读数**与星点叠加。

    影像查看页原来只有一个定死尺寸的 `ImageView` —— 一张 6248×4176 的片子
    被缩到 820px 宽,**看不出星点是圆是扁**,而那正是判断导星好坏的直接证据。
    老 UI 那边有一整条:适应窗口 / 1:1 / ± / 百分比、滚轮缩放、拖动平移、
    底部像素读数。

    坐标约定:``self._zoom`` 是**显示像素 / 图像像素**,``self._ox/_oy`` 是
    图像左上角在控件里的位置。两者一起决定 `img→控件` 的仿射,
    **反查(控件→图像)必须用同一对参数** —— 各写一份迟早在缩放时对不上,
    而对不上的表现是"读数指向别的像素",看不出来。
    """

    #: 鼠标位置对应的**图像坐标**(x, y);离开图像时发 (-1, -1)
    hovered = Signal(int, int)
    #: 缩放变了(百分比)
    zoomed = Signal(float)

    MIN_ZOOM, MAX_ZOOM = 0.02, 32.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._src: QPixmap | None = None
        self._zoom = 1.0
        self._ox = self._oy = 0.0
        self._fit = True
        self._drag: tuple[float, float] | None = None
        self._stars: list[tuple[float, float]] = []
        self._show_stars = False
        self.setMouseTracking(True)
        self.setMinimumSize(320, 240)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    # -- 内容 ---------------------------------------------------------
    def set_path(self, path: str | None) -> bool:
        if not path:
            self._src = None
            self.update()
            return False
        pix = load_pixmap(path)
        if pix is None:
            self._src = None
            self.update()
            return False
        self._src = pix
        self.fit()
        return True

    def set_stars(self, points, show: bool = True) -> None:
        """匹配上的星点(图像坐标)。**画在图上而不是另开一张** ——
        要看的就是"这颗星在这张图的这个位置上是什么形状"。

        **不许写 `points or ()`。** 真实调用方给的是板解算返回的
        `matched_xy` —— 一个 **numpy 数组**,而对元素数 >1 的数组做真值判断
        直接抛 `ValueError: truth value ... is ambiguous`。
        独立验收实测:解算成功几乎总是匹配到几十颗星,所以这不是边角
        而是**必现** —— 而且异常抛在"按钮恢复可点"之后、"写回结果"之前,
        于是界面看着像解算完了,面板却永远冻在「正在解算…」。

        写这个坑的原因也记一下:当时的闸门喂的是 **Python 列表**,
        而真实调用方从来不给列表。**测试喂的形状不是调用方的形状,
        等于没测。**
        """
        self._stars = [(float(x), float(y)) for x, y in _iter_points(points)]
        self._show_stars = bool(show and self._stars)
        self.update()

    def show_stars(self, on: bool) -> None:
        self._show_stars = bool(on and self._stars)
        self.update()

    # -- 缩放 ---------------------------------------------------------
    @property
    def zoom(self) -> float:
        return self._zoom

    def fit(self) -> None:
        """适应窗口。**这是默认** —— 一打开就该看到整张图。"""
        self._fit = True
        self._apply_fit()
        self.update()
        self.zoomed.emit(self._zoom)

    def actual_size(self) -> None:
        self.set_zoom(1.0)

    def set_zoom(self, z: float, anchor=None) -> None:
        """定点缩放。``anchor`` 是控件坐标,给了就让那一点**保持不动** ——
        不然滚轮放大时图像会往左上角跑,想看的地方越缩越远。"""
        if self._src is None:
            return
        z = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(z)))
        if anchor is None:
            anchor = (self.width() / 2.0, self.height() / 2.0)
        ix = (anchor[0] - self._ox) / max(1e-9, self._zoom)
        iy = (anchor[1] - self._oy) / max(1e-9, self._zoom)
        self._zoom = z
        self._fit = False
        self._ox = anchor[0] - ix * z
        self._oy = anchor[1] - iy * z
        self.update()
        self.zoomed.emit(self._zoom)

    def _apply_fit(self) -> None:
        if self._src is None:
            return
        w, h = self._src.width(), self._src.height()
        if w <= 0 or h <= 0:
            return
        self._zoom = min(self.width() / w, self.height() / h)
        self._ox = (self.width() - w * self._zoom) / 2.0
        self._oy = (self.height() - h * self._zoom) / 2.0

    # -- 坐标 ---------------------------------------------------------
    def to_image(self, x: float, y: float) -> tuple[int, int]:
        """控件坐标 → 图像坐标。**与 `paintEvent` 用同一对 zoom/offset。**"""
        if self._src is None or self._zoom <= 0:
            return -1, -1
        ix = int((x - self._ox) / self._zoom)
        iy = int((y - self._oy) / self._zoom)
        if 0 <= ix < self._src.width() and 0 <= iy < self._src.height():
            return ix, iy
        return -1, -1

    # -- 事件 ---------------------------------------------------------
    def resizeEvent(self, ev) -> None:      # noqa: N802
        if self._fit:
            self._apply_fit()
        super().resizeEvent(ev)

    def wheelEvent(self, ev) -> None:       # noqa: N802
        if self._src is None:
            return
        step = 1.25 if ev.angleDelta().y() > 0 else 1 / 1.25
        pos = ev.position()
        self.set_zoom(self._zoom * step, (pos.x(), pos.y()))

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        pos = ev.position()
        self._drag = (pos.x() - self._ox, pos.y() - self._oy)

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        self._drag = None

    def mouseMoveEvent(self, ev) -> None:   # noqa: N802
        pos = ev.position()
        if self._drag is not None and (ev.buttons() & Qt.LeftButton):
            self._fit = False
            self._ox = pos.x() - self._drag[0]
            self._oy = pos.y() - self._drag[1]
            self.update()
            return
        ix, iy = self.to_image(pos.x(), pos.y())
        self.hovered.emit(ix, iy)

    def leaveEvent(self, ev) -> None:       # noqa: N802
        self.hovered.emit(-1, -1)

    def paintEvent(self, ev) -> None:       # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), theme.Q.BG)
        if self._src is None:
            return
        pix = self._src
        if theme.current_mode() == theme.MODE_RED:
            pix = QPixmap.fromImage(_red_tint(pix.toImage()))
        w = pix.width() * self._zoom
        h = pix.height() * self._zoom
        # 放大到 1:1 以上时用**近邻**:平滑插值会把单个像素糊成一团,
        # 而放这么大就是为了看单个星点的形状。
        p.setRenderHint(QPainter.SmoothPixmapTransform, self._zoom < 1.0)
        p.drawPixmap(QRectF(self._ox, self._oy, w, h), pix,
                     QRectF(0, 0, pix.width(), pix.height()))
        if self._show_stars:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(pen(theme.Q.OK, 1.2))
            p.setBrush(Qt.NoBrush)
            r = max(3.0, 6.0 * self._zoom)
            for sx, sy in self._stars:
                p.drawEllipse(QPointF(self._ox + sx * self._zoom,
                                      self._oy + sy * self._zoom), r, r)


def _red_tint(img: QImage) -> QImage:
    """灰度化后乘上强调色 —— 保留结构,去掉短波。"""
    gray = img.convertToFormat(QImage.Format_Grayscale8)
    out = gray.convertToFormat(QImage.Format_ARGB32)
    tint = theme.Q.ACCENT
    painter = QPainter(out)
    painter.setCompositionMode(QPainter.CompositionMode_Multiply)
    painter.fillRect(out.rect(), QColor(tint.red(), tint.green(), tint.blue()))
    painter.end()
    return out


# ------------------------------------------------------------------ 表

#: 一列的宽度:整数 = 固定像素,``"*"`` = 吃掉剩余
ColSpec = int | str


class _TableModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []
        self.ncols = 1
        self.header_labels: list[str] = []

    def headerData(self, section, orientation,                   # noqa: N802
                   role=Qt.DisplayRole):
        """表头文本。**QAbstractTableModel 的 setHeaderData 默认是空操作**
        (直接调它设不进去,列号"1 2 3 4"就是这么来的)—— 文本走这里回。"""
        if (orientation == Qt.Horizontal and role == Qt.DisplayRole
                and 0 <= section < len(self.header_labels)):
            return self.header_labels[section]
        return None

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else self.ncols

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        cells = row.get("cells") or ()
        cell = cells[index.column()] if index.column() < len(cells) else {}
        if role == Qt.UserRole:
            return cell
        if role == Qt.DisplayRole:
            return str(cell.get("text", ""))
        if role == Qt.ToolTipRole:
            return cell.get("tip") or None
        return None

    def set_rows(self, rows: list[dict], ncols: int) -> None:
        self.beginResetModel()
        self.rows = rows
        self.ncols = max(1, ncols)
        self.endResetModel()


class _CellDelegate(QStyledItemDelegate):
    """自己画 cell:主行 + 可选副行 + 可选彩色胶囊。

    副行不做成"第二列"是有原因的:导星页那句
    ``RMS 0.74″ (RA 0.62 / DEC 0.41)`` 挤进右边一列固定宽度必被截断,
    而"是 RA 还是 DEC 出问题"恰恰是那一页要回答的。
    """

    PAD_X = 6
    PAD_Y = 3
    #: 勾选模式下行首那个方框的边长
    BOX = 13

    def paint(self, p: QPainter, option, index) -> None:
        cell = index.data(Qt.UserRole) or {}
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        rect: QRect = option.rect
        text = str(cell.get("text", ""))
        chip = cell.get("chip")
        align = cell.get("align", "left")
        sub = cell.get("sub") or ""

        f = QFont(option.font)
        f.setPixelSize(int(cell.get("size", theme.Font.ICON
                                    if cell.get("glyph")
                                    else theme.Font.BODY)))
        if cell.get("glyph") and not cell.get("size") and text:
            f.setPixelSize(glyph_px(
                text, theme.Font.ICON, f,
                max_w=max(0, rect.width() - self.PAD_X * 2)))
        f.setBold(cell.get("weight") == "semibold")
        if cell.get("mono"):
            f.setFamily(theme.Font.MONO.split(",")[0])
        p.setFont(f)
        fm = QFontMetrics(f)

        color = cell.get("color")
        if color is None:
            color = theme.tone_color(cell.get("tone"))
        if cell.get("dim") and cell.get("tone") is None:
            color = theme.Q.TEXT_DIM

        inner = rect.adjusted(self.PAD_X, self.PAD_Y, -self.PAD_X, -self.PAD_Y)
        line_h = fm.height()
        y = inner.top()
        # 类型符号那一列**跨整行居中**。别的列有副行、要顶行对齐,而符号列
        # 永远只有一行 —— 顶行对齐会让它吊在两行行高的上半截。
        if cell.get("glyph"):
            y = inner.top() + (inner.height() - line_h) / 2.0

        # **勾选模式要看得见框。** 老 UI 那边是 WinUI ListView 的 `Multiple`,
        # 它自带每行一个复选框;Qt 的 MultiSelection 只改选中语义、不画任何
        # 东西 —— 于是"勾选模式"打开之后界面毫无变化,用户报的就是这条。
        # 画在第一列的左边距里,不新增一列(新增列会把所有调用方的列下标挪位)。
        table = self.parent()
        if (index.column() == 0
                and getattr(table, "_check_mode", False)):
            box = QRectF(inner.left(), inner.top() + (line_h - self.BOX) / 2.0,
                         self.BOX, self.BOX)
            on = bool(option.state & QStyle.State_Selected)
            path = QPainterPath()
            path.addRoundedRect(box, 3.0, 3.0)
            p.fillPath(path, QColor(theme.Q.ACCENT if on else theme.Q.BG_ALT))
            p.setPen(QPen(QColor(theme.Q.ACCENT if on else theme.Q.BORDER_HI),
                          1.0))
            p.drawPath(path)
            if on:
                # 实心方块和"选中"长得太像,勾必须画出来
                tick = QPainterPath()
                tick.moveTo(box.left() + 3.0, box.center().y())
                tick.lineTo(box.center().x() - 0.5, box.bottom() - 3.5)
                tick.lineTo(box.right() - 2.5, box.top() + 3.5)
                p.setPen(QPen(QColor(theme.Q.ON_ACCENT), 1.8))
                p.drawPath(tick)
            inner.setLeft(inner.left() + self.BOX + 6)

        if chip and text:
            bg, fg = chip
            wpx = fm.horizontalAdvance(text) + 10
            path = QPainterPath()
            path.addRoundedRect(QRectF(inner.left(), y, wpx, line_h), 6.0, 6.0)
            p.fillPath(path, QColor(bg))
            p.setPen(QColor(fg))
            p.drawText(QRectF(inner.left(), y, wpx, line_h),
                       Qt.AlignCenter, text)
        elif text:
            flag = (Qt.AlignRight | Qt.AlignVCenter if align == "right" else
                    Qt.AlignHCenter | Qt.AlignVCenter if align == "center" else
                    Qt.AlignLeft | Qt.AlignVCenter)
            p.setPen(color)
            # **符号不省略。** 一个被省略的符号就是一个 `…` —— 那比画小了
            # 糟得多(至少小的还认得出是文件还是目录)。宽度已经在
            # `glyph_px` 里按列宽夹过了,这里让它整个画出来。
            shown = (text if cell.get("glyph")
                     else fm.elidedText(text, Qt.ElideRight, inner.width()))
            p.drawText(QRect(inner.left(), y, inner.width(), line_h),
                       flag, shown)

        if sub:
            sf = QFont(f)
            sf.setPixelSize(theme.Font.SMALL)
            sf.setBold(False)
            p.setFont(sf)
            sfm = QFontMetrics(sf)
            p.setPen(cell.get("sub_color") or theme.Q.TEXT_DIM)
            p.drawText(QRect(inner.left(), y + line_h, inner.width(),
                             sfm.height()),
                       Qt.AlignLeft | Qt.AlignVCenter,
                       sfm.elidedText(sub, Qt.ElideRight, inner.width()))
        p.restore()

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        cell = index.data(Qt.UserRole) or {}
        f = QFont(option.font)
        f.setPixelSize(int(cell.get("size", theme.Font.ICON
                                    if cell.get("glyph")
                                    else theme.Font.BODY)))
        fm = QFontMetrics(f)
        h = fm.height() + self.PAD_Y * 2
        if cell.get("sub"):
            sf = QFont(f)
            sf.setPixelSize(theme.Font.SMALL)
            h += QFontMetrics(sf).height()
        return QSize(40, h)


class DataTable(QTableView):
    """数据驱动的表。

    **行的身份是 ``key``,永远不是下标。** 下标随增删行漂移,选中就跟着漂 ——
    这是本仓库点名的那条,换框架照样成立(浏览页用共享内相对路径当键)。
    """

    key_selected = Signal(str)
    key_activated = Signal(str)
    keys_checked = Signal(list)

    def __init__(self, cols: Sequence[ColSpec] = ("*",), *,
                 multi: bool = False, header: Sequence[str] | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._model = _TableModel(self)
        self.setModel(self._model)
        self.setItemDelegate(_CellDelegate(self))
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.verticalHeader().setVisible(False)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        # multi=True 的表**默认就是 Extended**(ctrl 加选 / shift 连选) ——
        # 老 UI 不开勾选模式时就是这个。原来这里给 Extended、而浏览页
        # 建表时又没传 multi,于是启动后 ctrl/shift 一直不管用。
        self.setSelectionMode(QAbstractItemView.ExtendedSelection if multi
                              else QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self._cols = list(cols)
        self._header = list(header) if header else []
        show_if(self.horizontalHeader(), header)
        self.horizontalHeader().setHighlightSections(False)
        self._keys: list[str] = []
        self._quiet = 0
        self._check_mode = False
        self.selectionModel().selectionChanged.connect(self._on_sel)
        self.doubleClicked.connect(self._on_dbl)

    # -- 选中语义 ------------------------------------------------------
    def set_check_mode(self, on: bool) -> None:
        """勾选模式开关 —— 对齐老 UI 的 `Multiple` / `Extended` 两档。

        **关掉勾选模式不等于只能选一个。** 原来这里给的是
        `MultiSelection`↔`SingleSelection`,于是不开勾选模式时 ctrl / shift
        全都失效(用户报的第 2 条),而开了勾选模式界面又毫无变化(第 1 条,
        Qt 的 MultiSelection 只改语义、不画框 —— 框由 `_CellDelegate` 画)。

        - **开**:`MultiSelection` —— 单击即勾选/取消,不用按住 ctrl;行首画框。
        - **关**:`ExtendedSelection` —— 单击换选中,ctrl 加选,shift 连选。
        """
        self._check_mode = bool(on)
        self.setSelectionMode(QAbstractItemView.MultiSelection if on
                              else QAbstractItemView.ExtendedSelection)
        self.clearSelection()
        self._apply_cols()          # 第一列宽度跟着变(见 `_apply_cols`)
        self.viewport().update()

    # -- 数据 ---------------------------------------------------------
    def set_rows(self, rows: list[dict]) -> None:
        """``rows`` 形如 ``[{"key": ..., "cells": [{...}, ...]}, ...]``。"""
        self._keys = [str(r.get("key", i)) for i, r in enumerate(rows)]
        self._model.set_rows(rows, len(self._cols))
        self._apply_cols()
        self.resizeRowsToContents()
        # compact_table() 设的行高要在 resizeRowsToContents 之后再压一次
        compact = int(getattr(self, "_compact_row_h", 0) or 0)
        if compact:
            for r in range(self._model.rowCount()):
                self.setRowHeight(r, compact)

    def update_cell(self, key: str, col: int, **kw) -> bool:
        """就地改一个 cell(不重建整张表)。

        目录行的"… 项 → 真数字"、进度类的数字都走这里 —— 每来一个数就
        ``set_rows`` 一次会让选中丢失、滚动位置跳回顶部。
        """
        if key not in self._keys:
            return False
        row = self._model.rows[self._keys.index(key)]
        cells = row.get("cells") or ()
        if col >= len(cells):
            return False
        cells[col].update(kw)
        self.viewport().update()
        return True

    def _apply_cols(self) -> None:
        hh = self.horizontalHeader()
        for i, spec in enumerate(self._cols):
            if spec == "*":
                hh.setSectionResizeMode(i, QHeaderView.Stretch)
            else:
                hh.setSectionResizeMode(i, QHeaderView.Fixed)
                # **勾选模式要给第一列加宽。** 框画在第一列的左边距里,而
                # 浏览页那一列只有 22px(就一个类型图标)—— 不加宽的话
                # 图标被挤成一条 2 像素的竖线,看着像渲染坏了。
                extra = (_CellDelegate.BOX + 6
                         if (i == 0 and self._check_mode) else 0)
                self.setColumnWidth(i, int(spec) + extra)
        if self._header:
            self._model.header_labels = list(self._header)
            self._model.headerDataChanged.emit(Qt.Horizontal, 0,
                                               len(self._header) - 1)

    # -- 选中 ---------------------------------------------------------
    def keys(self) -> list[str]:
        return list(self._keys)

    def selected_key(self) -> str:
        idx = self.currentIndex()
        if not idx.isValid() or idx.row() >= len(self._keys):
            return ""
        return self._keys[idx.row()]

    def checked_keys(self) -> list[str]:
        rows = sorted({i.row() for i in self.selectionModel().selectedRows()})
        return [self._keys[r] for r in rows if r < len(self._keys)]

    def select_key(self, key: str) -> None:
        """程序化选中。**要闭麦** —— 否则 Qt 也会发 selectionChanged,
        调用方收到就当成用户点了,于是又列一次目录、又填一次表(这是
        新前端在 Uno 上踩过的那条,``Quiet()`` 计数器同一个道理)。"""
        if key not in self._keys:
            return
        row = self._keys.index(key)
        self._quiet += 1
        try:
            self.selectRow(row)
        finally:
            self._quiet -= 1

    def _on_sel(self, *_):
        if self._quiet:
            return
        # 单选之外的两种模式都要报"当前选了哪些" —— 「下载所选(n)」那个
        # 计数在 ctrl 多选下也得跟着动,不能只在勾选模式里才更新。
        if self.selectionMode() != QAbstractItemView.SingleSelection:
            self.keys_checked.emit(self.checked_keys())
        key = self.selected_key()
        if key:
            self.key_selected.emit(key)

    def _on_dbl(self, index):
        if index.isValid() and index.row() < len(self._keys):
            self.key_activated.emit(self._keys[index.row()])


def compact_table(tbl, row_h: int = 20) -> "DataTable":
    """把表格行高压紧(指向/会话这类两列小表用)。返回原表,方便链式调用。

    `DataTable.set_rows` 末尾会 `resizeRowsToContents()`,单设 default 会被它
    覆盖 —— 所以记住目标行高,在 set_rows 之后逐行再压一次。
    """
    tbl._compact_row_h = int(row_h)
    vh = tbl.verticalHeader()
    if vh is not None:
        vh.setDefaultSectionSize(row_h)
        vh.setMinimumSectionSize(row_h)
    tbl.horizontalHeader().setFixedHeight(22)
    return tbl


def cell(text: str = "", **kw) -> dict:
    """构造一个 cell。把散落的 dict 字面量收成一个口子,免得 key 拼错。"""
    out: dict = {"text": text}
    out.update({k: v for k, v in kw.items() if v is not None})
    return out


# ------------------------------------------------------------------ 侧边栏

class SideNav(QWidget):
    """左侧边栏:应用名 + 图标在顶,导航项**分组并有分组小标题**,底部常驻状态区。"""

    navigate = Signal(str)

    def __init__(self, groups: Sequence[tuple[str, Sequence[tuple[str, str, str]]]],
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(theme.NAV_W)
        col = vbox(self, gap="sm", pad="nav")

        head = hbox(gap="sm")
        mark = label("◉")
        mark.setObjectName("AppMark")
        name = label("Astro Air Panel")
        name.setObjectName("AppName")
        head.addWidget(mark)
        head.addWidget(name)
        head.addStretch(1)
        col.addLayout(head)
        # **要能折行。** 侧栏是定宽 188px,而这句话翻成英文比中文长得多 ——
        # 实测截成了 "SMB toolbox for astrophotogra"。中文下看不出来,
        # 换语言才现形,而那时它只是**少了几个字母**,不报错。
        col.addWidget(label(_("ASIAIR 影像与导星日志工具"), role="subtitle",
                            wrap=True))
        col.addSpacing(theme.Space.SM)

        self._buttons: dict[str, QPushButton] = {}
        self._glyphs: dict[str, str] = {}
        icon_box = theme.Font.ICON + 4
        # 组名与项名进来时是 **msgid**(`shell.NAV_GROUPS` 用 `N_()` 标记),
        # 到这一步才翻 —— 表在模块级,提前翻会冻在 import 时的语言上
        for gname, items in groups:
            col.addWidget(group_title(_(gname)))
            for tag, sym, text in items:
                # **图标与文字分开。** 整串文字里塞符号时,九个符号的步进宽
                # 各不相同,下面的文字永远差几个像素对不齐。
                b = QPushButton(_(text))
                b.setObjectName("NavItem")
                b.setCursor(Qt.PointingHandCursor)
                b.setProperty("active", "false")
                b.setIconSize(QSize(icon_box, icon_box))
                b.setIcon(nav_glyph_icon(sym, theme.Q.TEXT_DIM))
                b.clicked.connect(lambda _=False, t=tag: self.navigate.emit(t))
                col.addWidget(b)
                self._buttons[tag] = b
                self._glyphs[tag] = sym
            col.addSpacing(theme.Space.SM)

        col.addStretch(1)
        col.addWidget(Divider())
        self.status = vbox(gap="xs")
        col.addLayout(self.status)

    def refresh_icons(self) -> None:
        """按当前选中态与当前主题重画图标(强调色 / 次要色)。

        主题切换走 ``shell.set_theme_mode`` → ``W.restyle`` —— 那条路只重刷
        QSS,而图标是**位图**,颜色已经烤进去了,必须显式重建。
        """
        for tag, b in self._buttons.items():
            active = b.property("active") == "true"
            b.setIcon(nav_glyph_icon(self._glyphs[tag],
                                     theme.Q.ACCENT if active
                                     else theme.Q.TEXT_DIM))

    def set_active(self, tag: str) -> None:
        for key, b in self._buttons.items():
            set_prop(b, "active", "true" if key == tag else "false")
        self.refresh_icons()
