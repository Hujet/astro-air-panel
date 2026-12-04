"""ASIAIR HTTP 接口的**只读探测**(可选,由用户点按钮触发)。

ASIAIR 的官方 App 走的是私有协议,ZWO 没有公开文档;不同固件上能应答的
端口也不一样。这里只做**最小、无害**的探测:对几个常见端口发一次 GET,
记录状态码与能否解析成 JSON —— **不猜端点、不发写操作、不解析私有二进制**。

结论的用法是"有没有、能不能用",不是"读出设备状态":后者需要协议细节,
没有文档就没有诚实的实现。探测失败时设备页退回帧头/日志推断。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

#: 常见候选端口(ASIAIR App 的 RPC 端口是 4700;80/8080 是兜底)
PORTS = (4700, 80, 8080)
#: 单次请求的读取上限:够判断是不是 JSON,又不至于把一页二进制拖下来
MAX_BYTES = 64 * 1024


def probe(host: str, *, timeout: float = 1.2) -> dict:
    """返回 ``{port: {"status": int|None, "json": bool, "error": str}}``。"""
    out: dict[int, dict] = {}
    for port in PORTS:
        item: dict = {"status": None, "json": False, "error": ""}
        try:
            req = urllib.request.Request(
                f"http://{host}:{port}/", method="GET",
                headers={"User-Agent": "AstroAirPanel/probe"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                item["status"] = int(resp.status)
                body = resp.read(MAX_BYTES)
                try:
                    json.loads(body.decode("utf-8", "replace"))
                    item["json"] = True
                except ValueError:
                    item["json"] = False
        except urllib.error.HTTPError as exc:
            item["status"] = int(exc.code)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            item["error"] = type(exc).__name__
        out[port] = item
    return out


def summary_text(result: dict) -> str:
    """一行结论,给界面直接显示。"""
    bits = []
    for port, item in result.items():
        if item.get("status"):
            bits.append(f"{port}: HTTP {item['status']}"
                        + ("(JSON)" if item.get("json") else ""))
        else:
            bits.append(f"{port}: {item.get('error') or '无响应'}")
    return " · ".join(bits)
