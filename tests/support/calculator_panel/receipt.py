"""Validate a completed operation against the caller's task and its original frames."""
import hashlib
import re

from lilygo_use_agent.support.ui_images import MAX_IMAGE, png
from .task import SCENARIO


def checked_png(directory, name, digest):
    path = directory / name
    if path.resolve() != path or not path.is_file() or not 24 < path.stat().st_size <= MAX_IMAGE:
        raise ValueError(f'missing or invalid screenshot: {name}')
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'screenshot checksum mismatch: {name}')
    _, w, h = png(data)
    return data, (w, h)


def check_run(report, directory, task, orientations, job_id, model, board_id):
    required = dict(job_id=job_id, board_id=board_id, model=model, scenario=SCENARIO,
                    request=task.description(), requested_orientations=orientations,
                    verification='PASS', source='DRM primary scanout')
    if any(report.get(k) != v for k, v in required.items()):
        raise ValueError('receipt belongs to a different request, device or calculation')
    primary = report['initial_orientation']
    modes = {'portrait', 'landscape'} if orientations == 'both' else {primary}
    if primary not in ('portrait', 'landscape') or set(report['orientations']) != modes:
        raise ValueError('orientation coverage differs from request')
    frames = {}
    for mode, group in report['orientations'].items():
        logs = [a for a in report['actions'] if a.get('mode') == mode]
        expected_events = ['open_calculator', 'display'] + ['tap', 'display'] * len(task.keys) + ['home', 'returned-home']
        if [a.get('action', a.get('verification')) for a in logs] != expected_events:
            raise ValueError(f'{mode}: incomplete sequence of taps, reads or Home gesture')
        reads = logs[1:-2:2]
        taps = logs[2:-2:2]
        if ([a.get('key') for a in taps] != list(task.keys) or
                [(a.get('formula'), a.get('result')) for a in reads] != task.states or
                [a.get('frame_id') for a in taps] != [a.get('frame_id') for a in reads[:-1]] or
                logs[-2]['frame_id'] != reads[-1]['frame_id'] or
                not all(re.fullmatch('[0-9a-f]{64}', str(a.get('frame_id'))) for a in logs)):
            raise ValueError(f'{mode}: observed calculation differs from {task.expression}')
        identity = report['foregrounds'][mode]
        if (identity.get('app_id') != 'cc.lilygo.ui.Calculator' or identity.get('orientation') != mode or
                identity.get('backend') != 'drm' or not identity.get('launcher_pid') or
                identity['launcher_pid'] != logs[-1].get('launcher_pid')):
            raise ValueError(f'{mode}: foreground or returned Launcher identity mismatch')
        rotation = group.get('rotation_ccw')
        if (rotation not in ((0,) if mode == 'portrait' else (90, 270)) or group.get('scanout_size') != '568x1232' or
                group.get('logical_size') != ('568x1232' if mode == 'portrait' else '1232x568')):
            raise ValueError(f'{mode}: scanout geometry mismatch')
        frames[mode] = {}
        for stage, event in [('launcher-entry', logs[0]), ('calculator-open', reads[0]), ('result', reads[-1]),
                             ('returned-home', logs[-1])]:
            name = f'{mode}-{stage}.png'
            if group['frames'].get(stage) != name or report['images'].get(name) != event['frame_id']:
                raise ValueError(f'{mode}: screenshot not bound to {stage}')
            _, size = checked_png(directory, name, event['frame_id'])
            if size != (568, 1232):
                raise ValueError('incorrect raw scanout size')
            frames[mode][stage] = str(directory / name)
    return frames
