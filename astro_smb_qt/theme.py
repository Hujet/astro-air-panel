"""主题:**所有**颜色、字号、间距、圆角的唯一真源。

这一份是"颜值一直维持"的地基。规矩只有一条,但它是硬的:

> ``astro_smb_qt/pages/*.py`` 里**不许出现任何字面色值**,也不许直接
> ``setStyleSheet`` —— 样式只能来自这里和 :mod:`astro_smb_qt.widgets`。

门禁在 ``tests/test_qt_style.py``。没有它,写到第三页必然散掉:第一页认认真真
调好间距,第二页图快写个 ``#2A2A2A``,第三页开始每个控件各自 setStyleSheet,
最后谁也说不清"卡片的底色到底是哪个"。

**红光模式**是天文软件的刚需(夜间白蓝光会毁掉暗适应,恢复要二三十分钟),
所以它不是"换个配色主题"这种可选项 —— 两套调色板的**键必须完全一致**,
少一个键在红光下就是某个控件颜色取不到、变成透明或黑底黑字。这条也有门禁。
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPolygonF
from astro_smb.i18n import N_, gettext as _

# ------------------------------------------------------------------ 模式

MODE_LIGHT = "light"
MODE_NORMAL = "normal"
MODE_RED = "red"
#: 顺序 = 边栏上从左到右的顺序,也是"由亮到暗"的顺序。
MODES = (MODE_LIGHT, MODE_NORMAL, MODE_RED)

# 表里只标记,取用时才翻(模块级求值一次)
MODE_LABEL = {MODE_LIGHT: N_("白天"), MODE_NORMAL: N_("常规"),
              MODE_RED: N_("红光")}


# ------------------------------------------------------------------ 调色板


@dataclass(frozen=True)
class Palette:
    """一套完整配色。**每个字段在两套调色板里都必须有值。**"""

    # 表面层次:窗口底 → 边栏 → 卡片 → 卡内高亮。层次感来自这几档的**色差**,
    # 不是描边 —— 全用同一个底色再靠 1px 边框撑,界面会又硬又平。
    BG: str
    BG_ALT: str
    SURFACE: str
    SURFACE_HI: str
    BORDER: str
    BORDER_HI: str

    # 单一强调色。选中态、进度条、关键数值、图表主线 —— 只有这一个。
    ACCENT: str
    ACCENT_DIM: str
    ACCENT_SOFT: str
    ON_ACCENT: str
    #: **画在饱和色带上的文字**(treemap 的嵌套目录标题带)。
    #: 那条带子的颜色来自 treemap 调色板、与主题无关,所以这里
    #: 三档都要给一个**浅色** —— 白天档的 `TEXT` 是近黑,
    #: 压在中蓝底上几乎读不出来(老 UI 那里恒为白字)。
    #: 用 `ON_ACCENT` 是不行的:它在深色档里是近黑。
    ON_BAND: str

    # 文字灰度至少三档。全用一个颜色 = 没有层次。
    TEXT: str
    TEXT_DIM: str
    TEXT_FAINT: str

    # 语义色。红光模式下这三档靠**亮度**区分(不能用绿/蓝)。
    OK: str
    WARN: str
    BAD: str

    # 图表。CHART_A/B 是 RA/DEC 两条主线(老 UI 是蓝/橙)。
    CHART_A: str
    CHART_B: str
    #: 导星两轴:PHD2 的约定 —— RA 蓝、DEC 红。与 CHART_A/B 分开,
    #: 是因为通用图表(延迟/背景/温度)不该跟着变成红蓝。
    GUIDE_RA: str
    GUIDE_DEC: str
    CHART_C: str
    CHART_GRID: str
    CHART_AXIS: str
    CHART_BG: str

    # treemap 的分类底色(按扩展名类别取,来自 views.space.palette_index)
    TREEMAP: tuple[str, ...]
    # 夜次徽章:(底色, 字色)
    NIGHT: tuple[tuple[str, str], ...]

    SHADOW: str
    SCRIM: str


#: **航海蓝(Navy Console)。** 不是"深色的文件管理器",是**仪器控制台**:
#: 深海军蓝的机身、琥珀色的读数。底色锁在色相 **216°**、低彩度(Lab C* 8–12;
#: 别用 HSV 的 S 判断近黑颜色 —— `#0C1420` 的 HSV S 是 0.63,可它离灰轴只有
#: 8.5 个色度单位,看上去就是"黑里带蓝")。
#:
#: 为什么不用冰蓝做强调色:在深蓝底上,冰蓝要抬到 6:1 以上才醒目,而抬到那个
#: 亮度必然是 S≥0.6 / V≥0.8 —— 那正好是"游戏 RGB"的配方。琥珀在 7.6:1 时
#: S 只有 0.74,且色相离底色 **180°**:醒目不靠饱和,靠**冷暖对置**。
#:
#: 全套实测(对比度 / ΔE76 / HSV)在 `.tmp/design/contrast-report.txt`,
#: 复跑:``.venv\\Scripts\\python.exe .tmp\\design\\contrast.py <输出文件>``。
NORMAL = Palette(
    # **中性近黑「Studio Black」。** 用户验收:底色里的蓝"把蓝色变成黑色"。
    # 色度全部压到 Lab C* ≤ 3(肉眼即"黑",不是"深蓝");层次仍靠**明度台阶**
    # (L* 3 → 7 → 12 → 18),不靠色相。强调色只有浅青一个,于是屏幕上
    # "有色"的东西只有:青=读数、暖字=事件 —— 黑底把它们衬得更亮。
    BG="#000000",
    BG_ALT="#000000",
    SURFACE="#0E0F10",      # 卡片,比底抬一档
    SURFACE_HI="#191A1C",   # 卡内高亮 / 按钮 / 胶囊底
    # BORDER 1.5:1 只勾卡片外轮廓;BORDER_HI 2.4:1 是**唯一"要认得出"的描边**
    # (输入框 / 按钮 / 下拉)。
    BORDER="#26282B",
    BORDER_HI="#3A3D42",
    # 强调色仍是浅青(品牌,Astro Air Panel 的"青=读数"),与 BAD 红 ΔE >110,
    # 语义互不侵犯。ON_ACCENT 取 BG 同款近黑,压在青上 ~10:1。
    ACCENT="#6FC3DF",
    ACCENT_DIM="#488093",   # 悬停描边,对卡片 ≥3:1
    ACCENT_SOFT="#10303C",  # 选中行/选中导航的**底色**(青色暗洗,面积小)
    ON_ACCENT="#0A0B0C",
    ON_BAND="#EAF3F8",      # 压在饱和色带上的字(treemap 目录带 / 夜次徽章)
    TEXT="#E8F0F5",
    TEXT_DIM="#9AA4AD",
    TEXT_FAINT="#6E7881",   # 对卡片 ≥3:1(门禁下限 3:1)
    # 语义三态与强调色是**两套系统**,不许兼职。事件一律是**字**,不是底色。
    OK="#46C08A",
    WARN="#F08030",
    BAD="#F97B72",
    CHART_A="#6FC3DF",      # 主序列,与 ACCENT 同色
    CHART_B="#E0A24A",      # 次序列:比主线暗一档,那是意图
    GUIDE_RA="#5B9CF2",     # PHD2 约定:RA 蓝
    GUIDE_DEC="#E05A52",    # DEC 红
    CHART_C="#B79BE0",
    CHART_GRID="#212328",   # 可见但不抢线(对 CHART_BG ~1.2:1)
    CHART_AXIS="#33363C",
    CHART_BG="#0D0E10",     # 比卡片深一档 = "凹陷屏幕"
    TREEMAP=(
        "#2C5A7C", "#2A6B52", "#7C5A2C", "#5C3A70",
        "#7C3A46", "#26686E", "#5A6A2E", "#55524A",
    ),
    NIGHT=(
        ("#1A3355", "#9EC8EE"), ("#1B4030", "#93DEB0"),
        ("#4A3418", "#F2C084"), ("#37264E", "#C6A6EA"),
        ("#4A2028", "#F2A4AA"), ("#1B3F46", "#8FD8DE"),
        ("#3E3A1A", "#DCD592"), ("#2C3040", "#B2B7C6"),
    ),
    SHADOW="#030304",
    SCRIM="#C00A0B0C",
)

#: 红光模式。**没有蓝色,没有绿色** —— 550nm 以上的长波才不破坏暗适应。
#: 三档语义色靠亮度区分:OK 最暗、BAD 最亮(要跳出来的那个)。
#:
#: **这一档一个字节都没在为航海蓝改造时动过**,因为它的约束比审美硬:
#: `tests/test_qt_style.py::test_red_palette_is_actually_red` 要求**每一个**
#: 颜色 R ≥ G 且 R ≥ B —— 任何 `G > R` 或 `B > R` 的颜色都会破坏暗适应。
#:
#: 唯一值得记录的已知代价:`RED.NIGHT` 的 8 组底色是"红的不同明度",
#: 八组之间 ΔE 最小会掉到 6 以下(单色相必然如此)。**这是接受的** ——
#: 红光档的夜次区分靠**顺序与位置**,不靠颜色。别为了"优化"它去引入第二个色相。
RED = Palette(
    # **近黑底 + 红字「暗房」,第七轮降暖。** 上一版整体偏橙(色相 8°~25°),
    # 长时间看会像"泛黄的红"。这一版把底改成中性近黑(只留 R=B 的一丝红),
    # 强调色/文字/图表全部往**正红—玫红**方向收(色相 0°~10°),
    # 橙色只留给 WARN 一处。R≥G≥B 红光门禁逐字段照跑。
    BG="#000000",
    BG_ALT="#000000",
    SURFACE="#120F0F",
    SURFACE_HI="#1B1717",
    BORDER="#2A2626",
    BORDER_HI="#3B3434",
    ACCENT="#F05252",
    ACCENT_DIM="#8A2F2F",
    ACCENT_SOFT="#221011",
    ON_ACCENT="#180404",
    ON_BAND="#F0D4D4",
    # 可读性(用户验收:红光下内容不容易读)——正文/次级/弱化三级整体提亮,
    # 但仍保持 R≥G 且 R≥B 的红光门禁:提亮走"往白里加"的路线,不引第二色相。
    TEXT="#F2C6C9",
    TEXT_DIM="#C69599",
    TEXT_FAINT="#96696D",
    OK="#CC7F87",
    WARN="#E9836B",
    # **BAD 要和 ACCENT 拉开。** 红光档整档只有红,ACCENT 与亮红只差十几个
    # RGB 单位 —— 往**深**里压,靠明度分开(判据 ΔE ≥ 20)。
    BAD="#C22A3A",
    CHART_A="#F57378",
    CHART_B="#C97FA0",
    GUIDE_RA="#CF8282",
    GUIDE_DEC="#F26666",
    CHART_C="#96617A",
    CHART_GRID="#241F21",
    CHART_AXIS="#372F32",
    CHART_BG="#0E0C0D",
    TREEMAP=(
        "#5A2229", "#41161B", "#7A2E36", "#2E0F12",
        "#8A3A44", "#4E1A20", "#6A2830", "#3A1418",
    ),
    NIGHT=(
        ("#3E1A20", "#EFA8AF"), ("#2C1114", "#CE878C"),
        ("#4E2028", "#FFB0B8"), ("#210C0E", "#B5757B"),
        ("#451C22", "#F2A6AC"), ("#321013", "#D89298"),
        ("#57242C", "#FFBAC2"), ("#2A1013", "#C0848A"),
    ),
    SHADOW="#030202",
    SCRIM="#C00B0A0A",
)

#: **白天模式。** 深色在暗房里舒服,可白天对着窗户、或者在户外看笔记本时
#: 反光严重、对比度全失。这一档是浅底深字,层次同样靠**色差**(不是靠边框):
#: 底 → 边栏 → 卡片 是**逐级变亮**的反过来(浅色主题里卡片比底更白)。
#:
#: 三个约束和另外两档一样,门禁盯着:
#: ① 字段与 :class:`Palette` 完全一致(少一个键就是某个控件取不到色);
#: ② 强调色只有一个;③ 语义三档要在浅底上都读得出来(不能直接抄深色那套 ——
#: 深色主题的 OK `#4FBF87` 放在白底上几乎看不见)。
#:
#: **这一档只动强调色家族(6 个字段),其余 21 个一字未改。**
#: 琥珀本体不能直接用在白底上(`#E8A33C` 对白只有 ~2:1),只能用**同色相的
#: 深色版** `#8A5A14`;这是身份一致性,不是审美偏好 —— 两档的强调色必须是
#: 同一色相家族,否则白天/夜里切换时用户会以为自己开错了软件。
#: `CHART_B` 也**必须换色相**:原橙色已与新的赭色 `CHART_A` 撞车。
LIGHT = Palette(
    BG="#F2F4F7",
    BG_ALT="#E8EBF0",
    SURFACE="#FFFFFF",
    SURFACE_HI="#F0F3F7",
    BORDER="#DCE1E9",
    BORDER_HI="#C2CAD6",
    ACCENT="#0F6076",       # ← 深青:NORMAL 已改回青,白天档必须同族,对 BG 6.45:1
    ACCENT_DIM="#6B8F99",   # ← 悬停描边,对 SURFACE 3.49:1
    ACCENT_SOFT="#DCEBF1",  # ← 选中底(冷色淡洗),ACCENT 压上 5.82:1
    ON_ACCENT="#FFFFFF",
    ON_BAND="#FFFFFF",
    TEXT="#1B2028",
    TEXT_DIM="#5A6472",
    TEXT_FAINT="#8A94A2",
    OK="#1E7A4E",
    WARN="#96601A",
    BAD="#C0392B",
    CHART_A="#0F6076",      # ← 与 ACCENT 同色(主线 = 强调色),对图表底 6.92:1
    CHART_B="#A85E14",      # ← 换色相:原青蓝已与新 A 同族,与 A 的 ΔE 80.7
    GUIDE_RA="#1F63B8",     # PHD2 约定:RA 蓝(浅底上加深)
    GUIDE_DEC="#B0342C",    # DEC 红
    CHART_C="#5B4A9E",      # ← 第三色相,与 B 的 ΔE 94.8
    CHART_GRID="#E4E8EE",
    CHART_AXIS="#B6BEC9",
    CHART_BG="#FBFCFD",
    TREEMAP=(
        "#8FBBD4", "#93C7AC", "#DEBE8E", "#C7A5D8",
        "#DFA0A6", "#93C4CA", "#CFC894", "#B4B8C6",
    ),
    NIGHT=(
        ("#D6E6F7", "#1B4B78"), ("#D6EFE0", "#1A5637"),
        ("#F7E4CE", "#7A4A18"), ("#E7DAF5", "#4B2C6E"),
        ("#F7D8DC", "#7A2932"), ("#D4EDEF", "#17565B"),
        ("#EFEBCB", "#5E5716"), ("#E1E3EA", "#3C4150"),
    ),
    SHADOW="#20304050",
    SCRIM="#B0FFFFFF",
)

PALETTES = {MODE_LIGHT: LIGHT, MODE_NORMAL: NORMAL, MODE_RED: RED}


# ------------------------------------------------------------------ 度量

class Space:
    """间距。10/10 格栅:卡内边距 = 卡间距,**横竖沟槽一样宽**。
    用户验收定的密度是"稍紧" —— 一屏多看一张卡,但仍不贴边。"""

    XS = 4
    SM = 6
    MD = 10
    LG = 16
    XL = 24
    CARD_PAD = 10
    #: 与 `CARD_PAD` **相等** → 横竖两个方向的沟槽一样宽,整页读成一个格栅。
    #: 不等时列间距看着比卡内边距紧,卡片像贴在一起。
    CARD_GAP = 10
    PAGE_PAD = 12
    NAV_PAD = 12


class Radius:
    #: 圆角必须 ≤ 卡内边距的一半观感。10px 在 320px 宽的卡上读作"消费级 App";
    #: 8 仍在 4px 栅格上,保住现代感又回到仪器相。
    CARD = 8
    #: 6 = 1.5×4。7 不在栅格上、与 6/8 视觉上分不出,却让每个嵌套控件
    #: (按钮套在 inset 里)的圆角与间距不同源。
    CTL = 6
    #: 胶囊类(状态徽章 / 计数)。**取足够大的值让它自己收成半圆** ——
    #: 写死 9 的话,换成 13px 的字号就会变成圆角矩形,而且只有那一处看得出来。
    CHIP = 999
    BAR = 3


class Metrics:
    """控件的**统一高度**。以前按钮、输入框、下拉各自由 padding 算出来,
    同一行里差 1~2px,放大看就是"没对齐"。"""

    #: 标准可点控件(按钮 / 输入框 / 下拉)的视觉高度。
    #: 28 = 4×7 落在 4px 栅格上,与 `BAR_H 44`(=4×11)同栅格。夜间戴手套 /
    #: 手冷时指针精度下降,26 是光标抖动会点错的高度。
    CTL_H = 28
    #: 表格行高。**密度是功能**:文件列表一屏要 30+ 行,24 是"能点准"与
    #: "看得多"的折中。
    ROW_H = 24
    #: 标题栏 / 顶栏高度
    BAR_H = 44
    #: 图标栅格。与 `Font.ICON` 一致,也是 :mod:`astro_smb_qt.icons` 里
    #: 那 26 个线性图标的画布尺寸(见 01-visual §5.1)。
    ICON_BOX = 16


class Font:
    """排版层次:标题 18 semibold、副标题 11 灰、正文 12。

    `BODY` 保持 12 不动 —— 12px 是 100% 缩放下 CJK 的下限,13 会让九列的
    文件表格开始出现省略号。**要提升夜间可读性就提对比度(`TEXT` 13.92:1),
    不要提字号** —— 提字号会直接减少一屏可见行数。
    """

    #: 18 给页标题一个**真台阶**(页面标题是"我在哪一页"的唯一锚点);
    #: 原来是 16,与 `H1 15` 只差 1px —— 那不是层级,是误差。
    TITLE = 18
    H1 = 15
    H2 = 13
    BODY = 12
    SMALL = 11
    TINY = 10
    METRIC = 24
    #: 列表行首那个类型符号。**比正文大一号**是有原因的:老 UI 那侧是
    #: `FontIcon`(16px),跟正文同号会缩成一个看不清是什么的小点
    #: (独立验收量出来 Qt 约 7px、老 UI 约 16px)。
    ICON = 16
    #: 各平台的 CJK 兜底。**排在系统界面字体后面** —— 中文字形在
    #: `SF Pro` / `Cantarell` 这些拉丁字体里是没有的,得让它们接住。
    CJK_FALLBACK = ("Microsoft YaHei UI", "PingFang SC", "Hiragino Sans GB",
                    "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Micro Hei")
    #: 等宽字体名单搬到模块级的 `_PLATFORM_MONO` 了 —— 它要按平台排序,
    #: 而这个类只放尺寸。


#: 各平台**公开的**界面字体名。`QFontDatabase` 在 mac 上给的是
#: `.AppleSystemUIFont` —— 那是私有族名,QFont 认得,而 QSS 里按名字匹配
#: 未必认。所以查到的那个排第一,后面再垫一个这台机器上**一定存在**的
#: 公开名字:两条都不中的话又会触发那次全库扫描。
_PLATFORM_UI = {
    "darwin": ("SF Pro Text", "Helvetica Neue", "Lucida Grande"),
    "win32": ("Segoe UI",),
}
_PLATFORM_UI_DEFAULT = ("Cantarell", "Ubuntu", "DejaVu Sans")


#: 等宽字体,**按平台排序**。
#:
#: 这里不问 `QFontDatabase.systemFont(FixedFont)` —— 它在 Windows 上答
#: "Courier New",而我们要的是 Cascadia Mono。界面字体那一支问 Qt 是对的
#: (系统界面字体就该跟系统走),等宽这一支是**审美选择**,该由我们定。
#:
#: 排序的目的和 `ui_family` 一样:让第一顺位在本平台**存在**。原来第一位
#: 写死 `Cascadia Mono`,mac 上实测 `Populating font family aliases took
#: 164 ms` —— 和 `Segoe UI` 一模一样的毛病,上一轮只改了界面字体、漏了这个。
_PLATFORM_MONO = {
    "darwin": ("SF Mono", "Menlo", "Monaco"),
    "win32": ("Cascadia Mono", "Consolas"),
}
_PLATFORM_MONO_DEFAULT = ("DejaVu Sans Mono", "Liberation Mono", "Ubuntu Mono")


def mono_family() -> str:
    """等宽字体族。数字对齐要靠它(RMS、字节数、坐标那些列)。"""
    import sys as _sys

    names = list(_PLATFORM_MONO.get(_sys.platform, _PLATFORM_MONO_DEFAULT))
    # 别的平台的也留在后面当兜底 —— 有人装了 Cascadia 到 mac 上也认
    for group in (*_PLATFORM_MONO.values(), _PLATFORM_MONO_DEFAULT):
        names += [n for n in group if n not in names]
    names.append("monospace")
    return ", ".join(f'"{n}"' if " " in n else n for n in names)


def ui_family() -> str:
    """界面字体族,**问 Qt 要当前系统的那个**,不写死。

    原来第一顺位写死 `Segoe UI` —— 那是 Windows 的界面字体,mac 与 Linux 上
    根本不存在。后果有两层,而且都不报错:

    * **每次启动多花约 200 毫秒。** Qt 找不到就去遍历整个字体库建别名表,
      x86 Mac 上实测 ``Populating font family aliases took 198 ms``,
      而它自己在日志里就写着"换一个存在的字体来避免这个开销";
    * **最终用的是哪个字体我们说了不算** —— 落到 Qt 的兜底上,而整套排版
      尺寸(15/13/12/11 那几档)是照着一个具体字体调出来的。

    **要在 QGuiApplication 建好之后调**,所以这里是函数不是常量,由
    :func:`stylesheet` 现取。拿不到就退回平台默认名单 —— 那也比写死
    另一个平台的名字强。
    """
    import sys as _sys

    names: list[str] = []
    try:
        from PySide6.QtGui import QFontDatabase

        sys_family = QFontDatabase.systemFont(
            QFontDatabase.SystemFont.GeneralFont).family()
    except (ImportError, AttributeError, RuntimeError):
        # RuntimeError = 还没有 QGuiApplication。**只吞这三种** ——
        # 早先这里是裸 `except Exception`,把"枚举名写错了"也一起吞了,
        # 于是系统字体压根没进列表而一切看起来正常。
        sys_family = ""
    if sys_family:
        names.append(sys_family)
    names += [n for n in _PLATFORM_UI.get(_sys.platform, _PLATFORM_UI_DEFAULT)
              if n not in names]
    names += [f for f in Font.CJK_FALLBACK if f not in names]
    names.append("sans-serif")
    # QSS 里带空格的族名要引号,否则 `PingFang SC` 会被当成两个族
    return ", ".join(f'"{n}"' if " " in n else n for n in names)


#: 卡头左侧那道竖条的宽度(强调色)
ACCENT_BAR_W = 3
#: 侧边栏宽度
NAV_W = 168
#: 图表小图的标准尺寸(与 views.guiding.CHART_W/H 对齐由页面负责)
CHART_TILE_W = 236
CHART_TILE_H = 118


# ------------------------------------------------------------------ 当前调色板

class _Current:
    """当前生效的配色。

    **属性访问而不是重新绑定模块变量** —— 页面里 ``theme.C.ACCENT`` 与
    ``from ... import C`` 两种写法都要在切换红光模式后立刻生效。
    """

    def __init__(self) -> None:
        self._pal = NORMAL
        self._mode = MODE_NORMAL

    @property
    def mode(self) -> str:
        return self._mode

    def _set(self, mode: str) -> None:
        self._mode = mode
        self._pal = PALETTES[mode]

    def __getattr__(self, name: str):
        try:
            return getattr(object.__getattribute__(self, "_pal"), name)
        except AttributeError:
            raise AttributeError(_("主题里没有这个颜色: {name}").format(name=name)) from None


C = _Current()


class _QCache:
    """``theme.Q.ACCENT`` → :class:`QColor`。切模式时整体失效。"""

    def __init__(self) -> None:
        self._cache: dict[str, QColor] = {}

    def clear(self) -> None:
        self._cache.clear()

    def __getattr__(self, name: str) -> QColor:
        cache = object.__getattribute__(self, "_cache")
        hit = cache.get(name)
        if hit is None:
            hit = QColor(getattr(C, name))
            cache[name] = hit
        return hit


Q = _QCache()


def current_mode() -> str:
    return C.mode


def set_mode(mode: str) -> None:
    """切换配色。调用方负责重新 ``apply()`` 并让自绘控件 ``update()``。"""
    if mode not in PALETTES:
        raise ValueError(_("未知配色模式: {mode}").format(mode=mode))
    C._set(mode)
    Q.clear()


def toggle_mode() -> str:
    """切到**下一档**(白天 → 常规 → 红光 → 白天)。

    原来是 `RED if mode == NORMAL else NORMAL` 的两档写法 —— 加了白天档之后
    它会把人锁在常规/红光两档之间,白天档永远切不到,而且不报错。
    """
    at = MODES.index(C.mode) if C.mode in MODES else 0
    set_mode(MODES[(at + 1) % len(MODES)])
    return C.mode


# ------------------------------------------------------------------ 取色助手

def qcolor(hex_str: str) -> QColor:
    return QColor(hex_str)


def alpha(color: QColor, a: float) -> QColor:
    """同色不同透明度。``a`` 是 0~1。"""
    out = QColor(color)
    out.setAlphaF(max(0.0, min(1.0, a)))
    return out


def mix(a: QColor, b: QColor, t: float) -> QColor:
    """两色线性插值,``t=0`` 取 a。图表里做渐变/淡出用。"""
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    )


def screen_color(value) -> QColor:
    """任何来源的颜色 → 当前模式下真正该画的颜色。

    共享视图层(``views.skychart`` 的地平圈、``views.space`` 的 treemap 配色)
    产出的是**与主题无关的**色值 —— 那一层不知道也不该知道有红光模式。
    显示列表统一从这里过一道:常规模式是恒等,红光模式按亮度映射到强调色,
    于是"页面不写色值"和"红光模式真的红"这两条同时成立,而且只有一处实现。
    """
    col = value if isinstance(value, QColor) else QColor(value)
    if C.mode != MODE_RED:
        return col
    lum = (0.299 * col.redF() + 0.587 * col.greenF() + 0.114 * col.blueF())
    base = Q.ACCENT
    out = QColor(int(base.red() * lum), int(base.green() * lum),
                 int(base.blue() * lum))
    out.setAlpha(col.alpha())
    return out


#: 各种叫法 → 规范语义名。``views.*`` 那层用 ``good/warn/bad/dim``(设备页)
#: 与 ``ok/warn/error``(图元词表)两套,两套都认,免得每个页面自己去转。
#: 语义名 → 本主题的三档色。**共享层实际发出来的名字只有四个:
#: `ok` / `warn` / `err` / `info`**(`views/` 里 grep 得到),别的都是本地别名。
#:
#: 这里曾经有 `error` 却没有 `err` —— 于是 `tone_color("err")` 认不出、
#: 落回正文色,事件时间线上「自动居中·失败」那个标记是**近白色**,
#: 而绿的成功、琥珀的暂停都正常。**"哪一步出了事"那个色恰恰是唯一丢掉的。**
#: `tests/test_qt_tone_coverage.py` 现在按共享层的真实取值反查这张表。
_TONE_ALIAS = {
    "ok": "ok", "good": "ok", "success": "ok",
    "warn": "warn", "warning": "warn",
    "bad": "bad", "err": "bad", "error": "bad", "danger": "bad",
    "accent": "accent", "info": "accent",
    "dim": "dim", "muted": "dim", "faint": "faint",
    # 指向读数:RA 蓝 / DEC 红 / 时角紫 / 方位琥珀(与导星同源)
    "ra": "guide_ra", "dec": "guide_dec", "ha": "chart_c", "az": "chart_b",
}


def tone_name(tone: str | None) -> str:
    """规范化语义名;认不出返回空串(= 用默认前景色)。"""
    return _TONE_ALIAS.get((tone or "").lower(), "")


def tone_color(tone: str | None) -> QColor:
    """语义色名 → QColor。认不出返回正文色。"""
    return {
        "ok": Q.OK, "warn": Q.WARN, "bad": Q.BAD, "accent": Q.ACCENT,
        "dim": Q.TEXT_DIM, "faint": Q.TEXT_FAINT,
        "guide_ra": Q.GUIDE_RA, "guide_dec": Q.GUIDE_DEC,
        "chart_b": Q.CHART_B, "chart_c": Q.CHART_C,
    }.get(tone_name(tone), Q.TEXT)


def night_pair(idx: int) -> tuple[str, str]:
    """夜次色号 → (底色, 字色)。

    ``views.browser.night_chip`` 只给色号,配色由主题决定 —— 那边的
    ``night_palette_argb`` 是给浅色主题调的(淡底深字),贴到近黑卡片上会
    炸眼。同一份**语义**(同夜同色、邻夜不同色),两套主题各自表达。
    """
    pal = C.NIGHT
    return pal[idx % len(pal)]


def treemap_color(idx: int) -> QColor:
    pal = C.TREEMAP
    return QColor(pal[idx % len(pal)])


#: treemap 块在深色 / 浅色主题下的明度带(HSV 的 V)。深色档压低、浅色档抬高,
#: 两档都保证正文色(浅底深字 / 深底浅字)压在上面读得出来。
_TREEMAP_V = {MODE_NORMAL: (0.30, 0.52), MODE_LIGHT: (0.72, 0.90)}


def treemap_fill(rgb) -> QColor:
    """共享层 treemap 块色 → **当前主题**下的颜色。

    共享层(`astro_smb_app.views.space`)那套色是给**浅色**老 UI 调的:
    纯饱和的粉 / 橙 / 黄。直接搬到深色卡片上,一块粉就能把整张图毁掉 ——
    实测「log」目录就是一大片 `#FF9DA7`,和周围的深蓝格子完全不在一个世界里。

    这里**只借它的色相**,明度与饱和度按当前主题重新给:
    文件类型之间的区分还在(八种色相原样保留),而块本身落进主题的明度带。
    源色被 `shade()` 调过的明暗差映射到该带的区间里 —— 嵌套层级也还在。

    红光模式交给 :func:`screen_color`:与其它共享层色值同一条路,不另开一处。
    """
    src = rgb if isinstance(rgb, QColor) else QColor(*tuple(rgb)[-3:])
    h, s, v, _a = src.getHsvF()
    if h < 0:
        # 无色相(灰)的块:按明度在卡片底与强调边框之间取一档
        t = min(1.0, max(0.0, v))
        return screen_color(mix(Q.SURFACE, Q.BORDER_HI, t))
    lo, hi = _TREEMAP_V.get(C.mode, _TREEMAP_V[MODE_NORMAL])
    t = min(1.0, max(0.0, (v - 0.55) / 0.45))
    sat = s * (0.62 if C.mode == MODE_LIGHT else 0.92)
    out = QColor.fromHsvF(h, min(1.0, sat), lo + (hi - lo) * t)
    return screen_color(out)


def shade(color: QColor, depth: int) -> QColor:
    """treemap 逐层加深。深度每加一层压暗一档,层级才看得出来。"""
    k = max(0.35, 1.0 - 0.16 * max(0, depth))
    return QColor(int(color.red() * k), int(color.green() * k),
                  int(color.blue() * k))


# ------------------------------------------------------------------ QSS

def _combo_arrow_path() -> str:
    """生成当前模式色的下拉箭头 PNG,返回**文件 URL**。

    QSS 的 `image: url(...)` 只吃文件/资源系统路径,不吃内存图。箭头随
    主题色变(红光模式是红箭头),所以按 "尺寸+颜色" 缓存在 cache 目录,
    同色只写一次盘。写不出盘就返回空 —— QSS 拿到空 url 会退回不画,
    比拿一个旧颜色的箭头诚实。
    """
    import tempfile

    try:
        from astro_smb.paths import cache_root
        d = Path(cache_root()) / "qss"
        d.mkdir(parents=True, exist_ok=True)
        col = str(C.TEXT_DIM).lstrip("#").lower()
        f = d / f"combo-arrow-{col}.png"
        if not f.exists():
            img = QImage(10, 6, QImage.Format.Format_ARGB32)
            img.fill(0)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(str(C.TEXT_DIM)))
            p.drawPolygon(QPolygonF([QPointF(0.0, 0.5), QPointF(10.0, 0.5),
                                     QPointF(5.0, 5.5)]))
            p.end()
            img.save(str(f))
        return f.as_posix()
    except Exception:                    # noqa: BLE001 - 没盘就不画箭头
        return ""


def stylesheet() -> str:
    """整个应用的 QSS。**只有这里能写选择器。**

    **这一份不进翻译。** 它里面有中文**注释**,所以 i18n 的机械清扫把整份
    包进了 `_()` —— 后果有两层:词表里多出一条 9000 多字的"消息"(译者
    改一个字整个界面就坏),而且原来的多行 f-string 被压成了一行,
    没法读也没法改。样式表是代码不是文案。
    """
    c = C
    return f"""
