import os
import tempfile
from pathlib import Path

import pytest

from tests.guard.network_guard import block

GUARD = Path(__file__).parent / "guard"


@pytest.fixture(scope="session")
def attempts_file():
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory) / "attempts"


@pytest.fixture(autouse=True)
def network_attempts(monkeypatch, attempts_file):
    """Fail any test that reaches the network of Anthropic, here or in a Python child process.

    The adapter turns connection failures into fixed errors, so raising alone could go unnoticed.
    """

    def record(target):
        with attempts_file.open("a") as file:
            file.write(f"{target}\n")

    block(monkeypatch.setattr, record)
    monkeypatch.setenv("NETWORK_ATTEMPTS_FILE", str(attempts_file))
    paths = [str(GUARD), *filter(None, [os.environ.get("PYTHONPATH")])]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    yield attempts_file
    if attempts_file.exists():
        attempts = attempts_file.read_text().splitlines()
        attempts_file.unlink()
        pytest.fail(f"a test tried to reach the network: {attempts}")
