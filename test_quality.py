import csv
import io
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from archive_comparison_report import comparison_report
from quality import CHINESE_HEADERS, Conflict, Station, restore_backup

HEADER = "record_id,line,lot,shift,inspector,sampled,defective,defect,inspected_on\n"
A = "A,L1,LOT-3,早,安,20,2,偏位,2026-12-10\n"
B = "B,L2,LOT-4,晚,米,14,0,,2026-12-10\n"


class QualityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"station.sqlite3"
        self.db = Station(self.path)

    def inspect(self, rows=A):
        return self.db.ingest(HEADER+rows)

    def act(self, action, rev, n=10, d=0):
        return self.db.act("A", dict(action=action, revision=rev, sampled=n, defective=d,
                                     note="抽样复核", operator="质量员"))

    def test_preview_does_not_write(self):
        self.assertEqual(self.db.ingest(HEADER+A+B, True), dict(added=2,repeated=0,issues=1))
        self.assertEqual(self.db.records(), [])

    def test_reimport_after_disposition_preserves_history(self):
        self.inspect(A+B+A)
        self.act("recheck",0)
        self.assertEqual(self.inspect(A+B), dict(added=0,repeated=2,issues=0))
        self.assertEqual(len(Station(self.path).history("A")), 1)

    def test_conflicting_row_rolls_back_entire_import(self):
        self.inspect()
        with self.assertRaisesRegex(Conflict, "第 3 行"):
            self.inspect(B+A.replace("偏位","划伤"))
        self.assertEqual([r["record_id"] for r in self.db.records()], ["A"])

    def test_conflict_inside_batch(self):
        with self.assertRaises(Conflict):
            self.inspect(A+A.replace("早","晚"))
        self.assertEqual(self.db.records(), [])

    def test_invalid_counts_and_missing_defect(self):
        for invalid in [A.replace("20,2","0,0"),A.replace("20,2","2,3"), A.replace("20,2","3.5,1"),A.replace("偏位","")]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.inspect(invalid)

    def test_recheck_and_signoff(self):
        self.inspect()
        with self.assertRaises(ValueError):
            self.act("close",0)
        self.assertEqual(self.act("recheck",0,8,1),"复检未过")
        with self.assertRaises(ValueError):
            self.act("close",1)
        self.assertEqual(self.act("recheck",1),"待确认")
        self.assertEqual(self.act("close",2),"已结单")
        with self.assertRaises(Conflict):
            self.act("recheck",3)
        self.assertEqual([e["kind"] for e in self.db.history("A")],["recheck","recheck","close"])

    def test_handoff_archives_preserve_original_csv_and_survive_backup(self):
        self.inspect(A + B.replace("14,0,,", "14,1,划伤,"))
        self.act("recheck", 0, 8, 0)
        slip = dict(request_id=str(uuid4()), operator="早班交班人", line="L1")
        expected = self.db.handoff("L1")
        archived = self.db.archive_handoff(slip)
        self.assertEqual(archived["record_count"], 1)
        self.assertEqual(self.db.archived_csv(archived["id"]), expected)
        self.assertNotIn("LOT-4", expected)
        self.act("close", 1, "", "")
        self.assertNotIn("LOT-3", self.db.handoff("L1"))
        self.assertEqual(self.db.archive_handoff(slip), archived)
        with self.assertRaises(Conflict):
            self.db.archive_handoff({**slip, "operator": "其他人"})
        new = self.db.archive_handoff({**slip, "request_id": str(uuid4())})
        self.assertEqual(new["record_count"], 0)
        self.assertNotIn("LOT-3", self.db.archived_csv(new["id"]))
        backup = self.path.with_name("backup.sqlite3")
        self.db.backup_to(backup)
        restored = self.path.with_name("restored.sqlite3")
        restore_backup(backup, restored)
        self.assertEqual(Station(restored).archived_csv(archived["id"]), expected)

    def test_compare_same_scope_archives_after_new_rechecks_and_signoff(self):
        b = B.replace(",L2,", ",L1,").replace("14,0,,", "14,1,划伤,")
        keep = A.replace("A,", "UNCHANGED,", 1)
        special = A.replace("A,", "=A,", 1)
        self.inspect(A + b + keep + special)
        earlier = self.db.archive_handoff(dict(request_id=str(uuid4()), operator="早班", line="L1"))
        old_csv = self.db.archived_csv(earlier["id"])
        self.act("recheck", 0, 8, 1)
        self.db.act("B", dict(action="recheck", revision=0, sampled=8, defective=0, operator="复检员", note="通过"))
        self.db.act("B", dict(action="close", revision=1, sampled="", defective="", operator="签收人", note="确认"))
        self.inspect(A.replace("A,", "NEW,", 1))
        later = self.db.archive_handoff(dict(request_id=str(uuid4()), operator="晚班<甲>", line="L1"))
        result = self.db.compare_archives(later["id"], earlier["id"], include_hashes=True)
        self.assertEqual(result["earlier"], earlier)
        self.assertEqual(result["later"], later)
        self.assertEqual([item["record_id"] for item in result["earlier_only"]], ["B"])
        self.assertEqual([item["record_id"] for item in result["later_only"]], ["NEW"])
        self.assertEqual([item["record_id"] for item in result["changed"]], ["A"])
        fields = {entry["column"]: (entry["before"], entry["after"]) for entry in result["changed"][0]["fields"]}
        self.assertEqual(fields["状态"], ("待复检", "复检未过"))
        self.assertEqual(fields["最近复检不良数"], ("", "1"))
        self.assertEqual(result["unchanged"], 1)
        self.assertEqual([item["record_id"] for item in result["earlier_ambiguous"]], ["'=A"])
        self.assertEqual([item["record_id"] for item in result["later_ambiguous"]], ["'=A"])
        self.assertEqual(self.db.archived_csv(earlier["id"]), old_csv)
        report = comparison_report(result)
        self.assertIn("晚班&lt;甲&gt;", report)
        self.assertIn("较早值", report)
        self.assertIn("最近复检不良数", report)
        self.assertIn(result["source_hashes"][0], report)
        self.assertIn("较早留档待核对记录号", report)
        self.assertNotIn("晚班<甲>", report)
        self.assertEqual(report, comparison_report(self.db.compare_archives(
            earlier["id"], later["id"], include_hashes=True)))

        other = self.db.archive_handoff(dict(request_id=str(uuid4()), operator="全部产线"))
        with self.assertRaisesRegex(ValueError, "相同产线范围"):
            self.db.compare_archives(earlier["id"], other["id"])
        with self.assertRaisesRegex(ValueError, "两份不同"):
            self.db.compare_archives(earlier["id"], earlier["id"])
        with self.assertRaises(LookupError):
            self.db.compare_archives(earlier["id"], 99_999)

    def test_handoff_archive_pages_are_reachable_after_new_insert(self):
        self.inspect()
        records = [
            self.db.archive_handoff(dict(request_id=str(uuid4()), operator="早班", line="L1"))
            for _ in range(21)
        ]
        current = self.db.archives(0)
        self.assertEqual(current["items"], list(reversed(records[1:])))
        self.db.archive_handoff(dict(request_id=str(uuid4()), operator="Next"))
        older = self.db.archives(current["next_before"])
        self.assertEqual(older, dict(items=records[:1], next_before=None))

    def test_find_archives_by_exact_id_line_or_operator_before_pagination(self):
        self.inspect(A+B)
        old = self.db.archive_handoff(dict(request_id=str(uuid4()), operator="Lin%夜班", line="L2"))
        recent = [
            self.db.archive_handoff(dict(request_id=str(uuid4()), operator="白班", line="L1"))
            for _ in range(21)
        ]
        self.assertNotIn(old, self.db.archives(0)["items"])
        self.assertEqual(self.db.archives(0, "#" + str(old["id"]))["items"], [old])
        self.assertEqual(self.db.archives(0, "lin%")["items"], [old])
        self.assertEqual(self.db.archives(0, "_")["items"], [])
        self.assertEqual(self.db.archives(0, "l2")["items"], [old])
        page = self.db.archives(0, "白班")
        self.assertEqual(page["items"], list(reversed(recent[1:])))
        self.assertEqual(self.db.archives(page["next_before"], "白班")["items"], recent[:1])


    def test_archive_date_filter_applies_local_day_boundaries_before_pagination(self):
        bounds = dict(date_start="2026-12-30T00:00:00+08:00", date_end="2026-12-31T00:00:00+08:00")
        scans = [
            ("2026-12-29T15:59:59+00:00", "早班"),
            ("2026-12-29T16:00:00+00:00", "早班"),
            *[("2026-12-30T07:00:00+00:00", "早班") for _ in range(20)],
            ("2026-12-30T15:59:59+00:00", "晚班"),
            ("2026-12-30T16:00:00+00:00", "早班"),
        ]
        saved = []
        for timestamp, operator in scans:
            with patch("quality.now", return_value=timestamp):
                saved.append(self.db.archive_handoff(dict(request_id=str(uuid4()), operator=operator)))
        page = self.db.archives(0, "早班", **bounds)
        self.assertEqual(page["items"], list(reversed(saved[2:22])))
        self.assertEqual(self.db.archives(page["next_before"], "早班", **bounds)["items"], saved[1:2])
        self.assertEqual(self.db.archives(0, f"#{saved[22]['id']}", **bounds)["items"], saved[22:23])
        self.assertEqual(self.db.archives(0, f"#{saved[23]['id']}", **bounds)["items"], [])
        with self.assertRaisesRegex(ValueError, "留档日期范围无效"):
            self.db.archives(0, date_start=bounds["date_start"])
        with self.assertRaisesRegex(ValueError, "留档日期范围无效"):
            self.db.archives(0, date_start=bounds["date_end"], date_end=bounds["date_start"])

    def test_inspection_date(self):
        with self.assertRaisesRegex(ValueError, "检验日期"):
            self.inspect(A.replace("2026-12-10", "2026-02-30"))

    def test_concurrent_windows_and_nonissue(self):
        self.inspect(A+B)
        self.act("recheck",0)
        with self.assertRaises(Conflict):
            self.act("recheck",0)
        with self.assertRaises(ValueError):
            self.db.act("B",dict(operator="安",note="复核",action="recheck",revision=0,sampled=6,defective=0))
        self.assertEqual(len(self.db.history("A")),1)

    def test_signoff_cannot_discard_new_measurements(self):
        self.inspect()
        self.act("recheck", 0, 10, 0)
        for n, d in [(10, 1), (20, 0)]:
            with self.subTest(n=n, d=d), self.assertRaisesRegex(ValueError, "请先登记复检"):
                self.act("close", 1, n, d)
        self.assertEqual(len(self.db.history("A")), 1)
        self.assertEqual(self.db.records()[0]["state"], "待确认")
        self.assertEqual(self.act("recheck", 1, 10, 1), "复检未过")

    def test_export_identifies_first_and_latest_recheck(self):
        self.inspect(A+A.replace("A,L1","C,L1"))
        self.act("recheck", 0, 8, 2)
        self.act("recheck", 1, 12, 0)
        rows = list(csv.DictReader(io.StringIO(self.db.handoff("L1").lstrip("\ufeff"))))
        self.assertEqual([r["记录号"] for r in rows], ["A","C"])
        checked, pending = rows
        self.assertEqual(checked["首检人"], "安")
        self.assertEqual(checked["最近复检时间（UTC）"], self.db.history("A")[-1]["created"])
        self.assertEqual((checked["最近复检件数"], checked["最近复检不良数"]), ("12","0"))
        self.assertEqual((pending["最近复检件数"], pending["最近复检不良数"]), ("",""))

    def test_handoff_scope_and_closure(self):
        self.inspect(A+B+A.replace("A,L1","C,L2"))
        self.act("recheck",0)
        def export(line):
            return list(csv.DictReader(io.StringIO(self.db.handoff(line).lstrip("\ufeff"))))
        self.assertEqual([r["记录号"] for r in export("L1")],["A"])
        self.assertEqual(export("L1")[0]["最近经办人"],"质量员")
        self.act("close",1)
        self.assertEqual([r["记录号"] for r in export("")],["C"])

    def test_bom_quoted_text_and_spreadsheet_export(self):
        self.db.ingest("\ufeff"+HEADER+A.replace("偏位",'"=X,Y"'))
        self.assertIn("'=X,Y", self.db.handoff())

    def test_reject_malformed_or_duplicate_header(self):
        for raw in [HEADER.replace("inspector","lot")+A, HEADER, HEADER+A.rstrip()+",extra\n"]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.db.ingest(raw)

    def test_translated_reordered_headers_deduplicate_original_row(self):
        names = list(CHINESE_HEADERS)
        row = A.strip().split(",")
        headers = [*reversed(names[:-1]), "inspected_on"]
        body = ",".join([*reversed(row[:-1]), row[-1]])
        self.assertEqual(self.db.ingest(",".join(headers) + "\n" + body)["added"], 1)
        self.assertEqual(self.db.ingest(HEADER + A)["repeated"], 1)
        for bad in [names + ["line"], [*names[:-1], "line"], [*names[:-1], "未知日期"]]:
            with self.subTest(headers=bad), self.assertRaisesRegex(ValueError, "表头"):
                self.db.ingest(",".join(bad) + "\n" + body)
        self.assertEqual(len(self.db.records()), 1)

    def test_online_backup_recovers_committed_history_independently(self):
        self.inspect()
        self.act("recheck", 0, 8, 0)
        snapshot = self.path.with_name("交班备份.sqlite3")
        with self.db.db() as editor:
            editor.execute("BEGIN IMMEDIATE")
            editor.execute("UPDATE inspections SET inspector='未提交' WHERE record_id='A'")
            self.db.backup_to(snapshot)
            editor.rollback()
        restored = Station(snapshot)
        self.assertEqual(restored.records(), self.db.records())
        self.assertEqual(restored.history("A"), self.db.history("A"))
        self.assertNotEqual(restored.records()[0]["inspector"], "未提交")
        restored.act("A", dict(revision=1, action="close", operator="接班人", note="签收备份版本"))
        self.assertEqual(restored.records()[0]["state"], "已结单")
        self.assertEqual(self.db.records()[0]["state"], "待确认")
        with self.assertRaises(FileExistsError):
            self.db.backup_to(snapshot)
        self.assertEqual(Station(snapshot).records()[0]["state"], "已结单")

    def test_restore_checks_source_format_and_wont_replace_existing_work(self):
        self.inspect()
        self.act("recheck",0,4,0)
        archive = self.path.with_name("原始备份.sqlite3")
        self.db.backup_to(archive)
        original = archive.read_bytes()
        destination = self.path.parent/"新工位 #1"/"工作副本.sqlite3"
        restore_backup(archive, destination)
        restored = Station(destination)
        self.assertEqual(restored.history("A"), self.db.history("A"))
        restored.act("A", dict(action="close",revision=1,operator="副本经办",note="核对"))
        with self.assertRaises(FileExistsError):
            restore_backup(archive, destination)
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(Station(destination).records()[0]["state"], "已结单")
        foreign = self.path.with_name("other.sqlite3")
        with closing(sqlite3.connect(foreign)) as db:
            db.execute("CREATE TABLE unrelated(name TEXT)")
        unused = destination.with_name("unused.sqlite3")
        with self.assertRaisesRegex(ValueError, "Lotshift"):
            restore_backup(foreign, unused)
        with self.assertRaises(FileNotFoundError):
            restore_backup(unused, unused)
        self.assertFalse(unused.exists())
