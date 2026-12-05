from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.fixture
def make_junction() -> Callable[[Path, Path], None]:
    if sys.platform != "win32":
        pytest.skip("Windows junctions are only available on Windows")
    from _winapi import CreateJunction

    def create(link: Path, target: Path) -> None:
        CreateJunction(str(target), str(link))

    return create
