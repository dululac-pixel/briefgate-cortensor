"""Web-service tests: real briefgate logic behind the HTTP surface."""
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import webapp


class TestAuditPayload(unittest.TestCase):
    def test_sample_brief_gas_eleven_checks(self):
        out = webapp.audit_payload(webapp.sample_text("cortensor"), "Cortensor")
        self.assertEqual(out["audit"]["verdict"], "GAS")
        self.assertEqual(len(out["audit"]["checks"]), 11)
        self.assertTrue(out["multi_agent"]["coordinator"]["partition_complete"])
        self.assertEqual(out["multi_agent"]["coordinator"]["checks_covered"], 11)

    def test_fee_brief_bunuh_with_fail(self):
        out = webapp.audit_payload(webapp.sample_text("fee"))
        self.assertEqual(out["audit"]["verdict"], "BUNUH")
        self.assertGreaterEqual(out["audit"]["check_summary"]["fail"], 1)

    def test_empty_brief_rejected(self):
        with self.assertRaises(ValueError):
            webapp.audit_payload("   ")

    def test_oversized_brief_rejected(self):
        with self.assertRaises(ValueError):
            webapp.audit_payload("x" * (webapp.MAX_INPUT_BYTES + 1))

    def test_history_records_audit(self):
        before = len(webapp.HISTORY.list())
        webapp.audit_payload(webapp.sample_text("full"), "Full")
        hist = webapp.HISTORY.list()
        self.assertEqual(len(hist), before + 1)
        self.assertEqual(hist[0]["title"], "Full")
        self.assertEqual(hist[0]["verdict"], "GAS")


class TestHttpSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return r.status, r.read().decode()

    def test_homepage_is_product_ui(self):
        status, body = self._get("/")
        self.assertEqual(status, 200)
        for marker in ("BriefGate", "Paste the brief", "Run the 11 checks",
                       "Multi-agent split", "History on this instance",
                       "Upstream status"):
            self.assertIn(marker, body)

    def test_healthz(self):
        status, body = self._get("/healthz")
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_audit_endpoint_round_trip(self):
        req = urllib.request.Request(
            self.base + "/api/audit",
            data=json.dumps({"brief": webapp.sample_text("kyc"),
                             "title": "KYC"}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read())
        self.assertEqual(data["audit"]["verdict"], "PANTAU")
        self.assertEqual(set(data["multi_agent"]["specialists"]),
                         {"prize_agent", "risk_agent", "submission_agent"})

    def test_audit_endpoint_rejects_empty(self):
        req = urllib.request.Request(
            self.base + "/api/audit", data=b'{"brief":""}',
            headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_issues_endpoint_honest_record(self):
        _, body = self._get("/api/issues")
        data = json.loads(body)
        self.assertEqual(data["recorded"], "2026-12-13")
        self.assertTrue(any(i["ref"] == "#1129" for i in data["issues"]))


if __name__ == "__main__":
    unittest.main()
