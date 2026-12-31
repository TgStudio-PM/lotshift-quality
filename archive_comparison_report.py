"""Printable, self-contained comparison of two immutable handoff files."""
from html import escape


def _value(raw):
    return escape(str(raw)) if raw != "" else "（空）"


def _table(columns, rows, empty):
    if not rows:
        return "<p>" + escape(empty) + "</p>"
    headings = "".join(f'<th scope="col">{escape(column)}</th>' for column in columns)
    body = "".join("<tr>" + "".join(f"<td>{_value(value)}</td>" for value in row) + "</tr>" for row in rows)
    return f'<div class="table"><table><thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table></div>'


def comparison_report(result):
    earlier, later = result["earlier"], result["later"]
    source_rows = [
        (title, f"#{source['id']}", source["created"], source["operator"], source["record_count"], digest)
        for title, source, digest in zip(("较早", "较晚"), (earlier, later), result["source_hashes"])
    ]
    source_table = _table(("留档顺序", "编号", "保存时间（UTC）", "交班人", "原表记录数", "CSV 文件 SHA-256"),
                          source_rows, "暂无来源。")
    scope = _value(earlier["line"] or "全部产线")
    summary = "；".join((
        f"只在较早留档 {len(result['earlier_only'])} 条",
        f"只在较晚留档 {len(result['later_only'])} 条",
        f"有字段变化 {len(result['changed'])} 条",
        f"未变化 {result['unchanged']} 条",
    ))

    def group(title, entries):
        rows = [(r["record_id"], r["line"], r["lot"], r["state"]) for r in entries]
        return f"<h2>{escape(title)}（{len(entries)}）</h2>" + _table(
            ("记录号", "产线", "批次", "原表状态"), rows, "没有这类记录。"
        )

    fields = [
        (record["record_id"], record["line"], record["lot"], field["column"], field["before"], field["after"])
        for record in result["changed"] for field in record["fields"]
    ]
    differences = _table(("记录号", "产线", "批次", "字段", "较早值", "较晚值"), fields, "没有变化的字段。")
    limited = ""
    if result["earlier_ambiguous"] or result["later_ambiguous"]:
        limited = (
            "<p>带 CSV 防公式前缀的记录号须结合原表核对，未计入自动配对结果。</p>"
            + group("较早留档待核对记录号", result["earlier_ambiguous"])
            + group("较晚留档待核对记录号", result["later_ambiguous"])
        )

    title = f"交班留档对照 #{earlier['id']} 与 #{later['id']}"
    return f'''<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
* {{box-sizing:border-box}} body {{font:1rem/1.6 system-ui,sans-serif;color:#20372e;
max-width:70rem;margin:2rem auto;padding:0 1rem;overflow-wrap:anywhere}} h1,h2 {{line-height:1.25}}
.table {{overflow:auto}} table {{border-collapse:collapse;width:100%}}
th,td {{text-align:left;vertical-align:top;border:1px solid #a8b7ad;padding:.45rem}}
th {{background:#e7efeb}} td {{white-space:pre-wrap;min-width:4rem}}
@media print {{body {{margin:0;max-width:none}} .table {{overflow:visible}}
tr {{break-inside:avoid}} thead {{display:table-header-group}} h2 {{break-after:avoid}}}}
</style>
<main><h1>{title}</h1><p>产线范围　{scope}</p>
<p>{summary}。</p><p>结果仅对照两份保存时的未结清单。只在较早留档出现的记录，须结合处置单核实。</p>
<h2>原始留档</h2>{source_table}
{group("只在较早留档", result["earlier_only"])}
{group("只在较晚留档", result["later_only"])}
<h2>字段有变化（{len(result['changed'])}）</h2>{differences}
{limited}</main></html>'''
