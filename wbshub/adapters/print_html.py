"""A self-contained A3 print sheet for the WBS and Gantt."""
from html import escape

from .. import clock


PRINT_CSS = """
@page { size: A3 landscape; margin: 12mm; }
* { box-sizing: border-box; }
body { font: 10pt "Yu Gothic", Meiryo, sans-serif; margin: 1rem; color: #182533; }
h1 { font-size: 18pt; margin: 0 0 .3rem; overflow-wrap: anywhere; }
p { margin: 0 0 .6rem; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
thead { display: table-header-group; }
tr { break-inside: avoid; page-break-inside: avoid; }
td, th { border: 1px solid #acb8c4; padding: .22rem .3rem; text-align: left; overflow-wrap: anywhere; }
th { background: #e9eff6; }
td.gantt, th.gantt { padding: 0; }
.timeline { position: relative; height: 1.4rem; }
.tick, .bar { position: absolute; }
.tick { top: 0; height: 100%; border-left: 1px solid #d9e0e8; }
.month { position: absolute; inset: 0 auto 0 0; font-size: 8pt; overflow: hidden; white-space: nowrap; }
.bar { background: #c7e1fb; top: 24%; height: 35%; border: 1px solid #2b6cb1; min-width: 1px; }
.actual { background: #1e664d; border-color: #1e664d; top: 68%; height: 12%; }
.legend { font-size: 9pt; }
@media print {
    body { margin: 0; }
    * { print-color-adjust: exact; -webkit-print-color-adjust: exact; }
}
"""


def build_print_html(project_name, items, ranges, calendar):
    start, end = calendar["display_start"], calendar["display_end"]
    length = (end - start).days + 1
    if length <= 0:
        raise ValueError("ガントの表示期間を確認してください。")

    def position(day):
        return 100 * (day - start).days / length

    boundaries = [start]
    day = start.replace(day=1)
    while (end.year - day.year) * 12 + end.month - day.month > 0:
        day = day.replace(year=day.year + 1, month=1) if day.month == 12 else day.replace(month=day.month + 1)
        boundaries.append(day)
    stride = max(1, (len(boundaries) + 11) // 12)
    ticks = boundaries[::stride]
    grid = "".join(f'<span class="tick" style="left:{position(day):.5f}%"></span>' for day in ticks[1:])
    labels = []
    for index, day in enumerate(ticks):
        left = position(day)
        right = position(ticks[index + 1]) if index + 1 < len(ticks) else 100
        labels.append(f'<span class="month" style="left:{left:.5f}%;width:{right-left:.5f}%">{day:%Y/%m}</span>')

    def bar(first, last, css=""):
        if not first and not last:
            return ""
        left = max(start, first or last)
        right = min(end, last or first)
        if right < left:
            return ""
        width = 100 * ((right - left).days + 1) / length
        return f'<span class="bar{css}" style="left:{position(left):.5f}%;width:{width:.5f}%"></span>'

    e = escape
    rows = []
    for item in items:
        first, last, actual, finished = ranges[item["id"]]
        owners = " / ".join(name for name in (item.get("owner_name"), item.get("secondary_owner_name")) if name)
        values = [item["code"], item["name"], owners, clock.human_date(first), clock.human_date(last), f"{item['rollup_pct']}%"]
        fields = "".join(f"<td>{e(str(value))}</td>" for value in values)
        bars = bar(first, last) + bar(actual, finished, " actual")
        rows.append(f'<tr>{fields}<td class="gantt"><div class="timeline">{grid}{bars}</div></td></tr>')
    if not rows:
        rows.append('<tr><td colspan="7">表示中の作業はありません。</td></tr>')

    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<title>{e(project_name)} — WBSHub</title>
<style>{PRINT_CSS}</style></head><body>
<h1>{e(project_name)}</h1>
<p>{clock.human_date(start)} ～ {clock.human_date(end)}　表示中の作業 {len(items)} 件</p>
<p class="legend">青い帯：計画　緑の線：実績</p>
<table aria-label="WBS・ガント">
<colgroup><col style="width:6%"><col style="width:16%"><col style="width:10%">
<col style="width:8%"><col style="width:8%"><col style="width:6%"><col style="width:46%"></colgroup>
<thead><tr><th>項番</th><th>作業名</th><th>担当</th><th>開始</th><th>完了</th><th>進捗</th>
<th class="gantt" scope="col" aria-label="ガント"><div class="timeline">{grid}{''.join(labels)}</div></th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
</body></html>
"""
