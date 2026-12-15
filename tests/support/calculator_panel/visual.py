"""Check the rendered keypad and display in captured test images."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from statistics import median

from PIL import Image, ImageChops, ImageOps


class Unrecognized(ValueError):
    """No input should be sent against this frame."""


SYMBOLS = '0123456789×=+−÷'


def _runs(bits):
    start = None
    for index, bit in enumerate([*bits, 0]):
        if bit and start is None:
            start = index
        elif not bit and start is not None:
            yield start, index
            start = None


def _shape(mask):
    box = mask.getbbox()
    if box is None:
        raise Unrecognized('empty glyph')
    tight = mask.crop(box)
    return tight.width / tight.height, tight.resize((28, 32), Image.Resampling.BOX)


@lru_cache(maxsize=1)
def _alphabet():
    with Image.open(Path(__file__).with_name('glyphs.png')) as sheet:
        return {char: [_shape(sheet.crop((i * 64, row * 64, (i + 1) * 64, (row + 1) * 64)))
                       for row in range(sheet.height // 64)] for i, char in enumerate(SYMBOLS)}


def _read_glyph(mask):
    aspect, sample = _shape(mask)
    best = None
    for char, templates in _alphabet().items():
        for ratio, target in templates:
            if min(aspect, ratio) / max(aspect, ratio) < 0.68:
                continue
            union = sum(ImageChops.lighter(sample, target).tobytes())
            overlap = sum(ImageChops.darker(sample, target).tobytes())
            score = overlap / union
            if best is None or score > best[0]:
                best = score, char
    if best is None or best[0] < 0.68:
        raise Unrecognized('display contains an unknown glyph')
    return best[1]


def _bands(mask, axis, coverage):
    size = (1, mask.height) if axis == 'rows' else (mask.width, 1)
    density = mask.resize(size, Image.Resampling.BOX)
    return list(_runs(value >= coverage * 255 for value in density.tobytes()))


def _middle(span):
    return (span[0] + span[1]) // 2


@dataclass
class Keypad:
    keys: dict
    formula: str
    value: str


def inspect(view, *, check_keys=None):
    """Sample button fills for geometry. Read the labels and result independently from pixels."""
    rgb = view.convert('RGB')
    w, h = rgb.size
    r, g, b = rgb.split()
    # Handles both RGB565 and XR24 scanout; restrict the search to the operator column area.
    orange = ImageChops.darker(r.point(lambda v: 255 if v >= 230 else 0),
                               g.point(lambda v: 255 if 120 <= v <= 185 else 0))
    orange = ImageChops.darker(orange, b.point(lambda v: 255 if v <= 55 else 0))
    orange.paste(0, (0, 0, w * 2 // 3, h))
    orange.paste(0, (0, 0, w, h // 6))
    bounds = orange.getbbox()
    if not bounds:
        raise Unrecognized('calculator operator column is absent')
    left, top, right, _ = bounds
    rows = _bands(orange.crop((left, 0, right, h)), 'rows', 0.30)
    if len(rows) not in (4, 5) or not w * 0.045 < right - left < w * 0.30:
        raise Unrecognized('unexpected operator column geometry')
    first = _middle(rows[0])
    pitch_y = median(_middle(band2) - _middle(band1) for band1, band2 in zip(rows, rows[1:]))
    last = round(first + pitch_y * 4)
    if pitch_y < 30 or last >= h or any(abs((_middle(row) - first) / pitch_y - round((_middle(row) - first) / pitch_y)) > 0.12 for row in rows):
        raise Unrecognized('operator rows are not aligned')
    row_y = round(first + pitch_y)
    band = rgb.crop((0, row_y - round(pitch_y * 0.17), left, row_y + round(pitch_y * 0.17)))
    channels = [ch.point(lambda v: 255 if 44 <= v <= 61 else 0) for ch in band.split()]
    numbers = ImageChops.darker(channels[0], ImageChops.darker(channels[1], channels[2]))
    # White strokes in 8 and 9 can cut the grey fill into two or three spans.
    spans = []
    for start, end in _bands(numbers, 'cols', 0.34):
        if spans and start - spans[-1][1] <= 3:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    columns = [run for run in spans if run[1] - run[0] >= (right - left) * 0.65]
    if len(columns) != 3:
        raise Unrecognized('expected the three numeric keys beside multiply')
    centers = [*map(_middle, columns), (left + right) // 2]
    pitch_x = (centers[-1] - centers[0]) / 3
    if any(abs(x - centers[0] - i * pitch_x) > pitch_x * 0.11 for i, x in enumerate(centers)):
        raise Unrecognized('numeric columns are not aligned')
    numeric_keys = {
        '7': (centers[0], row_y), '8': (centers[1], row_y), '9': (centers[2], row_y),
        '4': (centers[0], round(row_y + pitch_y)), '5': (centers[1], round(row_y + pitch_y)),
        '6': (centers[2], round(row_y + pitch_y)),
        '1': (centers[0], round(row_y + pitch_y * 2)), '2': (centers[1], round(row_y + pitch_y * 2)),
        '3': (centers[2], round(row_y + pitch_y * 2)),
        '0': (round((centers[0] + centers[1]) / 2), round(row_y + pitch_y * 3)),
    }
    keys = {**numeric_keys, '×': (centers[3], row_y), '=': (centers[3], last)}
    for char in (keys if check_keys is None else check_keys):
        x, y = keys[char]
        dx, dy = round((right - left) * 0.28), round(pitch_y * 0.24)
        badge = rgb.crop((x - dx, y - dy, x + dx + 1, y + dy + 1))
        bg = badge.getpixel((0, 0))
        delta = ImageChops.difference(badge, Image.new('RGB', badge.size, bg))
        red, green, blue = delta.split()
        ink = ImageChops.lighter(red, ImageChops.lighter(green, blue)).point(lambda v: 255 if v > 65 else 0)
        if _read_glyph(ink) != char:
            raise Unrecognized(f'key at the expected {char} position has a different label')

    formula, value = _read_display(rgb, top)
    return Keypad(keys, formula, value)


def _read_display(rgb, keypad_top):
    # Find the black app surface in the gap above the keypad. A fixed right-hand
    # crop truncates long results and scanning upward through a digit truncates lines.
    w = rgb.width
    grey = ImageOps.grayscale(rgb)
    gap_y = keypad_top - 2
    row = grey.crop((0, gap_y, w, gap_y + 1))
    spans = [(left, right) for left, right in _runs(v < 30 for v in row.tobytes()) if right - left > w // 2]
    if len(spans) != 1:
        raise Unrecognized('calculator display bounds are not visible')
    left, right = spans[0]
    top = gap_y
    # The app padding at the left edge stays black even when the result spans the display.
    while top and grey.getpixel((left + 2, top - 1)) < 30:
        top -= 1
    display = grey.crop((left + 3, top, right - 3, keypad_top))
    lines = []
    # Formula text is grey, results are white. Binarise each line relative to
    # its own peak so small anti-aliased digits retain their thin strokes.
    for y1, y2 in _runs(display.point(lambda v: 255 if v > 40 else 0).getprojection()[1]):
        line = display.crop((0, y1, display.width, y2))
        peak = line.getextrema()[1]
        mask = line.point(lambda v: 255 if v >= peak * 0.40 else 0)
        lines.append(''.join(_read_glyph(mask.crop((x1, 0, x2, mask.height)))
                             for x1, x2 in _runs(mask.getprojection()[0])))
    if len(lines) not in (1, 2):
        raise Unrecognized('calculator result pane is not readable')
    return (lines[0] if len(lines) == 2 else ''), lines[-1]


def verify_state(keypad, expected):
    if (keypad.formula, keypad.value) != expected:
        raise Unrecognized(f'expected display {expected!r}, saw {(keypad.formula, keypad.value)!r}')


def to_scanout(point, size, rotation):
    """Map a pixel in the exact rotated image returned by the observer back to raw scanout."""
    x, y = point
    w, h = size
    if rotation == 90:
        x, y = w - 1 - y, x
    elif rotation == 270:
        x, y = y, h - 1 - x
    elif rotation != 0:
        raise ValueError('unsupported panel rotation')
    if not (0 <= x < w and 0 <= y < h):
        raise ValueError('target lies outside the panel')
    return x, y