* {{
    font-family: {ui_family()};
    font-size: {Font.BODY}px;
    outline: none;
}}
QWidget {{
    background: transparent;
    color: {c.TEXT};
}}
QMainWindow, #Root {{
    background: {c.BG};
}}
/* **对话框要自己的底色。** 上面那条 `QWidget {{ background: transparent }}`
   把它们也刷成透明了 —— 于是 `QMessageBox` 的正文是浅色字落在浅色系统底
   上,几乎看不见(独立验收 D7:"正文几乎与背景同色,只有按钮清楚")。
   顺带给正文一个明确的字色,别指望调色板兜底。 */
QDialog, QMessageBox {{
    background: {c.SURFACE};
}}
QMessageBox QLabel, QDialog QLabel {{
    color: {c.TEXT};
}}
#Sidebar {{
    background: {c.BG_ALT};
    border-right: 1px solid {c.BORDER};
}}
#PageArea {{
    background: {c.BG};
}}

/* ---------------------------------------------------------- 卡片 */
#Card {{
    background: {c.SURFACE};
    border: 1px solid {c.BORDER};
    border-radius: {Radius.CARD}px;
}}
#Card[flat="true"] {{
    background: {c.BG_ALT};
}}
/* 卡片的焦点环:**叠在卡片上的一层透明子控件**,不是给 `#Card` 加 border。
   改 border 的话 Tab 进卡内控件时整张卡的内边距会变 1px,里面的东西跟着抖 ——
   而卡片一屏能有五六张,那一下抖动整个页面都在动。
   这一层由 `widgets.Card` 在 focusIn/Out 时显示,鼠标事件穿透
   (`WA_TransparentForMouseEvents`),平时 `hide()`,不参与布局。 */
