"""Bounded newline framing for the desktop session holder's readiness pipe."""

import os
import select
import time

RESPONSE_LIMIT = 10 * 1024 * 1024


def read_line(fd, limit, timeout):
    line = bytearray()
    deadline = time.monotonic() + timeout
    while len(line) <= limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise TimeoutError("transport_timeout")
        chunk = os.read(fd, min(65536, limit + 1 - len(line)))
        if not chunk:
            raise EOFError
        line.extend(chunk)
        if b"\n" in chunk:
            if len(line) <= limit and line.count(b"\n") == 1 and line[-1] == 10:
                return line
            break
    raise ValueError("invalid_packet")
