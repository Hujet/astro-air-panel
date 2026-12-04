"""会话报告(HTML):把一晚上的读数压成一页可存档、可发出去的东西。

**只写真实来源**:每个数字都在仪表盘上有出处(帧目录/watcher、PHD2 日志
尾读、Autorun 日志摘要、卷信息、恒星时推算),拿不到的就不写那一行 ——
报告里的空比报告里的错更糟。

输出是**单文件 HTML**(内联样式、无外部资源),暗底、等宽数字,
浏览器里直接看或打印都成立。
"""
from __future__ import annotations

from html import escape


def _f(v, fmt: str = "{:.2f}") -> str:
    try:
        return fmt.format(float(v))
    except (TypeError, ValueError):
        return "—"


def _row(k: str, v) -> str:
    return (f"<tr><th>{escape(str(k))}</th>"
            f"<td>{escape(str(v))}</td></tr>")


def _table(head: list[str], rows: list[list]) -> str:
    if not rows:
        return "<p class='empty'>没有记录</p>"
    head_html = "".join(f"<th>{escape(h)}</th>" for h in head)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in r) + "</tr>"
        for r in rows)
    return (f"<table><thead><tr>{head_html}</tr></thead>"
            f"<tbody>{body}</tbody></table>")


_CSS = """
:root { color-scheme: dark; }
body { margin: 0; padding: 32px 40px; background: #0A0B0C; color: #E8F0F5;
       font: 14px/1.55 "Segoe UI", "Microsoft YaHei", system-ui, sans-serif; }
h1 { font-size: 22px; margin: 0 0 4px; font-weight: 600; }
h2 { font-size: 14px; margin: 28px 0 10px; color: #9AA4AD; font-weight: 600;
     letter-spacing: .08em; text-transform: uppercase; }
.meta { color: #6E7881; font-size: 12px; }
table { border-collapse: collapse; width: 100%; max-width: 980px;
        font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 6px 10px;
         border-bottom: 1px solid #2B2D31; }
thead th { color: #9AA4AD; font-weight: 600; font-size: 12px; }
table th { color: #9AA4AD; font-weight: 400; width: 190px; }
tbody th { width: auto; color: #9AA4AD; }
.kpi { display: flex; gap: 28px; flex-wrap: wrap; margin: 18px 0 6px; }
.kpi div { min-width: 120px; }
.kpi .v { font-size: 24px; font-variant-numeric: tabular-nums; }
.kpi .k { font-size: 12px; color: #6E7881; }
.empty { color: #6E7881; }
footer { margin-top: 36px; color: #6E7881; font-size: 12px; }
"""


def build_report(data: dict) -> str:
    title = data.get("title") or "Astro Air Panel 会话报告"
    gen = data.get("generated") or ""
    device = data.get("device") or "—"
    host = data.get("host") or "—"
    kpis = data.get("kpis") or []
    kpi_html = "".join(
        f"<div><div class='v'>{escape(str(v))}</div>"
        f"<div class='k'>{escape(str(k))}</div></div>"
        for k, v in kpis)
    plan_tbl = _table(
        ["时间", "目标", "已拍/计划", "曝光", "事件"],
        [[b.get("begin") or "—", b.get("target") or "—",
          (f"{b.get('done')}/{b.get('planned')}" if b.get("planned")
           else str(b.get("done") or 0)),
          (f"{_f(b.get('exposure_s'), '{:.0f}')} s"
           if b.get("exposure_s") else "—"),
          b.get("note") or ""] for b in (data.get("blocks") or [])])
    guide = data.get("guide") or {}
    guide_tbl = _table(
        ["段开始", "RMS RA", "RMS DEC", "总 RMS", "帧", "丢星"],
        [[s.get("begins") or "—", _f(s.get("ra")), _f(s.get("dec")),
          _f(s.get("total")), s.get("frames", "—"), s.get("lost", "—")]
         for s in (guide.get("sections") or [])])
    frame_rows = []
    for fr in (data.get("frames") or []):
        frame_rows.append([
            fr.get("time") or "—", fr.get("name") or "—",
            _f(fr.get("fwhm"), "{:.2f}"), fr.get("stars", "—"),
            _f(fr.get("bg"), "{:.0f}"), fr.get("score", "—")])
    frame_tbl = _table(["时间", "文件", "FWHM px", "星数", "背景 ADU", "评分"],
                       frame_rows)
    facts = [
        ("设备", device), ("地址", host),
        ("目标", data.get("target") or "—"),
        ("导星相机", guide.get("camera") or "—"),
        ("像素尺度", (f"{_f(guide.get('scale'))} ″/px"
                  if guide.get("scale") else "—")),
        ("卷容量", data.get("volume") or "—"),
        ("月相", data.get("moon") or "—"),
        ("生成时间", gen),
    ]
    facts_html = "<table><tbody>" + "".join(
        _row(k, v) for k, v in facts) + "</tbody></table>"
    notes = "".join(f"<li>{escape(str(n))}</li>"
                    for n in (data.get("notes") or []))
    notes_html = f"<ul>{notes}</ul>" if notes else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(str(title))}</title><style>{_CSS}</style></head>
<body>
<h1>{escape(str(title))}</h1>
<div class="meta">{escape(str(device))} · {escape(str(host))} · {escape(str(gen))}</div>
<div class="kpi">{kpi_html}</div>
<h2>会话</h2>
{facts_html}
<h2>拍摄计划</h2>
{plan_tbl}
<h2>导星</h2>
<p class="meta">{escape(str(guide.get("summary") or ""))}</p>
{guide_tbl}
<h2>单帧质量</h2>
{frame_tbl}
{("<h2>备注</h2>" + notes_html) if notes_html else ""}
<footer>由 Astro Air Panel 生成 · 读数全部来自设备日志与帧头,派生值已在界面标注</footer>
</body></html>
"""