#FocusRing {{
    background: transparent;
    border: 2px solid {c.ACCENT};
    border-radius: {Radius.CARD}px;
}}
#CardHeaderBar {{
    background: {c.ACCENT};
    border-radius: 1px;
}}
#Inset {{
    background: {c.SURFACE_HI};
    border: 1px solid {c.BORDER};
    border-radius: {Radius.CTL}px;
}}
/* 事件时间线的卡片:比 #Inset 更轻(没有边框),因为一屏会并排十几张,
   每张都描边的话整列看起来像一堆输入框。 */
#TimelineCard {{
    background: {c.SURFACE_HI};
    border-radius: {Radius.CTL}px;
}}

/* ---------------------------------------------------------- 文字分级 */
QLabel[role="title"] {{
    font-size: {Font.H1}px;
    font-weight: 600;
    color: {c.TEXT};
}}
QLabel[role="pagetitle"] {{
    font-size: {Font.TITLE}px;
    font-weight: 600;
    color: {c.TEXT};
}}
QLabel[role="subtitle"] {{
    font-size: {Font.SMALL}px;
    color: {c.TEXT_DIM};
}}
QLabel[role="body"] {{
    font-size: {Font.BODY}px;
    color: {c.TEXT};
}}
/* 正文加重。事件时间线的条目标题、以及任何"这一行是主句"的地方用它 ——
   `title` 会大一号,在密排的卡片列里显得太吵。 */
