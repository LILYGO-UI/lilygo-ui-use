"""Rebuild the small numeric glyph reference from the same public font as Calculator."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

root = Path(__file__).resolve().parents[1]
font_path = root.parent / 'calculator/third_party/cm0-appkit/assets/fonts/Inter[opsz,wght].ttf'
symbols = '0123456789×=+−÷'
sizes = (18, 22, 28, 40, 56, 72)
sheet = Image.new('L', (64 * len(symbols), 64 * len(sizes)))
for row, size in enumerate(sizes):
    font = ImageFont.truetype(str(font_path), size)
    for column, symbol in enumerate(symbols):
        glyph = Image.new('L', (100, 100))
        ImageDraw.Draw(glyph).text((4, 0), symbol, font=font, fill=255)
        glyph = glyph.point(lambda v: 255 if v >= 108 else 0)
        glyph = glyph.crop(glyph.getbbox())
        assert max(glyph.size) <= 64
        sheet.paste(glyph, (column * 64, row * 64))
sheet.save(root / 'tests/support/calculator_panel/glyphs.png', optimize=True)
