"""Minimal Google Cloud Run (asia-east1) proxy for TAIFEX OpenAPI endpoints."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

import requests

UPSTREAM_BASE = "https://openapi.taifex.com.tw"
CACHE_TTL_SECONDS = 60
ALLOWED_PATHS = frozenset(
    {
        "/v1/DailyMarketReportFut",
        "/v1/SingleStockFuturesMargining",
        "/v1/SingleStockFuturesETFMargining",
        "/v1/IndexFuturesAndOptionsMargining",
    }
)
REQUESTS_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://openapi.taifex.com.tw/",
}
# Keep curl_cffi headers minimal so its native TLS/HTTP2/User-Agent fingerprint stays consistent.
CFFI_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, bytes]] = {}


def clear_cache() -> None:
    """Clear the in-memory response cache (used by tests)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _validate_and_encode_json_list(raw_text: str) -> bytes:
    cleaned = raw_text.lstrip("\ufeff")
    payload = json.loads(cleaned)
    if not isinstance(payload, list) or not payload:
        raise ValueError("Upstream returned empty or non-list JSON payload")
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _extract_response_text(response: Any) -> str:
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content).decode("utf-8-sig")
    text = getattr(response, "text", None)
    if isinstance(text, str):
        return text
    payload = response.json()
    return json.dumps(payload, ensure_ascii=False)


def fetch_upstream_json(path: str) -> bytes:
    """Fetch one whitelisted TAIFEX OpenAPI endpoint with requests then curl_cffi fallback."""
    url = f"{UPSTREAM_BASE}{path}"
    last_error: Exception | None = None

    try:
        resp = requests.get(url, headers=REQUESTS_HEADERS, timeout=(5, 15))
        if getattr(resp, "status_code", None) != 200:
            raise ValueError(f"requests HTTP {getattr(resp, 'status_code', 'unknown')}")
        return _validate_and_encode_json_list(_extract_response_text(resp))
    except Exception as exc:
        last_error = exc

    try:
        from curl_cffi import requests as cffi_requests

        resp = cffi_requests.get(
            url,
            headers=CFFI_HEADERS,
            impersonate="chrome",
            timeout=15,
        )
        if getattr(resp, "status_code", None) != 200:
            raise ValueError(f"curl_cffi HTTP {getattr(resp, 'status_code', 'unknown')}")
        return _validate_and_encode_json_list(_extract_response_text(resp))
    except Exception as exc:
        last_error = exc

    raise RuntimeError(f"TAIFEX upstream failed for {path}: {last_error}")


def handle_request(method: str, path: str) -> tuple[int, dict[str, str], bytes]:
    """Core request router shared by Flask and the stdlib WSGI fallback."""
    if method.upper() != "GET":
        body = json.dumps({"error": "Method Not Allowed"}).encode("utf-8")
        return 405, {"Content-Type": "application/json; charset=utf-8", "Allow": "GET"}, body

    if path == "/healthz":
        body = json.dumps({"status": "ok"}).encode("utf-8")
        return 200, {"Content-Type": "application/json; charset=utf-8"}, body

    if path not in ALLOWED_PATHS:
        body = json.dumps({"error": "Not Found"}).encode("utf-8")
        return 404, {"Content-Type": "application/json; charset=utf-8"}, body

    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(path)
        if cached is not None:
            cached_at, cached_body = cached
            if now - cached_at < CACHE_TTL_SECONDS:
                return (
                    200,
                    {
                        "Content-Type": "application/json; charset=utf-8",
                        "Cache-Control": f"public, max-age={CACHE_TTL_SECONDS}",
                        "X-Cache": "HIT",
                    },
                    cached_body,
                )

    try:
        body = fetch_upstream_json(path)
    except Exception as exc:
        err_body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
        return (
            502,
            {
                "Content-Type": "application/json; charset=utf-8",
                "Cache-Control": "no-store",
                "X-Cache": "MISS",
            },
            err_body,
        )

    with _CACHE_LOCK:
        _CACHE[path] = (time.monotonic(), body)

    return (
        200,
        {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": f"public, max-age={CACHE_TTL_SECONDS}",
            "X-Cache": "MISS",
        },
        body,
    )


def _create_app():
    try:
        from flask import Flask, Response, request

        flask_app = Flask(__name__)

        @flask_app.route("/", defaults={"subpath": ""}, methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
        @flask_app.route("/<path:subpath>", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
        def proxy_dispatch(subpath: str):
            req_path = request.path or f"/{subpath}"
            status, headers, body = handle_request(request.method, req_path)
            return Response(body, status=status, headers=headers)

        return flask_app
    except ImportError:
        from http import HTTPStatus

        def wsgi_app(environ, start_response):
            method = environ.get("REQUEST_METHOD", "GET")
            path = environ.get("PATH_INFO", "/")
            status, headers, body = handle_request(method, path)
            reason = HTTPStatus(status).phrase
            header_list = [(k, v) for k, v in headers.items()]
            header_list.append(("Content-Length", str(len(body))))
            start_response(f"{status} {reason}", header_list)
            return [body]

        return wsgi_app


app = _create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    if hasattr(app, "run"):
        app.run(host="0.0.0.0", port=port)
    else:
        from wsgiref.simple_server import make_server

        with make_server("0.0.0.0", port, app) as server:
            server.serve_forever()
