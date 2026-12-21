"""Write SEN0405 samples, minute statistics, and threshold clips in the Uno trial format."""

from collections import deque
from contextlib import ExitStack
import csv
from datetime import date, timedelta
import gzip
import io
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import time


MG_PER_COUNT = 0.244
RAW_FIELDS = (
    'host_epoch_ms', 'generation', 'sequence', 'elapsed_ms', 'x_counts', 'y_counts', 'z_counts',
)
SUMMARY_FIELDS = (
    'minute_epoch', 'samples', 'sequence_gaps', 'rms_x_mg', 'rms_y_mg',
    'rms_z_mg', 'rms_vector_mg', 'peak_vector_mg', 'device_read_errors',
    'device_fifo_overruns', 'clips_saved_total',
)
CLIP_CONTEXT_MS = 10_000
CLIP_TRIGGER_CAP_MS = 60_000
CLIP_LIMIT_BYTES = 32 * 1024**2

Sample = tuple[int, int, int, int, int, int, int]


def _sync(stream) -> None:
    stream.flush()
    os.fsync(stream.fileno())


def _sync_directory(path: Path) -> None:
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _write_chunk(path: Path, rows: list[Sample], max_bytes: int | None = None, *,
                 min_free_bytes: int | None = None) -> int | None:
    with io.StringIO(newline='') as source:
        writer = csv.writer(source)
        writer.writerow(RAW_FIELDS)
        writer.writerows(rows)
        blob = gzip.compress(source.getvalue().encode('utf-8'), compresslevel=3, mtime=0)
    if max_bytes is not None and len(blob) > max_bytes:
        return None
    if min_free_bytes is not None and shutil.disk_usage(path.parent).free < min_free_bytes + len(blob):
        raise OSError('Motion recording would consume the station free-space reserve')
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f'.{path.name}.', delete=False) as target:
        temporary = Path(target.name)
        try:
            target.write(blob)
            _sync(target)
            target.close()
            temporary.replace(path)
            _sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)
    return len(blob)


