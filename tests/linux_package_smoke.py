"""Run inside the disposable image. Exercise the installed programs as their configured users."""

import argparse
import base64
import fcntl
import hashlib
import json
import os
import pwd
import signal
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path


def cli_status(*args):
    raw = subprocess.check_output(["/usr/bin/lilygo-use-service", *(args or ['status'])], timeout=8)
    status = json.loads(raw)
    assert status["status"] == "ok"
    return status


def check_foreground(stream, call, state, entry, fixture):
    # The temporary launcher publishes the same root-owned process records as
    # the system launcher. The test client and UI service never write them.
    launcher = '''
import os, subprocess, sys
from pathlib import Path
app, name = sys.argv[1:]
with subprocess.Popen([app, '--app-id', name], user='nobody', group='nogroup', extra_groups=[], stdout=subprocess.PIPE) as child:
    assert child.stdout.readline() == b'ready\\n'
    pid = child.pid
    start = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
    image = Path(app).stat()
    print(os.getpid(), pid, start, image.st_dev, image.st_ino, flush=True)
    assert child.wait(timeout=12) == 0
'''
    entry.write_text(json.dumps(dict(schema_version=2, id=entry.stem, name='Demo', executable=str(fixture))))
    with subprocess.Popen(['/usr/bin/lilygo-ui-launcher', '-c', launcher, str(fixture), entry.stem],
                          executable=sys.executable, stdout=subprocess.PIPE, text=True) as parent:
        launcher_pid, pid, start, dev, ino = parent.stdout.readline().split()
        record = f'2 {launcher_pid} {pid} {entry.stem} portrait'
        state.write_text(record + '\n')
        image = state.with_name('control-image')
        assert call(stream, 'observe')['status'] == 'foreground_attestation_unavailable'
        image.write_text(f'{record} 0 {dev} {ino}\n')
        assert call(stream, 'observe')['status'] == 'unverified_foreground'
        image.write_text(f'{record} {start} {dev} {ino}\n')
        view = call(stream, 'observe')
        assert view['status'] == 'ok' and view['foreground'] == entry.stem and view['control_mode'] == 'native'
        assert hashlib.sha256(base64.b64decode(view['png'])).hexdigest() == view['sha256']
        reply = call(stream, 'type_text', frame_id=view['frame_id'], ref=view['nodes'][0]['ref'], text='北京')
        assert reply['action'] == 'dispatched'
        assert parent.wait(timeout=5) == 0
        state.write_text('3 42 42 private portrait\n')
        assert call(stream, 'tap', frame_id=view['frame_id'], x=0, y=1)['status'] == 'sensitive_screen'


