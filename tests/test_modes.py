"""No application ID gets an alternative control or capture channel."""

import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent / 'support'))
from lilygo_use_test_device import endpoint
from lilygo_use_test_device.session import Sessions


class ControlModes(unittest.TestCase):
    def test_rgb_transform_keeps_logical_hit_coordinates_in_all_rotations(self):
        image = Image.frombytes('RGB', (4, 7), bytes(range(84)))
        for degrees in (0, 90, 180, 270):
            png = endpoint.png_rgb(image.tobytes(), 4, 7, degrees)
            with Image.open(io.BytesIO(png)) as actual:
                expected = image.rotate(degrees, expand=True)
                self.assertEqual((actual.size, actual.tobytes()), (expected.size, expected.tobytes()))

    def test_unavailable_or_sensitive_endpoint_never_falls_back_to_screen_capture(self):
        for app in ('cc.lilygo.ui.Calculator', 'cc.lilygo.ui.UnknownDemo'):
            state = dict(app_id=app, pid=55, generation='verified', orientation='portrait')
            for status in ('endpoint_not_installed', 'sensitive_screen'):
                with (self.subTest(app=app, status=status), patch.object(endpoint, 'read_state', return_value=state),
                      patch.object(endpoint, 'call', side_effect=endpoint.ControlError(status)) as call):
                    ctl = Sessions([app])
                    sid = ctl.connect('paired')['session']
                    with self.assertRaisesRegex(endpoint.ControlError, status):
                        ctl.execute('paired', dict(op='observe', session=sid))
                    call.assert_called_once_with(state, 'OBS')