QLabel[role="strong"] {{
    font-size: {Font.BODY}px;
    font-weight: 600;
    color: {c.TEXT};
}}
QLabel[role="dim"] {{
    font-size: {Font.BODY}px;
    color: {c.TEXT_DIM};
}}
QLabel[role="faint"] {{
    font-size: {Font.SMALL}px;
    color: {c.TEXT_FAINT};
}}
QLabel[role="metric"] {{
    font-size: {Font.METRIC}px;
    font-weight: 600;
    color: {c.TEXT};
}}
QLabel[role="clock"] {{
    /* 仪表盘头部的**主时钟** —— 用户验收:当前时间是这一页最重要的
     * "现在",要大、要用强调色,不是角落里的小字。32 = 4×8 栅格。 */
    font-family: {mono_family()};
    font-size: 32px;
    font-weight: 600;
    color: {c.ACCENT};
}}
QLabel[role="metric_accent"] {{
    font-size: {Font.METRIC}px;
    font-weight: 600;
    color: {c.ACCENT};
}}
QLabel[role="mono"] {{
    font-family: {mono_family()};
    font-size: {Font.SMALL}px;
    color: {c.TEXT};
}}
QLabel[role="group"] {{
    font-size: {Font.TINY}px;
    font-weight: 600;
    color: {c.TEXT_FAINT};
}}
QLabel[tone="ok"]    {{ color: {c.OK}; }}
QLabel[tone="warn"]  {{ color: {c.WARN}; }}
QLabel[tone="bad"]   {{ color: {c.BAD}; }}
QLabel[tone="accent"]{{ color: {c.ACCENT}; }}
QLabel[tone="guide_ra"]{{ color: {c.GUIDE_RA}; }}
QLabel[tone="guide_dec"]{{ color: {c.GUIDE_DEC}; }}
QLabel[tone="chart_b"]{{ color: {c.CHART_B}; }}
QLabel[tone="chart_c"]{{ color: {c.CHART_C}; }}

