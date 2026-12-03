"""Read the session catalog exposed by an existing Watchdog Dashboard."""

import ipaddress
import json
import math
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

MAX_RESPONSE = 8 * 1024 * 1024
TOKEN_HEADER = re.compile(r"[!-~]{1,160}\Z")


class SourceError(ValueError):
    """An upstream error safe to record without including response bodies."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def loopback_origin(value):
    try:
        url = urlsplit(value)
        loopback = url.hostname == "localhost" or ipaddress.ip_address(url.hostname).is_loopback
        port = url.port
    except ValueError:
        raise SourceError("invalid_origin") from None
    if (url.scheme not in {"http", "https"} or not loopback or url.username is not None
            or url.path not in {"", "/"} or url.query or url.fragment or port == 0):
        raise SourceError("invalid_origin")
    return url.geturl().rstrip("/")


def as_dict(value):
    if not isinstance(value, dict):
        raise SourceError("invalid_catalog")
    return value


def count(value):
    if value is not None and (type(value) is not int or not 0 <= value < 2**63):
        raise SourceError("invalid_catalog")
    return value


def epoch(value):
    if value is not None and (type(value) not in {int, float} or not 0 <= value < 2**63 or not math.isfinite(value)):
        raise SourceError("invalid_catalog")
    return value


def normalize_catalog(catalog, *, include_titles=False):
    catalog = as_dict(catalog)
    if catalog.get("enabled") is False:
        raise SourceError("catalog_disabled")
    if catalog.get("error"):
        raise SourceError("catalog_unavailable")
    rows = catalog.get("items")
    if not isinstance(rows, list):
        raise SourceError("invalid_catalog")
    chats = {}
    for row in rows:
        row = as_dict(row)
        try:
            key = str(UUID(row["thread_id"]))
        except (KeyError, ValueError, AttributeError, TypeError):
            raise SourceError("invalid_chat_id") from None
        if key in chats:
            raise SourceError("invalid_catalog")
        usage = row.get("usage")
        usage = {} if usage is None else as_dict(usage)
        total = count(usage.get("total_tokens"))
        remaining = count(usage.get("remaining"))
        gaps = count(usage.get("gaps"))
        missing = usage.get("missing")
        if missing is not None and (type(missing) not in {int, bool} or missing not in {0, 1}):
            raise SourceError("invalid_catalog")
        chats[key] = {
            "chat_id": key,
            "last_activity_at": epoch(row.get("updated_at")),
            "total_tokens": total,
            "usage_observed_at": epoch(usage.get("updated")),
            "usage_status": "missing" if total is None else "partial" if missing or remaining or gaps else "available",
        }
        if include_titles and isinstance(row.get("title"), str):
            chats[key]["title"] = row["title"].strip()[:300] or None
    return chats


class LegacyWatchdog:
    def __init__(self, origin, *, operator_key=None, include_titles=False):
        self.origin = loopback_origin(origin)
        if operator_key is not None and not TOKEN_HEADER.fullmatch(operator_key):
            raise SourceError("invalid_operator_key")
        self.operator_key = operator_key
        self.include_titles = include_titles
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def get(self, path, *, operator=False):
        headers = {"Accept": "application/json"}
        if operator and self.operator_key:
            headers["Authorization"] = f"Bearer {self.operator_key}"
        request = Request(self.origin + path, headers=headers)
        try:
            with self.opener.open(request, timeout=5) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except HTTPError as error:
            error.close()
            raise SourceError(f"http_{error.code}") from None
        except (OSError, TimeoutError):
            raise SourceError("source_unreachable") from None
        if len(raw) > MAX_RESPONSE:
            raise SourceError("response_too_large")
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise SourceError("invalid_response") from None
        return as_dict(data)

    def catalog(self):
        status = self.get("/api/status")
        if "ordinary_chats" in status:
            return normalize_catalog(status["ordinary_chats"], include_titles=self.include_titles)
        if not self.operator_key:
            raise SourceError("owner_catalog_requires_key")
        return normalize_catalog(self.get("/api/team/ordinary-chats", operator=True), include_titles=self.include_titles)
