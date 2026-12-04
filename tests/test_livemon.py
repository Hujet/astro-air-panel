"""livemon(实时日志尾读)的解析契约。

样例一律内嵌:**尾读的输入就是"从文件中间开始的残片"**,那是这个模块
唯一的存在理由,测试必须直接喂残片,不能用"完整日志"糊弄过去。
"""
from __future__ import annotations

from astro_smb.autorunlog import parse_autorun_log
from astro_smb_app import livemon

PHD2_HEAD = """PHD2 version , Log version 2.5. Log enabled at 2026-07-29 22:27:20
Guiding Begins at 2026-07-29 22:27:20
Equipment Profile = ASIAIR
Camera = guide, gain = 50, full size = 1280 x 960
Mount = ASIAIR, xAngle = 0.0, xRate = 10.0, yAngle = 90.0, yRate = 10.0
Dec = -20.7 deg, Hour angle = 1.50 hr, Pier side = West, Alt = 60.0
Pixel scale = 2.00 arc-sec/px, Binning = 1, Focal length = 400 mm
Frame,Time,mount,dx,dy,RARawDistance,DECRawDistance,RAGuideDistance,DECGuideDistance,RADuration,RADirection,DECDuration,DECDirection,XStep,YStep,StarMass,SNR,ErrorCode
"""

PHD2_TAIL = """1,1.500,"Mount",0.000,0.220,0.000,0.220,0.000,0.220,120,E,80,N,,,3500,22.5,0
2,3.000,"Mount",0.043,0.219,0.043,0.219,0.043,0.219,120,E,80,N,,,3500,22.5,0
3,4.500,"Mount",0.085,0.216,0.085,0.216,0.085,0.216,120,E,80,N,,,3500,0.0,1
4,6.000,"Mount",0.125,0.212,0.125,0.212,0.125,0.212,120,E,80,N,,,3500,22.5,0
5,7.500,"Mount",0.162,0.206,0.162,0.206,0.162,0.206,120,E,80,N,,,3500,0.0,0
"""

AUTORUN_TEXT = """Log enabled at 2026/07/29 22:24:14
2026/07/29 22:24:14 Plan 1 Start
2026/07/29 22:24:14 [Autorun|Begin] NGC 7293 Start
2026/07/29 22:24:15 Mount slews to target position: RA:22h31m5s DEC:-20°41'59"
2026/07/29 22:24:15 [AutoCenter|Begin] Auto-Center 1#
2026/07/29 22:24:26 Solve succeeded: RA:22h31m4s DEC:-20°41'53" Angle = 1.076, Star number = 28
2026/07/29 22:24:26 [AutoCenter|End] The target is centered
2026/07/29 22:24:30 [AutoFocus|Begin] Auto-Focus 1#
2026/07/29 22:24:50 Auto focus succeeded, the focused position is 12925
2026/07/29 22:24:50 [AutoFocus|End] Auto focus succeeded
2026/07/29 22:27:41 Shooting 3 light frames, exposure 60.0s Bin1
2026/07/29 22:28:41 Exposure 60.0s image 1#
2026/07/29 22:29:42 Exposure 60.0s image 2#
2026/07/29 22:30:43 Exposure 60.0s image 3#
2026/07/29 22:30:44 [Autorun|End] Autorun Finished
2026/07/29 22:30:45 Plan 1 Finished
Log disabled at 2026/07/29 22:30:45
"""


