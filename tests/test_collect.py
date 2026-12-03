import json
import tempfile
import threading
import unittest
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from watchdog_center.legacy import LegacyWatchdog, SourceError, normalize_catalog
from watchdog_center.store import current_status, open_store, record_poll, session_history

CHAT = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"


@contextmanager
def dashboard(routes):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            code, headers, payload = routes.get(self.path, (404, {}, {}))
            self.send_response(code)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join()


class CatalogTests(unittest.TestCase):
    def test_existing_status_is_read_only_and_normalizes_usage(self):
        catalog = {"items": [
            {"thread_id": CHAT, "title": "raw session name", "preview": "raw prompt", "usage": None},
            {"thread_id": OTHER, "usage": {"total_tokens": 0, "remaining": 12}},
        ]}
        with dashboard({"/api/status": (200, {}, {"ordinary_chats": catalog})}) as (origin, requests):
            chats = LegacyWatchdog(origin, operator_key="example").catalog()
        self.assertEqual(requests, [("/api/status", None)])
        self.assertIsNone(chats[CHAT]["total_tokens"])
        self.assertEqual(chats[CHAT]["usage_status"], "missing")
        self.assertNotIn("title", chats[CHAT])
        self.assertNotIn("preview", chats[CHAT])
        self.assertEqual(chats[OTHER]["total_tokens"], 0)
        self.assertEqual(chats[OTHER]["usage_status"], "partial")

    def test_owner_catalog_only_receives_authorization_when_configured(self):
        routes = {"/api/status": (200, {}, {}), "/api/team/ordinary-chats": (200, {}, {"enabled": True, "items": []})}
        with dashboard(routes) as (origin, requests):
            with self.assertRaisesRegex(SourceError, "owner_catalog_requires_key"):
                LegacyWatchdog(origin).catalog()
            self.assertEqual(LegacyWatchdog(origin, operator_key="example").catalog(), {})
        self.assertEqual(requests, [("/api/status", None), ("/api/status", None),
                                    ("/api/team/ordinary-chats", "Bearer example")])

    def test_redirect_is_rejected_and_catalog_error_is_redacted(self):
        routes = {"/api/status": (200, {}, {}), "/api/team/ordinary-chats": (302, {"Location": "/other"}, {})}
        with dashboard(routes) as (origin, requests):
            with self.assertRaisesRegex(SourceError, "http_302"):
                LegacyWatchdog(origin, operator_key="example").catalog()
        self.assertEqual(len(requests), 2)
        with self.assertRaisesRegex(SourceError, "^catalog_unavailable$"):
            normalize_catalog({"error": "private server details", "items": []})

    def test_duplicate_identity_is_rejected(self):
        with self.assertRaisesRegex(SourceError, "invalid_catalog"):
            normalize_catalog({"items": [{"thread_id": CHAT}, {"thread_id": CHAT}]})


class StoreTests(unittest.TestCase):
    def test_restart_retries_failure_and_removal_keep_correct_history(self):
        initial = normalize_catalog({"items": [{"thread_id": CHAT, "usage": {"total_tokens": 150}}]})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "center.sqlite3"
            with closing(open_store(path)) as db:
                self.assertEqual(record_poll(db, "source", "host", "project", 100, chats=initial), 1)
            with closing(open_store(path)) as db:
                self.assertEqual(record_poll(db, "source", "host", "project", 110, chats=initial), 0)
                record_poll(db, "source", "host", "project", 120, error="source_unreachable")
                record_poll(db, "source", "host", "project", 115, chats={})
                status = current_status(db, 120, 10)
                self.assertEqual(status["sources"][0]["availability"], "unavailable")
                self.assertEqual(status["sources"][0]["last_success_at"], 110)
                self.assertEqual(status["chats"][0]["total_tokens"], 150)
                record_poll(db, "source", "host", "project", 130, chats={})
                self.assertEqual(current_status(db, 150, 10)["sources"][0]["availability"], "stale")
                self.assertEqual(current_status(db, 150, 10)["chats"], [])
                history = session_history(db, "source", CHAT)
                self.assertEqual([(event["observed_at"], event["total_tokens"]) for event in history], [(100, 150)])


if __name__ == "__main__":
    unittest.main()
