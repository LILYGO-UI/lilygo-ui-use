"""Drive the calculator's real headless LVGL pointer from the pixels it presents."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'agent/python'), str(ROOT / 'tests/support')]
from calculator_panel.task import Multiplication
from calculator_panel.visual import inspect, verify_state


def read_p6(pipe, width, height):
    if (pipe.readline(8), pipe.readline(32), pipe.readline(8)) != (b'P6\n', f'{width} {height}\n'.encode(), b'255\n'):
        raise ValueError('host panel did not emit the expected P6 header')
    return Image.frombytes('RGB', (width, height), pipe.read(width * height * 3))


def exercise(binary, output, width, height, first, second):
    steps = []
    task = Multiplication(first, second)
    sequence, states = task.keys, task.states
    with subprocess.Popen([str(binary), str(width), str(height), '--panel-stdio'],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as panel:
        try:
            for index in range(len(sequence) + 1):
                image = read_p6(panel.stdout, width, height)
                try:
                    measured = inspect(image)
                    verify_state(measured, states[index])
                except ValueError:
                    image.save(output / f'failed-{width}x{height}-{index}.png')
                    raise
                steps.append({'formula': measured.formula, 'result': measured.value})
                if index == len(sequence):
                    image.save(output / f'result-{width}x{height}.png')
                    break
                key = sequence[index]
                x, y = measured.keys[key]
                steps[-1]['tap'] = {'key': key, 'point': [x, y]}
                panel.stdin.write(f'{x} {y}\n'.encode())
                panel.stdin.flush()
        finally:
            panel.stdin.close()
        if panel.wait(timeout=10):
            raise RuntimeError('host panel exited unsuccessfully')
    return steps


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--renderer', type=Path, default=ROOT.parent / 'calculator/build/host-simulator/calculator-render-ui')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--first', default='8')
    parser.add_argument('--second', default='9')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {'source': 'host LVGL draw buffer', 'modes': {}}
    for mode, w, h in [('portrait', 568, 1232), ('landscape', 1232, 568)]:
        report['modes'][mode] = exercise(args.renderer.resolve(), args.output, w, h, args.first, args.second)
    report['outcome'] = 'PASS'
    (args.output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
