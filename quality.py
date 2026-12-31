"""Inspection records and exception handling for a single shift station."""
import csv
import io
import os
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
from uuid import UUID

FIELDS = ("record_id", "line", "lot", "shift", "inspector", "sampled", "defective", "defect", "inspected_on")
CHINESE_HEADERS = dict(zip(
    ("首检记录号", "产线", "批次", "班次", "首检人", "抽检件数", "不良件数", "缺陷说明", "检验日期"), FIELDS
))
STATES = ("待复检", "复检未过", "待确认", "已结单")


class Conflict(ValueError):
    pass


def _archive_records(archive):
    rows = {}
    ambiguous = []
    try:
        stream = io.StringIO(archive["content"].removeprefix("\ufeff"), newline="")
        reader = csv.reader(stream, strict=True)
        columns = next(reader, [])
        if len(set(columns)) != len(columns) or not {"产线", "批次", "记录号", "状态"} <= set(columns):
            raise ValueError("表头缺失或重复")
        for cells in reader:
            if len(cells) != len(columns):
                raise ValueError(f"第 {reader.line_num} 行列数不符")
            record = dict(zip(columns, cells))
            key = record["记录号"]
            if not key or key in rows:
                raise ValueError("记录号缺失或重复")
            # CSV prefixes a quote to formula-like values. A literal leading quote
            # can produce the same display text, so these IDs cannot be paired safely.
            if key.startswith("'") and key[1:].lstrip().startswith(("=", "+", "-", "@")):
                ambiguous.append(record)
            else:
                rows[key] = record
        if len(rows) + len(ambiguous) != archive["record_count"]:
            raise ValueError("记录数与留档不一致")
        return columns, rows, ambiguous
    except (ValueError, csv.Error) as error:
        raise ValueError(f"留档 #{archive['id']} 无法对照：{error}") from error


def _archive_item(record):
    return dict(record_id=record["记录号"], line=record["产线"], lot=record["批次"], state=record["状态"])


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def text(value, label, limit=180):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{label}须填写 1 至 {limit} 个字符")
    if any(ord(c) < 32 for c in value.strip()):
        raise ValueError(f"{label}含控制字符")
    return value.strip()


def counts(sampled, defective):
    values = []
    for val in (sampled, defective):
        raw = str(val).strip()
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 7:
            raise ValueError("抽检数与不良数须为整数")
        values.append(int(raw))
    n, d = values
    if not 1 <= n <= 1000000 or not 0 <= d <= n:
        raise ValueError("抽检数须为 1 至 1000000，不良数须在 0 至抽检数之间")
    return n, d


class ImportProblems:
    def __init__(self):
        self.rows = []
        self.has_invalid = False

    def add(self, line, message, *, conflict=False):
        self.rows.append((line, message))
        self.has_invalid = self.has_invalid or not conflict

    def check(self):
        if not self.rows:
            return
        messages = [message for _, message in sorted(self.rows, key=lambda item: item[0])]
        problem = (ValueError if self.has_invalid else Conflict)(messages[0])
        problem.import_details = dict(row_errors=messages[:20], error_count=len(messages))
        raise problem


def parse_csv(raw, problems=None):
    if not isinstance(raw, str):
        raise ValueError("请选择 UTF-8 CSV")
    reader = csv.reader(io.StringIO(raw.removeprefix("\ufeff"), newline=""), strict=True)
    try:
        headers = next(reader, [])
    except csv.Error as e:
        raise ValueError("CSV 表头无法解析，请检查引号是否成对、表头字段是否过长") from e
    canonical = [CHINESE_HEADERS.get(name.strip(), name.strip()) for name in headers]
    if len(canonical) != len(set(canonical)):
        raise ValueError("表头有重复列，同一字段的中英文列名只能保留一个")
    if len(canonical) != len(FIELDS) or set(canonical) != set(FIELDS):
        raise ValueError("表头应包含 " + "、".join(CHINESE_HEADERS) + "（也可使用对应的英文列名）")
    own_problems = problems is None
    if own_problems:
        problems = ImportProblems()
    rows = []
    read_count = 0
    next_line = reader.line_num + 1
    try:
        for values in reader:
            start_line, next_line = next_line, reader.line_num + 1
            if not values:
                continue
            read_count += 1
            if read_count > 10000:
                problems.add(start_line, f"CSV 第 {start_line} 行：每次最多 10000 条")
                break
            try:
                rows.append((start_line, _inspection_row(canonical, values)))
            except ValueError as error:
                problems.add(start_line, f"CSV 第 {start_line} 行：{error}")
    except csv.Error:
        location = f"第 {next_line} 行"
        if reader.line_num > next_line:
            location += f"起（读至第 {reader.line_num} 行）"
        problems.add(next_line, f"CSV {location}无法解析，请检查引号是否成对、字段是否过长")
    if own_problems:
        problems.check()
    if not rows and not problems.rows:
        raise ValueError("文件中没有抽检记录")
    return rows


