from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.harness import Stack, running_stack


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[Stack]:
    """A fresh platform API wired to fresh mock upstreams, with its own database."""
    with running_stack(tmp_path) as running:
        yield running
