import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from app import create_server

EXAMPLE = {"plate": "沪A12345", "vehicle_type": "truck", "capacity_kg": 2500,
           "status": "available", "note": "示例"}


class VehicleTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="cold-chain-vehicles-")
        self.addCleanup(scratch.cleanup)
        self.database = Path(scratch.name) / "vehicles.sqlite3"
        self.http = build_opener(ProxyHandler({}))

    @contextmanager
    def server(self):
        with create_server(0, db_path=self.database) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                thread.join(3)

    def call(self, base, path="/api/vehicles", method="GET", body=None, headers=None):
        raw = None if body is None else json.dumps(body).encode()
        req = Request(base + path, data=raw, method=method,
                      headers={"Content-Type": "application/json", **(headers or {})})
        with self.http.open(req, timeout=3) as response:
            return response.status, json.load(response)

    def test_register_edit_and_persist_across_restart(self):
        with self.server() as base:
            self.assertEqual(self.call(base), (200, {"vehicles": []}))
            code, vehicle = self.call(base, method="POST", body=EXAMPLE)
            self.assertEqual(code, 201)
            self.assertEqual(vehicle["plate"], "沪A12345")
            self.assertRegex(vehicle["registered_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
            code, updated = self.call(
                base, f"/api/vehicles/{vehicle['id']}", "PUT",
                {**EXAMPLE, "status": "maintenance", "capacity_kg": None, "note": "待保养"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(updated["registered_at"], vehicle["registered_at"])
        with self.server() as base:
            self.assertEqual(self.call(base)[1]["vehicles"], [updated])
            self.assertEqual(updated["status"], "maintenance")
            self.assertIsNone(updated["capacity_kg"])
            self.assertEqual(updated["note"], "待保养")

    def test_plate_normalization_blocks_duplicates_on_add_and_edit(self):
        with self.server() as base:
            _, first = self.call(base, method="POST", body=EXAMPLE)
            _, second = self.call(base, method="POST", body={**EXAMPLE, "plate": "沪B23456"})
            for method, route in [("POST", "/api/vehicles"), ("PUT", f"/api/vehicles/{second['id']}")]:
                with self.subTest(method=method), self.assertRaises(HTTPError) as err:
                    self.call(base, route, method, {**EXAMPLE, "plate": " 沪ａ · 12345 "})
                with err.exception as response:
                    self.assertEqual(response.code, 409)
                    self.assertEqual(json.load(response)["code"], "duplicate_plate")
            self.assertEqual({r["plate"] for r in self.call(base)[1]["vehicles"]},
                             {first["plate"], second["plate"]})

    def test_bad_input_and_unknown_id_are_rejected_without_writes(self):
        with self.server() as base:
            for key, value in [("plate", "<bad>"), ("capacity_kg", -5), ("capacity_kg", True),
                               ("vehicle_type", "???"), ("status", "unknown"), ("note", "x" * 201)]:
                with self.subTest(key=key, value=value), self.assertRaises(HTTPError) as err:
                    self.call(base, method="POST", body={**EXAMPLE, key: value})
                with err.exception as response:
                    self.assertEqual(response.code, 400)
            with self.assertRaises(HTTPError) as err:
                self.call(base, "/api/vehicles/999", "PUT", EXAMPLE)
            with err.exception as response:
                self.assertEqual(response.code, 404)
            self.assertEqual(self.call(base)[1]["vehicles"], [])

    def test_local_host_and_fixed_static_paths(self):
        with self.server() as base:
            with self.http.open(base + "/vehicles", timeout=3) as response:
                self.assertIn("车辆台账", response.read().decode("utf-8"))
            with self.assertRaises(HTTPError) as err:
                self.call(base, method="POST", body=EXAMPLE, headers={"Host": "not-local.test"})
            with err.exception as response:
                self.assertEqual(response.code, 403)
            with self.assertRaises(HTTPError) as err:
                self.call(base, "/data/vehicles.sqlite3")
            with err.exception as response:
                self.assertEqual(response.code, 404)
            self.assertEqual(self.call(base)[1]["vehicles"], [])


if __name__ == "__main__":
    unittest.main()