class TestGuideTail:
    def test_tail_alone_yields_frames_without_head(self):
        # 段头全在窗口之外:帧照常解析,元数据只能是空 —— 这不是缺陷,
        # 是"没有就说——"的纪律
        t = livemon.parse_guide_tail(PHD2_TAIL)
        assert len(t.frames) == 5
        assert t.pixel_scale is None
        assert t.unit == "px"

    def test_head_supplies_metadata_tail_supplies_frames(self):
        t = livemon.parse_guide_tail(PHD2_TAIL, PHD2_HEAD)
        assert t.pixel_scale == 2.0
        assert t.guide_gain == 50
        assert t.x_rate == 10.0 and t.y_rate == 10.0
        assert t.dec_deg == -20.7
        assert t.hour_angle_hr == 1.5
        assert t.pier_side == "West"
        assert t.begins is not None
        assert t.unit == "arcsec"

    def test_dec_line_without_units_still_parses(self):
        # ASIAIR 的 PHD2 行带单位,demo/合成行可能没有 —— 两者都要认
        t = livemon.parse_guide_tail(
            "Dec = -20.7, Hour angle = 1.50, Pier side = East\n")
        assert t.dec_deg == -20.7
        assert t.pier_side == "East"

    def test_lost_frames_are_flagged_and_excluded_from_rms(self):
        t = livemon.parse_guide_tail(PHD2_TAIL)
        lost = [f for f in t.frames if f.lost]
        # 第 3 帧 ErrorCode=1(丢星),第 5 帧 SNR=0(也算丢星)
        assert [f.t_s for f in lost] == [4.5, 7.5]
        rms = t.rms()
        assert rms is not None
        pts = [f for f in t.frames if not f.lost]
        exp_ra = (sum(f.ra ** 2 for f in pts) / len(pts)) ** 0.5
        assert abs(rms[0] - exp_ra) < 1e-9

    def test_new_section_resets_frames(self):
        text = PHD2_TAIL + "Guiding Begins at 2026-07-29 23:00:00\n" \
            + "1,2.000,\"Mount\",0.010,0.010,0.010,0.010,0,0,0,,,0,,,3000,20.0,0\n"
        t = livemon.parse_guide_tail(text)
        assert len(t.frames) == 1
        assert t.frames[0].t_s == 2.0
        assert not t.ended

    def test_guiding_end_flags_ended(self):
        t = livemon.parse_guide_tail(
            PHD2_TAIL + "Guiding Ends at 2026-07-29 23:00:00\n")
        assert t.ended

    def test_mid_line_cut_drops_first_partial_line(self):
        # read_tail 从字节中间开始:第一行残片绝不能解析成帧
        full = PHD2_HEAD + PHD2_TAIL
        cut = full[full.index("2,3.000") - 4:]        # 从第 2 行中间开始
        assert "1,1.500" not in cut
        t = livemon.parse_guide_tail(cut)
        assert [f.t_s for f in t.frames] == [3.0, 4.5, 6.0, 7.5]

    def test_never_raises_on_garbage(self):
        t = livemon.parse_guide_tail("乱七八糟\n,,,\nFrame,Time,mount\n")
        assert t.frames == []


class TestPlanSummary:
    def test_blocks_and_metadata(self):
        log = parse_autorun_log(AUTORUN_TEXT, source="Autorun_Log_x.txt")
        ps = livemon.plan_summary(log)
        assert ps is not None
        assert ps.plan_no == 1
        assert ps.session_end == "2026-07-29T22:30:45"
        assert len(ps.blocks) == 1
        b = ps.blocks[0]
        assert b.target == "NGC 7293"
        assert b.finished and not b.manual_stop
        assert b.planned == 3 and b.done == 3
        assert b.exposure_s == 60.0
        assert b.ra == "22h31m5s"
        assert b.solve_stars == 28
        assert b.af_ok is True
        assert ps.flips == []

    def test_flip_lines_surface_from_unparsed(self):
        text = AUTORUN_TEXT.replace(
            "2026/07/29 22:30:45 Plan 1 Finished",
            "2026/07/29 22:30:45 Meridian flip performed: East->West\n"
            "2026/07/29 22:30:45 Plan 1 Finished")
        ps = livemon.plan_summary(parse_autorun_log(text))
        assert len(ps.flips) == 1
        assert "flip" in ps.flips[0].lower()

    def test_empty_log_returns_none(self):
        assert livemon.plan_summary(parse_autorun_log("")) is None


def test_read_tail_head_ranges_never_raise_on_empty():
    class C:
        def read_bytes(self, share, path, offset, size):
            return b""

    assert livemon.read_tail(C(), "s", "p", 0) == ""
    assert livemon.read_head(C(), "s", "p", 0) == ""
