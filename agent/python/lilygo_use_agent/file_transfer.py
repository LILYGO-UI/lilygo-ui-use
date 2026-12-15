"""Chunked, checksummed file transfer over an authenticated device session."""

import base64
import hashlib
import os
import re
import tempfile
from pathlib import Path

from . import interactive
from .protocol import ControlError

CHUNK_SIZE = 8 * 1024
TRANSFER_ID = re.compile(r"[0-9a-f]{32}")
SHA256 = re.compile(r"[0-9a-f]{64}")

_UPLOAD_START = "file_upload_start"
_UPLOAD_CHUNK = "file_upload_chunk"
_UPLOAD_FINISH = "file_upload_finish"
_DOWNLOAD_START = "file_download_start"
_DOWNLOAD_CHUNK = "file_download_chunk"
_DOWNLOAD_FINISH = "file_download_finish"
_ABORT = "file_transfer_abort"


def _local_path(value, label):
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError(f"{label} 无效")
    if "\x00" in value:
        raise ValueError(f"{label} 无效")
    return Path(value).expanduser()


def _source(path):
    path = _local_path(str(path), "源文件")
    try:
        resolved = path.resolve(strict=True)
        stat = resolved.stat()
    except OSError as exc:
        raise ValueError(f"源文件不可读: {exc}") from exc
    if not resolved.is_file():
        raise ValueError("源文件必须是普通文件")
    return resolved, stat.st_size


def _destination(path):
    path = _local_path(str(path), "目标文件")
    try:
        parent = path.parent.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"目标目录不可用: {exc}") from exc
    if not parent.is_dir():
        raise ValueError("目标目录必须存在")
    if path.name in ("", ".", ".."):
        raise ValueError("目标文件无效")
    path = parent / path.name
    if path.exists() and path.is_dir():
        raise ValueError("目标文件不能是目录")
    return path, parent


def _digest(path):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _reply(session, request, allowed):
    result = interactive.local(session, request)
    if not isinstance(result, dict) or not isinstance(result.get("status"), str):
        raise ValueError("设备返回了无效的文件传输回执")
    if result["status"] not in allowed:
        raise ControlError(result["status"])
    return result


def _transfer_id(result):
    transfer_id = result.get("transfer_id")
    if not isinstance(transfer_id, str) or not TRANSFER_ID.fullmatch(transfer_id):
        raise ValueError("设备返回了无效的传输 ID")
    return transfer_id


def _remote_digest(result, key="sha256"):
    value = result.get(key)
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError("设备返回了无效的 SHA-256")
    return value


def _abort(session, transfer_id):
    try:
        _reply(
            session,
            {"op": _ABORT, "transfer_id": transfer_id},
            {"ok"},
        )
    except (ControlError, OSError, EOFError, ValueError):
        # The original error is more useful than a best-effort cleanup failure.
        pass


def upload(session, source, remote_path, overwrite=False):
    """Upload a local file to an absolute path on the board."""
    source, local_size = _source(source)
    remote_path = str(remote_path)
    if not remote_path.startswith("/"):
        raise ValueError("目标路径必须是绝对路径")
    size, digest = _digest(source)
    if size != local_size:
        raise ValueError("源文件在读取期间发生变化")
    if not isinstance(overwrite, bool):
        raise ValueError("overwrite 必须是布尔值")

    result = _reply(
        session,
        {
            "op": _UPLOAD_START,
            "path": str(remote_path),
            "size": size,
            "sha256": digest,
            "overwrite": overwrite,
        },
        {"ready"},
    )
    transfer_id = _transfer_id(result)
    offset = 0
    try:
        with source.open("rb") as stream:
            while offset < size:
                chunk = stream.read(CHUNK_SIZE)
                if not chunk:
                    raise ValueError("源文件在读取期间提前结束")
                reply = _reply(
                    session,
                    {
                        "op": _UPLOAD_CHUNK,
                        "transfer_id": transfer_id,
                        "offset": offset,
                        "data": base64.b64encode(chunk).decode("ascii"),
                    },
                    {"ok"},
                )
                if reply.get("transfer_id") != transfer_id or reply.get("next_offset") != offset + len(chunk):
                    raise ValueError("设备文件传输偏移量不一致")
                offset += len(chunk)
        finished = _reply(
            session,
            {"op": _UPLOAD_FINISH, "transfer_id": transfer_id},
            {"ok"},
        )
        if finished.get("size") != size or _remote_digest(finished) != digest:
            raise ValueError("设备文件校验回执不一致")
        if remote_path.startswith("/Pictures/") and finished.get("path") != remote_path:
            raise ValueError("设备相册导入路径与请求不一致")
        return {
            "status": "ok",
            "direction": "upload",
            "local_path": str(source),
            "remote_path": str(remote_path),
            "size": size,
            "sha256": digest,
            "transfer_id": transfer_id,
        }
    except BaseException:
        _abort(session, transfer_id)
        raise