def check_import(stream, call, launcher, fixture, sample):
    def command(c, expected=b'desktop\n'):
        launcher.stdin.write(c)
        launcher.stdin.flush()
        assert launcher.stdout.readline() == expected

    def start(path, data, overwrite=False, digest=None):
        return call(stream, 'file_upload_start', path=path, size=len(data), overwrite=overwrite,
                    sha256=digest or hashlib.sha256(data).hexdigest())

    def upload(path, data, overwrite=False, digest=None, switch=False):
        transfer = start(path, data, overwrite, digest)
        assert transfer['status'] == 'ready', transfer
        token = transfer['transfer_id']
        for offset in range(0, len(data), 8192):
            chunk = data[offset:offset + 8192]
            ack = call(stream, 'file_upload_chunk', transfer_id=token, offset=offset,
                       data=base64.b64encode(chunk).decode('ascii'))
            assert ack['next_offset'] == offset + len(chunk)
        if switch:
            command(b's')
        result = call(stream, 'file_upload_finish', transfer_id=token)
        if result['status'] == 'ok':
            assert result['size'] == len(data) and result['sha256'] == hashlib.sha256(data).hexdigest()
            assert result['path'] == path
        else:
            assert call(stream, 'file_transfer_abort', transfer_id=token)['status'] == 'ok'
        return result['status']

    path = '/Pictures/LilyGo_logo.png'
    data = sample.read_bytes()
    target = Path('/tmp/picture-test-home/Pictures/LilyGo_logo.png')
    assert start('/Pictures/../logo.png', data)['status'] == 'invalid_file_path'
    assert start('/Pictures/foo.sh', data)['status'] == 'invalid_picture'
    assert call(stream, 'file_upload_start', path=path, size=64 * 1024 * 1024 + 1,
                sha256='0' * 64)['status'] == 'invalid_file_size'
    assert upload(path, data, switch=True) == 'stale_observation'
    assert upload(path, data, digest='0' * 64) == 'file_checksum_mismatch'
    assert upload(path, b'not an image') == 'invalid_picture'
    assert not target.exists()
    assert upload(path, data) == 'ok'
    account = pwd.getpwnam('nobody')
    assert target.read_bytes() == data and target.stat().st_uid == account.pw_uid
    assert target.stat().st_gid == account.pw_gid and target.stat().st_mode & 0o777 == 0o600
    assert upload(path, data) == 'file_exists'
    assert upload(path, data, overwrite=True) == 'ok'
    assert call(stream, 'file_download_start', path=path)['status'] == 'file_path_not_allowed'
    assert list(target.parent.iterdir()) == [target]
    assert not list(Path('/var/lib/lilygo-use/files').iterdir())
    for letter, app in [(b'f', 'Files'), (b'g', 'Gallery')]:
        app_id = 'cc.lilygo.ui.' + app
        entry = Path('/usr/share/launcher/apps') / (app_id + '.json')
        entry.write_text(json.dumps(dict(schema_version=2, id=app_id, name=app,
                                         executable='../../../bin/' + fixture.name)))
        command(letter, b'ready\n')
        for _ in range(100):
            view = call(stream, 'observe')
            if view['status'] not in ('foreground_transition', 'foreground_attestation_unavailable'):
                break
            time.sleep(0.02)
        assert view['status'] == 'ok' and view['foreground'] == app_id, view.get('status')
        assert 'pictures_upload' not in call(stream, 'list_apps')['capabilities']
        assert start(path, data)['status'] == 'home_required'
        assert call(stream, 'type_text', frame_id=view['frame_id'], ref=view['nodes'][0]['ref'],
                    text='北京')['status'] == 'dispatched'
        assert launcher.stdout.readline() == b'desktop\n'
        assert 'pictures_upload' in call(stream, 'list_apps')['capabilities']
    launcher.stdin.write(b'q')
    launcher.stdin.flush()
    assert launcher.wait(timeout=3) == 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--extracted', type=Path, help='Test an unpacked .deb without claiming a dpkg installation')
    parser.add_argument('--foreground-fixture', type=Path, help='Optional compiled linux_foreground.cpp under /usr/bin')
    parser.add_argument('--launcher-fixture', type=Path, help='Optional compiled Launcher control_session_fixture.cpp')
    parser.add_argument('--picture', type=Path, help='PNG for the Launcher integration check')
    args = parser.parse_args()
    archive = args.extracted
    broker = pwd.getpwnam("lilygo-use")
    assert not Path('/usr/bin/lilygo-use-bridge').exists()
    assert json.loads(Path('/etc/lilygo-use/control.json').read_text()) == {'blocked_apps': []}
    directory = Path("/var/lib/lilygo-use")
    directory.mkdir(exist_ok=True, mode=0o700)
    os.chown(directory, broker.pw_uid, broker.pw_gid)
    path = '/run/lilygo-use-management.sock'
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(path)
    os.chmod(path, 0o600)
    sock.listen(4)
    pid = os.fork()
    if pid == 0:
        os.dup2(fcntl.fcntl(sock.fileno(), fcntl.F_DUPFD_CLOEXEC, 10), 3, inheritable=True)
        os.setgroups([])
        os.setgid(broker.pw_gid)
        os.setuid(broker.pw_uid)
        env = {
            **os.environ,
            "LISTEN_FDS": "1",
            "LISTEN_FDNAMES": "management",
            "LISTEN_PID": str(os.getpid()),
        }
        os.execve("/usr/bin/lilygo-use-service", ["lilygo-use-service", "serve"], env)
    launcher = None
    try:
        sock.close()
        assert cli_status()["active"] is False
        assert (directory / "device.key").stat().st_mode & 0o077 == 0
        state = Path("/run/lilygo-ui-launcher/control-state")
        state.parent.mkdir(mode=0o755, exist_ok=True)
        state.write_text("1 42 42 private portrait\n")
        state.chmod(0o644)
        # This is a disposable container. Approve only our own TLS challenge locally.
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        def connect():
            return ctx.wrap_socket(socket.create_connection(('127.0.0.1', 41784), timeout=8))
        def call(stream, op, **fields):
            stream.write(json.dumps(dict(op=op, **fields)).encode() + b'\n')
            stream.flush()
            return json.loads(stream.readline())
        cli_status('enable')
        with connect() as tls, tls.makefile('rwb') as stream:
            fingerprint = hashlib.sha256(tls.getpeercert(True)).digest()
            nonce = os.urandom(32)
            challenge = call(stream, 'pair', name='Smoke', nonce=nonce.hex())
            ask = cli_status()['pending']
            digest = hashlib.sha256(b'lilygo-use-pair-v1\0' + fingerprint + nonce + bytes.fromhex(challenge['nonce'])).digest()
            assert ask['code'] == f'{int.from_bytes(digest[:8], "big") % 100000000:08d}'
            cli_status('approve', ask['id'])
            peer = json.loads(stream.readline())
            assert peer['status'] == 'paired'
        if args.launcher_fixture:
            assert args.picture and args.foreground_fixture
            launcher = subprocess.Popen(['/usr/bin/lilygo-ui-launcher', str(args.foreground_fixture)],
                                        executable=args.launcher_fixture, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            assert launcher.stdout.readline() == b'desktop\n'
        with connect() as tls, tls.makefile('rwb') as stream:
            assert hashlib.sha256(tls.getpeercert(True)).digest() == fingerprint
            assert call(stream, 'auth', computer_id=peer['computer_id'], credential=peer['credential'])['status'] == 'authenticated'
            connected = call(stream, 'connect')
            assert connected['app_policy'] == 'denylist' and cli_status()['active']
            entry = Path('/usr/share/launcher/apps/cc.lilygo.ui.Demo.json')
            entry.parent.mkdir(exist_ok=True, parents=True)
            entry.write_text(json.dumps(dict(schema_version=2, id=entry.stem, name='Demo', executable='/usr/bin/true')))
            assert entry.stem in call(stream, 'list_apps')['apps']
            if launcher:
                assert 'pictures_upload' in connected['capabilities']
                check_import(stream, call, launcher, args.foreground_fixture, args.picture)
            if args.foreground_fixture:
                check_foreground(stream, call, state, entry, args.foreground_fixture)
            else:
                assert call(stream, 'observe') == {'status':'sensitive_screen', 'action':'not_dispatched'}
        assert cli_status()["active"] is False
        if archive:
            package = subprocess.check_output(['dpkg-deb', '-f', archive, 'Package', 'Architecture', 'Version'], text=True)
            assert 'Package: lilygo-ui-use\n' in package
        else:
            package = subprocess.check_output(
                ["dpkg-query", "-W", "-f=${Status} ${Architecture} ${Version}", "lilygo-ui-use"], text=True
            )
            assert package.startswith('install ok installed ')
        print(
            json.dumps(
                {
                    "status": "PASS",
                    "environment": "isolated Debian container",
                    "package": package,
                    "checks": [
                        "extracted package" if archive else "installed package",
                        "unprivileged startup",
                        "management socket",
                        "TLS pairing and live catalog",
                        *(['Pictures import and launcher-published child identities'] if launcher else []),
                        *(['cross-user foreground and text'] if args.foreground_fixture else []),
                        "sensitive screen",
                        "lease release",
                    ],
                }
            )
        )
    finally:
        if launcher and launcher.poll() is None:
            launcher.terminate()
            launcher.wait(timeout=5)
        os.kill(pid, signal.SIGTERM)
        os.waitpid(pid, 0)


if __name__ == "__main__":
    main()