/* ---------------------------------------------------------- 状态胶囊 */
#Chip {{
    background: {c.SURFACE_HI};
    color: {c.TEXT_DIM};
    border: 1px solid {c.BORDER};
    border-radius: {Radius.CHIP}px;
    padding: 2px 9px;
    font-size: {Font.TINY}px;
}}
#Chip[tone="ok"]     {{ color: {c.OK};     border-color: {c.OK}; }}
#Chip[tone="warn"]   {{ color: {c.WARN};   border-color: {c.WARN}; }}
#Chip[tone="bad"]    {{ color: {c.BAD};    border-color: {c.BAD}; }}
#Chip[tone="accent"] {{ color: {c.ACCENT}; border-color: {c.ACCENT_DIM}; }}

/* ---------------------------------------------------------- 按钮 */
QPushButton {{
    background: {c.SURFACE_HI};
    color: {c.TEXT};
    border: 1px solid {c.BORDER_HI};
    border-radius: {Radius.CTL}px;
    padding: 2px 10px;
    min-height: {Metrics.CTL_H - 10}px;
    font-size: {Font.BODY}px;
}}
QPushButton:hover {{
    background: {c.BORDER};
    border-color: {c.ACCENT_DIM};
}}
QPushButton:pressed {{
    background: {c.ACCENT_SOFT};
    border-color: {c.ACCENT_DIM};
}}
/* ---------------------------------------------------------- 焦点环
   **按钮、下拉、输入框共用这一枚环**:2px 实心 `ACCENT`,比原来的 1px 描边
   在余光里就能认出(1px 在深底上几乎等于没有)。视觉同学原本要的是
   「2px 橙环 + 1px 深色外环」的双色环,**Qt QSS 做不出来** ——
   每个控件只有**一条** `border`,而 `outline` 这条通路实测在声明了
   `padding` / `min-height` 之后就不再绘制(这两个属性真实控件一定会有,
   我逐个控件抓过边缘像素色带才确认)。要双色只能给每个控件写子类自绘
   `paintEvent`,或者用 `margin` 内缩(那会把控件自己的底色一起缩进去,
   看起来像按钮变小了)。所以这里落成单色 2px,并把 `padding` 各减 1px
   **抵掉多出来的 1px 描边** —— 否则 Tab 过去时控件里的字会往里跳 1px,
   整行像抖了一下。

   焦点=描边、悬停=底色、选中=底色+左侧竖条(见 `#NavItem`),三者不撞。 */
