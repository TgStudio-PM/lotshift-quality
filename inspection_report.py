"""A self-contained, printable disposition record for one initial inspection."""
from html import escape


def inspection_report(record, events, exported_at):
    def value(raw):
        return escape(str(raw)) if raw is not None else "—"

    def fields(items):
        return "".join(f"<dt>{label}</dt><dd>{value(raw)}</dd>" for label, raw in items)

    heading = fields((
        ("产线", record["line"]), ("批次", record["lot"]), ("首检记录号", record["record_id"]),
        ("当前状态", record["state"]), ("登记版本", record["revision"]), ("导出时间（UTC）", exported_at),
    ))
    first = fields((
        ("检验日期", record["inspected_on"]), ("班次", record["shift"]), ("首检人", record["inspector"]),
        ("抽检件数", record["sampled"]), ("不良件数", record["defective"]),
        ("缺陷说明", record["defect"] or "—"),
    ))
    rows = []
    for event in events:
        action = "登记复检" if event["kind"] == "recheck" else "确认结单"
        cells = (event["created"], action, event["operator"], event["sampled"], event["defective"], event["note"])
        rows.append("<tr>" + "".join(f"<td>{value(cell)}</td>" for cell in cells) + "</tr>")
    history = "<p>尚无复检或结单记录。</p>"
    if rows:
        columns = ("登记时间（UTC）", "操作", "经办人", "复检件数", "复检不良数", "处置说明")
        header = "".join(f'<th scope="col">{name}</th>' for name in columns)
        history = f'<div class="scroll"><table><thead><tr>{header}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>批次处置单 · {value(record['lot'])}</title>
<style>
* {{box-sizing:border-box}} body {{max-width:64rem;margin:2rem auto;padding:0 1rem;color:#20372e;
font:1rem/1.5 system-ui,sans-serif;overflow-wrap:anywhere}} h1,h2 {{line-height:1.25}}
dl {{display:grid;grid-template-columns:minmax(6rem,10rem) 1fr;border-top:1px solid #a8b7ad}}
dt,dd {{margin:0;padding:.4rem;border-bottom:1px solid #d7dfda}} dt,th {{font-weight:600}}
table {{width:100%;border-collapse:collapse}} th,td {{text-align:left;padding:.45rem;border:1px solid #b3c1b9}}
.scroll {{overflow-x:auto}} @media print {{body {{margin:0;max-width:none}} .scroll {{overflow:visible}}
tr {{break-inside:avoid}} thead {{display:table-header-group}} h2 {{break-after:avoid}}}}
</style><main><h1>批次处置单</h1><dl>{heading}</dl><h2>首检</h2><dl>{first}</dl>
<h2>处置历史</h2>{history}</main></html>"""
