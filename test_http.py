import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import serve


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
