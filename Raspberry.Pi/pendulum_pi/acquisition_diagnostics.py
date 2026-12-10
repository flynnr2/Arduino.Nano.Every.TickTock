"""Best-effort runtime evidence; never controls recording, UART or watchdog policy.

Stages are replaced in memory by their owning thread. The independent runtime
publisher takes bounded Python frames without signalling any process. Frames
contain locations only: no source lines, locals, commands or capture contents.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from functools import wraps
import json
import os
from pathlib import Path
import sys
import threading
import time

from .common import atomic_json

DOCUMENT = 'acquisition-diagnostics.json'
MAX_BYTES = 64 * 1024
STACK_PERIOD_SECONDS = 60
STALL_SECONDS = 5
STALL_STACK_SECONDS = 10
MAX_THREADS = 8
MAX_FRAMES = 12


class Stage:
    def __init__(self):
        self.current = ('idle', time.monotonic(), 0, None, None)
        self.completed = None

    @contextmanager
    def operation(self, name):
        previous = self.current
        self.current = (name[:96], time.monotonic(), previous[2] + 1,
                        threading.get_ident(), threading.get_native_id())
        try:
            yield
        finally:
            self.completed = time.monotonic()
            # Preserve a surrounding operation, including its original start time.
            self.current = (previous[0], previous[1] if previous[0] != 'idle' else self.completed,
                            self.current[2], previous[3], previous[4])

    def snapshot(self, now):
        name, started, sequence, ident, native_id = self.current
        return dict(operation=name, started_monotonic=started,
                    age_seconds=max(0, now - started), sequence=sequence,
                    thread_id=ident, native_id=native_id,
                    last_completed_monotonic=self.completed)


def staged(name):
    """Decorate operations on an object with a diagnostic_stage member."""
    def decorate(function):
        @wraps(function)
        def wrapped(self, *args, **kwargs):
            with self.diagnostic_stage.operation(name):
                return function(self, *args, **kwargs)
        return wrapped
    return decorate


def python_frames(preferred=()):
    frames = sys._current_frames()
    threads = {thread.ident: thread for thread in threading.enumerate()}
    result = []
    count = len(frames)
    preferred = set(preferred) | {threading.main_thread().ident}
    try:
        for ident in sorted(frames, key=lambda ident: (ident not in preferred, ident))[:MAX_THREADS]:
            thread = threads.get(ident)
            frame = frames[ident]
            locations = []
            while frame is not None and len(locations) < MAX_FRAMES:
                locations.append(dict(file=Path(frame.f_code.co_filename).name[:96],
                                      function=frame.f_code.co_name[:80], line=frame.f_lineno))
                frame = frame.f_back
            result.append(dict(thread_id=ident, native_id=getattr(thread, 'native_id', None),
                               name=(thread.name if thread else 'unknown')[:64],
                               frames=locations, frames_truncated=frame is not None))
            del frame
    finally:
        frames.clear()  # Never retain live frame objects and their local variables.
    return dict(threads=result, thread_limit_reached=count > MAX_THREADS,
                frame_limit=MAX_FRAMES)


class AcquisitionDiagnostics:
    def __init__(self, runtime, boot, main, recorder, reader):
        self.runtime, self.boot = runtime, boot
        self.stages = dict(main=main, recorder=recorder, reader=reader)
        self.stacks = deque(maxlen=3)
        self.last_stack = float('-inf')
        self.last_stall = None
        self.pid = os.getpid()
        try:
            self.process_start_ticks = Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]
        except (OSError, IndexError):
            self.process_start_ticks = None

    def publish(self, now=None):
        now = time.monotonic() if now is None else now
        stages = {name: stage.snapshot(now) for name, stage in self.stages.items()}
        stalled = [name for name, value in stages.items()
                   if value['operation'] != 'idle' and value['age_seconds'] >= STALL_SECONDS]
        interval = STALL_STACK_SECONDS if stalled else STACK_PERIOD_SECONDS
        signature = tuple((name, stages[name]['sequence']) for name in stalled)
        new_stall = stalled and signature != self.last_stall
        if now - self.last_stack >= interval or (new_stall and now - self.last_stack >= STALL_SECONDS):
            self.stacks.append(dict(observed_monotonic=now, reason='operation_stall' if stalled else 'periodic',
                                    stalled_stages=stalled, stages=stages,
                                    **python_frames(value['thread_id'] for value in stages.values())))
            self.last_stack = now
            self.last_stall = signature if stalled else None
        value = dict(version=1, pid=self.pid, process_start_ticks=self.process_start_ticks,
                     boot_id=self.boot, updated_monotonic=now, stages=stages,
                     python_stacks=list(self.stacks))
        # Fixed frame/thread/history limits normally fit. Enforce a final byte bound.
        while len(json.dumps(value, separators=(',', ':')).encode()) > MAX_BYTES and value['python_stacks']:
            value['python_stacks'].pop(0)
            value['truncated'] = True
        atomic_json(self.runtime / DOCUMENT, value)
