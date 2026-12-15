"""Offline pixel and archived-receipt checks. No device transport."""
import hashlib
import io


def deliver(report, directory, task):
    from PIL import Image
    from .receipt import checked_png
    from .visual import inspect, verify_state

    mode = report['initial_orientation']
    group = report['orientations'][mode]
    delivery = {}
    for stage, name in [('result', 'answer.png'), ('returned-home', 'home.png')]:
        original = group['frames'][stage]
        raw, _ = checked_png(directory, original, report['images'][original])
        with Image.open(io.BytesIO(raw)) as frame:
            view = frame.rotate(group['rotation_ccw'], expand=True)
        if stage == 'result':
            measured = inspect(view, check_keys=())
            verify_state(measured, task.states[-1])
            report['observed'] = {'formula': measured.formula, 'result': measured.value}
        if group['rotation_ccw']:
            stream = io.BytesIO()
            view.save(stream, format='PNG')
            raw = stream.getvalue()
        (directory / name).write_bytes(raw)
        delivery[name] = hashlib.sha256(raw).hexdigest()
    report['delivery'] = delivery
    report['returned_home'] = True
