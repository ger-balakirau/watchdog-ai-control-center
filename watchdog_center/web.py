"""Loopback-only web projection of the collector database."""

import json
import sqlite3
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from .store import current_status, open_reader, open_store, session_history

STATIC = Path(__file__).with_name("static")
ASSETS = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


class RequestError(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status


class CenterHandler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *_):
        pass

    def send_content(self, status, content_type, payload):
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def send_json(self, status, data):
        self.send_content(status, "application/json", json.dumps(data, ensure_ascii=False).encode())

    def do_GET(self):
        try:
            port = self.server.server_port
            if self.headers.get_all("Host") not in ([f"127.0.0.1:{port}"], [f"localhost:{port}"]):
                raise RequestError(421, "loopback_required")
            url = urlsplit(self.path)
            if url.scheme or url.netloc or url.fragment:
                raise RequestError(400, "invalid_path")
            if url.path in ASSETS and not url.query:
                filename, content_type = ASSETS[url.path]
                self.send_content(200, content_type, (STATIC / filename).read_bytes())
                return
            if url.path == "/api/status" and not url.query:
                with closing(open_reader(self.server.database)) as db, db:
                    db.execute("BEGIN")
                    data = current_status(db, time.time(), self.server.stale_after)
                self.token_strings(data["chats"])
            elif url.path == "/api/history":
                data = self.history(url.query)
            else:
                raise RequestError(404, "not_found")
            self.send_json(200, data)
        except RequestError as error:
            self.send_json(error.status, {"error": str(error)})
        except ValueError:
            self.send_json(400, {"error": "invalid_query"})
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, sqlite3.Error):
            self.send_json(503, {"error": "database_unavailable"})

    do_HEAD = do_GET

    @staticmethod
    def token_strings(rows):
        for row in rows:
            if row["total_tokens"] is not None:
                row["total_tokens"] = str(row["total_tokens"])

    def history(self, query):
        params = parse_qs(query, keep_blank_values=True, max_num_fields=2)
        if set(params) != {"source_id", "chat_id"} or any(len(values) != 1 for values in params.values()):
            raise RequestError(400, "invalid_query")
        source_id = params["source_id"][0]
        chat_id = str(UUID(params["chat_id"][0]))
        with closing(open_reader(self.server.database)) as db:
            observations = session_history(db, source_id, chat_id, limit=200)
        if not observations:
            raise RequestError(404, "chat_not_found")
        self.token_strings(observations)
        return {"observations": observations}


def make_server(database, port, stale_after):
    with closing(open_store(database)):
        pass
    server = ThreadingHTTPServer(("127.0.0.1", port), CenterHandler)
    server.database = database
    server.stale_after = stale_after
    return server


def serve(database, port, stale_after):
    with make_server(database, port, stale_after) as server:
        print(f"Watchdog Control Center: http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
