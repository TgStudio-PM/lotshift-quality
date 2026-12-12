"""Replay the public quality handoff against an isolated local station."""
import argparse
import hashlib
import json
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from app import serve


def main():
    parser = argparse.ArgumentParser(description="使用临时工位复验交班 CSV 与签收")
    parser.add_argument("runner", type=Path, help="解压后的原型路径复验目录（v0.3.0+）")
    parser.add_argument("--output", type=Path, default=Path("handoff-evidence"), help="保留报告的目录")
    parser.add_argument("--browser", choices=("auto", "chrome", "msedge", "chromium"), default="auto")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    cli = args.runner.resolve() / "cli.js"
    node = shutil.which("node")
    if not node or not cli.is_file():
        parser.error("需要 Node.js 20+ 和含 cli.js 的原型路径复验运行包")
    with tempfile.TemporaryDirectory(prefix="lotshift-trial-") as directory:
        trial = Path(directory)
        server = serve(trial / "station.sqlite3", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            target = {"version": "本次演练工位", "baseUrl": f"http://127.0.0.1:{server.server_port}/",
                      "versionCheck": {"path": "app.js", "sha256": hashlib.sha256((root / "web/app.js").read_bytes()).hexdigest()}}
            targets = trial / "targets.json"
            targets.write_text(json.dumps([target], ensure_ascii=False), encoding="utf-8")
            command = [node, str(cli), "run", "--targets", str(targets), "--plan", str(root / "examples/quality-handoff-plan.json"),
                       "--output", str(args.output.resolve()), "--browser", args.browser, "--capture", "checks"]
            return subprocess.run(command).returncode
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
