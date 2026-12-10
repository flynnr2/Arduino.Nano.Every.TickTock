"""Compare operational PPS discipliner state with compiled production firmware."""
from pathlib import Path
import random
import shutil
import subprocess

import pytest

from pendulum_analysis.pps.firmware_parity import DiscState, FirmwareConfig, FirmwareParity

ROOT = Path(__file__).resolve().parents[1]
REPLAY_FIELDS = ("state fast slow applied r_ppm lock_streak unlock_streak transition_streak "
                 "holdover_age_ms last_good_slow mad_ticks").split()
TUNABLE_FIELDS = ("blend_lo_ppm blend_hi_ppm lock_r_ppm lock_mad_ticks unlock_r_ppm unlock_mad_ticks "
                  "lock_count unlock_count holdover_ms acquire_min_ms").split()


@pytest.fixture(scope="module")
def firmware(tmp_path_factory):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("A host C++ compiler is required")
    directory = tmp_path_factory.mktemp("discipliner")
    source = ROOT / "Nano.Every/src"
    (directory / "Arduino.h").write_text("#pragma once\n#include <stdint.h>\n#define LED_BUILTIN 13\n")
    binary = directory / "replay"
    subprocess.run([compiler, "-std=c++11", "-O2", "-DF_CPU=16000000UL", "-I", str(directory),
                    "-I", str(source), str(ROOT / "tests/firmware/freq_discipliner_replay.cpp"),
                    str(source / "FreqDiscipliner.cpp"), str(source / "TunablesRuntime.cpp"),
                    "-o", str(binary)], check=True)
    return binary


def replay(firmware, events, config):
    tunables = tuple(getattr(config, name) for name in TUNABLE_FIELDS)
    result = subprocess.run([str(firmware)],
                            input="\n".join(" ".join(map(str, e)) for e in [tunables, *events]),
                            capture_output=True, text=True, check=True)
    rows = [list(map(int, line.split())) for line in result.stdout.splitlines()]
    assert len(rows) == len(events)
    return rows


def compare(firmware, events, config=None):
    host = FirmwareParity(config=config)
    rows = replay(firmware, events, host.config)
    for i, (event, actual) in enumerate(zip(events, rows)):
        reset, cls, valid, ticks, ms, anomaly, fast, slow = event
        host.config.fast_shift, host.config.slow_shift = fast, slow
        if reset:
            host.reset(ticks)
        else:
            host.observe(cls, valid, ticks, ms, anomaly)
        expected = [int(getattr(host, name)) for name in REPLAY_FIELDS]
        assert actual == expected, (i, event, dict(zip(REPLAY_FIELDS, actual)),
                                    dict(zip(REPLAY_FIELDS, expected)))
    return host, rows


@pytest.mark.parametrize("error", [-14, -1, 1, 14])
def test_sub_tick_corrections_accumulate(firmware, error):
    events = [(0, 0, 1, 16_000_000 + error, i * 1000, 0, 3, 8) for i in range(3000)]
    host, _ = compare(firmware, events)
    assert host.slow == host.applied == 16_000_000 + error


def test_replay_transitions_timing_wrap_resets_and_shift_changes(firmware):
    events = []
    now = 0xFFFF0000
    def add(count, ticks=16_000_014, valid=1, cls=0, anomaly=0, fast=3, slow=8):
        nonlocal now
        for _ in range(count):
            events.append((0, cls, valid, ticks, now & 0xFFFFFFFF, anomaly, fast, slow))
            now += 1000
    add(100)  # acquisition spans millis rollover
    add(5, anomaly=1)  # unlock on fifth breach
    add(100)  # reacquire
    add(2, valid=0, cls=1)
    add(100)  # short holdover recovery
    add(65, valid=0, cls=1)  # holdover expiration
    add(100, ticks=15_999_986, fast=1, slow=15)
    rng = random.Random(4)
    for _ in range(500):
        add(1, ticks=16_000_000 + rng.randrange(-6000, 6000), anomaly=rng.randrange(10) == 0,
            fast=2, slow=5)
    events = [tuple(int(v) for v in event) for event in events]
    events.append((1, 0, 0, 16_000_000, 0, 0, 3, 8))
    host, rows = compare(firmware, events)
    state_column = REPLAY_FIELDS.index("state")
    assert {row[state_column] for row in rows} == set(DiscState)
    assert host.fast_q16 == host.slow_q16 == 16_000_000 << 16


@pytest.mark.parametrize("error", [-1, 1])
def test_max_shift_small_errors_and_clamping(firmware, error):
    # Largest legal shift must retain corrections at one tick/second.
    events = [(0, 0, 1, 16_000_000 + error, i * 1000, 0, 0, 255) for i in range(40000)]
    host, _ = compare(firmware, events)
    assert host.fast == host.slow == 16_000_000 + error


