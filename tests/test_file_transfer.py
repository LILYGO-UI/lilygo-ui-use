"""Host-side coverage for the authenticated chunked file-transfer client."""

import base64
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# ruff: noqa: E402 -- test the workspace package without installation
ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT / "agent/python"))
from lilygo_use_agent import file_transfer


class FakeTransferDevice:
    def __init__(self, root):
        self.root = root
        self.active = None
        self.calls = []

    def _path(self, value):
        path = self.root / Path(value).name
        return path

    def request(self, _session, request):
        self.calls.append(request)
        op = request["op"]
        if op == "file_upload_start":
            path = self._path(request["path"])
            if path.exists() and not request["overwrite"]:
                return {"status": "file_exists"}
            self.active = {
                "direction": "upload",
                "id": "a" * 32,
                "path": path,
                "size": request["size"],
                "sha256": request["sha256"],
                "data": bytearray(),
            }
            return {"status": "ready", "transfer_id": self.active["id"]}
        if op == "file_upload_chunk":
            if not self.active or self.active["id"] != request["transfer_id"]:
                return {"status": "file_transfer_not_active"}
            chunk = base64.b64decode(request["data"])
            if request["offset"] != len(self.active["data"]):
                return {"status": "file_transfer_offset"}
            self.active["data"].extend(chunk)
            return {
                "status": "ok",
                "transfer_id": self.active["id"],
                "next_offset": len(self.active["data"]),
            }
        if op == "file_upload_finish":
            active = self.active
            if not active or len(active["data"]) != active["size"]:
                return {"status": "file_transfer_incomplete"}
            digest = hashlib.sha256(active["data"]).hexdigest()
            if digest != active["sha256"]:
                return {"status": "file_checksum_mismatch"}
            active["path"].write_bytes(active["data"])
            self.active = None
            return {"status": "ok", "size": active["size"], "sha256": digest}
        if op == "file_download_start":
            path = self._path(request["path"])
            if not path.is_file():
                return {"status": "file_not_found"}
            data = path.read_bytes()
            self.active = {
                "direction": "download",
                "id": "b" * 32,
                "path": path,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "data": data,
            }
            return {
                "status": "ready",
                "transfer_id": self.active["id"],
                "size": len(data),
                "sha256": self.active["sha256"],
            }
        if op == "file_download_chunk":
            active = self.active
            if not active or active["id"] != request["transfer_id"]:
                return {"status": "file_transfer_not_active"}
            offset = request["offset"]
            chunk = active["data"][offset : offset + request["length"]]
            return {
                "status": "ok",
                "transfer_id": active["id"],
                "offset": offset,
                "next_offset": offset + len(chunk),
                "data": base64.b64encode(chunk).decode("ascii"),
            }
        if op == "file_download_finish":
            active = self.active
            if not active:
                return {"status": "file_transfer_not_active"}
            self.active = None
            return {"status": "ok", "size": active["size"], "sha256": active["sha256"]}
        if op == "file_transfer_abort":
            self.active = None
            return {"status": "ok", "aborted": True}
        raise AssertionError(request)


class FileTransfer(unittest.TestCase):
    def test_gallery_receipt_must_confirm_the_picture_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'source.png'
            source.write_bytes(b'example')
            device = FakeTransferDevice(Path(tmp))
            with patch.object(file_transfer.interactive, 'local', device.request):
                with self.assertRaisesRegex(ValueError, '相册导入路径'):
                    file_transfer.upload('1' * 32, source, '/Pictures/logo.png')

    def test_source_does_not_apply_the_old_256_mib_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "sparse.bin"
            source.touch()
            with source.open("r+b") as stream:
                stream.truncate(256 * 1024 * 1024 + 1)
            resolved, size = file_transfer._source(source)
            self.assertEqual(resolved, source.resolve())
            self.assertEqual(size, 256 * 1024 * 1024 + 1)

    def test_upload_is_chunked_and_checksummed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.bin"
            source.write_bytes(bytes(range(256)) * 100)
            remote = root / "remote.bin"
            device = FakeTransferDevice(root)
            with patch.object(file_transfer.interactive, "local", device.request):
                result = file_transfer.upload("1" * 32, source, remote)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(remote.read_bytes(), source.read_bytes())
            self.assertGreater(
                sum(call["op"] == "file_upload_chunk" for call in device.calls), 1
            )
            self.assertEqual(device.active, None)

    def test_download_writes_atomically_and_rejects_existing_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / "remote.bin"
            payload = bytes(range(251)) * 100
            remote.write_bytes(payload)
            destination = root / "download.bin"
            device = FakeTransferDevice(root)
            with patch.object(file_transfer.interactive, "local", device.request):
                result = file_transfer.download("2" * 32, remote, destination)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(destination.read_bytes(), payload)
            destination.write_bytes(b"keep")
            with patch.object(file_transfer.interactive, "local", device.request):
                with self.assertRaisesRegex(ValueError, "目标文件已存在"):
                    file_transfer.download("2" * 32, remote, destination)

    def test_failed_upload_aborts_the_remote_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.bin"
            source.write_bytes(b"small")
            device = FakeTransferDevice(root)
            original = device.request

            def fail_finish(session, request):
                if request["op"] == "file_upload_finish":
                    return {"status": "file_checksum_mismatch"}
                return original(session, request)

            with patch.object(file_transfer.interactive, "local", fail_finish):
                with self.assertRaisesRegex(Exception, "file_checksum_mismatch"):
                    file_transfer.upload("3" * 32, source, root / "remote.bin")
            self.assertIsNone(device.active)
            self.assertTrue(any(call["op"] == "file_transfer_abort" for call in device.calls))


if __name__ == "__main__":
    unittest.main()
