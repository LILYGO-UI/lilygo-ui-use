"""Locate the page marker in archived Launcher images."""
import io

from PIL import Image


def page_centers(raw, panel):
    """Find the Launcher's observed page indicator, including which entry is active."""
    with Image.open(io.BytesIO(raw)) as source:
        view = source.rotate(panel.rotation, expand=True).convert('RGB')
    w, h = view.size
    for y in range(h - 20, h - 160, -1):
        spans = []
        start = None
        for x in range(w):
            pixel = view.getpixel((x, y))
            mark = any(max(abs(a - b) for a, b in zip(pixel, color)) <= 8
                       for color in ((24, 24, 26), (142, 142, 147)))
            if mark and start is None:
                start = x
            elif not mark and start is not None:
                spans.append((start, x)); start = None
        if not 2 <= len(spans) <= 16:
            continue
        widths = [b - a for a, b in spans]
        centers = [(a + b) // 2 for a, b in spans]
        if (sum(20 <= n <= 25 for n in widths) == 1 and all(4 <= n <= 9 or 20 <= n <= 25 for n in widths)
                and abs(centers[0] + centers[-1] - w) <= 5
                and all(abs(b - a - 40) <= 2 for a, b in zip(centers, centers[1:]))):
            return [(x, y) for x in centers], widths.index(max(widths))
    return [], None
