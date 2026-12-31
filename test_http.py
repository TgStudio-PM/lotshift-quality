import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import serve
from quality import Station


class StationHTTPTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.server = serve(Path(cls.directory.name) / "station.sqlite3", 0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.directory.cleanup()

    def post(self, route, body):
        request = Request(self.url + route, data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"})
        with urlopen(request) as response:
            return json.load(response)

    def test_public_sample_to_real_handoff(self):
        with urlopen(self.url + "/sample.csv") as response:
            data = response.read().decode()
        body = {"csv": data}
        self.assertEqual(self.post("/api/preview", body)["issues"], 3)
        self.assertEqual(self.post("/api/import", body)["added"], 5)
        decision = {"id": "INS-107", "action": "recheck", "revision": 0,
                    "operator": "示例人员", "note": "已复检", "sampled": 8, "defective": 0}
        self.assertEqual(self.post("/api/action", decision)["state"], "待确认")
        with self.assertRaises(HTTPError) as stale:
            self.post("/api/action", decision)
        self.assertEqual(stale.exception.code, 409)
        with urlopen(self.url + "/handoff.csv") as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertIn("已复检", response.read().decode("utf-8-sig"))

    def test_preview_lists_row_errors_together_without_partial_import(self):
        header = "record_id,line,lot,shift,inspector,sampled,defective,defect,inspected_on\n"
        seed = "ERR-EXISTING,L1,B1,day,Lin,8,0,,2026-12-20\n"
        self.post("/api/import", {"csv": header + seed})
        data = (header + seed.replace(",B1,", ",OTHER,") +
                "ERR-QTY,L1,B2,day,Lin,0,1,label,2026-12-20\n" +
                "ERR-DAY,L1,B3,day,Lin,8,1,label,2026-02-30\n" +
                "ERR-GOOD,L1,B4,day,Lin,8,1,label,2026-12-20\n")
        with urlopen(self.url + "/api/records") as response:
            before = json.load(response)
        for endpoint in ("/api/preview", "/api/import"):
            with self.subTest(endpoint=endpoint), self.assertRaises(HTTPError) as failure:
                self.post(endpoint, {"csv": data})
            self.assertEqual(failure.exception.code, 400)
            errors = json.load(failure.exception)
            self.assertEqual(errors["error_count"], 3)
            self.assertIn("第 2 行：记录号 ERR-EXISTING", errors["row_errors"][0])
            self.assertIn("第 3 行：抽检数", errors["row_errors"][1])
            self.assertIn("第 4 行：检验日期", errors["row_errors"][2])
            with urlopen(self.url + "/api/records") as response:
                self.assertEqual(json.load(response), before)
        with self.assertRaises(HTTPError) as many:
            self.post("/api/preview", {"csv": header + ("过短\n" * 23)})
        excess = json.load(many.exception)
        self.assertEqual(excess["error_count"], 23)
        self.assertEqual(len(excess["row_errors"]), 20)
        self.assertIn("第 21 行", excess["row_errors"][-1])

    def test_invalid_csv_returns_actionable_error(self):
        with self.assertRaises(HTTPError) as failure:
            self.post("/api/import", {"csv": "unrelated"})
        self.assertEqual(failure.exception.code, 400)
        self.assertIn("表头", json.load(failure.exception)["error"])

    def test_broken_header_on_preview_and_import(self):
        records = self.url + "/api/records"
        with urlopen(records) as response:
            before = json.load(response)
        for route in ("/api/preview", "/api/import"):
            with self.subTest(route=route), self.assertRaises(HTTPError) as failure:
                self.post(route, {"csv": '"record_id,line\nA,L1'})
            self.assertEqual(failure.exception.code, 400)
            self.assertIn("引号", json.load(failure.exception)["error"])
        with urlopen(records) as response:
            self.assertEqual(json.load(response), before)


    def test_broken_quoted_record_reports_the_bad_line_and_writes_nothing(self):
        header = "record_id,line,lot,shift,inspector,sampled,defective,defect,inspected_on"
        data = header + '\nCSV-OK,L1,L-1,day,Lin,12,1,mark,2026-12-29\nCSV-BAD,L1,L-2,day,Lin,12,1,"open'
        with urlopen(self.url + "/api/records") as response:
            before = json.load(response)
        for route in ("/api/preview", "/api/import"):
            for document, location in (
                (data, "第 3 行无法解析"),
                (data.replace("\nCSV-BAD", "\n\nCSV-BAD") + "\ncontinuation", "第 4 行起（读至第 5 行）"),
            ):
                with self.subTest(route=route, location=location), self.assertRaises(HTTPError) as failure:
                    self.post(route, {"csv": document})
                self.assertEqual(failure.exception.code, 400)
                error = json.load(failure.exception)["error"]
                self.assertIn(location, error)
                self.assertIn("引号", error)
        with urlopen(self.url + "/api/records") as response:
            self.assertEqual(json.load(response), before)

    def test_disposition_record_is_scoped_and_preserves_text(self):
        key = "REPORT-A"
        header = "record_id,line,lot,shift,inspector,sampled,defective,defect,inspected_on"
        self.post("/api/import", {"csv": header + "\nREPORT-A,Line-A,Lot-ABC,night,Lin,9,2,A < B & C,2026-12-12"})
        with urlopen(self.url + "/inspection.html?id=" + key) as response:
            self.assertEqual(response.headers.get_content_type(), "text/html")
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertIn(key, response.headers["Content-Disposition"])
            saved = response.read().decode()
        self.assertIn("A &lt; B &amp; C", saved)
        self.assertIn("尚无复检或结单记录", saved)
        change = dict(id=key, revision=0, action="recheck", sampled=8, defective=0,
                      note="尺寸 < 2 & 已核对", operator="Next shift")
        self.post("/api/action", change)
        with urlopen(self.url + "/inspection.html?id=" + key) as response:
            current = response.read().decode()
        self.assertIn("尺寸 &lt; 2 &amp; 已核对", current)
        self.assertIn("<td>8</td><td>0</td>", current)
        self.assertNotIn("Next shift", saved)
        with self.assertRaises(HTTPError) as missing:
            urlopen(self.url + "/inspection.html?id=missing")
        self.assertEqual(missing.exception.code, 404)

    def test_downloaded_backup_opens_with_another_station(self):
        header = "record_id,line,lot,shift,inspector,sampled,defective,defect,inspected_on"
        self.post("/api/import", {"csv": header + "\nBKP,Other line,B-09,day,A,12,1,label,2026-12-12"})
        self.post("/api/action", dict(id="BKP",revision=0,action="recheck",sampled=4,defective=0,operator="B",note="复查完成"))
        with urlopen(self.url + "/station-backup.sqlite3") as response:
            data = response.read()
            self.assertEqual(response.headers.get_content_type(), "application/vnd.sqlite3")
            self.assertRegex(response.headers["Content-Disposition"], r"lotshift-\d{8}T\d+Z\.sqlite3")
            self.assertEqual(len(data), int(response.headers["Content-Length"]))
        self.assertTrue(data.startswith(b"SQLite format 3\x00"))
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "接收工位.sqlite3"
            file.write_bytes(data)
            restored = Station(file)
            self.assertIn("BKP", [row["record_id"] for row in restored.records()])
            self.assertEqual(restored.history("BKP")[0]["note"], "复查完成")
