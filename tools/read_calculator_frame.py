#!/usr/bin/env python3
"""Read both Calculator display lines from the user-facing, oriented PNG."""

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests/support"))
from calculator_panel.task import Multiplication
from calculator_panel.visual import inspect, verify_state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expression")
    parser.add_argument("frame", type=Path)
    args = parser.parse_args()
    task = Multiplication.parse(args.expression)
    with Image.open(args.frame) as image:
        if image.format != "PNG" or image.width * image.height > 2_000_000:
            raise ValueError("unsupported capture")
        measured = inspect(image, check_keys=())
    verify_state(measured, task.states[-1])
    print(json.dumps({"formula": measured.formula, "result": measured.value}, ensure_ascii=False))


if __name__ == "__main__":
    main()
