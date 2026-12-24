"""Imported by Python at startup. The suite puts this directory in its children's PYTHONPATH."""

import os
from pathlib import Path

from network_guard import block

EXIT_CODE = 97


def _abort(target):
    with Path(os.environ["NETWORK_ATTEMPTS_FILE"]).open("a") as file:
        file.write(f"{target}\n")
    os._exit(EXIT_CODE)


if "NETWORK_ATTEMPTS_FILE" in os.environ:
    block(setattr, _abort)