QPushButton:focus {{
    border: 2px solid {c.ACCENT};
    padding: 3px 11px;
}}
/* **primary 的底本来就是 ACCENT**,橙环压在橙底上等于没画。这一档改用近黑的
   内环(8.62:1),键盘用户在最关键那颗按钮上仍然看得见焦点。 */
QPushButton[kind="primary"]:focus {{
    border-color: {c.ON_ACCENT};
}}
QPushButton:disabled {{
    color: {c.TEXT_FAINT};
    border-color: {c.BORDER};
    background: {c.SURFACE};
}}
QPushButton[kind="primary"] {{
    background: {c.ACCENT};
    color: {c.ON_ACCENT};
    border-color: {c.ACCENT};
    font-weight: 600;
}}
QPushButton[kind="primary"]:hover {{
    background: {c.ACCENT_DIM};
    color: {c.TEXT};
    border-color: {c.ACCENT_DIM};
}}
QPushButton[kind="primary"]:pressed {{
    background: {c.ACCENT_DIM};
    color: {c.ON_ACCENT};
}}
QPushButton[kind="danger"] {{
    color: {c.BAD};
    border-color: {c.BAD};
}}
QPushButton[kind="ghost"] {{
    background: transparent;
    border-color: transparent;
    color: {c.TEXT_DIM};
}}
QPushButton[kind="ghost"]:hover {{
    color: {c.TEXT};
    background: {c.SURFACE_HI};
}}

