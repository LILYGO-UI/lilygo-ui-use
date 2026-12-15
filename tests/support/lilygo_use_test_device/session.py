"""Single exclusive, expiring screen lease over the paired device channel."""

import base64
import hashlib
import secrets
import threading
import time
from pathlib import Path

from . import endpoint
from .endpoint import APP, LAUNCHER, ControlError


class Sessions:
    def __init__(self, installed=(), clock=time.monotonic, lifetime=120, blocked=(), file_root=None):
        self.installed = set(installed)
        self.blocked = frozenset(blocked)
        self.clock, self.lifetime = clock, lifetime
        self.lock = threading.RLock()
        self.active = None
        self.current = None
        self.transfer = None
        self.file_root = Path(file_root) if file_root else None
        if self.file_root:
            self.file_root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def expire(self):
        with self.lock:
            if self.active and self.active["deadline"] <= self.clock():
                self.active = self.current = self.transfer = None

    def release(self, owner=None):
        with self.lock:
            if self.active and (owner is None or owner == self.active["owner"]):
                self.active = self.current = self.transfer = None

    @property
    def apps(self):
        return {a for a in self.installed | {LAUNCHER} if APP.fullmatch(a)} - self.blocked

    def catalog(self):
        ids = sorted(self.apps)
        return dict(app_policy="denylist", apps=ids, app_catalog=[
            dict(id=app, name=app.rsplit('.', 1)[1], launchable=app != LAUNCHER) for app in ids
        ])

    def connect(self, owner):
        with self.lock:
            self.expire()
            if self.active:
                raise ControlError("board_busy")
            self.current = None
            token = secrets.token_urlsafe(32)
            self.active = dict(owner=owner, token=token, deadline=self.clock() + self.lifetime)
            return dict(
                status="ok",
                session=token,
                expires_in=self.lifetime,
                capabilities=[
                    "list_apps",
                    "observe",
                    "open_app",
                    "home",
                    "tap",
                    "swipe",
                    "type_text",
                    "tree",
                    "file_upload",
                    "file_download",
                ],
                **self.catalog(),
            )

    def observe(self):
        self.current = None
        state = endpoint.read_state()
        if state["app_id"] in self.blocked or not APP.fullmatch(state["app_id"]):
            raise ControlError("app_not_authorized")
        meta, pixels = endpoint.call(state, "OBS")
        if state != endpoint.read_state() or meta["app_id"] != state["app_id"] or meta["pid"] != state["pid"]:
            raise ControlError("stale_observation")
        if (meta["width"] > meta["height"]) != (state["orientation"] == "landscape"):
            raise ControlError("stale_observation")
        w, h = meta["pixel_width"], meta["pixel_height"]
        if meta["pixel_rotation"] in (90, 270):
            w, h = h, w
        if (w, h) != (meta["width"], meta["height"]):
            raise ControlError("capture_unsupported")
        png = endpoint.png_rgb(pixels, meta["pixel_width"], meta["pixel_height"], meta["pixel_rotation"])
        frame = secrets.token_hex(16)
        refs, targets, nodes = {}, {}, []
        for item in meta["nodes"]:
            native = item["ref"]
            ref = frame + "." + native
            refs[ref] = native
            if state["app_id"] == LAUNCHER and item.get("app_id"):
                targets[ref] = item["app_id"]
                item = {**item, "tappable": item["app_id"] in self.apps - {LAUNCHER}}
            nodes.append(
                {**item, "ref": ref, "parent": frame + "." + item["parent"] if item["parent"] else None}
            )
        self.current = dict(
            frame=frame,
            state=state,
            stamp=meta["stamp"],
            refs=refs,
            targets=targets,
            width=meta["width"],
            height=meta["height"],
        )
        return dict(
            status="ok",
            frame_id=frame,
            foreground=state["app_id"],
            control_mode="native" if nodes else "coordinate",
            generation=state["generation"],
            orientation=state["orientation"],
            width=meta["width"],
            height=meta["height"],
            source=meta["source"],
            pixel_format=meta["pixel_format"],
            nodes=nodes,
            png=base64.b64encode(png).decode("ascii"),
            sha256=hashlib.sha256(png).hexdigest(),
            verification="observed",
        )

    def fresh(self, code):
        try:
            observed = self.observe()
        except ControlError as error:
            return dict(status=error.code, action="not_dispatched")
        if observed["status"] != "ok":
            return {"status": observed["status"], "action": "not_dispatched"}
        return dict(status=code, action="not_dispatched", observation=observed)

    def execute(self, owner, request):
        with self.lock:
            self.expire()
            op = request.get("op")
            if op == "connect" and set(request) == {"op"}:
                return self.connect(owner)
            if (
                not self.active
                or owner != self.active["owner"]
                or not isinstance(request.get("session"), str)
                or not secrets.compare_digest(request["session"], self.active["token"])
            ):
                raise ControlError("no_session")
            self.active["deadline"] = self.clock() + self.lifetime
            if op == "disconnect":
                self.release(owner)
                return dict(status="ok", disconnected=True)
            if op == "observe":
                return self.observe()
            if op == "list_apps" and set(request) == {"op", "session"}:
                return dict(status="ok", **self.catalog())
            if op.startswith("file_"):
                return self.file_operation(request)
            current = self.current
            self.current = None  # Every action consumes its frame, including an uncertain dispatch.
            if (
                not current
                or request.get("frame_id") != current["frame"]
                or endpoint.read_state() != current["state"]
            ):
                return self.fresh("stale_observation")
            try:
                args = self.command(op, request, current)
                meta, _ = endpoint.call(
                    current["state"], " ".join([args[0], current["stamp"], *args[1:]]), action=True
                )
            except ControlError as exc:
                if exc.code == "stale_observation":
                    return self.fresh(exc.code)
                if exc.code == "unknown":
                    return dict(status="unknown", action="unknown", verification="observe_again")
                raise
            return dict(status=meta["status"], action="dispatched", verification="observe_again")

    def file_path(self, value):
        if not isinstance(value, str) or not value.startswith("/"):
            raise ControlError("invalid_file_path")
        path = Path(value)
        if any(part in (".", "..") for part in path.parts):
            raise ControlError("invalid_file_path")
        if not self.file_root:
            return path
        return self.file_root / path.name

    def file_operation(self, request):
        op = request.get("op")
        if op == "file_upload_start":
            if self.transfer:
                raise ControlError("file_transfer_busy")
            path = self.file_path(request.get("path"))
            size = request.get("size")
            digest = request.get("sha256")
            if type(size) is not int or size < 0:
                raise ControlError("invalid_file_size")
            if not isinstance(digest, str) or len(digest) != 64:
                raise ControlError("invalid_file_checksum")
            if path.exists() and not request.get("overwrite", False):
                raise ControlError("file_exists")
            transfer_id = secrets.token_hex(16)
            temporary = path.with_name(".lilygo-use-transfer-" + transfer_id)
            self.transfer = dict(
                id=transfer_id,
                upload=True,
                path=path,
                temporary=temporary,
                size=size,
                digest=digest,
                data=bytearray(),
            )
            return dict(status="ready", transfer_id=transfer_id, size=size, offset=0, sha256=digest)
        if op == "file_upload_chunk":
            transfer = self.transfer
            if not transfer or not transfer["upload"]:
                raise ControlError("file_transfer_not_active")
            if request.get("transfer_id") != transfer["id"] or request.get("offset") != len(transfer["data"]):
                raise ControlError("file_transfer_offset")
            try:
                data = base64.b64decode(request["data"], validate=True)
            except (KeyError, ValueError) as exc:
                raise ControlError("invalid_file_chunk") from exc
            if not data or len(transfer["data"]) + len(data) > transfer["size"]:
                raise ControlError("file_transfer_offset")
            transfer["data"].extend(data)
            return dict(status="ok", transfer_id=transfer["id"], next_offset=len(transfer["data"]))
        if op == "file_upload_finish":
            transfer = self.transfer
            if not transfer or not transfer["upload"]:
                raise ControlError("file_transfer_not_active")
            if request.get("transfer_id") != transfer["id"]:
                raise ControlError("invalid_file_transfer")
            if len(transfer["data"]) != transfer["size"]:
                raise ControlError("file_transfer_incomplete")
            digest = hashlib.sha256(transfer["data"]).hexdigest()
            if digest != transfer["digest"]:
                self.transfer = None
                raise ControlError("file_checksum_mismatch")
            transfer["path"].write_bytes(transfer["data"])
            result = dict(status="ok", size=transfer["size"], sha256=digest, path=str(transfer["path"]))
            self.transfer = None
            return result
        if op == "file_download_start":
            if self.transfer:
                raise ControlError("file_transfer_busy")
            path = self.file_path(request.get("path"))
            if not path.is_file():
                raise ControlError("file_not_found")
            data = path.read_bytes()
            transfer_id = secrets.token_hex(16)
            self.transfer = dict(
                id=transfer_id,
                upload=False,
                path=path,
                size=len(data),
                digest=hashlib.sha256(data).hexdigest(),
                data=data,
                offset=0,
            )
            return dict(status="ready", transfer_id=transfer_id, size=len(data), sha256=self.transfer["digest"])
        if op == "file_download_chunk":
            transfer = self.transfer
            if not transfer or transfer["upload"]:
                raise ControlError("file_transfer_not_active")
            if request.get("transfer_id") != transfer["id"]:
                raise ControlError("invalid_file_transfer")
            offset, length = request.get("offset"), request.get("length")
            if type(offset) is not int or type(length) is not int or offset != transfer["offset"] or not 0 < length <= 8192:
                raise ControlError("file_transfer_offset")
            chunk = transfer["data"][offset : offset + length]
            if not chunk:
                raise ControlError("file_transfer_offset")
            transfer["offset"] += len(chunk)
            return dict(
                status="ok",
                transfer_id=transfer["id"],
                offset=offset,
                next_offset=transfer["offset"],
                done=transfer["offset"] == transfer["size"],
                data=base64.b64encode(chunk).decode("ascii"),
            )
        if op == "file_download_finish":
            transfer = self.transfer
            if not transfer or transfer["upload"]:
                raise ControlError("file_transfer_not_active")
            if request.get("transfer_id") != transfer["id"] or transfer["offset"] != transfer["size"]:
                raise ControlError("file_transfer_incomplete")
            result = dict(status="ok", size=transfer["size"], sha256=transfer["digest"], path=str(transfer["path"]))
            self.transfer = None
            return result
        if op == "file_transfer_abort":
            if not self.transfer or request.get("transfer_id") != self.transfer["id"]:
                raise ControlError("file_transfer_not_active")
            self.transfer = None
            return dict(status="ok", aborted=True)
        raise ControlError("invalid_or_unauthorized_action")

    def command(self, op, req, view):
        base = {"op", "session", "frame_id"}
        args = set(req) - base

        def integer(value, end):
            if type(value) is not int or not 0 <= value < end:
                raise ControlError("invalid_point")
            return str(value)

        def ref():
            key = req.get("ref")
            if not isinstance(key, str) or key not in view["refs"]:
                raise ControlError("stale_observation")
            return view["refs"][key]

        if op == "home" and not args:
            return ["HOME"]
        if (
            op == "open_app"
            and args == {"app_id"}
            and isinstance(req["app_id"], str)
            and req["app_id"] in self.apps - {LAUNCHER}
        ):
            if view["state"]["app_id"] != LAUNCHER:
                raise ControlError("home_required")
            return ["OPEN", req["app_id"]]
        if op == "tap" and args == {"ref"}:
            native = ref()
            app = view["targets"].get(req["ref"])
            if app and app not in self.apps - {LAUNCHER}:
                raise ControlError("invalid_or_unauthorized_action")
            return ["OPEN", app] if app else ["TAP", native]
        if op == "tap" and args == {"x", "y"}:
            return ["TAP", integer(req["x"], view["width"]), integer(req["y"], view["height"])]
        if op == "swipe" and args == {"x", "y", "to_x", "to_y", "duration_ms"}:
            ms = req["duration_ms"]
            if type(ms) is not int or not 40 <= ms <= 1500:
                raise ControlError("invalid_duration")
            return [
                "SWIPE",
                integer(req["x"], view["width"]),
                integer(req["y"], view["height"]),
                integer(req["to_x"], view["width"]),
                integer(req["to_y"], view["height"]),
                str(ms),
            ]
        if op == "type_text" and args == {"ref", "backspace"} and req["backspace"] is True:
            return ["TEXT", ref(), "BACKSPACE"]
        if op == "type_text" and args == {"ref", "text"} and isinstance(req["text"], str):
            try:
                raw = req["text"].encode("utf-8")
            except UnicodeError as exc:
                raise ControlError("invalid_text") from exc
            if not 1 <= len(raw) <= 1024 or any(ord(c) < 32 or 127 <= ord(c) < 160 for c in req["text"]):
                raise ControlError("invalid_text")
            return ["TEXT", ref(), raw.hex()]
        raise ControlError("invalid_or_unauthorized_action")