class MotionRecording:
    """Write a trial directory or roll a continuous recording into UTC days."""

    def __init__(self, output: Path, threshold_mg: float | None = 150, *,
                 daily: bool = False, min_free_bytes: int | None = None):
        if threshold_mg is not None and (not math.isfinite(threshold_mg) or threshold_mg <= 0):
            raise ValueError('Motion threshold must be positive and finite')
        self.output = output
        self.threshold_mg = threshold_mg
        self._root = output
        self._daily = daily
        self._day: int | None = None
        self._min_free_bytes = min_free_bytes
        self._streams = ExitStack()
        self.session = f'{int(time.time())}-{os.getpid()}'
        self.samples = 0
        self.sequence_gaps = 0
        self.read_errors = 0
        self.fifo_overruns = 0
        self.clips_saved = 0
        self._clip_bytes = 0
        self._clip_enabled = True
        self._generation = 0
        self._last_sequence = None
        self._last_elapsed = None
        self._minute = None
        self._minute_gaps = 0
        self._rows: list[Sample] = []
        self._pending: deque[Sample] = deque()
        self._clip: list[Sample] = []
        self._baseline = None
        self._first_trigger = self._last_trigger = self._trigger_samples = 0
        self._trigger_peak = 0.0

    def __enter__(self) -> 'MotionRecording':
        if self._daily:
            self._open_day(int(time.time()) // 86400)
        else:
            self._open_output(self.output)
        return self

    def _open_day(self, day: int) -> None:
        utc_date = date(1970, 1, 1) + timedelta(days=day)
        directory = self._root / utc_date.isoformat()
        directory.mkdir(mode=0o700, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix=f'session-{self.session}-', dir=directory))
        _sync_directory(directory)
        _sync_directory(self._root)
        self._open_output(output)
        self._day = day

    def _open_output(self, output: Path) -> None:
        with ExitStack() as streams:
            events = streams.enter_context((output / 'events.jsonl').open('x', encoding='utf-8'))
            summaries = streams.enter_context(
                (output / 'minute-summary.csv').open('x', encoding='utf-8', newline='')
            )
            summary_writer = csv.writer(summaries)
            summary_writer.writerow(SUMMARY_FIELDS)
            summaries.flush()
            self._streams.close()
            self.output = output
            self._events, self._summaries, self._summary_writer = events, summaries, summary_writer
            self._streams = streams.pop_all()

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        with self._streams:
            now = time.time()
            try:
                self._finish_clip(now)
            finally:
                self._flush_minute(now)
                _sync(self._events)

    def event(self, kind: str, now_epoch: float, **fields) -> None:
        record = {
            'host_epoch': now_epoch, 'session': self.session, 'generation': self._generation,
            'kind': kind, **fields,
        }
        self._events.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')
        self._events.flush()

    def sample(self, row: Sample) -> None:
        host_epoch_ms, generation, sequence, elapsed, *_ = row
        now = host_epoch_ms / 1000
        minute = host_epoch_ms // 60_000 * 60
        if self._minute is not None and minute < self._minute:
            raise ValueError('Motion sample moved backwards across a UTC minute')
        if minute != self._minute:
            self._flush_minute(now)
            day = minute // 86400
            if self._daily and day != self._day:
                # A FIFO event can be written before older samples from that
                # drain. Day boundaries follow the raw samples, not event time.
                self._finish_clip(now)
                self._pending.clear()
                _sync(self._events)
                self._open_day(day)
            self._minute = minute
        if generation != self._generation or self._last_sequence is None:
            self._finish_clip(now)
            self._pending.clear()
            self._last_elapsed = None
            self._last_sequence = None
            self._generation = generation
            self.event('generation', now)
        missing = 0
        if self._last_sequence is not None:
            missing = sequence - self._last_sequence - 1
            if missing < 0 or (self._last_elapsed is not None and elapsed < self._last_elapsed):
                raise ValueError('Motion sample order changed within a generation')
        self._rows.append(row)
        self._last_sequence = sequence
        self.samples += 1
        self.sequence_gaps += missing
        self._minute_gaps += missing
        if self.threshold_mg is None:
            self._last_elapsed = elapsed
        else:
            self._detect(row, now)

    def _detect(self, row: Sample, now: float) -> None:
        elapsed = row[3]
        point = row[-3:]
        if self._last_elapsed is None or elapsed - self._last_elapsed > 1000:
            self._finish_clip(now)
            self._pending.clear()
            self._baseline = point
            self._last_elapsed = elapsed
        if self._clip and (elapsed - self._last_trigger > CLIP_CONTEXT_MS
                           or elapsed - self._first_trigger >= CLIP_TRIGGER_CAP_MS):
            self._finish_clip(now)

        power = sum((value - mean) ** 2 for value, mean in zip(point, self._baseline))
        strength = math.sqrt(power) * MG_PER_COUNT
        while self._pending and elapsed - self._pending[0][3] > CLIP_CONTEXT_MS:
            self._pending.popleft()
        if strength >= self.threshold_mg:
            if not self._clip:
                self._clip.extend(self._pending)
                self._first_trigger = elapsed
                self._trigger_samples = 0
                self._trigger_peak = 0.0
                self.event('threshold_crossing', now, elapsed_ms=elapsed, threshold_mg=self.threshold_mg)
            self._last_trigger = elapsed
            self._trigger_peak = max(self._trigger_peak, strength)
            self._trigger_samples += 1
            self._clip.append(row)
        elif self._clip:
            self._clip.append(row)
        self._pending.append(row)
        weight = min(max(elapsed - self._last_elapsed, 1) / 1000, 1)
        self._baseline = tuple(mean + weight * (value - mean)
                               for value, mean in zip(point, self._baseline))
        self._last_elapsed = elapsed

    def _finish_clip(self, now: float) -> None:
        if not self._clip:
            return
        saved = False
        if self._clip_enabled:
            target = self.output / f'event-{self.session}-{self._generation}-{self._first_trigger}.csv.gz'
            try:
                size = _write_chunk(target, self._clip, CLIP_LIMIT_BYTES - self._clip_bytes)
            except OSError as error:
                self._clip_enabled = False
                self.event('raw_write_error', now, error=str(error))
            else:
                if size is None:
                    self._clip_enabled = False
                    self.event('raw_limit', now, bytes=self._clip_bytes, limit=CLIP_LIMIT_BYTES)
                else:
                    self._clip_bytes += size
                    saved = target.name
                    self.clips_saved += 1
        self.event('event_clip', now, samples=len(self._clip), file=saved,
                   first_trigger_ms=self._first_trigger, last_trigger_ms=self._last_trigger,
                   trigger_samples=self._trigger_samples, peak_mg=round(self._trigger_peak, 3))
        self._clip.clear()
        _sync(self._events)

    def _flush_minute(self, now: float) -> None:
        if not self._rows:
            return
        count = len(self._rows)
        target = self.output / f'raw-{self.session}-{self._minute}.csv.gz'
        if self._min_free_bytes is None:
            size = _write_chunk(target, self._rows)
        else:
            size = _write_chunk(target, self._rows, min_free_bytes=self._min_free_bytes)
        self.event('raw_trial_chunk', now, file=target.name, minute_epoch=self._minute,
                   samples=count, compressed_bytes=size)

        points = [row[-3:] for row in self._rows]
        center = tuple(sum(axis) / count for axis in zip(*points))
        sums = [0.0, 0.0, 0.0]
        peak_squared = 0.0
        for point in points:
            squared = tuple((value - mean) ** 2 for value, mean in zip(point, center))
            for index, value in enumerate(squared):
                sums[index] += value
            peak_squared = max(peak_squared, sum(squared))
        rms = [math.sqrt(total / count) * MG_PER_COUNT for total in (*sums, sum(sums))]
        peak = math.sqrt(peak_squared) * MG_PER_COUNT
        self._summary_writer.writerow([
            self._minute, count, self._minute_gaps, *(round(value, 4) for value in (*rms, peak)),
            self.read_errors, self.fifo_overruns, self.clips_saved,
        ])
        _sync(self._summaries)
        _sync(self._events)
        self._rows.clear()
        self._minute_gaps = 0
