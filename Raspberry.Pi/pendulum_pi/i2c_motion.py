"""I²C-0 coordination for an explicitly dedicated Zero 2 W mux.

The mandatory user-space handshake is separate from the legacy bus-1 protocol.
Only the cooperating motion client requests checks, after driver retries.
"""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import socket
import stat

from .common import read_json
from .i2c_bus import BusBusy, BusSuspended, RECOVERY_DIR

DIRECTORY = RECOVERY_DIR / 'motion'
OPT_IN = Path('/etc/pendulum-i2c0-dedicated')
REQUEST = b'motion-v1'


def dedicated(path=OPT_IN):
    """A local administrator must reserve BOTH mux channels and the parent."""
    try:
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
                and info.st_size < 64 and path.read_bytes() == b'dedicated-bsc0-v1\n')
    except OSError:
        return False


@contextmanager
def motion_lock(directory=DIRECTORY):
    fd = os.open(directory / 'bus-0.lock', os.O_RDWR | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BusBusy() from exc
        yield
    finally:
        os.close(fd)


class MotionCoordinator:
    """One fixed endpoint. Never direct the privileged helper to a client-supplied path."""
    number = 0

    def refresh(self):
        return read_json(DIRECTORY / 'status.json', {}) or {}

    @contextmanager
    def transaction(self):
        with motion_lock():
            state = self.refresh()
            if state.get('blocked') or state.get('pending_restore'):
                raise BusSuspended('Dedicated motion bus recovery in progress')
            yield state.get('generation')

    def request_recovery(self):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.setblocking(False)
                sock.sendto(REQUEST, str(RECOVERY_DIR / 'request.sock'))
        except OSError:
            pass  # The device driver still retries if the helper is unavailable.
