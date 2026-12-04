"""Seestar(S50/S30)原生协议客户端 —— 只读状态 + 少量控制。

**和 ASIAIR 完全不是一类设备。** ASIAIR 对外是一个 SMB 文件服务器,本项目
读取的是"落盘的文件";Seestar 是一个**指令型设备**:WiFi 直连后通过 TCP
**4700** 端口收发换行分隔的 JSON(``{"id":1,"method":"get_device_state"}``),
实时状态(电池、温度、存储、目标、堆叠进度)只在内存里,**没有共享目录**。
所以 Seestar 在应用里不是一个"存储后端",而是一个**状态源**。

## 协议形状(按公开的社区逆向约定)

* 请求:``{"id": <int>, "method": "<name>", "params": {...}}`` + ``\\n``
* 响应:``{"jsonrpc":"2.0","id": <int>, "result": {...}, "code": 0}``
  —— 也可能分多条/夹杂心跳事件(没有匹配的 id),按行解析后按 id 配对;
* 常用方法:``get_device_state`` / ``get_setting`` / ``scan_iscope`` /
  ``iscope_stop_view`` / ``scope_park``。

**固件版本之间字段会漂。** 所以 :func:`parse_state` 走"多候选路径"取值
(``device.name`` / ``device_name`` 都认),取不到就 ``None`` —— 界面上写
"—",绝不编一个看起来正常的数(与全项目同一口径)。
"""
from __future__ import annotations

import itertools
import json
import queue
import socket
import threading
import time
from dataclasses import dataclass, field

#: 控制端口(JSON 指令)。社区的 Seestar 客户端都用这个。
PORT_CONTROL = 4700
#: 图传端口(二进制帧)。本模块不订阅图传,只在文档里留下这个事实。
PORT_IMAGING = 4800
#: Seestar 自己开热点时的固定地址。
AP_ADDR = "10.0.0.1"
#: 局域网发现:UDP 广播端口(``scan_iscope``)。
PORT_DISCOVERY = 4720


class SeestarError(RuntimeError):
    """协议/连接层面的失败。文案给用户看,不包英文栈。"""


@dataclass
class SeestarState:
    """一次 ``get_device_state`` 的**可显示**摘要(全部允许为 None)。"""
    model: str | None = None
    firmware: str | None = None
    battery: int | None = None
    charging: bool | None = None
    temp_c: float | None = None
    storage_total_mb: float | None = None
    storage_free_mb: float | None = None
    target: str | None = None
    ra_deg: float | None = None
    dec_deg: float | None = None
    filter_name: str | None = None
    stacking: str | None = None       # working / idle / ...
    stacked_frames: int | None = None
    focus_pos: int | None = None
    raw: dict = field(default_factory=dict)

    @property
    def storage_used_frac(self) -> float | None:
        if not self.storage_total_mb or self.storage_free_mb is None:
            return None
        used = self.storage_total_mb - self.storage_free_mb
        return max(0.0, min(1.0, used / self.storage_total_mb))


def _dig(obj, *path, default=None):
    """按路径取值;任一层缺失都返回 default(不抛 KeyError)。"""
    cur = obj
    for key in path:
        if isinstance(cur, dict):
            if key not in cur:
                return default
            cur = cur[key]
        elif isinstance(cur, (list, tuple)):
            try:
                cur = cur[int(key)]
            except (ValueError, IndexError):
                return default
        else:
            return default
    return default if cur is None else cur


def _first(obj, *paths, default=None):
    """多候选路径:取第一个取到的(固件字段名会漂)。"""
    for p in paths:
        val = _dig(obj, *p.split("."))
        if val is not None:
            return val
    return default