def test_supported_signed_error_bounds(firmware):
    events = [(1, 0, 0, 0, 0, 0, 1, 1)]
    events += [(0, 0, 1, 0x7FFFFFFF, i * 1000, 0, 1, 1) for i in range(100)]
    events += [(0, 0, 1, 0, i * 1000, 0, 1, 1) for i in range(100, 200)]
    host, _ = compare(firmware, events)
    assert host.fast == host.slow == 0


def lock_boundary_trace():
    config = FirmwareConfig(blend_lo_ppm=10, blend_hi_ppm=400, lock_r_ppm=30,
                            lock_mad_ticks=9, unlock_r_ppm=60, unlock_mad_ticks=21,
                            lock_count=3, unlock_count=2, holdover_ms=2000, acquire_min_ms=3000)
    events = []

    def add(ms, *, ticks=16_000_000, valid=1, cls=0, anomaly=0, fast=3, slow=8, reset=0):
        events.append((reset, cls, valid, ticks, (ms - 2000) & 0xFFFFFFFF, anomaly, fast, slow))

    add(0)
    add(1000, cls=1)
    add(2000, cls=2)
    add(2500, cls=3, anomaly=1)
    add(2999)
    add(3000)
    add(3001, valid=0, cls=1)
    add(5001, valid=0, cls=1)
    add(5002, valid=0, cls=1)
    for ms in range(6000, 10_000, 1000):
        add(ms)
    add(10_000, ticks=16_003_844, fast=1, slow=2)  # Exactly at the unlock ppm threshold.
    add(11_000, anomaly=1)
    add(12_000, cls=1, anomaly=1)
    add(13_000, anomaly=1)

    rng = random.Random(92)
    for ms in range(14_000, 170_000, 1000):
        add(ms, ticks=16_000_000 + rng.randrange(-4000, 4000), fast=2, slow=9)
    add(170_000, reset=1)
    add(171_000, ticks=16_001_924, fast=1, slow=2)  # Exactly at the lock ppm threshold.
    return events, config


def test_lock_and_holdover_boundaries(firmware):
    events, config = lock_boundary_trace()
    _, rows = compare(firmware, events, config)
    samples = [dict(zip(REPLAY_FIELDS, row)) for row in rows]
    assert [sample["lock_streak"] for sample in samples[:6]] == [1, 1, 1, 1, 2, 3]
    assert [sample["state"] for sample in samples[4:9]] == [
        DiscState.ACQUIRE, DiscState.DISCIPLINED, DiscState.HOLDOVER, DiscState.HOLDOVER, DiscState.FREE_RUN]
    assert [sample["holdover_age_ms"] for sample in samples[6:9]] == [0, 2000, 2001]
    assert samples[13]["r_ppm"] == config.unlock_r_ppm
    assert [sample["unlock_streak"] for sample in samples[13:17]] == [0, 1, 1, 0]
    assert samples[16]["transition_streak"] == 2
    assert samples[16]["state"] == DiscState.ACQUIRE
    assert any(sample["mad_ticks"] > 0 for sample in samples)
    assert samples[-1]["r_ppm"] == config.lock_r_ppm
    assert samples[-1]["lock_streak"] == 0


def test_legacy_mad_gates_lock_and_unlock_independently_of_frequency_agreement(firmware):
    config = FirmwareConfig(lock_mad_ticks=10, unlock_mad_ticks=20,
                            lock_count=2, unlock_count=2, acquire_min_ms=1)

    def events_for_residuals(residuals):
        estimate = 16_000_000
        yield (1, 0, 0, estimate, 0, 0, 1, 1)
        for ms, residual in enumerate(residuals):
            # Both filters use shift 1, so the estimate moves halfway to the sample.
            yield (0, 0, 1, estimate + 2 * residual, ms, 0, 1, 1)
            estimate += residual

    lock_events = list(events_for_residuals([0, 10, 0, 0]))
    unlock_events = list(events_for_residuals([0, 0, 20, 20, 40, 40, 40, 60, 80, 100, 120, 140, 160]))
    _, rows = compare(firmware, lock_events + unlock_events, config)
    samples = [dict(zip(REPLAY_FIELDS, row)) for row in rows]
    assert all(sample["r_ppm"] == 0 for sample in samples)

    lock = samples[1:len(lock_events)]
    assert [sample["mad_ticks"] for sample in lock] == [0, 10, 0, 0]
    assert [sample["lock_streak"] for sample in lock] == [1, 0, 1, 2]
    assert [sample["state"] for sample in lock] == [DiscState.ACQUIRE] * 3 + [DiscState.DISCIPLINED]

    unlock = samples[-3:]
    assert [sample["mad_ticks"] for sample in unlock] == [20, 40, 40]
    assert [sample["unlock_streak"] for sample in unlock] == [0, 1, 0]
    assert [sample["state"] for sample in unlock] == [DiscState.DISCIPLINED] * 2 + [DiscState.ACQUIRE]
