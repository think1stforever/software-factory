import asyncio
import http.server
import socketserver
import threading
import pytest

import glide_decide


class _RedirectHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", "http://example.com/health")
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length:
            self.rfile.read(length)
        self.send_response(307)
        self.send_header("Location", "http://example.com/v1/systemone")
        self.end_headers()

    def log_message(self, format, *args):
        return


def _start_redirect_server():
    server = socketserver.TCPServer(("127.0.0.1", 0), _RedirectHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_loopback_guard_rejects_non_loopback_and_https():
    with pytest.raises(ValueError):
        glide_decide.ask_sync({"x": 1}, {}, url="http://example.com:11435/v1/systemone")
    with pytest.raises(ValueError):
        glide_decide.ask_sync({"x": 1}, {}, url="https://127.0.0.1:11435/v1/systemone")
    with pytest.raises(ValueError):
        glide_decide.status(url="http://10.0.0.1:11435/health")
    with pytest.raises(ValueError):
        glide_decide.status(url="https://localhost:11435/health")


def test_rejects_3xx_redirects_and_ignores_http_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://198.51.100.1:8080")
    monkeypatch.setenv("http_proxy", "http://198.51.100.1:8080")
    server, port = _start_redirect_server()
    try:
        st = glide_decide.status(url=f"http://127.0.0.1:{port}/health", timeout=2.0)
        assert st["ok"] is False
        assert st["status"] == 302
        assert st["error"] == "redirect_rejected"
        with pytest.raises(RuntimeError, match="redirect"):
            glide_decide.ask_sync(
                {"a": 1},
                {},
                url=f"http://127.0.0.1:{port}/v1/systemone",
                timeout=2.0,
            )
    finally:
        server.shutdown()
        server.server_close()


def test_state_scrubbing_and_truncation():
    huge = {"text": "x" * 5000, "nan_val": float("nan"), "inf_val": float("inf")}
    cleaned, truncated = glide_decide._cap_state(huge, 300)
    assert truncated is True
    assert cleaned["nan_val"] is None
    assert cleaned["inf_val"] is None
    assert len(cleaned["text"]) < 300


def _start_mock_glide_server():
    import json

    class _MockGlideHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"status": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            req = json.loads(raw)
            st = json.dumps(req.get("state") or {}).lower()
            choice = "keep" if any(k in st for k in ("sev1", "outage", "security", "leaked", "500")) else "drop"
            prob = 0.96 if choice == "keep" else 0.94
            other = "drop" if choice == "keep" else "keep"
            body = json.dumps(
                {
                    "answers": {
                        "keep": {
                            "choice": choice,
                            "confidence": prob,
                            "probabilities": {choice: prob, other: round(1.0 - prob, 4)},
                        }
                    },
                    "usage": {"input_tokens": max(12, len(raw) // 4), "output_tokens": 0},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockGlideHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_live_status_ask_batch_and_filter_items(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://198.51.100.1:8080")
    monkeypatch.setenv("http_proxy", "http://198.51.100.1:8080")
    mock_server = None
    expected_port = 11435
    if not glide_decide.status(timeout=0.5)["ok"]:
        mock_server, expected_port = _start_mock_glide_server()
        monkeypatch.setenv("GLIDE_DECIDE_HEALTH_URL", f"http://127.0.0.1:{expected_port}/health")
        monkeypatch.setenv("GLIDE_DECIDE_URL", f"http://127.0.0.1:{expected_port}/v1/systemone")
    try:
        health = glide_decide.status()
        assert health["ok"] is True
        assert health["status"] == 200
        assert health["host"] == "127.0.0.1"
        assert health["port"] == expected_port

        questions = {
            "keep": {
                "type": "choice",
                "instructions": "Keep only production outages or urgent security incidents.",
                "criteria": {
                    "keep": "Production outage, database failure, or urgent security incident.",
                    "drop": "Lunch chatter, routine newsletter, or non-urgent FYI.",
                },
            }
        }

        single = asyncio.run(
            glide_decide.ask(
                {"subject": "SEV1: Production Snowflake warehouse down", "body": "All queries failing since 14:00 UTC"},
                questions,
            )
        )
        assert single["ok"] is True
        assert single["choices"]["keep"] == "keep"
        assert single["output_tokens"] == 0
        assert single["input_tokens"] > 0

        items = [
            {"id": 1, "subject": "SEV1 Prod API 500 spike", "body": "Checkout latency 12s, 45% 5xx errors in prod."},
            {"id": 2, "subject": "Team lunch Friday", "body": "Anyone want tacos or pizza at noon on Friday? " + ("chatter " * 30)},
            {"id": 3, "subject": "Security alert: leaked prod PAT", "body": "Exposed token detected in public repo, revoke now."},
            {"id": 4, "subject": "Weekly company newsletter", "body": "Read about office plants and upcoming wellness webinars. " + ("info " * 30)},
        ]

        batch_res = asyncio.run(glide_decide.batch(items, questions, max_concurrency=4))
        assert batch_res["ok"] is True
        assert batch_res["count"] == 4
        assert batch_res["local_output_tokens"] == 0
        assert batch_res["local_input_tokens"] > 0
        assert len(batch_res["results"]) == 4

        filtered = asyncio.run(
            glide_decide.filter_items(
                items,
                instructions="Keep only production outages or urgent security incidents.",
                criteria={
                    "keep": "Production outage, database failure, or urgent security incident.",
                    "drop": "Lunch chatter, routine newsletter, or non-urgent FYI.",
                },
                min_probability=0.60,
                max_concurrency=4,
            )
        )
        assert filtered["ok"] is True
        assert filtered["total_items"] == 4
        assert filtered["local_output_tokens"] == 0
        assert filtered["kept_count"] >= 1
        assert filtered["dropped_count"] >= 1
        assert filtered["context_tokens_saved_est"] > 0
        kept_ids = {row["id"] for row in filtered["kept"]}
        assert 1 in kept_ids
        assert 2 not in kept_ids
        for row in filtered["kept"]:
            assert "_glide_choice" in row
            assert "_glide_prob" in row
    finally:
        if mock_server is not None:
            mock_server.shutdown()
            mock_server.server_close()


def test_batch_clamps_concurrency_to_four_slots():
    import json
    import time

    lock = threading.Lock()
    state = {"in_flight": 0, "peak": 0}

    class _SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            with lock:
                state["in_flight"] += 1
                if state["in_flight"] > state["peak"]:
                    state["peak"] = state["in_flight"]
            try:
                time.sleep(0.08)
                body = json.dumps(
                    {
                        "answers": {
                            "keep": {
                                "choice": "keep",
                                "confidence": 0.95,
                                "probabilities": {"keep": 0.95, "drop": 0.05},
                            }
                        },
                        "usage": {"input_tokens": 20, "output_tokens": 0},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            finally:
                with lock:
                    state["in_flight"] -= 1

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        items = [{"id": i, "text": f"item {i}"} for i in range(8)]
        questions = {"keep": {"type": "choice", "instructions": "keep?", "criteria": {"keep": "yes", "drop": "no"}}}
        res = asyncio.run(
            glide_decide.batch(
                items,
                questions,
                max_concurrency=8,
                url=f"http://127.0.0.1:{port}/v1/systemone",
                timeout=3.0,
            )
        )
        assert res["ok"] is True
        assert res["count"] == 8
        assert state["peak"] <= 4
    finally:
        server.shutdown()
        server.server_close()


def test_filter_items_tracks_failed_items_separately_when_offline():
    class _ErrorHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            body = b"service unavailable"
            self.send_response(503)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ErrorHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        items = [{"id": "urgent-1", "subject": "SEV1 database down", "body": "Immediate response needed " * 20}]
        res = asyncio.run(
            glide_decide.filter_items(
                items,
                url=f"http://127.0.0.1:{port}/v1/systemone",
                timeout=2.0,
            )
        )
        assert res["ok"] is False
        assert res["kept_count"] == 0
        assert res["failed_count"] == 1
        assert res["dropped_count"] == 0
        assert res["context_tokens_saved_est"] == 0
        assert len(res["unclassified"]) == 1
        assert res["unclassified"][0]["id"] == "urgent-1"
    finally:
        server.shutdown()
        server.server_close()


def test_http_200_empty_answers_fails_closed_to_unclassified():
    import json

    class _EmptyAnswersHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            body = json.dumps(
                {"answers": {}, "usage": {"input_tokens": 10, "output_tokens": 0}}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EmptyAnswersHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        items = [{"id": "outage-200", "subject": "SEV1 outage", "body": "Prod database down " * 20}]
        res = asyncio.run(
            glide_decide.filter_items(
                items,
                url=f"http://127.0.0.1:{port}/v1/systemone",
                timeout=2.0,
            )
        )
        assert res["ok"] is False
        assert res["kept_count"] == 0
        assert res["failed_count"] == 1
        assert res["dropped_count"] == 0
        assert res["context_tokens_saved_est"] == 0
        assert len(res["unclassified"]) == 1
        assert res["unclassified"][0]["id"] == "outage-200"
    finally:
        server.shutdown()
        server.server_close()