/* ---------------------------------------------------------- 导航 */
#NavItem {{
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    border-radius: {Radius.CTL}px;
    color: {c.TEXT_DIM};
    padding: 6px 10px 6px 5px;
    text-align: left;
    font-size: {Font.H2}px;
}}
#NavItem:hover {{
    background: {c.SURFACE};
    color: {c.TEXT};
}}
/* 选中项 = 左侧一道强调竖条 + 淡色底 + 强调色字。只靠底色的话,在深色底上
   "当前在哪一页"要凑近看;竖条在余光里就能认出来。 */
#NavItem[active="true"] {{
    background: {c.ACCENT_SOFT};
    border-left: 3px solid {c.ACCENT};
    color: {c.ACCENT};
    font-weight: 600;
}}
#NavItem[active="true"]:hover {{
    background: {c.ACCENT_SOFT};
    color: {c.ACCENT};
}}
#NavGroup {{
    color: {c.TEXT_FAINT};
    font-size: {Font.TINY}px;
    font-weight: 600;
}}
#AppName {{
    color: {c.TEXT};
    font-size: {Font.H1}px;
    font-weight: 600;
}}
#AppMark {{
    color: {c.ACCENT};
    font-size: {Font.TITLE}px;
}}

/* ---------------------------------------------------------- 输入 */
/* **输入类控件统一成"下沉"的观感**:底色比卡片更深一档 + 一圈描边。
   以前下拉是 `SURFACE_HI`(比卡片亮)、输入框是 `BG_ALT`(比卡片暗),
   并排放时像两个不同年代的控件(browse 页的搜索框与排序下拉就是这样)。 */
QLineEdit {{
    background: {c.BG_ALT};
    border: 1px solid {c.BORDER_HI};
    border-radius: {Radius.CTL}px;
    padding: 4px 9px;
    min-height: {Metrics.CTL_H - 10}px;
    color: {c.TEXT};
    /* **选中底用 `ACCENT_SOFT`,不用 `ACCENT_DIM`。**
       原来是 `ACCENT_DIM` —— 于是那个色同时背两条判据:当描边要 ≥3:1、
       当选中底又要让 `TEXT` 读得出来(≥4.5:1)。解出来的窗口是
       [3.00, 3.09],极窄,改一次 `TEXT` 或 `SURFACE` 就会静默跌破。
       改成跟表格选中行同一套(`ACCENT_SOFT` + `TEXT`,13.59:1),
       `ACCENT_DIM` 就只剩"悬停描边"一个职责。 */
    selection-background-color: {c.ACCENT_SOFT};
    selection-color: {c.TEXT};
}}
QLineEdit:hover {{
    border-color: {c.BORDER_HI};
}}
/* 与 `QPushButton:focus` 同一枚环(2px ACCENT),`padding` 各减 1px 抵掉
   多出来的描边 —— 三个控件在 Tab 链上是连续的,环必须长得一样。 */
QLineEdit:focus {{
    border: 2px solid {c.ACCENT};
    padding: 3px 8px;
    background: {c.SURFACE};
}}
QComboBox {{
    background: {c.BG_ALT};
    border: 1px solid {c.BORDER_HI};
    border-radius: {Radius.CTL}px;
    padding: 4px 9px;
    color: {c.TEXT};
    min-height: {Metrics.CTL_H - 10}px;
}}
QComboBox:hover {{ border-color: {c.ACCENT_DIM}; }}
QComboBox:focus {{
    border: 2px solid {c.ACCENT};
    padding: 3px 8px;
}}
QComboBox:on {{ border-color: {c.ACCENT}; background: {c.SURFACE}; }}
/* 原生下拉按钮是一个不随圆角走的方块(用户验收:方形的很扎眼)。
   ::drop-down 收窄 + 透明;箭头用**主题色 PNG**(cache 里按颜色生成一次)
   画出来 —— 纯 QSS 三角 Qt 画成实心方块(见 test_scan_subnet_picker 的
   教训),图片资源是唯一既像箭头又跟主题的路。 */
QComboBox::drop-down {{
    border: none;
    width: 18px;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url({_combo_arrow_path()});
    width: 10px;
    height: 6px;
}}
/* **不给 `::drop-down` / `::down-arrow` 写样式。**
   一旦写了,Qt 就不再画原生箭头 —— 而原来这里恰好只写了
   `border: none; width: 18px`,补都没补一个。结果是**全项目每一个下拉都
   长得跟普通输入框一模一样**,用户根本不知道它能点开(扫描页那个可编辑的
   尤其致命:它既能选也能填,而看上去只能填)。

   试过纯 QSS 画三角(宽高 0 + 三条边框)—— Qt 不吃这一套,画出来是个
   实心小方块,比没有更糟。要自绘就得带一个图片资产,而为一个箭头往包里
   塞文件不值。让 Qt 按平台画它自己的箭头,是这里最省事也最合规矩的解。 */
