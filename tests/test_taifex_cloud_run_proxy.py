import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
import requests

MODULE_PATH = Path(__file__).resolve().parent.parent / "cloud-run" / "taifex-proxy" / "main.py"


def _load_proxy_module():
    spec = importlib.util.spec_from_file_location("taifex_cloud_run_proxy_main", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _call_wsgi(app, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
    captured: dict = {}

    def start_response(status_line, headers):
        captured["status"] = int(status_line.split(" ", 1)[0])
        captured["headers"] = {k.lower(): v for k, v in headers}

    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": "",
        "SERVER_NAME": "localhost",
        "SERVER_PORT": "8080",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(),
        "wsgi.errors": io.StringIO(),
        "wsgi.multithread": True,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    body_parts = app(environ, start_response)
    body = b"".join(body_parts)
    return captured["status"], captured["headers"], body


class _FakeResp:
    def __init__(self, status_code: int, payload, raw_bytes: bytes | None = None):
        self.status_code = status_code
        self._payload = payload
        if raw_bytes is not None:
            self.content = raw_bytes
        else:
            self.content = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def json(self):
        return self._payload


def test_healthz_returns_ok():
    mod = _load_proxy_module()
    mod.clear_cache()
    status, headers, body = _call_wsgi(mod.app, "GET", "/healthz")
    assert status == 200
    assert "application/json" in headers["content-type"]
    assert json.loads(body) == {"status": "ok"}


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_non_get_returns_405(method):
    mod = _load_proxy_module()
    mod.clear_cache()
    status, headers, body = _call_wsgi(mod.app, method, "/v1/DailyMarketReportFut")
    assert status == 405
    assert headers.get("allow") == "GET"
    assert json.loads(body) == {"error": "Method Not Allowed"}


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/v1/Unknown",
        "/v1/DailyMarketReportFut/extra",
        "/https://example.com",
    ],
)
def test_non_whitelisted_paths_return_404(path):
    mod = _load_proxy_module()
    mod.clear_cache()
    status, _, body = _call_wsgi(mod.app, "GET", path)
    assert status == 404
    assert json.loads(body) == {"error": "Not Found"}


def test_whitelisted_endpoint_cache_miss_then_hit_and_expiry(monkeypatch):
    mod = _load_proxy_module()
    mod.clear_cache()

    calls = []
    clock = {"now": 100.0}
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock["now"])

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, dict(headers or {}), timeout))
        return _FakeResp(200, [{"Contract": "TX", "seq": len(calls)}])

    monkeypatch.setattr(mod.requests, "get", fake_get)

    s1, h1, b1 = _call_wsgi(mod.app, "GET", "/v1/DailyMarketReportFut")
    assert s1 == 200
    assert h1["x-cache"] == "MISS"
    assert "application/json" in h1["content-type"]
    assert json.loads(b1) == [{"Contract": "TX", "seq": 1}]
    assert len(calls) == 1
    assert calls[0][0] == "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"
    assert calls[0][1].get("Referer") == "https://openapi.taifex.com.tw/"
    assert calls[0][2] == (5, 15)

    # Within 60s TTL -> HIT without calling upstream again.
    clock["now"] = 159.0
    s2, h2, b2 = _call_wsgi(mod.app, "GET", "/v1/DailyMarketReportFut")
    assert s2 == 200
    assert h2["x-cache"] == "HIT"
    assert json.loads(b2) == [{"Contract": "TX", "seq": 1}]
    assert len(calls) == 1

    # After 60s TTL -> MISS and refreshes.
    clock["now"] = 161.0
    s3, h3, b3 = _call_wsgi(mod.app, "GET", "/v1/DailyMarketReportFut")
    assert s3 == 200
    assert h3["x-cache"] == "MISS"
    assert json.loads(b3) == [{"Contract": "TX", "seq": 2}]
    assert len(calls) == 2


