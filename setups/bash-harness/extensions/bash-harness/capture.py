"""Capture command output before it reaches Pi; acknowledge each Bash boundary."""
import json
import os
import selectors
import signal
import subprocess
import sys
import time
import tempfile
from pathlib import Path

script, seconds = sys.argv[1:3]
# Sessions started before reload pass no output IDs.
ids = [arg for arg in sys.argv[3:] if arg != '--progress']
progress = open(script + ".progress", "w", buffering=1) if "--progress" in sys.argv else None
cap = 1024 * 1024
control, notify = os.pipe()
wait, ack = os.pipe()
shell = subprocess.Popen(
    ['bash', '--noprofile', '--norc', script], pass_fds=(notify, wait),
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
    env={**os.environ, '_BH_CONTROL': str(notify), '_BH_ACK': str(wait)})
os.close(notify)
os.close(wait)
out = shell.stdout.fileno()
os.set_blocking(out, False)
records = []
log = None
deadline = time.monotonic() + int(seconds)

def kill_group(*_):
    try:
        os.killpg(shell.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

def begin(cwd, previous_status=0):
    global log, deadline
    if log:
        log.close()
    if ids:
        path = Path(os.environ['OUTPUT']) / ids[len(records)]
        log = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb', buffering=0)
    else:
        log = tempfile.NamedTemporaryFile(prefix='h_', suffix='.log', delete=False, buffering=0)
        path = log.name
    records.append(dict(previousStatus=previous_status, cwd=cwd, start=time.time(), log=str(path), size=0, lines=0, pid=shell.pid))
    if progress:
        prev = records[-2] if len(records) > 1 else None
        stats = (prev and [prev['size'], prev['lines']]) if ids else (prev['size'] if prev else 0)
        print(json.dumps([records[-1], stats]), file=progress)
    deadline = time.monotonic() + int(seconds)

class OutputLimit(Exception):
    pass

def drain():
    while True:
        try:
            data = os.read(out, 65536)
        except BlockingIOError:
            return
        if not data:
            return
        if not log:  # Bash diagnostic before its first boundary
            begin(os.getcwd())
        rec = records[-1]
        take = min(len(data), cap - rec['size'])
        chunk = data[:take]
        if chunk:
            log.write(chunk)
            # Count line starts, including a final line without a newline.
            rec['lines'] += chunk.count(b'\n', 0, -1) + (not rec['size'] or rec['endsNL'])
            rec['endsNL'] = chunk.endswith(b'\n')
        rec['size'] += take
        if take < len(data):
            raise OutputLimit()

signal.signal(signal.SIGTERM, kill_group)
reason = None
pending = b''
first_boundary = True
try:
    with selectors.DefaultSelector() as sel:
        sel.register(control, selectors.EVENT_READ)
        sel.register(out, selectors.EVENT_READ)
        while shell.poll() is None:
            if time.monotonic() >= deadline:
                reason = 'timeout'
                break
            for key, _ in sel.select(min(0.1, max(0, deadline - time.monotonic()))):
                if key.fd == out:
                    drain()
                else:
                    pending += os.read(control, 65536)
                    if pending.endswith(b'\0'):
                        # Bash waits here: all preceding foreground bytes can be drained
                        # before resetting the per-command budget and starting its successor.
                        drain()
                        status, sep, cwd = pending[:-1].partition(b":")
                        if not sep or not status.isdigit():  # pre-reload Bash sends just $PWD
                            status, cwd = b"0", pending[:-1]
                        # A startup diagnostic may have already opened the first command's log.
                        if not first_boundary or not log:
                            begin(os.fsdecode(cwd), int(status))
                        first_boundary = False
                        pending = b''
                        os.write(ack, b'.')
        if not reason:
            drain()
except OutputLimit:
    reason = 'output-limit'
finally:
    if reason or shell.poll() is None:
        kill_group()
    status = shell.wait()
    if log:
        log.close()

Path(script + '.json').write_text(json.dumps(dict(records=records, ended=time.time(), reason=reason)))
sys.exit(124 if reason == 'timeout' else 125 if reason else status if status >= 0 else 128 - status)
