"""Web-service tests: real briefgate logic behind the HTTP surface."""
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import webapp


class TestAuditPayload(unittest.TestCase):
    def test_sample_brief_go_eleven_checks(self):
        out = webapp.audit_payload(webapp.sample_text("cortensor"), "Cortensor")
        self.assertEqual(out["audit"]["verdict"], "GO")
        self.assertEqual(len(out["audit"]["checks"]), 11)
        self.assertTrue(out["multi_agent"]["coordinator"]["partition_complete"])
        self.assertEqual(out["multi_agent"]["coordinator"]["checks_covered"], 11)

    def test_fee_brief_kill_with_fail(self):
        out = webapp.audit_payload(webapp.sample_text("fee"))
        self.assertEqual(out["audit"]["verdict"], "KILL")
        self.assertGreaterEqual(out["audit"]["check_summary"]["fail"], 1)

    def test_empty_brief_rejected(self):
        with self.assertRaises(ValueError):
            webapp.audit_payload("   ")

    def test_oversized_brief_rejected(self):
        with self.assertRaises(ValueError):
            webapp.audit_payload("x" * (webapp.MAX_INPUT_BYTES + 1))

    def test_history_records_audit(self):
        before = len(webapp.HISTORY.list("guest-a"))
        webapp.audit_payload(webapp.sample_text("full"), "Full", guest_id="guest-a")
        hist = webapp.HISTORY.list("guest-a")
        self.assertEqual(len(hist), before + 1)
        self.assertEqual(hist[0]["title"], "Full")
        self.assertEqual(hist[0]["verdict"], "GO")

    def test_guest_history_is_isolated(self):
        webapp.audit_payload(webapp.sample_text("full"), "Private title",
                             guest_id="guest-private")
        self.assertTrue(any(h["title"] == "Private title"
                            for h in webapp.HISTORY.list("guest-private")))
        self.assertFalse(any(h["title"] == "Private title"
                             for h in webapp.HISTORY.list("guest-other")))
        self.assertFalse(any(h["title"] == "Private title"
                             for h in webapp.HISTORY.list()))

    def test_title_must_be_text(self):
        with self.assertRaises(ValueError):
            webapp.audit_payload(webapp.sample_text("full"), title=123)

    def test_report_payload_guard(self):
        for bad in (None, [], {}, {"audit": []},
                    {"audit": {"verdict": "GO", "why": "x",
                               "check_summary": {"pass": "11"},
                               "checks": []}},
                    {"audit": {"verdict": "GO", "why": "x",
                               "check_summary": {"pass": 1, "warn": 0, "fail": 0},
                               "checks": [{"check": "x", "status": "pass",
                                           "evidence": {"nested": 1}}]}}):
            with self.assertRaises(ValueError):
                webapp.report_markdown("T", bad)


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
                       "Multi-agent split", "My workspace",
                       "Real examples", "How it works",
                       "Create free account", "Upstream status"):
            self.assertIn(marker, body)

    def test_head_and_security_headers(self):
        req = urllib.request.Request(self.base + "/", method="HEAD")
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.read(), b"")
            self.assertIn("frame-ancestors 'none'",
                          r.headers.get("Content-Security-Policy", ""))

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
        self.assertEqual(data["audit"]["verdict"], "WATCH")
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
        by_ref = {i["ref"]: i for i in data["issues"]}
        self.assertIn("Tool-only", by_ref["#1129"]["note"])
        self.assertIn("exited 0", by_ref["#1130"]["note"])
        self.assertTrue(by_ref["#808"]["url"].endswith("/issues/808"))

    def test_non_object_json_rejected(self):
        req = urllib.request.Request(
            self.base + "/api/audit", data=b'["not", "an", "object"]',
            headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()


class TestAccountsAndWorkspace(unittest.TestCase):
    """Real accounts: signup/login/session, saved history, detail, delete."""

    @classmethod
    def setUpClass(cls):
        import tempfile, os
        cls._tmp = tempfile.mkdtemp()
        cls._old_store = webapp.STORE
        webapp.STORE = webapp.Store(os.path.join(cls._tmp, "test.db"))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        webapp.STORE = cls._old_store

    def _req(self, path, data=None, cookie=None, method=None):
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(data).encode() if data is not None else None,
            headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"{}"), r.headers.get("Set-Cookie", "")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), ""

    def test_full_account_flow(self):
        # guest cannot list workspace
        status, _, _ = self._req("/api/audits")
        self.assertEqual(status, 401)
        # signup
        status, data, cookie = self._req("/api/auth/signup", {
            "name": "Test Builder", "email": "builder@example.com",
            "password": "correct horse battery"})
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["email"], "builder@example.com")
        self.assertIn("bg_session=", cookie)
        self.assertIn("HttpOnly", cookie)
        session = cookie.split(";")[0]
        # duplicate signup rejected, wrong password rejected
        status, data, _ = self._req("/api/auth/signup", {
            "name": "Dup", "email": "builder@example.com",
            "password": "correct horse battery"})
        self.assertEqual(status, 400)
        status, _, _ = self._req("/api/auth/login", {
            "email": "builder@example.com", "password": "wrong password"})
        self.assertEqual(status, 401)
        # me + audit saved to workspace
        status, data, _ = self._req("/api/me", cookie=session)
        self.assertEqual(data["user"]["name"], "Test Builder")
        status, data, _ = self._req("/api/audit", {
            "brief": webapp.sample_text("fee"), "title": "Fee brief"}, cookie=session)
        self.assertEqual(status, 200)
        self.assertEqual(data["audit"]["verdict"], "KILL")
        self.assertIsNotNone(data["saved"])
        self.assertTrue(data["next_steps"])
        audit_id = data["saved"]["id"]
        # list + filter + detail with full result and markdown report
        status, data, _ = self._req("/api/audits?verdict=KILL", cookie=session)
        self.assertEqual(len(data["audits"]), 1)
        status, data, _ = self._req("/api/audits?verdict=GO", cookie=session)
        self.assertEqual(len(data["audits"]), 0)
        status, data, _ = self._req(f"/api/audits/{audit_id}", cookie=session)
        self.assertEqual(len(data["result"]["audit"]["checks"]), 11)
        self.assertIn("Verdict: Kill", data["report_markdown"])
        self.assertIn("entry", data["brief"].lower())
        # another user cannot read it
        _, _, cookie2 = self._req("/api/auth/signup", {
            "name": "Other", "email": "other@example.com",
            "password": "another password"})
        status, _, _ = self._req(f"/api/audits/{audit_id}",
                                 cookie=cookie2.split(";")[0])
        self.assertEqual(status, 404)
        # delete + logout
        status, _, _ = self._req(f"/api/audits/{audit_id}", cookie=session,
                                 method="DELETE")
        self.assertEqual(status, 200)
        status, data, _ = self._req("/api/audits", cookie=session)
        self.assertEqual(len(data["audits"]), 0)
        self._req("/api/auth/logout", {}, cookie=session)
        status, data, _ = self._req("/api/me", cookie=session)
        self.assertIsNone(data["user"])

    def test_password_not_stored_plaintext(self):
        import sqlite3
        webapp.STORE.create_user("hash@example.com", "Hash", "plaintext-check-1")
        conn = sqlite3.connect(webapp.STORE.path)
        row = conn.execute("SELECT pw_hash FROM users WHERE email=?",
                           ("hash@example.com",)).fetchone()
        self.assertNotIn("plaintext-check-1", row[0])
        self.assertIn("$", row[0])