def test_requests_403_falls_back_to_curl_cffi_and_errors_not_cached(monkeypatch):
    mod = _load_proxy_module()
    mod.clear_cache()

    req_calls = []
    cffi_calls = []
    cffi_mode = {"status": 403}

    def fail_requests(url, headers=None, timeout=None):
        req_calls.append(url)
        return _FakeResp(403, {"error": "blocked"})

    def fake_cffi_get(url, headers=None, impersonate=None, timeout=None):
        cffi_calls.append((url, impersonate, dict(headers or {}), timeout))
        if cffi_mode["status"] != 200:
            return _FakeResp(cffi_mode["status"], {"error": "still blocked"})
        return _FakeResp(200, [{"Contract": "MTX", "InitialMargin": "175250"}])

    monkeypatch.setattr(mod.requests, "get", fail_requests)
    monkeypatch.setitem(
        sys.modules,
        "curl_cffi",
        SimpleNamespace(requests=SimpleNamespace(get=fake_cffi_get)),
    )

    # First call: both requests and curl_cffi return 403 -> 502 and NOT cached.
    s_err, h_err, _ = _call_wsgi(mod.app, "GET", "/v1/IndexFuturesAndOptionsMargining")
    assert s_err == 502
    assert h_err["x-cache"] == "MISS"
    assert len(req_calls) == 1
    assert len(cffi_calls) == 1

    # Second call: curl_cffi succeeds -> 200 MISS, no User-Agent override, and cached for next call.
    cffi_mode["status"] = 200
    s_ok, h_ok, b_ok = _call_wsgi(mod.app, "GET", "/v1/IndexFuturesAndOptionsMargining")
    assert s_ok == 200
    assert h_ok["x-cache"] == "MISS"
    assert json.loads(b_ok) == [{"Contract": "MTX", "InitialMargin": "175250"}]
    assert len(req_calls) == 2
    assert len(cffi_calls) == 2
    assert cffi_calls[1][1] == "chrome"
    assert "User-Agent" not in cffi_calls[1][2]

    # Third call: served from cache without hitting upstream.
    s_hit, h_hit, b_hit = _call_wsgi(mod.app, "GET", "/v1/IndexFuturesAndOptionsMargining")
    assert s_hit == 200
    assert h_hit["x-cache"] == "HIT"
    assert json.loads(b_hit) == [{"Contract": "MTX", "InitialMargin": "175250"}]
    assert len(req_calls) == 2
    assert len(cffi_calls) == 2


def test_empty_or_non_list_json_rejected_and_not_cached(monkeypatch):
    mod = _load_proxy_module()
    mod.clear_cache()

    monkeypatch.setattr(mod.requests, "get", lambda *a, **k: _FakeResp(200, {"not": "a list"}))
    monkeypatch.setitem(
        sys.modules,
        "curl_cffi",
        SimpleNamespace(requests=SimpleNamespace(get=lambda *a, **k: _FakeResp(200, []))),
    )
    status, headers, _ = _call_wsgi(mod.app, "GET", "/v1/SingleStockFuturesMargining")
    assert status == 502
    assert headers["x-cache"] == "MISS"


def test_all_four_whitelisted_endpoints_and_requests_exception_fallback(monkeypatch):
    mod = _load_proxy_module()
    mod.clear_cache()

    def raise_requests(*a, **k):
        raise requests.ConnectTimeout("timeout")

    def ok_cffi(url, headers=None, impersonate=None, timeout=None):
        return _FakeResp(200, [{"url": url}])

    monkeypatch.setattr(mod.requests, "get", raise_requests)
    monkeypatch.setitem(
        sys.modules,
        "curl_cffi",
        SimpleNamespace(requests=SimpleNamespace(get=ok_cffi)),
    )
    for path in mod.ALLOWED_PATHS:
        status, headers, body = _call_wsgi(mod.app, "GET", path)
        assert status == 200
        assert headers["x-cache"] == "MISS"
        assert json.loads(body) == [{"url": f"https://openapi.taifex.com.tw{path}"}]
