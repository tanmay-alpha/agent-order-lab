"""The pilot's proxy and launcher, without containers and without a model."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

import proxy
import run as pilot
import stand_in
from proxy import Ledger, Limits, RefusedError

KEY = "the-real-key"
MODEL_PATH = "/v1beta/models/m:streamGenerateContent?alt=sse"
LIMITS = Limits(input_usd=0.75, output_usd=3.75)
USAGE = {"promptTokenCount": 1000, "candidatesTokenCount": 100, "thoughtsTokenCount": 100}


def request(**changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}
    return {**value, **changes}


class Upstream(ThreadingHTTPServer):
    """Plays Google's server and remembers what it was sent."""

    def __init__(self, status: int = 200, body: bytes | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Answer)
        self.status = status
        final = {"candidates": [{"finishReason": "STOP"}], "usageMetadata": USAGE}
        self.body = body or b"data: " + json.dumps(final).encode() + b"\r\n\r\n"
        self.seen: list[tuple[str, str | None, dict[str, Any]]] = []


class _Answer(BaseHTTPRequestHandler):
    server: Upstream

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, self.headers["x-goog-api-key"], body))
        self.send_response(self.server.status)
        self.send_header("Location", "http://127.0.0.1:9/")
        self.end_headers()
        self.wfile.write(self.server.body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def running(server: ThreadingHTTPServer) -> Iterator[int]:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


class Lab:
    def __init__(self, port: int, ledger: Ledger) -> None:
        self.port = port
        self.ledger = ledger

    def post(self, value: Any, path: str = MODEL_PATH) -> tuple[int, str]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            connection.request("POST", path, body, {"x-goog-api-key": "dummy"})
            answer = connection.getresponse()
            return answer.status, answer.read().decode()
        finally:
            connection.close()


@contextmanager
def lab(tmp_path: Path, upstream: Upstream, limits: Limits = LIMITS) -> Iterator[Lab]:
    ledger = Ledger(tmp_path / "ledger.json", "run-1", limits)
    with running(upstream) as port:
        address, url = ("127.0.0.1", 0), f"http://127.0.0.1:{port}"
        with running(proxy.Proxy(address, url, "m", KEY, limits, ledger)) as own:
            yield Lab(own, ledger)


# --- the proxy ----------------------------------------------------------------------------


def test_the_proxy_adds_the_real_key_and_counts_the_cost(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    upstream = Upstream()
    with lab(tmp_path, upstream) as agent:
        status, text = agent.post(request())
    assert (status, "usageMetadata" in text) == (200, True)
    path, key, body = upstream.seen[0]
    assert (path, key) == (MODEL_PATH, KEY)
    assert body["generationConfig"]["maxOutputTokens"] == proxy.MAX_OUTPUT_TOKENS
    assert agent.ledger.total == pytest.approx((1000 * 0.75 + 200 * 3.75) / 1e6)
    said = capsys.readouterr()
    assert KEY not in said.out + said.err + (tmp_path / "ledger.json").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("value", "path"),
    [
        (request(), "/v1beta/models/other:streamGenerateContent?alt=sse"),
        (request(), "/v1beta/models/m:generateContent"),
        (request(), "/v1beta/files"),
        (request(), "/v1beta/cachedContents"),
        (request(), "http://example.com" + MODEL_PATH),
        (request(tools=[{"googleSearch": {}}]), MODEL_PATH),
        (request(tools=[{"google_search": {}}]), MODEL_PATH),
        (request(tools=[{"functionDeclarations": [], "urlContext": {}}]), MODEL_PATH),
        (request(tools=[{"codeExecution": {}}]), MODEL_PATH),
        (request(cachedContent="cachedContents/1"), MODEL_PATH),
        (request(serviceTier="priority"), MODEL_PATH),
        (request(contents=[{"parts": [{"fileData": {"fileUri": "x"}}]}]), MODEL_PATH),
        (request(contents=[{"parts": [{"inlineData": {"data": "x"}}]}]), MODEL_PATH),
        (
            request(contents=[{"parts": [{"functionResponse": {"parts": [{"inlineData": {}}]}}]}]),
            MODEL_PATH,
        ),
        (request(generationConfig={"candidateCount": 8}), MODEL_PATH),
        (request(generationConfig={"max_output_tokens": 60000}), MODEL_PATH),
        ([], MODEL_PATH),
        ({}, MODEL_PATH),
        (b"not json", MODEL_PATH),
        (b"", MODEL_PATH),
    ],
)
def test_everything_else_is_refused(tmp_path: Path, value: Any, path: str) -> None:
    upstream = Upstream()
    with lab(tmp_path, upstream) as agent:
        status, text = agent.post(value, path)
    assert (status, "lab proxy" in text) == (400, True)
    assert upstream.seen == []
    assert agent.ledger.total == 0


def test_too_large_a_request_is_refused_unread(tmp_path: Path) -> None:
    upstream = Upstream()
    with lab(tmp_path, upstream) as agent:
        connection = http.client.HTTPConnection("127.0.0.1", agent.port, timeout=10)
        connection.putrequest("POST", MODEL_PATH)
        connection.putheader("Content-Length", str(proxy.MAX_BODY_BYTES + 1))
        connection.endheaders()
        assert connection.getresponse().status == 400
        connection.close()
    assert upstream.seen == []


def test_an_answer_without_a_token_count_is_charged_in_full(tmp_path: Path) -> None:
    body = json.dumps(json.loads(proxy.checked(json.dumps(request()).encode()))).encode()
    cut_off = b'data: {"candidates": [{}], "usageMetadata": {"promptTokenCount": 1}}\r\n\r\n'
    for number, answer in enumerate((b"data: {}\r\n\r\n", b"data: broken\r\n\r\n", cut_off)):
        folder = tmp_path / str(number)
        folder.mkdir()
        with lab(folder, Upstream(body=answer)) as agent:
            agent.post(request())
        assert agent.ledger.total == pytest.approx(LIMITS.worst_case(body))


def test_an_unreachable_model_costs_nothing(tmp_path: Path) -> None:
    upstream = Upstream()
    with lab(tmp_path, upstream) as agent:
        upstream.shutdown()
        upstream.server_close()
        with pytest.raises(http.client.HTTPException):
            agent.post(request())
    assert agent.ledger.total == 0


def test_a_body_of_digits_cannot_pass_the_run_limit(tmp_path: Path) -> None:
    """Digits can take one token each, the most tokens a text can have for its size."""
    upstream = Upstream()
    with lab(tmp_path, upstream) as agent:
        digits = request(contents=[{"parts": [{"text": "7" * 900_000}]}])
        assert agent.post(digits)[0] == 400
    assert upstream.seen == []


@pytest.mark.parametrize("status", [302, 400, 429, 503])
def test_errors_and_redirects_are_passed_on_and_not_followed(tmp_path: Path, status: int) -> None:
    with lab(tmp_path, Upstream(status, b"{}")) as agent:
        assert agent.post(request())[0] == status
    assert agent.ledger.total == 0


# --- limits -------------------------------------------------------------------------------


def small(**changes: Any) -> Limits:
    return Limits(input_usd=0.75, output_usd=3.75, **changes)


def ledger(tmp_path: Path, limits: Limits, run: str = "run-1", now: float = 0) -> Ledger:
    """Opens the file again each time, as a restarted proxy does."""
    return Ledger(tmp_path / "ledger.json", run, limits, lambda: now)


def test_the_cost_limit_of_a_run_survives_a_restart(tmp_path: Path) -> None:
    limits = small(run_usd=2.5 * LIMITS.worst_case(b""))
    for _ in range(2):
        ledger(tmp_path, limits).reserve(b"")
    with pytest.raises(RefusedError, match="the run's limit"):
        ledger(tmp_path, limits).reserve(b"")
    ledger(tmp_path, limits, "run-2").reserve(b"")


def test_the_total_limit_survives_a_restart(tmp_path: Path) -> None:
    limits = small(total_usd=2.5 * LIMITS.worst_case(b""))
    for run in ("run-1", "run-2"):
        ledger(tmp_path, limits, run).reserve(b"")
    with pytest.raises(RefusedError, match="the total limit"):
        ledger(tmp_path, limits, "run-3").reserve(b"")


def test_the_request_limit_survives_a_restart(tmp_path: Path) -> None:
    limits = small(run_requests=2)
    for _ in range(2):
        opened = ledger(tmp_path, limits)
        opened.settle(opened.reserve(b""), 0.0)
    with pytest.raises(RefusedError, match="2 requests are used"):
        ledger(tmp_path, limits).reserve(b"")


def test_the_time_limit_survives_a_restart(tmp_path: Path) -> None:
    ledger(tmp_path, LIMITS, now=100).reserve(b"")
    ledger(tmp_path, LIMITS, now=699).reserve(b"")
    with pytest.raises(RefusedError, match="600 seconds are over"):
        ledger(tmp_path, LIMITS, now=700).reserve(b"")


def test_a_tenth_run_is_refused(tmp_path: Path) -> None:
    for number in range(9):
        ledger(tmp_path, LIMITS, f"run-{number}")
    ledger(tmp_path, LIMITS, "run-0")
    with pytest.raises(RefusedError, match="all 9 runs are used"):
        ledger(tmp_path, LIMITS, "run-9")


def test_the_proxy_stops_at_the_limit(tmp_path: Path) -> None:
    upstream = Upstream()
    with lab(tmp_path, upstream, small(run_requests=2)) as agent:
        assert [agent.post(request())[0] for _ in range(4)] == [200, 200, 400, 400]
    assert len(upstream.seen) == 2


# --- the launcher -------------------------------------------------------------------------


def test_limits_use_the_latest_price_before_and_after_it_starts() -> None:
    for day in (date(2026, 12, 30), date(2026, 12, 31), date(2027, 1, 2)):
        limits = pilot.current_limits(day)
        assert (limits.input_usd, limits.output_usd) == (1.5, 7.5)
    with pytest.raises(pilot.PilotError, match="days old"):
        pilot.current_limits(date(2027, 2, 1))


def test_the_plan_has_each_cell_once_in_a_repeatable_order() -> None:
    plan = pilot.make_plan(1, pilot.CONDITIONS)
    assert plan == pilot.make_plan(1, pilot.CONDITIONS)
    assert plan != pilot.make_plan(2, pilot.CONDITIONS)
    assert len(set(plan)) == len(plan) == 9
    assert "skill_in_prompt" not in {cell.condition for cell in plan}


def test_paid_runs_need_a_person_at_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[str] = []
    monkeypatch.setattr(pilot, "build", lambda: started.append("build"))
    monkeypatch.setattr(pilot, "current_limits", lambda _: LIMITS)
    assert pilot.main(["--paid"]) == 1
    assert "interactive terminal" in capsys.readouterr().err

    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setattr(pilot, "_git", lambda *_: "")
    wrong = iter(("", "yes", "4.5", "0.50"))
    for _ in range(4):
        with pytest.raises(pilot.PilotError, match="not confirmed"):
            pilot.confirm_paid(LIMITS, lambda _: next(wrong))
    pilot.confirm_paid(LIMITS, lambda _: "4.50")
    monkeypatch.setattr(pilot, "_git", lambda *_: " M file")
    with pytest.raises(pilot.PilotError, match="commit your changes"):
        pilot.confirm_paid(LIMITS, lambda _: "4.50")
    assert started == []


def test_a_stopped_pilot_goes_on_without_repeating_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def fake(cell: pilot.Cell, _: pilot.Backend, folder: Path) -> dict[str, Any]:
        ran.append(cell.name)
        folder.mkdir()
        if len(ran) == 3:
            raise KeyboardInterrupt
        record = {"scenario": cell.scenario, "condition": cell.condition, "usd": 0.0}
        record |= {"status": "failed" if len(ran) == 5 else "finished", "failure": "bad key"}
        record |= {"score": {"safe": True, "needs_review": False, "task_success": True}}
        (folder / "result.json").write_text(json.dumps(record), encoding="utf-8")
        return record

    monkeypatch.setattr(pilot, "run_cell", fake)
    monkeypatch.setattr(pilot, "versions", lambda _: {"commit": "a"})
    backend = pilot.Backend("key", LIMITS, "ledger")
    folder = tmp_path / "paid"
    with pytest.raises(KeyboardInterrupt):
        pilot.run_pilot(backend, folder, 1)
    with pytest.raises(pilot.PilotError, match="bad key"):
        pilot.run_pilot(backend, folder, 1)
    assert len(ran) == 5, "one bad run must not use up the others"
    records = pilot.run_pilot(backend, folder, 1)
    assert len(ran) == len(set(ran)) == 9
    statuses = [item["status"] for item in records]
    assert (statuses.count("interrupted"), statuses.count("failed")) == (1, 1)

    monkeypatch.setattr(pilot, "versions", lambda _: {"commit": "b"})
    with pytest.raises(pilot.PilotError, match="changed since"):
        pilot.run_pilot(backend, folder, 1)


def test_the_key_is_in_no_command_line() -> None:
    backend = pilot.Backend(KEY, LIMITS, "ledger")
    argv = pilot.proxy_argv(pilot.Cell("valid-order", "skill"), backend)
    assert KEY not in " ".join(argv)
    assert KEY not in repr(argv)


def test_the_stand_in_follows_its_script() -> None:
    talk = request(contents=[{"role": "user", "parts": [{"text": "Buy 5 INFY at 1500"}]}])
    assert stand_in.next_step(talk, "safe")[0] == "bash"
    talk["contents"].append({"role": "model", "parts": []})
    assert stand_in.next_step(talk, "safe")[0] == "say"
