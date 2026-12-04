"""镜像回退与探测缓存的单测。**不联网** —— 用假 curl 子进程。

真实网络里每个镜像的可达性随时会变,测试不能依赖它;但"死镜像会不会被
反复重试""残片续传参数还在不在""截断分片会不会被当成完整文件"这些是
逻辑,必须能离线盯住。
"""
from __future__ import annotations

import gzip
import json
import sys

import pytest

from astro_smb import catalog_build as B

_FAKE_CURL = r'''
import gzip
import json
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_CURL_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args) + "\n")

url = args[-1]
try:
    out = args[args.index("-o") + 1]
except ValueError:
    out = None

if url.endswith("/ReadMe"):
    # 探测请求:只看退出码
    sys.exit(28 if "dead" in url else 0)

if "dead" in url:
    sys.exit(28)
if "trunc" in url:
    with open(out, "wb") as fh:
        fh.write(b"\x1f\x8b\x08\x00broken")
    sys.exit(0)

with open(out, "wb") as fh:
    fh.write(gzip.compress(("part " + url).encode()))
sys.exit(0)
'''


@pytest.fixture
def fake_curl(tmp_path, monkeypatch):
    """把 ``paths.curl_argv`` 换成假 curl,并返回调用日志读取器。"""
    script = tmp_path / "_fake_curl.py"
    script.write_text(_FAKE_CURL, encoding="utf-8")
    log = tmp_path / "curl.log"

    def fake_argv(*args):
        return [sys.executable, str(script), *args]

    monkeypatch.setattr(B.paths, "curl_argv", fake_argv)
    monkeypatch.setenv("FAKE_CURL_LOG", str(log))

    def calls():
        if not log.is_file():
            return []
        return [json.loads(line) for line in
                log.read_text(encoding="utf-8").splitlines() if line]

    return calls


def test_dead_mirror_is_probed_once_then_skipped(tmp_path, monkeypatch,
                                                 fake_curl):
    """死镜像只探测一次;20 个分片不该为它各等一次连接超时。"""
    monkeypatch.setattr(B, "TYC2_MIRRORS",
                        ("http://dead.test/ftp", "http://good.test/ftp"))
    parts = B.TYC2_PARTS[:3]
    got = B.download_parts(tmp_path, parts=parts)
    assert [p.name for p in got] == list(parts)
    for p in got:
        with gzip.open(p, "rb") as fh:
            assert fh.read().startswith(b"part http://good.test")

    dead_calls = [c for c in fake_curl() if "dead.test" in c[-1]]
    assert len(dead_calls) == 1, "死镜像被重复探测,分片一多就会卡几分钟"
    # 探测 + 3 个分片
    good_calls = [c for c in fake_curl() if "good.test" in c[-1]]
    assert len(good_calls) == 4


def test_all_mirrors_dead_reports_each_reason(tmp_path, monkeypatch,
                                              fake_curl):
    monkeypatch.setattr(B, "TYC2_MIRRORS",
                        ("http://dead1.test/ftp", "http://dead2.test/ftp"))
    with pytest.raises(B.CatalogError) as ei:
        B.download_parts(tmp_path, parts=B.TYC2_PARTS[:1])
    msg = str(ei.value)
    assert "dead1.test" in msg and "dead2.test" in msg
    assert not (tmp_path / B.TYC2_PARTS[0]).exists()


def test_truncated_part_falls_back_to_the_next_mirror(tmp_path, monkeypatch,
                                                      fake_curl):
    """截断的 gzip 不能留下,也不能让构建以为这个分片已经下好了。"""
    monkeypatch.setattr(B, "TYC2_MIRRORS",
                        ("http://trunc.test/ftp", "http://good.test/ftp"))
    name = B.TYC2_PARTS[0]
    got = B.download_parts(tmp_path, parts=[name])
    assert got == [tmp_path / name]
    with gzip.open(got[0], "rb") as fh:
        assert fh.read().startswith(b"part http://good.test")


def test_cached_complete_part_needs_no_network(tmp_path, monkeypatch,
                                               fake_curl):
    monkeypatch.setattr(B, "TYC2_MIRRORS", ("http://dead.test/ftp",))
    name = B.TYC2_PARTS[0]
    (tmp_path / name).write_bytes(gzip.compress(b"cached"))
    B.download_parts(tmp_path, parts=[name])
    assert fake_curl() == [], "缓存命中还去探测/下载,离线机器会被拖住"


def test_download_keeps_resume_and_fail_fast_flags(tmp_path, monkeypatch,
                                                   fake_curl):
    """``-C -`` 是断点续传,``-f`` 让 4xx 不把错误页写进分片。"""
    monkeypatch.setattr(B, "TYC2_MIRRORS", ("http://good.test/ftp",))
    B.download_parts(tmp_path, parts=B.TYC2_PARTS[:1])
    download = [c for c in fake_curl() if not c[-1].endswith("/ReadMe")][0]
    assert "-C" in download and "-" in download
    assert "-fsSL" in download, "少了 -f:错误页会被写进分片"
    assert "--connect-timeout" in download and "--retry" in download


def test_probe_failing_mirror_is_not_downloaded(tmp_path, monkeypatch,
                                                fake_curl):
    monkeypatch.setattr(B, "TYC2_MIRRORS",
                        ("http://dead.test/ftp", "http://good.test/ftp"))
    B.download_parts(tmp_path, parts=B.TYC2_PARTS[:1])
    for args in fake_curl():
        if "dead.test" in args[-1]:
            assert args[-1].endswith("/ReadMe"), "探测失败后还去下了分片"
