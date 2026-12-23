"""Cooperate with the privileged bus-1 recovery service; no GPIO access here."""
from contextlib import contextmanager, ExitStack
import fcntl
import os
from pathlib import Path
import socket
import time
from time import monotonic_ns

from .common import read_json
from .i2c_diagnostics import LONG_HOLD_NS, record_lock_hold

RECOVERY_DIR = Path('/run/pendulum-i2c')


class BusBusy(Exception):
    """Another peripheral or recovery owns the bus; retry next worker tick."""


class BusSuspended(OSError):
    """Recovery has suspended transfers on the shared bus."""


@contextmanager
def bus_lock(directory, *, owner=None):
    # Deployment creates this file in a root-owned directory. Never replace it:
    # flock must refer to the same inode in every worker and service restart.
    fd = os.open(directory / 'bus-1.lock', os.O_RDWR | os.O_NOFOLLOW)
    acquired = released = None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BusBusy() from exc
        if owner is not None:
            acquired = monotonic_ns()
        try:
            yield
        finally:
            if acquired is not None:
                released = monotonic_ns()
    finally:
        os.close(fd)
        if released is not None and released - acquired >= LONG_HOLD_NS:
            record_lock_hold(owner, acquired, released)


class BusCoordinator:
    def __init__(self, number, *, owner=None):
        self.number = number
        self.owner = owner
        self.status = {}

    def refresh(self):
        if self.number == 1:
            state = read_json(RECOVERY_DIR / 'status.json', {}) or {}
            if state:
                self.status = state
        return self.status

    @contextmanager
    def transaction(self):
        if self.number != 1:
            self.status = {'state': 'unsupported', 'error': 'Recovery supports bus 1 only'}
            yield None
            return
        with ExitStack() as stack:
            try:
                stack.enter_context(bus_lock(RECOVERY_DIR, owner=self.owner))
            except FileNotFoundError:
                # Manual/non-systemd installs retain ordinary driver retries.
                # Install/start recovery with both peripheral workers stopped.
                self.status = {'state': 'unavailable', 'error': 'Recovery service is not installed'}
                yield None
                return
            self.status = read_json(RECOVERY_DIR / 'status.json', {}) or {}
            if self.status.get('blocked'):
                raise BusSuspended('I2C bus recovery: ' + self.status.get('state', 'suspended'))
            yield self.status.get('generation')

    def request_recovery(self):
        if self.number != 1:
            return
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.settimeout(.05)
                sock.sendto(b'fault', str(RECOVERY_DIR / 'request.sock'))
        except OSError:
            self.status = dict(self.status, service_error='Recovery service is unavailable')


class _InvalidatedBus(BusBusy):
    """The current adapter must be closed and opened again after recovery."""


class CoordinatedI2C:
    """Keep Adafruit's local device lock separate from shared bus arbitration."""

    def __init__(self, coordinator, open_bus):
        self._coordinator = coordinator
        # The recovery helper checks for open handles before unbinding. Only open
        # a handle while its generation is protected by the shared lock.
        with coordinator.transaction() as generation:
            self._bus = open_bus()
        self.generation = generation

    @contextmanager
    def transaction(self):
        try:
            with self._coordinator.transaction() as generation:
                if generation != self.generation:
                    raise _InvalidatedBus('I2C recovery changed the bus generation')
                yield self._bus
        except BusSuspended as exc:
            # I2CDevice's constructor catches OSError to probe for missing chips.
            # Recovery in progress must never be treated as a hardware fault.
            raise _InvalidatedBus(str(exc)) from exc

    def try_lock(self):
        return self._bus.try_lock()

    def unlock(self):
        self._bus.unlock()

    def deinit(self):
        self._bus.deinit()

    def _transfer(self, operation, *args, **kwargs):
        deadline = None
        while True:
            try:
                with self.transaction():
                    return operation(*args, **kwargs)
            except _InvalidatedBus:
                raise
            except BusBusy:
                # A motion FIFO drain may briefly interrupt a chip conversion.
                # Give that transfer room to finish without losing the conversion.
                now = time.monotonic()
                if deadline is None:
                    deadline = now + .020
                if now >= deadline:
                    raise
                time.sleep(min(.002, deadline - now))

    def writeto(self, *args, **kwargs):
        return self._transfer(self._bus.writeto, *args, **kwargs)

    def readfrom_into(self, *args, **kwargs):
        return self._transfer(self._bus.readfrom_into, *args, **kwargs)

    def writeto_then_readfrom(self, *args, **kwargs):
        return self._transfer(self._bus.writeto_then_readfrom, *args, **kwargs)
