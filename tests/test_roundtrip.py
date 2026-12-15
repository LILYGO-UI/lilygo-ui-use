"""Offline calculator pixel and rotation regressions."""
import sys
import hashlib
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'agent/python'), str(ROOT / 'tests/support')]
from calculator_panel import deliver, visual
from calculator_panel.task import Multiplication
from host_panel import exercise

RENDERER = ROOT.parent / 'calculator/build/host-simulator/calculator-render-ui'


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.preview = Image.open(ROOT.parent / 'calculator/assets/previews/preview1.png').convert('RGB')

    def test_real_result_in_rgb565(self):
        r, g, b = self.preview.split()
        quantized = Image.merge('RGB', (r.point(lambda n: 255 * (n >> 3) // 31),
                                        g.point(lambda n: 255 * (n >> 2) // 63),
                                        b.point(lambda n: 255 * (n >> 3) // 31)))
        observed = visual.inspect(quantized)
        visual.verify_state(observed, ('8×9=', '72'))
        with self.assertRaises(visual.Unrecognized):
            visual.verify_state(observed, ('8×9=', '80'))

    def test_dynamic_sequence_and_states_cover_multi_digit_operands(self):
        for text, result in [('8 x 10', '80'), ('7*2', '14'), ('5 × 29 =', '145'), ('0X150', '0')]:
            task = Multiplication.parse(text)
            self.assertEqual(task.states[-1], (task.keys, result))
        self.assertEqual(Multiplication('5', '29').states, [('', '0'), ('5', '5'), ('5×', '5'),
                         ('5×2', '10'), ('5×29', '145'), ('5×29=', '145')])

    @unittest.skipUnless(RENDERER.is_file(), 'build calculator-render-ui for the LVGL render regression')
    def test_reported_calculations_from_real_rendered_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            for first, second, result in [('5', '29', '145'), ('7', '2', '14'), ('8', '10', '80')]:
                for width, height in [(1232, 568), (568, 1232)]:
                    with self.subTest(first=first, second=second, width=width):
                        steps = exercise(RENDERER, Path(tmp), width, height, first, second)
                        self.assertEqual(steps[-1], {'formula': f'{first}×{second}=', 'result': result})

    def test_operands_reject_ambiguous_input(self):
        for value in ('', '01', '123456789', '1.0', '-1', '４', None, True):
            with self.assertRaises(ValueError):
                Multiplication(value, '2')
        with self.assertRaises(ValueError):
            Multiplication('99999999', '99999999')

    def test_missing_equals_or_result_must_not_verify(self):
        for rect in ((505, 431, 525, 451), (432, 470, 525, 545)):
            with self.subTest(rect=rect), self.assertRaises(visual.Unrecognized):
                view = self.preview.copy()
                view.paste((0, 0, 0), rect)
                visual.verify_state(visual.inspect(view), ('8×9=', '72'))

    def test_delivery_rereads_the_image_even_when_another_formula_has_the_same_product(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            result = folder / 'portrait-result.png'
            self.preview.save(result)
            report = {'initial_orientation': 'portrait', 'orientations': {'portrait': {
                      'frames': {'result': result.name}, 'rotation_ccw': 0}},
                      'images': {result.name: hashlib.sha256(result.read_bytes()).hexdigest()}}
            with self.assertRaisesRegex(visual.Unrecognized, 'expected display'):
                deliver(report, folder, Multiplication('9', '8'))
            self.assertNotIn('returned_home', report)
            self.assertFalse((folder / 'answer.png').exists())

    def test_wrong_key_aborts_before_input(self):
        no_eight = self.preview.copy()
        no_eight.paste((51, 51, 51), (201, 711, 245, 768))
        with self.assertRaises(visual.Unrecognized):
            visual.inspect(no_eight)

    def test_scanout_coordinates_match_actual_image_rotation(self):
        frame = Image.new('L', (7, 11))
        frame.putpixel((2, 7), 255)
        for degrees in (0, 90, 270):
            view = frame.rotate(degrees, expand=True)
            self.assertEqual(visual.to_scanout(view.getbbox()[:2], frame.size, degrees), (2, 7))
            with self.assertRaises(ValueError):
                visual.to_scanout((view.width, view.height), frame.size, degrees)


if __name__ == '__main__':
    unittest.main()
