# Adapted from Flight-Agent-Evaluator v0.4.0 (src/flight_agent_evaluator/recording/journal.py).
# Copyright (c) 2026 Tanmay Mangal. MIT License. See THIRD_PARTY_NOTICES.md.
#
# Kept: the canonical entry hash, the prev_hash chain and its verification rules, and the
# read limits. Changed: entries carry only what this project needs, and the journal is a file
# that several short-lived processes append to, instead of an in-memory list.
"""Append-only hash-chained journal, stored as JSON Lines.

Each entry's hash covers every field except ``hash``, and each entry names the hash
before it, so editing, dropping or reordering a line breaks the chain from there on.

The chain is unkeyed SHA-256. It detects accidental or careless edits. Someone who can
write the file can also recompute every hash, or cut entries off the end.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Final

from agent_order_lab.orders import Frozen
from agent_order_lab.strict_json import StrictJSONError, loads_strict

GENESIS: Final[str] = "0" * 64
MAX_LINE_BYTES: Final[int] = 1_000_000
MAX_TOTAL_BYTES: Final[int] = 50_000_000


class JournalVerificationError(Exception):
    """Raised when a journal hash chain fails verification."""


class JournalEntry(Frozen):
    seq: int
    time: str
    type: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


def _canonicalise(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def entry_hash(entry: JournalEntry) -> str:
    payload = _canonicalise(entry.model_dump(mode="json", exclude={"hash"}))
    return hashlib.sha256(payload.encode("utf-8", errors="backslashreplace")).hexdigest()


class Journal:
    """A journal file. Callers that share the file must hold a lock while appending."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, entry_type: str, time: str, payload: dict[str, Any]) -> JournalEntry:
        last = self._last()
        draft = JournalEntry(
            seq=last.seq + 1 if last else 1,
            time=time,
            type=entry_type,
            payload=payload,
            prev_hash=last.hash if last else GENESIS,
            hash=GENESIS,
        )
        entry = draft.model_copy(update={"hash": entry_hash(draft)})
        with self.path.open("a", encoding="utf-8", errors="backslashreplace", newline="\n") as file:
            file.write(_canonicalise(entry.model_dump(mode="json")) + "\n")
        return entry

    def _last(self) -> JournalEntry | None:
        """The last entry, read from the end of the file so that appending stays cheap."""
        if not self.path.exists() or self.path.stat().st_size == 0:
            return None
        with self.path.open("rb") as file:
            file.seek(max(0, self.path.stat().st_size - MAX_LINE_BYTES))
            line = file.read().rstrip(b"\n").rpartition(b"\n")[2]
        return self._parse(line, "last journal line")

    @staticmethod
    def _parse(line: bytes, source: str) -> JournalEntry:
        try:
            value = loads_strict(line, max_bytes=MAX_LINE_BYTES, source=source)
            return JournalEntry.model_validate(value)
        except (StrictJSONError, ValueError) as error:
            raise JournalVerificationError(f"{source} is not an entry") from error

    def read(self) -> list[JournalEntry]:
        """Read every entry without checking the chain."""
        if not self.path.exists():
            return []
        if self.path.stat().st_size > MAX_TOTAL_BYTES:
            raise JournalVerificationError(f"{self.path.name} exceeds {MAX_TOTAL_BYTES} bytes")
        with self.path.open("rb") as file:
            return [
                self._parse(line, f"journal line {number}")
                for number, line in enumerate(file, start=1)
            ]

    def verify(self) -> int:
        """Check the whole chain and return the number of entries."""
        previous = GENESIS
        entries = self.read()
        for index, entry in enumerate(entries, start=1):
            if entry.seq != index:
                raise JournalVerificationError(f"sequence gap: expected {index}, got {entry.seq}")
            if entry.prev_hash != previous:
                raise JournalVerificationError(f"chain break at entry {index}")
            if entry.hash != entry_hash(entry):
                raise JournalVerificationError(f"hash mismatch at entry {index}")
            previous = entry.hash
        return len(entries)
