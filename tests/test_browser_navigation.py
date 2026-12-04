"""浏览页:返回上一级、面包屑、快捷键与预览竞态。

用户报的两条:

* 「文件管理时会有窗口弹出,很干扰我」—— 普通浏览(刷新/选中/切换共享/
  双击进出)不许有任何对话框;
* 「文件不能快速返回上一级」——「上一级」按钮在根目录要真的禁用,
  并且补上 Backspace / Alt+Up 与可点的面包屑。

这里全部**真建页面、真调槽**(用假外壳,不连网络),不靠源码字符串断言。
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, Signal  # noqa: E402
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog,  # noqa: E402
                               QMessageBox, QPushButton)


@pytest.fixture(scope="module")
def qt_app():
    from astro_smb_qt import theme

    inst = QApplication.instance() or QApplication([])
    theme.apply(inst)
    return inst


class FakeShell(QObject):
    """够浏览器页跑起来的最小外壳。"""

    connected = Signal(list)
    theme_changed = Signal(str)
    logs_ready = Signal()

    def __init__(self):
        super().__init__()
        self.client_factory = None
        self.conn = {"host": ""}
        self.preview = None
        self.logstore = SimpleNamespace(data=None)
        self.notices: list[tuple[str, str]] = []
        self.selected_page = ""
        self.opened_fits: list[tuple[str, str]] = []

    def notice(self, text: str, tone: str = "warn") -> None:
        self.notices.append((text, tone))

    def select_page(self, tag: str) -> None:
        self.selected_page = tag

    def open_fits(self, share: str, path: str) -> None:
        self.opened_fits.append((share, path))

    def page(self, tag: str):
        return None


class FakePreview:
    def __init__(self):
        self.requests: list[tuple[int, object, bool]] = []

    def request(self, token, entry, want_full: bool = False) -> None:
        self.requests.append((token, entry, want_full))


@pytest.fixture
def page(qt_app):
    from astro_smb_qt.pages.browser import BrowserPage

    page = BrowserPage(FakeShell())
    yield page
    page.deleteLater()


def entry(path: str, *, is_dir: bool = False, share: str = "EMMC Images"):
    item = SimpleNamespace(
        share=share, path=path, name=path.rsplit("\\", 1)[-1],
        is_dir=is_dir, size=1024, mtime=0.0, ctime=0.0, atime=0.0,
        attributes=0)
    item.attr_text = lambda: "------"
    return item


class TestUpButtonState:
    def test_disabled_before_anything_is_open(self, page):
        assert not page.up_btn.isEnabled(), (
            "启动时「上一级」是可点的 —— 点了什么都不会发生")

    def test_disabled_at_the_share_root(self, page):
        page.open_path("EMMC Images", "")
        assert not page.up_btn.isEnabled(), (
            "共享根目录下「上一级」还亮着;它不是只在外观上应当禁用")

    def test_enabled_in_a_subdirectory(self, page):
        page.open_path("EMMC Images", "Plan\\Light")
        assert page.up_btn.isEnabled()

    def test_clicking_it_goes_to_the_parent(self, page):
        page.open_path("EMMC Images", "Plan\\Light\\M 8")
        page.up_btn.click()
        assert page.path == "Plan\\Light"
        page.up_btn.click()
        assert page.path == "Plan"
        page.up_btn.click()
        assert page.path == ""
        assert not page.up_btn.isEnabled()


class TestCrumbNavigation:
    def test_segments_are_buttons(self, page):
        page.open_path("EMMC Images", "Plan\\Light\\M 8")
        labels = [b.text() for b in page.crumb.findChildren(QPushButton)]
        for want in ("EMMC Images", "Plan", "Light", "M 8"):
            assert want in labels, f"面包屑里没有可点的「{want}」:{labels}"

    def test_click_a_middle_segment_jumps_straight_there(self, page):
        page.open_path("EMMC Images", "Plan\\Light\\M 8")
        buttons = {b.text(): b for b in page.crumb.findChildren(QPushButton)}
        buttons["Light"].click()
        assert page.path == "Plan\\Light", "点一级面包屑没有直接跳到那一级"

    def test_click_the_share_segment_returns_to_root(self, page):
        page.open_path("EMMC Images", "Plan\\Light\\M 8")
        buttons = {b.text(): b for b in page.crumb.findChildren(QPushButton)}
        buttons["EMMC Images"].click()
        assert page.path == ""
        assert not page.up_btn.isEnabled()


class TestKeyboardShortcuts:
    def test_both_shortcuts_are_registered(self, page):
        seqs = {s.key().toString() for s in page._nav_shortcuts}
        assert "Backspace" in seqs, f"没有 Backspace 快捷键:{seqs}"
        assert "Alt+Up" in seqs, f"没有 Alt+Up 快捷键:{seqs}"

    def test_backspace_is_off_while_the_search_box_has_focus(self, page):
        """**停用而不是在槽里 return** —— 否则退格被快捷键吃掉,字也删不掉。"""
        page._on_focus_changed(None, page.search_box)
        assert not page._backspace_sc.isEnabled()

    def test_backspace_is_on_again_for_the_table(self, page):
        page._on_focus_changed(None, page.search_box)
        page._on_focus_changed(None, page.table)
        assert page._backspace_sc.isEnabled()

    def test_shortcut_does_not_navigate_while_editing_text(self, page):
        page.open_path("EMMC Images", "Plan\\Light")
        page.search_box.setFocus()
        page._on_focus_changed(None, page.search_box)
        page._shortcut_up()
        assert page.path == "Plan\\Light", "搜索框里按退格会把目录切走"

    def test_shortcut_navigates_from_the_table(self, page):
        page.open_path("EMMC Images", "Plan\\Light")
        page._on_focus_changed(None, page.table)
        page._shortcut_up()
        assert page.path == "Plan"

    def test_alt_up_is_never_disabled_by_text_focus(self, page):
        page._on_focus_changed(None, page.search_box)
        assert page._up_sc.isEnabled(), (
            "Alt+Up 不是文本编辑按键,不该跟着搜索框一起关掉")

    def test_alt_up_still_navigates_from_the_search_box(self, page):
        page.open_path("EMMC Images", "Plan\\Light")
        page._on_focus_changed(None, page.search_box)
        page._shortcut_alt_up()
        assert page.path == "Plan"


class TestActivation:
    def test_double_click_directory_enters_it(self, page):
        page.entries = [entry("Plan", is_dir=True)]
        page._on_activate("Plan")
        assert page.path == "Plan"

    def test_double_click_fits_opens_the_viewer(self, page):
        item = entry("Plan\\Light\\a.fit")
        page.entries = [item]
        page._on_activate(item.path)
        assert page.shell.opened_fits == [("EMMC Images", item.path)]


class TestNoModalsWhileBrowsing:
    """普通浏览/选择/预览/刷新/切换共享,一个对话框都不许开。"""

    def _forbid_dialogs(self, monkeypatch):
        def boom(*_a, **_k):
            raise AssertionError("普通浏览路径弹出了模态对话框")

        monkeypatch.setattr(QFileDialog, "getExistingDirectory", boom)
        monkeypatch.setattr(QFileDialog, "getOpenFileNames", boom)
        monkeypatch.setattr(QMessageBox, "exec", boom)
        monkeypatch.setattr(QDialog, "exec", boom)

    def test_refresh_selection_and_share_switch_open_nothing(
            self, page, monkeypatch):
        self._forbid_dialogs(monkeypatch)
        page.shell.preview = FakePreview()
        page.entries = [entry("a.fit"), entry("Plan", is_dir=True)]
        page.open_path("EMMC Images", "")
        page._on_share_pick("EMMC Images")
        page._on_pick("a.fit")
        page._on_activate("Plan")
        page.reload()
        assert page.shell.selected_page == "", (
            "普通浏览把页面切走了 —— 那会让人以为误触了别的功能")

    def test_browsing_does_not_raise_banner_notices(self, page):
        page.open_path("EMMC Images", "Plan")
        page._on_share_pick("EMMC Images")
        assert page.shell.notices == [], (
            "列目录/切共享时弹了提示条 —— 用户报的'窗口弹出'就是这类干扰")


class TestPreviewDoesNotCrossSelections:
    def test_loading_hint_is_shown_before_the_result_arrives(self, page):
        page.entries = [entry("a.fit")]
        page.shell.preview = FakePreview()
        page._on_pick("a.fit")
        assert page._last_detail.get("preview_loading") is True, (
            "预览还在路上时详情面板没有任何反馈")

    def test_stale_result_cannot_overwrite_the_new_selection(self, page):
        first, second = entry("a.fit"), entry("b.fit")
        page.entries = [first, second]
        page.shell.preview = FakePreview()

        page._on_pick("a.fit")
        stale_token = page._token
        page._on_pick("b.fit")
        fresh_token = page._token
        assert fresh_token != stale_token

        page._on_preview(SimpleNamespace(
            token=stale_token, image_size=None, fits=None, thumb_path=None,
            text="", thumb_source="", error="", can_load_full=False))
        assert page._last_detail["name"] == "b.fit", (
            "旧预览的结果把新选中的详情覆盖了")
        assert page._last_detail.get("preview_loading") is True

        page._on_preview(SimpleNamespace(
            token=fresh_token, image_size=(6248, 4176), fits=None,
            thumb_path=None, text="", thumb_source="", error="",
            can_load_full=False))
        assert page._last_detail["name"] == "b.fit"
        assert not page._last_detail.get("preview_loading"), (
            "结果回来了'正在载入预览'还挂着")


class TestScrollLikeNavigationDoesNotUseModals:
    """切换共享永远回共享根 —— 同时不许弹任何确认框。"""

    def test_share_click_goes_home_without_a_dialog(self, page, monkeypatch):
        def boom(*_a, **_k):
            raise AssertionError("切换共享弹了对话框")

        monkeypatch.setattr(QMessageBox, "exec", boom)
        page.open_path("EMMC Images", "Plan\\Light\\M 8")
        page._on_share_pick("EMMC Images")
        assert page.path == ""


class TestListFailureIsInlineOnly:
    """列目录失败只走内联状态行 —— 横幅/对话框一个都不许有。

    设备一卡,失败就落在**导航路径**上:每进出一次目录弹一条要手动点掉的
    提示,就是用户报的"文件管理时会有窗口弹出,很干扰我"。
    """

    def test_failed_listdir_shows_no_banner_and_no_modal(
            self, page, monkeypatch):
        def boom(*_a, **_k):
            raise AssertionError("列目录失败弹了模态对话框")

        monkeypatch.setattr(QMessageBox, "exec", boom)
        monkeypatch.setattr(QDialog, "exec", boom)
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", boom)
        monkeypatch.setattr(QFileDialog, "getOpenFileNames", boom)

        def sync_run(_fn, **kw):
            kw["on_error"](OSError("设备掉线"))

        page.shell.client_factory = lambda: None      # 非 None 才会真的去列
        page.bg.run = sync_run
        page.open_path("EMMC Images", "Plan")
        assert page.shell.notices == [], (
            "列目录失败弹了横幅 —— 导航路径上不许有任何弹出的东西")
        assert "失败" in page.status_label.text(), (
            "内联状态行也没写 —— 错误被完全吞掉了")


def _hdr():
    """一张够关键卡片网格用的 FITS 头。"""
    from astro_smb.fitshdr import FitsHeader

    h = FitsHeader()
    for k, v in (("OBJECT", "M 8"), ("RA", "246.7125"), ("DEC", "-24.515556"),
                 ("EXPTIME", "300.0"), ("FILTER", "L"), ("GAIN", "100"),
                 ("CCD-TEMP", "-10.0"), ("DATE-OBS", "2026-07-24T20:11:07"),
                 ("INSTRUME", "ZWO ASI2600MC Pro"), ("TELESCOP", "ASKAR 107")):
        h.cards[k] = v
        h.order.append((k, v, ""))
    return h


class TestKeyHeaderCards:
    """详情面板的「关键卡片」网格:挑十个最常看的头卡摊开,不等完整头对话框。"""

    def test_key_cards_present_in_order(self):
        from astro_smb_qt.pages.browser import _header_cards

        got = _header_cards(_hdr())
        keys = [k for k, _v in got]
        assert keys[0] == "OBJECT" and keys[-1] == "TELESCOP"
        for want in ("RA", "DEC", "EXPTIME", "FILTER", "GAIN", "CCD-TEMP",
                     "DATE-OBS", "INSTRUME"):
            assert want in keys, f"关键卡片里没有 {want}"

    def test_values_are_formatted(self):
        from astro_smb_qt.pages.browser import _header_cards

        got = dict(_header_cards(_hdr()))
        assert got["EXPTIME"] == "300s", got
        assert got["CCD-TEMP"] == "-10.0℃", got
        assert got["RA"] != "246.7125", "RA 还是原始度数 —— 没走 format_ra"

    def test_no_header_no_cards(self):
        from astro_smb.fitshdr import FitsHeader

        from astro_smb_qt.pages.browser import _header_cards

        assert _header_cards(None) == []
        assert _header_cards(FitsHeader()) == []

    def test_pick_renders_the_grid(self, page):
        from astro_smb_qt import widgets as W

        page.entries = [entry(r"Plan\Light\a.fit")]
        page._hdr_objs[r"Plan\Light\a.fit"] = _hdr()
        page._on_pick(r"Plan\Light\a.fit")
        assert page._last_detail.get("header_cards"), "模型里没有关键卡片"
        assert page.detail_scroll.findChildren(W.VStat), (
            "关键卡片算了却没画成网格")


class TestStretchedPreviewStats:
    """拉伸预览的显示统计:背景 ADU / 噪声 / 饱和 / 星点 / FWHM。"""

    KEY = r"Plan\Light\a.fit"

    def _stats(self):
        return {"bg": 512.4, "noise": 9.8, "sat": 0.0012, "n": 23,
                "fwhm": 3.24}

    def test_stats_render_with_the_detail(self, page):
        page.entries = [entry(self.KEY)]
        page._stats = self._stats()
        page._stats_key = self.KEY
        page._on_pick(self.KEY)
        rows = dict(page._last_detail["stat_rows"])
        assert rows, "统计在手,详情里却一组都没有"
        assert "512" in rows["背景 ADU"]
        assert rows["星点(中心视场)"] == "23"
        assert rows["FWHM"] == "3.24px"

    def test_stats_do_not_survive_a_selection_change(self, page):
        first, second = entry("a.fit"), entry("b.fit")
        page.entries = [first, second]
        page._stats = self._stats()
        page._stats_key = "a.fit"
        page._on_pick("b.fit")
        assert page._last_detail["stat_rows"] == [], (
            "a.fit 的统计被画到了 b.fit 的详情上")

    def test_late_stats_for_another_file_are_dropped(self, page):
        page.entries = [entry("a.fit"), entry("b.fit")]
        page._on_pick("a.fit")
        page._stats_pending = "a.fit"
        page._on_pick("b.fit")
        page._apply_image_stats(self._stats())
        assert page._stats is None, (
            "换选之后回来的统计挂到了新选中的文件上")

    def test_preview_result_triggers_nothing_without_a_connection(self, page):
        page.entries = [entry(self.KEY)]
        page.shell.preview = FakePreview()
        page._on_pick(self.KEY)
        page._on_preview(SimpleNamespace(
            token=page._token, image_size=(6248, 4176), fits=None,
            thumb_path=None, text="", thumb_source="", error="",
            can_load_full=False))
        assert page.shell.notices == [], "统计准备路径不许冒提示"
