import json
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from watchdog_center.legacy import normalize_catalog
from watchdog_center.store import open_store, record_poll
from watchdog_center.web import make_server

CHAT = "00000000-0000-0000-0000-000000000001"


@contextmanager
def panel(path):
    with make_server(path, 0, 120) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as connection:
                yield connection
        finally:
            server.shutdown()
            thread.join()


def get(connection, path, headers=None):
    connection.request("GET", path, headers=headers or {})
    with connection.getresponse() as response:
        return response.status, response.read()


class WebTests(unittest.TestCase):
    def test_assets_and_history_preserve_exact_totals_and_opt_in_titles(self):
        exact_total = 2**53 + 1
        row = {"thread_id": CHAT, "title": "Название сессии", "usage": {"total_tokens": exact_total}}
        catalog = normalize_catalog({"items": [row]}, include_titles=True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "watchdog.sqlite3"
            with closing(open_store(path)) as db:
                record_poll(db, "local", "workstation", "project", time.time(), chats=catalog)
            with panel(path) as connection:
                status, page = get(connection, "/")
                self.assertEqual(status, 200)
                self.assertIn(b'id="sessions"', page)
                self.assertEqual(get(connection, "/app.js")[0], 200)
                status, payload = get(connection, "/api/status")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(payload)["chats"][0]["total_tokens"], str(exact_total))
                self.assertEqual(json.loads(payload)["chats"][0]["title"], "Название сессии")
                query = urlencode({"source_id": "local", "chat_id": CHAT})
                status, payload = get(connection, f"/api/history?{query}")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(payload)["observations"][0]["total_tokens"], str(exact_total))

    def test_read_only_server_checks_host_and_rejects_bad_history_query(self):
        with tempfile.TemporaryDirectory() as directory, panel(Path(directory) / "watchdog.sqlite3") as connection:
            self.assertEqual(get(connection, "/api/status", {"Host": "other.test"})[0], 421)
            self.assertEqual(get(connection, "/api/history?chat_id=bad&source_id=local")[0], 400)
            connection.request("POST", "/api/status")
            with connection.getresponse() as response:
                self.assertEqual(response.status, 501)


if __name__ == "__main__":
    unittest.main()
