"""Human output. The standalone HTML is safe to open offline and needs no JavaScript."""

from __future__ import annotations

import json
from html import escape

from sieve_core import Report

VERDICTS = ["Compatible", "Drift detected", "Incomplete"]


def _line(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def render_text(report: Report) -> str:
    lines = [f"MigraSieve  /  {VERDICTS[report['exit_code']]}  /  values {report['values']}"]
    for kind, objects in report["schema"].items():
        if objects:
            lines.append(f"  {kind}: {_line(objects)}")
    if "error" in report:
        lines.append(_line(report["error"]))
    for row in report["checks"]:
        mode = ("write + " if row["write"] else "") + row["mode"]
        lines.append(f"{row['status'].upper():<8} {row['name']}  [{mode}]")
        if row["diff"]:
            lines.append("         " + _line(row["diff"]))
    return "\n".join(lines)


_STYLE = """
*{box-sizing:border-box}
body{background:#f5f3ed;color:#1e302f;margin:0;font:16px/1.5 system-ui,sans-serif}
main{width:min(980px,92%);margin:44px auto}
header{display:flex;align-items:center;gap:12px;border-bottom:2px solid;padding-bottom:16px}
.logo{width:28px;height:28px;border:8px double #f5f3ed;background:#20564f;
      box-shadow:0 0 0 2px #20564f;transform:rotate(12deg)}
small,code,footer{font:13px/1.55 ui-monospace,Consolas,monospace}
header small{margin-left:auto;text-align:right}
section{display:flex;align-items:center;justify-content:space-between;gap:24px;margin:32px 0}
h1{font:normal clamp(36px,6vw,70px)/1.05 Georgia,serif;letter-spacing:-.045em;margin:10px 0}
h2{font-size:14px;font-weight:600;text-transform:uppercase;letter-spacing:.12em;margin-top:30px}
p{margin:4px 0;overflow-wrap:anywhere}
article{background:#fffefb;border:1px solid #dadcd2;margin:10px 0;padding:18px 22px;
        border-radius:8px;break-inside:avoid}
.item{display:grid;align-items:center;grid-template-columns:95px 1fr auto;gap:12px}
.item b{overflow-wrap:anywhere}
.tag{color:#853b10;background:#ffe8d5;padding:5px 9px;display:inline-block;border-radius:4px;
     text-transform:uppercase;font-weight:bold;text-align:center;font-size:12px}
.same{color:#1c5f52;background:#dcf1e7}
.invalid,.broken{color:#8d2328;background:#ffe0dc}
code{display:block;white-space:pre-wrap;overflow-wrap:anywhere;color:#445654}
dl{display:grid;grid-template-columns:150px minmax(0,1fr);gap:6px;margin:14px 0 0;
   padding-top:14px;border-top:1px dashed #d4d8cd}
dt{color:#596b63;font-size:14px}
dd{margin:0}
.meta{text-align:right;color:#586761}
.strip{display:flex;gap:4px;width:min(230px,40vw);margin-top:6px}
.strip i{flex:1;height:12px;background:#d76a34;border-radius:1px}
.strip i.same{background:#2f816c}
footer{padding:20px 0;color:#596b63}
@media(max-width:650px){section{display:block}.meta{text-align:left;margin-top:14px}
.item{grid-template-columns:82px 1fr}.item small{grid-column:1/-1}
dl{grid-template-columns:1fr}article{padding:14px}main{margin:20px auto}}
@media print{body{background:white}main{margin:0;width:100%}}
"""


def _details(data: Report) -> str:
    rows = [
        f"<dt>{escape(key.replace('_', ' '))}</dt><dd><code>{escape(_line(value))}</code></dd>"
        for key, value in data.items()
    ]
    return "<dl>" + "".join(rows) + "</dl>" if rows else ""


def render_html(report: Report) -> str:
    entries = report["checks"]
    chips = "".join(f'<i class="{e["status"]}"></i>' for e in entries)
    same = sum(e["status"] == "same" for e in entries)
    title = VERDICTS[report["exit_code"]]
    parts = [
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title} · MigraSieve</title><style>{_STYLE}</style></head>
<body><main><header><span class="logo"></span><strong>MigraSieve</strong>
<small>SQLite / rehearsal 01</small></header>
<section><div><small>COMPATIBILITY REPORT</small><h1>{title}</h1></div>
<div class="meta"><strong>{same} / {len(entries)} unchanged</strong>
<div class="strip" aria-hidden="true">{chips}</div></div></section>"""
    ]
    if "error" in report:
        parts.append("<article><b>Rehearsal stopped</b>" + _details(report["error"]) + "</article>")
    if entries:
        parts.append("<h2>Client checks</h2>")
    for row in entries:
        mode = ("write → " if row["write"] else "") + row["mode"]
        count = f" · {row['rows'][0]} → {row['rows'][1]} rows" if "rows" in row else ""
        status = row["status"]
        parts.append(f"""<article><div class="item"><span class="tag {status}">{status}</span>
<b>{escape(row["name"])}</b><small>{mode}{count}</small></div>
{_details(row["diff"])}</article>""")
    schema = {k: v for k, v in report["schema"].items() if v}
    if schema:
        parts.append("<h2>Schema changes</h2><article>" + _details(schema) + "</article>")
    parts.append(f"""<footer>Row values {report["values"]} · Check names and schema labels visible
<br>Only the supplied snapshot and checks are covered. Exit code {report["exit_code"]}.</footer>
</main></body></html>""")
    return "\n".join(parts)
