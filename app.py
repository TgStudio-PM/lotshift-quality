"""Start a local quality station with Python's standard library."""
import argparse
import json
import shutil
import sqlite3
import tempfile
import webbrowser
from datetime import datetime, timezone
from threading import Thread
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

from archive_comparison_report import comparison_report
from inspection_report import inspection_report
from quality import CHINESE_HEADERS, Conflict, Station, now, restore_backup

ROOT = Path(__file__).resolve().parent
ASSETS = {"/favicon.svg": ("web/favicon.svg", "image/svg+xml"), "/": ("web/index.html", "text/html"), "/app.js": ("web/app.js", "text/javascript"),
          "/style.css": ("web/style.css", "text/css"), "/sample.csv": ("examples/shift.csv", "text/csv")}


class Handler(BaseHTTPRequestHandler):
    def headers_for(self, status, size, content_type, filename=None, display_name=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if filename:
            disposition = f'attachment; filename="{filename}"'
            if display_name:
                disposition += "; filename*=UTF-8''" + quote(display_name, safe="")
            self.send_header("Content-Disposition", disposition)
        self.end_headers()

    def send(self, status, content, kind, filename=None, display_name=None):
        self.headers_for(status, len(content), kind + "; charset=utf-8", filename, display_name)
        self.wfile.write(content)

    def result(self, value, status=200):
        self.send(status, json.dumps(value, ensure_ascii=False).encode(), "application/json")

    def local(self):
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = self.headers.get("Host")
        if host not in allowed or self.headers.get("Origin") not in (None, "http://" + host):
            self.result({"error": "请使用启动窗口给出的本机地址"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def send_backup(self):
        with tempfile.TemporaryDirectory(prefix="lotshift-backup-") as directory:
            snapshot = Path(directory) / "station.sqlite3"
            try:
                self.server.station.backup_to(snapshot)
            except (OSError, sqlite3.Error, ValueError):
                self.result({"error": "未能生成完整备份，请检查可用磁盘空间并重试"}, 503)
                return
            filename = datetime.now(timezone.utc).strftime("lotshift-%Y%m%dT%H%M%S%fZ.sqlite3")
            with snapshot.open("rb") as source:
                self.headers_for(200, snapshot.stat().st_size, "application/vnd.sqlite3", filename)
                try:
                    shutil.copyfileobj(source, self.wfile, length=128 * 1024)
                except (BrokenPipeError, ConnectionResetError):
                    return

    def do_GET(self):
        if not self.local():
            return
        url = urlsplit(self.path)
        args = parse_qs(url.query)
        station = self.server.station
        if url.path in ASSETS:
            file, kind = ASSETS[url.path]
            self.send(200, (ROOT / file).read_bytes(), kind)
        elif url.path == "/api/draft-session":
            self.result({"scope": self.server.draft_scope})
        elif url.path == "/api/records":
            self.result(station.records())
        elif url.path in ("/api/inspection", "/api/events"):
            try:
                record, events = station.inspection(args.get("id", [""])[0])
                self.result({"record": record, "events": events} if url.path == "/api/inspection" else events)
            except ValueError as e:
                self.result({"error": str(e)}, 404)
        elif url.path == "/api/handoffs":
            before = args.get("before", ["0"])[0]
            if not before.isascii() or not before.isdecimal() or len(before) > 15:
                self.result({"error": "留档分页位置无效"}, 400)
                return
            try:
                self.result(station.archives(
                    int(before), args.get("q", [""])[0],
                    date_start=args.get("date_start", [""])[0], date_end=args.get("date_end", [""])[0],
                ))
            except ValueError as error:
                self.result({"error": str(error)}, 400)
        elif url.path in ("/api/handoff-comparison", "/handoff-comparison.html"):
            ids = [args.get(key, [""])[0] for key in ("first", "second")]
            if any(not value.isascii() or not value.isdecimal() or len(value) > 15 for value in ids):
                self.result({"error": "请选择两份有效的交班留档"}, 400)
                return
            try:
                for_download = url.path.endswith(".html")
                comparison = station.compare_archives(int(ids[0]), int(ids[1]), include_hashes=for_download)
                if for_download:
                    old, new = comparison["earlier"]["id"], comparison["later"]["id"]
                    self.send(200, comparison_report(comparison).encode(), "text/html",
                              f"handoff-comparison-{old}-{new}.html", f"交班留档对照-{old}-{new}.html")
                else:
                    self.result(comparison)
            except LookupError as error:
                self.result({"error": str(error)}, 404)
            except ValueError as error:
                self.result({"error": str(error)}, 400)
        elif url.path == "/handoff-archive.csv":
            identifier = args.get("id", [""])[0]
            content = None
            if identifier.isascii() and identifier.isdecimal() and len(identifier) <= 15:
                content = station.archived_csv(int(identifier))
            if content is None:
                self.result({"error": "找不到这份交班留档"}, 404)
                return
            self.send(200, content.encode(), "text/csv", f"shift-handoff-{int(identifier)}.csv")
        elif url.path == "/station-backup.sqlite3":
            self.send_backup()
        elif url.path == "/inspection.html":
            try:
                record, events = station.inspection(args.get("id", [""])[0])
            except ValueError as e:
                self.result({"error": str(e)}, 404)
                return
            body = inspection_report(record, events, now()).encode()
            self.send(200, body, "text/html", "inspection-record.html", f"批次处置单-{record['record_id']}.html")
        elif url.path == "/template.csv":
            template = ("\ufeff" + ",".join(CHINESE_HEADERS) + "\r\n").encode()
            self.send(200, template, "text/csv", "inspection-template.csv", "抽检空白模板.csv")
        elif url.path == "/handoff.csv":
            self.send(200, station.handoff(args.get("line", [""])[0]).encode(), "text/csv", "shift-handoff.csv")
        else:
            self.result({"error":"未找到资源"}, 404)

    def do_POST(self):
        if not self.local():
            return
        if self.headers.get_content_type() != "application/json":
            self.result({"error": "需要 JSON"}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4_000_000:
                raise ValueError("单次请求上限 4 MB")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("请求应为对象")
            if self.path in ("/api/preview", "/api/import"):
                self.result(self.server.station.ingest(data.get("csv"), self.path == "/api/preview"))
            elif self.path == "/api/handoffs":
                self.result(self.server.station.archive_handoff(data))
            elif self.path == "/api/action":
                self.result({"state": self.server.station.act(data.get("id"), data)})
            else:
                self.result({"error": "未找到操作"}, 404)
        except Conflict as e:
            self.result({"error":str(e), **getattr(e, "import_details", {})}, 409)
        except (ValueError, TypeError) as e:
            self.result({"error":str(e), **getattr(e, "import_details", {})}, 400)


def serve(db_path, port):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.station = Station(db_path)
    server.draft_scope = uuid4().hex
    return server


def open_station(url):
    try:
        if webbrowser.open(url):
            return
    except (OSError, webbrowser.Error):
        pass
    print(f"请在本机浏览器打开 {url}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="产线质检交班台")
    parser.add_argument("--db", type=Path, help="工位数据库路径")
    parser.add_argument("--restore-from", type=Path, help="从备份创建新的 --db 工作副本")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="启动后打开本机浏览器")
    args = parser.parse_args()
    if args.restore_from:
        if args.db is None:
            parser.error("恢复时请用 --db 指定新的工作文件")
        try:
            restore_backup(args.restore_from, args.db)
        except (OSError, sqlite3.Error, ValueError) as e:
            parser.exit(1, f"恢复失败：{e}\n")
        print(f"已创建工位副本：{args.db.resolve()}", flush=True)
    if args.db is None:
        args.db = Path.home()/".lotshift-quality"/"station.sqlite3"
    try:
        server = serve(args.db, args.port)
    except OSError as e:
        parser.exit(1, f"启动失败：{e}。端口被占用时可添加 --port 0 自动选择。\n")
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Lotshift | {url} | {args.db.resolve()}", flush=True)
    if args.open:
        Thread(target=open_station, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
