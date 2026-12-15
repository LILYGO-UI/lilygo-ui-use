"""Small wire-protocol helpers shared by the desktop Agent client."""

import hashlib
import json
import re


PORT = 41784
LIMIT = 16 * 1024

# File transfers are carried as bounded JSON messages over the same authenticated
# session as UI control. The chunk payload is deliberately kept below LIMIT.
FILE_OPS = frozenset({
    "file_upload_start",
    "file_upload_chunk",
    "file_upload_finish",
    "file_download_start",
    "file_download_chunk",
    "file_download_finish",
    "file_transfer_abort",
})


class ControlError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def packet(out, obj):
    out.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")
    out.flush()


def message(stream, limit=LIMIT):
    line = stream.readline(limit + 1)
    if not line:
        raise EOFError()
    if len(line) > limit or not line.endswith(b"\n"):
        raise ControlError("invalid_request")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ControlError("invalid_request")
    return obj


def pairing_code(fingerprint, client_nonce, server_nonce):
    if not all(
        isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)
        for value in (fingerprint, client_nonce, server_nonce)
    ):
        raise ControlError("invalid_pairing")
    raw = hashlib.sha256(
        b"lilygo-use-pair-v1\0" + bytes.fromhex(fingerprint + client_nonce + server_nonce)
    ).digest()
    return f"{int.from_bytes(raw[:8], 'big') % 100000000:08d}"
