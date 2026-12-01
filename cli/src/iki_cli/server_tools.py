"""The CLI's deployment commands use the same Python as the server image."""

import sys
from typing import TextIO


def available(err: TextIO) -> bool:
    if sys.version_info >= (3, 14):
        return True
    err.write("error: this command needs Iki's server tools. Run it with Python 3.14 or newer.\n")
    return False
