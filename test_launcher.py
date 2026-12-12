"""Exercise the Windows entry point while capturing the default-browser request."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import urlopen


@unittest.skipUnless(os.name == "nt", "Windows command launcher")
class WindowsLauncherTest(unittest.TestCase):
    def test_opens_live_station_on_allocated_port(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory(prefix="Lotshift station ") as temp:
            folder = Path(temp)
            # Replace only the external browser. The real server and database still run.
            (folder / "sitecustomize.py").write_text(
                "import _thread, os, time, webbrowser\n"
                "from pathlib import Path\n"
                "def capture(url):\n"
                "    folder = Path(os.environ['STATION_TEST_FOLDER'])\n"
                "    pending = folder / 'opened.tmp'\n"
                "    pending.write_text(url, encoding='ascii')\n"
                "    pending.replace(folder / 'opened')\n"
                "    while not (folder / 'finished').exists(): time.sleep(0.05)\n"
                "    _thread.interrupt_main()\n"
                "    return True\n"
                "webbrowser.open = capture\n", encoding="utf-8")
            database = folder / "custom station.sqlite3"
            env = dict(os.environ, PYTHONPATH=temp, STATION_TEST_FOLDER=temp)
            with (folder / "launch.log").open("wb") as log:
                process = subprocess.Popen(
                    ["cmd.exe", "/d", "/c", "Start-Lotshift.cmd", "--db", str(database)],
                    cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                try:
                    deadline = time.monotonic() + 15
                    marker = folder / "opened"
                    while not marker.exists() and time.monotonic() < deadline and process.poll() is None:
                        time.sleep(0.05)
                    self.assertTrue(marker.exists(), (folder / "launch.log").read_bytes())
                    url = marker.read_text(encoding="ascii")
                    self.assertRegex(url, r"^http://127\.0\.0\.1:\d+$")
                    with urlopen(url + "/api/records", timeout=5) as response:
                        self.assertEqual(response.read(), b"[]")
                    self.assertTrue(database.is_file())
                finally:
                    (folder / "finished").touch()
                    process.wait(timeout=10)
                self.assertEqual(process.returncode, 0)
