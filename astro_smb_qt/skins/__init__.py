"""可选皮肤(opt-in)。

**默认一行都不生效。** 只有显式 ``--skin powertoys``(或环境变量
``ASTRO_SMB_QT_SKIN=powertoys``)才会被 :func:`install` 装上去。

为什么单独开一层皮肤、而不是把 PowerToys 那套值直接写进 ``theme.py``:

* 这套界面本来就有三档配色,其中**红光档是天文刚需**(夜间不破坏暗适应),
  PowerToys 的设计语言里没有对应物 —— 抄过去只会把暗适应毁掉;
* 皮肤只改 token(颜色 / 圆角 / 间距 / 字号),不碰任何选择器。``theme.py``
  那条"页面上不许出现字面色值"的规矩因此仍然成立,换皮肤也不会有一页漏掉。
"""
from __future__ import annotations

from astro_smb_qt.skins import powertoys

#: 名字 → 模块。``None`` 表示"原样"。键同时也是命令行 ``--skin`` 的取值。
SKINS = {"default": None, powertoys.NAME: powertoys}

NAMES = tuple(SKINS)


def install(name: str) -> bool:
    """装一套皮肤。返回是否真的装上了(``default`` 返回 False)。

    必须在 ``theme.set_mode()`` / ``theme.apply()`` **之前**调用 ——
    皮肤改的是 ``theme.PALETTES`` 与几个度量类,而 QSS 是在 ``apply()``
    那一刻才按当前值拼出来的。
    """
    module = SKINS.get(name)
    if module is None:
        return False
    module.apply()
    return True
