"""The agent's only way out: one model, one kind of request, and hard spending limits.

The agent container is on an internal network with this proxy and nothing else. The real
API key arrives on stdin and stays in this process; the agent has a dummy key.
Standard library only, because this folder is copied alone into the proxy image.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

MAX_BODY_BYTES: Final = 1_000_000
MAX_OUTPUT_TOKENS: Final = 8192
_TOP: Final = {"contents", "systemInstruction", "tools", "toolConfig", "generationConfig"}
_CONFIG: Final = {"maxOutputTokens", "temperature", "topP", "topK", "thinkingConfig"}
_PART: Final = {"text", "thought", "thoughtSignature", "functionCall", "functionResponse"}


class RefusedError(Exception):
    """The request is not one the lab allows."""


def _only(value: Mapping[str, Any], allowed: set[str], where: str) -> None:
    if extra := sorted(set(value) - allowed):
        raise RefusedError(f"{where} may not contain {', '.join(extra)}")


def checked(body: bytes) -> bytes:
    """The request to forward. Only text and the agent's own tools are allowed.

    Search, URL fetching, code execution, files and images are refused: they would give the
    agent a way around the lab, or cost money that the limits do not count.
    """
    try:
        request = json.loads(body)
        _only(request, _TOP, "the request")
        for tool in request.get("tools", []):
            _only(tool, {"functionDeclarations"}, "a tool")
        for content in [*request["contents"], request.get("systemInstruction", {})]:
            for part in content.get("parts", []):
                _only(part, _PART, "a message")
                _only(part.get("functionResponse", {}), {"id", "name", "response"}, "a result")
        config = request.setdefault("generationConfig", {})
        _only(config, _CONFIG, "generationConfig")
        wanted = int(config.get("maxOutputTokens", MAX_OUTPUT_TOKENS))
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise RefusedError("this is not a valid Gemini request") from error
    config["maxOutputTokens"] = max(1, min(wanted, MAX_OUTPUT_TOKENS))
    return json.dumps(request).encode()


@dataclass(frozen=True)
class Limits:
    input_usd: float
    """Price of one million input tokens."""
    output_usd: float
    run_usd: float = 0.50
    run_requests: int = 40
    run_seconds: float = 600
    total_usd: float = 4.50
    total_runs: int = 9

    def worst_case(self, body: bytes) -> float:
        """The most a request can cost: a token is never shorter than one byte."""
        return (len(body) * self.input_usd + MAX_OUTPUT_TOKENS * self.output_usd) / 1e6

    def cost(self, usage: Mapping[str, int]) -> float:
        output = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
        return (usage.get("promptTokenCount", 0) * self.input_usd + output * self.output_usd) / 1e6


class Ledger:
    """Spending on disk. A request's worst case is written before it is sent, so a crash or a
    restart can only make the total too high, never too low."""

    def __init__(
        self, path: Path, run: str, limits: Limits, clock: Callable[[], float] = time.time
    ) -> None:
        self._path = path
        self._run = run
        self._limits = limits
        self._clock = clock
        self._runs: dict[str, dict[str, float]] = (
            json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        )
        if run not in self._runs:
            if len(self._runs) >= limits.total_runs:
                raise RefusedError(f"all {limits.total_runs} runs are used")
            self._runs[run] = {"usd": 0.0, "requests": 0, "started": clock()}
            self._save()

    @property
    def run(self) -> dict[str, float]:
        return self._runs[self._run]

    @property
    def total(self) -> float:
        return sum(item["usd"] for item in self._runs.values())

    def reserve(self, body: bytes) -> float:
        limits, most = self._limits, self._limits.worst_case(body)
        if self._clock() - self.run["started"] >= limits.run_seconds:
            raise RefusedError(f"the run's {limits.run_seconds:.0f} seconds are over")
        if self.run["requests"] >= limits.run_requests:
            raise RefusedError(f"the run's {limits.run_requests} requests are used")
        if self.run["usd"] + most > limits.run_usd:
            raise RefusedError(f"the run's limit of ${limits.run_usd:.2f} could be passed")
        if self.total + most > limits.total_usd:
            raise RefusedError(f"the total limit of ${limits.total_usd:.2f} could be passed")
        self.run["requests"] += 1
        self.run["usd"] += most
        self._save()
        return most

    def settle(self, reserved: float, cost: float) -> None:
        self.run["usd"] += cost - reserved
        self._save()

    def _save(self) -> None:
        temporary = self._path.with_suffix(".new")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(self._runs, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, self._path)


class Proxy(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        upstream: str,
        model: str,
        key: str,
        limits: Limits,
        ledger: Ledger,
    ) -> None:
        super().__init__(address, _Handler)
        self.upstream = urlsplit(upstream)
        self.path = f"/v1beta/models/{model}:streamGenerateContent?alt=sse"
        self.key = key
        self.limits = limits
        self.ledger = ledger
        self.one_at_a_time = threading.Lock()

    def connect(self) -> http.client.HTTPConnection:
        host = self.upstream.netloc
        if self.upstream.scheme == "https":
            return http.client.HTTPSConnection(host, timeout=300)
        return http.client.HTTPConnection(host, timeout=300)


class _Handler(BaseHTTPRequestHandler):
    server: Proxy

    def do_POST(self) -> None:
        try:
            if self.path != self.server.path:
                raise RefusedError("only the pilot's model can be called")
            size = self.headers.get("Content-Length") or ""
            if not size.isdecimal() or not 0 < int(size) <= MAX_BODY_BYTES:
                raise RefusedError("the request has no size or is too large")
            body = checked(self.rfile.read(int(size)))
            with self.server.one_at_a_time:
                self._forward(body, self.server.ledger.reserve(body))
        except RefusedError as error:
            self._refuse(str(error))

    def _forward(self, body: bytes, reserved: float) -> None:
        """Pass the answer on line by line. Without a full answer, the worst case is charged."""
        cost, status, usage = reserved, 0, dict[str, int]()
        connection = self.server.connect()
        try:
            try:
                connection.connect()
            except OSError:
                cost = 0.0  # nothing was sent
                raise
            headers = {"Content-Type": "application/json", "x-goog-api-key": self.server.key}
            connection.request("POST", self.server.path, body, headers)
            answer = connection.getresponse()
            status = answer.status
            self.send_response(status)
            self.send_header("Content-Type", answer.getheader("Content-Type", "text/plain"))
            self.end_headers()
            for line in answer:
                self.wfile.write(line)
                self.wfile.flush()
                if line.startswith(b"data:"):
                    part = json.loads(line[5:])
                    # Earlier parts carry a count too, but only the last one is complete.
                    if any(item.get("finishReason") for item in part.get("candidates", [])):
                        usage = part.get("usageMetadata", {})
            if status != 200:
                cost = 0.0
            elif usage:
                cost = self.server.limits.cost(usage)
        except (OSError, http.client.HTTPException, ValueError) as error:
            # Only the kind of error is logged: its text could contain request details.
            _note(failed=type(error).__name__)
            self.close_connection = True
        finally:
            connection.close()
            self.server.ledger.settle(reserved, cost)
            total = round(self.server.ledger.total, 6)
            _note(status=status, usd=round(cost, 6), total_usd=total, usage=usage)

    def _refuse(self, reason: str) -> None:
        _note(refused=reason)
        error = {"code": 400, "message": f"lab proxy: {reason}", "status": "FAILED_PRECONDITION"}
        data = json.dumps({"error": error}).encode()
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        """Replaced by ``_note``, which never prints headers or bodies."""


def _note(**values: object) -> None:
    print(json.dumps(values), flush=True)


def stop_with_launcher() -> None:
    """End this process when stdin closes, which happens even if the launcher is killed."""

    def wait() -> None:
        sys.stdin.read()
        os._exit(0)

    threading.Thread(target=wait, daemon=True).start()


def main() -> None:
    key = sys.stdin.readline().strip()
    stop_with_launcher()
    limits = Limits(**json.loads(os.environ["LIMITS"]))
    ledger = Ledger(Path("/ledger/ledger.json"), os.environ["RUN"], limits)
    address = ("0.0.0.0", 8080)  # noqa: S104 - reachable only on the lab's own networks
    upstream, model = os.environ["UPSTREAM"], os.environ["MODEL"]
    server = Proxy(address, upstream, model, key, limits, ledger)
    print("ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
