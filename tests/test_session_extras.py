"""第五轮新增件:会话报告、链路读数、传输累计。

三条都是"读真实对象/真实文本"的测试 —— 替身喂出来的 dict 测不出
解析与累计的错误(参考 test_transfer_row_names 的那段说明)。
"""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

from astro_smb_app import localpc
from astro_smb_app.report import build_report
from astro_smb_app.transfers import TransferJob, TransferManager


class TestSessionReport:
    def test_escapes_user_supplied_text(self):
        html = build_report({
            "title": "报告 <script>alert(1)</script>",
            "device": "<b>x</b>",
            "host": "192.168.255.1",
            "blocks": [{"target": "<i>M31</i>", "done": 3, "planned": 10}],
            "guide": {"sections": []},
        })
        assert "<script>" not in html
        assert "&lt;script&gt;" in html
        assert "&lt;b&gt;x&lt;/b&gt;" in html
        assert "&lt;i&gt;M31&lt;/i&gt;" in html

    def test_renders_sections_and_frames(self):
        html = build_report({
            "generated": "2026-10-31 22:14:03",
            "guide": {"sections": [{"begins": "10-31 21:00:00", "ra": 0.5,
                                    "dec": 0.6, "total": 0.78,
                                    "frames": 120, "lost": 3}]},
            "frames": [{"time": "22:10:00", "name": "M31_0012.fit",
                        "fwhm": 3.24, "n": 88, "bg": 312.0, "score": 94}],
        })
        assert "0.78" in html
        assert "M31_0012.fit" in html
        assert "94" in html
        assert "2026-10-31 22:14:03" in html

    def test_empty_data_is_still_valid_html(self):
        html = build_report({})
        assert html.startswith("<!DOCTYPE html>")
        assert html.rstrip().endswith("</html>")


class TestTransferAccounting:
    def test_session_bytes_survive_job_removal(self):
        tm = TransferManager(client_factory=lambda: None,
                             on_update=lambda j: None, max_workers=1)
        job = TransferJob(kind="download", label="a.fit", total=1000)
        tm.jobs.append(job)
        job.done = 400
        tm._notify(job, throttled=False)
        job.done = 1000
        tm._notify(job, throttled=False)
        tm.jobs.remove(job)          # 完成后被清理
        tm._notify(job, throttled=False)   # 再来一次不该重复计
        assert tm.stats()["session_bytes"] == 1000


class TestWifiParsing:
    SAMPLE = (
        "\r\n    Name                   : WLAN\r\n"
        "    Description            : Intel(R) Wi-Fi 6\r\n"
        "    State                  : connected\r\n"
        "    SSID                   : ASIAIR-Field\r\n"
        "    BSSID                  : aa:bb:cc:dd:ee:ff\r\n"
        "    Signal                 : 78%\r\n"
        "    Receive rate (Mbps)    : 433.3\r\n"
        "    Transmit rate (Mbps)   : 390.0\r\n"
    )

    def test_parses_english_netsh(self, monkeypatch):
        monkeypatch.setattr(
            subprocess, "run",
            lambda *a, **k: SimpleNamespace(stdout=self.SAMPLE.encode("utf-8")))
        got = localpc._wifi_query()
        assert got == {"ssid": "ASIAIR-Field", "percent": 78,
                       "rx_mbps": 433.3, "tx_mbps": 390.0}

    def test_no_ssid_means_not_on_wifi(self, monkeypatch):
        monkeypatch.setattr(
            subprocess, "run",
            lambda *a, **k: SimpleNamespace(stdout=b"    State  : disconnected"))
        assert localpc._wifi_query() is None
