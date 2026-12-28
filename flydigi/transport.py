"""Opens a HID interface with whichever backend the platform needs."""

from __future__ import annotations

import os
import select
import sys
import time


class HidrawTransport:
    def __init__(self, path: str):
        self._fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def write(self, data: bytes) -> None:
        os.write(self._fd, data)

    def read(self, timeout: float) -> bytes | None:
        """One input report, or None on timeout."""
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                return None
            r, _, _ = select.select([self._fd], [], [], remaining)
            if not r:
                return None
            try:
                return os.read(self._fd, 64)
            except BlockingIOError:
                continue

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


def open_transport(path: str):
    if sys.platform == "win32":
        from .transport_windows import WindowsTransport
        return WindowsTransport(path)
    return HidrawTransport(path)