def _inspection_row(columns, values):
    if len(values) != len(columns):
        raise ValueError("列数与表头不一致")
    source = dict(zip(columns, values))
    row = {name: text(source[name], name) for name in FIELDS[:5]}
    try:
        day = date.fromisoformat(source["inspected_on"])
        if day.isoformat() != source["inspected_on"]:
            raise ValueError
    except ValueError as error:
        raise ValueError("检验日期须为 YYYY-MM-DD") from error
    row["inspected_on"] = day.isoformat()
    n, d = counts(source["sampled"], source["defective"])
    description = source["defect"].strip()
    row.update(sampled=n, defective=d, defect=text(description, "缺陷描述") if d or description else "")
    return row


def save_snapshot(source, destination):
    if destination.exists():
        raise FileExistsError(f"目标文件已存在：{destination}")
    with tempfile.TemporaryDirectory(prefix=".lotshift-", dir=destination.parent) as folder:
        staged = Path(folder) / "snapshot.sqlite3"
        with closing(sqlite3.connect(staged)) as target:
            source.backup(target, pages=256)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("备份文件未通过 SQLite 完整性检查")
            if target.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("备份的处置记录与首检记录不一致")
        # Publish the completed file without replacing a concurrent writer's file.
        if os.name == "nt":
            os.rename(staged, destination)
        else:
            os.link(staged, destination)


def restore_backup(original, destination):
    uri = original.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        expected = {"inspections": {*FIELDS, "received", "state", "revision"},
                    "events": {"id", "record_id", "created", "kind", "operator", "note", "sampled", "defective"}}
        for table, fields in expected.items():
            columns = {r[1] for r in source.execute(f"PRAGMA table_info({table})")}
            if not fields.issubset(columns):
                raise ValueError("文件不含完整的 Lotshift 抽检和处置表")
        destination.parent.mkdir(parents=True, exist_ok=True)
        save_snapshot(source, destination)


