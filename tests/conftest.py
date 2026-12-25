from __future__ import annotations

from pathlib import Path

import pytest

from helpers import FakeKite, GuardedKite, make_account


@pytest.fixture
def kite(tmp_path: Path) -> FakeKite:
    return FakeKite(tmp_path / "broker", make_account())


@pytest.fixture
def guarded(tmp_path: Path) -> GuardedKite:
    return GuardedKite(tmp_path)