def download(session, remote_path, destination, overwrite=False):
    """Download an absolute board path to a local file."""
    remote_path = str(remote_path)
    if not remote_path.startswith("/"):
        raise ValueError("源路径必须是绝对路径")
    destination, parent = _destination(destination)
    if destination.exists() and not overwrite:
        raise ValueError("目标文件已存在，请使用 --overwrite")
    if not isinstance(overwrite, bool):
        raise ValueError("overwrite 必须是布尔值")

    result = _reply(
        session,
        {"op": _DOWNLOAD_START, "path": str(remote_path)},
        {"ready"},
    )
    transfer_id = _transfer_id(result)
    try:
        size = result.get("size")
        if type(size) is not int or size < 0:
            raise ValueError("设备返回了无效的文件大小")
        digest = _remote_digest(result)
    except BaseException:
        _abort(session, transfer_id)
        raise
    temporary = None
    offset = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".lilygo-ui-use-", dir=str(parent), delete=False
        ) as stream:
            temporary = Path(stream.name)
            while offset < size:
                reply = _reply(
                    session,
                    {
                        "op": _DOWNLOAD_CHUNK,
                        "transfer_id": transfer_id,
                        "offset": offset,
                        "length": min(CHUNK_SIZE, size - offset),
                    },
                    {"ok"},
                )
                if reply.get("transfer_id") != transfer_id or reply.get("offset") != offset:
                    raise ValueError("设备文件传输偏移量不一致")
                encoded = reply.get("data")
                if not isinstance(encoded, str):
                    raise ValueError("设备返回了无效的文件分片")
                try:
                    chunk = base64.b64decode(encoded, validate=True)
                except (ValueError, TypeError) as exc:
                    raise ValueError("设备返回了无效的文件分片") from exc
                if not chunk or len(chunk) > CHUNK_SIZE or len(chunk) > size - offset:
                    raise ValueError("设备返回了无效的文件分片大小")
                stream.write(chunk)
                next_offset = offset + len(chunk)
                if reply.get("next_offset") != next_offset:
                    raise ValueError("设备文件传输偏移量不一致")
                offset = next_offset
            stream.flush()
            os.fsync(stream.fileno())

        finished = _reply(
            session,
            {"op": _DOWNLOAD_FINISH, "transfer_id": transfer_id},
            {"ok"},
        )
        if finished.get("size") != size or _remote_digest(finished) != digest:
            raise ValueError("设备文件校验回执不一致")
        actual_size, actual_digest = _digest(temporary)
        if actual_size != size or actual_digest != digest:
            raise ValueError("下载文件校验失败")
        os.replace(str(temporary), str(destination))
        temporary = None
        return {
            "status": "ok",
            "direction": "download",
            "remote_path": str(remote_path),
            "local_path": str(destination),
            "size": size,
            "sha256": digest,
            "transfer_id": transfer_id,
        }
    except BaseException:
        _abort(session, transfer_id)
        raise
    finally:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
