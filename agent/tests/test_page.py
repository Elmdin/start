import json
import threading
import urllib.error
import urllib.request

import pytest

from agent import clients, worker
from agent.worker import WorkerError, make_page_server, page_row

IDEA = {"spec": {"kind": "startup-request", "action": "new", "idea": "  a marketplace  "}}
STEER = {"spec": {"kind": "startup-request", "action": "steer", "packet_id": 7}}
DECISION = {"spec": {"kind": "startup-decision", "packet_id": 7, "decision_id": "market", "choice": "B2B"}}


def test_page_row_accepts_the_three_page_writes_and_keeps_only_known_fields():
    assert page_row({**IDEA, "spec": {**IDEA["spec"], "extra": "x"}}) == {
        "title": "request", "spec": {"kind": "startup-request", "action": "new", "idea": "a marketplace"}}
    assert page_row(STEER) == {"title": "request", "spec": {"kind": "startup-request", "action": "steer", "packet_id": 7}}
    assert page_row(DECISION) == {"title": "decision", "spec": DECISION["spec"]}


@pytest.mark.parametrize("body", [
    None, [], "x", {}, {"spec": "x"},
    {"spec": {"kind": "startup-packet", "packet": {}}},  # only the worker writes packets
    {"spec": {"kind": "startup-error", "message": "x"}},
    {"title": "card", "spec": {"card": {}}},  # OpenMath cards
    {"spec": {"kind": "startup-request", "action": "delete"}},
    {"spec": {"kind": "startup-request", "action": "new", "idea": "   "}},
    {"spec": {"kind": "startup-request", "action": "new", "idea": "x" * (worker.MAX_IDEA_CHARS + 1)}},
    {"spec": {"kind": "startup-request", "action": "steer", "packet_id": True}},
    {"spec": {"kind": "startup-request", "action": "steer", "packet_id": "7"}},
    {"spec": {"kind": "startup-decision", "packet_id": 0, "decision_id": "a", "choice": "b"}},
    {"spec": {"kind": "startup-decision", "packet_id": 7, "decision_id": "", "choice": "b"}},
])
def test_page_row_rejects_anything_else(body):
    with pytest.raises(WorkerError):
        page_row(body)


@pytest.fixture
def server(tmp_path):
    (tmp_path / "index.html").write_text("<p>feed</p>")
    saved, failures = [], []

    def save(row):
        if failures:
            raise clients.ClientError(failures[0])
        saved.append(row)
        return {"id": len(saved), **row}

    srv = make_page_server(save, tmp_path, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", saved, failures
    srv.shutdown()
    srv.server_close()


def post(base, path, data):
    request = urllib.request.Request(base + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


def test_server_saves_a_valid_page_write(server):
    base, saved, _ = server
    status, body = post(base, "/api/rows", json.dumps(IDEA).encode())
    assert status == 201
    assert saved == [page_row(IDEA)]
    assert body[0]["id"] == 1


def test_server_refuses_rows_the_page_may_not_write(server):
    base, saved, _ = server
    status, _ = post(base, "/api/rows", json.dumps({"spec": {"kind": "startup-packet"}}).encode())
    assert status == 400
    assert post(base, "/api/rows", b"not json")[0] == 400
    assert post(base, "/api/other", json.dumps(IDEA).encode())[0] == 404
    assert post(base, "/api/rows", b"x" * (worker.MAX_BODY_BYTES + 1))[0] == 413
    assert saved == []


def test_server_reports_a_feed_failure_without_details(server):
    base, _, failures = server
    failures.append("HTTP 401 sb_secret_should_not_leak")
    status, body = post(base, "/api/rows", json.dumps(DECISION).encode())
    assert status == 502
    assert "sb_secret" not in json.dumps(body)


def test_server_serves_the_page(server):
    base, _, _ = server
    with urllib.request.urlopen(base + "/index.html", timeout=5) as response:
        assert response.read() == b"<p>feed</p>"


def test_worker_writes_with_the_secret_key_and_requires_it(monkeypatch):
    calls = []
    monkeypatch.setattr(clients, "supabase_insert", lambda url, key, table, row: calls.append(key) or {"id": 1})
    env = {"OPENAI_API_KEY": "o", "SUPABASE_URL": "https://x.supabase.co", "SUPABASE_ANON_KEY": "public",
           "SUPABASE_SECRET_KEY": "server-only"}
    worker.real_deps(env).save({"title": "t", "spec": {}})
    assert calls == ["server-only"]
    with pytest.raises(clients.ClientError, match="SUPABASE_SECRET_KEY"):
        worker.real_deps({k: v for k, v in env.items() if k != "SUPABASE_SECRET_KEY"})