/* **一旦给控件写了颜色,Qt 就不再自动做置灰。**
   于是 `setEnabled(False)` 只挡住输入,看上去和能用的一模一样 ——
   导星页选中校准行时"窗口"下拉与位置滑杆确实失效了,而屏幕上
   零提示(独立验收逐像素比对:两张截图差异为 0)。
   `QPushButton` 早就有 `:disabled`,这几个漏了,一起补上。 */
QComboBox:disabled {{
    color: {c.TEXT_FAINT};
    background: {c.SURFACE};
    border-color: {c.BORDER};
}}
QComboBox QAbstractItemView {{
    background: {c.SURFACE};
    border: 1px solid {c.BORDER_HI};
    color: {c.TEXT};
    selection-background-color: {c.ACCENT_SOFT};
    selection-color: {c.ACCENT};
    outline: none;
}}
QLineEdit:disabled {{
    color: {c.TEXT_FAINT};
    background: {c.SURFACE};
    border-color: {c.BORDER};
}}
QCheckBox {{ color: {c.TEXT_DIM}; spacing: 6px; }}
QCheckBox:disabled {{ color: {c.TEXT_FAINT}; }}
QCheckBox::indicator:disabled {{ border-color: {c.BORDER}; }}
QCheckBox::indicator {{
    width: 13px; height: 13px;
    border: 1px solid {c.BORDER_HI};
    border-radius: 3px;
    background: {c.BG_ALT};
}}
QCheckBox::indicator:checked {{
    background: {c.ACCENT};
    border-color: {c.ACCENT};
}}

/* ---------------------------------------------------------- 表 */
QTableView, QTreeView {{
    background: {c.SURFACE};
    alternate-background-color: {c.SURFACE};
    border: 1px solid {c.BORDER};
    border-radius: {Radius.CARD}px;
    gridline-color: transparent;
    color: {c.TEXT};
    selection-background-color: {c.ACCENT_SOFT};
    selection-color: {c.TEXT};
}}
QTableView::item {{ padding: 2px 6px; border: none; }}
QTableView::item:selected {{
    background: {c.ACCENT_SOFT};
    color: {c.TEXT};
}}
/* 行悬停。密排的文件列表里,"鼠标停在哪一行"是唯一的定位依据;没有它,
   点错行只能怪手抖。选中态优先级更高,所以这里只做很轻的一档底色。 */
QTableView::item:hover {{
    background: {c.SURFACE_HI};
}}
QTableView::item:selected:hover {{
    background: {c.ACCENT_SOFT};
}}
QHeaderView::section {{
    background: {c.BG_ALT};
    color: {c.TEXT_FAINT};
    border: none;
    border-bottom: 1px solid {c.BORDER};
    padding: 5px 6px;
    font-size: {Font.TINY}px;
    font-weight: 600;
    letter-spacing: 1px;
}}
/* 原生底部状态栏:细分隔线 + 弱化文字,常驻不抢眼 */
QStatusBar {{
    background: {c.BG_ALT};
    color: {c.TEXT_DIM};
    border-top: 1px solid {c.BORDER};
    font-size: {Font.SMALL}px;
}}
QStatusBar QLabel {{
    color: {c.TEXT_DIM};
    padding: 0 8px;
}}
QStatusBar::item {{
    border: none;
}}

QTableCornerButton::section {{ background: {c.BG_ALT}; border: none; }}
QListWidget {{
    background: {c.SURFACE};
    border: 1px solid {c.BORDER};
    border-radius: {Radius.CARD}px;
    color: {c.TEXT};
    outline: none;
}}
QListWidget::item {{ padding: 5px 8px; border-radius: {Radius.CTL}px; }}
QListWidget::item:selected {{
    background: {c.ACCENT_SOFT};
    color: {c.ACCENT};
}}
QListWidget::item:hover {{ background: {c.SURFACE_HI}; }}

/* ---------------------------------------------------------- 滚动条 */
/* 10px 宽、两端留 2px 的"浮动"把手 —— 贴着边画的那种会跟卡片描边粘成一条,
   看起来像卡片被切掉了一块。 */
QScrollBar:vertical {{
    background: transparent; width: 10px; margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {c.BORDER_HI}; border-radius: 3px; min-height: 28px;
    margin: 0 2px;
}}
QScrollBar::handle:vertical:hover {{ background: {c.ACCENT_DIM}; }}
QScrollBar:horizontal {{
    background: transparent; height: 10px; margin: 0 2px;
}}
QScrollBar::handle:horizontal {{
    background: {c.BORDER_HI}; border-radius: 3px; min-width: 28px;
    margin: 2px 0;
}}
QScrollBar::handle:horizontal:hover {{ background: {c.ACCENT_DIM}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollArea {{ border: none; background: transparent; }}

/* ---------------------------------------------------------- 进度 */
QProgressBar {{
    background: {c.BG_ALT};
    border: none;
    border-radius: {Radius.BAR}px;
    height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {c.ACCENT};
    border-radius: {Radius.BAR}px;
}}

/* ---------------------------------------------------------- 其它 */
QSplitter::handle {{ background: {c.BORDER}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QToolTip {{
    background: {c.SURFACE_HI};
    color: {c.TEXT};
    border: 1px solid {c.BORDER_HI};
    border-radius: {Radius.CTL}px;
    padding: 5px 8px;
}}
QSlider {{ min-height: 18px; }}
QSlider::groove:horizontal {{
    height: 2px; background: {c.BORDER_HI}; border-radius: 1px;
}}
QSlider::sub-page:horizontal {{ background: {c.ACCENT}; border-radius: 1px; }}
QSlider::handle:horizontal {{
    background: {c.TEXT}; width: 10px; height: 10px; margin: -5px 0;
    border: 2px solid {c.SURFACE}; border-radius: 6px;
}}
QSlider::handle:horizontal:hover {{ background: {c.ACCENT}; }}
QSlider::sub-page:horizontal:disabled {{ background: {c.BORDER_HI}; }}
QSlider::handle:horizontal:disabled {{ background: {c.TEXT_FAINT}; }}
QSlider::groove:horizontal:disabled {{ background: {c.BORDER}; }}
#Divider {{
    background: {c.BORDER};
}}
QMenu {{
    background: {c.SURFACE};
    border: 1px solid {c.BORDER_HI};
    border-radius: {Radius.CTL}px;
    color: {c.TEXT};
    padding: 4px;
}}
QMenu::item {{
    padding: 5px 18px 5px 12px;
    border-radius: {Radius.BAR}px;
}}
QMenu::item:selected {{ background: {c.ACCENT_SOFT}; color: {c.ACCENT}; }}
QMenu::separator {{
    height: 1px; background: {c.BORDER}; margin: 4px 6px;
}}
"""


def apply(app) -> None:
    """把当前配色刷到 QApplication 上。"""
    app.setStyleSheet(stylesheet())


def palette_keys() -> list[str]:
    """两套调色板都必须有的字段名 —— 给门禁用。"""
    return [f.name for f in fields(Palette)]
