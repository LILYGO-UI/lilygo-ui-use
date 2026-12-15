"""Observe and operate native application renderers through the AppKit control protocol."""

import base64
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from PIL import Image

# ruff: noqa: E402 -- run the current workspace client against the corresponding source SDK
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent/python"), str(ROOT / "tests/support")]
from calculator_panel.task import Multiplication
from calculator_panel.visual import inspect, verify_state
from lilygo_use_test_device import endpoint
from lilygo_use_test_device.session import Sessions

CALC = ROOT.parent / "calculator/build/host-simulator/calculator-render-ui"
MAPS = ROOT.parent / "maps/build/host-simulator/maps-render-ui"
GALLERY = ROOT.parent / "gallery/build/host-simulator/gallery-render-ui"
SIZES = [(568, 1232), (1232, 568)]


@contextmanager
def renderer(binary, app, size, *args):
    with subprocess.Popen(
        [str(binary), *map(str, size), "--control-stdio", *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        state = dict(
            app_id=app,
            pid=proc.pid,
            generation="host-test",
            orientation="landscape" if size[0] > size[1] else "portrait",
        )

        def native(view, command, action=False):
            proc.stdin.write(command.encode() + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline(40)
            if not header and proc.wait(timeout=5) == 77:
                raise unittest.SkipTest("rebuild with a control-capable AppKit")
            meta_len, pixel_len = map(int, header.split())
            if not 0 < meta_len <= 512 * 1024 or not 0 <= pixel_len <= 6 * 1024 * 1024:
                raise ValueError("invalid native reply")
            meta = json.loads(proc.stdout.read(meta_len))
            pixels = proc.stdout.read(pixel_len)
            if meta["status"] not in ("ok", "dispatched"):
                raise endpoint.ControlError(meta["status"])
            return meta, pixels

        try:
            ctl = Sessions([app])
            sid = ctl.connect("test")["session"]

            def call(op, **fields):
                return ctl.execute("test", dict(op=op, session=sid, **fields))

            with (
                patch.object(endpoint, "read_state", return_value=state),
                patch.object(endpoint, "call", native),
            ):
                yield call
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)


def nodes(view):
    return {n["name"]: n for n in view["nodes"] if n["name"]}


class NativeApps(unittest.TestCase):
    @unittest.skipUnless(GALLERY.is_file(), "build the Gallery host renderer")
    def test_gallery_opens_imported_picture(self):
        picture = Path(os.environ.get('LILYGO_TEST_PICTURE', ROOT.parent / 'gallery/assets/gallery/sunrise.png'))
        for size in SIZES:
            with self.subTest(size=size), renderer(GALLERY, 'cc.lilygo.ui.Gallery', size, picture) as call:
                library = call('observe')
                tile = nodes(library)['gallery_tile_0']
                self.assertEqual(call('tap', frame_id=library['frame_id'], ref=tile['ref'])['action'], 'dispatched')
                view = call('observe')
                self.assertEqual(view['source'], 'LVGL foreground layers')
                self.assertEqual(nodes(view)['gallery_viewer_filename']['text'], picture.name)
                self.assertNotIn('gallery_viewer_status', nodes(view))
                self.assertIn('gallery_viewer_image', nodes(view))
                if output := os.environ.get('LILYGO_TEST_GALLERY_OUTPUT'):
                    path = Path(output) / f'gallery-host-{size[0]}x{size[1]}.png'
                    path.write_bytes(base64.b64decode(view['png'], validate=True))

    @unittest.skipUnless(CALC.is_file(), "build the Calculator host renderer")
    def test_observe_tap_observe_renders_8_times_10_in_both_orientations(self):
        task = Multiplication("8", "10")
        for size in SIZES:
            with self.subTest(size=size), renderer(CALC, "cc.lilygo.ui.Calculator", size) as call:
                for index, (formula, value) in enumerate(task.states):
                    view = call("observe")
                    targets = nodes(view)
                    self.assertEqual(view["source"], "LVGL foreground layers")
                    self.assertEqual(targets["calculator_formula"].get("text", "").replace(" ", ""), formula)
                    self.assertEqual(targets["calculator_display"]["text"], value)
                    if index < len(task.keys):
                        key = task.keys[index]
                        target = targets["calculator_" + {"×": "multiply", "=": "equals"}.get(key, key)]
                        self.assertTrue(target["tappable"])
                        self.assertEqual(
                            call("tap", frame_id=view["frame_id"], ref=target["ref"])["action"], "dispatched"
                        )
                with Image.open(io.BytesIO(base64.b64decode(view["png"], validate=True))) as image:
                    self.assertEqual(image.size, size)
                    verify_state(inspect(image, check_keys=()), task.states[-1])

    @unittest.skipUnless(MAPS.is_file(), "build the Maps host renderer")
    def test_maps_english_chinese_backspace_and_focus_change(self):
        for size in SIZES:
            with self.subTest(size=size), renderer(MAPS, "cc.lilygo.ui.Maps", size) as call:
                view = call("observe")
                target = nodes(view)["map_search_input"]
                self.assertEqual(
                    call("tap", frame_id=view["frame_id"], ref=target["ref"])["action"], "dispatched"
                )
                for payload, expected in [
                    ({"text": "Map"}, "Map"),
                    ({"text": "北京"}, "Map北京"),
                    ({"backspace": True}, "Map北"),
                ]:
                    view = call("observe")
                    target = nodes(view)["map_search_input"]
                    self.assertTrue(target["focused"])
                    self.assertEqual(
                        call("type_text", frame_id=view["frame_id"], ref=target["ref"], **payload)["action"],
                        "dispatched",
                    )
                    self.assertEqual(nodes(call("observe"))["map_search_input"]["text"], expected)
                view = call("observe")
                target = nodes(view)["map_zoom_in"]
                self.assertEqual(
                    call("tap", frame_id=view["frame_id"], ref=target["ref"])["action"], "dispatched"
                )
                view = call("observe")
                target = nodes(view)["map_search_input"]
                self.assertFalse(target["focused"])
                with self.assertRaisesRegex(endpoint.ControlError, "not_focused"):
                    call("type_text", frame_id=view["frame_id"], ref=target["ref"], text="x")
