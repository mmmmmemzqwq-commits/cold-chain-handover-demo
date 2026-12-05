import json
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from app import create_server


ROOT = Path(__file__).resolve().parents[1]
HEADER = "record_id,shipment_id,recorded_at_local,temp_c\n"


class ReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.thread.join, 3)
        cls.addClassCleanup(cls.server.shutdown)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.http = build_opener(ProxyHandler({}))

    def post(self, csv_text, lower="", upper="4"):
        data = json.dumps({"csv": csv_text, "lower": lower, "upper": upper}).encode()
        req = Request(self.base + "/api/audit", data, {"Content-Type": "application/json"})
        with self.http.open(req, timeout=3) as response:
            return json.load(response)

    def test_sample_end_to_end_has_auditable_counts(self):
        source = (ROOT / "examples" / "handover-sample.csv").read_text(encoding="utf-8")
        result = self.post(source)
        self.assertEqual(result["summary"], {"raw_rows": 7, "duplicates": 1,
                         "record_ids": 5, "evaluated": 3, "in_range": 2,
                         "out_of_range": 1, "needs_review": 2})
        self.assertEqual(result["rate"], {"numerator": 1, "denominator": 3})
        rows = {row["record_id"]: row for row in result["records"]}
        self.assertEqual(rows["R03"]["source_lines"], [4, 5])
        self.assertEqual(rows["R04"]["status"], "missing")
        self.assertEqual(rows["R05"]["status"], "conflict")
        self.assertEqual(len(rows["R05"]["readings"]), 2)
        self.assertRegex(result["input_sha256_utf8"], r"^[0-9a-f]{64}$")

    def test_inclusive_boundaries_and_decimal_precision(self):
        source = HEADER + "".join(
            f"A{i},S1,2026-01-01T10:00:00,{val}\n"
            for i, val in enumerate(["-2", "4", "-2.00000000001", "4.00000000001"])
        )
        self.assertEqual([r["status"] for r in self.post(source, "-2")["records"]],
                         ["in_range", "in_range", "below", "above"])

    def test_invalid_values_and_time_do_not_enter_rate(self):
        source = HEADER + "A,S1,unknown,3\nB,S1,2026-01-01T10:00:00,NaN\n"
        result = self.post(source)
        self.assertEqual([r["status"] for r in result["records"]], ["invalid_time", "invalid_temperature"])
        self.assertEqual(result["rate"], {"numerator": 0, "denominator": 0})

    def test_malformed_input_is_a_structured_error(self):
        observations = [
            ("wrong,header\n", "", "4", "header"),
            (HEADER + 'A,S1,"unclosed', "", "4", "csv"),
            (HEADER + "A,S1,2026-01-01T10:00:00,3\n", "5", "4", "range"),
            (HEADER + ",S1,2026-01-01T10:00:00,3\n", "", "4", "row"),
        ]
        for source, lower, upper, code in observations:
            with self.subTest(code=code):
                with self.assertRaises(HTTPError) as err:
                    self.post(source, lower, upper)
                with err.exception as response:
                    self.assertEqual(response.code, 400)
                    self.assertEqual(json.load(response)["code"], code)

    def test_pages_and_sample_are_served_but_not_repository_files(self):
        for path, needle in [("/", "冷链交接"), ("/assets/main.js", "/api/audit"),
                             ("/examples/handover-sample.csv", "R05")]:
            with self.http.open(self.base + path, timeout=3) as result:
                self.assertIn(needle, result.read().decode("utf-8"))
        with self.assertRaises(HTTPError) as err:
            self.http.open(self.base + "/README.md", timeout=3)
        with err.exception as response:
            self.assertEqual(response.code, 404)


if __name__ == "__main__":
    unittest.main()