def _as_float(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None       # NaN → None


def _as_int(v) -> int | None:
    f = _as_float(v)
    return int(f) if f is not None else None


def parse_state(payload) -> SeestarState:
    """``get_device_state`` 的 result → :class:`SeestarState`。**永不抛。**

    字段名按多个候选路径取(不同固件把型号写在 ``device.name`` 或
    ``device_name``,滤镜写在 ``scope.filter`` 或 ``setting.ir_cut``…)。
    """
    if not isinstance(payload, dict):
        return SeestarState()
    st = SeestarState(raw=payload)
    st.model = _first(payload, "device.name", "device_name",
                      "device.model", "name")
    st.firmware = _first(payload, "device.firmware_ver_string",
                         "device.firmware_ver", "firmware_ver",
                         "firmware_ver_string")
    st.battery = _as_int(_first(payload, "pi_status.battery_capacity",
                                "device.battery_capacity",
                                "battery.battery_capacity"))
    charge = _first(payload, "pi_status.charge_online",
                    "pi_status.charger_status", "device.charge_online")
    if isinstance(charge, bool):
        st.charging = charge
    elif isinstance(charge, (int, float)):
        st.charging = bool(charge)
    elif isinstance(charge, str):
        st.charging = charge.lower() not in ("", "discharging", "off", "0")
    st.temp_c = _as_float(_first(payload, "pi_status.temp",
                                 "device.temp", "temperature"))
    st.storage_total_mb = _as_float(_first(payload, "storage.totalMB",
                                           "storage.total"))
    st.storage_free_mb = _as_float(_first(payload, "storage.freeMB",
                                          "storage.free"))
    st.target = _first(payload, "scope.target_name", "target_name",
                       "scope.target")
    st.ra_deg = _as_float(_first(payload, "scope.ra", "mount.ra"))
    st.dec_deg = _as_float(_first(payload, "scope.dec", "mount.dec"))
    # 滤镜:Seestar 只有 IR-cut / LP 两种状态,字段名随固件变
    lp = _first(payload, "scope.lp_filter", "setting.lp_filter")
    ir = _first(payload, "setting.ir_cut", "scope.ir_cut")
    if isinstance(lp, bool):
        st.filter_name = "LP" if lp else ("IR-cut" if ir is not False else None)
    elif isinstance(ir, bool):
        st.filter_name = "IR-cut" if ir else "LP"
    else:
        st.filter_name = _first(payload, "scope.filter", "setting.filter")
    st.stacking = _first(payload, "stack_info.state", "stack.state")
    st.stacked_frames = _as_int(_first(payload, "stack_info.stacked_frame",
                                       "stack_info.stacked_frames",
                                       "stack.stacked_frame"))
    st.focus_pos = _as_int(_first(payload, "focuser.pos", "focuser.step",
                                  "focuser.position"))
    return st


class SeestarClient:
    """一个 TCP 4700 连接:发指令、按 id 等回包、忽略心跳。

    线程模型:后台 reader 线程逐行读 JSON,响应按 ``id`` 投进对应队列;
    没有 id 或 id 不匹配的帧(心跳/事件)进 :attr:`events`(只留最近 64 条)。
    **所有公开方法可在工作线程调用**;一个连接不该跨线程共享写 —— 调用方
    用 :meth:`clone` 复制(与项目里 SMB 后端的约定一致)。
    """

    def __init__(self, host: str, *, port: int = PORT_CONTROL,
                 timeout: float = 5.0):
        self.host = (host or "").strip()
        self.port = int(port)
        self.timeout = float(timeout)
        self._sock: socket.socket | None = None
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self.events: list[dict] = []

    # -- 生命周期 -----------------------------------------------------
    def connect(self) -> None:
        if not self.host:
            raise SeestarError("Seestar 地址为空")
        try:
            sock = socket.create_connection((self.host, self.port),
                                            timeout=self.timeout)
        except OSError as exc:
            raise SeestarError(
                f"连不上 Seestar {self.host}:{self.port} —— "
                f"{exc.strerror or exc}") from exc
        sock.settimeout(None)
        self._sock = sock
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                        name=f"seestar-{self.host}")
        self._reader.start()

    def close(self) -> None:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def clone(self) -> "SeestarClient":
        c = SeestarClient(self.host, port=self.port, timeout=self.timeout)
        c.connect()
        return c

    # -- reader -------------------------------------------------------
    def _read_loop(self) -> None:
        buf = b""
        sock = self._sock
        while not self._stop.is_set() and sock is not None:
            try:
                chunk = sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                self._dispatch(line)
        # 连接断了:让所有在等的调用立刻失败,而不是等满超时
        with self._lock:
            pend, self._pending = self._pending, {}
        for q in pend.values():
            q.put(None)

    def _dispatch(self, line: bytes) -> None:
        text = line.decode("utf-8", errors="replace").strip()
        if not text:
            return
        try:
            msg = json.loads(text)
        except ValueError:
            return                      # 非 JSON 帧(日志/二进制残片)直接丢
        if not isinstance(msg, dict):
            return
        rid = msg.get("id")
        if rid is None:
            self.events.append(msg)
            del self.events[:-64]
            return
        with self._lock:
            q = self._pending.pop(int(rid), None)
        if q is not None:
            q.put(msg)

    # -- 调用 ---------------------------------------------------------
    def call(self, method: str, params: dict | None = None,
             timeout: float | None = None):
        """发一条指令并等它的回包,返回 ``result``(失败抛 :class:`SeestarError`)。"""
        if self._sock is None:
            raise SeestarError("Seestar 未连接")
        rid = next(self._ids)
        q: queue.Queue = queue.Queue(maxsize=1)
        with self._lock:
            self._pending[rid] = q
        body = json.dumps({"id": rid, "method": method,
                           "params": params or {}}, ensure_ascii=False)
        try:
            self._sock.sendall(body.encode("utf-8") + b"\n")
        except OSError as exc:
            with self._lock:
                self._pending.pop(rid, None)
            raise SeestarError(f"发送失败:{exc}") from exc
        try:
            msg = q.get(timeout=timeout or self.timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(rid, None)
            raise SeestarError(
                f"Seestar 在 {timeout or self.timeout:.0f}s 内没有回应 {method}")
        if msg is None:
            raise SeestarError("Seestar 连接已断开")
        code = msg.get("code")
        if code not in (None, 0):
            err = msg.get("error") or msg.get("msg") or msg.get("result")
            raise SeestarError(f"{method} 失败(code={code}):{err}")
        return msg.get("result")

    # -- 常用指令 -----------------------------------------------------
    def get_device_state(self) -> SeestarState:
        return parse_state(self.call("get_device_state", timeout=6.0))

    def get_setting(self):
        return self.call("get_setting")

    def stop_view(self) -> None:
        try:
            self.call("iscope_stop_view", {"stage": "Stack"}, timeout=6.0)
        except SeestarError:
            pass                        # 没在拍时它会报错,忽略

    def park(self) -> None:
        self.call("scope_park", timeout=8.0)


# ------------------------------------------------------------------ 发现与探测

def probe(host: str, *, port: int = PORT_CONTROL,
          timeout: float = 1.5) -> float | None:
    """TCP 能连上 4700 就算在:返回毫秒,否则 None。纯连通性,不握手。"""
    if not (host or "").strip():
        return None
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError:
        return None
    return (time.monotonic() - t0) * 1000.0


def discover(timeout: float = 2.0, *, udp_port: int = PORT_DISCOVERY) -> list[str]:
    """局域网发现:UDP 广播 ``scan_iscope``,收响应里的来源地址。

    找不到不报错,返回空列表 —— 很多网络环境直接封广播;调用方仍可手输 IP
    (Seestar 热点模式下固定是 :data:`AP_ADDR`)。
    """
    payload = json.dumps({"id": 1, "method": "scan_iscope",
                          "params": {}}).encode()
    found: list[str] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
    except OSError:
        return found
    try:
        sock.sendto(payload, ("255.255.255.255", udp_port))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                _data, addr = sock.recvfrom(4096)
            except socket.timeout:
                break
            except OSError:
                break
            if addr[0] not in found:
                found.append(addr[0])
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return found