class Station:
    def __init__(self, path):
        self.path = path
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inspections (
                    record_id TEXT PRIMARY KEY, line TEXT NOT NULL, lot TEXT NOT NULL,
                    shift TEXT NOT NULL, inspector TEXT NOT NULL, sampled INTEGER NOT NULL,
                    defective INTEGER NOT NULL, defect TEXT NOT NULL, inspected_on TEXT NOT NULL, received TEXT NOT NULL,
                    state TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, record_id TEXT NOT NULL REFERENCES inspections(record_id),
                    created TEXT NOT NULL, kind TEXT NOT NULL, operator TEXT NOT NULL,
                    note TEXT NOT NULL, sampled INTEGER, defective INTEGER);
                CREATE INDEX IF NOT EXISTS events_by_inspection ON events(record_id,id);
                CREATE TABLE IF NOT EXISTS handoff_archives (
                    id INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, line TEXT NOT NULL,
                    created TEXT NOT NULL, operator TEXT NOT NULL, record_count INTEGER NOT NULL,
                    content TEXT NOT NULL);
            """)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=8)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    def backup_to(self, destination):
        with self.db() as source:
            save_snapshot(source, destination)

    def ingest(self, raw, preview=False):
        problems = ImportProblems()
        rows = parse_csv(raw, problems)
        duplicate = issues = 0
        pending = {}
        with self.db() as db:
            db.execute("BEGIN" if preview else "BEGIN IMMEDIATE")
            for line_no, row in rows:
                key = row["record_id"]
                old = pending.get(key)
                if old is None:
                    old = db.execute("SELECT * FROM inspections WHERE record_id=?", (key,)).fetchone()
                if old is not None:
                    if any(old[f] != row[f] for f in FIELDS):
                        problems.add(line_no, f"CSV 第 {line_no} 行：记录号 {key} 内容冲突，本批未写入",
                                     conflict=True)
                    else:
                        duplicate += 1
                    continue
                pending[key] = row
                issues += int(row["defective"] > 0)
            problems.check()
            if not preview:
                for row in pending.values():
                    db.execute("INSERT INTO inspections VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                               (*[row[f] for f in FIELDS], now(), STATES[0] if row["defective"] else "抽检无异常"))
        return dict(added=len(pending), repeated=duplicate, issues=issues)

    def records(self):
        with self.db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM inspections ORDER BY inspected_on DESC,rowid DESC")]

    def inspection(self, key):
        with self.db() as db:
            # Read the state and its evidence from the same SQLite snapshot.
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM inspections WHERE record_id=?", (key,)).fetchone()
            if row is None:
                raise ValueError("记录不存在")
            events = db.execute("SELECT * FROM events WHERE record_id=? ORDER BY id", (key,))
            return dict(row), [dict(event) for event in events]

    def history(self, key):
        return self.inspection(key)[1]

    def act(self, key, data):
        operator = text(data.get("operator"), "经办人", 80)
        note = text(data.get("note"), "处置说明", 500)
        action = data.get("action")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM inspections WHERE record_id=?", (key,)).fetchone()
            if not row or not row["defective"]:
                raise ValueError("仅异常抽检记录可复检")
            if row["revision"] != data.get("revision"):
                raise Conflict("记录已被其他窗口修改，请刷新后核对")
            if row["state"] == STATES[3]:
                raise Conflict("该单已结单")
            n = d = None
            if action == "recheck":
                n, d = counts(data.get("sampled"), data.get("defective"))
                state = STATES[1] if d else STATES[2]
            elif action == "close" and row["state"] == STATES[2]:
                # Older clients may echo the last recorded counts when signing off.
                # A new measurement must be written as its own recheck event.
                if any(data.get(field) not in (None, "") for field in ("sampled", "defective")):
                    submitted = counts(data.get("sampled"), data.get("defective"))
                    latest = db.execute(
                        "SELECT sampled, defective FROM events WHERE record_id=? AND kind='recheck' ORDER BY id DESC LIMIT 1",
                        (key,),
                    ).fetchone()
                    if latest is None or submitted != tuple(latest):
                        raise ValueError("本次复检数量与已登记记录不同，请先登记复检")
                state = STATES[3]
            else:
                raise ValueError("取得零不良的复检记录后才能确认结单")
            db.execute("INSERT INTO events(record_id,created,kind,operator,note,sampled,defective) VALUES(?,?,?,?,?,?,?)",
                       (key, now(), action, operator, note, n, d))
            db.execute("UPDATE inspections SET state=?,revision=revision+1 WHERE record_id=?", (state, key))
        return state

    def handoff(self, line=""):
        with self.db() as db:
            content, _ = self._handoff_csv(db, line)
            return content

    @staticmethod
    def _handoff_csv(db, line):
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(("产线","批次","记录号","检验日期","原班次","缺陷","原抽检数","原不良数","状态","最近经办人","最近说明","下一步",
                         "首检人","最近复检时间（UTC）","最近复检件数","最近复检不良数"))
        actions = {STATES[0]:"安排复检", STATES[1]:"处理缺陷后再复检", STATES[2]:"核对复检证据并确认"}
        rows = db.execute("""SELECT i.*,e.operator,e.note,e.created AS rechecked_at,
                                e.sampled AS rechecked_samples,e.defective AS rechecked_defects FROM inspections i
            LEFT JOIN events e ON e.id=(SELECT MAX(id) FROM events WHERE record_id=i.record_id)
            WHERE i.defective>0 AND i.state!=? AND (?='' OR i.line=?) ORDER BY i.line,i.lot,i.record_id""",
                          (STATES[3],line,line))
        count = 0
        for row in rows:
            values = [row[k] for k in ("line","lot","record_id","inspected_on","shift","defect","sampled","defective","state","operator","note")]
            values.append(actions[row["state"]])
            values.extend(row[k] for k in ("inspector","rechecked_at","rechecked_samples","rechecked_defects"))
            writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in values])
            count += 1
        return "\ufeff" + buf.getvalue(), count

    def archive_handoff(self, data):
        request_id = text(data.get("request_id"), "留档请求号", 36)
        try:
            canonical = str(UUID(request_id))
        except ValueError as error:
            raise ValueError("留档请求号无效") from error
        if canonical != request_id:
            raise ValueError("留档请求号无效")
        operator = text(data.get("operator"), "交班人", 80)
        line = data.get("line", "")
        if line != "":
            line = text(line, "产线")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT id,line,created,operator,record_count
                FROM handoff_archives WHERE request_id=?""", (request_id,)).fetchone()
            if existing is not None:
                if (existing["operator"], existing["line"]) != (operator, line):
                    raise Conflict("同一留档请求的交班人或产线已变化，请重新提交")
                return dict(existing)
            if line and not db.execute("SELECT 1 FROM inspections WHERE line=? LIMIT 1", (line,)).fetchone():
                raise ValueError("该产线无抽检记录，请核对产线")
            content, count = self._handoff_csv(db, line)
            created = now()
            cur = db.execute("""INSERT INTO handoff_archives(request_id,line,created,operator,record_count,content)
                VALUES(?,?,?,?,?,?)""", (request_id, line, created, operator, count, content))
            return dict(id=cur.lastrowid, line=line, created=created, operator=operator, record_count=count)

    def archives(self, before, query="", *, date_start="", date_end=""):
        if date_start or date_end:
            try:
                boundaries = [
                    datetime.fromisoformat(value.removesuffix("Z") + "+00:00"
                                           if value.endswith("Z") else value)
                    for value in (date_start, date_end)
                ]
                if any(value.utcoffset() is None or value.microsecond for value in boundaries):
                    raise ValueError
                start, end = [value.astimezone(timezone.utc) for value in boundaries]
                if start >= end:
                    raise ValueError
                date_start, date_end = (value.isoformat(timespec="seconds") for value in (start, end))
            except (ValueError, OverflowError) as error:
                raise ValueError("留档日期范围无效") from error
        query = query.strip()
        if query:
            query = text(query, "查询内容", 80)
        digits = query.removeprefix("#")
        identifier = int(digits) if digits.isascii() and digits.isdecimal() and len(digits) <= 15 else None
        with self.db() as db:
            rows = db.execute("""
                SELECT id,line,created,operator,record_count FROM handoff_archives
                WHERE (:before=0 OR id<:before)
                  AND (:date_start='' OR (created>=:date_start AND created<:date_end))
                  AND (:query='' OR id=:identifier OR (
                      :exact=0 AND (
                        instr(lower(CASE WHEN line='' THEN '全部产线' ELSE line END),lower(:query))>0
                        OR instr(lower(operator),lower(:query))>0
                      )
                  ))
                ORDER BY id DESC LIMIT 21
            """, dict(before=before, query=query, identifier=identifier,
                      exact=int(query.startswith("#")), date_start=date_start, date_end=date_end)).fetchall()
        visible = [dict(row) for row in rows[:20]]
        cursor = visible[-1]["id"] if len(rows) > 20 else None
        return dict(items=visible, next_before=cursor)

    def compare_archives(self, first_id, second_id, *, include_hashes=False):
        if first_id == second_id:
            raise ValueError("请选择两份不同的交班留档")
        with self.db() as db:
            archives = db.execute(
                "SELECT id,line,created,operator,record_count,content "
                "FROM handoff_archives WHERE id IN (?,?) ORDER BY id", (first_id, second_id)
            ).fetchall()
        if len(archives) != 2:
            raise LookupError("找不到其中一份交班留档")
        earlier, later = archives
        if earlier["line"] != later["line"]:
            raise ValueError("请对照相同产线范围的交班留档")
        before_columns, before, before_ambiguous = _archive_records(earlier)
        after_columns, after, after_ambiguous = _archive_records(later)
        if set(before_columns) != set(after_columns):
            raise ValueError("两份留档的列不同，请分别下载原 CSV 核对")
        changed = []
        unchanged = 0
        for key, old in before.items():
            if key not in after:
                continue
            new = after[key]
            fields = [
                dict(column=column, before=old[column], after=new[column])
                for column in before_columns if old[column] != new[column]
            ]
            if fields:
                changed.append({**_archive_item(new), "fields": fields})
            else:
                unchanged += 1
        metadata = [dict(item) for item in archives]
        for entry in metadata:
            del entry["content"]
        comparison = dict(
            earlier=metadata[0], later=metadata[1],
            earlier_only=[_archive_item(v) for k, v in before.items() if k not in after],
            later_only=[_archive_item(v) for k, v in after.items() if k not in before],
            changed=changed, unchanged=unchanged,
            earlier_ambiguous=list(map(_archive_item, before_ambiguous)),
            later_ambiguous=list(map(_archive_item, after_ambiguous)),
        )
        if include_hashes:
            comparison["source_hashes"] = [
                sha256(item["content"].encode("utf-8")).hexdigest() for item in archives
            ]
        return comparison

    def archived_csv(self, archive_id):
        with self.db() as db:
            row = db.execute("SELECT content FROM handoff_archives WHERE id=?", (archive_id,)).fetchone()
        return row["content"] if row is not None else None
