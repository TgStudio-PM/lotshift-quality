import csv
import io
import tempfile
import unittest
from pathlib import Path

from quality import CHINESE_HEADERS, Conflict, Station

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
