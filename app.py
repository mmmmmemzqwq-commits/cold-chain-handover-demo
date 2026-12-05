import argparse
import json
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from audit import AuditError, audit_csv
from trips import TripError, TripStore
from vehicles import VehicleError, VehicleStore

ROOT = Path(__file__).resolve().parent
MAX_REQUEST_BYTES = 6 * 1024 * 1024 + 4096
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/vehicles": ("vehicles.html", "text/html; charset=utf-8"),
    "/dispatch": ("dispatch.html", "text/html; charset=utf-8"),
    "/assets/main.css": ("assets/main.css", "text/css; charset=utf-8"),
    "/assets/main.js": ("assets/main.js", "text/javascript; charset=utf-8"),
    "/assets/vehicles.js": ("assets/vehicles.js", "text/javascript; charset=utf-8"),
    "/assets/dispatch.js": ("assets/dispatch.js", "text/javascript; charset=utf-8"),
    "/examples/handover-sample.csv": ("examples/handover-sample.csv", "text/csv; charset=utf-8"),
}


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def send_payload(self, status, mime, body):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def respond_json(self, status, obj):
        self.send_payload(status, "application/json; charset=utf-8",
                          json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def check_host(self):
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            allowed.update(("127.0.0.1", "localhost"))
        if self.headers.get("Host", "").lower() not in allowed:
            self.respond_json(403, {"code": "host", "message": "只接受本机地址。"})
            return False
        return True

    def read_json(self, limit):
        if self.headers.get_content_type() != "application/json":
            raise AuditError("request", "请求格式须为 application/json。", 415)
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdecimal():
            raise AuditError("request", "请求长度无效。")
        if len(length) > 8 or int(length) > limit:
            raise AuditError("size", "请求体超过大小限制。", 413)
        try:
            return json.loads(self.rfile.read(int(length)).decode("utf-8"))
        except (ValueError, RecursionError) as e:
            raise AuditError("request", "无法读取请求 JSON。") from e

    def vehicle_response(self, method, vehicle_id=None):
        store = self.server.vehicles
        try:
            if method == "GET":
                self.respond_json(200, {"vehicles": store.list_all()})
            else:
                record = store.save(self.read_json(8 * 1024), vehicle_id)
                self.respond_json(201 if method == "POST" else 200, record)
        except (VehicleError, AuditError) as e:
            self.respond_json(e.status, {"code": e.code, "message": str(e)})
        except (sqlite3.Error, OSError):
            self.respond_json(503, {"code": "storage", "message": "车辆数据暂不可用，请检查本地数据目录或稍后重试。"})

    def trip_response(self, action, trip_id=None, reading_id=None):
        store = self.server.trips
        try:
            if action == "list":
                data = {"trips": store.list_all()}
            elif action == "assist":
                data = store.assist(trip_id)
            elif action == "dispatch":
                data = store.dispatch(self.read_json(32 * 1024))
            else:
                data = store.act(trip_id, action, self.read_json(32 * 1024), reading_id)
            self.respond_json(201 if action in ("dispatch", "readings") else 200, data)
        except (TripError, AuditError) as e:
            self.respond_json(e.status, {"code": e.code, "message": str(e)})
        except (sqlite3.Error, OSError):
            self.respond_json(503, {"code": "storage", "message": "行程数据暂不可用。"})

    def do_GET(self):
        if not self.check_host():
            return
        path = self.path.partition("?")[0]
        if path == "/healthz":
            self.respond_json(200, {"status": "ok"})
            return
        if path == "/api/vehicles":
            self.vehicle_response("GET")
            return
        if path == "/api/trips":
            self.trip_response("list")
            return
        match = re.fullmatch(r"/api/trips/([1-9][0-9]{0,17})/assist", path)
        if match:
            self.trip_response("assist", int(match.group(1)))
            return
        asset = ASSETS.get(path)
        if asset is None:
            self.respond_json(404, {"code": "not_found", "message": "找不到请求的资源。"})
            return
        file, mime = asset
        self.send_payload(200, mime, (ROOT / file).read_bytes())

    def do_POST(self):
        if not self.check_host():
            return
        if self.path == "/api/vehicles":
            self.vehicle_response("POST")
            return
        if self.path == "/api/trips":
            self.trip_response("dispatch")
            return
        match = re.fullmatch(r"/api/trips/([1-9][0-9]{0,17})/(readings|arrive|unload|finish|annotate)", self.path)
        if match:
            self.trip_response(match.group(2), int(match.group(1)))
            return
        match = re.fullmatch(r"/api/trips/([1-9][0-9]{0,17})/readings/([1-9][0-9]{0,17})/review", self.path)
        if match:
            self.trip_response("review", int(match.group(1)), int(match.group(2)))
            return
        if self.path != "/api/audit":
            self.respond_json(404, {"code": "not_found", "message": "找不到请求的接口。"})
            return
        try:
            body = self.read_json(MAX_REQUEST_BYTES)
            if not isinstance(body, dict) or set(body) != {"csv", "lower", "upper"}:
                raise AuditError("request", "请求必须包含 csv、lower、upper 三个字段。")
            report = audit_csv(body["csv"], body["lower"], body["upper"])
        except AuditError as e:
            self.respond_json(e.status, {"code": e.code, "message": str(e)})
            return
        self.respond_json(200, report)

    def do_PUT(self):
        if not self.check_host():
            return
        match = re.fullmatch(r"/api/vehicles/([1-9][0-9]{0,17})", self.path)
        if match:
            self.vehicle_response("PUT", int(match.group(1)))
        else:
            self.respond_json(404, {"code": "not_found", "message": "找不到请求的接口。"})


def create_server(port=8000, db_path=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.vehicles = VehicleStore(db_path if db_path is not None else ROOT / "data" / "vehicles.sqlite3")
    server.trips = TripStore(server.vehicles)
    return server


def main():
    parser = argparse.ArgumentParser(description="冷链交接台：车辆台账与温度审核")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", type=Path, help="车辆 SQLite 文件；默认位于项目下的 data 目录")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口范围为 0–65535；0 表示自动分配。")
    try:
        server = create_server(args.port, args.db)
    except OSError:
        parser.exit(2, "端口不可用，请使用 --port 指定一个空闲本机端口。\n")
    with server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
