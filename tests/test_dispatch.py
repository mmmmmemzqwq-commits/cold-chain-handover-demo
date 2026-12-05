import json
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from app import create_server


VEHICLE = {"plate": "SIM-101", "vehicle_type": "truck", "capacity_kg": 2500,
           "status": "available", "note": ""}
LOT = {"batch_id": "BX-1", "product": "模拟货物", "qty": "10", "unit": "箱",
       "weight_kg": "25.5", "lower_c": "0", "upper_c": "4"}


class DispatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="cold-chain-dispatch-tests-")
        self.addCleanup(tmp.cleanup)
        self.server = create_server(0, db_path=Path(tmp.name) / "ops.sqlite3")
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.http = build_opener(ProxyHandler({}))
        self.when = datetime(2026, 11, 19, 3, 0, tzinfo=timezone.utc)
        self.server.trips.clock = lambda: self.when

    def call(self, path, data=None, method=None):
        body = None if data is None else json.dumps(data).encode()
        request = Request(self.base + path, data=body, method=method,
                          headers={"Content-Type": "application/json"})
        with self.http.open(request, timeout=4) as response:
            return response.status, json.load(response)

    def error(self, status, code, path, data, method=None):
        with self.assertRaises(HTTPError) as result:
            self.call(path, data, method)
        with result.exception as response:
            self.assertEqual((response.code, json.load(response)["code"]), (status, code))

    def vehicle(self, capacity=2500):
        return self.call("/api/vehicles", {**VEHICLE, "capacity_kg": capacity})[1]

    def payload(self, v, **kwargs):
        return {"vehicle_id": v["id"], "origin": "模拟仓", "destination": "模拟门店",
                "cargo": [LOT], "sample_minutes": 15, "probe": "前舱 P01", "simulated": True, **kwargs}

    def dispatch(self, **kwargs):
        v = self.vehicle()
        payload = self.payload(v, **kwargs)
        status, trip = self.call("/api/trips", payload)
        self.assertEqual(status, 201)
        return v, payload, trip, f"/api/trips/{trip['id']}"

    def reading(self, deg, key, source="replay", observed=None):
        return {"temp_c": deg, "event_key": key, "note": "", "source": source,
                "observed_at": (observed or self.when).isoformat()}

    def unload(self, path):
        self.call(path + "/arrive", {"operator": "调度员", "note": "门店到货"})
        return self.call(path + "/unload", {"operator": "卸货员", "note": ""})[1]

    def receipt(self, decision="accept", qty="10", reason=""):
        return {"receiver": "收货员", "items": [{"batch_id": "BX-1", "received_qty": qty,
                                                "decision": decision, "note": reason}]}

    def test_load_gate_and_snapshot(self):
        v = self.vehicle()
        path = "/api/trips"
        self.error(409, "overweight", path, self.payload(v, cargo=[{**LOT, "weight_kg": "2500.01"}]))
        self.error(409, "capacity_unverified", path, self.payload(v, cargo=[{**LOT, "weight_kg": ""}]))
        self.error(400, "incompatible_range", path, self.payload(v, cargo=[
            LOT, {**LOT, "batch_id": "BX-2", "lower_c": "-20", "upper_c": "-18"}]))
        self.error(400, "duplicate_batch", path, self.payload(v, cargo=[LOT, LOT]))
        self.assertEqual(self.call("/api/vehicles")[1]["vehicles"][0]["status"], "available")
        self.assertEqual(self.call(path)[1]["trips"], [])
        _, t = self.call(path, self.payload(v, cargo=[{**LOT, "weight_kg": "2474.5"},
                            {**LOT, "batch_id": "BX-2", "lower_c": "2"}]))
        self.assertEqual((t["capacity_snapshot_kg"], t["total_weight_kg"], t["lower_c"], t["upper_c"]),
                         (2500, "2500", "2", "4"))
        self.error(409, "vehicle_busy", path, self.payload(v))
        self.error(409, "vehicle_busy", f"/api/vehicles/{v['id']}", VEHICLE, "PUT")
        self.call(f"/api/vehicles/{v['id']}", {**VEHICLE, "capacity_kg": 800, "status": "in_transit"}, "PUT")
        self.assertEqual(self.call(path)[1]["trips"][0]["capacity_snapshot_kg"], 2500)

    def test_unknown_vehicle_capacity_blocks_dispatch(self):
        self.error(409, "capacity_unverified", "/api/trips", self.payload(self.vehicle(None)))

    def test_group_dedupe_preserves_readings_and_review(self):
        _, _, _, path = self.dispatch()
        first = self.reading("5.1", "replay-1")
        _, t = self.call(path + "/readings", first)
        self.call(path + "/readings", first)
        self.error(409, "reading_conflict", path + "/readings", {**first, "temp_c": "5.2"})
        self.when += timedelta(minutes=5)
        _, t = self.call(path + "/readings", self.reading("5.9", "replay-2"))
        self.assertEqual(len(t["readings"]), 2)
        self.assertEqual(t["open_alerts"], 1)
        self.assertEqual(len(t["incidents"][0]["reading_ids"]), 2)
        self.assertEqual(t["readings"][0]["source"], "replay")
        self.assertEqual(t["readings"][0]["probe"], "前舱 P01")
        self.assertIn("observed_at", t["readings"][0])
        self.assertIn("recorded_at", t["readings"][0])
        action = f"/readings/{t['incidents'][0]['id']}/review"
        reading_ids = t["incidents"][0]["pending_reading_ids"]
        review = {"operator": "值班员", "note": "复核探头并调整制冷", "reading_ids": reading_ids}
        self.error(409, "review_changed", path + action, {**review, "reading_ids": reading_ids[:1]})
        _, t = self.call(path + action, review)
        self.assertEqual(t["open_alerts"], 0)
        self.assertEqual(t["events"][-1]["kind"], "review")
        self.error(409, "already_reviewed", path + action, {**review, "note": "不覆盖"})
        self.when += timedelta(minutes=2)
        _, t = self.call(path + "/readings", self.reading("5.4", "replay-3"))
        self.assertEqual(t["open_alerts"], 1)
        self.assertEqual(t["readings"][0]["review_note"], "复核探头并调整制冷")
        _, packet = self.call(path + "/assist")
        self.assertIs(packet["external_request_sent"], False)
        self.assertIs(packet["manual_confirmation_required"], True)
        self.assertEqual(packet["facts"]["cargo"][0]["batch_id"], "BX-1")
        self.assertEqual(packet["facts"]["reading_summary"]["open_alerts"], 1)
        self.assertIn("读数 ID", packet["prompt"])

    def test_late_readings_gap_and_mode_isolation(self):
        _, _, trip, path = self.dispatch(simulated=False)
        self.assertEqual(trip["monitoring"]["state"], "no_readings")
        self.error(400, "source", path + "/readings", self.reading("3", "mock"))
        start = self.when
        self.call(path + "/readings", self.reading("3", "real-1", "manual"))
        self.when += timedelta(minutes=26)
        self.assertEqual(self.call("/api/trips")[1]["trips"][0]["monitoring"]["state"], "stale")
        _, t = self.call(path + "/readings", self.reading("3", "real-3", "manual"))
        self.assertEqual(t["monitoring"]["state"], "gap")
        _, t = self.call(path + "/readings", self.reading("3", "real-2", "manual", start + timedelta(minutes=13)))
        self.assertEqual(t["monitoring"]["state"], "covered")
        self.assertEqual([r["event_key"] for r in t["readings"]], ["real-1", "real-2", "real-3"])
        self.assertNotEqual(t["readings"][1]["observed_at"], t["readings"][1]["recorded_at"])

    def test_accept_needs_arrival_unload_and_complete_evidence(self):
        v, _, _, path = self.dispatch()
        self.error(409, "stage", path + "/finish", self.receipt())
        self.error(409, "stage", path + "/unload", {"operator": "卸货员", "note": ""})
        self.call(path + "/readings", self.reading("4", "r1"))
        self.unload(path)
        self.error(409, "stage", path + "/arrive", {"operator": "调度员", "note": ""})
        self.error(400, "receipt_qty", path + "/finish", self.receipt(qty="9"))
        self.assertEqual(self.call("/api/vehicles")[1]["vehicles"][0]["status"], "in_transit")
        _, t = self.call(path + "/finish", self.receipt())
        self.assertEqual(t["status"], "closed")
        self.assertEqual(t["receipt"]["items"][0]["decision"], "accept")
        self.assertEqual([event["kind"] for event in t["events"]], ["dispatch", "arrive", "unload", "receipt"])
        self.assertEqual(self.call("/api/vehicles")[1]["vehicles"][0]["status"], "available")
        self.error(409, "closed", path + "/readings", self.reading("3", "r2"))
        self.when += timedelta(minutes=60)
        self.assertEqual(self.call("/api/trips")[1]["trips"][0], t)

    def test_no_reading_can_hold_but_not_accept(self):
        _, _, _, path = self.dispatch()
        self.unload(path)
        self.error(409, "receipt_evidence", path + "/finish", self.receipt())
        self.error(400, "fields", path + "/finish", self.receipt("hold", "3"))
        _, t = self.call(path + "/finish", self.receipt("hold", "3", "缺温，交质检待判"))
        self.assertEqual(t["receipt"]["items"][0]["decision"], "hold")
        self.assertEqual(t["monitoring"]["state"], "no_readings")
        self.assertEqual(self.call("/api/vehicles")[1]["vehicles"][0]["status"], "available")

    def test_rejection_preserves_open_alert_and_raw_data(self):
        _, _, _, path = self.dispatch()
        self.call(path + "/readings", self.reading("5.1", "r1"))
        self.unload(path)
        self.error(409, "receipt_evidence", path + "/finish", self.receipt())
        _, t = self.call(path + "/finish", self.receipt("reject", "0", "未恢复，收货方拒收"))
        self.assertEqual(t["receipt"]["items"][0]["decision"], "reject")
        self.assertEqual(t["open_alerts"], 1)
        self.assertEqual(t["readings"][0]["temp_c"], "5.1")

    def test_archive_annotations_append_without_rewriting_receipt(self):
        _, _, _, path = self.dispatch()
        self.unload(path)
        _, original = self.call(path + "/finish", self.receipt("reject", "0", "缺测"))
        target = original["events"][-1]["id"]
        self.error(404, "evidence", path + "/annotate",
                   {"target_kind": "event", "target_id": target + 99, "operator": "经理", "note": "补充"})
        _, amended = self.call(path + "/annotate",
                               {"target_kind": "event", "target_id": target, "operator": "经理", "note": "补充货物退运单号"})
        self.assertEqual(amended["events"][:-1], original["events"])
        self.assertEqual(amended["events"][-1]["kind"], "annotation")
        self.assertEqual(amended["receipt"], original["receipt"])
        _, packet = self.call(path + "/assist")
        self.assertEqual(packet["facts"]["events"][-1]["details"]["target_id"], target)

    def test_legacy_records_are_preserved_and_never_claim_verification(self):
        v = self.vehicle()
        from trips import TRIP_SCHEMA, READING_SCHEMA
        with self.server.vehicles.connection() as db:
            db.execute(TRIP_SCHEMA)
            db.execute(READING_SCHEMA)
            stamp = self.when.isoformat()
            db.execute("INSERT INTO trips VALUES(1,?,?,?,?,?,?,?,'active',?,NULL)",
                       (v["id"], v["plate"], "旧仓", "旧店", '["旧货"]', "0", "4", stamp))
            db.execute("UPDATE vehicles SET status='in_transit' WHERE id=?", (v["id"],))
            db.execute("INSERT INTO readings VALUES(1,1,'3','in_range','历史备注',?,NULL,NULL)", (stamp,))
        _, listing = self.call("/api/trips")
        t = listing["trips"][0]
        self.assertTrue(t["legacy"])
        self.assertEqual(t["cargo"], ["旧货"])
        self.assertEqual(t["monitoring"]["state"], "legacy")
        self.assertEqual(t["readings"][0]["note"], "历史备注")
        path = "/api/trips/1"
        self.unload(path)
        item = {"batch_id": "legacy-1", "received_qty": "", "decision": "accept", "note": ""}
        self.error(409, "receipt_evidence", path + "/finish", {"items": [item], "receiver": "收货员"})
        _, t = self.call(path + "/finish", {"items": [{**item, "decision": "hold", "note": "历史数据待复核"}],
                                           "receiver": "收货员"})
        self.assertEqual(t["status"], "closed")
