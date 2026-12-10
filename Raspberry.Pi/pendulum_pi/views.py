"""Environmental relationship requests explain the offline analysis boundary."""
from __future__ import annotations

from .prepared_response import validate_range


def request_environment(settings, start, end, session=None):
    validate_range(start, end, session)
    return dict(state='unavailable', segments=[], requested_start=start, requested_end=end,
                message='Environmental relationship fitting is available in offline analysis.')
