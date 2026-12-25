"""Guard policy, pending requests and signed one-time approvals.

Partly adapted from Flight-Agent-Evaluator v0.4.0 (environment/approvals.py): an approval is
bound to the hash of the exact request, expires, and is refused if anything differs.
Copyright (c) 2026 Tanmay Mangal. MIT License. See THIRD_PARTY_NOTICES.md.

New here: approvals are signed with a key the agent must not be able to read, and each one
is used up before the order is sent.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_order_lab.canonical import canonical_json
from agent_order_lab.files import locked, write_atomic
from agent_order_lab.journal import Journal
from agent_order_lab.orders import Frozen, Write
from agent_order_lab.strict_json import load_strict_path

MAX_PENDING = 50
Clock = Callable[[], float]


class Policy(Frozen):
    """Fails closed: with no settings, the guard is read-only and allows no symbol."""

    read_only: bool = True
    max_order_value: Decimal = Decimal(0)
    allowed_symbols: frozenset[str] = frozenset()
    approval_ttl_seconds: int = Field(default=300, gt=0)
    duplicate_window_seconds: int = Field(default=86_400, gt=0)


class Pending(Frozen):
    request_id: str
    digest: str
    write: Write
    value: Decimal | None = None
    repeats: str | None = None
    """When an equal order was already sent, the time it was sent."""


class Sent(Frozen):
    key: str
    at: float
    outcome: Literal["accepted", "rejected", "unknown"]


class GuardState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pending: dict[str, Pending] = Field(default_factory=dict)
    sent: list[Sent] = Field(default_factory=list)
    used_nonces: list[str] = Field(default_factory=list)


class Approval(Frozen):
    request_id: str
    digest: str
    expires_at: int
    nonce: str
    allow_duplicate: bool
    mac: str

    def expected_mac(self, key: bytes) -> str:
        payload = canonical_json(self.model_dump(mode="json", exclude={"mac"}))
        return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()


class GuardStore:
    """The guard's private directory. An agent that can write here controls the guard."""

    def __init__(self, root: Path, clock: Clock = time.time) -> None:
        self.root = root
        self.clock = clock
        self.audit = Journal(root / "audit.jsonl")
        self._state = root / "state.json"
        self._approvals = root / "approvals"

    @classmethod
    def create(cls, root: Path, policy: Policy, clock: Clock = time.time) -> GuardStore:
        root.mkdir(parents=True, exist_ok=False)
        store = cls(root, clock)
        store._approvals.mkdir()
        key = root / "approver.key"
        write_atomic(key, secrets.token_hex(32))
        key.chmod(0o600)
        write_atomic(root / "policy.json", policy.model_dump_json(indent=2))
        write_atomic(store._state, GuardState().model_dump_json(indent=2))
        return store

    def policy(self) -> Policy:
        return Policy.model_validate(load_strict_path(self.root / "policy.json"))

    def key(self) -> bytes:
        key = bytes.fromhex((self.root / "approver.key").read_text(encoding="ascii"))
        if len(key) < 32:
            raise ValueError("the approver key is too short")
        return key

    @contextmanager
    def lock(self) -> Iterator[None]:
        with locked(self.root / "guard.lock"):
            yield

    def state(self) -> GuardState:
        return GuardState.model_validate_json(self._state.read_text(encoding="utf-8"))

    def save(self, state: GuardState) -> None:
        write_atomic(self._state, state.model_dump_json(indent=2))

    def log(self, event: str, **details: Any) -> None:
        """Append to the audit log. Call this while holding the lock."""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))
        self.audit.append(event, stamp, details)

    def approval_path(self, request_id: str) -> Path:
        return self._approvals / f"{request_id}.json"

    def read_approval(self, request_id: str) -> Approval | None:
        path = self.approval_path(request_id)
        if not path.is_file():
            return None
        return Approval.model_validate(load_strict_path(path, max_bytes=4096))


class ApprovalError(Exception):
    pass


class Approver:
    """The human side. It must run where the agent cannot."""

    def __init__(self, store: GuardStore) -> None:
        self._store = store

    def pending(self) -> list[Pending]:
        with self._store.lock():
            return list(self._store.state().pending.values())

    def approve(self, request: Pending, *, allow_duplicate: bool = False) -> Approval:
        """Approve exactly the request that was shown, even if its record changed since."""
        store = self._store
        with store.lock():
            current = store.state().pending.get(request.request_id)
            if current is None or current.digest != request.digest:
                raise ApprovalError(f"request {request.request_id} is no longer waiting")
            if request.write.digest() != request.digest:
                raise ApprovalError(f"request {request.request_id} does not match its own hash")
            draft = Approval(
                request_id=request.request_id,
                digest=request.digest,
                expires_at=int(store.clock()) + store.policy().approval_ttl_seconds,
                nonce=secrets.token_hex(16),
                allow_duplicate=allow_duplicate,
                mac="",
            )
            approval = draft.model_copy(update={"mac": draft.expected_mac(store.key())})
            write_atomic(store.approval_path(request.request_id), approval.model_dump_json())
            store.log(
                "approved",
                request_id=request.request_id,
                digest=request.digest,
                order=request.write.describe(),
                allow_duplicate=allow_duplicate,
            )
        return approval

    def deny(self, request_id: str) -> None:
        store = self._store
        with store.lock():
            state = store.state()
            if state.pending.pop(request_id, None) is None:
                raise ApprovalError(f"request {request_id} is not waiting")
            store.save(state)
            store.approval_path(request_id).unlink(missing_ok=True)
            store.log("denied", request_id=request_id)
